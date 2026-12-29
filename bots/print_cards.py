"""The card a resident approves a print on (docs/design/printer-jobs.md §4, option B), and Stop (P14).

The bot shows each waiting job as one message: the bed picture, the estimate, what the asker's
Claude thinks of it, and Approve / Reject. The tap goes to the gateway as the person Discord says
tapped; the gateway decides whether they may, checks the printer again and starts it. Nothing is
decided here, and no message text can stand in for a tap.

Stop is on the card once its print has started, under each picture taken while it prints (after the
first layer, at 10 % and at 50 %: P17), and under `/printer`, which shows whatever is printing,
whoever started it. It asks once, only of the person who tapped; the outcome is said in the
channel, because the print may be someone else's.
"""
from __future__ import annotations

import asyncio
import io
import re

import discord

from gateway_client import GatewayClient, GatewayDown

POLL_S = 5.0


_COLORS = {"black": (0, 0, 0), "white": (255, 255, 255), "gray": (128, 128, 128), "red": (220, 30, 30),
           "orange": (245, 140, 40), "yellow": (250, 230, 50), "green": (40, 160, 60),
           "blue": (40, 90, 210), "purple": (130, 60, 170), "pink": (240, 130, 180), "brown": (120, 75, 40)}


def color_word(color) -> str:
    """The nearest plain word for a tray's #RRGGBB, for someone about to pick up their phone and tap."""
    m = re.fullmatch(r"#([0-9A-Fa-f]{2})([0-9A-Fa-f]{2})([0-9A-Fa-f]{2})", str(color or ""))
    if not m:
        return "color not set"
    rgb = [int(x, 16) for x in m.groups()]
    return min(_COLORS, key=lambda w: sum((a - b) ** 2 for a, b in zip(rgb, _COLORS[w])))


def describe_job(job: dict) -> discord.Embed:
    """What someone needs to decide. The recommendation is a model's text: it's labelled as that and
    cut short, and in an embed it can't ping anyone."""
    h, m = divmod(round((job.get("seconds") or 0) / 60), 60)
    e = discord.Embed(title=f"Print {job['name']}?", color=0xE88C2A,
                      description=f"{job['requester']} wants to print this. Is the bed clear?")
    e.add_field(name="Takes", value=f"{h} h {m:02d} min" if h else f"{m} min")
    e.add_field(name="Uses", value=f"{job.get('grams') or 0:.0f} g of {job['material']}")
    e.add_field(name="From", value=f"tray {job.get('tray')}, set up as {job['material']}, "
                                   f"{color_word(job.get('tray_color'))}")
    e.add_field(name="Settings", value=f"{job['preset']}, {job.get('layers')} layers")
    if job.get("warnings"):
        e.add_field(name="The slicer warns", inline=False,
                    value=discord.utils.escape_markdown(str(job["warnings"]))[:900])
    e.add_field(name="Claude's recommendation", inline=False,
                value=discord.utils.escape_markdown(str(job.get("recommendation") or "none"))[:900])
    e.add_field(name="Expires", value=f"<t:{int(job['expires'])}:R>", inline=False)
    e.set_image(url="attachment://bed.jpg")
    e.set_footer(text=f"job {job['id']} · any resident may decide")
    return e


def outcome(approve: bool, person: str, answer: dict) -> tuple[str, bool]:
    """(what to say, is the job decided?) An undecided job keeps its buttons."""
    if answer.get("verdict") == "confirmed":
        return f"✅ {person} approved it, and the printer started.", True
    if answer.get("verdict") == "done" and not approve:
        return f"❌ {person} rejected it.", True
    decided = answer.get("state") != "waiting"
    mark = "⚠️" if answer.get("verdict") in ("unconfirmed", "error") else "🔒"
    return f"{mark} {answer.get('error') or 'no answer'}", decided


class PrintButton(discord.ui.DynamicItem[discord.ui.Button],
                  template=r"print:(?P<step>approve|reject):(?P<job>[0-9a-z]{4,20})"):
    """The job is in the button's own id, so a card posted before a restart still works."""
    gw: GatewayClient | None = None         # set by post_cards; one per process

    def __init__(self, step: str, job: str):
        super().__init__(discord.ui.Button(
            label="Approve" if step == "approve" else "Reject", custom_id=f"print:{step}:{job}",
            style=discord.ButtonStyle.success if step == "approve" else discord.ButtonStyle.secondary))
        self.step, self.job = step, job

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button,
                             match: re.Match[str], /):
        return cls(match["step"], match["job"])

    async def callback(self, interaction: discord.Interaction):
        if self.step == "approve":      # an upload can take minutes, and one tap is enough
            was = interaction.message.content if interaction.message else ""
            await interaction.response.edit_message(view=None, content=(
                f"⏳ {interaction.user.display_name} approved it. Sending it to the printer; its light "
                "blinks for 20 s before anything moves."))
        else:
            await interaction.response.defer()
        try:
            answer = await asyncio.to_thread((self.gw or GatewayClient("bot")).print_step,
                                             interaction.user.id, self.step, {"job": self.job})
        except GatewayDown:             # or it's up, and only its answer is missing
            answer = {"verdict": "error", "state": "waiting", "error": "Hestia didn't answer"
                      + (", so it may still start: look at the printer" if self.step == "approve" else "")}
        text, decided = outcome(self.step == "approve", interaction.user.display_name, answer)
        if decided:
            started = answer.get("verdict") == "confirmed" and answer.get("task_id")
            await interaction.edit_original_response(content=text,
                                                     view=stop_view(started) if started else None)
        else:                                       # only to them; the card stays for the others
            if self.step == "approve":
                await interaction.edit_original_response(content=was, view=buttons(self.job))
            await interaction.followup.send(text, ephemeral=True)


class StopButton(discord.ui.DynamicItem[discord.ui.Button],
                 template=r"printstop:(?P<step>ask|yes):(?P<task>[0-9A-Za-z-]{1,39})"):
    """`ask` is the button everyone sees; `yes` is the question it puts to whoever tapped. The print's
    own id is in both, so a tap on an old message can't stop a newer print."""

    def __init__(self, step: str, task: str):
        super().__init__(discord.ui.Button(label="Stop" if step == "ask" else "Yes, stop it",
                                           custom_id=f"printstop:{step}:{task}",
                                           style=discord.ButtonStyle.danger))
        self.step, self.task = step, task

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button,
                             match: re.Match[str], /):
        return cls(match["step"], match["task"])

    async def callback(self, interaction: discord.Interaction):
        if self.step == "ask":
            await interaction.response.send_message(
                "Stop this print? It can't be resumed. (To keep printing, dismiss this message.)",
                view=stop_view(self.task, "yes"), ephemeral=True)
            return
        # take the button away first: stopping can take a minute, and one tap is enough
        await interaction.response.edit_message(content="Stopping…", view=None)
        try:
            answer = await asyncio.to_thread((PrintButton.gw or GatewayClient("bot")).print_step,
                                             interaction.user.id, "stop", {"task": self.task})
        except GatewayDown:
            answer = {"verdict": "error", "error": "Hestia didn't answer, so the print may still be "
                      "going: stop it at its touchscreen, or its power switch"}
        text, public = stop_outcome(interaction.user.display_name, answer)
        await interaction.edit_original_response(content=text)
        if public:
            await interaction.followup.send(text, allowed_mentions=discord.AllowedMentions.none())


def stop_view(task: str, step: str = "ask") -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(StopButton(step, task))
    return view


def stop_outcome(person: str, answer: dict) -> tuple[str, bool]:
    """(what to say, does the whole channel need to hear it?)"""
    name = f"`{answer['name'].replace('`', '')}`" if answer.get("name") else "the print"
    if answer.get("verdict") == "confirmed":
        return f"🛑 {person} stopped {name}. The printer says it has stopped.", True
    if answer.get("verdict") in ("unconfirmed", "error"):
        return f"⚠️ {person} tried to stop {name}, not confirmed: {answer.get('error')}.", True
    return f"🔒 Not stopped: {answer.get('error') or 'no answer'}.", False


def describe_printer(pvs: dict, device: str) -> tuple[str, str | None]:
    """(what the printer is doing, the id of the print that can be stopped). `pvs` as the gateway
    gives them: severity 3 means the printer isn't answering and these are its last values."""
    got = {s: pvs.get(f"{device}:{s}") or {} for s in ("STAT", "JOB", "TASKID", "PROG", "ETA")}
    v = {s: e.get("value") for s, e in got.items()}
    if not got["STAT"].get("connected"):
        return "⚠️ Hestia can't reach the printer.", None
    task = str(v["TASKID"] or "") or None
    name = f"`{str(v['JOB'] or 'no name').replace('`', '')}`"
    if got["STAT"].get("severity", 0) >= 3:
        return "⚠️ The printer isn't answering." + (
            f" It was last seen {v['STAT']}: {name}." if task else ""), task
    if not task:
        return f"The printer is {v['STAT']}. Nothing to stop.", None
    left = round((v["ETA"] or 0) / 60)
    return f"**{v['STAT']}** · {name} · {v['PROG'] or 0:.0f} %" + (f" · {left} min left" if left else ""), task


def buttons(job: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(PrintButton("approve", job))
    view.add_item(PrintButton("reject", job))
    return view


HEADLINES = {"first layer": "First layer done", "10 %": "10 % done", "50 %": "Halfway",
             "wrong tray": "⚠️ Printing from the wrong tray"}


def describe_update(u: dict) -> str:
    """What goes with a picture taken while a print runs (P17). It asks a person to look: nothing here
    has judged the picture."""
    due = u["milestones"].split(", ")
    bits = [f"**{HEADLINES.get(due[-1], due[-1])}**", f"`{u['name'].replace('`', '')}`",
            f"{u.get('progress') or 0:.0f} %"]
    if u.get("layer"):
        bits.append(f"layer {u['layer']}" + (f" of {u['layers']}" if u.get("layers") else ""))
    if left := round((u.get("left_s") or 0) / 60):
        bits.append(f"about {left} min left")
    look = (f"No picture: {u['error']}. Have a look at the printer if you can." if u.get("error") else
            "Does it look right? If not, any resident can stop it.")
    if "wrong tray" in due:
        look = (f"It was approved for tray {u.get('tray')}, and the printer is using tray "
                f"{u.get('tray_in_use') or '?'}. {look}")
    return f"{' · '.join(bits)}\n{look} (<t:{int(u['taken_at'])}:t>)"


def ping(who) -> discord.AllowedMentions:
    return discord.AllowedMentions(everyone=False, roles=False,
                                   users=[discord.Object(int(who))] if who else False)


async def post_waiting(channel, gw: GatewayClient, posted: set) -> None:
    for job in await asyncio.to_thread(gw.print_cards):
        if job["id"] in posted:
            continue
        img = await asyncio.to_thread(gw.print_picture, job["id"])
        if not img:                                 # nobody can judge a bed they can't see
            continue
        who = job.get("requester_discord")
        await channel.send(content=f"<@{who}>" if who else None, embed=describe_job(job),
                           file=discord.File(io.BytesIO(img), "bed.jpg"), view=buttons(job["id"]),
                           allowed_mentions=ping(who))
        posted.add(job["id"])


async def post_updates(channel, gw: GatewayClient, posted: set) -> None:
    """The picture with Stop under it, and Stop without the picture if there is none. The asker is
    pinged for the first layer, when most prints go wrong, and for a wrong tray."""
    for u in await asyncio.to_thread(gw.print_updates):
        if (u["job"], u["n"]) in posted:
            continue
        img = None if u.get("error") else await asyncio.to_thread(gw.print_picture, u["job"], n=u["n"])
        if not img and not u.get("error"):
            u = {**u, "error": "it couldn't be fetched"}
        urgent = any(m in u["milestones"] for m in ("first layer", "wrong tray"))
        who = u.get("requester_discord") if urgent else None
        await channel.send(content=(f"<@{who}> " if who else "") + describe_update(u),
                           view=stop_view(u["task_id"]), allowed_mentions=ping(who),
                           **({"file": discord.File(io.BytesIO(img), "print.jpg")} if img else {}))
        posted.add((u["job"], u["n"]))


async def post_cards(client: discord.Client, gw: GatewayClient, channel_id: int) -> None:
    """Post each waiting job, and each picture of a running print, once. After a bot restart a job
    still waiting gets a second card, and a running print's newest picture a second post: every button
    works, and the gateway takes only the first tap."""
    PrintButton.gw = gw
    posted: set = set()
    while not client.is_closed():
        for post in (post_waiting, post_updates):   # one failing mustn't cost the other
            try:
                await post(client.get_channel(channel_id) or await client.fetch_channel(channel_id),
                           gw, posted)
            except GatewayDown:
                pass                                # no gateway, no approvals: try again
            except Exception as exc:  # noqa: BLE001 (a Discord hiccup mustn't end the loop)
                print(f"[hestia-bot] {post.__name__}: {exc!r}", flush=True)
        await asyncio.sleep(POLL_S)
