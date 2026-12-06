#!/usr/bin/env python3
"""Sweep a dimmable light to find its calibrated range: the floor and ceiling that BRT 1-100 % maps
onto (design docs/design/devices-and-scenes.md, D12 and bring-up step S2).

  floor    the lowest device level that's steady: no flicker, no buzz, lit evenly
  ceiling  the level after which brightness stops visibly rising

You judge each step by eye and ear; the tool sets the level, reads back what the dimmer reports,
and records your answers. It talks to the dimmer directly through the IOC's driver, like
`light_ioc.py --probe`: this is bring-up, not control, so stop the light IOC first (two
controllers fighting over one dimmer makes a confusing sweep). It puts the light back the way it
found it at the end, or on Ctrl-C.

    python tools/light_sweep.py RMB:GLOBE1=kasa@<ip>
    python tools/light_sweep.py RMB:GLOBE1=sim --auto         # dry run, no questions

Then put the result in the light's spec: HESTIA_LIGHTS="RMB:GLOBE1=kasa@<ip>#<floor>-<ceiling>"

Two things to watch, both from how a leading-edge (TRIAC) dimmer drives LEDs:
  * Flicker at the bottom usually means the bulbs' driver can't hold on to the chopped waveform.
    Judge from a few metres away and through a phone camera too (cameras show flicker eyes miss).
  * Dimmers can behave differently coming down than going up, so the floor is checked both ways.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ioc"))

from drivers.light import LightDriver, make_driver  # noqa: E402
from drivers.specs import parse_specs  # noqa: E402

FLOOR_STEPS = [1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25]
CEILING_STEPS = [40, 50, 60, 70, 80, 90, 100]
HOLD_S = 3.0


class Sweep:
    def __init__(self, drv: LightDriver, auto: bool, hold_s: float):
        self.drv, self.auto, self.hold_s = drv, auto, hold_s

    def set(self, level: int) -> int | None:
        self.drv.set_level(level)
        time.sleep(self.hold_s)
        reported = self.drv.read_state().level
        note = "" if reported == level else f"  (dimmer reports {reported})"
        print(f"  level {level:3d}{note}", flush=True)
        return reported

    def ask(self, prompt: str, default: str = "") -> str:
        if self.auto:
            return default
        return input(f"    {prompt} ").strip().lower()

    def floor(self) -> int:
        """Lowest level from which every higher step on the way up was steady, confirmed coming
        down from 25 too."""
        print("\nFLOOR, going up. For each level: Enter = steady, f = flicker or buzz, d = dark.")
        bad = []
        for lv in FLOOR_STEPS:
            self.set(lv)
            if self.ask("steady? [Enter/f/d]") in ("f", "d"):
                bad.append(lv)
        steady_up = [lv for lv in FLOOR_STEPS if all(b < lv for b in bad)]
        if not steady_up:
            raise SystemExit("never steady below 25: check the bulbs are dimmable before going on")
        lo = steady_up[0]
        print(f"\nFLOOR, coming down from {FLOOR_STEPS[-1]} to {lo}: Enter = still steady, f = not.")
        self.set(FLOOR_STEPS[-1])
        for lv in [x for x in reversed(FLOOR_STEPS) if x < FLOOR_STEPS[-1] and x >= lo]:
            self.set(lv)
            if self.ask("steady? [Enter/f]") == "f":
                higher = [x for x in FLOOR_STEPS if x > lv]
                lo = higher[0] if higher else lo
                print(f"    -> not steady coming down at {lv}; floor raised to {lo}")
                break
        return lo

    def ceiling(self) -> int:
        """The last level that was visibly brighter than the one before it."""
        print("\nCEILING. Each step: Enter = visibly brighter than the last, n = no visible change.")
        self.set(CEILING_STEPS[0])
        hi = CEILING_STEPS[0]
        for lv in CEILING_STEPS[1:]:
            self.set(lv)
            if self.ask("brighter than the last? [Enter/n]") == "n":
                break
            hi = lv
        return hi


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("spec", help="the light, e.g. RMB:GLOBE1=kasa@<ip>")
    ap.add_argument("--auto", action="store_true", help="answer yes to everything (dry run)")
    ap.add_argument("--hold", type=float, default=HOLD_S, help=f"seconds at each level ({HOLD_S:g})")
    args = ap.parse_args()
    spec = parse_specs(args.spec)[0]
    drv = make_driver(spec.driver, spec.host, os.environ, spec.tag)
    drv.connect()
    before = drv.read_state()
    if not before.reachable:
        raise SystemExit(f"can't read {args.spec}: {before.extra}")
    print(f"{drv.describe()}: {'on' if before.on else 'off'} at level {before.level}. Sweeping...")
    sweep = Sweep(drv, args.auto, 0.0 if args.auto else args.hold)
    try:
        drv.set_power(True)
        lo = sweep.floor()
        hi = sweep.ceiling()
    finally:
        if before.level:
            drv.set_level(before.level)
        drv.set_power(bool(before.on))
        print(f"\nPut back: {'on' if before.on else 'off'} at level {before.level}.")
    if hi <= lo:
        raise SystemExit(f"ceiling {hi} isn't above floor {lo}: repeat the sweep, slower (--hold 5)")
    print(f"\nRESULT  floor {lo}, ceiling {hi}")
    print(f'  HESTIA_LIGHTS="{spec.area}:{spec.dev}={spec.driver}'
          f'{"@" + spec.host if spec.host else ""}#{lo}-{hi}"')
    print("Record it with the date in the bring-up notes (design S2).")


if __name__ == "__main__":
    main()
