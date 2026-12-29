# Off-the-shelf devices and scenes: one place to control the house, and to choreograph it

**Tier 2:** it sends commands to a mains dimmer and a motor in someone's room, it runs them on a
schedule with nobody watching, and it adds PV kinds and a gateway endpoint (`/scene`) that every
front-end will build against. **Addendum to** [`write-gateway.md`](write-gateway.md).
**Reviewer (gate before the devices and the Obelisk):** Aman.
**Status:** drafted by Claude 2026-12-05. Need written by Aman; acceptance check drafted by Claude
and approved by Aman 2026-12-05. The rest is not yet reviewed. Values marked **TBD (Sn)** come
from the bring-up session in §7.

## 1. Need and ConOps

**Need (written by Aman).** A person in the house needs to quickly control smart appliances from one streamlined place, with
easy porting to other services (phone, MCP or something else) for more control, and one place to
schedule coordinated changes, or scenes.

**Today.** The globe lights (a Kasa KP405 plug-in dimmer) and the tower fan (an OmniBreeze DC2313R,
Tuya / Smart Life) each have their own vendor app and cloud. Hestia can't see or command either.
Nothing in Hestia can do two things at once on purpose ("lights off in the living room and Netflix
on the TV") or do anything at a set time.

**The devices.**
| Device | PVs | Protocol | Notes |
|---|---|---|---|
| Globe lights, 25 × G40 LED, 120 V AC, sold as dimmable (Brightown GYPC-O50LAU) on a **Kasa KP405** | `HES:RMB:GLOBE1:*` | Kasa local (python-kasa) | KP405: 150 W LED max, leading-edge (TRIAC) phase cut. The string is a few watts. |
| **OmniBreeze DC2313R** tower fan, Smart Life revision | `HES:RMB:FAN1:*` | Tuya local (tinytuya), local key fetched once | Tuya's own model of this unit (product "Tower Fan-5M-F", fetched 2026-12-06): 1 power, 3 speed **1–5**, 5 oscillation, 13 beep, 15 display, 21 temperature °F (32–99), 22 timer **`cancel`, `1h`…`6h`**. **No DP 2 (mode)** in that model, but this unit reports it locally (`'0'` = normal, checked in S1), as tuya-local maps it |

**Normal.** Room B's occupant says "bedtime" from a phone, Discord or Claude: the globes go to 20 %, the fan to
speed 2 with oscillation on, and each front-end shows which steps the devices confirmed. At 23:30 on
weeknights the scheduler runs the same scene. Anyone who can use the living room runs "movie": the
LR light off, the TV on, Netflix up.

**Off-normal.**
| Situation | What should happen |
|---|---|
| A device in a scene is offline | The other steps still run; the answer names the step that failed (`partial`) |
| The scene touches a room the person can't use | The whole scene is refused before any step runs |
| The Obelisk is down at a scheduled time | The run is skipped when it comes back, not run late (a fan turning on at 04:00 is worse than a missed scene) |
| Someone presses the fan's button or uses Smart Life | The RBV shows it at the next poll (A3) |
| Hestia is down entirely | Both devices work from their own buttons and apps; a fan Hestia turned on still turns itself off on its own timer |
| The LAN works but the internet is down | Control still works: both drivers are local |

## 2. Requirements

| ID | The system shall… | Rationale | Verification | Source |
|---|---|---|---|---|
| D1 | accept every light and fan control (light on/off and brightness; fan power, speed, oscillation, mode, timer) through the gateway's `POST /write` | one place | Test (`gateway/tests`) | A1 |
| D2 | hold no vendor library in any front-end | porting a front-end needs no device code | Inspection, as a test | A1, A4 |
| D3 | confirm a light or fan write by the device's readback within 2 s, 20 of 20 per device | "quickly" | Test on the sims; Demo on the devices (S3) | A2 |
| D4 | show a change made outside Hestia in the RBV within 10 s, 5 of 5 per device | the one place must tell the truth | Demo (S4) | A3 |
| D5 | make a new device of an existing kind appear in every front-end with no front-end change | porting, device side | Inspection of this PR's diff | A4 |
| D6 | run a named scene from one call, confirming every step within 5 s for a scene without waits, and name any step that failed | scenes | Test (`test_scenes.py`) | A5 |
| D7 | refuse a scene before any step runs if the person may not write every step | a scene can't widen anyone's access | Test | A5, A7 |
| D8 | run a scheduled scene within ±60 s of its time, every scheduled day, logged under the scheduler and the person it runs for; skip a run more than 5 min late | schedules | Test (fake clock); Demo over a week | A5 |
| D9 | set the fan's own off timer on every remote "on" when no timer is set, and never let a remote write cancel it | a safe state that doesn't depend on Hestia | Test (sim); Demo (S5) | A6 |
| D10 | keep each device usable from its own buttons and vendor app with Hestia stopped | Hestia must not be a single point of failure | Demo (S5) | A6 |
| D11 | limit RMB devices to people whose policy lists RMB; keep device keys and the real scenes file out of git | privacy | Test; Inspection (`git grep`) | A7 |
| D12 | map brightness 1–100 onto the light's calibrated range (no flicker at 1, no wasted travel at 100) | the sweep | Demo (S2) | Aman, 2026-12-05 |

## 3. Alternatives

**Where scenes run.** Weights fixed before scoring: one place (0.35), access can't be widened (0.30),
simplicity (0.20), works without the gateway (0.15).

| Option | One place | Access | Simple | Without gateway | Score |
|---|---|---|---|---|---|
| **A. The gateway runs scenes** (`GET /scenes`, `POST /scene`); each step is an ordinary write as the person who asked | 5 | 5 | 4 | 1 | **4.2** |
| B. Each front-end runs scenes itself through `gateway_client` | 2 | 5 | 3 | 1 | 2.95 |
| C. Home Assistant (or similar) owns scenes and talks to the devices directly | 3 | 1 | 2 | 4 | 2.35 |

**Decision: A.** Every front-end gets every scene with no code of its own (D2, D5), and each step goes
through the same policy, pacing, readback and log as any write. C bypasses the gateway, which is
exactly what `write-gateway.md` exists to stop. **Sensitivity:** making "without the gateway" the
top weight (0.35, with one place at 0.15) still leaves A ahead (3.4 to 2.75 and 2.55). **What would
change it:** scenes needed during a long Obelisk outage. Then only an option that reaches the devices
without the gateway helps, and that means front-ends holding device access, which D2 forbids. That
trade would need its own review.

**Schedules** are a separate small front-end (`scenes/scheduler.py`), not a thread in the gateway:
the gateway stays a policy point that only answers requests, and the scheduler can be stopped
without touching control. It authenticates as front-end `sched` and names the person a schedule
runs for; the gateway checks that person's access like any other.

**Fan route.** Tuya local (tinytuya), not replacing the Wi-Fi module with an ESP32: no opening a
mains appliance, Smart Life keeps working (D10), and the DP map is already known. It costs one
cloud call, once, to fetch the local key, and the key changes if the fan is re-paired.

## 4. Hazards and failure modes

**Top-down.** (1) A fan left running unattended for days: motor wear, and a fire risk that is small
but not zero. (2) A mains dimmer driving a load it shouldn't: overheating. (3) A schedule revealing
when someone sleeps or is away (privacy). (4) A scene widening someone's access to a room.

| Part | Failure mode | Effect | Detection | Sev | Mitigation |
|---|---|---|---|---|---|
| Scheduler | runs late after a reboot | fan on at 04:00 | log | M | skip runs > 5 min late (D8) |
| Scheduler / gateway | dies with the fan on | fan runs on | RBV, health | M | fan's own MCU timer set on every "on" (D9): **not software on the Obelisk** |
| Fan IOC | Tuya key changes after re-pairing | fan unreachable | STAT `offline`, INVALID severity | L | re-fetch the key; buttons still work |
| Fan IOC | the fan locks up after too many handshakes: it takes a connection and hangs up at once (found 2026-12-29) | fan can't be read or commanded, **including off**, for days | STAT `offline`, INVALID severity; the IOC logs the reason | M | one connection kept open; 30 s to 5 min between tries when refused; the fan's own timer still turns it off (D9), and an "on" whose timer failed is retried; unplug the fan to clear it |
| Light | flicker or buzz at low level | annoying, a stressed driver | Demo (S2) | L | brightness floor from the sweep (D12) |
| KP405 | load beyond 150 W LED | overheating | Inspection | H | label check: one string, a few watts. Don't chain past the rating |
| Scene | partly applied | wrong state, silently | per-step verdicts | L | `partial` names the failed steps (D6) |
| Scenes file | edited badly | scenes refused | `GET /scenes` error | L | validated on load; a bad file refuses scenes, never other writes |
| Policy | scene used to reach a room | privacy | Test | H | all steps checked before any runs (D7) |

**Safe state.** Fan off; lights as they were. The fan's own timer is the protection that must not
rely on Hestia's software (ITER PCDH's rule for protection functions; see `docs/ITER-PCDH.md`).
Gateway writes to `FAN<n>:TMR:VAL` accept 1–12 h only; cancelling the timer takes the fan's own
button.

**Privacy.** Schedules show routines, so the real `scenes/scenes.yaml` is gitignored and only
`scenes.example.yaml` is committed. Scenes that touch a room are visible only to people who can see
that room.

## 5. Interfaces

| Boundary | Protocol | Limits | Who may change it |
|---|---|---|---|
| Light PVs `HES:<A>:{GLOBE,LAMP}<n>:` | CA: `PWR:VAL/RBV` (0/1), `BRT:VAL/RBV` (1–100 %, on the calibrated range), `LVL` (the dimmer's own level), `STAT`, `DRV` | BRT 1–100 integer; BRT doesn't switch the light on | PR, Aman reviews (`NAMING.md`) |
| Fan PVs `HES:<A>:FAN<n>:` | CA: `PWR`, `SPD` (1–`SPD:MAX`), `OSC` (0/1), `MODE` (`normal`/`natural`/`sleep`/`auto`, brand-neutral; the Tuya driver maps them to `'0'`–`'3'`), `TMR` (hours; RBV 0 = none) as `:VAL/:RBV`; `TEMP` (°C); `SPD:MAX`, `STAT`, `DRV` | SPD within the driver's max; TMR:VAL 1–12 | same |
| Gateway `GET /scenes`, `POST /scene {name}` | HTTP JSON | answer: `ok`/`partial`/`failed`/`refused` + per-step write answers | same |
| Front-end `sched` | `Authorization: Bearer $HESTIA_GW_SECRET_SCHED`; `X-Hestia-User: <policy person name>` | the person must exist in the policy | same |
| `scenes/scenes.yaml` | YAML: `scenes: {name: {steps: [...]}}`, `schedules: [...]` | steps are writable PVs with values the gateway would accept | Aman (private file) |
| Kasa KP405 | python-kasa, LAN | local only | TP-Link firmware |
| OmniBreeze fan | Tuya local 3.4, port 6668, AES with the local key | key is a secret (`.env`) | Tuya firmware |

## 6. Verification

| Req | Step | Expected | Evidence |
|---|---|---|---|
| D1, D7, D11 | gateway policy tests with the new kinds | allowed/refused per the table | `test_policy.py`, `test_scenes.py` |
| D2 | the front-end inspection test, extended to `kasa` and `tinytuya` | no match | `test_frontends.py` |
| D3 | live gateway against the sim IOCs, then on the devices | `confirmed` ≤ 2 s | `test_devices.py`; S3 log |
| D4 | press the button, use the app | RBV changes ≤ 10 s | S4 notes |
| D5 | diff review | no front-end file changed for the new devices | this PR |
| D6, D8 | scene runner and scheduler tests (fake gateway, fake clock) | per-step verdicts; schedule fires once, skips late | `test_scenes.py` |
| D9 | sim: power on with timer `cancel` | TMR:RBV becomes the default | `test_devices.py`; S5 |
| D10 | stop the IOCs, use buttons and apps | devices respond | S5 notes |
| D12 | the sweep (`tools/light_sweep.py`) | floor and ceiling recorded | S2 notes, `.env` |

## 7. Review gate and bring-up session

**Before the devices or the Obelisk:** Aman reviews this document and the PR. Claude's review isn't
sign-off.

**Bring-up session (S1–S5), on the Mango LAN, after review:**
- **S1** Reserve both devices' IPs on the router. Fetch the fan's local key (`python -m tinytuya
  wizard`, one-time Tuya IoT login) into `.env`. `--probe` each device. **Fan done 2026-12-06:**
  key fetched, the model confirmed (5-speed, timer 1–6 h), and a read-only status through
  `TuyaFan` over protocol 3.4 returned every DP the driver maps, **DP 2 (mode) included**.
  Bring-up finding: at first the fan joined Wi-Fi but was unreachable (the app showed "Wi-Fi
  offline", no answer to ping or 6668, although its own broadcasts said it was activated).
  Setting the IoT SSID's 2.4 GHz channel width from 20/40 MHz to **20 MHz** fixed it at once.
  Keep that setting. DP 22 reads the hours set (`'6h'`) while the timer runs, not `cancel`, so D9
  is checkable by readback. **KP405 probed 2026-12-06:** reachable over the legacy local protocol
  with no TP-Link login.
- **S2** The brightness sweep: floor (lowest level with no flicker or buzz) and ceiling (where
  brightness stops visibly rising). **Done 2026-12-06** (`tools/light_sweep.py`): **floor 1,
  ceiling 100**, steady at every level going up and coming down, and visibly brighter at every
  step to 100. So the spec needs no `#lo-hi` (the default is 1-100), and D12's mapping reduces to
  the perceptual curve in `curve.py`.
- **S3** 20 writes per device through the gateway, timed (D3), with `tools/bringup_writes.py` (the
  device's real IOC on loopback behind a throwaway gateway; nothing on the Obelisk). **Fan done
  2026-12-06:** 20/20 confirmed, median 1.16 s, max 1.23 s. The first run found a bug: a write
  arriving while the IOC set the auto-off timer failed (`Invalid JSON Response`), because a Tuya
  device serves one LAN connection at a time and the driver let two threads in. Fixed in
  `TuyaFan` (one lock around every call, one retry on a failed write); the tool now checks that
  case on every run, and it passed. **Light done 2026-12-06:** 20/20 confirmed, median 0.53 s,
  max 0.56 s. The perceptual curve (`curve.py`, D12) is still the linear placeholder; a measured
  curve from `HES:RMB:LUX1:LUX` against level is planned for winter break.
- **S4** 5 outside changes per device (D4). **TBD (S4):** is the 5 s poll enough, or does the fan need
  its status push? The poll now asks over one open connection (2026-12-29), so polling costs no
  handshakes.
- **S5** Fan on remotely, check the timer is set; stop Hestia, use the buttons (D9, D10). **First
  half done 2026-12-06:** a remote on set the fan's own timer, `TMR:RBV` = 6 h, and a remote cancel
  was refused. Still to do: the buttons and app with Hestia stopped (D10).

**Not in this PR.** ~~The web dashboard has no scene button yet~~: added 2026-12-29 (`GET /api/scenes`,
`POST /api/scene`, both passed to the gateway); `deploy/` has no services for the two IOCs or the scheduler (Aman deploys).

**Amended 2026-12-29: one connection to the fan.** The driver opened a new connection for every call,
about 17,000 a day, and over 23 days the fan was offline about three quarters of the time in seven
stretches. It still answered ping, but hung up on every connection. That matches a known lockup of
Tuya 3.4 devices ([tinytuya issue 581](https://github.com/jasonacox/tinytuya/issues/581)). *Alternative:*
polling once a minute is a smaller change, but that thread has devices locking up when polled every
2 minutes. **Acceptance:** (1) an hour of polls and commands is one handshake; (2) a locked fan gets
at most 15 tries an hour, not 720; (3) the log says why, once; (4) it comes back within 5 min of being
unplugged and plugged in; (5) no lost command and no stale reading. All pass against a stand-in fan
(`ioc/tests/test_fan_tuya.py`). **TBD:** a week on the real fan without a lockup.

**Open risks.** (0) This fan's timer tops out at 6 h, so the safe-state timer is 6 h, not the
8 h default (the IOC caps it at the fan's `TMR:MAX`). (1) ~~The fan's DP 22 may read back `cancel` while a timer is running~~: closed in S1, it reads
the hours set. Whether it counts down (5h, 4h…) is unchecked and doesn't affect D9. (2) ~~The
KP405 may need TP-Link credentials~~: closed in S1, it doesn't on its current firmware; the driver
still accepts them from `.env` if an update changes that. (3) A scheduled scene in a shared area (the living room)
runs while other people are using it; for now, only the owner writes `scenes.yaml`.
