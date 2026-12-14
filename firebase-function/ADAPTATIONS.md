# Maintaining the Firebase scheduling adaptations

The callable uses the original Python solver. Before deployment, `prepare_engine.py` copies the modules listed in `MODULES` from `../scripts/` into `functions/engine/`. A shared solver change reaches Firebase on the next preparation and deployment. Edit Firebase-specific rules in `functions/`: the preparation step overwrites staged engine files. If a shared module gains an import, check whether the module list or the Python requirements also need updating. [Preparation script](prepare_engine.py) · [Runtime dependencies](functions/requirements.txt)

## Find the rule that changed

The workbook implements several rules inline in `build_all.main`. The table gives the searchable comment or function name in the workbook and the corresponding Firebase function. These local adaptations need a manual review when their workbook counterparts change.

| Rule | Workbook source | Firebase implementation and details to preserve |
|---|---|---|
| Tournament inputs | [load_data.py](../scripts/load_data.py), especially `load_all` and `apply_rank_pool_reduction` | [models.py](functions/models.py) defines the JSON contract. [tournament_inputs.py](functions/tournament_inputs.py) translates IDs, day keys, time strings and badge displays into the native records. Score refresh and rank-pool reduction are optional. |
| Daily low-game badge groups (Scheduler Settings B6) | [load_data.py](../scripts/load_data.py), `parse_settings_tab`, and [referee_solver.py](../scripts/referee_solver.py), `_is_upgrade_group` | [models.py](functions/models.py) accepts `settings.lowGameBadgeGroups` as a JSON array and defines its default. `engine_inputs` passes the list to the solver as `low_game_badge_groups`. If the accepted badge notation or default groups change, also update the API schema, documentation and selection test. |
| Pinned referees | [build_all.py](../scripts/build_all.py), `FORCED APPOINTMENTS` | [appointment_rules.py](functions/appointment_rules.py), `apply_pins`, resolves exact roster IDs and can pin a referee to a game with an empty crew. On a short crew it fills the vacancy before displacing anyone. Completed days use the actual crew. |
| Daily workload | [build_all.py](../scripts/build_all.py), `DAILY BALANCE` | [appointment_rules.py](functions/appointment_rules.py), `balance_daily`, uses the shared eligibility and daily-cap helpers. The local pass also has its own three-game target, receiver threshold and one-game spread target. It protects the crew on pinned games, skips closed days and returns unresolved balance notes as API warnings. |
| Consecutive coach observations | [build_all.py](../scripts/build_all.py), `COACH RUN REPAIR` | [appointment_rules.py](functions/appointment_rules.py), `repair_coach_runs`, tries to break on-site runs longer than five slots while retaining protected observations through half-game splits. Review the local run limit and protected badge prefixes when coaching policy changes. |
| A coach must see a named referee | [halfgame_planner.py](../scripts/halfgame_planner.py), `ensure_coach_sees` | [required_observations.py](functions/required_observations.py) takes requirements from the request and matches exact IDs. It tries a redundant ranking-observation swap, a split across two fields, then a free slot. [allocations.py](functions/allocations.py) removes requirements already met on closed days and checks the final observations for outstanding IDs. Review placement and the final check together. |
| Validation and ranking coverage | [validation.py](../scripts/validation.py), `validate`, and [build_all.py](../scripts/build_all.py), `plan_to_coach_assignments` and `HARD ranking-coverage guarantee` | [appointment_rules.py](functions/appointment_rules.py) converts observations for the shared validator and adds the last-ranking-day coverage check. [allocations.py](functions/allocations.py) also flags games with zero referees, unfulfilled pins, missing mandatory observations and water-carrier shortages. It serializes violations and warnings in the public response. |
| Closed days and actual assignments | [build_all.py](../scripts/build_all.py), `apply_tournament_state`, and [daily_lock.py](../scripts/daily_lock.py), `bind_locked_assignments` | [models.py](functions/models.py), `check_completed_days`, checks that every closed fixture has exactly one actual record. [replanning.py](functions/replanning.py), `load_actuals`, binds those records to the same game and referee objects used by the solver. It calls `referee_solver._history_from_assignments`, supplies locked coach observations and credits the coach with seeing the actual crew. [allocations.py](functions/allocations.py) emits only open games. |
| Water-carrier eligibility and fairness | [water_carriers.py](../scripts/water_carriers.py), `build_water_carriers`, and [zones.py](../scripts/zones.py), `is_green` | The shared picker builds the open-game roster. When historical carries exist, [replanning.py](functions/replanning.py), `balance_carrier_history`, swaps eligible carriers if their total loads differ by at least two. This second pass checks availability, current-slot duties, next-slot refereeing and travel from the previous field. A change to eligibility in the shared picker also needs review here. |

## Extend or change a calculation setting

The public field names, default values, allowed ranges and examples are in the [JSON reference](README.md#json-input-version-1). The following boundaries are where a change to the Python pipeline needs a corresponding adapter review.

| Calculation | Shared implementation | Firebase mapping and regression to check |
|---|---|---|
| Random order, daily caps, experience spreading | `referee_solver.solve`, `_daily_cap`, `_pass_o_experience_spread` | The request carries the per-referee tie value, integer-day cap map and `spread_protect_observed`. The response also checks for cap overruns after manual pins and later moves. |
| Fitness, condition reports and badge points | `load_data.apply_fitness`, `fitness.compute_fitness_bonuses`, `condition.apply_condition_report`, `load_data._convert_foreign_badges` | The caller supplies one current distance per ID and the amount already included in the score. The adapter uses opaque tokens to preserve exact identity across the engine's name matcher. It creates a private CSV inside a temporary directory for the original fitness reader, then removes it. Condition times use chronological slots. Explicit caps and report caps combine by minimum. |
| Ranking eligibility | `load_data.apply_rank_pool_reduction` | Compute scores first. Preserve the difference between an omitted map (skip the pass) and an empty map (use the engine defaults). An existing per-day pool takes precedence over derived membership. |
| Coach attendance, role and purpose | `coaching_solver.coach_available_at`, `coach_remote_at`, `coach_cohort_specs_for_day`, `load_data.apply_coaching_rules` | The adapter builds native time maps, a tournament-wide `(day, time)` release, per-day purpose/cohort lists and ranking-lead days. Rules union ID/initial and minimum-level selectors. The Coaching Rules sheet's `target` column currently has no effect on allocations. |
| Finals, holds and locks | `load_data._day_is_held`, `finals.gold_days`, `finals.allocate_finals`, `referee_solver.solve`, `build_all.apply_tournament_state` | Lock selection precedes finals selection. Explicit holds skip the whole day. Active finals take precedence over a hold inferred from blank teams. Default rounds use `solve` unchanged. For custom rounds, `solve_referees` delegates the normal days, ordered finals crews and leftover games to the original functions, forwarding history and rebuilding absolute slot indices as in `solve`. `protectFinalsCrews` controls the later local pin and balance passes. |
| Planner choices and tuning | `integrate.coaching_aware_refine`, `coverage_moves`, `halfgame_planner`, `coaching_solver.solve_coaching` | Iteration bounds are per call. The direct referee path skips post-solve moves. The full-game adapter retains the selected referee and describes the observation using the JSON response fields. The half-game path also offers the native optional mentee balance pass. |
| Single-carrier days and travel thresholds | `water_carriers.assign_single_carriers`, `zones.normalize_zone_config` | SciPy runs the original assignment optimizer on each selected day. Count single duties toward overall load, and apply historical substitutions only to the two-carrier games. Missing matrix pairs inherit the original fallback. Set normalized timing thresholds explicitly so that JSON zero remains meaningful. |

Engine constants such as the number of referees per crew and the finals rest interval belong to the shared Python rules. The callable exposes inputs and calculation entry points, and each request builds its own data. A change to such a constant should be made in the shared rules when authorized and picked up by the normal preparation step.

The settings tests cover score ordering, caps, time boundaries, role selectors, sparse locks, finals precedence, mixed carrier modes and direct-engine results. The authenticated emulator test also runs a final with a fitness refresh and single-carrier optimization. [Settings tests](tests/test_engine_settings.py) · [Emulator test](tests/emulator_smoke.py)

## Preserve the order of the passes

`compute_allocations` orchestrates the callable. It loads completed days before solving, so a substitution affects workloads, pairings and coaching coverage on later days. With coaching enabled, it refines the referee crews for observation coverage. It then repairs staffing and rest, applies pins and balances daily workload. The final coach plan uses those crews. Water carriers are selected after the referee assignments settle. Moving a pass can invalidate a result computed earlier, even when the rule itself is unchanged. [Firebase orchestration](functions/allocations.py) · [Workbook orchestration](../scripts/build_all.py)

## Example change: the maximum on-site coaching run

If the permitted run changes from five slots to six, follow the value through scheduling, repair and validation:

1. Inspect the new run policy in the [shared planner](../scripts/halfgame_planner.py) and the hard and soft limits in the [shared validator](../scripts/validation.py).
2. Compare the workbook’s `COACH RUN REPAIR` block with Firebase’s `repair_coach_runs`. Check both the trigger for repair and the allowed lengths on either side of the freed slot. Also inspect `_makes_long_run` in the Firebase must-see pass: adding a mandatory observation can extend the run again. [Repair pass](functions/appointment_rules.py) · [Must-see pass](functions/required_observations.py)
3. Exercise an on-site coach at the new limit and one slot beyond it. Include a mandatory observation in the next slot so the test covers both initial planning and the final placement pass. Check both the resulting appointments and the reported violations.

## Verify an update

From `firebase-function/`, refresh the staged engine before running the tests. On macOS or Linux, use `functions/venv/bin/python` for the virtual environment’s interpreter. [Environment setup](README.md#run-and-test-locally)

```powershell
python prepare_engine.py
functions/venv/Scripts/python -m unittest discover -s tests -v
firebase emulators:exec --project demo-auto-tron --only "auth,functions" "python tests/emulator_smoke.py"
```

For pin changes, start with `test_default_and_pins_with_overlapping_ids`. For history changes, use `test_completed_day_uses_replacement_and_observations` and `test_multiple_completed_days_and_end_of_tournament`. For carrier changes, run both `test_unavailable_and_carry_before_refereeing` and `test_carry_history_changes_only_eligible_future_duties`. Add a case for the changed rule when the existing cases do not exercise its boundary. [Regression tests](tests/test_allocations.py)

The emulator exercises a fresh tournament and a day-two replan with a replacement and a new absence. If a rule changes the public fields, defaults or meaning of a reported violation, update the API reference and the relevant example alongside its test. [Emulator test](tests/emulator_smoke.py) · [API reference](README.md) · [Fresh tournament](example.json) · [Day-two request](example-day2.json)
