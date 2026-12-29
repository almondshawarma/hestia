"""Print jobs: prepare, submit, a resident approves, the printer starts (docs/design/printer-jobs.md).

Off unless it's switched on: HESTIA_PRINT=1 for the real printer, which also needs the real slicer
(HESTIA_SLICER_DIR), or HESTIA_PRINT_SIM=1 for the simulated one. The printer IOC has switches of its own
for starting and stopping (printer_ioc.py), so neither side can start a print by itself.

    prepare   model + preset -> G-code in the spool, a bed picture, an estimate     (any resident)
    submit    ask for approval, with the asker's recommendation -> Discord card     (any resident)
    approve   a resident taps the card; everything is checked again; the IOC starts it; the
              printer's own readbacks confirm it                       (the Discord bot only: P1)
    stop      a resident stops the print with this task id, whoever started it
                                                                      (the Discord bot only: P14)
    watch     a picture after the first layer, at 10 % and at 50 %, for the bot to post with Stop
                                                                      (nobody asks for it: P17)
    ended     how it ended, for the record, and whose it was          (the alarm bot only: P11, P12)

    prepared ─▶ waiting ─▶ starting ─▶ started | unconfirmed | failed
        │          │                       └─▶ finished | stopped | failed | unknown (nobody saw)
        └──────────┴─▶ expired (30 min after the picture) | stale (the printer was used since the
                       picture, or could have been) | rejected

What keeps a model from approving its own print, or stopping anyone's, is the front-end: approve,
reject and stop are refused from anything but the bot, which only calls them when Discord says who
tapped. Nothing here stops a print on its own (P4).
"""
from __future__ import annotations

import base64
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

import print_spool
import slicing
from access import UNKNOWN, Person, may_print

TTL_S = 30 * 60             # an approval is for a bed picture at most this old
START_TIMEOUT_S = 30.0      # T_START, from when the start command went. Measured: 1.6 s at most (Q3)
SEND_TIMEOUT_S = 240.0      # the IOC's upload (UPLOAD_S), its 20 s of blinking and its last checks. With
                            # T_START it fits the bot's wait (START_S), and that fits Discord's 15 min
CLAIM_S = 60.0              # how long the IOC has to claim an approval
STOP_TIMEOUT_S = 60.0       # T_STOP. Measured: 11 s at most (Q12). With the put, inside the bot's 90 s wait
STOP_SETTLE_S = 5.0         # "idle" must hold this long: the printer blips idle ~2 s as a job starts
BLIND_S = 120.0             # out of sight this long, someone could have printed something short
OVER = ("idle", "complete", "stopped")      # not "error": a faulted printer may still be hot
TASK_ID = re.compile(r"[0-9A-Za-z-]{1,39}")         # the printer's own id for a print (TASKID)
AT_THE_PRINTER = "stop it at its touchscreen, or its power switch"
KEEP_FILES_S = 30 * 86400   # G-code and pictures; the record stays
MAX_MODEL = 1024 * 1024     # TBD
WATCH_S = 2.0
# When to take a picture, in order (P17). LAYER is 1 during the first layer and 2 once it's done; it
# and PROG drop to 0 within ~4 s of a job starting, long before STAT says "printing" (the historian,
# 7 of 7 jobs, 2026-12-07 to 12-11), so the last job's values can't trigger one.
# On a short print PROG jumps (0 to 12 % on a 100-layer cube), so "10 %" can come before "first layer".
MILESTONES = (("first layer", "LAYER", 2), ("10 %", "PROG", 10), ("50 %", "PROG", 50))
WRONG_TRAY = "wrong tray"       # one more picture, if what's in the head isn't what was approved (P2)
TRAYS = (1, 2, 3, 4)            # as numbered on the printer's screen
PICTURE_TRIES, PICTURE_RETRY_S = 3, 15.0        # then it's posted without one: Stop still matters
OPEN = ("prepared", "waiting")
ENDS = ("finished", "stopped", "failed")        # what the alarm bot may say (alarms/print_jobs.py)

SCHEMA = """
CREATE TABLE IF NOT EXISTS print_jobs (
    id TEXT PRIMARY KEY, created REAL NOT NULL, expires REAL NOT NULL, state TEXT NOT NULL,
    name TEXT NOT NULL, kind TEXT NOT NULL, preset TEXT NOT NULL, material TEXT NOT NULL,
    model_sha256 TEXT NOT NULL, gcode_sha256 TEXT NOT NULL, filename TEXT NOT NULL,
    seconds INTEGER, grams REAL, layers INTEGER,
    requester TEXT NOT NULL, frontend TEXT NOT NULL, recommendation TEXT,
    decided_by TEXT, decided_at REAL, task_id TEXT, reason TEXT, warnings TEXT,
    tray INTEGER, tray_color TEXT, ended_at REAL
);
CREATE TABLE IF NOT EXISTS print_pictures (
    job TEXT NOT NULL, n INTEGER NOT NULL, taken_at REAL NOT NULL, milestones TEXT NOT NULL,
    task_id TEXT NOT NULL, progress REAL, layer INTEGER, layers INTEGER, left_s REAL, error TEXT,
    PRIMARY KEY (job, n)
);
"""


class PrintDesk:
    def __init__(self, gw, *, spool: str | Path, slicer, device: str = "HES:LR:PRINT1",
                 ttl_s: float = TTL_S, start_timeout_s: float = START_TIMEOUT_S,
                 stop_timeout_s: float = STOP_TIMEOUT_S, stop_settle_s: float = STOP_SETTLE_S,
                 send_timeout_s: float = SEND_TIMEOUT_S):
        self.gw, self.slicer, self.device = gw, slicer, device
        self.spool = Path(spool)
        self.spool.mkdir(parents=True, exist_ok=True)
        self.ttl_s, self.start_timeout_s, self.send_timeout_s = ttl_s, start_timeout_s, send_timeout_s
        self.stop_timeout_s, self.stop_settle_s = stop_timeout_s, stop_settle_s
        self._lock = threading.Lock()               # the database
        self._starting = threading.Lock()           # one start at a time, check to confirmation
        self._stopping = threading.Lock()           # one STOP put at a time, never behind a start
        self._seen = time.monotonic()               # when the printer last gave a reading we believe
        self.picture_retry_s = PICTURE_RETRY_S
        self._tries, self._not_before = 0, 0.0      # failed tries at the picture that's due now
        self._db = sqlite3.connect(gw.log.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(SCHEMA)
        have = {r["name"] for r in self._db.execute("PRAGMA table_info(print_jobs)")}
        for column, kind in (("warnings", "TEXT"), ("tray", "INTEGER"), ("tray_color", "TEXT"),
                             ("ended_at", "REAL")):
            if column not in have:
                self._db.execute(f"ALTER TABLE print_jobs ADD COLUMN {column} {kind}")
        self._db.execute("UPDATE print_jobs SET state='unconfirmed', reason='the gateway restarted "
                         "during the start: look at the printer' WHERE state='starting'")
        self._stale("the gateway restarted after the bed picture: prepare it again")

    # --- records ----------------------------------------------------------------------------------
    def _exec(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _move(self, job: str, frm: tuple[str, ...], to: str, **fields) -> bool:
        """Change state only from one of `frm`: of two people tapping at once, one gets False."""
        sets = "".join(f", {k}=?" for k in fields)
        marks = ",".join("?" * len(frm))
        with self._lock:
            return self._db.execute(f"UPDATE print_jobs SET state=?{sets} WHERE id=? AND state IN ({marks})",
                                    (to, *fields.values(), job, *frm)).rowcount == 1

    def job(self, job) -> dict | None:
        rows = self._exec("SELECT * FROM print_jobs WHERE id=?", (str(job),))
        return dict(rows[0]) if rows else None

    def jobs(self, state: str | None = None, limit: int = 20) -> list[dict]:
        where, args = ("WHERE state=?", (state,)) if state else ("", ())
        return [dict(r) for r in self._exec(
            f"SELECT * FROM print_jobs {where} ORDER BY created DESC LIMIT ?", (*args, limit))]

    def cards(self) -> list[dict]:
        """What the bot shows: the waiting jobs, and whom to ping (it knows people by Discord id)."""
        self.tick()
        people = self.gw.people()
        return [{**j, "requester_discord": people.discord_of(j["requester"]) if people else None}
                for j in self.jobs("waiting")]

    def picture(self, job, n: str = "") -> bytes | None:
        """The bed picture, or the `n`th one taken while it printed."""
        if n and not re.fullmatch(r"[0-9]{1,3}", n):
            return None
        try:
            return print_spool._path(self.spool, str(job), f"-{n}.jpg" if n else "-bed.jpg").read_bytes()
        except (OSError, print_spool.NotApproved):
            return None

    # --- the clock ----------------------------------------------------------------------------------
    def tick(self) -> None:
        """Expire what's too old, and drop a request once the printer has been used since its bed
        picture, or has been out of sight long enough that it could have been: what's on the bed now
        may not be what the person would be approving."""
        now = time.time()
        self._exec("UPDATE print_jobs SET state='expired', reason='nobody approved it in time' "
                   "WHERE state IN ('prepared','waiting') AND expires < ?", (now,))
        stat = self.gw.cache.get(f"{self.device}:STAT", {})
        if stat.get("connected") and stat.get("severity", 0) < 3:
            blind, self._seen = time.monotonic() - self._seen, time.monotonic()
            if stat.get("value") != "idle":
                self._stale("the printer was used after the bed picture: prepare it again")
            elif blind > BLIND_S:
                self._stale("the printer was out of sight after the bed picture: prepare it again")

    def _stale(self, reason: str) -> None:
        self._exec("UPDATE print_jobs SET state='stale', reason=? WHERE state IN ('prepared','waiting')",
                   (reason,))

    def start(self) -> "PrintDesk":
        def run():
            swept = 0.0
            while True:
                try:
                    self.tick()
                    if time.time() - swept > 3600:
                        swept = time.time()
                        self.sweep(swept)
                except Exception as exc:  # noqa: BLE001
                    print(f"[gateway] print desk: {exc!r}", flush=True)
                time.sleep(1.0)

        def watch():                                # its own thread: a camera can hang for seconds
            while True:
                try:
                    self.watch()
                except Exception as exc:  # noqa: BLE001
                    print(f"[gateway] print pictures: {exc!r}", flush=True)
                time.sleep(WATCH_S)
        threading.Thread(target=run, name="print-desk", daemon=True).start()
        threading.Thread(target=watch, name="print-watch", daemon=True).start()
        return self

    def sweep(self, now: float) -> None:
        for f in self.spool.iterdir():
            if f.name != print_spool.ON_PRINTER and now - f.stat().st_mtime > KEEP_FILES_S:
                f.unlink()

    # --- pictures while it prints (P17) -------------------------------------------------------------
    def _ours(self) -> tuple[dict, str] | None:
        """(job, the printer's task id) if what the printer is running is a print Hestia started. One
        it only started late ("unconfirmed") counts, and is the one most worth looking at."""
        rows = self._exec("SELECT * FROM print_jobs WHERE state IN ('started','unconfirmed') "
                          "ORDER BY decided_at DESC LIMIT 1")
        if not rows or self._read("JOB") != rows[0]["filename"]:
            return None
        rec, task = dict(rows[0]), self._read("TASKID")
        if not task or rec["task_id"] not in (None, task):      # printed again, from the touchscreen
            return None
        return rec, task

    def pictures(self, job: str) -> list[dict]:
        return [dict(r) for r in self._exec("SELECT * FROM print_pictures WHERE job=? ORDER BY n", (job,))]

    def watch(self) -> None:
        """Take the picture that's due, if one is. Several due at once (a tiny part, or the gateway was
        down) are one picture. It only looks: nothing here changes a print (P4)."""
        if time.monotonic() < self._not_before or not (ours := self._ours()):
            return
        rec, task = ours
        if self._read("STAT") != "printing":
            return
        had = self.pictures(rec["id"])
        done = {m for p in had for m in p["milestones"].split(", ")}
        now = {s: self._read(s) for s in ("LAYER", "PROG", "LAYERS", "ETA")}
        due = [m for m, sig, at in MILESTONES if m not in done and (now[sig] or 0) >= at]
        if WRONG_TRAY not in done and (now["LAYER"] or 0) >= 1 and self._wrong_tray(rec):
            due.append(WRONG_TRAY)
        if not due:
            self._tries = 0
            return
        # logged under the requester's name, like the bed picture, but not out of their budget
        code, img, meta = self.gw.take_picture(Person(rec["requester"]), "gateway", self.device, rec["id"])
        error, taken = None, time.time()
        if code == 200:
            taken = float(meta["X-Taken-At"])
            print_spool._path(self.spool, rec["id"], f"-{len(had) + 1}.jpg").write_bytes(img)
        else:
            self._tries += 1
            if self._tries < PICTURE_TRIES:
                self._not_before = time.monotonic() + self.picture_retry_s
                return
            error = str(img.get("error"))
        self._tries = 0
        if rec["task_id"] is None:
            self._exec("UPDATE print_jobs SET task_id=? WHERE id=? AND task_id IS NULL", (task, rec["id"]))
        self._exec("INSERT INTO print_pictures VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (rec["id"], len(had) + 1, taken, ", ".join(due), task, now["PROG"], now["LAYER"],
                    now["LAYERS"], now["ETA"], error))

    def updates(self) -> list[dict]:
        """What the bot posts: the newest picture of the print that's running. None once it's over: the
        alarm bot says that, and there is nothing left to stop."""
        ours = self._ours()
        if not ours or self._read("STAT") in (None, *OVER) or not (had := self.pictures(ours[0]["id"])):
            return []
        rec, people = ours[0], self.gw.people()
        return [{**had[-1], "tray": rec["tray"], "tray_in_use": self._read("TRAY:ACT"),
                 "name": rec["name"], "requester": rec["requester"],
                 "requester_discord": people.discord_of(rec["requester"]) if people else None}]

    # --- the trays (P2, Q6) ---------------------------------------------------------------------------
    def trays(self) -> list[dict] | None:
        """What the printer says is in each tray, or None if it isn't saying."""
        out = []
        for n in TRAYS:
            state, material, color = (self._read(f"TRAY{n}:{sig}") for sig in ("STAT", "MAT", "COLOR"))
            if not state:
                return None
            out.append({"tray": n, "state": state, "material": material or "", "color": color or ""})
        return out

    def pick_tray(self, material: str, want) -> tuple[dict | None, str]:
        """(the tray to print from, why there's none). It never chooses between two: the printer did,
        on 2026-12-28, and the part came out white. By the filament's name, because PLA+ and PLA Silk
        are both type "PLA"."""
        if (trays := self.trays()) is None:
            return None, "the printer isn't saying what's in its trays"
        loaded = "; ".join(f"tray {t['tray']}: {t['material']} {t['color']}" for t in trays
                           if t["state"] in ("loaded", "in use")) or "nothing"
        fit = [t for t in trays if t["state"] in ("loaded", "in use")
               and t["material"] == material]     # exactly: the IOC compares the same way
        if want is not None:
            if type(want) is not int or want not in TRAYS:
                return None, f"tray is a number from {TRAYS[0]} to {TRAYS[-1]}"
            fit = [t for t in fit if t["tray"] == want]
            if not fit:
                return None, f"tray {want} doesn't hold {material}. Loaded: {loaded}"
        if not fit:
            return None, f"no tray holds {material}. Loaded: {loaded}"
        if len(fit) > 1:
            return None, f"more than one tray holds {material}: say which (tray). Loaded: {loaded}"
        return fit[0], ""

    def _tray_changed(self, rec: dict) -> str | None:
        """Why this job's tray is no longer the one it was prepared for, or None."""
        tray, why = self.pick_tray(rec["material"], rec["tray"])
        if tray is None:
            return why
        if tray["color"] != rec["tray_color"]:
            return (f"tray {rec['tray']} was {rec['tray_color']} when this was prepared and is "
                    f"{tray['color']} now: prepare it again")
        return None

    def _wrong_tray(self, rec: dict) -> bool:
        """Is something else in the head than what was approved? Asked once the first layer has begun:
        the last job's filament stays in until just before that. The same filament from another tray
        (the printer's own auto-refill) is fine."""
        active = self._read("TRAY:ACT")
        if not active or active == rec["tray"] or (trays := self.trays()) is None:
            return False
        now = trays[active - 1]
        return (now["material"], now["color"]) != (rec["material"], rec["tray_color"])

    # --- the printer --------------------------------------------------------------------------------
    def _read(self, signal: str):
        value, severity, _ts = self.gw._read_now(f"{self.device}:{signal}")
        return None if severity >= 3 else value

    def not_ready(self) -> str | None:
        """Why no print can start now, or None. What this one needs loaded is pick_tray's. FIL can't say:
        the printer unloads after a finished job, so it's 0 then (measured, §8 Q4)."""
        stat, nozzle = self._read("STAT"), self._read("NOZ:RBV")
        if stat is None or not nozzle:              # 0 degC: the IOC hasn't heard from the printer
            return "the printer isn't answering"
        if stat != "idle" or self._read("JOB"):
            eta = self._read("ETA")
            return f"the printer is busy ({stat})" + (
                f" until about {time.strftime('%H:%M', time.localtime(time.time() + eta))}" if eta else "")
        if self._read("ALM") != 0:
            return "the printer reports a fault"
        return None

    # --- what people do -----------------------------------------------------------------------------
    def _who(self, frontend, claim, via) -> Person:
        return self.gw.person(frontend, claim, via)

    def _answer(self, person: Person, frontend: str, step: str, job, code: int, verdict: str,
                reason: str = "", row: int | None = None, **extra) -> tuple[int, dict]:
        """Every answer is a changelog row, refusals included (P12)."""
        if row is None:
            row = self.gw.log.record(person, frontend, f"{self.device}:PRINT:{step.upper()}", job,
                                     verdict, reason)
        else:
            self.gw.log.finish(row, verdict, reason)
        ok = verdict in ("done", "confirmed")
        return code, {"ok": ok, "verdict": verdict, "job": job, "error": None if ok else reason,
                      "id": row, **extra}

    def prepare(self, frontend: str, claim, req: dict, via=None) -> tuple[int, dict]:
        person = self._who(frontend, claim, via)

        def no(reason: str, code: int = 403, verdict: str = "refused"):
            return self._answer(person, frontend, "prepare", None, code, verdict, reason)

        if not may_print(person):
            return no("only a resident can print")
        if not self.gw.limiter.allow(person.name, time.monotonic()):
            return no("rate limit: try again in a minute", 429)
        try:
            model = base64.b64decode(req.get("model") or "", validate=True)
        except (ValueError, TypeError):
            return no("model must be base64", 400)
        if len(model) > MAX_MODEL:
            return no(f"the model is over {MAX_MODEL // 1024} KB", 413)
        kind, preset, tray = req.get("kind"), req.get("preset"), None
        if isinstance(preset, str) and preset in self.slicer.presets:       # else make() says so
            tray, why = self.pick_tray(self.slicer.presets[preset].material, req.get("tray"))
            if tray is None:
                return no(why, 409)
        try:
            made, limits = slicing.make(self.slicer, model, kind, preset)
        except slicing.SliceRefused as exc:
            return no(str(exc), exc.code, exc.verdict)
        assert tray is not None                     # make() refuses a preset that doesn't exist
        # The picture comes after the slice, so it's as fresh as it can be. Logged under the
        # requester's name like any picture. No picture, no job: it's what the person approves on.
        code, img, meta = self.gw.snapshot(frontend, claim, self.device, via=via)
        if code != 200:
            return no(f"no bed picture: {img.get('error')}", code, img.get("verdict", "error"))
        job, now = secrets.token_hex(4), time.time()
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", str(req.get("name") or "part")).strip("-.")[:40] or "part"
        sha = print_spool.sha256(made.gcode)
        print_spool.gcode_path(self.spool, job).write_bytes(made.gcode)
        print_spool._path(self.spool, job, "-bed.jpg").write_bytes(img)
        self._exec("INSERT INTO print_jobs(id, created, expires, state, name, kind, preset, material, "
                   "model_sha256, gcode_sha256, filename, seconds, grams, layers, requester, frontend, "
                   "warnings, tray, tray_color) VALUES (?,?,?,'prepared',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (job, now, now + self.ttl_s, name, kind, preset, limits.material,
                    print_spool.sha256(model), sha, f"hestia-{job}-{name}.gcode", made.seconds,
                    made.grams, made.layers, person.name, frontend, "; ".join(made.warnings) or None,
                    tray["tray"], tray["color"]))
        return self._answer(person, frontend, "prepare", job, 200, "done", seconds=made.seconds,
                            grams=made.grams, layers=made.layers, material=limits.material,
                            tray=tray["tray"], tray_color=tray["color"],
                            size_mm=list(made.size_mm), slicer_warnings=list(made.warnings),
                            expires=now + self.ttl_s, printer=self.not_ready() or "ready",
                            picture_taken_at=float(meta["X-Taken-At"]))

    def submit(self, frontend: str, claim, req: dict, via=None) -> tuple[int, dict]:
        person, job = self._who(frontend, claim, via), str(req.get("job"))
        self.tick()

        def no(reason: str, code: int = 403):
            return self._answer(person, frontend, "submit", job, code, "refused", reason)

        rec = self.job(job)
        if not may_print(person):
            return no("only a resident can print")
        if rec is None:
            return no("no such job", 404)
        if rec["requester"] != person.name:
            return no(f"{rec['requester']} prepared this one: it's theirs to submit")
        if why := self.not_ready() or self._tray_changed(rec):
            return no(why, 409)
        advice = str(req.get("recommendation") or "").strip()[:500]
        if not advice:
            return no("say what you think of the bed picture (recommendation)", 400)
        if not self._move(job, ("prepared",), "waiting", recommendation=advice):
            return no(self._closed(job), 409)
        return self._answer(person, frontend, "submit", job, 200, "done", expires=rec["expires"],
                            seconds=rec["seconds"], layers=rec["layers"])

    def _closed(self, job: str) -> str:
        rec = self.job(job) or {}
        return f"this job is already {rec.get('state')}" + (f": {rec['reason']}" if rec.get("reason") else "")

    def _decider(self, frontend: str, person: Person, job: str) -> tuple[str, int] | None:
        """Why this person, through this front-end, can't decide on this job (P1)."""
        if frontend != "bot":
            return "a person approves this with the buttons on the Discord card, nothing else can", 403
        if not may_print(person):
            return "only a resident can decide this", 403
        rec = self.job(job)
        if rec is None:
            return "no such job", 404
        if rec["state"] != "waiting":
            return self._closed(job), 409
        return None

    def reject(self, frontend: str, claim, req: dict, via=None) -> tuple[int, dict]:
        person, job = self._who(frontend, claim, via), str(req.get("job"))
        self.tick()
        bad = self._decider(frontend, person, job)
        if not bad and not self._move(job, ("waiting",), "rejected", decided_by=person.name,
                                      decided_at=time.time()):
            bad = self._closed(job), 409
        if bad:
            return self._answer(person, frontend, "reject", job, bad[1], "refused", bad[0],
                                state=(self.job(job) or {}).get("state"))
        return self._answer(person, frontend, "reject", job, 200, "done", state="rejected")

    def approve(self, frontend: str, claim, req: dict, via=None) -> tuple[int, dict]:
        """The tap. Check everything again, then start. A refusal for a reason that can pass (the
        camera, the printer not answering) leaves the job waiting, so they can tap again."""
        person, job = self._who(frontend, claim, via), str(req.get("job"))

        def no(reason: str, code: int, verdict: str = "refused"):
            return self._answer(person, frontend, "approve", job, code, verdict, reason,
                                state=(self.job(job) or {}).get("state"))

        self.tick()
        if bad := self._decider(frontend, person, job):
            return no(*bad)
        if not self._starting.acquire(blocking=False):      # it can take minutes: don't keep them waiting
            return no("a print is being started right now: try again when that's done", 409)
        try:
            rec, bad = self.job(job), self._decider(frontend, person, job)
            if bad or rec is None:
                return no(*(bad or ("no such job", 404)))
            if why := self.not_ready() or self._tray_changed(rec):
                return no(why, 409)
            code, img, _meta = self.gw.snapshot(frontend, claim, self.device, via=via)
            if code != 200:
                return no(f"no fresh bed picture: {img.get('error')}", code)
            print_spool._path(self.spool, job, "-start.jpg").write_bytes(img)
            now = time.time()
            row = self.gw.log.begin(person, frontend, f"{self.device}:PRINT:APPROVE", job)  # no log, no start
            if not self._move(job, ("waiting",), "starting", decided_by=person.name, decided_at=now):
                return self._answer(person, frontend, "approve", job, 409, "refused", self._closed(job), row)
            state, reason, task = self._start(job, rec, person, now)
            self._move(job, ("starting",), state, reason=reason or None, task_id=task)
            verdict = {"started": "confirmed", "unconfirmed": "unconfirmed"}.get(state, "error")
            return self._answer(person, frontend, "approve", job, 200 if state != "failed" else 502,
                                verdict, reason, row, state=state, task_id=task)
        finally:
            self._starting.release()

    def _start(self, job: str, rec: dict, person: Person, now: float) -> tuple[str, str, str | None]:
        """-> (state, reason, the printer's task id)"""
        old_task = self._read("TASKID")
        chan = self.gw.chans.get(f"{self.device}:START:VAL")
        if chan is None or not chan.connected:
            return "failed", "the printer's IOC is offline", None
        print_spool.approve(self.spool, job, filename=rec["filename"], gcode_sha256=rec["gcode_sha256"],
                            approved_by=person.name, expires=now + CLAIM_S, tray=rec["tray"],
                            material=rec["material"], color=rec["tray_color"])
        try:
            chan.write([job], wait=True, timeout=self.send_timeout_s)      # answers once it has gone
        except Exception as exc:  # noqa: BLE001 (it may have got there: only the printer can say)
            put_error = f"the start command got no answer ({type(exc).__name__})"
        else:
            if self._read("START:RBV") != job:
                print_spool.revoke(self.spool, job)
                return "failed", f"the printer's IOC refused: {self._read('START:MSG')}", None
            put_error = self._read("START:MSG") or ""       # sent, but the printer's answer was odd
        deadline = time.monotonic() + self.start_timeout_s
        while time.monotonic() < deadline:          # P9: the printer's own word, not the IOC's echo
            task = self._read("TASKID")
            if (self._read("JOB") == rec["filename"] and task and task != old_task
                    and self._read("STAT") not in (None, "idle", "complete", "stopped", "error")):
                # a job nobody saw end (the alarm bot was down) can't still be running
                self._exec("UPDATE print_jobs SET state='unknown', reason='nobody saw how it ended', "
                           "ended_at=? WHERE state='started'", (time.time(),))
                return "started", "", task
            time.sleep(0.2)
        print_spool.revoke(self.spool, job)
        return "unconfirmed", (f"sent, but the printer didn't start it within {self.start_timeout_s:.0f} s"
                               f"{f' ({put_error})' if put_error else ''}: look at its screen"), None

    # --- stop (P14) -----------------------------------------------------------------------------------
    def stop(self, frontend: str, claim, req: dict, via=None) -> tuple[int, dict]:
        """Any resident, any print, whoever started it. `task` names the print they were looking at, so
        a late tap can't stop the next one. No rate limit, and no waiting behind a start. Tried even
        when the printer isn't answering: it may still hear, and the answer says it wasn't confirmed."""
        person, task = self._who(frontend, claim, via), str(req.get("task") or "")

        def no(reason: str, code: int, verdict: str = "refused", row: int | None = None):
            return self._answer(person, frontend, "stop", task, code, verdict, reason, row, task_id=task)

        if frontend != "bot":
            return no("a person stops a print with the button on Discord, or at the printer; nothing "
                      "else can", 403)
        if not may_print(person):
            return no("only a resident can stop a print", 403)
        if not TASK_ID.fullmatch(task):
            return no("which print? (task)", 400)
        if self._is_over(task):
            return no("that print isn't running any more", 409)
        try:
            row = self.gw.log.begin(person, frontend, f"{self.device}:PRINT:STOP", task)
        except sqlite3.Error as exc:                                   # no log, no action (R8)
            return 503, {"ok": False, "verdict": "error", "task_id": task,
                         "error": f"nothing was sent, the log is unavailable ({exc}): {AT_THE_PRINTER}"}
        name, deadline = self._read("JOB"), time.monotonic() + self.stop_timeout_s
        if refused := self._send_stop(task):
            if self._is_over(task):         # it ended, or someone else stopped it, just before
                return no("that print isn't running any more", 409, row=row)
            return no(f"the printer didn't take the stop ({refused}): {AT_THE_PRINTER}", 502, "error", row)
        while time.monotonic() < deadline:
            if self._is_over(task):
                self._exec("UPDATE print_jobs SET state='stopped', reason=? WHERE task_id=? AND "
                           "state IN ('started','unconfirmed','stopped')",      # the alarm bot may be first
                           (f"stopped by {person.name}", task))
                return self._answer(person, frontend, "stop", task, 200, "confirmed", "", row,
                                    task_id=task, name=name)
            time.sleep(0.2)
        return self._answer(person, frontend, "stop", task, 200, "unconfirmed",
                            f"told to stop, but it hasn't said it did after {self.stop_timeout_s:.0f} s: "
                            f"look at it, and if it's still going, {AT_THE_PRINTER}", row,
                            task_id=task, name=name)

    # --- how it ended (P11, P12) ----------------------------------------------------------------------
    def ended(self, frontend: str, claim, req: dict, via=None) -> tuple[int, dict]:
        """The alarm bot saw a print end: put it in the job's record, and say whose it was. Once per job,
        so printing the same file again from the touchscreen is nobody's. 404 for a print that isn't
        Hestia's, which is most of them, so that isn't logged."""
        person, how = self._who(frontend, claim, via), req.get("how")
        if frontend != "alarms" or how not in ENDS:
            return self._answer(person, frontend, "ended", None, 403 if how in ENDS else 400, "refused",
                                "only the alarm bot says how a print ended")
        rows = self._exec("SELECT * FROM print_jobs WHERE filename=? AND ended_at IS NULL AND state IN "
                          "('started','unconfirmed','stopped')", (str(req.get("name")),))
        if not rows:
            return 404, {"ok": False, "verdict": "refused", "job": None, "error": "not a print of Hestia's"}
        rec, people = dict(rows[0]), self.gw.people()
        self._exec("UPDATE print_jobs SET ended_at=?, state=CASE state WHEN 'stopped' THEN state ELSE ? END "
                   "WHERE id=?", (time.time(), how, rec["id"]))
        return self._answer(person, frontend, "ended", rec["id"], 200, "done", state=self.job(rec["id"])["state"],
                            requester=rec["requester"],
                            requester_discord=people.discord_of(rec["requester"]) if people else None)

    def _is_over(self, task: str) -> bool:
        """Does the printer itself say this print isn't running, and keep saying it? Never while it
        isn't answering: a wrong "stopped" is the worst answer there is."""
        since = time.monotonic()
        while True:
            stat, now = self._read("STAT"), self._read("TASKID")
            if stat is None or not (stat in OVER or (now and now != task)):
                return False
            if time.monotonic() - since >= self.stop_settle_s:
                return True
            time.sleep(0.2)

    def _send_stop(self, task: str) -> str:
        """Write STOP:VAL once -> why it certainly didn't go, or "" if it did or may have."""
        chan = self.gw.chans.get(f"{self.device}:STOP:VAL")
        if chan is None or not chan.connected:
            return "its IOC is offline"
        with self._stopping:                # STOP:MSG is about the last put: don't read another's
            try:
                chan.write([task], wait=True, timeout=5.0)
            except Exception:  # noqa: BLE001 (it may have got there: only the printer can say)
                return ""
            return self._read("STOP:MSG") or ""


POSTS = ("prepare", "submit", "approve", "reject", "stop", "ended")


def handle_get(desk: PrintDesk, frontend: str, person: Person, what: str, q: dict):
    """GET /print/<what> -> (code, JSON or a JPEG)."""
    if what == "cards" and frontend == "bot":
        return 200, {"cards": desk.cards()}
    if what == "updates" and frontend == "bot":
        return 200, {"updates": desk.updates()}
    if frontend != "bot" and not may_print(person):
        return 403, {"ok": False, "error": "only a resident can see print jobs"}
    if what == "jobs" and person is not UNKNOWN:
        desk.tick()
        return 200, {"jobs": [{**j, "pictures": desk.pictures(j["id"])} for j in desk.jobs()],
                     "printer": desk.not_ready() or "ready", "trays": desk.trays(),
                     "presets": {n: p.material for n, p in desk.slicer.presets.items()}}
    if what == "picture":
        img = desk.picture((q.get("job") or [""])[0], (q.get("n") or [""])[0])
        return (200, img) if img else (404, {"ok": False, "error": "no picture for that job"})
    return 404, {"ok": False, "error": "not found"}


def from_env(gw, env) -> PrintDesk | None:
    """The desk, if print jobs are switched on. The slicer is the real one when HESTIA_SLICER_DIR names
    the folder it shares with it; the stand-in's G-code is made up, so it's for the simulated printer only."""
    real, folder = env("HESTIA_PRINT", "") == "1", env("HESTIA_SLICER_DIR", "")
    if not (real or env("HESTIA_PRINT_SIM", "") == "1") or not env("HESTIA_PRINT_SPOOL", ""):
        return None
    if real and not folder:
        print("[gateway] HESTIA_PRINT is on without HESTIA_SLICER_DIR: print jobs stay off", flush=True)
        return None
    slicer = slicing.FolderSlicer(folder) if folder else slicing.SimSlicer()
    return PrintDesk(gw, spool=env("HESTIA_PRINT_SPOOL"), slicer=slicer).start()
