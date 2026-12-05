"""A4 read privacy and A7's per-person log view (R4, R9): every roommate x every other room."""
import time

import pytest

from conftest import ROOMMATES, as_

ROOMS = ("RMA", "RMB", "RMC", "RMD")


def _fill_cache(gw):
    for n in gw.names:
        gw.cache[n] = {"value": 0, "units": "", "severity": 0, "connected": True, "ts": time.time()}


def _areas(names):
    return {n.split(":")[1] for n in names}


@pytest.mark.parametrize("person,room", ROOMMATES.items())
def test_roommate_sees_shared_and_own_room_only(offline, person, room):
    gw, port = offline
    _fill_cache(gw)
    _, view = as_(port, person).get("/pvs")
    areas = _areas(view["pvs"]) | _areas(view["writable"])
    assert room in areas and "LR" in areas
    for other in ROOMS:
        if other != room:
            assert other not in areas, f"{person} can see {other}"


def test_owner_sees_every_room(offline):
    gw, port = offline
    _fill_cache(gw)
    _, view = as_(port, "olive").get("/pvs")
    assert set(ROOMS) <= _areas(view["pvs"])


def test_unknown_sees_no_room(offline):
    gw, port = offline
    _fill_cache(gw)
    _, view = as_(port, "unknown").get("/pvs")
    assert not set(ROOMS) & _areas(view["pvs"])


def test_names_filter_cant_widen_the_view(offline):
    gw, port = offline
    _fill_cache(gw)
    _, view = as_(port, "rami").get("/pvs?names=HES:RMB:MIC1:LVL,HES:RMA:MIC1:LVL")
    assert list(view["pvs"]) == ["HES:RMA:MIC1:LVL"]


@pytest.mark.parametrize("person,room", ROOMMATES.items())
def test_log_never_shows_another_roommates_room(offline, person, room):
    gw, port = offline
    # every person writes in every room and in a shared area (most are refused: still logged)
    for who in ("olive", *ROOMMATES):
        for r in ROOMS:
            as_(port, who).write(f"HES:{r}:SW:LIGHT:VAL", 1)
        as_(port, who).write("HES:LR:SW:LIGHT:VAL", 1)
    _, log = as_(port, person).get("/log?limit=1000")
    entries = log["entries"]
    for e in entries:
        area = e["pv"].split(":")[1]
        assert e["person"] == person or area in (room, "LR"), e
        if area not in (room, "LR"):
            assert e["verdict"] == "refused"     # only their own refused attempts elsewhere
    # they do see what others did in their room and in shared areas (rule in "Decisions")
    assert any(e["person"] == "olive" and e["pv"].startswith(f"HES:{room}:") for e in entries)
    assert any(e["person"] != person and e["pv"].startswith("HES:LR:") for e in entries)


def test_owner_log_shows_everything(offline):
    gw, port = offline
    for who in ROOMMATES:
        as_(port, who).write(f"HES:{ROOMMATES[who]}:SW:LIGHT:VAL", 1)
    _, log = as_(port, "olive").get("/log")
    assert {e["person"] for e in log["entries"]} >= set(ROOMMATES)
