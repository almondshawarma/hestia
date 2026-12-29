"""The remote MCP (docs/design/remote-mcp.md, M1-M6): mcp/hestia_mcp.py --http as a
subprocess in front of a real gateway, driven by the MCP SDK's own client the way a roommate's
Claude Code would be, with the headers `tailscale serve` would add. Skipped without the mcp SDK."""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

pytest.importorskip("mcp")

import gateway  # noqa: E402
from conftest import REPO, SECRETS, TOKENS, catalog, free_port  # noqa: E402


REMOTE_GW: list[str] = []      # the fixture's gateway URL, for the stdio test


@pytest.fixture
def remote(tmp_path, policy_file):
    gw = gateway.Gateway(policy_path=policy_file, db_path=tmp_path / "log.db", secrets=SECRETS,
                         names=catalog(), rate_limit=10_000)
    for n in gw.names:
        gw.cache[n] = {"value": 0, "units": "", "severity": 0, "connected": True, "ts": time.time()}
    gport = free_port()
    REMOTE_GW[:] = [f"http://127.0.0.1:{gport}"]
    srv = gateway.serve(gw, "127.0.0.1", gport)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    mport = free_port()
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "HESTIA_MCP_PORT": str(mport),
           "HESTIA_GATEWAY_URL": f"http://127.0.0.1:{gport}", "HESTIA_GW_SECRET_MCP": SECRETS["mcp"],
           "HESTIA_MCP_PRINT": "1"}
    env.pop("HESTIA_MCP_TOKEN", None)
    proc = subprocess.Popen([sys.executable, str(REPO / "mcp" / "hestia_mcp.py"), "--http"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{mport}/mcp"
    for _ in range(100):
        try:
            urllib.request.urlopen(url, timeout=1)
        except urllib.error.HTTPError:
            break                                  # it answers (401): up
        except OSError:
            time.sleep(0.1)
    yield gw, url
    proc.kill()
    srv.shutdown()
    srv.server_close()


def headers(token=None, login=None, write=False):
    h = {}
    if token:
        h["Authorization"] = f"Bearer {token}"
    if login:
        h["Tailscale-User-Login"] = login                    # what serve sets
    if write:
        h["X-Hestia-Allow-Write"] = "1"
    return h


def raw_status(url, h) -> int:
    """POST an MCP initialize with these headers; just the HTTP status."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}})
    req = urllib.request.Request(url, data=body.encode(), method="POST", headers={
        **h, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def call(url, h, tool, **args):
    """One tool call through the real MCP client; the tool's JSON result."""
    import anyio
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(url, headers=h) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool(tool, args)
                if res.structuredContent is not None:
                    sc = res.structuredContent
                    return sc.get("result", sc)
                return json.loads(res.content[0].text)
    return anyio.run(go)


# --- M1: both factors, naming the same person, or 401 before any tool runs ---------------------
@pytest.mark.parametrize("h,why", [
    (headers(), "nothing"),
    (headers(token=TOKENS["rami"]), "token but not through serve"),
    (headers(login="rami@example"), "serve but no token"),
    (headers(token="wrong", login="rami@example"), "wrong token"),
    (headers(token=TOKENS["rami"], login="olive@example"), "rami's token from olive's login"),
    (headers(token=TOKENS["olive"], login="rami@example"), "olive's token from rami's login"),
    (headers(token=TOKENS["rami"], login="cora@example"), "a roommate without a token"),
])
def test_401_unless_token_and_login_name_one_person(remote, h, why):
    _, url = remote
    assert raw_status(url, h) == 401, why


def test_right_pair_gets_in(remote):
    _, url = remote
    assert raw_status(url, headers(TOKENS["rami"], "rami@example")) == 200


# --- M2: the same view as the web, through the gateway -----------------------------------------
def test_roommate_sees_shared_and_own_room_only(remote):
    gw, url = remote
    names = call(url, headers(TOKENS["rami"], "rami@example"), "list_pvs")
    from access import People
    assert set(names) == set(gw.view(People.load(gw._policy_path).resolve("web", "rami@example"))["pvs"])
    assert any(n.startswith("HES:RMA:") for n in names)
    assert not any(n.startswith(("HES:RMB:", "HES:RMC:", "HES:RMD:")) for n in names)
    other = call(url, headers(TOKENS["rami"], "rami@example"), "get_pv", name="HES:RMB:BME1:TEMP")
    assert other["error"] == "not a PV you can see"


# --- M3: writes are the person's opt-in; then the gateway decides and logs ----------------------
def test_write_needs_the_opt_in_and_never_reaches_the_gateway_without_it(remote):
    gw, url = remote
    before = gw.log.count()
    r = call(url, headers(TOKENS["rami"], "rami@example"), "set_pv", name="HES:RMA:SW:LIGHT:VAL", value="1")
    assert r["ok"] is False and "X-Hestia-Allow-Write" in r["error"]
    assert gw.log.count() == before                           # nothing was sent


def test_opted_in_write_is_the_gateways_call_under_the_persons_name(remote):
    gw, url = remote
    h = headers(TOKENS["rami"], "rami@example", write=True)
    own = call(url, h, "set_pv", name="HES:RMA:SW:LIGHT:VAL", value="1")
    assert own["error"] == "device offline"                  # allowed; no device in this test
    theirs = call(url, h, "set_pv", name="HES:RMB:SW:LIGHT:VAL", value="1")
    assert theirs["verdict"] == "refused"
    rows = gw.log.entries(gw.person("web", "olive@example"), 2)   # the owner's view of the log
    assert {(e["person"], e["frontend"]) for e in rows} == {("rami", "mcp")}


# --- M6: revocation takes effect on the next request -------------------------------------------
def test_removing_the_token_hash_locks_them_out(remote, policy_file):
    import re

    import access
    _, url = remote
    h = headers(TOKENS["rami"], "rami@example")
    assert raw_status(url, h) == 200
    text = policy_file.read_text(encoding="utf-8")
    revoked = re.sub(r',\s*mcp_token_sha256: "' + access.token_hash(TOKENS["rami"]) + '"', "", text)
    assert revoked != text
    policy_file.write_text(revoked, encoding="utf-8")
    time.sleep(0.05)                                         # a new mtime; no restart
    assert raw_status(url, h) == 401


# --- stdio (the owner's path over ssh) still works with the token alone -------------------------
def test_stdio_still_acts_as_the_tokens_owner(remote):
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    gw, _ = remote
    env = {**os.environ, "HESTIA_GATEWAY_URL": REMOTE_GW[0], "HESTIA_GW_SECRET_MCP": SECRETS["mcp"],
           "HESTIA_MCP_TOKEN": TOKENS["rami"]}
    env.pop("HESTIA_MCP_ALLOW_WRITE", None)
    params = StdioServerParameters(command=sys.executable, args=[str(REPO / "mcp" / "hestia_mcp.py")], env=env)

    async def go():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                names = (await s.call_tool("list_pvs", {})).structuredContent["result"]
                write = (await s.call_tool("set_pv", {"name": "HES:RMA:SW:LIGHT:VAL", "value": "1"}))
                return names, json.loads(write.content[0].text)
    names, write = anyio.run(go)
    assert any(n.startswith("HES:RMA:") for n in names)          # resolved to rami by token alone
    assert "HESTIA_MCP_ALLOW_WRITE" in write["error"]            # stdio opt-in is still the env


# --- tv_screenshot: an image the client can show, under the person's name, no opt-in needed ----
def test_tv_screenshot_comes_back_as_an_image(remote):
    import anyio
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    pytest.importorskip("PIL")
    from test_screenshot import KEY, FakeTV
    gw, url = remote
    tv = FakeTV()
    gw.screens, gw.screen_key = {"HES:LR:TV1": tv.url}, KEY

    async def go():
        async with streamablehttp_client(url, headers=headers(TOKENS["rami"], "rami@example")) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return await s.call_tool("tv_screenshot", {})
    try:
        res = anyio.run(go)
    finally:
        tv.close()
    kinds = [c.type for c in res.content]
    assert kinds == ["text", "image"] and res.content[1].mimeType == "image/png"
    assert "HES:LR:TV1" in res.content[0].text
    row = gw.log.entries(gw.person("web", "olive@example"), 1)[0]
    assert (row["person"], row["frontend"], row["verdict"]) == ("rami", "mcp", "captured")


# --- snapshot: the printer's camera as a JPEG image, same rules -----------------------------------
def test_printer_snapshot_comes_back_as_a_jpeg(remote):
    import anyio
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    pytest.importorskip("PIL")
    from test_snapshot import FakeCamera
    gw, url = remote
    cam = FakeCamera()
    gw.cameras = {"HES:LR:PRINT1": cam.url}

    async def go():
        async with streamablehttp_client(url, headers=headers(TOKENS["rami"], "rami@example")) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                ok = await s.call_tool("snapshot", {"device": "HES:LR:PRINT1"})
                bad = await s.call_tool("snapshot", {"device": "HES:LR:BME1"})
                return ok, bad
    try:
        ok, bad = anyio.run(go)
    finally:
        cam.close()
        gw.cameras = {}
    assert [c.type for c in ok.content] == ["text", "image"] and ok.content[1].mimeType == "image/jpeg"
    assert "HES:LR:PRINT1" in ok.content[0].text
    assert "no camera" in json.loads(bad.content[0].text)["error"]
    row = gw.log.entries(gw.person("web", "olive@example"), 2)[1]
    assert (row["person"], row["frontend"], row["pv"], row["verdict"]) == (
        "rami", "mcp", "HES:LR:PRINT1:CAM", "captured")


# --- print jobs: Claude prepares and asks; only a person's tap starts or stops anything ------------
def session(url, h, steps):
    """Run `await steps(s)` in one MCP session."""
    import anyio
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(url, headers=h) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return await steps(s)
    return anyio.run(go)


@pytest.fixture
def printing(remote, tmp_path):
    pytest.importorskip("PIL")
    import prints
    import slicing
    from test_print import DEV, FakePrinter
    from test_snapshot import FakeCamera
    gw, url = remote
    cam = FakeCamera("still")
    gw.cameras = {DEV: cam.url}
    gw.prints = prints.PrintDesk(gw, spool=tmp_path / "spool", slicer=slicing.SimSlicer())
    yield gw, url, FakePrinter(gw, tmp_path / "spool")
    cam.close()


PART = {"model": "cube(20);", "kind": "scad", "preset": "pla-plus-0.20", "name": "clip", "tray": 1}


def test_a_claude_can_prepare_and_ask_but_nothing_starts(printing):
    gw, url, printer = printing

    async def steps(s):
        listed = json.loads((await s.call_tool("print_jobs", {})).content[0].text)
        got = await s.call_tool("print_prepare", PART)
        job = json.loads(got.content[0].text)["job"]
        asked = await s.call_tool("print_submit", {"job": job, "recommendation": "Bed is clear."})
        after = json.loads((await s.call_tool("print_jobs", {})).content[0].text)
        return listed, got, job, json.loads(asked.content[0].text), after
    listed, got, job, asked, after = session(url, headers(TOKENS["rami"], "rami@example", write=True), steps)
    assert listed["presets"]["pla-0.20"] == "PLA" and listed["printer"] == "ready" and listed["jobs"] == []
    assert listed["trays"][3] == {"tray": 4, "state": "loaded", "material": "PLA+", "color": "#FFFFFF"}
    assert [c.type for c in got.content] == ["text", "image"] and got.content[1].mimeType == "image/jpeg"
    assert asked["ok"] and "can't pause or stop" in asked["next"] and "about 2 min in (10 %)" in asked["next"]
    assert [(j["id"], j["state"], j["requester"]) for j in after["jobs"]] == [(job, "waiting", "rami")]
    assert gw.prints.job(job)["model_sha256"] == __import__("hashlib").sha256(b"cube(20);").hexdigest()
    assert printer.sent == [] and printer.stops == []


def test_no_print_tool_can_approve_or_stop(printing):
    _, url, _ = printing

    async def steps(s):
        return {t.name for t in (await s.list_tools()).tools}
    names = session(url, headers(TOKENS["olive"], "olive@example", write=True), steps)
    assert {n for n in names if "print" in n} == {"print_prepare", "print_submit", "print_jobs",
                                                  "printer_status"}
    assert not [n for n in names if any(w in n for w in ("approve", "reject", "stop", "pause", "start"))]


def test_print_tools_need_the_opt_in_and_pass_on_refusals(printing):
    gw, url, _ = printing
    r = call(url, headers(TOKENS["rami"], "rami@example"), "print_prepare", **PART)
    assert "X-Hestia-Allow-Write" in r["error"] and gw.prints.jobs() == []
    h = headers(TOKENS["rami"], "rami@example", write=True)
    assert "no such preset" in call(url, h, "print_prepare", **{**PART, "preset": "hot"})["error"]
    assert "not 'gcode'" in call(url, h, "print_prepare", **{**PART, "kind": "gcode"})["error"]


def test_a_slow_slice_doesnt_stall_everyone_else(printing):
    gw, url, _ = printing
    make = gw.prints.slicer.slice
    gw.prints.slicer.slice = lambda *a: (time.sleep(4), make(*a))[1]
    done = []
    t = threading.Thread(target=lambda: done.append(
        call(url, headers(TOKENS["rami"], "rami@example", write=True), "print_prepare", **PART)))
    t.start()
    time.sleep(1.0)
    t0 = time.monotonic()
    call(url, headers(TOKENS["olive"], "olive@example"), "get_pv", name="HES:LR:PRINT1:STAT")
    assert time.monotonic() - t0 < 2 and not done
    t.join()


def test_print_tools_arent_listed_unless_print_jobs_are_on():
    code = "import sys; sys.path.insert(0, 'mcp'); import hestia_mcp as m; print(len([t for t in m.mcp._tool_manager.list_tools() if 'print' in t.name]))"
    for flag, n in (("", "1"), ("1", "4")):     # printer_status only reads
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True,
                             env={**os.environ, "HESTIA_MCP_PRINT": flag})
        assert out.stdout.strip() == n, out.stderr
    assert 'HESTIA_MCP_PRINT: "${HESTIA_MCP_PRINT:-}"' in (
        REPO / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")


def test_printer_status_is_the_whole_printer_in_one_call(remote):
    gw, url = remote
    dev, h = "HES:LR:PRINT1", headers(TOKENS["rami"], "rami@example")

    def show(severity=0, tray_severity=0, **v):
        got = {"STAT": "printing", "SUBSTAT": 2075, "JOB": "cube.gcode", "PROG": 40.0, "LIGHT:RBV": 1,
               "TRAY:ACT": 4, "TRAY4:STAT": "in use", "TRAY4:MAT": "PLA+", "TRAY4:COLOR": "#FFFFFF",
               "TRAY1:STAT": "loaded", "TRAY3:STAT": "empty", "TRAY3:MAT": "", **v}
        for sig, value in got.items():
            gw.cache[f"{dev}:{sig}"] = {"value": value, "units": "", "connected": True, "ts": time.time(),
                                        "severity": tray_severity if sig.startswith("TRAY") else severity}
    show()
    r = call(url, h, "printer_status")
    assert (r["answering"], r["state"], r["state_code"], r["progress_percent"], r["light_on"]) == (
        True, "printing", 2075, 40.0, True)
    assert r["tray_in_use"] == 4 and r["trays"][3] == {"tray": 4, "state": "in use", "material": "PLA+",
                                                       "color": "#FFFFFF"}
    assert r["trays"][2]["material"] is None
    show(tray_severity=3)                                   # the trays alone went unanswered
    r = call(url, h, "printer_status")
    assert r["answering"] is True and r["trays"] is None and r["tray_in_use"] is None
    show(severity=3, tray_severity=3)                       # switched off: last values, and says so
    r = call(url, h, "printer_status")
    assert r["answering"] is False and r["state"] == "printing"
    assert "not a printer you can see" in call(url, h, "printer_status", device="HES:RMB:PRINT9")["error"]
