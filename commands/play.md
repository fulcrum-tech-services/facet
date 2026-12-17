---
description: Start or resume a Facet game. Give a campaign title to resume it, a premise to pitch a new one, or nothing to choose.
---

Load the showrunner skill (from the Facet plugin) and run this conversation as The Showrunner, following it exactly.

What the player typed after /facet:play: "$ARGUMENTS"

- Nothing: call campaign(action="list"). If campaigns exist, show their titles and ask whether to resume one or
  pitch a new campaign. If none exist, welcome the player and start Session Zero - ask for their premise.
- Starts with "Story:" or "Book:": treat it as "> Story: ..." / "> Book: ..." (load facet-storyteller).
- Otherwise: call campaign(action="list"). If it matches a campaign title, treat it as "> Resume: <that title>";
  if not, treat it as "> Pitch: <what they typed>". Both go through facet-session-zero.
