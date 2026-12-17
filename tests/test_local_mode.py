# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local (plugin) mode: the engine launched exactly the way the Claude plugin launches it.

Reads .mcp.json, substitutes ${CLAUDE_PLUGIN_ROOT} with the repo, starts the server over stdio with throwaway
data/story folders, and drives it with a real MCP client. Also checks the plugin manifests agree with each other
and the data-folder rules. Needs `uv` on PATH (the plugin's only prerequisite) and network on first run.
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TMP = tempfile.mkdtemp(prefix="facet_local_test_")
sys.path.insert(0, ROOT)
failures = []


def check(name, cond, detail: object = ""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


# --- manifests ---------------------------------------------------------
plugin = json.load(open(os.path.join(ROOT, ".claude-plugin", "plugin.json")))
market = json.load(open(os.path.join(ROOT, ".claude-plugin", "marketplace.json")))
mcpj = json.load(open(os.path.join(ROOT, ".mcp.json")))
check("plugin name is facet", plugin.get("name") == "facet", plugin.get("name"))
check("plugin license matches LICENSE", plugin.get("license") == "AGPL-3.0-or-later"
      and "GNU AFFERO GENERAL PUBLIC LICENSE" in open(os.path.join(ROOT, "LICENSE")).read())
check("marketplace lists this plugin from the repo root",
      [p.get("name") for p in market.get("plugins", [])] == ["facet"] and market["plugins"][0].get("source") == "./")
srv = mcpj["mcpServers"]["engine"]
check(".mcp.json uses only ${CLAUDE_PLUGIN_ROOT} (Cowork substitutes few variables)",
      "${CLAUDE_PLUGIN_DATA}" not in json.dumps(srv) and srv["command"] == "uv", srv)
check(".mcp.json never asks for --http", "--http" not in srv["args"], srv["args"])
check("lock file present for the script", os.path.isfile(os.path.join(ROOT, "server.py.lock")))

# --- data-folder rules (import without __main__ -> no mode side effects) -
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "import.db")
import server  # noqa: E402
check("importing server is neither mode", not server.LOCAL_MODE and not server.HTTP_MODE)
os.environ["FACET_DATA_DIR"] = "/x/override"
check("FACET_DATA_DIR overrides", server.local_data_dir() == "/x/override")
del os.environ["FACET_DATA_DIR"]
os.environ["XDG_DATA_HOME"] = "/x/xdg"
if sys.platform.startswith("linux"):
    check("Linux default: $XDG_DATA_HOME/facet-rpg", server.local_data_dir() == "/x/xdg/facet-rpg")
del os.environ["XDG_DATA_HOME"]
check("default data folder is never the plugin data folder",
      "plugins" not in server.local_data_dir() and ".claude" not in server.local_data_dir(), server.local_data_dir())
expected_tools = len(asyncio.run(server.mcp.list_tools()))

# --- launched like the plugin -----------------------------------------
if not shutil.which("uv"):
    check("uv on PATH (plugin prerequisite)", False)
else:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data_dir, story_dir = os.path.join(TMP, "data"), os.path.join(TMP, "stories")
    args = [a.replace("${CLAUDE_PLUGIN_ROOT}", ROOT) for a in srv["args"]]
    env = {k: v for k, v in os.environ.items() if not k.startswith("FACET_")}
    env.update(FACET_DATA_DIR=data_dir, FACET_STORY_DIR=story_dir)
    params = StdioServerParameters(command=srv["command"], args=args, env=env, cwd=TMP)

    async def drive():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = await s.list_tools()
                check("stdio: full tool catalog", len(tools.tools) == expected_tools, len(tools.tools))
                first = json.loads((await s.call_tool("campaign", {"action": "list"})).content[0].text)
                check("stdio: fresh player starts with no campaigns", first.get("campaigns") == [], first)
                made = json.loads((await s.call_tool("campaign",
                                                     {"action": "create", "title": "Local Test", "genre_tone": "pulp"})).content[0].text)
                check("stdio: campaign(create) works", str(made.get("campaign_id", "")).startswith("camp_"), made)
                again = json.loads((await s.call_tool("campaign", {"action": "list", "title_filter": None})).content[0].text)
                check("stdio: campaign persists", [c["title"] for c in again.get("campaigns", [])] == ["Local Test"], again)

    before = set(os.listdir(ROOT))
    asyncio.run(drive())
    after = set(os.listdir(ROOT))
    check("stdio: database lives in the player's data folder", os.path.isfile(os.path.join(data_dir, "facet.db")),
          os.listdir(TMP))
    check("stdio: nothing written into the plugin folder", after == before, after ^ before)

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'ALL PASS' if not failures else str(len(failures)) + ' FAILED'}")
sys.exit(1 if failures else 0)
