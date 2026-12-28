# Printer jobs: from one prompt to a finished part

**Tier 2:** it starts a heated, moving machine in the shared living room, sometimes with nobody
there; it makes the printer writable for the first time (`gateway/access.py`); and it adds gateway
endpoints, PVs and MCP tools that front-ends will build against. **Addendum to**
[`write-gateway.md`](write-gateway.md), which keeps the printer read-only "until it has its own
interlock design": this is that design. **Reviewer (gate before the printer and the Obelisk):** Aman.
**Status:** drafted by Claude 2026-12-06. **Aman's decisions 2026-12-06:** a start needs a person's
explicit OK, given after they've seen a picture of the bed and Claude's recommendation (a physical
"arm" at the printer is optional, not required, so printing works remotely); any resident (a person
in the policy with a room, RMA–RMD) may start a print; no limit on hours or job length; the
residents agree to prints in the living room that nobody is standing next to. The need and the
acceptance check below are **drafted by Claude, not yet reviewed by Aman**. Values marked
**TBD (Qn)** come from the measurement session in §8.
**Built 2026-12-27:** the print-ended message (P11, for every job; ready to deploy), and the approval
path from `prepare` to a confirmed start **against the simulated printer only**. The review gate in §8
still stands: the IOC has no code that starts the real printer, and the gateway answers 404 for
`/print/*` unless it's told it has the sim (`HESTIA_PRINT_SIM=1`, which the compose file never sets).

Built from what we measured on 2026-12-06 (read-only, during someone's print):
- **Camera:** built in, inside the enclosure (sees the bed and the toolhead, not the room). MJPEG
  on the printer's port 8080, **no authentication**, 640×360, about 5 frames/s, ~30 KB a frame.
- **Slicing:** ElegooSlicer 1.5.3.5 (an OrcaSlicer fork) slices headless from its command line
  with Elegoo's CC2 profiles: a 20 mm cube took ~1 s (100 layers, estimate 19 min 19 s). Its
  system PLA+ profile has `filament_density = 0` (grams read 0), and the CLI renders no thumbnail.
- **IOC:** `JOB` is cut at 40 characters (the CA string limit); `STAT` says `printing` whenever a
  filename is loaded, so "finished" can't be seen. The raw status carries `sub_status` (2075 seen
  mid-print), the printer's task id, and `external_device.camera`.
- **Protocol** (pycentauri 0.9.1, `docs/PROTOCOL.md`): upload is HTTP `PUT /upload` in 1 MiB chunks
  with the access code; start is JSON-RPC method 1020 (`filename`, `storage_media`), marked "not
  probed" upstream; three quick requests trigger a cooldown of several seconds; the session needs a
  ping every 30 s.

## 1. Need and ConOps

**Need (draft).** A resident, at home or away, can turn a described object into a printed part on
the living-room printer from one conversation with their Claude: the house slices it with settings
it trusts, asks them for one explicit OK with the bed in view, prints it, watches it, and tells them
how it ended, without disturbing anyone else's print.

**Today.** Claude can read the printer's PVs and nothing else. Printing means a person at a laptop
with the slicer, then the slicer's "send", or a USB stick. Nothing tells you a print is done except
the Elegoo app or walking over.

**Normal.** A resident asks their Claude for a cable clip. The OpenSCAD tool makes the model. Claude calls
`print_prepare`: the gateway slices it on the Obelisk with a preset from the repo, checks it, takes
a fresh picture of the bed, and returns the estimate (time, grams, layers), the material it needs,
and the picture. Claude looks at the picture and says what it thinks ("bed clear, PLA+ in tray 2
matches"). They say go; Claude calls `print_submit`; their phone gets a Discord card with the
picture, the estimate and Claude's recommendation, and they tap **Approve**. The gateway checks again
(printer idle, fresh picture), the IOC uploads and starts, and confirms the start from the printer's
own readback. Claude checks pictures after the first layer, at 10 % and at 50 %. At the end they get
a Discord message with the final picture.

**Off-normal.**
| Situation | What should happen |
|---|---|
| Someone else's print is running (started anywhere: touchscreen, app, slicer, Hestia) | `prepare` still slices and estimates; start refused, "printer busy until ~HH:MM"; their job untouched |
| Nobody taps Approve | The request expires after **30 min**; nothing reaches the printer |
| The model tries to start without a person's approval | Refused by the gateway, logged. The model has no way to approve |
| Bed not clear in the picture, wrong or no filament | Claude recommends against; the person can still approve (their call), and the log shows both |
| Approval tapped, but the printer changed state meanwhile | Re-checked at the tap: refused with the reason, picture re-taken |
| Start sent, printer doesn't follow (dialog on the screen, CANVAS mapping prompt) | `unconfirmed` after **T_START (TBD, Q3)**; the person is told; nothing retried |
| Failure seen mid-print on a Hestia job (spaghetti, part loose) | Claude pauses it (a safe direction, resumable) and tells the person; resume or stop is theirs |
| Failure seen on a job Hestia didn't start | Notify only. Hestia never pauses, stops or deletes another person's job on its own |
| Filament runs out, printer error | Requester notified with the reason and a picture, within 2 min |
| Gateway, bot or Discord down | No new starts (fail closed); running prints carry on, untouched |

## 2. Acceptance check (drafted by Claude, not yet reviewed)

Scripted against the sim printer unless marked otherwise.

1. **One prompt to a part** *(real printer, 3 of 3).* A 20 mm cube described in one prompt is
   modelled, sliced on the Obelisk with a repo preset, approved with one tap, printed to the end,
   and reported, with nobody touching the printer between the tap and taking the part off.
2. **No start without a person.** A start with no approval, an expired one (> 30 min), or one
   from someone who isn't a resident is refused and logged. A stray Channel Access write to the
   IOC's start PV (a job id with no approval record in the spool) does nothing.
3. **Other people's prints are safe.** With a job running that Hestia didn't start: start is
   refused as busy, and in a full sim print with an injected "failure" Hestia sends no pause, stop
   or delete. Hestia deletes only files it uploaded, and never the file being printed.
4. **Only G-code the house made.** The gateway accepts a model (`.scad`, `.stl` or `.3mf`) and a
   preset name, never G-code. An unknown preset, a model larger than the bed (256 × 256 × 256 mm),
   or a slice whose temperatures exceed the preset's is refused before anything is uploaded.
5. **Readback, not echo.** A start is `confirmed` only when the printer's job name (full, not
   cut at 40), a new task id and a state past idle all agree within T_START; otherwise
   `unconfirmed`.
6. **Truthful state.** `STAT` reports idle / heating / leveling / printing / paused / complete /
   stopped / error from the printer's codes, matching the touchscreen at every step of one real
   print with a pause and a resume (Q4).
7. **Told when it ends.** Complete, stopped, error or filament-out reaches the requester on
   Discord with a picture within **2 min** of the printer reporting it (sim 3 of 3, real 1).
8. **Every job traceable.** One record per job links prompt → model hash → G-code hash → the
   printer's task id → approvals (who, when) → pictures → outcome, readable under the changelog's
   rule (R9).
9. **Pictures are logged, not hoarded.** Each picture taken is one changelog row. Pictures kept
   with a job record are of the inside of the enclosure only and are deleted after **30 days**.

## 3. Requirements

| ID | The system shall… | Rationale | Ver. | Source |
|---|---|---|---|---|
| P1 | start a print only on an approval given by a resident through a channel the model can't operate (§4), at most 30 min old, for that exact job (G-code hash) | the model must not be able to approve itself | T | A2 |
| P2 | re-check at approval time: printer idle, no alarm, a fresh bed picture; and drop a request if the printer was used after its picture. **Proposed change (2026-12-27, for Aman):** "filament present" is gone, because the printer unloads after every job and `FIL` reads 0 whenever it's idle (Q4), so the check would refuse every start. The person confirms the spool on the card; the runout alarm covers the print | the bed can change between the request and the tap | T | A2 |
| P3 | refuse to start while any job is loaded or running | never interrupt or queue over someone's print | T | A3 |
| P4 | act autonomously (pause) only on jobs it started; on others, notify only | someone else's print is theirs | T | A3 |
| P5 | slice on the Obelisk from a model and a preset kept in the repo; never accept G-code | G-code is raw machine commands; trusted by construction | T, I | A4 |
| P6 | refuse a slice outside the bed volume or above the preset's temperatures | catches a bad preset or model before the printer | T | A4 |
| P7 | have the IOC execute a start only for a job id whose approval record the gateway wrote to the spool (only the gateway writes it) | an accident guard, not a security one: the router LAN holds only Hestia devices and Aman, but one of Aman's own scripts or tests pointed at the house (his laptop's CA env defaults there) could still `caput` it | T | A2 |
| P8 | keep `NOZ:VAL`, `BED:VAL` and `SPD:VAL` disabled when starts are enabled (split control flags) | least privilege: nothing in this design needs heater setpoints, and one env var keeps a stray write from reaching them | T, I | A2 |
| P9 | report a start `confirmed` only from the printer's readbacks (job name, task id, state) | write-gateway R7 | T | A5 |
| P10 | derive `STAT` from `machine_status` + `sub_status` as a fixed word list, show an unmapped code as `state:<m>/<s>`, and serve the full job name | "done" must be visible; ITER-PCDH.md on free-form STAT | T, D | A6 |
| P11 | notify the requester of the job's end state with a picture within 2 min | the point of watching | T | A7 |
| P12 | keep one record per job, and log every picture as a changelog row | traceability; R8 | T, I | A8, A9 |
| P13 | send the printer at most one request per 2 s, from one owner (the IOC) | the printer's cooldown drops answers | T, A | — |

## 4. Alternatives: how the person says OK

Gate (pass/fail): the person can give the OK remotely, from a phone.

Weights, proposed by Claude, **for Aman to fix before he reads the scores:** the model can't approve
by itself 35 % · works remotely 25 % · the log names a person 15 % · effort 15 % · fewest
dependencies 10 %.

| Option | Model can't self-approve | Remote | Attributed | Effort | Deps | **Weighted** |
|---|---|---|---|---|---|---|
| A. "OK" typed in chat; Claude passes it on | 1 | 5 | 2 | 5 | 5 | 3.15 |
| **B. Discord card to the person with picture, estimate, recommendation; Approve / Reject** | 5 | 4 | 5 | 3 | 3 | **4.25** |
| C. MCP elicitation: the MCP server asks the person directly in their client | 5 | 4 | 5 | 3 | 2 | 4.15 |
| D. A physical arm button at the printer (the earlier proposal) | 5 | 1 (fails gate) | 4 | 3 | 4 | — |

**Decision (draft): B**, any resident may approve (the requester, or someone at home who can see the
bed), and the log names both. **Sensitivity:** A overtakes B only if "the model can't self-approve"
weighs under about 10 % (the rest scaled up). C is the same idea without Discord. Add it as a second
channel if the gate passes in Claude Code and claude.ai (**TBD, Q11**: do they support elicitation?).
D stays available as an optional extra.

**Where slicing runs:** on the Obelisk (chosen), against slicing on the requester's machine and
uploading G-code. Only server-side slicing satisfies P5, and a roommate needs no slicer installed.
It costs a pinned slicer on the Obelisk (**TBD, Q10**).

## 5. Hazards and failure modes

**Top-down.**
- **People:** fire and fumes in a shared room. The printer already allows remote starts through
  Elegoo's own app, so the new hazard is **nobody chose this print** and **G-code nobody checked**.
  P1, P5 and P6 address those. The protections that don't depend on Hestia at all are the printer's
  own thermal-runaway cutoff (its firmware) and the building's smoke alarm (hardware). **Every Hestia
  protection is software.** That is acceptable here only because it adds nothing beyond what the
  vendor's remote start already allows, with more checks. Recommended, not required: a smoke/heat
  sensor near the printer on a puck (an alarm independent of the printer) and a smart plug as a
  remote power kill (independent of the printer's firmware).
- **Equipment:** a print started on a part left on the bed (nozzle crash, a damaged plate);
  the wrong material for the preset. P2's picture and Claude's recommendation catch these; the person
  decides.
- **Other people's work:** interrupting or deleting a roommate's job. P3, P4.
- **Privacy:** low. The camera sees only the inside of the enclosure (checked 2026-12-06). It is
  unauthenticated, but the router's Wi-Fi holds only Hestia devices and Aman (no guests), so in
  practice only Aman can reach it directly. Hestia's own pictures are logged (P12).
- **The LAN:** only Hestia devices and Aman are on it, so this design doesn't defend against an
  attacker there. It guards against accidents (P7, P8) and against the model (P1).

**Safe state:** no job started; a running job left as it is; heaters controlled by the printer.
A pause is the furthest Hestia goes on its own, and only on its own jobs.

| Part | Failure mode | Effect | Cause | Detection | Sev. | Mitigation |
|---|---|---|---|---|---|---|
| Approval | bypassed or replayed | a print nobody approved | model loop; a stray `caput` from a script | no approval record for that job | High | P1, P7: Discord identity, hash-bound, 30 min expiry, single use |
| Bed picture | misjudged as clear | crash, failed print | thin leftover part, glare | first-layer picture | Med | person decides on the picture; first-layer check (§1) |
| Start | not followed | job sits waiting | a screen dialog, CANVAS mapping | readback timeout | Low | `unconfirmed`, person told; Q3, Q6 |
| STAT map | wrong state | missed "done", false "error" | unmapped `sub_status` | raw code in `SUBSTAT` | Med | P10; unknown codes show as `state:<n>` and alarm minor |
| IOC session | dropped | no status, no start | 30 s ping missed, cooldown | stale timestamp | Med | reconnect loop (exists); P13 |
| Slicer | different G-code than the GUI | surprise print | version drift, preset drift | G-code hash in the record | Med | pin the slicer version; presets in git |
| Storage on printer | fills up | upload fails | Hestia's files pile up | disk info (method 1048) | Low | delete Hestia's own files after the job |
| Discord | down | no approvals, no notices | outage | bot health | Low | fail closed; prints in progress unaffected |

## 6. Interfaces

| Boundary | Change | Who may change it |
|---|---|---|
| Gateway | `POST /print/prepare {model, kind: scad\|stl\|3mf, preset, name}` → `{job, estimate, material, picture}` · `POST /print/submit {job, recommendation}` → sends the card · `POST /print/approve {job}` (bot front-end only, as the tapping person) · `GET /print/jobs` (**built 2026-12-27 for the sim**, with `POST /print/reject`, and `GET /print/cards` and `/print/picture` for the bot; the picture is fetched on its own, and the 30 min run from when it was taken) · `POST /snapshot {device}` (**built 2026-12-06, tests only, not deployed:** a TV's screen as PNG or a device's own camera as JPEG, one fresh frame per call, logged as `<device>:CAM`, the screenshot's rules and 30/min budget; `/screenshot` unchanged; `GET /pvs` lists the devices the person may photograph in `snapshots`; env `HESTIA_CAMERAS`). Model size cap **TBD**. Same identity, rate limit and changelog as `/write` | Aman, by PR |
| `gateway/access.py` | **Built 2026-12-27:** `may_print` (someone with a room), and `alarms`, a front-end that acts as itself and may only take pictures of shared areas. Residents may prepare, submit and approve; still to build: pause allowed to any resident on any job; resume/stop to the job's starter (or any resident for jobs Hestia didn't start) **(to confirm)** | Aman, by PR |
| IOC (`HES:LR:PRINT1:`) | **Built 2026-12-06 (sim-tested, not deployed):** `STAT` from the CC2's codes, a fixed word list (`printer_ioc.STATES`), still a string so front-ends keep reading words (the common `:COS` enum is `ITER-PCDH.md`'s later step); new `SUBSTAT` (raw, archived), `JOB` → long string, `TASKID`. **Still to build:** `CAM:STAT`; `START:VAL` (job id) / `START:RBV` (last job sent) / `START:MSG` (why not) **built 2026-12-27, sim only**; control split into `HESTIA_PRINTER_START` and `HESTIA_PRINTER_SETPOINTS` | Aman, by PR (`docs/NAMING.md` first) |
| Spool | a volume shared by the gateway (writes sliced jobs and approval records) and the IOC (reads, uploads, and renames a record to use it up, so an approval is good for one start even across restarts). Format: `ioc/print_spool.py`, imported by both | Aman, by PR |
| Slicer | pinned CLI on the Obelisk; presets under `slicer/presets/` with `filament_density` set (license check before vendoring Elegoo's profiles) | Aman, by PR |
| MCP | `print_prepare`, `print_submit`, `print_jobs`; `snapshot(device)` **built 2026-12-06** (an image: the camera's JPEG or a TV's PNG; a read, so no write opt-in) | Aman, by PR |
| Web (pvdash) | **Built 2026-12-06:** a "picture" button on the printer's card (and "screenshot" on the TV's), shown only for the devices in `snapshots`; one picture per click, nothing automatic, each a log row | Aman, by PR |
| OpenSCAD tool | hands over `.scad` (preferred: small, renders on the Obelisk, reproducible) or `.stl`, plus a sidecar: face down, material, quantity, key dimensions, supports needed | the OpenSCAD design's owner |
| Bot | approval card (`bots/print_cards.py`, **built 2026-12-27, not yet tried in Discord**; off unless `HESTIA_PRINT_CARDS_CHANNEL_ID` is set); failure messages to the requester | Aman, by PR |
| Alarm bot | **Built 2026-12-27:** says in #alerts when any job ends, with a picture (`alarms/print_jobs.py`). It can't name the requester yet | Aman, by PR |

## 7. Verification

| Acceptance | Step | Expected | Evidence |
|---|---|---|---|
| 1 | §8 session, then 3 cubes from 3 prompts | 3 of 3 end-to-end | session log, job records |
| 2 | sim: no / expired / non-resident approval; `caput START:VAL` with a job id that has no approval record | refused; printer state unchanged | `gateway/tests/test_print.py`, session log |
| 3 | sim job started "from the touchscreen" + injected failure | busy; no pause/stop/delete sent | `test_print.py` |
| 4 | G-code upload attempt; unknown preset; 300 mm model; hot preset | each refused before upload | `test_print.py` |
| 5, 6 | real print with pause and resume, touchscreen beside the log | states match at every step | session log |
| 7 | sim end states; one real | message + picture ≤ 2 min | `test_print.py`, Discord |
| 8, 9 | read a job record and `/log` as each roommate | complete chain; one row per picture | `test_print.py` |

**Sim results, 2026-12-27** (`gateway/tests/test_print.py`, `ioc/tests/test_printer_states.py`,
`alarms/tests/test_print_jobs.py`): items 2 and 4 pass; 3 passes for starts (nothing here can pause,
stop or delete yet); 5 passes with a placeholder T_START of 30 s; 7 passes for "it ended", within 30 s
on a replay of a real job. Not covered: slicing (a stand-in, Q10), the MCP tools, outcomes written
back to the job record, 1, 6, and anything on the real printer or in Discord.

## 8. Measurement session, and the review gate

Supervised, with Aman at the printer, run from the Obelisk. **Only when the printer is idle and the
last person's part has been collected**: the session must not touch anyone's print. It uploads and
prints one 20 mm cube.

| Q | Question |
|---|---|
| Q1 | ~~Firmware version~~ **Answered 2026-12-06: V02.01.01.13, LAN-Only mode on** (touchscreen, Settings → Device). That's past 02.01.00.00, the first version where pycentauri found the file list (1044) and video-stream (1042) methods working; pycentauri itself was tested on 01.03.02.51, so upload and start are still unproven on ours (Q2, Q3). No update needed: updates are one-way (02.00.02.00+ blocks downgrades) |
| Q2 | Does an upload over `PUT /upload` appear on the touchscreen? Is `.gcode` accepted, or does it want `.gcode.3mf`? |
| Q3 | Does method 1020 start the print with no tap on the screen? T_START, end to end. Does it auto-level? |
| Q4 | The `machine_status` / `sub_status` sequence through heating, leveling, printing, pause, resume, stop and complete. **Partly answered from the historian** (jobs that ran 2026-12-07 to 12-11, all to 100 %): a finished job goes from 2075 straight to `sub_status` 0 and `PROG` 100. **2077 (`complete`) was never seen** in 2 s polling, so P10 and P11 can't wait for it: "finished" has to come from the change printing → idle with `PROG` at 100. Two codes aren't mapped: 3000 (2–4 s as a job starts) and 1066 (2–40 s after nozzle heating, just before the first layer, and 2 s blips mid-print). `FIL` reads 0 until just before the first layer and drops 2–4 s before the job ends, so it means "runout" only in between. Still open: pause, resume, stop, a real runout, a multi-color job |
| Q5 | After completion: is the filename cleared? (**Yes when idle**, with the task id: status read 2026-12-27; `PROG` stays at 100 and the layer at its last value.) Does the screen need a tap before the next start? |
| Q6 | CANVAS: which tray is used, can a start choose it, and does a mapping prompt appear on the screen? |
| Q7 | Camera: two viewers at once; picture latency (the gateway's `/snapshot` holds the stream for one frame). The Elegoo app is off in LAN-only mode, so it can't be disturbed (Aman, 2026-12-06) |
| Q8 | On pause, do the heaters stay on, and for how long? |
| Q9 | Does a second MQTT client (the slicer's device tab) disturb the IOC's session? |
| Q10 | Can the Obelisk run the same slicer (Linux build or OrcaSlicer upstream), and does it produce the same G-code as the laptop for the cube? |
| Q11 | Do Claude Code and claude.ai show MCP elicitation requests? (Option C) |

**Review gate:** Aman reviews the need and acceptance check, fixes the weights in §4, OKs the
session, then reviews this document with the session's answers before any start path is built
against the real printer or reaches the Obelisk. Building against the sim may start earlier.

**Open risks**, likelihood (L) and consequence (C):
| # | Scenario | L | C | Handling |
|---|---|---|---|---|
| 1 | The printer won't start without a tap on its screen (Q3, Q5, Q6) | Med | High | Then remote start isn't possible; the design falls back to "prepare + upload, a person starts it at the printer" |
| 2 | Something on the router's Wi-Fi drives the printer directly, around Hestia (it needs the access code) | Low | Low | The Wi-Fi holds only Hestia devices and Aman; keep the code in `.env` only |
| 3 | A leftover part the picture can't show | Low–Med | Med | First-layer picture and pause |
| 4 | No protection in this design is hardware | — | High | Printer firmware + smoke alarm; the recommended puck sensor and smart plug |
