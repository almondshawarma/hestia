# Hestia Discord bot (`hestia_bot.py`) — SCAFFOLD

Control & query the apartment's PVs from Discord, role-gated. Slash commands + free-text when
@mentioned; unauthorized writes trigger an owner ✅/❌ approval. Executes over Channel Access.

**Not deployed yet** — needs a bot token + a real `policy.yaml`.

## Authorization (read `policy.py` / `policy.example.yaml`)
- Everyone may **read**. A **write** is allowed iff the target PV is inside the union of scopes the
  requester's Discord roles grant (`role id → scopes` in `policy.yaml`). Owner may do anything.
- Give room D's occupant the `HES:RMD` role → they get `HES:RMD:*` (their room). Them asking for
  `HES:RMA:*` (room A) → owner approval. Room letters key the occupant — see `docs/NAMING.md`.
- This governs **Discord** users. CA access-security (`deploy/*.acf`) governs CA clients — complementary.
  The LLM/bot only *proposes*; this deterministic policy *decides*. Keep authz out of the model.

## Set up the bot
1. Discord Developer Portal → **New Application** → **Bot** → *Reset Token* → put in `deploy/.env` as
   `HESTIA_DISCORD_TOKEN` (never commit it). Enable **Message Content Intent** (needed for @mention text).
2. OAuth2 → URL Generator → scopes `bot` + `applications.commands`; perms: Send Messages, Read Message
   History, Embed Links. Invite to your server.
3. In the server: create roles (`resident`, `HES:RMA`, `HES:RMB`, …). Right-click → *Copy ID* for each
   role and for yourself.
4. `cp policy.example.yaml policy.yaml`; fill in `owner_discord_id` and the role ids.

## Run
```
HESTIA_DISCORD_TOKEN=... EPICS_CA_ADDR_LIST="192.168.8.10 192.168.8.10:5075 192.168.8.10:5076" \
HESTIA_POLICY=bots/policy.yaml python bots/hestia_bot.py
```
Set `HESTIA_GUILD_ID` to your server id for instant slash-command sync (global sync can take ~1h).

## Deploy (compose)
```yaml
hestia-bot:
  build: ../bots
  image: hestia/bot:latest
  restart: unless-stopped
  network_mode: host
  env_file: [./.env]                 # HESTIA_DISCORD_TOKEN (+ HESTIA_GUILD_ID)
  environment:
    EPICS_CA_ADDR_LIST: "192.168.8.10 192.168.8.10:5075 192.168.8.10:5076"
    EPICS_CA_AUTO_ADDR_LIST: "no"
    HESTIA_POLICY: "/app/policy.yaml"
  volumes: ["./hestia-policy.yaml:/app/policy.yaml:ro"]   # keep policy.yaml out of the image
  profiles: ["bots"]                 # only starts with `docker compose --profile bots up -d`
```
Commands: `/light LR on` · `/pv-get HES:LR:BME1:TEMP` · `/pv-set HES:LR:SW:LIGHT:VAL 1` · `/status`,
or `@Hestia turn on the living room lights`.
