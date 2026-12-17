#!/usr/bin/env python3
"""The GM skills must only name tools, actions, and parameters the engine really has.

Scans skills/, commands/, and docs/ for calls written as tool(action, param=..., ...) and checks each against
the live MCP schemas. Also fails on any pre-merge tool name (the 85-tool surface), so a stale copy of the old
prompt can't slip back in.
"""
import asyncio
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import server  # noqa: E402

RETIRED = """get_recap_context list_campaigns create_campaign upsert_campaign_content_boundaries update_campaign_time
list_core_truths upsert_core_truth remove_core_truth propose_change commit_change withdraw_change create_arc
upsert_arc_prep get_arc_prep resolve_arc frame_scenario upsert_scenario_prep get_scenario_prep get_scenario_status
resolve_scenario get_player_hud start_conflict end_conflict concede_conflict resolve_pc_death generate_names
upsert_name_style manage_tag get_tags upsert_character list_characters manage_membership update_relationship
list_relationships reveal_npc_knowledge trigger_reveal create_clock advance_clock list_clocks close_clock roll_table
roll_oracle upsert_oracle_table list_oracle_tables append_oracle_entry retire_oracle_table reactivate_oracle_table
upsert_location list_locations get_location upsert_connection remove_connection plan_travel travel_to_location get_map
promote_route_to_location query_lorebook upsert_lorebook promote_lorebook_entry list_world_actors upsert_world_actor
set_world_settings record_actor_action send_poke set_actor_relation log_clue upsert_assignment set_standing_delivery
open_vacuum resolve_world_draft get_story_source save_scenario_story get_scenario_story list_scenario_stories
build_campaign_book aspect_only aspect_or_fact scenario_aspects arc_aspects solorpg SOLORPG solo-rpg""".split() + [r"Solo RPG"]

PASS = FAIL = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


def schemas():
    out = {}
    for t in asyncio.run(server.mcp.list_tools()):
        props = t.inputSchema.get("properties", {})
        act = props.get("action", {})
        acts = act.get("enum") or [x.get("const") for x in act.get("anyOf", []) if x.get("const")]
        out[t.name] = {"actions": acts if t.name != "resolve_action" else None,
                       "params": set(props) - ({"action"} if t.name != "resolve_action" else set())}
    return out


def main():
    S = schemas()
    check(len(S) == 28, f"expected 28 tools, got {len(S)}")
    files = [p for d in ("skills", "commands", "docs") for p in (ROOT / d).rglob("*.md")]
    check(len(files) >= 10, f"expected the skills, command, and quick reference; found {len(files)} files")
    call = re.compile(r"\b(" + "|".join(map(re.escape, S)) + r")\(([^()]*)\)")
    retired = re.compile(r"\b(" + "|".join(RETIRED) + r")\b")
    calls = 0
    for f in files:
        text = f.read_text(encoding="utf-8")
        rel = f.relative_to(ROOT)
        for m in retired.finditer(text):
            check(False, f"{rel}: retired name {m.group(1)!r}")
        for m in call.finditer(text):
            tool, args = m.group(1), m.group(2)
            info = S[tool]
            parts = [p.strip() for p in re.split(r",(?![^\[{]*[\]}])", args) if p.strip()]
            calls += 1
            if info["actions"]:
                if not parts:
                    check(False, f"{rel}: {tool}() without an action")
                    continue
                first = parts.pop(0).strip("'\"")
                if first.startswith("action="):
                    first = first.split("=", 1)[1].strip("'\"")
                for a in re.split(r"\s*/\s*", first):
                    check(a in info["actions"], f"{rel}: {tool}({args}) - unknown action {a!r}")
            for p in parts:
                k = re.match(r"^([a-z_]+)\s*(=|$)", p)
                if k:
                    check(k.group(1) in info["params"], f"{rel}: {tool}({args}) - unknown parameter {k.group(1)!r}")
    check(calls > 100, f"expected >100 tool calls written in the skills, parsed {calls}")
    print(f"{PASS} passed, {FAIL} failed ({calls} calls in {len(files)} files)")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
