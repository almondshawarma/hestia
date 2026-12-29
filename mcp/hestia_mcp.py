#!/usr/bin/env python3
"""Hestia MCP: the apartment's PVs as tools for an LLM, acting as ONE person per request.

Tools: list_pvs, describe, get_pv, get_history (from InfluxDB), set_pv, tv_screenshot, snapshot,
printer_status, list_scenes, run_scene; and print_prepare, print_submit, print_jobs where HESTIA_MCP_PRINT=1 (a
gateway with print jobs on). Every read and write goes
through the write gateway (gateway/) under the person's own token, so the model sees and controls
exactly what that person could from the web or Discord: the same policy, pacing, readback and
changelog. The model proposes; the gateway disposes. Authorization never lives here.

Two ways to run it:

  stdio (one person per process; Aman's, over ssh on the server):
    HESTIA_MCP_TOKEN=<token> HESTIA_GW_SECRET_MCP=... python mcp/hestia_mcp.py
    set_pv also needs HESTIA_MCP_ALLOW_WRITE=1.

  HTTP (`--http`; roommates' own Claude over the tailnet, behind `tailscale serve`):
    HESTIA_GW_SECRET_MCP=... python mcp/hestia_mcp.py --http      # 127.0.0.1:8089/mcp
    Each request carries `Authorization: Bearer <the person's token>`; serve adds their
    `Tailscale-User-Login`. Both must name the same person (the gateway checks), on every request,
    or the answer is 401 before any tool runs. set_pv also needs `X-Hestia-Allow-Write: 1`: the
    person's own switch for letting an AI act at all (observe-only is the safe first rung).

Requires the `mcp` SDK 1.x (see requirements.txt). This process holds no Channel Access client.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bots"))

from mcp.server.fastmcp import Context, FastMCP, Image  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

from gateway_client import GatewayClient, GatewayDown  # noqa: E402

LOOPBACK = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
# The tailnet name serve forwards for, e.g. "obelisk.<tailnet>.ts.net" (kept out of this public
# file). Requests whose Host isn't loopback or one of these are refused (DNS-rebinding guard).
EXTRA_HOSTS = [h.strip() for h in os.environ.get("HESTIA_MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]

mcp = FastMCP(
    "hestia",
    stateless_http=True,           # no per-session state: identity comes with every request
    json_response=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=LOOPBACK + [x for h in EXTRA_HOSTS for x in (h, f"{h}:*")],
        allowed_origins=[f"http://{h}" for h in LOOPBACK],
    ),
)
GW = GatewayClient("mcp")
# Off unless the gateway has print jobs on (docs/design/printer-jobs.md): then the tools aren't even listed.
PRINT_TOOLS = os.environ.get("HESTIA_MCP_PRINT") == "1"
NOT_ALLOWED = {"ok": False, "error": "this person hasn't let the AI act (stdio: HESTIA_MCP_ALLOW_WRITE=1; "
                                     "HTTP: the X-Hestia-Allow-Write: 1 header)"}
DOWN = {"ok": False, "error": "control unavailable: the Hestia gateway is down"}


def bearer(value: str | None) -> str:
    return value[7:].strip() if value and value.startswith("Bearer ") else ""


def who(ctx: Context | None) -> tuple[str, str | None, bool]:
    """(token, serve login, may write) for this call. Over HTTP, from the request's own headers,
    which the edge has already checked; over stdio, from the environment (one person per process,
    no serve login, so the gateway checks the token alone)."""
    request = getattr(ctx.request_context, "request", None) if ctx else None
    if request is None:
        return (os.environ.get("HESTIA_MCP_TOKEN", ""), None,
                os.environ.get("HESTIA_MCP_ALLOW_WRITE") == "1")
    h = request.headers
    return (bearer(h.get("authorization")), h.get("tailscale-user-login", ""),
            h.get("x-hestia-allow-write") == "1")


@mcp.tool()
def list_pvs(ctx: Context) -> list[str] | dict:
    """List the Hestia process variables this person can see (the control-system namespace)."""
    token, via, _ = who(ctx)
    try:
        return sorted(GW.pvs(token, via=via).get("pvs", {}))
    except GatewayDown:
        return DOWN


# Who lives in which RM<x> room, so the model can resolve "<name>'s room". Kept out of the (public)
# source: set e.g. HESTIA_ROOM_OCCUPANTS="A Alex, B Sam" in the server's env.
OCCUPANTS = f" ({os.environ['HESTIA_ROOM_OCCUPANTS']})" if os.environ.get("HESTIA_ROOM_OCCUPANTS") else ""


@mcp.tool()
def describe() -> str:
    """Explain the PV namespace so the model can reason about the apartment."""
    return ("Hestia PVs are HES:<AREA>:<DEVICE><n>:<SIGNAL> (EPICS Channel Access). Areas: LR living "
            f"room, KI kitchen, RMA–RMD the per-occupant rooms{OCCUPANTS}, etc. "
            "Devices: BME env sensor, MIC sound, LUX light, PRINT1 the 3D printer (in the living room), "
            "TV1 the living-room television, SW wall-switch flippers, LCD a puck's display, GLOBE/LAMP "
            "dimmable lights, FAN a tower fan. Signals: TEMP/RH/PRES/LUX/LVL readings; actuators use VAL "
            "(setpoint, write) / RBV (readback, trust this). Lights: PWR on/off, BRT brightness 1-100 "
            "(LVL is the dimmer's raw level). Fans: PWR on/off, SPD speed 1..SPD:MAX, OSC oscillation "
            "on/off, MODE normal/natural/sleep/auto, TMR the fan's own off timer in hours 1..TMR:MAX "
            "(read the :MAX PVs first; this fan's timer stops at 6), TEMP its own thermometer. Turning a "
            "fan on remotely also starts its off timer (a safe state that doesn't need Hestia); a remote "
            "write can't cancel it, only the fan's button can. The printer: LIGHT:VAL is its chamber light "
            "(0/1; its camera sees little without it), the only thing on it you can write. For everything about it at once, "
            "what's in its four filament trays included, use printer_status. STAT says whether a device is "
            "reachable. severity 3 (INVALID) means the device isn't answering: the value is only its last "
            "one, so don't report it as current. You act as one person: you see and control their areas only. A write answers "
            "confirmed (with the readback), unconfirmed, sent, refused or error; only `confirmed` "
            "means the device did it. Switch writes are paced 3 s apart, so don't retry quickly. "
            "To change several things together (e.g. lights off and the TV on), see list_scenes.")


@mcp.tool()
def get_pv(name: str, ctx: Context) -> dict:
    """Read the live value of one PV."""
    token, via, _ = who(ctx)
    try:
        entry = GW.pvs(token, [name], via=via).get("pvs", {}).get(name)
    except GatewayDown:
        return DOWN
    if entry is None:
        return {"pv": name, "error": "not a PV you can see"}
    return {"pv": name, **entry}


@mcp.tool()
def get_history(name: str, ctx: Context, minutes: int = 60) -> list[dict] | dict:
    """Recent time-series for a numeric PV, from InfluxDB (via the ca2influx historian)."""
    token, via, _ = who(ctx)
    try:                                       # history follows the same privacy rule as reads
        if name not in GW.pvs(token, [name], via=via).get("pvs", {}):
            return {"pv": name, "error": "not a PV you can see"}
    except GatewayDown:
        return DOWN
    from influxdb_client import InfluxDBClient
    parts = name.split(":")
    device, field = parts[2], "_".join(parts[3:]).lower()
    flux = (f'from(bucket: "{os.environ.get("HESTIA_INFLUX_BUCKET") or "hestia"}")\n'
            f'  |> range(start: -{int(minutes)}m)\n'
            f'  |> filter(fn: (r) => r._measurement == "hestia" and r.area == "{parts[1]}" '
            f'and r.device == "{device}" and r._field == "{field}")\n'
            f'  |> aggregateWindow(every: {max(1,minutes//60)}m, fn: mean, createEmpty: false)')
    cli = InfluxDBClient(url=os.environ.get("HESTIA_INFLUX_URL") or "http://127.0.0.1:8086",
                         token=os.environ.get("HESTIA_INFLUX_TOKEN", ""),
                         org=os.environ.get("HESTIA_INFLUX_ORG") or "helios")
    out = []
    for table in cli.query_api().query(flux):
        for rec in table.records:
            out.append({"t": rec.get_time().isoformat(), "v": rec.get_value()})
    cli.close()
    return out


@mcp.tool()
def set_pv(name: str, value: str, ctx: Context) -> dict:
    """Write a setpoint PV (a :VAL) as this person. Numbers for on/off (PWR, OSC, MUTE: 1/0),
    VOL:STEP, light BRT (1-100), fan SPD (1..its SPD:MAX) and fan TMR (off-timer hours, 1..its
    TMR:MAX; 0 is refused: only the fan's button cancels its timer); text for APP/SRC/KEY/LCD MSG and
    fan MODE (normal/natural/sleep/auto). The gateway decides whether it's allowed, and the answer
    says whether the device confirmed it."""
    token, via, may_write = who(ctx)
    if not may_write:
        return NOT_ALLOWED
    v: object = value
    try:
        v = int(value)
    except ValueError:
        pass
    try:
        return GW.write(token, name, v, via=via)
    except GatewayDown:
        return DOWN


@mcp.tool()
def list_scenes(ctx: Context) -> dict:
    """Scenes this person can run: named sets of writes, e.g. "movie" (living-room light off, TV on,
    Netflix) or "bedtime". Each lists the PVs it sets."""
    token, via, _ = who(ctx)
    try:
        return GW.scenes(token, via=via)
    except GatewayDown:
        return DOWN


@mcp.tool()
def run_scene(name: str, ctx: Context) -> dict:
    """Run a scene by name as this person. The answer's verdict is ok, partial (some steps didn't
    confirm: `error` names them), failed or refused, with every step's own answer. Needs the same
    permission to act as set_pv."""
    token, via, may_write = who(ctx)
    if not may_write:
        return NOT_ALLOWED
    try:
        return GW.scene(token, name, via=via)
    except GatewayDown:
        return DOWN


@mcp.tool(structured_output=False)     # an image, not JSON
def tv_screenshot(ctx: Context, tv: str = "HES:LR:TV1") -> list | dict:
    """See what a TV is showing right now (960x540 PNG, menus and apps included). Use it to check
    that a TV command did what you meant: TV keys report nothing back, so the screen is the only
    readback for an on-screen keyboard, a menu or a dialog. Every call is a fresh capture, logged
    under this person's name; protected video (e.g. Netflix) comes back as an error."""
    token, via, _ = who(ctx)
    try:
        png, meta = GW.screenshot(token, tv, via=via)
    except GatewayDown:
        return DOWN
    if png is None:
        return {"ok": False, "tv": tv, "error": meta.get("error") or "no screenshot"}
    return _picture(tv, png, meta)


@mcp.tool(structured_output=False)     # an image, not JSON
def snapshot(ctx: Context, device: str = "HES:LR:PRINT1") -> list | dict:
    """Take a picture of a device right now. HES:LR:PRINT1 is the 3D printer's own camera (640x360
    JPEG from inside the enclosure: the bed, the part and the toolhead; use it to check that the bed
    is clear before a print, how a print is going, or that it finished cleanly). A TV prefix such
    as HES:LR:TV1 gives its screen, the same as tv_screenshot. Every call is a fresh picture, logged
    under this person's name; a device with no camera or one that's off comes back as an error."""
    token, via, _ = who(ctx)
    try:
        img, meta = GW.snapshot(token, device, via=via)
    except GatewayDown:
        return DOWN
    if img is None:
        return {"ok": False, "device": device, "error": meta.get("error") or "no picture"}
    return _picture(device, img, meta)


PRINTER_SIGNALS = ("STAT", "SUBSTAT", "JOB", "TASKID", "PROG", "LAYER", "LAYERS", "ETA", "NOZ:RBV", "NOZ:TGT",
                   "BED:RBV", "BED:TGT", "CHAMT", "FAN", "SPD:RBV", "FIL", "ALM", "LIGHT:RBV", "TRAY:ACT",
                   *(f"TRAY{n}:{sig}" for n in range(1, 5) for sig in ("STAT", "MAT", "COLOR")))


@mcp.tool()
async def printer_status(ctx: Context, device: str = "HES:LR:PRINT1") -> dict:
    """Everything the 3D printer reports, in one call: what it's doing, the job, progress, temperatures,
    the light, and what's in each filament tray (numbered 1-4 as on its screen).

    `answering` false means the printer has gone quiet (off, or off the network): every value is only
    its last one, so say that instead of reporting it as current. `trays` null means it isn't saying
    what's loaded. A tray's material and color are what a person set on the printer, not something it
    measured; `in use` means that filament is in the head. Names matter: PLA+ and PLA Silk aren't the
    same. `state_code` is the printer's own number, for a state with no word yet (state:<m>/<s>)."""
    from anyio import to_thread
    token, via, _ = who(ctx)
    names = [f"{device}:{s}" for s in PRINTER_SIGNALS]
    try:
        got = (await to_thread.run_sync(lambda: GW.pvs(token, names, via=via))).get("pvs", {})
    except GatewayDown:
        return DOWN
    if f"{device}:STAT" not in got:
        return {"device": device, "error": "not a printer you can see"}

    def live(sig: str) -> bool:
        e = got.get(f"{device}:{sig}") or {}
        return bool(e.get("connected")) and (e.get("severity") or 0) < 3

    v = {s: (got.get(f"{device}:{s}") or {}).get("value") for s in PRINTER_SIGNALS}
    return {
        "device": device, "answering": live("STAT"), "state": v["STAT"], "state_code": v["SUBSTAT"],
        "job": v["JOB"] or None, "task_id": v["TASKID"] or None, "progress_percent": v["PROG"],
        "layer": v["LAYER"], "layers": v["LAYERS"] or None, "seconds_left": v["ETA"],
        "nozzle_c": {"now": v["NOZ:RBV"], "target": v["NOZ:TGT"]},
        "bed_c": {"now": v["BED:RBV"], "target": v["BED:TGT"]}, "chamber_c": v["CHAMT"],
        "fan_percent": v["FAN"], "speed": v["SPD:RBV"], "light_on": bool(v["LIGHT:RBV"]),
        "filament_in_head": bool(v["FIL"]), "fault": bool(v["ALM"]),
        "tray_in_use": (v["TRAY:ACT"] or None) if live("TRAY:ACT") else None,
        "trays": [{"tray": n, "state": v[f"TRAY{n}:STAT"], "material": v[f"TRAY{n}:MAT"] or None,
                   "color": v[f"TRAY{n}:COLOR"] or None} for n in range(1, 5)] if live("TRAY1:STAT") else None}


# --- printing (docs/design/printer-jobs.md). No approve and no stop here, and the gateway would refuse
# them from this front-end anyway: those are a person's tap on Discord. ---
async def print_prepare(ctx: Context, model: str, kind: str, preset: str, name: str,
                        tray: int | None = None) -> list | dict:
    """Get a 3D print ready: slice a model and take a fresh picture of the printer's bed. Starts
    nothing. `kind` is "scad" (preferred: `model` is OpenSCAD source, in mm, one part sitting flat on
    z=0, no larger than 256 mm each way) or "stl" (`model` is the file in base64). `preset` picks the
    material and settings: print_jobs lists them, and what's in the printer's trays. `name` is a short
    name for the part. `tray` (1-4) is the one to print from. Leave it out if only one holds that
    material; if several do, ask the person which color they want instead of choosing for them.

    Usually takes seconds, at most 6 minutes; if your client gives up first, look in print_jobs. Look
    hard at the picture that comes back: is the bed empty, the plate on, the last part gone? Then tell
    the person the time, the grams, the tray with its material and color, any slicer warnings and what you see. If
    they want it, call print_submit within 30 minutes of the picture."""
    from anyio import to_thread
    token, via, may_write = who(ctx)
    if not may_write:
        return NOT_ALLOWED
    if kind != "stl":       # text; the gateway refuses the kinds it doesn't take, by name
        model = base64.b64encode(model.encode()).decode()
    body = {"model": model, "kind": kind, "preset": preset, "name": name, "tray": tray}
    try:        # in a thread: FastMCP runs a plain function on the event loop, stalling everyone's calls
        r = await to_thread.run_sync(lambda: GW.print_step(token, "prepare", body, via))
        img = await to_thread.run_sync(lambda: GW.print_picture(r["job"], token, via)) if r.get("ok") else None
    except GatewayDown:
        return DOWN
    if not r.get("ok"):
        return r
    if img is None:
        return {**r, "ok": False, "error": "prepared, but its bed picture couldn't be read: don't submit it"}
    return [json.dumps(r), Image(data=img, format="jpeg")]


async def print_submit(ctx: Context, job: str, recommendation: str) -> dict:
    """Ask the residents to approve a prepared print, only once your person has said they want it.
    `recommendation` goes on the Discord card under your name: say what you saw on the bed, whether
    you'd print it, and any doubt. This doesn't start anything: a resident has to tap Approve on
    Discord, and you can't approve for them or by any other route."""
    from anyio import to_thread
    token, via, may_write = who(ctx)
    if not may_write:
        return NOT_ALLOWED
    try:
        r = await to_thread.run_sync(lambda: GW.print_step(
            token, "submit", {"job": job, "recommendation": recommendation}, via))
    except GatewayDown:
        return DOWN
    if r.get("ok"):
        tenth, half = (round((r.get("seconds") or 0) * f / 60) for f in (0.1, 0.5))
        r["next"] = (
            "Waiting for a resident to tap Approve on Discord; print_jobs shows when they have. If you're "
            "still here once it's printing, take a snapshot after the first layer (print_jobs lists the "
            "pictures the house has posted to Discord), "
            f"about {tenth} min in (10 %) and about {half} min in (50 %), and tell your person what you "
            "see. You can only advise: you can't pause or stop it. If it looks wrong, say so plainly and "
            "tell them to use Stop on Discord (/printer), or the printer's touchscreen.")
    return r


async def print_jobs(ctx: Context) -> dict:
    """The house's recent print jobs and their state (prepared, waiting for approval, starting, started,
    unconfirmed, finished, stopped, failed, expired, stale, rejected, unknown), whether the printer is ready,
    what's in its trays, and the presets print_prepare takes. "starting" can last minutes while a big file
    uploads. "started" means it's printing: read HES:LR:PRINT1:STAT and PROG for how far it is."""
    from anyio import to_thread
    token, via, _ = who(ctx)
    try:
        r = await to_thread.run_sync(lambda: GW.print_jobs(token, via=via))
    except GatewayDown:
        return DOWN
    keep = ("id", "name", "state", "reason", "requester", "decided_by", "preset", "material", "tray",
            "tray_color", "seconds",
            "grams", "layers", "warnings", "created", "expires", "ended_at", "pictures")
    return {**r, "jobs": [{k: j.get(k) for k in keep} for j in r["jobs"]]} if "jobs" in r else r


if PRINT_TOOLS:
    mcp.tool(structured_output=False)(print_prepare)        # an image, not JSON
    mcp.tool()(print_submit)
    mcp.tool()(print_jobs)


def _picture(device: str, img: bytes, meta: dict) -> list:
    import time as _t
    taken = _t.strftime("%H:%M:%S", _t.localtime(meta.get("taken_at") or _t.time()))
    fmt = "jpeg" if meta.get("content_type") == "image/jpeg" else "png"
    return [f"{device} at {taken} (fresh picture, logged)", Image(data=img, format=fmt)]


class Edge:
    """The HTTP door (remote-MCP design M1, M4, M6). Every request needs the person's token AND the
    Tailscale login `serve` set, naming the same person, checked with the gateway on every request
    (no cache, so removing a token's hash from the policy locks them out at once). Anything else is
    401 before the MCP layer sees it. Binding to loopback makes `serve` the only way in, and serve
    strips any client-sent Tailscale-User-Login, so that header can be trusted here."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":            # lifespan: the session manager's startup
            return await self.app(scope, receive, send)
        from anyio import to_thread
        from starlette.datastructures import Headers
        from starlette.responses import JSONResponse
        h = Headers(scope=scope)
        token, via = bearer(h.get("authorization")), h.get("tailscale-user-login", "")
        if not (token and via):
            why = "missing token" if not token else "not through tailscale serve"
            return await JSONResponse({"error": f"unauthorized: {why}"}, 401)(scope, receive, send)
        try:
            me = await to_thread.run_sync(lambda: GW.whoami(token, via=via))
        except GatewayDown:
            return await JSONResponse(DOWN, 503)(scope, receive, send)
        if "known" not in me:                  # the gateway refused US: our own secret is wrong
            print(f"[mcp] gateway refused the MCP front-end: {me.get('error')}", flush=True)
            return await JSONResponse({"error": "control unavailable: server misconfigured"}, 503)(
                scope, receive, send)
        if me["known"] is not True:
            print(f"[mcp] 401 for login {via!r}: token doesn't belong to it", flush=True)
            return await JSONResponse({"error": "unauthorized: this token isn't yours"}, 401)(
                scope, receive, send)
        await self.app(scope, receive, send)


def main() -> None:
    ap = argparse.ArgumentParser(description="Hestia MCP server")
    ap.add_argument("--http", action="store_true", help="serve Streamable HTTP for remote clients")
    args = ap.parse_args()
    if not args.http:
        mcp.run()
        return
    import uvicorn
    bind, port = os.environ.get("HESTIA_MCP_BIND", "127.0.0.1"), int(os.environ.get("HESTIA_MCP_PORT", "8089"))
    print(f"[mcp] HTTP on {bind}:{port}/mcp; extra hosts {EXTRA_HOSTS or 'none'}; gateway "
          f"{GW.url.geturl()}; front-end secret {'set' if GW.secret else 'MISSING (every call 401)'}",
          flush=True)
    uvicorn.run(Edge(mcp.streamable_http_app()), host=bind, port=port, log_level="warning")


if __name__ == "__main__":
    main()
