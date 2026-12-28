# ioc/ : the EPICS layer

Caproto **soft IOCs**, one per device class. Each subscribes to the MQTT field bus and serves
**Channel Access** PVs named per `../docs/NAMING.md`. Pure-Python: no EPICS base build.

| File            | Device class          | PVs                                  | Status |
|-----------------|-----------------------|--------------------------------------|--------|
| `puck_ioc.py`   | environmental pucks   | `HES:<AREA>:BME<n>:{TEMP,RH,PRES}`   | ✅ v0 |
| `printer_ioc.py`| 3D printer (CC2)      | `HES:<AREA>:PRINT<n>:*`              | ✅ v0 |
| `switch_ioc.py` | servo switch flippers | `HES:<AREA>:SW:<LOAD>:{VAL,RBV}`     | ✅ v0 |
| `tv_ioc.py`     | televisions (any brand, via `drivers/tv/`) | `HES:<AREA>:TV<n>:*` | ✅ v1 |
| `light_ioc.py`  | dimmable lights (via `drivers/light/`: Kasa, sim) | `HES:<AREA>:{GLOBE,LAMP}<n>:{PWR,BRT}:{VAL,RBV}` | ✅ v0 |
| `fan_ioc.py`    | fans (via `drivers/fan/`: Tuya, sim) | `HES:<AREA>:FAN<n>:{PWR,SPD,OSC,MODE,TMR}:{VAL,RBV}`, `TEMP` | ✅ v0 |
| `motor_ioc.py`  | curtain / blind tilt  | `…:{VAL,RBV,MOVN,HOMED}`             | TODO |

## Run
```bash
pip install -r requirements.txt
python puck_ioc.py --list-pvs                 # sanity-check the namespace
HESTIA_MQTT=<broker-host> python puck_ioc.py  # serve
```

## Verify from another shell (EPICS clients, or caproto's)
```bash
caproto-get HES:LR:BME1:TEMP        # or:  caget  (if EPICS base installed)
caproto-monitor HES:LR:BME1:TEMP
```

## Design notes
- **One IOC per device class**, mirroring Helios's "one thin server per domain" rule.
- Actuator IOCs will expose the **VAL (setpoint) / RBV (readback)** pair and publish the
  setpoint back to MQTT for the ESP32 to act on, but don't trust a command without the readback.
- v0 uses a **static** puck list (`PUCKS` dict). A later version can create PVs on MQTT
  discovery. Actuator writes will map PV `caput` → MQTT publish → ESPHome.
- **A reading is good only while its device keeps sending it.** `puck_ioc.py` marks a PV INVALID
  (value and timestamp kept) when its sensor goes quiet for longer than `STALE_S`, the puck goes
  offline, the sensor sends `nan`, or all the IOC has is the copy the broker stored. INVALID updates
  aren't archived, so a dead sensor is a gap in Grafana. If you add a sensor to `SENSOR_MAP`, give it
  a limit too. Not covered: `LCD<n>:STAT`, which a puck only sends when a message changes.
- Authorization is **not** done here, it's Channel Access access-security (`.acf`,
  see `deploy/`). Keep IOCs about devices, not permissions.

## Vendor drivers (`drivers/`): the asyn split
An IOC owns the PVs and the control discipline; a **driver** owns one vendor's protocol. That's
EPICS's asyn port-driver / device-support split, and it's why Hestia is open source: a new brand is
one new driver, and the PVs, Discord aliases and MCP tools don't change.

`tv_ioc.py` is the first IOC built this way. `drivers/tv/base.py` is the contract (`TVDriver`,
capabilities, readback `Quality`), `sim.py` is the reference implementation, and
`samsung_tizen.py` is the first real driver. To add a TV brand:

1. Subclass `TVDriver` in `drivers/tv/<brand>.py`. Implement `connect()` (fill `self.caps` from
   what the TV actually answers), `read_state()`, and whichever commands the hardware supports.
   Leave the rest: they raise `Unsupported`.
2. Register it in `drivers/tv/__init__.py` (`DRIVERS`).
3. `python tv_ioc.py --driver <brand> --tv <ip> --probe` connects, reads once, prints JSON.
4. `python tv_ioc.py --driver <brand> --tv <ip>` serves the same `HES:<AREA>:TV<n>:*` PVs.

`light_ioc.py` and `fan_ioc.py` follow the same split, with one IOC serving several devices of
the class: `HESTIA_LIGHTS` / `HESTIA_FANS` list them as specs (`drivers/specs.py`), e.g.
`RMB:GLOBE1=kasa@<ip>#4-100`, where `#lo-hi` is the light's calibrated range from
`tools/light_sweep.py`. Secrets (a Tuya local key) come from env by the device's tag
(`HESTIA_TUYA_KEY_RMB_FAN1`), never from the spec. Design: `docs/design/devices-and-scenes.md`.

A readback the hardware can't give is declared, not faked. The IOC maps each capability's `Quality`
to EPICS alarm severity on its `:RBV`: NO_ALARM (the TV reported it), MINOR (last-known only),
INVALID (no readback, or the TV is unreachable).
