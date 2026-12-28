"""The card a resident approves a print on (docs/design/printer-jobs.md §4, option B).

The bot shows each waiting job as one message: the bed picture, the estimate, what the asker's
Claude thinks of it, and Approve / Reject. The tap goes to the gateway as the person Discord says
tapped; the gateway decides whether they may, checks the printer again and starts it. Nothing is
decided here, and no message text can stand in for a tap.
"""
from __future__ import annotations

import asyncio
import io
import re

import discord

from gateway_client import GatewayClient, GatewayDown

POLL_S = 5.0


def describe_job(job: dict) -> discord.Embed:
    """What someone needs to decide. The recommendation is a model's text: it's labelled as that and
    cut short, and in an embed it can't ping anyone."""
    h, m = divmod(round((job.get("seconds") or 0) / 60), 60)
    e = discord.Embed(title=f"Print {job['name']}?", color=0xE88C2A,
                      description=f"{job['requester']} wants to print this. Is the bed clear, and is "
                                  f"{job['material']} loaded?")
    e.add_field(name="Takes", value=f"{h} h {m:02d} min" if h else f"{m} min")
    e.add_field(name="Uses", value=f"{job.get('grams') or 0:.0f} g of {job['material']}")
    e.add_field(name="Settings", value=f"{job['preset']}, {job.get('layers')} layers")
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
        await interaction.response.defer()          # a confirmed start takes longer than Discord's 3 s
        try:
            answer = await asyncio.to_thread((self.gw or GatewayClient("bot")).print_step,
                                             interaction.user.id, self.step, {"job": self.job})
        except GatewayDown:
            answer = {"verdict": "error", "error": "the gateway is down: nothing was started",
                      "state": "waiting"}
        text, decided = outcome(self.step == "approve", interaction.user.display_name, answer)
        if decided:
            await interaction.edit_original_response(content=text, view=None)
        else:                                       # only to them; the card stays for the others
            await interaction.followup.send(text, ephemeral=True)


def buttons(job: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(PrintButton("approve", job))
    view.add_item(PrintButton("reject", job))
    return view


async def post_cards(client: discord.Client, gw: GatewayClient, channel_id: int) -> None:
    """Post each waiting job once. After a bot restart a job still waiting gets a second card: both
    work, and the gateway takes only the first tap."""
    PrintButton.gw = gw
    posted: set[str] = set()
    while not client.is_closed():
        try:
            for job in await asyncio.to_thread(gw.print_cards):
                if job["id"] in posted:
                    continue
                channel = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
                img = await asyncio.to_thread(gw.print_picture, job["id"])
                if not img:                         # nobody can judge a bed they can't see
                    continue
                who = job.get("requester_discord")
                await channel.send(content=f"<@{who}>" if who else None, embed=describe_job(job),
                                   file=discord.File(io.BytesIO(img), "bed.jpg"), view=buttons(job["id"]),
                                   allowed_mentions=discord.AllowedMentions(
                                       everyone=False, roles=False,
                                       users=[discord.Object(int(who))] if who else False))
                posted.add(job["id"])
        except GatewayDown:
            pass                                    # no gateway, no approvals: try again
        except Exception as exc:  # noqa: BLE001 (a Discord hiccup mustn't end the loop)
            print(f"[hestia-bot] print card: {exc!r}", flush=True)
        await asyncio.sleep(POLL_S)
