"""Dimmable lights, fans and the printer's light (docs/design/devices-and-scenes.md): values the gateway refuses before
any device is involved (offline), and readback against the sim IOCs (live, marked `devices`):
D1, D3, D9."""
import time

import pytest

import access
from conftest import as_

PRINTER = "HES:LR:PRINT1"
LIGHT, FAN = "HES:RMB:GLOBE1", "HES:RMB:FAN1"


@pytest.mark.parametrize("pv,value", [
    (f"{LIGHT}:BRT:VAL", 0), (f"{LIGHT}:BRT:VAL", 101), (f"{LIGHT}:PWR:VAL", 2),
    (f"{FAN}:SPD:VAL", 0), (f"{FAN}:SPD:VAL", 6), (f"{FAN}:OSC:VAL", 3),
    (f"{FAN}:MODE:VAL", "turbo"), (f"{FAN}:MODE:VAL", 1),
    (f"{FAN}:TMR:VAL", 13), (f"{PRINTER}:LIGHT:VAL", 2), (f"{PRINTER}:LIGHT:VAL", "on"),
])
def test_bad_values_refused(offline, pv, value):
    gw, port = offline
    code, body = as_(port, "olive").write(pv, value)
    assert code == 400 and body["verdict"] == "refused", body


def test_timer_cancel_is_refused_with_the_reason(offline):
    """D9: a remote write never cancels the fan's own off timer."""
    gw, port = offline
    code, body = as_(port, "olive").write(f"{FAN}:TMR:VAL", 0)
    assert code == 400 and "fan's button" in body["error"], body


def test_mode_is_case_insensitive_and_sent_lowercase():
    assert access.coerce(f"{FAN}:MODE:VAL", "Sleep") == ["sleep"]


# --- live: the sim IOCs ------------------------------------------------------------------------
@pytest.mark.devices
def test_light_power_and_brightness_confirmed_within_2s(live):
    """D1, D3 on the sims: 10 writes each, all confirmed by the readback in under 2 s."""
    gw, port = live
    olive = as_(port, "olive")
    for i in range(10):
        for pv, v in ((f"{LIGHT}:PWR:VAL", i % 2), (f"{LIGHT}:BRT:VAL", 10 + 9 * i)):
            t0 = time.monotonic()
            code, body = olive.write(pv, v)
            took = time.monotonic() - t0
            assert body["verdict"] == "confirmed" and body["rbv"] == v, body
            assert took < 2.0, (pv, took)


@pytest.mark.devices
def test_printer_light_follows_and_is_paced(live):
    """The one thing on the printer anyone may switch. Confirmed by what the printer reports, and
    two in a row are 2 s apart: quick requests put the real one in a cooldown (P13)."""
    gw, port = live
    t0 = time.monotonic()
    for v in (0, 1):
        code, body = as_(port, "rami").write(f"{PRINTER}:LIGHT:VAL", v)
        assert body["verdict"] == "confirmed" and body["rbv"] == v, body
    assert time.monotonic() - t0 >= 2.0


@pytest.mark.devices
def test_fan_controls_confirmed_within_2s(live):
    gw, port = live
    olive = as_(port, "olive")
    for pv, v in ((f"{FAN}:PWR:VAL", 1), (f"{FAN}:SPD:VAL", 3), (f"{FAN}:OSC:VAL", 1),
                  (f"{FAN}:MODE:VAL", "sleep"), (f"{FAN}:TMR:VAL", 4), (f"{FAN}:PWR:VAL", 0)):
        t0 = time.monotonic()
        code, body = olive.write(pv, v)
        assert body["verdict"] == "confirmed" and str(body["rbv"]) == str(v), body
        assert time.monotonic() - t0 < 2.0, pv


@pytest.mark.devices
def test_remote_on_starts_the_fans_own_timer(live):
    """D9: after a remote "on" with no timer running, the fan's own timer is set: the 8 h default,
    capped at this fan's longest timer (6 h on the 5M-F, which the sim mirrors)."""
    gw, port = live
    olive = as_(port, "olive")
    assert olive.write(f"{FAN}:PWR:VAL", 0)[1]["verdict"] == "confirmed"    # off clears it (sim)
    assert olive.write(f"{FAN}:PWR:VAL", 1)[1]["verdict"] == "confirmed"
    end = time.monotonic() + 3
    while time.monotonic() < end:
        tmr = gw._read_now(f"{FAN}:TMR:RBV")[0]
        if tmr:
            break
        time.sleep(0.1)
    assert tmr == 6, tmr
    olive.write(f"{FAN}:PWR:VAL", 0)
