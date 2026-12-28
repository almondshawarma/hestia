"""Device pictures through the gateway (docs/design/printer-jobs.md, "/snapshot"): POST /snapshot
against a fake MJPEG camera that streams like the printer's (multipart/x-mixed-replace, boundary
"frame", one JPEG per part), so no printer is touched. The TV goes through the same route.

Same rules as a TV screenshot: anyone in the policy who can see the device's area, as a named
person, rate-limited; every attempt is one changelog row (`<device>:CAM`)."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("PIL")

import cameras  # noqa: E402
import gateway  # noqa: E402
from conftest import CLAIMS, REPO, Client, SECRETS, catalog, free_port, start_server  # noqa: E402
from test_screenshot import KEY, FakeTV  # noqa: E402

CAM = "HES:LR:PRINT1"


def jpeg(shade: int = 90, size=(640, 360)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, (shade, shade, shade)).save(buf, "JPEG", quality=80)
    return buf.getvalue()


class FakeCamera:
    """An MJPEG stream on `/`, like the printer's (no key). Each client gets a short preamble, then
    frames whose shade counts up, written in small pieces so a frame spans many reads. `mode`
    makes it misbehave: "still" (one image/jpeg), "html", "stall" (headers, then nothing)."""

    def __init__(self, mode: str = "stream"):
        self.mode, self.hits, self.open_clients = mode, 0, 0
        cam = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_GET(self):
                cam.hits += 1
                cam.open_clients += 1
                try:
                    self._serve()
                except OSError:
                    pass                               # the client hung up: what a grab should do
                finally:
                    cam.open_clients -= 1

            def _serve(self):
                if cam.mode == "still":
                    body = jpeg(200)
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if cam.mode == "html":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"<html>login</html>")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()
                if cam.mode == "stall":
                    time.sleep(3)
                    return
                self.wfile.write(b"\r\n")
                for i in range(50):                    # ~5 fps, like the printer
                    part = (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg(10 + i) + b"\r\n")
                    for k in range(0, len(part), 700):
                        self.wfile.write(part[k:k + 700])
                        self.wfile.flush()
                    time.sleep(0.2)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.srv.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def cam():
    c = FakeCamera()
    yield c
    c.close()


def make(tmp_path, policy_file, cameras_cfg, screens_cfg=None, shot_limit=30):
    gw = gateway.Gateway(policy_path=policy_file, db_path=tmp_path / "log.db", secrets=SECRETS,
                         names=catalog(), rate_limit=10_000, cameras_cfg=cameras_cfg,
                         screens_cfg=screens_cfg, screen_key=KEY, shot_limit=shot_limit)
    gw.people()
    return gw, start_server(gw)


@pytest.fixture
def snap(tmp_path, policy_file, cam):
    gw, port = make(tmp_path, policy_file, {CAM: cam.url})
    return gw, port, cam


def post(port, person, body, frontend="web", path="/snapshot"):
    h = {"Content-Type": "application/json", "Authorization": f"Bearer {SECRETS[frontend]}"}
    if person:
        h["X-Hestia-User"] = CLAIMS[person][frontend]
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                 method="POST", headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.headers.get("Content-Type"), r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), e.read(), e.headers


def last_row(gw):
    return gw.log.entries(gw.person("web", CLAIMS["olive"]["web"]), 1)[0]


# --- the grab, on its own ------------------------------------------------------------------------
def test_one_whole_frame_out_of_the_stream_then_it_hangs_up(cam):
    from PIL import Image
    t0 = time.monotonic()
    img = cameras.grab_jpeg(cam.url)
    assert time.monotonic() - t0 < 2.0
    assert img[:2] == b"\xff\xd8" and img[-2:] == b"\xff\xd9"
    assert Image.open(io.BytesIO(img)).size == (640, 360)       # decodes: not a torn frame
    for _ in range(30):                                          # the server notices the close
        if cam.open_clients == 0:
            break
        time.sleep(0.1)
    assert cam.open_clients == 0


def test_a_still_image_url_works_too():
    c = FakeCamera("still")
    try:
        assert cameras.grab_jpeg(c.url)[:2] == b"\xff\xd8"
    finally:
        c.close()


@pytest.mark.parametrize("mode,why", [("html", "not a camera stream"), ("stall", "no whole frame")])
def test_not_a_picture_is_an_error_not_a_hang(mode, why):
    c = FakeCamera(mode)
    try:
        t0 = time.monotonic()
        with pytest.raises(cameras.CameraUnavailable, match=why):
            cameras.grab_jpeg(c.url, timeout=1.0)
        assert time.monotonic() - t0 < 3.0
    finally:
        c.close()


# --- who may look ----------------------------------------------------------------------------------
@pytest.mark.parametrize("person,frontend", [("olive", "web"), ("rami", "mcp"), ("cora", "bot")])
def test_anyone_who_can_see_the_living_room_gets_a_fresh_jpeg(snap, person, frontend):
    gw, port, cam = snap
    code, ctype, body, h = post(port, person, {"device": CAM}, frontend)
    assert code == 200 and ctype == "image/jpeg" and body[:2] == b"\xff\xd8"
    assert abs(float(h["X-Taken-At"]) - time.time()) < 30
    row = last_row(gw)
    assert (row["person"], row["frontend"], row["pv"], row["verdict"]) == (
        person, frontend, f"{CAM}:CAM", "captured")
    assert str(row["id"]) == h["X-Hestia-Log-Id"]


def test_nobody_unnamed_and_nothing_fetched(snap):
    gw, port, cam = snap
    code, _, body, _ = post(port, "unknown", {"device": CAM})
    assert code == 403 and "not in the policy" in json.loads(body)["error"]
    assert cam.hits == 0 and last_row(gw)["verdict"] == "refused"


def test_the_alarm_bot_takes_shared_pictures_and_nothing_else(tmp_path, policy_file, cam):
    """Its identity is itself, whoever it claims to be; "print finished" needs a picture, no more."""
    gw, port = make(tmp_path, policy_file, {CAM: cam.url, "HES:RMB:PRINT1": cam.url})
    bot = Client(port, "alarms", CLAIMS["olive"]["web"])               # claiming the owner changes nothing
    assert post(port, None, {"device": CAM}, "alarms")[0] == 200
    row = last_row(gw)
    assert (row["person"], row["frontend"], row["verdict"]) == ("alarms", "alarms", "captured")
    assert post(port, None, {"device": "HES:RMB:PRINT1"}, "alarms")[0] == 403
    code, body = bot.write("HES:LR:SW:LIGHT:VAL", 1)
    assert code == 403 and body["error"] == "alarms may only take pictures"
    assert last_row(gw)["verdict"] == "refused"
    assert bot._call("POST", "/scene", {"name": "movie"})[0] == 403


def test_a_camera_in_someone_elses_room_is_not_yours(tmp_path, policy_file, cam):
    gw, port = make(tmp_path, policy_file, {CAM: cam.url, "HES:RMB:PRINT1": cam.url})
    code, _, body, _ = post(port, "rami", {"device": "HES:RMB:PRINT1"})
    assert code == 403 and "not one of your areas" in json.loads(body)["error"]
    assert cam.hits == 0
    assert post(port, "olive", {"device": "HES:RMB:PRINT1"})[0] == 200


@pytest.mark.parametrize("arg,code", [("HES:LR:BME1", 404), ("HES:LR", 400), (7, 400), (None, 400)])
def test_unknown_or_malformed_device(snap, arg, code):
    _, port, cam = snap
    assert post(port, "olive", {"device": arg})[0] == code
    assert cam.hits == 0


def test_the_tv_route_stays_tv_only(snap):
    _, port, cam = snap
    code, _, body, _ = post(port, "olive", {"tv": CAM}, path="/screenshot")
    assert code == 404 and json.loads(body)["error"] == "no screen capture for this TV"
    assert cam.hits == 0


def test_one_route_for_a_screen_and_a_camera(tmp_path, policy_file, cam):
    tv = FakeTV()
    try:
        gw, port = make(tmp_path, policy_file, {CAM: cam.url}, {"HES:LR:TV1": tv.url})
        code, ctype, body, _ = post(port, "cora", {"device": "HES:LR:TV1"})
        assert code == 200 and ctype == "image/png" and body[:4] == b"\x89PNG"
        assert last_row(gw)["pv"] == "HES:LR:TV1:SCREEN"
        assert post(port, "cora", {"device": CAM})[1] == "image/jpeg"
    finally:
        tv.close()


def test_rate_limit_is_shared_with_screenshots(tmp_path, policy_file, cam):
    tv = FakeTV()
    try:
        gw, port = make(tmp_path, policy_file, {CAM: cam.url}, {"HES:LR:TV1": tv.url}, shot_limit=2)
        got = [post(port, "rami", {"device": CAM}, "mcp")[0],
               post(port, "rami", {"tv": "HES:LR:TV1"}, "mcp", path="/screenshot")[0],
               post(port, "rami", {"device": CAM}, "mcp")[0]]
        assert got == [200, 200, 429]
    finally:
        tv.close()


def test_camera_off_is_a_logged_503_without_its_address(snap):
    gw, port, cam = snap
    cam.close()
    t0 = time.monotonic()
    code, _, body, _ = post(port, "olive", {"device": CAM})
    assert code == 503 and time.monotonic() - t0 < cameras.FETCH_S + 2
    err = json.loads(body)["error"]
    assert "unreachable" in err and "127.0.0.1" not in err
    row = last_row(gw)
    assert row["verdict"] == "error" and row["pv"] == f"{CAM}:CAM"


# --- what the front-ends are told they can photograph --------------------------------------------
def test_pvs_lists_the_devices_this_person_may_photograph(tmp_path, policy_file, cam):
    gw, _ = make(tmp_path, policy_file, {CAM: cam.url, "HES:RMB:PRINT1": cam.url},
                 {"HES:LR:TV1": "http://unused"})
    view = lambda who: gw.view(gw.person("web", CLAIMS[who]["web"]))["snapshots"]  # noqa: E731
    assert view("olive") == ["HES:LR:PRINT1", "HES:LR:TV1", "HES:RMB:PRINT1"]
    assert view("rami") == ["HES:LR:PRINT1", "HES:LR:TV1"]         # not someone else's room
    assert view("unknown") == []                                  # can't take one: no button
    assert cam.hits == 0                                          # listing never looks


# --- the client the bots and the MCP use, and the web page's server ------------------------------
def test_gateway_client_snapshot_returns_jpeg_or_the_reason(snap, monkeypatch):
    sys.path.insert(0, str(REPO / "bots"))
    _, port, _ = snap
    monkeypatch.setenv("HESTIA_GATEWAY_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("HESTIA_GW_SECRET_MCP", SECRETS["mcp"])
    from gateway_client import GatewayClient
    gc = GatewayClient("mcp")
    img, meta = gc.snapshot(CLAIMS["rami"]["mcp"], CAM)
    assert img[:2] == b"\xff\xd8" and meta["content_type"] == "image/jpeg" and meta["id"]
    img, meta = gc.snapshot(CLAIMS["rami"]["mcp"], "HES:LR:BME1")
    assert img is None and meta["error"] == "no camera or screen capture for this device"


def test_pvdash_takes_a_picture_as_the_tailscale_login(snap):
    gw, port, _ = snap
    wport = free_port()
    env = {**os.environ, "HESTIA_WEB_PORT": str(wport), "PYTHONUNBUFFERED": "1",
           "HESTIA_GATEWAY_URL": f"http://127.0.0.1:{port}", "HESTIA_GW_SECRET_WEB": SECRETS["web"]}
    proc = subprocess.Popen([sys.executable, str(REPO / "web" / "pvdash" / "pv_web.py")], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def shoot(login, device):
        req = urllib.request.Request(f"http://127.0.0.1:{wport}/api/snapshot", method="POST",
                                     data=json.dumps({"device": device}).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Tailscale-User-Login": login})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.headers.get("Content-Type"), r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type"), e.read(), e.headers
    try:
        for _ in range(50):
            try:
                shoot("cora@example", "?")
                break
            except OSError:
                time.sleep(0.1)
        code, ctype, body, h = shoot("cora@example", CAM)
        assert code == 200 and ctype == "image/jpeg" and body[:2] == b"\xff\xd8" and h["X-Taken-At"]
        row = last_row(gw)
        assert (row["person"], row["frontend"], row["pv"]) == ("cora", "web", f"{CAM}:CAM")
        code, ctype, body, _ = shoot("stranger@example", CAM)
        assert code == 403 and ctype == "application/json" and "not in the policy" in json.loads(body)["error"]
    finally:
        proc.kill()
