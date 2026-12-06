"""TP-Link Kasa dimmers (KP405 outdoor plug-in dimmer, HS220/KS220/ES20M wall dimmers, ...) over the
LAN with python-kasa. No TP-Link cloud at runtime.

Older firmware speaks Kasa's legacy local protocol and needs nothing. Newer firmware (KLAP) wants the
TP-Link account's login once per session; give it in env, never in git:

    HESTIA_KASA_USERNAME / HESTIA_KASA_PASSWORD    only if the device asks for it

python-kasa is asyncio and holds its connection on the loop that made it, so this driver keeps ONE
private event loop on its own thread and hands every call to it. (asyncio.run per call would build
a new loop each time and strand the connection on the old one.)
"""
from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping

from .base import LightDriver, LightState

TIMEOUT_S = 5.0


class KasaDimmer(LightDriver):
    name = "kasa"

    def __init__(self, host: str, env: Mapping[str, str], tag: str = ""):
        super().__init__(host, env, tag)
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, name=f"kasa-{tag or host}",
                         daemon=True).start()
        self._dev = None
        self._model = ""

    def _run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(TIMEOUT_S)

    def _light(self):
        from kasa import Module
        light = self._dev.modules.get(Module.Light) if self._dev else None
        if light is None or not getattr(light, "is_dimmable", True):
            raise RuntimeError(f"{self._model or self.host} has no dimmable light module")
        return light

    def connect(self) -> None:
        from kasa import Credentials, Discover

        async def go():
            if self._dev is not None:
                try:
                    await self._dev.disconnect()
                except Exception:  # noqa: BLE001 (the old connection is already gone)
                    pass
            user = self.env.get("HESTIA_KASA_USERNAME", "")
            pw = self.env.get("HESTIA_KASA_PASSWORD", "")
            dev = await Discover.discover_single(
                self.host, credentials=Credentials(user, pw) if user and pw else None)
            await dev.update()
            return dev

        self._dev = self._run(go())
        self._model = self._dev.model
        self._light()                     # a plain on/off plug is the wrong driver: say so now

    def read_state(self) -> LightState:
        if self._dev is None:
            return LightState()
        try:
            self._run(self._dev.update())
            return LightState(reachable=True, on=bool(self._dev.is_on),
                              level=int(self._light().brightness))
        except Exception as exc:  # noqa: BLE001 (off the LAN, rebooting, ...)
            return LightState(extra={"error": repr(exc)})

    def set_power(self, on: bool) -> None:
        self._run(self._dev.turn_on() if on else self._dev.turn_off())

    def set_level(self, level: int) -> None:
        self._run(self._light().set_brightness(max(1, min(100, int(level)))))

    def describe(self) -> str:
        return f"kasa {self._model}".strip()
