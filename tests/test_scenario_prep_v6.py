# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""v6 Lazy DM scenario-prep checks. Runs against a throwaway DB - never the live data/ files.

    FACET_DB_PATH is set to a temp file BEFORE importing db, so nothing here can touch data/*.db.
    Run:  .venv/bin/python tests/test_scenario_prep_v6.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_v6_test_")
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


def secrets(n, paths=2):
    return [{"truth": f"Fact number {i} is true.", "discovery_paths": [f"path {k}" for k in range(paths)]}
            for i in range(n)]


camp = db.db_create_campaign("V6 Test", "grim fantasy")["campaign_id"]
pc = db.db_upsert_character({"campaign_id": camp, "name": "Testy", "entity_type": "pc"})
villain = db.db_upsert_character({"campaign_id": camp, "name": "Ilsa", "entity_type": "npc",
                                  "sheet": {"concept": "Poisoner Abbess", "skills": ["Poisons"], "frailty": "Pious"},
                                  "hydration_status": "full_sheet"})
thin = db.db_upsert_character({"campaign_id": camp, "name": "Shade", "entity_type": "npc",
                               "hydration_status": "sketch"})
vid, tid = villain["character_id"], thin["character_id"]

# --- arcs ---
r = db.db_create_arc(camp, "Arc", "Can they?", 8)
check(r.get("rejected") and "archetype is required" in r["errors"][0], "arc(create) without archetype rejected", r)
r = db.db_create_arc(camp, "Arc", "Can they?", 8, "Build")
check(r.get("archetype") == "rise", "arc archetype alias 'Build' -> rise", r)
arc = r["arc_id"]

# --- frame_scenario: build, no antagonist needed ---
r = db.db_frame_scenario(arc, "S1", "start", "q?", {})
check(r.get("rejected") and "archetype is required" in r["errors"][0], "scenario(frame) without archetype rejected", r)
r = db.db_frame_scenario(arc, "S1", "start", "q?", {}, "spaceship")
check(r.get("rejected") and "unknown archetype" in r["errors"][0], "unknown archetype rejected", r)

kit = {
    "pc_hooks": ["Trouble: Hunted By The Order"],
    "potential_scenes": ["Haggle for timber", {"sketch": "Storm hits the site", "type": "challenge"}, "Raise the roof"],
    "secrets": secrets(6) + ["The quarry floods every spring."],
    "cast": [{"character_id": vid, "name": "Ilsa", "role": "foreman"}],
    "opposition": [{"name": "Spring floods", "kind": "environment"}, "Skeptical elders"],
    "stakes": {"success": "Aspect: A Roof Over Every Head", "failure": "Lose a season"},
}
r = db.db_frame_scenario(arc, "Build the Hall", "Timber arrives wet", "Will the hall stand?", kit, "build/establish")
check("scenario_id" in r and r["archetype"] == "build", "build scenario frames with no antagonist", r)
s1 = r.get("scenario_id")
check(r.get("secret_count") == 7, "bare-string secret accepted into list", r)
check(any("bare text" in w for w in r.get("warnings", [])), "bare-text opposition warned", r.get("warnings"))
prep = db.db_get_scenario_prep(s1)
ids = [s["reveal_id"] for s in prep["reveals"]]
check(len(set(ids)) == 7 and all(s.get("truth") for s in prep["reveals"]), "reveal_ids auto-assigned + truth set", ids)
check([p["id"] for p in prep["potential_scenes"]] == ["p1", "p2", "p3"], "potential scenes normalized", prep["potential_scenes"])
check(prep["stakes"]["success"].startswith("Aspect"), "stakes stored as dict")

# --- question-shaped truths warn ---
r = db.db_upsert_scenario_prep(s1, {"reveals": prep["reveals"] + [
    {"truth": "The employer's identity or a lead toward it", "discovery_paths": ["a", "b"]}]})
check(not r.get("rejected") and any("hedges" in w for w in r["warnings"]), "hedged truth -> warning", r.get("warnings"))
r = db.db_upsert_scenario_prep(s1, {"reveals": [{"reveal_id": "x"}]})
check(r.get("rejected") and "no 'truth'" in r["errors"][0], "secret with no truth rejected", r)
check(len(db.db_get_scenario_prep(s1)["reveals"]) == 8, "rejected upsert wrote nothing")

# --- merge-by-key: touching one field leaves siblings ---
before = db.db_get_scenario_prep(s1)
db.db_upsert_scenario_prep(s1, {"pc_hooks_json": ["Aspect: Too Proud To Ask"]})
after = db.db_get_scenario_prep(s1)
check(after["pc_hooks"] == ["Aspect: Too Proud To Ask"], "*_json synonym key accepted")
check(all(before[k] == after[k] for k in ("reveals", "cast", "opposition", "stakes", "potential_scenes")),
      "single-field upsert left siblings intact")

# --- cast with bad id rejected; placeholder warned ---
r = db.db_upsert_scenario_prep(s1, {"cast": [{"character_id": "char_nope", "name": "Ghost"}]})
check(r.get("rejected") and "does not exist" in r["errors"][0], "nonexistent cast id rejected", r)
r = db.db_upsert_scenario_prep(s1, {"cast": [{"character_id": vid}, "the still-hidden fourth party"]})
check(any("no character_id" in w for w in r["warnings"]), "placeholder cast warned", r.get("warnings"))

# --- mystery discipline ---
mkit = dict(kit, cast=[{"character_id": vid}, {"character_id": tid}])
r = db.db_frame_scenario(arc, "M", "start", "who?", mkit, "investigation")
check(r.get("rejected") and any("core:true" in e for e in r["errors"]), "mystery without core secret rejected", r)
core = {"truth": "Ilsa sent the clerk.", "core": True, "antagonist_id": tid, "discovery_paths": ["a", "b", "c"]}
r = db.db_frame_scenario(arc, "M", "start", "who?", dict(mkit, secrets=secrets(6) + [core]), "mystery")
check(r.get("rejected") and any("full_sheet" in e for e in r["errors"]), "sketch culprit rejected", r)
core["antagonist_id"] = vid
core["discovery_paths"] = ["a", "b"]
r = db.db_frame_scenario(arc, "M", "start", "who?", dict(mkit, secrets=secrets(6) + [core]), "mystery")
check(r.get("rejected") and any("Three Clue" in e for e in r["errors"]), "core with 2 paths rejected", r)
core["discovery_paths"] = ["a", "b", "c"]
core["truth"] = "Whether Ilsa or someone else sent the clerk"
r = db.db_frame_scenario(arc, "M", "start", "who?", dict(mkit, secrets=secrets(6) + [core]), "mystery")
check(r.get("rejected") and any("plain fact" in e for e in r["errors"]), "hedged core truth rejected", r)
core["truth"] = "Ilsa Corvain sent the clerk."
two_cutouts = [{"name": "Clerk", "kind": "intermediary"}, {"name": "Confirmer", "kind": "intermediary"}]
r = db.db_frame_scenario(arc, "M", "start", "who?", dict(mkit, secrets=secrets(6) + [core], opposition=two_cutouts), "mystery")
check(r.get("rejected") and any("cutout budget" in e for e in r["errors"]), "2 intermediaries rejected", r)
r = db.db_frame_scenario(arc, "M", "start", "who?", dict(mkit, secrets=secrets(6) + [core], opposition=two_cutouts[:1]), "mystery")
check("scenario_id" in r, "valid mystery frames", r)
check(any("atypical" in w for w in r.get("warnings", [])), "mystery under rise arc -> fit warning", r.get("warnings"))
m1 = r.get("scenario_id")
check([x["archetype"] for x in r["recent_archetypes"]][:1] == ["build"], "recent_archetypes returned", r.get("recent_archetypes"))
r = db.db_upsert_scenario_prep(m1, {"opposition": two_cutouts})
check(r.get("rejected"), "adding a 2nd cutout mid-scenario rejected")

# --- HUD convergence flag ---
db.db_advance_clock(3, scope="scenario", target_id=m1)
hud = db.db_get_hud_state(camp)
check(hud["active_scenario"]["archetype"] == "mystery" and hud["active_scenario"]["mystery"]["convergence_due"],
      "HUD: convergence_due at clock 3/6", hud["active_scenario"])
check(hud["active_arc"]["archetype"] == "rise", "HUD: arc archetype")
core_id = [s for s in db.db_get_scenario_prep(m1)["reveals"] if s.get("core")][0]["reveal_id"]
t = db.db_trigger_reveal(camp, "scenario", m1, core_id, "confessed")
check(t.get("truth") == "Ilsa Corvain sent the clerk.", "reveal(trigger) returns locked truth", t)
check(not db.db_get_hud_state(camp)["active_scenario"]["mystery"]["convergence_due"], "HUD: convergence cleared after reveal")

# --- resolve_scenario retrospective ---
r = db.db_resolve_scenario(m1, "completed", "sum")
check(r.get("rejected"), "v6 scenario close without retrospective rejected", r)
r = db.db_resolve_scenario(m1, "completed", "sum", {"threads": [], "secrets": [], "stakes_outcome": "won"})
check(r.get("rejected") and "missing unrevealed" in r["errors"][0], "uncovered unrevealed secrets rejected", r)
unrev = [s["reveal_id"] for s in db.db_get_scenario_prep(m1)["reveals"] if not s["is_revealed"]]
retro = {"threads": [{"item": "Ilsa's offer", "disposition": "carried_forward"},
                     {"item": "Clerk captured", "disposition": "resolved"}],
         "secrets": [{"reveal_id": unrev[0], "disposition": "promoted_to_arc"},
                     {"reveal_id": unrev[1], "disposition": "carried_forward"}]
                    + [{"reveal_id": x, "disposition": "dropped"} for x in unrev[2:]],
         "stakes_outcome": "Gained Ilsa as a wary contact"}
r = db.db_resolve_scenario(m1, "completed", "sum", retro)
check(r.get("retrospective_stored"), "resolve with full retrospective", r)
ap = db.db_get_arc_prep(arc)
check(any(isinstance(x, dict) and x.get("reveal_id") == f"{m1}:{unrev[0]}" for x in ap["long_fuse_reveals"]),
      "promoted secret landed in arc long_fuse_reveals", ap["long_fuse_reveals"])
check(sum("[carried" in h for h in ap["next_scenario_hooks"]) == 2, "carried thread+secret landed in hooks", ap["next_scenario_hooks"])
check(db.db_get_scenario_prep(m1)["retrospective"]["stakes_outcome"].startswith("Gained"), "retrospective readable")

# --- resolve_arc retrospective + carry-forward into next create_arc ---
r = db.db_resolve_arc(arc, "completed", "sum")
check(r.get("rejected"), "arc close without retrospective rejected")
r = db.db_resolve_arc(arc, "completed", "sum", {"threads": [], "long_fuse_reveals": []})
check(r.get("rejected") and "missing" in r["errors"][0], "uncovered arc long-fuse reveal rejected", r)
r = db.db_resolve_arc(arc, "completed", "sum", {
    "threads": [{"item": "Ilsa's offer", "disposition": "carried_forward"}],
    "long_fuse_reveals": [{"reveal_id": f"{m1}:{unrev[0]}", "disposition": "carried_forward"}]})
check(not r.get("rejected"), "arc resolves with retrospective", r)
rc = db.db_get_recap_context(camp)
check(rc["last_arc_retrospective"] and rc["active_arc"] is None, "recap shows last arc retrospective when no active arc")
check(len(rc["recent_scenario_archetypes"]) >= 2, "recap shows recent archetypes")
r = db.db_create_arc(camp, "Arc 2", "Next?", 8, "intrigue")
check(len(r["carry_forward_from_previous_arc"]) == 2, "arc(create) hands back carried items", r)

# --- legacy scenario (archetype NULL) stays lenient ---
arc2 = r["arc_id"]
with db.get_conn() as conn:
    conn.execute("""INSERT INTO scenarios (scenario_id, arc_id, title, inciting_incident, dramatic_question, reveals_json)
                    VALUES ('scen_legacy', ?, 'Old', 'x', 'y', ?)""",
                 (arc2, '[{"reveal_id":"r1","text":"Who it is or a lead","revealed":false}]'))
r = db.db_upsert_scenario_prep("scen_legacy", {"plot_threads": ["thread"]})
check(not r.get("rejected") and "legacy" in r["warnings"][0], "legacy upsert unvalidated + noted", r)
with db.get_conn() as conn:
    raw = conn.execute("SELECT reveals_json FROM scenarios WHERE scenario_id='scen_legacy'").fetchone()[0]
check(raw == '[{"reveal_id":"r1","text":"Who it is or a lead","revealed":false}]', "legacy untouched fields byte-identical", raw)
r = db.db_resolve_scenario("scen_legacy", "completed", "sum")
check(not r.get("rejected") and r["warnings"], "legacy close without retrospective allowed (warned)", r)

print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nALL PASS")
sys.exit(1 if FAILS else 0)
