"""Samsung Tizen TV driver (2016+ sets): four local channels behind one TVDriver, no Samsung cloud.

Verified live on a UN50U8000HDXZA (2026 Crystal UHD, Tizen 9) on 2026-12-04:

  channel           port   what it gives us
  ----------------  -----  --------------------------------------------------------------------
  IP Control        1516   JSON-RPC over HTTPS. Power, absolute volume, mute, input (set + last-
                           known readback), remote keys, picture mode. Must be enabled on the TV:
                           Settings > Connections > Network > Expert Settings > IP Remote.
                           Pairing: `createAccessToken` pops "Allow?" on the TV, the token persists.
  REST              8001   GET /api/v2/ gives PowerState (on|standby). GET
                           /api/v2/applications/<tizen id> gives running/visible (404 = not
                           installed), which is our foreground-app readback.
  DIAL              8080   POST /ws/app/<DIAL name> launches an app (201 in ~0.1 s, visible in
                           ~1.5 s). The WebSocket `run_app` is a no-op on 2022+ firmware.
  WebSocket remote  8002   Raw KEY_* codes (needs the optional `samsungtvws`); escape hatch only.

Gotchas we paid for:
  * IP Control answers an EMPTY 400 to any request carrying extra headers (urllib adds User-Agent,
    Accept-Encoding, Connection). Send exactly Accept, Content-Type, Content-Length.
  * With "Power On with Mobile" on, every port stays open in standby, so "port open" means
    nothing about the panel. Power truth is REST PowerState / IP Control powerControl.
  * inputSourceControl's readback is the LAST external input, not what's on screen (it reads
    "HDMI2" on the home screen and inside YouTube). Switching to an input with nothing powered on
    it is refused (-32002), and the WebSocket KEY_HDMIx is silently ignored.
  * pictureMode tracks the screen: "Gen_327705" on the home screen (also documented by
    TheFab21/ha-samsungtv-smart), the user's mode (e.g. "Eco") in an app. Two data points so far.

Config (env, keep tokens out of git):
    HESTIA_TV_MAC           MAC for the Wake-on-LAN fallback (power-on when IP Control can't reach)
    HESTIA_TV_TOKEN_FILE    WebSocket pairing token             default ./.tv_token
    HESTIA_TV_IPC_TOKEN_FILE IP Control pairing token           default <dir of the above>/.tv_ipc_token
    HESTIA_TV_NAME          client name on the WebSocket prompt  default "Hestia"
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import threading
import urllib.error
import urllib.request
from collections.abc import Mapping

from .base import Cap, Quality, Refused, TVDriver, TVState, Unsupported

IPC_PORT = 1516          # 2020+ sets; 2019 and older used 1515
REST_PORT = 8001
DIAL_PORT = 8080
WS_PORT = 8002
PAIR_TIMEOUT = 60        # seconds to wait for someone to press "Allow" on the TV

# display name -> (Tizen app id for the REST readback, DIAL name for launching or None).
# DIAL names verified by GET /ws/app/<name> on the reference set; Spotify registers no DIAL name.
APPS = {
    "YouTube":     ("111299001912", "YouTube"),
    "Netflix":     ("3201907018807", "Netflix"),
    "Prime Video": ("3201910019365", "AmazonInstantVideo"),
    "Disney+":     ("3201901017640", "DisneyPlus"),
    "Hulu":        ("3201601007625", "Hulu"),
    "Spotify":     ("3201606009684", None),
}

# brand-neutral key -> IP Control remoteKey
_KEYS = {"power": "power", "home": "firstScreen", "back": "return", "up": "cursorUp",
         "down": "cursorDn", "left": "cursorLeft", "right": "cursorRight", "enter": "enter",
         "play": "play", "pause": "pause", "stop": "stop", "menu": "menu", "exit": "exit"}

# the same keys as WebSocket remote codes (fallback when IP Control is off)
_WS_KEYS = {"power": "KEY_POWER", "home": "KEY_HOME", "back": "KEY_RETURN", "up": "KEY_UP",
            "down": "KEY_DOWN", "left": "KEY_LEFT", "right": "KEY_RIGHT", "enter": "KEY_ENTER",
            "play": "KEY_PLAY", "pause": "KEY_PAUSE", "stop": "KEY_STOP", "menu": "KEY_MENU",
            "exit": "KEY_EXIT"}

_HOME_PICTURE_MODES = {"Gen_327705"}

# IP Control error codes
_UNAUTHORIZED = (-32010,)
_REFUSED = (-32000, -32002, -32003)
_NOT_FOUND = (-32601, -32001)


class IPControlError(Exception):
    def __init__(self, method: str, code, message: str):
        super().__init__(f"{method}: {code} {message}")
        self.code = code


class IPControl:
    """Minimal Samsung IP Control client (JSON-RPC 2.0 over HTTPS, self-signed cert)."""

    def __init__(self, host: str, token_file: str, port: int = IPC_PORT):
        self.host, self.port, self.token_file = host, port, token_file
        self._ctx = ssl.create_default_context()
        self._ctx.check_hostname = False
        self._ctx.verify_mode = ssl.CERT_NONE   # the TV's cert is self-signed; LAN only

    @property
    def token(self) -> str:
        try:
            with open(self.token_file, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    def pair(self) -> None:
        """Pop the on-screen prompt and store the token. Blocks until accepted or timeout."""
        result = self.call("createAccessToken", auth=False, timeout=PAIR_TIMEOUT)
        token = result.get("AccessToken")
        if not token:
            raise IPControlError("createAccessToken", None, f"no token in {result!r}")
        os.makedirs(os.path.dirname(os.path.abspath(self.token_file)), exist_ok=True)
        with open(self.token_file, "w", encoding="utf-8") as f:
            f.write(token)

    def call(self, method: str, params: dict | None = None, *, auth: bool = True,
             timeout: float = 4.0) -> dict:
        body: dict = {"jsonrpc": "2.0", "id": 1, "method": method}
        if auth:
            body["params"] = {"AccessToken": self.token, **(params or {})}
        elif params:
            body["params"] = params
        payload = json.dumps(body).encode()
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=self._ctx)
        try:
            # Exactly these headers: anything extra gets an empty 400 (see module docstring).
            conn.putrequest("POST", "/", skip_accept_encoding=True)
            conn.putheader("Accept", "application/json")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(payload)))
            conn.endheaders()
            conn.send(payload)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", "replace")
        finally:
            conn.close()
        if not raw:
            raise IPControlError(method, resp.status, "empty HTTP response")
        data = json.loads(raw)
        err = data.get("error")
        if err is None and "code" in data and "result" not in data:   # the TV's flat error form
            err = data
        if err is not None:
            raise IPControlError(method, err.get("code"), str(err.get("message", err)))
        result = data.get("result")
        return result if isinstance(result, dict) else {}


class SamsungTizen(TVDriver):
    name = "samsung-tizen"

    def __init__(self, host: str, env: Mapping[str, str]):
        super().__init__(host, env)
        self.mac = env.get("HESTIA_TV_MAC", "")
        self.ws_token_file = env.get("HESTIA_TV_TOKEN_FILE", os.path.join(os.getcwd(), ".tv_token"))
        self.ipc_token_file = env.get("HESTIA_TV_IPC_TOKEN_FILE",
                                      os.path.join(os.path.dirname(self.ws_token_file), ".tv_ipc_token"))
        self.client_name = env.get("HESTIA_TV_NAME", "Hestia")
        self.ipc = IPControl(host, self.ipc_token_file)
        self.model = ""
        self._installed: dict[str, tuple[str, str | None]] = {}   # name -> (tizen id, dial name)
        self._ws = None
        self._ws_lock = threading.Lock()

    # --- small HTTP helpers --------------------------------------------------------------------
    def _rest(self, path: str, timeout: float = 2.0) -> dict:
        with urllib.request.urlopen(f"http://{self.host}:{REST_PORT}{path}", timeout=timeout) as r:
            return json.loads(r.read())

    def _dial_registered(self, dial_name: str) -> bool:
        try:
            with urllib.request.urlopen(f"http://{self.host}:{DIAL_PORT}/ws/app/{dial_name}", timeout=2):
                return True
        except (urllib.error.URLError, OSError):
            return False

    # --- lifecycle ----------------------------------------------------------------------------
    def connect(self) -> None:
        info = self._rest("/api/v2/")["device"]     # raises if the TV isn't on the LAN
        self.model = info.get("modelName", "")
        caps = {Cap.POWER: Quality.EXACT, Cap.APP: Quality.EXACT}

        # IP Control: pair on first use (needs someone at the TV), then probe what answers.
        try:
            if not self.ipc.token:
                print(f"[tv:samsung] pairing IP Control: accept the prompt on the TV "
                      f"(waiting {PAIR_TIMEOUT}s)", flush=True)
                self.ipc.pair()
            self.ipc.call("getTVStates")
            caps.update({Cap.VOLUME: Quality.EXACT, Cap.MUTE: Quality.EXACT,
                         Cap.INPUT: Quality.LAST, Cap.KEYS: Quality.NONE})
        except (IPControlError, OSError) as exc:
            print(f"[tv:samsung] IP Control unavailable ({exc}); enable Settings > Connections > "
                  "Network > Expert Settings > IP Remote. Volume/mute/input disabled.", flush=True)
            if self._ws_available():
                caps[Cap.KEYS] = Quality.NONE

        # Apps: installed (REST answers, not 404) and launchable (DIAL name registered).
        self._installed = {}
        for name, (app_id, dial) in APPS.items():
            try:
                self._rest(f"/api/v2/applications/{app_id}")
            except (urllib.error.URLError, OSError):
                continue
            self._installed[name] = (app_id, dial if dial and self._dial_registered(dial) else None)
        self.caps = caps

    def describe(self) -> str:
        return f"{self.name} {self.model}".strip()

    def apps(self) -> list[str]:
        return [n for n, (_id, dial) in self._installed.items() if dial]

    def read_state(self) -> TVState:
        st = TVState()
        try:
            power = self._rest("/api/v2/")["device"].get("PowerState")
        except (urllib.error.URLError, OSError, KeyError, ValueError):
            return st                                   # reachable=False
        st.reachable = True
        st.power = power == "on" if power else None
        st.extra["PowerState"] = power

        if Cap.VOLUME in self.caps:
            try:
                tv = self.ipc.call("getTVStates")
                st.volume = tv.get("volume")
                st.mute = {"muteOn": True, "muteOff": False}.get(tv.get("mute", ""))
                st.extra["pictureMode"] = tv.get("pictureMode")
                st.input = self.ipc.call("inputSourceControl").get("inputSource")
            except (IPControlError, OSError) as exc:
                st.extra["ipc_error"] = str(exc)        # standby can refuse some reads; keep going

        if st.power:
            for name, (app_id, _dial) in self._installed.items():
                try:
                    if self._rest(f"/api/v2/applications/{app_id}").get("visible"):
                        st.app = name
                        break
                except (urllib.error.URLError, OSError, ValueError):
                    pass
            if st.extra.get("pictureMode") in _HOME_PICTURE_MODES and st.app is None:
                st.screen = "home"
        return st

    # --- commands -----------------------------------------------------------------------------
    def set_power(self, on: bool) -> None:
        try:
            self.ipc.call("powerControl", {"power": "powerOn" if on else "powerOff"})
            return
        except (IPControlError, OSError) as exc:
            if not on:
                raise
            if not self.mac:
                raise Refused(f"power on failed ({exc}) and no HESTIA_TV_MAC for Wake-on-LAN") from exc
        _send_wol(self.mac)          # deep-off TV: IP Control is down, fall back to the magic packet

    def set_volume(self, level: int) -> None:
        self._ipc_cmd("directVolumeControl", {"volume": max(0, min(100, int(level)))})

    def set_mute(self, muted: bool) -> None:
        self._ipc_cmd("muteControl", {"mute": "muteOn" if muted else "muteOff"})

    def set_input(self, name: str) -> None:
        src = name.strip().upper().replace(" ", "")
        if src == "HOME":
            return self.send_key("home")
        try:
            self._ipc_cmd("inputSourceControl", {"inputSource": src})
        except Refused as exc:
            raise Refused(f"TV refused input {src}: is the device on that port powered on?") from exc

    def launch_app(self, name: str, payload: str = "") -> None:
        match = next((n for n in self._installed if n.lower() == name.strip().lower()), None)
        if match is None:
            raise Unsupported(f"app {name!r} not installed (launchable: {', '.join(self.apps())})")
        dial = self._installed[match][1]
        if not dial:
            raise Unsupported(f"{match} has no DIAL launch on this TV")
        req = urllib.request.Request(
            f"http://{self.host}:{DIAL_PORT}/ws/app/{dial}", data=payload.encode(), method="POST",
            headers={"Content-Type": "text/plain; charset=utf-8",
                     "Origin": "https://www.youtube.com" if dial == "YouTube" else f"http://{self.host}"})
        with urllib.request.urlopen(req, timeout=8) as r:
            if r.status not in (200, 201):
                raise Refused(f"DIAL launch of {match} answered {r.status}")

    def send_key(self, key: str) -> None:
        k = key.strip()
        if k.upper().startswith("KEY_"):            # raw Samsung code: WebSocket escape hatch
            return self._ws_key(k.upper())
        code = _KEYS.get(k.lower())
        if code is None:
            raise Unsupported(f"key {key!r} (generic keys: {', '.join(_KEYS)}; or a raw KEY_* code)")
        if Cap.VOLUME not in self.caps:              # IP Control off: same key over the WebSocket
            return self._ws_key(_WS_KEYS[k.lower()])
        self._ipc_cmd("remoteKeyControl", {"remoteKey": code})

    # --- internals ----------------------------------------------------------------------------
    def _ipc_cmd(self, method: str, params: dict) -> None:
        try:
            self.ipc.call(method, params)
        except IPControlError as exc:
            if exc.code in _UNAUTHORIZED:
                raise Refused(f"IP Control token rejected; delete {self.ipc_token_file} and restart "
                              "to re-pair (someone must accept the prompt on the TV)") from exc
            if exc.code in _REFUSED:
                raise Refused(str(exc)) from exc
            if exc.code in _NOT_FOUND:
                raise Unsupported(str(exc)) from exc
            raise

    def _ws_available(self) -> bool:
        try:
            import samsungtvws  # noqa: F401
            return True
        except ImportError:
            return False

    def _ws_key(self, key: str) -> None:
        try:
            from samsungtvws import SamsungTVWS
        except ImportError as exc:
            raise Unsupported("raw KEY_* codes need `pip install samsungtvws`") from exc
        with self._ws_lock:
            try:
                if self._ws is None:
                    self._ws = SamsungTVWS(host=self.host, port=WS_PORT, token_file=self.ws_token_file,
                                           name=self.client_name, timeout=10)
                self._ws.send_key(key)
            except Exception:
                self._ws = None                      # reconnect next time
                raise


def _send_wol(mac: str) -> None:
    """Broadcast a Wake-on-LAN magic packet (no extra dependency)."""
    hexmac = mac.replace(":", "").replace("-", "").strip()
    if len(hexmac) != 12:
        raise ValueError(f"bad MAC {mac!r}")
    packet = b"\xff" * 6 + bytes.fromhex(hexmac) * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(packet, ("255.255.255.255", 9))
