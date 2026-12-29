# Hestia alarms (`alarm_bot.py`)

Watches PVs over Channel Access and notifies **Discord** on threshold breaches. Rules are declarative
(`alarms.yaml`); notification backend is abstracted (`DiscordNotifier`, `BotNotifier`) so
Telegram/ntfy could drop in later. Reads only — an alarm bot never writes PVs.

**Deployed** as the compose service `hestia-alarms` (`deploy/docker-compose.yml`). It posts to
#alerts with the bot token over Discord's REST API, so it doesn't clash with the control bot's
gateway session.

## Watching the write gateway (design R17)

With `HESTIA_GATEWAY_HEALTH_URL` set (the compose file sets `http://127.0.0.1:8098/health`), the
bot also polls the gateway's `/health`. Not `operational` for 60 s
(`HESTIA_GATEWAY_ALARM_AFTER_S`) posts one alarm with the reason and what to do: critical
"control is DOWN" for `not`, a warning for `partly`, and a critical follow-up if `partly` turns
into `not`. An unreachable gateway counts as `not`. When it's back, a recovery note always posts.
It can't report the server itself going down, because it runs there too.

## Saying when a print ends

With `HESTIA_PRINT_JOBS` set (the compose file sets `HES:LR:PRINT1`), the bot posts once when a job
ends: its name, how far it got, how long it took, and a picture of the bed (`print_jobs.py`). The
printer's "complete" lasts under 0.1 s, too short to see, so the end is running → not running, held
for 10 s. It goes to the channel with the print cards (`HESTIA_PRINT_CARDS_CHANNEL_ID`), or to the alarm
channel if that isn't set or refuses the post. A printer fault is an alarm of its own, and stays there.

A reading whose severity is INVALID (the device isn't answering, so it's only the last value) is skipped:
no rule fires or clears on it.

`how_it_ended()` names it: "failed" if the printer reported a fault, "stopped" if it was seen stopping or
ended short of 100 %, "finished" otherwise. A power cut mid-print may read as "stopped".

If someone asked Hestia for that print, the message names and pings them. The bot tells the gateway how the
print ended, which goes in the job's record, and the gateway answers whose it was.

The picture comes from the write gateway, so it's logged like everyone's. Put the same random
`HESTIA_GW_SECRET_ALARMS` in `deploy/.env` for both; without it the message goes out as text and says
so. The bot also needs **Attach Files** in the channel; if Discord refuses the picture, the text is
sent without it.

## Go live
1. In Discord: Server Settings → Integrations → Webhooks → New Webhook, copy the URL.
2. `cp alarms.example.yaml alarms.yaml` and tune the rules.
3. Test without spamming the channel:
   ```
   HESTIA_DISCORD_WEBHOOK='' EPICS_CA_ADDR_LIST="192.168.8.10 192.168.8.10:5075" \
     python alarms/alarm_bot.py --config alarms/alarms.yaml --dry-run
   ```
   (empty webhook + `--dry-run` just prints; drop `--dry-run` and set the webhook to post for real.)
4. Deploy as a compose service (put the webhook in the gitignored `deploy/.env` as
   `HESTIA_DISCORD_WEBHOOK`, add `alarms` to `.gitignore`):
   ```yaml
   hestia-alarms:
     build: {context: .., dockerfile: alarms/Dockerfile}
     image: hestia/alarms:latest
     restart: unless-stopped
     network_mode: host
     env_file: [./.env]
     environment:
       EPICS_CA_ADDR_LIST: "192.168.8.10 192.168.8.10:5075"   # puck :5064 + printer :5075
       EPICS_CA_AUTO_ADDR_LIST: "no"
     command: ["python", "alarm_bot.py", "--config", "alarms.yaml"]
   ```
   (A matching `Dockerfile` — python:3.12-slim, `pip install -r requirements.txt`, copy `*.py`
   + `alarms.yaml` — is the last piece before deploy.)

## Rule format
`name`, `pv`, `when` (`<op> <number>`: `== != > < >= <=`), `severity` (`info|warning|critical`),
`message`, optional `for:` debounce (`15s`, `2m`), optional `unless:` (`pv` + `in: [...]`): while
that text PV reads one of the listed states, the breach is normal and the rule stays quiet. List the
states where it's normal, so a state nobody has seen yet still alarms. See `alarms.example.yaml`.

## Later
- Rising/falling-edge latching is built in (`--recover` also notifies on clear).
- Natural next step is EPICS-native alarm severities (`.HIGH/.HSV`, `MAJOR/MINOR`) instead of
  bot-side thresholds — closer to how a real facility does it.
