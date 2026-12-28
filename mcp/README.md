# Hestia MCP (`hestia_mcp.py`)

Exposes the apartment's control system to an LLM as MCP tools, so Claude (or any MCP client) can
*understand* and *operate* Hestia: the apartment-scale version of the self-driving-lab pattern
(observe → recommend → supervised act).

**Tools:** `list_pvs`, `describe`, `get_pv`, `get_history` (InfluxDB), `set_pv`, `tv_screenshot`
(what the living-room TV shows now, as an image), `snapshot` (a picture of a device now: the
printer's own camera, or a TV's screen). Both are reads, logged under your name. `printer_status` is
everything the 3D printer reports in one call, including what's in its four trays and whether it's
answering at all.

Where print jobs are on (`HESTIA_MCP_PRINT=1`; the simulated printer only, for now): `print_prepare`
(slice a model, get the bed picture), `print_submit` (ask for approval) and `print_jobs` (which also lists the pictures taken while a job printed). The first two
need the same opt-in as `set_pv`. No tool approves or stops a print, and the gateway refuses both from
here: a resident does that on Discord ([design](../docs/design/printer-jobs.md)).

## Safety model (the important part)

The model **proposes**; a deterministic gate **disposes**, and the gate isn't in this file. Every
read and write goes through the **write gateway** (`gateway/`) as **one person**, named by that
person's own token (the gateway stores only its hash, in `bots/policy.yaml` `people:`). So an AI
acting for someone sees and controls exactly what they could from the web or Discord: the same
rooms, the same pacing, the same readback check, and every command in the same changelog under
their name.

`set_pv` also needs the person's own opt-in to let an AI act at all. Default is
**observe-only**: read live values and history, and suggest. `get_history` follows the same privacy
rule as live reads.

## Use it from your own Claude (roommates)

The server runs on the house server; your Claude reaches it over the tailnet, through the same
Tailscale share as the dashboard. Every request needs **two things that name the same person**:
your token, and your Tailscale login (which `tailscale serve` adds; you don't). A token alone, or
from someone else's login, gets 401.

1. **Make your token on your own machine.** Only its hash leaves it:
   ```
   python -c "import secrets,hashlib;t=secrets.token_urlsafe(32);print('token (keep):',t);print('hash (send):',hashlib.sha256(t.encode()).hexdigest())"
   ```
   Send the **hash** to the house admin; they add it to the policy as your `mcp_token_sha256`.
   Your Tailscale login must be in the policy too (it is, if the dashboard knows you).
2. **Add the server to Claude Code** (the admin gives you the address):
   ```
   claude mcp add --scope user --transport http hestia https://<server>.<tailnet>.ts.net:9098/mcp --header "Authorization: Bearer <your token>"
   ```
   To let Claude act, not just look, add `--header "X-Hestia-Allow-Write: 1"`. You can remove it
   any time; writes are still checked, paced and logged by the gateway either way.
3. Ask Claude "what can you see in Hestia?". It should list the shared areas and your room.

Claude Code connects from your machine, so it can reach a tailnet-only address. Claude's desktop
and web apps are understood to connect remote servers from Anthropic's side, which can't, so use
Claude Code. To stop, remove the server (`claude mcp remove hestia`) or ask the admin to delete your
hash; the next request is refused.

## Run it

**HTTP, for everyone (`--http`; the compose service `hestia-mcp`).** Binds `127.0.0.1:8089`.
Publish it with `tailscale serve --bg --https=9098 http://127.0.0.1:8089` (serve, **never
funnel**), and set `HESTIA_MCP_ALLOWED_HOSTS` to the server's tailnet name so the Host check
accepts it. Serve strips any `Tailscale-User-Login` a client sends and sets the real one, and the
loopback bind makes serve the only way in, which is why that header can be trusted.

**stdio, for the server's owner over ssh.** One person per process, named by `HESTIA_MCP_TOKEN`;
writes need `HESTIA_MCP_ALLOW_WRITE=1`. A wrapper on the server reads the secrets there, so the
client runs `ssh <server> <wrapper>`:
```
pip install -r mcp/requirements.txt
HESTIA_GW_SECRET_MCP=… HESTIA_MCP_TOKEN=… python mcp/hestia_mcp.py
```

Env: `HESTIA_GATEWAY_URL` (`http://127.0.0.1:8098`), `HESTIA_GW_SECRET_MCP`,
`HESTIA_MCP_BIND`/`HESTIA_MCP_PORT` (HTTP), `HESTIA_MCP_ALLOWED_HOSTS`, `HESTIA_INFLUX_URL`/
`_TOKEN`/`_ORG`/`_BUCKET`, optional `HESTIA_ROOM_OCCUPANTS` (who lives where, kept out of the
source).

Tests: `python -m pytest gateway/tests/test_remote_mcp.py` (a real gateway and the real server,
driven by the MCP SDK's client).

## Later
- Move to MCP SDK 2.x (`FastMCP` became `MCPServer`); pinned `<2` until then.
- A `suggest` tool that returns candidate automations with rationale (read-only), before any `set_pv`.
