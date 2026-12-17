# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""v11  (design section 23 + Morgan's decisions 2026-12-17): relationship tags.

- relationship(feel) keeps ONE hidden derived tag on the source in sync with the -5..+5 disposition band
  ("Wary of Rook"); a tag write only on a band crossing; the reply lists the source's other plain tags for review.
- relationship(stance) does the same for stances (option A): "At war with the Guild" on the from side.
- derived tags (origin relationship / stance) can't be hand-edited, lapsed, restored, or parented under.
- character(upsert) requires disposition_to_pc when the MCP tool creates a non-PC and a PC exists.
- resolve_scene relationship_shifts; get_hud_state cast bands + alert; relationship(list);
  faction tags reach a roll through the target side's memberships.

FACET_DB_PATH is set to a temp file BEFORE importing db, so nothing here can touch data/*.db.
Run: .venv/bin/python tests/test_relationships_v11.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_v11_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import db  # noqa: E402

failures = []
db._roll_scene_type = lambda: (1, "dramatic")


def check(name, cond, detail: object = ""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


def tags_of(cid, status="active"):
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM tags WHERE target_id = ? AND status = ? ORDER BY created_at, rowid", (cid, status))]


def char_named(name):
    with db.get_conn() as conn:
        r = conn.execute("SELECT character_id FROM characters WHERE name = ?", (name,)).fetchone()
        return r[0] if r else None


SHEET = {"concept": "Salvage Pilot", "skills": ["Engine Whisperer", "Quick Hands"], "gear": ["Battered Skiff", "Cutting Torch"],
         "frailty": "Can't Say No to a Bet", "goal": "Buy back my ship", "motive": "My father's name"}
THUG = {"concept": "Dock Bruiser", "skills": ["Heavy Hands"], "frailty": "Slow on His Feet"}
KIT = {"pc_hooks": ["x"], "potential_scenes": [{"sketch": "a", "type": "action"}, {"sketch": "b", "type": "social"},
                                               {"sketch": "c", "type": "explore"}],
       "reveals": [{"reveal_id": f"r{i}", "truth": f"Fact number {i} is true.", "discovery_paths": ["p1", "p2"]} for i in range(6)],
       "key_locations": ["the dock"], "cast": [], "opposition": [{"name": "Voss", "kind": "npc"}],
       "stakes": {"success": "ship", "failure": "no ship"}}
UR = db.db_update_relationship
UC = db.db_upsert_character

# =================================================================================================
# band math
# =================================================================================================
check("bands", [db._disposition_band(s) for s in range(-5, 6)] ==
      ["hostile", "resents", "resents", "wary", "wary", None, "friendly", "friendly", "trusts", "trusts", "devoted"])

camp = db.db_create_campaign("V11", "noir", "2027-01-01T08:00:00")["campaign_id"]
# no PC yet: a non-PC can be created without a disposition even when required
early = UC({"campaign_id": camp, "name": "Old Hermit", "entity_type": "npc"}, require_disposition=True)
check("no PC yet -> disposition not required", early.get("character_id") and not early.get("rejected"), early)
pc = UC({"campaign_id": camp, "name": "Rook", "entity_type": "pc", "sheet": SHEET})["character_id"]

# =================================================================================================
# seeding (decision 4)
# =================================================================================================
r = UC({"campaign_id": camp, "name": "Brann", "entity_type": "npc", "sheet": THUG}, require_disposition=True)
check("create non-PC without disposition_to_pc -> rejected", r.get("rejected") and "disposition_to_pc" in str(r), r)
check("rejected create wrote nothing", not char_named("Brann"))
r = UC({"campaign_id": camp, "name": "Brann", "entity_type": "npc", "sheet": THUG, "disposition_to_pc": 9}, require_disposition=True)
check("disposition_to_pc out of range -> rejected", r.get("rejected"), r)
r = UC({"campaign_id": camp, "name": "Brann", "entity_type": "npc", "sheet": THUG, "disposition_to_pc": -2},
       require_disposition=True)
thug = r.get("character_id")
check("create with disposition_to_pc -2", thug and r.get("toward_pc", {}).get("band") == "wary", r)
check("seed minted 'Wary of Rook' hidden permanent origin relationship",
      [(t["phrase"], t["is_hidden"], t["lifespan"], t["origin"]) for t in tags_of(thug) if t["kind"] == "tag"] ==
      [("Wary of Rook", 1, "permanent", "relationship")], tags_of(thug))
r = UC({"campaign_id": camp, "name": "Mara", "entity_type": "npc", "disposition_to_pc": 0}, require_disposition=True)
mara = r["character_id"]
check("explicit 0 accepted, row written, no tag", r.get("toward_pc", {}).get("score") == 0 and not tags_of(mara), r)
check("internal callers needn't seed", UC({"campaign_id": camp, "name": "Clerk", "entity_type": "npc"}).get("character_id"))
r = UC({"campaign_id": camp, "character_id": thug, "disposition_to_pc": 3})
check("disposition_to_pc on update when one exists -> rejected (use relationship(feel))",
      r.get("rejected") and "relationship(feel)" in str(r), r)
clerk = char_named("Clerk")
r = UC({"campaign_id": camp, "character_id": clerk, "disposition_to_pc": 1})
check("disposition_to_pc on update seeds when none exists", r.get("toward_pc", {}).get("band") == "friendly", r)
guild = UC({"campaign_id": camp, "name": "the Guild", "entity_type": "faction", "disposition_to_pc": -5},
           require_disposition=True)
check("factions seed too", guild.get("toward_pc", {}).get("band") == "hostile" and
      tags_of(guild["character_id"])[0]["phrase"] == "Hostile to Rook", guild)
guild = guild["character_id"]
hollow = UC({"campaign_id": camp, "name": "the Hollow", "entity_type": "faction", "disposition_to_pc": 0})["character_id"]

# =================================================================================================
# band sync (section 23)
# =================================================================================================
db.db_manage_tag("create", campaign_id=camp, scope="character", target_id=thug, phrase="Owes Rook a favor", lifespan="permanent")
db.db_manage_tag("create", campaign_id=camp, scope="character", target_id=thug, phrase="Afraid of the dark", lifespan="permanent")
before = tags_of(thug)
r = UR(camp, thug, pc, "character", -1, "snapped at")
check("-2 -1 -> -3 crosses wary->resents", r.get("disposition_score") == -3 and r.get("band_changed") ==
      {"from": "wary", "to": "resents"}, r)
check("old derived tag lapsed, new one minted",
      [t["phrase"] for t in tags_of(thug, "lapsed")] == ["Wary of Rook"] and
      "Resents Rook" in [t["phrase"] for t in tags_of(thug)], (tags_of(thug), tags_of(thug, "lapsed")))
rev = sorted(t["phrase"] for t in r.get("tags_for_review", []))
check("tags_for_review = other plain tags, not sheet slots or derived", rev == ["Afraid of the dark", "Owes Rook a favor"], rev)
check("next_step tells the GM to settle them this turn", "still hold" in r.get("next_step", ""), r.get("next_step"))
n_before = len(tags_of(thug)) + len(tags_of(thug, "lapsed"))
r = UR(camp, thug, pc, "character", -1, "")
check("same band (-3 -> -4): no band_changed, no review, no tag write",
      r.get("disposition_score") == -4 and not r.get("band_changed") and not r.get("tags_for_review") and
      len(tags_of(thug)) + len(tags_of(thug, "lapsed")) == n_before, r)
check("current tag still reported", r.get("tag") == "Resents Rook", r)
r = UR(camp, thug, "pc", None, 4, "saved his life")
check("'pc' alias + inferred target_type; score 0 lapses, no new tag",
      r.get("disposition_score") == 0 and r.get("band_changed") == {"from": "resents", "to": None} and
      not any(t["origin"] == "relationship" for t in tags_of(thug)), r)
r = UR(camp, thug, pc, "character", 20, "")
check("clamped to +5 devoted", r.get("disposition_score") == 5 and r.get("tag") == "Devoted to Rook", r)
check("one active derived tag at a time",
      sum(t["origin"] == "relationship" for t in tags_of(thug)) == 1, tags_of(thug))
check("hand-written tags survive crossings", {"Owes Rook a favor", "Afraid of the dark"} <=
      {t["phrase"] for t in tags_of(thug)})
check("unknown source rejected", UR(camp, "char_nope", pc, "character", 1, "").get("rejected"))
check("unknown target rejected", UR(camp, thug, "char_nope", "character", 1, "").get("rejected"))
check("bad target_type rejected", UR(camp, thug, pc, "planet", 1, "").get("rejected"))
dock = db.db_upsert_location({"campaign_id": camp, "name": "the Dock", "scale_tier": "site"})["location_id"]
r = UR(camp, thug, dock, None, -2, "got beaten there")
check("location target: inferred, tag names the place", r.get("tag") == "Wary of the Dock", r)
r = UR(camp, thug, hollow, None, 3, "")
check("faction target inferred", r.get("target_type") == "faction" and r.get("tag") == "Trusts the Hollow", r)

# =================================================================================================
# guards
# =================================================================================================
dtag = next(t for t in tags_of(thug) if t["phrase"] == "Devoted to Rook")
for action, kw in [("update", {"phrase": "x"}), ("lapse", {}), ("consume", {})]:
    g = db.db_manage_tag(action, campaign_id=camp, tag_id=dtag["tag_id"], **kw)
    check(f"manage_tag {action} on a derived tag -> rejected", g.get("rejected") and "relationship(feel)" in str(g), g)
lapsed = tags_of(thug, "lapsed")[0]
g = db.db_manage_tag("restore", campaign_id=camp, tag_id=lapsed["tag_id"])
check("restore of a lapsed derived tag -> rejected", g.get("rejected"), g)
g = db.db_manage_tag("create", campaign_id=camp, scope="character", target_id=thug, phrase="Took a bullet for Rook", lifespan="permanent",
                     parent_tag_id=dtag["tag_id"])
check("can't parent a hand-written tag under a derived one", g.get("rejected") and "top-level" in str(g), g)
g = db.db_manage_tag("create", campaign_id=camp, scope="character", target_id=thug, phrase="x", origin="relationship")
check("origin relationship not hand-settable", g.get("rejected"), g)

# =================================================================================================
# stances (option A)
# =================================================================================================
db.db_manage_tag("create", campaign_id=camp, scope="character", target_id=guild, phrase="Tolls waived for the Hollow", lifespan="permanent")
r = db.db_set_actor_relation(camp, guild, hollow, "trading", "tolls waived on the river road", "")
check("stance tag minted on from side", "Trades with the Hollow" in [t["phrase"] for t in tags_of(guild)] and
      next(t for t in tags_of(guild) if t["phrase"] == "Trades with the Hollow")["origin"] == "stance", tags_of(guild))
r = db.db_set_actor_relation(camp, guild, hollow, "at_war", "", "the ambush at the ford")
st = r.get("stance_tags") or []
check("stance change reports the swap + review list", any(s.get("character_id") == guild and s.get("tag") == "At war with the Hollow"
      and s.get("stance_changed") == {"from": "trading", "to": "at_war"} and
      "Tolls waived for the Hollow" in [x["phrase"] for x in s.get("tags_for_review", [])] for s in st), r)
check("stance next_step asks for review", "still hold" in r.get("next_step", ""), r.get("next_step"))
check("old stance tag lapsed", "Trades with the Hollow" in [t["phrase"] for t in tags_of(guild, "lapsed")])
check("disposition band tag on guild untouched by stance change",
      "Hostile to Rook" in [t["phrase"] for t in tags_of(guild)])
r = db.db_set_actor_relation(camp, guild, hollow, "neutral", "", "peace")
check("neutral = no stance tag", not any(t["origin"] == "stance" for t in tags_of(guild)), tags_of(guild))
r = db.db_set_actor_relation(camp, guild, hollow, "rival", "", "", mutual=True)
check("mutual: both sides get a tag", "Rivals the Hollow" in [t["phrase"] for t in tags_of(guild)] and
      "Rivals the Guild" in [t["phrase"] for t in tags_of(hollow)], (tags_of(guild), tags_of(hollow)))
stag = next(t for t in tags_of(guild) if t["origin"] == "stance")
g = db.db_manage_tag("update", campaign_id=camp, tag_id=stag["tag_id"], phrase="x")
check("tag on a stance tag -> rejected, names relationship(stance)", g.get("rejected") and "relationship(stance)" in str(g), g)
r = db.db_set_actor_relation(camp, guild, hollow, "rival", "", "")
check("same stance re-set: no swap, no review", not any(s.get("stance_changed") for s in (r.get("stance_tags") or [])), r)

# =================================================================================================
# list_relationships
# =================================================================================================
lr = db.db_list_relationships(camp, thug)
srcs = {(x["source"], x["target"], x["band"], x["tag"]) for x in lr["relationships"]}
check("relationship(list): dispositions with names, bands, tags",
      ("Brann", "Rook", "devoted", "Devoted to Rook") in srcs and ("Brann", "the Dock", "wary", "Wary of the Dock") in srcs, lr)
lr = db.db_list_relationships(camp, guild)
check("relationship(list): stances alongside", any(s["from"] == "the Guild" and s["to"] == "the Hollow" and
      s["stance"] == "rival" and s["tag"] == "Rivals the Hollow" for s in lr["stances"]) and
      any(x["target"] == "Rook" and x["score"] == -5 for x in lr["relationships"]), lr)
check("relationship(list) 'pc' alias = both directions", any(x["target_id"] == pc for x in db.db_list_relationships(camp, "pc")["relationships"]))
check("relationship(list) whole campaign", len(db.db_list_relationships(camp)["relationships"]) >= 6)
check("relationship(list) unknown entity rejected", db.db_list_relationships(camp, "char_nope").get("rejected"))

# =================================================================================================
# HUD (decision 7) + legacy alert + resolve_scene shifts (decision 5) + reach (decision 8)
# =================================================================================================
db.db_manage_membership("add", camp, member_id=mara, faction_id=guild, role="enforcer")
arc = db.db_create_arc(camp, "Arc", "Will Rook get the ship back?", 8, "revenge")["arc_id"]
scn = db.db_frame_scenario(arc, "The Job", "A tip arrives", "Can Rook steal the ledger?", KIT, "heist")["scenario_id"]
hermit = early["character_id"]
s1 = db.db_frame_scene(scn, dock, "Can Rook get aboard?", [thug, mara, hermit], None, elapsed_hours=1)["scene_id"]
hud = db.db_get_hud_state(camp)
cast = {n["character_id"]: n for n in hud.get("present_npcs", [])}
check("HUD cast shows band toward the PC", cast.get(thug, {}).get("toward_pc") == {"score": 5, "band": "devoted"} and
      cast.get(mara, {}).get("toward_pc") == {"score": 0, "band": None}, cast)
alerts = " ".join(str(a) for a in hud.get("gm_alerts", []))
check("legacy NPC with no disposition -> GM alert", "Old Hermit" in alerts and "relationship(feel)" in alerts, hud.get("gm_alerts"))
check("seeded NPCs not alerted", "Brann has no disposition" not in alerts)

# reach: the Guild's tag reaches a roll against its enforcer Mara, though Rook isn't a member
gtag = next(t for t in tags_of(guild) if t["phrase"] == "Hostile to Rook")
ra = db.db_resolve_action(s1, "Talk Mara down", "even", "she calls the Guild", tags_considered=[gtag["tag_id"]])
w = " ".join(str(x) for x in ra.get("warnings", []))
check("faction tag reaches through a scene NPC's membership (no out-of-reach warning)",
      not ra.get("rejected") and "Hostile to Rook" not in w and gtag["tag_id"] not in w, ra)
dtag = next(t for t in tags_of(thug) if t["origin"] == "relationship" and t["phrase"] == "Devoted to Rook")
check("hidden derived tag usable in a roll", not db.db_resolve_action(s1, "Ask Brann for cover", "likely", "he balks",
      tags_considered=[dtag["tag_id"]]).get("rejected"))

bad = db.db_resolve_scene(s1, None, "Rook got aboard.", bookkeeping="none", question_status="answered: Rook is aboard",
                          relationship_shifts=[{"character_id": mara, "delta": 2}])
check("shift without why -> rejected, scene stays open", bad.get("rejected") and
      (db.db_get_hud_state(camp).get("scene") or {}).get("status") == "active", bad)
bad = db.db_resolve_scene(s1, None, "Rook got aboard.", bookkeeping="none", question_status="answered: Rook is aboard",
                          relationship_shifts=[{"character_id": mara, "delta": 2, "why": "x"},
                                               {"character_id": "char_nope", "delta": 1, "why": "y"}])
check("one bad shift rejects all (nothing applied)", bad.get("rejected") and
      db.db_list_relationships(camp, mara)["relationships"][0]["score"] == 0, bad)
db.db_manage_tag("create", campaign_id=camp, scope="character", target_id=mara, phrase="Paid to look away", lifespan="permanent")
rs = db.db_resolve_scene(s1, None, "Rook got aboard.", bookkeeping="none", question_status="answered: Rook is aboard",
                         relationship_shifts=[{"character_id": mara, "delta": 2, "why": "Rook covered for her"},
                                              {"source_id": thug, "target_id": mara, "delta": -1, "why": "jealous"}])
rels = rs.get("relationships") or []
check("resolve_scene applied shifts", not rs.get("rejected") and len(rels) == 2 and
      rels[0].get("band_changed") == {"from": None, "to": "friendly"} and rels[1].get("tag") == "Wary of Mara", rs)
check("crossing at close surfaces tags_for_review + next_step",
      "Paid to look away" in [t["phrase"] for t in rels[0].get("tags_for_review", [])] and "still hold" in rs.get("next_step", ""),
      rs.get("next_step"))

print(f"\n{'ALL PASS' if not failures else str(len(failures)) + ' FAILED'}")
sys.exit(1 if failures else 0)
