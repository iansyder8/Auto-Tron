# Lessons learned (ETC26 → EYTC26) — read when something "isn't pulling through"

**Rename lag (the #1 cause of "X isn't showing").** The panel can rename a
referee mid-event ("OKAFOR, Tunde" → "OKAFORO, Tunde"; "SA2* - FOXCOTE" → "2* -
FOXCOTE"). Three things then break in sequence: (a) the Cooper name no longer
matches the OLD panel name — fix on the side that changed (don't edit the
form to match a stale name); (b) the day file's internal Referees import lags,
so a `writeAll()` bounces those cells to the old string — wait for the import
to refresh (opening the sheet helps), then run `gen_fix_verify.py`'s script;
(c) the water sheet's dropdown list lags the same way — `gen_water_write.py`
refuses to emit unmapped names; re-export and retry rather than force.

**IMPORTRANGE cache lag.** A fresh export of AI Input can be identical to the
last one even after the director edited the *source*. Diff the source sheet
directly (Tournament_information Referees tab) before declaring "no change";
have the director open the AI Input sheet to force refresh.

**Comment-column free text never reaches the solver.** "Only available from
1000 on Day 1" etc. must be encoded as Ref Unavailable Games rows. Sweep the
column every morning; new phrases appear (Newbold ≤13:00 D2, Ufford ≥11:00
D2, Carradine ≥10:00 D1, Marlowe ≤13:30 D1 at EYTC26).

**Condition report: "Fit" rows can carry restrictions in the detail** ("needs
to leave at 16:00"). `condition.py` now parses leave/avoid-first-slot phrases
on any status. Blank status ≠ fit (means no update).

**Data validation on the water sheet.** Values must be exactly "# First Last"
from Referees!$B$3:$B$123. Never ship a payload with nulls. Verify after
writing by re-exporting the sheet.

**Two copies of the live-write in one Apps Script project = the old one runs.**
Duplicate `var`/function names; the project silently executed stale data. Keep
one Appts file, replace it wholesale each build; water goes in its own file.

**Live coaching grid can't show splits** (only matters when half games are
switched on; the default is full games). Cells must stay numeric (the sheet's
countunique/sumproduct formulas break on "3/7"), so only the FIRST pitch of a
half-split is written; the second half lives in the workbook + PDF. Tell the
coaches; the PDF's "(½)" and "Also on pitch" lines are the answer.

**Same-team fixtures count two exposures.** WAL–WAL adds 2 to one team key;
the cap check is increment-aware now. Squad renames (ENG20L, DRAGONS, IRE18)
broke exact-string COI matching → `_nation_of()` normalisation.

**Locked days leaked into late passes.** Forced pins, daily balance, coach run
repair, coverage moves and the Open-staffing sweep all had to be taught to skip
locked days (the sweep actually swapped two locked pairs before the guard).
Always verify workbook locked-day == actuals after a lock build.

**A pin has knock-ons.** Pinning Marlowe/Sandiford/VdB on the 08:30 M20 put Marlowe over
their No-Games-Above cap and Sandiford at 4/day until daily balance ran. Warnings
print loud; the director owns the trade — say what it cost.

**"Director: 0/18" mid-log is normal.** The planner prints coverage before locked
history is injected on some passes; trust the final "COACHING COHORT
COVERAGE" block and the workbook.

**Determinism.** `PYTHONHASHSEED=0`. A no-change rerun is byte-identical —
use md5 of the `.gs` to prove it.

**Uri Dunstable-type rows.** Condition report may list helpers who aren't on the
panel — surfaced as unmatched, harmless.

**Under-staffed finals-day Test Match.** Finals teams take the strong refs; a
big non-medal game may be short — flag it, don't break team rules to fix it.

**"Capped at twice" is a target, not a guarantee.** Repeated pairings: prefer
any two refs together ≤2 across the event and ≤1 within a day; 3+ flagged.
Pairwise rules can't see three refs sharing six games — the cluster check
reports trios. Say this plainly if a director reads the old wording as a cap.

**Restrictions hide in plain sight.** A ref with a No-Above cap, an out day or
a condition cap gets quietly fewer/smaller games; a cohort can drift the same
way. The per-build checkpoint exists so it's read, not discovered on Day 3.
