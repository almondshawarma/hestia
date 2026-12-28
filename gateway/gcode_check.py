"""Read a slice before it's offered to anyone (docs/design/printer-jobs.md, P5 and P6).

The slicer worker already compares every setting with the preset. This doesn't take its word, or the
slicer's: it works from the moves and the heater commands in the G-code, and from the few settings our
own preset file says to `expect`. What it's there to catch really happened: the slicer reporting
success with a 35 degC bed, or with a third of its settings replaced by defaults.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass

BED_MM = (256.0, 256.0, 256.0)
CORNER = (246.0, 20.0)          # the profile keeps X above, Y below this clear (the front right corner)
EDGE = 0.01                     # rounding

# Every command slicer 1.5.3.5 writes for our presets. Anything else is refused, not skipped: a
# command this can't read is one it can't check. A new slicer or profile may need more added here.
COMMANDS = {b"G1", b"G2", b"G21", b"G28", b"G90", b"G92", b"G180", b"M73", b"M83", b"M84", b"M104",
            b"M106", b"M109", b"M140", b"M190", b"M204", b"M6211", b"T0", b"BED_MESH_CALIBRATE",
            b"SET_PRESSURE_ADVANCE", b"SET_PRINT_STATS_INFO", b"SET_VELOCITY_LIMIT"}

HEATERS = {b"M104": "nozzle", b"M109": "nozzle", b"M6211": "nozzle",     # M6211: load filament
           b"M140": "bed", b"M190": "bed"}

_WORD = re.compile(rb"([XYZE])(-?\d*\.?\d+)")
_HEAT = re.compile(rb"([SQR])(\d+(?:\.\d+)?)(?!\S)")
_ARGS = re.compile(rb"(?:[A-Z]\d*(?:\.\d+)?(?:\s+|$))+")     # how the profiles spell a heater command
_TIME = re.compile(rb"(\d+)([dhms])")
_UNIT = {b"d": 86400, b"h": 3600, b"m": 60, b"s": 1}


class Wrong(Exception):
    """This G-code isn't what the preset asks for."""


@dataclass(frozen=True)
class Facts:
    seconds: int
    grams: float
    layers: int
    size_mm: tuple[float, float, float]     # everything laid down, brim and supports included
    nozzle: float                           # the hottest the G-code goes
    bed: float


def _same(a: str, b: str) -> bool:
    a, b = a.strip().strip('"'), b.strip().strip('"')
    try:
        return float(a) == float(b)
    except ValueError:
        return a == b


def _crosses_corner(x0: float, y0: float, x1: float, y1: float) -> bool:
    """Does the line go through the corner, even with both ends outside it?"""
    enter, leave = 0.0, 1.0
    for a, b in ((x0 - CORNER[0], x1 - CORNER[0]), (CORNER[1] - y0, CORNER[1] - y1)):
        if a <= 0 and b <= 0:
            return False
        if a <= 0:
            enter = max(enter, a / (a - b))
        elif b <= 0:
            leave = min(leave, a / (a - b))
    return leave - enter > 1e-6


def check(gcode: bytes, *, nozzle: float, bed: float, expect: dict[str, str]) -> Facts:
    """Walk the whole file. Raises Wrong with the first thing that isn't right.

    Elegoo's own start and end code is marked ;TYPE:Custom. It purges a line in front of the bed
    (Y -1.2), so the bed's edges apply to everything else, and its heater commands count like any."""
    x = y = z = 0.0
    lo, hi = [float("inf")] * 3, [float("-inf")] * 3
    custom = True
    now = {"nozzle": 0.0, "bed": 0.0}
    hottest = {"nozzle": 0.0, "bed": 0.0}
    want = {"nozzle": nozzle, "bed": bed}
    notes: dict[str, bytes] = {}
    settings: dict[str, str] = {}
    in_settings = laid = False
    warm = False                            # the heaters were right at the last look

    for raw in io.BytesIO(gcode):
        if raw[:1] != b";":
            code, _, rest = raw.partition(b";")[0].strip().partition(b" ")
            if not code:
                continue
            if code not in COMMANDS:
                raise Wrong(f"it uses {code[:40].decode('utf-8', 'replace')!r}, a command none of our "
                            f"presets should produce")
            if code == b"G1":
                e, x0, y0, moved = 0.0, x, y, False
                for axis, number in _WORD.findall(rest):
                    v = float(number)
                    if axis == b"X":
                        x, moved = v, True
                    elif axis == b"Y":
                        y, moved = v, True
                    elif axis == b"Z":
                        z = v
                    else:
                        e = v
                if custom or not moved or e <= 0:
                    continue
                if not warm:
                    for part in ("nozzle", "bed"):
                        if now[part] != want[part]:
                            raise Wrong(f"it prints with the {part} at {now[part]:g} degC; the preset "
                                        f"says {want[part]:g}")
                    warm = True
                laid = True
                for i, v in enumerate((x, y, z)):
                    if v < lo[i]:
                        lo[i] = v
                    if v > hi[i]:
                        hi[i] = v
                    if v < -EDGE or v > BED_MM[i] + EDGE:
                        raise Wrong(f"it prints outside the bed, at {'XYZ'[i]} {v:g}")
                if (x > CORNER[0] or x0 > CORNER[0]) and _crosses_corner(x0, y0, x, y):
                    raise Wrong(f"it prints in the bed's front right corner ({x:g}, {y:g}), which the "
                                f"printer needs clear: make it smaller")
            elif code == b"G2" and not custom:
                raise Wrong("it prints an arc, which this can't follow")
            elif code == b"G92" and re.search(rb"[XYZ]", rest):
                raise Wrong("it moves the origin, so its position can't be checked")
            elif part := HEATERS.get(code):
                found = _HEAT.findall(rest)
                if not _ARGS.fullmatch(rest) or b"S" not in dict(found):
                    raise Wrong(f"it sets a heater in a way this can't read: {raw[:60].decode('utf-8', 'replace').strip()!r}")
                for letter, number in found:
                    t = float(number)
                    hottest[part] = max(hottest[part], t)
                    if letter == b"S":
                        now[part], warm = t, False
        elif raw.startswith(b";TYPE:"):
            custom = raw.startswith(b";TYPE:Custom")
        elif raw.startswith(b"; CONFIG_BLOCK_START"):
            in_settings = True
        elif in_settings:
            key, _, value = raw[2:].decode("utf-8", "replace").partition(" = ")
            settings[key] = value.strip()
        elif b" = " in raw or b": " in raw:
            key, _, note = raw[2:].partition(b" = " if b" = " in raw else b": ")
            notes[key.decode("utf-8", "replace")] = note.strip()

    if not laid:
        raise Wrong("nothing is printed")
    for part in ("nozzle", "bed"):
        if hottest[part] > want[part]:
            raise Wrong(f"the slice is hotter than its preset allows: the {part} goes to "
                        f"{hottest[part]:g} degC, not {want[part]:g}")
    for key, value in expect.items():
        if key not in settings or not _same(settings[key], value):
            raise Wrong(f"{key} is {settings.get(key, 'missing')!r}; the preset says {value!r}")
    try:
        seconds = sum(int(n) * _UNIT[u] for n, u in
                      _TIME.findall(notes["estimated printing time (normal mode)"]))
        grams, layers = float(notes["total filament used [g]"]), int(notes["total layer number"])
    except (KeyError, ValueError):
        raise Wrong("it has no estimate of its time, filament and layers") from None
    if seconds <= 0 or grams <= 0 or layers <= 0:
        raise Wrong(f"its estimate makes no sense ({seconds} s, {grams:g} g, {layers} layers)")
    return Facts(seconds, grams, layers, tuple(round(h - l, 1) for l, h in zip(lo, hi)),
                 hottest["nozzle"], hottest["bed"])
