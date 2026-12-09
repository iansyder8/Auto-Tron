"""
capture_from_live_xlsx.py — read a day's ACTUAL referee crews back from an
exported copy of that day's live appointment Google Sheet, and write the locked
actuals file (daily_lock format).

Why an xlsx export: the Drive connector can't read a specific tab or cell range,
so the whole live day sheet is exported to .xlsx (which bakes in current cell
values), and this reads the "Appointments" tab from it. The appointment-map JSON
(from the last build) gives the exact cell (row, col) of every referee slot, so
we read the CURRENT value at each — capturing any in-day deviation from the plan.

Usage:
    python3 scripts/capture_from_live_xlsx.py --day 1 \
        --live-xlsx /tmp/day1_live.xlsx \
        --map  ../Match_Referee_Assignments_With_Coaching_Plan_appointment_map.json \
        --input ../input_ETC26.xlsx \
        --actuals-dir ../actuals
"""
import argparse
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(__file__))
from daily_lock import save_day, _norm_slot
import openpyxl


def _cell_time(ws, row):
    """Slot time in the TIME column (A) of a given row -> 'HH:MM' or None."""
    import datetime
    v = ws.cell(row, 1).value
    if isinstance(v, datetime.time):
        return v.strftime("%H:%M")
    if v is None:
        return None
    s = str(v).strip()
    parts = s.split(":")
    if len(parts) >= 2 and parts[0].isdigit():
        return f"{int(parts[0]):02d}:{int(parts[1]):02d}"
    return None


def capture(day, live_xlsx, map_path, input_path, actuals_dir):
    amap = json.load(open(map_path))
    appts = amap["referee"][f"day_{day}"]["appointments"]
    wb = openpyxl.load_workbook(live_xlsx, data_only=True)
    ws = wb["Appointments"]

    # index input games for division / game_total by (slot, field)
    sys.path.insert(0, os.path.dirname(__file__))
    from load_data import load_all
    data = load_all(input_path)
    game_by = {}
    for g in data["games"].get(day, []):
        game_by[(_norm_slot(g.get("slot")), g.get("field"))] = g

    groups = defaultdict(list)          # (slot_idx, field) -> [(row, col), ...]
    for a in appts:
        groups[(a["slot_idx"], a["field"])].append(a)

    games = []
    deviations = []
    map_val = {(a["row"], a["col"]): a["value"] for a in appts}
    for (slot_idx, field), cells in sorted(groups.items()):
        cells = sorted(cells, key=lambda a: a["row"])
        slot = None
        refs = []
        for a in cells:
            r, c = a["row"], a["col"]
            live = ws.cell(r, c).value
            live = str(live).strip() if live is not None else None
            if slot is None:
                slot = _cell_time(ws, r)
            if live:
                refs.append(live)
            if str(live) != str(map_val[(r, c)]):
                deviations.append(
                    f"D{day} slot{slot_idx} F{field} cell(r{r},c{c}): "
                    f"plan='{map_val[(r,c)]}' -> live='{live}'")
        g = game_by.get((slot, field))
        games.append({
            "slot": slot, "field": field,
            "division": (g or {}).get("division"),
            "game_total": (g or {}).get("game_total"),
            "refs": refs,
        })
    return games, deviations


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", type=int, required=True)
    ap.add_argument("--live-xlsx", required=True)
    ap.add_argument("--map", required=True)
    ap.add_argument("--input", required=True)
    ap.add_argument("--actuals-dir", required=True)
    args = ap.parse_args()

    games, deviations = capture(args.day, args.live_xlsx, args.map,
                                args.input, args.actuals_dir)
    path = save_day(args.actuals_dir, args.day, games, source="live-sheet",
                    note=(f"{len(deviations)} deviation(s) from plan"
                          if deviations else "matched plan exactly"))
    n_refs = sum(len(g["refs"]) for g in games)
    print(f"Day {args.day}: {len(games)} games, {n_refs} referee slots -> {path}")
    if deviations:
        print(f"  {len(deviations)} deviation(s) captured from the live sheet:")
        for d in deviations:
            print("   ", d)
    else:
        print("  Live sheet matches the last plan exactly (no deviations).")


if __name__ == "__main__":
    main()
