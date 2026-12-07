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
from types import SimpleNamespace

from caproto import ChannelType
from caproto.server import PVGroup, pvproperty, run

# --- configuration -----------------------------------------------------------
PREFIX = "HES"
AREA = os.environ.get("HESTIA_PRINTER_AREA", "LR")   # printer is in the living room (docs/NAMING.md)
INDEX = 1
DEFAULT_HOST = os.environ.get("HESTIA_PRINTER_HOST", "192.168.8.223")
POLL_S = 2.0


def _long_string(name: str, doc: str, **kw):
    """CA STRING is capped at 40 chars (a slicer's job name runs past it); a CHAR waveform isn't."""
    return pvproperty(value="", name=name, dtype=ChannelType.CHAR, max_length=256,
                      string_encoding="utf-8", read_only=True, doc=doc, **kw)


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
                        doc="state: one of STATES, or state:<machine>/<sub> for a code not mapped yet")
    substat = pvproperty(value=0, name="SUBSTAT", read_only=True,
                         doc="raw CC2 sub_status code (what STAT is derived from; archived)")
    taskid = pvproperty(value="", name="TASKID", dtype=ChannelType.STRING, read_only=True,
                        doc="the printer's id for the current job (a new one per start)")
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
    job     = _long_string("JOB", "file being printed, full name")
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


# CC2 state codes -> STAT. machine_status says what the printer is doing; while it runs a job (2),
# sub_status says which phase. Source: pycentauri 0.9.1's cc2.py mapping (observed, not from an
# Elegoo document), plus 2075 seen here mid-print (2026-12-06). Not yet checked against our printer
# through a full print: docs/design/printer-jobs.md §8 Q4. A code not in these tables shows as
# state:<machine>/<sub> instead of a guess: "printing" for an unknown code could hide a pause or a
# finished job, and those are what a notification acts on. Map it here once it's been seen.
STATES = ("idle", "heating", "homing", "leveling", "printing", "pausing", "paused", "resuming",
          "stopping", "stopped", "complete", "filament", "error")
_MACHINE = {0: "idle", 1: "idle", 3: "filament", 4: "filament", 5: "leveling", 6: "error"}
_JOB_PHASE = {
    1045: "heating", 1096: "heating", 1405: "heating", 1906: "heating",
    2801: "homing", 2802: "homing", 2901: "leveling", 2902: "leveling",
    2075: "printing",
    2501: "pausing", 2502: "paused", 2505: "paused", 2401: "resuming",
    2503: "stopping", 2504: "stopped", 2077: "complete",
}
_SPEED_NAME = {v: k for k, v in {"silent": 0, "balanced": 1, "sport": 2, "ludicrous": 3}.items()}


def state_word(machine_status, sub_status) -> str:
    """STAT from the CC2's two codes: a word from STATES, or state:<m>/<s> if not mapped yet."""
    word = _JOB_PHASE.get(sub_status) if machine_status == 2 else _MACHINE.get(machine_status)
    return word or f"state:{machine_status}/{sub_status}"


def _state_str(st) -> str:
    """STAT from a pycentauri Status: its CC2 codes when present, else its generic state."""
    cc = (st.raw or {}).get("_cc2") if isinstance(getattr(st, "raw", None), dict) else None
    if cc and "machine_status" in cc:
        return state_word(cc.get("machine_status"), cc.get("sub_status"))
    return f"state:{getattr(st, 'state', None)}"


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
    await g.substat.write(int(cc.get("sub_status") or 0))
    await g.taskid.write(str((raw.get("PrintInfo", {}) or {}).get("TaskId") or "")[:39])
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


# The sim's job: (phase, seconds, machine_status, sub_status), walked in order. The codes are the
# ones state_word() maps, so the sim runs the real driver's mapping (_push_status), not its own.
SIM_JOB = "benchy_sim_ECC2_0.4_PLA+_0.20mm_Standard_with_a_name_longer_than_forty_chars.gcode"
SIM_LAYERS, SIM_LAYER_S = 200, 1.5
SIM_PHASES = (("heating", 8, 2, 1405), ("homing", 4, 2, 2801), ("leveling", 6, 2, 2901),
              ("printing", SIM_LAYERS * SIM_LAYER_S, 2, 2075), ("complete", 20, 2, 2077))


def sim_status(elapsed: float):
    """A pycentauri-shaped Status for the sim job `elapsed` seconds after it started."""
    t, machine, sub, layer, printed = elapsed, 1, 0, 0, 0.0
    for _phase, dur, m, s in SIM_PHASES:
        if t < dur:
            machine, sub = m, s
            if s == 2075:
                printed = t
            break
        t -= dur
        if s == 2075:
            printed = dur
    running = machine == 2
    layer = min(SIM_LAYERS, int(printed / SIM_LAYER_S)) if running else 0
    remaining = (SIM_LAYERS - layer) * SIM_LAYER_S if running else 0
    return SimpleNamespace(
        temp_nozzle=round(min(210.0, 25 + elapsed * 25) if running else 26.0, 1),
        temp_nozzle_target=210.0 if running else 0.0,
        temp_bed=round(min(60.0, 25 + elapsed * 6) if running else 26.0, 1),
        temp_bed_target=60.0 if running else 0.0,
        temp_chamber=round(30 + 5 * layer / SIM_LAYERS, 1),
        progress=round(100.0 * layer / SIM_LAYERS, 1),
        print_info=SimpleNamespace(current_layer=layer, total_layer=SIM_LAYERS if running else 0),
        filename=SIM_JOB if running else "",
        raw={"PrintInfo": {"TaskId": "sim-0001" if running else ""},
             "CurrentFanSpeed": {"ModelFan": 230 if sub == 2075 else 0},
             "LightStatus": {"SecondLight": 1},
             "_cc2": {"machine_status": machine, "sub_status": sub, "speed_mode": 1,
                      "filament_detected": 1, "exception_status": [],
                      "remaining_time_sec": int(remaining)}},
    )


async def sim_loop(group: Printer) -> None:
    """One synthetic job through every phase, then idle, so the PVs/GUI/historian run with no printer."""
    total = sum(p[1] for p in SIM_PHASES)
    print(f"[printer] SIM mode: one fake {SIM_LAYERS}-layer job (~{total:.0f} s), then idle "
          f"(no pycentauri needed).", flush=True)
    t0 = time.monotonic()
    while True:
        await _push_status(group, sim_status(time.monotonic() - t0))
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
