# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""v12 (Facet, Morgan 2026-12-17): scenario stories + campaign book + signed download links.

- story(source): one resolved scenario's full turn log in scene order, secrets split may_use / hint_only,
  existing story flagged, missing-turn scenes flagged, optional scene range for writing in parts.
- story(save): versioned (a new version per save), multi-part saves append into one version.
- story(get) / story(list) / story(book).
- download links: HMAC-signed token (player + what + expiry); the download app serves only from the
  token's player DB, 404s everything else.

FACET_DB_PATH is set to a temp file BEFORE importing db, so nothing here can touch data/*.db.
Run: .venv/bin/python tests/test_scenario_story.py
"""
import asyncio
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_v12_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["FACET_PUBLIC_URL"] = "https://example.test"
os.environ.pop("FACET_DL_SECRET", None)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import db  # noqa: E402
import dl  # noqa: E402

failures = []
db._roll_scene_type = lambda: (1, "dramatic")


def check(name, cond, detail: object = ""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


SHEET = {"concept": "Salvage Pilot", "skills": ["Engine Whisperer", "Quick Hands"], "gear": ["Battered Skiff", "Cutting Torch"],
         "frailty": "Can't Say No to a Bet", "goal": "Buy back my ship", "motive": "My father's name"}


def sec(rid, truth):
    return {"reveal_id": rid, "truth": truth, "discovery_paths": ["path a", "path b"]}


def kit(prefix):
    return {"pc_hooks": ["Goal: buy back the ship"], "potential_scenes": ["a", "b", "c"],
            "reveals": [sec(f"{prefix}{i}", f"{prefix.upper()} fact {i}: the harbormaster sold the ledger.")
                        for i in range(7)],
            "stakes": {"success": "the ship", "failure": "the ship is scrapped"}}


def run_scenario(arc, title, scenes, resolve=True, reveal=None, carried=None, promoted=None, prefix="s"):
    r = db.db_frame_scenario(arc, title, "a bell at midnight", f"Will {title} end well?", kit(prefix), "build")
    assert "scenario_id" in r, r
    sid = r["scenario_id"]
    scene_ids = []
    for n, (q, turns) in enumerate(scenes):
        sc = db.db_frame_scene(sid, LOC, q, present_npc_ids=[NPC])
        assert "scene_id" in sc, sc
        scene_ids.append(sc["scene_id"])
        for t, (pin, narr) in enumerate(turns):
            db.db_log_story_event(CAMP, sc["scene_id"], 100 * n + t, pin, {"roll": "dice stuff"}, narr)
        db.db_resolve_scene(sc["scene_id"], None, f"Summary of scene {n + 1}.", question_status="answered: yes")
    if reveal:
        db.db_trigger_reveal(CAMP, "scenario", sid, reveal, "found it")
    if resolve:
        prep = db.db_get_scenario_prep(sid)
        secrets = []
        for s in prep["reveals"]:
            if s.get("is_revealed"):
                continue
            d = "carried_forward" if s["reveal_id"] == carried else \
                "promoted_to_arc" if s["reveal_id"] == promoted else "dropped"
            secrets.append({"reveal_id": s["reveal_id"], "disposition": d})
        rr = db.db_resolve_scenario(sid, "completed", f"{title} ended.", {"threads": [], "secrets": secrets,
                                                                          "stakes_outcome": "kept the ship"},
                                    arc_question_status="open: more to do")
        assert not rr.get("rejected"), rr
    return sid, scene_ids


CAMP = db.db_create_campaign("Rust Harbor", "dieselpunk noir")["campaign_id"]
PC = db.db_upsert_character({"campaign_id": CAMP, "name": "Mara Vell", "entity_type": "pc", "sheet": SHEET})["character_id"]
NPC = db.db_upsert_character({"campaign_id": CAMP, "name": "Harbormaster Quill", "entity_type": "npc",
                              "sheet": {"concept": "Crooked Harbormaster", "skills": ["Ledgers"], "frailty": "Greedy"},
                              "hydration_status": "full_sheet"})["character_id"]
LOC = db.db_upsert_location({"campaign_id": CAMP, "name": "The Dry Dock", "scale": "site"}).get("location_id")
ARC = db.db_create_arc(CAMP, "The Ship", "Will Mara get her ship back?", 8, "rise")["arc_id"]

S1, S1_SCENES = run_scenario(ARC, "The Auction", [
    ("Can Mara get into the auction?", [("I bribe the doorman.", "The doorman pockets the coin and looks away."),
                                       ("I find a seat near Quill.", "Quill's ledger sits open on his knee.")]),
    ("Does Quill notice her?", [("I lean over to read the ledger.", "A name she knows: her father's.")]),
    ("Can she get out clean?", []),
], reveal="s0", carried="s1", promoted="s2", prefix="s")
S2, _ = run_scenario(ARC, "The Breakwater", [("Does the storm hit?", [("I tie down the skiff.", "Rain like nails.")])],
                     prefix="t")
S3, _ = run_scenario(ARC, "Open Water", [("Does she leave port?", [("Cast off.", "The harbor falls behind.")])],
                     resolve=False, prefix="u")

# =================================================================================================
# get_story_source
src = db.db_get_story_source(CAMP)
check("default source = latest resolved scenario (not the active one)", src.get("scenario", {}).get("scenario_id") == S2,
      src.get("scenario"))
src = db.db_get_story_source(CAMP, S1)
check("explicit scenario by id", src.get("scenario", {}).get("title") == "The Auction", src.get("scenario"))
check("scenario carries outcome + summary + stakes outcome",
      src["scenario"].get("outcome") == "completed" and src["scenario"].get("scenario_summary") == "The Auction ended."
      and src["scenario"].get("stakes_outcome") == "kept the ship", src["scenario"])
check("pc name + public tags", src.get("pc", {}).get("name") == "Mara Vell"
      and any("Salvage Pilot" in t for t in src["pc"].get("tags", [])), src.get("pc"))
scenes = src.get("scenes", [])
check("three scenes in play order", [s.get("n") for s in scenes] == [1, 2, 3]
      and [s.get("dramatic_question") for s in scenes][0] == "Can Mara get into the auction?", scenes)
check("turns in order with player input + narrative",
      [t["player_input"] for t in scenes[0].get("turns", [])] == ["I bribe the doorman.", "I find a seat near Quill."]
      and scenes[0]["turns"][1]["narrative_text"].startswith("Quill's ledger"), scenes[0].get("turns"))
check("dice/mechanics are not in the source", "dice stuff" not in str(src))
check("scene with no logged turns is flagged", scenes[2].get("no_logged_turns") is True and scenes[2].get("scene_summary")
      and any("scene 3" in w for w in src.get("warnings", [])), (scenes[2], src.get("warnings")))
check("location + cast names in scenes", scenes[0].get("location") == "The Dry Dock"
      and "Harbormaster Quill" in scenes[0].get("present", []), scenes[0])
check("cast list includes the NPC with public tags", any(c.get("name") == "Harbormaster Quill" for c in src.get("cast", [])),
      src.get("cast"))
sec_ = src.get("secrets", {})
may = " ".join(sec_.get("may_use", []))
hint = " ".join(sec_.get("hint_only", []))
check("revealed secret is may_use", "S fact 0" in may and "S fact 0" not in hint, sec_)
check("carried + promoted secrets are hint_only", "S fact 1" in hint and "S fact 2" in hint, sec_)
check("dropped secrets are left out entirely", "S fact 3" not in str(sec_), sec_)
check("no existing story yet", src.get("existing_story") is None, src.get("existing_story"))
check("suggested_parts 1 for a short scenario", src.get("suggested_parts") == 1, src.get("suggested_parts"))
check("source has writing rules pointer", "facet-storyteller" in str(src.get("next_step", "")), src.get("next_step"))

r = db.db_get_story_source(CAMP, S1, from_scene=2, to_scene=3)
check("scene range for parts", [s["n"] for s in r.get("scenes", [])] == [2, 3] and r.get("scene_count") == 3, r.get("scenes"))
r = db.db_get_story_source(CAMP, "the auction")
check("scenario by title, case-insensitive", r.get("scenario", {}).get("scenario_id") == S1, r.get("errors"))
r = db.db_get_story_source(CAMP, "The")
check("ambiguous title refused with candidates", r.get("rejected") and "The Auction" in str(r) and "The Breakwater" in str(r), r)
r = db.db_get_story_source(CAMP, S3)
check("unresolved scenario refused", r.get("rejected") and "not finished" in str(r), r)
r = db.db_get_story_source(CAMP, "nope")
check("unknown scenario refused", r.get("rejected"), r)
camp_empty = db.db_create_campaign("Empty", "x")["campaign_id"]
r = db.db_get_story_source(camp_empty)
check("campaign with no resolved scenario refused", r.get("rejected") and "no finished scenario" in str(r), r)

# =================================================================================================
# save / get / versions
BODY1 = "# The Auction\n\nMara paid the doorman and did not look back.\n\n* * *\n\nThe ledger had her father's name in it."
r = db.db_save_scenario_story(S1, "The Auction", BODY1)
check("save v1", r.get("version") == 1 and r.get("status") == "complete" and r.get("word_count") == 17, r)   # heading + scene-break lines don't count
check("save returns a download link", str(r.get("download_url", "")).startswith("https://example.test/dl/"), r)
g = db.db_get_scenario_story(S1)
check("get current = v1 text", g.get("version") == 1 and g.get("body_markdown") == BODY1 and g.get("versions") == [1], g)
r = db.db_save_scenario_story(S1, "The Auction", "Mara paid the doorman. Quill never saw her.")
check("missing H1 gets the title prepended", r.get("version") == 2, r)
g = db.db_get_scenario_story(S1)
check("v2 is current and starts with its title", g.get("version") == 2 and g["body_markdown"].startswith("# The Auction\n\n"), g)
check("old version still fetchable", db.db_get_scenario_story(S1, version=1).get("body_markdown") == BODY1)
check("unknown version refused", db.db_get_scenario_story(S1, version=9).get("rejected"))
check("no story yet -> clear answer", db.db_get_scenario_story(S2).get("has_story") is False, db.db_get_scenario_story(S2))
r = db.db_save_scenario_story(S3, "Open Water", "x")
check("saving for an unfinished scenario refused", r.get("rejected"), r)
r = db.db_save_scenario_story(S1, "The Auction", "   ")
check("empty body refused", r.get("rejected"), r)
r = db.db_save_scenario_story(S1, "", "text")
check("empty title refused", r.get("rejected"), r)

# multi-part
r = db.db_save_scenario_story(S1, "The Auction (long cut)", "# The Auction (long cut)\n\nPart one text.", part=1, of_parts=2)
check("part 1 of 2 -> in progress, new version", r.get("version") == 3 and r.get("status") == "in_progress"
      and r.get("parts_received") == 1, r)
check("part 1 has no download link yet", not r.get("download_url"), r)
g = db.db_get_scenario_story(S1)
check("current stays v2 while v3 is in progress", g.get("version") == 2 and g.get("in_progress", {}).get("version") == 3, g)
r = db.db_save_scenario_story(S1, "The Auction (long cut)", "Part three?", part=3, of_parts=2)
check("out-of-range part refused", r.get("rejected"), r)
r = db.db_save_scenario_story(S2, "The Breakwater", "orphan part", part=2, of_parts=2)
check("part 2 with no part 1 refused", r.get("rejected") and "part 1" in str(r), r)
r = db.db_save_scenario_story(S1, "The Auction (long cut)", "Part two text.", part=2, of_parts=2)
check("part 2 completes v3", r.get("version") == 3 and r.get("status") == "complete", r)
g = db.db_get_scenario_story(S1)
check("v3 body = parts joined", g.get("version") == 3 and g["body_markdown"] ==
      "# The Auction (long cut)\n\nPart one text.\n\nPart two text." and not g.get("in_progress"), g)
r = db.db_save_scenario_story(S1, "The Auction (long cut)", "late part", part=2, of_parts=2)
check("part for an already-complete version refused", r.get("rejected"), r)
# a fresh part-1 abandons a stale in-progress draft
db.db_save_scenario_story(S2, "The Breakwater", "# The Breakwater\n\nhalf", part=1, of_parts=2)
r = db.db_save_scenario_story(S2, "The Breakwater", "# The Breakwater\n\nRain like nails.")
check("single save while a draft is open -> new complete version, draft dropped",
      r.get("status") == "complete" and not db.db_get_scenario_story(S2).get("in_progress")
      and db.db_get_scenario_story(S2).get("version") == r.get("version"), (r, db.db_get_scenario_story(S2)))
# spoiler guard
r = db.db_save_scenario_story(S1, "The Auction", "# The Auction\n\nS fact 1: the harbormaster sold the ledger. Mara knew.")
check("hint_only truth verbatim -> warning", any("hint" in w and "s1" in w for w in r.get("warnings", [])), r)
src = db.db_get_story_source(CAMP, S1)
check("source now flags the existing story", (src.get("existing_story") or {}).get("version") == 4, src.get("existing_story"))

# =================================================================================================
# list + book
lst = db.db_list_scenario_stories(CAMP)
rows = lst.get("scenarios", [])
check("list = finished scenarios in play order", [x["title"] for x in rows] == ["The Auction", "The Breakwater"], rows)
check("list shows current version + words", rows[0].get("story_version") == 4 and rows[0].get("word_count", 0) > 0, rows[0])
check("unfinished scenario not listed as writable", "Open Water" not in str(rows) and lst.get("unfinished") == ["Open Water"], lst)
book = db.db_build_campaign_book(CAMP)
check("book chapters in order", [c["title"] for c in book.get("chapters", [])] == ["The Auction", "The Breakwater"], book)
check("book link", str(book.get("download_url", "")).startswith("https://example.test/dl/"), book)
md = db._book_markdown(CAMP)
check("book markdown: campaign title, PC, chapter headings, bodies",
      md.startswith("# Rust Harbor") and "Mara Vell" in md and "## Chapter 1: The Auction" in md
      and "## Chapter 2: The Breakwater" in md and "Rain like nails." in md, md[:400])
check("story H1s are not repeated inside the book", "\n# The Auction" not in md, md)
camp3 = db.db_create_campaign("Gaps", "x")["campaign_id"]
db.db_upsert_character({"campaign_id": camp3, "name": "Pell", "entity_type": "pc", "sheet": SHEET})
arc3 = db.db_create_arc(camp3, "A", "Q?", 8, "rise")["arc_id"]
CAMP_SAVE = CAMP
CAMP = camp3
LOC = db.db_upsert_location({"campaign_id": camp3, "name": "Pier", "scale": "site"}).get("location_id")
NPC = db.db_upsert_character({"campaign_id": camp3, "name": "Gull", "entity_type": "npc", "sheet": {"concept": "Dockhand",
                              "skills": ["Rope"], "frailty": "Lazy"}})["character_id"]
G1, _ = run_scenario(arc3, "First", [("q?", [("a", "b")])], prefix="g")
CAMP = CAMP_SAVE
b3 = db.db_build_campaign_book(camp3)
check("book with no stories -> missing listed, no link", b3.get("missing") == ["First"] and not b3.get("download_url")
      and not b3.get("chapters"), b3)

# =================================================================================================
# tokens
tok = db._sign_download({"k": "story", "s": S1, "v": 1})
p = db._verify_download(tok)
check("token round-trip", p and p.get("s") == S1 and p.get("k") == "story", p)
check("tampered token refused", db._verify_download(tok[:-2] + ("AA" if tok[-2:] != "AA" else "BB")) is None)
check("garbage token refused", db._verify_download("not.a.token") is None and db._verify_download("") is None)
old = db._sign_download({"k": "story", "s": S1, "v": 1}, ttl=-1)
check("expired token refused", db._verify_download(old) is None)
secret_file = os.path.join(TMP, ".download_secret")
check("secret file created 0600", os.path.exists(secret_file) and (os.stat(secret_file).st_mode & 0o777) == 0o600)
os.environ["FACET_DL_SECRET"] = "other-secret"
check("token signed with a different secret refused", db._verify_download(tok) is None)
os.environ.pop("FACET_DL_SECRET")
check("same secret again verifies", db._verify_download(tok) is not None)

# =================================================================================================
# download app (ASGI, no network)


def get(path, method="GET"):
    out = {}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
            out["headers"] = {k.decode().lower(): v.decode() for k, v in msg["headers"]}
        elif msg["type"] == "http.response.body":
            out["body"] = out.get("body", b"") + msg.get("body", b"")

    scope = {"type": "http", "method": method, "path": path, "headers": [], "client": ("127.0.0.1", 5555)}
    asyncio.run(dl.app(scope, receive, send))
    return out


url = db.db_get_scenario_story(S1, version=1)["download_url"]
resp = get(url.replace("https://example.test", ""))
check("story download 200 + markdown + attachment", resp.get("status") == 200
      and resp["headers"].get("content-type", "").startswith("text/markdown")
      and 'attachment; filename="the-auction-v1.md"' in resp["headers"].get("content-disposition", "")
      and resp.get("body", b"").decode() == BODY1, resp)
resp = get(book["download_url"].replace("https://example.test", ""))
check("book download 200", resp.get("status") == 200 and resp["body"].decode().startswith("# Rust Harbor")
      and "rust-harbor" in resp["headers"].get("content-disposition", ""), resp.get("status"))
check("bad token 404", get("/dl/abc.def").get("status") == 404)
check("other path 404", get("/mcp").get("status") == 404 and get("/").get("status") == 404)
check("POST refused", get(url.replace("https://example.test", ""), method="POST").get("status") in (404, 405))
check("no-store / nosniff headers", "no-store" in resp["headers"].get("cache-control", "")
      and resp["headers"].get("x-content-type-options") == "nosniff", resp["headers"])

# per-player isolation: a story saved under player A is served only by A's token
tokA = db.set_current_user_id("playerA")
campA = db.db_create_campaign("A's Game", "x")["campaign_id"]
db.db_upsert_character({"campaign_id": campA, "name": "Ada", "entity_type": "pc", "sheet": SHEET})
arcA = db.db_create_arc(campA, "A", "Q?", 8, "rise")["arc_id"]
CAMP_SAVE, LOC_SAVE, NPC_SAVE = CAMP, LOC, NPC
CAMP = campA
LOC = db.db_upsert_location({"campaign_id": campA, "name": "Hut", "scale": "site"}).get("location_id")
NPC = db.db_upsert_character({"campaign_id": campA, "name": "Bo", "entity_type": "npc", "sheet": {"concept": "Goat",
                              "skills": ["Kick"], "frailty": "Hungry"}})["character_id"]
A1, _ = run_scenario(arcA, "Ada's Day", [("q?", [("a", "b")])], prefix="a")
ra = db.db_save_scenario_story(A1, "Ada's Day", "# Ada's Day\n\nOnly Ada's.")
db.reset_current_user_id(tokA)
CAMP, LOC, NPC = CAMP_SAVE, LOC_SAVE, NPC_SAVE
check("player A's story is not in the shared DB", db.db_get_scenario_story(A1).get("rejected")
      or db.db_get_scenario_story(A1).get("has_story") is False, db.db_get_scenario_story(A1))
resp = get(ra["download_url"].replace("https://example.test", ""))
check("A's link serves A's story (player from the token, not a header)", resp.get("status") == 200
      and b"Only Ada's." in resp.get("body", b""), resp)
forged = db._sign_download({"k": "story", "s": A1, "v": 1})   # signed for the shared player (no uid)
check("same scenario id under another player -> 404", get("/dl/" + forged).get("status") == 404)

# rate limit
dl._HITS.clear()
codes = [get("/dl/x.y")["status"] for _ in range(dl.RATE_LIMIT + 2)]
check("rate limit kicks in", codes[-1] == 429 and codes[0] == 404, codes[-3:])
dl._HITS.clear()

# no public url -> path only + note
os.environ.pop("FACET_PUBLIC_URL")
r = db.db_get_scenario_story(S1)
check("no FACET_PUBLIC_URL -> no link, a note instead", not r.get("download_url") and "download" in str(r.get("download_note", "")),
      r)
os.environ["FACET_PUBLIC_URL"] = "https://example.test"

# local (plugin) mode: STORY_DIR set -> .md files on disk instead of links
db.STORY_DIR = os.path.join(TMP, "stories")
r = db.db_get_scenario_story(S1, version=1)
fp = r.get("file_path", "")
check("local mode: story saved as a file, no link", fp and os.path.isfile(fp) and not r.get("download_url"), r)
check("local mode: file holds the story text", fp and open(fp, encoding="utf-8").read() == r.get("body_markdown"), fp)
check("local mode: filed under the campaign's folder", os.path.basename(os.path.dirname(fp)) == "rust-harbor", fp)
with db.get_conn() as _c:
    RUST = _c.execute("SELECT campaign_id FROM campaigns WHERE title = 'Rust Harbor'").fetchone()[0]
b = db.db_build_campaign_book(RUST)
check("local mode: book saved as a file", os.path.isfile(b.get("file_path", ""))
      and open(b["file_path"], encoding="utf-8").read().startswith("# Rust Harbor") and not b.get("download_url"), b)
check("local mode: note says where, not a link", "saved to" in str(b.get("download_note", "")), b)
db.STORY_DIR = None
check("HTTP mode again: links back", str(db.db_get_scenario_story(S1).get("download_url", "")).startswith("https://example.test/dl/"))

print(f"\n{'ALL PASS' if not failures else str(len(failures)) + ' FAILED'}")
sys.exit(1 if failures else 0)
