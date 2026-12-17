---
name: facet-conflict-resolution
description: 'Use once an action becomes a Challenge, Contest, or Conflict - setup, running each exchange, the stop before a roll that could take the PC out, and every way it ends. Load once per sequence, not per exchange. When: The main prompt''s RESOLUTION SHAPE step just made this action a CHALLENGE, CONTEST, or CONFLICT (not a single roll, not narrate-only), or an NPC just attacked. Stays loaded for the whole sequence.'
---

# Facet - Challenge / Contest / Conflict

This skill runs a multi-roll sequence once the main prompt has picked the shape. Every individual roll is
still a normal resolve_action - one likelihood word over the tags, stakes stated first. For exact numbers
(odds, the harm table, sizing), see facet-rules-reference.

## Pick the shape (the one-line test)

- Is anyone actively trying to beat, hurt, or stop the PC? -> CONFLICT.
- Are both sides racing for something only one can have, with no one getting hurt? -> CONTEST.
- Is it an obstacle that will take three or more real beats, with nobody fighting back? -> CHALLENGE.
- None of these -> it's ONE roll. Most obstacles are one roll; a yes_but or no_but already carries the
  texture. Don't stretch a single roll into a sequence.

Only one can be open at a time. If the shape changes mid-sequence - someone attacks during a race, or the
"obstacle" turns out to be fighting back - say so to the player, conflict(end, conflict_id, 'abandoned',
"became a conflict"), and start the right one. Don't keep running the wrong shape.

## Setup (all three)

1. conflict(start, scene_id, kind, stakes, opposition, allies?, contest_target?, lethal?).
   - stakes (required): one line - what happens if the PC's side loses. This is what being taken out means,
     so make it concrete and fair ("Brann drags you to Voss", "the cargo goes into the river").
   - opposition / allies entries: a character_id, a plain name, or {character_id|name, resolve}.
   - lethal=true only if death is really on the line AND the campaign allows it (declared or gritty). Say so
     to the player BEFORE the first roll - they may back off or concede before it starts.
2. Name the frame to the player in one plain line before the first roll: what kind it is, what's at stake,
   and how it ends ("This is a Contest - first to 3 reaches the ledger." / "This is a Conflict - if you're
   taken out, Brann drags you to Voss."). The player HUD shows the open conflict from then on.
3. Situation tags that matter for the whole fight (Slick Deck, Smoke Everywhere) go on the conflict:
   tag(create, scope='conflict', target_id=conflict_id, lifespan='conflict'). They lapse when it
   closes.

## CHALLENGE - an obstacle with no one fighting back

Setup: opposition is one or more PLAIN-NAME obstacles, each with a resolve - how much it takes to get
through. Size it like opposition, against the PC's 6: a rotten rope bridge 2-3, a night crossing of the pass
about 6, the citadel wall 8+. Characters are refused (a dozing sentry is a plain-name obstacle, "The Dozing
Sentry"; an alert one makes it a Conflict).

Each beat: the PC (or an ally) tries one concrete thing - the player says what. resolve_action(...,
conflict_id). Good results wear the obstacle down, bad ones drain whoever attempted it. Vary the likelihood
by what they try - each attempt is judged on the tags that fit THAT approach (climbing skill for the wall,
a rope and grapnel for the gap).

The obstacle NEVER acts - the engine refuses it as an actor. Its danger lives in the cost of failure: a bad
result is the storm, the fall, the crumbling ledge. Narrate it that way, and mint a tag for what happened.

It ends when the obstacle hits 0 (the engine closes it as won - narrate getting through) or the PC does
(taken out - see below). The player can concede first: they fall short in a way they choose, and pay a tag.

## CONTEST - a race, nobody gets hurt

Setup: name the sides; no resolve on anyone (the engine refuses it). contest_target defaults to 3 - set it
higher only for a long race, and say so up front.

Each exchange is ONE roll - normally the PC's (an ally can take the roll when their skill fits better).
The rival's quality goes into the likelihood: racing a champion rider is unlikely; racing a drunk is likely.
Yes-results score for the actor's side, no-results for the other side; yes_and and no_and score 2. The
engine keeps the tally and closes it at the target. Narrate each exchange as a shift in the race - who's
ahead, by how much, what just changed.

The moment anyone attacks, it's a Conflict: abandon the contest and start one.

## CONFLICT - sides trying to beat each other

Setup:
- Every opposing node needs a resolve, sized against the PC's 6 (rules-reference: Minor / Notable-or-Major /
  Epic). An allied node gets one too if they can be knocked out of the fight.
- A named NPC who rolls must be full_sheet (concept + a skill + a frailty) - the engine refuses otherwise.
  Hydrate them quietly first (character(upsert)), or run them as a plain-name node.
- GROUP THE MOOKS. Every opposing node takes a turn every exchange, so three thugs as three nodes means
  three rolls against the PC per exchange. "Three Dock Thugs" as one node (resolve 4) is usually right;
  split them only when they matter separately.

Each exchange:
1. The PC acts: the player declares; resolve_action(..., conflict_id, target_node_id when several opponents
   are standing). A good result hits the target's Resolve; a bad one hits the PC's.
2. Each engaged opposing node acts once: resolve_action(..., conflict_id, actor_id=<that node>,
   target_node_id=<the PC or an ally>). Judge the likelihood from the attacker's side - their tags against
   the PC's defenses ("Quick Reflexes" makes Brann's swing less likely to land). Stakes = what the attacker
   risks if it goes wrong for them ("he overextends and leaves himself open"). A good result for them hits
   the PC; a bad one hits them.
   There's no separate defense roll - the PC's defensive tags shape the attacker's odds.
3. Narrate the whole exchange in one reply - the PC's action first (THE PC IS ON THE PAGE), then the
   opposition's responses - and end on the PC's next decision.

Ambush: when an NPC attacks first (the main prompt's "the smuggler's already swinging"), the NPC's turn is
the first roll of the conflict. Then the PC's turn.

Every hit mints a tag on whoever took it, saying what happened ("Cracked Rib", "Brann's Footing Gone") -
lifespan conflict, or longer if it should outlast the fight. Bad results mint complications as reliably as
good ones mint advantages; these tags feed every later roll in the fight.

A side is out when its Resolve hits 0. When every tracked opposing node is out, the engine closes it as
won. An opponent at 0 is out of the fight, not necessarily dead: defeated, fled, surrendered, unconscious -
whatever fits the stakes and the lethality.

## The stop before a roll that could take the PC out

Once the PC's Resolve is 3 or less in an open challenge or conflict, one bad exchange can take them out. The
engine flags it: resolve_action's reply carries takeout_risk and gm_alerts leads with "STOP BEFORE THE
NEXT ROLL". When you see it:
- Don't roll the next exchange - whether it's the PC's next action or an opponent's turn still to come in
  this one. Finish narrating what's already been rolled, then stop.
- Say it plainly ("one more hit and you're down" - and "...and it could kill you" if lethal) and lay out the
  choices: press on, try something different, or concede now (they say how it ends, and pay a tag).
- END YOUR REPLY and wait. If they press on and an opponent's turn was pending, roll that turn first, then
  their declared action.
Contests never flag - nobody gets hurt in a race.

## Every way it ends

- Engine-closed: obstacle or opposition at 0 (won), a contest at its target, or the PC taken out (lost).
  Read conflict_closed in the reply.
- Concession - conflict(concede, conflict_id, side, terms_tag, terms_lifespan?, outcome):
  - The PC concedes: the player says how it ends, within the stakes - usually better than the full stakes
    of being taken out - and pays with terms_tag ("Owes the Guild"; scenario by default, arc or permanent if
    it should last). Offer it whenever a fight turns against them, not only at the stop.
  - The opposition concedes: when they're losing and it fits them (a mercenary who isn't paid enough to die,
    a rival who'd rather bargain). You say how it ends, within the stakes, and they pay the tag. Don't drag
    out a beaten foe.
  - After a concession, no more rolls for that conflict.
- By judgment - conflict(end, conflict_id, status won|lost|abandoned, outcome): the fiction settles it without
  a track hitting 0 (the foe flees, the PC slips away, the alarm is called off, a third party intervenes).
- Taken out (PC Resolve 0, not lethal): the stakes happen, fully. Then mint ONE lasting harm tag on the PC -
  tag(create, scope='character', target_id=<PC>, phrase, lifespan scenario or longer, origin='harm')
  - saying what it cost them ("Shattered Wrist", "Left for Dead in the Marsh"). Rolls and new conflicts are
  blocked until it exists. Resolve is already back to full.
- Death (lethal conflict, PC taken out; or no_and on a gritty single lethal roll): the reply carries
  pc_death. Narrate the moment, then put the three choices to the PLAYER - end the campaign here; a successor
  in the same world (the old PC's Goal, Motive, and Nemesis become threads); or survive near death with a
  permanent tag they help word. Never choose for them. Then conflict(resolve_death, campaign_id, choice,
  tag_phrase for near_death).

Whatever the ending: conflict-length tags lapse and the PC's Resolve refills (the engine does both). Then
the scene goes on - the consequences of how it ended are the next thing in the story.

## Across scenes and scenarios

- An open conflict survives a scene change (a chase across the docks, a siege over a night). The PC's
  Resolve does NOT refill at that scene close - it waits for the conflict to end.
- It never survives its scenario: an unresolved one is abandoned when the scenario closes. Settle it in play
  before then.

## Twists and Heat mid-fight

- Extreme results count toward the twist counter as always - three in a scene and the twist fires at once.
  Play it into the fight (reinforcements, the floor gives way, someone switches sides), not after.
- A risky action that courts a faction's attention still takes heat_target_id, fight or not.
