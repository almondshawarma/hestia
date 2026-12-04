# Hestia PV dashboard (`pvdash`)

A live, read-only view of every Hestia Channel Access PV, themed to match the Helios homepage.
Linked from the homepage as a service tile.

- `pv_web.py` — stdlib HTTP server. A background thread keeps CA channels open (caproto threading
  client) and refreshes a value cache; `GET /api/pvs` returns it (plus a `writable` allowlist) as
  JSON, `GET /` serves the page. `POST /api/put {pv,value}` writes a setpoint — but **only** PVs on
  the allowlist (`:SW:…:VAL` switch flippers); anything else is refused 403.
- `index.html` — polls `/api/pvs` every 1.5 s and renders PVs grouped by device, with per-value
  freshness/connection dots. Mostly read-only; switch setpoints render as an inline toggle that
  reflects the paired `:RBV` readback and `POST`s the opposite on click.
- PV list is **imported from `ioc/*.py`** (`pv_table()`) so there's one source of truth.

> **Control has no auth of its own** — real authorization is Channel Access access-security
> (`deploy/*.acf`). Keep this server on the trusted LAN/tailnet, and the allowlist tight.

## Run locally (against a sim IOC)

```
python ioc/switch_ioc.py --sim                     # terminal 1 (serves HES:LR:SW:LIGHT + the toggle)
EPICS_CA_ADDR_LIST=127.0.0.1 HESTIA_WEB_PORT=8097 python web/pvdash/pv_web.py   # terminal 2
# open http://localhost:8097  — the LR › SW card has a live toggle
```
(Run one IOC at a time on loopback — several caproto servers on the same interface collide.)

## Deploy (Obelisk)

Built from the repo root (see `Dockerfile`) so `ioc/` is available for the PV list. The compose
service `hestia-web` sets `EPICS_CA_ADDR_LIST=192.168.8.10` to reach the IOC on the Mango LAN and
publishes `:8097`. Add a tile to `helios/stack/homepage` pointing at it.

Env: `HESTIA_WEB_PORT` (default 8097), `HESTIA_WEB_POLL` (seconds, default 1.5),
`HESTIA_WEB_REBUILD` (seconds with no good read before the CA client is rebuilt, default 60),
`EPICS_CA_ADDR_LIST` (where the IOC advertises).

**Self-healing CA client.** If a circuit is slow to open (e.g. the host stalls), caproto's internal
`search` thread can die on an uncaught `CaprotoTimeoutError`. After that, any PV that disconnects
stays disconnected. The poller watches for that (and for "nothing read OK in `HESTIA_WEB_REBUILD`
s") and rebuilds the Context instead of waiting for a container restart.
