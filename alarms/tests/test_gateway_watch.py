"""Design R17: a Discord alarm within 2 min of the write gateway becoming not operational, stating
the action. A stand-in /health server and an explicit clock, so this runs in well under a second.

    python -m pytest alarms/tests
"""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from alarm_bot import GatewayWatch  # noqa: E402


@pytest.fixture
def health():
    """A /health endpoint whose answer the test sets: state["h"] = {"status": ..., "reasons": [...]}."""
    state = {"h": {"status": "operational", "reasons": []}}

    class H(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002 (quiet; the base class's signature)
            pass

        def do_GET(self):
            body = json.dumps(state["h"]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield state, f"http://127.0.0.1:{srv.server_port}/health", srv
    srv.shutdown()
    srv.server_close()


def run(watch, t0, t1, step=3.0):
    """Poll every `step` s from t0 to t1 (the bot's loop interval); return what would be sent."""
    sent, t = [], t0
    while t <= t1:
        note = watch.step(t)
        if note:
            sent.append((t, *note))
        t += step
    return sent


def test_quiet_while_operational(health):
    _, url, _ = health
    assert run(GatewayWatch(url, for_s=60), 0, 300) == []


def test_down_alarms_once_within_2_min_with_the_action(health):
    state, url, _ = health
    w = GatewayWatch(url, for_s=60)
    state["h"] = {"status": "not", "reasons": ["log store: disk I/O error"]}
    sent = run(w, 0, 300)
    assert len(sent) == 1                                   # once, not every poll
    t, title, msg, sev = sent[0]
    assert 60 <= t < 120 and sev == "critical" and "DOWN" in title
    assert "disk I/O error" in msg and "hand switches still work" in msg   # the reason + the action


def test_a_blip_shorter_than_the_debounce_is_silent(health):
    state, url, _ = health
    w = GatewayWatch(url, for_s=60)
    state["h"] = {"status": "not", "reasons": ["restarting"]}
    assert run(w, 0, 30) == []
    state["h"] = {"status": "operational", "reasons": []}
    assert run(w, 33, 300) == []


def test_recovery_always_posts(health):
    state, url, _ = health
    w = GatewayWatch(url, for_s=60)
    state["h"] = {"status": "not", "reasons": ["policy invalid: x"]}
    run(w, 0, 90)
    state["h"] = {"status": "operational", "reasons": []}
    sent = run(w, 93, 120)
    assert [(title, sev) for _, title, _, sev in sent] == [("Hestia control is back", "info")]
    assert "policy invalid" in sent[0][2]                   # says what it was


def test_degraded_warns_then_escalates_when_it_goes_down(health):
    state, url, _ = health
    w = GatewayWatch(url, for_s=60)
    state["h"] = {"status": "partly", "reasons": ["switch queue stuck for 45 s"]}
    first = run(w, 0, 90)
    assert [sev for *_, sev in first] == ["warning"]
    state["h"] = {"status": "not", "reasons": ["log store: database is locked"]}
    second = run(w, 93, 200)
    assert [sev for *_, sev in second] == ["critical"]      # once more, and only once


def test_unreachable_counts_as_down(health):
    _, url, srv = health
    srv.shutdown()
    srv.server_close()                                      # nothing listening any more
    # coarse steps: each poll of a closed port can take ~2 s on Windows
    sent = run(GatewayWatch(url, for_s=60, timeout=0.5), 0, 120, step=20)
    assert len(sent) == 1 and sent[0][3] == "critical" and "unreachable" in sent[0][2]
