"""The vendor-neutral dimmable-light driver contract: the layer light_ioc.py talks to.

Same rules as drivers/tv/base.py: drivers are synchronous (the IOC calls them from a worker thread),
and a driver never fakes a readback. A driver speaks the DEVICE's own level (1-100 on the device);
mapping a person's 1-100 % onto the calibrated part of that range is the IOC's job (curve.py).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass
class LightState:
    """One snapshot. None means "couldn't read it"."""
    reachable: bool = False
    on: bool | None = None
    level: int | None = None        # the device's own brightness, 1-100
    extra: dict = field(default_factory=dict)


class LightDriver(ABC):
    """One vendor's dimmer. Constructed as Driver(host, env, tag); `tag` (e.g. RMB_GLOBE1) names
    this device's secrets in env."""

    name = "abstract"

    def __init__(self, host: str, env: Mapping[str, str], tag: str = ""):
        self.host, self.env, self.tag = host, env, tag

    def connect(self) -> None:
        """Probe the device. Called before the first read and again after errors. May raise."""

    @abstractmethod
    def read_state(self) -> LightState:
        """Read power and level. Must not raise for an unreachable device: reachable=False."""

    @abstractmethod
    def set_power(self, on: bool) -> None: ...

    @abstractmethod
    def set_level(self, level: int) -> None:
        """Set the device's own level, 1-100. Doesn't change power on purpose (PWR does that)."""

    def describe(self) -> str:
        return self.name
