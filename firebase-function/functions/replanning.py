"""Adapt completed tournament days to the scheduler's in-memory formats."""
from collections import Counter, defaultdict
from datetime import time

from referee_solver import _history_from_assignments
from zones import is_green


def load_actuals(data, completed_days):
    refs = {r["id"]: r for r in data["referees"]}
    assignments = []
    observations = []
    seen = defaultdict(set)
    carries = Counter()
    for record in sorted(completed_days, key=lambda record: record.day):
        games = {g["id"]: g for g in data["games"][record.day]}
        slots = {t: i for i, t in enumerate(sorted({g["slot"] for g in games.values()}))}
        for actual in record.games:
            game = games[actual.game_id]
            assignments.extend({"day": record.day, "game": game, "ref": refs[rid],
                                "slot_idx": slots[game["slot"]], "locked": True}
                               for rid in actual.referee_ids)
            for obs in actual.observations:
                observations.append({"coach_name": obs.coach_id, "day": record.day,
                                     "slot": game["slot"].strftime("%H:%M"), "field": game["field"],
                                     "half": obs.partial_game, "purpose": obs.purpose})
                seen[obs.coach_id].update(actual.referee_ids)
            carries.update(actual.water_carrier_ids)
    data.update(locked_days={r.day for r in completed_days}, locked_assignments=assignments,
                locked_coach_actuals=observations, history=_history_from_assignments(assignments))
    return seen, carries


def balance_carrier_history(data, open_games, rows, carried):
    """Improve total loads by swapping eligible carriers on open games only."""
    if not carried:
        return
    counts = carried.copy()
    slots = {day: {slot: i for i, slot in enumerate(sorted({g["slot"] for g in games}))}
             for day, games in data["games"].items()}
    referee_fields = {}
    busy = defaultdict(set)
    for game in open_games:
        pos = slots[game.day][time.fromisoformat(game.slot)]
        row = rows[game.id]
        for rid in row["refereeIds"]:
            referee_fields[game.day, pos, rid] = game.field
        busy[game.day, pos].update(row["refereeIds"] + row["waterCarrierIds"])
        counts.update(row["waterCarrierIds"])

    # Eligibility apart from concurrent carrying is fixed for this schedule.
    candidates = {}
    for game in open_games:
        slot = time.fromisoformat(game.slot)
        pos = slots[game.day][slot]
        available = []
        for ref in data["referees"]:
            rid = ref["id"]
            if game.day in ref["unavailable_days"] or (game.day, slot) in ref["unavailable_slots"]:
                continue
            if (game.day, pos + 1, rid) in referee_fields:
                continue
            prev = referee_fields.get((game.day, pos - 1, rid))
            if prev is None or is_green(data["zones"], prev, game.field):
                available.append(rid)
        candidates[game.id] = (busy[game.day, pos], available)

    # Every substitution strictly decreases the sum of squared tournament loads.
    while True:
        changed = False
        for game in open_games:
            occupied, available = candidates[game.id]
            carriers = rows[game.id]["waterCarrierIds"]
            for index, donor in enumerate(carriers):
                receiver = min((rid for rid in available if rid not in occupied),
                               key=lambda rid: (counts[rid], rid), default=None)
                if receiver is None or counts[donor] < counts[receiver] + 2:
                    continue
                carriers[index] = receiver
                occupied.remove(donor)
                occupied.add(receiver)
                counts[donor] -= 1
                counts[receiver] += 1
                changed = True
        if not changed:
            return
