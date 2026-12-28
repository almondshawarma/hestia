"""A puck reading is only good while the puck keeps sending it; otherwise its PV is INVALID.

    python -m pytest ioc

The messages are the shapes the real broker sends: a live reading has retain=0, the copy the broker
stored has retain=1, and `status` is the puck's birth message and last will.
"""
from __future__ import annotations

import asyncio
import math
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from caproto import AlarmSeverity, AlarmStatus  # noqa: E402

import puck_ioc as p  # noqa: E402

GOOD, INVALID = AlarmSeverity.NO_ALARM, AlarmSeverity.INVALID_ALARM
LIVE = {"temp": "19.4", "rh": "40.8", "pres": "1010.1", "lux": "16.4", "sound": "0.32"}
SLOW = 30.0         # puck.yaml sends everything but sound this often


class House:
    """The IOC's readings, driven by hand-made messages and a clock the test moves."""

    def __init__(self, monkeypatch):
        self.t = 1000.0
        monkeypatch.setattr(p, "_now", lambda: self.t)
        self.routes, self.pvdb = p.build_pucks()

    def pv(self, name):
        return self.pvdb[name]

    def send(self, topic, payload, retain=False):
        msg = SimpleNamespace(topic=topic, payload=payload.encode(), retain=retain)
        asyncio.run(p.handle(msg, self.routes))

    def reading(self, name, payload, area="RMB", retain=False):
        self.send(f"hestia/{area}/puck1/sensor/{name}/state", payload, retain)

    def all_live(self, area="RMB", but=()):
        for name, payload in LIVE.items():
            if name not in but:
                self.reading(name, payload, area)

    def wait(self, seconds):
        self.t += seconds
        asyncio.run(p.check_stale(self.routes))


@pytest.fixture
def house(monkeypatch):
    return House(monkeypatch)


def readings(area):
    return [f"HES:{area}:{s}" for s in ("BME1:TEMP", "BME1:RH", "BME1:PRES", "LUX1:LUX", "MIC1:LVL")]


def test_nothing_is_good_before_its_first_reading(house):
    for name in readings("RMB") + readings("LR"):
        assert house.pv(name).severity == INVALID
        assert house.pv(name).alarm.status == AlarmStatus.UDF


def test_a_live_reading_is_good(house):
    house.all_live()
    assert [house.pv(n).severity for n in readings("RMB")] == [GOOD] * 5
    assert house.pv("HES:RMB:BME1:TEMP").value == 19.4


def test_a_sensor_that_stops_goes_invalid_alone(house):
    """The light sensor dies, the puck lives: the case that went unseen for months."""
    house.all_live()
    lux = house.pv("HES:RMB:LUX1:LUX")
    seen_at = lux.timestamp
    while house.t < 1000.0 + 2 * p.STALE_S["lux"]:
        house.wait(SLOW / 2)
        house.all_live(but=("lux",))
    assert (lux.severity, lux.alarm.status) == (INVALID, AlarmStatus.TIMEOUT)
    assert (lux.value, lux.timestamp) == (16.4, seen_at)        # the last one, and when it was
    assert [house.pv(n).severity for n in readings("RMB") if "LUX" not in n] == [GOOD] * 4


@pytest.mark.parametrize("name,pv", [("temp", "BME1:TEMP"), ("lux", "LUX1:LUX"), ("sound", "MIC1:LVL")])
def test_the_limit_from_both_sides(house, name, pv):
    house.all_live()
    house.wait(p.STALE_S[name] - 0.1)
    assert house.pv(f"HES:RMB:{pv}").severity == GOOD
    house.wait(0.2)
    assert house.pv(f"HES:RMB:{pv}").severity == INVALID


def test_two_missed_messages_are_not_a_dead_sensor(house):
    house.all_live()
    house.wait(3 * SLOW)                    # the readings at 30 and 60 s were lost; 90 s is just due
    assert house.pv("HES:RMB:BME1:TEMP").severity == GOOD


def test_every_sensor_has_a_limit():
    assert set(p.STALE_S) == set(p.SENSOR_MAP)


def test_a_puck_that_drops_off_takes_all_its_readings_with_it(house):
    house.all_live("RMB")
    house.all_live("LR")
    house.send("hestia/RMB/puck1/status", "offline")
    for name in readings("RMB"):
        assert (house.pv(name).severity, house.pv(name).alarm.status) == (INVALID, AlarmStatus.COMM)
    assert [house.pv(n).severity for n in readings("LR")] == [GOOD] * 5


def test_online_alone_proves_no_reading(house):
    """LR's status is a retained "online" while its light sensor is in a drawer."""
    house.send("hestia/LR/puck1/status", "online", retain=True)
    assert [house.pv(n).severity for n in readings("LR")] == [INVALID] * 5


def test_a_stored_reading_is_shown_but_not_good(house):
    """What the broker really holds for LR (2026-12-28), from a sensor removed in September."""
    house.reading("lux", "37.5", area="LR", retain=True)
    lux = house.pv("HES:LR:LUX1:LUX")
    assert (lux.value, lux.severity) == (37.5, INVALID)


def test_a_stored_reading_does_not_touch_a_good_one(house):
    """After an IOC reconnect the broker resends its copy, which is no newer than what we have."""
    house.all_live()
    house.wait(60)
    house.reading("temp", "5.0", retain=True)
    temp = house.pv("HES:RMB:BME1:TEMP")
    assert (temp.value, temp.severity) == (19.4, GOOD)
    house.wait(p.STALE_S["temp"] - 59)      # nor does it count as hearing from the sensor
    assert temp.severity == INVALID


@pytest.mark.parametrize("payload", ["nan", "None", "", "inf"])
def test_a_reading_that_is_not_a_number_is_a_fault(house, payload):
    """ESPHome publishes nan when a sensor doesn't answer."""
    house.all_live()
    house.reading("temp", payload)
    temp = house.pv("HES:RMB:BME1:TEMP")
    assert (temp.severity, temp.alarm.status) == (INVALID, AlarmStatus.READ)
    assert temp.value == 19.4 and math.isfinite(temp.value)
    assert house.pv("HES:RMB:BME1:RH").severity == GOOD


@pytest.mark.parametrize("how", ["stale", "offline", "nan"])
def test_the_next_live_reading_brings_it_back(house, how):
    house.all_live()
    if how == "stale":
        house.wait(10 * SLOW)
    elif how == "offline":
        house.send("hestia/RMB/puck1/status", "offline")
    else:
        house.reading("temp", "nan")
    temp = house.pv("HES:RMB:BME1:TEMP")
    assert temp.severity == INVALID
    house.reading("temp", "20.1")
    assert (temp.value, temp.severity, temp.alarm.status) == (20.1, GOOD, AlarmStatus.NO_ALARM)


def test_the_screen_readback_still_works(house):
    house.send("hestia/LR/puck1/msg/state", "hello")
    assert house.pv("HES:LR:LCD1:STAT").value == "hello"


@pytest.mark.parametrize("topic", [
    "hestia/KI/puck1/sensor/temp/state", "hestia/RMB/puck1/sensor/co2/state",
    "hestia/KI/puck1/status", "hestia/RMB/puck1/debug", "hestia/RMB", "hestia/switch/x/y/z/state",
])
def test_messages_for_nobody_here_are_ignored(house, topic):
    house.send(topic, "offline")
    house.send(topic, "1.0")


def test_one_bad_check_does_not_end_the_watch(house, monkeypatch):
    """If the watch died, every reading would look good forever again."""
    calls = []

    async def flaky(_routes):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")

    monkeypatch.setattr(p, "check_stale", flaky)
    monkeypatch.setattr(p, "CHECK_S", 0.001)

    async def run():
        task = asyncio.create_task(p.stale_loop(house.routes))
        await asyncio.sleep(0.2)
        assert not task.done()
        task.cancel()

    asyncio.run(run())
    assert len(calls) > 1
