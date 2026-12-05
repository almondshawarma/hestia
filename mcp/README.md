# Hestia MCP (`hestia_mcp.py`)

Exposes the apartment's control system to an LLM as MCP tools, so Claude (or any MCP client) can
*understand* and *operate* Hestia: the apartment-scale version of the self-driving-lab pattern
(observe → recommend → supervised act).

**Tools:** `list_pvs`, `describe`, `get_pv`, `get_history` (InfluxDB), `set_pv`.

## Safety model (the important part)

The model **proposes**; a deterministic gate **disposes**, and the gate isn't in this file. Every
read and write goes through the **write gateway** (`gateway/`) as **one person**, named by that
person's own token (`HESTIA_MCP_TOKEN`; the gateway stores only its hash, in `bots/policy.yaml`
`people:`). So an AI acting for someone sees and controls exactly what they could from the web or
Discord: the same rooms, the same pacing, the same readback check, and every command in the same
changelog under their name.

`set_pv` also needs `HESTIA_MCP_ALLOW_WRITE=1`: the person's own switch for letting an AI act at
all. Default is **observe-only**: read live values and history, and suggest. `get_history` follows
the same privacy rule as live reads.

## Run + connect (stdio)

```
pip install -r mcp/requirements.txt
```
```json
{
  "hestia": {
    "command": "python",
    "args": ["/path/to/hestia/mcp/hestia_mcp.py"],
    "env": {
      "HESTIA_GATEWAY_URL": "http://127.0.0.1:8098",
      "HESTIA_GW_SECRET_MCP": "…", "HESTIA_MCP_TOKEN": "<your own token>",
      "HESTIA_INFLUX_URL": "http://127.0.0.1:8086",
      "HESTIA_INFLUX_TOKEN": "…", "HESTIA_INFLUX_ORG": "helios", "HESTIA_INFLUX_BUCKET": "hestia"
    }
  }
}
```

The gateway listens on the Obelisk's loopback only, so the MCP runs **on the Obelisk** (or behind
a transport that does). Running it on a laptop that can't reach the gateway gives "control
unavailable" for everything.

## Later
- A `suggest` tool that returns candidate automations with rationale (read-only), before any `set_pv`.
