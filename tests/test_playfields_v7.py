# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""v7 playfield checks. Runs against a throwaway DB - never the live data/ files.

    FACET_DB_PATH is set to a temp file BEFORE importing db, so nothing here can touch data/*.db.
    Run:  .venv/bin/python tests/test_playfields_v7.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_v7_test_")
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


U = db.db_upsert_location
camp = db.db_create_campaign("V7 Test", "grim fantasy")["campaign_id"]
pc = db.db_upsert_character({"campaign_id": camp, "name": "Walker", "entity_type": "pc"})["character_id"]
npc = db.db_upsert_character({"campaign_id": camp, "name": "Guide", "entity_type": "npc"})["character_id"]

# --- playfield declaration + placement validation ---
region = U({"campaign_id": camp, "name": "The Vale", "scale_tier": "region"})
rid = region["location_id"]
check(region["created"] and region["playfield"] is None, "root region created without playfield")
r = U({"campaign_id": camp, "name": "Townsville", "scale_tier": "settlement", "parent_location_id": rid,
       "coord_x": 1, "coord_y": 1})
check(r.get("rejected") and "no playfield" in r["errors"][0], "coords under a non-playfield parent rejected", r)
r = U({"location_id": rid, "playfield": {"unit": "mile", "cell_size": 5, "x_range": [-4, 4], "y_range": [-40, 40]}})
check(r.get("rejected") and "max 61" in " ".join(r["errors"]), "oversized grid rejected", r)
r = U({"location_id": rid, "playfield": {"unit": "parsec", "cell_size": 5, "x_range": [-4, 4], "y_range": [-4, 4]}})
check(r.get("rejected") and "unit" in r["errors"][0], "bad unit rejected", r)
r = U({"location_id": rid, "playfield": {"unit": "mile", "cell_size": 5, "x_range": [-4, 4], "y_range": [-4, 4],
                                         "levels": {"0": "Surface", "-1": "Underdark"}}})
check(r["playfield"]["adjacency"] == "explicit" and r["playfield"]["default_terrain"] == "open",
      "mile playfield defaults: explicit adjacency, open terrain", r.get("playfield"))
r = U({"campaign_id": camp, "name": "Townsville", "scale_tier": "settlement", "parent_location_id": rid})
check(r.get("rejected") and "is a playfield" in r["errors"][0], "unplaced child of playfield rejected", r)
r = U({"campaign_id": camp, "name": "Townsville", "scale_tier": "settlement", "parent_location_id": rid,
       "coord_x": 9, "coord_y": 0})
check(r.get("rejected") and "outside" in r["errors"][0], "out-of-grid cell rejected", r)
r = U({"campaign_id": camp, "name": "Townsville", "scale_tier": "settlement", "parent_location_id": rid,
       "coord_x": 0, "coord_y": 0, "coord_z": 3})
check(r.get("rejected") and "level 3" in r["errors"][0], "undeclared level rejected", r)
town = U({"campaign_id": camp, "name": "Townsville", "scale_tier": "settlement", "parent_location_id": rid,
          "coord_x": 0, "coord_y": 0, "terrain": "urban"})
tid = town["location_id"]
check(town["cell"] == {"x": 0, "y": 0, "z": 0, "level": "Surface"} and town["grid_unit"] == "5 mile/cell",
      "town placed; cell + grid unit reported", town)
check(any("no connection" in w for w in town["warnings"]), "unconnected new location warned", town["warnings"])
keep = U({"campaign_id": camp, "name": "Old Keep", "scale_tier": "site", "parent_location_id": rid,
          "x": 0, "y": 3, "terrain": "hills"})["location_id"]
ford = U({"campaign_id": camp, "name": "Mill Ford", "scale_tier": "site", "parent_location_id": rid,
          "coord_x": 3, "coord_y": 0})["location_id"]
caves = U({"campaign_id": camp, "name": "Deep Caves", "scale_tier": "site", "parent_location_id": rid,
           "coord_x": 0, "coord_y": 3, "coord_z": -1, "terrain": "underground"})["location_id"]

# --- partial update must NOT wipe coords (the pre-v7 bug) ---
r = U({"location_id": keep, "description": "Crumbling walls."})
check(r["cell"]["x"] == 0 and r["cell"]["y"] == 3 and r["terrain"] == "hills", "description-only edit keeps coords/terrain", r)
r = U({"location_id": rid, "playfield": {"x_range": [-2, 2]}})
check(r.get("rejected") and "Mill Ford" in " ".join(r["errors"]), "shrinking grid that strands children rejected", r)
r = U({"location_id": rid, "playfield": None})
check(r.get("rejected"), "removing playfield with placed children rejected", r)

# --- connections ---
c1 = db.db_upsert_connection({"from_location_id": tid, "to_location_id": keep, "kind": "road"})
check(c1["miles"] == 15.0 and c1["on_foot"] == "5.0 h", "road distance from coords (3 cells x 5 mi), 5h on foot", c1)
c1b = db.db_upsert_connection({"from_location_id": keep, "to_location_id": tid, "kind": "road", "description": "King's Road"})
check(c1b["updated_existing"] and c1b["connection_id"] == c1["connection_id"], "reverse pair updates, not duplicates", c1b)
c2 = db.db_upsert_connection({"from_location_id": tid, "to_location_id": ford, "kind": "trail", "terrain": "forest"})
check(c2["on_foot"] == "1.2 travel days (10 h)", "forest trail 15 mi at 1.5 mph = 10h", c2)
c3 = db.db_upsert_connection({"from_location_id": keep, "to_location_id": caves, "kind": "stairs",
                               "barrier": {"description": "Collapsed stair", "likelihood": "Unlikely"}})
check(c3["barrier"]["likelihood"] == "unlikely", "barrier likelihood normalised", c3)
r = db.db_upsert_connection({"from_location_id": keep, "to_location_id": caves, "kind": "stairs",
                              "barrier": {"description": "x", "difficulty": 2}})
check(r.get("rejected"), "barrier with an unknown key (difficulty) rejected", r)
r = db.db_upsert_connection({"from_location_id": keep, "to_location_id": keep, "kind": "road"})
check(r.get("rejected"), "self-connection rejected", r)
r = db.db_upsert_connection({"from_location_id": tid, "to_location_id": ford, "kind": "teleporter"})
check(r.get("rejected") and "kind" in r["errors"][0], "unknown kind rejected", r)

# --- travel: modes + terrain + barriers ---
p = db.db_plan_travel(camp, keep, tid, "foot")
check(p["route_known"] and abs(p["total_hours"] - 5.0) < 0.01 and p["straight_line"]["direction"] == "north",
      "plan foot town->keep 5h, due north", p)
pm = db.db_plan_travel(camp, keep, tid, "mounted")
check(pm["total_hours"] < p["total_hours"], "mounted faster than foot on road", (pm["total_hours"], p["total_hours"]))
pw = db.db_plan_travel(camp, ford, tid, "wagon")
check(pw["route_known"] and abs(pw["total_hours"] - 15.0) < 0.01, "wagon through forest 15 mi at 1 mph = 15h", pw)
r = db.db_travel_to_location(camp, pc, tid)
check(r["moved"] and "starting position" in r.get("note", ""), "first travel sets starting position", r)
r = db.db_travel_to_location(camp, pc, caves)
check(r.get("moved") is False and r.get("blocked_by_barriers"), "travel across barrier refused", r)
hud = db.db_get_hud_state(camp)
check(hud["position"][0]["location_id"] == tid, "refused travel left the PC where they were", hud["position"])
r = db.db_travel_to_location(camp, pc, caves, barriers_resolved=True)
check(r["moved"] and r["location"]["location_id"] == caves, "travel with barriers_resolved moves", r.get("location", {}).get("name"))
check(r["route"]["total_time"] == "5.0 h", "route time = road 5h + stairs 0", r["route"].get("total_time"))

# --- hierarchy: no zero-cost teleport between siblings via the parent ---
lone = U({"campaign_id": camp, "name": "Hermit Hut", "scale_tier": "site", "parent_location_id": rid,
          "coord_x": -3, "coord_y": -3})["location_id"]
p = db.db_plan_travel(camp, lone, tid)
check(p["route_known"] is False and p.get("cross_country_estimate"), "no road -> no route (no teleport via parent) + estimate", p)

# --- grid playfield (zones), levels, implicit adjacency, blocked ---
tav = U({"location_id": tid, "playfield": {"unit": "block", "cell_size": 1, "x_range": [-2, 2], "y_range": [-2, 2]}})
inn = U({"campaign_id": camp, "name": "Inn", "scale_tier": "site", "parent_location_id": tid, "coord_x": 0, "coord_y": 0,
         "playfield": {"unit": "zone", "cell_size": 1, "x_range": [0, 2], "y_range": [0, 1],
                       "levels": {"0": "Ground", "1": "Upstairs"}}})
iid = inn["location_id"]
check(inn["playfield"]["adjacency"] == "grid", "zone playfield defaults to grid adjacency", inn.get("playfield"))
bar = U({"campaign_id": camp, "name": "Taproom", "scale_tier": "room", "parent_location_id": iid, "coord_x": 0, "coord_y": 0})["location_id"]
kit = U({"campaign_id": camp, "name": "Kitchen", "scale_tier": "room", "parent_location_id": iid, "coord_x": 1, "coord_y": 0})["location_id"]
yard = U({"campaign_id": camp, "name": "Yard", "scale_tier": "room", "parent_location_id": iid, "coord_x": 2, "coord_y": 1})["location_id"]
loft = U({"campaign_id": camp, "name": "Loft", "scale_tier": "room", "parent_location_id": iid, "coord_x": 0, "coord_y": 0, "coord_z": 1})["location_id"]
p = db.db_plan_travel(camp, yard, bar)
check(p["route_known"] and p["zones"] == 2 and p["total_hours"] == 0, "grid: taproom->yard 2 zones via kitchen, no hours", p)
p = db.db_plan_travel(camp, loft, bar)
check(p["route_known"] is False, "different level not implicitly adjacent", p)
db.db_upsert_connection({"from_location_id": bar, "to_location_id": loft, "kind": "stairs"})
p = db.db_plan_travel(camp, loft, bar)
check(p["route_known"], "stairs connect levels", p)
db.db_upsert_connection({"from_location_id": bar, "to_location_id": kit, "kind": "blocked"})
p = db.db_plan_travel(camp, kit, bar)
check(p["route_known"] is False or p["zones"] != 1, "blocked cancels implicit adjacency", p)

# --- entrances: go in at an entrance, then move inside ---
U({"location_id": kit, "is_entrance": True})
db.db_remove_connection(db.db_upsert_connection({"from_location_id": bar, "to_location_id": kit, "kind": "blocked"})["connection_id"])
p = db.db_plan_travel(camp, loft, keep)
check(p["route_known"] and [l["to"] for l in p["legs"]][-4:] == ["Inn", "Kitchen", "Taproom", "Loft"],
      "outside -> enter at the entrance (Kitchen) -> Taproom -> stairs -> Loft", p.get("legs"))
p = db.db_plan_travel(camp, keep, loft)
check(p["route_known"] and [l["to"] for l in p["legs"]][:3] == ["Taproom", "Kitchen", "Inn"], "Loft -> out via the entrance", p.get("legs"))
U({"location_id": kit, "is_entrance": False})
db.db_upsert_connection({"from_location_id": bar, "to_location_id": kit, "kind": "blocked"})
# plain container (no playfield): rooms reach each other through it
hall = U({"campaign_id": camp, "name": "Hall", "scale_tier": "room", "parent_location_id": keep})["location_id"]
gate = U({"campaign_id": camp, "name": "Gate", "scale_tier": "room", "parent_location_id": keep})["location_id"]
p = db.db_plan_travel(camp, gate, hall)
check(p["route_known"] and p["total_hours"] == 0, "unplaced rooms of a non-playfield keep connect through it", p)
v = db.db_get_location(hall)
check(any(x["kind"] == "exit" and x["to"] == "Old Keep" for x in v["exits"]) and [n["name"] for n in v["nearby"]] == ["Gate"],
      "unplaced room shows its way out + nearby rooms", v)

# --- cross-playfield routing: inn room -> keep (exit up the hierarchy, then the road) ---
p = db.db_plan_travel(camp, keep, yard, "foot")
check(p["route_known"] and abs(p["total_hours"] - 5.0) < 0.01, "room -> town -> road -> keep routes", p)

# --- frame_scene moves PC + NPCs; HUD position + map ---
arc = db.db_create_arc(camp, "Arc", "Will it hold?", 8, "rise")["arc_id"]
kitp = {"pc_hooks": ["x"], "potential_scenes": ["a", "b", "c"],
        "secrets": [{"truth": f"Fact {i}.", "discovery_paths": ["p", "q"]} for i in range(6)],
        "cast": [], "opposition": [{"name": "Weather", "kind": "environment"}],
        "stakes": {"success": "s", "failure": "f"}}
scn = db.db_frame_scenario(arc, "S", "start", "q?", kitp, "build")["scenario_id"]
db.db_frame_scene(scn, bar, "Can they?", [npc])
hud = db.db_get_hud_state(camp)
pos = hud["position"][0]
check(pos["location_id"] == bar and pos["path"].endswith("Inn > Taproom"), "frame_scene moved the PC; HUD path", pos)
check(any(x["to"] == "Loft" for x in pos["exits"]) and "[" in (pos["gm_map"] or ""), "HUD exits + GM map with here-marker", pos)
loc = db.db_get_location(bar)
check(any(o["character_id"] == npc for o in loc["occupants"]), "frame_scene moved the present NPC", loc["occupants"])

# --- player map hides undiscovered ---
U({"campaign_id": camp, "name": "Secret Cellar", "scale_tier": "room", "parent_location_id": iid, "coord_x": 2,
   "coord_y": 0, "is_discovered": False})
m = db.db_get_map(camp)
check("Secret Cellar" not in m["map"] and "Secret Cellar" not in m["tree"], "player map hides undiscovered", m)
g = db.db_get_map(camp, discovered_only=False)
check("Secret Cellar" in g["map"], "GM map shows undiscovered", g["map"])
check("you are here" in m["map"] and "you are here" in m["tree"], "player map marks position", m)
db.db_travel_to_location(camp, pc, gate)
mk = db.db_get_map(camp, playfield_location_id=rid)["map"]
check("Old Keep (site)  <- you are here (in Gate)" in mk, "unplaced position marked via its placed ancestor", mk)
db.db_travel_to_location(camp, pc, bar)
mr = db.db_get_map(camp, playfield_location_id=rid, level=-1)
check("Deep Caves" in mr["map"] and "Underdark" in mr["map"], "region map at level -1", mr["map"])

# --- promote route ---
pr = db.db_promote_route_to_location(c1["connection_id"], "Will the bandits strike?")
rl = db.db_get_location(pr["new_location_id"])
check(rl["cell"] and rl["cell"]["y"] in (1, 2) and len(rl["exits"]) == 2, "promoted route placed at midpoint with 2 exits", rl)
p = db.db_plan_travel(camp, keep, tid)
check(p["route_known"] and abs(p["total_hours"] - 5.0) < 0.2, "route still ~5h through the promoted node", p)

# --- legacy connections_json migration ---
with db.get_conn() as conn:
    conn.execute("UPDATE locations SET connections_json = ? WHERE location_id = ?",
                 ('[{"to": "%s", "route": "old goat track", "distance_miles": 20}, {"to": "nowhere"}]' % ford, keep))
    conn.execute("UPDATE locations SET connections_json = ? WHERE location_id = ?",
                 ('[{"to_location_id": "%s", "travel_time": "a day"}]' % keep, ford))
rep = db.db_migrate_legacy_connections(camp)
check(rep["converted"] == 1 and rep["merged_reverse"] == 1 and len(rep["skipped"]) == 1, "legacy migration converts/merges/skips", rep)
p = db.db_plan_travel(camp, ford, keep)
check(any(l["kind"] == "trail" and l["miles"] == 20 for l in p["legs"]), "migrated goat track = trail, 20 mi override", p)
rep2 = db.db_migrate_legacy_connections(camp)
check(rep2["converted"] == 0 and rep2["merged_reverse"] == 0, "legacy migration idempotent", rep2)

# --- big grid is windowed around the PC; off-view places listed ---
big = U({"campaign_id": camp, "name": "Wide Downs", "scale_tier": "region",
         "playfield": {"unit": "mile", "cell_size": 2, "x_range": [-5, 5], "y_range": [-30, 30]}})["location_id"]
near = U({"campaign_id": camp, "name": "Near Camp", "scale_tier": "site", "parent_location_id": big, "coord_x": 0, "coord_y": 20})["location_id"]
far = U({"campaign_id": camp, "name": "Far Fort", "scale_tier": "site", "parent_location_id": big, "coord_x": 0, "coord_y": -25})["location_id"]
db.db_travel_to_location(camp, pc, near)
m = db.db_get_map(camp, playfield_location_id=big)["map"]
rows = [l for l in m.splitlines() if l[:4].strip().lstrip("-").isdigit()]
check(len(rows) == 25 and "[A]" in m and "off this view: Far Fort (south, ~90 mile)" in m, "61-row grid cropped to 25 around PC", m)

# --- same-scale sub-region projects onto the parent map ---
sub = U({"campaign_id": camp, "name": "Wild North", "scale_tier": "region", "parent_location_id": big, "coord_x": 2, "coord_y": 10,
         "playfield": {"unit": "mile", "cell_size": 2, "x_range": [-5, 5], "y_range": [-5, 5]}})["location_id"]
U({"campaign_id": camp, "name": "Hill Fort", "scale_tier": "site", "parent_location_id": sub, "coord_x": 1, "coord_y": 3})
m = db.db_get_map(camp, playfield_location_id=big, discovered_only=False)["map"]
check("Hill Fort (site, in Wild North)" in m, "sub-region site drawn on parent map", m)
line13 = [l for l in m.splitlines() if l.startswith("  13 ")]
check(line13 and line13[0][5:].split().count(".") < 11, "projected at parent cell (3,13)", line13)

# --- open adjacency: sparse town sites connect straight-line ---
town2 = U({"campaign_id": camp, "name": "Sparse Town", "scale_tier": "settlement", "parent_location_id": big, "coord_x": -3, "coord_y": 0,
           "playfield": {"unit": "block", "cell_size": 1, "x_range": [-4, 4], "y_range": [-4, 4]}})
check(town2["playfield"]["adjacency"] == "open", "block playfield defaults to open adjacency", town2.get("playfield"))
sq = U({"campaign_id": camp, "name": "Square", "scale_tier": "site", "parent_location_id": town2["location_id"], "coord_x": 0, "coord_y": 0})["location_id"]
dock = U({"campaign_id": camp, "name": "Dock", "scale_tier": "site", "parent_location_id": town2["location_id"], "coord_x": 3, "coord_y": 4})["location_id"]
p = db.db_plan_travel(camp, dock, sq)
check(p["route_known"] and abs(p["total_miles"] - 0.5) < 0.01 and p["legs"][0]["kind"] == "open", "open: square->dock 5 blocks = 0.5 mi direct", p)

# --- legacy unplaced child of a playfield stays editable ---
with db.get_conn() as conn:
    conn.execute("INSERT INTO locations (location_id, campaign_id, parent_location_id, name, scale_tier) VALUES ('loc_legacy', ?, ?, 'Old Shed', 'site')", (camp, big))
r = U({"location_id": "loc_legacy", "description": "Leaky."})
check(not r.get("rejected") and any("unplaced" in w for w in r["warnings"]), "legacy unplaced child editable with warning", r)
r = U({"location_id": "loc_legacy", "coord_x": 9, "coord_y": 0})
check(r.get("rejected"), "placing it still validates bounds", r)

# --- player HUD ("// hud"): fixed, player-safe ---
db.db_upsert_character({"character_id": pc, "sheet": {
    "concept": "Wandering Cartographer", "skills": ["Sharp Eyes", "Fast Talker"], "gear": ["Brass Sextant", "Stubborn Mule"],
    "frailty": "Can't Leave a Blank Map Alone", "goal": "Map the Drowned Coast", "motive": "My mother's lost atlas"}})
T_ = db.db_manage_tag
T_("create", camp, "character", pc, "Owes the Guild a Map", lifespan="permanent")
sc_id = db.db_get_hud_state(camp)["scene"]["scene_id"]
T_("create", camp, "scene", sc_id, "Smoke-Filled Room", lifespan="scene")
T_("create", camp, "scene", sc_id, "Loose Floorboard", lifespan="boost", origin="roll")
T_("create", camp, "scene", sc_id, "SECRET TRAPDOOR", lifespan="scene", is_hidden=True)
T_("create", camp, "character", npc, "Guide Is Winded", lifespan="scene")
U({"campaign_id": camp, "name": "HIDDEN CELLAR", "scale_tier": "room", "parent_location_id": iid, "coord_x": 1, "coord_y": 1,
   "is_discovered": False})
h = db.db_get_player_hud(camp)["hud"]
check("Concept       Wandering Cartographer" in h and "Frailty       Can't Leave a Blank Map Alone" in h, "HUD: concept + frailty", h)
check("Skills        Sharp Eyes" in h and "Brass Sextant" in h and "Goal          Map the Drowned Coast" in h
      and "Nemesis" not in h, "HUD: slots shown, unknown nemesis omitted", h)
check("Resolve [######] 6/6" in h, "HUD: Resolve track", h)
act = h[h.index("ACTIVE TAGS"):h.index("-- MAP")]
check(act.index("Loose Floorboard") < act.index("Smoke-Filled Room") < act.index("Guide Is Winded"),
      "HUD: active tags - boosts first, then scene, then on-character", act)
check("[boost]   Loose Floorboard  (scene)" in act and "(on Guide)" in act and "Owes the Guild a Map  (on Walker)" in act,
      "HUD: boost mark + owner labels", act)
check("SECRET TRAPDOOR" not in h and "HIDDEN CELLAR" not in h, "HUD: no hidden tags / undiscovered places", h)
check("With          Guide" in h and "Taproom" in h and "<- you are here" in h, "HUD: scene + location + map", h)
check(max(len(x) for x in h.splitlines()) <= 80, "HUD: fits 80 columns", max(len(x) for x in h.splitlines()))

# --- tag expiry: lifespans end with their scene / scenario / arc, whatever they're attached to (lapsed, not deleted) ---
T_("create", camp, "character", pc, "Fight Advantage", lifespan="scene")
T_("create", camp, "location", bar, "Spilled Ale Everywhere", lifespan="scene")
T_("create", camp, "character", pc, "Owes the Innkeeper", lifespan="scenario")
T_("create", camp, "world", None, "Long Winter Coming", lifespan="arc")
T_("create", camp, "character", pc, "Keeps His Word", lifespan="permanent")
def phrases(status="active"):
    with db.get_conn() as conn:
        return {r[0] for r in conn.execute("SELECT phrase FROM tags WHERE campaign_id = ? AND status = ?", (camp, status))}
r = db.db_resolve_scene(sc_id, "dusk", "done")
ph = phrases()
check(not ph & {"Fight Advantage", "Spilled Ale Everywhere", "Loose Floorboard", "Guide Is Winded"} and
      {"Owes the Innkeeper", "Long Winter Coming", "Keeps His Word"} <= ph and r["tags_lapsed"] >= 3,
      "resolve_scene lapses every scene-lifespan tag, keeps longer ones", (r, ph))
check({"Fight Advantage", "Spilled Ale Everywhere"} <= phrases("lapsed"), "lapsed tags kept as history", phrases("lapsed"))
T_("create", camp, "character", pc, "Kitted for the Next Fight", lifespan="scene")   # prep between scenes
sc2 = db.db_frame_scene(scn, bar, "Again?", [])["scene_id"]
check("Kitted for the Next Fight" in phrases(), "tag prepared between scenes survives into the next scene", phrases())
check("Kitted for the Next Fight" in db.db_get_player_hud(camp)["hud"], "HUD shows the prepared tag", None)
r = db.db_resolve_scenario(scn, "completed", "summary", {"threads": [], "secrets": [{"reveal_id": f"r{i}", "disposition": "dropped"} for i in range(1, 7)],
                                                          "stakes_outcome": "x"})
ph = phrases()
with db.get_conn() as conn:
    st = conn.execute("SELECT status FROM scenes WHERE scene_id = ?", (sc2,)).fetchone()[0]
check(not r.get("rejected") and st == "resolved" and r["scenes_closed"] == [sc2] and
      not ph & {"Owes the Innkeeper", "Kitted for the Next Fight"} and {"Long Winter Coming", "Keeps His Word"} <= ph,
      "scenario(resolve) closes the open scene + lapses scene & scenario lifespans", (r, st, ph))
r = db.db_resolve_arc(arc, "completed", "arc done", {"threads": [], "long_fuse": [], "stakes_outcome": "x"})
ph = phrases()
check("Long Winter Coming" not in ph and "Keeps His Word" in ph, "arc(resolve) lapses arc lifespans, keeps permanent", (r, ph))

print(f"\n{len(FAILS)} failure(s)")
sys.exit(1 if FAILS else 0)
