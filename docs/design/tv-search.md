# TV search: the TV IOC controls it, the gateway does the walking

**Tier 2:** it presses keys on a device in a shared room, adds PVs, and changes `gateway/access.py`
and the gateway's write path. **Addendum to** [`write-gateway.md`](write-gateway.md) and
[`tv-screenshot.md`](tv-screenshot.md). **Reviewer:** Aman, before hardware and the Obelisk.
**Status:** plan of 2026-12-06 (earlier drafts are in git history). Drafted by Claude from the
contributor's direction. The contributor has reviewed the need and the acceptance check. **TBD**
values come from the layout survey (§8). Not yet checked against the NASA SE Handbook or the ITER
PCDH as a whole.

**Direction (contributor, 2026-12-06):** follow the principles in `docs/`. **Measure the keyboard with
screenshots before deciding how to model it.** The gateway does the walking and the screenshot
checks; the TV IOC controls the job.

**Already decided:**
- Check by screenshot after each word or every 5 characters, whichever comes first.
- Searches may appear in the changelog (shared-area rule, gateway R9).
- **Key gap 0.2 s** (agreed with Aman), set by `HESTIA_TV_KEY_GAP_S`. It spaces every TV key,
  including a person's `KEY:VAL`.

**Session 1 facts (2026-12-05):** YouTube's keyboard ignores WebSocket text (`send_text`). The TV
raises no keyboard event (`ms.remote.imeStart`). Text sent with no keyboard open is dropped. `up`,
`enter` and `home` work. The TV drops the first (pairing) connection. Search is the top item of the
left sidebar. **So typing means walking YouTube's own keyboard.** A documented search deep link would
replace the walk the day one exists.

## 0. Principles applied

| Principle (source) | Here |
|---|---|
| PV name is the API (`NAMING.md`) | `SEARCH:*` rows go into `NAMING.md` before any IOC code |
| Never trust a command without a readback | `SEARCH:RBV` is the text a screenshot read from the box |
| Every value has a quality flag (ITER R71) | `SEARCH:RBV` severity says whether the read is certain |
| IOC owns the device; gateway owns policy (`ARCHITECTURE.md`) | IOC holds the state and the key gate; gateway decides who and logs |
| One IOC per device class | the search lives in the existing TV IOC |
| Limits and time-outs at the lowest layer still running (ITER R15, R77) | the IOC's gate and watchdog stop the walk if the gateway fails |
| Common operating states (ITER R83) | `SEARCH:STATE` maps onto `:COS` (§5) |
| No hidden knowledge (ITER R121) | the layout is data measured from screenshots |
| `--sim` is the factory test (`SDD.md`) | the full chain runs against a sim TV and a fake capture service |
| Conventional control, not safety | nothing here protects people; safe state = stop pressing keys |
| Everything goes through the gateway | survey and search use `KEY:VAL` and `POST /screenshot` only |

## 1. Need and ConOps

**Need.** Anyone allowed to use the living-room TV can start a YouTube search by typing a query into a
front-end (web, MCP; Discord later), without steering the on-screen keyboard. The search that runs is
the one they typed, as read back from the screen, and no key is pressed unless the TV's IOC allows it.

**Today:** open YouTube, walk to Search, then press keys one at a time on the web keypad.

```
front-end ─POST /write SEARCH:VAL─▶ gateway ─CA put─▶ TV IOC: STATE=REQUESTED, JOB=n
                                    search worker ◀─ polls STATE/JOB
                                      ACK n ─▶ IOC: RUNNING
                                      SEARCH:KEY ─▶ IOC gate ─▶ send_key ─▶ TV
                                      POST /screenshot (logged under the requester)
                                      PROG, HBT, RBV, RES ─▶ IOC: DONE / FAULT
```

**Normal:** the gateway checks the query and writes `SEARCH:VAL`. The IOC opens job n
(`REQUESTED`). The worker claims it (`ACK`, so `RUNNING`), opens search, then types in chunks. The
IOC forwards each `SEARCH:KEY` only while job n is `RUNNING`. After each chunk the worker takes a
screenshot, writes what it read to `SEARCH:RBV`, and fixes any mismatch. Finally it presses SEARCH,
checks that results appear, and writes `RES = confirmed`, so the job goes `DONE`. The gateway
completes the person's log row.

**Off-normal:**
| Situation | Who | Result |
|---|---|---|
| Any other TV command, from any path (direct CA included) | IOC | `CANCELLED` at once; later keys for job n refused |
| Worker silent (crash, hang) | IOC | `FAULT` after **T_HBT**; gate closed |
| Nobody claims the job | IOC | `FAULT` after **T_ACK** |
| Report for an old job | IOC | ignored (job id mismatch) |
| Wrong character | Worker | correct from the seen highlight; after **N_FIX** fails in a chunk, `RES = error` |
| Highlight off the keyboard, or search screen gone | Worker | stop without `enter`; `error` |
| Screenshot fails or the read is uncertain | Worker | stop; `unconfirmed` or `error` (fail closed) |
| Unsupported characters, empty, > 39 bytes | Gateway | refused, naming the allowed set |
| TV off, or `HESTIA_TV_CONTROL` off | IOC | refused; stays `IDLE`; `STAT` says why |

## 2. Acceptance check

1. **Layout measured first.** Before any keyboard code, both keyboard pages (letters, numbers) and
   every move the grid can't predict are recorded as data, each entry citing its screenshot.
2. **It works.** From the web, on the real TV starting at home, an allowed query ends `confirmed` with
   YouTube showing results for exactly that query (checked by a person), within **T_TOTAL**, in 10 of
   10 runs. T_TOTAL is estimated at ~15–20 s for 12 characters and set from phase 4.
3. **The IOC is in control.** Kill the worker mid-search: `FAULT` within T_HBT, and no key reaches the
   TV after that. A `SEARCH:KEY` while not `RUNNING`, or for another job, never reaches the driver.
4. **The person wins.** `KEY:VAL`, `APP:VAL`, `SRC:VAL` or `PWR:VAL` mid-search, through the gateway or
   direct CA, cancels before the next key.
5. **Dropped keys are caught.** In sim, with one key dropped at each position, the job ends with the
   exact query, `confirmed`, and the highlight never reaches the sidebar.
6. **No false confirmation.** On ~50 labelled real screenshots, the reader gets the box and highlight
   right in ≥ 49 of 50 and **never** reports a false match.
7. **One write per person.** One log row with the final verdict and one R14 count. Internal keys don't
   count. Screenshots are logged under the requester and count against the capture limit.
8. **Values.** Unsupported characters, control characters, empty and 40-byte queries are refused,
   naming the allowed set, via the web, the bot and the MCP.
9. **Factory test in `--sim`.** The full chain runs in the gateway's device tests. SDD's checks pass:
   uppercase names, `:VAL` with `:RBV`, a unique `alarm_group` per readback, and a `STAT`.

## 3. Requirements

| ID | The TV search shall… | Why | Ver. | Src |
|---|---|---|---|---|
| S1 | not fix the keyboard model until the survey has captured both pages and probed unpredictable moves | design from evidence | I | A1, R121 |
| S2 | let the IOC own the job state (`IDLE`, `REQUESTED`, `RUNNING`, `DONE`, `CANCELLED`, `FAULT`) | the IOC controls its device | T, I | A3 |
| S3 | forward a worker key only while the named job is `RUNNING`, and only generic navigation keys | a limit independent of the gateway | T | A3, R15 |
| S4 | cancel on any other TV command reaching the IOC, from any path | the person wins | T | A4 |
| S5 | go `FAULT` and close the gate on no heartbeat for T_HBT, or no claim within T_ACK | safe without the gateway | T | A3, R77 |
| S6 | tag every worker report with its job id; drop mismatches | stale reports can't move a new job | T | A3 |
| S7 | run the walk and the checks in the gateway's worker, through its key pacing and capture path | screenshots stay logged and limited | I | contributor's direction (2026-12-06) |
| S8 | check after each word or every 5 characters, and before and after submitting; correct at most N_FIX times per chunk | a dropped key costs one chunk at most | T | A5 |
| S9 | stop without `enter` if the highlight leaves the keyboard or the search screen goes | the only way a key opens a menu | T | A5 |
| S10 | match only on a certain read; publish it on `SEARCH:RBV` with NO_ALARM if certain, INVALID if not | readback and quality; misreads never confirm | T | A6, R71 |
| S11 | count as one write by the person (one log row, one R14); log screenshots under the requester | the log shows what people asked for | T | A7 |
| S12 | accept only surveyed characters in the decided set, 1–39 bytes, checked in the gateway | one check for every front-end (gateway R3) | T | A8 |
| S13 | run end to end under `--sim` with a fake capture service | develop without hardware | T | A9 |

## 4. Alternatives

Every option must pass one gate: screenshots go through the gateway's log and limit. Weights were
fixed before scoring: layering 30 %, safe when a layer fails 25 %, sees every TV command 15 %,
effort 15 %, few parts 15 %.

| Option | Gate | Layer | Safe | Sees all | Effort | Parts | **Score** |
|---|---|---|---|---|---|---|---|
| **S. IOC controls, gateway works** | pass | 4 | 5 | 5 | 2 | 2 | **3.80** |
| G. Gateway does it all; IOC holds plain PVs | pass | 2 | 2 | 4 | 4 | 4 | 2.90 |
| I. IOC does it all, calling the capture service | **fail** | | | | | | |

**Decision: S.** G has no layer below the gateway to stop a buggy walk, and it can't see direct CA.
S pays for that with the hand-off in §5. G wins only if effort and parts carry more than ~52 % of the
weight. A documented deep link would replace the keyboard walk.

## 5. Hand-off: IOC controller, gateway worker

PVs, prefix `HES:LR:TV1:`. Writers are enforced by `access.py` for front-ends, and only by
convention for direct CA until the CA access hook exists.

| PV | Type | Writer | Meaning |
|---|---|---|---|
| `SEARCH:VAL` | STRING ≤ 39 | front-end via gateway | the query |
| `SEARCH:RBV` | STRING | worker | box text from the last check; severity = certainty |
| `SEARCH:STATE` | ENUM | IOC | job state (S2) |
| `SEARCH:STAT` | STRING | IOC | reason, readable |
| `SEARCH:JOB` | LONG | IOC | job id, +1 per accepted command |
| `SEARCH:ACK` | LONG | worker | claims the job (must equal `JOB`) |
| `SEARCH:KEY` | STRING | worker | `<job>:<key>`, gated by S3 |
| `SEARCH:PROG` | STRING | worker | `<job>:<typed>/<total>` |
| `SEARCH:HBT` | LONG | worker | heartbeat, at least every T_HBT/2 |
| `SEARCH:RES` | STRING | worker | `<job>:confirmed` / `unconfirmed` / `error:<reason>` |

| From | Event | To |
|---|---|---|
| `IDLE`/`DONE`/`CANCELLED`/`FAULT` | `SEARCH:VAL` accepted (TV on, writes on) | `REQUESTED`, `JOB += 1` |
| `REQUESTED` | `ACK == JOB` / no ACK in T_ACK | `RUNNING` / `FAULT` |
| `RUNNING` | `RES` confirmed / unconfirmed or error / no HBT in T_HBT | `DONE` / `FAULT` / `FAULT` |
| `REQUESTED`, `RUNNING` | any other TV command, or a new `SEARCH:VAL` | `CANCELLED` (a new search goes `REQUESTED`) |

- **`:COS` mapping** (if adopted): `IDLE`/`DONE`/`CANCELLED` map to Ready, `REQUESTED` to
  Initializing, `RUNNING` to Executing, `FAULT` to Fault, and TV off to Not Ready.
- **Why `SEARCH:KEY` and not `KEY:VAL`:** `KEY:VAL` is a person taking over, and it cancels the
  search. The worker needs its own gated path.
- **The person's answer:** a search outlasts the gateway's 8 s TV timeout. So the gateway answers
  `sent` with the job id once the job is `REQUESTED`, and completes the log row when `RES` arrives.
  Front-ends follow `STATE`, `PROG` and `RBV`.

## 6. Hazards and failure modes

**Privacy** is the main risk. The query shows on the shared screen, goes into the changelog (team
decision) and lands in the signed-in YouTube history. Each check is a logged capture of a shared
room. **Equipment:** raw vendor keys can open the service menu, and an `enter` off the keyboard can
open YouTube Settings. There is no physical hazard. **Safe state:** gate closed, nothing pressed,
`STATE`/`STAT` say why.

| Part | Failure | Effect | Detected by | Sev. | Mitigation |
|---|---|---|---|---|---|
| Worker | dies or hangs | TV left mid-walk | missed heartbeat | Low | S5 |
| Worker | runaway keys | keys after a cancel | none | Med | S3 |
| Hand-off | stale report | new job moved by old data | job id | Low | S6 |
| IOC | down | no keys reach the TV | gateway reads fail | Low | fails safe |
| Screen reader | false match | wrong query `confirmed` | nothing, by construction | Med | S10; A6 |
| Key path | drops or drift | wrong letters; highlight leaves the keyboard | next check | Low–Med | S8, S9 |
| Layout | YouTube update | checks fail, `FAULT` | repeated fails | Low | re-run the survey |
| `SEARCH:KEY` | direct CA write | keys outside a search | none | Low | S3; CA access hook later |
| Screenshots | more captures of a shared room | privacy | changelog | Low | ~8–10 per search, logged under the requester |

## 7. Interfaces

| Boundary | Change | Owner |
|---|---|---|
| PV namespace | the ten `SEARCH:*` PVs; `NAMING.md` rows first | Aman, PR |
| TV IOC (`ioc/tv_ioc.py`) | PVs, state machine, gate, watchdog, cancel-on-command; uppercase names; unique `alarm_group` for `RBV` and `STATE` | IOC owners, PR |
| Driver | **no change**: the gate calls the existing `send_key` | none |
| Sim driver | keyboard model built from survey data, with a drop rate | IOC owners, PR |
| `access.py` | front-ends may write `SEARCH:VAL` only; S12 value check | Aman, PR |
| Gateway worker (new) | fresh reads of `STATE`/`JOB` (no monitors on Windows; strong refs); keys via the `tv_key` lane; screenshots via the capture path under the requester | Aman, PR |
| Gateway write path and log | `sent` with the job id; row completed with the verdict | Aman, PR |
| Screen reader | method picked in phase 2; may add a dependency | Aman, PR |
| Web / MCP | search box plus `STATE`/`PROG`/`RBV`; MCP via `set_pv` | Aman, PR |

## 8. Plan and verification

Each phase ends at a gate. Nothing in a later phase starts before the gate.

**Phase 0: review.** Aman reviews this plan and OKs phase 1.

**Phase 1: layout survey (S1).** Needs the screenshot service deployed and Aman's OK. Uses only
`KEY:VAL` and `tv_screenshot` / `POST /screenshot`, at a time when nobody is watching. Budget: ~25
keys and 15–20 screenshots (~2 min), within R14 (20 keys/min) and the limit of 30 captures.

| # | Do | Get |
|---|---|---|
| L1 | open YouTube search; screenshot | open sequence, start cell, T_OPEN |
| L2 | (same screenshot) | letters grid |
| L3 | `&123`, `enter`; screenshot; switch back | numbers grid, page-switch cost |
| L4 | ~10–15 single presses at edges and wide keys (SPACE, CLEAR, SEARCH), screenshot each | exits, walls, wraps the grid can't predict |
| L5 | type two letters, screenshot; CLEAR, screenshot | how to read the box; the clear step |

Mid-grid moves aren't probed, because the screenshots predict them. An unprobed edge counts as
unknown, and the planner never uses one. Phase 4 confirms the 0.2 s gap and T_TOTAL, adds the
results-screen capture, and grows the labelled set to ~50. Record results in a survey record (data
plus screenshots) and the build journal.

**Phase 2: decide from the survey:** the representation (grid plus exceptions, or a move graph), the
planner, whether digits go in the first set, homing, the allowed moves (never an unprobed edge), the
reader method, and T_HBT, T_ACK and N_FIX. Record each with its evidence here, then Aman reviews.

**Phase 3: build against sim, in this order:** PVs and `NAMING.md` rows, the IOC controller, the sim
keyboard, the gateway worker, then the reader (on phase 1 screenshots). A3–A5 and A7–A9 pass.

**Phase 4: real TV.** Label runs up to ~50 captures and judge A6. Confirm the 0.2 s gap drops no keys,
and raise it if it does. Then run A2 (10 runs). Aman reviews the evidence and deploys.

| Req. | Step | Expected | Evidence |
|---|---|---|---|
| S1 | inspect the survey record | both pages and the probed moves, each with a screenshot | survey record |
| S2, S6 | every §5 transition, sim | as tabled | IOC tests |
| S3, S5 | kill the worker; stray `SEARCH:KEY` | `FAULT` within T_HBT; nothing reaches the driver | sim tests |
| S4 | `KEY:VAL` via gateway and direct CA | `CANCELLED` before the next key | sim tests |
| S8, S9 | drop at each position; drift into suggestions | exact `confirmed`; stop, no `enter` | `gateway -m devices` |
| S10 | reader on ~50 labelled captures | ≥ 49/50; zero false matches | fixture test |
| S11 | one search | one row, R14 +1, captures under the requester | gateway test |
| S12 | bad characters, empty, 40 bytes | refused with the allowed set | `test_policy.py` |
| S13 | full chain under `--sim` | A3–A9 | `gateway -m devices` |
| A2 | real TV, 10 runs | 10/10 exact, within T_TOTAL | session log, screenshots |

**Review gates:** Aman reviews this plan before phase 1, the phase 2 decisions before phase 3, and
the evidence before deploy.

**Open risks** (L = likelihood, C = consequence):
| # | Risk | L | C | Handling |
|---|---|---|---|---|
| 1 | Ten PVs, job ids and a heartbeat are more machinery than the feature deserves | Med | Low–Med | one state machine, fully tested; G is the fallback |
| 2 | CA isn't access-controlled, so anyone with CA access can write worker PVs | Low | Low | the IOC gate limits it; CA access hook later |
| 3 | The reader needs a heavy dependency | Med | Low–Med | phase 2 picks the lightest method that meets A6 |
| 4 | Searches land in the YouTube account history | High | Low–Med | can't be fixed in software; tell the household |
| 5 | An unprobed move differs from the grid | Low | Low | the planner avoids unprobed edges; checks correct the rest |
