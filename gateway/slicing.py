"""Model in, G-code out (docs/design/printer-jobs.md, P5 and P6). The house makes every G-code it
prints: a person or their Claude sends a model and names a preset, never G-code.

SIM ONLY for now. SimSlicer stands in for the pinned slicer the Obelisk will run (still open: §8
Q10); its output isn't G-code any printer could run. The checks here are the real ones.
"""
from __future__ import annotations

from dataclasses import dataclass

import print_spool

BED_MM = (256.0, 256.0, 256.0)
# Not .3mf: a slicer's project file can carry settings and G-code of its own, past the preset.
KINDS = ("scad", "stl")


class SliceRefused(Exception):
    """This model can't be printed as asked; the message is for the person who asked."""


@dataclass(frozen=True)
class Preset:
    """What a preset may ask of the printer. The real ones will be files in slicer/presets/."""
    material: str
    nozzle_max: float       # degC; a slice hotter than its preset is refused (P6)
    bed_max: float


@dataclass(frozen=True)
class Slice:
    gcode: bytes
    seconds: int
    grams: float
    layers: int
    size_mm: tuple[float, float, float]
    nozzle: float           # the hottest the G-code goes
    bed: float


SIM_PRESETS = {"pla-0.20": Preset("PLA+", 220, 60), "petg-0.20": Preset("PETG", 250, 80)}


class SimSlicer:
    """A 20 mm cube, whatever the model says. Deterministic, so its hash is too."""

    def __init__(self, presets: dict[str, Preset] | None = None, **slice_overrides):
        self.presets = dict(presets or SIM_PRESETS)
        self.overrides = slice_overrides            # for tests: size_mm=..., nozzle=...

    def slice(self, model: bytes, kind: str, preset: str) -> Slice:
        p = self.presets[preset]
        made = {"gcode": f"; SIM, not printable\n; model {print_spool.sha256(model)}\n; preset {preset}\n".encode(),
                "seconds": 1159, "grams": 4.6, "layers": 100, "size_mm": (20.0, 20.0, 20.0),
                "nozzle": p.nozzle_max, "bed": p.bed_max}
        return Slice(**{**made, **self.overrides})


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
    if out.nozzle > limits.nozzle_max or out.bed > limits.bed_max:
        raise SliceRefused(f"the slice is hotter than its preset allows ({out.nozzle:g}/{out.bed:g} "
                           f"degC against {limits.nozzle_max:g}/{limits.bed_max:g})")
    return out, limits
