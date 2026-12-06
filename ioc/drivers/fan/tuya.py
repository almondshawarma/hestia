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

Secrets, per device, in env (never git; fetch once with `python -m tinytuya wizard`):
    HESTIA_TUYA_ID_<TAG>      device id          e.g. HESTIA_TUYA_ID_RMB_FAN1
    HESTIA_TUYA_KEY_<TAG>     local key (changes if the fan is re-paired in Smart Life)
Optional:
    HESTIA_TUYA_VERSION_<TAG> protocol version, default 3.4
    HESTIA_FAN_SPEEDS_<TAG>   4 or 5, default 5 (4-speed units exist; S1 checks which)
    HESTIA_FAN_TIMER_MAX_<TAG> the fan's longest timer in hours, default 6 (the 5M-F's)
"""
from __future__ import annotations

import threading
import time
from collections.abc import Mapping

from .base import MODES, TIMER_MAX_H, FanDriver, FanState

TIMEOUT_S = 3
RETRY_S = 0.5


class TuyaFan(FanDriver):
    name = "tuya"
    DP = {"power": "1", "mode": "2", "speed": "3", "osc": "5", "temp_f": "21", "timer": "22"}
    MODE_CODES = {"normal": "0", "natural": "1", "sleep": "2", "auto": "3"}

    def __init__(self, host: str, env: Mapping[str, str], tag: str = ""):
        super().__init__(host, env, tag)
        self.dev_id = env.get(f"HESTIA_TUYA_ID_{tag}", "")
        self.key = env.get(f"HESTIA_TUYA_KEY_{tag}", "")
        self.version = float(env.get(f"HESTIA_TUYA_VERSION_{tag}", "3.4"))
        self.max_speed = int(env.get(f"HESTIA_FAN_SPEEDS_{tag}", "5"))
        self.timer_max_h = min(TIMER_MAX_H, int(env.get(f"HESTIA_FAN_TIMER_MAX_{tag}", "6")))
        self._dev = None
        # A Tuya device serves one LAN connection at a time: a second caller while one is open gets
        # "Invalid JSON Response". The IOC calls from more than one thread (its poll, a write, the
        # auto-off timer right after "on"), so every call to the fan goes through this lock.
        self._lock = threading.Lock()

    def connect(self) -> None:
        import tinytuya
        if not (self.dev_id and self.key):
            raise RuntimeError(f"set HESTIA_TUYA_ID_{self.tag} and HESTIA_TUYA_KEY_{self.tag}")
        dev = tinytuya.Device(self.dev_id, self.host, self.key, version=self.version,
                              connection_timeout=TIMEOUT_S, connection_retry_limit=1)
        dev.set_socketPersistent(False)        # one short connection per call: survives fan reboots
        with self._lock:
            st = dev.status()
        if not isinstance(st, dict) or "dps" not in st:
            raise RuntimeError(f"no status from the fan: {st!r}")
        self._dev = dev

    def _dps(self) -> dict:
        with self._lock:
            st = self._dev.status() if self._dev else None
        if not isinstance(st, dict) or "dps" not in st:
            raise RuntimeError(f"no status: {st!r}")
        return st["dps"]

    def read_state(self) -> FanState:
        if self._dev is None:
            return FanState()
        try:
            d = self._dps()
        except Exception as exc:  # noqa: BLE001
            return FanState(extra={"error": repr(exc)})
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
            extra={"dps": d})

    def _set(self, key: str, value) -> None:
        """One retry: the fan may still be closing someone else's connection (the Smart Life app's)."""
        for attempt in (1, 2):
            with self._lock:
                r = self._dev.set_value(self.DP[key], value)
            if not (isinstance(r, dict) and r.get("Error")):
                return
            if attempt == 2:
                raise RuntimeError(r["Error"])
            time.sleep(RETRY_S)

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
