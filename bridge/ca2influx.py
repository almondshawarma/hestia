#!/usr/bin/env python3
"""ca2influx, camonitor Hestia PVs into an InfluxDB `hestia` bucket for Grafana.

The EPICS control plane (Channel Access) is "canonical" and this bridge is morehistoric, so
Hestia rides an existing InfluxDB + Grafana stack, alongside the IOCs on the Obelisk.

early scaffold: subscribes to a fixed PV list and writes each update as a point tagged by area
and device. Point it at the PVs `ioc/puck_ioc.py --list-pvs` prints.

Env: HESTIA_INFLUX_URL, HESTIA_INFLUX_TOKEN, HESTIA_INFLUX_ORG (default helios),
     HESTIA_INFLUX_BUCKET (default hestia), EPICS_CA_ADDR_LIST (point at the IOC host)
"""
from __future__ import annotations

import os
import threading
import time

from caproto.threading.client import Context

# --- config ------------------------------------------------------------------
INFLUX_URL = os.environ.get("HESTIA_INFLUX_URL", "http://127.0.0.1:8086")
INFLUX_TOKEN = os.environ.get("HESTIA_INFLUX_TOKEN", "")
INFLUX_ORG = os.environ.get("HESTIA_INFLUX_ORG", "helios")
INFLUX_BUCKET = os.environ.get("HESTIA_INFLUX_BUCKET", "hestia")

# PVs to archive. TODO: generate from docs/NAMING.md or the IOCs' --list-pvs.
PVS = [
    "HES:LR:BME1:TEMP",
    "HES:LR:BME1:RH",
    "HES:LR:BME1:PRES",
    "HES:LR:LUX1:LUX",
    "HES:LR:MIC1:LVL",
    "HES:RMB:BME1:TEMP",
    "HES:RMB:BME1:RH",
    "HES:RMB:BME1:PRES",
    "HES:RMB:LUX1:LUX",
    "HES:RMB:MIC1:LVL",
    # 3D printer (Centauri CC2) — numeric telemetry only; STRING PVs (STAT/JOB/SPD:RBV) are not
    # time-series and stay out of Influx (graph the numbers; read state live off Channel Access).
    "HES:LR:PRINT1:NOZ:RBV",
    "HES:LR:PRINT1:NOZ:TGT",
    "HES:LR:PRINT1:BED:RBV",
    "HES:LR:PRINT1:BED:TGT",
    "HES:LR:PRINT1:CHAMT",
    "HES:LR:PRINT1:PROG",
    "HES:LR:PRINT1:LAYER",
    "HES:LR:PRINT1:LAYERS",
    "HES:LR:PRINT1:ETA",
    "HES:LR:PRINT1:FAN",
    "HES:LR:PRINT1:ALM",
]


def _parse(pv_name: str) -> tuple[str, str, str]:
    """HES:<AREA>:<DEVICE>:<SIGNAL...> -> (field, area, device). Multi-segment signals join with '_',
    so HES:LR:PRINT1:NOZ:RBV -> ('noz_rbv', 'LR', 'PRINT1')."""
    parts = pv_name.split(":")
    area, device = parts[1], parts[2]
    field = "_".join(parts[3:]).lower()
    return field, area, device


def exit_if_search_dies(ctx, period: float = 10.0) -> None:
    """caproto's 'search' thread is what reconnects a PV after a dropped circuit. An uncaught
    CaprotoTimeoutError (a circuit slow to open, e.g. while the Obelisk is stalled) kills it
    silently, and from then on every disconnect is permanent: no more updates, no error.
    Exit instead, so Docker's restart policy brings us back with a fresh Context."""
    def watch():
        while True:
            time.sleep(period)
            t = getattr(ctx, "_process_search_results_thread", None)   # private; absent -> assume fine
            if t is not None and not t.is_alive():
                print("[ca2influx] CA search thread died; exiting for a clean restart", flush=True)
                os._exit(1)
    threading.Thread(target=watch, name="ca-watchdog", daemon=True).start()


def main() -> None:
    from influxdb_client import InfluxDBClient, Point
    from influxdb_client.client.write_api import SYNCHRONOUS

    influx = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
    write_api = influx.write_api(write_options=SYNCHRONOUS)

    ctx = Context()
    exit_if_search_dies(ctx)
    pvs = ctx.get_pvs(*PVS)

    def make_cb(pv_name: str):
        measurement, area, device = _parse(pv_name)

        def cb(sub, response):
            try:
                value = float(response.data[0])
                point = (
                    Point("hestia")
                    .tag("area", area)
                    .tag("device", device)
                    .field(measurement, value)
                )
                write_api.write(bucket=INFLUX_BUCKET, record=point)
                print(f"[ca2influx] {pv_name} = {value}", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[ca2influx] callback error {pv_name}: {exc!r}", flush=True)

        return cb

    # caproto holds subscriptions AND monitor callbacks WEAKLY — anything we don't keep a
    # strong reference to is garbage-collected and silently stops delivering. Keep both.
    keepalive = []
    for pv in pvs:
        cb = make_cb(pv.name)
        sub = pv.subscribe()          # returns a Subscription; register via add_callback
        sub.add_callback(cb)
        keepalive.append((sub, cb))
    main._keepalive = keepalive  # extra strong ref, defensive

    print(f"[ca2influx] archiving {len(pvs)} PVs → {INFLUX_URL} bucket={INFLUX_BUCKET}")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
