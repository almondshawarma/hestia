#!/usr/bin/env python3
"""Hestia PV dashboard — a live view of every Channel Access PV, themed to match the Helios homepage.

A tiny stdlib HTTP server that polls the Hestia IOCs over Channel Access (caproto) and serves the
current values (+ alarm severity) as JSON; index.html polls that and renders them grouped by device.
Writes go through POST /api/put and ONLY to the allowlist in writable_names() (switches, the TV's
everyday controls, the LCD message). Point it at the IOCs with EPICS_CA_ADDR_LIST.

    EPICS_CA_ADDR_LIST=192.168.8.10 python pv_web.py     # serves on :8097

The PV list is imported from the IOC modules (ioc/*.py) so it stays DRY — one source of truth.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from caproto import ChannelType

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "ioc"))

PORT = int(os.environ.get("HESTIA_WEB_PORT", "8097"))
POLL_S = float(os.environ.get("HESTIA_WEB_POLL", "1.5"))
REBUILD_S = float(os.environ.get("HESTIA_WEB_REBUILD", "60"))  # no good read this long -> new Context

# --- who's asking (stopgap until the write gateway) ---------------------------------------------
# `tailscale serve` (HTTPS :9097 -> 127.0.0.1:8097) strips any client-sent Tailscale-User-* header and
# sets its own, so the header is trustworthy ONLY while this port is reachable through serve alone:
# publish it on 127.0.0.1, never 0.0.0.0 (deploy/docker-compose.yml). Owners see and control every
# area; anyone else (another login, a tagged device, a request with no identity) sees and controls
# only the shared areas. Rooms (RM*) are private. Fail closed: no owners configured -> nobody is one.
OWNERS = {s for s in re.split(r"[,\s]+", os.environ.get("HESTIA_WEB_OWNERS", "")) if s}
PRIVATE_AREA = re.compile(r"RM[0-9A-Z]+")           # HES:RMB:... = someone's bedroom


def viewer(headers) -> dict:
    """Who this request is from, as `tailscale serve` reports it, and what they may see."""
    login = (headers.get("Tailscale-User-Login") or "").strip()
    return {"login": login or None, "name": (headers.get("Tailscale-User-Name") or "").strip() or None,
            "owner": bool(login) and login in OWNERS}


def visible_to(who: dict, pv: str) -> bool:
    """Owners see everything; everyone else sees only the shared (non-room) areas."""
    if who["owner"]:
        return True
    parts = pv.split(":")
    return len(parts) > 1 and not PRIVATE_AREA.fullmatch(parts[1])


_cache: dict = {}
_pvs: dict = {}          # name -> caproto PV, shared from the poller so /api/put can write
_writable: set[str] = set()  # the ONLY PVs /api/put will touch (see writable_names)

STRING_MAX = 39        # a CA DBR_STRING holds 40 bytes including the terminator
STEP_MAX = 10          # largest |VOL:STEP| the web will send in one write
# The TV's everyday controls. Not VOL:VAL (absolute volume has no local path on the Samsung).
TV_WRITABLE = {"PWR:VAL", "MUTE:VAL", "VOL:STEP", "APP:VAL", "SRC:VAL", "KEY:VAL"}
# KEY:VAL from the web takes only the driver-neutral key names (drivers/tv/base.py GENERIC_KEYS),
# never raw vendor codes: Samsung's include KEY_FACTORY, the service menu. Kept as a copy so the
# web doesn't import driver code; the keypad in index.html sends a subset of these.
WEB_KEYS = {"power", "home", "back", "up", "down", "left", "right", "enter",
            "play", "pause", "stop", "menu", "exit"}
_CHAR_TYPES = (ChannelType.CHAR, ChannelType.TIME_CHAR)
_STRING_TYPES = (ChannelType.STRING, ChannelType.TIME_STRING)


def pv_names() -> list[str]:
    """The union of PVs served by the IOCs (imported so there's one source of truth)."""
    names: list[str] = []
    for mod in ("puck_ioc", "printer_ioc", "switch_ioc", "tv_ioc"):
        try:
            names += __import__(mod).pv_table()
        except Exception as exc:  # noqa: BLE001
            print(f"[web] could not list PVs from {mod}: {exc!r}", flush=True)
    return names


def writable_names(names: list[str]) -> set[str]:
    """Control allowlist for /api/put: the ONLY PVs anyone on the LAN/tailnet may write.

    This server has no login, so it can't apply bots/policy.yaml's per-role scopes; it can only
    decide by *kind* of PV. Real authorization is Channel Access access-security (deploy/*.acf).

    Candidates (the UI already knows how to draw each one):
      switches  HES:<A>:SW:<LOAD>:VAL                      toggle (servo; open-loop RBV)
      TV        HES:LR:TV1:{PWR,MUTE}:VAL                  toggle
                HES:LR:TV1:VOL:STEP                        − / + buttons (|step| <= STEP_MAX)
                HES:LR:TV1:{APP,SRC,KEY}:VAL               app / input pickers, remote keypad
                (VOL:VAL is absolute and has no local path on the Samsung, so no slider)
      LCD       HES:<A>:LCD<n>:MSG                         text box (a roommate's room, too)
      printer   HES:LR:PRINT1:*                            never: NOZ/BED heat things, CMD stops jobs

    Matched by kind, in any area and for any index, the way switches always were: a new TV or puck
    gets the same controls without an edit here. Anything not named below stays read-only, so a
    new device class is never writable until someone adds it on purpose.
    """
    def allowed(n: str) -> bool:
        p = n.split(":")                     # HES : <AREA> : <DEVICE><n> : <SIGNAL...>
        if len(p) < 4 or p[0] != "HES":
            return False
        dev, sig = p[2], ":".join(p[3:])
        if dev == "SW":                      # HES:<A>:SW:<LOAD>:VAL
            return len(p) == 5 and p[4] == "VAL"
        if re.fullmatch(r"TV\d+", dev):
            return sig in TV_WRITABLE
        if re.fullmatch(r"LCD\d+", dev):
            return sig == "MSG"
        return False                         # printer, sensors, anything new: read-only
    return {n for n in names if allowed(n)}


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


def _value(r):
    """A read response's value. CHAR waveforms (long strings like TV1:APPS) arrive as a uint8
    array; decode them to text, or the page would show a list of byte values."""
    if r.data_type in _CHAR_TYPES:
        return bytes(bytearray(r.data)).split(b"\x00", 1)[0].decode("utf-8", "ignore")
    return _scalar(r.data)


def _coerce(chan, value):
    """Turn a JSON value into what this PV's native type takes, refusing anything malformed.
    STRING PVs get [text] (caproto's threading client wants a list); numbers get an int."""
    if chan.channel.native_data_type in _STRING_TYPES:
        text = str(value if value is not None else "").strip()
        if len(text.encode("utf-8")) > STRING_MAX:
            raise ValueError(f"text longer than {STRING_MAX} bytes")
        if chan.name.endswith(":KEY:VAL") and text.lower() not in WEB_KEYS:
            raise ValueError(f"key {text!r} is not one of {', '.join(sorted(WEB_KEYS))}")
        return [text]
    n = int(value)
    if chan.name.endswith(":STEP") and abs(n) > STEP_MAX:
        raise ValueError(f"step larger than {STEP_MAX}")
    return n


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
                if not pv.connected:
                    # Don't block on a channel with no circuit: reads are sequential, so one IOC
                    # that's down (20 printer PVs x 1 s timeout) would delay every other readback by
                    # ~20 s. caproto reconnects it in the background; we just report it as down.
                    raise ConnectionError(name)
                # TIME read: same cost, and it carries the alarm severity, so the page can tell a
                # readback the device reported (0) from last-known (1) or "no idea" (3, INVALID).
                r = pv.read(data_type="time", timeout=1.0)
                last_ok = time.time()
                if name not in units:  # fetch EGU once
                    try:
                        units[name] = _decode(getattr(pv.read(data_type="control").metadata,
                                                      "units", "")) or ""
                    except Exception:  # noqa: BLE001
                        units[name] = ""
                _cache[name] = {"value": _value(r), "units": units.get(name, ""),
                                "severity": int(r.metadata.severity),
                                "connected": bool(pv.connected), "ts": time.time()}
            except Exception:  # noqa: BLE001
                prev = _cache.get(name, {})
                _cache[name] = {"value": prev.get("value"), "units": prev.get("units", ""),
                                "severity": 3, "connected": False, "ts": time.time()}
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
                who = viewer(self.headers)
                pvs = {n: v for n, v in list(_cache.items()) if visible_to(who, n)}
                body = json.dumps({"server_time": time.time(), "pvs": pvs,
                                   "writable": sorted(n for n in _writable if visible_to(who, n))},
                                  default=_jsonable).encode()
                self._send(body, "application/json")
            elif self.path.startswith("/api/whoami"):
                self._json(viewer(self.headers))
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
            who = viewer(self.headers)
            if pv not in _writable or not visible_to(who, pv):   # same answer either way: no leak
                self._json({"ok": False, "error": "PV not writable from web"}, 403)
                return
            chan = _pvs.get(pv)
            if chan is None:
                self._json({"ok": False, "error": "PV not connected"}, 503)
                return
            try:
                data = _coerce(chan, value)
            except (TypeError, ValueError) as exc:
                self._json({"ok": False, "error": f"bad value: {exc}"}, 400)
                return
            # A TV putter waits on the TV (~1-2 s) before it answers, so allow longer than a servo.
            chan.write(data, wait=True, timeout=5.0)
            shown = data[0] if isinstance(data, list) else data
            print(f"[web] PUT {pv} <- {shown!r} by {who['login'] or '(no identity)'}", flush=True)
            self._json({"ok": True, "pv": pv, "value": shown})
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
    print(f"[web] {len(names)} PVs ({len(_writable)} web-writable); {len(OWNERS)} owner login(s)"
          f"{'' if OWNERS else ' (HESTIA_WEB_OWNERS unset: everyone gets the shared-area view)'}; "
          f"serving :{PORT}; "
          f"EPICS_CA_ADDR_LIST={os.environ.get('EPICS_CA_ADDR_LIST', '(default)')}", flush=True)
    threading.Thread(target=poller, args=(names,), daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
