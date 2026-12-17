# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drop 5: proposals + propose/commit/withdraw + Session Zero exemption + actor retirement gate
(plan 1.8, 1.9, D6, D13 lethality_change).

FACET_DB_PATH is set to a temp file BEFORE importing db, so nothing here can touch data/*.db.
Run: .venv/bin/python tests/test_proposals_drop5.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_drop5_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import db  # noqa: E402

db._roll_scene_type = lambda: (1, "dramatic")
failures = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


def q(sql, *a):
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute(sql, a)]


def new_turn(camp):
    db.db_begin_turn(camp)


def truths(camp):
    return {r["title"]: r for r in q("SELECT * FROM core_truths WHERE campaign_id = ?", camp)}


SHEET = {"concept": "Salvage Pilot", "skills": ["Engine Whisperer", "Quick Hands"], "gear": ["Battered Skiff", "Cutting Torch"],
         "frailty": "Can't Say No to a Bet", "goal": "Buy back my ship", "motive": "My father's name"}

# =================================================================================================
# Session Zero: direct writes allowed, then closed
# =================================================================================================
r = db.db_create_campaign("Bad", "x", lethality="deadly")
check("campaign(create) rejects bad lethality", r.get("rejected"), r)
r = db.db_create_campaign("Drop5", "noir", "2027-01-01T08:00:00")
camp = r["campaign_id"]
check("campaign(create): default lethality declared + session zero note", r.get("lethality") == "declared"
      and "open" in r.get("session_zero", ""), r)
r = db.db_upsert_core_truth(camp, "No Night", "The sun never sets in the Vale.", ["night fell"])
check("SZ: direct core truth create", r.get("created"), r)
t_night = r["truth_id"]
t_tmp = db.db_upsert_core_truth(camp, "Temp Rule", "Delete me.")["truth_id"]
check("SZ: direct remove", db.db_remove_core_truth(t_tmp).get("removed") == t_tmp)
check("SZ: GM HUD flags session_zero_open", db.db_get_hud_state(camp).get("session_zero_open") is True)
r = db.db_complete_session_zero(camp, lethality="lethal")
check("campaign(complete_session_zero) rejects bad lethality", r.get("rejected"), r)
r = db.db_complete_session_zero(camp, lethality="gritty")
check("campaign(complete_session_zero) stamps + sets lethality", r.get("session_zero_done_at") and r.get("lethality") == "gritty", r)
check("campaign(complete_session_zero) warns: no PC yet", any("no PC" in w for w in r.get("warnings", [])), r)
check("campaign(complete_session_zero) twice rejected", db.db_complete_session_zero(camp).get("rejected"))
check("HUD: session_zero_open gone", "session_zero_open" not in db.db_get_hud_state(camp))

r = db.db_upsert_core_truth(camp, "Two Moons", "There are two moons.")
check("after SZ: direct create refused", r.get("rejected") and "change(propose)" in str(r), r)
r = db.db_upsert_core_truth(camp, truth_id=t_night, rule="The sun never sets, anywhere.")
check("after SZ: direct edit refused", r.get("rejected"), r)
r = db.db_upsert_core_truth(camp, truth_id=t_night, add_wrong_example="the stars came out")
check("after SZ: add_wrong_example alone still allowed", not r.get("rejected") and
      "the stars came out" in r["truth"].get("wrong", []), r)
r = db.db_remove_core_truth(t_night)
check("after SZ: direct remove refused", r.get("rejected"), r)

# =================================================================================================
# propose validation
# =================================================================================================
P = db.db_propose_change
check("bad kind", P(camp, "truth_add", {"title": "x"}, "why").get("rejected"))
check("rationale required", P(camp, "core_truth_add", {"title": "Two Moons", "rule": "x"}, "").get("rejected"))
check("add needs rule", P(camp, "core_truth_add", {"title": "Two Moons"}, "why").get("rejected"))
check("add dup title", "already titled" in str(P(camp, "core_truth_add", {"title": "no night", "rule": "x"}, "why")))
check("edit needs a field", P(camp, "core_truth_edit", {}, "why", target_id=t_night).get("rejected"))
check("edit unknown target", P(camp, "core_truth_edit", {"rule": "x"}, "why", target_id="truth_nope").get("rejected"))
check("remove needs target_id", P(camp, "core_truth_remove", {}, "why").get("rejected"))
check("lethality takes no target", P(camp, "lethality_change", {"lethality": "off"}, "why", target_id="x").get("rejected"))
check("lethality same as current", "already gritty" in str(P(camp, "lethality_change", {"lethality": "gritty"}, "why")))
check("displaces_id only on add", P(camp, "core_truth_remove", {}, "why", target_id=t_night,
                                    displaces_id=t_night).get("rejected"))

# =================================================================================================
# add -> same-turn refused -> later turn commits
# =================================================================================================
new_turn(camp)
r = P(camp, "core_truth_add", {"title": "Two Moons", "rule": "Two moons rule the tides.", "wrong_examples": ["the moon"]},
      "you established a second moon last scene")
pid = r.get("proposal_id")
check("proposal created", pid and r["status"] == "pending" and "Two Moons" in r["summary"] and "LATER" in r["next"], r)
check("duplicate pending refused", "already covers" in str(P(camp, "core_truth_add", {"title": "two moons", "rule": "y"}, "w")))
alerts = db.db_get_hud_state(camp)["gm_alerts"]
check("GM HUD alerts the pending proposal", any(pid in a and "PROPOSAL" in a for a in alerts), alerts)
r = db.db_commit_change(pid)
check("same-turn commit refused", r.get("rejected") and "same turn" in str(r), r)
check("nothing written on refusal", "Two Moons" not in truths(camp))
new_turn(camp)
r = db.db_commit_change(pid)
check("later-turn commit applies", r.get("status") == "committed" and "Two Moons" in truths(camp), r)
check("proposal row committed", q("SELECT status, resolved_at FROM proposals WHERE proposal_id = ?", pid)[0]["status"] == "committed")
check("commit twice refused", db.db_commit_change(pid).get("rejected"))
check("HUD alert cleared", not any(pid in a for a in db.db_get_hud_state(camp)["gm_alerts"]))

# edit + remove
t_moons = truths(camp)["Two Moons"]["truth_id"]
pe = P(camp, "core_truth_edit", {"rule": "Two moons; the red one rises only in war."}, "sharpened in play",
       target_id=t_moons)["proposal_id"]
pr = P(camp, "core_truth_remove", {}, "the player retconned it", target_id=t_night)["proposal_id"]
new_turn(camp)
check("edit commit", db.db_commit_change(pe).get("status") == "committed" and
      truths(camp)["Two Moons"]["rule"].startswith("Two moons; the red"))
check("remove commit", db.db_commit_change(pr).get("status") == "committed" and "No Night" not in truths(camp))

# commit re-validates: the campaign moved on since the proposal
pa = P(camp, "core_truth_edit", {"title": "Tides"}, "rename", target_id=t_moons)["proposal_id"]
pb = P(camp, "core_truth_add", {"title": "Tides", "rule": "The tides obey no moon."}, "new rule")
check("second proposal on a different thing allowed", pb.get("proposal_id"), pb)
new_turn(camp)
db.db_commit_change(pb["proposal_id"])
r = db.db_commit_change(pa)
check("stale proposal refused at commit", r.get("rejected") and "already titled" in str(r) and "withdraw" in r.get("hint", ""), r)
check("stale proposal stays pending", q("SELECT status FROM proposals WHERE proposal_id = ?", pa)[0]["status"] == "pending")
r = db.db_withdraw_change(pa, "overtaken")
check("withdraw", r.get("status") == "withdrawn", r)
check("withdraw reason kept", "withdrawn: overtaken" in q("SELECT rationale FROM proposals WHERE proposal_id = ?", pa)[0]["rationale"])
check("withdraw twice refused", db.db_withdraw_change(pa).get("rejected"))
check("commit withdrawn refused", db.db_commit_change(pa).get("rejected"))

# lethality_change
pl = P(camp, "lethality_change", {"lethality": "declared"}, "the player wants less random death")["proposal_id"]
new_turn(camp)
r = db.db_commit_change(pl)
check("lethality_change commits", r.get("status") == "committed" and
      q("SELECT lethality FROM campaigns WHERE campaign_id = ?", camp)[0]["lethality"] == "declared", r)

# =================================================================================================
# the 12-truth cap: displaces_id
# =================================================================================================
cap = db.db_create_campaign("Cap", "x")["campaign_id"]
ids = [db.db_upsert_core_truth(cap, f"Rule {i}", f"Rule number {i} holds.")["truth_id"] for i in range(db.MAX_CORE_TRUTHS)]
db.db_complete_session_zero(cap)
r = P(cap, "core_truth_add", {"title": "Rule X", "rule": "One more."}, "why")
check("at cap without displaces_id refused, lists truths", r.get("rejected") and "displaces_id" in str(r) and ids[0] in str(r), r)
r = P(cap, "core_truth_add", {"title": "Rule X", "rule": "One more."}, "why", displaces_id="truth_nope")
check("bad displaces_id refused", r.get("rejected"), r)
r = P(cap, "core_truth_add", {"title": "Rule X", "rule": "One more."}, "why", displaces_id=ids[3])
check("displacing proposal summary names the evicted truth", "replaces 'Rule 3'" in r.get("summary", ""), r)
new_turn(cap)
r = db.db_commit_change(r["proposal_id"])
tc = truths(cap)
check("displace commit: new in, old out, still at cap", r.get("status") == "committed" and "Rule X" in tc and
      "Rule 3" not in tc and len(tc) == db.MAX_CORE_TRUTHS, (r, sorted(tc)))

# =================================================================================================
# create_arc closes Session Zero
# =================================================================================================
c3 = db.db_create_campaign("Arc closes", "x")["campaign_id"]
r = db.db_create_arc(c3, "Arc", "q?", 8, "revenge")
check("first arc(create) closes Session Zero", "session_zero_closed" in r, r)
check("...and the gate is live", db.db_upsert_core_truth(c3, "Late", "Too late.").get("rejected"))
r = db.db_create_arc(c3, "Arc 2", "q?", 8, "revenge")
check("second arc doesn't re-announce", "session_zero_closed" not in r, r)

# =================================================================================================
# actor retirement gate
# =================================================================================================
c4 = db.db_create_campaign("Actors", "x")["campaign_id"]
pc = db.db_upsert_character({"campaign_id": c4, "name": "Rook", "entity_type": "pc", "sheet": SHEET})["character_id"]
guild = db.db_upsert_character({"campaign_id": c4, "name": "Iron Ledger", "entity_type": "faction"})["character_id"]
db.db_upsert_world_actor(c4, {"character_id": guild, "agenda": "Own the docks"})
npc = db.db_upsert_character({"campaign_id": c4, "name": "Plain Pete", "entity_type": "npc"})["character_id"]
r = db.db_upsert_world_actor(c4, {"character_id": guild, "state": "retired", "reason": "bought out"})
check("direct retire refused", r.get("rejected") and "change(propose, kind actor_retire" in str(r), r)
r = db.db_upsert_world_actor(c4, {"character_id": guild, "state": "dormant", "reason": "lying low"})
check("dormant needs no sign-off", r.get("state") == "dormant", r)
check("retire a non-roster NPC refused", "isn't on the World Actors roster" in str(
    P(c4, "actor_retire", {"reason": "x"}, "why", target_id=npc)))
check("retire needs reason", P(c4, "actor_retire", {}, "why", target_id=guild).get("rejected"))
r = P(c4, "actor_retire", {"reason": "bought out by the Crown"}, "the Crown deal closed", target_id="iron ledger")
check("retire proposal by name", r.get("proposal_id") and "retire Iron Ledger" in r["summary"], r)
check("retire proposal stored with resolved id", q("SELECT target_id FROM proposals WHERE proposal_id = ?",
                                                    r["proposal_id"])[0]["target_id"] == guild)
new_turn(c4)
cr = db.db_commit_change(r["proposal_id"])
wa = q("SELECT state, retired_reason FROM world_actors WHERE character_id = ?", guild)[0]
check("commit retires the actor", cr.get("status") == "committed" and wa == {"state": "retired",
                                                                           "retired_reason": "bought out by the Crown"}, (cr, wa))
check("agenda clock closed", all(x["status"] == "closed" for x in q("SELECT status FROM clocks WHERE scope='actor' AND target_id=?", guild)))
check("can't propose retiring a retired actor", "already retired" in str(P(c4, "actor_retire", {"reason": "x"}, "w",
                                                                           target_id=guild)))

# resolve_scenario paths: actor_updates retire + 'gone' on a roster actor
rival = db.db_upsert_character({"campaign_id": c4, "name": "Captain Voss", "entity_type": "npc"})["character_id"]
db.db_upsert_world_actor(c4, {"character_id": rival, "agenda": "Sink Rook"})
arc = db.db_create_arc(c4, "Arc", "Ship back?", 8, "revenge")["arc_id"]
KIT = {"pc_hooks": ["x"], "potential_scenes": [{"sketch": "a", "type": "action"}, {"sketch": "b", "type": "social"},
                                               {"sketch": "c", "type": "explore"}],
       "reveals": [{"reveal_id": f"r{i}", "truth": f"Fact number {i} is true.", "discovery_paths": ["p1", "p2"]} for i in range(6)],
       "key_locations": ["the dock"], "cast": [], "opposition": [{"name": "Captain Voss", "character_id": rival, "kind": "npc"}],
       "stakes": {"success": "ship", "failure": "no ship"}}
scn = db.db_frame_scenario(arc, "The Job", "A tip", "Steal it?", KIT, "heist")["scenario_id"]
with db.get_conn() as conn:
    e1 = db._validate_world_close(conn, scn, [{"character_id": rival, "update": "sunk", "state": "retired", "reason": "drowned"}], [])
    e2 = db._validate_world_close(conn, scn, [{"character_id": rival, "update": "sunk"}],
                                  [{"character_id": rival, "disposition": "gone"}])
    e3 = db._validate_world_close(conn, scn, [{"character_id": rival, "update": "sunk"}, {"character_id": guild,
                                  "update": "gone", "state": "retired", "reason": "bought out"}], [])
check("scenario-end actor_updates retire refused", any("sign-off" in e for e in e1), e1)
check("scenario-end 'gone' on a roster actor refused", any("roster actor" in e for e in e2), e2)
check("recording an already-committed retirement is fine", not e3, e3)

db.db_resolve_pc_death  # noqa: B018 (exists from Drop 4)
with db.get_conn() as conn:
    conn.execute("UPDATE campaigns SET status = 'ended' WHERE campaign_id = ?", (c4,))
check("ended campaign: propose refused", "ended" in str(P(c4, "lethality_change", {"lethality": "off"}, "why")))

# =================================================================================================
# server exposes the tools
# =================================================================================================
src = open(os.path.join(os.path.dirname(__file__), "..", "server.py")).read()
for act, impl in (("propose", "propose_change"), ("commit", "commit_change"), ("withdraw", "withdraw_change"),
                  ("complete_session_zero", "complete_session_zero")):
    check(f"server tool for {impl}", f"def {impl}(" in src and f"'{act}': ({impl}," in src)
check("campaign(create) takes lethality", "content_boundaries_json, lethality)" in src)

print(f"\n{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
