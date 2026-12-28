"""Model in, G-code out (docs/design/printer-jobs.md, P5 and P6). The house makes every G-code it
prints: a person or their Claude sends a model and names a preset, never G-code.

FolderSlicer is the real thing: it hands the model to the slicer's own container (slicer/worker.py)
through a shared folder, then reads the G-code that comes back (gcode_check.py) before anyone sees it.
SimSlicer is for tests and demos without one; its output isn't G-code any printer could run.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import gcode_check
import print_spool

PRESET_DIR = Path(__file__).resolve().parent.parent / "slicer" / "presets"
SLICE_WAIT_S = 330.0            # the worker gives up on a model after 300
SLICER_GONE_S = 20.0            # it touches `alive` several times a second, slicing or not
MAX_GCODE = 128 * 1024 * 1024

BED_MM = (256.0, 256.0, 256.0)
# Not .3mf: a slicer's project file can carry settings and G-code of its own, past the preset.
KINDS = ("scad", "stl")


class SliceRefused(Exception):
    """This model can't be printed as asked; the message is for the person who asked."""
    code, verdict = 400, "refused"


class SlicerTrouble(SliceRefused):
    """Not the model's fault: the slicer is missing, busy, or didn't do what its preset says."""
    code, verdict = 503, "error"


@dataclass(frozen=True)
class Preset:
    """What a slice made with this preset must be. The files are slicer/presets/*.json, the same ones
    the slicer's image is built from."""
    material: str
    nozzle: float           # degC; a slice that prints hotter or colder is refused (P6)
    bed: float
    expect: dict = field(default_factory=dict)      # settings the G-code must say it used


def load_presets(folder: Path = PRESET_DIR) -> dict[str, Preset]:
    out = {}
    for f in sorted(Path(folder).glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        out[f.stem] = Preset(d["material"], d["nozzle"], d["bed"], d["expect"])
    return out


@dataclass(frozen=True)
class Slice:
    gcode: bytes
    seconds: int
    grams: float
    layers: int
    size_mm: tuple[float, float, float]
    nozzle: float           # the hottest the G-code goes
    bed: float
    warnings: tuple[str, ...] = ()      # what the slicer said about it, for the person deciding


class SimSlicer:
    """A 20 mm cube, whatever the model says. Deterministic, so its hash is too."""

    def __init__(self, presets: dict[str, Preset] | None = None, **slice_overrides):
        self.presets = dict(presets or load_presets())
        self.overrides = slice_overrides            # for tests: size_mm=..., nozzle=...

    def slice(self, model: bytes, kind: str, preset: str) -> Slice:
        p = self.presets[preset]
        made = {"gcode": f"; SIM, not printable\n; model {print_spool.sha256(model)}\n; preset {preset}\n".encode(),
                "seconds": 1159, "grams": 4.6, "layers": 100, "size_mm": (20.0, 20.0, 20.0),
                "nozzle": p.nozzle, "bed": p.bed}
        return Slice(**{**made, **self.overrides})


class FolderSlicer:
    """The slicer in its container. One model at a time; the folder is the only thing they share."""

    def __init__(self, root: str | Path, presets: dict[str, Preset] | None = None,
                 wait_s: float = SLICE_WAIT_S):
        self.root, self.wait_s = Path(root), wait_s
        self.presets = dict(presets or load_presets())
        self._one = threading.Lock()

    def _gone(self) -> bool:
        try:
            return time.time() - (self.root / "alive").stat().st_mtime > SLICER_GONE_S
        except OSError:
            return True

    def slice(self, model: bytes, kind: str, preset: str) -> Slice:
        if not self._one.acquire(blocking=False):
            raise SlicerTrouble("another model is being sliced: try again in a minute")
        try:
            if self._gone():
                raise SlicerTrouble("the slicer isn't running")
            self._sweep()
            job = self.root / secrets.token_hex(8)
            try:
                return self._read(self._ask(job, model, kind, preset), job, preset)
            finally:
                shutil.rmtree(job, ignore_errors=True)
        finally:
            self._one.release()

    def _sweep(self) -> None:
        """Nothing else is being sliced, so any job still here is from a gateway that stopped."""
        for old in self.root.iterdir():
            if re.fullmatch(r"\.?[0-9a-f]{16}", old.name):
                shutil.rmtree(old, ignore_errors=True)

    def _ask(self, job: Path, model: bytes, kind: str, preset: str) -> dict:
        draft = job.with_name("." + job.name)       # renamed when complete: never read half-written
        draft.mkdir()
        (draft / "model").write_bytes(model)
        (draft / "request.json").write_text(json.dumps({"kind": kind, "preset": preset}), encoding="utf-8")
        os.chmod(draft, 0o777)                      # the slicer runs as a different user, not root
        draft.rename(job)
        deadline = time.monotonic() + self.wait_s
        while time.monotonic() < deadline:
            try:
                return json.loads((job / "result.json").read_text(encoding="utf-8"))
            except FileNotFoundError:
                pass
            if self._gone():
                raise SlicerTrouble("the slicer stopped while slicing this")
            time.sleep(0.1)
        raise SlicerTrouble(f"no answer from the slicer in {self.wait_s:.0f} s")

    def _read(self, result: dict, job: Path, preset: str) -> Slice:
        if not result.get("ok"):
            kind = SliceRefused if result.get("fault") == "model" else SlicerTrouble
            raise kind(str(result.get("error") or "the slicer gave no reason")[:500])
        out = job / "out.gcode"
        if out.is_symlink() or not out.is_file() or out.stat().st_size > MAX_GCODE:
            raise SlicerTrouble("the slicer's G-code is missing or too big")
        gcode, p = out.read_bytes(), self.presets[preset]
        try:
            f = gcode_check.check(gcode, nozzle=p.nozzle, bed=p.bed, expect=p.expect)
        except gcode_check.Wrong as exc:
            raise SlicerTrouble(f"the G-code didn't pass our check: {exc}") from None
        return Slice(gcode, f.seconds, f.grams, f.layers, tuple(result.get("size_mm") or f.size_mm),
                     f.nozzle, f.bed, tuple(str(w)[:200] for w in result.get("warnings") or [])[:5])


def check_model(model: bytes, kind) -> None:
    """Refuse G-code, and a file that isn't what it's called, before a slicer sees it."""
    if kind not in KINDS:
        raise SliceRefused(f"send a model ({', '.join(KINDS)}), not {str(kind)[:20]!r}: the house "
                           f"makes the G-code")
    if not model:
        raise SliceRefused("the model is empty")
    ok = {"stl": model[:5].lower() == b"solid"
          or len(model) == 84 + 50 * int.from_bytes(model[80:84], "little"),
          "scad": b"\x00" not in model}[kind]
    if not ok:
        raise SliceRefused(f"that isn't a {kind} file")


def make(slicer, model: bytes, kind, preset) -> tuple[Slice, Preset]:
    """Check, slice, check again. Raises SliceRefused."""
    check_model(model, kind)
    if not isinstance(preset, str) or preset not in slicer.presets:
        raise SliceRefused(f"no such preset; there are: {', '.join(sorted(slicer.presets))}")
    limits, out = slicer.presets[preset], slicer.slice(model, kind, preset)
    if any(s > b for s, b in zip(out.size_mm, BED_MM)):
        raise SliceRefused("too big for the bed: " + " x ".join(f"{s:g}" for s in out.size_mm)
                           + " mm, and it takes " + " x ".join(f"{b:g}" for b in BED_MM))
    if out.nozzle > limits.nozzle or out.bed > limits.bed:
        raise SliceRefused(f"the slice is hotter than its preset allows ({out.nozzle:g}/{out.bed:g} "
                           f"degC against {limits.nozzle:g}/{limits.bed:g})")
    return out, limits
