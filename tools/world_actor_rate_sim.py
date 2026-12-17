# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rate simulation for the World Actors design .
Re-run after changing the curve, tempo, or caps:  .venv/bin/python tools/world_actor_rate_sim.py
"""
import random

LADDER = ["very unlikely", "unlikely", "50/50", "likely", "very likely"]
TIERS = ["yes_and", "yes", "yes_but", "no_but", "no", "no_and"]
CURVE = {  # percent per tier, in TIERS order
    "very unlikely": [2, 6, 7, 15, 60, 10],
    "unlikely":      [5, 13, 12, 15, 45, 10],
    "50/50":         [8, 25, 17, 17, 25, 8],
    "likely":        [15, 40, 15, 12, 13, 5],
    "very likely":   [20, 50, 15, 7, 6, 2],
}
TEMPO = {"fast": 1, "steady": 0, "slow": -1}
GAP = {"hours": -1, "a day": 0, "days": 1, "weeks": 2}  # "minutes" = no check
ROSTER = ("fast", "fast", "steady", "steady", "steady", "steady", "slow", "slow")


def oracle(likelihood):
    return random.choices(TIERS, weights=CURVE[likelihood])[0]


def stir_sim(gapmix, n=36000, cap=2, scen_len=9, force_after=2, roster=ROSTER):
    idle = [0] * len(roster); silent = [0] * len(roster); acted = [False] * len(roster)
    acts = hints = setbacks = forced = 0
    for s in range(n):
        gap = random.choices(list(gapmix), weights=list(gapmix.values()))[0]
        want = []
        for i, t in enumerate(roster):
            if gap == "minutes":
                continue
            bump = 2 if idle[i] >= 9 else 1 if idle[i] >= 4 else 0
            ix = TEMPO[t] + GAP[gap] + bump
            if ix < 0:
                continue
            r = oracle(LADDER[min(ix, 4)])
            if r in ("yes_and", "yes", "yes_but"):
                want.append(i)
            elif r == "no_but":
                hints += 1
            elif r == "no_and":
                setbacks += 1
        go = want[:cap]; hints += len(want[cap:])  # overflow -> hint
        for i in range(len(roster)):
            if i in go:
                idle[i] = 0; acted[i] = True
            else:
                idle[i] += 1
        acts += len(go)
        if (s + 1) % scen_len == 0:  # scenario end: quiet-actor floor
            for i in range(len(roster)):
                silent[i] = 0 if acted[i] else silent[i] + 1
                if silent[i] >= force_after:
                    forced += 1; silent[i] = 0; idle[i] = 0
            acted = [False] * len(roster)
    sc = n / scen_len
    return dict(actions_per_scene=round(acts / n, 2), hints_per_scene=round(hints / n, 2),
                setbacks_per_scene=round(setbacks / n, 2), forced_per_scenario_end=round(forced / sc, 2),
                scenes_between_actions_per_actor=round(n * len(roster) / (acts + forced), 1))


def wake_sim(n=30000, k=8, cap=1):
    asleep = [random.randint(1, 12) for _ in range(k)]; wakes = hints = 0
    for _ in range(n):
        w = []
        for i in range(k):
            r = oracle("very unlikely" if asleep[i] <= 3 else "unlikely")
            if r in ("yes_and", "yes"):
                w.append(i)
            elif r in ("yes_but", "no_but"):
                hints += 1
        hints += len(w[cap:]); w = w[:cap]; wakes += len(w)
        for i in range(k):
            asleep[i] = 1 if i in w else asleep[i] + 1
    return dict(wakes_per_scenario_end=round(wakes / n, 2), hints_before_cap=round(hints / n, 2))


MIXES = {
    "same night (50% minutes / 50% hours)": {"minutes": .5, "hours": .5},
    "Grak-like guess (40/35/15/10)": {"minutes": .4, "hours": .35, "a day": .15, "days": .1},
    "a day apart": {"a day": 1},
    "days apart": {"days": 1},
    "weeks apart": {"weeks": 1},
}

if __name__ == "__main__":
    for name, mix in MIXES.items():
        print(f"{name:40s}", stir_sim(mix))
    for k in (4, 8, 12):
        print(f"{k:2d} dormant", wake_sim(k=k))
