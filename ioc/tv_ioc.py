#!/usr/bin/env python3
"""Hestia television IOC — a Samsung Tizen smart TV as EPICS actuator PVs.

The TV is the device; this soft IOC is its driver (same pattern as printer_ioc.py / switch_ioc.py).
Control is *local* — no Samsung cloud. On the LAN the set runs a WebSocket "smart remote" endpoint
(port 8002, TLS) that accepts remote-key events and app launches; the `samsungtvws` library speaks
it. The first connect pops an on-screen "Allow?" prompt on the TV and hands back a token — persist
it (HESTIA_TV_TOKEN_FILE) so we don't re-prompt every restart. Keep that token OUT of git.

    field:    Samsung Tizen TV  ←(WebSocket remote / Wake-on-LAN)→  this IOC
    control:  this IOC          →   Channel Access  HES:<AREA>:TV<n>:<SIGNAL>

The one asymmetry worth knowing (and why power is two mechanisms):
  * power **off** → the TV is reachable, so we send the power key over the WebSocket.
  * power **on**  → a fully-off Tizen set drops its WebSocket, so keys can't reach it. We wake it
    with a Wake-on-LAN magic packet to its MAC — which only works if the TV has network standby
    enabled (Settings → General/System → Power & Energy → "Network Standby" / "Power On with
    Mobile"). Without that + a reserved DHCP lease, on-from-cold is impossible over IP. Set
    HESTIA_TV_MAC or PWR:VAL=1 from cold silently no-ops.

Absolute volume / source / a real power read-back need the Samsung *SmartThings* cloud API (the
local WS remote is fire-and-forget keys, no state read). So here VOL is a signed *nudge* (key
presses), SRC/APP/KEY are passthroughs, and PWR:RBV is a reachability probe (WS port open ≈ on),
not a truth from the panel. Wire SmartThings later if you want true read-backs (docs/…).

Writes are gated behind `enable_control` so a stray caput can't grab the remote — same guard as the
printer IOC.

Config (env; keep secrets/tokens OUT of git — public repo):
    HESTIA_TV_HOST         TV IP (reserve it on the router!)          e.g. 192.168.8.55
    HESTIA_TV_MAC          TV MAC for Wake-on-LAN power-on            e.g. a1:b2:c3:d4:e5:f6
    HESTIA_TV_TOKEN_FILE   where to persist the pairing token         default ./.tv_token (gitignore)
    HESTIA_TV_NAME         client name shown on the TV auth prompt    default "Hestia"
    HESTIA_TV_CONTROL      "1" to allow writes (keys/power); default read-only
    HESTIA_TV_AREA         PV area code                               default LR (living room)

Usage
-----
    python tv_ioc.py --list-pvs
    python tv_ioc.py --sim                                  # no TV/creds: writes just log + echo
    HESTIA_TV_MAC=a1:b2:c3:d4:e5:f6 HESTIA_TV_CONTROL=1 python tv_ioc.py --tv 192.168.8.55
"""
from __future__ import annotations

import argparse
import asyncio
import os
import socket
import time

from caproto import ChannelType
from caproto.server import PVGroup, pvproperty, run

# --- configuration -----------------------------------------------------------
PREFIX = "HES"
AREA = os.environ.get("HESTIA_TV_AREA", "LR")   # the TV is in the living room (docs/NAMING.md)
INDEX = 1
DEFAULT_HOST = os.environ.get("HESTIA_TV_HOST", "")
WS_PORT = 8002          # Tizen secure WebSocket remote; open ≈ TV awake
PROBE_S = 5.0           # how often to refresh PWR:RBV/STAT

# SRC:VAL word -> remote key. Tizen has no clean "select HDMI2" over the WS remote, so these are the
# reliable ones; anything else, use KEY:VAL with a raw KEY_* code.
_SRC_KEYS = {"hdmi": "KEY_HDMI", "tv": "KEY_TV", "home": "KEY_HOME", "source": "KEY_SOURCE"}


def _send_wol(mac: str) -> None:
    """Broadcast a Wake-on-LAN magic packet to `mac` (no extra dependency)."""
    hexmac = mac.replace(":", "").replace("-", "").strip()
    if len(hexmac) != 12:
        raise ValueError(f"bad MAC {mac!r}")
    packet = b"\xff" * 6 + bytes.fromhex(hexmac) * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(packet, ("255.255.255.255", 9))


def _reachable(host: str, port: int = WS_PORT, timeout: float = 1.0) -> bool:
    """TCP-connect probe: a Tizen TV closes its remote port when off, so open ≈ awake."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# NB: Channel Access is CASE-SENSITIVE and caproto uses the pvproperty attribute name as the PV
# suffix unless `name=` is pinned — always pin uppercase, or clients silently won't find the PV.
class Television(PVGroup):
    """HES:<AREA>:TV<n>: — a Samsung Tizen TV as PVs.

    Writes follow the setpoint convention loosely: PWR:VAL commands power (on=WoL / off=key), PWR:RBV
    is a reachability read-back (trust it only as "the TV answers on the LAN"). VOL:VAL is a signed
    nudge (+3 = three volume-up keys); MUTE:VAL toggles; SRC/APP/KEY are passthroughs. The loop only
    ever writes the *read* PVs — never echoes a command PV back (that would re-fire the putter).
    """
    # --- reads ---
    pwr_rbv = pvproperty(value=0, name="PWR:RBV", read_only=True,
                         doc="TV reachable on the LAN (1 ≈ awake; WS port open). Not a panel truth.")
    stat    = pvproperty(value="unknown", name="STAT", dtype=ChannelType.STRING, read_only=True,
                         doc="on | off | sim | disconnected")

    # --- writes (gated behind enable_control; putters no-op-log when control is off) ---
    pwr_val = pvproperty(value=0, name="PWR:VAL",
                         doc="power command: 1 = on (Wake-on-LAN), 0 = off (power key)")
    vol_val = pvproperty(value=0, name="VOL:VAL",
                         doc="volume nudge, signed steps: +n sends n up-keys, -n sends n down-keys")
    mute_val = pvproperty(value=0, name="MUTE:VAL", doc="mute toggle (any write sends KEY_MUTE)")
    src_val = pvproperty(value="", name="SRC:VAL", dtype=ChannelType.STRING,
                         doc="input source: hdmi | tv | home | source")
    app_val = pvproperty(value="", name="APP:VAL", dtype=ChannelType.STRING,
                         doc="launch app by Tizen app id (e.g. 3201907018807 = Netflix) or known name")
    key_val = pvproperty(value="", name="KEY:VAL", dtype=ChannelType.STRING,
                         doc="raw remote key passthrough, e.g. KEY_HOME / KEY_VOLUP / KEY_RETURN")

    # set by the source loop
    _remote = None       # live samsungtvws remote (or None)
    _host = ""
    _mac = ""
    _control = False
    _sim = False

    # known app names -> Tizen app ids (extend as you use them; `KEY:` covers everything else)
    _APPS = {"netflix": "3201907018807", "youtube": "111299001912",
             "primevideo": "3201512006785", "disney+": "3201901017640", "spotify": "3201606009684"}

    async def _require_control(self, what: str):
        if self._sim:
            print(f"[tv:sim] would {what}", flush=True)
            return "SIM"
        if self._remote is None and not (what.startswith("power on") and self._mac):
            print(f"[tv] not connected; {what} ignored", flush=True)
            return None
        if not self._control:
            print(f"[tv] control disabled; would {what} (set HESTIA_TV_CONTROL=1 to enable)", flush=True)
            return None
        return self._remote or "WOL"

    async def _send_key(self, key: str) -> None:
        """Send one remote key over the WebSocket (off-thread; the client is blocking)."""
        r = self._remote
        if r is None:
            raise RuntimeError("remote not connected")
        await asyncio.to_thread(r.send_key, key)

    @pwr_val.putter
    async def pwr_val(self, instance, value):
        on = int(value) != 0
        gate = await self._require_control(f"power {'on' if on else 'off'}")
        if gate in (None,):
            return value
        if gate == "SIM":
            await self.pwr_rbv.write(1 if on else 0)
            await self.stat.write("on" if on else "off")
            return value
        try:
            if on:
                if not self._mac:
                    print("[tv] power on needs HESTIA_TV_MAC (Wake-on-LAN); ignored", flush=True)
                else:
                    await asyncio.to_thread(_send_wol, self._mac)
                    print(f"[tv] WoL -> {self._mac}", flush=True)
            else:
                await self._send_key("KEY_POWER")
                print("[tv] power off (KEY_POWER)", flush=True)
        except Exception as exc:  # noqa: BLE001 (a caput shouldn't crash the IOC)
            print(f"[tv] power {'on' if on else 'off'} failed: {exc!r}", flush=True)
        return value

    @vol_val.putter
    async def vol_val(self, instance, value):
        steps = int(value)
        gate = await self._require_control(f"volume nudge {steps:+d}")
        if gate in (None, "SIM"):
            return value
        key = "KEY_VOLUP" if steps > 0 else "KEY_VOLDOWN"
        try:
            for _ in range(abs(steps)):
                await self._send_key(key)
            print(f"[tv] volume {steps:+d}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[tv] volume failed: {exc!r}", flush=True)
        return value

    @mute_val.putter
    async def mute_val(self, instance, value):
        gate = await self._require_control("mute toggle")
        if gate in (None, "SIM"):
            return value
        try:
            await self._send_key("KEY_MUTE"); print("[tv] mute toggle", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[tv] mute failed: {exc!r}", flush=True)
        return value

    @src_val.putter
    async def src_val(self, instance, value):
        word = str(value).strip().lower()
        key = _SRC_KEYS.get(word)
        if key is None:
            print(f"[tv] unknown SRC:VAL {value!r} (use {'/'.join(_SRC_KEYS)}); use KEY:VAL for raw", flush=True)
            return value
        gate = await self._require_control(f"source {word}")
        if gate in (None, "SIM"):
            return value
        try:
            await self._send_key(key); print(f"[tv] source -> {word} ({key})", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[tv] source failed: {exc!r}", flush=True)
        return value

    @app_val.putter
    async def app_val(self, instance, value):
        raw = str(value).strip()
        app_id = self._APPS.get(raw.lower(), raw)
        gate = await self._require_control(f"launch app {raw}")
        if gate in (None, "SIM"):
            return value
        try:
            await asyncio.to_thread(self._remote.run_app, app_id)
            print(f"[tv] launch app {raw} ({app_id})", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[tv] launch app failed: {exc!r}", flush=True)
        return value

    @key_val.putter
    async def key_val(self, instance, value):
        key = str(value).strip()
        if not key.startswith("KEY_"):
            print(f"[tv] KEY:VAL should be a KEY_* code, got {value!r}", flush=True)
            return value
        gate = await self._require_control(f"key {key}")
        if gate in (None, "SIM"):
            return value
        try:
            await self._send_key(key); print(f"[tv] key {key}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[tv] key failed: {exc!r}", flush=True)
        return value


def build() -> tuple[dict, Television]:
    group = Television(prefix=f"{PREFIX}:{AREA}:TV{INDEX}:")
    return group.pvdb, group


def pv_table() -> list[str]:
    _pvdb, group = build()
    return sorted(group.pvdb)


async def tv_loop(group: Television, host: str, mac: str, control: bool) -> None:
    """Connect the WebSocket remote (reconnect forever) and keep PWR:RBV/STAT fresh."""
    try:
        from samsungtvws import SamsungTVWS  # lazy so --sim/--list-pvs need no samsungtvws
    except ImportError:
        # Don't SystemExit here — this runs as a task and would take the whole CA server down. Keep
        # serving PVs (read-only) and say why, the way the rest of Hestia degrades gracefully.
        await group.stat.write("no samsungtvws")
        print("[tv] samsungtvws not installed → `python -m pip install samsungtvws` (or use --sim); "
              "serving PVs but TV control is disabled.", flush=True)
        return

    token_file = os.environ.get("HESTIA_TV_TOKEN_FILE", os.path.join(os.getcwd(), ".tv_token"))
    name = os.environ.get("HESTIA_TV_NAME", "Hestia")
    group._host, group._mac, group._control = host, mac, control

    while True:
        try:
            up = await asyncio.to_thread(_reachable, host)
            if up and group._remote is None:
                # connecting pops an "Allow?" prompt on the TV the first time; token_file persists it.
                remote = await asyncio.to_thread(
                    lambda: SamsungTVWS(host=host, port=WS_PORT, token_file=token_file, name=name))
                group._remote = remote
                print(f"[tv] connected {host} (control={'ON' if control else 'read-only'})", flush=True)
            elif not up:
                group._remote = None
            await group.pwr_rbv.write(1 if up else 0)
            await group.stat.write("on" if up else "off")
        except Exception as exc:  # noqa: BLE001 (survive reboots / auth declines / blips)
            group._remote = None
            await group.stat.write("disconnected")
            print(f"[tv] {host} error ({exc!r}); retry", flush=True)
        await asyncio.sleep(PROBE_S)


async def sim_loop(group: Television) -> None:
    """No TV/creds: putters just log + echo. Toggle PWR:RBV so the GUI/historian have something."""
    print("[tv] SIM mode: writes log + echo, no samsungtvws needed.", flush=True)
    group._sim = True
    await group.stat.write("sim")
    while True:
        await asyncio.sleep(3600)


def _startup_hook(coro, *args):
    async def hook(*_a):
        asyncio.ensure_future(coro(*args))
    return hook


def main(sim: bool = False, tv_host: str | None = None) -> None:
    pvdb, group = build()
    interfaces = os.environ.get("EPICS_CAS_INTF_ADDR_LIST", "").split() or ["127.0.0.1"]
    if tv_host:
        mac = os.environ.get("HESTIA_TV_MAC", "")
        control = os.environ.get("HESTIA_TV_CONTROL", "").lower() in ("1", "true", "yes", "on")
        if not mac:
            print("[tv] no HESTIA_TV_MAC set — power-on (Wake-on-LAN) will be unavailable.", flush=True)
        source, hook = f"TV {tv_host} ({'control' if control else 'read-only'})", \
            _startup_hook(tv_loop, group, tv_host, mac, control)
    else:
        source, hook = "SIM (default; pass --tv <ip> for the real TV)", _startup_hook(sim_loop, group)
    print(f"[tv] serving {len(pvdb)} PVs at {PREFIX}:{AREA}:TV{INDEX}:*; "
          f"source={source}; CA interfaces={interfaces}.", flush=True)
    run(pvdb, interfaces=interfaces, startup_hook=hook)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--list-pvs", action="store_true", help="print PV names and exit")
    ap.add_argument("--sim", action="store_true", help="writes log + echo (no TV/samsungtvws)")
    ap.add_argument("--tv", metavar="HOST", nargs="?", const=DEFAULT_HOST,
                    help=f"talk to a real Samsung Tizen TV (default {DEFAULT_HOST or '<set HESTIA_TV_HOST>'}; "
                         f"power-on needs HESTIA_TV_MAC)")
    args = ap.parse_args()
    if args.list_pvs:
        print("\n".join(pv_table()))
    elif args.tv is not None:
        if not args.tv:
            raise SystemExit("set HESTIA_TV_HOST or pass --tv <ip>")
        try:
            main(tv_host=args.tv)
        except KeyboardInterrupt:
            pass
    else:
        try:
            main(sim=args.sim)
        except KeyboardInterrupt:
            pass
