# Self-description data (SDD) + factory acceptance test (FAT)

> **Status: draft, design not yet decided.** The need and the acceptance check (§01) are Aman's to
> write; the rest is the evidence and the options they decide between. Grading: **tier 1** to write
> this doc; **tier 2** to build it, because the registry becomes the interface every contributor's
> IOC is built against and it changes how the deployed services are configured.
>
> Borrowed from ITER's *Plant Control Design Handbook* (PCDH, ITR-23-009, 2023): §4.4.6
> Self-Description Data and §4.2.1 Mini-CODAC. Siblings: `NAMING.md` (the PV namespace this would
> generate), the server's as-built notes (private; the state it would describe), `ITER-PCDH.md` (the other
> borrowings).

---

## 00 · What ITER does, and why

Every ITER plant system ships a **Self-Description Data** record: one static, machine-readable
description of the system (PCDH p. 35, [R120]). It lists:

- the system's identity, its commands, alarms and setpoints;
- its raw signals, processed signals and data streams;
- its state machine and the definitions its operator screens need;
- its constants and its default ("factory") settings for start-up.

The central control system's configuration is **generated from it**, not typed in again by hand.
SDD holds only what does not change during operation; run-time parameters live elsewhere.

The rule behind it is [R121] (p. 35): *no hidden knowledge*. Whatever it takes to configure a
system from scratch must be in the SDD, the software, or at least the documentation. Its twin is
[R3] (p. 15): *no hidden data*. Every acquired value reaches the central system with a timestamp,
and nothing is kept only locally.

**How ITER's tools use it** (*CODAC Core System Overview*, §5.2, pp. 13–14). Each variable in the SDD
carries its own **alarm attributes and archiving attributes**, plus its tier (conventional,
interlock or safety). The record also maps the system's own state machine onto the Common
Operating States. Four tools work on the SDD:

- an **Editor** to fill it in;
- a **Translator** that generates the configuration for each target (the EPICS side and the PLC side);
- a **Sync** tool for XML import and export;
- a **Parser** that reads hand-edited EPICS files and **retrofits the changes back into the SDD**.

So ITER generates its configuration from the SDD, but keeps a path back for files edited by hand.
CODAC also generates **a plain table display for every function** from it, before anyone draws a
custom screen (§6.3, p. 18).

**The FAT half.** Before a plant system is installed at ITER, it must pass a **factory
acceptance test** against **Mini-CODAC**, a stand-in for the central control system (PCDH §4.2.1, p. 27,
[R52], [R55]; CODAC Overview §6.1, p. 17). Mini-CODAC is a local copy of the central services:
operator screens, alarm handling, archiving, e-logbook. Hestia already has this stand-in: every
IOC's `--sim` mode.

## 01 · Need and acceptance check — **Aman drafts these**

> **TODO(Aman) — the need.** One sentence: who needs what, and why. Say it in terms of the problem,
> not the solution ("a registry" is a solution).
>
> **TODO(Aman) — the acceptance check.** How you'll know it's done and right, with a number where
> there is one. It decides which FAT checks in §04 are in scope.

## 02 · Evidence: where device knowledge lives today (2026-12-04, repo copy)

One device's description is spread over seven places, each hand-maintained:

| Where | What it knows | Kept in step by |
|---|---|---|
| `ioc/puck_ioc.py` `PUCKS`, `SENSOR_MAP` | which areas have pucks, which sensors | hand |
| `ioc/switch_ioc.py` `SWITCHES` | which loads sit in which area | hand |
| `ioc/printer_ioc.py`, `ioc/tv_ioc.py` `AREA`/`INDEX` | one device each | hand |
| `bridge/ca2influx.py` `PVS` | what gets archived | hand (a `TODO: generate` sits on it) |
| `alarms/alarms.yaml` (gitignored) | alarm limits, severities, messages | hand, on the Obelisk |
| `firmware/puck/*.yaml` `offset:` filters | calibration | hand, per flash |
| `deploy/grafana/hestia.json`, `docs/NAMING.md` | panels, the name table | hand |

**Measured gap (repo copy).** The four IOCs' `--list-pvs` serve **67** PVs, but `ca2influx` archives **21**.
Some of the 46 are left out on purpose: string PVs, and `:VAL` commands, whose history lives in their
`:RBV` readbacks. But these numeric state PVs have **no history** at all:

- every switch `:RBV` (when did the light go on?);
- the TV `:RBV`s (`PWR`, `VOL`, `MUTE`);
- `HES:LR:PRINT1:FIL`, which an alarm rule watches.

That is [R3]'s "no hidden data", broken by drift between lists, not by a decision. The live
Obelisk copy may differ from the repo copy; check it before relying on this count.

## 03 · Options (decide after §01)

| | Source of truth | Cost | Risk |
|---|---|---|---|
| **A. Registry generates** | `hestia.sdd.yaml`; IOCs, bridge, alarms, NAMING table are built from it | rewrite every IOC's device table | biggest change to deployed services at once |
| **B. Registry is checked** | `hestia.sdd.yaml` is written by hand; the FAT fails if any IOC's `--list-pvs`, the bridge list or the alarm rules disagree with it | one YAML + one test file; no IOC changes | two copies stay, but drift becomes a red test instead of a silent gap |
| **C. Introspect only** | no registry; the bridge archives whatever `--list-pvs` reports | smallest | nowhere to put units, limits, calibration or intent; the "no hidden knowledge" half is not met |

Leaning (Claude): **B first, then move IOCs to A one at a time.** B finds every existing drift
without touching a running service, and each IOC can move to "generated" later inside its own PR.
ITER's end state is A with a way back: the Translator generates configuration, and the Parser
retrofits hand edits. Every IOC already has `--list-pvs`, which works as Hestia's Parser.

A registry also gives a cheap first screen, as CODAC does: a generated table display (in `web/pvdash`
or Phoebus) listing every PV of a device, before anyone designs a custom one.

## 04 · Candidate FAT checks (the acceptance check picks which)

Each one turns a gotcha in `CLAUDE.md` or a PCDH rule into a test that runs against `--sim`:

- every PV name is uppercase and matches `HES:<AREA>:<DEVICE><n>:<SIGNAL>` (`NAMING.md`; CA is case-sensitive);
- every `:VAL` has a matching `:RBV` (actuator convention);
- every readback that can go stale has its own `alarm_group` (the shared-alarm gotcha);
- every IOC serves a `:STAT` (and later a common `:COS` state, see `ITER-PCDH.md`);
- every numeric PV in the registry is archived, or is marked `archive: false` with a reason ([R3]);
- every alarm rule points at a PV that exists ([R121]: no rule for a PV nobody serves);
- units and precision in the registry match what the IOC serves ([R71]-style metadata).

## 05 · References

- ITER Organization, *Plant Control Design Handbook*, ITR-23-009 (A. Wallander), 2023-09-08:
  §2.3 [R3] p. 15; §4.2.1 Mini-CODAC pp. 26–27; §4.4.6 SDD p. 35.
  <https://www.iter.org/sites/default/files/media/2024-04/itr-23-009-plant-control-design-handbook.pdf>
- ITER Organization, *CODAC Core System Overview*, IDM 34SDZ5 v7.5 (R. Lange), approved 2026-03-13,
  a PCDH satellite document [SD20]: §5.2 SDD pp. 13–14; §6.1 Mini-CODAC p. 17; §6.3 generated
  displays p. 18. Printed page = PDF page − 5.
  <https://www.iter.org/sites/default/files/media/2026-03/codac_core_system_overview_34sdz5_v7_5.pdf>
- The PCDH's dedicated SDD satellite document ([SD4]) is in ITER's internal document system (IDM)
  and not public.
