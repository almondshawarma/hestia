# The `house` plugin

Lets your own Claude find, borrow and log the house's parts and tools, look things up in the shared manuals, and
keep the groceries and shopping lists. Every change is saved under your name. It also knows the addresses of the house's web pages, so you can ask it for them.

**You need:** a computer with [Claude Code](https://code.claude.com/docs/en/overview) and Tailscale on it, both signed
in as you. The house admin sends you the server name and makes your Part-DB and Grocy accounts.

**Want your Claude to help?** Give it this page and the server name. It can do step 3 and walk you through the rest.

## Set it up (about 15 minutes)

**1. Sign in to Part-DB.** Open `https://<server name>:9443` with Tailscale on. Use the name and temporary password you
were given. It takes you to your settings: under **Change password**, set your own.

**2. Make a token for your Claude.** On the same page (person icon at the top right, then **User settings**), scroll to
**API tokens** and press **Create new API token**:
- Name: `claude`
- Access level: change it from Read-Only to **Edit**
- Expiration date: leave it at one year

The token starts with `tcp_` and is shown only once. Copy it now, and don't send it to anyone.

**3. Add the plugin.** In a terminal, with your server name in place of `<server name>`:
```
claude update
claude plugin marketplace add almondshawarma/hestia
claude plugin install house@hestia --config host=<server name>
```

**4. Give it the token.** Start Claude with `claude`, then type:
```
/plugin configure house@hestia
```
Paste the token there. Not into the chat.

**5. Turn on updates.** Type `/plugin`, open **Marketplaces**, choose `hestia` and turn on auto-update.

**6. Add the manuals.** They need a second token, the house token.
- **Already using Hestia with your Claude?** It's the same token.
- **If not,** make one on your computer. This needs Python: on a Mac type `python3`, and on Windows try `py` if
  `python` opens the Store.
  ```
  python -c "import secrets,hashlib;t=secrets.token_urlsafe(32);print('token (keep):',t);print('hash (send):',hashlib.sha256(t.encode()).hexdigest())"
  ```
  Send only the **hash** to the house admin. The token stays with you.

Then type `/plugin configure house@hestia` again and paste it under **Your house token**.

**7. Add the groceries.** You need a Grocy account from the house admin.
1. Sign in at `https://<server name>:9103`. Press the person icon at the top right, then **Change password**, and set
   your own. It then says "You are not allowed to view this page". That's a quirk: the new password is saved.
2. Press the wrench at the top right, then **Manage API keys**, then **Add** and **OK**. Copy the long
   key.
3. Type `/plugin configure house@hestia` once more and paste it under **Your Grocy key**.

**8. Add the lights, fans and TVs.** They come from Hestia, which connects separately. Skip this if your Claude already has
it. Put the server name and your house token from step 6 into this command, and run it in your own terminal:
```
claude mcp add --scope user --transport http hestia https://<server name>:9098/mcp --header "Authorization: Bearer <your house token>" --header "X-Hestia-Allow-Write: 1"
```
Leave out the last `--header` if Claude should only look, not switch things.

**9. Try it.** Start Claude again and ask: *"What tools do we have in the house?"*, *"Which manuals are shared?"*,
*"What's on the shopping list?"* and *"What can you see in Hestia?"* Manuals, groceries and lights work once the house admin
has added your hash.

## The pages, without Claude

All of these need Tailscale on. The house admin gives you a name and a temporary password for each, apart from Hestia,
which knows you from Tailscale. Change the temporary ones the first time you sign in.

| Page | Address | What it's for |
|---|---|---|
| Hestia | `https://<server name>:9097` | Lights, fans and TVs |
| Part-DB | `https://<server name>:9443` | Parts and tools |
| Paperless | `https://<server name>:9101` | Shared documents, and your own |
| Calibre | `https://<server name>:9102` | Books to read or download |
| Grocy | `https://<server name>:9103` | Groceries and shopping lists |

**In Paperless,** only you and the house admin see what you upload. Add the tag `household` to share it with the whole
house, including everyone's Claude.

**In Grocy,** there's one shopping list for the house and one for each person. Everyone can see and change all of them. You
can add places and units there, but only the house admin can change or delete them, so those buttons do nothing for you.

## Borrow from your phone, without Claude

1. Open `https://<server name>:9443/intake/borrow` with Tailscale on.
2. Sign in with your Part-DB name and password, and tick "Remember me".
3. Add it to your Home Screen from the browser's share menu, and it opens like an app.

Search, press **Borrow this**, and press **Bring it back** when you're done. Your Claude sees the same loans.

**Claude from your phone:** start Claude on your computer, type `/remote-control`, and open the session in the Claude app. The
computer has to stay awake. The normal chat in the Claude app can't reach the house.

## Good to know

- **Your changes are real, and everyone sees them.** Part-DB keeps a history with names.
- **Claude asks before it uses a tool. For deleting, keep it that way:** don't choose "don't ask again" there. To make
  sure, type `/permissions`, open **Ask** and add `mcp__plugin_house_part-db__delete_*` and
  `mcp__plugin_house_house__save_product`. The second one also asks before adding or renaming a grocery product.
- **Deleted something by mistake?** Tell the house admin soon. It can come back from an hourly copy. Don't use Part-DB's
  own undo for that.
- **Deleting a product in Grocy erases its stock and history too.** If you only used it up, log that instead. Grocy can't
  undo a delete, but the house admin can put it back from an hourly copy.
- "Not logged" doesn't mean we don't have it. The list is still being filled in.
- **Manuals:** you can look up and read what's been shared, and nothing else. Missing one? Ask the house admin to share it.
- The server notes who opened which document, but not what you asked.
- What Claude reads for you goes to Anthropic, as in any other chat.

## If something doesn't work

| What you see | Try |
|---|---|
| A page doesn't open | Turn Tailscale on, on that device |
| `part-db` says it failed or needs authentication | The token is wrong or expired. Make a new one and repeat step 4 |
| `part-db` isn't there at all | Step 4 isn't done yet, or Claude needs a restart |
| `house` fails or says "unauthorized" | The house token is wrong, or the admin hasn't added its hash yet. Tailscale must be signed in as you |
| `hestia` fails or says "unauthorized" | The same causes. If you typed the wrong token, run `claude mcp remove hestia` and repeat step 8 |
| Groceries say there's no key, or it isn't accepted | Do step 7 again with a new key |
| "Access denied" | That's not something roommates can do. Ask the house admin |

**To remove it:** `claude plugin uninstall house@hestia`, then delete the token in Part-DB and the key in Grocy.
For the lights: `claude mcp remove hestia`.

## If you're the Claude doing the setup

Someone gave you this page so you can help. Ask for the server name if you don't have it, and go one step at a time.

**You run,** once they agree:
- The three commands in step 3. If `claude update` fails because Claude is running, ask them to run it later, with Claude closed.
- The two "ask first" rules from "Good to know". Add them to `permissions.ask` in `~/.claude/settings.json`, and keep
  everything that's already there.
- A check that `https://<server name>:9443` answers. If it doesn't, Tailscale is off or they don't have access yet.

**They do,** because it needs their password, a secret or a command only a person can type:
- Signing in, changing passwords, and making the Part-DB token and the Grocy key (steps 1, 2 and 7).
- The Python command in step 6 and the whole command in step 8, in their own terminal. If you run them, the token ends up
  in this chat.
- Pasting tokens with `/plugin configure`, turning on auto-update (step 5), and restarting Claude.

**Never ask for a token, key or password, and don't read one from a file.** If they paste one here anyway, tell them to make
a new one. Only the hash is safe to share, and they send it to the house admin themselves.

After the restart, try the questions in step 9 with them. Installed is not the same as working.

---

*For maintainers:* raise `version` in `.claude-plugin/plugin.json` with every change here, or nobody gets it.
