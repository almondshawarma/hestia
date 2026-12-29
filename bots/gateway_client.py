"""A front-end's client for the Hestia write gateway (gateway/gateway.py). Stdlib only.

The bot and the MCP read and write PVs ONLY through this: the gateway applies the policy, paces the
hardware, waits for the readback and logs who did what. A front-end holds no Channel Access client.

    gw = GatewayClient("bot")                 # HESTIA_GATEWAY_URL, HESTIA_GW_SECRET_BOT
    gw.write(user="123456789", pv="HES:LR:SW:LIGHT:VAL", value=1)
    -> {"ok": True, "verdict": "confirmed", "rbv": 1, ...}

`user` is how this front-end names the person: a Discord user id for the bot, the person's own
token for the MCP. Every call raises GatewayDown if the gateway can't be reached.
"""
from __future__ import annotations

import http.client
import json
import os
from urllib.parse import quote, urlparse

CONNECT_S = 1.5        # "control unavailable" must show within 2 s (design R11)
ANSWER_S = 90.0        # a switch write can wait out a queue of others, 3 s apart, plus its readback
START_S = 300.0        # approving a print waits for its upload, the light's warning and the printer's word
SLICE_S = 360.0        # preparing a print waits for the slicer (at most 330 s), then a bed picture


class GatewayDown(Exception):
    """The gateway can't be reached: control is unavailable."""


class GatewayClient:
    def __init__(self, frontend: str, url: str | None = None, secret: str | None = None):
        self.url = urlparse(url or os.environ.get("HESTIA_GATEWAY_URL", "http://127.0.0.1:8098"))
        self.secret = secret if secret is not None else \
            os.environ.get(f"HESTIA_GW_SECRET_{frontend.upper()}", "")

    def _call(self, method: str, path: str, user: str | None, body: dict | None = None,
              via: str | None = None, answer_s: float = ANSWER_S):
        conn = http.client.HTTPConnection(self.url.hostname or "127.0.0.1", self.url.port or 80,
                                          timeout=CONNECT_S)
        try:
            try:
                conn.connect()
            except OSError as exc:
                raise GatewayDown(str(exc)) from None
            conn.sock.settimeout(answer_s)
            headers = {"Authorization": f"Bearer {self.secret}", "Content-Type": "application/json"}
            if user:
                headers["X-Hestia-User"] = str(user)
            if via is not None:                 # remote MCP: the Tailscale login serve reported
                headers["X-Hestia-Tailscale"] = via
            conn.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
            r = conn.getresponse()
            return r.status, json.loads(r.read() or b"{}")
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise GatewayDown(str(exc)) from None
        finally:
            conn.close()

    def _request(self, method: str, path: str, user: str | None, via: str | None = None) -> bytes | None:
        """The raw body of a 200, or None."""
        conn = http.client.HTTPConnection(self.url.hostname or "127.0.0.1", self.url.port or 80,
                                          timeout=10.0)
        try:
            headers = {"Authorization": f"Bearer {self.secret}"}
            if user:
                headers["X-Hestia-User"] = str(user)
            if via is not None:
                headers["X-Hestia-Tailscale"] = via
            conn.request(method, path, headers=headers)
            r = conn.getresponse()
            data = r.read()
            return data if r.status == 200 else None
        except (OSError, http.client.HTTPException) as exc:
            raise GatewayDown(str(exc)) from None
        finally:
            conn.close()

    def write(self, user, pv: str, value, via: str | None = None) -> dict:
        """-> {ok, verdict: confirmed|unconfirmed|sent|refused|error, rbv?, error}"""
        _, body = self._call("POST", "/write", user, {"pv": pv, "value": value}, via)
        return body

    def pvs(self, user, names: list[str] | None = None, via: str | None = None) -> dict:
        """-> {pvs: {name: {value, units, severity, connected, ts}}, writable: [...]}, filtered
        to what this person may see. A name they may not see is simply absent."""
        q = f"?names={quote(','.join(names))}" if names else ""
        code, body = self._call("GET", f"/pvs{q}", user, via=via)
        if code != 200:
            raise GatewayDown(body.get("error") or f"HTTP {code}")
        return body

    def whoami(self, user, via: str | None = None) -> dict:
        """-> {person, owner, rooms, known}"""
        return self._call("GET", "/whoami", user, via=via)[1]

    def screenshot(self, user, tv: str = "HES:LR:TV1", via: str | None = None) -> tuple[bytes | None, dict]:
        """What the TV shows now: (PNG bytes, {taken_at, id, content_type}) or (None, {error, verdict}).
        Logged under the person's name; never cached."""
        return self._picture("/screenshot", {"tv": tv}, user, via)

    def snapshot(self, user, device: str, via: str | None = None) -> tuple[bytes | None, dict]:
        """A picture of a device now: a TV's screen (PNG) or its own camera (JPEG, the printer's).
        (image bytes, {taken_at, id, content_type}) or (None, {error, verdict}). Logged; never cached."""
        return self._picture("/snapshot", {"device": device}, user, via)

    def _picture(self, path: str, body: dict, user, via: str | None) -> tuple[bytes | None, dict]:
        conn = http.client.HTTPConnection(self.url.hostname or "127.0.0.1", self.url.port or 80,
                                          timeout=CONNECT_S)
        try:
            try:
                conn.connect()
            except OSError as exc:
                raise GatewayDown(str(exc)) from None
            conn.sock.settimeout(30.0)
            headers = {"Authorization": f"Bearer {self.secret}", "Content-Type": "application/json"}
            if user:
                headers["X-Hestia-User"] = str(user)
            if via is not None:
                headers["X-Hestia-Tailscale"] = via
            conn.request("POST", path, body=json.dumps(body), headers=headers)
            r = conn.getresponse()
            data = r.read()
            ctype = r.getheader("Content-Type") or ""
            if r.status == 200 and ctype in ("image/png", "image/jpeg"):
                return data, {"taken_at": float(r.getheader("X-Taken-At") or 0),
                              "id": r.getheader("X-Hestia-Log-Id"), "content_type": ctype}
            return None, json.loads(data or b"{}")
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise GatewayDown(str(exc)) from None
        finally:
            conn.close()

    def scenes(self, user, via: str | None = None) -> dict:
        """-> {scenes: [{name, title, pvs}], error}: the scenes this person can see."""
        code, body = self._call("GET", "/scenes", user, via=via)
        if code != 200:
            raise GatewayDown(body.get("error") or f"HTTP {code}")
        return body

    def scene(self, user, name: str, via: str | None = None) -> dict:
        """Run a scene as this person -> {ok, verdict: ok|partial|failed|refused, steps: [write
        answers], error}. Every step is an ordinary write: same policy, readback and log."""
        return self._call("POST", "/scene", user, {"name": name}, via)[1]

    # --- print jobs (docs/design/printer-jobs.md; 404 where they're switched off) --------------------
    def print_step(self, user, step: str, body: dict, via: str | None = None) -> dict:
        """prepare {model (base64), kind, preset, name} | submit {job, recommendation} |
        approve {job} | reject {job} | stop {task} -> {ok, verdict, job, error, ...}. The gateway takes
        approve, reject and stop from the Discord bot only."""
        return self._call("POST", f"/print/{step}", user, body, via,
                          {"prepare": SLICE_S, "approve": START_S}.get(step, ANSWER_S))[1]

    def print_ended(self, name: str, how: str) -> dict:
        """The alarm bot only: the print of file `name` is over, `how` = finished | stopped | failed ->
        {job, requester, requester_discord}, or an error if it wasn't one of Hestia's."""
        return self._call("POST", "/print/ended", None, {"name": name, "how": how}, answer_s=10.0)[1]

    def print_jobs(self, user, via: str | None = None) -> dict:
        """-> {jobs: [...], printer: "ready" or why not, presets: {name: material}} or {error}"""
        return self._call("GET", "/print/jobs", user, via=via)[1]

    def print_cards(self) -> list[dict]:
        """The jobs waiting for a resident's approval, for the bot to show."""
        return self._call("GET", "/print/cards", None)[1].get("cards", [])

    def print_updates(self) -> list[dict]:
        """The newest picture of the print Hestia has running, for the bot to post; [] when none is."""
        return self._call("GET", "/print/updates", None)[1].get("updates", [])

    def print_picture(self, job: str, user=None, via: str | None = None, n: int | None = None) -> bytes | None:
        """The bed picture a waiting job is judged on (taken when it was prepared), or the `n`th one
        taken while it printed. The bot needs no user; anyone else is a resident."""
        try:
            return self._request("GET", f"/print/picture?job={quote(job)}" + (f"&n={int(n)}" if n else ""),
                                 user, via)
        except GatewayDown:
            return None

    def log(self, user, limit: int = 20) -> list[dict]:
        return self._call("GET", f"/log?limit={int(limit)}", user)[1].get("entries", [])


def describe_scene(result: dict) -> str:
    """A scene's answer for a person: the outcome, then one line per step."""
    v, name = result.get("verdict"), result.get("scene")
    head = {"ok": f"✅ scene `{name}` done", "partial": f"⚠️ scene `{name}` partly done",
            "failed": f"⚠️ scene `{name}` failed"}.get(v, f"🔒 scene `{name}` refused: {result.get('error')}")
    return "\n".join([head] + [describe(s) for s in result.get("steps", [])])


def describe(result: dict) -> str:
    """One line for a person: what happened to their command, and why if it didn't work."""
    v, pv = result.get("verdict"), result.get("pv")
    if v == "confirmed":
        return f"✅ `{pv}` ← {result.get('value')!r} · readback `{result.get('rbv')!r}`"
    if v == "sent":
        return f"📨 `{pv}` ← {result.get('value')!r} sent (this device reports nothing back)"
    if v == "unconfirmed":
        return f"⚠️ `{pv}` ← {result.get('value')!r} sent, but the device didn't confirm: {result.get('error')}"
    if v == "refused":
        return f"🔒 `{pv}` refused: {result.get('error')} (logged)"
    return f"⚠️ `{pv}` failed: {result.get('error')}"
