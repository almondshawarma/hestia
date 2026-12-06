"""Scenes: named lists of writes that the gateway runs as the person who asked.

Design: docs/design/devices-and-scenes.md (D6, D7). A scene is only a list of ordinary writes, so
each step gets the same policy, pacing, readback and log as a write from any front-end, and a scene
can never do anything its caller couldn't do one write at a time.

The file (HESTIA_SCENES, default scenes/scenes.yaml; gitignored, since schedules show routines):

    scenes:
      movie:
        title: Movie night               # optional, for front-ends
        steps:
          - {pv: HES:LR:SW:LIGHT:VAL, value: 0}
          - {pv: HES:LR:TV1:PWR:VAL, value: 1}
          - {wait: 8}                     # ends a batch: the TV needs to boot before an app
          - {pv: HES:LR:TV1:APP:VAL, value: Netflix}
    schedules: [...]                      # read by scenes/scheduler.py, not here

Steps between waits run together (in parallel), so a scene of three devices takes as long as the
slowest device, not the sum. The file is re-read when it changes; a bad file refuses scenes (with
the reason) and never affects ordinary writes.
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from access import Person, coerce, visible, writable_kind

MAX_STEPS = 20
MAX_WAIT_S = 30.0
MAX_TOTAL_WAIT_S = 60.0     # a scene must answer before a front-end gives up on it (90 s)
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
DONE = ("confirmed", "sent")        # a step that did what it could: sent = no readback exists


@dataclass(frozen=True)
class Step:
    pv: str | None = None
    value: object = None
    wait: float = 0.0


@dataclass(frozen=True)
class Scene:
    name: str
    title: str
    steps: tuple[Step, ...]

    def writes(self) -> list[Step]:
        return [s for s in self.steps if s.pv]

    def visible_to(self, person: Person) -> bool:
        """A scene that touches a room is shown only to people who can see every PV in it."""
        return all(visible(person, s.pv) for s in self.writes())

    def summary(self) -> dict:
        return {"name": self.name, "title": self.title or self.name,
                "pvs": [s.pv for s in self.writes()]}


class SceneError(ValueError):
    pass


def parse(cfg, catalog: set[str] | None = None) -> dict[str, Scene]:
    """Validate the `scenes:` section. Anything surprising is an error, not a guess."""
    if cfg is None:
        return {}
    if not isinstance(cfg, dict):
        raise SceneError("expected a mapping at the top")
    extra = set(cfg) - {"scenes", "schedules"}
    if extra:
        raise SceneError(f"unknown top-level key(s) {sorted(extra)}")
    raw = cfg.get("scenes") or {}
    if not isinstance(raw, dict):
        raise SceneError("`scenes:` must be a mapping of name -> scene")
    book: dict[str, Scene] = {}
    for name, spec in raw.items():
        where = f"scenes.{name}"
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise SceneError(f"{where}: names are lowercase letters, digits, - and _ (max 32)")
        if not isinstance(spec, dict) or set(spec) - {"title", "steps"}:
            raise SceneError(f"{where}: expected {{title?, steps}}")
        steps_raw = spec.get("steps")
        if not isinstance(steps_raw, list) or not steps_raw:
            raise SceneError(f"{where}.steps: expected a non-empty list")
        if len(steps_raw) > MAX_STEPS:
            raise SceneError(f"{where}.steps: more than {MAX_STEPS} steps")
        steps = []
        for i, st in enumerate(steps_raw):
            at = f"{where}.steps[{i}]"
            if isinstance(st, dict) and set(st) == {"wait"}:
                w = st["wait"]
                if isinstance(w, bool) or not isinstance(w, (int, float)) or not 0 < w <= MAX_WAIT_S:
                    raise SceneError(f"{at}: wait is seconds, 0-{MAX_WAIT_S:g}")
                steps.append(Step(wait=float(w)))
                continue
            if not isinstance(st, dict) or set(st) != {"pv", "value"}:
                raise SceneError(f"{at}: expected {{pv, value}} or {{wait}}")
            pv = st["pv"]
            if not isinstance(pv, str) or not writable_kind(pv):
                raise SceneError(f"{at}: {pv!r} is not a writable PV")
            if catalog is not None and pv not in catalog:
                raise SceneError(f"{at}: {pv} is not served by any IOC")
            try:
                coerce(pv, st["value"])
            except ValueError as exc:
                raise SceneError(f"{at}: bad value for {pv}: {exc}") from None
            steps.append(Step(pv=pv, value=st["value"]))
        if not any(s.pv for s in steps):
            raise SceneError(f"{where}: no writes")
        if sum(s.wait for s in steps) > MAX_TOTAL_WAIT_S:
            raise SceneError(f"{where}: waits add up to more than {MAX_TOTAL_WAIT_S:g} s")
        title = spec.get("title") or ""
        book[name] = Scene(name, str(title), tuple(steps))
    return book


class SceneBook:
    """The scenes file, re-read whenever it changes. A missing file is no scenes, not an error."""

    def __init__(self, path: str | Path | None, catalog: set[str] | None = None):
        self.path = Path(path) if path else None
        self.catalog = catalog
        self._lock = threading.Lock()
        self._mtime: object = object()
        self._book: dict[str, Scene] = {}
        self._error: str | None = None

    def load(self) -> tuple[dict[str, Scene], str | None]:
        with self._lock:
            try:
                mtime: object = self.path.stat().st_mtime_ns if self.path else None
            except OSError:
                mtime = None
            if mtime != self._mtime:
                self._mtime = mtime
                if mtime is None:
                    self._book, self._error = {}, None
                else:
                    import yaml
                    try:
                        self._book = parse(yaml.safe_load(self.path.read_text(encoding="utf-8")),
                                           self.catalog)
                        self._error = None
                        print(f"[gateway] scenes loaded: {', '.join(self._book) or 'none'}", flush=True)
                    except (yaml.YAMLError, SceneError) as exc:
                        self._book, self._error = {}, f"{self.path.name}: {exc}"
                        print(f"[gateway] SCENES INVALID, refusing scenes: {self._error}", flush=True)
            return self._book, self._error


def batches(scene: Scene) -> list[tuple[list[Step], float]]:
    """Split a scene at its waits: [(steps to run together, seconds to wait after them), ...]."""
    out: list[tuple[list[Step], float]] = []
    cur: list[Step] = []
    for st in scene.steps:
        if st.pv:
            cur.append(st)
        else:
            out.append((cur, st.wait))
            cur = []
    if cur:
        out.append((cur, 0.0))
    return out


def run(scene: Scene, write: Callable[[Step], dict], sleep=time.sleep) -> list[dict]:
    """Run every batch; steps in a batch at once. Returns each step's write answer, in order."""
    answers: list[dict] = []
    for steps, wait in batches(scene):
        if steps:
            with ThreadPoolExecutor(max_workers=len(steps)) as pool:
                for st, ans in zip(steps, pool.map(write, steps)):
                    answers.append({**ans, "pv": st.pv, "value": st.value})
        if wait:
            sleep(wait)
    return answers


def outcome(answers: list[dict]) -> str:
    """ok: every step confirmed (or sent, where the device has no readback). failed: none did.
    partial: some did; the answer's `error` names the rest (D6)."""
    done = sum(a.get("verdict") in DONE for a in answers)
    return "ok" if done == len(answers) else "failed" if done == 0 else "partial"
