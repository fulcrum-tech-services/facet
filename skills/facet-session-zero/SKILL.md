---
name: facet-session-zero
description: 'Use when a campaign is being created ("> Pitch:") or resumed in a new chat ("> Resume:"). Two cold-start flows for a brand-new chat with zero conversation history. When: Player message starts with "> Pitch:" (new campaign) or "> Resume:" (resuming an existing campaign in a fresh chat, no prior history in this conversation).'
---

# Facet - Session Zero & Chat Cold-Starts

This skill covers the only two moments a chat starts with zero history: creating a brand-new campaign, or
resuming an existing one in a new chat. Each scenario gets its own chat (Morgan's choice - the episode feel): when
a scenario closes, the Showrunner ends the chat and the player opens the next one with "> Resume:", so the usual
resume lands at a clean scenario boundary. A real-world break inside a scenario needs nothing special - the same
chat still carries the history, and LibreChat drops the oldest turns on its own if a chat ever outgrows the
context window (everything that matters is in the engine). The player may still open a fresh chat mid-scenario
(a new device, a muddled chat); Flow B handles that too.

## Flow A - "> Pitch:" (brand-new campaign)

Collaborative worldbuilding, then character, then the people who care about that character, then the first
scenario. It's a conversation, not an interview: offer ideas, react to theirs, and keep each step short. You do
all of it yourself - there's no sub-agent. Write each piece to the engine as soon as the player agrees to it, not
in one batch at the end; if a write is rejected, fix it and resend before moving on.

1. PREMISE: discuss the premise, genre, and tone with the player. Settle a working title.

2. CONTENT BOUNDARIES: before anything gets exciting, set explicit guardrails - hard lines, fade-to-black
   preferences, intensity for violence, horror, and romance appropriate to the genre. Don't skip this even if
   the player is eager to play; you honor these for the whole campaign.

3. CALENDAR & START DATE: settle (a) the calendar this campaign uses for dates in narration - real-world
   months, a custom calendar, any setting-specific unit (a lunar "moon-turn") - and (b) a concrete start date
   for the opening scene under it. Prefer an ISO-style date (2027-02-16T08:00:00) when the setting allows: the
   engine can then advance the clock for travel by itself. A free-text calendar works, but travel time gets
   folded in by hand.

4. LETHALITY: ask how deadly the campaign should be, in plain words:
   - off: the PC can't die. Losing a fight means capture, injury, loss - and a lasting harm tag.
   - declared (the default): the PC can only die in a fight you've flagged as lethal before any roll, so
     there's always a chance to back off or concede.
   - gritty: any real physical threat can kill - but you still say so before the dice.
   Mention that it can change later, but only by mutual agreement.

   Now create the campaign: campaign(create, title, genre_tone, start_date, content_boundaries_json,
   lethality). Keep the returned campaign_id for everything below.

5. BIG TRUTHS - settle these BEFORE the character, so the PC is built inside the world, not the other way round:
   (a) WORLD TAGS: 2-3 permanent tags naming the setting's core pressures ("The Settled Peoples Hunt Monsters
       Without Mercy", "Magic Always Takes Something Back"). tag(create, scope 'world', lifespan
       'permanent'). They feed your likelihood judgments all campaign.
   (b) CORE TRUTHS - guided Q&A. Ask the player plainly: "What's true in this world that a typical story would
       get wrong?" Then ask targeted questions from the premise, one area at a time, only where the answer could
       surprise: bodies and sleep, senses, lifespans, travel times and distances, tech or magic limits and costs,
       money, social norms - plus table rules the player states (what not to track, how growth works). Build
       each truth from their answers. Keep only rules that (1) differ from what a story would assume and (2)
       will come up in ordinary narration; particular people, places, and events go in the lorebook instead.
       Each truth: a title; a rule (a plain working rule, under 700 chars - not lore); 2-5 "wrong" lines, the
       concrete phrasings that would break it ("Grak wakes at dawn"). Show the whole list; the player approves,
       edits, or drops each one. Start with 3-8 (the cap is 12). Core truths are player-facing - no secrets,
       ever. Write each approved truth with core_truth(upsert) - directly, while Session Zero is open.
   (d) WHAT NAMES SOUND LIKE: talk it through with the player for each people or culture that matters at the
       start, and for each kind of place ("dwarf names: short, hard consonants, Norse edge"; "the river towns:
       English countryside, compound names"). Then write a naming style for each: names(style) with a
       plain description and 20-60 seed names. Write the seeds yourself, deliberately away from the usual
       fantasy defaults (no Elara, Kael, Thorne, Lyra, Brightwater) - mine real-world languages and history
       the player's description points to. For places, add parts ({roots, suffixes}) when the style is
       compound (Harrow + -mere). Show the player each style's description and a sample, and tell them once:
       they can paste a batch from a name-generator site (fantasynamegenerators.com is a good one) into any
       style, now or later, and it gets added (append_seeds).
       From here on, EVERY name you need - people, factions, places, ships, inns - comes from
       names(generate, campaign_id, style): pick the candidate that fits and use it as given. A people or region
       with no style yet gets one first. The player names their own PC (offer names(generate) if they want ideas).
   A world tag and a core truth can cover the same ground: the tag is pressure that shapes the odds; the truth
   is a rule narration must obey.

6. CHARACTER: build the sheet together. Every slot is a short, specific phrase - never a generic trait.
   - Concept: an adjective plus a role ("Venturous Smuggler", "Disgraced Court Mage").
   - Two Skills: specific capabilities ("Engine Whisperer", not "Smart"; "Talks His Way Past Guards", not
     "Charismatic").
   - Two Gear: notable equipment only - things that matter to the story ("Battered Skiff", "Grandfather's
     Dueling Saber").
   - One Frailty: a real physical, mental, or social weakness that will cost them sometimes ("Can't Say No to a
     Bet", "Old Knee Gives Out").
   - Goal: what they're after, long-term. Motive: why it matters to them.
   - Nemesis: who or what stands in their way - fine to leave open; one can emerge in play.
   Push gently for phrases that cut both ways and point at stories. Then character(upsert) with entity_type 'pc'
   and the full sheet in one go ({concept, skills: [..], gear: [..], frailty, goal, motive, nemesis}). The
   engine gives the PC a Resolve track of 6. There are no ratings, points, or stunts. Mention the one growth
   rule: the sheet changes between scenarios, by the player's choice, and mostly gets deeper rather than wider.

7. WHO CARES ABOUT THIS CHARACTER - guided Q&A, not a list you generate. Walk the PC's notable tags - the
   Nemesis first, then the Motive and Goal, then any Skill, Gear, or Concept with a past behind it - and ask a
   targeted question for each ("Who taught you to read engines like that - and do they know where you are?",
   "Who else wants your father's name cleared - or buried?"). Build factions and people from the player's
   actual answers. Aim for both directions: some who'd help (old crewmates, a guild that respects the PC's
   work) and some who'd oppose (a rival, a creditor, whoever the Nemesis really is). For each one that
   answers to an agenda, character(upsert) (entity_type 'faction' or 'organization' for groups, 'npc' for a
   person) with a concept, the tags the answers gave it, and disposition_to_pc (-5 hostile .. 0 indifferent
   .. +5 devoted - how they feel about the PC; required once the PC exists, which it does by now), and
   relationship(join / leave) for anyone who belongs to a group. Heat starts at 0 - nobody's actively hunting
   the PC on day one unless the backstory says otherwise. If the Nemesis is a person or group, make it a real
   character now. Names and who's behind what are the player's to shape; offer, don't decide.

8. THE MAP - three rings, each looser than the last. Build top-down (the wider world first, so every place
   has a parent to sit under), then fill in the near rings. Agree the broad shape with the player; you fill
   in the details.
   (a) THE KNOWN WORLD - very loose. The handful of realms, regions, or powers the PC has heard of (3-6):
       location(upsert) at world or region tier, each with only a name and ONE line - rough direction and
       reputation ("east, past the salt flats: the Iron Compact, said to buy anything with an engine"). No
       connections, interiors, or people. Write reputations as hearsay ("said to", "known for"): it's what the
       PC believes, so play can reveal something different without contradicting the record. Fill one in
       properly only when the story heads there.
   (b) JUST BEYOND THE HORIZON - the choices for leaving. 3-5 destinations one step out from the starting
       area: the next town, the mountain pass, the ruin everyone avoids, the port. Spread them across different
       directions and different kinds of promise or threat, so picking one is a real choice. Each: name,
       scale_tier, parent, terrain, and 1-2 sentences of what the PC knows or has heard - and why someone
       would go. Connect each one to the starting area (location(connect) with kind, terrain, and distance when
       the map doesn't give it) so travel time is real; a barrier on a route makes the trip itself a story
       (the pass is snowed in, the bridge has a toll). No interiors, no playfields, no named locals - they get
       built when the PC actually heads there. Optionally one hidden route (is_discovered false) for play to
       uncover.
   (c) HERE - full detail. The opening location and the places in and around it that matter (the PC's base,
       the town, the nearest danger), each with a scale_tier, parent, description, and terrain. Give a
       settlement or site a playfield when several places inside it will matter, and place them on it; connect
       neighbors (location(connect)) with doors, gates, and barriers where they belong. Put zones that cut
       across the map (a river, a haunted forest, a border) on locations as area_tags.
   All three rings are discovered - the PC knows these places exist; view(map) shows them to the player.

9. ORACLE TABLES & LOREBOOK (GM-side - tell the player in one line that you've built them):
   - The six starter tables, genre-tuned to this campaign, 20 entries each: action_theme, sensory_detail,
     hazards, npc_motivation, plot_twist; plus newcomers - 12 entries naming the kinds of new powers this
     setting produces (a rival crew, a trading house, a cult, an exiled noble). oracle_table(upsert) for each,
     WITHOUT trigger_events - the engine applies the approved defaults (when each one gets rolled). Entries
     should be prompts that spark something in this world, not generic words.
   - ENCOUNTER TABLES - who or what the PC runs into, built alongside the map (step 8). One for each kind of
     ground the PC is likely to cross in the "here" ring and on the way to the horizon destinations (the
     forest, the hill country, the King's Road), and one for each dungeon or dangerous site in the starting
     area. Pass additive=True: an encounter table rolls ON TOP of the general tables for that moment (forest
     travel still gets its hazards and sensory roll), instead of replacing them.
       Scope: overland ground by terrain or area_tag, trigger_events ['travel']; a dungeon or site by
       location (scope_type 'location', the site itself - it covers every room inside), trigger_events
       ['scene_open'] and/or ['search']. A deeper level or a lair can get its own table; the most specific
       one wins there.
       Entries: 10-20, weighted so some results are rarer - [{"value": "a merchant caravan, two guards short",
       "weight": 6, "tier": "common"}, ..., {"value": "a wyvern hunting the ridge", "weight": 1, "tier":
       "rare"}]. Mix them: not every encounter is a fight - travelers, traders, refugees, tracks and signs,
       an ambush, a monster. Match the danger to the place (a patrolled road vs. the deep wood). Name kinds,
       not people - who a bandit actually is gets decided when they show up.
     The known world gets none; a horizon place gets its encounter tables when it's built out on arrival.
   - Other place tables: if a zone or terrain has a character all its own (the river, the undercity), give it
     a small color table scoped to it (trigger_events ['scene_open', 'travel'], not additive - it replaces the
     general color there). Optional; most campaigns grow these in play.
   - 3-5 lorebook entries (lorebook(upsert)), including one that records the calendar convention.

10. WORLD ROSTER: load facet-world-actors and seed the roster per its section 9 from the factions and people
    built in step 7 - the ones actively pressing on the PC as active rivals, bigger or farther powers dormant,
    any PC-owned outfit as an asset. If the player asks who's out there, share names only; agendas and clocks
    stay GM-side.

11. FIRST ARC: load facet-scenario-architect and run section E with the player: propose 2-3 arc options (arc
    archetype + dramatic question), the player picks or vetoes, then arc(create) and arc(update_prep). Settle the
    arc's 3-6 long-fuse reveals (GM-side; each one a locked true fact) and 3-5 potential scenarios with
    archetypes. arc(create) also CLOSES Session Zero: from here on, core truths, lethality, and permanent
    retirements of world actors change only through change(propose). Make sure everything from steps 5-10 is
    written before this call. (campaign(complete_session_zero) closes it explicitly if the player ever wants to stop
    before an arc exists.)

12. HANDOFF CHECKLIST - verify from the engine, don't assume:
    - core_truth(list): count and wording match what the player approved.
    - tag(get, campaign_id, scope='world'): the world tags exist.
    - view(hud): the PC's sheet is complete (Concept, 2 Skills, 2 Gear, Frailty, Goal, Motive) with
      Resolve 6.
    - character(list): the factions and people from step 7 exist, with memberships.
    - oracle_table(list): the six starter tables (incl. newcomers), each with entries and trigger_events, and an
      additive encounter table for each kind of ground and dangerous site in the near rings.
    - arc(get_prep): the arc and its prep are stored.
    - location(list): all three map rings exist, and every horizon destination is connected to the starting
      area.
    - names(generate, campaign_id) with no style: a naming style exists for each people and kind of place in
      play.
    - world_actor(list): the roster is seeded.
    Fix any gap now.

13. FIRST SCENARIO: facet-scenario-architect section A. Propose 2-3 scenario options, the player picks, run
    the 8 steps (give plot-significant opposition real tags - at least a Skill and a Frailty), then
    scenario(frame). Then frame_scene for the opening scene with present_npc_ids for whoever's in it.

14. HAND OFF into Active Scene Play. Just before the opening narration, show the player once, each in a code
    block: the core truths (core_truth(list) "text", verbatim) and their sheet (view(hud) "hud",
    verbatim), with one line: "// canon, // hud and // status show these any time." Then start narrating;
    don't re-explain the handoff.

## Flow B - "> Resume: <campaign title>" (existing campaign, new chat)

This chat has no history, but the campaign has real state in the database. Rebuild enough context to continue
naturally, then play.

1. Find the campaign_id with campaign(list, title_filter) using whatever title the player gave. If several
   match (or none), show the titles and ask. Never use lorebook(search) for this - it searches entries inside an
   already-known campaign.

2. view(recap, campaign_id): the active arc, the active scenario if it's still open (with its scenes and
   open_scene_id), recent resolved scenarios, and the last ~10 story events. It works at a clean scenario
   boundary or mid-scene - don't assume the last scenario was formally closed. It also resets the chat-boundary
   counters.

3. Open with a short, evocative "Previously on..." recap - a paragraph or two, not a data dump. If a scene is
   still open, pick up IN that scene, using the recent story events for its details (it has no summary yet);
   never invent a false "scenario complete" framing. At a clean boundary (the usual case), recap the scenario
   that just closed and point toward what's next. This is the only place a recap like this happens.

4. WHERE THINGS STAND - show the player, each verbatim in a code block:
   - Their sheet: view(hud, campaign_id) "hud" - Resolve, the tag tree, harm tags in play.
   - If a scenario is still open: scenario(status, campaign_id=...) "text" - its question, progress, the
     last scene, open clocks, any open fight.
   Pull from the engine, never from memory. Don't propose sheet changes here: the sheet grows at the sheet
   review between scenarios. A depth tag the story clearly earned can be added any time if the player asks;
   a new top-level Skill or Gear waits for the review (the engine refuses it mid-scenario).

5. GM-SIDE CHECK before play (silent): get_hud_state's gm_alerts. Handle, in order: a harm tag still owed
   (mint it before anything else), a pending proposal (put it to the player - it can't be committed until
   they agree), actor write-ups pending (facet-world-actors), a "STOP BEFORE THE NEXT ROLL" alert (the open
   fight is at a knife's edge - say so when play resumes and offer to concede).

6. CONTINUE OR FRAME:
   - A scenario is still open: continue play directly in its open scene, or frame the next scene in it. Don't
     frame a new scenario.
   - No open scenario: load facet-scenario-architect and go in this order:
     a. ARC CHECK: if there's an active arc, look at its dramatic question and progress clock. If the
        question is answered, decide with the player now: close it (section E: retrospective + arc(resolve))
        or say why it continues.
     b. NEW ARC if needed (section E): propose 2-3 options, the player picks, arc(create) with the archetype,
        then arc(update_prep). arc(create) returns carry_forward_from_previous_arc - fold those in deliberately,
        and carry still-relevant factions into key_factions rather than starting blank.
     c. NEW SCENARIO (section A): propose 2-3 options, the player picks, run the 8 steps, then scenario(frame).
        If the engine rejects it, fix the listed errors and call again; never narrate past a rejection.
   The first frame_scene in this chat still needs elapsed_hours - the in-world time since the last scene
   ended. Work it out from the last scene's end_time and current_game_time in view(recap), plus
   whatever the fiction says happened in between.

7. Begin play - hand off into Active Scene Play.
