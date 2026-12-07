"""The catalog is the house: every PV an IOC serves is one the gateway knows (and the watcher shows).

Channel Access can't list a server's PVs, so the gateway's catalog comes from each IOC module's
pv_table(). That's only "every PV" while pv_table() equals what main() actually serves, and while
every IOC in ioc/ is on the gateway's list. These tests keep both true, and keep the watcher's
PV -> IOC grouping (web/pvdash/pv_web.py) honest against the same source.
"""
import importlib
import os
import sys

import pytest

import gateway
from conftest import REPO

sys.path.insert(0, str(REPO / "web" / "pvdash"))
import pv_web  # noqa: E402  (stdlib only: no Channel Access client comes with it)


def served_pvdb(mod: str, sim: bool) -> dict:
    """The PV database `python ioc/<mod>.py [--sim]` would serve, built the way its main() does."""
    m = importlib.import_module(mod)
    if mod == "puck_ioc":
        return m.build_pucks()[1]                       # (routes, pvdb)
    if mod == "switch_ioc":
        return m.build()[1]                             # (routes, pvdb)
    if mod in ("printer_ioc", "tv_ioc"):
        return m.build()[0]                             # (pvdb, group)
    if mod in ("light_ioc", "fan_ioc"):                 # devices from HESTIA_LIGHTS / HESTIA_FANS
        control = sim or os.environ.get(f"HESTIA_{mod[:-4].upper()}_CONTROL") == "1"
        return m.build(m.specs_from_env(sim), control=control)[0]   # (pvdb, groups)
    raise AssertionError(f"{mod}: no recipe for building its pvdb; add one here")


def test_every_ioc_is_in_the_catalog():
    on_disk = {p.stem for p in (REPO / "ioc").glob("*_ioc.py")}
    assert on_disk == set(gateway.IOC_MODULES), \
        "an IOC in ioc/ isn't on gateway.IOC_MODULES (or vice versa): its PVs would be invisible"


@pytest.mark.parametrize("sim", [True, False], ids=["sim", "deployed"])
@pytest.mark.parametrize("mod", gateway.IOC_MODULES)
def test_pv_table_is_what_the_ioc_serves(mod, sim):
    served = set(served_pvdb(mod, sim))
    table = importlib.import_module(mod).pv_table()
    assert len(table) == len(set(table)), f"{mod}.pv_table() lists a PV twice"
    assert set(table) == served, (f"{mod}: pv_table() != the served pvdb; "
                                  f"missing {sorted(served - set(table))[:5]}, "
                                  f"extra {sorted(set(table) - served)[:5]}")


@pytest.mark.parametrize("mod", gateway.IOC_MODULES)
def test_watcher_groups_each_pv_under_its_ioc(mod):
    ioc = mod.removesuffix("_ioc")
    wrong = {pv: pv_web.ioc_of(pv) for pv in importlib.import_module(mod).pv_table()
             if pv_web.ioc_of(pv) != ioc}
    assert not wrong, f"the watcher would file these under the wrong IOC: {dict(list(wrong.items())[:5])}"
