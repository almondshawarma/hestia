#!/usr/bin/env python3
"""Bring-up write test for a real light or fan: design docs/design/devices-and-scenes.md, steps S3
(D3: every write confirmed by the device's readback within 2 s, 20 of 20) and, for a fan, S5's
first half (D9: a remote "on" sets the fan's own off timer).

It runs the real chain on this machine, nothing on the Obelisk:

    this script --HTTP POST /write--> a gateway (in-process, a throwaway policy and log)
                --Channel Access, loopback, a bring-up-only port--> the device's IOC (subprocess,
                  the real driver, writes enabled) --LAN--> the device

So it never touches the deployed IOCs or gateway, and nothing but the device under test gets a write.
Stop any other IOC you're running for the same device first (two controllers fighting over it make
a confusing test). The device's secrets come from the environment, as for the IOC itself.

    python tools/bringup_writes.py fan   "RMB:FAN1=tuya@<ip>"
    python tools/bringup_writes.py light "RMB:GLOBE1=kasa@<ip>#<floor>-<ceiling>"
    python tools/bringup_writes.py fan   "RMB:FAN1=sim" --yes        # dry run against the sim driver

At the end it puts the device back the way it found it, as far as the gateway allows: a fan that was
on keeps the off timer this test started (D9 forbids cancelling it remotely; use the fan's button).
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
IOC = {"fan": ("fan_ioc.py", "HESTIA_FANS", "HESTIA_FAN_CONTROL", 5279),
       "light": ("light_ioc.py", "HESTIA_LIGHTS", "HESTIA_LIGHT_CONTROL", 5278)}
CONFIRM_S = 2.0          # D3
GAP_S = 1.0              # between writes: gentle on a device that takes one connection at a time
PERSON, CLAIM, SECRET = "bringup", "bringup@local", "bringup-local-secret"


def plan(kind: str, n: int, max_speed: int) -> list[tuple[str, object]]:
    """n writes that each change something, so every readback is a real confirmation."""
    if kind == "light":
        levels = [10, 60, 25, 90, 40, 75, 15, 100, 50, 30]
        seq: list[tuple[str, object]] = [("PWR", 1)]
        i = 0
        while len(seq) < n:
            seq.append(("BRT", levels[i % len(levels)]))
            if len(seq) % 7 == 0 and len(seq) < n - 1:          # a few off/on cycles in between
                seq += [("PWR", 0), ("PWR", 1)]
            i += 1
        return seq[:n]
    speeds = [s for s in (2, 4, 1, 5, 3) if s <= max_speed] or [1]
    modes = ["natural", "sleep", "normal"]
    seq = []
    for i in range(n):
        if i % 4 == 3:
            seq.append(("OSC", (i // 4) % 2 ^ 1))
        elif i % 4 == 1:
            seq.append(("MODE", modes[(i // 4) % len(modes)]))
        else:
            seq.append(("SPD", speeds[(i // 2) % len(speeds)]))
    return seq


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def post(port: int, pv: str, value) -> dict:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/write", data=json.dumps({"pv": pv, "value": value}).encode(),
        method="POST", headers={"Content-Type": "application/json", "X-Hestia-User": CLAIM,
                                "Authorization": f"Bearer {SECRET}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return json.loads(e.read() or b"{}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kind", choices=sorted(IOC))
    ap.add_argument("spec", help='one device, e.g. "RMB:FAN1=tuya@<ip>"')
    ap.add_argument("-n", type=int, default=20, help="writes for D3 (20)")
    ap.add_argument("--yes", action="store_true", help="don't ask before writing to the device")
    ap.add_argument("--no-timer-check", action="store_true", help="fan: skip the D9 off/on check")
    args = ap.parse_args()

    script, spec_var, ctl_var, ca_port = IOC[args.kind]
    # Forced, never defaulted: a machine-wide EPICS_CA_ADDR_LIST may point at the real house.
    os.environ.update({spec_var: args.spec, ctl_var: "1", "PYTHONUNBUFFERED": "1",
                       "EPICS_CA_SERVER_PORT": str(ca_port), "EPICS_CAS_INTF_ADDR_LIST": "127.0.0.1",
                       "EPICS_CA_ADDR_LIST": f"127.0.0.1:{ca_port}", "EPICS_CA_AUTO_ADDR_LIST": "no"})
    if "," in args.spec or ";" in args.spec:
        raise SystemExit("one device at a time")
    names = subprocess.run([sys.executable, str(REPO / "ioc" / script), "--list-pvs"], cwd=REPO / "ioc",
                           capture_output=True, text=True, check=True).stdout.split()
    prefix = ":".join(names[0].split(":")[:3])          # HES:<AREA>:<DEV><n>
    area = prefix.split(":")[1]

    if not args.yes:
        print(f"This sends {args.n} writes{' and an off/on' if args.kind == 'fan' else ''} to {args.spec}.")
        if input("Go? [y/N] ").strip().lower() != "y":
            return 1

    work = Path(tempfile.mkdtemp(prefix="hestia-bringup-"))
    ioc_log = work / "ioc.log"
    ioc = subprocess.Popen([sys.executable, str(REPO / "ioc" / script)], cwd=REPO / "ioc",
                           stdout=ioc_log.open("w"), stderr=subprocess.STDOUT)
    sys.path.insert(0, str(REPO / "gateway"))
    import gateway  # noqa: E402  (after the CA environment is set)

    (work / "policy.yaml").write_text(
        f"people:\n  {PERSON}: {{tailscale: {CLAIM}, rooms: [{area}]}}\n", encoding="utf-8")
    gw = gateway.Gateway(policy_path=work / "policy.yaml", db_path=work / "log.db",
                         secrets={"web": SECRET}, names=names, rate_limit=10_000, poll_s=0.5).start()
    srv = gateway.serve(gw, "127.0.0.1", port := free_port())
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def rbv(sig: str):
        return gw._read_now(f"{prefix}:{sig}:RBV")[0]

    results, ok = [], True
    try:
        end = time.time() + 30
        while time.time() < end and not (gw.cache.get(f"{prefix}:STAT", {}).get("connected")
                                         and rbv("PWR") is not None):
            time.sleep(0.25)
        stat = gw._read_now(f"{prefix}:STAT")[0]
        print(f"IOC up, {prefix} STAT={stat!r} (IOC log: {ioc_log})")
        if rbv("PWR") is None:
            raise SystemExit("the IOC never reached the device: see the IOC log")
        sigs = ["PWR", "BRT"] if args.kind == "light" else ["PWR", "SPD", "OSC", "MODE"]
        before = {s: rbv(s) for s in sigs}
        max_speed = int(gw._read_now(f"{prefix}:SPD:MAX")[0] or 5) if args.kind == "fan" else 0
        print("before:", before)

        print(f"\nS3 / D3: {args.n} writes through the gateway, each confirmed by readback within {CONFIRM_S:g} s")
        for i, (sig, value) in enumerate(plan(args.kind, args.n, max_speed), 1):
            t0 = time.monotonic()
            body = post(port, f"{prefix}:{sig}:VAL", value)
            took = time.monotonic() - t0
            good = body.get("verdict") == "confirmed" and took <= CONFIRM_S
            ok &= good
            results.append({"i": i, "pv": sig, "value": value, "verdict": body.get("verdict"),
                            "rbv": body.get("rbv"), "s": round(took, 2), "error": body.get("error")})
            print(f"  {i:2d} {sig:4s} -> {value!s:8s} {body.get('verdict')!s:10s} rbv={body.get('rbv')!s:8s}"
                  f" {took:5.2f} s{'' if good else '   <-- FAIL ' + str(body.get('error') or '')}", flush=True)
            time.sleep(GAP_S)
        times = sorted(r["s"] for r in results)
        n_ok = sum(1 for r in results if r["verdict"] == "confirmed" and r["s"] <= CONFIRM_S)
        print(f"D3: {n_ok}/{len(results)} confirmed within {CONFIRM_S:g} s; median {times[len(times)//2]:.2f} s,"
              f" max {times[-1]:.2f} s -> {'PASS' if n_ok == len(results) else 'FAIL'}")

        if args.kind == "fan" and not args.no_timer_check:
            tmax = gw._read_now(f"{prefix}:TMR:MAX")[0]
            print(f"\nS5 / D9: off, then a remote on; the fan's own timer should read {tmax} h")
            off = post(port, f"{prefix}:PWR:VAL", 0)
            time.sleep(GAP_S)
            on = post(port, f"{prefix}:PWR:VAL", 1)
            print(f"  off: {off.get('verdict')}, on: {on.get('verdict')}")
            # No pause: the IOC is setting the auto-off timer right now, and a Tuya fan serves one
            # connection at a time. This write must still be confirmed (the 2026-12-06 bring-up's bug).
            race = post(port, f"{prefix}:OSC:VAL", 0 if rbv("OSC") else 1)
            ok &= race.get("verdict") == "confirmed"
            print(f"  a write straight after on (while the timer is set): {race.get('verdict')}"
                  f" {race.get('error') or ''}")
            seen, end = None, time.time() + 15
            while time.time() < end:
                seen = rbv("TMR")
                if seen:
                    break
                time.sleep(0.5)
            d9 = seen == tmax
            ok &= d9 and off.get("verdict") == "confirmed" and on.get("verdict") == "confirmed"
            print(f"  TMR:RBV = {seen} h -> D9 {'PASS' if d9 else 'FAIL'}"
                  f"{'' if d9 else ' (0 here may mean DP 22 reads cancel while counting: open risk 1)'}")
            cancel = post(port, f"{prefix}:TMR:VAL", 0)
            print(f"  a remote timer cancel is {cancel.get('verdict')}: {cancel.get('error')}")
            ok &= cancel.get("verdict") == "refused"

        print("\nputting it back:", before)
        for sig in [s for s in sigs if s != "PWR"] + ["PWR"]:
            if before[sig] is not None and rbv(sig) != before[sig]:
                b = post(port, f"{prefix}:{sig}:VAL", before[sig])
                print(f"  {sig} -> {before[sig]}: {b.get('verdict')}")
                time.sleep(GAP_S)
        if args.kind == "fan" and before["PWR"]:
            print(f"  (the fan's own off timer is left at {rbv('TMR')} h, by design; its button cancels it)")
    finally:
        srv.shutdown()
        ioc.terminate()
        try:
            ioc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            ioc.kill()
    out = work / "results.json"
    out.write_text(json.dumps({"spec_kind": args.kind, "results": results}, indent=1), encoding="utf-8")
    print(f"\n{'ALL PASS' if ok else 'SOMETHING FAILED'}; per-write results: {out}")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
