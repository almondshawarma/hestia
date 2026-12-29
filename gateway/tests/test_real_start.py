"""One tap to a print that ends, through everything but the printer itself: the gateway, Channel Access
and the printer IOC's real loop and driver code, against ioc/tests/standin_printer.py.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

import pytest

pytest.importorskip("PIL")
pytest.importorskip("pycentauri")

import gateway  # noqa: E402
import prints  # noqa: E402
import slicing  # noqa: E402
from conftest import REPO, SECRETS, start_server, wait_connected  # noqa: E402
from test_print import DEV, approve, cam, say_ended, tap_stop, waiting  # noqa: E402, F401

PORT = 5185         # not one of conftest's: the sim printer there serves the same names


@pytest.fixture
def real(tmp_path, policy_file, cam, monkeypatch):  # noqa: F811
    """(gateway, port, desk, what the stand-in printer was asked)"""
    log, spool = tmp_path / "asked.jsonl", tmp_path / "spool"
    spool.mkdir()
    env = {**os.environ, "EPICS_CA_SERVER_PORT": str(PORT), "PYTHONUNBUFFERED": "1",
           "HESTIA_PRINTER_ACCESS_CODE": "x", "HESTIA_PRINTER_STOP": "1", "HESTIA_PRINTER_START": "1",
           "HESTIA_PRINTER_DELETE": "1",
           "HESTIA_PRINTER_CONTROL": "", "HESTIA_PRINTER_LIGHT": "", "HESTIA_PRINT_SPOOL": str(spool)}
    ioc = subprocess.Popen([sys.executable, str(REPO / "ioc" / "tests" / "standin_printer.py"), str(log)],
                           env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    monkeypatch.setenv("EPICS_CA_ADDR_LIST", f"127.0.0.1:{PORT}")
    try:
        gw = gateway.Gateway(policy_path=policy_file, db_path=tmp_path / "log.db", secrets=SECRETS,
                             names=[n for n in gateway.pv_names() if n.startswith(DEV)], rate_limit=10_000,
                             cameras_cfg={DEV: cam.url}, shot_limit=1000, poll_s=0.5).start()
        wait_connected(gw, [f"{DEV}:STAT", f"{DEV}:START:VAL", f"{DEV}:STOP:VAL", f"{DEV}:TRAY1:STAT"])
        gw.prints = d = prints.PrintDesk(gw, spool=spool, slicer=slicing.SimSlicer(), start_timeout_s=5,
                                         stop_timeout_s=15, stop_settle_s=0.5)
        deadline = time.time() + 20
        while (d.not_ready() or d.trays() is None) and time.time() < deadline:
            time.sleep(0.2)
        yield gw, start_server(gw), d, lambda: [json.loads(x) for x in log.read_text().splitlines()]
    finally:
        ioc.terminate()
        ioc.wait(timeout=10)


@pytest.mark.devices
def test_a_tap_becomes_a_print_and_a_stop_ends_it(real):
    gw, port, d, asked = real
    job, answer = waiting(port, "rami"), []
    tap = threading.Thread(target=lambda: answer.append(approve(port, "dev", job)))
    tap.start()

    time.sleep(1.5)                                     # the upload takes 3 s here: the rest carries on
    began = time.monotonic()
    assert d._read("STAT") == "idle" and d.job(job)["state"] == "starting"
    gw.chans[f"{DEV}:STOP:VAL"].write(["task-9"], wait=True, timeout=5)
    assert d._read("STOP:MSG") == "that print isn't running" and time.monotonic() - began < 1
    assert not any(what.startswith("method") for what, _ in asked())

    tap.join(timeout=60)
    code, r = answer[0]
    assert code == 200 and r["verdict"] == "confirmed" and r["task_id"] == "task-1", r
    name = d._read("JOB")
    assert name == f"hestia-{job}-cable-clip-for-the-desk-lamp.gcode"
    (starts,) = [detail for what, detail in asked() if what == "method 1020"]
    assert starts["filename"] == name and starts["config"]["slot_map"][0]["tray_id"] == 0        # tray 1
    order = [what for what, _ in asked()]
    assert order.count("light") >= 2 and max(i for i, w in enumerate(order) if w == "light") < order.index("method 1020")

    r = tap_stop(port, "cora", "task-1")[1]
    assert r["verdict"] == "confirmed", r
    assert say_ended(port, name, "stopped")[1]["requester"] == "rami"
    assert (d.job(job)["state"], d.job(job)["reason"]) == ("stopped", "stopped by cora")

    deadline = time.time() + 30                         # and then its file goes (P20)
    while not (gone := [detail for what, detail in asked() if what == "method 1047"]) and time.time() < deadline:
        time.sleep(0.2)
    assert [g["file_path"] for g in gone] == [[name]]
