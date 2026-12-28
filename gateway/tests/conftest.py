"""Shared fixtures for the gateway's acceptance tests.

Two kinds of gateway:
  * `offline` gateways have no Channel Access at all. Policy, privacy, auth, fail-closed, rate
    limits and health don't need a device: an allowed write simply ends `error: device offline`.
  * `live` (tests marked `devices`) run the sim IOCs as subprocesses on test-only CA ports and a
    real gateway against them: readback, pacing, the log's completeness and durability.

The people below are made up (this repo is public). olive owns everything; the others have a room.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
GW_DIR = HERE.parent
REPO = GW_DIR.parent
sys.path.insert(0, str(GW_DIR))

# Test-only CA ports, so a sim you're running by hand on 5064/5076/5077 doesn't collide. Forced,
# not defaulted: a machine-wide EPICS_CA_ADDR_LIST (e.g. the Obelisk's IP) would otherwise point
# the tests at the real house.
CA_PORTS = {"puck_ioc.py": 5164, "switch_ioc.py": 5176, "tv_ioc.py": 5177,
            "light_ioc.py": 5178, "fan_ioc.py": 5179, "printer_ioc.py": 5175}
# The sim printer waits for a START and prints 20x faster (a job is ~16 s); its spool is a temp folder.
SPOOL = Path(tempfile.mkdtemp(prefix="hestia-spool-"))
UNPLUG = SPOOL / "unplugged"        # while this exists the sim printer doesn't answer
SIM_ARGS = {"printer_ioc.py": ["--sim-idle", "--sim-speed", "20", "--sim-unplug", str(UNPLUG)]}
os.environ["EPICS_CA_ADDR_LIST"] = " ".join(f"127.0.0.1:{p}" for p in CA_PORTS.values())
os.environ["EPICS_CA_AUTO_ADDR_LIST"] = "no"
os.environ["HESTIA_PRINTER_AREA"] = "LR"
# The light and fan IOCs' default devices, forced so a contributor's own .env can't change the catalog.
os.environ["HESTIA_LIGHTS"] = "RMB:GLOBE1=sim"
os.environ["HESTIA_FANS"] = "RMB:FAN1=sim"

import access  # noqa: E402
import gateway  # noqa: E402

SECRETS = {"web": "web-secret", "bot": "bot-secret", "mcp": "mcp-secret", "alarms": "alarms-secret"}
TOKENS = {"olive": "olive-mcp-token", "rami": "rami-mcp-token"}

POLICY = f"""
people:
  olive: {{tailscale: olive@example, discord: "100", rooms: [RMB], owner: true,
          mcp_token_sha256: "{access.token_hash(TOKENS['olive'])}"}}
  rami:  {{tailscale: rami@example, discord: "200", rooms: [RMA],
          mcp_token_sha256: "{access.token_hash(TOKENS['rami'])}"}}
  cora:  {{tailscale: cora@example, discord: "300", rooms: [RMC]}}
  dev:   {{tailscale: dev@example, discord: "400", rooms: [RMD]}}
"""
ROOMMATES = {"rami": "RMA", "cora": "RMC", "dev": "RMD"}
# Each person's identity as each front-end would claim it.
CLAIMS = {
    "olive": {"web": "olive@example", "bot": "100", "mcp": TOKENS["olive"]},
    "rami": {"web": "rami@example", "bot": "200", "mcp": TOKENS["rami"]},
    "cora": {"web": "cora@example", "bot": "300"},
    "dev": {"web": "dev@example", "bot": "400"},
    "unknown": {"web": "stranger@example", "bot": "999"},
}
# The real IOC catalog has rooms only for RMB; add a device in every room for the privacy checks.
EXTRA = [f"HES:{r}:{s}" for r in ("RMA", "RMB", "RMC", "RMD")
         for s in ("SW:LIGHT:VAL", "SW:LIGHT:RBV", "LCD1:MSG", "LCD1:STAT", "MIC1:LVL")]


def catalog() -> list[str]:
    return sorted(set(gateway.pv_names()) | set(EXTRA))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    """A front-end, as the gateway sees it: a secret plus a claim of who the user is."""

    def __init__(self, port: int, frontend: str | None, claim: str | None = None,
                 secret: str | None = None):
        self.base = f"http://127.0.0.1:{port}"
        self.headers = {"Content-Type": "application/json"}
        secret = secret if secret is not None else SECRETS.get(frontend or "", "")
        if secret:
            self.headers["Authorization"] = f"Bearer {secret}"
        if claim:
            self.headers["X-Hestia-User"] = claim

    def _call(self, method: str, path: str, body=None, timeout: float = 60.0):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def get(self, path: str):
        return self._call("GET", path)

    def write(self, pv: str, value):
        return self._call("POST", "/write", {"pv": pv, "value": value})


def as_(port: int, person: str, frontend: str = "web") -> Client:
    return Client(port, frontend, CLAIMS[person][frontend])


def start_server(gw) -> int:
    port = free_port()
    srv = gateway.serve(gw, "127.0.0.1", port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return port


@pytest.fixture
def policy_file(tmp_path):
    p = tmp_path / "policy.yaml"
    p.write_text(POLICY, encoding="utf-8")
    return p


@pytest.fixture
def offline(tmp_path, policy_file):
    """A gateway with no Channel Access. Returns (gateway, port)."""
    gw = gateway.Gateway(policy_path=policy_file, db_path=tmp_path / "log.db", secrets=SECRETS,
                         names=catalog(), rate_limit=10_000)
    gw.people()
    return gw, start_server(gw)


# --- live: sim IOCs + a real gateway ------------------------------------------------------------
@pytest.fixture(scope="session")
def sim_iocs():
    procs = []
    for script, port in CA_PORTS.items():
        env = {**os.environ, "EPICS_CA_SERVER_PORT": str(port), "PYTHONUNBUFFERED": "1",
               "HESTIA_PRINT_SPOOL": str(SPOOL)}
        procs.append(subprocess.Popen([sys.executable, str(REPO / "ioc" / script), "--sim",
                                       *SIM_ARGS.get(script, [])],
                                      cwd=REPO / "ioc", env=env, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL))
    yield procs
    for p in procs:
        p.terminate()
    for p in procs:
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()


def wait_connected(gw, names, timeout: float = 30.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if all(gw.cache.get(n, {}).get("connected") for n in names):
            return
        time.sleep(0.25)
    missing = [n for n in names if not gw.cache.get(n, {}).get("connected")]
    raise RuntimeError(f"sim IOCs never connected: {missing[:5]}")


@pytest.fixture(scope="session")
def live(sim_iocs, tmp_path_factory):
    """A real gateway against the sim IOCs, shared by the device tests. Returns (gateway, port)."""
    d = tmp_path_factory.mktemp("live")
    (d / "policy.yaml").write_text(POLICY, encoding="utf-8")
    gw = gateway.Gateway(policy_path=d / "policy.yaml", db_path=d / "log.db", secrets=SECRETS,
                         names=gateway.pv_names(), switch_gap_s=3.0, tv_key_gap_s=0.5,
                         rate_limit=10_000, poll_s=0.5).start()
    wait_connected(gw, ["HES:LR:SW:LIGHT:RBV", "HES:LR:TV1:PWR:RBV", "HES:LR:LCD1:STAT"])
    return gw, start_server(gw)
