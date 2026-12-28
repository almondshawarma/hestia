"""A1 one path (R1, R11), A2 identity, A3 one policy, through the client the bot and the MCP use
(bots/gateway_client.py). The bot names people by Discord id; the MCP by the person's own token."""
import re
import time

import pytest

from conftest import REPO, SECRETS, TOKENS, free_port

import sys
sys.path.insert(0, str(REPO / "bots"))
from gateway_client import GatewayClient, GatewayDown, describe  # noqa: E402

from test_policy import GOOD, TABLE  # noqa: E402


def _client(port, frontend):
    return GatewayClient(frontend, url=f"http://127.0.0.1:{port}", secret=SECRETS[frontend])


DISCORD = {"olive": "100", "rami": "200", "cora": "300", "dev": "400", "unknown": "999"}


@pytest.mark.parametrize("person,pv,allowed", TABLE)
def test_bot_gets_the_same_verdicts(offline, person, pv, allowed):
    gw, port = offline
    r = _client(port, "bot").write(DISCORD[person], pv, GOOD.get(pv, 1 if pv.endswith("VAL") else "hi"))
    assert (r["verdict"] != "refused") is allowed, r


def test_mcp_acts_as_the_tokens_owner(offline):
    gw, port = offline
    mcp = _client(port, "mcp")
    assert mcp.whoami(TOKENS["rami"])["person"] == "rami"
    assert mcp.write(TOKENS["rami"], "HES:RMB:SW:LIGHT:VAL", 1)["verdict"] == "refused"
    assert mcp.write(TOKENS["olive"], "HES:RMB:SW:LIGHT:VAL", 1)["error"] == "device offline"
    assert mcp.whoami("")["person"] == "unknown"            # no token: shared areas only


def test_bot_reads_are_filtered(offline):
    gw, port = offline
    for n in gw.names:
        gw.cache[n] = {"value": 0, "units": "", "severity": 0, "connected": True, "ts": time.time()}
    view = _client(port, "bot").pvs(DISCORD["cora"], ["HES:RMC:MIC1:LVL", "HES:RMB:MIC1:LVL"])
    assert list(view["pvs"]) == ["HES:RMC:MIC1:LVL"]
    assert _client(port, "bot").whoami(DISCORD["cora"])["rooms"] == ["RMC"]


def test_log_names_the_frontend(offline):
    gw, port = offline
    _client(port, "bot").write(DISCORD["dev"], "HES:RMA:LCD1:MSG", "hi")
    e = _client(port, "bot").log(DISCORD["dev"], 1)[0]
    assert (e["person"], e["frontend"], e["verdict"]) == ("dev", "bot", "refused")


def test_gateway_down_within_2s():
    c = GatewayClient("bot", url=f"http://127.0.0.1:{free_port()}", secret="x")   # nobody listening
    t0 = time.monotonic()
    with pytest.raises(GatewayDown):
        c.write("100", "HES:LR:SW:LIGHT:VAL", 1)
    assert time.monotonic() - t0 < 2.0


def test_describe_never_calls_unconfirmed_a_success():
    assert describe({"verdict": "confirmed", "pv": "P", "value": 1, "rbv": 1}).startswith("✅")
    for v in ("unconfirmed", "refused", "error", "sent"):
        assert not describe({"verdict": v, "pv": "P", "value": 1, "error": "x"}).startswith("✅")


FRONTENDS = ["web/pvdash/pv_web.py", "bots/hestia_bot.py", "mcp/hestia_mcp.py", "scenes/scheduler.py",
             "bots/print_cards.py"]


@pytest.mark.parametrize("path", FRONTENDS)
def test_frontends_hold_no_channel_access(path):
    """Inspection half of A1/R1: no front-end imports a CA client, so none can write around the
    gateway (its policy, pacing and log)."""
    src = (REPO / path).read_text(encoding="utf-8")
    assert not re.search(r"^\s*(import|from)\s+caproto", src, re.M), path


@pytest.mark.parametrize("path", FRONTENDS + ["bots/gateway_client.py"])
def test_frontends_hold_no_vendor_library(path):
    """Devices-and-scenes D2: no front-end talks to a device's own protocol (Kasa, Tuya, the TV's),
    so a new front-end needs no device code and a new device needs no front-end code."""
    src = (REPO / path).read_text(encoding="utf-8")
    assert not re.search(r"^\s*(import|from)\s+(kasa|tinytuya|samsungtvws|pycentauri)\b", src, re.M), path
