# TV search: type a YouTube search from any front-end

**Tier 2:** it writes to a device in a shared room, adds to the PV namespace, and changes
`gateway/access.py`, an interface every front-end builds against. **Addendum to**
[`write-gateway.md`](write-gateway.md); it adds one kind of write and changes the gateway only where
§7 says. It answers the question that design's key-gap experiment raised: can the TV take text
directly? On YouTube it can't (§9), so this is the keyboard walk that experiment anticipated.
**Reviewer (gate before hardware and the Obelisk):** Aman.
**Status:** drafted by Claude 2026-12-05, revised the same day after the first measurement session
(§9) moved the decision from typing text to walking YouTube's keyboard. Need, acceptance check and
§3–§8 **not yet reviewed** (by the contributor, then Aman). Digits are out of v1 (contributor's
decision). Values marked **TBD (Mn)** come from the second session (§9). Not yet checked against the
NASA SE Handbook or the ITER PCDH (do that before review, as `write-gateway.md` §9 did).

**Related:** [`tv-screenshot.md`](tv-screenshot.md), merged 2026-12-06. Its session showed captures
work on this TV: a median 0.13 s, including YouTube's search keyboard with its highlight box. Captures
are wired through the gateway (`POST /screenshot`) and the MCP (`tv_screenshot`), but **not yet
deployed**. A screenshot is the readback this design lacks. v1 doesn't depend on it; v2 would (§4).

## 1. Need and ConOps

**Need (draft).** Anyone who may use the living-room TV can start a YouTube search by typing the
query into a front-end (web, MCP; Discord later), without steering the TV's on-screen keyboard
themselves, and the keys pressed for them never leave YouTube's search screen.

**Today.** The web remote has a keypad (`KEY:VAL`). Searching means opening YouTube, walking to
Search, then one press per keyboard step and one per letter, by hand. Two people on the remote at
once garble it.

**Normal.** A roommate types "lofi hip hop" in the web's search box → the gateway checks it (one
write, one log row) → `HES:LR:TV1:SEARCH:VAL` → the TV IOC:
1. brings YouTube to the front if it isn't (as `APP:VAL` does) and checks `APP:RBV`;
2. opens Search (**TBD, M1**) and waits **T_OPEN (TBD, M2)**;
3. homes the highlight toward the keyboard's walls (§5) and presses CLEAR;
4. for each character, walks the planned shortest path and presses `enter`, re-homing before each
   word;
5. presses SEARCH.

`SEARCH:STAT` goes `opening` → `typing 5/12` → `submitted`. The gateway answers `sent`: in v1
nothing on the TV reports what was typed.

**Off-normal.**
| Situation | What should happen |
|---|---|
| YouTube doesn't come to the front, or leaves it mid-search | Stop; nothing more is pressed; `STAT = error` with the reason |
| Someone presses a remote key, changes app/input or power mid-search | The person at the remote wins: stop at once, `STAT = cancelled` |
| A second search arrives mid-search | The running one stops (`cancelled`); the new one starts again from CLEAR |
| A character not on the first keyboard page (digits, symbols, accents) | Refused by the gateway with the allowed set, from every front-end |
| Empty or > 39 bytes | Refused by the gateway with a reason |
| The TV drops a key | v1 can't see it: the query may come out wrong. Homing before each word limits the damage to that word (§5, §6) |
| YouTube's layout changed | v1 can't see it: wrong searches until the layout table is updated (open risk 2) |
| TV off or unreachable; writes disabled (`HESTIA_TV_CONTROL`) | `STAT = error` / `refused` with the reason; nothing pressed |

## 2. Acceptance check (draft)

1. **It works.** From the web, against the real TV starting on its home screen, a query from the
   allowed set (1–39 bytes) ends with YouTube showing results for exactly that query, within
   **T_TOTAL (TBD, M7)**, in 10 of 10 runs.
2. **Paths stay on the keyboard.** For every ordered pair of allowed characters, the planned path
   uses only measured moves and passes through no exit cell (unit test over the layout table).
3. **One dropped key can't reach the sidebar.** In the sim, with one dropped key injected at every
   possible position of a test query, the highlight never reaches the sidebar. It may reach the
   suggestion column (a wrong search, not a settings change) (sim test).
4. **The person at the remote wins.** A `KEY:VAL`, `APP:VAL`, `SRC:VAL` or `PWR:VAL` write during a
   search stops it within one key gap; no further key is pressed (sim test).
5. **One write.** A search is one gateway write: one log row, one count against R14 (gateway test).
6. **Values.** Digits, `?`, accents, control characters, empty and 40-byte queries are refused with
   a reason naming the allowed set; upper case is accepted and lower-cased. Checked through the web,
   the bot and the MCP (gateway test table).
7. **Honest status.** The gateway answers `sent`, never `confirmed`, in v1; `SEARCH:STAT` follows
   §3 S7 for every off-normal row (sim tests).
8. **Sim parity.** `tv_ioc.py --sim` serves the same PVs and models the keyboard: highlight
   position, walls, exit cells and a configurable key-drop rate.

## 3. Requirements

| ID | The TV search shall… | Rationale | Ver. | Source |
|---|---|---|---|---|
| S1 | press keys only while YouTube is in front (`APP:RBV`, exact readback), checked after opening Search and again before each word; otherwise stop | keys must never land in another app or the TV's menus | T | A1, §1 |
| S2 | accept only characters on the keyboard's first page: `a–z`, space, `-`, `'`; upper case lower-cased; anything else refused in the gateway by kind | page switches add state and failure modes; digits are v2 | T | A6 |
| S3 | run at most one search per TV; a newer one stops the running one and starts again from CLEAR | the latest request is what the person wants | T | §1 |
| S4 | stop a running search within one key gap when any other TV write arrives | interleaved keys mis-navigate; the person at the remote wins | T | A4 |
| S5 | accept 1–39 bytes, checked in the gateway by kind, the same for every front-end | a CA string holds 39 bytes; one check for all (gateway R3) | T | A6 |
| S6 | be one gateway write per search; the IOC spaces its own presses ≥ `TV_KEY_GAP_S` | R14 counts what people asked for; the TV must not drop keys | T, I | A5 |
| S7 | report progress on `SEARCH:STAT` (`idle`, `opening`, `typing k/n`, `submitted`, `cancelled`, `refused`, `error`, with the reason); the gateway answers `sent`, never `confirmed`, until a readback from the TV exists | gateway R7: never success from the command alone | T | A7 |
| S8 | obey the IOC's existing write gate, and serve the same PVs under `--sim` | no new way to grab the TV; development without hardware | T | A8 |
| S9 | keep the keyboard out of the vendor driver: the layout and path planning are YouTube data used by the IOC, needing only the driver's existing remote keys (`Cap.KEYS`) | YouTube's keyboard isn't Samsung's; any TV with keys gets search | I | §7 |
| S10 | plan paths through measured moves only, never through an exit cell (suggestions, search bar, sidebar) | an `enter` off the keyboard runs a wrong search or opens a menu | T | A2 |
| S11 | home toward measured walls before the first character and before each word; homing never presses `enter` | bounds a dropped key's damage to one word, and keeps it off the sidebar | T | A3 |
| S12 | clear the box with CLEAR before typing and submit with SEARCH | no leftover text from a previous search | T | A1 |

## 4. Alternatives

**Gate first** (the lesson of the first draft): an option is scored only if it is shown to work on
the real TV, or plausibly can be. Then the weights, fixed before scoring: **reliable without anyone
at the TV** 30 % · **keys and text never land in the wrong place** 25 % · **fits the existing
contracts** (brand-neutral driver, one gateway write, readback) 20 % · **effort** 15 % · **speed**
10 %.

| Option | Gate (2026-12-05) |
|---|---|
| A. Type the query in one WebSocket `send_text` (the first draft's choice) | **Fails:** YouTube's keyboard ignored it (§9) |
| B. `TEXT:VAL` plus front-end key sequences | **Fails:** relies on the same `send_text` |
| C. A YouTube deep link carrying the search | **Fails for now:** no documented search parameter; only video ids (`v=<id>`) are known |
| **D. Walk YouTube's own keyboard with remote keys** | **Passes:** `up`, `enter` and `home` work inside YouTube on this TV |
| E. YouTube's own phone-to-TV link | **Fails for now:** unofficial, no stable spec |

**Decision (draft): D**, the only option through the gate, so no weighted score is needed. The first
draft's scores for A–D are in this file's git history. **What would change it:** C replaces D the
day a documented YouTube search parameter passes a DIAL test, because it needs no keys at all.

**Within D, open-loop or closed-loop** (proposed, **decision for the contributor and Aman**):
- **v1 open-loop:** plan, press, trust the plan. S10/S11 bound the damage of a dropped key. No new
  dependencies.
- **v2 closed-loop:** after each word, read the screen through
  [`tv-screenshot.md`](tv-screenshot.md)'s capture: check the search box and the highlight, re-plan
  on a mismatch, and let the gateway answer `confirmed`. That design has passed its gate on this TV
  (captures show the keyboard's highlight), so v2 is feasible. Three things are still open:
  - **Where the loop lives (decision for Aman).** Captures are a gateway feature for front-ends, but
    this design's sequencer is in the TV IOC, which isn't one. The options:
    - the gateway runs the check;
    - the IOC calls the capture service directly, which skips the gateway's log and limits;
    - a front-end (e.g. the MCP) does the checking.
  - **Capture budget.** The gateway allows 30 captures a minute per person, so a capture after every
    key exceeds it within the first minute (~60 keys per query). One per word fits.
  - **Privacy.** Each check is a capture of a shared screen, under that design's rules: anyone who
    can see the living room may capture, and every capture is logged.

## 5. Keyboard model

**Layout (unverified).** From an illustration of YouTube's TV app, not a capture of this TV. Every
cell is **TBD (M3)** until a screenshot of the real keyboard matches it.

```
col:    0      1      2      3      4      5      6      7
row 0   A      B      C      D      E      F      G      ⌫
row 1   H      I      J      K      L      M      N      &123   (to the digits page: v2)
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
5. **Planner:** breadth-first search over the moves (about 33 cells, so it's instant). It handles wide
   keys and gaps that row/column arithmetic gets wrong.

**Homing (S11).** The left and top edges lead off the keyboard, so homing goes the other way. If
`right` and `down` are walls (**M5**), pressing them more times than the grid is wide puts the
highlight on **SEARCH** (bottom-right) from anywhere on the keyboard. That's a known position to
count from, and homing never presses `enter`. If they aren't walls, homing as designed doesn't
exist, and v1 must rely on a slower, measured `TV_KEY_GAP_S` (open risk 3).

**Cost.** About 3.5 moves between two letters on a 7 × 4 grid, plus `enter`: **~4.5 presses per
character**, plus homing and space trips. "lofi hip hop" comes to roughly 55–60 presses:

| `TV_KEY_GAP_S` | 1.0 s (placeholder) | 0.5 s | 0.2 s |
|---|---|---|---|
| ~60 presses | ~1 min | ~30 s | ~12 s |

The key gap decides usability, so this feature is the reason to run `write-gateway.md`'s key-gap
experiment (**M7**).

## 6. Hazards and failure modes

**Top-down.**
- **People:** **privacy.** The query appears on the shared screen and in the changelog, which
  everyone can read for a shared area (gateway R9). It also lands in the history of whichever
  YouTube account is signed in on the TV. No physical hazard.
- **Equipment:** raw vendor keys can open the service menu; a key off the keyboard can open
  YouTube's Settings (sidebar).
- **Data:** none beyond the changelog.

**Safe state:** stop pressing; the TV stays where it is; `STAT` says why.

| Part | Failure mode | Effect | Cause | Detection | Sev. | Mitigation |
|---|---|---|---|---|---|---|
| Key path | a key is dropped | wrong letters for the rest of the word; a later `left` can step into the suggestions | TV busy, key gap too short | none in v1 (v2: screenshot) | Low–Med | S11 homing per word; measured `TV_KEY_GAP_S`; one drop reaches at most the suggestions (A3) |
| Key path | two drops in one word | the highlight can reach the sidebar; an `enter` opens a menu | as above | none in v1 | Med | homing per word; a slower gap if drops are measured; v2 readback |
| Layout | YouTube update moves keys or Search | wrong or failed searches | app update | none in v1 | Low–Med | layout is one reviewed table; re-check with a screenshot after updates (open risk 2) |
| Concurrent use | keys interleave | mis-navigation | someone on the remote mid-search | the other write itself | Low | S4 |
| Driver | a raw vendor code sent | service menu | a code built from user input | inspection | Med | user text never becomes a key name: the planner emits only generic keys (`up`, `enter`, …) |
| Input | out-of-set or oversize text | refused | a crafted value, e.g. from the MCP | gateway check | Low | S2, S5 |
| Changelog | roommates read each other's queries | privacy | R9's shared-area rule | — | Med | **decision for Aman** (open risk 1) |

## 7. Interfaces

| Boundary | Change | Who may change it |
|---|---|---|
| PV namespace | `HES:<A>:TV<n>:SEARCH:VAL` (STRING ≤ 39 bytes, write), `SEARCH:STAT` (STRING, read); new `SEARCH` row in `docs/NAMING.md` | Aman, by PR |
| TV IOC (`ioc/tv_ioc.py`) | the two PVs; a sequencer that owns the steps, homing, cancellation and `STAT` (as it already owns readback); `CAPS` lists `search` when the driver has `keys` and YouTube is launchable | IOC owners, by PR |
| YouTube keyboard (new module under `ioc/`) | the layout table, derived moves, exceptions, exits and the planner. App data, not vendor code (S9) | IOC owners, by PR |
| Driver contract (`ioc/drivers/tv/base.py`) | **no change:** uses `send_key` with generic keys | — |
| Sim driver | models the keyboard: highlight, walls, exits, drop rate | IOC owners, by PR |
| Gateway | `access.py`: `SEARCH:VAL` in `TV_WRITABLE` and `_STRING_SIGS`, the S2/S5 check in `coerce`; `gateway.py`: `readback_for` returns none for `SEARCH:VAL` (verdict `sent`); README rules | Aman, by PR |
| Web | `index.html` `renderControl`: a search box for `SEARCH:VAL`, showing `SEARCH:STAT` | Aman, by PR |
| MCP / bot | MCP gets it through `set_pv` with no change; a bot alias is later | Aman, by PR |
| Screenshot capture (v2 only) | `POST /screenshot {tv}` → 960×540 PNG, 30/min per person, logged as `<tv>:SCREEN`, per [`tv-screenshot.md`](tv-screenshot.md); where the search's loop calls it from is open (§4) | Aman, by PR |

## 8. Verification

| Req. | Step | Expected | Evidence |
|---|---|---|---|
| S10 | plan every ordered pair of allowed characters | measured moves only; no exit cells | unit test (the IOC has no tests yet; proposed `ioc/tests/`) |
| S11, A3 | sim: one dropped key at every position of a test query | never on the sidebar | sim test |
| S1 | sim: YouTube leaves the front mid-search | stop; `error`; no further keys | sim test |
| S3, S4 | sim: second search mid-run; `KEY:VAL` mid-run | old `cancelled`; no keys after the stop, within one gap | sim test |
| S2, S5 | digits, `?`, `é`, `\n`, empty, 40 bytes; `LOFI` | refused with the allowed set; `LOFI` accepted as `lofi` | `gateway/tests/test_policy.py` |
| S6 | one search; the log and the IOC's key times | one row; gaps ≥ `TV_KEY_GAP_S` | `test_devices.py`; IOC log |
| S7 | each off-normal row in §1, sim | `STAT` path as in S7; verdict `sent` | `test_devices.py` |
| S8 | `--sim`, writes disabled | same PVs; `refused` with the reason | sim test |
| S12, A1 | real TV, 10 runs from the home screen | 10/10 results for the exact query within T_TOTAL | session log (screenshots once available) |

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
30-per-minute limit: one capture per check, not per key. It measures:

| # | Measure |
|---|---|
| M1 | the key sequence to Search from YouTube's home, from a cold start |
| M2 | T_OPEN: time from Search's `enter` to a usable keyboard |
| M3 | the real layout vs §5, including column 7's empty cells and the wide keys' spans |
| M4 | where `up` from each wide key lands; where the highlight starts when Search opens |
| M5 | whether `right` and `down` are walls (decides homing) |
| M6 | that CLEAR empties the box and SEARCH submits |
| M7 | the key-gap sweep: a test string at 1.0 / 0.5 / 0.3 / 0.2 / 0.15 s, with one capture of the search box per string to count dropped keys. This sets `TV_KEY_GAP_S` and T_TOTAL, shared with `write-gateway.md`'s experiment |

**Review gate:** Aman OKs session 2, then reviews this document with its results before anything is
built against the real TV or reaches the Obelisk.

**Open risks**, likelihood (L) and consequence (C):

| # | Scenario | L | C | Handling |
|---|---|---|---|---|
| 1 | A roommate reads another's searches in the changelog (shared-area rule) | Med | Med | **Decision for Aman:** log as is (like "who turned the TV on"), or show the query only to its sender and owners |
| 2 | A YouTube update changes the layout and v1 silently types wrong searches | Med | Low | one reviewed layout table; re-check after updates; v2 readback catches it |
| 3 | `right`/`down` aren't walls, so homing as designed doesn't exist | Med | Med | find another wall from M5; otherwise a slower measured gap and per-character re-planning; v2 readback |
| 4 | A search lands in the signed-in YouTube account's history and recommendations | High | Low–Med | can't be fixed in software; tell the household, or sign the TV into a shared account |
