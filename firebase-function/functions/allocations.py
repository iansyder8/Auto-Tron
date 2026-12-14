"""Calculate raw allocations using the tournament engine packaged by prepare_engine."""
from collections import Counter, defaultdict
from datetime import time
from pathlib import Path
import sys

from models import Tournament

sys.path.insert(0, str(Path(__file__).resolve().parent / "engine"))
from appointment_rules import (apply_pins, balance_daily, plan_to_coach_assignments,
                               repair_coach_runs, validate_plan)
from coverage_moves import improve_coverage_by_moves, repair_backtoback, restaff_opens
from coaching_solver import coach_is_ranking, solve_coaching
from finals import allocate_finals
from halfgame_planner import balance_mentee_mentoring, plan_halfgame, shift_redundant_ranking_to_mentoring
from integrate import coaching_aware_refine
from referee_solver import _history_from_assignments, _run_pipeline, solve
from replanning import balance_carrier_history, load_actuals
from required_observations import ensure_coach_sees
from tournament_inputs import engine_inputs
from water_carriers import TEAM_SIZE, assign_single_carriers, build_water_carriers


def solve_referees(data, rounds):
    if rounds == 1 or not data["finals_days"]:
        return solve(data)
    # solve() calls allocate_finals with its default. For a different round count
    # delegate each stage to the same functions, carrying history across stages.
    finals = data["finals_days"]
    refs = solve(dict(data, finals_days=[], held_days=set(data["held_days"]) | set(finals)))
    for day in finals:
        result = allocate_finals(data, day, nongold_rounds=min(rounds, len(data["games"][day])))
        refs.extend(result["assignments"])
        remaining = result["remaining_games"]
        if remaining:
            pool = sorted((r for r in data["referees"] if r["display"] not in result["finals_ref_ids"]),
                          key=lambda r: r["random_number"])
            state = _run_pipeline(pool, remaining, data["settings"], [day], history=_history_from_assignments(refs))
            refs.extend(state["assignments"])
        order = {t: i for i, t in enumerate(sorted({g["slot"] for g in data["games"][day]}))}
        for a in refs:
            if a["day"] == day:
                a["slot_idx"] = order[a["game"]["slot"]]
    return refs


def full_game_plan(data, refs):
    crews = defaultdict(list)
    for a in refs:
        crews[a["game"]["id"]].append(a["ref"])
    appointments = []
    for a in solve_coaching(data, refs):
        g, coach = a["game"], a["coach"]
        crew = crews[g["id"]]
        ranking = coach_is_ranking(coach) and g["day"] not in data["finals_days"]
        ranked = [r["display"] for r in crew if g["day"] in r["rank_days"]] if ranking else []
        appointments.append(dict(day=g["day"], slot=g["slot"], field=g["field"], coach=coach,
                                 coach_name=coach["name"], refs=crew, rankable_here=ranked,
                                 half=False, purpose="Ranking" if ranked else "Coaching",
                                 observed=a.get("ref_observed")))
    return {"appointments": appointments, "ranking_active": False}


def compute_allocations(request: Tournament):
    data = engine_inputs(request)
    opts = request.options
    seen, carried = load_actuals(data, request.locked_records())
    postponed = set(data["held_days"]) - set(data["finals_days"])
    open_games = [g for g in request.games if g.day not in data["locked_days"] | postponed]
    if not open_games:
        return {"schemaVersion": 1, "games": [],
                "validation": {"valid": True, "violations": [], "warnings": []}}
    displays = {r["id"]: r["display"] for r in data["referees"]}
    ids = {display: rid for rid, display in displays.items()}
    pins = [{"day": g.day, "slot": g.slot, "field": g.field,
             "referees": [displays[rid] for rid in g.pinned_referee_ids]}
            for g in open_games if g.pinned_referee_ids]
    refs = solve_referees(data, opts.finals_non_gold_rounds)
    balance_notes = []
    standard = opts.referee_pipeline == "standard"
    if standard:
        if data["coaches"] and opts.refinement_rounds:
            refs, _ = coaching_aware_refine(data, refs, rounds=opts.refinement_rounds)
        if data["coaches"] and opts.coverage_iterations:
            refs, _, _ = improve_coverage_by_moves(data, refs, max_iter=opts.coverage_iterations)
        restaff_opens(data, refs, max_rounds=opts.restaff_rounds)
        if opts.repair_referee_rest:
            repair_backtoback(data, refs)
    apply_pins(data, refs, pins, protect_finals=opts.protect_finals_crews)
    if standard and opts.balance_daily:
        _, balance_notes = balance_daily(data, refs, pins, protect_finals=opts.protect_finals_crews)

    plan = {"appointments": [], "ranking_active": False}
    if data["coaches"] and opts.coaching_planner == "fullGame":
        plan = full_game_plan(data, refs)
    elif data["coaches"]:
        plan = plan_halfgame(data, refs)
        if opts.shift_ranking_to_mentoring:
            shift_redundant_ranking_to_mentoring(data, plan)
        if opts.repair_coach_runs:
            repair_coach_runs(data, refs, plan)
        if opts.balance_mentee_mentoring:
            balance_mentee_mentoring(data, plan)
        required = {c.id: [displays[rid] for rid in c.must_see_referee_ids if rid not in seen[c.id]]
                    for c in request.coaches if c.must_see_referee_ids}
        ensure_coach_sees(data, plan, refs, required=required)

    checks = validate_plan(data, refs, plan_to_coach_assignments(refs, plan), plan)
    for note in data["condition_warnings"]:
        checks.add_soft("Condition report", note)
    counts = Counter((a["day"], a["ref"]["id"]) for a in refs)
    for r in data["referees"]:
        for d, cap in r["daily_cap_map"].items():
            if d not in data["locked_days"] and counts[d, r["id"]] > cap:
                checks.add_hard("Daily cap", f"{r['id']} on day {d}: {counts[d, r['id']]} assignments (cap {cap})")
    for note in balance_notes:
        checks.add_soft("Daily balance", note)
    rows = {}
    locations = {}
    for g in open_games:
        row = {"gameId": g.id, "refereeIds": []}
        if request.options.include_coaches:
            row["observations"] = []
        if request.options.include_water_carriers:
            row["waterCarrierIds"] = []
        rows[g.id] = row
        locations[(g.day, time.fromisoformat(g.slot), g.field)] = row
    open_refs = [a for a in refs if a["day"] not in data["locked_days"]]
    for a in open_refs:
        g, ref = a["game"], a["ref"]
        rows[g["id"]]["refereeIds"].append(ref["id"])

    for obs in plan["appointments"]:
        if obs["day"] in data["locked_days"]:
            continue
        row = locations[(obs["day"], obs["slot"], obs["field"])]
        crew = [r["id"] for r in obs["refs"]]
        seen[obs["coach_name"]].update(crew)
        row["observations"].append({"coachId": obs["coach_name"], "purpose": obs["purpose"],
                                    "partialGame": bool(obs["half"]), "refereeIds": crew,
                                    "rankableRefereeIds": [ids[r] for r in obs["rankable_here"]]})
        if obs.get("observed") in ids:
            row["observations"][-1]["observedRefereeId"] = ids[obs["observed"]]
    if data["coaches"]:
        for coach in request.coaches:
            for missing in sorted(set(coach.must_see_referee_ids) - seen[coach.id]):
                checks.add_hard("Must see", f"{coach.id} doit encore observer {missing}")

    if request.options.include_water_carriers:
        single_days = set(opts.single_carrier_days)
        for day in sorted(single_days & {g.day for g in open_games}):
            for entry in assign_single_carriers(data, open_refs, day)["assignments"]:
                row = locations[(day, entry["slot"], entry["field"])]
                row["waterCarrierIds"] = [ids[entry["carrier"]]]
                carried[ids[entry["carrier"]]] += 1
        team_refs = [a for a in open_refs if a["day"] not in single_days]
        for entry in build_water_carriers(data, team_refs)["roster"]:
            row = locations[(entry["day"], entry["slot"], entry["field"])]
            row["waterCarrierIds"] = [ids[r] for r in entry["carriers"]]
        balance_carrier_history(data, [g for g in open_games if g.day not in single_days], rows, carried)

    for game in open_games:
        row = rows[game.id]
        row["refereeIds"].sort()
        if not row["refereeIds"]:
            checks.add_hard("Incomplete Matches", "Aucun arbitre affecté", gameId=game.id)
        if set(game.pinned_referee_ids) - set(row["refereeIds"]):
            checks.add_hard("Forced referee", "Affectation imposée incomplète", gameId=game.id)
        if request.options.include_water_carriers and len(row["waterCarrierIds"]) < (
                1 if game.day in single_days else TEAM_SIZE):
            checks.add_hard("Water carriers", "Équipe de porteurs d’eau incomplète", gameId=game.id)

    def format_issue(issue):
        item = {"category": issue["category"], "message": issue["msg"]}
        row = locations.get((issue.get("day"), issue.get("slot"), issue.get("field")))
        if row:
            item["gameId"] = row["gameId"]
        if "gameId" in issue:
            item["gameId"] = issue["gameId"]
        return item

    return {"schemaVersion": 1, "games": list(rows.values()),
            "validation": {"valid": checks.is_clean,
                           "violations": [format_issue(i) for i in checks.hard_violations],
                           "warnings": [format_issue(i) for i in checks.soft_items]}}
