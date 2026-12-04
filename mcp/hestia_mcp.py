#!/usr/bin/env python3
"""Hestia MCP (SCAFFOLD) — expose the apartment's PVs to an LLM as tools, safely.

Tools: list_pvs, describe, get_pv, get_history (from InfluxDB), set_pv (write — gated). The model
*proposes*; a deterministic policy *disposes* — set_pv is refused unless HESTIA_MCP_ALLOW_WRITE=1 AND
the PV is inside HESTIA_MCP_SCOPE (default: nothing writable → observe-only, the safe first rung of the
"observe → recommend → supervised act" ladder). Authorization never lives in the model.

    EPICS_CA_ADDR_LIST="192.168.8.10 192.168.8.10:5075 192.168.8.10:5076" python mcp/hestia_mcp.py
    #   set HESTIA_MCP_ALLOW_WRITE=1 and HESTIA_MCP_SCOPE="HES:LR:SW:*" to permit some writes

STATUS: scaffold — read tools work once pointed at the IOCs (+ InfluxDB for history). Writes stay off
until you opt in. Requires the `mcp` SDK (see requirements.txt).
"""
from __future__ import annotations

import fnmatch
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "ioc"))

from mcp.server.fastmcp import FastMCP  # noqa: E402

mcp = FastMCP("hestia")

# --- PV catalog (one source of truth: the IOC modules) -----------------------
def _catalog() -> list[str]:
    names: list[str] = []
    for mod in ("puck_ioc", "printer_ioc", "switch_ioc"):
        try:
            names += __import__(mod).pv_table()
        except Exception:  # noqa: BLE001
            pass
    return sorted(set(names))


# --- Channel Access ----------------------------------------------------------
from caproto.threading.client import Context  # noqa: E402
_ctx = Context()
_pvcache: dict = {}


def _pv(name: str):
    if name not in _pvcache:
        _pvcache[name] = _ctx.get_pvs(name)[0]
    return _pvcache[name]


def _scalar(data):
    v = data.tolist() if hasattr(data, "tolist") else data
    if isinstance(v, (list, tuple)):
        v = v[0] if len(v) else None
    if isinstance(v, (bytes, bytearray)):
        v = v.decode("latin-1", "ignore").rstrip("\x00")
    return v


@mcp.tool()
def list_pvs() -> list[str]:
    """List every Hestia process variable (the control-system namespace)."""
    return _catalog()


# Who lives in which RM<x> room, so the model can resolve "<name>'s room". Kept out of the (public)
# source: set e.g. HESTIA_ROOM_OCCUPANTS="A Alex, B Sam" in the MCP client's env.
OCCUPANTS = f" ({os.environ['HESTIA_ROOM_OCCUPANTS']})" if os.environ.get("HESTIA_ROOM_OCCUPANTS") else ""


@mcp.tool()
def describe() -> str:
    """Explain the PV namespace so the model can reason about the apartment."""
    return ("Hestia PVs are HES:<AREA>:<DEVICE><n>:<SIGNAL> (EPICS Channel Access). Areas: LR living "
            f"room, KI kitchen, RMA–RMD the per-occupant rooms{OCCUPANTS}, etc. "
            "Devices: BME env sensor, MIC sound, LUX light, PRINT1 the 3D printer (in the living room), "
            "TV1 the living-room television, SW wall-switch flippers. Signals: TEMP/RH/PRES/LUX/LVL "
            "readings; actuators use VAL (setpoint, write) / RBV (readback, trust this). Read freely; "
            "writes are policy-gated.")


@mcp.tool()
def get_pv(name: str) -> dict:
    """Read the live value of one PV over Channel Access."""
    pv = _pv(name)
    r = pv.read(timeout=2.0)
    return {"pv": name, "value": _scalar(r.data), "connected": bool(pv.connected)}


@mcp.tool()
def get_history(name: str, minutes: int = 60) -> list[dict]:
    """Recent time-series for a numeric PV, from InfluxDB (via the ca2influx historian)."""
    from influxdb_client import InfluxDBClient
    parts = name.split(":")
    device, field = parts[2], "_".join(parts[3:]).lower()
    flux = (f'from(bucket: "{os.environ.get("HESTIA_INFLUX_BUCKET","hestia")}")\n'
            f'  |> range(start: -{int(minutes)}m)\n'
            f'  |> filter(fn: (r) => r._measurement == "hestia" and r.device == "{device}" '
            f'and r._field == "{field}")\n'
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
def set_pv(name: str, value: float) -> dict:
    """Write a setpoint PV. Refused unless HESTIA_MCP_ALLOW_WRITE=1 and the PV is within
    HESTIA_MCP_SCOPE — the model can propose, but policy decides."""
    if os.environ.get("HESTIA_MCP_ALLOW_WRITE") != "1":
        return {"ok": False, "error": "writes disabled (set HESTIA_MCP_ALLOW_WRITE=1)"}
    scope = os.environ.get("HESTIA_MCP_SCOPE", "").split()
    if not any(fnmatch.fnmatchcase(name, g) for g in scope):
        return {"ok": False, "error": f"'{name}' outside HESTIA_MCP_SCOPE {scope}"}
    v = int(value) if float(value).is_integer() else value
    _pv(name).write(v, wait=True, timeout=3.0)
    return {"ok": True, "pv": name, "value": v}


if __name__ == "__main__":
    mcp.run()
