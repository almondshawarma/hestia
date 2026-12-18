# Write gateway: one path for every command to a device

**Tier 2:** it decides what other people may do to devices in their own rooms, it runs in
production, and the web, the Discord bot and the MCP all build against it.
**Reviewer (gate before the Obelisk):** Aman.
**Baseline and change control:** approved 2026-12-05 and kept under configuration control in
Aman's private homelab repo (baseline commit `69f34ab`, amendments up to `8a6adf0`), then moved here
on 2026-12-06 so every contributor's Claude designs against the same decisions. From now on a
change is a **pull request Aman reviews**, with the reason in its description (NASA SE Handbook
§6.5). Paths are relative to this repo. People are named by role (owner, roommate), not by name.
**Status:** need and acceptance check drafted by Claude, **reviewed by Aman 2026-12-05** with the
changes in "Decisions" below. Sections 3–8 drafted by Claude, **approved by Aman 2026-12-05**,
then amended the same day by the standards check (§9), which added R15–R17 and reworded
R3/R8/R12/R13, and by the as-built amendments in §10.

## 1. Need and ConOps

**Need.** Each person in the apartment can see and control what is theirs (the shared areas and
their own room) from whichever front-end they use (web, Discord, Claude). Every command to a
device is checked by one policy, paced so the hardware can't be hurt, and recorded against the
person who sent it. That way the house opens to four users without Aman approving routine
commands or trusting anyone's client.

**Today (what goes wrong).** Each front-end does its own checks: the bot reads `policy.yaml` and
spaces writes 3 s apart; the web uses `writable_names()` + an owner list and doesn't space writes;
the MCP uses an env-var glob. Nobody records who did what. No IOC enforces an `.acf`, so CA is
open to anyone who can reach its ports.

**Normal.** A roommate taps their room's fan on the web → the gateway resolves their Tailscale
login to a person → checks the policy (their room: allowed) → queues the write behind any other
switch write → writes `:VAL` → waits for `:RBV` → logs it → the web shows the readback.

**Off-normal.**
| Situation | What should happen |
|---|---|
| Out of scope (someone else's room, the printer) | Refused with a reason, logged |
| Unknown identity (no login, tagged device, unmapped login) | Shared areas only, same as today |
| A burst (double-tap, an automation loop) | Queued and spaced; never two servos on one rail at once |
| Device doesn't confirm in time | Reported as "unconfirmed", never as success |
| IOC down | Refused fast with "device offline"; doesn't hold up other writes |
| Gateway down or its policy unreadable | Every write refused (fail closed); reads keep working |

## 2. Acceptance check

Each item is verified by a scripted test against the sim IOCs unless marked otherwise.

1. **One path.** With the gateway stopped, a write from the web, the bot and the MCP each fails
   within 2 s with "control unavailable", and reads keep working. *Inspection:* none of the three
   front-ends contains its own CA write.
2. **Identity.** The web gets the person from `tailscale serve`, the bot from the Discord user id,
   the MCP from a per-person token, and all three resolve to the same person in one policy file.
   An identity that maps to nobody gets the shared-area policy.
3. **One policy.** A table of at least 20 (person, PV, expected verdict) rows, covering the owner,
   each roommate, an unknown identity, shared areas, their own room, someone else's room and the
   printer, gives the expected verdict for every row, through both the web and the bot.
4. **Read privacy.** A roommate's view lists the shared areas and their own room, and never
   another room (checked for every roommate × every other room). Owners see every room (admin
   and debugging). Rooms matter because pucks there record sound and light levels.
5. **Hardware pacing.** Ten switch writes sent within 1 s land at least 3.0 s apart (log
   timestamps), in order, none lost. TV key presses are paced by a separate parameter,
   `TV_KEY_GAP_S`, whose value is set by the key-timing experiment below, not guessed.
6. **Readback, not echo.** Every write's response says `confirmed` (with the `:RBV` value) or
   `unconfirmed` after a per-class timeout (switch 5 s, TV 8 s, LCD 5 s). No response reports
   success from the command alone.
7. **The changelog.** 100 % of attempts in the test run (ok, refused, error, unconfirmed) appear
   in the log with time, person, front-end, PV, value, verdict and readback, and the log survives
   a gateway restart. Each person can read the entries they're allowed to see (rule in
   "Decisions"): a roommate's view never contains an entry for another roommate's room.
8. **Fail closed.** With the policy file missing or invalid, every write is refused and the
   gateway says why.

## Decisions (Aman, 2026-12-05 review)

- **Owners see everything**, rooms included, for admin and debugging.
- **Out-of-scope requests are refused and logged**, from every front-end. No approval routing
  for now; revisit once we see how they actually happen. (The bot's existing approval flow is
  a separate question for when the bot moves onto the gateway.)
- **MCP is in v1.**
- **TV key pacing is a parameter** (`TV_KEY_GAP_S`), not a fixed limit. See the experiment below.
- **The log** (proposed by Claude, to confirm):
  - **Store:** an append-only SQLite table in a named volume, written only by the gateway. It's
    an event log, not a time series, so not InfluxDB (CLAUDE.md: right data, right store).
    SQLite survives restarts, is one file to back up, and answers "what did X do" or "what
    happened in RMB" with one query.
  - **Who reads what:** an entry is visible to you if you sent it, or if its PV is visible to
    you (the same rule as reads in item 4). So owners see everything; a roommate sees their own
    actions, everything in their room (including the owner's actions there), and shared areas
    (who turned the TV on). Nobody sees entries about another roommate's room.
  - **Served by** the gateway (`GET /log`, filtered by that rule) and shown on the web.
  - **Retention:** keep everything for now (a few KB a day); revisit if it grows.

## Experiment: fastest reliable TV key gap

`KEY:VAL` has no readback (Samsung keys are `Quality.NONE`), so the gap can't be tuned by
watching a PV. Find the smallest gap at which the TV never drops or reorders a key:
type known strings into the YouTube search box at decreasing gaps, read what landed (by eye, a
screenshot, or the app's own state if the driver exposes it), and plot dropped keys vs gap.
Set `TV_KEY_GAP_S` from the knee of that curve plus a margin.

It feeds a later project: typing a search string by moving across the on-screen keyboard. That's
a shortest-path problem on the keyboard's grid (Dijkstra, or BFS when every press costs the
same); time ≈ presses × `TV_KEY_GAP_S`. First check whether the Samsung driver can send text
directly (some WebSocket remotes have a text-input command); if it can, that beats any path.

## 3. Requirements

Each traces to an acceptance item (A1–A8 = section 2, items 1–8). Verification uses NASA's four
methods: T = test, A = analysis, I = inspection, D = demonstration (SE Handbook §5.3).

| ID | The gateway shall… | Rationale | Ver. | Source |
|---|---|---|---|---|
| R1 | be the only path by which the web, bot and MCP write a PV; they hold no CA write of their own | one policy, one pacing queue, one log | T, I | A1 |
| R2 | resolve every request to exactly one person, or `unknown`, from: the `tailscale serve` login (web), the Discord user id (bot), a per-person bearer token (MCP) | a verdict needs a person | T | A2 |
| R3 | give the same verdict for the same person, PV and value, whichever front-end sent it | no drift between front-ends | T | A3 |
| R4 | serve PV reads filtered per person: owners all; others shared areas + their own room | rooms hold sound/light data | T | A4 |
| R5 | space switch writes ≥ 3.0 s apart across all front-ends, first-in first-out, none dropped | servos on one 5 V rail brown out the ESP32 | T | A5 |
| R6 | space TV key writes by `TV_KEY_GAP_S`, set by config, not code | value comes from the key-timing experiment | T, I | A5 |
| R7 | answer every write `confirmed` (+ `:RBV`), `unconfirmed` after its class timeout (switch 5 s, TV 8 s, LCD 5 s), `sent` for PVs with no readback (`KEY:VAL`), or `refused`/`error` with a reason | never report success from the command alone | T | A6 |
| R8 | record every attempt durably before answering, with time, person, front-end, PV, value, verdict, readback and the readback's quality (alarm severity) | the changelog; ITER [R71]: every value carries a timestamp and a quality flag | T | A7 |
| R9 | serve log entries per person: one you sent, or whose PV is visible to you | same rule as R4, no second policy | T | A7 |
| R10 | refuse every write while its policy file is missing or invalid, and say why | fail closed | T | A8 |
| R11 | let front-ends tell "gateway down" within 2 s, while their reads keep working from the last snapshot | control loss must be visible, not silent | D | A1 |
| R12a | be unreachable from any host but the Obelisk | a forged identity claim must not reach it | T | A2 |
| R12b | refuse any request that doesn't carry a valid front-end credential | only authenticated front-ends may claim who a user is | T | A2 |
| R13 | add ≤ 100 ms (p95) to a write, not counting pacing and the device's own settle time | the gateway must not be what feels slow | T | §5 |
| R14 | refuse a person's writes past 20 per minute | an automation or MCP loop can't flap a servo | T | hazards |
| R15 | **(switch-plate firmware, not the gateway)** never drive a plate's two servos at the same time, whatever arrives over MQTT or in what order | the brownout is equipment protection; ITER keeps it at the device, independent of central control ([R15], [R77], three tiers §2.2) | D | hazards |
| R16 | report its own status as fully, partly or not operational, with the reason | ITER [R92]; front-ends and alarms need one answer | T | A1 |
| R17 | raise a Discord alarm within 2 min of becoming not operational, stating the action ("control is down; hand switches work; check `docker compose ps`") | ITER [R362]: every alarm has a defined action | T | A1 |

## 4. Alternatives

Criteria and weights, set before scoring: **one enforced path** 30 % · **pacing across
front-ends** 20 % · **identity fidelity** 15 % · **effort** 15 % · **protects people's own
CA scripts** 10 % · **operational risk** (new single point of failure, moving parts) 10 %.
Scores 1–5, higher is better.

| Option | Path | Pacing | Identity | Effort | CA scripts | Risk | **Weighted** |
|---|---|---|---|---|---|---|---|
| **A. Gateway service**: one container owns the CA client, policy, queue and log; front-ends call it over loopback HTTP | 5 | 5 | 5 | 3 | 1 | 3 | **4.10** |
| B. Shared library each front-end imports (policy + pacing + log in-process) | 2 | 2 | 4 | 4 | 1 | 4 | 2.70 |
| C. CA gateway / IOC access hook with `.acf` rules (EPICS-native) | 4 | 1 | 2 | 2 | 5 | 3 | 2.80 |

- **B** can't pace across processes without a shared lock, and nothing stops a front-end
  skipping the library, so "one path" is a convention, not a fact.
- **C** is how a facility protects Channel Access, and the only option that covers a roommate's
  own `caput`. But CA's username is whatever the client claims, it has no pacing and no
  readback confirmation, and it doesn't know Discord or Tailscale identities.

**Decision: A.** **Sensitivity:** C overtakes A only if "protects people's own CA scripts" carries
more than about 32 % of the weight (the others scaled down). That will become true the day
roommates write CA clients, so C isn't rejected, it's **later**: add caproto's per-channel access
hook, with rules generated from the same policy file, as a second layer under A.

## 5. Budget: latency per write

| Term | Typical | Notes |
|---|---|---|
| Front-end → gateway (loopback HTTP) | ~1 ms | measure (R13) |
| Policy check + log append (SQLite) | < 5 ms | measure |
| Pacing queue wait | 0–3 s (switch), 0–`TV_KEY_GAP_S` (keys), 0 (others) | only when writes collide |
| CA put | ~ms on the host | measure |
| Device settle until `:RBV` | switch: servo + MQTT echo, ~1–2 s (measure); TV 1.5–4 s (driver docstring) | dominant |

**Dominant term:** the device's own settle time, then pacing when writes collide. The gateway's
own share is a few ms, which is why R13 can be strict. The web's current 1.5 s poll stops
mattering for writes, because the gateway waits on the readback itself.

## 6. Hazards and failure modes

**Top-down.**
- **People:** the real hazard is **privacy**. Room pucks record sound and light, so a leak says
  who's home and when. There's no electrical hazard: the flippers move the wall switch
  mechanically and never touch mains, and the switch still works by hand (the servo detaches).
- **Equipment:** two servos moving at once on one 5 V rail resets the ESP32. A write loop wears
  out servos. Raw TV codes can open the service menu (already blocked in the web). The printer
  heats things.
- **Data:** a lost or tampered log; front-ends drifting from the policy.

**Safe state:** writes refused, devices stay where they are, and every switch still works by hand.
Every protection here is software-only. That is acceptable **only** because nothing behind the
gateway carries an energy hazard. The printer stays out of the writable set until it has its own
interlock design: ITER keeps interlock and safety I&C in their own tiers, independent of
conventional control (PCDH §2.2 pp. 13–15; R269 p. 57). ITER's protection does run in software,
but on dedicated safety PLCs built to IEC 61508 (R352 p. 60), never in the control system's
software, and the gateway *is* that control software.

**FMEA**

| Part | Failure mode | Effect | Cause | Detection | Sev. | Mitigation |
|---|---|---|---|---|---|---|
| Identity | wrong person accepted | privacy breach, unauthorised control | web reachable outside `serve`; service secret leaked | post-deploy forged-header check; R12 | High | loopback bind; secrets in `.env`; re-check after any port change |
| Policy file | invalid after an edit | — (if fail-open: everyone gets everything) | typo | startup validation | High | R10 fail closed; validate in CI |
| Policy | bot and gateway disagree | different answers per front-end | bot keeps its own check | A3 table through both | Med | bot calls the gateway; delete its local check |
| Pacing queue | bypassed | brownout, ESP32 reboot | a front-end or script writes CA directly, or MQTT is published by hand | `:RBV` drops; inspection | Med | **R15: one queued servo script per plate in the firmware** (today `flip_a_*` and `flip_b_*` can run together); R1; later the access hook (option C) |
| Pacing queue | worker dies | all switch writes hang | unhandled exception | queue age > 30 s turns the health check red | Med | supervised worker; per-item timeout |
| CA client | search thread dies | writes and reads time out | caproto `CaprotoTimeoutError` (known gotcha) | no good read in N s | Med | reuse `pv_web.py`'s Context-rebuild watchdog |
| Log | can't write (disk full, locked) | an action goes unrecorded | disk, a stray lock | append fails | Med | **refuse the write** (no log, no action); open risk below |
| Automation | MCP or rule loop | servo wear, annoyance | model retry loop | rate in the log | Low–Med | R14 per-person limit |
| Gateway | down | no remote control | crash, bad deploy | R11 | Low | Docker restart; hand switches; Discord says "unavailable" |

## 7. Interfaces

| Boundary | Protocol, units, limits | Who may change it |
|---|---|---|
| Front-end → gateway | HTTP on `127.0.0.1:8098`; `POST /write {pv, value}`, `GET /pvs`, `GET /whoami`, `GET /log`, `GET /health` (the only one without a credential). Each front-end sends its service secret plus who the user is: the web forwards the `serve` login, the bot the Discord id, and the MCP passes the person's own bearer token through (the gateway checks it, so the MCP isn't trusted with identity) | Aman, by PR |
| Gateway → IOCs | Channel Access, unchanged; limits and units are whatever each IOC defines | IOC owners, by PR |
| Policy file | `bots/policy.yaml` gains `people: {<name>: {tailscale, discord, mcp_token_sha256, rooms, owner}}`; roles and scopes as today. Token hashes, never tokens. Mounted into the gateway as its directory (`bots/` → `/policy`), not as a single file | Aman only |
| Log | SQLite `log(id, ts_utc, person, frontend, pv, value, verdict, reason, rbv, rbv_severity, rbv_ts)`; verdict ∈ pending, confirmed, unconfirmed, sent, refused, error | Aman, by PR (schema migration) |
| Web page ↔ web server | unchanged JSON shapes, so `index.html` keeps working while its data moves behind the gateway | Aman, by PR |

**Trust boundary, stated plainly:** the gateway trusts a front-end's claim of who the web or
Discord user is, because the front-end authenticated them (`serve`, Discord). That claim is only
accepted with the front-end's service secret, over loopback. The MCP is the exception: it holds
no trusted claim, and the gateway checks the person's own token.

## 8. Verification plan and review gate

| Req. | Step | Expected | Evidence |
|---|---|---|---|
| R1, R11 | stop the gateway; write from each front-end; read from the web | 3 × "control unavailable" ≤ 2 s; reads still update | test log |
| R2, R3 | run the ≥ 20-row verdict table through the web and the bot | every row matches, both paths | `gateway/tests/test_policy.py`, `test_frontends.py` |
| R4, R9 | for each roommate × other room: `/pvs` and `/log` | zero entries from the other room | `test_privacy.py` |
| R5 | 10 switch writes within 1 s | gaps ≥ 3.0 s, in order, 10/10 landed | log timestamps |
| R6 | set `TV_KEY_GAP_S` in config; send 5 keys | gaps = the setting ± 50 ms | log timestamps |
| R7 | one write per class against the sim IOCs, plus a stalled IOC | confirmed / sent / unconfirmed at the timeout | `test_devices.py` |
| R8 | kill the gateway mid-run; restart | every attempt from before the kill is present | `test_devices.py::test_log_survives_a_kill` |
| R10 | start with a broken policy file | all writes refused with the reason | `test_safety.py` |
| R12a | from the LAN and the tailnet: connect to the gateway port | refused at connect | post-deploy check |
| R12b | on the host: a write with no or a wrong front-end credential | 401, logged | `test_safety.py`; post-deploy check 2026-12-05 |
| R13 | 100 writes to a PV with no pacing | gateway share ≤ 100 ms at p95 | timing in the log |
| R14 | 25 writes in a minute from one person | the last 5 refused, logged | `test_safety.py` |
| R15 | on the bench: publish `on` to both gangs of one plate in the same instant | the second servo starts only after the first returns to centre; no ESP32 reset | bench note + video, `firmware/switch-flipper/` |
| R16 | stop the CA client, then the log store | `/health` goes partly, then not operational, each with its reason | `test_safety.py` |
| R17 | hold the gateway not operational for 2 min | one Discord alarm with the action text | `alarms/tests/test_gateway_watch.py`; then once on the live system, an #alerts message |

**Review gate:** Aman reviews this document before anything reaches the Obelisk, and again with
the test evidence before the bot and the web are switched over to the gateway.

The two gates map onto NASA's life-cycle reviews (SE Handbook §6.7): this design review plays
the part of PDR/CDR, and the test-evidence review before switch-over plays TRR/ORR.

**Open risks for that review**, written as scenarios with likelihood (L) and consequence (C),
each Low/Med/High (SE Handbook §6.4):

| # | Scenario | L | C | Handling |
|---|---|---|---|---|
| 1 | Someone with CA access `caput`s around the gateway (no IOC enforces access yet) | Low today (only Aman's devices reach CA); Med once roommates get CA | Med | Accept now; add the access hook (option C) before any roommate gets CA |
| 2 | A full disk or a locked log stops all remote control ("no log, no action") | Low | Med (hand switches still work) | Accept; R16/R17 make it visible. Aman may prefer availability over the audit |
| 3 | A roommate learns from the log that owners see their room, and trust suffers | Med | Med | Tell them first (Decisions) |
| 4 | The policy file (people, rooms, token hashes) leaks | Low | High | Gitignored, example committed; hashes, never tokens |
| 5 | Two servos move together via a path the gateway can't see | Med until R15 ships | Med (ESP32 reset, no damage) | R15 in firmware; gateway pacing stays as a second layer |

## 9. Standards check (2026-12-05)

Checked against the NASA *Systems Engineering Handbook*, NASA/SP-2016-6105 Rev 2, and the ITER
*Plant Control Design Handbook*, ITR-23-009 (2023-09-08). Section numbers come from the
engineering-design skill's source map; ITER rule IDs from `docs/ITER-PCDH.md`, which was written
from the PCDH itself. This is a self-check against two handbooks, not a certification.

**Already agrees**

| Practice | Where it's asked for | Here |
|---|---|---|
| ConOps with normal and off-normal operation | NASA §4.1 | §1 |
| Requirements with rationale and a verification method | NASA §4.2, App. C | §3 |
| Criteria and weights fixed before scoring; sensitivity; a decision report | NASA §6.8 | §4 |
| Interfaces written down, with who may change each | NASA §6.3; PCDH ch. 5 | §7 |
| Verification matrix, requirement → step → evidence | NASA §5.3, App. D | §8 |
| Control vs interlock vs safety kept apart; Hestia never claims the safety tier | PCDH §2.2, ch. 6–7 | §6 |
| Safe without the central system: gateway down leaves devices where they are, switches work by hand | PCDH [R77] | §6 safe state |

**Changed by this check**

| Finding | Source | Change |
|---|---|---|
| Servo brownout protection lived only in the gateway; the firmware lets both servos run at once | PCDH [R15], [R77], §2.2 (investment protection independent of conventional control) | New R15 on the firmware; the gateway's pacing becomes the second layer |
| "Measurement" isn't one of NASA's four verification methods | NASA §5.3 | R13 → Test |
| R3, R8, R12 named a design (one function, SQLite, loopback) instead of a need | NASA App. C (requirements free of implementation) | Reworded; R12 split into R12a/R12b, one requirement each |
| Log entries lacked the readback's quality | PCDH [R71] | Added to R8 and the schema |
| No self-status | PCDH [R92] | New R16 |
| The "gateway down" alarm had no defined action | PCDH [R362] | New R17 |
| Open risks had no likelihood or consequence | NASA §6.4 | Risk table |

**Deviations, recorded rather than hidden** (PCDH ch. 8 separates a deviation, agreed in advance,
from a non-conformance, found afterwards. These are deviations.)

1. Until R15 ships, equipment protection (servo pacing) is software in the central system.
2. A hand-flipped switch can't be reported as local control (PCDH [R123]–[R125]): the flippers
   are open-loop with no current sense, so `:RBV` can't see it.
3. Channel Access is not access-controlled yet (open risk 1).

**Gaps that need a decision from Aman**

- **Validation is partly open** (NASA §5.4: did we build the *right* thing, not just build it right).
  Every check in §2 is verification. **2026-12-05:** Aman reports the roommates are on board with
  the concept "for now". That is informal agreement to the ConOps (NASA §4.1 stakeholder
  expectations), not a list of their expectations. Still open: after switch-over, two roommates use
  it for a week, and we ask what they tried that didn't work. Record what they say here.
- ~~**This document isn't under configuration control**~~ **Resolved 2026-12-05:** baselined in the
  private homelab repo; **moved to this public repo 2026-12-06** (`docs/design/`), where changes go
  through reviewed pull requests (see the header).

## 10. As-built amendments (after the baseline)

Changes found while building and deploying (2026-12-05). None changes a requirement's intent; each
is either a detail the design left open or a correction to match what was built and tested.

| Change | Where | Why |
|---|---|---|
| Verdict words are `confirmed`, `unconfirmed`, `sent`, `refused`, `error`, plus `pending` while a write is in flight. "ok" (A7, §7) is `confirmed` | §7 Log | R7's own words; `pending` is how R8's "recorded before answering" shows in the table. A row left `pending` means the gateway died mid-write |
| New `GET /whoami` | §7 | Front-ends need the person's name, owner flag and rooms (the web's nav, the bot's "my room") without a second copy of the policy |
| Port 8098 | §7 | 8099 was already the Helios admin panel |
| The policy is mounted as a directory | §7 Policy file | A single-file bind mount pins the inode, so an editor that saves by replacing the file leaves the gateway reading the old one forever. The gateway re-reads the file when its mtime changes |
| R14's limiter is a sliding log of **allowed** writes per person | R14 | Limits actuations exactly (servo wear is per actuation); no fixed-window burst at the boundary; a refused write doesn't count, so a person isn't locked out longer for retrying |
| R17 lives in the alarm bot (`alarms/alarm_bot.py`, `GatewayWatch`), polling `/health` | R17 | The bot already posts to #alerts. Not operational for 60 s → one critical alarm with the reason and the action; `partly` → a warning, escalated if it becomes `not`; an unreachable gateway counts as `not`; recovery always posts. **Limit:** it runs on the same host, so it can't report the host itself going down |
| The changelog is backed up as daily consistent snapshots | §7 Log, Decisions (retention) | The gateway writes `snapshots/gateway-YYYY-MM-DD.db` once a UTC day with SQLite's backup API, keeps 7. The server's weekly encrypted offsite backup (Sundays) already copies every `hestia_*` volume, snapshots included. A file copy of the live WAL database can catch a checkpoint half-done; the snapshots can't. Worst case on losing the disk: the log since the last Sunday |

