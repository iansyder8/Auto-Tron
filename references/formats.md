# Input / output formats

## AI Input workbook (`input_<EVENT>.xlsx`) — template `assets/templates/AI_Input_TEMPLATE.xlsx`

**Referee** (header row 2): Total Score | Referee ("BADGE - SURNAME, First";
badge like 1, 2*, 2S*, 3S, 5, NZ4, SA2*) | Badge Level | Upgrade Status
(Yes) | Senior (S) | Day 1..5 (Yes/No) | Rank Day 1..4 (YES = rankable that
day) | Enhanced Coaching | Referee Gold Medal Team (1..N on finals) | No Games
Above | No Games Below | Ineligble For Finals | Base Score | Fitness Bonus |
Upgradable | Open Badge Bonus | Performance Postive | Performance Negative.
Foreign badges convert via **Ref Logic** code rows (SA1-5, NZ1-4 → points → level).

**Ref Unavailable Games**: Referee display | Day (int) | "HH:MM, HH:MM, …".

**Fitness Live**: computed in-sheet from the Cooper import — the pipeline
IGNORES it and recomputes from `fitness_source.csv` (fresh, cache-proof).

**Conflicts of Interest**: Referee (SURNAME, First) | declared text |
Conflicted Team(s) as "DIV/NATION" (comma list; nation normalised: ENG20L→ENG,
DRAGONS/CYM→WAL, IRE→IRL) | Hard/Soft.

**Coach**: Coach | Level | Initials | Panel Chair | Developing | Min With More
Senior Coach | Ranking (Yes = ranking coach) | Remote | Restricted Pitches |
Day N - Focus 1/2 ("Ranking", "L2 Upgrades", "L1 Upgrades", "Coach Coaches") |
Upgrade Voting (Yes/All/levels) | Day N Availability ("Out", "Out until 14:00").

**Scheduler Settings**: Max tournament game-count variation; daily low-game
threshold + badge groups; **Lock completed days** ("1,2"); experience spread;
**Coach half games** (Yes/No, default No = every coach observation is a full
game; Yes allows two half-game observations per coach per slot).

**Game Logic**: division bases (M20 80, W20 70, X20 65 …), RR bonus, finals
scoring. **Games Day N** (header row 4): Game Total | Slot | Field | Division |
Game type (Pool/Semi Final/Bronze Medal/Gold Medal/Test Match…) | Result
Required? | Team 1 | Team 2 | Gold Medal Order | Non-Gold Medal Rank | Game
Base | RR | Hard to Ref | Prestige Game | Can't Make Finals ×2 | Finals.

## Cooper responses CSV (`fitness_source.csv`)
Timestamp, Full Name, <distance in metres — header auto-detected>, Gender, Badge
group. Latest submission per matched ref wins. Aliases in `fitness.NAME_ALIASES`;
non-refs in `KNOWN_NON_REFS`.

## Condition Report (`condition_report.xlsx`) — template in assets/templates
Tabs "Team N": row 7+ = Grade | Referee ("SURNAME, First (team leader)") |
Day1 Status | Day1 Detail | Day2 Status | Day2 Detail | Day3 Status | Day3
Detail | Panel notes. Statuses: Fit / Managing - minor niggle / Restricted -
reduce load / Needs physio / Unavailable - injury|illness / Not attending today.
Effects: Not attending / Unavailable → day OUT; Restricted → "first N slots" or
HH:MM list → slot blocks, else daily cap 2; Managing/Needs physio → warning
only; on ANY status: "leave(s) at/by HH:MM|Hpm", "leaves after the first
slot", "can't do the last slot"/"has a train", "avoid (the) first slot" → slot
blocks.

## Coaching sheet export (`coaching_layout.xlsx`)
"Day N Coach appointments": row 2 cols C.. = slot times; rows 5.. col B = coach
name; cell = pitch number. Same tab is read for coaching actuals.

## Live day sheet ("Appointments" tab)
Row = 4 × slot_idx(1-based) + ref position (1..3); column = field + 1. The
appointment map JSON records exact (row, col, value) per cell — the capture
script reads the live value at each.

## Water Carrier Online sheet
Day-N tab: row 3 first slot; each slot a 6-row block (time/games, 3 crew rows,
2 carrier rows at 7+6k, 8+6k); col = field+1. Referees!B3:B123 = allowed
"# First Last" values (data validation).

## Actuals (`actuals/day_N.json`, `manifest.json`)
See `assets/config/actuals_day_N.example.json`. Refs = live display strings;
coaches = [{coach, purpose, half, source}].

## Build outputs
`<stem>.xlsx` (Summary, Schedule Day N, Assignment Detail, Coaching Day N,
Validation, Issues, Water Carriers …), `<stem>_live_write.gs` (APPOINTMENTS +
COACHING blocks, `HELD_DAYS`, `DRY_RUN`), `<stem>_appointment_map.json`
(referee.day_N.appointments[{row,col,value,slot_idx,field}], coach.day_N.values
grid), `<stem>_coaching_plan.json` (per observation: coach, day, slot, field,
division, teams, purpose, half, refs, rankable_here),
`Water_Carrier_Roster_<EVENT>.xlsx`.
