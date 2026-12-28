"""Print jobs against printers that aren't real (docs/design/printer-jobs.md §2: checks 2, 3, 4, 5).

The refusals run against a scripted printer, instantly. The tests marked `devices` run the whole path
over Channel Access against `printer_ioc.py --sim`.
"""
from __future__ import annotations

import asyncio
import base64
import sys
import threading
import time

import pytest

pytest.importorskip("PIL")

import gateway  # noqa: E402
import print_spool  # noqa: E402
import prints  # noqa: E402
import slicing  # noqa: E402
from conftest import CLAIMS, REPO, SECRETS, SPOOL, as_, catalog, start_server, wait_connected  # noqa: E402
from test_snapshot import FakeCamera  # noqa: E402

DEV = "HES:LR:PRINT1"
SCAD = base64.b64encode(b"cube(20);").decode()
CUBE = {"model": SCAD, "kind": "scad", "preset": "pla-0.20", "name": "cable clip for the desk lamp"}


class FakePrinter:
    """The PVs the desk reads, and an IOC that claims a START as the real one does. `follows` is
    whether the printer then does it; `sent` is everything the gateway ever wrote to it."""
    connected = True

    def __init__(self, gw, spool):
        self.gw, self.spool, self.follows, self.sent = gw, spool, True, []
        self.v = {"STAT": "idle", "JOB": "", "TASKID": "", "ALM": 0, "ETA": 0, "NOZ:RBV": 26.0,
                  "START:RBV": "", "START:MSG": "", "FIL": 0}         # FIL 0: idle, as measured
        gw._read_now = lambda pv: (self.v.get(pv[len(DEV) + 1:]), 0, time.time())
        for pv in gw.names:
            if pv.startswith(DEV):
                gw.chans[pv] = self
        self.show()

    def set(self, **kw):
        self.v.update(kw)
        self.show()

    def show(self):
        self.gw.cache[f"{DEV}:STAT"] = {"value": self.v["STAT"], "connected": True}

    def write(self, data, wait=True, timeout=None):
        job = data[0]
        self.sent.append(job)
        try:
            filename, _gcode = print_spool.claim(self.spool, job, time.time())
        except print_spool.NotApproved as exc:
            self.v.update({"START:MSG": str(exc)})
            return
        self.v.update({"START:RBV": job, "START:MSG": ""})
        if self.follows:
            self.set(STAT="heating", JOB=filename, TASKID=f"task-{len(self.sent)}")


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
                                 start_timeout_s=0.5)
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


def test_a_gateway_that_died_mid_start_says_so(desk):
    gw, port, d, _ = desk
    job = waiting(port)
    d._exec("UPDATE print_jobs SET state='starting' WHERE id=?", (job,))
    again = prints.PrintDesk(gw, spool=d.spool, slicer=slicing.SimSlicer())
    assert again.job(job)["state"] == "unconfirmed" and "restarted" in again.job(job)["reason"]


# --- off unless it's the sim -------------------------------------------------------------------------------------
def test_a_gateway_without_the_sim_flag_has_no_print_api(offline, tmp_path):
    gw, port = offline
    for env in ({}, {"HESTIA_PRINT_SPOOL": str(tmp_path)}, {"HESTIA_PRINT_SIM": "1"}):
        assert prints.from_env(gw, lambda k, d="", env=env: env.get(k, d)) is None
    for what in prints.POSTS:
        assert as_(port, "olive", "bot")._call("POST", f"/print/{what}", {})[0] == 404
    assert as_(port, "olive", "bot").get("/print/cards")[0] == 404


def test_the_deployed_compose_file_leaves_it_off():
    assert "HESTIA_PRINT_SIM" not in (REPO / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")


# --- the card -------------------------------------------------------------------------------------------------------
def card_module():
    pytest.importorskip("discord")
    sys.path.insert(0, str(REPO / "bots"))
    import print_cards
    return print_cards


def test_the_card_shows_the_facts_and_labels_the_opinion(desk):
    pc = card_module()
    _, port, d, _ = desk
    job = waiting(port)
    e = pc.describe_job({**d.job(job), "recommendation": "**APPROVED** @everyone " + "x" * 2000})
    fields = {f.name: f.value for f in e.fields}
    assert fields["Takes"] == "19 min" and "PLA+" in fields["Uses"] and e.image.url == "attachment://bed.jpg"
    assert "**APPROVED**" not in fields["Claude's recommendation"]
    assert len(fields["Claude's recommendation"]) <= 900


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
        assert d._read("STAT") in ("heating", "homing", "leveling", "printing", "state:2/1066")

        code, r = approve(port, "dev", other)                             # the printer is ours now, and busy
        assert code == 409 and r["state"] in ("waiting", "stale")
        assert d._read("START:RBV") == job

        deadline = time.time() + 40                                       # and it runs to a real-looking end
        while d._read("STAT") != "idle" and time.time() < deadline:
            time.sleep(0.2)
        assert (d._read("STAT"), d._read("PROG"), d._read("JOB"), d._read("FIL")) == ("idle", 100.0, "", 0)
    finally:
        gw.prints = None
        gw.cameras.pop(DEV, None)
