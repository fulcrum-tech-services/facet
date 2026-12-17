# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drop 6: oracle tables - conditions as data, area_tags, oracle_table(roll) resolver, retire/
reactivate/append, cadence backstop, checkpoint hints, starter-table defaults (approved 2026-12-16), step 7.
(plan 3.6-3.8, 5 oracle_table(roll), design §19.)

FACET_DB_PATH is set to a temp file BEFORE importing db, so nothing here can touch data/*.db.
Run: .venv/bin/python tests/test_oracle_tables_drop6.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_drop6_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import db  # noqa: E402

failures = []
BANDS = []
_real_draw = db._oracle_draw
db._oracle_draw = lambda lk: BANDS.pop(0) if BANDS else _real_draw(lk)
db._roll_scene_type = lambda: (1, "dramatic")


def check(name, cond, detail: object = ""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


def q(sql, *a):
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute(sql, a)]


SHEET = {"concept": "Salvage Pilot", "skills": ["Engine Whisperer", "Quick Hands"], "gear": ["Battered Skiff", "Cutting Torch"],
         "frailty": "Can't Say No to a Bet", "goal": "Buy back my ship", "motive": "My father's name"}
KIT = {"pc_hooks": ["x"], "potential_scenes": [{"sketch": "a", "type": "action"}, {"sketch": "b", "type": "social"},
                                               {"sketch": "c", "type": "explore"}],
       "reveals": [{"reveal_id": f"r{i}", "truth": f"Fact number {i} is true.", "discovery_paths": ["p1", "p2"]} for i in range(6)],
       "key_locations": ["the dock"], "cast": [], "opposition": [{"name": "Voss", "kind": "npc"}],
       "stakes": {"success": "ship", "failure": "no ship"}}
U = db.db_upsert_oracle_table
L = lambda **kw: db.db_upsert_location(kw)  # noqa: E731

# =================================================================================================
# world
# =================================================================================================
camp = db.db_create_campaign("Drop6", "noir", "2027-01-01T08:00:00")["campaign_id"]
pc = db.db_upsert_character({"campaign_id": camp, "name": "Rook", "entity_type": "pc", "sheet": SHEET})["character_id"]
region = L(campaign_id=camp, name="Vale", scale_tier="region")["location_id"]
town = L(campaign_id=camp, name="Greymoor", scale_tier="settlement", parent_location_id=region)["location_id"]
dock = L(campaign_id=camp, name="Ford Dock", scale_tier="site", parent_location_id=town, terrain="road")["location_id"]
market = L(campaign_id=camp, name="Market", scale_tier="site", parent_location_id=town)["location_id"]
cave = L(campaign_id=camp, name="Old Cellars", scale_tier="site", parent_location_id=town, terrain="underground")["location_id"]
bank = L(campaign_id=camp, name="Old Streambed", scale_tier="site", parent_location_id=region, terrain="marsh",
         area_tags=["Undercut River"])
check("area_tags stored normalized + shown", bank.get("area_tags") == ["undercut river"], bank)
bank = bank["location_id"]
ford = L(campaign_id=camp, name="Streambed Narrows", scale_tier="site", parent_location_id=region, terrain="open",
         area_tags=["  undercut   river "])["location_id"]
r = L(location_id=market, area_tags=["x"])
r = L(location_id=market, area_tags=[])
check("area_tags [] clears", "area_tags" not in r, r)
check("area_tags rejects blanks", L(location_id=market, area_tags=["  "]).get("rejected"))
for a, b in ((dock, market), (market, cave), (town, bank), (bank, ford)):
    db.db_upsert_connection({"campaign_id": camp, "from_location_id": a, "to_location_id": b, "kind": "path"})

# =================================================================================================
# upsert_oracle_table
# =================================================================================================
r = U(camp, "action_theme", ["betrayal", "pursuit", "a debt"])
check("starter table gets approved defaults", r.get("defaults_applied") and r["trigger_events"] ==
      ["scene_open", "complication", "search"] and r.get("cadence_backstop_scenes") == 3, r)
r = U(camp, "sensory_detail", ["smoke", "bells"])
check("sensory_detail defaults", r["trigger_events"] == ["scene_open", "travel"] and r["cadence_backstop_scenes"] == 3, r)
r = U(camp, "npc_motivation", ["greed", "fear"])
check("npc_motivation defaults", r["trigger_events"] == ["npc_creation"] and "cadence_backstop_scenes" not in r, r)
r = U(camp, "plot_twist", ["an old friend betrays you"], trigger_events=["twist"])
check("explicit triggers override defaults", r["trigger_events"] == ["twist"] and not r.get("defaults_applied"), r)
U(camp, "plot_twist", trigger_events=["twist", "scenario_framing"])
r = U(camp, "loot", ["a key"])
check("custom table without triggers warns", any("only fires when rolled by name" in w for w in r.get("warnings", [])), r)
check("bad trigger rejected", "unknown trigger_events" in str(U(camp, "x", ["a"], trigger_events=["fail_complication"])))
check("bad scope_type rejected", U(camp, "x", ["a"], scope_type="region", scope_value="v").get("rejected"))
check("scope_type needs value", U(camp, "x", ["a"], scope_type="terrain").get("rejected"))
check("bad terrain rejected", U(camp, "x", ["a"], scope_type="terrain", scope_value="lava").get("rejected"))
check("scope_value without type rejected", U(camp, "x", ["a"], scope_value="v").get("rejected"))
check("unknown location rejected", U(camp, "x", ["a"], scope_type="location", scope_value="Atlantis").get("rejected"))
check("mixed table shape rejected", U(camp, "x", ["a", {"value": "b", "weight": 1}]).get("rejected"))
check("create without table_json rejected", U(camp, "nothing_yet", trigger_events=["search"]).get("rejected"))
check("binary_odds warns", any("ask_oracle" in w for w in U(camp, "binary_odds", ["yes"]).get("warnings", [])))
r = U(camp, "town_events", ["a brawl", "a fire", "a festival"], scope_type="location", scope_value="greymoor",
      trigger_events=["scene_open"])
check("location scope by name -> id", r.get("scope") == {"type": "location", "value": town, "name": "Greymoor"}, r)
r = U(camp, "river_enc", ["eel", "ferryman", "flood"], scope_type="area_tag", scope_value="Undercut River",
      trigger_events=["scene_open", "travel"], cadence_backstop_scenes=2)
check("area_tag scope normalized, no unused warning", r["scope"]["value"] == "undercut river" and not r.get("warnings"), r)
r = U(camp, "fog_enc", ["mist"], scope_type="area_tag", scope_value="fogbank", trigger_events=["scene_open"])
check("unused area_tag warns", any("no location carries" in w for w in r.get("warnings", [])), r)
U(camp, "fog_enc", scope_type="none")
check("scope 'none' clears", q("SELECT scope_type FROM oracle_tables WHERE category='fog_enc'")[0]["scope_type"] is None)
db.db_retire_oracle_table(camp, "fog_enc")
U(camp, "under_enc", ["bats", "a sinkhole"], scope_type="terrain", scope_value="underground", trigger_events=["scene_open"])
U(camp, "dock_callers", [{"value": "a smuggler", "weight": 3}, {"value": "a tax man", "weight": 1}],
  scope_type="location", scope_value=dock, trigger_events=["scene_open"])
r = U(camp, "town_events", cadence_backstop_scenes=4)
check("conditions-only update keeps entries", r["entry_count"] == 3 and r["cadence_backstop_scenes"] == 4 and
      r["scope"]["value"] == town, r)
U(camp, "town_events", cadence_backstop_scenes=0)
check("cadence 0 clears", q("SELECT cadence_backstop_scenes c FROM oracle_tables WHERE category='town_events'")[0]["c"] is None)
r = U(camp, "town_events", ["a brawl", "a fire", "a parade"])
check("same-size wholesale replace nudges toward append", any("oracle_table(append)" in w for w in r.get("warnings", [])), r)
check("nothing-to-change rejected", U(camp, "town_events").get("rejected"))

# =================================================================================================
# roll_table resolver: area_tag > terrain > own/parent location > fallback
# =================================================================================================
RT = db.db_roll_table


def cats(r):
    return sorted(x["category"] for x in r.get("rolls", []))


r = RT(camp, location_id=ford, trigger_event="scene_open")
check("area_tag wins at the Narrows", cats(r) == ["river_enc"] and r["resolved_by"].startswith("area_tag"), r)
check("passed_over lists the fallback", "action_theme" in r.get("passed_over", []), r)
check("area_tag on a sibling too (cross-tree zone)", cats(RT(camp, location_id=bank, trigger_event="scene_open")) == ["river_enc"])
r = RT(camp, location_id=cave, trigger_event="scene_open")
check("terrain beats the parent chain", cats(r) == ["under_enc"] and "terrain" in r["resolved_by"], r)
r = RT(camp, location_id=dock, trigger_event="scene_open")
check("own location beats parent", cats(r) == ["dock_callers"] and r["resolved_by"].startswith("this location"), r)
check("weighted draw returns a value", r["rolls"][0]["result"] in ("a smuggler", "a tax man"), r)
r = RT(camp, location_id=market, trigger_event="scene_open")
check("parent chain covers a child site", cats(r) == ["town_events"] and "parent" in r["resolved_by"], r)
r = RT(camp, location_id=region, trigger_event="scene_open")
check("fallback tier rolls every unscoped match", cats(r) == ["action_theme", "sensory_detail"] and
      r["resolved_by"] == "campaign-wide fallback", r)
r = RT(camp, location_id="Old Cellars", trigger_event="travel")
check("trigger filter + location by name: travel in the cellars -> fallback", cats(r) == ["sensory_detail"], r)
r = RT(camp, location_id=dock, category="river_enc")
check("named category out of scope still rolls, says so", cats(r) == ["river_enc"] and "rolled anyway" in r["resolved_by"], r)
r = RT(camp, location_id=dock, trigger_event="heat_band")
check("no match -> no rolls + authoring note", r["rolls"] == [] and "oracle_table(upsert)" in r.get("note", ""), r)
check("bad trigger rejected", RT(camp, trigger_event="fail_complication").get("rejected"))
check("need trigger or category", RT(camp).get("rejected"))
check("bad location rejected", RT(camp, location_id="Atlantis", trigger_event="scene_open").get("rejected"))
db.db_travel_to_location(camp, pc, dock)
check("default place = the PC's location", cats(RT(camp, trigger_event="scene_open")) == ["dock_callers"])
logs = q("SELECT * FROM oracle_log WHERE campaign_id=? AND kind='table'", camp)
check("every draw logged as kind 'table'", len(logs) >= 10 and all(x["category"] for x in logs), len(logs))
check("log carries trigger + resolver", any(x["trigger_event"] == "scene_open" and "resolved_by" in (x["result_json"] or "")
                                            for x in logs))
check("last_rolled_at stamped", q("SELECT last_rolled_at FROM oracle_tables WHERE category='dock_callers'")[0]["last_rolled_at"])

# roll_oracle alias
r = db.db_roll_oracle(camp, "plot_twist")
check("oracle_table(roll) alias keeps old keys", r.get("category") == "plot_twist" and r.get("result") and r.get("table_size") == 1, r)
check("oracle_table(roll) logged", q("SELECT COUNT(*) n FROM oracle_log WHERE category='plot_twist' AND kind='table'")[0]["n"] == 1)
check("oracle_table(roll) unknown -> error", "error" in db.db_roll_oracle(camp, "nope"))
check("oracle_table(roll) retired -> rejected", db.db_roll_oracle(camp, "fog_enc").get("rejected"))

# =================================================================================================
# retire / reactivate / append / list
# =================================================================================================
r = db.db_retire_oracle_table(camp, "town_events", "the town burned")
check("retire", r.get("is_active") is False and r.get("reason") == "the town burned", r)
check("retired table stops resolving", cats(RT(camp, location_id=market, trigger_event="scene_open")) == ["action_theme", "sensory_detail"])
check("retire twice rejected", db.db_retire_oracle_table(camp, "town_events").get("rejected"))
lt = db.db_list_oracle_tables(camp)
check("list hides retired + counts them", "town_events" not in [t["category"] for t in lt["tables"]] and lt.get("retired_hidden") == 2, lt.get("retired_hidden"))
lt = db.db_list_oracle_tables(camp, include_retired=True)
check("include_retired shows them", "town_events" in [t["category"] for t in lt["tables"]])
check("reactivate", db.db_reactivate_oracle_table(camp, "town_events").get("is_active") is True)
check("reactivate active rejected", db.db_reactivate_oracle_table(camp, "town_events").get("rejected"))
check("reactivate binary_odds warns", "warnings" in db.db_reactivate_oracle_table(camp, "binary_odds"))
db.db_retire_oracle_table(camp, "binary_odds")
lt = db.db_list_oracle_tables(camp, trigger_event="travel")
check("list by trigger_event", sorted(t["category"] for t in lt["tables"]) == ["river_enc", "sensory_detail"], lt)
river = [t for t in db.db_list_oracle_tables(camp, "river")["tables"]][0]
check("list shows conditions", river["scope"]["type"] == "area_tag" and river["trigger_events"] == ["scene_open", "travel"]
      and river["cadence_backstop_scenes"] == 2 and "scenes_since_roll" in river, river)
A = db.db_append_oracle_entry
r = A(camp, "loot", "a silver whistle")
check("append to plain table", r.get("entry_count") == 2, r)
check("append duplicate refused (case-insensitive)", A(camp, "loot", "A Silver Whistle").get("rejected"))
check("append object to plain table refused", A(camp, "loot", {"value": "x"}).get("rejected"))
r = A(camp, "dock_callers", "a priest")
check("append string to weighted table wraps it", r.get("added") == {"value": "a priest", "weight": 1}, r)
check("append to unknown table refused", A(camp, "nope", "x").get("rejected"))
r = U(camp, "newcomers", ["a rival crew"])
check("newcomers: no triggers, no warning", r["trigger_events"] == [] and not r.get("warnings"), r)
check("retiring newcomers warns about the newcomer check", "warnings" in db.db_retire_oracle_table(camp, "newcomers"))
db.db_reactivate_oracle_table(camp, "newcomers")

# =================================================================================================
# checkpoint hints + cadence backstop
# =================================================================================================
r = db.db_upsert_character({"campaign_id": camp, "name": "Mags", "entity_type": "npc"})
check("new NPC -> npc_creation hint", (r.get("check_tables") or {}).get("categories") == ["npc_motivation"], r.get("check_tables"))
r = db.db_upsert_character({"character_id": r["character_id"], "description": "a fence"})
check("editing an NPC gives no hint", "check_tables" not in r)
arc = db.db_create_arc(camp, "Arc", "Ship back?", 8, "revenge")["arc_id"]
r = db.db_frame_scenario(arc, "The Job", "A tip", "Steal it?", KIT, "heist")
scn = r["scenario_id"]
check("scenario(frame) -> scenario_framing hint", (r.get("check_tables") or {}).get("categories") == ["plot_twist"], r.get("check_tables"))
r = db.db_frame_scene(scn, cave, "Down there?", [], None, elapsed_hours=1)
check("frame_scene -> scene_open hint resolved for the place", (r.get("check_tables") or {}).get("categories") == ["under_enc"],
      r.get("check_tables"))
sid = r["scene_id"]
BANDS[:] = ["no"]
r = db.db_resolve_action(sid, "pry the grate", "50/50", "it gives way under you")
check("complication hint uses the place", (r.get("check_tables") or {}).get("event") == "complication" and
      r["check_tables"]["categories"] == ["action_theme"], r.get("check_tables"))
U(camp, "cellar_trouble", ["rats"], scope_type="terrain", scope_value="underground", trigger_events=["complication"])
BANDS[:] = ["no"]
r = db.db_resolve_action(sid, "pry it again", "50/50", "noise")
check("complication: place-scoped table beats fallback", r["check_tables"]["categories"] == ["cellar_trouble"], r.get("check_tables"))
db.db_resolve_scene(sid, None, "done")
t = db.db_travel_to_location(camp, pc, ford)
check("travel -> travel hint at the destination", (t.get("check_tables") or {}).get("categories") == ["river_enc"], t.get("check_tables"))
U(camp, "rumors", ["a whisper"], trigger_events=["actor_offscreen"])
with db.get_conn() as conn:
    h = db._check_tables_hint(conn, camp, "actor_offscreen")
check("actor_offscreen hint", h and h["categories"] == ["rumors"], h)


def alerts():
    return [a for a in db.db_get_hud_state(camp)["gm_alerts"] if a.startswith("TABLE DRIFT")]


# fresh baseline for the backstop: everything just rolled
for cat in ("action_theme", "sensory_detail", "river_enc"):
    db.db_roll_table(camp, category=cat)
check("no drift right after rolling", alerts() == [], alerts())
for i in range(3):
    s = db.db_frame_scene(scn, dock, f"Scene {i}?", [], None, elapsed_hours=1)["scene_id"]
    db.db_resolve_scene(s, None, "x")
al = alerts()
check("drift alert after 3 unrolled scenes", any("'action_theme'" in a for a in al) and any("'sensory_detail'" in a for a in al), al)
check("scoped backstop ignores scenes elsewhere", not any("river_enc" in a for a in al), al)
r = db.db_roll_table(camp, location_id=dock, trigger_event="complication")
check("dock complication -> fallback action_theme", cats(r) == ["action_theme"], r)
check("rolling clears that table's alert", not any("'action_theme'" in a for a in alerts()), alerts())
for i in range(2):
    s = db.db_frame_scene(scn, ford, f"River {i}?", [], None, elapsed_hours=1)["scene_id"]
    db.db_resolve_scene(s, None, "x")
check("scoped backstop counts scenes in its zone", any("river_enc" in a and "undercut river" in a for a in alerts()), alerts())

# =================================================================================================
# server exposure
# =================================================================================================
src = open(os.path.join(os.path.dirname(__file__), "..", "server.py")).read()
for act, impl in (("roll", "roll_table"), ("retire", "retire_oracle_table"), ("reactivate", "reactivate_oracle_table"),
                  ("append", "append_oracle_entry")):
    check(f"server tool oracle_table({act})", f"def {impl}(" in src and f"'{act}': ({impl}," in src)
check("oracle_table(upsert) exposes conditions", "trigger_events, cadence_backstop_scenes, additive)" in src)
check("binary_odds gone from the starter list", "binary_odds" not in db.BASELINE_ORACLE_CATEGORIES)

print(f"\n{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
