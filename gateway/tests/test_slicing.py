"""The real slicer's two ends: the G-code check, and the folder shared with slicer/worker.py.

The worker runs here for real, with small Python scripts in place of OpenSCAD and the slicer. The
last test uses the real ones when HESTIA_SLICER_CMD, HESTIA_OPENSCAD_CMD and HESTIA_SLICER_PRESETS
say where they are (slicer/README.md); it skips otherwise."""
import json
import os
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "gateway"), str(REPO / "slicer")]
import gcode_check  # noqa: E402
import presets as builder  # noqa: E402
import slicing  # noqa: E402
import worker  # noqa: E402

PRESET = "pla-plus-0.20"
P = slicing.load_presets()[PRESET]


# --- the G-code check -------------------------------------------------------------------------------
def gcode(body="G1 X100 Y100 E1\nG1 X120 Y120 E1\n", heat="M140 S60\nM190 S60 A\nM104 S140\nM109 S220\n",
          end="M104 S0\nM140 S0\n", settings=None, notes=None):
    notes = {"estimated printing time (normal mode)": "1h 13m 37s", "total filament used [g]": "4.01",
             **(notes or {})}
    return ("; total layer number: 100\n" + ";TYPE:Custom\n" + heat + "G1 X82 Y-1.2 E5 ; purge\n"
            "G1 Z0.2\n;TYPE:Outer wall\n" + body + ";TYPE:Custom\n" + end
            + "".join(f"; {k} = {v}\n" for k, v in notes.items()) + "; CONFIG_BLOCK_START\n"
            + "".join(f"; {k} = {v}\n" for k, v in {**P.expect, **(settings or {})}.items())
            + "; CONFIG_BLOCK_END\n").encode()


def check(text):
    return gcode_check.check(text, nozzle=P.nozzle, bed=P.bed, expect=P.expect)


def test_good_gcode_gives_its_own_facts():
    f = check(gcode())
    assert (f.seconds, f.grams, f.layers, f.nozzle, f.bed) == (4417, 4.01, 100, 220, 60)
    assert f.size_mm == (20.0, 20.0, 0.0)               # the purge line in front of the bed isn't the part


@pytest.mark.parametrize("change,why", [
    ({"heat": "M140 S35\nM109 S220\n"}, "bed at 35"),                   # what the slicer really did
    ({"heat": "M140 S60\nM109 S200\n"}, "nozzle at 200"),               # and this
    ({"heat": "M140 S60\nM109 S300\nM109 S220\n"}, "300"),              # hot for a moment is still hot
    ({"end": "M104 S290\n"}, "290"),
    ({"heat": "M190 S60\nM6211 A1 L200 T0 Q290 R220 S220\n"}, "290"),   # the filament loader's own heat
    ({"body": "M104 S 300\nG1 X9 Y9 E1\n"}, "can't read"),
    ({"body": "M104 S-1\nG1 X9 Y9 E1\n"}, "can't read"),
    ({"body": "  M104 S300\nG1 X9 Y9 E1\n"}, "nozzle at 300"),
    ({"body": "M104S300\nG1 X9 Y9 E1\n"}, "none of our presets"),
    ({"body": "SET_HEATER_TEMPERATURE HEATER=extruder TARGET=300\n"}, "none of our presets"),
    ({"body": "M141 S60\nG1 X9 Y9 E1\n"}, "none of our presets"),
    ({"body": "M82\nG1 X9 Y9 E1\n"}, "none of our presets"),
    ({"body": "G91\nG1 X9 Y9 E1\n"}, "none of our presets"),
    ({"body": "G92 X0\nG1 X9 Y9 E1\n"}, "origin"),
    ({"body": "G2 I0 J1 E1\n"}, "arc"),
    ({"body": "G1 X300 Y9 E1\n"}, "outside the bed"), ({"body": "G1 X9 Y-1.2 E1\n"}, "outside the bed"),
    ({"body": "G1 Z257\nG1 X9 Y9 E1\n"}, "outside the bed"),
    ({"body": "G1 X250 Y10 E1\n"}, "corner"),
    ({"body": "G1 X240 Y5\nG1 X256 Y21 E1\n"}, "corner"),               # through it, both ends outside
    ({"body": ""}, "nothing is printed"),
    ({"settings": {"curr_bed_type": "Cool Plate"}}, "curr_bed_type"),
    ({"settings": {"layer_height": "0.3"}}, "layer_height"),
    ({"notes": {"total filament used [g]": "0.00"}}, "no sense"),       # the zero-density bug
    ({"notes": {"estimated printing time (normal mode)": "soon"}}, "no sense"),
])
def test_what_the_check_refuses(change, why):
    with pytest.raises(gcode_check.Wrong, match=why):
        check(gcode(**change))


def test_travel_may_cross_the_corner_and_the_rest_of_the_edge_is_fine():
    assert check(gcode(body="G1 X250 Y10\nG1 X250 Y21 F9000\nG1 X200 Y21 E1\nG1 X256 Y20 E1\nG1 X245 Y0\n"
                            "G1 X0 Y0 E1\n"))


# --- the preset builder -----------------------------------------------------------------------------
def profile(folder, kind, name, **d):
    (folder / f"{name}.json").write_text(json.dumps({"type": kind, "name": name, **d}), encoding="utf-8")


def test_a_preset_has_everything_its_parents_say(tmp_path):
    profile(tmp_path, "filament", "base", density="1.25", bed="35")
    profile(tmp_path, "filament", "pla", inherits="base", bed="60")
    profile(tmp_path, "machine", "cc2", nozzle="0.4")
    profile(tmp_path, "process", "std", layer="0.2", compatible_printers=["cc2"])
    ours = {"machine": "cc2", "process": "std", "filament": "pla", "change": {"layer": "0.16"}}
    full = builder.build(builder.index(tmp_path), ours)
    assert (full["filament"]["density"], full["filament"]["bed"], full["filament"]["inherits"]) == ("1.25", "60", "")
    assert full["process"]["layer"] == "0.16"


@pytest.mark.parametrize("ours,why", [
    ({"filament": "gone"}, "0 filament"), ({"change": {"typo": "1"}}, "typo"),
    ({"machine": "other"}, "isn't made for"), ({"filament": "loop"}, "loops")])
def test_a_preset_that_doesnt_add_up_stops_the_build(tmp_path, ours, why):
    profile(tmp_path, "filament", "pla")
    profile(tmp_path, "filament", "loop", inherits="loop")
    profile(tmp_path, "machine", "cc2")
    profile(tmp_path, "machine", "other")
    profile(tmp_path, "process", "std", compatible_printers=["cc2"])
    with pytest.raises(SystemExit, match=why):
        builder.build(builder.index(tmp_path), {"machine": "cc2", "process": "std", "filament": "pla", **ours})


# --- the worker, with stand-ins for the programs it runs ----------------------------------------------
def stl(points=((0, 0, 0), (20, 0, 0), (0, 20, 0), (0, 0, 20))):
    a, b, c, d = points
    faces = [(a, b, c), (a, b, d), (a, c, d), (b, c, d)]
    return b"\0" * 80 + struct.pack("<I", 4) + b"".join(
        struct.pack("<12fH", 0, 0, 0, *(v for p in f for v in p), 0) for f in faces)


FAKE_SLICER = """
import json, pathlib, sys, time
how = json.loads(pathlib.Path({how!r}).read_text())
time.sleep(how.get("sleep", 0))
out = pathlib.Path(sys.argv[sys.argv.index("--outputdir") + 1])
if how.get("exit"):
    (out / "result.json").write_text(json.dumps({{"error_string": how["says"]}}))
    sys.exit(how["exit"])
(out / "plate_1.gcode").write_bytes(pathlib.Path(how["gcode"]).read_bytes())
(out / "result.json").write_text(json.dumps({{"sliced_plates": [{{"warning_message": how.get("warns", "")}}]}}))
"""
FAKE_OPENSCAD = """
import pathlib, sys
src = pathlib.Path(sys.argv[-1]).read_text()
if "cube" not in src:
    print("ERROR: Parser error in file " + sys.argv[-1]); sys.exit(1)
pathlib.Path(sys.argv[sys.argv.index("-o") + 1]).write_bytes({stl!r})
"""


class Bench:
    def __init__(self, tmp_path):
        self.root, self.how, self.gcode = tmp_path / "shared", tmp_path / "how.json", tmp_path / "is.gcode"
        self.root.mkdir()
        self.set()

    def set(self, text=None, **how):
        self.gcode.write_bytes(text or gcode())
        self.how.write_text(json.dumps({"gcode": str(self.gcode), **how}))

    def slicer(self, wait_s=20.0):
        return slicing.FolderSlicer(self.root, wait_s=wait_s)


@pytest.fixture
def bench(tmp_path, monkeypatch):
    b = Bench(tmp_path)
    folder = tmp_path / "presets" / PRESET
    folder.mkdir(parents=True)
    # the settings the fake G-code reports, split over three files like the real thing
    for part, keys in (("machine", ["nozzle_diameter", "printer_model"]), ("process", ["layer_height"]),
                       ("filament", ["nozzle_temperature"])):
        (folder / f"{part}.json").write_text(json.dumps({"type": part, **{k: P.expect[k] for k in keys}}))
    (folder / "plate").write_text(P.expect["curr_bed_type"])
    for name, src in (("slicer", FAKE_SLICER.format(how=str(b.how))),
                      ("openscad", FAKE_OPENSCAD.format(stl=stl()))):
        (tmp_path / f"{name}.py").write_text(src)
        monkeypatch.setattr(worker, name.upper(), [sys.executable, str(tmp_path / f"{name}.py")])
    monkeypatch.setattr(worker, "ROOT", b.root)
    monkeypatch.setattr(worker, "PRESETS", folder.parent)
    yield b


@pytest.fixture
def running(bench):
    """The bench with the worker at work."""
    stop = threading.Event()

    def work():
        while not stop.is_set():
            worker.alive()
            for job in worker.waiting()[:1]:
                worker.work_on(job)
            time.sleep(0.02)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    for _ in range(100):
        if (bench.root / "alive").exists():
            break
        time.sleep(0.02)
    yield bench
    stop.set()
    t.join(30)


def left(b):
    return [p.name for p in b.root.iterdir() if p.name != "alive"]


@pytest.mark.parametrize("model,kind", [(b"cube(20);", "scad"), (stl(), "stl")])
def test_a_model_goes_in_and_checked_gcode_comes_out(running, model, kind):
    running.set(warns="floating regions")
    made, preset = slicing.make(running.slicer(), model, kind, PRESET)
    assert made.gcode == running.gcode.read_bytes() and made.seconds == 4417 and preset.material == "PLA+"
    assert made.size_mm == (20.0, 20.0, 20.0) and made.warnings == ("floating regions",)
    assert left(running) == []


@pytest.mark.parametrize("model,kind,why", [
    (b"sphere(", "scad", "couldn't render it: ERROR: Parser error in file the model"),
    (stl(((0, 0, 0), (300, 0, 0), (0, 20, 0), (0, 0, 20))), "stl", "too big for the bed"),
    (stl(((0, 0, 0), (float("nan"), 0, 0), (0, 20, 0), (0, 0, 20))), "stl", "damaged"),
    (stl(((0, 0, 0), (1e30, 0, 0), (0, 20, 0), (0, 0, 20))), "stl", "damaged"),
    (stl(((0, 0, 0), (20, 0, 0), (0, 20, 0), (9, 9, 0))), "stl", "flat"),
    (b"solid nothing\nendsolid", "stl", "no solid"),
])
def test_a_bad_model_is_the_models_fault(running, model, kind, why):
    with pytest.raises(slicing.SliceRefused, match=why) as e:
        slicing.make(running.slicer(), model, kind, PRESET)
    assert e.value.code == 400 and left(running) == []


def test_the_slicers_own_refusal_reaches_the_person(running):
    running.set(exit=3, says="Some objects are too close to each other")
    with pytest.raises(slicing.SliceRefused, match="too close") as e:
        slicing.make(running.slicer(), stl(), "stl", PRESET)
    assert e.value.code == 400


def test_too_long_is_refused_and_the_next_model_still_works(running, monkeypatch):
    monkeypatch.setattr(worker, "LIMIT_S", 1.0)
    running.set(sleep=30)
    with pytest.raises(slicing.SliceRefused, match="simpler"):
        slicing.make(running.slicer(), stl(), "stl", PRESET)
    monkeypatch.setattr(worker, "LIMIT_S", 60.0)
    running.set()
    assert slicing.make(running.slicer(), stl(), "stl", PRESET)


@pytest.mark.parametrize("text,why", [
    (gcode(settings={"layer_height": "0.3"}), "ignored 1 of the preset's settings: layer_height"),
    (gcode(settings={"curr_bed_type": "Cool Plate"}), "curr_bed_type"),
    (gcode(heat="M140 S35\nM109 S220\n"), "didn't pass our check.*bed at 35"),      # the worker can't see this
])
def test_a_slicer_that_ignores_its_preset_is_ours_to_fix(running, text, why):
    running.set(text)
    with pytest.raises(slicing.SlicerTrouble, match=why) as e:
        slicing.make(running.slicer(), stl(), "stl", PRESET)
    assert e.value.code == 503


# --- when the worker isn't well -----------------------------------------------------------------------
def test_no_slicer_is_said_at_once(bench):
    t0 = time.monotonic()
    with pytest.raises(slicing.SlicerTrouble, match="isn't running"):
        slicing.make(bench.slicer(), stl(), "stl", PRESET)
    assert time.monotonic() - t0 < 1 and left(bench) == []


def test_a_slicer_that_never_answers(bench):
    worker.alive()
    with pytest.raises(slicing.SlicerTrouble, match="no answer"):
        slicing.make(bench.slicer(wait_s=0.5), stl(), "stl", PRESET)
    assert left(bench) == []


def test_a_model_that_killed_the_worker_isnt_tried_again(bench):
    job = bench.root / ("a" * 16)
    job.mkdir()
    (job / "request.json").write_text(json.dumps({"kind": "stl", "preset": PRESET}))
    (job / "model").write_bytes(stl())
    (job / "started").touch()
    worker.work_on(worker.waiting()[0])
    assert "died" in json.loads((job / "result.json").read_text())["error"] and worker.waiting() == []


def test_one_at_a_time_and_old_jobs_are_cleared(running):
    (running.root / ("b" * 16)).mkdir()
    running.set(sleep=1.5)
    s, got = running.slicer(), []
    t = threading.Thread(target=lambda: got.append(slicing.make(s, stl(), "stl", PRESET)))
    t.start()
    time.sleep(0.5)
    with pytest.raises(slicing.SlicerTrouble, match="another model"):
        slicing.make(s, stl(), "stl", PRESET)
    t.join(20)
    assert len(got) == 1 and left(running) == []


# --- our preset files -----------------------------------------------------------------------------------
def test_every_preset_file_agrees_with_itself():
    for name, p in slicing.load_presets().items():
        e = p.expect
        assert float(e["nozzle_temperature"]) == float(e["nozzle_temperature_initial_layer"]) == p.nozzle, name
        assert float(e["textured_plate_temp"]) == float(e["textured_plate_temp_initial_layer"]) == p.bed, name
        assert e["curr_bed_type"] == "Textured PEI Plate" and p.nozzle <= 260 and p.bed <= 80, name


@pytest.mark.skipif(not os.environ.get("HESTIA_SLICER_CMD"), reason="needs the real slicer")
@pytest.mark.parametrize("preset", sorted(slicing.load_presets()))
def test_the_real_slicer_makes_gcode_we_accept(tmp_path, preset, monkeypatch):
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    model, p = tmp_path / "m.scad", slicing.load_presets()[preset]
    model.write_text("cube(20);")
    worker.slice_model(model, "scad", preset, tmp_path / "o.gcode")
    f = gcode_check.check((tmp_path / "o.gcode").read_bytes(), nozzle=p.nozzle, bed=p.bed, expect=p.expect)
    assert f.layers == 100 and 3 < f.grams < 5 and max(f.size_mm) < 20
