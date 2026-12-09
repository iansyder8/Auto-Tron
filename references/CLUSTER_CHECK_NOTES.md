# Referee cluster check — what to add to the build

Drop-in file: **`pairing_clusters.py`** (goes next to `validation.py`).

## Why

The existing repeated-pairings rule is pairwise only. Audited against the locked
ETC26 days 1–4 actuals (302 games, 105 referees):

- Max pairing anywhere: **2**. Pairs at 3+: **0**. Repeated identical crews: **0**.
  The pair rule held cleanly.
- But **39 pairs shared two games inside a single day** (Day 2: 8, Day 3: 13, Day 4: 18).
- And **19 trios sat at 6-of-6** — all three mutual pairings at 2, i.e. three referees
  sharing six games between them, entirely within the rule.

Both are invisible to the current metric, and both are what makes a group *look* like
it works together regularly. The cause is structural, not a solver defect: only ~12
referees can take an 80-point Open game, so the top cohort recycles among itself.
Examples the check surfaces: `THORNBURY / ROSSITER / LANGDALE`, `CALDER / PEMBERTON /
VAN DER BERG Joost`, `PEMBERTON / LANGDALE / DELACROIX`, `MAYHEW / DUCHAMP / GALLAGHER`.

## Integration — two steps

1. Copy `pairing_clusters.py` alongside `validation.py`.
2. At the end of `_validate_refs(...)` in `validation.py`:

```python
    from pairing_clusters import check_pairing_clusters
    check_pairing_clusters(vr, assignments)
```

No other call site changes. Everything raised is **soft** — no build that passes today
will start failing. Finals-team crews are exempt, matching `validation.py`'s existing
treatment (a nominated Gold-Medal team is a fixed trio by design).

## What it adds to the validation summary

```
Same-day repeated pairs: 39
Same-day pair target: 1
Same-day repeats by day: Day2: 8, Day3: 13, Day4: 18
Referee clusters (trios): 19
Cluster flag threshold: sum of 3 mutual pairings >= 5 of 6, each pair >= 2
Repeated pairings max (cluster check): 2
Repeated identical crews: 0
Cluster check: games considered: 302
```

plus soft items under three new categories: `Same-Day Pairing`, `Referee Cluster`,
`Repeated Crew` (capped at 25 each, with an "…and N more" tail).

## Tuning

Module constants, overridable before the call:

| constant | default | meaning |
|---|---|---|
| `SAME_DAY_PAIR_TARGET` | 1 | max games a pair should share within one day |
| `CLUSTER_FLAG_AT` | 5 | flag a trio when its 3 mutual pairings sum to ≥ this (max 6) |
| `CLUSTER_MIN_PAIR` | 2 | ...and every mutual pair is ≥ this (a real clique, not one hot pair) |
| `CREW_REPEAT_TARGET` | 1 | an identical 3-ref crew should appear at most once |
| `TOP_N_REPORTED` | 25 | per-category cap on soft items |

Set `CLUSTER_FLAG_AT = 6` to report only fully-saturated trios (19 → 19 on this data;
loosening to 5 catches trios with one pair at 1 as the data changes).

## Standalone use

Audits locked-day capture files without running the solver:

```
python3 pairing_clusters.py actuals/day_1.json actuals/day_2.json ...
```

Expects the canonical capture schema
(`{"day": N, "games": [{"slot","field","division","game_total","refs":[3]}]}`).

## Also worth changing in the docs (not code)

`Referee_Assignment_Rules.pdf` and `Scheduler_Rules_Reference.md` currently read:

> **Repeated pairings** — prefer any two referees paired no more than twice; 3+ is flagged.

Suggested replacement:

> **Repeated pairings** — a *target*, not a cap: prefer any two referees paired no more
> than twice across the tournament, and no more than once within a single day. Any pair
> at 3+ is flagged. Because the rule is pairwise, three referees can each sit at two
> mutual pairings and still share six games; the **referee cluster** check reports those
> trios separately. Finals-day crews are nominated fixed trios and are exempt from both.

The current wording is what makes "capped at twice" sound like a guarantee. It is a soft
optimisation target and has run at 3 on earlier datasets.

## Verification

Tested against the four locked ETC26 day files — reproduces the audit numbers exactly
(39 / 19 / 0). Edge cases covered: empty assignment list, incomplete (2-referee) games,
finals-team exemption, and byte-identical output across repeated runs (all keys built
with `tuple(sorted(...))`, all output sorted).
