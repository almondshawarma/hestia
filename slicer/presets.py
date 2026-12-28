"""Write out each preset in full, from the profiles inside the pinned slicer.

    python presets.py <the slicer's profiles folder> <our presets folder> <output folder>

The slicer's command line reads a profile as if it were complete. Elegoo's aren't: each lists what it
changes and names a parent (`inherits`), and everything else silently becomes a default (111 settings
for one PLA+ profile; docs/design/printer-jobs.md §8). So the image build follows the parents and
writes every value down.

Ours (presets/*.json) are short: which three of the slicer's profiles, the build plate, anything we
`change`, and what the G-code must then say (`nozzle`, `bed`, `expect`), which the gateway checks.
Elegoo's files stay out of this repo: ElegooSlicer is AGPL-3.0, this repo is MIT.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

PARTS = ("machine", "process", "filament")


def index(profiles: Path) -> dict[tuple[str, str], list[dict]]:
    found: dict[tuple[str, str], list[dict]] = {}
    for f in sorted(profiles.rglob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") in PARTS and d.get("name"):
            found.setdefault((d["type"], d["name"]), []).append(d)
    return found


def flatten(found: dict, part: str, name: str) -> dict:
    """The named profile with everything it inherits. Any surprise stops the build."""
    chain: list[dict] = []
    while name:
        hits = found.get((part, name), [])
        if len(hits) != 1:
            raise SystemExit(f"{len(hits)} {part} profiles are called {name!r}; expected one")
        d = hits[0]
        if d in chain or "include" in d:
            raise SystemExit(f"{part} profile {name!r} loops or uses `include`, which this can't follow")
        chain.append(d)
        name = d.get("inherits", "")
    out: dict = {}
    for d in reversed(chain):
        out.update(d)
    out["inherits"] = ""
    return out


def build(found: dict, ours: dict) -> dict[str, dict]:
    full = {part: flatten(found, part, ours[part]) for part in PARTS}
    for part in ("process", "filament"):
        fits = full[part].get("compatible_printers") or []
        if fits and ours["machine"] not in fits:
            raise SystemExit(f"{ours[part]!r} isn't made for {ours['machine']!r}")
    for key, value in ours.get("change", {}).items():
        where = [part for part in PARTS if key in full[part]]
        if len(where) != 1:
            raise SystemExit(f"change.{key}: in {where or 'no profile'}; expected exactly one")
        full[where[0]][key] = value
    return full


def main(profiles: str, ours: str, out: str) -> None:
    found = index(Path(profiles))
    files = sorted(Path(ours).glob("*.json"))
    if not files:
        raise SystemExit(f"no presets in {ours}")
    for f in files:
        folder = Path(out) / f.stem
        folder.mkdir(parents=True, exist_ok=True)
        spec = json.loads(f.read_text(encoding="utf-8"))
        full = build(found, spec)
        for part, d in full.items():
            (folder / f"{part}.json").write_text(json.dumps(d, indent=1, sort_keys=True), encoding="utf-8")
        (folder / "plate").write_text(spec["plate"], encoding="utf-8")
        print(f"[presets] {f.stem}: " + ", ".join(f"{p} {len(d)}" for p, d in full.items()) + " settings")


if __name__ == "__main__":
    main(*sys.argv[1:4])
