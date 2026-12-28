"""The slicer worker: a model in, G-code out, through a shared folder (docs/design/printer-jobs.md).

It runs in a container with no network, none of the house's files, and limits on memory, CPUs and
time (P16): a .scad is a program, and a corrupt 684-byte STL once made the slicer take 2 GB. The
gateway asks by putting a folder in the shared one; nothing else connects the two.

    <root>/alive                 touched while this runs, so the gateway can tell it's there
    <root>/<id>/request.json     {"kind": "scad"|"stl", "preset": "..."}     (gateway)
    <root>/<id>/model            the model                                   (gateway)
    <root>/<id>/started          this worker took it
    <root>/<id>/out.gcode        the G-code
    <root>/<id>/result.json      written last: {"ok": true, "warnings": [...]}
                                 or {"ok": false, "fault": "model"|"slicer", "error": "..."}

The gateway renames a finished request into place and deletes the folder once it has the answer.

    python worker.py              work until stopped
    python worker.py --selftest   slice a cube with every preset, then exit
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(os.environ.get("HESTIA_SLICER_DIR", "/slice"))
PRESETS = Path(os.environ.get("HESTIA_SLICER_PRESETS", "/app/presets"))     # built by presets.py
SLICER = [os.environ.get("HESTIA_SLICER_CMD", "/opt/slicer/AppRun")]
OPENSCAD = [os.environ.get("HESTIA_OPENSCAD_CMD", "openscad")]
LIMIT_S = float(os.environ.get("HESTIA_SLICER_LIMIT_S", "300"))     # render and slice together
BED_MM = 256.0
MAX_TRIANGLES = 500_000     # a rendered .scad can be any size; 240,000 took 84 s and 0.9 GB
MAX_FILE = 128 * 1024 * 1024
JOB_ID = re.compile(r"[0-9a-f]{8,32}")

# Settings the slicer is known to report differently from the profile, for a reason:
#   enable_prime_tower       off with a single filament
#   extruder_colour, *_settings_id, filament_ids   labels
#   thumbnails, best_object_pos                    the same value, rewritten
EXPECTED_TO_DIFFER = {"enable_prime_tower", "extruder_colour", "printer_settings_id",
                      "print_settings_id", "filament_settings_id", "thumbnails", "best_object_pos"}
# Facts about the profile itself, not settings; the G-code doesn't list them.
NOT_SETTINGS = {"type", "name", "inherits", "from", "setting_id", "instantiation", "filament_id",
                "description", "version", "is_custom_defined", "compatible_printers"}
# In Elegoo's profiles, but not among what slicer 1.5.3.5 says it used. By name, so that one more
# (a new slicer, a changed profile) fails the self-test and gets looked at.
UNREPORTED = {"adaptive_layer_height", "auto_toolchange_command", "chamber_temperatures",
              "extruder_clearance_max_radius", "internal_bridge_support_thickness",
              "overhang_speed_classic", "tree_support_branch_diameter_double_wall", "wall_infill_order"}


class Refused(Exception):
    """The model's fault: the message is for whoever asked."""


class Broken(Exception):
    """Ours: the slicer, or a preset it didn't follow."""


# --- running things ---------------------------------------------------------------------------------
def alive() -> None:
    (ROOT / "alive").touch()


def _child_limits() -> None:            # in the child, before it becomes the slicer
    import resource
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE, MAX_FILE))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # out of memory should kill the slicer, not this worker
    Path("/proc/self/oom_score_adj").write_text("1000")


def run(cmd: list[str], cwd: Path, deadline: float, what: str) -> tuple[int, str]:
    """Run to the end or the deadline, killing everything it started. -> (exit code, last output)"""
    posix = os.name == "posix"
    log = cwd / "log.txt"
    with open(log, "wb") as out:
        p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                             start_new_session=posix, preexec_fn=_child_limits if posix else None)
        try:
            while p.poll() is None:
                if time.monotonic() > deadline:
                    raise Refused(f"{what} took more than {LIMIT_S:.0f} s: make the model simpler")
                alive()
                time.sleep(0.05)
        finally:
            if posix:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            elif p.poll() is None:          # Windows (a laptop, for tests): p.kill() would miss children
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
            p.wait()
    if p.returncode in (-9, 137):
        raise Refused(f"{what} needed more memory than it may have: make the model simpler")
    return p.returncode, log.read_bytes()[-2000:].decode("utf-8", "replace").strip()


# --- the model --------------------------------------------------------------------------------------
def check_mesh(path: Path) -> tuple[float, float, float]:
    """Read every corner of an STL before the slicer does. -> its size in mm"""
    data = path.read_bytes()
    count = int.from_bytes(data[80:84], "little")
    if len(data) == 84 + 50 * count:
        if count > MAX_TRIANGLES:
            raise Refused(f"{count:,} triangles; the most is {MAX_TRIANGLES:,}")
        points = (t[i:i + 3] for t in struct.iter_unpack("<12f2x", data[84:]) for i in (3, 6, 9))
    else:
        found = re.findall(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data)
        count = len(found) // 3
        if count > MAX_TRIANGLES:
            raise Refused(f"{count:,} triangles; the most is {MAX_TRIANGLES:,}")
        try:
            points = [tuple(float(v) for v in p) for p in found]
        except ValueError:
            raise Refused("the STL has a corner that isn't a number") from None
    if count < 4:
        raise Refused("there's no solid in this model")
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for p in points:
        for i, v in enumerate(p):
            if not math.isfinite(v) or abs(v) > 10_000:
                raise Refused("the model is damaged: it has a corner that isn't a sensible number")
            lo[i], hi[i] = min(lo[i], v), max(hi[i], v)
    size = tuple(round(h - l, 2) for l, h in zip(lo, hi))
    if any(s > BED_MM for s in size):
        raise Refused(f"too big for the bed: {' x '.join(f'{s:g}' for s in size)} mm, and it takes "
                      f"{BED_MM:g} each way")
    if min(size) <= 0:
        raise Refused("the model is flat")
    return size


def render(scad: Path, stl: Path, work: Path, deadline: float) -> None:
    code, said = run([*OPENSCAD, "-o", str(stl), "--export-format", "binstl", str(scad)], work,
                     deadline, "rendering the .scad")
    if code or not stl.is_file() or not stl.stat().st_size:
        lines = [l for l in said.splitlines() if l.strip()]
        why = next((l for l in lines if "ERROR" in l), lines[-1] if lines else "no reason given")
        raise Refused(f"OpenSCAD couldn't render it: {why.replace(str(scad), 'the model')[:300]}")


# --- did it do what the preset says? ----------------------------------------------------------------
def settings_in(gcode: Path) -> dict[str, str]:
    """The settings block the slicer writes at the end of the G-code: what it really used."""
    with open(gcode, "rb") as f:
        f.seek(max(0, gcode.stat().st_size - 1024 * 1024))
        tail = f.read().decode("utf-8", "replace")
    _, _, block = tail.rpartition("; CONFIG_BLOCK_START")
    return dict(re.findall(r"^; ([A-Za-z0-9_]+) = (.*?)\r?$", block, re.M))


def _plain(value) -> list[str]:
    """One spelling for the same value: 1.0 and 1, ["0.4"] and 0.4, "a";"b" and a,b."""
    text = ",".join(map(str, value)) if isinstance(value, list) else str(value)
    text = text.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"').replace('"', "")
    out = []
    for token in re.split(r"[,;\s]+", text):
        try:
            out.append(f"{float(token):g}")
        except ValueError:
            out.append(token)
    return [t for t in out if t]


def ignored(preset: dict[str, dict], plate: str, used: dict[str, str]) -> list[str]:
    """Every setting in the preset the slicer didn't use, as 'name: asked X, used Y'."""
    bad = []
    if used.get("curr_bed_type") != plate:      # left to itself it picks one with a 35 degC bed
        bad.append(f"curr_bed_type: asked {plate!r}, used {used.get('curr_bed_type')!r}")
    for part in preset.values():
        for key, asked in part.items():
            if key in NOT_SETTINGS or key in EXPECTED_TO_DIFFER:
                continue
            if key not in used:
                if key in UNREPORTED or _plain(asked) == ["nil"]:       # nil: "no override"
                    continue
                bad.append(f"{key}: asked {str(asked)[:40]!r}, not in the G-code")
            elif _plain(asked) != _plain(used[key]):
                bad.append(f"{key}: asked {str(asked)[:40]!r}, used {used[key][:40]!r}")
    return sorted(bad)


# --- one job ----------------------------------------------------------------------------------------
def slice_model(model: Path, kind: str, preset: str, out: Path) -> dict:
    """Slice `model` into `out`. Raises Refused or Broken."""
    deadline = time.monotonic() + LIMIT_S
    folder = PRESETS / preset
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", preset) or not folder.is_dir():
        raise Broken(f"this slicer has no preset {preset!r}: rebuild its image")
    parts = {p: folder / f"{p}.json" for p in ("machine", "process", "filament")}
    plate = (folder / "plate").read_text(encoding="utf-8").strip()
    # a leftover file mustn't replace the answer; the container's /tmp goes when it restarts
    with tempfile.TemporaryDirectory(prefix="slice-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        stl = work / "part.stl"
        if kind == "scad":
            shutil.copyfile(model, work / "part.scad")
            render(work / "part.scad", stl, work, deadline)
        elif kind == "stl":
            shutil.copyfile(model, stl)
        else:
            raise Refused(f"can't slice a {kind!r}")
        size = check_mesh(stl)
        made = work / "made"
        made.mkdir()
        code, said = run([*SLICER, "--datadir", str(work / "data"), "--slice", "0", "--debug", "1",
                          "--load-settings", f"{parts['machine']};{parts['process']}",
                          "--load-filaments", str(parts["filament"]),
                          "--curr-bed-type", plate,
                          "--arrange", "1", "--outputdir", str(made), str(stl)],
                         work, deadline, "slicing")
        try:
            told = json.loads((made / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):       # the Windows build doesn't write one
            told = {}
        if code:
            why = told.get("error_string") or said[-300:] or "no reason given"
            raise Refused(f"the slicer refused it (exit {code}): {why}")
        plates = sorted(made.glob("*.gcode"))
        if len(plates) != 1:
            raise Refused("it doesn't fit on one plate" if plates else "the slicer made no G-code")
        full = {p: json.loads(f.read_text(encoding="utf-8")) for p, f in parts.items()}
        if bad := ignored(full, plate, settings_in(plates[0])):
            raise Broken(f"the slicer ignored {len(bad)} of the preset's settings: " + "; ".join(bad[:5]))
        shutil.copyfile(plates[0], out)
    warnings = [w for p in told.get("sliced_plates", []) if (w := str(p.get("warning_message") or "").strip())]
    return {"ok": True, "size_mm": size, "warnings": warnings}


def answer(job: Path, result: dict) -> None:
    try:
        (job / "result.tmp").write_text(json.dumps(result), encoding="utf-8")
        os.replace(job / "result.tmp", job / "result.json")
    except OSError as exc:                  # the gateway gave up and took the folder away
        print(f"[slicer] {job.name}: nobody to answer ({exc})", flush=True)


def work_on(job: Path) -> None:
    t0 = time.monotonic()
    try:
        if (job / "started").exists():      # it was being sliced when this worker last died
            raise Refused("the slicer died on this model")
        (job / "started").touch()
        req = json.loads((job / "request.json").read_text(encoding="utf-8"))
        result = slice_model(job / "model", str(req.get("kind")), str(req.get("preset")), job / "out.gcode")
    except Refused as exc:
        result = {"ok": False, "fault": "model", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 (one bad job mustn't stop the worker)
        result = {"ok": False, "fault": "slicer", "error": str(exc) or repr(exc)}
    answer(job, result)
    print(f"[slicer] {job.name}: {'ok' if result['ok'] else result['error'][:200]} "
          f"({time.monotonic() - t0:.1f} s)", flush=True)


def waiting() -> list[Path]:
    return sorted((d for d in ROOT.iterdir() if JOB_ID.fullmatch(d.name) and d.is_dir()
                   and (d / "request.json").is_file() and not (d / "result.json").exists()),
                  key=lambda d: d.stat().st_mtime)


def main() -> None:
    names = sorted(d.name for d in PRESETS.iterdir() if d.is_dir())
    print(f"[slicer] watching {ROOT}; presets {', '.join(names)}; {LIMIT_S:.0f} s per model", flush=True)
    while True:
        alive()
        try:
            jobs = waiting()
        except OSError:                     # a folder went away while being looked at
            jobs = []
        if jobs:
            work_on(jobs[0])
        else:
            time.sleep(0.2)


def selftest() -> int:
    """A cube, from OpenSCAD through every preset. -> how many failed"""
    global ROOT
    failed = 0
    with tempfile.TemporaryDirectory(prefix="selftest-") as tmp:
        ROOT = Path(tmp)
        model = ROOT / "cube.scad"
        model.write_text("cube(20);", encoding="utf-8")
        for d in sorted(p for p in PRESETS.iterdir() if p.is_dir()):
            t0 = time.monotonic()
            try:
                r = slice_model(model, "scad", d.name, ROOT / "out.gcode")
                print(f"[slicer] {d.name}: ok, {r['size_mm']} mm, {time.monotonic() - t0:.1f} s", flush=True)
            except (Refused, Broken) as exc:
                failed += 1
                print(f"[slicer] {d.name}: FAILED: {exc}", flush=True)
    return failed


if __name__ == "__main__":
    sys.exit(selftest() if "--selftest" in sys.argv else main())
