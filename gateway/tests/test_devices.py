"""Against the sim IOCs: readback, not echo (A6, R7); hardware pacing (A5, R5, R6); the changelog's
completeness and durability (A7, R8); the gateway's own latency (R13). Slow (about a minute):
the switch pacing alone is 10 writes x 3 s."""
import os
import statistics
import subprocess
import sys
import threading
import time

import pytest

from changelog import Changelog
from conftest import GW_DIR, POLICY, SECRETS, Client, as_, free_port, wait_connected  # noqa: F401

pytestmark = pytest.mark.devices


# --- R7: every answer is confirmed, unconfirmed or sent; never success from the command alone ---
def test_switch_confirmed(live):
    gw, port = live
    for want in (1, 0):
        code, body = as_(port, "olive").write("HES:LR:SW:LIGHT:VAL", want)
        assert body["verdict"] == "confirmed" and body["rbv"] == want, body
        time.sleep(3.0)                                    # respect the pacing gap between tests


def test_tv_power_confirmed(live):
    gw, port = live
    code, body = as_(port, "rami").write("HES:LR:TV1:PWR:VAL", 1)
    assert body["verdict"] == "confirmed" and body["rbv"] == 1, body


def test_key_is_sent_not_confirmed(live):
    gw, port = live
    code, body = as_(port, "rami").write("HES:LR:TV1:KEY:VAL", "home")
    assert body["verdict"] == "sent" and body["ok"], body


def test_silent_device_is_unconfirmed_at_its_timeout(live):
    """The sim puck has no MQTT, so nothing ever echoes LCD:STAT: the stalled-device case."""
    gw, port = live
    t0 = time.monotonic()
    code, body = as_(port, "olive").write("HES:LR:LCD1:MSG", "hello")
    took = time.monotonic() - t0
    assert body["verdict"] == "unconfirmed" and not body["ok"], body
    assert 5.0 <= took < 6.5, took


# --- R5, R6: pacing --------------------------------------------------------------------------------
def test_ten_switch_writes_land_3s_apart_in_order(live):
    gw, port = live
    time.sleep(3.0)
    lane = gw.lanes["switch"]
    n0 = len(lane.starts)
    results: dict[int, tuple] = {}

    def send(i):
        t_sent = time.monotonic()
        results[i] = (t_sent, as_(port, "rami", "bot" if i % 2 else "web").write(
            "HES:LR:SW:FAN:VAL", i % 2))

    threads = []
    for i in range(10):                     # 10 writes within 1 s, from two front-ends
        threads.append(threading.Thread(target=send, args=(i,)))
        threads[-1].start()
        time.sleep(0.09)
    for t in threads:
        t.join(timeout=60)
    starts = lane.starts[n0:]
    assert len(starts) == 10, "a write was lost"
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert min(gaps) >= 3.0, gaps
    assert all(results[i][1][1]["verdict"] == "confirmed" for i in range(10)), results
    put_at = [results[i][0] + results[i][1][1]["put_s"] for i in range(10)]
    assert put_at == sorted(put_at), "landed out of order"
    assert gw.cache["HES:LR:SW:FAN:RBV"]["value"] in (0, 1)


def test_tv_keys_paced_by_their_own_setting(live):
    gw, port = live
    lane = gw.lanes["tv_key"]
    n0 = len(lane.starts)
    threads = [threading.Thread(target=as_(port, "dev").write, args=("HES:LR:TV1:KEY:VAL", k))
               for k in ("up", "down", "left", "right", "enter")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    starts = lane.starts[n0:]
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert len(starts) == 5 and all(abs(g - lane.gap_s) <= 0.05 for g in gaps), gaps


# --- R13: the gateway's own share of a write -------------------------------------------------------
def test_gateway_adds_under_100ms(live):
    gw, port = live
    c = as_(port, "olive")
    times = []
    for _ in range(100):                   # VOL:STEP 0: unpaced, no readback, a no-op in the TV
        t0 = time.monotonic()
        code, body = c.write("HES:LR:TV1:VOL:STEP", 0)
        times.append(time.monotonic() - t0)
        assert body["verdict"] == "sent"
    p95 = statistics.quantiles(times, n=20)[-1]
    assert p95 <= 0.100, f"p95 {p95 * 1000:.0f} ms (includes the CA put itself)"


# --- A7: 100 % of attempts are in the log ---------------------------------------------------------
def test_every_attempt_logged(live):
    gw, port = live
    owner = gw.person("web", "olive@example")
    before = gw.log.entries(owner, 10_000)
    attempts = [("rami", "HES:RMB:SW:LIGHT:VAL", 1),       # refused (not his room)
                ("rami", "HES:LR:PRINT1:CMD", 1),          # refused (read-only)
                ("dev", "HES:LR:TV1:KEY:VAL", "KEY_FACTORY"),  # refused (bad value)
                ("olive", "HES:LR:TV1:MUTE:VAL", 1)]       # confirmed
    for who, pv, v in attempts:
        as_(port, who).write(pv, v)
    new = gw.log.entries(owner, 10_000)[: len(gw.log.entries(owner, 10_000)) - len(before)]
    assert len(new) == len(attempts)
    for e in new:
        assert e["ts"] and e["person"] and e["frontend"] == "web" and e["pv"]
        assert e["verdict"] in ("refused", "confirmed", "unconfirmed", "sent", "error")
    assert any(e["verdict"] == "confirmed" and e["rbv"] == 1 and e["rbv_severity"] is not None
               for e in new)


# --- R8: kill the gateway mid-run; every attempt from before the kill is still there ------------
def _start_gateway(tmp, port):
    env = {**os.environ, "HESTIA_POLICY": str(tmp / "policy.yaml"), "HESTIA_GW_DB": str(tmp / "log.db"),
           "HESTIA_GW_PORT": str(port), "PYTHONUNBUFFERED": "1",
           **{f"HESTIA_GW_SECRET_{k.upper()}": v for k, v in SECRETS.items()}}
    return subprocess.Popen([sys.executable, str(GW_DIR / "gateway.py")], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _wait_up(port, timeout=40.0):
    c = as_(port, "olive")
    end = time.time() + timeout
    while time.time() < end:
        try:
            _, view = c.get("/pvs?names=HES:LR:SW:AB:RBV")
            if view["pvs"].get("HES:LR:SW:AB:RBV", {}).get("connected"):
                return
        except OSError:
            pass
        time.sleep(0.5)
    raise RuntimeError("gateway subprocess never came up")


def test_log_survives_a_kill(sim_iocs, tmp_path):
    (tmp_path / "policy.yaml").write_text(POLICY, encoding="utf-8")
    port = free_port()
    proc = _start_gateway(tmp_path, port)
    try:
        _wait_up(port)
        done = threading.Event()
        threads = []
        for v in (1, 0, 1):                # paced 3 s apart: two still queued when we kill it
            t = threading.Thread(target=lambda v=v: (as_(port, "olive").write("HES:LR:SW:AB:VAL", v),
                                                     done.set()), daemon=True)
            threads.append(t)
            t.start()
            time.sleep(0.1)
        assert done.wait(15)
        proc.kill()
        proc.wait(10)
        rows = [r for r in Changelog(tmp_path / "log.db").entries(
            __import__("access").Person("x", owner=True), 100) if r["pv"] == "HES:LR:SW:AB:VAL"]
        assert len(rows) == 3, rows                    # 1 finished + 2 recorded as pending
        assert sorted(r["verdict"] for r in rows).count("pending") == 2
        proc = _start_gateway(tmp_path, port)          # and a restart still serves them
        _wait_up(port)
        _, log = as_(port, "olive").get("/log")
        assert sum(e["pv"] == "HES:LR:SW:AB:VAL" for e in log["entries"]) == 3
    finally:
        proc.kill()
