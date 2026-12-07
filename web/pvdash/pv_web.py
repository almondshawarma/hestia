#!/usr/bin/env python3
"""Hestia PV dashboard: a live view of the apartment's PVs, themed to match the Helios homepage.

A thin front-end for the write gateway (gateway/gateway.py). The gateway decides what this person
may see and write, paces the hardware, waits for the readback and logs every command. This server
only says who the person is and keeps the page working when the gateway is down:

  * who: `tailscale serve` (HTTPS :9097 -> 127.0.0.1:8097) strips any client-sent
    Tailscale-User-* header and sets its own, so the login is trustworthy ONLY while this port is
    reachable through serve alone. Publish it on 127.0.0.1, never 0.0.0.0. The gateway accepts the
    claim only with this front-end's secret (HESTIA_GW_SECRET_WEB).
  * gateway down: the page keeps the last snapshot this person was shown (values stop moving and
    are marked stale), and every write answers "control unavailable" within 2 s (design R11).

    HESTIA_GATEWAY_URL=http://127.0.0.1:8098 HESTIA_GW_SECRET_WEB=... python pv_web.py   # :8097

This process holds no Channel Access client: no CA write of its own (design R1).
"""
from __future__ import annotations

import http.client
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
PORT = int(os.environ.get("HESTIA_WEB_PORT", "8097"))
GATEWAY = urlparse(os.environ.get("HESTIA_GATEWAY_URL", "http://127.0.0.1:8098"))
SECRET = os.environ.get("HESTIA_GW_SECRET_WEB", "")
# Gateway down must be visible within 2 s (R11). Windows takes ~2 s to report a refused loopback
# connection (it retries the SYN), so give up on connecting a little sooner than the budget.
CONNECT_S = 1.5
ANSWER_S = 90.0        # a switch write can wait out a queue of others, 3 s apart, plus its readback
SHOT_S = 15.0          # a picture takes ~0.2 s; the gateway gives up on a dead device in 5

_snapshots: dict[str, dict] = {}       # login -> the last /pvs answer that person was shown
_snap_lock = threading.Lock()


class GatewayDown(Exception):
    pass


def gateway(method: str, path: str, login: str | None, body: dict | None = None) -> tuple[int, dict]:
    """One call to the gateway. Raises GatewayDown if it can't be reached in CONNECT_S."""
    conn = http.client.HTTPConnection(GATEWAY.hostname or "127.0.0.1", GATEWAY.port or 80,
                                      timeout=CONNECT_S)
    try:
        try:
            conn.connect()
        except OSError as exc:
            raise GatewayDown(str(exc)) from None
        conn.sock.settimeout(ANSWER_S)
        headers = {"Authorization": f"Bearer {SECRET}", "Content-Type": "application/json"}
        if login:
            headers["X-Hestia-User"] = login
        conn.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
        r = conn.getresponse()
        return r.status, json.loads(r.read() or b"{}")
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise GatewayDown(str(exc)) from None
    finally:
        conn.close()


def gateway_picture(login: str | None, device) -> tuple[int, str, bytes, dict]:
    """POST /snapshot: (status, content type, body, the X- headers to pass on). The body is the
    image, or the gateway's JSON reason. Raises GatewayDown."""
    conn = http.client.HTTPConnection(GATEWAY.hostname or "127.0.0.1", GATEWAY.port or 80,
                                      timeout=CONNECT_S)
    try:
        try:
            conn.connect()
        except OSError as exc:
            raise GatewayDown(str(exc)) from None
        conn.sock.settimeout(SHOT_S)
        headers = {"Authorization": f"Bearer {SECRET}", "Content-Type": "application/json"}
        if login:
            headers["X-Hestia-User"] = login
        conn.request("POST", "/snapshot", body=json.dumps({"device": device}), headers=headers)
        r = conn.getresponse()
        extra = {k: r.getheader(k) for k in ("X-Taken-At", "X-Hestia-Log-Id") if r.getheader(k)}
        return r.status, r.getheader("Content-Type") or "application/json", r.read(), extra
    except (OSError, http.client.HTTPException) as exc:
        raise GatewayDown(str(exc)) from None
    finally:
        conn.close()


def login_of(headers) -> str | None:
    return (headers.get("Tailscale-User-Login") or "").strip() or None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def do_GET(self):
        login = login_of(self.headers)
        path = urlparse(self.path).path
        try:
            if path == "/api/pvs":
                return self._pvs(login)
            if path == "/api/whoami":
                name = (self.headers.get("Tailscale-User-Name") or "").strip() or None
                try:
                    _, who = gateway("GET", "/whoami", login)
                except GatewayDown:
                    who = {}
                return self._json({"login": login, "name": name, "owner": bool(who.get("owner")),
                                   "person": who.get("person"), "rooms": who.get("rooms") or []})
            if path == "/api/log":
                try:
                    code, body = gateway("GET", "/log?limit=50", login)
                except GatewayDown:
                    code, body = 503, {"entries": [], "error": "control unavailable"}
                return self._json(body, code)
            if path in ("/", "/index.html"):
                return self._send((HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
            self.send_error(404)
        except Exception as exc:  # noqa: BLE001 (report instead of dropping the connection)
            self._json({"ok": False, "error": f"pv_web error: {exc!r}"}, 500)

    def _pvs(self, login: str | None):
        key = login or ""
        try:
            code, body = gateway("GET", "/pvs", login)
            if code != 200:
                raise GatewayDown(body.get("error") or f"HTTP {code}")
            body["control"] = "ok"
            with _snap_lock:
                _snapshots[key] = body
        except GatewayDown:
            with _snap_lock:
                last = _snapshots.get(key)
            # Last snapshot, values as they were (the page marks them stale by their age); no
            # snapshot for this person yet -> nothing, rather than someone else's view.
            body = dict(last) if last else {"server_time": time.time(), "pvs": {}, "writable": []}
            body["control"] = "unavailable"
        return self._json(body)

    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/")
        if path not in ("/api/put", "/api/snapshot"):
            return self.send_error(404)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(min(n, 4096)) or b"{}")
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            return self._json({"ok": False, "error": "bad request"}, 400)
        if path == "/api/snapshot":
            try:
                code, ctype, body, extra = gateway_picture(login_of(self.headers), req.get("device"))
            except GatewayDown:
                return self._json({"ok": False, "verdict": "error", "error": "control unavailable"}, 503)
            return self._send(body, ctype, code, extra)
        try:
            code, body = gateway("POST", "/write", login_of(self.headers),
                                 {"pv": req.get("pv"), "value": req.get("value")})
        except GatewayDown:
            return self._json({"ok": False, "verdict": "error", "error": "control unavailable"}, 503)
        return self._json(body, code)

    def _json(self, obj, code: int = 200):
        self._send(json.dumps(obj).encode(), "application/json", code)

    def _send(self, body: bytes, ctype: str, code: int = 200, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    print(f"[web] serving :{PORT}; gateway {GATEWAY.geturl()}"
          f"{'' if SECRET else ' (HESTIA_GW_SECRET_WEB unset: the gateway will refuse us)'}", flush=True)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    srv.serve_forever()


if __name__ == "__main__":
    main()
