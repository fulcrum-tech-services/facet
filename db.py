# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""SQLite data-access layer for the Facet MCP server.

Keeps all SQL in one place; server.py just wraps these as MCP tools.
Each public function opens its own short-lived connection (fine for a
single-player hobby app under SQLite + WAL; revisit if concurrency ever matters).
"""
import base64
import contextvars
import hashlib
import hmac
import secrets as _secrets
import time as _time
import heapq
import json
import math
import re
import textwrap
import os
import random
import sqlite3
import textwrap as _tw
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

# Settings were named SOLORPG_* before the project was renamed Facet; the old names still work.
for _k in [k for k in os.environ if k.startswith("SOLORPG_")]:
    os.environ.setdefault("FACET_" + _k[len("SOLORPG_"):], os.environ[_k])

_DATA_DIR = os.path.join(os.path.dirname(__file__), "data")


def _default_db_path() -> str:
    """HTTP mode's shared database. Before the rename it was data/solorpg.db - keep using it if it's there."""
    legacy = os.path.join(_DATA_DIR, "solorpg.db")
    return legacy if os.path.exists(legacy) else os.path.join(_DATA_DIR, "facet.db")


DB_PATH = os.environ.get("FACET_DB_PATH") or _default_db_path()
SCHEMA_PATH = os.path.join(os.path.dirname(__file__), "schema.sql")

# Per-LibreChat-account database isolation. server.py's ASGI middleware reads the
# X-LibreChat-User-Id header (LibreChat substitutes {{LIBRECHAT_USER_ID}} into it per the
# mcpServers.facet.headers config in librechat.yaml) and sets this contextvar once per
# inbound HTTP request, before any tool runs. FastMCP calls sync tool functions inline in the
# same coroutine (never via a thread pool - confirmed in mcp/server/fastmcp/utilities/
# func_metadata.py's call_fn_with_arg_validation), so a plain contextvars.ContextVar set in
# ASGI middleware is reliably visible here with no thread/task boundary to cross.
# No header present (e.g. local/dev use with no LibreChat user-id forwarding configured, or a
# bare MCP client) falls back to the original single shared DB_PATH - unchanged behavior.
_current_user_id: "contextvars.ContextVar[str | None]" = contextvars.ContextVar(
    "facet_current_user_id", default=None
)
_initialized_db_paths: set = set()


def set_current_user_id(user_id):
    """Call once per inbound HTTP request, before any tool executes. Returns a token for
    reset_current_user_id so the value never leaks into the next request this process handles."""
    return _current_user_id.set(user_id)


def reset_current_user_id(token) -> None:
    _current_user_id.reset(token)


def _safe_user_id_fragment(raw: str) -> str:
    cleaned = "".join(c for c in raw if c.isalnum() or c in "_-")
    return cleaned[:64] or "unknown"


def _resolve_db_path() -> str:
    uid = _current_user_id.get()
    if not uid:
        return DB_PATH
    folder, frag = os.path.dirname(DB_PATH), _safe_user_id_fragment(uid)
    legacy = os.path.join(folder, f"solorpg_user_{frag}.db")  # pre-rename per-player file: keep using it
    return legacy if os.path.exists(legacy) else os.path.join(folder, f"facet_user_{frag}.db")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


# Schema versioning. schema.sql is always the CURRENT shape: a fresh DB is created from it and stamped
# PRAGMA user_version = SCHEMA_VERSION with no migrations run. A DB stamped lower runs each pending
# MIGRATIONS step in order, each in its own transaction, bumping user_version as it goes. Add a step as
# (SCHEMA_VERSION + 1, fn(conn)), bump SCHEMA_VERSION, AND update schema.sql to the same end shape.
# Never edit a step that has shipped. BASELINE_VERSION is the oldest schema this build can upgrade:
# databases from before it have no upgrade path and are refused rather than half-converted.
BASELINE_VERSION = 11
SCHEMA_VERSION = 12


def _m12_plain_vocabulary(conn) -> None:
    """v12: the last borrowed game-system names leave the stored schema. arcs.arc_aspects_json -> arc_themes_json,
    scenarios.scenario_aspects_json -> scenario_themes_json, characters.hydration_status 'aspect_only' -> 'sketch'.
    The CHECK constraint can't be altered, so characters is rebuilt (SQLite's documented table rebuild; this
    connection has foreign keys off). Its DDL is derived from the live table, never read from schema.sql."""
    conn.execute("ALTER TABLE arcs RENAME COLUMN arc_aspects_json TO arc_themes_json")
    conn.execute("ALTER TABLE scenarios RENAME COLUMN scenario_aspects_json TO scenario_themes_json")
    ddl = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='characters'").fetchone()[0]
    # DDL text differs between databases (defaults, comments), so swap the value wherever it appears and drop
    # the stale comments, then insist the CHECK came out right.
    new = re.sub(r"--[^\n]*", "", ddl).replace("aspect_only", "sketch")
    if not re.search(r"CHECK\s*\(\s*hydration_status\s+IN\s*\(\s*'sketch'\s*,\s*'full_sheet'\s*\)\s*\)", new):
        raise RuntimeError("v12: characters.hydration_status CHECK not in a known shape; nothing changed")
    new = re.sub(r"CREATE TABLE (IF NOT EXISTS )?\"?characters\"?", "CREATE TABLE characters_v12", new, count=1)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(characters)")]
    sel = ", ".join("CASE WHEN hydration_status = 'aspect_only' THEN 'sketch' ELSE hydration_status END"
                    if c == "hydration_status" else c for c in cols)
    idx = [r[0] for r in conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='characters' "
                                      "AND sql IS NOT NULL")]
    conn.execute(new)
    conn.execute(f"INSERT INTO characters_v12 ({', '.join(cols)}) SELECT {sel} FROM characters")
    conn.execute("DROP TABLE characters")
    conn.execute("ALTER TABLE characters_v12 RENAME TO characters")
    for q in idx:
        conn.execute(q)


MIGRATIONS: list = [(12, _m12_plain_vocabulary)]  # [(version, fn(conn)), ...]


def init_db(db_path: str = DB_PATH) -> None:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, isolation_level=None)  # explicit BEGIN/COMMIT below
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                raise RuntimeError(
                    f"{db_path} already has tables but no schema version: it isn't a Facet database. "
                    "Point FACET_DB_PATH at a Facet database or a new file.")
            with open(SCHEMA_PATH, "r") as f:
                conn.executescript(f.read())
            conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")
            return
        if version < BASELINE_VERSION:
            raise RuntimeError(
                f"{db_path} uses pre-release schema v{version}; this build only upgrades v{BASELINE_VERSION} "
                "and later. Start a new database file.")
        for step_version, step in sorted(MIGRATIONS, key=lambda m: m[0]):
            if step_version <= version:
                continue
            conn.execute("BEGIN")
            try:
                step(conn)
                conn.execute(f"PRAGMA user_version = {int(step_version)}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            version = step_version
        # After the steps (so a step that reshapes a table runs before any index on its new columns):
        # IF NOT EXISTS everywhere, so this only adds tables/indexes a step didn't need to create.
        with open(SCHEMA_PATH, "r") as f:
            conn.executescript(f.read())
    finally:
        conn.close()


@contextmanager
def get_conn():
    path = _resolve_db_path()
    if path not in _initialized_db_paths:
        init_db(path)
        _initialized_db_paths.add(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def row_to_dict(row) -> dict:
    return {k: row[k] for k in row.keys()} if row else None


def rows_to_list(rows) -> list:
    return [row_to_dict(r) for r in rows]


def j(value, default="null"):
    """Safe json.dumps for storing into *_json columns."""
    try:
        return json.dumps(value)
    except TypeError:
        return default


def jl(value_str, default=None):
    """Safe json.loads for reading *_json columns."""
    if value_str is None:
        return default
    try:
        return json.loads(value_str)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Dice & Oracle
# ---------------------------------------------------------------------------





def outcome_tier(final_total: int, target: int) -> str:
    shifts = final_total - target
    if shifts < 0:
        return "Fail"
    if shifts == 0:
        return "Tie"
    if shifts >= 3:
        return "Succeed with Style"
    return "Succeed"


def _plot_significant(conn, character):
    """Why this NPC matters to the current story (opposition in the active scenario's prep, or a
    tracked faction in the active arc), or None."""
    camp = conn.execute("SELECT active_arc_id, active_scenario_id FROM campaigns WHERE campaign_id = ?",
                        (character["campaign_id"],)).fetchone()
    if not camp:
        return None
    cid = character["character_id"]
    if camp["active_scenario_id"]:
        sc = conn.execute("SELECT title, opposition_json FROM scenarios WHERE scenario_id = ?",
                          (camp["active_scenario_id"],)).fetchone()
        for o in (jl(sc["opposition_json"], []) or []) if sc else []:
            if isinstance(o, dict) and o.get("character_id") == cid:
                return f"opposition in the active scenario ('{sc['title']}')"
    if camp["active_arc_id"]:
        arc = conn.execute("SELECT title, key_factions_json FROM arcs WHERE arc_id = ?", (camp["active_arc_id"],)).fetchone()
        for f in (jl(arc["key_factions_json"], []) or []) if arc else []:
            if isinstance(f, dict) and f.get("character_id") == cid:
                return f"a key faction in the active arc ('{arc['title']}')"
    return None




def db_roll_oracle(campaign_id: str, table_category: str, likelihood: str = None):
    """Thin alias of oracle_table(roll, category=...) (Drop 6). Keeps the old result keys; the draw is logged."""
    r = db_roll_table(campaign_id, category=table_category)
    if r.get("rejected") or r.get("error"):
        return r
    if not r["rolls"]:
        return {"error": r.get("note") or f"No oracle table found for category '{table_category}' in campaign {campaign_id}"}
    roll = r["rolls"][0]
    out = {"category": table_category, "result": roll["result"], "likelihood": likelihood,
           "table_size": roll["table_size"]}
    if roll.get("entry_tier") is not None:
        out["tier"] = roll["entry_tier"]
    for key in ("warnings",):
        if r.get(key):
            out[key] = r[key]
    return out


# ---- v10: ask_oracle - graded yes/no with a real likelihood dial (World Actors spec section 4) ----
# Percent per answer tier, tiers in ORACLE_TIERS order. Fixed engine curve - no campaign table. The
# same curve drives the engine's own background checks (stir / wake / surfacing / succession /
# newcomer), which is why tools/world_actor_rate_sim.py imports nothing from here but must match it.
ORACLE_TIERS = ["yes_and", "yes", "yes_but", "no_but", "no", "no_and"]
ORACLE_CURVE = {
    "very unlikely": [2, 6, 7, 15, 60, 10],
    "unlikely":      [5, 13, 12, 15, 45, 10],
    "50/50":         [8, 25, 17, 17, 25, 8],
    "likely":        [15, 40, 15, 12, 13, 5],
    "very likely":   [20, 50, 15, 7, 6, 2],
}
ORACLE_LADDER = list(ORACLE_CURVE)
_LIKELIHOOD_ALIASES = {"even": "50/50", "50-50": "50/50", "5050": "50/50", "fifty-fifty": "50/50",
                       "toss-up": "50/50", "coin flip": "50/50"}
ORACLE_MEANING = {
    "yes_and": "Yes, and - a fuller yes than asked, a bonus on the same outcome",
    "yes": "Yes",
    "yes_but": "Yes, but - the same yes, incomplete: partial, slower, or costlier, not a bolted-on complication",
    "no_but": "No, but - the same no, softened: doesn't fully land, or surfaces a true fact already established",
    "no": "No",
    "no_and": "No, and - the same no, worse",
}


# v10: how a secret (or a poke) travels. Secrets use the first six; pokes add report (an asset/agent
# reporting in) and direct (done to the target / witnessed firsthand).
SECRET_CHANNELS = ("rumor", "message", "visitor", "sighting", "evidence", "public_news")
POKE_CHANNELS = SECRET_CHANNELS + ("report", "direct")
_CHANNELS_NEED_SOURCE = ("visitor", "sighting", "evidence")
_INCOMING_ONLY = ("message", "public_news", "report")
ACTOR_STANCES = ("allied", "trading", "neutral", "wary", "rival", "hostile", "at_war", "truce", "secret_ally",
                 "part_of", "vassal", "patron")
# v11 (design §23, Morgan 2026-12-17): engine-derived hidden tags. A disposition score maps to a band; a band
# (and every stance but neutral) is ONE hidden permanent tag on the holder, rewritten only when it changes.
DISPOSITION_BANDS = ((-5, -5, "hostile", "Hostile to {t}"), (-4, -3, "resents", "Resents {t}"),
                     (-2, -1, "wary", "Wary of {t}"), (1, 2, "friendly", "Friendly to {t}"),
                     (3, 4, "trusts", "Trusts {t}"), (5, 5, "devoted", "Devoted to {t}"))
STANCE_TAG_PHRASES = {"allied": "Allied with {t}", "trading": "Trades with {t}", "wary": "On guard against {t}",
                      "rival": "Rivals {t}", "hostile": "Enemy of {t}", "at_war": "At war with {t}",
                      "truce": "Under truce with {t}", "secret_ally": "Secretly allied with {t}",
                      "part_of": "Part of {t}", "vassal": "Vassal of {t}", "patron": "Patron of {t}"}   # neutral: no tag
DERIVED_TAG_ORIGINS = {"relationship": "relationship(feel)", "stance": "relationship(stance)"}


def _norm_likelihood(value):
    if value is None:
        return None
    s = " ".join(str(value).strip().lower().replace("_", " ").split())
    s = _LIKELIHOOD_ALIASES.get(s, s)
    if s not in ORACLE_CURVE:
        s2 = s.replace("-", " ")
        s = _LIKELIHOOD_ALIASES.get(s2, s2)
    return s if s in ORACLE_CURVE else None


def _oracle_draw(likelihood: str) -> str:
    """One graded answer from the engine curve. likelihood must already be canonical."""
    return random.choices(ORACLE_TIERS, weights=ORACLE_CURVE[likelihood], k=1)[0]


def _ladder_index_to_likelihood(ix):
    """Background checks build a ladder index (0 = very unlikely ... 4 = very likely); below 0 = no check."""
    if ix is None or ix < 0:
        return None
    return ORACLE_LADDER[min(int(ix), len(ORACLE_LADDER) - 1)]


def db_ask_oracle(campaign_id: str, question: str, likelihood: str, scene_id: str = None):
    """v10: the yes/no oracle for ordinary play questions. likelihood: very unlikely / unlikely / 50/50 /
    likely / very likely. Returns one of six graded answers from the fixed engine curve; every call is
    logged (question, likelihood, answer). Drop 4: scene_id = a PC-facing question in that scene - it counts
    toward the scene's twist counter (3 extreme answers fire a Twist), same as resolve_action."""
    lk = _norm_likelihood(likelihood)
    errors = []
    if not str(question or "").strip():
        errors.append("question is required - the yes/no question being asked")
    if lk is None:
        errors.append(f"likelihood must be one of: {', '.join(ORACLE_LADDER)} (got {likelihood!r})")
    if errors:
        return _rejected(errors)
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone():
            return _rejected([f"campaign {campaign_id} not found"])
        if scene_id:
            sc = _scene_row(conn, scene_id)
            if not sc or sc["campaign_id"] != campaign_id or sc["status"] != "active":
                return _rejected([f"scene {scene_id} is not an active scene in this campaign"])
        answer = _oracle_draw(lk)
        conn.execute("INSERT INTO oracle_log (log_id, campaign_id, question, likelihood, answer, kind, scene_id, band) "
                     "VALUES (?, ?, ?, ?, ?, 'yes_no', ?, ?)",
                     (new_id("orq"), campaign_id, str(question).strip(), lk, answer, scene_id, answer if scene_id else None))
        out = {"question": str(question).strip(), "likelihood": lk, "answer": answer,
               "yes": answer in ("yes_and", "yes", "yes_but"), "meaning": ORACLE_MEANING[answer]}
        if scene_id:
            twist, count = _fire_twist_if_due(conn, campaign_id, scene_id)
            out["twist_counter"] = f"{count}/{TWIST_THRESHOLD}"
            if twist:
                out["twist"] = twist
    return out


# ---------------------------------------------------------------------------
# Campaigns / Arcs / Scenarios / Scenes (lifecycle bootstrap + framing)
# ---------------------------------------------------------------------------

def db_list_campaigns(title_filter: str = None):
    """List all campaigns, optionally filtered by a case-insensitive substring of the title. Exists
    specifically so the Showrunner can discover a campaign_id from scratch at the start of a brand
    new chat (e.g. a "> Resume:" cold-start) - there was previously no tool that could do this; the
    campaigns table can only ever be looked up BY campaign_id otherwise."""
    with get_conn() as conn:
        if title_filter:
            rows = conn.execute(
                "SELECT campaign_id, title, genre_tone, start_date, current_game_time, active_arc_id, active_scenario_id, created_at FROM campaigns WHERE title LIKE ? ORDER BY created_at DESC",
                (f"%{title_filter}%",),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT campaign_id, title, genre_tone, start_date, current_game_time, active_arc_id, active_scenario_id, created_at FROM campaigns ORDER BY created_at DESC"
            ).fetchall()
    return {"campaigns": rows_to_list(rows)}


def db_create_campaign(title: str, genre_tone: str, start_date: str = None, content_boundaries_json: dict = None,
                       lethality: str = None):
    """lethality (off|declared|gritty, default declared) can also be set by campaign(complete_session_zero); after
    Session Zero it changes only through change(propose, kind=lethality_change)."""
    lethality = lethality or "declared"
    if lethality not in LETHALITY_LEVELS:
        return _rejected([f"lethality must be one of {', '.join(LETHALITY_LEVELS)} (got {lethality!r})"])
    campaign_id = new_id("camp")
    start_date = start_date or now_iso()
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO campaigns (campaign_id, title, genre_tone, content_boundaries_json, start_date, current_game_time,
                                      lethality) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (campaign_id, title, genre_tone, j(content_boundaries_json or {}), start_date, start_date, lethality),
        )
    return {"campaign_id": campaign_id, "title": title, "genre_tone": genre_tone, "start_date": start_date,
            "lethality": lethality, "session_zero": "open - core truths may be written directly until "
                                                    "campaign(complete_session_zero) (or the first arc(create))"}


def db_upsert_campaign_content_boundaries(campaign_id: str, content_boundaries_json: dict):
    with get_conn() as conn:
        conn.execute(
            "UPDATE campaigns SET content_boundaries_json = ? WHERE campaign_id = ?",
            (j(content_boundaries_json), campaign_id),
        )
    return {"campaign_id": campaign_id, "content_boundaries_json": content_boundaries_json}


def _iso_advance(game_time, hours):
    """Advance an ISO-format game time ("2027-02-16T19:00:00") by hours; None if the campaign's
    calendar is free text ("February 5, Year 234, dawn") - those can't be advanced by arithmetic."""
    if not game_time or "T" not in str(game_time):
        return None
    try:
        dt = datetime.fromisoformat(str(game_time))
    except ValueError:
        return None
    return (dt + timedelta(minutes=round(hours * 60))).isoformat()


def _set_game_time(conn, campaign_id, game_time):
    """Write the campaign clock and clear any travel time still owed to it."""
    if campaign_id and game_time:
        conn.execute("UPDATE campaigns SET current_game_time = ?, pending_travel_hours = 0 WHERE campaign_id = ?",
                     (game_time, campaign_id))


def _scenario_campaign(conn, scenario_id):
    r = conn.execute("SELECT ar.campaign_id FROM scenarios sc JOIN arcs ar ON ar.arc_id = sc.arc_id "
                     "WHERE sc.scenario_id = ?", (scenario_id,)).fetchone()
    return r["campaign_id"] if r else None


def _question_status_error(value, what):
    if value is None:
        return None
    v = str(value).strip().lower()
    if not (v.startswith("open") or v.startswith("answered")):
        return (f"{what} must start with 'open' (then what's still outstanding) or 'answered' "
                f"(then how) - got {str(value)[:60]!r}")
    return None


def db_update_campaign_time(campaign_id: str, new_game_time: str):
    """Persist the campaign's current in-world date/time. This is the only write path for
    campaigns.current_game_time after campaign creation (db_create_campaign sets it once, equal
    to start_date, and nothing updated it afterward) - added so the TIMESKIP DATE CHECK the
    Showrunner runs after every timeskip has somewhere real to store its result, instead of the
    agent tracking elapsed time only in its own conversational memory, which doesn't survive a
    chat boundary and can't be audited against what's actually stored. Caller passes whatever
    string format the campaign's own calendar convention uses (set at Session Zero) - this does no
    date math itself, it's a plain overwrite."""
    with get_conn() as conn:
        _set_game_time(conn, campaign_id, new_game_time)
    return {"campaign_id": campaign_id, "current_game_time": new_game_time}


# ---------------------------------------------------------------------------
# v6: Lazy DM 8-step prep - archetypes, prep-kit validation, close-out retrospectives.
# Root cause this exists for (2026-12-13): the Showrunner defaulted every scenario to "hidden
# antagonist + cutouts + reveals", reveals were stored as open questions ("X's identity or a lead
# toward it") with no locked truth behind them, and cast lists allowed placeholders ("the still-hidden
# fourth party") - so every reveal could be satisfied by yet another intermediary. Archetype is now a
# declared, validated field; secrets must be declarative facts; mystery gets antagonist-lock /
# Three-Clue / cutout-budget rules enforced here, not just requested in the prompt. Scenarios with
# archetype NULL are legacy (framed pre-v6) and are stored as before with no hard checks.
# ---------------------------------------------------------------------------

SCENARIO_ARCHETYPES = ("build", "delve", "heist", "rescue", "siege", "hunt", "diplomacy", "journey",
                       "survival", "intrigue", "mystery")
_SCENARIO_ARCHETYPE_ALIASES = {
    "build/establish": "build", "build-establish": "build", "build_establish": "build", "establish": "build",
    "dungeon": "delve", "ruin": "delve", "exploration": "delve", "delve/exploration": "delve",
    "infiltration": "heist", "heist/infiltration": "heist",
    "defense": "siege", "defence": "siege", "siege/defense": "siege",
    "pursuit": "hunt", "hunt/pursuit": "hunt",
    "negotiation": "diplomacy", "diplomatic": "diplomacy", "diplomacy/negotiation": "diplomacy",
    "escort": "journey", "travel": "journey", "journey/escort": "journey",
    "disaster": "survival", "survival/disaster": "survival",
    "court intrigue": "intrigue", "court_intrigue": "intrigue", "politics": "intrigue",
    "investigation": "mystery", "mystery/investigation": "mystery",
}
ARC_ARCHETYPES = ("rise", "survival", "siege", "exploration", "intrigue", "war", "journey", "revenge")
_ARC_ARCHETYPE_ALIASES = {
    "establish": "rise", "rise/establish": "rise", "build": "rise", "defense": "siege", "defence": "siege",
    "discovery": "exploration", "conspiracy": "intrigue", "conflict": "war", "redemption": "revenge",
}
# Scenario archetypes that naturally sit under each arc archetype. Off-list is a soft warning only.
ARC_SCENARIO_FIT = {
    "rise": {"build", "delve", "diplomacy", "journey", "rescue", "siege", "intrigue"},
    "survival": {"build", "hunt", "journey", "rescue", "siege", "delve", "survival"},
    "siege": {"siege", "build", "rescue", "heist", "diplomacy", "hunt", "survival"},
    "exploration": {"delve", "journey", "mystery", "rescue", "build", "survival"},
    "intrigue": {"mystery", "heist", "diplomacy", "hunt", "rescue", "intrigue"},
    "war": {"siege", "heist", "rescue", "diplomacy", "hunt", "journey", "intrigue"},
    "journey": {"journey", "delve", "rescue", "hunt", "diplomacy", "survival"},
    "revenge": {"hunt", "heist", "mystery", "siege", "diplomacy", "intrigue"},
}
OPPOSITION_KINDS = ("antagonist", "intermediary", "rival", "creature", "guard", "hazard",
                    "environment", "faction", "clock", "obstacle")
THREAD_DISPOSITIONS = ("resolved", "carried_forward", "dropped")
SECRET_DISPOSITIONS = ("carried_forward", "promoted_to_arc", "dropped")

# short prep-kit key -> (column, default). Read-echoed-key pattern: the *_json column name is accepted
# as a synonym on every write, since every read tool hands fields back under one name or the other.
_SCENARIO_KIT_FIELDS = {
    "cast": ("cast_json", []),
    "key_locations": ("key_locations_json", []),
    "plot_threads": ("plot_threads_json", []),
    "reveals": ("reveals_json", []),
    "scenario_themes": ("scenario_themes_json", []),
    "pc_hooks": ("pc_hooks_json", []),
    "potential_scenes": ("potential_scenes_json", []),
    "opposition": ("opposition_json", []),
    "stakes": ("stakes_json", {}),
}
_SCENARIO_KIT_ALIASES = {"secrets": "reveals", "secrets_and_clues": "reveals"}
_ARC_KIT_FIELDS = {
    "arc_themes": ("arc_themes_json", []),
    "key_factions": ("key_factions_json", []),
    "long_fuse_reveals": ("long_fuse_reveals_json", []),
    "next_scenario_hooks": ("next_scenario_hooks_json", []),
}


def _coerce_json(value):
    """Models sometimes pass a JSON field as a stringified blob - parse it if it looks like JSON."""
    if isinstance(value, str) and value.strip()[:1] in ("[", "{"):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _pick_kit(data: dict, fields: dict, aliases: dict = None) -> dict:
    out = {}
    data = data or {}
    for alias, short in (aliases or {}).items():
        if alias in data and short not in data:
            out[short] = _coerce_json(data[alias])
    for short, (col, _default) in fields.items():
        if short in data:
            out[short] = _coerce_json(data[short])
        elif col in data:
            out[short] = _coerce_json(data[col])
    return out


def _norm_archetype(value, canon, aliases):
    """-> (normalized or None, error or None). None value = not provided."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, None
    v = str(value).strip().lower()
    v = aliases.get(v, v)
    if v not in canon:
        return None, f"unknown archetype '{value}' - must be one of: {', '.join(canon)}"
    return v, None


_QUESTION_STARTS = ("who ", "what ", "why ", "how ", "whether ", "if ", "which ", "where ", "when ")
_HEDGE_MARKERS = (" or a lead", "lead toward", "whether", "undetermined", "not yet decided", "unknown",
                  "tbd", "do not lock", "don't lock", "something else entirely")


def _question_shaped(truth: str) -> list:
    t = " " + truth.strip().lower() + " "
    reasons = []
    if t.strip().endswith("?"):
        reasons.append("ends with '?'")
    if t.strip().startswith(_QUESTION_STARTS):
        reasons.append("is phrased as a question")
    hedges = [h.strip() for h in _HEDGE_MARKERS if h in t]
    if hedges:
        reasons.append(f"hedges ({', '.join(hedges)})")
    elif " or " in t:
        reasons.append("contains 'or' (two possible answers?)")
    return reasons


def _is_revealed(secret) -> bool:
    return isinstance(secret, dict) and bool(secret.get("is_revealed") or secret.get("revealed"))


def _secret_truth(secret):
    if isinstance(secret, dict):
        return secret.get("truth") or secret.get("text") or secret.get("description")
    return secret if isinstance(secret, str) else None


# Secrets are WORKING ANSWERS, not canon until revealed (Morgan, 2026-12-17). Prep upserts merge secrets
# by reveal_id instead of replacing the whole list, so engine-owned state can't be wiped by a rewrite.
_SECRET_ENGINE_FIELDS = ("is_revealed", "revealed", "discovery_context", "clues_found", "source_actor_id",
                         "written_at_clock", "from_scenario")


def _pull_from_arc(conn, arc_id, entries, label="reveals"):
    """Resolve {reveal_id, from_arc: true} entries: MOVE those unrevealed secrets off the arc's long-fuse
    list into the scenario, whole (actor provenance and caught clues intact). -> (other_entries, pulled,
    new_arc_list or None, errors, changes). The caller writes new_arc_list only if its own write succeeds."""
    if not isinstance(entries, list) or not any(isinstance(e, dict) and e.get("from_arc") for e in entries):
        return entries, [], None, [], []
    errors, changes, pulled, rest = [], [], [], []
    row = conn.execute("SELECT long_fuse_reveals_json FROM arcs WHERE arc_id = ?", (arc_id,)).fetchone()
    arc_list = jl(row["long_fuse_reveals_json"], []) if row else []
    arc_list = [dict(s) if isinstance(s, dict) else s for s in (arc_list or [])]
    for e in entries:
        if not (isinstance(e, dict) and e.get("from_arc")):
            rest.append(e)
            continue
        rid = str(e.get("reveal_id") or "")
        hit = next((i for i, s in enumerate(arc_list) if isinstance(s, dict) and str(s.get("reveal_id")) == rid), None)
        if hit is None:
            errors.append(f"{label}: no long-fuse secret {rid!r} on the arc to pull")
            continue
        if _is_revealed(arc_list[hit]):
            errors.append(f"{label}: long-fuse secret {rid} is already revealed - nothing to pull")
            continue
        s = arc_list.pop(hit)
        s.pop("during_scenario", None)
        pulled.append(s)
        changes.append(f"pulled {rid} from the arc")
    return rest, pulled, arc_list, errors, changes


def _merge_secrets(existing, incoming, label: str):
    """Merge incoming secret edits into the stored list by reveal_id. -> (merged, errors, warnings, changes)
    - an entry whose reveal_id matches a stored secret EDITS it (only the fields given); engine-owned
      fields (revealed flags, discovery_context, clues_found, actor provenance) always carry over.
    - {"reveal_id": X, "drop": true} removes an unrevealed secret (it goes out of play).
    - an entry with a new or no reveal_id is a NEW secret, appended.
    - stored secrets not mentioned are KEPT (sending one edit never deletes the others).
    Revealed secrets are canon: rewording or dropping one is refused. Actor-written secrets record what an
    actor actually did: they can be dropped (left to fade) but not reworded. A secret with clues already
    caught can be reworded, with a warning listing those clues to check the new truth against. A mystery
    core's culprit (antagonist_id) can't change once a clue has been caught toward it."""
    errors, warnings, changes = [], [], []
    if not isinstance(incoming, list):
        return incoming, [f"{label} must be a list of secrets"], warnings, changes
    cur = [dict(s) if isinstance(s, dict) else s for s in (existing or [])]
    index = {str(s.get("reveal_id")): i for i, s in enumerate(cur) if isinstance(s, dict) and s.get("reveal_id")}
    drop = set()
    for n, it in enumerate(incoming):
        rid = str(it.get("reveal_id")) if isinstance(it, dict) and it.get("reveal_id") else None
        if rid is None or rid not in index:
            if isinstance(it, dict):
                if it.get("drop"):
                    errors.append(f"{label}[{n}]: can't drop {rid!r} - no such secret")
                    continue
                it = {k: v for k, v in it.items() if k not in _SECRET_ENGINE_FIELDS and k != "drop"}
            cur.append(it)
            changes.append(f"added {rid or 'a new secret'}")
            continue
        old = cur[index[rid]]
        revealed = _is_revealed(old)
        clues = old.get("clues_found") or []
        if it.get("drop"):
            if revealed:
                errors.append(f"{label} {rid}: already revealed - it's canon now and can't be dropped")
            else:
                drop.add(index[rid])
                changes.append(f"dropped {rid}")
            continue
        new_truth = _secret_truth(it)
        old_truth = _secret_truth(old)
        reworded = new_truth is not None and str(new_truth).strip() != str(old_truth or "").strip()
        if reworded and revealed:
            errors.append(f"{label} {rid}: already revealed - it's canon now; its truth can't change")
            continue
        if reworded and old.get("source_actor_id"):
            errors.append(f"{label} {rid}: written by an offscreen actor ({old['source_actor_id']}) - it records what "
                          "they actually did, so it can't be reworded. Leave it unrevealed, or drop it to let it fade.")
            continue
        if (old.get("core") and clues and "antagonist_id" in it
                and str(it.get("antagonist_id")) != str(old.get("antagonist_id"))):
            errors.append(f"{label} {rid}: the culprit can't change - the PC has already caught "
                          f"{len(clues)} clue(s) pointing at {old.get('antagonist_id')}")
            continue
        merged = dict(old)
        for k, v in it.items():
            if k not in _SECRET_ENGINE_FIELDS and k != "drop":
                merged[k] = v
        if reworded:
            for syn in ("text", "description"):
                merged.pop(syn, None)
            merged["truth"] = str(new_truth)
            if clues:
                warnings.append(f"{label} {rid}: reworded with {len(clues)} clue(s) already caught - the new truth must "
                                "fit every one: " + "; ".join(str(c.get("clue")) for c in clues if isinstance(c, dict)))
            changes.append(f"reworded {rid}")
        else:
            changes.append(f"edited {rid}")
        cur[index[rid]] = merged
    return [s for i, s in enumerate(cur) if i not in drop], errors, warnings, changes


def _normalize_secrets(items, label: str):
    """Strict-mode secret list normalizer: bare strings become {reveal_id, truth}; missing reveal_ids
    are auto-assigned; 'text'/'description' copied into 'truth'; is_revealed defaulted. -> (list, errors, warnings)"""
    errors, warnings = [], []
    if not isinstance(items, list):
        return items, [f"{label} must be a list of secrets"], warnings
    used = {str(it["reveal_id"]) for it in items if isinstance(it, dict) and it.get("reveal_id")}
    counter = [0]

    def next_id():
        while True:
            counter[0] += 1
            cand = f"r{counter[0]}"
            if cand not in used:
                used.add(cand)
                return cand

    out, seen = [], set()
    for idx, it in enumerate(items):
        if isinstance(it, str):
            it = {"truth": it}
        if not isinstance(it, dict):
            errors.append(f"{label}[{idx}] must be an object {{reveal_id, truth, discovery_paths}}")
            continue
        it = dict(it)
        truth = _secret_truth(it)
        if not truth or not str(truth).strip():
            errors.append(f"{label}[{idx}] has no 'truth' - a secret must state one concrete true fact")
        else:
            it["truth"] = str(truth)
        if not it.get("reveal_id"):
            it["reveal_id"] = next_id()
        rid = str(it["reveal_id"])
        if rid in seen:
            errors.append(f"{label}: duplicate reveal_id '{rid}'")
        seen.add(rid)
        paths = it.get("discovery_paths") or it.get("discovery_methods") or it.get("clues")
        if paths is not None:
            it["discovery_paths"] = paths
        # v10: a path may be structured {kind, source_id, note} so the world can push it toward the PC
        for pi, p in enumerate(paths if isinstance(paths, list) else []):
            if isinstance(p, dict):
                kind = str(p.get("kind") or "").strip().lower().replace(" ", "_")
                if kind not in SECRET_CHANNELS:
                    errors.append(f"{label}[{idx}].discovery_paths[{pi}]: kind must be one of {', '.join(SECRET_CHANNELS)} "
                                  f"(got {p.get('kind')!r}) - or write the path as plain text")
                elif kind in _CHANNELS_NEED_SOURCE and not p.get("source_id"):
                    errors.append(f"{label}[{idx}].discovery_paths[{pi}]: a {kind} path needs source_id (the character "
                                  "or location it comes from)")
                else:
                    p["kind"] = kind
        it["is_revealed"] = _is_revealed(it)
        if truth and not it["is_revealed"]:
            for reason in _question_shaped(str(truth)):
                warnings.append(f"{label} {rid}: truth {reason} - write a locked fact, not an open question")
        if not it["is_revealed"] and (not isinstance(paths, list) or len(paths) < 2):
            n = len(paths) if isinstance(paths, list) else 0
            warnings.append(f"{label} {rid}: {n} discovery path(s) - give 2+ so it can surface more than one way")
        out.append(it)
    return out, errors, warnings


def _validate_scenario_kit(conn, arc: dict, archetype: str, kit: dict, exclude_scenario_id: str = None):
    """Strict (v6) validation of a full merged prep kit. -> (normalized kit, errors, warnings).
    Errors = structural violations that block the write. Warnings = heuristics, returned to the caller."""
    errors, warnings = [], []
    campaign_id = arc["campaign_id"]
    kit = dict(kit)

    # Step 1 - review the characters
    if not kit.get("pc_hooks"):
        warnings.append("pc_hooks empty - Step 1: name 1-2 PC tags (Goal, Motive, Nemesis, Frailty) this scenario presses on")

    # Step 3 - potential scenes (non-binding sketches)
    scenes = kit.get("potential_scenes")
    if not isinstance(scenes, list):
        errors.append("potential_scenes must be a list")
    else:
        norm, n = [], 0
        used = {s.get("id") for s in scenes if isinstance(s, dict)}
        for s in scenes:
            if isinstance(s, str):
                s = {"sketch": s}
            if isinstance(s, dict):
                s = dict(s)
                if not s.get("id"):
                    while True:
                        n += 1
                        if f"p{n}" not in used:
                            break
                    s["id"] = f"p{n}"
                    used.add(s["id"])
                s.setdefault("status", "open")
            norm.append(s)
        kit["potential_scenes"] = norm
        if len(norm) < 3:
            warnings.append(f"potential_scenes has {len(norm)} - Step 3 wants 3-5 loose scene sketches")

    # Step 4 - secrets & clues
    reveals, e, w = _normalize_secrets(kit.get("reveals", []), "reveals")
    kit["reveals"] = reveals
    errors += e
    warnings += w
    if isinstance(reveals, list) and len(reveals) < 8:
        warnings.append(f"reveals has {len(reveals)} secret(s) - Step 4 wants 8-10")
    open_n = sum(1 for s in (reveals if isinstance(reveals, list) else []) if not _is_revealed(s))
    if open_n > 12:
        warnings.append(f"reveals has {open_n} unrevealed secrets - a scenario should hold about 8-10 plus a couple "
                        "added in play; drop or retire some, or leave actor secrets on the arc until they matter")

    # Step 6 - important NPCs: every cast member a real character row
    cast = kit.get("cast", [])
    cast_rows = {}
    if not isinstance(cast, list):
        errors.append("cast must be a list")
        cast = []
    cast_ids = []
    for c in cast:
        cid = c.get("character_id") if isinstance(c, dict) else None
        if cid:
            cast_ids.append(cid)
        else:
            name = c.get("name") if isinstance(c, dict) else c
            warnings.append(f"cast entry '{str(name)[:60]}' has no character_id - cast members should be real "
                            "character rows (character(list)/character(upsert)), never placeholders")
    if cast_ids:
        q = ",".join("?" * len(cast_ids))
        rows = conn.execute(
            f"SELECT character_id, name, hydration_status FROM characters WHERE campaign_id = ? AND character_id IN ({q})",
            (campaign_id, *cast_ids),
        ).fetchall()
        cast_rows = {r["character_id"]: dict(r) for r in rows}
        for cid in cast_ids:
            if cid not in cast_rows:
                errors.append(f"cast character_id '{cid}' does not exist in this campaign")

    # Step 7 - opposition (archetype-shaped; 'antagonist' is one kind among many)
    opp = kit.get("opposition", [])
    intermediaries = []
    if not isinstance(opp, list):
        errors.append("opposition must be a list")
    else:
        norm = []
        for o in opp:
            if isinstance(o, str):
                o = {"name": o, "kind": "obstacle"}
                warnings.append(f"opposition '{o['name'][:50]}' given as bare text - stored as kind 'obstacle'")
            if not isinstance(o, dict):
                errors.append("opposition entries must be objects {name, kind, ...}")
                continue
            o = dict(o)
            kind = str(o.get("kind", "")).strip().lower()
            if kind not in OPPOSITION_KINDS:
                warnings.append(f"opposition '{str(o.get('name'))[:50]}' kind '{o.get('kind')}' not one of "
                                f"{', '.join(OPPOSITION_KINDS)}")
            else:
                o["kind"] = kind
            cid = o.get("character_id")
            if cid and cid not in cast_rows:
                row = conn.execute("SELECT character_id FROM characters WHERE campaign_id = ? AND character_id = ?",
                                   (campaign_id, cid)).fetchone()
                if not row:
                    errors.append(f"opposition character_id '{cid}' does not exist in this campaign")
            if kind == "intermediary":
                intermediaries.append(o.get("name") or cid)
            norm.append(o)
        kit["opposition"] = norm
        if not norm:
            warnings.append("opposition empty - Step 7: what pushes back in this scenario (hazard, rival, clock, scarcity...)?")

    # Step 8 - stakes & rewards
    stakes = kit.get("stakes")
    if not isinstance(stakes, dict) or not stakes.get("success") or not stakes.get("failure"):
        warnings.append("stakes should be {success: what the PC concretely gains, failure: what it costs} - Step 8")

    # Mystery discipline
    if archetype == "mystery":
        cores = [r for r in reveals if isinstance(r, dict) and r.get("core")] if isinstance(reveals, list) else []
        if not cores:
            errors.append("mystery: one secret must be flagged core:true and state the real culprit's identity "
                          "outright (antagonist lock)")
        for core in cores:
            rid = core.get("reveal_id")
            aid = core.get("antagonist_id") or core.get("character_id")
            if not aid:
                errors.append(f"mystery: core secret {rid} needs antagonist_id = the culprit's character_id")
            elif aid not in cast_rows:
                errors.append(f"mystery: core secret {rid}'s antagonist_id '{aid}' must also be in cast")
            elif cast_rows[aid]["hydration_status"] != "full_sheet":
                errors.append(f"mystery: culprit {cast_rows[aid]['name']} ({aid}) must be hydration_status="
                              "'full_sheet' before framing - character(upsert) first")
            paths = core.get("discovery_paths")
            if not core.get("is_revealed") and (not isinstance(paths, list) or len(paths) < 3):
                errors.append(f"mystery: core secret {rid} needs 3+ discovery_paths (Three Clue Rule)")
            if core.get("truth") and not core.get("is_revealed") and _question_shaped(core["truth"]):
                errors.append(f"mystery: core secret {rid} must be a plain fact, not a question/hedge: "
                              f"'{core['truth'][:80]}'")
        if len(intermediaries) > 1:
            errors.append(f"mystery: cutout budget is 1 intermediary between the PC and the culprit, found "
                          f"{len(intermediaries)} ({', '.join(map(str, intermediaries))})")

    # Arc fit + anti-repeat (soft)
    arc_arch = arc.get("archetype")
    if arc_arch in ARC_SCENARIO_FIT and archetype not in ARC_SCENARIO_FIT[arc_arch]:
        warnings.append(f"'{archetype}' is atypical under a '{arc_arch}' arc (usual: "
                        f"{', '.join(sorted(ARC_SCENARIO_FIT[arc_arch]))}) - fine if deliberate")
    recent = _recent_scenario_archetypes(conn, campaign_id, exclude_scenario_id, limit=3)
    if archetype == "mystery" and recent and recent[0].get("archetype") == "mystery":
        warnings.append("back-to-back mystery - only if the player explicitly picked it")
    return kit, errors, warnings


def _recent_scenario_archetypes(conn, campaign_id: str, exclude_scenario_id: str = None, limit: int = 5):
    return rows_to_list(conn.execute(
        """SELECT s.scenario_id, s.title, s.archetype, s.status FROM scenarios s JOIN arcs a ON a.arc_id = s.arc_id
           WHERE a.campaign_id = ? AND s.scenario_id != COALESCE(?, '')
           ORDER BY s.created_at DESC LIMIT ?""",
        (campaign_id, exclude_scenario_id, limit),
    ).fetchall())


def _rejected(errors, warnings=None, hint=None):
    out = {"rejected": True, "nothing_written": True, "errors": errors, "warnings": warnings or []}
    if hint:
        out["hint"] = hint
    return out


_PREP_HINT = "Fix the errors and call again. Load the facet-scenario-architect skill for the 8-step procedure."


# ===================================================================================================
# Clocks: one table for arc + scenario progress, actor agendas, doom
# clocks and Resolve tracks. Arc/scenario/actor each own exactly one PRIMARY clock (progress, progress,
# agenda) created with the parent; everything else is created explicitly. A clock is 'completed' while
# it sits at its end (fill: current == max, drain: current == 0) and drops back to 'open' if moved off
# it; 'closed' is terminal (parent resolved/retired, or clock(close)).
# ===================================================================================================
CLOCK_SCOPES = ("campaign", "arc", "scenario", "scene", "conflict", "actor", "character", "location")
CLOCK_KINDS = ("progress", "agenda", "doom", "resolve", "custom")
_PRIMARY_CLOCK_KIND = {"arc": "progress", "scenario": "progress", "actor": "agenda"}
_CLOCK_TARGET_SQL = {
    "arc": "SELECT 1 FROM arcs WHERE arc_id = ? AND campaign_id = ?",
    "scenario": "SELECT 1 FROM scenarios s JOIN arcs a ON a.arc_id = s.arc_id WHERE s.scenario_id = ? AND a.campaign_id = ?",
    "scene": "SELECT 1 FROM scenes sc JOIN scenarios s ON s.scenario_id = sc.scenario_id JOIN arcs a ON a.arc_id = s.arc_id "
             "WHERE sc.scene_id = ? AND a.campaign_id = ?",
    "conflict": "SELECT 1 FROM conflicts WHERE conflict_id = ? AND campaign_id = ?",
    "actor": "SELECT 1 FROM world_actors WHERE character_id = ? AND campaign_id = ?",
    "character": "SELECT 1 FROM characters WHERE character_id = ? AND campaign_id = ?",
    "location": "SELECT 1 FROM locations WHERE location_id = ? AND campaign_id = ?",
}


def _clock_view(row) -> dict:
    if row is None:
        return None
    d = row_to_dict(row)
    if d["direction"] == "fill":
        d["clock_full"] = d["current"] >= d["max"]
    else:
        d["clock_empty"] = d["current"] <= 0
    return d


def _clock_at_end(direction, current, mx) -> bool:
    return current >= mx if direction == "fill" else current <= 0


def _primary_clock(conn, scope, target_id):
    """The arc/scenario progress clock or actor agenda clock (newest non-closed first, else newest)."""
    return conn.execute(
        "SELECT * FROM clocks WHERE scope = ? AND target_id = ? AND kind = ? "
        "ORDER BY (status = 'closed'), created_at DESC, rowid DESC LIMIT 1",
        (scope, target_id, _PRIMARY_CLOCK_KIND[scope])).fetchone()


def _new_clock(conn, campaign_id, scope, target_id, kind, label, mx, current=None, direction=None) -> dict:
    direction = direction or ("drain" if kind == "resolve" else "fill")
    if current is None:
        current = mx if direction == "drain" else 0
    current = max(0, min(int(current), int(mx)))
    clock_id = new_id("clock")
    conn.execute(
        "INSERT INTO clocks (clock_id, campaign_id, scope, target_id, kind, label, current, max, direction, status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (clock_id, campaign_id, scope, target_id, kind, label, current, int(mx), direction,
         "completed" if _clock_at_end(direction, current, mx) else "open"))
    return _clock_view(conn.execute("SELECT * FROM clocks WHERE clock_id = ?", (clock_id,)).fetchone())


def _set_clock(conn, clock_id, current=None, mx=None, label=None) -> dict:
    """Clamp + restamp status. Never touches a closed clock's status."""
    row = conn.execute("SELECT * FROM clocks WHERE clock_id = ?", (clock_id,)).fetchone()
    mx = int(mx) if mx is not None else row["max"]
    cur = row["current"] if current is None else int(current)
    cur = max(0, min(cur, mx))
    status = row["status"] if row["status"] == "closed" else (
        "completed" if _clock_at_end(row["direction"], cur, mx) else "open")
    conn.execute("UPDATE clocks SET current = ?, max = ?, label = COALESCE(?, label), status = ? WHERE clock_id = ?",
                 (cur, mx, label, status, clock_id))
    return _clock_view(conn.execute("SELECT * FROM clocks WHERE clock_id = ?", (clock_id,)).fetchone())


def _close_clocks(conn, scope, target_id) -> int:
    return conn.execute("UPDATE clocks SET status = 'closed', closed_at = ? WHERE scope = ? AND target_id = ? "
                        "AND status != 'closed'", (now_iso(), scope, target_id)).rowcount


def _agenda_clock(conn, campaign_id, character_id, mx=6) -> dict:
    """Get-or-create an actor's agenda clock (every world_actors insert path goes through here)."""
    row = _primary_clock(conn, "actor", character_id)
    wa = conn.execute("SELECT agenda, state FROM world_actors WHERE character_id = ?", (character_id,)).fetchone()
    if row is not None and (row["status"] != "closed" or not wa or wa["state"] == "retired"):
        return _clock_view(row)
    # none yet, or the old one closed with a retirement and the actor is back (re-promoted): fresh clock
    view = _new_clock(conn, campaign_id, "actor", character_id, "agenda",
                      (wa["agenda"] if wa and wa["agenda"] else "agenda"), mx or 6)
    if wa and wa["state"] == "retired":
        _close_clocks(conn, "actor", character_id)
    return view


def db_create_clock(campaign_id: str, scope: str, target_id: str, kind: str, label: str, max: int,
                    current: int = None, direction: str = None):
    errors = []
    if scope not in CLOCK_SCOPES:
        errors.append(f"scope must be one of {list(CLOCK_SCOPES)}")
    if kind not in CLOCK_KINDS:
        errors.append(f"kind must be one of {list(CLOCK_KINDS)}")
    if direction not in (None, "fill", "drain"):
        errors.append("direction must be 'fill' or 'drain' (default: drain for resolve, fill otherwise)")
    try:
        max = int(max)
        if max < 1:
            raise ValueError
    except (TypeError, ValueError):
        errors.append("max must be a whole number >= 1")
    if not (label or "").strip():
        errors.append("label is required - phrase it as what happens when it fills")
    if errors:
        return _rejected(errors)
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone():
            return _rejected([f"campaign {campaign_id} not found"])
        if scope == "campaign":
            target_id = campaign_id
        elif not target_id or not conn.execute(_CLOCK_TARGET_SQL[scope], (target_id, campaign_id)).fetchone():
            return _rejected([f"{scope} {target_id!r} not found in this campaign"])
        if _PRIMARY_CLOCK_KIND.get(scope) == kind:
            existing = _primary_clock(conn, scope, target_id)
            if existing is not None and existing["status"] != "closed":
                return _rejected([f"this {scope} already has its {kind} clock ({existing['clock_id']})"],
                                 hint="clock(advance, scope, target_id, delta) moves it; for another track use kind doom/custom")
        return _new_clock(conn, campaign_id, scope, target_id, kind, label.strip(), max, current, direction)


def db_advance_clock(delta: int, reason: str = None, clock_id: str = None, scope: str = None, target_id: str = None):
    """Move a clock by delta (negative steps back). Identify it by clock_id, or by scope + target_id for the
    primary clock of an arc / scenario (progress) or actor (agenda)."""
    try:
        delta = int(delta)
    except (TypeError, ValueError):
        return _rejected(["delta must be a whole number"])
    with get_conn() as conn:
        if clock_id:
            row = conn.execute("SELECT * FROM clocks WHERE clock_id = ?", (clock_id,)).fetchone()
        elif scope in _PRIMARY_CLOCK_KIND and target_id:
            row = _primary_clock(conn, scope, target_id)
        else:
            return _rejected(["give clock_id, or scope arc/scenario/actor + target_id"],
                             hint="clock(list, campaign_id) shows every open clock with its id")
        if row is None:
            return _rejected([f"clock not found ({clock_id or (scope, target_id)})"])
        if row["status"] == "closed":
            return _rejected([f"clock {row['clock_id']} is closed"])
        if row["scope"] == "scenario":
            mw = conn.execute("SELECT s.scene_type FROM scenarios sc JOIN scenes s ON s.scene_id = sc.active_scene_id "
                              "WHERE sc.scenario_id = ? AND s.status = 'active'", (row["target_id"],)).fetchone()
            if mw and mw["scene_type"] == "meanwhile":
                return _rejected(["a MEANWHILE scene never moves the scenario clock - the PC made no progress in it. "
                                  "The focus actor's own agenda clock moves via world_actor(record_action) clock_delta."])
        view = _set_clock(conn, row["clock_id"], current=row["current"] + delta)
        view["delta_applied"] = view["current"] - row["current"]
        view["reason"] = reason
        return view


def db_list_clocks(campaign_id: str, scope: str = None, target_id: str = None, include_closed: bool = False):
    q, params = "SELECT * FROM clocks WHERE campaign_id = ?", [campaign_id]
    if scope:
        q += " AND scope = ?"
        params.append(scope)
    if target_id:
        q += " AND target_id = ?"
        params.append(target_id)
    if not include_closed:
        q += " AND status != 'closed'"
    q += " ORDER BY created_at, rowid"
    with get_conn() as conn:
        return {"clocks": [_clock_view(r) for r in conn.execute(q, params).fetchall()]}


def db_close_clock(clock_id: str, reason: str = None):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM clocks WHERE clock_id = ?", (clock_id,)).fetchone()
        if row is None:
            return _rejected([f"clock {clock_id} not found"])
        if row["status"] != "closed":
            conn.execute("UPDATE clocks SET status = 'closed', closed_at = ? WHERE clock_id = ?", (now_iso(), clock_id))
        view = _clock_view(conn.execute("SELECT * FROM clocks WHERE clock_id = ?", (clock_id,)).fetchone())
        view["reason"] = reason
        return view


# ---------------------------------------------------------------------------
# Tags (Drop 3; design §8/§14/§20/§22, plan 3.2). The only descriptor. A character's sheet hangs from the
# character itself (scope 'character', target_id): Concept, Skills, Gear, Frailty (+ PC Goal/Motive/Nemesis)
# are top-level slots; parent_tag_id only means "refines" (depth growth). Concept is required for PCs,
# optional otherwise - a generic character's name ("River Bandit") already says what it is.
# Expiry never deletes - lapsed/consumed tags drop out of active views.
# ---------------------------------------------------------------------------

TAG_SCOPES = ("world", "arc", "scenario", "scene", "character", "location", "conflict")
TAG_KINDS = ("concept", "skill", "gear", "frailty", "goal", "motive", "nemesis", "tag")
TAG_LIFESPANS = ("permanent", "arc", "scenario", "scene", "conflict", "boost")
TAG_ORIGINS = ("roll", "harm", "concede", "table", "manual")
_SHEET_KINDS = ("skill", "gear", "frailty", "goal", "motive", "nemesis")   # top-level slots beside the concept
_SINGLE_KINDS = ("concept", "frailty", "goal", "motive", "nemesis")       # one active top-level each
_PC_ONLY_KINDS = ("goal", "motive", "nemesis")
_BREADTH_KINDS = ("skill", "gear")                                        # new ones only between scenarios
PC_STARTING_SLOTS = {"skill": 2, "gear": 2}
RESOLVE_MAX = 6

# SQL expression for a character's concept phrase; format with the characters-table alias.
_CONCEPT_SQL = ("(SELECT phrase FROM tags WHERE scope = 'character' AND target_id = {a}.character_id "
                "AND kind = 'concept' AND status = 'active' ORDER BY created_at LIMIT 1)")


class _TagReject(Exception):
    """Raised inside a get_conn() block to roll the whole write back and return _rejected(errors)."""
    def __init__(self, errors, hint=None):
        super().__init__("; ".join(errors))
        self.errors, self.hint = list(errors), hint


def _concept_tag(conn, character_id):
    return conn.execute("SELECT * FROM tags WHERE scope = 'character' AND target_id = ? AND kind = 'concept' "
                        "AND status = 'active' ORDER BY created_at LIMIT 1", (character_id,)).fetchone()


def _tag_target_ok(conn, campaign_id, scope, target_id):
    if scope == "world":
        return True
    sql = _CLOCK_TARGET_SQL.get(scope)
    return bool(target_id and sql and conn.execute(sql, (target_id, campaign_id)).fetchone())


def _active_scenario(conn, campaign_id):
    r = conn.execute("SELECT active_scenario_id FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
    return r and r["active_scenario_id"]


def _top_level_count(conn, character_id, kind):
    return conn.execute("SELECT COUNT(*) FROM tags WHERE scope = 'character' AND target_id = ? AND kind = ? "
                        "AND status = 'active' AND parent_tag_id IS NULL", (character_id, kind)).fetchone()[0]


def _create_tag(conn, campaign_id, scope, target_id, phrase, kind="tag", lifespan=None, parent_tag_id=None,
                is_hidden=False, origin=None, enforce_growth=True, derived=False):
    """Validate + insert one tag; raises _TagReject. Returns the new row as a dict."""
    errs = []
    kind = kind or "tag"
    phrase = (phrase or "").strip()
    if scope not in TAG_SCOPES:
        errs.append(f"scope must be one of {', '.join(TAG_SCOPES)}")
    if kind not in TAG_KINDS:
        errs.append(f"kind must be one of {', '.join(TAG_KINDS)}")
    if not phrase:
        errs.append("phrase is required")
    if lifespan is None:
        lifespan = "permanent" if kind != "tag" else None
    if lifespan not in TAG_LIFESPANS:
        errs.append(f"lifespan must be one of {', '.join(TAG_LIFESPANS)} (required for plain tags)")
    if origin is not None and origin not in TAG_ORIGINS and not (derived and origin in DERIVED_TAG_ORIGINS):
        errs.append(f"origin must be one of {', '.join(TAG_ORIGINS)}")
    if errs:
        raise _TagReject(errs)
    if scope == "world":
        target_id = None
    if lifespan == "conflict" and not conn.execute("SELECT 1 FROM conflicts WHERE campaign_id = ? AND status = 'open'",
                                                   (campaign_id,)).fetchone():
        raise _TagReject(["lifespan 'conflict' needs an open conflict (conflict(start)) - otherwise use 'scene'"])
    if not _tag_target_ok(conn, campaign_id, scope, target_id):
        raise _TagReject([f"no {scope} {target_id!r} in this campaign"])
    if kind != "tag" and scope != "character":
        raise _TagReject([f"kind {kind!r} is a character-sheet slot - only valid with scope 'character'"])
    if kind != "tag" and lifespan != "permanent":
        raise _TagReject(["sheet tags (concept/skill/gear/frailty/goal/motive/nemesis) are permanent - "
                          "change one with action 'update' or 'lapse'"])
    parent = None
    if parent_tag_id:
        parent = conn.execute("SELECT * FROM tags WHERE tag_id = ?", (parent_tag_id,)).fetchone()
        if not parent or parent["campaign_id"] != campaign_id or parent["status"] != "active":
            raise _TagReject([f"parent_tag_id {parent_tag_id!r} is not an active tag in this campaign"])
        if parent["scope"] != scope or parent["target_id"] != target_id:
            raise _TagReject(["a child tag must sit on the same scope/target as its parent"])
        if parent["origin"] in DERIVED_TAG_ORIGINS:
            raise _TagReject([f"{parent['phrase']!r} is derived from a {parent['origin']} - a change there lapses it "
                              "and everything under it, so a hand-written tag can't refine it"],
                             hint="make it a top-level tag on the same character (no parent_tag_id)")
    if scope == "character":
        ent = conn.execute("SELECT entity_type FROM characters WHERE character_id = ?", (target_id,)).fetchone()
        is_pc = ent and ent["entity_type"] == "pc"
        if kind in _PC_ONLY_KINDS and not is_pc:
            raise _TagReject([f"{kind} is a PC-only slot (NPCs and factions get Concept/Skills/Gear/Frailty)"])
        # the CHARACTER (its name) is the root: slot tags sit at the top level (no parent); parent_tag_id
        # only ever means "this tag refines that one" (depth growth), so lapsing a tag can't reach its siblings
        if kind == "concept" and parent is not None:
            raise _TagReject(["a concept is a top-level slot - it can't refine another tag"])
        if kind in _SHEET_KINDS + ("concept",):
            if parent is None:   # top-level slot
                if kind in _SINGLE_KINDS and _top_level_count(conn, target_id, kind):
                    raise _TagReject([f"{target_id} already has an active {kind} - update or lapse it first"],
                                     hint="change it with tag(update)" + (
                                         " (or character(upsert) concept)" if kind == "concept" else ""))
                if (enforce_growth and is_pc and kind in _BREADTH_KINDS and _active_scenario(conn, campaign_id)
                        and _top_level_count(conn, target_id, kind) >= PC_STARTING_SLOTS[kind]):
                    raise _TagReject([f"a new top-level {kind} is breadth growth - only between scenarios "
                                      "(the sheet review after scenario(resolve))"],
                                     hint=f"mid-scenario, grow in depth: a child tag under an existing {kind} "
                                          "(parent_tag_id)")
            elif parent["kind"] != kind:
                raise _TagReject([f"a {kind} tag can't refine a {parent['kind']} tag - use kind "
                                  f"{parent['kind']!r} or 'tag' for a depth child"])

    tag_id = new_id("tag")
    conn.execute("INSERT INTO tags (tag_id, campaign_id, scope, target_id, parent_tag_id, kind, phrase, lifespan, "
                 "is_hidden, origin) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (tag_id, campaign_id, scope, target_id, parent["tag_id"] if parent else None, kind, phrase,
                  lifespan, 1 if is_hidden else 0, origin or "manual"))
    return dict(conn.execute("SELECT * FROM tags WHERE tag_id = ?", (tag_id,)).fetchone())


def _lapse_tree(conn, tag_id, status="lapsed") -> int:
    """Lapse/consume a tag and every active descendant. Returns how many rows changed."""
    ids, frontier = [], [tag_id]
    while frontier:
        ids += frontier
        marks = ",".join("?" * len(frontier))
        frontier = [r[0] for r in conn.execute(f"SELECT tag_id FROM tags WHERE parent_tag_id IN ({marks}) "
                                               "AND status = 'active'", frontier)]
    marks = ",".join("?" * len(ids))
    return conn.execute(f"UPDATE tags SET status = ?, lapsed_at = CURRENT_TIMESTAMP WHERE tag_id IN ({marks}) "
                        "AND status = 'active'", [status] + ids).rowcount


def _lapse_where(conn, where, params) -> int:
    """Lapse every active tag matching an SQL condition (lifespan/scope sweeps at resolve time)."""
    return conn.execute(f"UPDATE tags SET status = 'lapsed', lapsed_at = CURRENT_TIMESTAMP "
                        f"WHERE status = 'active' AND ({where})", params).rowcount


def _tag_view(t, show_status=False, show_hidden=False):
    v = {"tag_id": t["tag_id"], "phrase": t["phrase"], "kind": t["kind"], "lifespan": t["lifespan"]}
    if t.get("origin") and t["origin"] != "manual":
        v["origin"] = t["origin"]
    if show_hidden and t.get("is_hidden"):
        v["is_hidden"] = True
    if show_status:
        v["status"] = t["status"]
    return v


def _tag_rows(conn, campaign_id, where="1", params=(), include_lapsed=False, include_hidden=False):
    q = f"SELECT * FROM tags WHERE campaign_id = ? AND ({where})"
    if not include_lapsed:
        q += " AND status = 'active'"
    if not include_hidden:
        q += " AND COALESCE(is_hidden, 0) = 0"
    return rows_to_list(conn.execute(q + " ORDER BY created_at, rowid", (campaign_id, *params)).fetchall())


def _tag_tree(rows, include_lapsed=False, include_hidden=False):
    """Nest rows by parent_tag_id. A row whose parent isn't in the set (filtered out) becomes a root."""
    views = {r["tag_id"]: {**_tag_view(r, include_lapsed, include_hidden), "children": []} for r in rows}
    roots = []
    for r in rows:
        p = r.get("parent_tag_id")
        (views[p]["children"] if p in views else roots).append(views[r["tag_id"]])
    return roots


def _character_tags(conn, campaign_id, character_id, include_hidden=True):
    roots = _tag_tree(_tag_rows(conn, campaign_id, "scope = 'character' AND target_id = ?", (character_id,),
                                include_hidden=include_hidden), include_hidden=include_hidden)
    return sorted(roots, key=lambda t: t["kind"] != "concept")   # concept first, then the other slots/tags


def _hydration_errors(conn, character_id):
    """full_sheet = 1+ Skill and 1+ Frailty (+ a Concept for a PC). A non-PC's name can stand in for a concept."""
    have = {r[0] for r in conn.execute("SELECT DISTINCT kind FROM tags WHERE scope = 'character' AND target_id = ? "
                                       "AND status = 'active'", (character_id,))}
    ent = conn.execute("SELECT entity_type FROM characters WHERE character_id = ?", (character_id,)).fetchone()
    need = ("concept", "skill", "frailty") if ent and ent["entity_type"] == "pc" else ("skill", "frailty")
    return [f"full_sheet needs an active {k} tag" for k in need if k not in have]


def _resolve_clock(conn, campaign_id, character_id):
    """The PC's Resolve clock (created with the PC; lazily here for safety)."""
    row = conn.execute("SELECT * FROM clocks WHERE scope = 'character' AND target_id = ? AND kind = 'resolve' "
                       "AND status != 'closed' ORDER BY created_at LIMIT 1", (character_id,)).fetchone()
    if row is None:
        cid = new_id("clock")
        conn.execute("INSERT INTO clocks (clock_id, campaign_id, scope, target_id, kind, label, current, max, direction) "
                     "VALUES (?, ?, 'character', ?, 'resolve', 'Resolve', ?, ?, 'drain')",
                     (cid, campaign_id, character_id, RESOLVE_MAX, RESOLVE_MAX))
        row = conn.execute("SELECT * FROM clocks WHERE clock_id = ?", (cid,)).fetchone()
    return _clock_view(row)


# ---------------------------------------------------------------------------
# Memberships (Drop 3b): a character belongs to a faction/organization (itself a character). Both
# directions are one table; a member may belong to several; ending one keeps it as 'former' history.
# A member acting on a faction's behalf may draw on the faction's tags (its frailty can be turned
# against them too) - readers attach those as "factions": [{..., tags}] so nothing is copied.
# ---------------------------------------------------------------------------

FACTION_TYPES = ("faction", "organization")


def _faction_tags(conn, campaign_id, faction_id, include_hidden=False):
    """The tags a member can draw on: the faction's active top-level sheet tags (depth children ride along)."""
    return _tag_tree(_tag_rows(conn, campaign_id, "scope = 'character' AND target_id = ?", (faction_id,),
                               include_hidden=include_hidden), include_hidden=include_hidden)


def _member_factions(conn, campaign_id, character_id, with_tags=True, include_hidden=False):
    out = []
    for m in conn.execute("SELECT m.faction_id, m.role, c.name FROM memberships m JOIN characters c ON "
                          "c.character_id = m.faction_id WHERE m.member_id = ? AND m.status = 'active' "
                          "ORDER BY m.created_at", (character_id,)).fetchall():
        f = {"faction_id": m["faction_id"], "name": m["name"]}
        if m["role"]:
            f["role"] = m["role"]
        if with_tags:
            f["tags"] = _faction_tags(conn, campaign_id, m["faction_id"], include_hidden)
        out.append(f)
    return out


def _faction_members(conn, faction_id, ids_only=False):
    rows = conn.execute("SELECT m.member_id, m.role, c.name FROM memberships m JOIN characters c ON "
                        "c.character_id = m.member_id WHERE m.faction_id = ? AND m.status = 'active' "
                        "ORDER BY m.created_at", (faction_id,)).fetchall()
    if ids_only:
        return [r["member_id"] for r in rows]
    return [{"member_id": r["member_id"], "name": r["name"], **({"role": r["role"]} if r["role"] else {})} for r in rows]


def _add_membership(conn, campaign_id, member_id, faction_id, role=None):
    """Validate + upsert one active membership; raises _TagReject. Re-adding a former member reactivates it;
    re-adding an active one updates the role (when given)."""
    if not member_id or not faction_id:
        raise _TagReject(["member_id and faction_id are both required"])
    if member_id == faction_id:
        raise _TagReject(["a character can't be a member of itself"])
    rows = {r["character_id"]: r for r in conn.execute(
        "SELECT character_id, entity_type, name FROM characters WHERE campaign_id = ? AND character_id IN (?, ?)",
        (campaign_id, member_id, faction_id))}
    missing = [x for x in (member_id, faction_id) if x not in rows]
    if missing:
        raise _TagReject([f"no character {', '.join(missing)} in this campaign"])
    if rows[faction_id]["entity_type"] not in FACTION_TYPES:
        raise _TagReject([f"{rows[faction_id]['name']} is a {rows[faction_id]['entity_type']} - only a faction or "
                          "organization can have members"],
                         hint="make it entity_type faction/organization first (character(upsert)), if it is one")
    # no loops: the faction must not already sit (at any depth) inside the member
    frontier, seen = [faction_id], set()
    while frontier:
        nxt = []
        for f in frontier:
            for r in conn.execute("SELECT faction_id FROM memberships WHERE member_id = ? AND status = 'active'", (f,)):
                if r[0] == member_id:
                    raise _TagReject([f"{rows[faction_id]['name']} already belongs (directly or through another "
                                      f"faction) to {rows[member_id]['name']} - that would make a loop"])
                if r[0] not in seen:
                    seen.add(r[0])
                    nxt.append(r[0])
        frontier = nxt
    ex = conn.execute("SELECT * FROM memberships WHERE member_id = ? AND faction_id = ?", (member_id, faction_id)).fetchone()
    if ex:
        conn.execute("UPDATE memberships SET status = 'active', ended_at = NULL, role = COALESCE(?, role) "
                     "WHERE membership_id = ?", (role, ex["membership_id"]))
        return ex["membership_id"], ("updated" if ex["status"] == "active" else "rejoined")
    mid = new_id("mem")
    conn.execute("INSERT INTO memberships (membership_id, campaign_id, member_id, faction_id, role) VALUES (?, ?, ?, ?, ?)",
                 (mid, campaign_id, member_id, faction_id, role))
    return mid, "joined"


def db_manage_membership(action: str, campaign_id: str, member_id: str = None, faction_id: str = None,
                         role: str = None, character_id: str = None):
    """add (member_id, faction_id, role?) | end (member_id, faction_id) | list (character_id: its factions,
    and its members if it is a faction)."""
    action = (action or "").strip().lower()
    try:
        with get_conn() as conn:
            if action == "add":
                mid, how = _add_membership(conn, campaign_id, member_id, faction_id, (role or "").strip() or None)
                return {"action": "add", "membership_id": mid, "result": how, "member_id": member_id,
                        "faction_id": faction_id, "member_factions": _member_factions(conn, campaign_id, member_id, False),
                        "faction_members": _faction_members(conn, faction_id)}
            if action == "end":
                n = conn.execute("UPDATE memberships SET status = 'former', ended_at = CURRENT_TIMESTAMP WHERE "
                                 "member_id = ? AND faction_id = ? AND status = 'active' AND campaign_id = ?",
                                 (member_id, faction_id, campaign_id)).rowcount
                if not n:
                    return _rejected([f"{member_id} is not an active member of {faction_id}"])
                face = conn.execute("UPDATE world_actors SET face_id = NULL WHERE character_id = ? AND face_id = ?",
                                    (faction_id, member_id)).rowcount
                out = {"action": "end", "member_id": member_id, "faction_id": faction_id, "status": "former"}
                if face:
                    out["face_cleared"] = True
                    out["note"] = "they were the faction's face - name a new one (world_actor(upsert) face_id)"
                return out
            if action == "list":
                cid = character_id or member_id or faction_id
                ch = conn.execute("SELECT name, entity_type FROM characters WHERE character_id = ? AND campaign_id = ?",
                                  (cid, campaign_id)).fetchone()
                if not ch:
                    return _rejected([f"no character {cid!r} in this campaign"])
                out = {"character_id": cid, "name": ch["name"],
                       "factions": _member_factions(conn, campaign_id, cid, True, include_hidden=True)}
                if ch["entity_type"] in FACTION_TYPES:
                    out["members"] = _faction_members(conn, cid)
                former = conn.execute("SELECT m.faction_id, c.name FROM memberships m JOIN characters c ON c.character_id "
                                      "= m.faction_id WHERE m.member_id = ? AND m.status = 'former'", (cid,)).fetchall()
                if former:
                    out["former_factions"] = [{"faction_id": r[0], "name": r[1]} for r in former]
                return out
            return _rejected([f"unknown action {action!r} - add | end | list"])
    except _TagReject as e:
        return _rejected(e.errors, hint=e.hint)


def _attach_character_tags(conn, campaign_id, characters):
    """HUD helper: each character dict gets "concept" + "tags" (tree). Hidden tags included - GM view."""
    for c in characters or []:
        c["tags"] = _character_tags(conn, campaign_id, c["character_id"])
        c["concept"] = next((t["phrase"] for t in c["tags"] if t["kind"] == "concept"), None) or c.get("name")
        fs = _member_factions(conn, campaign_id, c["character_id"], include_hidden=True)
        if fs:
            c["factions"] = fs   # a member acting for a faction may draw on its tags


def _sheet_review(conn, campaign_id):
    """Scenario end (§20): the breadth-growth window is open until the next scenario(frame)."""
    pc = conn.execute("SELECT character_id, name FROM characters WHERE campaign_id = ? AND entity_type = 'pc' "
                      "AND status = 'active' ORDER BY created_at LIMIT 1", (campaign_id,)).fetchone()
    if not pc:
        return None
    return {"character_id": pc["character_id"], "name": pc["name"],
            "tags": _character_tags(conn, campaign_id, pc["character_id"]),
            "note": "Sheet review (between scenarios): the player may add a new top-level Skill or Gear, rewrite or "
                    "lapse a tag the story has outgrown, or update Goal/Motive/Nemesis (tag). New top-level "
                    "Skills/Gear are refused again once the next scenario is framed; depth growth (a child tag) "
                    "is allowed any time."}


def db_manage_tag(action: str, campaign_id: str, scope: str = None, target_id: str = None, phrase: str = None,
                  kind: str = "tag", lifespan: str = None, parent_tag_id: str = None, is_hidden: bool = None,
                  origin: str = None, tag_id: str = None):
    """create | update (phrase/is_hidden/lifespan) | lapse (tag + its depth children) | consume (boosts) |
    restore (bring a lapsed/consumed tag back). Nothing is ever deleted."""
    action = (action or "").strip().lower()
    try:
        with get_conn() as conn:
            if action == "create":
                row = _create_tag(conn, campaign_id, scope, target_id, phrase, kind, lifespan, parent_tag_id,
                                  is_hidden, origin)
                return {"action": "create", **_tag_view(row, True, True), "scope": row["scope"],
                        "target_id": row["target_id"], "parent_tag_id": row["parent_tag_id"]}
            if action not in ("update", "lapse", "consume", "restore"):
                return _rejected([f"unknown action {action!r} - create | update | lapse | consume | restore "
                                  "(tags are never deleted; lapse one instead)"])
            t = conn.execute("SELECT * FROM tags WHERE tag_id = ? AND campaign_id = ?", (tag_id, campaign_id)).fetchone()
            if not t:
                return _rejected([f"no tag {tag_id!r} in this campaign"])
            if t["origin"] in DERIVED_TAG_ORIGINS:
                tool = DERIVED_TAG_ORIGINS[t["origin"]]
                return _rejected([f"{t['phrase']!r} is derived from a {t['origin']} - the tag tool can't {action} it "
                                  f"(it would drift from the {'score' if t['origin'] == 'relationship' else 'stance'})"],
                                 hint=f"change the {t['origin']} with {tool}; the tag follows")
            if action == "update":
                sets = {}
                if phrase is not None:
                    if not phrase.strip():
                        return _rejected(["phrase can't be blank"])
                    sets["phrase"] = phrase.strip()
                if is_hidden is not None and bool(is_hidden) != bool(t["is_hidden"]):
                    sets["is_hidden"] = 1 if is_hidden else 0
                if lifespan is not None:
                    if lifespan not in TAG_LIFESPANS or (t["kind"] != "tag" and lifespan != "permanent"):
                        return _rejected([f"lifespan must be one of {', '.join(TAG_LIFESPANS)} "
                                          "(sheet tags stay permanent)"])
                    sets["lifespan"] = lifespan
                if sets:
                    conn.execute(f"UPDATE tags SET {', '.join(k + ' = ?' for k in sets)} WHERE tag_id = ?",
                                 (*sets.values(), tag_id))
                row = dict(conn.execute("SELECT * FROM tags WHERE tag_id = ?", (tag_id,)).fetchone())
                return {"action": "update", **_tag_view(row, True, True)}
            if action == "consume":
                if t["lifespan"] != "boost":
                    return _rejected(["only boosts are consumed - lapse other tags"])
                if t["status"] != "active":
                    return _rejected([f"tag is already {t['status']}"])
                _lapse_tree(conn, tag_id, "consumed")
                return {"action": "consume", "tag_id": tag_id, "phrase": t["phrase"], "status": "consumed"}
            if action == "lapse":
                if t["status"] != "active":
                    return _rejected([f"tag is already {t['status']}"])
                n = _lapse_tree(conn, tag_id)
                return {"action": "lapse", "tag_id": tag_id, "phrase": t["phrase"], "status": "lapsed", "lapsed": n}
            # restore
            if t["status"] == "active":
                return _rejected(["tag is already active"])
            if t["parent_tag_id"]:
                p = conn.execute("SELECT status FROM tags WHERE tag_id = ?", (t["parent_tag_id"],)).fetchone()
                if not p or p["status"] != "active":
                    return _rejected(["its parent tag isn't active - restore the parent first"])
            if t["kind"] in _SINGLE_KINDS and conn.execute(
                    "SELECT 1 FROM tags WHERE scope = 'character' AND target_id = ? AND kind = ? AND status = 'active' "
                    "AND parent_tag_id IS ?", (t["target_id"], t["kind"], t["parent_tag_id"])).fetchone():
                return _rejected([f"{t['target_id']} already has an active {t['kind']}"])
            conn.execute("UPDATE tags SET status = 'active', lapsed_at = NULL WHERE tag_id = ?", (tag_id,))
            return {"action": "restore", "tag_id": tag_id, "phrase": t["phrase"], "status": "active"}
    except _TagReject as e:
        return _rejected(e.errors, hint=e.hint)


def db_get_tags(campaign_id: str, scene_id: str = None, scope: str = None, target_id: str = None,
                include_lapsed: bool = False, include_hidden: bool = False):
    """Three views (§22): scene_id -> that scene's tags; scope (+ target_id) -> that node's tag tree;
    neither -> the full chart grouped by scope and target."""
    kw = {"include_lapsed": include_lapsed, "include_hidden": include_hidden}
    with get_conn() as conn:
        if scene_id:
            rows = _tag_rows(conn, campaign_id, "scope = 'scene' AND target_id = ?", (scene_id,), **kw)
            return {"view": "scene", "scene_id": scene_id, "tags": _tag_tree(rows, **kw)}
        if scope:
            if scope == "world":
                rows = _tag_rows(conn, campaign_id, "scope = 'world'", (), **kw)
            else:
                rows = _tag_rows(conn, campaign_id, "scope = ? AND target_id = ?", (scope, target_id), **kw)
            out = {"view": "node", "scope": scope, "target_id": target_id, "tags": _tag_tree(rows, **kw)}
            if scope == "character":
                fs = _member_factions(conn, campaign_id, target_id, include_hidden=include_hidden)
                if fs:
                    out["faction_tags"] = fs   # drawable when this character acts on the faction's behalf
            return out
        rows = _tag_rows(conn, campaign_id, **kw)
        names = {r["character_id"]: r["name"] for r in conn.execute(
            "SELECT character_id, name FROM characters WHERE campaign_id = ?", (campaign_id,))}
        names.update({r["location_id"]: r["name"] for r in conn.execute(
            "SELECT location_id, name FROM locations WHERE campaign_id = ?", (campaign_id,))})
        groups = {}
        for r in rows:
            groups.setdefault((r["scope"], r["target_id"]), []).append(r)
        chart = {}
        for (sc, tgt), rs in groups.items():
            entry = {"target_id": tgt, "tags": _tag_tree(rs, **kw)}
            if tgt in names:
                entry["name"] = names[tgt]
            chart.setdefault(sc, []).append(entry)
        return {"view": "chart", "chart": chart}


def db_create_arc(campaign_id: str, title: str, dramatic_question: str, progress_clock_max: int = 8,
                  archetype: str = None):
    """v6: archetype required (rise/survival/siege/exploration/intrigue/war/journey/revenge). Also
    returns carry_forward_from_previous_arc - every item the last resolved arc's retrospective marked
    carried_forward - so the new arc's arc(update_prep) can fold them in deliberately."""
    arch, err = _norm_archetype(archetype, ARC_ARCHETYPES, _ARC_ARCHETYPE_ALIASES)
    if err or arch is None:
        return _rejected([err or f"archetype is required: one of {', '.join(ARC_ARCHETYPES)}"], hint=_PREP_HINT)
    try:
        progress_clock_max = int(8 if progress_clock_max is None else progress_clock_max)
        if progress_clock_max < 1:
            raise ValueError
    except (TypeError, ValueError):
        return _rejected([f"progress_clock_max must be a whole number >= 1 (got {progress_clock_max!r})"])
    arc_id = new_id("arc")
    with get_conn() as conn:
        prev = conn.execute(
            """SELECT title, retrospective_json FROM arcs WHERE campaign_id = ? AND retrospective_json IS NOT NULL
               ORDER BY created_at DESC LIMIT 1""",
            (campaign_id,),
        ).fetchone()
        conn.execute(
            """INSERT INTO arcs (arc_id, campaign_id, title, dramatic_question, archetype)
               VALUES (?, ?, ?, ?, ?)""",
            (arc_id, campaign_id, title, dramatic_question, arch),
        )
        clock = _new_clock(conn, campaign_id, "arc", arc_id, "progress", dramatic_question, progress_clock_max)
        conn.execute("UPDATE campaigns SET active_arc_id = ? WHERE campaign_id = ?", (arc_id, campaign_id))
        sz_closed = conn.execute("UPDATE campaigns SET session_zero_done_at = ? WHERE campaign_id = ? AND "
                                 "session_zero_done_at IS NULL", (now_iso(), campaign_id)).rowcount
    carry = []
    if prev:
        retro = jl(prev["retrospective_json"], {}) or {}
        for key in ("threads", "long_fuse_reveals"):
            for item in retro.get(key, []) or []:
                if isinstance(item, dict) and item.get("disposition") == "carried_forward":
                    carry.append({"from_arc": prev["title"], "kind": key, **item})
    out = {"arc_id": arc_id, "campaign_id": campaign_id, "title": title, "archetype": arch, "clock": clock,
           "carry_forward_from_previous_arc": carry}
    if sz_closed:
        out["session_zero_closed"] = ("the first arc closes Session Zero - core truths, lethality and roster "
                                      "retirements now change only through change(propose) -> change(commit)")
    return out


def db_upsert_arc_prep(arc_id: str, prep_data_json: dict):
    """Merges by key: only the sub-fields actually PRESENT in prep_data_json (arc_themes,
    key_factions, long_fuse_reveals, next_scenario_hooks, archetype) are overwritten; any key the
    caller omits keeps its current stored value instead of being reset to []. Fixes a real data-loss
    bug where calling this with e.g. only {"arc_themes": [...]} wiped the sibling columns back to
    '[]'. v6: accepts *_json column names as synonyms; accepts 'archetype' (lets a legacy arc opt in);
    for arcs WITH an archetype, long_fuse_reveals are normalized like scenario secrets (reveal_id +
    truth) and question-shaped truths come back as warnings. long_fuse_reveals merge by reveal_id
    (_merge_secrets): send only the ones you're adding, editing, or dropping."""
    data = prep_data_json or {}
    incoming = _pick_kit(data, _ARC_KIT_FIELDS)
    warnings = []
    with get_conn() as conn:
        row = row_to_dict(conn.execute(
            "SELECT arc_themes_json, key_factions_json, long_fuse_reveals_json, next_scenario_hooks_json, archetype "
            "FROM arcs WHERE arc_id = ?",
            (arc_id,),
        ).fetchone())
        if row is None:
            raise ValueError(f"No arc found with arc_id={arc_id}")
        arch = row["archetype"]
        if "archetype" in data:
            arch, err = _norm_archetype(data["archetype"], ARC_ARCHETYPES, _ARC_ARCHETYPE_ALIASES)
            if err or arch is None:
                return _rejected([err or "archetype cannot be cleared"])
        lf_changes = []
        if "long_fuse_reveals" in incoming:
            res, errs, mw, lf_changes = _merge_secrets(jl(row["long_fuse_reveals_json"], []) or [],
                                                       incoming["long_fuse_reveals"], "long_fuse_reveals")
            if errs:
                return _rejected(errs, mw, _PREP_HINT)
            incoming["long_fuse_reveals"] = res
            warnings += mw
        if arch and "long_fuse_reveals" in incoming:
            norm, errors, w = _normalize_secrets(incoming["long_fuse_reveals"], "long_fuse_reveals")
            if errors:
                return _rejected(errors, w, _PREP_HINT)
            incoming["long_fuse_reveals"] = norm
            warnings += w
        for key, (column, _d) in _ARC_KIT_FIELDS.items():
            if key in incoming:
                row[column] = j(incoming[key])
        conn.execute(
            """UPDATE arcs SET arc_themes_json=?, key_factions_json=?, long_fuse_reveals_json=?,
               next_scenario_hooks_json=?, archetype=? WHERE arc_id = ?""",
            (row["arc_themes_json"], row["key_factions_json"], row["long_fuse_reveals_json"],
             row["next_scenario_hooks_json"], arch, arc_id),
        )
    out = {"arc_id": arc_id, "archetype": arch}
    for key, (column, default) in _ARC_KIT_FIELDS.items():
        out[key] = jl(row[column], default)
    out["warnings"] = warnings
    if lf_changes:
        out["secret_changes"] = lf_changes
    return out


def db_get_arc_prep(arc_id: str):
    """Read an Arc's full current prep kit (archetype, arc_themes, key_factions, long_fuse_reveals,
    next_scenario_hooks, retrospective) parsed back into lists - the companion getter
    arc(update_prep) needs: without it the only way to add one item to an existing list is for the
    caller to hold the full current contents in conversation memory, which doesn't survive a chat
    boundary. Call this before an arc(update_prep) call that's meant to ADD to a field."""
    with get_conn() as conn:
        row = row_to_dict(conn.execute(
            "SELECT arc_themes_json, key_factions_json, long_fuse_reveals_json, next_scenario_hooks_json, "
            "archetype, retrospective_json FROM arcs WHERE arc_id = ?",
            (arc_id,),
        ).fetchone())
    if row is None:
        raise ValueError(f"No arc found with arc_id={arc_id}")
    out = {"arc_id": arc_id, "archetype": row["archetype"]}
    for key, (column, default) in _ARC_KIT_FIELDS.items():
        out[key] = jl(row[column], default)
    out["retrospective"] = jl(row["retrospective_json"], None)
    out["world"] = _prep_world_block(arc_id=arc_id)
    return out


_SCENARIO_COLS = ", ".join(col for col, _d in _SCENARIO_KIT_FIELDS.values())


def db_upsert_scenario_prep(scenario_id: str, prep_data_json: dict):
    """Merges by key: only the sub-fields actually PRESENT in prep_data_json are overwritten; any key
    the caller omits keeps its current stored value instead of being reset to [] (mirrors
    db_upsert_arc_prep's merge-by-key fix). Secrets (reveals) merge by reveal_id - see _merge_secrets. v6: also takes pc_hooks, potential_scenes, opposition,
    stakes, and 'archetype' (lets a legacy scenario opt in); 'secrets' and *_json names accepted as
    synonyms. For a scenario WITH an archetype, the full merged kit is re-validated exactly like
    scenario(frame) - structural errors reject the write (nothing stored), heuristics come back as
    warnings. Legacy scenarios (archetype NULL) are stored as before, unvalidated."""
    data = prep_data_json or {}
    incoming = _pick_kit(data, _SCENARIO_KIT_FIELDS, _SCENARIO_KIT_ALIASES)
    with get_conn() as conn:
        row = row_to_dict(conn.execute(
            f"SELECT scenario_id, arc_id, archetype, {_SCENARIO_COLS} FROM scenarios WHERE scenario_id = ?",
            (scenario_id,),
        ).fetchone())
        if row is None:
            raise ValueError(f"No scenario found with scenario_id={scenario_id}")
        arch = row["archetype"]
        if "archetype" in data:
            arch, err = _norm_archetype(data["archetype"], SCENARIO_ARCHETYPES, _SCENARIO_ARCHETYPE_ALIASES)
            if err or arch is None:
                return _rejected([err or "archetype cannot be cleared"])
        merged = {k: jl(row[col], d) for k, (col, d) in _SCENARIO_KIT_FIELDS.items()}
        merge_w, secret_changes = [], []
        new_arc_list = None
        if "reveals" in incoming:
            rest, pulled, new_arc_list, perr, pch = _pull_from_arc(conn, row["arc_id"], incoming["reveals"])
            if perr:
                return _rejected(perr, [], _PREP_HINT)
            res, errs, merge_w, secret_changes = _merge_secrets(merged.get("reveals") or [], rest, "reveals")
            if errs:
                return _rejected(errs, merge_w, _PREP_HINT)
            have = {str(s.get("reveal_id")) for s in res if isinstance(s, dict)}
            clash = [str(s.get("reveal_id")) for s in pulled if str(s.get("reveal_id")) in have]
            if clash:
                return _rejected([f"reveals: pulled secret id(s) {', '.join(clash)} already used in this scenario"])
            incoming["reveals"] = res + pulled
            secret_changes += pch
        merged.update(incoming)
        if arch:
            arc = row_to_dict(conn.execute("SELECT arc_id, campaign_id, archetype FROM arcs WHERE arc_id = ?",
                                           (row["arc_id"],)).fetchone())
            merged, errors, warnings = _validate_scenario_kit(conn, arc, arch, merged, exclude_scenario_id=scenario_id)
            if errors:
                return _rejected(errors, warnings, _PREP_HINT)
            values = [j(merged[k]) for k in _SCENARIO_KIT_FIELDS]
        else:
            warnings = ["legacy scenario (no archetype): v6 prep checks skipped - pass {'archetype': ...} to opt in"]
            values = [j(merged[k]) if k in incoming else row[col] for k, (col, _d) in _SCENARIO_KIT_FIELDS.items()]
        sets = ", ".join(f"{col}=?" for col, _d in _SCENARIO_KIT_FIELDS.values())
        conn.execute(f"UPDATE scenarios SET {sets}, archetype=? WHERE scenario_id = ?", (*values, arch, scenario_id))
        if new_arc_list is not None:
            conn.execute("UPDATE arcs SET long_fuse_reveals_json = ? WHERE arc_id = ?", (j(new_arc_list), row["arc_id"]))
    world = _activate_onstage(scenario_id)
    warnings = merge_w + list(warnings)
    return {"scenario_id": scenario_id, "archetype": arch, **merged, "warnings": warnings,
            **({"secret_changes": secret_changes} if secret_changes else {}),
            **({"world": world} if world else {})}


def db_get_scenario_prep(scenario_id: str):
    """Read a Scenario's full current prep kit as parsed lists: archetype, pc_hooks, cast,
    key_locations, potential_scenes, reveals (secrets), opposition, stakes, plot_threads,
    scenario_themes, retrospective. The ONLY read path onto reveals_json - call this before
    reveal(trigger, scope='scenario', ...) to confirm the live reveal_id rather than recalling it
    from memory, and before an scenario(update_prep) call meant to ADD to a list."""
    with get_conn() as conn:
        row = row_to_dict(conn.execute(
            f"SELECT archetype, retrospective_json, {_SCENARIO_COLS} FROM scenarios WHERE scenario_id = ?",
            (scenario_id,),
        ).fetchone())
    if row is None:
        raise ValueError(f"No scenario found with scenario_id={scenario_id}")
    out = {"scenario_id": scenario_id, "archetype": row["archetype"]}
    for key, (col, default) in _SCENARIO_KIT_FIELDS.items():
        out[key] = jl(row[col], default)
    out["retrospective"] = jl(row["retrospective_json"], None)
    out["world"] = _prep_world_block(scenario_id=scenario_id)
    return out


def db_get_scenario_status(scenario_id: str = None, campaign_id: str = None):
    """Drop 7 (design §22 view 3): "where am I in this scenario" - one composite read for resuming after days away.
    Assembles state that already exists; tracks nothing new. scenario_id, else the campaign's active scenario.
    GM fields include unrevealed secrets; "text" is the player-safe block (no secrets, no hidden tags)."""
    with get_conn() as conn:
        if not scenario_id:
            if not campaign_id:
                return _rejected(["pass scenario_id, or campaign_id for its active scenario"])
            camp = conn.execute("SELECT active_scenario_id FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
            if camp is None:
                return _rejected([f"campaign {campaign_id} not found"])
            scenario_id = camp["active_scenario_id"]
            if not scenario_id:
                return _rejected(["no active scenario"], hint="scenario(frame) starts one; view(recap) covers the arc")
        sc = conn.execute("SELECT s.*, a.title AS arc_title, a.dramatic_question AS arc_question, a.campaign_id "
                          "FROM scenarios s JOIN arcs a ON a.arc_id = s.arc_id WHERE s.scenario_id = ?",
                          (scenario_id,)).fetchone()
        if sc is None:
            return _rejected([f"scenario {scenario_id} not found"])
        cid = sc["campaign_id"]
        clock = _clock_view(_primary_clock(conn, "scenario", scenario_id))
        scenes = conn.execute("SELECT scene_id, dramatic_question, status, scene_type, scene_summary, question_status "
                              "FROM scenes WHERE scenario_id = ? ORDER BY created_at, rowid", (scenario_id,)).fetchall()
        resolved = [s for s in scenes if s["status"] == "resolved"]
        open_scene = next((dict(s) for s in scenes if s["status"] == "active"), None)
        q = ("SELECT * FROM clocks WHERE campaign_id = ? AND status != 'closed' AND kind NOT IN ('progress', 'resolve') "
             "AND ((scope = 'scenario' AND target_id = ?)")
        params = [cid, scenario_id]
        if open_scene:
            q += " OR (scope = 'scene' AND target_id = ?)"
            params.append(open_scene["scene_id"])
        clocks = [_clock_view(r) for r in conn.execute(q + ") ORDER BY created_at, rowid", params).fetchall()]
        live = _open_conflict(conn, cid)
        conflict = _conflict_view(conn, live) if live is not None else None
        risk = _takeout_risk(conn, cid)
        threads = jl(sc["plot_threads_json"], []) or []
        secrets = [r for r in (jl(sc["reveals_json"], []) or []) if isinstance(r, dict)]
        unrevealed = [{"reveal_id": r.get("reveal_id"), "truth": r.get("truth")} for r in secrets if not _is_revealed(r)]
        n_revealed = len(secrets) - len(unrevealed)
        last = resolved[-1] if resolved else None
    out = {"scenario_id": scenario_id, "title": sc["title"], "status": sc["status"], "archetype": sc["archetype"],
           "dramatic_question": sc["dramatic_question"], "inciting_incident": sc["inciting_incident"],
           "arc": {"arc_id": sc["arc_id"], "title": sc["arc_title"], "dramatic_question": sc["arc_question"]},
           "clock": clock, "scenes": {"resolved": len(resolved), "total": len(scenes)},
           "open_scene": open_scene, "clocks": clocks, "threads": threads,
           "secrets": {"revealed": n_revealed, "unrevealed": unrevealed}}
    if last:
        out["last_scene"] = {"summary": last["scene_summary"], "question_status": last["question_status"]}
    if conflict:
        out["open_conflict"] = conflict
    if risk:
        out["takeout_risk"] = risk
    # player-safe block
    lines = [f"SCENARIO: {sc['title']}", f"Question: {sc['dramatic_question']}"]
    if clock:
        lines.append(f"Progress: {clock['current']}/{clock['max']}")
    lines.append(f"Scenes played: {len(resolved)}" + (" (one open now)" if open_scene else ""))
    if last and last["scene_summary"]:
        lines.append(f"Last time: {last['scene_summary']}")
    if open_scene:
        lines.append(f"Now: {open_scene['dramatic_question']}" +
                     (f" [{open_scene['scene_type']}]" if open_scene.get("scene_type") else ""))
    for c in clocks:
        lines.append(f"Clock - {c['label']}: {c['current']}/{c['max']}")
    if conflict:
        lines.append(f"Open {conflict['kind']}: {conflict['stakes']}")
        for side, nodes in conflict["sides"].items():
            for n in nodes:
                if "resolve" in n:
                    lines.append(f"  {n['name']}: Resolve {n['resolve']}/{n['resolve_max']}")
        if conflict.get("tally"):
            t = conflict["tally"]
            lines.append(f"  Score: you {t.get('pc', 0)} - them {t.get('opposition', 0)} (first to {conflict.get('contest_target')})")
    open_threads = [t if isinstance(t, str) else (t.get("item") or t.get("thread") or t.get("name") or "")
                    for t in threads]
    open_threads = [t for t in open_threads if t]
    if open_threads:
        lines.append("Threads: " + "; ".join(open_threads))
    if n_revealed:
        lines.append(f"Uncovered so far: {n_revealed}")
    out["text"] = "\n".join(lines)
    return out


def db_frame_scenario(arc_id: str, title: str, inciting_incident: str, dramatic_question: str,
                      prep_kit_json: dict = None, archetype: str = None):
    """v6: archetype required; the prep kit (8-step Lazy DM shape) is validated before anything is
    written - structural errors reject the call, heuristics come back as warnings alongside the new
    scenario_id. recent_archetypes is returned so the anti-repeat rule is visible."""
    prep_kit_json = prep_kit_json or {}
    archetype = archetype or prep_kit_json.get("archetype")
    arch, err = _norm_archetype(archetype, SCENARIO_ARCHETYPES, _SCENARIO_ARCHETYPE_ALIASES)
    if err or arch is None:
        return _rejected([err or f"archetype is required: one of {', '.join(SCENARIO_ARCHETYPES)}"], hint=_PREP_HINT)
    incoming = _pick_kit(prep_kit_json, _SCENARIO_KIT_FIELDS, _SCENARIO_KIT_ALIASES)
    kit = {k: incoming.get(k, d) for k, (_c, d) in _SCENARIO_KIT_FIELDS.items()}
    scenario_id = new_id("scen")
    with get_conn() as conn:
        arc = row_to_dict(conn.execute("SELECT arc_id, campaign_id, archetype FROM arcs WHERE arc_id = ?",
                                       (arc_id,)).fetchone())
        if not arc:
            return {"error": f"arc {arc_id} not found"}
        rest, pulled, new_arc_list, perr, _pch = _pull_from_arc(conn, arc_id, kit.get("reveals") or [])
        if perr:
            return _rejected(perr, [], _PREP_HINT)
        kit["reveals"] = list(rest) + pulled
        kit, errors, warnings = _validate_scenario_kit(conn, arc, arch, kit)
        if errors:
            return _rejected(errors, warnings, _PREP_HINT)
        recent = _recent_scenario_archetypes(conn, arc["campaign_id"], limit=3)
        cols = [col for col, _d in _SCENARIO_KIT_FIELDS.values()]
        conn.execute(
            f"""INSERT INTO scenarios (scenario_id, arc_id, title, inciting_incident, dramatic_question, archetype,
                                       {', '.join(cols)})
                VALUES (?, ?, ?, ?, ?, ?, {', '.join('?' * len(cols))})""",
            (scenario_id, arc_id, title, inciting_incident, dramatic_question, arch,
             *[j(kit[k]) for k in _SCENARIO_KIT_FIELDS]),
        )
        _new_clock(conn, arc["campaign_id"], "scenario", scenario_id, "progress", dramatic_question, 6)
        if new_arc_list is not None:
            conn.execute("UPDATE arcs SET long_fuse_reveals_json = ? WHERE arc_id = ?", (j(new_arc_list), arc_id))
        conn.execute(
            "UPDATE campaigns SET active_scenario_id = ? WHERE campaign_id = ?",
            (scenario_id, arc["campaign_id"]),
        )
    world = _activate_onstage(scenario_id)
    return {"scenario_id": scenario_id, "arc_id": arc_id, "title": title, "archetype": arch,
            "secret_count": len(kit["reveals"]), "warnings": warnings, "recent_archetypes": recent,
            **({"world": world} if world else {}),
            **({"check_tables": _ct} if (_ct := _hint_now(scenario_id, "scenario_framing", by="scenario")) else {})}


def _check_dispositions(items, label, allowed, errors):
    if not isinstance(items, list):
        errors.append(f"retrospective.{label} must be a list")
        return []
    for i, it in enumerate(items):
        if not isinstance(it, dict) or it.get("disposition") not in allowed:
            errors.append(f"retrospective.{label}[{i}] needs disposition one of {', '.join(allowed)}")
    return items




def db_resolve_scenario(scenario_id: str, outcome: str, scenario_summary: str, retrospective_json: dict = None,
                        arc_question_status: str = None, actor_updates: list = None, npc_dispositions: list = None):
    """Also NULLs the owning campaign's active_scenario_id - without this, a resolved scenario
    stays 'active' from the campaign's point of view forever.

    v6: retrospective_json = {threads: [{item, disposition: resolved|carried_forward|dropped}],
    secrets: [{reveal_id, disposition: carried_forward|promoted_to_arc|dropped}] covering EVERY
    unrevealed secret, stakes_outcome: "what the PC actually gained/lost"}. Required for v6
    scenarios (archetype set); optional for legacy ones. Side effects: promoted_to_arc secrets are
    appended to the arc's long_fuse_reveals; carried_forward threads/secrets to the arc's
    next_scenario_hooks - so nothing carried forward lives only in chat memory.

    v8: arc_question_status ("open: <what's outstanding>" / "answered: <how>") is the arc progress
    checkpoint - required by the MCP tool, stored on the scenario; next_step says what to do now.

    v10: actor_updates = [{character_id, update, clock_delta?, current_move?, state?, reason?, vacuum?}] -
    one per roster actor that was on stage (prep cast/opposition, present in a scene, or its face was).
    npc_dispositions = [{character_id, disposition: promote|fold_in|stay|gone, agenda? (promote), tempo?,
    into? (fold_in: the actor it joins), vacuum? (gone: ground it held), note?}] - one per prep cast/
    opposition character that isn't already an actor or an actor's member. Required for v6 scenarios.
    Then the engine runs the quiet-actor floor, dormant wake checks, vacuum succession and the
    newcomer check, and returns what's due under "world"."""
    err = _question_status_error(arc_question_status, "arc_question_status")
    if err:
        return _rejected([err])
    retro = _coerce_json(retrospective_json)
    warnings = []
    with get_conn() as conn:
        row = row_to_dict(conn.execute(
            "SELECT scenario_id, arc_id, title, archetype, reveals_json FROM scenarios WHERE scenario_id = ?",
            (scenario_id,),
        ).fetchone())
        if not row:
            return {"error": f"scenario {scenario_id} not found"}
        _camp = conn.execute("SELECT campaign_id FROM arcs WHERE arc_id = ?", (row["arc_id"],)).fetchone()
        if _camp and _death_pending(conn, _camp[0]):
            return _rejected(["the PC's death is pending - conflict(resolve_death) first"])
        if _camp and _harm_owed(conn, _camp[0]):
            return _rejected(["the last taken-out still owes its lasting harm tag"], hint=_HARM_OWED_HINT)
        strict = bool(row["archetype"])
        world_errs = _validate_world_close(conn, scenario_id, actor_updates, npc_dispositions)
        if world_errs and not strict:
            warnings.extend(world_errs)
            world_errs = []
        reveals = jl(row["reveals_json"], []) or []
        unrevealed = {str(r.get("reveal_id")): r for r in reveals
                      if isinstance(r, dict) and r.get("reveal_id") and not _is_revealed(r)}
        if retro is None:
            if strict:
                return _rejected(["retrospective_json is required to close a v6 scenario: {threads, secrets, "
                                  "stakes_outcome}"] + world_errs, hint="Every unrevealed secret needs a disposition: "
                                  + ", ".join(unrevealed) if unrevealed else None)
            warnings.append("legacy scenario closed without a retrospective")
        else:
            errors = []
            if not isinstance(retro, dict):
                return _rejected(["retrospective_json must be an object {threads, secrets, stakes_outcome}"])
            threads = _check_dispositions(retro.get("threads", []), "threads", THREAD_DISPOSITIONS, errors)
            secrets = _check_dispositions(retro.get("secrets", []), "secrets", SECRET_DISPOSITIONS, errors)
            covered = {str(s.get("reveal_id")) for s in secrets if isinstance(s, dict)}
            missing = [rid for rid in unrevealed if rid not in covered]
            if missing:
                (errors if strict else warnings).append(
                    f"retrospective.secrets missing unrevealed secret(s): {', '.join(missing)} - each needs "
                    "carried_forward / promoted_to_arc / dropped (if it was actually revealed, reveal(trigger) first)")
            if not str(retro.get("stakes_outcome", "")).strip():
                (errors if strict else warnings).append("retrospective.stakes_outcome required - what did the PC "
                                                        "actually gain or lose?")
            if errors or world_errs:
                return _rejected(errors + world_errs, warnings)
            # Persist carried/promoted items onto the arc so they outlive this chat.
            arc = row_to_dict(conn.execute(
                "SELECT long_fuse_reveals_json, next_scenario_hooks_json FROM arcs WHERE arc_id = ?", (row["arc_id"],)
            ).fetchone())
            if arc:
                long_fuse = jl(arc["long_fuse_reveals_json"], []) or []
                hooks = jl(arc["next_scenario_hooks_json"], []) or []
                for t in threads:
                    if t.get("disposition") == "carried_forward":
                        hooks.append(f"[carried from '{row['title']}'] {t.get('item', '')}")
                for s in secrets:
                    src = unrevealed.get(str(s.get("reveal_id")))
                    if not src:
                        continue
                    if s.get("disposition") == "promoted_to_arc":
                        promo = {"reveal_id": f"{scenario_id}:{src['reveal_id']}", "truth": _secret_truth(src),
                                 "discovery_paths": src.get("discovery_paths", []), "is_revealed": False,
                                 "from_scenario": row["title"]}
                        for keep in ("clues_found", "source_actor_id", "written_at_clock", "core", "antagonist_id"):
                            if src.get(keep):
                                promo[keep] = src[keep]
                        long_fuse.append(promo)
                    elif s.get("disposition") == "carried_forward":
                        hooks.append(f"[carried secret from '{row['title']}'] {_secret_truth(src)}")
                conn.execute("UPDATE arcs SET long_fuse_reveals_json = ?, next_scenario_hooks_json = ? WHERE arc_id = ?",
                             (j(long_fuse), j(hooks), row["arc_id"]))
        conn.execute(
            "UPDATE scenarios SET status = ?, scenario_summary = ?, retrospective_json = ? WHERE scenario_id = ?",
            (outcome, scenario_summary, j(retro) if retro is not None else None, scenario_id),
        )
        _close_clocks(conn, "scenario", scenario_id)
        camp_row = conn.execute("SELECT campaign_id FROM arcs WHERE arc_id = ?", (row["arc_id"],)).fetchone()
        abandoned, heat_decay = [], []
        if camp_row:
            # no conflict outlives its scenario
            for c in conn.execute("SELECT * FROM conflicts WHERE campaign_id = ? AND status = 'open'",
                                  (camp_row["campaign_id"],)).fetchall():
                abandoned.append(_close_conflict(conn, c, "abandoned", "scenario ended with it unresolved"))
            # Heat decays for every entity the PC stayed off the radar of this scenario (no risky roll against it)
            risked = {r[0] for r in conn.execute(
                "SELECT json_extract(result_json, '$.heat.target_id') FROM oracle_log WHERE kind = 'action' AND "
                "scene_id IN (SELECT scene_id FROM scenes WHERE scenario_id = ?)", (scenario_id,))}
            for h in conn.execute("SELECT character_id, name, heat FROM characters WHERE campaign_id = ? AND heat > 0",
                                  (camp_row["campaign_id"],)).fetchall():
                if h["character_id"] in risked:
                    continue
                new = max(0, h["heat"] - HEAT_DECAY_PER_SCENARIO)
                conn.execute("UPDATE characters SET heat = ? WHERE character_id = ?", (new, h["character_id"]))
                heat_decay.append({"character_id": h["character_id"], "name": h["name"], "from": h["heat"], "to": new,
                                   **({"band_crossed": f"{_heat_band(h['heat'])} -> {_heat_band(new)}"}
                                      if _heat_band(new) != _heat_band(h["heat"]) else {})})
        # lapse (never delete): tags on the scenario and its scenes, every scenario/scene-length tag and
        # boost in the campaign, and conflict-length tags (no conflict outlives its scenario)
        expired = _lapse_where(conn, "campaign_id = ? AND ((scope = 'scenario' AND target_id = ?) OR (scope = 'scene' "
                               "AND target_id IN (SELECT scene_id FROM scenes WHERE scenario_id = ?)) OR lifespan IN "
                               "('scenario', 'scene', 'boost', 'conflict'))",
                               (camp_row and camp_row["campaign_id"], scenario_id, scenario_id)) if camp_row else 0
        sheet_review = _sheet_review(conn, camp_row["campaign_id"]) if camp_row else None
        open_scenes = [r["scene_id"] for r in conn.execute(
            "SELECT scene_id FROM scenes WHERE scenario_id = ? AND status = 'active'", (scenario_id,)).fetchall()]
        if arc_question_status is not None:
            conn.execute("UPDATE scenarios SET arc_question_status = ? WHERE scenario_id = ?",
                         (arc_question_status, scenario_id))
        arc_clock = _primary_clock(conn, "arc", row["arc_id"])
        conn.execute(
            "UPDATE campaigns SET active_scenario_id = NULL WHERE active_scenario_id = ?",
            (scenario_id,),
        )
    # A scenario can't end with its last scene still running: close it exactly as resolve_scene would
    # (scene tags and boosts lapse). Left open, it kept its tags live forever.
    for sid in open_scenes:
        db_resolve_scene(sid, None, "(closed automatically when its scenario was resolved)")
        warnings.append(f"scene {sid} was still active - closed it with the scenario (call resolve_scene "
                        f"before scenario(resolve) so it gets a real summary)")
    aqs = (arc_question_status or "").strip().lower()
    world = _world_on_resolve_scenario(scenario_id, camp_row and camp_row["campaign_id"], actor_updates,
                                       npc_dispositions, arc_boundary=aqs.startswith("answered"))
    if aqs.startswith("answered"):
        next_step = ("the arc's dramatic question is answered - run ARC RESOLUTION now (arc_summary + "
                     "retrospective, arc(resolve)), then the Curtain Call and the new-chat instruction")
    elif aqs.startswith("open") and arc_clock and arc_clock["current"] >= arc_clock["max"]:
        next_step = (f"the arc clock is full ({arc_clock['current']}/{arc_clock['max']}) but you marked its question open - say in one line why the arc "
                     "continues, or resolve it; then the Curtain Call and the new-chat instruction")
    else:
        next_step = "Curtain Call epilogue, then tell the player to start a new chat for the next scenario"
    return {"scenario_id": scenario_id, "outcome": outcome, "scenario_summary": scenario_summary,
            "retrospective_stored": retro is not None, "tags_lapsed": expired,
            **({"sheet_review": sheet_review} if sheet_review else {}),
            **({"conflicts_abandoned": abandoned} if abandoned else {}),
            **({"heat_decay": heat_decay} if heat_decay else {}),
            "scenes_closed": open_scenes, "next_step": next_step, "warnings": warnings,
            **({"world": world} if world else {})}


def db_resolve_arc(arc_id: str, outcome: str, arc_summary: str, retrospective_json: dict = None):
    """Also NULLs the owning campaign's active_arc_id (same reasoning as db_resolve_scenario).

    v6: retrospective_json REQUIRED (legacy arcs too) = {threads: [{item, disposition:
    resolved|carried_forward|dropped}], long_fuse_reveals: [{reveal_id or item, disposition:
    resolved|carried_forward|dropped}]}. carried_forward items are handed to the next arc(create) call
    automatically (its carry_forward_from_previous_arc return)."""
    retro = _coerce_json(retrospective_json)
    if not isinstance(retro, dict):
        return _rejected(["retrospective_json is required to close an arc: {threads: [...], long_fuse_reveals: "
                          "[...]}, each item {item|reveal_id, disposition: resolved|carried_forward|dropped}"])
    errors, warnings = [], []
    _check_dispositions(retro.get("threads", []), "threads", THREAD_DISPOSITIONS, errors)
    lf = _check_dispositions(retro.get("long_fuse_reveals", []), "long_fuse_reveals", THREAD_DISPOSITIONS, errors)
    with get_conn() as conn:
        row = conn.execute("SELECT long_fuse_reveals_json FROM arcs WHERE arc_id = ?", (arc_id,)).fetchone()
        if not row:
            return {"error": f"arc {arc_id} not found"}
        reveals = jl(row["long_fuse_reveals_json"], []) or []
        unrevealed = [r for r in reveals if not _is_revealed(r)
                      and not (isinstance(r, str) and r.strip().upper().startswith("RESOLVED"))]
        keyed = {str(r["reveal_id"]) for r in unrevealed if isinstance(r, dict) and r.get("reveal_id")}
        covered = {str(x.get("reveal_id")) for x in lf if isinstance(x, dict) and x.get("reveal_id")}
        missing = sorted(keyed - covered)
        if missing:
            errors.append(f"retrospective.long_fuse_reveals missing: {', '.join(missing)}")
        unkeyed = len(unrevealed) - len(keyed)
        if unkeyed and len(lf) < len(unrevealed):
            warnings.append(f"{len(unrevealed)} open long-fuse reveal(s) but only {len(lf)} disposition(s) given - "
                            "check none were skipped")
        if errors:
            return _rejected(errors, warnings)
        conn.execute(
            "UPDATE arcs SET status = ?, arc_summary = ?, retrospective_json = ? WHERE arc_id = ?",
            (outcome, arc_summary, j(retro), arc_id),
        )
        _close_clocks(conn, "arc", arc_id)
        camp_row = conn.execute("SELECT campaign_id FROM arcs WHERE arc_id = ?", (arc_id,)).fetchone()
        expired = _lapse_where(conn, "campaign_id = ? AND ((scope = 'arc' AND target_id = ?) OR lifespan = 'arc')",
                               (camp_row["campaign_id"], arc_id)) if camp_row else 0
        conn.execute("UPDATE campaigns SET active_arc_id = NULL WHERE active_arc_id = ?", (arc_id,))
    return {"arc_id": arc_id, "outcome": outcome, "arc_summary": arc_summary, "tags_lapsed": expired,
            "warnings": warnings}


def db_frame_scene(scenario_id: str, location_id: str, dramatic_question: str, present_npc_ids: list = None,
                    start_time: str = None, elapsed_hours: float = None, incoming: bool = False,
                    focus_actor_id: str = None):
    """Refuses to open a second scene while the scenario already has one marked active (sets/reads
    scenarios.active_scene_id) - this is the real-world failure mode that produced two concurrently
    'active' scenes in play before this check existed: call resolve_scene on the open one first.

    v10: elapsed_hours = in-world hours since the previous scene ended (required by the MCP tool,
    optional here for internal callers - omitted = clock untouched + a warning). It advances the
    campaign's numeric world clock, which is what pokes land against and what the stir check's gap
    bucket reads. incoming = this scene is a message/visitor/report arriving (letters and reports
    surface only in incoming scenes).

    Drop 4: the scene's type comes from the Scene Type die rolled when the previous scene closed (the first
    scene of a campaign is dramatic). A meanwhile scene cuts away from the PC: focus_actor_id (a non-PC
    character) is required, the PC doesn't move, and PC news waits for a scene the PC is in."""
    if elapsed_hours is not None:
        try:
            elapsed_hours = float(elapsed_hours)
        except (TypeError, ValueError):
            return _rejected([f"elapsed_hours must be a number of in-world hours (got {elapsed_hours!r})"])
        if elapsed_hours < 0:
            return _rejected(["elapsed_hours can't be negative - it is time since the previous scene ended"])
    v10_warnings = []
    with get_conn() as conn:
        existing_active = conn.execute(
            "SELECT active_scene_id FROM scenarios WHERE scenario_id = ?", (scenario_id,)
        ).fetchone()
        if existing_active and existing_active["active_scene_id"]:
            stale = conn.execute(
                "SELECT scene_id, status FROM scenes WHERE scene_id = ?", (existing_active["active_scene_id"],)
            ).fetchone()
            if stale and stale["status"] == "active":
                return {
                    "error": f"scenario {scenario_id} already has an active scene ({stale['scene_id']}) - "
                             f"call resolve_scene on it before framing a new one"
                }
        camp_id = _scenario_campaign(conn, scenario_id)
        if camp_id and _death_pending(conn, camp_id):
            return _rejected(["the PC's death is pending - conflict(resolve_death) first"])
        if camp_id and _harm_owed(conn, camp_id):
            return _rejected(["the last taken-out still owes its lasting harm tag"], hint=_HARM_OWED_HINT)
        prev = conn.execute("""SELECT s.next_scene_type FROM scenes s JOIN scenarios sc ON sc.scenario_id = s.scenario_id
                               JOIN arcs ar ON ar.arc_id = sc.arc_id WHERE ar.campaign_id = ? AND s.status = 'resolved'
                               ORDER BY s.rowid DESC LIMIT 1""", (camp_id,)).fetchone()
        scene_type = (prev and prev["next_scene_type"]) or "dramatic"
        type_note = None
        focus = None
        if scene_type == "meanwhile":
            pc_now = _pc_id(conn, camp_id)
            others = conn.execute("SELECT 1 FROM characters WHERE campaign_id = ? AND character_id != ? AND status = 'active' "
                                  "LIMIT 1", (camp_id, pc_now or "")).fetchone()
            if not others:
                scene_type, type_note = "quiet", "the die said meanwhile, but there's no one else to cut to yet - quiet instead"
            else:
                focus = _resolve_char_ref(conn, camp_id, focus_actor_id) if focus_actor_id else None
                if not focus or focus == pc_now:
                    return _rejected(["the Scene Type die came up MEANWHILE: this scene cuts away from the PC - give "
                                      "focus_actor_id (a non-PC character: whose scene is it?)"],
                                     hint="usually a world actor with something brewing (world_actor(list)); the PC "
                                          "stays where they are")
        elif focus_actor_id:
            v10_warnings.append(f"focus_actor_id ignored - this is a {scene_type} scene, not a meanwhile")
        scene_id = new_id("scene")
        _rh = conn.execute("SELECT day_rhythm_json FROM campaigns WHERE campaign_id = ?", (camp_id,)).fetchone()
        _rhythm = jl(_rh["day_rhythm_json"], None) if _rh else None
        if start_time and scene_type == "meanwhile":
            v10_warnings.append("start_time ignored - a MEANWHILE happens NOW (simultaneous with the PC); it can't "
                                "move the campaign clock, least of all backward")
            start_time = None
        if start_time:
            _set_game_time(conn, camp_id, start_time)   # a scene's start IS the in-world now
        else:
            cur = conn.execute("SELECT current_game_time FROM campaigns WHERE campaign_id = ?", (camp_id,)).fetchone()
            start_time = (cur and cur["current_game_time"]) or now_iso()
        present_npc_ids = present_npc_ids or []
        world_clock = _advance_world_clock(conn, camp_id, elapsed_hours)
        if elapsed_hours is None:
            v10_warnings.append("elapsed_hours not given - world clock not advanced (pokes and the stir check's "
                                "gap read the world clock; pass hours since the previous scene)")
        conn.execute(
            """INSERT INTO scenes (scene_id, scenario_id, location_id, dramatic_question, start_time, elapsed_hours,
                                    world_clock_at, incoming, scene_type, focus_actor_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (scene_id, scenario_id, location_id, dramatic_question, start_time, elapsed_hours, world_clock,
             1 if incoming else 0, scene_type, focus),
        )
        conn.execute("UPDATE scenarios SET active_scene_id = ? WHERE scenario_id = ?", (scene_id, scenario_id))
        # v7: framing a scene at a location puts the PC(s) and the present NPCs there.
        loc_row = conn.execute("SELECT campaign_id FROM locations WHERE location_id = ?", (location_id,)).fetchone()
        if loc_row:
            conn.execute("UPDATE locations SET is_discovered = 1 WHERE location_id = ?", (location_id,))
            if scene_type != "meanwhile":   # a cut-away leaves the PC where they are
                conn.execute("UPDATE characters SET current_location_id = ? WHERE campaign_id = ? AND entity_type = 'pc' "
                             "AND status = 'active'", (location_id, loc_row["campaign_id"]))
            for character_id in present_npc_ids:
                conn.execute("UPDATE characters SET current_location_id = ? WHERE character_id = ?",
                             (location_id, character_id))
        for character_id in present_npc_ids:
            conn.execute(
                "INSERT OR IGNORE INTO scene_npcs (scene_id, character_id) VALUES (?, ?)",
                (scene_id, character_id),
            )
    world_block = _world_on_frame_scene(scene_id)
    return {
        "scene_id": scene_id, "scenario_id": scenario_id, "location_id": location_id,
        "dramatic_question": dramatic_question,
        "scene_type": scene_type, "scene_type_meaning": SCENE_TYPE_MEANING[scene_type],
        **({"focus_actor_id": focus} if focus else {}), **({"scene_type_note": type_note} if type_note else {}),
        "present_npc_ids": present_npc_ids, "start_time": start_time,
        **({"clock_note": _clock_note(start_time, _rhythm)} if _rhythm else {}),
        "world_clock_hours": world_clock, "elapsed_hours": elapsed_hours, "incoming": bool(incoming),
        **world_block,
        **({"check_tables": _ct} if (_ct := _hint_now(scenario_id, "scene_open", location_id, by="scenario")) else {}),
        **({"warnings": v10_warnings} if v10_warnings else {}),
    }


def db_update_scene_npcs(scene_id: str, character_ids: list, mode: str = "add"):
    """Add/remove/replace which characters (NPCs, subordinates, factions-as-characters) are
    present in a scene. mode: 'add' (default, NPC enters), 'remove' (NPC leaves/dies/flees),
    or 'set' (replace the full present roster, e.g. correcting a mistake)."""
    with get_conn() as conn:
        if mode == "remove":
            for character_id in character_ids:
                conn.execute(
                    "DELETE FROM scene_npcs WHERE scene_id = ? AND character_id = ?",
                    (scene_id, character_id),
                )
        else:
            if mode == "set":
                conn.execute("DELETE FROM scene_npcs WHERE scene_id = ?", (scene_id,))
            for character_id in character_ids:
                conn.execute(
                    "INSERT OR IGNORE INTO scene_npcs (scene_id, character_id) VALUES (?, ?)",
                    (scene_id, character_id),
                )
        present = rows_to_list(conn.execute(
            """SELECT c.* FROM scene_npcs sn JOIN characters c ON c.character_id = sn.character_id
               WHERE sn.scene_id = ?""",
            (scene_id,),
        ).fetchall())
    return {"scene_id": scene_id, "mode": mode, "present_npcs": present}


def _secrets_review(scenario_id: str):
    """GM-only: every unrevealed secret in this scenario (plus a count of the arc's long-fuse ones), so the
    GM looks at the working answers once per scene (Morgan, 2026-12-17). None when there are none."""
    with get_conn() as conn:
        row = conn.execute("SELECT s.reveals_json, a.long_fuse_reveals_json FROM scenarios s "
                           "JOIN arcs a ON a.arc_id = s.arc_id WHERE s.scenario_id = ?", (scenario_id,)).fetchone()
    if not row:
        return None

    def brief(items):
        out = []
        for s in jl(items, []) or []:
            if not isinstance(s, dict) or _is_revealed(s) or not s.get("reveal_id"):
                continue
            e = {"reveal_id": s["reveal_id"], "truth": _secret_truth(s), "clues_caught": len(s.get("clues_found") or [])}
            if s.get("core"):
                e["core"] = True
            if s.get("source_actor_id"):
                e["actor_written"] = True
            out.append(e)
        return out

    sc, lf = brief(row["reveals_json"]), brief(row["long_fuse_reveals_json"])
    fresh = [e for e, s in zip(lf, [x for x in (jl(row["long_fuse_reveals_json"], []) or [])
                                    if isinstance(x, dict) and not _is_revealed(x) and x.get("reveal_id")])
             if s.get("during_scenario") == scenario_id]
    if not sc and not lf:
        return None
    # Arc long-fuse lists grow across scenarios (promotions, actor secrets) - measured at 23 entries / ~4.8k
    # chars in a real campaign - so they're a count here; they're read in full at every scenario frame/close.
    return {"scenario": sc,
            "arc_long_fuse": (f"{len(lf) - len(fresh)} other unrevealed long-fuse secret(s) on the arc - arc(get_prep) "
                              "only if this scene touched arc-level matters" if len(lf) > len(fresh) else "none"),
            **({"new_from_actors": fresh,
                "new_from_actors_note": "written by offscreen actors during this scenario; they live on the arc and "
                                        "can surface from there. Pull one in (scenario(update_prep) {reveal_id, "
                                        "from_arc: true}) only if it bears on THIS scenario's question."}
               if fresh else {}),
            "check": "GM-only. Did this scene make any of these untrue or pointless? Did the player voice a theory "
                     "better than one? Did the PC catch a piece of one (reveal(clue))? Revise or drop with "
                     "scenario(update_prep) / arc(update_prep), sending only the changed entries. A revision must fit "
                     "every clue caught. Nothing to change is the usual answer - then move on."}


def db_resolve_scene(scene_id: str, end_time: str, scene_summary: str, archive_json_path: str = None,
                     bookkeeping: str = None, question_status: str = None, relationship_shifts: list = None):
    """Lapses the scene's tags and every scene-length tag and boost in the campaign (conflict-length tags
    stay until the conflict ends), clears the scenario's active_scene_id (so frame_scene can open the
    next one), and counts the scene in scenes_since_last_chat_boundary (bookkeeping only since Drop 7).

    v8 checkpoints (required by the MCP tool, optional here for internal callers): bookkeeping = what
    the end-of-scene sweep caught and persisted, or "none"; question_status = "open: <what's still
    outstanding>" or "answered: <how>" for the SCENARIO's dramatic question. Both are stored on the
    scene; next_step in the reply says what to do now. end_time (in-world) becomes the campaign clock.
    relationship_shifts (v11): feelings that moved this scene - [{character_id, delta, why}] (toward the PC) or
    [{source_id, target_id, delta, why}]; all checked before anything is written, applied like relationship(feel).
    turns_logged_this_scene (reply): how many log_story_event calls landed for this scene_id. A non-meanwhile
    scene closing at 0 gets next_step prefixed with a backfill instruction - log_story_event has no status
    gate, so turns can still be logged for this scene_id after it's resolved, from this chat's own context,
    before it scrolls out of reach."""
    err = _question_status_error(question_status, "question_status")
    if err:
        return _rejected([err])
    shifts = relationship_shifts or []
    if not isinstance(shifts, list) or not all(isinstance(x, dict) for x in shifts):
        return _rejected(["relationship_shifts must be a list of {character_id, delta, why} objects"])
    serr = []
    for i, x in enumerate(shifts):
        if not str(x.get("why") or "").strip():
            serr.append(f"relationship_shifts[{i}]: why is required - one line, what moved them")
        if not (x.get("character_id") or (x.get("source_id") and x.get("target_id"))):
            serr.append(f"relationship_shifts[{i}]: give character_id (toward the PC) or source_id + target_id")
        d = x.get("delta")
        if isinstance(d, bool) or not isinstance(d, int) or d == 0:
            serr.append(f"relationship_shifts[{i}]: delta must be a nonzero whole number")
    if serr:
        return _rejected(serr)
    with get_conn() as conn:
        pre = _scene_row(conn, scene_id)
        turns_logged = conn.execute(
            "SELECT COUNT(*) FROM story_events WHERE scene_id = ?", (scene_id,)
        ).fetchone()[0]
        if pre and _death_pending(conn, pre["campaign_id"]):
            return _rejected(["the PC's death is pending - put the choices to the player, then conflict(resolve_death)"])
        if pre and _harm_owed(conn, pre["campaign_id"]):
            return _rejected(["the PC was taken out and the lasting harm tag hasn't been minted"], hint=_HARM_OWED_HINT)
        if pre and pre["status"] == "active" and pre["scene_type"] == "meanwhile" and pre["focus_actor_id"]:
            fa = pre["focus_actor_id"]
            if conn.execute("SELECT 1 FROM world_actors WHERE character_id = ?", (fa,)).fetchone():
                shown = any((jl(e["detail_json"], {}) or {}).get("meanwhile_scene_id") == scene_id
                            for e in conn.execute("SELECT detail_json FROM actor_events WHERE character_id = ? AND "
                                                  "status = 'done'", (fa,)).fetchall())
                if not shown:
                    pend = conn.execute("SELECT event_id, kind FROM actor_events WHERE character_id = ? AND "
                                        "status = 'pending' ORDER BY created_at LIMIT 1", (fa,)).fetchone()
                    return _rejected([f"this MEANWHILE showed {_char_name(conn, fa)} acting - record it first: "
                                      "world_actor(record_action) with at least one secret (what the PC will run into)"
                                      + (f", passing event_id={pend['event_id']} (their pending {pend['kind']})"
                                         if pend else "")])
        rel_out = []
        if shifts:
            if not pre:
                return _rejected([f"no scene {scene_id!r}"])
            try:
                checked = [(_check_relationship(conn, pre["campaign_id"], x.get("source_id") or x.get("character_id"),
                                                x.get("target_id") or "pc", None, x["delta"]), x) for x in shifts]
            except _TagReject as e:
                return _rejected(["relationship_shifts: " + m for m in e.errors], hint=e.hint)
            for (src, tgt, ttype), x in checked:
                rel_out.append(_apply_relationship(conn, pre["campaign_id"], src, tgt, ttype, x["delta"],
                                                   str(x["why"]).strip()))
        if pre and pre["scene_type"] == "meanwhile":
            end_time = None   # a cutaway can't move the campaign clock
        die, next_type = _roll_scene_type()
        type_note = None
        if pre and pre["scene_type"] == "meanwhile" and next_type == "meanwhile":
            next_type = "quiet"   # Morgan: never two cutaways in a row - play goes back to the PC
            type_note = "the die said meanwhile again - never two cutaways in a row, so quiet instead"
        conn.execute(
            "UPDATE scenes SET status='resolved', end_time=?, scene_summary=?, bookkeeping_note=?, question_status=?, "
            "next_scene_type=? WHERE scene_id = ?",
            (end_time, scene_summary, bookkeeping, question_status, next_type, scene_id),
        )
        refill = None
        if pre:   # D7: Resolve refills every scene - unless a conflict is still open (it refills when that closes)
            if _open_conflict(conn, pre["campaign_id"]):
                refill = "held - a conflict is still open (Resolve refills when it closes)"
            else:
                r = _refill_pc_resolve(conn, pre["campaign_id"])
                refill = r and r["current"]
        sc_row = conn.execute("SELECT scenario_id FROM scenes WHERE scene_id = ?", (scene_id,)).fetchone()
        sc_clock = sc_row and _primary_clock(conn, "scenario", sc_row["scenario_id"])
        _close_clocks(conn, "scene", scene_id)
        camp_of_scene = conn.execute(
            """SELECT ar.campaign_id AS campaign_id FROM scenes s JOIN scenarios sc ON sc.scenario_id = s.scenario_id
               JOIN arcs ar ON ar.arc_id = sc.arc_id WHERE s.scene_id = ?""", (scene_id,)).fetchone()
        expired = _lapse_where(conn, "campaign_id = ? AND ((scope = 'scene' AND target_id = ? AND lifespan != 'conflict') "
                               "OR lifespan IN ('scene', 'boost'))",
                               (camp_of_scene["campaign_id"], scene_id)) if camp_of_scene else 0
        conn.execute(
            "UPDATE scenarios SET active_scene_id = NULL WHERE active_scene_id = ?",
            (scene_id,),
        )
        campaign_row = conn.execute(
            """SELECT ar.campaign_id as campaign_id FROM scenes s
               JOIN scenarios sc ON sc.scenario_id = s.scenario_id
               JOIN arcs ar ON ar.arc_id = sc.arc_id
               WHERE s.scene_id = ?""",
            (scene_id,),
        ).fetchone()
        if campaign_row:
            if end_time:
                _set_game_time(conn, campaign_row["campaign_id"], end_time)
            conn.execute(
                """UPDATE campaigns SET scenes_since_last_chat_boundary = scenes_since_last_chat_boundary + 1
                   WHERE campaign_id = ?""",
                (campaign_row["campaign_id"],),
            )
    next_step = "frame the next scene in this scenario when the fiction calls for it"
    qs = (question_status or "").strip().lower()
    if qs.startswith("answered"):
        next_step = ("the scenario's dramatic question is answered - run ENDING A SCENARIO now (load "
                     "facet-scenario-architect section D); don't frame another scene in it")
    elif qs.startswith("open") and sc_clock and sc_clock["current"] >= sc_clock["max"]:
        next_step = ("the scenario clock is full but you marked the question open - tell the player in one line "
                     "why it continues, or close it (ENDING A SCENARIO)")
    if turns_logged == 0 and pre and pre["scene_type"] != "meanwhile":
        next_step = ("0 turns were logged for this scene via log_story_event - if real play happened here "
                     "(not just color), backfill one log_story_event call per turn from this chat's own context "
                     "right now, same scene_id, before anything else: it's unrecoverable once this chat scrolls "
                     "past. ") + next_step
    world = _world_on_resolve_scene(scene_id)
    out = {"scene_id": scene_id, "end_time": end_time, "scene_summary": scene_summary,
           "archive_json_path": archive_json_path, "tags_lapsed": expired, "next_step": next_step,
           "turns_logged_this_scene": turns_logged,
           "next_scene": {"die": die, "type": next_type, "meaning": SCENE_TYPE_MEANING[next_type],
                          **({"note": type_note} if type_note else {})}}
    if refill is not None:
        out["pc_resolve"] = refill
    if rel_out:
        out["relationships"] = rel_out
        if any(r.get("tags_for_review") for r in rel_out):
            out["next_step"] = _REVIEW_STEP + "; then " + next_step
    if world:
        out["world"] = world
    if sc_row and not qs.startswith("answered"):
        review = _secrets_review(sc_row["scenario_id"])
        if review:
            out["secrets_review"] = review
    return out


# ---------------------------------------------------------------------------
# Characters, Relationships, Knowledge
# ---------------------------------------------------------------------------

def db_list_characters(campaign_id: str, name_filter: str = None, entity_type: str = None):
    """List characters/NPCs/factions for a campaign (character_id, name, entity_type,
    hydration_status, concept, status), optionally filtered by a case-insensitive substring of the
    name and/or entity_type. Exists so callers can check whether an NPC/faction already exists
    (by name) BEFORE calling character(upsert), instead of guessing and risking a duplicate row -
    there was previously no tool that could do this; the characters table can only ever be looked
    up BY character_id otherwise, and get_hud_state only returns PCs plus the current scene's
    present NPCs, not the full campaign roster."""
    query = (
        f"SELECT character_id, name, entity_type, hydration_status, "
        f"COALESCE({_CONCEPT_SQL.format(a='characters')}, name) AS concept, "
        "status, created_at FROM characters WHERE campaign_id = ?"
    )
    params = [campaign_id]
    if name_filter:
        query += " AND name LIKE ?"
        params.append(f"%{name_filter}%")
    if entity_type:
        query += " AND entity_type = ?"
        params.append(entity_type)
    query += " ORDER BY name, created_at"
    with get_conn() as conn:
        rows = conn.execute(query, params).fetchall()
    return {"characters": rows_to_list(rows)}


def _seed_disposition(conn, campaign_id, character_id, is_pc, given, value, required):
    """v11 decision 4: a non-PC's starting feeling toward the PC, stated on purpose (raises _TagReject)."""
    if is_pc:
        if given:
            raise _TagReject(["disposition_to_pc is for non-PCs (how they feel about the PC)"])
        return None
    pc_id = _pc_id(conn, campaign_id)
    if not given:
        if required and pc_id:
            raise _TagReject(["disposition_to_pc is required when creating a non-PC: how do they feel about the PC? "
                              "-5 hostile .. 0 indifferent .. +5 devoted"],
                             hint="0 is a fine answer for strangers - it just has to be a decision")
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not -5 <= value <= 5:
        raise _TagReject([f"disposition_to_pc must be a whole number -5..+5 (got {value!r})"])
    if not pc_id:
        raise _TagReject(["there's no PC yet - create the PC first, then set disposition_to_pc"])
    if conn.execute("SELECT 1 FROM relationships WHERE source_entity_id = ? AND target_entity_id = ?",
                    (character_id, pc_id)).fetchone():
        raise _TagReject(["this character already has a disposition toward the PC"],
                         hint="change it with relationship(feel) (a delta)")
    src, tgt, ttype = _check_relationship(conn, campaign_id, character_id, pc_id, None, value)
    r = _apply_relationship(conn, campaign_id, src, tgt, ttype, value, "starting disposition")
    return {"score": r["disposition_score"], "band": r["band"], "tag": r["tag"]}


def db_upsert_character(character_data: dict, require_disposition: bool = False):
    """Create a character, or make a PARTIAL update (only keys present are touched).

    Tags-only sheet (Drop 3): the sheet lives in tags, not columns. Keys:
      name, entity_type, hydration_status, voice_and_mannerisms, knowledge_graph, current_location_id,
      heat, status (active|dead)
      concept - creates the concept tag, or rewrites its phrase on update
      sheet   - {concept, skills: [..], gear: [..], frailty, goal, motive, nemesis}: writes the slot tags in
                one go. For a PC on create it must be the full Loner sheet (exactly 2 skills, 2 gear, 1 frailty,
                goal, motive; nemesis optional). Partial sheets are fine for NPCs/factions.
    The sheet hangs from the character itself; concept is a slot like the others (required for a PC,
    optional for anyone else - a generic character's name can say what it is).
    hydration_status (D8): full_sheet = 1+ skill + 1+ frailty (+ concept for a PC) - checked; sketch =
    anything lighter.
    Omitted on create = whichever the tags qualify for. A new PC also gets its Resolve clock (6, drain).
    disposition_to_pc (v11, -5..+5): how a non-PC feels about the PC - writes the relationship + its hidden band
    tag in the same call. require_disposition (the MCP tool passes True): creating a non-PC while a PC exists
    must state it (0 is a valid answer). On update it only seeds a character that has none yet.
    Any other key is rejected (never silently dropped)."""
    data = dict(character_data or {})
    unknown = sorted(k for k in data if k not in _CHAR_KEYS)
    if unknown:
        return _rejected([f"unknown field(s) {', '.join(unknown)} - nothing was written"],
                         hint="accepted keys: " + ", ".join(sorted(_CHAR_KEYS)) + ". Skills, gear, frailty, goal, "
                              "motive and nemesis go inside sheet (or one at a time via tag).")
    character_id = data.get("character_id") or new_id("char")
    campaign_id = data.get("campaign_id")
    sheet = data.get("sheet") or {}
    if sheet and not isinstance(sheet, dict):
        return _rejected(["sheet must be an object {concept, skills, gear, frailty, goal, motive, nemesis}"])
    concept = data.get("concept") if "concept" in data else sheet.get("concept")
    simple = {"name": None, "entity_type": None, "hydration_status": None, "voice_and_mannerisms": None,
              "knowledge_graph_json": j, "current_location_id": None, "heat": None, "status": None}
    aliases = {"knowledge_graph": "knowledge_graph_json"}
    try:
        with get_conn() as conn:
            existing = conn.execute("SELECT * FROM characters WHERE character_id = ?", (character_id,)).fetchone()
            fields = {}
            for k, v in data.items():
                col = aliases.get(k, k)
                if col in simple:
                    fields[col] = simple[col](v) if simple[col] else v
            if existing:
                camp = existing["campaign_id"]
                if campaign_id and campaign_id != camp:
                    fields["campaign_id"] = campaign_id
                    camp = campaign_id
                want_hyd = fields.pop("hydration_status", None)
                if fields:
                    conn.execute(f"UPDATE characters SET {', '.join(k + ' = ?' for k in fields)} WHERE character_id = ?",
                                 (*fields.values(), character_id))
                is_pc = (fields.get("entity_type") or existing["entity_type"]) == "pc"
            else:
                if not campaign_id:
                    return {"error": "campaign_id is required to create a new character (character_id "
                                     f"{character_id!r} did not match any existing character)"}
                camp = campaign_id
                fields.setdefault("name", "Unnamed")
                fields.setdefault("entity_type", "npc")
                want_hyd = fields.pop("hydration_status", None)
                is_pc = fields["entity_type"] == "pc"
                if is_pc and sheet:
                    errs = _pc_sheet_errors(sheet)
                    if errs:
                        raise _TagReject(errs, hint="a new PC's sheet is Concept, 2 Skills, 2 Gear, 1 Frailty, Goal, "
                                                    "Motive, and a Nemesis if one is known yet")
                cols = ["character_id", "campaign_id", "hydration_status"] + list(fields)
                conn.execute(f"INSERT INTO characters ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                             (character_id, campaign_id, "sketch", *fields.values()))
                if is_pc:
                    _resolve_clock(conn, campaign_id, character_id)
            # --- concept + sheet slots -> tags
            if concept is not None:
                root = _concept_tag(conn, character_id)
                if root is not None:
                    conn.execute("UPDATE tags SET phrase = ? WHERE tag_id = ?", (str(concept).strip(), root["tag_id"]))
                else:
                    _create_tag(conn, camp, "character", character_id, concept, "concept", "permanent")
            for kind, key in (("skill", "skills"), ("gear", "gear"), ("frailty", "frailty"), ("goal", "goal"),
                              ("motive", "motive"), ("nemesis", "nemesis")):
                vals = sheet.get(key)
                for phrase in ([vals] if isinstance(vals, str) else (vals or [])):
                    if str(phrase or "").strip():
                        _create_tag(conn, camp, "character", character_id, phrase, kind, "permanent",
                                    enforce_growth=not existing)
            # --- hydration
            errs = _hydration_errors(conn, character_id)
            if want_hyd == "full_sheet" and errs:
                raise _TagReject(errs, hint="add the missing tags (sheet / tag), then set full_sheet")
            if want_hyd not in (None, "sketch", "full_sheet"):
                raise _TagReject(["hydration_status must be sketch or full_sheet"])
            hyd = want_hyd or (None if existing else ("sketch" if errs else "full_sheet"))
            if hyd:
                conn.execute("UPDATE characters SET hydration_status = ? WHERE character_id = ?", (hyd, character_id))
            toward_pc = _seed_disposition(conn, camp, character_id, is_pc, "disposition_to_pc" in data,
                                          data.get("disposition_to_pc"), require_disposition and not existing)
            row = dict(conn.execute("SELECT * FROM characters WHERE character_id = ?", (character_id,)).fetchone())
            if toward_pc:
                row["toward_pc"] = toward_pc
            row["concept"] = (_concept_tag(conn, character_id) or {"phrase": None})["phrase"]
            row["tags"] = _character_tags(conn, camp, character_id)
            if is_pc:
                row["resolve"] = _resolve_clock(conn, camp, character_id)
            fs = _member_factions(conn, camp, character_id, with_tags=False)
            if fs:
                row["factions"] = fs
            if row["entity_type"] in FACTION_TYPES:
                row["members"] = _faction_members(conn, character_id)
            if not existing and row["entity_type"] in ("faction", "organization"):
                added = _auto_track_faction(conn, camp, character_id, row["name"])
                if added:
                    row["added_to_arc_key_factions"] = added
            if not existing and row["entity_type"] in ("npc", "pc"):
                hint = _check_tables_hint(conn, camp, f"{row['entity_type']}_creation")
                if hint:
                    row["check_tables"] = hint
            return row
    except _TagReject as e:
        return _rejected(e.errors, hint=e.hint)


_CHAR_KEYS = {"character_id", "campaign_id", "name", "entity_type", "hydration_status", "voice_and_mannerisms",
              "knowledge_graph", "knowledge_graph_json", "current_location_id", "heat", "status", "concept",
              "sheet", "disposition_to_pc"}


def _pc_sheet_errors(sheet):
    def items(key):
        v = sheet.get(key)
        return [x for x in ([v] if isinstance(v, str) else (v or [])) if str(x or "").strip()]
    errs = []
    if not str(sheet.get("concept") or "").strip():
        errs.append("sheet.concept is required")
    for key, n in (("skills", 2), ("gear", 2)):
        if len(items(key)) != n:
            errs.append(f"sheet.{key} needs exactly {n} (got {len(items(key))})")
    for key in ("frailty", "goal", "motive"):
        if len(items(key)) != 1:
            errs.append(f"sheet.{key} needs exactly 1")
    if len(items("nemesis")) > 1:
        errs.append("sheet.nemesis is one (or none yet)")
    return errs


def _auto_track_faction(conn, campaign_id, character_id, name):
    """v8: a new faction/organization goes straight into the active arc's key_factions (the old
    per-turn FACTION TRACKER CHECK existed only to make the Showrunner remember to do this)."""
    camp = conn.execute("SELECT active_arc_id FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
    if not camp or not camp["active_arc_id"]:
        return None
    arc = conn.execute("SELECT key_factions_json FROM arcs WHERE arc_id = ?", (camp["active_arc_id"],)).fetchone()
    facs = jl(arc["key_factions_json"], []) or [] if arc else []
    nm = (name or "").strip().lower()
    for f in facs:
        if isinstance(f, dict) and (f.get("character_id") == character_id or (nm and str(f.get("name", "")).strip().lower() == nm)):
            return None
    facs.append({"character_id": character_id, "name": name, "note": "auto-added when created - add what they want"})
    conn.execute("UPDATE arcs SET key_factions_json = ? WHERE arc_id = ?", (j(facs), camp["active_arc_id"]))
    return camp["active_arc_id"]


# ---------------------------------------------------------------------------------------------------------
# v11 relationship tags (design §23 + Morgan 2026-12-17)
# ---------------------------------------------------------------------------------------------------------
_REL_TARGET_TYPES = ("character", "faction", "organization", "subordinate", "location")
_ENTITY_TO_TARGET_TYPE = {"pc": "character", "npc": "character", "faction": "faction",
                          "organization": "organization", "subordinate": "subordinate"}


def _disposition_band(score):
    """-5..+5 -> band key (None at 0)."""
    return next((k for lo, hi, k, _ in DISPOSITION_BANDS if lo <= (score or 0) <= hi), None)


def _band_phrase(band, target_name):
    fmt = next((f for _, _, k, f in DISPOSITION_BANDS if k == band), None)
    return fmt.format(t=target_name) if fmt else None


def _entity_ref(conn, campaign_id, ref):
    """(id, name, kind) for a character ('pc' alias / unique name ok) or location in this campaign, else None.
    kind = the character's entity_type, or 'location'."""
    cid = _resolve_char_ref(conn, campaign_id, ref)
    if cid:
        r = conn.execute("SELECT character_id, name, entity_type FROM characters WHERE character_id = ?", (cid,)).fetchone()
        return (r[0], r[1], r[2])
    r = conn.execute("SELECT location_id, name FROM locations WHERE location_id = ? AND campaign_id = ?",
                     (ref, campaign_id)).fetchone()
    return (r[0], r[1], "location") if r else None


def _swap_derived_tag(conn, campaign_id, holder_id, old_tag_id, phrase, origin):
    """Lapse the holder's current derived tag (if any) and mint the new one (if phrase). Returns new tag_id/None."""
    if old_tag_id:
        _lapse_tree(conn, old_tag_id)
    if not phrase:
        return None
    return _create_tag(conn, campaign_id, "character", holder_id, phrase, lifespan="permanent", is_hidden=True,
                       origin=origin, derived=True)["tag_id"]


def _tags_for_review(conn, holder_id):
    """The holder's other active plain tags (not sheet slots, not derived, not boosts): after a band/stance change
    the GM says the same turn whether each still holds ("Owes the PC a favor" when he turns hostile)."""
    marks = ",".join("?" * len(DERIVED_TAG_ORIGINS))
    return [{"tag_id": r[0], "phrase": r[1], "lifespan": r[2]} for r in conn.execute(
        f"SELECT tag_id, phrase, lifespan FROM tags WHERE scope = 'character' AND target_id = ? AND status = 'active' "
        f"AND kind = 'tag' AND lifespan != 'boost' AND COALESCE(origin, 'manual') NOT IN ({marks}) "
        f"ORDER BY created_at, rowid", [holder_id] + list(DERIVED_TAG_ORIGINS))]


_REVIEW_STEP = ("a feeling/stance changed - tags_for_review lists that character's other tags: say THIS TURN which "
                "still hold, which lapse (tag(lapse)), which change - even 'all still hold'")


def _check_relationship(conn, campaign_id, source_id, target_id, target_type, delta):
    """Validate one disposition change; raises _TagReject. Returns (src, tgt, target_type)."""
    errs = []
    src = _entity_ref(conn, campaign_id, source_id)
    tgt = _entity_ref(conn, campaign_id, target_id)
    if not src or src[2] == "location":
        errs.append(f"source {source_id!r} is not a character in this campaign (the one who holds the feeling)")
    if not tgt:
        errs.append(f"target {target_id!r} is not a character or location in this campaign")
    if target_type is not None and target_type not in _REL_TARGET_TYPES:
        errs.append(f"target_type must be one of {', '.join(_REL_TARGET_TYPES)} (or omit it - inferred)")
    if isinstance(delta, bool) or not isinstance(delta, int):
        errs.append("disposition change must be a whole number")
    if src and tgt and src[0] == tgt[0]:
        errs.append("source and target are the same")
    if errs:
        raise _TagReject(errs)
    ttype = target_type or ("location" if tgt[2] == "location" else _ENTITY_TO_TARGET_TYPE.get(tgt[2], "character"))
    return src, tgt, ttype


def _apply_relationship(conn, campaign_id, src, tgt, ttype, delta, notes=""):
    """Write one (already-checked) disposition change and keep the derived band tag in sync."""
    row = conn.execute("SELECT * FROM relationships WHERE campaign_id=? AND source_entity_id=? AND target_entity_id=?",
                       (campaign_id, src[0], tgt[0])).fetchone()
    old = row["disposition_score"] if row else 0
    new = max(-5, min(5, (old or 0) + delta))
    if row:
        rel_id, tag_id = row["relationship_id"], row["current_tag_id"]
        conn.execute("UPDATE relationships SET disposition_score=?, notes=? WHERE relationship_id=?",
                     (new, notes or row["notes"], rel_id))
    else:
        rel_id, tag_id = new_id("rel"), None
        conn.execute("INSERT INTO relationships (relationship_id, campaign_id, source_entity_id, target_entity_id, "
                     "target_type, disposition_score, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (rel_id, campaign_id, src[0], tgt[0], ttype, new, notes))
    ob, nb = _disposition_band(old), _disposition_band(new)
    out = {"relationship_id": rel_id, "source_id": src[0], "source": src[1], "target_id": tgt[0], "target": tgt[1],
           "target_type": ttype, "disposition_score": new, "band": nb}
    if ob != nb or (nb and not tag_id):
        tag_id = _swap_derived_tag(conn, campaign_id, src[0], tag_id, _band_phrase(nb, tgt[1]), "relationship")
        conn.execute("UPDATE relationships SET current_tag_id = ? WHERE relationship_id = ?", (tag_id, rel_id))
        if ob != nb:
            out["band_changed"] = {"from": ob, "to": nb}
            review = _tags_for_review(conn, src[0])
            if review:
                out["tags_for_review"] = review
    tag = conn.execute("SELECT phrase FROM tags WHERE tag_id = ?", (tag_id,)).fetchone() if tag_id else None
    out["tag"] = tag[0] if tag else None
    return out


def db_update_relationship(campaign_id: str, source_id: str, target_id: str, target_type: str = None,
                           disposition_delta: int = 0, notes: str = ""):
    """How source feels about target, -5 hostile .. +5 devoted (clamped). The band is a hidden derived tag on the
    source ("Wary of Rook") so the feeling counts in rolls; a band crossing swaps it and lists the source's other
    tags for review. source/target accept 'pc'; target_type is inferred when omitted."""
    try:
        with get_conn() as conn:
            src, tgt, ttype = _check_relationship(conn, campaign_id, source_id, target_id, target_type,
                                                  disposition_delta)
            out = _apply_relationship(conn, campaign_id, src, tgt, ttype, disposition_delta, notes)
    except _TagReject as e:
        return _rejected(e.errors, hint=e.hint)
    if out.get("tags_for_review"):
        out["next_step"] = _REVIEW_STEP
    return out


def db_list_relationships(campaign_id: str, entity_id: str = None):
    """GM view: dispositions (score, band, derived tag, notes) and actor stances (stance, terms, derived tag),
    for one entity (either side; 'pc' ok) or the whole campaign."""
    with get_conn() as conn:
        eid = None
        if entity_id is not None:
            ref = _entity_ref(conn, campaign_id, entity_id)
            if not ref:
                return _rejected([f"no character or location {entity_id!r} in this campaign"])
            eid = ref[0]

        def nm(x):
            r = _entity_ref(conn, campaign_id, x)
            return r[1] if r else x

        def ph(t):
            r = conn.execute("SELECT phrase FROM tags WHERE tag_id = ? AND status = 'active'", (t,)).fetchone() if t else None
            return r[0] if r else None
        w, prm = ("", [campaign_id]) if eid is None else (" AND (source_entity_id = ? OR target_entity_id = ?)",
                                                         [campaign_id, eid, eid])
        rels = [{"source_id": r["source_entity_id"], "source": nm(r["source_entity_id"]),
                 "target_id": r["target_entity_id"], "target": nm(r["target_entity_id"]), "target_type": r["target_type"],
                 "score": r["disposition_score"], "band": _disposition_band(r["disposition_score"]),
                 "tag": ph(r["current_tag_id"]), "notes": r["notes"]}
                for r in conn.execute(f"SELECT * FROM relationships WHERE campaign_id = ?{w} ORDER BY created_at, rowid", prm)]
        w2, prm2 = ("", [campaign_id]) if eid is None else (" AND (from_id = ? OR to_id = ?)", [campaign_id, eid, eid])
        stances = [{"from_id": r["from_id"], "from": nm(r["from_id"]), "to_id": r["to_id"], "to": nm(r["to_id"]),
                    "stance": r["stance"], "terms": r["terms"], "tag": ph(r["current_tag_id"])}
                   for r in conn.execute(f"SELECT * FROM actor_relations WHERE campaign_id = ?{w2} ORDER BY updated_at, rowid", prm2)]
    return {"relationships": rels, "stances": stances,
            "note": "GM-only. Scores are feelings (-5..+5); stances are the standing between powers - both count, "
                    "neither moves the other."}


def db_reveal_npc_knowledge(npc_id: str, fact: str):
    with get_conn() as conn:
        row = conn.execute("SELECT knowledge_graph_json FROM characters WHERE character_id = ?", (npc_id,)).fetchone()
        facts = jl(row["knowledge_graph_json"], []) if row else []
        if fact not in facts:
            facts.append(fact)
        conn.execute("UPDATE characters SET knowledge_graph_json = ? WHERE character_id = ?", (j(facts), npc_id))
    return {"character_id": npc_id, "knowledge_graph": facts}


# ---------------------------------------------------------------------------
# Reveals
# ---------------------------------------------------------------------------









def db_trigger_reveal(campaign_id: str, scope: str, parent_id: str, reveal_id: str, discovery_context: str):
    """Hardened against two real data-shape bugs found in live campaign data:
    (1) some older reveals_json/long_fuse_reveals_json rows store entries as bare strings with no
    reveal_id at all (e.g. arc_e1cc5a33a8's reveals) - iterating these with r.get(...) raised
    AttributeError ('str' object has no attribute 'get'), surfacing as an opaque tool error with
    no indication the row simply has no matching reveal_id to find. Now skipped safely via an
    isinstance check instead of crashing.
    (2) some rows use a different-but-structurally-similar key convention - "revealed"/
    "description" instead of "is_revealed"/"text"/"truth" (e.g. arc_83b69fec03 and scen_e5232d201a,
    the currently-active arc/scenario as of this fix) - the old code only ever set "is_revealed"
    (leaving a pre-existing "revealed" key stale/false forever) and only ever returned
    found.get("truth"), which NO reveal entry in this DB has ever actually used, so a successful
    call silently returned truth=None regardless. Now sets/reads every synonym key in use."""
    table = "scenarios" if scope == "scenario" else "arcs"
    id_col = "scenario_id" if scope == "scenario" else "arc_id"
    json_col = "reveals_json" if scope == "scenario" else "long_fuse_reveals_json"
    with get_conn() as conn:
        row = conn.execute(f"SELECT {json_col} FROM {table} WHERE {id_col} = ?", (parent_id,)).fetchone()
        if not row:
            return {"error": f"{scope} {parent_id} not found"}
        reveals = jl(row[json_col], [])
        found = None
        for r in reveals:
            if isinstance(r, dict) and r.get("reveal_id") == reveal_id:
                r["is_revealed"] = True
                if "revealed" in r:
                    r["revealed"] = True
                r["discovery_context"] = discovery_context
                found = r
                break
        conn.execute(f"UPDATE {table} SET {json_col} = ? WHERE {id_col} = ?", (j(reveals), parent_id))
    if not found:
        return {"error": f"reveal_id {reveal_id} not found in {scope} {parent_id}"}
    truth = found.get("truth") or found.get("text") or found.get("description")
    return {"reveal_id": reveal_id, "truth": truth, "discovery_context": discovery_context}


# ---------------------------------------------------------------------------
# Spatial / Locations
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# v7: Playfields - grid frames, connections, travel, maps.
# Why (2026-12-13): coordinates existed but were invisible (location(list) returned none, HUD had no
# locations), had no defined frame (children mixed units, sat on parent coords, defaulted to 0,0,0),
# connections_json was free text with a dozen key spellings and mostly one-way, and location(upsert)
# wiped unspecified fields. Now: a location may declare a PLAYFIELD (grid for its children); a
# child's coord_x/y/z is a CELL in its parent's grid (x+ east, y+ north, z = declared level; the
# parent's own point is cell 0,0). Connections are rows. Distances/directions/travel time are
# computed here so the GM never does geometry in its head.
# ---------------------------------------------------------------------------

UNIT_MILES = {"mile": 1.0, "league": 3.0, "km": 0.621371, "yard": 1 / 1760, "foot": 1 / 5280,
              "block": 0.1, "zone": 30 / 5280, "30ft_zone": 30 / 5280}
ZONE_UNITS = {"zone", "30ft_zone"}
TERRAINS = ("road", "trail", "open", "urban", "forest", "hills", "desert", "snow", "marsh", "mountain",
            "underground", "water")
TRAVEL_MODES = ("foot", "mounted", "wagon", "boat", "flying")
# House defaults. mph sustained over a travel
# day; None = this mode can't use this terrain. Tune here.
TRAVEL_MPH = {
    "foot":    {"road": 3.0, "trail": 2.75, "open": 2.5, "urban": 3.0, "forest": 1.5, "hills": 1.75,
                "desert": 2.0, "snow": 1.5, "marsh": 1.0, "mountain": 1.0, "underground": 1.5, "water": None},
    "mounted": {"road": 4.5, "trail": 4.0, "open": 4.0, "urban": 3.0, "forest": 2.0, "hills": 2.5,
                "desert": 3.0, "snow": 2.0, "marsh": 1.0, "mountain": 1.0, "underground": None, "water": None},
    "wagon":   {"road": 3.0, "trail": 2.0, "open": 2.0, "urban": 2.5, "forest": 1.0, "hills": 1.25,
                "desert": 1.5, "snow": 1.0, "marsh": None, "mountain": None, "underground": None, "water": None},
    "boat":    {"water": 4.0},
    "flying":  {t: 8.0 for t in TERRAINS if t != "underground"},
}
TRAVEL_HOURS_PER_DAY = 8
CONNECTION_KINDS = ("road", "trail", "path", "open", "door", "gate", "passage", "stairs", "ladder", "climb",
                    "bridge", "ford", "river", "sea", "tunnel", "secret", "portal", "blocked")
_KIND_TERRAIN = {"road": "road", "bridge": "road", "trail": "trail", "path": "trail", "river": "water",
                 "sea": "water", "tunnel": "underground"}
# Short local links: if no distance is known, they cost no travel time (you walk through a door).
_LOCAL_KINDS = {"door", "gate", "passage", "stairs", "ladder", "climb", "secret", "portal"}
_MAX_GRID = 61
_VIEW = 25  # rendered window (cells per side); larger grids are cropped around the PC
_COMPASS = ["east", "east-northeast", "northeast", "north-northeast", "north", "north-northwest", "northwest",
            "west-northwest", "west", "west-southwest", "southwest", "south-southwest", "south", "south-southeast",
            "southeast", "east-southeast"]


def _compass(dx, dy):
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return "here"
    return _COMPASS[int(round(math.degrees(math.atan2(dy, dx)) % 360 / 22.5)) % 16]


def _parse_loc(row):
    d = dict(row)
    d["playfield"] = jl(d.pop("playfield_json", None), None)
    d.pop("connections_json", None)
    return d


class _Spatial:
    """Whole-campaign spatial snapshot (campaigns hold ~100 locations; loading all is cheap)."""

    def __init__(self, conn, campaign_id):
        self.campaign_id = campaign_id
        self.locs = {r["location_id"]: _parse_loc(r) for r in conn.execute(
            "SELECT * FROM locations WHERE campaign_id = ?", (campaign_id,)).fetchall()}
        self.conns = [dict(r) for r in conn.execute(
            "SELECT * FROM connections WHERE campaign_id = ?", (campaign_id,)).fetchall()]
        for c in self.conns:
            c["barrier"] = jl(c.pop("barrier_json", None), None)
        self.children = {}
        for lid, l in self.locs.items():
            self.children.setdefault(l.get("parent_location_id"), []).append(lid)
        self._abs = {}

    def name(self, lid):
        return self.locs[lid]["name"] if lid in self.locs else lid

    def chain(self, lid):
        out, seen = [], set()
        while lid and lid in self.locs and lid not in seen:
            seen.add(lid)
            out.append(lid)
            lid = self.locs[lid].get("parent_location_id")
        return list(reversed(out))

    def placed(self, lid):
        l = self.locs.get(lid)
        p = self.locs.get(l.get("parent_location_id")) if l else None
        return bool(l and p and p.get("playfield") and l.get("coord_x") is not None and l.get("coord_y") is not None)

    def pf(self, lid):
        """The playfield this location sits in (its parent's), or None."""
        l = self.locs.get(lid)
        p = self.locs.get(l.get("parent_location_id")) if l else None
        return p.get("playfield") if p else None

    def abs_pos(self, lid):
        """-> (root_id, x_miles, y_miles) or None when the chain to the root isn't fully placed."""
        if lid in self._abs:
            return self._abs[lid]
        l = self.locs.get(lid)
        res = None
        if l is not None:
            pid = l.get("parent_location_id")
            if not pid or pid not in self.locs:
                res = (lid, 0.0, 0.0)
            elif self.placed(lid):
                base = self.abs_pos(pid)
                if base:
                    pf = self.locs[pid]["playfield"]
                    cs = float(pf.get("cell_size", 1)) * UNIT_MILES.get(pf.get("unit"), 1.0)
                    res = (base[0], base[1] + l["coord_x"] * cs, base[2] + l["coord_y"] * cs)
        self._abs[lid] = res
        return res

    def miles_between(self, a, b):
        pa, pb = self.abs_pos(a), self.abs_pos(b)
        if pa and pb and pa[0] == pb[0]:
            return math.dist(pa[1:], pb[1:]), _compass(pb[1] - pa[1], pb[2] - pa[2])
        return None, None

    def zone_scale(self, a, b):
        pa = self.locs[a].get("parent_location_id")
        pf = self.pf(a)
        return bool(pf and pf.get("unit") in ZONE_UNITS and pa == self.locs[b].get("parent_location_id"))

    def terrain_for(self, edge_terrain, kind, dest):
        if edge_terrain:
            return edge_terrain
        if kind in _KIND_TERRAIN:
            return _KIND_TERRAIN[kind]
        d = self.locs.get(dest, {})
        if d.get("terrain"):
            return d["terrain"]
        pf = self.pf(dest) or {}
        return pf.get("default_terrain") or "open"

    def edges(self, discovered_only=False):
        """Yield traversable edges: dicts {a, b, kind, via, connection_id?, terrain?, distance_miles?, barrier?, discovered}."""
        out = []
        blocked = set()
        explicit_pairs = set()
        for c in self.conns:
            if c["from_location_id"] not in self.locs or c["to_location_id"] not in self.locs:
                continue
            pair = frozenset((c["from_location_id"], c["to_location_id"]))
            if c["kind"] == "blocked":
                blocked.add(pair)
                continue
            explicit_pairs.add(pair)
            if discovered_only and not c["is_discovered"]:
                continue
            dist = None
            if c.get("distance") is not None:
                dist = float(c["distance"]) * UNIT_MILES.get(c.get("distance_unit") or "mile", 1.0)
            base = {"kind": c["kind"], "via": "connection", "connection_id": c["connection_id"],
                    "terrain": c.get("terrain"), "distance_miles": dist, "barrier": c.get("barrier"),
                    "discovered": bool(c["is_discovered"]), "description": c.get("description")}
            out.append({**base, "a": c["from_location_id"], "b": c["to_location_id"]})
            if not c["one_way"]:
                out.append({**base, "a": c["to_location_id"], "b": c["from_location_id"]})
        for pid, kids in self.children.items():
            parent = self.locs.get(pid)
            if not parent:
                continue
            pf = parent.get("playfield")
            if pf and pf.get("adjacency") in ("grid", "open"):
                # grid: neighbors within one cell connect (rooms/zones). open: every placed place on the
                # same level connects straight-line (towns, open country) - distance from the cells.
                placed = [k for k in kids if self.placed(k)]
                for i, a in enumerate(placed):
                    la = self.locs[a]
                    for b in placed[i + 1:]:
                        lb = self.locs[b]
                        if (la.get("coord_z") or 0) != (lb.get("coord_z") or 0):
                            continue
                        if (pf["adjacency"] == "grid" and
                                max(abs(la["coord_x"] - lb["coord_x"]), abs(la["coord_y"] - lb["coord_y"])) > 1):
                            continue
                        pair = frozenset((a, b))
                        if pair in blocked or pair in explicit_pairs:
                            continue
                        if discovered_only and not (la["is_discovered"] and lb["is_discovered"]):
                            continue
                        miles = (math.hypot(la["coord_x"] - lb["coord_x"], la["coord_y"] - lb["coord_y"])
                                 * _cell_miles(pf))
                        for x, y in ((a, b), (b, a)):
                            out.append({"a": x, "b": y, "kind": "adjacent" if pf["adjacency"] == "grid" else "open",
                                        "via": pf["adjacency"], "terrain": None, "distance_miles": miles,
                                        "barrier": None, "discovered": True})
            entrances = [k for k in kids if self.locs[k].get("is_entrance")]
            for k in (entrances or kids):
                if frozenset((pid, k)) in blocked:
                    continue
                out.append({"a": pid, "b": k, "kind": "enter", "via": "hierarchy", "distance_miles": 0.0,
                            "terrain": None, "barrier": None, "discovered": True})
                out.append({"a": k, "b": pid, "kind": "exit", "via": "hierarchy", "distance_miles": 0.0,
                            "terrain": None, "barrier": None, "discovered": True})
        return out

    def leg(self, e, mode):
        """-> dict with miles, hours (None if impassable for mode), zones, terrain."""
        a, b = e["a"], e["b"]
        if e["via"] == "hierarchy":
            return {"miles": 0.0, "hours": 0.0, "zones": 0, "terrain": None, "known": True}
        if self.zone_scale(a, b):
            la, lb = self.locs[a], self.locs[b]
            zones = 1
            if self.placed(a) and self.placed(b):
                zones = max(abs(la["coord_x"] - lb["coord_x"]), abs(la["coord_y"] - lb["coord_y"]), 1)
            return {"miles": None, "hours": 0.0, "zones": zones, "terrain": None, "known": True}
        miles = e.get("distance_miles")
        if miles is None:
            miles, _ = self.miles_between(a, b)
        terrain = self.terrain_for(e.get("terrain"), e["kind"], b)
        if miles is None:
            if e["kind"] in _LOCAL_KINDS or e["kind"] in ("adjacent", "open"):
                return {"miles": 0.0, "hours": 0.0, "zones": 0, "terrain": terrain, "known": True}
            return {"miles": None, "hours": None, "zones": 0, "terrain": terrain, "known": False}
        if e["kind"] == "portal":
            return {"miles": miles, "hours": 0.0, "zones": 0, "terrain": terrain, "known": True}
        mph = TRAVEL_MPH.get(mode, {}).get(terrain)
        if not mph:
            return {"miles": miles, "hours": None, "zones": 0, "terrain": terrain, "known": True, "impassable": True}
        return {"miles": miles, "hours": miles / mph, "zones": 0, "terrain": terrain, "known": True}

    def route(self, src, dst, mode="foot", discovered_only=False):
        """Dijkstra minimizing hours. Forbids exit->enter through the same parent (that would let any
        two siblings 'teleport' via their shared parent at zero cost). Unknown-length legs cost 1h
        for routing and are flagged."""
        if src == dst:
            return {"legs": [], "hours": 0.0, "miles": 0.0, "zones": 0, "unknown_legs": 0}
        adj = {}
        src_chain, dst_chain = set(self.chain(src)), set(self.chain(dst))
        for e in self.edges(discovered_only):
            # Hierarchical routing: zoom OUT only along the start's parent chain and zoom IN only along
            # the destination's - otherwise a route can leave a building, wander, and re-enter at any
            # room (a free teleport between rooms with no connection).
            # exit: only up to a node on the start's chain, never out of the destination's chain.
            # enter: only down from a node on the destination's chain, never back into the start's.
            # Inside, you move laterally (entrances -> other rooms) like anywhere else.
            if e["kind"] == "exit" and (e["b"] not in src_chain or e["a"] in dst_chain):
                continue
            if e["kind"] == "enter" and (e["a"] not in dst_chain or e["b"] in src_chain):
                continue
            adj.setdefault(e["a"], []).append(e)
        start = (src, None)
        best = {start: 0.0}
        prev = {}
        heap = [(0.0, 0, start)]
        n = 0
        end_state = None
        while heap:
            cost, _, state = heapq.heappop(heap)
            node, came_exit_from = state
            if cost > best.get(state, float("inf")):
                continue
            if node == dst:
                end_state = state
                break
            for e in adj.get(node, []):
                # Stepping out to a playfield and straight back in elsewhere would skip its geometry
                # (siblings there must use grid/open/connection edges). Plain containers (no playfield)
                # are fine to pass through - rooms of a keep with no layout reach each other via the keep.
                if e["kind"] == "enter" and came_exit_from == node and self.locs[node].get("playfield"):
                    continue
                lg = self.leg(e, mode)
                if lg.get("impassable"):
                    continue
                c = lg["hours"] if lg["hours"] is not None else 1.0
                c += 0.0001  # tie-break toward fewer hops
                nstate = (e["b"], e["b"] if e["kind"] == "exit" else None)
                if cost + c < best.get(nstate, float("inf")):
                    best[nstate] = cost + c
                    prev[nstate] = (state, e, lg)
                    n += 1
                    heapq.heappush(heap, (cost + c, n, nstate))
        if end_state is None:
            return None
        legs = []
        s = end_state
        while s in prev:
            ps, e, lg = prev[s]
            legs.append((e, lg))
            s = ps
        legs.reverse()
        out_legs, hours, miles, zones, unknown = [], 0.0, 0.0, 0, 0
        for e, lg in legs:
            out_legs.append({
                "from": self.name(e["a"]), "from_id": e["a"], "to": self.name(e["b"]), "to_id": e["b"],
                "kind": e["kind"], "connection_id": e.get("connection_id"), "terrain": lg["terrain"],
                "miles": round(lg["miles"], 2) if lg["miles"] is not None else None,
                "hours": round(lg["hours"], 2) if lg["hours"] is not None else None,
                "zones": lg["zones"] or None, "barrier": e.get("barrier"),
                "discovered": e.get("discovered", True)})
            if lg["hours"] is None:
                unknown += 1
            else:
                hours += lg["hours"]
            miles += lg["miles"] or 0.0
            zones += lg["zones"] or 0
        return {"legs": out_legs, "hours": hours, "miles": miles, "zones": zones, "unknown_legs": unknown}

    def cell_label(self, lid):
        l = self.locs[lid]
        if not self.placed(lid):
            return None
        pf = self.pf(lid)
        lvl = str(l.get("coord_z") or 0)
        return {"x": l["coord_x"], "y": l["coord_y"], "z": l.get("coord_z") or 0,
                "level": (pf.get("levels") or {}).get(lvl, lvl)}

    def nearest_playfield(self, lid):
        """The playfield location to draw for someone standing at lid: its parent if that's a
        playfield, else the nearest playfield ancestor, else lid itself if it's one."""
        chain = self.chain(lid)
        for x in reversed(chain[:-1]):
            if self.locs[x].get("playfield"):
                return x
        return lid if self.locs.get(lid, {}).get("playfield") else None


def _fmt_hours(h):
    if h is None:
        return "unknown"
    if h < 1:
        return f"{max(1, round(h * 60))} min"
    if h <= TRAVEL_HOURS_PER_DAY:
        return f"{h:.1f} h"
    return f"{h / TRAVEL_HOURS_PER_DAY:.1f} travel days ({h:.0f} h)"


def _validate_playfield(pf):
    """-> (normalized, errors)."""
    errs = []
    if not isinstance(pf, dict):
        return None, ["playfield must be an object {unit, cell_size, x_range, y_range, levels?, adjacency?, default_terrain?}"]
    unit = str(pf.get("unit", "")).lower()
    if unit not in UNIT_MILES:
        errs.append(f"playfield.unit must be one of {', '.join(UNIT_MILES)}")
    try:
        cs = float(pf.get("cell_size", 1))
        if cs <= 0:
            raise ValueError
    except (TypeError, ValueError):
        errs.append("playfield.cell_size must be a positive number (units per cell)")
        cs = 1
    rng = {}
    for k in ("x_range", "y_range"):
        r = pf.get(k)
        if (not isinstance(r, (list, tuple)) or len(r) != 2 or not all(isinstance(v, int) for v in r)
                or r[0] > r[1]):
            errs.append(f"playfield.{k} must be [min, max] integers (the parent's own point is cell 0,0)")
            rng[k] = [0, 0]
        else:
            rng[k] = list(r)
            if r[1] - r[0] + 1 > _MAX_GRID:
                errs.append(f"playfield.{k} spans {r[1] - r[0] + 1} cells - max {_MAX_GRID}; zoom in with a child playfield instead")
    levels = pf.get("levels") or {"0": "Ground"}
    if not isinstance(levels, dict) or not levels:
        errs.append('playfield.levels must be an object like {"0": "Ground", "-1": "Cellar"}')
        levels = {"0": "Ground"}
    else:
        try:
            levels = {str(int(k)): str(v) for k, v in levels.items()}
        except (TypeError, ValueError):
            errs.append("playfield.levels keys must be integers (as strings)")
            levels = {"0": "Ground"}
    adjacency = pf.get("adjacency") or ("grid" if unit in ZONE_UNITS | {"foot", "yard"} else
                                        "open" if unit == "block" else "explicit")
    if adjacency not in ("grid", "open", "explicit"):
        errs.append("playfield.adjacency must be 'grid' (adjacent cells connect - rooms/zones), 'open' (every "
                    "place connects straight-line - towns, open country) or 'explicit' (only connections - point-crawl)")
    dt = pf.get("default_terrain") or ("urban" if unit == "block" else "open")
    if dt not in TERRAINS:
        errs.append(f"playfield.default_terrain must be one of {', '.join(TERRAINS)}")
    out = {"unit": unit, "cell_size": cs, "x_range": rng["x_range"], "y_range": rng["y_range"], "levels": levels,
           "adjacency": adjacency, "default_terrain": dt}
    if pf.get("description"):
        out["description"] = str(pf["description"])
    return out, errs


def _check_cell(pf, x, y, z, label="coord"):
    errs = []
    if not isinstance(x, int) or not isinstance(y, int) or not isinstance(z, int):
        return [f"{label}: coord_x/coord_y/coord_z must be integers (grid cells)"]
    if not (pf["x_range"][0] <= x <= pf["x_range"][1]) or not (pf["y_range"][0] <= y <= pf["y_range"][1]):
        errs.append(f"{label}: cell ({x},{y}) is outside the parent's grid x {pf['x_range']} y {pf['y_range']}")
    if str(z) not in pf["levels"]:
        errs.append(f"{label}: level {z} isn't declared on the parent playfield (levels: {pf['levels']})")
    return errs


def _location_view(sp, lid, conn=None, discovered_only=False):
    l = sp.locs[lid]
    chain = sp.chain(lid)
    out = {k: l.get(k) for k in ("location_id", "name", "scale_tier", "parent_location_id", "description",
                                 "terrain", "is_discovered", "is_entrance", "playfield")}
    out["is_discovered"] = bool(out["is_discovered"])
    out["is_entrance"] = bool(out["is_entrance"])
    if l.get("area_tags_json"):
        out["area_tags"] = jl(l["area_tags_json"], []) or []
    out["path"] = " > ".join(sp.name(x) for x in chain)
    out["cell"] = sp.cell_label(lid)
    pf = sp.pf(lid)
    out["grid_unit"] = f"{pf['cell_size']:g} {pf['unit']}/cell" if pf else None
    exits = []
    for e in sp.edges(discovered_only):
        if e["a"] != lid or e["kind"] == "enter":
            continue
        if e["kind"] == "exit":   # the way out of a building/site (not "zoom out to the region")
            if sp.locs[e["b"]]["scale_tier"] in ("sector", "world", "region"):
                continue
            exits.append({"to": sp.name(e["b"]), "to_id": e["b"], "kind": "exit", "via": "hierarchy",
                          "on_foot": "0 min"})
            continue
        lg = sp.leg(e, "foot")
        miles, direction = sp.miles_between(lid, e["b"])
        if lg["miles"] is not None:
            miles = lg["miles"]
        exits.append({"to": sp.name(e["b"]), "to_id": e["b"], "kind": e["kind"], "via": e["via"],
                      "connection_id": e.get("connection_id"), "direction": direction,
                      "miles": round(miles, 2) if miles is not None else None,
                      "zones": lg["zones"] or None, "on_foot": _fmt_hours(lg["hours"]) if not lg["zones"] else None,
                      "terrain": lg["terrain"], "barrier": e.get("barrier"), "discovered": e.get("discovered", True),
                      "description": e.get("description")})
    out["exits"] = exits
    par = sp.locs.get(l.get("parent_location_id"))
    if par and not par.get("playfield"):
        # rooms of a container with no layout: reachable from each other through it
        out["nearby"] = [{"location_id": k, "name": sp.name(k)} for k in sp.children.get(par["location_id"], [])
                         if k != lid and (not discovered_only or sp.locs[k]["is_discovered"])]
    kids = sp.children.get(lid, [])
    out["children"] = [{"location_id": k, "name": sp.name(k), "scale_tier": sp.locs[k]["scale_tier"],
                        "cell": sp.cell_label(k), "is_discovered": bool(sp.locs[k]["is_discovered"])}
                       for k in kids if not discovered_only or sp.locs[k]["is_discovered"]]
    if conn is not None:
        out["occupants"] = rows_to_list(conn.execute(
            "SELECT character_id, name, entity_type FROM characters WHERE current_location_id = ?", (lid,)).fetchall())
    return out


def db_list_locations(campaign_id: str, name_filter: str = None, parent_location_id: str = None):
    """List locations (location_id, name, scale_tier, parent_location_id, is_discovered, cell
    coord_x/y/z, terrain, is_playfield), optionally filtered by name substring and/or parent_location_id
    ('' = roots only). Call BEFORE location(upsert) to find an existing row instead of duplicating it."""
    query = ("SELECT location_id, name, scale_tier, parent_location_id, is_discovered, coord_x, coord_y, coord_z, "
             "terrain, playfield_json IS NOT NULL AS is_playfield, created_at FROM locations WHERE campaign_id = ?")
    params = [campaign_id]
    if name_filter:
        query += " AND name LIKE ?"
        params.append(f"%{name_filter}%")
    if parent_location_id is not None:
        if parent_location_id == "":
            query += " AND parent_location_id IS NULL"
        else:
            query += " AND parent_location_id = ?"
            params.append(parent_location_id)
    query += " ORDER BY name, created_at"
    with get_conn() as conn:
        rows = rows_to_list(conn.execute(query, params).fetchall())
    for r in rows:
        r["is_playfield"] = bool(r["is_playfield"])
        r["is_discovered"] = bool(r["is_discovered"])
    return {"locations": rows}


def db_get_location(location_id: str, discovered_only: bool = False):
    with get_conn() as conn:
        row = conn.execute("SELECT campaign_id FROM locations WHERE location_id = ?", (location_id,)).fetchone()
        if not row:
            return {"error": f"location {location_id} not found"}
        sp = _Spatial(conn, row["campaign_id"])
        return _location_view(sp, location_id, conn, discovered_only)


_LOC_SCALAR_KEYS = ("name", "scale_tier", "parent_location_id", "description", "terrain")


def db_upsert_location(location_data: dict):
    """v7: TRUE PARTIAL UPDATE (only keys present change - the old version reset coords to 0 and
    connections to [] on every edit). Placement is validated against the parent's playfield;
    structural errors return {"rejected": true, ...} and write nothing."""
    data = dict(location_data or {})
    for a, b in (("x", "coord_x"), ("y", "coord_y"), ("z", "coord_z"), ("level", "coord_z"),
                 ("playfield_json", "playfield"), ("connections_json", "connections")):
        if a in data and b not in data:
            data[b] = _coerce_json(data[a])
    if isinstance(data.get("cell"), dict):
        for k in ("x", "y", "z"):
            if k in data["cell"]:
                data.setdefault(f"coord_{k}", data["cell"][k])
    if "playfield" in data:
        data["playfield"] = _coerce_json(data["playfield"])
    errors, warnings = [], []
    with get_conn() as conn:
        lid = data.get("location_id")
        existing = None
        if lid:
            existing = conn.execute("SELECT * FROM locations WHERE location_id = ?", (lid,)).fetchone()
        campaign_id = existing["campaign_id"] if existing else data.get("campaign_id")
        if not campaign_id:
            return _rejected(["campaign_id is required for a new location"])
        sp = _Spatial(conn, campaign_id)
        cur = _parse_loc(existing) if existing else {
            "location_id": lid or new_id("loc"), "campaign_id": campaign_id, "parent_location_id": None,
            "name": None, "scale_tier": "site", "coordinate_unit": None, "coord_x": None, "coord_y": None,
            "coord_z": None, "is_discovered": 1, "description": "", "playfield": None, "terrain": None,
            "is_entrance": 0}
        is_new = existing is None
        lid = cur["location_id"]
        new = dict(cur)
        for k in _LOC_SCALAR_KEYS:
            if k in data:
                new[k] = data[k]
        for k in ("is_discovered", "is_entrance"):
            if k in data:
                new[k] = int(bool(data[k]))
        if new.get("parent_location_id") == "":
            new["parent_location_id"] = None
        if is_new and not new.get("name"):
            errors.append("name is required")
        if new["scale_tier"] not in ("sector", "world", "region", "settlement", "district", "site", "room", "route"):
            errors.append("scale_tier must be one of sector|world|region|settlement|district|site|room|route")
        if new.get("terrain") is not None and new["terrain"] not in TERRAINS:
            errors.append(f"terrain must be one of {', '.join(TERRAINS)}")
        pid = new.get("parent_location_id")
        parent = sp.locs.get(pid) if pid else None
        if pid and not parent:
            errors.append(f"parent_location_id {pid} doesn't exist in this campaign")
        if pid and not errors:
            p, seen = pid, set()
            while p:
                if p == lid:
                    errors.append("parent_location_id would create a cycle")
                    break
                if p in seen:
                    break
                seen.add(p)
                p = sp.locs.get(p, {}).get("parent_location_id")
        # placement
        for k in ("coord_x", "coord_y", "coord_z"):
            if k in data:
                new[k] = data[k]
        parent_changed = pid != cur.get("parent_location_id")
        ppf = parent.get("playfield") if parent else None
        has_xy = new.get("coord_x") is not None and new.get("coord_y") is not None
        if parent_changed and not ("coord_x" in data or "coord_y" in data):
            new["coord_x"] = new["coord_y"] = new["coord_z"] = None
            has_xy = False
        legacy_unplaced = (not is_new and not parent_changed and not has_xy
                           and not any(k in data for k in ("coord_x", "coord_y")))
        if ppf and legacy_unplaced:
            warnings.append(f"still unplaced on '{parent['name']}''s grid - pass coord_x/coord_y once you know where it sits")
            new["coord_x"] = new["coord_y"] = new["coord_z"] = None
            new["coordinate_unit"] = ppf.get("unit")
        elif ppf:
            if not has_xy:
                errors.append(f"parent '{parent['name']}' is a playfield: give coord_x, coord_y (cells in x "
                              f"{ppf['x_range']} y {ppf['y_range']}, x+ east, y+ north) and coord_z (level: "
                              f"{ppf['levels']}) - see location(get, '{pid}') for what's already placed")
            else:
                if new.get("coord_z") is None:
                    new["coord_z"] = 0
                errors += _check_cell(ppf, new["coord_x"], new["coord_y"], new["coord_z"])
                if not errors:
                    clash = [sp.name(k) for k in sp.children.get(pid, []) if k != lid and sp.placed(k)
                             and (sp.locs[k]["coord_x"], sp.locs[k]["coord_y"], sp.locs[k].get("coord_z") or 0)
                             == (new["coord_x"], new["coord_y"], new["coord_z"])]
                    if clash:
                        warnings.append(f"shares cell ({new['coord_x']},{new['coord_y']},{new['coord_z']}) with "
                                        f"{', '.join(clash)} - fine if they're genuinely co-located")
            new["coordinate_unit"] = ppf.get("unit")
        else:
            if any(data.get(k) is not None for k in ("coord_x", "coord_y")):
                errors.append(("parent has no playfield - " if parent else "a root location has no parent grid - ")
                              + "omit coords (unplaced point-crawl node, linked by connections) or first declare a "
                              "playfield on the parent: location(upsert, {location_id: parent, playfield: {...}})")
            new["coord_x"] = new["coord_y"] = new["coord_z"] = None
            new["coordinate_unit"] = None
        # playfield declared on THIS location
        if "playfield" in data:
            if data["playfield"] is None:
                placed_kids = [sp.name(k) for k in sp.children.get(lid, []) if sp.placed(k)]
                if placed_kids:
                    errors.append(f"can't remove the playfield: children are placed on it ({', '.join(placed_kids)})")
                new["playfield"] = None
            else:
                base = dict(cur.get("playfield") or {})
                base.update(data["playfield"])
                pf, e = _validate_playfield(base)
                errors += e
                if not e:
                    for k in sp.children.get(lid, []):
                        if sp.placed(k):
                            kl = sp.locs[k]
                            errors += _check_cell(pf, kl["coord_x"], kl["coord_y"], kl.get("coord_z") or 0,
                                                  label=f"child '{kl['name']}'")
                new["playfield"] = pf
        if errors:
            return _rejected(errors, warnings, "Nothing was written. location(get, parent) shows the grid and what's placed.")
        dup = [k for k in sp.children.get(pid, []) if k != lid and sp.name(k).strip().lower() == str(new["name"]).strip().lower()]
        if dup:
            warnings.append(f"a sibling named '{new['name']}' already exists ({dup[0]}) - duplicate?")
        vals = (new["parent_location_id"], new["name"], new["scale_tier"], new["coordinate_unit"], new["coord_x"],
                new["coord_y"], new["coord_z"], new["is_discovered"], new.get("description") or "",
                j(new["playfield"]) if new.get("playfield") else None, new.get("terrain"), new.get("is_entrance") or 0)
        cols = ("parent_location_id", "name", "scale_tier", "coordinate_unit", "coord_x", "coord_y", "coord_z",
                "is_discovered", "description", "playfield_json", "terrain", "is_entrance")
        if "area_tags" in data or "area_tags_json" in data:
            raw = _coerce_json(data.get("area_tags", data.get("area_tags_json")))
            raw = [raw] if isinstance(raw, str) else (raw or [])
            if not isinstance(raw, list) or any(not _norm_area_tag(t) for t in raw):
                return _rejected(["area_tags must be a list of short zone names (e.g. ['undercut river'])"], warnings)
            vals = (*vals, j(sorted({_norm_area_tag(t) for t in raw})) if raw else None)
            cols = (*cols, "area_tags_json")
        if is_new:
            conn.execute(f"INSERT INTO locations (location_id, campaign_id, {', '.join(cols)}) VALUES "
                         f"(?, ?, {', '.join('?' * len(cols))})", (lid, campaign_id, *vals))
        else:
            conn.execute(f"UPDATE locations SET {', '.join(c + '=?' for c in cols)} WHERE location_id = ?", (*vals, lid))
        made = []
        for c in data.get("connections") or []:
            if isinstance(c, dict):
                r = _upsert_connection(conn, {**c, "campaign_id": campaign_id, "from_location_id": lid,
                                              "to_location_id": c.get("to_location_id") or c.get("to")})
                (warnings.extend(r.get("errors", [])) if r.get("rejected") else made.append(r["connection_id"]))
        sp = _Spatial(conn, campaign_id)
        if is_new and not (ppf and ppf.get("adjacency") == "grid"):
            linked = any(e["a"] == lid and e["via"] != "hierarchy" for e in sp.edges())
            if not linked:
                warnings.append("no connection to any neighbor yet - add one (location(connect)) so travel to it can be routed")
        view = _location_view(sp, lid, conn)
    view["created"] = is_new
    view["connections_created"] = made
    view["warnings"] = warnings
    return view


def _upsert_connection(conn, data):
    data = dict(data or {})
    cid = data.get("connection_id")
    cur = None
    if cid:
        cur = conn.execute("SELECT * FROM connections WHERE connection_id = ?", (cid,)).fetchone()
        if not cur:
            return _rejected([f"connection {cid} not found"])
        cur = dict(cur)
        cur["barrier"] = jl(cur.pop("barrier_json", None), None)
    else:
        a, b = data.get("from_location_id"), data.get("to_location_id")
        if a and b:
            row = conn.execute(
                "SELECT * FROM connections WHERE (from_location_id=? AND to_location_id=?) OR "
                "(from_location_id=? AND to_location_id=? AND one_way=0)", (a, b, b, a)).fetchone()
            if row:
                cur = dict(row)
                cur["barrier"] = jl(cur.pop("barrier_json", None), None)
                cid = cur["connection_id"]
    new = cur or {"connection_id": new_id("conn"), "campaign_id": data.get("campaign_id"), "kind": "path",
                  "terrain": None, "distance": None, "distance_unit": None, "one_way": 0, "is_discovered": 1,
                  "barrier": None, "description": None, "from_location_id": None, "to_location_id": None}
    for k in ("from_location_id", "to_location_id", "kind", "terrain", "distance", "distance_unit",
              "description", "barrier"):
        if k in data and not (cur and k in ("from_location_id", "to_location_id") and data[k] in (None, "")):
            new[k] = _coerce_json(data[k]) if k == "barrier" else data[k]
    for k in ("one_way", "is_discovered"):
        if k in data:
            new[k] = int(bool(data[k]))
    errors = []
    for k in ("from_location_id", "to_location_id"):
        r = conn.execute("SELECT campaign_id FROM locations WHERE location_id = ?", (new[k],)).fetchone() if new[k] else None
        if not r:
            errors.append(f"{k} '{new[k]}' doesn't exist")
        else:
            new["campaign_id"] = new["campaign_id"] or r["campaign_id"]
    if new["from_location_id"] == new["to_location_id"]:
        errors.append("a connection needs two different locations")
    if new["kind"] not in CONNECTION_KINDS:
        errors.append(f"kind must be one of {', '.join(CONNECTION_KINDS)}")
    if new.get("terrain") is not None and new["terrain"] not in TERRAINS:
        errors.append(f"terrain must be one of {', '.join(TERRAINS)}")
    if new.get("distance") is not None:
        try:
            new["distance"] = float(new["distance"])
        except (TypeError, ValueError):
            errors.append("distance must be a number")
        new["distance_unit"] = new.get("distance_unit") or "mile"
        if new["distance_unit"] not in UNIT_MILES:
            errors.append(f"distance_unit must be one of {', '.join(UNIT_MILES)}")
    b = new.get("barrier")
    if b is not None:
        if not isinstance(b, dict) or not b.get("description"):
            errors.append("barrier must be {description, likelihood?, tag?} - description required")
        elif set(b) - {"description", "likelihood", "tag"}:
            errors.append(f"barrier keys are description, likelihood?, tag? - not {', '.join(sorted(set(b) - {'description', 'likelihood', 'tag'}))} "
                          "(crossing it is an oracle-graded action; likelihood is how likely the PC gets across)")
        elif b.get("likelihood") is not None:
            lk = _norm_likelihood(b["likelihood"])
            if lk is None:
                errors.append(f"barrier.likelihood must be one of: {', '.join(ORACLE_LADDER)}")
            else:
                b["likelihood"] = lk
    if errors:
        return _rejected(errors)
    cols = ("campaign_id", "from_location_id", "to_location_id", "kind", "terrain", "distance", "distance_unit",
            "one_way", "is_discovered", "barrier_json", "description")
    vals = (new["campaign_id"], new["from_location_id"], new["to_location_id"], new["kind"], new.get("terrain"),
            new.get("distance"), new.get("distance_unit"), new["one_way"], new["is_discovered"],
            j(b) if b else None, new.get("description"))
    if cur:
        conn.execute(f"UPDATE connections SET {', '.join(c + '=?' for c in cols)} WHERE connection_id = ?",
                     (*vals, new["connection_id"]))
    else:
        conn.execute(f"INSERT INTO connections (connection_id, {', '.join(cols)}) VALUES (?, {', '.join('?' * len(cols))})",
                     (new["connection_id"], *vals))
    out = dict(zip(cols, vals))
    out["barrier"] = b
    out.pop("barrier_json")
    out["connection_id"] = new["connection_id"]
    out["updated_existing"] = bool(cur)
    return out


def db_upsert_connection(connection_data: dict):
    with get_conn() as conn:
        r = _upsert_connection(conn, connection_data)
        if r.get("rejected"):
            return r
        sp = _Spatial(conn, r["campaign_id"])
        warnings = []
        if r["distance"] is None and r["kind"] not in _LOCAL_KINDS | {"blocked"}:
            miles, _ = sp.miles_between(r["from_location_id"], r["to_location_id"])
            if miles is None and not sp.zone_scale(r["from_location_id"], r["to_location_id"]):
                warnings.append("no distance and the endpoints aren't both placed under one grid - travel time "
                                "will be unknown; pass distance (+ distance_unit)")
        e = next((x for x in sp.edges() if x.get("connection_id") == r["connection_id"]), None)
        if e:
            lg = sp.leg(e, "foot")
            r["miles"] = round(lg["miles"], 2) if lg["miles"] is not None else None
            r["on_foot"] = _fmt_hours(lg["hours"])
    r["warnings"] = warnings
    return r


def db_remove_connection(connection_id: str):
    with get_conn() as conn:
        n = conn.execute("DELETE FROM connections WHERE connection_id = ?", (connection_id,)).rowcount
    return {"connection_id": connection_id, "removed": bool(n)}


def _pc_location(conn, campaign_id, character_id=None):
    if character_id:
        row = conn.execute("SELECT current_location_id FROM characters WHERE character_id = ?", (character_id,)).fetchone()
    else:
        row = conn.execute("SELECT current_location_id FROM characters WHERE campaign_id = ? AND entity_type = 'pc' "
                           "AND status = 'active' AND current_location_id IS NOT NULL ORDER BY created_at LIMIT 1",
                           (campaign_id,)).fetchone()
    return row["current_location_id"] if row else None


def _route_summary(sp, src, dst, mode):
    r = sp.route(src, dst, mode)
    out = {"from": sp.name(src), "from_id": src, "to": sp.name(dst), "to_id": dst, "mode": mode}
    miles, direction = sp.miles_between(src, dst)
    out["straight_line"] = {"miles": round(miles, 2) if miles is not None else None, "direction": direction}
    if r is None:
        out["route_known"] = False
        if miles is not None:
            mph = TRAVEL_MPH.get(mode, {}).get((sp.pf(dst) or {}).get("default_terrain") or "open")
            out["cross_country_estimate"] = _fmt_hours(miles / mph) if mph else "impassable for this mode"
        out["hint"] = "No known route. Add a connection (location(connect)) if one exists in the fiction."
        return out
    out.update({"route_known": True, "legs": r["legs"], "total_miles": round(r["miles"], 2),
                "zones": r["zones"] or None, "total_time": _fmt_hours(r["hours"]),
                "total_hours": round(r["hours"], 2), "unknown_legs": r["unknown_legs"],
                "barriers": [{"leg": f"{l['from']} -> {l['to']}", **l["barrier"]} for l in r["legs"] if l.get("barrier")]})
    if r["unknown_legs"]:
        out["warning"] = f"{r['unknown_legs']} leg(s) have no known distance - time excludes them"
    return out


def db_plan_travel(campaign_id: str, to_location_id: str, from_location_id: str = None, mode: str = "foot",
                   character_id: str = None):
    if mode not in TRAVEL_MODES:
        return _rejected([f"mode must be one of {', '.join(TRAVEL_MODES)}"])
    with get_conn() as conn:
        src = from_location_id or _pc_location(conn, campaign_id, character_id)
        sp = _Spatial(conn, campaign_id)
        if not src:
            return _rejected(["no from_location_id and the PC has no current location yet"])
        for x in (src, to_location_id):
            if x not in sp.locs:
                return _rejected([f"location {x} not found in this campaign"])
        return _route_summary(sp, src, to_location_id, mode)


def db_travel_to_location(campaign_id: str, character_id: str, target_location_id: str, mode: str = "foot",
                          barriers_resolved: bool = False, route_edge_index: int = None):
    """v7: actually moves the character (characters.current_location_id). Refuses (nothing moved)
    when the route crosses a barrier and barriers_resolved isn't true - resolve each overcome first.
    Marks the destination, every location on the route and every connection used as discovered."""
    if mode not in TRAVEL_MODES:
        return _rejected([f"mode must be one of {', '.join(TRAVEL_MODES)}"])
    with get_conn() as conn:
        sp = _Spatial(conn, campaign_id)
        if target_location_id not in sp.locs:
            return _rejected([f"location {target_location_id} not found in this campaign"])
        src = _pc_location(conn, campaign_id, character_id)
        out = {"character_id": character_id, "moved": True}
        if src and src != target_location_id:
            summary = _route_summary(sp, src, target_location_id, mode)
            if summary.get("barriers") and not barriers_resolved:
                return {**summary, "moved": False, "blocked_by_barriers": True,
                        "hint": "Resolve each barrier as an action (resolve_action) and call again with "
                                "barriers_resolved=true - or route around it. Nothing was moved."}
            out["route"] = summary
            if summary.get("route_known"):
                for leg in summary["legs"]:
                    if leg.get("connection_id"):
                        conn.execute("UPDATE connections SET is_discovered = 1 WHERE connection_id = ?", (leg["connection_id"],))
                    conn.execute("UPDATE locations SET is_discovered = 1 WHERE location_id IN (?, ?)",
                                 (leg["from_id"], leg["to_id"]))
            else:
                out["warning"] = "moved with no known route - add the connection (location(connect)) so it's on the map"
        elif not src:
            out["note"] = "starting position set (the character had no current location)"
        conn.execute("UPDATE locations SET is_discovered = 1 WHERE location_id = ?", (target_location_id,))
        conn.execute("UPDATE characters SET current_location_id = ? WHERE character_id = ?",
                     (target_location_id, character_id))
        hrs = (out.get("route") or {}).get("total_hours") or 0
        if hrs >= 1 / 60:   # v8: the trip's time goes onto the campaign clock
            camp = conn.execute("SELECT current_game_time, pending_travel_hours, day_rhythm_json FROM campaigns "
                                "WHERE campaign_id = ?", (campaign_id,)).fetchone()
            before = camp and camp["current_game_time"]
            after = _iso_advance(before, hrs)
            if after:
                _set_game_time(conn, campaign_id, after)
                out["game_time"] = {"before": before, "after": after, "advanced_by": _fmt_hours(hrs)}
                note = _clock_note(after, jl(camp["day_rhythm_json"], None))
                if note:
                    out["game_time"]["clock_note"] = note
            else:
                owed = round(((camp and camp["pending_travel_hours"]) or 0) + hrs, 2)
                conn.execute("UPDATE campaigns SET pending_travel_hours = ? WHERE campaign_id = ?", (owed, campaign_id))
                out["game_time"] = {"advanced": False, "owed": _fmt_hours(owed),
                                    "note": "this campaign's calendar is free text - put the new in-world time in "
                                            "campaign(set_time) or the next frame_scene start_time"}
        sp = _Spatial(conn, campaign_id)
        out["location"] = _location_view(sp, target_location_id, conn)
        if out.get("moved", True) is not False:
            hint = _check_tables_hint(conn, campaign_id, "travel", target_location_id)
            if hint:
                out["check_tables"] = hint
    return out


def _cell_miles(pf):
    return float(pf.get("cell_size", 1)) * UNIT_MILES.get(pf.get("unit"), 1.0)


def _render_grid(sp, pf_lid, level=None, discovered_only=True, here=None, view=_VIEW, routes=True):
    """Direct children by their cells, PLUS deeper descendants that sit in a same-scale sub-playfield
    (e.g. sites inside a sub-region drawn on the parent region's map), projected by absolute position.
    Grids larger than `view` are cropped around the PC (or the grid's 0,0); places outside the window are
    listed with direction + distance."""
    pl = sp.locs[pf_lid]
    pf = pl["playfield"]
    level = 0 if level is None else level
    cpm = _cell_miles(pf)
    base = sp.abs_pos(pf_lid)
    pos = {}   # lid -> (x, y)
    via = {}
    for k in sp.children.get(pf_lid, []):
        if sp.placed(k) and (sp.locs[k].get("coord_z") or 0) == level:
            pos[k] = (sp.locs[k]["coord_x"], sp.locs[k]["coord_y"])
    if base and pf.get("unit") not in ZONE_UNITS:
        stack = [k for k in sp.children.get(pf_lid, []) if sp.locs[k].get("playfield")
                 and abs(_cell_miles(sp.locs[k]["playfield"]) - cpm) < 1e-9]
        while stack:
            sub = stack.pop()
            for k in sp.children.get(sub, []):
                ap = sp.abs_pos(k)
                if ap and ap[0] == base[0] and (sp.locs[k].get("coord_z") or 0) == level:
                    pos[k] = (int(round((ap[1] - base[1]) / cpm)), int(round((ap[2] - base[2]) / cpm)))
                    via[k] = sp.name(sub)
                kp = sp.locs[k].get("playfield")
                if kp and abs(_cell_miles(kp) - cpm) < 1e-9:
                    stack.append(k)
    if discovered_only:
        pos = {k: v for k, v in pos.items() if sp.locs[k]["is_discovered"]}
    here_note = ""
    if here and here not in pos:
        for anc in reversed(sp.chain(here)[:-1]):
            if anc in pos:
                here_note = f" (in {sp.name(here)})"
                here = anc
                break
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    order = sorted(pos, key=lambda k: (-pos[k][1], pos[k][0], sp.name(k)))
    key = {k: (letters[i] if i < len(letters) else "*") for i, k in enumerate(order)}
    x0, x1 = pf["x_range"]
    y0, y1 = pf["y_range"]
    cx, cy = pos.get(here, (0, 0)) if here in pos else (0, 0)
    if x1 - x0 + 1 > view:
        x0 = max(x0, min(cx - view // 2, x1 - view + 1))
        x1 = x0 + view - 1
    if y1 - y0 + 1 > view:
        y0 = max(y0, min(cy - view // 2, y1 - view + 1))
        y1 = y0 + view - 1
    inside = {k: v for k, v in pos.items() if x0 <= v[0] <= x1 and y0 <= v[1] <= y1}
    cells = {}
    for k, v in inside.items():
        cells.setdefault(v, []).append(k)
    lines = [f"{pl['name']} - level {level} ({pf['levels'].get(str(level), level)}), "
             f"{pf['cell_size']:g} {pf['unit']} per cell, N is up"]
    lines.append("     " + "".join(f"{x:^4}" for x in range(x0, x1 + 1)))
    for y in range(y1, y0 - 1, -1):
        row = f"{y:>4} "
        for x in range(x0, x1 + 1):
            ks = cells.get((x, y), [])
            if ks:
                ks = sorted(ks, key=lambda k: (k != here, key[k]))
                more = "+" if len(ks) > 1 else " "
                row += f"[{key[ks[0]]}]{more}" if here in ks else f" {key[ks[0]]}{more} "
            else:
                row += " .  "
        lines.append(row.rstrip())
    legend = []
    for k in sorted(inside, key=lambda k: order.index(k)):
        mark = f"  <- you are here{here_note}" if k == here else ""
        sub = f", in {via[k]}" if k in via else ""
        legend.append(f"  {key[k]}  {sp.name(k)} ({sp.locs[k]['scale_tier']}{sub}){mark}")
    text = "\n".join(lines) + "\n" + "\n".join(legend)
    outside = [k for k in pos if k not in inside]
    if outside:
        bits = []
        for k in sorted(outside, key=lambda k: sp.name(k)):
            dx, dy = pos[k][0] - cx, pos[k][1] - cy
            bits.append(f"{sp.name(k)} ({_compass(dx, dy)}, ~{math.hypot(dx, dy) * pf['cell_size']:.0f} {pf['unit']})")
        text += "\n" + "\n".join(_tw.wrap("; ".join(bits), 78, initial_indent="  off this view: ",
                                             subsequent_indent="    "))
    unplaced = [k for k in sp.children.get(pf_lid, []) if not sp.placed(k)
                and (not discovered_only or sp.locs[k]["is_discovered"])]
    if unplaced:
        text += "\n" + "\n".join(_tw.wrap(", ".join(sp.name(k) for k in unplaced), 78,
                                             initial_indent="  not on the grid: ", subsequent_indent="    "))
    others = sorted({int(z) for z in pf["levels"]} - {level})
    if others:
        text += "\n  other levels: " + ", ".join(f"{z} ({pf['levels'][str(z)]})" for z in others)
    links, seen = [], set()
    for e in sp.edges(discovered_only):
        if e["via"] != "connection" or e["a"] not in inside or e["b"] not in inside:
            continue
        pair = frozenset((e["a"], e["b"]))
        if pair in seen:
            continue
        seen.add(pair)
        lg = sp.leg(e, "foot")
        dist = (f"{lg['zones']} zone(s)" if lg["zones"] else
                (f"{lg['miles']:.1f} mi, {_fmt_hours(lg['hours'])} on foot" if lg["miles"] else "short"))
        bar = f"; barrier: {e['barrier'].get('description')}" if e.get("barrier") else ""
        links.append(f"  {key[e['a']]}-{key[e['b']]} {e['kind']} ({dist}){bar}")
    if links:
        if routes:
            text += "\n  routes:\n" + "\n".join(links)
    return text


def _render_tree(sp, discovered_only=True, here=None):
    lines = []

    def walk(lid, depth):
        l = sp.locs[lid]
        if discovered_only and not l["is_discovered"]:
            return
        mark = "  <- you are here" if lid == here else ""
        pfm = " [map]" if l.get("playfield") else ""
        lines.append(f"{'  ' * depth}- {l['name']} ({l['scale_tier']}){pfm}{mark}")
        for k in sorted(sp.children.get(lid, []), key=lambda k: sp.name(k)):
            walk(k, depth + 1)

    for root in sorted(sp.children.get(None, []), key=lambda k: sp.name(k)):
        walk(root, 0)
    return "\n".join(lines)


def db_get_map(campaign_id: str, playfield_location_id: str = None, level: int = None,
               discovered_only: bool = True, character_id: str = None):
    """ASCII map of one playfield + the location tree. discovered_only=True is the PLAYER view."""
    with get_conn() as conn:
        sp = _Spatial(conn, campaign_id)
        here = _pc_location(conn, campaign_id, character_id)
    pf_lid = playfield_location_id or (sp.nearest_playfield(here) if here else None)
    out = {"tree": _render_tree(sp, discovered_only, here), "discovered_only": discovered_only}
    if pf_lid and pf_lid in sp.locs and sp.locs[pf_lid].get("playfield"):
        if level is None and here and sp.locs.get(here, {}).get("parent_location_id") == pf_lid:
            level = sp.locs[here].get("coord_z") or 0
        out["playfield_location_id"] = pf_lid
        out["map"] = _render_grid(sp, pf_lid, level, discovered_only, here)
    else:
        out["map"] = None
        out["note"] = "no playfield to draw here yet - showing the location tree only"
    out["playfields"] = [{"location_id": k, "name": l["name"]} for k, l in sp.locs.items()
                         if l.get("playfield") and (not discovered_only or l["is_discovered"])]
    return out


def _hud_position(conn, campaign_id, pcs):
    sp = None
    out = []
    for pc in pcs:
        lid = pc.get("current_location_id")
        if not lid:
            continue
        sp = sp or _Spatial(conn, campaign_id)
        if lid not in sp.locs:
            continue
        v = _location_view(sp, lid)
        pf_lid = sp.nearest_playfield(lid)
        out.append({
            "character": pc["name"], "location_id": lid, "name": v["name"], "path": v["path"], "cell": v["cell"],
            "grid_unit": v["grid_unit"],
            "exits": [{k: x[k] for k in ("to", "to_id", "kind", "direction", "miles", "zones", "on_foot", "barrier",
                                         "discovered") if x.get(k) is not None} for x in v["exits"]],
            "inside": [c["name"] for c in v["children"]][:12],
            "nearby": [n["name"] for n in v.get("nearby", [])][:12],
            "gm_map": _render_grid(sp, pf_lid, (sp.locs[lid].get("coord_z") or 0)
                                   if sp.locs[lid].get("parent_location_id") == pf_lid else 0, False, lid)
            if pf_lid else None,
        })
    return out


def db_promote_route_to_location(connection_id: str, dramatic_question: str, name: str = None):
    """v7: splits a connection A-B into A-R-B with R a new scale_tier='route' location (placed at the
    midpoint cell when both ends are placed in one grid). Kind/terrain/barrier carry over; a distance
    override is halved per leg."""
    with get_conn() as conn:
        c = conn.execute("SELECT * FROM connections WHERE connection_id = ?", (connection_id,)).fetchone()
        if not c:
            return {"error": f"connection {connection_id} not found"}
        c = dict(c)
        sp = _Spatial(conn, c["campaign_id"])
        a, b = sp.locs[c["from_location_id"]], sp.locs[c["to_location_id"]]
        rid = new_id("loc")
        parent = a.get("parent_location_id") if a.get("parent_location_id") == b.get("parent_location_id") else a.get("parent_location_id")
        x = y = z = None
        unit = None
        if parent and sp.placed(a["location_id"]) and sp.placed(b["location_id"]) and a.get("parent_location_id") == b.get("parent_location_id"):
            x, y = round((a["coord_x"] + b["coord_x"]) / 2), round((a["coord_y"] + b["coord_y"]) / 2)
            z = a.get("coord_z") or 0
            unit = sp.locs[parent]["playfield"]["unit"]
        rname = name or f"{c['kind'].title()} between {a['name']} and {b['name']}"
        conn.execute("""INSERT INTO locations (location_id, campaign_id, parent_location_id, name, scale_tier, description,
                        coordinate_unit, coord_x, coord_y, coord_z, terrain) VALUES (?, ?, ?, ?, 'route', ?, ?, ?, ?, ?, ?)""",
                     (rid, c["campaign_id"], parent, rname, dramatic_question, unit, x, y, z, c.get("terrain")))
        half = c["distance"] / 2 if c.get("distance") is not None else None
        for i, (f, t) in enumerate(((c["from_location_id"], rid), (rid, c["to_location_id"]))):
            conn.execute("""INSERT INTO connections (connection_id, campaign_id, from_location_id, to_location_id, kind,
                            terrain, distance, distance_unit, one_way, is_discovered, barrier_json, description)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                         (new_id("conn"), c["campaign_id"], f, t, c["kind"], c.get("terrain"), half, c.get("distance_unit"),
                          c["one_way"], c["is_discovered"], c["barrier_json"] if i == 0 else None, c.get("description")))
        conn.execute("DELETE FROM connections WHERE connection_id = ?", (connection_id,))
    return {"new_location_id": rid, "name": rname, "dramatic_question": dramatic_question, "replaced_connection": connection_id}


_LEGACY_TARGET_KEYS = ("to_location_id", "to", "target_location_id")
_LEGACY_TEXT_KEYS = ("route", "direction", "travel_time", "distance", "distance_note", "distance_or_time",
                     "label", "note", "notes", "description")


def db_migrate_legacy_connections(campaign_id: str):
    """One-time: convert locations.connections_json (pre-v7 free text) into connection rows, then
    clear it. Idempotent. Reverse duplicates collapse into one two-way row; the original free text is
    kept in description. Returns what couldn't be converted."""
    report = {"converted": 0, "merged_reverse": 0, "skipped": []}
    with get_conn() as conn:
        rows = conn.execute("SELECT location_id, name, connections_json FROM locations WHERE campaign_id = ?",
                            (campaign_id,)).fetchall()
        ids = {r["location_id"] for r in rows}
        for r in rows:
            items = jl(r["connections_json"], []) or []
            for it in items:
                if not isinstance(it, dict):
                    report["skipped"].append({"from": r["name"], "entry": it, "why": "not an object"})
                    continue
                tgt = next((it[k] for k in _LEGACY_TARGET_KEYS if it.get(k)), None)
                if tgt not in ids:
                    report["skipped"].append({"from": r["name"], "entry": it, "why": "target missing/unknown"})
                    continue
                text = "; ".join(f"{k}: {it[k]}" for k in _LEGACY_TEXT_KEYS if it.get(k))
                low = text.lower()
                kind = next((k for k in ("road", "bridge", "ford", "river", "tunnel", "stairs", "ladder", "trail", "door", "gate")
                             if k in low), None) or ("trail" if "track" in low else "path")
                data = {"campaign_id": campaign_id, "from_location_id": r["location_id"], "to_location_id": tgt,
                        "kind": kind}
                if isinstance(it.get("distance_miles"), (int, float)):
                    data["distance"] = float(it["distance_miles"])
                    data["distance_unit"] = "mile"
                existing = conn.execute(
                    "SELECT connection_id, description FROM connections WHERE (from_location_id=? AND to_location_id=?) "
                    "OR (from_location_id=? AND to_location_id=?)", (r["location_id"], tgt, tgt, r["location_id"])).fetchone()
                if existing:
                    report["merged_reverse"] += 1
                    if text and text not in (existing["description"] or ""):
                        conn.execute("UPDATE connections SET description = ? WHERE connection_id = ?",
                                     (((existing["description"] or "") + f" | from {r['name']}: {text}").strip(" |"),
                                      existing["connection_id"]))
                    continue
                data["description"] = f"from {r['name']}: {text}" if text else None
                res = _upsert_connection(conn, data)
                if res.get("rejected"):
                    report["skipped"].append({"from": r["name"], "entry": it, "why": res["errors"]})
                else:
                    report["converted"] += 1
            conn.execute("UPDATE locations SET connections_json = '[]' WHERE location_id = ?", (r["location_id"],))
    return report


# ---------------------------------------------------------------------------
# Oracle tables, Lorebook, Content Boundaries, HUD
# ---------------------------------------------------------------------------

# Approved 2026-12-16 (Drop 6): the starter tables the Session Zero step authors, with the conditions the engine
# applies when the agent doesn't pass its own. All unscoped = the campaign-wide fallback tier. newcomers has no
# triggers (the engine rolls it at the newcomer check). binary_odds is gone: ask_oracle uses the fixed curve.
BASELINE_TABLE_DEFAULTS = {
    "action_theme":   (["scene_open", "complication", "search"], 3),
    "sensory_detail": (["scene_open", "travel"], 3),
    "hazards":        (["complication", "travel"], None),
    "npc_motivation": (["npc_creation"], None),
    "plot_twist":     (["twist", "scenario_framing"], None),
    "newcomers":      ([], None),
}
BASELINE_ORACLE_CATEGORIES = [c for c in BASELINE_TABLE_DEFAULTS if c != "newcomers"]
TRIGGER_EVENTS = ("scene_open", "travel", "search", "complication", "npc_creation", "pc_creation",
                  "scenario_framing", "twist", "heat_band", "actor_offscreen")
SCOPE_TYPES = ("location", "terrain", "area_tag")
MAX_TABLE_ROLLS = 4   # most tables a single oracle_table(roll) fires (the winning tier rarely holds more than 2)


def _entry_text(e):
    return e.get("value", e.get("result")) if isinstance(e, dict) else e


def _table_shape_errors(table):
    if not isinstance(table, list) or not table:
        return ["table_json must be a non-empty list (strings, or {value, weight} objects)"]
    weighted = [isinstance(e, dict) for e in table]
    if any(weighted) and not all(weighted):
        return ["table_json mixes plain strings and objects - use one shape"]
    if all(weighted) and any(_entry_text(e) in (None, "") for e in table):
        return ["every object entry needs a value (or result)"]
    if not any(weighted) and any(not str(e or "").strip() for e in table):
        return ["table_json has an empty entry"]
    return []


def _norm_area_tag(t):
    return " ".join(str(t or "").strip().lower().split())


def _loc_context(conn, campaign_id, location_id):
    """(chain of location_ids self->root, effective terrain, set of area tags incl. ancestors') or None."""
    if not location_id:
        return None
    chain, terrain, tags, seen = [], None, set(), set()
    lid = location_id
    while lid and lid not in seen:
        seen.add(lid)
        r = conn.execute("SELECT location_id, campaign_id, parent_location_id, terrain, area_tags_json, playfield_json "
                         "FROM locations WHERE location_id = ?", (lid,)).fetchone()
        if not r or r["campaign_id"] != campaign_id:
            break
        if not chain:
            terrain = r["terrain"]
        elif terrain is None:
            pf = jl(r["playfield_json"], None) or {}
            terrain = pf.get("default_terrain") if len(chain) == 1 else None
        if not chain:   # the spot's OWN zones only - a parent's zone must not outrank the spot's terrain (§19)
            tags.update(_norm_area_tag(t) for t in (jl(r["area_tags_json"], []) or []))
        chain.append(r["location_id"])
        lid = r["parent_location_id"]
    if not chain:
        return None
    return {"chain": chain, "terrain": terrain, "area_tags": tags}


def _table_tier(row, ctx):
    """(rank, label) for a table at this place; rank None = scoped elsewhere. Lower rank = more specific:
    1 area_tag, 2 terrain, 3+depth location chain (own spot first), 100 campaign-wide fallback."""
    st, sv = row["scope_type"], row["scope_value"]
    if not st:
        return 100, "campaign-wide fallback"
    if not ctx:
        return None, None
    if st == "area_tag" and _norm_area_tag(sv) in ctx["area_tags"]:
        return 1, f"area_tag '{_norm_area_tag(sv)}'"
    if st == "terrain" and sv == ctx["terrain"]:
        return 2, f"terrain '{sv}'"
    if st == "location" and sv in ctx["chain"]:
        depth = ctx["chain"].index(sv)
        return 3 + depth, ("this location" if depth == 0 else "parent-location chain") + f" ({sv})"
    return None, None


def _default_location(conn, campaign_id, scene_id=None):
    if scene_id:
        r = conn.execute("SELECT location_id FROM scenes WHERE scene_id = ?", (scene_id,)).fetchone()
        if r and r["location_id"]:
            return r["location_id"]
    pc = _pc_id(conn, campaign_id)
    if pc:
        r = conn.execute("SELECT current_location_id FROM characters WHERE character_id = ?", (pc,)).fetchone()
        return r and r["current_location_id"]
    return None


def _active_scene_id(conn, campaign_id):
    r = conn.execute("SELECT s.scene_id FROM scenes s JOIN scenarios sc ON sc.scenario_id = s.scenario_id "
                     "JOIN arcs a ON a.arc_id = sc.arc_id WHERE a.campaign_id = ? AND s.status = 'active' "
                     "ORDER BY s.created_at DESC LIMIT 1", (campaign_id,)).fetchone()
    return r and r["scene_id"]


def _resolve_tables(conn, campaign_id, location_id=None, trigger_event=None, category=None):
    """The §19 resolver, no rolling. -> {tables: [rows], resolved_by, out_of_scope: [cats]}"""
    sql = "SELECT * FROM oracle_tables WHERE campaign_id = ? AND COALESCE(is_active, 1) = 1"
    args = [campaign_id]
    if category:
        sql += " AND category = ?"
        args.append(category)
    if trigger_event:
        sql += " AND EXISTS (SELECT 1 FROM json_each(COALESCE(trigger_events_json, '[]')) WHERE value = ?)"
        args.append(trigger_event)
    rows = [dict(r) for r in conn.execute(sql + " ORDER BY category", args)]
    ctx = _loc_context(conn, campaign_id, location_id)
    ranked, out_scope = [], []
    for r in rows:
        rank, label = _table_tier(r, ctx)
        if rank is None:
            out_scope.append(r)
        else:
            ranked.append((rank, label, r))
    if category and not ranked and out_scope:   # the GM named the table deliberately - honour it, say so
        return {"tables": out_scope[:1], "resolved_by": "named category (scoped elsewhere - rolled anyway)",
                "out_of_scope": [], "ctx": ctx}
    if not ranked:
        return {"tables": [], "resolved_by": None, "out_of_scope": [r["category"] for r in out_scope], "ctx": ctx}
    # Two layers, each resolved on its own (Drop 7): the general tables (most specific tier wins, the rest are
    # passed over) and the ADDITIVE tables - encounter tables and the like - which roll on top of whatever the
    # general layer picked. Within the additive layer the most specific tier wins too (a room's own encounter
    # table beats the whole dungeon's).
    out = {"tables": [], "resolved_by": None, "out_of_scope": [r["category"] for r in out_scope], "ctx": ctx}
    passed = set()
    for layer in (False, True):
        pool = [x for x in ranked if bool(x[2].get("additive")) == layer]
        if not pool:
            continue
        best = min(x[0] for x in pool)
        win = [x for x in pool if x[0] == best]
        out["tables"] += [x[2] for x in win][:MAX_TABLE_ROLLS]
        passed |= {x[2]["category"] for x in pool if x[0] != best}
        if layer:
            out["additive_by"] = win[0][1]
        else:
            out["resolved_by"] = win[0][1]
    if out["resolved_by"] is None:
        out["resolved_by"] = "additive only: " + out["additive_by"]
    out["passed_over"] = sorted(passed)
    return out


def _hint_now(ref_id, event, location_id=None, by="scenario"):
    """_check_tables_hint from outside a connection, finding the campaign from a scenario id."""
    with get_conn() as conn:
        r = conn.execute("SELECT a.campaign_id FROM scenarios s JOIN arcs a ON a.arc_id = s.arc_id "
                         "WHERE s.scenario_id = ?", (ref_id,)).fetchone()
        return _check_tables_hint(conn, r["campaign_id"], event, location_id) if r else None


def _check_tables_hint(conn, campaign_id, event, location_id=None):
    """For tool results at a trigger checkpoint: which tables answer this event here (no roll). None if none."""
    try:
        res = _resolve_tables(conn, campaign_id, location_id, event)
    except sqlite3.Error:
        return None
    if not res["tables"]:
        return None
    return {"event": event, "categories": [t["category"] for t in res["tables"]], "resolved_by": res["resolved_by"],
            **({"additive_by": res["additive_by"]} if res.get("additive_by") else {}),
            "hint": f"before inventing, oracle_table(roll, trigger_event='{event}') - these tables answer this moment"}


def db_roll_table(campaign_id: str, location_id: str = None, trigger_event: str = None, category: str = None,
                  scene_id: str = None):
    """§19 resolver. Pick the tables that answer this moment, roll them, log each draw (oracle_log kind 'table').
    trigger_event: one of TRIGGER_EVENTS - only tables tagged with it are candidates. category: one table by name.
    Place (location_id, else the scene's location, else the PC's): area_tag > terrain > own/parent location >
    campaign-wide fallback; the most specific tier wins and every table in it is rolled."""
    if not trigger_event and not category:
        return _rejected([f"give trigger_event ({', '.join(TRIGGER_EVENTS)}) or category"])
    if trigger_event and trigger_event not in TRIGGER_EVENTS:
        return _rejected([f"trigger_event must be one of {', '.join(TRIGGER_EVENTS)} (got {trigger_event!r})"])
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone():
            return _rejected([f"no campaign {campaign_id}"])
        warnings = []
        if category:
            row = conn.execute("SELECT is_active FROM oracle_tables WHERE campaign_id = ? AND category = ?",
                               (campaign_id, category)).fetchone()
            if not row:
                return {"error": f"No oracle table found for category '{category}' in campaign {campaign_id}",
                        "rolls": []}
            if not row["is_active"]:
                return _rejected([f"'{category}' is retired"], hint="oracle_table(reactivate) to use it again")
        scene_id = scene_id or _active_scene_id(conn, campaign_id)
        if location_id:
            location_id = _resolve_location_ref(conn, campaign_id, location_id)
            if not location_id:
                return _rejected(["location_id isn't a location in this campaign"])
        else:
            location_id = _default_location(conn, campaign_id, scene_id)
        res = _resolve_tables(conn, campaign_id, location_id, trigger_event, category)
        rolls = []
        for t in res["tables"]:
            table = jl(t["table_json"], []) or []
            if not table:
                warnings.append(f"'{t['category']}' is empty - skipped")
                continue
            entry, etier = _draw_from_table(table)
            conn.execute("INSERT INTO oracle_log (log_id, campaign_id, question, answer, kind, scene_id, category, "
                         "trigger_event, result_json) VALUES (?, ?, ?, ?, 'table', ?, ?, ?, ?)",
                         (new_id("orq"), campaign_id, f"oracle_table(roll) {t['category']}",
                          entry if isinstance(entry, str) else j(entry), scene_id, t["category"], trigger_event,
                          j({"oracle_id": t["oracle_id"], "resolved_by": res["resolved_by"],
                             "location_id": location_id,
                             "scene_mark": conn.execute("SELECT MAX(rowid) FROM scenes").fetchone()[0] or 0})))
            conn.execute("UPDATE oracle_tables SET last_rolled_at = ? WHERE oracle_id = ?", (now_iso(), t["oracle_id"]))
            roll = {"category": t["category"], "result": entry, "table_size": len(table)}
            if etier is not None:
                roll["entry_tier"] = etier
            rolls.append(roll)
        out = {"rolls": rolls, "resolved_by": res["resolved_by"], "location_id": location_id}
        if res.get("additive_by"):
            out["additive_by"] = res["additive_by"]
        if trigger_event:
            out["trigger_event"] = trigger_event
        if res.get("passed_over"):
            out["passed_over"] = res["passed_over"]
        if not res["tables"]:
            out["note"] = ("no active table answers this here - invent it, and if this will come up again author one "
                           "(oracle_table(upsert) with trigger_events" + (f" ['{trigger_event}']" if trigger_event else "")
                           + ")")
        if warnings:
            out["warnings"] = warnings
        return out


def _resolve_location_ref(conn, campaign_id, ref):
    r = conn.execute("SELECT location_id FROM locations WHERE location_id = ? AND campaign_id = ?",
                     (ref, campaign_id)).fetchone()
    if r:
        return r["location_id"]
    rows = conn.execute("SELECT location_id FROM locations WHERE campaign_id = ? AND lower(name) = lower(?)",
                        (campaign_id, str(ref or "").strip())).fetchall()
    return rows[0]["location_id"] if len(rows) == 1 else None


def db_upsert_oracle_table(campaign_id: str, category: str, table_json: list = None, is_dynamic: bool = None,
                           scope_type: str = None, scope_value: str = None, trigger_events: list = None,
                           cadence_backstop_scenes: int = None, additive: bool = None):
    """True upsert keyed on (campaign_id, category). additive=True: the table rolls ALONGSIDE the general
    tables that answer the same moment instead of replacing them (encounter tables). On an existing table only what you pass changes (table_json
    omitted = entries kept). Conditions (§19): scope_type location|terrain|area_tag + scope_value (pass
    scope_type 'none' to clear), trigger_events (list from TRIGGER_EVENTS; [] clears), cadence_backstop_scenes
    (drift alert after N scenes without a roll; 0 clears). A new starter-table category with no trigger_events
    gets the approved defaults (BASELINE_TABLE_DEFAULTS)."""
    category = str(category or "").strip()
    errs, warnings = [], []
    if not category:
        errs.append("category is required")
    table_json = _coerce_json(table_json)
    if table_json is not None:
        errs += _table_shape_errors(table_json)
    trigger_events = _coerce_json(trigger_events)
    if trigger_events is not None:
        if isinstance(trigger_events, str):
            trigger_events = [trigger_events]
        bad = [e for e in trigger_events if e not in TRIGGER_EVENTS]
        if bad:
            errs.append(f"unknown trigger_events {bad} - use {', '.join(TRIGGER_EVENTS)}")
        trigger_events = list(dict.fromkeys(trigger_events))
    if cadence_backstop_scenes is not None:
        try:
            cadence_backstop_scenes = int(cadence_backstop_scenes)
        except (TypeError, ValueError):
            errs.append("cadence_backstop_scenes must be a whole number of scenes")
        else:
            if not 0 <= cadence_backstop_scenes <= 50:
                errs.append("cadence_backstop_scenes must be 0-50 (0 clears it)")
    if scope_type is not None and scope_type not in SCOPE_TYPES + ("none",):
        errs.append(f"scope_type must be one of {', '.join(SCOPE_TYPES)} (or 'none' to clear)")
    if errs:
        return _rejected(errs)
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone():
            return _rejected([f"no campaign {campaign_id}"])
        existing = conn.execute("SELECT * FROM oracle_tables WHERE campaign_id = ? AND category = ?",
                                (campaign_id, category)).fetchone()
        # scope
        new_scope = None   # (type, value) to write, or ("none", None) to clear
        if scope_type == "none":
            new_scope = (None, None)
        elif scope_type:
            sv = str(scope_value or "").strip()
            if not sv:
                return _rejected([f"scope_type {scope_type} needs scope_value"])
            if scope_type == "location":
                lid = _resolve_location_ref(conn, campaign_id, sv)
                if not lid:
                    return _rejected([f"scope_value {sv!r} isn't a location in this campaign (id or unique name)"])
                sv = lid
            elif scope_type == "terrain" and sv not in TERRAINS:
                return _rejected([f"terrain scope must be one of {', '.join(TERRAINS)}"])
            elif scope_type == "area_tag":
                sv = _norm_area_tag(sv)
                used = any(sv in {_norm_area_tag(t) for t in (jl(r[0], []) or [])} for r in conn.execute(
                    "SELECT area_tags_json FROM locations WHERE campaign_id = ? AND area_tags_json IS NOT NULL",
                    (campaign_id,)))
                if not used:
                    warnings.append(f"no location carries area tag '{sv}' yet - add it with location(upsert) "
                                    "(area_tags) or this table never fires")
            new_scope = (scope_type, sv)
        elif scope_value is not None:
            return _rejected(["scope_value without scope_type"])
        if category == "binary_odds":
            warnings.append("binary_odds is no longer read - ask_oracle uses the engine's fixed likelihood curve")
        defaults_applied = False
        if existing:
            oracle_id, created = existing["oracle_id"], False
            sets, args = [], []
            if table_json is not None:
                sets.append("table_json = ?"), args.append(j(table_json))
            if is_dynamic is not None:
                sets.append("is_dynamic = ?"), args.append(int(bool(is_dynamic)))
            if new_scope is not None:
                sets += ["scope_type = ?", "scope_value = ?"]
                args += list(new_scope)
            if trigger_events is not None:
                sets.append("trigger_events_json = ?"), args.append(j(trigger_events))
            if cadence_backstop_scenes is not None:
                sets.append("cadence_backstop_scenes = ?"), args.append(cadence_backstop_scenes or None)
            if additive is not None:
                sets.append("additive = ?"), args.append(int(bool(additive)))
            if not sets:
                return _rejected(["nothing to change - pass table_json and/or a condition field"])
            conn.execute(f"UPDATE oracle_tables SET {', '.join(sets)} WHERE oracle_id = ?", (*args, oracle_id))
            if not existing["is_active"]:
                warnings.append(f"'{category}' is retired - updated, but it won't fire until oracle_table(reactivate)")
            if table_json is not None and len(table_json) <= len(jl(existing["table_json"], []) or []) and \
                    trigger_events is None and new_scope is None:
                warnings.append("table_json replaced the whole list - to add one entry, oracle_table(append) is safer")
        else:
            if table_json is None:
                return _rejected([f"no table '{category}' yet - table_json is required to create it"])
            if trigger_events is None and category in BASELINE_TABLE_DEFAULTS:
                trigger_events, cad = BASELINE_TABLE_DEFAULTS[category]
                trigger_events = list(trigger_events)
                if cadence_backstop_scenes is None:
                    cadence_backstop_scenes = cad
                defaults_applied = True
            oracle_id, created = new_id("orcl"), True
            st, sv = new_scope if new_scope else (None, None)
            conn.execute("INSERT INTO oracle_tables (oracle_id, campaign_id, category, is_dynamic, table_json, "
                         "scope_type, scope_value, trigger_events_json, cadence_backstop_scenes, additive) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (oracle_id, campaign_id, category, int(bool(is_dynamic)), j(table_json), st, sv,
                          j(trigger_events or []), cadence_backstop_scenes or None, int(bool(additive))))
            if not trigger_events and category not in BASELINE_TABLE_DEFAULTS:
                warnings.append("no trigger_events - this table only fires when rolled by name (oracle_table(roll) "
                                "category=...). Tag the moments it serves so it gets used.")
        view = _oracle_view(conn, oracle_id)
    out = {**view, "created": created}
    if defaults_applied:
        out["defaults_applied"] = "starter-table triggers/backstop (pass trigger_events to override)"
    if warnings:
        out["warnings"] = warnings
    return out



# ---------------------------------------------------------------------------
# Name styles + names(generate) (Drop 7, Morgan 2026-12-16)
# ---------------------------------------------------------------------------
# LLM-invented names drift to the same few (Elara, Kael, Thorne). Each campaign keeps naming STYLES - a seed
# list per people/place type (GM-written in Session Zero, or pasted from a generator site) - and every new name
# comes from names(generate): unused seeds, new names from a letter-level Markov model trained on the seeds,
# and root+suffix combinations. Names already in the campaign (and near-misses) are filtered out.

NAME_KINDS = ("person", "place", "faction", "other")
NAME_SEEDS_MIN = 5          # below this there's nothing to learn from
NAME_SEEDS_GOOD = 20        # below this, warn: the generated names will echo the seeds closely
NAME_SEEDS_MAX = 400
NAME_COUNT_DEFAULT, NAME_COUNT_MAX = 8, 20
_NAME_CLEAN = re.compile(r"\s+")


def _style_key(s):
    return " ".join(str(s or "").strip().lower().split())


def _clean_name(s):
    return _NAME_CLEAN.sub(" ", str(s or "").strip()).strip(" ,;")


def _name_norm(s):
    return re.sub(r"[^a-z]", "", str(s or "").lower())


def _campaign_names(conn, campaign_id):
    """Every name already used in the campaign (characters incl. factions, locations), normalized."""
    names = set()
    for sql in ("SELECT name FROM characters WHERE campaign_id = ?", "SELECT name FROM locations WHERE campaign_id = ?"):
        for r in conn.execute(sql, (campaign_id,)):
            full = r[0] or ""
            names.add(_name_norm(full))
            for tok in re.split(r"[\s\-]+", full):   # 'Gorin Ironfoot' blocks a new 'Gorin' too
                if len(_name_norm(tok)) >= 3:
                    names.add(_name_norm(tok))
    names.discard("")
    return names


def _too_close(cand, taken):
    """cand (normalized) is the same as, or a near-miss of, a taken name (Kael / Kaelen, Brann / Bran)."""
    import difflib
    if not cand or cand in taken:
        return True
    for t in taken:
        if len(t) >= 4 and len(cand) >= 4 and (cand.startswith(t) or t.startswith(cand)):
            return True
        if abs(len(t) - len(cand)) <= 2 and t[:3] == cand[:3] and difflib.SequenceMatcher(None, t, cand).ratio() >= 0.8:
            return True
    return False


class _Markov:
    """Letter-level Markov chain over one word position. Order adapts to the amount of seed text."""
    def __init__(self, words, rng):
        self.rng = rng
        self.words = [w for w in words if w]
        total = sum(len(w) for w in self.words)
        self.n = 3 if total >= 160 else 2
        self.table = {}
        for w in self.words:
            s = "^" * self.n + w.lower() + "$"
            for i in range(len(s) - self.n):
                self.table.setdefault(s[i:i + self.n], []).append(s[i + self.n])
        lens = sorted(len(w) for w in self.words) or [5]
        self.min_len = max(3, lens[0])
        self.max_len = lens[-1] + 2
        self.endings = {w.lower()[-2:] for w in self.words if len(w) >= 2}   # 'Kild' / 'Gunnl' end unlike any seed

    def make(self):
        for _ in range(60):
            key, out = "^" * self.n, ""
            while len(out) <= self.max_len + 1:
                nxt = self.rng.choice(self.table.get(key) or ["$"])
                if nxt == "$":
                    break
                out += nxt
                key = key[1:] + nxt
            if not (self.min_len <= len(out) <= self.max_len):
                continue
            if re.search(r"(.)\1\1", out) or out[0] in "'-" or out[-1] in "'-":
                continue
            if self.endings and out[-2:] not in self.endings:
                continue
            return out
        return None


def _cap(word, like):
    """Capitalize like the seeds do (McX / d'Arc styles survive: only the first letter is forced up)."""
    return word[:1].upper() + word[1:] if like is None or like[:1].isupper() else word


def _generate_from_seeds(seeds, rng, tries):
    """New names shaped like the seeds: pick a seed's word count, build each word from its position's chain."""
    split = [s.split(" ") for s in seeds]
    maxpos = max(len(x) for x in split)
    chains = {}
    for pos in range(maxpos):
        words = [x[pos] for x in split if len(x) > pos]
        chains[pos] = _Markov(words, rng)
    seed_norms = {_name_norm(s) for s in seeds}
    out = []
    for _ in range(tries):
        shape = rng.choice(split)
        parts = []
        for pos, like in enumerate(shape):
            w = chains[min(pos, maxpos - 1)].make()
            if not w:
                parts = None
                break
            parts.append(_cap(w, like))
        if parts:
            name = " ".join(parts)
            if _name_norm(name) not in seed_norms:
                out.append(name)
    return out


def db_upsert_name_style(campaign_id: str, style: str, kind: str = None, description: str = None,
                         seeds: list = None, append_seeds: list = None, parts: dict = None):
    """Create or revise a naming style (keyed on campaign + style name, case-insensitive). seeds replaces the seed
    list; append_seeds adds to it (a pasted batch from a name-generator site); parts = {roots: [...],
    suffixes: [...]} for compound names (Harrow + -mere). Only what you pass changes."""
    errs, warnings = [], []
    key = _style_key(style)
    if not key:
        errs.append("style (a name like 'Hill dwarves' or 'Marsh villages') is required")
    if kind is not None and kind not in NAME_KINDS:
        errs.append(f"kind must be one of {', '.join(NAME_KINDS)}")
    seeds, append_seeds, parts = _coerce_json(seeds), _coerce_json(append_seeds), _coerce_json(parts)
    for label, lst in (("seeds", seeds), ("append_seeds", append_seeds)):
        if lst is None:
            continue
        if isinstance(lst, str):   # a pasted block: one name per line or comma-separated
            lst = [x for x in re.split(r"[\n,;]+", lst)]
        if not isinstance(lst, list):
            errs.append(f"{label} must be a list of names (or a pasted block, one per line)")
            continue
        cleaned = list(dict.fromkeys(n for n in (_clean_name(x) for x in lst) if n))
        if label == "seeds":
            seeds = cleaned
        else:
            append_seeds = cleaned
    if parts is not None:
        if parts == {} or parts == "none":
            parts = {}
        elif not isinstance(parts, dict) or not isinstance(parts.get("roots"), list) or \
                not isinstance(parts.get("suffixes"), list):
            errs.append("parts must be {roots: [...], suffixes: [...]} (or {} to clear)")
        else:
            parts = {"roots": [r for r in (_clean_name(x) for x in parts["roots"]) if r],
                     "suffixes": [s for s in (str(x or "").strip() for x in parts["suffixes"]) if s]}
            if not parts["roots"] or not parts["suffixes"]:
                errs.append("parts needs at least one root and one suffix")
    if errs:
        return _rejected(errs)
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone():
            return _rejected([f"no campaign {campaign_id}"])
        row = conn.execute("SELECT * FROM name_styles WHERE campaign_id = ? AND style_key = ?",
                           (campaign_id, key)).fetchone()
        cur = (jl(row["seeds_json"], []) or []) if row else []
        new_seeds = seeds if seeds is not None else cur
        if append_seeds:
            have = {_name_norm(x) for x in new_seeds}
            new_seeds = new_seeds + [x for x in append_seeds if _name_norm(x) not in have]
        if len(new_seeds) > NAME_SEEDS_MAX:
            return _rejected([f"{len(new_seeds)} seeds - keep it to {NAME_SEEDS_MAX}"])
        has_parts = bool(parts) if parts is not None else bool(row and jl(row["parts_json"], None))
        if len(new_seeds) < NAME_SEEDS_MIN and not has_parts:
            return _rejected([f"a style needs at least {NAME_SEEDS_MIN} seed names (or parts) to generate from"],
                             hint=f"{NAME_SEEDS_GOOD}-60 seeds give the best variety")
        if len(new_seeds) < NAME_SEEDS_GOOD and new_seeds:
            warnings.append(f"only {len(new_seeds)} seeds - new names will echo them closely; "
                            f"{NAME_SEEDS_GOOD}-60 give real variety")
        now = now_iso()
        if row:
            sid, created = row["style_id"], False
            sets, args = ["seeds_json = ?", "updated_at = ?"], [j(new_seeds), now]
            if kind is not None:
                sets.append("kind = ?"), args.append(kind)
            if description is not None:
                sets.append("description = ?"), args.append(str(description).strip() or None)
            if parts is not None:
                sets.append("parts_json = ?"), args.append(j(parts) if parts else None)
            conn.execute(f"UPDATE name_styles SET {', '.join(sets)} WHERE style_id = ?", (*args, sid))
        else:
            sid, created = new_id("nstyle"), True
            conn.execute("INSERT INTO name_styles (style_id, campaign_id, style_key, name, kind, description, "
                         "seeds_json, parts_json, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (sid, campaign_id, key, str(style).strip(), kind or "person",
                          (str(description).strip() or None) if description else None, j(new_seeds),
                          j(parts) if parts else None, now))
        out = {**_name_style_view(conn, sid), "created": created}
    if append_seeds is not None:
        out["appended"] = len(append_seeds)
    if warnings:
        out["warnings"] = warnings
    return out


def _name_style_view(conn, style_id, preview=6):
    r = conn.execute("SELECT * FROM name_styles WHERE style_id = ?", (style_id,)).fetchone()
    seeds = jl(r["seeds_json"], []) or []
    out = {"style_id": r["style_id"], "style": r["name"], "kind": r["kind"], "seed_count": len(seeds),
           "seed_preview": seeds[:preview]}
    if r["description"]:
        out["description"] = r["description"]
    p = jl(r["parts_json"], None)
    if p:
        out["parts"] = {"roots": len(p["roots"]), "suffixes": len(p["suffixes"])}
    return out


def db_generate_names(campaign_id: str, style: str = None, count: int = None, mode: str = None, rng=None):
    """Candidate names in a campaign's style. mode: mix (default: some unused seeds, mostly new names, plus
    compounds when the style has parts), new (generated only), seed (unused seeds only), parts (compounds only).
    No style -> the campaign's styles, so you can pick one. Names already in the campaign, and near-misses of
    them, are never offered."""
    rng = rng or random.Random()
    mode = mode or "mix"
    if mode not in ("mix", "new", "seed", "parts"):
        return _rejected(["mode must be mix, new, seed, or parts"])
    try:
        count = max(1, min(NAME_COUNT_MAX, int(count or NAME_COUNT_DEFAULT)))
    except (TypeError, ValueError):
        return _rejected(["count must be a whole number"])
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone():
            return _rejected([f"no campaign {campaign_id}"])
        rows = conn.execute("SELECT style_id FROM name_styles WHERE campaign_id = ? ORDER BY kind, name",
                            (campaign_id,)).fetchall()
        styles = [_name_style_view(conn, r[0], preview=3) for r in rows]
        if not style:
            return {"campaign_id": campaign_id, "styles": styles,
                    "note": ("pick a style and call again" if styles else
                             "no name styles yet - create one with names(style) (a seed list per people / "
                             "place type) before naming anyone")}
        row = conn.execute("SELECT * FROM name_styles WHERE campaign_id = ? AND style_key = ?",
                           (campaign_id, _style_key(style))).fetchone()
        if not row:
            return _rejected([f"no name style '{style}' in this campaign"],
                             hint="styles: " + (", ".join(s["style"] for s in styles) or "none yet - names(style)"))
        taken = _campaign_names(conn, campaign_id)
    seeds = jl(row["seeds_json"], []) or []
    parts = jl(row["parts_json"], None)
    picked, picked_norm = [], set()

    def take(name, source):
        n = _name_norm(name)
        if n in picked_norm or _too_close(n, taken) or any(_too_close(n, {p}) for p in picked_norm):
            return False
        picked.append({"name": name, "source": source})
        picked_norm.add(n)
        return True

    def from_seeds(k):
        pool = seeds[:]
        rng.shuffle(pool)
        for s in pool:
            if k <= 0:
                break
            k -= take(s, "seed")

    def from_parts(k):
        if not parts:
            return
        for _ in range(k * 15):
            if k <= 0:
                break
            root, suf = rng.choice(parts["roots"]), rng.choice(parts["suffixes"])
            name = root + suf.lstrip("-")   # '-mere' -> Harrowmere; ' Ford' keeps its space
            k -= take(name, "parts")

    def from_new(k):
        if len(seeds) < NAME_SEEDS_MIN:
            return
        for name in _generate_from_seeds(seeds, rng, k * 25):
            if k <= 0:
                break
            k -= take(name, "new")

    if mode == "seed":
        from_seeds(count)
    elif mode == "parts":
        from_parts(count)
    elif mode == "new":
        from_new(count)
    else:
        n_seed = max(1, count // 4) if seeds else 0
        n_parts = (count // 3) if parts else 0
        from_seeds(n_seed)
        from_parts(n_parts)
        from_new(count - len(picked))
        if len(picked) < count:   # thin style: top up from whatever has room
            from_parts(count - len(picked))
            from_seeds(count - len(picked))
    rng.shuffle(picked)
    out = {"style": row["name"], "kind": row["kind"], "candidates": picked,
           "note": "pick the one that fits and use it exactly (light tweaks only) - don't invent a name instead"}
    if row["description"]:
        out["sounds_like"] = row["description"]
    if len(picked) < count:
        out["warnings"] = [f"only {len(picked)} fresh names available - append_seeds to grow the style"]
    return out


def _scenes_since_roll(conn, row):
    """Scenes framed (in this table's scope) since its last roll - or since it was created. Each logged roll
    records scene_mark (the newest scenes.rowid at that moment), so the count is exact; a table never rolled
    falls back to its created_at (scene timestamps have 1-second resolution - a tie counts as after)."""
    last = conn.execute("SELECT result_json FROM oracle_log WHERE campaign_id = ? AND category = ? AND kind = 'table' "
                        "ORDER BY rowid DESC LIMIT 1", (row["campaign_id"], row["category"])).fetchone()
    mark = (jl(last["result_json"], {}) or {}).get("scene_mark") if last else None
    since = None
    if mark is None:
        since = _parse_ts(row["created_at"])
        since = since and since.replace(microsecond=0)
    scenes = conn.execute("SELECT s.rowid AS rid, s.location_id, s.created_at FROM scenes s JOIN scenarios sc ON "
                          "sc.scenario_id = s.scenario_id JOIN arcs a ON a.arc_id = sc.arc_id WHERE a.campaign_id = ?",
                          (row["campaign_id"],)).fetchall()
    n, cache = 0, {}
    for s in scenes:
        if mark is not None and s["rid"] <= mark:
            continue
        t = _parse_ts(s["created_at"])
        if since and t and t < since:
            continue
        if row["scope_type"]:
            if s["location_id"] not in cache:
                cache[s["location_id"]] = _loc_context(conn, row["campaign_id"], s["location_id"])
            if _table_tier(row, cache[s["location_id"]])[0] is None:
                continue
        n += 1
    return n


def _oracle_view(conn, oracle_id, preview=3):
    r = dict(conn.execute("SELECT * FROM oracle_tables WHERE oracle_id = ?", (oracle_id,)).fetchone())
    entries = jl(r["table_json"], []) or []
    out = {"oracle_id": r["oracle_id"], "campaign_id": r["campaign_id"], "category": r["category"],
           "is_dynamic": bool(r["is_dynamic"]), "entry_count": len(entries),
           "preview": [_entry_text(e) for e in entries[:preview]],
           "trigger_events": jl(r["trigger_events_json"], []) or [], "is_active": bool(r["is_active"])}
    if r.get("additive"):
        out["additive"] = True
    if r["scope_type"]:
        name = None
        if r["scope_type"] == "location":
            lr = conn.execute("SELECT name FROM locations WHERE location_id = ?", (r["scope_value"],)).fetchone()
            name = lr and lr["name"]
        out["scope"] = {"type": r["scope_type"], "value": r["scope_value"], **({"name": name} if name else {})}
    if r["cadence_backstop_scenes"]:
        out["cadence_backstop_scenes"] = r["cadence_backstop_scenes"]
        out["scenes_since_roll"] = _scenes_since_roll(conn, r)
    out["last_rolled_at"] = r["last_rolled_at"]
    return out


def db_list_oracle_tables(campaign_id: str, category_filter: str = None, include_retired: bool = False,
                          trigger_event: str = None):
    """All oracle tables for a campaign with their conditions (scope, trigger_events, backstop), entry count and
    a 3-entry preview - check here before inventing a near-duplicate category. Retired tables are hidden unless
    include_retired."""
    if trigger_event and trigger_event not in TRIGGER_EVENTS:
        return _rejected([f"trigger_event must be one of {', '.join(TRIGGER_EVENTS)}"])
    with get_conn() as conn:
        sql = "SELECT oracle_id, is_active FROM oracle_tables WHERE campaign_id = ?"
        args = [campaign_id]
        if category_filter:
            sql += " AND category LIKE ?"
            args.append(f"%{category_filter}%")
        if trigger_event:
            sql += " AND EXISTS (SELECT 1 FROM json_each(COALESCE(trigger_events_json, '[]')) WHERE value = ?)"
            args.append(trigger_event)
        rows = conn.execute(sql + " ORDER BY category", args).fetchall()
        tables = [_oracle_view(conn, r["oracle_id"]) for r in rows if include_retired or r["is_active"]]
        retired = sum(1 for r in rows if not r["is_active"])
    out = {"campaign_id": campaign_id, "tables": tables, "count": len(tables)}
    if retired and not include_retired:
        out["retired_hidden"] = retired
    return out


def _table_row(conn, campaign_id, category):
    return conn.execute("SELECT * FROM oracle_tables WHERE campaign_id = ? AND category = ?",
                        (campaign_id, str(category or "").strip())).fetchone()


def db_retire_oracle_table(campaign_id: str, category: str, reason: str = None):
    """Reversible removal (is_active 0): the table stops resolving and drops out of oracle_table(list)."""
    with get_conn() as conn:
        r = _table_row(conn, campaign_id, category)
        if not r:
            return _rejected([f"no table '{category}' in this campaign"])
        if not r["is_active"]:
            return _rejected([f"'{category}' is already retired"])
        conn.execute("UPDATE oracle_tables SET is_active = 0 WHERE oracle_id = ?", (r["oracle_id"],))
        out = {"oracle_id": r["oracle_id"], "category": r["category"], "is_active": False,
               **({"reason": reason.strip()} if str(reason or "").strip() else {})}
        if r["category"] == "newcomers":
            out["warnings"] = ["with newcomers retired, the scenario-end newcomer check is skipped"]
        return out


def db_reactivate_oracle_table(campaign_id: str, category: str):
    with get_conn() as conn:
        r = _table_row(conn, campaign_id, category)
        if not r:
            return _rejected([f"no table '{category}' in this campaign"])
        if r["is_active"]:
            return _rejected([f"'{category}' is already active"])
        conn.execute("UPDATE oracle_tables SET is_active = 1 WHERE oracle_id = ?", (r["oracle_id"],))
        out = {"oracle_id": r["oracle_id"], "category": r["category"], "is_active": True}
        if r["category"] == "binary_odds":
            out["warnings"] = ["binary_odds is no longer read - ask_oracle uses the fixed likelihood curve"]
        return out


def db_append_oracle_entry(campaign_id: str, category: str, entry):
    """Add ONE entry to an existing table without resending the list (avoids the reword-everything drift).
    entry: a string for a plain table, or {value, weight?} for a weighted one."""
    entry = _coerce_json(entry)
    with get_conn() as conn:
        r = _table_row(conn, campaign_id, category)
        if not r:
            return _rejected([f"no table '{category}' in this campaign - create it with oracle_table(upsert)"])
        table = jl(r["table_json"], []) or []
        weighted = bool(table) and isinstance(table[0], dict)
        if weighted:
            if isinstance(entry, str):
                entry = {"value": entry, "weight": 1}
            if not isinstance(entry, dict) or _entry_text(entry) in (None, ""):
                return _rejected(["this table is weighted - entry must be {value, weight?}"])
            entry.setdefault("weight", 1)
        elif not isinstance(entry, str) or not entry.strip():
            return _rejected(["this table holds plain strings - entry must be a non-empty string"])
        else:
            entry = entry.strip()
        text = str(_entry_text(entry)).strip().lower()
        if any(str(_entry_text(e)).strip().lower() == text for e in table):
            return _rejected([f"'{_entry_text(entry)}' is already on the table"])
        table.append(entry)
        conn.execute("UPDATE oracle_tables SET table_json = ? WHERE oracle_id = ?", (j(table), r["oracle_id"]))
        out = {"oracle_id": r["oracle_id"], "category": r["category"], "entry_count": len(table), "added": entry}
        if not r["is_active"]:
            out["warnings"] = [f"'{category}' is retired - oracle_table(reactivate) to use it"]
        return out


def _table_drift_alerts(conn, campaign_id):
    out = []
    for r in conn.execute("SELECT * FROM oracle_tables WHERE campaign_id = ? AND COALESCE(is_active, 1) = 1 AND "
                          "cadence_backstop_scenes > 0 ORDER BY category", (campaign_id,)).fetchall():
        n = _scenes_since_roll(conn, r)
        if n >= r["cadence_backstop_scenes"]:
            evs = jl(r["trigger_events_json"], []) or []
            where = f" (scope {r['scope_type']} {r['scope_value']})" if r["scope_type"] else ""
            out.append(f"TABLE DRIFT: '{r['category']}'{where} unrolled for {n} scenes (backstop "
                       f"{r['cadence_backstop_scenes']}) - at the next " + ("/".join(evs) if evs else "fitting")
                       + " moment, oracle_table(roll) before inventing.")
    return out


def db_upsert_lorebook(campaign_id: str, title: str, keyword_tags: str, content: str,
                        is_provisional: bool = False, entry_id: str = None):
    with get_conn() as conn:
        if entry_id:
            conn.execute(
                "UPDATE lorebook SET title=?, keyword_tags=?, content=?, is_provisional=? WHERE entry_id=?",
                (title, keyword_tags, content, int(is_provisional), entry_id),
            )
        else:
            entry_id = new_id("lore")
            conn.execute(
                """INSERT INTO lorebook (entry_id, campaign_id, title, keyword_tags, content, is_provisional)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (entry_id, campaign_id, title, keyword_tags, content, int(is_provisional)),
            )
    return {"entry_id": entry_id, "title": title, "is_provisional": is_provisional}


def db_promote_lorebook_entry(entry_id: str):
    with get_conn() as conn:
        conn.execute("UPDATE lorebook SET is_provisional = 0 WHERE entry_id = ?", (entry_id,))
    return {"entry_id": entry_id, "is_provisional": False}


def db_query_lorebook(campaign_id: str, keywords_or_text: str):
    terms = [t.strip().lower() for t in keywords_or_text.replace(",", " ").split() if t.strip()]
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM lorebook WHERE campaign_id = ?", (campaign_id,)).fetchall()
    matches = []
    for row in rows_to_list(rows):
        tags = (row["keyword_tags"] or "").lower()
        text = (row["title"] + " " + row["content"]).lower()
        if any(t in tags or t in text for t in terms):
            matches.append(row)
    return {"matches": matches, "query_terms": terms}




def db_get_hud_state(campaign_id: str, scene_id: str = None):
    """scene_id is now optional: when omitted, resolves to the campaign's active scenario's
    active_scene_id automatically (scenarios.active_scene_id), removing a whole class of mix-ups
    where the caller tracked the wrong scene_id across a chat/context boundary.

    Returns active_arc / active_scenario (title, dramatic_question, status, "clock", and the scenario's
    resolved-scene count), so the per-scene "is the dramatic question answered" check needs no other call.

    Drop 3: player_characters and present_npcs carry "concept" and "tags" (the character's tag tree:
    top-level slot tags -> depth children; "concept" falls back to the name); PCs also carry "resolve".
    scene_tags = the scene's active tags (boosts included, lapsed/consumed left out).
    """
    with get_conn() as conn:
        campaign = row_to_dict(conn.execute("SELECT * FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone())
        pcs = rows_to_list(conn.execute(
            "SELECT * FROM characters WHERE campaign_id = ? AND entity_type = 'pc' AND status = 'active'", (campaign_id,)
        ).fetchall())
        _attach_character_tags(conn, campaign_id, pcs)
        for p in pcs:
            p["resolve"] = _resolve_clock(conn, campaign_id, p["character_id"])
        active_arc = None
        if campaign and campaign.get("active_arc_id"):
            active_arc = row_to_dict(conn.execute(
                "SELECT arc_id, title, dramatic_question, status, archetype FROM arcs WHERE arc_id = ?",
                (campaign["active_arc_id"],),
            ).fetchone())
            if active_arc:
                active_arc["clock"] = _clock_view(_primary_clock(conn, "arc", active_arc["arc_id"]))
        active_scenario = None
        if not scene_id and campaign and campaign.get("active_scenario_id"):
            scenario_row = conn.execute(
                "SELECT active_scene_id FROM scenarios WHERE scenario_id = ?", (campaign["active_scenario_id"],)
            ).fetchone()
            if scenario_row:
                scene_id = scenario_row["active_scene_id"]
        if campaign and campaign.get("active_scenario_id"):
            active_scenario = row_to_dict(conn.execute(
                "SELECT scenario_id, title, dramatic_question, status, active_scene_id, archetype FROM scenarios "
                "WHERE scenario_id = ?",
                (campaign["active_scenario_id"],),
            ).fetchone())
            if active_scenario:
                active_scenario["clock"] = _clock_view(_primary_clock(conn, "scenario", active_scenario["scenario_id"]))
                resolved_count = conn.execute(
                    "SELECT COUNT(*) AS n FROM scenes WHERE scenario_id = ? AND status = 'resolved'",
                    (active_scenario["scenario_id"],),
                ).fetchone()
                active_scenario["resolved_scene_count"] = resolved_count["n"] if resolved_count else 0
                if active_scenario.get("archetype") == "mystery":
                    # v6 convergence checkpoint: once the clock is at/after half with the core secret
                    # still hidden, the next clue must point straight at the culprit.
                    rv = conn.execute("SELECT reveals_json FROM scenarios WHERE scenario_id = ?",
                                      (active_scenario["scenario_id"],)).fetchone()
                    cores = [r for r in (jl(rv["reveals_json"], []) or []) if isinstance(r, dict) and r.get("core")]
                    core_revealed = bool(cores) and all(_is_revealed(r) for r in cores)
                    cur = (active_scenario["clock"] or {}).get("current") or 0
                    mx = (active_scenario["clock"] or {}).get("max") or 0
                    active_scenario["mystery"] = {
                        "core_secret_revealed": core_revealed,
                        "convergence_due": (not core_revealed) and mx > 0 and cur * 2 >= mx,
                    }
        scene = None
        scene_tags = []
        present_npcs = []
        if scene_id:
            scene = row_to_dict(conn.execute("SELECT * FROM scenes WHERE scene_id = ?", (scene_id,)).fetchone())
            scene_tags = _tag_tree(_tag_rows(conn, campaign_id, "scope = 'scene' AND target_id = ?", (scene_id,),
                                             include_hidden=True), include_hidden=True)
            present_npcs = rows_to_list(conn.execute(
                """SELECT c.* FROM scene_npcs sn JOIN characters c ON c.character_id = sn.character_id
                   WHERE sn.scene_id = ?""",
                (scene_id,),
            ).fetchall())
            _attach_character_tags(conn, campaign_id, present_npcs)
            pc_id = _pc_id(conn, campaign_id)
            for n in present_npcs:   # v11 decision 7: the GM sees each NPC's feeling toward the PC every turn
                if pc_id and n.get("entity_type") != "pc":
                    rel = conn.execute("SELECT disposition_score FROM relationships WHERE source_entity_id = ? "
                                       "AND target_entity_id = ?", (n["character_id"], pc_id)).fetchone()
                    n["toward_pc"] = ({"score": rel[0], "band": _disposition_band(rel[0])} if rel else None)
        # v7: where the PC is, the exits from there, and the GM-side map of the surrounding playfield -
        # surfaced every turn because the Showrunner never called a tool just to look.
        position = _hud_position(conn, campaign_id, pcs)
        # Every other open clock in play - doom/custom/resolve tracks, plus arc/scenario/
        # scene-scoped ones - minus the two progress clocks already shown on active_arc/active_scenario.
        # Actor agenda clocks are off-stage bookkeeping and stay out of the HUD.
        shown = {(c or {}).get("clock_id") for c in ((active_arc or {}).get("clock"), (active_scenario or {}).get("clock"))}
        shown |= {p["resolve"]["clock_id"] for p in pcs}   # each PC's Resolve rides on its own entry
        conflict = _conflict_view(conn, _open_conflict(conn, campaign_id))
        if conflict:   # its Resolve tracks ride on the conflict block
            shown |= {n.get("clock_id") for ns in conflict["sides"].values() for n in ns}
        open_clocks = [_clock_view(r) for r in conn.execute(
            "SELECT * FROM clocks WHERE campaign_id = ? AND status != 'closed' AND scope != 'actor' "
            "ORDER BY created_at, rowid", (campaign_id,)).fetchall() if r["clock_id"] not in shown]
        gm_alerts = _gm_alerts(conn, campaign, active_arc, active_scenario, scene, present_npcs, open_clocks)
        hot = _hot_factions(conn, campaign_id)
        twist = scene and scene.get("status") == "active" and f"{_twist_count(conn, scene['scene_id'])}/{TWIST_THRESHOLD}"
        core_truths = _ct_compact(_ct_rows(conn, campaign_id))
        clock_note = _clock_note((campaign or {}).get("current_game_time"),
                                 jl((campaign or {}).get("day_rhythm_json"), None))
        within_reach = _within_reach(conn, campaign_id, scene) if scene else []
    return {
        "campaign": campaign, "clock_note": clock_note, "core_truths": core_truths,
        "player_characters": pcs, "active_arc": active_arc,
        "active_scenario": active_scenario, "scene": scene, "scene_tags": scene_tags,
        "present_npcs": present_npcs, "position": position, "open_clocks": open_clocks, "gm_alerts": gm_alerts,
        **({"conflict": conflict} if conflict else {}),
        **({"twist_counter": twist} if twist else {}),
        **({"session_zero_open": True} if campaign and not campaign.get("session_zero_done_at") else {}),
        **({"hot_factions": hot} if hot else {}),
        **({"within_reach": within_reach} if within_reach else {}),
    }


def _gm_alerts(conn, campaign, arc, scenario, scene, present_npcs, open_clocks=()):
    """v8: deterministic GM-only nudges, computed fresh every get_hud_state - they replace prompt
    rules that told the Showrunner to keep remembering these. Never shown to the player."""
    out = []
    if not campaign:
        return out
    sc_clock = (scenario or {}).get("clock") or {}
    if sc_clock.get("clock_full"):
        out.append(f"Scenario clock full ({sc_clock['current']}/{sc_clock['max']}) - "
                   "weigh whether its dramatic question is answered.")
    if (scenario or {}).get("mystery", {}).get("convergence_due"):
        out.append("Mystery convergence due - the next clue points straight at the culprit "
                   "(facet-scenario-architect CONVERGENCE CHECKPOINT); no new go-betweens.")
    arc_clock = (arc or {}).get("clock") or {}
    if arc_clock.get("clock_full"):
        out.append(f"Arc clock full ({arc_clock['current']}/{arc_clock['max']}) - "
                   "weigh whether the arc's question is answered.")
    for c in open_clocks or ():
        if c.get("status") == "completed" and c.get("kind") != "resolve":   # Resolve at 0 = taken out (Drop 4)
            out.append(f"{c['kind'].capitalize()} clock \"{c['label']}\" is at its end ({c['current']}/{c['max']}) - "
                       "pay it off in the fiction, then clock(close) it.")
    for n in present_npcs or []:
        if (n.get("hydration_status") or "sketch") == "sketch":
            why = _plot_significant(conn, n)
            if why:
                out.append(f"{n.get('name')} is {why} and still a sketch - give them Skill + Frailty tags "
                           "(full_sheet) before they matter mechanically.")
        if "toward_pc" in n and n["toward_pc"] is None:   # v11: created before seeding was required
            out.append(f"{n.get('name')} has no disposition toward the PC - relationship(feel) (source "
                       f"{n.get('character_id')}, target 'pc', a delta -5..+5; 0 if indifferent) before they matter.")
    owed = campaign.get("pending_travel_hours") or 0
    if owed:
        out.append(f"Travel time not yet on the clock: {_fmt_hours(owed)} since current_game_time was last set "
                   f"('{campaign.get('current_game_time')}') - fold it into the next campaign(set_time) / start_time.")
    cid = campaign.get("campaign_id")
    if _death_pending(conn, cid):
        out.insert(0, "PC DEATH PENDING - put the three choices (end / successor / near_death) to the player, then "
                      "conflict(resolve_death). Nothing else moves until then.")
    risk = _takeout_risk(conn, cid)
    if risk:
        out.insert(0, "STOP BEFORE THE NEXT ROLL: " + risk["before_next_roll"])
    owed = _harm_owed(conn, cid)
    if owed:
        out.insert(0, "PC was TAKEN OUT - the stakes happen; mint one lasting harm tag on the PC (origin harm). "
                      "Rolls and scene changes are blocked until it exists.")
    live = _open_conflict(conn, cid)
    if live and scene and live["opened_scene_id"] != scene.get("scene_id"):
        out.append(f"A {live['kind']} is still open from an earlier scene ({live['stakes']}) - resume it, or "
                   "conflict(end) / conflict(concede).")
    for p in _pending_proposals(conn, cid):
        out.append(f"PROPOSAL pending ({p['proposal_id']}): {p['summary']} - change(commit) once the player agrees on "
                   "a later turn, or change(withdraw) if they decline.")
    out.extend(_world_gm_alerts(conn, cid))
    out.extend(_table_drift_alerts(conn, cid))
    return out


def _hot_factions(conn, campaign_id):
    return [{"character_id": r["character_id"], "name": r["name"], "heat": r["heat"], "band": _heat_band(r["heat"])}
            for r in conn.execute("SELECT character_id, name, heat FROM characters WHERE campaign_id = ? AND heat >= ? "
                                  "ORDER BY heat DESC, name", (campaign_id, HOT_FLOOR))]


def db_get_recap_context(campaign_id: str):
    """Everything needed for a 'Previously on...' recap in a brand-new chat: no 'session' concept
    exists, so this fires whenever a chat has zero history (ideally a clean scenario boundary, but
    real async solo play won't always land exactly there - a player can just as easily open a new
    chat mid-scenario, even mid-scene). Must therefore work from WHATEVER state the campaign is
    actually in, not just the "last scenario was formally resolved" case.

    Side effect: resets scenes_since_last_chat_boundary / last_chat_boundary_at to zero/now (this IS the start
    of a new chat) and stamps last_turn_at, like begin_turn."""
    with get_conn() as conn:
        campaign = row_to_dict(conn.execute("SELECT * FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone())
        arc = None
        if campaign and campaign.get("active_arc_id"):
            arc = row_to_dict(conn.execute("SELECT * FROM arcs WHERE arc_id = ?", (campaign["active_arc_id"],)).fetchone())
        active_scenario = None
        active_scenario_scenes = []
        open_scene_id = None
        # Only treat active_scenario_id as a genuinely open scenario if its status still says so -
        # scenario(resolve) now NULLs this pointer, but defend here too against any stale data.
        if campaign and campaign.get("active_scenario_id"):
            candidate = row_to_dict(conn.execute(
                "SELECT * FROM scenarios WHERE scenario_id = ?", (campaign["active_scenario_id"],)
            ).fetchone())
            if candidate and candidate.get("status") == "active":
                active_scenario = candidate
                open_scene_id = candidate.get("active_scene_id")
                active_scenario_scenes = rows_to_list(conn.execute(
                    """SELECT scene_id, dramatic_question, scene_summary, start_time, end_time FROM scenes
                       WHERE scenario_id = ? ORDER BY created_at ASC""",
                    (active_scenario["scenario_id"],),
                ).fetchall())
        prior_resolved_scenarios = []
        if arc:
            exclude_id = active_scenario["scenario_id"] if active_scenario else None
            prior_resolved_scenarios = rows_to_list(conn.execute(
                """SELECT scenario_id, title, archetype, status AS outcome, scenario_summary, created_at FROM scenarios
                   WHERE arc_id = ? AND status != 'active' AND scenario_id != COALESCE(?, '')
                   ORDER BY created_at DESC LIMIT 3""",
                (arc["arc_id"], exclude_id),
            ).fetchall())
        recent_archetypes = _recent_scenario_archetypes(conn, campaign_id, limit=5) if campaign else []
        last_arc_retrospective = None
        if not arc and campaign:
            prev = conn.execute(
                """SELECT arc_id, title, retrospective_json FROM arcs WHERE campaign_id = ? AND retrospective_json IS NOT NULL
                   ORDER BY created_at DESC LIMIT 1""", (campaign_id,)).fetchone()
            if prev:
                last_arc_retrospective = {"arc_id": prev["arc_id"], "title": prev["title"],
                                          "retrospective": jl(prev["retrospective_json"], None)}
        recent_events = rows_to_list(conn.execute(
            """SELECT turn_number, player_input, narrative_text, timestamp FROM story_events
               WHERE campaign_id = ? ORDER BY timestamp DESC LIMIT 10""",
            (campaign_id,),
        ).fetchall())
        core_truths = _ct_compact(_ct_rows(conn, campaign_id))
        clock_note = _clock_note((campaign or {}).get("current_game_time"),
                                 jl((campaign or {}).get("day_rhythm_json"), None))
        if campaign:
            conn.execute(
                "UPDATE campaigns SET scenes_since_last_chat_boundary = 0, last_chat_boundary_at = ?, last_turn_at = ? WHERE campaign_id = ?",
                (now_iso(), now_iso(), campaign_id),
            )
    # Mark which scene (if any) is still open, since it won't have a scene_summary to fall back on -
    # the Showrunner should lean on recent_story_events for that one instead of expecting a summary.
    for s in active_scenario_scenes:
        s["is_open"] = s.get("end_time") is None
    return {
        "campaign": campaign,
        "clock_note": clock_note,
        "core_truths": core_truths,
        "active_arc": arc,
        "active_scenario": active_scenario,
        "open_scene_id": open_scene_id,
        "active_scenario_scenes": active_scenario_scenes,
        "prior_resolved_scenarios_this_arc": list(reversed(prior_resolved_scenarios)),
        "recent_scenario_archetypes": recent_archetypes,
        "last_arc_retrospective": last_arc_retrospective,
        "recent_story_events": list(reversed(recent_events)),
    }


def db_begin_turn(campaign_id: str):
    """Drop 7 (Morgan 2026-12-16): marks the start of a player turn - call it first, every turn. It stamps
    campaigns.last_turn_at, which is what the proposal gate reads: change(commit) is refused unless a turn began
    after the proposal was made (propose, stop, the player answers, commit). Replaces get_chat_boundary_status:
    new chats now happen once per scenario (the prompt's scenario-close rule), never on idle time."""
    now = datetime.now(timezone.utc)
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone() is None:
            return _rejected([f"campaign {campaign_id} not found"], hint="campaign(list) finds the id")
        conn.execute("UPDATE campaigns SET last_turn_at = ? WHERE campaign_id = ?", (now.isoformat(), campaign_id))
        pending = conn.execute("SELECT proposal_id, kind FROM proposals WHERE campaign_id = ? AND status = 'pending' "
                               "ORDER BY created_at", (campaign_id,)).fetchall()
    out = {"campaign_id": campaign_id, "turn_started_at": now.isoformat()}
    if pending:
        out["pending_proposals"] = [dict(p) for p in pending]
        out["note"] = ("if the player's message agrees to a pending proposal, change(commit) it now; if they declined, "
                       "change(withdraw)")
    return out

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------



def db_log_story_event(campaign_id: str, scene_id: str, turn_number: int, player_input: str,
                        mechanical_summary_json: dict, narrative_text: str):
    event_id = new_id("evt")
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO story_events (event_id, campaign_id, scene_id, turn_number, player_input,
                                          mechanical_summary_json, narrative_text)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (event_id, campaign_id, scene_id, turn_number, player_input, j(mechanical_summary_json), narrative_text),
        )
    return {"event_id": event_id, "turn_number": turn_number}


# ----------------------------------------------------------------------------------------------
# v7.1: PLAYER HUD - one fixed, player-safe text block ("// hud"). Never includes hidden tags,
# undiscovered places, the GM map, or scenario prep. The Showrunner shows "hud" verbatim.
# ----------------------------------------------------------------------------------------------

_HUD_W = 78
_HUD_VIEW = 15   # map window (cells per side) - the full map is "// map"


def _hud_wrap(label, text, width=_HUD_W, lw=14):
    lines = _tw.wrap(str(text), width - lw) or [""]
    return [f"{label:<{lw}}{lines[0]}"] + [" " * lw + x for x in lines[1:]]


def _hud_rule(title, width=_HUD_W):
    return f"-- {title} " + "-" * max(3, width - len(title) - 4)


def db_get_player_hud(campaign_id: str, character_id: str = None):
    with get_conn() as conn:
        camp = row_to_dict(conn.execute("SELECT * FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone())
        if not camp:
            return {"error": f"no campaign {campaign_id}"}
        q = "SELECT * FROM characters WHERE campaign_id = ? AND entity_type = 'pc'"
        args = [campaign_id]
        if not character_id:
            q += " AND status = 'active'"
        if character_id:
            q += " AND character_id = ?"
            args.append(character_id)
        pcs = rows_to_list(conn.execute(q, args).fetchall())
        if not pcs:
            return {"error": "no player character found"}
        arc = scenario = scene = None
        if camp.get("active_arc_id"):
            arc = row_to_dict(conn.execute("SELECT * FROM arcs WHERE arc_id = ?", (camp["active_arc_id"],)).fetchone())
        if camp.get("active_scenario_id"):
            scenario = row_to_dict(conn.execute("SELECT * FROM scenarios WHERE scenario_id = ?",
                                                (camp["active_scenario_id"],)).fetchone())
            if scenario:
                if scenario.get("active_scene_id"):
                    scene = row_to_dict(conn.execute("SELECT * FROM scenes WHERE scene_id = ?",
                                                     (scenario["active_scene_id"],)).fetchone())
                    if scene and (scene.get("status") or "").lower() in ("resolved", "closed", "ended"):
                        scene = None
        sp = _Spatial(conn, campaign_id)
        npcs = []
        if scene:
            npcs = rows_to_list(conn.execute(
                "SELECT c.character_id, c.name FROM scene_npcs sn JOIN characters c ON c.character_id = sn.character_id "
                "WHERE sn.scene_id = ? ORDER BY c.name", (scene["scene_id"],)).fetchall())
        all_tags = _tag_rows(conn, campaign_id)   # active, not hidden - player-safe
        for pc in pcs:
            pc["resolve"] = _resolve_clock(conn, campaign_id, pc["character_id"])
            pc["factions"] = _member_factions(conn, campaign_id, pc["character_id"], with_tags=False)
        live_conflicts = {r[0] for r in conn.execute("SELECT conflict_id FROM conflicts WHERE campaign_id = ? "
                                                     "AND status = 'open'", (campaign_id,))}
        conflict = _conflict_view(conn, _open_conflict(conn, campaign_id))
        hot = _hot_factions(conn, campaign_id)
        focus_name = scene and scene.get("focus_actor_id") and _char_name(conn, scene["focus_actor_id"])
    out_lines = []
    pc_ids = {p["character_id"] for p in pcs}
    npc_names = {n["character_id"]: n["name"] for n in npcs}
    pc_names = {p["character_id"]: p["name"] for p in pcs}
    pc_factions = {f["faction_id"]: f["name"] for p in pcs for f in p["factions"]}
    for pc in pcs:
        mine = [t for t in all_tags if t["scope"] == "character" and t["target_id"] == pc["character_id"]]
        tree = _tag_tree(mine)
        root = next((t for t in tree if t["kind"] == "concept"), None)
        slots = tree   # slot tags are the character's top-level tags
        rv = pc["resolve"]
        res = f"Resolve [{'#' * rv['current']}{'-' * (rv['max'] - rv['current'])}] {rv['current']}/{rv['max']}"
        title = (pc.get("name") or "PC").upper()
        out_lines.append(f"== {title} " + "=" * max(3, _HUD_W - len(title) - len(res) - 5) + " " + res)
        out_lines += _hud_wrap("Concept", root["phrase"] if root else "(unwritten)")

        def depth(node, pad=2):
            rows = []
            for ch in node["children"]:
                rows += _hud_wrap("", " " * pad + "- " + ch["phrase"])
                rows += depth(ch, pad + 2)
            return rows
        for kind, label in (("skill", "Skills"), ("gear", "Gear"), ("frailty", "Frailty"), ("goal", "Goal"),
                            ("motive", "Motive"), ("nemesis", "Nemesis")):
            items = [t for t in slots if t["kind"] == kind]
            if not items and kind == "nemesis":
                continue
            for i, t in enumerate(items or [{"phrase": "-", "children": []}]):
                out_lines += _hud_wrap(label if i == 0 else "", t["phrase"])
                out_lines += depth(t)
        for i, f in enumerate(pc["factions"]):
            out_lines += _hud_wrap("Faction" if i == 0 else "", f["name"] + (f" ({f['role']})" if f.get("role") else ""))
        out_lines.append("")

    # ---- WHERE ----
    pc0 = pcs[0]
    here = pc0.get("current_location_id")
    out_lines.append(_hud_rule("WHERE"))
    if here and here in sp.locs:
        v = _location_view(sp, here, discovered_only=True)
        out_lines += _hud_wrap("Location", v["path"])
        out_lines += _hud_wrap("Time", camp.get("current_game_time") or "-")
        _note = _clock_note(camp.get("current_game_time"), jl(camp.get("day_rhythm_json"), None))
        if _note:
            out_lines += _hud_wrap("", _note)
        ex = []
        for e in v.get("exits", []):
            if e["kind"] == "exit":
                ex.append(f"out      -> {e['to']}")
                continue
            dist = (f"{e['zones']} zone{'s' if e['zones'] != 1 else ''}" if e.get("zones")
                    else f"{e['miles']:g} mi" if e.get("miles") is not None else "distance unknown")
            t = f", {e['on_foot']} on foot" if e.get("on_foot") else ""
            b = e.get("barrier") or {}
            bar = f"  [! {b.get('tag') or b.get('description') or 'barrier'}]" if b else ""
            ex.append(f"{(e.get('direction') or '-'):<8} -> {e['to']} ({e['kind']}, {dist}{t}){bar}")
        if not ex:
            ex = ["(no known ways onward)"]
        out_lines += _hud_wrap("Exits", ex[0])
        for x in ex[1:]:
            out_lines += _hud_wrap("", x)
        if v.get("children"):
            out_lines += _hud_wrap("Inside", ", ".join(c["name"] for c in v["children"]))
        if v.get("nearby"):
            out_lines += _hud_wrap("Nearby", ", ".join(n["name"] for n in v["nearby"]))
        chain = sp.chain(here)
    else:
        out_lines += _hud_wrap("Location", "(not tracked yet)")
        out_lines += _hud_wrap("Time", camp.get("current_game_time") or "-")
        _note = _clock_note(camp.get("current_game_time"), jl(camp.get("day_rhythm_json"), None))
        if _note:
            out_lines += _hud_wrap("", _note)
        chain = []
    out_lines.append("")

    # ---- SCENE ----
    out_lines.append(_hud_rule("SCENE"))
    if scene:
        loc = sp.locs.get(scene.get("location_id"))
        st = scene.get("scene_type")
        if st:
            out_lines += _hud_wrap("Type", SCENE_TYPE_MEANING[st].split(" - ")[0] +
                                   (f" - cut away to {focus_name}" if st == "meanwhile" and focus_name else ""))
        out_lines += _hud_wrap("Scene at", loc["name"] if loc else "-")
        out_lines += _hud_wrap("With", ", ".join(n["name"] for n in npcs) or "(no one else)")
    else:
        out_lines += _hud_wrap("Scene", "No scene in progress (between scenes)")
    if scenario:
        out_lines += _hud_wrap("Scenario", scenario.get("title") or "-")
    lv = (camp or {}).get("lethality") or "declared"
    out_lines += _hud_wrap("Lethality", {"off": "off - no one dies; the worst is being taken out",
                                         "declared": "declared - death only in a conflict named lethal first",
                                         "gritty": "gritty - lethal fights, plus single deadly moments (a fall, a poison); always flagged before the roll"}.get(lv, lv))
    out_lines.append("")

    # ---- CONFLICT (Drop 4) ----
    if conflict:
        out_lines.append(_hud_rule(conflict["kind"].upper()))
        out_lines += _hud_wrap("Stakes", conflict["stakes"])
        if conflict["lethal"]:
            out_lines += _hud_wrap("", "LETHAL - death is on the line (you may back off or concede)")
        if conflict.get("tally") is not None:
            out_lines += _hud_wrap("Score", f"You {conflict['tally'].get('pc', 0)} - "
                                            f"{conflict['tally'].get('opposition', 0)} Them (first to "
                                            f"{conflict['contest_target']})")
        for side, label in (("pc", "With you"), ("opposition", "Against")):
            nodes = [n for n in conflict["sides"][side] if not (side == "pc" and n.get("character_id") in pc_ids)]
            for i, n in enumerate(nodes):
                track = (f"[{'#' * n['resolve']}{'-' * (n['resolve_max'] - n['resolve'])}] {n['resolve']}/{n['resolve_max']}"
                         + ("  OUT" if n.get("out") else "")) if "resolve" in n else ""
                out_lines += _hud_wrap(label if i == 0 else "", f"{n['name']}  {track}".rstrip())
        out_lines.append("")

    # ---- HEAT (Drop 4): who's actively after you ----
    if hot:
        out_lines.append(_hud_rule("HEAT"))
        for h in hot:
            out_lines += _hud_wrap(h["band"].capitalize(), f"{h['name']} ({h['heat']})")
        out_lines.append("")

    # ---- ACTIVE TAGS ----
    out_lines.append(_hud_rule("ACTIVE TAGS"))
    active = []
    for t in all_tags:   # lapsed/consumed/hidden never reach here
        sc_, tgt, life = t["scope"], t["target_id"], t["lifespan"]
        if sc_ == "character" and tgt in pc_ids:
            if t["kind"] != "tag" or t.get("parent_tag_id"):
                continue   # on the sheet above
            where = f"on {pc_names[tgt]}"
        elif sc_ == "character" and tgt in npc_names and life != "permanent":
            where = f"on {npc_names[tgt]}"
        elif sc_ == "character" and tgt in pc_factions and not t.get("parent_tag_id"):
            where = f"via {pc_factions[tgt]}"   # the PC's faction: drawable when acting on its behalf
        elif sc_ == "scene" and scene and tgt == scene["scene_id"]:
            where = "scene"
        elif sc_ == "conflict" and tgt in live_conflicts:
            where = "conflict"
        elif sc_ == "location" and tgt in chain:
            where = sp.name(tgt)
        elif sc_ == "scenario" and scenario and tgt == scenario["scenario_id"]:
            where = "scenario"
        elif sc_ == "arc" and arc and tgt == arc["arc_id"]:
            where = "arc"
        elif sc_ == "world":
            where = "world"
        else:
            continue
        mark = "[boost]" if life == "boost" else "[harm]" if t.get("origin") == "harm" else ""
        rank = (0 if where in ("scene", "conflict") else 1 if where.startswith("on ") else
                1.5 if where.startswith("via ") else 3 if where in ("arc", "world", "scenario") else 2)
        active.append((rank, mark, t["phrase"], where))
    active.sort(key=lambda x: (x[0], x[1] == ""))
    if not active:
        out_lines.append("(none)")
    for _, mark, phrase, where in active:
        body = _tw.wrap(f"{phrase}  ({where})", _HUD_W - 10) or [""]
        out_lines.append(f"{mark:<10}{body[0]}")
        out_lines += [" " * 10 + x for x in body[1:]]
    out_lines.append("")

    # ---- MAP ----
    out_lines.append(_hud_rule("MAP"))
    pf_lid = sp.nearest_playfield(here) if here and here in sp.locs else None
    if pf_lid and sp.locs[pf_lid].get("playfield"):
        lvl = (sp.locs[here].get("coord_z") or 0) if sp.locs[here].get("parent_location_id") == pf_lid else None
        out_lines.append(_render_grid(sp, pf_lid, lvl, True, here, view=_HUD_VIEW, routes=False))
    else:
        out_lines.append("(no map for this area yet)")
    return {"hud": "\n".join(out_lines).rstrip(), "character_id": pc0["character_id"]}


# ---------------------------------------------------------------------------
# v9 core truths + day rhythm (2026-12-14)
# ---------------------------------------------------------------------------
MAX_CORE_TRUTHS = 12
_CT_TITLE_MAX, _CT_RULE_MAX, _CT_WRONG_MAX, _CT_WRONG_LEN = 80, 700, 6, 160


def _ct_rows(conn, campaign_id):
    rows = rows_to_list(conn.execute("SELECT * FROM core_truths WHERE campaign_id = ? ORDER BY sort_order, created_at",
                                     (campaign_id,)).fetchall())
    for r in rows:
        r["wrong_examples"] = jl(r.pop("wrong_examples_json", None), []) or []
    return rows


def _ct_compact(rows):
    """What the Showrunner sees every turn: rule + the exact wrong phrasings to catch."""
    return [{"truth_id": r["truth_id"], "title": r["title"], "rule": r["rule"],
             **({"wrong": r["wrong_examples"]} if r["wrong_examples"] else {})} for r in rows]


def _ct_text(rows, rhythm=None):
    """Player-facing, fixed layout - shown verbatim by '// canon'."""
    out = [_hud_rule("CORE TRUTHS")]
    if not rows:
        out.append("(none yet - '// canon add' to propose one)")
    for n, r in enumerate(rows, 1):
        out.append(f"{n}. {r['title']}")
        for line in textwrap.wrap(r["rule"], _HUD_W - 4):
            out.append("    " + line)
        for w in r["wrong_examples"]:
            for k, line in enumerate(textwrap.wrap(f"not: {w}", _HUD_W - 6)):
                out.append(("    x " if k == 0 else "      ") + line)
        out.append("")
    if rhythm:
        out.append(_hud_rule("DAY RHYTHM"))
        out.append(f"    {rhythm.get('who') or 'PC'}: up at {rhythm['wake']}, asleep at {rhythm['sleep']}")
        for p in rhythm.get("phases") or []:
            out.append(f"    from {p['from']}  {p['name']}")
    return "\n".join(out).rstrip()


def _ct_validate(title, rule, wrong):
    errs = []
    if not (title or "").strip():
        errs.append("title is required")
    elif len(title) > _CT_TITLE_MAX:
        errs.append(f"title is {len(title)} chars - keep it under {_CT_TITLE_MAX}")
    if not (rule or "").strip():
        errs.append("rule is required")
    elif len(rule) > _CT_RULE_MAX:
        errs.append(f"rule is {len(rule)} chars - a core truth is a working rule, not lore; keep it under "
                    f"{_CT_RULE_MAX} and leave the background in the lorebook")
    if not isinstance(wrong, list) or any(not isinstance(w, str) or not w.strip() for w in wrong):
        errs.append("wrong_examples must be a list of non-empty strings")
    else:
        if len(wrong) > _CT_WRONG_MAX:
            errs.append(f"{len(wrong)} wrong_examples - keep the {_CT_WRONG_MAX} most telling")
        errs += [f"wrong example too long ({len(w)} chars, max {_CT_WRONG_LEN}): {w[:40]!r}..."
                 for w in wrong if len(w) > _CT_WRONG_LEN]
    return errs


def db_upsert_core_truth(campaign_id: str, title: str = None, rule: str = None, wrong_examples: list = None,
                         truth_id: str = None, add_wrong_example: str = None, sort_order: int = None,
                         _via_proposal: bool = False):
    """Create (no truth_id) or edit (truth_id) a core truth. On edit only the fields you pass change;
    add_wrong_example appends one phrasing to the existing list (the correction path).
    Drop 5: direct writes only during Session Zero. After it, everything goes through change(propose) except
    a pure add_wrong_example on an existing truth (a correction sharpens the rule, it doesn't change it)."""
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone():
            return _rejected([f"no campaign {campaign_id}"])
        correction_only = bool(truth_id and add_wrong_example and title is None and rule is None
                               and wrong_examples is None and sort_order is None)
        if not _via_proposal and not correction_only and _session_zero_done(conn, campaign_id):
            return _rejected(["Session Zero is over - core truths change only through change(propose) "
                              "(core_truth_add / core_truth_edit), committed on a later turn after the player agrees"],
                             hint="add_wrong_example alone on an existing truth is still allowed directly")
        rows = _ct_rows(conn, campaign_id)
        if truth_id:
            cur = next((r for r in rows if r["truth_id"] == truth_id), None)
            if not cur:
                return _rejected([f"no core truth {truth_id} in this campaign - core_truth(list) shows the ids"])
            new_title = cur["title"] if title is None else title
            new_rule = cur["rule"] if rule is None else rule
            new_wrong = list(cur["wrong_examples"] if wrong_examples is None else _coerce_json(wrong_examples) or [])
            if add_wrong_example and add_wrong_example.strip() not in new_wrong:
                new_wrong.append(add_wrong_example.strip())
            errs = _ct_validate(new_title, new_rule, new_wrong)
            if any(r["title"].strip().lower() == (new_title or "").strip().lower() and r["truth_id"] != truth_id for r in rows):
                errs.append(f"another core truth is already titled {new_title!r}")
            if errs:
                return _rejected(errs)
            conn.execute("UPDATE core_truths SET title = ?, rule = ?, wrong_examples_json = ?, sort_order = ?, "
                         "updated_at = ? WHERE truth_id = ?",
                         (new_title.strip(), new_rule.strip(), j(new_wrong),
                          cur["sort_order"] if sort_order is None else sort_order, now_iso(), truth_id))
            created = False
        else:
            wrong = _coerce_json(wrong_examples) or []
            if add_wrong_example:
                wrong = list(wrong) + [add_wrong_example.strip()]
            errs = _ct_validate(title, rule, wrong)
            dup = next((r for r in rows if r["title"].strip().lower() == (title or "").strip().lower()), None)
            if dup:
                errs.append(f"already exists as {dup['truth_id']} - pass truth_id to edit it instead")
            if len(rows) >= MAX_CORE_TRUTHS:
                errs.append(f"this campaign already has {MAX_CORE_TRUTHS} core truths (the cap) - merge or remove "
                            f"one first (core_truth(remove)); the rest belongs in the lorebook")
            if errs:
                return _rejected(errs)
            truth_id = new_id("truth")
            conn.execute("INSERT INTO core_truths (truth_id, campaign_id, title, rule, wrong_examples_json, sort_order, "
                         "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (truth_id, campaign_id, title.strip(), rule.strip(), j(wrong),
                          len(rows) + 1 if sort_order is None else sort_order, now_iso(), now_iso()))
            created = True
        rows = _ct_rows(conn, campaign_id)
    me = next(r for r in rows if r["truth_id"] == truth_id)
    return {"truth_id": truth_id, "created": created, "truth": _ct_compact([me])[0],
            "count": len(rows), "cap": MAX_CORE_TRUTHS}


def db_remove_core_truth(truth_id: str, _via_proposal: bool = False):
    with get_conn() as conn:
        r = conn.execute("SELECT title, campaign_id FROM core_truths WHERE truth_id = ?", (truth_id,)).fetchone()
        if not r:
            return _rejected([f"no core truth {truth_id}"])
        if not _via_proposal and _session_zero_done(conn, r["campaign_id"]):
            return _rejected(["Session Zero is over - removing a core truth goes through "
                              "change(propose, kind=core_truth_remove), committed on a later turn after the player agrees"])
        conn.execute("DELETE FROM core_truths WHERE truth_id = ?", (truth_id,))
        left = conn.execute("SELECT COUNT(*) FROM core_truths WHERE campaign_id = ?", (r["campaign_id"],)).fetchone()[0]
    return {"removed": truth_id, "title": r["title"], "count": left}


def db_list_core_truths(campaign_id: str):
    with get_conn() as conn:
        camp = conn.execute("SELECT day_rhythm_json, current_game_time FROM campaigns WHERE campaign_id = ?",
                            (campaign_id,)).fetchone()
        if not camp:
            return {"error": f"no campaign {campaign_id}"}
        rows = _ct_rows(conn, campaign_id)
    rhythm = jl(camp["day_rhythm_json"], None)
    return {"campaign_id": campaign_id, "count": len(rows), "cap": MAX_CORE_TRUTHS,
            "truths": [{**_ct_compact([r])[0], "sort_order": r["sort_order"]} for r in rows],
            "day_rhythm": rhythm, "text": _ct_text(rows, rhythm)}


# ---- day rhythm + clock note ----
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_TOD_WORDS = [  # longest/most specific first; hour of day each phrase implies (approximate)
    (r"before dawn|pre-?dawn|predawn", 5), (r"after midnight|small hours|deep night|dead of night", 2),
    (r"midnight", 0), (r"dawn|sunrise|daybreak|first light", 6), (r"early morning", 7),
    (r"mid-?morning", 9), (r"late morning", 10), (r"morning", 8.5), (r"noon|midday|mid-day", 12),
    (r"early afternoon", 13.5), (r"late afternoon", 17), (r"afternoon", 15),
    (r"dusk|sunset|sundown|twilight|nightfall|gloaming", 18), (r"early evening", 18.5),
    (r"late evening", 21.5), (r"evening", 20), (r"late night", 23.5), (r"night", 22),
]


def _hhmm(s):
    m = _HHMM.match(str(s or "").strip())
    return int(m.group(1)) + int(m.group(2)) / 60 if m else None


def _hour_of(game_time):
    """(hour float, how it was read) from an ISO time, '14:30' / '10am', or words like 'before dawn'."""
    t = str(game_time or "")
    if "T" in t:
        try:
            dt = datetime.fromisoformat(t)
            return dt.hour + dt.minute / 60, dt.strftime("%H:%M")
        except ValueError:
            pass
    low = t.lower()
    m = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", low)
    if m:
        return int(m.group(1)) + int(m.group(2)) / 60, m.group(0)
    m = re.search(r"\b(1[0-2]|0?[1-9])\s*(am|pm|a\.m\.|p\.m\.)", low)
    if m:
        h = int(m.group(1)) % 12 + (12 if m.group(2).startswith("p") else 0)
        return float(h), m.group(0)
    for pat, h in _TOD_WORDS:
        m = re.search(rf"\b({pat})\b", low)
        if m:
            return float(h), m.group(1)
    return None, None


def _fmt_h(h):
    h %= 24
    return f"{int(h):02d}:{int(round((h - int(h)) * 60)) % 60:02d}"


def _clock_note(game_time, rhythm):
    """One line reading the clock against whose day it is. None when no rhythm is set."""
    if not rhythm:
        return None
    who = rhythm.get("who") or "the PC's people"
    wake, sleep = _hhmm(rhythm.get("wake")), _hhmm(rhythm.get("sleep"))
    if wake is None or sleep is None:
        return None
    h, read_as = _hour_of(game_time)
    if h is None:
        return (f"Time of day isn't in current_game_time ('{game_time}') - add one (e.g. 'dusk', '03:00') so it "
                f"can be read against {who}'s day (up {rhythm['wake']}, asleep {rhythm['sleep']}).")
    awake_for = (h - wake) % 24
    day_len = (sleep - wake) % 24 or 24
    phase = None
    phases = sorted(((_hhmm(p.get("from")), p.get("name")) for p in rhythm.get("phases") or []
                     if _hhmm(p.get("from")) is not None), key=lambda x: (x[0] - wake) % 24)
    for start, name in phases:
        if (h - wake) % 24 >= (start - wake) % 24:
            phase = name
    head = f"~{_fmt_h(h)} ({read_as})"
    to_sleep, past_sleep = (sleep - h) % 24, (h - sleep) % 24
    if to_sleep <= 0.75 or past_sleep < 0.75:
        return f"{head} - {who}: about bedtime now (asleep {rhythm['sleep']}-{rhythm['wake']})."
    elif awake_for < day_len:
        left = day_len - awake_for
        s = f"{head} - {who}: awake ~{awake_for:.0f}h, bedtime in ~{left:.0f}h ({rhythm['sleep']})"
    else:
        s = (f"{head} - {who}: normally ASLEEP now (asleep {rhythm['sleep']}-{rhythm['wake']}), "
             f"~{(wake - h) % 24:.0f}h until they wake; being up now is pushing against their nature")
    return s + (f". Phase: {phase}." if phase else ".")


def db_set_day_rhythm(campaign_id: str, who: str = None, wake: str = None, sleep: str = None,
                      phases: list = None, clear: bool = False):
    """Declare whose waking day the campaign clock is read against. wake/sleep are 'HH:MM' (24h).
    phases: optional [{"from": "HH:MM", "name": "..."}] - what that stretch of their day is called."""
    if clear:
        with get_conn() as conn:
            conn.execute("UPDATE campaigns SET day_rhythm_json = NULL WHERE campaign_id = ?", (campaign_id,))
        return {"campaign_id": campaign_id, "day_rhythm": None}
    errs = []
    if _hhmm(wake) is None:
        errs.append(f"wake must be 'HH:MM' 24h, got {wake!r}")
    if _hhmm(sleep) is None:
        errs.append(f"sleep must be 'HH:MM' 24h, got {sleep!r}")
    phases = _coerce_json(phases) or []
    for p in phases:
        if not isinstance(p, dict) or _hhmm(p.get("from")) is None or not str(p.get("name") or "").strip():
            errs.append(f"each phase needs from 'HH:MM' and a name - got {p!r}")
    if errs:
        return _rejected(errs)
    rhythm = {"who": (who or "").strip() or None, "wake": wake, "sleep": sleep,
              "phases": [{"from": p["from"], "name": p["name"].strip()} for p in phases]}
    with get_conn() as conn:
        camp = conn.execute("SELECT current_game_time FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
        if not camp:
            return _rejected([f"no campaign {campaign_id}"])
        conn.execute("UPDATE campaigns SET day_rhythm_json = ? WHERE campaign_id = ?", (j(rhythm), campaign_id))
    return {"campaign_id": campaign_id, "day_rhythm": rhythm,
            "clock_note_now": _clock_note(camp["current_game_time"], rhythm)}


# ===========================================================================
# v10: World Actors
# ===========================================================================

WORLD_SETTINGS_DEFAULTS = {
    "active_cap": 8,               # rival actors active at once (PC assets are outside it)
    "actions_per_scene": 2,        # full rival actions per scene end (pending reactions first)
    "asset_actions_per_scene": 1,  # PC-asset actions per scene end
    "wake_cap": 1,                 # dormant wakes per scenario end
    "dormant_hint_cap": 2,         # dormant 'hints' per scenario end
    "surfacing_cap": 2,            # unfound secrets surfaced by the frame_scene look
    "quiet_floor_scenarios": 2,    # an active actor quiet this many whole scenarios gets a forced action
    "newcomer_check": True,        # also needs a 'newcomers' oracle table to run
    "approve_new_actors": False,   # newcomer/successor drafts wait for the player's OK before going live
}
_WORLD_SETTING_TYPES = {k: type(v) for k, v in WORLD_SETTINGS_DEFAULTS.items()}
ACTOR_LANES = ("rival", "asset")
ACTOR_STATES = ("active", "dormant", "retired")
ACTOR_TEMPOS = ("fast", "steady", "slow")


def _world_settings(conn, campaign_id):
    row = conn.execute("SELECT actor_settings_json FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
    stored = jl(row["actor_settings_json"], {}) if row else {}
    return {**WORLD_SETTINGS_DEFAULTS, **(stored or {})}


def db_set_world_settings(campaign_id: str, settings: dict = None):
    """v10: per-campaign World Actors knobs (partial update; omitted keys keep their value). Returns the
    full effective settings. Keys: see WORLD_SETTINGS_DEFAULTS."""
    settings = settings or {}
    errors = []
    for k, v in settings.items():
        if k not in WORLD_SETTINGS_DEFAULTS:
            errors.append(f"unknown setting {k!r} - valid: {', '.join(WORLD_SETTINGS_DEFAULTS)}")
            continue
        want = _WORLD_SETTING_TYPES[k]
        if want is bool:
            if not isinstance(v, bool):
                errors.append(f"{k} must be true/false")
        elif not isinstance(v, int) or isinstance(v, bool):
            errors.append(f"{k} must be a whole number")
        elif v < (1 if k in ("active_cap", "actions_per_scene") else 0):
            errors.append(f"{k} is too low ({v})")
    if errors:
        return _rejected(errors)
    with get_conn() as conn:
        row = conn.execute("SELECT actor_settings_json FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
        if not row:
            return _rejected([f"campaign {campaign_id} not found"])
        merged = {**(jl(row["actor_settings_json"], {}) or {}), **settings}
        conn.execute("UPDATE campaigns SET actor_settings_json = ? WHERE campaign_id = ?", (j(merged), campaign_id))
        return {"campaign_id": campaign_id, "settings": _world_settings(conn, campaign_id)}


def _advance_world_clock(conn, campaign_id, hours):
    if hours:
        conn.execute("UPDATE campaigns SET world_clock_hours = COALESCE(world_clock_hours, 0) + ? WHERE campaign_id = ?",
                     (float(hours), campaign_id))
    row = conn.execute("SELECT world_clock_hours FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
    return (row and row["world_clock_hours"]) or 0


def _world_clock(conn, campaign_id):
    return _advance_world_clock(conn, campaign_id, 0)


def _actor_row(conn, character_id):
    r = conn.execute(f"""SELECT w.*, c.name, c.entity_type, c.hydration_status, {_CONCEPT_SQL.format(a='c')} AS concept
                        FROM world_actors w JOIN characters c ON c.character_id = w.character_id
                        WHERE w.character_id = ?""", (character_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["members"] = _faction_members(conn, character_id, ids_only=True)
    d["beliefs"] = jl(d.pop("beliefs_json"), [])
    clock = _agenda_clock(conn, d["campaign_id"], character_id)
    d.update(agenda_clock_id=clock["clock_id"], clock_current=clock["current"], clock_max=clock["max"],
             clock_full=clock["current"] >= clock["max"])
    return d


def _active_rival_count(conn, campaign_id, exclude=None):
    return conn.execute("""SELECT COUNT(*) AS n FROM world_actors WHERE campaign_id = ? AND lane = 'rival'
                           AND state = 'active' AND character_id != ?""",
                        (campaign_id, exclude or "")).fetchone()["n"]


def _bench_suggestion(conn, campaign_id, exclude=None):
    """Longest-quiet active rival (the one the cap rule says to bench first)."""
    r = conn.execute("""SELECT w.character_id, c.name, w.scenarios_since_action, w.scenes_since_action
                        FROM world_actors w JOIN characters c ON c.character_id = w.character_id
                        WHERE w.campaign_id = ? AND w.lane = 'rival' AND w.state = 'active' AND w.character_id != ?
                        ORDER BY w.scenarios_since_action DESC, w.scenes_since_action DESC, w.updated_at ASC LIMIT 1""",
                     (campaign_id, exclude or "")).fetchone()
    return dict(r) if r else None


def db_upsert_world_actor(campaign_id, data):
    try:
        return _upsert_world_actor(campaign_id, data, via_proposal=False)
    except _TagReject as e:
        return _rejected(e.errors, hint=e.hint)


def _upsert_world_actor(campaign_id: str, data: dict, via_proposal: bool = False):
    """v10: put a character on the World Actors roster, or partially update its roster entry.
    data: character_id (required - create the character first with character(upsert)), lane (rival|asset),
    state (active|dormant|retired), agenda (required on create), current_move, clock_max, clock_current,
    tempo (fast|steady|slow), face_id, home_location_id, members (list of character_ids), reason
    (required to retire; recorded for any state change). Rival actors count against active_cap; PC
    assets never go dormant."""
    data = dict(data or {})
    cid = data.get("character_id")
    errors = []
    with get_conn() as conn:
        ch = conn.execute("SELECT * FROM characters WHERE character_id = ?", (cid or "",)).fetchone()
        if not ch:
            return _rejected([f"character {cid!r} not found - create it with character(upsert) first"])
        if ch["campaign_id"] != campaign_id:
            return _rejected([f"character {cid} belongs to campaign {ch['campaign_id']}, not {campaign_id}"])
        existing = conn.execute("SELECT * FROM world_actors WHERE character_id = ?", (cid,)).fetchone()
        lane = data.get("lane", existing["lane"] if existing else "rival")
        state = data.get("state", existing["state"] if existing else "active")
        tempo = data.get("tempo", existing["tempo"] if existing else "steady")
        if lane not in ACTOR_LANES:
            errors.append(f"lane must be one of {ACTOR_LANES} (got {lane!r})")
        if state not in ACTOR_STATES:
            errors.append(f"state must be one of {ACTOR_STATES} (got {state!r})")
        if tempo not in ACTOR_TEMPOS:
            errors.append(f"tempo must be one of {ACTOR_TEMPOS} (got {tempo!r})")
        if not existing and not str(data.get("agenda") or "").strip():
            errors.append("agenda is required when adding an actor - what it wants")
        if lane == "asset" and state == "dormant":
            errors.append("a PC asset never goes dormant (it stays in its own lane, outside the cap); retire it instead if it's gone")
        changing_state = existing is None or state != existing["state"]
        if state == "retired" and changing_state and not str(data.get("reason") or "").strip():
            errors.append("reason is required to retire an actor (killed, absorbed, disbanded, ...)")
        if state == "retired" and changing_state and existing and not via_proposal:
            errors.append("retiring a roster actor needs the player's sign-off: change(propose, kind actor_retire, "
                          "target_id, payload {reason}), then change(commit) on a later turn (plan 1.8/1.9)")
        for k, floor in (("clock_max", 1), ("clock_current", 0)):
            if k in data and (not isinstance(data[k], int) or isinstance(data[k], bool) or data[k] < floor):
                errors.append(f"{k} must be a whole number >= {floor}")
        if errors:
            return _rejected(errors)
        settings = _world_settings(conn, campaign_id)
        if (lane == "rival" and state == "active" and (existing is None or existing["state"] != "active"
                                                         or existing["lane"] != "rival")
                and _active_rival_count(conn, campaign_id, exclude=cid) >= settings["active_cap"]):
            return {**_rejected([f"active cap reached ({settings['active_cap']}) - bench an offscreen actor to dormant "
                                 "first (or add this one as dormant)"]),
                    "bench_suggestion": _bench_suggestion(conn, campaign_id, exclude=cid)}
        cols = {}
        for k in ("agenda", "current_move", "face_id", "home_location_id"):
            if k in data:
                cols[k] = data[k]
        cols.update({"lane": lane, "state": state, "tempo": tempo})
        if changing_state:
            if data.get("reason"):
                cols["state_reason"] = data["reason"]
            if state == "retired":
                cols["retired_reason"] = data["reason"]
            if state == "dormant":
                cols["scenarios_dormant"] = 0
        if existing:
            sets = ", ".join(f"{k} = ?" for k in cols)
            conn.execute(f"UPDATE world_actors SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE character_id = ?",
                         (*cols.values(), cid))
        else:
            names = ["character_id", "campaign_id"] + list(cols)
            conn.execute(f"INSERT INTO world_actors ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                         (cid, campaign_id, *cols.values()))
        # Agenda clock (clocks table, scope 'actor'): created with the actor, relabelled when the agenda changes.
        clock = _agenda_clock(conn, campaign_id, cid, data.get("clock_max") or 6)
        if any(k in data for k in ("clock_max", "clock_current", "agenda")):
            _set_clock(conn, clock["clock_id"], current=data.get("clock_current"), mx=data.get("clock_max"),
                       label=(str(data["agenda"]).strip() or None) if "agenda" in data else None)
        if state == "retired":
            _close_clocks(conn, "actor", cid)
        # members / face -> memberships (add-only here; relationship(leave) removes one). A _TagReject
        # raised here aborts the whole call (no commit) - the wrapper turns it into a rejection.
        new_members = data.get("members", data.get("members_json")) or []
        if isinstance(new_members, str):
            new_members = [new_members]
        for m in new_members:
            _add_membership(conn, campaign_id, m if isinstance(m, str) else (m or {}).get("character_id"), cid)
        if data.get("face_id"):
            _add_membership(conn, campaign_id, data["face_id"], cid, "face")
        out = _actor_row(conn, cid)
        if existing and changing_state and state != "active":
            # leaving the active lane closes nothing automatically; pending events stay for the record
            pass
        return out


def db_list_world_actors(campaign_id: str, state: str = None, character_id: str = None):
    """v10: the roster. state filter optional. character_id = one actor in detail (relations, recent
    events, beliefs, open assignments)."""
    with get_conn() as conn:
        q = """SELECT w.character_id FROM world_actors w JOIN characters c ON c.character_id = w.character_id
               WHERE w.campaign_id = ?"""
        args = [campaign_id]
        if state:
            q += " AND w.state = ?"
            args.append(state)
        if character_id:
            q += " AND w.character_id = ?"
            args.append(character_id)
        q += " ORDER BY CASE w.state WHEN 'active' THEN 0 WHEN 'dormant' THEN 1 ELSE 2 END, w.lane, c.name"
        actors = []
        for r in conn.execute(q, args).fetchall():
            a = _actor_row(conn, r["character_id"])
            a["pending_events"] = rows_to_list(conn.execute(
                "SELECT event_id, kind, answer FROM actor_events WHERE character_id = ? AND status = 'pending' "
                "ORDER BY created_at", (a["character_id"],)).fetchall())
            if character_id:
                a["unfound_secrets"] = [{"reveal_id": s.get("reveal_id"), "scope": sc_, "truth": s.get("truth")}
                                        for sc_, _p, s in _unfound_secrets(conn, campaign_id)
                                        if s.get("source_actor_id") == character_id]
                a["relations"] = _relations_for(conn, character_id)
                a["recent_events"] = rows_to_list(conn.execute(
                    """SELECT event_id, kind, answer, likelihood, status, detail_json, created_at FROM actor_events
                       WHERE character_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 10""", (character_id,)).fetchall())
                a["open_assignments"] = rows_to_list(conn.execute(
                    "SELECT * FROM assignments WHERE asset_id = ? AND status = 'open'", (character_id,)).fetchall())
            actors.append(a)
        settings = _world_settings(conn, campaign_id)
        return {"campaign_id": campaign_id, "actors": actors,
                "active_rivals": _active_rival_count(conn, campaign_id), "cap": settings["active_cap"],
                "world_clock_hours": _world_clock(conn, campaign_id)}


def _relations_for(conn, character_id):
    return rows_to_list(conn.execute(
        """SELECT r.from_id, r.to_id, r.stance, r.terms, r.updated_at, cf.name AS from_name, ct.name AS to_name
           FROM actor_relations r LEFT JOIN characters cf ON cf.character_id = r.from_id
           LEFT JOIN characters ct ON ct.character_id = r.to_id
           WHERE r.from_id = ? OR r.to_id = ? ORDER BY r.updated_at DESC""", (character_id, character_id)).fetchall())




# ---- v10 Phase 3: the stir check (offscreen actors moving at scene end) + recording actions ----
_GAP_STEP = {"minutes": None, "hours": -1, "day": 0, "days": 1, "weeks": 2, "months": 2}
_TEMPO_BASE = {"fast": 1, "steady": 0, "slow": -1}


def _gap_bucket(hours):
    h = float(hours or 0)
    if h < 1:
        return "minutes"
    if h < 12:
        return "hours"
    if h < 36:
        return "day"
    if h < 168:
        return "days"
    if h < 720:
        return "weeks"
    return "months"


def _stir_ladder(tempo, gap_hours, quiet_scenes, open_assignments=False):
    """Ladder index for one offscreen actor's stir check (0 = very unlikely ... 4 = very likely; < 0 or
    None = no check). Mirrors tools/world_actor_rate_sim.py - keep them in step."""
    step = _GAP_STEP[_gap_bucket(gap_hours)]
    if step is None:
        return None
    ix = _TEMPO_BASE.get(tempo, 0) + step
    q = quiet_scenes or 0
    ix += 2 if q >= 9 else (1 if q >= 4 else 0)
    if open_assignments:
        ix += 1
    return min(ix, len(ORACLE_LADDER) - 1)


def _loc_chain(conn, location_id):
    chain, seen = [], set()
    while location_id and location_id not in seen:
        seen.add(location_id)
        chain.append(location_id)
        r = conn.execute("SELECT parent_location_id FROM locations WHERE location_id = ?", (location_id,)).fetchone()
        location_id = r and r["parent_location_id"]
    return chain


def _kit_character_ids(items):
    out = set()
    for it in items or []:
        if isinstance(it, dict) and it.get("character_id"):
            out.add(it["character_id"])
    return out


def _scenario_onstage_ids(conn, scenario_id):
    """Characters the scenario's prep put on stage (cast + opposition)."""
    if not scenario_id:
        return set()
    r = conn.execute("SELECT cast_json, opposition_json FROM scenarios WHERE scenario_id = ?", (scenario_id,)).fetchone()
    if not r:
        return set()
    return _kit_character_ids(jl(r["cast_json"], [])) | _kit_character_ids(jl(r["opposition_json"], []))


def _log_actor_event(conn, campaign_id, character_id, kind, answer=None, likelihood=None, scene_id=None,
                     scenario_id=None, status="pending", detail=None):
    eid = new_id("aev")
    conn.execute("""INSERT INTO actor_events (event_id, campaign_id, character_id, kind, answer, likelihood, scene_id,
                    scenario_id, status, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                 (eid, campaign_id, character_id, kind, answer, likelihood, scene_id, scenario_id, status, j(detail or {})))
    return eid


def _event_brief(conn, eid):
    e = dict(conn.execute("""SELECT e.event_id, e.campaign_id, e.character_id, e.kind, e.answer, e.likelihood,
                             e.detail_json, c.name, w.agenda, w.current_move, w.character_id AS actor_id
                             FROM actor_events e LEFT JOIN characters c ON c.character_id = e.character_id
                             LEFT JOIN world_actors w ON w.character_id = e.character_id WHERE e.event_id = ?""",
                          (eid,)).fetchone())
    campaign_id, actor_id = e.pop("campaign_id"), e.pop("actor_id")
    clock = _agenda_clock(conn, campaign_id, actor_id) if actor_id else None
    e["clock_current"], e["clock_max"] = (clock["current"], clock["max"]) if clock else (None, None)
    d = jl(e.pop("detail_json"), {}) or {}
    e.update({k: v for k, v in d.items() if k not in e})
    hint = _check_tables_hint(conn, campaign_id, "actor_offscreen")
    if hint:
        e["check_tables"] = hint
    return e


_YES = ("yes_and", "yes", "yes_but")


def _world_on_resolve_scene(scene_id):
    """Scene end: landed pokes get their reactions first, then offscreen active actors are stir-checked.
    Creates pending actor_events the Showrunner writes up with world_actor(record_action)."""
    with get_conn() as conn:
        sc = conn.execute("""SELECT s.scene_id, s.scenario_id, s.location_id, s.elapsed_hours, ar.campaign_id,
                                    s.scene_type, s.focus_actor_id
                             FROM scenes s JOIN scenarios sn ON sn.scenario_id = s.scenario_id
                             JOIN arcs ar ON ar.arc_id = sn.arc_id WHERE s.scene_id = ?""", (scene_id,)).fetchone()
        if not sc:
            return None
        camp_id = sc["campaign_id"]
        actors = rows_to_list(conn.execute("SELECT * FROM world_actors WHERE campaign_id = ? AND state = 'active'",
                                           (camp_id,)).fetchall())
        landed = rows_to_list(conn.execute(
            """SELECT p.* FROM pokes p JOIN characters c ON c.character_id = p.target_id
               WHERE p.campaign_id = ? AND p.status = 'landed' AND c.entity_type != 'pc'
               ORDER BY p.landed_at, p.created_at""", (camp_id,)).fetchall())
        if not actors and not landed:
            return None
        settings = _world_settings(conn, camp_id)
        present = {r["character_id"] for r in conn.execute("SELECT character_id FROM scene_npcs WHERE scene_id = ?",
                                                             (scene_id,)).fetchall()}
        if sc["scene_type"] == "meanwhile" and sc["focus_actor_id"]:
            present.add(sc["focus_actor_id"])   # the cutaway's focus just acted on screen - no second stir
        onstage = _scenario_onstage_ids(conn, sc["scenario_id"]) | present
        scene_chain = set(_loc_chain(conn, sc["location_id"]))
        gap = sc["elapsed_hours"] or 0
        bucket = _gap_bucket(gap)
        cap = {"rival": settings["actions_per_scene"], "asset": settings["asset_actions_per_scene"]}
        used = {"rival": 0, "asset": 0}
        out = {"actions_due": [], "asset_actions_due": [], "reactions_due": [], "hints_due": [], "stymied": [],
               "gap": bucket}
        acted = set()
        if sc["scene_type"] == "meanwhile" and sc["focus_actor_id"]:
            acted.add(sc["focus_actor_id"])     # its quiet counter stays at 0 (world_actor(record_action) reset it)
        lane_of = {a["character_id"]: a["lane"] for a in actors}

        # 1) reactions to landed pokes (guaranteed; extras slip to the next scene)
        slipped = 0
        for p in landed:
            lane = lane_of.get(p["target_id"], "rival")
            if used[lane] >= cap[lane]:
                slipped += 1
                continue
            used[lane] += 1
            eid = _log_actor_event(conn, camp_id, p["target_id"], "reaction", scene_id=scene_id,
                                   scenario_id=sc["scenario_id"],
                                   detail={"poke_id": p["poke_id"], "poke": p["what"], "channel": p["channel"],
                                           "apparent_source_id": p["apparent_source_id"]})
            conn.execute("UPDATE pokes SET status = 'reacting', reaction_event_id = ? WHERE poke_id = ?", (eid, p["poke_id"]))
            out["reactions_due"].append(_event_brief(conn, eid))
            acted.add(p["target_id"])
        if slipped:
            out["reactions_slipped_to_next_scene"] = slipped

        # 2) stir checks: rivals first (shuffled so cap overflow isn't biased), then assets
        def offscreen(a):
            if a["character_id"] in onstage or (a["face_id"] and a["face_id"] in present):
                return False
            if a["lane"] == "asset" and a["home_location_id"] and a["home_location_id"] in scene_chain:
                return False   # the PC is at home with it - it's on stage
            return True

        rivals = [a for a in actors if a["lane"] == "rival"]
        assets = [a for a in actors if a["lane"] == "asset"]
        random.shuffle(rivals)
        for a in rivals + assets:
            cid = a["character_id"]
            if cid in acted or not offscreen(a):
                continue
            lane = a["lane"]
            key = "asset_actions_due" if lane == "asset" else "actions_due"
            if bucket == "months":
                eid = _log_actor_event(conn, camp_id, cid, "forced", scene_id=scene_id, scenario_id=sc["scenario_id"],
                                       detail={"why": "months passed offscreen"})
                out[key].append(_event_brief(conn, eid))
                acted.add(cid)
                continue
            has_asg = lane == "asset" and conn.execute(
                "SELECT 1 FROM assignments WHERE asset_id = ? AND status = 'open'", (cid,)).fetchone() is not None
            ix = _stir_ladder(a["tempo"], gap, a["scenes_since_action"], open_assignments=has_asg)
            lk = _ladder_index_to_likelihood(ix)
            if lk is None:
                continue
            ans = _oracle_draw(lk)
            if ans in _YES:
                if used[lane] < cap[lane]:
                    used[lane] += 1
                    eid = _log_actor_event(conn, camp_id, cid, "stir", ans, lk, scene_id, sc["scenario_id"])
                    out[key].append(_event_brief(conn, eid))
                    acted.add(cid)
                else:
                    eid = _log_actor_event(conn, camp_id, cid, "hint", ans, lk, scene_id, sc["scenario_id"],
                                           detail={"why": "cap"})
                    out["hints_due"].append(_event_brief(conn, eid))
            elif ans == "no_but":
                eid = _log_actor_event(conn, camp_id, cid, "hint", ans, lk, scene_id, sc["scenario_id"],
                                       detail={"why": "no_but"})
                out["hints_due"].append(_event_brief(conn, eid))
            elif ans == "no_and":
                ag = _agenda_clock(conn, camp_id, cid)
                _set_clock(conn, ag["clock_id"], current=ag["current"] - 1)
                _log_actor_event(conn, camp_id, cid, "stymied", ans, lk, scene_id, sc["scenario_id"], status="done",
                                 detail={"effect": "agenda clock -1"})
                out["stymied"].append({"character_id": cid, "name": _char_name(conn, cid),
                                       "note": "a setback offscreen - agenda clock -1 (no write-up needed)"})
        # quiet counters: everyone active who didn't get an action this scene
        for a in actors:
            if a["character_id"] not in acted:
                conn.execute("UPDATE world_actors SET scenes_since_action = scenes_since_action + 1 WHERE character_id = ?",
                             (a["character_id"],))
        if not any(out[k] for k in ("actions_due", "asset_actions_due", "reactions_due", "hints_due", "stymied")):
            return {"gap": bucket, "note": "no world actor moved this scene"} if actors else None
        out["next_step"] = ("Write up each due item with world_actor(record_action) (event_id): reactions and actions = one "
                            "line of what they did + at least one secret with discovery paths; hints = one line, no "
                            "secret needed. No believable action -> downgrade_to_hint.")
        return out


def _char_name(conn, cid):
    r = conn.execute("SELECT name FROM characters WHERE character_id = ?", (cid,)).fetchone()
    return r and r["name"]


def _active_scenario_for_campaign(conn, campaign_id):
    return conn.execute("""SELECT sc.scenario_id, sc.arc_id FROM scenarios sc JOIN arcs ar ON ar.arc_id = sc.arc_id
                           WHERE ar.campaign_id = ? AND sc.status = 'active' ORDER BY sc.created_at DESC LIMIT 1""",
                        (campaign_id,)).fetchone()


def _append_actor_secrets(conn, campaign_id, character_id, secrets):
    """Append actor-written secrets to the active arc's long-fuse list - ALWAYS the arc, even mid-scenario
    (Morgan, 2026-12-17: a scenario holds ~8-10 secrets it chose; actor secrets wait on the arc and get
    pulled in deliberately - at framing, or mid-scenario via scenario(update_prep) {reveal_id, from_arc}).
    Arc secrets still surface, take clues, and reveal mid-scenario exactly like scenario ones. One written
    while a scenario runs is stamped during_scenario so that scene's secrets_review lists it in full.
    Validates only the new items (never re-validates the whole kit)."""
    norm, errors, warnings = _normalize_secrets(list(secrets), "secrets")
    if errors:
        return None, errors, warnings
    arc = conn.execute("SELECT arc_id FROM arcs WHERE campaign_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
                       (campaign_id,)).fetchone()
    if not arc:
        return None, ["no active arc to hold the secret"], warnings
    sc = _active_scenario_for_campaign(conn, campaign_id)
    target, col, key = "arc", "long_fuse_reveals_json", ("arcs", "arc_id", arc["arc_id"])
    table, idcol, idval = key
    cur = jl(conn.execute(f"SELECT {col} FROM {table} WHERE {idcol} = ?", (idval,)).fetchone()[0], []) or []
    used = {str(x.get("reveal_id")) for x in cur if isinstance(x, dict)}
    clock = _world_clock(conn, campaign_id)
    placed = []
    n = len(cur)
    for s in norm:
        n += 1
        rid = f"a{n}"
        while rid in used:
            n += 1
            rid = f"a{n}"
        used.add(rid)
        s["reveal_id"] = rid
        s["source_actor_id"] = character_id
        s["written_at_clock"] = clock
        if sc:
            s["during_scenario"] = sc["scenario_id"]
        cur.append(s)
        placed.append({"reveal_id": rid, "where": target, "truth": s["truth"]})
    conn.execute(f"UPDATE {table} SET {col} = ? WHERE {idcol} = ?", (j(cur), idval))
    return placed, [], warnings


_NEEDS_SECRET = ("stir", "forced", "reaction", "wake", "catch_up")


def db_record_actor_action(campaign_id: str, character_id: str, summary: str, event_id: str = None,
                           clock_delta: int = 0, current_move: str = None, secrets: list = None,
                           downgrade_to_hint: bool = False):
    """v10: write up what a world actor did offscreen. event_id = the pending item from resolve_scene /
    scenario(resolve) / a poke reaction (omit for an ad-hoc action). Full actions (stir, forced, reaction,
    wake) must write at least one secret ({truth, discovery_paths}) - it goes to the arc's long-fuse list
    (always; scenarios pull it in with from_arc). In the actor's own MEANWHILE scene the action is always
    full (secret required, no downgrade) and is what lets that scene close. downgrade_to_hint = no believable action:
    one line only, counts as a hint."""
    if not str(summary or "").strip():
        return _rejected(["summary is required - one line of what they did"])
    with get_conn() as conn:
        a = conn.execute("SELECT * FROM world_actors WHERE character_id = ? AND campaign_id = ?",
                         (character_id, campaign_id)).fetchone()
        ev = None
        if event_id:
            ev = conn.execute("SELECT * FROM actor_events WHERE event_id = ?", (event_id,)).fetchone()
            if not ev or ev["campaign_id"] != campaign_id:
                return _rejected([f"event {event_id} not found"])
            if ev["character_id"] != character_id:
                return _rejected([f"event {event_id} belongs to {ev['character_id']}, not {character_id}"])
            if ev["status"] != "pending":
                return _rejected([f"event {event_id} is already {ev['status']}"])
        if not a and not ev:
            return _rejected([f"{character_id} isn't a world actor - add it with world_actor(upsert), or pass the "
                              "event_id of its pending reaction"])
        kind = ev["kind"] if ev else "update"
        full = not downgrade_to_hint and kind in _NEEDS_SECRET
        live = _active_scene_for_campaign(conn, campaign_id)
        mw_scene = (live["scene_id"] if live and live["scene_type"] == "meanwhile"
                    and live["focus_actor_id"] == character_id else None)
        if mw_scene:
            if downgrade_to_hint:
                return _rejected(["this is the focus actor's MEANWHILE scene - what it shows is a real action, not a hint"])
            if not secrets:
                return _rejected(["a MEANWHILE action must write at least one secret ({truth, discovery_paths}) - it's "
                                  "the thing the PC will run into later. It goes to the arc's long-fuse list."])
        if full and not secrets:
            return _rejected([f"a {kind} must write at least one secret ({{truth, discovery_paths}}) - an action "
                              "nobody can ever discover is wasted. No believable action? pass downgrade_to_hint=true"])
        placed, errs, warns = [], [], []
        if secrets:
            placed, errs, warns = _append_actor_secrets(conn, campaign_id, character_id, secrets)
            if errs:
                return _rejected(errs, warnings=warns)
        status = "downgraded" if downgrade_to_hint and kind not in ("hint", "wake_hint") else "done"
        if ev:
            d = jl(ev["detail_json"], {}) or {}
            d.update({"summary": summary, "secrets": [p["reveal_id"] for p in placed or []],
                      **({"meanwhile_scene_id": mw_scene} if mw_scene else {})})
            conn.execute("UPDATE actor_events SET status = ?, detail_json = ?, resolved_at = CURRENT_TIMESTAMP WHERE event_id = ?",
                         (status, j(d), event_id))
            if kind == "reaction" and d.get("poke_id"):
                conn.execute("UPDATE pokes SET status = 'done' WHERE poke_id = ?", (d["poke_id"],))
        else:
            event_id = _log_actor_event(conn, campaign_id, character_id, "update", status="done",
                                        detail={"summary": summary, "secrets": [p["reveal_id"] for p in placed or []],
                                                **({"meanwhile_scene_id": mw_scene} if mw_scene else {})})
        out = {"event_id": event_id, "event_status": status, "character_id": character_id, "secrets_placed": placed or [],
               **({"warnings": warns} if warns else {})}
        if a:
            counts_as_action = status == "done" and kind not in ("hint", "wake_hint")
            ag = _set_clock(conn, _agenda_clock(conn, campaign_id, character_id)["clock_id"],
                            current=_agenda_clock(conn, campaign_id, character_id)["current"] + int(clock_delta or 0))
            newclock = ag["current"]
            sets = {}
            if current_move is not None:
                sets["current_move"] = current_move
            if counts_as_action:
                sets.update({"last_action_summary": summary, "last_action_clock": _world_clock(conn, campaign_id),
                             "scenes_since_action": 0, "scenarios_since_action": 0, "acted_this_scenario": 1})
            if sets:
                conn.execute(f"UPDATE world_actors SET {', '.join(k + ' = ?' for k in sets)}, "
                             "updated_at = CURRENT_TIMESTAMP WHERE character_id = ?", (*sets.values(), character_id))
            out["clock_current"], out["clock_max"] = newclock, ag["max"]
            if ag["clock_full"]:
                out["clock_full"] = True
                out["next_step"] = ("agenda clock is full - the agenda lands: write that consequence (a secret, or "
                                    "news to the PC), then give the actor a new current_move and reset its clock")
        return out


def _world_gm_alerts(conn, campaign_id):
    if not campaign_id:
        return []
    out = []
    rows = conn.execute("""SELECT e.kind, c.name FROM actor_events e LEFT JOIN characters c ON c.character_id = e.character_id
                           WHERE e.campaign_id = ? AND e.status = 'pending' ORDER BY e.created_at""", (campaign_id,)).fetchall()
    if rows:
        items = ", ".join(f"{r['name'] or '?'} ({r['kind']})" for r in rows[:8]) + (" ..." if len(rows) > 8 else "")
        out.append(f"World actors: {len(rows)} item(s) waiting for a write-up - {items}. Use world_actor(record_action) "
                   "(world_actor(list) shows the event_ids).")
    settings = _world_settings(conn, campaign_id)
    n = _active_rival_count(conn, campaign_id)
    if n > settings["active_cap"]:
        b = _bench_suggestion(conn, campaign_id)
        out.append(f"World actors: {n} active rivals over the cap of {settings['active_cap']} - bench one to dormant"
                   + (f" (longest quiet: {b['name']})" if b else "") + " with world_actor(upsert).")
    return out


# ---- v10 Phase 4: pokes, PC news, standing deliveries, the surfacing look, clues, relations, assignments ----

def _pc_id(conn, campaign_id):
    r = conn.execute("SELECT character_id FROM characters WHERE campaign_id = ? AND entity_type = 'pc' "
                     "AND status = 'active' ORDER BY created_at LIMIT 1", (campaign_id,)).fetchone()
    return r and r["character_id"]


def _resolve_char_ref(conn, campaign_id, ref):
    """'pc' (any case) -> the campaign's PC id; else the id itself if it exists in this campaign; else a
    unique exact (case-insensitive) name of an active character."""
    if ref is None:
        return None
    if str(ref).strip().lower() == "pc":
        return _pc_id(conn, campaign_id)
    r = conn.execute("SELECT character_id FROM characters WHERE character_id = ? AND campaign_id = ?",
                     (ref, campaign_id)).fetchone()
    if r:
        return r["character_id"]
    by_name = conn.execute("SELECT character_id FROM characters WHERE campaign_id = ? AND status = 'active' AND "
                           "lower(name) = lower(?)", (campaign_id, str(ref).strip())).fetchall()
    return by_name[0]["character_id"] if len(by_name) == 1 else None   # a unique exact name works too


def _active_scene_for_campaign(conn, campaign_id):
    return conn.execute("""SELECT s.* FROM scenes s JOIN scenarios sc ON sc.active_scene_id = s.scene_id
                           JOIN arcs ar ON ar.arc_id = sc.arc_id
                           WHERE ar.campaign_id = ? AND s.status = 'active' LIMIT 1""", (campaign_id,)).fetchone()


def _land_poke(conn, p, clock):
    """Mark one poke landed: beliefs recorded, a dormant actor wakes (catch-up owed). Returns info dict."""
    info = {"poke_id": p["poke_id"], "target_id": p["target_id"]}
    conn.execute("UPDATE pokes SET status = 'landed', landed_at = ? WHERE poke_id = ?", (clock, p["poke_id"]))
    a = conn.execute("SELECT * FROM world_actors WHERE character_id = ?", (p["target_id"],)).fetchone()
    if not a:
        return info
    if p["apparent_source_id"] or p["source_id"]:
        beliefs = jl(a["beliefs_json"], []) or []
        beliefs.append({"poke_id": p["poke_id"], "what": p["what"], "at_clock": clock,
                        "believes_source_id": p["apparent_source_id"] or p["source_id"]})
        conn.execute("UPDATE world_actors SET beliefs_json = ? WHERE character_id = ?", (j(beliefs[-20:]), p["target_id"]))
    if a["state"] == "dormant":
        conn.execute("UPDATE world_actors SET state = 'active', state_reason = ?, scenarios_dormant = 0, "
                     "updated_at = CURRENT_TIMESTAMP WHERE character_id = ?",
                     (f"woken by a poke: {p['what'][:80]}", p["target_id"]))
        _log_actor_event(conn, a["campaign_id"], p["target_id"], "catch_up",
                         detail={"why": "woken by a poke", "poke_id": p["poke_id"],
                                 "dormant_since_action": a["last_action_summary"]})
        info["woke"] = True
    return info


def _land_due_pokes(conn, campaign_id):
    clock = _world_clock(conn, campaign_id)
    due = rows_to_list(conn.execute("SELECT * FROM pokes WHERE campaign_id = ? AND status = 'in_transit' AND lands_at <= ? "
                                    "ORDER BY lands_at, created_at", (campaign_id, clock + 1e-9)).fetchall())
    return [_land_poke(conn, p, clock) for p in due]


def db_send_poke(campaign_id: str, target_id: str, what: str, channel: str, source_id: str = None,
                 apparent_source_id: str = None, delay_hours: float = None, lands_between_hours: list = None,
                 new_target: dict = None):
    """v10: something happens TO a character (actor, plain NPC, or the PC). channel: rumor, message, visitor,
    sighting, evidence, public_news, report, direct. Timing: omit both = lands now; delay_hours = lands
    after that many in-world hours; lands_between_hours [min, max] = the engine picks a hidden moment.
    apparent_source_id = who the target will BELIEVE did it (framing). target_id None + new_target
    {name, entity_type, concept, agenda} = the target has no record yet: create it (sketch) as
    an active world actor. A target present in the current scene = play the reaction now (nothing queued)."""
    ch = str(channel or "").strip().lower().replace(" ", "_")
    errors = []
    if ch not in POKE_CHANNELS:
        errors.append(f"channel must be one of {', '.join(POKE_CHANNELS)} (got {channel!r})")
    if not str(what or "").strip():
        errors.append("what is required - one line of what happened to them")
    if delay_hours is not None and lands_between_hours is not None:
        errors.append("give delay_hours OR lands_between_hours, not both")
    window = None
    if lands_between_hours is not None:
        try:
            window = [float(lands_between_hours[0]), float(lands_between_hours[1])]
            if window[0] < 0 or window[1] < window[0]:
                raise ValueError
        except (TypeError, ValueError, IndexError):
            errors.append("lands_between_hours must be [min, max] hours with 0 <= min <= max")
    if delay_hours is not None:
        try:
            delay_hours = float(delay_hours)
            if delay_hours < 0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("delay_hours must be a number >= 0")
    precreated = None
    if target_id is None and new_target:
        nt = dict(new_target)
        if not str(nt.get("name") or "").strip() or not str(nt.get("agenda") or "").strip():
            errors.append("new_target needs at least name and agenda")
        if nt.get("tempo") and nt["tempo"] not in ACTOR_TEMPOS:
            errors.append(f"new_target tempo must be one of {ACTOR_TEMPOS}")
    if errors:
        return _rejected(errors)
    if target_id is None and new_target:
        made = db_upsert_character({"campaign_id": campaign_id, "name": new_target["name"],
                                    "entity_type": new_target.get("entity_type") or "organization",
                                    "hydration_status": "sketch",
                                    **({"concept": new_target["concept"]} if str(new_target.get("concept") or "").strip()
                                       else {}),
                                    # v11: same seeding rule as character(upsert) (required once a PC exists)
                                    **({"disposition_to_pc": new_target["disposition_to_pc"]}
                                       if "disposition_to_pc" in new_target else {})},
                                   require_disposition=True)
        if made.get("error") or made.get("rejected"):
            return _rejected([made.get("error") or "; ".join(made.get("errors") or ["character create failed"])],
                             hint=made.get("hint"))
        precreated = made["character_id"]
    with get_conn() as conn:
        created = False
        if precreated:
            conn.execute("""INSERT INTO world_actors (character_id, campaign_id, lane, state, agenda, tempo, state_reason,
                            home_location_id) VALUES (?, ?, 'rival', 'active', ?, ?, 'created by a poke', ?)""",
                         (precreated, campaign_id, new_target["agenda"], new_target.get("tempo") or "steady",
                          new_target.get("home_location_id")))
            _agenda_clock(conn, campaign_id, precreated)
            target, created = precreated, True
        else:
            target = _resolve_char_ref(conn, campaign_id, target_id)
        if not target:
            return _rejected([f"target {target_id!r} not found in this campaign (use 'pc' for the player character, "
                              "or target_id=null + new_target to create one)"])
        src = _resolve_char_ref(conn, campaign_id, source_id) if source_id else None
        app = _resolve_char_ref(conn, campaign_id, apparent_source_id) if apparent_source_id else None
        clock = _world_clock(conn, campaign_id)
        if window:
            lands_at = clock + random.uniform(window[0], window[1])
        else:
            lands_at = clock + (delay_hours or 0)
        pid = new_id("poke")
        conn.execute("""INSERT INTO pokes (poke_id, campaign_id, target_id, source_id, apparent_source_id, what, channel,
                        lands_at, lands_window_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                     (pid, campaign_id, target, src, app, str(what).strip(), ch, lands_at, j(window) if window else None))
        out = {"poke_id": pid, "target_id": target, "target_name": _char_name(conn, target), "channel": ch,
               **({"created_target": True} if created else {})}
        is_pc = conn.execute("SELECT entity_type FROM characters WHERE character_id = ?", (target,)).fetchone()["entity_type"] == "pc"
        scene = _active_scene_for_campaign(conn, campaign_id)
        on_stage = (not is_pc and scene is not None and lands_at <= clock and conn.execute(
            "SELECT 1 FROM scene_npcs WHERE scene_id = ? AND character_id = ?", (scene["scene_id"], target)).fetchone())
        if on_stage:
            conn.execute("UPDATE pokes SET status = 'done', landed_at = ? WHERE poke_id = ?", (clock, pid))
            out.update({"status": "done", "on_stage": True,
                        "note": "the target is in this scene - play its reaction now; nothing is queued"})
        elif lands_at <= clock:
            p = dict(conn.execute("SELECT * FROM pokes WHERE poke_id = ?", (pid,)).fetchone())
            info = _land_poke(conn, p, clock)
            out["status"] = "landed"
            if info.get("woke"):
                out["woke"] = True
            out["note"] = ("news for the PC - it surfaces when a fitting scene is framed" if is_pc else
                           "landed - the target reacts at the next scene end (guaranteed)")
        else:
            out["status"] = "in_transit"
            if window:
                out["lands_between_hours"] = [window[0], window[1]]
            else:
                out["lands_in_hours"] = delay_hours
        return out


def _pc_news(conn, campaign_id, incoming):
    """Landed pokes to the PC whose channel fits this scene -> delivered."""
    pc = _pc_id(conn, campaign_id)
    if not pc:
        return []
    rows = rows_to_list(conn.execute("SELECT * FROM pokes WHERE campaign_id = ? AND target_id = ? AND status = 'landed' "
                                     "ORDER BY landed_at, created_at", (campaign_id, pc)).fetchall())
    out = []
    for p in rows:
        if p["channel"] in _INCOMING_ONLY and not incoming:
            continue
        conn.execute("UPDATE pokes SET status = 'delivered' WHERE poke_id = ?", (p["poke_id"],))
        out.append({"poke_id": p["poke_id"], "what": p["what"], "channel": p["channel"],
                    "source_id": p["source_id"], "source_name": _char_name(conn, p["source_id"]) if p["source_id"] else None,
                    "apparent_source_id": p["apparent_source_id"],
                    **({"standing_delivery": True} if p["delivery_id"] else {})})
    return out


def _run_standing_deliveries(conn, campaign_id):
    clock = _world_clock(conn, campaign_id)
    pc = _pc_id(conn, campaign_id)
    if not pc:
        return
    for d in rows_to_list(conn.execute("SELECT * FROM standing_deliveries WHERE campaign_id = ? AND active = 1 "
                                       "AND next_lands_at <= ?", (campaign_id, clock + 1e-9)).fetchall()):
        nxt = d["next_lands_at"]
        while nxt <= clock + 1e-9:
            nxt += d["every_hours"]
        opened = rows_to_list(conn.execute("SELECT task, member_id, status, result FROM assignments WHERE asset_id = ? "
                                           "AND (status = 'open' OR created_at >= datetime('now', '-30 days'))",
                                           (d["asset_id"],)).fetchall())
        asg = "; ".join(f"{a['task']} ({a['status']}{': ' + a['result'] if a.get('result') else ''})" for a in opened[:5])
        what = (f"Report from {_char_name(conn, d['asset_id'])}" + (f" - {d['note']}" if d.get("note") else "")
                + (f". Assignments: {asg}" if asg else ". Routine - nothing new (or write what they'd mention)."))
        conn.execute("""INSERT INTO pokes (poke_id, campaign_id, target_id, source_id, what, channel, lands_at, status,
                        landed_at, delivery_id) VALUES (?, ?, ?, ?, ?, ?, ?, 'landed', ?, ?)""",
                     (new_id("poke"), campaign_id, pc, d["asset_id"], what, d["channel"], d["next_lands_at"], clock,
                      d["delivery_id"]))
        conn.execute("UPDATE standing_deliveries SET next_lands_at = ? WHERE delivery_id = ?", (nxt, d["delivery_id"]))


def db_set_standing_delivery(campaign_id: str, asset_id: str, every_hours: float, channel: str = "report",
                             note: str = None, active: bool = True):
    """v10: a PC asset reports in on a schedule (every_hours of in-world time). It lands as news to the PC
    bundling the asset's assignments, or a routine report if nothing's new. One schedule per asset."""
    with get_conn() as conn:
        a = conn.execute("SELECT lane FROM world_actors WHERE character_id = ? AND campaign_id = ?",
                         (asset_id, campaign_id)).fetchone()
        if not a or a["lane"] != "asset":
            return _rejected([f"{asset_id} isn't a PC asset - standing deliveries are for organizations the PC owns/runs"])
        try:
            every = float(every_hours)
            if every <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return _rejected(["every_hours must be a positive number of in-world hours"])
        ch = str(channel or "report").strip().lower()
        if ch not in POKE_CHANNELS:
            return _rejected([f"channel must be one of {', '.join(POKE_CHANNELS)}"])
        clock = _world_clock(conn, campaign_id)
        ex = conn.execute("SELECT delivery_id FROM standing_deliveries WHERE asset_id = ?", (asset_id,)).fetchone()
        did = ex["delivery_id"] if ex else new_id("dlv")
        if ex:
            conn.execute("UPDATE standing_deliveries SET every_hours = ?, next_lands_at = ?, channel = ?, note = ?, active = ? "
                         "WHERE delivery_id = ?", (every, clock + every, ch, note, 1 if active else 0, did))
        else:
            conn.execute("INSERT INTO standing_deliveries (delivery_id, campaign_id, asset_id, every_hours, next_lands_at, "
                         "channel, note, active) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (did, campaign_id, asset_id, every, clock + every, ch, note, 1 if active else 0))
        return {"delivery_id": did, "asset_id": asset_id, "every_hours": every, "next_lands_in_hours": every,
                "channel": ch, "active": bool(active)}


def _scene_ctx(conn, scene):
    loc = scene["location_id"]
    present = {r["character_id"] for r in conn.execute("SELECT character_id FROM scene_npcs WHERE scene_id = ?",
                                                        (scene["scene_id"],)).fetchall()}
    parent = conn.execute("SELECT parent_location_id FROM locations WHERE location_id = ?", (loc,)).fetchone()
    return {"loc": loc, "parent": parent and parent["parent_location_id"], "present": present,
            "incoming": bool(scene["incoming"])}


def _path_strength(conn, path, ctx):
    """'strong' / 'loose' / None for one structured discovery path against the current scene."""
    if not isinstance(path, dict):
        return None
    kind, src = path.get("kind"), path.get("source_id")
    if kind in ("message", "public_news"):
        if not ctx["incoming"]:
            return None
        return "strong" if kind == "message" else "loose"
    if kind == "rumor":
        if not ctx["present"]:
            return None
        return "strong" if src and src in ctx["present"] else "loose"
    if kind == "visitor":
        return "strong" if src in ctx["present"] else None
    if kind in ("sighting", "evidence"):
        if src in ctx["present"]:
            return "strong"
        if src == ctx["loc"]:
            return "strong"
        sp = conn.execute("SELECT parent_location_id FROM locations WHERE location_id = ?", (src,)).fetchone()
        sp = sp and sp["parent_location_id"]
        if src and (sp == ctx["loc"] or ctx["parent"] == src or (sp and sp == ctx["parent"])):
            return "loose"
    return None


def _unfound_secrets(conn, campaign_id):
    """(scope, parent_id, secret) for every unrevealed secret in the active scenario + active arc long-fuse list."""
    out = []
    sc = _active_scenario_for_campaign(conn, campaign_id)
    if sc:
        for s in jl(conn.execute("SELECT reveals_json FROM scenarios WHERE scenario_id = ?", (sc["scenario_id"],)).fetchone()[0], []) or []:
            if isinstance(s, dict) and not _is_revealed(s):
                out.append(("scenario", sc["scenario_id"], s))
    arc = conn.execute("SELECT arc_id, long_fuse_reveals_json FROM arcs WHERE campaign_id = ? AND status = 'active' "
                       "ORDER BY created_at DESC LIMIT 1", (campaign_id,)).fetchone()
    if arc:
        for s in jl(arc["long_fuse_reveals_json"], []) or []:
            if isinstance(s, dict) and not _is_revealed(s):
                out.append(("arc", arc["arc_id"], s))
    return out


def _secret_matches(conn, campaign_id, scene):
    ctx = _scene_ctx(conn, scene)
    found = []
    for scope, parent, s in _unfound_secrets(conn, campaign_id):
        best, via = None, None
        for p in s.get("discovery_paths") or []:
            st = _path_strength(conn, p, ctx)
            if st == "strong" or (st == "loose" and best is None):
                best, via = st, p
            if best == "strong":
                break
        if best:
            found.append({"scope": scope, "parent_id": parent, "reveal_id": s.get("reveal_id"), "truth": s.get("truth"),
                          "strength": best, "channel": via.get("kind"), "path_note": via.get("note"),
                          "source_actor_id": s.get("source_actor_id")})
    return found


def _within_reach(conn, campaign_id, scene):
    m = _secret_matches(conn, campaign_id, scene)
    m.sort(key=lambda x: x["strength"] != "strong")
    return [{"reveal_id": x["reveal_id"], "scope": x["scope"], "truth": x["truth"], "channel": x["channel"],
             "strength": x["strength"]} for x in m[:3]]


def _world_on_frame_scene(scene_id):
    """After a scene is framed: land due pokes, run standing deliveries, deliver PC news that fits this
    scene, and run the surfacing look over unfound secrets (cap from settings)."""
    with get_conn() as conn:
        scene = conn.execute("""SELECT s.*, ar.campaign_id FROM scenes s JOIN scenarios sc ON sc.scenario_id = s.scenario_id
                                JOIN arcs ar ON ar.arc_id = sc.arc_id WHERE s.scene_id = ?""", (scene_id,)).fetchone()
        if not scene:
            return {}
        camp_id = scene["campaign_id"]
        out = {}
        landed = _land_due_pokes(conn, camp_id)
        woke = [x["target_id"] for x in landed if x.get("woke")]
        if woke:
            out["woke"] = [{"character_id": c, "name": _char_name(conn, c)} for c in woke]
        react = []
        for r in conn.execute("""SELECT w.character_id, w.last_action_summary FROM world_actors w
                                 JOIN scene_npcs n ON n.character_id = w.character_id
                                 WHERE n.scene_id = ? AND w.state = 'dormant'""", (scene_id,)).fetchall():
            conn.execute("UPDATE world_actors SET state = 'active', state_reason = 'walked on stage', scenarios_dormant = 0 "
                         "WHERE character_id = ?", (r["character_id"],))
            eid = _log_actor_event(conn, camp_id, r["character_id"], "catch_up", scene_id=scene_id,
                                   scenario_id=scene["scenario_id"],
                                   detail={"why": "on stage while dormant - catch up what it's been doing",
                                           "last_known": r["last_action_summary"]})
            react.append({"character_id": r["character_id"], "name": _char_name(conn, r["character_id"]), "event_id": eid})
        if react:
            out["reactivated"] = react
        _run_standing_deliveries(conn, camp_id)
        news = None if scene["scene_type"] == "meanwhile" else _pc_news(conn, camp_id, bool(scene["incoming"]))
        if news:
            out["news_arrived"] = news
        cap = _world_settings(conn, camp_id)["surfacing_cap"]
        surf = []
        matches = _secret_matches(conn, camp_id, scene)
        random.shuffle(matches)
        matches.sort(key=lambda x: x["strength"] != "strong")
        for m in matches:
            if len(surf) >= cap:
                break
            lk = "likely" if m["strength"] == "strong" else "unlikely"
            ans = _oracle_draw(lk)
            if ans in _YES or ans == "no_but":
                surf.append({**m, "likelihood": lk, "answer": ans,
                             "use": "bring it into this scene" if ans in _YES else "a partial clue only - reveal(clue) it"})
        if surf:
            out["surfacing"] = surf
        pending_n = conn.execute("SELECT COUNT(*) AS n FROM pokes WHERE campaign_id = ? AND status = 'landed' AND target_id != ?",
                                 (camp_id, _pc_id(conn, camp_id) or "")).fetchone()["n"]
        if pending_n:
            out["reactions_pending"] = pending_n
        return out


def _find_secret(conn, campaign_id, reveal_id):
    for scope, parent, s in _unfound_secrets(conn, campaign_id):
        if str(s.get("reveal_id")) == str(reveal_id):
            return scope, parent
    return None, None


def db_log_clue(campaign_id: str, reveal_id: str, clue: str):
    """v10: the PC caught a piece of an unfound secret (a partial clue). Logged against the secret
    (clues_found); you decide when the pieces add up to the truth (then reveal(trigger))."""
    if not str(clue or "").strip():
        return _rejected(["clue is required - what the PC caught"])
    with get_conn() as conn:
        scope, parent = _find_secret(conn, campaign_id, reveal_id)
        if not scope:
            return _rejected([f"no unfound secret {reveal_id!r} in the active scenario or arc"])
        table, col, idcol = (("scenarios", "reveals_json", "scenario_id") if scope == "scenario"
                             else ("arcs", "long_fuse_reveals_json", "arc_id"))
        items = jl(conn.execute(f"SELECT {col} FROM {table} WHERE {idcol} = ?", (parent,)).fetchone()[0], []) or []
        for s in items:
            if isinstance(s, dict) and str(s.get("reveal_id")) == str(reveal_id):
                s.setdefault("clues_found", []).append({"clue": clue.strip(), "at_clock": _world_clock(conn, campaign_id)})
                conn.execute(f"UPDATE {table} SET {col} = ? WHERE {idcol} = ?", (j(items), parent))
                return {"reveal_id": reveal_id, "scope": scope, "truth": s.get("truth"),
                        "clues_found": len(s["clues_found"]), "clues": s["clues_found"]}
    return _rejected([f"secret {reveal_id!r} vanished mid-update"])


def _norm_stance(st):
    s = str(st or "").strip().lower().replace("-", " ").replace(" ", "_")
    return s if s in ACTOR_STANCES else None


def db_set_actor_relation(campaign_id: str, from_id: str, to_id: str, stance: str, terms: str = None,
                          cause: str = None, mutual: bool = False):
    """v10: how one actor (or the PC - 'pc') stands toward another: allied, trading, neutral, wary, rival,
    hostile, at_war, truce, secret_ally, part_of (from is part of to - a branch, clan, house, outfit),
    vassal, patron. terms = one line of the specifics; cause logged in history. mutual = set the reverse
    too. Returns ripple: the other actors tied to either side - the ones who'd care (poke them if they'd hear)."""
    st = _norm_stance(stance)
    if not st:
        return _rejected([f"stance must be one of {', '.join(ACTOR_STANCES)} (got {stance!r})"])
    if st == "part_of" and mutual:
        return _rejected(["part_of is one-way (the branch is part of the parent) - mutual isn't allowed"])
    with get_conn() as conn:
        a = _resolve_char_ref(conn, campaign_id, from_id)
        b = _resolve_char_ref(conn, campaign_id, to_id)
        if not a or not b or a == b:
            return _rejected([f"need two different characters in this campaign (got {from_id!r}, {to_id!r})"])
        clock = _world_clock(conn, campaign_id)
        stance_tags = []
        for x, y in ([(a, b), (b, a)] if mutual else [(a, b)]):
            ex = conn.execute("SELECT * FROM actor_relations WHERE from_id = ? AND to_id = ?", (x, y)).fetchone()
            hist = (jl(ex["history_json"], []) if ex else []) or []
            hist.append({"stance": st, "terms": terms, "cause": cause, "at_clock": clock})
            if ex:
                rel_id, tag_id, old_st = ex["relation_id"], ex["current_tag_id"], ex["stance"]
                conn.execute("UPDATE actor_relations SET stance = ?, terms = ?, history_json = ?, updated_at = CURRENT_TIMESTAMP "
                             "WHERE relation_id = ?", (st, terms, j(hist), rel_id))
            else:
                rel_id, tag_id, old_st = new_id("rel"), None, None
                conn.execute("INSERT INTO actor_relations (relation_id, campaign_id, from_id, to_id, stance, terms, history_json) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?)", (rel_id, campaign_id, x, y, st, terms, j(hist)))
            # v11 option A: the stance is a hidden derived tag on the from side; a change swaps it + review list
            fmt = STANCE_TAG_PHRASES.get(st)
            if old_st != st or (fmt and not tag_id):
                tag_id = _swap_derived_tag(conn, campaign_id, x, tag_id, fmt and fmt.format(t=_char_name(conn, y)),
                                           "stance")
                conn.execute("UPDATE actor_relations SET current_tag_id = ? WHERE relation_id = ?", (tag_id, rel_id))
            entry = {"character_id": x, "toward_id": y, "tag": fmt and fmt.format(t=_char_name(conn, y))}
            if old_st is not None and old_st != st:
                entry["stance_changed"] = {"from": old_st, "to": st}
                review = _tags_for_review(conn, x)
                if review:
                    entry["tags_for_review"] = review
            stance_tags.append(entry)
        ripple = []
        for r in conn.execute("""SELECT r.from_id, r.to_id, r.stance FROM actor_relations r
                                 WHERE r.campaign_id = ? AND (r.from_id IN (?, ?) OR r.to_id IN (?, ?))""",
                              (campaign_id, a, b, a, b)).fetchall():
            other = r["to_id"] if r["from_id"] in (a, b) else r["from_id"]
            if other in (a, b):
                continue
            w = conn.execute("SELECT state FROM world_actors WHERE character_id = ?", (other,)).fetchone()
            if w and w["state"] == "retired":
                continue
            ripple.append({"character_id": other, "name": _char_name(conn, other), "state": w and w["state"],
                           "tie": f"{_char_name(conn, r['from_id'])} -> {_char_name(conn, r['to_id'])}: {r['stance']}"})
        steps = ([_REVIEW_STEP] if any(e.get("tags_for_review") for e in stance_tags) else []) + (
            ["ripple lists who's tied to either side - world_actor(poke) the ones who'd hear (usually a rumor with a delay)"]
            if ripple else [])
        return {"from_id": a, "to_id": b, "stance": st, "terms": terms, "mutual": bool(mutual), "ripple": ripple,
                "stance_tags": stance_tags, **({"next_step": "; then ".join(steps)} if steps else {})}


def db_upsert_assignment(campaign_id: str, asset_id: str, task: str, member_id: str = None,
                         assignment_id: str = None, status: str = "open", result: str = None):
    """v10: an open task the PC gave one of their assets (optionally a specific member). Open assignments
    make the asset more likely to act; results come back as pokes/reports. Pass assignment_id to update
    (status open|done|dropped, result)."""
    if status not in ("open", "done", "dropped"):
        return _rejected(["status must be open, done, or dropped"])
    with get_conn() as conn:
        a = conn.execute("SELECT lane FROM world_actors WHERE character_id = ? AND campaign_id = ?",
                         (asset_id, campaign_id)).fetchone()
        if not a or a["lane"] != "asset":
            return _rejected([f"{asset_id} isn't a PC asset - assignments are tasks the PC gives organizations they run"])
        if assignment_id:
            ex = conn.execute("SELECT * FROM assignments WHERE assignment_id = ? AND asset_id = ?", (assignment_id, asset_id)).fetchone()
            if not ex:
                return _rejected([f"assignment {assignment_id} not found on {asset_id}"])
            conn.execute("UPDATE assignments SET task = ?, member_id = ?, status = ?, result = ? WHERE assignment_id = ?",
                         (task or ex["task"], member_id if member_id is not None else ex["member_id"], status,
                          result if result is not None else ex["result"], assignment_id))
        else:
            if not str(task or "").strip():
                return _rejected(["task is required"])
            assignment_id = new_id("asg")
            conn.execute("INSERT INTO assignments (assignment_id, campaign_id, asset_id, member_id, task, status, since_clock, result) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (assignment_id, campaign_id, asset_id, member_id, task, status,
                                                              _world_clock(conn, campaign_id), result))
        return dict(conn.execute("SELECT * FROM assignments WHERE assignment_id = ?", (assignment_id,)).fetchone())


# ---- v10 Phase 5: scenario end (updates, dispositions, quiet floor, wakes, vacuums, newcomers) + prep look ----
NPC_DISPOSITIONS = ("promote", "fold_in", "stay", "gone")
_UPDATE_STATES = ("active", "dormant", "retired")


def _scenario_onstage_actors(conn, scenario_id):
    """Roster actors (not retired) that were on stage this scenario: in prep cast/opposition, present in
    any of its scenes, or represented by a face who was."""
    camp = _scenario_campaign(conn, scenario_id)
    prep_ids = _scenario_onstage_ids(conn, scenario_id)
    seen = {r["character_id"] for r in conn.execute(
        "SELECT DISTINCT n.character_id FROM scene_npcs n JOIN scenes s ON s.scene_id = n.scene_id WHERE s.scenario_id = ?",
        (scenario_id,)).fetchall()}
    out = []
    for a in conn.execute("SELECT character_id, face_id FROM world_actors WHERE campaign_id = ? AND state != 'retired'",
                          (camp,)).fetchall():
        if a["character_id"] in prep_ids or a["character_id"] in seen or (a["face_id"] and a["face_id"] in seen):
            out.append(a["character_id"])
    return out


def _plain_prep_npcs(conn, scenario_id):
    """Prep cast/opposition characters that are neither roster actors nor an actor's members."""
    camp = _scenario_campaign(conn, scenario_id)
    prep_ids = _scenario_onstage_ids(conn, scenario_id)
    actors = {r[0] for r in conn.execute("SELECT character_id FROM world_actors WHERE campaign_id = ?", (camp,))}
    members = {r[0] for r in conn.execute("SELECT m.member_id FROM memberships m JOIN world_actors w ON "
                                          "w.character_id = m.faction_id WHERE w.campaign_id = ? AND m.status = 'active'",
                                          (camp,))}
    return [c for c in prep_ids if c not in actors and c not in members
            and conn.execute("SELECT 1 FROM characters WHERE character_id = ? AND entity_type != 'pc'", (c,)).fetchone()]


def _validate_world_close(conn, scenario_id, actor_updates, npc_dispositions):
    errors = []
    ups = _coerce_json(actor_updates) or []
    disp = _coerce_json(npc_dispositions) or []
    if not isinstance(ups, list) or not isinstance(disp, list):
        return ["actor_updates and npc_dispositions must be lists"]
    camp = _scenario_campaign(conn, scenario_id)
    if not conn.execute("SELECT 1 FROM world_actors WHERE campaign_id = ? LIMIT 1", (camp,)).fetchone():
        return []   # campaign hasn't adopted world actors yet (no roster) - nothing to require
    by_up = {}
    for i, u in enumerate(ups):
        if not isinstance(u, dict) or not u.get("character_id") or not str(u.get("update") or "").strip():
            errors.append(f"actor_updates[{i}] needs character_id and update (one line: where it stands now)")
            continue
        a = conn.execute("SELECT state FROM world_actors WHERE character_id = ? AND campaign_id = ?",
                         (u["character_id"], camp)).fetchone()
        if not a:
            errors.append(f"actor_updates[{i}]: {u['character_id']} isn't a world actor (plain NPCs go in npc_dispositions)")
        if u.get("state") is not None and u["state"] not in _UPDATE_STATES:
            errors.append(f"actor_updates[{i}].state must be one of {', '.join(_UPDATE_STATES)}")
        if u.get("state") in ("retired", "dormant") and not str(u.get("reason") or "").strip():
            errors.append(f"actor_updates[{i}]: reason required to make it {u['state']}")
        if u.get("state") == "retired" and a and a["state"] != "retired":
            errors.append(f"actor_updates[{i}]: retiring {_char_name(conn, u['character_id'])} needs the player's "
                          "sign-off - give it state active/dormant here, change(propose, kind=actor_retire) now, and "
                          "change(commit) on a later turn")
        by_up[u["character_id"]] = u
    for cid in _scenario_onstage_actors(conn, scenario_id):
        if cid not in by_up:
            errors.append(f"actor_updates missing on-stage actor {_char_name(conn, cid)} ({cid}) - one line on where "
                          "it stands after this scenario")
    by_disp = {}
    for i, d in enumerate(disp):
        if not isinstance(d, dict) or not d.get("character_id") or d.get("disposition") not in NPC_DISPOSITIONS:
            errors.append(f"npc_dispositions[{i}] needs character_id and disposition one of {', '.join(NPC_DISPOSITIONS)}")
            continue
        if d["disposition"] == "promote" and not str(d.get("agenda") or "").strip():
            errors.append(f"npc_dispositions[{i}]: promote needs an agenda (what it wants, in one line)")
        if d.get("tempo") and d["tempo"] not in ACTOR_TEMPOS:
            errors.append(f"npc_dispositions[{i}].tempo must be one of {', '.join(ACTOR_TEMPOS)}")
        if d["disposition"] == "fold_in":
            into = conn.execute("SELECT w.state, c.entity_type FROM world_actors w JOIN characters c ON c.character_id = "
                                "w.character_id WHERE w.character_id = ? AND w.campaign_id = ?",
                                (d.get("into"), camp)).fetchone()
            if not into or into["state"] == "retired":
                errors.append(f"npc_dispositions[{i}]: fold_in needs into = a (non-retired) world actor it joins")
            elif into["entity_type"] not in FACTION_TYPES:
                errors.append(f"npc_dispositions[{i}]: fold_in joins a faction or organization actor (members) - "
                              f"{d.get('into')} is a {into['entity_type']}")
        if d["disposition"] == "gone" and conn.execute(
                "SELECT 1 FROM world_actors WHERE character_id = ? AND campaign_id = ? AND state != 'retired'",
                (d["character_id"], camp)).fetchone():
            errors.append(f"npc_dispositions[{i}]: {_char_name(conn, d['character_id'])} is a roster actor - it goes "
                          "in actor_updates, and retiring it needs change(propose, kind=actor_retire) + a later commit")
        by_disp[d["character_id"]] = d
    for cid in _plain_prep_npcs(conn, scenario_id):
        if cid not in by_disp:
            errors.append(f"npc_dispositions missing {_char_name(conn, cid)} ({cid}) - promote / fold_in / stay / gone")
    return errors


def _open_vacuum(conn, campaign_id, left_by_id, ground, notes=None):
    vid = new_id("vac")
    conn.execute("INSERT INTO vacuums (vacuum_id, campaign_id, left_by_id, ground, notes) VALUES (?, ?, ?, ?, ?)",
                 (vid, campaign_id, left_by_id, ground, notes))
    return {"vacuum_id": vid, "left_by_id": left_by_id, "left_by": _char_name(conn, left_by_id), "ground": ground}


def db_open_vacuum(campaign_id: str, left_by_id: str, what_ground: str, notes: str = None):
    """v10: mark ground an actor left empty (its turf, trade, seat). Checked for a successor at every scenario end."""
    if not str(what_ground or "").strip():
        return _rejected(["what_ground is required"])
    with get_conn() as conn:
        return _open_vacuum(conn, campaign_id, left_by_id, what_ground.strip(), notes)


def _pick_table(conn, campaign_id, category):
    row = conn.execute("SELECT table_json FROM oracle_tables WHERE campaign_id = ? AND category = ? "
                       "AND COALESCE(is_active, 1) = 1 ORDER BY created_at DESC LIMIT 1", (campaign_id, category)).fetchone()
    table = jl(row["table_json"], []) if row else []
    if not table:
        return None
    if isinstance(table[0], dict):
        pick = random.choices(table, weights=[e.get("weight", 1) for e in table], k=1)[0]
        return pick.get("value", pick.get("result"))
    return random.choice(table)


def _world_on_resolve_scenario(scenario_id, campaign_id, actor_updates, npc_dispositions, arc_boundary=False):
    if not campaign_id:
        return None
    ups = _coerce_json(actor_updates) or []
    disp = _coerce_json(npc_dispositions) or []
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM world_actors WHERE campaign_id = ? LIMIT 1", (campaign_id,)).fetchone() and not disp:
            return None
        settings = _world_settings(conn, campaign_id)
        clock = _world_clock(conn, campaign_id)
        out = {"updates_applied": 0, "vacuums_opened": [], "promoted": [], "folded_in": [], "forced": [], "wakes": [],
               "wake_hints": [], "successions": []}
        # a) on-stage updates
        for u in ups:
            a = conn.execute("SELECT * FROM world_actors WHERE character_id = ?", (u["character_id"],)).fetchone()
            if not a:
                continue
            ag = _agenda_clock(conn, campaign_id, u["character_id"])
            _set_clock(conn, ag["clock_id"], current=ag["current"] + int(u.get("clock_delta") or 0))
            sets = {"last_action_summary": u["update"], "last_action_clock": clock, "acted_this_scenario": 1,
                    "scenarios_since_action": 0, "scenes_since_action": 0}
            if u.get("current_move") is not None:
                sets["current_move"] = u["current_move"]
            st = u.get("state")
            if st and st != a["state"]:
                sets["state"] = st
                sets["state_reason"] = u.get("reason")
                if st == "retired":
                    sets["retired_reason"] = u.get("reason")
                    _close_clocks(conn, "actor", u["character_id"])
                if st == "dormant":
                    sets["scenarios_dormant"] = 0
            conn.execute(f"UPDATE world_actors SET {', '.join(k + ' = ?' for k in sets)}, updated_at = CURRENT_TIMESTAMP "
                         "WHERE character_id = ?", (*sets.values(), u["character_id"]))
            _log_actor_event(conn, campaign_id, u["character_id"], "update", scenario_id=scenario_id, status="done",
                             detail={"summary": u["update"], "scenario_end": True, **({"state": st} if st else {})})
            if u.get("vacuum"):
                out["vacuums_opened"].append(_open_vacuum(conn, campaign_id, u["character_id"], u["vacuum"]))
            out["updates_applied"] += 1
        # b) plain NPC dispositions
        for d in disp:
            cid, kind = d["character_id"], d["disposition"]
            if kind == "promote":
                full = _active_rival_count(conn, campaign_id) >= settings["active_cap"]
                lane = d.get("lane") if d.get("lane") in ACTOR_LANES else "rival"
                state = "active" if (lane == "asset" or not full) else "dormant"
                conn.execute("""INSERT OR REPLACE INTO world_actors (character_id, campaign_id, lane, state, agenda, tempo,
                                state_reason, home_location_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                             (cid, campaign_id, lane, state, d["agenda"], d.get("tempo") or "steady",
                              "promoted at scenario end", d.get("home_location_id")))
                _agenda_clock(conn, campaign_id, cid)
                if state == "active":
                    _log_actor_event(conn, campaign_id, cid, "catch_up", scenario_id=scenario_id,
                                     detail={"why": "promoted to the roster - its first move writes its first secret"})
                out["promoted"].append({"character_id": cid, "name": _char_name(conn, cid), "state": state})
            elif kind == "fold_in":
                try:
                    _add_membership(conn, campaign_id, cid, d["into"])
                except _TagReject as e:   # validated above; a loop is the only way here - report, don't abort
                    out.setdefault("warnings", []).extend(e.errors)
                    continue
                out["folded_in"].append({"character_id": cid, "into": d["into"]})
            elif kind == "gone" and d.get("vacuum"):
                out["vacuums_opened"].append(_open_vacuum(conn, campaign_id, cid, d["vacuum"], d.get("note")))
        # c) quiet-actor floor
        for a in rows_to_list(conn.execute("SELECT * FROM world_actors WHERE campaign_id = ? AND state = 'active'",
                                           (campaign_id,)).fetchall()):
            if a["acted_this_scenario"]:
                continue
            n = (a["scenarios_since_action"] or 0) + 1
            conn.execute("UPDATE world_actors SET scenarios_since_action = ? WHERE character_id = ?", (n, a["character_id"]))
            if n >= settings["quiet_floor_scenarios"] and not conn.execute(
                    "SELECT 1 FROM actor_events WHERE character_id = ? AND kind = 'forced' AND status = 'pending'",
                    (a["character_id"],)).fetchone():
                eid = _log_actor_event(conn, campaign_id, a["character_id"], "forced", scenario_id=scenario_id,
                                       detail={"why": f"quiet for {n} scenarios - the quiet-actor floor"})
                out["forced"].append(_event_brief(conn, eid))
        conn.execute("UPDATE world_actors SET acted_this_scenario = 0 WHERE campaign_id = ?", (campaign_id,))
        # d) dormant wake checks
        dormant = rows_to_list(conn.execute("SELECT * FROM world_actors WHERE campaign_id = ? AND state = 'dormant'",
                                            (campaign_id,)).fetchall())
        random.shuffle(dormant)
        for a in dormant:
            n = (a["scenarios_dormant"] or 0) + 1
            conn.execute("UPDATE world_actors SET scenarios_dormant = ? WHERE character_id = ?", (n, a["character_id"]))
            if a["tempo"] == "slow" and n % 2:
                continue
            lk = "very unlikely" if n <= 3 else "unlikely"
            ans = _oracle_draw(lk)
            if ans in ("yes_and", "yes") and len(out["wakes"]) < settings["wake_cap"]:
                conn.execute("UPDATE world_actors SET state = 'active', state_reason = 'woke on its own', scenarios_dormant = 0 "
                             "WHERE character_id = ?", (a["character_id"],))
                eid = _log_actor_event(conn, campaign_id, a["character_id"], "wake", ans, lk, scenario_id=scenario_id,
                                       detail={"why": f"stirred after {n} scenario(s) dormant - catch-up action scaled to "
                                                      "how long it slept; it writes a secret",
                                               "last_known": a["last_action_summary"]})
                out["wakes"].append(_event_brief(conn, eid))
            elif ans in ("yes_and", "yes", "yes_but", "no_but") and len(out["wake_hints"]) < settings["dormant_hint_cap"]:
                eid = _log_actor_event(conn, campaign_id, a["character_id"], "wake_hint", ans, lk, scenario_id=scenario_id,
                                       detail={"why": "stirring in the dark - one line of texture"})
                out["wake_hints"].append(_event_brief(conn, eid))
        if out["wakes"] and _active_rival_count(conn, campaign_id) > settings["active_cap"]:
            b = _bench_suggestion(conn, campaign_id)
            out["over_cap"] = ("roster over the active cap after a wake - bench one to dormant"
                               + (f" (longest quiet: {b['name']})" if b else ""))
        # e) vacuum succession
        for v in rows_to_list(conn.execute("SELECT * FROM vacuums WHERE campaign_id = ? AND status = 'open'",
                                           (campaign_id,)).fetchall()):
            age = v["age_scenarios"] or 0
            lk = "unlikely" if age == 0 else ("50/50" if age == 1 else "likely")
            ans = _oracle_draw(lk)
            if ans in _YES:
                conn.execute("UPDATE vacuums SET status = 'claimed' WHERE vacuum_id = ?", (v["vacuum_id"],))
                eid = _log_actor_event(conn, campaign_id, v["left_by_id"], "succession", ans, lk, scenario_id=scenario_id,
                                       detail={"vacuum_id": v["vacuum_id"], "ground": v["ground"],
                                               "why": "someone moved into the empty ground - draft the successor (a "
                                                      "waiting rival, a lieutenant stepping up, an outsider)"})
                out["successions"].append(_event_brief(conn, eid))
            else:
                conn.execute("UPDATE vacuums SET age_scenarios = ? WHERE vacuum_id = ?", (age + 1, v["vacuum_id"]))
        # f) newcomer check
        if settings["newcomer_check"] and conn.execute(
                "SELECT 1 FROM oracle_tables WHERE campaign_id = ? AND category = 'newcomers' "
                "AND COALESCE(is_active, 1) = 1 LIMIT 1", (campaign_id,)).fetchone():
            open_slots = settings["active_cap"] - _active_rival_count(conn, campaign_id)
            ix = 2 if open_slots >= 3 else (1 if open_slots >= 1 else 0)
            ix = min(ix + (1 if arc_boundary else 0), len(ORACLE_LADDER) - 1)
            lk = ORACLE_LADDER[ix]
            ans = _oracle_draw(lk)
            nc = {"likelihood": lk, "answer": ans, "open_slots": max(open_slots, 0)}
            if ans in _YES:
                kind_rolled = _pick_table(conn, campaign_id, "newcomers")
                flavor = {"yes_and": "arrives already moving - its catch-up counts as acting at once",
                          "yes_but": "arrives with trouble attached (hunted, broke, already feuding)"}.get(ans, "arrives")
                eid = _log_actor_event(conn, campaign_id, None, "newcomer", ans, lk, scenario_id=scenario_id,
                                       detail={"kind_rolled": kind_rolled, "flavor": flavor,
                                               "approve_first": bool(settings["approve_new_actors"])})
                nc.update({"event_id": eid, "kind_rolled": kind_rolled, "flavor": flavor})
            out["newcomer"] = nc
        # g) arc boundary: fade review
        if arc_boundary:
            out["fade_review"] = [{"character_id": r["character_id"], "name": r["name"], "tempo": r["tempo"],
                                   "scenarios_since_action": r["scenarios_since_action"],
                                   "last_action": r["last_action_summary"]}
                                  for r in conn.execute(
                                      """SELECT w.character_id, c.name, w.tempo, w.scenarios_since_action, w.last_action_summary
                                         FROM world_actors w JOIN characters c ON c.character_id = w.character_id
                                         WHERE w.campaign_id = ? AND w.state = 'active' AND w.lane = 'rival'
                                         ORDER BY w.scenarios_since_action DESC, w.updated_at""", (campaign_id,)).fetchall()]
        due = (out["forced"] or out["wakes"] or out["wake_hints"] or out["successions"]
               or (out.get("newcomer") or {}).get("event_id") or any(p["state"] == "active" for p in out["promoted"]))
        steps = []
        if due:
            steps.append("write up forced/wake/catch-up items with world_actor(record_action) and hints as one line each")
        if out["successions"] or (out.get("newcomer") or {}).get("event_id"):
            steps.append("draft each successor/newcomer (" + ("show the player the draft first; " if settings["approve_new_actors"] else "")
                         + "character(upsert) + world_actor(upsert), then world_actor(resolve_draft) to link it)")
        if arc_boundary:
            steps.append("fade review: bench active actors the next arc leaves behind (world_actor(upsert) state=dormant)")
        if steps:
            out["next_step"] = "; ".join(steps)
        return {k: v for k, v in out.items() if v not in ([], None) and not (k == "updates_applied" and v == 0)}


def db_resolve_world_draft(campaign_id: str, event_id: str, character_id: str = None, decline: bool = False,
                           note: str = None):
    """v10: close a newcomer or succession draft. character_id = the new actor you created (character(upsert)
    + world_actor(upsert) first) - it gets a catch-up action owed and fills the vacuum for a succession.
    decline = true: nobody comes after all (a succession decline closes the vacuum)."""
    with get_conn() as conn:
        ev = conn.execute("SELECT * FROM actor_events WHERE event_id = ? AND campaign_id = ?", (event_id, campaign_id)).fetchone()
        if not ev or ev["kind"] not in ("newcomer", "succession"):
            return _rejected([f"{event_id} isn't a newcomer/succession draft in this campaign"])
        if ev["status"] != "pending":
            return _rejected([f"{event_id} is already {ev['status']}"])
        d = jl(ev["detail_json"], {}) or {}
        if decline:
            d["declined_note"] = note
            conn.execute("UPDATE actor_events SET status = 'declined', detail_json = ?, resolved_at = CURRENT_TIMESTAMP "
                         "WHERE event_id = ?", (j(d), event_id))
            if d.get("vacuum_id"):
                conn.execute("UPDATE vacuums SET status = 'closed', notes = COALESCE(?, notes) WHERE vacuum_id = ?",
                             (note, d["vacuum_id"]))
            return {"event_id": event_id, "status": "declined"}
        a = conn.execute("SELECT state FROM world_actors WHERE character_id = ? AND campaign_id = ?",
                         (character_id, campaign_id)).fetchone()
        if not a:
            return _rejected([f"{character_id!r} isn't on the roster yet - character(upsert) + world_actor(upsert) first"])
        d.update({"linked_character_id": character_id, "note": note})
        conn.execute("UPDATE actor_events SET status = 'done', detail_json = ?, resolved_at = CURRENT_TIMESTAMP "
                     "WHERE event_id = ?", (j(d), event_id))
        if d.get("vacuum_id"):
            conn.execute("UPDATE vacuums SET status = 'filled', filled_by_id = ? WHERE vacuum_id = ?", (character_id, d["vacuum_id"]))
        out = {"event_id": event_id, "status": "done", "character_id": character_id, "state": a["state"]}
        if a["state"] == "active" and not conn.execute(
                "SELECT 1 FROM actor_events WHERE character_id = ? AND kind = 'catch_up' AND status = 'pending'",
                (character_id,)).fetchone():
            ce = _log_actor_event(conn, campaign_id, character_id, "catch_up",
                                  detail={"why": f"new {ev['kind']} - its first move writes its first secret (the PC "
                                                 "meets it as a rumor or a sign, not a full arrival)",
                                          "flavor": d.get("flavor")})
            out["catch_up_event_id"] = ce
        return out


def _activate_onstage(scenario_id):
    """Prep put a dormant actor in cast/opposition -> it's active now, catch-up owed before the first scene."""
    with get_conn() as conn:
        ids = _scenario_onstage_ids(conn, scenario_id)
        if not ids:
            return None
        camp = _scenario_campaign(conn, scenario_id)
        woke = []
        for cid in ids:
            a = conn.execute("SELECT state, last_action_summary FROM world_actors WHERE character_id = ? AND campaign_id = ?",
                             (cid, camp)).fetchone()
            if a and a["state"] == "dormant":
                conn.execute("UPDATE world_actors SET state = 'active', state_reason = 'pulled into scenario prep', "
                             "scenarios_dormant = 0 WHERE character_id = ?", (cid,))
                eid = _log_actor_event(conn, camp, cid, "catch_up", scenario_id=scenario_id,
                                       detail={"why": "pulled into this scenario's prep - catch up before the first scene",
                                               "last_known": a["last_action_summary"]})
                woke.append({"character_id": cid, "name": _char_name(conn, cid), "event_id": eid})
        if not woke:
            return None
        out = {"reactivated": woke,
               "next_step": "write each catch-up with world_actor(record_action) before framing the first scene"}
        s = _world_settings(conn, camp)
        if _active_rival_count(conn, camp) > s["active_cap"]:
            b = _bench_suggestion(conn, camp)
            out["over_cap"] = "roster over the active cap - bench one" + (f" (longest quiet: {b['name']})" if b else "")
        return out


def _prep_world_block(scenario_id=None, arc_id=None):
    """Dormant list (tied ones first, the rest as a count + names past 8) and actor-written secrets waiting
    in the arc's long-fuse list - the prep look."""
    with get_conn() as conn:
        if scenario_id:
            r = conn.execute("SELECT arc_id FROM scenarios WHERE scenario_id = ?", (scenario_id,)).fetchone()
            arc_id = r and r["arc_id"]
        arc = conn.execute("SELECT campaign_id, long_fuse_reveals_json FROM arcs WHERE arc_id = ?", (arc_id,)).fetchone()
        if not arc:
            return {}
        camp = arc["campaign_id"]
        if not conn.execute("SELECT 1 FROM world_actors WHERE campaign_id = ? LIMIT 1", (camp,)).fetchone():
            return {}
        tied = _scenario_onstage_ids(conn, scenario_id) if scenario_id else set()
        rel = {}
        for r in conn.execute("SELECT from_id, to_id FROM actor_relations WHERE campaign_id = ?", (camp,)).fetchall():
            rel.setdefault(r["from_id"], set()).add(r["to_id"])
            rel.setdefault(r["to_id"], set()).add(r["from_id"])
        recent_poked = {r["target_id"] for r in conn.execute(
            "SELECT target_id FROM pokes WHERE campaign_id = ? ORDER BY created_at DESC LIMIT 20", (camp,)).fetchall()}
        dormant = []
        for a in conn.execute("""SELECT w.character_id, c.name, w.agenda, w.tempo, w.scenarios_dormant, w.last_action_summary,
                                 w.home_location_id FROM world_actors w JOIN characters c ON c.character_id = w.character_id
                                 WHERE w.campaign_id = ? AND w.state = 'dormant'""", (camp,)).fetchall():
            a = dict(a)
            score = (2 if a["character_id"] in tied else 0) + (1 if rel.get(a["character_id"], set()) & tied else 0) \
                + (1 if a["character_id"] in recent_poked else 0)
            a["tied"] = score > 0
            a["_s"] = score
            dormant.append(a)
        dormant.sort(key=lambda x: (-x["_s"], -(x["scenarios_dormant"] or 0)))
        for a in dormant:
            a.pop("_s")
        shown = [a for i, a in enumerate(dormant) if a["tied"] or i < 8]
        rest = [a["name"] for a in dormant if a not in shown]
        waiting = [{"reveal_id": s.get("reveal_id"), "truth": s.get("truth"), "source_actor_id": s.get("source_actor_id"),
                    "source": _char_name(conn, s.get("source_actor_id"))}
                   for s in jl(arc["long_fuse_reveals_json"], []) or []
                   if isinstance(s, dict) and s.get("source_actor_id") and not _is_revealed(s)]
        return {"dormant": shown, **({"dormant_more": {"count": len(rest), "names": rest}} if rest else {}),
                "actor_secrets_waiting": waiting,
                "note": "pull a dormant actor into cast/opposition to reactivate it (catch-up runs before the first scene)"}


# ===================================================================================================
# Drop 4: action resolution (§9, §10, §11, §16a, §17, §20, D7, D13). One roll mechanism for everything:
# resolve_action draws a band off the oracle curve from ONE stated likelihood (16a), logs it with the
# tags weighed and the declared stakes, and - inside a Challenge/Contest/Conflict - applies the band
# through Loner's Cause/Take table to Resolve clocks or the contest tally. Engine-side, no judgment:
# the twist counter (3 extreme bands in a scene), taken-out at Resolve 0, the Scene Type die, Heat.
# ===================================================================================================
HARM_TABLE = {"yes_and": 3, "yes": 2, "yes_but": 1, "no_but": -1, "no": -2, "no_and": -3}  # + Cause / - Take
EXTREME_BANDS = ("yes_and", "no_and")
COMPLICATION_BANDS = ("yes_but", "no_but", "no", "no_and")
TWIST_THRESHOLD = 3
CONTEST_DEFAULT_TARGET = 3                      # D11
CONTEST_SCORE = {"yes_and": ("actor", 2), "yes": ("actor", 1), "yes_but": ("actor", 1),
                 "no_but": ("other", 1), "no": ("other", 1), "no_and": ("other", 2)}
CONFLICT_KINDS = ("challenge", "contest", "conflict")
SCENE_TYPES = ("dramatic", "quiet", "meanwhile")
SCENE_TYPE_MEANING = {
    "dramatic": "Dramatic - stakes rise: pressure, danger or a hard choice arrives",
    "quiet": "Quiet - room to recover, plan, talk, follow a lead",
    "meanwhile": "Meanwhile - cut away from the PC: show what someone else (focus_actor_id) is doing",
}
# Heat (§11-12, D10): numbers approved by Morgan 2026-12-16 after tools/heat_sim.py (variant B, commit b12444d).
HEAT_MAX = 10
HEAT_RISE = {"no_but": 1, "no": 1, "no_and": 2}
HEAT_DECAY_PER_SCENARIO = 2
HEAT_BANDS = ((0, "quiet"), (3, "watching"), (6, "hunting"))
HOT_FLOOR = 3
LASTING_LIFESPANS = ("permanent", "arc", "scenario")
PC_DEATH_CHOICES = ("end", "successor", "near_death")


def _heat_band(h):
    band = HEAT_BANDS[0][1]
    for floor, name in HEAT_BANDS:
        if (h or 0) >= floor:
            band = name
    return band


def _roll_scene_type():
    d6 = random.randint(1, 6)
    return d6, ("dramatic" if d6 <= 3 else "quiet" if d6 <= 5 else "meanwhile")


def _scene_row(conn, scene_id):
    return conn.execute("""SELECT s.*, ar.campaign_id, sc.arc_id FROM scenes s
                           JOIN scenarios sc ON sc.scenario_id = s.scenario_id JOIN arcs ar ON ar.arc_id = sc.arc_id
                           WHERE s.scene_id = ?""", (scene_id,)).fetchone()


def _open_conflict(conn, campaign_id):
    return conn.execute("SELECT * FROM conflicts WHERE campaign_id = ? AND status = 'open' "
                        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (campaign_id,)).fetchone()


def _conflict_nodes(row):
    sides = jl(row["sides_json"], {}) or {}
    return {"pc": sides.get("pc", []), "opposition": sides.get("opposition", [])}


def _conflict_view(conn, row):
    if row is None:
        return None
    d = row_to_dict(row)
    sides = _conflict_nodes(row)
    for nodes in sides.values():
        for n in nodes:
            if n.get("clock_id"):
                c = conn.execute("SELECT current, max FROM clocks WHERE clock_id = ?", (n["clock_id"],)).fetchone()
                if c:
                    n["resolve"], n["resolve_max"] = c["current"], c["max"]
                    n["out"] = c["current"] <= 0
    d.pop("sides_json", None)
    d["sides"] = sides
    tally = jl(d.pop("tally_json", None), None)
    if tally is not None:
        d["tally"] = tally
    else:
        d.pop("contest_target", None)
    d["lethal"] = bool(d["lethal"])
    return d


def _find_node(sides, ref):
    """(side, node) for a node id / character id / clock id / name (case-insensitive)."""
    if ref is None:
        return None, None
    r = str(ref).strip().lower()
    for side, nodes in sides.items():
        for n in nodes:
            keys = {str(n.get(k) or "").lower() for k in ("node_id", "character_id", "clock_id", "name")}
            if r in keys:
                return side, n
    return None, None


def _node_resolve(conn, node):
    if not node or not node.get("clock_id"):
        return None
    return conn.execute("SELECT * FROM clocks WHERE clock_id = ?", (node["clock_id"],)).fetchone()


def _drain_node(conn, node, amount):
    c = _node_resolve(conn, node)
    if c is None:
        return {"node": node["name"], "harm": amount, "no_track": True}
    after = _set_clock(conn, c["clock_id"], current=c["current"] - amount)
    return {"node": node["name"], "harm": amount, "resolve": after["current"], "resolve_max": after["max"],
            "out": after["current"] <= 0}


def _refill_pc_resolve(conn, campaign_id):
    pc = _pc_id(conn, campaign_id)
    if not pc:
        return None
    c = _resolve_clock(conn, campaign_id, pc)
    return _set_clock(conn, c["clock_id"], current=c["max"])


def _death_pending(conn, campaign_id):
    return conn.execute("SELECT * FROM oracle_log WHERE campaign_id = ? AND "
                        "json_extract(result_json, '$.pc_death.pending') = 1 ORDER BY rowid DESC LIMIT 1",
                        (campaign_id,)).fetchone()


MAX_TAKE = max(-v for v in HARM_TABLE.values() if v < 0)   # the most one exchange can drain (no_and / yes_and)


def _takeout_risk(conn, campaign_id):
    """Drop 7: the open conflict's next exchange could take the PC out (Resolve 1..MAX_TAKE). The Showrunner stops
    BEFORE that roll so the player can concede (Morgan, 2026-12-16). None when nothing can drain the PC."""
    live = _open_conflict(conn, campaign_id)
    if live is None or live["kind"] == "contest":
        return None
    sides = _conflict_nodes(live)
    c = _node_resolve(conn, (sides["pc"] or [None])[0])
    if c is None or not 0 < c["current"] <= MAX_TAKE:
        return None
    lethal = bool(live["lethal"])
    return {"conflict_id": live["conflict_id"], "pc_resolve": c["current"], "resolve_max": c["max"],
            "max_take": MAX_TAKE, "lethal": lethal,
            "before_next_roll": (f"PC Resolve {c['current']}/{c['max']} - the next "
                                 + ("attempt" if live["kind"] == "challenge" else "exchange (theirs or the opposition's)") + " "
                                 f"can take them out{' and KILL them (lethal)' if lethal else ''}. Before rolling it, "
                                 "say so plainly, offer conflict(concede), and wait for the player's answer.")}


def _harm_owed(conn, campaign_id):
    """The latest non-lethal taken-out still waiting for its lasting harm tag on the PC (D7)."""
    row = conn.execute("SELECT * FROM oracle_log WHERE campaign_id = ? AND "
                       "json_extract(result_json, '$.taken_out.harm_tag_owed') = 1 ORDER BY rowid DESC LIMIT 1",
                       (campaign_id,)).fetchone()
    if not row:
        return None
    pc = json.loads(row["result_json"])["taken_out"].get("character_id")
    paid = conn.execute("SELECT 1 FROM tags WHERE scope = 'character' AND target_id = ? AND origin = 'harm' AND "
                        f"lifespan IN ({','.join('?' * len(LASTING_LIFESPANS))}) AND created_at >= ?",
                        (pc, *LASTING_LIFESPANS, row["created_at"])).fetchone()
    if paid:
        return None
    return {"log_id": row["log_id"], "character_id": pc, "stakes": row["stakes"]}


_HARM_OWED_HINT = ("mint the lasting harm tag first: tag(create) scope character target_id <PC> origin harm "
                   "lifespan permanent|arc|scenario (what the defeat left on them)")


def _close_conflict(conn, row, status, outcome=None, refill=True):
    """Close + lapse its conflict-length tags + close its clocks + refill PC Resolve (D7)."""
    conn.execute("UPDATE conflicts SET status = ?, outcome = COALESCE(?, outcome), closed_at = ? WHERE conflict_id = ?",
                 (status, outcome, now_iso(), row["conflict_id"]))
    lapsed = _lapse_where(conn, "campaign_id = ? AND (lifespan = 'conflict' OR (scope = 'conflict' AND target_id = ?))",
                          (row["campaign_id"], row["conflict_id"]))
    _close_clocks(conn, "conflict", row["conflict_id"])
    out = {"conflict_id": row["conflict_id"], "status": status, "tags_lapsed": lapsed}
    if outcome:
        out["outcome"] = outcome
    if refill:
        r = _refill_pc_resolve(conn, row["campaign_id"])
        if r:
            out["pc_resolve"] = r["current"]
    return out


def _twist_count(conn, scene_id):
    last = conn.execute("SELECT MAX(rowid) FROM oracle_log WHERE scene_id = ? AND kind = 'twist'", (scene_id,)).fetchone()[0]
    marks = ",".join("?" * len(EXTREME_BANDS))
    return conn.execute(f"SELECT COUNT(*) FROM oracle_log WHERE scene_id = ? AND kind IN ('action', 'yes_no') AND "
                        f"band IN ({marks}) AND rowid > ?", (scene_id, *EXTREME_BANDS, last or 0)).fetchone()[0]


def _tables_for_event(conn, campaign_id, event):
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT category FROM oracle_tables WHERE campaign_id = ? AND COALESCE(is_active, 1) = 1 AND "
        "EXISTS (SELECT 1 FROM json_each(COALESCE(trigger_events_json, '[]')) WHERE value = ?)", (campaign_id, event))]


def _draw_from_table(table):
    """One entry from a table_json list (flat strings, or weighted dicts keyed value/result)."""
    if not table:
        return None, None
    if isinstance(table[0], dict):   # object entries: weight defaults to 1 (an object without one still rolls its text)
        pick = random.choices(table, weights=[e.get("weight", 1) for e in table], k=1)[0]
        return pick.get("value", pick.get("result")), pick.get("tier")
    return random.choice(table), None


def _fire_twist_if_due(conn, campaign_id, scene_id):
    n = _twist_count(conn, scene_id)
    if n < TWIST_THRESHOLD:
        return None, n
    cats = _tables_for_event(conn, campaign_id, "twist") or ["plot_twist"]
    entry, cat = None, None
    for c in cats:
        row = conn.execute("SELECT table_json FROM oracle_tables WHERE campaign_id = ? AND category = ? AND "
                           "COALESCE(is_active, 1) = 1 ORDER BY created_at DESC LIMIT 1", (campaign_id, c)).fetchone()
        if row:
            entry, _ = _draw_from_table(jl(row["table_json"], []))
            cat = c
            break
    conn.execute("INSERT INTO oracle_log (log_id, campaign_id, question, answer, kind, scene_id, category, trigger_event) "
                 "VALUES (?, ?, ?, ?, 'twist', ?, ?, 'twist')",
                 (new_id("orq"), campaign_id, f"twist counter hit {TWIST_THRESHOLD}", j(entry) if entry is not None
                  else "(no plot_twist table)", scene_id, cat))
    tw = {"twist_due": True, "why": f"{TWIST_THRESHOLD} extreme results this scene - a Twist fires now (counter reset)"}
    if entry is not None:
        tw.update({"table": cat, "entry": entry})
    else:
        tw["note"] = "no plot_twist table in this campaign - invent the twist (and consider adding the table)"
    return tw, 0


def _check_lethal(conn, campaign_id, lethal, conflict=None):
    lethality = conn.execute("SELECT lethality FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()[0]
    if not lethal:
        return None
    if lethality == "off":
        return "this campaign's lethality is off - the PC can't die (taken out = loss/capture/injury + a harm tag)"
    if conflict is None and lethality != "gritty":
        return ("a lethal single roll needs lethality gritty - in a 'declared' campaign, death is only on the line in "
                "a conflict flagged lethal at conflict(start)")
    return None


def _faction_ancestry(conn, character_id):
    """Every faction this character draws on: its factions, their factions, ..."""
    seen, frontier = [], [character_id]
    while frontier:
        nxt = []
        for c in frontier:
            for r in conn.execute("SELECT faction_id FROM memberships WHERE member_id = ? AND status = 'active'", (c,)):
                if r[0] not in seen and r[0] != character_id:
                    seen.append(r[0])
                    nxt.append(r[0])
        frontier = nxt
    return seen


def _tag_reach(conn, campaign_id, scene, actor_char, other_chars, conflict_id):
    """(char_ids in reach, faction_ids drawn on). v11 decision 8: factions come through the memberships of
    everyone in reach, not just the actor - a Guild thug in the scene brings the Guild's feelings with him."""
    chars = {c for c in [actor_char, _pc_id(conn, campaign_id), *other_chars] if c}
    chars |= {r[0] for r in conn.execute("SELECT character_id FROM scene_npcs WHERE scene_id = ?", (scene["scene_id"],))}
    factions = _faction_ancestry(conn, actor_char) if actor_char else []
    for c in sorted(chars - {actor_char}):
        factions += [f for f in _faction_ancestry(conn, c) if f not in factions]
    return chars, factions


_MEANWHILE_NO_ROLLS = ("this is a MEANWHILE scene - a short cutaway the player watches: no on-screen contests or "
                       "rolls. Narrate the focus actor's move; if its success is genuinely uncertain, settle it "
                       "offscreen with ask_oracle, then world_actor(record_action) and resolve_scene.")


def db_start_conflict(scene_id: str, kind: str, stakes: str, opposition: list, allies: list = None,
                      contest_target: int = None, lethal: bool = False):
    """Open a Challenge / Contest / Conflict (one open at a time per campaign). opposition: entries are a
    character_id, a plain name (an obstacle / mob / storm - not a character row), or {character_id|name,
    resolve}. resolve = that node's Resolve, declared from the fiction relative to the PC's 6 (well under
    = Minor, about the same = Notable/Major, clearly above = Epic): required for a conflict AND a challenge,
    not used in a contest. A challenge's opposition is passive obstacles (plain names, never characters) that
    never act - every roll is the PC side's attempt (Morgan, 2026-12-17: always tracked, so it always ends)."""
    kind = (kind or "").strip().lower()
    errors = []
    if kind not in CONFLICT_KINDS:
        errors.append(f"kind must be one of {', '.join(CONFLICT_KINDS)}")
    if not str(stakes or "").strip():
        errors.append("stakes is required - one line: what happens if the PC's side loses")
    if not opposition:
        errors.append("opposition needs at least one node (who or what the PC is up against)")
    if errors:
        return _rejected(errors)
    with get_conn() as conn:
        sc = _scene_row(conn, scene_id)
        if not sc or sc["status"] != "active":
            return _rejected([f"scene {scene_id} is not an active scene"])
        if sc["scene_type"] == "meanwhile":
            return _rejected([_MEANWHILE_NO_ROLLS])
        camp = sc["campaign_id"]
        if _death_pending(conn, camp):
            return _rejected(["the PC's death is pending - conflict(resolve_death) first"])
        if _harm_owed(conn, camp):
            return _rejected(["the last taken-out still owes its lasting harm tag"], hint=_HARM_OWED_HINT)
        live = _open_conflict(conn, camp)
        if live:
            return _rejected([f"a {live['kind']} is already open ({live['conflict_id']}: {live['stakes']}) - "
                              "conflict(end) or conflict(concede) it first"])
        err = _check_lethal(conn, camp, lethal, conflict=True)
        if err:
            return _rejected([err])
        pc = _pc_id(conn, camp)
        if not pc:
            return _rejected(["no active PC in this campaign"])
        conflict_id = new_id("conf")
        nodes = {"pc": [], "opposition": []}
        pc_clock = _resolve_clock(conn, camp, pc)
        nodes["pc"].append({"node_id": pc, "character_id": pc, "name": _char_name(conn, pc), "clock_id": pc_clock["clock_id"]})
        names_seen = {nodes["pc"][0]["name"].lower()}
        pending_clocks = []
        for side, entries in (("pc", allies or []), ("opposition", opposition)):
            for i, e in enumerate(entries):
                e = e if isinstance(e, dict) else {"ref": e}
                ref = e.get("character_id") or e.get("ref") or e.get("name")
                size = e.get("resolve")
                cid = _resolve_char_ref(conn, camp, ref) if ref else None
                if cid == pc:
                    errors.append(f"{side}[{i}]: the PC is already on the PC side")
                    continue
                if e.get("character_id") and not cid:
                    errors.append(f"{side}[{i}]: no character {e['character_id']!r} in this campaign")
                    continue
                name = _char_name(conn, cid) if cid else str(e.get("name") or ref or "").strip()
                if not name:
                    errors.append(f"{side}[{i}]: give a character_id or a name")
                    continue
                if name.lower() in names_seen:
                    errors.append(f"{side}[{i}]: {name!r} is listed twice")
                    continue
                names_seen.add(name.lower())
                if size is not None:
                    try:
                        size = int(size)
                    except (TypeError, ValueError):
                        size = 0
                    if size < 1:
                        errors.append(f"{side}[{i}] {name}: resolve must be a whole number >= 1")
                        continue
                if kind == "contest" and size is not None:
                    errors.append(f"{side}[{i}] {name}: a contest has no Resolve tracks (first to N wins) - drop resolve")
                    continue
                if kind == "challenge" and side == "opposition" and cid:
                    errors.append(f"opposition[{i}] {name}: a challenge's obstacles are passive things, not characters - "
                                  "if someone is actively trying to beat the PC it's a conflict; a person who isn't "
                                  "(a dozing sentry) goes in as a plain-name obstacle")
                    continue
                if kind in ("conflict", "challenge") and side == "opposition" and size is None:
                    errors.append(f"opposition[{i}] {name}: a {kind} needs a resolve size for every opposing node "
                                  "(declared from the fiction relative to the PC's 6)"
                                  + (" - a challenge's resolve is how much it takes to get through" if kind == "challenge" else ""))
                    continue
                node = {"node_id": cid or name, "name": name}
                if cid:
                    node["character_id"] = cid
                nodes[side].append(node)
                if size:
                    pending_clocks.append((node, size))
        if errors:
            return _rejected(errors, hint="opposition/allies entries: character_id, a plain name, or "
                                          "{character_id|name, resolve}")
        if contest_target is not None and kind != "contest":
            return _rejected(["contest_target is only for a contest"])
        target = None
        if kind == "contest":
            target = int(contest_target or CONTEST_DEFAULT_TARGET)
            if target < 1:
                return _rejected(["contest_target must be >= 1"])
        conn.execute("INSERT INTO conflicts (conflict_id, campaign_id, scenario_id, opened_scene_id, kind, stakes, lethal, "
                     "sides_json, contest_target, tally_json) VALUES (?, ?, ?, ?, ?, ?, ?, '{}', ?, ?)",
                     (conflict_id, camp, sc["scenario_id"], scene_id, kind, stakes.strip(), 1 if lethal else 0, target,
                      j({"pc": 0, "opposition": 0}) if kind == "contest" else None))
        for node, size in pending_clocks:
            node["clock_id"] = _new_clock(conn, camp, "conflict", conflict_id, "resolve", node["name"], size)["clock_id"]
        conn.execute("UPDATE conflicts SET sides_json = ? WHERE conflict_id = ?", (j(nodes), conflict_id))
        view = _conflict_view(conn, conn.execute("SELECT * FROM conflicts WHERE conflict_id = ?", (conflict_id,)).fetchone())
    view["procedure"] = {
        "conflict": "each exchange is one resolve_action (conflict_id). The PC acts, then every engaged opposing node "
                    "acts once (actor_id = that node). Cause hits the target's Resolve, Take hits the actor's; every "
                    "hit also mints a tag saying what happened. A side at 0 is out.",
        "contest": f"each exchange is one resolve_action (conflict_id): yes-bands score for the actor's side, no-bands "
                   f"for the other (yes_and/no_and score 2). First to {target} wins.",
        "challenge": "each attempt is one resolve_action (conflict_id) by the PC (or an ally) - the obstacle never "
                     "acts. Good results wear down the obstacle's Resolve, bad ones drain the actor's; every hit mints "
                     "a tag saying what happened. Obstacle at 0 = through; PC at 0 = taken out (the stakes happen).",
    }[kind]
    if lethal:
        view["lethal_note"] = "declared lethal: say so to the player now, before any roll - they may back off or concede"
    return view


def db_resolve_action(scene_id: str, action: str, likelihood: str, stakes: str, tags_considered: list = None,
                      actor_id: str = None, target_node_id: str = None, conflict_id: str = None,
                      consumed_tag_ids: list = None, heat_target_id: str = None, lethal: bool = False):
    lk = _norm_likelihood(likelihood)
    errors = []
    if not str(action or "").strip():
        errors.append("action is required - what is being attempted")
    if not str(stakes or "").strip():
        errors.append("stakes is required - one line: what happens on a bad result")
    if lk is None:
        errors.append(f"likelihood must be one of: {', '.join(ORACLE_LADDER)} (got {likelihood!r}) - ONE holistic "
                      "judgment over every relevant tag and circumstance")
    if errors:
        return _rejected(errors)
    tags_considered = [t for t in (tags_considered or []) if t]
    consumed_tag_ids = [t for t in (consumed_tag_ids or []) if t]
    warnings = []
    with get_conn() as conn:
        sc = _scene_row(conn, scene_id)
        if not sc or sc["status"] != "active":
            return _rejected([f"scene {scene_id} is not an active scene"])
        if sc["scene_type"] == "meanwhile":
            return _rejected([_MEANWHILE_NO_ROLLS])
        camp = sc["campaign_id"]
        if conn.execute("SELECT status FROM campaigns WHERE campaign_id = ?", (camp,)).fetchone()[0] == "ended":
            return _rejected(["this campaign has ended"])
        if _death_pending(conn, camp):
            return _rejected(["the PC's death is pending - put the three choices to the player, then conflict(resolve_death)"])
        owed = _harm_owed(conn, camp)
        if owed:
            return _rejected(["the last taken-out still owes its lasting harm tag on the PC"], hint=_HARM_OWED_HINT)
        conflict = None
        if conflict_id:
            conflict = conn.execute("SELECT * FROM conflicts WHERE conflict_id = ? AND campaign_id = ?",
                                    (conflict_id, camp)).fetchone()
            if not conflict or conflict["status"] != "open":
                return _rejected([f"conflict {conflict_id} is not open"])
        else:
            live = _open_conflict(conn, camp)
            if live:
                warnings.append(f"a {live['kind']} is open ({live['conflict_id']}) - if this exchange is part of it, "
                                "pass conflict_id or nothing is applied to it")
        if conflict is not None:
            if lethal and not conflict["lethal"]:
                return _rejected(["this conflict wasn't declared lethal - lethality is set at conflict(start), before "
                                  "any roll"])
            lethal = bool(conflict["lethal"])
        else:
            err = _check_lethal(conn, camp, lethal)
            if err:
                return _rejected([err])
        # actor + target
        sides = _conflict_nodes(conflict) if conflict is not None else None
        pc = _pc_id(conn, camp)
        actor_side = actor_node = None
        if sides is not None:
            actor_side, actor_node = _find_node(sides, actor_id or pc)
            if actor_node is None:
                return _rejected([f"actor {actor_id!r} isn't a node in this conflict"],
                                 hint="nodes: " + ", ".join(n["name"] for ns in sides.values() for n in ns))
            if conflict["kind"] == "challenge" and actor_side == "opposition":
                return _rejected([f"{actor_node['name']} is a challenge's obstacle - obstacles never act; every roll in a "
                                  "challenge is the PC's (or an ally's) attempt"],
                                 hint="if it has started actively fighting back, end this challenge and start a conflict")
            actor_char = actor_node.get("character_id")
        else:
            actor_char = _resolve_char_ref(conn, camp, actor_id or "pc")
            if actor_id and not actor_char:
                return _rejected([f"no character {actor_id!r} in this campaign"])
        if actor_char and actor_char != pc:   # plan 1.11: an NPC only rolls once it has a real sheet
            hs = conn.execute("SELECT hydration_status, name FROM characters WHERE character_id = ?", (actor_char,)).fetchone()
            if hs and hs["hydration_status"] != "full_sheet":
                return _rejected([f"{hs['name']} is {hs['hydration_status']} - an NPC rolls only once it's full_sheet "
                                  "(concept + a skill + a frailty)"],
                                 hint="hydrate it: character(upsert) with sheet {concept, skills, frailty} and "
                                      "hydration_status full_sheet - or run it as a plain-name node in conflict(start)")
        target_node = target_side = None
        if sides is not None and conflict["kind"] != "contest":
            other = "opposition" if actor_side == "pc" else "pc"
            if target_node_id:
                target_side, target_node = _find_node(sides, target_node_id)
                if target_node is None or target_side != other:
                    return _rejected([f"target {target_node_id!r} isn't on the other side of this conflict"])
            else:
                live_targets = [n for n in sides[other] if not (_node_resolve(conn, n) and _node_resolve(conn, n)["current"] <= 0)]
                if len(live_targets) == 1 or other == "pc":
                    target_side, target_node = other, (live_targets or sides[other])[0]
                elif live_targets:
                    return _rejected(["several opposing nodes are still standing - give target_node_id"],
                                     hint="nodes: " + ", ".join(n["name"] for n in live_targets))
        elif target_node_id and sides is None:
            target_char = _resolve_char_ref(conn, camp, target_node_id)
            target_node = {"name": _char_name(conn, target_char) if target_char else str(target_node_id),
                           "character_id": target_char}
        # tags
        rows = {}
        for tid in set(tags_considered) | set(consumed_tag_ids):
            r = conn.execute("SELECT * FROM tags WHERE tag_id = ? AND campaign_id = ?", (tid, camp)).fetchone()
            if not r or r["status"] != "active":
                errors.append(f"tag {tid!r} is not an active tag in this campaign")
            else:
                rows[tid] = r
        for tid in consumed_tag_ids:
            if tid in rows and rows[tid]["lifespan"] != "boost":
                errors.append(f"{rows[tid]['phrase']!r} isn't a boost - only boosts are used up (other tags stay live)")
        heat_char = None
        if heat_target_id:
            heat_char = _resolve_char_ref(conn, camp, heat_target_id)
            if not heat_char or heat_char == pc:
                errors.append(f"heat_target_id {heat_target_id!r} must be a non-PC character (the faction/entity whose "
                              "attention this risks)")
        if errors:
            return _rejected(errors, warnings)
        other_chars = [n.get("character_id") for ns in (sides or {}).values() for n in ns]
        if target_node and target_node.get("character_id"):
            other_chars.append(target_node["character_id"])
        reach, factions = _tag_reach(conn, camp, sc, actor_char, other_chars, conflict_id)
        drew = {}
        for tid, r in rows.items():
            if r["scope"] == "character":
                if r["target_id"] in factions:
                    drew.setdefault(r["target_id"], []).append(r["phrase"])
                elif r["target_id"] not in reach:
                    warnings.append(f"{r['phrase']!r} belongs to {_char_name(conn, r['target_id'])}, who isn't in this "
                                    "scene and isn't a faction of anyone in it")
            elif r["scope"] == "scene" and r["target_id"] != scene_id:
                warnings.append(f"{r['phrase']!r} is another scene's tag")
        # the roll
        band = _oracle_draw(lk)
        result = {"band": band, "meaning": ORACLE_MEANING[band], "yes": band in ("yes_and", "yes", "yes_but")}
        if drew:
            result["drew_on_factions"] = [{"faction_id": f, "name": _char_name(conn, f), "tags": p} for f, p in drew.items()]
        if consumed_tag_ids:
            for tid in consumed_tag_ids:
                _lapse_tree(conn, tid, status="consumed")
            result["boosts_used"] = [rows[t]["phrase"] for t in consumed_tag_ids]
        closed = None
        pc_out = False
        if conflict is not None:
            kind = conflict["kind"]
            mag = HARM_TABLE[band]
            if kind == "contest":
                who, pts = CONTEST_SCORE[band]
                scorer = actor_side if who == "actor" else ("opposition" if actor_side == "pc" else "pc")
                tally = jl(conflict["tally_json"], {"pc": 0, "opposition": 0})
                tally[scorer] = tally.get(scorer, 0) + pts
                conn.execute("UPDATE conflicts SET tally_json = ? WHERE conflict_id = ?", (j(tally), conflict_id))
                result["contest"] = {"scored": scorer, "points": pts, "tally": tally, "target": conflict["contest_target"]}
                if tally[scorer] >= conflict["contest_target"]:
                    closed = _close_conflict(conn, conflict, "won" if scorer == "pc" else "lost",
                                             f"{'PC side' if scorer == 'pc' else 'opposition'} reached "
                                             f"{conflict['contest_target']}")
            if kind in ("conflict", "challenge"):
                if mag > 0 and target_node is not None:
                    hit = _drain_node(conn, target_node, mag)
                    result["cause"] = hit
                elif mag < 0 and actor_node is not None:
                    hit = _drain_node(conn, actor_node, -mag)
                    result["take"] = hit
                result["mint_tag"] = ("every hit mints a tag on whoever took it, saying what actually happened "
                                      "(lifespan conflict, or longer if it should outlast the fight)")
                pc_c = _node_resolve(conn, sides["pc"][0])
                pc_out = pc_c is not None and pc_c["current"] <= 0
                opp_tracked = [n for n in sides["opposition"] if n.get("clock_id")]
                if pc_out:
                    if lethal:
                        closed = _close_conflict(conn, conflict, "lost", "PC taken out (lethal)", refill=False)
                        result["pc_death"] = {"pending": 1, "character_id": pc, "stakes": conflict["stakes"]}
                    else:
                        closed = _close_conflict(conn, conflict, "lost", "PC taken out")
                        result["taken_out"] = {"character_id": pc, "harm_tag_owed": 1, "stakes": conflict["stakes"]}
                elif opp_tracked and all(_node_resolve(conn, n)["current"] <= 0 for n in opp_tracked):
                    closed = _close_conflict(conn, conflict, "won", "obstacle overcome" if kind == "challenge"
                                             else "opposition taken out")
                elif target_node and result.get("cause", {}).get("out"):
                    result["node_out"] = f"{target_node['name']} is out of the fight"
                elif actor_node and result.get("take", {}).get("out") and actor_side == "opposition":
                    result["node_out"] = f"{actor_node['name']} is out of the fight"
        elif lethal and band == "no_and":
            result["pc_death"] = {"pending": 1, "character_id": pc, "stakes": stakes.strip()}
        if closed:
            result["conflict_closed"] = closed
        heat = None
        if heat_char and band in HEAT_RISE:
            before = conn.execute("SELECT heat FROM characters WHERE character_id = ?", (heat_char,)).fetchone()[0] or 0
            after = min(HEAT_MAX, before + HEAT_RISE[band])
            conn.execute("UPDATE characters SET heat = ? WHERE character_id = ?", (after, heat_char))
            heat = {"target_id": heat_char, "name": _char_name(conn, heat_char), "from": before, "to": after,
                    "band": _heat_band(after)}
            if _heat_band(after) != _heat_band(before):
                heat["band_crossed"] = f"{_heat_band(before)} -> {_heat_band(after)}"
                heat["check_tables"] = _tables_for_event(conn, camp, "heat_band")
                heat["next"] = "crossing a band is when a hunt/pressure clock starts or advances (clock(create) / clock(advance))"
        elif heat_char:
            heat = {"target_id": heat_char, "name": _char_name(conn, heat_char), "unchanged": True}
        if heat:
            result["heat"] = heat
        log_id = new_id("orq")
        conn.execute("INSERT INTO oracle_log (log_id, campaign_id, question, likelihood, answer, kind, scene_id, band, "
                     "tags_json, stakes, lethal, conflict_id, consumed_tag_ids_json, result_json) "
                     "VALUES (?, ?, ?, ?, ?, 'action', ?, ?, ?, ?, ?, ?, ?, ?)",
                     (log_id, camp, action.strip(), lk, band, scene_id, band, j(tags_considered), stakes.strip(),
                      1 if lethal else 0, conflict_id, j(consumed_tag_ids) if consumed_tag_ids else None,
                      j({k: result[k] for k in ("taken_out", "pc_death", "heat", "cause", "take", "contest")
                         if k in result})))
        twist, count = _fire_twist_if_due(conn, camp, scene_id)
        result["twist_counter"] = f"{count}/{TWIST_THRESHOLD}"
        if twist:
            result["twist"] = twist
        if band in COMPLICATION_BANDS:
            hint = _check_tables_hint(conn, camp, "complication", _default_location(conn, camp, scene_id))
            if hint:
                result["check_tables"] = hint
    result.update({"log_id": log_id, "action": action.strip(), "likelihood": lk, "stakes": stakes.strip()})
    if conflict is not None and not closed:
        with get_conn() as conn:
            risk = _takeout_risk(conn, camp)
        if risk:
            result["takeout_risk"] = risk
            result["next"] = "STOP BEFORE THE NEXT ROLL: " + risk["before_next_roll"]
    if "taken_out" in result:
        result["next"] = ("TAKEN OUT: the declared stakes happen now. Mint ONE lasting harm tag on the PC (tag "
                          "origin harm, lifespan permanent/arc/scenario) - no further rolls until it exists. Resolve "
                          "is back to full.")
    if "pc_death" in result:
        result["pc_death_possible"] = True
        result["choices"] = {"end": "the campaign ends here", "successor": "a new PC in the same world (the fallen PC's "
                             "goals become threads)", "near_death": "they survive, marked by a permanent tag"}
        result["next"] = "LETHAL: the PC would die. Put the three choices to the PLAYER, then conflict(resolve_death)."
    if warnings:
        result["warnings"] = warnings
    return result


def db_end_conflict(conflict_id: str, status: str, outcome: str):
    status = (status or "").strip().lower()
    if status not in ("won", "lost", "abandoned"):
        return _rejected(["status must be won | lost | abandoned (to give up on terms, use conflict(concede))"])
    if not str(outcome or "").strip():
        return _rejected(["outcome is required - one line on how it ended"])
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM conflicts WHERE conflict_id = ?", (conflict_id,)).fetchone()
        if not row or row["status"] != "open":
            return _rejected([f"conflict {conflict_id} is not open"])
        return _close_conflict(conn, row, status, outcome.strip())


def db_concede_conflict(conflict_id: str, side: str, terms_tag: str, terms_lifespan: str = "scenario",
                        outcome: str = None):
    """Concede (§17): the conceding side gets to say how it ends, and pays with a minted tag (origin concede)."""
    side = (side or "pc").strip().lower()
    if side not in ("pc", "opposition"):
        return _rejected(["side must be pc or opposition"])
    if not str(terms_tag or "").strip():
        return _rejected(["terms_tag is required - the tag the conceding side carries away (\"Owes the Guild\")"])
    if terms_lifespan not in LASTING_LIFESPANS + ("scene",):
        return _rejected([f"terms_lifespan must be one of {', '.join(LASTING_LIFESPANS + ('scene',))}"])
    try:
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM conflicts WHERE conflict_id = ?", (conflict_id,)).fetchone()
            if not row or row["status"] != "open":
                return _rejected([f"conflict {conflict_id} is not open (a taken-out side can't concede after the fact)"])
            nodes = _conflict_nodes(row)[side]
            holder = next((n for n in nodes if n.get("character_id")), None)
            if holder:
                t = _create_tag(conn, row["campaign_id"], "character", holder["character_id"], terms_tag,
                                lifespan=terms_lifespan, origin="concede", enforce_growth=False)
            else:
                t = _create_tag(conn, row["campaign_id"], "scenario", row["scenario_id"],
                                f"{nodes[0]['name'] if nodes else 'Opposition'}: {terms_tag.strip()}",
                                lifespan=terms_lifespan, origin="concede")
            out = _close_conflict(conn, row, "conceded", (outcome or f"{side} conceded").strip())
            out["terms_tag"] = {"tag_id": t["tag_id"], "phrase": t["phrase"], "on": holder["name"] if holder else "scenario"}
            out["next"] = "the conceding side narrates how it ends (within the stakes); no further rolls for this conflict"
            return out
    except _TagReject as e:
        return _rejected(e.errors, hint=e.hint)


def db_resolve_pc_death(campaign_id: str, choice: str, tag_phrase: str = None, notes: str = None):
    """D13: the PLAYER's choice after a lethal taken-out. end | successor | near_death (tag_phrase required)."""
    choice = (choice or "").strip().lower()
    if choice not in PC_DEATH_CHOICES:
        return _rejected([f"choice must be one of {', '.join(PC_DEATH_CHOICES)}"])
    if choice == "near_death" and not str(tag_phrase or "").strip():
        return _rejected(["near_death needs tag_phrase - the permanent mark it leaves (\"Walks With a Cane\")"])
    try:
        with get_conn() as conn:
            pend = _death_pending(conn, campaign_id)
            if not pend:
                return _rejected(["no PC death is pending in this campaign"])
            res = json.loads(pend["result_json"])
            pc = res["pc_death"]["character_id"]
            name = _char_name(conn, pc)
            out = {"choice": choice, "character_id": pc, "name": name}
            if choice == "end":
                conn.execute("UPDATE campaigns SET status = 'ended' WHERE campaign_id = ?", (campaign_id,))
                out["next"] = "the campaign has ended - give it a closing narration"
            elif choice == "successor":
                conn.execute("UPDATE characters SET status = 'dead' WHERE character_id = ?", (pc,))
                _close_clocks(conn, "character", pc)
                carried = [f"{name}'s {r['kind']}: {r['phrase']}" for r in conn.execute(
                    "SELECT kind, phrase FROM tags WHERE scope = 'character' AND target_id = ? AND status = 'active' "
                    "AND kind IN ('goal', 'motive', 'nemesis')", (pc,))]
                sc = _active_scenario(conn, campaign_id)
                if sc and carried:
                    th = jl(conn.execute("SELECT plot_threads_json FROM scenarios WHERE scenario_id = ?",
                                         (sc,)).fetchone()[0], []) or []
                    th += [{"thread": c, "from": f"fallen PC {name}"} for c in carried]
                    conn.execute("UPDATE scenarios SET plot_threads_json = ? WHERE scenario_id = ?", (j(th), sc))
                out["threads_carried"] = carried
                out["threads_in"] = "the active scenario's plot_threads" if sc else "(no active scenario - add them at the next scenario(frame))"
                out["next"] = ("make the successor PC with the player (Session Zero character step: character(upsert) "
                               "entity_type pc with a full sheet)")
            else:
                t = _create_tag(conn, campaign_id, "character", pc, tag_phrase, lifespan="permanent", origin="harm",
                                enforce_growth=False)
                r = _refill_pc_resolve(conn, campaign_id)
                out["tag"] = {"tag_id": t["tag_id"], "phrase": t["phrase"]}
                out["pc_resolve"] = r and r["current"]
                out["next"] = "they live - narrate the near-death and what it cost"
            res["pc_death"].update({"pending": 0, "choice": choice, "notes": notes})
            conn.execute("UPDATE oracle_log SET result_json = ? WHERE log_id = ?", (j(res), pend["log_id"]))
            return out
    except _TagReject as e:
        return _rejected(e.errors, hint=e.hint)


# =================================================================================================
# Drop 5: proposals (D6, plan 1.8/1.9), Session Zero exemption, actor retirement gate
# =================================================================================================
# After Session Zero, a change to the campaign's ground rules - a core truth, the lethality level, or retiring a
# roster World Actor - is proposed on one turn and committed on a LATER one, after the player has seen it and
# agreed. begin_turn stamps campaigns.last_turn_at at the start of every turn, so "a later turn"
# is mechanical: commit is refused unless last_turn_at is newer than the proposal's created_at.

LETHALITY_LEVELS = ("off", "declared", "gritty")
PROPOSAL_KINDS = ("core_truth_add", "core_truth_edit", "core_truth_remove", "actor_retire", "lethality_change")
_TARGETED_KINDS = ("core_truth_edit", "core_truth_remove", "actor_retire")


def _session_zero_done(conn, campaign_id) -> bool:
    r = conn.execute("SELECT session_zero_done_at FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
    return bool(r and r["session_zero_done_at"])


def _parse_ts(s):
    """ISO (now_iso) or SQLite CURRENT_TIMESTAMP text -> aware UTC datetime, or None."""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _proposal_summary(conn, kind, target_id, payload, displaces_id=None):
    if kind == "core_truth_add":
        s = f"add core truth {payload.get('title')!r}: {payload.get('rule')}"
        if displaces_id:
            t = conn.execute("SELECT title FROM core_truths WHERE truth_id = ?", (displaces_id,)).fetchone()
            s += f" (replaces {t['title'] if t else displaces_id!r})"
        return s
    if kind in ("core_truth_edit", "core_truth_remove"):
        t = conn.execute("SELECT title FROM core_truths WHERE truth_id = ?", (target_id,)).fetchone()
        name = repr(t["title"]) if t else target_id
        if kind == "core_truth_remove":
            return f"remove core truth {name}"
        changed = ", ".join(f"{k} -> {payload[k]!r}" for k in ("title", "rule", "wrong_examples", "sort_order")
                            if k in payload)
        return f"edit core truth {name}: {changed}"
    if kind == "actor_retire":
        return f"retire {_char_name(conn, target_id)} from the World Actors roster ({payload.get('reason')})"
    return f"change lethality to {payload.get('lethality')}"


def _pending_proposals(conn, campaign_id):
    return [{"proposal_id": r["proposal_id"], "kind": r["kind"], "target_id": r["target_id"],
             "summary": _proposal_summary(conn, r["kind"], r["target_id"], jl(r["payload_json"], {}) or {},
                                          r["displaces_id"]),
             "created_at": r["created_at"]}
            for r in conn.execute("SELECT * FROM proposals WHERE campaign_id = ? AND status = 'pending' "
                                  "ORDER BY created_at", (campaign_id,)).fetchall()]


def _validate_proposal(conn, campaign_id, kind, target_id, payload, displaces_id, proposal_id=None):
    """Same checks the commit will face, run up front so a proposal the player agrees to can't then fail.
    Returns a list of errors."""
    errs = []
    if kind in ("core_truth_add", "core_truth_edit", "core_truth_remove"):
        rows = _ct_rows(conn, campaign_id)
        by_id = {r["truth_id"]: r for r in rows}
        if kind == "core_truth_add":
            title, rule = payload.get("title"), payload.get("rule")
            wrong = _coerce_json(payload.get("wrong_examples")) or []
            errs += _ct_validate(title, rule, wrong)
            if any(r["title"].strip().lower() == str(title or "").strip().lower() for r in rows):
                errs.append(f"a core truth is already titled {title!r} - propose core_truth_edit instead")
            if displaces_id and displaces_id not in by_id:
                errs.append(f"displaces_id {displaces_id} isn't a core truth in this campaign")
            if len(rows) >= MAX_CORE_TRUTHS and not displaces_id:
                errs.append(f"the campaign is at the {MAX_CORE_TRUTHS}-truth cap - pass displaces_id (the truth this "
                            "one replaces): " + "; ".join(f"{r['truth_id']} {r['title']!r}" for r in rows))
        else:
            cur = by_id.get(target_id)
            if not cur:
                errs.append(f"target_id {target_id!r} isn't a core truth in this campaign - core_truth(list) shows ids")
            elif kind == "core_truth_edit":
                keys = [k for k in ("title", "rule", "wrong_examples", "sort_order") if k in payload]
                if not keys:
                    errs.append("core_truth_edit payload needs at least one of title, rule, wrong_examples, sort_order")
                new_title = payload.get("title", cur["title"])
                wrong = payload.get("wrong_examples", cur["wrong_examples"])
                errs += _ct_validate(new_title, payload.get("rule", cur["rule"]), _coerce_json(wrong) or [])
                if any(r["title"].strip().lower() == str(new_title or "").strip().lower() and r["truth_id"] != target_id
                       for r in rows):
                    errs.append(f"another core truth is already titled {new_title!r}")
    elif kind == "actor_retire":
        a = conn.execute("SELECT state FROM world_actors WHERE character_id = ? AND campaign_id = ?",
                         (target_id or "", campaign_id)).fetchone()
        if not a:
            errs.append(f"target_id {target_id!r} isn't on the World Actors roster (plain NPCs need no sign-off)")
        elif a["state"] == "retired":
            errs.append(f"{_char_name(conn, target_id)} is already retired")
        if not str(payload.get("reason") or "").strip():
            errs.append("actor_retire payload needs reason (killed, absorbed, disbanded, ...)")
    elif kind == "lethality_change":
        lv = payload.get("lethality")
        cur = conn.execute("SELECT lethality FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
        if lv not in LETHALITY_LEVELS:
            errs.append(f"lethality_change payload needs lethality one of {', '.join(LETHALITY_LEVELS)}")
        elif cur and cur["lethality"] == lv:
            errs.append(f"lethality is already {lv}")
        live = _open_conflict(conn, campaign_id)
        if lv == "off" and live and live["lethal"]:
            errs.append("a lethal conflict is open - end it before turning lethality off")
    # one live proposal per thing being changed
    dup_sql = "SELECT proposal_id FROM proposals WHERE campaign_id = ? AND status = 'pending' AND kind = ?"
    args = [campaign_id, kind]
    if kind in _TARGETED_KINDS:
        dup_sql += " AND target_id = ?"
        args.append(target_id)
    elif kind == "core_truth_add":
        dup_sql += " AND lower(json_extract(payload_json, '$.title')) = lower(?)"
        args.append(str(payload.get("title") or ""))
    if proposal_id:
        dup_sql += " AND proposal_id != ?"
        args.append(proposal_id)
    dup = conn.execute(dup_sql, args).fetchone()
    if dup:
        errs.append(f"proposal {dup['proposal_id']} already covers this - commit or withdraw it first")
    return errs


def db_propose_change(campaign_id: str, kind: str, payload: dict = None, rationale: str = None,
                      target_id: str = None, displaces_id: str = None):
    """Drop 5 (D6): propose a change to the campaign's ground rules. kind:
      core_truth_add     payload {title, rule, wrong_examples?}; at the cap pass displaces_id (the truth it replaces)
      core_truth_edit    target_id = truth_id; payload with any of title, rule, wrong_examples, sort_order
      core_truth_remove  target_id = truth_id
      actor_retire       target_id = roster actor's character_id (or its exact name); payload {reason}
      lethality_change   payload {lethality: off|declared|gritty}
    Show the player exactly what would change; change(commit) on a LATER turn once they agree."""
    payload = _coerce_json(payload) or {}
    if not isinstance(payload, dict):
        return _rejected(["payload must be an object"])
    if kind not in PROPOSAL_KINDS:
        return _rejected([f"kind must be one of {', '.join(PROPOSAL_KINDS)} (got {kind!r})"])
    if not str(rationale or "").strip():
        return _rejected(["rationale is required - one line on why, in terms the player will see"])
    with get_conn() as conn:
        camp = conn.execute("SELECT status FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
        if not camp:
            return _rejected([f"no campaign {campaign_id}"])
        if camp["status"] == "ended":
            return _rejected(["this campaign has ended"])
        if kind == "actor_retire" and target_id:
            target_id = _resolve_char_ref(conn, campaign_id, target_id) or target_id
        if kind not in _TARGETED_KINDS and target_id:
            return _rejected([f"{kind} takes no target_id"])
        if kind in _TARGETED_KINDS and not target_id:
            return _rejected([f"{kind} needs target_id"])
        if displaces_id and kind != "core_truth_add":
            return _rejected(["displaces_id only applies to core_truth_add"])
        errs = _validate_proposal(conn, campaign_id, kind, target_id, payload, displaces_id)
        if errs:
            return _rejected(errs)
        pid = new_id("prop")
        conn.execute("INSERT INTO proposals (proposal_id, campaign_id, kind, target_id, payload_json, displaces_id, "
                     "rationale, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                     (pid, campaign_id, kind, target_id, j(payload), displaces_id, rationale.strip(), now_iso()))
        summary = _proposal_summary(conn, kind, target_id, payload, displaces_id)
        out = {"proposal_id": pid, "kind": kind, "status": "pending", "summary": summary,
               "rationale": rationale.strip(),
               "next": "Show the player this change in plain words and ask. change(commit) only on a LATER turn "
                       "once they agree (same-turn commits are refused); change(withdraw) if they decline."}
        if not _session_zero_done(conn, campaign_id) and kind.startswith("core_truth"):
            out["note"] = "Session Zero is still open - core_truth(upsert) / core_truth(remove) work directly too"
        return out


def db_commit_change(proposal_id: str):
    """Apply a pending proposal. Refused unless a new player turn has begun since it was proposed
    (campaigns.last_turn_at, stamped by begin_turn, newer than the proposal)."""
    with get_conn() as conn:
        p = conn.execute("SELECT * FROM proposals WHERE proposal_id = ?", (proposal_id,)).fetchone()
        if not p:
            return _rejected([f"no proposal {proposal_id}"])
        p = dict(p)
        if p["status"] != "pending":
            return _rejected([f"proposal {proposal_id} is already {p['status']}"])
        camp = conn.execute("SELECT status, last_turn_at FROM campaigns WHERE campaign_id = ?",
                            (p["campaign_id"],)).fetchone()
        if camp["status"] == "ended":
            return _rejected(["this campaign has ended"])
        last, made = _parse_ts(camp["last_turn_at"]), _parse_ts(p["created_at"])
        if not last or not made or last <= made:
            return _rejected(["same turn as the proposal - the player has to see it and answer first. Commit on "
                              "a later turn (begin_turn at the start of each turn marks a new turn)."])
        payload = jl(p["payload_json"], {}) or {}
        errs = _validate_proposal(conn, p["campaign_id"], p["kind"], p["target_id"], payload, p["displaces_id"],
                                  proposal_id=proposal_id)
        if errs:
            return _rejected(errs, hint="the campaign changed since the proposal - change(withdraw) it and propose "
                                        "again if it still makes sense")
        summary = _proposal_summary(conn, p["kind"], p["target_id"], payload, p["displaces_id"])
    kind, cid = p["kind"], p["campaign_id"]
    # apply (each call is its own transaction; validation above means these don't fail on shape)
    if kind == "core_truth_add":
        if p["displaces_id"]:
            res = db_remove_core_truth(p["displaces_id"], _via_proposal=True)
            if res.get("rejected"):
                return res
        res = db_upsert_core_truth(cid, payload.get("title"), payload.get("rule"), payload.get("wrong_examples"),
                                   sort_order=payload.get("sort_order"), _via_proposal=True)
    elif kind == "core_truth_edit":
        res = db_upsert_core_truth(cid, payload.get("title"), payload.get("rule"), payload.get("wrong_examples"),
                                   truth_id=p["target_id"], sort_order=payload.get("sort_order"), _via_proposal=True)
    elif kind == "core_truth_remove":
        res = db_remove_core_truth(p["target_id"], _via_proposal=True)
    elif kind == "actor_retire":
        try:
            res = _upsert_world_actor(cid, {"character_id": p["target_id"], "state": "retired",
                                            "reason": payload.get("reason")}, via_proposal=True)
        except _TagReject as e:
            res = _rejected(e.errors, hint=e.hint)
    else:
        with get_conn() as conn:
            conn.execute("UPDATE campaigns SET lethality = ? WHERE campaign_id = ?", (payload["lethality"], cid))
        res = {"lethality": payload["lethality"]}
    if res.get("rejected"):
        return res
    with get_conn() as conn:
        conn.execute("UPDATE proposals SET status = 'committed', resolved_at = ? WHERE proposal_id = ?",
                     (now_iso(), proposal_id))
    return {"proposal_id": proposal_id, "status": "committed", "kind": kind, "summary": summary, "applied": res}


def db_withdraw_change(proposal_id: str, reason: str = None):
    """Drop a pending proposal (the player declined, or events overtook it)."""
    with get_conn() as conn:
        p = conn.execute("SELECT status, kind, target_id, payload_json, displaces_id FROM proposals "
                         "WHERE proposal_id = ?", (proposal_id,)).fetchone()
        if not p:
            return _rejected([f"no proposal {proposal_id}"])
        if p["status"] != "pending":
            return _rejected([f"proposal {proposal_id} is already {p['status']}"])
        conn.execute("UPDATE proposals SET status = 'withdrawn', resolved_at = ?, rationale = rationale || ? "
                     "WHERE proposal_id = ?",
                     (now_iso(), f" | withdrawn: {reason.strip()}" if str(reason or "").strip() else "", proposal_id))
        summary = _proposal_summary(conn, p["kind"], p["target_id"], jl(p["payload_json"], {}) or {}, p["displaces_id"])
    return {"proposal_id": proposal_id, "status": "withdrawn", "summary": summary}


def db_complete_session_zero(campaign_id: str, lethality: str = None):
    """Close Session Zero explicitly (the first arc(create) also closes it). From here on core truths,
    lethality and roster retirements change only via change(propose) -> change(commit)."""
    if lethality is not None and lethality not in LETHALITY_LEVELS:
        return _rejected([f"lethality must be one of {', '.join(LETHALITY_LEVELS)} (got {lethality!r})"])
    with get_conn() as conn:
        camp = conn.execute("SELECT * FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
        if not camp:
            return _rejected([f"no campaign {campaign_id}"])
        if camp["session_zero_done_at"]:
            return _rejected([f"Session Zero already closed at {camp['session_zero_done_at']}"],
                             hint="lethality changes now go through change(propose, kind=lethality_change)")
        stamp = now_iso()
        conn.execute("UPDATE campaigns SET session_zero_done_at = ?, lethality = COALESCE(?, lethality) "
                     "WHERE campaign_id = ?", (stamp, lethality, campaign_id))
        warnings = []
        if not _pc_id(conn, campaign_id):
            warnings.append("no PC yet - create one with character(upsert) (entity_type pc) before play")
        n_truths = conn.execute("SELECT COUNT(*) FROM core_truths WHERE campaign_id = ?", (campaign_id,)).fetchone()[0]
        if not n_truths:
            warnings.append("no core truths were set - from now on each one needs change(propose) + a later commit")
        lv = conn.execute("SELECT lethality FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()[0]
    out = {"campaign_id": campaign_id, "session_zero_done_at": stamp, "lethality": lv, "core_truths": n_truths}
    if warnings:
        out["warnings"] = warnings
    return out


# ----------------------------------------------------------------------------------------------
# v12: SCENARIO STORIES + CAMPAIGN BOOK (Morgan 2026-12-17). A resolved scenario's turn log becomes a short
# story, written by the GM in a fresh chat (skill facet-storyteller), saved here in versions. The book is
# assembled by the engine from saved text (never retyped), delivered by a signed download link served by
# dl.py on its own listener - never on the MCP port.
# ----------------------------------------------------------------------------------------------

_FINISHED = ("completed", "failed")
STORY_SCENES_PER_PART = 8
DL_TTL_SECONDS = 24 * 3600
_DL_SIG_BYTES = 16


def _story_words(body: str) -> int:
    n = 0
    for line in (body or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or re.fullmatch(r"(\*\s*){3,}|(-\s*){3,}|(_\s*){3,}", s):
            continue
        n += len(re.findall(r"[\w'\u2019-]+", s))
    return n


def _norm_text(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().strip(".!?;:,").casefold()


def _campaign_scenarios(conn, campaign_id):
    return [row_to_dict(r) for r in conn.execute(
        "SELECT s.scenario_id, s.arc_id, s.title, s.status, s.rowid AS _ord FROM scenarios s JOIN arcs a ON a.arc_id = s.arc_id "
        "WHERE a.campaign_id = ? ORDER BY s.created_at, s.rowid", (campaign_id,))]


def _find_story_scenario(conn, campaign_id, ref):
    """-> (scenario row dict, None) or (None, rejection). ref = None (latest finished) | scenario_id | title."""
    if not conn.execute("SELECT 1 FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone():
        return None, _rejected([f"campaign {campaign_id} not found"])
    allsc = _campaign_scenarios(conn, campaign_id)
    finished = [s for s in allsc if s["status"] in _FINISHED]
    if ref is None or not str(ref).strip():
        if not finished:
            return None, _rejected(["no finished scenario in this campaign yet - a story is written after scenario(resolve)"])
        return finished[-1], None
    ref = str(ref).strip()
    hit = [s for s in allsc if s["scenario_id"] == ref] or [s for s in allsc if s["title"].casefold() == ref.casefold()]
    if not hit:
        hit = [s for s in allsc if ref.casefold() in s["title"].casefold()]
        if len(hit) > 1:
            return None, _rejected([f"'{ref}' matches more than one scenario: " + "; ".join(s["title"] for s in hit)],
                                   hint="ask the player which one, then pass its full title or scenario_id")
    if not hit:
        return None, _rejected([f"no scenario matching '{ref}' in this campaign"],
                               hint="finished scenarios: " + ("; ".join(s["title"] for s in finished) or "none yet"))
    sc = hit[0]
    if sc["status"] not in _FINISHED:
        return None, _rejected([f"'{sc['title']}' is not finished yet - stories are written after scenario(resolve)"])
    return sc, None


def _story_secrets(conn, scenario_id):
    """-> (may_use [truth], hint_only [(reveal_id, truth)]). Dropped secrets are left out entirely."""
    row = conn.execute("SELECT reveals_json, retrospective_json FROM scenarios WHERE scenario_id = ?", (scenario_id,)).fetchone()
    reveals = [r for r in (jl(row["reveals_json"], []) or []) if isinstance(r, dict)] if row else []
    retro = (jl(row["retrospective_json"], {}) or {}) if row else {}
    disp = {str(s.get("reveal_id")): s.get("disposition") for s in (retro.get("secrets") or []) if isinstance(s, dict)}
    may, hint = [], []
    for r in reveals:
        truth = _secret_truth(r)
        if not truth:
            continue
        if _is_revealed(r):
            may.append(truth)
        elif disp.get(str(r.get("reveal_id"))) in ("carried_forward", "promoted_to_arc"):
            hint.append((str(r.get("reveal_id")), truth))
    return may, hint


def _public_tags(conn, target_id, hidden=False):
    return [f"{r['phrase']} ({r['kind']})" for r in conn.execute(
        "SELECT phrase, kind FROM tags WHERE target_id = ? AND is_hidden = ? AND status = 'active' "
        "AND COALESCE(origin, '') NOT IN ('relationship', 'stance') ORDER BY created_at, rowid", (target_id, 1 if hidden else 0))]


def _story_rows(conn, scenario_id):
    return [row_to_dict(r) for r in conn.execute(
        "SELECT * FROM scenario_stories WHERE scenario_id = ? ORDER BY version", (scenario_id,))]


def _current_story(conn, scenario_id, version=None):
    rows = [r for r in _story_rows(conn, scenario_id) if r["status"] == "complete"]
    if version is not None:
        rows = [r for r in rows if r["version"] == int(version)]
    return rows[-1] if rows else None


def _download_secret() -> bytes:
    env = os.environ.get("FACET_DL_SECRET")
    if env:
        return env.encode()
    path = os.path.join(os.path.dirname(DB_PATH), ".download_secret")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(_secrets.token_hex(32))
    except FileExistsError:
        pass
    with open(path) as f:
        return f.read().strip().encode()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign_download(payload: dict, ttl: int = DL_TTL_SECONDS) -> str:
    """Token = b64(json payload + player + expiry) . b64(HMAC-SHA256 truncated). The player comes from the request
    that asked for the link, so the download app opens THAT player's DB and nobody else's."""
    body = {**payload, "u": _current_user_id.get() or "", "e": int(_time.time()) + int(ttl)}
    raw = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True).encode())
    sig = hmac.new(_download_secret(), raw.encode(), hashlib.sha256).digest()[:_DL_SIG_BYTES]
    return f"{raw}.{_b64(sig)}"


def _verify_download(token: str):
    try:
        raw, sig = str(token).split(".")
        want = hmac.new(_download_secret(), raw.encode(), hashlib.sha256).digest()[:_DL_SIG_BYTES]
        if not hmac.compare_digest(want, _unb64(sig)):
            return None
        body = json.loads(_unb64(raw))
        if not isinstance(body, dict) or int(body.get("e", 0)) < _time.time():
            return None
        return body
    except Exception:
        return None


# Local (stdio) mode: stories and the book are written as .md files here instead of served by link.
# Set by server.py at startup; None = HTTP mode (signed download links).
STORY_DIR = None


def _export_slug(s) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").casefold()).strip("-")[:80] or "story"


def _render_export(payload: dict):
    """-> (campaign_title, filename, markdown) or None, for a story ({k: story, s, v}) or the book ({k: book, c}).
    Shared by the download listener (HTTP mode) and the file writer (local mode)."""
    kind = payload.get("k")
    if kind == "story":
        sid = str(payload.get("s", ""))
        with get_conn() as conn:   # read the row directly - db_get_scenario_story calls back into _download_fields
            cur = _current_story(conn, sid, payload.get("v"))
            row = conn.execute("SELECT c.title FROM scenarios s JOIN arcs a ON a.arc_id = s.arc_id "
                               "JOIN campaigns c ON c.campaign_id = a.campaign_id WHERE s.scenario_id = ?", (sid,)).fetchone()
        if not cur:
            return None
        return (row["title"] if row else ""), f"{_export_slug(cur['title'])}-v{cur['version']}.md", cur["body_markdown"]
    if kind == "book":
        cid = str(payload.get("c", ""))
        md = _book_markdown(cid)
        if not md:
            return None
        title = md.splitlines()[0].lstrip("# ").strip()
        return title, f"{_export_slug(title)}.md", md
    return None


def _write_export(payload: dict) -> dict:
    got = _render_export(payload)
    if not got:
        return {"download_note": "nothing to save yet"}
    camp_title, filename, md = got
    folder = os.path.join(STORY_DIR, _export_slug(camp_title) if camp_title else "campaign")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, filename)
    with open(path, "w", encoding="utf-8") as f:
        f.write(md)
    return {"file_path": path,
            "download_note": f"saved to {path} - tell the player where it is; never retype the story"}


def _download_fields(payload: dict) -> dict:
    if STORY_DIR:
        return _write_export(payload)
    base = os.environ.get("FACET_PUBLIC_URL", "").strip().rstrip("/")
    if not base:
        return {"download_note": "download links are off on this server (FACET_PUBLIC_URL not set) - the text is "
                                 "only in chat"}
    return {"download_url": f"{base}/dl/{_sign_download(payload)}",
            "download_note": f"link works for {DL_TTL_SECONDS // 3600} hours; post it as-is - never retype the story"}


def db_get_story_source(campaign_id: str, scenario: str = None, from_scene: int = None, to_scene: int = None):
    """Everything a story of one finished scenario may draw on, in play order. scenario = scenario_id or title
    (default: the most recently finished). from_scene/to_scene (1-based, inclusive) narrow the scenes for a story
    written in parts; scene_count is always the total."""
    with get_conn() as conn:
        sc, err = _find_story_scenario(conn, campaign_id, scenario)
        if err:
            return err
        sid = sc["scenario_id"]
        row = row_to_dict(conn.execute("SELECT * FROM scenarios WHERE scenario_id = ?", (sid,)).fetchone())
        camp = row_to_dict(conn.execute("SELECT title, genre_tone FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone())
        retro = jl(row["retrospective_json"], {}) or {}
        pc = conn.execute("SELECT character_id, name FROM characters WHERE campaign_id = ? AND entity_type = 'pc' "
                          "ORDER BY created_at, rowid LIMIT 1", (campaign_id,)).fetchone()
        pc_id = pc["character_id"] if pc else None
        names = {r["character_id"]: r["name"] for r in conn.execute(
            "SELECT character_id, name FROM characters WHERE campaign_id = ?", (campaign_id,))}
        scenes, warnings, cast_ids, chars = [], [], [], 0
        for n, s in enumerate(conn.execute("SELECT * FROM scenes WHERE scenario_id = ? ORDER BY created_at, rowid",
                                           (sid,)).fetchall(), start=1):
            s = row_to_dict(s)
            present = [r[0] for r in conn.execute("SELECT character_id FROM scene_npcs WHERE scene_id = ?", (s["scene_id"],))]
            for cid in present + ([s["focus_actor_id"]] if s.get("focus_actor_id") else []):
                if cid and cid != pc_id and cid not in cast_ids:
                    cast_ids.append(cid)
            if from_scene and n < int(from_scene) or to_scene and n > int(to_scene):
                continue
            loc = conn.execute("SELECT name FROM locations WHERE location_id = ?", (s["location_id"],)).fetchone() \
                if s.get("location_id") else None
            turns = [{"turn": r["turn_number"], "player_input": r["player_input"], "narrative_text": r["narrative_text"]}
                     for r in conn.execute("SELECT turn_number, player_input, narrative_text FROM story_events WHERE "
                                           "scene_id = ? ORDER BY turn_number, timestamp, rowid", (s["scene_id"],))]
            chars += sum(len(t["narrative_text"] or "") + len(t["player_input"] or "") for t in turns)
            out = {"n": n, "scene_id": s["scene_id"], "scene_type": s.get("scene_type"),
                   "location": loc[0] if loc else None, "dramatic_question": s.get("dramatic_question"),
                   "question_status": s.get("question_status"), "scene_summary": s.get("scene_summary"),
                   "present": [names.get(c, c) for c in present if c != pc_id], "turns": turns}
            if s.get("scene_type") == "meanwhile" and s.get("focus_actor_id"):
                out["meanwhile_focus"] = names.get(s["focus_actor_id"])
            if not turns:
                out["no_logged_turns"] = True
                warnings.append(f"scene {n} has no logged turns - write it from its scene_summary, briefly")
            scenes.append(out)
        total = conn.execute("SELECT COUNT(*) FROM scenes WHERE scenario_id = ?", (sid,)).fetchone()[0]
        cast = [{"name": names.get(c, c), "tags": _public_tags(conn, c), "private_tags": _public_tags(conn, c, hidden=True)}
                for c in cast_ids]
        may, hint = _story_secrets(conn, sid)
        cur = _current_story(conn, sid)
        versions = [r["version"] for r in _story_rows(conn, sid) if r["status"] == "complete"]
    parts = max(1, math.ceil(total / STORY_SCENES_PER_PART))
    return {"campaign": camp, "pc": {"name": pc["name"] if pc else None,
                                     "tags": _public_tags_safe(pc_id)},
            "scenario": {"scenario_id": sid, "title": row["title"], "inciting_incident": row["inciting_incident"],
                         "dramatic_question": row["dramatic_question"], "outcome": row["status"],
                         "scenario_summary": row["scenario_summary"], "stakes": jl(row["stakes_json"], None),
                         "stakes_outcome": retro.get("stakes_outcome")},
            "scene_count": total, "scenes": scenes, "cast": cast,
            "cast_note": "private_tags may shade how someone is written - never state them",
            "secrets": {"may_use": may, "hint_only": [t for _, t in hint],
                        "rule": "may_use came out in play - fair game. hint_only never came out and still matters: "
                                "foreshadow at most, never state or confirm."},
            "existing_story": ({"version": cur["version"], "title": cur["title"], "word_count": cur["word_count"],
                                "created_at": cur["created_at"], "versions": versions} if cur else None),
            "source_chars": chars, "suggested_parts": parts,
            "warnings": warnings,
            "next_step": ("write the story per facet-storyteller (third person past, the PC by name, same events and "
                          "outcomes, nothing invented), story(save), then show it"
                          + (f"; {total} scenes - write it in {parts} parts (from_scene/to_scene), saving each part"
                             if parts > 1 else ""))}


def _public_tags_safe(target_id):
    if not target_id:
        return []
    with get_conn() as conn:
        return _public_tags(conn, target_id)


def db_save_scenario_story(scenario_id: str, title: str, body_markdown: str, part: int = 1, of_parts: int = 1):
    """Save a story of a finished scenario. part 1 starts a NEW version (any unfinished multi-part draft of this
    scenario is abandoned); parts 2..of_parts append to it in order. The newest complete version is current."""
    title, body = str(title or "").strip(), str(body_markdown or "").strip()
    try:
        part, of_parts = int(part or 1), int(of_parts or 1)
    except (TypeError, ValueError):
        return _rejected(["part and of_parts must be whole numbers"])
    errors = []
    if not title:
        errors.append("title is required")
    if not body:
        errors.append("body_markdown is empty")
    if of_parts < 1 or not 1 <= part <= of_parts:
        errors.append(f"part {part} of {of_parts} is out of range")
    if errors:
        return _rejected(errors)
    warnings = []
    with get_conn() as conn:
        sc = row_to_dict(conn.execute("SELECT s.scenario_id, s.title, s.status, a.campaign_id FROM scenarios s JOIN arcs a "
                                      "ON a.arc_id = s.arc_id WHERE s.scenario_id = ?", (scenario_id,)).fetchone())
        if not sc:
            return _rejected([f"scenario {scenario_id} not found"])
        if sc["status"] not in _FINISHED:
            return _rejected([f"'{sc['title']}' is not finished yet - stories are written after scenario(resolve)"])
        draft = conn.execute("SELECT * FROM scenario_stories WHERE scenario_id = ? AND status = 'in_progress' "
                             "ORDER BY version DESC LIMIT 1", (scenario_id,)).fetchone()
        now = now_iso()
        if part == 1:
            if draft:
                conn.execute("UPDATE scenario_stories SET status = 'abandoned', updated_at = ? WHERE story_id = ?",
                             (now, draft["story_id"]))
                warnings.append(f"unfinished draft v{draft['version']} ({draft['parts_received']}/{draft['parts_total']} "
                                "parts) was dropped")
            if not body.startswith("# "):
                body = f"# {title}\n\n{body}"
            version = (conn.execute("SELECT MAX(version) FROM scenario_stories WHERE scenario_id = ?",
                                    (scenario_id,)).fetchone()[0] or 0) + 1
            story_id = new_id("story")
            received, status = 1, ("complete" if of_parts == 1 else "in_progress")
            conn.execute("INSERT INTO scenario_stories (story_id, campaign_id, scenario_id, version, title, body_markdown, "
                         "word_count, parts_total, parts_received, status, created_at, updated_at) VALUES "
                         "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (story_id, sc["campaign_id"], scenario_id, version, title, body, _story_words(body), of_parts,
                          received, status, now, now))
        else:
            if not draft:
                return _rejected([f"no multi-part draft in progress for '{sc['title']}' - save part 1 first"])
            if draft["parts_total"] != of_parts:
                return _rejected([f"the draft in progress is {draft['parts_total']} parts, not {of_parts}"])
            if part != draft["parts_received"] + 1:
                return _rejected([f"expected part {draft['parts_received'] + 1} of {of_parts}, got part {part}"])
            body = draft["body_markdown"].rstrip() + "\n\n" + body
            story_id, version, title = draft["story_id"], draft["version"], draft["title"]
            received = part
            status = "complete" if part == of_parts else "in_progress"
            conn.execute("UPDATE scenario_stories SET body_markdown = ?, word_count = ?, parts_received = ?, status = ?, "
                         "updated_at = ? WHERE story_id = ?", (body, _story_words(body), received, status, now, story_id))
        _, hint = _story_secrets(conn, scenario_id)
    nb = _norm_text(body)
    for rid, truth in hint:
        if _norm_text(truth) and _norm_text(truth) in nb:
            warnings.append(f"hint_only secret {rid} appears word for word - the player never learned it; foreshadow "
                            "at most. Rewrite that passage and save again.")
    out = {"story_id": story_id, "scenario_id": scenario_id, "version": version, "title": title, "status": status,
           "parts_received": received, "parts_total": of_parts, "word_count": _story_words(body), "warnings": warnings}
    if status == "complete":
        out.update(_download_fields({"k": "story", "s": scenario_id, "v": version}))
        out["next_step"] = "show the story (the full text, as saved), then offer the download link"
    else:
        out["next_step"] = f"write part {received + 1} of {of_parts} and save it with part={received + 1}"
    return out


def db_get_scenario_story(scenario_id: str, version: int = None):
    with get_conn() as conn:
        sc = conn.execute("SELECT title FROM scenarios WHERE scenario_id = ?", (scenario_id,)).fetchone()
        if not sc:
            return _rejected([f"scenario {scenario_id} not found"])
        rows = _story_rows(conn, scenario_id)
    done = [r for r in rows if r["status"] == "complete"]
    draft = next((r for r in reversed(rows) if r["status"] == "in_progress"), None)
    extra = {"in_progress": {"version": draft["version"], "parts_received": draft["parts_received"],
                             "parts_total": draft["parts_total"]}} if draft else {}
    if version is not None:
        pick = [r for r in done if r["version"] == int(version)]
        if not pick:
            return _rejected([f"no saved version {version} of '{sc['title']}'"],
                             hint="versions: " + (", ".join(str(r["version"]) for r in done) or "none"))
        cur = pick[0]
    elif done:
        cur = done[-1]
    else:
        return {"has_story": False, "scenario_id": scenario_id, "scenario_title": sc["title"], **extra}
    return {"has_story": True, "scenario_id": scenario_id, "scenario_title": sc["title"], "version": cur["version"],
            "title": cur["title"], "body_markdown": cur["body_markdown"], "word_count": cur["word_count"],
            "created_at": cur["created_at"], "versions": [r["version"] for r in done], **extra,
            **_download_fields({"k": "story", "s": scenario_id, "v": cur["version"]})}


def db_list_scenario_stories(campaign_id: str):
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone():
            return _rejected([f"campaign {campaign_id} not found"])
        allsc = _campaign_scenarios(conn, campaign_id)
        out = []
        for s in [s for s in allsc if s["status"] in _FINISHED]:
            cur = _current_story(conn, s["scenario_id"])
            n = len([r for r in _story_rows(conn, s["scenario_id"]) if r["status"] == "complete"])
            out.append({"scenario_id": s["scenario_id"], "title": s["title"], "outcome": s["status"],
                        "story_version": cur["version"] if cur else None, "story_title": cur["title"] if cur else None,
                        "word_count": cur["word_count"] if cur else 0, "versions": n})
    return {"campaign_id": campaign_id, "scenarios": out,
            "unfinished": [s["title"] for s in allsc if s["status"] not in _FINISHED]}


def _book_parts(conn, campaign_id):
    chapters, missing = [], []
    for s in [s for s in _campaign_scenarios(conn, campaign_id) if s["status"] in _FINISHED]:
        cur = _current_story(conn, s["scenario_id"])
        if cur:
            chapters.append((s, cur))
        else:
            missing.append(s["title"])
    return chapters, missing


def _strip_h1(body: str) -> str:
    lines = (body or "").lstrip().splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    return "\n".join(lines).strip()


def _book_markdown(campaign_id: str):
    with get_conn() as conn:
        camp = conn.execute("SELECT title FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
        if not camp:
            return None
        chapters, _missing = _book_parts(conn, campaign_id)
        pc = conn.execute("SELECT name FROM characters WHERE campaign_id = ? AND entity_type = 'pc' "
                          "ORDER BY created_at, rowid LIMIT 1", (campaign_id,)).fetchone()
    if not chapters:
        return None
    out = [f"# {camp['title']}", ""]
    if pc:
        out += [f"*The story of {pc['name']}*", ""]
    out += ["## Contents", ""] + [f"{i}. {c['title']}" for i, (_s, c) in enumerate(chapters, 1)] + ["", "---", ""]
    for i, (_s, c) in enumerate(chapters, 1):
        out += [f"## Chapter {i}: {c['title']}", "", _strip_h1(c["body_markdown"]), "", "---", ""]
    return "\n".join(out).rstrip("\n -") + "\n"


def db_build_campaign_book(campaign_id: str):
    with get_conn() as conn:
        camp = conn.execute("SELECT title FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
        if not camp:
            return _rejected([f"campaign {campaign_id} not found"])
        chapters, missing = _book_parts(conn, campaign_id)
    out = {"campaign_id": campaign_id, "book_title": camp["title"],
           "chapters": [{"n": i, "scenario_id": s["scenario_id"], "title": c["title"], "scenario_title": s["title"],
                         "version": c["version"], "word_count": c["word_count"]} for i, (s, c) in enumerate(chapters, 1)],
           "missing": missing, "total_words": sum(c["word_count"] for _s, c in chapters)}
    if not chapters:
        out["next_step"] = "no stories saved yet - offer to write one (story(source)) before making a book"
        return out
    out.update(_download_fields({"k": "book", "c": campaign_id}))
    out["next_step"] = ("post the chapter list and the download link" + (
        "; these finished scenarios have no story yet: " + "; ".join(missing) + " - offer to write them first, or "
        "leave them out" if missing else ""))
    return out
