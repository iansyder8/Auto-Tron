"""
plan_to_games_json.py — bridge from the pipeline's coaching plan to the
touch-ref-coaching-pack `games.json` for ONE coach on ONE day.

The pack (coaching_pack/scripts/build_pack.py) wants one entry per game the
coach observes: {"time","pitch","category","title","refs":[{"level","name"}]}.
The pipeline already knows this exactly (<stem>_coaching_plan.json), including
half-game splits — those become two entries with "HH:MM H1" / "HH:MM H2", in
the order the planner listed the pitches, which is what the pack expects.

Usage:
    python3 plan_to_games_json.py --coach Avery --day 2 \
        [--plan Match_Referee_Assignments_With_Coaching_Plan_coaching_plan.json] \
        --out games_avery_day2.json
Then:
    python3 <skill>/coaching_pack/scripts/build_pack.py --data games_avery_day2.json \
        --tournament "<EVENT>" --day "Day 2" --coach Avery --device ipad-pro-11-m4 \
        --assets-dir <skill>/coaching_pack/assets --out Avery_Day2_pack.pdf
(see coaching_pack/COACHING_PACK.md for devices and the verify step).
"""
import argparse
import json
import re


def _split(display):
    m = re.match(r"^\s*([^-]+?)\s*-\s*(.+)$", str(display))
    return (m.group(1).strip(), m.group(2).strip()) if m else ("", str(display).strip())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coach", required=True)
    ap.add_argument("--day", type=int, required=True)
    ap.add_argument("--plan", default="Match_Referee_Assignments_With_Coaching_Plan_coaching_plan.json")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    plan = json.load(open(a.plan))
    mine = [x for x in plan if x["coach"] == a.coach and x["day"] == a.day]
    if not mine:
        raise SystemExit(f"!! no observations for {a.coach} on day {a.day} in {a.plan}")
    key = lambda x: (int(x["slot"][:2]), int(x["slot"][3:5]), int(x["field"]))
    mine.sort(key=key)
    by_slot = {}
    for x in mine:
        by_slot.setdefault(x["slot"], []).append(x)
    out = []
    for slot in sorted(by_slot, key=lambda s: (int(s[:2]), int(s[3:5]))):
        obs = by_slot[slot]
        halves = len(obs) > 1 or any(o.get("half") for o in obs)
        for i, o in enumerate(obs):
            t = f"{slot} H{i+1}" if halves and len(obs) > 1 else slot
            t1 = o.get("team1") or "TBC"; t2 = o.get("team2") or "TBC"
            out.append({
                "time": t, "pitch": str(o["field"]),
                "category": f"{o.get('division') or ''} {o.get('game_type') or 'Pool'}".strip(),
                "title": f"{t1} - {t2}",
                "refs": [dict(zip(("level", "name"), _split(r))) for r in o.get("refs", [])],
            })
    json.dump(out, open(a.out, "w"), indent=1)
    print(f"{a.coach} day {a.day}: {len(out)} game entr(ies) -> {a.out}")


if __name__ == "__main__":
    main()
