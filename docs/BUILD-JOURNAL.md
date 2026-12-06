# Hestia build journal

Chronological log of decisions, dead-ends, and aha-moments — the narrative spine for the
eventual video. **Write the failures down**; they're the story, and you won't remember them
later. One dated entry per work session. Keep money-shot ideas in the sidebar as you go.

Format per entry: **what I set out to do → what happened → what I'd tell the camera.**

---

## Money-shot capture list (film these when they happen)
- [ ] first `camonitor HES:LR:BME1:TEMP` value scrolling live
- [ ] first closed-loop settling curve (humidifier RH → setpoint)
- [ ] the curtain opening on its own at sunrise
- [ ] the Phoebus apartment OPI going live
- [ ] a roommate's puck appearing in the shared Grafana dashboard
- [ ] the switch-flipper throwing the toggle for the first time

---

## 2026-09-01 — Repo scaffold + architecture decided
**Set out to:** stand up the repo and lock the big decisions before ordering/building.
**Happened:** chose one monorepo (subsystems as subdirs, not 4 repos — they share the PV
namespace, IOCs, bridge). Settled the five-layer stack; confirmed the ESP32 is a *device*, not
an IOC (IOCs run centrally in Docker, can migrate to per-room Pis later for free via CA).
Wrote the PV namespace (`docs/NAMING.md`) — private rooms keyed by occupant so access-security
is one rule per person. Decided EPICS access-security does the authz; the MCP layer stays thin.
**Tell the camera:** "Before a single wire, you name things — in a control system the name *is*
the API." (The EPICS 'unified meaning' point.)

## 2026-09-04 — Backend live on the Obelisk; full chain proven
**Set out to:** stand up broker + IOC + historian and prove data flows, before the pucks arrive.
**Happened:** deployed `hestia-mqtt` (Mosquitto), `hestia-ioc-puck` (caproto), and
`hestia-ca2influx` (→ InfluxDB `hestia` bucket) as compose services on the Obelisk. Verified
end-to-end by *simulating a puck* with `mosquitto_pub` — `caproto-get` reflected the value and
it landed in InfluxDB. Three real bugs, all now in `CLAUDE.md`'s gotchas:
(1) CA is case-sensitive and caproto uses the attribute name as the PV suffix → served
`:temp` while everything searched `:TEMP`; pinned `name="TEMP"`. (2) caproto holds
subscriptions + callbacks **weakly** → the bridge silently archived nothing until we kept
strong refs. (3) `PYTHONUNBUFFERED` + the blessed `run(startup_hook=...)` pattern.
Also learned the network reality: Velocity (managed Wi-Fi) isolates clients, so the pucks
need our own router; broker is bound loopback-only until then.
**Tell the camera:** "A control system is a pile of small, boring contracts — a PV name, a
callback reference, a bound interface. Get one wrong and nothing moves, and none of it is the
physics. That discipline *is* the job." (Great cold-open for the EPICS episode.)

## 2026-12-06 — TV search: the IOC sets the limits, the gateway walks, the screen confirms
**Set out to:** let anyone type a YouTube search from the web or the MCP, after session 1 showed
the TV ignores network text and the query has to be walked across YouTube's on-screen keyboard.
**Happened:** the plan (`docs/design/tv-search.md`) was baselined at phase 0 (PR #8), then revised
before touching the TV. The gateway's worker types by dead reckoning, homing to a measured corner
after each word. The TV IOC gates every key, with a key budget and timers so a stuck or looping
worker can't keep pressing. One screenshot before `enter` and one after confirm the query, read
offline with Tesseract. The design has 7 PVs instead of 10, and 2 screenshots per search instead
of ~10. A probe checks whether the TV even reports a person using the physical remote.
Aman's review of that revision (PR #12) caught that typing a letter *is* an `enter`, so a dropped
arrow mid-word could press one off the keyboard with nobody looking. Revision 1.1 makes the planner
keep a key's margin from edges that lead off the keyboard, has the IOC launch YouTube itself rather
than walk the home row, and looks three times instead of two.
**Tell the camera:** "A key press on a TV returns nothing. So you keep a model of where you think
you are, and you never press `enter` on the model alone: you look first. And when every letter is an
`enter`, you plan paths where being wrong by one key is still safe."

<!-- next entry above this line -->
