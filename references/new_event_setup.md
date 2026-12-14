# Setting up Auto TRON for a NEW competition

Everything the director owns is a Google Sheet. The pipeline reads exports.
Work through this once per event; it takes an afternoon the first time.

## 1. Google Sheets to create (copy from the previous event, then repoint)

| Sheet | Owner fills | Pipeline uses it for | Notes |
|---|---|---|---|
| **Tournament_information_<EVENT>** | Director / tournament organiser | Source of referee panel + games per day | Referees tab: names, badge, S/J, upgrade flag, Day N availability, **Comment** (free text — see §4), display id "BADGE - SURNAME, First". Day N games tabs. |
| **AI Input - <EVENT>** | Director + Claude | THE solver input | Copy last event's, run the repoint Apps Script (`assets/apps_script/repoint_TEMPLATE.gs` pattern) to swap IMPORTRANGE ids, then click **Allow access** on each re-pointed cell. Clear ETC-era rows in Conflicts of Interest and Ref Unavailable Games. |
| **Coaching appointments_<EVENT>** | Director | Coaches list (B3:D22 name/level/initials) → AI Input; the "Day N Coach appointments" grids are the coaching write target | Coach rows start at row 5; slot times in row 2 cols C..; cell = pitch number. |
| **Day N appointments_<EVENT>** (one per day) | Template | Referee write target + source of actuals | "Appointments" tab, grid row = 4×slot_idx + refpos (1-3), col = field+1. Its Referees tab is an import — it LAGS after panel renames. |
| **Cooper Test - <EVENT> (Responses)** | Google Form | Fitness bonus | Distance column auto-detected from header ("metres/result/distance"). |
| **<EVENT>_Referee_Condition_Report** | Team leaders | Daily fitness-to-play | One "Team N" tab each; rows 7+: Grade, Referee, then per day Status/Detail pairs (C/D, E/F, G/H), Panel notes col I. Template: `assets/templates/Referee_Condition_Report_TEMPLATE.xlsx`. |
| **Water Carrier Online_<EVENT>** | Template | Carrier write target | Day-N tabs; row 3 = first slot; 6-row blocks; carrier rows 7+6k / 8+6k; col = field+1; carrier cells have LIST validation vs Referees!$B$3:$B$123 ("# First Last"). |
| Apps Script project ("Auto Tron") | Director | Runs the writes | Files: **Appts** (referee+coaching live-write — full replace each build), **WaterCarriers.gs**, spare files. Never keep two copies of the live-write in one project (duplicate `var`s made an old build run). |

## 2. Fill `tournament.json`

Copy `assets/config/tournament.example.json` beside the input as
`tournament.json`. Drive ids are the long token in each sheet URL. The build
prints "Tournament config: … event X, day files [1,2,3]" when it's found.
Without it the code falls back to placeholder ids — you do NOT want that.

## 3. First pull + probe

Export AI Input → `input_<EVENT>.xlsx`, Cooper → `fitness_source.csv`,
Condition Report → `condition_report.xlsx`, Coaching sheet → `coaching_layout.xlsx`.
Run the build once and read the load log:

- panel count matches the Tournament_information Referees tab ("Available on…" cell)
- games per day match; Day with Gold Medal games and blank teams shows HELD (expected until finals teams are nominated)
- Cooper: "matched N refs" + list of unmatched submitters — add `NAME_ALIASES` in
  `fitness.py` for names that share no tokens with the panel spelling
- Condition: every applied effect listed; unmatched names surfaced
- Coach tab: Focus columns name the cohorts that exist ("L2 Upgrades", "Ranking",
  "Coach Coaches"), Upgrade Voting = Yes for voters, Day N Availability = "Out
  until 14:00"/"Out" where relevant
- Scheduler Settings: max variation, low-game badge groups (match the panel's
  actual upgrade grades!), Lock completed days empty, Coach half games = No
  (full games; set Yes only if the director wants split slots)

## 4. Things the sheets say in free text that the solver can't read

Sweep the Referees **Comment** column and Condition Report details each morning:
"only available from 1000 on Day 1", "until 1330 Day 1", "leaves after first
slot", "avoid first slot", "needs to leave at 4pm". Condition-report phrases are
parsed by `condition.py`; Comment-column phrases must be entered as
`Ref Unavailable Games` rows (Referee display | Day | comma list of HH:MM). Do it
in the sheet (persisting), not just locally.

## 5. Live-write calibration

Generate a build, set `DRY_RUN = true` in the `.gs`, run `writeAll()`, read the
log (cells per day), flip to `false`. Coaching calibration needs
`--coaching-layout` pointing at an export of the *live* coaching sheet (coach
row order + slot columns). If the director later switches to a "PUBLIC" copy of
the day files, update `tournament.json` and re-verify headers match the current
schedule field-for-field (copies made before a draw reshuffle carry stale headers).

## 6. Optional: zones

If pitches are split across sites, add `zones.json` (pitch→zone, travel minutes)
so coach travel and water stay-on logic can use it. One compact site: skip.

## 7. Before day 1

- Finals teams: Referee col "Referee Gold Medal Team" (Team 1..N, 3 refs each) —
  leave blank until known; the finals day stays held.
- Pins (`forced_appointments.json`) and must-see (`coach_must_see.json`) as needed.
- Send the director: `.gs` + workbook + coaching PDF; agree the paste order and
  that only ONE copy of the live-write exists in the Apps Script project.
