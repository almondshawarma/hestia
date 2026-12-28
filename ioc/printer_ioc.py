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
    HESTIA_PRINTER_LIGHT        "1" to allow the chamber light only (LIGHT:VAL); nothing else opens
    HESTIA_PRINTER_AREA         PV area code (default LR — the printer lives in the living room;
                                see docs/NAMING.md)
    HESTIA_PRINT_SPOOL          the gateway's folder of approved jobs (print_spool.py). SIM ONLY for
                                now: starting the real printer isn't built, and won't be until
                                docs/design/printer-jobs.md passes its review gate

Usage
-----
    python printer_ioc.py --list-pvs
    python printer_ioc.py --sim                              # synthetic job, no printer/creds
    python printer_ioc.py --sim --sim-idle --sim-speed 20    # wait for a START, and hurry
    python printer_ioc.py --sim --sim-unplug unplugged       # goes silent while that file exists
    HESTIA_PRINTER_ACCESS_CODE=Ab3dEf python printer_ioc.py --cc2 192.168.8.223
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

from caproto import AlarmSeverity, AlarmStatus, ChannelType
from caproto.server import PVGroup, pvproperty, run

import print_spool

# --- configuration -----------------------------------------------------------
PREFIX = "HES"
AREA = os.environ.get("HESTIA_PRINTER_AREA", "LR")   # printer is in the living room (docs/NAMING.md)
INDEX = 1
DEFAULT_HOST = os.environ.get("HESTIA_PRINTER_HOST", "192.168.8.223")
POLL_S = 2.0
SILENT_S = 25.0     # no answer for this long: every reading goes INVALID. Under the 30 s that P15 asks
                    # for, and over the ~22 s it takes to notice one lost answer and reconnect


def _reading(**kw):
    """Something the printer reports. All of them share one alarm: see the class docstring."""
    return pvproperty(alarm_group="reading", read_only=True, **kw)


def _long_string(name: str, doc: str):
    """CA STRING is capped at 40 chars (a slicer's job name runs past it); a CHAR waveform isn't."""
    return _reading(value="", name=name, dtype=ChannelType.CHAR, max_length=256,
                    string_encoding="utf-8", doc=doc)


class Printer(PVGroup):
    """HES:<AREA>:PRINT<n>: — an FDM printer as PVs.

    Reads are live telemetry. Writes follow the setpoint/readback convention (docs/NAMING.md):
    NOZ:VAL is the *command* (a caput calls set_temperatures), NOZ:RBV is the measured temperature
    (trust this one), NOZ:TGT is the target the printer is actively holding. Same for BED. CMD:VAL
    is job control, SPD:VAL the speed mode. The loop never writes the command PVs — caproto fires a
    pvproperty putter on internal writes too, so echoing the target into NOZ:VAL would re-command
    the printer every poll; that's what NOZ:TGT (read-only) is for.

    The readings share one alarm on purpose: they come from one status message, so they go INVALID
    together when the printer stops answering, and keep their last values. The commands and what this
    IOC says about them (START:*, STOP:*) are apart, so a refused put can't mark a reading.
    """
    # --- reads ---
    stat   = _reading(value="idle", name="STAT", dtype=ChannelType.STRING,
                      doc="state: one of STATES, or state:<machine>/<sub> for a code not mapped yet")
    substat = _reading(value=0, name="SUBSTAT",
                       doc="raw CC2 sub_status code (what STAT is derived from; archived)")
    taskid = _reading(value="", name="TASKID", dtype=ChannelType.STRING,
                      doc="the printer's id for the current job (a new one per start)")
    prog   = _reading(value=0.0, name="PROG", units="%", precision=1)
    noz_rbv = _reading(value=0.0, name="NOZ:RBV", units="degC", precision=1,
                       doc="measured nozzle temperature")
    noz_tgt = _reading(value=0.0, name="NOZ:TGT", units="degC", precision=1,
                       doc="active nozzle target the printer is holding")
    bed_rbv = _reading(value=0.0, name="BED:RBV", units="degC", precision=1,
                       doc="measured bed temperature")
    bed_tgt = _reading(value=0.0, name="BED:TGT", units="degC", precision=1,
                       doc="active bed target the printer is holding")
    chamt   = _reading(value=0.0, name="CHAMT", units="degC", precision=1)
    layer   = _reading(value=0, name="LAYER")
    layers  = _reading(value=0, name="LAYERS")
    eta     = _reading(value=0, name="ETA", units="s", doc="time remaining")
    job     = _long_string("JOB", "file being printed, full name")
    spd_rbv = _reading(value="", name="SPD:RBV", dtype=ChannelType.STRING,
                       doc="active print speed mode (silent/balanced/sport/ludicrous)")
    fan     = _reading(value=0.0, name="FAN", units="%", precision=0,
                       doc="part-cooling fan (ModelFan) duty")
    fil     = _reading(value=0, name="FIL", doc="filament detected (1=present)")
    alm     = _reading(value=0, name="ALM", doc="exception/alarm active (1=yes)")
    light_rbv = _reading(value=0, name="LIGHT:RBV", doc="chamber light on (1)")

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

    light_val = pvproperty(value=0, name="LIGHT:VAL", doc="chamber light command: 1 on, 0 off "
                                                          "(LIGHT:RBV is what the printer reports)")

    # Starting a job the gateway sliced and a resident approved (docs/design/printer-jobs.md, P7).
    start = pvproperty(value="", name="START:VAL", dtype=ChannelType.STRING,
                       doc="start an approved job by its id; nothing happens without its approval "
                           "record in the spool, which only the gateway writes")
    start_rbv = pvproperty(value="", name="START:RBV", dtype=ChannelType.STRING, read_only=True,
                           doc="the last job this IOC sent to the printer (sent, not yet printing: "
                               "JOB, TASKID and STAT say that)")
    start_msg = pvproperty(value="", name="START:MSG", dtype=ChannelType.STRING, read_only=True,
                           doc="why the last START:VAL was refused; empty if it was sent")

    # Stopping one print, named by its TASKID, so a late command can't stop the print after it (P14).
    stop_val = pvproperty(value="", name="STOP:VAL", dtype=ChannelType.STRING,
                          doc="stop the print with this TASKID; nothing happens if it isn't the one "
                              "running. For a person's tap, through the gateway")
    stop_rbv = pvproperty(value="", name="STOP:RBV", dtype=ChannelType.STRING, read_only=True,
                          doc="the last TASKID a stop was sent for (sent, not yet stopped: STAT says that)")
    stop_msg = pvproperty(value="", name="STOP:MSG", dtype=ChannelType.STRING, read_only=True,
                          doc="why the last STOP:VAL was refused; empty if it was sent")

    # set by the source loop: the live pycentauri printer + whether writes are allowed
    _printer = None
    _control = False
    # The light has its own permission (HESTIA_PRINTER_LIGHT), so allowing it opens nothing else:
    # what switches it while connected and allowed, else None.
    _set_light = None
    # START: the folder, and what sends a job to the printer. Only the sim sets _starter, so START
    # can't reach a real printer whatever the env, the gateway or a stray caput says.
    _spool: Path | None = None
    _starter = None
    # STOP: likewise what stops the running job, and likewise only the sim sets it for now.
    _stopper = None
    # When the printer last answered (monotonic), and whether that's too long ago to believe.
    _heard: float | None = None
    _silent = False

    async def heard(self) -> None:
        """The readings are fresh. Called after they're written, so an old value never looks valid."""
        self._heard = time.monotonic()
        if self._silent:
            self._silent = False
            await self.alarms["reading"].write(status=AlarmStatus.NO_ALARM, severity=AlarmSeverity.NO_ALARM)
            print("[printer] answering; readings valid", flush=True)

    async def lost(self) -> None:
        """The printer isn't answering: keep the last values, and say they aren't live (P15)."""
        if not self._silent:
            self._silent = True
            await self.alarms["reading"].write(status=AlarmStatus.COMM, severity=AlarmSeverity.INVALID_ALARM)
            print("[printer] no answer from the printer; readings INVALID", flush=True)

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

    @light_val.putter
    async def light_val(self, instance, value):
        """Unlike the older commands this fails the put when it can't act: LIGHT:RBV may already
        read what was asked for (the last value from a printer that has gone), and a quiet no-op
        would then look confirmed."""
        if value not in (0, 1):
            raise ValueError("LIGHT:VAL takes 0 or 1")
        if self._set_light is None:
            why = ("not connected" if self._printer is None else
                   "light control disabled (set HESTIA_PRINTER_LIGHT=1 to enable)")
            print(f"[printer] {why}; light {value} refused", flush=True)
            raise RuntimeError(why)
        await self._set_light(bool(value))
        print(f"[printer] light -> {'on' if value else 'off'}", flush=True)
        return value

    @start.putter
    async def start(self, instance, value):
        job = str(value).strip()
        try:
            if self._starter is None:
                raise print_spool.NotApproved("start isn't built for this printer")
            if self._spool is None:
                raise print_spool.NotApproved("no spool configured")
            if self._silent:
                raise print_spool.NotApproved("the printer isn't answering")
            # last check, at the lowest layer: never over a job, whoever started it (P3)
            if self.stat.value != "idle" or self.job.value:
                raise print_spool.NotApproved("printer busy")
            filename, gcode = print_spool.claim(self._spool, job, time.time())
            await self._starter(filename, gcode)
        except Exception as exc:  # noqa: BLE001 (a refusal or a failed upload: say so, don't raise)
            why = str(exc) if isinstance(exc, print_spool.NotApproved) else f"start failed: {exc!r}"
            print(f"[printer] START {job!r} refused: {why}", flush=True)
            await self.start_msg.write(why[:39])
            return value
        print(f"[printer] START {job}: sent {filename}", flush=True)
        await self.start_msg.write("")
        await self.start_rbv.write(job)
        return value

    @stop_val.putter
    async def stop_val(self, instance, value):
        """Tried even when the readings are INVALID: a printer that has gone quiet may still hear it."""
        task = str(value).strip()
        why = ("stop isn't built for this printer" if self._stopper is None else
               "that print isn't running" if not task or task != self.taskid.value else "")
        if not why:
            try:
                await self._stopper()
            except Exception as exc:  # noqa: BLE001 (say so, don't raise: the caller reads STOP:MSG)
                why = f"stop failed: {exc!r}"
        print(f"[printer] STOP {task!r}: {why or 'sent'}", flush=True)
        await self.stop_msg.write(why[:39])
        if not why:
            await self.stop_rbv.write(task)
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
    await g.heard()


async def watch_silence(group: Printer, limit_s: float = SILENT_S) -> None:
    """Its own task, because the loop that talks to the printer is the one that hangs when it's gone."""
    while True:
        await asyncio.sleep(min(1.0, limit_s / 4))
        if group._heard is None or time.monotonic() - group._heard > limit_s:
            await group.lost()


async def cc2_loop(group: Printer, host: str, access_code: str, control: bool,
                   light: bool = False) -> None:
    """Connect to the CC2 via pycentauri and stream status into the PVs (reconnect forever)."""
    try:
        from pycentauri import CC2Printer  # lazy so --sim/--list-pvs need no pycentauri
    except ImportError:
        raise SystemExit("pycentauri not installed → pip install pycentauri (or use --sim)")

    while True:
        printer = None
        try:
            printer = await CC2Printer.connect(host, access_code=access_code,
                                               enable_control=control or light, push_period_ms=2000)
            # pycentauri has one switch for every command, so with only the light allowed it's our
            # own _control that keeps the rest shut.
            group._printer, group._control = printer, control
            group._set_light = printer.set_light if control or light else None
            print(f"[printer] connected {host} (control={'ON' if control else 'read-only'}"
                  f"{', light allowed' if light and not control else ''})", flush=True)
            first = True
            while True:
                st = await printer.status()
                if first:  # dump the raw payload once so we can verify/refine the field mapping
                    print("[printer] first status.raw:", json.dumps(st.raw)[:1000], flush=True)
                    first = False
                await _push_status(group, st)
                await asyncio.sleep(POLL_S)
        except Exception as exc:  # noqa: BLE001 (survive reboots / network blips)
            group._printer = group._set_light = None
            print(f"[printer] {host} error ({exc!r}); retry in 5s", flush=True)
            await asyncio.sleep(5)
        finally:
            if printer is not None:
                try:
                    await printer.close()
                except Exception:  # noqa: BLE001
                    pass


# The sim's job: (phase, seconds, machine_status, sub_status), walked in order. The codes are the
# printer's own, so the sim runs the real driver's mapping (_push_status), not its own. It behaves as
# the real one was measured to (printer-jobs.md §8 Q4): 1066, which has no word yet, just before the
# first layer; no "complete" at the end, but straight to idle with PROG at 100 and the name cleared;
# and FIL 0 except while printing, dropping ~3 s before the end.
SIM_JOB = "benchy_sim_ECC2_0.4_PLA+_0.20mm_Standard_with_a_name_longer_than_forty_chars.gcode"
SIM_LAYERS, SIM_LAYER_S = 200, 1.5
SIM_PHASES = (("heating", 8, 2, 1405), ("homing", 4, 2, 2801), ("leveling", 6, 2, 2901),
              ("state:2/1066", 4, 2, 1066), ("printing", SIM_LAYERS * SIM_LAYER_S, 2, 2075))
SIM_NEVER = float("-inf")       # `elapsed` for a printer that hasn't run a job
# A stopped job: the driver's codes, but the times, and PROG staying where it was, are guesses: nobody
# has watched the real one stop (§8 Q12).
SIM_STOP = (("stopping", 3, 2, 2503), ("stopped", 3, 2, 2504))


def sim_status(elapsed: float, job: str = SIM_JOB, task: str = "sim-0001", light: int = 1,
               stopped: float | None = None):
    """A pycentauri-shaped Status for the sim job `elapsed` seconds after it started, or after it was
    told to stop at `stopped`."""
    since_stop = None if stopped is None or elapsed < stopped else elapsed - stopped
    if since_stop is not None:
        elapsed = stopped
    if elapsed == SIM_NEVER:
        t, machine, sub, printed = 0.0, 1, 0, 0.0
        phases = ()
    else:
        t, machine, sub, printed = elapsed, 1, 0, 0.0
        phases = SIM_PHASES
    for _phase, dur, m, s in phases:
        if t < dur:
            machine, sub = m, s
            if s == 2075:
                printed = t
            break
        t -= dur
        if s == 2075:
            printed = dur
    if since_stop is not None:
        machine, sub = 1, 0
        for _phase, dur, m, s in SIM_STOP:
            if since_stop < dur:
                machine, sub = m, s
                break
            since_stop -= dur
    running = machine == 2
    done = min(SIM_LAYERS, int(printed / SIM_LAYER_S))
    # LAYER is the layer being printed, as on the real one: 1 during the first, 2 once it's done.
    layer = min(SIM_LAYERS, done + 1) if printed else 0
    remaining = SIM_LAYERS * SIM_LAYER_S - printed if running else 0
    return SimpleNamespace(
        temp_nozzle=round(min(210.0, 25 + elapsed * 25) if running else 26.0, 1),
        temp_nozzle_target=210.0 if running else 0.0,
        temp_bed=round(min(60.0, 25 + elapsed * 6) if running else 26.0, 1),
        temp_bed_target=60.0 if running else 0.0,
        temp_chamber=round(30 + 5 * done / SIM_LAYERS, 1),
        progress=round(100.0 * done / SIM_LAYERS, 1),
        print_info=SimpleNamespace(current_layer=layer, total_layer=SIM_LAYERS if running else 0),
        filename=job if running else "",
        raw={"PrintInfo": {"TaskId": task if running else ""},
             "CurrentFanSpeed": {"ModelFan": 230 if sub == 2075 else 0},
             "LightStatus": {"SecondLight": light},
             "_cc2": {"machine_status": machine, "sub_status": sub, "speed_mode": 1,
                      "filament_detected": int(sub == 2075 and remaining > 3),
                      "exception_status": [],
                      "remaining_time_sec": int(remaining)}},
    )


async def sim_loop(group: Printer, idle: bool = False, speed: float = 1.0,
                   unplug: str | None = None) -> None:
    """One synthetic job through every phase, then idle, so the PVs/GUI/historian run with no printer.
    `idle` skips that first job. START:VAL prints an approved job from the spool the same way, and
    STOP:VAL ends one early. While the file `unplug` exists the printer doesn't answer."""
    total = sum(p[1] for p in SIM_PHASES) / speed
    print(f"[printer] SIM mode: {'idle' if idle else f'one fake {SIM_LAYERS}-layer job'} "
          f"(a job takes ~{total:.0f} s; no pycentauri needed).", flush=True)
    now = {"t0": None if idle else time.monotonic(), "job": SIM_JOB, "n": 1, "light": 1, "stopped": None}

    def answering() -> bool:
        return not (unplug and Path(unplug).exists())

    def elapsed() -> float:
        return SIM_NEVER if now["t0"] is None else (time.monotonic() - now["t0"]) * speed

    async def push():
        await _push_status(group, sim_status(elapsed(), now["job"], f"sim-{now['n']:04d}", now["light"],
                                             now["stopped"]))

    def told() -> None:
        if not answering():
            raise ConnectionError("no answer")

    async def starter(filename: str, _gcode: bytes):
        told()
        now.update(t0=time.monotonic(), job=filename, n=now["n"] + 1, stopped=None)
        await push()                    # so a second START right behind this one finds it busy

    async def stopper():
        told()
        if now["stopped"] is None:
            now["stopped"] = elapsed()

    async def set_light(on: bool):      # reported by the next status, as the real one does
        told()
        now["light"] = int(on)

    group._starter, group._stopper, group._set_light = starter, stopper, set_light
    while True:
        if answering():
            await push()
        await asyncio.sleep(max(0.2, POLL_S / speed))


def _startup_hook(group: Printer, silent_s: float, coro, *args):
    async def hook(*_a):
        group._tasks = [asyncio.ensure_future(coro(group, *args)),      # asyncio holds tasks weakly
                        asyncio.ensure_future(watch_silence(group, silent_s))]
    return hook


def main(sim: bool = False, cc2_host: str | None = None, sim_idle: bool = False,
         sim_speed: float = 1.0, sim_unplug: str | None = None) -> None:
    pvdb, group = build()
    asyncio.run(group.lost())       # until the printer first answers, its readings are only defaults
    spool = os.environ.get("HESTIA_PRINT_SPOOL", "")
    group._spool = Path(spool) if spool else None
    interfaces = os.environ.get("EPICS_CAS_INTF_ADDR_LIST", "").split() or ["127.0.0.1"]
    if cc2_host:
        code = os.environ.get("HESTIA_PRINTER_ACCESS_CODE", "")
        control = os.environ.get("HESTIA_PRINTER_CONTROL", "").lower() in ("1", "true", "yes", "on")
        if not code:
            raise SystemExit("set HESTIA_PRINTER_ACCESS_CODE (from the printer touchscreen) for --cc2")
        light = os.environ.get("HESTIA_PRINTER_LIGHT", "").lower() in ("1", "true", "yes", "on")
        allowed = "control" if control else "light only" if light else "read-only"
        source, hook = f"CC2 {cc2_host} ({allowed})", \
            _startup_hook(group, SILENT_S, cc2_loop, cc2_host, code, control, light)
    elif sim:
        source, hook = "SIM (synthetic)", \
            _startup_hook(group, SILENT_S / sim_speed, sim_loop, sim_idle, sim_speed, sim_unplug)
    else:
        source, hook = "SIM (default; pass --cc2 <ip> for the real printer)", \
            _startup_hook(group, SILENT_S, sim_loop)
    print(f"[printer] serving {len(pvdb)} PVs at {PREFIX}:{AREA}:PRINT{INDEX}:*; "
          f"source={source}; CA interfaces={interfaces}.", flush=True)
    run(pvdb, interfaces=interfaces, startup_hook=hook)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--list-pvs", action="store_true", help="print PV names and exit")
    ap.add_argument("--sim", action="store_true", help="serve a synthetic print job (no printer)")
    ap.add_argument("--sim-idle", action="store_true",
                    help="sim: start with no job running (it waits for a START)")
    ap.add_argument("--sim-speed", type=float, default=1.0, metavar="X", help="sim: run X times faster")
    ap.add_argument("--sim-unplug", metavar="FILE",
                    help="sim: the printer stops answering while FILE exists")
    ap.add_argument("--cc2", metavar="HOST", nargs="?", const=DEFAULT_HOST,
                    help=f"talk to a real Centauri Carbon 2 (default {DEFAULT_HOST}; needs "
                         f"HESTIA_PRINTER_ACCESS_CODE)")
    args = ap.parse_args()
    if args.list_pvs:
        print("\n".join(pv_table()))
    else:
        try:
            main(sim=args.sim, cc2_host=args.cc2, sim_idle=args.sim_idle, sim_speed=args.sim_speed,
                 sim_unplug=args.sim_unplug)
        except KeyboardInterrupt:
            pass
