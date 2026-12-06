# Puck carrier v1: one core board for every sensing node

**Tier 1:** low-voltage hardware we own and can unplug in a second, but it will be built in
batches and its readings will feed closed loops and model boundary conditions, so others rely on
it. No mains, no actuators, no PV-namespace change in this document (§12 lists the naming
questions it raises). **Reviewer:** Aman. **Status:** drafted by Claude 2026-12-06 from a design
chat plus a parts check against datasheets (sources at the end). **The need and acceptance check
below are drafted by Claude and not yet reviewed by Aman.** Layout (KiCad) and the case (OpenSCAD)
come after this is reviewed, not before.

Values marked **TBC** were not confirmed from a primary source this session; each one is in §12.

## 1. Need and acceptance check

**Need (drafted by Claude, not yet reviewed by Aman).** Hestia needs replicable room nodes whose
readings are trustworthy enough to drive closed loops and to serve as model boundary conditions,
without hand-wiring each one.

**Acceptance check (drafted by Claude, not yet reviewed by Aman).** Written before the work:

| # | Check | Pass |
|---|---|---|
| A1 | Temperature, assembled in its closed case, after 2 h powered with Wi-Fi on | within ±0.3 °C of a reference thermometer beside it |
| A2 | A seated, still person in front of the radar | detected within 10 s |
| A3 | CO₂ in outdoor air after forced recalibration (FRC) | within ±50 ppm of ~420 ppm |
| A4 | Five boards assembled and flashed | no bodge wires, all five pass A1–A3 |

**Claude's review of the draft** (for Aman to accept, rewrite or reject):
- A1 says "sealed" in the chat draft; the case is vented by design (§9), so "closed case" is
  what can be tested. The ±0.3 °C limit is tight next to the SHT45's own spec (±0.1 °C typ., the
  max is a curve in the datasheet) plus the reference's error: name the reference and its
  accuracy, or the check can't fail honestly.
- A2 has no false-alarm side. A radar that says "present" all the time passes it. Add: no
  presence reported for 30 min in an empty room with the HVAC fan running.
- A3 tests only the bottom of the range. The reason for an SCD41 in bedrooms is closed-door nights
  at 1000–3000 ppm, so add a cross-check there (two units side by side, or against the SEN66).
- Missing: power. The worst case is a Wi-Fi transmit burst and an SCD4x measurement at the same
  instant (§6). Add: **A5, no brownout or watchdog reset in 72 h with every sensor fitted** (ESPHome
  reset reason and uptime, logged).
- Missing: the privacy promise is a requirement, not a hope. Add: **A6, no audio leaves the board**:
  the firmware has no audio streaming component configured (inspection of the YAML), and the only
  sound PVs are levels.

## 2. What the board is

A two-layer KiCad carrier that an existing ESP32 devkit plugs into on headers. The devkit keeps
the radio, USB-serial and its own 3.3 V regulator; the carrier adds power entry, a separate sensor
rail, and sockets for the sensors. Firmware needs a new pin map (§7), not a new architecture: it is
still ESPHome → MQTT → `ioc/puck_ioc.py`.

**One core board, three node types**, so a new study is a plug-in, not a respin:

| Node | Fitted | Left off |
|---|---|---|
| Room puck | SHT45, pressure, VEML7700, I2S mic, LD2410C, SCD41 (bedrooms) or SCD40, optional LCD | |
| Air-quality node (1–2 per apartment: kitchen, living room) | room puck + SEN66 | |
| Balcony `EXT` node | SHT45 in a radiation shield on a cable, VEML7700 | LCD, mic, radar |
| HVAC vent probe | DS18B20 on the 1-Wire jack, or an SHT4x on Qwiic (mind §5) | LCD, mic, radar |

Build ladder (`hardware/README.md`): breadboard → protoboard → **this board when replicating** →
printed case. **v2 later:** a bare ESP32-S3-WROOM-1 module on the board (native USB, so just USB-C,
a regulator and EN/BOOT). We never design an antenna or RF path; we use pre-certified modules.

## 3. Alternatives

| Option | Why not (or why) |
|---|---|
| **A. Carrier for the devkit on headers (chosen)** | Reuses the devkits on hand; no RF, USB or auto-program circuit to get wrong; a dead devkit swaps in a minute. Costs height and a fixed footprint |
| B. Bare ESP32 module on our own board now | Saves height and cost per unit, but adds USB, auto-reset and regulator design to a first board. Worth it for v2, once v1 has shown what the node needs |
| C. Stay on protoboard with Qwiic breakouts daisy-chained | No fab wait and cheapest for one, but every unit is hand-wired: fails A4 and is the thing the need says to stop doing |
| D. A commercial ESPHome multi-sensor kit | Fast, but fixed sensor set, its own thermal layout we can't change, and no 1-Wire or plug-in path for the envelope study (§10) |

Sensors on v1 are **breakout boards** (STEMMA QT / Qwiic, or the module's own header) rather than
bare chips on the carrier: the SCD4x is a reflow-only part, hand assembly stays possible, and a bad
sensor is a swap. v2 can move the cheap ones onto the board with fab assembly.

**What would change the choice:** if the devkits on hand don't share one footprint (§12, Q1), the
carrier has to carry two header layouts, and B gets closer.

## 4. Parts (verified 2026-12-06)

Prices are single-unit breakout prices from Adafruit's product pages on 2026-12-06, where checked;
others are TBC.

| Part | Role | Interface, address | Supply | Current (typ / peak) | Spec that matters | Lifecycle, price | Datasheet |
|---|---|---|---|---|---|---|---|
| ESP32-WROOM-32 devkit (Elegoo, `esp32dev`) | MCU + Wi-Fi | — | 5 V VIN → onboard LDO → 3.3 V | 112–118 mA RX / **379 mA** peak TX (802.11b @19.5 dBm) | supply must deliver ≥ 0.5 A at 3.3 V | on hand | [ESP32-WROOM-32E/32UE v2.1](https://documentation.espressif.com/esp32-wroom-32e_esp32-wroom-32ue_datasheet_en.pdf) (Table 14, Table 16) |
| Sensirion **SHT45** | T / RH | I²C **0x44** (variants at 0x45, 0x46 exist) | 1.08–3.6 V | 0.32 mA measuring; heater 60 / 100 mA at "200 mW" | ±0.1 °C, ±1.0 %RH typ.; heater ≤ 1 s per command, ≤ 10 % duty | active; $12.50 (Adafruit 5665) | [SHT4x v7.3](https://sensirion.com/media/documents/33FD6951/6A7C10A0/HT_DS_Datasheet_SHT4x_V7.3.pdf) |
| Sensirion **SCD41** (bedrooms) / **SCD40** (elsewhere) | CO₂ | I²C **0x62** | 2.4–5.5 V | 15 / 18 mA avg periodic; **175 / 205 mA** peak at 3.3 V | SCD40 specified 400–2000 ppm; **SCD41 400–5000 ppm** and single-shot | active; SCD41 $49.95 (Adafruit 5190) | [SCD4x v1.3](https://sensirion.com/media/documents/E0F04247/631EF271/CD_DS_SCD40_SCD41_Datasheet_D1.pdf) (newer revision exists, TBC) |
| Vishay **VEML7700** | ambient light | I²C **0x10** (fixed) | 2.5–3.6 V | 45 µA | 0 to ~140 klx (BH1750 saturates outdoors) | active; $4.95 (Adafruit 4162) | [VEML7700 rev 1.8](https://www.vishay.com/docs/84286/veml7700.pdf) |
| Bosch **BMP390** (or keep BME280) | pressure (door slams, weather) | I²C **0x76** (SDO to GND) or **0x77** (SDO to VDDIO); SDO must not float | 1.65–3.6 V (VDD), 1.2–3.6 V (VDDIO) | 3.2 µA at 1 Hz; 320 µA max peak | ±3 Pa relative (±0.03 hPa, 700–1100 hPa); ±50 Pa absolute typ. | Adafruit 4816 out of stock 2026-12-06, $10.95 | [BMP390 DS002 rev 1.7](https://www.bosch-sensortec.com/media/boschsensortec/downloads/datasheets/bst-bmp390-ds002.pdf) |
| Hi-Link **HLK-LD2410C** | presence (24 GHz FMCW) | UART **256000** 8N1, 3.3 V IO; OUT pin high = present | **5 V** (5–12 V, 5 V advised) | **79 mA** avg; supply must give > 200 mA | 0.75–6 m, ±60°; still/seated people | active, TBC price | [LD2410C manual v1.00](https://www.sudo.is/docs/esphome/components/ld2410/HLK-LD2410C_manual_v1.00.pdf) (third-party copy of Hi-Link's PDF) |
| I²S MEMS mic, **ICS-43434** breakout | sound level, on-device features | I²S (SCK, WS, SD) | 3.3 V | ~1 mA (TBC) | real dBA after SPL calibration | **EOL**: TDK marks it EOL, DigiKey last-time-buy 15 Jun 2026; Adafruit breakout out of stock. **INMP441 is NR/ND**, and DigiKey lists Knowles' **SPH0645LM4H-B as obsolete** too. See §12, Q3 | [ICS-43434](https://invensense.tdk.com/products/ics-43434/) |
| MAX9814 analog mic (fallback footprint) | relative loudness | ADC1 (GPIO34) | 3.3 V | few mA (TBC) | bias ≈ 1.05 V at 3.3 V (bench) | on hand | [MAX9814](https://www.analog.com/en/products/max9814.html) |
| Sensirion **SEN66** (AQ nodes only) | PM1/2.5/4/10, RH/T, VOC, NOx, CO₂ | I²C **0x6B** | **3.15–3.6 V** (3.3 V only) | **90 mA** avg (Sensirion catalog); max **TBC** (DigiKey lists 350 mA) | has a fan: needs an air path | active; sensor price TBC; Adafruit SEN6x breakout $4.50 (6331) | [SEN66 product page](https://www.sensirion.com/products/catalog/SEN66) (datasheet "SEN6x", 10/2026, linked there) |
| HD44780 16×2 + **PCF8574** backpack (optional) | local display | I²C 0x20–0x27 (PCF8574) or 0x38–0x3F (PCF8574A) | 5 V for contrast | backlight TBC (measure) | PCF8574 V_IH = 0.7 × V_CC = 3.5 V at 5 V: **3.3 V logic is out of spec** (§8) | on hand | [TI PCF8574](https://www.ti.com/lit/pdf/scps069) |
| DS18B20 (on cable) | surface / vent probes | 1-Wire | 3.0–5.5 V | 1–1.5 mA converting | ±0.5 °C, −10 to +85 °C | active | [DS18B20](https://www.analog.com/en/products/ds18b20.html) |
| Diodes **AP7361C-33E** | 3.3 V sensor rail | — | 2.2–6 V in | 1 A out | dropout ≈ 0.36 V at 1 A (max 0.53 V; listings differ, check DS) | active (DigiKey) | [AP7361C](https://www.diodes.com/part/AP7361C) |

ESPHome has a component for each: `sht4x`, `scd4x`, `veml7700`, `bmp3xx_i2c` / `bme280_i2c`,
`ld2410`, `i2s_audio` microphone + `sound_level`, `sen6x` (supports `type: SEN66`),
`lcd_pcf8574`, `one_wire` + `dallas_temp`. Check each against the installed ESPHome version when
writing the firmware.

## 5. The I²C bus

| Address | Device | Notes |
|---|---|---|
| 0x10 | VEML7700 | fixed |
| 0x20–0x27 / 0x38–0x3F | PCF8574 / PCF8574A LCD backpack | jumper-set; behind a level shifter (§8) |
| 0x23 | BH1750 | breadboard pucks only; replaced by VEML7700 |
| 0x44 | SHT45 | **conflicts with a second SHT45**, e.g. a Qwiic vent probe |
| 0x62 | SCD40/41 | fixed: one per bus |
| 0x6B | SEN66 | fixed |
| 0x76 / 0x77 | BME280 or BMP390 | one of them |

No conflicts in the core set. **One to design around:** an SHT4x on a probe cable at the same
0x44 as the board's SHT45. Use an SHT4x variant at 0x45/0x46 for probes (the SHT4x datasheet lists
those addresses), or a DS18B20 on 1-Wire, which also tolerates long cables far better than I²C.
Keep Qwiic runs short (the bus was not meant to leave the box); anything past ~0.5 m goes on
1-Wire.

Pull-ups: most breakouts carry their own (Adafruit's are 10 kΩ each), and they add in parallel.
The carrier has 4.7 kΩ footprints to 3V3_S, **fitted only if** a board has no breakout pull-ups.
100 kHz to start (as `puck.yaml` does today).

## 6. Power budget

Two 3.3 V rails, both fed from one 5 V input:
- **3V3_ESP**: the devkit's own regulator, fed through VIN, powers only the ESP32.
- **3V3_S**: a separate LDO on the carrier (AP7361C-33) for every sensor.

The two 3.3 V rails are **never tied together** (two regulators in parallel fight). The devkit's
3V3 pin is not connected to anything on the carrier. Grounds are common. The I²C pull-ups go to
3V3_S, and 3V3_S is never switched off while the ESP32 runs: the BMP390 datasheet warns that a
pin held high while its interface supply is off can be damaged through its ESD diodes, and the
same is true of most sensors on the bus.

**Can the devkit's onboard regulator carry everything?** No, not with a SEN66 fitted, and
it's a bad idea even without one. With every sensor on the devkit's 3.3 V pin, the peak is about
0.7 A (no SEN66) to over 1 A (with one, if its max is near the 350 mA DigiKey lists). The Elegoo
boards use an AMS1117-class LDO (read the marking on yours; TBC). Those are 1 A parts with about
a volt of dropout, fed here from 5 V minus a diode, so the peak sits at the edge of regulation:
that's a brownout reset (A5). Average dissipation, (5 − 3.3) V × 0.14–0.23 A ≈ 0.24–0.39 W, also
lands on the devkit, in the middle of the board, next to the sensors we want cool. Hence a
separate sensor rail.

**3V3_S (carrier LDO)**

| Load | Average | Peak | Source |
|---|---|---|---|
| SCD41 | 18 mA | 205 mA | SCD4x DS, max values at 3.3 V |
| SHT45 | 0.5 mA | 100 mA (heater, ≤ 1 s, only for condensation recovery) | SHT4x DS |
| VEML7700, BMP390, PCF8574 logic side | < 1 mA | < 1 mA | DS |
| I²S mic | ~1 mA | ~1 mA | TBC |
| DS18B20 × 2 | 3 mA | 3 mA | DS (1.5 mA max each converting) |
| **Subtotal, room puck** | **≈ 23 mA** | **≈ 310 mA** | |
| SEN66 (AQ nodes) | 90 mA | 350 mA (TBC) | Sensirion catalog / DigiKey |
| **Subtotal, AQ node** | **≈ 113 mA** | **≈ 660 mA** | within the AP7361C's 1 A |

LDO dissipation on average: 1.7 V × 23 mA ≈ 40 mW (room puck), 1.7 V × 113 mA ≈ 0.19 W (AQ
node). It sits in the warm zone (§9).

**5 V rail (USB-C in)**

| Load | Average | Peak | Source |
|---|---|---|---|
| Devkit VIN → ESP32 (plus devkit LED, USB-serial chip) | ~130 mA | ~390 mA | ESP32 DS: RX 112–118 mA, TX peak 379 mA |
| 3V3_S LDO input (room puck / AQ node) | 23 / 113 mA | 310 / 660 mA | above |
| LD2410C | 79 mA | 200 mA (manual: supply must give > 200 mA) | LD2410C manual |
| LCD backlight + PCF8574 | 40 mA (TBC, measure) | 40 mA | — |
| **Total, room puck** | **≈ 270 mA** | **≈ 0.94 A** | |
| **Total, AQ node** | **≈ 360 mA** | **≈ 1.3 A** | |

Peaks assume the worst coincidence: a Wi-Fi transmit burst, an SCD4x measurement and a SEN66 peak
at once. They're short pulses, which is why the fix is bulk capacitance close to the loads, not a
bigger supply alone. **Requirements that follow:**
- A 5 V supply rated **≥ 2 A**. USB-C with **5.1 kΩ Rd on each CC pin**, or a USB-C charger
  gives no power at all. A PTC fuse (about 1.5 A hold, TBC) after the connector.
- **220 µF** low-ESR on 5 V near VIN and the radar; **100 µF + 10 µF** at the SCD4x (the SCD4x
  datasheet says to size the supply for its peak); the LDO's output capacitor per its datasheet.
- **No back-feed** between the carrier's 5 V and the devkit's USB: a Schottky in series from 5 V
  to the devkit's VIN (it drops ~0.3–0.4 V, which the devkit's regulator still tolerates at 5 V
  in). Whether the devkit has its own diode between USB VBUS and VIN is §12, Q2. Until that is
  measured, the rule is **carrier power off when the devkit's USB is plugged in**, and the
  carrier's 5 V never feeds a laptop.

## 7. Pin map

Every signal avoids the ESP32 **strapping pins** (GPIO0, 2, 5, 12/MTDI, 15/MTDO; ESP32-WROOM-32E
datasheet Table 4), the **flash pins** GPIO6–11, and UART0 (GPIO1/3, the USB console). The
breadboard puck's parallel LCD used GPIO13, 14, 25, 26, 27 and 33; moving the LCD to I²C frees
them.

| GPIO | Function | Dir | Notes |
|---|---|---|---|
| 21 | I²C SDA | I/O | as today |
| 22 | I²C SCL | O | as today |
| 26 | I²S SCK (BCLK) | O | |
| 25 | I²S WS (LRCLK) | O | |
| 33 | I²S SD (data in) | I | |
| 16 | UART2 RX ← LD2410C TX | I | 256000 baud |
| 17 | UART2 TX → LD2410C RX | O | |
| 4 | LD2410C OUT (presence) | I | not a strapping pin on the ESP32 |
| 27 | 1-Wire DQ | I/O | 4.7 kΩ pull-up to 3V3_S (the usual value; TBC for long probe cables) |
| 13 | status LED | O | via ~1 kΩ |
| 34 | analog mic (MAX9814 OUT), fallback footprint | I | ADC1, input-only |
| 35 | spare ADC1 | I | input-only |
| 32 | spare (ADC1) | I/O | |
| 18, 19, 23 | spare header (an SPI ADC later, §10) | I/O | |

Check this table against the silkscreen of the actual Elegoo board before layout: 30-pin and
38-pin ESP32 devkits put pins in different places (§12, Q1). Pin 16/17 are free on a WROOM module,
but not on a WROVER (PSRAM), so confirm the module.

## 8. Connectors

| Ref | Connector | Pins | Notes |
|---|---|---|---|
| J1 | USB-C receptacle (power only) | VBUS, GND, CC1, CC2 | 5.1 kΩ Rd on each CC; PTC; the only power input |
| J2, J3 | devkit female headers, 2.54 mm | 1×15 or 1×19 each | **row spacing: measure with calipers** (Elegoo boards vary) |
| J4, J5 | Qwiic / STEMMA QT (JST SH 4-pin, 1.0 mm) | GND, 3V3_S, SDA, SCL | two, so sensors chain from either side |
| J6 | SEN66 (JST GH-compatible 6-pin, 1.25 mm) | per SEN6x datasheet | fed from 3V3_S; **confirm the pinout from the datasheet before layout** (§12, Q4) |
| J7 | LD2410C, 2.54 mm 5-pin | TX, RX, OUT, GND, VCC(5 V) | module ships with bare holes (0.9 mm, 2.54 mm pitch); mounted facing out |
| J8 | I²S mic, 2.54 mm 6-pin | 3V3_S, GND, SD, WS, SCK, L/R(→GND) | pin order differs between breakouts: label it, and check the module bought |
| J9 | analog mic, 2.54 mm 3-pin | 3V3_S, GND, OUT | fallback (MAX9814) |
| J10 | 1-Wire probe jack, JST-XH 3-pin (locking) | GND, DQ, 3V3_S | not a 3.5 mm audio jack: its contacts short while plugging in |
| J11 | LCD backpack, 2.54 mm 4-pin | GND, 5 V, SDA_5V, SCL_5V | through a 2-channel BSS138 level shifter (the NXP AN10441 circuit); **remove the backpack's own pull-ups to 5 V** |
| J12 | spare header | 18, 19, 23, 32, 35, 3V3_S, GND | |
| TP | test points | 5V, 3V3_S, 3V3_ESP, GND | for A5 and bring-up |

**Why the level shifter on J11:** the backpack wants 5 V for contrast, and most backpacks pull SDA
and SCL up to their own supply. Wired straight to the ESP32, that puts 5 V on GPIO21/22. The
alternative, running the backpack at 3.3 V, often loses contrast on 5 V LCDs (ESPHome's own docs
mention adjusting VEE).

## 9. Thermal layout rules

The ESP32 self-heats and biases a nearby temperature sensor by 1–3 °C (`cad/README.md`); the
breadboard puck's offset (`offset: 0.0` in `puck.yaml`) has never been measured. A1 depends on this
section.

1. **SHT45 on a tab at the bottom edge**, separated from the board by a routed slot, joined by a
   narrow neck that carries only its four traces. No copper pour on the tab or across the neck.
2. **Warm parts at the top:** the devkit (and its regulator), the 3V3_S LDO, the radar, the LCD
   backlight. Mounted upright, the case works as a chimney: cool air in at the bottom, past the
   SHT45 first, out at the top.
3. **SCD4x in the middle**, below the warm parts: it draws about 60 mW on average and has its own T/RH
   compensation, but it is not the temperature reference.
4. **SEN66 off the board** on its cable, with its own inlet and outlet in the case; its fan must not
   blow warm board air onto the SHT45.
5. **Antenna keep-out:** the devkit's PCB antenna overhangs the carrier's top edge, with no copper
   on any layer under it and no metal near it.
6. **Light:** the VEML7700 faces the room through a light pipe or window, away from the LCD and
   status LED (or the LED is off by default).
7. **Measure, then calibrate:** the steady-state offset goes in the ESPHome `offset:` filter per unit
   (`calibration/README.md`), after 2 h in the closed case (A1).

## 10. Enclosure requirements (for `cad/puck-case`)

- **Vented, not sealed:** low intake louvers below the SHT45 tab, high exhaust above the devkit.
  The SHT45 sits in the intake stream, outside the board's warm air.
- **Radar window:** plastic only in front of the LD2410C, no metal, no metallic paint. Hi-Link's
  radome guidance: the cover ideally 1 or 1.5 wavelengths (12.4 or 18.6 mm at 24.125 GHz, ±1.2 mm)
  from the antenna, and either half a wavelength thick in the material or thin (1/8 wavelength or
  less). Tune by test (A2). Nothing that moves behind the radar (its back lobe sees it).
- **Wall height** for the radar about 1.5 m (Hi-Link's wall-mount diagram), facing the room. The
  mount must not wobble: a shaking radar reports motion.
- **Mic port:** a gasketed tube from the mic's port to the outside, so the mic hears the room,
  not the inside of the case.
- **Light pipe** to the VEML7700.
- **SEN66:** its own inlet and outlet, unobstructed, separated from the board's air.
- **LCD window** where fitted; a bezel that keeps the backlight's heat out of the lower half.
- **Materials:** PETG indoors, ASA outdoors (UV). Balcony: a radiation shield (stacked louvered
  plates) for the SHT45 on a cable, in a separate, gasketed, IP65-class box for the electronics.
- **Mounting:** wall (screw or adhesive strip, renter-safe) or desk stand; access to USB-C and the
  devkit's BOOT/EN buttons without opening the case.

**Room left for the envelope study.** A MOOSE heat-flow model of a building envelope needs measured
boundary conditions; the carrier already leaves room for them without a respin: DS18B20 surface
probes on window glass, an exterior wall and the ceiling (J10); a DIY heat-flux pair (two probes
across a layer of known R); a commercial heat-flux plate on a µV-resolution ADC (on Qwiic, or SPI
on J12, chosen later); the balcony `EXT` node for outdoor temperature; HVAC runtime from the vent
probe. **Firmware requirement for all of it:** every node syncs time by NTP and samples on a common
30 s grid, so the series line up for an RC fit and a Kalman filter later.

## 11. How it fails, and what happens then

| Part | Failure | Effect | Detection | Mitigation |
|---|---|---|---|---|
| Power | brownout on a coincident peak | reset; gaps in data; a loop acts on stale values | ESPHome reset reason, uptime PV (A5) | separate sensor rail, bulk caps, ≥ 2 A supply |
| SHT45 placement | self-heating bias | every loop reading T is offset; model boundary conditions wrong | A1 against a reference | thermal rules §9; per-unit offset |
| I²C | one sensor holds SDA low, or a hot-plugged Qwiic glitches the bus | **all** I²C sensors on that node stop | PVs go stale together | Qwiic plugged with power off; short runs; long probes on 1-Wire |
| SCD4x | baseline drift; automatic self-calibration (ASC) needs regular 400 ppm air, which a closed bedroom may never see | CO₂ reads low over months | cross-check against another unit or the SEN66 | **ASC off in bedrooms**, FRC outdoors on a schedule (`calibration/README.md`) |
| LD2410C | false presence from the HVAC fan, curtains, plants; misses behind metal | lights or loops follow ghosts | A2 plus the empty-room check | gate and sensitivity tuning, placement, plastic window |
| LCD backpack | 5 V pulled onto the ESP32's I²C pins | ESP32 pins stressed or damaged over time | measure SDA/SCL high level at bring-up | level shifter, backpack pull-ups removed (§8) |
| USB back-feed | carrier 5 V into a laptop, or laptop into the carrier | a hot USB port, or sensors powered from a laptop | — | Schottky; power-off rule until Q2 is answered |
| Mic | firmware configured to stream audio | privacy breach | YAML inspection (A6) | level-only firmware; no streaming component, ever |
| Node unplugged | any occupant can unplug it at any time; that's intended | PVs stop updating | stale timestamps | **every closed loop treats a stale input as "no data" and holds a safe state**, never the last value forever |

## 12. Open questions

1. **Devkit footprint:** 30-pin or 38-pin, and the row spacing of the Elegoo boards on hand
   (calipers). Is the module a WROOM (16/17 free)?
2. **VIN diode:** does the Elegoo devkit have a diode between USB VBUS and VIN? (Diode test with a
   multimeter, unpowered.) This decides whether a USB cable can stay plugged in with carrier power on.
3. **Mic:** all three common 3.3 V I²S MEMS mics are going away: the ICS-43434 is EOL, the INMP441
   NR/ND, the SPH0645LM4H-B obsolete at DigiKey (checked 2026-12-06). Recommendation: buy I²S mic
   modules for the v1 batch now while stock lasts, and for v2 look at a PDM mic in production (the
   ESP32's I²S peripheral can receive PDM, and ESPHome's `i2s_audio` microphone has a PDM option;
   not yet tested here). TDK's T5848 is in production with an I²S output but runs at 1.8 V, so it
   needs level shifting. The board keeps the analog footprint as a fallback either way.
4. **SEN66:** the max supply current and the connector pinout from Sensirion's SEN6x datasheet
   (v0.92, Dec 2025, per Sensirion's download center; every copy tried on 2026-12-06 timed out or
   404'd). Get it before laying out J6. Native connector on the carrier, or Adafruit's SEN6x breakout on
   Qwiic? (Its 3.3 V regulator is rated up to 100 mA, which is near the SEN66's 90 mA average.)
5. **How many nodes** in the v1 batch and which rooms; how many SEN66; LCD on every puck or some;
   e-ink later?
6. **Pressure:** keep the BME280 (in hand; its T/RH would be redundant) or move to a BMP390
   (±3 Pa relative, which is what door slams need)? If both are ever on one board, strap them to
   different addresses (0x76 / 0x77).
7. **PV names (tier 2, `docs/NAMING.md`, by PR):** `BME<n>` names a chip that is leaving. Keep it
   so dashboards don't break, or add a function-named device code (say `ENV<n>:{TEMP,RH,PRES}`)?
   NAMING also has no signals yet for VOC and NOx indices, PM1/PM4/PM10, or the SCD's own T/RH, and
   no HVAC area for the vent probe (a device code under the area it serves, or a new area).
8. **Firmware framework:** `puck.yaml` uses the Arduino framework; ESPHome's I²S microphone path is
   best supported on ESP-IDF. The carrier firmware will likely move to ESP-IDF. Is that OK for the
   existing breadboard pucks, or do they stay on the old file?
9. Values marked TBC: LD2410C price; I²S mic current; backlight current (measure); devkit
   regulator part; PTC rating; the 1-Wire pull-up for long probe cables.

## 13. Verification (when the boards exist)

| Check | Step | Evidence |
|---|---|---|
| A1 | 2 h in the closed case beside a named reference thermometer | Grafana export + photo of the setup |
| A2 | seated still person at 1, 2, 3 m; empty room 30 min with HVAC fan on | log of `PRES` PV and timestamps |
| A3 | FRC outdoors, then 15 min reading outdoors | log |
| A4 | five boards assembled from the BOM, flashed | photo, flash log |
| A5 | 72 h, every sensor fitted | ESPHome reset reason and uptime |
| A6 | YAML inspection | PR review |
| Power | scope 5 V and 3V3_S during a Wi-Fi burst + SCD4x measurement | scope capture |
| Level | SDA/SCL high level with the LCD fitted | multimeter reading ≤ 3.3 V |

## Sources (opened 2026-12-06)

- Espressif, *ESP32-WROOM-32E & ESP32-WROOM-32UE Datasheet* v2.1 (2026-08-05): Table 4 (strapping
  pins), Table 14 (recommended operating conditions), Table 16 (current by RF mode).
- Sensirion, *SCD4x datasheet* v1.3 (Sept. 2022): electrical specifications, Table 4.
- Sensirion, *Datasheet SHT4x* v7.3 (June 2026): §4.9 Heater Operation.
- Vishay, *VEML7700* rev. 1.8 (28 Nov 2024), document 84286.
- Bosch Sensortec, *BMP390 Datasheet* BST-BMP390-DS002-07, rev. 1.7 (March 2021): supply, accuracy,
  I²C address selection by SDO.
- Shenzhen Hi-Link, *HLK-LD2410C manual* v1.00 (2022-11-07): §4.2 pins, §5.4–5.5 mounting, §7
  electrical, §8 radome guidelines.
- TI, *PCF8574* datasheet (SCPS069): input-high threshold. Not opened this session beyond that.
- Product and lifecycle pages: Sensirion SEN66 catalog; TDK ICS-43434 and INMP441 pages; DigiKey
  (ICS-43434, AP7361C); Adafruit product pages 5190, 5665, 4162, 4816, 6331 and the SEN6x
  breakout guide; ESPHome docs for `sen6x`, `sound_level`, `i2s_audio`, `lcd_pcf8574`.
