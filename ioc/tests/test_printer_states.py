"""The printer IOC's STAT comes from the CC2's own state codes, and the sim walks the same codes.

    python -m pytest ioc
"""
from __future__ import annotations

import asyncio
import inspect
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

os.environ["HESTIA_PRINTER_AREA"] = "LR"        # forced, so a contributor's env can't move the PVs
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import printer_ioc as p  # noqa: E402

# A real CC2 status, as the deployed IOC logged it mid-print (2026-12-06); job name made neutral.
LIVE_RAW = {
    "CurrentStatus": [2], "TempOfNozzle": 219, "TempTargetNozzle": 220, "TempOfHotbed": 54,
    "TempTargetHotbed": 55, "TempOfBox": 31, "TempTargetBox": 0,
    "CurrentFanSpeed": {"ModelFan": 227, "AuxiliaryFan": 0, "BoxFan": 25},
    "LightStatus": {"SecondLight": 1}, "TimeLapseStatus": 0,
    "PrintInfo": {"Status": 13, "Filename": "ECC2_0.4_a_part_with_a_long_descriptive_name_Elegoo PLA+_0.16_5h44m.gcode",
                  "CurrentLayer": 275, "TotalLayer": None, "Progress": 93,
                  "TaskId": "de1e975c-fcd5-4cd6-a317-2ca816b4df56"},
    "_cc2": {"speed_mode": 1, "machine_status": 2, "sub_status": 2075, "sub_status_reason_code": 0,
             "filament_detected": 1, "remaining_time_sec": 1320, "exception_status": []},
}


def live_status():
    pi = LIVE_RAW["PrintInfo"]
    return SimpleNamespace(
        temp_nozzle=219, temp_nozzle_target=220, temp_bed=54, temp_bed_target=55, temp_chamber=31,
        progress=pi["Progress"], filename=pi["Filename"], raw=LIVE_RAW, state=13,
        print_info=SimpleNamespace(current_layer=pi["CurrentLayer"], total_layer=pi["TotalLayer"]))


def pushed(st):
    _pvdb, g = p.build()
    asyncio.run(p._push_status(g, st))
    return g


def test_the_sims_layer_counts_like_the_real_one():
    """LAYER is the one being printed: 0 until the first, 1 during it, 2 once it's done (historian,
    7 of 7 jobs, 2026-12-07 to 12-11). The first-layer picture waits for the 2."""
    start = sum(d for name, d, *_ in p.SIM_PHASES if name != "printing")
    layers = [p.sim_status(start + t).print_info.current_layer for t in (-1, 0, 0.1, 1.4, 1.6, 299.9)]
    assert layers == [0, 0, 1, 1, 2, p.SIM_LAYERS]
    assert p.sim_status(start + 1.4).progress == 0


@pytest.mark.parametrize("machine,sub,want", [
    (1, 0, "idle"), (0, 0, "idle"),
    (2, 1405, "heating"), (2, 2801, "homing"), (2, 2901, "leveling"), (2, 2075, "printing"),
    (2, 2501, "pausing"), (2, 2502, "paused"), (2, 2505, "paused"), (2, 2401, "resuming"),
    (2, 2503, "stopping"), (2, 2504, "stopped"), (2, 2077, "complete"),
    (3, 1133, "filament"), (5, 0, "leveling"), (6, 0, "error"),
    # seen on 2026-12-28, in the measurement session
    (2, 0, "preparing"), (2, 1066, "preparing"), (2, 2402, "resuming"),
    (11, 3000, "uploading"), (11, 3001, "uploading"),
])
def test_each_known_code_has_its_word(machine, sub, want):
    assert p.state_word(machine, sub) == want
    assert want in p.STATES


@pytest.mark.parametrize("machine,sub", [(2, 9999), (7, 0), (None, None)])
def test_an_unknown_code_is_shown_not_guessed(machine, sub):
    """'printing' for a code nobody has seen could hide a pause or a finished job."""
    assert p.state_word(machine, sub) == f"state:{machine}/{sub}"


def test_a_loaded_filename_no_longer_means_printing():
    st = live_status()
    st.raw = {**LIVE_RAW, "_cc2": {**LIVE_RAW["_cc2"], "sub_status": 2077}}
    assert pushed(st).stat.value == "complete"


def test_the_live_payload_maps_cleanly():
    g = pushed(live_status())
    assert g.stat.value == "printing"
    assert g.substat.value == 2075
    assert g.taskid.value == "de1e975c-fcd5-4cd6-a317-2ca816b4df56"
    assert g.job.value == LIVE_RAW["PrintInfo"]["Filename"]            # whole, not cut at 40
    assert len(g.job.value) > 40
    assert g.prog.value == 93.0 and g.eta.value == 1320


def test_the_sim_walks_every_phase_in_order_then_idles():
    seen, t = [], 0.0
    end = sum(ph[1] for ph in p.SIM_PHASES) + 10
    while t < end:
        codes = p.sim_status(t).raw["_cc2"]
        word = p.state_word(codes["machine_status"], codes["sub_status"])
        if not seen or seen[-1] != word:
            seen.append(word)
        t += 0.5
    assert seen == ["heating", "homing", "leveling", "preparing", "printing", "idle"]
    assert seen == [ph[0] for ph in p.SIM_PHASES] + ["idle"]


def test_the_sim_goes_through_the_real_mapping():
    g = pushed(p.sim_status(60.0))                      # mid-print
    assert g.stat.value == "printing" and g.job.value == p.SIM_JOB and len(p.SIM_JOB) > 40
    assert g.fil.value == 1
    idle = pushed(p.sim_status(1e6))                    # finished, as the real one leaves it
    assert idle.stat.value == "idle" and idle.job.value == "" and idle.taskid.value == ""
    assert idle.prog.value == 100.0 and idle.fil.value == 0
    fresh = pushed(p.sim_status(p.SIM_NEVER))           # --sim-idle: no job yet
    assert fresh.stat.value == "idle" and fresh.prog.value == 0.0 and fresh.noz_rbv.value > 0


# --- START: only an approved job, only when idle, and never on a real printer -----------------------
JOB, GCODE = "abcd1234", b"; sim G-code"


def approved(spool, expires=None, sha=None, tray=1, material="PLA+", color="#000000"):
    p.print_spool.gcode_path(spool, JOB).write_bytes(GCODE)
    p.print_spool.approve(spool, JOB, filename="hestia-abcd1234-cube.gcode", approved_by="olive",
                          gcode_sha256=sha or p.print_spool.sha256(GCODE),
                          expires=time.time() + 60 if expires is None else expires,
                          tray=tray, material=material, color=color)


def start(spool, job=JOB, elapsed=p.SIM_NEVER, starter=True, times=1, trays=p.sim_canvas):
    """Write START:VAL `times` times on a printer in the given sim state -> (group, what was sent)."""
    sent = []

    async def send(filename, gcode, tray):
        sent.append((filename, gcode, tray))

    async def go():
        _pvdb, g = p.build()
        g._spool = spool
        g._starter = send if starter else None
        await p._push_status(g, p.sim_status(elapsed))
        await p._push_trays(g, trays())
        for _ in range(times):
            await g.start.write(job)
        return g
    return asyncio.run(go()), sent


def test_an_approved_job_is_sent_once(tmp_path):
    approved(tmp_path)
    g, sent = start(tmp_path, times=2)
    assert sent == [("hestia-abcd1234-cube.gcode", GCODE, 1)]
    assert g.start_rbv.value == JOB and g.start_msg.value == "no approval for this job"


def test_a_stray_caput_does_nothing(tmp_path):
    p.print_spool.gcode_path(tmp_path, JOB).write_bytes(GCODE)      # sliced, but nobody approved it
    g, sent = start(tmp_path)
    assert sent == [] and g.start_rbv.value == "" and g.start_msg.value == "no approval for this job"


@pytest.mark.parametrize("bad,why", [
    ({"expires": 1.0}, "approval expired"), ({"sha": "0" * 64}, "G-code isn't what was approved")])
def test_an_approval_is_for_that_gcode_and_for_a_minute(tmp_path, bad, why):
    approved(tmp_path, **bad)
    g, sent = start(tmp_path)
    assert sent == [] and g.start_msg.value == why


@pytest.mark.parametrize("job", ["../abcd1234", "", "ABCD1234", "a" * 21])
def test_only_a_job_id_reaches_the_file_system(tmp_path, job):
    g, sent = start(tmp_path, job=job)
    assert sent == [] and g.start_msg.value == "not a job id"


def test_never_over_a_running_job_and_the_approval_survives(tmp_path):
    approved(tmp_path)
    g, sent = start(tmp_path, elapsed=60.0)
    assert sent == [] and g.start_msg.value == "printer busy"
    assert (tmp_path / f"{JOB}.approved.json").exists()


def test_the_real_printer_has_no_start_path(tmp_path):
    """Until the design passes its gate: only sim_loop may set _starter."""
    approved(tmp_path)
    g, sent = start(tmp_path, starter=False)
    assert sent == [] and g.start_msg.value == "start isn't built for this printer"
    assert "_starter" not in inspect.getsource(p.cc2_loop)


@pytest.mark.parametrize("change,why", [
    ({"tray": 3, "material": "ABS", "color": "#FFF242"}, "tray 3 is empty"),       # its old label says ABS
    ({"tray": 4}, "tray 4 isn't what was approved"),                               # PLA+ too, but white
    ({"tray": 2}, "tray 2 isn't what was approved"),                               # PLA Silk isn't PLA+
    ({"tray": 0}, "no such tray"), ({"tray": 5}, "no such tray"),
])
def test_a_start_checks_the_tray_it_names(tmp_path, change, why):
    approved(tmp_path, **change)
    g, sent = start(tmp_path)
    assert sent == [] and g.start_msg.value == why and len(why) < 40


def test_no_start_when_the_trays_are_unknown(tmp_path):
    approved(tmp_path)
    g, sent = start(tmp_path, trays=lambda: SimpleNamespace(active_tray_id=-1, canvas_list=[]))
    assert sent == [] and g.start_msg.value == "the printer hasn't said what's loaded"


# --- the trays ----------------------------------------------------------------------------------
def tray_pvs(g):
    return [tuple(pv.value for pv in g.tray(n)) for n in range(1, p.TRAYS + 1)]


def test_the_real_payload_reads_as_the_screen_shows_it():
    """The printer's own answer after part D (2026-12-28), through the driver's own model."""
    from pycentauri import CanvasStatus
    trays = [{"tray_id": i, "filament_name": n, "filament_type": t, "filament_color": c, "status": s}
             for i, n, t, c, s in ((0, "PLA+", "PLA", "#000000", 1), (1, "PLA Silk", "PLA", "#F88D36", 1),
                                   (2, "ABS", "ABS", "#FFF242", 0), (3, "PLA+", "PLA", "#FFFFFF", 2))]
    real = CanvasStatus.from_payload({"canvas_info": {
        "active_canvas_id": 0, "active_tray_id": 3, "auto_refill": False,
        "canvas_list": [{"canvas_id": 0, "connected": 1, "tray_list": trays}]}, "error_code": 0})
    _pvdb, g = p.build()
    asyncio.run(p._push_trays(g, real))
    assert tray_pvs(g) == [("loaded", "PLA+", "#000000"), ("loaded", "PLA Silk", "#F88D36"),
                           ("empty", "", ""), ("in use", "PLA+", "#FFFFFF")]
    assert g.tray_act.value == 4                        # its id 3 is the screen's 4
    asyncio.run(p._push_trays(g, p.sim_canvas()))
    assert g.tray_act.value == 0                        # -1: nothing in the head


def test_unanswered_trays_go_invalid_alone_and_the_readings_carry_on(monkeypatch):
    import pycentauri
    pvdb, g = p.build()
    fake, asked = FakePrinter(), []

    async def status():
        asked.append("status")
        return live_status()

    async def canvas_status():
        asked.append("canvas")
        if asked.count("canvas") == 2:
            await asyncio.sleep(60)                     # one lost answer
        return p.sim_canvas(1)
    fake.status, fake.canvas_status = status, canvas_status

    async def connect(host, **k):
        return fake
    monkeypatch.setattr(pycentauri, "CC2Printer", SimpleNamespace(connect=connect))
    monkeypatch.setattr(p, "POLL_S", 0.03)
    monkeypatch.setattr(p, "TRAY_POLL_S", 0.2)
    monkeypatch.setattr(p, "TRAY_WAIT_S", 0.2)
    seen = []

    async def go():
        await g.lost()
        task = asyncio.ensure_future(p.cc2_loop(g, "h", "code", False))
        until = time.monotonic() + 1.5
        while time.monotonic() < until:
            await asyncio.sleep(0.03)
            seen.append((g.stat.alarm.severity, g.tray1_mat.alarm.severity, g.tray1_mat.value))
        task.cancel()
    asyncio.run(go())
    runs = [x for i, x in enumerate(seen) if i == 0 or x != seen[i - 1]]
    assert (0, 3, "PLA+") in runs and runs[-1] == (0, 0, "PLA+")       # lost, last values kept, then back
    assert not any(a == b == "canvas" for a, b in zip(asked, asked[1:]))


def test_the_tray_wait_leaves_time_for_a_reading():
    """P13 and P15 together: a lost tray answer plus the gaps around it stays under the silence limit."""
    assert p.TRAY_WAIT_S + 2 * p.POLL_S < p.SILENT_S / 2 and p.TRAY_POLL_S > 2 * p.POLL_S


# --- the light: its own permission, and never a quiet no-op ------------------------------------
class FakePrinter:
    """Records every command, whichever it is."""
    def __init__(self):
        self.did = []

    def __getattr__(self, name):
        async def call(*a, **k):
            self.did.append((name, *a, *k.values()))
            if name == "status":
                raise ConnectionError("gone")       # one pass of the loop is all these tests need
        return call


def connected(monkeypatch, **allow):
    """The real cc2_loop against a fake printer, stopped while it's still connected."""
    import pycentauri
    fake, asked = FakePrinter(), {}

    async def connect(host, **k):
        asked.update(k)
        return fake

    monkeypatch.setattr(pycentauri, "CC2Printer", SimpleNamespace(connect=connect))
    _pvdb, group = p.build()

    async def go(then):
        seen = asyncio.Event()

        async def status():
            seen.set()
            await asyncio.sleep(60)

        fake.status = status
        task = asyncio.ensure_future(p.cc2_loop(group, "h", "code", **allow))
        await asyncio.wait_for(seen.wait(), 5)
        try:
            return await then(group)
        finally:
            task.cancel()
    return fake, asked, go


def test_allowing_the_light_opens_nothing_else(monkeypatch):
    fake, asked, go = connected(monkeypatch, control=False, light=True)

    async def then(g):
        await g.light_val.write(1)
        await g.noz_val.write(210.0)
        await g.bed_val.write(60.0)
        await g.spd.write("sport")
        for c in ("pause", "resume", "stop"):
            await g.cmd.write(c)
        await g.start.write("a-job")
    asyncio.run(go(then))
    assert asked["enable_control"] is True          # pycentauri has only the one switch
    assert [d for d in fake.did if d[0] != "close"] == [("set_light", True)]


def test_the_light_is_refused_out_loud_unless_allowed(monkeypatch):
    fake, asked, go = connected(monkeypatch, control=False)

    async def then(g):
        with pytest.raises(RuntimeError, match="disabled"):
            await g.light_val.write(1)
    asyncio.run(go(then))
    assert asked["enable_control"] is False
    assert [d for d in fake.did if d[0] != "close"] == []


def test_the_light_is_refused_with_no_printer_or_a_bad_value():
    _pvdb, group = p.build()

    async def go():
        with pytest.raises(RuntimeError, match="not connected"):
            await group.light_val.write(1)
        with pytest.raises(ValueError):
            await group.light_val.write(2)
    asyncio.run(go())


def test_a_lost_printer_takes_the_light_with_it(monkeypatch):
    import pycentauri
    fake = FakePrinter()                            # its status() raises

    async def connect(host, **k):
        return fake
    monkeypatch.setattr(pycentauri, "CC2Printer", SimpleNamespace(connect=connect))
    _pvdb, group = p.build()

    async def go():
        task = asyncio.ensure_future(p.cc2_loop(group, "h", "code", False, True))
        await asyncio.sleep(0.2)
        assert ("status",) in fake.did and group._set_light is None
        task.cancel()
    asyncio.run(go())


# --- P15: a printer that stops answering -----------------------------------------------------------
READINGS = [n for n in p.pv_table() if not n.endswith((":VAL", "START:RBV", "START:MSG", "STOP:RBV", "STOP:MSG"))]


def severities(pvdb):
    return {n: int(c.alarm.severity) for n, c in pvdb.items()}


def test_every_reading_goes_invalid_together_and_keeps_its_value():
    pvdb, g = p.build()

    async def go():
        await p._push_status(g, live_status())
        assert set(severities(pvdb).values()) == {0}
        await g.lost()
        sev = severities(pvdb)
        assert {n for n, s in sev.items() if s == 3} == set(READINGS) and len(READINGS) > 15
        assert g.stat.value == "printing" and g.noz_rbv.value == 219
        await p._push_status(g, live_status())
        assert {n for n, s in severities(pvdb).items() if s == 3} == {n for n in READINGS if ":TRAY" in n}
        await p._push_trays(g, p.sim_canvas())          # asked for on their own, so back on their own
        assert set(severities(pvdb).values()) == {0}
    asyncio.run(go())


def test_a_silent_printer_is_noticed_while_its_loop_hangs(monkeypatch):
    """The real failure: status() just waits. What marks the readings can't be the loop that waits."""
    import pycentauri
    pvdb, g = p.build()
    fake, answers = FakePrinter(), [live_status(), live_status()]

    async def status():
        if answers:
            return answers.pop()
        await asyncio.sleep(60)
    fake.status = status

    async def connect(host, **k):
        return fake
    monkeypatch.setattr(pycentauri, "CC2Printer", SimpleNamespace(connect=connect))
    monkeypatch.setattr(p, "POLL_S", 0.05)

    async def go():
        await g.lost()                                  # as main() does before serving
        tasks = [asyncio.ensure_future(p.cc2_loop(g, "h", "code", False)),
                 asyncio.ensure_future(p.watch_silence(g, 0.3))]
        await asyncio.sleep(0.1)
        assert g.stat.alarm.severity == 0
        await asyncio.sleep(0.6)
        assert g.stat.alarm.severity == 3 and g.stat.value == "printing"
        for t in tasks:
            t.cancel()
    asyncio.run(go())


def test_the_limit_meets_p15_but_outlasts_one_lost_answer():
    from pycentauri import client
    assert client.DEFAULT_REQUEST_TIMEOUT + 5 + 1 < p.SILENT_S <= 28


def test_no_start_on_a_printer_that_isnt_answering(tmp_path):
    approved(tmp_path)
    sent = []

    async def send(*a):
        sent.append(a)

    async def go():
        _pvdb, g = p.build()
        g._spool, g._starter = tmp_path, send
        await p._push_status(g, p.sim_status(p.SIM_NEVER))
        await p._push_trays(g, p.sim_canvas())
        await g.lost()
        await g.start.write(JOB)
        return g
    g = asyncio.run(go())
    assert sent == [] and "isn't answering" in g.start_msg.value
    assert (tmp_path / f"{JOB}.approved.json").exists()


def test_a_refused_light_no_longer_marks_the_readings():
    pvdb, g = p.build()

    async def go():
        await p._push_status(g, live_status())
        with pytest.raises(RuntimeError):
            await g.light_val.write(1)
        assert g.noz_rbv.alarm.severity == 0
    asyncio.run(go())


# --- P14: stop one print, by its task id ---------------------------------------------------------
def stop(task, elapsed=60.0, stopper=True, lost=False):
    stops = []

    async def do():
        stops.append(1)

    async def go():
        _pvdb, g = p.build()
        g._stopper = do if stopper else None
        await p._push_status(g, p.sim_status(elapsed))
        if lost:
            await g.lost()
        await g.stop_val.write(task)
        return g
    g = asyncio.run(go())
    return len(stops), g.stop_rbv.value, g.stop_msg.value


def test_stop_stops_the_print_it_names():
    assert stop("sim-0001") == (1, "sim-0001", "")
    assert stop("sim-0001", lost=True) == (1, "sim-0001", "")       # quiet isn't deaf: try


@pytest.mark.parametrize("task,elapsed", [("sim-0000", 60.0), ("", 60.0), ("sim-0001", 1e6), ("", 1e6)])
def test_stop_does_nothing_to_another_print_or_an_idle_printer(task, elapsed):
    assert stop(task, elapsed) == (0, "", "that print isn't running")


def test_the_real_printer_has_no_stop_path_yet():
    assert stop("sim-0001", stopper=False) == (0, "", "stop isn't built for this printer")
    assert "_stopper" not in inspect.getsource(p.cc2_loop)


def test_a_stopped_sim_job_ends_like_the_real_one():
    """Measured 3 of 3: a few seconds of stopping, then idle, PROG and LAYER at 0, filament in the head."""
    words = []
    for t in range(100, 112):
        cc = p.sim_status(float(t), stopped=102.5).raw["_cc2"]
        words.append(p.state_word(cc["machine_status"], cc["sub_status"]))
    assert list(dict.fromkeys(words)) == ["printing", "stopping", "idle"]
    over = pushed(p.sim_status(1e6, stopped=102.5))
    assert (over.job.value, over.taskid.value, over.prog.value, over.layer.value, over.fil.value) == ("", "", 0, 0, 1)
    assert pushed(p.sim_status(1e6, stopped=5.0)).fil.value == 0         # stopped before it loaded any
