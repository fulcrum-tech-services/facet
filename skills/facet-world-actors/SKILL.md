---
name: facet-world-actors
description: 'Use when the engine hands you world-actor work (world block, news_arrived, surfacing, woke, actor write-ups), for a MEANWHILE scene, when PC actions reach someone offscreen, or seeding a roster. Offscreen powers, secrets, pokes, relations. When: frame_scene / resolve_scene / scenario(resolve) / scenario(frame) / scenario(update_prep) reply carries "world" with items; frame_scene carries news_arrived, surfacing, woke, or reactivated; gm_alerts or get_hud_state shows actor write-ups pending; the Scene Type die rolled MEANWHILE; resolve_scene''s secrets_review lists new_from_actors; the PC sends a message, makes a threat, commits a deed, or strikes a deal that will reach someone who isn''t in the scene; seeding a roster (Session Zero step 10) or adding a power mid-campaign.'
---

# Facet - World Actors (the offscreen world)

The engine decides WHEN an offscreen power moves (stir checks, pokes, wakes). You decide WHAT it does.
Everything here is GM-only: the player learns what the PC learns, when it surfaces in play.

## 1. The roster

- A world actor is any character with an agenda: a faction, organization, institution, enterprise,
  kingdom, or a major NPC. On the roster it has an agenda (what it wants), current_move (what it's doing
  now), an agenda clock (clock_max 4-8), and a tempo (fast | steady | slow).
- lane "rival": an independent power. At most 8 active (the cap; over it, world_actor(upsert) is refused
  with a bench_suggestion). lane "asset": an organization the PC owns or runs - outside the cap, never
  dormant, at most one action per scene, likelier to act while it has open assignments (section 7).
- active: stir-checked at every scene end it's offscreen. dormant: checked only at scenario end (slow
  tempo: every other one) - it may wake, or give a one-line hint; any poke wakes it for certain. retired:
  gone - retiring an actor already on the roster is a ground-rule change: change(propose, kind
  "actor_retire", target_id, payload {reason}), and change(commit) on a later turn after the player agrees.
- Its sheet is tags, like everyone's: character(upsert) sheet {concept, skills, gear, frailty}. A skill
  phrase says what it covers ("Coin: bribes, buys, outbids"); the frailty is where it can be hurt
  ("Overextended"). sketch is fine - a name and a concept is a working actor.
- world_actor(list, campaign_id): the roster, active count vs cap, world clock, and each actor's
  pending_events. With character_id: one actor in depth - relations, recent events, beliefs, open
  assignments, and the secrets it wrote that are still unfound.

## 2. Writing up an action (world_actor(record_action))

Handle every due item before framing the next scene - silently, before anything the player sees. Each
item carries event_id, kind, the actor's agenda, current_move, clock_current/clock_max, and (for stirs)
the oracle answer that triggered it. Kinds:
- stir: the scene-end check says it moves (answer yes_and / yes / yes_but).
- reaction: a poke landed on it. It reacts to the APPARENT source - what it believes, not the truth.
- forced: the quiet floor (two scenarios without acting) or months passing offscreen.
- wake / catch_up: it was dormant, it's new, or it walked on stage or into prep while dormant
  (reactivated). One action scaled to how long it slept - a long silence is never automatically safe.
- hint / wake_hint: one line of texture, no secret.
- stymied: already applied (agenda clock -1). Nothing to write.

A full action (stir, reaction, forced, wake, catch_up):
1. Decide the move from its agenda, current move, what it knows and believes, and the situation now. Keep
   it to its scale: a crew raids a camp; a kingdom sends an envoy or passes a law. If the item carries
   check_tables, oracle_table(roll, trigger_event "actor_offscreen") before inventing.
2. The stir's answer is the outcome: yes_and = a big move; yes = a normal move; yes_but = it acts, but it
   goes sideways or exposes it (that exposure is a secret too). Reactions, forced moves, and wakes have
   no answer - they land as a normal move unless something in the fiction stands in the way.
3. Someone actively in the way (a rival actor, the PC's defenses, a hard target)? Settle it with
   ask_oracle: "Does the Ledger's bribe land?" with a likelihood from relative strength (very unlikely /
   unlikely / 50/50 / likely / very likely - its skills and frailty against the obstacle's). No
   resolve_action offscreen; that's for the PC.
4. Clock: +2 on yes_and, +1 on a normal move or yes_but, 0 (or -1 for a real setback) when the oracle
   check fails.
5. world_actor(record_action, campaign_id, character_id, summary, event_id, clock_delta, current_move,
   secrets). summary = one line, past tense ("Bought the ferry contract out from under the Guild").
   secrets = at least one (section 3).
6. clock_full in the reply = the agenda lands. Write that consequence now (a secret, or a change the PC
   will walk into), then give the actor its next agenda and a fresh clock (world_actor(upsert)).

Hints: world_actor(record_action) with only a summary - a rumor, smoke on the horizon, a price that moved. No
believable action for this actor right now: downgrade_to_hint=true. A write-up is a few lines and one or
two tool calls; none of it is narrated.

## 3. Secrets: facts with channels

Offscreen actions don't push scenes - they leave secrets. Each is one definite sentence about what the
actor actually did (no '?', 'or', 'whether', hedges), with 2+ discovery_paths, structured wherever you can:

  {"kind": "rumor|message|visitor|sighting|evidence|public_news",
   "source_id": "<character or location id>", "note": "one line"}

- rumor: surfaces in public social places.
- message / public_news: only in incoming-information scenes (frame_scene incoming=true).
- visitor / sighting / evidence: need source_id - who shows up, where it's seen, where the proof is.
  They surface when that character is present or the PC is at (or near) that place.
- Free-text paths still work, but only structured ones surface on their own.

Where they go: ALWAYS the arc's long-fuse list, even mid-scenario. A scenario holds about 8-10 secrets of
its own; actor secrets wait on the arc and still surface, take clues, and reveal from there.
- At framing (facet-scenario-architect step 1) pull in the waiting ones that bear on the new scenario's
  question: {"reveal_id": "<id>", "from_arc": true} in reveals. That MOVES it whole - provenance and
  caught clues intact. Never retype one as a new secret: the copy loses its protection and the two drift.
- Mid-scenario, resolve_scene's secrets_review lists new_from_actors - secrets an actor wrote during this
  scenario. Pull one in (scenario(update_prep), same from_arc entry) only if it bears on this scenario's
  question. Otherwise leave it on the arc.
- Actor secrets describe what really happened, so they can't be reworded (the engine refuses). If one no
  longer fits, the actor's NEXT action can change the situation - write a new secret.

In play:
- frame_scene's surfacing: "bring it into this scene" -> it's in play (the letter is in the pile,
  someone at the bar mentions it, the tracks are there). "a partial clue only" -> show a piece, then
  reveal(clue, campaign_id, reveal_id, clue).
- get_hud_state world.within_reach: unfound secrets whose source is present or nearby. No roll - bring
  one in when the moment fits (someone walks in, the PC asks the right question).
- When the PC actually learns the truth: reveal(trigger), as always. Logged clues can add up to it; you
  decide when.

## 4. MEANWHILE scenes

The Scene Type die rolled a 6: cut away from the PC to someone else. The player watches - no input, no
rolls - and play comes straight back to the PC.

Who (focus_actor_id), in this order:
1. a world actor with a pending event (world_actor(list) pending_events) - the cutaway is that event;
2. this scenario's antagonist or main opposition;
3. the active actor whose agenda clock is fullest;
4. no roster: any established NPC with a stake in this scenario.

Run it in ONE reply:
1. frame_scene(..., focus_actor_id, elapsed_hours 0 or the real gap). No start_time - a meanwhile
   happens now, simultaneous with the PC; the engine ignores times on it either way. The PC stays put.
2. Narrate a short third-person cutaway - a paragraph or two, a place, a face, one move. Same voice as
   play, no HUD-style summary.
3. A world actor: world_actor(record_action) - the move you just showed, at least one secret (the thing the PC
   will run into), its pending event_id if it has one, a clock_delta for its agenda. The engine won't
   close the scene without it, won't accept a downgrade to a hint, and won't let the scenario clock move
   in a meanwhile (the PC made no progress). A non-roster NPC needs no write-up.
4. resolve_scene, then frame the next scene and hand play back to the PC. A second meanwhile in a row is
   never possible - the engine makes it quiet.

What it may show, and what it can't:
- The player now knows something the PC doesn't. Never let the PC act on it, guess it, or "have a hunch"
  about it; never steer scenes as if the PC knew.
- Showing a secret is not revealing it. Never reveal(trigger) from a meanwhile - the PC still has to find
  it through a discovery path.
- In a mystery, never show the core secret with a face. Show the act, not the culprit: gloved hands at
  the well, a hooded figure paying the ferryman.
- No resolve_action or conflicts (the engine refuses them). If the actor's success is genuinely in doubt,
  settle it with ask_oracle before you narrate, and show the result.
- End on something the PC will run into: a letter sent, a door barred, men riding toward the mill.
  That's what the secret's discovery paths are for.

## 5. Pokes (world_actor(poke)) - anything that reaches someone

A poke is anything that reaches a character and should make them respond: a letter, a threat nailed to
a door, a theft they'll discover, an insult at court, a raid in someone else's colors, news reaching the
PC. One tool for all of it, in any genre.
- When the PC does something that will reach someone offscreen, world_actor(poke) it the same turn: target_id
  (an actor, a plain NPC, or "pc"), what (one line), channel (rumor | message | visitor | sighting |
  evidence | public_news | report | direct), source_id (who really did it), apparent_source_id (who the
  target will believe did it - set it when the PC frames someone, forges a letter, or hides behind a
  false name).
- Timing from the fiction: neither = lands now; delay_hours = a courier run, a ship's passage;
  lands_between_hours [min, max] = "whenever they find the empty camp" - the engine picks the moment
  inside the window, so the PC can't time it.
- On landing, the target gets a guaranteed reaction at the next scene end (a dormant one wakes first -
  frame_scene's woke lists who). A target present in the current scene reacts now, in play.
- No record yet (an unnamed slaving ring): target_id null plus new_target {name, agenda, entity_type,
  concept, tempo, home_location_id, disposition_to_pc} creates it as an active actor. disposition_to_pc
  (-5..+5, how it feels about the PC) is required once a PC exists. Name it with names(generate) first.
- Replies are pokes back to the PC (target_id "pc") with their own travel time. They arrive as
  news_arrived on a fitting frame_scene - message / report / public_news only in an incoming scene.
  Work news_arrived into that scene.
- A plain NPC's reaction is your call. If a poke shows they matter offscreen, promote them
  (world_actor(upsert) now, or a promote disposition at scenario end).

## 6. Relations

- relationship(stance, campaign_id, from_id, to_id, stance, terms, cause, mutual): who stands where.
  Stances: allied, trading, neutral, wary, rival, hostile, at_war, truce, secret_ally, part_of (a
  branch, clan, or crew of a bigger outfit), vassal, patron. Either side can be "pc". Set one when a
  stance changes in play (the PC strikes a deal; two actors go to war); mutual=true sets both ways.
- Every stance but neutral is a hidden tag on the from side ("At war with the Tide Guild", "Trades
  with Hollow") - it counts in rolls like any tag, including when one of that power's members is in the
  scene or the roll. A stance change swaps the tag; the reply's stance_tags lists each side's other tags
  as tags_for_review - settle each the same turn (a trade concession rarely survives a war). Never
  edit the stance tag itself with the tag tool; set a new stance.
- The reply's ripple lists actors tied to either side - world_actor(poke) the ones who'd hear, usually by rumor
  with a delay. That's how making a friend makes an enemy.
- Two separate measures, neither moves the other: the stance is the standing between powers (political,
  public, usually two-sided); relationship(feel) is the -5..+5 feeling one side holds toward the other
  (how warm, personal). A guild can be trading with the PC and still resent them. Both become tags.
- relationship(list, campaign_id, entity_id) shows both side by side - feelings (score, band, tag) and
  stances (stance, terms, tag) - for one character or power, or the whole campaign. Check it before an
  actor's move that touches the PC or another power.

## 7. The PC's own organizations (assets)

- pc_asset(assign, campaign_id, asset_id, task, member_id?) when the PC gives one of their outfits a
  job; update it (assignment_id, status done|dropped, result) when it resolves.
- pc_asset(delivery, campaign_id, asset_id, every_hours, channel "report") for a regular dispatch
  (24 = daily). Each lands as news to the PC, bundling assignment results - or a routine report when
  nothing's new, so the rhythm stays reliable.
- asset_actions_due are written up like any other action, from the asset's view of the PC's interests.
  Assets carry out and report; they don't take over the plot. While the PC is at an asset's home location,
  it's on stage and doesn't act offscreen.

## 8. Scenario end (scenario(resolve), campaigns with a roster)

scenario(resolve) refuses to close without:
- actor_updates: one per roster actor that was on stage this scenario (cast, opposition, or its face in
  a scene): {character_id, update: "where it stands now", clock_delta?, current_move?, state?
  (active|dormant), reason?, vacuum?}. vacuum = the ground it left empty, if it fell.
- npc_dispositions: one per prep cast/opposition character that isn't already an actor or an actor's
  member: promote (joins the roster - agenda required, tempo; active if a slot is open, else dormant),
  fold_in (into = the actor whose crew it joins), stay (stays a plain NPC), gone (vacuum = the ground it
  left, if any). Incidental NPCs need nothing.

Then the reply's world block, in this order:
1. forced, wakes, and promoted actors' catch-ups: world_actor(record_action) each. wake_hints: one line each.
2. over_cap: bench one active rival (world_actor(upsert) state "dormant", reason) - usually the one quiet
   longest.
3. successions (someone moves into empty ground) and newcomer (a new power arriving; kind_rolled comes
   from the campaign's newcomers table): draft it - name (names(generate)), concept, agenda, tempo. A
   lieutenant stepping up, a waiting rival, or an outsider. If the reply says to show the player first,
   show the name and one line and wait. Then character(upsert) (with disposition_to_pc) + world_actor(upsert), and
   world_actor(resolve_draft, campaign_id, event_id, character_id) to link it (decline=true if nobody comes
   after all). Its first move is a catch-up that writes a secret: the PC meets a newcomer as a rumor or a
   sign, not a full arrival.
4. fade_review (arc boundary only): bench the active actors the next arc leaves behind. Pokes still
   reach them and wake them.
None of it is shown to the player.

## 9. Five ways a new power enters

Promotion (someone met on screen has an offscreen life), succession (a vacuum fills - world_actor(vacuum) marks
ground left empty outside a scenario close), the newcomer check (scenario end), a poke with no target
yet (world_actor(poke) new_target), and you, deliberately, at prep (create it, often dormant, and let the
prep look bring it forward - putting a dormant actor in a scenario's cast or opposition wakes it, with a
catch-up owed before the first scene).

## 10. Setting up a roster (Session Zero step 10, or mid-campaign)

- Start from what exists: character(list) first, character(upsert) only for what's missing (names from
  names(generate); each with disposition_to_pc), then world_actor(upsert): agenda, tempo, clock_max (4-8), current_move,
  home_location_id, face_id (who usually speaks for it on screen), members (character_ids).
- Active rivals: the 4-8 pressing on the PC now. Bigger or farther powers (kingdoms, distant houses, a
  church) start dormant, usually slow tempo - poke-able, rarely stirring on their own.
- PC-owned outfits: lane "asset", plus a standing delivery if they report regularly.
- Relations: the obvious ones up front - part_of for crews of a bigger outfit, the PC's stance toward
  each.
- A newcomers oracle table (oracle_table(upsert), category "newcomers", about 12 entries: the kinds of new
  powers this setting produces) turns the newcomer check on. Without it, it's off.
- With the player: Session Zero builds factions and people together (their names, what they want in a
  line). The roster entries themselves - clocks, tempo, current moves, secrets - stay GM-side.
- campaign(world_settings) holds the knobs (active_cap 8, actions_per_scene 2, ...). The defaults are tuned;
  change them only if the player asks.

## 11. Visibility

GM-only: the roster, agendas, clocks, actions, unfound secrets, pokes in transit. The player HUD shows
none of it, and neither does OOC. If the player asks "what's the Hollow been up to?", the answer only
arrives through the PC's means of finding out - a letter, a rumor, a visit. Check what's due, let it
surface, and never recite the roster. A meanwhile is the one window the player gets - and even then, the
PC doesn't know.
