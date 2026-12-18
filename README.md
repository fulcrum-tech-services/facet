# Facet

*An AI-driven storytelling RPG.*

A solo tabletop roleplaying game that Claude runs for you. Claude plays the game master; this engine
keeps the rules, dice, oracle, characters, clocks, maps, and story records so the game stays consistent
across sessions.

Everything runs on your own computer. Your campaigns live in a local database file, and finished stories
are saved as Markdown files. The only thing that leaves your machine is the conversation with Claude itself.

The plugin bundles the game master's instructions as skills (`showrunner` plus seven `facet-*` skills Claude
loads when needed) and a `/facet:play` command. New to the game? Start with the
[Player Quick Reference](docs/player-quick-reference.md).

## Contents

- [What you need](#what-you-need)
- [Install](#install)
  - [Option A: Claude Code plugin](#option-a-claude-code-plugin)
  - [Option B: Claude desktop app or claude.ai (Customize > Plugins)](#option-b-claude-desktop-app-or-claudeai-customize--plugins)
  - [Option C: Claude Desktop chat, config file](#option-c-claude-desktop-chat-config-file)
  - [Option D: Claude Code, MCP server without the plugin](#option-d-claude-code-mcp-server-without-the-plugin)
  - [Option E: HTTP server for LibreChat or other web clients](#option-e-http-server-for-librechat-or-other-web-clients)
- [Check that it works](#check-that-it-works)
- [Where your data goes](#where-your-data-goes)
- [Settings](#settings)
- [Updating and uninstalling](#updating-and-uninstalling)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
- [License](#license)

## What you need

- A Claude account with Claude Code, the Claude desktop app, or both.
- [uv](https://docs.astral.sh/uv/), a small Python launcher. uv downloads the right Python version (3.11+)
  and the one library the engine needs (`mcp`) the first time it starts. You don't install Python yourself.

Install uv:

| System | Command |
| --- | --- |
| Windows (PowerShell) | `winget install astral-sh.uv` |
| macOS | `brew install uv`, or `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Linux | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |

Open a new terminal afterward and check with `uv --version`. Restart Claude Desktop too if it was already
running, so it picks up uv on your PATH.

Then get the code: either clone it (`git clone https://github.com/fulcrum-tech-services/facet`) or download the ZIP from
GitHub and unzip it. Options A and B can install straight from GitHub without a local copy.

## Install

Pick one. Options A through D all run the same engine the same way (a local process that talks to Claude
over stdio); they differ only in which Claude app starts it.

| You use | Recommended option |
| --- | --- |
| Claude Code (terminal, VS Code, or the desktop app's Code tab) | A |
| The Claude desktop app or claude.ai, and want it on your account everywhere | B |
| Claude Desktop chat, with the setup on one computer only | C |
| Claude Code, without the plugin system | D |
| A self-hosted web chat such as LibreChat | E |

### Option A: Claude Code plugin

The repository is its own plugin marketplace. In Claude Code:

```
/plugin marketplace add fulcrum-tech-services/facet
/plugin install facet@facet
```

To install from a local copy instead of GitHub, give the folder path. Claude Code copies the whole folder, so
use a clean copy (an unzipped release or fresh clone), not a folder you've been playing or developing in:

```
/plugin marketplace add C:\Users\you\Downloads\facet
/plugin install facet@facet
```

The same works from your shell: `claude plugin marketplace add <source>`, then
`claude plugin install facet@facet`.

When asked for a scope, "Install for you (user scope)" makes the game available in every project. If the
install summary says `Run /reload-plugins to apply`, let it reload (or run `/reload-plugins`).

In the desktop app's Code tab, add the marketplace with the command above, then use **+ > Add plugins**
next to the prompt box to install it.

### Option B: Claude desktop app or claude.ai (Customize > Plugins)

Plugins added here are saved to your Claude account, so they also show up in Cowork and in Claude Code
sessions signed in to the same account.

1. Open **Customize** in the sidebar (on the web, claude.ai/customize), then **Plugins**.
2. Either:
   - **Add > Add marketplace**, enter `fulcrum-tech-services/facet`, then add **facet** from the list, or
   - **Add > Upload plugin**, and pick the ZIP of this repository.
3. Open the installed plugin and check its **Connectors** tab. The engine is a local connector: it runs on
   the computer you're using, so uv has to be installed there.

> Confirmed: in a regular Desktop chat (as opposed to Cowork or the Code tab), this plugin's local
> connector does not start - the tools never show up in the Connectors list no matter how long you wait
> or how many times you restart. Option B only works for Cowork and Claude Code sessions on your account;
> for Desktop chat, skip straight to Option C below.

### Option C: Claude Desktop chat, config file

This is the standard way to add a local MCP server to Claude Desktop, and it doesn't involve plugins.

Trade-off: because this points at your own standalone copy of the code instead of a plugin Claude Desktop
manages, it never updates itself. Options A and B refresh from GitHub automatically (or with one command/
click); here, you're responsible for pulling updates yourself - see
[Updating and uninstalling](#updating-and-uninstalling). A git clone makes this a one-line `git pull`; a ZIP
download means re-downloading and unzipping over the old copy. Either way, check in on this occasionally -
there's no notification when a new version is out.

1. Open `claude_desktop_config.json` in a text editor. Claude Desktop's own menu for this has moved
   between versions - some have **Settings > Developer > Edit Config**, newer ones only expose
   extensions under **Settings > Desktop app > Extensions**, and some don't have an in-app shortcut
   to this file at all. If you see **Settings > Developer**, its **Edit Config** button opens the file
   for you and you can skip the rest of this step. Otherwise, open the file directly at:
   - Windows: `%APPDATA%\Claude\claude_desktop_config.json` (paste that into File Explorer's address bar,
     or run `notepad %APPDATA%\Claude\claude_desktop_config.json` from a terminal)
   - macOS: `~/Library/Application Support/Claude/claude_desktop_config.json` (in Terminal:
     `open -e ~/"Library/Application Support/Claude/claude_desktop_config.json"`)
   - Linux: `~/.config/Claude/claude_desktop_config.json`
   If the file (or the `Claude` folder) doesn't exist yet, create it - start from `{"mcpServers": {}}`.
2. Add a `facet` entry under `mcpServers`, with the full path to `server.py` in your copy of this
   repository. If the file already has other servers, add this one next to them rather than replacing
   the file.

   The JSON below has a placeholder path (`C:\Users\you\facet\server.py` /
   `/Users/you/facet/server.py`) - it won't be yours, so get your own full path first:
   - **Windows**: open PowerShell, `cd` into the `facet` folder (the one with `server.py` in it), then
     run `(Get-Location).Path + "\server.py"` and copy what it prints. (Or in File Explorer,
     Shift+Right-click `server.py` and choose "Copy as path".) Paste that into the JSON in place of the
     placeholder, then double every backslash (`\` becomes `\\`) - JSON treats a lone backslash as an
     escape character, so the path won't parse otherwise.
   - **macOS or Linux**: open Terminal, `cd` into the `facet` folder, then run `pwd` and add `/server.py`
     to the end of what it prints - or run `realpath server.py` to get the whole path in one step. Paste
     that into the JSON in place of the placeholder; no escaping needed.

   Only the path changes - leave `"command": "uv"` and the rest of the JSON as shown.

   Windows (note the doubled backslashes):

   ```json
   {
     "mcpServers": {
       "facet": {
         "command": "uv",
         "args": ["run", "--quiet", "--script", "C:\\Users\\you\\facet\\server.py"]
       }
     }
   }
   ```

   macOS or Linux:

   ```json
   {
     "mcpServers": {
       "facet": {
         "command": "uv",
         "args": ["run", "--quiet", "--script", "/Users/you/facet/server.py"]
       }
     }
   }
   ```

3. Save, then quit Claude Desktop completely (on Windows, also from the system tray) and start it again.
4. In a chat, click the **+** in the message box, then **Connectors**: `facet` should be listed.

On macOS, Desktop often can't find `uv` by name because apps don't see your shell's PATH. If so, run
`which uv` in Terminal and put that full path in `"command"` (for example `/Users/you/.local/bin/uv`).

### Option D: Claude Code, MCP server without the plugin

Register the server directly. `--scope user` makes it available in every project:

```
claude mcp add --scope user facet -- uv run --quiet --script /path/to/facet/server.py
```

Check it with `claude mcp list`, or `/mcp` inside a session.

Working inside this repository? Its `.mcp.json` already defines the server, so Claude Code offers to
enable it when you open the folder.

### Option E: HTTP server for LibreChat or other web clients

HTTP mode serves several players from one machine. Each player gets their own database, chosen by the
`X-LibreChat-User-Id` request header. Finished stories become signed download links instead of local files.

```
uv run --script server.py --http
```

Or with your own Python 3.11+ environment: `pip install -r requirements.txt`, then
`python server.py --http`.

The MCP endpoint is `http://<host>:8813/mcp`. There's no login on this port, so keep it on a private
network or behind a proxy that only your chat server can reach.

For the game master's instructions in LibreChat, run `python tools/build_librechat_agent.py` and follow
`dist/librechat/Showrunner Agent.md` (it lists every Agent Builder field and the skills to import).

LibreChat (`librechat.yaml`):

```yaml
mcpServers:
  facet:
    type: streamable-http
    url: http://host.docker.internal:8813/mcp
    headers:
      X-LibreChat-User-Id: '{{LIBRECHAT_USER_ID}}'
    timeout: 60000
```

If LibreChat runs in Docker and the engine runs on the host, add `host.docker.internal:8813` to
`mcpSettings.allowedAddresses`.

Story downloads: a second small listener (port 8814, loopback only by default) serves `/dl/...` links.
Publish it with a reverse proxy, then set `FACET_PUBLIC_URL` to the public base URL. Without
`FACET_PUBLIC_URL`, downloads are off and stories are shown only in chat.

To run it as a service on Linux, a minimal systemd unit:

```ini
[Unit]
Description=Facet MCP server
After=network.target

[Service]
WorkingDirectory=/opt/facet
ExecStart=/usr/local/bin/uv run --script /opt/facet/server.py --http
Environment=FACET_PUBLIC_URL=https://rpg.example.com
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

## Check that it works

1. Start a new conversation (Options A and D: a new Claude Code session; B and C: a new chat).
2. The very first start takes up to a minute while uv downloads Python and the `mcp` library. Later starts
   take a second or two.
3. Start playing: in Claude Code, type `/facet:play` (or `/facet:play <campaign title>` to resume).
   Elsewhere, say "> Pitch: <your idea>" for a new campaign or "> Resume: <campaign title>" to continue one.
   In Claude Code, `/mcp` lists the server and its 28 tools.
4. Options C and D add only the engine, not the skills. There, ask Claude to start a Facet campaign and it
   works from the tool descriptions alone; for the full game master, use Option A or B.

## Where your data goes

Local installs (Options A to D):

| What | Windows | macOS | Linux |
| --- | --- | --- | --- |
| Database (all campaigns) | `%APPDATA%\facet-rpg\facet.db` | `~/Library/Application Support/facet-rpg/` | `~/.local/share/facet-rpg/` |
| Saved stories and books | `Documents\Facet\` | `~/Documents/Facet/` | `~/Documents/Facet/` |

If you have no Documents folder, stories go to a `stories` folder next to the database.

The database deliberately isn't kept inside the plugin's folder, so uninstalling or reinstalling the
plugin never deletes your campaigns. To back up, copy the database file while Claude isn't running.

HTTP mode (Option E) keeps its databases in `./data/` next to `server.py`.

Older databases upgrade themselves in place the first time a newer version opens them.

## Settings

All optional. Set them as environment variables: for Option C, in an `"env": { ... }` block next to
`"args"`; for Option D, with `claude mcp add --env NAME=value ...`.

| Variable | Default | Used for |
| --- | --- | --- |
| `FACET_DATA_DIR` | per-OS app-data folder (above) | Folder for the database |
| `FACET_DB_PATH` | `<data dir>/facet.db` | Exact database file (overrides the folder) |
| `FACET_STORY_DIR` | `Documents/Facet` | Where stories and books are saved (local mode) |
| `FACET_PORT` | `8813` | HTTP mode: MCP port |
| `FACET_PUBLIC_URL` | unset (downloads off) | HTTP mode: public base URL for story links |
| `FACET_DL_PORT` | `8814` | HTTP mode: download listener port (`0` turns it off) |
| `FACET_DL_HOST` | `127.0.0.1` | HTTP mode: download listener address |
| `FACET_DL_SECRET` | random, stored next to the database | HTTP mode: signing key for download links |

Before the rename to Facet these were `SOLORPG_*`; the old names still work. An HTTP server that
already has `data/solorpg.db` (or per-player `solorpg_user_*.db` files) keeps using them.

## Updating and uninstalling

- Option A: `/plugin marketplace update facet`, then `/plugin update facet@facet`. To remove it:
  `/plugin uninstall facet@facet`.
- Option B: **Check for updates** on the marketplace (or turn on **Sync automatically**); remove it from
  Customize > Plugins.
- Options C and D: these don't auto-update - nothing checks GitHub for you. Pull the new code yourself:
  `git pull` if you cloned, or download the new ZIP and unzip it over the same folder if you didn't. Do
  this every so often (e.g. when something seems off, or periodically), since there's no in-app signal that
  a new version exists. To remove it, delete the config entry or run `claude mcp remove facet`.

None of these delete your campaigns. To remove those too, delete the data folder listed above.

## Troubleshooting

- **The tools don't show up.** Restart the app completely; Desktop reads its config only at startup.
  Check the JSON (a missing comma breaks the whole file). In Claude Code, run `/mcp` or
  `claude mcp list`, and check the Errors tab in `/plugin`.
- **Installed via Option B, but no tools in a regular Desktop chat (not Cowork, not the Code tab).** This
  is a confirmed platform limitation, not a config problem - Desktop chat doesn't start a plugin's local
  connector. Use Option C instead; see its note on the update trade-off that comes with doing so.
- **"uv" not found / spawn uv ENOENT.** uv isn't on the app's PATH. Restart the app after installing uv,
  or use the full path to uv in `"command"` (`where uv` on Windows, `which uv` on macOS/Linux).
- **The first start times out.** The one-time download can take a while on a slow connection. Run the
  server once by hand so the download finishes, then restart the app:
  `uv run --script path/to/server.py` (it waits silently for input; press Ctrl+C to stop it).
- **Logs.** Claude Desktop writes MCP logs to `%APPDATA%\Claude\logs\` (Windows) or
  `~/Library/Logs/Claude/` (macOS), in files named `mcp*.log`.
- **Windows paths.** In JSON, write every backslash twice: `C:\\Users\\you\\facet\\server.py`.

## Development

```
uv venv && uv pip install -r requirements.txt
for f in tests/test_*.py; do .venv/bin/python "$f" || echo "FAILED: $f"; done
```

Each test file is a plain script that prints PASS/FAIL lines and exits non-zero on a failure
(Windows: `.venv\Scripts\python tests\test_tool_families.py`). Tests use temporary databases and never
touch your real one.

- `server.py`: MCP tools (8 core gameplay tools plus 20 tool families that take an `action`) and both run modes.
- `db.py`: the engine (rules, oracle, persistence, migrations).
- `schema.sql`: the database schema.
- `dl.py`: the download listener for HTTP mode.
- `skills/`: the game master's instructions (`showrunner`) and the seven `facet-*` skills; `commands/play.md`
  is `/facet:play`. These are the source of truth for every platform.
- `tools/build_librechat_agent.py`: builds the LibreChat agent copy file and skill imports from `skills/` into
  `dist/librechat/` (`python tools/build_librechat_agent.py --model "Provider / model-id"`).
- `docs/player-quick-reference.md`: the player's cheat sheet.
- `.claude-plugin/` and `.mcp.json`: plugin and marketplace definitions.

## Credits

Facet's core mechanics owe a lot to [**Loner**](https://lonersrd.zotiquestgames.com/), the solo roleplaying
game by Roberto Bisceglie (Zotiquest Games), itself built on Nathan Russell's *Freeform Universal*. Facet's
tag-based characters, graded yes/no oracle, Cause/Take harm table, scene type die, and twist counter all come
from Loner's ideas. Loner is free to read and is licensed under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Facet's rules are its own implementation, not
a copy of Loner's text. If you enjoy Facet, go play Loner.

Facet's prep and mystery structure also draws on Mike Shea's *Return of the Lazy Dungeon Master* and Justin
Alexander's *Three Clue Rule*. The full list is in [LICENSING.md](LICENSING.md).

## License

Free for everyone, but no closed or paid forks. The code is GNU AGPL v3 or later; the written game
material is CC BY-SA 4.0. Your campaigns and stories are yours. See [LICENSING.md](LICENSING.md) for
details and credits.
