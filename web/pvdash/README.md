# Hestia PV dashboard (`pvdash`)

A live view of the apartment's PVs (pucks, LCDs, printer, switches, TV, lights, fans), with inline controls for
the everyday actuators and a log of recent commands, themed to match the Helios homepage. Linked
from the homepage as a service tile.

It's a **front-end of the write gateway** (`gateway/`). The gateway holds the Channel Access client,
decides what each person may see and write, paces the hardware, waits for the readback and records
every command. This server only says who the person is, passes requests on, and keeps the page
useful when the gateway is down. It has no Channel Access client of its own.

- `pv_web.py`: stdlib HTTP server.
  - `GET /api/pvs` → the gateway's `/pvs`: this person's PVs (value, units, alarm severity) and
    which of them they may write. `control: "ok"`, or `"unavailable"` with the last snapshot this
    person was shown when the gateway can't be reached.
  - `POST /api/put {pv,value}` → the gateway's `/write`. The answer says `confirmed` (with the
    readback), `unconfirmed`, `sent`, `refused` or `error`, with a reason. With the gateway down:
    `503 control unavailable` within 2 s.
  - `POST /api/snapshot {device}` → the gateway's `/snapshot`: the picture itself (`image/png` for
    a TV's screen, `image/jpeg` for the printer's camera) with `X-Taken-At`, or the gateway's JSON
    reason. With the gateway down: `503 control unavailable`.
  - `GET /api/scenes` and `POST /api/scene {name}` → the gateway's `/scenes` and `/scene`: the
    scenes this person could run, and running one as them. With the gateway down: `503`.
  - `GET /api/log` → the changelog entries this person may see. `GET /api/whoami` → login, owner.
  - `GET /watch` and `GET /api/watch` → the PV watcher, **owners only** (below).
- `index.html`: polls `/api/pvs` every 1.5 s and renders PVs grouped by device. Writable PVs sit at
  the top of their card as controls, drawn by signal name: a `:VAL`/`:RBV` pair is a toggle
  (switches, TV power and mute, light and fan power, fan oscillation; `PWR` comes first),
  `VOL:STEP` is − / +, `APP:VAL` / `SRC:VAL` / fan `MODE:VAL` are pickers (apps from `TV1:APPS`),
  `KEY:VAL` is a remote keypad, `LCD<n>:MSG` is a text box (32 chars, the display's width), light
  `BRT:VAL` is a 1–100 slider that writes once on release (not on every step of a drag: the gateway
  rate-limits each person), and fan `SPD:VAL` / `TMR:VAL` are buttons 1..the device's own `SPD:MAX`
  / `TMR:MAX`, with no timer "cancel" (only the fan's button may cancel it, design D9). **Every control shows the readback, never its own command**, and a readback whose IOC
  says INVALID shows "—" instead of a stale 0. A reading that is INVALID says "was" and its last value, and
  a card whose `STAT` is INVALID says "no answer". A printer's trays are one row each. MINOR (last-known) values are tinted amber.
  "Recent commands" shows the log; hover a row for the reason. Owners get a "watcher" link in the nav.
- **Scenes.** One button per scene above the cards, with the devices it touches. A tap asks the
  gateway for the whole scene, never for its steps, because the gateway checks all of them before
  any device moves. The button then says `done`, or names each step that didn't work. It's never
  lit: a scene is something you did, not a state the house is in. No scenes for you, no section.
- **Pictures.** A card whose device has a screen or a camera (the TV, the printer) gets a
  `SCREEN`/`CAM` bar with a button that takes one fresh picture and shows it in the card (click it
  for full size). It's drawn only for the devices the gateway lists in `snapshots`, which is empty
  for an unnamed visitor, since every picture is a log row under someone's name. Nothing refreshes
  by itself: each look is a click, and counts against the person's 30 a minute.
- `watch.html`: the PV watcher (below).

## The PV watcher (`/watch`, owners only)

One dense, read-only table of **every PV the house serves**, camonitor-style, for spotting a dead
IOC or a sensor that stopped talking. Polls `/api/watch` every second.

- **Top:** counts of PVs that are *live*, *stale* and *disconnected* (click one to show only those),
  and a chip per IOC: teal all live, amber some stale or disconnected, red when nothing of it is
  connected (the IOC, or its host, is down). Click a chip to filter to that IOC.
- **Per PV**, grouped by IOC then device: value with units, alarm severity, state, **age** (since
  the value last changed, as this page has seen it; `≥10s` means unchanged since the page opened)
  and **rate** (changes per minute over the last minute). A changed value flashes.
- **States:** *disconnected* = the gateway can't read it (`connected: false`); *stale* = the gateway
  hasn't refreshed it for 5 s, or the gateway itself is unreachable and this is its last answer;
  *live* otherwise.
- **Filter:** space-separated words, all must match, against the name, IOC, value, units,
  severity and state (`tv rbv`, `rmb temp`, `invalid`).

What "every PV" means: Channel Access can't list a server's PVs, so it's the gateway's catalog, the
`pv_table()` of each module in `gateway.IOC_MODULES`. `gateway/tests/test_catalog.py` keeps that
honest: each IOC's `pv_table()` must equal the PV database its `main()` serves, every `ioc/*_ioc.py`
must be on the list, and the watcher's PV → IOC grouping (`IOC_OF_CODE` in `pv_web.py`, from the
device codes in `docs/NAMING.md`) must put each PV under its own IOC. A new device code needs a line
there; until then its PVs show under "other".

**Who:** the gateway decides. `/api/watch` asks it for this person's `/pvs`, and passes it on only
if the gateway's own answer says `owner: true`; anyone else (a roommate, an unknown login, no
login) gets `403 not available` and no PV data, and `/watch` serves them a "not available" page
instead of the watcher. With the gateway down, an owner keeps the last answer the gateway gave
*them* (marked stale); nobody else gets anything, and the page itself isn't served (`503`),
because no one can confirm who's an owner. It has no write path: nothing on it POSTs.

**Limits:** age and rate are what this page sees through the gateway's ~1 s poll, not the IOC's own
Channel Access timestamps (the gateway doesn't pass those on). So a rate above ~1 change/s reads as
~60/min, and a puck that stops publishing while its IOC stays up shows as *live* with a growing
age, not as *stale*: watch the age of its `TEMP`.

## Who sees what

People reach the page through **`tailscale serve`** (HTTPS), never directly. Serve strips any
`Tailscale-User-Login` header the client sends and sets the real one. That only holds while serve
is the *only* way in, which is why the container publishes `127.0.0.1:8097` and nothing else. The
gateway accepts the login only with this front-end's secret (`HESTIA_GW_SECRET_WEB`).

The rules live in the gateway (`gateway/access.py`, people in `bots/policy.yaml`):

| Viewer | Sees and controls | Log |
|---|---|---|
| An owner | every area, rooms included (+ Grafana link) | everything |
| A roommate | the shared areas and their own room | their own commands, and everything in the areas they see |
| Anyone else (unmapped login, tagged device, no identity) | the shared areas | shared areas |

Rooms (`HES:RM<x>:*`) are private: a bedroom's `MIC`/`LUX` say whether someone's home. The printer
is never writable (its setpoints heat things and stop jobs). PV text is escaped before rendering:
`LCD:MSG` is user-typed and echoes back as `LCD:STAT`.

## Run locally (against sim IOCs)

```
EPICS_CA_SERVER_PORT=5064 python ioc/puck_ioc.py --sim      # pucks + LCDs
EPICS_CA_SERVER_PORT=5076 python ioc/switch_ioc.py --sim    # switch flippers
EPICS_CA_SERVER_PORT=5077 python ioc/tv_ioc.py --sim        # TV (sim driver, writes enabled)
EPICS_CA_ADDR_LIST="127.0.0.1 127.0.0.1:5075 127.0.0.1:5076 127.0.0.1:5077" \
  EPICS_CA_AUTO_ADDR_LIST=no HESTIA_PRINTER_AREA=LR HESTIA_POLICY=bots/policy.yaml \
  HESTIA_GW_SECRET_WEB=dev python gateway/gateway.py
HESTIA_GW_SECRET_WEB=dev python web/pvdash/pv_web.py
# open http://localhost:8097
```
(On Windows PowerShell set each variable with `$env:NAME="..."` first.) Locally there's no
`tailscale serve`, so you're an unknown identity and see the shared areas, and `/watch` says "not
available". To try the watcher locally, send the header `serve` would: give the gateway a policy
with an owner whose `tailscale:` login is made up (e.g. `olive@example`, as in
`gateway/tests/conftest.py`), then `curl -H "Tailscale-User-Login: olive@example"
localhost:8097/api/watch`, or in a browser a header-setting extension, or a small header-injecting
proxy *kept outside the repo*. Anything that sets that header is exactly what serve exists to
prevent, so never run it in front of the deployed pvdash. The sim puck has no
MQTT, so an LCD message ends `unconfirmed`: `LCD:STAT` only echoes on the real puck.

## Deploy (Obelisk)

The compose service `hestia-web` reaches the gateway at `http://hestia-gateway:8098` and publishes
`127.0.0.1:8097` (loopback only). On the host, once:

```
sudo tailscale serve --bg --https=9097 http://127.0.0.1:8097
```

and set `HESTIA_GW_SECRET_WEB` in the gitignored `deploy/.env` (the gateway reads the same one).
Roommates get a *machine share* of the host, and the tailnet policy lets shared users reach only
`tcp:9097`.

Env: `HESTIA_WEB_PORT` (default 8097), `HESTIA_GATEWAY_URL` (default `http://127.0.0.1:8098`),
`HESTIA_GW_SECRET_WEB`.
