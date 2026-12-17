# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Secrets are working answers, not canon until revealed (Morgan, 2026-12-17).

    Prep upserts merge secrets by reveal_id: edits touch only what's given, engine-owned state (revealed
    flags, clues_found, actor provenance) always carries over, unmentioned secrets are kept. Revealed
    secrets can't be reworded or dropped; actor-written ones can be dropped but not reworded; rewording a
    clued secret warns with the clues; a mystery's culprit is locked once a clue points at it.
    Runs against a throwaway DB.  Run:  .venv/bin/python tests/test_secrets_working.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_secrets_test_")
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


def sec(rid, truth, n=2, **kw):
    return {"reveal_id": rid, "truth": truth, "discovery_paths": [f"path {k}" for k in range(n)], **kw}


def frame(scn, loc, q, focus):
    """frame_scene, answering a MEANWHILE scene-type die with a focus actor (the die is random)."""
    r = db.db_frame_scene(scn, loc, q)
    if r.get("rejected") and "MEANWHILE" in str(r):
        r = db.db_frame_scene(scn, loc, q, focus_actor_id=focus)
    assert "scene_id" in r, r
    return r


camp = db.db_create_campaign("Secrets Test", "grim fantasy")["campaign_id"]
db.db_upsert_character({"campaign_id": camp, "name": "Rook", "entity_type": "pc"})
ilsa = db.db_upsert_character({"campaign_id": camp, "name": "Ilsa", "entity_type": "npc",
                               "sheet": {"concept": "Poisoner Abbess", "skills": ["Poisons"], "frailty": "Pious"},
                               "hydration_status": "full_sheet"})["character_id"]
brann = db.db_upsert_character({"campaign_id": camp, "name": "Brann", "entity_type": "npc",
                                "sheet": {"concept": "Dock Boss", "skills": ["Brawling"], "frailty": "Greedy"},
                                "hydration_status": "full_sheet"})["character_id"]
arc = db.db_create_arc(camp, "Arc", "Can they?", 8, "intrigue")["arc_id"]
kit = {
    "pc_hooks": ["Goal: find the poisoner"],
    "potential_scenes": ["The wake", "The abbey", "The docks"],
    "reveals": [sec("core", "Ilsa poisoned the Abbot to take his seat.", 3, core=True, antagonist_id=ilsa),
                sec("r2", "The Abbot's ledger is hidden in the bell tower."),
                sec("r3", "Brann's crew moved the bodies."),
                sec("r4", "The novice saw Ilsa in the herb garden."),
                sec("r5", "The bishop knows and is staying quiet."),
                sec("r6", "The poison came from the river market.")],
    "cast": [{"character_id": ilsa, "name": "Ilsa", "role": "abbess"},
             {"character_id": brann, "name": "Brann", "role": "dock boss"}],
    "opposition": [{"name": "Ilsa", "kind": "antagonist", "character_id": ilsa}],
    "stakes": {"success": "justice", "failure": "Ilsa takes the seat"},
}
r = db.db_frame_scenario(arc, "The Abbot's Death", "the bell tolls", "Who killed the Abbot?", kit, "mystery")
check("scenario_id" in r, "mystery scenario frames", r)
sid: str = r["scenario_id"]


def prep():
    return {s["reveal_id"]: s for s in db.db_get_scenario_prep(sid)["reveals"]}


# --- edit one secret by id; the rest are kept ---
r = db.db_upsert_scenario_prep(sid, {"reveals": [sec("r2", "The Abbot's ledger is hidden in the crypt.")]})
p = prep()
check(not r.get("rejected") and len(p) == 6, "editing one secret keeps the other five", r.get("errors") or len(p))
check(p["r2"]["truth"].endswith("in the crypt."), "r2 reworded")
check("reworded r2" in r.get("secret_changes", []), "reply lists the change", r.get("secret_changes"))

# --- add a new one by sending just it ---
r = db.db_upsert_scenario_prep(sid, {"reveals": [{"truth": "The sexton keeps a second key.",
                                                  "discovery_paths": ["a", "b"]}]})
p = prep()
check(len(p) == 7 and any(s["truth"].startswith("The sexton") for s in p.values()), "new secret appended", list(p))

# --- drop an unrevealed one ---
r = db.db_upsert_scenario_prep(sid, {"reveals": [{"reveal_id": "r6", "drop": True}]})
p = prep()
check("r6" not in p and len(p) == 6 and "dropped r6" in r.get("secret_changes", []), "drop removes an unrevealed secret", r)
r = db.db_upsert_scenario_prep(sid, {"reveals": [{"reveal_id": "nope", "drop": True}]})
check(r.get("rejected") and "no such secret" in str(r), "dropping an unknown id refused", r)

# --- clues carry over; rewording a clued secret warns with the clues ---
db.db_log_clue(camp, "r3", "a cart track runs from the crypt to the river")
r = db.db_upsert_scenario_prep(sid, {"reveals": [sec("r3", "Brann's crew moved the bodies by boat.")]})
p = prep()
check(not r.get("rejected") and len(p["r3"].get("clues_found", [])) == 1, "clues_found survives a reword", p["r3"])
check(any("cart track" in w for w in r.get("warnings", [])), "reword of a clued secret warns with the clue", r.get("warnings"))
# a caller sending engine fields can't overwrite them
r = db.db_upsert_scenario_prep(sid, {"reveals": [{"reveal_id": "r3", "clues_found": [], "is_revealed": True}]})
p = prep()
check(len(p["r3"]["clues_found"]) == 1 and not p["r3"].get("is_revealed"), "engine-owned fields can't be overwritten", p["r3"])

# --- revealed secrets are canon ---
db.db_trigger_reveal(camp, "scenario", sid, "r4", "the novice confessed")
r = db.db_upsert_scenario_prep(sid, {"reveals": [sec("r4", "The novice saw Brann in the garden.")]})
check(r.get("rejected") and "canon" in str(r), "rewording a revealed secret refused", r)
r = db.db_upsert_scenario_prep(sid, {"reveals": [{"reveal_id": "r4", "drop": True}]})
check(r.get("rejected") and "canon" in str(r), "dropping a revealed secret refused", r)
r = db.db_upsert_scenario_prep(sid, {"reveals": [{"reveal_id": "r4", "discovery_paths": ["x", "y", "z"]}]})
check(not r.get("rejected") and prep()["r4"].get("is_revealed"), "a revealed secret keeps is_revealed through an edit", r)

# --- the full list resent (old style) still works and keeps the flags ---
full = list(prep().values())
for s in full:
    s.pop("clues_found", None)
    s.pop("is_revealed", None)
r = db.db_upsert_scenario_prep(sid, {"reveals": full})
p = prep()
check(not r.get("rejected") and p["r4"].get("is_revealed") and len(p["r3"]["clues_found"]) == 1,
      "resending the whole list from memory can't wipe revealed flags or clues", r.get("errors"))

# --- mystery culprit: swappable until a clue points at it ---
r = db.db_upsert_scenario_prep(sid, {"reveals": [sec("core", "Brann poisoned the Abbot for the abbey's debts.", 3,
                                                     core=True, antagonist_id=brann)]})
check(not r.get("rejected") and prep()["core"]["antagonist_id"] == brann, "culprit can change before any clue", r)
db.db_log_clue(camp, "core", "Brann's ring was found by the bed")
r = db.db_upsert_scenario_prep(sid, {"reveals": [sec("core", "Ilsa poisoned the Abbot.", 3, core=True, antagonist_id=ilsa)]})
check(r.get("rejected") and "culprit can't change" in str(r), "culprit locked once a clue points at it", r)
r = db.db_upsert_scenario_prep(sid, {"reveals": [sec("core", "Brann poisoned the Abbot with river-market hemlock.", 3,
                                                     core=True, antagonist_id=brann)]})
check(not r.get("rejected") and any("ring" in w for w in r.get("warnings", [])),
      "same culprit, new detail: allowed, with the clue to check against", r.get("warnings"))

# --- actor-written secrets: drop yes, reword no ---
with db.get_conn() as conn:
    cur = db.jl(conn.execute("SELECT reveals_json FROM scenarios WHERE scenario_id = ?", (sid,)).fetchone()[0], [])
    cur.append({"reveal_id": "a9", "truth": "Brann paid the bishop off.", "discovery_paths": ["a", "b"],
                "is_revealed": False, "source_actor_id": brann, "written_at_clock": 3})
    conn.execute("UPDATE scenarios SET reveals_json = ? WHERE scenario_id = ?", (db.j(cur), sid))
r = db.db_upsert_scenario_prep(sid, {"reveals": [sec("a9", "Brann threatened the bishop.")]})
check(r.get("rejected") and "offscreen actor" in str(r), "rewording an actor-written secret refused", r)
r = db.db_upsert_scenario_prep(sid, {"reveals": [{"reveal_id": "a9", "discovery_paths": ["a", "b", "c"]}]})
check(not r.get("rejected") and prep()["a9"].get("source_actor_id") == brann, "actor secret: paths editable, provenance kept", r)
r = db.db_upsert_scenario_prep(sid, {"reveals": [{"reveal_id": "a9", "drop": True}]})
check(not r.get("rejected") and "a9" not in prep(), "actor secret can be dropped (left to fade)", r)

# --- arc long-fuse reveals merge the same way ---
r = db.db_upsert_arc_prep(arc, {"long_fuse_reveals": [sec("L1", "The Order funds the abbey."),
                                                      sec("L2", "The river market is a front.")]})
r = db.db_upsert_arc_prep(arc, {"long_fuse_reveals": [sec("L1", "The Order owns the abbey outright.")]})
lf = {s["reveal_id"]: s for s in db.db_get_arc_prep(arc)["long_fuse_reveals"]}
check(len(lf) == 2 and lf["L1"]["truth"].endswith("outright."), "arc: editing L1 keeps L2", lf)
db.db_trigger_reveal(camp, "arc", arc, "L2", "found the deeds")
r = db.db_upsert_arc_prep(arc, {"long_fuse_reveals": [sec("L2", "The river market is honest.")]})
check(r.get("rejected") and "canon" in str(r), "arc: revealed long-fuse secret can't be reworded", r)

# --- resolve_scene shows the unrevealed secrets once per scene ---
loc = db.db_upsert_location({"campaign_id": camp, "name": "The Abbey", "scale": "site"})
loc_id = loc.get("location_id") if isinstance(loc, dict) else loc
sc1 = frame(sid, loc_id, "Does the sexton talk?", brann)
r = db.db_resolve_scene(sc1["scene_id"], None, "The sexton stalls.", question_status="open: still no culprit")
rv = r.get("secrets_review") or {}
ids = {s["reveal_id"]: s for s in rv.get("scenario", [])}
check(rv and "r4" not in ids and "r3" in ids, "secrets_review lists unrevealed scenario secrets, not revealed ones", rv)
check(ids.get("r3", {}).get("clues_caught") == 1 and ids.get("core", {}).get("core") is True,
      "review carries clue counts and marks the core", ids)
check(str(rv.get("arc_long_fuse", "")).startswith("1 other unrevealed"), "arc long-fuse shown as a count, not the list", rv)
check("theory" in rv.get("check", ""), "review carries the check questions", rv.get("check"))
sc2 = frame(sid, loc_id, "Confrontation", brann)
r = db.db_resolve_scene(sc2["scene_id"], None, "Brann confesses.", question_status="answered: Brann did it")
check("secrets_review" not in r, "no review when the question is answered (scenario close reads the prep)", list(r))

# --- actor secrets live on the arc; new ones show in the review; pull moves them whole ---
camp2 = db.db_create_campaign("Pull Test", "grim fantasy")["campaign_id"]
db.db_upsert_character({"campaign_id": camp2, "name": "Wren", "entity_type": "pc"})
arc2 = db.db_create_arc(camp2, "Arc2", "Will the vale hold?", 8, "rise")["arc_id"]
boss = db.db_upsert_character({"campaign_id": camp2, "name": "Varrow", "entity_type": "npc",
                               "sheet": {"concept": "Toll Baron", "skills": ["Ledgers"], "frailty": "Vain"},
                               "hydration_status": "full_sheet"})["character_id"]
# two actor secrets on the arc BEFORE any scenario (waiting), one with a clue
with db.get_conn() as conn:
    placed, errs, _w = db._append_actor_secrets(conn, camp2, boss, [
        {"truth": "Varrow bought the mill.", "discovery_paths": ["a", "b"]},
        {"truth": "Varrow bribed the reeve.", "discovery_paths": ["a", "b"]}])
check(not errs and all(p["where"] == "arc" for p in placed), "with no scenario, actor secrets land on the arc", placed)
w1, w2 = placed[0]["reveal_id"], placed[1]["reveal_id"]
db.db_log_clue(camp2, w1, "the mill's new sign")
kit2 = {"pc_hooks": ["Goal: hold the vale"], "potential_scenes": ["a", "b", "c"],
        "reveals": [sec(f"s{i}", f"Vale fact {i} is true.") for i in range(7)] + [{"reveal_id": w1, "from_arc": True}],
        "stakes": {"success": "x", "failure": "y"}}
r = db.db_frame_scenario(arc2, "Mill", "the wheel stops", "Who owns the vale?", kit2, "build")
check("scenario_id" in r and r.get("secret_count") == 8, "scenario(frame) pulls an arc secret in as one of 8", r)
sid2: str = r["scenario_id"]
p2 = {s["reveal_id"]: s for s in db.db_get_scenario_prep(sid2)["reveals"]}
lf2 = {s["reveal_id"] for s in db.db_get_arc_prep(arc2)["long_fuse_reveals"]}
check(w1 in p2 and w1 not in lf2 and w2 in lf2, "pull MOVES it (off the arc, into the scenario)", (list(p2), lf2))
check(p2[w1].get("source_actor_id") == boss and len(p2[w1].get("clues_found", [])) == 1,
      "pulled secret keeps actor provenance and its caught clue", p2[w1])
r = db.db_upsert_scenario_prep(sid2, {"reveals": [{"reveal_id": w1, "truth": "Varrow leased the mill."}]})
check(r.get("rejected") and "offscreen actor" in str(r), "pulled actor secret still can't be reworded", r)
r = db.db_frame_scenario(arc2, "X", "x", "x?", {**kit2, "reveals": [{"reveal_id": "nope", "from_arc": True}]}, "build")
check(r.get("rejected") and "no long-fuse secret" in str(r), "pulling an unknown id refused (nothing written)", r)
# mid-scenario: a new actor secret goes to the arc, stamped, and shows in full in the review
with db.get_conn() as conn:
    placed, errs, _w = db._append_actor_secrets(conn, camp2, boss, [{"truth": "Varrow hired river toughs.",
                                                                       "discovery_paths": ["a", "b"]}])
w3 = placed[0]["reveal_id"]
check(placed[0]["where"] == "arc" and w3 not in {s["reveal_id"] for s in db.db_get_scenario_prep(sid2)["reveals"]},
      "mid-scenario actor secret goes to the arc, not the scenario", placed)
loc2 = db.db_upsert_location({"campaign_id": camp2, "name": "The Mill", "scale": "site"})
sc3 = frame(sid2, loc2.get("location_id"), "Does the miller talk?", boss)
rv2 = db.db_resolve_scene(sc3["scene_id"], None, "He talks.", question_status="open: still unclear").get("secrets_review", {})
check([e["reveal_id"] for e in rv2.get("new_from_actors", [])] == [w3] and "from_arc" in rv2.get("new_from_actors_note", ""),
      "review lists actor secrets written during THIS scenario in full, with the pull note", rv2)
check(str(rv2.get("arc_long_fuse", "")).startswith("1 other"), "the older waiting one is just counted", rv2.get("arc_long_fuse"))
r = db.db_upsert_scenario_prep(sid2, {"reveals": [{"reveal_id": w3, "from_arc": True}]})
p2 = {s["reveal_id"]: s for s in db.db_get_scenario_prep(sid2)["reveals"]}
check(not r.get("rejected") and w3 in p2 and "during_scenario" not in p2[w3] and len(p2) == 9
      and f"pulled {w3} from the arc" in r.get("secret_changes", []), "mid-scenario pull via upsert works", r.get("errors"))
# >12 unrevealed warns
r = db.db_upsert_scenario_prep(sid2, {"reveals": [sec(f"x{i}", f"Extra fact {i}.") for i in range(4)]})
check(not r.get("rejected") and any("8-10" in w for w in r.get("warnings", [])), ">12 unrevealed warns (not refused)", r.get("warnings"))
# promotion keeps clues + provenance
db.db_upsert_scenario_prep(sid2, {"reveals": [{"reveal_id": f"x{i}", "drop": True} for i in range(4)]})

p2 = {s["reveal_id"]: s for s in db.db_get_scenario_prep(sid2)["reveals"]}
retro = {"threads": [], "stakes_outcome": "the mill stays contested",
         "secrets": [{"reveal_id": rid, "disposition": "promoted_to_arc" if rid == w1 else "dropped"} for rid in p2]}
r = db.db_resolve_scenario(sid2, "completed", "The wheel turned again.", retro, arc_question_status="open: the vale")
check(not r.get("rejected"), "scenario closes with the pulled secret promoted back", r.get("errors"))
promo = [s for s in db.db_get_arc_prep(arc2)["long_fuse_reveals"] if str(s["reveal_id"]).endswith(":" + w1)]
check(promo and promo[0].get("source_actor_id") == boss and len(promo[0].get("clues_found", [])) == 1,
      "promotion keeps actor provenance and caught clues", promo)

print(f"\n{'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAILED'}")
sys.exit(1 if FAILS else 0)
