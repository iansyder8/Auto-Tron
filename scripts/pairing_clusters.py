"""
pairing_clusters.py — referee cluster check (drop-in beside validation.py).

The standing repeated-pairings rule is pairwise only ("no pair more than
twice; 3+ flagged"). Audited against the locked ETC26 Days 1–4 actuals (302
games, 105 referees) that rule held cleanly — yet 39 pairs shared two games
INSIDE A SINGLE DAY and 19 trios sat at 6-of-6 (all three mutual pairings at
2, i.e. three referees sharing six games between them). Both are invisible to
the pairwise metric and both are what makes a group *look* like it always
works together. Cause is structural (only ~12 refs can take an 80-point Open)
so everything here is SOFT — no build that passes today starts failing.

Adds to the validation summary:
    Same-day repeated pairs / target / by day
    Referee clusters (trios) + flag threshold
    Repeated pairings max (cluster check)
    Repeated identical crews
    Cluster check: games considered
and soft items under three categories: "Same-Day Pairing", "Referee Cluster",
"Repeated Crew" (capped at TOP_N_REPORTED each, "…and N more" tail).

Finals-team crews are exempt (a nominated Gold-Medal team is a fixed trio by
design), matching validation.py's treatment.

Integration: at the end of validation._validate_refs(...):
    from pairing_clusters import check_pairing_clusters
    check_pairing_clusters(vr, assignments)

Standalone (audit locked-day captures without the solver):
    python3 pairing_clusters.py actuals/day_1.json actuals/day_2.json ...
"""
from collections import defaultdict
from itertools import combinations

SAME_DAY_PAIR_TARGET = 1   # max games a pair should share within one day
CLUSTER_FLAG_AT = 5        # flag a trio when its 3 mutual pairings sum to >= this (max 6)
CLUSTER_MIN_PAIR = 2       # ...and every mutual pair is >= this (a real clique)
CREW_REPEAT_TARGET = 1     # an identical 3-ref crew should appear at most once
TOP_N_REPORTED = 25        # per-category cap on soft items


def _rid(a):
    r = a.get("ref")
    return r["display"] if isinstance(r, dict) else str(r)


def _crews(assignments):
    """-> list of (day, slot_label, field, division, [rids sorted]) for non-finals games."""
    by_game = defaultdict(list)
    meta = {}
    for a in assignments:
        if a.get("finals_team") is not None:
            continue
        g = a["game"]
        by_game[id(g)].append(_rid(a))
        meta[id(g)] = (int(a["day"]), str(g.get("slot"))[:5], g.get("field"), g.get("division"))
    out = []
    for gid, rids in by_game.items():
        d, s, f, dv = meta[gid]
        out.append((d, s, f, dv, tuple(sorted(set(rids)))))
    return sorted(out, key=lambda x: (x[0], x[1], str(x[2]), x[4]))


def analyse(assignments):
    crews = _crews(assignments)
    pair_total = defaultdict(int)
    pair_day = defaultdict(int)          # (day, pair) -> n
    crew_count = defaultdict(int)        # full crew tuple -> n
    for d, s, f, dv, rids in crews:
        if len(rids) >= 3:
            crew_count[rids] += 1
        for p in combinations(rids, 2):
            pair_total[p] += 1
            pair_day[(d, p)] += 1

    same_day = sorted(((d, p, n) for (d, p), n in pair_day.items() if n > SAME_DAY_PAIR_TARGET),
                      key=lambda x: (-x[2], x[0], x[1]))
    by_day = defaultdict(int)
    for d, p, n in same_day:
        by_day[d] += 1

    # trios: every candidate trio among refs that share >=CLUSTER_MIN_PAIR with someone
    adj = defaultdict(set)
    for (a, b), n in pair_total.items():
        if n >= CLUSTER_MIN_PAIR:
            adj[a].add(b); adj[b].add(a)
    trios = {}
    for a in sorted(adj):
        for b, c in combinations(sorted(adj[a]), 2):
            if c in adj[b]:
                t = tuple(sorted((a, b, c)))
                if t in trios:
                    continue
                ps = [pair_total[tuple(sorted(x))] for x in combinations(t, 2)]
                if min(ps) >= CLUSTER_MIN_PAIR and sum(ps) >= CLUSTER_FLAG_AT:
                    trios[t] = (sum(ps), ps)
    trios_sorted = sorted(trios.items(), key=lambda kv: (-kv[1][0], kv[0]))
    repeated_crews = sorted(((c, n) for c, n in crew_count.items() if n > CREW_REPEAT_TARGET),
                            key=lambda x: (-x[1], x[0]))
    return {
        "games": len(crews),
        "max_pair": max(pair_total.values()) if pair_total else 0,
        "same_day": same_day, "same_day_by_day": dict(sorted(by_day.items())),
        "trios": trios_sorted, "repeated_crews": repeated_crews,
    }


def check_pairing_clusters(vr, assignments):
    r = analyse(assignments)
    vr.add_info("Same-day repeated pairs", len(r["same_day"]))
    vr.add_info("Same-day pair target", SAME_DAY_PAIR_TARGET)
    vr.add_info("Same-day repeats by day",
                ", ".join(f"Day{d}: {n}" for d, n in r["same_day_by_day"].items()) or "none")
    vr.add_info("Referee clusters (trios)", len(r["trios"]))
    vr.add_info("Cluster flag threshold",
                f"sum of 3 mutual pairings >= {CLUSTER_FLAG_AT} of 6, each pair >= {CLUSTER_MIN_PAIR}")
    vr.add_info("Repeated pairings max (cluster check)", r["max_pair"])
    vr.add_info("Repeated identical crews", len(r["repeated_crews"]))
    vr.add_info("Cluster check: games considered", r["games"])

    def _emit(cat, items, fmt):
        for it in items[:TOP_N_REPORTED]:
            vr.add_soft(cat, fmt(it))
        if len(items) > TOP_N_REPORTED:
            vr.add_soft(cat, f"…and {len(items) - TOP_N_REPORTED} more")
    _emit("Same-Day Pairing", r["same_day"],
          lambda x: f"Day{x[0]}: {x[1][0]} & {x[1][1]} share {x[2]} games (target {SAME_DAY_PAIR_TARGET})")
    _emit("Referee Cluster", r["trios"],
          lambda kv: f"{' / '.join(kv[0])}: {kv[1][0]} of 6 mutual pairings ({'+'.join(map(str, kv[1][1]))})")
    _emit("Repeated Crew", r["repeated_crews"],
          lambda x: f"{' / '.join(x[0])}: identical crew {x[1]}× (target {CREW_REPEAT_TARGET})")
    return r


if __name__ == "__main__":
    import json, sys
    assignments = []
    for p in sys.argv[1:]:
        rec = json.load(open(p))
        for g in rec.get("games", []):
            for rid in g.get("refs", []):
                assignments.append({"day": rec["day"], "ref": {"display": rid},
                                    "game": {"slot": g.get("slot"), "field": g.get("field"),
                                             "division": g.get("division")}})
    r = analyse(assignments)
    print(f"games {r['games']}  max pair {r['max_pair']}")
    print(f"same-day repeated pairs: {len(r['same_day'])}  by day: {r['same_day_by_day']}")
    print(f"clusters (trios): {len(r['trios'])}")
    for t, (s, ps) in r["trios"][:TOP_N_REPORTED]:
        print(f"  {' / '.join(t)}: {s}/6 ({'+'.join(map(str, ps))})")
    print(f"repeated identical crews: {len(r['repeated_crews'])}")
