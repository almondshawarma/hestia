"""The folder the write gateway hands print jobs over in (docs/design/printer-jobs.md, P7).

The gateway writes a job's G-code, and, once a resident has approved it, an approval record. The IOC
starts a job only by claiming that record: it must exist, be fresh, and match the G-code's hash. The
claim renames the record, so one approval is good for one start, whatever restarts in between. A
job id written to START:VAL by anything else (a stray caput) finds no record and does nothing.

Both sides import this file, so there is one definition of the format.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

JOB_ID = re.compile(r"[0-9a-z]{4,20}")          # also what keeps a job id from naming another path


class NotApproved(Exception):
    """This job may not start; the message says why (short: it has to fit a 40-byte CA string)."""


def _path(spool: Path, job: str, suffix: str) -> Path:
    if not JOB_ID.fullmatch(job):
        raise NotApproved("not a job id")
    return Path(spool) / f"{job}{suffix}"


def gcode_path(spool: Path, job: str) -> Path:
    return _path(spool, job, ".gcode")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def approve(spool: Path, job: str, *, filename: str, gcode_sha256: str, approved_by: str,
            expires: float) -> None:
    """Gateway only: write the approval record, whole or not at all."""
    dest = _path(spool, job, ".approved.json")
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps({"job": job, "filename": filename, "gcode_sha256": gcode_sha256,
                               "approved_by": approved_by, "expires": expires}), encoding="utf-8")
    os.replace(tmp, dest)


def revoke(spool: Path, job: str) -> None:
    """Gateway only: withdraw an approval nobody claimed (the start didn't reach the IOC)."""
    _path(spool, job, ".approved.json").unlink(missing_ok=True)


def claim(spool: Path, job: str, now: float) -> tuple[str, bytes]:
    """IOC only: use up the job's approval -> (the name to print it under, the G-code)."""
    record = _path(spool, job, ".approved.json")
    used = _path(spool, job, ".used.json")
    try:
        os.replace(record, used)                # atomic: of two claims, one finds nothing
    except OSError:
        raise NotApproved("no approval for this job") from None
    try:
        rec = json.loads(used.read_text(encoding="utf-8"))
        gcode = gcode_path(spool, job).read_bytes()
        filename, expires, want = str(rec["filename"]), float(rec["expires"]), rec["gcode_sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        raise NotApproved("approval unreadable") from None
    if now > expires:
        raise NotApproved("approval expired")
    if rec.get("job") != job or sha256(gcode) != want:
        raise NotApproved("G-code isn't what was approved")
    return filename, gcode
