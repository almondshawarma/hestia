#!/usr/bin/env python3
"""Hestia Discord bot: control and query the apartment's PVs from Discord.

Slash commands (`/pv-get`, `/pv-set`, `/control`, `/scene`, `/status`, `/log`, and `/printer` where
print jobs are on) plus free text when
@mentioned ("@Hestia turn on the living room lights"). Every read and write goes through the write
gateway (gateway/), named by the speaker's Discord user id: the gateway decides what they may see
and do (bots/policy.yaml `people:`), paces the servos, waits for the readback and logs it. A
request outside someone's areas is refused and logged; there's no approval prompt.

    HESTIA_DISCORD_TOKEN=... HESTIA_GW_SECRET_BOT=... HESTIA_GATEWAY_URL=http://127.0.0.1:8098 \
    HESTIA_POLICY=bots/policy.yaml python bots/hestia_bot.py

policy.yaml is still read here for the phrase aliases and the /control picker's inventory; who may
do what is the gateway's call alone. This process holds no Channel Access client.
"""
from __future__ import annotations

import asyncio
import io
import os
import sys
from pathlib import Path

import discord
from discord import app_commands

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gateway_client import GatewayClient, GatewayDown, describe, describe_scene  # noqa: E402
from policy import Policy  # noqa: E402
from print_cards import PrintButton, StopButton, describe_printer, post_cards, stop_view  # noqa: E402

TOKEN = os.environ.get("HESTIA_DISCORD_TOKEN", "")
GUILD_ID = os.environ.get("HESTIA_GUILD_ID")  # optional: instant slash-command sync to one guild
POLICY = Policy()
GW = GatewayClient("bot")
DOWN = "⚠️ Control is unavailable right now (the gateway is down). Wall switches still work by hand."


def _shown(v):
    return "—" if v is None or v == "" else v


def _live(entry: dict):
    """A value, unless it's only the last one from a device that has gone quiet (severity INVALID)."""
    if not entry.get("connected"):
        return "(unreachable)"
    return "(not answering)" if entry.get("severity", 0) >= 3 else _shown(entry["value"])


async def read_pvs(member, names: list[str]) -> dict:
    """{name: entry} for the names this person may see; others are simply absent."""
    view = await asyncio.to_thread(GW.pvs, member.id, names)
    return view.get("pvs", {})


async def write(member, pv: str, value) -> str:
    try:
        return describe(await asyncio.to_thread(GW.write, member.id, pv, value))
    except GatewayDown:
        return DOWN


async def my_room(member) -> str | None:
    """The speaker's own room, as the gateway knows them, so "my light" means theirs."""
    try:
        rooms = (await asyncio.to_thread(GW.whoami, member.id)).get("rooms") or []
    except GatewayDown:
        return None
    return rooms[0] if rooms else None


# --- guided control picker (/control): area -> switch -> on/off, each step edits the message -------
async def _picker_write(interaction: discord.Interaction, pv: str, value) -> None:
    await interaction.response.defer()           # pacing + readback can exceed Discord's 3 s
    await interaction.edit_original_response(content=await write(interaction.user, pv, value), view=None)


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
        label = f"{self.area} · {POLICY.switches.get(self.area, {}).get(load, load)}"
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
        await _picker_write(interaction, self.pv, 1)

    @discord.ui.button(label="Off", style=discord.ButtonStyle.secondary)
    async def off(self, interaction: discord.Interaction, _btn: discord.ui.Button):
        await _picker_write(interaction, self.pv, 0)


# --- discord client ----------------------------------------------------------
intents = discord.Intents.default()
# Message Content is a *privileged* intent (Developer Portal → Bot → Privileged Gateway Intents),
# needed to read @mention free text. Set HESTIA_BOT_MESSAGE_CONTENT=0 to run slash-only without it.
intents.message_content = os.environ.get("HESTIA_BOT_MESSAGE_CONTENT", "1") == "1"
client = discord.Client(intents=intents)
client.add_dynamic_items(PrintButton, StopButton)    # so the buttons still work after a restart
tree = app_commands.CommandTree(client)


# Where to post print jobs that need a resident's OK (print_cards.py). Unset = off.
PRINT_CHANNEL = os.environ.get("HESTIA_PRINT_CARDS_CHANNEL_ID", "")
_card_task: asyncio.Task | None = None       # on_ready can fire again after a reconnect


@client.event
async def on_ready():
    global _card_task
    if PRINT_CHANNEL and _card_task is None:
        _card_task = asyncio.create_task(post_cards(client, GW, int(PRINT_CHANNEL)))
    if GUILD_ID:
        await tree.sync(guild=discord.Object(id=int(GUILD_ID)))
    else:
        await tree.sync()
    print(f"[hestia-bot] ready as {client.user}; gateway {GW.url.geturl()}"
          f"{'' if GW.secret else ' (HESTIA_GW_SECRET_BOT unset: the gateway will refuse us)'}",
          flush=True)


@tree.command(name="pv-get", description="Read a PV")
async def pv_get(interaction: discord.Interaction, name: str):
    await interaction.response.defer()
    try:
        entry = (await read_pvs(interaction.user, [name])).get(name)
    except GatewayDown:
        await interaction.followup.send(DOWN)
        return
    # unknown and not-yours read the same, so the answer doesn't say which rooms exist
    msg = f"`{name}` = {_shown(entry['value'])}" if entry else f"`{name}`: not a PV you can see."
    await interaction.followup.send(msg)


@tree.command(name="pv-set", description="Write a setpoint PV")
async def pv_set(interaction: discord.Interaction, name: str, value: str):
    await interaction.response.defer()
    v: object = value
    try:
        v = int(value)                           # 1 / 0 / -3 for numeric PVs; text otherwise
    except ValueError:
        pass
    await interaction.followup.send(await write(interaction.user, name, v))


@tree.command(name="control", description="Control a switch: pick area → switch → on/off")
async def control(interaction: discord.Interaction):
    if not POLICY.switches:
        await interaction.response.send_message("No switches configured (policy.yaml → `switches`).",
                                                ephemeral=True)
        return
    await interaction.response.send_message("**Control a switch** — pick an area:", view=AreaPicker())


async def _scene_names(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    try:
        found = (await asyncio.to_thread(GW.scenes, interaction.user.id)).get("scenes", [])
    except GatewayDown:
        return []
    return [app_commands.Choice(name=s["title"][:100], value=s["name"]) for s in found
            if current.lower() in (s["name"] + s["title"]).lower()][:25]


@tree.command(name="scene", description="Run a scene (e.g. movie, bedtime)")
@app_commands.autocomplete(name=_scene_names)
async def scene(interaction: discord.Interaction, name: str):
    await interaction.response.defer()
    try:
        result = await asyncio.to_thread(GW.scene, interaction.user.id, name)
    except GatewayDown:
        await interaction.followup.send(DOWN)
        return
    await interaction.followup.send(describe_scene(result)[:1900])


@tree.command(name="status", description="Quick apartment snapshot")
async def status(interaction: discord.Interaction):
    await interaction.response.defer()
    want = ["HES:LR:BME1:TEMP", "HES:LR:SW:LIGHT:RBV", "HES:LR:PRINT1:STAT", "HES:LR:PRINT1:PROG"]
    try:
        got = await read_pvs(interaction.user, want)
    except GatewayDown:
        await interaction.followup.send(DOWN)
        return
    lines = [f"`{pv}` = {_live(got.get(pv, {}))}" for pv in want]
    await interaction.followup.send("\n".join(lines))


PRINTER = "HES:LR:PRINT1"


async def printer(interaction: discord.Interaction):
    """What's printing, whoever started it, with Stop. The picture is added after: a slow camera must
    not hold up the button."""
    await interaction.response.defer()
    names = [f"{PRINTER}:{s}" for s in ("STAT", "JOB", "TASKID", "PROG", "ETA")]
    try:
        text, task = describe_printer(await read_pvs(interaction.user, names), PRINTER)
    except GatewayDown:
        await interaction.followup.send("⚠️ Hestia's gateway is down, so nothing here can stop a print. "
                                        "Use the printer's touchscreen, or its power switch.")
        return
    message = await interaction.followup.send(text, view=stop_view(task) if task else discord.utils.MISSING,
                                              wait=True)
    try:
        img, meta = await asyncio.to_thread(GW.snapshot, interaction.user.id, PRINTER)
    except GatewayDown as exc:
        img, meta = None, {"error": str(exc)}
    if img:
        await message.edit(attachments=[discord.File(io.BytesIO(img), "printer.jpg")])
    else:
        await message.edit(content=f"{text}\nNo picture: {meta.get('error')}.")


if PRINT_CHANNEL:                            # no Stop where the gateway has no print jobs
    tree.command(name="printer", description="What's printing, with a picture and Stop")(printer)


@tree.command(name="log", description="Recent commands you're allowed to see")
async def log_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    try:
        entries = await asyncio.to_thread(GW.log, interaction.user.id, 10)
    except GatewayDown:
        await interaction.followup.send(DOWN, ephemeral=True)
        return
    lines = [f"<t:{int(e['ts'])}:t> {e['person']} via {e['frontend']}: `{e['pv']}` ← {e['value']!r} "
             f"→ {e['verdict']}" for e in entries] or ["(nothing yet)"]
    await interaction.followup.send("\n".join(lines), ephemeral=True)


@client.event
async def on_message(message: discord.Message):
    if message.author.bot or client.user not in message.mentions:
        return
    text = message.content
    for m in (client.user.mention, f"<@!{client.user.id}>"):
        text = text.replace(m, "")
    room = await my_room(message.author)          # fills "my room" per speaker
    hit = POLICY.resolve(text, room=room)
    if not hit:
        low = text.lower()
        if room is None and any(p in low for p in ("my room", "my light", "my fan")):
            await message.reply("I don't know which room is yours yet: ask the owner to add you to "
                                "the policy's `people:`, or use `/control` to pick a room.")
        else:
            await message.reply("I didn't catch a known command. Try `/control` or `/pv-get <PV>`.")
        return
    pv, value = hit
    async with message.channel.typing():
        await message.reply(await write(message.author, pv, value))


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("set HESTIA_DISCORD_TOKEN")
    try:
        client.run(TOKEN)
    except discord.errors.PrivilegedIntentsRequired:
        raise SystemExit("[hestia-bot] Enable 'Message Content Intent' (Developer Portal → your app "
                         "→ Bot → Privileged Gateway Intents), or set HESTIA_BOT_MESSAGE_CONTENT=0 "
                         "for slash-only.")
