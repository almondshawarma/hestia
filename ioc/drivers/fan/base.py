"""The vendor-neutral fan driver contract: the layer fan_ioc.py talks to.

Same rules as the TV and light drivers: synchronous (the IOC calls from a worker thread), and never
a faked readback. Mode names are brand-neutral; a driver maps them to its own codes.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field

MODES = ("normal", "natural", "sleep", "auto")
TIMER_MAX_H = 12          # the most any fan's timer may be asked for (the gateway's ceiling)


@dataclass
class FanState:
    """One snapshot. None means "couldn't read it"."""
    reachable: bool = False
    on: bool | None = None
    speed: int | None = None        # 1..max_speed
    osc: bool | None = None
    mode: str | None = None         # one of MODES
    timer_h: int | None = None      # hours left on the fan's own off timer, 0 = none
    temp_c: float | None = None     # the fan's own thermometer (biased by its motor)
    extra: dict = field(default_factory=dict)


class FanDriver(ABC):
    """One vendor's fan. Constructed as Driver(host, env, tag); `tag` (e.g. RMB_FAN1) names this
    device's secrets in env."""

    name = "abstract"
    max_speed = 5
    timer_max_h = TIMER_MAX_H   # this fan's own longest timer; the IOC never asks for more

    def __init__(self, host: str, env: Mapping[str, str], tag: str = ""):
        self.host, self.env, self.tag = host, env, tag

    def connect(self) -> None:
        """Probe the device. Called before the first read and again after errors. May raise."""

    @abstractmethod
    def read_state(self) -> FanState:
        """Must not raise for an unreachable fan: return reachable=False, with the reason in
        extra["error"]. The IOC logs that when it changes, so keep countdowns and times out of it."""

    @abstractmethod
    def set_power(self, on: bool) -> None: ...

    @abstractmethod
    def set_speed(self, speed: int) -> None: ...

    @abstractmethod
    def set_osc(self, on: bool) -> None: ...

    @abstractmethod
    def set_mode(self, mode: str) -> None: ...

    @abstractmethod
    def set_timer(self, hours: int) -> None:
        """The fan's OWN off timer, 1..timer_max_h hours (0 = cancel; the IOC never sends 0)."""

    def describe(self) -> str:
        return self.name
