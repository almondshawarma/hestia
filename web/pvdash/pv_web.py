#!/usr/bin/env python3
"""Hestia PV dashboard — a live view of every Channel Access PV, themed to match the Helios homepage.

A tiny stdlib HTTP server that polls the Hestia IOCs over Channel Access (caproto) and serves the
current values as JSON; index.html polls that and renders them grouped by device. Reads only — control
stays in the IOCs / caput. Point it at the IOC with EPICS_CA_ADDR_LIST (e.g. 192.168.8.10 on the LAN).

    EPICS_CA_ADDR_LIST=192.168.8.10 python pv_web.py     # serves on :8097

The PV list is imported from the IOC modules (ioc/*.py) so it stays DRY — one source of truth.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "ioc"))

PORT = int(os.environ.get("HESTIA_WEB_PORT", "8097"))
POLL_S = float(os.environ.get("HESTIA_WEB_POLL", "1.5"))
REBUILD_S = float(os.environ.get("HESTIA_WEB_REBUILD", "60"))  # no good read this long -> new Context

_cache: dict = {}
_pvs: dict = {}          # name -> caproto PV, shared from the poller so /api/put can write
_writable: set[str] = set()  # the ONLY PVs /api/put will touch (switch setpoints)


def pv_names() -> list[str]:
    """The union of PVs served by the IOCs (imported so there's one source of truth)."""
    names: list[str] = []
    for mod in ("puck_ioc", "printer_ioc", "switch_ioc"):
        try:
            names += __import__(mod).pv_table()
        except Exception as exc:  # noqa: BLE001
            print(f"[web] could not list PVs from {mod}: {exc!r}", flush=True)
    return names


def writable_names(names: list[str]) -> set[str]:
    """Control allowlist for /api/put: switch-flipper setpoints only.

    Deliberately narrow — a switch toggle is safe to expose, but printer setpoints
    (NOZ:VAL, CMD:VAL, …) are NOT, so only ':SW:'…':VAL' PVs are writable from the web.
    Real authorization is Channel Access access-security (deploy/*.acf); keep this server
    on the trusted LAN/tailnet, it has no auth of its own.
    """
    return {n for n in names if ":SW:" in n and n.endswith(":VAL")}


def _jsonable(o):
    """Fallback for json.dumps — turn numpy scalars into native numbers, anything else to str."""
    if hasattr(o, "item"):
        try:
            return o.item()
        except Exception:  # noqa: BLE001
            pass
    return str(o)


def _decode(v):
    if isinstance(v, (bytes, bytearray)):
        return v.decode("latin-1", "ignore").rstrip("\x00")
    return v


def _scalar(v):
    """Flatten caproto's value (ndarray / DbrStringArray / bytes) into a JSON-friendly scalar."""
    v = _decode(v)
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if hasattr(v, "tolist"):                     # numpy ndarray
        v = v.tolist()
    # any caproto/py sequence (list, tuple, DbrStringArray, …) that isn't a str/bytes
    if hasattr(v, "__len__") and hasattr(v, "__getitem__"):
        seq = list(v)
        return _scalar(seq[0]) if len(seq) == 1 else [_scalar(x) for x in seq]
    return v


def _connect(names: list[str]):
    """A fresh caproto Context + its PV channels."""
    from caproto.threading.client import Context
    ctx = Context()
    return ctx, dict(zip(names, ctx.get_pvs(*names)))


def _search_alive(ctx) -> bool:
    """caproto's 'search' thread turns search replies into circuits — it's what reconnects a PV
    after a dropped circuit. An uncaught CaprotoTimeoutError (a circuit slow to open, e.g. while the
    host is stalled) kills it silently, and from then on every disconnect is permanent."""
    t = getattr(ctx, "_process_search_results_thread", None)   # private; absent -> assume fine
    return t is None or t.is_alive()


def poller(names: list[str]) -> None:
    """Keep CA channels open and refresh the value cache every POLL_S seconds.

    Self-heals: if caproto's search thread has died, or nothing has read OK for REBUILD_S, the
    Context is torn down and rebuilt — otherwise one bad night wedges the dashboard (and its
    switch toggles) until someone restarts the container.
    """
    global _pvs
    ctx, pvs = _connect(names)
    _pvs = pvs                          # share the connected channels with /api/put
    units: dict[str, str] = {}
    last_ok = time.time()
    while True:
        for name, pv in pvs.items():
            try:
                r = pv.read(timeout=1.0)
                last_ok = time.time()
                if name not in units:  # fetch EGU once
                    try:
                        units[name] = _decode(getattr(pv.read(data_type="control").metadata,
                                                      "units", "")) or ""
                    except Exception:  # noqa: BLE001
                        units[name] = ""
                _cache[name] = {"value": _scalar(r.data), "units": units.get(name, ""),
                                "connected": bool(pv.connected), "ts": time.time()}
            except Exception:  # noqa: BLE001
                prev = _cache.get(name, {})
                _cache[name] = {"value": prev.get("value"), "units": prev.get("units", ""),
                                "connected": False, "ts": time.time()}
        dead = not _search_alive(ctx)
        if dead or time.time() - last_ok > REBUILD_S:
            why = "search thread died" if dead else f"no PV read OK in {REBUILD_S:.0f}s"
            print(f"[web] CA client wedged ({why}); rebuilding the Context", flush=True)
            try:
                ctx.disconnect(wait=False)
            except Exception:  # noqa: BLE001 (a half-dead context may not close cleanly)
                pass
            ctx, pvs = _connect(names)
            _pvs = pvs
            last_ok = time.time()
        time.sleep(POLL_S)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def do_GET(self):
        try:
            if self.path.startswith("/api/pvs"):
                body = json.dumps({"server_time": time.time(), "pvs": _cache,
                                   "writable": sorted(_writable)},
                                  default=_jsonable).encode()
                self._send(body, "application/json")
            elif self.path in ("/", "/index.html"):
                self._send((HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
            else:
                self.send_error(404)
        except Exception as exc:  # noqa: BLE001 (report instead of dropping the connection)
            msg = f"pv_web error: {exc!r}".encode()
            try:
                self.send_response(500)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
            except Exception:  # noqa: BLE001
                pass

    def do_POST(self):
        """Control endpoint — writes a setpoint PV, but ONLY those in the _writable allowlist."""
        if self.path.rstrip("/") != "/api/put":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(length) or b"{}")
            pv, value = req.get("pv"), req.get("value")
            if pv not in _writable:
                self._json({"ok": False, "error": "PV not writable from web"}, 403)
                return
            chan = _pvs.get(pv)
            if chan is None:
                self._json({"ok": False, "error": "PV not connected"}, 503)
                return
            chan.write(int(value), wait=True, timeout=2.0)
            print(f"[web] PUT {pv} <- {int(value)}", flush=True)
            self._json({"ok": True, "pv": pv, "value": int(value)})
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": repr(exc)}, 500)

    def _json(self, obj: dict, code: int = 200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send(self, body: bytes, ctype: str):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    global _writable
    names = pv_names()
    _writable = writable_names(names)
    print(f"[web] {len(names)} PVs ({len(_writable)} web-writable); serving :{PORT}; "
          f"EPICS_CA_ADDR_LIST={os.environ.get('EPICS_CA_ADDR_LIST', '(default)')}", flush=True)
    threading.Thread(target=poller, args=(names,), daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
