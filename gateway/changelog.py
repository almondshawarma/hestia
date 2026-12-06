"""The changelog: every write attempt, who sent it and what the device reported (design R8, R9).

An append-only SQLite table in a file the gateway alone writes. It's an event log, not a time
series, so it lives here and not in InfluxDB (right data, right store). A row is inserted as
`pending` BEFORE the device is touched and finished afterwards, so an attempt that crashes the
gateway mid-write still leaves its row (R8: recorded durably before answering). If the insert
fails, the gateway refuses the write: no log, no action.

Verdicts: confirmed | unconfirmed | sent | refused | error (the R7 answers), or pending while a
write is in flight (or forever, if the gateway died during it).
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

from access import Person, visible

SCHEMA = """
CREATE TABLE IF NOT EXISTS log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc       REAL    NOT NULL,          -- unix seconds, when the attempt arrived
    person       TEXT    NOT NULL,          -- a name from policy people:, or 'unknown'
    frontend     TEXT    NOT NULL,          -- web | bot | mcp | ? (bad credential)
    pv           TEXT    NOT NULL,
    value        TEXT,                      -- JSON of what was asked for
    verdict      TEXT    NOT NULL,          -- pending|confirmed|unconfirmed|sent|refused|error
    reason       TEXT,
    rbv          TEXT,                      -- JSON of the readback, when there is one
    rbv_severity INTEGER,                   -- its alarm severity (0 ok, 1 last-known, 3 invalid)
    rbv_ts       REAL
);
CREATE INDEX IF NOT EXISTS log_pv ON log(pv);
"""


class Changelog:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")      # on disk before we answer
        self._db.executescript(SCHEMA)
        self.last_error: str | None = None

    def _exec(self, sql: str, args: tuple = ()):
        with self._lock:
            try:
                cur = self._db.execute(sql, args)
                self.last_error = None
                return cur
            except sqlite3.Error as exc:
                self.last_error = f"log store: {exc}"
                raise

    def begin(self, person: Person, frontend: str, pv: str, value) -> int:
        """Record an attempt as pending. Raises if the row can't be written (then don't act)."""
        cur = self._exec("INSERT INTO log(ts_utc, person, frontend, pv, value, verdict) "
                         "VALUES (?,?,?,?,?, 'pending')",
                         (time.time(), person.name, frontend, pv, json.dumps(value)))
        return int(cur.lastrowid or 0)          # always set after an INSERT

    def finish(self, row: int, verdict: str, reason: str = "", rbv=None,
               rbv_severity: int | None = None, rbv_ts: float | None = None) -> None:
        self._exec("UPDATE log SET verdict=?, reason=?, rbv=?, rbv_severity=?, rbv_ts=? WHERE id=?",
                   (verdict, reason or None, None if rbv is None else json.dumps(rbv),
                    rbv_severity, rbv_ts, row))

    def record(self, person: Person, frontend: str, pv: str, value, verdict: str,
               reason: str = "") -> int:
        """One-shot row for an attempt that never reaches a device (refused, bad credential)."""
        row = self.begin(person, frontend, pv, value)
        self.finish(row, verdict, reason)
        return row

    def snapshot(self, dest_dir: str | Path, keep: int = 7) -> Path:
        """Write today's consistent copy of the log to dest_dir/gateway-YYYY-MM-DD.db (UTC) and keep
        the newest `keep`. The backup job copies the volume while the gateway runs, and a file copy
        of a WAL database can catch a checkpoint half-done; SQLite's backup API copies one
        transaction-consistent state instead. The copy is a single file (no -wal)."""
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / time.strftime("gateway-%Y-%m-%d.db", time.gmtime())
        tmp = dest.with_suffix(".tmp")
        out = sqlite3.connect(tmp)
        try:
            with self._lock:                    # a few ms for a log this size; writes wait
                self._db.backup(out)
            # the backup copies the WAL flag in the header; make the copy a plain one-file database
            # so opening it later (a restore, a query) doesn't grow -wal/-shm files beside it
            out.execute("PRAGMA journal_mode=DELETE")
        finally:
            out.close()
        os.replace(tmp, dest)                   # a reader never sees a half-written snapshot
        for old in sorted(dest_dir.glob("gateway-*.db"))[:-keep]:
            old.unlink()
        return dest

    def entries(self, viewer: Person, limit: int = 100) -> list[dict]:
        """Newest first, filtered (R9): an entry is yours to see if you sent it, or if its PV is
        visible to you. So owners see everything, and nobody sees another roommate's room."""
        out: list[dict] = []
        cur = self._exec("SELECT id, ts_utc, person, frontend, pv, value, verdict, reason, rbv, "
                         "rbv_severity, rbv_ts FROM log ORDER BY id DESC")
        for r in cur:
            row = dict(zip(("id", "ts", "person", "frontend", "pv", "value", "verdict", "reason",
                            "rbv", "rbv_severity", "rbv_ts"), r))
            mine = viewer.name != "unknown" and row["person"] == viewer.name
            if not (mine or (row["pv"] and visible(viewer, row["pv"]))):
                continue
            for k in ("value", "rbv"):
                row[k] = None if row[k] is None else json.loads(row[k])
            out.append(row)
            if len(out) >= limit:
                break
        return out

    def count(self) -> int:
        return int(self._exec("SELECT COUNT(*) FROM log").fetchone()[0])

    def healthy(self) -> tuple[bool, str]:
        """Unhealthy if the last statement failed (until a later one succeeds), or the file can't
        take a write lock now. The probe doesn't go through _exec, so it can't clear an error."""
        if self.last_error:
            return False, self.last_error
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                self._db.execute("ROLLBACK")
                return True, ""
            except sqlite3.Error as exc:
                return False, f"log store: {exc}"
