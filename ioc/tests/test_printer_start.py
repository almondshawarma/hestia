"""Starting and stopping the real printer, against a stand-in for it (docs/design/printer-jobs.md)."""
from __future__ import annotations

import asyncio
import inspect
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("pycentauri")

import pycentauri  # noqa: E402
from standin_printer import StandIn, lost_answer, p  # noqa: E402
from test_printer_states import GCODE, JOB, approved  # noqa: E402

NAME = "hestia-abcd1234-cube.gcode"
GAP = 0.05


@pytest.fixture
def printer(monkeypatch):
    s = StandIn()
    monkeypatch.setattr(pycentauri, "CC2Printer", SimpleNamespace(connect=s.connect))
    monkeypatch.setattr(p, "POLL_S", GAP)
    monkeypatch.setattr(p, "BLINK_S", 8 * GAP)
    monkeypatch.setattr(p, "TRAY_POLL_S", 0.4)
    yield s
    s.shut()


def run(printer, spool, then, **allow):
    """The real loop against the stand-in until it has heard everything, then `then(group)`."""
    async def go():
        _pvdb, g = p.build()
        await g.lost()
        await g.trays_known(False)
        g._spool = spool
        task = asyncio.ensure_future(p.cc2_loop(g, "h", "code", False, **{"stop": True, "start": True, **allow}))
        for _ in range(200):
            await asyncio.sleep(0.02)
            if not g._silent and g._trays_known:
                break
        try:
            await then(g)
        finally:
            task.cancel()
        return g
    return asyncio.run(go())


def start(printer, spool, meanwhile=None, **allow):
    async def then(g):
        put = asyncio.ensure_future(g.start.write(JOB))
        if meanwhile:
            await meanwhile(g)
        await put
    return run(printer, spool, then, **allow)


def told(printer, what):
    return [d for _t, w, d in printer.asked if w == what]


# --- the start ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("tray,material,color", [(1, "PLA+", "#000000"), (2, "PLA Silk", "#F88D36"),
                                                 (4, "PLA+", "#FFFFFF")])
def test_it_uploads_the_approved_bytes_and_starts_them_from_the_approved_tray(printer, tmp_path, tray,
                                                                              material, color):
    approved(tmp_path, tray=tray, material=material, color=color)
    g = start(printer, tmp_path)
    assert (g.start_rbv.value, g.start_msg.value) == (JOB, "")
    assert printer.files == {NAME: GCODE}
    assert told(printer, "method 1020") == [{
        "storage_media": "local", "filename": NAME,
        "config": {"printer_check": True, "slot_map": [{"t": 0, "canvas_id": 0, "tray_id": tray - 1}]}}]
    assert printer.tray == tray


def test_a_file_of_several_chunks_arrives_whole(printer, tmp_path, monkeypatch):
    big = bytes(range(256)) * 12_000                    # 3 MB: the driver sends 1 MiB at a time
    monkeypatch.setattr("test_printer_states.GCODE", big)
    approved(tmp_path)
    start(printer, tmp_path)
    assert printer.files == {NAME: big} and printer.job == NAME


def test_the_light_blinks_before_anything_moves_and_goes_back(printer, tmp_path):
    for light in (0, 1):
        approved(tmp_path)
        printer.asked.clear()
        printer.light, printer.t0 = light, None
        start(printer, tmp_path)
        order = [w for _t, w, _d in printer.asked]
        blinks, go = [i for i, w in enumerate(order) if w == "light"], order.index("method 1020")
        assert len(blinks) >= 4 and max(blinks) < go
        assert told(printer, "light")[0] is not bool(light) and printer.light == light
        times = [t for t, w, _d in printer.asked if w == "light"]
        assert times[-1] - times[0] >= p.BLINK_S * 0.6


def test_no_blink_no_start(printer, tmp_path):
    approved(tmp_path)
    printer.on["light"] = lost_answer
    g = start(printer, tmp_path)
    assert "start failed" in g.start_msg.value and g.start_rbv.value == "" and printer.job == ""


def test_it_never_asks_the_printer_twice_within_the_gap(printer, tmp_path):
    """P13, with the readings, the trays, the blinking and the start all wanting to ask."""
    approved(tmp_path)
    start(printer, tmp_path)
    times = [t for t, _w, _d in printer.asked]
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert len(times) > 10 and min(gaps) > GAP * 0.6, [(w, round(g, 3)) for (_t, w, _d), g in zip(printer.asked[1:], gaps)]


def test_the_readings_carry_on_during_a_long_upload(printer, tmp_path):
    approved(tmp_path)
    printer.upload_s = 0.8
    seen = []

    async def meanwhile(g):
        await asyncio.sleep(0.2)
        before = len(told(printer, "status"))
        await asyncio.sleep(0.4)
        seen.append(len(told(printer, "status")) - before)
    start(printer, tmp_path, meanwhile)
    assert seen[0] >= 3 and printer.job == NAME


# --- what stops it ------------------------------------------------------------------------------------
def test_an_upload_that_takes_too_long_starts_nothing(printer, tmp_path, monkeypatch):
    monkeypatch.setattr(p, "UPLOAD_S", 0.2)
    printer.upload_s = 1.0
    approved(tmp_path)
    g = start(printer, tmp_path)
    assert g.start_msg.value.startswith("upload took over") and printer.job == "" and told(printer, "light") == []


def test_a_refused_upload_starts_nothing(printer, tmp_path, monkeypatch):
    monkeypatch.setattr("standin_printer.CODE", "changed")
    monkeypatch.setattr(printer, "upload_file", lambda path, **k: p_upload(path, **k))

    async def p_upload(path, *, remote_name, timeout):
        from pycentauri import upload
        return await upload.upload_cc2("127.0.0.1", path, access_code="old", remote_name=remote_name,
                                       timeout=timeout)
    approved(tmp_path)
    g = start(printer, tmp_path)
    assert "start failed" in g.start_msg.value and printer.job == "" and printer.files == {}


@pytest.mark.parametrize("still_going,why", [(True, "printer busy"), (False, "the printer was used meanwhile")])
def test_a_print_from_the_touchscreen_during_the_upload_wins(printer, tmp_path, still_going, why):
    """Even one that's over by then: what it made may still be on the bed."""
    approved(tmp_path)
    printer.upload_s = 2.0

    async def meanwhile(g):
        await asyncio.sleep(0.1)
        printer.begin("someone-elses.gcode")
        while g.job.value != "someone-elses.gcode":      # until the IOC has seen it
            await asyncio.sleep(0.01)
        if not still_going:
            printer.t0 = None
    g = start(printer, tmp_path, meanwhile)
    assert g.start_msg.value == why and told(printer, "method 1020") == [] and told(printer, "stop") == []


def test_a_spool_swapped_during_the_upload_stops_the_start(printer, tmp_path):
    approved(tmp_path)
    printer.upload_s = 0.4

    async def meanwhile(g):
        await asyncio.sleep(0.1)
        printer.canvas.canvas_list[0].tray_list[0].filament_color = "#FFFFFF"
    g = start(printer, tmp_path, meanwhile)
    assert g.start_msg.value == "tray 1 isn't what was approved" and told(printer, "method 1020") == []


def test_a_fault_stops_the_start(printer, tmp_path):
    approved(tmp_path)

    async def then(g):
        g.alm._data["value"] = 1
        assert g.busy() == "the printer reports a fault"
    run(printer, tmp_path, then)


def test_one_start_at_a_time_and_the_second_keeps_its_approval(printer, tmp_path):
    approved(tmp_path)
    printer.upload_s = 0.4
    msgs = []

    async def meanwhile(g):
        await asyncio.sleep(0.1)
        approved(tmp_path)
        await g.start.write(JOB)
        msgs.append(g.start_msg.value)
    start(printer, tmp_path, meanwhile)
    assert msgs == ["another start is under way"] and len(told(printer, "method 1020")) == 1
    assert (tmp_path / f"{JOB}.approved.json").exists()


@pytest.mark.parametrize("starts", [True, False])
def test_an_unanswered_start_is_sent_not_failed(printer, tmp_path, starts):
    """Calling it failed would be wrong half the time, and invite a second one: the readings decide."""
    approved(tmp_path)

    def answer():
        if starts:
            printer.begin(NAME)
        lost_answer()
    printer.on["method 1020"] = answer
    g = start(printer, tmp_path)
    assert g.start_rbv.value == JOB and "timed out" in g.start_msg.value
    assert len(told(printer, "method 1020")) == 1


# --- the stop -----------------------------------------------------------------------------------------
def test_a_stop_reaches_the_print_it_names_and_only_that_one(printer, tmp_path):
    async def then(g):
        printer.begin("someone-elses.gcode")
        await asyncio.sleep(0.3)
        await g.stop_val.write("task-9")
        assert told(printer, "stop") == [] and g.stop_msg.value == "that print isn't running"
        await g.stop_val.write("task-1")
        assert told(printer, "stop") == [None] and (g.stop_rbv.value, g.stop_msg.value) == ("task-1", "")
    run(printer, tmp_path, then, start=False)


def test_a_lost_answer_doesnt_hold_up_a_stop(printer, tmp_path):
    waits = []

    async def then(g):
        printer.begin("x.gcode")
        await asyncio.sleep(0.3)
        ask = printer.status

        async def hangs():
            await ask()
            await asyncio.sleep(60)
        printer.status = hangs
        await asyncio.sleep(0.2)
        t = time.monotonic()
        await g.stop_val.write("task-1")
        waits.append(time.monotonic() - t)
    run(printer, tmp_path, then, start=False)
    assert waits[0] < 5 * GAP


# --- the switches --------------------------------------------------------------------------------------
@pytest.mark.parametrize("allow,starts,stops", [({"stop": False, "start": False}, False, False),
                                                ({"stop": True, "start": False}, False, True)])
def test_each_is_off_unless_its_own_switch_is_on(printer, tmp_path, allow, starts, stops):
    approved(tmp_path)

    async def then(g):
        await g.start.write(JOB)
        assert g.start_msg.value == "starts are off for this printer"
        for pv, value in ((g.noz_val, 210.0), (g.bed_val, 60.0), (g.spd, "sport"), (g.cmd, "stop")):
            await pv.write(value)
        printer.begin("x.gcode")
        await asyncio.sleep(0.3)
        await g.stop_val.write("task-1")
    run(printer, tmp_path, then, **allow)
    assert len(told(printer, "stop")) == stops and printer.files == {} and told(printer, "method 1020") == []


def test_no_starting_what_cant_be_stopped_and_the_readings_carry_on(printer, tmp_path):
    approved(tmp_path)
    g = start(printer, tmp_path, stop=False)
    assert g.start_msg.value == "starts are off for this printer" and printer.files == {}
    assert g.stat.alarm.severity == 0


def test_the_driver_still_takes_these_calls():
    """_cc2_request is the driver's own, not its public API, so requirements.txt pins the version."""
    from pycentauri.cc2 import CC2Printer
    inspect.signature(CC2Printer._cc2_request).bind(None, 1020, {}, timeout=1.0)
    inspect.signature(CC2Printer.upload_file).bind(None, "x", remote_name="y", timeout=1.0)
    for name in ("stop", "status", "canvas_status"):
        inspect.signature(getattr(CC2Printer, name)).bind(None)
    inspect.signature(CC2Printer.list_files).bind(None, offset=0)
    inspect.signature(CC2Printer.set_light).bind(None, True)
