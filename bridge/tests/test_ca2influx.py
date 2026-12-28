"""The historian's PV selection: discovered from the IOCs, measurements only, nothing lost.

    python -m pytest bridge
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

# The IOCs' catalog settings, forced (not defaulted) so a contributor's own env can't change it.
os.environ["HESTIA_PRINTER_AREA"] = "LR"
os.environ["HESTIA_LIGHTS"] = "RMB:GLOBE1=sim"
os.environ["HESTIA_FANS"] = "RMB:FAN1=sim"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from caproto import AlarmSeverity, ChannelType  # noqa: E402

import ca2influx  # noqa: E402

# What the hand-kept list archived until 2026-12-06. Grafana's panels are built on these, so every
# one must still be archived, under the same tags and field (history stays continuous).
BEFORE = [
    "HES:LR:BME1:TEMP", "HES:LR:BME1:RH", "HES:LR:BME1:PRES", "HES:LR:LUX1:LUX", "HES:LR:MIC1:LVL",
    "HES:RMB:BME1:TEMP", "HES:RMB:BME1:RH", "HES:RMB:BME1:PRES", "HES:RMB:LUX1:LUX", "HES:RMB:MIC1:LVL",
    "HES:LR:PRINT1:NOZ:RBV", "HES:LR:PRINT1:NOZ:TGT", "HES:LR:PRINT1:BED:RBV", "HES:LR:PRINT1:BED:TGT",
    "HES:LR:PRINT1:CHAMT", "HES:LR:PRINT1:PROG", "HES:LR:PRINT1:LAYER", "HES:LR:PRINT1:LAYERS",
    "HES:LR:PRINT1:ETA", "HES:LR:PRINT1:FAN", "HES:LR:PRINT1:ALM",
]


@pytest.fixture(scope="module")
def pvs() -> list[str]:
    return ca2influx.pv_list()


def test_everything_archived_before_still_is(pvs):
    assert set(BEFORE) <= set(pvs), sorted(set(BEFORE) - set(pvs))
    assert ca2influx._parse("HES:LR:PRINT1:NOZ:RBV") == ("noz_rbv", "LR", "PRINT1")   # same field


def test_every_ioc_contributes_without_a_list(pvs):
    """The devices the old list missed are archived now, with no edit here for any of them."""
    for pv in ("HES:LR:SW:LIGHT:RBV", "HES:LR:TV1:VOL:RBV", "HES:RMB:GLOBE1:BRT:RBV",
               "HES:RMB:FAN1:SPD:RBV", "HES:RMB:FAN1:TEMP"):
        assert pv in pvs, pv


def test_setpoints_commands_constants_and_text_are_not(pvs):
    for pv in pvs:
        assert not pv.endswith((":VAL", ":STEP", ":MAX", ":MSG")), pv
    assert not ca2influx.archivable("HES:RMB:FAN1:TMR:MAX")
    assert ca2influx.archivable("HES:RMB:FAN1:TMR:RBV")


@pytest.mark.parametrize("data_type,data,want", [
    (ChannelType.TIME_DOUBLE, [21.5], 21.5),
    (ChannelType.TIME_LONG, [3], 3.0),
    (ChannelType.TIME_ENUM, [1], 1.0),                  # an enum's index is a number
    (ChannelType.TIME_STRING, [b"1"], None),            # text, even when it looks like a number
    (ChannelType.TIME_CHAR, [72, 105], None),
    (None, [b"sleep"], None),                           # no type given: decided by the value
    (None, [], None),
])
def test_numbers_are_archived_and_text_is_not(data_type, data, want):
    assert ca2influx.numeric(SimpleNamespace(data_type=data_type, data=data)) == want


@pytest.mark.parametrize("severity,want", [
    (AlarmSeverity.NO_ALARM, True),
    (AlarmSeverity.MINOR_ALARM, True),          # last-known: still what the device said
    (AlarmSeverity.MAJOR_ALARM, True),          # a real reading, past a limit
    (AlarmSeverity.INVALID_ALARM, False),       # a quiet device's last value, or a default
])
def test_a_value_from_a_quiet_device_is_not_archived(severity, want):
    update = SimpleNamespace(data=[37.5], metadata=SimpleNamespace(severity=severity))
    assert ca2influx.is_live(update) is want
