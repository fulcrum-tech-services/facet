# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The public tool surface: 8 hot-path tools + 20 family tools, exercised through the real MCP call path."""
import asyncio
import inspect
import json
import os
import re
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_fam_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "fam.db")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import db  # noqa: E402
import server  # noqa: E402

db.init_db()
failures = []


def check(name, cond, detail: object = ""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


def call(tool, **args):
    out = asyncio.run(server.mcp.call_tool(tool, args))
    content = out[0] if isinstance(out, tuple) else out
    return json.loads(content[0].text)


HOT = {"begin_turn", "get_hud_state", "resolve_action", "ask_oracle", "frame_scene", "resolve_scene",
       "log_story_event", "update_scene_npcs"}
tools = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
check("28 tools", len(tools) == 28, sorted(tools))
check("8 hot-path tools + one per family", set(tools) == HOT | set(server._FAMILIES), set(tools) ^ (HOT | set(server._FAMILIES)))
for fam, acts in server._FAMILIES.items():
    sch = tools[fam].inputSchema
    enum = sch["properties"]["action"].get("enum")
    check(f"{fam}: action enum = its actions", enum == list(acts), enum)
    check(f"{fam}: only action is schema-required", sch.get("required") == ["action"], sch.get("required"))
    fam_params = set(sch["properties"]) - {"action"}
    used = set()
    for a, (impl, ren, fixed) in acts.items():
        inv = {v: k for k, v in ren.items()}
        used |= {inv.get(p, p) for p in list(inspect.signature(impl).parameters)[len(fixed):]}
    check(f"{fam}: schema params = union of its actions' params", fam_params == used, fam_params ^ used)

old = re.compile(r"\b(manage_tag|manage_membership|roll_oracle|" + "|".join(
    impl.__name__ for acts in server._FAMILIES.values() for impl, _, _ in acts.values()
    if impl.__name__ not in ("set_day_rhythm", "complete_session_zero")) + r")\b")
hits = {n: old.findall(t.description or "") for n, t in tools.items()}
check("no tool description names a retired tool", not any(hits.values()), {k: v for k, v in hits.items() if v})
dbsrc = open(db.__file__).read()
check("no engine reply text names a retired tool", not old.findall(dbsrc), sorted(set(old.findall(dbsrc)))[:10])

# --- dispatch
camp = call("campaign", action="create", title="Fam Test", genre_tone="pulp")
cid = camp.get("campaign_id", "")
check("campaign(create) through MCP", cid.startswith("camp_"), camp)
check("campaign(list)", [c["title"] for c in call("campaign", action="list")["campaigns"]] == ["Fam Test"])
r = call("arc", action="create", campaign_id=cid)
check("missing required -> rejected, names what the action needs",
      r.get("rejected") and "title" in r["errors"][0] and "dramatic_question" in r["errors"][0]
      and "params_for_action" in r, r)
r = call("view", action="hud", campaign_id=cid, playfield_location_id="loc_x")
check("param from another action -> rejected, not ignored",
      r.get("rejected") and "playfield_location_id" in r["errors"][0], r)
r = call("view", action="hud", campaign_id=cid, discovered_only=False, level=0)
check("empty/false leftovers are tolerated", not r.get("rejected"), r)
check("view(map) keeps get_map's defaults (discovered-only)",
      call("view", action="map", campaign_id=cid) == json.loads(json.dumps(server.get_map(cid))))
r = call("clock", action="create", campaign_id=cid, scope="campaign", kind="doom", label="The Rot", max=6)
check("required-but-nullable target_id defaults to None (campaign clock)", r.get("clock_id", "").startswith("clock_"), r)
r = call("lorebook", action="upsert", campaign_id=cid, title="The Rot", keyword_tags="rot", content="It spreads.")
hits = call("lorebook", action="search", campaign_id=cid, query="rot")
check("renamed param: lorebook(search, query)", any(e.get("title") == "The Rot" for e in hits.get("matches", [])), hits)
r = call("travel", action="go", campaign_id=cid, character_id="char_x")
check("renamed param: travel(go) asks for to_location_id", r.get("rejected") and "to_location_id" in r["errors"][0], r)
r = call("character", action="upsert", campaign_id=cid, character_data={"name": "Rook"})
check("misplaced param (campaign_id belongs inside character_data) -> rejected, not dropped",
      r.get("rejected") and "campaign_id" in r["errors"][0] and r["params_for_action"] == ["character_data"], r)
pc = call("character", action="upsert", character_data={"campaign_id": cid, "name": "Rook", "entity_type": "pc"})
fac = call("character", action="upsert",
           character_data={"campaign_id": cid, "name": "The Hollow", "entity_type": "faction", "hydration_status": "sketch",
                          "disposition_to_pc": 0})
pid, fid = pc.get("character_id"), fac.get("character_id")
check("character(upsert) pc + faction", bool(pid) and bool(fid), (pc, fac))
j = call("relationship", action="join", campaign_id=cid, member_id=pid, faction_id=fid, role="face")
m = call("relationship", action="memberships", campaign_id=cid, character_id=pid)
check("fixed-arg actions: relationship(join) then (memberships)", not j.get("rejected") and "The Hollow" in json.dumps(m), (j, m))
t = call("tag", action="create", campaign_id=cid, scope="character", target_id=pid, phrase="Quick Hands", lifespan="permanent")
g = call("tag", action="get", campaign_id=cid, scope="character", target_id=pid)
check("tag(create) then tag(get)", not t.get("rejected") and "Quick Hands" in json.dumps(g), (t, g))
r = call("tag", action="lapse", campaign_id=cid)
check("tag(lapse) without tag_id -> the engine's own rejection", r.get("rejected") or r.get("error"), r)
try:
    asyncio.run(server.mcp.call_tool("oracle_table", {"action": "nonsense", "campaign_id": cid}))
    check("unknown action refused by the schema", False)
except Exception as e:  # pydantic validation error surfaces as a ToolError
    check("unknown action refused by the schema", "nonsense" in str(e) or "action" in str(e), e)
r = server._run("oracle_table", "nonsense", {"campaign_id": cid})
check("unknown action refused by the dispatcher too", r.get("rejected") and "roll" in r["errors"][0], r)

try:
    import jsonschema
    sch = tools["view"].inputSchema
    jsonschema.validate({"action": "map", "campaign_id": cid, "level": None, "discovered_only": None}, sch)
    check("advertised schema still accepts explicit nulls", True)
    bad = False
    try:
        jsonschema.validate({"action": "nope"}, sch)
    except jsonschema.ValidationError:
        bad = True
    check("advertised schema still refuses a bad action", bad)
except ImportError:
    print("SKIP jsonschema not installed")
check("schemas carry no pydantic titles (a param named title is kept)", all("title" not in t.inputSchema and all("title" not in p for p in t.inputSchema["properties"].values()) for t in tools.values()) and "title" in tools["arc"].inputSchema["properties"])
r = call("view", action="map", campaign_id=cid, level=None, discovered_only=None)
check("explicit nulls through the MCP call path = not set", not r.get("rejected") and "error" not in r, r)
size = sum(len(t.description or "") + len(json.dumps(t.inputSchema)) for t in tools.values())
print(f"tool surface: {len(tools)} tools, {size} chars of descriptions + schemas")
print(f"\n{'ALL PASS' if not failures else str(len(failures)) + ' FAILED'}")
sys.exit(1 if failures else 0)
