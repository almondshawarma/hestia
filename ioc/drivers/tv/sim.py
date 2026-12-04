"""A simulated TV that implements the whole contract in memory, for `tv_ioc.py --sim`, GUI work, and
as a reference for driver authors. Every capability reads back exactly."""
from __future__ import annotations

from collections.abc import Mapping

from .base import GENERIC_KEYS, Cap, Quality, TVDriver, TVState, Unsupported


class SimTV(TVDriver):
    name = "sim"
    APPS = ("YouTube", "Netflix", "Hulu")
    INPUTS = ("HDMI1", "HDMI2", "HDMI3", "TV")

    def __init__(self, host: str = "", env: Mapping[str, str] | None = None):
        super().__init__(host, env or {})
        self.state = TVState(reachable=True, power=True, volume=20, mute=False,
                             input="HDMI1", app=None, screen="home")

    def connect(self) -> None:
        self.caps = {c: Quality.EXACT for c in Cap}

    def read_state(self) -> TVState:
        s = self.state
        return TVState(**{**s.__dict__, "extra": {}})

    def apps(self) -> list[str]:
        return list(self.APPS)

    def set_power(self, on: bool) -> None:
        self.state.power = on
        if not on:
            self.state.app, self.state.screen = None, None
        else:
            self.state.screen = "home"

    def set_volume(self, level: int) -> None:
        self.state.volume = max(0, min(100, int(level)))

    def set_mute(self, muted: bool) -> None:
        self.state.mute = bool(muted)

    def set_input(self, name: str) -> None:
        name = name.strip().upper()
        if name == "HOME":
            return self.send_key("home")
        if name not in self.INPUTS:
            raise Unsupported(f"input {name!r} (sim has {', '.join(self.INPUTS)})")
        self.state.input, self.state.app, self.state.screen = name, None, None

    def launch_app(self, name: str, payload: str = "") -> None:
        match = next((a for a in self.APPS if a.lower() == name.strip().lower()), None)
        if match is None:
            raise Unsupported(f"app {name!r} (sim has {', '.join(self.APPS)})")
        self.state.app, self.state.screen = match, None

    def send_key(self, key: str) -> None:
        key = key.strip().lower()
        if key not in GENERIC_KEYS:
            raise Unsupported(f"key {key!r}")
        if key == "home":
            self.state.app, self.state.screen = None, "home"
        elif key == "power":
            self.set_power(not self.state.power)
