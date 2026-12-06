# Remote MCP: a roommate's own Claude, through the gateway

**Tier 2:** it lets other people's AI clients read and operate devices over the tailnet, and it
widens a Tailscale grant. **Addendum to** [`write-gateway.md`](write-gateway.md); it adds a
front-end, and changes the gateway only where §6 below says.
**Reviewer (gate before the Obelisk and the tailnet grant):** Aman.
**Status:** drafted by Claude 2026-12-05; **reviewed and approved by Aman 2026-12-05**, with the
need and acceptance check accepted as drafted. Baselined in Aman's private homelab repo
(`9735caf`), moved here 2026-12-06; changes are pull requests Aman reviews. **Built and deployed
2026-12-06**, verified over the tailnet (see §7).

## 1. Need and ConOps

**Need (draft).** A roommate can let their own Claude, on their own laptop, see and (if they
choose) operate what's theirs in Hestia, without a shell on the Obelisk and without holding any of
the server's secrets, under the same policy, pacing and changelog as the web and Discord.

**Today.** The MCP speaks stdio, so it must run where the gateway is reachable: the Obelisk's
loopback. Aman runs it over `ssh`. A roommate can't, and shouldn't get a shell to try: a shell on
the Obelisk is all of Helios, not just Hestia.

**Normal.** A roommate makes a token on their laptop and sends Aman only its hash, then adds the
server to Claude Code once, with the token. They ask "is my room
warm?" → Claude calls `get_pv` → HTTPS over the tailnet to `tailscale serve` → serve sets their
Tailscale login and forwards to the MCP on loopback → the MCP checks their token *and* that the token
belongs to that login (through the gateway) → reads through the gateway → answers.

**Off-normal.**
| Situation | What should happen |
|---|---|
| No token, a wrong one, or someone else's (roommate D's token from roommate A's login) | 401 before any tool runs; nothing returned |
| Token's owner has no Tailscale login in the policy | 401: remote use needs both |
| Claude tries `set_pv` without the person's opt-in header | Refused by the MCP; nothing reaches the gateway |
| A model loop hammers writes | Gateway R14: refused past 20/min, logged |
| Token revoked (hash removed from the policy) | The next request is 401; no restart |
| Gateway down | Tools answer "control unavailable"; R17 alarms |

## 2. Acceptance check (draft)

1. **Same view.** Through the remote MCP, a roommate's `list_pvs` equals their web view: shared
   areas + their room, never another room.
2. **Both factors.** No token, a wrong token, and a valid token from another person's Tailscale
   login each get 401, with no tool result. Tested for every roommate pair.
3. **Writes are opt-in.** Without `X-Hestia-Allow-Write: 1`, `set_pv` is refused without a gateway
   call. With it, the gateway's verdict comes back and the log names the person, front-end `mcp`.
4. **Only via serve.** The MCP binds loopback; from the LAN and the tailnet's raw IP, the port is
   refused at connect. A request without the serve identity header is 401.
5. **No server secret leaves the Obelisk.** A roommate's client config holds only their own token
   (inspection of the setup steps).
6. **Revocation.** Removing a person's `mcp_token_sha256` makes their next request 401.

## 3. Requirements

| ID | The remote MCP shall… | Rationale | Ver. | Source |
|---|---|---|---|---|
| M1 | act for exactly one person per request, named by their token **and** their Tailscale login, both resolving to the same person; otherwise 401 | a leaked token alone is useless from someone else's login | T | A2 |
| M2 | read and write only through the gateway, with that person's identity | one policy, one log (R1) | T, I | A1, A3 |
| M3 | refuse `set_pv` unless the request carries the person's opt-in | the person's own consent to an AI acting (as `HESTIA_MCP_ALLOW_WRITE` for stdio) | T | A3 |
| M4 | be reachable only through `tailscale serve` (loopback bind; Host checked) | same trust boundary as the web (R12a's reasoning) | T | A4 |
| M5 | hold every server secret on the Obelisk; the client holds only its person's token, which the person makes on their own machine (only its hash reaches Aman) | roommates' laptops aren't ours to secure, and a token Aman never saw is one he can't leak | I | A5 |
| M6 | re-check the person on every request, with no cache | revocation is immediate | T | A6 |

## 4. Alternatives

Weights, fixed before scoring: **secrets and gateway stay on the Obelisk** 35 % · **identity
strength** 25 % · **effort** 15 % · **AI use is the person's revocable choice** 15 % · **setup
simplicity for a roommate** 10 %. Scores 1–5.

| Option | Off-host | Identity | Effort | Consent | Simple | **Weighted** |
|---|---|---|---|---|---|---|
| **A. HTTP MCP on the Obelisk behind `tailscale serve`; personal token bound to the Tailscale login** | 5 | 5 | 3 | 5 | 3 | **4.50** |
| B. Give roommates `ssh` and the stdio MCP, as Aman has | 2 | 4 | 5 | 3 | 4 | 3.30 |
| C. Roommates run the MCP locally; expose the gateway on the tailnet | 1 | 4 | 4 | 5 | 2 | 2.90 |
| D. As A, but identity from `serve` alone, no token | 5 | 3 | 5 | 1 | 5 | 3.90 |

- **B** gives a shell on the homelab to reach one service.
- **C** breaks R12a (the gateway reachable from the Obelisk only) and puts the MCP front-end secret
  on four laptops.
- **D** is the closest. It makes AI access automatic for anyone with web access, so nobody chose it,
  and it can't be revoked without revoking the web too.

**Decision: A.** **Sensitivity:** D overtakes A only if setup simplicity carries ≥ 31 % of the
weight, or if revocable consent counts for nothing (D only ties at 0 %).

## 5. Hazards and failure modes

The hazards are those of the gateway (§6 there): privacy first, then servo wear. New here:

| Part | Failure mode | Effect | Cause | Detection | Sev. | Mitigation |
|---|---|---|---|---|---|---|
| Token | leaked (a config file, a screenshot) | someone acts as the roommate | plaintext in the Claude config | — | Med | M1: useless without that person's Tailscale login; M6 revocation |
| Model | prompt injection or a bad plan writes a device | a light or the TV changes | untrusted text in the conversation | the log | Low–Med | M3 opt-in; the gateway limits it to the person's own things, paced, rate-limited, logged |
| Endpoint | published beyond the tailnet | the endpoint is on the internet | `tailscale funnel` instead of `serve` | `tailscale serve status` says "tailnet only" | High | never funnel; post-deploy check; tokens still required |
| Endpoint | DNS rebinding from a browser | a web page talks to the MCP | browser on the Obelisk | — | Low | M4 Host check + bearer token |
| Identity header | forged `Tailscale-User-Login` | claims another login | client sets the header | — | High | serve strips and sets it; loopback bind means serve is the only way in (as for the web) |

## 6. Interfaces

| Boundary | Protocol | Who may change it |
|---|---|---|
| Roommate's client → MCP | MCP Streamable HTTP at `https://<obelisk tailnet name>:9098/mcp`; `Authorization: Bearer <own token>`; optional `X-Hestia-Allow-Write: 1` | Aman, by PR |
| `serve` → MCP | HTTP to `127.0.0.1:8089`; serve sets `Tailscale-User-Login` | Aman (the host's serve config) |
| MCP → gateway | unchanged, plus **`X-Hestia-Tailscale: <login>`** on MCP calls: when present, the token's person must have that `tailscale` login, else `unknown` | Aman, by PR |
| Tailnet policy | `autogroup:shared` grant gains `obelisk:9098` | Aman only (the tailnet policy is kept in his private homelab repo and applied in the admin console) |

## 7. Verification

| Req. | Step | Expected | Evidence |
|---|---|---|---|
| M1 | each roommate pair: A's token from B's login; no token; wrong token | 401, no tool result | `gateway/tests/test_remote_mcp.py`; gateway `test_policy.py` |
| M2, A1 | `list_pvs` per person vs `/pvs` | identical | `test_remote_mcp.py` |
| M3 | `set_pv` with and without the header | refused without a gateway call; then the gateway's verdict | `test_remote_mcp.py` |
| M4 | connect from the LAN and the tailnet IP to 8089; a request without the serve header | refused; 401 | post-deploy check; `test_remote_mcp.py` |
| M5 | read the roommate setup steps | only their token in their config | inspection, `mcp/README.md` |
| M6 | delete the hash, call again | 401 | `test_remote_mcp.py` |

**Review gate:** Aman reviews this before the tailnet grant changes and before the service runs on
the Obelisk. **Open risks:** tokens live in plain text in each roommate's Claude config (accepted,
bounded by M1/M6); prompt injection can still use whatever the person allowed (bounded by M3 and the
gateway); Claude's desktop and web apps are understood to connect remote MCP servers from
Anthropic's side, which can't reach a tailnet-only endpoint, so Claude Code (or a local bridge) is
the supported client. To verify with one roommate before relying on it.
