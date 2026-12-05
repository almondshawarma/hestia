"""Pacing and rate limiting: the gateway's equipment protection (design R5, R6, R14).

A Lane is one first-in-first-out queue with a minimum gap between the START of one put and the
next. Every front-end's switch writes go through one lane, so two servos on one plate's 5 V rail
can't be told to move together (the ESP32 browns out). This is the SECOND layer: R15 puts the first
in the plate's firmware, which is where ITER keeps equipment protection.

The lane only paces the put itself. Waiting for the readback happens in the caller's thread, so a
slow device doesn't stretch the gap for the writes behind it.
"""
from __future__ import annotations

import collections
import queue
import threading
import time
from concurrent.futures import Future
from typing import Callable


class Lane:
    def __init__(self, name: str, gap_s: float):
        self.name, self.gap_s = name, float(gap_s)
        self._q: queue.Queue = queue.Queue()
        self._last_start = float("-inf")
        self._head_since: float | None = None      # when the item being waited on was queued
        self.starts: list[float] = []               # put start times (monotonic), for tests/health
        threading.Thread(target=self._run, name=f"lane-{name}", daemon=True).start()

    def submit(self, fn: Callable[[], object]) -> Future:
        fut: Future = Future()
        self._q.put((time.monotonic(), fn, fut))
        return fut

    def depth(self) -> int:
        return self._q.qsize()

    def head_age(self) -> float:
        """How long the item now being paced has waited, 0 when idle (health: a stuck worker)."""
        return 0.0 if self._head_since is None else time.monotonic() - self._head_since

    def _run(self) -> None:
        while True:
            queued_at, fn, fut = self._q.get()
            self._head_since = queued_at
            try:
                wait = self.gap_s - (time.monotonic() - self._last_start)
                if wait > 0:
                    time.sleep(wait)
                self._last_start = time.monotonic()
                self.starts.append(self._last_start)
                del self.starts[:-100]
                fut.set_result(fn())
            except BaseException as exc:  # noqa: BLE001 (the worker must survive any one write)
                fut.set_exception(exc)
            finally:
                self._head_since = None


class RateLimiter:
    """R14: refuse a person's writes past `limit` per `window_s` seconds, so an automation or an
    MCP retry loop can't flap a servo. One instance is shared by every front-end, keyed by person
    name, and it's called from many HTTP threads at once.
    """

    def __init__(self, limit: int = 20, window_s: float = 60.0):
        self.limit, self.window_s = int(limit), float(window_s)
        self._lock = threading.Lock()
        self._seen: dict[str, collections.deque] = collections.defaultdict(collections.deque)

    def allow(self, person: str, now: float) -> bool:
        """True if `person` may write now, and count this write against them; False to refuse.
        `now` is time.monotonic() seconds (passed in so tests can drive the clock).

        A sliding log: each person's deque holds the times of the writes they were ALLOWED in the
        last `window_s` seconds. So "never more than `limit` in any window" is exact, with no burst
        at a fixed minute boundary (a fixed window would let 2 x limit through in a second either
        side of it). Refused attempts aren't counted: the limit is on actuations, which is what
        wears a servo, and someone who hits it gets back in as soon as their oldest write ages out.
        Every refusal is still in the changelog, so a hammering loop is visible there. Memory
        stays at most `limit` timestamps per person.
        """
        with self._lock:
            seen = self._seen[person]
            while seen and now - seen[0] >= self.window_s:   # aged out of the window
                seen.popleft()
            if len(seen) >= self.limit:
                return False
            seen.append(now)
            return True
