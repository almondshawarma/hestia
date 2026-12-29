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
    HESTIA_PRINTER_STOP         "1" to allow STOP:VAL (stop the print with this task id)
    HESTIA_PRINTER_START        "1" to allow START:VAL (print a job a resident approved). Needs
                                HESTIA_PRINTER_STOP too: no starting what can't be stopped
                                (docs/design/printer-jobs.md, P14)
    HESTIA_PRINTER_DELETE       "1" to delete the files this IOC uploaded, once their jobs are over (P20)
    HESTIA_PRINT_SPOOL          the gateway's folder of approved jobs (print_spool.py); START needs it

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
import tempfile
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
TRAYS = 4           # one CANVAS unit. Numbered from 1, as on the printer's screen; the printer counts from 0
TRAY_POLL_S = 30.0  # what's in them is a request of its own (P13: never within POLL_S of another)
TRAY_WAIT_S = 8.0   # its answer has this long, so a lost one can't silence the readings above
UPLOAD_S = 120.0    # 40 MB took 9 s; the largest file allowed (134 MB) would take 30, times 4 for bad Wi-Fi
BLINK_S = 20.0      # the light blinks this long before a start moves anything (design, §5)
SEND_S = 15.0       # how long to wait for the printer to answer the start command
KEEP_S = 600.0      # our files stay this long after the printer was last in use, for a reprint at its screen


def _reading(**kw):
    """Something the printer reports. All of them share one alarm: see the class docstring."""
    return pvproperty(alarm_group="reading", read_only=True, **kw)


def _long_string(name: str, doc: str):
    """CA STRING is capped at 40 chars (a slicer's job name runs past it); a CHAR waveform isn't."""
    return _reading(value="", name=name, dtype=ChannelType.CHAR, max_length=256,
                    string_encoding="utf-8", doc=doc)


def _tray(n: int):
    """One tray's PVs: (state, what's in it, its color)."""
    def pv(sig, doc):
        return pvproperty(value="", name=f"TRAY{n}:{sig}", dtype=ChannelType.STRING, read_only=True,
                          alarm_group="tray", doc=doc)
    return (pv("STAT", "empty | loaded | in use (its filament is in the head)"),
            pv("MAT", "the filament's name as the tray was set up by hand, e.g. PLA+; empty if the tray is"),
            pv("COLOR", "its color as set up by hand, #RRGGBB (one, even for a two-color silk)"))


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
    IOC says about them (START:*, STOP:*) are apart, so a refused put can't mark a reading. So are the
    trays (TRAY*): they're asked for separately, so they can go unanswered on their own.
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

    # --- the CANVAS trays ---
    tray_act = pvproperty(value=0, name="TRAY:ACT", read_only=True, alarm_group="tray",
                          doc="the tray whose filament is in the head, 1-4; 0 = none, or not known (a power "
                              "cut makes it forget: FIL still says if there's any)")
    tray1_stat, tray1_mat, tray1_color = _tray(1)
    tray2_stat, tray2_mat, tray2_color = _tray(2)
    tray3_stat, tray3_mat, tray3_color = _tray(3)
    tray4_stat, tray4_mat, tray4_color = _tray(4)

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
                           doc="why the last START:VAL was refused; or, if it was sent (START:RBV), what "
                               "went wrong with the printer's answer; else empty")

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
    # START: the folder, and what sends an approved job to the printer; None while starts are off.
    _spool: Path | None = None
    _starter = None
    _starting = False               # one at a time: an upload can take minutes
    # STOP: likewise what stops the running job.
    _stopper = None
    # DELETE: what deletes our files, None while that's off; the files this IOC uploaded -> whether each
    # one's job is over (print_spool.on_printer); and the job we're watching run.
    _deleter = None
    _mine: dict[str, bool] | None = None
    _watching = ""
    # When it was last in use, or we couldn't tell (monotonic). A start needs it idle all along.
    _used = float("-inf")
    _asked = float("-inf")          # when we last asked the printer something, and whose turn is next
    _turns: asyncio.Lock
    # When the printer last answered (monotonic), and whether that's too long ago to believe.
    _heard: float | None = None
    _silent = False
    _trays_known = True

    async def heard(self) -> None:
        """The readings are fresh. Called after they're written, so an old value never looks valid."""
        self._heard = time.monotonic()
        if self._silent:
            self._silent = False
            await self.alarms["reading"].write(status=AlarmStatus.NO_ALARM, severity=AlarmSeverity.NO_ALARM)
            print("[printer] answering; readings valid", flush=True)

    async def turn(self) -> None:
        """Wait for our turn to ask the printer something: one request per POLL_S (P13), first come,
        first served. It spaces the asking, not the answers, so a lost answer can't hold up a stop."""
        async with self._turns:
            await asyncio.sleep(max(0.0, self._asked + POLL_S - time.monotonic()))
            self._asked = time.monotonic()

    async def lost(self) -> None:
        """The printer isn't answering: keep the last values, and say they aren't live (P15)."""
        self._used, self._watching = time.monotonic(), ""
        if not self._silent:
            self._silent = True
            await self.alarms["reading"].write(status=AlarmStatus.COMM, severity=AlarmSeverity.INVALID_ALARM)
            print("[printer] no answer from the printer; readings INVALID", flush=True)
        await self.trays_known(False)

    def mine(self) -> dict[str, bool]:
        if self._mine is None:
            try:
                self._mine = print_spool.on_printer(self._spool) if self._spool else {}
            except (OSError, ValueError, AttributeError) as exc:
                print(f"[printer] can't read the list of our files, so they stay: {exc!r}", flush=True)
                self._mine = {}
        return self._mine

    def note_files(self, files: dict[str, bool]) -> None:
        """Write down which of our files' jobs are over. Kept on disk: a restart mustn't forget them."""
        if self._spool and files != self.mine():
            self._mine = files
            print_spool.save_on_printer(self._spool, files)

    def watch_job(self) -> None:
        """After each status. A job is over once we've seen it running and then idle, or something else
        running. Idle alone doesn't say so: a printer that lost power mid-print reads that too, and it
        may still offer to resume from the file."""
        files, job = self.mine(), self.job.value
        if job:
            self._watching = job
            files = {name: name != job for name in files}
        elif self.stat.value == "idle" and self._watching:
            files = {name: over or name == self._watching for name, over in files.items()}
            self._watching = ""
        try:
            self.note_files(files)
        except OSError as exc:      # a full disk mustn't cost us the readings
            print(f"[printer] can't save the list of our files: {exc!r}", flush=True)

    def deletable(self) -> list[str]:
        """Our files that may go now: their jobs are over, and the printer has been idle for KEEP_S."""
        if self._starting or self.busy() or time.monotonic() - self._used < KEEP_S:
            return []
        return [name for name, over in self.mine().items() if over]

    async def trays_known(self, known: bool, why: str = "") -> None:
        """Whether the TRAY* PVs are the printer's current word."""
        if known == self._trays_known:
            return
        self._trays_known = known
        await self.alarms["tray"].write(
            status=AlarmStatus.NO_ALARM if known else AlarmStatus.COMM,
            severity=AlarmSeverity.NO_ALARM if known else AlarmSeverity.INVALID_ALARM)
        print(f"[printer] trays {'known' if known else 'INVALID'}{': ' + why if why else ''}", flush=True)

    def tray(self, n: int) -> tuple:
        """(state PV, material PV, color PV) of tray n, 1 to TRAYS."""
        return tuple(getattr(self, f"tray{n}_{sig}") for sig in ("stat", "mat", "color"))

    def tray_refusal(self, ok: print_spool.Approved) -> str:
        """Why the approved tray can't be printed from, or "" (P2). The last check before a start."""
        if not self._trays_known:
            return "the printer hasn't said what's loaded"
        if ok.tray not in range(1, TRAYS + 1):
            return "no such tray"
        stat, mat, color = (pv.value for pv in self.tray(ok.tray))
        if stat not in ("loaded", "in use"):
            return f"tray {ok.tray} is {stat or 'unknown'}"
        return "" if (mat, color) == (ok.material, ok.color) else f"tray {ok.tray} isn't what was approved"

    def busy(self) -> str:
        """Why nothing may start now, or "": never over a job, whoever started it (P3)."""
        if self._silent:
            return "the printer isn't answering"
        if self.stat.value != "idle" or self.job.value:
            return "printer busy"
        return "the printer reports a fault" if self.alm.value else ""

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
        """Answers once the start command has gone, which is after the upload: minutes, for a big one."""
        job, mine = str(value).strip(), False
        try:
            if self._starter is None:
                raise print_spool.NotApproved("starts are off for this printer")
            if self._spool is None:
                raise print_spool.NotApproved("no spool configured")
            if self._starting:
                raise print_spool.NotApproved("another start is under way")
            if why := self.busy():      # the last checks, at the lowest layer
                raise print_spool.NotApproved(why)
            self._starting = mine = True
            ok = print_spool.claim(self._spool, job, time.time())
            if why := self.tray_refusal(ok):
                raise print_spool.NotApproved(why)
            note = await self._starter(ok) or ""
        except Exception as exc:  # noqa: BLE001 (a refusal or a failed upload: say so, don't raise)
            why = str(exc) if isinstance(exc, print_spool.NotApproved) else f"start failed: {exc!r}"
            print(f"[printer] START {job!r} refused: {why}", flush=True)
            await self.start_msg.write(why[:39])
            return value
        finally:
            if mine:
                self._starting = False
        print(f"[printer] START {job}: sent {ok.filename}, tray {ok.tray}{': ' + note if note else ''}",
              flush=True)
        await self.start_msg.write(note[:39])
        await self.start_rbv.write(job)
        return value

    @stop_val.putter
    async def stop_val(self, instance, value):
        """Tried even when the readings are INVALID: a printer that has gone quiet may still hear it."""
        task = str(value).strip()
        why = ("stops are off for this printer" if self._stopper is None else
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
    group._turns = asyncio.Lock()
    return group.pvdb, group


def pv_table() -> list[str]:
    _pvdb, group = build()
    return sorted(group.pvdb)


# CC2 state codes -> STAT. machine_status says what the printer is doing; while it runs a job (2),
# sub_status says which phase. Source: pycentauri 0.9.1's cc2.py mapping (observed, not from an
# Elegoo document), checked and completed on our printer, 2026-12-28 (docs/design/printer-session.md):
#   0, 1066    "preparing": no phase of its own to report. 0 just after a start; 1066 between steps, up
#              to 27 s, and for ~2 s now and then mid-print. Not "printing": nothing is being laid down.
#   2402       resumed, for 1-3 s before it says printing
#   machine 11 a file arriving over the network (sub_status 3000, 3001), for under a second
#   2504, 2077 each last under 0.1 s, so polling almost never sees "stopped" or "complete": don't wait
#              for them. A job is over when the printer is idle.
# A code not in these tables shows as state:<machine>/<sub> instead of a guess: "printing" for an
# unknown code could hide a pause or a finished job, and those are what a notification acts on. Map it
# here once it's been seen, and in the filament rule's quiet states if FIL is 0 then (alarms.yaml).
STATES = ("idle", "uploading", "preparing", "heating", "homing", "leveling", "printing", "pausing",
          "paused", "resuming", "stopping", "stopped", "complete", "filament", "error")
_MACHINE = {0: "idle", 1: "idle", 3: "filament", 4: "filament", 5: "leveling", 6: "error",
            11: "uploading"}
_JOB_PHASE = {
    0: "preparing", 1066: "preparing",
    1045: "heating", 1096: "heating", 1405: "heating", 1906: "heating",
    2801: "homing", 2802: "homing", 2901: "leveling", 2902: "leveling",
    2075: "printing",
    2501: "pausing", 2502: "paused", 2505: "paused", 2401: "resuming", 2402: "resuming",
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
    if g.stat.value not in ("idle", "uploading") or g.job.value:
        g._used = time.monotonic()
    await g.heard()
    g.watch_job()


_TRAY_STATE = {0: "empty", 1: "loaded", 2: "in use"}     # measured, 2026-12-28


async def _push_trays(g: Printer, canvas) -> None:
    """Map a pycentauri CanvasStatus onto TRAY*. The only place that turns the printer's tray ids (from
    0) into the numbers on its screen (from 1)."""
    unit = next((u for u in canvas.canvas_list if u.connected), None)
    if unit is None:
        return await g.trays_known(False, "no CANVAS connected")
    by_id = {t.tray_id: t for t in unit.tray_list}
    for n in range(1, TRAYS + 1):
        t = by_id.get(n - 1)
        state = _TRAY_STATE.get(t.status, f"state:{t.status}") if t else "empty"
        # an empty tray keeps the last spool's label: don't pass that on
        name, color = (t.filament_name, t.filament_color) if t and state != "empty" else ("", "")
        for pv, value in zip(g.tray(n), (state, name[:39], color.upper()[:39])):
            await pv.write(value)
    await g.tray_act.write(canvas.active_tray_id + 1 if canvas.active_tray_id in range(TRAYS) else 0)
    await g.trays_known(True)


async def watch_silence(group: Printer, limit_s: float = SILENT_S) -> None:
    """Its own task, because the loop that talks to the printer is the one that hangs when it's gone."""
    while True:
        await asyncio.sleep(min(1.0, limit_s / 4))
        if group._heard is None or time.monotonic() - group._heard > limit_s:
            await group.lost()


# --- starting and stopping the real printer (docs/design/printer-jobs.md) ------------------------------
def start_params(filename: str, tray: int) -> dict:
    """What method 1020 needs to print from `tray` (1 to 4, as on the screen; the printer counts from
    0). All three slot_map fields matter: it accepts a partial entry, and then picks a tray itself
    (measured, 2026-12-28: a print came out in the wrong color)."""
    return {"storage_media": "local", "filename": filename,
            "config": {"printer_check": True,           # level the bed first
                       "slot_map": [{"t": 0, "canvas_id": 0, "tray_id": tray - 1}]}}


def _connected(group: Printer):
    """The connection in use now: a long upload can outlive the one it began on."""
    if group._printer is None:
        raise print_spool.NotApproved("the printer isn't connected")
    return group._printer


async def _upload(group: Printer, ok: print_spool.Approved) -> None:
    """Over HTTP, so it's apart from the requests P13 spaces out, and the readings go on meanwhile."""
    began = time.monotonic()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "job.gcode"       # the bytes whose hash was checked, not the spool's file
        await asyncio.to_thread(path.write_bytes, ok.gcode)
        try:
            await asyncio.wait_for(_connected(group).upload_file(path, remote_name=ok.filename, timeout=60.0),
                                   UPLOAD_S)
        except asyncio.TimeoutError:
            raise print_spool.NotApproved(f"upload took over {UPLOAD_S:.0f} s") from None
    print(f"[printer] uploaded {ok.filename}: {len(ok.gcode) / 1e6:.1f} MB in "
          f"{time.monotonic() - began:.0f} s", flush=True)


async def _blink(group: Printer) -> None:
    """Tell anyone with their hands in the printer that it's about to move, then put the light back."""
    was = on = bool(group.light_rbv.value)
    until = time.monotonic() + BLINK_S
    try:
        while time.monotonic() < until:
            await group.turn()
            await _connected(group).set_light(not on)
            on = not on
    finally:
        if on != was:
            await group.turn()
            await _connected(group).set_light(was)


async def cc2_start(group: Printer, ok: print_spool.Approved) -> str:
    """Upload, warn, look again, start. Raises if nothing was started. Returns what went wrong with the
    printer's answer, or "": once the command has gone, only its readings can say if it's printing."""
    _connected(group)
    # before the upload, so not even half a file is forgotten
    group.note_files({**group.mine(), ok.filename: False})
    try:
        return await _upload_and_start(group, ok)
    except Exception:
        group.note_files({**group.mine(), ok.filename: True})   # it will never print
        raise


async def _upload_and_start(group: Printer, ok: print_spool.Approved) -> str:
    began = time.monotonic()
    await _upload(group, ok)
    await _blink(group)
    await group.turn()
    await _push_trays(group, await asyncio.wait_for(_connected(group).canvas_status(), TRAY_WAIT_S))
    await group.turn()
    await _push_status(group, await _connected(group).status())
    await group.turn()
    if why := group.busy() or group.tray_refusal(ok):
        raise print_spool.NotApproved(why)
    if group._used >= began:            # someone may have left a part on the bed since the picture
        raise print_spool.NotApproved("the printer was used meanwhile")
    try:                                # pycentauri's own start_print can't name a tray
        await _connected(group)._cc2_request(1020, start_params(ok.filename, ok.tray), timeout=SEND_S)
    except print_spool.NotApproved:
        raise
    except Exception as exc:  # noqa: BLE001 (it may have got there)
        return str(exc) or repr(exc)
    return ""


async def cc2_stop(group: Printer) -> None:
    await group.turn()
    await _connected(group).stop()


async def _files(group: Printer) -> set[str]:
    """The names in the printer's own storage."""
    names: list[str] = []
    while True:
        await group.turn()
        page = await _connected(group).list_files(offset=len(names))
        got = [f["filename"] for f in page["file_list"]]
        names += got
        if len(names) >= page["total"]:
            return set(names)
        if not got:         # half a list would make a file look gone
            raise RuntimeError("the printer didn't give its whole list")


async def cc2_delete(group: Printer) -> None:
    """Delete our files whose jobs are over (P20), and believe it once the printer's list says so."""
    await group.turn()
    await _push_status(group, await _connected(group).status())
    await group.turn()
    if not (names := group.deletable()):        # as of that look, and any since
        return
    try:            # not pycentauri's delete_files: it asks twice at once, which P13 rules out
        await _connected(group)._cc2_request(1047, {"storage_media": "local", "file_path": names})
    except Exception as exc:  # noqa: BLE001 (it may have got there, or they were gone already)
        print(f"[printer] delete: {exc!r}", flush=True)
    left = await _files(group)
    if gone := [n for n in names if n not in left]:
        group.note_files({n: over for n, over in group.mine().items() if n not in gone})
        print(f"[printer] deleted from the printer: {', '.join(gone)}", flush=True)
    if stuck := [n for n in names if n in left]:
        raise RuntimeError(f"still on the printer: {', '.join(stuck)}")


async def tidy(group: Printer) -> None:
    """Its own task, so a slow answer can't hold up the readings."""
    while True:
        await asyncio.sleep(KEEP_S / 10)
        try:
            if group._deleter and group.deletable():
                await group._deleter()
        except Exception as exc:  # noqa: BLE001 (files left behind do no harm: say so, try again later)
            print(f"[printer] couldn't delete our files: {exc}; again in {KEEP_S:.0f} s", flush=True)
            await asyncio.sleep(KEEP_S)


async def cc2_loop(group: Printer, host: str, access_code: str, control: bool, light: bool = False,
                   stop: bool = False, start: bool = False, delete: bool = False) -> None:
    """Connect to the CC2 via pycentauri and stream status into the PVs (reconnect forever)."""
    try:
        from pycentauri import CC2Printer  # lazy so --sim/--list-pvs need no pycentauri
    except ImportError:
        raise SystemExit("pycentauri not installed → pip install pycentauri (or use --sim)")
    if start and not stop:          # not a reason to exit: the readings and their alarms still matter
        print("[printer] HESTIA_PRINTER_START needs HESTIA_PRINTER_STOP: starts stay off", flush=True)
        start = False
    group._stopper = (lambda: cc2_stop(group)) if stop else None
    group._starter = (lambda ok: cc2_start(group, ok)) if start else None
    group._deleter = (lambda: cc2_delete(group)) if delete else None
    allowed = ", ".join(n for n, on in (("setpoints and CMD", control), ("light", control or light),
                                        ("stop", stop), ("start", start),
                                        ("delete its own files", delete)) if on) or "nothing (read-only)"

    while True:
        printer = None
        try:
            printer = await CC2Printer.connect(host, access_code=access_code,
                                               enable_control=control or light or stop or start or delete,
                                               push_period_ms=2000)
            # pycentauri has one switch for every command, so it's our own flags that keep the rest shut
            group._printer, group._control = printer, control
            group._set_light = printer.set_light if control or light else None
            print(f"[printer] connected {host}; allowed: {allowed}", flush=True)
            first, trays_at = True, float("-inf")
            while True:
                await group.turn()
                st = await printer.status()
                if first:  # dump the raw payload once so we can verify/refine the field mapping
                    print("[printer] first status.raw:", json.dumps(st.raw)[:1000], flush=True)
                    first = False
                await _push_status(group, st)
                await asyncio.sleep(POLL_S)
                if time.monotonic() - trays_at >= TRAY_POLL_S:
                    trays_at = time.monotonic()
                    await group.turn()
                    try:
                        await _push_trays(group, await asyncio.wait_for(printer.canvas_status(), TRAY_WAIT_S))
                    except Exception as exc:  # noqa: BLE001 (its own request: the readings go on)
                        await group.trays_known(False, repr(exc))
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
# the real one was measured to (printer-session.md, 2026-12-28): 1066 just before the first layer; no
# "complete" at the end, but straight to idle with PROG at 100 and the name cleared; and FIL 0 except
# while printing, dropping ~3 s before the end. It can't pause.
SIM_JOB = "benchy_sim_ECC2_0.4_PLA+_0.20mm_Standard_with_a_name_longer_than_forty_chars.gcode"
SIM_LAYERS, SIM_LAYER_S = 200, 1.5
SIM_PHASES = (("heating", 8, 2, 1405), ("homing", 4, 2, 2801), ("leveling", 6, 2, 2901),
              ("preparing", 4, 2, 1066), ("printing", SIM_LAYERS * SIM_LAYER_S, 2, 2075))
SIM_NEVER = float("-inf")       # `elapsed` for a printer that hasn't run a job
# A stopped job: 1 to 9 s of stopping, then idle with PROG and LAYER back at 0, and the filament left in
# the head. The real one also says "stopped", for too short a time to be polled.
SIM_STOP = (("stopping", 5, 2, 2503),)
# What was in the trays that day, down to the empty one's old label: (id, name, color, status)
SIM_TRAYS = ((0, "PLA+", "#000000", 1), (1, "PLA Silk", "#F88D36", 1), (2, "ABS", "#FFF242", 0),
             (3, "PLA+", "#FFFFFF", 1))


def sim_canvas(head: int | None = None):
    """A pycentauri-shaped CanvasStatus with tray `head` (from 1) in the head."""
    trays = [SimpleNamespace(tray_id=i, filament_name=name, filament_color=color,
                             status=2 if head == i + 1 else status) for i, name, color, status in SIM_TRAYS]
    return SimpleNamespace(active_tray_id=-1 if head is None else head - 1,
                           canvas_list=[SimpleNamespace(connected=1, tray_list=trays)])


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
    left_in_head = stopped is not None and not running and printed > 0
    if stopped is not None and not running:
        printed = 0.0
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
                      "filament_detected": int(left_in_head or (sub == 2075 and remaining > 3)),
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
    now = {"t0": None if idle else time.monotonic(), "job": SIM_JOB, "n": 1, "light": 1, "stopped": None,
           "tray": 1, "head": None}         # the tray this job prints from, and the one in the head

    def answering() -> bool:
        return not (unplug and Path(unplug).exists())

    def elapsed() -> float:
        return SIM_NEVER if now["t0"] is None else (time.monotonic() - now["t0"]) * speed

    async def push():
        st = sim_status(elapsed(), now["job"], f"sim-{now['n']:04d}", now["light"], now["stopped"])
        if st.raw["_cc2"]["sub_status"] == 2075:
            now["head"] = now["tray"]       # swapped just before the first layer, not at the start
        elif group.stat.value == "printing" and now["stopped"] is None:
            now["head"] = None              # finished: it pulls the filament back
        await _push_status(group, st)
        await _push_trays(group, sim_canvas(now["head"]))

    def told() -> None:
        if not answering():
            raise ConnectionError("no answer")

    async def starter(ok: print_spool.Approved):
        told()
        now.update(t0=time.monotonic(), job=ok.filename, n=now["n"] + 1, stopped=None, tray=ok.tray)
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
                        asyncio.ensure_future(watch_silence(group, silent_s)),
                        asyncio.ensure_future(tidy(group))]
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
        if not code:
            raise SystemExit("set HESTIA_PRINTER_ACCESS_CODE (from the printer touchscreen) for --cc2")
        control, light, stop, start, delete = (
            os.environ.get(f"HESTIA_PRINTER_{what}", "").lower() in ("1", "true", "yes", "on")
            for what in ("CONTROL", "LIGHT", "STOP", "START", "DELETE"))
        source, hook = f"CC2 {cc2_host}", \
            _startup_hook(group, SILENT_S, cc2_loop, cc2_host, code, control, light, stop, start, delete)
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
