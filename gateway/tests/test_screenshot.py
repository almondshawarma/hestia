"""TV screenshots through the gateway (docs/design/tv-screenshot.md): POST /screenshot against a
fake capture service that speaks the same protocol as tv/tvshot/HestiaShot, so no TV is touched.

Who may capture: anyone in the policy who can see the TV's area, as a named person, rate-limited;
every attempt is one changelog row. The key never leaves the gateway."""
from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("PIL")

import gateway  # noqa: E402
import screens  # noqa: E402
from conftest import CLAIMS, SECRETS, catalog, start_server  # noqa: E402

KEY = "test-capture-key"
W, H = 720, 540                       # what the TV's capture hardware returns


def nv12_frame() -> tuple[bytes, bytes]:
    """A left-to-right grey ramp (limited range), neutral chroma: easy to check after conversion."""
    row = bytes(16 + (x * 219) // (W - 1) for x in range(W))
    return row * H, bytes([128]) * (W * H // 2)


class FakeTV:
    """The capture service's /screenshot, keyed. `.hits` counts frames served."""

    def __init__(self):
        self.hits = 0
        self.keys_seen: list[str | None] = []
        y, uv = nv12_frame()
        tv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002 (the base class's name)
                pass

            def do_GET(self):
                tv.keys_seen.append(self.headers.get("X-Hestia-Key"))
                if self.headers.get("X-Hestia-Key") != KEY:
                    self.send_response(403)
                    self.end_headers()
                    self.wfile.write(b"bad key")
                    return
                tv.hits += 1
                body = y + uv
                self.send_response(200)
                for k, v in {"Content-Type": "application/octet-stream", "X-Width": W, "X-Height": H,
                             "X-Format": 0, "X-YSize": len(y), "X-UVSize": len(uv),
                             "Content-Length": len(body)}.items():
                    self.send_header(k, str(v))
                self.end_headers()
                self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def tv():
    t = FakeTV()
    yield t
    t.close()


def make(tmp_path, policy_file, screens_cfg, key=KEY, shot_limit=30):
    gw = gateway.Gateway(policy_path=policy_file, db_path=tmp_path / "log.db", secrets=SECRETS,
                         names=catalog(), rate_limit=10_000, screens_cfg=screens_cfg,
                         screen_key=key, shot_limit=shot_limit)
    gw.people()
    return gw, start_server(gw)


@pytest.fixture
def shot(tmp_path, policy_file, tv):
    """A gateway whose living-room TV is the fake. Returns (gateway, port, fake tv)."""
    gw, port = make(tmp_path, policy_file, {"HES:LR:TV1": tv.url})
    return gw, port, tv


def post(port, person, body, frontend="web", secret=None):
    """(status, content-type, body bytes, headers) for POST /screenshot as `person`."""
    h = {"Content-Type": "application/json",
         "Authorization": f"Bearer {secret if secret is not None else SECRETS[frontend]}"}
    if person:
        h["X-Hestia-User"] = CLAIMS[person][frontend]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/screenshot", data=json.dumps(body).encode(),
                                 method="POST", headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.headers.get("Content-Type"), r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), e.read(), e.headers


def last_row(gw):
    owner = gw.person("web", CLAIMS["olive"]["web"])
    return gw.log.entries(owner, 1)[0]


# --- the conversion, on its own ------------------------------------------------------------------
def test_nv12_becomes_a_16_by_9_png_with_the_right_levels():
    from PIL import Image
    y, uv = nv12_frame()
    img = Image.open(io.BytesIO(screens.nv12_to_png(W, H, y, uv)))
    assert img.format == "PNG" and img.size == (960, 540)
    rgb = img.convert("RGB")
    left, right = tuple(rgb.getpixel((2, 270))), tuple(rgb.getpixel((957, 270)))  # type: ignore[arg-type]
    assert all(c <= 3 for c in left) and all(c >= 252 for c in right)   # 16..235 -> 0..255
    assert max(left) - min(left) <= 2                                   # neutral chroma stays grey


def test_config_parses_one_entry_per_tv():
    assert screens.parse_config(" HES:LR:TV1=http://a:18765 , junk,HES:RMB:TV1=http://b:1") == {
        "HES:LR:TV1": "http://a:18765", "HES:RMB:TV1": "http://b:1"}
    assert screens.parse_config("") == {}


# --- who may capture ---------------------------------------------------------------------------
@pytest.mark.parametrize("person,frontend", [("olive", "web"), ("rami", "mcp"), ("cora", "bot")])
def test_anyone_who_can_see_the_living_room_gets_a_fresh_png(shot, person, frontend):
    gw, port, tv = shot
    code, ctype, body, h = post(port, person, {"tv": "HES:LR:TV1"}, frontend)
    assert code == 200 and ctype == "image/png" and body[:8] == b"\x89PNG\r\n\x1a\n"
    assert abs(float(h["X-Taken-At"]) - time.time()) < 30
    row = last_row(gw)
    assert (row["person"], row["frontend"], row["pv"], row["verdict"]) == (
        person, frontend, "HES:LR:TV1:SCREEN", "captured")
    assert str(row["id"]) == h["X-Hestia-Log-Id"]
    assert tv.keys_seen[-1] == KEY                       # the gateway holds the key, not the caller


def test_every_call_is_a_new_capture(shot):
    _, port, tv = shot
    for _ in range(3):
        assert post(port, "olive", {"tv": "HES:LR:TV1"})[0] == 200
    assert tv.hits == 3


def test_nobody_unnamed_and_nothing_captured(shot):
    gw, port, tv = shot
    code, _, body, _ = post(port, "unknown", {"tv": "HES:LR:TV1"})
    assert code == 403 and "not in the policy" in json.loads(body)["error"]
    assert tv.hits == 0
    assert last_row(gw)["verdict"] == "refused"


def test_a_bad_frontend_secret_is_refused_before_anything(shot):
    _, port, tv = shot
    assert post(port, "olive", {"tv": "HES:LR:TV1"}, secret="wrong")[0] == 401
    assert tv.hits == 0


def test_a_tv_in_someone_elses_room_is_not_yours_to_see(tmp_path, policy_file, tv):
    gw, port = make(tmp_path, policy_file, {"HES:LR:TV1": tv.url, "HES:RMB:TV1": tv.url})
    code, _, body, _ = post(port, "rami", {"tv": "HES:RMB:TV1"})
    assert code == 403 and "not one of your areas" in json.loads(body)["error"]
    assert tv.hits == 0
    assert post(port, "olive", {"tv": "HES:RMB:TV1"})[0] == 200      # the room's owner may


@pytest.mark.parametrize("tv_arg,code", [("HES:LR:TV9", 404), ("HES:LR", 400), (7, 400), (None, 400)])
def test_unknown_or_malformed_tv(shot, tv_arg, code):
    _, port, tv = shot
    assert post(port, "olive", {"tv": tv_arg})[0] == code
    assert tv.hits == 0


def test_rate_limited_per_person(tmp_path, policy_file, tv):
    gw, port = make(tmp_path, policy_file, {"HES:LR:TV1": tv.url}, shot_limit=2)
    assert [post(port, "rami", {"tv": "HES:LR:TV1"}, "mcp")[0] for _ in range(3)] == [200, 200, 429]
    assert post(port, "cora", {"tv": "HES:LR:TV1"})[0] == 200        # someone else's budget
    assert tv.hits == 3


# --- the TV's side failing ------------------------------------------------------------------------
def test_tv_off_is_a_logged_503_not_a_hang(shot):
    gw, port, tv = shot
    tv.close()                                               # nothing listening any more
    t0 = time.monotonic()
    code, _, body, _ = post(port, "olive", {"tv": "HES:LR:TV1"})
    assert code == 503 and time.monotonic() - t0 < screens.FETCH_S + 2
    err = json.loads(body)["error"]
    assert "unreachable" in err and "127.0.0.1" not in err             # no address in the reply
    row = last_row(gw)
    assert row["verdict"] == "error" and row["pv"] == "HES:LR:TV1:SCREEN"


def test_a_wrong_key_is_an_error_not_a_picture(tmp_path, policy_file, tv):
    gw, port = make(tmp_path, policy_file, {"HES:LR:TV1": tv.url}, key="stale-key")
    code, _, body, _ = post(port, "olive", {"tv": "HES:LR:TV1"})
    assert code == 503 and "403" in json.loads(body)["error"]
    assert last_row(gw)["verdict"] == "error"


# --- the log, as each person sees it (R9) -------------------------------------------------------
def test_a_roommates_capture_shows_in_everyones_log(shot):
    gw, port, _ = shot
    assert post(port, "rami", {"tv": "HES:LR:TV1"}, "mcp")[0] == 200
    cora = gw.person("web", CLAIMS["cora"]["web"])
    rows = gw.log.entries(cora, 5)
    assert rows[0]["person"] == "rami" and rows[0]["verdict"] == "captured"


# --- the client the bots and the MCP use --------------------------------------------------------
def test_gateway_client_returns_png_or_the_reason(shot, monkeypatch):
    import sys
    from conftest import REPO
    sys.path.insert(0, str(REPO / "bots"))
    _, port, _ = shot
    monkeypatch.setenv("HESTIA_GATEWAY_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("HESTIA_GW_SECRET_MCP", SECRETS["mcp"])
    from gateway_client import GatewayClient
    gc = GatewayClient("mcp")
    png, meta = gc.screenshot(CLAIMS["rami"]["mcp"], "HES:LR:TV1")
    assert png[:4] == b"\x89PNG" and meta["id"]
    png, meta = gc.screenshot(CLAIMS["rami"]["mcp"], "HES:LR:TV9")
    assert png is None and meta["error"] == "no screen capture for this TV"
