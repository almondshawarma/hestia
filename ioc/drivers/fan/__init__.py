"""Fan drivers. Register a new brand here; fan_ioc.py and the PVs stay the same.

Vendor libraries are imported inside each driver's methods, so listing PVs (the gateway does) never
needs tinytuya installed.
"""
from __future__ import annotations

from collections.abc import Mapping

from .base import MODES, TIMER_MAX_H, FanDriver, FanState
from .sim import SimFan
from .tuya import TuyaFan

DRIVERS: dict[str, type[FanDriver]] = {
    SimFan.name: SimFan,
    TuyaFan.name: TuyaFan,
}


def make_driver(name: str, host: str, env: Mapping[str, str], tag: str = "") -> FanDriver:
    try:
        cls = DRIVERS[name]
    except KeyError:
        raise SystemExit(f"unknown fan driver {name!r}; have: {', '.join(DRIVERS)}") from None
    return cls(host, env, tag)


__all__ = ["DRIVERS", "MODES", "TIMER_MAX_H", "FanDriver", "FanState", "make_driver"]
