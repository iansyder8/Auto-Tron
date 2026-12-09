"""
capture_coaching_actuals.py — record WHERE EACH COACH ACTUALLY WAS on a
completed day into actuals/day_N.json, so the next build counts those
sightings toward ranking / upgrade-panel coverage instead of trying to
re-cover them.

Two sources, pick by --source:
  grid  : the live "Coaching appointments" sheet export — tab
          "Day N Coach appointments", rows 5.. = coaches (name in col B),
          cols C.. = slots (times in row 2), cell = pitch number.
          Caveat: the grid can only show ONE pitch per coach-slot, so the
          second half of a half-split observation is NOT recorded here.
  plan  : the coaching-plan JSON dumped by the last build
          (<stem>_coaching_plan.json). Use this when the day RAN AS PLANNED
          (capture_from_live_xlsx.py reported "matches the last plan
          exactly") — it carries every split half, purpose and half flag.
          Prefer this whenever the referee actuals matched the plan.

Run AFTER capture_from_live_xlsx.py for the same day (it needs day_N.json).

Usage:
    python3 capture_coaching_actuals.py --day 2 --actuals-dir ../actuals \
        --source plan --plan ../Match_Referee_Assignments_With_Coaching_Plan_coaching_plan.json
    python3 capture_coaching_actuals.py --day 1 --actuals-dir ../actuals \
        --source grid --coaching-xlsx ../coaching_live.xlsx
"""
import argparse
import datetime
import json
import os
import sys

import openpyxl


def from_grid(xlsx, day):
    ws = openpyxl.load_workbook(xlsx, data_only=True)[f"Day {day} Coach appointments"]
    slots = []
    for c in range(3, 40):
        v = ws.cell(2, c).value
        if v in (None, ""):
            break
        slots.append(v.strftime("%H:%M") if isinstance(v, datetime.time) else str(v)[:5])
    out = []
    for r in range(5, 40):
        name = ws.cell(r, 2).value
        if not name or not str(name).strip():
            continue
        for i, c in enumerate(range(3, 3 + len(slots))):
            v = ws.cell(r, c).value
            if v in (None, ""):
                continue
            try:
                f = int(float(v))
            except (TypeError, ValueError):
                print(f"  ! {name} {slots[i]}: non-numeric pitch {v!r} skipped")
                continue
            out.append({"coach": str(name).strip(), "slot": slots[i], "field": f,
                        "purpose": "Coaching", "half": False, "source": "live grid"})
    return out


def from_plan(plan_json, day):
    plan = json.load(open(plan_json))
    return [{"coach": a["coach"], "slot": a["slot"], "field": a["field"],
             "purpose": a.get("purpose", "Coaching"), "half": bool(a.get("half")),
             "source": "plan (live matched plan)"} for a in plan if a["day"] == day]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", type=int, required=True)
    ap.add_argument("--actuals-dir", required=True)
    ap.add_argument("--source", choices=["grid", "plan"], required=True)
    ap.add_argument("--coaching-xlsx")
    ap.add_argument("--plan")
    a = ap.parse_args()
    path = os.path.join(a.actuals_dir, f"day_{a.day}.json")
    if not os.path.exists(path):
        sys.exit(f"!! {path} missing — run capture_from_live_xlsx.py first")
    rec = json.load(open(path))
    obs = from_grid(a.coaching_xlsx, a.day) if a.source == "grid" else from_plan(a.plan, a.day)
    by = {(str(g["slot"])[:5], int(g["field"])): g for g in rec["games"]}
    for g in rec["games"]:
        g["coaches"] = []
    miss = []
    for o in obs:
        g = by.get((o["slot"], int(o["field"])))
        if g is None:
            miss.append(o); continue
        g["coaches"].append(o)
    json.dump(rec, open(path, "w"), indent=1)
    n = sum(len(g["coaches"]) for g in rec["games"])
    print(f"Day {a.day}: {n} coach observation(s) recorded from {a.source} -> {path}")
    if miss:
        print(f"  ! {len(miss)} observation(s) had no matching game (ignored): {miss[:5]}")


if __name__ == "__main__":
    main()
