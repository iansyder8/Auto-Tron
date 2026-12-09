"""
finals.py — Gold-Medal / finals-day allocation.

On the finals day the tournament runs its medal matches. The director nominates a set of
FINALS REFEREE TEAMS (3 referees each) via the ``Referee Gold Medal Team``
column, ranked Team 1 (highest) … Team N. Allocation rules (agreed with the director):

  1. Rank the day's GOLD MEDAL matches by Game Total (highest first). Deal them
     to the teams in rank order — Team 1 gets the highest, Team 2 the 2nd, and
     so on (wrapping back to Team 1 if there are more gold matches than teams).
  2. Once every gold match is dealt, rank the remaining (non-gold) games by Game
     Total and deal the top ones to the teams in the same order — Team 1 the
     highest, Team 2 the 2nd, … (``nongold_rounds`` rounds, default 1).
  3. A finals-team referee ONLY referees games allocated to their team. They are
     removed from every other selection consideration, EXCEPT that a minimum
     2-slot break is kept between two games of the same team.
  4. Every other finals-day game is allocated to the NON-finals referees under
     the established rules (handled by the normal solver, which calls this
     module and then solves ``remaining_games``).

This module makes NO assumptions about which day is the finals day — the caller
passes it in. Ranking is purely by Game Total, per the director's instruction.
"""
import re
from collections import defaultdict

REFS_PER_TEAM = 3
FINALS_REST_SLOTS = 2      # minimum games' break between a team's own matches


# ─── detection ────────────────────────────────────────────────────────────────

def _team_ordinal(value):
    """Parse a Gold Medal Team cell into an integer rank. 'Team 1' -> 1,
    '2' -> 2, 'Team 03' -> 3. Returns None if no number is present."""
    if value is None:
        return None
    m = re.search(r"\d+", str(value))
    return int(m.group()) if m else None


def _gold_order(game):
    """Parse a game's 'Gold Medal Order' column into an int ('5' or 5.0 -> 5).
    Returns None if blank / non-numeric. This is the value a finals team's
    ordinal is matched against (Team N referees Gold Medal Order N)."""
    v = game.get("gold_medal_order")
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        return int(float(v))
    except (TypeError, ValueError):
        m = re.search(r"\d+", str(v))
        return int(m.group()) if m else None


def finals_teams(referees):
    """Return an ordered list of (ordinal, [ref dicts]) for every nominated
    finals team, sorted by ordinal ascending (Team 1 first = highest priority)."""
    groups = defaultdict(list)
    for r in referees:
        o = _team_ordinal(r.get("gold_medal_team"))
        if o is not None:
            groups[o].append(r)
    return [(o, groups[o]) for o in sorted(groups)]


def has_finals_teams(referees):
    return bool(finals_teams(referees))


def gold_days(data):
    """Days that contain at least one gold medal match (the finals day/s)."""
    return sorted({d for d, games in data.get("games", {}).items()
                   if any(_is_gold(g) for g in games)})


def _is_gold(game):
    gt = str(game.get("game_type") or "").strip().lower()
    if "gold" in gt and "medal" in gt:
        return True
    return bool(game.get("gold_medal_order"))


def _score(game):
    return game.get("game_total") or 0


# ─── allocation ───────────────────────────────────────────────────────────────

def _slot_index_map(day_games):
    slots = sorted({g.get("slot") for g in day_games if g.get("slot") is not None})
    return {s: i for i, s in enumerate(slots)}


def _break_ok(team_slots, slot_idx):
    """True if placing a game at slot_idx keeps the >=2-slot break vs the team's
    existing games."""
    return all(abs(slot_idx - s) > FINALS_REST_SLOTS for s in team_slots)


def allocate_finals(data, day, nongold_rounds=1):
    """Allocate the finals day.

    Returns dict:
        assignments      : fixed {ref, game, day, slot_idx, finals_team, gold}
        remaining_games  : day-`day` games left for the normal (non-finals) solve
        finals_ref_ids   : set of referee display names in any finals team
        report           : human-readable allocation summary lines
    """
    day_games = list(data["games"].get(day, []))
    teams = finals_teams(data["referees"])
    report = []

    if not teams:
        return {"assignments": [], "remaining_games": day_games,
                "finals_ref_ids": set(),
                "report": ["No finals teams nominated — finals day solved normally."]}

    slot_idx_of = _slot_index_map(day_games)
    finals_ref_ids = {r["display"] for _, refs in teams for r in refs}

    # Warn on malformed team sizes but proceed.
    for o, refs in teams:
        if len(refs) != REFS_PER_TEAM:
            report.append(f"  ! Team {o} has {len(refs)} referees "
                          f"(expected {REFS_PER_TEAM}): "
                          f"{', '.join(r['display'] for r in refs)}")

    gold = sorted([g for g in day_games if _is_gold(g)],
                  key=lambda g: (-_score(g), g.get("field") or 0))
    nongold = sorted([g for g in day_games if not _is_gold(g)],
                     key=lambda g: (-_score(g), g.get("field") or 0))

    team_slots = defaultdict(list)         # ordinal -> [slot_idx, ...]
    team_of = {o: refs for o, refs in teams}
    ordinals = [o for o, _ in teams]
    assignments = []
    taken = set()                          # id(game) allocated to a finals team

    def _place(game, ordinal, is_gold):
        si = slot_idx_of.get(game.get("slot"), 0)
        for r in team_of[ordinal]:
            assignments.append({"ref": r, "game": game, "day": day,
                                "slot_idx": si, "finals_team": ordinal,
                                "gold": is_gold})
        team_slots[ordinal].append(si)
        taken.add(id(game))

    # 1) Gold matches dealt by the game's "Gold Medal Order" column — the gold
    #    whose order EQUALS a team's ordinal goes to that team (director, 2026-07-24:
    #    "Referee Gold Medal Team N referees Gold Medal Order N"). This is an
    #    EXPLICIT pairing, NOT a game-total ranking (their order is deliberately not
    #    strictly by total). Any gold with a blank/unmatched order falls back to a
    #    game-total round-robin so a crew is never left off.
    n = len(ordinals)
    by_order = defaultdict(list)
    unordered = []
    for g in gold:
        o = _gold_order(g)
        if o is not None and o in team_of:
            by_order[o].append(g)
        else:
            unordered.append(g)

    report.append(f"Gold medal matches ({len(gold)}) → teams by Gold Medal Order "
                  f"column (Team N ⇒ order N):")
    for o in ordinals:
        for g in sorted(by_order.get(o, []),
                        key=lambda g: (-_score(g), g.get("field") or 0)):
            si = slot_idx_of.get(g.get("slot"), 0)
            if not _break_ok(team_slots[o], si):
                report.append(f"  ! Team {o} already has a game within the "
                              f"{FINALS_REST_SLOTS}-slot break of Gold Medal Order "
                              f"{o} (slot {si}); placed anyway to honour your order.")
            _place(g, o, True)
            report.append(f"  Team {o}: {g.get('division')} {g.get('game_type')} "
                          f"F{g.get('field')} (total {_score(g)}, order {o})")

    if unordered:
        report.append(f"  {len(unordered)} gold(s) had a blank/unmatched Gold "
                      f"Medal Order — dealt by game total:")
        unordered.sort(key=lambda g: (-_score(g), g.get("field") or 0))
        for k, g in enumerate(unordered):
            si = slot_idx_of.get(g.get("slot"), 0)
            start = k % n
            chosen = None
            for off in range(n):
                o = ordinals[(start + off) % n]
                if _break_ok(team_slots[o], si):
                    chosen = o
                    break
            if chosen is None:
                def _nearest(o):
                    return min((abs(si - s) for s in team_slots[o]), default=99)
                chosen = max(ordinals, key=lambda o: _nearest(o))
            _place(g, chosen, True)
            report.append(f"  Team {chosen}: {g.get('division')} "
                          f"{g.get('game_type')} F{g.get('field')} "
                          f"(total {_score(g)}, order n/a)")

    # 2) Remaining (non-gold) games, highest first, dealt in team order.
    dealt = 0
    for rnd in range(nongold_rounds):
        for ordinal in ordinals:
            # next highest non-gold this team can take within the break
            for g in nongold:
                if id(g) in taken:
                    continue
                si = slot_idx_of.get(g.get("slot"), 0)
                if not _break_ok(team_slots[ordinal], si):
                    continue
                _place(g, ordinal, False)
                report.append(f"Non-gold → Team {ordinal}: {g.get('division')} "
                              f"{g.get('game_type')} F{g.get('field')} "
                              f"(total {_score(g)})")
                dealt += 1
                break

    remaining_games = [g for g in day_games if id(g) not in taken]
    report.append(f"Finals teams took {len(taken)} game(s); "
                  f"{len(remaining_games)} left for non-finals referees.")
    return {"assignments": assignments, "remaining_games": remaining_games,
            "finals_ref_ids": finals_ref_ids, "report": report}
