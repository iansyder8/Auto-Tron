"""
capture_actuals.py — lock a completed day's real referee crews.

End-of-day during the tournament, the actual crews are read back from that day's
live Google Sheet (the source of truth) and written to a locked
``actuals/day_N.json`` file. Once locked, subsequent ``build_all.py`` runs never
re-solve that day but carry its real history forward for fairness.

Typical Cowork flow (Claude does the read-back):
    1. Claude reads day N's live sheet, producing the actual crews as a JSON
       list of {slot, field, division, game_total, refs:[...]}.
    2. capture_actuals writes the locked file and updates the manifest.

CLI usage
    # Bootstrap a locked day from the last build's appointment map (i.e. exactly
    # as planned), to then hand-edit for deviations:
    python3 scripts/capture_actuals.py --actuals-dir DIR --day 1 \
        --from-appointment-map OUT_appointment_map.json

    # Lock a day from an explicit crews file (what actually happened):
    python3 scripts/capture_actuals.py --actuals-dir DIR --day 1 \
        --crews day1_actual_crews.json --note "R. Lee off sick; J. Roy covered F3"
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from daily_lock import save_day, baseline_from_appointment_map, load_manifest


def main():
    ap = argparse.ArgumentParser(description="Lock a completed day's actuals")
    ap.add_argument("--actuals-dir", required=True)
    ap.add_argument("--day", type=int, required=True)
    ap.add_argument("--crews", default=None,
                    help="JSON file: list of {slot, field, division, "
                         "game_total, refs:[...]} (what actually happened).")
    ap.add_argument("--from-appointment-map", default=None,
                    help="Bootstrap this day as-planned from an appointment-map "
                         "JSON (then hand-edit for deviations).")
    ap.add_argument("--note", default=None,
                    help="Free-text note of the day's deviations.")
    ap.add_argument("--status", action="store_true",
                    help="Just print which days are currently locked.")
    args = ap.parse_args()

    if args.status:
        m = load_manifest(args.actuals_dir)
        print(f"Locked days: {m.get('locked_days', [])}")
        for d, n in (m.get("notes") or {}).items():
            print(f"  Day {d}: {n}")
        return

    if args.crews:
        with open(args.crews) as fh:
            games = json.load(fh)
        source = "live-sheet"
    elif args.from_appointment_map:
        games = baseline_from_appointment_map(args.from_appointment_map, args.day)
        source = "plan-baseline"
    else:
        ap.error("provide --crews, --from-appointment-map, or --status")

    path = save_day(args.actuals_dir, args.day, games,
                    source=source, note=args.note)
    print(f"Locked day {args.day}: {len(games)} game(s) → {path}")
    if source == "plan-baseline":
        print("  (bootstrapped as-planned — edit the file for any deviations, "
              "then re-run build_all.py)")


if __name__ == "__main__":
    main()
