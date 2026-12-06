# Puck quick-start (flash one in ~15 min)

For a puck = ESP32 + BME280 + BH1750 + MAX9814. Never touched an ESP32? Fine — ESPHome means
no C++, and after the first USB flash every update is wireless (OTA). The backend (broker →
IOC → InfluxDB) is already live on the Obelisk; a flashed puck just feeds it.

> **The puck must be able to reach the broker.** The building's managed Wi-Fi isolates clients,
> so pucks join the apartment's own router instead, where the server has a reserved IP. Ask Aman
> for that network's name and the broker address; they go in your `secrets.yaml`, never in git.
> Without them, flashing works but data won't flow (use `--serial` or `--sim` locally).

## 1. One-time laptop setup
- Install the USB-serial driver: Elegoo boards are usually **CP2102** (Silicon Labs CP210x
  driver); some are CH340 (WCH driver). Plug in → a `COM#` should appear in Device Manager.
- Install ESPHome with **`pipx install esphome`** (not into the repo's venv). On Windows, run it
  from native PowerShell, not Git Bash: ESP-IDF refuses to build under MSYS.

## 2. Wire it (breadboard)
| ESP32 | BME280 | BH1750 | MAX9814 |
|---|---|---|---|
| 3V3 | VIN | VCC | VDD |
| GND | GND | GND | GND |
| GPIO21 (SDA) | SDA | SDA | — |
| GPIO22 (SCL) | SCL | SCL | — |
| GPIO34 | — | — | OUT |

All grounds on one rail. Mic on an ADC1 pin (GPIO32–39); don't use ADC2 (broken with Wi-Fi on).

## 3. Secrets
```bash
cp firmware/puck/secrets.example.yaml firmware/puck/secrets.yaml
```
Edit it: your Wi-Fi, and `mqtt_broker` = **the Obelisk's IP on your router LAN** (reserved),
NOT its Tailscale `100.64.x` address (the ESP32 isn't on the tailnet).

## 4. Per-unit config
In `firmware/puck/puck.yaml` set two lines per board:
```yaml
substitutions:
  area: "LR"          # room code (LR, KI, RMA, ...) — see docs/NAMING.md
  node_name: "puck-lr"
```
Also add the area to `ioc/puck_ioc.py` `PUCKS`, e.g. `PUCKS = {"LR": 1, "RMA": 1}`, in a **PR**;
Aman deploys it to the server and restarts the IOC. Try it against `--sim` first.

## 5. Flash (USB first time, OTA after)
```bash
esphome run firmware/puck/puck.yaml
```
Watch the log it streams:
- the **I²C scan** should show `0x76` (BME280) and `0x23` (BH1750) — if BME is at `0x77`,
  change `address:` in the YAML;
- **breathe on it** — `rh` should move. If humidity is flat/missing you got a **BMP280, not a
  BME280** (swap it).

## 6. Verify it reached Helios
Easiest: open the dashboard and look for your area's PVs. Or ask Aman to run, on the server
(admin only):
```bash
docker exec hestia-hestia-mqtt-1 mosquitto_sub -t 'hestia/#' -v          # see raw topics
docker exec -e EPICS_CA_ADDR_LIST=127.0.0.1 -e EPICS_CA_AUTO_ADDR_LIST=no \
  hestia-hestia-ioc-puck-1 caproto-get HES:LR:BME1:TEMP                  # the PV
```
Then it's in the `hestia` InfluxDB bucket → build a Grafana panel (bucket `hestia`, filter by
`area`). You just added a node to a control system that shares its DNA with a particle accelerator.
```
