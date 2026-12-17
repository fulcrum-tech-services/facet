# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""MEANWHILE scenes (Morgan, 2026-12-17): a short cutaway the player watches, no input.

    - no on-screen contests: resolve_action / conflict(start) refused
    - the scenario clock never moves in one (the PC made no progress); the actor's agenda clock can
    - it happens NOW: start_time ignored, end_time doesn't move the campaign clock; the PC stays put
    - a world actor's meanwhile can't close until world_actor(record_action) logs the move WITH a secret
      (what the PC will run into), using their pending event when one exists; no downgrade to a hint
    - a non-roster focus (no world actors) has no such requirement
    Runs against a throwaway DB.  Run:  .venv/bin/python tests/test_meanwhile.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_meanwhile_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db  # noqa: E402

assert db.DB_PATH.startswith(TMP), db.DB_PATH
FAILS = []


def check(cond, label, detail=None):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        FAILS.append(label)
        if detail is not None:
            print("     ", detail)


def force_next(scenario_id, kind):
    """Set the last resolved scene's rolled next type (the die is random)."""
    with db.get_conn() as conn:
        conn.execute("UPDATE scenes SET next_scene_type = ? WHERE rowid = (SELECT MAX(s.rowid) FROM scenes s "
                     "WHERE s.scenario_id = ? AND s.status = 'resolved')", (kind, scenario_id))


def frame_any(scn, loc, q, focus, **kw):
    r = db.db_frame_scene(scn, loc, q, **kw)
    if r.get("rejected") and "MEANWHILE" in str(r):
        r = db.db_frame_scene(scn, loc, q, focus_actor_id=focus, **kw)
    assert "scene_id" in r, r
    return r


camp = db.db_create_campaign("Meanwhile Test", "grim fantasy")["campaign_id"]
pc = db.db_upsert_character({"campaign_id": camp, "name": "Wren", "entity_type": "pc"})["character_id"]
town = db.db_upsert_location({"campaign_id": camp, "name": "Millbrook", "scale_tier": "site"})["location_id"]
keep = db.db_upsert_location({"campaign_id": camp, "name": "Varrow's Keep", "scale_tier": "site"})["location_id"]
org = db.db_upsert_character({"campaign_id": camp, "name": "Iron Ledger", "entity_type": "organization",
                              "hydration_status": "full_sheet",
                              "sheet": {"concept": "River Moneylenders", "skills": ["Coin: bribes, buys, outbids"],
                                        "frailty": "Overextended"}})["character_id"]
r = db.db_upsert_world_actor(camp, {"character_id": org, "lane": "rival", "state": "active", "agenda": "Own the river",
                                    "tempo": "steady", "clock_max": 6, "current_move": "Buy the ferry"})
check(r.get("character_id") == org, "world actor created", r)
arc = db.db_create_arc(camp, "Arc", "Will the vale hold?", 8, "rise")["arc_id"]
kit = {"pc_hooks": ["Goal: hold the mill"], "potential_scenes": ["a", "b", "c"],
       "reveals": [{"truth": f"Mill fact {i}.", "discovery_paths": ["p", "q"]} for i in range(8)],
       "stakes": {"success": "s", "failure": "f"}}
scn = db.db_frame_scenario(arc, "Mill", "start", "Who gets the mill?", kit, "build")["scenario_id"]

s1 = frame_any(scn, town, "Opening", org, start_time="Day 3, morning", elapsed_hours=0)
db.db_resolve_scene(s1["scene_id"], "Day 3, noon", "Opening.", question_status="open: x", bookkeeping="none")
force_next(scn, "meanwhile")

# --- framing ---
r = db.db_frame_scene(scn, keep, "What is the Ledger doing?", elapsed_hours=0)
check(r.get("rejected") and "focus_actor_id" in str(r), "meanwhile needs a focus actor", r)
mw = db.db_frame_scene(scn, keep, "What is the Ledger doing?", elapsed_hours=0, focus_actor_id=org,
                       start_time="Day 1, dawn")
check(mw.get("scene_type") == "meanwhile" and any("start_time ignored" in w for w in mw.get("warnings", [])),
      "meanwhile frames; an earlier start_time is ignored with a warning", mw)
hud = db.db_get_hud_state(camp)
with db.get_conn() as conn:
    gt = conn.execute("SELECT current_game_time FROM campaigns WHERE campaign_id = ?", (camp,)).fetchone()[0]
    pc_loc = conn.execute("SELECT current_location_id FROM characters WHERE character_id = ?", (pc,)).fetchone()[0]
check(gt == "Day 3, noon", "campaign clock not moved back by the cutaway", gt)
check(pc_loc == town, "the PC stays where they are", pc_loc)
mid = mw["scene_id"]

# --- no rolls ---
r = db.db_resolve_action(mid, "Wren listens at the door", "50/50", "overhear")
check(r.get("rejected") and "MEANWHILE" in str(r), "resolve_action refused in a meanwhile", r)
r = db.db_start_conflict(mid, "challenge", "break in", ["The Gate"])
check(r.get("rejected") and "MEANWHILE" in str(r), "conflict(start) refused in a meanwhile", r)
r = db.db_ask_oracle(camp, "Does the ferryman take the bribe?", "likely", None)
check(not r.get("rejected"), "ask_oracle still works (offscreen uncertainty)", r)

# --- scenario clock frozen; actor clock not ---
r = db.db_advance_clock(1, "x", scope="scenario", target_id=scn)
check(r.get("rejected") and "never moves the scenario clock" in str(r), "scenario clock can't move in a meanwhile", r)

# --- can't close without the recorded move ---
r = db.db_resolve_scene(mid, "Day 9", "The Ledger buys the ferry.", question_status="open: x", bookkeeping="none")
check(r.get("rejected") and "world_actor(record_action)" in str(r), "meanwhile can't close before the actor's move is recorded", r)
r = db.db_record_actor_action(camp, org, "Bought the ferry", downgrade_to_hint=True)
check(r.get("rejected") and "not a hint" in str(r), "no downgrade to a hint in the focus actor's meanwhile", r)
r = db.db_record_actor_action(camp, org, "Bought the ferry", clock_delta=1)
check(r.get("rejected") and "at least one secret" in str(r), "meanwhile action must write a secret", r)
r = db.db_record_actor_action(camp, org, "Bought the ferry", clock_delta=1,
                              secrets=[{"truth": "The Iron Ledger owns the ferry now.",
                                        "discovery_paths": ["the new toll board", "the ferryman's grumbling"]}])
check(not r.get("rejected") and r.get("clock_current") == 1 and r["secrets_placed"][0]["where"] == "arc",
      "the move is recorded: agenda clock +1, secret on the arc", r)
r = db.db_resolve_scene(mid, "Day 9", "The Ledger buys the ferry.", question_status="open: x", bookkeeping="none")
check(not r.get("rejected"), "meanwhile closes once the move is recorded", r.get("errors"))
with db.get_conn() as conn:
    extra = conn.execute("SELECT COUNT(*) FROM actor_events WHERE character_id = ? AND scene_id = ? AND kind IN "
                         "('stir','hint','stymied')", (org, mid)).fetchone()[0]
    quiet = conn.execute("SELECT scenes_since_action FROM world_actors WHERE character_id = ?", (org,)).fetchone()[0]
check(extra == 0, "the focus actor isn't stir-checked again at its own meanwhile's close", extra)
check(quiet == 0, "the focus actor's quiet counter stays 0 after its meanwhile", quiet)
with db.get_conn() as conn:
    gt = conn.execute("SELECT current_game_time FROM campaigns WHERE campaign_id = ?", (camp,)).fetchone()[0]
check(gt == "Day 3, noon", "a meanwhile's end_time doesn't move the campaign clock", gt)
rv = r.get("secrets_review") or {}
check(any("ferry" in (e.get("truth") or "") for e in rv.get("new_from_actors", [])),
      "the meanwhile's secret shows up in that scene's secrets_review", rv)

# --- pending event is the one used ---
force_next(scn, "quiet")
s3 = db.db_frame_scene(scn, town, "Back at the mill", elapsed_hours=1)
assert s3.get("scene_type") == "quiet", s3
with db.get_conn() as conn:
    ev = db._log_actor_event(conn, camp, org, "stir", status="pending", detail={})
r = db.db_resolve_scene(s3["scene_id"], "Day 3, evening", "Quiet.", question_status="open: x", bookkeeping="none")
assert not r.get("rejected"), r
force_next(scn, "meanwhile")
mw2 = db.db_frame_scene(scn, keep, "The Ledger moves", elapsed_hours=0, focus_actor_id=org)
r = db.db_resolve_scene(mw2["scene_id"], None, "x", question_status="open: x", bookkeeping="none")
check(r.get("rejected") and ev in str(r), "refusal names the actor's pending event to use", r)
r = db.db_record_actor_action(camp, org, "Hired river toughs", event_id=ev, clock_delta=1,
                              secrets=[{"truth": "Ledger toughs watch the mill road.", "discovery_paths": ["a", "b"]}])
r = db.db_resolve_scene(mw2["scene_id"], None, "x", question_status="open: x", bookkeeping="none")
check(not r.get("rejected"), "closing with the pending event recorded works", r.get("errors"))

# --- non-roster focus: no requirement ---
miller = db.db_upsert_character({"campaign_id": camp, "name": "Old Hobb", "entity_type": "npc"})["character_id"]
force_next(scn, "meanwhile")
mw3 = db.db_frame_scene(scn, town, "Hobb's night", elapsed_hours=0, focus_actor_id=miller)
r = db.db_resolve_scene(mw3["scene_id"], None, "Hobb hides the deed.", question_status="open: x", bookkeeping="none")
check(not r.get("rejected"), "a non-roster focus closes without an actor action", r.get("errors"))

# --- never two cutaways in a row ---
force_next(scn, "quiet")
q1 = db.db_frame_scene(scn, town, "Mill again", elapsed_hours=1)
db.db_resolve_scene(q1["scene_id"], "Day 4", "x", question_status="open: x", bookkeeping="none")
force_next(scn, "meanwhile")
mw4 = db.db_frame_scene(scn, town, "Hobb again", elapsed_hours=0, focus_actor_id=miller)
_real = db._roll_scene_type
db._roll_scene_type = lambda: (6, "meanwhile")
r = db.db_resolve_scene(mw4["scene_id"], None, "x", question_status="open: x", bookkeeping="none")
db._roll_scene_type = _real
check(r.get("next_scene", {}).get("type") == "quiet" and "two cutaways" in r["next_scene"].get("note", ""),
      "a meanwhile right after a meanwhile becomes quiet", r.get("next_scene"))

print(f"\n{'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAILED'}")
sys.exit(1 if FAILS else 0)
