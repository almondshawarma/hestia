# Hestia PV dashboard (`pvdash`)

A live view of every Hestia Channel Access PV (pucks, LCDs, printer, switches, TV), with inline
controls for the everyday actuators, themed to match the Helios homepage. Linked from the homepage
as a service tile.

- `pv_web.py` — stdlib HTTP server. A background thread keeps CA channels open (caproto threading
  client) and refreshes a value cache with each PV's value, units and **alarm severity**;
  `GET /api/pvs` returns it (plus the `writable` allowlist) as JSON, `GET /` serves the page.
  `POST /api/put {pv,value}` writes a setpoint, but **only** PVs `writable_names()` allows
  (anything else 403). Values are checked against the PV's native type: STRING PVs take text up to
  39 bytes, numeric PVs an int, `VOL:STEP` at most ±10, `KEY:VAL` only the generic key names
  (never raw vendor codes like Samsung's `KEY_FACTORY` service menu); anything else 400.
  The allowlist matches by kind in any area: `SW:<LOAD>:VAL`, `TV<n>:{PWR,MUTE,APP,SRC,KEY}:VAL`
  + `VOL:STEP`, `LCD<n>:MSG`. Everything else, including any new device class, is read-only.
- `index.html` — polls `/api/pvs` every 1.5 s and renders PVs grouped by device. Writable PVs sit at
  the top of their card as controls, drawn by signal name: a `:VAL`/`:RBV` pair is a toggle
  (switches, TV power and mute), `VOL:STEP` is − / +, `APP:VAL` / `SRC:VAL` are pickers (apps from
  `TV1:APPS`), `KEY:VAL` is a remote keypad, `LCD<n>:MSG` is a text box (32 chars, the display's
  width). **Every control shows the readback, never its own command**, and a readback whose IOC
  says INVALID shows "—" instead of a stale 0. MINOR (last-known) values are tinted amber.
- PV list is **imported from `ioc/*.py`** (`pv_table()`) so there's one source of truth.

## Who sees what (stopgap until the write gateway)

People reach the page through **`tailscale serve`** (HTTPS), never directly. Serve strips any
`Tailscale-User-Login` header the client sends and sets the real one, so the server knows who's
asking. That only holds while serve is the *only* way in, which is why the container publishes
`127.0.0.1:8097` and nothing else.

| Viewer | Sees | Controls |
|---|---|---|
| A login in `HESTIA_WEB_OWNERS` | every area, rooms included, + Grafana link | every writable PV |
| Anyone else (another login, a tagged device, no identity) | shared areas only (no `RM*`) | writable PVs in shared areas |

- Rooms (`HES:RM<x>:*`) are private: a bedroom's `MIC`/`LUX` say whether someone's home.
- **Fail closed:** with `HESTIA_WEB_OWNERS` unset, nobody is an owner.
- `GET /api/whoami` reports what the server decided. `PUT`s are logged with the login.
- Next step (the write gateway): map each login to its room so roommates see and control their own,
  with the same policy the Discord bot uses (`bots/policy.yaml`).

The printer is never writable here (its setpoints heat things and stop jobs). PV text is escaped
before rendering: `LCD:MSG` is user-typed and echoes back as `LCD:STAT`.

## Run locally (against sim IOCs)

Give each sim IOC its deployed CA port so they can share loopback, then list every port:

```
EPICS_CA_SERVER_PORT=5064 python ioc/puck_ioc.py --sim      # pucks + LCDs
EPICS_CA_SERVER_PORT=5076 python ioc/switch_ioc.py --sim    # switch flippers
EPICS_CA_SERVER_PORT=5077 python ioc/tv_ioc.py --sim        # TV (sim driver, writes enabled)
EPICS_CA_ADDR_LIST="127.0.0.1 127.0.0.1:5075 127.0.0.1:5076 127.0.0.1:5077" \
  EPICS_CA_AUTO_ADDR_LIST=no HESTIA_PRINTER_AREA=LR python web/pvdash/pv_web.py
# open http://localhost:8097
```
(On Windows PowerShell set each variable with `$env:NAME="..."` first.) The sim puck has no MQTT,
so an LCD message reaches `LCD:MSG` but `LCD:STAT` only echoes on the real puck.

## Deploy (Obelisk)

Built from the repo root (see `Dockerfile`) so `ioc/` is available for the PV list. The compose
service `hestia-web` sets `EPICS_CA_ADDR_LIST=192.168.8.10` to reach the IOC on the Mango LAN and
publishes `127.0.0.1:8097` (loopback only). On the host, once:

```
sudo tailscale serve --bg --https=9097 http://127.0.0.1:8097
```

and set `HESTIA_WEB_OWNERS=<your tailscale login>` in the gitignored `deploy/.env`. Roommates get a
*machine share* of the host, and the tailnet policy lets shared users reach only `tcp:9097`.

Env: `HESTIA_WEB_PORT` (default 8097), `HESTIA_WEB_POLL` (seconds, default 1.5),
`HESTIA_WEB_REBUILD` (seconds with no good read before the CA client is rebuilt, default 60),
`EPICS_CA_ADDR_LIST` (where the IOC advertises).

**Self-healing CA client.** If a circuit is slow to open (e.g. the host stalls), caproto's internal
`search` thread can die on an uncaught `CaprotoTimeoutError`. After that, any PV that disconnects
stays disconnected. The poller watches for that (and for "nothing read OK in `HESTIA_WEB_REBUILD`
s") and rebuilds the Context instead of waiting for a container restart. Reads are sequential, so
the poller skips channels with no circuit instead of waiting 1 s on each: otherwise one IOC being
down (the printer's 20 PVs) delays every other readback by ~20 s.
