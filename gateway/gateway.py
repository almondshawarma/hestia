#!/usr/bin/env python3
"""Hestia write gateway: the one path by which the web, the Discord bot and the MCP read and write
PVs. Each front-end authenticates its user its own way; the gateway applies ONE policy, paces the
hardware, waits for the readback, and records every attempt against the person who made it.

    front-end ──HTTP, loopback──▶ gateway ──Channel Access──▶ IOCs ──MQTT──▶ devices
      web  (tailscale serve login)    │ policy: bots/policy.yaml `people:` (access.py)
      bot  (Discord user id)          │ pacing: one FIFO lane per hardware class (pacing.py)
      mcp  (the person's own token)   │ log:    SQLite, every attempt (changelog.py)
      sched (a policy person's name)  │ scenes: scenes/scenes.yaml (scenes.py)
      alarms (itself; see access.py)  │

The approved design (tier 2) is docs/design/write-gateway.md; R-numbers below refer to its
requirements.

API (all JSON; every call but /health needs `Authorization: Bearer <front-end secret>`, and says
who the user is in `X-Hestia-User`: a tailscale login, a Discord id, or the person's MCP token):

    GET  /pvs[?names=a,b]   values the person may see + which of them they may write   (R4)
    GET  /whoami            the person the claim resolves to
    POST /write {pv,value}  -> verdict confirmed | unconfirmed | sent | refused | error  (R7)
    GET  /log[?limit=n]     changelog entries the person may see                       (R9)
    POST /snapshot {device} -> a picture of it now, logged: a TV's screen (PNG) or a device's own
                            camera (JPEG, the printer's)   (tv-screenshot.md, printer-jobs.md)
    POST /screenshot {tv}   -> the same for a TV only (the route the TV design baselined)
    GET  /scenes            scenes the person can see (docs/design/devices-and-scenes.md)
    POST /scene {name}      run one: every step an ordinary write as this person
                            -> verdict ok | partial | failed | refused, with each step's answer
    POST /print/prepare | submit | approve | reject | stop | ended, GET /print/jobs | cards | picture
                            print jobs (prints.py, printer-jobs.md); 404 unless HESTIA_PRINT=1
                            or, with the simulated printer, HESTIA_PRINT_SIM=1
    GET  /health            operational | partly | not, with reasons                   (R16)

    HESTIA_GW_SECRET_WEB=... HESTIA_GW_SECRET_BOT=... HESTIA_GW_SECRET_MCP=... \
    HESTIA_POLICY=bots/policy.yaml EPICS_CA_ADDR_LIST="127.0.0.1 ..." python gateway/gateway.py
"""
from __future__ import annotations

import hmac
import json
import os
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "ioc"))

from caproto import ChannelType  # noqa: E402

from access import (LIGHT_DEV, SERVICES, UNKNOWN, People, Person, PolicyError, coerce,  # noqa: E402
                    parts, verdict, visible, writable_kind)
from changelog import Changelog  # noqa: E402
from pacing import Lane, RateLimiter  # noqa: E402
import scenes  # noqa: E402
import prints  # noqa: E402
import cameras  # noqa: E402
import screens  # noqa: E402

PUT_TIMEOUT_S = 5.0       # a TV putter waits on the TV (~1-2 s) before it answers
RBV_POLL_S = 0.1
CA_STALE_S = 30.0         # no good CA read this long -> partly operational
QUEUE_STUCK_S = 30.0      # a lane's head item waiting this long -> partly operational
REBUILD_S = 60.0          # no good CA read this long -> rebuild the caproto Context
# How long each class of device gets to report back before the answer is `unconfirmed` (R7).
RBV_TIMEOUT_S = {"switch": 5.0, "tv": 8.0, "lcd": 5.0, "light": 3.0, "fan": 4.0,
                 "printer": 8.0}      # the IOC asks the printer for its state every 3 s

_CHAR_TYPES = (ChannelType.CHAR, ChannelType.TIME_CHAR)


# --- values ------------------------------------------------------------------------------------
def _jsonable(o):
    """json.dumps fallback: numpy scalars -> native numbers, anything else -> str."""
    if hasattr(o, "item"):
        try:
            return o.item()
        except Exception:  # noqa: BLE001
            pass
    return str(o)


def _decode(v):
    return v.decode("latin-1", "ignore").rstrip("\x00") if isinstance(v, (bytes, bytearray)) else v


def _scalar(v):
    """Flatten caproto's value (ndarray / DbrStringArray / bytes) into a JSON-friendly scalar."""
    v = _decode(v)
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if hasattr(v, "tolist"):
        v = v.tolist()
    if hasattr(v, "__len__") and hasattr(v, "__getitem__"):
        seq = list(v)
        return _scalar(seq[0]) if len(seq) == 1 else [_scalar(x) for x in seq]
    return v


def _value(r):
    """A read's value. CHAR waveforms (long strings like TV1:APPS) arrive as uint8 arrays."""
    if r.data_type in _CHAR_TYPES:
        return bytes(bytearray(r.data)).split(b"\x00", 1)[0].decode("utf-8", "ignore")
    return _scalar(r.data)


# --- readback: what counts as the device confirming a write (R7) -------------------------------
@dataclass(frozen=True)
class Readback:
    pv: str                                   # the PV that reports what the device did
    match: Callable[[object, object], bool]   # (readback, readback before the write) -> confirmed?
    timeout: float
    needs_before: bool = False


def _as_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def readback_for(pv: str, data) -> Readback | None:
    """The readback that confirms a write to `pv`, or None when the device reports nothing (then
    the answer is `sent`, never `confirmed`). A readback only ever comes from the device: an IOC
    echo of the command doesn't count (switch RBVs are the flipper's own MQTT echo)."""
    p = parts(pv)
    base, dev, sig = ":".join(p[:3]), p[2], ":".join(p[3:])
    want = data[0] if isinstance(data, list) else data
    if dev == "SW":
        return Readback(f"{base}:{p[3]}:RBV", lambda v, _b: _as_int(v) == want, RBV_TIMEOUT_S["switch"])
    if dev.startswith("TV"):
        t = RBV_TIMEOUT_S["tv"]
        if sig in ("PWR:VAL", "MUTE:VAL"):
            return Readback(f"{base}:{sig[:-4]}:RBV", lambda v, _b: _as_int(v) == want, t)
        if sig in ("SRC:VAL", "APP:VAL"):
            return Readback(f"{base}:{sig[:-4]}:RBV",
                            lambda v, _b: str(v).casefold() == str(want).casefold(), t)
        if sig == "VOL:STEP" and want:
            # a nudge has no target value: confirmed when the volume moves (at 0 or 100 it can't,
            # and the honest answer is then `unconfirmed`)
            return Readback(f"{base}:VOL:RBV", lambda v, b: v is not None and v != b, t, needs_before=True)
        return None                            # KEY:VAL (Samsung keys report nothing), VOL:STEP 0
    light, fan = LIGHT_DEV.fullmatch(dev), dev.startswith("FAN")
    if (light or fan) and sig.endswith(":VAL"):
        t = RBV_TIMEOUT_S["light" if light else "fan"]
        if sig == "MODE:VAL":
            return Readback(f"{base}:MODE:RBV", lambda v, _b: str(v).casefold() == str(want).casefold(), t)
        return Readback(f"{base}:{sig[:-4]}:RBV", lambda v, _b: _as_int(v) == want, t)
    if dev.startswith("PRINT") and sig == "LIGHT:VAL":
        return Readback(f"{base}:LIGHT:RBV", lambda v, _b: _as_int(v) == want, RBV_TIMEOUT_S["printer"])
    if dev.startswith("LCD"):
        return Readback(f"{base}:STAT",
                        lambda v, _b: str(v) == want or (want == "" and str(v) in ("", "IDLE")),
                        RBV_TIMEOUT_S["lcd"])
    return None


def pace_class(pv: str) -> str | None:
    p = parts(pv)
    if len(p) == 5 and p[2] == "SW" and p[4] == "VAL":
        return "switch"
    if len(p) >= 4 and p[2].startswith("TV") and ":".join(p[3:]) == "KEY:VAL":
        return "tv_key"
    if len(p) >= 4 and p[2].startswith("PRINT"):
        return "printer"
    return None


# --- the gateway -------------------------------------------------------------------------------
class Gateway:
    def __init__(self, *, policy_path: str | Path, db_path: str | Path, secrets: dict[str, str],
                 names: list[str], switch_gap_s: float = 3.0, tv_key_gap_s: float = 1.0, printer_gap_s: float = 2.0,
                 rate_limit: int = 20, rate_window_s: float = 60.0, poll_s: float = 1.0,
                 snapshot_dir: str | Path | None = None, snapshot_keep: int = 7,
                 screens_cfg: dict[str, str] | None = None, screen_key: str = "",
                 shot_limit: int = 30, scenes_path: str | Path | None = None,
                 cameras_cfg: dict[str, str] | None = None):
        self.names = sorted(set(names))
        self.catalog = set(self.names)
        self.secrets = {s: fe for fe, s in secrets.items() if s}     # secret -> front-end name
        self.log = Changelog(db_path)
        self.lanes = {"switch": Lane("switch", switch_gap_s), "tv_key": Lane("tv_key", tv_key_gap_s),
                      # quick requests put the CC2 in a cooldown (printer-jobs.md, P13)
                      "printer": Lane("printer", printer_gap_s)}
        self.limiter = RateLimiter(rate_limit, rate_window_s)
        self.poll_s = poll_s
        self._policy_path = Path(policy_path)
        self._policy_lock = threading.Lock()
        self._policy_mtime: object = object()      # never equal to a real mtime: load on first use
        self._people: People | None = None
        self.policy_error: str | None = None
        self.cache: dict[str, dict] = {}
        self.chans: dict = {}
        self.ca_last_ok = time.time()
        self.snapshot_dir = Path(snapshot_dir) if snapshot_dir else None
        self.snapshot_keep = snapshot_keep
        self.screens = dict(screens_cfg or {})      # "HES:LR:TV1" -> the TV's capture service URL
        self.screen_key = screen_key
        self.cameras = dict(cameras_cfg or {})      # "HES:LR:PRINT1" -> the device's MJPEG URL
        self.shot_limiter = RateLimiter(shot_limit, 60.0)   # apart from writes: a look isn't an actuation
        self.scenes = scenes.SceneBook(scenes_path, self.catalog)
        self.prints: prints.PrintDesk | None = None         # print jobs, where they're on

    # --- policy (re-read whenever the file changes; invalid -> every write refused, R10) ---
    def people(self) -> People | None:
        with self._policy_lock:
            try:
                mtime: object = self._policy_path.stat().st_mtime_ns
            except OSError:
                mtime = None
            if mtime != self._policy_mtime:
                self._policy_mtime = mtime
                try:
                    self._people, self.policy_error = People.load(self._policy_path), None
                    print(f"[gateway] policy loaded: {len(self._people.people)} people", flush=True)
                except PolicyError as exc:
                    self._people, self.policy_error = None, str(exc)
                    print(f"[gateway] POLICY INVALID, refusing every write: {exc}", flush=True)
            return self._people

    def person(self, frontend: str, claim: str | None, via: str | None = None) -> Person:
        people = self.people()
        return people.resolve(frontend, claim, via) if people else UNKNOWN   # bad policy: shared only

    # --- Channel Access: one client, polled for reads, used for writes -------------------------
    def start(self) -> "Gateway":
        self.people()
        threading.Thread(target=self._poller, name="ca-poller", daemon=True).start()
        if self.snapshot_dir:
            threading.Thread(target=self._snapshotter, name="log-snapshot", daemon=True).start()
        return self

    def _snapshotter(self) -> None:
        """Once a UTC day (checked hourly, and at start), a consistent copy of the changelog for the
        backup job to pick up. A failure is printed, not raised: backups don't gate control."""
        while True:
            today = self.snapshot_dir / time.strftime("gateway-%Y-%m-%d.db", time.gmtime())
            if not today.exists():
                try:
                    print(f"[gateway] log snapshot -> {self.log.snapshot(self.snapshot_dir, self.snapshot_keep)}",
                          flush=True)
                except Exception as exc:  # noqa: BLE001
                    print(f"[gateway] LOG SNAPSHOT FAILED: {exc!r}", flush=True)
            time.sleep(3600)

    def _connect(self):
        from caproto.threading.client import Context
        ctx = Context()
        return ctx, dict(zip(self.names, ctx.get_pvs(*self.names)))

    def _poller(self) -> None:
        """Keep every channel open and the value cache fresh. Self-heals: caproto's search thread
        can die silently (CaprotoTimeoutError while a circuit is slow), after which a dropped PV
        never comes back, so a dead thread or REBUILD_S without a good read rebuilds the Context."""
        ctx, self.chans = self._connect()
        units: dict[str, str] = {}
        while True:
            for name, chan in list(self.chans.items()):
                try:
                    if not chan.connected:
                        raise ConnectionError(name)   # don't block the sweep on a dead IOC
                    r = chan.read(data_type="time", timeout=1.0)
                    self.ca_last_ok = time.time()
                    if name not in units:
                        try:
                            units[name] = _decode(getattr(chan.read(data_type="control").metadata,
                                                          "units", "")) or ""
                        except Exception:  # noqa: BLE001
                            units[name] = ""
                    self.cache[name] = {"value": _value(r), "units": units.get(name, ""),
                                        "severity": int(r.metadata.severity),
                                        "connected": True, "ts": time.time()}
                except Exception:  # noqa: BLE001
                    prev = self.cache.get(name, {})
                    self.cache[name] = {"value": prev.get("value"), "units": prev.get("units", ""),
                                        "severity": 3, "connected": False, "ts": time.time()}
            t = getattr(ctx, "_process_search_results_thread", None)   # private; absent -> fine
            dead = t is not None and not t.is_alive()
            if dead or time.time() - self.ca_last_ok > REBUILD_S:
                print(f"[gateway] CA client wedged ({'search thread died' if dead else 'no good read'})"
                      "; rebuilding the Context", flush=True)
                try:
                    ctx.disconnect(wait=False)
                except Exception:  # noqa: BLE001
                    pass
                ctx, self.chans = self._connect()
                self.ca_last_ok = time.time()
            time.sleep(self.poll_s)

    def _read_now(self, pv: str):
        """A fresh read (value, severity, ts) of one PV, or (None, 3, None) if it can't be read."""
        chan = self.chans.get(pv)
        if chan is None or not chan.connected:
            return None, 3, None
        try:
            r = chan.read(data_type="time", timeout=1.0)
            return _value(r), int(r.metadata.severity), float(r.metadata.timestamp)
        except Exception:  # noqa: BLE001
            return None, 3, None

    # --- reads (R4) ----------------------------------------------------------------------------
    def view(self, person: Person, only: set[str] | None = None) -> dict:
        pvs = {n: v for n, v in list(self.cache.items())
               if visible(person, n) and (only is None or n in only)}
        return {"server_time": time.time(), "pvs": pvs,
                "writable": sorted(n for n in self.names if writable_kind(n) and visible(person, n)
                                   and (only is None or n in only)),
                "person": person.name, "owner": person.owner,
                # devices this person may take a picture of (only a named person may: R9's log row)
                "snapshots": [] if person is UNKNOWN else sorted(
                    d for d in {*self.screens, *self.cameras} if visible(person, f"{d}:CAM")
                    and (only is None or any(n.startswith(d + ":") for n in only)))}

    # --- writes (R1, R3, R5-R8, R10, R14) -------------------------------------------------------
    def write(self, frontend: str, claim: str | None, pv, value,
              via: str | None = None, label: str | None = None) -> tuple[int, dict]:
        """`label` is what the changelog records as the front-end (a scene step: "bot:scene:movie");
        the person is always resolved from the real front-end and claim."""
        people = self.people()
        person = people.resolve(frontend, claim, via) if people else UNKNOWN
        logged_as = label or frontend

        def answer(code: int, verdict_: str, reason: str = "", row: int | None = None, **extra):
            ok = verdict_ in ("confirmed", "sent")
            return code, {"ok": ok, "verdict": verdict_, "pv": pv, "value": value,
                          "error": None if ok else reason, "id": row, **extra}

        def refuse(reason: str, code: int = 403, verdict_: str = "refused"):
            try:
                row = self.log.record(person, logged_as, str(pv), value, verdict_, reason)
            except sqlite3.Error:
                row = None
            return answer(code, verdict_, reason, row)

        if people is None:
            return refuse(f"control unavailable: policy invalid ({self.policy_error})", 503)
        if frontend in SERVICES:
            return refuse(f"{frontend} may only take pictures")
        if not isinstance(pv, str) or pv not in self.catalog:
            return refuse("unknown PV", 404)
        allowed, why = verdict(person, pv)
        if not allowed:
            return refuse(why)
        try:
            data = coerce(pv, value)
        except ValueError as exc:
            return refuse(f"bad value: {exc}", 400)
        if not self.limiter.allow(person.name, time.monotonic()):
            return refuse(f"rate limit: over {self.limiter.limit} writes in "
                          f"{self.limiter.window_s:g} s", 429)
        chan = self.chans.get(pv)
        if chan is None or not chan.connected:
            return refuse("device offline", 503, "error")
        try:
            row = self.log.begin(person, logged_as, pv, value)   # no log, no action
        except sqlite3.Error as exc:
            return answer(503, "refused", f"log unavailable, so no action ({exc})")

        rb = readback_for(pv, data)
        before = self._read_now(rb.pv)[0] if rb and rb.needs_before else None
        t0 = time.monotonic()
        lane = self.lanes.get(pace_class(pv) or "")

        def put():
            chan.write(data, wait=True, timeout=PUT_TIMEOUT_S)
            return time.monotonic()

        try:
            if lane is None:
                put_at = put()
            else:
                budget = (lane.depth() + 2) * (lane.gap_s + PUT_TIMEOUT_S)
                put_at = lane.submit(put).result(timeout=budget)
        except Exception as exc:  # noqa: BLE001
            self.log.finish(row, "error", f"put failed: {exc!r}")
            return answer(502, "error", f"put failed: {exc!r}", row)
        put_s = round(put_at - t0, 3)

        if rb is None:
            self.log.finish(row, "sent")
            return answer(200, "sent", "", row, put_s=put_s)
        deadline = time.monotonic() + rb.timeout
        rbv, sev, ts = None, 3, None
        while True:
            rbv, sev, ts = self._read_now(rb.pv)
            if sev < 3 and rb.match(rbv, before):      # INVALID is "no idea", never a confirmation
                self.log.finish(row, "confirmed", "", rbv, sev, ts)
                return answer(200, "confirmed", "", row, rbv=rbv, severity=sev, put_s=put_s)
            if time.monotonic() >= deadline:
                break
            time.sleep(RBV_POLL_S)
        reason = f"{rb.pv} didn't confirm within {rb.timeout:g} s"
        self.log.finish(row, "unconfirmed", reason, rbv, sev, ts)
        return answer(200, "unconfirmed", reason, row, rbv=rbv, severity=sev, put_s=put_s)

    # --- scenes (docs/design/devices-and-scenes.md) -------------------------------------------
    def scene_list(self, person: Person) -> dict:
        book, error = self.scenes.load()
        return {"scenes": [sc.summary() for sc in book.values() if sc.visible_to(person)],
                "error": error}

    def run_scene(self, frontend: str, claim: str | None, name,
                  via: str | None = None) -> tuple[int, dict]:
        """Run a scene as the person who asked: every step is an ordinary write (policy, pacing,
        readback, log). All steps are checked before any runs (D7); a step that fails doesn't stop
        the others, and the answer names it (D6)."""
        person = self.person(frontend, claim, via)
        book, error = self.scenes.load()

        def refuse(reason: str, code: int = 403):
            return code, {"ok": False, "verdict": "refused", "scene": name, "error": reason,
                          "steps": []}

        if frontend in SERVICES:
            return refuse(f"{frontend} may only take pictures")
        if error:
            return refuse(f"scenes unavailable: {error}", 503)
        scene = book.get(name) if isinstance(name, str) else None
        if scene is None or not scene.visible_to(person):     # never confirm a hidden scene exists
            return refuse("no such scene", 404)
        for step in scene.writes():
            allowed, why = verdict(person, step.pv)
            if not allowed:
                return refuse(f"{step.pv}: {why}")
        t0 = time.monotonic()
        answers = scenes.run(scene, lambda st: self.write(
            frontend, claim, st.pv, st.value, via, label=f"{frontend}:scene:{scene.name}")[1])
        result = scenes.outcome(answers)
        return 200, {"ok": result == "ok", "verdict": result, "scene": scene.name,
                     "steps": answers, "elapsed_s": round(time.monotonic() - t0, 2),
                     "error": None if result == "ok" else "; ".join(
                         f"{a['pv']}: {a.get('error') or a['verdict']}" for a in answers
                         if a["verdict"] not in scenes.DONE)}

    # --- pictures: a TV's screen (docs/design/tv-screenshot.md) or a device's camera -----------
    def screenshot(self, frontend: str, claim: str | None, tv,
                   via: str | None = None, capture=screens.capture) -> tuple[int, dict | bytes, dict]:
        """POST /screenshot {tv}: a TV only, answered exactly as the TV design baselined it."""
        return self.snapshot(frontend, claim, tv, via=via, capture=capture, tv_only=True)

    def snapshot(self, frontend: str, claim: str | None, device, via: str | None = None,
                 capture=screens.capture, grab=cameras.capture,
                 tv_only: bool = False) -> tuple[int, dict | bytes, dict]:
        """(HTTP code, image bytes or a JSON error, extra headers incl. Content-Type). Anyone who
        can see the device's area may look (Aman, 2026-12-05 for the TV; the printer's camera sees
        only inside its enclosure), but only as a named person: every picture is one changelog row
        under their name (`<device>:SCREEN` or `:CAM`), visible by the same rule as any other
        entry. Never cached or stored."""
        people = self.people()
        person = people.resolve(frontend, claim, via) if people else UNKNOWN
        is_screen = isinstance(device, str) and device in self.screens
        pv = f"{device}:{'SCREEN' if is_screen or tv_only else 'CAM'}" if isinstance(device, str) else "?"
        field = "tv" if tv_only else "device"

        def refuse(reason: str, code: int = 403, verdict_: str = "refused"):
            try:
                row = self.log.record(person, frontend, pv, None, verdict_, reason)
            except sqlite3.Error:
                row = None
            return code, {"ok": False, "verdict": verdict_, field: device, "error": reason, "id": row}, {}

        if people is None:
            return refuse(f"control unavailable: policy invalid ({self.policy_error})", 503)
        if person is UNKNOWN:            # before anything that says which devices have a picture
            return refuse("pictures are logged under a name: you're not in the policy")
        if not isinstance(device, str) or len(parts(device)) != 3:
            return refuse(f"{field} must be a device prefix like "
                          f"{'HES:LR:TV1' if tv_only else 'HES:LR:PRINT1'}", 400)
        if not visible(person, pv):
            return refuse(f"{parts(device)[1]} is not one of your areas")
        if not is_screen and (tv_only or device not in self.cameras):
            return refuse("no screen capture for this TV" if tv_only
                          else "no camera or screen capture for this device", 404)
        if not self.shot_limiter.allow(person.name, time.monotonic()):
            return refuse(f"rate limit: over {self.shot_limiter.limit} pictures a minute", 429)
        return self.take_picture(person, frontend, device, field=field, capture=capture, grab=grab)

    def take_picture(self, person: Person, frontend: str, device: str, value=None, field: str = "device",
                     capture=screens.capture, grab=cameras.capture) -> tuple[int, dict | bytes, dict]:
        """snapshot() once it's allowed; same answer, same log row. The print desk calls it directly
        for the pictures nobody asked for just then (P17), so it checks nothing about `person`."""
        is_screen = device in self.screens
        pv = f"{device}:{'SCREEN' if is_screen else 'CAM'}"
        if not is_screen and device not in self.cameras:
            return 404, {"ok": False, "verdict": "refused", field: device,
                         "error": "no camera or screen capture for this device"}, {}
        try:
            row = self.log.begin(person, frontend, pv, value)    # no log, no picture
        except sqlite3.Error as exc:
            return 503, {"ok": False, "verdict": "refused", "error": f"log unavailable ({exc})"}, {}
        try:
            if is_screen:
                img, taken = capture(self.screens[device], self.screen_key)
                ctype = "image/png"
            else:
                img, taken = grab(self.cameras[device])
                ctype = "image/jpeg"
        except (screens.ScreenUnavailable, cameras.CameraUnavailable) as exc:
            self.log.finish(row, "error", str(exc))
            return 503, {"ok": False, "verdict": "error", field: device, "error": str(exc), "id": row}, {}
        except Exception as exc:  # noqa: BLE001
            self.log.finish(row, "error", f"capture failed: {exc!r}")
            return 502, {"ok": False, "verdict": "error", field: device,
                         "error": f"capture failed: {exc!r}", "id": row}, {}
        self.log.finish(row, "captured")
        return 200, img, {"Content-Type": ctype, "X-Taken-At": f"{taken:.3f}",
                          "X-Hestia-Log-Id": str(row)}

    # --- self-status (R16) ----------------------------------------------------------------------
    def health(self) -> dict:
        down, degraded = [], []
        if self.people() is None:
            down.append(f"policy invalid: {self.policy_error}")
        ok, why = self.log.healthy()
        if not ok:
            down.append(why)
        stale = time.time() - self.ca_last_ok
        if stale > CA_STALE_S:
            degraded.append(f"Channel Access: no good read in {stale:.0f} s")
        for name, lane in self.lanes.items():
            if lane.head_age() > QUEUE_STUCK_S:
                degraded.append(f"{name} queue stuck for {lane.head_age():.0f} s")
        status = "not" if down else "partly" if degraded else "operational"
        return {"status": status, "reasons": down + degraded, "ts": time.time()}


# --- HTTP --------------------------------------------------------------------------------------
MAX_BODY = 4096
MAX_MODEL_BODY = prints.MAX_MODEL * 4 // 3 + 4096      # /print/prepare carries a model, in base64
VIA = "X-Hestia-Tailscale"     # the remote MCP's second factor: the login `serve` reported (M1)


def make_handler(gw: Gateway):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _frontend(self) -> str | None:
            auth = self.headers.get("Authorization", "")
            token = auth[7:].strip() if auth.startswith("Bearer ") else ""
            for secret, fe in gw.secrets.items():   # compare_digest: no timing hint about secrets
                if token and hmac.compare_digest(token.encode(), secret.encode()):
                    return fe
            return None

        def _json(self, obj, code: int = 200):
            body = json.dumps(obj, default=_jsonable).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            q = parse_qs(url.query)
            if url.path == "/health":
                return self._json(gw.health())
            fe = self._frontend()
            if fe is None:
                return self._json({"ok": False, "error": "bad front-end credential"}, 401)
            person = gw.person(fe, self.headers.get("X-Hestia-User"), self.headers.get(VIA))
            if url.path == "/pvs":
                only = {n for n in ",".join(q.get("names", [])).split(",") if n} or None
                return self._json(gw.view(person, only))
            if url.path == "/whoami":
                return self._json({"person": person.name, "owner": person.owner,
                                   "rooms": sorted(person.rooms), "known": person is not UNKNOWN})
            if url.path == "/scenes":
                return self._json(gw.scene_list(person))
            if url.path.startswith("/print/") and gw.prints:
                code, body = prints.handle_get(gw.prints, fe, person, url.path[7:], q)
                if isinstance(body, bytes):
                    return self._image(body, {"Content-Type": "image/jpeg"})
                return self._json(body, code)
            if url.path == "/log":
                try:
                    limit = max(1, min(1000, int(q.get("limit", ["100"])[0])))
                except ValueError:
                    limit = 100
                return self._json({"entries": gw.log.entries(person, limit)})
            return self._json({"ok": False, "error": "not found"}, 404)

        def _image(self, img: bytes, headers: dict):
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(img)))
            for k, v in headers.items():                  # Content-Type, X-Taken-At, X-Hestia-Log-Id
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(img)

        def do_POST(self):
            path = urlparse(self.path).path
            printing = gw.prints is not None and path in [f"/print/{p}" for p in prints.POSTS]
            if not printing and path not in ("/write", "/screenshot", "/snapshot", "/scene"):
                # read what they sent first: closing on unread data resets the connection, and the
                # caller sees "gateway down" instead of this answer
                length = self.headers.get("Content-Length", "0")
                self.rfile.read(min(int(length) if length.isdigit() else 0, MAX_BODY))
                return self._json({"ok": False, "error": "not found"}, 404)
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if n > (MAX_MODEL_BODY if path == "/print/prepare" else MAX_BODY):
                    return self._json({"ok": False, "error": "request too large"}, 413)
                req = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(req, dict):
                    raise ValueError("expected a JSON object")
            except ValueError as exc:
                return self._json({"ok": False, "error": f"bad request: {exc}"}, 400)
            fe = self._frontend()
            if path in ("/screenshot", "/snapshot"):
                if fe is None:
                    return self._json({"ok": False, "verdict": "refused",
                                       "error": "bad front-end credential"}, 401)
                user, via = self.headers.get("X-Hestia-User"), self.headers.get(VIA)
                device = req.get("tv") if path == "/screenshot" else req.get("device")
                try:
                    code, body, extra = (gw.screenshot(fe, user, device, via=via) if path == "/screenshot"
                                         else gw.snapshot(fe, user, device, via=via))
                except Exception as exc:  # noqa: BLE001
                    code, body, extra = 500, {"ok": False, "verdict": "error", "error": repr(exc)}, {}
                who = gw.person(fe, user, via).name
                print(f"[gateway] {fe} {who}: {path[1:]} {device}: "
                      f"{'captured' if code == 200 else body.get('error')}", flush=True)
                return self._image(body, extra) if code == 200 else self._json(body, code)
            if path == "/scene":
                if fe is None:
                    return self._json({"ok": False, "verdict": "refused",
                                       "error": "bad front-end credential"}, 401)
                user, via = self.headers.get("X-Hestia-User"), self.headers.get(VIA)
                try:
                    code, body = gw.run_scene(fe, user, req.get("name"), via=via)
                except Exception as exc:  # noqa: BLE001
                    code, body = 500, {"ok": False, "verdict": "error", "error": repr(exc)}
                print(f"[gateway] {fe} {gw.person(fe, user, via).name}: scene {req.get('name')!r}: "
                      f"{body.get('verdict')} {body.get('error') or ''}", flush=True)
                return self._json(body, code)
            if printing:
                if fe is None:
                    return self._json({"ok": False, "verdict": "refused",
                                       "error": "bad front-end credential"}, 401)
                user, via = self.headers.get("X-Hestia-User"), self.headers.get(VIA)
                try:
                    code, body = getattr(gw.prints, path[7:])(fe, user, req, via=via)
                except Exception as exc:  # noqa: BLE001
                    code, body = 500, {"ok": False, "verdict": "error", "error": repr(exc)}
                print(f"[gateway] {fe} {gw.person(fe, user, via).name}: {path[1:]} {body.get('job')}: "
                      f"{body.get('verdict')} {body.get('error') or ''}", flush=True)
                return self._json(body, code)
            pv, value = req.get("pv"), req.get("value")
            if fe is None:                       # R12b: refused AND recorded
                try:
                    gw.log.record(UNKNOWN, "?", str(pv), value, "refused", "bad front-end credential")
                except sqlite3.Error:
                    pass
                return self._json({"ok": False, "verdict": "refused",
                                   "error": "bad front-end credential"}, 401)
            try:
                code, body = gw.write(fe, self.headers.get("X-Hestia-User"), pv, value,
                                      via=self.headers.get(VIA))
            except Exception as exc:  # noqa: BLE001 (report, don't drop the connection)
                code, body = 500, {"ok": False, "verdict": "error", "error": repr(exc)}
            shown = body.get("rbv", "")
            who = gw.person(fe, self.headers.get("X-Hestia-User"), self.headers.get(VIA)).name
            print(f"[gateway] {fe} {who}: "
                  f"{pv} <- {value!r}: {body.get('verdict')} {shown!r} {body.get('error') or ''}",
                  flush=True)
            return self._json(body, code)

    return Handler


def serve(gw: Gateway, bind: str, port: int) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((bind, port), make_handler(gw))
    srv.daemon_threads = True
    return srv


# Every IOC the house runs. "Every PV" means these modules' pv_table()s: Channel Access can't list
# a server's PVs, so a new IOC is invisible to the gateway (and the watcher) until it's added here.
IOC_MODULES = ("puck_ioc", "printer_ioc", "switch_ioc", "tv_ioc", "light_ioc", "fan_ioc")


def pv_names() -> list[str]:
    """Every PV the IOCs serve (imported from the IOC modules: one source of truth)."""
    names: list[str] = []
    for mod in IOC_MODULES:
        try:
            names += __import__(mod).pv_table()
        except Exception as exc:  # noqa: BLE001
            print(f"[gateway] could not list PVs from {mod}: {exc!r}", flush=True)
    return names


def main() -> None:
    env = os.environ.get
    secrets = {fe: env(f"HESTIA_GW_SECRET_{fe.upper()}", "") for fe in ("web", "bot", "mcp", "sched", "alarms")}
    db_path = Path(env("HESTIA_GW_DB", str(HERE / "gateway.db")))
    gw = Gateway(
        policy_path=env("HESTIA_POLICY", str(REPO / "bots" / "policy.yaml")),
        db_path=db_path,
        secrets=secrets, names=pv_names(),
        switch_gap_s=float(env("HESTIA_SWITCH_GAP_S", "3.0")),
        # PLACEHOLDER until the key-timing experiment sets it (see the design's "Experiment").
        tv_key_gap_s=float(env("HESTIA_TV_KEY_GAP_S", "1.0")),
        rate_limit=int(env("HESTIA_RATE_LIMIT", "20")),
        # daily consistent copies of the log, next to it, for the backup job (empty: off)
        snapshot_dir=env("HESTIA_GW_SNAPSHOTS", str(db_path.parent / "snapshots")) or None,
        snapshot_keep=int(env("HESTIA_GW_SNAPSHOT_KEEP", "7")),
        # TV screenshots: "HES:LR:TV1=http://<tv>:18765"; the key the capture service was built with
        screens_cfg=screens.parse_config(env("HESTIA_SCREENS", "")),
        screen_key=env("HESTIA_SCREEN_KEY", ""),
        # device cameras: "HES:LR:PRINT1=http://<printer>:8080/" (MJPEG, no key on the printer's)
        cameras_cfg=cameras.parse_config(env("HESTIA_CAMERAS", "")),
        # scenes and schedules: private (schedules show routines), gitignored; see scenes.example.yaml
        scenes_path=env("HESTIA_SCENES", str(REPO / "scenes" / "scenes.yaml")),
    ).start()
    gw.prints = prints.from_env(gw, env)
    bind, port = env("HESTIA_GW_BIND", "127.0.0.1"), int(env("HESTIA_GW_PORT", "8098"))
    missing = [fe for fe, s in secrets.items() if not s]
    print(f"[gateway] {len(gw.names)} PVs; serving {bind}:{port}; front-ends "
          f"{sorted(gw.secrets.values()) or 'NONE'}"
          f"{f' (no secret for {missing}: they get 401)' if missing else ''}; "
          f"screens {sorted(gw.screens) or 'none'}; cameras {sorted(gw.cameras) or 'none'}; "
          f"{f'PRINT JOBS ON ({type(gw.prints.slicer).__name__}); ' if gw.prints else ''}"
          f"EPICS_CA_ADDR_LIST={env('EPICS_CA_ADDR_LIST', '(default)')}", flush=True)
    serve(gw, bind, port).serve_forever()


if __name__ == "__main__":
    main()
