"""
live_write.py — Generate appointment_map.json and live_write.gs Apps Script.

Public API:
    generate_live_write(data, ref_assignments, coach_assignments, output_stem,
                        coaching_layout_path=None)

Writes:
    {output_stem}_appointment_map.json
    {output_stem}_live_write.gs
"""
import json
import os
from collections import defaultdict
from datetime import time as dtime


# Drive IDs for the live day files and the coaching file.
#
# These are TOURNAMENT-SPECIFIC. They are read from ``tournament.json`` (kept
# next to the input workbook, or at the skill root) so the same code serves any
# event — see assets/config/tournament.json in the skill for the template:
#   {"event": "EVENT26",
#    "day_file_ids": {"1": "<sheet id>", "2": "...", "3": "..."},
#    "coaching_file_id": "<sheet id>",
#    "water_file_id": "<sheet id>"}
# The values below are placeholders, used only when no tournament.json is
# found (so a bare checkout still runs). Live writes need real ids.
DAY_FILE_IDS = {
    1: "<DAY1_SHEET_ID>",
    2: "<DAY2_SHEET_ID>",
    3: "<DAY3_SHEET_ID>",
}
COACHING_FILE_ID = "<COACHING_SHEET_ID>"
EVENT_NAME = "EVENT"


def load_tournament_config(input_path=None):
    """Find tournament.json (beside the input, then the skill root two levels
    up from scripts/) and apply its Drive IDs + event name globally. Returns the
    dict (possibly empty). Safe to call repeatedly."""
    global DAY_FILE_IDS, COACHING_FILE_ID, EVENT_NAME
    import json as _json
    cands = []
    if input_path:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(input_path)),
                                  "tournament.json"))
    here = os.path.dirname(os.path.abspath(__file__))
    cands.append(os.path.join(here, "..", "tournament.json"))
    cands.append(os.path.join(here, "tournament.json"))
    for c in cands:
        if os.path.exists(c):
            try:
                cfg = _json.load(open(c))
            except ValueError as e:
                print(f"  ! tournament.json unreadable ({c}): {e}")
                continue
            ids = cfg.get("day_file_ids") or {}
            if ids:
                DAY_FILE_IDS = {int(k): v for k, v in ids.items() if v}
            if cfg.get("coaching_file_id"):
                COACHING_FILE_ID = cfg["coaching_file_id"]
            if cfg.get("event"):
                EVENT_NAME = cfg["event"]
            print(f"Tournament config: {c} — event {EVENT_NAME}, day files "
                  f"{sorted(DAY_FILE_IDS)}")
            return cfg
    return {}


TAB_NAME = "Appointments"

# Verified calibration:
#   row    = 4 * slot_idx + (ref_position 1-3)   [slot_idx is 1-based in formula]
#   column = field_number + 1  (field 1 -> col B = index 1)
#
# Example: slot=1, field=1 -> rows 5,6,7 / col B


def _slot_order_for_day(day_assignments):
    """Return ordered list of (slot_val, slot_idx) pairs."""
    seen_slots = []
    for a in day_assignments:
        sv = a["game"]["slot"]
        if sv not in [s for s, _ in seen_slots]:
            seen_slots.append((sv, a["slot_idx"]))
    return sorted(seen_slots, key=lambda x: x[1])


def _build_ref_map(day_assignments):
    """
    Returns {slot_idx: {field: [ref_display_1, ref_display_2, ref_display_3]}}
    """
    result = defaultdict(lambda: defaultdict(list))
    for a in day_assignments:
        si = a["slot_idx"]
        f = a["game"].get("field")
        if f is not None:
            result[si][f].append(a["ref"]["display"])
    return result


def _row_col(slot_idx_1based, field, ref_pos_1based):
    """
    Returns (row, col) in 1-based spreadsheet coordinates.
    slot_idx_1based: 1-based slot index (first slot = 1)
    field: field number (1-based)
    ref_pos_1based: which ref (1, 2, or 3)

    Verified formula:
      row = 4 * slot_idx_1based + ref_pos_1based
      col = field + 1
    """
    row = 4 * slot_idx_1based + ref_pos_1based
    col = field + 1
    return row, col


# ─── coaching layout reader ───────────────────────────────────────────────────

# Known coach-name typos in the live Coaching appointments sheet → the corrected
# pipeline name. Keyed by casefolded layout name.
_LAYOUT_NAME_ALIASES = {"juless": "Jules"}


def _read_coaching_layout(coaching_layout_path, appointable_days):
    """
    Read the Coaching appointments xlsx to extract:
      - coach_row: {coach_name -> sheet row number (1-based)}
      - day_slot_col: {day -> {datetime.time -> column number (1-based)}}

    Returns (coach_row, day_slot_col).
    """
    import openpyxl
    wb = openpyxl.load_workbook(coaching_layout_path, data_only=True)

    coach_row = {}
    day_slot_col = {}

    for day in appointable_days:
        sheet_name = f"Day {day} Coach appointments"
        if sheet_name not in wb.sheetnames:
            print(f"  Warning: coaching layout missing sheet '{sheet_name}'")
            continue

        ws = wb[sheet_name]

        # Row 2: slot times in columns 3+
        slot_cols = {}
        for cell in ws[2]:
            if isinstance(cell.value, dtime):
                slot_cols[cell.value] = cell.column
        day_slot_col[day] = slot_cols

        # Rows 5+: coach names in column B
        if not coach_row:  # same for all days, read once
            for rownum in range(5, 25):
                cell_b = ws.cell(row=rownum, column=2)
                name = cell_b.value
                if name and str(name).strip():
                    nm = str(name).strip()
                    # The Coaching appointments sheet's Coaches tab still misspells
                    # Jules as "Juless" (B10) — the pipeline uses the corrected
                    # "Jules", so without this alias every Jules observation is
                    # skipped as "unknown coach". Map the layout typo → plan name so
                    # their cells land in the right row (fix the sheet to retire this).
                    nm = _LAYOUT_NAME_ALIASES.get(nm.casefold(), nm)
                    coach_row[nm] = rownum

    print(f"  Coaching layout: {len(coach_row)} coaches, "
          f"{len(day_slot_col)} days")
    return coach_row, day_slot_col


def _build_coaching_grids(coach_assignments, coach_row, day_slot_col,
                          appointable_days, day_slot_position):
    """
    For each appointable day build a 2D grid (list of lists) ready for setValues().

    Grid layout:
      rows: coaches in sheet row order (startRow=5)
      cols: slot columns of the coaching layout, matched to the draw's slots by
            POSITION (1st slot → 1st column, …) not by clock time — the draw's
            times change between tournaments/updates but the slot ORDER is stable,
            so position mapping keeps every appointment aligned.

    Each cell = field number, or "3/7" when a coach does two half-game
    observations in one slot (two pitches).

    Returns {day: {"sheet", "startRow", "startCol", "values"}}
    """
    START_ROW = 5
    NUM_ROWS  = 14   # rows 5-18 covers all coach slots + a few empties

    grids = {}

    for day in appointable_days:
        slot_col_map = day_slot_col.get(day, {})
        if not slot_col_map:
            continue

        # Layout columns in time order → position 1..N
        layout_cols = [col for _t, col in sorted(slot_col_map.items())]
        start_col = layout_cols[0]

        # Draw slot time → 1-based position for this day
        slot_pos = day_slot_position.get(day, {})

        # The coaching LAYOUT template may enumerate fewer slot columns than the
        # current draw actually has (e.g. an evening 13th slot added to the live
        # sheets after the template was captured). Slot columns are CONSECUTIVE
        # from start_col, so map position → start_col+(pos-1) directly and size the
        # grid to the draw's real slot count — otherwise the final slot (e.g.
        # 19:30) is silently dropped and shows as "no coaches" on the live sheet.
        max_pos = max(slot_pos.values()) if slot_pos else len(layout_cols)
        num_cols = max(layout_cols[-1] - start_col + 1, max_pos)

        grid = [[""] * num_cols for _ in range(NUM_ROWS)]
        cell_fields = {}   # (grid_row, grid_col) -> [fields] to allow half-game pairs

        day_coaching = [a for a in coach_assignments if a["day"] == day]
        skipped = 0
        dropped_no_row = {}    # coach name -> count (has obs but NO layout row → silently lost)
        dropped_no_slot = {}   # coach name -> count (obs slot not in the layout's columns)
        for a in day_coaching:
            cname = a["coach"]["name"]
            slot_time = a["game"]["slot"]
            field = a["game"].get("field")
            row_num = coach_row.get(cname)
            pos = slot_pos.get(slot_time)          # 1-based position in the day
            if row_num is None or pos is None:
                skipped += 1
                if row_num is None:
                    dropped_no_row[cname] = dropped_no_row.get(cname, 0) + 1
                else:
                    dropped_no_slot[cname] = dropped_no_slot.get(cname, 0) + 1
                continue
            if field is None:
                continue
            col_num = start_col + (pos - 1)         # consecutive columns from start_col
            grid_row = row_num - START_ROW
            grid_col = col_num - start_col
            if 0 <= grid_row < NUM_ROWS and 0 <= grid_col < num_cols:
                cell_fields.setdefault((grid_row, grid_col), [])
                if int(field) not in cell_fields[(grid_row, grid_col)]:
                    cell_fields[(grid_row, grid_col)].append(int(field))

        for (gr, gc), fields in cell_fields.items():
            # For a split slot (two half-game rankings) only the FIRST half is
            # written to the coaching sheet, per the coaching-sheet convention.
            grid[gr][gc] = fields[0]

        if skipped:
            print(f"  Day {day}: {skipped} coaching assignments had unknown coach/slot")
        # Name the coaches being lost so a name mismatch (e.g. a Coaches-tab typo
        # like the 'Juless' one) is LOUD, never silent. A coach with observations
        # but NO layout row is a real drop — the write must not lose them quietly.
        if dropped_no_row:
            for cn, k in sorted(dropped_no_row.items()):
                print(f"    !! Day {day}: coach '{cn}' has {k} observation(s) but NO "
                      f"row in the coaching layout — CHECK the Coaches-tab spelling. "
                      f"Layout names: {sorted(coach_row)}")
        if dropped_no_slot:
            for cn, k in sorted(dropped_no_slot.items()):
                print(f"    ~ Day {day}: coach '{cn}' had {k} observation(s) in a slot "
                      f"not present in the layout columns (likely a late-added slot).")

        grids[day] = {
            "sheet":    f"Day {day} Coach appointments",
            "startRow": START_ROW,
            "startCol": start_col,
            "values":   grid,
        }

    return grids


# ─── appointment map ─────────────────────────────────────────────────────────

def build_appointment_map(data, ref_assignments, coach_assignments,
                          coaching_layout_path=None):
    """
    Returns dict:
    {
      "referee": {
        "day_1": { "file_id": ..., "tab": ..., "appointments": [{row, col, value}, ...] },
        ...
      },
      "coach": {
        "day_1": { "file_id": ..., "sheet": ..., "startRow": ..., "startCol": ..., "values": [[...]] },
        ...
      }
    }
    """
    held_days = set(data.get("held_days", []))
    locked_days = set(data.get("locked_days", []))
    finals_days = set(data.get("finals_days", []))

    # Referee appointments to WRITE to the live sheets: skip LOCKED days (already
    # published — that's where we read their actuals from), and INCLUDE finals
    # days even though the finals day is otherwise "held".
    ref_write_days = [d for d in range(1, 6)
                      if d not in locked_days
                      and (d not in held_days or d in finals_days)]
    # Coaching (incl. finals-day upgrade assessment + coaching) is written for the
    # same days as referee appointments: not locked, and (appointable or finals).
    coach_write_days = list(ref_write_days)
    appointable_days = coach_write_days   # used by the coaching layout reader below

    amap = {"referee": {}, "coach": {}}

    # ── referee ──
    for day in ref_write_days:
        day_file_id = DAY_FILE_IDS.get(day)
        if day_file_id is None:
            continue

        day_assignments = [a for a in ref_assignments if a["day"] == day]
        if not day_assignments:
            continue

        slot_idxs = sorted({a["slot_idx"] for a in day_assignments})
        slot_idx_to_1based = {si: (i + 1) for i, si in enumerate(slot_idxs)}

        ref_map = _build_ref_map(day_assignments)
        appointments = []

        for si in slot_idxs:
            si_1based = slot_idx_to_1based[si]
            for field, refs in sorted(ref_map[si].items()):
                for pos_0, ref_display in enumerate(refs[:3]):
                    row, col = _row_col(si_1based, field, pos_0 + 1)
                    appointments.append({
                        "row": row,
                        "col": col,
                        "value": ref_display,
                        "slot_idx": si,
                        "field": field,
                    })

        amap["referee"][f"day_{day}"] = {
            "file_id": day_file_id,
            "tab": TAB_NAME,
            "appointments": appointments,
        }

    # ── coach ──
    if coaching_layout_path:
        try:
            coach_row, day_slot_col = _read_coaching_layout(
                coaching_layout_path, appointable_days
            )
            # Map each day's slot times to a 1-based position (from all games),
            # so coaching cells align to the layout by slot order, not clock time.
            day_slot_position = {}
            for day in appointable_days:
                times = sorted({g["slot"] for g in data["games"].get(day, [])
                                if g.get("slot") is not None})
                day_slot_position[day] = {t: i + 1 for i, t in enumerate(times)}
            coaching_grids = _build_coaching_grids(
                coach_assignments, coach_row, day_slot_col, appointable_days,
                day_slot_position
            )
            for day, grid_info in coaching_grids.items():
                amap["coach"][f"day_{day}"] = {
                    "file_id": COACHING_FILE_ID,
                    **grid_info,
                }
        except Exception as e:
            print(f"  Warning: could not build coaching grids: {e}")
            # Fall back to placeholder
            for day in appointable_days:
                day_coach = [a for a in coach_assignments if a["day"] == day]
                if day_coach:
                    amap["coach"][f"day_{day}"] = {
                        "file_id": "ERROR",
                        "note": str(e),
                        "count": len(day_coach),
                    }
    else:
        # Placeholder if no coaching layout provided
        for day in appointable_days:
            day_coach = [a for a in coach_assignments if a["day"] == day]
            if day_coach:
                amap["coach"][f"day_{day}"] = {
                    "file_id": "NOT_YET_CALIBRATED",
                    "tab": "TBD",
                    "note": "Pass --coaching-layout to calibrate",
                    "count": len(day_coach),
                }

    total_ref = sum(len(v["appointments"]) for v in amap["referee"].values())
    total_coach = sum(
        sum(1 for row in v.get("values", []) for cell in row if cell != "")
        for v in amap["coach"].values()
        if "values" in v
    )
    print(f"Appointment map: {total_ref} referee cells, "
          f"{total_coach} coach cells across {len(amap['coach'])} days")
    return amap


# ─── Apps Script generator ───────────────────────────────────────────────────

def _build_slot_ranges(appointments, col_span=None):
    """
    Convert a flat list of appointment dicts into one range per slot_idx.
    Returns {slot_idx: {"row", "col", "values" (bounding box of real cells),
                        "clearCol", "clearCols"}}.

    ``values`` holds ONLY the real referee cells (a small 3 × n_fields grid).
    ``clearCol``/``clearCols`` describe the full pitch-column span for the same
    referee rows; the Apps Script clearContent()s that span first (wiping any
    stale referee on a now-empty pitch) then writes the real cells. This keeps
    the script small — no thousands of embedded blank cells. Only referee rows
    are touched, never the match-label formula rows.
    """
    by_slot = defaultdict(list)
    for a in appointments:
        by_slot[a["slot_idx"]].append(a)

    if col_span is None:
        all_cols = [a["col"] for a in appointments] or [1]
        col_span = (min(all_cols), max(all_cols))
    clear_min, clear_max = col_span

    slot_ranges = {}
    for si, appts in by_slot.items():
        rows = [a["row"] for a in appts]
        cols = [a["col"] for a in appts]
        min_row, max_row = min(rows), max(rows)
        min_col, max_col = min(cols), max(cols)
        n_rows = max_row - min_row + 1
        n_cols = max_col - min_col + 1
        grid = [[""] * n_cols for _ in range(n_rows)]
        for a in appts:
            grid[a["row"] - min_row][a["col"] - min_col] = a["value"]
        slot_ranges[si] = {
            "row":       min_row,
            "col":       min_col,
            "values":    grid,
            "clearCol":  clear_min,
            "clearCols": clear_max - clear_min + 1,
        }
    return slot_ranges


def _generate_gs(amap, held_days, coach_reason="uncalibrated"):
    """
    Generate a batched Google Apps Script with two top-level functions:

    writeAppointments()         — referee write (one setValues per time-slot)
    writeCoachingAppointments() — coaching write (one setValues per day)
    writeAll()                  — calls both in sequence
    """
    # Global pitch-column span across the whole tournament, so every slot write
    # clears every pitch column (stale referees on now-empty pitches included).
    _all_cols = [a["col"] for d in amap["referee"].values()
                 for a in d["appointments"]]
    global_col_span = (min(_all_cols), max(_all_cols)) if _all_cols else (2, 2)

    days_data = []
    for day_key, day_info in sorted(amap["referee"].items()):
        day_num  = int(day_key.split("_")[1])
        appointments = day_info["appointments"]
        slot_ranges  = _build_slot_ranges(appointments, col_span=global_col_span)
        days_data.append({
            "day":      day_num,
            "file_id":  day_info["file_id"],
            "tab":      day_info["tab"],
            "slots":    {str(si): rng for si, rng in sorted(slot_ranges.items())},
        })

    # Build coaching data dict for GAS
    coach_days = {}
    has_calibrated_coaching = False
    for day_key, day_info in sorted(amap["coach"].items()):
        day_num = int(day_key.split("_")[1])
        if "values" in day_info:
            has_calibrated_coaching = True
            coach_days[day_num] = {
                "fileId":   day_info["file_id"],
                "sheet":    day_info["sheet"],
                "startRow": day_info["startRow"],
                "startCol": day_info["startCol"],
                "values":   day_info["values"],
            }

    lines = []
    lines.append(f"// {EVENT_NAME} Referee + Coaching Live Write Script")
    lines.append("// Generated by touch-rugby-referee-scheduler")
    lines.append("// Run as STANDALONE script at script.google.com")
    lines.append("//")
    lines.append("// Usage:")
    lines.append("//   1. Set DRY_RUN = true, run writeAll(), verify the log.")
    lines.append("//   2. Set DRY_RUN = false, run once to write.")
    lines.append("//   Days listed in HELD_DAYS below are skipped "
                 "(locked/already-published or held).")
    lines.append("//")
    lines.append("// Functions:")
    lines.append("//   writeAll()                  — referee + coaching in sequence")
    lines.append("//   writeAppointments()         — referee only")
    lines.append("//   writeCoachingAppointments() — coaching only")
    lines.append("//")
    lines.append("// Performance: one setValues() per time-slot for refs, "
                 "one per day for coaching.")
    lines.append("")
    lines.append("var DRY_RUN = false;")
    lines.append("")
    lines.append("var HELD_DAYS = " + json.dumps(sorted(held_days)) + ";")
    lines.append("")
    lines.append("// ─── Referee appointments ────────────────────────────────")
    lines.append("var APPOINTMENTS = " + json.dumps(
        {d["day"]: {
            "file_id": d["file_id"],
            "tab":     d["tab"],
            "slots":   d["slots"],
        } for d in days_data},
        indent=2
    ) + ";")
    lines.append("")

    # Coaching data
    lines.append("// ─── Coaching appointments ───────────────────────────────")
    lines.append(f"// COACHING_FILE_ID: Coaching appointments_{EVENT_NAME}")
    lines.append("var COACHING_FILE_ID = " + json.dumps(COACHING_FILE_ID) + ";")
    lines.append("")
    if has_calibrated_coaching:
        lines.append("// values[row][col] = field number (integer), '' = not assigned")
        lines.append("// rows: coach rows 5-18 in the sheet (14 rows)")
        lines.append("// cols: slot columns starting at startCol")
        lines.append("var COACH_APPT = " + json.dumps(coach_days, indent=2) + ";")
        coach_status = "OK"
    elif coach_reason == "complete":
        # No coaching to write this run because every coaching day is already
        # locked/completed (rankings finish before the finals day) — NOT a
        # calibration problem.
        lines.append("// No coaching to write this run: all coaching days are "
                     "locked/completed (ranking finished before the finals day).")
        lines.append("var COACH_APPT = {};")
        coach_status = ("nothing to write - all coaching days already "
                        "completed on the locked days")
    else:
        lines.append("// Coaching layout not calibrated — run with --coaching-layout")
        lines.append("var COACH_APPT = {};")
        coach_status = ("no data - coaching layout not calibrated "
                        "(re-run the build with --coaching-layout)")
    lines.append("var COACH_STATUS = " + json.dumps(coach_status) + ";")
    lines.append("")

    # Main writeAll function
    lines.append("""
function writeAll() {
  Logger.log("=== writeAll: referee + coaching ===");
  writeAppointments();
  writeCoachingAppointments();
  Logger.log("=== writeAll DONE ===");
}
""")

    # Referee function
    lines.append("""
function writeAppointments() {
  var days = Object.keys(APPOINTMENTS).map(Number).sort();

  for (var di = 0; di < days.length; di++) {
    var day = days[di];

    if (HELD_DAYS.indexOf(day) >= 0) {
      Logger.log("Day " + day + ": HELD — skipping");
      continue;
    }

    var dayData = APPOINTMENTS[day];
    var ss    = SpreadsheetApp.openById(dayData.file_id);
    var sheet = ss.getSheetByName(dayData.tab);

    if (!sheet) {
      Logger.log("Day " + day + ": tab '" + dayData.tab + "' not found — skipping");
      continue;
    }

    var lastRow = sheet.getLastRow();
    var lastCol = sheet.getLastColumn();
    Logger.log("Day " + day + ": sheet " + lastRow + "r × " + lastCol + "c");

    var slots        = Object.keys(dayData.slots).map(Number).sort();
    var writtenCells = 0;
    var writeCalls   = 0;

    for (var si = 0; si < slots.length; si++) {
      var slotIdx = slots[si];
      var sd      = dayData.slots[String(slotIdx)];
      if (!sd || !sd.values || sd.values.length === 0) continue;

      var nRows = sd.values.length;
      var nCols = sd.values[0].length;

      // Bounds check
      if (sd.row + nRows - 1 > lastRow || sd.col + nCols - 1 > lastCol) {
        Logger.log("  WARN Day " + day + " slot " + slotIdx +
                   " range r=" + sd.row + " c=" + sd.col +
                   " " + nRows + "×" + nCols + " out of sheet bounds — skipping");
        continue;
      }

      if (DRY_RUN) {
        Logger.log("  DRY slot=" + slotIdx +
                   " r=" + sd.row + " c=" + sd.col +
                   " " + nRows + "×" + nCols + " setValues");
        for (var r = 0; r < nRows; r++) {
          for (var c = 0; c < nCols; c++) {
            if (sd.values[r][c]) {
              Logger.log("    r=" + (sd.row + r) + " c=" + (sd.col + c) +
                         " -> " + sd.values[r][c]);
            }
          }
        }
      } else {
        // Clear the full pitch span for these referee rows first (wipes any
        // stale referee on a now-empty pitch), then write the real cells.
        if (sd.clearCols && sd.clearCol + sd.clearCols - 1 <= lastCol) {
          sheet.getRange(sd.row, sd.clearCol, nRows, sd.clearCols).clearContent();
        }
        // Write the referee cells, then (re)apply the referee dropdown so it is
        // ALWAYS present for last-minute manual changes — even if an earlier run
        // stripped it. Clearing first lets the write through if a value happens to
        // be outside the list; the re-applied rule is sourced from the day's
        // Analysis!AL helper list and set to allow-invalid so it shows the dropdown
        // but never rejects a write.
        var wRange = sheet.getRange(sd.row, sd.col, nRows, nCols);
        wRange.clearDataValidations();
        wRange.setValues(sd.values);
        try {
          var _an = sheet.getParent().getSheetByName("Analysis");
          if (_an) {
            var _rule = SpreadsheetApp.newDataValidation()
              .requireValueInRange(_an.getRange("AL3:AL300"), true)
              .setAllowInvalid(true).build();
            wRange.setDataValidation(_rule);
          }
        } catch (_e) { Logger.log("  (could not re-apply referee dropdown: " + _e + ")"); }
        writtenCells += nRows * nCols;
        writeCalls++;
      }
    }

    if (!DRY_RUN) {
      SpreadsheetApp.flush();
      Logger.log("Day " + day + ": wrote " + writtenCells +
                 " cells in " + writeCalls + " setValues() calls");
    } else {
      Logger.log("Day " + day + ": DRY RUN complete (" + slots.length + " slots)");
    }
  }

  Logger.log(DRY_RUN
    ? "=== REFS DRY RUN COMPLETE — set DRY_RUN=false to write ==="
    : "=== REFS WRITE COMPLETE ===");
}
""")

    # Coaching function
    lines.append("""
function writeCoachingAppointments() {
  if (Object.keys(COACH_APPT).length === 0) {
    Logger.log("Coaching: " + COACH_STATUS);
    return;
  }

  var ss = SpreadsheetApp.openById(COACHING_FILE_ID);
  var days = Object.keys(COACH_APPT).map(Number).sort();

  for (var di = 0; di < days.length; di++) {
    var day = days[di];

    if (HELD_DAYS.indexOf(day) >= 0) {
      Logger.log("Coaching Day " + day + ": HELD — skipping");
      continue;
    }

    var cfg   = COACH_APPT[day];
    var sheet = ss.getSheetByName(cfg.sheet);

    if (!sheet) {
      Logger.log("Coaching Day " + day + ": sheet '" + cfg.sheet + "' not found — skipping");
      continue;
    }

    var nRows = cfg.values.length;
    var nCols = cfg.values[0].length;

    // Count non-empty assignments for logging
    var assigned = 0;
    for (var r = 0; r < nRows; r++) {
      for (var c = 0; c < nCols; c++) {
        if (cfg.values[r][c] !== "") assigned++;
      }
    }

    if (DRY_RUN) {
      Logger.log("  DRY Coaching Day " + day + " '" + cfg.sheet + "'" +
                 " r=" + cfg.startRow + " c=" + cfg.startCol +
                 " " + nRows + "×" + nCols + " (" + assigned + " assignments)");
      for (var r = 0; r < nRows; r++) {
        for (var c = 0; c < nCols; c++) {
          if (cfg.values[r][c] !== "") {
            Logger.log("    r=" + (cfg.startRow + r) + " c=" + (cfg.startCol + c) +
                       " -> field " + cfg.values[r][c]);
          }
        }
      }
    } else {
      sheet.getRange(cfg.startRow, cfg.startCol, nRows, nCols).setValues(cfg.values);
      SpreadsheetApp.flush();
      Logger.log("Coaching Day " + day + ": wrote " + nRows + "×" + nCols +
                 " (" + assigned + " assignments)");
    }
  }

  Logger.log(DRY_RUN
    ? "=== COACHING DRY RUN COMPLETE — set DRY_RUN=false to write ==="
    : "=== COACHING WRITE COMPLETE ===");
}
""")

    return "\n".join(lines)


# ─── public entry point ───────────────────────────────────────────────────────

def generate_live_write(data, ref_assignments, coach_assignments, output_stem,
                        coaching_layout_path=None):
    """
    Generate appointment_map.json and live_write.gs.

    output_stem: path without extension, e.g. "/path/to/Match_Referee_Assignments..."
    coaching_layout_path: path to the Coaching appointments .xlsx for cell calibration.
    """
    held_days = set(data.get("held_days", []))

    amap = build_appointment_map(
        data, ref_assignments, coach_assignments,
        coaching_layout_path=coaching_layout_path
    )

    # Save JSON
    json_path = output_stem + "_appointment_map.json"
    with open(json_path, "w") as f:
        json.dump(amap, f, indent=2)
    print(f"Appointment map: {json_path}")

    # Save GS — force plain ASCII so the Apps Script editor always saves it
    # (embedded referee names are already \\u-escaped by json; this cleans up any
    # non-ASCII punctuation in comments/log lines: dashes, box-drawing, ×, …).
    # The Apps Script must write exactly the days present in the referee map
    # (finals day included; locked/already-published days excluded). Everything
    # else is skipped.
    written_days = {int(k.split("_")[1]) for k in amap["referee"].keys()}
    skip_days = [d for d in range(1, 6) if d not in written_days]
    # Why is coaching empty (if it is)? "complete" = no coaching to write because
    # every coaching day is locked/completed; "uncalibrated" = there IS coaching
    # but no layout was calibrated. This keeps the script's log honest.
    if any("values" in v for v in amap["coach"].values()):
        coach_reason = "calibrated"
    elif not coach_assignments:
        coach_reason = "complete"
    else:
        coach_reason = "uncalibrated"
    gs_content = _generate_gs(amap, skip_days, coach_reason=coach_reason)
    _ascii_map = {
        "—": "-", "–": "-", "─": "-", "×": "x",
        "…": "...", "→": "->", "‘": "'", "’": "'",
        "“": '"', "”": '"',
    }
    for k, v in _ascii_map.items():
        gs_content = gs_content.replace(k, v)
    gs_content = gs_content.encode("ascii", "replace").decode("ascii")
    gs_path = output_stem + "_live_write.gs"
    with open(gs_path, "w", encoding="ascii") as f:
        f.write(gs_content)
    print(f"Apps Script: {gs_path}")

    return json_path, gs_path
