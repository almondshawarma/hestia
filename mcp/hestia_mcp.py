#!/usr/bin/env python3
"""Hestia MCP: the apartment's PVs as tools for an LLM, acting as ONE person.

Tools: list_pvs, describe, get_pv, get_history (from InfluxDB), set_pv. Every read and write goes
through the write gateway (gateway/) under the person's own token (HESTIA_MCP_TOKEN), so the model
sees and controls exactly what that person could from the web or Discord: the same policy, pacing,
readback and changelog. The model proposes; the gateway disposes. Authorization never lives here.

set_pv also needs HESTIA_MCP_ALLOW_WRITE=1. That isn't a second policy: it's the person's own
on/off for letting an AI act at all (observe-only is the safe first rung of the
"observe → recommend → supervised act" ladder).

    HESTIA_MCP_TOKEN=<your token> HESTIA_GW_SECRET_MCP=... HESTIA_GATEWAY_URL=http://127.0.0.1:8098 \
    python mcp/hestia_mcp.py

Requires the `mcp` SDK (see requirements.txt). This process holds no Channel Access client.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bots"))

from mcp.server.fastmcp import FastMCP  # noqa: E402

from gateway_client import GatewayClient, GatewayDown  # noqa: E402

mcp = FastMCP("hestia")
GW = GatewayClient("mcp")
ME = os.environ.get("HESTIA_MCP_TOKEN", "")      # whose MCP this is; without it, shared areas only
DOWN = {"ok": False, "error": "control unavailable: the Hestia gateway is down"}


@mcp.tool()
def list_pvs() -> list[str]:
    """List the Hestia process variables this person can see (the control-system namespace)."""
    return sorted(GW.pvs(ME).get("pvs", {}))


# Who lives in which RM<x> room, so the model can resolve "<name>'s room". Kept out of the (public)
# source: set e.g. HESTIA_ROOM_OCCUPANTS="A Alex, B Sam" in the MCP client's env.
OCCUPANTS = f" ({os.environ['HESTIA_ROOM_OCCUPANTS']})" if os.environ.get("HESTIA_ROOM_OCCUPANTS") else ""


@mcp.tool()
def describe() -> str:
    """Explain the PV namespace so the model can reason about the apartment."""
    return ("Hestia PVs are HES:<AREA>:<DEVICE><n>:<SIGNAL> (EPICS Channel Access). Areas: LR living "
            f"room, KI kitchen, RMA–RMD the per-occupant rooms{OCCUPANTS}, etc. "
            "Devices: BME env sensor, MIC sound, LUX light, PRINT1 the 3D printer (in the living room), "
            "TV1 the living-room television, SW wall-switch flippers, LCD a puck's display. Signals: "
            "TEMP/RH/PRES/LUX/LVL readings; actuators use VAL (setpoint, write) / RBV (readback, trust "
            "this). You act as one person: you see and control their areas only. A write answers "
            "confirmed (with the readback), unconfirmed, sent, refused or error; only `confirmed` "
            "means the device did it. Switch writes are paced 3 s apart, so don't retry quickly.")


@mcp.tool()
def get_pv(name: str) -> dict:
    """Read the live value of one PV."""
    try:
        entry = GW.pvs(ME, [name]).get("pvs", {}).get(name)
    except GatewayDown:
        return DOWN
    if entry is None:
        return {"pv": name, "error": "not a PV you can see"}
    return {"pv": name, **entry}


@mcp.tool()
def get_history(name: str, minutes: int = 60) -> list[dict] | dict:
    """Recent time-series for a numeric PV, from InfluxDB (via the ca2influx historian)."""
    try:                                       # history follows the same privacy rule as reads
        if name not in GW.pvs(ME, [name]).get("pvs", {}):
            return {"pv": name, "error": "not a PV you can see"}
    except GatewayDown:
        return DOWN
    from influxdb_client import InfluxDBClient
    parts = name.split(":")
    device, field = parts[2], "_".join(parts[3:]).lower()
    flux = (f'from(bucket: "{os.environ.get("HESTIA_INFLUX_BUCKET","hestia")}")\n'
            f'  |> range(start: -{int(minutes)}m)\n'
            f'  |> filter(fn: (r) => r._measurement == "hestia" and r.area == "{parts[1]}" '
            f'and r.device == "{device}" and r._field == "{field}")\n'
            f'  |> aggregateWindow(every: {max(1,minutes//60)}m, fn: mean, createEmpty: false)')
    cli = InfluxDBClient(url=os.environ.get("HESTIA_INFLUX_URL", "http://127.0.0.1:8086"),
                         token=os.environ.get("HESTIA_INFLUX_TOKEN", ""),
                         org=os.environ.get("HESTIA_INFLUX_ORG", "helios"))
    out = []
    for table in cli.query_api().query(flux):
        for rec in table.records:
            out.append({"t": rec.get_time().isoformat(), "v": rec.get_value()})
    cli.close()
    return out


@mcp.tool()
def set_pv(name: str, value: str) -> dict:
    """Write a setpoint PV as this person. Numbers for on/off (1/0) and VOL:STEP; text for
    APP/SRC/KEY/LCD MSG. The gateway decides whether it's allowed, and the answer says whether
    the device confirmed it."""
    if os.environ.get("HESTIA_MCP_ALLOW_WRITE") != "1":
        return {"ok": False, "error": "this person hasn't let the AI act (HESTIA_MCP_ALLOW_WRITE=1)"}
    v: object = value
    try:
        v = int(value)
    except ValueError:
        pass
    try:
        return GW.write(ME, name, v)
    except GatewayDown:
        return DOWN


if __name__ == "__main__":
    mcp.run()
