# Auto TRON — touch tournament referee appointments + coaching

Auto TRON builds referee crews, coach observation plans and water-carrier
rosters for a multi-day touch rugby tournament, then writes them back into the
tournament's Google Sheets through Apps Script that you paste and run.

It was built and run live at two European touch tournaments in 2026. This copy
is cleaned for sharing: **every referee, coach and team name in it is
invented**, and all Google Drive/Sheet ids are placeholders. Nothing in the
repo identifies a real person.

## What it does

- **Referee appointments.** A deterministic solver crews every game with three
  referees. It balances game load (at most 3 games a day, busiest and quietest
  within 1), protects big games, spreads crew pairings, honours conflicts of
  interest, availability windows, fitness/condition reports and manual pins.
- **Coaching plan.** It allocates coaches to games so every upgrade candidate is
  seen by every voting coach before the panel deadline, ranking coaches see
  every rankable referee, and developing coaches get mentored.
  Coaches are allocated to full games by default; half-game allocation (two
  half games on two pitches in one slot) is opt-in via the "Coach half games"
  Scheduler Setting or `build_all.py --half-games on`.
- **Water carriers.** Two per game, never in the slot before they referee.
- **Day locking.** At the end of each day it captures what actually happened
  from the live sheets, freezes that day and re-plans the rest around it.
- **Finals day.** Nominated finals referee teams take the gold medal games.
- **Outputs.** A results workbook, a paste-and-run Apps Script (`writeAll()`)
  for the live day sheets, coaching PDFs, and per-coach device packs
  (breakpoint sheets and CAS sheets sized for a reMarkable or an iPad).

## Quick start (try it on the sample event)

Needs Python 3.10+.

```bash
pip install -r requirements.txt
python3 examples/make_sample_event.py          # writes examples/sample_event/
cd scripts
PYTHONHASHSEED=0 python3 build_all.py --input ../examples/sample_event/input_SAMPLE.xlsx
```

The sample is a synthetic 3-day event with 54 referees, 5 coaches and 126
games. A build takes a couple of seconds and writes its outputs beside the
input:

| File | What it is |
|---|---|
| `Match_Referee_Assignments_With_Coaching_Plan.xlsx` | Crews, coaching plan, checks |
| `..._live_write.gs` | Apps Script that writes crews + coaches into the live day sheets |
| `..._appointment_map.json`, `..._coaching_plan.json` | Machine-readable plan |
| `Water_Carrier_Roster_<EVENT>.xlsx` | Water carriers |
| `Restrictions_Cohort_Checkpoint_<EVENT>.xlsx` | Every restriction the solver honoured, per cohort |
| `Ranking_Coverage_Check.xlsx`, `Understaffed_Games.xlsx` | Coverage and staffing checks |

`PYTHONHASHSEED=0` matters: with it the build is byte-for-byte repeatable, so a
rerun with no input changes proves nothing changed.

Coaching outputs from the sample:

```bash
cd examples/sample_event
python3 ../../scripts/make_coaching_pdf.py 1 "Day 1" "Build 1" coaching_day1.pdf --input input_SAMPLE.xlsx
python3 ../../scripts/plan_to_games_json.py --coach Avery --day 1 --out games.json
python3 ../../coaching_pack/scripts/build_pack.py --data games.json --tournament "SAMPLE '26" \
    --day "Day 1" --coach Avery --assets-dir ../../coaching_pack/assets --out Avery_Day1_pack.pdf
```

## Running it for your own event

1. **Set up the Google Sheets.** Follow `references/new_event_setup.md`. The
   starting templates are in `assets/templates/` (AI Input workbook, Referee
   Condition Report, Cooper run responses) and `assets/apps_script/`.
2. **Fill `tournament.json`** from `assets/config/tournament.example.json` with
   your sheet ids and keep it beside your exported input.
3. **Each build:** export the AI Input sheet as xlsx (plus Cooper responses as
   `fitness_source.csv` and the Condition Report as `condition_report.xlsx`
   beside it), then:

   ```bash
   cd scripts
   PYTHONHASHSEED=0 python3 build_all.py --input <dir>/input_<EVENT>.xlsx \
       --coaching-layout <dir>/coaching_layout.xlsx
   ```

4. **Verify, then ship.** Check the workbook (not just the log), then paste the
   generated `.gs` into your Apps Script project and run `writeAll()`. Start
   with `DRY_RUN = true`.

The daily loop, lock and finals procedures are in `references/runbook.md`.
`references/lessons.md` covers what goes wrong on the day (sheet renames,
IMPORTRANGE lag, free-text availability that has to be encoded).

Optional sidecar config, all beside the input: `forced_appointments.json`
(pin a crew to a game), `coach_must_see.json` (make a coach see named refs),
`zones.json`, and `actuals/` (locked days). Examples are in `assets/config/`.

## Using it with Claude

The repo doubles as a Claude skill. `SKILL.md` is the operating manual Claude
follows: it covers the daily pull, diff, build, verify and ship loop, and the
standing rules. To use it, add this folder as a skill in Claude (or zip it and
upload it under Settings > Capabilities > Skills), then ask in plain language,
for example "rerun the pipeline with today's changes" or "lock Day 1".
The coaching-pack builder has its own manual in `coaching_pack/COACHING_PACK.md`.

## Repository layout

```
SKILL.md                 operating manual (also the Claude skill entry point)
scripts/                 the pipeline (build_all.py is the entry point)
coaching_pack/           per-coach device PDF packs (breakpoint + CAS sheets)
references/              setup guide, runbook, input formats, internals, lessons
assets/templates/        blank AI Input / Condition Report / Cooper templates
assets/apps_script/      Apps Script templates (repoint, allow access, writes)
assets/config/           example sidecar config files
examples/                synthetic sample event generator
```

## Notes

- Comments in the code record why each rule exists, dated, as decided by the
  referee director at the original events. Coach names in them (Avery, Blake,
  Casey…) are placeholders.
- The badge points, game weights and division list in the AI Input template
  reflect European touch competitions; change them in the `Ref Logic` and
  `Game Logic` tabs.
- `coaching_pack/assets/` holds the blank breakpoint and CAS competency forms
  and a referee logo used on pack covers. Swap them for your own federation's
  versions if they differ.
