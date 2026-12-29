#!/usr/bin/env python3
"""Hestia scheduler: runs scenes at set times, through the write gateway like any front-end.

Design: docs/design/devices-and-scenes.md (D8). It holds no device access and no policy. At each
scheduled time it asks the gateway to run a scene as the person the schedule names, and the gateway
checks that person's access, runs every step as an ordinary write and logs it as `sched:scene:<name>`.

Schedules live in the same file as the scenes (HESTIA_SCENES, default scenes/scenes.yaml):

    schedules:
      - {scene: bedtime, at: "23:30", days: weekdays, as: olive}
      - {scene: wake,    at: "07:45", days: [sat, sun], as: olive}

`days` is daily | weekdays | weekends | a list of mon..sun. `as` is a person's name from the
gateway's policy. A run that comes due more than GRACE_S late (the Obelisk was down) is skipped, not
run late: a fan switching on at 04:00 is worse than a missed scene.

`at` is in HESTIA_TZ (a name such as Europe/Paris), or without it the machine's own time zone, which
on a server is often UTC.

    HESTIA_GW_SECRET_SCHED=... HESTIA_GATEWAY_URL=http://127.0.0.1:8098 python scenes/scheduler.py
    python scenes/scheduler.py --check       # validate the file, print the next runs, exit
"""
from __future__ import annotations

import argparse
import os
import sys
import time as _time
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bots"))

from gateway_client import GatewayClient, GatewayDown, describe_scene  # noqa: E402

GRACE_S = 300          # D8: a run more than 5 min late is skipped
TICK_S = 15            # checks this often, so a run is at most ~15 s late (D8: within 60 s)
LOG_SKIPS_WITHIN = timedelta(hours=6)   # older misses at startup are skipped silently
DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
DAY_SETS = {"daily": set(range(7)), "weekdays": set(range(5)), "weekends": {5, 6}}


@dataclass(frozen=True)
class Schedule:
    scene: str
    at: time
    days: frozenset
    person: str

    def label(self) -> str:
        return f"{self.scene} at {self.at:%H:%M} as {self.person}"


class ScheduleError(ValueError):
    pass


def parse(cfg) -> list[Schedule]:
    if cfg is None:
        return []
    raw = (cfg.get("schedules") or []) if isinstance(cfg, dict) else None
    if not isinstance(raw, list):
        raise ScheduleError("`schedules:` must be a list")
    out = []
    for i, s in enumerate(raw):
        where = f"schedules[{i}]"
        if not isinstance(s, dict) or set(s) - {"scene", "at", "days", "as"} or \
                not {"scene", "at", "as"} <= set(s):
            raise ScheduleError(f"{where}: expected {{scene, at, as, days?}}")
        try:
            hh, mm = str(s["at"]).split(":")
            at = time(int(hh), int(mm))
        except ValueError:
            raise ScheduleError(f"{where}.at: expected \"HH:MM\" (24 h), got {s['at']!r}") from None
        d = s.get("days", "daily")
        if isinstance(d, str) and d in DAY_SETS:
            days = DAY_SETS[d]
        elif isinstance(d, list) and d and all(str(x).lower()[:3] in DAYS for x in d):
            days = {DAYS[str(x).lower()[:3]] for x in d}
        else:
            raise ScheduleError(f"{where}.days: daily | weekdays | weekends | [mon, ...]")
        if not str(s["scene"]).strip() or not str(s["as"]).strip():
            raise ScheduleError(f"{where}: scene and as can't be empty")
        out.append(Schedule(str(s["scene"]), at, frozenset(days), str(s["as"])))
    return out


def key(s: Schedule, day: date) -> tuple:
    """What `done` remembers: the schedule's content, not its place in the file, so editing the
    file (reordering, adding one) never makes a run that already happened look new."""
    return (s.scene, s.at, s.person, day)


def due(schedules: list[Schedule], now: datetime, done: set) -> list[tuple[int, date, float]]:
    """Every (schedule index, date, seconds late) whose time has come and that hasn't been handled.
    Looks at yesterday too, so a 23:59 run isn't lost to a tick just after midnight."""
    out = []
    for i, s in enumerate(schedules):
        for day in (now.date() - timedelta(days=1), now.date()):
            target = datetime.combine(day, s.at, tzinfo=now.tzinfo)
            if day.weekday() in s.days and target <= now and key(s, day) not in done:
                out.append((i, day, (now - target).total_seconds()))
    return out


def load(path: Path) -> list[Schedule]:
    import yaml
    if not path.is_file():
        return []
    return parse(yaml.safe_load(path.read_text(encoding="utf-8")))


def now_local() -> datetime:
    tz = os.environ.get("HESTIA_TZ")
    if tz:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(tz))
    return datetime.now().astimezone()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="validate the schedules, print them, exit")
    args = ap.parse_args()
    path = Path(os.environ.get("HESTIA_SCENES", str(REPO / "scenes" / "scenes.yaml")))
    if args.check:
        for s in load(path):
            print(f"{s.label()} on {sorted(s.days)}")
        return

    gw = GatewayClient("sched")
    schedules, mtime, started = [], None, now_local()
    done: set = set()
    print(f"[sched] watching {path}; grace {GRACE_S}s", flush=True)
    while True:
        try:
            m = path.stat().st_mtime_ns if path.is_file() else None
            if m != mtime:
                mtime = m
                schedules = load(path)     # `done` is kept: an edit must not re-run today's scenes
                print(f"[sched] {len(schedules)} schedule(s): "
                      f"{'; '.join(s.label() for s in schedules) or 'none'}", flush=True)
        except Exception as exc:  # noqa: BLE001 (a bad edit: keep the last good schedules)
            print(f"[sched] schedules file invalid, keeping the last good ones: {exc}", flush=True)
        now = now_local()
        done = {k for k in done if k[-1] >= now.date() - timedelta(days=2)}   # only what due() checks
        for i, day, late in due(schedules, now, done):
            done.add(key(schedules[i], day))
            s = schedules[i]
            if late > GRACE_S:
                if now - timedelta(seconds=late) > started - LOG_SKIPS_WITHIN:
                    print(f"[sched] SKIPPED {s.label()} on {day}: {late / 60:.0f} min late", flush=True)
                continue
            try:
                result = gw.scene(s.person, s.scene)
                print(f"[sched] {s.label()}: {describe_scene(result)}", flush=True)
            except GatewayDown as exc:
                print(f"[sched] {s.label()}: gateway down ({exc}); not retried", flush=True)
        _time.sleep(TICK_S)


if __name__ == "__main__":
    main()
