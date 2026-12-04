# Hestia alarms (`alarm_bot.py`) — SCAFFOLD

Watches PVs over Channel Access and notifies **Discord** on threshold breaches. Rules are declarative
(`alarms.yaml`); notification backend is abstracted (`DiscordNotifier`) so Telegram/ntfy could drop
in later. Reads only — an alarm bot never writes PVs.

**Not yet deployed.** This is the scaffold; wire it up when you've made a Discord webhook.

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
     build: ../alarms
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
`message`, optional `for:` debounce (`15s`, `2m`). See `alarms.example.yaml`.

## Later
- Rising/falling-edge latching is built in (`--recover` also notifies on clear).
- Natural next step is EPICS-native alarm severities (`.HIGH/.HSV`, `MAJOR/MINOR`) instead of
  bot-side thresholds — closer to how a real facility does it.
