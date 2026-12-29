# Hestia write gateway

The one path by which front-ends read and write PVs. Each front-end proves who its user is in its
own way; the gateway applies **one policy**, **paces** the hardware, **waits for the readback**, and
**records every attempt** against the person who made it.

```
front-end ──HTTP, loopback──▶ gateway ──Channel Access──▶ IOCs ──MQTT──▶ devices
  web  (tailscale serve login)    │ access.py     who may see / write what (bots/policy.yaml people:)
  bot  (Discord user id)          │ pacing.py     one FIFO lane per hardware class + a rate limit
  mcp  (the person's own token)   │ changelog.py  SQLite, every attempt, before answering
```

Every front-end goes through it: the web dashboard, the Discord bot, the MCP and the scene
scheduler. None of them holds a Channel Access client, and a test fails if one grows one
(`tests/test_frontends.py`). The alarm bot, the InfluxDB bridge and the desktop GUI do read PVs
straight from the IOCs, but they never write one.

## Rules

1. **Kind.** Only switches (`SW:<LOAD>:VAL`), the TV's everyday controls (`TV<n>:{PWR,MUTE,APP,SRC,KEY}:VAL`,
   `VOL:STEP`), LCD messages (`LCD<n>:MSG`), dimmable lights (`{GLOBE,LAMP}<n>:{PWR,BRT}:VAL`) and
   fans (`FAN<n>:{PWR,SPD,OSC,MODE,TMR}:VAL`) are writable, by anyone who can use the area. So is the printer's
   chamber light (`PRINT<n>:LIGHT:VAL`), and nothing else on it. The rest of the printer and sensors
   are read-only, owners included. A new device class stays read-only until it's added on purpose.
2. **Area.** Shared areas (anything not `HES:RM<x>:`) are everyone's; a room belongs to the people
   whose `rooms` list it, and to owners. The same rule filters reads and the log.
3. **Values.** On/off PVs take 0 or 1, `VOL:STEP` at most ±10, text at most 39 bytes, `KEY:VAL` only
   the generic key names (never raw vendor codes like Samsung's `KEY_FACTORY`). `BRT` takes 1–100,
   `SPD` 1–5, `MODE` normal/natural/sleep/auto, `TMR` 1–12 h: never 0, so a remote write can't cancel
   a fan's own off timer ([design](../docs/design/devices-and-scenes.md) D9).
4. **Pacing.** Switch writes start ≥ 3.0 s apart across every front-end, first in first out (two
   servos on one 5 V rail brown out the ESP32). TV keys are spaced by `HESTIA_TV_KEY_GAP_S`. Printer commands are spaced 2 s
   apart (quick requests put it in a cooldown). The
   plate firmware should enforce its own interlock too; this is the second layer.
5. **Rate.** More than `HESTIA_RATE_LIMIT` (20) writes a minute from one person are refused.
6. **Readback, not echo.** Every write answers `confirmed` (with the readback), `unconfirmed` after
   the device class's timeout (switch 5 s, TV 8 s, LCD 5 s, light 3 s, fan 4 s), `sent` (TV keys
   report nothing),
   `refused` or `error`, always with the reason.
7. **Fail closed.** A missing or invalid policy file refuses every write and says why (the file is
   re-read when it changes; no restart needed). No log row, no action.
8. **Scenes.** A scene is a named list of ordinary writes run as the person who asks; every step is
   checked before any runs, so a scene can't reach a room its caller can't. Steps between `wait`s
   run together. Logged per step as `<front-end>:scene:<name>`
   ([design](../docs/design/devices-and-scenes.md)).

## API

All JSON (but a picture's PNG or JPEG). Every call but `/health` needs `Authorization: Bearer <front-end secret>`; the user is
named in `X-Hestia-User` (a Tailscale login, a Discord id, the person's MCP token, or, for the
scheduler (`sched`), the person's name in the policy).

| Call | Answer |
|---|---|
| `GET /pvs[?names=a,b]` | `{pvs: {name: {value, units, severity, connected, ts}}, writable: [...], person, owner, snapshots: [device, ...]}`; `snapshots` = the devices this person may take a picture of (empty for an unnamed person) |
| `GET /whoami` | `{person, owner, rooms, known}` |
| `POST /write {pv, value}` | `{ok, verdict, pv, value, rbv?, severity?, error, id}` |
| `POST /screenshot {tv}` | `image/png` (960×540) with `X-Taken-At`, `X-Hestia-Log-Id`; or `{ok: false, verdict, error, id}`. Anyone named who can see the TV's area; 30/min each; logged as `<tv>:SCREEN` ([design](../docs/design/tv-screenshot.md)) |
| `POST /snapshot {device}` | A picture of a device now: a TV's screen (`image/png`, as above) or the device's own camera (`image/jpeg`; the printer's is 640×360, inside the enclosure), with the same headers. Same rules and the same 30/min budget as a screenshot; a camera is logged as `<device>:CAM`. 404 for a device with neither ([design](../docs/design/printer-jobs.md)) |
| `GET /scenes` | `{scenes: [{name, title, pvs}], error}`: the scenes this person can see |
| `POST /scene {name}` | `{ok, verdict: ok \| partial \| failed \| refused, scene, steps: [write answers], elapsed_s, error}`; `error` names every step that didn't confirm |
| `POST /print/{prepare,submit,approve,reject,stop,ended}`, `GET /print/{jobs,cards,updates,picture}` | Print jobs: 404 unless `HESTIA_PRINT_SPOOL` is set, with `HESTIA_PRINT=1` (the real printer; needs `HESTIA_SLICER_DIR`) or `HESTIA_PRINT_SIM=1` (the simulated one). `approve` answers once the printer has started, so after the upload: allow it 5 min. `ended {name, how}` is the alarm bot's alone: it records how the print of that file ended and answers whose it was. Residents only; approve, reject and stop only from the Discord bot. `stop {task}` names a print by the printer's `TASKID`, works on anyone's, isn't rate limited, and answers `confirmed` only once the printer has reported it over for 5 s. While a print it started runs, the gateway takes a picture after the first layer, at 10 % and at 50 %, and one more if it's printing from another tray than the approved one. `prepare` takes `tray` (1 to 4), and refuses if that tray doesn't hold the preset's material or if several do and none is named; `updates` (bot only) is the newest one. With `HESTIA_SLICER_DIR` (the folder shared with [the slicer](../slicer/README.md)) a model is really sliced and its G-code checked, so `prepare` can take minutes; without it a stand-in answers ([design](../docs/design/printer-jobs.md), `prints.py`) |
| `GET /log[?limit=n]` | `{entries: [{id, ts, person, frontend, pv, value, verdict, reason, rbv, rbv_severity, rbv_ts}]}` |
| `GET /health` | `{status: operational \| partly \| not, reasons: [...]}` |

## Run

```
pip install -r gateway/requirements.txt
HESTIA_POLICY=bots/policy.yaml HESTIA_GW_SECRET_WEB=dev \
  EPICS_CA_ADDR_LIST="127.0.0.1 127.0.0.1:5076 127.0.0.1:5077" EPICS_CA_AUTO_ADDR_LIST=no \
  python gateway/gateway.py            # 127.0.0.1:8098
```

Env: `HESTIA_POLICY`, `HESTIA_GW_DB` (SQLite file, default `gateway/gateway.db`),
`HESTIA_GW_BIND` (default `127.0.0.1`), `HESTIA_GW_PORT` (8098),
`HESTIA_GW_SECRET_{WEB,BOT,MCP,SCHED,ALARMS}` (the alarm bot acts as itself, and may only take pictures of shared areas and say how a print ended), `HESTIA_SCENES` (default `scenes/scenes.yaml`, gitignored;
see `scenes/scenes.example.yaml`), `HESTIA_SWITCH_GAP_S` (3.0), `HESTIA_TV_KEY_GAP_S` (1.0, a
placeholder until the key-timing experiment), `HESTIA_RATE_LIMIT` (20/min),
`HESTIA_GW_SNAPSHOTS` (default `snapshots/` next to the log; empty turns it off),
`HESTIA_GW_SNAPSHOT_KEEP` (7), `HESTIA_SCREENS` (`HES:LR:TV1=http://<tv>:18765`, comma-separated;
empty turns screenshots off), `HESTIA_SCREEN_KEY` (the capture service's key; never in git), `HESTIA_CAMERAS`
(`HES:LR:PRINT1=http://<printer>:8080/`, an MJPEG stream; empty turns camera pictures off).

**Backups.** Once a UTC day the gateway writes a consistent copy of the log,
`snapshots/gateway-YYYY-MM-DD.db`, and keeps the newest 7. Back up those copies, not the live
file: a file copy of a WAL database taken while the gateway writes can catch a checkpoint
half-done. The alarm bot posts to Discord if the gateway stops being operational (design R17,
`alarms/README.md`).

## Tests

```
pip install -r gateway/requirements.txt -r mcp/requirements.txt pytest   # + discord.py for the print card's
python -m pytest gateway -m "not devices"     # policy, privacy, auth, fail-closed, health, remote MCP: ~1.5 min
python -m pytest gateway -m devices           # starts the sim IOCs on test ports: about a minute
```

**Install the MCP SDK first** (`mcp/requirements.txt`). `test_remote_mcp.py` is meant to skip
without it, but it doesn't: run from the repo root, Python imports this repo's own `mcp/` folder as
an empty namespace package, so `pytest.importorskip("mcp")` passes. Every test in that file then
waits about two minutes for an MCP server that crashed on import, and fails. With the SDK installed,
the whole fast suite runs in about 80 s (measured on Windows, Python 3.12); most of that is the
remote-MCP tests starting a server.

The device tests run the sim IOCs on CA ports 5164 and 5175-5179 and override `EPICS_CA_ADDR_LIST`,
so they never touch the real house.
