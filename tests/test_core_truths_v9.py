# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""v9 core truths + day rhythm. Runs against a throwaway DB - never the live data/ files.
Run:  .venv/bin/python tests/test_core_truths_v9.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_v9_test_")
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


camp = db.db_create_campaign("V9 Goblins", "pulpy fantasy", "February 5, Year 234, before dawn")["campaign_id"]
db.db_update_campaign_time(camp, "February 5, Year 234, before dawn (the Undercut)")
pc = db.db_upsert_character({"campaign_id": camp, "name": "Grak", "entity_type": "pc"})["character_id"]

# ---------- core truths: create / validate / cap ----------
r = db.db_upsert_core_truth(camp, "Goblin day", "Goblins wake at dusk and sleep ~10:00-18:00.",
                            ["Grak wakes at dawn"])
check(r.get("created") and r["truth"]["wrong"] == ["Grak wakes at dawn"], "create a core truth", r)
tid = r["truth_id"]
r = db.db_upsert_core_truth(camp, "goblin DAY", "dup")
check(r.get("rejected") and any("already exists" in e for e in r["errors"]), "duplicate title rejected", r)
r = db.db_upsert_core_truth(camp, "Too long", "x" * 800)
check(r.get("rejected") and any("700" in e for e in r["errors"]), "overlong rule rejected (rule, not lore)", r)
r = db.db_upsert_core_truth(camp, "No rule", "")
check(r.get("rejected"), "empty rule rejected", r)
r = db.db_upsert_core_truth(camp, "Bad wrong", "ok", "not a list")
check(r.get("rejected"), "wrong_examples must be a list", r)

# edit: only passed fields change; add_wrong_example appends
r = db.db_upsert_core_truth(camp, truth_id=tid, add_wrong_example="a good night's sleep")
check(r["truth"]["rule"].startswith("Goblins wake at dusk") and r["truth"]["wrong"] == ["Grak wakes at dawn", "a good night's sleep"],
      "add_wrong_example appends without touching the rule", r)
r = db.db_upsert_core_truth(camp, truth_id=tid, add_wrong_example="a good night's sleep")
check(len(r["truth"]["wrong"]) == 2, "same wrong example isn't added twice", r)
r = db.db_upsert_core_truth(camp, truth_id=tid, rule="Goblins wake at dusk (~18:00), sleep ~10:00-18:00.")
check(r["truth"]["rule"].startswith("Goblins wake at dusk (~18:00)") and len(r["truth"]["wrong"]) == 2, "rule edit keeps wrong list", r)
r = db.db_upsert_core_truth(camp, truth_id="truth_nope", rule="x")
check(r.get("rejected"), "edit of unknown id rejected", r)

for i in range(2, 13):
    db.db_upsert_core_truth(camp, f"Truth {i}", f"Rule {i}.")
r = db.db_upsert_core_truth(camp, "Truth 13", "Rule 13.")
check(r.get("rejected") and any("cap" in e for e in r["errors"]), "13th core truth refused (cap 12)", r)
lst = db.db_list_core_truths(camp)
check(lst["count"] == 12 and lst["truths"][0]["truth_id"] == tid, "list returns 12, in order", lst["count"])
rm = db.db_remove_core_truth(lst["truths"][-1]["truth_id"])
check(rm.get("count") == 11, "remove frees a slot", rm)
check(db.db_upsert_core_truth(camp, "Truth 13", "Rule 13.").get("created"), "can add again after removal")

# ---------- pushed every turn ----------
hud = db.db_get_hud_state(camp)
check(len(hud["core_truths"]) == 12 and hud["core_truths"][0]["wrong"], "get_hud_state carries core_truths with wrong examples", len(hud["core_truths"]))
check("wrong" not in hud["core_truths"][1], "truths without wrong examples stay compact", hud["core_truths"][1])
rec = db.db_get_recap_context(camp)
check(len(rec["core_truths"]) == 12, "Resume recap carries core_truths")
check(hud["clock_note"] is None, "no clock_note until a rhythm is set", hud["clock_note"])

# ---------- day rhythm ----------
r = db.db_set_day_rhythm(camp, "Goblins (Grak's warren)", "25:00", "10:00")
check(r.get("rejected"), "bad wake time rejected", r)
r = db.db_set_day_rhythm(camp, "Goblins", "18:00", "10:00", [{"from": "18:00"}])
check(r.get("rejected"), "phase without name rejected", r)
phases = [{"from": "18:00", "name": "goblin morning - just up"},
          {"from": "22:00", "name": "goblin midday"},
          {"from": "06:00", "name": "goblin night - dawn to late morning, winding down"}]
r = db.db_set_day_rhythm(camp, "Goblins (Grak's warren)", "18:00", "10:00", phases)
note = r.get("clock_note_now") or ""
check("before dawn" in note and "awake ~11h" in note and "bedtime in ~5h" in note and "goblin midday" in note,
      "before dawn reads as late in the goblin day", note)


def note_at(t):
    return db._clock_note(t, db.db_list_core_truths(camp)["day_rhythm"])


n = note_at("Feb 6, Year 234, dawn")
check("bedtime in ~4h" in n and "goblin night" in n, "dawn = goblin night phase, bed in ~4h", n)
n = note_at("Feb 6, Year 234, midday")
check("ASLEEP" in n and "~6h until they wake" in n, "midday = asleep, flagged as pushing against nature", n)
n = note_at("Feb 6, Year 234, dusk")
check("awake ~0h" in n and "goblin morning" in n, "dusk = just up", n)
n = note_at("2027-02-16T23:30:00")
check("23:30" in n and "goblin midday" in n, "ISO time read", n)
n = note_at("Feb 6, 3pm")
check("15:00" in n and "ASLEEP" in n, "'3pm' read", n)
n = note_at("Feb 6, Year 234, late morning")
check("about bedtime now" in n, "late morning = right at goblin bedtime, not 'asleep'", n)
n = note_at("Feb 6, Year 234")
check("Time of day isn't in" in n, "no time of day -> asks for one", n)
check(db._hour_of("Feb 6, before dawn")[0] == 5 and db._hour_of("late morning")[0] == 10
      and db._hour_of("the dead of night")[0] == 2 and db._hour_of("midnight")[0] == 0, "time-of-day words parse to the right hours")

hud = db.db_get_hud_state(camp)
check(hud["clock_note"] and "bedtime" in hud["clock_note"], "get_hud_state carries clock_note", hud["clock_note"])
ph = db.db_get_player_hud(camp)["hud"]
check("bedtime in ~5h" in ph, "player HUD shows the clock note", ph[:600])

# frame_scene reply carries the note for the scene's own start time
arc = db.db_create_arc(camp, "Arc", "Will the Undercut stand?", 4, "rise")["arc_id"]
kit = {"pc_hooks": ["x"], "potential_scenes": ["a", "b", "c"],
       "secrets": [{"truth": f"Fact {i}.", "discovery_paths": ["p", "q"]} for i in range(6)],
       "cast": [], "opposition": [{"name": "Hunters", "kind": "faction"}],
       "stakes": {"success": "s", "failure": "f"}}
scn = db.db_frame_scenario(arc, "S", "start", "Can Grak hold the ravine?", kit, "siege")
scn_id = scn.get("scenario_id")
loc = db.db_upsert_location({"campaign_id": camp, "name": "The Undercut", "scale_tier": "site"})["location_id"]
fs = db.db_frame_scene(scn_id, loc, "Q?", [], "Feb 6, Year 234, noon")
check("ASLEEP" in (fs.get("clock_note") or ""), "frame_scene returns a clock_note for its start_time", fs.get("clock_note") or fs)

# player view text
txt = db.db_list_core_truths(camp)["text"]
check("CORE TRUTHS" in txt and "1. Goblin day" in txt and "x not: Grak wakes at dawn" in txt and "DAY RHYTHM" in txt
      and "up at 18:00, asleep at 10:00" in txt, "// canon text: truths, wrong examples, rhythm", txt[:700])

cl = db.db_set_day_rhythm(camp, clear=True)
check(cl["day_rhythm"] is None and db.db_get_hud_state(camp)["clock_note"] is None, "clear removes the rhythm")

# a second campaign doesn't see the first's truths
other = db.db_create_campaign("Other", "sci-fi", "2300-01-01T00:00:00")["campaign_id"]
check(db.db_get_hud_state(other)["core_truths"] == [], "truths are per-campaign")

print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nALL PASS")
sys.exit(1 if FAILS else 0)
