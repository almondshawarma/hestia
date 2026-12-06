"""Dimmable-light drivers. Register a new brand here; light_ioc.py and the PVs stay the same.

Vendor libraries are imported inside each driver's methods, so listing PVs (the gateway does) never
needs python-kasa installed.
"""
from __future__ import annotations

from collections.abc import Mapping

from .base import LightDriver, LightState
from .curve import to_device, to_percent
from .kasa import KasaDimmer
from .sim import SimLight

DRIVERS: dict[str, type[LightDriver]] = {
    SimLight.name: SimLight,
    KasaDimmer.name: KasaDimmer,
}


def make_driver(name: str, host: str, env: Mapping[str, str], tag: str = "") -> LightDriver:
    try:
        cls = DRIVERS[name]
    except KeyError:
        raise SystemExit(f"unknown light driver {name!r}; have: {', '.join(DRIVERS)}") from None
    return cls(host, env, tag)


__all__ = ["DRIVERS", "LightDriver", "LightState", "make_driver", "to_device", "to_percent"]
