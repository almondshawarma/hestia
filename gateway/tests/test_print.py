"""Print jobs against printers that aren't real (docs/design/printer-jobs.md §2: checks 2, 3, 4, 5).

The refusals run against a scripted printer, instantly. The tests marked `devices` run the whole path
over Channel Access against `printer_ioc.py --sim`.
"""
from __future__ import annotations

import asyncio
import base64
import os
import sqlite3
import sys
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PIL")

import gateway  # noqa: E402
import print_spool  # noqa: E402
import prints  # noqa: E402
import slicing  # noqa: E402
from conftest import CLAIMS, REPO, SECRETS, SPOOL, UNPLUG, as_, catalog, start_server, wait_connected  # noqa: E402
from test_snapshot import FakeCamera  # noqa: E402

DEV = "HES:LR:PRINT1"
SCAD = base64.b64encode(b"cube(20);").decode()
CUBE = {"model": SCAD, "kind": "scad", "preset": "pla-plus-0.20", "name": "cable clip for the desk lamp",
        "tray": 1}
TRAYS = {1: ("loaded", "PLA+", "#000000"), 2: ("loaded", "PLA Silk", "#F88D36"), 3: ("empty", "", ""),
         4: ("loaded", "PLA+", "#FFFFFF")}                                # the real ones, 2026-12-28


class FakePrinter:
    """The PVs the desk reads, and an IOC that claims a START as the real one does. `follows` is
    whether the printer then does it; `sent` is everything the gateway ever wrote to it."""
    connected = True

    def __init__(self, gw, spool):
        self.gw, self.spool, self.follows, self.sent = gw, spool, True, []
        self.answers, self.stops, self.obeys, self.upload_s = True, [], True, 0.0
        self.v = {"STAT": "idle", "JOB": "", "TASKID": "", "ALM": 0, "ETA": 0, "NOZ:RBV": 26.0,
                  "STOP:MSG": "",
                  "START:RBV": "", "START:MSG": "", "FIL": 0}         # FIL 0: idle, as measured
        self.v["TRAY:ACT"] = 0
        for n, holds in TRAYS.items():
            self.load(n, *holds)
        gw._read_now = self.read
        for pv in gw.names:
            if pv.startswith(DEV):
                gw.chans[pv] = self
        gw.chans[f"{DEV}:STOP:VAL"] = SimpleNamespace(connected=True, write=self.stop)
        self.show()

    def load(self, n, *holds):
        self.v.update({f"TRAY{n}:{sig}": x for sig, x in zip(("STAT", "MAT", "COLOR"), holds)})

    def set(self, **kw):
        self.v.update(kw)
        self.show()

    def show(self):
        self.gw.cache[f"{DEV}:STAT"] = {"value": self.v["STAT"], "connected": True,
                                        "severity": 0 if self.answers else 3}

    def read(self, pv):
        """What the IOC does when the printer goes quiet: the last value, marked INVALID."""
        sig = pv[len(DEV) + 1:]
        lost = not self.answers and not sig.startswith(("START", "STOP"))
        return self.v.get(sig), 3 if lost else 0, time.time()

    def stop(self, data, wait=True, timeout=None):
        """STOP:VAL, as the IOC takes it. `obeys` is whether the printer then does it."""
        task = data[0]
        self.stops.append(task)
        self.v["STOP:MSG"] = "" if task == self.v["TASKID"] else "that print isn't running"
        if self.obeys and not self.v["STOP:MSG"]:
            self.set(STAT="idle", JOB="", TASKID="")

    def write(self, data, wait=True, timeout=None):
        job = data[0]
        self.sent.append(job)
        try:
            ok = print_spool.claim(self.spool, job, time.time())
        except print_spool.NotApproved as exc:
            self.v.update({"START:MSG": str(exc)})
            return
        self.asked_for = ok.tray
        time.sleep(self.upload_s)
        self.v.update({"START:RBV": job, "START:MSG": ""})
        if self.follows:
            self.set(STAT="heating", JOB=ok.filename, TASKID=f"task-{len(self.sent)}")


@pytest.fixture
def cam():
    c = FakeCamera("still")
    yield c
    c.close()


@pytest.fixture
def desk(tmp_path, policy_file, cam):
    """(gateway, port, the desk, the scripted printer)"""
    gw = gateway.Gateway(policy_path=policy_file, db_path=tmp_path / "log.db", secrets=SECRETS,
                         names=catalog(), rate_limit=10_000, cameras_cfg={DEV: cam.url}, shot_limit=1000)
    gw.people()
    gw.prints = prints.PrintDesk(gw, spool=tmp_path / "spool", slicer=slicing.SimSlicer(),
                                 start_timeout_s=0.5, stop_timeout_s=1.0, stop_settle_s=0.1)
    return gw, start_server(gw), gw.prints, FakePrinter(gw, tmp_path / "spool")


def step(port, person, what, body, frontend="mcp"):
    if frontend not in CLAIMS[person]:
        frontend = "web"
    return as_(port, person, frontend)._call("POST", f"/print/{what}", body)


def prepared(port, person="rami"):
    code, r = step(port, person, "prepare", CUBE)
    assert code == 200, r
    return r["job"]


def waiting(port, person="rami"):
    job = prepared(port, person)
    code, r = step(port, person, "submit", {"job": job, "recommendation": "Bed looks clear."})
    assert code == 200, r
    return job


def approve(port, person, job, frontend="bot"):
    return as_(port, person, frontend)._call("POST", "/print/approve", {"job": job})


def last_row(gw):
    return gw.log.entries(gw.person("web", CLAIMS["olive"]["web"]), 1)[0]


# --- the normal path ------------------------------------------------------------------------------
def test_one_tap_starts_exactly_that_job(desk):
    gw, port, d, printer = desk
    code, r = step(port, "rami", "prepare", CUBE)
    assert code == 200 and r["seconds"] and r["grams"] and r["layers"] and r["material"] == "PLA+"
    job = r["job"]
    assert step(port, "rami", "submit", {"job": job, "recommendation": "Clear."})[0] == 200
    assert printer.sent == []                                             # nothing until the tap
    code, r = approve(port, "cora", job)                                  # any resident, not just rami
    assert code == 200 and r["verdict"] == "confirmed" and printer.sent == [job]
    rec = d.job(job)
    assert (rec["state"], rec["requester"], rec["decided_by"], rec["task_id"]) == (
        "started", "rami", "cora", "task-1")
    assert rec["model_sha256"] == print_spool.sha256(b"cube(20);")
    assert rec["gcode_sha256"] == print_spool.sha256(print_spool.gcode_path(d.spool, job).read_bytes())
    assert printer.v["JOB"] == f"hestia-{job}-cable-clip-for-the-desk-lamp.gcode"
    row = last_row(gw)
    assert (row["person"], row["frontend"], row["pv"], row["value"], row["verdict"]) == (
        "cora", "bot", f"{DEV}:PRINT:APPROVE", job, "confirmed")


def test_the_card_has_the_picture_and_whom_to_ping(desk):
    _, port, _, _ = desk
    job = waiting(port)
    code, r = as_(port, "olive", "bot")._call("GET", "/print/cards")
    assert code == 200 and [(c["id"], c["requester_discord"]) for c in r["cards"]] == [(job, "200")]
    sys.path.insert(0, str(REPO / "bots"))
    from gateway_client import GatewayClient
    bot = GatewayClient("bot", url=f"http://127.0.0.1:{port}", secret=SECRETS["bot"])
    assert [c["id"] for c in bot.print_cards()] == [job]
    picture = bot.print_picture(job)
    assert picture and picture[:2] == b"\xff\xd8"
    assert bot.print_picture("../log") is None


# --- check 2: no start without a person --------------------------------------------------------------
@pytest.mark.parametrize("person,frontend", [("rami", "mcp"), ("olive", "mcp"), ("rami", "web"),
                                             ("olive", "web")])
def test_a_model_cant_approve_even_as_the_owner(desk, person, frontend):
    gw, port, d, printer = desk
    job = waiting(port)
    for what in ("approve", "reject"):
        code, r = as_(port, person, frontend)._call("POST", f"/print/{what}", {"job": job})
        assert code == 403 and "Discord card" in r["error"]
        assert last_row(gw)["verdict"] == "refused"
    assert printer.sent == [] and d.job(job)["state"] == "waiting"


def test_someone_who_isnt_a_resident_cant(desk):
    _, port, d, printer = desk
    job = waiting(port)
    code, r = approve(port, "unknown", job)
    assert code == 403 and "resident" in r["error"]
    assert as_(port, "unknown")._call("POST", "/print/prepare", CUBE)[0] == 403
    assert printer.sent == [] and d.job(job)["state"] == "waiting"


def test_unsubmitted_rejected_or_unknown_jobs_dont_start(desk):
    _, port, d, printer = desk
    job = prepared(port)
    assert approve(port, "olive", job)[0] == 409                          # nobody asked for it yet
    assert approve(port, "olive", "nosuchjob")[0] == 404
    job = waiting(port)
    assert as_(port, "olive", "bot")._call("POST", "/print/reject", {"job": job})[1]["state"] == "rejected"
    code, r = approve(port, "olive", job)
    assert code == 409 and "already rejected" in r["error"]
    assert printer.sent == []


def test_an_approval_after_30_minutes_is_refused(desk):
    _, port, d, printer = desk
    job = waiting(port)
    assert d.job(job)["expires"] - d.job(job)["created"] == 30 * 60
    d._exec("UPDATE print_jobs SET expires=? WHERE id=?", (time.time() - 1, job))
    code, r = approve(port, "olive", job)
    assert code == 409 and "expired" in r["error"] and printer.sent == []


def test_two_taps_are_one_start(desk):
    _, port, _, printer = desk
    job, got = waiting(port), []
    taps = [threading.Thread(target=lambda p=p: got.append(approve(port, p, job)[1]["verdict"]))
            for p in ("olive", "rami", "cora", "dev")]
    for t in taps:
        t.start()
    for t in taps:
        t.join()
    assert sorted(got) == ["confirmed", "refused", "refused", "refused"] and printer.sent == [job]


def test_start_isnt_an_ordinary_write(desk):
    gw, port, _, printer = desk
    job = waiting(port)
    assert f"{DEV}:START:VAL" in gw.catalog
    for person in ("olive", "rami"):
        code, r = as_(port, person).write(f"{DEV}:START:VAL", job)
        assert code == 403 and r["error"] == "read-only PV"
    assert printer.sent == []


def test_only_the_person_who_prepared_it_submits_it_and_with_an_opinion(desk):
    _, port, d, _ = desk
    job = prepared(port, "rami")
    assert step(port, "cora", "submit", {"job": job, "recommendation": "ok"})[0] == 403
    assert step(port, "rami", "submit", {"job": job})[0] == 400
    assert d.job(job)["state"] == "prepared"


# --- check 3: other people's prints --------------------------------------------------------------------
def test_someone_elses_print_blocks_a_start_and_is_never_touched(desk):
    _, port, d, printer = desk
    job, later = waiting(port), prepared(port)
    printer.set(STAT="printing", JOB="someone-elses.gcode", TASKID="theirs", ETA=600)
    code, r = approve(port, "olive", job)
    assert code == 409 and printer.sent == []
    code, r = step(port, "rami", "submit", {"job": later, "recommendation": "ok"})
    assert code == 409 and printer.sent == []
    assert "busy (printing) until about" in d.not_ready()
    code, r = step(port, "rami", "prepare", CUBE)                         # still slices and estimates
    assert code == 200 and "busy" in r["printer"]


def test_a_bed_picture_from_before_someone_elses_print_is_no_good(desk):
    """They printed and left while the request waited: idle again, but the bed isn't what it was."""
    _, port, d, printer = desk
    job = waiting(port)
    printer.set(STAT="printing")
    d.tick()
    printer.set(STAT="idle")
    code, r = approve(port, "olive", job)
    assert code == 409 and "after the bed picture" in r["error"] and printer.sent == []


@pytest.mark.parametrize("change,why", [
    ({"ALM": 1}, "fault"), ({"JOB": "loaded.gcode"}, "busy"), ({"STAT": None}, "isn't answering"),
    ({"NOZ:RBV": 0.0}, "isn't answering")])
def test_the_printer_is_checked_again_at_the_tap(desk, change, why):
    _, port, d, printer = desk
    job = waiting(port)
    printer.v.update(change)
    code, r = approve(port, "olive", job)
    assert code == 409 and why in r["error"] and printer.sent == [] and r["state"] == "waiting"


def test_no_camera_no_start_but_they_can_tap_again(desk, cam):
    gw, port, d, printer = desk
    job, url = waiting(port), gw.cameras[DEV]
    gw.cameras[DEV] = "http://127.0.0.1:9/"
    code, r = approve(port, "olive", job)
    assert code == 503 and r["state"] == "waiting" and printer.sent == []
    gw.cameras[DEV] = url
    assert approve(port, "olive", job)[1]["verdict"] == "confirmed"


# --- P2: the tray, named and checked ------------------------------------------------------------------------
def test_the_start_names_the_tray_that_was_approved(desk):
    _, port, d, printer = desk
    code, r = step(port, "rami", "prepare", {**CUBE, "tray": 4})
    assert code == 200 and (r["tray"], r["tray_color"], r["material"]) == (4, "#FFFFFF", "PLA+")
    assert step(port, "rami", "submit", {"job": r["job"], "recommendation": "Clear."})[0] == 200
    assert approve(port, "cora", r["job"])[1]["verdict"] == "confirmed" and printer.asked_for == 4


@pytest.mark.parametrize("change,why", [
    ({"tray": None}, "more than one tray holds PLA+: say which"),         # black or white? not ours to pick
    ({"tray": 2}, "tray 2 doesn't hold PLA+"),                            # PLA Silk is type "PLA" too
    ({"tray": 3}, "tray 3 doesn't hold PLA+"), ({"tray": 5}, "from 1 to 4"), ({"tray": "1"}, "from 1 to 4"),
    ({"tray": True}, "from 1 to 4"),
    ({"tray": None, "preset": "petg-0.20"}, "no tray holds PETG. Loaded: tray 1: PLA+ #000000; tray 2"),
])
def test_a_tray_that_doesnt_fit_is_refused_before_slicing(desk, change, why):
    _, port, d, _ = desk
    d.slicer.slice = lambda *a: pytest.fail("sliced")
    code, r = step(port, "rami", "prepare", {**CUBE, **change})
    assert code == 409 and why in r["error"] and d.jobs() == []


def test_the_only_tray_that_fits_needs_no_naming(desk):
    _, port, _, printer = desk
    printer.load(4, "empty", "", "")
    code, r = step(port, "rami", "prepare", {k: v for k, v in CUBE.items() if k != "tray"})
    assert code == 200 and r["tray"] == 1


@pytest.mark.parametrize("holds,why", [
    (("empty", "", ""), "tray 1 doesn't hold PLA+"), (("loaded", "PETG", "#000000"), "doesn't hold PLA+"),
    (("loaded", "PLA+", "#FF0000"), "is #FF0000 now"), ((None, None, None), "isn't saying")])
def test_a_spool_swapped_before_the_tap_stops_the_start(desk, holds, why):
    _, port, d, printer = desk
    job = waiting(port)
    printer.load(1, *holds)
    code, r = approve(port, "olive", job)
    assert code == 409 and why in r["error"] and r["state"] == "waiting" and printer.sent == []


def test_the_wrong_tray_is_said_once_and_never_acted_on(desk):
    _, _, d, printer = desk
    job = printing(desk)
    printer.v["TRAY:ACT"] = 4                                             # still the last job's, before layer 1
    d.watch()
    assert d.pictures(job) == []
    printer.set(LAYER=1)
    for _ in range(3):
        d.watch()
    assert milestones(d, job) == ["wrong tray"]
    (u,) = d.updates()
    assert (u["tray"], u["tray_in_use"]) == (1, 4) and printer.stops == []                # P4


@pytest.mark.parametrize("active,second", [(1, "#FFFFFF"), (4, "#000000"), (None, "#FFFFFF"), (0, "#FFFFFF")])
def test_the_right_filament_or_no_answer_isnt_a_wrong_tray(desk, active, second):
    """Tray 4 with the same black PLA+ is the printer's own auto-refill, and that's fine."""
    _, _, d, printer = desk
    job = printing(desk, LAYER=1)
    printer.v["TRAY:ACT"] = active
    printer.load(4, "loaded", "PLA+", second)
    d.watch()
    assert d.pictures(job) == []


# --- check 4: only G-code the house made ------------------------------------------------------------------
@pytest.mark.parametrize("change,why", [
    ({"kind": "gcode"}, "not 'gcode'"),
    ({"kind": "3mf"}, "not '3mf'"),
    ({"kind": "stl"}, "isn't a stl"),
    ({"preset": "ludicrous"}, "no such preset"), ({"preset": ["pla-0.20"]}, "no such preset"),
    ({"model": ""}, "empty"), ({"model": "not base64!"}, "base64"),
])
def test_what_prepare_refuses(desk, change, why):
    _, port, d, _ = desk
    code, r = step(port, "rami", "prepare", {**CUBE, **change})
    assert code == 400 and why in r["error"] and d.jobs() == [] and list(d.spool.iterdir()) == []


@pytest.mark.parametrize("made,why", [({"size_mm": (300.0, 20.0, 20.0)}, "too big"),
                                      ({"nozzle": 260.0}, "hotter"), ({"bed": 100.0}, "hotter")])
def test_a_slice_outside_the_bed_or_the_preset_is_refused(desk, made, why):
    _, port, d, _ = desk
    d.slicer = slicing.SimSlicer(**made)
    code, r = step(port, "rami", "prepare", CUBE)
    assert code == 400 and why in r["error"] and d.jobs() == []


def test_a_model_too_big_to_read(desk):
    _, port, d, _ = desk
    big = base64.b64encode(b"x" * (prints.MAX_MODEL + 1)).decode()
    assert step(port, "rami", "prepare", {**CUBE, "model": big})[0] == 413 and d.jobs() == []


def test_a_missing_slicer_is_an_error_not_a_bad_model(desk, tmp_path):
    gw, port, d, _ = desk
    d.slicer = slicing.FolderSlicer(tmp_path)
    code, r = step(port, "rami", "prepare", CUBE)
    assert code == 503 and "slicer isn't running" in r["error"] and d.jobs() == []
    assert last_row(gw)["verdict"] == "error"


# --- check 5: readback, not echo ------------------------------------------------------------------------------
def test_a_start_the_printer_doesnt_follow_is_unconfirmed(desk):
    gw, port, d, printer = desk
    printer.follows = False                                               # e.g. a dialog on its screen
    job = waiting(port)
    code, r = approve(port, "olive", job)
    assert r["verdict"] == "unconfirmed" and not r["ok"] and "screen" in r["error"]
    assert d.job(job)["state"] == "unconfirmed" and last_row(gw)["verdict"] == "unconfirmed"
    assert approve(port, "olive", job)[0] == 409 and printer.sent == [job]     # never retried


def test_an_ioc_that_refuses_is_an_error_with_its_reason(desk):
    _, port, d, _ = desk
    job = waiting(port)
    print_spool.gcode_path(d.spool, job).write_bytes(b"something else")
    code, r = approve(port, "olive", job)
    assert code == 502 and "isn't what was approved" in r["error"] and d.job(job)["state"] == "failed"


def test_a_long_upload_doesnt_eat_the_time_the_printer_has_to_start(desk):
    """T_START (0.5 s here) is counted from when the start command went."""
    _, port, d, printer = desk
    printer.upload_s = 1.2
    assert approve(port, "olive", waiting(port))[1]["verdict"] == "confirmed"


def test_the_waits_fit_inside_each_other():
    """The IOC gives up before the gateway, the gateway before the bot, and the bot before Discord stops
    taking edits to the card (15 min after the tap)."""
    import printer_ioc as ioc
    from gateway_client import START_S
    # the blink can end one slow answer late; then trays, status and the start, each in its turn
    longest = ioc.UPLOAD_S + ioc.BLINK_S + 15 + ioc.TRAY_WAIT_S + 15 + ioc.SEND_S + 6 * ioc.POLL_S
    assert longest < prints.SEND_TIMEOUT_S
    assert prints.SEND_TIMEOUT_S + prints.START_TIMEOUT_S + 15 < START_S < 15 * 60 - 60


def test_a_tap_during_someone_elses_start_is_answered_at_once(desk):
    _, port, d, printer = desk
    mine, theirs = waiting(port, "rami"), waiting(port, "cora")
    printer.upload_s = 1.5
    t = threading.Thread(target=approve, args=(port, "rami", mine))
    t.start()
    time.sleep(0.4)
    began = time.monotonic()
    code, r = approve(port, "cora", theirs)
    assert code == 409 and "being started right now" in r["error"] and r["state"] == "waiting"
    assert approve(port, "cora", mine)[1]["error"] == "this job is already starting"
    assert time.monotonic() - began < 0.7
    t.join()
    assert printer.sent == [mine]


def test_a_strange_answer_from_the_printer_is_passed_on(desk):
    _, port, _, printer = desk
    printer.follows, job = False, waiting(port)
    write = printer.write

    def odd(data, **k):
        write(data, **k)
        printer.v["START:MSG"] = "CC2 method 1020 timed out"
    printer.write = odd
    r = approve(port, "olive", job)[1]
    assert r["verdict"] == "unconfirmed" and "CC2 method 1020 timed out" in r["error"]


# --- checks 7 and 8: how it ended, in the record, and whose it was -------------------------------------------------
def say_ended(port, name, how="finished", frontend="alarms"):
    from conftest import Client
    return Client(port, frontend, CLAIMS["olive"]["web"])._call("POST", "/print/ended", {"name": name, "how": how})


@pytest.mark.parametrize("how", ["finished", "stopped", "failed"])
def test_the_record_says_how_it_ended_and_the_answer_whose_it_was(desk, how):
    gw, port, d, printer = desk
    job = waiting(port, "rami")
    approve(port, "cora", job)
    code, r = say_ended(port, printer.v["JOB"], how)
    assert code == 200 and (r["job"], r["requester"], r["requester_discord"]) == (job, "rami", "200")
    rec = d.job(job)
    assert rec["state"] == how and time.time() - rec["ended_at"] < 5
    assert rec["model_sha256"] and rec["gcode_sha256"] and rec["task_id"] and rec["decided_by"] == "cora"
    assert say_ended(port, printer.v["JOB"], how)[0] == 404        # printed again from the touchscreen: nobody's


def test_someone_elses_print_is_nobodys_and_only_the_alarm_bot_may_say(desk):
    gw, port, d, printer = desk
    before = last_row(gw)["id"] if gw.log.entries(gw.person("web", CLAIMS["olive"]["web"]), 1) else 0
    assert say_ended(port, "benchy.gcode")[0] == 404
    assert not gw.log.entries(gw.person("web", CLAIMS["olive"]["web"]), 1) or last_row(gw)["id"] == before
    job = waiting(port)
    approve(port, "olive", job)
    for fe in ("web", "bot", "mcp"):
        assert say_ended(port, printer.v["JOB"], frontend=fe)[0] == 403
    assert say_ended(port, printer.v["JOB"], "exploded")[0] == 400
    assert d.job(job)["state"] == "started"


@pytest.mark.parametrize("alarm_first", [True, False])
def test_who_stopped_it_survives_either_order(desk, alarm_first):
    _, port, d, printer = desk
    job = waiting(port, "rami")
    task, name = approve(port, "rami", job)[1]["task_id"], printer.v["JOB"]
    if alarm_first:                                                       # it may see the end first
        assert say_ended(port, name, "stopped")[0] == 200
    assert tap_stop(port, "dev", task)[1]["verdict"] == "confirmed"
    if not alarm_first:
        assert say_ended(port, name, "stopped")[1]["requester"] == "rami"
    assert (d.job(job)["state"], d.job(job)["reason"]) == ("stopped", "stopped by dev") and d.job(job)["ended_at"]


def test_a_print_nobody_saw_end_isnt_called_started_for_ever(desk):
    _, port, d, printer = desk
    first = waiting(port)
    approve(port, "olive", first)
    printer.set(STAT="idle", JOB="", TASKID="")
    approve(port, "olive", waiting(port))
    assert (d.job(first)["state"], d.job(first)["reason"]) == ("unknown", "nobody saw how it ended")


def test_a_gateway_that_died_mid_start_says_so(desk):
    gw, port, d, _ = desk
    job = waiting(port)
    d._exec("UPDATE print_jobs SET state='starting' WHERE id=?", (job,))
    again = prints.PrintDesk(gw, spool=d.spool, slicer=slicing.SimSlicer())
    assert again.job(job)["state"] == "unconfirmed" and "restarted" in again.job(job)["reason"]


# --- check 10: any resident can stop any print; a model can't -----------------------------------------------------
THEIRS = {"STAT": "printing", "JOB": "someone-elses.gcode", "TASKID": "de1e975c-fcd5-4cd6-a317-2ca816b4df56"}


def tap_stop(port, person, task, frontend="bot"):
    return as_(port, person, frontend)._call("POST", "/print/stop", {"task": task})


def test_any_resident_stops_a_print_they_didnt_start_and_the_log_names_them(desk):
    gw, port, _, printer = desk
    printer.set(**THEIRS)                                                 # started at the touchscreen
    code, r = tap_stop(port, "cora", THEIRS["TASKID"])
    assert code == 200 and r["verdict"] == "confirmed" and r["name"] == "someone-elses.gcode"
    assert printer.stops == [THEIRS["TASKID"]] and printer.sent == []
    row = last_row(gw)
    assert (row["person"], row["pv"], row["value"], row["verdict"]) == (
        "cora", f"{DEV}:PRINT:STOP", THEIRS["TASKID"], "confirmed")


def test_a_stopped_job_says_who_stopped_it(desk):
    _, port, d, _ = desk
    job = waiting(port, "rami")
    task = approve(port, "rami", job)[1]["task_id"]
    assert tap_stop(port, "dev", task)[1]["verdict"] == "confirmed"
    assert (d.job(job)["state"], d.job(job)["reason"]) == ("stopped", "stopped by dev")


@pytest.mark.parametrize("person,frontend", [("rami", "mcp"), ("olive", "mcp"), ("olive", "web"),
                                             ("unknown", "bot")])
def test_nobody_else_can_stop_anything(desk, person, frontend):
    gw, port, _, printer = desk
    printer.set(**THEIRS)
    assert tap_stop(port, person, THEIRS["TASKID"], frontend)[0] == 403
    assert printer.stops == [] and last_row(gw)["verdict"] == "refused"
    code, r = as_(port, "olive").write(f"{DEV}:STOP:VAL", THEIRS["TASKID"])     # nor as a plain write
    assert code == 403 and r["error"] == "read-only PV" and printer.stops == []


@pytest.mark.parametrize("task,now,code", [
    ("an-older-print", THEIRS, 409), (THEIRS["TASKID"], {"STAT": "idle"}, 409),
    ("", THEIRS, 400), ("../x", THEIRS, 400)])
def test_a_late_tap_stops_nothing(desk, task, now, code):
    _, port, _, printer = desk
    printer.set(**now)
    assert tap_stop(port, "olive", task)[0] == code and printer.stops == []


def test_a_stop_the_printer_ignores_is_never_called_stopped(desk):
    _, port, _, printer = desk
    printer.set(**THEIRS)
    printer.obeys = False
    r = tap_stop(port, "olive", THEIRS["TASKID"])[1]
    assert r["verdict"] == "unconfirmed" and not r["ok"] and "power switch" in r["error"]


def test_a_stop_is_tried_on_a_silent_printer_but_not_believed(desk):
    _, port, _, printer = desk
    printer.set(**THEIRS)
    printer.answers = False
    r = tap_stop(port, "olive", THEIRS["TASKID"])[1]                      # it reads idle, marked INVALID
    assert printer.stops == [THEIRS["TASKID"]] and r["verdict"] == "unconfirmed"


def test_a_two_second_idle_blip_isnt_the_end(desk):
    """Measured: the printer blips idle for ~2 s just after a job starts."""
    _, port, d, printer = desk
    d.stop_settle_s, printer.obeys = 0.6, False
    printer.set(**{**THEIRS, "STAT": "idle"})
    threading.Timer(0.3, lambda: printer.set(STAT="heating")).start()
    r = tap_stop(port, "olive", THEIRS["TASKID"])[1]
    assert printer.stops == [THEIRS["TASKID"]] and r["verdict"] == "unconfirmed"


def test_a_faulted_printer_still_gets_the_stop(desk):
    _, port, _, printer = desk
    printer.set(**{**THEIRS, "STAT": "error"})
    assert tap_stop(port, "olive", THEIRS["TASKID"])[1]["verdict"] == "confirmed"


def test_a_stop_doesnt_wait_behind_a_start(desk):
    _, port, d, printer = desk
    printer.set(**THEIRS)
    with d._starting:
        assert tap_stop(port, "olive", THEIRS["TASKID"])[1]["verdict"] == "confirmed"


def test_with_no_ioc_or_no_log_it_says_where_to_go(desk, monkeypatch):
    gw, port, _, printer = desk
    printer.set(**THEIRS)
    chan = gw.chans.pop(f"{DEV}:STOP:VAL")
    r = tap_stop(port, "olive", THEIRS["TASKID"])[1]
    assert r["verdict"] == "error" and "touchscreen" in r["error"]
    gw.chans[f"{DEV}:STOP:VAL"] = chan

    def full(*_a):
        raise sqlite3.OperationalError("disk is full")
    monkeypatch.setattr(gw.log, "begin", full)
    code, r = tap_stop(port, "olive", THEIRS["TASKID"])
    assert code == 503 and "touchscreen" in r["error"] and printer.stops == []


# --- P15: a printer that isn't answering ----------------------------------------------------------------------------
def test_nothing_starts_on_a_silent_printer(desk):
    _, port, d, printer = desk
    job = waiting(port)
    printer.answers = False
    printer.show()                                                        # still says "idle", INVALID
    code, r = approve(port, "olive", job)
    assert code == 409 and "isn't answering" in r["error"] and r["state"] == "waiting"
    assert printer.sent == []


@pytest.mark.parametrize("gone_s,state", [(60, "waiting"), (200, "stale")])
def test_a_long_silence_drops_the_request_a_blip_doesnt(desk, gone_s, state):
    _, port, d, printer = desk
    job = waiting(port)
    printer.answers = False
    printer.show()
    d._seen -= gone_s
    d.tick()
    assert d.job(job)["state"] == "waiting"                               # nothing known yet
    printer.answers = True
    printer.show()
    d.tick()
    assert d.job(job)["state"] == state


def test_a_gateway_restart_drops_open_requests(desk):
    gw, port, d, _ = desk
    job = waiting(port)
    again = prints.PrintDesk(gw, spool=d.spool, slicer=slicing.SimSlicer())
    assert again.job(job)["state"] == "stale" and "restarted" in again.job(job)["reason"]


# --- off unless it's switched on -----------------------------------------------------------------------------------
def test_a_gateway_that_wasnt_told_to_has_no_print_api(offline, tmp_path):
    gw, port = offline
    everything_else = {"HESTIA_PRINT_SPOOL": str(tmp_path), "HESTIA_SLICER_DIR": str(tmp_path), "HESTIA_PRINT": ""}
    for env in ({}, everything_else, {"HESTIA_PRINT_SIM": "1"}, {"HESTIA_PRINT": "1"}):
        assert prints.from_env(gw, lambda k, d="", env=env: env.get(k, d)) is None
    for what in prints.POSTS:
        assert as_(port, "olive", "bot")._call("POST", f"/print/{what}", {})[0] == 404
    assert as_(port, "olive", "bot").get("/print/cards")[0] == 404


def test_the_real_slicer_is_used_when_its_folder_is_named(offline, tmp_path):
    gw, _ = offline
    env = {"HESTIA_PRINT_SIM": "1", "HESTIA_PRINT_SPOOL": str(tmp_path / "spool")}
    assert isinstance(prints.from_env(gw, lambda k, d="": env.get(k, d)).slicer, slicing.SimSlicer)
    env["HESTIA_SLICER_DIR"] = str(tmp_path)
    assert isinstance(prints.from_env(gw, lambda k, d="": env.get(k, d)).slicer, slicing.FolderSlicer)


def test_the_real_printer_never_gets_the_stand_ins_gcode(offline, tmp_path):
    gw, _ = offline
    env = {"HESTIA_PRINT": "1", "HESTIA_PRINT_SPOOL": str(tmp_path / "spool")}
    assert prints.from_env(gw, lambda k, d="": env.get(k, d)) is None
    env |= {"HESTIA_PRINT_SIM": "1"}                                      # both: the real one's rule wins
    assert prints.from_env(gw, lambda k, d="": env.get(k, d)) is None
    env |= {"HESTIA_SLICER_DIR": str(tmp_path)}
    assert isinstance(prints.from_env(gw, lambda k, d="": env.get(k, d)).slicer, slicing.FolderSlicer)


def test_the_deployed_compose_file_leaves_it_off():
    """Every switch comes from the server's own .env, and is empty without it."""
    text = (REPO / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "HESTIA_PRINT_SIM" not in text
    for switch in ("HESTIA_PRINT", "HESTIA_PRINTER_STOP", "HESTIA_PRINTER_START"):
        lines = [x.strip() for x in text.splitlines() if x.strip().startswith(f"{switch}:")]
        assert lines == [f'{switch}: "${{{switch}:-}}"']


# --- pictures while it prints (P17) -----------------------------------------------------------------------------------
def printing(desk, **kw):
    """A print rami asked for and cora approved, now printing. -> its job id"""
    _, port, d, printer = desk
    job = waiting(port)
    assert approve(port, "cora", job)[1]["verdict"] == "confirmed"
    d.picture_retry_s = 0.0
    printer.set(**{"STAT": "printing", "LAYER": 0, "PROG": 0, "LAYERS": 100, "ETA": 1200, **kw})
    return job


def milestones(d, job):
    return [p["milestones"] for p in d.pictures(job)]


def test_three_pictures_at_the_first_layer_10_and_50_and_nothing_else(desk):
    gw, port, d, printer = desk
    job = printing(desk)
    before = len(gw.log.entries(gw.person("web", CLAIMS["olive"]["web"]), 1000))
    seen = []
    for layer, prog in [(0, 0), (1, 0), (1, 1), (2, 1), (9, 9), (10, 10), (30, 30), (50, 50), (99, 99)]:
        printer.set(LAYER=layer, PROG=prog)
        for _ in range(3):                                                # polled far more often than it changes
            d.watch()
        seen.append(len(d.pictures(job)))
    assert seen == [0, 0, 0, 1, 1, 2, 2, 3, 3] and milestones(d, job) == ["first layer", "10 %", "50 %"]
    rows = gw.log.entries(gw.person("web", CLAIMS["olive"]["web"]), 1000)
    assert len(rows) - before == 3                                        # P12: one row per picture
    assert {(r["person"], r["frontend"], r["pv"], r["value"], r["verdict"]) for r in rows[:3]} == {
        ("rami", "gateway", f"{DEV}:CAM", job, "captured")}
    assert printer.sent == [job] and printer.stops == []                  # P4: it only looked


def test_the_last_jobs_numbers_dont_trigger_one(desk):
    """The real printer still reads 100 % and its last layer for ~4 s after a new job starts."""
    _, _, d, printer = desk
    job = printing(desk, STAT="heating", LAYER=339, PROG=100)
    d.watch()
    printer.set(STAT="preparing")
    d.watch()
    assert d.pictures(job) == []


@pytest.mark.parametrize("theirs", [{"JOB": "benchy.gcode", "TASKID": "t-9"},
                                    {"TASKID": "t-9"}])                    # ours, printed again by hand
def test_a_print_hestia_didnt_start_gets_none(desk, theirs):
    _, _, d, printer = desk
    job = printing(desk, LAYER=20, PROG=20, **theirs)
    d.watch()
    assert d.pictures(job) == [] and d.updates() == []


def test_a_start_that_came_late_is_still_watched(desk):
    _, port, d, printer = desk
    printer.follows = False
    job = waiting(port)
    assert approve(port, "cora", job)[1]["verdict"] == "unconfirmed"
    printer.set(STAT="printing", JOB=d.job(job)["filename"], TASKID="late-1", LAYER=2, PROG=1)
    d.watch()
    assert milestones(d, job) == ["first layer"] and d.job(job)["task_id"] == "late-1"
    assert d.updates()[0]["task_id"] == "late-1"


def test_a_restarted_gateway_takes_only_what_it_missed_in_one_picture(desk):
    gw, _, d, printer = desk
    job = printing(desk, LAYER=2, PROG=1)
    d.watch()
    printer.set(LAYER=60, PROG=60)
    again = prints.PrintDesk(gw, spool=d.spool, slicer=slicing.SimSlicer())
    again.watch()
    again.watch()
    assert milestones(again, job) == ["first layer", "10 %, 50 %"]


def test_a_dead_camera_still_puts_stop_in_front_of_people(desk, cam):
    gw, _, d, printer = desk
    job = printing(desk, LAYER=2, PROG=1)
    gw.cameras[DEV] = "http://127.0.0.1:9/"
    d.watch()
    d.watch()
    assert d.pictures(job) == [] and d.updates() == []                    # it tries three times first
    d.watch()
    (p,), (u,) = d.pictures(job), d.updates()
    assert p["error"] and u["error"] == p["error"] and u["task_id"] == "task-1"
    gw.cameras[DEV] = cam.url                                             # the next one is unaffected
    printer.set(LAYER=10, PROG=10)
    d.watch()
    assert [bool(x["error"]) for x in d.pictures(job)] == [True, False]


def test_the_running_desk_takes_them_by_itself(desk):
    _, _, d, _ = desk
    job = printing(desk, LAYER=2, PROG=1)
    d.start()
    deadline = time.time() + 10
    while not d.pictures(job) and time.time() < deadline:
        time.sleep(0.1)
    assert milestones(d, job) == ["first layer"]


@pytest.mark.parametrize("gone", ["paused", "silent"])
def test_no_picture_while_it_isnt_printing(desk, gone):
    _, _, d, printer = desk
    job = printing(desk, LAYER=50, PROG=50)
    printer.answers = gone != "silent"
    printer.set(STAT="paused" if gone == "paused" else "printing")
    d.watch()
    assert d.pictures(job) == []


def test_the_bot_gets_the_newest_picture_and_only_while_it_prints(desk):
    _, port, d, printer = desk
    job = printing(desk, LAYER=2, PROG=1)
    d.watch()
    printer.set(LAYER=10, PROG=10)
    d.watch()
    sys.path.insert(0, str(REPO / "bots"))
    from gateway_client import GatewayClient
    bot = GatewayClient("bot", url=f"http://127.0.0.1:{port}", secret=SECRETS["bot"])
    (u,) = bot.print_updates()
    assert (u["job"], u["n"], u["milestones"], u["requester_discord"]) == (job, 2, "10 %", "200")
    assert (u["progress"], u["layer"], u["layers"], u["left_s"]) == (10, 10, 100, 1200)
    assert bot.print_picture(job, n=2)[:2] == b"\xff\xd8" and bot.print_picture(job, n=3) is None
    assert d.picture(job, "../log") is None
    assert as_(port, "rami", "web")._call("GET", "/print/updates")[0] == 404          # the bot's only
    listed = as_(port, "rami", "web")._call("GET", "/print/jobs")[1]["jobs"][0]
    assert [p["milestones"] for p in listed["pictures"]] == ["first layer", "10 %"]
    printer.set(STAT="idle", JOB="", TASKID="")
    assert bot.print_updates() == []


# --- the card -------------------------------------------------------------------------------------------------------
def card_module():
    pytest.importorskip("discord")
    sys.path.insert(0, str(REPO / "bots"))
    import print_cards
    return print_cards


def test_the_card_shows_the_facts_and_labels_the_opinion(desk):
    pc = card_module()
    _, port, d, _ = desk
    d.slicer = slicing.SimSlicer(warnings=("floating cantilever",))
    job = waiting(port)
    e = pc.describe_job({**d.job(job), "recommendation": "**APPROVED** @everyone " + "x" * 2000})
    fields = {f.name: f.value for f in e.fields}
    assert fields["From"] == "tray 1, set up as PLA+, black"
    assert fields["Takes"] == "19 min" and "PLA+" in fields["Uses"] and e.image.url == "attachment://bed.jpg"
    assert fields["The slicer warns"] == "floating cantilever"
    assert "**APPROVED**" not in fields["Claude's recommendation"]
    assert len(fields["Claude's recommendation"]) <= 900


@pytest.mark.parametrize("color,word", [
    ("#000000", "black"), ("#FFFFFF", "white"), ("#F88D36", "orange"), ("#FFF242", "yellow"),
    ("", "color not set"), (None, "color not set"), ("#12", "color not set")])
def test_a_trays_color_in_a_word(color, word):
    assert card_module().color_word(color) == word


@pytest.mark.parametrize("approve_,answer,decided,mark", [
    (True, {"verdict": "confirmed", "state": "started"}, True, "✅"),
    (False, {"verdict": "done", "state": "rejected"}, True, "❌"),
    (True, {"verdict": "unconfirmed", "state": "unconfirmed", "error": "x"}, True, "⚠️"),
    (True, {"verdict": "refused", "state": "waiting", "error": "camera"}, False, "🔒"),
    (True, {"verdict": "refused", "state": "expired", "error": "late"}, True, "🔒"),
])
def test_the_card_keeps_its_buttons_only_while_theres_a_decision(approve_, answer, decided, mark):
    text, done = card_module().outcome(approve_, "Cora", answer)
    assert done is decided and text.startswith(mark)


def test_a_button_carries_its_job_through_a_restart():
    pc = card_module()

    async def go():
        ids = [i.custom_id for i in pc.buttons("abcd1234").children]
        assert ids == ["print:approve:abcd1234", "print:reject:abcd1234"]
        match = pc.PrintButton.__discord_ui_compiled_template__.fullmatch(ids[0])
        b = await pc.PrintButton.from_custom_id(None, None, match)
        assert (b.step, b.job) == ("approve", "abcd1234")
    asyncio.run(go())


# --- Stop, on Discord ------------------------------------------------------------------------------------------------
class Tap:
    """Just enough of an interaction to see what a tap says, to whom, and what it leaves tappable."""
    def __init__(self, name="Cora"):
        self.user, self.said = SimpleNamespace(id=300, display_name=name), []
        self.response = SimpleNamespace(send_message=self._log("asked"), edit_message=self._log("edited"))
        self.followup = SimpleNamespace(send=self._log("channel"))
        self.edit_original_response = self._log("private")

    def _log(self, where):
        async def say(content=None, **kw):
            self.said.append((where, content, kw))
        return say


def approved_on_discord(answer):
    pc, calls = card_module(), []

    class GW:
        def print_step(self, *a):
            calls.append(a)
            if isinstance(answer, Exception):
                raise answer
            return answer
    tap = Tap()
    tap.message = SimpleNamespace(content="<@200>")

    async def go():
        pc.PrintButton.gw = GW()
        try:
            await pc.PrintButton("approve", "abcd1234").callback(tap)
        finally:
            pc.PrintButton.gw = None
    asyncio.run(go())
    assert calls == [(300, "approve", {"job": "abcd1234"})]
    return tap.said


def test_an_approved_card_says_its_on_its_way_then_that_it_started():
    said = approved_on_discord({"verdict": "confirmed", "task_id": "t-1", "state": "started"})
    assert [w for w, _t, _k in said] == ["edited", "private"]
    assert "Sending it to the printer" in said[0][1] and said[0][2]["view"] is None        # no second tap
    assert "the printer started" in said[1][1]
    assert [i.custom_id for i in said[1][2]["view"].children] == ["printstop:ask:t-1"]


@pytest.mark.parametrize("answer,says", [({"verdict": "refused", "state": "waiting", "error": "printer busy"}, "busy"),
                                         ("down", "it may still start")])
def test_a_card_that_can_be_tapped_again_gets_its_buttons_back(answer, says):
    said = approved_on_discord(card_module().GatewayDown("timed out") if answer == "down" else answer)
    assert [w for w, _t, _k in said] == ["edited", "private", "channel"]
    assert said[1][1] == "<@200>" and [i.custom_id for i in said[1][2]["view"].children] == [
        "print:approve:abcd1234", "print:reject:abcd1234"]
    assert says in said[2][1] and said[2][2]["ephemeral"]


def tapped(pc, step_, answer):
    calls = []

    class GW:
        def print_step(self, *a):
            calls.append(a)
            if isinstance(answer, Exception):
                raise answer
            return answer
    tap = Tap()

    async def go():
        pc.PrintButton.gw = GW()
        try:
            await pc.StopButton(step_, "task-1").callback(tap)
        finally:
            pc.PrintButton.gw = None
    asyncio.run(go())
    return calls, tap.said


def test_the_first_tap_only_asks_and_only_them():
    calls, said = tapped(card_module(), "ask", {})
    (where, text, kw), = said
    assert calls == [] and where == "asked" and kw["ephemeral"] and "can't be resumed" in text
    assert [i.custom_id for i in kw["view"].children] == ["printstop:yes:task-1"]


@pytest.mark.parametrize("answer,starts,public", [
    ({"verdict": "confirmed", "name": "x.gcode"}, "🛑 Cora stopped `x.gcode`", True),
    ({"verdict": "unconfirmed", "error": "look at it"}, "⚠️ Cora tried to stop", True),
    ({"verdict": "refused", "error": "that print isn't running any more"}, "🔒 Not stopped", False),
])
def test_yes_sends_one_stop_and_the_channel_hears_how_it_went(answer, starts, public):
    calls, said = tapped(card_module(), "yes", answer)
    assert calls == [(300, "stop", {"task": "task-1"})]
    assert said[0][0] == "edited" and said[0][2]["view"] is None          # no second tap
    assert [w for w, t, _ in said if t.startswith(starts)] == ["private"] + ["channel"] * public


def test_a_gateway_that_doesnt_answer_is_never_a_stopped_print():
    pc = card_module()
    _, said = tapped(pc, "yes", pc.GatewayDown("timed out"))
    assert "may still be going" in said[-1][1] and "touchscreen" in said[-1][1] and said[-1][0] == "channel"


UPDATE = {"job": "abcd1234", "n": 1, "name": "clip`s", "milestones": "first layer", "task_id": "t-1",
          "progress": 3.0, "layer": 2, "layers": 100, "left_s": 1000, "taken_at": 1.8e9, "error": None,
          "requester_discord": "200"}


@pytest.mark.parametrize("change,img,says,pinged", [
    ({}, b"jpeg", "**First layer done** · `clips` · 3 % · layer 2 of 100 · about 17 min left", True),
    ({"n": 2, "milestones": "10 %"}, b"jpeg", "**10 % done**", False),
    ({"n": 2, "milestones": "10 %, 50 %"}, b"jpeg", "**Halfway**", False),
    ({"error": "camera offline"}, b"jpeg", "No picture: camera offline", True),
    ({}, None, "No picture: it couldn't be fetched", True),
    ({"milestones": "wrong tray", "tray": 1, "tray_in_use": 4}, b"jpeg",
     "approved for tray 1, and the printer is using tray 4", True),
])
def test_each_picture_is_posted_once_with_stop_under_it(change, img, says, pinged):
    pc, sent, posted = card_module(), [], set()
    gw = SimpleNamespace(print_updates=lambda: [{**UPDATE, **change}], print_picture=lambda job, n: img)

    async def send(**kw):
        sent.append(kw)

    async def go():
        for _ in range(3):
            await pc.post_updates(SimpleNamespace(send=send), gw, posted)
        assert [i.custom_id for i in sent[0]["view"].children] == ["printstop:ask:t-1"]
    asyncio.run(go())
    (kw,) = sent
    assert says in kw["content"] and ("<@200>" in kw["content"]) is pinged
    assert bool(kw["allowed_mentions"].users) is pinged and kw["allowed_mentions"].everyone is False
    assert ("file" in kw) is (img is not None and not change.get("error"))


def test_a_post_discord_refuses_is_tried_again():
    pc, posted, tries = card_module(), set(), []
    gw = SimpleNamespace(print_updates=lambda: [UPDATE], print_picture=lambda job, n: b"jpeg")

    async def send(**kw):
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("discord hiccup")

    async def go():
        with pytest.raises(RuntimeError):
            await pc.post_updates(SimpleNamespace(send=send), gw, posted)
        await pc.post_updates(SimpleNamespace(send=send), gw, posted)
    asyncio.run(go())
    assert len(tries) == 2 and posted == {("abcd1234", 1)}


@pytest.mark.parametrize("task", [THEIRS["TASKID"], "sim-0002", "task-1"])
def test_a_stop_button_carries_its_print_through_a_restart(task):
    pc = card_module()

    async def go():
        cid = pc.stop_view(task).children[0].custom_id
        match = pc.StopButton.__discord_ui_compiled_template__.fullmatch(cid)
        b = await pc.StopButton.from_custom_id(None, None, match)
        assert (b.step, b.task) == ("ask", task) and len(cid) <= 100
        assert not pc.PrintButton.__discord_ui_compiled_template__.fullmatch(cid)
    asyncio.run(go())


@pytest.mark.parametrize("change,says,stoppable", [
    ({}, "**printing** · `a.gcode` · 40 % · 10 min left", True),
    ({"severity": 3}, "isn't answering", True),                           # quiet: Stop may still work
    ({"connected": False}, "can't reach", False),
])
def test_what_slash_printer_says(change, says, stoppable):
    pc = card_module()
    v = {"STAT": "printing", "JOB": "a.gcode", "TASKID": "t-1", "PROG": 40.0, "ETA": 600}
    pvs = {f"{DEV}:{k}": {"value": x, "severity": 0, "connected": True, **change} for k, x in v.items()}
    text, task = pc.describe_printer(pvs, DEV)
    assert says in text and (task == "t-1") is stoppable
    pvs = {f"{DEV}:{k}": {"value": x, "severity": 0, "connected": True}
           for k, x in {**v, "STAT": "idle", "TASKID": "", "JOB": ""}.items()}
    assert pc.describe_printer(pvs, DEV) == ("The printer is idle. Nothing to stop.", None)


def test_slash_printer_offers_stop_before_the_picture(monkeypatch, tmp_path):
    """Someone reaching for Stop doesn't wait for a camera, and doesn't lose it if the camera fails."""
    card_module()
    (tmp_path / "policy.yaml").write_text("{}", encoding="utf-8")
    monkeypatch.setitem(__import__("os").environ, "HESTIA_BOT_MESSAGE_CONTENT", "0")
    import policy
    monkeypatch.setattr(policy.Policy.__init__, "__defaults__", (str(tmp_path / "policy.yaml"),))
    import hestia_bot as hb
    order = []
    v = {"STAT": "printing", "JOB": "a.gcode", "TASKID": "t-1", "PROG": 40.0, "ETA": 600}

    class GW:
        def pvs(self, user, names):
            return {"pvs": {n: {"value": v[n.split(":")[-1]], "severity": 0, "connected": True} for n in names}}

        def snapshot(self, user, device):
            order.append("camera")
            raise hb.GatewayDown("timed out")

    class Message:
        async def edit(self, **kw):
            order.append(kw["content"])

    async def send(content, view, wait):
        order.append([i.custom_id for i in view.children])
        return Message()

    async def defer():
        pass
    monkeypatch.setattr(hb, "GW", GW())
    asyncio.run(hb.printer(SimpleNamespace(user=SimpleNamespace(id=300), followup=SimpleNamespace(send=send),
                                           response=SimpleNamespace(defer=defer))))
    assert order[:2] == [["printstop:ask:t-1"], "camera"] and "No picture: timed out" in order[2]


def test_discord_is_told_about_every_command(monkeypatch, tmp_path):
    """/printer is the only way to a Stop button for a print started at the touchscreen. It was missing
    on 2026-12-28: with a server id set, the bot sent the commands of that server, and there were none."""
    card_module()
    (tmp_path / "policy.yaml").write_text("{}", encoding="utf-8")
    for k, v in {"HESTIA_BOT_MESSAGE_CONTENT": "0", "HESTIA_GUILD_ID": "1", "HESTIA_PRINT_CARDS_CHANNEL_ID": "2"}.items():
        monkeypatch.setenv(k, v)
    import policy
    from discord import app_commands
    monkeypatch.setattr(policy.Policy.__init__, "__defaults__", (str(tmp_path / "policy.yaml"),))
    monkeypatch.delitem(sys.modules, "hestia_bot", raising=False)
    import hestia_bot as hb
    monkeypatch.delitem(sys.modules, "hestia_bot")                          # this one has /printer; the next needn't
    sent = []

    async def sync(tree, *, guild=None):
        sent.append({c.name for c in tree.get_commands(guild=guild)})

    async def cards(*_a):
        pass
    monkeypatch.setattr(app_commands.CommandTree, "sync", sync)
    monkeypatch.setattr(hb, "post_cards", cards)
    asyncio.run(hb.on_ready())
    assert sent == [{"pv-get", "pv-set", "control", "scene", "status", "log", "printer"}]


# --- the whole path, over Channel Access, against the sim printer -----------------------------------------------------
@pytest.mark.devices
def test_the_whole_path_against_the_sim_ioc(live, cam):
    gw, port = live
    wait_connected(gw, [f"{DEV}:STAT", f"{DEV}:START:VAL", f"{DEV}:NOZ:RBV"])
    gw.cameras[DEV] = cam.url
    gw.prints = d = prints.PrintDesk(gw, spool=SPOOL, slicer=slicing.SimSlicer(), start_timeout_s=10)
    try:
        # a stray caput, with a job that is sliced but not approved
        stray = prepared(port)
        gw.chans[f"{DEV}:START:VAL"].write([stray], wait=True, timeout=5)
        assert d._read("START:MSG") == "no approval for this job" and d._read("STAT") == "idle"

        job, other = waiting(port, "rami"), waiting(port, "cora")
        code, r = approve(port, "dev", job)
        assert code == 200 and r["verdict"] == "confirmed", r
        assert d._read("JOB") == f"hestia-{job}-cable-clip-for-the-desk-lamp.gcode"         # whole: it's over 40 with the prefix
        assert d._read("STAT") in ("heating", "homing", "leveling", "printing", "preparing")

        code, r = approve(port, "dev", other)                             # the printer is ours now, and busy
        assert code == 409 and r["state"] in ("waiting", "stale")
        assert d._read("START:RBV") == job

        deadline = time.time() + 40                                       # and it runs to a real-looking end
        while d._read("STAT") != "idle" and time.time() < deadline:
            d.watch()
            time.sleep(0.1)
        assert milestones(d, job) == ["first layer", "10 %", "50 %"]
        assert all(p["error"] is None and d.picture(job, str(p["n"])) for p in d.pictures(job))
        assert d._read("TRAY:ACT") == 0                                   # finished: pulled back out
        assert d.pictures(job)[0]["layer"] < 10 and d.updates() == []
        assert (d._read("STAT"), d._read("PROG"), d._read("JOB"), d._read("FIL")) == ("idle", 100.0, "", 0)
    finally:
        gw.prints = None
        gw.cameras.pop(DEV, None)


@pytest.mark.devices
def test_stop_and_silence_against_the_sim_ioc(live, cam):
    gw, port = live
    wait_connected(gw, [f"{DEV}:STAT", f"{DEV}:STOP:VAL", f"{DEV}:TASKID"])
    gw.cameras[DEV] = cam.url
    gw.prints = d = prints.PrintDesk(gw, spool=SPOOL, slicer=slicing.SimSlicer(), start_timeout_s=10,
                                     stop_timeout_s=10, stop_settle_s=0.5)

    def until(what, s=20):
        deadline = time.time() + s
        while not what() and time.time() < deadline:
            time.sleep(0.1)
        assert what()
    try:
        until(lambda: gw.cache[f"{DEV}:STAT"]["value"] == "idle")          # the desk's 1 s view of it
        job = waiting(port, "rami")
        task = approve(port, "rami", job)[1]["task_id"]
        until(lambda: d._read("STAT") == "printing")
        until(lambda: d._read("TRAY:ACT") == 1)

        gw.chans[f"{DEV}:STOP:VAL"].write(["sim-9999"], wait=True, timeout=5)     # not this print
        assert d._read("STOP:MSG") == "that print isn't running" and d._read("STAT") == "printing"

        UNPLUG.touch()                                                    # INVALID, values kept
        until(lambda: gw._read_now(f"{DEV}:STAT")[1] == 3)
        assert gw._read_now(f"{DEV}:STAT")[0] == "printing" and "isn't answering" in d.not_ready()
        r = tap_stop(port, "cora", task)[1]
        assert not r["ok"] and "touchscreen" in r["error"]
        UNPLUG.unlink()
        until(lambda: d._read("STAT") == "printing")

        r = tap_stop(port, "cora", task)[1]
        assert r["verdict"] == "confirmed", r
        assert d.job(job)["state"] == "stopped" and d._read("PROG") == 0     # as measured
        assert d._read("FIL") == 1 and d._read("TRAY:ACT") == 1           # left in the head
        assert d.not_ready() is None
    finally:
        UNPLUG.unlink(missing_ok=True)
        gw.prints = None
        gw.cameras.pop(DEV, None)


def test_the_sweep_takes_old_files_but_not_the_iocs_list(tmp_path):
    for name in ("old.gcode", "new.gcode", prints.print_spool.ON_PRINTER):
        (tmp_path / name).write_text("{}")
    now = time.time()
    for name in ("old.gcode", prints.print_spool.ON_PRINTER):
        os.utime(tmp_path / name, (now - prints.KEEP_FILES_S - 60,) * 2)
    prints.PrintDesk.sweep(SimpleNamespace(spool=tmp_path), now)
    assert sorted(f.name for f in tmp_path.iterdir()) == ["new.gcode", prints.print_spool.ON_PRINTER]
