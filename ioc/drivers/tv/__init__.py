"""TV drivers. Register a new brand here, then run `python tv_ioc.py --driver <name> --tv <ip>`."""
from __future__ import annotations

from collections.abc import Mapping

from .base import (GENERIC_KEYS, Cap, Quality, Refused, TVDriver, TVState, Unsupported,
                   derive_now_playing)
from .samsung_tizen import SamsungTizen
from .sim import SimTV

DRIVERS: dict[str, type[TVDriver]] = {
    SimTV.name: SimTV,
    SamsungTizen.name: SamsungTizen,
}


def make_driver(name: str, host: str, env: Mapping[str, str]) -> TVDriver:
    try:
        cls = DRIVERS[name]
    except KeyError:
        raise SystemExit(f"unknown TV driver {name!r}; have: {', '.join(DRIVERS)}") from None
    return cls(host, env)


__all__ = ["DRIVERS", "GENERIC_KEYS", "Cap", "Quality", "Refused", "TVDriver", "TVState",
           "Unsupported", "derive_now_playing", "make_driver"]
