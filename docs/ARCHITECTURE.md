# Hestia architecture

## The five layers

```
┌─ INTERFACE ── web dashboard · Discord bot · hestia MCP (each person's own Claude) ·
│               Grafana · Tkinter GUI · Phoebus OPI (planned)
│                     ▲  HTTP: one identity per request
┌─ SERVICES ─── write gateway (policy, pacing, readback, changelog) ·
│               ca2influx (camonitor → InfluxDB `hestia` bucket) → Grafana ·
│               alarm bot → Discord #alerts · (optional) EPICS Archiver Appliance
│                     ▲  Channel Access
┌─ CONTROL ──── caproto soft IOCs, one per device class  ← THE EPICS LAYER
│               serve PVs (see docs/NAMING.md); about devices, never about people
│                     ▲  device support (MQTT subscribe/publish)
┌─ FIELD BUS ── Mosquitto (MQTT) on the Obelisk · ESP-NOW for battery nodes
│                     ▲  publish/subscribe
└─ FIELD ────── ESP32 nodes running ESPHome · Shelly relays · TMC2209 steppers · servos
```

### Why the ESP32 is not an IOC
EPICS base targets Linux/RTEMS; caproto is Python. Neither runs on a bare ESP32, and the
CA-on-microcontroller experiments aren't trustworthy. So the ESP32 is the **device**, the
soft IOC is its **driver** — exactly how a facility integrates cheap PLCs/Arduinos behind a
field bus. IOCs run centrally (Docker on the Obelisk). Channel Access is
location-transparent, so any IOC can later move to a per-room Pi with **no client changes** —
that's the whole benefit of the EPICS model.

## How it joins Helios

Hestia is another *domain* of Helios, the same way `car-daq`/`ionosphere` feed it:

| Piece            | Helios integration                                                        |
|------------------|---------------------------------------------------------------------------|
| MQTT broker      | new `hestia-mqtt` (Mosquitto) compose service                             |
| IOCs             | new `hestia-ioc-*` compose services                                       |
| Time-series      | `ca2influx` → new InfluxDB **`hestia`** bucket → Grafana dashboard        |
| AI               | thin **`hestia` MCP**, through the write gateway (`mcp/README.md`)        |
| Anomalies        | Hyperion's instrument bridge consumes apartment anomalies (as it does DAQ)|
| Alerts           | alarm rules → **Discord #alerts** (`alarms/`)                              |
| Launchpad        | Homepage tile                                                              |

## The roommate boundary  ⚠️

"Access to the homelab" is **two different things**, and only one is shared.

- **Hestia** (this system) → share freely: the repo, the apartment Grafana dashboard, and
  scoped control of rooms.
- **Helios** (health, finances, vault, email, documents) → **never** exposed to roommates.

Mechanics:
1. **Repo** — share now; it's just code/CAD.
2. **Tailscale** — roommates get a **machine share** of the Obelisk (they keep their own
   tailnets and never see the owner's other devices), and the tailnet policy lets shared users
   reach **only** the Hestia dashboard and the Hestia MCP, both behind `tailscale serve`. Never
   the owner's private services, or Grafana (it allows anonymous viewing and holds personal
   dashboards). MQTT and Channel Access stay off the share.
3. **Control, room by room**: the gateway's policy names each person's room (see below).

Transition order: **repo → view dashboard → control own room → shared areas.**

**As built (2026-12-06):** every front-end reads and writes through the **write gateway**
(`gateway/`), which knows who's asking. On the web, `tailscale serve` strips any client-sent
`Tailscale-User-Login` header and sets the real one, and the web listens on loopback only, so
serve is the one way in. The Discord bot names people by their Discord id; the MCP by a personal
token that must belong to the same person as the Tailscale login. Each person sees and controls
the shared areas and their own room; the owner sees every room. Design:
[`docs/design/write-gateway.md`](design/write-gateway.md) and
[`docs/design/remote-mcp.md`](design/remote-mcp.md).

## Authorization: one gateway, thin front-ends

The first plan was Channel Access **access-security** (`.acf`) with a thin MCP calling
`caget`/`caput`. It was dropped (see the gateway design's alternatives): CA identifies a client by
host and OS user, which can't tell a web login or a Discord user apart, and a raw `caput` skips
the things a real device needs (spacing servo moves on one plate's 5 V rail, waiting for the
readback, a log of who did what). So:

- **One gateway** holds the policy (`gateway/access.py` + the private `bots/policy.yaml`),
  the pacing, the readback check and the changelog. Front-ends hold no CA client and no
  permissions of their own; a test fails if one grows a CA client.
- **One shared `hestia` MCP**, thin: each person points their own Claude at it with their own
  token and gets exactly what they'd get on the web, every write in the same log under their
  name. Letting the AI write is the person's own opt-in.
- The IOCs stay the shared source of truth, about devices only.

One line: **EPICS = the control substrate; the gateway = authorization; MCP = the
natural-language bridge.** Never reimplement permissions in a front-end.

## Closed loops (the point of it all)

Actuators are worthless without sensors — value lives in the loop (sense → decide → actuate →
readback confirms). First loops to build:

- **Humidity:** `HES:RMA:BME1:RH` → humidifier plug (on <40%, off >50%).
- **Air:** `HES:*:PM1:UGM3` → purifier fan PWM.
- **Circadian:** `HES:*:LUX1:LUX` + time → globe `BRT` (warm/dim at night).
- **Presence:** `HES:*:PRES1` → lights/fan follow occupancy.
