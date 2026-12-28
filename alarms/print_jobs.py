"""Say when a print ends, and how (docs/design/printer-jobs.md, P11).

The CC2 has codes for "complete" and "stopped", but each lasts under 0.1 s, so polling almost never sees
one: a job goes from running to idle, and the file name and task id are cleared (measured, §8 Q4). So
the end of a job is the change from running to not running, held for `settle_s`, because a job also
blips idle for ~2 s just after it starts.

JobWatch only decides THAT a job ended and collects what was seen. how_it_ended() decides what to
call it.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# STAT words (ioc/printer_ioc.py STATES) that mean no job is running any more. Anything else, a code
# nobody has mapped included, counts as still running: a late message beats a wrong one.
OVER = frozenset({"idle", "complete", "stopped", "error"})
SIGNALS = ("STAT", "JOB", "PROG", "LAYER", "LAYERS", "NOZ:RBV")


@dataclass(frozen=True)
class JobEnd:
    """What was seen of a job that just ended."""
    name: str
    seen: frozenset[str]            # every STAT word during the job, and after it until it settled
    progress: float                 # PROG now, after the end: 100 if it finished, 0 if it was stopped
    last_progress: float            # PROG the last time the job was still running (often 99)
    layer: int                      # the last one it was on (a stop resets LAYER too)
    layers: int                     # 0 when the printer doesn't say (the real one often doesn't)
    seconds: float | None           # None when we weren't watching from the start


OUTCOMES = {                        # what how_it_ended() may return -> (title, severity)
    "finished": ("Print finished", "info"),
    "stopped": ("Print stopped early", "warning"),
    "failed": ("Print failed", "warning"),
    "ended": ("Print ended", "info"),
}


def how_it_ended(end: JobEnd) -> str:
    """Name the outcome: "finished", "stopped", "failed", or "ended" when it can't be told.

    TODO(Aman): the 5-10 lines that decide. "ended" is a safe stand-in: the message already goes out
    with the progress and a picture, it just doesn't claim an outcome. What's known:
      * A finished job (12 of 12 in the historian): end.progress is 100, last_progress is 99 or 100.
      * A stopped job (3 of 3, 2026-12-28): end.progress is 0, last_progress is wherever it had got to.
        "stopping" lasted 1 to 9 s, so it's usually in end.seen but polling every 3 s can miss it.
        "stopped" lasted under 0.1 s: don't count on it.
      * "error" in end.seen means the printer reported a fault. It may still have reached 100.
    So: which signal wins when two disagree? Calling a failed print "finished" costs more than
    calling a finished one "ended".
    The tests for this are waiting in tests/test_print_jobs.py and run once it's written.
    """
    return "ended"


def _duration(seconds: float) -> str:
    h, m = divmod(round(seconds / 60), 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def describe(end: JobEnd) -> tuple[str, str, str]:
    """(title, message, severity) for the notifier."""
    title, severity = OUTCOMES[how_it_ended(end)]
    # how far it got: a stop resets PROG to 0, and a finish takes it from 99 to 100
    bits = [f"`{end.name.replace('`', '')}`", f"{max(end.progress, end.last_progress):.0f} %"]
    if end.layer:
        bits.append(f"layer {end.layer}" + (f" of {end.layers}" if end.layers else ""))
    if end.seconds is not None:
        bits.append(f"took {_duration(end.seconds)}")
    return title, " · ".join(bits), severity


@dataclass
class _Running:
    name: str
    began: float | None
    seen: set[str] = field(default_factory=set)
    last_progress: float = 0.0
    layer: float = 0
    layers: float = 0


class JobWatch:
    """Follow one printer's jobs. `step(read, now)` returns a JobEnd once per job, when it ends;
    `read(pv)` returns a number or text and may raise (the caller skips that poll)."""

    def __init__(self, device: str, settle_s: float = 10.0):
        self.device, self.settle_s = device, settle_s
        self.pvs = [f"{device}:{s}" for s in SIGNALS]
        self._job: _Running | None = None
        self._over_since: float | None = None
        self._watched_idle = False          # seen between jobs, so the next start is a real start

    def step(self, read, now: float) -> JobEnd | None:
        stat, name, progress, layer, layers, nozzle = (read(pv) for pv in self.pvs)
        if nozzle <= 0:
            # The IOC has just restarted and still serves its defaults: STAT "idle" and 0.0 degC.
            # No real nozzle reads 0, so this is "no data yet", not a printer that went idle.
            self._over_since = None
            return None
        if stat not in OVER:
            self._over_since = None
            if self._job is None and name:   # no file name: manual leveling or a filament change
                self._job = _Running(name, now if self._watched_idle else None)
            if self._job:
                self._job.seen.add(stat)
                # Only ever the latest value, never a maximum: PROG still reads 100 from the job
                # before when a new one starts.
                self._job.last_progress = progress
                self._job.layer, self._job.layers = layer, layers
            return None
        self._watched_idle = True
        job = self._job
        if job is None:
            return None
        job.seen.add(stat)
        if self._over_since is None:
            self._over_since = now
        if now - self._over_since < self.settle_s:
            return None
        self._job, over_since, self._over_since = None, self._over_since, None
        return JobEnd(job.name, frozenset(job.seen), progress, job.last_progress,
                      int(layer or job.layer), int(layers or job.layers),
                      None if job.began is None else over_since - job.began)
