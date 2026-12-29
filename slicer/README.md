# The slicer

Turns a model (`.scad` or `.stl`) into G-code for the living-room printer, on the server, in a
container that can't reach anything. Why it's built this way:
[`docs/design/printer-jobs.md`](../docs/design/printer-jobs.md) (P5, P6, P16, and "What the slicer needs").

It runs only where print jobs are switched on: `docker compose --profile print up -d hestia-slicer`.

```
gateway ──▶ shared folder: a model and a preset name ──▶ worker ──▶ OpenSCAD ──▶ ElegooSlicer
gateway ◀── G-code, or why not ◀─────────────────────────┘
   └─ reads the G-code itself (gateway/gcode_check.py) before anyone sees it
```

| File | What it does |
|---|---|
| `worker.py` | Watches the folder, one model at a time: render, check the mesh, slice, compare the settings used with the preset |
| `presets/*.json` | Our presets: which of Elegoo's profiles, the build plate, anything we change, and what the G-code must then say |
| `presets.py` | Run while the image is built: writes each preset out in full |
| `Dockerfile` | Ubuntu, OpenSCAD, and ElegooSlicer pinned by checksum (about 1.1 GB) |

The container has no network, a read-only disk, no privileges, 2 GB of memory, 2 CPUs, and 5 minutes
per model. A model that hits a limit is refused with the reason. If one kills the worker, Docker
starts it again and that model isn't retried.

## Try it

On the server, from `deploy/`. This slices a cube with every preset and exits:

```
docker compose build hestia-slicer
docker compose run --rm hestia-slicer --selftest
```

On a laptop with ElegooSlicer 1.5.3.5 and OpenSCAD installed (PowerShell):

```
python slicer/presets.py "C:/Program Files/ElegooSlicer/resources/profiles/Elegoo" slicer/presets $env:TEMP/presets
$env:HESTIA_SLICER_PRESETS = "$env:TEMP/presets"
$env:HESTIA_SLICER_CMD = "C:/Program Files/ElegooSlicer/elegoo-slicer.exe"
$env:HESTIA_OPENSCAD_CMD = "C:/Program Files/OpenSCAD/openscad.com"
python -m pytest gateway/tests/test_slicing.py
```

Without those variables the same tests run with stand-ins for the two programs, and the three that
need the real ones skip.

## Add or change a preset

Add a file to `presets/`. `machine`, `process` and `filament` are the names of Elegoo's profiles, and
`change` overrides single settings (`{"wall_loops": "3"}`). `nozzle`, `bed` and `expect` are what the
finished G-code has to say, so change those to match. Then rebuild **both** images (the gateway
carries its own copy of `presets/`) and run the self-test.

## Move to a new slicer version

It can change the G-code of every part, so it's a PR of its own:

1. Change the address and the checksum in `Dockerfile`, and build. The build stops if a profile we use
   was renamed.
2. Run the self-test. A setting the new version drops or renames fails it by name. Look each one up
   before adding it to `UNREPORTED` in `worker.py`.
3. A command `gateway/gcode_check.py` doesn't know is refused. Find out what it does before adding it.

## Licences

ElegooSlicer is AGPL-3.0 and this repo is MIT, so neither the slicer nor Elegoo's profiles are in the
repo: the image downloads them. Don't publish the built image without reading the AGPL first.
