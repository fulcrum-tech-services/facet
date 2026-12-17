# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drop 2: one generic clocks table replaces arcs/scenarios.progress_clock_* and
world_actors.clock_* (plan 3.1, D3). Tools: clock(create) / clock(advance) / clock(list) / clock(close).

FACET_DB_PATH is set to a temp file BEFORE importing db, so nothing here can touch data/*.db.
Run: .venv/bin/python tests/test_clocks_drop2.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_drop2_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import db  # noqa: E402


def retire_via_proposal(camp, cid, reason):
    """Drop 5: roster retirement = propose -> new player turn -> commit."""
    p = db.db_propose_change(camp, "actor_retire", {"reason": reason}, "it happened in play", target_id=cid)
    assert p.get("proposal_id"), p
    db.db_begin_turn(camp)   # a new player turn begins
    c = db.db_commit_change(p["proposal_id"])
    return c.get("applied", c)

# Drop 4: the Scene Type die can roll meanwhile (frame_scene then needs focus_actor_id); pin it for suites
# that aren't testing it.
db._roll_scene_type = lambda: (1, "dramatic")

failures = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


def cols(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def clocks(**where):
    q = "SELECT * FROM clocks WHERE " + " AND ".join(f"{k} = ?" for k in where) if where else "SELECT * FROM clocks"
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute(q, tuple(where.values()))]


# --- old column pairs are gone ------------------------------------------------
with db.get_conn() as conn:
    check("arcs has no progress_clock_* columns", not {"progress_clock_current", "progress_clock_max"} & cols(conn, "arcs"))
    check("scenarios has no progress_clock_* columns",
          not {"progress_clock_current", "progress_clock_max"} & cols(conn, "scenarios"))
    check("world_actors has no clock_* columns", not {"clock_current", "clock_max"} & cols(conn, "world_actors"))
    check("schema version bumped for the column drop", conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION >= 2)

# --- campaign scaffold --------------------------------------------------------
camp = db.db_create_campaign("Clock Test", "neutral", "2027-01-01T08:00:00")["campaign_id"]
arc = db.db_create_arc(camp, "The Arc", "Will the town survive?", 8, "survival")
check("arc(create) returns its clock", (arc.get("clock") or {}).get("max") == 8, arc)
arc = arc["arc_id"]
ac = clocks(scope="arc", target_id=arc)
check("arc progress clock row created", len(ac) == 1 and ac[0]["kind"] == "progress" and ac[0]["current"] == 0
      and ac[0]["max"] == 8 and ac[0]["label"] == "Will the town survive?", ac)
bad = db.db_create_arc(camp, "Bad", "q?", 0, "survival")
check("arc(create) rejects clock max 0", bad.get("rejected"), bad)

kit = {"pc_hooks": ["x"], "potential_scenes": [{"sketch": "a", "type": "action"}, {"sketch": "b", "type": "social"},
                                               {"sketch": "c", "type": "explore"}],
       "reveals": [{"reveal_id": f"r{i}", "truth": f"Fact number {i} is true.", "discovery_paths": ["p1", "p2"]}
                   for i in range(6)],
       "key_locations": ["the mill"], "cast": [], "opposition": [{"name": "Flood", "kind": "hazard"}],
       "stakes": {"success": "town saved", "failure": "town drowns"}}
sc = db.db_frame_scenario(arc, "High Water", "The levee cracks", "Can the levee hold?", kit, "survival")
check("scenario(frame) ok", sc.get("scenario_id") and not sc.get("rejected"), sc)
scn = sc["scenario_id"]
sclk = clocks(scope="scenario", target_id=scn)
check("scenario progress clock row created (6)", len(sclk) == 1 and sclk[0]["max"] == 6 and sclk[0]["kind"] == "progress", sclk)

# --- advance_clock: by scope+target shorthand and by id -------------------------
r = db.db_advance_clock(delta=2, reason="sandbags", scope="scenario", target_id=scn)
check("advance by scope/target", r.get("current") == 2 and r.get("max") == 6 and not r.get("clock_full"), r)
r = db.db_advance_clock(delta=99, reason="overflow", clock_id=sclk[0]["clock_id"])
check("advance clamps at max, flags full, status completed",
      r.get("current") == 6 and r.get("clock_full") and r.get("status") == "completed", r)
r = db.db_advance_clock(delta=-1, reason="setback", clock_id=sclk[0]["clock_id"])
check("stepping back below max reopens", r.get("current") == 5 and r.get("status") == "open" and not r.get("clock_full"), r)
r = db.db_advance_clock(delta=-99, clock_id=sclk[0]["clock_id"])
check("clamps at 0", r.get("current") == 0, r)
r = db.db_advance_clock(delta=1, scope="location", target_id="nowhere")
check("shorthand only for arc/scenario/actor", r.get("error") or r.get("rejected"), r)
r = db.db_advance_clock(delta=1, clock_id="clock_missing")
check("unknown clock_id rejected", r.get("error") or r.get("rejected"), r)

# --- create_clock: doom/custom/resolve --------------------------------------------
d = db.db_create_clock(camp, "scenario", scn, "doom", "The river crests", 4)
check("doom clock created", d.get("clock_id") and d.get("current") == 0 and d.get("direction") == "fill", d)
doom = d["clock_id"]
dup = db.db_create_clock(camp, "scenario", scn, "progress", "second progress", 6)
check("second progress clock on same scenario rejected", dup.get("rejected"), dup)
r = db.db_create_clock(camp, "scenario", "scn_missing", "doom", "x", 4)
check("missing target rejected", r.get("rejected"), r)
r = db.db_create_clock(camp, "scenario", scn, "doom", "x", 0)
check("max 0 rejected", r.get("rejected"), r)
r = db.db_create_clock(camp, "scenario", scn, "weird", "x", 4)
check("bad kind rejected", r.get("rejected"), r)
# (a PC gets its own Resolve clock automatically since Drop 3 and the HUD shows it on the PC entry; use an NPC here)
pc = db.db_upsert_character({"campaign_id": camp, "name": "Rival", "concept": "Hero"})["character_id"]
rs = db.db_create_clock(camp, "character", pc, "resolve", "Resolve", 6)
check("resolve clock defaults to drain, starts full", rs.get("direction") == "drain" and rs.get("current") == 6, rs)
r = db.db_advance_clock(delta=-6, clock_id=rs["clock_id"])
check("drain clock at 0 flags clock_empty", r.get("current") == 0 and r.get("clock_empty") and r.get("status") == "completed", r)

lst = db.db_list_clocks(camp)
labels = {c["label"] for c in lst.get("clocks", [])}
check("clock(list) shows open clocks campaign-wide", {"Will the town survive?", "Can the levee hold?", "The river crests"} <= labels, labels)
lst = db.db_list_clocks(camp, scope="scenario", target_id=scn)
check("clock(list) filters by target", {c["kind"] for c in lst["clocks"]} == {"progress", "doom"}, lst)

r = db.db_close_clock(doom, "the river fell back")
check("clock(close)", r.get("status") == "closed", r)
r = db.db_advance_clock(delta=1, clock_id=doom)
check("closed clock can't advance", r.get("rejected") or r.get("error"), r)
check("closed hidden from default list", doom not in {c["clock_id"] for c in db.db_list_clocks(camp)["clocks"]})
check("closed shown with include_closed", doom in {c["clock_id"] for c in db.db_list_clocks(camp, include_closed=True)["clocks"]})

# --- HUD + gm alerts read the clocks table ------------------------------------------
db.db_advance_clock(delta=6, scope="scenario", target_id=scn)
hud = db.db_get_hud_state(camp)
check("HUD active_scenario.clock", (hud["active_scenario"] or {}).get("clock", {}).get("current") == 6, hud.get("active_scenario"))
check("HUD active_arc.clock", (hud["active_arc"] or {}).get("clock", {}).get("max") == 8, hud.get("active_arc"))
check("gm alert: scenario clock full", any("Scenario clock full (6/6)" in a for a in hud["gm_alerts"]), hud["gm_alerts"])
db.db_create_clock(camp, "scenario", scn, "doom", "Cholera spreads", 6)
hud = db.db_get_hud_state(camp)
check("HUD open_clocks lists other open clocks (not the two progress clocks, not actor agendas)",
      sorted(c["label"] for c in hud.get("open_clocks", [])) == ["Cholera spreads", "Resolve"], hud.get("open_clocks"))

# --- resolve_scene checkpoint uses the scenario clock ------------------------------
loc = db.db_upsert_location({"campaign_id": camp, "name": "Levee", "scale_tier": "site"})["location_id"]
s1 = db.db_frame_scene(scn, loc, "Hold the line?", [], None, elapsed_hours=0)
r = db.db_resolve_scene(s1["scene_id"], "2027-01-01T12:00:00", "held", None, "none", "open: still rising")
check("resolve_scene sees full scenario clock with open question",
      "clock" in str(r.get("next_step", "")).lower() or "clock" in str(r.get("warnings", "")).lower(), r.get("next_step"))

# --- resolve_scenario closes the scenario's clocks; arc checkpoint uses arc clock ----
db.db_advance_clock(delta=8, scope="arc", target_id=arc)
r = db.db_resolve_scenario(scn, "completed", "the levee held",
                           {"threads": [], "secrets": [{"reveal_id": f"r{i}", "disposition": "dropped"} for i in range(6)],
                            "stakes_outcome": "town saved"}, "open: the town still starves")
check("scenario(resolve) ok", not r.get("rejected"), r)
check("scenario(resolve) arc checkpoint sees full arc clock", "arc clock" in str(r).lower() or "8/8" in str(r), r.get("next_step"))
open_sc = [c for c in clocks(scope="scenario", target_id=scn) if c["status"] != "closed"]
check("scenario-scoped clocks closed on resolve", open_sc == [], open_sc)
r = db.db_resolve_arc(arc, "completed", "survived", {"threads": [], "long_fuse_reveals": []})
check("arc(resolve) ok", not r.get("rejected"), r)
check("arc clocks closed on resolve", all(c["status"] == "closed" for c in clocks(scope="arc", target_id=arc)))

# --- world actors: agenda clock lives in clocks -----------------------------------
org = db.db_upsert_character({"campaign_id": camp, "name": "Ferry Guild", "entity_type": "organization",
                              "hydration_status": "sketch", "concept": "Owns the river"})["character_id"]
w = db.db_upsert_world_actor(camp, {"character_id": org, "agenda": "Own every crossing", "clock_max": 5})
check("actor reply carries agenda clock", w.get("clock_current") == 0 and w.get("clock_max") == 5 and w.get("agenda_clock_id"), w)
ag = clocks(scope="actor", target_id=org)
check("agenda clock row", len(ag) == 1 and ag[0]["kind"] == "agenda" and ag[0]["label"] == "Own every crossing", ag)
w = db.db_upsert_world_actor(camp, {"character_id": org, "clock_current": 3, "agenda": "Own the whole river"})
ag = clocks(scope="actor", target_id=org)
check("upsert clock_current + agenda relabels the same clock", len(ag) == 1 and ag[0]["current"] == 3
      and ag[0]["label"] == "Own the whole river", ag)
r = db.db_record_actor_action(camp, org, "Bought the north ferry", None, 9)
check("world_actor(record_action) clamps agenda clock + clock_full", r.get("clock_current") == 5 and r.get("clock_full"), r)
r = db.db_advance_clock(delta=-2, scope="actor", target_id=org)
check("clock(advance) shorthand works for actors", r.get("current") == 3 and r.get("kind") == "agenda", r)
r = db.db_upsert_world_actor(camp, {"character_id": org, "state": "retired", "reason": "bought out"})
check("direct retire refused (Drop 5 gate)", r.get("rejected") and "change(propose, kind actor_retire" in str(r), r)
r = retire_via_proposal(camp, org, "bought out")
check("retire ok", not r.get("rejected"), r)
check("retiring closes the actor's clocks", all(c["status"] == "closed" for c in clocks(scope="actor", target_id=org)))

print()
print(f"{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
