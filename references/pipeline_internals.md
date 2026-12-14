# Pipeline internals — what runs, in what order, and which knobs exist

`build_all.py` is the only entry point you need. Order of operations:

1. `load_data.load_all(input)` — parses every tab; converts foreign badges;
   applies Cooper fitness (`fitness.py`) and the Condition Report
   (`condition.py`); attaches Ref Unavailable Games and COI; detects HELD days
   (Gold Medal games with blank teams).
2. `apply_tournament_state` — locked days from `Scheduler Settings → Lock
   completed days` ∩ captured `actuals/`; binds actuals to referee/game objects
   (badge-drift tolerant), builds carry-forward history and
   `locked_coach_actuals`; finals days = gold days not locked, when finals teams
   are nominated (`--finals auto|on|off`).
3. `integrate.build` → `referee_solver.solve`: greedy + passes 1–8 (workload
   balance, daily balance, staffing promotions, same-slot improve, guarantee 3
   refs, 4-game-day relief, cohort smoothing 5b, Open staffing 6, big-game
   re-check 7, quality-mix smoothing 8). Hard rules: availability, slot/rest,
   hard COI (nation-normalised), No-Games-Above/Below, team-exposure cap 3
   (increment-aware), daily caps incl. condition overrides. Finals day: `finals.py`
   allocates teams then the leftover games are solved for non-finals refs.
4. Coaching: `coaching_solver` (production/developing coaches) +
   `halfgame_planner.plan_halfgame` (ranking coverage — full games by default;
   half-game splits only when `settings["half_games"]` is on, via Scheduler
   Settings "Coach half games" = Yes or `build_all.py --half-games on`;
   assess/coach purposes, mentoring, run trims ≤5 on-site, upgrade daily
   observer, **pass 3g2 panel full coverage** before the deadline, availability
   filter). Locked coaching actuals injected first as frozen appointments.
5. `coverage_moves.improve_coverage_by_moves` (same-slot ref swaps to close
   ranking gaps) → `restaff_opens` (Open-game quality sweep) — both skip locked days.
6. **FORCED APPOINTMENTS** (`forced_appointments.json`) → **DAILY BALANCE**
   (≤3/day, spread ≤1, never moves pins, skips locked) → mentor-first shift →
   **COACH RUN REPAIR** (frees a middle slot of >5 runs when unique coverage
   is recoverable via half-splits; with half games off only slots with no
   unique coverage are freed) → **MUST-SEE** (`coach_must_see.json`).
7. `validation.validate` + hard ranking-coverage guarantee → workbook export
   (`export.py`), coaching-plan JSON, `live_write.generate_live_write` (map +
   .gs; `HELD_DAYS` = held ∪ locked ∪ future), water carriers
   (`water_carriers.py`: TEAM_SIZE 2, stay-on pass then fallback optimiser,
   respects unavailability & carry-before-ref rule), coach travel if zones.

Knobs worth knowing: `referee_solver.TEAM_EXPOSURE_CAP`, `water_carriers.TEAM_SIZE`,
`halfgame_planner` `_PANEL_DEADLINE_DAY/_T`, `MAX_CONSEC`, `condition.RESTRICTED_DAILY_CAP`,
`fitness.NAME_ALIASES/KNOWN_NON_REFS`, `live_write.load_tournament_config`.

Two audits run on every build (both soft, never block):
- `restrictions_checkpoint.run_checkpoint` (after validation) — restricted
  refs with outcome vs cohort median, cohort table with drift flags
  (COHORT_GPD_FLAG 0.5 games/avail-day, COHORT_GT_FLAG 8 avg game total,
  RESTRICTED_GPD_FLAG 0.75), restricted-vs-unrestricted split per cohort.
  Xlsx beside the workbook. Finals-team refs exempt; locked days counted.
- `pairing_clusters.check_pairing_clusters` (end of `_validate_refs`) —
  SAME_DAY_PAIR_TARGET 1, CLUSTER_FLAG_AT 5 of 6, CLUSTER_MIN_PAIR 2,
  CREW_REPEAT_TARGET 1, TOP_N_REPORTED 25. Standalone:
  `python3 pairing_clusters.py actuals/day_1.json …`. Rationale: at ETC26
  the pair rule held (max 2) yet 39 pairs shared two games in one day and 19
  trios sat at 6-of-6 — structural (only ~12 refs can take an 80-pt Open).

Validation categories you'll see: Hard — Incomplete Matches, Workload
Violations (tournament spread — usually structural with part-day refs),
Referee Limit Violations (No-Above; a pin can cause one intentionally), Coach
Slot Conflicts, Ranking Coverage. Soft — Under-Staffed Games, Repeated Pairings,
Division Spread, soft COI, Coach Consecutive Run (5 tolerated), Same-Day
Pairing, Referee Cluster, Repeated Crew.

Verification snippet (run from the output dir):
```python
import json, openpyxl, re, unicodedata
from collections import defaultdict, Counter
fold=lambda s: re.sub(r'\s+',' ',re.sub(r'[^a-z0-9]+',' ',''.join(c for c in unicodedata.normalize('NFKD',str(s)) if not unicodedata.combining(c)).lower())).strip()
canon=lambda d: re.sub(r'^[^-]*-\s*','',str(d)).strip()
rows=[r for r in list(openpyxl.load_workbook('Match_Referee_Assignments_With_Coaching_Plan.xlsx',data_only=True,read_only=True)['Assignment Detail'].iter_rows(values_only=True))[1:] if r[0] is not None]
for day in LOCKED_DAYS:
    act=defaultdict(set); built=defaultdict(set)
    for g in json.load(open(f'actuals/day_{day}.json'))['games']:
        for r in g['refs']: act[(str(g['slot'])[:5],g['field'])].add(fold(canon(r)))
    for r in rows:
        if int(r[0])==day: built[(str(r[1])[:5],int(r[2]))].add(fold(canon(r[7])))
    print(day, all(act[k]==built[k] for k in set(act)|set(built)))
per=Counter((int(r[0]),canon(r[7])) for r in rows)  # then check max 3 per (day,ref)
```

## Bundled: coaching_pack/
The `touch-ref-coaching-pack` skill (build_pack.py, remarkable_pure.py,
assets: breakpoint_sheet.pdf, competency_sheets.pdf, logo, pitch png; two
worked games.json examples; its full manual as COACHING_PACK.md). Feed it
from the plan via `scripts/plan_to_games_json.py`.
