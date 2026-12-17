# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""v8 checks-to-engine: clock sync, scene/scenario checkpoints, opposition gate, faction auto-track,
gm_alerts. Runs against a throwaway DB - never the live data/ files.
Run:  .venv/bin/python tests/test_checks_v8.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_v8_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db  # noqa: E402

# Drop 4: the Scene Type die can roll meanwhile (frame_scene then needs focus_actor_id); pin it for suites
# that aren't testing it.
db._roll_scene_type = lambda: (1, "dramatic")

assert db.DB_PATH.startswith(TMP), db.DB_PATH
FAILS = []


def check(cond, label, detail=None):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        FAILS.append(label)
        if detail is not None:
            print("     ", detail)


def camp_row(cid):
    with db.get_conn() as conn:
        return dict(conn.execute("SELECT * FROM campaigns WHERE campaign_id = ?", (cid,)).fetchone())


def alerts(cid):
    return db.db_get_hud_state(cid)["gm_alerts"]


# ---------- ISO-calendar campaign ----------
camp = db.db_create_campaign("V8 ISO", "grim fantasy", "2027-02-16T08:00:00")["campaign_id"]
db.db_update_campaign_time(camp, "2027-02-16T08:00:00")
pc = db.db_upsert_character({"campaign_id": camp, "name": "Walker", "entity_type": "pc"})["character_id"]
U = db.db_upsert_location
reg = U({"campaign_id": camp, "name": "Vale", "scale_tier": "region",
         "playfield": {"unit": "mile", "cell_size": 3, "x_range": [-5, 5], "y_range": [-5, 5], "default_terrain": "road"}})["location_id"]
a = U({"campaign_id": camp, "name": "Alder", "scale_tier": "settlement", "parent_location_id": reg, "coord_x": 0, "coord_y": 0})["location_id"]
b = U({"campaign_id": camp, "name": "Birch", "scale_tier": "settlement", "parent_location_id": reg, "coord_x": 4, "coord_y": 0})["location_id"]
db.db_upsert_connection({"campaign_id": camp, "from_location_id": a, "to_location_id": b, "kind": "road"})
db.db_travel_to_location(camp, pc, a)
t = db.db_travel_to_location(camp, pc, b)
gt = t.get("game_time") or {}
check(gt.get("before") == "2027-02-16T08:00:00" and gt.get("after", "") > "2027-02-16T08:00:00"
      and camp_row(camp)["current_game_time"] == gt.get("after"), "travel advances an ISO clock automatically", t.get("game_time"))
check(not camp_row(camp)["pending_travel_hours"], "nothing owed on an ISO calendar", camp_row(camp)["pending_travel_hours"])

arc = db.db_create_arc(camp, "Arc", "Will the vale hold?", 4, "rise")["arc_id"]
boss = db.db_upsert_character({"campaign_id": camp, "name": "Varrow", "entity_type": "npc", "hydration_status": "sketch"})["character_id"]
mook = db.db_upsert_character({"campaign_id": camp, "name": "Guard", "entity_type": "npc", "hydration_status": "sketch"})["character_id"]
kit = {"pc_hooks": ["x"], "potential_scenes": ["a", "b", "c"],
       "secrets": [{"truth": f"Fact {i}.", "discovery_paths": ["p", "q"]} for i in range(6)],
       "cast": [], "opposition": [{"name": "Varrow", "kind": "antagonist", "character_id": boss}],
       "stakes": {"success": "s", "failure": "f"}}
scn = db.db_frame_scenario(arc, "S", "start", "Can Walker unmask Varrow?", kit, "build")["scenario_id"]

# faction auto-track
fac = db.db_upsert_character({"campaign_id": camp, "name": "House Draven", "entity_type": "faction"})
with db.get_conn() as conn:
    kf = db.jl(conn.execute("SELECT key_factions_json FROM arcs WHERE arc_id = ?", (arc,)).fetchone()[0], [])
check(fac.get("added_to_arc_key_factions") == arc and any(f.get("character_id") == fac["character_id"] for f in kf),
      "new faction auto-added to the active arc's key_factions", (fac, kf))
db.db_upsert_character({"character_id": fac["character_id"], "concept": "Proud Old House"})
with db.get_conn() as conn:
    kf2 = db.jl(conn.execute("SELECT key_factions_json FROM arcs WHERE arc_id = ?", (arc,)).fetchone()[0], [])
check(len(kf2) == len(kf), "updating a faction doesn't add it twice", kf2)
db.db_upsert_character({"campaign_id": camp, "name": "Some Npc", "entity_type": "npc"})
with db.get_conn() as conn:
    kf3 = db.jl(conn.execute("SELECT key_factions_json FROM arcs WHERE arc_id = ?", (arc,)).fetchone()[0], [])
check(len(kf3) == len(kf), "plain NPCs aren't tracked as factions", kf3)

# frame_scene start_time sets the clock; omitted start_time opens at the clock
s1 = db.db_frame_scene(scn, b, "Does the guard talk?", [boss, mook], start_time="2027-02-17T09:00:00")
check(camp_row(camp)["current_game_time"] == "2027-02-17T09:00:00", "frame_scene start_time becomes the campaign clock",
      camp_row(camp)["current_game_time"])

# opposition gate (the roll-side refusal moves to resolve_action in Drop 4; the alert stays here)
check(any("Varrow" in x and "sketch" in x for x in alerts(camp)), "gm_alert flags present sketch opposition", alerts(camp))
# (v11 adds a "no disposition toward the PC" alert for every unseeded NPC - these checks are about hydration)
check(not any("Guard" in x and "sketch" in x for x in alerts(camp)), "disposable sketch NPC not flagged", alerts(camp))
db.db_upsert_character({"character_id": boss, "sheet": {"concept": "Smiling Usurper", "skills": ["Deceive"],
                                                        "frailty": "Vain"}, "hydration_status": "full_sheet"})
check(not any("Varrow" in x and "sketch" in x for x in alerts(camp)), "hydrated opposition: alert clears", alerts(camp))

# resolve_scene checkpoints
sid = s1["scene_id"]
r = db.db_resolve_scene(sid, "2027-02-17T12:00:00", "talked", bookkeeping="none", question_status="maybe")
check(r.get("rejected") and r.get("nothing_written"), "bad question_status rejected, nothing written", r)
with db.get_conn() as conn:
    st = conn.execute("SELECT status FROM scenes WHERE scene_id = ?", (sid,)).fetchone()[0]
check(st == "active", "scene still open after rejection", st)
r = db.db_resolve_scene(sid, "2027-02-17T12:00:00", "talked", bookkeeping="persisted the guard's grudge",
                        question_status="open: Varrow's name still unproven")
with db.get_conn() as conn:
    row = dict(conn.execute("SELECT bookkeeping_note, question_status FROM scenes WHERE scene_id = ?", (sid,)).fetchone())
check(row["bookkeeping_note"] == "persisted the guard's grudge" and row["question_status"].startswith("open"),
      "checkpoints stored on the scene", row)
check("frame the next scene" in r["next_step"], "open question -> keep playing", r["next_step"])
check(camp_row(camp)["current_game_time"] == "2027-02-17T12:00:00", "end_time becomes the campaign clock",
      camp_row(camp)["current_game_time"])

# clock full + open -> next_step asks why
s2 = db.db_frame_scene(scn, b, "Again", [])["scene_id"]
db.db_advance_clock(99, "test", scope="scenario", target_id=scn)
check(any("Scenario clock full" in x for x in alerts(camp)), "gm_alert on full scenario clock", alerts(camp))
r = db.db_resolve_scene(s2, None, "x", bookkeeping="none", question_status="open: one more lead")
check("clock is full" in r["next_step"], "full clock + open -> explain or close", r["next_step"])
s3 = db.db_frame_scene(scn, b, "Final", [])["scene_id"]
r = db.db_resolve_scene(s3, None, "x", bookkeeping="none", question_status="answered: Varrow unmasked")
check("ENDING A SCENARIO" in r["next_step"], "answered -> end the scenario now", r["next_step"])


# resolve_scenario arc checkpoint
ret = {"threads": [], "secrets": [{"reveal_id": f"r{i}", "disposition": "dropped"} for i in range(1, 7)], "stakes_outcome": "x"}
r = db.db_resolve_scenario(scn, "completed", "done", ret, arc_question_status="sorta")
check(r.get("rejected"), "bad arc_question_status rejected", r)
r = db.db_resolve_scenario(scn, "completed", "done", ret, arc_question_status="open: the house still stands")
with db.get_conn() as conn:
    aq = conn.execute("SELECT arc_question_status, status FROM scenarios WHERE scenario_id = ?", (scn,)).fetchone()
check(not r.get("rejected") and aq[0].startswith("open") and aq[1] == "completed" and "new chat" in r["next_step"],
      "arc checkpoint stored; open -> curtain call + new chat", (r, tuple(aq)))
scn2 = db.db_frame_scenario(arc, "S2", "start", "q2?", kit, "build")["scenario_id"]
db.db_advance_clock(99, "test", scope="arc", target_id=arc)
check(any("Arc clock full" in x for x in alerts(camp)), "gm_alert on full arc clock", alerts(camp))
r = db.db_resolve_scenario(scn2, "completed", "done", ret, arc_question_status="answered: the vale held")
check("ARC RESOLUTION" in r["next_step"], "arc answered -> ARC RESOLUTION now", r["next_step"])

# ---------- free-text-calendar campaign ----------
c2 = db.db_create_campaign("V8 Text", "fantasy", "January 1, Year 1")["campaign_id"]
db.db_update_campaign_time(c2, "January 1, Year 1, dawn")
p2 = db.db_upsert_character({"campaign_id": c2, "name": "Grub", "entity_type": "pc"})["character_id"]
r2 = U({"campaign_id": c2, "name": "Downs", "scale_tier": "region",
        "playfield": {"unit": "mile", "cell_size": 2, "x_range": [-5, 5], "y_range": [-5, 5], "default_terrain": "road"}})["location_id"]
x = U({"campaign_id": c2, "name": "Camp", "scale_tier": "site", "parent_location_id": r2, "coord_x": 0, "coord_y": 0})["location_id"]
y = U({"campaign_id": c2, "name": "Ford", "scale_tier": "site", "parent_location_id": r2, "coord_x": 3, "coord_y": 0})["location_id"]
db.db_upsert_connection({"campaign_id": c2, "from_location_id": x, "to_location_id": y, "kind": "trail"})
db.db_travel_to_location(c2, p2, x)
t = db.db_travel_to_location(c2, p2, y)
check(t["game_time"].get("advanced") is False and camp_row(c2)["current_game_time"] == "January 1, Year 1, dawn"
      and camp_row(c2)["pending_travel_hours"] > 0, "free-text calendar: clock untouched, time owed", t.get("game_time"))
check(any("Travel time not yet on the clock" in x for x in alerts(c2)), "gm_alert for owed travel time", alerts(c2))
db.db_update_campaign_time(c2, "January 1, Year 1, midday")
check(not camp_row(c2)["pending_travel_hours"] and not any("Travel time" in x for x in alerts(c2)),
      "campaign(set_time) settles what's owed", camp_row(c2))

# player HUD never shows gm_alerts
h = db.db_get_player_hud(camp)["hud"]
check("clock full" not in h.lower(), "player HUD carries no GM alerts", None)

print(f"\n{len(FAILS)} failure(s)")
sys.exit(1 if FAILS else 0)
