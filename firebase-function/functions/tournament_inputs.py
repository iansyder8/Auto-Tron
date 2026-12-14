"""Translate validated JSON into the shared loaders' and solvers' records."""
import csv
from datetime import time
from pathlib import Path
from tempfile import TemporaryDirectory

from condition import apply_condition_report
from finals import gold_days, has_finals_teams
from load_data import (_convert_foreign_badges, _day_is_held, apply_coaching_rules,
                       apply_fitness, apply_rank_pool_reduction)
from referee_solver import _canon_div
from zones import normalize_zone_config


def day_map(mapping):
    return {int(day): value for day, value in mapping.items()}


def referee_row(ref):
    row = ref.model_dump()
    days = set(ref.rank_days)
    if ref.rankable and "rank_days" not in ref.model_fields_set:
        days = set(range(1, 6))
    row.update(display=ref.engine_display(), badge_raw=ref.badge_code,
               senior_or_open="S" if ref.senior_or_open == "S" else "",
               rankable=bool(days) or ref.rankable, rank_days=days,
               daily_cap_map=day_map(ref.daily_caps), unavailable_days=set(ref.unavailable_days),
               unavailable_slots={(s.day, time.fromisoformat(s.slot)) for s in ref.unavailable_slots})
    for kind, conflicts in (("hard", ref.hard_conflicts), ("soft", ref.soft_conflicts)):
        row[f"conflicts_{kind}"] = {(_canon_div(c.division), c.team.upper()) for c in conflicts}
    return row


def coach_row(coach):
    row = coach.model_dump()
    row["name"] = coach.id
    for index, label in enumerate(coach.focus, 1):
        row[f"focus_{index}"] = label
    row["rule_cohorts"] = list(coach.focus if coach.rule_cohorts is None else coach.rule_cohorts)
    row["day_specs"] = day_map(coach.day_specs)
    row["lead_days"] = set(coach.lead_days) | {
        d for d, labels in row["day_specs"].items() if any("ranking lead" in s.lower() for s in labels)}
    row["ranking_lead"] = bool(row["lead_days"])
    row["ranking"] = coach.ranking or row["ranking_lead"]
    row["day_focus"] = day_map(coach.day_focus)
    for key in ("unavailable_before", "unavailable_after", "day_onsite_from", "remote_from"):
        row[key] = {int(d): time.fromisoformat(t) for d, t in getattr(coach, key).items()}
    if coach.onsite_from:
        row["onsite_from"] = (coach.onsite_from.day, time.fromisoformat(coach.onsite_from.slot))
    return row


def apply_reports(request, data):
    # The original report readers match human names fuzzily. Use one unambiguous
    # alphanumeric token per roster ID, including IDs consisting of punctuation.
    proxies = {r["id"]: dict(r, display=f"participant{i}", fitness_bonus_sheet=r["previous_fitness_bonus"],
                             daily_cap_map={}) for i, r in enumerate(data["referees"])}
    if request.fitness_distances is not None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fitness.csv"
            with path.open("w", newline="", encoding="utf-8") as file:
                writer = csv.writer(file)
                writer.writerow(["timestamp", "name", "distance"])
                for rid, distance in request.fitness_distances.items():
                    writer.writerow(["", proxies[rid]["display"], distance])
            apply_fitness(list(proxies.values()), path)
    warnings = []
    if request.condition_report:
        records = [{"name_raw": proxies[c.referee_id]["display"], "day": c.day,
                    "status": c.status, "detail": c.detail, "team": ""} for c in request.condition_report]
        ordered = {d: sorted(games, key=lambda g: g["slot"]) for d, games in data["games"].items()}
        _, warnings, _ = apply_condition_report(list(proxies.values()), records, ordered)
    by_token = {p["display"]: rid for rid, p in proxies.items()}
    for r in data["referees"]:
        proxy = proxies[r["id"]]
        r["total_score"] = proxy["total_score"]
        # Availability sets are shared with the proxy. The stricter cap wins.
        for day, cap in proxy["daily_cap_map"].items():
            r["daily_cap_map"][day] = min(cap, r["daily_cap_map"].get(day, cap))
    return [by_token[w.split(" ", 1)[0]] + " " + w.split(" ", 1)[1] for w in warnings]


def engine_inputs(request):
    games = {day: [] for day in range(1, 6)}
    for game in request.games:
        row = game.model_dump(exclude={"pinned_referee_ids"})
        row.update(slot=time.fromisoformat(game.slot), team1=game.team1 or "", team2=game.team2 or "")
        games[game.day].append(row)
    refs = [referee_row(r) for r in request.referees]
    coaches = [coach_row(c) for c in request.coaches] if request.options.include_coaches else []
    if request.badge_conversion:
        table = request.badge_conversion
        _convert_foreign_badges(refs, {k.upper(): v for k, v in table.code_points.items()},
                                day_map(table.level_points))
    if coaches:
        apply_coaching_rules(coaches, [dict(cohort=r.cohort, coaches=r.coaches, level=r.min_level)
                                       for r in request.coaching_rules])
    travel = None
    if request.zones:
        z = request.zones
        travel = normalize_zone_config({"zones": z.fields, "travel": z.travel_minutes,
                                        "within_zone": z.within_zone})
        # The workbook normalizer uses truthiness for defaults. Preserve explicit zero minutes.
        travel.update(gap=z.gap_minutes, green_late_max=z.green_late_max, amber_late_max=z.amber_late_max)
    settings = request.settings.model_dump()
    settings.update(day_focus=day_map(request.settings.day_focus), zones=travel)
    data = dict(games=games, referees=refs, coaches=coaches, settings=settings, zones=travel)
    data["condition_warnings"] = apply_reports(request, data) if (
        request.fitness_distances is not None or request.condition_report) else []
    pool = request.settings.rank_pool_by_day
    if pool is not None:
        apply_rank_pool_reduction(data, day_map(pool))
    options = request.options
    closed = {r.day for r in request.locked_records()}
    held = set(options.held_days)
    finals = gold_days(data) if options.finals_days is None else options.finals_days
    data["finals_days"] = sorted(set(finals) - closed - held) if (
        options.finals_mode != "off" and has_finals_teams(refs)) else []
    data["held_days"] = sorted(held | {d for d, rows in games.items() if not rows or _day_is_held(rows)})
    return data
