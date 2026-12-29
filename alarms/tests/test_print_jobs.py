"""The print-done message: one per job, when it really ended, with a picture if there is one.

    python -m pytest alarms/tests
"""
import json
import os
import sys
import threading
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ["HESTIA_PRINTER_AREA"] = "LR"
sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import alarm_bot  # noqa: E402
import print_jobs  # noqa: E402
from alarm_bot import message_body, post, pv_value, take_picture, tell_job_ends  # noqa: E402
from print_jobs import JobEnd, JobWatch, describe, how_it_ended  # noqa: E402
from test_rules import REAL_JOB, printer_ioc  # noqa: E402

DEV = "HES:LR:PRINT1"
NAME = "ECC2_0.4_part_Elegoo PLA+_0.16_5h28m.gcode"
END = 19694                                  # when the real job went idle


def poll(watch, at, end, start=0.0, step=3.0):
    """Step `watch` every 3 s (the bot's interval). `at(t)` -> (stat, name, prog, layer, layers, nozzle)."""
    ended, t = [], start
    while t <= end:
        got = watch.step(dict(zip(watch.pvs, at(t))).__getitem__, t)
        if got:
            ended.append((t, got))
        t += step
    return ended


def real(t, shift=0.0):
    """The real 2026-12-10 job as the PVs would read. PROG still says 100 from the job before until
    printing starts (the worst case), then climbs to 99, and is 100 once idle."""
    t -= shift
    if t < 0:
        return "idle", "", 100.0, 312, 0, 25.0
    _, machine, sub, _fil = [r for r in REAL_JOB if r[0] <= t][-1]
    stat = printer_ioc.state_word(machine, sub)
    prog = 100.0 if t < 835 or t >= END else 99.0 * (t - 835) / (END - 835)
    return stat, NAME if machine == 2 else "", prog, 312 if t >= END else int(prog * 3), 0, 210.0


def test_a_real_job_is_told_once_within_30_s():
    ended = poll(JobWatch(DEV), lambda t: real(t, 60), end=60 + END + 3600)
    assert len(ended) == 1
    t, end = ended[0]
    assert 60 + END < t <= 60 + END + 30
    assert end.name == NAME and end.progress == 100 and 98 < end.last_progress < 100
    assert end.seconds == pytest.approx(END, abs=6)
    assert "printing" in end.seen and "idle" in end.seen


def test_a_bot_started_mid_job_still_tells_but_claims_no_duration():
    ended = poll(JobWatch(DEV), real, start=9000, end=END + 600)
    assert len(ended) == 1 and ended[0][1].seconds is None


def test_a_bot_started_while_idle_says_nothing():
    assert poll(JobWatch(DEV), real, start=END + 100, end=END + 5000) == []


def test_an_ioc_restart_mid_print_is_not_an_end():
    """It serves its defaults ("idle", 0 degC) until the printer answers: here for 2 minutes."""
    def at(t):
        return ("idle", "", 0.0, 0, 0, 0.0) if 9000 <= t < 9120 else real(t)
    ended = poll(JobWatch(DEV), at, end=END + 600)
    assert len(ended) == 1 and ended[0][0] > END


def test_an_unmapped_code_and_a_long_pause_are_not_an_end():
    def at(t):
        if 9000 <= t < 16000:
            return ("paused" if t < 12000 else "state:2/2599", NAME, 40.0, 120, 0, 150.0)
        return real(t)
    ended = poll(JobWatch(DEV), at, end=END + 600)
    assert len(ended) == 1 and ended[0][0] > END and "paused" in ended[0][1].seen


def test_manual_leveling_and_a_filament_change_are_not_jobs():
    def at(t):
        return ("leveling" if t < 300 else "filament" if t < 600 else "idle", "", 100.0, 0, 0, 200.0)
    assert poll(JobWatch(DEV), at, end=1200) == []


def test_two_jobs_are_two_messages():
    def at(t):
        return real(t) if t < END + 600 else real(t, END + 600)
    assert len(poll(JobWatch(DEV), at, end=2 * END + 1200)) == 2


# --- what to call it (Aman's rule) ----------------------------------------------------------------
def ending(seen=("printing", "idle"), progress=100.0, last=99.0):
    return JobEnd(NAME, frozenset(seen), progress, last, 312, 0, 3600.0)


@pytest.mark.parametrize("end,outcome", [
    (ending(), "finished"),
    (ending(progress=0, last=43), "stopped"),                               # "stopping" missed
    (ending(progress=0, last=99), "stopped"),                               # last_progress says nothing
    (ending(progress=43, last=43), "stopped"),                              # never seen, but not a finish
    (ending(seen=("printing", "stopping", "idle"), progress=0, last=43), "stopped"),
    (ending(seen=("printing", "stopped", "idle"), progress=99, last=99), "stopped"),
    (ending(seen=("printing", "error"), progress=60, last=60), "failed"),
    (ending(seen=("printing", "error", "stopping", "idle"), progress=0, last=60), "failed"),
    (ending(seen=("printing", "error", "idle")), "failed"),                 # reached 100, but faulted
])
def test_the_outcome_rule(end, outcome):
    assert how_it_ended(end) == outcome and outcome in print_jobs.OUTCOMES


def test_the_message_has_what_you_would_walk_over_to_check():
    _, message, _ = describe(ending())
    assert message == f"`{NAME}` · 100 % · layer 312 · took 1 h 00 min"


def test_a_stopped_print_says_how_far_it_got():
    """The real one, part F: stopped at 18 %, layer 4. The message said "0 %"."""
    def at(t):
        if t < 60 or t >= 660:
            return "idle", "", 0.0 if t >= 660 else 100.0, 0 if t >= 660 else 100, 0, 200.0
        return ("stopping" if t >= 650 else "printing"), NAME, 18.0, 4, 100, 220.0
    (_, end), = poll(JobWatch(DEV), at, end=900)
    assert (end.progress, end.last_progress, end.layer, end.layers) == (0, 18, 4, 100)
    assert "· 18 % · layer 4 of 100 ·" in describe(end)[1]


# --- the picture, and Discord ---------------------------------------------------------------------
JPEG = b"\xff\xd8 not really a picture \r\n--x \xff\xd9"


class FakeGateway:
    def __init__(self, answer, secret="s", whose=None):
        self.answer, self.secret, self.asked = answer, secret, []
        self.whose, self.told = whose or {"ok": False, "error": "not a print of Hestia's"}, []

    def print_ended(self, name, how):
        if isinstance(self.whose, Exception):
            raise self.whose
        self.told.append((name, how))
        return self.whose

    def snapshot(self, user, device):
        self.asked.append((user, device))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Sent(list):
    def send(self, title, message, severity="warning", image=None, ping=None):
        self.append((title, message, severity, image))
        self.pinged = ping


@pytest.mark.parametrize("gw,image,why", [
    (FakeGateway((JPEG, {})), JPEG, None),
    (FakeGateway((None, {"error": "camera unreachable"})), None, "camera unreachable"),
    (FakeGateway(alarm_bot.GatewayDown("x")), None, "the gateway is down"),
    (FakeGateway((JPEG, {}), secret=""), None, "HESTIA_GW_SECRET_ALARMS isn't set"),
])
def test_no_picture_never_costs_the_message(gw, image, why):
    w, sent = JobWatch(DEV), Sent()
    for t in range(9000, END + 60, 3):
        tell_job_ends([w], dict(zip(w.pvs, real(t))).__getitem__, t, sent, gw)
    assert len(sent) == 1 and sent[0][3] == image and NAME in sent[0][1]
    assert (f"No picture: {why}." in sent[0][1]) if why else ("No picture" not in sent[0][1])


def watched(gw, w=None, end=END + 60):
    w, sent = w or JobWatch(DEV), Sent()
    for t in range(9000, end, 3):
        tell_job_ends([w], dict(zip(w.pvs, real(t))).__getitem__, t, sent, gw)
    return w, sent


def test_whoever_asked_hestia_for_it_is_named_and_pinged():
    gw = FakeGateway((JPEG, {}), whose={"ok": True, "requester": "rami", "requester_discord": "200"})
    _, sent = watched(gw)
    assert gw.told == [(NAME, "finished")] and sent.pinged == "200" and sent[0][1].endswith("· for rami")


def test_nobody_is_pinged_for_a_print_that_isnt_hestias():
    _, sent = watched(FakeGateway((JPEG, {})))
    assert len(sent) == 1 and sent.pinged is None and " for " not in sent[0][1]


def test_a_gateway_that_was_down_hears_about_it_later_and_the_message_didnt_wait():
    gw = FakeGateway((JPEG, {}), whose=alarm_bot.GatewayDown("x"))
    w, sent = watched(gw)
    assert len(sent) == 1 and sent.pinged is None and w.untold == [(NAME, "finished")]
    gw.whose = {"ok": True, "requester": "rami", "requester_discord": "200"}
    tell_job_ends([w], dict(zip(w.pvs, real(END + 70))).__getitem__, END + 70, sent, gw)
    assert gw.told == [(NAME, "finished")] and w.untold == [] and len(sent) == 1


@pytest.mark.parametrize("image", [None, JPEG])
def test_a_ping_names_one_person_and_can_only_ping_them(image):
    body, _ = message_body("T", "M", "info", image, "200")
    payload = json.loads(body if image is None else body.split(b"\r\n\r\n")[1].split(b"\r\n")[0])
    assert payload["content"] == "<@200>" and payload["allowed_mentions"] == {"users": ["200"]}
    assert "content" not in json.loads(message_body("T", "M", "info", None)[0])


@pytest.fixture
def discord(monkeypatch):
    """Every post to Discord, as (channel, title); the channels in `.down` refuse."""
    class Posts(list):
        down: set = set()
    posts = Posts()

    def urlopen(req, timeout):
        channel = req.full_url.split("/channels/")[1].split("/")[0]
        if channel in posts.down:
            raise OSError("404")
        body = req.data if b"payload_json" not in req.data else req.data.split(b"\r\n\r\n")[1].split(b"\r\n")[0]
        posts.append((channel, json.loads(body)["embeds"][0]["title"]))
        return SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(alarm_bot.urllib.request, "urlopen", urlopen)
    for k, v in {"HESTIA_DISCORD_WEBHOOK": "", "HESTIA_DISCORD_TOKEN": "t", "HESTIA_ALERTS_CHANNEL_ID": "1",
                 "HESTIA_PRINT_CARDS_CHANNEL_ID": "2"}.items():
        monkeypatch.setenv(k, v)
    return posts


def endings():
    """The channels as main() sets them up, then one alarm and one finished print."""
    alerts = alarm_bot.make_notifier(False)
    prints = alarm_bot.make_print_notifier(alerts, False)
    alerts.send("printer-exception", "Printer reported an exception.", "critical")
    w = JobWatch(DEV)
    for t in range(9000, END + 60, 3):
        tell_job_ends([w], dict(zip(w.pvs, real(t))).__getitem__, t, prints, FakeGateway((JPEG, {})))


def test_a_print_that_ends_goes_where_the_cards_are_and_alarms_dont(discord):
    endings()
    assert discord == [("1", "printer-exception"), ("2", "Print finished")]


def test_without_a_prints_channel_it_goes_to_the_alarms(discord, monkeypatch):
    monkeypatch.setenv("HESTIA_PRINT_CARDS_CHANNEL_ID", "")
    endings()
    assert discord == [("1", "printer-exception"), ("1", "Print finished")]


def test_a_prints_channel_that_refuses_doesnt_lose_the_message(discord):
    discord.down = {"2"}
    endings()
    assert discord == [("1", "printer-exception"), ("1", "Print finished")]


def test_an_unreadable_pv_skips_the_poll():
    def read(_pv):
        raise TimeoutError
    tell_job_ends([JobWatch(DEV)], read, 0.0, None, None)


def test_long_names_arrive_as_byte_arrays():
    assert pv_value(list(NAME.encode()) + [0, 0]) == NAME
    assert not pv_value([0]) and not pv_value([])
    assert pv_value([b"printing"]) == "printing" and pv_value([99.5]) == 99.5


def test_the_multipart_body_is_what_discord_documents():
    body, ctype = message_body("T", "M", "info", JPEG)
    parts = BytesParser().parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body).get_payload()
    names = [p.get_param("name", header="content-disposition") for p in parts]
    assert names == ["payload_json", "files[0]"]
    payload = json.loads(parts[0].get_payload())
    assert payload["embeds"][0]["image"]["url"] == "attachment://" + payload["attachments"][0]["filename"]
    assert parts[1].get_filename() == payload["attachments"][0]["filename"]
    assert JPEG in body


def test_a_refused_picture_is_retried_as_text():
    """What Discord does when the bot lacks Attach Files: 403 for the upload, 200 for plain JSON."""
    got = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            got.append(self.headers["Content-Type"].split(";")[0])
            self.send_response(403 if got[-1].startswith("multipart") else 200)
            self.end_headers()

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        post(f"http://127.0.0.1:{srv.server_port}/", {}, "T", "M", "info", JPEG)
    finally:
        srv.shutdown()
        srv.server_close()
    assert got == ["multipart/form-data", "application/json"]
