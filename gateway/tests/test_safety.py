"""Fail closed (A8, R10), front-end credentials (R12b), self-status (R16) and the per-person write
limit (R14). None of these need a device."""
import time

import pytest

import gateway
from conftest import SECRETS, Client, as_, catalog, start_server
from pacing import RateLimiter


# --- R10: a missing or broken policy refuses every write, and says why --------------------------
@pytest.mark.parametrize("content", [None, "people: [", "roles: {}"])
def test_bad_policy_refuses_everything(tmp_path, content):
    path = tmp_path / "policy.yaml"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    gw = gateway.Gateway(policy_path=path, db_path=tmp_path / "log.db", secrets=SECRETS,
                         names=catalog())
    port = start_server(gw)
    for pv in ("HES:LR:SW:LIGHT:VAL", "HES:RMB:SW:LIGHT:VAL"):
        code, body = Client(port, "web", "olive@example").write(pv, 1)
        assert code == 503 and body["verdict"] == "refused"
        assert "policy invalid" in body["error"]
    assert gw.health()["status"] == "not"


def test_policy_fixed_without_restart(offline, policy_file):
    gw, port = offline
    good = policy_file.read_text(encoding="utf-8")
    policy_file.write_text("people: [", encoding="utf-8")
    time.sleep(0.05)
    assert as_(port, "olive").write("HES:LR:SW:LIGHT:VAL", 1)[1]["verdict"] == "refused"
    policy_file.write_text(good, encoding="utf-8")
    time.sleep(0.05)
    assert as_(port, "olive").write("HES:LR:SW:LIGHT:VAL", 1)[1]["error"] == "device offline"


def test_bad_policy_falls_back_to_shared_view(offline, policy_file):
    """Reads keep working, but nobody is an owner and no room is visible until it's fixed."""
    gw, port = offline
    policy_file.write_text("people: [", encoding="utf-8")
    time.sleep(0.05)
    gw.cache["HES:RMB:MIC1:LVL"] = {"value": 1, "units": "", "severity": 0, "connected": True, "ts": 0}
    gw.cache["HES:LR:MIC1:LVL"] = dict(gw.cache["HES:RMB:MIC1:LVL"])
    _, view = as_(port, "olive").get("/pvs")
    assert "HES:LR:MIC1:LVL" in view["pvs"] and "HES:RMB:MIC1:LVL" not in view["pvs"]


# --- R12b: no valid front-end credential -> 401, and the write attempt is logged ----------------
@pytest.mark.parametrize("secret", ["", "wrong", SECRETS["web"] + "x"])
def test_bad_credential(offline, secret):
    gw, port = offline
    before = gw.log.count()
    c = Client(port, None, "olive@example", secret=secret)
    code, body = c.write("HES:LR:SW:LIGHT:VAL", 1)
    assert code == 401 and body["verdict"] == "refused"
    assert gw.log.count() == before + 1
    assert c.get("/pvs")[0] == 401 and c.get("/log")[0] == 401
    assert c.get("/health")[0] == 200          # health needs no credential


def test_mcp_needs_the_persons_own_token(offline):
    gw, port = offline
    assert Client(port, "mcp", "rami-mcp-token").get("/whoami")[1]["person"] == "rami"
    assert Client(port, "mcp", "rami@example").get("/whoami")[1]["person"] == "unknown"


# --- R16: self-status ----------------------------------------------------------------------------
def test_health_degrades_then_fails(offline):
    gw, _ = offline
    gw.ca_last_ok = time.time()
    assert gw.health()["status"] == "operational"
    gw.ca_last_ok = time.time() - 120                     # the CA client has stopped reading
    h = gw.health()
    assert h["status"] == "partly" and "Channel Access" in h["reasons"][0]
    gw.log._db.close()                                    # then the log store goes too
    h = gw.health()
    assert h["status"] == "not" and any("log store" in r for r in h["reasons"])


def test_no_log_no_action(offline):
    gw, port = offline
    gw.chans["HES:LR:SW:LIGHT:VAL"] = type("Up", (), {"connected": True})()
    gw.log._db.close()
    code, body = as_(port, "olive").write("HES:LR:SW:LIGHT:VAL", 1)
    assert code == 503 and "log unavailable" in body["error"]


def test_log_snapshot_is_consistent_and_rotated(tmp_path):
    """The backup copies a consistent single-file snapshot, not the live WAL database."""
    import sqlite3

    from access import Person
    from changelog import Changelog
    log = Changelog(tmp_path / "log.db")
    for i in range(5):
        log.record(Person("olive", True, frozenset({"RMB"})), "web", "HES:LR:SW:LIGHT:VAL", i, "refused", "test")
    snaps = tmp_path / "snapshots"
    for day in ("2026-12-01", "2026-12-02", "2026-12-03"):   # older snapshots already there
        (snaps / f"gateway-{day}.db").parent.mkdir(exist_ok=True)
        (snaps / f"gateway-{day}.db").write_bytes(b"")
    dest = log.snapshot(snaps, keep=2)
    copy = sqlite3.connect(dest)
    assert copy.execute("PRAGMA journal_mode").fetchone() == ("delete",)   # a plain one-file db
    assert copy.execute("SELECT count(*) FROM log").fetchone() == (5,)
    copy.close()
    assert not dest.with_name(dest.name + "-wal").exists()
    assert sorted(p.name for p in snaps.iterdir()) == ["gateway-2026-12-03.db", dest.name]


# --- R14: at most 20 writes a minute per person -------------------------------------------------
def test_limiter_refuses_past_the_limit():
    lim = RateLimiter(limit=20, window_s=60.0)
    results = [lim.allow("rami", 1000.0 + i) for i in range(25)]      # 25 writes in 25 s
    assert results == [True] * 20 + [False] * 5


def test_limiter_is_per_person():
    lim = RateLimiter(limit=20, window_s=60.0)
    for i in range(20):
        assert lim.allow("rami", 1000.0 + i)
    assert not lim.allow("rami", 1020.0)
    assert lim.allow("cora", 1020.0)                     # someone else's loop isn't your problem


@pytest.mark.parametrize("t,expect", [(1059.0, False),    # all 20 still inside the last minute
                                       (1060.5, True)])    # the t=1000 one has left the window
def test_limiter_window_slides(t, expect):
    lim = RateLimiter(limit=20, window_s=60.0)
    for i in range(20):
        assert lim.allow("rami", 1000.0 + i)             # writes at t = 1000 ... 1019
    assert lim.allow("rami", t) is expect


def test_rate_limit_through_the_gateway(tmp_path, policy_file):
    gw = gateway.Gateway(policy_path=policy_file, db_path=tmp_path / "log.db", secrets=SECRETS,
                         names=catalog(), rate_limit=20)
    port = start_server(gw)
    verdicts = [as_(port, "rami").write("HES:LR:SW:LIGHT:VAL", 1)[1] for _ in range(25)]
    assert [v["error"] for v in verdicts[20:]] == [verdicts[20]["error"]] * 5
    assert all("rate limit" in v["error"] for v in verdicts[20:])
    assert all(v["error"] == "device offline" for v in verdicts[:20])
    rows = gw.log.entries(gw.person("web", "rami@example"), 100)
    assert sum("rate limit" in (r["reason"] or "") for r in rows) == 5     # refused AND logged
