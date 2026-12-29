"""The Tuya fan driver keeps one connection open, and leaves a locked-up fan alone.

Against a stand-in fan (standin_fan.py) that speaks the real protocol and locks up after too many
handshakes, as the one in room B does. Nothing here touches the house.

    python -m pytest ioc
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

pytest.importorskip("tinytuya")

import fan_ioc  # noqa: E402
from drivers.fan.base import FanState  # noqa: E402
from drivers.fan.sim import SimFan  # noqa: E402
from drivers.fan.tuya import FanError, TuyaFan  # noqa: E402
from drivers.specs import parse_specs  # noqa: E402
from standin_fan import DEV_ID, KEY, StandinFan  # noqa: E402


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def fan():
    f = StandinFan()
    yield f
    f.close()


def driver(fan, clock=None, key=KEY) -> TuyaFan:
    return TuyaFan("127.0.0.1", {"HESTIA_TUYA_ID_T": DEV_ID, "HESTIA_TUYA_KEY_T": key}, "T",
                   port=fan.port, clock=clock or Clock())


def poll(d, clock, seconds, every=5) -> list[FanState]:
    out = []
    for _ in range(int(seconds / every)):
        clock.now += every
        out.append(d.read_state())
    return out


# --- the fault itself
@pytest.mark.parametrize("encrypts_empty", [False, True])
def test_an_hour_of_polls_and_commands_is_one_handshake(fan, encrypts_empty):
    fan.encrypts_empty = encrypts_empty
    fan.lock_after = 20
    clock = Clock()
    d = driver(fan, clock)
    d.connect()
    assert all(s.reachable for s in poll(d, clock, 1800))
    d.set_power(True)
    d.set_speed(4)
    assert all((s.on, s.speed) == (True, 4) for s in poll(d, clock, 1800))
    assert fan.handshakes == 1 and not fan.locked
    assert fan.commands == [{"1": True}, {"3": 4}]       # each sent once


def test_a_locked_fan_is_left_alone_and_the_reason_says_what_to_do(fan):
    fan.locked = True
    clock = Clock()
    d = driver(fan, clock)
    states = poll(d, clock, 3600)
    assert not any(s.reachable for s in states)
    assert fan.knocks <= 15                      # it was 720 an hour
    assert len({s.extra["error"] for s in states}) == 1     # one reason, so the IOC logs it once
    assert "unplug it" in states[0].extra["error"]


def test_it_comes_back_by_itself_after_being_unplugged(fan):
    fan.locked = True
    clock = Clock()
    d = driver(fan, clock)
    poll(d, clock, 3600)
    fan.power_cycle()
    assert poll(d, clock, 305)[-1].reachable     # the longest wait is 5 min


def test_a_command_tries_sooner_than_the_poll_but_not_every_time(fan):
    fan.locked = True
    clock = Clock()
    d = driver(fan, clock)
    poll(d, clock, 1800)
    fan.power_cycle()
    clock.now += 11
    d.set_power(True)                            # didn't wait for the poll's 5 min
    assert fan.dps["1"] is True
    fan.drop()
    fan.locked = True
    before = fan.knocks
    for _ in range(20):                          # someone hammers the button for 10 s
        clock.now += 0.5
        with pytest.raises(FanError, match="unplug it"):
            d.set_power(False)
    assert fan.knocks - before <= 2


# --- what an open connection brings with it
def test_changes_at_the_fan_show_up_and_never_an_old_answer(fan):
    d = driver(fan)
    d.connect()
    for speed in (5, 2, 4, 1, 3):
        fan.press(d3=speed, d1=True)
        time.sleep(0.02)
        assert d.read_state().speed == speed


def test_a_late_push_is_not_taken_for_the_answer(fan):
    d = driver(fan)
    d.connect()
    fan.dps["3"] = 4
    fan.push_before_answer = {"3": 2}            # an older change, still on its way
    s = d.read_state()
    assert (s.speed, s.mode, s.timer_h) == (4, "normal", 0)


def test_a_command_right_after_the_fan_hung_up_is_not_lost(fan):
    d = driver(fan)
    d.connect()
    fan.drop()
    time.sleep(0.05)
    d.set_speed(5)
    assert fan.commands == [{"3": 5}]            # it arrived, and only once
    assert fan.handshakes == 2


def test_a_command_the_fan_hangs_up_on_is_sent_once_more_and_no_further(fan):
    d = driver(fan)
    d.connect()
    fan.hangs_up_on = 1
    d.set_speed(5)
    assert fan.commands == [{"3": 5}] and fan.handshakes == 2
    fan.hangs_up_on = 9
    with pytest.raises(FanError):
        d.set_speed(2)
    assert fan.handshakes == 3


def test_only_the_driver_opens_connections(fan):
    """tinytuya reconnects by itself unless told not to, and those handshakes would go uncounted."""
    clock = Clock()
    d = driver(fan, clock)
    d.connect()
    fan.resets_mid_answer = True
    assert not d.read_state().reachable          # too soon after the last connection to open another
    assert fan.handshakes == d.connections == 1
    clock.now += 31
    assert d.read_state().reachable and fan.handshakes == d.connections == 2


def test_a_fan_that_keeps_hanging_up_is_not_reopened_every_poll(fan):
    clock = Clock()
    d = driver(fan, clock)
    for _ in range(120):                         # 10 min; every connection dies at once
        clock.now += 5
        d.read_state()
        fan.drop()
        time.sleep(0.005)
    assert fan.handshakes <= 21                  # one per 30 s


def test_a_fan_that_goes_quiet_is_reported_and_recovers(fan):
    clock = Clock()
    d = driver(fan, clock)
    d.connect()
    clock.now += 60
    fan.answers = False
    assert not d.read_state().reachable
    fan.answers = True
    assert poll(d, clock, 120)[-1].reachable


def test_unplugged_and_wrong_key_give_their_own_reasons(fan):
    assert "key may have changed" in driver(fan, key="fedcba9876543210").read_state().extra["error"]
    fan.close()
    assert "not on the network" in driver(fan).read_state().extra["error"]


# --- the IOC
class Flaky(SimFan):
    """A sim fan whose link can be cut."""
    link = timer_works = True

    def read_state(self):
        return super().read_state() if self.link else FanState(extra={"error": "locked up"})

    def set_timer(self, hours):
        if not (self.link and self.timer_works):
            raise RuntimeError("locked up")
        super().set_timer(hours)


def group(d) -> fan_ioc.Fan:
    spec = parse_specs("RMB:FAN1=sim")[0]
    return fan_ioc.Fan(prefix=spec.prefix, spec=spec, driver=d, control=True)


def test_the_log_says_why_it_went_and_when_it_came_back_once_each(capsys):
    d = Flaky()
    g = group(d)

    async def run():
        for link in (True, True, False, False, False, True, True):
            d.link = link
            await g.refresh(sim=False)
    asyncio.run(run())
    lines = capsys.readouterr().out.splitlines()
    assert [ln.split("] ")[1] for ln in lines] == ["offline: locked up", "back after 0 min"]


def test_an_on_whose_timer_failed_gets_its_timer_later(monkeypatch):
    """Safe state (D9): a fan Hestia turned on must end up with its own off timer running."""
    monkeypatch.setattr(fan_ioc, "POLL_S", 0.02)
    monkeypatch.setattr(fan_ioc, "SETTLE_S", (0.01,))
    d = Flaky()
    g = group(d)

    async def run():
        task = asyncio.ensure_future(g.loop(False))
        await asyncio.sleep(0.05)
        d.timer_works = False                    # the link dies between "on" and the timer
        await g.pwr_val.write(1)
        assert d.s.on and not d.s.timer_h and g.owes_timer
        d.timer_works = True
        await asyncio.sleep(0.3)
        assert d.s.timer_h == 6 and not g.owes_timer
        d.s.timer_h = 0                          # cancelled at the fan: that person's choice stands
        await asyncio.sleep(0.2)
        assert d.s.timer_h == 0
        task.cancel()
    asyncio.run(run())
