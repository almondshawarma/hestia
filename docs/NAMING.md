# Hestia PV namespace

> Decide this **before** the first IOC. In EPICS the process-variable name *is* the API — a
> disciplined namespace means the same name means the same thing to a shell script, a Grafana
> panel, a Phoebus screen, and an LLM. This is the "unified meaning" that's the whole point.

## Format

```
HES:<AREA>:<DEVICE><n>:<SIGNAL>
└┬┘ └──┬─┘ └───┬────┘ └──┬───┘
 │     │       │         └─ what is measured / commanded  (TEMP, PWR, VAL, RBV, …)
 │     │       └─────────── device + instance index        (BME1, CURTAIN1, LAMP2, …)
 │     └─────────────────── area / room                     (LR, KI, RMA, …)
 └───────────────────────── facility (fixed)                HES
```

Uppercase, colon-delimited — the EPICS convention. Keep segments short (Channel Access has a
60-char limit and operators read these all day).

## Areas

Shared spaces get plain codes. **Private rooms are keyed by occupant** (a per-person letter),
because that boundary is exactly what the write gateway grants on: a person's `rooms` list names
their `HES:RM<x>:*` (see ACCESS below).

| Code   | Area                         |
|--------|------------------------------|
| `LR`   | Living room                  |
| `KI`   | Kitchen                      |
| `BA`   | Bathroom                     |
| `HALL` | Hallway / entry              |
| `EXT`  | Balcony / outside            |
| `RMA`  | Room A                       |
| `RMB`  | Room B                       |
| `RMC`  | Room C                       |
| `RMD`  | Room D                       |
| `RMx`  | Roommate x's room (one letter per person; extend the table as people join) |
| `SYS`  | Whole-apartment / facility   |

> The letter keys the *occupant*, not a fixed compass direction: it's what the gateway grants on.
> Who lives in which room is kept out of the repo (the server's private policy file and env). Shared devices that merely *sit* in a
> private room still belong to the shared area they serve; a device in a common space uses that
> space's code (the 3D printer is in the living room → `HES:LR:PRINT1:*`, not a room code).

## Devices

| Code       | Device                         | Kind     |
|------------|--------------------------------|----------|
| `BME`      | BME280 environment (T/RH/P)    | sensor   |
| `CO2`      | SCD40/41 CO₂                    | sensor   |
| `PM`       | PMS5003 / SEN5x particulates   | sensor   |
| `LUX`      | ambient light                  | sensor   |
| `MIC`      | sound level                    | sensor   |
| `PRES`     | LD2410 mmWave presence         | sensor   |
| `RAD`      | Geiger / scintillator          | sensor   |
| `PWR`      | power / energy (CT clamp)      | sensor   |
| `LEAK`     | water-leak                     | sensor   |
| `LAMP`     | dimmable mains lamp (Kasa, …)  | actuator |
| `GLOBE`    | string / globe lights (a smart dimmer plug, or PWM) | actuator |
| `SW`       | wall-switch flipper (servo)    | actuator |
| `FAN`      | tower / pedestal fan (a ceiling fan on a wall switch is `SW:FAN`) | actuator |
| `CURTAIN`  | motorized curtain (traverse)   | actuator |
| `BLIND`    | Venetian tilt axis             | actuator |
| `HUMID`    | humidifier (via plug)          | actuator |
| `PURIF`    | air purifier                   | actuator |
| `LCD`      | HD44780 character display      | actuator |
| `PRINT`    | 3D printer (Elegoo SDCP, etc.) | actuator |
| `TV`       | television (Samsung Tizen, …)  | actuator |

## Signals

**Sensors** carry the reading directly:

| Suffix  | Meaning                    | Units |
|---------|----------------------------|-------|
| `TEMP`  | temperature                | °C    |
| `RH`    | relative humidity          | %     |
| `PRES`  | barometric pressure        | hPa   |
| `PPM`   | CO₂                        | ppm   |
| `UGM3`  | PM2.5 / PM10               | µg/m³ |
| `LUX`   | illuminance                | lx    |
| `DBA`   | sound level (A-weighted)   | dBA   |
| `CPM`   | radiation count rate       | cpm   |
| `W`     | power                      | W     |
| `LVL`   | sound level, **relative** (uncalibrated) → becomes `DBA` after SPL calibration | au |

**Actuators** follow the EPICS setpoint/readback convention — *never assume a command took*:

| Suffix   | Meaning                                    | Access |
|----------|--------------------------------------------|--------|
| `VAL`    | commanded setpoint (on/off, %, position)   | write  |
| `RBV`    | **read-back value** — the real state       | read   |
| `BRT`    | brightness 1–100 % on the light's calibrated range (`BRT:VAL`/`BRT:RBV`) | write/read |
| `LVL`    | a dimmer's own level 1–100, before the curve (for calibration) | read |
| `SPD`    | fan speed 1–`SPD:MAX` (`:VAL`/`:RBV`)      | write/read |
| `OSC`    | oscillation, 1 = on (`:VAL`/`:RBV`)        | write/read |
| `MODE`   | fan mode: `normal`/`natural`/`sleep`/`auto` (`:VAL`/`:RBV`) | write/read |
| `TMR`    | a device's own off timer, hours (`:VAL` 1–12; `:RBV` 0 = none) | write/read |
| `MSG`    | free-form text to display (string)         | write  |
| `VOL`    | volume, absolute 0–100 (`VOL:VAL`/`VOL:RBV`) | write/read |
| `STEP`   | signed relative nudge (`VOL:STEP` +3 = three up) | write |
| `MUTE`   | mute, absolute (1 = muted; `:VAL`/`:RBV`)  | write/read |
| `SRC`    | input source (`HDMI1`…/`TV`/`HOME`; `:VAL`/`:RBV`) | write/read |
| `APP`    | app by display name (`:VAL` launch, `:RBV` app in front) | write/read |
| `KEY`    | remote key: brand-neutral (`home`, `back`, `up`, …) or raw vendor code | write |
| `NOW`    | what a screen is showing (`off`/`home`/`app:<name>`/…) | read |
| `DRV`    | driver id serving this device (e.g. `samsung-tizen <model>`) | read |
| `CAPS`   | driver capabilities and readback quality      | read   |
| `APPS`   | apps `APP:VAL` can launch on this device      | read   |
| `MOVN`   | moving flag                                | read   |
| `HOMED`  | axis has been homed                        | read   |
| `ALM`    | alarm active                               | read   |
| `STAT`   | status string; a device class may fix its words (the printer: `STATES` in `ioc/printer_ioc.py`) | read |
| `SUBSTAT`| the raw vendor state code `STAT` is derived from | read |
| `JOB`    | the job a device is running, full name (a long string, not cut at 40) | read |
| `TASKID` | the device's own id for the current job (new per start) | read |
| `TRAY<n>`| one filament tray, numbered as on the printer's screen: `:STAT` (`empty`/`loaded`/`in use`), `:MAT` (the name set by hand), `:COLOR` (`#RRGGBB`) | read |
| `TRAY:ACT` | the tray whose filament is in the head, 0 = none, or not known (after a power cut) | read |

### Switch flippers (`SW`)

A servo wall-switch flipper is named by the **load it controls**: `HES:<AREA>:SW:<LOAD>:{VAL,RBV}`,
where `<LOAD>` is the light/fan itself — `LIGHT`, `FAN`, `STOVE`, `ENTRY`, or `AB` (the light between
bedrooms A & B). One physical plate (one ESP32) carries **two gangs, each independent**: the `<AREA>`
follows the *load*, not where the plate is mounted. So a plate on a living-room wall can flip the LR
ceiling light on one gang (`HES:LR:SW:LIGHT`) and a between-bedroom light on the other
(`HES:LR:SW:AB`) — group each load under whichever area the operator thinks of it as. `:VAL` commands
on/off; `:RBV` is the servo's echoed state (open-loop — trust it only as far as "the flipper reported
it moved"). Firmware is one reusable ESPHome package (`firmware/switch-flipper/flipper-node.yaml`) plus
a thin file per plate; `ioc/switch_ioc.py` serves the PVs (a `SWITCHES` map of area → loads).

## Examples

```
HES:LR:BME1:TEMP        living-room temperature
HES:RMB:CO2:PPM         CO₂ in room B
HES:RMB:GLOBE1:BRT:VAL  room B's globe lights, brightness setpoint 1–100 %
HES:RMB:FAN1:SPD:RBV    room B's tower fan, the speed it reports
HES:RMB:CURTAIN1:VAL    curtain setpoint 0–100 %  (write)
HES:RMB:CURTAIN1:RBV    curtain actual position   (read — trust this one)
HES:RMB:SW:FAN:VAL      room B's fan flipper / :RBV echoes the servo's state
HES:LR:SW:AB:VAL        living-room plate flipping the light between bedrooms A & B
HES:KI:SW:STOVE:VAL     kitchen light by the stove
HES:LR:LCD1:MSG         flash text on the living-room puck's LCD  (write — string)
HES:LR:LCD1:STAT        what that LCD reports it is showing        (read  — trust this one)
HES:LR:PRINT1:LAYER     layer being printed: 0 before the first, 1 during it, 2 once it's done  (read)
HES:LR:PRINT1:PROG      3D-print job progress % (printer is in the living room)  (read)
HES:LR:PRINT1:STAT      idle | preparing | heating | leveling | printing | paused | …  (read)
HES:LR:PRINT1:TRAY1:MAT what tray 1 was set up as, e.g. PLA+ / :COLOR / :STAT  (read)
HES:LR:PRINT1:TRAY:ACT  the tray in the head, 1-4, 0 = none        (read)
HES:LR:PRINT1:NOZ:VAL   nozzle setpoint / :RBV measured / :TGT active target  (write/read/read)
HES:LR:PRINT1:LIGHT:VAL chamber light 0/1 / :RBV what the printer reports  (write/read)
HES:LR:PRINT1:CMD:VAL   job control: pause | resume | stop         (write)
HES:LR:PRINT1:START:VAL approved job id to print / :RBV last one sent / :MSG why not  (gateway only; sim for now)
HES:LR:PRINT1:STOP:VAL  TASKID of the print to stop / :RBV last one sent / :MSG why not  (gateway only; sim for now)
HES:BA:LEAK1:ALM        bathroom leak alarm
HES:EXT:RAD1:CPM        balcony background radiation
HES:SYS:PWR:W           whole-apartment power draw
```

## MQTT ↔ PV mapping

The field bus mirrors the namespace so the IOC's job is a mechanical rename:

```
MQTT:  hestia/<area>/<device><n>/sensor/<signal>/state     (ESPHome default)
PV:    HES:<AREA>:<DEVICE><n>:<SIGNAL>
```

e.g. `hestia/LR/bme1/sensor/temp/state`  →  `HES:LR:BME1:TEMP`.

## ACCESS (the write gateway)

Because private rooms are prefixed `HES:RM<x>:`, access control is one area rule per person. The
**write gateway** (`gateway/access.py`, design in `docs/design/write-gateway.md`) decides every
read and write, for every front-end (web, Discord, MCP):

- **kind first:** only some kinds of PV are writable at all (switch setpoints, the TV's everyday
  controls, LCD messages, dimmable lights, fans, the printer's own light). Sensors and the rest of the printer stay read-only for everyone until a device class
  is added to `gateway/access.py` on purpose, by PR.
- **shared areas** (`LR`, `KI`, …): everyone can read them and write the writable kinds.
- **a room** `HES:RMx:*`: the people whose `rooms` list it in the policy's `people:` section, and
  the owner. Nobody else sees it, live or in history.
- **no one but the owner** reaches the *Helios* services: Hestia is a separate, ACL-scoped surface
  (see `ARCHITECTURE.md` → "The roommate boundary").

Front-ends hold no Channel Access client and no permissions of their own; the MCP stays thin and
asks the gateway, like the web and the bot. Channel Access access-security (`.acf`) would be the
EPICS-native layer underneath, but CA has no notion of a web login or a Discord user, so it isn't
where people are authorized here.
