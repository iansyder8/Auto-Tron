"""
run.py — Orchestrator for the Touch Rugby Referee Scheduler.

Usage:
    python3 run.py --input INPUT.xlsx --output OUTPUT.xlsx
    python3 run.py --input INPUT.xlsx --coaching-layout COACHING.xlsx
    python3 run.py --input INPUT.xlsx --probe
"""
import argparse
import os
import sys

# Allow running from any directory
sys.path.insert(0, os.path.dirname(__file__))

from load_data import load_all
from referee_solver import solve
from coaching_solver import solve_coaching
from validation import validate
from export import export_workbook
from live_write import generate_live_write


DEFAULT_OUTPUT_STEM = "Match_Referee_Assignments_With_Coaching_Plan"


def main():
    parser = argparse.ArgumentParser(description="Touch Rugby Referee + Coaching Scheduler")
    parser.add_argument("--input", required=True, help="Path to input workbook (.xlsx)")
    parser.add_argument("--output", default=None,
                        help="Path for output workbook (.xlsx). Defaults to same dir as input.")
    parser.add_argument("--probe", action="store_true",
                        help="Load and inspect data only — do not solve or export")
    parser.add_argument("--coaching-layout", default=None,
                        help="Path to Coaching appointments .xlsx for cell calibration. "
                             "Defaults to coaching_appointments_layout.xlsx in same dir as --input.")
    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"ERROR: Input file not found: {args.input}")
        sys.exit(1)

    # Determine output paths
    if args.output:
        output_xlsx = args.output
    else:
        input_dir = os.path.dirname(os.path.abspath(args.input))
        output_xlsx = os.path.join(input_dir, DEFAULT_OUTPUT_STEM + ".xlsx")

    output_stem = output_xlsx.replace(".xlsx", "")

    print("=" * 60)
    print("Touch Rugby Referee Scheduler + Coaching Plan")
    print("=" * 60)
    print(f"Input:  {args.input}")
    print(f"Output: {output_xlsx}")
    print()

    # ── Step 1: Load ─────────────────────────────────────────────────────────
    print("Step 1: Loading data...")
    data = load_all(args.input, condition_source=getattr(args, "condition", None))

    if args.probe:
        print("\n--- PROBE MODE: data loaded, no solve ---")
        print(f"  Referees:  {len(data['referees'])}")
        print(f"  Coaches:   {len(data['coaches'])}")
        for day in range(1, 6):
            status = "HELD" if day in data["held_days"] else "appointable"
            print(f"  Day {day}: {len(data['games'][day])} games ({status})")
        print(f"  Settings:  {data['settings']}")
        return

    # ── Step 2: Solve (referee) ───────────────────────────────────────────────
    print("\nStep 2: Solving referee assignments...")
    ref_assignments = solve(data)

    # ── Step 3: Coaching ──────────────────────────────────────────────────────
    print("\nStep 3: Building coaching plan...")
    coach_assignments = solve_coaching(data, ref_assignments)

    # ── Step 4: Validate ──────────────────────────────────────────────────────
    print("\nStep 4: Validating...")
    vr = validate(data, ref_assignments, coach_assignments)
    print(vr.summary())

    if not vr.is_clean:
        print(f"\nWARNING: {len(vr.hard_violations)} hard violations found.")
        print("Continuing to export — review Issues sheet before writing live.")
    else:
        print("\nAll hard constraints CLEAN.")

    # ── Step 5: Export workbook ───────────────────────────────────────────────
    print(f"\nStep 5: Exporting workbook to {output_xlsx}...")
    export_workbook(data, ref_assignments, coach_assignments, vr, output_xlsx)

    # ── Step 6: Live write ────────────────────────────────────────────────────
    # Resolve coaching layout path
    coaching_layout = args.coaching_layout
    if coaching_layout is None:
        # Default: same directory as input
        input_dir = os.path.dirname(os.path.abspath(args.input))
        default_layout = os.path.join(input_dir, "coaching_appointments_layout.xlsx")
        if os.path.exists(default_layout):
            coaching_layout = default_layout
            print(f"\nStep 6: Coaching layout found: {coaching_layout}")
        else:
            print(f"\nStep 6: No coaching layout at {default_layout} — coaching cells uncalibrated")

    print("Generating appointment map and Apps Script...")
    json_path, gs_path = generate_live_write(
        data, ref_assignments, coach_assignments, output_stem,
        coaching_layout_path=coaching_layout,
    )

    # ── Done ──────────────────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    print("DONE")
    print("=" * 60)
    print(f"  Workbook:         {output_xlsx}")
    print(f"  Appointment map:  {json_path}")
    print(f"  Apps Script:      {gs_path}")
    print()
    print("Next steps:")
    print("  1. Review the Issues sheet in the workbook.")
    if vr.is_clean:
        print("  2. All hard constraints CLEAN — safe to proceed.")
    else:
        print(f"  2. {len(vr.hard_violations)} hard violation(s) need review before writing live.")
    print("  3. Open live_write.gs in a standalone script.google.com project.")
    print("  4. Run with DRY_RUN=true first, then DRY_RUN=false to write.")
    print("  5. Day 5 is HELD and will be skipped automatically.")


if __name__ == "__main__":
    main()
