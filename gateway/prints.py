"""Print jobs: prepare, submit, a resident approves, the printer starts (docs/design/printer-jobs.md).

SIM ONLY. The design hasn't passed its review gate, so the gateway turns this on only when it's told
it has the simulated printer (HESTIA_PRINT_SIM=1), and the printer IOC has no way to start the real
one (printer_ioc.py, `_starter`).

    prepare   model + preset -> G-code in the spool, a bed picture, an estimate     (any resident)
    submit    ask for approval, with the asker's recommendation -> Discord card     (any resident)
    approve   a resident taps the card; everything is checked again; the IOC starts it; the
              printer's own readbacks confirm it                       (the Discord bot only: P1)

    prepared ─▶ waiting ─▶ starting ─▶ started | unconfirmed | failed
        └──────────┴─▶ expired (30 min after the picture) | stale (the printer was used since the
                       picture) | rejected

What keeps a model from approving its own print is the front-end: approve and reject are refused from
anything but the bot, which only calls them when Discord says who tapped.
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
START_TIMEOUT_S = 30.0      # T_START is TBD (Q3): a guess, good enough for the sim
CLAIM_S = 60.0              # how long the IOC has to claim an approval
KEEP_FILES_S = 30 * 86400   # G-code and pictures; the record stays
MAX_MODEL = 1024 * 1024     # TBD
OPEN = ("prepared", "waiting")

SCHEMA = """
CREATE TABLE IF NOT EXISTS print_jobs (
    id TEXT PRIMARY KEY, created REAL NOT NULL, expires REAL NOT NULL, state TEXT NOT NULL,
    name TEXT NOT NULL, kind TEXT NOT NULL, preset TEXT NOT NULL, material TEXT NOT NULL,
    model_sha256 TEXT NOT NULL, gcode_sha256 TEXT NOT NULL, filename TEXT NOT NULL,
    seconds INTEGER, grams REAL, layers INTEGER,
    requester TEXT NOT NULL, frontend TEXT NOT NULL, recommendation TEXT,
    decided_by TEXT, decided_at REAL, task_id TEXT, reason TEXT
);
"""


class PrintDesk:
    def __init__(self, gw, *, spool: str | Path, slicer, device: str = "HES:LR:PRINT1",
                 ttl_s: float = TTL_S, start_timeout_s: float = START_TIMEOUT_S):
        self.gw, self.slicer, self.device = gw, slicer, device
        self.spool = Path(spool)
        self.spool.mkdir(parents=True, exist_ok=True)
        self.ttl_s, self.start_timeout_s = ttl_s, start_timeout_s
        self._lock = threading.Lock()               # the database
        self._starting = threading.Lock()           # one start at a time, check to confirmation
        self._db = sqlite3.connect(gw.log.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(SCHEMA)
        self._db.execute("UPDATE print_jobs SET state='unconfirmed', reason='the gateway restarted "
                         "during the start: look at the printer' WHERE state='starting'")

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

    def picture(self, job) -> bytes | None:
        try:
            return print_spool._path(self.spool, str(job), "-bed.jpg").read_bytes()
        except (OSError, print_spool.NotApproved):
            return None

    # --- the clock ----------------------------------------------------------------------------------
    def tick(self) -> None:
        """Expire what's too old, and drop a request once the printer has been used since its bed
        picture: what's on the bed now isn't what the person would be approving."""
        now = time.time()
        self._exec("UPDATE print_jobs SET state='expired', reason='nobody approved it in time' "
                   "WHERE state IN ('prepared','waiting') AND expires < ?", (now,))
        stat = self.gw.cache.get(f"{self.device}:STAT", {})
        if stat.get("connected") and stat.get("value") != "idle":
            self._exec("UPDATE print_jobs SET state='stale', reason='the printer was used after the "
                       "bed picture: prepare it again' WHERE state IN ('prepared','waiting')")

    def start(self) -> "PrintDesk":
        def run():
            swept = 0.0
            while True:
                try:
                    self.tick()
                    if time.time() - swept > 3600:
                        swept = time.time()
                        for f in self.spool.iterdir():
                            if swept - f.stat().st_mtime > KEEP_FILES_S:
                                f.unlink()
                except Exception as exc:  # noqa: BLE001
                    print(f"[gateway] print desk: {exc!r}", flush=True)
                time.sleep(1.0)
        threading.Thread(target=run, name="print-desk", daemon=True).start()
        return self

    # --- the printer --------------------------------------------------------------------------------
    def _read(self, signal: str):
        value, severity, _ts = self.gw._read_now(f"{self.device}:{signal}")
        return None if severity >= 3 else value

    def not_ready(self) -> str | None:
        """Why a print can't start now, or None. Filament isn't checked, though P2 asks for it: this
        printer unloads it after every job, so FIL is 0 whenever it's idle (measured, §8 Q4)."""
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
        kind, preset = req.get("kind"), req.get("preset")
        try:
            made, limits = slicing.make(self.slicer, model, kind, preset)
        except slicing.SliceRefused as exc:
            return no(str(exc), 400)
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
                   "model_sha256, gcode_sha256, filename, seconds, grams, layers, requester, frontend) "
                   "VALUES (?,?,?,'prepared',?,?,?,?,?,?,?,?,?,?,?,?)",
                   (job, now, now + self.ttl_s, name, kind, preset, limits.material,
                    print_spool.sha256(model), sha, f"hestia-{job}-{name}.gcode", made.seconds,
                    made.grams, made.layers, person.name, frontend))
        return self._answer(person, frontend, "prepare", job, 200, "done", seconds=made.seconds,
                            grams=made.grams, layers=made.layers, material=limits.material,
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
        if why := self.not_ready():
            return no(why, 409)
        advice = str(req.get("recommendation") or "").strip()[:500]
        if not advice:
            return no("say what you think of the bed picture (recommendation)", 400)
        if not self._move(job, ("prepared",), "waiting", recommendation=advice):
            return no(self._closed(job), 409)
        return self._answer(person, frontend, "submit", job, 200, "done", expires=rec["expires"])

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
        with self._starting:
            self.tick()
            rec = self.job(job)

            def no(reason: str, code: int, verdict: str = "refused"):
                return self._answer(person, frontend, "approve", job, code, verdict, reason,
                                    state=(self.job(job) or {}).get("state"))

            bad = self._decider(frontend, person, job)
            if bad or rec is None:
                return no(*(bad or ("no such job", 404)))
            if why := self.not_ready():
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

    def _start(self, job: str, rec: dict, person: Person, now: float) -> tuple[str, str, str | None]:
        """-> (state, reason, the printer's task id)"""
        old_task = self._read("TASKID")
        chan = self.gw.chans.get(f"{self.device}:START:VAL")
        if chan is None or not chan.connected:
            return "failed", "the printer's IOC is offline", None
        print_spool.approve(self.spool, job, filename=rec["filename"], gcode_sha256=rec["gcode_sha256"],
                            approved_by=person.name, expires=now + CLAIM_S)
        try:
            chan.write([job], wait=True, timeout=self.start_timeout_s)
        except Exception as exc:  # noqa: BLE001 (it may have got there: only the printer can say)
            put_error = f"the start command got no answer ({type(exc).__name__})"
        else:
            put_error = ""
            if self._read("START:RBV") != job:
                print_spool.revoke(self.spool, job)
                return "failed", f"the printer's IOC refused: {self._read('START:MSG')}", None
        deadline = time.monotonic() + self.start_timeout_s
        while time.monotonic() < deadline:          # P9: the printer's own word, not the IOC's echo
            task = self._read("TASKID")
            if (self._read("JOB") == rec["filename"] and task and task != old_task
                    and self._read("STAT") not in (None, "idle", "complete", "stopped", "error")):
                return "started", "", task
            time.sleep(0.2)
        print_spool.revoke(self.spool, job)
        return "unconfirmed", (put_error or f"sent, but the printer didn't start it within "
                               f"{self.start_timeout_s:.0f} s") + ": look at its screen", None


POSTS = ("prepare", "submit", "approve", "reject")


def handle_get(desk: PrintDesk, frontend: str, person: Person, what: str, q: dict):
    """GET /print/<what> -> (code, JSON or a JPEG)."""
    if what == "cards" and frontend == "bot":
        return 200, {"cards": desk.cards()}
    if frontend != "bot" and not may_print(person):
        return 403, {"ok": False, "error": "only a resident can see print jobs"}
    if what == "jobs" and person is not UNKNOWN:
        desk.tick()
        return 200, {"jobs": desk.jobs()}
    if what == "picture":
        img = desk.picture((q.get("job") or [""])[0])
        return (200, img) if img else (404, {"ok": False, "error": "no picture for that job"})
    return 404, {"ok": False, "error": "not found"}


def from_env(gw, env) -> PrintDesk | None:
    """The desk, if this gateway was told it has the simulated printer. Never otherwise."""
    if env("HESTIA_PRINT_SIM", "") != "1" or not env("HESTIA_PRINT_SPOOL", ""):
        return None
    return PrintDesk(gw, spool=env("HESTIA_PRINT_SPOOL"), slicer=slicing.SimSlicer()).start()
