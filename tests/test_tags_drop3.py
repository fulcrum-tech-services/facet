# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drop 3: tags-only character sheets.

A character's sheet hangs from the character itself: Concept, Skills, Gear, Frailty (+ PC Goal/Motive/Nemesis) are top-level slot tags and
parent_tag_id only means "refines" (Drop 3b). Tags lapse, never delete. Drop 3b also adds memberships
(member <-> faction, both directions; members draw on faction tags).

FACET_DB_PATH is set to a temp file BEFORE importing db, so nothing here can touch data/*.db.
Run: .venv/bin/python tests/test_tags_drop3.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_drop3_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import db  # noqa: E402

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


def tags(**where):
    q = "SELECT * FROM tags" + (" WHERE " + " AND ".join(f"{k} = ?" for k in where) if where else "")
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute(q, tuple(where.values()))]


# --- campaign scaffold ----------------------------------------------------------------
camp = db.db_create_campaign("Tag Test", "neutral", "2027-01-01T08:00:00")["campaign_id"]

# unknown fields are rejected loudly, not silently dropped
r = db.db_upsert_character({"campaign_id": camp, "name": "Old", "skills": ["x"], "nickname": "y"})
check("character(upsert) rejects unknown fields", r.get("rejected") and "nickname" in str(r) and "skills" in str(r), r)
check("rejected unknown fields write nothing", not db.db_list_characters(camp)["characters"])

# --- PC creation with a full Loner sheet in one call -------------------------------------
SHEET = {"concept": "Salvage Pilot", "skills": ["Engine Whisperer", "Quick Hands"], "gear": ["Battered Skiff", "Cutting Torch"],
         "frailty": "Can't Say No to a Bet", "goal": "Buy back my ship", "motive": "My father's name", "nemesis": "Captain Voss"}
r = db.db_upsert_character({"campaign_id": camp, "name": "Rook", "entity_type": "pc", "sheet": {**SHEET, "skills": ["One"]}})
check("PC sheet needs exactly 2 skills", r.get("rejected"), r)
check("rejected sheet writes nothing", not db.db_list_characters(camp)["characters"])
r = db.db_upsert_character({"campaign_id": camp, "name": "Rook", "entity_type": "pc", "sheet": {**SHEET, "goal": None}})
check("PC sheet needs a goal", r.get("rejected"), r)
r = db.db_upsert_character({"campaign_id": camp, "name": "Rook", "entity_type": "pc", "sheet": SHEET})
check("PC created with full sheet", r.get("character_id") and not r.get("rejected"), r)
pc = r["character_id"]
check("PC auto full_sheet (concept + skill + frailty)", r.get("hydration_status") == "full_sheet", r.get("hydration_status"))
check("reply carries concept", r.get("concept") == "Salvage Pilot", r.get("concept"))
pt = tags(scope="character", target_id=pc)
kinds = sorted(t["kind"] for t in pt)
check("10 sheet tags written", kinds == sorted(["concept", "skill", "skill", "gear", "gear", "frailty", "goal", "motive", "nemesis"]), kinds)
concept = next(t for t in pt if t["kind"] == "concept")
check("every slot tag (concept included) is top-level on the character", all(t["parent_tag_id"] is None for t in pt))
check("sheet tags permanent", all(t["lifespan"] == "permanent" for t in pt))
with db.get_conn() as conn:
    rc = [dict(x) for x in conn.execute("SELECT * FROM clocks WHERE scope='character' AND target_id=? AND kind='resolve'", (pc,))]
check("PC gets a Resolve clock (6, drain, full)", len(rc) == 1 and rc[0]["max"] == 6 and rc[0]["current"] == 6
      and rc[0]["direction"] == "drain", rc)

# --- manage_tag: slot rules -------------------------------------------------------------
skill = next(t for t in pt if t["kind"] == "skill" and t["phrase"] == "Engine Whisperer")
r = db.db_manage_tag("create", camp, scope="character", target_id=pc, kind="concept", phrase="Second Concept")
check("second concept rejected", r.get("rejected"), r)
r = db.db_manage_tag("create", camp, scope="character", target_id=pc, kind="goal", phrase="Second goal")
check("second goal rejected", r.get("rejected"), r)
r = db.db_manage_tag("create", camp, scope="character", target_id=pc, kind="skill", phrase="Reads a ship by its hum",
                     parent_tag_id=skill["tag_id"])
check("depth child under a skill allowed", r.get("tag_id") and not r.get("rejected"), r)
child = r["tag_id"]
r = db.db_manage_tag("create", camp, scope="world", kind="skill", phrase="Floating skill")
check("sheet kinds only on characters", r.get("rejected"), r)
r = db.db_manage_tag("create", camp, scope="character", target_id=pc, phrase="Owes Mara a favour", lifespan="arc")
check("plain tag on a character ok", r.get("tag_id"), r)
r = db.db_manage_tag("create", camp, scope="character", target_id="char_nope", phrase="x", lifespan="scene")
check("missing target rejected", r.get("rejected"), r)
r = db.db_manage_tag("create", camp, scope="world", phrase="x", lifespan="forever")
check("bad lifespan rejected", r.get("rejected"), r)

npc = db.db_upsert_character({"campaign_id": camp, "name": "Mara", "concept": "Dockside Fixer"})
check("NPC with just a concept is sketch", npc.get("hydration_status") == "sketch" and npc.get("concept") == "Dockside Fixer", npc)
npc = npc["character_id"]
r = db.db_manage_tag("create", camp, scope="character", target_id=npc, kind="goal", phrase="x")
check("goal/motive/nemesis are PC-only", r.get("rejected"), r)
r = db.db_upsert_character({"character_id": npc, "hydration_status": "full_sheet"})
check("full_sheet refused without skill + frailty", r.get("rejected"), r)
db.db_manage_tag("create", camp, scope="character", target_id=npc, kind="skill", phrase="Knows Everyone")
db.db_manage_tag("create", camp, scope="character", target_id=npc, kind="frailty", phrase="Owes the Harbourmaster")
r = db.db_upsert_character({"character_id": npc, "hydration_status": "full_sheet"})
check("full_sheet allowed with skill + frailty", r.get("hydration_status") == "full_sheet", r)
r = db.db_upsert_character({"character_id": npc, "concept": "Retired Fixer"})
nconcept = [t for t in tags(scope="character", target_id=npc, kind="concept")]
check("concept edit updates the one concept tag", len(nconcept) == 1 and nconcept[0]["phrase"] == "Retired Fixer", nconcept)
r = db.db_manage_tag("lapse", camp, tag_id=nconcept[0]["tag_id"])
left = {t["kind"] for t in tags(scope="character", target_id=npc, status="active")}
check("lapsing a concept leaves the rest of the sheet alone", r.get("lapsed") == 1 and left == {"skill", "frailty"}, (r, left))
check("restore the concept", db.db_manage_tag("restore", camp, tag_id=nconcept[0]["tag_id"]).get("status") == "active")

# generic character / monster: no concept, the name says what it is
r = db.db_upsert_character({"campaign_id": camp, "name": "River Bandit",
                            "sheet": {"skills": ["Crossbow Ambush"], "frailty": "Runs When Outnumbered"}})
check("generic NPC: skills + frailty without a concept -> full_sheet", r.get("hydration_status") == "full_sheet"
      and r.get("concept") is None and not r.get("rejected"), r)
bandit = r["character_id"]
lc = {c_["character_id"]: c_["concept"] for c_ in db.db_list_characters(camp)["characters"]}
check("character(list) shows the name where there's no concept", lc.get(bandit) == "River Bandit", lc)
r = db.db_upsert_character({"campaign_id": camp, "name": "Nameless", "entity_type": "pc",
                            "sheet": {**{k: v for k, v in SHEET.items() if k != "concept"}}})
check("a PC still needs a concept", r.get("rejected") and "concept" in str(r), r)

# --- growth gate: breadth only between scenarios -----------------------------------------
arc = db.db_create_arc(camp, "Arc", "Will Rook get the ship back?", 8, "revenge")["arc_id"]
kit = {"pc_hooks": ["x"], "potential_scenes": [{"sketch": "a", "type": "action"}, {"sketch": "b", "type": "social"},
                                               {"sketch": "c", "type": "explore"}],
       "reveals": [{"reveal_id": f"r{i}", "truth": f"Fact number {i} is true.", "discovery_paths": ["p1", "p2"]} for i in range(6)],
       "key_locations": ["the dock"], "cast": [], "opposition": [{"name": "Voss", "kind": "npc"}],
       "stakes": {"success": "ship", "failure": "no ship"}}
scn = db.db_frame_scenario(arc, "The Job", "A tip arrives", "Can Rook steal the ledger?", kit, "heist")["scenario_id"]
r = db.db_manage_tag("create", camp, scope="character", target_id=pc, kind="skill", phrase="Third Skill")
check("new top-level skill mid-scenario rejected (breadth gate)", r.get("rejected") and "between scenarios" in str(r), r)
r = db.db_manage_tag("create", camp, scope="character", target_id=pc, kind="gear", phrase="Grapnel Gun")
check("new top-level gear mid-scenario rejected", r.get("rejected"), r)
r = db.db_manage_tag("create", camp, scope="character", target_id=pc, kind="skill", phrase="Hears the reactor lie",
                     parent_tag_id=skill["tag_id"])
check("depth growth mid-scenario allowed", r.get("tag_id"), r)

# --- scene tags, boosts, lapse-not-delete --------------------------------------------------
loc = db.db_upsert_location({"campaign_id": camp, "name": "Dock 9", "scale_tier": "site"})["location_id"]
s1 = db.db_frame_scene(scn, loc, "Get in?", [npc], None, elapsed_hours=1)
check("frame_scene returns a scene", s1.get("scene_id"), s1)
sid = s1["scene_id"]
st = db.db_manage_tag("create", camp, scope="scene", target_id=sid, phrase="Fog Over the Water", lifespan="scene")["tag_id"]
bo = db.db_manage_tag("create", camp, scope="scene", target_id=sid, phrase="Guard Distracted", lifespan="boost", origin="roll")["tag_id"]
r = db.db_manage_tag("create", camp, scope="scene", target_id=sid, phrase="Alarm Raised", lifespan="conflict")
check("conflict-lifespan tag refused with no open conflict (Drop 4)", r.get("rejected"), r)
db.db_start_conflict(sid, "challenge", "the alarm brings the dock guard", [{"name": "The Alarm", "resolve": 3}])
cf = db.db_manage_tag("create", camp, scope="scene", target_id=sid, phrase="Alarm Raised", lifespan="conflict")["tag_id"]
arct = db.db_manage_tag("create", camp, scope="arc", target_id=arc, phrase="Voss Is Watching", lifespan="arc")["tag_id"]
hid = db.db_manage_tag("create", camp, scope="world", phrase="The Ledger Is Fake", lifespan="permanent", is_hidden=True)["tag_id"]
r = db.db_manage_tag("consume", camp, tag_id=bo)
check("consume a boost", r.get("status") == "consumed", r)
r = db.db_manage_tag("consume", camp, tag_id=st)
check("only boosts consume", r.get("rejected"), r)

hud = db.db_get_hud_state(camp, sid)
p0 = hud["player_characters"][0]
check("HUD PC carries concept + tag tree + resolve",
      p0.get("concept") == "Salvage Pilot" and p0.get("tags") and (p0.get("resolve") or {}).get("max") == 6,
      {k: p0.get(k) for k in ("concept", "resolve")})
sk = next(t for t in p0["tags"] if t["phrase"] == "Engine Whisperer")
check("HUD tag tree nests depth children", {c["phrase"] for c in sk["children"]} == {"Reads a ship by its hum", "Hears the reactor lie"}, sk)
check("HUD scene_tags: active scene tags only (consumed boost gone)",
      {t["phrase"] for t in hud.get("scene_tags", [])} == {"Fog Over the Water", "Alarm Raised"}, hud.get("scene_tags"))
check("HUD present NPC carries concept", hud["present_npcs"] and hud["present_npcs"][0].get("concept") == "Retired Fixer",
      hud.get("present_npcs"))

ph = db.db_get_player_hud(camp)["hud"]
check("player HUD shows Concept/Skills/Resolve",
      "Salvage Pilot" in ph and "Engine Whisperer" in ph and "Resolve" in ph, ph[:900])
check("player HUD hides hidden tags", "The Ledger Is Fake" not in ph)

gt = db.db_get_tags(camp, scene_id=sid)
check("tag(get) scene view", {t["phrase"] for t in gt.get("tags", [])} == {"Fog Over the Water", "Alarm Raised"}, gt)
gt = db.db_get_tags(camp, scope="character", target_id=pc)
check("tag(get) node view is the PC's tree", gt.get("tags") and gt["tags"][0]["kind"] == "concept", gt)
gt = db.db_get_tags(camp)
check("tag(get) full chart hides hidden by default", "The Ledger Is Fake" not in str(gt) and "Voss Is Watching" in str(gt), gt)
check("tag(get) include_hidden", "The Ledger Is Fake" in str(db.db_get_tags(camp, include_hidden=True)))

r = db.db_resolve_scene(sid, "2027-01-01T12:00:00", "got in", None, "none", "open: ledger not found")
check("resolve_scene ok, no stress handling", not r.get("rejected") and "tags_lapsed" in r, r)
status = {t["tag_id"]: t["status"] for t in tags()}
check("scene tag lapsed, not deleted", status.get(st) == "lapsed", status.get(st))
check("conflict-lifespan tag survives scene close", status.get(cf) == "active", status.get(cf))
check("arc tag survives scene close", status.get(arct) == "active")
check("lapsed_at stamped", all(t["lapsed_at"] for t in tags(status="lapsed")))
check("tag(get) include_lapsed shows them", "Fog Over the Water" in str(db.db_get_tags(camp, include_lapsed=True)))

r = db.db_manage_tag("lapse", camp, tag_id=skill["tag_id"])
check("lapsing a skill lapses its depth children", r.get("lapsed") == 3 and
      all(t["status"] == "lapsed" for t in tags(parent_tag_id=skill["tag_id"])), r)
r = db.db_manage_tag("restore", camp, tag_id=skill["tag_id"])
check("restore brings the skill back", r.get("status") == "active", r)
r = db.db_manage_tag("update", camp, tag_id=child, phrase="Reads any ship by its hum")
check("update refines phrase", r.get("phrase") == "Reads any ship by its hum", r)
r = db.db_manage_tag("remove", camp, tag_id=child)
check("no hard delete action", r.get("rejected") or r.get("error"), r)

# --- scenario end opens the breadth window -------------------------------------------------
r = db.db_resolve_scenario(scn, "completed", "got the ledger",
                           {"threads": [], "secrets": [{"reveal_id": f"r{i}", "disposition": "dropped"} for i in range(6)],
                            "stakes_outcome": "ship"}, "open: Voss remains")
check("scenario(resolve) ok", not r.get("rejected"), r)
check("scenario(resolve) returns a sheet_review for the PC", (r.get("sheet_review") or {}).get("character_id") == pc, r.get("sheet_review"))
check("conflict tag lapsed at scenario end", {t["tag_id"]: t["status"] for t in tags()}.get(cf) == "lapsed")
r = db.db_manage_tag("create", camp, scope="character", target_id=pc, kind="skill", phrase="Third Skill")
check("between scenarios a new top-level skill is allowed", r.get("tag_id"), r)

# --- server exposes the tag tools ---------------------------------------------------------
import server  # noqa: E402
check("tag + relationship tools exist, backed by manage_tag / get_tags / manage_membership",
      all(hasattr(server, n) for n in ("tag", "relationship", "manage_tag", "get_tags", "manage_membership"))
      and server._FAMILIES["tag"]["get"][0] is server.get_tags)

# --- memberships: both directions, members draw on faction tags ------------------------------
M = db.db_manage_membership
led = db.db_upsert_character({"campaign_id": camp, "name": "Iron Ledger", "entity_type": "organization",
                              "sheet": {"concept": "River Moneylenders", "skills": ["Deep Pockets"],
                                        "frailty": "Overextended"}})["character_id"]
db.db_manage_tag("create", camp, scope="character", target_id=led, phrase="LEDGER SECRET", lifespan="permanent", is_hidden=True)
guild = db.db_upsert_character({"campaign_id": camp, "name": "Harbour Guild", "entity_type": "faction"})["character_id"]
check("only a faction/organization can have members", M("add", camp, member_id=bandit, faction_id=npc).get("rejected"))
check("no self-membership", M("add", camp, member_id=led, faction_id=led).get("rejected"))
r = M("add", camp, member_id=npc, faction_id=led, role="fixer")
check("add membership", r.get("result") == "joined" and r["faction_members"][0]["member_id"] == npc, r)
check("member may belong to several factions", M("add", camp, member_id=npc, faction_id=guild).get("result") == "joined")
check("a faction can belong to a faction", M("add", camp, member_id=led, faction_id=guild).get("result") == "joined")
check("loops refused", M("add", camp, member_id=guild, faction_id=led).get("rejected"))
lst = M("list", camp, character_id=npc)
check("list: member -> factions (both), each with drawable tags",
      [f["name"] for f in lst["factions"]] == ["Iron Ledger", "Harbour Guild"]
      and "Deep Pockets" in str(lst["factions"][0]["tags"]) and lst["factions"][0].get("role") == "fixer", lst)
check("list: faction -> members", {m_["member_id"] for m_ in M("list", camp, character_id=led)["members"]} == {npc}, None)
up = db.db_upsert_character({"character_id": led})
check("faction's upsert reply lists members + its own factions", up.get("members") and up.get("factions"), up)
gt = db.db_get_tags(camp, scope="character", target_id=npc)
check("tag(get) node view carries faction_tags, hidden ones only on request",
      "Deep Pockets" in str(gt.get("faction_tags")) and "LEDGER SECRET" not in str(gt), gt.get("faction_tags"))
with db.get_conn() as conn:
    one = [{"character_id": npc, "name": "Mara"}]
    db._attach_character_tags(conn, camp, one)
check("_attach_character_tags adds factions (GM view incl. hidden faction tags)",
      one[0].get("factions") and "LEDGER SECRET" in str(one[0]["factions"]), one[0].get("factions"))
M("add", camp, member_id=pc, faction_id=led, role="debtor")
ph = db.db_get_player_hud(camp)["hud"]
check("player HUD: Faction row + faction tags 'via' (no hidden ones)",
      "Faction       Iron Ledger (debtor)" in ph and "Deep Pockets  (via Iron Ledger)" in ph and "LEDGER SECRET" not in ph, ph)
r = M("end", camp, member_id=npc, faction_id=led)
check("end membership -> former", r.get("status") == "former", r)
lst = M("list", camp, character_id=npc)
check("former kept as history, not in factions", [f["name"] for f in lst["factions"]] == ["Harbour Guild"]
      and lst.get("former_factions") == [{"faction_id": led, "name": "Iron Ledger"}], lst)
check("rejoin reactivates", M("add", camp, member_id=npc, faction_id=led).get("result") == "rejoined")
check("ending a non-membership rejected", M("end", camp, member_id=bandit, faction_id=led).get("rejected"))
# world actor face/members feed the same table
wa = db.db_upsert_world_actor(camp, {"character_id": led, "lane": "rival", "agenda": "Own the river", "face_id": bandit})
check("setting a face makes them a member (role face)", bandit in (wa.get("members") or [])
      and any(m_["member_id"] == bandit and m_.get("role") == "face" for m_ in M("list", camp, character_id=led)["members"]), wa)
r = M("end", camp, member_id=bandit, faction_id=led)
check("ending the face's membership clears face_id", r.get("face_cleared"), r)
wa = db.db_upsert_world_actor(camp, {"character_id": npc, "lane": "rival", "agenda": "Get rich", "members": [bandit]})
with db.get_conn() as conn:
    wrote = conn.execute("SELECT COUNT(*) FROM world_actors WHERE character_id = ?", (npc,)).fetchone()[0]
check("members on a non-faction actor rejected, actor row rolled back", wa.get("rejected") and wrote == 0, (wa, wrote))

# --- barrier is likelihood-shaped, not skill/difficulty ---------------------------------------
loc2 = db.db_upsert_location({"campaign_id": camp, "name": "Dock 10", "scale_tier": "site"})["location_id"]
r = db.db_upsert_connection({"campaign_id": camp, "from_location_id": loc, "to_location_id": loc2, "kind": "path",
                             "barrier": {"description": "Locked gate", "likelihood": "unlikely"}})
check("barrier with likelihood accepted", (r.get("barrier") or {}).get("likelihood") == "unlikely" and "skill" not in (r.get("barrier") or {}), r)
r = db.db_upsert_connection({"campaign_id": camp, "from_location_id": loc, "to_location_id": loc2, "kind": "path",
                             "barrier": {"description": "x", "likelihood": "certain-ish"}})
check("bad barrier likelihood rejected", r.get("rejected"), r)
r = db.db_upsert_connection({"campaign_id": camp, "from_location_id": loc, "to_location_id": loc2, "kind": "path",
                             "barrier": {"description": "x", "difficulty": 2}})
check("unknown barrier key rejected", r.get("rejected") and "difficulty" in str(r), r)

print()
print(f"{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
