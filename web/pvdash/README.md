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
  - `GET /api/log` → the changelog entries this person may see. `GET /api/whoami` → login, owner.
- `index.html`: polls `/api/pvs` every 1.5 s and renders PVs grouped by device. Writable PVs sit at
  the top of their card as controls, drawn by signal name: a `:VAL`/`:RBV` pair is a toggle
  (switches, TV power and mute, light and fan power, fan oscillation; `PWR` comes first),
  `VOL:STEP` is − / +, `APP:VAL` / `SRC:VAL` / fan `MODE:VAL` are pickers (apps from `TV1:APPS`),
  `KEY:VAL` is a remote keypad, `LCD<n>:MSG` is a text box (32 chars, the display's width), light
  `BRT:VAL` is a 1–100 slider that writes once on release (not on every step of a drag: the gateway
  rate-limits each person), and fan `SPD:VAL` / `TMR:VAL` are buttons 1..the device's own `SPD:MAX`
  / `TMR:MAX`, with no timer "cancel" (only the fan's button may cancel it, design D9). **Every control shows the readback, never its own command**, and a readback whose IOC
  says INVALID shows "—" instead of a stale 0. MINOR (last-known) values are tinted amber.
  "Recent commands" shows the log; hover a row for the reason.
- **Pictures.** A card whose device has a screen or a camera (the TV, the printer) gets a
  `SCREEN`/`CAM` bar with a button that takes one fresh picture and shows it in the card (click it
  for full size). It's drawn only for the devices the gateway lists in `snapshots`, which is empty
  for an unnamed visitor, since every picture is a log row under someone's name. Nothing refreshes
  by itself: each look is a click, and counts against the person's 30 a minute.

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
`tailscale serve`, so you're an unknown identity and see the shared areas. The sim puck has no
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
