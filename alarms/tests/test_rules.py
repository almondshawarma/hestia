"""Threshold rules, and the filament-runout rule against what the printer really does in a job.

    python -m pytest alarms/tests
"""
import os
import sys
from pathlib import Path

import pytest

os.environ["HESTIA_PRINTER_AREA"] = "LR"        # forced, so a contributor's env can't move the PVs
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "alarms"), str(ROOT / "ioc")]
from alarm_bot import check, load_rules  # noqa: E402
import printer_ioc  # noqa: E402

EXAMPLE = ROOT / "alarms" / "alarms.example.yaml"
FIL, STAT = "HES:LR:PRINT1:FIL", "HES:LR:PRINT1:STAT"

# One real job from the historian (2026-12-10, 00:08:03 to 05:36:17 UTC), as (seconds, machine_status,
# sub_status, FIL). FIL is 0 for the first 14 min, and drops 4 s before the printer goes idle. The
# historian has no machine_status: 2 (running) is inferred wherever sub_status isn't 0.
REAL_JOB = [
    (0, 2, 3000, 0), (4, 1, 0, 0), (6, 2, 1405, 0), (109, 2, 1066, 0), (111, 2, 2801, 0),
    (131, 2, 1045, 0), (172, 2, 1066, 0), (200, 2, 1045, 0), (210, 2, 2801, 0), (214, 2, 2802, 0),
    (218, 2, 2901, 0), (782, 2, 2801, 0), (800, 2, 1045, 0), (829, 2, 1066, 0), (833, 2, 1066, 1),
    (835, 2, 2075, 1), (19690, 2, 2075, 0), (19694, 1, 0, 0),
]


def runout_rule():
    return next(r for r in load_rules(str(EXAMPLE)) if r.name == "printer-filament-runout")


def replay(rule, timeline, end, step=3.0):
    """Poll `rule` every `step` s (the bot's interval) over the timeline; return the (t, edge) list."""
    edges, t = [], 0.0
    while t <= end:
        _, machine, sub, fil = [row for row in timeline if row[0] <= t][-1]
        pvs = {FIL: fil, STAT: printer_ioc.state_word(machine, sub).encode()}   # CA strings are bytes
        edge, _ = check(rule, pvs.__getitem__, t)
        if edge:
            edges.append((t, edge))
        t += step
    return edges


def test_a_real_finished_job_never_alarms():
    assert replay(runout_rule(), REAL_JOB, end=19694 + 3600) == []


def test_without_the_quiet_states_the_same_job_does_alarm():
    """The bug, so the replay above is known to be able to fail."""
    rule = runout_rule()
    rule.unless_pv = ""
    assert [e for _, e in replay(rule, REAL_JOB, end=19694 + 3600)] == ["fire", "clear", "fire"]


@pytest.mark.parametrize("after", [
    (2, 2075),      # keeps printing
    (2, 2502),      # pauses itself
    (2, 2599),      # pauses with a code we've never seen
])
def test_filament_lost_mid_print_alarms_once_within_30_s(after):
    lost = 5000
    timeline = REAL_JOB[:-2] + [(lost, 2, 2075, 0), (lost + 5, *after, 0)]
    edges = replay(runout_rule(), timeline, end=lost + 3600)
    assert [e for _, e in edges] == ["fire"]
    assert lost + 15 <= edges[0][0] <= lost + 30


def test_the_quiet_states_are_ones_the_ioc_can_report():
    """A typo here would bring the false alarm back."""
    unmapped = {"state:2/1066"}
    assert runout_rule().unless_in - unmapped <= set(printer_ioc.STATES)
    assert printer_ioc.state_word(2, 1066) in unmapped     # mapped now? use its word in the rule


@pytest.mark.parametrize("unless", ["idle", "{pv: X}", "{in: [idle]}", "{pv: X, in: idle}"])
def test_a_malformed_unless_drops_the_rule_with_a_message(tmp_path, capsys, unless):
    f = tmp_path / "a.yaml"
    f.write_text(f'rules:\n  - {{name: r, pv: P, when: "== 0", unless: {unless}}}\n')
    assert load_rules(str(f)) == []
    assert "'unless' needs" in capsys.readouterr().out


def test_the_other_example_rules_are_unchanged():
    rules = {r.name: r for r in load_rules(str(EXAMPLE))}
    assert len(rules) == 5
    assert [n for n, r in rules.items() if r.unless_pv] == ["printer-filament-runout"]


def test_an_invalid_reading_neither_fires_nor_clears():
    """A silent printer's last values are kept, marked INVALID: they aren't news."""
    from types import SimpleNamespace as NS
    from alarm_bot import fresh
    assert fresh(NS(data=[7.0], metadata=NS(severity=1))) == [7.0]
    with pytest.raises(ValueError):
        fresh(NS(data=[7.0], metadata=NS(severity=3)))
