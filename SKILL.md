---
name: touch-ref-auto-tron
description: Run the "Auto TRON" touch rugby tournament referee-appointment + coaching pipeline (solver, sheet layouts, Apps Script templates live only here). Use whenever the director — often terse shorthand naming refs, days, pitches, times, without saying "touch" or "tournament" — asks about referee appointments/crews, "no ref more than N games", pinning refs to a pitch/slot/day, coach allocations or coaching PDFs, water carriers, locking a completed day, finals day, Cooper fitness or the Condition Report, the AI Input file, "rerun the pipeline", the Appts .gs / writeAll script, a Day N appointments sheet showing an old/wrong ref name after a write, or setting up the sheet stack for a new event (EYTC/ETC/EJTC, Euros, nationals). Builds crews, coach observations, water carriers, locks days from live actuals, emits live-write .gs, workbook, water write, fix/verify scripts, per-coach PDFs. NOT for generic Sheets help (protecting rows, IMPORTRANGE errors), club rotas, volunteer rosters, fixture generators or dashboards.
---

# Auto TRON — touch tournament referee + coaching pipeline

This skill is the operating manual and the code for running a touch rugby
tournament's referee appointments end to end: setup for a new event, the
daily build/verify/ship loop, and the standing rules learned across the
ETC26 and EYTC26 events. Everything the referee director does through
Google Sheets stays in Google Sheets; this pipeline reads exports of those
sheets, solves deterministically, and writes back via Apps Script files the
director paste-runs (or that you push for them via Chrome automation).

Read this file fully once. Then jump by task:

| You are being asked to… | Go to |
|---|---|
| Set up a NEW competition (sheets, config, first build) | `references/new_event_setup.md` |
| Rerun / rebuild after changes ("some changes, please rerun") | **Daily loop** below + `references/runbook.md` |
| Lock a completed day, or build the finals day | `references/runbook.md` §Evening close-out / §Finals day |
| Coaching PDF, rankings schedule, water carriers, fix a day sheet | **Deliverables** below |
| Per-coach DEVICE pack (breakpoint sheets, CAS sheets, rankings page for reMarkable/iPad) | **Deliverables** → coaching pack, then `coaching_pack/COACHING_PACK.md` |
| Something looks wrong on the live sheet | `references/lessons.md` (start with "Rename lag") |
| Input file layouts (AI Input, Cooper, Condition, Coaching grid, Water sheet) | `references/formats.md` |
| What each solver pass / config file does | `references/pipeline_internals.md` |

## The moving parts (know these cold)

**Inputs (all Google Sheets, exported as xlsx/csv each build — never edited by hand in the export):**

- **AI Input** workbook — the single input to the solver. Formula-linked to the
  director's `Tournament_information_<EVENT>` sheet (referee panel, games per
  day) and Coaching sheet (coaches). Tabs: Referee, Ref Unavailable Games,
  Fitness Live, Conflicts of Interest, Coach, Scheduler Settings, Ref Logic,
  Game Logic, Games Day 1..5. Template: `assets/templates/AI_Input_TEMPLATE.xlsx`.
- **Cooper Run responses** (Google Form → sheet) → saved beside the input as
  `fitness_source.csv`. Fitness bonus is min-max 1–6 over matched refs.
- **Referee Condition Report** (team-leader statuses per ref per day) → saved as
  `condition_report.xlsx`. Statuses drive OUT / caps / slot blocks; free-text
  time phrases ("leave at 16:00", "avoid first slot") are parsed on any status.
- **Coaching appointments** sheet export → `coaching_layout.xlsx` (only for cell
  calibration of the coach grid; also the source of coaching *actuals* on lock).
- Live **Day N appointments** sheets (one per day; grid row = 4×slot+refpos,
  col = field+1) — the write targets, and the source of referee *actuals*.
- **Water Carrier Online** sheet — write target for carriers; its Referees tab
  is a dropdown allow-list every value must match.

**Sidecar config (persist across builds, kept beside the input or at the skill root):**
`tournament.json` (event name + Drive ids), `forced_appointments.json` (pins),
`coach_must_see.json`, `actuals/` (locked days), `zones.json` (optional).
Templates in `assets/config/`.

**Outputs per build:** `Match_Referee_Assignments_With_Coaching_Plan.xlsx`
(+ `_live_write.gs`, `_appointment_map.json`, `_coaching_plan.json`),
`Water_Carrier_Roster_<EVENT>.xlsx`, and on request a water-write `.gs`,
fix/verify `.gs`, coaching PDF.

## The build command

```
cd <skill>/scripts
PYTHONHASHSEED=0 python3 build_all.py --input <dir>/input_<EVENT>.xlsx \
    --coaching-layout <dir>/coaching_layout.xlsx [--finals auto|on|off] [--lock-days 1,2] \
    [--half-games on|off]
```

**Coaches get full games by default.** Each coach observation is one whole
game, one game per coach per slot. Half-game allocation (a coach splitting a
slot into two half-game observations on two pitches, "3/7" on the live grid)
is a secondary option, off unless the director opts in: set **Scheduler
Settings → Coach half games = Yes**, or pass `--half-games on` for one run
(`--half-games off` forces full games). The build prints which mode it used
("Coach allocation: FULL games …"). With full games, the planner leans on
free slots and retargets instead of splits, so a ranking coach can miss a
ref the split model would have reached: check the ranking coverage lines and
use `coach_must_see.json` or switch half games on if the director prefers.

`PYTHONHASHSEED=0` matters: the build is deterministic only with it, and a
"no changes" rerun should be byte-identical to the previous one — that is how
you prove to the director that nothing changed (it happened twice in EYTC26).
`fitness_source.csv`, `condition_report.xlsx`, `tournament.json` are found
beside the input automatically. Python needs `openpyxl`, `numpy`, `reportlab`.

## Daily loop (every "please rerun")

1. **Pull fresh** — export AI Input (xlsx), Cooper responses (csv), Condition
   Report (xlsx) from Drive. Decode into the working dir; **never re-save the
   input xlsx with openpyxl** (formulas/values must stay as exported).
2. **Diff before building** — load old vs new with `load_data.load_all` and
   diff settings (esp. `lock_days`), panel, ref fields (scores, caps, upgrade
   flags, gold_medal_team), games, condition records, Cooper rows. Tell the
   director what changed in plain terms *before* results. If nothing changed,
   say so and check one level upstream (the Tournament_information sheet) —
   IMPORTRANGE caches lag; opening the AI Input sheet in a browser forces refresh.
3. **Encode anything the solver can't read** — Comment-column phrases like
   "only available until 1300 Day 2" live in free text: add rows to
   `Ref Unavailable Games` (Referee display | Day | "HH:MM, HH:MM…") in the AI
   Input sheet (via Chrome) so they persist, then re-pull. Condition-report
   time phrases are parsed automatically; check the `[condition]` log lines.
4. **Build**, then **verify from the workbook, not the log**: locked days ==
   actuals; per-day max 3 & spread ≤1; every OUT/blocked ref honoured; pins
   intact; exposures over cap; ranking coverage N/N; panel coverage COMPLETE;
   hard violations = only the known/intentional ones (list them by name).
   Then read the two audit blocks the build prints every time and relay
   anything flagged: **RESTRICTIONS & COHORT CHECKPOINT** (every ref under a
   cap / out day / blocked slot / condition cap, with games-per-available-day
   and avg game total vs their cohort, BREACHes, and per-cohort drift flags —
   also written to `Restrictions_Cohort_Checkpoint_<EVENT>.xlsx`) and the
   **cluster check** lines in the validation summary (same-day repeated pairs,
   referee trios sharing ≥5 of 6 mutual pairings, identical crews — soft, the
   pairwise "no pair 3+" rule alone can't see these).
5. **Ship**: main `.gs` (director pastes over the "Appts" file, runs
   `writeAll()`; `HELD_DAYS` already excludes locked/held days), workbook,
   water `.gs` if asked (goes in the SEPARATE WaterCarriers file — never over
   Appts), PDFs. State the paste order. Then update the project status note.

## Standing rules (from EYTC26 — apply unless the director says otherwise)

- No referee more than **3 games per day**; each day's busiest and quietest
  available refs within **1 game** (tournament-wide spread of 1 is impossible
  with part-day refs — say so if asked).
- Every L2 upgrade candidate (2\*/2S\*/SA2\*) seen by **every voting coach**
  before the panel deadline (Day 3 13:00 at EYTC26) — pass 3g2 (free slots and
  retargets; half-splits only when half games are on).
- Coaches are allocated to **full games** (one per slot) unless "Coach half
  games" = Yes (director's request, Dec 2026).
- Ranking coach sees every rankable ref (`coach_must_see.json` for the ones
  the planner can't reach; Day-2 quirk: not a formal rank day).
- Water carriers: **2 per game**, never carrying the slot before they ref,
  stay-on-pitch preferred, none on **Gold Medal** games (finals-day request).
- Locked days are history: **never** re-solved, re-balanced, re-swapped or
  re-planned — the actuals are truth even when they differ from the plan.
- Finals day: nominated finals teams (Referee col "Gold Medal Team", 3 refs
  each) take gold matches by Game Total in team order, then one non-gold each,
  ≥2-slot break; everyone else solved normally, ≤3/day still applies. The day
  stays "HELD" in the loader until teams are known — the finals path solves it
  anyway; no override needed.

## Deliverables and their scripts

- **Coaching PDF** (one coach per page, level after name, "Also on pitch",
  slots-off rows): `scripts/make_coaching_pdf.py DAY "Day 2 — Sat 15 Aug" "Build 31 note" out.pdf --input <input.xlsx>`
  run from the build output folder.
- **Water write**: export the live water sheet FRESH, then
  `scripts/gen_water_write.py --roster Water_Carrier_Roster_<EVENT>.xlsx --live-export water_target.xlsx --day 3 --out water_write.gs [--exclude-game-type "Gold Medal" --input …]`.
  It refuses to emit if any name isn't in the sheet's dropdown list.
- **Fix/verify a day sheet**: `scripts/gen_fix_verify.py --day 2 --map <stem>_appointment_map.json --out fix_day2.gs`.
- **Lock a day**: `scripts/capture_from_live_xlsx.py --day N --live-xlsx <export> --map <map.json> --input <input> --actuals-dir <dir>/actuals` then
  `scripts/capture_coaching_actuals.py --day N --actuals-dir … --source plan|grid …`, set "Lock completed days" in Scheduler Settings, re-pull, rebuild.
- **Coaching pack (per coach, per day, sized for their device)** — the
  `touch-ref-coaching-pack` skill is bundled under `coaching_pack/`. From the
  build outputs: `scripts/plan_to_games_json.py --coach Avery --day 2 --out games.json`
  then `coaching_pack/scripts/build_pack.py --data games.json --tournament "<EVENT>" --day "Day 2" --coach Avery --device ipad-pro-11-m4 --assets-dir coaching_pack/assets --out Avery_Day2_pack.pdf`
  (needs `pymupdf`). Read `coaching_pack/COACHING_PACK.md` for devices, the
  fixed layout decisions and the mandatory verify step (links resolve, every
  ref name present, render a page). Half-splits (only when half games are on) become "HH:MM H1/H2" entries.
- **Diff inputs** (what changed, before building): `scripts/diff_inputs.py OLD.xlsx NEW.xlsx [--condition OLD NEW] [--cooper OLD NEW]`.
- **Rankings schedule / compact grid PDFs**: same data (`_coaching_plan.json`,
  workbook); adapt `make_coaching_pdf.py`.

## Working style that the director expects

Pull → diff → build → verify → ship, every time, with the "what changed"
summary first and the verification list second. When a name "isn't pulling
through" or a score "isn't in", assume a rename or a cache lag before
assuming a bug — check `references/lessons.md`. Keep a running status note
per build in the shared project (what changed, what was verified, what is
intentional). Never ship a write script with null values, and never write to a
day that has been locked or is being played.
