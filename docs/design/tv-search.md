# TV search: type a YouTube search from any front-end

**Tier 2:** it writes to a device in a shared room, adds to the PV namespace, and changes
`gateway/access.py` and the gateway's write path, interfaces every front-end builds against.
**Addendum to** [`write-gateway.md`](write-gateway.md) and [`tv-screenshot.md`](tv-screenshot.md).
It answers the question the gateway's key-gap experiment raised: can the TV take text directly? On
YouTube it can't (§9), so this is the keyboard walk that experiment anticipated, checked by
screenshots. **Reviewer (gate before hardware and the Obelisk):** Aman.
**Status:** drafted by Claude 2026-12-05; revised after session 1 (§9) from typing text to walking
YouTube's keyboard; revised 2026-12-06 with the decisions below. Need, acceptance check and §3–§8
**not yet reviewed** (by the contributor, then Aman). Values marked **TBD (Mn)** come from session 2
(§9). Not yet checked against the NASA SE Handbook or the ITER PCDH (do that before review, as
`write-gateway.md` §9 did).

**Decisions (2026-12-06, the contributor, to be confirmed at Aman's review):**
- **Digits are out of v1.** Only the keyboard's first page.
- **The checking loop lives in the gateway** (§4 says what follows from that: the gateway runs the
  whole search).
- **Check by screenshot after each word or every 5 characters, whichever comes first.**
- **Searches may be visible in the changelog**, under the usual shared-area rule (gateway R9).

## 1. Need and ConOps

**Need (draft).** Anyone who may use the living-room TV can start a YouTube search by typing the
query into a front-end (web, MCP; Discord later), without steering the TV's on-screen keyboard
themselves. The query that runs is the one they typed, checked on screen, and the keys pressed for
them never leave YouTube's search screen.

**Today.** The web remote has a keypad (`KEY:VAL`). Searching means opening YouTube, walking to
Search, then one press per keyboard step and one per letter, by hand. Two people on the remote at
once garble it.

**Normal.** A roommate types "lofi hip hop" in the web's search box. The front-end writes
`HES:LR:TV1:SEARCH:VAL` through the gateway as usual (one write, one log row). The gateway runs a
**search job**:
1. brings YouTube to the front if it isn't (as `APP:VAL` does) and checks `APP:RBV`;
2. opens Search (**TBD, M1**), waits **T_OPEN (TBD, M2)**, homes the highlight and presses CLEAR;
3. takes a screenshot: the keyboard is showing, the box is empty, and the highlight is where it
   should be;
4. types in **chunks**: a word or 5 characters, whichever ends first. Keys go one by one through
   the gateway's paced TV key queue (`KEY:VAL`).
5. after each chunk, takes a screenshot and reads the search box and the highlight. On a match it
   goes on; on a mismatch it corrects from where the highlight really is (backspace, retype);
6. at the end, checks that the whole query is in the box, presses SEARCH, then takes one more
   screenshot to see that results came up.

The gateway writes progress to `SEARCH:STAT` (`opening`, `typing 5/12`, `checking`, `fixing`,
`submitted`) and answers `confirmed` only if the final checks pass.

**Off-normal.**
| Situation | What should happen |
|---|---|
| YouTube doesn't come to the front, or leaves it mid-search | Stop; nothing more is pressed; `STAT = error` with the reason |
| Someone else writes to the TV mid-search (key, app, input, power), from any front-end | The person at the remote wins: the gateway stops the job before its next key, `STAT = cancelled` |
| A second search arrives mid-search | The running one stops (`cancelled`); the new one starts again from CLEAR |
| A check finds a wrong or missing character | Correct from the observed position; after **N_FIX (TBD)** failed corrections in one chunk, stop with `error` |
| A check finds the highlight off the keyboard, or the search screen gone | Stop at once (no `enter`); `STAT = error` |
| No usable screenshot (capture service down, protected content) | **Proposed:** refuse or stop (fail closed, as the gateway does elsewhere); an unchecked mode would be a separate, explicit decision |
| A character not on the first keyboard page (digits, symbols, accents) | Refused by the gateway with the allowed set, from every front-end |
| Empty or > 39 bytes | Refused by the gateway with a reason |
| TV off or unreachable; writes disabled (`HESTIA_TV_CONTROL`) | `STAT = error` / `refused` with the reason; nothing pressed |

## 2. Acceptance check (draft)

1. **It works.** From the web, against the real TV starting on its home screen, a query from the
   allowed set (1–39 bytes) ends `confirmed`, with YouTube showing results for exactly that query
   (checked by the person at the TV), within **T_TOTAL (TBD, M7)**, in 10 of 10 runs.
2. **Paths stay on the keyboard.** For every ordered pair of allowed characters, the planned path
   uses only measured moves and passes through no exit cell (unit test over the layout table).
3. **Dropped keys get caught.** In the sim, with one dropped key injected at every position of a
   test query, the job finishes with the exact query and `confirmed`, and the highlight never
   reaches the sidebar (sim test).
4. **No false confirmation.** The screen reader, run on the recorded real captures from session 2
   (**M8**), reads the box text and the highlighted key correctly in ≥ 49 of 50 and **never** reports
   a match that isn't there. A misread may cost an `unconfirmed`, never a wrong `confirmed`.
5. **The person at the remote wins.** Any other TV write during a search stops the job before its
   next key; no further key is pressed (gateway test).
6. **One write for the person.** A search is one write by the person: one log row with the final
   verdict, one count against R14. Its internal keys don't count against R14. Its screenshots are
   logged and limited as captures (gateway test).
7. **Values.** Digits, `?`, accents, control characters, empty and 40-byte queries are refused with
   a reason naming the allowed set; upper case is accepted and lower-cased. Checked through the web,
   the bot and the MCP (gateway test table).
8. **Honest status.** `SEARCH:STAT` and the verdict follow §3 S7 for every off-normal row
   (gateway and sim tests).
9. **Sim parity.** The sim TV models the keyboard (highlight, walls, exits, a configurable drop
   rate) and gives the gateway's tests a screen reading, so the whole job runs without hardware.

## 3. Requirements

| ID | The TV search shall… | Rationale | Ver. | Source |
|---|---|---|---|---|
| S1 | press keys only while YouTube is in front (`APP:RBV`, exact readback) and a check has shown the search screen, re-confirmed at every check | keys must never land in another app or the TV's menus | T | A1 |
| S2 | accept only characters on the keyboard's first page: `a–z`, space, `-`, `'`; upper case lower-cased; anything else refused in the gateway by kind | page switches add state and failure modes; digits are later | T | A7 |
| S3 | run at most one search per TV; a newer one stops the running one and starts again from CLEAR | the latest request is what the person wants | T | §1 |
| S4 | stop a running search before its next key when any other TV write arrives, from any front-end | interleaved keys mis-navigate; the person at the remote wins | T | A5 |
| S5 | accept 1–39 bytes, checked in the gateway by kind, the same for every front-end | a CA string holds 39 bytes; one check for all (gateway R3) | T | A7 |
| S6 | count a search as one write by the person (one log row, one R14 count); send its keys through the paced TV key queue, ≥ `TV_KEY_GAP_S` apart; count its screenshots under the capture limit | R14 counts what people asked for; the TV must not drop keys; captures keep their own limit (tv-screenshot) | T, I | A6 |
| S7 | report progress on `SEARCH:STAT` (`idle`, `opening`, `typing k/n`, `checking`, `fixing`, `submitted`, `cancelled`, `refused`, `error`, with the reason); answer `confirmed` only when the final check shows the exact query and results came up, `unconfirmed` when a check couldn't be read | gateway R7: never success from the command alone | T | A8 |
| S8 | obey the IOC's existing write gate, and run end to end against the sim | no new way to grab the TV; development without hardware | T | A9 |
| S9 | keep the keyboard out of the vendor driver: the layout, path planning and screen reading are YouTube data and logic in the gateway's search job, needing only the TV's generic remote keys | YouTube's keyboard isn't Samsung's; any TV with keys gets search | I | §7 |
| S10 | plan paths through measured moves only, never through an exit cell (suggestions, search bar, sidebar) | an `enter` off the keyboard runs a wrong search or opens a menu | T | A2 |
| S11 | home toward measured walls at the start, and whenever a check can't locate the highlight; homing never presses `enter` | a known starting point; recovery when the screen reading fails | T | A3 |
| S12 | clear the box with CLEAR before typing and submit with SEARCH | no leftover text from a previous search | T | A1 |
| S13 | check the screen after each word or every 5 characters, whichever comes first, and before and after submitting; correct mismatches from the observed highlight position, at most N_FIX times per chunk | a dropped key costs at most one chunk; the verdict rests on what the screen shows | T | A3, A4 |
| S14 | stop at once, without pressing `enter`, when a check shows the highlight off the keyboard or the search screen gone | the only state from which a key could open a menu | T | A3 |
| S15 | treat a screen reading as a match only when it is certain; an uncertain reading counts as a mismatch or `unconfirmed`, never a match | a false match is a wrong `confirmed`; a false mismatch only costs time | T | A4 |

## 4. Alternatives

**Gate first:** an option is scored only if it is shown to work on the real TV, or plausibly can be.
Weights, fixed before scoring: **reliable without anyone at the TV** 30 % · **keys and text never
land in the wrong place** 25 % · **fits the existing contracts** 20 % · **effort** 15 % · **speed**
10 %.

| Option | Gate (2026-12-05) |
|---|---|
| A. Type the query in one WebSocket `send_text` (the first draft's choice) | **Fails:** YouTube's keyboard ignored it (§9) |
| B. `TEXT:VAL` plus front-end key sequences | **Fails:** relies on the same `send_text` |
| C. A YouTube deep link carrying the search | **Fails for now:** no documented search parameter; only video ids (`v=<id>`) are known |
| **D. Walk YouTube's own keyboard with remote keys** | **Passes:** `up`, `enter` and `home` work inside YouTube on this TV |
| E. YouTube's own phone-to-TV link | **Fails for now:** unofficial, no stable spec |

**Decision (draft): D**, the only option through the gate. The first draft's scores are in this
file's git history. **What would change it:** C replaces D the day a documented YouTube search
parameter passes a DIAL test, because it needs no keys at all.

**Within D: open-loop or checked.** Decided 2026-12-06: **checked by screenshot**, after each word
or 5 characters. Captures work on this TV (`tv-screenshot.md`: a median 0.13 s, YouTube's keyboard
and highlight box included). A check every chunk keeps a 39-byte query to about 8–10 captures, well
within the capture limit. A capture after every key would exceed it.

**Where the loop lives.** Decided 2026-12-06: **the gateway**. The alternatives were:
- **The TV IOC calls the capture service directly.** It skips the gateway's capture log and limit,
  and the IOC would need the capture key.
- **A front-end (e.g. the MCP) runs the check.** Every front-end would need its own copy, and a
  search from the web would run unchecked.
- **Gateway checks, IOC types.** The two would have to pause and resume each other through PVs, a
  handshake with its own failure modes.

**What follows: the gateway runs the whole search**, not only the checks. It already owns the paced
TV key queue, the captures, the changelog and every front-end's TV writes, so it is the one place
that can type, check and see someone else's key arrive (S4). The IOC holds no search logic, only
two plain PVs (§7). **Cost:** the gateway grows from routing writes to running multi-step jobs
(open risk 3).

## 5. Keyboard model

**Layout (unverified).** From an illustration of YouTube's TV app, not a capture of this TV. Every
cell is **TBD (M3)** until a screenshot of the real keyboard matches it.

```
col:    0      1      2      3      4      5      6      7
row 0   A      B      C      D      E      F      G      ⌫
row 1   H      I      J      K      L      M      N      &123   (to the digits page: later)
row 2   O      P      Q      R      S      T      U      ·      (empty?)
row 3   V      W      X      Y      Z      -      '      ·      (empty?)
row 4   [ SPACE ]     [ CLEAR ]     [ SEARCH ]                  (wide keys, ~2 columns each)
left of col 0: suggestion chips, then the sidebar · above row 0: the search bar and mic
```

**Representation: a grid you can read, turned into moves you can trust.**
1. **Grid:** rows of labels, with wide keys marked by the columns they span. It reads like the
   screen, and a YouTube layout change is a reviewable diff.
2. **Derived moves:** left/right go to the next cell in the row; up/down go to the same column; a
   wide key covers every column it spans.
3. **Exceptions,** each marked *measured* or *assumed*:
   - where `up` from a wide key lands (**M4**);
   - what `right` does into column 7's empty cells;
   - edges: left → suggestions, up → search bar (exits); right and down → walls? (**M5**).

   The planner uses measured moves only (S10).
4. **Exit cells:** suggestions, search bar, sidebar. Never on a planned path.
5. **Planner:** breadth-first search over the moves (about 33 cells), from the highlight's
   **observed** position after each check, or the assumed one between checks.

**Homing (S11).** The left and top edges lead off the keyboard, so homing goes the other way. If
`right` and `down` are walls (**M5**), pressing them more times than the grid is wide puts the
highlight on **SEARCH** (bottom-right) from anywhere on the keyboard. With checks, homing is needed
only at the start and when a capture can't locate the highlight.

**Screen reader** (the gateway's half of each check; method **TBD, M8**):
- **Box text:** OCR of the search box crop, compared against the expected text.
- **Highlight:** locate the focus box, then map its position to a cell of the layout grid.
- Uncertain readings never count as matches (S15).
- **Trained and tested on real captures from session 2:** a recorded set, kept as test fixtures
  (TV screens with no personal content only).

**Cost.** ~4.5 presses per character on a 7 × 4 grid, plus homing, space trips and the checks
(each ~0.13 s to capture, plus the read). "lofi hip hop" ≈ 55–60 presses and 4 checks:

| `TV_KEY_GAP_S` | 1.0 s (placeholder) | 0.5 s | 0.2 s |
|---|---|---|---|
| ~60 presses | ~1 min | ~30 s | ~12 s |

The key gap still decides usability (**M7**).

## 6. Hazards and failure modes

**Top-down.**
- **People:** **privacy.** The query appears on the shared screen and in the changelog. Under the
  2026-12-06 decision, anyone who can see the living room can read it there (gateway R9). It also
  lands in the history of whichever YouTube account is signed in on the TV. Each check is a logged
  capture of the shared screen (tv-screenshot's rules). No physical hazard.
- **Equipment:** raw vendor keys can open the service menu; a key off the keyboard can open
  YouTube's Settings (sidebar).
- **Data:** none beyond the changelog.

**Safe state:** stop pressing; the TV stays where it is; `STAT` says why.

| Part | Failure mode | Effect | Cause | Detection | Sev. | Mitigation |
|---|---|---|---|---|---|---|
| Key path | a key is dropped | wrong letters within one chunk | TV busy, key gap too short | the next check | Low | S13 correction; measured `TV_KEY_GAP_S` |
| Key path | drift off the keyboard between checks | the highlight in the suggestions or sidebar | several drops within one chunk | the next check | Med | chunks ≤ 5 characters; S14 stops before any `enter`; S10 |
| Screen reader | **false match** | a wrong query is reported `confirmed` | OCR or highlight misread | — (by construction, nothing catches it) | Med | S15: certain-or-mismatch; exact comparison; A4 on recorded captures |
| Screen reader | false mismatch | slow, or `error` after N_FIX tries | misread | the log | Low | bounded by N_FIX; tune on recorded captures |
| Capture | unavailable mid-search | can't check | service down, protected content, firmware update | capture error | Low | stop (fail closed, proposed); `STAT` says why |
| Search job | stuck | holds the TV key queue | a bug, a hung capture | job age | Med | a per-search time limit T_MAX; the job counts toward `/health` |
| Layout | YouTube update moves keys or Search | checks fail, searches error out | app update | checks fail repeatedly | Low | layout is one reviewed table; re-record captures (open risk 2) |
| Concurrent use | keys interleave | mis-navigation | someone on the remote mid-search | the gateway sees the other write | Low | S4 |
| Driver | a raw vendor code sent | service menu | a code built from user input | inspection | Med | the planner emits only generic keys (`up`, `enter`, …); user text never becomes a key name |
| Input | out-of-set or oversize text | refused | a crafted value, e.g. from the MCP | gateway check | Low | S2, S5 |
| `SEARCH:STAT` | written by someone other than the gateway | misleading status | CA isn't access-controlled yet (gateway open risk 1) | — | Low | `access.py` refuses front-end writes to it; the later CA access hook |

## 7. Interfaces

| Boundary | Change | Who may change it |
|---|---|---|
| PV namespace | `HES:<A>:TV<n>:SEARCH:VAL` (STRING ≤ 39 bytes, the query) and `SEARCH:STAT` (STRING, progress); new `SEARCH` row in `docs/NAMING.md` | Aman, by PR |
| TV IOC (`ioc/tv_ioc.py`) | the two PVs, as plain records: **no search logic**. `SEARCH:STAT` is written only by the gateway | IOC owners, by PR |
| Gateway: write path (`gateway.py`) | a write to `SEARCH:VAL` starts a **search job** instead of a plain put. The job sends keys through the `tv_key` lane, captures through the screenshot path, writes `SEARCH:STAT`, and stops on any other TV write (S4). Verdict after the final check | Aman, by PR |
| Gateway: access (`access.py`) | `SEARCH:VAL` in `TV_WRITABLE` and `_STRING_SIGS`; the S2/S5 check in `coerce`; `SEARCH:STAT` not writable by front-ends | Aman, by PR |
| Gateway: search modules (new) | the YouTube keyboard (layout, moves, exits, planner) and the screen reader (box OCR, highlight). App data and logic, not vendor code (S9). The OCR method may add a gateway dependency (**M8**) | Aman, by PR |
| Changelog | one row per search with the final verdict; each check's capture logged as `<tv>:SCREEN` under the person (tv-screenshot); internal keys not logged as separate writes (**proposed**) | Aman, by PR |
| Driver contract (`ioc/drivers/tv/base.py`) | **no change** | — |
| Sim driver | models the keyboard: highlight, walls, exits, drop rate; gives tests a screen reading without OCR | IOC owners, by PR |
| Web / MCP / bot | web: a search box for `SEARCH:VAL` showing `SEARCH:STAT`; MCP gets it through `set_pv`; a bot alias later | Aman, by PR |

## 8. Verification

| Req. | Step | Expected | Evidence |
|---|---|---|---|
| S10 | plan every ordered pair of allowed characters | measured moves only; no exit cells | unit test (gateway) |
| S13, A3 | sim: one dropped key at every position of a test query | exact query, `confirmed`; never on the sidebar | gateway test against the sim |
| S14 | sim: drift into the suggestions between checks | stop at the check, no `enter`, `error` | gateway test |
| S15, A4 | screen reader on the recorded real captures (M8) | ≥ 49/50 correct; zero false matches | test over fixtures |
| S1 | sim: YouTube leaves the front mid-search | stop; `error`; no further keys | gateway test |
| S3, S4 | second search mid-run; `KEY:VAL` from another front-end mid-run | old `cancelled`; no keys after it | gateway test |
| S2, S5 | digits, `?`, `é`, `\n`, empty, 40 bytes; `LOFI` | refused with the allowed set; `LOFI` accepted as `lofi` | `gateway/tests/test_policy.py` |
| S6 | one search: the log, R14 count, capture count, key times | one search row; R14 +1; captures logged; gaps ≥ `TV_KEY_GAP_S` | gateway test |
| S7 | each off-normal row in §1, sim | `STAT` path and verdict as in S7 | gateway test |
| S8 | `--sim`, writes disabled | `refused` with the reason | sim test |
| S12, A1 | real TV, 10 runs from the home screen | 10/10 `confirmed` with the exact query, within T_TOTAL | session log, captures |

## 9. Measurement sessions

**Session 1 (2026-12-05, Aman's OK, a roommate at the TV; WebSocket remote and read-only REST
only).** It tested typing text directly (option A). IP Control wasn't paired, so the deployed IOC's
pairing wasn't put at risk.

| Q | Answer |
|---|---|
| Q1 | **No, for YouTube.** The search keyboard opened, but `send_text` never appeared in it |
| Q2 | Text with no keyboard open (home screen; YouTube with the box closed) is **silently dropped**: no error, no event |
| Q3 | **No keyboard event** from YouTube's keyboard (no `ms.remote.imeStart` within 8 s) |
| Q4 | Search is the top item of YouTube's left sidebar; the way there is likely `left`, `up`, `enter` (not yet confirmed) |
| — | `up`, `enter` and `home` work inside YouTube (the gate for D) |
| — | The TV dropped the **first** (pairing) WebSocket connection ~3 s after its first key; later connections were stable. (The keyboard walk can use IP Control keys instead.) |

**Session 2 (not yet run).** Its readback is screenshots instead of a roommate's eyes. Captures work
on this TV (`tv-screenshot.md` §7), so session 2 waits only for them to be **deployed** and for
Aman's OK. Read the screen with the MCP's `tv_screenshot` (or `POST /screenshot`), within the
30-per-minute capture limit: one capture per check, not per key. It measures:

| # | Measure |
|---|---|
| M1 | the key sequence to Search from YouTube's home, from a cold start |
| M2 | T_OPEN: time from Search's `enter` to a usable keyboard |
| M3 | the real layout vs §5, including column 7's empty cells and the wide keys' spans |
| M4 | where `up` from each wide key lands; where the highlight starts when Search opens |
| M5 | whether `right` and `down` are walls (decides homing) |
| M6 | that CLEAR empties the box, SEARCH submits, and what the results screen looks like (the final check) |
| M7 | the key-gap sweep: a test string at 1.0 / 0.5 / 0.3 / 0.2 / 0.15 s, with one capture of the search box per string to count dropped keys. This sets `TV_KEY_GAP_S` and T_TOTAL, shared with `write-gateway.md`'s experiment |
| M8 | a recorded set of ~50 labelled captures (box text and highlighted key: varied text, every row, wide keys, highlight off the keyboard). It picks the screen reader's method and is its test set (A4). Screens with no personal content only |

**Review gate:** Aman OKs session 2, then reviews this document with its results before anything is
built against the real TV or reaches the Obelisk.

**Open risks**, likelihood (L) and consequence (C):

| # | Scenario | L | C | Handling |
|---|---|---|---|---|
| 1 | ~~A roommate reads another's searches in the changelog~~ **Accepted 2026-12-06:** searches may be visible under the shared-area rule | — | — | Decided; tell the household |
| 2 | A YouTube update changes the layout or the screen's look, and checks start failing | Med | Low | Searches error out (safe); update the layout table and re-record captures |
| 3 | The gateway grows from routing writes to running multi-step jobs: a new single place for bugs to stop all TV control | Med | Med | A per-job time limit, `/health` reports stuck jobs, the job is a separate module with its own tests; **Aman to weigh at review** |
| 4 | The screen reader needs a heavy dependency (e.g. an OCR engine) in the gateway container | Med | Low–Med | M8 picks the lightest method that meets A4; template matching against the fixed keyboard may avoid OCR for the highlight |
| 5 | `right`/`down` aren't walls, so homing as designed doesn't exist | Med | Low | With checks, the highlight's observed position replaces homing in most cases; find another wall from M5 |
| 6 | A search lands in the signed-in YouTube account's history and recommendations | High | Low–Med | Can't be fixed in software; tell the household, or sign the TV into a shared account |
