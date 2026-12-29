# gui/ : light live-PV monitor

`hestia_gui.py` : a Tkinter + caproto control-room panel ((pure Python, no extra deps beyond
caproto). Watches the puck PVs over Channel Access and updates live.

## Test the whole EPICS stack on your laptop (offline, no hardware/router)

Two terminals (PowerShell on Windows):

```powershell
python ioc\puck_ioc.py --sim      # 1: serve synthetic PVs on localhost (127.0.0.1)
python gui\hestia_gui.py          # 2: watch them tick
```

`--sim` drives the PVs with synthetic data (no MQTT), so you can exercise IOC → Channel
Access → GUI with nothing but `pip install caproto`.

## Point it at the real IOC (Obelisk) instead

Channel Access is location-transparent, so the same GUI works against the deployed IOC:

```powershell
$env:EPICS_CA_ADDR_LIST = "<obelisk-CA-reachable-ip>"; python gui\hestia_gui.py
```

(This works from the house's own network. Anywhere else, use the web dashboard.)

## Notes / next

- Read-only: it watches the puck's sensors. If it ever gets controls, they go through the write
  gateway (`../gateway/README.md`) like every other front-end, not a direct `caput`.
- For the eventual apartment floor-plan "control room," graduate to **Phoebus** or **PyDM** (?), and
this stays the quick dev/monitor panel.
- It polls reads instead of subscribing: caproto's threading-client monitors don't deliver on
  Windows.
