"""Who may see and write which PV: the gateway's one policy (design R2-R4, R9, R10).

Three rules, in this order, decide every write:

  1. Kind. Only some kinds of PV are writable by anyone (switches, the TV's everyday controls, LCD
     messages, dimmable lights, fans, the printer's own light). The rest of the printer and every
     sensor stay read-only, owners included, until a device class is added here on purpose. See WRITABLE_KINDS below.
  2. Area. A PV in a shared area (anything not HES:RM<x>:) is open to everyone; a room is open to
     the people whose `rooms` list it, and to owners.
  3. The same area rule decides what a person may READ, and which changelog entries they see.

People come from the `people:` section of the policy file (bots/policy.yaml, gitignored). An
identity that maps to nobody is UNKNOWN and gets the shared areas, the same as a roommate with no
room. A policy file that is missing or invalid raises PolicyError, and the gateway refuses every
write until it's fixed (fail closed).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

PRIVATE_AREA = re.compile(r"RM[0-9A-Z]+")    # HES:RMB:... = someone's bedroom

STRING_MAX = 39        # a CA DBR_STRING holds 40 bytes including the terminator
STEP_MAX = 10          # largest |VOL:STEP| in one write
# The TV's everyday controls. Not VOL:VAL (absolute volume has no local path on the Samsung).
TV_WRITABLE = {"PWR:VAL", "MUTE:VAL", "VOL:STEP", "APP:VAL", "SRC:VAL", "KEY:VAL"}
# KEY:VAL takes only the driver-neutral key names (ioc/drivers/tv/base.py GENERIC_KEYS), never raw
# vendor codes: Samsung's include KEY_FACTORY, the service menu. Applies to every front-end.
KEYS = {"power", "home", "back", "up", "down", "left", "right", "enter",
        "play", "pause", "stop", "menu", "exit"}
# Dimmable lights and fans (docs/design/devices-and-scenes.md). TMR:VAL takes 1-12 h only: a remote
# write may start or change the fan's own off timer, never cancel it (D9, the safe state).
LIGHT_DEV = re.compile(r"(GLOBE|LAMP)\d+")
LIGHT_WRITABLE = {"PWR:VAL", "BRT:VAL"}
FAN_WRITABLE = {"PWR:VAL", "SPD:VAL", "OSC:VAL", "MODE:VAL", "TMR:VAL"}
# The printer's chamber light, and nothing else on it (Aman, 2026-12-27; docs/design/printer-jobs.md).
PRINT_WRITABLE = {"LIGHT:VAL"}
FAN_MODES = {"normal", "natural", "sleep", "auto"}
# Whole-number signals with a range other than on/off: (lowest, highest).
RANGES = {"BRT:VAL": (1, 100), "SPD:VAL": (1, 5), "TMR:VAL": (1, 12)}


def parts(pv: str) -> list[str]:
    return pv.split(":")


def area_of(pv: str) -> str:
    p = parts(pv)
    return p[1] if len(p) > 1 else ""


def writable_kind(pv: str) -> bool:
    """Rule 1: is this KIND of PV ever writable? Matched by kind, in any area and for any index, so
    a new TV or puck gets the same controls without an edit here, and a new device class is never
    writable until someone adds it on purpose.

      switches  HES:<A>:SW:<LOAD>:VAL                  servo flipper (open-loop RBV)
      TV        HES:<A>:TV<n>:{PWR,MUTE}:VAL, VOL:STEP, {APP,SRC,KEY}:VAL
      LCD       HES:<A>:LCD<n>:MSG                     text on a puck's display
      light     HES:<A>:{GLOBE,LAMP}<n>:{PWR,BRT}:VAL  dimmable lights
      fan       HES:<A>:FAN<n>:{PWR,SPD,OSC,MODE,TMR}:VAL
      printer   HES:<A>:PRINT<n>:LIGHT:VAL             its chamber light only; never NOZ/BED (they
                                                       heat things), CMD, SPD or START
    """
    p = parts(pv)
    if len(p) < 4 or p[0] != "HES":
        return False
    dev, sig = p[2], ":".join(p[3:])
    if dev == "SW":
        return len(p) == 5 and p[4] == "VAL"
    if re.fullmatch(r"TV\d+", dev):
        return sig in TV_WRITABLE
    if re.fullmatch(r"LCD\d+", dev):
        return sig == "MSG"
    if LIGHT_DEV.fullmatch(dev):
        return sig in LIGHT_WRITABLE
    if re.fullmatch(r"FAN\d+", dev):
        return sig in FAN_WRITABLE
    if re.fullmatch(r"PRINT\d+", dev):
        return sig in PRINT_WRITABLE
    return False


@dataclass(frozen=True)
class Person:
    name: str
    owner: bool = False
    rooms: frozenset = field(default_factory=frozenset)


UNKNOWN = Person("unknown")
# Front-ends that are a program, not a way for people to come in: they act as themselves and are
# logged by their own name. The alarm bot may take pictures of shared areas (for "print finished"),
# say how a print ended (prints.py), and nothing else: Gateway.write and run_scene refuse it.
SERVICES = {"alarms": Person("alarms")}


def visible(person: Person, pv: str) -> bool:
    """Rules 2-3: owners see everything; anyone else sees the shared areas and their own rooms."""
    if person.owner:
        return True
    area = area_of(pv)
    return bool(area) and (not PRIVATE_AREA.fullmatch(area) or area in person.rooms)


def verdict(person: Person, pv: str) -> tuple[bool, str]:
    """May `person` write `pv`? (allowed, reason). Same answer whichever front-end asks (R3)."""
    if not writable_kind(pv):
        return False, "read-only PV"
    if not visible(person, pv):
        return False, f"{area_of(pv)} is not one of your areas"
    return True, ""


def may_print(person: Person) -> bool:
    """Who may prepare, submit and approve a print: a resident, meaning someone in the policy with a
    room (Aman, 2026-12-06; docs/design/printer-jobs.md)."""
    return bool(person.rooms)


_STRING_SIGS = {"APP:VAL", "SRC:VAL", "KEY:VAL", "MSG", "MODE:VAL"}


def coerce(pv: str, value):
    """Turn a JSON value into what this kind of PV takes, refusing anything malformed (ValueError).
    Strings go out as [text] (caproto's threading client wants a list for a STRING PV). Decided by
    kind, not by asking the IOC, so a bad value is refused even while the device is offline."""
    sig = ":".join(parts(pv)[3:])
    if sig in _STRING_SIGS:
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise ValueError("expected text")
        text = str(value).strip()
        if len(text.encode("utf-8")) > STRING_MAX:
            raise ValueError(f"text longer than {STRING_MAX} bytes")
        if sig == "KEY:VAL" and text.lower() not in KEYS:
            raise ValueError(f"key {text!r} is not one of {', '.join(sorted(KEYS))}")
        if sig == "MODE:VAL" and text.lower() not in FAN_MODES:
            raise ValueError(f"mode {text!r} is not one of {', '.join(sorted(FAN_MODES))}")
        return [text.lower() if sig in ("KEY:VAL", "MODE:VAL") else text]
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, float) and not value.is_integer():
        raise ValueError("expected a whole number")
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError("expected a number") from None
    if sig == "VOL:STEP":
        if abs(n) > STEP_MAX:
            raise ValueError(f"step larger than {STEP_MAX}")
    elif sig in RANGES:
        lo, hi = RANGES[sig]
        if not lo <= n <= hi:
            raise ValueError(f"expected {lo}-{hi}" + (
                " (a remote write can't cancel the fan's off timer; use the fan's button)"
                if sig == "TMR:VAL" and n == 0 else ""))
    elif n not in (0, 1):                      # SW:<L>:VAL, PWR, MUTE, OSC, LIGHT are on/off
        raise ValueError("expected 0 or 1")
    return n


class PolicyError(Exception):
    """The policy file is missing or invalid. Every write is refused until it's fixed."""


_PERSON_KEYS = {"tailscale", "discord", "mcp_token_sha256", "rooms", "owner"}


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class People:
    """The `people:` section, indexed by each front-end's kind of identity."""

    def __init__(self, people: dict[str, Person], by_tailscale: dict, by_discord: dict, by_token: dict):
        self.people = people
        # `sched` (scenes/scheduler.py) names the person a schedule runs for by their policy name.
        # It runs on the server with its own secret, so it is trusted to name anyone; every step is
        # still checked against that person's access (devices-and-scenes design, D7, D8).
        self._by = {"web": by_tailscale, "bot": by_discord, "mcp": by_token, "sched": dict(people)}

    def resolve(self, frontend: str, claim: str | None, via: str | None = None) -> Person:
        """The person a front-end's identity claim names, or UNKNOWN (R2). The web claims a
        tailscale login, the bot a Discord user id; the MCP passes the person's own token, which
        is only ever compared as a hash; the scheduler names the person as the policy does.

        `via` is the remote MCP's second factor (remote-MCP design M1): the Tailscale login that
        `tailscale serve` reported for the request. When it's given, the token must belong to the
        person with that login, so a leaked token is useless from anyone else's login, and a
        person with no `tailscale:` in the policy can't use the MCP remotely at all."""
        if frontend in SERVICES:
            return SERVICES[frontend]
        claim = (claim or "").strip()
        if not claim:
            return UNKNOWN
        key = token_hash(claim) if frontend == "mcp" else claim
        person = self._by.get(frontend, {}).get(key, UNKNOWN)
        if frontend == "mcp" and via is not None and self._by["web"].get(via.strip()) is not person:
            return UNKNOWN
        return person

    def discord_of(self, name: str) -> str | None:
        """Someone's Discord id, so the bot can ping them."""
        return next((ident for ident, p in self._by["bot"].items() if p.name == name), None)

    @classmethod
    def load(cls, path: str | Path) -> "People":
        """Parse and validate. Anything surprising is an error rather than a guess: a typo like
        `room:` for `rooms:` would otherwise quietly give someone no room at all."""
        import yaml
        path = Path(path)
        if not path.is_file():
            raise PolicyError(f"policy file not found: {path}")
        try:
            cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise PolicyError(f"policy file is not valid YAML: {exc}") from None
        raw = cfg.get("people") if isinstance(cfg, dict) else None
        if not isinstance(raw, dict) or not raw:
            raise PolicyError("policy has no `people:` section")
        people: dict[str, Person] = {}
        idx: dict[str, dict] = {"tailscale": {}, "discord": {}, "mcp_token_sha256": {}}
        for name, spec in raw.items():
            name = str(name)
            if not isinstance(spec, dict):
                raise PolicyError(f"people.{name}: expected a mapping")
            extra = set(spec) - _PERSON_KEYS
            if extra:
                raise PolicyError(f"people.{name}: unknown key(s) {sorted(extra)}")
            owner = spec.get("owner", False)
            if not isinstance(owner, bool):
                raise PolicyError(f"people.{name}.owner: expected true or false")
            rooms = spec.get("rooms") or []
            if not isinstance(rooms, list) or not all(
                    isinstance(r, str) and PRIVATE_AREA.fullmatch(r) for r in rooms):
                raise PolicyError(f"people.{name}.rooms: expected a list like [RMB]")
            h = spec.get("mcp_token_sha256")
            if h is not None and not re.fullmatch(r"[0-9a-f]{64}", str(h)):
                raise PolicyError(f"people.{name}.mcp_token_sha256: expected 64 lowercase hex chars")
            person = people[name] = Person(name, owner, frozenset(rooms))
            for kind, index in idx.items():
                ident = str(spec.get(kind) or "").strip()
                if not ident:
                    continue
                if ident in index:              # one identity naming two people: refuse to guess
                    raise PolicyError(f"people.{name}.{kind}: also used by {index[ident].name}")
                index[ident] = person
        return cls(people, idx["tailscale"], idx["discord"], idx["mcp_token_sha256"])
