# Hestia MCP (`hestia_mcp.py`) — SCAFFOLD

Exposes the apartment's control system to an LLM as MCP tools, so Claude (or any MCP client) can
*understand* and *operate* Hestia — the apartment-scale version of the self-driving-lab /
autonomous-experimentation pattern (observe → recommend → supervised act).

**Tools:** `list_pvs`, `describe`, `get_pv`, `get_history` (InfluxDB), `set_pv` (write — gated).

## Safety model (the important part)
The model **proposes**; a deterministic gate **disposes**. `set_pv` is refused unless:
- `HESTIA_MCP_ALLOW_WRITE=1`, **and**
- the PV matches `HESTIA_MCP_SCOPE` (space-separated globs, e.g. `"HES:LR:SW:*"`).

Default = **observe-only** (no scope → nothing writable). That's the safe first rung: let the model
read live values + history and *suggest* automations, and only widen the scope once you trust it.
Authorization is never the model's call — same principle as the Discord bot's `policy.yaml`.

## Run + connect (Claude Desktop, stdio)
```
pip install -r mcp/requirements.txt
```
Add to Claude Desktop's `mcpServers` config:
```json
{
  "hestia": {
    "command": "python",
    "args": ["/path/to/hestia/mcp/hestia_mcp.py"],
    "env": {
      "EPICS_CA_ADDR_LIST": "192.168.8.10 192.168.8.10:5075 192.168.8.10:5076",
      "EPICS_CA_AUTO_ADDR_LIST": "no",
      "HESTIA_INFLUX_URL": "http://192.168.8.10:8086",
      "HESTIA_INFLUX_TOKEN": "…", "HESTIA_INFLUX_ORG": "helios", "HESTIA_INFLUX_BUCKET": "hestia"
    }
  }
}
```
(For remote/tailnet use, run with an SSE transport instead of stdio and point the client at the URL.)

## Later
- Per-actor scopes (share the bot's `policy.yaml`) once multiple agents/users hit the MCP.
- A `suggest` tool that returns candidate automations with rationale (read-only), before any `set_pv`.
