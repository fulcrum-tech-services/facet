-- SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Solo RPG - SQLite schema.
-- This file is the CURRENT shape for a fresh DB. Fresh DBs are stamped PRAGMA user_version =
-- db.SCHEMA_VERSION; later shape changes ship as numbered steps in db.MIGRATIONS (never edit an
-- already-shipped step).

PRAGMA foreign_keys = ON;

-- Campaign Core
CREATE TABLE IF NOT EXISTS campaigns (
    campaign_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    genre_tone TEXT NOT NULL,
    content_boundaries_json TEXT DEFAULT '{}',
    schema_version INTEGER DEFAULT 2,
    start_date TEXT NOT NULL,
    current_game_time TEXT NOT NULL,
    active_arc_id TEXT,
    active_scenario_id TEXT,
    -- v5: chat-boundary tracking. Incremented by resolve_scene, reset by get_recap_context (a new chat).
    -- Bookkeeping only since Drop 7 (new chats are once per scenario, set by the prompt).
    scenes_since_last_chat_boundary INTEGER DEFAULT 0,
    last_chat_boundary_at TIMESTAMP,
    -- Start of the latest player turn, stamped by begin_turn (Drop 7; was get_chat_boundary_status).
    -- The proposal gate reads it: commit_change needs a turn begun after the proposal.
    last_turn_at TIMESTAMP,
    pending_travel_hours REAL DEFAULT 0,          -- v8: travel time owed to the free-text calendar
    day_rhythm_json TEXT,                         -- v9: whose waking day the clock is read against
    world_clock_hours REAL DEFAULT 0,             -- v10: hours since campaign start (pokes land on it)
    actor_settings_json TEXT,                     -- v10: World Actor knobs
    -- Direct core-truth writes allowed until Session Zero is done; lethality is the
    -- PC-death setting (changed after Session Zero only via a lethality_change proposal).
    session_zero_done_at TIMESTAMP,
    lethality TEXT NOT NULL DEFAULT 'declared' CHECK(lethality IN ('off', 'declared', 'gritty')),
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'ended')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Arcs & Progress Clocks
CREATE TABLE IF NOT EXISTS arcs (
    arc_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    title TEXT NOT NULL,
    dramatic_question TEXT NOT NULL,
    status TEXT CHECK(status IN ('active', 'completed', 'failed')) DEFAULT 'active',
    arc_aspects_json TEXT DEFAULT '[]',
    key_factions_json TEXT DEFAULT '[]',
    long_fuse_reveals_json TEXT DEFAULT '[]',
    next_scenario_hooks_json TEXT DEFAULT '[]',
    arc_summary TEXT,
    -- v6 (Lazy DM prep overhaul): arc archetype (rise/survival/siege/exploration/intrigue/war/journey/
    -- revenge) biases which scenario archetypes fit under it; retrospective_json is the structured
    -- close-out written by resolve_arc (every open thread/unrevealed reveal: resolved/carried/dropped).
    archetype TEXT,
    retrospective_json TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (campaign_id) REFERENCES campaigns(campaign_id)
);

-- Scenarios (Complete Adventures)
CREATE TABLE IF NOT EXISTS scenarios (
    scenario_id TEXT PRIMARY KEY,
    arc_id TEXT NOT NULL,
    title TEXT NOT NULL,
    inciting_incident TEXT NOT NULL,
    dramatic_question TEXT NOT NULL,
    status TEXT CHECK(status IN ('active', 'completed', 'failed')) DEFAULT 'active',
    cast_json TEXT DEFAULT '[]',
    key_locations_json TEXT DEFAULT '[]',
    plot_threads_json TEXT DEFAULT '[]',
    reveals_json TEXT DEFAULT '[]',
    scenario_aspects_json TEXT DEFAULT '[]',
    scenario_summary TEXT,
    -- v6 (Lazy DM 8-step prep): archetype is the scenario's declared content shape (build/delve/heist/
    -- rescue/siege/hunt/diplomacy/journey/mystery) - a different axis from the per-turn RESOLUTION
    -- STRUCTURE CHECK. NULL = legacy scenario framed before v6 (validated leniently, warnings only).
    archetype TEXT,
    pc_hooks_json TEXT DEFAULT '[]',
    potential_scenes_json TEXT DEFAULT '[]',
    opposition_json TEXT DEFAULT '[]',
    stakes_json TEXT DEFAULT '{}',
    retrospective_json TEXT,
    arc_question_status TEXT,  -- v8: arc progress checkpoint written by resolve_scenario
    -- v5: the one scene actually open right now in this scenario, if any. Set by frame_scene,
    -- cleared by resolve_scene. frame_scene refuses to create a second scene while this is set
    -- and that scene is still 'active' - this is what stops a scenario ever having two
    -- concurrently-active scenes (a real data-integrity bug observed in play before this existed).
    active_scene_id TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (arc_id) REFERENCES arcs(arc_id)
);

-- Scenes
CREATE TABLE IF NOT EXISTS scenes (
    scene_id TEXT PRIMARY KEY,
    scenario_id TEXT NOT NULL,
    location_id TEXT,
    dramatic_question TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT,
    scene_summary TEXT,
    status TEXT CHECK(status IN ('active', 'resolved')) DEFAULT 'active',
    bookkeeping_note TEXT,     -- v8 checkpoints
    question_status TEXT,
    elapsed_hours REAL,
    world_clock_at REAL,
    incoming INTEGER DEFAULT 0,
    -- Scene Type die (Loner d6: 1-3 dramatic, 4-5 quiet, 6 meanwhile), rolled by resolve_scene
    -- into the CLOSING scene's next_scene_type; frame_scene copies it into the new scene's scene_type.
    -- focus_actor_id = whose Meanwhile it is (the PC isn't on stage).
    scene_type TEXT CHECK(scene_type IS NULL OR scene_type IN ('dramatic', 'quiet', 'meanwhile')),
    next_scene_type TEXT CHECK(next_scene_type IS NULL OR next_scene_type IN ('dramatic', 'quiet', 'meanwhile')),
    focus_actor_id TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (scenario_id) REFERENCES scenarios(scenario_id),
    FOREIGN KEY (location_id) REFERENCES locations(location_id)
);

-- Characters & Entities (Bronze Rule)
CREATE TABLE IF NOT EXISTS characters (
    character_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    name TEXT NOT NULL,
    entity_type TEXT CHECK(entity_type IN ('pc', 'npc', 'faction', 'organization', 'subordinate')) DEFAULT 'npc',
    -- hydration (D8): aspect_only = Concept tag only; full_sheet = Concept + 1+ Skill + 1+ Frailty tag (engine-checked)
    hydration_status TEXT CHECK(hydration_status IN ('aspect_only', 'full_sheet')) DEFAULT 'aspect_only',
    voice_and_mannerisms TEXT,
    knowledge_graph_json TEXT DEFAULT '[]',
    current_location_id TEXT, -- v7: where this character is now (travel_to_location / frame_scene)
    heat INTEGER NOT NULL DEFAULT 0,  -- per-faction attention on the PC; any entity can be a faction
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'dead')),  -- D13: successor PCs
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (campaign_id) REFERENCES campaigns(campaign_id)
);

-- Relationships
CREATE TABLE IF NOT EXISTS relationships (
    relationship_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    source_entity_id TEXT NOT NULL,
    target_entity_id TEXT NOT NULL,
    target_type TEXT CHECK(target_type IN ('character', 'faction', 'organization', 'subordinate', 'location')) DEFAULT 'character',
    disposition_score INTEGER DEFAULT 0,
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    -- v11 (design §23): the hidden derived band tag on the source ("Wary of Rook"); NULL at score 0.
    current_tag_id TEXT,
    FOREIGN KEY (campaign_id) REFERENCES campaigns(campaign_id)
);

-- Hierarchical 3D Locations & Edges
CREATE TABLE IF NOT EXISTS locations (
    location_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    parent_location_id TEXT,
    name TEXT NOT NULL,
    scale_tier TEXT CHECK(scale_tier IN ('sector', 'world', 'region', 'settlement', 'district', 'site', 'room', 'route')) NOT NULL,
    -- v7 (playfields): coord_x/y/z are this location's CELL in its PARENT's playfield grid (x+ east,
    -- y+ north, z = one of the parent's declared levels). NULL = unplaced point-crawl node. Older
    -- DBs keep the original DEFAULT 0; db.py always writes these explicitly. coordinate_unit is
    -- derived from the parent's playfield unit (display only).
    coordinate_unit TEXT,
    coord_x INTEGER,
    coord_y INTEGER,
    coord_z INTEGER,
    is_discovered BOOLEAN DEFAULT 1,
    description TEXT,
    connections_json TEXT DEFAULT '[]', -- LEGACY (pre-v7); superseded by the connections table
    playfield_json TEXT,                -- v7: non-NULL = this location is a playfield (grid for its children)
    terrain TEXT,                       -- v7: terrain of this location's cell (travel-time input)
    is_entrance INTEGER DEFAULT 0,      -- v7: flagged children are the only enter/exit links to the parent
    area_tags_json TEXT,                -- thematic zones cutting across the tree; oracle table scope
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (campaign_id) REFERENCES campaigns(campaign_id),
    FOREIGN KEY (parent_location_id) REFERENCES locations(location_id)
);


-- Oracle Selection Tables
CREATE TABLE IF NOT EXISTS oracle_tables (
    oracle_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    category TEXT NOT NULL,
    is_dynamic BOOLEAN DEFAULT 0,
    table_json TEXT NOT NULL,
    -- Conditions live as data on the table. Scope (Type A recurring tables):
    -- area_tag > terrain > parent-location chain > campaign fallback. trigger_events_json = list of
    -- named events the table answers (scene_open, travel, search, complication, npc_creation,
    -- pc_creation, scenario_framing, twist, heat_band, actor_offscreen). Retire = is_active 0.
    scope_type TEXT CHECK(scope_type IS NULL OR scope_type IN ('location', 'terrain', 'area_tag')),
    scope_value TEXT,
    trigger_events_json TEXT DEFAULT '[]',
    cadence_backstop_scenes INTEGER,
    is_active INTEGER NOT NULL DEFAULT 1,
    last_rolled_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    -- v8 (Drop 7): 1 = rolls ALONGSIDE the general tables answering the same moment (encounter tables);
    -- resolved as its own layer (most specific additive tier wins). 0 = the general layer.
    additive INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (campaign_id) REFERENCES campaigns(campaign_id)
);

-- Name styles (v9, Drop 7): per-campaign naming styles - a seed list per people / place type, optional
-- root+suffix parts - that generate_names draws from. Keep in step with db._NAME_STYLES_DDL.
CREATE TABLE IF NOT EXISTS name_styles (
    style_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    style_key TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'person' CHECK(kind IN ('person', 'place', 'faction', 'other')),
    description TEXT,
    seeds_json TEXT NOT NULL DEFAULT '[]',
    parts_json TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP,
    UNIQUE (campaign_id, style_key),
    FOREIGN KEY (campaign_id) REFERENCES campaigns(campaign_id)
);

-- Lorebook (RAG / Keyword Dynamic Injection)
CREATE TABLE IF NOT EXISTS lorebook (
    entry_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    title TEXT NOT NULL,
    keyword_tags TEXT NOT NULL,
    content TEXT NOT NULL,
    is_provisional BOOLEAN DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (campaign_id) REFERENCES campaigns(campaign_id)
);

-- Event Log (Turn Audit Trail — permanent, never summarized away)
CREATE TABLE IF NOT EXISTS story_events (
    event_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    turn_number INTEGER NOT NULL,
    player_input TEXT,
    mechanical_summary_json TEXT,
    narrative_text TEXT,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (campaign_id) REFERENCES campaigns(campaign_id),
    FOREIGN KEY (scene_id) REFERENCES scenes(scene_id)
);

-- Scene <-> present-NPC join (who's actually in a scene, for Arbiter/Showrunner grounding).
-- frame_scene's present_npc_ids param and update_scene_npcs both write here.
CREATE TABLE IF NOT EXISTS scene_npcs (
    scene_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    PRIMARY KEY (scene_id, character_id),
    FOREIGN KEY (scene_id) REFERENCES scenes(scene_id),
    FOREIGN KEY (character_id) REFERENCES characters(character_id)
);

CREATE INDEX IF NOT EXISTS idx_scene_npcs_scene ON scene_npcs(scene_id);
CREATE INDEX IF NOT EXISTS idx_arcs_campaign ON arcs(campaign_id);
CREATE INDEX IF NOT EXISTS idx_scenarios_arc ON scenarios(arc_id);
CREATE INDEX IF NOT EXISTS idx_scenes_scenario ON scenes(scenario_id);
CREATE INDEX IF NOT EXISTS idx_characters_campaign ON characters(campaign_id);
CREATE INDEX IF NOT EXISTS idx_relationships_campaign ON relationships(campaign_id);
CREATE INDEX IF NOT EXISTS idx_locations_campaign ON locations(campaign_id);

-- v7: connections between locations (replaces locations.connections_json). Two-way unless one_way.
-- kind 'blocked' cancels an implicit grid adjacency. barrier_json:
-- {likelihood, tag, description} - crossing it is a resolve_action.
CREATE TABLE IF NOT EXISTS connections (
    connection_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    from_location_id TEXT NOT NULL,
    to_location_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'path',
    terrain TEXT,
    distance REAL,          -- optional override; NULL = computed from coordinates
    distance_unit TEXT,     -- unit of distance (default mile)
    one_way INTEGER DEFAULT 0,
    is_discovered INTEGER DEFAULT 1,
    barrier_json TEXT,
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (campaign_id) REFERENCES campaigns(campaign_id),
    FOREIGN KEY (from_location_id) REFERENCES locations(location_id),
    FOREIGN KEY (to_location_id) REFERENCES locations(location_id)
);
CREATE INDEX IF NOT EXISTS idx_connections_campaign ON connections(campaign_id);
CREATE INDEX IF NOT EXISTS idx_oracle_tables_campaign ON oracle_tables(campaign_id);
CREATE INDEX IF NOT EXISTS idx_lorebook_campaign ON lorebook(campaign_id);
CREATE INDEX IF NOT EXISTS idx_story_events_campaign ON story_events(campaign_id);
CREATE INDEX IF NOT EXISTS idx_story_events_scene ON story_events(scene_id);

-- v9 (2026-12-14): core truths - a small, capped set of world rules that defy default assumptions
-- (nocturnal goblins, FTL takes 3 days a jump). Pushed into every get_hud_state, unlike the
-- search-only lorebook. Player-known by definition - never put secrets here.
CREATE TABLE IF NOT EXISTS core_truths (
    truth_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(campaign_id),
    title TEXT NOT NULL,
    rule TEXT NOT NULL,
    wrong_examples_json TEXT DEFAULT '[]',
    sort_order INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_core_truths_campaign ON core_truths(campaign_id);


-- The single roll log: yes/no questions, resolve_action rolls, table draws, twists.
-- Engine-internal background checks (stir, wake, surfacing) still log to actor_events instead.
-- The twist counter is DERIVED from this table (extreme-band PC-facing rolls since max(scene start,
-- last kind='twist' row)) - no stored counter.
CREATE TABLE IF NOT EXISTS oracle_log (
    log_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(campaign_id),
    question TEXT NOT NULL,          -- the question / the action / the table category
    likelihood TEXT,                 -- NULL for table draws
    answer TEXT NOT NULL,            -- band for yes_no/action; drawn entry text for table
    kind TEXT NOT NULL DEFAULT 'yes_no' CHECK(kind IN ('yes_no', 'action', 'table', 'twist')),
    scene_id TEXT,
    category TEXT,
    trigger_event TEXT,
    band TEXT,
    tags_json TEXT,                  -- tags the roller said it weighed (16a audit)
    stakes TEXT,
    lethal INTEGER DEFAULT 0,
    conflict_id TEXT,
    consumed_tag_ids_json TEXT,
    result_json TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_oracle_log_scene ON oracle_log(scene_id, kind);
CREATE INDEX IF NOT EXISTS idx_oracle_log_campaign ON oracle_log(campaign_id);

-- v10: World Actors. Roster rows are keyed
-- by character_id - the actor IS a character; this table carries only what the engine schedules on.
CREATE TABLE IF NOT EXISTS world_actors (
    character_id TEXT PRIMARY KEY REFERENCES characters(character_id),
    campaign_id TEXT NOT NULL REFERENCES campaigns(campaign_id),
    lane TEXT NOT NULL DEFAULT 'rival',            -- rival | asset (PC-owned org: outside the cap, never dormant)
    state TEXT NOT NULL DEFAULT 'active',          -- active | dormant | retired
    agenda TEXT,
    current_move TEXT,
    tempo TEXT DEFAULT 'steady',                   -- fast | steady | slow
    face_id TEXT,
    home_location_id TEXT,
    beliefs_json TEXT DEFAULT '[]',                -- what this actor believes about who did what to it (apparent sources)
    scenes_since_action INTEGER DEFAULT 0,
    scenarios_since_action INTEGER DEFAULT 0,
    scenarios_dormant INTEGER DEFAULT 0,
    acted_this_scenario INTEGER DEFAULT 0,
    last_action_summary TEXT,
    last_action_clock REAL,
    state_reason TEXT,
    retired_reason TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_world_actors_campaign ON world_actors(campaign_id, state);

-- Everything the engine rolled or scheduled for actors. status pending = the Showrunner owes a write-up
-- (record_actor_action resolves it); slipped = a reaction that didn't fit this scene's cap.
CREATE TABLE IF NOT EXISTS actor_events (
    event_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    character_id TEXT,
    kind TEXT NOT NULL,        -- stir|hint|stymied|reaction|wake|catch_up|forced|wake_hint|newcomer|succession
    answer TEXT,
    likelihood TEXT,
    scene_id TEXT,
    scenario_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending',   -- pending|done|downgraded|slipped
    detail_json TEXT DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    resolved_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_actor_events_pending ON actor_events(campaign_id, status);

CREATE TABLE IF NOT EXISTS pokes (
    poke_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    source_id TEXT,
    apparent_source_id TEXT,
    what TEXT NOT NULL,
    channel TEXT NOT NULL,
    lands_at REAL NOT NULL,                 -- world clock hours; for a range landing this stays hidden
    lands_window_json TEXT,                 -- the [min, max] hours the Showrunner gave (range landings)
    status TEXT NOT NULL DEFAULT 'in_transit',  -- in_transit|landed|reacting|done|delivered
    landed_at REAL,
    delivery_id TEXT,
    reaction_event_id TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_pokes_campaign ON pokes(campaign_id, status);

CREATE TABLE IF NOT EXISTS actor_relations (
    relation_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    from_id TEXT NOT NULL,
    to_id TEXT NOT NULL,
    stance TEXT NOT NULL,
    terms TEXT,
    history_json TEXT DEFAULT '[]',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    -- v11: the hidden derived stance tag on from_id ("At war with the Guild"); NULL when neutral.
    current_tag_id TEXT,
    UNIQUE(from_id, to_id)
);

-- Drop 3b: faction membership, both directions (a member may belong to several; former = history).
-- world_actors.face_id still names the face; setting it also makes that character a member.
CREATE TABLE IF NOT EXISTS memberships (
    membership_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(campaign_id),
    member_id TEXT NOT NULL REFERENCES characters(character_id),
    faction_id TEXT NOT NULL REFERENCES characters(character_id),
    role TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'former')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    ended_at TIMESTAMP,
    UNIQUE(member_id, faction_id)
);
CREATE INDEX IF NOT EXISTS idx_memberships_faction ON memberships(faction_id, status);
CREATE INDEX IF NOT EXISTS idx_memberships_member ON memberships(member_id, status);

CREATE TABLE IF NOT EXISTS assignments (
    assignment_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    member_id TEXT,
    task TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',    -- open|done|dropped
    since_clock REAL,
    result TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS standing_deliveries (
    delivery_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    every_hours REAL NOT NULL,
    next_lands_at REAL NOT NULL,
    channel TEXT NOT NULL DEFAULT 'report',
    note TEXT,
    active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS vacuums (
    vacuum_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    left_by_id TEXT,
    ground TEXT NOT NULL,
    notes TEXT,
    age_scenarios INTEGER DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',    -- open|filled|closed
    filled_by_id TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);


-- =====================================================================================================
-- Clocks, tags, conflicts, proposals, stories
-- =====================================================================================================

-- One generic clock mechanism (§17): arc/scenario progress, actor agendas, doom clocks, and Resolve
-- tracks (kind 'resolve', direction 'drain': counts down to 0 = taken out). The PC's persistent
-- Resolve 6 is a character-scoped resolve clock; opponent tracks are conflict-scoped.
CREATE TABLE IF NOT EXISTS clocks (
    clock_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(campaign_id),
    scope TEXT NOT NULL CHECK(scope IN ('campaign', 'arc', 'scenario', 'scene', 'conflict', 'actor', 'character', 'location')),
    target_id TEXT,                  -- polymorphic, validated in code (like tags.target_id)
    kind TEXT NOT NULL CHECK(kind IN ('progress', 'agenda', 'doom', 'resolve', 'custom')),
    label TEXT NOT NULL,
    current INTEGER NOT NULL DEFAULT 0,
    max INTEGER NOT NULL CHECK(max > 0),
    direction TEXT NOT NULL DEFAULT 'fill' CHECK(direction IN ('fill', 'drain')),
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'completed', 'closed')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    closed_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_clocks_target ON clocks(campaign_id, scope, target_id, status);

-- Tags (§8, §14, §20): the only character/world descriptor. A character's sheet hangs from the character
-- (scope 'character' + target_id); slots are top-level kinds; parent_tag_id = "refines" (depth). Expiry never deletes: status lapsed/consumed drops a tag out of
-- active view. 'boost' is a lifespan only (gone on first relevant use -> consumed).
CREATE TABLE IF NOT EXISTS tags (
    tag_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(campaign_id),
    scope TEXT NOT NULL CHECK(scope IN ('world', 'arc', 'scenario', 'scene', 'character', 'location', 'conflict')),
    target_id TEXT,
    parent_tag_id TEXT REFERENCES tags(tag_id),
    kind TEXT NOT NULL DEFAULT 'tag' CHECK(kind IN ('concept', 'skill', 'gear', 'frailty', 'goal', 'motive', 'nemesis', 'tag')),
    phrase TEXT NOT NULL,
    lifespan TEXT NOT NULL CHECK(lifespan IN ('permanent', 'arc', 'scenario', 'scene', 'conflict', 'boost')),
    is_hidden INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'lapsed', 'consumed')),
    lapsed_at TIMESTAMP,
    -- v11: 'relationship' / 'stance' = engine-derived from relationships / actor_relations (current_tag_id);
    -- never hand-edited (manage_tag refuses) - change them through update_relationship / set_actor_relation.
    origin TEXT CHECK(origin IS NULL OR origin IN ('roll', 'harm', 'concede', 'table', 'manual', 'relationship', 'stance')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_tags_target ON tags(campaign_id, scope, target_id, status);
CREATE INDEX IF NOT EXISTS idx_tags_parent ON tags(parent_tag_id);

-- Conflicts (§16, §20): Challenge / Contest / Conflict state that outlives a single roll and survives
-- scene cleanup. lethal is only allowed when campaigns.lethality != 'off' (D13, enforced in code).
CREATE TABLE IF NOT EXISTS conflicts (
    conflict_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(campaign_id),
    scenario_id TEXT,
    opened_scene_id TEXT,
    kind TEXT NOT NULL CHECK(kind IN ('challenge', 'contest', 'conflict')),
    stakes TEXT NOT NULL,
    lethal INTEGER NOT NULL DEFAULT 0,
    sides_json TEXT NOT NULL DEFAULT '{}',     -- {pc: [node], opposition: [node]}; node = {node_id, name, character_id?, clock_id?}
    contest_target INTEGER,                    -- contests: first to N (default 3, D11)
    tally_json TEXT,                           -- contests: {side: wins}
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'won', 'lost', 'conceded', 'abandoned')),
    outcome TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    closed_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_conflicts_open ON conflicts(campaign_id, status);

-- Proposals (§20, §21, D6): changes that need the player's buy-in. commit_change succeeds only on a
-- LATER turn: campaigns.last_turn_at must be newer than created_at.
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(campaign_id),
    kind TEXT NOT NULL CHECK(kind IN ('core_truth_add', 'core_truth_edit', 'core_truth_remove', 'actor_retire', 'lethality_change')),
    target_id TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    displaces_id TEXT,                         -- cap-hit eviction: the truth this one would replace
    rationale TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'committed', 'withdrawn')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    resolved_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_proposals_pending ON proposals(campaign_id, status);

-- Scenario stories (v12, Morgan 2026-12-17): a short story of each resolved scenario, versioned - every save is a
-- new version, older ones kept. A long story is saved in parts into ONE version (status in_progress until the last
-- part lands). The campaign book is assembled from each scenario's newest complete version.
CREATE TABLE IF NOT EXISTS scenario_stories (
    story_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    scenario_id TEXT NOT NULL REFERENCES scenarios(scenario_id),
    version INTEGER NOT NULL,
    title TEXT NOT NULL,
    body_markdown TEXT NOT NULL,
    word_count INTEGER NOT NULL DEFAULT 0,
    parts_total INTEGER NOT NULL DEFAULT 1,
    parts_received INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'complete' CHECK(status IN ('in_progress', 'complete', 'abandoned')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP,
    UNIQUE(scenario_id, version)
);
CREATE INDEX IF NOT EXISTS idx_scenario_stories_campaign ON scenario_stories(campaign_id, scenario_id);
