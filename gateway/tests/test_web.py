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
