#!/usr/bin/env python3
"""Hestia 3D-printer IOC — bridges an Elegoo Centauri Carbon 2 to EPICS Channel Access.

The printer is the device; this soft IOC is its driver (same pattern as puck_ioc.py). It talks to
the CC2 over the LAN via the `pycentauri` library — the CC2 speaks JSON-RPC over its own local MQTT
broker (:1883) with an *access code* from the printer's touchscreen (which is why a raw MQTT
connect gets rc=5). No cloud. Telemetry becomes read PVs; job/temperature control becomes write
PVs, gated behind `enable_control` so a stray caput can't touch a live print by accident.

    field:    Elegoo CC2  →  pycentauri (local MQTT/JSON-RPC)  →  this IOC
    control:  this IOC     →  Channel Access  HES:<AREA>:PRINT<n>:<SIGNAL>

Config (env; keep the access code OUT of git — public repo):
    HESTIA_PRINTER_HOST         printer IP (default 192.168.8.223 — reserve it on the router!)
    HESTIA_PRINTER_ACCESS_CODE  the code from the printer touchscreen (network/connectivity)
    HESTIA_PRINTER_CONTROL      "1" to allow writes (pause/stop/setpoints); default read-only
    HESTIA_PRINTER_AREA         PV area code (default LR — the printer lives in the living room;
                                see docs/NAMING.md)

Usage
-----
    python printer_ioc.py --list-pvs
    python printer_ioc.py --sim                              # synthetic job, no printer/creds
    HESTIA_PRINTER_ACCESS_CODE=Ab3dEf python printer_ioc.py --cc2 192.168.8.223
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time

from caproto import ChannelType
from caproto.server import PVGroup, pvproperty, run

# --- configuration -----------------------------------------------------------
PREFIX = "HES"
AREA = os.environ.get("HESTIA_PRINTER_AREA", "LR")   # printer is in the living room (docs/NAMING.md)
INDEX = 1
DEFAULT_HOST = os.environ.get("HESTIA_PRINTER_HOST", "192.168.8.223")
POLL_S = 2.0


class Printer(PVGroup):
    """HES:<AREA>:PRINT<n>: — an FDM printer as PVs.

    Reads are live telemetry. Writes follow the setpoint/readback convention (docs/NAMING.md):
    NOZ:VAL is the *command* (a caput calls set_temperatures), NOZ:RBV is the measured temperature
    (trust this one), NOZ:TGT is the target the printer is actively holding. Same for BED. CMD:VAL
    is job control, SPD:VAL the speed mode. The loop never writes the command PVs — caproto fires a
    pvproperty putter on internal writes too, so echoing the target into NOZ:VAL would re-command
    the printer every poll; that's what NOZ:TGT (read-only) is for.
    """
    # --- reads ---
    stat   = pvproperty(value="idle", name="STAT", dtype=ChannelType.STRING, read_only=True,
                        doc="machine state (idle/printing/…; raw code shown as state:<n> until mapped)")
    prog   = pvproperty(value=0.0, name="PROG", units="%", precision=1, read_only=True)
    noz_rbv = pvproperty(value=0.0, name="NOZ:RBV", units="degC", precision=1, read_only=True,
                         doc="measured nozzle temperature")
    noz_tgt = pvproperty(value=0.0, name="NOZ:TGT", units="degC", precision=1, read_only=True,
                         doc="active nozzle target the printer is holding")
    bed_rbv = pvproperty(value=0.0, name="BED:RBV", units="degC", precision=1, read_only=True,
                         doc="measured bed temperature")
    bed_tgt = pvproperty(value=0.0, name="BED:TGT", units="degC", precision=1, read_only=True,
                         doc="active bed target the printer is holding")
    chamt   = pvproperty(value=0.0, name="CHAMT", units="degC", precision=1, read_only=True)
    layer   = pvproperty(value=0, name="LAYER", read_only=True)
    layers  = pvproperty(value=0, name="LAYERS", read_only=True)
    eta     = pvproperty(value=0, name="ETA", units="s", read_only=True, doc="time remaining")
    job     = pvproperty(value="", name="JOB", dtype=ChannelType.STRING, read_only=True)
    spd_rbv = pvproperty(value="", name="SPD:RBV", dtype=ChannelType.STRING, read_only=True,
                         doc="active print speed mode (silent/balanced/sport/ludicrous)")
    fan     = pvproperty(value=0.0, name="FAN", units="%", precision=0, read_only=True,
                         doc="part-cooling fan (ModelFan) duty")
    fil     = pvproperty(value=0, name="FIL", read_only=True, doc="filament detected (1=present)")
    alm     = pvproperty(value=0, name="ALM", read_only=True, doc="exception/alarm active (1=yes)")
    light_rbv = pvproperty(value=0, name="LIGHT:RBV", read_only=True, doc="chamber light on (1)")

    # --- writes (gated behind enable_control; putters no-op-log when control is off/disconnected).
    #     NOT written by the loop — see the class docstring. ---
    noz_val = pvproperty(value=0.0, name="NOZ:VAL", units="degC", precision=1,
                         doc="nozzle setpoint command (caput to set; active target is NOZ:TGT)")
    bed_val = pvproperty(value=0.0, name="BED:VAL", units="degC", precision=1,
                         doc="bed setpoint command (caput to set; active target is BED:TGT)")
    cmd     = pvproperty(value="", name="CMD:VAL", dtype=ChannelType.STRING,
                         doc="job control: pause | resume | stop")
    spd     = pvproperty(value="", name="SPD:VAL", dtype=ChannelType.STRING,
                         doc="print speed mode: silent | balanced | sport | ludicrous")

    # set by the source loop: the live pycentauri printer + whether writes are allowed
    _printer = None
    _control = False

    async def _require_control(self, what: str):
        """Return the connected printer if writes are allowed, else log why and return None."""
        if self._printer is None:
            print(f"[printer] not connected; {what} ignored", flush=True)
            return None
        if not self._control:
            print(f"[printer] control disabled; would {what} "
                  f"(set HESTIA_PRINTER_CONTROL=1 to enable)", flush=True)
            return None
        return self._printer

    @noz_val.putter
    async def noz_val(self, instance, value):
        p = await self._require_control(f"set nozzle {value}")
        if p is not None:
            try:
                await p.set_temperatures(nozzle=float(value)); print(f"[printer] nozzle -> {value}", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[printer] set nozzle failed: {exc!r}", flush=True)
        return value

    @bed_val.putter
    async def bed_val(self, instance, value):
        p = await self._require_control(f"set bed {value}")
        if p is not None:
            try:
                await p.set_temperatures(bed=float(value)); print(f"[printer] bed -> {value}", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[printer] set bed failed: {exc!r}", flush=True)
        return value

    @cmd.putter
    async def cmd(self, instance, value):
        action = str(value).strip().lower()
        if action not in ("pause", "resume", "stop"):
            print(f"[printer] unknown CMD:VAL {value!r} (use pause|resume|stop)", flush=True)
            return value
        p = await self._require_control(action)
        if p is not None:
            try:
                await getattr(p, action)(); print(f"[printer] {action} sent", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[printer] {action} failed: {exc!r}", flush=True)
        return value

    @spd.putter
    async def spd(self, instance, value):
        p = await self._require_control(f"set speed {value}")
        if p is not None:
            try:
                await p.set_print_speed(str(value).strip().lower()); print(f"[printer] speed -> {value}", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[printer] set speed failed: {exc!r}", flush=True)
        return value


def build() -> tuple[dict, Printer]:
    group = Printer(prefix=f"{PREFIX}:{AREA}:PRINT{INDEX}:")
    return group.pvdb, group


def pv_table() -> list[str]:
    _pvdb, group = build()
    return sorted(group.pvdb)


# CC2 machine_status code -> word (confirmed on live hardware: 1=idle, 2=printing). Extend as we
# observe paused/error states (the raw code shows as state:<n> until then).
_MACHINE_STATE = {1: "idle", 2: "printing"}
_SPEED_NAME = {v: k for k, v in {"silent": 0, "balanced": 1, "sport": 2, "ludicrous": 3}.items()}


def _state_str(st) -> str:
    """Best-effort human state from a pycentauri Status."""
    pi = getattr(st, "print_info", None)
    if pi and (getattr(pi, "filename", "") or (pi.total_layer or 0)):
        return "printing"  # a job is loaded/running; refine sub-states once observed
    ms = getattr(st, "state", None)
    return _MACHINE_STATE.get(ms, f"state:{ms}")


async def _push_status(g: Printer, st) -> None:
    """Map a pycentauri Status onto the PVs (reads only — never the command PVs)."""
    await g.noz_rbv.write(float(st.temp_nozzle or 0))
    await g.noz_tgt.write(float(st.temp_nozzle_target or 0))
    await g.bed_rbv.write(float(st.temp_bed or 0))
    await g.bed_tgt.write(float(st.temp_bed_target or 0))
    await g.chamt.write(float(st.temp_chamber or 0))
    # progress: pycentauri's computed property; assumed 0-100 (verify against a live print).
    await g.prog.write(round(float(getattr(st, "progress", 0) or 0), 1))
    pi = getattr(st, "print_info", None)
    if pi:
        await g.layer.write(int(pi.current_layer or 0))
        await g.layers.write(int(pi.total_layer or 0))
    await g.job.write(str(getattr(st, "filename", "") or ""))
    # ETA: _cc2.remaining_time_sec is the live estimate (PrintInfo ticks read 0 on the CC2).
    try:
        eta = int(st.raw.get("_cc2", {}).get("remaining_time_sec") or 0)
    except Exception:  # noqa: BLE001
        eta = 0
    await g.eta.write(eta)
    await g.stat.write(_state_str(st))
    # extra CC2 telemetry (see the live status.raw): fan/speed/filament/alarm/light
    raw = st.raw if isinstance(st.raw, dict) else {}
    cc = raw.get("_cc2", {}) or {}
    await g.spd_rbv.write(_SPEED_NAME.get(cc.get("speed_mode"), str(cc.get("speed_mode", ""))))
    fans = raw.get("CurrentFanSpeed", {}) or {}
    await g.fan.write(round((fans.get("ModelFan", 0) or 0) / 255 * 100))
    await g.fil.write(int(cc.get("filament_detected", 0) or 0))
    await g.alm.write(1 if cc.get("exception_status") else 0)
    await g.light_rbv.write(int((raw.get("LightStatus", {}) or {}).get("SecondLight", 0) or 0))


async def cc2_loop(group: Printer, host: str, access_code: str, control: bool) -> None:
    """Connect to the CC2 via pycentauri and stream status into the PVs (reconnect forever)."""
    try:
        from pycentauri import CC2Printer  # lazy so --sim/--list-pvs need no pycentauri
    except ImportError:
        raise SystemExit("pycentauri not installed → pip install pycentauri (or use --sim)")

    while True:
        printer = None
        try:
            printer = await CC2Printer.connect(host, access_code=access_code,
                                               enable_control=control, push_period_ms=2000)
            group._printer, group._control = printer, control
            print(f"[printer] connected {host} (control={'ON' if control else 'read-only'})", flush=True)
            first = True
            while True:
                st = await printer.status()
                if first:  # dump the raw payload once so we can verify/refine the field mapping
                    print("[printer] first status.raw:", json.dumps(st.raw)[:1000], flush=True)
                    first = False
                await _push_status(group, st)
                await asyncio.sleep(POLL_S)
        except Exception as exc:  # noqa: BLE001 (survive reboots / network blips)
            group._printer = None
            print(f"[printer] {host} error ({exc!r}); retry in 5s", flush=True)
            await asyncio.sleep(5)
        finally:
            if printer is not None:
                try:
                    await printer.close()
                except Exception:  # noqa: BLE001
                    pass


async def sim_loop(group: Printer) -> None:
    """Synthetic 200-layer print so the PVs/GUI/historian run without a printer or creds."""
    print("[printer] SIM mode: fake 200-layer print (no pycentauri needed).", flush=True)
    layers = 200
    await group.layers.write(layers)
    await group.job.write("benchy_sim.gcode")
    await group.noz_tgt.write(210.0)   # target readbacks (writing the command PVs would fire putters)
    await group.bed_tgt.write(60.0)
    t0 = time.monotonic()
    while True:
        elapsed = time.monotonic() - t0
        cur = min(layers, int(elapsed / 1.5))
        await group.stat.write("printing" if cur < layers else "idle")
        await group.prog.write(round(100.0 * cur / layers, 1))
        await group.layer.write(cur)
        await group.eta.write(int((layers - cur) * 1.5))
        await group.noz_rbv.write(round(min(210.0, 25 + elapsed * 8) + (cur % 3) * 0.2, 1))
        await group.bed_rbv.write(round(min(60.0, 25 + elapsed * 3), 1))
        await group.chamt.write(round(30 + 5 * (cur / layers), 1))
        await asyncio.sleep(2)


def _startup_hook(coro, *args):
    async def hook(*_a):
        asyncio.ensure_future(coro(*args))
    return hook


def main(sim: bool = False, cc2_host: str | None = None) -> None:
    pvdb, group = build()
    interfaces = os.environ.get("EPICS_CAS_INTF_ADDR_LIST", "").split() or ["127.0.0.1"]
    if cc2_host:
        code = os.environ.get("HESTIA_PRINTER_ACCESS_CODE", "")
        control = os.environ.get("HESTIA_PRINTER_CONTROL", "").lower() in ("1", "true", "yes", "on")
        if not code:
            raise SystemExit("set HESTIA_PRINTER_ACCESS_CODE (from the printer touchscreen) for --cc2")
        source, hook = f"CC2 {cc2_host} ({'control' if control else 'read-only'})", \
            _startup_hook(cc2_loop, group, cc2_host, code, control)
    elif sim:
        source, hook = "SIM (synthetic)", _startup_hook(sim_loop, group)
    else:
        source, hook = "SIM (default; pass --cc2 <ip> for the real printer)", _startup_hook(sim_loop, group)
    print(f"[printer] serving {len(pvdb)} PVs at {PREFIX}:{AREA}:PRINT{INDEX}:*; "
          f"source={source}; CA interfaces={interfaces}.", flush=True)
    run(pvdb, interfaces=interfaces, startup_hook=hook)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--list-pvs", action="store_true", help="print PV names and exit")
    ap.add_argument("--sim", action="store_true", help="serve a synthetic print job (no printer)")
    ap.add_argument("--cc2", metavar="HOST", nargs="?", const=DEFAULT_HOST,
                    help=f"talk to a real Centauri Carbon 2 (default {DEFAULT_HOST}; needs "
                         f"HESTIA_PRINTER_ACCESS_CODE)")
    args = ap.parse_args()
    if args.list_pvs:
        print("\n".join(pv_table()))
    else:
        try:
            main(sim=args.sim, cc2_host=args.cc2)
        except KeyboardInterrupt:
            pass
