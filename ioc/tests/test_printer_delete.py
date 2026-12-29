"""Deleting Hestia's own files from the printer, against a stand-in for it (P20, docs/design/printer-jobs.md)."""
from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("pycentauri")

from standin_printer import lost_answer, p  # noqa: E402
from test_printer_start import GAP, NAME, printer, run, told  # noqa: E402, F401
from test_printer_states import JOB, approved  # noqa: E402

THEIRS = {"benchy.gcode": b"x", "hestia-0000aaaa-looks-like-ours.gcode": b"x"}


@pytest.fixture(autouse=True)
def soon(monkeypatch, printer):  # noqa: F811
    monkeypatch.setattr(p, "KEEP_S", 0.6)
    printer.files.update(THEIRS)


def listed(spool):
    try:
        return json.loads((spool / p.print_spool.ON_PRINTER).read_text())
    except FileNotFoundError:
        return {}


def day(printer, spool, then, delete=True):  # noqa: F811
    """`then(g)` with the real loop and the clean-up task running, as main() starts them."""
    async def both(g):
        task = asyncio.ensure_future(p.tidy(g))
        try:
            await then(g)
        finally:
            task.cancel()
    return run(printer, spool, both, delete=delete)


async def ours_prints(g, spool):
    approved(spool)
    await g.start.write(JOB)
    assert g.start_rbv.value == JOB
    await asyncio.sleep(5 * GAP)


async def long_after():
    await asyncio.sleep(3 * p.KEEP_S)


def deletes(printer):  # noqa: F811
    return [d["file_path"] for d in told(printer, "method 1047")]


@pytest.mark.parametrize("how", ["finished", "stopped"])
def test_our_file_goes_once_its_job_is_over_and_nothing_else_does(printer, tmp_path, how):  # noqa: F811
    async def then(g):
        await ours_prints(g, tmp_path)
        await long_after()
        assert deletes(printer) == [] and NAME in printer.files         # still printing
        if how == "stopped":
            printer.speed = 100
            await g.stop_val.write(g.taskid.value)
        else:
            printer.speed = 1e6
        await asyncio.sleep(p.KEEP_S / 2)
        assert deletes(printer) == []                                   # over, but only just
        await long_after()
    day(printer, tmp_path, then)
    assert deletes(printer) == [[NAME]] and printer.files == THEIRS and listed(tmp_path) == {}


def test_nothing_goes_without_its_switch_but_the_list_is_kept(printer, tmp_path):  # noqa: F811
    async def then(g):
        await ours_prints(g, tmp_path)
        printer.t0 = None
        await long_after()
    day(printer, tmp_path, then, delete=False)
    assert deletes(printer) == [] and listed(tmp_path) == {NAME: True}


def test_a_file_that_never_printed_goes_too(printer, tmp_path):  # noqa: F811
    approved(tmp_path)
    printer.on["light"] = lost_answer

    async def then(g):
        await g.start.write(JOB)
        assert NAME in printer.files
        await long_after()
    day(printer, tmp_path, then)
    assert printer.files == THEIRS


def test_not_while_its_start_is_under_way(printer, tmp_path, monkeypatch):  # noqa: F811
    """The printer is idle all through the upload and the blinking. Not even an older file of ours goes:
    a start has enough to ask the printer."""
    monkeypatch.setattr(p, "BLINK_S", 3 * p.KEEP_S)
    printer.files["hestia-older.gcode"] = b"x"
    p.print_spool.save_on_printer(tmp_path, {NAME: True, "hestia-older.gcode": True})

    async def then(g):
        await ours_prints(g, tmp_path)
    day(printer, tmp_path, then)
    assert deletes(printer) == [] and printer.job == NAME


@pytest.mark.parametrize("lost", ["silence", "restart"])
def test_a_print_we_lost_sight_of_keeps_its_file_until_another_has_run(printer, tmp_path, lost):  # noqa: F811
    """After a power cut it reads idle, and it may still offer to resume."""
    async def cut_off(g):
        await ours_prints(g, tmp_path)
        if lost == "silence":
            await g.lost()
            printer.t0 = None
            await long_after()

    async def later(g):
        await long_after()
        assert deletes(printer) == [] and listed(tmp_path) == {NAME: False}
        printer.begin("benchy.gcode")
        await asyncio.sleep(5 * GAP)
        printer.t0 = None
        await long_after()
    day(printer, tmp_path, cut_off)
    printer.t0 = None
    day(printer, tmp_path, later)
    assert deletes(printer) == [[NAME]] and printer.files == THEIRS


def test_a_restart_during_the_print_still_sees_it_end(printer, tmp_path):  # noqa: F811
    async def first(g):
        await ours_prints(g, tmp_path)

    async def second(g):
        await asyncio.sleep(5 * GAP)
        printer.t0 = None
        await long_after()
    day(printer, tmp_path, first)
    day(printer, tmp_path, second)
    assert printer.files == THEIRS


def test_a_reprint_at_the_screen_keeps_it(printer, tmp_path):  # noqa: F811
    printer.files[NAME] = b"x"
    p.print_spool.save_on_printer(tmp_path, {NAME: True})
    printer.begin(NAME)

    async def then(g):
        await long_after()
        assert listed(tmp_path) == {NAME: False}
    day(printer, tmp_path, then)
    assert deletes(printer) == [] and NAME in printer.files


def test_someone_pressing_print_as_it_looks_stops_the_delete(printer, tmp_path):  # noqa: F811
    printer.files[NAME] = b"x"
    p.print_spool.save_on_printer(tmp_path, {NAME: True})

    async def then(g):
        g._used = float("-inf")
        printer.begin("benchy.gcode")       # after our last reading of it, before the delete's own look
        await p.cc2_delete(g)
    run(printer, tmp_path, then, delete=True)
    assert deletes(printer) == [] and NAME in printer.files


def test_a_fault_stops_the_delete(printer, tmp_path):  # noqa: F811
    p.print_spool.save_on_printer(tmp_path, {NAME: True})

    async def then(g):
        g._used = float("-inf")
        assert g.deletable() == [NAME]
        g.alm._data["value"] = 1
        assert g.deletable() == []
    run(printer, tmp_path, then, delete=True)


def test_its_deleted_when_the_printers_list_says_so(printer, tmp_path):  # noqa: F811
    """Whatever the answer to the delete was: lost here, and an error for a file someone removed by hand."""
    p.print_spool.save_on_printer(tmp_path, {NAME: True, "hestia-gone.gcode": True})
    printer.files[NAME] = b"x"
    printer.on["method 1047"] = lost_answer         # raised before the stand-in deletes anything

    async def then(g):
        g._used = float("-inf")
        with pytest.raises(RuntimeError, match=f"still on the printer: {NAME}"):
            await p.cc2_delete(g)
    run(printer, tmp_path, then, delete=True)
    assert listed(tmp_path) == {NAME: True}


def test_a_long_list_is_read_to_its_end(printer, tmp_path):  # noqa: F811
    printer.files.update({f"a{i:03}.gcode": b"" for i in range(250)})
    got = []

    async def then(g):
        got.append(await p._files(g))
    run(printer, tmp_path, then)
    assert got == [set(printer.files)]


def test_half_a_list_doesnt_make_a_file_look_gone(printer, tmp_path, monkeypatch):  # noqa: F811
    printer.files[NAME] = b"x"
    p.print_spool.save_on_printer(tmp_path, {NAME: True})

    async def empty(**_k):
        return {"file_list": [], "total": 3}
    monkeypatch.setattr(printer, "list_files", empty)

    async def then(g):
        g._used = float("-inf")
        with pytest.raises(RuntimeError, match="whole list"):
            await p.cc2_delete(g)
    run(printer, tmp_path, then, delete=True)
    assert listed(tmp_path) == {NAME: True}


def test_the_delete_waits_its_turn(printer, tmp_path):  # noqa: F811
    """P13: three quick requests and the printer stops listening to anyone."""
    printer.files[NAME] = b"x"
    p.print_spool.save_on_printer(tmp_path, {NAME: True})

    async def then(g):
        await long_after()
    day(printer, tmp_path, then)
    times = [t for t, _w, _d in printer.asked]
    assert deletes(printer) == [[NAME]] and min(b - a for a, b in zip(times, times[1:])) > GAP * 0.6


@pytest.mark.parametrize("damage", ["not json", "[]", "disk full"])
def test_a_list_we_cant_read_or_save_costs_no_readings(printer, tmp_path, monkeypatch, capsys, damage):  # noqa: F811
    if damage == "disk full":
        p.print_spool.save_on_printer(tmp_path, {NAME: False})

        def full(*_a):
            raise OSError("no space left on device")
        monkeypatch.setattr(p.print_spool, "save_on_printer", full)
    else:
        (tmp_path / p.print_spool.ON_PRINTER).write_text(damage)
    printer.begin("benchy.gcode")

    async def then(g):
        printer.t0 = None
        await long_after()
        assert g.stat.value == "idle" and not g._silent
    day(printer, tmp_path, then)
    out = capsys.readouterr().out
    assert printer.files == THEIRS and "list of our files" in out and "retry in 5s" not in out
