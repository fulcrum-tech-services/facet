# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drop 4: resolve_action + conflicts + harm + twist counter + scene type die + heat
(plan 4, design §9/§10/§11/§16a/§17/§20, D7/D10/D11/D13).

Band draws and the Scene Type die are forced (monkeypatched) so every branch is exercised deterministically.
FACET_DB_PATH is set to a temp file BEFORE importing db, so nothing here can touch data/*.db.
Run: .venv/bin/python tests/test_resolution_drop4.py
"""
import json
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_drop4_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import db  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


BANDS = []      # queue of forced bands; empty = real draw
_real_draw = db._oracle_draw
db._oracle_draw = lambda lk: BANDS.pop(0) if BANDS else _real_draw(lk)
NEXT_TYPE = ["dramatic"]
db._roll_scene_type = lambda: ({"dramatic": 1, "quiet": 4, "meanwhile": 6}[NEXT_TYPE[0]], NEXT_TYPE[0])


def q(sql, *a):
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute(sql, a)]


def resolve(pc_id):
    return q("SELECT current, max FROM clocks WHERE scope='character' AND target_id=? AND kind='resolve'", pc_id)[0]


def twc(scene_id):
    with db.get_conn() as conn:
        return db._twist_count(conn, scene_id)


def set_resolve(pc_id, n):
    with db.get_conn() as conn:
        conn.execute("UPDATE clocks SET current=? WHERE scope='character' AND target_id=? AND kind='resolve'", (n, pc_id))


SHEET = {"concept": "Salvage Pilot", "skills": ["Engine Whisperer", "Quick Hands"], "gear": ["Battered Skiff", "Cutting Torch"],
         "frailty": "Can't Say No to a Bet", "goal": "Buy back my ship", "motive": "My father's name", "nemesis": "Captain Voss"}
KIT = {"pc_hooks": ["x"], "potential_scenes": [{"sketch": "a", "type": "action"}, {"sketch": "b", "type": "social"},
                                               {"sketch": "c", "type": "explore"}],
       "reveals": [{"reveal_id": f"r{i}", "truth": f"Fact number {i} is true.", "discovery_paths": ["p1", "p2"]} for i in range(6)],
       "key_locations": ["the dock"], "cast": [], "opposition": [{"name": "Voss", "kind": "npc"}],
       "stakes": {"success": "ship", "failure": "no ship"}}
DISPO = {"threads": [], "secrets": [{"reveal_id": f"r{i}", "disposition": "dropped"} for i in range(6)], "stakes_outcome": "x"}


def world(title, lethality="declared"):
    camp = db.db_create_campaign(title, "neutral", "2027-01-01T08:00:00")["campaign_id"]
    with db.get_conn() as conn:
        conn.execute("UPDATE campaigns SET lethality=? WHERE campaign_id=?", (lethality, camp))
    pc = db.db_upsert_character({"campaign_id": camp, "name": "Rook", "entity_type": "pc", "sheet": SHEET})["character_id"]
    arc = db.db_create_arc(camp, "Arc", "Will Rook get the ship back?", 8, "revenge")["arc_id"]
    scn = db.db_frame_scenario(arc, "The Job", "A tip arrives", "Can Rook steal the ledger?", KIT, "heist")["scenario_id"]
    loc = db.db_upsert_location({"campaign_id": camp, "name": "Dock 9", "scale_tier": "site"})["location_id"]
    return camp, pc, arc, scn, loc


# =================================================================================================
# basics
# =================================================================================================
camp, pc, arc, scn, loc = world("Drop4")
ledger = db.db_upsert_character({"campaign_id": camp, "name": "Iron Ledger", "entity_type": "faction"})["character_id"]
db.db_manage_membership("add", camp, pc, ledger, role="debtor")
ftag = db.db_manage_tag("create", camp, scope="character", target_id=ledger, phrase="Long Reach Into the Docks", lifespan="permanent")["tag_id"]
thug = db.db_upsert_character({"campaign_id": camp, "name": "Brann", "entity_type": "npc"})["character_id"]
THUG_SHEET = {"concept": "Ledger Muscle", "skills": ["Breaks Fingers"], "frailty": "Slow on His Feet"}
far = db.db_upsert_character({"campaign_id": camp, "name": "Distant Duke", "entity_type": "npc"})["character_id"]
fartag = db.db_manage_tag("create", camp, scope="character", target_id=far, phrase="Owns the Magistrate", lifespan="permanent")["tag_id"]
s1 = db.db_frame_scene(scn, loc, "Get in?", [thug], None, elapsed_hours=1)
sid = s1["scene_id"]
check("first scene is dramatic (no die yet)", s1.get("scene_type") == "dramatic", s1.get("scene_type"))
skill = q("SELECT tag_id FROM tags WHERE target_id=? AND phrase='Quick Hands'", pc)[0]["tag_id"]
boost = db.db_manage_tag("create", camp, scope="scene", target_id=sid, phrase="Guard Distracted", lifespan="boost")["tag_id"]

r = db.db_resolve_action(sid, "pick the lock", "probable", "the guard turns")
check("bad likelihood rejected", r.get("rejected"), r)
r = db.db_resolve_action(sid, "pick the lock", "likely", "")
check("stakes required", r.get("rejected") and "stakes" in str(r), r)
r = db.db_resolve_action(sid, "pick the lock", "likely", "guard turns", tags_considered=["tag_nope"])
check("unknown tag rejected", r.get("rejected"), r)
r = db.db_resolve_action(sid, "pick the lock", "likely", "guard turns", consumed_tag_ids=[skill])
check("only boosts can be consumed", r.get("rejected") and "boost" in str(r), r)
n_before = len(q("SELECT * FROM oracle_log"))
check("rejections write no log", n_before == 0, n_before)

BANDS[:] = ["yes"]
r = db.db_resolve_action(sid, "pick the lock under the guard's nose", "likely", "the guard turns",
                         tags_considered=[skill, ftag, fartag], consumed_tag_ids=[boost])
check("plain action resolves", r.get("band") == "yes" and r.get("yes") and r.get("log_id"), r)
log = q("SELECT * FROM oracle_log WHERE log_id=?", r["log_id"])[0]
check("logged: kind action, band, scene, stakes, tags", log["kind"] == "action" and log["band"] == "yes" and
      log["scene_id"] == sid and log["stakes"] == "the guard turns" and set(json.loads(log["tags_json"])) == {skill, ftag, fartag}, log)
check("boost consumed", q("SELECT status FROM tags WHERE tag_id=?", boost)[0]["status"] == "consumed")
check("skill tag not consumed", q("SELECT status FROM tags WHERE tag_id=?", skill)[0]["status"] == "active")
check("drew on the PC's faction tag", (r.get("drew_on_factions") or [{}])[0].get("faction_id") == ledger, r.get("drew_on_factions"))
check("off-stage NPC tag warned", any("Distant Duke" in w for w in r.get("warnings", [])), r.get("warnings"))
check("twist counter 0/3", r.get("twist_counter") == "0/3", r.get("twist_counter"))

# complication table suggestion
db.db_upsert_oracle_table(camp, "dock_trouble", ["a patrol", "a fire", "a rival crew"])
with db.get_conn() as conn:
    conn.execute("UPDATE oracle_tables SET trigger_events_json='[\"complication\"]' WHERE category='dock_trouble'")
BANDS[:] = ["no_but"]
r = db.db_resolve_action(sid, "slip past", "50/50", "spotted")
check("complication band points at trigger tables", (r.get("check_tables") or {}).get("categories") == ["dock_trouble"], r)
BANDS[:] = ["yes"]
r = db.db_resolve_action(sid, "slip past", "50/50", "spotted")
check("clean yes: no table suggestion", "check_tables" not in r, r)

# =================================================================================================
# twist counter: 3 extremes across resolve_action + PC-facing ask_oracle
# =================================================================================================
db.db_upsert_oracle_table(camp, "plot_twist", ["an old friend betrays you"])
BANDS[:] = ["no_and"]
r = db.db_resolve_action(sid, "jump the gap", "unlikely", "fall")
check("extreme 1 -> 1/3", r.get("twist_counter") == "1/3", r.get("twist_counter"))
BANDS[:] = ["yes_and"]
r = db.db_ask_oracle(camp, "is the vault open?", "50/50")
check("ask_oracle without scene_id doesn't count", "twist_counter" not in r and
      twc(sid) == 1, r)
BANDS[:] = ["yes_and"]
r = db.db_ask_oracle(camp, "is the vault open?", "50/50", scene_id=sid)
check("PC-facing ask_oracle counts -> 2/3", r.get("twist_counter") == "2/3", r)
BANDS[:] = ["yes_and"]
r = db.db_resolve_action(sid, "crack it", "likely", "alarm")
check("third extreme fires the twist", (r.get("twist") or {}).get("entry") == "an old friend betrays you"
      and r.get("twist_counter") == "0/3", r.get("twist"))
check("twist row logged", len(q("SELECT * FROM oracle_log WHERE kind='twist' AND scene_id=?", sid)) == 1)
r = db.db_ask_oracle(camp, "q", "likely", scene_id="scene_nope")
check("ask_oracle rejects a bad scene_id", r.get("rejected"), r)

# =================================================================================================
# heat
# =================================================================================================
BANDS[:] = ["no"]
r = db.db_resolve_action(sid, "lift a Ledger crate", "50/50", "they notice", heat_target_id=ledger)
check("bad band raises heat 0->1", (r.get("heat") or {}).get("to") == 1 and "band_crossed" not in r["heat"], r.get("heat"))
BANDS[:] = ["no_and"]
r = db.db_resolve_action(sid, "lift another", "50/50", "they notice", heat_target_id=ledger)
check("no_and +2 crosses quiet->watching", r["heat"].get("to") == 3 and r["heat"].get("band_crossed") == "quiet -> watching", r["heat"])
BANDS[:] = ["yes"]
r = db.db_resolve_action(sid, "lift a third", "50/50", "they notice", heat_target_id=ledger)
check("good band leaves heat", r["heat"].get("unchanged"), r["heat"])
r = db.db_resolve_action(sid, "x", "likely", "y", heat_target_id=pc)
check("heat target can't be the PC", r.get("rejected"), r)
hud = db.db_get_hud_state(camp)
check("GM HUD hot_factions", [h["name"] for h in hud.get("hot_factions", [])] == ["Iron Ledger"], hud.get("hot_factions"))
check("GM HUD twist_counter (heat no_and was extreme #1 after reset)", hud.get("twist_counter") == "1/3", hud.get("twist_counter"))
ph = db.db_get_player_hud(camp)["hud"]
check("player HUD HEAT block", "-- HEAT" in ph and "Watching" in ph and "Iron Ledger (3)" in ph, ph)

# =================================================================================================
# start_conflict validation
# =================================================================================================
r = db.db_start_conflict(sid, "brawl", "x", ["Brann"])
check("bad kind rejected", r.get("rejected"), r)
r = db.db_start_conflict(sid, "conflict", "beaten senseless", [thug])
check("conflict needs a resolve per opposing node", r.get("rejected") and "resolve" in str(r), r)
r = db.db_start_conflict(sid, "contest", "they get there first", [{"character_id": thug, "resolve": 3}])
check("contest refuses resolve tracks", r.get("rejected"), r)
r = db.db_start_conflict(sid, "conflict", "x", [{"character_id": "char_nope", "resolve": 3}])
check("unknown character_id rejected", r.get("rejected"), r)
r = db.db_start_conflict(sid, "conflict", "x", [pc])
check("PC can't oppose themself", r.get("rejected"), r)
with db.get_conn() as conn:
    conn.execute("UPDATE campaigns SET lethality='off' WHERE campaign_id=?", (camp,))
r = db.db_start_conflict(sid, "conflict", "x", [{"character_id": thug, "resolve": 3}], lethal=True)
check("lethal refused when lethality off", r.get("rejected") and "off" in str(r), r)
with db.get_conn() as conn:
    conn.execute("UPDATE campaigns SET lethality='declared' WHERE campaign_id=?", (camp,))

# =================================================================================================
# conflict: Cause/Take, NPC turns, opposition taken out -> won, Resolve refill, tags lapse
# =================================================================================================
r = db.db_start_conflict(sid, "conflict", "Brann drags Rook to Voss", [{"character_id": thug, "resolve": 3}])
conf = r.get("conflict_id")
check("conflict opened", conf and r["sides"]["opposition"][0]["resolve"] == 3 and r["sides"]["pc"][0]["character_id"] == pc, r)
r2 = db.db_start_conflict(sid, "challenge", "y", [{"name": "A Door", "resolve": 2}])
check("only one open conflict", r2.get("rejected"), r2)
ctag = db.db_manage_tag("create", camp, scope="scene", target_id=sid, phrase="Blood in the Water", lifespan="conflict")["tag_id"]
BANDS[:] = ["yes"]
r = db.db_resolve_action(sid, "punch Brann", "50/50", "he gets a hold", conflict_id=conf)
check("PC yes: cause 2 -> Brann 1/3", (r.get("cause") or {}).get("resolve") == 1 and r.get("mint_tag"), r.get("cause"))
r = db.db_resolve_action(sid, "Brann swings a pipe", "50/50", "it connects", conflict_id=conf, actor_id=thug)
check("sketch NPC can't roll (1.11 gate)", r.get("rejected") and "full_sheet" in str(r), r)
h = db.db_upsert_character({"campaign_id": camp, "character_id": thug, "sheet": THUG_SHEET, "hydration_status": "full_sheet"})
check("NPC hydrated to full_sheet", h.get("hydration_status") == "full_sheet", h)
BANDS[:] = ["yes_and"]
r = db.db_resolve_action(sid, "Brann swings a pipe", "50/50", "it connects", conflict_id=conf, actor_id=thug)
check("NPC turn yes_and: cause 3 on the PC", (r.get("cause") or {}).get("node") == "Rook" and resolve(pc)["current"] == 3, r.get("cause"))
r = db.db_resolve_action(sid, "x", "likely", "y", conflict_id=conf, actor_id=far)
check("non-node actor rejected", r.get("rejected"), r)
hud = db.db_get_hud_state(camp)
check("GM HUD carries the conflict", (hud.get("conflict") or {}).get("conflict_id") == conf, hud.get("conflict"))
ph = db.db_get_player_hud(camp)["hud"]
check("player HUD CONFLICT block w/ opposing track", "-- CONFLICT" in ph and "Brann  [#--] 1/3" in ph, ph)
check("player HUD shows conflict-scoped tags", "Blood in the Water" in ph, ph)
BANDS[:] = ["no"]
r = db.db_resolve_action(sid, "Brann lunges again", "50/50", "pinned", conflict_id=conf, actor_id=thug)
check("NPC no: take 2 on Brann -> out -> conflict won", (r.get("conflict_closed") or {}).get("status") == "won", r)
check("PC Resolve refilled on close", resolve(pc)["current"] == 6, resolve(pc))
check("conflict tag lapsed on close", q("SELECT status FROM tags WHERE tag_id=?", ctag)[0]["status"] == "lapsed")
check("conflict clocks closed", all(x["status"] == "closed" for x in q("SELECT status FROM clocks WHERE scope='conflict' AND target_id=?", conf)))
r = db.db_resolve_action(sid, "x", "likely", "y", conflict_id=conf)
check("closed conflict refuses exchanges", r.get("rejected"), r)

# multiple opposing nodes need a target
r = db.db_start_conflict(sid, "conflict", "mobbed", [{"name": "Dock Rat A", "resolve": 2}, {"name": "Dock Rat B", "resolve": 2}])
conf2 = r["conflict_id"]
BANDS[:] = ["yes"]
r = db.db_resolve_action(sid, "shove", "likely", "mobbed", conflict_id=conf2)
check("several standing -> target_node_id required", r.get("rejected") and "target_node_id" in str(r), r)
BANDS[:] = ["yes"]
r = db.db_resolve_action(sid, "shove", "likely", "mobbed", conflict_id=conf2, target_node_id="dock rat a")
check("label node targeted (case-insensitive) and out", r.get("node_out") and (r.get("cause") or {}).get("out"), r)
BANDS[:] = ["yes"]
r = db.db_resolve_action(sid, "shove the other", "likely", "mobbed", conflict_id=conf2)
check("last standing node auto-targeted -> won", (r.get("conflict_closed") or {}).get("status") == "won", r)

# =================================================================================================
# taken out (non-lethal): stakes happen, harm tag owed gates rolls + scene changes
# =================================================================================================
conf3 = db.db_start_conflict(sid, "conflict", "the storm wrecks the skiff", [{"name": "The Storm", "resolve": 5}])["conflict_id"]
BANDS[:] = ["no_and", "no_and"]
db.db_resolve_action(sid, "hold the tiller", "unlikely", "capsize", conflict_id=conf3)
r = db.db_resolve_action(sid, "hold on", "unlikely", "capsize", conflict_id=conf3)
check("PC at 0 -> taken out", (r.get("taken_out") or {}).get("harm_tag_owed") and
      (r.get("conflict_closed") or {}).get("status") == "lost" and "TAKEN OUT" in r.get("next", ""), r)
check("Resolve back to full after taken out", resolve(pc)["current"] == 6)
r = db.db_resolve_action(sid, "swim", "likely", "drown")
check("rolls blocked until harm tag", r.get("rejected") and "harm" in str(r), r)
r = db.db_resolve_scene(sid, "2027-01-01T12:00:00", "wrecked", None, "none", "open: still no ship")
check("resolve_scene blocked until harm tag", r.get("rejected"), r)
check("GM alert: harm owed", any("TAKEN OUT" in a for a in db.db_get_hud_state(camp)["gm_alerts"]))
db.db_manage_tag("create", camp, scope="character", target_id=pc, phrase="Waterlogged", lifespan="scene", origin="harm")
r = db.db_resolve_action(sid, "swim", "likely", "drown")
check("a scene-length harm tag doesn't pay it", r.get("rejected"), r)
db.db_manage_tag("create", camp, scope="character", target_id=pc, phrase="Cracked Ribs", lifespan="scenario", origin="harm")
BANDS[:] = ["yes"]
r = db.db_resolve_action(sid, "swim", "likely", "drown")
check("lasting harm tag unblocks", r.get("band") == "yes", r)

# =================================================================================================
# contest, challenge, concede
# =================================================================================================
r = db.db_start_conflict(sid, "contest", "Voss's crew reaches the wreck first", ["Voss's Crew"], contest_target=2)
conf4 = r["conflict_id"]
check("contest opened with tally", r.get("tally") == {"pc": 0, "opposition": 0} and r.get("contest_target") == 2, r)
BANDS[:] = ["no"]
r = db.db_resolve_action(sid, "row hard", "50/50", "they get there first", conflict_id=conf4)
check("no-band scores for the other side", r["contest"]["tally"] == {"pc": 0, "opposition": 1}, r.get("contest"))
BANDS[:] = ["yes_and"]
r = db.db_resolve_action(sid, "catch the current", "50/50", "they get there first", conflict_id=conf4)
check("yes_and scores 2 -> PC wins the contest", (r.get("conflict_closed") or {}).get("status") == "won", r)

# challenge (Morgan 2026-12-17, option C): always tracked, obstacles are passive plain names that never act
r = db.db_start_conflict(sid, "challenge", "the hull gives way", ["The Jammed Hatch"])
check("challenge: obstacle without resolve refused", r.get("rejected") and "resolve" in str(r), r)
r = db.db_start_conflict(sid, "challenge", "the hull gives way", [{"character_id": thug, "resolve": 3}])
check("challenge: a character as obstacle refused (that's a conflict)", r.get("rejected") and "conflict" in str(r), r)
r = db.db_start_conflict(sid, "challenge", "the hull gives way", [{"name": "The Jammed Hatch", "resolve": 3}])
conf5 = r.get("conflict_id")
check("challenge opens with a tracked obstacle", conf5 and r["sides"]["opposition"][0]["resolve"] == 3
      and "never acts" in r.get("procedure", ""), r)
r = db.db_resolve_action(sid, "the hatch slams", "50/50", "x", conflict_id=conf5, actor_id="The Jammed Hatch")
check("challenge: the obstacle can't act", r.get("rejected") and "never act" in str(r), r)
BANDS[:] = ["no_and"]
r = db.db_resolve_action(sid, "force it", "50/50", "the hull gives", conflict_id=conf5)
check("challenge: no_and drains the PC 3, stays open", (r.get("take") or {}).get("resolve") == 3
      and "conflict_closed" not in r, r)
check("challenge: takeout risk speaks of the next attempt",
      "next attempt" in str(r.get("takeout_risk") or r.get("gm_alerts")), r.get("takeout_risk"))
BANDS[:] = ["yes_and"]
r = db.db_resolve_action(sid, "torch the hinges", "50/50", "the hull gives", conflict_id=conf5)
cl = r.get("conflict_closed") or {}
check("challenge: obstacle to 0 -> won, 'obstacle overcome'", cl.get("status") == "won"
      and "obstacle overcome" in str(cl), r)

conf6 = db.db_start_conflict(sid, "conflict", "Brann hauls Rook to Voss", [{"character_id": thug, "resolve": 4}])["conflict_id"]
r = db.db_concede_conflict(conf6, "pc", "")
check("concede needs terms_tag", r.get("rejected"), r)
r = db.db_concede_conflict(conf6, "pc", "Owes Brann a Favor")
tt = q("SELECT * FROM tags WHERE phrase='Owes Brann a Favor'")
check("concede: terms tag on the PC, origin concede", r.get("status") == "conceded" and tt and tt[0]["target_id"] == pc
      and tt[0]["origin"] == "concede", r)
conf7 = db.db_start_conflict(sid, "conflict", "the Duke's men", [{"character_id": far, "resolve": 4}])["conflict_id"]
r = db.db_end_conflict(conf7, "won", "")
check("conflict(end) needs outcome", r.get("rejected"), r)
r = db.db_end_conflict(conf7, "abandoned", "the Duke's men withdrew")
check("conflict(end) closes", r.get("status") == "abandoned", r)

# =================================================================================================
# Resolve refill at scene end, held while a conflict is open; scene type die; meanwhile
# =================================================================================================
set_resolve(pc, 2)
NEXT_TYPE[0] = "meanwhile"
r = db.db_resolve_scene(sid, "2027-01-01T12:00:00", "out of the water", None, "none", "open: still no ship")
check("resolve_scene refills Resolve", r.get("pc_resolve") == 6 and resolve(pc)["current"] == 6, r)
check("resolve_scene rolls the scene type die", r.get("next_scene", {}).get("type") == "meanwhile", r.get("next_scene"))
check("next_scene_type stored", q("SELECT next_scene_type FROM scenes WHERE scene_id=?", sid)[0]["next_scene_type"] == "meanwhile")
loc2 = db.db_upsert_location({"campaign_id": camp, "name": "Ledger House", "scale_tier": "site"})["location_id"]
pc_loc = q("SELECT current_location_id FROM characters WHERE character_id=?", pc)[0]["current_location_id"]
r = db.db_frame_scene(scn, loc2, "What is the Ledger planning?", [], None, elapsed_hours=1)
check("meanwhile without focus_actor_id rejected", r.get("rejected") and "MEANWHILE" in str(r), r)
r = db.db_frame_scene(scn, loc2, "What is the Ledger planning?", [], None, elapsed_hours=1, focus_actor_id=pc)
check("meanwhile focus can't be the PC", r.get("rejected"), r)
r = db.db_frame_scene(scn, loc2, "What is the Ledger planning?", [], None, elapsed_hours=1, focus_actor_id="Iron Ledger")
sid2 = r.get("scene_id")
check("meanwhile scene framed (focus by name)", r.get("scene_type") == "meanwhile" and r.get("focus_actor_id") == ledger, r)
check("meanwhile leaves the PC where they were",
      q("SELECT current_location_id FROM characters WHERE character_id=?", pc)[0]["current_location_id"] == pc_loc)
ph = db.db_get_player_hud(camp)["hud"]
check("player HUD shows scene type + cut-away", "Meanwhile - cut away to Iron Ledger" in ph, ph)
NEXT_TYPE[0] = "quiet"
r = db.db_start_conflict(sid2, "conflict", "a long chase", [{"name": "Ledger Runners", "resolve": 6}])
check("no conflicts in a meanwhile (the player watches)", r.get("rejected") and "MEANWHILE" in str(r), r)
r = db.db_resolve_scene(sid2, "2027-01-01T13:00:00", "the Ledger plots", None, "none", "open: still no ship")
check("meanwhile (non-roster focus) closes", not r.get("rejected"), r)
r = db.db_frame_scene(scn, loc, "The chase", [], None, elapsed_hours=0)
sid2b = r.get("scene_id")
conf8 = db.db_start_conflict(sid2b, "conflict", "a long chase", [{"name": "Ledger Runners", "resolve": 6}])["conflict_id"]
set_resolve(pc, 3)
r = db.db_resolve_scene(sid2b, "2027-01-01T14:00:00", "plotting", None, "none", "open: still no ship")
check("Resolve held while a conflict is open", "held" in str(r.get("pc_resolve")) and resolve(pc)["current"] == 3, r.get("pc_resolve"))
r = db.db_frame_scene(scn, loc, "Back at the dock", [], None, elapsed_hours=1, focus_actor_id=ledger)
sid3 = r.get("scene_id")
check("quiet scene: focus_actor_id ignored with warning", r.get("scene_type") == "quiet" and "focus_actor_id" not in r
      and any("focus_actor_id ignored" in w for w in r.get("warnings", [])), r)
check("GM alert: conflict open from an earlier scene", any("still open" in a for a in db.db_get_hud_state(camp)["gm_alerts"]))

# scenario end abandons the open conflict + heat decays for entities not risked this scenario
with db.get_conn() as conn:
    conn.execute("UPDATE characters SET heat=4 WHERE character_id=?", (far,))
    conn.execute("UPDATE characters SET heat=1 WHERE character_id=?", (thug,))
r = db.db_resolve_scenario(scn, "completed", "x", DISPO, "open: Voss remains")
check("scenario(resolve) ok", not r.get("rejected"), r)
check("open conflict abandoned at scenario end", (r.get("conflicts_abandoned") or [{}])[0].get("conflict_id") == conf8, r.get("conflicts_abandoned"))
check("abandon refills Resolve", resolve(pc)["current"] == 6)
dec = {h["name"]: h for h in r.get("heat_decay", [])}
check("heat decays by HEAT_DECAY_PER_SCENARIO (2) for an entity not risked", dec.get("Distant Duke", {}).get("to") == 2
      and dec["Distant Duke"].get("band_crossed") == "watching -> quiet", r.get("heat_decay"))
check("decay floors at 0", dec.get("Brann", {}).get("to") == 0, r.get("heat_decay"))
check("no decay for the entity risked this scenario", "Iron Ledger" not in dec, dec)

# =================================================================================================
# lethality + PC death (D13)
# =================================================================================================
camp2, pc2, arc2, scn2, loc2b = world("Lethal")
s = db.db_frame_scene(scn2, loc2b, "Duel?", [], None, elapsed_hours=0)["scene_id"]
r = db.db_resolve_action(s, "jump the chasm", "unlikely", "a long fall", lethal=True)
check("declared campaign: lethal single roll refused", r.get("rejected") and "gritty" in str(r), r)
lc = db.db_start_conflict(s, "conflict", "Voss kills Rook", [{"name": "Captain Voss", "resolve": 8}], lethal=True)
check("lethal conflict opens with a lethal_note", lc.get("lethal") and lc.get("lethal_note"), lc)
check("player HUD flags LETHAL", "LETHAL" in db.db_get_player_hud(camp2)["hud"])
BANDS[:] = ["yes"]
r = db.db_resolve_action(s, "parry", "50/50", "run through", conflict_id=lc["conflict_id"], lethal=False)
check("lethal flag inherited from the conflict", r.get("band") == "yes", r)
BANDS[:] = ["no_and", "no_and"]
db.db_resolve_action(s, "riposte", "50/50", "run through", conflict_id=lc["conflict_id"])
r = db.db_resolve_action(s, "riposte", "50/50", "run through", conflict_id=lc["conflict_id"])
check("lethal taken out -> pc_death pending + choices", (r.get("pc_death") or {}).get("pending") and r.get("choices")
      and r.get("pc_death_possible") and "taken_out" not in r, r)
check("lethal: Resolve not refilled", resolve(pc2)["current"] == 0)
r = db.db_resolve_action(s, "crawl", "likely", "x")
check("rolls blocked while death pending", r.get("rejected") and "death" in str(r), r)
check("GM alert: death pending", any("DEATH PENDING" in a for a in db.db_get_hud_state(camp2)["gm_alerts"]))
r = db.db_resolve_pc_death(camp2, "near_death")
check("near_death needs tag_phrase", r.get("rejected"), r)
r = db.db_resolve_pc_death(camp2, "near_death", "Voss's Scar Across the Throat")
check("near_death: permanent harm tag + full Resolve", r.get("pc_resolve") == 6 and
      q("SELECT lifespan, origin FROM tags WHERE phrase=?", "Voss's Scar Across the Throat")[0] == {"lifespan": "permanent", "origin": "harm"}, r)
r = db.db_resolve_pc_death(camp2, "end")
check("nothing pending after resolution", r.get("rejected"), r)

lc2 = db.db_start_conflict(s, "conflict", "Voss finishes it", [{"name": "Captain Voss", "resolve": 8}], lethal=True)["conflict_id"]
BANDS[:] = ["no_and", "no_and"]
db.db_resolve_action(s, "a", "50/50", "dead", conflict_id=lc2)
db.db_resolve_action(s, "b", "50/50", "dead", conflict_id=lc2)
r = db.db_resolve_pc_death(camp2, "successor")
check("successor: PC dead, threads carried", q("SELECT status FROM characters WHERE character_id=?", pc2)[0]["status"] == "dead"
      and any("goal: Buy back my ship" in t for t in r.get("threads_carried", [])), r)
th = json.loads(q("SELECT plot_threads_json FROM scenarios WHERE scenario_id=?", scn2)[0]["plot_threads_json"])
check("carried threads land in the active scenario", any("fallen PC Rook" == t.get("from") for t in th), th)
with db.get_conn() as conn:
    check("dead PC is no longer 'the PC'", db._pc_id(conn, camp2) is None)
r = db.db_upsert_character({"campaign_id": camp2, "name": "Wren", "entity_type": "pc", "sheet": {**SHEET, "concept": "Dock Medic"}})
check("successor PC can be created", r.get("character_id") and not r.get("rejected"), r)
with db.get_conn() as conn:
    check("successor is now the PC", db._pc_id(conn, camp2) == r["character_id"])
check("player HUD shows the successor", "WREN" in db.db_get_player_hud(camp2)["hud"])

with db.get_conn() as conn:
    conn.execute("UPDATE campaigns SET lethality='gritty' WHERE campaign_id=?", (camp2,))
BANDS[:] = ["no_and"]
r = db.db_resolve_action(s, "jump the chasm", "unlikely", "a long fall", lethal=True)
check("gritty: lethal single roll, no_and -> death pending", (r.get("pc_death") or {}).get("pending"), r)
r = db.db_resolve_pc_death(camp2, "end")
check("end: campaign ended", q("SELECT status FROM campaigns WHERE campaign_id=?", camp2)[0]["status"] == "ended", r)
r = db.db_resolve_action(s, "anything", "likely", "x")
check("ended campaign refuses rolls", r.get("rejected") and "ended" in str(r), r)

# =================================================================================================
# server exposes the tools
# =================================================================================================
src = open(os.path.join(os.path.dirname(__file__), "..", "server.py")).read()
check("server tool resolve_action", "@mcp.tool()\ndef resolve_action(" in src)
for act, impl in (("start", "start_conflict"), ("end", "end_conflict"), ("concede", "concede_conflict"),
                  ("resolve_death", "resolve_pc_death")):
    check(f"server tool conflict({act})", f"def {impl}(" in src and f"'{act}': ({impl}," in src)

print(f"\n{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
