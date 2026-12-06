"""Scenes and schedules (docs/design/devices-and-scenes.md): D6 per-step verdicts, D7 no widening of
access, D8 the schedule clock. Offline unless marked `devices`."""
import sys
import time
from datetime import date, datetime, timedelta, timezone

import pytest
import yaml

import scenes
from conftest import REPO, as_, catalog

sys.path.insert(0, str(REPO / "scenes"))
import scheduler  # noqa: E402

FILE = """
scenes:
  movie:
    title: Movie night
    steps:
      - {pv: HES:LR:SW:LIGHT:VAL, value: 0}
      - {pv: HES:LR:TV1:PWR:VAL, value: 1}
      - {wait: 0.5}
      - {pv: HES:LR:TV1:APP:VAL, value: Netflix}
  bedtime:
    steps:
      - {pv: HES:RMB:GLOBE1:BRT:VAL, value: 20}
      - {pv: HES:RMB:GLOBE1:PWR:VAL, value: 1}
      - {pv: HES:RMB:FAN1:PWR:VAL, value: 1}
      - {pv: HES:RMB:FAN1:SPD:VAL, value: 2}
  sneaky:
    steps:
      - {pv: HES:LR:SW:LIGHT:VAL, value: 1}
      - {pv: HES:RMA:SW:LIGHT:VAL, value: 1}
schedules:
  - {scene: bedtime, at: "23:30", days: weekdays, as: olive}
"""


@pytest.fixture
def with_scenes(offline, tmp_path):
    gw, port = offline
    path = tmp_path / "scenes.yaml"
    path.write_text(FILE, encoding="utf-8")
    gw.scenes = scenes.SceneBook(path, gw.catalog)
    return gw, port, path


# --- the file ---------------------------------------------------------------------------------
def test_example_file_is_valid():
    """The committed example parses against the real IOC catalog, scenes and schedules both."""
    cfg = yaml.safe_load((REPO / "scenes" / "scenes.example.yaml").read_text(encoding="utf-8"))
    assert set(scenes.parse(cfg, set(catalog()))) >= {"movie", "bedtime"}
    assert scheduler.parse(cfg)


@pytest.mark.parametrize("bad,msg", [
    ("scenes: {Movie: {steps: [{pv: HES:LR:SW:LIGHT:VAL, value: 1}]}}", "names are lowercase"),
    ("scenes: {m: {steps: []}}", "non-empty"),
    ("scenes: {m: {steps: [{pv: HES:LR:BME1:TEMP, value: 1}]}}", "not a writable PV"),
    ("scenes: {m: {steps: [{pv: HES:LR:SW:NOPE:VAL, value: 1}]}}", "not served"),
    ("scenes: {m: {steps: [{pv: HES:LR:SW:LIGHT:VAL, value: 7}]}}", "bad value"),
    ("scenes: {m: {steps: [{wait: 99}]}}", "wait is seconds"),
    ("scenes: {m: {steps: [{wait: 1}]}}", "no writes"),
    ("scenes: {m: {steps: [{pv: HES:LR:SW:LIGHT:VAL, value: 1}, {wait: 30}, {wait: 30}, {wait: 1}]}}",
     "waits add up"),
    ("scenes: {m: {step: []}}", "expected {title?, steps}"),
    ("scene: {}", "unknown top-level"),
])
def test_bad_files_are_named(bad, msg):
    with pytest.raises(scenes.SceneError, match=msg.replace("?", r"\?").replace("{", r"\{")):
        scenes.parse(yaml.safe_load(bad), set(catalog()))


def test_batches_split_at_waits():
    sc = scenes.parse(yaml.safe_load(FILE))["movie"]
    got = [([s.pv for s in steps], w) for steps, w in scenes.batches(sc)]
    assert got == [(["HES:LR:SW:LIGHT:VAL", "HES:LR:TV1:PWR:VAL"], 0.5), (["HES:LR:TV1:APP:VAL"], 0.0)]


def test_steps_in_a_batch_run_together():
    """Three 0.3 s writes in one batch take ~0.3 s, not 0.9 s (D6: a scene is as slow as its
    slowest device)."""
    sc = scenes.parse(yaml.safe_load(FILE))["bedtime"]

    def slow(step):
        time.sleep(0.3)
        return {"verdict": "confirmed"}
    t0 = time.monotonic()
    answers = scenes.run(sc, slow)
    assert len(answers) == 4 and time.monotonic() - t0 < 0.6


@pytest.mark.parametrize("verdicts,want", [
    (["confirmed", "sent"], "ok"), (["confirmed", "unconfirmed"], "partial"),
    (["error", "refused"], "failed"),
])
def test_outcome(verdicts, want):
    assert scenes.outcome([{"verdict": v} for v in verdicts]) == want


# --- through the gateway (offline: an allowed step ends "device offline") ----------------------
def test_list_shows_only_scenes_a_person_can_see(with_scenes):
    gw, port, _ = with_scenes
    names = lambda who: {s["name"] for s in as_(port, who).get("/scenes")[1]["scenes"]}  # noqa: E731
    assert names("olive") == {"movie", "bedtime", "sneaky"}
    assert names("rami") == {"movie", "sneaky"}  # sneaky touches rami's own room A
    assert names("cora") == {"movie"}            # bedtime is room B's, sneaky room A's
    assert names("unknown") == {"movie"}


def test_a_scene_cant_widen_access(with_scenes):
    """D7: rami can see sneaky's LR step but not its RMA one, and nothing at all runs."""
    gw, port, _ = with_scenes
    before = gw.log.count()
    code, body = as_(port, "cora")._call("POST", "/scene", {"name": "sneaky"})
    assert code == 404 and body["verdict"] == "refused", body
    assert gw.log.count() == before


def test_every_step_is_an_answer_and_failures_are_named(with_scenes):
    """D6: offline, every step ends `device offline`, the scene is `failed`, and each is named."""
    gw, port, _ = with_scenes
    code, body = as_(port, "olive", "bot")._call("POST", "/scene", {"name": "movie"})
    assert code == 200 and body["verdict"] == "failed", body
    assert [s["pv"] for s in body["steps"]] == ["HES:LR:SW:LIGHT:VAL", "HES:LR:TV1:PWR:VAL",
                                                "HES:LR:TV1:APP:VAL"]
    assert "HES:LR:TV1:APP:VAL" in body["error"]


def test_scene_steps_are_logged_as_the_person_via_the_scene(with_scenes):
    gw, port, _ = with_scenes
    as_(port, "rami", "bot")._call("POST", "/scene", {"name": "movie"})
    entries = gw.log.entries(gw.person("bot", "200"), 10)
    assert {e["frontend"] for e in entries[:3]} == {"bot:scene:movie"}
    assert {e["person"] for e in entries[:3]} == {"rami"}


def test_a_bad_file_refuses_scenes_but_not_writes(with_scenes):
    gw, port, path = with_scenes
    time.sleep(0.05)
    path.write_text("scenes: {m: {steps: []}}", encoding="utf-8")
    code, body = as_(port, "olive")._call("POST", "/scene", {"name": "movie"})
    assert code == 503 and "scenes unavailable" in body["error"], body
    code, body = as_(port, "olive").write("HES:LR:SW:LIGHT:VAL", 1)
    assert body["error"] == "device offline"          # the ordinary write path is untouched


def test_scheduler_identity_runs_as_the_named_person(offline):
    gw, _ = offline
    assert gw.person("sched", "rami").name == "rami"
    assert gw.person("sched", "nobody").name == "unknown"
    assert gw.person("web", "rami").name == "unknown"   # a name means nothing to other front-ends


# --- D8: the schedule clock (a fake one) ------------------------------------------------------
TZ = timezone(timedelta(hours=-6))
WEEKNIGHT = scheduler.Schedule("bedtime", datetime(2026, 1, 1, 23, 30).time(), frozenset(range(5)), "olive")


def at(y, mo, d, h, mi, s=0):
    return datetime(2026 if y is None else y, mo, d, h, mi, s, tzinfo=TZ)


def test_runs_once_on_time():
    done: set = set()
    assert scheduler.due([WEEKNIGHT], at(None, 12, 7, 23, 29, 50), done) == []   # a Monday, early
    got = scheduler.due([WEEKNIGHT], at(None, 12, 7, 23, 30, 10), done)
    assert [(i, d, round(late)) for i, d, late in got] == [(0, date(2026, 12, 7), 10)]
    done.add(scheduler.key(WEEKNIGHT, date(2026, 12, 7)))
    assert scheduler.due([WEEKNIGHT], at(None, 12, 7, 23, 31), done) == []


def test_editing_the_file_never_reruns_a_scene():
    """Bedtime ran at 23:30; at 23:32 the file is edited and a new schedule goes in first. Bedtime
    must not run again (it's inside the grace window); the new one, also just due, must."""
    done = {scheduler.key(WEEKNIGHT, date(2026, 12, 7))}
    lamp = scheduler.Schedule("lamp-off", datetime(2026, 1, 1, 23, 31).time(), frozenset(range(7)), "olive")
    got = scheduler.due([lamp, WEEKNIGHT], at(None, 12, 7, 23, 32), done)
    would_run = [(i, d) for i, d, late in got if late <= scheduler.GRACE_S]   # yesterday's is skipped
    assert would_run == [(0, date(2026, 12, 7))]


def test_not_on_other_days():
    """Saturday 23:31: nothing due for Saturday. (Friday's run shows up a day late only if it
    never ran, and the loop then skips it as late.)"""
    got = scheduler.due([WEEKNIGHT], at(None, 12, 5, 23, 31), {scheduler.key(WEEKNIGHT, date(2026, 12, 4))})
    assert got == []


def test_a_late_run_is_reported_late_so_the_loop_skips_it():
    got = scheduler.due([WEEKNIGHT], at(None, 12, 8, 4, 0), set())                # Tuesday 04:00
    assert len(got) == 1 and got[0][1] == date(2026, 12, 7) and got[0][2] > scheduler.GRACE_S


def test_bad_schedules_are_named():
    for bad, msg in [("schedules: [{scene: x, at: '25:00', as: a}]", "HH:MM"),
                     ("schedules: [{scene: x, at: '07:00', as: a, days: [funday]}]", "days"),
                     ("schedules: [{scene: x, at: '07:00'}]", "expected")]:
        with pytest.raises(scheduler.ScheduleError, match=msg):
            scheduler.parse(yaml.safe_load(bad))


@pytest.mark.devices
def test_bedtime_on_the_sims_is_ok_within_5s(live, tmp_path):
    """D6 on the sims: a four-step scene with no waits, every step confirmed, in under 5 s."""
    gw, port = live
    path = tmp_path / "scenes.yaml"
    cfg = yaml.safe_load(FILE)                  # the real catalog has no room-A devices: no sneaky
    path.write_text(yaml.safe_dump({"scenes": {"bedtime": cfg["scenes"]["bedtime"]}}), encoding="utf-8")
    gw.scenes = scenes.SceneBook(path, gw.catalog)
    code, body = as_(port, "olive", "bot")._call("POST", "/scene", {"name": "bedtime"})
    assert body["verdict"] == "ok", body
    assert all(s["verdict"] == "confirmed" for s in body["steps"]), body
    assert body["elapsed_s"] < 5.0, body["elapsed_s"]
    as_(port, "olive").write("HES:RMB:FAN1:PWR:VAL", 0)
