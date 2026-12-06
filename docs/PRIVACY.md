# Privacy & secrets — this repo is PUBLIC

Hestia is a portfolio repo. Assume **anything you commit is public forever** — even if you
delete it later, it stays in the git history and in anyone's clone/fork until the history is
scrubbed *and* the secret is rotated. So the rule is simple: secrets never enter git in the
first place.

## The model: example-in, real-out

Config splits into two files:

- **committed template** — `secrets.example.yaml`, `.env.example`, `config.example.py`:
  the *shape* of the config with placeholder values. Safe, public, documents what's needed.
- **local real file** — `secrets.yaml`, `.env`, `config_local.py`, `calibration_local.py`:
  the *actual* values. **Gitignored.** Never committed.

New contributor flow: `cp secrets.example.yaml secrets.yaml` then fill in. This is already
wired: see `firmware/puck/secrets.example.yaml` and the `.gitignore` entries for
`secrets.yaml`, `*.env`, `config_local.py`, `calibration_local.py`.

## NEVER commit
- Wi-Fi / MQTT / Grafana / any passwords
- API tokens & keys — InfluxDB tokens, Tailscale auth keys, Todoist/Google/cloud creds
- `.env` files, `secrets.yaml`
- Private IPs/hostnames you'd rather not publish, personal data, anyone's real name without
  consent (use handles), photos with faces/addresses in the background
- The private brand skin (`brand.py`, `helios_colors.py`, `helios_manim.py`) — already
  gitignored; the repo runs on the committed neutral fallback

## Safe to commit
- Code, ESPHome YAML (with secrets pulled out via `!secret`), IOC/bridge Python
- `*.example.*` templates, docs, CAD source (`.scad`/`.step`) + STL
- Sample/processed data (small); **raw** data stays local (`analysis/data/raw/` is gitignored)

## Env vars over hardcoding
Runtime services read secrets from the environment, not the source:
```python
BROKER = os.environ["HESTIA_MQTT"]           # not "100.64.x.y" in the file
TOKEN  = os.environ["HESTIA_INFLUX_TOKEN"]
```
Compose passes them through (`environment:` / an untracked `.env` file docker-compose reads
automatically). The IOC/bridge already follow this pattern.

## Catch leaks before they happen (recommended)
Install a scanner as a pre-commit hook so git refuses to commit a key:
```bash
pipx install pre-commit
# add gitleaks to .pre-commit-config.yaml, then:
pre-commit install
```
`gitleaks detect` also scans the whole history on demand.

## If a secret DOES get committed
1. **Rotate it immediately** — assume it's compromised (revoke the token, change the password).
   Scrubbing history does *not* un-leak something already pushed.
2. Remove it from history with `git filter-repo` (or the BFG), then force-push. Coordinate —
   everyone must re-clone.
3. Add a rule so it can't happen again.

## Portfolio note
Doing this *right* is itself the flex: a clean public repo with example-configs, env-based
secrets, and a leak scanner says "I know how to ship" louder than the code does. Screenshot
the dashboards for your portfolio; don't publish live tokens or internal URLs to get them.
