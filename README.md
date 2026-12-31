# Hestia

**An apartment run on the same kind of control system as a particle accelerator.**

My roommates and I are building our own sensors, switches, and lights, and they all speak [EPICS](https://epics-controls.org), the software that runs particle accelerators, light sources, and ITER. We wanted something better than a pile of vendor apps that each phone home to a different cloud. I also wanted to learn the control system we use at the Cyclotron Institute by running one myself, and an apartment seemed like a good size to start with!

<p align="center">
  <img src="docs/pictures/switch-asks.gif" width="640" alt="Wireframe of a light switch plate with a small servo beside it and two lines underneath, one for what we asked for and one for what the board says. The first line steps to on. A dot travels up to the servo, its orange arm pushes the switch, and a light bulb comes on. The arm returns to the middle, a green dot travels back down, and the second line steps to on. Then the same thing happens for off.">
</p>

*We rent, so we can't rewire the light switches. This arm flips them for us, then moves back to the middle so you can still use your hand. The orange line is what we asked for, and the green one is what the board says once it's done. It's drawn from the CAD and runs at half speed. The plate and arm are carjo3000's [Servo Switch Plate Mount](https://www.thingiverse.com/thing:1156995) (CC BY-NC), and the servo and switch are sketched in.*

## What it does

As of December 2026, two sensor pucks report the temperature, humidity, pressure, light, and sound, and Grafana keeps the history. We can work the wall switches, the TV, a string of globe lights, and a fan from a web page, from Discord, or by asking Claude.

![The Hestia dashboard. A cursor taps a button called Movie night. The living room light turns off, the TV turns on, Netflix opens, and a table at the bottom logs each command as confirmed.](docs/pictures/movie-night.gif)

*One tap for movie night. This is the real software with pretend devices, showing two of its cards. The table at the bottom lists what each device said back.*

It can also run the 3D printer. You describe a part to Claude, Hestia slices it and sends you a picture of the print bed, and nothing starts until a person taps Approve. The first three test cubes came from three prompts, and all three finished. I measured the first one at 20.05 × 20.04 × 20.00 mm, and we'd asked for 20! [How that works, and what went wrong first](docs/design/printer-jobs.md).

Claude reaches all of this through [MCP](https://modelcontextprotocol.io), a standard way to give an AI tools. Our parts list, [Part-DB](https://github.com/Part-DB/Part-DB-server), lives next to Hestia on [Helios](https://github.com/almondshawarma/helios/blob/main/docs/WHAT-I-RUN.md), my homelab, and Claude can use that too. So one conversation can go from "do we have a voltage regulator?" to printing the case for it. The [house plugin](plugins/house/README.md) is how my roommates connect theirs. We're still logging all the parts.

## Try it

You don't need any hardware, just [Python](https://www.python.org/downloads/) 3.12 or 3.13.

```
git clone https://github.com/almondshawarma/hestia
cd hestia
pip install caproto
python ioc/puck_ioc.py --sim
```

Leave that running, and in a second terminal, from the same folder:

```
python gui/hestia_gui.py
```

![A control panel showing the temperature, humidity, pressure, light, and sound in a simulated living room, with the numbers changing](docs/pictures/simulated-puck.gif)

*You should see a pretend living room, with made-up readings.*

## How it works

Say you tap the living room light.

1. The web page can't touch the light. It asks the **gateway**, which checks who you are and logs the command under your name. Each of us can control the shared rooms and our own.
2. The gateway sets a value called `HES:LR:SW:LIGHT:VAL`. That's Hestia, living room, switch, light, and the value we want.
3. A small Python program called an **IOC** looks after that name. It passes the command on to an **ESP32** board as an **MQTT** message, and the board swings the arm.
4. The board reports back, and the IOC puts the answer under a second name, `HES:LR:SW:LIGHT:RBV`, for "readback." That's the one the web page shows you.

Almost everything we can control gets this pair: what we asked for, and what the device says happened. An accelerator does the same with a magnet, where one name holds the current you asked for and another holds the current that's flowing.

```mermaid
flowchart TB
  web["Web page"] --> gw
  discord["Discord"] --> gw
  claude["Your own Claude"] --> gw
  claude --> parts["<b>Part-DB</b><br/>Our parts and tools,<br/>on Helios."]
  gw["<b>Gateway</b><br/>Who's asking?<br/>Are they allowed?<br/>Did the device answer?"]
  gw <-->|EPICS| ioc["<b>IOCs</b><br/>One per kind of device.<br/>They name everything."]
  ioc <-->|MQTT| esp["<b>Things we built</b><br/>sensor pucks, switch arms"]
  ioc <-->|Wi-Fi| bought["<b>Things we bought</b><br/>TV, fan, dimmer, printer"]
  ioc -->|EPICS| watch["<b>Always listening</b><br/>Grafana, Discord alarms"]
```

Everything else only knows the names. We could swap the TV for another brand by writing one new driver, and the web page, Discord, and Claude wouldn't need to change.

The 3D printer is the best example we have. It came from a store and speaks its own language, so one IOC learned that language and gave everything a name, down to the filament in each tray (`HES:LR:PRINT1:TRAY1:MAT`). Once those names existed, Grafana could plot the nozzle temperature, the alarm bot could watch for the filament running out, and the gateway could read the trays before a print. We needed that last one! On an early print, two trays held the same kind of filament, the printer picked one by itself, and the part came out white. Now, if two trays match, Hestia makes you say which one.

## What isn't working yet

- **The switch can't tell if the light is on.** The readback comes from the board after it moves the arm. If the arm missed, it would still say "on." The sensor puck in the same room measures light, so I'd like to try checking one against the other.
- **No sensor controls anything yet.** Hestia only does what somebody asks for or schedules. The first feedback loop will probably be humidity, but the boards need their own limits first, so a crashed server can't leave something running.
- **The fan drops offline.** It locks up when our driver reconnects too often. A version that opens one connection and keeps it went in on December 29, and we haven't proven it on the real fan yet.
- **The filament doesn't count itself.** Claude can see how many grams a print should use, and it can change the count in Part-DB, but somebody has to ask. We haven't logged the spools yet either.
- **The pucks don't have a case.** The board warms up and can throw the thermometer off by 1 to 3 °C, so the case has to keep them apart.
- **The curtains and blinds** don't move. That part isn't written.

## Where to go next

| If you want to | Start with |
|---|---|
| Build a sensor like ours | [Setting up a puck](docs/PUCK-SETUP.md) |
| Add your own kind of TV, light, or fan | [The IOCs](ioc/README.md) |
| See how the pieces fit | [Architecture](docs/ARCHITECTURE.md) |
| Read the names of everything | [The naming rules](docs/NAMING.md) |
| See how we decide something is safe to build | [The write gateway's design](docs/design/write-gateway.md) |
| Compare it with ITER's rulebook | [What we borrow from ITER](docs/ITER-PCDH.md) |
| Read what went wrong along the way | [Build journal](docs/BUILD-JOURNAL.md) |

## Thanks

Hestia is built by [me and my roommates](https://github.com/almondshawarma/hestia/graphs/contributors). Claude definitely helps with some of the code, and I review the designs and test them on the real devices. It runs on [Helios](https://github.com/almondshawarma/helios), the homelab we share, and it stands on [EPICS](https://epics-controls.org), [caproto](https://caproto.github.io/caproto/), and [ESPHome](https://esphome.io).

Software is [MIT](LICENSE), hardware is CERN-OHL-S, and the docs are CC-BY-SA. The switch arm animation is CC BY-NC, like the parts it shows.
