# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drop 1: target-shape schema additions + PRAGMA user_version migration runner.

FACET_DB_PATH is set to a temp file BEFORE importing db, so nothing here can touch data/*.db.
Run: .venv/bin/python tests/test_schema_drop1.py
"""
import os
import sqlite3
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="facet_drop1_test_")
os.environ["FACET_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import db  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


def cols(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def raises(conn, sql, params=()):
    try:
        conn.execute(sql, params)
        return False
    except sqlite3.IntegrityError:
        return True


# --- fresh DB: final shape --------------------------------------------------
with db.get_conn() as conn:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for t in ("clocks", "tags", "conflicts", "proposals"):
        check(f"new table {t} exists", t in tables)

    check("clocks columns", {"clock_id", "campaign_id", "scope", "target_id", "kind", "label", "current", "max",
                             "direction", "status", "created_at", "closed_at"} <= cols(conn, "clocks"),
          cols(conn, "clocks"))
    check("tags columns", {"tag_id", "campaign_id", "scope", "target_id", "parent_tag_id", "kind", "phrase",
                           "lifespan", "is_hidden", "status", "lapsed_at", "origin", "created_at"} <= cols(conn, "tags"),
          cols(conn, "tags"))
    check("tags has no free_invokes", "free_invokes" not in cols(conn, "tags"))
    check("conflicts columns", {"conflict_id", "campaign_id", "scenario_id", "opened_scene_id", "kind", "stakes",
                                "lethal", "sides_json", "contest_target", "tally_json", "status", "outcome",
                                "created_at", "closed_at"} <= cols(conn, "conflicts"), cols(conn, "conflicts"))
    check("proposals columns", {"proposal_id", "campaign_id", "kind", "target_id", "payload_json", "displaces_id",
                                "rationale", "status", "created_at", "resolved_at"} <= cols(conn, "proposals"),
          cols(conn, "proposals"))

    check("oracle_tables condition columns", {"scope_type", "scope_value", "trigger_events_json",
                                              "cadence_backstop_scenes", "is_active", "last_rolled_at"}
          <= cols(conn, "oracle_tables"), cols(conn, "oracle_tables"))
    check("oracle_log roll-log columns", {"kind", "scene_id", "category", "trigger_event", "band", "tags_json",
                                          "stakes", "lethal", "conflict_id", "consumed_tag_ids_json", "result_json"}
          <= cols(conn, "oracle_log"), cols(conn, "oracle_log"))
    check("locations.area_tags_json", "area_tags_json" in cols(conn, "locations"))
    check("scenes scene-type columns", {"scene_type", "next_scene_type", "focus_actor_id"} <= cols(conn, "scenes"))
    check("campaigns new columns", {"session_zero_done_at", "lethality", "status"} <= cols(conn, "campaigns"))
    check("characters new columns", {"heat", "status"} <= cols(conn, "characters"))

    # columns formerly added by the deleted _migrate_add_columns pass are now in CREATE TABLE
    check("v5-v10 columns folded into CREATE TABLE",
          {"pending_travel_hours", "day_rhythm_json", "world_clock_hours", "actor_settings_json"} <= cols(conn, "campaigns")
          and {"bookkeeping_note", "question_status", "elapsed_hours", "world_clock_at", "incoming"} <= cols(conn, "scenes")
          and {"arc_question_status", "active_scene_id", "archetype"} <= cols(conn, "scenarios")
          and {"playfield_json", "terrain", "is_entrance"} <= cols(conn, "locations"))

    uv = conn.execute("PRAGMA user_version").fetchone()[0]
    check("user_version stamped to LATEST on fresh DB", uv == db.SCHEMA_VERSION and uv >= 1, uv)

    # defaults + CHECK constraints
    conn.execute("INSERT INTO campaigns (campaign_id, title, genre_tone, start_date, current_game_time) "
                 "VALUES ('c1','T','g','d','t')")
    row = conn.execute("SELECT lethality, status FROM campaigns WHERE campaign_id='c1'").fetchone()
    check("campaign defaults lethality=declared status=active", tuple(row) == ("declared", "active"), tuple(row))
    check("lethality CHECK rejects junk", raises(conn, "UPDATE campaigns SET lethality='brutal' WHERE campaign_id='c1'"))
    check("clock direction CHECK", raises(conn, "INSERT INTO clocks (clock_id,campaign_id,scope,kind,label,current,max,direction) "
                                                "VALUES ('k1','c1','arc','progress','x',0,6,'sideways')"))
    check("clock kind CHECK", raises(conn, "INSERT INTO clocks (clock_id,campaign_id,scope,kind,label,current,max) "
                                           "VALUES ('k2','c1','arc','stress',  'x',0,6)"))
    conn.execute("INSERT INTO clocks (clock_id,campaign_id,scope,kind,label,current,max) VALUES ('k3','c1','arc','progress','x',0,6)")
    r = conn.execute("SELECT direction, status FROM clocks WHERE clock_id='k3'").fetchone()
    check("clock defaults fill/open", tuple(r) == ("fill", "open"), tuple(r))
    check("tags scope CHECK rejects boost-as-scope",
          raises(conn, "INSERT INTO tags (tag_id,campaign_id,scope,phrase,lifespan) VALUES ('t1','c1','boost','x','boost')"))
    check("tags lifespan accepts conflict",
          not raises(conn, "INSERT INTO tags (tag_id,campaign_id,scope,phrase,lifespan) VALUES ('t2','c1','conflict','x','conflict')"))
    check("tags kind CHECK", raises(conn, "INSERT INTO tags (tag_id,campaign_id,scope,phrase,lifespan,kind) "
                                          "VALUES ('t3','c1','character','x','permanent','bogus')"))
    check("proposals kind CHECK accepts lethality_change",
          not raises(conn, "INSERT INTO proposals (proposal_id,campaign_id,kind,payload_json) VALUES ('p1','c1','lethality_change','{}')"))
    check("conflicts kind CHECK", raises(conn, "INSERT INTO conflicts (conflict_id,campaign_id,kind,stakes) VALUES ('x1','c1','duel','s')"))
    check("oracle_log likelihood nullable (table rolls)",
          not raises(conn, "INSERT INTO oracle_log (log_id,campaign_id,question,answer,kind,category) "
                           "VALUES ('l1','c1','hazards','a rockfall','table','hazards')"))

# --- runner: pending migrations run once, in order, then are skipped ----------
ran = []
saved = (db.MIGRATIONS, db.SCHEMA_VERSION)
try:
    db.MIGRATIONS = list(saved[0]) + [(saved[1] + 1, lambda c: ran.append(saved[1] + 1)),
                                      (saved[1] + 2, lambda c: ran.append(saved[1] + 2))]
    db.SCHEMA_VERSION = saved[1] + 2
    db._initialized_db_paths.clear()
    with db.get_conn() as conn:
        uv = conn.execute("PRAGMA user_version").fetchone()[0]
    check("pending migrations ran in order", ran == [saved[1] + 1, saved[1] + 2], ran)
    check("user_version advanced", uv == saved[1] + 2, uv)
    db._initialized_db_paths.clear()
    with db.get_conn() as conn:
        pass
    check("migrations not re-run", ran == [saved[1] + 1, saved[1] + 2], ran)

    # a failing migration rolls back and leaves user_version where it was
    def boom(c):
        c.execute("CREATE TABLE half_done (x)")
        raise RuntimeError("boom")
    db.MIGRATIONS = db.MIGRATIONS + [(saved[1] + 3, boom)]
    db.SCHEMA_VERSION = saved[1] + 3
    db._initialized_db_paths.clear()
    try:
        with db.get_conn() as conn:
            pass
        check("failing migration raises", False)
    except RuntimeError:
        check("failing migration raises", True)
    c = sqlite3.connect(os.environ["FACET_DB_PATH"])
    check("failed migration rolled back", c.execute("SELECT 1 FROM sqlite_master WHERE name='half_done'").fetchone() is None)
    check("user_version unchanged after failure", c.execute("PRAGMA user_version").fetchone()[0] == saved[1] + 2)
    c.close()
finally:
    db.MIGRATIONS, db.SCHEMA_VERSION = saved
    db._initialized_db_paths.clear()

# --- guard: an unstamped DB that already has tables is refused, not silently stamped ---
old = os.path.join(TMP, "old_shape.db")
c = sqlite3.connect(old)
c.execute("CREATE TABLE campaigns (campaign_id TEXT PRIMARY KEY, title TEXT NOT NULL)")
c.commit()
c.close()
try:
    db.init_db(old)
    check("unstamped DB with tables refused", False, "init_db accepted it")
except RuntimeError as e:
    check("unstamped DB with tables refused", "isn't a Facet database" in str(e), str(e))

# --- guard: a pre-baseline schema version has no upgrade path and is refused ---
pre = os.path.join(TMP, "pre_baseline.db")
c = sqlite3.connect(pre)
c.execute("CREATE TABLE campaigns (campaign_id TEXT PRIMARY KEY)")
c.execute(f"PRAGMA user_version = {db.BASELINE_VERSION - 1}")
c.commit()
c.close()
try:
    db.init_db(pre)
    check("pre-baseline DB refused", False, "init_db accepted it")
except RuntimeError as e:
    check("pre-baseline DB refused", "pre-release schema" in str(e), str(e))

print()
print(f"{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
