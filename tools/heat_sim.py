# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Heat rate simulation (plan 1.18 / D10). Re-run after changing HEAT_* or the oracle curve:
    .venv/bin/python tools/heat_sim.py

Reads the LIVE engine constants from db.py (ORACLE_CURVE, ORACLE_TIERS, HEAT_RISE, HEAT_DECAY_PER_SCENARIO,
HEAT_BANDS, HEAT_MAX) as variant "current", then compares alternatives on the same play model.

Engine rules simulated exactly as coded:
  - a risky roll with heat_target_id on a no_but/no/no_and band raises that faction's heat (capped at max);
  - at scenario end, every faction with NO heat-targeted roll this scenario decays (floor 0);
    a faction you rolled against at all (even a success) does not decay that scenario.
Play-model assumptions (the part to argue with):
  - 4 factions; arcs of 4 scenarios, each arc has one main antagonist faction.
  - each scenario has one focus faction: the arc antagonist 60%, otherwise a random other faction.
  - risky rolls against the focus faction per scenario: cautious 1-3, normal 2-5, reckless 4-8 (uniform).
  - each non-focus faction has a 25% chance of one incidental risky roll in a scenario.
  - likelihood mix on risky rolls: very unlikely 5%, unlikely 20%, 50/50 40%, likely 25%, very likely 10%.
Variant F changes the decay rule: only a roll that actually RAISED heat blocks that scenario's decay.
Pass variant-name prefixes to run a subset:  tools/heat_sim.py current B F
"""
import os
import random
import sys
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("FACET_DB_PATH", "/tmp/heat_sim_unused.db")
import db  # noqa: E402

TIERS, CURVE = db.ORACLE_TIERS, db.ORACLE_CURVE
LIK = list(CURVE)
LIK_MIX = [5, 20, 40, 25, 10]
PROFILES = {"cautious": (1, 3), "normal": (2, 5), "reckless": (4, 8)}
N_FACTIONS, ARC_LEN, CAMPAIGN_SCENARIOS = 4, 4, 32

VARIANTS = {
    "current":            dict(rise=dict(db.HEAT_RISE), decay=db.HEAT_DECAY_PER_SCENARIO,
                               bands=tuple(f for f, _ in db.HEAT_BANDS), mx=db.HEAT_MAX),
    "A no_but=0":         dict(rise={"no": 1, "no_and": 2}, decay=1, bands=(0, 3, 6), mx=10),
    "B decay 2":          dict(rise={"no_but": 1, "no": 1, "no_and": 2}, decay=2, bands=(0, 3, 6), mx=10),
    "C decay 2, max 8":   dict(rise={"no_but": 1, "no": 1, "no_and": 2}, decay=2, bands=(0, 3, 6), mx=8),
    "D no_but=0, dec 2":  dict(rise={"no": 1, "no_and": 2}, decay=2, bands=(0, 3, 6), mx=10),
    "E bands 4/8, dec 2": dict(rise={"no_but": 1, "no": 1, "no_and": 2}, decay=2, bands=(0, 4, 8), mx=10),
    "F decay 2, only a RISE blocks decay": dict(rise={"no_but": 1, "no": 1, "no_and": 2}, decay=2, bands=(0, 3, 6),
                                                mx=10, block="rise"),
}
NAMES = ("quiet", "watching", "hunting")


def band(h, bands):
    b = 0
    for i, f in enumerate(bands):
        if h >= f:
            b = i
    return b


def roll_rise(v):
    lk = random.choices(LIK, weights=LIK_MIX)[0]
    return v["rise"].get(random.choices(TIERS, weights=CURVE[lk])[0], 0)


def one_scenario(v, k, start=0):
    h = start
    for _ in range(k):
        h = min(v["mx"], h + roll_rise(v))
    return h


def single_scenario_table(v, n=40000):
    """End band after ONE scenario focused on a faction starting at 0, by number of risky rolls."""
    out = {}
    for k in (2, 4, 6):
        c = Counter(band(one_scenario(v, k), v["bands"]) for _ in range(n))
        out[k] = [100 * c[i] / n for i in range(3)]
    return out


def arc_of_antagonism(v, profile="normal", n=20000, scenarios=3):
    """Faction is the focus of N scenarios in a row from 0: P(hunting) at the end."""
    lo, hi = PROFILES[profile]
    hunting = 0
    pinned = 0
    for _ in range(n):
        h = 0
        for _ in range(scenarios):
            h = one_scenario(v, random.randint(lo, hi), h)
        hunting += band(h, v["bands"]) == 2
        pinned += h == v["mx"]
    return 100 * hunting / n, 100 * pinned / n


def cooloff(v):
    """Scenarios of no contact to drop to quiet, from the floor of hunting / from max / from the floor of watching."""
    def steps(h):
        s = 0
        while band(h, v["bands"]) > 0:
            h = max(0, h - v["decay"])
            s += 1
        return s
    return steps(v["bands"][2]), steps(v["mx"]), steps(v["bands"][1])


def campaign(v, profile="normal", runs=3000):
    lo, hi = PROFILES[profile]
    ends = {"antagonist": Counter(), "other": Counter()}
    pinned = Counter()
    crossings_up = crossings_down = 0
    hunting_eps = 0
    scen_total = runs * CAMPAIGN_SCENARIOS
    for _ in range(runs):
        heat = [0] * N_FACTIONS
        hunting_now = [False] * N_FACTIONS
        ant = 0
        for s in range(CAMPAIGN_SCENARIOS):
            if s % ARC_LEN == 0:
                ant = random.randrange(N_FACTIONS)
            focus = ant if random.random() < 0.6 else random.choice([f for f in range(N_FACTIONS) if f != ant])
            risked = set()
            for f in range(N_FACTIONS):
                k = random.randint(lo, hi) if f == focus else (1 if random.random() < 0.25 else 0)
                if k and v.get("block", "roll") == "roll":
                    risked.add(f)
                for _ in range(k):
                    before = band(heat[f], v["bands"])
                    r = roll_rise(v)
                    if r:
                        risked.add(f)
                    heat[f] = min(v["mx"], heat[f] + r)
                    if band(heat[f], v["bands"]) > before:
                        crossings_up += 1
            for f in range(N_FACTIONS):
                if f not in risked and heat[f] > 0:
                    before = band(heat[f], v["bands"])
                    heat[f] = max(0, heat[f] - v["decay"])
                    if band(heat[f], v["bands"]) < before:
                        crossings_down += 1
            for f in range(N_FACTIONS):
                role = "antagonist" if f == ant else "other"
                b = band(heat[f], v["bands"])
                ends[role][b] += 1
                if heat[f] == v["mx"]:
                    pinned[role] += 1
                if b == 2 and not hunting_now[f]:
                    hunting_eps += 1
                hunting_now[f] = b == 2
    pct = {r: [100 * c[i] / sum(c.values()) for i in range(3)] for r, c in ends.items()}
    pin = {r: 100 * pinned[r] / sum(ends[r].values()) for r in ends}
    return pct, pin, crossings_up / scen_total, crossings_down / scen_total, hunting_eps / runs


def main():
    random.seed(20261216)
    print((__doc__ or "").split("Engine rules")[0].strip())
    only = sys.argv[1:]
    for name, v in VARIANTS.items():
        if only and not any(name.startswith(o) for o in only):
            continue
        rise = ", ".join(f"{k} +{n}" for k, n in v["rise"].items())
        print(f"\n=== {name}: rise {rise}; decay {v['decay']}/scenario; bands quiet 0 / watching {v['bands'][1]} / "
              f"hunting {v['bands'][2]}; max {v['mx']}")
        print("  1 focused scenario from 0 -> end band % (quiet / watching / hunting):")
        for k, p in single_scenario_table(v).items():
            print(f"    {k} risky rolls: {p[0]:5.1f} / {p[1]:5.1f} / {p[2]:5.1f}")
        for prof in PROFILES:
            h2, _ = arc_of_antagonism(v, prof, scenarios=2)
            h3, pin3 = arc_of_antagonism(v, prof, scenarios=3)
            print(f"  focus of 2 / 3 scenarios in a row ({prof:8s}): hunting {h2:5.1f}% / {h3:5.1f}%   "
                  f"(pinned at max after 3: {pin3:4.1f}%)")
        a, b, c = cooloff(v)
        print(f"  lay-low cool-off to quiet: from hunting floor {a} scenarios, from max {b}, from watching floor {c}")
        for prof in PROFILES:
            pct, pin, up, down, eps = campaign(v, prof)
            print(f"  campaign ({prof:8s}): antagonist ends {pct['antagonist'][0]:4.0f}/{pct['antagonist'][1]:3.0f}/"
                  f"{pct['antagonist'][2]:3.0f}%  others {pct['other'][0]:3.0f}/{pct['other'][1]:3.0f}/"
                  f"{pct['other'][2]:3.0f}%  pinned(ant) {pin['antagonist']:4.1f}%  band crossings/scenario "
                  f"up {up:.2f} down {down:.2f}  hunting episodes/32 scen {eps:.1f}")


if __name__ == "__main__":
    main()
