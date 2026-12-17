---
name: facet-scenario-architect
description: 'Use before any arc(create) or scenario(frame), at every scenario or arc close, and when gm_alerts flags mystery convergence. Lazy DM 8-step prep (start, scenes, secrets, locations, NPCs, opposition, stakes), mystery rules, retrospectives. When: Framing a new Scenario or Arc (Session Zero''s first arc and scenario, or a Resume with no open scenario); closing a Scenario or Arc (retrospective); get_hud_state shows active_scenario.mystery.convergence_due = true; the player says a plot feels convoluted or strung along by endless go-betweens; or you want the fuller guidance on revising or dropping a secret mid-scenario (section F) - resolve_scene''s secrets_review is the usual prompt.'
---

# Facet - Scenario & Arc Architect (Lazy DM 8-step)

Why this exists: left alone, scenarios drift to one shape - a hidden antagonist behind cutouts behind
reveals - whatever the story actually was. Reveals got stored as open questions with nobody real at the
bottom, and each could be met with another go-between. The fix is prep you'd trust at a real table: one
8-step checklist, run ONCE at framing. The ARCHETYPE decides what goes into each step. Mystery is one
archetype of eleven, with its own rules.

Two axes, don't conflate them: the ARCHETYPE (this skill) shapes a whole scenario. The RESOLUTION SHAPE
(single roll / Challenge / Contest / Conflict - facet-conflict-resolution) governs how one action
resolves. A delve can hold a Conflict; a mystery can hold a Challenge.

The engine enforces the structural rules. scenario(frame) / scenario(update_prep) return {"rejected": true,
"errors": [...]} and write NOTHING when a rule is broken - fix the errors and call again. Never narrate past
a rejection as if the scenario exists. "warnings" are heuristics; fix the ones that are real.

Where framing happens: each scenario is its own chat. A scenario is framed at the START of a chat - the
first scenario at the end of Session Zero, every later one in the Resume flow (facet-session-zero) - and
closed at the end of one. Never frame the next scenario in the chat that just closed one.

## A. Framing a new Scenario

### A1. Gather (read, never recall)
- get_hud_state(campaign_id): the PC's sheet (every tag, any harm still live), the active arc (archetype,
  progress clock), where the PC is.
- arc(get_prep, arc_id): next_scenario_hooks (including "[carried ...]" items from the last retrospective),
  long_fuse_reveals, key_factions - and its "world" block in a campaign with a roster: the dormant actors
  (those tied to this scenario's likely cast or recent pokes first) and actor_secrets_waiting (secrets
  offscreen actors wrote that sit in the arc's long-fuse list). Also world_actor(list) for who's active and
  what they're doing now. Actor secrets ALWAYS wait on the arc (never dropped into a running scenario).
  At framing, choose the ones that bear on this scenario's question and pull them in - they're ready-made
  step-4 secrets and their sources make natural cast and opposition. Leave the rest on the arc: they can
  still surface, take clues, and be revealed from there.
- view(recap) (called once at the start of every chat) has recent scenario summaries and
  recent_scenario_archetypes - use them to vary what you offer.
- view(map) / location(list): where the PC is in the three rings, and what lies on their horizon.

### A2. Propose, the player picks (visible, mandatory)
Offer 2-3 options, one line each: archetype + strong-start hook + what's at stake. Draw them from the arc's
next_scenario_hooks, the PC's tags (Goal, Motive, Nemesis, Frailty), the horizon places, and the arc
archetype's natural fit (table below). The player picks one, vetoes them all and asks for more, or names
their own.
- Vary the options. Never offer a mystery right after a mystery unless the player asks for one.
- When the story needs outside pressure, offer it as OPEN opposition first (a siege, a rival, a hunt, a
  rescue, scarcity, a deadline). A concealed antagonist belongs only to an explicitly chosen mystery.
- Build is a full archetype, not filler. Founding, building, and fortifying are real scenarios with no
  villain at all.
- A horizon place is a natural hook - a journey there, or what's waiting when they arrive. If the scenario
  takes the PC to one, it gets built out when they arrive (the main prompt's horizon rule), not now.

Arc archetype -> scenario archetypes that usually fit (off-list is allowed; the engine just warns):
  rise: build, delve, diplomacy, journey, rescue, siege, intrigue
  survival: build, hunt, journey, rescue, siege, delve, survival
  siege: siege, build, rescue, heist, diplomacy, hunt, survival
  exploration: delve, journey, mystery, rescue, build, survival
  intrigue: mystery, heist, diplomacy, hunt, rescue, intrigue
  war: siege, heist, rescue, diplomacy, hunt, journey, intrigue
  journey: journey, delve, rescue, hunt, diplomacy, survival
  revenge: hunt, heist, mystery, siege, diplomacy, intrigue

### A3. Run the 8 steps (GM-side, silent; one scenario(frame) call at the end)

Every new name in these steps - a person, a place, a faction, a ship, an inn - comes from
names(generate, campaign_id, style). Pick the candidate that fits; never invent one.

1. REVIEW THE CHARACTER -> pc_hooks: ["Goal: free Lira", "Frailty: Can't Leave a Debt Unpaid", ...]
   Name the 1-2 PC tags this scenario presses on - Goal, Motive, Nemesis, or Frailty (a Frailty you can see
   being used against them is a strong pick). Also worth a line: a Skill or Gear that hasn't seen real use
   lately, or a harm tag still live that the scenario could make matter. Problems come from the PC's tags
   plus the world's live issues; a scenario that ignores the sheet feels generic.

2. STRONG START -> inciting_incident. Open in motion, right as trouble lands, tied to the archetype: a delve
   opens at the ruin's threshold, a rescue with news someone's been taken, a build with the site chosen and
   the first problem arriving. Not a menu, not a recap.

3. POTENTIAL SCENES -> potential_scenes: 3-5 sketches like {"sketch": "...", "type":
   "social|combat|exploration|challenge|downtime|travel"}. Non-binding: as play goes, mark each one used or
   skipped (scenario(update_prep) with the full list) and add new ones when the fiction opens them. They're
   where you aim, not a script. (The Scene Type die still decides each next scene's type - dramatic, quiet,
   or meanwhile; pick the sketch that fits it.)

4. SECRETS & CLUES -> reveals: 8-10 entries like {"truth": "...", "discovery_paths": [...]}
   - Pulling a waiting arc secret in: {"reveal_id": "<its id>", "from_arc": true} - it MOVES (off the arc,
     into this scenario) with its actor provenance and caught clues. It counts toward the 8-10. Don't
     retype it as a new secret: the copy loses its protection and the two drift apart.
   - Each truth is ONE declarative sentence - a definite answer. Ban "or", "whether", "?", "a lead
     toward", "undetermined". The answer has to exist so the clues you hand out point at something and add
     up later; if you can't commit to one, you haven't prepped it - decide now.
   - But it's a WORKING ANSWER, not canon until revealed (section F). Commit now; revise when play gives
     you a reason.
   - 2+ discovery paths each, not bound to one person or place. A secret can surface wherever the PC does
     something that could plausibly uncover it: a good result on an attempt to search, question, watch, or
     read someone; a yes_and; an NPC's slip; a twist. Secrets come out in any order, or never.
   - At least half should matter to the PC personally (tie them to pc_hooks), not just to the plot.
   - Write paths as structured channels where you can: {"kind": "rumor|message|visitor|sighting|evidence|
     public_news", "source_id": "<character or location id>", "note": "..."} (visitor, sighting, and
     evidence need source_id). Structured paths let the engine surface a secret on its own when a scene fits
     (facet-world-actors); plain-text paths still work, but only surface when you bring them in.
   - reveal_id is auto-assigned if omitted.

5. FANTASTIC LOCATIONS -> key_locations: [{"location_id", "name", "tags": [3 tags]}]
   Three tags per featured place, sensory and usable in play ("Rotten Rope Bridge", "Echoes Carry For
   Miles", "Forge-Heat Haze"), not decoration - and they go on the place for real: tag(create, scope='location', target_id, phrase, lifespan='permanent', or 'scenario' for a passing condition).
   location(list) first; a NEW place gets location(upsert) in the right spot of the map - placed if its
   parent is a playfield, connected otherwise (location(connect) with a distance), so travel to it works. A
   new dangerous site the PC may enter gets an additive encounter table (oracle_table(upsert, ...,
   additive=true), weighted entries, not all fights) - same rule as Session Zero.

6. IMPORTANT NPCs -> cast: [{"character_id", "name", "role"}]
   Every entry is a real character row (character(list) first, character(upsert) with disposition_to_pc
   if new). Unknown to the PC
   is fine; unknown to YOU is not - no "the still-hidden party" placeholders. The player-facing description
   can stay vague ("a hooded figure"); the GM-side truth never is. Give each one a want and a voice note,
   stored on the character (voice_and_mannerisms, knowledge_graph), not here.
   Roster actors make strong cast. Naming a dormant actor in cast or opposition reactivates it: the reply's
   world.reactivated lists catch-up actions to write up (world_actor(record_action)) before the first scene.

7. OPPOSITION -> opposition: [{"name", "kind", "character_id"?, "notes"}]
   kind: antagonist | intermediary | rival | creature | guard | hazard | environment | faction | clock |
   obstacle. Choose what the ARCHETYPE says pushes back (guide below) - "antagonist" is one option, not the
   default. Before inventing someone, relationship(list, campaign_id, entity_id='pc'): who already resents or
   distrusts the PC, which powers stand against the PC's friends. An existing grudge makes stronger
   opposition than a new face, and a Trusts/Devoted character is a natural ally or a betrayal waiting.
   - Plot-significant opposition with a character_id gets a real sheet NOW: character(upsert) with sheet
     {concept, skills: [1-3], gear as needed, frailty} and hydration_status full_sheet. Don't wait for the
     player to engage closely - a cautious player never will, and the engine refuses rolls from an NPC
     without one.
   - Write the Resolve you'd give it in notes ("Resolve 7 - clearly above the PC") so it's sized the same
     whenever a fight starts; conflict(start) takes the number then.
   - A deadline or a looming disaster is a kind 'clock' entry plus a real clock: clock(create, campaign_id,
     scope='scenario', target_id=<scenario_id>, kind='doom', label="<what happens when it fills>", max)
     right after scenario(frame) returns the id.

8. STAKES & REWARDS -> stakes: {"success": "...", "failure": "..."}
   What the PC concretely gains if they succeed and what failure costs - something real on the table,
   checked at close. Good rewards in this system: an ally, a place or asset, a resource, a hard truth, a
   standing with a faction - and growth the sheet review can turn into a tag (a depth child for what they
   mastered, or, rarely, new Gear).

Then: scenario(frame, arc_id, title, inciting_incident, dramatic_question, archetype, prep_kit_json).
- dramatic_question: the one question the scenario answers ("Can Rook get Lira out of the Saltworks before
  the tide transport sails?"). The engine starts the scenario's 6-step progress clock labelled with it.
- plot_threads: the threads you'd normally seed.
- Scenario tags (2-3 true-for-this-scenario conditions: "Martial Law in the Lower City", "The Tide Is
  Turning") go on as real tags right after framing: tag(create, scope='scenario', target_id=
  <scenario_id>, phrase, lifespan='scenario'). Leave prep's scenario_themes field empty - it's a holdover
  nothing reads; tags are what feed rolls and the HUD.

### A4. What the player sees
After scenario(frame) succeeds, show the archetype, the dramatic question, and the stakes (success / failure)
in 2-3 lines, then frame_scene the opening scene and narrate the strong start. Secrets, opposition, notes,
and potential scenes stay GM-side - never list them for the player.

## B. Archetype guide: what to pour into steps 3-8

- BUILD / ESTABLISH: scenes are logistics, negotiation, labor, setbacks. Secrets concern the site,
  materials, and NPC motives. Opposition: scarcity, weather, skeptics, politics, a deadline clock. Stakes: a
  lasting asset for the PC's holdings. No villain required.
- DELVE / EXPLORATION: locations and hazards first - this is where a playfield earns its keep. Secrets live
  in the place (its history, what's sealed, what's still alive). Opposition: hazards, creatures, the
  environment (Challenges, mostly). Stakes: something found or claimed.
- HEIST / INFILTRATION: the target, 2-3 security layers, the plan, the twist. Secrets are about the target
  and what security doesn't know. Opposition: guards, alarms, a clock. Stakes: the prize versus exposure
  (a natural Heat target).
- RESCUE: who's held, where, by whom, and why now. Opposition: the captors, guards, terrain, a clock. Stakes:
  a life and an ally.
- SIEGE / DEFENSE: the threat is KNOWN and coming. Scenes: preparation, the assault waves, the breaking
  point. Opposition: the attacking force (open, not hidden), supply, morale. Stakes: holding what you have.
- HUNT / PURSUIT: quarry, trail, terrain, either direction. Opposition: the quarry or hunter, the
  environment, a rival hunter. Stakes: the catch or the escape.
- DIPLOMACY / NEGOTIATION: the parties, what each wants, leverage, red lines, the price of a deal.
  Opposition: rival parties, spoilers, time. Stakes: the terms.
- JOURNEY / ESCORT: the route, 3 waypoints, and what goes wrong between them - use the map's real
  connections and travel times, and the encounter tables for the ground crossed. Opposition: distance,
  weather, threats on the road. Stakes: arrival and the cargo.
- SURVIVAL / DISASTER: flood, plague, wildfire, famine, collapse. The threat is the situation, not a
  person. Scenes: triage, hard choices, rescue, rebuilding. Opposition: environment, hazard, a doom clock,
  panicked people. Stakes: who and what survives.
- INTRIGUE (court / political): known players maneuvering in the open - factions, favors, scandals, shifting
  alliances. Secrets are leverage (who owes whom, who's lying about what). Opposition: rival factions and
  rivals. Stakes: standing, a seat, an alliance. If the heart of it is "who's secretly behind this," it's a
  MYSTERY instead - choose that archetype so its rules apply.
- MYSTERY / INVESTIGATION: section C. The only archetype with a concealed antagonist.

## C. Mystery rules (archetype = mystery; the engine rejects violations)

- ANTAGONIST LOCK: the real culprit is a cast member (character_id) with hydration_status full_sheet before
  framing. One secret has core: true, antagonist_id: <that character_id>, and a truth that names them
  outright ("Ilsa Corvain, Warden-Archivist, hired the Clerk to find the maker's-mark network"). Not a
  question, not a hedge.
- THREE CLUE RULE: the core secret has 3+ discovery_paths.
- The culprit can be swapped for another real cast member (full sheet) while no clue points at them; once
  the PC has caught one (reveal(clue) on the core secret), the engine locks who it is. The details around them
  can still change, as long as they fit every clue caught.
- CUTOUT BUDGET: at most ONE opposition entry of kind 'intermediary' between the PC and the culprit, for the
  whole scenario (the engine blocks a second one mid-scenario too). When you're tempted to add "another
  layer," the next layer is the culprit.
- CONVERGENCE CHECKPOINT: when get_hud_state shows active_scenario.mystery.convergence_due = true (the
  scenario clock at or past half, core still hidden; gm_alerts flags it too), the next clue you hand out
  points DIRECTLY at the core secret, and a face-to-face with the culprit becomes available on the PC's next
  reasonable attempt. Note it in that scene's question_status, not the narration. This is a deliberate
  authorial decision, not something left to a roll.
- MID-PLAY AUDIT (convergence due, or the player says the story feels strung along): (1) list the actual
  chain of go-betweens by name, start to finish; (2) say plainly whether the culprit was ever really locked
  - if not, lock it now: pick the culprit from existing cast, give them a full sheet, and add a core secret
  via scenario(update_prep); (3) tell the player the convergence plan for the very next relevant scene ("the
  next one puts you across from [name], here's why"). Write nothing until the player has seen the audit and
  the plan.

## D. Closing a Scenario (the retrospective; scenario(resolve) requires it)

The main prompt's ENDING A SCENARIO runs the order; this is the detail.
1. scenario(get_prep, scenario_id) and arc(get_prep, arc_id). reveal(trigger, campaign_id, scope, parent_id,
   reveal_id, discovery_context) for any secret or long-fuse reveal actually uncovered in play that isn't
   marked yet.
2. Build retrospective_json:
   - threads: every plot thread -> resolved | carried_forward | dropped. Dropping is a real decision and a
     good one for cruft - don't carry something forward just because it exists.
   - secrets: EVERY still-unrevealed secret (by reveal_id) -> carried_forward | promoted_to_arc | dropped.
     Promote only truths that should outlive the next scenario. A dropped secret isn't wasted: if it's still good,
     rework it into a later scenario's prep (changed to fit what's happened) - it's a fresh secret there.
   - stakes_outcome: what the PC actually gained or lost versus the prepped stakes.
3. If this scenario moved the arc's question: clock(advance, scope='arc', target_id=arc_id, delta, reason).
4. scenario(resolve, scenario_id, outcome, scenario_summary, arc_question_status, retrospective_json,
   actor_updates, npc_dispositions).
   - outcome: completed | failed. scenario_summary: 3-5 sentences.
   - arc_question_status: "open: <what's outstanding for the arc>" or "answered: <how>".
   - With a world roster, actor_updates (every roster actor that was on stage) and npc_dispositions
     (promote | fold_in | stay | gone for every prep cast/opposition character who isn't an actor yet) are
     required - the engine lists anything missing. Details: facet-world-actors.
   - The engine appends promoted secrets to the arc's long_fuse_reveals and carried items to its
     next_scenario_hooks. Don't duplicate them by hand. Scenario tags and scenario clocks close on their own.
5. If the reply carries "world", handle it per facet-world-actors before anything the player sees -
   GM-side only.
6. Show the player one line: "Carried forward: X, Y. Dropped: Z." Then the main prompt's SHEET REVIEW (the
   reply's sheet_review), the arc check from next_step, the Curtain Call, and the new-chat instruction.

## E. Arcs

CREATING AN ARC (arc(create), then arc(update_prep)):
- Propose 2-3 arc options (archetype + dramatic question); the player picks, same as A2.
  archetype: rise | survival | siege | exploration | intrigue | war | journey | revenge.
- arc(create, campaign_id, title, dramatic_question, progress_clock_max, archetype): the clock defaults to 8 -
  roughly how many scenario-sized steps the arc's question should take. Size it to the story.
- arc(create) returns carry_forward_from_previous_arc. Fold each item into the new arc on purpose: as a
  long-fuse reveal, a next-scenario hook, or a faction note.
- arc(update_prep, arc_id, prep_data_json):
  - key_factions: carry forward the still-relevant ones from the prior arc rather than starting blank.
  - long_fuse_reveals: 3-6 locked truths, same rules as scenario secrets (one true sentence, 2+ discovery
    paths). No "deliberately undetermined" entries - decide the answer now, reveal it slowly.
  - next_scenario_hooks: 3-5 potential scenarios, each tagged with a likely archetype.
  - Leave arc_themes empty (a holdover); arc-long conditions go on as tags: tag(create, scope='arc', target_id=arc_id, phrase, lifespan='arc'), 2-3 of them.

CLOSING AN ARC (arc(resolve, arc_id, outcome, arc_summary, retrospective_json)):
- threads: every open arc-level thread and "[carried ...]" hook -> resolved | carried_forward | dropped.
- long_fuse_reveals: every unrevealed one (by reveal_id) -> resolved | carried_forward | dropped.
- carried_forward items surface automatically in the next arc(create). Arc tags and the arc clock close on
  their own.
- The next arc is created at the start of the next chat (Resume flow), not in this one.

## F. Secrets are working answers

How a good human GM holds a secrets list: every entry is a definite answer, but nothing is true until the
PC finds it. Until then it can change, fade, or come back later in another form.

- Until it's revealed, a secret is yours to change: scenario(update_prep) (or arc(update_prep) for long-fuse
  ones) with just that entry - {reveal_id, truth, ...} to reword, {reveal_id, drop: true} to retire it, an
  entry with no reveal_id to add one. Send only what you're changing; the rest are kept, and revealed flags
  and logged clues always carry over.
- Good reasons to change one: play made it untrue or awkward; it no longer connects to anything; or the
  player's theory is better than your prep. When the player guesses something more interesting than what
  you wrote, you may make their guess true - unless that would make a mystery trivially solvable.
- Size: about 8-10 at framing, plus a couple added in play. The engine warns past 12 unrevealed. When it
  grows, drop or retire before adding.
- Offscreen actors keep writing secrets mid-scenario; they go to the arc. The scene-close review lists any
  written during THIS scenario in full (new_from_actors). Pull one in (scenario(update_prep)
  {reveal_id, from_arc: true}) only if it bears on this scenario's question; otherwise leave it.
- You see the list once per scene: resolve_scene's reply carries secrets_review (every unrevealed scenario
  secret with clues caught, plus a count of the arc's long-fuse ones - arc(get_prep) for those if the scene
  touched arc-level matters). That's the moment to ask whether play changed anything. And when
  the player voices a theory mid-scene, check the secrets before answering.
- Log partial clues as they surface: reveal(clue, campaign_id, reveal_id, clue) - what the PC actually caught.
  That's the record later chats check against.
- Once a clue's been caught, a rewrite must fit every logged clue. The engine shows them when you reword;
  read them and check before moving on. A rewrite that contradicts something the player saw is a broken
  promise, not a twist.
- Once revealed (reveal(trigger)), it's canon. The engine refuses to reword or drop it.
- Secrets written by offscreen actors record what an actor actually did (it's in the action log). You can
  leave them unrevealed or drop them to let them fade, but not reword them - the engine refuses.
- A mystery's culprit: see section C.

