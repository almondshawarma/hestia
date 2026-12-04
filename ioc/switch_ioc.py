#!/usr/bin/env python3
"""Hestia switch-flipper IOC — servo wall-switch flippers as EPICS actuators.

One soft IOC per device class (cf. puck_ioc.py). The ESP32 is the device; this is its driver.
A toggle plate can carry more than one servo (a "gang" each for the light, the fan, …), so the
namespace keys each load by name under a single SW device (docs/NAMING.md):

    write:  HES:<AREA>:SW:<LOAD>:VAL   commanded state (1 = on / up, 0 = off / down)
    read:   HES:<AREA>:SW:<LOAD>:RBV   the state the flipper last reported (trust this one)

A caput on :VAL republishes "on"/"off" to the MQTT topic the ESP32's ESPHome firmware subscribes
to; the firmware flips the toggle, recenters + detaches the servo (so the switch still works by
hand), and echoes the new state back, which becomes :RBV. Open-loop: :RBV is "what we told it and
it acknowledged", not a mains-current sense — never assume the bulb followed if the servo slipped.

    field:    ESP32/ESPHome  ⇄  MQTT  hestia/<area>/sw/<load>/{cmd,state}
    control:  this IOC        →   Channel Access  HES:<AREA>:SW:<LOAD>:{VAL,RBV}

Usage
-----
    pip install -r requirements.txt
    python switch_ioc.py --list-pvs
    python switch_ioc.py --sim                       # no broker: :VAL echoes into :RBV
    HESTIA_MQTT=<broker-host> python switch_ioc.py    # serve the real flippers
"""
from __future__ import annotations

import argparse
import asyncio
import os

from caproto.server import PVGroup, pvproperty, run

# --- configuration -----------------------------------------------------------
PREFIX = "HES"
BROKER = os.environ.get("HESTIA_MQTT", "127.0.0.1")
MQTT_PORT = int(os.environ.get("HESTIA_MQTT_PORT", "1883"))

# area code -> the loads (servos) on that room's switch plate. Load names are lowercase here
# and become the UPPERCASE PV segment: "light" -> HES:RMA:SW:LIGHT:VAL. See docs/NAMING.md.
SWITCHES: dict[str, list[str]] = {
    # LR holds the living-room ceiling light + fan AND the two between-bedroom lights (A&B, C&D),
    # spread across two plates. A gang's area follows the load; here Aman keeps them all under LR.
    "LR":   ["light", "fan", "ab", "cd"],
    "RMB":  ["light", "fan"],    # Aman's room light + fan
    "KI":   ["entry", "stove"],  # kitchen: light over the entrance + light by the stove
}

SIM = False  # set by --sim: putters echo into RBV instead of publishing to MQTT


def _truthy(value) -> bool:
    """Normalize a caproto channel value (scalar / [scalar]) to on/off."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else 0
    try:
        return int(value) != 0
    except (TypeError, ValueError):
        return str(value).strip().lower() in ("on", "up", "true", "1")


class _MqttOut:
    """Shared handle to the live aiomqtt client so :VAL putters can publish (see puck_ioc.py)."""
    client = None  # set by mqtt_loop() while connected, else None

    @classmethod
    async def publish(cls, topic: str, payload: str) -> None:
        c = cls.client
        if c is None:
            raise RuntimeError("MQTT not connected")
        await c.publish(topic, payload)


# NB: Channel Access is CASE-SENSITIVE and caproto uses the pvproperty attribute name as the PV
# suffix unless `name=` is pinned — always pin uppercase, or clients silently won't find the PV.
class SwitchLoad(PVGroup):
    """One servo-flipped load: HES:<AREA>:SW:<LOAD>: with the :VAL / :RBV actuator pair."""
    val = pvproperty(value=0, name="VAL",
                     doc="command: 1 = on/up, 0 = off/down (caput to flip the toggle)")
    rbv = pvproperty(value=0, name="RBV", read_only=True,
                     doc="state the flipper last reported (readback; trust this over :VAL)")

    # set per-instance in build(): the MQTT command topic the firmware subscribes to.
    cmd_topic: str = ""
    load: str = ""

    @val.putter
    async def val(self, instance, value):
        on = _truthy(value)
        payload = "on" if on else "off"
        if SIM:
            await self.rbv.write(1 if on else 0)   # pretend the flipper obeyed instantly
            print(f"[sw:sim] {self.load} -> {payload}", flush=True)
            return 1 if on else 0
        try:
            await _MqttOut.publish(self.cmd_topic, payload)
            print(f"[sw] {self.cmd_topic} <- {payload}", flush=True)
        except Exception as exc:  # noqa: BLE001 (a caput shouldn't crash the IOC if the broker is down)
            print(f"[sw] publish to {self.cmd_topic} failed ({exc!r}); is MQTT up?", flush=True)
        return 1 if on else 0


def build() -> tuple[dict, dict]:
    """Instantiate a SwitchLoad per (area, load). Returns (routes, pvdb).

    routes maps (area_lc, "sw", load_lc) -> the RBV channel, for the inbound state echo.
    """
    routes: dict = {}
    pvdb: dict = {}
    for area, loads in SWITCHES.items():
        for load in loads:
            group = SwitchLoad(prefix=f"{PREFIX}:{area}:SW:{load.upper()}:")
            group.load = load
            # topic uses the area code EXACTLY as the firmware does (MQTT is case-sensitive); the
            # firmware's topic_prefix is hestia/<AREA>/sw, so command/state hang off <load>.
            group.cmd_topic = f"hestia/{area}/sw/{load}/cmd"
            pvdb.update(group.pvdb)
            routes[(area.lower(), "sw", load.lower())] = group.rbv
    return routes, pvdb


def pv_table() -> list[str]:
    names = []
    for area, loads in SWITCHES.items():
        for load in loads:
            names.append(f"{PREFIX}:{area}:SW:{load.upper()}:VAL")
            names.append(f"{PREFIX}:{area}:SW:{load.upper()}:RBV")
    return names


async def mqtt_loop(routes: dict) -> None:
    """Subscribe to the field bus and push each flipper's state echo into its :RBV."""
    try:
        import aiomqtt
    except ImportError:
        raise SystemExit(
            "aiomqtt not installed. `pip install -r requirements.txt`. "
            "(The IOC still serves PVs at defaults without it.)"
        )

    while True:  # reconnect forever
        try:
            async with aiomqtt.Client(hostname=BROKER, port=MQTT_PORT) as client:
                _MqttOut.client = client  # let :VAL putters publish while we're connected
                await client.subscribe("hestia/+/sw/+/state")
                print(f"[mqtt] connected {BROKER}:{MQTT_PORT}, subscribed hestia/+/sw/+/state", flush=True)
                async for msg in client.messages:
                    parts = str(msg.topic).split("/")
                    # hestia/<area>/sw/<load>/state -> RBV
                    if len(parts) != 5 or parts[2] != "sw" or parts[4] != "state":
                        continue
                    channel = routes.get((parts[1].lower(), "sw", parts[3].lower()))
                    if channel is None:
                        continue
                    await channel.write(1 if _truthy(msg.payload.decode(errors="ignore")) else 0)
        except Exception as exc:  # noqa: BLE001 (keep the IOC alive across broker restarts)
            _MqttOut.client = None
            print(f"[mqtt] disconnected ({exc!r}); retrying in 5s", flush=True)
            await asyncio.sleep(5)


def _startup_hook(routes):
    async def hook(*_args):
        asyncio.ensure_future(mqtt_loop(routes))
    return hook


def main(sim: bool = False) -> None:
    global SIM
    SIM = sim
    routes, pvdb = build()
    # caproto must advertise a real, stable IP (never 0.0.0.0) on a single interface. Default to
    # loopback; override with EPICS_CAS_INTF_ADDR_LIST for the networked (Obelisk) deployment.
    interfaces = os.environ.get("EPICS_CAS_INTF_ADDR_LIST", "").split() or ["127.0.0.1"]
    n_loads = sum(len(v) for v in SWITCHES.values())
    if sim:
        source, hook = "SIM (:VAL echoes into :RBV, no MQTT)", None
    else:
        source, hook = f"MQTT {BROKER}:{MQTT_PORT}", _startup_hook(routes)
    print(f"[sw] serving {len(pvdb)} PVs for {n_loads} load(s); source={source}; "
          f"CA interfaces={interfaces}.", flush=True)
    run(pvdb, interfaces=interfaces, startup_hook=hook)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--list-pvs", action="store_true", help="print PV names and exit")
    ap.add_argument("--sim", action="store_true", help="echo :VAL into :RBV (no MQTT/hardware)")
    args = ap.parse_args()
    if args.list_pvs:
        print("\n".join(pv_table()))
    else:
        try:
            main(sim=args.sim)
        except KeyboardInterrupt:
            pass
