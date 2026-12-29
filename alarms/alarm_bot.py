#!/usr/bin/env python3
"""Hestia alarm bot — watch PVs over Channel Access and the write gateway's health, notify Discord.

Reads rules from a YAML file, polls the PVs, latches each rule with an optional `for:` debounce, and
posts to a Discord webhook on the rising edge (plus a recovery note on clear). The Notifier is
abstracted so other backends (Telegram, ntfy, …) can drop in later — Discord is the target per the
plan.

    HESTIA_DISCORD_WEBHOOK=https://discord.com/api/webhooks/... \
    EPICS_CA_ADDR_LIST="192.168.8.10 192.168.8.10:5075" \
    python alarms/alarm_bot.py --config alarms/alarms.yaml
    #   --dry-run : print what would be sent instead of posting

Deployed as the compose service `hestia-alarms`, posting to #alerts with the bot token (see
README.md). With HESTIA_GATEWAY_HEALTH_URL set it also watches the write gateway (GatewayWatch,
design R17). With HESTIA_PRINT_JOBS set it posts when a print ends, with a picture taken through the
gateway (print_jobs.py), and tells the gateway, which knows if someone asked Hestia for that print and
who to ping. Reads only — an alarm bot never writes PVs.
"""
from __future__ import annotations

import argparse
import json
import operator
import os
import re
import sys
import threading
import time
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE), str(_HERE.parent / "bots")]   # the image has gateway_client.py beside us
from gateway_client import GatewayClient, GatewayDown  # noqa: E402
from print_jobs import JobWatch, describe, how_it_ended  # noqa: E402

_OPS = {"==": operator.eq, "!=": operator.ne, ">": operator.gt,
        "<": operator.lt, ">=": operator.ge, "<=": operator.le}
_WHEN_RE = re.compile(r"^\s*(==|!=|>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)\s*$")


def _parse_for(s) -> float:
    if not s:
        return 0.0
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*$", str(s))
    if not m:
        return 0.0
    n, unit = float(m.group(1)), m.group(2)
    return n * {"": 1, "s": 1, "m": 60, "h": 3600}[unit]


@dataclass
class Rule:
    name: str
    pv: str
    op: str
    threshold: float
    severity: str
    message: str
    for_s: float = 0.0
    # Quiet states: while the text PV `unless_pv` reads one of `unless_in`, the breach is normal.
    unless_pv: str = ""
    unless_in: frozenset[str] = frozenset()
    # runtime state
    _breaching_since: float | None = None
    _firing: bool = False

    def evaluate(self, value: float, now: float, quiet: bool = False):
        """Return ('fire'|'clear'|None, ...) as the rule's edge given a new value. `quiet` (an
        `unless` state) counts as no breach, so it also restarts the `for:` debounce."""
        breach = not quiet and _OPS[self.op](value, self.threshold)
        if breach:
            if self._breaching_since is None:
                self._breaching_since = now
            if not self._firing and (now - self._breaching_since) >= self.for_s:
                self._firing = True
                return "fire"
        else:
            self._breaching_since = None
            if self._firing:
                self._firing = False
                return "clear"
        return None


def as_text(value) -> str:
    """A CA string arrives as bytes."""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def pv_value(data):
    """A read's data as a number or text. A long string (JOB) is a CHAR waveform: an array of bytes,
    zero-terminated, and empty when there's no job."""
    if len(data) == 1 and not isinstance(data[0], bytes):
        return float(data[0])
    if len(data) and isinstance(data[0], bytes):
        return as_text(data[0])
    return bytes(bytearray(data)).split(b"\x00", 1)[0].decode("utf-8", "replace")


def fresh(response):
    """A read's data, unless its severity is INVALID: that means the device isn't answering and this is
    its last value, or only a default. Raises then, so a rule neither fires nor clears on it."""
    if int(response.metadata.severity) >= 3:
        raise ValueError("INVALID: not a live reading")
    return response.data


def check(rule: Rule, read, now: float):
    """Evaluate one rule; `read(pv)` returns a PV's first element. Returns (edge, value)."""
    value = float(read(rule.pv))
    quiet = bool(rule.unless_pv) and as_text(read(rule.unless_pv)) in rule.unless_in
    return rule.evaluate(value, now, quiet), value


COLORS = {"info": 0x4A7FA5, "warning": 0xE88C2A, "critical": 0x6B1E2A}


def message_body(title: str, message: str, severity: str, image: bytes | None,
                 ping: str | None = None) -> tuple[bytes, str]:
    """(body, Content-Type) of a Discord create-message or webhook call. With a picture it's
    multipart: the JSON as `payload_json`, the JPEG as `files[0]`, shown inside the embed. `ping` is one
    person's Discord id; a mention inside an embed notifies nobody, so it goes in the content."""
    embed: dict = {"title": title, "description": message,
                   "color": COLORS.get(severity, COLORS["warning"])}
    payload: dict = {"embeds": [embed]}
    if ping:
        payload |= {"content": f"<@{ping}>", "allowed_mentions": {"users": [str(ping)]}}
    if not image:
        return json.dumps(payload).encode(), "application/json"
    embed["image"] = {"url": "attachment://picture.jpg"}
    payload["attachments"] = [{"id": 0, "filename": "picture.jpg"}]
    edge = uuid.uuid4().hex
    return b"".join([
        f'--{edge}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
        f"Content-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n".encode(),
        f'--{edge}\r\nContent-Disposition: form-data; name="files[0]"; filename="picture.jpg"\r\n'
        f"Content-Type: image/jpeg\r\n\r\n".encode(), image, f"\r\n--{edge}--\r\n".encode(),
    ]), f"multipart/form-data; boundary={edge}"


def post(url: str, headers: dict, title: str, message: str, severity: str,
         image: bytes | None = None, ping: str | None = None) -> bool:
    """Send it -> did it go; print the outcome, never raise. If a post with a picture fails (the bot may lack
    Attach Files in that channel), the text goes out without it: the words matter more."""
    line = f"[{severity.upper()}] {title} — {message}"
    for img in ([image, None] if image else [None]):
        body, ctype = message_body(title, message, severity, img, ping)
        req = urllib.request.Request(url, data=body, headers={**headers, "Content-Type": ctype})
        try:
            urllib.request.urlopen(req, timeout=10).close()
            print(f"[alarms] notified{' (with picture)' if img else ''}: {line}", flush=True)
            return True
        except Exception as exc:  # noqa: BLE001
            print(f"[alarms] Discord post{' with picture' if img else ''} failed ({exc!r}): {line}",
                  flush=True)
    return False


class DiscordNotifier:
    """Posts to a Discord webhook (stdlib only). Swap this class to change backends."""

    def __init__(self, webhook_url: str, dry_run: bool = False):
        self.url, self.dry_run = webhook_url, dry_run

    def send(self, title: str, message: str, severity: str = "warning", image: bytes | None = None,
             ping: str | None = None):
        if self.dry_run or not self.url:
            print(f"[alarms] (would notify) [{severity.upper()}] {title} — {message}"
                  f"{f' [picture, {len(image)} bytes]' if image else ''}", flush=True)
            return
        # Discord asks every API client to name itself in User-Agent
        post(self.url, {"User-Agent": "hestia-alarms/0.1"}, title, message, severity, image, ping)


class BotNotifier:
    """Posts alerts with a *bot token* via the Discord REST API (no gateway session, so it won't
    clash with the control bot's gateway connection). Resolves the target channel by name within a
    guild, or takes an explicit channel id. What can't be posted there goes to `backup`, if given."""
    API = "https://discord.com/api/v10"

    def __init__(self, token: str, guild_id: str = "", channel: str = "alerts", channel_id: str = "",
                 backup=None):
        self.token, self.backup = token, backup
        self.channel_id = channel_id or self._resolve(guild_id, channel)
        if self.channel_id:
            print(f"[alarms] posting to channel {self.channel_id} (#{channel})", flush=True)
        else:
            print(f"[alarms] could not resolve #{channel} in guild {guild_id!r} — is it created?", flush=True)

    def _api(self, path: str, data=None):
        req = urllib.request.Request(self.API + path,
                                     data=json.dumps(data).encode() if data is not None else None,
                                     headers={"Authorization": f"Bot {self.token}",
                                              "Content-Type": "application/json",
                                              "User-Agent": "hestia-alarms/0.1"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    def _resolve(self, guild_id: str, name: str) -> str:
        if not (guild_id and self.token):
            return ""
        try:
            for ch in self._api(f"/guilds/{guild_id}/channels"):
                if ch.get("type") == 0 and ch.get("name") == name:
                    return ch["id"]
        except Exception as exc:  # noqa: BLE001
            print(f"[alarms] channel resolve failed ({exc!r})", flush=True)
        return ""

    def send(self, title: str, message: str, severity: str = "warning", image: bytes | None = None,
             ping: str | None = None):
        if not self.channel_id:
            print(f"[alarms] (no channel) [{severity.upper()}] {title} — {message}", flush=True)
            return
        went = post(f"{self.API}/channels/{self.channel_id}/messages",
                    {"Authorization": f"Bot {self.token}", "User-Agent": "hestia-alarms/0.1"},
                    title, message, severity, image, ping)
        if not went and self.backup:
            self.backup.send(title, message, severity, image, ping)


def make_notifier(dry_run: bool):
    """Prefer a webhook if set; else post with the bot token to #alerts; else dry-run/print."""
    webhook = os.environ.get("HESTIA_DISCORD_WEBHOOK", "")
    token = os.environ.get("HESTIA_DISCORD_TOKEN", "")
    if webhook:
        return DiscordNotifier(webhook, dry_run=dry_run)
    if token and not dry_run:
        return BotNotifier(token, guild_id=os.environ.get("HESTIA_GUILD_ID", ""),
                           channel=os.environ.get("HESTIA_ALERTS_CHANNEL", "alerts"),
                           channel_id=os.environ.get("HESTIA_ALERTS_CHANNEL_ID", ""))
    return DiscordNotifier("", dry_run=True)


def make_print_notifier(alerts, dry_run: bool):
    """Where "print ended" goes: the channel with the print cards, if there is one, so the alarm channel
    keeps only alarms. A printer fault is a rule of its own (printer-exception), and stays there."""
    token, channel = os.environ.get("HESTIA_DISCORD_TOKEN", ""), os.environ.get("HESTIA_PRINT_CARDS_CHANNEL_ID", "")
    if dry_run or not (token and channel):
        return alerts
    return BotNotifier(token, channel="prints", channel_id=channel, backup=alerts)


class GatewayWatch:
    """Design R17: say so in Discord when remote control is down, with what to do about it.

    Polls the write gateway's `/health` (no credential needed) and reuses Rule's debounce: a status
    other than `operational` for `for_s` seconds fires once, and the return to operational always
    posts a recovery note (unlike threshold rules, an outage's end is news). An unreachable gateway
    counts as `not` operational. Blind spot: this runs on the same host, so it can't report the
    host itself going down."""
    ACTION = ("Remote control (web, Discord, Claude) is refused until this clears; hand switches "
              "still work. On the server, in the hestia deploy folder: `docker compose ps "
              "hestia-gateway` and `docker compose logs --tail 50 hestia-gateway`.")

    def __init__(self, url: str, for_s: float = 60.0, timeout: float = 2.0):
        self.url, self.timeout = url, timeout
        self.rule = Rule(name="gateway-down", pv=url, op="<", threshold=1.0, severity="critical",
                         message="", for_s=for_s)
        self.status, self.reasons = "operational", []
        self.fired: str | None = None        # the status we last alarmed on, while firing

    def read(self) -> tuple[str, list[str]]:
        try:
            with urllib.request.urlopen(self.url, timeout=self.timeout) as r:
                h = json.load(r)
            return str(h.get("status", "not")), [str(x) for x in h.get("reasons", [])]
        except Exception as exc:  # noqa: BLE001 (any failure to answer is "not operational")
            return "not", [f"gateway unreachable ({type(exc).__name__})"]

    def step(self, now: float) -> tuple[str, str, str] | None:
        """Poll once. Returns (title, message, severity) to send, or None."""
        status, reasons = self.read()
        if status != "operational":
            self.status, self.reasons = status, reasons     # remember what it was while down
        edge = self.rule.evaluate(1.0 if status == "operational" else 0.0, now)
        why = "; ".join(self.reasons) or "no reason given"
        escalated = edge is None and self.fired == "partly" and status == "not"
        if edge == "fire" or escalated:
            self.fired = self.status
            if self.status == "not":
                return ("Hestia control is DOWN", f"{why}. {self.ACTION}", "critical")
            return ("Hestia control is degraded", f"{why}. Writes may hang or fail. {self.ACTION}",
                    "warning")
        if edge == "clear":
            self.fired = None
            return ("Hestia control is back", f"The gateway is operational again (was: {why}).", "info")
        return None


def take_picture(gw: GatewayClient, device: str) -> tuple[bytes | None, str]:
    """(JPEG, "") or (None, why not). Through the gateway like everyone's pictures, so it's in the
    changelog; the gateway lets this front-end take pictures of shared areas and nothing else."""
    if not gw.secret:
        return None, "HESTIA_GW_SECRET_ALARMS isn't set"
    try:
        img, meta = gw.snapshot(None, device)
    except GatewayDown:
        return None, "the gateway is down"
    return img, "" if img else str(meta.get("error") or "no reason given")


def tell_gateway(gw: GatewayClient, w: JobWatch) -> dict:
    """Tell the gateway about the prints that ended, for their records (P12), keeping any it can't take
    now for the next poll -> its answer about the newest: whose print that was, if it was Hestia's."""
    answer: dict = {}
    while w.untold and gw.secret:
        try:
            answer = gw.print_ended(*w.untold[0])
        except GatewayDown:
            return {}
        w.untold.pop(0)
    return answer


def tell_job_ends(watches: list[JobWatch], read, now: float, notifier, gw: GatewayClient) -> None:
    """One poll of every printer: post each job that just ended, with a picture if there is one, and a
    ping for whoever asked Hestia for it."""
    for w in watches:
        if w.untold:
            tell_gateway(gw, w)
        try:
            end = w.step(read, now)
        except Exception:  # noqa: BLE001 (unreadable PV: skip this poll, as the rules do)
            continue
        if end:
            image, why = take_picture(gw, w.device)
            title, message, severity = describe(end)
            w.untold.append((end.name, how_it_ended(end)))
            whose = tell_gateway(gw, w)
            if whose.get("requester"):
                message += f" · for {whose['requester']}"
            notifier.send(title, message if image else f"{message}\nNo picture: {why}.",
                          severity, image, whose.get("requester_discord"))


def load_rules(path: str) -> list[Rule]:
    import yaml
    cfg = yaml.safe_load(open(path)) or {}
    rules = []
    for r in cfg.get("rules", []):
        m = _WHEN_RE.match(str(r["when"]))
        if not m:
            print(f"[alarms] skipping rule {r.get('name')!r}: bad 'when' {r.get('when')!r}", flush=True)
            continue
        unless = r.get("unless") or {}
        if unless and not (isinstance(unless, dict) and unless.get("pv")
                           and isinstance(unless.get("in"), list)):
            print(f"[alarms] skipping rule {r.get('name')!r}: 'unless' needs pv and an in: [...] list",
                  flush=True)
            continue
        rules.append(Rule(name=r["name"], pv=r["pv"], op=m.group(1), threshold=float(m.group(2)),
                          severity=r.get("severity", "warning"), message=r.get("message", r["name"]),
                          for_s=_parse_for(r.get("for")), unless_pv=unless.get("pv", ""),
                          unless_in=frozenset(str(x) for x in unless.get("in", []))))
    return rules


def exit_if_search_dies(ctx, period: float = 10.0) -> None:
    """caproto's 'search' thread is what reconnects a PV after a dropped circuit. An uncaught
    CaprotoTimeoutError (a circuit slow to open, e.g. while the Obelisk is stalled) kills it
    silently, and from then on every read fails, which the loop skips, so alarms go quiet.
    Exit instead, so Docker's restart policy brings us back with a fresh Context."""
    def watch():
        while True:
            time.sleep(period)
            t = getattr(ctx, "_process_search_results_thread", None)   # private; absent -> assume fine
            if t is not None and not t.is_alive():
                print("[alarms] CA search thread died; exiting for a clean restart", flush=True)
                os._exit(1)
    threading.Thread(target=watch, name="ca-watchdog", daemon=True).start()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=os.environ.get("HESTIA_ALARMS_CONFIG", "alarms/alarms.yaml"))
    ap.add_argument("--interval", type=float, default=3.0, help="poll seconds")
    ap.add_argument("--dry-run", action="store_true", help="print instead of posting to Discord")
    ap.add_argument("--recover", action="store_true", help="also notify when a rule clears")
    ap.add_argument("--gateway-health", default=os.environ.get("HESTIA_GATEWAY_HEALTH_URL", ""),
                    help="the write gateway's /health URL; empty = don't watch it (design R17)")
    ap.add_argument("--gateway-for", type=float,
                    default=float(os.environ.get("HESTIA_GATEWAY_ALARM_AFTER_S", "60")),
                    help="seconds not operational before alarming (R17: alarm within 2 min)")
    ap.add_argument("--print-jobs", default=os.environ.get("HESTIA_PRINT_JOBS", ""),
                    help="printers whose jobs to report when they end, e.g. HES:LR:PRINT1 "
                         "(comma-separated; empty = none)")
    args = ap.parse_args()

    rules = load_rules(args.config)
    if not rules:
        raise SystemExit(f"[alarms] no valid rules in {args.config}")
    notifier = make_notifier(args.dry_run)
    print_notifier = make_print_notifier(notifier, args.dry_run)

    from caproto.threading.client import Context
    ctx = Context()
    exit_if_search_dies(ctx)
    jobs = [JobWatch(d.strip()) for d in args.print_jobs.split(",") if d.strip()]
    gw = GatewayClient("alarms")
    names = sorted({r.pv for r in rules} | {r.unless_pv for r in rules if r.unless_pv}
                   | {pv for w in jobs for pv in w.pvs})
    pv_objs = dict(zip(names, ctx.get_pvs(*names)))

    def read(pv: str):
        return fresh(pv_objs[pv].read(data_type="time", timeout=1.0))[0]

    def read_value(pv: str):
        return pv_value(fresh(pv_objs[pv].read(data_type="time", timeout=1.0)))

    print(f"[alarms] watching {len(pv_objs)} PVs, {len(rules)} rules "
          f"({'DRY-RUN' if args.dry_run else 'Discord'})", flush=True)
    watch = GatewayWatch(args.gateway_health, for_s=args.gateway_for) if args.gateway_health else None
    notifier.send("Hestia alarms online", f"Watching {len(pv_objs)} PVs, {len(rules)} rules"
                  f"{', and the write gateway' if watch else ''}"
                  f"{'; reporting finished prints' if jobs else ''}.", "info")

    while True:
        now = time.monotonic()
        for rule in rules:
            try:
                edge, value = check(rule, read, now)
            except Exception:  # noqa: BLE001 (unreadable PV shouldn't crash the loop)
                continue
            if edge == "fire":
                notifier.send(rule.name, f"{rule.message} ({rule.pv} = {value})", rule.severity)
            elif edge == "clear" and args.recover:
                notifier.send(f"{rule.name} cleared", f"{rule.pv} = {value}", "info")
        tell_job_ends(jobs, read_value, now, print_notifier, gw)
        if watch:
            note = watch.step(now)
            if note:
                notifier.send(*note)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
