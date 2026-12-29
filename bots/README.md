# Hestia Discord bot (`hestia_bot.py`)

Control and query the apartment's PVs from Discord: slash commands, plus free text when
@mentioned ("@Hestia turn on the living room lights").

Every read and write goes through the **write gateway** (`gateway/`), named by the speaker's
Discord user id. The gateway decides what they may see and do (`policy.yaml` `people:`), paces the
servos, waits for the readback and logs the command. The bot holds no Channel Access client.

## Who may do what

- People are listed in `policy.yaml` under `people:` with their `discord:` user id and `rooms:`.
  Everyone controls the shared areas; a roommate also controls their own room; an owner, every
  room. A Discord user who isn't listed gets the shared areas.
- A request outside someone's areas is **refused and logged**. There's no approval prompt.
- "my light" / "my room fan" resolve to the speaker's own room, as the gateway knows them.
- `policy.yaml` is also read here for the phrase `aliases:` and the `/control` picker's `switches:`.
  The old `roles:` and `approvals:` sections are no longer used for authorization.

## Commands

`/control` (area → switch → on/off) · `/pv-get HES:LR:BME1:TEMP` · `/pv-set HES:LR:SW:LIGHT:VAL 1` ·
`/status` · `/log` (recent commands you may see, only to you) · `@Hestia turn on the living room lights`.

Answers say what the device did: ✅ confirmed (with the readback), ⚠️ unconfirmed, 📨 sent (TV keys
report nothing back), 🔒 refused (with the reason).

## Print approvals and Stop

`print_cards.py` shows each print waiting for a resident's OK as a card: the bed picture, the estimate,
the tray it prints from, what the asker's Claude thinks, and **Approve** / **Reject**. Off unless `HESTIA_PRINT_CARDS_CHANNEL_ID`
is set, and only useful with a gateway that has print jobs on
([design](../docs/design/printer-jobs.md)).

After Approve, the card says it's on its way: a big file can take minutes to upload, then the printer's light
blinks for 20 s, then it starts.

Once a print starts, its card has **Stop**, and `/printer` shows whatever is printing, whoever started
it, with a picture and the same button. Any resident may stop any print. It asks once, and says
"stopped" only when the printer does. It's a convenience, not an emergency stop: if it isn't confirmed,
use the printer's touchscreen or power switch.

While a print Hestia started is running, the same channel gets a picture after the first layer, at 10 %
and at 50 %, each with Stop under it. The bot doesn't judge the picture; it asks people to look.
If the printer is using another tray than the approved one, it says so at once and pings the requester.

## Set up

1. Discord Developer Portal → **New Application** → **Bot** → *Reset Token* → `deploy/.env` as
   `HESTIA_DISCORD_TOKEN` (never commit it). Enable **Message Content Intent**.
2. OAuth2 → URL Generator → scopes `bot` + `applications.commands`; perms: Send Messages, Read
   Message History, Embed Links, Attach Files (pictures of a print). Invite to your server.
3. `cp policy.example.yaml policy.yaml`; add each person's Discord id (right-click → *Copy User ID*).
4. Set `HESTIA_GW_SECRET_BOT` in `deploy/.env` (the gateway reads the same one).

## Run

```
HESTIA_DISCORD_TOKEN=... HESTIA_GW_SECRET_BOT=... HESTIA_GATEWAY_URL=http://127.0.0.1:8098 \
HESTIA_POLICY=bots/policy.yaml python bots/hestia_bot.py
```
Set `HESTIA_GUILD_ID` to your server id for instant slash-command sync (global sync can take ~1 h).
