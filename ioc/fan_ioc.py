#!/usr/bin/env python3
"""Hestia fan IOC: tower and pedestal fans as EPICS actuator PVs, through swappable vendor drivers.

One IOC for the device class, one PV group per fan (drivers/fan/). Design:
docs/design/devices-and-scenes.md.

PVs (prefix HES:<AREA>:FAN<n>:)
    PWR:VAL / PWR:RBV     1 = on, 0 = off
    SPD:VAL / SPD:RBV     speed 1..SPD:MAX
    OSC:VAL / OSC:RBV     oscillation, 1 = on
    MODE:VAL / MODE:RBV   normal | natural | sleep | auto
    TMR:VAL / TMR:RBV     the fan's OWN off timer, hours 1..TMR:MAX (RBV 0 = none)
    TEMP                  the fan's thermometer, deg C (biased warm by its motor)
    SPD:MAX               the fastest speed this fan has (4 or 5 for the OmniBreeze)
    TMR:MAX               the longest timer this fan has, hours (6 for the OmniBreeze 5M-F)
    STAT / DRV            on | off | offline | connecting | sim, and the driver id

Safe state (design D9): every remote "on" also starts the fan's own off timer
(HESTIA_FAN_AUTO_OFF_H, default 8 h, capped at the fan's TMR:MAX) if none is running, so a fan Hestia turned on turns itself off
even if the Obelisk dies. TMR:VAL can't cancel the timer (it refuses 0); the fan's button can.

Writes are refused unless HESTIA_FAN_CONTROL=1 (--sim turns it on).

Config (env):
    HESTIA_FANS               device specs (drivers/specs.py), default "RMB:FAN1=sim"
    HESTIA_FAN_CONTROL        "1" to allow writes
    HESTIA_FAN_AUTO_OFF_H     hours for the safe-state timer, default 8, capped at the fan's own max
    ...plus each driver's own secrets (drivers/fan/tuya.py: HESTIA_TUYA_ID_<TAG>, _KEY_<TAG>)

Usage
    python fan_ioc.py --sim
    python fan_ioc.py --list-pvs
    python fan_ioc.py --probe RMB:FAN1=tuya@<ip>       # connect, read once, print
                                                       # (a Tuya fan refuses while an IOC is connected)
    HESTIA_FAN_CONTROL=1 HESTIA_FANS="RMB:FAN1=tuya@<ip>" python fan_ioc.py
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import time

from caproto import AlarmSeverity, AlarmStatus, ChannelType
from caproto.server import PVGroup, pvproperty, run

from drivers.fan import DRIVERS, MODES, FanDriver, FanState, make_driver
from drivers.specs import Spec, parse_specs

DEFAULT_FANS = "RMB:FAN1=sim"
POLL_S = 5.0
SETTLE_S = (0.5, 1.5)
RECONNECT_S = 30.0


def auto_off_h(driver: FanDriver) -> int:
    """The safe-state timer: the configured hours, but never more than this fan's own timer has."""
    return max(1, min(driver.timer_max_h, int(os.environ.get("HESTIA_FAN_AUTO_OFF_H", "8"))))


def specs_from_env(sim: bool = False) -> list[Spec]:
    specs = parse_specs(os.environ.get("HESTIA_FANS", "") or DEFAULT_FANS)
    if sim:
        specs = [dataclasses.replace(s, driver="sim", host="") for s in specs]
    return specs


def _str(name, doc, **kw):
    return pvproperty(value="", name=name, dtype=ChannelType.STRING, doc=doc, **kw)


# NB: pinned UPPERCASE names and one alarm_group per :RBV, as in tv_ioc.py.
class Fan(PVGroup):
    stat = _str("STAT", "on | off | offline | connecting | sim", read_only=True)
    drv = _str("DRV", "driver id", read_only=True)
    pwr_rbv = pvproperty(value=0, name="PWR:RBV", alarm_group="pwr", read_only=True, doc="1 = on")
    spd_rbv = pvproperty(value=0, name="SPD:RBV", alarm_group="spd", read_only=True, doc="speed")
    osc_rbv = pvproperty(value=0, name="OSC:RBV", alarm_group="osc", read_only=True,
                         doc="1 = oscillating")
    mode_rbv = _str("MODE:RBV", "normal | natural | sleep | auto", alarm_group="mode",
                    read_only=True)
    tmr_rbv = pvproperty(value=0, name="TMR:RBV", alarm_group="tmr", read_only=True,
                         doc="hours on the fan's own off timer, 0 = none")
    temp = pvproperty(value=0.0, name="TEMP", alarm_group="temp", read_only=True, precision=1,
                      units="C", doc="the fan's own thermometer (motor-biased)")
    spd_max = pvproperty(value=5, name="SPD:MAX", read_only=True, doc="fastest speed")
    tmr_max = pvproperty(value=6, name="TMR:MAX", read_only=True, doc="longest off timer, hours")
    pwr_val = pvproperty(value=0, name="PWR:VAL", doc="1 = on (also starts the auto-off timer)")
    spd_val = pvproperty(value=1, name="SPD:VAL", doc="speed 1..SPD:MAX")
    osc_val = pvproperty(value=0, name="OSC:VAL", doc="1 = oscillate")
    mode_val = _str("MODE:VAL", "normal | natural | sleep | auto")
    tmr_val = pvproperty(value=0, name="TMR:VAL", doc="off timer, hours 1..TMR:MAX (0 is refused)")

    def __init__(self, *args, spec: Spec, driver: FanDriver, control: bool, **kwargs):
        super().__init__(*args, **kwargs)
        self.spec, self.driver, self.control = spec, driver, control
        self.kick = asyncio.Event()
        self.owes_timer = False             # Hestia turned it on, and its off timer isn't set yet
        self.offline_since: float | None = None
        self.reason = ""
        self.connections, self.connections_said = 0, 0.0

    def _log(self, msg: str) -> None:
        print(f"[fan {self.spec.area}:{self.spec.dev}] {msg}", flush=True)

    async def _command(self, what: str, fn, *args) -> bool:
        if not self.control:
            self._log(f"control disabled; would {what} (set HESTIA_FAN_CONTROL=1)")
            return False
        try:
            await asyncio.to_thread(fn, *args)
            self._log(what)
            return True
        except Exception as exc:  # noqa: BLE001 (a caput must never crash the IOC)
            self._log(f"{what} failed: {exc!r}")
            return False
        finally:
            self.kick.set()

    @pwr_val.putter
    async def pwr_val(self, instance, value):
        on = int(value) != 0
        if await self._command(f"power {'on' if on else 'off'}", self.driver.set_power, on):
            self.owes_timer = on
            if on:
                await self.ensure_timer()
        return int(on)

    async def ensure_timer(self) -> None:
        """D9: a remote "on" leaves the fan with its own off timer running. If the fan can't be read,
        set the timer anyway; if that fails too, the poll tries again until it has worked."""
        st = await asyncio.to_thread(self.driver.read_state)
        if st.reachable and st.timer_h:
            self.owes_timer = False
            return
        h = auto_off_h(self.driver)
        if await self._command(f"auto-off timer {h} h (safe state)", self.driver.set_timer, h):
            self.owes_timer = False

    @spd_val.putter
    async def spd_val(self, instance, value):
        speed = max(1, min(self.driver.max_speed, int(value)))
        await self._command(f"speed {speed}", self.driver.set_speed, speed)
        return speed

    @osc_val.putter
    async def osc_val(self, instance, value):
        on = int(value) != 0
        await self._command(f"oscillation {'on' if on else 'off'}", self.driver.set_osc, on)
        return int(on)

    @mode_val.putter
    async def mode_val(self, instance, value):
        mode = str(value).strip().lower()
        if mode not in MODES:
            self._log(f"mode {mode!r} refused; have {', '.join(MODES)}")
            return value
        await self._command(f"mode {mode}", self.driver.set_mode, mode)
        return mode

    @tmr_val.putter
    async def tmr_val(self, instance, value):
        hours = int(value)
        if hours < 1:
            self._log("timer cancel refused: the safe-state timer can only be cancelled at the fan")
            return value
        hours = min(self.driver.timer_max_h, hours)
        await self._command(f"timer {hours} h", self.driver.set_timer, hours)
        return hours

    async def _rbv(self, pv, value, default) -> None:
        if value is None:
            await pv.write(default, status=AlarmStatus.COMM, severity=AlarmSeverity.INVALID_ALARM)
        else:
            await pv.write(value, status=AlarmStatus.NO_ALARM, severity=AlarmSeverity.NO_ALARM)

    async def publish(self, st: FanState, sim: bool) -> None:
        r = st.reachable

        def get(v, conv=lambda x: x):
            return conv(v) if r and v is not None else None
        await self._rbv(self.pwr_rbv, get(st.on, int), 0)
        await self._rbv(self.spd_rbv, get(st.speed), 0)
        await self._rbv(self.osc_rbv, get(st.osc, int), 0)
        await self._rbv(self.mode_rbv, get(st.mode), "")
        await self._rbv(self.tmr_rbv, get(st.timer_h), 0)
        await self._rbv(self.temp, get(st.temp_c), 0.0)
        await self.stat.write("sim" if sim else "offline" if not r else "on" if st.on else "off")

    def note(self, st: FanState) -> None:
        """Log when the fan goes away, why, and when it comes back: once each, not every poll."""
        if not st.reachable:
            why = st.extra.get("error") or "no answer"
            if self.offline_since is None:
                self.offline_since = time.monotonic()
            if why != self.reason:
                self.reason = why
                self._log(f"offline: {why}")
            return
        if self.offline_since is not None:
            self._log(f"back after {(time.monotonic() - self.offline_since) / 60:.0f} min")
            self.offline_since, self.reason = None, ""
        n = st.extra.get("connections", 0)
        if n > self.connections and time.monotonic() - self.connections_said > 3600:
            self._log(f"connections opened since the start: {n}")
            self.connections, self.connections_said = n, time.monotonic()

    async def refresh(self, sim: bool) -> FanState:
        st = await asyncio.to_thread(self.driver.read_state)
        self.note(st)
        await self.publish(st, sim)
        return st

    async def loop(self, sim: bool) -> None:
        while True:
            try:
                await asyncio.to_thread(self.driver.connect)
                await self.drv.write(self.driver.describe()[:39])
                await self.spd_max.write(self.driver.max_speed)
                await self.tmr_max.write(self.driver.timer_max_h)
                self._log(f"connected: {self.driver.describe()} "
                          f"control={'ON' if self.control else 'read-only'}")
                break
            except Exception as exc:  # noqa: BLE001
                st = FanState(extra={"error": str(exc) or repr(exc)})
                self.note(st)
                await self.publish(st, sim)
                await asyncio.sleep(RECONNECT_S)
        while True:
            st = await self.refresh(sim)
            if self.owes_timer and st.reachable:
                if st.on:
                    await self.ensure_timer()
                else:
                    self.owes_timer = False
            try:
                await asyncio.wait_for(self.kick.wait(), timeout=POLL_S)
            except asyncio.TimeoutError:
                continue
            self.kick.clear()
            for delay in SETTLE_S:
                await asyncio.sleep(delay)
                await self.refresh(sim)


def build(specs: list[Spec], control: bool = False, env=None) -> tuple[dict, list[Fan]]:
    env = os.environ if env is None else env
    pvdb, groups = {}, []
    for s in specs:
        g = Fan(prefix=s.prefix, spec=s, control=control,
                driver=make_driver(s.driver, s.host, env, s.tag))
        pvdb.update(g.pvdb)
        groups.append(g)
    return pvdb, groups


def pv_table() -> list[str]:
    return sorted(build(specs_from_env())[0])


def probe(spec: Spec) -> None:
    drv = make_driver(spec.driver, spec.host, os.environ, spec.tag)
    drv.connect()
    print(json.dumps({"driver": drv.describe(), "max_speed": drv.max_speed, "timer_max_h": drv.timer_max_h,
                      "state": dataclasses.asdict(drv.read_state())}, indent=2, default=str))


def main(specs: list[Spec], control: bool, sim: bool) -> None:
    pvdb, groups = build(specs, control)
    interfaces = os.environ.get("EPICS_CAS_INTF_ADDR_LIST", "").split() or ["127.0.0.1"]
    print(f"[fan] serving {len(pvdb)} PVs for {', '.join(s.prefix + '*' for s in specs)}; "
          f"auto-off {', '.join(f'{g.spec.dev} {auto_off_h(g.driver)} h' for g in groups)}; "
          f"CA interfaces={interfaces}", flush=True)

    async def hook(*_a):
        for g in groups:
            asyncio.ensure_future(g.loop(sim))
    run(pvdb, interfaces=interfaces, startup_hook=hook)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list-pvs", action="store_true", help="print PV names and exit")
    ap.add_argument("--list-drivers", action="store_true", help="print driver names and exit")
    ap.add_argument("--sim", action="store_true", help="simulate every fan, writes enabled")
    ap.add_argument("--probe", metavar="SPEC", help="connect to one fan, read once, print, exit")
    args = ap.parse_args()
    if args.list_pvs:
        print("\n".join(pv_table()))
    elif args.list_drivers:
        print("\n".join(DRIVERS))
    elif args.probe:
        probe(parse_specs(args.probe)[0])
    else:
        ctl = args.sim or os.environ.get("HESTIA_FAN_CONTROL", "").lower() in ("1", "true", "yes", "on")
        try:
            main(specs_from_env(args.sim), control=ctl, sim=args.sim)
        except KeyboardInterrupt:
            pass
