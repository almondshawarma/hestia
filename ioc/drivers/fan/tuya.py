"""Tuya / Smart Life fans over the LAN with tinytuya (protocol 3.3-3.5, port 6668). No Tuya cloud at
runtime; the Smart Life app keeps working alongside.

The DP map is the OmniBreeze DC2313R's (Costco tower fan), as tuya-local documents it
(devices/omnibreeze_tower_fan.yaml, omnibreeze_5speed_towerfan.yaml):

    1  bool    power               5  bool    oscillation
    2  str     mode '0'..'3'       13 bool    key beep        (not exposed)
    3  int     speed 1..4 or 1..5  15 bool    display light   (not exposed)
    21 int     temperature, deg F  22 str     timer 'cancel' | '1h'..'6h' on the 5M-F (Tuya's own
                                               model of this fan, 2026-12-06); other units may go to 12h

Another Tuya fan with other DPs is a subclass that overrides DP / MODE_CODES.

**One connection, kept open.** Opening one costs a handshake, and protocol 3.4 devices lock up after
too many: they then take a connection and hang up at once until they're unplugged, and knocking seems
to keep them locked (tinytuya issue 581). This driver used to open one per call, about 17,000 a day,
and the fan in room B was offline three quarters of the time. So every handshake goes through
_open(), which waits longer each time the fan refuses. The fan serves one LAN connection at a time, so
while the IOC holds it, `--probe` is refused and the Smart Life app may have to use the internet.

Secrets, per device, in env (never git; fetch once with `python -m tinytuya wizard`):
    HESTIA_TUYA_ID_<TAG>      device id          e.g. HESTIA_TUYA_ID_RMB_FAN1
    HESTIA_TUYA_KEY_<TAG>     local key (changes if the fan is re-paired in Smart Life)
Optional:
    HESTIA_TUYA_VERSION_<TAG> protocol version, default 3.4
    HESTIA_FAN_SPEEDS_<TAG>   4 or 5, default 5 (4-speed units exist; S1 checks which)
    HESTIA_FAN_TIMER_MAX_<TAG> the fan's longest timer in hours, default 6 (the 5M-F's)
"""
from __future__ import annotations

import select
import threading
import time
from collections.abc import Callable, Mapping

from .base import MODES, TIMER_MAX_H, FanDriver, FanState

TIMEOUT_S = 3
RECONNECT_GAP_S = 30                       # after a connection that worked, or a fan that isn't there
REFUSED_WAIT_S = (30, 60, 120, 300)        # after the 1st, 2nd... refusal in a row; then the last one
COMMAND_WAIT_S = 10                        # a person's command needn't wait that long after a refusal
NOT_THERE = ("901", "905")                 # tinytuya: no TCP connection, so no handshake was spent
ANSWERS = (10, 16)                         # DP_QUERY and DP_QUERY_NEW: a reply to our question. A push is 8


class FanError(RuntimeError):
    """The fan didn't do as asked. `code` is tinytuya's error number, where there is one."""

    def __init__(self, text: str, code: str = ""):
        super().__init__(text)
        self.code = code


class TuyaFan(FanDriver):
    name = "tuya"
    DP = {"power": "1", "mode": "2", "speed": "3", "osc": "5", "temp_f": "21", "timer": "22"}
    MODE_CODES = {"normal": "0", "natural": "1", "sleep": "2", "auto": "3"}

    def __init__(self, host: str, env: Mapping[str, str], tag: str = "", port: int = 6668,
                 clock: Callable[[], float] = time.monotonic):
        super().__init__(host, env, tag)
        self.dev_id = env.get(f"HESTIA_TUYA_ID_{tag}", "")
        self.key = env.get(f"HESTIA_TUYA_KEY_{tag}", "")
        self.version = float(env.get(f"HESTIA_TUYA_VERSION_{tag}", "3.4"))
        self.max_speed = int(env.get(f"HESTIA_FAN_SPEEDS_{tag}", "5"))
        self.timer_max_h = min(TIMER_MAX_H, int(env.get(f"HESTIA_FAN_TIMER_MAX_{tag}", "6")))
        self.port, self._clock = port, clock
        self.connections = 0                # how many worked, since the start
        self._dev = None
        self._refusals = 0                  # in a row
        self._why = ""                      # why the last try failed
        self._poll_from = self._command_from = float("-inf")   # when each may open a connection again
        # The IOC calls from more than one thread (its poll, a write, the auto-off timer right after
        # "on"), and two conversations on one connection would read each other's answers.
        self._lock = threading.Lock()

    def connect(self) -> None:
        if not (self.dev_id and self.key):
            raise RuntimeError(f"set HESTIA_TUYA_ID_{self.tag} and HESTIA_TUYA_KEY_{self.tag}")
        with self._lock:
            self._dps()

    # --- the one connection (call these with the lock held)
    def _open(self, command: bool = False) -> dict | None:
        """Make sure there's a live connection. Returns the fan's status if this opened a new one."""
        if self._alive():
            return None
        now = self._clock()
        if now < (self._command_from if command else self._poll_from):
            raise FanError(self._why)
        import tinytuya
        dev = tinytuya.Device(self.dev_id, self.host, self.key, version=self.version, port=self.port,
                              persist=True, connection_timeout=TIMEOUT_S, connection_retry_limit=1,
                              send_retry_limit=0)
        try:
            dps = self._query(dev)          # its first call connects and shakes hands
        except FanError as exc:
            dev.close()
            if exc.code in NOT_THERE:
                self._refusals, wait = 0, RECONNECT_GAP_S
                self._why = f"not on the network: {exc}"
            else:
                wait = REFUSED_WAIT_S[min(self._refusals, len(REFUSED_WAIT_S) - 1)]
                self._refusals += 1
                self._why = ("it takes the connection, then hangs up. Probably locked up: unplug it for "
                             f"10 s. If that doesn't help, its key may have changed ({exc})")
            self._poll_from = now + wait
            self._command_from = now + min(wait, COMMAND_WAIT_S)
            raise FanError(self._why, exc.code) from exc
        dev.set_socketRetryLimit(0)         # from here on tinytuya may not reconnect by itself
        self._dev = dev
        self.connections += 1
        self._refusals, self._why = 0, "the connection dropped; waiting before opening another"
        self._poll_from, self._command_from = now + RECONNECT_GAP_S, now
        return dps

    def _alive(self) -> bool:
        """Is the connection usable? Also throws away unread pushes: one of those would be taken for
        the answer to the next question. A command sent down a closed connection would be lost."""
        sock = self._dev.socket if self._dev else None
        try:
            while sock and select.select([sock], [], [], 0)[0]:
                if not sock.recv(4096):
                    raise ConnectionError("closed by the fan")
        except (OSError, ValueError):
            sock = None
        if sock is None:
            self._drop()
        return sock is not None

    def _drop(self) -> None:
        dev, self._dev = self._dev, None
        if dev:
            dev.close()

    @staticmethod
    def _check(reply) -> None:
        if isinstance(reply, dict) and reply.get("Error"):
            raise FanError(f"tinytuya {reply.get('Err')}: {reply['Error']}", str(reply.get("Err")))

    @staticmethod
    def _is_ack(reply) -> bool:
        """An empty "got it". If the fan encrypts it, tinytuya calls it invalid JSON."""
        return isinstance(reply, dict) and reply.get("Err") == "900" and reply.get("invalid_json") == ""

    def _query(self, dev) -> dict:
        """Ask for the status. A push may land ahead of the answer, so read on until the answer."""
        end = time.monotonic() + TIMEOUT_S
        reply = dev.status()
        while True:
            self._check(reply)
            if (isinstance(reply, dict) and "dps" in reply and dev.raw_recv
                    and dev.raw_recv[-1].cmd in ANSWERS):
                return reply["dps"]
            if time.monotonic() > end or dev.socket is None:
                raise FanError("no answer")
            reply = dev.receive()

    def _dps(self) -> dict:
        for last in (False, True):
            fresh = self._open()
            if fresh is not None:
                return fresh
            try:
                return self._query(self._dev)
            except FanError:
                self._drop()                # it died under us: one new connection, if it's allowed
                if last:
                    raise
        raise AssertionError("unreachable")

    def read_state(self) -> FanState:
        try:
            with self._lock:
                d = self._dps()
        except Exception as exc:  # noqa: BLE001
            return FanState(extra={"error": str(exc) or repr(exc)})
        dp = self.DP
        modes = {v: k for k, v in self.MODE_CODES.items()}
        timer = d.get(dp["timer"])
        temp_f = d.get(dp["temp_f"])
        return FanState(
            reachable=True,
            on=None if dp["power"] not in d else bool(d[dp["power"]]),
            speed=None if dp["speed"] not in d else int(d[dp["speed"]]),
            osc=None if dp["osc"] not in d else bool(d[dp["osc"]]),
            mode=modes.get(str(d.get(dp["mode"]))),
            timer_h=None if timer is None else 0 if timer == "cancel" else int(str(timer).rstrip("h")),
            temp_c=None if temp_f is None else round((float(temp_f) - 32) * 5 / 9, 1),
            extra={"dps": d, "connections": self.connections})

    def _set(self, key: str, value) -> None:
        """Send one change, once more on a new connection if this one died. Safe to repeat: every
        command names the state it wants."""
        with self._lock:
            for last in (False, True):
                self._open(command=True)
                try:
                    reply = self._dev.set_value(self.DP[key], value)
                    if not self._is_ack(reply):
                        self._check(reply)
                    return
                except FanError:
                    self._drop()
                    if last:
                        raise

    def set_power(self, on: bool) -> None:
        self._set("power", bool(on))

    def set_speed(self, speed: int) -> None:
        self._set("speed", max(1, min(self.max_speed, int(speed))))

    def set_osc(self, on: bool) -> None:
        self._set("osc", bool(on))

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"mode {mode!r}; have {', '.join(MODES)}")
        self._set("mode", self.MODE_CODES[mode])

    def set_timer(self, hours: int) -> None:
        hours = int(hours)
        self._set("timer", "cancel" if hours <= 0 else f"{min(self.timer_max_h, hours)}h")

    def describe(self) -> str:
        return f"tuya {self.version:g} {self.max_speed}-speed"
