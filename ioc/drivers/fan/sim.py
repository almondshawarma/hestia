"""An in-memory tower fan for `fan_ioc.py --sim`, the gateway tests, and as a reference driver."""
from __future__ import annotations

from collections.abc import Mapping

from .base import MODES, FanDriver, FanState


class SimFan(FanDriver):
    name = "sim"
    max_speed = 5
    timer_max_h = 6            # like the OmniBreeze 5M-F: cancel, 1h..6h

    def __init__(self, host: str = "", env: Mapping[str, str] | None = None, tag: str = ""):
        super().__init__(host, env or {}, tag)
        self.s = FanState(reachable=True, on=False, speed=1, osc=False, mode="normal",
                          timer_h=0, temp_c=22.0)

    def read_state(self) -> FanState:
        return FanState(**{**self.s.__dict__, "extra": {}})

    def set_power(self, on: bool) -> None:
        self.s.on = bool(on)
        if not on:
            self.s.timer_h = 0          # like the real fan: off clears the timer

    def set_speed(self, speed: int) -> None:
        self.s.speed = max(1, min(self.max_speed, int(speed)))

    def set_osc(self, on: bool) -> None:
        self.s.osc = bool(on)

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"mode {mode!r}")
        self.s.mode = mode

    def set_timer(self, hours: int) -> None:
        self.s.timer_h = max(0, min(self.timer_max_h, int(hours)))
