# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Turn-logging alert (Morgan, 2026-12-20): log_story_event was a passive per-turn prompt
instruction with no engine-side check - confirmed live in a real campaign (86 oracle_log rows
across 6 scenes, only 4 story_events total, declining to 0 as the session went on). resolve_scene
now surfaces turns_logged_this_scene and, for a non-meanwhile scene closing at 0, prefixes
next_step with a backfill instruction - meanwhile scenes have no player turns by design (the
player only watches) so they're exempt. log_story_event itself has no status gate: it's still a
plain INSERT against scene_id, so a missed turn can be backfilled even after resolve_scene closes
the scene, as long as the chat still holds the narration in context.
Runs against a throwaway DB.  Run:  .venv/bin/python tests/test_turn_logging_alert.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_turnlog_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db  # noqa: E402

db._roll_scene_type = lambda: (1, "dramatic")  # pin: this suite isn't testing the die

assert db.DB_PATH.startswith(TMP), db.DB_PATH
FAILS = []


def check(cond, label, detail=None):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        FAILS.append(label)
        if detail is not None:
            print("     ", detail)


def force_next(scenario_id, kind):
    with db.get_conn() as conn:
        conn.execute("UPDATE scenes SET next_scene_type = ? WHERE rowid = (SELECT MAX(s.rowid) FROM scenes s "
                     "WHERE s.scenario_id = ? AND s.status = 'resolved')", (kind, scenario_id))


camp = db.db_create_campaign("Turn Log Test", "grim fantasy")["campaign_id"]
pc = db.db_upsert_character({"campaign_id": camp, "name": "Rook", "entity_type": "pc"})["character_id"]
town = db.db_upsert_location({"campaign_id": camp, "name": "Millbrook", "scale_tier": "site"})["location_id"]
arc = db.db_create_arc(camp, "Arc", "Will the vale hold?", 8, "rise")["arc_id"]
kit = {"pc_hooks": ["x"], "potential_scenes": ["a", "b", "c"],
       "reveals": [{"truth": f"Fact {i}.", "discovery_paths": ["p", "q"]} for i in range(8)],
       "stakes": {"success": "s", "failure": "f"}}
scn = db.db_frame_scenario(arc, "S", "start", "Can Rook hold the mill?", kit, "build")["scenario_id"]

# --- a real scene with turns logged: no alert, correct count ---
s1 = db.db_frame_scene(scn, town, "Opening", elapsed_hours=0)
sid1 = s1["scene_id"]
db.db_log_story_event(camp, sid1, 1, "Rook checks the mill door.", None, "The door is barred from within.")
db.db_log_story_event(camp, sid1, 2, "Rook knocks.", None, "Silence, then footsteps.")
r1 = db.db_resolve_scene(sid1, "Day 3, noon", "Rook found the mill barred.", question_status="open: x",
                          bookkeeping="none")
check(not r1.get("rejected"), "scene with logged turns resolves cleanly", r1.get("errors"))
check(r1.get("turns_logged_this_scene") == 2, "turns_logged_this_scene counts real log_story_event calls", r1)
check("0 turns were logged" not in str(r1.get("next_step")), "no backfill alert when turns were logged", r1)

# --- a real scene with ZERO turns logged: alert fires ---
force_next(scn, "dramatic")
s2 = db.db_frame_scene(scn, town, "The confrontation", elapsed_hours=1)
sid2 = s2["scene_id"]
r2 = db.db_resolve_scene(sid2, "Day 3, evening", "Rook confronted the miller.", question_status="open: x",
                         bookkeeping="none")
check(not r2.get("rejected"), "scene with zero logged turns still resolves (not a hard block)", r2.get("errors"))
check(r2.get("turns_logged_this_scene") == 0, "turns_logged_this_scene is 0 when nothing was logged", r2)
check("0 turns were logged" in str(r2.get("next_step")) and "backfill" in str(r2.get("next_step")),
      "backfill alert fires for a dramatic scene closing at 0", r2.get("next_step"))

# --- backfill after close still works (no status gate on log_story_event) ---
back = db.db_log_story_event(camp, sid2, 1, "Rook confronts the miller directly.",
                             None, "The miller's hands shake on the ledger.")
check("event_id" in back and not back.get("rejected"), "log_story_event accepts a backfill against an "
      "already-resolved scene_id", back)
with db.get_conn() as conn:
    cnt = conn.execute("SELECT COUNT(*) FROM story_events WHERE scene_id = ?", (sid2,)).fetchone()[0]
check(cnt == 1, "the backfilled row actually lands in story_events", cnt)

# --- a MEANWHILE scene with zero turns: no alert (by design, no player turns exist) ---
org = db.db_upsert_character({"campaign_id": camp, "name": "Iron Ledger", "entity_type": "organization",
                              "hydration_status": "full_sheet",
                              "sheet": {"concept": "River Moneylenders", "skills": ["Coin: bribes, buys"],
                                        "frailty": "Overextended"}})["character_id"]
db.db_upsert_world_actor(camp, {"character_id": org, "lane": "rival", "state": "active", "agenda": "Own the river",
                                "tempo": "steady", "clock_max": 6, "current_move": "Buy the ferry"})
force_next(scn, "meanwhile")
mw = db.db_frame_scene(scn, town, "Meanwhile: the Ledger moves", elapsed_hours=0, focus_actor_id=org)
db.db_record_actor_action(camp, org, "Bought the ferry", clock_delta=1,
                          secrets=[{"truth": "The Iron Ledger owns the ferry now.",
                                    "discovery_paths": ["the new toll board", "the ferryman's grumbling"]}])
r3 = db.db_resolve_scene(mw["scene_id"], None, "The Ledger bought the ferry.", question_status="open: x",
                         bookkeeping="none")
check(not r3.get("rejected"), "meanwhile resolves cleanly", r3.get("errors"))
check(r3.get("turns_logged_this_scene") == 0, "meanwhile legitimately has 0 turns logged", r3)
check("0 turns were logged" not in str(r3.get("next_step")), "no backfill alert on a meanwhile (no player turns exist)", r3)

print(f"\n{'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAILED'}")
sys.exit(1 if FAILS else 0)
