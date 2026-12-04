#!/usr/bin/env python3
"""Hestia Discord bot (SCAFFOLD) — control & query the apartment's PVs, role-gated.

Slash commands (`/pv-get`, `/pv-set`, `/light`, `/status`) plus free-text when @mentioned
("@Hestia turn on the living room lights"). Every WRITE is checked against bots/policy.yaml
(Discord role → PV scope); if the requester lacks scope, the owner gets a ✅/❌ approval prompt.
Reads are open. Executes over Channel Access (caproto) — the same path the dashboard uses.

    HESTIA_DISCORD_TOKEN=... EPICS_CA_ADDR_LIST="192.168.8.10 192.168.8.10:5075 192.168.8.10:5076" \
    HESTIA_POLICY=bots/policy.yaml python bots/hestia_bot.py

STATUS: scaffold — needs a bot token (Message Content Intent on) and a real policy.yaml. Authorization
here governs *Discord* users; Channel Access access-security (deploy/*.acf) governs CA clients. Keep
the bot on the trusted LAN/tailnet.
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from pathlib import Path

import discord
from discord import app_commands

sys.path.insert(0, str(Path(__file__).resolve().parent))
from policy import Policy  # noqa: E402

TOKEN = os.environ.get("HESTIA_DISCORD_TOKEN", "")
GUILD_ID = os.environ.get("HESTIA_GUILD_ID")  # optional: instant slash-command sync to one guild
POLICY = Policy()

# --- Channel Access plumbing -------------------------------------------------
from caproto.threading.client import Context  # noqa: E402
_ctx = Context()
_pv_cache: dict = {}


def _exit_if_search_dies(ctx, period: float = 10.0) -> None:
    """caproto's 'search' thread is what reconnects a PV after a dropped circuit. An uncaught
    CaprotoTimeoutError (a circuit slow to open, e.g. while the Obelisk is stalled) kills it
    silently, and from then on every PV the bot touches times out. Exit instead, so Docker's
    restart policy brings us back with a fresh Context."""
    def watch():
        while True:
            time.sleep(period)
            t = getattr(ctx, "_process_search_results_thread", None)   # private; absent -> assume fine
            if t is not None and not t.is_alive():
                print("[hestia-bot] CA search thread died; exiting for a clean restart", flush=True)
                os._exit(1)
    threading.Thread(target=watch, name="ca-watchdog", daemon=True).start()


_exit_if_search_dies(_ctx)


def _pv(name: str):
    if name not in _pv_cache:
        _pv_cache[name] = _ctx.get_pvs(name)[0]
    return _pv_cache[name]


def _scalar(data):
    v = data
    if hasattr(v, "tolist"):
        v = v.tolist()
    if isinstance(v, (list, tuple)):
        v = v[0] if len(v) else None
    if isinstance(v, (bytes, bytearray)):
        v = v.decode("latin-1", "ignore").rstrip("\x00")
    return v


async def read_pv(name: str):
    return _scalar((await asyncio.to_thread(lambda: _pv(name).read(timeout=2.0))).data)


# Serialize writes and space them out. Two servos on one switch plate share a 5V rail, so
# back-to-back caputs (e.g. "turn on the light and the fan") can drive both servos at once and
# brown out the ESP32. A global minimum gap between writes keeps their motions from overlapping.
# Tunable via HESTIA_WRITE_GAP_S (default 3s; set 0 to disable).
_WRITE_GAP_S = float(os.environ.get("HESTIA_WRITE_GAP_S", "3.0"))
_write_lock = asyncio.Lock()
_last_write = 0.0


async def write_pv(name: str, value) -> None:
    global _last_write
    async with _write_lock:                       # one write at a time, in order
        gap = _WRITE_GAP_S - (time.monotonic() - _last_write)
        if gap > 0:
            await asyncio.sleep(gap)              # hold off so the previous servo finishes moving
        _last_write = time.monotonic()
        await asyncio.to_thread(lambda: _pv(name).write(value, wait=True, timeout=3.0))


def role_ids(member) -> list[int]:
    return [r.id for r in getattr(member, "roles", [])]


def authorized(member, pv: str) -> bool:
    return POLICY.may_write(role_ids(member), pv, is_owner=POLICY.is_owner(member.id))


async def confirm_line(pv: str, value) -> str:
    """After a write, read back the paired :RBV if there is one so we report the real state."""
    if pv.endswith(":VAL"):
        try:
            rbv = await read_pv(pv[:-4] + ":RBV")
            return f"✅ `{pv}` ← {value}  · readback `{value if rbv is None else rbv}`"
        except Exception:  # noqa: BLE001
            pass
    return f"✅ `{pv}` ← {value}"


# --- approval flow -----------------------------------------------------------
class ApprovalView(discord.ui.View):
    def __init__(self, requester: str, pv: str, value):
        super().__init__(timeout=300)
        self.pv, self.value, self.requester = pv, value, requester

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if POLICY.is_owner(interaction.user.id):
            return True
        await interaction.response.send_message("Only the owner can approve this.", ephemeral=True)
        return False

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success, emoji="✅")
    async def approve(self, interaction: discord.Interaction, _btn: discord.ui.Button):
        try:
            await write_pv(self.pv, self.value)
            msg = await confirm_line(self.pv, self.value)
        except Exception as exc:  # noqa: BLE001
            msg = f"⚠️ write failed: `{exc!r}`"
        for c in self.children:
            c.disabled = True
        await interaction.response.edit_message(content=f"Approved for {self.requester}. {msg}", view=self)
        self.stop()

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger, emoji="✖️")
    async def deny(self, interaction: discord.Interaction, _btn: discord.ui.Button):
        for c in self.children:
            c.disabled = True
        await interaction.response.edit_message(content=f"Denied {self.requester}'s request.", view=self)
        self.stop()


async def request_or_do(member, channel, pv: str, value, *, respond) -> None:
    """Authorize a write: do it, or (if allowed by policy) ask the owner, or refuse."""
    if authorized(member, pv):
        try:
            await write_pv(pv, value)
            await respond(await confirm_line(pv, value))
        except Exception as exc:  # noqa: BLE001
            await respond(f"⚠️ write failed: `{exc!r}`")
        return
    if POLICY.approvals.get("enabled"):
        owner = f"<@{POLICY.owner_id}>" if POLICY.owner_id else "the owner"
        await respond(f"🔒 {member.display_name} isn't scoped for `{pv}`. {owner}, approve?",
                      view=ApprovalView(member.display_name, pv, value))
    else:
        await respond(f"🔒 Not authorized to write `{pv}`.")


# --- guided control picker (/control): area -> switch -> on/off, each step edits the message -------
async def _gated_write(interaction: discord.Interaction, pv: str, value) -> None:
    """Component-path write. Defers first — the 3s write-gap can exceed Discord's reply deadline —
    then authorizes + writes (or asks the owner), editing the picker message with the result."""
    member = interaction.user
    await interaction.response.defer()
    if authorized(member, pv):
        try:
            await write_pv(pv, value)
            await interaction.edit_original_response(content=await confirm_line(pv, value), view=None)
        except Exception as exc:  # noqa: BLE001
            await interaction.edit_original_response(content=f"⚠️ write failed: `{exc!r}`", view=None)
        return
    if POLICY.approvals.get("enabled"):
        owner = f"<@{POLICY.owner_id}>" if POLICY.owner_id else "the owner"
        await interaction.edit_original_response(
            content=f"🔒 {member.display_name} isn't scoped for `{pv}`. {owner}, approve?",
            view=ApprovalView(member.display_name, pv, value))
    else:
        await interaction.edit_original_response(content=f"🔒 Not authorized to write `{pv}`.", view=None)


class _AreaSelect(discord.ui.Select):
    def __init__(self):
        opts = [discord.SelectOption(label=a, value=a) for a in POLICY.switches] \
            or [discord.SelectOption(label="(none configured)", value="none")]
        super().__init__(placeholder="Pick an area…", options=opts)

    async def callback(self, interaction: discord.Interaction):
        area = self.values[0]
        await interaction.response.edit_message(content=f"**{area}** — pick a switch:", view=LoadPicker(area))


class _LoadSelect(discord.ui.Select):
    def __init__(self, area: str):
        self.area = area
        loads = POLICY.switches.get(area, {})
        opts = [discord.SelectOption(label=str(lbl or load), value=load) for load, lbl in loads.items()] \
            or [discord.SelectOption(label="(none)", value="none")]
        super().__init__(placeholder="Pick a switch…", options=opts)

    async def callback(self, interaction: discord.Interaction):
        load = self.values[0]
        loads = POLICY.switches.get(self.area, {})
        label = f"{self.area} · {loads.get(load, load)}"
        pv = f"HES:{self.area}:SW:{load.upper()}:VAL"
        await interaction.response.edit_message(content=f"**{label}** — on or off?", view=ActionPicker(pv))


class AreaPicker(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=120)
        self.add_item(_AreaSelect())


class LoadPicker(discord.ui.View):
    def __init__(self, area: str):
        super().__init__(timeout=120)
        self.add_item(_LoadSelect(area))


class ActionPicker(discord.ui.View):
    def __init__(self, pv: str):
        super().__init__(timeout=120)
        self.pv = pv

    @discord.ui.button(label="On", style=discord.ButtonStyle.success)
    async def on(self, interaction: discord.Interaction, _btn: discord.ui.Button):
        await _gated_write(interaction, self.pv, 1)

    @discord.ui.button(label="Off", style=discord.ButtonStyle.secondary)
    async def off(self, interaction: discord.Interaction, _btn: discord.ui.Button):
        await _gated_write(interaction, self.pv, 0)


# --- discord client ----------------------------------------------------------
intents = discord.Intents.default()
# Message Content is a *privileged* intent (Developer Portal → Bot → Privileged Gateway Intents),
# needed to read @mention free text. Set HESTIA_BOT_MESSAGE_CONTENT=0 to run slash-only without it.
intents.message_content = os.environ.get("HESTIA_BOT_MESSAGE_CONTENT", "1") == "1"
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)


@client.event
async def on_ready():
    if GUILD_ID:
        await tree.sync(guild=discord.Object(id=int(GUILD_ID)))
    else:
        await tree.sync()
    print(f"[hestia-bot] ready as {client.user} ({len(_pv_cache)} PVs cached)", flush=True)


@tree.command(name="pv-get", description="Read a PV")
async def pv_get(interaction: discord.Interaction, name: str):
    try:
        await interaction.response.send_message(f"`{name}` = {await read_pv(name)}")
    except Exception as exc:  # noqa: BLE001
        await interaction.response.send_message(f"⚠️ read failed: `{exc!r}`", ephemeral=True)


@tree.command(name="pv-set", description="Write a setpoint PV (role-gated)")
async def pv_set(interaction: discord.Interaction, name: str, value: float):
    v = int(value) if float(value).is_integer() else value
    await request_or_do(interaction.user, interaction.channel, name, v,
                        respond=lambda c, view=None: interaction.response.send_message(c, view=view) if view
                        else interaction.response.send_message(c))


@tree.command(name="control", description="Control a switch: pick area → switch → on/off")
async def control(interaction: discord.Interaction):
    if not POLICY.switches:
        await interaction.response.send_message("No switches configured (policy.yaml → `switches`).",
                                                ephemeral=True)
        return
    await interaction.response.send_message("**Control a switch** — pick an area:", view=AreaPicker())


@tree.command(name="status", description="Quick apartment snapshot")
async def status(interaction: discord.Interaction):
    await interaction.response.defer()
    want = ["HES:LR:BME1:TEMP", "HES:LR:SW:LIGHT:RBV", "HES:LR:PRINT1:STAT", "HES:LR:PRINT1:PROG"]
    lines = []
    for pv in want:
        try:
            lines.append(f"`{pv}` = {await read_pv(pv)}")
        except Exception:  # noqa: BLE001
            lines.append(f"`{pv}` = (unreachable)")
    await interaction.followup.send("\n".join(lines))


@client.event
async def on_message(message: discord.Message):
    if message.author.bot or client.user not in message.mentions:
        return
    text = message.content
    for m in (client.user.mention, f"<@!{client.user.id}>"):
        text = text.replace(m, "")
    author_room = POLICY.room_for(role_ids(message.author))   # fills "my room" per-speaker
    hit = POLICY.resolve(text, room=author_room)
    if not hit:
        low = text.lower()
        if author_room is None and any(p in low for p in ("my room", "my light", "my fan")):
            await message.reply("I don't know which room is yours yet — ask the owner for your "
                                "`HES:RM<x>` role, or use `/control` to pick a room.")
        else:
            await message.reply("I didn't catch a known command. Try `/control` or `/pv-get <PV>`.")
        return
    pv, value = hit
    await request_or_do(message.author, message.channel, pv, value,
                        respond=lambda c, view=None: message.reply(c, view=view) if view else message.reply(c))


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("set HESTIA_DISCORD_TOKEN")
    try:
        client.run(TOKEN)
    except discord.errors.PrivilegedIntentsRequired:
        raise SystemExit("[hestia-bot] Enable 'Message Content Intent' (Developer Portal → your app "
                         "→ Bot → Privileged Gateway Intents), or set HESTIA_BOT_MESSAGE_CONTENT=0 "
                         "for slash-only.")
