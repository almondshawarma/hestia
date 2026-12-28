"""A2 identity, A3 one policy (R2, R3): the same verdict for the same person and PV, whichever
front-end asks. Offline gateway: an allowed write ends `error: device offline`, a refused one
`refused`, so the verdict is visible without any device."""
import pytest

import access
from access import People, PolicyError
from conftest import CLAIMS, TOKENS, as_

# (person, PV, may write?)  covers owner, each roommate, unknown, shared areas, own room,
# someone else's room, read-only PVs and the printer.
TABLE = [
    ("olive",   "HES:LR:SW:LIGHT:VAL",   True),    # owner, shared
    ("olive",   "HES:RMB:SW:LIGHT:VAL",  True),    # owner, own room
    ("olive",   "HES:RMA:SW:LIGHT:VAL",  True),    # owner sees and controls every room
    ("olive",   "HES:LR:PRINT1:NOZ:VAL", False),   # printer: nobody, owners included...
    ("olive",   "HES:LR:PRINT1:BED:VAL", False),
    ("olive",   "HES:LR:PRINT1:CMD:VAL", False),
    ("olive",   "HES:LR:PRINT1:SPD:VAL", False),
    ("olive",   "HES:LR:PRINT1:START:VAL", False),
    ("olive",   "HES:LR:PRINT1:LIGHT:RBV", False),
    ("rami",    "HES:LR:PRINT1:LIGHT:VAL", True),  # ...except its light, for anyone in a shared area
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
    # dimmable lights and fans (docs/design/devices-and-scenes.md)
    ("olive",   "HES:RMB:GLOBE1:BRT:VAL",  True),
    ("olive",   "HES:RMB:GLOBE1:PWR:VAL",  True),
    ("olive",   "HES:RMB:GLOBE1:LVL",      False),   # the device's raw level is a reading
    ("rami",    "HES:RMB:GLOBE1:PWR:VAL",  False),   # someone else's room
    ("olive",   "HES:RMB:FAN1:MODE:VAL",   True),
    ("olive",   "HES:RMB:FAN1:TMR:VAL",    True),
    ("olive",   "HES:RMB:FAN1:TEMP",       False),
    ("olive",   "HES:RMB:FAN1:SPD:RBV",    False),
    ("rami",    "HES:RMB:FAN1:SPD:VAL",    False),
    ("unknown", "HES:RMB:FAN1:PWR:VAL",    False),
]
GOOD = {"HES:LR:TV1:KEY:VAL": "home", "HES:LR:TV1:APP:VAL": "YouTube",
        "HES:RMB:FAN1:MODE:VAL": "sleep"}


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


def test_remote_mcp_token_must_match_the_serve_login(offline):
    """Remote-MCP M1: with `via` (the login serve reported), the token has to be that person's.
    Without `via` (stdio on the server) the token alone still works."""
    gw, _ = offline
    assert gw.person("mcp", TOKENS["rami"], via="rami@example").name == "rami"
    assert gw.person("mcp", TOKENS["rami"], via="olive@example").name == "unknown"   # someone else's token
    assert gw.person("mcp", TOKENS["rami"], via="stranger@example").name == "unknown"
    assert gw.person("mcp", TOKENS["rami"], via="").name == "unknown"
    assert gw.person("mcp", "wrong-token", via="rami@example").name == "unknown"
    assert gw.person("mcp", TOKENS["rami"]).name == "rami"                          # stdio path
    assert gw.person("web", "rami@example", via="olive@example").name == "rami"     # MCP-only rule


def test_remote_mcp_needs_a_tailscale_login_in_the_policy(tmp_path):
    token = "solo-token"
    p = tmp_path / "policy.yaml"
    p.write_text(f'people: {{solo: {{rooms: [RMA], mcp_token_sha256: "{access.token_hash(token)}"}}}}',
                 encoding="utf-8")
    people = People.load(p)
    assert people.resolve("mcp", token).name == "solo"
    assert people.resolve("mcp", token, via="solo@example").name == "unknown"


def test_remote_mcp_binding_through_http(offline):
    """The same rule over the wire: X-Hestia-Tailscale on an MCP call."""
    _, port = offline
    from conftest import SECRETS
    from gateway_client import GatewayClient
    gw = GatewayClient("mcp", url=f"http://127.0.0.1:{port}", secret=SECRETS["mcp"])
    assert gw.whoami(TOKENS["rami"], via="rami@example")["person"] == "rami"
    assert gw.whoami(TOKENS["rami"], via="olive@example")["known"] is False
    assert gw.write(TOKENS["rami"], "HES:RMA:SW:LIGHT:VAL", 1, via="olive@example")["verdict"] == "refused"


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
