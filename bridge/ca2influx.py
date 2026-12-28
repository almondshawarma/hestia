#!/usr/bin/env python3
"""ca2influx: camonitor Hestia PVs into an InfluxDB `hestia` bucket for Grafana.

Channel Access is the live truth; this is the history. Every update becomes a point tagged by area
and device, with the signal as the field: HES:RMB:FAN1:SPD:RBV -> area=RMB device=FAN1 spd_rbv.

WHICH PVs: discovered from the IOCs (each module's pv_table(), the same source of truth the gateway
uses), so a new device is archived with no edit here. Archived: readings and readbacks, the
measurements of the world. Not archived:
  * setpoints (:VAL) and commands (VOL:STEP): what someone ASKED for is in the gateway's changelog,
    with who asked; the readback is what happened
  * constants (:MAX) and display text (MSG)
  * any PV whose value isn't a number (STAT, DRV, MODE:RBV, the TV's APPS...): checked by type at
    runtime, so a new text PV can't break the archive. Influx/Grafana are for numbers.
  * any update that's INVALID: the device isn't answering, so a gap is the honest record

Env: HESTIA_INFLUX_URL, HESTIA_INFLUX_TOKEN, HESTIA_INFLUX_ORG (default helios),
     HESTIA_INFLUX_BUCKET (default hestia), EPICS_CA_ADDR_LIST (every IOC's host:port), and the IOCs'
     own catalog settings (HESTIA_PRINTER_AREA, HESTIA_LIGHTS, HESTIA_FANS) so the names match.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
from pathlib import Path

from caproto import AlarmSeverity, ChannelType
from caproto.threading.client import Context

# --- config ------------------------------------------------------------------
INFLUX_URL = os.environ.get("HESTIA_INFLUX_URL", "http://127.0.0.1:8086")
INFLUX_TOKEN = os.environ.get("HESTIA_INFLUX_TOKEN", "")
INFLUX_ORG = os.environ.get("HESTIA_INFLUX_ORG", "helios")
INFLUX_BUCKET = os.environ.get("HESTIA_INFLUX_BUCKET", "hestia")

# The IOC modules whose pv_table() lists what they serve. A new IOC: add its module here.
IOC_MODULES = ("puck_ioc", "printer_ioc", "switch_ioc", "tv_ioc", "light_ioc", "fan_ioc")
IOC_DIR = Path(__file__).resolve().parent.parent / "ioc"
NOT_ARCHIVED = re.compile(r":(VAL|STEP|MAX|MSG)$")     # setpoints, commands, constants, text
TEXT_TYPES = {ChannelType.STRING, ChannelType.TIME_STRING, ChannelType.CHAR, ChannelType.TIME_CHAR}


def numeric(response) -> float | None:
    """The update's value as a number, or None for text. By the CA type first, so a STRING PV that
    happens to read "1" is never archived; then by value, for anything the type didn't settle."""
    if getattr(response, "data_type", None) in TEXT_TYPES:
        return None
    try:
        return float(response.data[0])
    except (TypeError, ValueError, IndexError):
        return None


def is_live(response) -> bool:
    """INVALID means the device isn't answering, so this is only its last value or a default. In the
    archive it would look like a measurement made now."""
    return int(response.metadata.severity) < AlarmSeverity.INVALID_ALARM


def archivable(pv: str) -> bool:
    return pv.startswith("HES:") and not NOT_ARCHIVED.search(pv)


def pv_list() -> list[str]:
    """Every archivable PV the IOCs serve. An IOC module that won't import is reported and skipped
    (the rest still archive); none at all is an error, not a silent empty archive."""
    if str(IOC_DIR) not in sys.path:
        sys.path.insert(0, str(IOC_DIR))
    names: list[str] = []
    for mod in IOC_MODULES:
        try:
            names += __import__(mod).pv_table()
        except Exception as exc:  # noqa: BLE001
            print(f"[ca2influx] could not list PVs from {mod}: {exc!r}", flush=True)
    return sorted({n for n in names if archivable(n)})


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

    names = pv_list()
    if not names:
        raise SystemExit("[ca2influx] no PVs to archive: is ioc/ next to bridge/ in this image?")
    ctx = Context()
    exit_if_search_dies(ctx)
    pvs = ctx.get_pvs(*names)
    text_pvs: set[str] = set()

    def make_cb(pv_name: str):
        measurement, area, device = _parse(pv_name)

        def cb(sub, response):
            if pv_name in text_pvs:
                return
            value = numeric(response)
            if value is None:
                text_pvs.add(pv_name)          # STAT, DRV, MODE:RBV...: not a time series
                print(f"[ca2influx] {pv_name} isn't numeric; not archived", flush=True)
                return
            if not is_live(response):
                return
            try:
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
        sub = pv.subscribe(data_type="time")   # with severity (is_live); register via add_callback
        sub.add_callback(cb)
        keepalive.append((sub, cb))
    main._keepalive = keepalive  # extra strong ref, defensive

    print(f"[ca2influx] watching {len(pvs)} PVs (text ones drop out on their first update) "
          f"-> {INFLUX_URL} bucket={INFLUX_BUCKET}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
