"""Device lists for IOCs that serve several devices of one class (lights, fans).

One IOC per device class, many devices per IOC. Each device is one spec:

    <AREA>:<DEV><n>=<driver>[@<host>][#<lo>-<hi>]

    RMB:GLOBE1=kasa@<ip>#4-100     a Kasa dimmer, calibrated range 4-100 (the sweep)
    RMB:FAN1=tuya@<ip>              a Tuya fan
    RMB:GLOBE1=sim                          in-memory, for --sim and the tests

Several specs are separated by commas: HESTIA_LIGHTS="RMB:GLOBE1=kasa@...,LR:LAMP1=kasa@...".
Secrets never go in a spec: drivers read them from env by the device's tag (RMB_FAN1).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_SPEC = re.compile(r"(?P<area>[A-Z]+):(?P<dev>[A-Z]+\d+)=(?P<driver>[a-z0-9-]+)"
                   r"(?:@(?P<host>[^#\s]+))?(?:#(?P<lo>\d+)-(?P<hi>\d+))?")


@dataclass(frozen=True)
class Spec:
    area: str
    dev: str          # device code + index, e.g. GLOBE1
    driver: str
    host: str = ""
    lo: int = 1       # calibrated device range (lights): the device level that user 1 % maps to
    hi: int = 100     # ... and user 100 %

    @property
    def prefix(self) -> str:
        return f"HES:{self.area}:{self.dev}:"

    @property
    def tag(self) -> str:
        """Env-var-safe id for this device's secrets, e.g. RMB_FAN1."""
        return f"{self.area}_{self.dev}"


def parse_specs(text: str) -> list[Spec]:
    specs = []
    for item in (s.strip() for s in text.split(",")):
        if not item:
            continue
        m = _SPEC.fullmatch(item)
        if not m:
            raise SystemExit(f"bad device spec {item!r}; expected AREA:DEV1=driver[@host][#lo-hi]")
        lo, hi = int(m["lo"] or 1), int(m["hi"] or 100)
        if not 1 <= lo < hi <= 100:
            raise SystemExit(f"bad range in {item!r}: need 1 <= lo < hi <= 100")
        specs.append(Spec(m["area"], m["dev"], m["driver"], m["host"] or "", lo, hi))
    if len({s.prefix for s in specs}) != len(specs):
        raise SystemExit(f"the same device is listed twice in {text!r}")
    return specs
