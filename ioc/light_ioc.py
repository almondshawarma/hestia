#!/usr/bin/env python3
"""Hestia light IOC: dimmable lights (string lights on a smart dimmer, lamps) as EPICS actuator PVs.

One IOC for the whole device class, one PV group per light, each through a swappable vendor driver
(drivers/light/). Design: docs/design/devices-and-scenes.md.

PVs (prefix HES:<AREA>:<DEV><n>:, e.g. HES:RMB:GLOBE1:)
    PWR:VAL / PWR:RBV    1 = on, 0 = off
    BRT:VAL / BRT:RBV    brightness 1-100 %, on the light's calibrated range (curve.py)
    LVL                  the device's own level 1-100 (what the dimmer reports, for the sweep)
    STAT                 on | off | offline | connecting | sim
    DRV                  driver id, e.g. "kasa KP405(US)"

The control discipline is tv_ioc.py's: a :VAL write commands, then the loop re-reads; :RBV only
ever shows what the device reported, with INVALID severity while it's unreachable. Writes are
refused unless HESTIA_LIGHT_CONTROL=1 (the --sim run turns it on).

Config (env):
    HESTIA_LIGHTS            device specs (drivers/specs.py), default "RMB:GLOBE1=sim"
    HESTIA_LIGHT_CONTROL     "1" to allow writes
    HESTIA_KASA_USERNAME/_PASSWORD   only for Kasa firmware that asks (keep in .env, never git)

Usage
    python light_ioc.py --sim                         # every light simulated
    python light_ioc.py --list-pvs
    python light_ioc.py --probe RMB:GLOBE1=kasa@<ip>      # connect, read once, print
    HESTIA_LIGHT_CONTROL=1 HESTIA_LIGHTS="RMB:GLOBE1=kasa@<ip>#4-100" python light_ioc.py
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os

from caproto import AlarmSeverity, AlarmStatus, ChannelType
from caproto.server import PVGroup, pvproperty, run

from drivers.light import DRIVERS, LightDriver, LightState, make_driver, to_device, to_percent
from drivers.specs import Spec, parse_specs

DEFAULT_LIGHTS = "RMB:GLOBE1=sim"
POLL_S = 5.0              # steady-state readback period: an outside change shows within 10 s (D4)
SETTLE_S = (0.3, 1.0)     # after a command: re-read at +0.3 s and +1.3 s
RECONNECT_S = 30.0


def specs_from_env(sim: bool = False) -> list[Spec]:
    specs = parse_specs(os.environ.get("HESTIA_LIGHTS", "") or DEFAULT_LIGHTS)
    if sim:
        specs = [dataclasses.replace(s, driver="sim", host="") for s in specs]
    return specs


# NB: pin every PV name in UPPERCASE (CA is case-sensitive), and give each :RBV its own
# alarm_group (caproto shares one alarm across a PVGroup otherwise). See tv_ioc.py.
class Light(PVGroup):
    stat = pvproperty(value="connecting", name="STAT", dtype=ChannelType.STRING, read_only=True,
                      doc="on | off | offline | connecting | sim")
    drv = pvproperty(value="", name="DRV", dtype=ChannelType.STRING, read_only=True,
                     doc="driver id")
    pwr_rbv = pvproperty(value=0, name="PWR:RBV", alarm_group="pwr", read_only=True,
                         doc="1 = on, as the device reports")
    brt_rbv = pvproperty(value=0, name="BRT:RBV", alarm_group="brt", read_only=True,
                         doc="brightness 1-100 %, from the device's level")
    lvl = pvproperty(value=0, name="LVL", alarm_group="lvl", read_only=True,
                     doc="the device's own level 1-100, before the curve")
    pwr_val = pvproperty(value=0, name="PWR:VAL", doc="1 = on, 0 = off")
    brt_val = pvproperty(value=100, name="BRT:VAL", doc="brightness 1-100 % (doesn't switch it on)")

    def __init__(self, *args, spec: Spec, driver: LightDriver, control: bool, **kwargs):
        super().__init__(*args, **kwargs)
        self.spec, self.driver, self.control = spec, driver, control
        self.kick = asyncio.Event()
        self.last_pct: int | None = None    # last BRT:VAL sent, while the device holds its level

    def _log(self, msg: str) -> None:
        print(f"[light {self.spec.area}:{self.spec.dev}] {msg}", flush=True)

    async def _command(self, what: str, fn, *args) -> None:
        if not self.control:
            self._log(f"control disabled; would {what} (set HESTIA_LIGHT_CONTROL=1)")
            return
        try:
            await asyncio.to_thread(fn, *args)
            self._log(what)
        except Exception as exc:  # noqa: BLE001 (a caput must never crash the IOC)
            self._log(f"{what} failed: {exc!r}")
        self.kick.set()

    @pwr_val.putter
    async def pwr_val(self, instance, value):
        on = int(value) != 0
        await self._command(f"power {'on' if on else 'off'}", self.driver.set_power, on)
        return int(on)

    @brt_val.putter
    async def brt_val(self, instance, value):
        pct = max(1, min(100, int(value)))
        level = to_device(pct, self.spec.lo, self.spec.hi)
        self.last_pct = pct
        await self._command(f"brightness {pct}% (device {level})", self.driver.set_level, level)
        return pct

    async def _rbv(self, pv, value, default) -> None:
        if value is None:
            await pv.write(default, status=AlarmStatus.COMM, severity=AlarmSeverity.INVALID_ALARM)
        else:
            await pv.write(value, status=AlarmStatus.NO_ALARM, severity=AlarmSeverity.NO_ALARM)

    def percent(self, level: int) -> int:
        """BRT:RBV. If the device still reports exactly the level the last BRT:VAL mapped to, that
        percentage is what it confirmed; otherwise (the app, the button) convert its level."""
        lo, hi = self.spec.lo, self.spec.hi
        if self.last_pct is not None and to_device(self.last_pct, lo, hi) == level:
            return self.last_pct
        self.last_pct = None
        return to_percent(level, lo, hi)

    async def publish(self, st: LightState, sim: bool) -> None:
        r = st.reachable
        await self._rbv(self.pwr_rbv, int(st.on) if r and st.on is not None else None, 0)
        level = st.level if r else None
        await self._rbv(self.lvl, level, 0)
        await self._rbv(self.brt_rbv, None if level is None else self.percent(level), 0)
        await self.stat.write("sim" if sim else "offline" if not r else
                              "on" if st.on else "off")

    async def loop(self, sim: bool) -> None:
        """Connect (retry forever), then poll every POLL_S, or right after a command."""
        while True:
            try:
                await asyncio.to_thread(self.driver.connect)
                await self.drv.write(self.driver.describe()[:39])
                self._log(f"connected: {self.driver.describe()} range {self.spec.lo}-{self.spec.hi} "
                          f"control={'ON' if self.control else 'read-only'}")
                break
            except Exception as exc:  # noqa: BLE001
                await self.publish(LightState(), sim)
                self._log(f"connect failed ({exc!r}); retry in {RECONNECT_S:.0f}s")
                await asyncio.sleep(RECONNECT_S)
        while True:
            st = await asyncio.to_thread(self.driver.read_state)
            await self.publish(st, sim)
            if not st.reachable and not sim:
                try:                       # e.g. the dimmer rebooted: a fresh connection
                    await asyncio.to_thread(self.driver.connect)
                except Exception:  # noqa: BLE001
                    pass
            try:
                await asyncio.wait_for(self.kick.wait(), timeout=POLL_S)
            except asyncio.TimeoutError:
                continue
            self.kick.clear()
            for delay in SETTLE_S:
                await asyncio.sleep(delay)
                await self.publish(await asyncio.to_thread(self.driver.read_state), sim)


def build(specs: list[Spec], control: bool = False, env=None) -> tuple[dict, list[Light]]:
    env = os.environ if env is None else env
    pvdb, groups = {}, []
    for s in specs:
        g = Light(prefix=s.prefix, spec=s, control=control,
                  driver=make_driver(s.driver, s.host, env, s.tag))
        pvdb.update(g.pvdb)
        groups.append(g)
    return pvdb, groups


def pv_table() -> list[str]:
    """Every PV this IOC would serve with the current env (the gateway's catalog uses this)."""
    return sorted(build(specs_from_env())[0])


def probe(spec: Spec) -> None:
    drv = make_driver(spec.driver, spec.host, os.environ, spec.tag)
    drv.connect()
    st = drv.read_state()
    print(json.dumps({"driver": drv.describe(), "state": dataclasses.asdict(st),
                      "range": [spec.lo, spec.hi]}, indent=2, default=str))


def main(specs: list[Spec], control: bool, sim: bool) -> None:
    pvdb, groups = build(specs, control)
    interfaces = os.environ.get("EPICS_CAS_INTF_ADDR_LIST", "").split() or ["127.0.0.1"]
    print(f"[light] serving {len(pvdb)} PVs for {', '.join(s.prefix + '*' for s in specs)}; "
          f"CA interfaces={interfaces}", flush=True)

    async def hook(*_a):
        for g in groups:
            asyncio.ensure_future(g.loop(sim))
    run(pvdb, interfaces=interfaces, startup_hook=hook)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list-pvs", action="store_true", help="print PV names and exit")
    ap.add_argument("--list-drivers", action="store_true", help="print driver names and exit")
    ap.add_argument("--sim", action="store_true", help="simulate every light, writes enabled")
    ap.add_argument("--probe", metavar="SPEC", help="connect to one light, read once, print, exit")
    args = ap.parse_args()
    if args.list_pvs:
        print("\n".join(pv_table()))
    elif args.list_drivers:
        print("\n".join(DRIVERS))
    elif args.probe:
        probe(parse_specs(args.probe)[0])
    else:
        sim = args.sim
        ctl = sim or os.environ.get("HESTIA_LIGHT_CONTROL", "").lower() in ("1", "true", "yes", "on")
        try:
            main(specs_from_env(sim), control=ctl, sim=sim)
        except KeyboardInterrupt:
            pass
