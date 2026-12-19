---
name: facet-rules-reference
description: 'Use for an exact Facet number or rule - odds behind each likelihood word, harm table, Resolve, Heat, Scene Type die, twist counter, lethality - or to explain a rule to the player. Matches the live engine; trust it over memory. When: Loaded by facet-ooc-assistant for a player''s rules question, by facet-conflict-resolution for exact numbers mid-fight, or directly whenever play needs a number it shouldn''t reconstruct from memory.'
---

# Facet - Rules Reference

Every number here was read out of the engine's own code (db.py) when this was written (2026-12-17).
The engine applies them; this file is so you can explain them and judge well. If this file and a tool reply
ever disagree, the tool reply is right - say so, and the file gets fixed.

Explaining a rule to the player: plain words first, the number only if they ask or it helps. Never explain a
rule using anything GM-only (hidden tags, a faction's actual Heat, the roster, prep).

## The roll

Two tools roll; you never decide an uncertain outcome yourself.
- resolve_action - anything a character ATTEMPTS whose outcome is in doubt. Stakes (what a bad result costs)
  are stated before the roll.
- ask_oracle - a FACT in doubt (is the gate guarded? is he home?). No stakes.

Both take one likelihood word, chosen by ONE holistic judgment over every relevant tag and the
circumstances. The most specific matching tag anchors it: a defining competence in its exact wheelhouse can go
straight to very likely; a loosely related tag moves it a notch at most. No adding up, no modifiers on top.

The six results, best to worst:
  yes_and   a fuller success than asked - a bonus riding on the SAME outcome
  yes       clean success
  yes_but   the SAME success, incomplete - partial, slower, costlier, or less clean, never a reason to bolt on a separate complication
  no_but    the SAME failure, softened - doesn't fully land, or surfaces a true fact about something already established
  no        failure
  no_and    the SAME failure, worse - a fuller failure than feared

"But" and "and" are a dial on how completely the one stated outcome lands, not a slot for a second, unrelated
event. A newly invented actor, object, or force (a monster, a storm, a hidden power) is reserved for when
nothing already established in the scene's tags can plausibly supply the cost or consolation - and never
twice in the same scene.

The odds behind each word (percent):
                   yes_and  yes  yes_but | no_but  no  no_and | any yes  extreme
  very unlikely       2      6      7    |   15    60    10   |   15       12
  unlikely            5     13     12    |   15    45    10   |   30       15
  50/50               8     25     17    |   17    25     8   |   50       16
  likely             15     40     15    |   12    13     5   |   70       20
  very likely        20     50     15    |    7     6     2   |   85       22

Plain version for the player: "likely" succeeds about 7 times in 10 and "very unlikely" about 1 in 7; a
catastrophe (no_and) is rare at the top of the scale and common at the bottom.

## Tags

Tags are the only descriptors - no stats, no numbers on the sheet. A tag is a short phrase that's true about
something ("Crack Shot", "Pouring Rain", "Owes the Guild"), and tags feed the likelihood judgment.

- On: the world, an arc, a scenario, a scene, a character, a location, or an open conflict.
- How long it lasts: permanent, arc, scenario, scene, conflict, or boost. Scene tags lapse at the scene's
  close; conflict tags when the conflict ends; scenario tags at scenario close.
- Boost: a one-shot advantage (a yes_and or a clever move usually earns one). Using it on a roll consumes it.
- Harm: a lasting tag from being taken out (origin harm). It makes later rolls harder until dealt with -
  dealing with it is an attempt like any other (rest, a healer, making amends), and success lapses it.
- Hidden tags: GM-only truths. Never shown to the player, never named in an explanation.
- The PC's sheet is tags too: one Concept, 2 Skills and 2 Gear to start, one Frailty (a weakness that can be
  used against them), and a Goal, Motive, and Nemesis.
- Depth vs breadth: a sheet grows mostly by DEPTH - refinements under an existing Skill or Gear ("Crack Shot"
  > "Trick Shots at Range"), earned by how the PC handles things, minted at scene close. A new top-level Skill
  or Gear is BREADTH - only at the sheet review between scenarios (the engine refuses it mid-scenario). A
  healthy long-running sheet is 2-3 Skills with rich trees under them, not 8 flat ones.
- Factions have tags; a member acting on a faction's behalf may draw on them (and its Frailty can be used
  against them). A faction's tags also count when one of its members is in the scene or the roll.
- Feelings are tags too (GM-only, hidden). Every character, faction, and organization holds a feeling
  toward the PC (and maybe others), -5 to +5, set when they're created. The engine keeps one hidden tag
  per feeling, by band - it changes only when the score crosses into a new band:
  -5         Hostile to X
  -4 to -3   Resents X
  -2 to -1   Wary of X
  0          (no tag)
  +1 to +2   Friendly to X
  +3 to +4   Trusts X
  +5         Devoted to X
- Standing between powers (relationship(stance)) is a hidden tag the same way; neutral has none: allied "Allied with X", trading "Trades with X", wary "On guard against X", rival "Rivals X", hostile "Enemy of X", at_war "At war with X", truce "Under truce with X", secret_ally "Secretly allied with X", part_of "Part of X", vassal "Vassal of X", patron "Patron of X".
- When a feeling crosses a band or a stance changes, the old tag lapses, the new one is minted, and the
  holder's other tags come back for review - the GM decides that turn which still hold. Feeling and stance
  are separate: neither moves the other.

## Resolve

- Every PC has Resolve 6 - the capacity to keep going in a fight of any kind (physical, social, mental).
- Refills: fully at every scene's close (held while a conflict is still open - then it refills when that
  conflict closes), when a conflict ends, and after being taken out.
- Opposition is sized from the fiction against the PC's 6, with no fixed table: well under 6 = Minor (a
  pushover); about 6 = Notable or Major (deliberately ambiguous - campaign tone decides); clearly above 6 =
  Epic (not beatable straight up - needs allies, an edge, or another way).
- A plain name can have Resolve too - a storm, a mob, a locked vault.

## The harm table (exchanges inside a conflict)

  yes_and  3 to the target      no_but  1 to the actor
  yes      2 to the target      no      2 to the actor
  yes_but  1 to the target      no_and  3 to the actor

A good result hits the target's Resolve (Cause); a bad one hits the actor's (Take). The worst one exchange can
do is 3. So once the PC's Resolve is 3 or less in an open conflict, one bad exchange can take them out - the
engine flags it ("STOP BEFORE THE NEXT ROLL") and you pause to let the player choose: press on, change
tack, or concede.

## Challenge, Contest, Conflict (procedure: facet-conflict-resolution)

- Challenge - an obstacle worth several beats that nobody is actively defending (a storm crossing, a sheer
  wall, cracking a vault before the guards notice). The obstacle always has Resolve - how much it takes to get
  through, sized like opposition (a rotten rope bridge 2-3, a night crossing of the pass about 6, the citadel
  wall 8+). It never acts: every roll is the PC's (or an ally's) attempt. Good results wear the obstacle down
  and bad ones drain the PC, by the harm table. Obstacle at 0 = through; PC at 0 = taken out (the stakes
  happen); either side can concede first. Most obstacles are still ONE roll - a challenge is for the ones
  worth three or more beats. The line with Conflict: is anyone actively trying to beat the PC? Then it's a
  Conflict (a dozing sentry is an obstacle; an alert one is opposition).
- Contest - a race, no harm (a chase, a debate, a bidding war). Yes-results score for the actor's side,
  no-results for the other side; extremes (yes_and, no_and) score 2, the rest 1. First to the target wins -
  3 by default. The moment anyone attacks, it's a Conflict.
- Conflict - sides trying to hurt, break, or beat each other. Every opposing side has Resolve; the harm table
  applies. The PC acts, then each engaged opponent acts once.
- One open at a time. It survives scene changes, but never its scenario - an unresolved one is abandoned when
  the scenario closes.

## Taken out, conceding, death

- Taken out (Resolve hits 0): the declared stakes happen, fully. The PC takes ONE lasting harm tag (scenario
  length or longer) and Resolve refills. With lethality off, taken out means loss, capture, or injury - never
  death.
- Conceding: before being taken out, either side can give up. The conceding side says how it ends (within the
  stakes) and pays with a tag ("Owes the Guild" - scenario length by default, longer if it should last).
  Conceding is usually cheaper than being taken out; that's the point of offering it.
- Lethality - the campaign's setting, on the player HUD:
    off       no one dies; the worst is being taken out.
    declared  death only in a conflict flagged lethal BEFORE it starts (the default).
    gritty    lethal conflicts, plus single deadly moments outside a fight (a fall, a poison) - a single
              lethal roll kills only on no_and.
  In every setting, death is announced before any roll that could cause it - never sprung after the dice.
  Changing it after Session Zero takes the player's agreement (propose, then commit).
- PC death (taken out in a lethal conflict, or no_and on a single lethal roll): the PLAYER chooses - end the campaign
  here; continue with a new PC in the same world (the old PC's Goal, Motive, and Nemesis become story
  threads); or survive near death with a permanent tag. Never chosen for them.

## The twist counter

Every extreme result in a scene - yes_and or no_and, from resolve_action or an in-play ask_oracle - counts.
At 3, a twist fires right then: the reply carries a plot_twist table entry and the counter resets to 0. The
twist gets played into that moment, not saved for later. A scene with several wild swings will usually get
one.

## Heat

Heat is how hard a faction or entity is paying attention to the PC. It only moves when a risky action names
whose attention it courts.
- Rises on a bad result against that entity: no_but +1, no +1, no_and +2. Good results don't raise it.
- Bands: quiet 0-2, watching 3-5, hunting 6+. Maximum 10.
- Crossing into watching or hunting brings that faction's response - a table roll, and its hunt or pressure
  clock starting or advancing. Expect them to do something soon, onscreen or off.
- Cooling off: at each scenario's close, Heat drops by 2 for every entity the PC made no risky roll against
  that scenario. A faction just into hunting (6) is back to quiet after two scenarios of lying low; one at the
  maximum takes four.
- The player HUD lists every faction watching or hunting the PC, with its Heat number. Quiet ones don't show.

## The Scene Type die

Rolled by the engine when a scene closes; it sets the NEXT scene's type, and it isn't overridden:
  1-3  dramatic   stakes rise - pressure, danger, or a hard choice arrives
  4-5  quiet      room to recover, plan, talk, follow a lead, deal with a harm tag
  6    meanwhile  cut away from the PC - a short scene showing what someone else is doing; it ends on
                  something the PC will run into. You just watch it: no input, no rolls. What you
                  saw, your character doesn't know. Never two in a row - a
                  second one becomes quiet.
(The first scene of a campaign is dramatic.)

## Time and travel

- The engine's clock is the truth; never keep a running count yourself.
- Travel time is computed by the engine from the route: distance, terrain, and mode (foot, mounted, wagon,
  boat, flying), with 8 travelling hours a day. On foot that's 3 mph on a road, 1.5 in forest or snow, 1 in
  marsh or mountains. Mounted is about 1.5x on roads and open ground, a little faster in forest and hills,
  and no faster in marsh or mountains; wagons can't cross marsh or mountains at all.
- A route can carry a barrier (a snowed-in pass, a toll bridge, a locked gate) - the trip won't go through
  until it's dealt with in play.

## Ground rules and growth

- Core truths: up to 12 per campaign - the world rules a typical story would get wrong.
- After Session Zero, three things change only with the player's agreement, proposed one turn and committed on
  a later one: core truths, lethality, and permanently retiring a major world power.
- The sheet review at each scenario's close is the PC's growth window - the player's call. Up to two suggested
  changes, each tied to something that happened: refine a tag, rewrite or lapse an outgrown one, update Goal,
  Motive, or Nemesis, and rarely one new top-level Skill or Gear.
