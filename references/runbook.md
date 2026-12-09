# Tournament runbook (morning / evening / finals)

## Morning (before first game)

1. Pull Condition Report + AI Input + Cooper. Diff against last build.
2. Encode anything new in free text (Comment column → Ref Unavailable Games).
3. Build. Verify (see SKILL.md step 4). Ship `.gs` + workbook (+ PDF if asked).
4. Director pastes over **Appts**, runs `writeAll()`. Days already locked/held are
   skipped by `HELD_DAYS` in the script.
5. If names look wrong on the live sheet afterwards → `gen_fix_verify.py` for that
   day, run `fixDayAppts()`, read the log (see lessons: rename lag).

## During the day

Hand swaps happen in the day sheet dropdowns. Don't rebuild mid-day unless
asked; if you must, remember the live sheet is what will be captured tonight.

## Evening close-out (lock the day)

1. Export the live **Day N appointments** sheet → `dayN_live.xlsx`.
2. `capture_from_live_xlsx.py --day N --live-xlsx dayN_live.xlsx --map <stem>_appointment_map.json --input <input> --actuals-dir <dir>/actuals`
   — reads the CURRENT value at every mapped cell (captures in-day deviations),
   writes `actuals/day_N.json`, updates `manifest.json`. Log says how many
   deviations vs the plan (EYTC26 Day 1: 153 — the day ran on an older grid;
   Day 2: 0).
3. Coaching actuals: if the referee capture said "matches the last plan exactly",
   use `capture_coaching_actuals.py --source plan --plan <stem>_coaching_plan.json`
   (keeps split halves + purposes). Otherwise export the coaching sheet and use
   `--source grid --coaching-xlsx …` (first pitch only per slot — under-records
   splits; acceptable, it only causes re-coverage).
4. Director sets **Scheduler Settings → Lock completed days** = "1" (then "1,2"…).
   The sheet is authoritative; the manifest alone locks nothing. Re-pull.
5. Build. Log must show "Locked (completed) days: [N] — K frozen assignment(s)"
   with K = 3 × games and "Locked coaching actuals: M". Any "Unmatched referee
   names in actuals" = a badge/name drift; the binder falls back to name-only
   matching, but investigate. Verify workbook Day N == actuals cell-for-cell.
6. Ship. `HELD_DAYS` now includes N. Water write for the next day only.

Guards you rely on (all in the code, all added because a locked day once
leaked): forced pins skip locked days; daily balance skips them; coach run
repair skips them; coverage moves / Open-staffing sweep exclude them; the
planner injects locked coaching history as frozen sightings so ranking and
panel coverage count what already happened.

## Finals day

Prereqs: finals teams nominated (Referee "Gold Medal Team" col), earlier days
locked, morning condition pull. Build with `--finals auto`. Read the finals
report block: Team k → its gold match (by Gold Medal Order / Game Total) + one
non-gold; check ≥2-slot breaks and no mixed crews (verification snippet in
SKILL step 4). Semi/medal fixtures may still show teams as TBC — allocation is
by Game Total, so that's fine; offer a COI re-check (no re-solve) once teams
are known. Water: exclude Gold Medal games if the director wants
(`--exclude-game-type "Gold Medal"`). Coaching on finals day = upgrade
assessment + coaching only (no ranking).

## Pushing scripts yourself (Chrome automation)

If the director asks you to run a write: open the Apps Script project,
select the right FILE (Appts vs WaterCarriers — check the editor's first line
before overwriting), set the Monaco model
(`monaco.editor.getEditors()[0].getModel().setValue(<script string>)`), click
into the editor so it saves ("Saved to Drive"), pick the function in the
toolbar dropdown, Run, read the Execution log, then re-export the target sheet
and verify cell-for-cell. Report the log line ("WRITE COMPLETE — N cells").
