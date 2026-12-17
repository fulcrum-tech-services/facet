# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drop 7: scenario(status) (design §22 view 3) and the take-out risk stop
(Morgan 2026-12-16: stop before a roll that could take the PC to Resolve 0, so the player can concede).

FACET_DB_PATH is set to a temp file BEFORE importing db, so nothing here can touch data/*.db.
Run: .venv/bin/python tests/test_status_drop7.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_drop7_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import db  # noqa: E402

failures = []
BANDS = []
_real_draw = db._oracle_draw
db._oracle_draw = lambda lk: BANDS.pop(0) if BANDS else _real_draw(lk)
db._roll_scene_type = lambda: (1, "dramatic")


def check(name, cond, detail: object = ""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


SHEET = {"concept": "Salvage Pilot", "skills": ["Engine Whisperer", "Quick Hands"], "gear": ["Battered Skiff", "Cutting Torch"],
         "frailty": "Can't Say No to a Bet", "goal": "Buy back my ship", "motive": "My father's name"}
THUG = {"concept": "Dock Bruiser", "skills": ["Heavy Hands"], "frailty": "Slow on His Feet"}
KIT = {"pc_hooks": ["x"], "potential_scenes": [{"sketch": "a", "type": "action"}, {"sketch": "b", "type": "social"},
                                               {"sketch": "c", "type": "explore"}],
       "reveals": [{"reveal_id": f"r{i}", "truth": f"Fact number {i} is true.", "discovery_paths": ["p1", "p2"]} for i in range(6)],
       "key_locations": ["the dock"], "cast": [], "opposition": [{"name": "Voss", "kind": "npc"}],
       "stakes": {"success": "ship", "failure": "no ship"}, "plot_threads": ["Who tipped off Voss?", {"item": "The ledger's code"}]}

camp = db.db_create_campaign("Drop7", "noir", "2027-01-01T08:00:00")["campaign_id"]
pc = db.db_upsert_character({"campaign_id": camp, "name": "Rook", "entity_type": "pc", "sheet": SHEET})["character_id"]
thug = db.db_upsert_character({"campaign_id": camp, "name": "Brann", "entity_type": "npc", "sheet": THUG})["character_id"]
dock = db.db_upsert_location({"campaign_id": camp, "name": "Dock", "scale_tier": "site"})["location_id"]

# =================================================================================================
# get_scenario_status
# =================================================================================================
check("no scenario yet -> rejected", db.db_get_scenario_status(campaign_id=camp).get("rejected"))
check("needs an id", db.db_get_scenario_status().get("rejected"))
check("unknown scenario rejected", db.db_get_scenario_status("scen_nope").get("rejected"))
arc = db.db_create_arc(camp, "Arc", "Will Rook get the ship back?", 8, "revenge")["arc_id"]
scn = db.db_frame_scenario(arc, "The Job", "A tip arrives", "Can Rook steal the ledger?", KIT, "heist")["scenario_id"]
s1 = db.db_frame_scene(scn, dock, "Can Rook get aboard?", [thug], None, elapsed_hours=1)["scene_id"]
db.db_resolve_scene(s1, None, "Rook slipped aboard past the night watch.", bookkeeping="none",
                    question_status="open: the ledger is still in the safe")
db.db_advance_clock(1, "got aboard", scope="scenario", target_id=scn)
db.db_trigger_reveal(camp, "scenario", scn, "r0", "overheard on deck")
s2 = db.db_frame_scene(scn, dock, "Can Rook crack the safe?", [thug], None, elapsed_hours=0)["scene_id"]
doom = db.db_create_clock(camp, "scenario", scn, "doom", "The watch changes", 4)
db.db_create_clock(camp, "scene", s2, "custom", "Safe tumblers", 3)
db.db_create_clock(camp, "scene", s1, "custom", "Old scene clock", 2)

st = db.db_get_scenario_status(campaign_id=camp)
check("active scenario resolved from campaign_id", st.get("scenario_id") == scn, st)
check("same as by scenario_id", db.db_get_scenario_status(scn)["scenario_id"] == scn)
check("question + arc", st["dramatic_question"] == "Can Rook steal the ledger?" and
      st["arc"]["dramatic_question"] == "Will Rook get the ship back?", st.get("arc"))
check("progress clock 1/N", st["clock"]["current"] == 1, st.get("clock"))
check("scenes 1 resolved of 2, open scene named", st["scenes"] == {"resolved": 1, "total": 2} and
      st["open_scene"]["scene_id"] == s2 and st["open_scene"]["scene_type"] == "dramatic", st.get("scenes"))
check("last scene summary + question status", st["last_scene"]["summary"].startswith("Rook slipped aboard") and
      st["last_scene"]["question_status"].startswith("open:"), st.get("last_scene"))
labels = sorted(c["label"] for c in st["clocks"])
check("clocks: scenario doom + open scene's, not a closed scene's, not progress", labels == ["Safe tumblers", "The watch changes"], labels)
check("threads", len(st["threads"]) == 2)
check("secrets: 1 revealed, 5 unrevealed (GM view)", st["secrets"]["revealed"] == 1 and len(st["secrets"]["unrevealed"]) == 5 and
      "r0" not in [x["reveal_id"] for x in st["secrets"]["unrevealed"]], st.get("secrets"))
txt = st["text"]
check("text: title, question, progress, summary, now", all(x in txt for x in ("SCENARIO: The Job", "Can Rook steal the ledger?",
                                                                            "Progress: 1/", "Last time: Rook slipped aboard",
                                                                            "Now: Can Rook crack the safe? [dramatic]")), txt)
check("text: clocks + threads", "Clock - The watch changes: 0/4" in txt and "Who tipped off Voss?" in txt and "The ledger's code" in txt, txt)
check("text: NO secrets leak", not any(f"Fact number {i}" in txt for i in range(6)) and "Uncovered so far: 1" in txt, txt)
check("no conflict yet", "open_conflict" not in st and "takeout_risk" not in st)

# =================================================================================================
# take-out risk: stop before a roll that could drop the PC to 0
# =================================================================================================
conf = db.db_start_conflict(s2, "conflict", "Brann drags Rook to Voss", [{"character_id": thug, "resolve": 4}])["conflict_id"]


def alerts():
    return [a for a in db.db_get_hud_state(camp)["gm_alerts"] if a.startswith("STOP BEFORE")]


check("full Resolve -> no risk", alerts() == [], alerts())
BANDS[:] = ["no_but"]
r = db.db_resolve_action(s2, "grab the pipe", "50/50", "he gets a hold", conflict_id=conf)
check("Resolve 5 -> still safe (max take 3)", "takeout_risk" not in r and alerts() == [], r.get("take"))
BANDS[:] = ["no"]
r = db.db_resolve_action(s2, "dodge", "50/50", "he lands one", conflict_id=conf)
check("Resolve 3 -> resolve_action flags it", (r.get("takeout_risk") or {}).get("pc_resolve") == 3 and
      r.get("next", "").startswith("STOP BEFORE THE NEXT ROLL"), r)
al = alerts()
check("GM HUD alert, first in line", al and db.db_get_hud_state(camp)["gm_alerts"][0].startswith("STOP BEFORE") and
      "conflict(concede)" in al[0] and "KILL" not in al[0], al)
st = db.db_get_scenario_status(scn)
check("status carries conflict + risk", st.get("open_conflict", {}).get("conflict_id") == conf and st.get("takeout_risk"), st.get("takeout_risk"))
check("status text shows Resolve tracks", "Rook: Resolve 3/6" in st["text"] and "Brann: Resolve 4/4" in st["text"], st["text"])
check("player HUD has no STOP text", "STOP BEFORE" not in db.db_get_player_hud(camp)["hud"])
db.db_concede_conflict(conf, "pc", "Owes Brann a Favor")
check("concede clears the risk", alerts() == [] and "takeout_risk" not in db.db_get_scenario_status(scn))

# contest: no harm, never a risk
c2 = db.db_start_conflict(s2, "contest", "Brann gets to the boat first", [thug])["conflict_id"]
with db.get_conn() as conn:
    check("contest never flags", db._takeout_risk(conn, camp) is None)
db.db_end_conflict(c2, "abandoned", "both stop")

# lethal: alert says so
with db.get_conn() as conn:
    conn.execute("UPDATE campaigns SET lethality='declared' WHERE campaign_id=?", (camp,))
c3 = db.db_start_conflict(s2, "conflict", "Brann kills Rook", [{"character_id": thug, "resolve": 6}], lethal=True)["conflict_id"]
BANDS[:] = ["no_and"]
r = db.db_resolve_action(s2, "swing wild", "unlikely", "he guts you", conflict_id=c3, lethal=True)
check("lethal risk says KILL", "KILL" in (r.get("takeout_risk") or {}).get("before_next_roll", ""), r.get("takeout_risk"))
BANDS[:] = ["no_and"]
r = db.db_resolve_action(s2, "swing again", "unlikely", "he guts you", conflict_id=c3, lethal=True)
check("taken out -> conflict closed, no stale risk", r.get("pc_death") and "takeout_risk" not in r, list(r))

# =================================================================================================
# begin_turn: the turn marker the proposal gate reads (replaces get_chat_boundary_status)
# =================================================================================================
check("begin_turn unknown campaign rejected", db.db_begin_turn("camp_nope").get("rejected"))
r = db.db_begin_turn(camp)
check("begin_turn stamps, nothing about new chats", r.get("turn_started_at") and "suggested_action" not in r
      and "pending_proposals" not in r, r)
p = db.db_propose_change(camp, "lethality_change", {"lethality": "gritty"}, "the player wants teeth")
pid = p.get("proposal_id")
check("proposal made", pid, p)
check("commit in the same turn refused", db.db_commit_change(pid).get("rejected"))
r = db.db_begin_turn(camp)
check("next turn lists the pending proposal", [x["proposal_id"] for x in r.get("pending_proposals", [])] == [pid]
      and "change(commit)" in r.get("note", ""), r)
c = db.db_commit_change(pid)
check("commit after begin_turn works", not c.get("rejected"), c)
check("old tool gone", not hasattr(db, "db_get_chat_boundary_status"))

# =================================================================================================
# additive (encounter) tables: roll alongside the general tables instead of replacing them
# =================================================================================================
wood = db.db_upsert_location({"campaign_id": camp, "name": "Greywood", "scale_tier": "region", "terrain": "forest"})["location_id"]
crypt = db.db_upsert_location({"campaign_id": camp, "name": "The Crypt", "scale_tier": "site", "parent_location_id": wood,
                               "terrain": "underground"})["location_id"]
vault = db.db_upsert_location({"campaign_id": camp, "name": "Bone Vault", "scale_tier": "room", "parent_location_id": crypt,
                               "terrain": "underground"})["location_id"]
hall = db.db_upsert_location({"campaign_id": camp, "name": "Hall", "scale_tier": "room", "parent_location_id": crypt,
                              "terrain": "underground"})["location_id"]
db.db_upsert_oracle_table(camp, "hazards", ["rockfall", "flood", "fog"])          # starter: complication + travel
db.db_upsert_oracle_table(camp, "sensory_detail", ["smoke", "birdsong", "cold"])  # starter: scene_open + travel
r = db.db_upsert_oracle_table(camp, "forest_encounters",
                              [{"value": "bandits", "weight": 6, "tier": "common"}, {"value": "a wyvern", "weight": 1, "tier": "rare"}],
                              scope_type="terrain", scope_value="forest", trigger_events=["travel"], additive=True)
check("additive flag stored + shown", r.get("additive") is True and r.get("created"), r)
r = db.db_roll_table(camp, location_id=wood, trigger_event="travel")
cats = sorted(x["category"] for x in r["rolls"])
check("forest travel: encounter AND the general travel tables", cats == ["forest_encounters", "hazards", "sensory_detail"], r)
check("both layers named", r["resolved_by"] == "campaign-wide fallback" and "terrain 'forest'" in r.get("additive_by", ""), r)
enc = [x for x in r["rolls"] if x["category"] == "forest_encounters"][0]
check("weighted entry rolls text + tier", enc["result"] in ("bandits", "a wyvern") and enc.get("entry_tier") in ("common", "rare"), enc)
db.db_upsert_oracle_table(camp, "forest_sights", ["a ruined shrine", "elk"], scope_type="terrain", scope_value="forest",
                          trigger_events=["travel"])
r = db.db_roll_table(camp, location_id=wood, trigger_event="travel")
cats = sorted(x["category"] for x in r["rolls"])
check("a NON-additive place table still replaces the general ones", cats == ["forest_encounters", "forest_sights"] and
      "hazards" in r.get("passed_over", []), r)
db.db_retire_oracle_table(camp, "forest_sights")
# dungeon: location-scoped additive covers every room; a room's own additive table beats it
db.db_upsert_oracle_table(camp, "crypt_encounters", ["ghouls", "a lost pilgrim", "rats"], scope_type="location",
                          scope_value=crypt, trigger_events=["scene_open"], additive=True)
db.db_upsert_oracle_table(camp, "vault_encounters", ["the bone king wakes"], scope_type="location",
                          scope_value=vault, trigger_events=["scene_open"], additive=True)
r = db.db_roll_table(camp, location_id=hall, trigger_event="scene_open")
cats = sorted(x["category"] for x in r["rolls"])
check("crypt room: crypt encounters + general scene_open table", cats == ["crypt_encounters", "sensory_detail"], r)
r = db.db_roll_table(camp, location_id=vault, trigger_event="scene_open")
cats = sorted(x["category"] for x in r["rolls"])
check("vault: its own encounter table beats the crypt's", cats == ["sensory_detail", "vault_encounters"] and
      "crypt_encounters" in r.get("passed_over", []), r)
with db.get_conn() as conn:
    h = db._check_tables_hint(conn, camp, "travel", wood)
check("check_tables hint lists both layers", sorted(h["categories"]) == ["forest_encounters", "hazards", "sensory_detail"]
      and h.get("additive_by"), h)
r = db.db_upsert_oracle_table(camp, "forest_encounters", additive=False)
check("additive can be switched off", "additive" not in r and not r.get("rejected"), r)
r = db.db_roll_table(camp, location_id=wood, trigger_event="travel")
check("...and then it replaces the general tables again", [x["category"] for x in r["rolls"]] == ["forest_encounters"], r)

# =================================================================================================
# name styles + generate_names
# =================================================================================================
import random as _rnd
DWARF = ["Thrain", "Borin", "Dagna", "Hulda", "Gimrak", "Bruenna", "Oskar", "Torgga", "Vondal", "Kildrak", "Ragna",
         "Eberk", "Brottor", "Fargrim", "Gardain", "Harbek", "Morgran", "Orsik", "Rurik", "Taklinn", "Artin",
         "Audhild", "Bardryn", "Dagnal", "Diesa", "Eldeth", "Falkrunn", "Gunnloda", "Gurdis", "Helja"]
r = db.db_generate_names(camp)
check("no style -> empty list + how to start", r.get("styles") == [] and "names(style)" in r.get("note", ""), r)
check("too few seeds rejected", db.db_upsert_name_style(camp, "Tiny", seeds=["Ab", "Cd"]).get("rejected"))
check("bad kind rejected", db.db_upsert_name_style(camp, "X", kind="ship", seeds=DWARF).get("rejected"))
r = db.db_upsert_name_style(camp, "Hill Dwarves", "person", "hard consonants, Norse edge", seeds=DWARF[:12])
check("style created, thin-seed warning", r.get("created") and r["seed_count"] == 12 and r.get("warnings"), r)
r = db.db_upsert_name_style(camp, "hill dwarves", append_seeds="\n".join(DWARF[12:] + ["Thrain", "  "]))
check("pasted block appended (case-insensitive key, dupes + blanks dropped)", not r.get("created") and
      r["seed_count"] == 30 and r.get("appended") == 19 and not r.get("warnings"), r)
r = db.db_generate_names(camp, "Hill dwarves", rng=_rnd.Random(1))
names = [c["name"] for c in r["candidates"]]
check("8 candidates, mixed sources", len(names) == 8 and {c["source"] for c in r["candidates"]} >= {"seed", "new"}, r)
check("sounds_like + pick-one note", r.get("sounds_like") and "don't invent" in r["note"])
check("no duplicates", len({db._name_norm(n) for n in names}) == 8, names)
new = [c["name"] for c in r["candidates"] if c["source"] == "new"]
check("new names aren't seeds, are capitalized words", all(n not in DWARF and n[:1].isupper() and n.isalpha() for n in new), new)
db.db_upsert_character({"campaign_id": camp, "name": "Gimrak Stonehand", "entity_type": "npc", "sheet": THUG})
taken_hits = 0
for i in range(30):
    for c in db.db_generate_names(camp, "Hill dwarves", count=12, rng=_rnd.Random(i))["candidates"]:
        if db._name_norm(c["name"]) in ("gimrak", "rook", "brann") or db._name_norm(c["name"]).startswith("gimrak"):
            taken_hits += 1
check("names already in the campaign (incl. one word of a full name) never offered", taken_hits == 0, taken_hits)
with db.get_conn() as conn:
    taken = db._campaign_names(conn, camp)
check("near-miss filter", db._too_close("kaelen", {"kael"}) and db._too_close("bran", {"brann"}) and
      not db._too_close("dagna", {"ragna"}), taken)
r = db.db_generate_names(camp, "Hill dwarves", mode="seed", count=20, rng=_rnd.Random(2))
check("seed mode: only seeds, never a used one", all(c["source"] == "seed" for c in r["candidates"]) and
      "Gimrak" not in [c["name"] for c in r["candidates"]], r)
r = db.db_upsert_name_style(camp, "Shire villages", "place", "English countryside",
                            seeds=["Harrowmere", "Ashby", "Little Bramley", "Coldwater Cross", "Wexley"],
                            parts={"roots": ["Harrow", "Ash", "Thorn", "Wex", "Cold"], "suffixes": ["-mere", "-ford", " Cross"]})
check("place style with parts", r.get("parts") == {"roots": 5, "suffixes": 3}, r)
r = db.db_generate_names(camp, "Shire villages", mode="parts", count=6, rng=_rnd.Random(3))
check("parts mode: compounds, hyphen dropped, space kept", r["candidates"] and all(c["source"] == "parts" and "-" not in c["name"]
      for c in r["candidates"]) and all(c["name"] != "Harrowmere" for c in r["candidates"]), r)
check("bad parts rejected", db.db_upsert_name_style(camp, "Shire villages", parts={"roots": ["A"]}).get("rejected"))
r = db.db_generate_names(camp)
check("no style -> lists styles", sorted(s["style"] for s in r["styles"]) == ["Hill Dwarves", "Shire villages"], r)
check("unknown style rejected with the list", "Hill Dwarves" in db.db_generate_names(camp, "Elves").get("hint", ""))
check("bad mode rejected", db.db_generate_names(camp, "Hill dwarves", mode="weird").get("rejected"))
r = db.db_generate_names(camp, "Hill dwarves", count=99, rng=_rnd.Random(4))
check("count capped at 20", len(r["candidates"]) <= 20, len(r["candidates"]))
src7 = open(os.path.join(os.path.dirname(__file__), "..", "schema.sql")).read()
check("schema.sql has name_styles", "CREATE TABLE IF NOT EXISTS name_styles" in src7)

# player HUD shows the campaign's lethality (a table setting the player agreed to, not a secret)
hud = db.db_get_player_hud(camp)["hud"]
with db.get_conn() as conn:
    _lv = conn.execute("SELECT lethality FROM campaigns WHERE campaign_id = ?", (camp,)).fetchone()[0]
check("player HUD shows the campaign's lethality", any(l.startswith("Lethality") and _lv in l for l in hud.splitlines()), hud[-600:])

# no references to the old engine's game system left in the engine sources
_root = os.path.join(os.path.dirname(__file__), "..")
_banned = "fa" + "te"
for _f in ("db.py", "server.py", "schema.sql", "dl.py"):
    check(f"{_f}: no '{_banned}' references", _banned not in open(os.path.join(_root, _f)).read().lower())
src = open(db.__file__).read() + open(os.path.join(_root, "server.py")).read()
check("server exposes scenario(status)", "def get_scenario_status(" in src and "'status': (get_scenario_status," in src)
check("server exposes begin_turn, not get_chat_boundary_status", "def begin_turn(" in src and "def get_chat_boundary_status(" not in src)

print(f"\n{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
