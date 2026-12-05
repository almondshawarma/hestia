"""A2 identity, A3 one policy (R2, R3): the same verdict for the same person and PV, whichever
front-end asks. Offline gateway: an allowed write ends `error: device offline`, a refused one
`refused`, so the verdict is visible without any device."""
import pytest

from access import People, PolicyError
from conftest import CLAIMS, as_

# (person, PV, may write?)  covers owner, each roommate, unknown, shared areas, own room,
# someone else's room, read-only PVs and the printer.
TABLE = [
    ("olive",   "HES:LR:SW:LIGHT:VAL",   True),    # owner, shared
    ("olive",   "HES:RMB:SW:LIGHT:VAL",  True),    # owner, own room
    ("olive",   "HES:RMA:SW:LIGHT:VAL",  True),    # owner sees and controls every room
    ("olive",   "HES:LR:PRINT1:NOZ:VAL", False),   # printer: nobody, owners included
    ("olive",   "HES:LR:SW:LIGHT:RBV",   False),   # a readback is never writable
    ("rami",    "HES:LR:SW:FAN:VAL",     True),    # roommate, shared
    ("rami",    "HES:RMA:SW:LIGHT:VAL",  True),    # roommate, own room
    ("rami",    "HES:RMA:LCD1:MSG",      True),
    ("rami",    "HES:RMB:SW:LIGHT:VAL",  False),   # someone else's room
    ("rami",    "HES:RMC:LCD1:MSG",      False),
    ("rami",    "HES:LR:TV1:PWR:VAL",    True),
    ("rami",    "HES:LR:TV1:VOL:VAL",    False),   # absolute volume isn't a web control
    ("cora",    "HES:RMC:SW:LIGHT:VAL",  True),
    ("cora",    "HES:RMD:SW:LIGHT:VAL",  False),
    ("cora",    "HES:KI:SW:STOVE:VAL",   True),
    ("cora",    "HES:LR:PRINT1:CMD",     False),
    ("dev",     "HES:RMD:LCD1:MSG",      True),
    ("dev",     "HES:RMA:LCD1:MSG",      False),
    ("dev",     "HES:LR:TV1:KEY:VAL",    True),
    ("dev",     "HES:RMB:MIC1:LVL",      False),   # sensor, and not his room
    ("unknown", "HES:LR:SW:LIGHT:VAL",   True),    # unmapped identity: shared areas only
    ("unknown", "HES:RMA:SW:LIGHT:VAL",  False),
    ("unknown", "HES:RMB:LCD1:MSG",      False),
    ("unknown", "HES:LR:TV1:APP:VAL",    True),
]
GOOD = {"HES:LR:TV1:KEY:VAL": "home", "HES:LR:TV1:APP:VAL": "YouTube"}


def test_table_is_big_enough():
    assert len(TABLE) >= 20


@pytest.mark.parametrize("frontend", ["web", "bot"])
@pytest.mark.parametrize("person,pv,allowed", TABLE)
def test_verdict(offline, frontend, person, pv, allowed):
    gw, port = offline
    code, body = as_(port, person, frontend).write(pv, GOOD.get(pv, 1 if pv.endswith("VAL") else "hi"))
    if allowed:
        assert body["verdict"] == "error" and body["error"] == "device offline", body
    else:
        assert body["verdict"] == "refused" and code in (403, 404), body


def test_same_person_every_frontend(offline):
    gw, _ = offline
    for person, claims in CLAIMS.items():
        resolved = {gw.person(fe, c).name for fe, c in claims.items()}
        assert resolved == {person}


def test_empty_claim_is_unknown(offline):
    gw, _ = offline
    for fe in ("web", "bot", "mcp"):
        assert gw.person(fe, "").name == gw.person(fe, None).name == "unknown"


def test_claim_kinds_dont_cross(offline):
    """The web can't claim a Discord id, the bot can't claim a login, and the MCP needs a token."""
    gw, _ = offline
    assert gw.person("web", "100").name == "unknown"
    assert gw.person("bot", "olive@example").name == "unknown"
    assert gw.person("mcp", "olive@example").name == "unknown"


@pytest.mark.parametrize("text,msg", [
    ("people: {a: {room: [RMA]}}", "unknown key"),
    ("people: {a: {rooms: RMA}}", "rooms"),
    ("people: {a: {rooms: [LR]}}", "rooms"),
    ("people: {a: {owner: yes please}}", "owner"),
    ("people: {a: {tailscale: x@y}, b: {tailscale: x@y}}", "also used by"),
    ("people: {a: {mcp_token_sha256: plaintext}}", "64"),
    ("roles: {}", "people"),
    ("people: [", "YAML"),
])
def test_invalid_policies_are_named(tmp_path, text, msg):
    p = tmp_path / "policy.yaml"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(PolicyError, match=msg):
        People.load(p)
