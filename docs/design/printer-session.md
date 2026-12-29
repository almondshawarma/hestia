# Measurement session: the real printer

**Tier 2:** it heats and moves the shared printer, on commands from the server. Part of
[`printer-jobs.md`](printer-jobs.md) §8, whose questions (Q2 to Q9, Q12) it answers.
**Status:** run 2026-12-28; see [Results](#results-2026-12-28). Five of the six limits passed. Aman went through
the limits beforehand and had two changed (a cap on the start time, and what G can show). **Don't move them.**

**Need:** know how the real printer uploads, starts, pauses, stops and ends, because Hestia's version of
all five is tested only against a simulator that guesses.

**How:** nothing in Hestia learns to start the printer. The commands are typed by hand, one at a time,
with the printer driver's own command line (`centauri`), which is already in the printer IOC's
container. The IOC stays read-only, and what it shows is part of what's being tested.

```mermaid
flowchart LR
  A[A. Look only] --> B[B. Upload]
  B -->|refused| X[End: a person prints, Hestia watches]
  B --> C[C. Start, stop while heating]
  C -->|needs a tap on the screen| X2[End: Hestia uploads, a person starts]
  C -->|stop fails| X3[End: no remote start]
  C --> D[D. Start, stop at layer 3]
  D --> E[E. Full print, pause, resume]
  E --> F[F. Start again without touching the screen, stop]
  F --> G[G. Switch it off]
```

## Limits, fixed beforehand

| | Passes if | Why that number |
|---|---|---|
| **Start** (C, D, E, F) | 4 of 4 start with no tap on the screen | one that sometimes waits for a tap can't be used from away |
| **T_START** | the slowest of the 4 takes at most **40 s**, from the command to a new task id, the file name and a state past idle. T_START is then twice the slowest | the gateway's 30 s is a guess, and four starts won't show the slowest there is, so double it. The Discord bot waits 90 s for an answer: 2 x 40 s fits inside that |
| **Stop** (C, D, F) | 3 of 3 idle within **50 s** of the command, with both heater targets at 0 | the gateway has to see idle within 60 s: up to 5 s goes to polling, and 5 s is spare. (Its check that idle lasts 5 s may run past the 60) |
| **State words** | Hestia's `STAT` agrees with the touchscreen at every step of E | acceptance check 6 |
| **Lost printer** (G) | every reading INVALID within 30 s of switching it off, and live again without help once it's back on | P15 |
| **End message** | in #alerts with a picture within 2 min of the end of E | P11 |

A miss is a result, not a reason to retry until it passes. Write it down and carry on, unless the table
of stops below says otherwise.

## When to stop the session

Someone stands at the printer from C to F, close enough to reach the screen and the power switch.

| If | Do |
|---|---|
| Smoke, a burning smell, or a heater still climbing past its target | Power switch, at once |
| The nozzle hits the bed or a part, or the head grinds | **Stop** on the touchscreen; power switch if it doesn't obey within a few seconds |
| A stop sent from the server hasn't begun after 60 s | **Stop** on the touchscreen. End the session after that part: remote stop has failed |
| After a stop, a heater target isn't 0 | Turn it off on the touchscreen, write it down, end the session |
| Anything asks a question on the screen | Photograph it first, then answer it |
| Someone needs the printer | Finish or stop the current part, then leave it |

Use the power switch only for the first two: it also stops the fan that cools a hot nozzle.

## Before the day

1. The PR with the slicer, Stop and the lost-printer check is merged, and the printer IOC and the alarm
   bot are redeployed. G needs that; the rest doesn't.
2. Build the slicer. This makes an image and starts nothing:

   ```bash
   cd ~/helios/hestia/deploy && docker compose build hestia-slicer
   ```
3. `HESTIA_PRINTER_CONTROL` stays off, as it is now.
4. Tell the others that the printer is taken for about two and a half hours.
5. Read this page through once, and change the limits if you disagree with them.

## Setting up (15 min)

**At the printer.** It's idle, the last person's part has been collected, the plate is clean and on, and
the camera's view is clear. Write down what's in each tray. Put the filament for the cube in tray 1, and
take out any tray holding a different *material* (another color is useful: it shows which tray gets
used).

**On the server, window 1:** the recorder. Leave it running from A to F.

```bash
mkdir -p ~/printer-session && cd ~/printer-session
pr() { docker exec -i hestia-hestia-ioc-printer-1 sh -c 'PYCENTAURI_HOST=$HESTIA_PRINTER_HOST PYCENTAURI_ACCESS_CODE=$HESTIA_PRINTER_ACCESS_CODE centauri "$@"' pr "$@"; }
pr watch --json --period-ms 1000 | while IFS= read -r l; do echo "{\"t\":$(date +%s.%3N),\"s\":$l}"; done | tee -a status.jsonl | jq --unbuffered -r '[(.t|floor|strflocaltime("%H:%M:%S")), "\(.s._cc2.machine_status)/\(.s._cc2.sub_status)", "nozzle \(.s.TempOfNozzle)>\(.s.TempTargetNozzle)", "bed \(.s.TempOfHotbed)>\(.s.TempTargetHotbed)", "\(.s.PrintInfo.Progress)%", "layer \(.s.PrintInfo.CurrentLayer)", "\(.s.PrintInfo.Filename)"] | join("  ")'
```

**Window 2:** the commands. `pr` only looks. `act` is the only thing here that changes the printer, and it
writes down when each command was sent and answered. `note` is for what you see.

```bash
cd ~/printer-session
pr() { docker exec -i hestia-hestia-ioc-printer-1 sh -c 'PYCENTAURI_HOST=$HESTIA_PRINTER_HOST PYCENTAURI_ACCESS_CODE=$HESTIA_PRINTER_ACCESS_CODE centauri "$@"' pr "$@"; }
note() { echo "$(date +%s.%3N) $(date +%T) $*" | tee -a notes.log; }
act() { note "SEND $*"; pr "$@" --enable-control 2>&1 | tee -a notes.log; note "ANSWERED $*"; }
```

**The cube.** Choose the preset for the filament in tray 1: `pla-0.20`, `pla-plus-0.20` or `petg-0.20`.

```bash
P=pla-plus-0.20
cd ~/helios/hestia/deploy && docker compose run --rm -T --entrypoint python3 hestia-slicer -c "
import sys, worker, pathlib as p, tempfile
d = p.Path(tempfile.mkdtemp()); (d/'c.scad').write_text('cube(20);')
worker.slice_model(d/'c.scad', 'scad', sys.argv[1], d/'c.gcode'); sys.stdout.buffer.write((d/'c.gcode').read_bytes())" $P > ~/printer-session/cube.gcode
cd ~/helios/hestia/gateway && python3 -c "
import sys, json, gcode_check as g
p = json.load(open('../slicer/presets/' + sys.argv[1] + '.json'))
print(g.check(sys.stdin.buffer.read(), nozzle=p['nozzle'], bed=p['bed'], expect=p['expect']))" $P < ~/printer-session/cube.gcode
cd ~/printer-session && docker cp cube.gcode hestia-hestia-ioc-printer-1:/tmp/hestia-session-cube.gcode
```

It must print one line, `Facts(...)`, with that preset's temperatures: 210/60, 220/60 or 250/70. **Anything
else: don't upload it.** Printing time by the slicer: 11, 14 or 23 min.

Every command spends a few seconds connecting first, so times measured from `SEND` come out slightly
long. Leave about 10 s between commands. Three quick requests make the printer ignore everyone for a while,
the IOC included.

## A. Look only (10 min)

| Do | Write down | For |
|---|---|---|
| `pr status --json` with the recorder running, then look at the dashboard | does Hestia keep updating with three clients connected? | Q9 |
| `pr canvas --json \| tee canvas.json` | does each tray's material and loaded state match what you see? Are trays numbered from 0 or 1? | Q6 |
| `pr disk` and `pr files \| tee files-before.txt` | space, and whose files are there | Q2 |
| `time pr snapshot /tmp/a.jpg`, and at the same moment press "picture" on the dashboard | do both get one, and how long does each take? | Q7 |
| Optional: open the slicer's device tab on a laptop on Hestia's Wi-Fi | does either side drop? | Q9 |

## B. Upload (5 min). Nothing heats or moves

```bash
act upload /tmp/hestia-session-cube.gcode
```
```bash
pr files | grep session
```

Is it on the touchscreen's file list too, with the right name? (Q2) If a plain `.gcode` is refused,
note the message and end the session here.

## C. Start, then stop while heating (10 min)

Hands clear, door closed. **Don't touch the screen.**

```bash
act print start hestia-session-cube.gcode
```

Watch the screen. Does it start alone, or show a question or a tray mapping (Q3, Q6)? If nothing has
happened after 3 min, photograph the screen, cancel there, and end the session. Once the nozzle is
heating:

```bash
act print stop
```

Write down what the screen says, whether both targets (the numbers after `>`) go to 0, where the head
ends up, whether `%` resets, and whether the screen now waits for a tap. **Leave it waiting.** (Q12)

## D. Start, then stop at layer 3 (15 min)

Start as in C. If the screen was waiting for a tap and that blocks the start, note it, tap, and start again:
that's a miss for "no tap". Watch which tray it loads from. At layer 3, stop as in C and write down the
same things. This time also: does it pull the filament back, and does the head clear the part?

Wait until the bed is under 40 degC, then take the plastic off and check the plate.

## E. One full print, with two pauses (30 to 45 min)

Start as in C. Compare the touchscreen with `STAT` on the dashboard at every step (Q4):

| Step | Touchscreen | `STAT` | Code (window 1) | Agree? |
|---|---|---|---|---|
| heating | | | | |
| homing, leveling | | | | |
| just before the first layer | | | | |
| printing | | | | |
| pausing, paused | | | | |
| resuming | | | | |
| last layer | | | | |
| finished | | | | |

1. At about 30 %: `act print pause`. Wait **10 min** without touching it. Do the heater targets stay up?
   (Q8. Ten minutes shows whether it cools at once, not whether it would after an hour.)
2. `act print resume`. How long until it prints again? Look at that layer on the finished part.
3. At about 60 %, pause and resume once **from the touchscreen**, a minute apart. Same codes?
4. Let it finish. Note the time, then when the message reaches #alerts and whether its picture shows the
   part.

**Leave the finished screen as it is.** Let the bed cool under 40 degC, take the cube off, and measure it
(20 mm each way).

## F. Start again without touching the screen (10 min)

The plate is empty. Start as in C, and stop once the nozzle is heating. Does a finished job left on the
screen block the next start? (Q5)

## G. Switch it off (10 min)

Clean up first, while it's on. Only the session's own file:

```bash
act delete hestia-session-cube.gcode
```
```bash
pr files | diff files-before.txt -
```

No difference means only that file came and went. Stop the recorder (Ctrl-C). Wait until the nozzle is **under
50 degC**, then `note power off` and switch the printer off. On the dashboard, how long until its readings
stop being shown as live? Switch it on: do they come back alone, and after how long? (P15)

This doesn't show that a printer lost **mid-print** isn't reported as a finished print: with no job
running, there is nothing to report as ended.

## Results, 2026-12-28

Run by Aman at the printer, 21:34 to 23:14 UTC, firmware 02.01.01.13 (as read
2026-12-06). Claude read the recordings.

| Limit | Result | |
|---|---|---|
| **Start**, no tap | 4 of 4 | pass |
| **T_START**, slowest at most 40 s | 1.6 s, 1.5 s, under 0.1 s, under 0.1 s (E and F are timed from the moment of sending; C and D include starting the program, about 1.5 s) | pass |
| **Stop**, idle within 50 s, targets at 0 | 3.3 s (heating), 10.3 s (layer 3), 10.9 s (layer 4) | pass, 3 of 3 |
| **State words** agree at every step of E | compared on the touchscreen only while paused, where they agree. Two codes had no word, so `STAT` read `state:2/1066` for up to 27 s at a time | **not met** |
| **Lost printer**, INVALID within 30 s, back without help | 26 s after the last ping reply; valid again 10 s after its first reply, about 35 s after switching on | pass |
| **End message**, within 2 min with a picture | 15 s | pass |

Three passes out of three still allow a true success rate as low as 37 % (95 % one-sided), and four of
four 47 %. The touchscreen and the power switch stay the real way to stop it.

**Changed during the session:**
- **D printed from the wrong tray:** white, tray 4, though the file asks for `T0`. The driver's start
  command names no tray, so the printer chose. It was PLA+ too, so nothing was at risk.
- **E and F** therefore used a start command that names the tray, after checking that the printer was
  idle and the tray loaded with the right filament. E asked for tray 1 and got it. That alone proved little,
  because others report that the printer falls back to tray 1 on a request it can't use, so F asked for
  tray 2, and got it: the part came out in tray 2's green and orange silk (Aman). The printer knows one
  color per tray, so it calls that spool orange.
- **F ran to layer 4** before the stop, not just to heating, to see which tray it loaded.

**What the printer does:**

| | Seen |
|---|---|
| Codes in a job | `2/0`, 1405, (1066, 2901, 2801, 2802, 1045 in turns), 2075. First layer about 7 min after the start |
| Upload | `11/3000`, `11/3001` for under 1 s, then the last job's 100 % and layer reset to 0 |
| Pause | 2501, then 2502 after 4 to 6 s. The head lifts 5 mm and parks at the back. Same codes from the touchscreen |
| A long pause | **after 5 min it turns the nozzle's heater off by itself; the bed stays at 60** (10 min seen) |
| Resume | 2401, 2402, 2075. 19 s after a short pause, 69 s after the long one (it reheats) |
| Stop | 2503 for 1 to 9 s while it parks, then 2504 for under 0.1 s, then idle. **`PROG` and `LAYER` go to 0.** The filament stays in the head |
| Finish | 2077 (`complete`) for under 0.1 s, then idle. `PROG` dips to 0 and settles at 100 within 0.1 s. It unloads the filament |
| After any job | the name and task id are cleared, and nothing on the screen blocks the next start |

**Found along the way:**
- The end message said 0 % for a print stopped at 18 %, because it reads `PROG` after the stop.
- On the dashboard, a lost printer's readings are grey but `STAT` still reads "idle" and the light's switch
  still looks on. Aman had to ask whether it was grey.
- `PROG` jumps from 0 to 12 % at the first layer: the slicer counts the warm-up. On a short print, the
  10 % picture comes before the first-layer one.

**Not measured:** the cube, a picture's delay behind real life, and the slicer's device tab.

**Fixed since, 2026-12-28, and deployed** (starting and stopping the real printer came later that day, switched off): the words (1066 and `2/0` are "preparing", 2402
"resuming", 11 "uploading"), the end message, the dashboard's lost printer, and the tray named in a start.
The limit on state words stays not met: nobody has compared the screen at the other steps.

## Afterwards

Tell the others that the printer is free. The files in `~/printer-session` (the recording, the notes, the
tray lists, the ping log and the start command that names a tray) stay on the server: only the results go
in the repo.

| Result | What it changes |
|---|---|
| Q2, Q3, Q5, Q6 | whether Hestia can start a print at all, or only upload one for a person to start |
| T_START | `START_TIMEOUT_S` in `gateway/prints.py`. If a start took over 40 s, how the bot waits has to change before Hestia starts anything |
| Q12 | `STOP_TIMEOUT_S`, `SIM_STOP` in `ioc/printer_ioc.py`, and what `how_it_ended()` in `alarms/print_jobs.py` can rely on |
| Q4 | `_JOB_PHASE` in `ioc/printer_ioc.py`, including 3000 and 1066 |
| Q6 | the filament check before a start (P2) |
| Q8 | whether a long pause needs an alarm |

**Not covered:** losing the printer mid-print (cutting the power to a hot printer isn't worth it), a real
filament runout, a multi-color job, a pause longer than 10 min, a print with nobody home, and Hestia's own
start and Stop on the real printer. Those last two come after the review gate.
