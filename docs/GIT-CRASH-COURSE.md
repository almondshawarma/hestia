# Git crash course (for the Hestia team)

You don't need to be a git wizard — you need the daily loop, branches, and pull requests.
This gets you productive and keeps the repo clean. (CPEN/MEEN/econ — this is a portfolio
skill on its own; put "collaborative git workflow" on the résumé and mean it.)

## Mental model in one breath
Git tracks **snapshots** of the project over time. You make changes, **stage** the ones you
want (`add`), **snapshot** them with a message (`commit`), and **publish** to GitHub (`push`).
GitHub is just the shared home for those snapshots. Everyone works on their own **branch** and
merges via a **pull request** so nothing lands unreviewed on `main`.

## One-time setup
```bash
git config --global user.name  "Your Name"
git config --global user.email "you@tamu.edu"
git lfs install                 # THIS REPO USES LFS for STL/STEP/PNG — do this or big files break
git clone https://github.com/almondshawarma/hestia
cd hestia
```

## The daily loop (memorize this)
```bash
git switch main && git pull        # 1. start from the latest main
git switch -c firmware/co2-puck    # 2. make a branch for your task (see naming below)
# ... edit files ...
git status                         # 3. see what changed
git add firmware/puck/puck.yaml    # 4. stage the changes you mean to keep
git commit -m "Add SCD40 CO2 to the puck config"   # 5. snapshot with a clear message
git push -u origin firmware/co2-puck               # 6. publish your branch
# 7. open a Pull Request on GitHub (see below)
```
`git add -A` stages everything; prefer naming files so you don't accidentally commit junk.

## Writing commit messages
- **Imperative mood, one line, ~50 chars:** "Add leak sensor to bathroom puck" — not "added
  stuff" or "fixed it". Think: *"If applied, this commit will ___."*
- One logical change per commit. If you're typing "and", it's probably two commits.
- Add a body (blank line, then prose) when the *why* isn't obvious.

Good: `Fix BME280 self-heating offset (was reading +2C)`
Bad:  `update`, `asdf`, `final FINAL v2`

## Branch naming
`<area>/<short-description>` — e.g. `firmware/co2-puck`, `ioc/light-actuator`,
`cad/flipper-fit`, `docs/build-night-typos`. Never commit straight to `main`.

## Pull requests (how work lands)
1. Push your branch, click **"Compare & pull request"** on GitHub.
2. Title = what it does; description = why + how you tested it.
3. Aman (or a teammate) reviews, comments, approves.
4. **Squash and merge** into `main`, then delete the branch.
5. Locally: `git switch main && git pull` to pick it up.

PRs are where review, discussion, and history live — always merge through them, even solo.

## Staying in sync / rebasing (gently)
When `main` moved while you were working:
```bash
git switch main && git pull
git switch your-branch
git rebase main        # replays YOUR commits on top of the new main — clean, linear history
```
If a conflict appears: git marks the file with `<<<<<<<`/`=======`/`>>>>>>>`. Edit to the
version you want, delete the markers, then `git add <file>` and `git rebase --continue`.
Bail out anytime with `git rebase --abort`.

**The one rebase rule:** only rebase branches that are *yours and unpushed-or-unshared*.
Never rebase `main` or a branch someone else is building on — you'll rewrite shared history.
When in doubt, `git pull --rebase` on your own branch is safe; leave `main` alone.

## Undo cheatsheet (you will need these)
```bash
git restore <file>              # discard un-staged changes to a file
git restore --staged <file>     # un-stage (keep the edits)
git commit --amend              # fix the LAST commit's message/content (only if unpushed)
git revert <hash>               # safely undo a commit that's already on main (makes a new commit)
git reflog                      # "I lost a commit" — it's almost always still here
```
`git reset --hard` deletes work permanently — avoid unless you're sure.

## Good practices (the whole list)
- **Pull before you push.** Start every session from a fresh `main`.
- **Small, frequent commits** beat one giant one — easier to review and to revert.
- **Never commit secrets** (wifi/MQTT passwords, tokens, `.env`, `secrets.yaml`). See
  `docs/PRIVACY.md` — this repo is public.
- **Never commit generated junk** (`__pycache__`, `.esphome/`, `venv/`) — `.gitignore` handles
  it; don't `git add -f` around it.
- **Write the PR description like a lab note:** what, why, how you tested.
- Ask before force-pushing anything shared.

## When stuck
`git status` tells you almost everything. Paste it (and what you tried) in the group chat —
asking early beats a tangled history.
