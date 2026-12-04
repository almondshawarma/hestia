"""Vendor drivers for Hestia IOCs, one sub-package per device class (EPICS's asyn split).

An IOC (e.g. tv_ioc.py) owns the PVs and the control discipline: setpoint/readback pairs, write
gating, alarm severities. A driver owns one vendor's protocol. Supporting a new brand means writing
a new driver, not a new IOC.
"""
