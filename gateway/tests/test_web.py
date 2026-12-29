"""A1 one path, R11 control loss is visible: the web dashboard over the gateway, then with the
gateway stopped. Runs the real web/pvdash/pv_web.py as a subprocess."""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

import gateway
import scenes
from conftest import REPO, SECRETS, catalog, free_port


def _get(port, path, login=None, body=None):
    headers = {"Content-Type": "application/json"}
    if login:
        headers["Tailscale-User-Login"] = login          # what `tailscale serve` would set
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers,
                                 data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@pytest.fixture
def web_over_gateway(tmp_path, policy_file):
    gw = gateway.Gateway(policy_path=policy_file, db_path=tmp_path / "log.db", secrets=SECRETS,
                         names=catalog(), rate_limit=10_000)
    for n in gw.names:
        gw.cache[n] = {"value": 0, "units": "", "severity": 0, "connected": True, "ts": time.time()}
    gport = free_port()
    srv = gateway.serve(gw, "127.0.0.1", gport)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    wport = free_port()
    env = {**os.environ, "HESTIA_WEB_PORT": str(wport), "PYTHONUNBUFFERED": "1",
           "HESTIA_GATEWAY_URL": f"http://127.0.0.1:{gport}", "HESTIA_GW_SECRET_WEB": SECRETS["web"]}
    proc = subprocess.Popen([sys.executable, str(REPO / "web" / "pvdash" / "pv_web.py")], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            _get(wport, "/api/whoami")
            break
        except OSError:
            time.sleep(0.1)
    yield gw, srv, wport
    proc.kill()


def test_web_through_gateway_then_gateway_down(web_over_gateway):
    gw, srv, wport = web_over_gateway
    # gateway up: the view is the gateway's, per person
    _, view = _get(wport, "/api/pvs", "rami@example")
    assert view["control"] == "ok"
    assert any(n.startswith("HES:RMA:") for n in view["pvs"])
    assert not any(n.startswith("HES:RMB:") for n in view["pvs"])
    _, who = _get(wport, "/api/whoami", "olive@example")
    assert who["owner"] is True and who["person"] == "olive"
    _, who = _get(wport, "/api/whoami", "rami@example")
    assert who["owner"] is False and who["rooms"] == ["RMA"]       # the nav shows "RMA + shared"
    code, body = _get(wport, "/api/put", "rami@example", {"pv": "HES:RMB:SW:LIGHT:VAL", "value": 1})
    assert code == 403 and body["verdict"] == "refused"
    _, log = _get(wport, "/api/log", "rami@example")
    assert log["entries"][0]["pv"] == "HES:RMB:SW:LIGHT:VAL"        # his own refused attempt

    srv.shutdown()
    srv.server_close()                                             # the gateway is gone
    _, view2 = _get(wport, "/api/pvs", "rami@example")
    assert view2["control"] == "unavailable"
    assert view2["pvs"].keys() == view["pvs"].keys()               # reads keep the last snapshot
    _, stranger = _get(wport, "/api/pvs", "never-seen@example")
    assert stranger["pvs"] == {}                                   # never someone else's view
    t0 = time.monotonic()
    code, body = _get(wport, "/api/put", "rami@example", {"pv": "HES:LR:SW:LIGHT:VAL", "value": 1})
    assert code == 503 and body["error"] == "control unavailable"
    assert time.monotonic() - t0 < 2.0


def test_web_holds_no_channel_access():
    """Inspection half of A1: the web front-end has no CA client, so no CA write of its own."""
    src = (REPO / "web" / "pvdash" / "pv_web.py").read_text(encoding="utf-8")
    assert "caproto" not in src.replace("no Channel Access client", "")


def _raw(port, path, login=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 headers={"Tailscale-User-Login": login} if login else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


NOT_OWNERS = ["rami@example", "stranger@example", None]     # a roommate, an unknown login, no login


def test_watcher_is_every_pv_for_an_owner_only(web_over_gateway):
    """The total watcher: an owner gets every catalog PV, grouped by IOC; nobody else gets any."""
    gw, srv, wport = web_over_gateway
    code, view = _get(wport, "/api/watch", "olive@example")
    assert code == 200 and view["control"] == "ok"
    assert set(view["pvs"]) == set(gw.names)                       # every PV, rooms included
    assert set(view["ioc"]) == set(gw.names)
    assert view["ioc"]["HES:LR:SW:LIGHT:RBV"] == "switch" and view["ioc"]["HES:RMB:FAN1:SPD:RBV"] == "fan"
    code, page = _raw(wport, "/watch", "olive@example")
    assert code == 200 and b"PV watcher" in page

    _get(wport, "/api/pvs", "rami@example")                        # rami has a dashboard snapshot
    for login in NOT_OWNERS:
        for path in ("/api/watch", "/watch"):
            code, body = _raw(wport, path, login)
            assert code == 403, (login, path)
            assert b"HES:" not in body, (login, path)              # no PV name, so no data at all
            assert b"Not available" in body or b"not available" in body

    srv.shutdown()
    srv.server_close()                                             # the gateway is gone
    code, view2 = _get(wport, "/api/watch", "olive@example")
    assert code == 200 and view2["control"] == "unavailable"       # the owner keeps her last view
    assert view2["pvs"].keys() == view["pvs"].keys()
    for login in NOT_OWNERS:                                       # the gateway can't vouch: nothing
        for path in ("/api/watch", "/watch"):
            code, body = _raw(wport, path, login)
            assert code in (403, 503) and b"HES:" not in body, (login, path)
    code, body = _raw(wport, "/watch", "olive@example")            # can't confirm owner -> no page
    assert code == 503 and b"HES:" not in body


def test_watcher_is_read_only():
    """No write path on the watcher: the page never POSTs, and has no control widgets."""
    src = (REPO / "web" / "pvdash" / "watch.html").read_text(encoding="utf-8")
    assert "/api/put" not in src and "POST" not in src and "<input" in src   # the one input: the filter
    assert src.count("<input") == 1 and "<select" not in src


SCENES = """
scenes:
  movie:
    title: Movie night
    steps: [{pv: HES:LR:SW:LIGHT:VAL, value: 0}, {pv: HES:LR:TV1:PWR:VAL, value: 1}]
  bedtime:
    steps: [{pv: HES:RMB:GLOBE1:PWR:VAL, value: 0}]
"""


def test_scene_buttons_ask_the_gateway_as_this_person(web_over_gateway, tmp_path):
    """The page gets only the scenes this person could run, and one tap is one scene, run by the
    gateway as them (devices-and-scenes.md D6, D7). No device here, so every step is named as failed."""
    gw, srv, wport = web_over_gateway
    path = tmp_path / "scenes.yaml"
    path.write_text(SCENES, encoding="utf-8")
    gw.scenes = scenes.SceneBook(path, gw.catalog)

    def names(login):
        return [s["name"] for s in _get(wport, "/api/scenes", login)[1]["scenes"]]
    assert names("olive@example") == ["movie", "bedtime"]
    assert names("rami@example") == names(None) == ["movie"]       # bedtime is another room's

    before = gw.log.count()
    code, body = _get(wport, "/api/scene", "rami@example", {"name": "bedtime"})
    assert code == 404 and body["verdict"] == "refused" and gw.log.count() == before

    code, body = _get(wport, "/api/scene", "rami@example", {"name": "movie"})
    assert code == 200 and body["verdict"] == "failed"
    assert [(s["pv"], s["error"]) for s in body["steps"]] == [
        ("HES:LR:SW:LIGHT:VAL", "device offline"), ("HES:LR:TV1:PWR:VAL", "device offline")]
    entries = _get(wport, "/api/log", "rami@example")[1]["entries"]
    assert len(entries) == 2 and {(e["person"], e["frontend"]) for e in entries} == {("rami", "web:scene:movie")}

    srv.shutdown()
    srv.server_close()                                             # the gateway is gone
    t0 = time.monotonic()
    assert _get(wport, "/api/scenes", "rami@example")[0] == 503
    code, body = _get(wport, "/api/scene", "rami@example", {"name": "movie"})
    assert code == 503 and body["error"] == "control unavailable" and time.monotonic() - t0 < 4.0
