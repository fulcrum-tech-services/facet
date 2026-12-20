# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp[cli]>=1.30,<2"]
# ///
"""Facet MCP server.

Two ways to run the same engine:

    uv run --script server.py         # local mode (default): stdio, for Claude Code / Cowork (the plugin)
    python3 server.py --http          # HTTP mode: streamable-http on 0.0.0.0:8813 + download listener (LibreChat)

Local mode keeps one database in the player's data folder (FACET_DATA_DIR overrides; FACET_DB_PATH
overrides the file) and writes stories/the book as .md files (FACET_STORY_DIR overrides). HTTP mode keeps
./data/facet.db, per-player DBs by the x-librechat-user-id header, and signed download links.
The database is created from schema.sql on first start.
"""
import inspect
import os
import sys
import typing
from typing import Any, Literal, Optional

HTTP_MODE = __name__ == "__main__" and "--http" in sys.argv[1:]
LOCAL_MODE = __name__ == "__main__" and not HTTP_MODE


# Settings were named SOLORPG_* before the project was renamed Facet; the old names still work.
for _k in [k for k in os.environ if k.startswith("SOLORPG_")]:
    os.environ.setdefault("FACET_" + _k[len("SOLORPG_"):], os.environ[_k])


def local_data_dir() -> str:
    """Where a local (plugin) install keeps its database: the OS's per-user app-data folder. Deliberately NOT
    the plugin's own data folder - Claude Code deletes that on uninstall, which would delete the campaigns."""
    if os.environ.get("FACET_DATA_DIR"):
        return os.environ["FACET_DATA_DIR"]
    home = os.path.expanduser("~")
    if sys.platform.startswith("win"):
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "facet-rpg")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", "facet-rpg")
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"), "facet-rpg")


def local_story_dir() -> str:
    if os.environ.get("FACET_STORY_DIR"):
        return os.environ["FACET_STORY_DIR"]
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    return os.path.join(docs, "Facet") if os.path.isdir(docs) else os.path.join(local_data_dir(), "stories")


if LOCAL_MODE and not os.environ.get("FACET_DB_PATH"):
    os.makedirs(local_data_dir(), exist_ok=True)
    os.environ["FACET_DB_PATH"] = os.path.join(local_data_dir(), "facet.db")

from mcp.server.fastmcp import FastMCP  # noqa: E402

import db  # noqa: E402

db.init_db()
if LOCAL_MODE:
    db.STORY_DIR = local_story_dir()

PORT = int(os.environ.get("FACET_PORT", "8813"))
mcp = FastMCP("facet", host="0.0.0.0", port=PORT)


# --- Oracle -----------------------------------------------------------



def roll_table(campaign_id: str, trigger_event: Optional[str] = None, category: Optional[str] = None,
               location_id: Optional[str] = None, scene_id: Optional[str] = None) -> dict:
    """Implements oracle_table(roll); documented on that tool."""
    return db.db_roll_table(campaign_id, location_id, trigger_event, category, scene_id)


def upsert_world_actor(campaign_id: str, actor: dict) -> dict:
    """Implements world_actor(upsert); documented on that tool."""
    return db.db_upsert_world_actor(campaign_id, actor)


def list_world_actors(campaign_id: str, state: Optional[str] = None, character_id: Optional[str] = None) -> dict:
    """Implements world_actor(list); documented on that tool."""
    return db.db_list_world_actors(campaign_id, state, character_id)


def set_world_settings(campaign_id: str, settings: Optional[dict] = None) -> dict:
    """Implements campaign(world_settings); documented on that tool."""
    return db.db_set_world_settings(campaign_id, settings)


def record_actor_action(campaign_id: str, character_id: str, summary: str, event_id: Optional[str] = None,
                        clock_delta: int = 0, current_move: Optional[str] = None, secrets: Optional[list] = None,
                        downgrade_to_hint: bool = False) -> dict:
    """Implements world_actor(record_action); documented on that tool."""
    return db.db_record_actor_action(campaign_id, character_id, summary, event_id, clock_delta, current_move,
                                     secrets, downgrade_to_hint)


def send_poke(campaign_id: str, target_id: Optional[str], what: str, channel: str, source_id: Optional[str] = None,
              apparent_source_id: Optional[str] = None, delay_hours: Optional[float] = None,
              lands_between_hours: Optional[list] = None, new_target: Optional[dict] = None) -> dict:
    """Implements world_actor(poke); documented on that tool."""
    return db.db_send_poke(campaign_id, target_id, what, channel, source_id, apparent_source_id, delay_hours,
                           lands_between_hours, new_target)


def set_actor_relation(campaign_id: str, from_id: str, to_id: str, stance: str, terms: Optional[str] = None,
                       cause: Optional[str] = None, mutual: bool = False) -> dict:
    """Implements relationship(stance); documented on that tool."""
    return db.db_set_actor_relation(campaign_id, from_id, to_id, stance, terms, cause, mutual)


def log_clue(campaign_id: str, reveal_id: str, clue: str) -> dict:
    """Implements reveal(clue); documented on that tool."""
    return db.db_log_clue(campaign_id, reveal_id, clue)


def upsert_assignment(campaign_id: str, asset_id: str, task: str, member_id: Optional[str] = None,
                      assignment_id: Optional[str] = None, status: str = "open", result: Optional[str] = None) -> dict:
    """Implements pc_asset(assign); documented on that tool."""
    return db.db_upsert_assignment(campaign_id, asset_id, task, member_id, assignment_id, status, result)


def set_standing_delivery(campaign_id: str, asset_id: str, every_hours: float, channel: str = "report",
                          note: Optional[str] = None, active: bool = True) -> dict:
    """Implements pc_asset(delivery); documented on that tool."""
    return db.db_set_standing_delivery(campaign_id, asset_id, every_hours, channel, note, active)


def open_vacuum(campaign_id: str, left_by_id: str, what_ground: str, notes: Optional[str] = None) -> dict:
    """Implements world_actor(vacuum); documented on that tool."""
    return db.db_open_vacuum(campaign_id, left_by_id, what_ground, notes)


def resolve_world_draft(campaign_id: str, event_id: str, character_id: Optional[str] = None,
                        decline: bool = False, note: Optional[str] = None) -> dict:
    """Implements world_actor(resolve_draft); documented on that tool."""
    return db.db_resolve_world_draft(campaign_id, event_id, character_id, decline, note)


@mcp.tool()
def ask_oracle(campaign_id: str, question: str, likelihood: str, scene_id: Optional[str] = None) -> dict:
    """The yes/no oracle for FACTS (is the door locked? is he home?). For anything a character ATTEMPTS,
    use resolve_action instead. likelihood: very unlikely / unlikely / 50/50 / likely / very likely - judge
    it from the fiction. Answer is one of: yes_and, yes, yes_but, no_but, no, no_and (meaning explains
    each). Honor the grade: 'but'/'and' dial how completely the SAME outcome lands - 'but' = incomplete or
    softened, 'and' = fuller or more extreme - never a slot for a second, unrelated event. Logged.
    scene_id: pass it for a question asked in play (PC-facing) - it counts toward the scene's twist
    counter; at 3 extreme answers the reply carries "twist" (play it now)."""
    return db.db_ask_oracle(campaign_id, question, likelihood, scene_id)


# --- Action resolution (Drop 4) ----------------------------------------------

@mcp.tool()
def resolve_action(scene_id: str, action: str, likelihood: str, stakes: str, tags_considered: Optional[list] = None,
                   actor_id: Optional[str] = None, target_node_id: Optional[str] = None,
                   conflict_id: Optional[str] = None, consumed_tag_ids: Optional[list] = None,
                   heat_target_id: Optional[str] = None, lethal: bool = False) -> dict:
    """Resolve anything a character attempts whose outcome is in doubt. Never narrate the outcome of a
    risky action without this roll.
      likelihood: ONE holistic judgment - very unlikely / unlikely / 50/50 / likely / very likely - over
        every relevant tag (the most specific matching tag anchors it: a defining competence in its exact
        wheelhouse can jump straight to very likely) plus the circumstances. No modifiers on top.
      tags_considered: the tag_ids you weighed (logged as the audit trail). A member acting on its
        faction's behalf may use that faction's tags.
      stakes (required): one line - what happens on a bad result. State it before rolling.
      consumed_tag_ids: boosts this action exploits (used up; other tags stay live).
      heat_target_id: the faction/entity whose attention a risky action courts - a bad band raises its Heat.
      actor_id: default the PC; in a conflict, an opposing node's turn uses that node as actor.
      conflict_id: this exchange belongs to the open conflict - Cause/Take (yes_and 3, yes 2, yes_but 1 to
        the target; no_but 1, no 2, no_and 3 to the actor) hits Resolve tracks, or scores a contest.
        target_node_id: which opposing node (needed when several are standing).
      lethal: a single deadly roll outside a conflict (only in a gritty campaign).
    Reply: band + meaning; cause/take; mint_tag (EVERY hit and every result that matters later mints a
    tag - bad results mint complications just as reliably as good ones mint advantages, but a complication
    describes something already in the scene behaving worse, not a new actor or force from nowhere); twist_counter
    and twist (3 extremes in a scene - play the twist now); check_tables on complications; heat;
    conflict_closed; taken_out (the stakes happen + mint ONE lasting harm tag, origin harm - rolls are
    blocked until it exists; Resolve is back to full); pc_death (lethal: put the three choices to the
    player, then conflict(resolve_death))."""
    return db.db_resolve_action(scene_id, action, likelihood, stakes, tags_considered, actor_id, target_node_id,
                                conflict_id, consumed_tag_ids, heat_target_id, lethal)


def start_conflict(scene_id: str, kind: str, stakes: str, opposition: list, allies: Optional[list] = None,
                   contest_target: Optional[int] = None, lethal: bool = False) -> dict:
    """Implements conflict(start); documented on that tool."""
    return db.db_start_conflict(scene_id, kind, stakes, opposition, allies, contest_target, lethal)


def end_conflict(conflict_id: str, status: str, outcome: str) -> dict:
    """Implements conflict(end); documented on that tool."""
    return db.db_end_conflict(conflict_id, status, outcome)


def concede_conflict(conflict_id: str, side: str, terms_tag: str, terms_lifespan: str = "scenario",
                     outcome: Optional[str] = None) -> dict:
    """Implements conflict(concede); documented on that tool."""
    return db.db_concede_conflict(conflict_id, side, terms_tag, terms_lifespan, outcome)


def resolve_pc_death(campaign_id: str, choice: str, tag_phrase: Optional[str] = None,
                     notes: Optional[str] = None) -> dict:
    """Implements conflict(resolve_death); documented on that tool."""
    return db.db_resolve_pc_death(campaign_id, choice, tag_phrase, notes)


# --- Proposals / Session Zero (Drop 5) ------------------------------------------

def propose_change(campaign_id: str, kind: str, rationale: str, payload: Optional[dict] = None,
                   target_id: Optional[str] = None, displaces_id: Optional[str] = None) -> dict:
    """Implements change(propose); documented on that tool."""
    return db.db_propose_change(campaign_id, kind, payload, rationale, target_id, displaces_id)


def commit_change(proposal_id: str) -> dict:
    """Implements change(commit); documented on that tool."""
    return db.db_commit_change(proposal_id)


def withdraw_change(proposal_id: str, reason: Optional[str] = None) -> dict:
    """Implements change(withdraw); documented on that tool."""
    return db.db_withdraw_change(proposal_id, reason)


def complete_session_zero(campaign_id: str, lethality: Optional[str] = None) -> dict:
    """Implements campaign(complete_session_zero); documented on that tool."""
    return db.db_complete_session_zero(campaign_id, lethality)


# --- Campaign / Arc / Scenario / Scene lifecycle -----------------------------

def list_campaigns(title_filter: Optional[str] = None) -> dict:
    """Implements campaign(list); documented on that tool."""
    return db.db_list_campaigns(title_filter)


def create_campaign(title: str, genre_tone: str, start_date: Optional[str] = None,
                     content_boundaries_json: Optional[dict] = None, lethality: Optional[str] = None) -> dict:
    """Implements campaign(create); documented on that tool."""
    return db.db_create_campaign(title, genre_tone, start_date, content_boundaries_json, lethality)


def upsert_campaign_content_boundaries(campaign_id: str, content_boundaries_json: dict) -> dict:
    """Implements campaign(set_boundaries); documented on that tool."""
    return db.db_upsert_campaign_content_boundaries(campaign_id, content_boundaries_json)


def update_campaign_time(campaign_id: str, new_game_time: str) -> dict:
    """Implements campaign(set_time); documented on that tool."""
    return db.db_update_campaign_time(campaign_id, new_game_time)


def create_arc(campaign_id: str, title: str, dramatic_question: str, progress_clock_max: int = 8,
               archetype: Optional[str] = None) -> dict:
    """Implements arc(create); documented on that tool."""
    return db.db_create_arc(campaign_id, title, dramatic_question, progress_clock_max, archetype)


def upsert_arc_prep(arc_id: str, prep_data_json: dict) -> dict:
    """Implements arc(update_prep); documented on that tool."""
    return db.db_upsert_arc_prep(arc_id, prep_data_json)


def get_arc_prep(arc_id: str) -> dict:
    """Implements arc(get_prep); documented on that tool."""
    return db.db_get_arc_prep(arc_id)


def upsert_scenario_prep(scenario_id: str, prep_data_json: dict) -> dict:
    """Implements scenario(update_prep); documented on that tool."""
    return db.db_upsert_scenario_prep(scenario_id, prep_data_json)


def get_scenario_prep(scenario_id: str) -> dict:
    """Implements scenario(get_prep); documented on that tool."""
    return db.db_get_scenario_prep(scenario_id)


def get_scenario_status(scenario_id: Optional[str] = None, campaign_id: Optional[str] = None) -> dict:
    """Implements scenario(status); documented on that tool."""
    return db.db_get_scenario_status(scenario_id, campaign_id)


def frame_scenario(arc_id: str, title: str, inciting_incident: str, dramatic_question: str,
                   archetype: Optional[str] = None, prep_kit_json: Optional[dict] = None) -> dict:
    """Implements scenario(frame); documented on that tool."""
    return db.db_frame_scenario(arc_id, title, inciting_incident, dramatic_question, prep_kit_json, archetype)


def resolve_scenario(scenario_id: str, outcome: str, scenario_summary: str, arc_question_status: str,
                     retrospective_json: Optional[dict] = None, actor_updates: Optional[list] = None,
                     npc_dispositions: Optional[list] = None) -> dict:
    """Implements scenario(resolve); documented on that tool."""
    return db.db_resolve_scenario(scenario_id, outcome, scenario_summary, retrospective_json, arc_question_status,
                                  actor_updates, npc_dispositions)


def resolve_arc(arc_id: str, outcome: str, arc_summary: str, retrospective_json: Optional[dict] = None) -> dict:
    """Implements arc(resolve); documented on that tool."""
    return db.db_resolve_arc(arc_id, outcome, arc_summary, retrospective_json)


@mcp.tool()
def frame_scene(scenario_id: str, location_id: str, dramatic_question: str, elapsed_hours: float,
                 present_npc_ids: Optional[list] = None, start_time: Optional[str] = None,
                 incoming: bool = False, focus_actor_id: Optional[str] = None) -> dict:
    """Frame a new Scene. Its type was set by the Scene Type die when the last scene closed (reply:
    scene_type): dramatic = stakes rise; quiet = room to recover/plan; meanwhile = cut away from the PC -
    then focus_actor_id (a non-PC character whose scene it is) is required and the PC stays put. Frame
    to the type - it's not yours to override. A MEANWHILE happens NOW (start_time ignored, the clock
    doesn't move), has no rolls or conflicts and never moves the scenario clock; a world actor's
    meanwhile closes only after world_actor(record_action) logs its move with a secret.
    start_time = the in-world time the scene opens (campaign calendar format); it becomes the campaign
    clock. Omit it to open at the current clock (a same-moment continuation).
    elapsed_hours (REQUIRED) = in-world hours since the previous scene ended (0 for a straight
    continuation; 0.5, 8, 72, 720...). It drives the world clock that pokes land on and how likely
    offscreen actors are to move. incoming = true when this scene is a message, visitor, or report
    arriving (letters/reports only surface in incoming scenes).
    The reply may carry: news_arrived (pokes/reports reaching the PC now - work them into this scene),
    surfacing (unfound secrets the world pushes toward the PC this scene: use = "bring it into this
    scene" -> put it in play; "a partial clue only" -> show a piece and reveal(clue) it), woke (dormant
    actors a landing poke woke), reactions_pending."""
    return db.db_frame_scene(scenario_id, location_id, dramatic_question, present_npc_ids, start_time,
                              elapsed_hours=elapsed_hours, incoming=incoming, focus_actor_id=focus_actor_id)


@mcp.tool()
def resolve_scene(scene_id: str, end_time: str, scene_summary: str, bookkeeping: str, question_status: str,
                  archive_json_path: Optional[str] = None, relationship_shifts: Optional[list] = None) -> dict:
    """Curtain Call: lapses the scene's tags and every scene-length tag and boost (conflict-length tags stay
    until the conflict ends), records the summary, sets the campaign clock to end_time (in-world), bumps
    the chat-boundary counter, refills the PC's Resolve (held while a conflict is still open), and rolls
    the Scene Type die for the next scene (reply: next_scene). Refused while a taken-out still owes its
    harm tag or a PC death is pending.
    Run it before framing the next scene. Two REQUIRED checkpoints (stored, never shown to the player):
      bookkeeping: before calling, walk back over the scene - new NPCs, NPC knowledge/disposition
        changes, factions, places, lore, tags (harm, new depth), reveals - persist anything missing, then
        say here what you caught ("persisted Varrow's grudge; added the cellar") or "none".
      question_status: the SCENARIO's dramatic question after this scene - "open: <what's still
        outstanding>" or "answered: <how>". Advance the scenario clock first if this scene moved it.
    relationship_shifts (optional): did anyone's feeling toward the PC shift this scene? Each
    {character_id, delta, why} (toward the PC) or {source_id, target_id, delta, why} (anyone else).
    All checked first - one bad entry refuses the whole close.
    The reply's turns_logged_this_scene counts this scene's log_story_event calls - check it. If real
    play happened here and it's 0 (never true for a meanwhile, which has no player turns), next_step
    says so: backfill one log_story_event call per turn from this chat's own context right now, before
    anything else - it's still valid against an already-resolved scene_id, but unrecoverable once this
    chat scrolls past. Band crossings come back in
      "relationships" with tags_for_review: settle them in the same turn. A big moment mid-scene
      (a betrayal lands) goes through relationship(feel) right then instead.
    A MEANWHILE scene closes only once the focus world actor's move is recorded (world_actor(record_action)
    with a secret); its end_time is ignored. Follow next_step in the reply (it says when to close the
    scenario). In a campaign with world
    actors the reply carries "world": reactions owed by poked actors, stir results (actors that move
    offscreen - write each up with world_actor(record_action); hints are one line), the PC's own
    organizations' actions. Handle them before framing the next scene. Unless the question was
    answered, it also carries "secrets_review" (GM-only): every unrevealed secret in the scenario with
    clues caught, plus a count of the arc's long-fuse ones - secrets are working answers; revise or drop any this
    scene made untrue or a player theory beat (scenario(update_prep) / arc(update_prep), changed entries
    only). Usually nothing changes."""
    return db.db_resolve_scene(scene_id, end_time, scene_summary, archive_json_path, bookkeeping, question_status,
                               relationship_shifts)


# --- Characters, Relationships, Knowledge ------------------------------------

def list_characters(campaign_id: str, name_filter: Optional[str] = None, entity_type: Optional[str] = None) -> dict:
    """Implements character(list); documented on that tool."""
    return db.db_list_characters(campaign_id, name_filter, entity_type)


def upsert_character(character_data: dict) -> dict:
    """Implements character(upsert); documented on that tool."""
    return db.db_upsert_character(character_data, require_disposition=True)


def update_relationship(campaign_id: str, source_id: str, target_id: str, disposition_delta: int,
                        notes: str = "", target_type: Optional[str] = None) -> dict:
    """Implements relationship(feel); documented on that tool."""
    return db.db_update_relationship(campaign_id, source_id, target_id, target_type, disposition_delta, notes)


def list_relationships(campaign_id: str, entity_id: Optional[str] = None) -> dict:
    """Implements relationship(list); documented on that tool."""
    return db.db_list_relationships(campaign_id, entity_id)


def reveal_npc_knowledge(npc_id: str, fact: str) -> dict:
    """Implements reveal(npc_knowledge); documented on that tool."""
    return db.db_reveal_npc_knowledge(npc_id, fact)


# --- Tags & Reveals -----------------------------------

def manage_tag(action: str, campaign_id: str, scope: Optional[str] = None, target_id: Optional[str] = None,
               phrase: Optional[str] = None, kind: str = "tag", lifespan: Optional[str] = None,
               parent_tag_id: Optional[str] = None, is_hidden: Optional[bool] = None, origin: Optional[str] = None,
               tag_id: Optional[str] = None) -> dict:
    """Implements tag(create/update/lapse/consume/restore); documented on that tool."""
    return db.db_manage_tag(action, campaign_id, scope, target_id, phrase, kind, lifespan, parent_tag_id, is_hidden,
                            origin, tag_id)


def manage_membership(action: str, campaign_id: str, member_id: Optional[str] = None, faction_id: Optional[str] = None,
                      role: Optional[str] = None, character_id: Optional[str] = None) -> dict:
    """Implements relationship(join/leave/memberships); documented on that tool."""
    return db.db_manage_membership(action, campaign_id, member_id, faction_id, role, character_id)


def get_tags(campaign_id: str, scene_id: Optional[str] = None, scope: Optional[str] = None,
             target_id: Optional[str] = None, include_lapsed: bool = False, include_hidden: bool = False) -> dict:
    """Implements tag(get); documented on that tool."""
    return db.db_get_tags(campaign_id, scene_id, scope, target_id, include_lapsed, include_hidden)


def trigger_reveal(campaign_id: str, scope: str, parent_id: str, reveal_id: str, discovery_context: str) -> dict:
    """Implements reveal(trigger); documented on that tool."""
    return db.db_trigger_reveal(campaign_id, scope, parent_id, reveal_id, discovery_context)


# --- Spatial / Locations -----------------------------------------------------

def list_locations(campaign_id: str, name_filter: Optional[str] = None, parent_location_id: Optional[str] = None) -> dict:
    """Implements location(list); documented on that tool."""
    return db.db_list_locations(campaign_id, name_filter, parent_location_id)


def get_location(location_id: str, discovered_only: bool = False) -> dict:
    """Implements location(get); documented on that tool."""
    return db.db_get_location(location_id, discovered_only)


def upsert_location(location_data: dict) -> dict:
    """Implements location(upsert); documented on that tool."""
    return db.db_upsert_location(location_data)


def upsert_connection(connection_data: dict) -> dict:
    """Implements location(connect); documented on that tool."""
    return db.db_upsert_connection(connection_data)


def remove_connection(connection_id: str) -> dict:
    """Implements location(disconnect); documented on that tool."""
    return db.db_remove_connection(connection_id)


def plan_travel(campaign_id: str, to_location_id: str, from_location_id: Optional[str] = None,
                mode: str = "foot", character_id: Optional[str] = None) -> dict:
    """Implements travel(plan); documented on that tool."""
    return db.db_plan_travel(campaign_id, to_location_id, from_location_id, mode, character_id)


def travel_to_location(campaign_id: str, character_id: str, target_location_id: str, mode: str = "foot",
                       barriers_resolved: bool = False) -> dict:
    """Implements travel(go); documented on that tool."""
    return db.db_travel_to_location(campaign_id, character_id, target_location_id, mode, barriers_resolved)


def get_map(campaign_id: str, playfield_location_id: Optional[str] = None, level: Optional[int] = None,
            discovered_only: bool = True, character_id: Optional[str] = None) -> dict:
    """Implements view(map); documented on that tool."""
    return db.db_get_map(campaign_id, playfield_location_id, level, discovered_only, character_id)


def get_player_hud(campaign_id: str, character_id: Optional[str] = None) -> dict:
    """Implements view(hud); documented on that tool."""
    return db.db_get_player_hud(campaign_id, character_id)


def list_core_truths(campaign_id: str) -> dict:
    """Implements core_truth(list); documented on that tool."""
    return db.db_list_core_truths(campaign_id)


def upsert_core_truth(campaign_id: str, title: Optional[str] = None, rule: Optional[str] = None,
                      wrong_examples: Optional[list] = None, truth_id: Optional[str] = None,
                      add_wrong_example: Optional[str] = None, sort_order: Optional[int] = None) -> dict:
    """Implements core_truth(upsert); documented on that tool."""
    return db.db_upsert_core_truth(campaign_id, title, rule, wrong_examples, truth_id, add_wrong_example, sort_order)


def remove_core_truth(truth_id: str) -> dict:
    """Implements core_truth(remove); documented on that tool."""
    return db.db_remove_core_truth(truth_id)


def set_day_rhythm(campaign_id: str, wake: Optional[str] = None, sleep: Optional[str] = None,
                   who: Optional[str] = None, phases: Optional[list] = None, clear: bool = False) -> dict:
    """Implements campaign(set_day_rhythm); documented on that tool."""
    return db.db_set_day_rhythm(campaign_id, who, wake, sleep, phases, clear)


def promote_route_to_location(connection_id: str, dramatic_question: str, name: Optional[str] = None) -> dict:
    """Implements location(promote_route); documented on that tool."""
    return db.db_promote_route_to_location(connection_id, dramatic_question, name)


# --- Oracle Tables, Lorebook, Content Boundaries, HUD ------------------------

def upsert_oracle_table(campaign_id: str, category: str, table_json: Optional[list] = None,
                        is_dynamic: Optional[bool] = None, scope_type: Optional[str] = None,
                        scope_value: Optional[str] = None, trigger_events: Optional[list] = None,
                        cadence_backstop_scenes: Optional[int] = None, additive: Optional[bool] = None) -> dict:
    """Implements oracle_table(upsert); documented on that tool."""
    return db.db_upsert_oracle_table(campaign_id, category, table_json, is_dynamic, scope_type, scope_value,
                                     trigger_events, cadence_backstop_scenes, additive)


def upsert_name_style(campaign_id: str, style: str, kind: Optional[str] = None, description: Optional[str] = None,
                      seeds: Optional[list] = None, append_seeds: Optional[list] = None,
                      parts: Optional[dict] = None) -> dict:
    """Implements names(style); documented on that tool."""
    return db.db_upsert_name_style(campaign_id, style, kind, description, seeds, append_seeds, parts)


def generate_names(campaign_id: str, style: Optional[str] = None, count: Optional[int] = None,
                   mode: Optional[str] = None) -> dict:
    """Implements names(generate); documented on that tool."""
    return db.db_generate_names(campaign_id, style, count, mode)


def list_oracle_tables(campaign_id: str, category_filter: Optional[str] = None, include_retired: bool = False,
                       trigger_event: Optional[str] = None) -> dict:
    """Implements oracle_table(list); documented on that tool."""
    return db.db_list_oracle_tables(campaign_id, category_filter, include_retired, trigger_event)


def retire_oracle_table(campaign_id: str, category: str, reason: Optional[str] = None) -> dict:
    """Implements oracle_table(retire); documented on that tool."""
    return db.db_retire_oracle_table(campaign_id, category, reason)


def reactivate_oracle_table(campaign_id: str, category: str) -> dict:
    """Implements oracle_table(reactivate); documented on that tool."""
    return db.db_reactivate_oracle_table(campaign_id, category)


def append_oracle_entry(campaign_id: str, category: str, entry: Any) -> dict:
    """Implements oracle_table(append); documented on that tool."""
    return db.db_append_oracle_entry(campaign_id, category, entry)


def query_lorebook(campaign_id: str, keywords_or_text: str) -> dict:
    """Implements lorebook(search); documented on that tool."""
    return db.db_query_lorebook(campaign_id, keywords_or_text)


def upsert_lorebook(campaign_id: str, title: str, keyword_tags: str, content: str,
                     is_provisional: bool = False, entry_id: Optional[str] = None) -> dict:
    """Implements lorebook(upsert); documented on that tool."""
    return db.db_upsert_lorebook(campaign_id, title, keyword_tags, content, is_provisional, entry_id)


def promote_lorebook_entry(entry_id: str) -> dict:
    """Implements lorebook(promote); documented on that tool."""
    return db.db_promote_lorebook_entry(entry_id)


@mcp.tool()
def get_hud_state(campaign_id: str, scene_id: Optional[str] = None) -> dict:
    """Fetch the current campaign/PC/scene state for rendering the Artifact tabletop HUD.
    scene_id is optional - omit it to auto-resolve to whichever scene the active scenario
    currently has open (scenarios.active_scene_id), instead of having to track it yourself.
    Also returns active_arc and active_scenario (title, dramatic_question, status, "clock" = its
    progress clock, and the scenario's resolved_scene_count), and open_clocks - every other open
    clock in play (doom/custom/resolve, scene-scoped ones; actor agendas excluded) - read-only, no side
    effects, safe to call every scene to check progress against the scenario's dramatic question
    without resetting chat-boundary counters the way view(recap) would.
    player_characters and present_npcs entries carry "concept" (falls back to the name) and "tags" (slot
    tags -> depth children; hidden tags included - this is the GM view), and "factions" when they belong
    to any (each with the faction's tags they may draw on when acting for it); each PC also
    carries "resolve" (its Resolve track). scene_tags = the scene's live tags, boosts included.
    gm_alerts: GM-only nudges the engine computes each call (full clocks, an sketch NPC who
    matters, travel time owed to the clock, a harm tag owed, a pending PC death). Act on them; never show them.
    conflict: the open challenge/contest/conflict (stakes, lethal, sides with Resolve tracks, tally);
    twist_counter: extreme results this scene (3 fires a twist); hot_factions: entities whose Heat on
    the PC is at watching or above.
    core_truths: the campaign's world rules that defy default assumptions - check every draft against
    them; "wrong" lists exact phrasings that broke a rule before. clock_note: the clock read against
    the campaign's day rhythm (whose day it is, how long they've been up) - write time of day from it.
    world (campaigns with world actors): world clock, active/cap, pending actor write-ups, and
    within_reach - unfound secrets whose source is present or nearby (bring one in if it fits)."""
    return db.db_get_hud_state(campaign_id, scene_id)


def create_clock(campaign_id: str, scope: str, target_id: Optional[str], kind: str, label: str, max: int,
                 current: Optional[int] = None, direction: Optional[str] = None) -> dict:
    """Implements clock(create); documented on that tool."""
    return db.db_create_clock(campaign_id, scope, target_id, kind, label, max, current, direction)


def advance_clock(delta: int, reason: Optional[str] = None, clock_id: Optional[str] = None,
                  scope: Optional[str] = None, target_id: Optional[str] = None) -> dict:
    """Implements clock(advance); documented on that tool."""
    return db.db_advance_clock(delta, reason, clock_id, scope, target_id)


def list_clocks(campaign_id: str, scope: Optional[str] = None, target_id: Optional[str] = None,
                include_closed: bool = False) -> dict:
    """Implements clock(list); documented on that tool."""
    return db.db_list_clocks(campaign_id, scope, target_id, include_closed)


def close_clock(clock_id: str, reason: Optional[str] = None) -> dict:
    """Implements clock(close); documented on that tool."""
    return db.db_close_clock(clock_id, reason)


def get_recap_context(campaign_id: str) -> dict:
    """Implements view(recap); documented on that tool."""
    return db.db_get_recap_context(campaign_id)


@mcp.tool()
def begin_turn(campaign_id: str) -> dict:
    """Call this FIRST, before anything else, at the top of EVERY player turn. It marks the turn's start,
    which the proposal gate reads: change(commit) only succeeds after a turn has begun since the
    proposal (propose, end your reply, the player answers, commit). Returns any pending proposals so
    you can commit or withdraw them on this turn. New chats happen once per scenario (at scenario
    close), never because of idle time."""
    return db.db_begin_turn(campaign_id)


@mcp.tool()
def update_scene_npcs(scene_id: str, character_ids: list, mode: str = "add") -> dict:
    """Change which NPCs/opposition/subordinates are present in a scene, so the Arbiter and
    get_hud_state have real stats to ground mechanical resolution on instead of inventing them.
    mode='add' (default, an NPC enters), 'remove' (leaves/dies/flees), or 'set' (replace the
    whole present roster). Call this whenever an NPC meaningfully enters or exits a scene, not
    just at frame_scene time."""
    return db.db_update_scene_npcs(scene_id, character_ids, mode)


# --- Logging ----------------------------------------------------

@mcp.tool()
def log_story_event(campaign_id: str, scene_id: str, turn_number: int, player_input: str,
                     mechanical_summary_json: Optional[dict], narrative_text: str) -> dict:
    """Append a turn to the permanent story_events audit log. mechanical_summary_json is None for
    ambient/no-stakes turns that never called the Arbiter."""
    return db.db_log_story_event(campaign_id, scene_id, turn_number, player_input, mechanical_summary_json, narrative_text)


def get_story_source(campaign_id: str, scenario: Optional[str] = None, from_scene: Optional[int] = None,
                     to_scene: Optional[int] = None) -> dict:
    """Implements story(source); documented on that tool."""
    return db.db_get_story_source(campaign_id, scenario, from_scene, to_scene)


def save_scenario_story(scenario_id: str, title: str, body_markdown: str, part: int = 1, of_parts: int = 1) -> dict:
    """Implements story(save); documented on that tool."""
    return db.db_save_scenario_story(scenario_id, title, body_markdown, part, of_parts)


def get_scenario_story(scenario_id: str, version: Optional[int] = None) -> dict:
    """Implements story(get); documented on that tool."""
    return db.db_get_scenario_story(scenario_id, version)


def list_scenario_stories(campaign_id: str) -> dict:
    """Implements story(list); documented on that tool."""
    return db.db_list_scenario_stories(campaign_id)


def build_campaign_book(campaign_id: str) -> dict:
    """Implements story(book); documented on that tool."""
    return db.db_build_campaign_book(campaign_id)


# =====================================================================================================
# THE PUBLIC SURFACE: 8 hot-path tools (above, still registered on their own) + 20 family tools.
# Each family tool takes an `action` and the union of its actions' parameters; _run hands the call to the
# implementing function above. A missing required parameter, or a parameter the action doesn't take, is
# rejected with the action's parameter list - nothing is guessed. Unset parameters keep the
# implementation's own defaults.
# =====================================================================================================
_NOT_GIVEN = (None, False, "", [], {}, 0)

_FAMILIES: dict = {
    'campaign': {'list': (list_campaigns, {}, ()), 'create': (create_campaign, {}, ()), 'set_boundaries': (upsert_campaign_content_boundaries, {}, ()), 'set_time': (update_campaign_time, {}, ()), 'set_day_rhythm': (set_day_rhythm, {}, ()), 'world_settings': (set_world_settings, {}, ()), 'complete_session_zero': (complete_session_zero, {}, ())},
    'arc': {'create': (create_arc, {}, ()), 'update_prep': (upsert_arc_prep, {}, ()), 'get_prep': (get_arc_prep, {}, ()), 'resolve': (resolve_arc, {}, ())},
    'scenario': {'frame': (frame_scenario, {}, ()), 'update_prep': (upsert_scenario_prep, {}, ()), 'get_prep': (get_scenario_prep, {}, ()), 'status': (get_scenario_status, {}, ()), 'resolve': (resolve_scenario, {}, ())},
    'conflict': {'start': (start_conflict, {}, ()), 'end': (end_conflict, {}, ()), 'concede': (concede_conflict, {}, ()), 'resolve_death': (resolve_pc_death, {}, ())},
    'character': {'list': (list_characters, {}, ()), 'upsert': (upsert_character, {}, ())},
    'relationship': {'feel': (update_relationship, {}, ()), 'stance': (set_actor_relation, {}, ()), 'list': (list_relationships, {}, ()), 'join': (manage_membership, {}, ('add',)), 'leave': (manage_membership, {}, ('end',)), 'memberships': (manage_membership, {}, ('list',))},
    'tag': {'create': (manage_tag, {}, ('create',)), 'update': (manage_tag, {}, ('update',)), 'lapse': (manage_tag, {}, ('lapse',)), 'consume': (manage_tag, {}, ('consume',)), 'restore': (manage_tag, {}, ('restore',)), 'get': (get_tags, {}, ())},
    'location': {'list': (list_locations, {}, ()), 'get': (get_location, {}, ()), 'upsert': (upsert_location, {}, ()), 'connect': (upsert_connection, {}, ()), 'disconnect': (remove_connection, {}, ()), 'promote_route': (promote_route_to_location, {}, ())},
    'travel': {'plan': (plan_travel, {}, ()), 'go': (travel_to_location, {'to_location_id': 'target_location_id'}, ())},
    'clock': {'create': (create_clock, {}, ()), 'advance': (advance_clock, {}, ()), 'list': (list_clocks, {}, ()), 'close': (close_clock, {}, ())},
    'lorebook': {'search': (query_lorebook, {'query': 'keywords_or_text'}, ()), 'upsert': (upsert_lorebook, {}, ()), 'promote': (promote_lorebook_entry, {}, ())},
    'story': {'source': (get_story_source, {}, ()), 'save': (save_scenario_story, {}, ()), 'get': (get_scenario_story, {}, ()), 'list': (list_scenario_stories, {}, ()), 'book': (build_campaign_book, {}, ())},
    'view': {'hud': (get_player_hud, {}, ()), 'map': (get_map, {}, ()), 'recap': (get_recap_context, {}, ())},
    'names': {'style': (upsert_name_style, {}, ()), 'generate': (generate_names, {}, ())},
    'reveal': {'trigger': (trigger_reveal, {}, ()), 'clue': (log_clue, {}, ()), 'npc_knowledge': (reveal_npc_knowledge, {}, ())},
    'change': {'propose': (propose_change, {}, ()), 'commit': (commit_change, {}, ()), 'withdraw': (withdraw_change, {}, ())},
    'world_actor': {'upsert': (upsert_world_actor, {}, ()), 'list': (list_world_actors, {}, ()), 'record_action': (record_actor_action, {}, ()), 'poke': (send_poke, {}, ()), 'vacuum': (open_vacuum, {}, ()), 'resolve_draft': (resolve_world_draft, {}, ())},
    'pc_asset': {'assign': (upsert_assignment, {}, ()), 'delivery': (set_standing_delivery, {}, ())},
    'oracle_table': {'roll': (roll_table, {}, ()), 'list': (list_oracle_tables, {}, ()), 'upsert': (upsert_oracle_table, {}, ()), 'append': (append_oracle_entry, {}, ()), 'retire': (retire_oracle_table, {}, ()), 'reactivate': (reactivate_oracle_table, {}, ())},
    'core_truth': {'list': (list_core_truths, {}, ()), 'upsert': (upsert_core_truth, {}, ()), 'remove': (remove_core_truth, {}, ())},
}


def _run(family: str, action: str, given: dict) -> dict:
    acts = _FAMILIES[family]
    if action not in acts:
        return {"rejected": True, "errors": [f"{family}: unknown action {action!r} - one of: {', '.join(acts)}"]}
    impl, renames, fixed = acts[action]
    inv = {v: k for k, v in renames.items()}
    spec = {inv.get(p.name, p.name): p for p in list(inspect.signature(impl).parameters.values())[len(fixed):]}
    kwargs, missing = {}, []
    for name, p in spec.items():
        if given.get(name) is not None:
            kwargs[p.name] = given[name]
        elif p.default is inspect.Parameter.empty:
            if type(None) in typing.get_args(p.annotation):
                kwargs[p.name] = None  # required-but-nullable (e.g. a campaign-scope clock's target_id)
            else:
                missing.append(name)
    extra = [n for n, v in given.items() if n != "action" and n not in spec
             and not any(v is x or (type(v) is type(x) and v == x) for x in _NOT_GIVEN)]
    if missing or extra:
        errors = [f"{family}({action}) needs {', '.join(missing)}"] if missing else []
        if extra:
            errors.append(f"{family}({action}) doesn't take {', '.join(extra)}")
        return {"rejected": True, "errors": errors, "params_for_action": list(spec)}
    return impl(*fixed, **kwargs)


@mcp.tool()
def campaign(
    action: Literal['list', 'create', 'set_boundaries', 'set_time', 'set_day_rhythm', 'world_settings', 'complete_session_zero'],
    title_filter: Optional[str] = None,
    title: Optional[str] = None,
    genre_tone: Optional[str] = None,
    start_date: Optional[str] = None,
    content_boundaries_json: Optional[dict] = None,
    lethality: Optional[str] = None,
    campaign_id: Optional[str] = None,
    new_game_time: Optional[str] = None,
    wake: Optional[str] = None,
    sleep: Optional[str] = None,
    who: Optional[str] = None,
    phases: Optional[list] = None,
    clear: Optional[bool] = None,
    settings: Optional[dict] = None,
) -> dict:
    """Campaigns: list them, start one, and set campaign-wide things.
    
    list: List all campaigns (campaign_id, title, genre_tone, dates, active arc/scenario), optionally
      filtered by a case-insensitive substring of the title. This is the ONLY way to discover a
      campaign_id from scratch - call it at the start of a brand-new chat (e.g. a '> Resume:'
      cold-start) before anything else that needs campaign_id, including when there's exactly one
      campaign and no real ambiguity.
    create: Bootstrap a new campaign record (Session Zero step 1). content_boundaries_json should capture
      tone limits / hard lines / fade-to-black preferences established during genre calibration.
      lethality: off | declared (default; death only in conflicts declared lethal) | gritty.
    set_boundaries: Store or update the campaign's explicit content/genre guardrails.
    set_time: Set the campaign's in-world date/time (rest, montage, or anything else that moves the clock
      outside travel/scenes). frame_scene's start_time and resolve_scene's end_time also set it, and
      travel(go) advances it, so this is for the remaining cases. Use the campaign's own
      calendar format; plain overwrite, and it clears any travel time owed.
    set_day_rhythm: Declare whose waking day the campaign clock is read against, when it isn't an ordinary human
      day (nocturnal goblins, a 3-shift station). wake/sleep 'HH:MM' 24h; who e.g. "Goblins (Grak's
      warren)"; phases optional [{"from": "HH:MM", "name": "goblin night - winding down"}]. The engine
      then adds a clock_note to get_hud_state, frame_scene, travel, and the player HUD. clear=true removes it.
    world_settings: World Actors knobs for this campaign (partial; returns the full effective set): active_cap (8),
      actions_per_scene (2), asset_actions_per_scene (1), wake_cap (1), dormant_hint_cap (2),
      surfacing_cap (2), quiet_floor_scenarios (2), newcomer_check (true - also needs a 'newcomers'
      oracle table), approve_new_actors (false).
    complete_session_zero: Close Session Zero (the first arc(create) also closes it). lethality: off|declared|gritty, if the
      player chose one. Afterwards core truths, lethality and roster retirements need change(propose).
    """
    return _run("campaign", action, locals())


@mcp.tool()
def arc(
    action: Literal['create', 'update_prep', 'get_prep', 'resolve'],
    campaign_id: Optional[str] = None,
    title: Optional[str] = None,
    dramatic_question: Optional[str] = None,
    progress_clock_max: Optional[int] = None,
    archetype: Optional[str] = None,
    arc_id: Optional[str] = None,
    prep_data_json: Optional[dict] = None,
    outcome: Optional[str] = None,
    arc_summary: Optional[str] = None,
    retrospective_json: Optional[dict] = None,
) -> dict:
    """Arcs: the long story a campaign runs on.
    
    create: Create a new Arc (campaign chapter) and set it as the campaign's active arc.
      archetype REQUIRED: rise | survival | siege | exploration | intrigue | war | journey | revenge
      (biases which scenario archetypes fit under it). progress_clock_max sizes the arc's progress clock
      (labelled with the dramatic question; returned as "clock"). Returns carry_forward_from_previous_arc:
      items the last arc's retrospective marked carried_forward - fold them into this arc's arc(update_prep).
    update_prep: Populate an Arc's prep kit: arc_themes, key_factions, long_fuse_reveals, next_scenario_hooks
      (potential future scenarios), archetype. Merges by key: only sub-fields present are overwritten;
      omitted fields keep their stored value. To ADD to another list, arc(get_prep) first, append, pass
      back the full list for just that field. long_fuse_reveals are secrets: each {reveal_id, truth,
      discovery_paths: [...]}. SECRETS ARE WORKING ANSWERS: always a definite answer, never a question, but not canon until revealed.
      They merge by reveal_id - send ONLY the ones you're adding (new/no reveal_id), editing ({reveal_id,
      + fields to change}), or dropping ({reveal_id, drop: true}); the rest are kept. Revealed flags and
      logged clues always carry over. Refused: rewording or dropping a revealed secret (canon), rewording
      an offscreen actor's secret (drop it instead), changing a mystery culprit once a clue points at them.
      Rewording a secret with logged clues warns with those clues - the new truth must fit every one.
      A scenario holds about 8-10 secrets plus a couple added in play (more than 12 unrevealed warns).
    get_prep: Read an Arc's full prep kit (archetype, arc_themes, key_factions, long_fuse_reveals,
      next_scenario_hooks, retrospective) as parsed lists. Call before an arc(update_prep) that adds
      to an existing field rather than replacing it.
    resolve: Resolve an Arc: set status, store arc_summary, lapse arc-scoped tags. retrospective_json
      REQUIRED: {threads: [{item, disposition}], long_fuse_reveals: [{reveal_id or item, disposition}]},
      disposition = resolved | carried_forward | dropped, covering every open thread and unrevealed
      long-fuse reveal. carried_forward items are handed to the next arc(create) automatically.
    """
    return _run("arc", action, locals())


@mcp.tool()
def scenario(
    action: Literal['frame', 'update_prep', 'get_prep', 'status', 'resolve'],
    arc_id: Optional[str] = None,
    title: Optional[str] = None,
    inciting_incident: Optional[str] = None,
    dramatic_question: Optional[str] = None,
    archetype: Optional[str] = None,
    prep_kit_json: Optional[dict] = None,
    scenario_id: Optional[str] = None,
    prep_data_json: Optional[dict] = None,
    campaign_id: Optional[str] = None,
    outcome: Optional[str] = None,
    scenario_summary: Optional[str] = None,
    arc_question_status: Optional[str] = None,
    retrospective_json: Optional[dict] = None,
    actor_updates: Optional[list] = None,
    npc_dispositions: Optional[list] = None,
) -> dict:
    """Scenarios: one dramatic question inside an arc, played across scenes.
    
    frame: Frame a new Scenario under an Arc (Lazy DM 8-step prep - load the facet-scenario-architect
      skill first) and set it active. archetype REQUIRED: build | delve | heist | rescue | siege | hunt |
      diplomacy | journey | survival | intrigue | mystery. inciting_incident = the strong start. prep_kit_json keys:
        pc_hooks: [str] - PC tags (Goal/Motive/Nemesis/Frailty) this presses on
        potential_scenes: [{sketch, type}] - 3-5 non-binding sketches (status open/used/skipped)
        reveals: [{reveal_id, truth, discovery_paths: [str,...]}] - 8-10 SECRETS, each a definite answer
          (no '?', 'or', 'whether', 'a lead toward'); 2+ discovery paths each. Working answers, not canon
          until revealed. Include {reveal_id, from_arc: true} to MOVE a waiting arc long-fuse secret (an
          offscreen actor's, say) into this scenario - it counts toward the 8-10.
        key_locations: [...]   cast: [{character_id, name, role}] - real character rows only
        opposition: [{name, kind, character_id?, notes}] kind: antagonist|intermediary|rival|creature|
          guard|hazard|environment|faction|clock|obstacle
        stakes: {success: what the PC concretely gains, failure: what it costs}
        plot_threads: [...]   scenario_themes: [...]
      MYSTERY ONLY (enforced): one secret core:true naming the culprit with antagonist_id = a cast
      character_id already hydration_status='full_sheet', 3+ discovery_paths; max 1 opposition of
      kind 'intermediary'. {"rejected": true, "errors": [...]} = nothing written; fix and retry.
      'warnings' are heuristics - fix if they're real.
    update_prep: Update a Scenario's prep kit after scenario(frame): any of pc_hooks, cast, key_locations,
      potential_scenes, reveals (alias 'secrets'), opposition, stakes, plot_threads, scenario_themes,
      archetype. Merges by key: only fields present are overwritten. To ADD to another list,
      scenario(get_prep) first, append, pass back the full list for that field. {reveal_id, from_arc: true}
      in reveals MOVES an arc long-fuse secret (e.g. an offscreen actor's) into this scenario, provenance and
      clues intact. SECRETS ARE WORKING ANSWERS: always a definite answer, never a question, but not canon until revealed.
      They merge by reveal_id - send ONLY the ones you're adding (new/no reveal_id), editing ({reveal_id,
      + fields to change}), or dropping ({reveal_id, drop: true}); the rest are kept. Revealed flags and
      logged clues always carry over. Refused: rewording or dropping a revealed secret (canon), rewording
      an offscreen actor's secret (drop it instead), changing a mystery culprit once a clue points at them.
      Rewording a secret with logged clues warns with those clues - the new truth must fit every one.
      A scenario holds about 8-10 secrets plus a couple added in play (more than 12 unrevealed warns).
      Scenarios with an archetype are re-validated
      exactly like scenario(frame): {"rejected": true, "errors": [...]} means NOTHING was written - fix
      and retry. Same shapes as scenario(frame).
    get_prep: Read a Scenario's full prep kit (archetype, pc_hooks, cast, key_locations, potential_scenes,
      reveals, opposition, stakes, plot_threads, scenario_themes, retrospective). Call before
      reveal(trigger, scope='scenario') to confirm the live reveal_id, and before any upsert meant to
      add to a list.
    status: Where things stand in a scenario - for picking up after a break, or "// status". scenario_id, or
      campaign_id for its active scenario. Returns its question, progress clock, scenes played (and the open
      one), the last scene's summary, its other open clocks, the open conflict with Resolve tracks, threads,
      and secrets (unrevealed ones are GM-only). Show the player "text" verbatim in a code block - it leaves
      the secrets out.
    resolve: Resolve a Scenario: set status ('completed'/'failed'), store scenario_summary, lapse
      scenario-scoped tags. retrospective_json (required for scenarios with an archetype):
        {threads: [{item, disposition: resolved|carried_forward|dropped}],
         secrets: [{reveal_id, disposition: carried_forward|promoted_to_arc|dropped}] - EVERY unrevealed
           secret (if one was actually revealed in play, call reveal(trigger) first),
         stakes_outcome: "what the PC actually gained/lost"}
      promoted_to_arc secrets are appended to the arc's long_fuse_reveals and carried_forward items to
      its next_scenario_hooks automatically. Closes a still-open final scene and lapses scenario-length
      and conflict-length tags. The reply's sheet_review is the PC's between-scenarios growth window: offer
      the player a new top-level Skill or Gear, rewriting or lapsing outgrown tags, and Goal/Motive/Nemesis
      updates (tag) before framing the next scenario.
      arc_question_status (REQUIRED, the arc progress checkpoint): "open: <what's still outstanding for
      the ARC's dramatic question>" or "answered: <how it was answered>". Advance the arc clock first
      (clock(advance) scope='arc', target_id=arc_id) if this scenario moved it. Follow next_step in the reply.
      World actors (campaigns with a roster - required there, ignored otherwise):
        actor_updates: [{character_id, update: "one line - where it stands now", clock_delta?, current_move?,
          state? (active|dormant; retiring needs change(propose, kind=actor_retire) + a later commit), reason? (for dormant), vacuum? ("ground it left
          empty" - opens a succession check)}] - one per roster actor that was on stage this scenario.
        npc_dispositions: [{character_id, disposition: promote|fold_in|stay|gone, agenda? (promote),
          tempo?, into? (fold_in: the actor it joins), vacuum? (gone, if it held ground), note?}] - one per
          prep cast/opposition character that isn't already an actor or an actor's member.
      The reply's "world" block lists what the engine rolled (forced actions, wakes, hints, successions,
      a newcomer, the arc-boundary fade review) - handle its next_step.
    """
    return _run("scenario", action, locals())


@mcp.tool()
def conflict(
    action: Literal['start', 'end', 'concede', 'resolve_death'],
    scene_id: Optional[str] = None,
    kind: Optional[str] = None,
    stakes: Optional[str] = None,
    opposition: Optional[list] = None,
    allies: Optional[list] = None,
    contest_target: Optional[int] = None,
    lethal: Optional[bool] = None,
    conflict_id: Optional[str] = None,
    status: Optional[str] = None,
    outcome: Optional[str] = None,
    side: Optional[str] = None,
    terms_tag: Optional[str] = None,
    terms_lifespan: Optional[str] = None,
    campaign_id: Optional[str] = None,
    choice: Optional[str] = None,
    tag_phrase: Optional[str] = None,
    notes: Optional[str] = None,
) -> dict:
    """Conflicts: a fight, chase, debate or contest run as an exchange of rolls; and PC death.
    
    start: Open a Challenge / Contest / Conflict (one open at a time) when it will take more than one roll.
        challenge: an obstacle worth several beats, no one actively opposing (a storm crossing, a sheer wall,
          a vault before the guards notice). Every obstacle needs a resolve (how much it takes to get through)
          and is a plain name, never a character. Obstacles never act: every roll is the PC's (or an ally's)
          attempt - good results wear the obstacle down, bad ones drain the actor. Most obstacles are ONE roll,
          not a challenge.
        contest: a race, no harm - yes-bands score for the actor's side, no-bands for the other (extremes
          score 2); first to contest_target (default 3) wins.
        conflict: sides trying to hurt/defeat each other - every opposing node needs a resolve.
      opposition / allies entries: a character_id, a plain name (a storm, a mob, a locked vault), or
      {character_id|name, resolve}. Size resolve from the fiction against the PC's 6: well under = Minor,
      about 6 = Notable or Major, clearly above = Epic.
      stakes (required): what happens if the PC's side loses. lethal: death is on the line - say so to the
      player BEFORE any roll (refused when the campaign's lethality is off).
      Then resolve_action with conflict_id for each exchange: in a conflict the PC acts, then each engaged
      opposing node acts once; in a challenge only the PC side rolls. Conflict state (tracks, conflict-length tags) survives scene changes until it closes.
    end: Close the open conflict by judgment (status won | lost | abandoned) when the fiction settles it
      without a track hitting 0. Lapses its conflict-length tags and refills the PC's Resolve. (Taken-out,
      a contest reaching its target, and a challenge's obstacle hitting 0 close it automatically.)
    concede: A side gives up before being taken out (side pc | opposition): it gets to say how it ends (within
      the stakes) and pays with a minted tag - terms_tag, e.g. "Owes the Guild" (terms_lifespan scenario by
      default; arc/permanent if it should last). Offer it to the player when a fight turns against them.
    resolve_death: After a lethal taken-out, the PLAYER chooses - never choose for them:
      end - the campaign ends here.
      successor - the PC is dead; a new PC in the same world (their goal/motive/nemesis become threads).
      near_death - they survive, marked: tag_phrase = the permanent tag it leaves.
    """
    return _run("conflict", action, locals())


@mcp.tool()
def character(
    action: Literal['list', 'upsert'],
    campaign_id: Optional[str] = None,
    name_filter: Optional[str] = None,
    entity_type: Optional[str] = None,
    character_data: Optional[dict] = None,
) -> dict:
    """Characters: PCs, NPCs, factions and organizations (all one table).
    
    list: List characters/NPCs/factions/organizations for a campaign (character_id, name, entity_type,
      hydration_status, concept, status), optionally filtered by a case-insensitive substring of the name
      and/or entity_type ('pc'/'npc'/'faction'/'organization'/'subordinate'). Call this BEFORE
      character(upsert) when an entity might already exist, to get its character_id instead of risking
      a duplicate row - get_hud_state only returns PCs plus the current scene's present NPCs, not the
      full roster.
    upsert: Create a character/NPC/faction/organization, or PARTIALLY update one (only keys you send change).
      Creating a faction/organization also adds it to the active arc's key_factions.
      To CREATE: campaign_id (no existing character_id match). To UPDATE: character_id.
      Keys: name, entity_type (pc|npc|faction|organization|subordinate), hydration_status, voice_and_mannerisms,
      knowledge_graph, current_location_id, heat, status (active|dead), and the sheet (stored as tags):
        concept - one line, what they are (on update: rewrites it). The sheet hangs from the character
                  itself; concept is one slot among the others.
        sheet   - {concept, skills: [..], gear: [..], frailty, goal, motive, nemesis} written in one go.
                  A new PC needs the full sheet: concept, exactly 2 skills, 2 gear, 1 frailty, goal, motive,
                  nemesis if known yet. NPCs/factions/monsters: whatever skills/gear/frailty they need, concept
                  optional (a generic one's name - "River Bandit" - already says what it is; no goal/motive/nemesis).
      hydration_status: full_sheet = 1+ skill + 1+ frailty (+ concept for a PC), refused otherwise;
      sketch = anything lighter. Leave it out on create and the engine picks whichever the tags qualify for.
      A new PC gets its Resolve track (6). Edit single tags afterwards with tag. Any key not listed
      here is an error (nothing is written).
      disposition_to_pc: REQUIRED when creating any non-PC once the PC exists - how they feel about the PC,
      -5 hostile .. 0 indifferent .. +5 devoted (0 is a fine answer; it just has to be decided). Writes the
      relationship and its hidden band tag. On update it only seeds someone who has none (then use
      relationship(feel)).
    """
    return _run("character", action, locals())


@mcp.tool()
def relationship(
    action: Literal['feel', 'stance', 'list', 'join', 'leave', 'memberships'],
    campaign_id: Optional[str] = None,
    source_id: Optional[str] = None,
    target_id: Optional[str] = None,
    disposition_delta: Optional[int] = None,
    notes: Optional[str] = None,
    target_type: Optional[str] = None,
    from_id: Optional[str] = None,
    to_id: Optional[str] = None,
    stance: Optional[str] = None,
    terms: Optional[str] = None,
    cause: Optional[str] = None,
    mutual: Optional[bool] = None,
    entity_id: Optional[str] = None,
    member_id: Optional[str] = None,
    faction_id: Optional[str] = None,
    role: Optional[str] = None,
    character_id: Optional[str] = None,
) -> dict:
    """Relationships: personal feelings, standing between powers, and faction membership.
    
    feel: How source FEELS about target: a delta on -5 hostile .. +5 devoted (clamped). source = who holds the
      feeling (a character, faction, organization); target = a character or location. 'pc' works for either;
      target_type is inferred. Bands: -5 Hostile, -4/-3 Resents, -2/-1 Wary, 0 none, +1/+2 Friendly,
      +3/+4 Trusts, +5 Devoted - each is a hidden tag on the source ("Wary of Rook") that counts in rolls.
      A band crossing swaps the tag (band_changed) and tags_for_review lists the source's other tags: say
      THIS TURN which still hold, which lapse, which change - even "all still hold". At scene end, use
      resolve_scene relationship_shifts instead.
    stance: How one actor (or the PC - 'pc') stands toward another. stance: allied, trading, neutral, wary,
      rival, hostile, at_war, truce, secret_ally, part_of (from is a branch/clan/outfit of to), vassal,
      patron. terms = one line of specifics; cause goes in the relation's history. mutual = set both ways.
      The reply's ripple = actors tied to either side, who'd care - world_actor(poke) the ones who'd hear.
      Every stance but neutral is a hidden tag on the from side ("At war with the Guild") so it counts in
      rolls; a stance CHANGE swaps it and stance_tags[].tags_for_review lists that side's other tags - say
      THIS TURN which still hold (a trade perk rarely survives a war). Stances are standing between powers;
      feelings are relationship(feel) - neither moves the other.
    list: GM-only: feelings (score, band, its tag, notes) and stances between powers (stance, terms, its tag)
      for one character/faction/location (either side; 'pc' ok) or the whole campaign. Use it before
      playing an NPC or faction you haven't touched in a while, or when picking who'd oppose / help the PC.
    join (member_id, faction_id, role? e.g. "enforcer", "face"): joins - or rejoins a former member, or
      updates the role. A character may belong to several factions; a faction may belong to another
      faction (no loops). Factions are characters too.
    leave (member_id, faction_id): they leave; kept as former-member history (clears them as the face).
    memberships (character_id): its factions (each with the tags it can draw on), its members if it is a
      faction, and former factions.
      A member acting on a faction's behalf may draw on that faction's tags - and the faction's Frailty can
      be turned against them. Sheets and HUD entries carry "factions" with those tags; nothing is copied.
    """
    return _run("relationship", action, locals())


@mcp.tool()
def tag(
    action: Literal['create', 'update', 'lapse', 'consume', 'restore', 'get'],
    campaign_id: Optional[str] = None,
    scope: Optional[str] = None,
    target_id: Optional[str] = None,
    phrase: Optional[str] = None,
    kind: Optional[str] = None,
    lifespan: Optional[str] = None,
    parent_tag_id: Optional[str] = None,
    is_hidden: Optional[bool] = None,
    origin: Optional[str] = None,
    tag_id: Optional[str] = None,
    scene_id: Optional[str] = None,
    include_lapsed: Optional[bool] = None,
    include_hidden: Optional[bool] = None,
) -> dict:
    """Tags: the only descriptor - for characters, places, scenes, the world.
    
    create: scope world|arc|scenario|scene|character|location|conflict (+ target_id; none for world), phrase,
      lifespan permanent|arc|scenario|scene|conflict|boost (required for plain tags), kind (default 'tag'),
      parent_tag_id (refines that tag), is_hidden (GM-only), origin roll|harm|concede|table|manual.
      Tags with origin relationship/stance are the engine's (from relationship(feel) / relationship(stance)):
      the tag tool can't edit, lapse, restore, or parent under them - change the feeling or stance instead.
      Sheet kinds (character scope only, always permanent): concept, skill, gear, frailty, and PC-only
      goal/motive/nemesis - top-level slots on the character (no parent). One active
      concept/frailty/goal/motive/nemesis each. Depth growth = a child under an existing tag (same kind),
      allowed any time; a NEW top-level skill/gear for the PC is breadth growth - refused mid-scenario,
      allowed between scenarios (the sheet review). Harm is a plain tag with origin 'harm'.
    update (tag_id): phrase / is_hidden / lifespan.   lapse (tag_id): crosses it out, with its children.
    consume (tag_id): a boost was used.   restore (tag_id): bring a lapsed/consumed tag back.
      Nothing is ever deleted - lapsed tags stay in history (tag(get) include_lapsed).
    get: Read tags three ways: scene_id = that scene's tags; scope (+ target_id) = one node's tag tree (a
      character's whole sheet: slots -> depth children, plus faction_tags it can draw on); neither = the full chart grouped by scope
      and target. Hidden tags only with include_hidden (never show those to the player); lapsed/consumed
      ones only with include_lapsed.
    """
    return _run("tag", action, locals())


@mcp.tool()
def location(
    action: Literal['list', 'get', 'upsert', 'connect', 'disconnect', 'promote_route'],
    campaign_id: Optional[str] = None,
    name_filter: Optional[str] = None,
    parent_location_id: Optional[str] = None,
    location_id: Optional[str] = None,
    discovered_only: Optional[bool] = None,
    location_data: Optional[dict] = None,
    connection_data: Optional[dict] = None,
    connection_id: Optional[str] = None,
    dramatic_question: Optional[str] = None,
    name: Optional[str] = None,
) -> dict:
    """Locations and the routes between them.
    
    list: List locations (location_id, name, scale_tier, parent_location_id, is_discovered, cell
      coord_x/coord_y/coord_z, terrain, is_playfield), optionally filtered by a case-insensitive name
      substring and/or parent_location_id ('' = top-level roots only). Call BEFORE location(upsert) when a
      location might already exist. For one location's grid, exits and contents use location(get).
    get: Full view of one location: path (Region > Town > Site), its cell in the parent's grid, its own
      playfield (if it is one), exits (connections + implicit grid neighbors, each with direction, miles
      or zones, time on foot, barrier), children with their cells, and who is there. Call this before
      placing something inside a playfield to see what's already where.
    upsert: Create or PARTIALLY update a location (only keys you pass change). New: campaign_id, name,
      scale_tier (sector|world|region|settlement|district|site|room|route). Optional: location_id
      (update), parent_location_id, description, terrain (road|trail|open|urban|forest|hills|desert|snow|
      marsh|mountain|underground|water), is_discovered, is_entrance, area_tags (zone names that cut across the
      tree, e.g. ['undercut river'] - place-scoped oracle tables can target them; [] clears).
    
      PLAYFIELDS: a location whose children are laid out on a grid declares
      playfield = {unit (mile|league|km|block|yard|foot|zone), cell_size (units per cell),
      x_range [min,max], y_range [min,max] (max 25 cells each; the location's own point is cell 0,0),
      levels {"0":"Ground","-1":"Cellar"} (default ground only), adjacency 'grid' (neighboring cells connect -
      rooms/zones), 'open' (every place connects straight-line - towns, open country) or 'explicit' (only
      connections - regions/point-crawl), default_terrain}.
      A child of a playfield MUST be placed: coord_x, coord_y (x+ east, y+ north) and coord_z (a declared
      level). A child of a non-playfield parent takes NO coords (an unplaced node linked by connections).
      Declare the playfield on the parent the first time you place something inside it. Placement errors
      return {"rejected": true, "errors": [...]} with nothing written. Legacy 'connections' list is
      accepted and converted to connection rows; prefer location(connect).
    connect: Create or partially update a connection between two locations (two-way unless one_way=true).
      Keys: from_location_id, to_location_id, kind (road|trail|path|open|door|gate|passage|stairs|ladder|
      climb|bridge|ford|river|sea|tunnel|secret|portal|blocked), terrain (overrides the destination's),
      distance + distance_unit (only when the coordinates don't already give it - e.g. a winding road),
      is_discovered (false for a hidden route), description, barrier {description, likelihood?, tag?} - an
      obstacle on the route: crossing it is an action graded by the oracle (likelihood = how likely the PC
      gets across: certain .. impossible). kind 'blocked' cancels an implicit grid adjacency (a wall between two zones). An existing
      connection between the same pair is updated, not duplicated; pass connection_id to edit one.
    disconnect: Delete a connection (a collapsed bridge, a sealed door).
    promote_route: Turn a connection (the road between A and B) into its own location (scale_tier='route') with a
      Dramatic Question - for when the journey itself becomes a scene. A-B becomes A-route-B.
    """
    return _run("location", action, locals())


@mcp.tool()
def travel(
    action: Literal['plan', 'go'],
    campaign_id: Optional[str] = None,
    to_location_id: Optional[str] = None,
    from_location_id: Optional[str] = None,
    mode: Optional[str] = None,
    character_id: Optional[str] = None,
    barriers_resolved: Optional[bool] = None,
) -> dict:
    """Travel: plan a trip, or move a character.
    
    plan: Read-only route + travel time (default from the PC's current location). mode: foot|mounted|wagon|
      boat|flying. Returns legs (kind, terrain, miles, hours, barrier), total time, straight-line distance
      and compass direction, and every barrier on the way. Time = distance / speed for that mode on that
      terrain (house defaults). Zone-scale moves report zones, not hours.
    go: MOVE a character (sets their current location), computing the route and travel time, and mark
      the destination, the locations passed through and the connections used as discovered. If the route
      crosses a barrier it REFUSES (nothing moved) until each barrier's overcome is resolved in play - then
      call again with barriers_resolved=true. frame_scene also moves the PC(s) to the scene's location.
      The trip's time goes onto the campaign clock automatically (game_time in the reply). Campaigns
      with a free-text calendar can't be advanced by arithmetic: the time is owed instead - put the new
      in-world time in campaign(set_time) or the next frame_scene start_time. Don't add travel time
      by hand on top of an automatic advance.
    """
    return _run("travel", action, locals())


@mcp.tool()
def clock(
    action: Literal['create', 'advance', 'list', 'close'],
    campaign_id: Optional[str] = None,
    scope: Optional[str] = None,
    target_id: Optional[str] = None,
    kind: Optional[str] = None,
    label: Optional[str] = None,
    max: Optional[int] = None,
    current: Optional[int] = None,
    direction: Optional[str] = None,
    delta: Optional[int] = None,
    reason: Optional[str] = None,
    clock_id: Optional[str] = None,
    include_closed: Optional[bool] = None,
) -> dict:
    """Clocks: countdowns and progress tracks.
    
    create: Start a clock. scope: campaign | arc | scenario | scene | conflict | actor | character | location
      (target_id = that thing's id; ignored for campaign). kind: doom (something bad lands when it fills),
      custom, resolve (a Resolve track - drains toward 0), progress/agenda (arcs, scenarios and actors
      already get theirs automatically - only one each). label = what happens when it fills, e.g.
      "The river crests". direction defaults to drain for resolve (starts full), fill otherwise (starts 0).
      Clocks scoped to a scene/scenario/arc close automatically when it resolves; others use clock(close).
    advance: Move a clock by delta (negative steps it back); clamped to [0, max]. Identify it by clock_id,
      or by scope ('arc' | 'scenario' | 'actor') + target_id for that thing's own progress/agenda clock.
      Returns clock_full (fill clocks) / clock_empty (drain clocks) and status 'completed' at the end - a
      signal to check the fiction (scenario(resolve)/arc(resolve), pay off a doom clock), not an automatic
      trigger.
    list: Every clock in the campaign (open ones unless include_closed), optionally filtered by scope/target.
    close: Close a clock for good (a doom clock that was paid off or averted, a custom track no longer in play).
    """
    return _run("clock", action, locals())


@mcp.tool()
def lorebook(
    action: Literal['search', 'upsert', 'promote'],
    campaign_id: Optional[str] = None,
    query: Optional[str] = None,
    title: Optional[str] = None,
    keyword_tags: Optional[str] = None,
    content: Optional[str] = None,
    is_provisional: Optional[bool] = None,
    entry_id: Optional[str] = None,
) -> dict:
    """Lorebook: established world facts.
    
    search (query): Find lorebook entries (canon or provisional) whose tags/title/content match any of the
      keywords in query.
    upsert: Create/update a lorebook entry. Set is_provisional=True for improvised details not yet promoted to canon.
    promote: Promote a provisional lorebook entry to canon (is_provisional -> False) after the player references it again.
    """
    return _run("lorebook", action, locals())


@mcp.tool()
def story(
    action: Literal['source', 'save', 'get', 'list', 'book'],
    campaign_id: Optional[str] = None,
    scenario: Optional[str] = None,
    from_scene: Optional[int] = None,
    to_scene: Optional[int] = None,
    scenario_id: Optional[str] = None,
    title: Optional[str] = None,
    body_markdown: Optional[str] = None,
    part: Optional[int] = None,
    of_parts: Optional[int] = None,
    version: Optional[int] = None,
) -> dict:
    """Stories: write finished scenarios up as prose, and collect them into the campaign book.
    
    source: Story chat ("> Story: <campaign>"): everything a short story of ONE finished scenario may draw on, in play
      order - every scene's turns (player input + your narration as logged), scene summaries, location, who was there,
      the PC and cast public tags, the scenario's outcome and stakes_outcome. secrets.may_use came out in play;
      secrets.hint_only never did and still matter - foreshadow at most, never state. scenario = scenario_id or title
      (default: the most recently finished). from_scene/to_scene (1-based) narrow the scenes when writing in parts -
      suggested_parts says when. existing_story is set when one is already saved. Refuses an unfinished scenario.
      Follow skill facet-storyteller.
    save: Save a story of a finished scenario - BEFORE showing it. Every part-1 save is a NEW version (older versions are
      kept; a rewrite the player asks for is a new save). Long story: save part 1 with of_parts=N, then parts 2..N in
      order - they append into the same version, which becomes current when the last part lands. body_markdown starts
      with '# Title' (added if missing). warnings flag a hint_only secret stated word for word - rewrite and save
      again. A complete save returns download_url (post it as-is) or, on a local install, file_path (tell the player
      where the file is).
    get: The saved story of a scenario: the current version (newest complete) or a named older one, with its text,
      the list of versions, any multi-part draft still in progress, and a download link (local install: the saved
      file path). has_story false = none yet.
    list: Every finished scenario in play order with its story status (current version, title, word count, how many
      versions), plus unfinished scenarios by title. Use it to pick a scenario by name or see what the book is
      missing.
    book: Book chat ("> Book: <campaign>"): the engine assembles every finished scenario's current story, in play
      order, into one markdown book (title page, contents, one chapter each) and returns the chapter list, the
      finished scenarios with no story yet (missing), total words, and a download link (local install: the saved file path). The book text is
      never retyped in chat - post the link or the path.
    """
    return _run("story", action, locals())


@mcp.tool()
def view(
    action: Literal['hud', 'map', 'recap'],
    campaign_id: Optional[str] = None,
    character_id: Optional[str] = None,
    playfield_location_id: Optional[str] = None,
    level: Optional[int] = None,
    discovered_only: Optional[bool] = None,
) -> dict:
    """Read-only views for the player and for session starts.
    
    hud: The PLAYER's HUD ("// hud"): one fixed, pre-formatted, player-safe text block - the PC's sheet
      (Resolve track, Concept, Skills with their depth tags, Gear, Frailty, Goal, Motive, Nemesis), location +
      exits, scene info + scene type, the open conflict (stakes, opposing Resolve tracks, contest score), who's
      hunting the PC (Heat), active tags in play (boosts and harm first), and a compact map of the area.
      Show "hud" verbatim in a code block, adding nothing. Never includes hidden tags, undiscovered
      places, or GM prep - get_hud_state remains YOUR (GM) view.
    map: ASCII map of a playfield (default: the one around the PC) plus the discovered-location tree.
      discovered_only=true (default) is the PLAYER view - show 'map' and 'tree' verbatim in a code block
      when the player asks for their map. discovered_only=false is the GM view (includes hidden places).
    recap: Aggregate everything needed for a 'Previously on...' recap when a NEW chat opens for an
      existing campaign (there is no 'session' concept - a fresh chat means zero conversation
      history). Returns the active arc (title, dramatic_question, progress clock), the active
      scenario if genuinely still open plus its scenes and an explicit open_scene_id, recent
      resolved-scenario summaries, and the last ~10 story_events for color. Call this once, at the
      start of a new chat, instead of reconstructing context from several separate queries.
      Side effect: marks this moment as the new chat boundary and the start of a turn.
    """
    return _run("view", action, locals())


@mcp.tool()
def names(
    action: Literal['style', 'generate'],
    campaign_id: Optional[str] = None,
    style: Optional[str] = None,
    kind: Optional[str] = None,
    description: Optional[str] = None,
    seeds: Optional[list] = None,
    append_seeds: Optional[list] = None,
    parts: Optional[dict] = None,
    count: Optional[int] = None,
    mode: Optional[str] = None,
) -> dict:
    """Names: per-campaign naming styles and a name generator.
    
    style: Create or revise a NAMING STYLE that names(generate) draws from - one per people/culture and per kind of
      place ("Hill dwarves", "Imperial nobility", "Marsh villages"). Keyed on campaign + style (case-insensitive);
      only what you pass changes. kind: person|place|faction|other. description: what the names sound like, in
      plain words ("hard consonants, short, Norse edge"). seeds: 20-60 example names (replaces the list) - write
      them yourself, deliberately AWAY from the usual fantasy defaults (no Elara/Kael/Thorne/Lyra/-wyn soup), or
      use the player's pasted batch. append_seeds: add names to the list - a pasted block from a name-generator
      site works (one per line or comma-separated). parts: {roots: [...], suffixes: [...]} for compound names
      (Harrow + -mere -> Harrowmere; a suffix starting with a space makes two words: ' Cross'); {} clears.
    generate: EVERY new name - NPC, place, faction, ship, tavern - comes from here; never invent one yourself. Returns
      candidates in the campaign's naming style: a few unused seed names, mostly NEW names generated from the
      seeds' letter patterns, plus root+suffix compounds when the style has parts. Names already in the campaign
      (and near-misses: Kael/Kaelen) are never offered. Pick the one that fits and use it as given (light tweaks
      only). count default 8 (max 20). mode: mix (default) | new | seed | parts. No style -> lists the campaign's
      styles. No fitting style (a new people or region)? Create one with names(style) first.
    """
    return _run("names", action, locals())


@mcp.tool()
def reveal(
    action: Literal['trigger', 'clue', 'npc_knowledge'],
    campaign_id: Optional[str] = None,
    scope: Optional[str] = None,
    parent_id: Optional[str] = None,
    reveal_id: Optional[str] = None,
    discovery_context: Optional[str] = None,
    clue: Optional[str] = None,
    npc_id: Optional[str] = None,
    fact: Optional[str] = None,
) -> dict:
    """Secrets and what characters know.
    
    trigger: scope: 'scenario' (reveals_json) or 'arc' (long_fuse_reveals_json). Marks the matching reveal_id
      as revealed and records how it was discovered.
    clue: The PC caught a piece of an unfound secret (a partial surfacing, an overheard scrap). Logged
      against the secret; you decide when the pieces add up (then reveal(trigger)).
    npc_knowledge: Add a fact/secret to an NPC's knowledge_graph (things they now know / have revealed).
    """
    return _run("reveal", action, locals())


@mcp.tool()
def change(
    action: Literal['propose', 'commit', 'withdraw'],
    campaign_id: Optional[str] = None,
    kind: Optional[str] = None,
    rationale: Optional[str] = None,
    payload: Optional[dict] = None,
    target_id: Optional[str] = None,
    displaces_id: Optional[str] = None,
    proposal_id: Optional[str] = None,
    reason: Optional[str] = None,
) -> dict:
    """Proposals: big world changes the player agrees to before they happen.
    
    propose: After Session Zero, ground-rule changes are PROPOSED one turn and COMMITTED on a later one, after the
      player agrees. kind:
        core_truth_add     payload {title, rule, wrong_examples?}; at the 12-truth cap pass displaces_id
        core_truth_edit    target_id = truth_id; payload with any of title, rule, wrong_examples, sort_order
        core_truth_remove  target_id = truth_id
        actor_retire       target_id = roster actor (id or exact name); payload {reason}
        lethality_change   payload {lethality: off|declared|gritty}
      rationale: one line on why, as the player will read it. Then show the player the change and ask.
    commit: Apply a pending proposal the player agreed to. Refused on the same turn it was proposed.
    withdraw: Drop a pending proposal (the player declined, or events overtook it).
    """
    return _run("change", action, locals())


@mcp.tool()
def world_actor(
    action: Literal['upsert', 'list', 'record_action', 'poke', 'vacuum', 'resolve_draft'],
    campaign_id: Optional[str] = None,
    actor: Optional[dict] = None,
    state: Optional[str] = None,
    character_id: Optional[str] = None,
    summary: Optional[str] = None,
    event_id: Optional[str] = None,
    clock_delta: Optional[int] = None,
    current_move: Optional[str] = None,
    secrets: Optional[list] = None,
    downgrade_to_hint: Optional[bool] = None,
    target_id: Optional[str] = None,
    what: Optional[str] = None,
    channel: Optional[str] = None,
    source_id: Optional[str] = None,
    apparent_source_id: Optional[str] = None,
    delay_hours: Optional[float] = None,
    lands_between_hours: Optional[list] = None,
    new_target: Optional[dict] = None,
    left_by_id: Optional[str] = None,
    what_ground: Optional[str] = None,
    notes: Optional[str] = None,
    decline: Optional[bool] = None,
    note: Optional[str] = None,
) -> dict:
    """World Actors: the powers that move offscreen.
    
    upsert: World Actors roster: add a character as a world actor, or partially update its entry.
      actor: character_id (create the character with character(upsert) first), lane ('rival' = an
      independent power; 'asset' = an organization the PC owns/runs - outside the cap, never dormant),
      state (active|dormant|retired), agenda (required on add: what it wants), current_move (what it's
      doing now), clock_max/clock_current (agenda clock), tempo (fast|steady|slow), face_id
      (the character who fronts it - also made a member), home_location_id, members (character_ids to add as
      members; factions/organizations only - remove one with relationship(leave)), reason (for dormant).
      Retiring an actor already on the roster needs change(propose, kind=actor_retire) + a later commit. Active rivals are capped
      (default 8) - over the cap is rejected with a bench_suggestion.
    list: The World Actors roster (active / dormant / retired), with the active count vs the cap and the
      world clock. Each actor lists its pending_events (event_ids to write up with world_actor(record_action)).
      Pass character_id for one actor in detail: relations, recent events, beliefs, open assignments,
      and the secrets it wrote that are still unfound.
    record_action: Write up what a world actor did offscreen. event_id = the pending item (from resolve_scene's or
      scenario(resolve)'s "world" block, a woken actor's catch-up, or world_actor(list) pending_events);
      omit for an ad-hoc action. summary = one line of what it did. Full actions (stir, forced, reaction,
      wake, catch_up) MUST write at least one secret: [{truth, discovery_paths: [...]}] - a fact the PC
      could learn later; paths may be structured {kind: rumor|message|visitor|sighting|evidence|
      public_news, source_id (character or location; required for visitor/sighting/evidence), note} so the
      world can push it toward the PC. Secrets always go to the arc's long-fuse list, even mid-scenario -
      they surface, take clues, and reveal from there; the scenario pulls one in only if it bears on its
      question (scenario(update_prep) / scenario(frame) entry {reveal_id, from_arc: true}). clock_delta advances its agenda clock (clock_full in the reply = the agenda
      lands). Hints need only the summary. No believable action? downgrade_to_hint=true. In the actor's
      own MEANWHILE scene this is the on-screen move: secret required, no downgrade; pass the actor's
      pending event_id if they have one.
    poke: Something happens TO a character offscreen - a message, a provocation, a deed, news reaching
      them. target_id: an actor, plain NPC, or 'pc' (news for the player character). channel: rumor,
      message, visitor, sighting, evidence, public_news, report, direct. Timing: neither = lands now;
      delay_hours = lands after N in-world hours; lands_between_hours [min, max] = lands at a hidden moment
      in that window. source_id = who really did it; apparent_source_id = who the target will BELIEVE did
      it (framing). A landed poke gets a guaranteed reaction at the next scene end and wakes a dormant
      target. target_id null + new_target {name, agenda, entity_type?, concept?, tempo?,
      home_location_id?, disposition_to_pc} = the target has no record yet - created as an active actor
      (disposition_to_pc -5..+5 is required once a PC exists, same as character(upsert)). A target present in
      the current scene = play its reaction now (nothing queued). PC news surfaces in a fitting scene
      (message/report/public_news only in incoming scenes).
    vacuum: Mark ground an actor left empty (its turf, trade, seat) outside a scenario close. Every scenario end
      checks open vacuums for a successor (unlikely at first, rising).
    resolve_draft: Close a newcomer or succession draft from scenario(resolve)'s world block. Create the new actor
      first (character(upsert), then world_actor(upsert)), then pass its character_id here - it gets a
      catch-up action owed and a succession fills its vacuum. decline=true: nobody comes after all.
    """
    return _run("world_actor", action, locals())


@mcp.tool()
def pc_asset(
    action: Literal['assign', 'delivery'],
    campaign_id: Optional[str] = None,
    asset_id: Optional[str] = None,
    task: Optional[str] = None,
    member_id: Optional[str] = None,
    assignment_id: Optional[str] = None,
    status: Optional[str] = None,
    result: Optional[str] = None,
    every_hours: Optional[float] = None,
    channel: Optional[str] = None,
    note: Optional[str] = None,
    active: Optional[bool] = None,
) -> dict:
    """The PC's own organizations: tasks and scheduled reports.
    
    assign: A task the PC gave one of their own organizations (a PC asset), optionally a specific member. Open
      assignments make the asset likelier to act offscreen; results come back as reports. Pass
      assignment_id to update it (status open|done|dropped, result).
    delivery: A PC asset reports in on a schedule (every_hours of in-world time - 24 = daily). Each report lands
      as news to the PC, bundling the asset's assignments, or a routine report when nothing's new.
    """
    return _run("pc_asset", action, locals())


@mcp.tool()
def oracle_table(
    action: Literal['roll', 'list', 'upsert', 'append', 'retire', 'reactivate'],
    campaign_id: Optional[str] = None,
    trigger_event: Optional[str] = None,
    category: Optional[str] = None,
    location_id: Optional[str] = None,
    scene_id: Optional[str] = None,
    category_filter: Optional[str] = None,
    include_retired: Optional[bool] = None,
    table_json: Optional[list] = None,
    is_dynamic: Optional[bool] = None,
    scope_type: Optional[str] = None,
    scope_value: Optional[str] = None,
    trigger_events: Optional[list] = None,
    cadence_backstop_scenes: Optional[int] = None,
    additive: Optional[bool] = None,
    entry: Any = None,
    reason: Optional[str] = None,
) -> dict:
    """Inspiration tables: roll them at checkpoints, and keep them tuned.
    
    roll: Before inventing content at a checkpoint, roll the tables that answer it. trigger_event: scene_open |
      travel | search | complication | npc_creation | pc_creation | scenario_framing | twist | heat_band |
      actor_offscreen (only tables tagged with it are candidates), or category to roll one table by name.
      Place = location_id, else the scene's, else the PC's. Most specific wins: area_tag > terrain > this/parent
      location > campaign-wide; every table in the winning tier is rolled. Results are logged. Use the result -
      weave it in, don't override it.
    list: Every active Oracle table with its conditions (trigger_events, scope, backstop + scenes since last
      roll), entry_count and a 3-entry preview - check before creating a near-duplicate. category_filter is a
      substring match; trigger_event filters to tables answering that moment; include_retired shows retired.
    upsert: Create or revise an Oracle table, keyed on (campaign_id, category) - an existing category is updated in
      place and only what you pass changes (omit table_json to change conditions only; to add ONE entry use
      oracle_table(append)). Check oracle_table(list) first.
      Conditions travel as data: trigger_events = the moments it answers (scene_open, travel, search,
      complication, npc_creation, pc_creation, scenario_framing, twist, heat_band, actor_offscreen; [] clears).
      scope_type location|terrain|area_tag + scope_value for place-bound tables ('none' clears) - area_tag is a
      zone set on locations via location(upsert, area_tags). cadence_backstop_scenes = GM alert after N scenes
      unrolled (0 clears). Starter tables (action_theme, sensory_detail, hazards, npc_motivation, plot_twist,
      newcomers) get approved default triggers when created without trigger_events. is_dynamic=True for
      tables made mid-campaign.
      additive=True: the table rolls ALONGSIDE the general tables that answer the same moment instead of
      replacing them - use it for ENCOUNTER tables (forest travel: the forest encounter table plus the usual
      hazards/sensory roll). Normally the most specific matching tables win and the rest are passed over;
      additive tables form their own layer (most specific additive tier wins, so a room's own encounter table
      beats the whole dungeon's). Weighted entries [{"value": ..., "weight": 6, "tier": "common"}] make some
      results rarer.
    append: Add ONE entry to an existing table (string, or {value, weight} for weighted tables) without resending
      the whole list. Duplicates are refused.
    retire: Stop a table from firing (reversible - oracle_table(reactivate) brings it back). Never deletes.
    reactivate: Bring a retired table back.
    """
    return _run("oracle_table", action, locals())


@mcp.tool()
def core_truth(
    action: Literal['list', 'upsert', 'remove'],
    campaign_id: Optional[str] = None,
    title: Optional[str] = None,
    rule: Optional[str] = None,
    wrong_examples: Optional[list] = None,
    truth_id: Optional[str] = None,
    add_wrong_example: Optional[str] = None,
    sort_order: Optional[int] = None,
) -> dict:
    """Core truths: the campaign's non-negotiable rules of the world.
    
    list: The campaign's CORE TRUTHS (capped at 12) and its day rhythm. "// canon": show "text" verbatim
      in a code block, adding nothing. Core truths are player-known world rules - never secrets.
    upsert: Create (omit truth_id) or edit (pass truth_id) a CORE TRUTH: a world rule that defies what a
      typical story would assume, pushed into every get_hud_state. Write `rule` as a working rule in
      plain terms (<=700 chars), not lore; background stays in the lorebook. wrong_examples: up to 6
      exact phrasings that would break it ("Grak wakes at dawn"). On edit only passed fields change;
      add_wrong_example appends one phrasing (use it when the player corrects a slip). Cap: 12 per
      campaign - the engine refuses a 13th. DIRECT WRITES ONLY DURING SESSION ZERO; afterwards use
      change(propose) (add_wrong_example alone on an existing truth is still allowed directly).
    remove: Delete a core truth during Session Zero. Afterwards: change(propose, kind=core_truth_remove).
    """
    return _run("core_truth", action, locals())



def _slim_schema(s):
    """Advertised schemas only: drop pydantic's auto titles and null defaults, and fold anyOf[X, null] into
    type [X, null]. Same accepted inputs, less text in the catalog the model reads every turn; the
    pydantic model behind each tool still does the real validation."""
    if isinstance(s, list):
        return [_slim_schema(x) for x in s]
    if not isinstance(s, dict):
        return s
    s = {k: ({p: _slim_schema(v2) for p, v2 in v.items()} if k == "properties" else _slim_schema(v))
         for k, v in s.items() if k != "title"}  # "properties" keys are param names (a param may be called title)
    alts = s.get("anyOf")
    if alts and len(alts) == 2 and {"type": "null"} in alts:
        other = [x for x in alts if x != {"type": "null"}][0]
        if isinstance(other.get("type"), str):  # keep null legal: some clients send it for "not set"
            s.pop("anyOf")
            s = {**other, **s, "type": [other["type"], "null"]}
    if "default" in s and s["default"] is None:
        s.pop("default")
    return s


for _tool in mcp._tool_manager.list_tools():
    _tool.parameters = _slim_schema(_tool.parameters)


if LOCAL_MODE:
    mcp.run(transport="stdio")

elif HTTP_MODE:
    import uvicorn

    class LibreChatUserScopeMiddleware:
        """Pure ASGI middleware (NOT Starlette's BaseHTTPMiddleware, which can run the inner
        app in a separate task where contextvar propagation has had historical edge cases).
        This runs the downstream app straight-line in the same coroutine, so the contextvar set
        below is guaranteed visible to every db.* call made while handling this one request."""

        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                await self.app(scope, receive, send)
                return
            headers = dict(scope.get("headers") or [])
            raw_uid = headers.get(b"x-librechat-user-id")
            token = db.set_current_user_id(raw_uid.decode() if raw_uid else None)
            try:
                await self.app(scope, receive, send)
            finally:
                db.reset_current_user_id(token)

    app = LibreChatUserScopeMiddleware(mcp.streamable_http_app())
    level = mcp.settings.log_level.lower()
    # v12: story/book downloads on their OWN listener (dl.py), never this MCP port. Loopback by default;
    # published by a reverse proxy that routes /dl/* here (see FACET_PUBLIC_URL).
    import asyncio
    import dl
    servers = [uvicorn.Server(uvicorn.Config(app, host=mcp.settings.host, port=mcp.settings.port, log_level=level))]
    dl_port = int(os.environ.get("FACET_DL_PORT", "8814"))
    if dl_port:
        servers.append(uvicorn.Server(uvicorn.Config(dl.app, host=os.environ.get("FACET_DL_HOST", "127.0.0.1"),
                                                     port=dl_port, log_level=level)))

    async def _serve_all():
        await asyncio.gather(*(s.serve() for s in servers))

    asyncio.run(_serve_all())
