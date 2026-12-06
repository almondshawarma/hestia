# TV search: type a YouTube search from any front-end

**Tier 2:** it writes to a device in a shared room, adds to the PV namespace, and changes
`gateway/access.py`, an interface every front-end builds against. **Addendum to**
[`write-gateway.md`](write-gateway.md); it adds one kind of write and changes the gateway only where
§6 says. It is the "send text directly" check that design's key-gap experiment asked for first.
**Reviewer (gate before hardware and the Obelisk):** Aman.
**Status:** need, acceptance check and §3–§7 **drafted by Claude 2026-12-05, not yet reviewed** (by
the contributor, then Aman). Values marked **TBD (Qn)** come from the measurement session in §8.
Not yet checked against the NASA SE Handbook or the ITER PCDH (do that before review, as
`write-gateway.md` §9 did).

> **Session result, 2026-12-05: the decision in §4 is reopened.** On the real TV, YouTube's search
> keyboard opened but ignored WebSocket text (`send_text`), and the TV sent no keyboard event.
> YouTube most likely draws its own keyboard. Option A as written can't work in YouTube. §1–§3 (the
> need, the off-normal behaviour, S2–S9) still stand for whichever option replaces it; S1's
> keyboard-event trigger does not. See §8.

## 1. Need and ConOps

**Need (draft).** Anyone who may use the living-room TV can start a YouTube search by typing the
query into a front-end (web, MCP; Discord later), without spelling it out letter by letter on the
TV's on-screen keyboard, and the text can never end up anywhere but YouTube's search box.

**Today.** The web remote has a keypad (`KEY:VAL`). Searching means opening YouTube, walking to the
search box, then pressing arrows and OK once per letter on the on-screen keyboard. At the gateway's
1 s key gap that is minutes per query, and two people on the remote at once garble it.

**Normal.** A roommate types "lofi hip hop" in the web's search box → the gateway checks it (one
write, one log row) → `HES:LR:TV1:SEARCH:VAL` → the TV IOC launches YouTube if it isn't in front,
opens the search box, waits until the TV says its keyboard is open, types the query in one go,
submits → `SEARCH:STAT` goes `waiting` → `typed` → `done` → the gateway answers `confirmed`.

**Off-normal.**
| Situation | What should happen |
|---|---|
| The search box doesn't open in time (slow launch, YouTube's layout changed) | Query dropped after **T_HOLD (TBD, Q5)**, `STAT = expired`; never typed later |
| Someone switches app or input, or closes the keyboard, while a query is held | Query dropped, `STAT = cancelled`; nothing typed |
| Someone presses a remote key during the sequence | The person at the remote wins: sequence cancelled, `STAT = cancelled` |
| A second search arrives while one is held | The newer replaces the older (the older reports `cancelled`) |
| Bad input (empty, > 39 bytes, control characters) | Refused by the gateway with a reason, from every front-end |
| TV off or unreachable | Refused fast: `STAT = error`, "TV offline" |
| Writes disabled (`HESTIA_TV_CONTROL` unset) or the WebSocket isn't paired | `STAT = refused` with the reason; `CAPS` doesn't list `search` |

## 2. Acceptance check (draft)

1. **It works.** From the web, against the real TV starting on its home screen, a query of 1–39
   bytes ends with YouTube showing results for exactly that query, within **T_TOTAL (TBD, Q5)**,
   in 10 of 10 runs.
2. **Never the wrong place.** With YouTube not in front, or the keyboard closed, a held query is
   never typed: after T_HOLD it reports `expired` (sim test, plus 3 real-TV runs of the stale case).
3. **The person at the remote wins.** A `KEY:VAL`, `APP:VAL`, `SRC:VAL` or `PWR:VAL` write during a
   search cancels it within 1 s, and the IOC sends no further keys or text (sim test).
4. **One write.** A search is one gateway write: one log row, one count against R14 (gateway test).
5. **Values.** Empty, 40-byte and control-character queries are refused with a reason, through the
   web, the bot and the MCP (gateway test table).
6. **Honest status.** `SEARCH:STAT` and the gateway's verdict follow §3 S7 in every off-normal row
   above (sim tests); the real TV reaches `done`/`confirmed` on the happy path.
7. **Sim parity.** `tv_ioc.py --sim` serves the same PVs, models the keyboard's open delay, and the
   web control works against it.

## 3. Requirements

| ID | The TV search shall… | Rationale | Ver. | Source |
|---|---|---|---|---|
| S1 | type a query only while YouTube is in front (`APP:RBV`, exact readback) **and** the TV reports its keyboard open, both checked immediately before typing (fallback if Q3 finds no keyboard event: a measured wait, with S1's app check kept) | held text must never land in a sign-in, settings or other app's field | T | A2 |
| S2 | drop a query not typed within T_HOLD and report `expired`; never type it later | stale text is the main way it lands in the wrong place | T | A2 |
| S3 | hold at most one query per TV; a newer one replaces it | the latest request is what the person wants | T | §1 |
| S4 | cancel a running search when any other TV write arrives | interleaved keys mis-navigate; the person at the remote wins | T | A3 |
| S5 | accept 1–39 bytes of UTF-8 with no control characters, checked in the gateway by kind; further character limits from Q7 | a CA string holds 39 bytes; the check must be the same for every front-end (R3) | T | A5 |
| S6 | be one gateway write per search; the IOC spaces its own key presses ≥ `TV_KEY_GAP_S` | R14 counts actuations people asked for; the TV must not drop keys | T, I | A4 |
| S7 | report progress on `SEARCH:STAT` (`idle`, `waiting`, `typed`, `done`, `expired`, `cancelled`, `refused`, `error`); the gateway answers `confirmed` only on `done`, which needs evidence from the TV (keyboard opened, then closed after submit: **TBD, Q3/Q6**), else `unconfirmed` at its timeout | gateway R7: never success from the command alone | T | A6 |
| S8 | obey the IOC's existing write gate and serve the same PVs under `--sim` | no new way to grab the TV; development without hardware | T | A7 |
| S9 | keep the driver contract brand-neutral: drivers that can't type say `Unsupported`, and `CAPS` shows it | another brand must not need IOC changes | I | §6 |

## 4. Alternatives

Weights, fixed before scoring: **reliable without anyone at the TV** 30 % · **text never lands in
the wrong place** 25 % · **fits the existing contracts** (brand-neutral driver, one gateway write,
readback) 20 % · **effort** 15 % · **speed** 10 %. Scores 1–5.

| Option | Reliable | Right place | Contracts | Effort | Speed | **Weighted** |
|---|---|---|---|---|---|---|
| **A. Task-level `SEARCH:VAL`**: the IOC runs the sequence; text goes in one WebSocket `send_text`, gated on S1 | 4 | 4 | 4 | 3 | 4 | **3.85** |
| B. Low-level `TEXT:VAL`; the front-end sends the key sequence (`KEY:VAL`) and the text as separate gateway writes | 3 | 2 | 2 | 4 | 3 | 2.70 |
| C. YouTube deep link through `APP:VAL`'s DIAL payload, no typing | 1 | 5 | 4 | 5 | 5 | 3.60 |
| D. Walk the on-screen keyboard with `KEY:VAL` (the shortest-path idea in `write-gateway.md`) | 3 | 3 | 3 | 2 | 1 | 2.65 |

- **B** spreads one search over 5+ gateway writes, each counted against R14 and paced separately.
  Another person's key can land in the middle, and every front-end has to know Samsung's and
  YouTube's key sequence, which breaks the brand-neutral contract.
- **C** would be best if it existed: no typing, so nothing can land in the wrong field. But the only
  YouTube launch payload the driver knows is a video id (`v=<id>`); no search parameter is known,
  hence reliability 1.
- **D** costs one key press per keyboard step at `TV_KEY_GAP_S`: tens of seconds per query, and it
  depends on the keyboard's layout.

**Decision (draft): A. Reopened 2026-12-05:** the session showed A's premise is false in YouTube
(§8), and B relies on the same `send_text`. **Lesson for the re-score:** "works on the real TV" has
to be a pass/fail **gate** before weighting, not a weighted criterion. Here a non-working option (C
scored reliability 1) still out-scored working ones. Candidates that pass or might pass the gate:

- **D**, walking YouTube's own keyboard with `KEY:VAL`. It uses keys the TV demonstrably accepts.
  The cost is speed (presses × `TV_KEY_GAP_S`), which `write-gateway.md`'s key-gap experiment
  measures, plus dependence on YouTube's keyboard layout.
- **C**, a search deep link. Only if a documented YouTube launch parameter for search turns up; a
  cheap DIAL test once one does.
- **E (new)**, YouTube's own phone-to-TV link (how the phone app types on the TV). Unofficial and
  undocumented. Listed for completeness, not recommended without a stable spec.

**Sensitivity (as drafted, before the session):** C overtakes A as soon as a working search deep
link exists at all (reliability ≥ 2 → 3.90). B overtakes A only if effort carries about 60 % of the
weight.

## 5. Hazards and failure modes

**Top-down.**
- **People:** **privacy.** A query appears on the shared screen. It goes into the changelog, which
  everyone can read for a shared area (gateway R9). It also goes into the watch history of whichever
  YouTube account is signed in on the TV, which may belong to someone else. No physical hazard.
- **Equipment:** raw vendor keys can open the service menu. Typed text could change a setting if it
  lands in a settings or sign-in field.
- **Data:** none beyond the changelog.

**Safe state:** nothing typed; the TV stays where it is; `STAT` says why.

| Part | Failure mode | Effect | Cause | Detection | Sev. | Mitigation |
|---|---|---|---|---|---|---|
| Held query | typed into the wrong field | text in settings, sign-in, another app | box closed or app changed while held | S1 check just before typing | Med | S1, S2 |
| Key sequence | lands on the wrong item | search never opens, or a menu opens | a YouTube app update moved the search box | keyboard never reports open → `expired` | Low–Med | S2; the sequence lives in one place in the driver; re-run the real-TV check after YouTube updates |
| Concurrent use | keys interleave | mis-navigation | someone on the remote mid-search | — | Low | S4 |
| Driver | sends a raw vendor code | service menu | a code built from user input | inspection | Med | the driver sends only fixed navigation keys; user input only ever goes into `send_text` |
| WebSocket | pairing lost | search unavailable | token file deleted, TV reset | `CAPS` lacks `search`; `STAT = refused` | Low | re-pair (needs someone at the TV); `STAT` says so |
| Input | control characters or oversize | odd input in a text field | a crafted value, e.g. from the MCP | gateway check | Low | S5 |
| Changelog | roommates read each other's queries | privacy | R9's shared-area rule | — | Med | **decision for Aman** (open risk 1) |

## 6. Interfaces

| Boundary | Change | Who may change it |
|---|---|---|
| PV namespace | `HES:<A>:TV<n>:SEARCH:VAL` (STRING ≤ 39 bytes, write), `SEARCH:STAT` (STRING, read); new `SEARCH` row in `docs/NAMING.md` | Aman, by PR |
| Driver contract (`ioc/drivers/tv/base.py`) | new `Cap.SEARCH`; small primitives: open the search box in an app, report whether the keyboard is open (or "can't tell"), send text, submit. The **IOC** owns the hold, timeout, cancellation and `STAT`, as it already owns readback | IOC owners, by PR |
| Samsung driver | WebSocket remote (port 8002, own pairing token): `samsungtvws` `send_text`/`end_text`, events `ms.remote.imeStart`/`imeEnd`; YouTube key sequence **TBD (Q4)** | IOC owners, by PR |
| Gateway | `access.py`: `SEARCH:VAL` in `TV_WRITABLE` and `_STRING_SIGS`, the S5 check in `coerce`; `gateway.py`: `readback_for` waits for `SEARCH:STAT = done`; README rules | Aman, by PR |
| Web | `index.html` `renderControl`: a search box for `SEARCH:VAL` showing `SEARCH:STAT` | Aman, by PR |
| MCP / bot | MCP gets it through `set_pv` with no change; a bot alias is later | Aman, by PR |

## 7. Verification

| Req. | Step | Expected | Evidence |
|---|---|---|---|
| S1, S2 | sim: hold a query with YouTube not in front; with the keyboard closed | never typed; `expired` at T_HOLD | new sim test (the IOC has no tests yet; proposed `ioc/tests/`) |
| S1, S2 | real TV: open the box, close it, then search | `cancelled` or `expired`; nothing typed | session log, T5.3 |
| S3, S4 | sim: second query while holding; `KEY:VAL` mid-sequence | older `cancelled`; no keys after the cancel | sim test |
| S5 | empty, 40-byte, `\n`, `\x1b` through web, bot, MCP | refused with a reason | `gateway/tests/test_policy.py` |
| S6 | one search; inspect the log and the IOC's key times | one row; key gaps ≥ `TV_KEY_GAP_S` | `test_devices.py`; IOC log |
| S7 | each off-normal row in §1, sim | `STAT` path and verdict as in S7 | `test_devices.py` |
| S8 | `--sim`, writes disabled | same PVs; `refused` with the reason | sim test |
| A1 | real TV, 10 runs from the home screen | 10/10 results for the exact query within T_TOTAL | session log |

## 8. Measurement session (before review)

The real TV answers what the sim can't (Q1–Q8 in the local test plan): does the TV accept text over
the WebSocket (Q1); what happens to text sent with no keyboard open (Q2); whether it reports the
keyboard opening and closing (Q3); YouTube's key sequence (Q4); timings for T_HOLD and T_TOTAL (Q5);
whether `end_text` submits (Q6); which characters survive (Q7); whether any readback moves while the
keyboard is open (Q8). The session runs from a contributor's laptop with its own WebSocket client,
outside the gateway, sending only navigation keys and test text. It changes no code and touches no
server. Results go into `samsung_tizen.py`'s "Verified live" notes and fill every TBD here.

**Results (2026-12-05, Aman's OK, a roommate at the TV; WebSocket remote and read-only REST only).**
IP Control wasn't paired, so the deployed IOC's pairing wasn't put at risk; `pictureMode` (part of
Q8) is unmeasured.

| Q | Answer |
|---|---|
| Q1 | **No, for YouTube.** The search keyboard opened, but `send_text` never appeared in it |
| Q2 | Text with no keyboard open (home screen; YouTube with the box closed) is **silently dropped**: no error, no event |
| Q3 | **No keyboard event** from YouTube's keyboard (no `ms.remote.imeStart` within 8 s; nothing after typing or `end_text`) |
| Q4 | Search is the top item of YouTube's left sidebar; sequence likely `left`, `up`, `enter` (not yet confirmed from a cold start) |
| Q5–Q7 | Not measured: moot once Q1 failed |
| Q8 | REST `visible` tracks YouTube in front; nothing seen that marks the keyboard as open |
| — | The TV dropped the **first** (pairing) WebSocket connection ~3 s after its first key; later connections on the saved token were stable. A driver must reconnect once after pairing |
| — | Open: whether WebSocket text works in *any* field on this TV (Samsung's own search couldn't be opened in time) |

**Review gate:** Aman OKs the session (hardware before review; **given 2026-12-05**), then reviews
this document, re-scored with these results, before anything is built against the real TV or
reaches the Obelisk.

**Open risks**, likelihood (L) and consequence (C):

| # | Scenario | L | C | Handling |
|---|---|---|---|---|
| 1 | A roommate reads another's searches in the changelog (shared-area rule) | Med | Med | **Decision for Aman:** log as is (like "who turned the TV on"), or show the query only to its sender and owners |
| 2 | A search lands in the signed-in YouTube account's history and recommendations | High | Low–Med | Can't be fixed in software; tell the household, or sign the TV into a shared account |
| 3 | A YouTube update moves the search box and searches start expiring | Med | Low | S2 makes it visible; re-run the session's T3 |
| 4 | ~~Q3 finds no keyboard event, so S1 relies on a timed wait~~ **Happened 2026-12-05**, and worse: text doesn't reach YouTube at all | — | — | Decision reopened (§4) |
