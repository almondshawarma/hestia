"""The vendor-neutral TV driver contract: the layer tv_ioc.py talks to.

tv_ioc.py only ever uses this interface. Supporting a new brand (LG webOS, Roku ECP, Android TV/ADB,
an HDMI-CEC adapter, ...) means one new module that subclasses `TVDriver` and is registered in
`drivers/tv/__init__.py`. The PVs, Discord aliases and MCP tools stay the same.

Two design rules:

* **Drivers are synchronous.** Vendor protocols are mostly blocking HTTP/WebSocket calls, so a driver
  author shouldn't need asyncio. The IOC runs every driver call in a worker thread.
* **Say what you can't do; don't fake it.** `caps` maps each capability the driver can *command* to
  the `Quality` of its *readback*. The IOC turns Quality into EPICS alarm severity on the matching
  `:RBV` PV, so a client can tell "volume is 28" from "volume is unknown on this hardware".
"""
from __future__ import annotations

import enum
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field


class Cap(enum.Enum):
    """Things a TV can be told to do. A driver lists the ones it supports in `caps`."""
    POWER = "power"
    VOLUME = "volume"
    MUTE = "mute"
    INPUT = "input"
    APP = "app"
    KEYS = "keys"


class Quality(enum.Enum):
    """How far to trust a readback. The IOC maps this to EPICS alarm severity on the :RBV PV."""
    EXACT = "exact"     # the device reported it just now               -> NO_ALARM
    LAST = "last"       # was true at some point, maybe not now          -> MINOR_ALARM
    NONE = "none"       # this hardware gives no readback (command only) -> INVALID_ALARM


class Unsupported(Exception):
    """The driver (or this particular TV) can't do that at all."""


class Refused(Exception):
    """The TV understood the command but refused it (e.g. an input with nothing plugged in)."""


# Brand-neutral key names. Drivers map these to their own codes; a driver may also accept raw
# vendor codes (Samsung "KEY_*") as an escape hatch.
GENERIC_KEYS = ("power", "home", "back", "up", "down", "left", "right", "enter",
                "play", "pause", "stop", "menu", "exit")


@dataclass
class TVState:
    """One snapshot of everything the driver could read. None means "couldn't read it"."""
    reachable: bool = False          # the driver reached the TV at all
    power: bool | None = None        # True = panel on, False = standby/off
    volume: int | None = None        # 0-100
    mute: bool | None = None
    input: str | None = None         # e.g. "HDMI2". Check caps[Cap.INPUT]: may be last-known only
    app: str | None = None           # foreground app's display name; None = no app in front
    screen: str | None = None        # driver hint beyond app/input, e.g. "home" (see derive_now_playing)
    extra: dict = field(default_factory=dict)   # vendor detail for --probe and debugging


class TVDriver(ABC):
    """Base class for one vendor's protocol. Override what the hardware supports; the rest raises
    `Unsupported`. Constructed as `Driver(host, env)` so every driver takes config the same way."""

    name = "abstract"

    def __init__(self, host: str, env: Mapping[str, str]):
        self.host = host
        self.env = env
        self.caps: dict[Cap, Quality] = {}   # filled in by connect(), from what the TV answers

    # --- lifecycle / reads -------------------------------------------------------------------
    def connect(self) -> None:
        """Pair/probe. Called (in a thread) before the first read and again after errors. May block
        (e.g. waiting for an on-screen "Allow?" prompt). Should fill `self.caps`."""

    @abstractmethod
    def read_state(self) -> TVState:
        """Read everything readable. Must not raise for an unreachable TV: return reachable=False."""

    def describe(self) -> str:
        """Short id for the DRV PV, e.g. "samsung-tizen UN50U8000HDXZA"."""
        return self.name

    def apps(self) -> list[str]:
        """Display names of apps launch_app() can start on this TV."""
        return []

    # --- commands ----------------------------------------------------------------------------
    def set_power(self, on: bool) -> None:
        raise Unsupported("power")

    def set_volume(self, level: int) -> None:
        raise Unsupported("absolute volume")

    def step_volume(self, steps: int) -> None:
        """Relative volume. Default: read, add, set (closed loop) when absolute volume works."""
        if Cap.VOLUME not in self.caps:
            raise Unsupported("volume")
        now = self.read_state().volume
        if now is None:
            raise Unsupported("volume step needs a volume readback; override step_volume")
        self.set_volume(max(0, min(100, now + steps)))

    def set_mute(self, muted: bool) -> None:
        raise Unsupported("mute")

    def set_input(self, name: str) -> None:
        raise Unsupported("input")

    def launch_app(self, name: str, payload: str = "") -> None:
        """Start an app by display name. `payload` is an optional deep link (DIAL-style
        "v=<id>" for YouTube); drivers that can't deep-link ignore it."""
        raise Unsupported("app launch")

    def send_key(self, key: str) -> None:
        raise Unsupported("keys")


def derive_now_playing(state: TVState) -> str:
    """One string for the NOW PV: what a person in the room would say is on the TV.

    Brand-neutral: it only sees TVState, never a vendor detail. Examples of the output a Discord
    bot or MCP agent would read: "off", "app:YouTube", "home", "input:HDMI2", "unknown".

    What the Samsung set reports (measured 2026-12-04):
      * app = "YouTube" while YouTube is in front; None on the home screen AND on an HDMI input
      * input = "HDMI2" in every case: Samsung reports the *last* external input (Quality.LAST)
      * screen = "home" when the picture mode says home screen; None otherwise
    """
    # Strongest evidence first. Power gates everything; an app the TV says is in front beats any
    # hint; the driver's screen hint ("home") comes next. A last-known input is NOT evidence of
    # what's showing (Samsung reports HDMI2 on the home screen), so it never decides NOW on its
    # own: an agent acting on "input:HDMI2" when the TV is really in some unlisted app would be
    # wrong, and "unknown" makes it check instead. Clients that want the guess can read SRC:RBV,
    # whose MINOR severity says how far to trust it.
    if not state.reachable:
        return "offline"
    if state.power is None:
        return "unknown"
    if not state.power:
        return "off"
    if state.app:
        return f"app:{state.app}"
    return state.screen or "unknown"
