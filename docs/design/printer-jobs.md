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
acceptance check below were drafted by Claude and **approved by Aman on 2026-12-28**. Values marked
**TBD (Qn)** come from the measurement session in §8.
**Built 2026-12-27:** the print-ended message (P11, for every job; ready to deploy), and the approval
path from `prepare` to a confirmed start **against the simulated printer only**. The review gate in §8
still stands (what's left of it is listed there): the IOC has no code that starts the real printer, and the gateway answers 404 for
`/print/*` unless it's told it has the sim (`HESTIA_PRINT_SIM=1`, which the compose file never sets).
**Built 2026-12-28:** the real slicer (`slicer/`, P5, P6, P16), tested in its container on the Obelisk
and not deployed. The deployed gateway doesn't use it: print jobs are still sim-only.
Also 2026-12-28: Stop (P14), the MCP's print tools and the pictures while it prints (P17), **against
the sim only**; and P15, which does
reach the real printer's readings once the IOC and the alarm bot are redeployed.
**Measured on the real printer, 2026-12-28** ([results](printer-session.md#results-2026-12-28)): it can be
started and stopped from the server with no tap. **The start has to name the tray, or the printer picks one.**
**Review gate passed, 2026-12-28:** Aman approved the need (§1), the ten checks (§2), and three decisions:
"can't approve by itself" is pass/fail (§4), the light blinks before a remote start (§5), and T_START is
30 s counted from when the upload is done (Q3). This document is now the baseline: change it by PR.
**Built after the gate, 2026-12-28:** the real start and Stop, tested against a stand-in for the printer and
**used on the real printer the same evening**: a Stop, then a cube from one prompt to the finished message
(§8, "Switching it on", has the results and what's left).
**Added 2026-12-28 at Aman's request:** Hestia deletes its own files from the printer (P20). The 10 min wait, and
keeping a file whose print it lost sight of, were Claude's proposals; Aman approved them by merging #35. **On since
2026-12-29**, and it took only its own file on the real printer (§8, step 7).
**Built after the session, 2026-12-28, and deployed the same day:** what's in each tray, as PVs, on the
dashboard and in the MCP; a word for every state seen; and, for the sim's print jobs only, a named tray
that is checked before slicing, at the tap and by the IOC (P2).
**Review, 2026-12-27** (Claude reviewing its own draft, so not an independent check; Aman's decisions
are his): §9 has the findings, what Aman decided, and what's still proposed.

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

**Need** (approved 2026-12-28). A resident, at home or away, can turn a described object into a printed part on
the living-room printer from one conversation with their Claude: the house slices it with settings
it trusts, asks them for one explicit OK with the bed in view, prints it, watches it, and tells them
how it ended, without disturbing anyone else's print.

**Today.** Claude can read the printer's PVs and nothing else. Printing means a person at a laptop
with the slicer, then the slicer's "send", or a USB stick. Nothing tells you a print is done except
the Elegoo app or walking over.

**Normal.** A resident asks their Claude for a cable clip. The OpenSCAD tool makes the model. Claude calls
`print_prepare`: the gateway slices it on the Obelisk with a preset from the repo, checks it, takes
a fresh picture of the bed, and returns the estimate (time, grams, layers), the tray it will print from,
and the picture. Claude looks at the picture and says what it thinks ("bed clear, PLA+ in tray 2
matches"). They say go; Claude calls `print_submit`; their phone gets a Discord card with the
picture, the estimate and Claude's recommendation, and they tap **Approve**. The gateway checks again
(printer idle, fresh picture), the IOC uploads and starts, and confirms the start from the printer's
own readback. The bot posts a picture after the first layer, at 10 % and at 50 %, with a **Stop** button;
if a Claude asked for the print, it looks at those pictures too and says what it thinks. At the end
they get a Discord message with the final picture.

**Off-normal.**
| Situation | What should happen |
|---|---|
| Someone else's print is running (started anywhere: touchscreen, app, slicer, Hestia) | `prepare` still slices and estimates; start refused, "printer busy until ~HH:MM"; their job untouched |
| Nobody taps Approve | The request expires after **30 min**; nothing reaches the printer |
| The model tries to start without a person's approval | Refused by the gateway, logged. The model has no way to approve |
| Bed not clear in the picture, wrong or no filament | Claude recommends against; the person can still approve (their call), and the log shows both |
| Approval tapped, but the printer changed state meanwhile | Re-checked at the tap: refused with the reason, picture re-taken |
| Start sent, printer doesn't follow (dialog on the screen, CANVAS mapping prompt) | `unconfirmed` after **T_START (30 s, Q3)**; the person is told; nothing retried |
| Failure seen mid-print (spaghetti, part loose, smoke), whoever started it | Any resident taps **Stop** and confirms; the log names them. Claude may say it looks wrong, but can't stop or pause anything |
| The server, Discord or the Wi-Fi is down when someone wants to stop | Hestia can't: stop at the touchscreen, or the printer's power switch. Hestia's Stop is a convenience, not an emergency stop |
| Two trays hold the right material, in different colors | `prepare` refuses and lists them; Claude asks the person which |
| The tray is swapped between the request and the tap | Refused at the tap, saying what's there now |
| It loads another tray than the one approved | Said at once in the cards' channel, with a picture and Stop. Hestia doesn't stop it (P4) |
| Filament runs out, printer error | Requester notified with the reason and a picture, within 2 min |
| Gateway, bot or Discord down | No new starts (fail closed); running prints carry on, untouched |

## 2. Acceptance check (approved by Aman, 2026-12-28)

Scripted against the sim printer unless marked otherwise.

1. **One prompt to a part** *(real printer, 3 of 3).* A 20 mm cube described in one prompt is
   modelled, sliced on the Obelisk with a repo preset, approved with one tap, printed to the end,
   and reported, with nobody touching the printer between the tap and taking the part off.
2. **No start without a person.** A start with no approval, an expired one (> 30 min), or one
   from someone who isn't a resident is refused and logged. A stray Channel Access write to the
   IOC's start PV (a job id with no approval record in the spool) does nothing.
3. **Other people's prints are safe.** With a job running that Hestia didn't start: start is
   refused as busy, and in a full sim print with an injected "failure" Hestia sends no pause, stop
   or delete unless a resident taps Stop. Hestia deletes only files it uploaded, and never the file being printed.
4. **Only G-code the house made.** The gateway accepts a model (`.scad` or `.stl`) and a
   preset name, never G-code. An unknown preset, a model larger than the bed (256 × 256 × 256 mm),
   or a slice whose temperatures, as read from the G-code itself, exceed the preset's is refused
   before anything is uploaded. A model that hangs or eats memory is cut off (P16).
5. **Readback, not echo.** A start is `confirmed` only when the printer's job name (full, not
   cut at 40), a new task id and a state past idle all agree within T_START; otherwise
   `unconfirmed`.
6. **Truthful state.** `STAT` reports idle / heating / leveling / printing / paused / stopped /
   error from the printer's codes, matching the touchscreen at every step of one real print with a
   pause and a resume (Q4). `complete` isn't on the list: this printer has never sent it. With the
   printer unplugged, its readings are marked INVALID within **30 s** (P15).
7. **Told when it ends.** Finished, stopped, failed or out of filament reaches the requester on
   Discord with a picture within **2 min** of the job ending (sim 3 of 3, real 1).
8. **Every job traceable.** One record per job links prompt → model hash → G-code hash → the
   printer's task id → approvals (who, when) → pictures → outcome, readable under the changelog's
   rule (R9).
9. **Pictures are logged, not hoarded.** Each picture taken is one changelog row. Pictures kept
   with a job record are of the inside of the enclosure only and are deleted after **30 days**.
10. **Anyone home or away can stop it.** A resident's Stop, confirmed once, has the printer reporting
    stopped or idle within **T_STOP (60 s, Q12)**, on a job they didn't start, and the log names them.
    The same request from the MCP is refused. *(sim; real printer once, in the §8 session)*

## 3. Requirements

| ID | The system shall… | Rationale | Ver. | Source |
|---|---|---|---|---|
| P1 | start a print only on an approval given by a resident through a channel the model can't operate (§4), at most 30 min old, for that exact job (G-code hash) | the model must not be able to approve itself | T | A2 |
| P2 | re-check at approval time: printer idle, no alarm, a fresh bed picture, and the job's CANVAS tray loaded with the filament name and color it had when it was prepared, by a name equal to the preset's material (a mismatch is refused, and so is a start while the printer isn't saying what's loaded: **Aman, 2026-12-28**; it said "the card asks a person", but someone away from home can't see the trays, and then nothing could check the one the start has to name); and drop a request if the printer was used after its picture, or could have been: out of sight for over 2 min, or the gateway restarted. `FIL` can't be the filament check: the printer unloads after a finished job, so it reads 0 then, and 1 after one stopped mid-print (Q4). **The start must name the tray it checked** (Q6): with none named, the printer picks one itself. If two trays fit, a person chooses. After it loads, compare the tray in use, and say so if it's another filament | the bed can change between the request and the tap | T | A2 |
| P3 | refuse to start while any job is loaded or running | never interrupt or queue over someone's print | T | A3 |
| P4 | never pause, stop or change a running print on its own, whoever started it | a wrong stop ruins hours of someone's print, and nobody has measured how often a model would be wrong | T | A3 |
| P5 | slice on the Obelisk from a model and a preset kept in the repo; accept only `.scad` and `.stl`, never G-code and never a `.3mf` (a slicer's project file can carry its own settings and custom G-code past the preset) | G-code is raw machine commands; trusted by construction | T, I | A4 |
| P6 | refuse a slice outside the bed volume or above the preset's temperatures, both read from the G-code and not from the slicer's summary | catches a bad preset or model before the printer | T | A4 |
| P7 | have the IOC execute a start only for a job id whose approval record the gateway wrote to the spool (only the gateway writes it) | an accident guard, not a security one: the router LAN holds only Hestia devices and Aman, but one of Aman's own scripts or tests pointed at the house (his laptop's CA env defaults there) could still `caput` it | T | A2 |
| P8 | keep `NOZ:VAL`, `BED:VAL` and `SPD:VAL` disabled when starts are enabled (split control flags) | least privilege: nothing in this design needs heater setpoints, and one env var keeps a stray write from reaching them | T, I | A2 |
| P19 | blink the chamber light for 20 s after the upload and before the start command, then check again that the printer is idle, wasn't used since the tap, and holds the approved filament. No blink, no start | someone may be lifting a part off; an upload can take minutes, and the last look was at the tap | T, D | Aman, 2026-12-28 |
| P18 | allow the chamber light to be switched by anyone in a shared area, under its own flag (`HESTIA_PRINTER_LIGHT`) that opens nothing else on the printer | the camera sees little in the dark; the worst a wrong write does is a dark picture. **An exception to the review gate, approved by Aman 2026-12-27** | T | Aman |
| P9 | report a start `confirmed` only from the printer's readbacks (job name, task id, state) | write-gateway R7 | T | A5 |
| P10 | derive `STAT` from `machine_status` + `sub_status` as a fixed word list, show an unmapped code as `state:<m>/<s>`, and serve the full job name | "done" must be visible; ITER-PCDH.md on free-form STAT | T, D | A6 |
| P11 | notify the requester of the job's end state with a picture within 2 min | the point of watching | T | A7 |
| P12 | keep one record per job, and log every picture as a changelog row | traceability; R8 | T, I | A8, A9 |
| P13 | send the printer at most one request per 2 s, from one owner (the IOC) | the printer's cooldown drops answers | T, A | — |
| P14 | let any resident stop any print from Discord, asking once to confirm and logging who; refuse a stop from every other front-end; stop only the print the person was looking at (its task id); and say "stopped" only when the printer does. **Starts don't ship without it** | whoever can start a machine from away must be able to stop it from away | T, D | A10 |
| P15 | mark every printer reading INVALID when the printer hasn't answered for 30 s, and refuse to start on an INVALID one | a lost printer reads "idle" today, forever | T | A2, A6 |
| P16 | render and slice in a container with no network, no access to the house's files, and limits: 2 GB of memory (no swap), 2 CPUs, 5 min. Hitting one refuses the model | a `.scad` is a program: it can loop forever, and it can read files. The Obelisk also runs the house. Measured: a corrupt 684-byte STL took 2 GB in a second; a real 7 h print needs 0.9 GB and 84 s | T, I | A4 |
| P20 | delete from the printer only files its IOC uploaded, by the exact names it wrote down as it sent them, once each one's job is over and the printer has been idle and answering for 10 min; never a file that's printing, or one whose print it lost sight of; and call it deleted only when the printer's own list no longer has it. Its own switch (`HESTIA_PRINTER_DELETE`) | they pile up, and the printer can't say when it's full (Q2); a delete can't be undone, and the storage is everyone's | T, D | A3; Aman, 2026-12-28 |
| P17 | post a picture after the first layer, at 10 % and at 50 % of a print Hestia started, with Stop on it | someone has to be able to see it going wrong | T | A7 |

## 4. Alternatives: how the person says OK

**Aman, 2026-12-28: "the model can't approve by itself" is a gate, not a weight.** It's
P1, a "shall": no score elsewhere can buy it back. A fails it, and the only real contest is B
against C, which differ in one criterion (dependencies): 3.85 to 3.69 with the other weights as they
are. No choice of weights puts C ahead, so there are none left to fix. The table is kept as drafted.

**B isn't a perfect 5.** A Claude that can drive its person's browser or desktop, where Discord is
signed in, could tap Approve. B stops a model with Hestia's own tools, not one with someone's hands.
Only D stops both. The log and the tap's own picture would show it afterwards (risk 5, §8).

Gates (pass/fail): the person can give the OK remotely, from a phone; and the model can't approve by itself.

Weights, as first proposed by Claude, before the second gate: the model can't approve
by itself 35 % · works remotely 25 % · the log names a person 15 % · effort 15 % · fewest
dependencies 10 %.

| Option | Model can't self-approve | Remote | Attributed | Effort | Deps | **Weighted** |
|---|---|---|---|---|---|---|
| A. "OK" typed in chat; Claude passes it on | 1 (fails gate) | 5 | 2 | 5 | 5 | 3.15 |
| **B. Discord card to the person with picture, estimate, recommendation; Approve / Reject** | 5 | 4 | 5 | 3 | 3 | **4.25** |
| C. MCP elicitation: the MCP server asks the person directly in their client | 5 | 4 | 5 | 3 | 2 | 4.15 |
| D. A physical arm button at the printer (the earlier proposal) | 5 | 1 (fails gate) | 4 | 3 | 4 | — |

**Decision (Aman, 2026-12-28): B**, any resident may approve (the requester, or someone at home who can see the
bed), and the log names both. **Sensitivity:** A overtakes B only if "the model can't self-approve"
weighs under about 10 % (the rest scaled up). C is the same idea without Discord. Add it as a second
channel if the gate passes in Claude Code and claude.ai (**TBD, Q11**: do they support elicitation?).
D stays available as an optional extra.

**Where slicing runs:** on the Obelisk (chosen), against slicing on the requester's machine and
uploading G-code. Only server-side slicing satisfies P5, and a roommate needs no slicer installed.
It costs a pinned slicer on the Obelisk (Q10, built).

**How the gateway reaches the slicer:** a shared folder (chosen), against HTTP and against the gateway
starting a container per model. HTTP needs a network, which P16 rules out. Starting containers needs
Docker's control socket, which amounts to root on the server, in the one service every front-end can
reach. The folder needs neither. Its cost is polling, and a heartbeat file so the gateway can tell a
missing slicer from a slow one.

**What a stop names:** the print's task id, in a PV of its own (`STOP:VAL`, chosen), against the existing
`CMD:VAL = stop`. `CMD:VAL` stops whatever is running when it arrives, so a tap on an old message could
end the next person's print; it also opens pause and resume with it, and does nothing, silently, when
it's off. **Where the button is:** on a print's card once it has started, and under `/printer` for any
print, because most prints are started at the touchscreen and have no card.

## 5. Hazards and failure modes

**Top-down.**
- **People:** fire and fumes in a shared room. **Corrected 2026-12-27:** the draft said this adds
  nothing beyond Elegoo's own remote start. It does: the printer is in LAN-only mode, so that app is
  off (Q1, Q7), and **Hestia would be the first way to start it with nobody home.** P1, P5 and P6
  cover a print nobody chose and G-code nobody checked. The protections that don't depend on Hestia
  are the printer's own thermal-runaway cutoff (its firmware) and the building's smoke alarm
  (hardware); neither cuts the power. **Every Hestia protection, Stop included, is software on one
  server.** **Aman accepted this on 2026-12-27**, knowing the above: starts are allowed with nobody
  home. Still recommended: a smoke/heat sensor on a puck by the printer, and a power cutoff that
  works without Hestia (a plug rated for the printer).
- **Hands in the machine:** a remote start while someone is lifting a part off the bed: the bed and
  head move and heat with no warning. The bed picture is minutes old and nobody re-checks the one
  taken at the tap. **Aman, 2026-12-28:** the chamber light blinks for 20 s before a start (P19). It only
  warns someone who is looking, so it isn't a protection. **A tapped start can't be called back from
  Discord** until the printer shows the job, and then with Stop. At the printer, the power switch works.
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
Hestia does nothing to a running print on its own. When a person wants it safe, that's a stop, not a
pause: a paused printer turns its nozzle off after 5 min but keeps the bed hot (Q8).

| Part | Failure mode | Effect | Cause | Detection | Sev. | Mitigation |
|---|---|---|---|---|---|---|
| Approval | bypassed or replayed | a print nobody approved | model loop; a stray `caput` from a script | no approval record for that job | High | P1, P7: Discord identity, hash-bound, 30 min expiry, single use |
| Bed picture | misjudged as clear | crash, failed print | thin leftover part, glare | first-layer picture | Med | person decides on the picture; first-layer check (§1) |
| Start | not followed | job sits waiting | a screen dialog, CANVAS mapping | readback timeout | Low | `unconfirmed`, person told; Q3, Q6 |
| Start | **prints from another tray** (seen 2026-12-28) | wrong material at the wrong temperature | no tray named, or a tray request the printer can't use: it accepts those and picks for itself | the active tray, read once the first layer has begun (before that it still shows the last job's) | High | name the tray, all three fields; compare the active tray afterwards (P2, Q6). **Built and seen right on the real printer 2026-12-28** |
| Tray readings | unanswered on their own | an old tray list taken as current | one lost reply (it's a separate request) | no reply in 8 s | Med | only the trays go INVALID; no start until they're back (up to 30 s) |
| Start | its answer is lost | called failed while the printer prints, and someone starts a second | Wi-Fi; the cooldown | the readings: file name and new task id | High | once sent it's never called failed: `confirmed` or `unconfirmed`, from the readings |
| Upload | slow, or hangs | the printer sits idle, and everyone waits | a big file on a weak link | 2 min limit (40 MB takes 9 s) | Low | refused with the reason, nothing started; the readings and Stop work meanwhile |
| STAT map | wrong state | missed "done", false "error" | unmapped `sub_status` | raw code in `SUBSTAT` | Med | P10; unknown codes show as `state:<n>` and alarm minor |
| IOC session | dropped | last values served as if live: "idle" long after the printer is gone, no alarms | 30 s ping missed, cooldown, printer off | no answer for 25 s | Med | P15: readings INVALID, no start; reconnect loop; P13 |
| Model | `.scad` that loops, eats memory or reads files | the Obelisk stalls, and the house with it; a file leaks into a part | a model's mistake | the limit it hits | Med | P16 |
| Stop | doesn't arrive | the print carries on | server, Wi-Fi or Discord down; the gateway's log full (it acts on nothing it can't log) | no readback within T_STOP | High | say so at once and say to use the touchscreen or power switch |
| Stop | reported when it didn't happen | nobody goes to look | the printer blips idle ~2 s as a job starts; a silent printer's last value reads idle | "over" has to hold 5 s on valid readings | High | P14; a fault isn't "stopped" either, and a stop is still sent to it |
| Stop | hits the wrong print | someone's print ruined | a tap on an old message | the task id doesn't match | High | P14: checked by the gateway and again by the IOC |
| Filament | wrong material in the tray | failed print, clogged nozzle | tray set up wrong by hand | none: we trust what the tray was set to | Low | P2; the card says "set up as"; first-layer picture |
| Slicer | different G-code than the GUI | surprise print | version drift, preset drift | G-code hash in the record | Med | pin the slicer version; presets in git |
| Slicer | **settings silently replaced by defaults, and it reports success** (seen 2026-12-27) | wrong temperatures, cold bed, part comes loose | a preset that inherits; no build plate given | compare the settings block in the G-code with the preset | High | flattened presets; refuse a slice whose own settings block disagrees with its preset |
| Storage on printer | fills up | upload fails | Hestia's files pile up | disk info (method 1048) | Low | P20: Hestia deletes its own files after the job. **Built 2026-12-28, on since 2026-12-29** (§8, step 7) |
| Delete | takes someone else's file | their work is gone | a name that looks like Hestia's | none afterwards | Med | P20: exact names from the IOC's own list, never a pattern |
| Delete | takes a file that's still needed | a print is lost, or can't resume | a power cut mid-print reads "idle" afterwards; the IOC restarted during a job; someone reprints it at the screen | the IOC saw it running and then idle, with no silence between | Med | P20: otherwise it stays until another job has run. Whether this printer can resume after a power cut isn't known, so this assumes it can. Left over: someone who presses Print on that same file in the 2 s between the last look and the delete |
| Delete | doesn't work | files pile up as before | busy printer, lost answer | the printer's own list still has it | Low | said in the log, tried again after 10 min |
| Discord | down | no approvals, no notices | outage | bot health | Low | fail closed; prints in progress unaffected |

## 6. Interfaces

| Boundary | Change | Who may change it |
|---|---|---|
| Gateway | `POST /print/prepare {model, kind: scad\|stl, preset, name, tray?}` → `{job, estimate, material, tray, tray_color, picture}` (`tray`, 1 to 4, may be left out when only one fits: **2026-12-28**) · `POST /print/submit {job, recommendation}` → sends the card · `POST /print/approve {job}` (bot front-end only, as the tapping person) · `GET /print/jobs` (with `trays`, or null when the printer isn't saying; **built 2026-12-27 for the sim**, with `POST /print/reject`, and `GET /print/cards` and `/print/picture` for the bot; the picture is fetched on its own, and the 30 min run from when it was taken) · `POST /snapshot {device}` (**built 2026-12-06, tests only, not deployed:** a TV's screen as PNG or a device's own camera as JPEG, one fresh frame per call, logged as `<device>:CAM`, the screenshot's rules and 30/min budget; `/screenshot` unchanged; `GET /pvs` lists the devices the person may photograph in `snapshots`; env `HESTIA_CAMERAS`). Model size cap **TBD**. Same identity, rate limit and changelog as `/write` | Aman, by PR |
| `gateway/access.py` | **Built 2026-12-27:** `may_print` (someone with a room), and `alarms`, a front-end that acts as itself and may only take pictures of shared areas. Residents may prepare, submit and approve, and stop any job, approve and stop from the Discord bot only (**Aman, 2026-12-27**; stop **built 2026-12-28**, `POST /print/stop {task}`, no rate limit, never waits behind a start). No remote pause or resume in this version | Aman, by PR |
| IOC (`HES:LR:PRINT1:`) | **Built 2026-12-06 (sim-tested, not deployed):** `STAT` from the CC2's codes, a fixed word list (`printer_ioc.STATES`), still a string so front-ends keep reading words (the common `:COS` enum is `ITER-PCDH.md`'s later step); new `SUBSTAT` (raw, archived), `JOB` → long string, `TASKID`. **Built and deployed 2026-12-28:** the words `preparing` and `uploading`; `TRAY1`…`TRAY4` `:STAT` (empty, loaded, in use), `:MAT` (the name set by hand), `:COLOR`, and `TRAY:ACT` (the one in the head; 0 for none, or not known: after a power cut it read 0 with `FIL` still 1), numbered as on the screen, asked every 30 s and at least 2 s from any other request (P13), with an alarm of their own. **Still to build:** `CAM:STAT`; `START:VAL` (job id) / `START:RBV` (last job sent) / `START:MSG` (why not) and `STOP:VAL` (task id) / `STOP:RBV` (last one sent) / `STOP:MSG` (why not), **built for the sim 2026-12-27 and -28, and for the real printer 2026-12-28**: a write to `START:VAL` answers once the start command has gone, so after the upload; the readings share one alarm, INVALID after 25 s of silence (P15) **built 2026-12-28**; `LIGHT:VAL` under `HESTIA_PRINTER_LIGHT` **built and deployed 2026-12-28** (P18); `HESTIA_PRINTER_STOP` and `HESTIA_PRINTER_START` allow one each, start only together with stop, and neither opens what `HESTIA_PRINTER_CONTROL` does (setpoints, speed, `CMD:VAL`): **built 2026-12-28** (P8, P14) | Aman, by PR (`docs/NAMING.md` first) |
| Spool | a volume shared by the gateway (writes sliced jobs and approval records) and the IOC (reads, uploads, and renames a record to use it up, so an approval is good for one start even across restarts; and keeps `on-printer.json`, its list of the files it has put on the printer, **2026-12-28**). The record names the tray, its material and its color (**2026-12-28**), and the IOC checks all three again. Format: `ioc/print_spool.py`, imported by both | Aman, by PR |
| Slicer | **Built 2026-12-28** (`slicer/README.md`). A container that shares one folder with the gateway and nothing else: the gateway puts in a model and a preset name, the worker puts back G-code or the reason (format: top of `slicer/worker.py`). One model at a time; `prepare` waits up to 330 s. Presets are `slicer/presets/*.json`: names of Elegoo's profiles, the build plate, and what the G-code must say. The image build writes them out in full (**flattened**) from the slicer it downloads, so Elegoo's files stay out of the repo (ElegooSlicer is AGPL-3.0) | Aman, by PR |
| MCP | `print_prepare`, `print_submit` (its answer tells Claude when to look at the pictures and that it may only advise), `print_jobs` (also lists the presets); no approve, no stop. **Built 2026-12-28**, listed only with `HESTIA_MCP_PRINT=1`; prepare and submit need the person's opt-in to act; `print_prepare` takes `tray`; `printer_status(device)` **built 2026-12-28**, always listed: a read of everything the printer reports, trays included, and whether it's answering. The list of files on the printer isn't in it; `snapshot(device)` **built 2026-12-06** (an image: the camera's JPEG or a TV's PNG; a read, so no write opt-in) | Aman, by PR |
| Web (pvdash) | **Built 2026-12-06:** a "picture" button on the printer's card (and "screenshot" on the TV's), shown only for the devices in `snapshots`; one picture per click, nothing automatic, each a log row. **2026-12-28:** a row per tray, and "no answer" on a card whose device has gone quiet | Aman, by PR |
| OpenSCAD tool | hands over `.scad` (preferred: small, renders on the Obelisk, reproducible) or `.stl`, plus a sidecar: face down, material, quantity, key dimensions, supports needed | the OpenSCAD design's owner |
| Gateway → bot, pictures | **Built 2026-12-28, sim only** (P17): `GET /print/updates` (bot only): the newest picture of the print Hestia has running, with its milestone, progress and task id; nothing once it's over. `GET /print/picture?job=&n=` is the picture. `GET /print/jobs` lists each job's pictures | Aman, by PR |
| Bot | approval card (`bots/print_cards.py`, **built 2026-12-27, not yet tried in Discord**; off unless `HESTIA_PRINT_CARDS_CHANNEL_ID` is set); Stop with a confirm step, on the card and under `/printer` (`StopButton`, **built 2026-12-28, not yet tried in Discord**). Pictures while it prints, with Stop under each, in the cards' channel; the requester is pinged for the first layer and for a wrong tray (**built 2026-12-28, not yet tried in Discord**). Still to build: failure messages to the requester | Aman, by PR |
| Alarm bot | **Built 2026-12-27:** says in #alerts when any job ends, with a picture (`alarms/print_jobs.py`). **Since 2026-12-28** it says so in the print cards' channel, or in #alerts if that isn't set or refuses the post. **2026-12-28:** it tells the gateway how it ended, `POST /print/ended {name, how}` (this front-end only), which writes the outcome in the job's record and answers whose print it was; the message then names and pings them. A gateway that's down hears about it later | Aman, by PR |

## 7. Verification

| Acceptance | Step | Expected | Evidence |
|---|---|---|---|
| 1 | §8 session, then 3 cubes from 3 prompts | 3 of 3 end-to-end | session log, job records |
| 2 | sim: no / expired / non-resident approval; `caput START:VAL` with a job id that has no approval record | refused; printer state unchanged | `gateway/tests/test_print.py`, session log |
| 3 | sim job started "from the touchscreen" + injected failure | busy; no pause/stop/delete sent | `test_print.py` |
| 4 | G-code upload attempt; unknown preset; 300 mm model; hot preset | each refused before upload | `test_print.py` |
| 5, 6 | real print with pause and resume, touchscreen beside the log | states match at every step | session log |
| 7 | sim end states; one real | message + picture ≤ 2 min | `test_print.py`, Discord |
| 3 (P20) | the real IOC loop against the stand-in: files of ours and of others, a job that ends, is stopped, never starts, is reprinted, or is cut off by silence or a restart | only ours go, only once their job is over; nothing without the switch | `test_printer_delete.py` |
| 2, P2 | sim: no tray named with two that fit; an empty, wrong or swapped tray; trays unknown; another tray loaded | refused before slicing, or at the tap; the last one said once, and nothing sent | `test_print.py`, `test_printer_states.py` |
| 10 | sim: stop someone else's print as each resident, from each front-end, late, ignored, and with the printer silent | only a resident on Discord; never "stopped" without the printer's word | `test_print.py` |
| 6 (silence) | sim: unplug it mid-print | INVALID, values kept, no start | `test_printer_states.py`, `test_print.py` |
| 1, 2, 5 (P19) | the real IOC loop, the driver's own upload code and Channel Access, against a stand-in for the printer | the approved bytes from the approved tray, after the blink; anything that changes during the upload stops it; a lost answer is never "failed" | `test_printer_start.py`, `test_real_start.py` |
| 8, 9 | read a job record and `/log` as each roommate | complete chain; one row per picture | `test_print.py` |

**Sim results, 2026-12-27** (`gateway/tests/test_print.py`, `ioc/tests/test_printer_states.py`,
`alarms/tests/test_print_jobs.py`): items 2 and 4 pass; 3 passes for starts (nothing here can pause,
stop or delete yet); 5 passes with a placeholder T_START of 30 s; 7 passes for "it ended", within 30 s
on a replay of a real job. Not covered: slicing (a stand-in, Q10), the MCP tools, outcomes written
back to the job record, 1, 6, and anything on the real printer or in Discord.

**Sim results, 2026-12-28:** item 10 passes, with placeholders for T_STOP (60 s) and for what a stop
looks like: the sim walks the driver's codes for it (2503, 2504, then idle) and leaves `PROG` where it
was, and nobody has watched the real printer do either (Q12). The silence half of item 6 passes on the
sim (`--sim-unplug`) and on the real printer's loop with a driver that hangs; **not yet by unplugging the
real one.** The MCP tools pass through the real MCP client. Not covered: Discord itself.

**Pictures while it prints, 2026-12-28** (P17, `test_print.py`): on the sim IOC, one job gives exactly
three pictures, after the first layer, at 10 % and at 50 %, each one log row under the requester's name.

- **"First layer done" is `LAYER` ≥ 2.** In all 7 jobs whose start the historian has (2026-12-07 to
  12-11), `LAYER` is 0 while the nozzle purges (77 to 85 s), 1 during the first layer, and 2 when the
  second begins. It and `PROG` drop to 0 within about 4 s of the job starting, minutes before `STAT`
  says `printing`, so the last job's 100 % can't trigger one.
- Several due at once are one picture. No camera after three tries: posted without one, Stop included.
- A start that came late (`unconfirmed`) is watched; anyone else's print isn't, nor is Hestia's own file
  started again from the touchscreen. Those have the message at the end, and `/printer`.
- Nobody judges the picture: the message asks a person to look (P4).
- After a bot restart, the newest picture of a running print is posted a second time.

**On the real printer, 2026-12-28** ([results](printer-session.md#results-2026-12-28)): the measured half of
item 7 passes (15 s, with a picture), and so does the silence half of item 6. The other half of item 6 is
not met: two codes had no word, and the touchscreen was compared only while paused. Item 10's timing was
measured (11 s at most), but with a typed command, not Hestia's own Stop.

**After the session, 2026-12-28, on the sim** (`test_print.py`, `test_remote_mcp.py`,
`test_printer_states.py`, `test_print_jobs.py`): the sim now ends and stops as the real printer did, and holds
the four trays it had that day. P2's tray rules pass at all three places, including through the real sim IOC
(tray 1 approved, tray 1 in the head). The tray mapping was checked against the printer's own recorded answer.
The end message says how far a stopped print got. **Not covered:** the real printer's tray request from
Hestia's own IOC (only the driver's command line has asked), and naming a tray in a real start.

**The real start and Stop, 2026-12-28, on a stand-in** (`ioc/tests/standin_printer.py`: it answers as the
printer did that day, a start with no usable tray included). Passes: the exact start command for trays 1, 2 and 4;
a 3 MB file in the driver's 1 MiB chunks; never two requests closer than P13 allows, with the readings, trays,
blink and start all asking; readings and Stop during an upload; and no start after a slow or refused upload, a
failed blink, a swapped spool, or someone else's print, even one that's already over. Items 7 and 8 now pass on
the sim: the message names and pings the requester, and the record gets the outcome. **Not covered:** the
printer itself, a big upload's time, Discord, and check 1.

**Slicer results, 2026-12-28** (P5, P6, P16; `gateway/tests/test_slicing.py`, and the container on the
Obelisk run from the compose file's own entry):

| Check | Result |
|---|---|
| 20 mm cube with each preset (PLA 210/60 degC, PLA+ 220/60, PETG 250/70) | pass, 0.3 to 0.6 s each |
| Ball, tower grid, bridge, text, 250 mm bar, 250 mm tower | pass (on the laptop) |
| The two bad slices from "What the slicer needs" (35 degC bed; missing settings) | both refused, naming the temperature |
| Three `.scad` files that eat memory | all refused; the kernel killed the renderer three times and the worker never stopped |
| STL full of random numbers | refused before the slicer sees it, 0.2 s |
| Worker killed mid-slice | restarts itself, names the model as the cause, doesn't retry it |
| Time limit (set to 3 s) | refused at 3.3 s, nothing left running |
| Network, and writing outside its folder | unreachable; read-only |

**Limits of the check.** It allows only the 22 commands these presets produce and refuses the rest, so a
new slicer version may need some added. Elegoo's own start and end code is held to the temperatures
but not the bed's edges, since its purge line is outside them. A model that covers the whole bed is
refused by the slicer, because of the corner. Still open: the cube against one sliced in the window,
and whether any of this G-code prints well.

## 8. Measurement session, and the review gate

Supervised, with Aman at the printer, run from the Obelisk. **Only when the printer is idle and the
last person's part has been collected**: the session must not touch anyone's print. It uploads one
20 mm cube, starts it four times, stops it three times and prints it once. **Step by step, with the pass
limits and results: [`printer-session.md`](printer-session.md)** (run 2026-12-28).

| Q | Question |
|---|---|
| Q1 | ~~Firmware version~~ **Answered 2026-12-06: V02.01.01.13, LAN-Only mode on** (touchscreen, Settings → Device). That's past 02.01.00.00, the first version where pycentauri found the file list (1044) and video-stream (1042) methods working; pycentauri itself was tested on 01.03.02.51, so upload and start are still unproven on ours (Q2, Q3). No update needed: updates are one-way (02.00.02.00+ blocks downgrades) |
| Q2 | **Answered 2026-12-28: yes, and plain `.gcode` is accepted** (0.2 MB in 2 s). The driver's free-space numbers don't change when a 40 MB file is added, so they can't tell a full printer. ~~Does an upload over `PUT /upload` appear on the touchscreen? Is `.gcode` accepted, or does it want `.gcode.3mf`?~~ |
| Q3 | **Answered 2026-12-28: yes, 4 of 4, and it levels.** The printer shows the job within 1.6 s. The session's rule (twice the slowest) gives 3.2 s, but that covers the printer alone; Hestia's own start adds the upload and polling every 2 s. **Aman, 2026-12-28: 30 s, counted from when the start command has gone**, so an upload can't use it up. The upload has its own limit, 2 min. **Measured 2026-12-28:** 40 MB in 9.0 s and 8.9 s (4.4 MB/s, slowest 1 MiB piece 0.4 s), and the readings never lapsed. The largest file the gateway allows (134 MB) would take 30 s; the limit is four times that, for bad Wi-Fi |
| Q4 | The `machine_status` / `sub_status` sequence through heating, leveling, printing, pause, resume, stop and complete. **Partly answered from the historian** (jobs that ran 2026-12-07 to 12-11, all to 100 %): a finished job goes from 2075 straight to `sub_status` 0 and `PROG` 100. **2077 (`complete`) was never seen** in 2 s polling, so P10 and P11 can't wait for it: "finished" has to come from the change printing → idle with `PROG` at 100. Two codes aren't mapped: 3000 (2–4 s as a job starts) and 1066 (2–40 s after nozzle heating, just before the first layer, and 2 s blips mid-print). `FIL` reads 0 until just before the first layer and drops 2–4 s before the job ends, so it means "runout" only in between. **2026-12-28:** pause, resume, stop and finish are in the session's results. 2077 does come, for under 0.1 s, so the rule above stands. 1066 also fills the gaps between steps, up to 27 s. Still open: a real runout, a multi-color job |
| Q5 | After completion: is the filename cleared? (**Yes when idle**, with the task id: status read 2026-12-27; `PROG` stays at 100 and the layer at its last value.) ~~Does the screen need a tap before the next start?~~ **No** (2026-12-28, after a finished job and after a stopped one) |
| Q6 | **Answered 2026-12-28.** Trays count from 0. `status` is 0 empty, 1 loaded, 2 in use; an empty tray keeps its old label, and `active_tray_id` is -1 when nothing is loaded. PLA+ and PLA Silk both have type "PLA", so match on the name. **`T0` does not mean tray 1:** the start has to say so, in `config.slot_map`: `[{"t": 0, "canvas_id": 0, "tray_id": N}]` (obeyed for trays 1 and 2, one-tool file; format from [elegoo-homeassistant](https://github.com/danielcherubini/elegoo-homeassistant/blob/main/docs/CC2_PROTOCOL.md), which reports that a partial or out-of-range entry is accepted and prints from tray 1). No prompt appeared. ~~CANVAS: is one connected, and does it say what's loaded (method 2005: each tray's material and whether it's loaded)? Which tray does a start use? pycentauri 0.9.1's `start_print` sends only the file name and where it's stored: it can't choose a tray, and its `auto_leveling` argument is accepted and then ignored. The sliced G-code does name one (`M6211 ... T0`, then `T0`, in Elegoo's start code), so the tray may be the slicer's choice: **does `T0` mean tray 1?** Does a mapping prompt appear on the screen?~~ |
| Q7 | **Partly answered 2026-12-28:** the driver's snapshot took 1.6 s, and the dashboard's pictures arrived around the same time. The delay behind real life wasn't measured. Camera: two viewers at once; picture latency (the gateway's `/snapshot` holds the stream for one frame). The Elegoo app is off in LAN-only mode, so it can't be disturbed (Aman, 2026-12-06) |
| Q8 | **Answered 2026-12-28:** the nozzle's goes off by itself after 5 min; the bed's was still on at 10 min. ~~On pause, do the heaters stay on, and for how long?~~ |
| Q9 | **Answered 2026-12-28: no**, not a recorder and typed commands at once: the IOC never dropped in 95 min. The slicer's own tab wasn't tried. ~~Does a second MQTT client (the slicer's device tab) disturb the IOC's session?~~ |
| Q10 | ~~Can the Obelisk run the same slicer, and does it produce the same G-code as the laptop for the cube?~~ **Answered 2026-12-28: yes.** ElegooSlicer 1.5.3.5's Linux AppImage, in an Ubuntu 24.04 container with no network, gives the laptop's G-code line for line except the timestamp, in 0.2 s and about 106 MB. See "What the slicer needs" below. Open: the cube against one sliced in the window |
| Q11 | Do Claude Code and claude.ai show MCP elicitation requests? (Option C) |
| Q12 | **Answered 2026-12-28:** idle with both targets at 0 in 11 s at most, so T_STOP stays 60 s. `PROG` goes to 0, and the head parks at the back, clear of the part. ~~Stop (method 1022): how long until the printer reports it (T_STOP), what STAT and `PROG` show, whether the heaters go off, and where the head ends up. Do this one **before** the first full print~~ |

**What the slicer needs** (20 mm cube, 0.4 mm nozzle, 0.20 mm Standard, Elegoo PLA+; ElegooSlicer
1.5.3.5 on Windows, 2026-12-27). Every run exited 0 with no warning, including the wrong ones:

| Presets given | Nozzle | Bed | Time | Filament |
|---|---|---|---|---|
| Elegoo's files as shipped | 200 degC | 35 degC | 19 min 19 s | 0.00 g |
| Flattened | 220 | **35** | 13 min 37 s | 4.01 g |
| Flattened, and `--curr-bed-type "Textured PEI Plate"` | 220 | 60 | 13 min 37 s | 4.01 g |

- As shipped, 111 settings differ from the flattened ones: the command line doesn't follow `inherits`
  and uses defaults. (OrcaSlicer upstream says it fixed this in 2.5.0; Elegoo's fork hasn't yet.)
- With no plate named it assumes a Cool Plate.
- **P6 can't be a plain 0 to 256 mm check.** Elegoo's start code purges at Y = -1.2 on every print, and
  the profile excludes the corner X 246 to 256, Y 0 to 20. Check the model's own moves, not the purge.

**On the Obelisk**, 2026-12-28 (Ubuntu 24.04 container; no network, read-only, not root, 2 GB, 2 CPUs;
flattened presets and the plate named). The download matched GitHub's SHA-256 (`7b3b3f08...0101afc`):

| Model | Result | Time | Memory |
|---|---|---|---|
| 20 mm cube | same G-code as the laptop, except the timestamp | 0.2 s | 106 MB |
| Bumpy ball, flat base, 240,000 triangles (7 h 18 min print, 38 MB of G-code) | sliced | 84 s | 0.9 GB |
| Bumpy ball standing on a point, 499,000 triangles | refused, exit 156, no reason given | 148 s | 0.6 GB |
| 300 mm cube | refused, exit 206, "no object fully inside" the plate | 0.1 s | 93 MB |
| Corrupt STL (684 bytes) | **killed at the 2 GB limit** | 1 s | 2 GB |

- So a bad *model* does fail with an error code and a `result.json`; bad *settings* don't.
- `gateway/slicing.py` would have passed the corrupt file (its length is right): check that every
  coordinate is a sensible number before the slicer sees it.
- The AppImage bundles what looks like a real-time messaging library (`libagora_rtm_sdk`). Another
  reason for no network.

**Review gate:** Aman reviews the need and acceptance check, fixes the weights in §4, OKs the
session, then reviews this document with the session's answers before any start path is built
against the real printer or reaches the Obelisk. Building against the sim may start earlier.

**Passed, 2026-12-28.** Aman approved the need, §2, and the three proposals (§4, §5, Q3).

**Switching it on**, one step at a time, each only while the printer is idle. Every switch is a line in the
server's `deploy/.env`, and off without it:

| Step | Switch | Try it, at the printer | Pass |
|---|---|---|---|
| 1 | none | deploy | the dashboard and the light work as before |
| 2 | `HESTIA_PRINT=1`, `HESTIA_PRINTER_STOP=1`, `HESTIA_PRINT_CARDS_CHANNEL_ID`, and the slicer running | start a cube from the touchscreen, then Stop it from `/printer` in Discord | the printer stops within 60 s and the log names who (check 10) |
| 3 | `HESTIA_PRINTER_START=1`, `HESTIA_MCP_PRINT=1` | a cube from one prompt, with someone at the printer; compare the touchscreen's words with `STAT` at every step | right tray, light blinks first, pictures arrive, the message names the requester (checks 5 to 8) |
| 4 | | a 40 MB file of comments: upload it, time it, delete it (nothing to print, so nobody has to be there) | sets the upload limit (Q3) |
| 5 | | two more cubes from two more prompts | check 1: 3 of 3 |
| 6 | | tell the residents that prints may now start with nobody home (risk 4) | they know |
| 7 | `HESTIA_PRINTER_DELETE=1` | list the printer's files, print something from a prompt, list them again 15 min after it ends | that one file is gone and every other is still there (P20) |

**Results, 2026-12-28, on the real printer:**

| Step | Result |
|---|---|
| 1 | Pass for the dashboard loading and every reading. The light wasn't switched from the dashboard |
| 2 | **Pass.** Confirmed 16 s after the tap, 5 s of it the wait to be sure; the log names who. The printer took about 10 s to answer the stop, longer than the gateway waits for it, so the readings decided, as designed |
| 3 | **Pass.** Tray 1 as approved, light blinked, start confirmed 38 s after the tap, pictures at 10 %, first layer and 50 %, the touchscreen's words matched from heating to printing, finished at 100 % in 17 min, and the record and message name the requester. By caliper the cube is 20.05 × 20.04 mm and 20.00 mm tall |
| 4 | **Done:** 40 MB in 9 s (Q3) |
| 5 | **Pass, 3 of 3** (check 1): three cubes from three prompts, each approved with one tap. Confirmed starts 38, 39 and 34 s after the tap; 17, 19 and 18 min with heating and leveling; tray 1 and three pictures each time. The third ran on the 2 min upload limit, and its finished message came to the print cards' channel with a picture and a ping. Three of three is a short record: at 95 % confidence it only says that at least 37 % of prints would work |
| 6 | **Done:** Aman told the residents, 2026-12-28 |
| 7 | **Passed 2026-12-29:** 23 files before, 24 when a 15 mm tile finished, then the same 23 names again. The tile's file went a little over 10 min after the print ended, and nothing else did. Not tried on the real printer: a power cut, a restart mid-print, or a reprint from the screen (stand-in only) |

**Seen on the way:** `printer: ready` with a finished cube still on the plate. The printer can't sense it, so the
picture and the person who taps are the only check (P2). And the stub of the stopped cube, black on a black
plate, was barely visible in the picture.

**Opening the rest later** (Aman, 2026-12-27: fine, after more testing), one at a time, each with its
own flag and test: stop first (P14), then start, then pause and resume, speed. Nozzle and bed last:
nothing in this design needs them (P8).

**Open risks**, likelihood (L) and consequence (C):
| # | Scenario | L | C | Handling |
|---|---|---|---|---|
| 1 | The printer won't start without a tap on its screen (Q3, Q5, Q6) | Low (was Med: 4 of 4 started, 2026-12-28) | High | If it happens, remote start isn't possible; the design falls back to "prepare + upload, a person starts it at the printer" |
| 2 | Something on the router's Wi-Fi drives the printer directly, around Hestia (it needs the access code) | Low | Low | The Wi-Fi holds only Hestia devices and Aman; keep the code in `.env` only |
| 3 | A leftover part the picture can't show | Low–Med | Med | First-layer picture, with Stop on it |
| 4 | A fire starts with nobody home, and no protection in this design is hardware or cuts the power | Low | High | **Accepted by Aman, 2026-12-27.** Printer firmware + smoke alarm; the recommended sensor and cutoff would lower it. The residents agreed to prints nobody is standing next to; that nobody may be *home* is a bigger thing, so tell them before the first one |
| 5 | A Claude with control of someone's browser or desktop taps Approve in Discord | Low | Med | Same start checks apply; logged under that person's name with a picture. Only a physical button would prevent it (§4, D) |

## 9. Design review, 2026-12-27

| # | Finding | Outcome |
|---|---|---|
| 1 | "Adds nothing beyond the vendor's remote start" was false: LAN-only mode turns that off | Corrected (§5). **Aman:** allow starts with nobody home, as designed; risk 4 |
| 2 | Starting from away had no way to stop from away | **Aman:** any resident may stop any print; P14, check 10 |
| 3 | "Watches it" had no requirement, and Claude's conversation is long over by then | **Aman:** pictures to Discord; when a Claude asked for the print, it checks them too and only suggests. Read here as that person's own Claude, while its session is open, not a model on the server: P17, P4 |
| 4 | "Filament present" would refuse every start | **Aman:** read the tray and refuse a mismatch; P2, Q6 |
| 5 | "Can't self-approve" was a weight, so a high score elsewhere could outbid it | **Aman, 2026-12-28:** a gate (§4) |
| 6 | Readings from a lost printer look live | P15 |
| 7 | A `.3mf` can carry settings and G-code past the preset; a `.scad` is a program | P5, P6, P16 |
| 8 | Nobody considered a person's hands in the machine | **Aman, 2026-12-28:** blink the light first (§5, P19) |
| 9 | Checks 6 and 7 waited for a `complete` this printer never sends | Reworded, before any test against them |
| 10 | The slicer can ignore its presets and still report success | Flattened presets, and check the G-code against them (§5, §8) |
