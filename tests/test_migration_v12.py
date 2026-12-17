# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""v11 -> v12 upgrade (plain vocabulary): a database built from the shipped v11 schema upgrades in place.

Builds the v11 database from tests/fixtures/schema_v11.sql (the real v11 schema), so the test exercises the real old shape.
"""
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TMP = tempfile.mkdtemp(prefix="facet_m12_")
P = os.path.join(TMP, "v11.db")
os.environ["FACET_DB_PATH"] = P
sys.path.insert(0, ROOT)
failures = []


def check(name, cond, detail: object = ""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


old = open(os.path.join(ROOT, "tests", "fixtures", "schema_v11.sql"), encoding="utf-8").read()
c = sqlite3.connect(P)
c.executescript(old)
c.execute("PRAGMA user_version = 11")
c.execute("INSERT INTO campaigns (campaign_id, title, genre_tone, start_date, current_game_time) "
          "VALUES ('camp_1', 'Old Game', 'pulp', '1920-01-01 08:00', '1920-01-01 08:00')")
c.execute("INSERT INTO arcs (arc_id, campaign_id, title, dramatic_question, arc_aspects_json) "
          "VALUES ('arc_1', 'camp_1', 'A', 'Q?', '[\"Rot\"]')")
c.execute("INSERT INTO scenarios (scenario_id, arc_id, title, inciting_incident, dramatic_question, "
          "scenario_aspects_json) VALUES ('scn_1', 'arc_1', 'S', 'Fire', 'Q?', '[\"Smoke\"]')")
c.execute("INSERT INTO characters (character_id, campaign_id, name, entity_type, hydration_status) "
          "VALUES ('char_a', 'camp_1', 'Sketchy', 'npc', 'aspect_only')")
c.execute("INSERT INTO characters (character_id, campaign_id, name, entity_type, hydration_status) "
          "VALUES ('char_b', 'camp_1', 'Full', 'npc', 'full_sheet')")
c.commit()
c.close()

import db  # noqa: E402
db.init_db(P)
c = sqlite3.connect(P)
check("upgraded to v12", c.execute("PRAGMA user_version").fetchone()[0] == 12)
check("aspect_only became sketch, full_sheet kept",
      dict(c.execute("SELECT character_id, hydration_status FROM characters")) == {"char_a": "sketch", "char_b": "full_sheet"})
check("arc themes column carries the data", c.execute("SELECT arc_themes_json FROM arcs").fetchone()[0] == '["Rot"]')
check("scenario themes column carries the data",
      c.execute("SELECT scenario_themes_json FROM scenarios").fetchone()[0] == '["Smoke"]')
check("no old names anywhere in the stored schema",
      not any("aspect" in (s or "") for (s,) in c.execute("SELECT sql FROM sqlite_master")))
check("foreign keys and integrity clean",
      c.execute("PRAGMA foreign_key_check").fetchall() == [] and c.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
try:
    c.execute("INSERT INTO characters (character_id, campaign_id, name, hydration_status) VALUES ('x', 'camp_1', 'X', 'aspect_only')")
    check("old value now refused by the CHECK", False)
except sqlite3.IntegrityError:
    check("old value now refused by the CHECK", True)
new_default = c.execute("INSERT INTO characters (character_id, campaign_id, name) VALUES ('y', 'camp_1', 'Y') RETURNING hydration_status").fetchone()[0]
check("new rows default to a value the CHECK accepts", new_default in ("sketch", "full_sheet"), new_default)
c.rollback()
c.close()
kit = db.db_get_arc_prep("arc_1")
check("engine reads the upgraded arc kit as arc_themes", kit.get("arc_themes") == ["Rot"], kit)
db.init_db(P)
check("second start is a no-op", sqlite3.connect(P).execute("PRAGMA user_version").fetchone()[0] == 12)

print(f"\n{'ALL PASS' if not failures else str(len(failures)) + ' FAILED'}")
sys.exit(1 if failures else 0)
