"""Shared Hestia authorization policy — role→PV-scope, aliases, owner.

One source of truth for the Discord bot and the MCP (and, later, a generated access_security.acf):
everyone may READ; a WRITE is allowed only if the target PV falls within the union of the scopes
granted by the requester's roles. The owner may do anything and approves the rest.

Load: `Policy()` reads $HESTIA_POLICY (default bots/policy.yaml).
"""
from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path

DEFAULT_PATH = os.environ.get("HESTIA_POLICY", str(Path(__file__).resolve().parent / "policy.yaml"))

# A room-ownership scope like "HES:RMB:*" -> the room area "RMB". Used to resolve "my room".
_ROOM_SCOPE = re.compile(r"^HES:(RM[0-9A-Za-z]+):\*$")


class Policy:
    def __init__(self, path: str = DEFAULT_PATH):
        import yaml
        cfg = yaml.safe_load(open(path, encoding="utf-8")) or {}  # utf-8: policy has ✅/❌ etc.
        self.owner_id = str(cfg.get("owner_discord_id", "") or "")
        self.roles = {str(rid): ((r or {}).get("scopes") or [])
                      for rid, r in (cfg.get("roles") or {}).items()}
        self.aliases = {k.lower(): v for k, v in (cfg.get("aliases") or {}).items()}
        self.approvals = cfg.get("approvals") or {"enabled": False}
        # Curated control-picker inventory: area -> {load: label}. Drives the bot's /control menus.
        self.switches = {str(a): dict(loads or {}) for a, loads in (cfg.get("switches") or {}).items()}

    def scopes_for(self, role_ids) -> set[str]:
        out: set[str] = set()
        for rid in role_ids:
            out.update(self.roles.get(str(rid), []))
        return out

    def is_owner(self, discord_id) -> bool:
        return bool(self.owner_id) and str(discord_id) == self.owner_id

    def may_write(self, role_ids, pv: str, is_owner: bool = False) -> bool:
        """True if `pv` is within any scope glob the roles grant (owner always True)."""
        if is_owner:
            return True
        return any(fnmatch.fnmatchcase(pv, glob) for glob in self.scopes_for(role_ids))

    def room_for(self, role_ids) -> str | None:
        """The requester's OWN room area (e.g. 'RMB'), taken from whichever `HES:RM<x>:*` scope their
        roles grant. Lets 'my room' resolve per-speaker instead of a hardcoded room."""
        for glob in sorted(self.scopes_for(role_ids)):     # sorted → deterministic if >1 room role
            m = _ROOM_SCOPE.match(glob)
            if m:
                return m.group(1)
        return None

    def resolve(self, text: str, room: str | None = None):
        """Map a natural-language command to (pv, value), or None. Finds an alias phrase plus an
        on/off intent (defaults to 'on' when ambiguous). If the matched alias's PV contains the
        `{room}` template, it is filled with `room` (the speaker's own room) — so "my room light"
        means the requester's room; if that isn't known, the phrase doesn't resolve (returns None)."""
        t = f" {text.lower()} "
        off = any(w in t for w in (" off", " close", " down", " disable", " lower", " shut"))
        on = any(w in t for w in (" on ", " open", " up ", " enable", " raise", " turn on"))
        # longest alias first so 'living room lights' wins over a shorter substring
        for phrase in sorted(self.aliases, key=len, reverse=True):
            if phrase in t:
                spec = self.aliases[phrase]
                pv = spec["pv"]
                if "{room}" in pv:
                    if not room:
                        return None                        # "my room …" but we don't know whose
                    pv = pv.replace("{room}", room)
                return pv, spec.get("off", 0) if (off and not on) else spec.get("on", 1)
        return None
