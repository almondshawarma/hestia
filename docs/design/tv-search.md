# TV search: the TV IOC controls it, the gateway does the walking

**Tier 2:** it presses keys on a device in a shared room, adds signals to the PV namespace, and
changes `gateway/access.py` and the gateway's write path, interfaces every front-end builds against.
**Addendum to** [`write-gateway.md`](write-gateway.md) and [`tv-screenshot.md`](tv-screenshot.md).
**Reviewer (gate before hardware and the Obelisk):** Aman.
**Status:** **new plan, 2026-12-06**, replacing the earlier drafts (they are in this file's git
history). Drafted by Claude from the contributor's direction. The need and the acceptance check are
**drafted by Claude, not yet reviewed**. Values marked **TBD (Ln)** come from the layout survey (§8,
phase 1). Not yet checked against the NASA SE Handbook or the ITER PCDH as a whole; the ITER rules
used are cited where they're used.

**The contributor's direction (2026-12-06):**
1. Build the plan on the principles in `docs/`.
2. **Identify the keyboard's letters and numbers with screenshots before deciding how the keyboard
   is implemented.** That is phase 1 in §8; nothing about the keyboard model is decided before it.
3. **The keyboard walk and the screenshot check live in the gateway; the TV IOC is the controller**
   of that work.

**Carried forward:**
- **Team decisions (2026-12-06):** check by screenshot after each word or every 5 characters,
  whichever comes first; searches may be visible in the changelog under the shared-area rule
  (gateway R9); **a 0.2 s key gap** (agreed with Aman), set as the gateway's
  `HESTIA_TV_KEY_GAP_S`. That lane spaces every TV key, a person's `KEY:VAL` included.
- **Session 1 facts (2026-12-05, Aman's OK, a roommate at the TV):**
  - YouTube's search keyboard ignores WebSocket text (`send_text`);
  - the TV raises no keyboard event (`ms.remote.imeStart`);
  - text sent with no keyboard open is silently dropped;
  - `up`, `enter` and `home` work inside YouTube;
  - the TV drops the first (pairing) WebSocket connection;
  - Search is the top item of YouTube's left sidebar.

  So typing has to be a **walk across YouTube's own keyboard**. A deep link with the search stays
  the better option the day one is documented (§4).

## 0. The principles this plan applies (from `docs/`)

| Principle | Source | Where it lands |
|---|---|---|
| The PV name is the API; decide names first | `NAMING.md` | §7: `SEARCH:*` signals added to `NAMING.md` before any IOC code |
| Setpoint/readback: never trust a command without the readback | `NAMING.md`, `CLAUDE.md` | `SEARCH:VAL` gets a real `SEARCH:RBV`: the text a screenshot read from the box |
| Every value carries a quality flag | ITER [R71] (`ITER-PCDH.md` §06) | `SEARCH:RBV`'s alarm severity: certain read, or not |
| IOCs are about devices; authorization is the gateway's | `ARCHITECTURE.md` | the IOC holds the device's command state and gates every key; the gateway decides who may search and logs it |
| One IOC per device class | `CLAUDE.md` | the search PVs live in the existing TV IOC; no new IOC |
| Safe without the central system; absolute limits and time-outs at the lowest layer still running | ITER [R15] [R77] (`ITER-PCDH.md` §03) | the IOC's key gate and watchdog stop the walk if the gateway dies or misbehaves |
| Common operating states | ITER [R83] (`ITER-PCDH.md` §02) | `SEARCH:STATE` is an enum whose values map onto the proposed `:COS` |
| No hidden knowledge | ITER [R121] (`SDD.md`) | the keyboard layout is data measured from captures, with the captures as evidence |
| `--sim` is the Mini-CODAC: pass a factory acceptance test before deploy | `SDD.md` | the whole chain runs against the sim TV and a fake capture service; SDD's candidate checks apply |
| Conventional control only, never the safety tier | ITER §2.2 (`ITER-PCDH.md` §04) | nothing here protects people; the safe state is "stop pressing keys" |
| Everything goes through the gateway; front-ends hold no CA client | `CLAUDE.md`, `ARCHITECTURE.md` | the survey and the search both use the gateway's `KEY:VAL` and `POST /screenshot`, never the TV or the capture service directly |
| Closed loops: sense → decide → actuate → readback | `ARCHITECTURE.md` | type a chunk → capture → compare → correct |

## 1. Need and ConOps

**Need (drafted by Claude, not yet reviewed).** Anyone who may use the living-room TV can start a
YouTube search by typing the query into a front-end (web, MCP; Discord later), without steering the
TV's on-screen keyboard themselves. The query that runs is the one they typed, as read back from the
screen, and no key is pressed for them unless the TV's own controller allows it.

**Today.** The web remote has a keypad (`KEY:VAL`). Searching means opening YouTube, walking to
Search, then one press per keyboard step and one per letter, by hand.

**Who does what.**
```
front-end ──POST /write SEARCH:VAL──▶ gateway ──CA put──▶ TV IOC (controller)
                                         ▲                 │ SEARCH:STATE = REQUESTED, JOB = n
                                         │ polls STATE/JOB │
                              search worker (in gateway)◀──┘
                                         │ ACK n ──▶ IOC: RUNNING
                                         │ SEARCH:KEY ──▶ IOC gate ──▶ driver.send_key ──▶ TV
                                         │ POST /screenshot (own path, logged under the requester)
                                         │ PROG, HBT, RBV, RES ──▶ IOC: DONE / FAULT
```

**Normal.**
1. A roommate types "lofi hip hop" in the web. The gateway checks it (who, what, value) and writes
   `SEARCH:VAL`.
2. The **IOC** accepts the command: `JOB = n`, `STATE = REQUESTED`.
3. The gateway's **search worker** sees job n and claims it (`ACK = n`): `STATE = RUNNING`.
4. The worker opens YouTube's search and takes a screenshot. It types in chunks (a word or 5
   characters, whichever ends first), sending each key as a write to `SEARCH:KEY`. The **IOC
   forwards a key to the TV only while job n is `RUNNING`**.
5. After each chunk, the worker takes a screenshot, reads the box and the highlight, writes the text
   to `SEARCH:RBV`, and corrects any mismatch.
6. At the end, it presses SEARCH, checks that results came up, and writes `RES = confirmed`. The
   IOC goes `DONE`.
7. The gateway completes the person's log row with the final verdict.

**Off-normal.**
| Situation | Who acts | What should happen |
|---|---|---|
| Any other TV command (key, app, input, power, a new search), from any path, **direct CA included** | IOC | Abort at once: `STATE = CANCELLED`; every later `SEARCH:KEY` for job n is refused |
| The worker stops reporting (gateway crash, hang) | IOC | After **T_HBT** without a heartbeat: `FAULT`, "worker silent"; the key gate closes |
| No worker claims the job (gateway down, screenshots off) | IOC | After **T_ACK**: `FAULT`, "no worker" |
| A report arrives for an old job | IOC | Ignored; the job id doesn't match |
| A check finds a wrong character | Worker | Correct from the observed highlight; after **N_FIX** failures in one chunk, `RES = error` |
| A check finds the highlight off the keyboard, or the search screen gone | Worker | Stop without `enter`; `RES = error` |
| A screenshot can't be taken or read with certainty | Worker | Stop; `RES = unconfirmed` or `error` (fail closed) |
| Characters outside the measured keyboard, empty, > 39 bytes | Gateway | Refused with the allowed set, from every front-end |
| TV off; writes disabled (`HESTIA_TV_CONTROL`) | IOC | Command refused; `STATE` stays `IDLE`, `STAT` says why |

## 2. Acceptance check (drafted by Claude, not yet reviewed)

1. **Layout measured first.** Before any keyboard code: every key of the letters page **and** the
   numbers page (one screenshot each), and every move the grid can't predict (edges, wide keys,
   gaps), recorded as data. Each entry
   cites the capture that shows it (§8 phase 1).
2. **It works.** From the web, against the real TV starting on its home screen, a query from the
   allowed set ends `confirmed`, with YouTube showing results for exactly that query (checked by a
   person), within **T_TOTAL**, in 10 of 10 runs. T_TOTAL is ~15–20 s by estimate for a 12-character
   query at the 0.2 s gap (~60 presses ≈ 12 s, plus the checks and the keyboard opening), and is set
   from phase 4's runs.
3. **The IOC is in control.** With the worker killed mid-search, the IOC goes `FAULT` within T_HBT,
   and no key reaches the TV after that. A `SEARCH:KEY` write while not `RUNNING`, or for another
   job, never reaches the driver (sim tests).
4. **The person at the remote wins.** A `KEY:VAL`, `APP:VAL`, `SRC:VAL` or `PWR:VAL` write during a
   search, whether through the gateway or by direct CA, cancels it before the next key (sim test).
5. **Dropped keys get caught.** In the sim, with one dropped key injected at every position of a
   test query, the job ends with the exact query, `confirmed`, and the highlight never reaches the
   sidebar.
6. **No false confirmation.** On ~50 labelled real captures (phase 1's, plus phase 4's first runs),
   the screen reader reads the box
   text and the highlighted cell correctly in ≥ 49 of 50, and **never** reports a match that isn't
   there.
7. **One write for the person.** A search is one log row with the final verdict and one count
   against R14. Its internal keys don't count against R14. Its screenshots are logged under the
   requester and limited as captures.
8. **Values.** Out-of-set characters, control characters, empty and 40-byte queries are refused with
   a reason naming the allowed set, through the web, the bot and the MCP.
9. **Factory acceptance in `--sim`.** The whole chain (gateway worker, IOC controller, sim TV with a
   keyboard model, fake capture service) runs in the gateway's device tests. SDD's candidate checks
   pass for the new PVs: upper-case names, `:VAL` with `:RBV`, a unique `alarm_group` per readback,
   a `STAT`.

## 3. Requirements

| ID | The TV search shall… | Rationale | Ver. | Source |
|---|---|---|---|---|
| S1 | not fix the keyboard model (keys, moves, character set) until the layout survey has captured both the letters and numbers pages and probed the moves the grid can't predict | no hidden knowledge; design from evidence | I | A1, [R121] |
| S2 | let the IOC own the search's command state (`IDLE`, `REQUESTED`, `RUNNING`, `DONE`, `CANCELLED`, `FAULT`) and its transitions | the controller of a device is its IOC | T, I | A3 |
| S3 | forward a worker's key to the TV only while the named job is `RUNNING`, and only generic navigation keys | the IOC's absolute limit, independent of the gateway | T | A3, [R15] |
| S4 | cancel a running search on any other TV command reaching the IOC, from any path | the person at the remote wins; direct CA included | T | A4 |
| S5 | go `FAULT` and close the key gate when the worker misses its heartbeat for T_HBT, or doesn't claim a job within T_ACK | safe without the central system | T | A3, [R77] |
| S6 | tag every worker report with its job id; the IOC drops reports for any other job | a late report must not move a new search | T | A3 |
| S7 | run the keyboard walk and the screenshot check in the gateway's search worker, through the gateway's own key pacing and capture path | the contributor's direction; captures stay logged and limited | I | §0 |
| S8 | check the screen after each word or every 5 characters, whichever comes first, and before and after submitting; correct mismatches from the observed highlight, at most N_FIX times per chunk | a dropped key costs at most one chunk | T | A5 |
| S9 | stop without pressing `enter` when a check shows the highlight off the keyboard or the search screen gone | the only state from which a key could open a menu | T | A5 |
| S10 | count a screen reading as a match only when certain; publish what it read on `SEARCH:RBV`, with NO_ALARM when certain and INVALID when not | readback and quality flag; a misread may never confirm | T | A6, [R71] |
| S11 | count a search as one write by the person (one log row, completed with the final verdict; one R14 count); log its screenshots under the requester | the changelog records what people asked for and what they saw | T | A7 |
| S12 | accept only characters the survey found on the keyboard and that the decided character set includes; 1–39 bytes; checked in the gateway by kind | one check for every front-end (gateway R3) | T | A8 |
| S13 | run end to end under `--sim` with a fake capture service, in the gateway's device tests | the Mini-CODAC habit; no hardware needed to develop | T | A9 |

## 4. Alternatives: where the work lives

**Gate first:** every capture goes through the gateway's log and limit (`tv-screenshot.md`: the
gateway holds the capture key). Weights, fixed before scoring: **follows the documented layering**
(IOCs own device control, the gateway owns policy and perception) 30 % · **safe when a layer fails**
([R15]/[R77]) 25 % · **sees every TV command** 15 % · **effort** 15 % · **few moving parts** 15 %.

| Option | Gate | Layering | Safe | Sees all | Effort | Parts | **Weighted** |
|---|---|---|---|---|---|---|---|
| **S. IOC controls, gateway works** (this plan) | pass | 4 | 5 | 5 | 2 | 2 | **3.80** |
| G. Gateway does everything; IOC holds plain PVs (the previous draft) | pass | 2 | 2 | 4 | 4 | 4 | 2.90 |
| I. IOC does everything, calling the capture service itself | **fails**: captures would skip the gateway's log and limit | — | — | — | — | — | — |

- **G:** a gateway bug can press keys with nothing below it to stop them. It also can't see a direct
  CA command, so it can't cancel on one.
- **S** costs a hand-off protocol (§5). That is the price of having the IOC hold the key gate.

**Decision: S** (also the contributor's direction). **Sensitivity:** G overtakes S only if effort
and parts together carry more than about 52 % of the weight.

**Typing method** (from session 1, unchanged): walking YouTube's keyboard is the only option shown
to work. A documented search deep link would replace it, because it needs no keys at all.

## 5. The hand-off: IOC controller, gateway worker

**PVs** (prefix `HES:LR:TV1:`; who may write each is enforced by `access.py` for front-ends, and by
convention for direct CA until the CA access hook exists):

| PV | Type | Written by | Meaning |
|---|---|---|---|
| `SEARCH:VAL` | STRING ≤ 39 | front-ends, via the gateway | the query (the command) |
| `SEARCH:RBV` | STRING | worker | the box text the last check read; severity = certainty (S10) |
| `SEARCH:STATE` | ENUM | IOC | `IDLE`, `REQUESTED`, `RUNNING`, `DONE`, `CANCELLED`, `FAULT` |
| `SEARCH:STAT` | STRING | IOC | human-readable detail and reason |
| `SEARCH:JOB` | LONG | IOC | the current job id, incremented per accepted command |
| `SEARCH:ACK` | LONG | worker | claims a job: must equal `JOB` |
| `SEARCH:KEY` | STRING | worker | `<job>:<key>`; forwarded only under S3 |
| `SEARCH:PROG` | STRING | worker | `<job>:<typed>/<total>` |
| `SEARCH:HBT` | LONG | worker | heartbeat counter, at least every T_HBT/2 |
| `SEARCH:RES` | STRING | worker | `<job>:confirmed` / `unconfirmed` / `error:<reason>` |

**State machine (owned by the IOC).**
| From | Event | To |
|---|---|---|
| `IDLE`, `DONE`, `CANCELLED`, `FAULT` | `SEARCH:VAL` accepted (TV on, writes enabled) | `REQUESTED` (`JOB += 1`) |
| `REQUESTED` | `ACK == JOB` | `RUNNING` |
| `REQUESTED` | no ACK within T_ACK | `FAULT` |
| `RUNNING` | `RES` for this job: `confirmed` | `DONE` |
| `RUNNING` | `RES` for this job: `unconfirmed` / `error` | `FAULT` (`STAT` says why) |
| `RUNNING` | no heartbeat within T_HBT | `FAULT` |
| `REQUESTED`, `RUNNING` | any other TV command, or a new `SEARCH:VAL` | `CANCELLED` (a new search then starts as `REQUESTED`) |

**Mapping to ITER's common operating states** (if Aman adopts `:COS`): `IDLE`/`DONE`/`CANCELLED` →
Ready · `REQUESTED` → Initializing · `RUNNING` → Executing · `FAULT` → Fault · TV off → Not Ready.

**Why a key goes through `SEARCH:KEY` and not `KEY:VAL`:** a write to `KEY:VAL` is a person's command,
and it cancels the search (S4). The worker's keys need their own gated path, so the IOC can tell
"the search pressing a key" from "someone taking over".

**The person's answer.** A search outlasts the gateway's 8 s TV timeout. So the gateway answers
`sent` once the IOC shows `REQUESTED` (with the job id), and completes that log row with the final
verdict when `RES` arrives. Front-ends follow `SEARCH:STATE`, `PROG` and `RBV`.

## 6. Hazards and failure modes

**Top-down.**
- **People:** **privacy.** The query shows on the shared screen. It is in the changelog, readable for
  the shared area (team decision). It lands in the signed-in YouTube account's history. Each check
  is a logged capture of a shared screen. No physical hazard; Hestia claims no safety tier here.
- **Equipment:** raw vendor keys can open the service menu; an `enter` off the keyboard can open
  YouTube's Settings.

**Safe state:** the IOC's key gate closed; nothing pressed; `STATE` and `STAT` say why.

| Part | Failure mode | Effect | Detection | Sev. | Mitigation |
|---|---|---|---|---|---|
| Worker | dies or hangs mid-search | the TV is left mid-walk | missed heartbeat | Low | S5: `FAULT`, gate closed |
| Worker | runs away (a bug sends keys) | keys after a cancel | — | Med | S3: the IOC forwards only for the `RUNNING` job, generic keys only |
| Hand-off | a late report from an old job | a new search moved by stale data | job id mismatch | Low | S6 |
| IOC | down | no keys can reach the TV | the gateway's reads fail | Low | fail safe: nothing is pressed |
| Screen reader | false match | a wrong query reported `confirmed` | nothing catches it by construction | Med | S10 certain-or-mismatch; A6 on recorded captures |
| Key path | drops or drift between checks | wrong letters; the highlight leaves the keyboard | the next check | Low–Med | S8 chunks; S9 stop before any `enter` |
| Layout | a YouTube update | checks fail; searches end `FAULT` | repeated check failures | Low | re-run the survey (§8 phase 1) |
| `SEARCH:KEY` | written by direct CA | keys pressed outside a search | — | Low | S3 still limits it to a `RUNNING` job and generic keys; the CA access hook later (gateway open risk 1) |
| Captures | more screenshots of a shared room | privacy | the changelog | Low | ~8–10 per search, each logged under the requester |

## 7. Interfaces

| Boundary | Change | Who may change it |
|---|---|---|
| PV namespace | the ten `SEARCH:*` PVs in §5; `SEARCH` rows added to `docs/NAMING.md` before any IOC code | Aman, by PR |
| TV IOC (`ioc/tv_ioc.py`) | the PVs; the state machine; the key gate; the watchdog; cancellation on any other TV command. Names pinned upper case; a unique `alarm_group` for `SEARCH:RBV` and `SEARCH:STATE` (`CLAUDE.md` gotchas) | IOC owners, by PR |
| Driver contract | **no change:** the gate calls the existing `send_key` with generic keys | — |
| Sim driver | a keyboard model (highlight, moves, walls, exits, a drop rate) built from the survey's data | IOC owners, by PR |
| Gateway: access (`access.py`) | front-ends may write `SEARCH:VAL` only; every worker PV refused to front-ends; S12's value check | Aman, by PR |
| Gateway: search worker (new) | polls `STATE`/`JOB` with fresh reads, not the cached poll (`CLAUDE.md`: no monitors on Windows; keep strong refs). Plans the walk, sends `SEARCH:KEY` through the `tv_key` lane, captures through the screenshot path under the requester, reads captures, reports | Aman, by PR |
| Gateway: write path and log | `SEARCH:VAL` answers `sent` with the job id; the log row is completed with the final verdict | Aman, by PR |
| Screen reader (in the worker) | method chosen from the survey's captures (§8 phase 2); may add a dependency | Aman, by PR |
| Web / MCP | web: a search box plus `SEARCH:STATE`/`PROG`/`RBV`; MCP: through `set_pv` | Aman, by PR |

## 8. Plan and verification

Each phase ends at a gate; nothing in a later phase starts before it.

**Phase 0: review.** Aman reviews this plan (tier 2) and OKs phase 1's session.

**Phase 1: layout survey with screenshots** (before any keyboard decision; S1). Two screenshots give
the layout; a handful of targeted presses cover the moves a picture can't show.
- **Needs:** the screenshot service deployed on the gateway, and Aman's OK.
- **Path:** the gateway's `KEY:VAL` for keys and the MCP's `tv_screenshot` (or `POST /screenshot`)
  for captures, never the TV directly. Pick a time when nobody's watching.
- **Budget:** about 25 key presses and 15–20 captures: **about 2 minutes**, within R14's 20 key
  writes a minute and the capture limit of 30.

| # | Do | Measures | Output |
|---|---|---|---|
| L1 | open YouTube's search; **screenshot** | the key sequence to Search; which key is highlighted first; roughly how long the keyboard takes to appear | the open sequence; the start cell; T_OPEN |
| L2 | (the same screenshot) | the **letters page**: every key's label and position | the letters grid |
| L3 | move to `&123`, `enter`; **screenshot**; switch back | the **numbers page**: every key's label and position; how to change pages | the numbers grid; page-switch cost |
| L4 | ~10–15 single presses, a **screenshot** after each, only where the grid can't predict the result: `left` from the left column, `up` from the top row, `right` into the right column's gaps, `down` from the bottom row, `up` from each wide key (SPACE, CLEAR, SEARCH) | the irregular moves: an exit (suggestions, search bar), a wall, a wrap, or which column a wide key leads to | the exceptions to the grid's moves |
| L5 | type two letters, **screenshot**; CLEAR, **screenshot** | that the box shows typed text, and CLEAR empties it | how a check reads the box; the clear step |

**Not probed, on purpose:** every move in the middle of the grid, which the screenshots predict. A
move phase 1 didn't probe is treated as unknown, and the planner never relies on it (phase 2). The
screenshot check every word or 5 characters catches any assumption that turns out wrong.

**Moved out of phase 1:**
- **The key gap** is 0.2 s (agreed with Aman). Phase 4 confirms the TV keeps up at that speed: the
  screenshot checks count dropped keys. If it drops keys, raise the gap. That run also sets T_TOTAL
  and feeds `write-gateway.md`'s key-gap experiment.
- **The screen reader's labelled captures** start with phase 1's (about 15–20). They grow to ~50
  from phase 4's first real runs, labelled by a person, before A6 is judged.
- **SEARCH's results screen** (the final check) is captured during phase 4's first runs.

Results go in a survey record (the layout data, with the screenshot behind each entry) and the
build journal.

**Phase 2: decide the keyboard implementation, from the survey.** Decide, with the survey's data:
- the representation (grid plus measured moves, or the move graph directly);
- the planner;
- whether digits are in the first character set (page-switch cost, from L3);
- whether homing is needed, and which walls it uses (L4);
- which moves the planner may use: the grid's moves plus L4's measured exceptions, never an
  unprobed edge;
- the screen reader's method (from phase 1's screenshots);
- T_HBT, T_ACK, N_FIX.

Record each decision with its evidence here, then Aman reviews.

**Phase 3: build against the sim** (factory acceptance). In order:
1. the PVs and `NAMING.md` rows;
2. the IOC controller (state machine, gate, watchdog);
3. the sim keyboard;
4. the gateway worker;
5. the screen reader, tested on phase 1's screenshots.

All of A3–A5 and A7–A9 pass in the gateway's tests.

**Phase 4: real TV.** In order:
1. a few labelled runs to grow the screen reader's captures to ~50, then judge A6;
2. confirm the 0.2 s key gap: no dropped keys across the runs, counted by the screenshot checks;
   raise it if not;
3. A2: 10 runs.

Aman reviews with the evidence, and deploys.

| Req. | Step | Expected | Evidence |
|---|---|---|---|
| S1 | inspect the survey record | both pages' keys and the probed irregular moves, each with its screenshot | survey record |
| S2, S6 | state-machine table, sim | every transition in §5 | IOC tests |
| S3, S5 | kill the worker mid-search; `SEARCH:KEY` while not `RUNNING` or for another job | `FAULT` within T_HBT; nothing reaches the driver | sim tests |
| S4 | `KEY:VAL` through the gateway, and by direct CA, mid-search | `CANCELLED` before the next key | sim tests |
| S8, S9 | one dropped key at every position; drift into the suggestions | exact query `confirmed`; stop with no `enter` | gateway device tests |
| S10 | the screen reader on the ~50 labelled real captures | ≥ 49/50 correct; zero false matches | fixture test |
| S11 | one search: log, R14, captures | one row, completed; R14 +1; captures under the requester | gateway test |
| S12 | out-of-set, control characters, empty, 40 bytes | refused with the allowed set | `test_policy.py` |
| S13 | the full chain under `--sim` | A3–A9 | `gateway -m devices` |
| A2 | real TV, 10 runs | 10/10 exact, `confirmed`, within T_TOTAL | session log, captures |

**Review gates:** Aman reviews this plan before phase 1; the phase-2 decisions before phase 3; the
evidence before deploy.

**Open risks**, likelihood (L) and consequence (C):

| # | Scenario | L | C | Handling |
|---|---|---|---|---|
| 1 | The hand-off protocol (ten PVs, job ids, heartbeat) is more machinery than the feature deserves | Med | Low–Med | the state machine is the only one; its tests cover every transition; G remains the fallback if Aman weighs simplicity higher |
| 2 | CA isn't access-controlled, so the worker PVs can be written by anyone with CA access | Low today | Low | the IOC gate limits the damage; the CA access hook later (gateway open risk 1) |
| 3 | The screen reader needs a heavy dependency in the gateway | Med | Low–Med | phase 2 picks the lightest method that meets A6 |
| 4 | A search lands in the signed-in YouTube account's history | High | Low–Med | can't be fixed in software; tell the household |
| 5 | A move phase 1 didn't probe behaves differently than the grid predicts | Low | Low | the planner never uses unprobed edge moves; the next screenshot check catches the rest and the worker corrects from the observed highlight |
