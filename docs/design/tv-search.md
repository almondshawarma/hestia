# TV search: the TV IOC sets the limits, the gateway does the walking

**Tier 2:** it presses keys on a device in a shared room, adds PVs, and changes `gateway/access.py`
and the gateway's write path. **Addendum to** [`write-gateway.md`](write-gateway.md) and
[`tv-screenshot.md`](tv-screenshot.md). **Reviewer:** Aman, before hardware and the Obelisk.
**Status:** **baselined** at phase 0 (PR #8, merged 2026-12-06). **Revision 1** (this version)
changes the baseline before phase 1, for the reasons below. **Revision 1.1** answers Aman's review
of revision 1; Aman **approved** it, R1.6 included, and it is the **baseline** (PR #12, merged
2026-12-06). R1.14 records his note on approval. Drafted by Claude from the
contributor's decisions. The need is unchanged and reviewed. The acceptance check (§2) has been
reviewed by the contributor, including revision 1's revised A3, A5, A6, A7 and new A10, and
revision 1.1's revised A4, A5 and A7.
**TBD** values come from the layout survey (§8). Not yet checked against the NASA SE Handbook or the
ITER PCDH as a whole.

**Revision 1: what changed and why**
| # | Change | Why | Source |
|---|---|---|---|
| R1.1 | 7 PVs instead of 10: `ACK`, `HBT` and `PROG` dropped; the first key claims the job | less machinery, same limits in the IOC | contributor; open risk 1 |
| R1.2 | the IOC also stops a job past a **key budget** or **T_MAX**; "no key within T_IDLE" replaces the heartbeat | a looping worker still heartbeats; the IOC must limit progress, not just life | Aman's note 1 on PR #8; ITER R15 |
| R1.3 | any reported outcome ends at `DONE`; `FAULT` is for a broken controller only | an uncertain read isn't a fault | Aman's note 2 |
| R1.4 | `SEARCH:STAT` names the reason, including "capture limit" | a limit hit must not look like a broken TV | Aman's note 3 |
| R1.5 | S3's keys become an exact list, including the YouTube launch; only the worker decides when `enter` is safe | `enter` is the risky key; a launch via `APP:VAL` would cancel the search | Aman's note 4; Claude's review. *The launch part is superseded by R1.11* |
| R1.6 | **check at the end, not every chunk:** track the keyboard by dead reckoning with homing; screenshot before `enter` and after | 2 captures a search instead of ~8–10; clears the capture limit; fewer captures of a shared room | contributor; **changes a team decision: Aman agrees once R1.10 and R1.11 are in.** *R1.11 makes it 3 captures* |
| R1.7 | the reader: a colour check for the highlight, **Tesseract** OCR for the box, run offline in the gateway | light and testable (the reasons are restated in R1.13) | contributor |
| R1.8 | the worker stops on any screen it didn't cause; a phase 1 probe checks whether the TV reports physical-remote presses | the IOC can't see the physical remote unless the TV says so | Claude's review |
| R1.9 | MCP `tv_screenshot` used for the survey and for labelling; never as the search's reader | searches must work from the web, with no AI in the loop | contributor |

**Revision 1.1: answers to Aman's review of revision 1 (PR #12)**
| # | Change | Why | Source |
|---|---|---|---|
| R1.10 | every letter is typed with `enter`, so S9 and A5 now separate **letter presses** from the **final submit**; new S17: the planner keeps paths one key clear of any edge that leads off the keyboard, and where a letter sits on such an edge it re-homes first and walks a path that only moves away from the homing corner's walls (so a dropped key can only fall short, never overshoot); A5 gains a sim check that no letter press lands off the keyboard | a dropped arrow mid-word shifts the rest of the path, and the next letter's `enter` can open a suggestion or the sidebar on the shared screen; end-only checks (R1.6) would not catch it | Aman's review point 1 |
| R1.11 | the IOC launches YouTube itself as the job's first step (`launch_app`, which it already has), not counted as another command (new S18); the worker takes a screenshot before the `enter` on the sidebar's Search: **3 captures per search instead of 2**. Supersedes R1.5's YouTube launch by keys | the home row reorders with recent use, so opening YouTube by keys is an `enter` on an unchecked screen | Aman's review point 2 |
| R1.12 | the key budget counts the keys that open search, the homing after every word (and before edge letters), and the CLEAR on each retry (§5) | as written, a long query that is working could hit the budget and `FAULT` | Aman's review point 3 |
| R1.13 | the reader's gate is now **deterministic, offline, and never given the expected text**, replacing "no screenshot leaves the house" (which `tv_screenshot` already contradicts). The decision (Tesseract) stands | a vision model fails the last two: a reader told the query is biased to confirm it, which is A6's false match; and web and Discord searches have no AI in them | Aman's comment on PR #12 |
| R1.14 | S17 protects against **one** fault per word. Two drops that push the same way can overshoot the one-key margin, and a key the TV registers twice (a double) overshoots both the margin and a path from the homing corner, whose target sits on the edge (drops alone only fall short there). Recorded as open risk 10; the sim gains a double rate and a multi-fault run as evidence; phase 4 counts drops and doubles separately | the margin is one key; a double moves the wrong way for the rule that makes paths from home safe | Aman's note on approving PR #12 |

**Already decided:** searches may appear in the changelog (shared-area rule, gateway R9). **Key gap
0.2 s** (agreed with Aman), set by `HESTIA_TV_KEY_GAP_S`; it spaces every TV key, a person's
`KEY:VAL` included.

**Session 1 facts (2026-12-05):** YouTube's keyboard ignores WebSocket text (`send_text`). The TV
raises no keyboard event (`ms.remote.imeStart`) and reports nothing back for a key. Text sent with
no keyboard open is dropped. `up`, `enter` and `home` work. The TV drops the first (pairing)
connection. Search is the top item of the left sidebar. **So typing means walking YouTube's own
keyboard.** A documented search deep link would replace the walk the day one exists.

## 0. Principles applied

| Principle (source) | Here |
|---|---|
| PV name is the API (`NAMING.md`) | `SEARCH:*` rows go into `NAMING.md` before any IOC code |
| Never trust a command without a readback | `SEARCH:RBV` is the text a screenshot read from the box, not the worker's model |
| Every value has a quality flag (ITER R71) | `SEARCH:RBV` severity says whether the read is certain |
| IOC owns the device; gateway owns policy (`ARCHITECTURE.md`) | IOC holds the state, the key gate and the limits; gateway decides who and logs |
| One IOC per device class | the search lives in the existing TV IOC |
| Absolute limits at the lowest layer still running (ITER R15, R77) | the IOC's gate, key budget and timers stop the walk if the gateway fails |
| Common operating states (ITER R122; R83 qualifies alarms by state) | `SEARCH:STATE` maps onto `:COS` (§5) |
| No hidden knowledge (ITER R121) | the layout is data measured from screenshots |
| `--sim` is the factory test (`SDD.md`) | the full chain runs against a sim TV and a fake capture service |
| Conventional control, not safety | nothing here protects people; safe state = stop pressing keys |
| Everything goes through the gateway | the survey and the search use `KEY:VAL` and the gateway's capture path only |

## 1. Need and ConOps

**Need.** Anyone allowed to use the living-room TV can start a YouTube search by typing a query into a
front-end (web, MCP; Discord later), without steering the on-screen keyboard. The search that runs is
the one they typed, as read back from the screen, and no key is pressed unless the TV's IOC allows it.

**Today:** open YouTube, walk to Search, then press keys one at a time on the web keypad.

```
front-end ─POST /write SEARCH:VAL─▶ gateway ─CA put─▶ TV IOC: STATE=REQUESTED, JOB=n,
                                                              launch_app(YouTube) ─▶ TV
                                    search worker ◀─ polls STATE/JOB
                                      SEARCH:KEY n:<key> ─▶ IOC gate + limits ─▶ send_key ─▶ TV
                                      (the first key claims the job: RUNNING)
                                      capture on the sidebar's Search, before the submit, after it
                                      (logged under the requester)
                                      RBV, RES ─▶ IOC: DONE (or FAULT on a limit)
```

**Normal:** the gateway checks the query and writes `SEARCH:VAL`. The IOC opens job n
(`REQUESTED`) and launches YouTube itself, with the app launch it already has; its own launch does
not cancel the job. The worker walks from YouTube's landing screen to the sidebar's Search through
`SEARCH:KEY`, and the first key claims the job (`RUNNING`). Before pressing `enter` on Search, it
takes a screenshot: YouTube must be open with the highlight on Search. It presses `enter`, CLEARs the
box, homes the highlight to a measured corner, and types by dead reckoning, re-homing after each
word. Every letter is typed with `enter`, so the planner keeps each path one key clear of any edge
that leads off the keyboard, or, for a letter on such an edge, re-homes and walks away from the
homing corner's walls (S17). The IOC forwards each key only for job n, only from the exact list, and
only within the key budget and T_MAX. Before the final submit (`enter` on SEARCH), the worker takes
a screenshot: the highlight must be on SEARCH and the box must read exactly the query. It submits,
takes a third screenshot to confirm the results page, and writes `RES = confirmed`. The job goes
`DONE`, and the gateway completes the person's log row.

**Off-normal:**
| Situation | Who | Result |
|---|---|---|
| Any other TV command, from any path (direct CA included), but not the IOC's own launch for job n | IOC | `CANCELLED` at once; later keys for job n refused |
| The IOC's YouTube launch is refused (TV can't launch it) | IOC | `SEARCH:VAL` refused; no job opens; `STAT` says why |
| YouTube opens somewhere other than its landing screen (e.g. resumes a video), or the highlight isn't on the sidebar's Search | Worker | the check on Search sees it: stop without `enter`; `error` |
| A physical-remote press, if the TV reports it (phase 1, L6) | IOC | `CANCELLED` |
| A physical-remote press the TV doesn't report | Worker | the next check sees a screen it didn't cause: stop, `error` |
| A dropped arrow key mid-word | Worker | the planner's margin (S17) keeps the next letter press on the keyboard; the pre-submit check catches the wrong text |
| Worker crashes or hangs | IOC | no key within T_IDLE: `FAULT`, gate closed |
| Worker loops and keeps sending keys | IOC | key budget or T_MAX reached: `FAULT`, gate closed |
| Nobody claims the job | IOC | no key within T_ACK: `FAULT` |
| Key or report for an old job | IOC | refused (job id mismatch) |
| Pre-submit check: box doesn't match | Worker | CLEAR, re-home, retype; after **N_RETRY** tries, `RES = unconfirmed` |
| Pre-submit check: highlight not on SEARCH, or the search screen gone | Worker | stop without the submit; `error` |
| Screenshot fails, the capture limit is hit, or the read is uncertain | Worker | stop; `unconfirmed` or `error`; `STAT` says which (e.g. "capture limit") |
| Unsupported characters, empty, > 39 bytes | Gateway | refused, naming the allowed set |
| TV off, or `HESTIA_TV_CONTROL` off | IOC | refused; stays `IDLE`; `STAT` says why |

## 2. Acceptance check

1. **Layout measured first.** Before any keyboard code, both keyboard pages (letters, numbers) and
   every move the grid can't predict are recorded as data, each entry citing its screenshot.
2. **It works.** From the web, on the real TV starting at home, an allowed query ends `confirmed` with
   YouTube showing results for exactly that query (checked by a person), within **T_TOTAL**, in 10 of
   10 runs. T_TOTAL is estimated at ~15–20 s for 12 characters and set from phase 4.
3. **The IOC is in control.** *(revised)* Kill the worker mid-search: `FAULT` within T_IDLE, and no
   key reaches the TV after that. A worker that loops sending keys is stopped at the key budget or
   T_MAX. A `SEARCH:KEY` while not `RUNNING`, for another job, or off the key list never reaches the
   driver.
4. **The person wins.** `KEY:VAL`, `APP:VAL`, `SRC:VAL` or `PWR:VAL` mid-search, through the gateway or
   direct CA, cancels before the next key. *(1.1)* The IOC's own YouTube launch for the job does
   not cancel it.
5. **Dropped keys are caught before the submit, and no letter lands off the keyboard.** *(revised;
   1.1)* In sim, with one key dropped at each position of a test query, every job ends either
   `confirmed` with the exact query (after a retype) or `unconfirmed`. None is ever `confirmed` with
   the wrong text; **no letter press ever lands off the keyboard**; and the final submit is never
   pressed with the highlight off SEARCH.
6. **No false confirmation.** *(revised)* On ~50 labelled real screenshots, the reader gets the box
   text and the highlight right in ≥ 49 of 50 and **never** reports a false match. `confirmed` also
   requires the results page.
7. **One write per person.** *(revised; 1.1)* One log row with the final verdict and one R14
   count. Internal keys and the IOC's launch don't count. Three screenshots per search, plus two per
   retry, logged under the requester and counted against the capture limit.
8. **Values.** Unsupported characters, control characters, empty and 40-byte queries are refused,
   naming the allowed set, via the web, the bot and the MCP.
9. **Factory test in `--sim`.** The full chain runs in the gateway's device tests. SDD's checks pass:
   uppercase names, `:VAL` with `:RBV`, a unique `alarm_group` per readback, and a `STAT`.
10. **The reader is light.** *(new)* The gateway image grows by ≤ 50 MB, one box read takes ≤ 0.5 s
    on the Obelisk, and with Tesseract missing a search ends `unconfirmed` while the rest of the
    gateway keeps working.

## 3. Requirements

| ID | The TV search shall… | Why | Ver. | Src |
|---|---|---|---|---|
| S1 | not fix the keyboard model until the survey has captured both pages, probed unpredictable moves, and found a homing corner | design from evidence | I | A1, R121 |
| S2 | let the IOC own the job state (`IDLE`, `REQUESTED`, `RUNNING`, `DONE`, `CANCELLED`, `FAULT`) | the IOC controls its device | T, I | A3 |
| S3 | forward a worker key only while the named job is `RUNNING`, and only keys on an exact list fixed in phase 2 (the keys from YouTube's landing screen to the sidebar's Search included) | a limit independent of the gateway | T | A3, R15 |
| S4 | cancel on any other TV command reaching the IOC, from any path, and on a physical-remote press if the TV reports one; the IOC's own launch for the job (S18) is not another command | the person wins | T | A4 |
| S5 | go `FAULT` and close the gate when no key arrives within T_ACK of `REQUESTED` or T_IDLE while `RUNNING`, or when the job passes its key budget or T_MAX | safe without the gateway; limits progress, not just life | T | A3, R15, R77 |
| S6 | tag every worker key and report with its job id; drop mismatches | stale data can't move a new job | T | A3 |
| S7 | run the walk and the checks in the gateway's worker, through its key pacing and capture path | screenshots stay logged and limited | I | contributor's direction (2026-12-06) |
| S8 | start each job from a known state (CLEAR, then home), track the highlight and the box by dead reckoning, and re-home after each word | errors can't carry across words | T | A5 |
| S9 | press `enter` on the sidebar's Search only after a screenshot shows YouTube open with the highlight on it; press the final submit only after a screenshot shows the highlight on SEARCH and the box matching; on a mismatch retype at most N_RETRY times; stop on any screen it didn't cause | the two `enter`s that leave the keyboard are the ones that can open the wrong thing | T | A5, Aman's review point 2 |
| S10 | match only on a certain read; publish it on `SEARCH:RBV` with NO_ALARM if certain, INVALID if not; `confirmed` needs the results page too | readback and quality; misreads never confirm | T | A6, R71 |
| S11 | count as one write by the person (one log row, one R14); log screenshots under the requester | the log shows what people asked for | T | A7 |
| S12 | accept only surveyed characters in the decided set, 1–39 bytes, checked in the gateway | one check for every front-end (gateway R3) | T | A8 |
| S13 | run end to end under `--sim` with a fake capture service | develop without hardware | T | A9 |
| S14 | end at `DONE` for any reported outcome, with the outcome in `SEARCH:RES`; `FAULT` only for S5 | Fault means a broken controller | T | Aman's note 2 |
| S15 | name the reason in `SEARCH:STAT` for every refusal, stop and fault, including the capture limit | a limit hit must not look like a broken TV | T | Aman's note 3 |
| S16 | read screenshots offline in the gateway, deterministically, without being given the expected text; a missing or failing reader ends the search `unconfirmed` and affects nothing else | web and Discord searches have no AI in them; a reader told the answer is biased to confirm it (A6); the gateway stays up | T, I | A6, A10, Aman's comment on PR #12 |
| S17 | plan every letter press so that one dropped key earlier in the word can't put it off the keyboard: paths stay one key clear of any edge that leads off it, and a letter on such an edge is reached by re-homing and moving only away from the homing corner's walls | each letter is an `enter`; off the keyboard it opens a suggestion or the sidebar on the shared screen | T | A5, Aman's review point 1 |
| S18 | launch YouTube itself as the job's first step, with the app launch the IOC already has, and refuse the search if the launch is refused | the TV's home row reorders with use, so opening YouTube by keys is an unchecked `enter` | T | A4, Aman's review point 2 |

## 4. Alternatives

**Where the work lives.** Gate: screenshots go through the gateway's log and limit. Weights fixed
before scoring: layering 30 %, safe when a layer fails 25 %, sees every TV command 15 %, effort 15 %,
few parts 15 %. (The S-lite row is scored by Claude for revision 1.)

| Option | Gate | Layer | Safe | Sees all | Effort | Parts | **Score** |
|---|---|---|---|---|---|---|---|
| **S-lite. IOC gate and limits, 7 PVs** (revision 1) | pass | 4 | 5 | 5 | 3 | 3 | **4.10** |
| S. IOC gate, heartbeat hand-off, 10 PVs (phase 0) | pass | 4 | 5 | 5 | 2 | 2 | 3.80 |
| G. Gateway does it all; IOC holds plain PVs | pass | 2 | 2 | 4 | 4 | 4 | 2.90 |
| I. IOC does it all, calling the capture service | **fail** | | | | | | |

**Decision: S-lite.** It keeps the IOC's gate and adds the limits that make a heartbeat unnecessary.
G has no layer below the gateway to stop a buggy walk, and it can't see direct CA.

**How often to check.** Gate: a search must have a readback (`NAMING.md`). A, typing blind by dead
reckoning with no screenshots, **fails**: it can't confirm, and it could press `enter` off the
keyboard.
| Option | Captures | Drop found | Notes |
|---|---|---|---|
| **B. Check on the sidebar's Search, before the submit, and after it** (1.1) | 3 | before the submit; costs a retype | clears the capture limit; fast. Needs S17, because nothing checks between letters |
| C. Check every word or 5 characters (phase 0) | ~8–10 | within a chunk | a third search in a minute can hit the capture limit |

**Decision: B**, with S17's margin for the letter presses (Aman agrees once R1.10 and R1.11 are
in). **What would change it:** phase 4 finds drops common at 0.2 s (raise the gap first, then move
to C), phase 1 finds no safe homing corner (C), or phase 2 finds letters S17 can't protect (C for
the words that contain them).

**The reader.** Gate *(1.1)*: the reader must be **deterministic, offline, and never given the
expected text**. A vision model **fails** the last two. (Revision 1 gated on "no screenshot leaves
the house", but `tv_screenshot` already sends captures to Claude when a person asks, and
`tv-screenshot.md` accepts that.) Why it's the right gate: web and Discord searches have no AI in
them, so a vision API would put a key and a cost per search in the gateway and fail whenever the
internet or the API is down. Asked "does the box say `lofi beats`?" over a blurry crop of `lofi
bets`, a model will often say yes, which is A6's false match. Tesseract reads without knowing the
query, the code compares the strings afterwards, and the same image always gives the same answer,
so A6 stays proven. A local read is under 0.5 s (A10); an API call is 1–3 s, more than once a
search. Claude via `tv_screenshot` stays where R1.9 puts it: the survey and the labelling, with a
person confirming.
| Option | Adds | Notes |
|---|---|---|
| **Tesseract**, cropped to the box, single line, limited to the keyboard's characters | ~30–40 MB (estimate) | well-known; handles any query |
| Template matching from the survey's captures | nothing | more code; breaks on a YouTube font change |

**Decision: Tesseract** for the box and a **colour check** at the measured key positions for the
highlight. Fall back to template matching if Tesseract misses A6 or A10, or if 720-pixel-wide
captures make the box unreadable (phase 1, L5).

## 5. Hand-off: IOC controller, gateway worker

PVs, prefix `HES:LR:TV1:`. Writers are enforced by `access.py` for front-ends, and only by
convention for direct CA until the CA access hook exists.

| PV | Type | Writer | Meaning |
|---|---|---|---|
| `SEARCH:VAL` | STRING ≤ 39 | front-end via gateway | the query |
| `SEARCH:RBV` | STRING | worker | box text the last screenshot read; severity = certainty |
| `SEARCH:STATE` | ENUM | IOC | job state (S2) |
| `SEARCH:STAT` | STRING | IOC | the reason, readable (S15) |
| `SEARCH:JOB` | LONG | IOC | job id, +1 per accepted command |
| `SEARCH:KEY` | STRING | worker | `<job>:<key>`, gated by S3 and S5; the first one claims the job |
| `SEARCH:RES` | STRING | worker | `<job>:confirmed` / `unconfirmed` / `error:<reason>` |

| From | Event | To |
|---|---|---|
| `IDLE`/`DONE`/`CANCELLED`/`FAULT` | `SEARCH:VAL` accepted (TV on, writes on, YouTube launch accepted) | `REQUESTED`, `JOB += 1` |
| `REQUESTED` | first `SEARCH:KEY` for this job / none within T_ACK | `RUNNING` / `FAULT` |
| `RUNNING` | `RES` for this job, any outcome | `DONE` |
| `RUNNING` | no key within T_IDLE, key budget passed, or T_MAX passed | `FAULT` |
| `REQUESTED`, `RUNNING` | any other TV command, a reported remote press, or a new `SEARCH:VAL` | `CANCELLED` (a new search goes `REQUESTED`) |

- **The limits live in the IOC and cost no PVs.** *(1.1)* Key budget = (open + CLEAR + Σ homing +
  length × W_MAX + submit) × (1 + N_RETRY), where *open* is the keys from YouTube's landing screen
  to the search keyboard, *Σ homing* sums the homing after every word and before every letter on an
  edge that leads off the keyboard (S17), and W_MAX is the longest walk between two keys. T_ACK
  exceeds YouTube's launch time (T_OPEN) plus the first key. T_IDLE exceeds the slowest screenshot
  check. All are set in phase 2 from the survey.
- **The launch is the IOC's** *(1.1)*. On an accepted `SEARCH:VAL`, the IOC calls the driver's
  `launch_app` for YouTube before opening the job; that call is part of the job, not another
  command (S4). If the launch is refused, so is the write, and `STAT` says why. The worker never
  uses `APP:VAL`.
- **`:COS` mapping** (if adopted): `IDLE`/`DONE`/`CANCELLED` map to Ready, `REQUESTED` to
  Initializing, `RUNNING` to Executing, `FAULT` to Fault, and TV off to Not Ready.
- **Why `SEARCH:KEY` and not `KEY:VAL`:** `KEY:VAL` is a person taking over, and it cancels the
  search. The worker needs its own gated path.
- **The person's answer:** a search outlasts the gateway's 8 s TV timeout. So the gateway answers
  `sent` with the job id once the job is `REQUESTED`, and completes the log row when `RES` arrives.
  Front-ends follow `STATE`, `STAT` and `RBV`.
- **The worker polls** `STATE`/`JOB` with fresh reads, on purpose: a job is seconds long and polling
  is simplest to test. Strong refs to any caproto object (`CLAUDE.md` gotchas).

## 6. Hazards and failure modes

**Privacy:** the query shows on the shared screen, goes into the changelog (team decision) and lands
in the signed-in YouTube history (household told). Each check is a logged capture of a shared room:
three per search under revision 1.1. **Equipment:** raw vendor keys can open the service menu, and an
`enter` off the keyboard (a letter press after a drop, or an unchecked launch) can open YouTube
Settings, a suggestion or a sidebar item on the shared screen. There is no physical hazard. **Safe state:** gate
closed, nothing pressed, `STATE`/`STAT` say why.

| Part | Failure | Effect | Detected by | Sev. | Mitigation |
|---|---|---|---|---|---|
| Worker | dies or hangs | TV left mid-walk | no key within T_IDLE | Low | S5 |
| Worker | loops sending keys | keys keep reaching the TV | key budget, T_MAX | Med | S5, S3 |
| Hand-off | stale key or report | new job moved by old data | job id | Low | S6 |
| IOC | down | no keys reach the TV | gateway reads fail | Low | fails safe |
| Dead reckoning | dropped key, drift | wrong text; highlight off SEARCH | pre-submit check | Low–Med | S8 homing; S9 no blind submit |
| Dead reckoning | dropped arrow mid-word | a letter's `enter` off the keyboard opens a suggestion or the sidebar | nothing until the end, by design (B) | Med | S17 margin and monotonic paths from home; A5's sim check |
| Dead reckoning | two drops, or a doubled key, in one word | as above: S17 covers one fault per word | nothing until the end | Med | phase 4 counts them; open risk 10 |
| Launch | YouTube resumes a video or another screen | worker keys move the wrong screen | check on the sidebar's Search | Low | S18 (no key path from home), S9 |
| Physical remote | pressed mid-search | worker keys move the wrong screen until the check | L6 report, else the next check | Low–Med | S4, S9; open risk 6 |
| Reader | false match | wrong query `confirmed` | nothing, by construction | Med | S10; S16 (never given the query); A6; results page as a second signal |
| Reader | Tesseract missing or crashes | no reads | exception | Low | S16: `unconfirmed`, gateway unaffected |
| Layout | YouTube update | checks fail | repeated `unconfirmed` | Low | re-run the survey |
| `SEARCH:KEY` | direct CA write | keys outside a search | none | Low | S3, S5; CA access hook later |

## 7. Interfaces

| Boundary | Change | Owner |
|---|---|---|
| PV namespace | the seven `SEARCH:*` PVs; `NAMING.md` rows first | Aman, PR |
| TV IOC (`ioc/tv_ioc.py`) | PVs, state machine, gate, key list, key budget, T_ACK/T_IDLE/T_MAX, cancel-on-command; the job's own YouTube launch via the driver's `launch_app` (S18); uppercase names; unique `alarm_group` for `RBV` and `STATE` | IOC owners, PR |
| TV driver | **no change** unless L6 finds a remote-press event; then the IOC subscribes to it | IOC owners, PR |
| Sim driver | keyboard model built from survey data, with a drop rate and a double rate (a key registered twice) | IOC owners, PR |
| `access.py` | front-ends may write `SEARCH:VAL` only; S12 value check | Aman, PR |
| Gateway worker (new) | dead-reckoning planner with S17's margin, homing, keys via the `tv_key` lane, three captures per search via the capture path under the requester | Aman, PR |
| Gateway reader (new) | crop, colour check, Tesseract; never given the query (S16); `pytesseract` in `gateway/requirements.txt`; `tesseract-ocr` and `tesseract-ocr-eng` in `gateway/Dockerfile` | Aman, PR |
| Gateway write path and log | `sent` with the job id; row completed with the verdict | Aman, PR |
| Web / MCP | search box plus `STATE`/`STAT`/`RBV`; MCP via `set_pv`. `tv_screenshot` stays a separate read | Aman, PR |

## 8. Plan and verification

Each phase ends at a gate. Nothing in a later phase starts before the gate.

**Phase 0: review.** Done: PR #8. **Revision 1** was reviewed by Aman (PR #12, changes requested);
**revision 1.1** (this version) answers that review, and Aman approved it, R1.6's change to the
team's check-cadence decision included (PR #12, merged 2026-12-06). Phase 1 may start once its own
preconditions hold.

**Phase 1: layout survey (S1).** Needs the screenshot service confirmed deployed and **Aman's OK**.
Keys via `KEY:VAL`, YouTube opened with `APP:VAL` (as the IOC will do it, S18; there's no search job
to cancel yet), captures via the MCP's `tv_screenshot` (or `POST /screenshot`), at a time when
nobody is watching. Budget: ~30 keys and ~22 screenshots (~2–3 min), within R14 (20 keys/min) and
the limit of 30 captures a minute.

| # | Do | Get |
|---|---|---|
| L1 | launch YouTube with `APP:VAL` from home, and once more with YouTube already open; screenshot each; walk to the sidebar's Search, screenshot, `enter` | YouTube's landing screen and whether a launch resumes elsewhere; the keys from landing to Search (for the key list); start cell on the keyboard; T_OPEN |
| L2 | (same screenshot) | letters grid |
| L3 | `&123`, `enter`; screenshot; switch back | numbers grid, page-switch cost |
| L4 | ~10–15 single presses at edges and wide keys (SPACE, CLEAR, SEARCH), screenshot each | exits, walls and wraps; **which edges lead off the keyboard (S17)**; **a corner that holds under repeated presses, for homing** |
| L5 | type two letters, screenshot; CLEAR, screenshot | the box's crop region; whether its text is readable at 720 pixels wide; the clear step |
| L6 | a person presses the physical remote while the TV connection is watched | whether the TV reports remote presses (decides S4's second half) |

Mid-grid moves aren't probed, because the screenshots predict them. An unprobed edge counts as
unknown, and the planner never uses one. Record results in a survey record (data plus screenshots)
and the build journal.

**Phase 2: decide from the survey:**
- the representation (grid plus exceptions, or a move graph) and the planner;
- whether digits go in the first set;
- the homing corner;
- the edges that lead off the keyboard, S17's margin, and which letters need a monotonic path from
  home (if any can't be protected, B changes to C for words that contain them);
- **the exact key list** (S3);
- W_MAX, the key budget (by §5's formula), T_ACK, T_IDLE, T_MAX and N_RETRY;
- the crop region and the colour check;
- whether the IOC can detect the remote (L6).

Record each with its evidence here, then Aman reviews.

**Phase 3: build against sim, in this order:**
1. PVs and `NAMING.md` rows;
2. the IOC controller with its limits;
3. the sim keyboard;
4. the gateway worker;
5. the reader, tested on phase 1's screenshots, with its image size and read time measured (A10).

A3–A5 and A7–A10 pass.

**Phase 4: real TV.** Label ~50 captures (Claude reads them through `tv_screenshot`, a person
confirms) and judge A6. Confirm the 0.2 s gap: count retypes caused by drops, and raise the gap if
they're common. **Count drops and doubles separately** (R1.14), from the box text at the pre-submit
check against the planned path: a missing letter is a dropped `enter`, a repeated letter a doubled
`enter`, a letter short of the planned one a dropped arrow, and one past it a doubled arrow. Count
words with two or more faults. These set open risk 10's likelihood. Set T_TOTAL. Then run A2 (10 runs). Aman reviews the evidence and deploys.

| Req. | Step | Expected | Evidence |
|---|---|---|---|
| S1 | inspect the survey record | both pages, the probed moves and a homing corner, each with a screenshot | survey record |
| S2, S6, S14 | every §5 transition, sim | as tabled; any `RES` ends `DONE` | IOC tests |
| S3, S5 | kill the worker; loop the worker; stray or off-list `SEARCH:KEY` | `FAULT` within T_IDLE, or at the budget or T_MAX; nothing reaches the driver | sim tests |
| S4 | `KEY:VAL` via gateway and direct CA (and a reported remote press, if L6 finds one) | `CANCELLED` before the next key | sim tests |
| S18 | a search from home, from YouTube mid-video and from another app; the launch refused | the IOC's launch doesn't cancel its job; an unexpected screen stops at the check on Search; a refused launch refuses the write | sim tests |
| S8, S9, S17 | drop at each position; drift off the keyboard | no letter press off the keyboard; exact `confirmed` after a retype, or `unconfirmed`; never submit off SEARCH | `gateway -m devices` |
| S17 (R1.14) | sim with two drops in a word, and with one doubled key, at each position | **reported, not pass/fail:** how often a letter press lands off the keyboard, per fault type | sim test output, read with phase 4's counts |
| S10 | reader on ~50 labelled captures | ≥ 49/50; zero false matches | fixture test |
| S11 | one search | one row, R14 +1, three captures under the requester | gateway test |
| S12 | bad characters, empty, 40 bytes | refused with the allowed set | `test_policy.py` |
| S13 | the full chain under `--sim` | A3–A10 | `gateway -m devices` |
| S15 | capture limit hit mid-search (fake capture service) | stop; `STAT` = "capture limit" | gateway test |
| S16, A10 | build the image; time reads; remove Tesseract; inspect the reader's signature | ≤ 50 MB, ≤ 0.5 s; search `unconfirmed`, other writes fine; the reader takes an image and returns text, never the query | build log, gateway test, code review |
| A2 | real TV, 10 runs | 10/10 exact, within T_TOTAL | session log, screenshots |

**Review gates:** Aman reviews revision 1 before phase 1, the phase 2 decisions before phase 3, and
the evidence before deploy.

**Open risks** (L = likelihood, C = consequence):
| # | Risk | L | C | Handling |
|---|---|---|---|---|
| 1 | Seven PVs and an IOC state machine are still more than a search box needs | Low | Low | one state machine, fully tested; down from ten PVs |
| 2 | CA isn't access-controlled, so anyone with CA access can write worker PVs | Low | Low | the IOC gate and limits contain it; CA access hook later |
| 3 | Tesseract misreads the 720-pixel-wide box text | Med | Low–Med | L5 checks readability first; template matching is the fallback; a misread ends `unconfirmed`, never `confirmed` (S10) |
| 4 | Searches land in the YouTube account history | High | Low | accepted; household told |
| 5 | An unprobed move differs from the grid | Low | Low | the planner avoids unprobed edges; the pre-submit check catches the rest |
| 6 | A physical-remote press the TV doesn't report goes unseen until the next check, so the worker's keys move the person's screen for up to one query's worth of keys | Med | Low | L6 may let the IOC cancel at once; else stop at the check; the key budget bounds it |
| 7 | Drops are common at 0.2 s, so many searches need a retype | Low–Med | Low | phase 4 counts them; raise the gap, then consider per-chunk checks (C) |
| 8 | The keyboard isn't a clean rectangle (wide keys, a page-switch key), so S17's "a dropped key only falls short" doesn't hold for some letter | Low–Med | Low–Med | phase 2 checks every letter against the survey; A5's sim check proves it per position; per-word checks (C) for words with an unprotected letter |
| 9 | Launching YouTube while it's open resumes a video or a menu, not the landing screen | Med | Low | L1 measures it; the check on Search stops the job without `enter` |
| 10 | Two drops in one word, or a doubled key, carry a letter press off the keyboard; S17 covers one fault per word, and a double defeats a path from home (R1.14) | TBD (phase 4) | Low–Med | phase 4 counts drops, doubles and multi-fault words; if they matter, in order of cost: re-home every few letters instead of every word, widen the margin to two keys where the grid allows, check per word (C) for the words affected |
