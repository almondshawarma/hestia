"""An in-memory dimmer for `light_ioc.py --sim`, the gateway tests, and as a reference driver."""
from __future__ import annotations

from collections.abc import Mapping

from .base import LightDriver, LightState


class SimLight(LightDriver):
    name = "sim"

    def __init__(self, host: str = "", env: Mapping[str, str] | None = None, tag: str = ""):
        super().__init__(host, env or {}, tag)
        self.on, self.level = False, 50

    def read_state(self) -> LightState:
        return LightState(reachable=True, on=self.on, level=self.level)

    def set_power(self, on: bool) -> None:
        self.on = bool(on)

    def set_level(self, level: int) -> None:
        self.level = max(1, min(100, int(level)))
