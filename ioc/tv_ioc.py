#!/usr/bin/env python3
"""Hestia television IOC: any TV as EPICS actuator PVs, through a swappable vendor driver.

The TV is the device; this soft IOC is its driver's host (same role as printer_ioc.py). It follows
EPICS's asyn split:

    field:    the TV  <- vendor protocol ->  drivers/tv/<brand>.py   (TVDriver: power/volume/app/...)
    control:  this IOC  -> Channel Access  HES:<AREA>:TV<n>:<SIGNAL>  (brand-neutral PVs)

This file knows nothing about Samsung. It owns the control discipline:

  * Setpoint / readback pairs. Every :VAL write is followed by fresh reads (the TV takes ~1.5-2.5 s),
    and :RBV only ever shows what the TV reported, never an echo of the command.
  * Honest alarm severity. Each :RBV carries the driver's readback Quality: NO_ALARM = the TV said
    so; MINOR = last-known only (e.g. Samsung's input); INVALID = no readback on this hardware, or the
    TV is unreachable. Clients can tell "28" from "unknown".
  * Write gating. Commands are refused unless HESTIA_TV_CONTROL=1, so a stray caput can't grab it.

PVs (prefix HES:<AREA>:TV<n>:)
    PWR:VAL / PWR:RBV     1 = on, 0 = standby                      (RBV = panel state, not "port open")
    VOL:VAL / VOL:RBV     absolute volume 0-100
    VOL:STEP              signed nudge: +3 = three steps up (closed-loop where the driver can read)
    MUTE:VAL / MUTE:RBV   1 = muted, 0 = not
    SRC:VAL / SRC:RBV     input, e.g. HDMI1 / HDMI2 / TV / HOME
    APP:VAL / APP:RBV     app by display name (see APPS); RBV = app in front, "" for none
    KEY:VAL               remote key: power home back up down left right enter play pause stop menu
                          exit, or a raw vendor code (Samsung KEY_*)
    NOW                   what's on screen, e.g. "app:YouTube" / "home" (drivers.tv.derive_now_playing)
    STAT                  on | standby | offline | sim | connecting | error
    DRV / CAPS / APPS     driver id, capability=quality list, launchable apps

Config (env; keep tokens OUT of git, this repo is public):
    HESTIA_TV_HOST      TV IP (reserve it on the router!)
    HESTIA_TV_DRIVER    driver name (default samsung-tizen; --list-drivers)
    HESTIA_TV_CONTROL   "1" to allow writes; default read-only
    HESTIA_TV_AREA      PV area code, default LR
    ...plus the driver's own settings (see the driver module's docstring).

Usage
-----
    python tv_ioc.py --list-pvs
    python tv_ioc.py --sim                       # in-memory TV, every PV live, no hardware
    python tv_ioc.py --probe --tv 192.168.8.50   # connect + one read, print JSON, exit (new drivers!)
    HESTIA_TV_CONTROL=1 python tv_ioc.py --tv 192.168.8.50
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os

from caproto import AlarmSeverity, AlarmStatus, ChannelType
from caproto.server import PVGroup, pvproperty, run

from drivers.tv import (DRIVERS, Cap, Quality, Refused, TVDriver, TVState, Unsupported,
                        derive_now_playing, make_driver)

# --- configuration -----------------------------------------------------------
PREFIX = "HES"
AREA = os.environ.get("HESTIA_TV_AREA", "LR")   # the TV is in the living room (docs/NAMING.md)
INDEX = 1
DEFAULT_HOST = os.environ.get("HESTIA_TV_HOST", "")
DEFAULT_DRIVER = os.environ.get("HESTIA_TV_DRIVER", "samsung-tizen")
POLL_S = 5.0                 # steady-state readback period
SETTLE_S = (1.5, 2.5)        # after a command: re-read at +1.5 s and +4 s (TV settles in 1.5-2.5 s)
RECONNECT_S = 30.0

_SEVERITY = {Quality.EXACT: AlarmSeverity.NO_ALARM,
             Quality.LAST: AlarmSeverity.MINOR_ALARM,
             Quality.NONE: AlarmSeverity.INVALID_ALARM}


def _long_string(name: str, doc: str, **kw):
    """CA STRING is capped at 40 chars; lists (APPS, CAPS) need a CHAR waveform."""
    return pvproperty(value="", name=name, dtype=ChannelType.CHAR, max_length=256,
                      string_encoding="utf-8", read_only=True, doc=doc, **kw)


# NB: Channel Access is CASE-SENSITIVE and caproto uses the pvproperty attribute name as the PV
# suffix unless `name=` is pinned. Always pin uppercase, or clients silently won't find the PV.
class Television(PVGroup):
    """HES:<AREA>:TV<n>: a TV as PVs. Only the readback loop writes :RBV PVs; putters only command.

    NB: caproto gives every PV in a PVGroup ONE shared alarm unless `alarm_group` differs, so each
    :RBV gets its own group, or the last readback written sets everyone's severity.
    """
    # --- reads ---
    stat = pvproperty(value="connecting", name="STAT", dtype=ChannelType.STRING, read_only=True,
                      doc="on | standby | offline | sim | connecting | error")
    drv = pvproperty(value="", name="DRV", dtype=ChannelType.STRING, read_only=True,
                     doc="driver id, e.g. samsung-tizen <model>")
    caps = _long_string("CAPS", "capability=readback quality, e.g. volume=exact input=last")
    apps = _long_string("APPS", "apps APP:VAL can launch, comma-separated")
    now = pvproperty(value="unknown", name="NOW", dtype=ChannelType.STRING, read_only=True,
                     doc="what's on screen: off | home | app:<name> | input:<src> | unknown")
    pwr_rbv = pvproperty(value=0, name="PWR:RBV", alarm_group="pwr", read_only=True,
                         doc="panel power: 1 on, 0 standby")
    vol_rbv = pvproperty(value=0, name="VOL:RBV", alarm_group="vol", read_only=True,
                         doc="volume 0-100 as the TV reports")
    mute_rbv = pvproperty(value=0, name="MUTE:RBV", alarm_group="mute", read_only=True,
                          doc="1 = muted")
    src_rbv = pvproperty(value="", name="SRC:RBV", alarm_group="src", dtype=ChannelType.STRING,
                         read_only=True,
                         doc="input as reported (MINOR severity = last-known, not necessarily on screen)")
    app_rbv = pvproperty(value="", name="APP:RBV", alarm_group="app", dtype=ChannelType.STRING,
                         read_only=True, doc="app in the foreground, empty for none")

    # --- writes (gated; putters command, then kick the readback loop) ---
    pwr_val = pvproperty(value=0, name="PWR:VAL", doc="power: 1 on, 0 standby")
    vol_val = pvproperty(value=0, name="VOL:VAL", doc="absolute volume 0-100")
    vol_step = pvproperty(value=0, name="VOL:STEP", doc="signed volume nudge (+n up, -n down)")
    mute_val = pvproperty(value=0, name="MUTE:VAL", doc="1 = mute, 0 = unmute")
    src_val = pvproperty(value="", name="SRC:VAL", dtype=ChannelType.STRING,
                         doc="input: HDMI1..4 | TV | HOME")
    app_val = pvproperty(value="", name="APP:VAL", dtype=ChannelType.STRING,
                         doc="launch an app by name (see APPS)")
    key_val = pvproperty(value="", name="KEY:VAL", dtype=ChannelType.STRING,
                         doc="remote key: home/back/up/down/left/right/enter/... or a raw vendor code")

    driver: TVDriver | None = None   # set by main(); every call goes through _command / the loop
    control = False
    _kick: asyncio.Event | None = None

    async def _command(self, what: str, cap: Cap, fn, *args):
        """Run one driver command off-thread, with gating and honest logging, then kick readback."""
        if not self.control:
            print(f"[tv] control disabled; would {what} (set HESTIA_TV_CONTROL=1)", flush=True)
            return
        if self.driver is None or cap not in self.driver.caps:
            print(f"[tv] {what}: not supported by this driver/TV", flush=True)
            return
        try:
            await asyncio.to_thread(fn, *args)
            print(f"[tv] {what}", flush=True)
        except (Unsupported, Refused) as exc:
            print(f"[tv] {what} refused: {exc}", flush=True)
        except Exception as exc:  # noqa: BLE001 (a caput must never crash the IOC)
            print(f"[tv] {what} failed: {exc!r}", flush=True)
        if self._kick is not None:
            self._kick.set()

    @pwr_val.putter
    async def pwr_val(self, instance, value):
        on = int(value) != 0
        await self._command(f"power {'on' if on else 'off'}", Cap.POWER, self.driver.set_power, on)
        return value

    @vol_val.putter
    async def vol_val(self, instance, value):
        level = max(0, min(100, int(value)))
        await self._command(f"volume {level}", Cap.VOLUME, self.driver.set_volume, level)
        return level

    @vol_step.putter
    async def vol_step(self, instance, value):
        steps = int(value)
        if steps:
            await self._command(f"volume step {steps:+d}", Cap.VOLUME, self.driver.step_volume, steps)
        return value

    @mute_val.putter
    async def mute_val(self, instance, value):
        muted = int(value) != 0
        await self._command(f"mute {'on' if muted else 'off'}", Cap.MUTE, self.driver.set_mute, muted)
        return value

    @src_val.putter
    async def src_val(self, instance, value):
        src = str(value).strip()
        if src:
            await self._command(f"input {src}", Cap.INPUT, self.driver.set_input, src)
        return value

    @app_val.putter
    async def app_val(self, instance, value):
        app = str(value).strip()
        if app:
            await self._command(f"launch {app}", Cap.APP, self.driver.launch_app, app)
        return value

    @key_val.putter
    async def key_val(self, instance, value):
        key = str(value).strip()
        if key:
            await self._command(f"key {key}", Cap.KEYS, self.driver.send_key, key)
        return value

    # --- readback ---------------------------------------------------------------------------
    async def _rbv(self, pv, value, cap: Cap, default, reachable: bool):
        """Write one readback with severity from the driver's Quality for that capability."""
        quality = self.driver.caps.get(cap, Quality.NONE) if self.driver else Quality.NONE
        if not reachable or value is None:
            sev, status, value = AlarmSeverity.INVALID_ALARM, \
                (AlarmStatus.COMM if not reachable else AlarmStatus.UDF), default
        else:
            sev = _SEVERITY[quality]
            status = AlarmStatus.NO_ALARM if sev == AlarmSeverity.NO_ALARM else AlarmStatus.STATE
        await pv.write(value, status=status, severity=sev)

    async def publish(self, st: TVState):
        r = st.reachable
        await self._rbv(self.pwr_rbv, None if st.power is None else int(st.power), Cap.POWER, 0, r)
        await self._rbv(self.vol_rbv, st.volume, Cap.VOLUME, 0, r)
        await self._rbv(self.mute_rbv, None if st.mute is None else int(st.mute), Cap.MUTE, 0, r)
        await self._rbv(self.src_rbv, st.input, Cap.INPUT, "", r)
        # APP:RBV: "no app in front" is a real reading ("") when the TV is on and reachable.
        app = (st.app or "") if (r and st.power is not None) else None
        await self._rbv(self.app_rbv, app, Cap.APP, "", r)
        try:
            now = derive_now_playing(st)
        except NotImplementedError:
            now = "TODO derive_now_playing"
        await self.now.write(str(now)[:39])
        if self.stat.value != "sim":
            await self.stat.write("offline" if not r else "on" if st.power else
                                  "standby" if st.power is False else "unknown")


def build() -> tuple[dict, Television]:
    group = Television(prefix=f"{PREFIX}:{AREA}:TV{INDEX}:")
    return group.pvdb, group


def pv_table() -> list[str]:
    _pvdb, group = build()
    return sorted(group.pvdb)


def _caps_text(driver: TVDriver) -> str:
    return " ".join(f"{c.value}={q.value}" for c, q in driver.caps.items())


async def tv_loop(group: Television, sim: bool) -> None:
    """Connect (retry forever), then poll readbacks every POLL_S, or right after a command."""
    group._kick = asyncio.Event()
    driver = group.driver
    while True:
        try:
            await group.stat.write("sim" if sim else "connecting")
            await asyncio.to_thread(driver.connect)
            await group.drv.write(driver.describe()[:39])
            await group.caps.write(_caps_text(driver))
            await group.apps.write(", ".join(driver.apps()))
            print(f"[tv] connected: {driver.describe()} | {_caps_text(driver)} | apps: "
                  f"{', '.join(driver.apps()) or '-'} | control={'ON' if group.control else 'read-only'}",
                  flush=True)
            break
        except Exception as exc:  # noqa: BLE001 (TV off the LAN, pairing declined, ...)
            await group.stat.write("error" if not sim else "sim")
            await group.publish(TVState())
            print(f"[tv] connect failed ({exc!r}); retry in {RECONNECT_S:.0f}s", flush=True)
            await asyncio.sleep(RECONNECT_S)

    while True:
        try:
            await group.publish(await asyncio.to_thread(driver.read_state))
        except Exception as exc:  # noqa: BLE001
            print(f"[tv] read failed: {exc!r}", flush=True)
            await group.publish(TVState())
        try:
            await asyncio.wait_for(group._kick.wait(), timeout=POLL_S)
        except asyncio.TimeoutError:
            continue
        group._kick.clear()
        for delay in SETTLE_S:          # a command just went out: watch it land
            await asyncio.sleep(delay)
            try:
                await group.publish(await asyncio.to_thread(driver.read_state))
            except Exception as exc:  # noqa: BLE001
                print(f"[tv] read failed: {exc!r}", flush=True)


def probe(driver: TVDriver) -> None:
    """--probe: connect + one read, as JSON. The first thing to run when writing a new driver."""
    driver.connect()
    st = driver.read_state()
    print(json.dumps({"driver": driver.describe(), "caps": {c.value: q.value for c, q in driver.caps.items()},
                      "apps": driver.apps(), "state": dataclasses.asdict(st)}, indent=2, default=str))
    try:
        print("NOW:", derive_now_playing(st))
    except NotImplementedError:
        print("NOW: (derive_now_playing not written yet)")


def main(driver: TVDriver, control: bool, sim: bool) -> None:
    pvdb, group = build()
    group.driver, group.control = driver, control
    interfaces = os.environ.get("EPICS_CAS_INTF_ADDR_LIST", "").split() or ["127.0.0.1"]
    print(f"[tv] serving {len(pvdb)} PVs at {PREFIX}:{AREA}:TV{INDEX}:*; driver={driver.name} "
          f"host={driver.host or '-'}; CA interfaces={interfaces}.", flush=True)

    async def hook(*_a):
        asyncio.ensure_future(tv_loop(group, sim))
    run(pvdb, interfaces=interfaces, startup_hook=hook)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list-pvs", action="store_true", help="print PV names and exit")
    ap.add_argument("--list-drivers", action="store_true", help="print driver names and exit")
    ap.add_argument("--sim", action="store_true", help="in-memory TV (the 'sim' driver), writes enabled")
    ap.add_argument("--tv", metavar="HOST", nargs="?", const=DEFAULT_HOST,
                    help=f"talk to a real TV (default {DEFAULT_HOST or '<set HESTIA_TV_HOST>'})")
    ap.add_argument("--driver", default=DEFAULT_DRIVER, help=f"TV driver (default {DEFAULT_DRIVER})")
    ap.add_argument("--probe", action="store_true", help="with --tv: connect, read once, print, exit")
    args = ap.parse_args()

    if args.list_pvs:
        print("\n".join(pv_table()))
    elif args.list_drivers:
        print("\n".join(DRIVERS))
    elif args.tv is not None:
        if not args.tv:
            raise SystemExit("set HESTIA_TV_HOST or pass --tv <ip>")
        drv = make_driver(args.driver, args.tv, os.environ)
        if args.probe:
            probe(drv)
        else:
            ctl = os.environ.get("HESTIA_TV_CONTROL", "").lower() in ("1", "true", "yes", "on")
            try:
                main(drv, control=ctl, sim=False)
            except KeyboardInterrupt:
                pass
    else:
        if not args.sim:
            print("[tv] no --tv given: running the sim driver (pass --tv <ip> for a real TV)", flush=True)
        try:
            main(make_driver("sim", "", os.environ), control=True, sim=True)
        except KeyboardInterrupt:
            pass
