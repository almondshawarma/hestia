"""Brightness curve: a person's 1-100 % <-> the device's own level, inside the calibrated range.

The sweep (tools/light_sweep.py) finds two numbers per light:
  lo  the lowest device level that's steady (no flicker, no buzz) -> what 1 % means
  hi  where brightness stops visibly rising                       -> what 100 % means
and they go in the light's spec: RMB:GLOBE1=kasa@<host>#lo-hi.

Both functions must be monotonic and hit the endpoints exactly (1 -> lo, 100 -> hi). Several
percentages can share one device level when lo..hi is narrow, so to_percent can't always undo
to_device; light_ioc.py handles that by reporting the percentage last commanded for as long as the
device still reports the level it maps to (the device did confirm that level).
"""
from __future__ import annotations


def to_device(pct: int, lo: int, hi: int) -> int:
    """A person's 1-100 % -> the device level to send (lo..hi).

    TODO(Aman): choose the curve. This placeholder is linear in the device's level, which is NOT
    linear in how bright it looks: eyes respond roughly to a power of luminance (Stevens), so the
    bottom quarter of a linear dimmer usually holds most of the visible change and the top half
    looks almost flat. Options: linear (below), a power law (device = lo + (hi-lo)*x**gamma with
    x = (pct-1)/99, gamma ~ 2), or the CIE L* curve. What the KP405's own level means (is it
    already perceptual?) is something the sweep can tell you.
    """
    pct = max(1, min(100, int(pct)))
    return round(lo + (pct - 1) * (hi - lo) / 99)


def to_percent(level: int, lo: int, hi: int) -> int:
    """The device's level -> a person's 1-100 %, the inverse of to_device. A level outside lo..hi
    (someone used the Kasa app) clamps to 1 or 100."""
    level = max(lo, min(hi, int(level)))
    return round(1 + (level - lo) * 99 / (hi - lo))
