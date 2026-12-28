# What Hestia borrows from ITER's Plant Control Design Handbook

> ITER's *Plant Control Design Handbook* (PCDH) is the rulebook every ITER subsystem's control
> system must follow so that hundreds of independently built systems run under one supervisor
> (CODAC). With several contributors each building devices, Hestia has the same problem at
> apartment scale. This doc lists the PCDH rules worth borrowing, where each one lands in Hestia,
> and its status. Rules are quoted by their PCDH ID ([R3], [G4]); pages are the PCDH's printed
> page numbers.
>
> Siblings: `SDD.md` (borrowing 1, written up in full), `ARCHITECTURE.md`, `NAMING.md`,
> `FUSION-CONTROLS-ROADMAP.md`. Sources are listed in §08 as references, not copied into the repo.

---

## 00 · The borrowings at a glance

| # | PCDH idea | Rules | Hestia change | Status |
|---|---|---|---|---|
| 1 | Self-description data + factory acceptance test | [R3] [R12] [R121] [R52] [R55], pp. 15, 27, 35 | one device registry; a test every IOC passes in `--sim` before deploy | design in `SDD.md` |
| 2 | Common operating states; alarms qualified by state | [R83] [R122], pp. 31, 35–36 | a `:COS` enum on every IOC; an apartment-wide `HES:APT:GOS` | proposed |
| 3 | Safe without the central system; absolute limits; time-outs | [R15] [R77], pp. 15, 30 | firmware watchdog on every actuator; IOC-independent limits | **partly built:** the write gateway paces servo moves, checks readback and times out (central, software). The firmware-side limit on each plate (gateway design R15) is still open, **needed before the first closed loop** |
| 4 | Three tiers: control / interlock / safety | §2.2 p. 13; [R269] p. 57 | Hestia does control and equipment interlocks, **never** life safety | proposed |
| 5 | Alarm philosophy with measurable targets | [R361]–[R366], pp. 38–39 | alarm table with an action for each alarm; weekly alarm KPIs | proposed |
| 6 | Data quality: timestamp, quality flag, error estimate | [R71] [R73] [G4] [G5], p. 30; §4.4.11 p. 39 | timestamp at the ESP32; uncertainty PVs; calibration as config | proposed |
| 7 | Resource headroom and self-monitoring | [R92] [R93] [R103], pp. 32–33 | host-health PVs; MINOR alarm at 60 % memory | proposed |
| 8 | Central vs local control mode | [R123]–[R125], p. 37 | `:CTRL_MODE = LOCAL` when a switch is flipped by hand | proposed |

## 01 · Self-description data + acceptance test

See `SDD.md`.

## 02 · Common operating states

ITER layers state in three levels (pp. 35–36):

- **Global** (whole site): long-term maintenance, short-term maintenance, test and conditioning, plasma operation.
- **Common** (one shared list every system implements, [R122] p. 36), in groups: Shutdown (Absent,
  Off, Safe) / Not Ready (Not Ready, Local, Fault) / Ready / Starting (Initializing, Initialized,
  Aborting) / Running (Executing) / Post-Checks.
- **Plant-specific**: each system's own state machine, mapped onto the common states.

CODAC adds the common-state variables to every plant system automatically and maps them onto the
system's own (*CODAC Core System Overview* §7.7, p. 24).

**Hestia today:** each IOC serves a free-form `:STAT` string (puck, printer and TV each invent
their own), so nothing can read them all the same way.

**Borrow:**
- a `:COS` enum on every IOC, with the same values everywhere; `:STAT` stays as the human-readable detail;
- `HES:APT:GOS` for the apartment-wide mode (away, maintenance, normal, quiet hours).

[R83] then says alarms are raised *according to* the operating state: in maintenance or away
mode, the alarms that don't matter stay quiet without anyone muting them by hand.

## 03 · Safe without the central system

- **[R77]:** a plant system must keep itself safe on its own if it loses the central system or the network.
- **[R15]:** built-in absolute-limit protection, in hardware or software, against errors from
  local *and* central control. Time-critical devices get built-in time-outs.

For Hestia, the IOC and the broker are the central system. If either dies while the humidifier
is commanded ON, the **ESPHome node itself** must turn it off after N minutes without a fresh
command. That watchdog lives in the firmware, not in the IOC. Absolute limits, such as a
heater's maximum on-time, also go on the node, because the node is the one part that is still
running when everything else is down.

## 04 · Three tiers, and where Hestia stops

ITER separates three tiers (§2.2, p. 13):

- **conventional control**;
- **interlocks**, which protect equipment ("investment protection");
- **safety**, which protects people.

Interlocks and safety each run on their own controllers and networks, designed to IEC 61508 and IEC 61511.
[R269] requires occupational safety systems to be independent of conventional ones.

Hestia can honestly run **equipment-protection interlocks** (a print permit that is the AND of
chamber temperature and filament OK). It must **not** claim the safety tier: smoke, CO and gas
detection stay with standalone, listed detectors that work with Hestia unplugged. If Hestia
watches one, it is a monitor, never the protection.

## 05 · Alarm philosophy with numbers

**[R362]** (p. 38) is a list of alarm-design rules, some "must" and some "should". Each alarm *must*
have a defined operator action; its consequence *should* be explicit; appropriate time *should* be
allowed to respond. Each alarm *must* be rationalized before it is installed, and adding, changing
or removing an alarm *must* follow management of change; for Hestia, that means a PR.

**Targets, checkable from the alarm history in InfluxDB:**
- fewer than 100 configured alarms per operator ([R363]);
- fewer than 1 alarm per 10 minutes in steady operation (an objective stated after [R363], not a
  numbered rule);
- fewer than 10 alarms in the first 10 minutes of an upset ([R364]);
- severities split about 80 % MINOR, 20 % MAJOR ([R365]);
- fewer than 10 standing alarms on average ([R366]).

**Borrow:**
- an alarm table (alarm, cause, action, consequence) next to `alarms/alarms.example.yaml`;
- a weekly report checking the targets.

Every rule in `alarms.yaml` should have a row in that table.

## 06 · Data quality at the source

**ITER's rules.**
- [R71]: every value carries an identifier, a timestamp and a quality flag.
- [G4], [G5]: convert raw readings to engineering units, and timestamp them, as close to the process as possible.
- [R73]: calibration factors and conversion formulas are configurable.
- Data sent to the plasma control system also carries a production state (running, stopped,
  outdated) and an error estimate (§4.4.11, p. 39).

**Borrow:**
- **Timestamp on the ESP32 (SNTP)**, not when MQTT delivers the value to the IOC. Check what the puck firmware does today.
- Publish uncertainty as a PV next to each estimate (`:VAR`, as `FUSION-CONTROLS-ROADMAP.md`
  build 1 already plans). The TV IOC's `NOW` PV, which reports only what the TV can prove, is the
  same habit.
- A value that stops updating is marked stale, as an alarm on the PV, not just left at its old reading.
  (Done for the pucks: `Reading` in `ioc/puck_ioc.py`.)
- Calibration (the BME self-heating offset) moves from a hard-coded firmware `offset:` into the
  registry (`SDD.md`).

## 07 · Resource headroom; central vs local control

- **[R103]:** in the I&C's nominal state, CPU and memory stay at or below 60 % and disk at or below 80 %.
  **[R93]:** record CPU, memory and network use as data. **[R92]:** every monitored thing reports
  one of three statuses: fully operational, partly operational, or not operational.
  - Hestia: the write gateway's `/health` already answers in exactly these three statuses, and the
    alarm bot raises one when it isn't fully operational (gateway design R17).
  - Hestia: `HES:SRV:<HOST>:{CPU,MEM,DISK}_PCT` with a MINOR alarm at 60 %. Host memory trouble then shows up as a trend long before it causes an outage.
- **[R123]–[R125]:** central control is the normal mode. While in local control, monitoring continues
  and the state reports itself as local.
  - Hestia: when someone flips a wall switch by hand, the switch-flipper's `:RBV` stops matching `:VAL`. Report that as `:CTRL_MODE = LOCAL`, not as a fault.

## 08 · References

Cite these by document number, version and section. Don't copy the PDFs into this repo:

- this repo is public, and ITER's documents carry their own terms;
- git keeps every binary forever;
- ITER reissues both documents, so a copied PDF goes stale without anyone noticing.

The ITER document number and version say exactly which edition a rule came from.

- ITER Organization, *Plant Control Design Handbook*, ITR-23-009 (A. Wallander), 2023-09-08.
  <https://www.iter.org/sites/default/files/media/2024-04/itr-23-009-plant-control-design-handbook.pdf>
  (landing page: <https://www.iter.org/node/2756>)
- ITER Organization, *CODAC Core System Overview*, IDM 34SDZ5 v7.5 (R. Lange), approved
  2026-03-13; a PCDH satellite document [SD20]. Printed page = PDF page − 5.
  <https://www.iter.org/sites/default/files/media/2026-03/codac_core_system_overview_34sdz5_v7_5.pdf>
  (landing page: <https://www.iter.org/machine/supporting-systems/codac/codac-core-system>)
- **Not public.** The other PCDH satellite documents live in ITER's internal document system
  (IDM): signal and variable naming [SD3], SDD [SD4], HMI guidelines [SD7], alarm philosophy
  [SD8], and the interlock and occupational-safety guidelines. The PCDH summarizes the rules from
  each, and that summary is what this doc cites.
