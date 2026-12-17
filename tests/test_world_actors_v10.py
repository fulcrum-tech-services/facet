# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""v10 World Actors. Runs against a throwaway DB - never the live data/ files.
Run:  .venv/bin/python tests/test_world_actors_v10.py
"""
import os
import random
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_v10_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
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

assert db.DB_PATH.startswith(TMP), db.DB_PATH
FAILS = []


def check(cond, label, detail=None):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        FAILS.append(label)
        if detail is not None:
            print("     ", detail)


random.seed(10)
camp = db.db_create_campaign("V10 Neutral", "neutral test genre", "Day 1, morning")["campaign_id"]

# ================= Phase 1: ask_oracle =================
TIERS = ["yes_and", "yes", "yes_but", "no_but", "no", "no_and"]
for lk, row in db.ORACLE_CURVE.items():
    check(sum(row) == 100, f"curve row '{lk}' sums to 100", row)
check(list(db.ORACLE_CURVE) == ["very unlikely", "unlikely", "50/50", "likely", "very likely"], "curve ladder order")
check(db.ORACLE_CURVE["50/50"] == [8, 25, 17, 17, 25, 8], "50/50 row matches spec section 4")

N = 20000
for lk, row in db.ORACLE_CURVE.items():
    counts = {t: 0 for t in TIERS}
    for _ in range(N):
        counts[db._oracle_draw(lk)] += 1
    worst = max(abs(counts[t] * 100 / N - row[i]) for i, t in enumerate(TIERS))
    check(worst < 1.5, f"draws for '{lk}' follow the curve (worst tier off {worst:.2f} pts)")

r = db.db_ask_oracle(camp, "Is the gate guarded?", "likely")
check(r.get("answer") in TIERS and r.get("likelihood") == "likely" and r.get("question") == "Is the gate guarded?",
      "ask_oracle returns question, likelihood, graded answer", r)
check(r.get("yes") == (r["answer"] in ("yes_and", "yes", "yes_but")), "ask_oracle yes flag matches answer", r)
check(bool(r.get("meaning")), "ask_oracle explains the answer tier", r)

for alias, canon in (("50-50", "50/50"), ("even", "50/50"), ("Very_Likely", "very likely"),
                     ("UNLIKELY", "unlikely"), ("very-unlikely", "very unlikely")):
    r = db.db_ask_oracle(camp, "alias?", alias)
    check(r.get("likelihood") == canon, f"likelihood alias '{alias}' -> '{canon}'", r)

r = db.db_ask_oracle(camp, "bad?", "probably")
check(r.get("rejected") and r.get("nothing_written"), "unknown likelihood rejected", r)
r = db.db_ask_oracle(camp, "", "likely")
check(r.get("rejected"), "empty question rejected", r)
r = db.db_ask_oracle("camp_nope", "x?", "likely")
check(r.get("rejected") or r.get("error"), "unknown campaign rejected", r)

with db.get_conn() as conn:
    n = conn.execute("SELECT COUNT(*) AS n FROM oracle_log WHERE campaign_id = ?", (camp,)).fetchone()["n"]
    last = dict(conn.execute("SELECT * FROM oracle_log WHERE campaign_id = ? ORDER BY rowid DESC LIMIT 1",
                             (camp,)).fetchone())
check(n == 6, f"valid explicit asks logged (6), rejected ones not ({n})")
check(last["question"] == "alias?" and last["likelihood"] == "very unlikely" and last["answer"] in TIERS,
      "log row has question/likelihood/answer", last)

# ================= Phase 2: schema, world clock, roster =================


def cols(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


NEW_TABLES = ["world_actors", "actor_events", "pokes", "actor_relations", "assignments",
              "standing_deliveries", "vacuums", "oracle_log"]
NEW_COLS = {"campaigns": {"world_clock_hours", "actor_settings_json"},
            "scenes": {"elapsed_hours", "world_clock_at", "incoming"}}
with db.get_conn() as conn:
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    check(all(x in have for x in NEW_TABLES), "fresh DB has every v10 table", sorted(set(NEW_TABLES) - have))
    check(all(c <= cols(conn, tb) for tb, c in NEW_COLS.items()), "fresh DB has every v10 column")

# --- campaign scaffold (neutral genre) ---
U = db.db_upsert_character
pc = U({"campaign_id": camp, "name": "Walker", "entity_type": "pc"})["character_id"]
reg = db.db_upsert_location({"campaign_id": camp, "name": "The Vale", "scale_tier": "region"})["location_id"]
town = db.db_upsert_location({"campaign_id": camp, "name": "Alder", "scale_tier": "settlement", "parent_location_id": reg})["location_id"]
hall = db.db_upsert_location({"campaign_id": camp, "name": "Alder Hall", "scale_tier": "site", "parent_location_id": town})["location_id"]
wilds = db.db_upsert_location({"campaign_id": camp, "name": "Far Wilds", "scale_tier": "region"})["location_id"]
arc = db.db_create_arc(camp, "Arc", "Will the vale hold?", 6, "rise")["arc_id"]
boss = U({"campaign_id": camp, "name": "Varrow", "entity_type": "npc", "hydration_status": "sketch"})["character_id"]
kit = {"pc_hooks": ["x"], "potential_scenes": ["a", "b", "c"],
       "secrets": [{"truth": f"Fact {i}.", "discovery_paths": ["p", "q"]} for i in range(6)],
       "cast": [], "opposition": [{"name": "Varrow", "kind": "antagonist", "character_id": boss}],
       "stakes": {"success": "s", "failure": "f"}}
scn = db.db_frame_scenario(arc, "S1", "start", "Can Walker unmask Varrow?", kit, "build")["scenario_id"]


def clock():
    with db.get_conn() as conn:
        return conn.execute("SELECT world_clock_hours FROM campaigns WHERE campaign_id = ?", (camp,)).fetchone()[0]


def close_scene(sid, **kw):
    return db.db_resolve_scene(sid, "later", "done", bookkeeping="none", question_status="open: still", **kw)


check(clock() == 0, "world clock starts at 0")
s1 = db.db_frame_scene(scn, town, "Arrive?", [], elapsed_hours=6)
check(s1.get("world_clock_hours") == 6 and clock() == 6, "frame_scene advances the world clock by elapsed_hours", s1)
with db.get_conn() as conn:
    row = dict(conn.execute("SELECT elapsed_hours, world_clock_at, incoming FROM scenes WHERE scene_id = ?", (s1["scene_id"],)).fetchone())
check(row == {"elapsed_hours": 6, "world_clock_at": 6, "incoming": 0}, "scene stores elapsed_hours / world_clock_at / incoming", row)
close_scene(s1["scene_id"])
s2 = db.db_frame_scene(scn, town, "Letter?", [], elapsed_hours=0.5, incoming=True)
check(clock() == 6.5, "clock accumulates fractional hours", clock())
with db.get_conn() as conn:
    inc = conn.execute("SELECT incoming FROM scenes WHERE scene_id = ?", (s2["scene_id"],)).fetchone()[0]
check(inc == 1, "incoming flag stored")
close_scene(s2["scene_id"])
r = db.db_frame_scene(scn, town, "Back?", [], elapsed_hours=-1)
check(r.get("rejected"), "negative elapsed_hours rejected", r)
s3 = db.db_frame_scene(scn, town, "No time?", [])
check(clock() == 6.5 and any("elapsed_hours" in w for w in s3.get("warnings", [])),
      "db-level call without elapsed_hours: clock untouched + warning", s3)
close_scene(s3["scene_id"])

# --- settings ---
st = db.db_set_world_settings(camp, {})
check(st.get("settings", {}).get("active_cap") == 8 and st["settings"].get("actions_per_scene") == 2
      and st["settings"].get("newcomer_check") is True and st["settings"].get("approve_new_actors") is False,
      "settings defaults (spec decisions)", st)
st = db.db_set_world_settings(camp, {"active_cap": 3})
check(st["settings"]["active_cap"] == 3 and st["settings"]["actions_per_scene"] == 2, "settings partial update merges", st)
check(db.db_set_world_settings(camp, {"bogus": 1}).get("rejected"), "unknown setting rejected")
check(db.db_set_world_settings(camp, {"active_cap": 0}).get("rejected"), "active_cap must be >= 1")

# --- roster ---
W = db.db_upsert_world_actor
# Drop 3: a skill is a tag phrase that already says what it means ("Coin: bribes, buys, outbids"), so the
# old skill_notes gate is gone; full_sheet itself now needs concept + skill + frailty tags.
org = U({"campaign_id": camp, "name": "Iron Ledger", "entity_type": "organization", "hydration_status": "full_sheet",
         "sheet": {"concept": "River Moneylenders", "skills": ["Coin: bribes, buys, outbids", "Muscle: hired blades"],
                   "frailty": "Overextended Across Three Towns"}})["character_id"]
r = W(camp, {"character_id": org, "lane": "rival", "state": "active", "agenda": "Own the river trade",
             "tempo": "steady", "clock_max": 6, "current_move": "Buy the ferry"})
check(r.get("character_id") == org and r.get("state") == "active" and r.get("clock_current") == 0,
      "rival actor created (clock starts at 0)", r)
check(r.get("concept") == "River Moneylenders" and r.get("hydration_status") == "full_sheet", "actor row carries concept", r)

check(W(camp, {"character_id": "char_nope", "lane": "rival"}).get("rejected"), "unknown character rejected")
check(W(camp, {"character_id": boss, "lane": "rival", "tempo": "glacial", "agenda": "x"}).get("rejected"), "bad tempo rejected")
check(W(camp, {"character_id": boss, "lane": "sidekick", "agenda": "x"}).get("rejected"), "bad lane rejected")
check(W(camp, {"character_id": boss, "lane": "rival", "state": "active"}).get("rejected"), "agenda required on create")

# sketch NPC actor needs no notes
r = W(camp, {"character_id": boss, "lane": "rival", "state": "active", "agenda": "Take Alder Hall", "tempo": "fast",
             "face_id": None, "home_location_id": hall})
check(r.get("state") == "active" and r.get("tempo") == "fast", "sketch NPC actor created", r)

# cap (3): third active fine, fourth rejected with a bench suggestion
a3 = U({"campaign_id": camp, "name": "Grey Abbey", "entity_type": "faction", "hydration_status": "sketch"})["character_id"]
a4 = U({"campaign_id": camp, "name": "Hill Clans", "entity_type": "faction", "hydration_status": "sketch"})["character_id"]
W(camp, {"character_id": a3, "lane": "rival", "state": "active", "agenda": "Guard the relics", "tempo": "slow"})
r = W(camp, {"character_id": a4, "lane": "rival", "state": "active", "agenda": "Raid the lowlands"})
check(r.get("rejected") and any("cap" in e for e in r["errors"]) and r.get("bench_suggestion"),
      "activating past the cap rejected with a bench suggestion", r)
r = W(camp, {"character_id": a4, "lane": "rival", "state": "dormant", "agenda": "Raid the lowlands"})
check(r.get("state") == "dormant", "dormant actor doesn't count against the cap", r)

# assets: outside the cap, never dormant
asset = U({"campaign_id": camp, "name": "Walker's Crew", "entity_type": "organization", "hydration_status": "sketch"})["character_id"]
r = W(camp, {"character_id": asset, "lane": "asset", "state": "active", "agenda": "Keep the crew fed", "home_location_id": town})
check(r.get("lane") == "asset" and r.get("state") == "active", "PC asset created even with the rival cap full", r)
check(W(camp, {"character_id": asset, "state": "dormant"}).get("rejected"), "PC asset can't go dormant")

# partial update keeps other fields
r = W(camp, {"character_id": org, "current_move": "Bribe the harbormaster"})
check(r.get("current_move") == "Bribe the harbormaster" and r.get("agenda") == "Own the river trade", "partial update", r)
# retire needs a reason
check(W(camp, {"character_id": a4, "state": "retired"}).get("rejected"), "retire without reason rejected")
r = W(camp, {"character_id": a4, "state": "retired", "reason": "absorbed by the Abbey"})
check(r.get("rejected") and "change(propose, kind actor_retire" in str(r), "direct retire refused (Drop 5 gate)", r)
r = retire_via_proposal(camp, a4, "absorbed by the Abbey")
check(r.get("state") == "retired" and r.get("retired_reason") == "absorbed by the Abbey", "retire with reason", r)

lst = db.db_list_world_actors(camp)
names = {a["name"]: a for a in lst.get("actors", [])}
check({"Iron Ledger", "Varrow", "Grey Abbey", "Walker's Crew", "Hill Clans"} <= set(names), "world_actor(list) lists every roster row", list(names))
check(lst.get("active_rivals") == 3 and lst.get("cap") == 3, "list reports active count vs cap", {k: lst.get(k) for k in ("active_rivals", "cap")})
one = db.db_list_world_actors(camp, character_id=org)
check(len(one.get("actors", [])) == 1 and "relations" in one["actors"][0] and "recent_events" in one["actors"][0],
      "single-actor view carries relations + recent events", one)
check([a["name"] for a in db.db_list_world_actors(camp, state="dormant")["actors"]] == [], "state filter", None)
db.db_set_world_settings(camp, {"active_cap": 8})

# ================= Phase 3: stir check + actor actions =================
L = db._stir_ladder
check(L("steady", 0.5, 0) is None, "minutes gap: no check")
check(L("steady", 6, 0) == -1 and L("fast", 6, 0) == 0 and L("slow", 6, 0) == -2, "hours gap: steady skips, fast very unlikely")
check(L("steady", 24, 0) == 0 and L("steady", 72, 0) == 1 and L("steady", 300, 0) == 2, "day/days/weeks steps")
check(L("slow", 300, 0) == 1 and L("fast", 72, 0) == 2, "tempo shifts the base")
check(L("steady", 24, 4) == 1 and L("steady", 24, 9) == 2 and L("steady", 24, 3) == 0, "quiet pressure +1 at 4 scenes, +2 at 9")
check(L("steady", 24, 0, open_assignments=True) == 1, "open assignment +1 (assets)")
check(L("fast", 300, 9) == 4, "clamped at very likely")
check(db._gap_bucket(800) == "months" and db._gap_bucket(200) == "weeks" and db._gap_bucket(50) == "days"
      and db._gap_bucket(20) == "day" and db._gap_bucket(3) == "hours" and db._gap_bucket(0.25) == "minutes", "gap buckets")

_real_draw = db._oracle_draw


def script(*answers):
    it = iter(answers)
    db._oracle_draw = lambda lk: next(it, "no")


def pending(kind=None, who=None):
    with db.get_conn() as conn:
        q = "SELECT * FROM actor_events WHERE campaign_id = ? AND status = 'pending'"
        a = [camp]
        if kind:
            q += " AND kind = ?"
            a.append(kind)
        if who:
            q += " AND character_id = ?"
            a.append(who)
        return [dict(r) for r in conn.execute(q, a).fetchall()]


def actor(cid):
    with db.get_conn() as conn:
        row = dict(conn.execute("SELECT * FROM world_actors WHERE character_id = ?", (cid,)).fetchone())
        ag = db._agenda_clock(conn, row["campaign_id"], cid)  # agenda clock lives in clocks since Drop 2
        return {**row, "clock_current": ag["current"], "clock_max": ag["max"]}


ledger, varrow, abbey, crew = org, boss, a3, asset
# Varrow is in the scenario's opposition -> on stage -> never stir-checked
script("yes", "yes", "yes", "yes")
sc = db.db_frame_scene(scn, wilds, "Out?", [], elapsed_hours=72)
r = close_scene(sc["scene_id"])
wb = r.get("world") or {}
due = {e["character_id"] for e in wb.get("actions_due", [])}
check(ledger in due and abbey in due, "offscreen active rivals that roll yes get actions", wb)
check(varrow not in due and all(e["character_id"] != varrow for e in wb.get("hints_due", [])), "opposition (on-stage) actor not checked", wb)
check(crew in {e["character_id"] for e in wb.get("asset_actions_due", [])}, "PC away from the asset's home -> asset checked + acts", wb)
check(len(pending("stir")) == 3, "pending stir events recorded (2 rivals + 1 asset)", pending("stir"))

# record_actor_action
ev = [e for e in pending("stir") if e["character_id"] == ledger][0]
R = db.db_record_actor_action
r = R(camp, ledger, "Bought the ferry concession", event_id=ev["event_id"], clock_delta=2)
check(r.get("rejected") and any("secret" in e for e in r["errors"]), "a full action must write at least one secret", r)
r = R(camp, ledger, "Bought the ferry concession", event_id="ev_nope",
      secrets=[{"truth": "The Ledger owns the ferry.", "discovery_paths": ["gossip", "ferry toll"]}])
check(r.get("rejected"), "unknown event rejected", r)
r = R(camp, abbey, "x", event_id=ev["event_id"], secrets=[{"truth": "T.", "discovery_paths": ["a", "b"]}])
check(r.get("rejected"), "event belonging to another actor rejected", r)
r = R(camp, ledger, "Bought the ferry concession", event_id=ev["event_id"], clock_delta=2,
      current_move="Squeeze the boatmen", secrets=[{"truth": "The Ledger owns the ferry concession now.",
                                                    "discovery_paths": ["gossip at the docks", "the new toll board"]}])
check(not r.get("rejected") and r.get("clock_current") == 2 and r.get("event_status") == "done", "action recorded: clock +2, event done", r)
a = actor(ledger)
check(a["current_move"] == "Squeeze the boatmen" and a["last_action_summary"] == "Bought the ferry concession"
      and a["scenes_since_action"] == 0 and a["acted_this_scenario"] == 1, "actor row updated", a)
with db.get_conn() as conn:
    rv = db.jl(conn.execute("SELECT reveals_json FROM scenarios WHERE scenario_id = ?", (scn,)).fetchone()[0], [])
    lf = db.jl(conn.execute("SELECT long_fuse_reveals_json FROM arcs WHERE arc_id = ?", (arc,)).fetchone()[0], [])
mine = [s for s in lf if s.get("source_actor_id") == ledger]
check(len(mine) == 1 and mine[0]["truth"].startswith("The Ledger owns") and mine[0].get("reveal_id")
      and mine[0].get("during_scenario") == scn and len(rv) == 6 and not any(s.get("source_actor_id") for s in rv),
      "actor secret goes to the ARC's long-fuse list even mid-scenario (stamped during_scenario), not the scenario", mine)
check(R(camp, ledger, "again", event_id=ev["event_id"], secrets=[{"truth": "T.", "discovery_paths": ["a", "b"]}]).get("rejected"),
      "an event can't be written up twice")

# downgrade a stir to a hint (no believable action)
ev2 = [e for e in pending("stir") if e["character_id"] == abbey][0]
r = R(camp, abbey, "Bells rang late at the abbey", event_id=ev2["event_id"], downgrade_to_hint=True)
check(not r.get("rejected") and r.get("event_status") == "downgraded", "stir downgraded to a hint without a secret", r)
check(actor(abbey)["acted_this_scenario"] == 0, "a downgraded stir doesn't count as acting", actor(abbey))
ev3 = pending("stir", crew)[0]
R(camp, crew, "The crew patched the roof", event_id=ev3["event_id"],
  secrets=[{"truth": "The crew sold the spare rope.", "discovery_paths": ["a", "b"]}])

# clock fills
r = R(camp, ledger, "Pushed hard", clock_delta=5, secrets=[{"truth": "The boatmen struck.", "discovery_paths": ["a", "b"]}])
check(r.get("clock_current") == 6 and r.get("clock_full"), "ad-hoc action; clock clamps at max and flags clock_full", r)
db.db_upsert_world_actor(camp, {"character_id": ledger, "clock_current": 2})

# cap overflow -> hint; no_but -> hint; no_and -> stymied (clock -1)
x5 = U({"campaign_id": camp, "name": "Salt Guild", "entity_type": "faction", "hydration_status": "sketch"})["character_id"]
db.db_upsert_world_actor(camp, {"character_id": x5, "lane": "rival", "state": "active", "agenda": "Corner salt", "tempo": "steady"})
script("yes", "yes", "yes", "no")   # three rivals offscreen (ledger, abbey, salt) yes; asset (if checked) no
sc = db.db_frame_scene(scn, wilds, "More?", [], elapsed_hours=300)
wb = close_scene(sc["scene_id"]).get("world") or {}
check(len(wb.get("actions_due", [])) == 2 and len(wb.get("hints_due", [])) == 1
      and wb["hints_due"][0].get("why") == "cap", "third yes over the cap becomes a hint", wb)
for e in pending():
    db.db_record_actor_action(camp, e["character_id"], "cleared", event_id=e["event_id"], downgrade_to_hint=True)

db.db_upsert_world_actor(camp, {"character_id": x5, "state": "dormant", "reason": "quiet"})
db.db_upsert_world_actor(camp, {"character_id": ledger, "clock_current": 3})
db.db_upsert_world_actor(camp, {"character_id": abbey, "clock_current": 3})
script("no_but", "no_and", "no")
sc = db.db_frame_scene(scn, wilds, "Quiet?", [], elapsed_hours=300)
wb = close_scene(sc["scene_id"]).get("world") or {}
check(len(wb.get("hints_due", [])) == 1 and len(wb.get("stymied", [])) == 1, "no_but -> hint, no_and -> stymied", wb)
stym = wb["stymied"][0]["character_id"]
check(stym in (ledger, abbey), "stymied names the actor", wb)
check(actor(stym)["clock_current"] == 2 and actor(({ledger, abbey} - {stym}).pop())["clock_current"] == 3,
      "stymied: that actor's clock -1, the other's untouched")
for e in pending():
    db.db_record_actor_action(camp, e["character_id"], "cleared", event_id=e["event_id"], downgrade_to_hint=True)

# quiet counter rises for actors that didn't act
before = actor(abbey)["scenes_since_action"]
script("no", "no", "no")
sc = db.db_frame_scene(scn, wilds, "Q2?", [], elapsed_hours=300)
close_scene(sc["scene_id"])
check(actor(abbey)["scenes_since_action"] == before + 1, "scenes_since_action increments when an actor doesn't act",
      (before, actor(abbey)["scenes_since_action"]))

# present in the scene / face present -> not checked
db.db_upsert_world_actor(camp, {"character_id": abbey, "face_id": boss})
script("yes", "yes", "yes")
sc = db.db_frame_scene(scn, wilds, "Face?", [boss], elapsed_hours=300)
wb = close_scene(sc["scene_id"]).get("world") or {}
check(abbey not in {e["character_id"] for e in wb.get("actions_due", []) + wb.get("hints_due", [])},
      "actor whose face is present isn't stir-checked", wb)
for e in pending():
    db.db_record_actor_action(camp, e["character_id"], "cleared", event_id=e["event_id"], downgrade_to_hint=True)

# minutes gap -> no checks at all
script("yes", "yes", "yes")
sc = db.db_frame_scene(scn, wilds, "Now?", [], elapsed_hours=0.25)
wb = close_scene(sc["scene_id"]).get("world") or {}
check(not wb.get("actions_due") and not wb.get("asset_actions_due"), "minutes-long gap: nobody checked", wb)

# months gap -> every offscreen active actor acts (forced, no roll)
script()
sc = db.db_frame_scene(scn, wilds, "Winter?", [], elapsed_hours=2000)
wb = close_scene(sc["scene_id"]).get("world") or {}
forced = {e["character_id"] for e in wb.get("actions_due", []) + wb.get("asset_actions_due", []) if e.get("kind") == "forced"}
check({ledger, abbey, crew} <= forced and varrow not in forced, "months gap: every offscreen active actor gets a forced action", wb)

# gm alerts surface pending write-ups
al = db.db_get_hud_state(camp)["gm_alerts"]
check(any("world_actor(record_action)" in a for a in al), "HUD gm_alerts lists pending world-actor write-ups", al)
for e in pending():
    db.db_record_actor_action(camp, e["character_id"], "cleared", event_id=e["event_id"], downgrade_to_hint=True)
al = db.db_get_hud_state(camp)["gm_alerts"]
check(not any("world_actor(record_action)" in a for a in al), "alert clears once written up", al)
db._oracle_draw = _real_draw

# ================= Phase 4: secrets as delivery, pokes, relations, assignments =================
N = db._normalize_secrets
_, errs, _w = N([{"truth": "T.", "discovery_paths": [{"kind": "smoke-signal", "source_id": hall}, "free text"]}], "s")
check(any("kind" in e for e in errs), "unknown channel kind rejected", errs)
_, errs, _w = N([{"truth": "T.", "discovery_paths": [{"kind": "visitor"}, {"kind": "rumor"}]}], "s")
check(any("source_id" in e for e in errs), "visitor channel needs a source_id", errs)
ok, errs, _w = N([{"truth": "T.", "discovery_paths": [{"kind": "sighting", "source_id": hall, "note": "tracks"}, "free text"]}], "s")
check(not errs and ok[0]["discovery_paths"][0]["kind"] == "sighting", "structured + free-text paths mix", (ok, errs))

P = db.db_send_poke
salt = x5   # dormant Salt Guild
# --- now: lands immediately, reaction at the next scene end ---
r = P(camp, ledger, "Walker burned the ledger-house boathouse", "rumor", source_id=pc)
check(r.get("status") == "landed" and r.get("poke_id"), "poke with no delay lands now", r)
pk_now = r["poke_id"]
check(P(camp, ledger, "x", "carrier pigeon").get("rejected"), "unknown poke channel rejected")
check(P(camp, ledger, "x", "rumor", delay_hours=3, lands_between_hours=[1, 2]).get("rejected"), "delay and range together rejected")
check(P(camp, "char_nope", "x", "rumor").get("rejected"), "unknown target rejected")

# --- delay ---
r = P(camp, abbey, "A sealed letter from the Ledger", "message", source_id=ledger, delay_hours=10)
check(r.get("status") == "in_transit", "delayed poke is in transit", r)
pk_delay = r["poke_id"]
# --- range: exact landing hidden ---
r = P(camp, ledger, "Word of the abbey's bells", "rumor", lands_between_hours=[2, 4])
check(r.get("status") == "in_transit" and "lands_at" not in r and r.get("lands_between_hours") == [2, 4],
      "range poke hides its exact landing time", r)
pk_range = r["poke_id"]
# --- apparent source + dormant wake ---
r = P(camp, salt, "Their salt barges were holed - Abbey colors on the raiders", "evidence", source_id=pc,
      apparent_source_id=abbey)
check(r.get("status") == "landed" and r.get("woke"), "poke on a dormant actor wakes it", r)
check(actor(salt)["state"] == "active", "woken actor is active", actor(salt))
bel = db.jl(actor(salt)["beliefs_json"], [])
check(bel and bel[-1].get("believes_source_id") == abbey and bel[-1].get("poke_id") == r["poke_id"],
      "target records who it BELIEVES did it (apparent source)", bel)
check(len(pending("catch_up", salt)) == 1, "woken actor owes a catch-up line", pending("catch_up", salt))

def pstatus(pid):
    with db.get_conn() as conn:
        return conn.execute("SELECT status FROM pokes WHERE poke_id = ?", (pid,)).fetchone()[0]

# landing on the clock + reaction cap (2 rivals): ledger(now), salt(now) land; frame 5h -> range (2-4) lands too
script("no", "no", "no", "no", "no", "no")
sc = db.db_frame_scene(scn, wilds, "P1?", [], elapsed_hours=5)
check(pstatus(pk_range) == "landed" and pstatus(pk_delay) == "in_transit", "range landed by 5h; 10h delay not yet",
      (pstatus(pk_range), pstatus(pk_delay)))
wb = close_scene(sc["scene_id"]).get("world") or {}
check(len(wb.get("reactions_due", [])) == 2 and wb.get("reactions_slipped_to_next_scene") == 1,
      "reactions capped at 2 per scene, extra slips", wb)
check(wb["reactions_due"][0].get("poke") and wb["reactions_due"][0].get("channel"), "reaction carries the poke text + channel", wb["reactions_due"][0])
for e in pending("reaction"):
    db.db_record_actor_action(camp, e["character_id"], "struck back", event_id=e["event_id"],
                              secrets=[{"truth": f"{e['character_id']} hired spies.", "discovery_paths": ["a", "b"]}])
check(pstatus(pk_now) in ("done", "landed"), "written-up reaction closes its poke")
sc = db.db_frame_scene(scn, wilds, "P2?", [], elapsed_hours=6)
check(pstatus(pk_delay) == "landed", "10h delay lands once the clock passes it", pstatus(pk_delay))
wb = close_scene(sc["scene_id"]).get("world") or {}
react_ids = {e["character_id"] for e in wb.get("reactions_due", [])}
check(abbey in react_ids and len(react_ids) == 2, "slipped reaction picked up next scene alongside the new landing", wb)
for e in pending():
    db.db_record_actor_action(camp, e["character_id"], "cleared", event_id=e["event_id"],
                              secrets=[{"truth": "x.", "discovery_paths": ["a", "b"]}])

# --- no-target poke creates the actor ---
# v11: a PC exists, so the new target must state how it feels about the PC - nothing is created otherwise
r = P(camp, None, "Walker's warning note pinned to the stockade", "evidence", source_id=pc,
      new_target={"name": "Black Ford Camp", "entity_type": "organization", "concept": "Captive-holding camp",
                  "agenda": "Move the captives south before anyone interferes"})
check(r.get("rejected") and "disposition_to_pc" in str(r), "new_target without disposition_to_pc -> rejected", r)
with db.get_conn() as conn:
    check(not conn.execute("SELECT 1 FROM characters WHERE name = 'Black Ford Camp'").fetchone(),
          "rejected new_target created no character")
r = P(camp, None, "Walker's warning note pinned to the stockade", "evidence", source_id=pc,
      new_target={"name": "Black Ford Camp", "entity_type": "organization", "concept": "Captive-holding camp",
                  "agenda": "Move the captives south before anyone interferes", "disposition_to_pc": -2})
nt = r.get("target_id")
with db.get_conn() as conn:
    rel = conn.execute("SELECT r.disposition_score, t.phrase FROM relationships r JOIN tags t ON t.tag_id = r.current_tag_id "
                       "WHERE r.source_entity_id = ? AND r.target_entity_id = ?", (nt, pc)).fetchone()
check(rel is not None and rel[0] == -2 and rel[1].startswith("Wary of"), "new_target seeds its disposition + band tag", rel)
check(r.get("created_target") and nt and actor(nt)["state"] == "active" and r.get("status") == "landed",
      "poke with no target creates a minimal actor and lands", r)
with db.get_conn() as conn:
    hs = conn.execute("SELECT hydration_status FROM characters WHERE character_id = ?", (nt,)).fetchone()[0]
check(hs == "sketch", "created target starts sketch", hs)

# --- on-stage target ---
sc = db.db_frame_scene(scn, town, "Talk?", [boss], elapsed_hours=1)
r = P(camp, boss, "Walker accuses Varrow to his face", "visitor", source_id=pc)
check(r.get("status") == "done" and r.get("on_stage"), "poke on a present character = play it now, no queue", r)
close_scene(sc["scene_id"])
for e in pending():
    db.db_record_actor_action(camp, e["character_id"], "cleared", event_id=e["event_id"],
                              secrets=[{"truth": "x.", "discovery_paths": ["a", "b"]}])

# --- news to the PC ---
r = P(camp, "pc", "The Ledger offers terms", "message", source_id=ledger, delay_hours=1)
pk_pc = r["poke_id"]
r2 = P(camp, "pc", "Talk of bandits on the north road", "rumor", delay_hours=1)
script(*["no"] * 10)
sc = db.db_frame_scene(scn, town, "Market?", [], elapsed_hours=2)
news = {n["poke_id"] for n in sc.get("news_arrived", [])}
check(r2["poke_id"] in news and pk_pc not in news, "rumor reaches the PC in any scene; a letter waits for an incoming scene", sc.get("news_arrived"))
close_scene(sc["scene_id"])
sc = db.db_frame_scene(scn, town, "A rider?", [], elapsed_hours=0.5, incoming=True)
check(pk_pc in {n["poke_id"] for n in sc.get("news_arrived", [])} and pstatus(pk_pc) == "delivered",
      "letter delivered in an incoming scene", sc.get("news_arrived"))
close_scene(sc["scene_id"])

# --- standing delivery ---
r = db.db_set_standing_delivery(camp, crew, 24, note="weekly-ish crew report")
check(r.get("delivery_id") and r.get("next_lands_in_hours") == 24, "standing delivery scheduled", r)
check(db.db_set_standing_delivery(camp, ledger, 24).get("rejected"), "standing deliveries are for PC assets")
sc = db.db_frame_scene(scn, town, "Report?", [], elapsed_hours=30, incoming=True)
rep_ = [n for n in sc.get("news_arrived", []) if n.get("source_id") == crew and n.get("standing_delivery")]
check(len(rep_) == 1, "standing delivery arrives as a report when due", sc.get("news_arrived"))
close_scene(sc["scene_id"])
for e in pending():
    db.db_record_actor_action(camp, e["character_id"], "cleared", event_id=e["event_id"], downgrade_to_hint=True)

# --- surfacing look ---
def add_secret(truth, paths):
    return db.db_record_actor_action(camp, ledger, "planted", secrets=[{"truth": truth, "discovery_paths": paths}])["secrets_placed"][0]["reveal_id"]

s_hall = add_secret("The Ledger stores contraband under Alder Hall.", [{"kind": "sighting", "source_id": hall}, "a ledger page"])
s_msg = add_secret("The Ledger wrote to the Abbey.", [{"kind": "message", "source_id": ledger}, "an intercepted seal"])
check(s_hall and s_msg, "structured secrets appended")
script("yes", "yes", "yes", "yes", "yes")
sc = db.db_frame_scene(scn, hall, "Search?", [], elapsed_hours=1)
surf = {s["reveal_id"]: s for s in sc.get("surfacing", [])}
check(s_hall in surf and surf[s_hall]["strength"] == "strong" and surf[s_hall]["likelihood"] == "likely",
      "sighting at its own location = strong match, rolled 'likely'", sc.get("surfacing"))
check(s_msg not in surf, "message channel doesn't surface in a non-incoming scene", sc.get("surfacing"))
hud = db.db_get_hud_state(camp)
check(any(w.get("reveal_id") == s_hall for w in hud.get("within_reach", [])), "HUD within_reach lists it", hud.get("within_reach"))
close_scene(sc["scene_id"])
script("yes", "yes", "yes", "yes", "yes")
sc = db.db_frame_scene(scn, town, "Nearby?", [], elapsed_hours=1)
surf = {s["reveal_id"]: s for s in sc.get("surfacing", [])}
check(s_hall in surf and surf[s_hall]["strength"] == "loose" and surf[s_hall]["likelihood"] == "unlikely",
      "same location chain = loose match, rolled 'unlikely'", sc.get("surfacing"))
close_scene(sc["scene_id"])
sc = db.db_frame_scene(scn, wilds, "Far?", [], elapsed_hours=1)
check(s_hall not in {s["reveal_id"] for s in sc.get("surfacing", [])}, "no channel match = no roll", sc.get("surfacing"))
close_scene(sc["scene_id"])
for i in range(3):
    add_secret(f"Hall fact {i}.", [{"kind": "evidence", "source_id": hall}, "x"])
script(*["yes"] * 10)
sc = db.db_frame_scene(scn, hall, "Cap?", [], elapsed_hours=1)
check(len(sc.get("surfacing", [])) == 2, "surfacing capped at 2", sc.get("surfacing"))
close_scene(sc["scene_id"])

# --- clues ---
r = db.db_log_clue(camp, s_hall, "Walker found fresh scrape marks by the cellar door")
r = db.db_log_clue(camp, s_hall, "A dock-hand mentioned night deliveries to the hall")
check(r.get("clues_found") == 2 and r.get("truth", "").startswith("The Ledger stores"), "reveal(clue) accumulates against the secret", r)
check(db.db_log_clue(camp, "zz9", "x").get("rejected"), "reveal(clue) on an unknown secret rejected")

# --- relations + ripple ---
SR = db.db_set_actor_relation
r = SR(camp, ledger, abbey, "rival", "both want the ferry tithe", "ferry dispute")
check(r.get("stance") == "rival", "relation set", r)
check(SR(camp, ledger, abbey, "frenemies").get("rejected"), "unknown stance rejected")
r = SR(camp, "pc", ledger, "allied", "Walker guards Ledger barges for a cut", "deal struck", mutual=True)
rip = {x["character_id"] for x in r.get("ripple", [])}
check(abbey in rip and ledger not in rip, "PC allying with the Ledger ripples to the Ledger's rival", r.get("ripple"))
check(len(db.db_list_world_actors(camp, character_id=ledger)["actors"][0]["relations"]) >= 3,
      "relations visible on the actor (incl. mutual reverse row)")
SR(camp, ledger, abbey, "at war", "open fighting at the ferry", "barge burned")
with db.get_conn() as conn:
    hist = db.jl(conn.execute("SELECT history_json FROM actor_relations WHERE from_id = ? AND to_id = ?", (ledger, abbey)).fetchone()[0], [])
check(len(hist) == 2 and hist[-1]["stance"] == "at_war" and hist[-1]["cause"] == "barge burned", "relation history logged", hist)
r = SR(camp, salt, ledger, "part of", "a guild branch the Ledger bankrolls", "founded")
check(r.get("stance") == "part_of", "part_of nesting relation", r)
check(SR(camp, salt, ledger, "part_of", mutual=True).get("rejected"), "part_of can't be mutual")

# --- assignments ---
A_ = db.db_upsert_assignment
r = A_(camp, crew, "Scout the north road", member_id=None)
check(r.get("status") == "open" and r.get("assignment_id"), "assignment opened on a PC asset", r)
check(A_(camp, ledger, "x").get("rejected"), "assignments only on PC assets")
r = A_(camp, crew, "Scout the north road", assignment_id=r["assignment_id"], status="done", result="Found the camp")
check(r.get("status") == "done" and r.get("result") == "Found the camp", "assignment closed with a result", r)
db._oracle_draw = _real_draw

# ================= Phase 5: scenario end =================
def clear_pending():
    for e in pending():
        db.db_record_actor_action(camp, e["character_id"], "cleared", event_id=e["event_id"], downgrade_to_hint=True)

clear_pending()
db.db_set_world_settings(camp, {"active_cap": 12})
check(isinstance(db.db_list_world_actors(camp)["actors"][0]["pending_events"], list), "roster lists pending event ids")
one = db.db_list_world_actors(camp, character_id=ledger)["actors"][0]
check(any(s["reveal_id"] == s_hall for s in one.get("unfound_secrets", [])), "actor detail shows its unfound secrets", one.get("unfound_secrets"))

# extra roster pieces for the end-of-scenario checks
quiet = U({"campaign_id": camp, "name": "Mill Syndicate", "entity_type": "faction", "hydration_status": "sketch"})["character_id"]
W(camp, {"character_id": quiet, "lane": "rival", "state": "active", "agenda": "Own the mills", "tempo": "steady"})
with db.get_conn() as conn:
    conn.execute("UPDATE world_actors SET scenarios_since_action = 1, acted_this_scenario = 0 WHERE character_id = ?", (quiet,))
d1 = U({"campaign_id": camp, "name": "Old Barony", "entity_type": "faction", "hydration_status": "sketch"})["character_id"]
W(camp, {"character_id": d1, "lane": "rival", "state": "dormant", "agenda": "Reclaim the vale", "tempo": "steady"})
d2 = U({"campaign_id": camp, "name": "Sea Kingdom", "entity_type": "faction", "hydration_status": "sketch"})["character_id"]
W(camp, {"character_id": d2, "lane": "rival", "state": "dormant", "agenda": "Tax the coast", "tempo": "slow"})
d3 = U({"campaign_id": camp, "name": "Hermit Circle", "entity_type": "faction", "hydration_status": "sketch"})["character_id"]
W(camp, {"character_id": d3, "lane": "rival", "state": "dormant", "agenda": "Guard the stones", "tempo": "steady"})
db.db_upsert_oracle_table(camp, "newcomers", ["a rival adventuring company", "a goblin tribe", "a wizard"], True)

prep1 = db.db_get_scenario_prep(scn)
unrev = [s["reveal_id"] for s in prep1["reveals"] if not s.get("is_revealed")]
retro = {"threads": [], "secrets": [{"reveal_id": rid, "disposition": "dropped"} for rid in unrev],
         "stakes_outcome": "Walker unmasked Varrow"}
RS = db.db_resolve_scenario
r = RS(scn, "completed", "done", retro, "open: the vale still wobbles")
check(r.get("rejected") and any(boss in e or "Varrow" in e for e in r["errors"]) and any("Grey Abbey" in e for e in r["errors"]),
      "on-stage roster actors (opposition + actor whose face appeared) need updates", r.get("errors"))
r = RS(scn, "completed", "done", retro, "open: x", actor_updates=[{"character_id": boss, "update": "fled"},
                                                                   {"character_id": abbey, "update": "x", "state": "sleeping"}])
check(r.get("rejected"), "bad state in actor_updates rejected", r.get("errors"))

r = RS(scn, "completed", "Varrow unmasked", retro, "open: x",
       actor_updates=[{"character_id": boss, "update": "fled", "state": "retired", "reason": "fled"},
                      {"character_id": abbey, "update": "x"}])
check(r.get("rejected") and any("sign-off" in e for e in r["errors"]), "scenario-end retire needs a committed proposal",
      r.get("errors"))
retire_via_proposal(camp, boss, "fled")
script(*["yes"] * 30)
r = RS(scn, "completed", "Varrow unmasked", retro, "open: the vale still wobbles",
       actor_updates=[{"character_id": boss, "update": "Unmasked; fled the vale", "state": "retired",
                       "reason": "fled", "vacuum": "the protection racket at Alder Hall"},
                      {"character_id": abbey, "update": "Distanced itself from Varrow", "clock_delta": 1}])
check(not r.get("rejected"), "scenario resolves with actor updates", r.get("errors"))
wb = r.get("world") or {}
check(actor(boss)["state"] == "retired" and actor(abbey)["acted_this_scenario"] == 0,
      "updates applied (retire) and per-scenario flags reset", (actor(boss)["state"],))
check(any(v.get("left_by_id") == boss for v in wb.get("vacuums_opened", [])), "retiring with held ground opens a vacuum", wb.get("vacuums_opened"))
check(quiet in {e["character_id"] for e in wb.get("forced", [])}, "quiet floor: 2 silent scenarios -> forced action", wb.get("forced"))
check(len(wb.get("wakes", [])) == 1 and len(wb.get("wake_hints", [])) >= 1, "wake cap 1; extra yeses become hints", wb)
check(d2 not in {x["character_id"] for x in wb.get("wakes", []) + wb.get("wake_hints", [])},
      "slow-tempo dormant actor skips odd scenario ends", wb)
wk = wb["wakes"][0]["character_id"]
check(actor(wk)["state"] == "active" and pending("wake", wk), "woken actor active with a wake (catch-up) action owed")
check(any(s.get("vacuum_id") for s in wb.get("successions", [])), "vacuum succession check -> successor draft due", wb.get("successions"))
nc = wb.get("newcomer") or {}
check(nc.get("event_id") and nc.get("kind_rolled") in ("a rival adventuring company", "a goblin tribe", "a wizard"),
      "newcomer check rolls the campaign's newcomers table", nc)
check(nc.get("likelihood") == "50/50", "3+ open slots -> 50/50 newcomer odds", nc)
db._oracle_draw = _real_draw

# draft resolution: newcomer -> new actor
newb = U({"campaign_id": camp, "name": "Red Lantern Company", "entity_type": "organization", "hydration_status": "sketch"})["character_id"]
r = db.db_resolve_world_draft(camp, nc["event_id"], character_id=newb)
check(r.get("rejected"), "linking a draft needs the new character to be on the roster first", r)
W(camp, {"character_id": newb, "lane": "rival", "state": "active", "agenda": "Clear the old mines for coin"})
r = db.db_resolve_world_draft(camp, nc["event_id"], character_id=newb)
check(not r.get("rejected") and r.get("status") == "done", "newcomer draft linked to its actor", r)
check(pending("catch_up", newb), "new actor owes a catch-up action (its first secret)", pending("catch_up", newb))
sev = wb["successions"][0]
r = db.db_resolve_world_draft(camp, sev["event_id"], decline=True, note="nobody wants the racket with the Abbey watching")
with db.get_conn() as conn:
    vs = conn.execute("SELECT status FROM vacuums WHERE vacuum_id = ?", (sev["vacuum_id"],)).fetchone()[0]
check(r.get("status") == "declined" and vs == "closed", "declined succession closes the vacuum", (r, vs))
clear_pending()

# scenario 2: dormant pulled into prep reactivates; plain NPC dispositions
mara = U({"campaign_id": camp, "name": "Mara", "entity_type": "npc", "hydration_status": "sketch"})["character_id"]
hask = U({"campaign_id": camp, "name": "Hask", "entity_type": "npc", "hydration_status": "sketch"})["character_id"]
kit2 = {"pc_hooks": ["x"], "potential_scenes": ["a", "b", "c"],
        "secrets": [{"truth": f"S2 fact {i}.", "discovery_paths": ["p", "q"]} for i in range(6)],
        "cast": [{"name": "Mara", "role": "ferrywoman", "character_id": mara}],
        "opposition": [{"name": "Hask", "kind": "threat", "character_id": hask},
                       {"name": "Hermit Circle", "kind": "faction", "character_id": d3}],
        "stakes": {"success": "s", "failure": "f"}}
wake_before = actor(d3)["state"]
scn2 = db.db_frame_scenario(arc, "S2", "start", "Will the ferry run?", kit2, "build")
check(scn2.get("scenario_id"), "scenario 2 framed", scn2)
w2 = scn2.get("world") or {}
if wake_before == "dormant":
    check(actor(d3)["state"] == "active" and pending("catch_up", d3) and d3 in {x["character_id"] for x in w2.get("reactivated", [])},
          "dormant actor pulled into prep reactivates with a catch-up", w2)
else:
    check(True, "d3 already woke at scenario end")
scn2 = scn2["scenario_id"]
pp = db.db_get_scenario_prep(scn2)
wl = pp.get("world") or {}
check("dormant" in wl and isinstance(wl["dormant"], list), "scenario prep carries the dormant list", wl.keys())
clear_pending()
sc = db.db_frame_scene(scn2, town, "Ferry?", [mara], elapsed_hours=2)
close_scene(sc["scene_id"])
clear_pending()
prep2 = db.db_get_scenario_prep(scn2)
retro2 = {"threads": [], "secrets": [{"reveal_id": s["reveal_id"], "disposition": "dropped"} for s in prep2["reveals"]
                                       if not s.get("is_revealed")], "stakes_outcome": "the ferry runs"}
ups = [{"character_id": d3, "update": "Watched from the stones"}]
r = RS(scn2, "completed", "x", retro2, "open: y", actor_updates=ups)
check(r.get("rejected") and any("Mara" in e for e in r["errors"]) and any("Hask" in e for e in r["errors"]),
      "plain prep NPCs need dispositions", r.get("errors"))
r = RS(scn2, "completed", "x", retro2, "open: y", actor_updates=ups,
       npc_dispositions=[{"character_id": mara, "disposition": "promote"}, {"character_id": hask, "disposition": "fold_in", "into": mara}])
check(r.get("rejected") and any("agenda" in e for e in r["errors"]) and any("into" in e for e in r["errors"]),
      "promote needs an agenda; fold_in needs an actor to fold into", r.get("errors"))
script(*["no"] * 30)
r = RS(scn2, "completed", "The ferry runs", retro2, "answered: the vale holds", actor_updates=ups,
       npc_dispositions=[{"character_id": mara, "disposition": "promote", "agenda": "Run every river crossing", "tempo": "fast"},
                         {"character_id": hask, "disposition": "fold_in", "into": ledger, "note": "Ledger muscle"}])
check(not r.get("rejected"), "scenario 2 resolves with dispositions", r.get("errors"))
check(actor(mara)["state"] == "active" and pending("catch_up", mara), "promoted NPC joins the roster (active, catch-up owed)")
with db.get_conn() as conn:
    _mem = db._faction_members(conn, ledger, ids_only=True)
check(hask in _mem, "folded-in NPC becomes a member of the actor (memberships)", _mem)
wb = r.get("world") or {}
check(isinstance(wb.get("fade_review"), list) and wb["fade_review"], "arc boundary -> fade review list", wb.get("fade_review"))
check((wb.get("newcomer") or {}).get("likelihood") == "likely", "3+ open slots at an arc boundary -> 50/50 +1 = likely", wb.get("newcomer"))
db._oracle_draw = _real_draw
ap = db.db_get_arc_prep(arc) if hasattr(db, "db_get_arc_prep") else None
if ap is not None:
    check("world" in ap and "actor_secrets_waiting" in ap["world"], "arc prep carries dormant list + actor secrets waiting", ap.get("world"))

# dormant actor named present in frame_scene -> reactivated with a catch-up (Phase 5.3)
kit3 = {"pc_hooks": ["x"], "potential_scenes": ["a", "b", "c"],
        "secrets": [{"truth": f"S3 fact {i}.", "discovery_paths": ["p", "q"]} for i in range(6)],
        "cast": [{"name": "Mara", "role": "ferrywoman", "character_id": mara}], "opposition": [{"name": "Flood", "kind": "hazard"}],
        "stakes": {"success": "s", "failure": "f"}}
check(actor(d2)["state"] == "dormant", "precondition: Sea Kingdom dormant")
scn3 = db.db_frame_scenario(arc, "S3", "start", "Will the coast hold?", kit3, "build")["scenario_id"]
sc3 = db.db_frame_scene(scn3, town, "Envoy?", [d2], elapsed_hours=1)
check(actor(d2)["state"] == "active" and pending("catch_up", d2)
      and d2 in {x["character_id"] for x in sc3.get("world", sc3).get("reactivated", [])},
      "dormant actor present in frame_scene reactivates with a catch-up", sc3.get("world", sc3))

# a campaign with no roster isn't asked for updates/dispositions (pre-retrofit campaigns keep working)
camp_nr = db.db_create_campaign("No Roster", "g", "Day 1")["campaign_id"]
arc_nr = db.db_create_arc(camp_nr, "A", "Q?", 6, "rise")["arc_id"]
npc_nr = U({"campaign_id": camp_nr, "name": "Plain Pete", "entity_type": "npc", "hydration_status": "sketch"})["character_id"]
kit_nr = dict(kit, opposition=[{"name": "Plain Pete", "kind": "antagonist", "character_id": npc_nr}])
scn_nr = db.db_frame_scenario(arc_nr, "S", "i", "Q?", kit_nr, "build")["scenario_id"]
pr = db.db_get_scenario_prep(scn_nr)
r = RS(scn_nr, "completed", "x", {"threads": [], "secrets": [{"reveal_id": s["reveal_id"], "disposition": "dropped"} for s in pr["reveals"]],
                                  "stakes_outcome": "y"}, "open: z")
check(not r.get("rejected") and "world" not in r, "no-roster campaign closes a scenario exactly as before", r.get("errors"))

# roster but no 'newcomers' table -> newcomer check silently off (E10)
W(camp_nr, {"character_id": U({"campaign_id": camp_nr, "name": "Pete's Gang", "entity_type": "organization",
                                "hydration_status": "sketch"})["character_id"], "lane": "rival", "state": "active", "agenda": "x"})
scn_nr2 = db.db_frame_scenario(arc_nr, "S2", "i", "Q?", kit_nr, "build")["scenario_id"]
pr = db.db_get_scenario_prep(scn_nr2)
r = RS(scn_nr2, "completed", "x", {"threads": [], "secrets": [{"reveal_id": s["reveal_id"], "disposition": "dropped"} for s in pr["reveals"]],
                                   "stakes_outcome": "y"}, "answered: z", npc_dispositions=[{"character_id": npc_nr, "disposition": "stay"}])
check(not r.get("rejected") and "newcomer" not in (r.get("world") or {}), "no newcomers table -> no newcomer check", r)

# ---------------------------------------------------------------------------
print()
if FAILS:
    print(f"{len(FAILS)} FAILED:")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("ALL PASS")
