"""
referee_solver.py — Greedy slot-by-slot assignment + improvement passes.

Public API:
    solve(data) -> list of assignment dicts
"""
import math
import random
import re
from collections import defaultdict, Counter


REFS_PER_GAME = 3
DAILY_SOFT_CAP = 3
DAILY_HARD_CAP = 4


def _daily_cap(ref, day=None):
    """Per-referee hard daily cap. Fully-available refs may reach DAILY_HARD_CAP
    (4) as a safety valve, but an AVAILABILITY-CAPPED ref (unavailable on one or
    more days) is held to the soft cap (3): they must not pack extra games into
    their available days to compensate for the days they miss (the director's rule).
    A Condition-Report "Restricted - reduce load" day lowers the cap further via
    ref["daily_cap_map"][day]."""
    base = DAILY_SOFT_CAP if ref.get("unavailable_days") else DAILY_HARD_CAP
    if day is not None:
        o = ref.get("daily_cap_map", {}).get(day)
        if o:
            return min(base, o)
    return base
REST_SLOTS = 2          # full slots off between appointments
TEAM_EXPOSURE_CAP = 3   # max times a ref sees any (division, side) — lifted from 2 (Avery 2026-08-10): frees strong refs for the re-weighted 20s games


# ─── helpers ────────────────────────────────────────────────────────────────

def _is_upgrade_group(ref, settings):
    """True if ref is in a low-game badge group (e.g. 3* or 4*)."""
    groups = settings.get("low_game_badge_groups", ["3*", "4*"])
    level = ref.get("badge_level")
    upgradeable = ref.get("upgrade_status", False)
    for g in groups:
        g = g.strip()
        if g.endswith("*"):
            try:
                target_level = int(g[:-1])
            except ValueError:
                continue
            if level == target_level and upgradeable:
                return True
    return False


def _team_keys(game):
    """Return the two (division, side) keys for a game."""
    div = game.get("division", "")
    t1 = (div, game.get("team1", "")) if game.get("team1") else None
    t2 = (div, game.get("team2", "")) if game.get("team2") else None
    return [k for k in (t1, t2) if k and k[1]]


_DIV_CANON = {"M35": "M30", "M55": "M50"}

def _canon_div(d):
    if d is None:
        return None
    d = str(d).strip().upper()
    return _DIV_CANON.get(d, d)


def _nation_of(team):
    """Nation code for a squad name (EYTC26 2026-08-14: the draw renamed sides
    to squad codes — ENG20, ENG20L, ENG18, ENGL, WAL18, IRE18, PRT18, FRA20,
    DRAGONS…). Conflicts are declared by NATION, so normalise:
      * strip a trailing digits(+L) squad suffix: ENG20 / ENG18 / ENG20L → ENG
      * strip a bare trailing L only when ≥3 letters remain: ENGL → ENG
        (but WAL / BEL stay intact)
      * explicit squad→nation aliases: DRAGONS → WAL, CYM → WAL, IRE → IRL."""
    t = str(team).strip().upper()
    base = re.sub(r"\d+L?$", "", t)
    if base.endswith("L") and len(base) > 3:
        base = base[:-1]
    return {"DRAGONS": "WAL", "CYM": "WAL", "IRE": "IRL"}.get(base, base)


def _conflict_hit(ref, game, kind):
    """True if this game involves a team the ref has a conflict of interest with.
    ``kind`` = 'hard' (never appoint) or 'soft' (prefer not to). A conflict is
    (division_or_None, nation): None division = the whole nation, any division.
    Team names are normalised to nations (see _nation_of) so squad codes like
    ENG20 still trip an ENG conflict."""
    conf = ref.get("conflicts_hard" if kind == "hard" else "conflicts_soft")
    if not conf:
        return False
    gdiv = _canon_div(game.get("division"))
    teams = set()
    for t in (game.get("team1"), game.get("team2")):
        if t:
            teams.add(str(t).strip().upper())
            teams.add(_nation_of(t))
    for cdiv, cnat in conf:
        if cnat in teams and (cdiv is None or cdiv == gdiv):
            return True
    return False


def _slot_number(slot_val):
    """Convert slot value to a comparable integer. Assumes slots come in order."""
    if slot_val is None:
        return 0
    if isinstance(slot_val, (int, float)):
        return int(slot_val)
    # Could be a time string like "09:00" — we'll use positional ordering instead
    return hash(str(slot_val))


def _build_slot_index(games):
    """Return ordered list of unique slot values, and {slot -> [games]}."""
    slot_to_games = defaultdict(list)
    seen = []
    for g in games:
        s = g["slot"]
        if s not in seen:
            seen.append(s)
        slot_to_games[s].append(g)
    return seen, slot_to_games


# ─── constraint checkers ────────────────────────────────────────────────────

def _slot_unavailable(ref, game):
    """True if ref is marked unavailable for this game's specific time slot
    (from the 'Ref Unavailable Games' tab). Blocks all pitches in that slot."""
    slots = ref.get("unavailable_slots")
    if not slots:
        return False
    return (game.get("day"), game.get("slot")) in slots


def _can_assign(ref, game, state, day, slot_idx, settings):
    """True if ref can take this game without violating any hard constraint."""
    rid = ref["display"]

    # Availability — never appoint a ref on a day they are not available,
    # nor on a specific time slot they've been marked out for.
    if day in ref.get("unavailable_days", ()):
        return False
    if _slot_unavailable(ref, game):
        return False

    # Hard conflict of interest — never referee a conflicted team's game
    if _conflict_hit(ref, game, "hard"):
        return False

    # Slot conflict
    if rid in state["slot_busy"].get((day, slot_idx), set()):
        return False

    # Rest: last game slot must be at least REST_SLOTS before this slot
    last = state["last_slot"].get((day, rid))
    if last is not None and (slot_idx - last) <= REST_SLOTS:
        return False

    # Daily cap (soft: prefer ≤3, hard: never >4; availability-capped refs ≤3)
    daily_count = state["daily"].get((day, rid), 0)
    if daily_count >= _daily_cap(ref, day):
        return False

    # No Games Above / No Games Below
    gt = game.get("game_total")
    if gt is not None:
        no_above = ref.get("no_above")
        no_below = ref.get("no_below")
        if no_above is not None and gt > no_above:
            return False
        if no_below is not None and gt < no_below:
            return False

    return True


def _would_exceed_team_cap(ref, game, state):
    """True if assigning ref to game would push any team exposure above cap.

    Counts the INCREMENT per key, not just presence: a same-team fixture
    (e.g. G15 WAL-WAL) adds TWO exposures of one key in a single assignment,
    so the post-assignment count must be checked, not the pre-count."""
    rid = ref["display"]
    inc = {}
    for tk in _team_keys(game):
        inc[tk] = inc.get(tk, 0) + 1
    for tk, n in inc.items():
        if state["team_exp"].get((rid, tk), 0) + n > TEAM_EXPOSURE_CAP:
            return True
    return False


# ─── state management ────────────────────────────────────────────────────────

import math as _math

# Division spread cap: mirrors validation.py — max(3, ceil(0.5 * n_games))
# With 8 games/ref fixed, cap = max(3, ceil(4)) = 4.
_DIV_CAP = 4


def _make_state(referees, days):
    return {
        "assignments":  [],          # list of {ref, game, day, slot_idx}
        "slot_busy":    defaultdict(set),   # (day, slot_idx) -> {rid, ...}
        "last_slot":    {},          # (day, rid) -> slot_idx of most recent game
        "daily":        defaultdict(int),   # (day, rid) -> count
        "total":        defaultdict(int),   # rid -> total games
        "team_exp":     defaultdict(int),   # (rid, (div, side)) -> count
        "div_count":    defaultdict(int),   # (rid, div) -> count  [for spread cap]
        "game_refs":    {},          # game_id -> [rid, ...]
        "ref_games":    defaultdict(list),  # rid -> [game_id, ...]
        "pair_base":    {},          # (rid_a, rid_b) sorted -> prior pairings (locked days)
    }


def _seed_history(state, history):
    """Pre-load carry-forward counters from completed/locked days. Only the
    tournament-wide counters are seeded (not slot-local daily/last_slot/slot_busy,
    which cannot collide across days)."""
    if not history:
        return
    for rid, n in history.get("total", {}).items():
        state["total"][rid] += n
    for k, n in history.get("team_exp", {}).items():
        state["team_exp"][k] += n
    for k, n in history.get("div_count", {}).items():
        state["div_count"][k] += n
    state["pair_base"] = dict(history.get("pair_base", {}))


def _assign(ref, game, day, slot_idx, state):
    rid = ref["display"]
    gid = id(game)

    state["assignments"].append({"ref": ref, "game": game, "day": day, "slot_idx": slot_idx})
    state["slot_busy"][(day, slot_idx)].add(rid)
    state["last_slot"][(day, rid)] = slot_idx
    state["daily"][(day, rid)] += 1
    state["total"][rid] += 1
    for tk in _team_keys(game):
        state["team_exp"][(rid, tk)] += 1
    div = game.get("division")
    if div:
        state["div_count"][(rid, div)] += 1
    state["game_refs"].setdefault(gid, []).append(rid)
    state["ref_games"][rid].append(gid)


def _unassign(ref, game, day, slot_idx, state):
    rid = ref["display"]
    gid = id(game)

    state["assignments"] = [
        a for a in state["assignments"]
        if not (a["ref"]["display"] == rid and id(a["game"]) == gid)
    ]
    state["slot_busy"][(day, slot_idx)].discard(rid)

    # Recalculate last_slot for this ref on this day
    slots_this_day = [
        a["slot_idx"] for a in state["assignments"]
        if a["ref"]["display"] == rid and a["day"] == day
    ]
    if slots_this_day:
        state["last_slot"][(day, rid)] = max(slots_this_day)
    else:
        state["last_slot"].pop((day, rid), None)

    state["daily"][(day, rid)] = max(0, state["daily"][(day, rid)] - 1)
    state["total"][rid] = max(0, state["total"][rid] - 1)
    for tk in _team_keys(game):
        key = (rid, tk)
        state["team_exp"][key] = max(0, state["team_exp"].get(key, 0) - 1)
    div = game.get("division")
    if div:
        state["div_count"][(rid, div)] = max(0, state["div_count"].get((rid, div), 0) - 1)
    if gid in state["game_refs"]:
        state["game_refs"][gid] = [r for r in state["game_refs"][gid] if r != rid]
    state["ref_games"][rid] = [g for g in state["ref_games"][rid] if g != gid]


# ─── greedy assignment ───────────────────────────────────────────────────────

def _greedy(referees, appointable_games, settings, days_order, history=None):
    """Slot-by-slot greedy assignment.

    ``history`` (optional) seeds the state's carry-forward counters with what
    already happened on locked/completed days — total games, team exposure,
    division spread and prior pairings — WITHOUT adding those games to
    ``state["assignments"]``. That way every remaining-day decision accounts for
    real history, but no improvement pass can ever move a completed-day game
    (they are invisible to the movement passes)."""
    state = _make_state(referees, days_order)
    _seed_history(state, history)
    max_var = settings.get("max_variation", 2)

    # Process each day in order
    for day in days_order:
        day_games = [g for g in appointable_games if g["day"] == day]
        slot_order, slot_to_games = _build_slot_index(day_games)

        for slot_idx, slot in enumerate(slot_order):
            games_in_slot = slot_to_games[slot]
            for game in games_in_slot:
                # Sort refs: prefer lower daily count, then lower total, then random
                def sort_key(r):
                    rid = r["display"]
                    # Soft conflict of interest: strongly deprioritise (only used if
                    # no unconflicted ref is available), but do not forbid.
                    soft = 1 if _conflict_hit(r, game, "soft") else 0
                    d_count = state["daily"].get((day, rid), 0)
                    t_count = state["total"].get(rid, 0)
                    team_penalty = sum(
                        state["team_exp"].get((rid, tk), 0) for tk in _team_keys(game)
                    )
                    return (soft, d_count, t_count, team_penalty, r.get("random_number") or 0)

                candidates = sorted(referees, key=sort_key)
                assigned = []
                for ref in candidates:
                    if len(assigned) == REFS_PER_GAME:
                        break
                    if not _can_assign(ref, game, state, day, slot_idx, settings):
                        continue
                    if _would_exceed_team_cap(ref, game, state):
                        continue
                    assigned.append(ref)
                    _assign(ref, game, day, slot_idx, state)

                # Fallback: relax team cap if needed
                if len(assigned) < REFS_PER_GAME:
                    for ref in candidates:
                        if len(assigned) == REFS_PER_GAME:
                            break
                        if ref in assigned:
                            continue
                        if _can_assign(ref, game, state, day, slot_idx, settings):
                            assigned.append(ref)
                            _assign(ref, game, day, slot_idx, state)

    return state


# ─── improvement passes ──────────────────────────────────────────────────────

def _active_refs(referees, state):
    """Refs with at least 1 assignment."""
    assigned_rids = {a["ref"]["display"] for a in state["assignments"]}
    return [r for r in referees if r["display"] in assigned_rids]


def _balance_workload(referees, state, settings, days):
    """Move games from over-loaded to under-loaded refs until spread ≤ max_variation."""
    max_var = settings.get("max_variation", 2)

    for _ in range(500):
        active = _active_refs(referees, state)
        if not active:
            break
        totals = {r["display"]: state["total"].get(r["display"], 0) for r in active}
        hi_val = max(totals.values())
        lo_val = min(totals.values())
        if hi_val - lo_val <= max_var:
            break

        hi_refs = [r for r in active if totals[r["display"]] == hi_val]
        lo_refs = [r for r in active if totals[r["display"]] == lo_val]

        moved = False
        for hi_ref in hi_refs:
            for lo_ref in lo_refs:
                # Try to find a game of hi_ref that lo_ref could take
                hi_assignments = [
                    a for a in state["assignments"]
                    if a["ref"]["display"] == hi_ref["display"]
                ]
                for a in hi_assignments:
                    game, day, slot_idx = a["game"], a["day"], a["slot_idx"]
                    # lo_ref must be able to take this slot
                    if not _can_assign_ignoring_already_assigned(lo_ref, game, day, slot_idx, state, settings):
                        continue
                    # Check team cap
                    _unassign(hi_ref, game, day, slot_idx, state)
                    if _would_exceed_team_cap(lo_ref, game, state):
                        _assign(hi_ref, game, day, slot_idx, state)
                        continue
                    _assign(lo_ref, game, day, slot_idx, state)
                    moved = True
                    break
                if moved:
                    break
            if moved:
                break

        if not moved:
            break


def _can_assign_ignoring_already_assigned(ref, game, day, slot_idx, state, settings):
    """Like _can_assign but used when ref is NOT yet in the slot (after unassign)."""
    rid = ref["display"]
    if day in ref.get("unavailable_days", ()):
        return False
    if _slot_unavailable(ref, game):
        return False
    if _conflict_hit(ref, game, "hard"):
        return False
    if rid in state["slot_busy"].get((day, slot_idx), set()):
        return False
    last = state["last_slot"].get((day, rid))
    if last is not None and (slot_idx - last) <= REST_SLOTS:
        return False
    daily_count = state["daily"].get((day, rid), 0)
    if daily_count >= _daily_cap(ref, day):
        return False
    gt = game.get("game_total")
    if gt is not None:
        no_above = ref.get("no_above")
        no_below = ref.get("no_below")
        if no_above is not None and gt > no_above:
            return False
        if no_below is not None and gt < no_below:
            return False
    return True


def _balance_daily(referees, state, settings, days):
    """
    Even out games across days for each ref.
    Move a game from a ref at their daily ceiling (3) to a ref light that day.
    GUARDED: never push any ref's total outside the max_variation band.
    """
    max_var = settings.get("max_variation", 2)

    for _ in range(300):
        active = _active_refs(referees, state)
        if not active:
            break
        totals = {r["display"]: state["total"].get(r["display"], 0) for r in active}
        lo_val = min(totals.values())
        hi_val = max(totals.values())

        moved = False
        for day in days:
            # Refs at daily ceiling on this day
            ceiling_refs = [
                r for r in active
                if state["daily"].get((day, r["display"]), 0) >= DAILY_SOFT_CAP
            ]
            # Refs with 0 or 1 games today that have room
            light_refs = [
                r for r in active
                if state["daily"].get((day, r["display"]), 0) < DAILY_SOFT_CAP - 1
                and state["daily"].get((day, r["display"]), 0) > 0  # has some games on other days
            ]

            for hi_ref in ceiling_refs:
                for lo_ref in light_refs:
                    rid_hi = hi_ref["display"]
                    rid_lo = lo_ref["display"]
                    # Guard: moving from hi would keep hi in band, lo stays in band
                    if totals[rid_hi] - 1 < lo_val:
                        continue
                    if totals[rid_lo] + 1 > hi_val:
                        continue

                    hi_day_assignments = [
                        a for a in state["assignments"]
                        if a["ref"]["display"] == rid_hi and a["day"] == day
                    ]
                    for a in hi_day_assignments:
                        game, slot_idx = a["game"], a["slot_idx"]
                        _unassign(hi_ref, game, day, slot_idx, state)
                        if not _would_exceed_team_cap(lo_ref, game, state) and \
                           _can_assign_ignoring_already_assigned(lo_ref, game, day, slot_idx, state, settings):
                            _assign(lo_ref, game, day, slot_idx, state)
                            # Update totals for next iteration
                            totals[rid_hi] -= 1
                            totals[rid_lo] += 1
                            moved = True
                            break
                        else:
                            _assign(hi_ref, game, day, slot_idx, state)

                    if moved:
                        break
                if moved:
                    break
            if moved:
                break

        if not moved:
            break


def _swap_no_worse_staffing(ref_a, game_a, ref_b, game_b, state):
    """True if swapping ref_a↔ref_b does not worsen EITHER game's under-staffing
    (crew Total-Score sum vs its Game Total). Over-staffing is fine."""
    sa = ref_a.get("total_score") or 0
    sb = ref_b.get("total_score") or 0
    d = sb - sa                      # game_a gains d, game_b loses d
    for game, delta in ((game_a, d), (game_b, -d)):
        gt = game.get("game_total") or 0
        cur = sum((x["ref"].get("total_score") or 0) for x in state["assignments"]
                  if id(x["game"]) == id(game))
        new = cur + delta
        if max(0.0, gt - new) > max(0.0, gt - cur) + 1e-9:
            return False
    return True


def _pass_n_diversify_crews(referees, games, state, settings, days):
    """Broaden referees' experience by mixing badge levels within a crew: where a
    game's three referees are all the SAME badge level, try a same-slot swap that
    brings in a differently-graded referee. Only accepted when it doesn't worsen
    either game's staffing and doesn't make the OTHER game single-level; every hard
    rule (availability, conflicts, No-Above/Below, rest, team/division caps) is
    enforced by _try_same_slot_swap. Games at the extremes (very high/low Game
    Total) can't mix without under-staffing, so they naturally stay as they are."""
    lvl = lambda a: (a["ref"].get("badge_level") or 3)
    for _ in range(600):
        by_slot = defaultdict(list)
        game_refs = defaultdict(list)
        for a in state["assignments"]:
            if a["day"] not in days:
                continue
            by_slot[(a["day"], a["slot_idx"])].append(a)
            game_refs[id(a["game"])].append(a)
        moved = False
        for (day, slot), assigns in sorted(by_slot.items()):
            games_here = defaultdict(list)
            for a in assigns:
                games_here[id(a["game"])].append(a)
            homogeneous = sorted(
                (gid for gid, al in games_here.items()
                 if len(al) == 3 and len({lvl(x) for x in al}) == 1),
                key=lambda g: -(games_here[g][0]["game"].get("game_total") or 0))
            for gid in homogeneous:
                al = games_here[gid]
                L = lvl(al[0])
                done = False
                for a in sorted(al, key=lambda x: x["ref"]["display"]):
                    for cb in sorted(assigns, key=lambda x: x["ref"]["display"]):
                        if id(cb["game"]) == gid or lvl(cb) == L:
                            continue
                        # Don't make cb's game single-level after it receives L.
                        others = {lvl(x) for x in game_refs[id(cb["game"])]
                                  if x["ref"]["display"] != cb["ref"]["display"]}
                        if others | {L} == {L}:
                            continue
                        if not _swap_no_worse_staffing(a["ref"], a["game"],
                                                       cb["ref"], cb["game"], state):
                            continue
                        if _try_same_slot_swap(a["ref"], cb["ref"], a["game"],
                                               cb["game"], day, slot, state):
                            moved = done = True
                            break
                    if done:
                        break
                if moved:
                    break
            if moved:
                break
        if not moved:
            break


EXPERIENCED_LEVEL = 4   # badge_level >= this counts as an "experienced" referee


def _pass_o_experience_spread(referees, games, state, settings, days):
    """Spread experienced referees across the lower-tier games in each slot so
    developing crews get a senior to run with — instead of seniors stacking on
    one low-value game while another crew is all-junior.

    Policy (the director's choice — "protect premier, spread rest"): crews on premier /
    Open-grade games (game_total >= STAFFING_BIG_THRESHOLD) are NEVER touched.
    Among the remaining lower-tier games in a slot, move one experienced referee
    (badge_level >= EXPERIENCED_LEVEL) from a crew that holds 2+ of them onto a
    crew that has none, swapping back a non-experienced referee — giving that
    developing crew a mentor and thinning the stack. Every hard rule is enforced
    by _try_same_slot_swap and staffing is never worsened
    (_swap_no_worse_staffing). Best-effort: if seniors outnumber the junior crews
    that can legally receive one, some crews keep two — the loop stops when no
    improving swap remains. Disable via the 'Experience Spread' scheduler setting.
    """
    if not settings.get("experience_spread", True):
        return
    lvl = lambda a: (a["ref"].get("badge_level") or 3)
    is_exp = lambda a: lvl(a) >= EXPERIENCED_LEVEL
    # Don't move referees the coaching plan observes (rankable, upgrade '*', or
    # enhanced): coaches are placed to watch them, and scattering them across
    # every slot forces coaches into over-long consecutive runs. Mentoring only
    # needs the un-observed seniors as the movers, so coaching is left intact.
    # By default we spread ALL seniors (director: push diversity harder), including
    # coaching-observed ones. Set 'Protect Observed Refs' = Yes in Scheduler
    # Settings to hold rankable/upgrade/enhanced refs in place (gentler, fewer
    # coach 5-in-a-row runs but noticeably less mixing).
    _protect = settings.get("spread_protect_observed", False)
    observed = lambda a: bool(_protect and (
                              a["ref"].get("rankable") or a["ref"].get("rank_days")
                              or a["ref"].get("upgrade_status")
                              or a["ref"].get("enhanced")))
    BIG = STAFFING_BIG_THRESHOLD
    # Every accepted swap moves one experienced ref from a crew holding 2+ onto a
    # crew holding 0, so the count of "excess" seniors strictly drops each time —
    # the loop terminates well before this safety cap.
    for _ in range(2000):
        by_game = defaultdict(list)
        for a in state["assignments"]:
            if a["day"] in days:
                by_game[id(a["game"])].append(a)
        day_crews = defaultdict(list)   # day -> [(gid, crew)]
        for gid, al in by_game.items():
            if len(al) == 3:
                day_crews[al[0]["day"]].append((gid, al))
        moved = False
        for day in sorted(day_crews):
            # Lower-tier games only — premier / high-value crews are protected.
            lower = {gid: al for gid, al in day_crews[day]
                     if (al[0]["game"].get("game_total") or 0) < BIG}
            if len(lower) < 2:
                continue
            exp_count = {gid: sum(1 for x in al if is_exp(x)) for gid, al in lower.items()}
            crewsum = {gid: sum((x["ref"].get("total_score") or 0) for x in al)
                       for gid, al in lower.items()}
            # Donors: most-stacked first, then lowest Game Total (shed there first).
            donors = sorted((gid for gid, c in exp_count.items() if c >= 2),
                            key=lambda g: (-exp_count[g],
                                           lower[g][0]["game"].get("game_total") or 0))
            # Recipients: crews with no experienced ref; most-junior crews first.
            recips = sorted((gid for gid, c in exp_count.items() if c == 0),
                            key=lambda g: (max(lvl(x) for x in lower[g]),
                                           lower[g][0]["game"].get("game_total") or 0))
            if not donors or not recips:
                continue
            done = False
            for dg in donors:
                dal = lower[dg]
                dgt = dal[0]["game"].get("game_total") or 0
                # Move the lowest-scoring experienced ref (donor keeps its best);
                # never move a coaching-observed ref (protects coaching coverage).
                d_exps = sorted((x for x in dal if is_exp(x) and not observed(x)),
                                key=lambda x: ((x["ref"].get("total_score") or 0),
                                               x["ref"]["display"]))
                if not d_exps:
                    continue
                for rg in recips:
                    # Send back the recipient's highest non-experienced ref, so its
                    # most-junior referees stay to learn from the incoming mentor;
                    # skip observed refs so coaching coverage is undisturbed.
                    r_devs = sorted((x for x in lower[rg]
                                     if not is_exp(x) and not observed(x)),
                                    key=lambda x: (-lvl(x), x["ref"]["display"]))
                    for ea in d_exps:
                        s_ea = ea["ref"].get("total_score") or 0
                        for eb in r_devs:
                            s_eb = eb["ref"].get("total_score") or 0
                            # Don't leave the donor game more under-staffed than it
                            # was (recipient only gains strength, so it's always safe).
                            new = crewsum[dg] - s_ea + s_eb
                            if max(0.0, dgt - new) > max(0.0, dgt - crewsum[dg]) + 1e-9:
                                continue
                            da, sa = ea["day"], ea["slot_idx"]
                            db, sb = eb["day"], eb["slot_idx"]
                            if (da, sa) == (db, sb):
                                ok = _try_same_slot_swap(ea["ref"], eb["ref"],
                                                         ea["game"], eb["game"],
                                                         da, sa, state)
                            else:
                                ok = _try_cross_slot_swap(ea["ref"], ea["game"], da, sa,
                                                          eb["ref"], eb["game"], db, sb,
                                                          state)
                            if ok:
                                moved = done = True
                                break
                        if done:
                            break
                    if done:
                        break
                if done:
                    break
            if moved:
                break
        if not moved:
            break


def _same_slot_improve(referees, appointable_games, state, settings, days):
    """
    Same-slot swaps — preserve workload, rest, and daily counts automatically.
    Sub-passes in order:
      a) upgradeable daily low-game
      b) division spread
      c) team exposure (with central guard)
      d) repeated pairings
      e) cohort co-level balance (±20% of cohort mean)
      d) repeated pairings again — cleans up any new pairings from pass e
    """
    _pass_a_upgrade_low_game(referees, appointable_games, state, settings, days)
    _pass_b_division_spread(referees, appointable_games, state, settings, days)
    _pass_c_team_exposure(referees, appointable_games, state, settings, days)
    _pass_d_repeated_pairings(referees, appointable_games, state, settings, days)
    _pass_e_cohort_balance(referees, appointable_games, state, settings, days)
    _pass_d_repeated_pairings(referees, appointable_games, state, settings, days)
    # Staffing: over-staffing is fine, under-staffing is not.
    _pass_f_staffing(referees, appointable_games, state, settings, days)
    # Clean up any repeated pairings the staffing swaps introduced, but never at
    # the cost of an Open's staffing.
    _pass_g_reduce_pairings(referees, appointable_games, state, settings, days)
    # Higher-score referees on higher-value games: fix same-slot inversions where
    # a bigger game holds a lower-score ref than a smaller game beside it.
    _pass_k_higher_on_higher(referees, appointable_games, state, settings, days)
    # Steer Level-5 referees onto their preferred Open division via cross-slot
    # moves (same-slot alone can't — the right Open is rarely in the same slot).
    # Guarded so it never worsens an Open's staffing or creates a 3+ pairing.
    _pass_i_cross_slot_preference(referees, appointable_games, state, settings, days)
    # Share each group's preferred-division games evenly across its referees
    # (e.g. MO games spread across all Level-5 Open refs, not piled on a few).
    _pass_j_balance_preferred_division(referees, appointable_games, state, settings, days)
    # Balance the upgradeable cohorts: even Open-section exposure, and an even
    # spread of partner grades, within each upgrade level (2*/3*/4*).
    _pass_l_upgradeable_open_balance(referees, appointable_games, state, settings, days)
    _pass_m_upgradeable_buddy_balance(referees, appointable_games, state, settings, days)
    # Broaden referee experience: break up single-badge-level crews where staffing
    # allows, so referees work alongside a mix of grades.
    _pass_n_diversify_crews(referees, appointable_games, state, settings, days)
    # Final pairing sweep in case the cross-slot / diversify moves left anything at 3+.
    _pass_g_reduce_pairings(referees, appointable_games, state, settings, days)
    # Spread experienced referees off stacked low-value crews onto all-junior crews
    # (mentoring), protecting premier/Open crews.
    _pass_o_experience_spread(referees, appointable_games, state, settings, days)
    # Promote idle strong referees onto still-under-staffed games (reaches refs that
    # same-slot swaps cannot, e.g. thin days like Day 1). Runs LAST so no later pass
    # can rearrange refs into a rest violation; workload-safe (only moves a game from
    # a busier ref to a less-busy one) and strictly rest-guarded.
    _n_promoted = _pass_promote_free_to_understaffed(
        referees, appointable_games, state, settings, days)
    if _n_promoted:
        print(f"Staffing (promote idle refs): {_n_promoted} promotion(s) onto "
              f"under-staffed games")


UPGRADE_OPEN_SET = {"MO", "WO", "XO", "X30", "W27"}   # "Open section" for upgrade balance


def _upgrade_cohorts(referees):
    """{badge_level: set(display)} for upgrade-status referees, level ≥2 members."""
    coh = defaultdict(set)
    for r in referees:
        if r.get("upgrade_status"):
            coh[r.get("badge_level")].add(r["display"])
    return {lev: ids for lev, ids in coh.items() if len(ids) >= 2}


def _swap_guard(oa, ua, game_score, pair):
    """Shared guard for cohort-balancing cross-slot swaps: never worsen a top
    Open (≥70) and never create a 3+ pairing."""
    s_o = oa["ref"].get("total_score") or 0
    s_u = ua["ref"].get("total_score") or 0
    for g, delta in ((oa["game"], s_u - s_o), (ua["game"], s_o - s_u)):
        gt = g.get("game_total") or 0
        if gt >= STAFFING_BIG_THRESHOLD:
            cur = game_score[id(g)]
            if max(0, gt - (cur + delta)) - max(0, gt - cur) > 0:
                return False
    return True   # pairing checked by caller with formed-pairs


def _pass_l_upgradeable_open_balance(referees, games, state, settings, days):
    """Even out Open-section (MO/WO/XO/X30/W27) games across each upgrade cohort
    (2*/3*/4*). Moves an Open-section game from an over-served cohort member to an
    under-served one via a guarded cross-slot swap. Deterministic ordering."""
    for lev, grp_ids in sorted(_upgrade_cohorts(referees).items(),
                               key=lambda kv: kv[0] or 0):
        for _ in range(400):
            by_ref = defaultdict(list)
            cnt = {rid: 0 for rid in grp_ids}
            game_refs = defaultdict(list)
            for a in state["assignments"]:
                game_refs[id(a["game"])].append(a)
                rid = a["ref"]["display"]
                if rid in grp_ids:
                    by_ref[rid].append(a)
                    if a["game"].get("division") in UPGRADE_OPEN_SET:
                        cnt[rid] += 1
            game_score = {gid: sum((x["ref"].get("total_score") or 0) for x in al)
                          for gid, al in game_refs.items()}
            pair = defaultdict(int)
            for gid, al in game_refs.items():
                rids = sorted(x["ref"]["display"] for x in al)
                for i in range(len(rids)):
                    for j in range(i + 1, len(rids)):
                        pair[(rids[i], rids[j])] += 1
            mx, mn = max(cnt.values()), min(cnt.values())
            if mx - mn <= 1:
                break
            over = sorted(r for r in grp_ids if cnt[r] >= mx)
            under = sorted(r for r in grp_ids if cnt[r] <= mn)
            moved = False
            for orid in over:
                o_games = sorted((a for a in by_ref[orid]
                                  if a["game"].get("division") in UPGRADE_OPEN_SET),
                                 key=lambda a: (a["day"], a["slot_idx"]))
                for oa in o_games:
                    for urid in under:
                        if cnt[urid] >= cnt[orid] - 1:
                            continue
                        for ua in sorted(by_ref[urid],
                                         key=lambda a: (a["day"], a["slot_idx"])):
                            if ua["game"].get("division") in UPGRADE_OPEN_SET:
                                continue
                            if not _swap_guard(oa, ua, game_score, pair):
                                continue
                            o_other = [x["ref"]["display"] for x in game_refs[id(oa["game"])]
                                       if x["ref"]["display"] != orid]
                            u_other = [x["ref"]["display"] for x in game_refs[id(ua["game"])]
                                       if x["ref"]["display"] != urid]
                            formed = ([tuple(sorted((urid, r))) for r in o_other]
                                      + [tuple(sorted((orid, r))) for r in u_other])
                            if any(pair.get(fp, 0) >= 2 for fp in formed):
                                continue
                            if _try_cross_slot_swap(
                                    oa["ref"], oa["game"], oa["day"], oa["slot_idx"],
                                    ua["ref"], ua["game"], ua["day"], ua["slot_idx"],
                                    state):
                                moved = True
                                break
                        if moved:
                            break
                    if moved:
                        break
                if moved:
                    break
            if not moved:
                break


def _pass_m_upgradeable_buddy_balance(referees, games, state, settings, days):
    """Give each upgradeable referee an even spread of partner grades within its
    upgrade cohort. Measures each member's partner-level distribution and, where
    one member is heavy on a level another is light on, swaps a co-referee of that
    level between their games. Guarded (top Opens + pairings); deterministic."""
    score = {r["display"]: r for r in referees}

    for lev, grp_ids in sorted(_upgrade_cohorts(referees).items(),
                               key=lambda kv: kv[0] or 0):
        for _ in range(600):
            game_refs = defaultdict(list)
            ref_game = {}
            for a in state["assignments"]:
                game_refs[id(a["game"])].append(a)
            # partner-level histogram per cohort member
            hist = {rid: Counter() for rid in grp_ids}
            member_games = defaultdict(list)
            for gid, al in game_refs.items():
                rids = [x["ref"]["display"] for x in al]
                for a in al:
                    rid = a["ref"]["display"]
                    if rid in grp_ids:
                        member_games[rid].append(a)
                        for x in al:
                            if x["ref"]["display"] != rid:
                                hist[rid][x["ref"].get("badge_level")] += 1
            game_score = {gid: sum((x["ref"].get("total_score") or 0) for x in al)
                          for gid, al in game_refs.items()}
            pair = defaultdict(int)
            for gid, al in game_refs.items():
                rids = sorted(x["ref"]["display"] for x in al)
                for i in range(len(rids)):
                    for j in range(i + 1, len(rids)):
                        pair[(rids[i], rids[j])] += 1

            # Find the worst imbalance on any level L: a member "rich" in L and one
            # "poor" in L (difference ≥ 2), then move an L-partner from rich to poor.
            best = None   # (gap, level, rich, poor)
            for L in (1, 2, 3, 4, 5):
                counts = {rid: hist[rid][L] for rid in grp_ids}
                hi = max(counts.values()); lo = min(counts.values())
                if hi - lo >= 2 and (best is None or hi - lo > best[0]):
                    rich = sorted(r for r in grp_ids if counts[r] == hi)[0]
                    poor = sorted(r for r in grp_ids if counts[r] == lo)[0]
                    best = (hi - lo, L, rich, poor)
            if best is None:
                break
            _, L, rich, poor = best

            # Move an L-grade partner from a game the RICH member is on to a game
            # the POOR member is on (cross-slot swap with a non-L partner there),
            # raising poor's L-count and lowering rich's. Partners are non-cohort
            # referees; guarded (top Opens + pairings + all hard constraints).
            moved = False
            for ga in sorted(member_games[rich], key=lambda a: (a["day"], a["slot_idx"])):
                partners = [x for x in game_refs[id(ga["game"])]
                            if x["ref"]["display"] != rich
                            and x["ref"].get("badge_level") == L
                            and x["ref"]["display"] not in grp_ids]
                for pa in partners:
                    for gb in sorted(member_games[poor], key=lambda a: (a["day"], a["slot_idx"])):
                        if id(ga["game"]) == id(gb["game"]):
                            continue
                        # already has this partner-level? still fine to add; skip if
                        # the L-partner is already on poor's game
                        if any(x["ref"]["display"] == pa["ref"]["display"]
                               for x in game_refs[id(gb["game"])]):
                            continue
                        subs = [x for x in game_refs[id(gb["game"])]
                                if x["ref"]["display"] != poor
                                and x["ref"].get("badge_level") != L
                                and x["ref"]["display"] not in grp_ids]
                        for sa in subs:
                            if not _swap_guard(pa, sa, game_score, pair):
                                continue
                            pr, sr = pa["ref"]["display"], sa["ref"]["display"]
                            ga_other = [x["ref"]["display"] for x in game_refs[id(ga["game"])]
                                        if x["ref"]["display"] != pr]
                            gb_other = [x["ref"]["display"] for x in game_refs[id(gb["game"])]
                                        if x["ref"]["display"] != sr]
                            formed = ([tuple(sorted((sr, r))) for r in ga_other]
                                      + [tuple(sorted((pr, r))) for r in gb_other])
                            if any(pair.get(fp, 0) >= 2 for fp in formed):
                                continue
                            # cross-slot: pa (on ga) <-> sa (on gb)
                            if _try_cross_slot_swap(
                                    pa["ref"], ga["game"], ga["day"], ga["slot_idx"],
                                    sa["ref"], gb["game"], gb["day"], gb["slot_idx"],
                                    state):
                                moved = True
                                break
                        if moved:
                            break
                    if moved:
                        break
                if moved:
                    break
            if not moved:
                break


HIGHER_ON_HIGHER_MIN = 40  # minimum (game-gap × score-gap) worth fixing; fixes the
                           # material mismatches without over-clustering coaching load


HIGHER_ON_HIGHER_MIN = 40  # minimum (game-gap × score-gap) worth fixing; fixes the
                           # material mismatches without over-clustering coaching load


def _pass_k_higher_on_higher(referees, games, state, settings, days):
    """Prefer higher-score referees on higher-value games. Within each slot, if a
    bigger-total game holds a lower-score referee than a smaller-total game beside
    it, swap them so quality tracks game value. Same-slot swaps only (preserves
    workload/rest/daily); guarded to never worsen an Open or make a 3+ pairing.
    Biggest score×value mismatch fixed first; deterministic."""
    for _ in range(2000):
        by_slot = defaultdict(list)
        game_refs = defaultdict(list)
        for a in state["assignments"]:
            by_slot[(a["day"], a["slot_idx"])].append(a)
            game_refs[id(a["game"])].append(a)
        game_score = {gid: sum((x["ref"].get("total_score") or 0) for x in al)
                      for gid, al in game_refs.items()}
        pair = defaultdict(int)
        for gid, al in game_refs.items():
            rids = sorted(x["ref"]["display"] for x in al)
            for i in range(len(rids)):
                for j in range(i + 1, len(rids)):
                    pair[(rids[i], rids[j])] += 1

        candidates = []
        for key in sorted(by_slot):
            al = by_slot[key]
            for ai in al:                       # ai = ref currently on the bigger game
                for aj in al:                   # aj = ref currently on the smaller game
                    if id(ai["game"]) == id(aj["game"]):
                        continue
                    ta = ai["game"].get("game_total") or 0
                    tb = aj["game"].get("game_total") or 0
                    sa = ai["ref"].get("total_score") or 0
                    sb = aj["ref"].get("total_score") or 0
                    if not (ta > tb and sa < sb):
                        continue                 # not an inversion
                    improve = (ta - tb) * (sb - sa)
                    if improve < HIGHER_ON_HIGHER_MIN:
                        continue                 # ignore marginal inversions
                    ok = True
                    for g, delta in ((ai["game"], sb - sa), (aj["game"], sa - sb)):
                        gt = g.get("game_total") or 0
                        if gt >= STAFFING_BIG_THRESHOLD:
                            cur = game_score[id(g)]
                            if max(0, gt - (cur + delta)) - max(0, gt - cur) > 0:
                                ok = False
                    if not ok:
                        continue
                    a_rid, b_rid = ai["ref"]["display"], aj["ref"]["display"]
                    a_other = [x["ref"]["display"] for x in game_refs[id(ai["game"])]
                               if x["ref"]["display"] != a_rid]
                    b_other = [x["ref"]["display"] for x in game_refs[id(aj["game"])]
                               if x["ref"]["display"] != b_rid]
                    formed = ([tuple(sorted((b_rid, r))) for r in a_other]
                              + [tuple(sorted((a_rid, r))) for r in b_other])
                    if any(pair.get(fp, 0) >= 2 for fp in formed):
                        continue
                    candidates.append((improve, a_rid, b_rid, ai, aj, key))

        candidates.sort(key=lambda c: (-c[0], c[1], c[2]))
        applied = False
        for _imp, _a, _b, ai, aj, key in candidates:
            if _try_same_slot_swap(ai["ref"], aj["ref"], ai["game"], aj["game"],
                                   key[0], key[1], state):
                applied = True
                break
        if not applied:
            break


def _pass_j_balance_preferred_division(referees, games, state, settings, days):
    """Even out each top group's PREFERRED Open division across its referees, so
    e.g. the 27 MO games are shared among all Level-5 Open refs rather than piled
    onto a few. Moves a preferred-division game from an over-served group member
    to an under-served one via a cross-slot swap. The swap is preference-neutral
    (both refs are in the same group), and guarded so it never worsens an Open's
    staffing or creates a 3+ pairing. Deterministic ordering."""
    # For each top group, balance EACH Open division across its members (in the
    # group's preference order, so the leaned-to division is evened out first).
    groups = [("", ["MO", "WO", "XO"]),    # Level-5 Open
              ("S", ["WO", "XO", "MO"])]   # Level-5 Senior
    plan = [(so, pref_div) for so, divs in groups for pref_div in divs]
    for so, pref_div in plan:
        grp_ids = {r["display"] for r in referees
                   if r.get("badge_level") == 5 and r.get("senior_or_open") == so}
        if len(grp_ids) < 2:
            continue
        for _ in range(400):
            by_ref = defaultdict(list)
            cnt = {rid: 0 for rid in grp_ids}
            game_refs = defaultdict(list)
            for a in state["assignments"]:
                game_refs[id(a["game"])].append(a)
                rid = a["ref"]["display"]
                if rid in grp_ids:
                    by_ref[rid].append(a)
                    if a["game"].get("division") == pref_div:
                        cnt[rid] += 1
            game_score = {gid: sum((x["ref"].get("total_score") or 0) for x in al)
                          for gid, al in game_refs.items()}
            pair = defaultdict(int)
            for gid, al in game_refs.items():
                rids = sorted(x["ref"]["display"] for x in al)
                for i in range(len(rids)):
                    for j in range(i + 1, len(rids)):
                        pair[(rids[i], rids[j])] += 1

            mx, mn = max(cnt.values()), min(cnt.values())
            if mx - mn <= 1:
                break                       # already even
            over = sorted(r for r in grp_ids if cnt[r] >= mx)
            under = sorted(r for r in grp_ids if cnt[r] <= mn)

            def _guard(oa, ua):
                # oa (over ref on pref_div) <-> ua (under ref on their game)
                s_o = oa["ref"].get("total_score") or 0
                s_u = ua["ref"].get("total_score") or 0
                for g, delta in ((oa["game"], s_u - s_o), (ua["game"], s_o - s_u)):
                    gt = g.get("game_total") or 0
                    if gt >= STAFFING_BIG_THRESHOLD:
                        cur = game_score[id(g)]
                        if max(0, gt - (cur + delta)) - max(0, gt - cur) > 0:
                            return False
                o_other = [x["ref"]["display"] for x in game_refs[id(oa["game"])]
                           if x["ref"]["display"] != oa["ref"]["display"]]
                u_other = [x["ref"]["display"] for x in game_refs[id(ua["game"])]
                           if x["ref"]["display"] != ua["ref"]["display"]]
                formed = ([tuple(sorted((ua["ref"]["display"], r))) for r in o_other]
                          + [tuple(sorted((oa["ref"]["display"], r))) for r in u_other])
                return not any(pair.get(fp, 0) >= 2 for fp in formed)

            moved = False
            for orid in over:
                o_games = sorted((a for a in by_ref[orid]
                                  if a["game"].get("division") == pref_div),
                                 key=lambda a: (a["day"], a["slot_idx"]))
                for oa in o_games:
                    for urid in under:
                        if cnt[urid] >= cnt[orid] - 1:
                            continue
                        for ua in sorted(by_ref[urid],
                                         key=lambda a: (a["day"], a["slot_idx"])):
                            if ua["game"].get("division") == pref_div:
                                continue
                            if not _guard(oa, ua):
                                continue
                            if _try_cross_slot_swap(
                                    oa["ref"], oa["game"], oa["day"], oa["slot_idx"],
                                    ua["ref"], ua["game"], ua["day"], ua["slot_idx"],
                                    state):
                                moved = True
                                break
                        if moved:
                            break
                    if moved:
                        break
                if moved:
                    break
            if not moved:
                break


def _open_pref(ref, division):
    """Preference (higher = better) for putting a top referee on an Open division.
    Level-5 Open ('5')   → MO > WO > XO.
    Level-5 Senior ('5S')→ WO > XO > MO.
    All other referees have no division preference (0)."""
    if ref.get("badge_level") == 5:
        so = ref.get("senior_or_open")
        if so == "":       # Open Level 5
            return {"MO": 3, "WO": 2, "XO": 1}.get(division, 0)
        if so == "S":      # Senior Level 5
            return {"WO": 3, "XO": 2, "MO": 1}.get(division, 0)
    return 0


def _ref_day_slots(rid, day, state):
    """Slot indices this referee currently works on this day (from live state)."""
    return {a["slot_idx"] for a in state["assignments"]
            if a["ref"]["display"] == rid and a["day"] == day}


def _can_place_full(ref, game, day, slot, state):
    """Feasibility of placing ref on game at (day, slot), checking the FULL rest
    rule against every game the ref already has that day (needed for cross-slot
    inserts, unlike the greedy which only compares to the previous slot)."""
    rid = ref["display"]
    if rid in state["slot_busy"].get((day, slot), set()):
        return False
    for s in _ref_day_slots(rid, day, state):
        if abs(slot - s) <= REST_SLOTS:
            return False
    if state["daily"].get((day, rid), 0) >= DAILY_SOFT_CAP:
        return False
    if not _respects_limits(ref, game):
        return False
    return True


def _try_cross_slot_swap(ref_a, ga, da, sa, ref_b, gb, db, sb, state):
    """Swap ref_a (on ga at day da / slot sa) with ref_b (on gb at db / sb),
    across different slots. Preserves every referee hard constraint (rest, daily,
    slot conflict, No-Above/Below, team exposure, division cap) and keeps each
    referee's total game count. Returns True if applied."""
    if ref_a["display"] == ref_b["display"] or (da, sa) == (db, sb):
        return False
    _unassign(ref_a, ga, da, sa, state)
    _unassign(ref_b, gb, db, sb, state)

    ra, rb = ref_a["display"], ref_b["display"]
    div_a, div_b = ga.get("division"), gb.get("division")
    ok = (_can_place_full(ref_a, gb, db, sb, state)
          and _can_place_full(ref_b, ga, da, sa, state)
          and not _would_exceed_team_cap(ref_a, gb, state)
          and not _would_exceed_team_cap(ref_b, ga, state))
    if ok and div_b and div_b != div_a:
        ok = state["div_count"].get((ra, div_b), 0) + 1 <= _DIV_CAP
    if ok and div_a and div_a != div_b:
        ok = state["div_count"].get((rb, div_a), 0) + 1 <= _DIV_CAP

    if ok:
        _assign(ref_a, gb, db, sb, state)
        _assign(ref_b, ga, da, sa, state)
        return True
    # revert
    _assign(ref_a, ga, da, sa, state)
    _assign(ref_b, gb, db, sb, state)
    return False


def _pass_i_cross_slot_preference(referees, games, state, settings, days):
    """Cross-slot moves to steer Level-5 referees onto their preferred Open
    division (5 → MO>WO>XO, 5S → WO>XO>MO). Guarded so a move never worsens an
    Open's staffing or creates a 3+ pairing. Deterministic ordering throughout."""
    OPEN = {"MO", "WO", "XO"}
    top = sorted((r for r in referees if _open_pref(r, "MO") or _open_pref(r, "WO")),
                 key=lambda r: r["display"])

    for _ in range(600):
        # live indices
        assigns = state["assignments"]
        game_refs = defaultdict(list)
        by_game_key = {}
        for a in assigns:
            game_refs[id(a["game"])].append(a)
            by_game_key[id(a["game"])] = a
        pair = defaultdict(int)
        game_score = {}
        for gid, al in game_refs.items():
            game_score[gid] = sum((x["ref"].get("total_score") or 0) for x in al)
            rids = sorted(x["ref"]["display"] for x in al)
            for i in range(len(rids)):
                for j in range(i + 1, len(rids)):
                    pair[(rids[i], rids[j])] += 1
        # open games by division
        open_games = []
        for a in assigns:
            if a["game"].get("division") in OPEN:
                open_games.append(a)

        def _opens_ok(g_from, g_to, s_ref, s_rb):
            # g_from loses s_ref, gains s_rb; g_to loses s_rb, gains s_ref
            for g, delta in ((g_from, s_rb - s_ref), (g_to, s_ref - s_rb)):
                gt = g.get("game_total") or 0
                if gt >= STAFFING_BIG_THRESHOLD:
                    cur = game_score[id(g)]
                    new = cur + delta
                    if max(0, gt - new) - max(0, gt - cur) > 0:
                        return False
            return True

        candidates = []   # (gain, rid, rb_rid, a_top, a_target)
        for ref in top:
            rid = ref["display"]
            my = sorted((a for a in assigns if a["ref"]["display"] == rid),
                        key=lambda a: (a["day"], a["slot_idx"]))
            for a_top in my:
                cur_div = a_top["game"].get("division")
                # Preference, not restriction: only REORDER among the Open games
                # the referee already does — never pull them off a non-Open game
                # onto an Open (that would over-concentrate them on the Opens).
                if cur_div not in OPEN:
                    continue
                cur_pref = _open_pref(ref, cur_div)
                for a_tg in open_games:
                    rb = a_tg["ref"]
                    if rb["display"] == rid:
                        continue
                    gain = ((_open_pref(ref, a_tg["game"].get("division"))
                             + _open_pref(rb, cur_div))
                            - (cur_pref
                               + _open_pref(rb, a_tg["game"].get("division"))))
                    if gain <= 0:
                        continue
                    if not _opens_ok(a_top["game"], a_tg["game"],
                                     ref.get("total_score") or 0,
                                     rb.get("total_score") or 0):
                        continue
                    tg_other = [x["ref"]["display"] for x in game_refs[id(a_tg["game"])]
                                if x["ref"]["display"] != rb["display"]]
                    my_other = [x["ref"]["display"] for x in game_refs[id(a_top["game"])]
                                if x["ref"]["display"] != rid]
                    formed = ([tuple(sorted((rid, r))) for r in tg_other]
                              + [tuple(sorted((rb["display"], r))) for r in my_other])
                    if any(pair.get(fp, 0) >= 2 for fp in formed):
                        continue
                    candidates.append((gain, rid, rb["display"], a_top, a_tg))

        candidates.sort(key=lambda c: (-c[0], c[1], c[2],
                                       c[4]["day"], c[4]["slot_idx"],
                                       c[4]["game"].get("field") or 0))
        applied = False
        for _gain, _rid, _rb, a_top, a_tg in candidates:
            if _try_cross_slot_swap(a_top["ref"], a_top["game"], a_top["day"],
                                    a_top["slot_idx"], a_tg["ref"], a_tg["game"],
                                    a_tg["day"], a_tg["slot_idx"], state):
                applied = True
                break
        if not applied:
            break


def _pass_h_open_division_preference(referees, games, state, settings, days):
    """Same-slot swaps that raise total Open-division preference for the Level-5
    referees, guarded so they never worsen an Open's staffing (tolerance 0) or
    create a 3+ pairing. Deterministic: slots and pairs scanned in sorted order."""
    for _ in range(500):
        by_slot = defaultdict(list)
        game_refs = defaultdict(list)
        for a in state["assignments"]:
            by_slot[(a["day"], a["slot_idx"])].append(a)
            game_refs[id(a["game"])].append(a)
        pair = defaultdict(int)
        for gid, al in game_refs.items():
            rids = sorted(x["ref"]["display"] for x in al)
            for i in range(len(rids)):
                for j in range(i + 1, len(rids)):
                    pair[(rids[i], rids[j])] += 1

        best = None   # (gain, a_i, a_j, day, slot)
        for key in sorted(by_slot):
            day, slot = key
            al = by_slot[key]
            for i in range(len(al)):
                for j in range(i + 1, len(al)):
                    a_i, a_j = al[i], al[j]
                    ga, gb = a_i["game"], a_j["game"]
                    if id(ga) == id(gb):
                        continue
                    ra, rb = a_i["ref"], a_j["ref"]
                    da, db = ga.get("division"), gb.get("division")
                    gain = (_open_pref(ra, db) + _open_pref(rb, da)) \
                        - (_open_pref(ra, da) + _open_pref(rb, db))
                    if gain <= 0:
                        continue
                    if not _swap_keeps_opens(ra, ga, rb, gb, state, 0):
                        continue
                    # no new 3+ pairing
                    a_rid, b_rid = ra["display"], rb["display"]
                    ga_other = [x["ref"]["display"] for x in game_refs[id(ga)]
                                if x["ref"]["display"] != a_rid]
                    gb_other = [x["ref"]["display"] for x in game_refs[id(gb)]
                                if x["ref"]["display"] != b_rid]
                    formed = ([tuple(sorted((a_rid, r))) for r in gb_other]
                              + [tuple(sorted((b_rid, r))) for r in ga_other])
                    if any(pair.get(fp, 0) >= 2 for fp in formed):
                        continue
                    keyt = (gain, a_rid, b_rid)
                    if best is None or keyt > best[0]:
                        best = (keyt, a_i, a_j, day, slot)
        if best is None:
            break
        _, a_i, a_j, day, slot = best
        if not _try_same_slot_swap(a_i["ref"], a_j["ref"], a_i["game"],
                                   a_j["game"], day, slot, state):
            break


def _game_ref_sum(game, state):
    """Sum of total_scores of the referees currently on a game."""
    gid = id(game)
    total = 0.0
    for a in state["assignments"]:
        if id(a["game"]) == gid:
            total += a["ref"].get("total_score") or 0
    return total


STAFFING_BIG_THRESHOLD = 70   # Open-grade games (MO/WO/XO run 70–82)
STAFFING_BIG_WEIGHT = 1000    # fully staff the big games first, before smaller ones


def _staffing_weight(game):
    return STAFFING_BIG_WEIGHT if (game.get("game_total") or 0) >= STAFFING_BIG_THRESHOLD else 1


def _pass_promote_free_to_understaffed(referees, games, state, settings, days):
    """Promote a FREE (idle-in-slot) eligible referee onto an under-staffed game in
    place of a weaker crew member, when it improves staffing AND does not worsen the
    workload spread — the promoted ref must currently have FEWER total games than the
    crew member replaced, so the game simply moves from a busier ref to a less-busy
    one and the spread can only tighten. Every hard rule is enforced via _can_assign
    + team/division caps. This reaches idle strong referees that the same-slot swap
    pass (_pass_f_staffing) cannot — e.g. on thin days like Day 1, where the strongest
    available refs would otherwise sit out while the big game is under-staffed.
    Deterministic ordering. Returns the number of promotions made."""
    by_rid = {r["display"]: r for r in referees}
    made_total = 0
    for day in days:
        day_games = [g for g in games if g["day"] == day]
        slot_order, slot_to_games = _build_slot_index(day_games)
        for slot_idx, slot in enumerate(slot_order):
            slot_games = [g for g in slot_to_games[slot]
                          if g.get("game_total") is not None]
            for _ in range(200):
                def _short(g):
                    return (g["game_total"] or 0) - _game_ref_sum(g, state)
                under = sorted([g for g in slot_games if _short(g) > 1e-9],
                               key=lambda g: (-_staffing_weight(g), -_short(g),
                                              str(g.get("division") or ""), g.get("field") or 0))
                progressed = False
                for gu in under:
                    gid = id(gu); div = gu.get("division")
                    crew = [by_rid[rid] for rid in state["game_refs"].get(gid, [])
                            if rid in by_rid]
                    busy = state["slot_busy"].get((day, slot_idx), set())
                    def _rest_clear(rid):
                        # strict TWO-SIDED rest: no other game of this ref that day
                        # within REST_SLOTS of the target slot (either direction).
                        for a in state["assignments"]:
                            if (a["ref"]["display"] == rid and a["day"] == day
                                    and abs(a["slot_idx"] - slot_idx) <= REST_SLOTS):
                                return False
                        return True
                    cand = [r for r in referees
                            if r["display"] not in busy
                            and _rest_clear(r["display"])
                            and _can_assign(r, gu, state, day, slot_idx, settings)
                            and not _would_exceed_team_cap(r, gu, state)
                            and not (div and state["div_count"].get((r["display"], div), 0) >= _DIV_CAP)]
                    if not cand:
                        continue
                    replaced = False
                    for weak in sorted(crew, key=lambda r: ((r.get("total_score") or 0),
                                                            r["display"])):
                        ws = weak.get("total_score") or 0
                        wc = state["total"].get(weak["display"], 0)
                        opts = [r for r in cand
                                if (r.get("total_score") or 0) > ws
                                and state["total"].get(r["display"], 0) < wc]
                        if not opts:
                            continue
                        best = max(opts, key=lambda r: ((r.get("total_score") or 0),
                                                        -state["total"].get(r["display"], 0),
                                                        r["display"]))
                        _unassign(weak, gu, day, slot_idx, state)
                        _assign(best, gu, day, slot_idx, state)
                        made_total += 1; progressed = True; replaced = True
                        break
                    if replaced:
                        break
                if not progressed:
                    break
    return made_total


def _pass_guarantee_three(referees, games, state, settings, days):
    """FINAL guarantee: every appointed game must have exactly 3 referees. The
    greedy can leave a game short on a thin / late slot (e.g. the last Open of the
    day, when everyone else has hit the soft daily cap or the rest rule). Fill each
    short game:

      * primary — an eligible ref using the daily HARD cap (4) fallback for
        FULLY-available refs (a 4th game is only a SOFT item, never a hard breach)
        with every OTHER hard rule intact: availability, No-Above/Below, slot
        conflict, 2-slot rest (two-sided), team-exposure ≤2, division cap, hard COI;
      * only if none exists — relax, in order, the rest rule, then the team/division
        caps (each flagged loudly), so a crew of THREE is always achieved. Two refs
        on a game is never acceptable.

    Availability-capped refs (not there all tournament) keep their 3-game cap and are
    never pushed to a 4th. Deterministic. Returns (filled_count, notes)."""
    filled, notes = 0, []

    def _rest_clear(rid, day, slot_idx):
        for a in state["assignments"]:
            if (a["ref"]["display"] == rid and a["day"] == day
                    and abs(a["slot_idx"] - slot_idx) <= REST_SLOTS):
                return False
        return True

    def _base_ok(r, g, day, slot_idx):
        """Hard rules that are NEVER relaxed."""
        rid = r["display"]
        if day in r.get("unavailable_days", ()):
            return False
        if _slot_unavailable(r, g):
            return False
        if _conflict_hit(r, g, "hard"):
            return False
        if rid in state["slot_busy"].get((day, slot_idx), set()):
            return False
        if state["daily"].get((day, rid), 0) >= _daily_cap(r, day):   # ≤4 fully-avail, ≤3 capped
            return False
        gt = g.get("game_total")
        if gt is not None:
            if r.get("no_above") is not None and gt > r["no_above"]:
                return False
            if r.get("no_below") is not None and gt < r["no_below"]:
                return False
        return True

    def _candidates(g, day, slot_idx, relax_rest, relax_team):
        div = g.get("division")
        out = []
        for r in referees:
            if not _base_ok(r, g, day, slot_idx):
                continue
            if not relax_rest and not _rest_clear(r["display"], day, slot_idx):
                continue
            if not relax_team:
                if _would_exceed_team_cap(r, g, state):
                    continue
                if div and state["div_count"].get((r["display"], div), 0) >= _DIV_CAP:
                    continue
            out.append(r)
        return out

    for day in days:
        day_games = [g for g in games if g["day"] == day]
        slot_order, slot_to_games = _build_slot_index(day_games)
        for slot_idx, slot in enumerate(slot_order):
            for g in slot_to_games[slot]:
                gid = id(g)
                guard = 0
                while len(state["game_refs"].get(gid, [])) < 3 and guard < 6:
                    guard += 1
                    relax = None
                    cand = _candidates(g, day, slot_idx, False, False)
                    if not cand:
                        cand = _candidates(g, day, slot_idx, True, False); relax = "REST"
                    if not cand:
                        cand = _candidates(g, day, slot_idx, True, True); relax = "REST+team/div"
                    if not cand:
                        notes.append(
                            f"! UNFILLABLE Day{day} {slot} F{g.get('field')} — only "
                            f"{len(state['game_refs'].get(gid, []))} ref(s); no eligible "
                            f"referee even after relaxing rest + caps")
                        break
                    short = (g.get("game_total") or 0) - _game_ref_sum(g, state)
                    def _restgap(r):
                        gs = [abs(a["slot_idx"] - slot_idx)
                              for a in state["assignments"]
                              if a["ref"]["display"] == r["display"] and a["day"] == day]
                        return min(gs) if gs else 99
                    def _key(r):
                        s = r.get("total_score") or 0
                        base = (state["total"].get(r["display"], 0),
                                -s if short > 1e-9 else s, r["display"])
                        # When we've had to relax rest, prefer the MILDEST breach —
                        # the ref with the largest gap to their nearest other game
                        # (a gap of 2 = one game off, over a gap of 1 = back-to-back).
                        if relax in ("REST", "REST+team/div"):
                            return (-_restgap(r),) + base
                        return base
                    best = min(cand, key=_key)
                    _assign(best, g, day, slot_idx, state)
                    filled += 1
                    if relax:
                        notes.append(
                            f"Day{day} {slot} F{g.get('field')}: added {best['display']} "
                            f"by relaxing {relax} (last resort to complete the crew)")
    return filled, notes


_BIG_OPEN = 70   # Open games (MO/WO/XO) — never drop their staffing during relief

def _hard_ok_to_add(r, g, state, day, slot_idx, settings,
                    allow_rest_violation=False):
    """True if r can be ADDED to game g at (day, slot_idx) without breaking ANY
    hard rule (availability, slot-unavail, hard COI, slot conflict, daily cap,
    No-Above/Below, two-sided 2-slot rest, team-exposure, division cap).

    ``allow_rest_violation`` relaxes ONLY the two-sided rest gap (the director's explicit
    allowance to run a couple of refs on tight rest so crews staff cleanly and
    4-game days are avoided). Every other hard rule — including the exact-slot
    double-book guard — still holds."""
    rid = r["display"]
    if day in r.get("unavailable_days", ()):
        return False
    if _slot_unavailable(r, g):
        return False
    if _conflict_hit(r, g, "hard"):
        return False
    if rid in state["slot_busy"].get((day, slot_idx), set()):
        return False
    if state["daily"].get((day, rid), 0) >= _daily_cap(r, day):
        return False
    gt = g.get("game_total")
    if gt is not None:
        if r.get("no_above") is not None and gt > r["no_above"]:
            return False
        if r.get("no_below") is not None and gt < r["no_below"]:
            return False
    if not allow_rest_violation:
        for a in state["assignments"]:
            if (a["ref"]["display"] == rid and a["day"] == day
                    and abs(a["slot_idx"] - slot_idx) <= REST_SLOTS):
                return False
    if _would_exceed_team_cap(r, g, state):
        return False
    div = g.get("division")
    if div and state["div_count"].get((rid, div), 0) >= _DIV_CAP:
        return False
    return True


def _relieve_overload_after_fill(referees, state, settings, days):
    """The guaranteed-3 fill can push one ref to a 4th game at a saturated slot,
    lifting the tournament workload spread above ``max_variation``. Bring it back
    within the band by moving ONE of the overloaded ref's games to a lighter,
    fully-eligible ref — count-preserving (the game keeps its crew of 3). To limit
    the staffing cost, only the overloaded ref's NON-Open games are moved (Opens
    keep their crew), lowest Game Total first, and only the (soft) staffing
    preference is relaxed — never a hard rule. Availability-capped refs are outside
    the spread target. Deterministic. Returns a list of moves made."""
    max_var = settings.get("max_variation", 2) or 2
    by_rid = {r["display"]: r for r in referees}
    moves = []

    def _totals():
        t = defaultdict(int)
        for a in state["assignments"]:
            t[a["ref"]["display"]] += 1
        return t

    for _ in range(50):
        tot = _totals()
        noncap = [rid for rid in tot
                  if not by_rid.get(rid, {}).get("unavailable_days")]
        if not noncap:
            break
        lo = min(tot[r] for r in noncap)
        hi = max(tot[r] for r in noncap)
        if hi - lo <= max_var:
            break
        over_rid = max(noncap, key=lambda r: (tot[r], r))
        # A target must be light enough that taking one more game doesn't itself
        # breach the band from the top (<= over_load - 2).
        targets = sorted((r for r in noncap if tot[r] <= tot[over_rid] - 2),
                         key=lambda r: (tot[r], r))
        if not targets:
            break
        # over_rid's NON-Open games, least-consequential (lowest Game Total) first
        og = [a for a in state["assignments"]
              if a["ref"]["display"] == over_rid
              and (a["game"].get("game_total") or 0) < _BIG_OPEN]
        og.sort(key=lambda a: (a["game"].get("game_total") or 0,
                               a["day"], a["slot_idx"]))
        moved = False
        # Never create a 4th-game day (Avery 2026-07-18): only move to a target who
        # stays within the soft daily cap that day. If no such target exists, leave
        # the tournament spread wider rather than overload one ref's single day.
        for a in og:
            g, day, si = a["game"], a["day"], a["slot_idx"]
            for L in targets:
                if state["daily"].get((day, L), 0) >= DAILY_SOFT_CAP:
                    continue                      # would push L to a 4th game today
                if _hard_ok_to_add(by_rid[L], g, state, day, si, settings):
                    _unassign(by_rid[over_rid], g, day, si, state)
                    _assign(by_rid[L], g, day, si, state)
                    moves.append(f"Day{day} {str(g.get('slot'))[:5]} "
                                 f"F{g.get('field')} {g.get('division')}: "
                                 f"{over_rid} -> {L} (workload relief)")
                    moved = True
                    break
            if moved:
                break
        if not moved:
            break
    return moves


def _reduce_daily_overflow(referees, state, settings, days):
    """Eliminate 4-game DAYS by handing one of an over-loaded ref's games to a
    recipient who stays within the soft daily cap that day.

    A game-packed final tail (games can't move) plus the 2-slot rest rule can
    force the guaranteed-3 fill to give a ref a 4th game on a day. The director's priority
    is to AVOID 4-game days, and they have allowed relaxing the start-time (rest) gap
    for a couple of refs to achieve it. So for each 4-game day this pass moves one
    of that ref's NON-Open games (Opens keep their crews) to another ref:

      * FIRST choice — a fully-rested recipient under the soft daily cap: no rule
        is bent at all, we simply rebalance the day.
      * ONLY if none exists — a recipient under the soft cap whose 2-slot rest gap
        is relaxed (the mildest breach first: a one-game gap before a back-to-back),
        flagged loudly. Every other hard rule stays intact and no new 4-game day is
        ever created (recipients are strictly under the soft cap).

    Count-preserving (the crew stays at 3) and deterministic. Returns
    (moves, rest_breaches) — two note lists."""
    by_rid = {r["display"]: r for r in referees}
    moves, breaches = [], []

    def _totals():
        t = defaultdict(int)
        for a in state["assignments"]:
            t[a["ref"]["display"]] += 1
        return t

    def _min_gap(rid, day, slot_idx):
        gs = [abs(a["slot_idx"] - slot_idx) for a in state["assignments"]
              if a["ref"]["display"] == rid and a["day"] == day]
        return min(gs) if gs else 99

    def _try_move(over_rid, day, allow_rest):
        """Move one NON-Open game off over_rid on `day` to a recipient under the
        soft daily cap. Returns (desc, relaxed_bool) or None."""
        tot = _totals()
        og = [a for a in state["assignments"]
              if a["ref"]["display"] == over_rid and a["day"] == day
              and (a["game"].get("game_total") or 0) < _BIG_OPEN]
        og.sort(key=lambda a: (a["game"].get("game_total") or 0, a["slot_idx"]))
        for a in og:
            g, si = a["game"], a["slot_idx"]
            recips = [rid for rid in by_rid
                      if rid != over_rid
                      and state["daily"].get((day, rid), 0) < DAILY_SOFT_CAP
                      and _hard_ok_to_add(by_rid[rid], g, state, day, si, settings,
                                          allow_rest_violation=allow_rest)]
            if not recips:
                continue
            if allow_rest:
                # mildest breach first (largest gap), then lightest workload
                L = min(recips, key=lambda rid: (-_min_gap(rid, day, si),
                                                 tot.get(rid, 0), rid))
                relaxed = _min_gap(L, day, si) <= REST_SLOTS
            else:
                L = min(recips, key=lambda rid: (tot.get(rid, 0), rid))
                relaxed = False
            _unassign(by_rid[over_rid], g, day, si, state)
            _assign(by_rid[L], g, day, si, state)
            desc = (f"Day{day} {str(g.get('slot'))[:5]} F{g.get('field')} "
                    f"{g.get('division')}: {over_rid} -> {L}")
            return desc, relaxed
        return None

    unresolved = set()
    for _ in range(200):
        over = None
        for a in sorted(state["assignments"],
                        key=lambda x: (x["day"], x["ref"]["display"], x["slot_idx"])):
            rid, day = a["ref"]["display"], a["day"]
            if (rid, day) in unresolved:
                continue
            if state["daily"].get((day, rid), 0) > DAILY_SOFT_CAP:
                over = (rid, day)
                break
        if over is None:
            break
        over_rid, day = over
        res = _try_move(over_rid, day, allow_rest=False)     # rested recipient
        if res is None:
            res = _try_move(over_rid, day, allow_rest=True)  # relax rest gap
        if res is None:
            unresolved.add((over_rid, day))                  # can't clear; leave it
            continue
        desc, relaxed = res
        moves.append(desc)
        if relaxed:
            breaches.append(desc + " (rest gap relaxed to clear a 4-game day)")
    return moves, breaches


def _smooth_overflow_cohorts(referees, state, settings, days):
    """Spread unavoidable 4-game days evenly across badge cohorts.

    _reduce_daily_overflow clears every 4-game day it CAN; the remainder are
    forced by the day's crew-slot count (pigeonhole). This pass changes WHO
    carries them: while one badge cohort (display prefix, e.g. "2S*") holds a
    disproportionate share of a day's 4-game loads, hand one game from its most
    loaded ref to a 3-game ref in the least-burdened cohort. The donor drops to
    3 and the recipient rises to 4, so the day's 4-game count never grows.
    Open games (>= _BIG_OPEN) keep their crews and no hard rule is bent (no
    rest relaxation). Deterministic. Returns a list of move notes."""
    by_rid = {r["display"]: r for r in referees}

    def _cohort(rid):
        return rid.split(" - ")[0].strip() if " - " in rid else "?"

    def _tournament_totals():
        t = defaultdict(int)
        for a in state["assignments"]:
            t[a["ref"]["display"]] += 1
        return t

    moves = []
    for day in days:
        for _ in range(100):
            # cohort membership among refs AVAILABLE this day
            members = defaultdict(list)
            for r in referees:
                if day in r.get("unavailable_days", ()):
                    continue
                members[_cohort(r["display"])].append(r["display"])
            fours = defaultdict(list)   # cohort -> [rid with 4 games today]
            threes = defaultdict(list)  # cohort -> [rid with 3 games today]
            for coh, rids in members.items():
                for rid in rids:
                    n = state["daily"].get((day, rid), 0)
                    if n >= DAILY_SOFT_CAP + 1:
                        fours[coh].append(rid)
                    elif n == DAILY_SOFT_CAP:
                        threes[coh].append(rid)
            if not fours:
                break
            def ratio(coh, delta=0):
                return (len(fours.get(coh, [])) + delta) / max(1, len(members[coh]))
            donors = sorted(fours, key=lambda c: (-ratio(c), c))
            done_move = False
            tot = _tournament_totals()
            for dcoh in donors:
                # candidate recipient cohorts, least burdened (post-move) first
                rec_cohs = sorted(
                    [c for c in threes if c != dcoh],
                    key=lambda c: (ratio(c, +1), c))
                rec_cohs = [c for c in rec_cohs
                            if ratio(dcoh, -1) >= ratio(c, +1) - 1e-9
                            and ratio(dcoh) > ratio(c, +1) - 1e-9]
                if not rec_cohs:
                    continue
                # most tournament-loaded donor ref first (also relieves spread)
                for drid in sorted(fours[dcoh],
                                   key=lambda rid: (-tot.get(rid, 0), rid)):
                    dg = [a for a in state["assignments"]
                          if a["ref"]["display"] == drid and a["day"] == day
                          and (a["game"].get("game_total") or 0) < _BIG_OPEN]
                    dg.sort(key=lambda a: (a["game"].get("game_total") or 0,
                                           a["slot_idx"]))
                    for a in dg:
                        g, si = a["game"], a["slot_idx"]
                        def _has_four_day(rid):
                            return any(state["daily"].get((d2, rid), 0)
                                       >= DAILY_SOFT_CAP + 1
                                       for d2 in days if d2 != day)
                        for rcoh in rec_cohs:
                            cand = [rid for rid in sorted(
                                        threes[rcoh],
                                        key=lambda rid: (tot.get(rid, 0), rid))
                                    if tot.get(rid, 0) < tot.get(drid, 0)
                                    and not _has_four_day(rid)
                                    and _hard_ok_to_add(by_rid[rid], g, state,
                                                        day, si, settings)]
                            if not cand:
                                continue
                            L = cand[0]
                            _unassign(by_rid[drid], g, day, si, state)
                            _assign(by_rid[L], g, day, si, state)
                            moves.append(
                                f"Day{day} {str(g.get('slot'))[:5]} "
                                f"F{g.get('field')} {g.get('division')}: "
                                f"{drid} -> {L}  [{dcoh} -> {rcoh}]")
                            done_move = True
                            break
                        if done_move:
                            break
                    if done_move:
                        break
                if done_move:
                    break
            if not done_move:
                break
    return moves


def _pass_final_big_game_recheck(referees, state, settings, days):
    """FINAL cross-slot quality re-check for BIG games (game_total >= _BIG_OPEN).

    Earlier passes commit strong refs greedily; a big game formed late can end up
    with a junior crew while a stronger ref sits IDLE in that slot (all its games
    that day elsewhere). For each big game, worst shortfall first, try swapping
    the weakest crew member for the strongest idle ref that passes EVERY hard
    rule (incl. the lifted exposure cap), without creating a new workload max or
    a 4-game day. Deterministic; accepts only swaps improving the crew by >= 3.
    Added 2026-08-10 after the 08:30 M20 ENG-FRA gap (the director's call)."""
    by_rid = {r["display"]: r for r in referees}

    def _tournament_totals():
        t = defaultdict(int)
        for a in state["assignments"]:
            t[a["ref"]["display"]] += 1
        return t

    swaps = []
    for _ in range(60):
        tot = _tournament_totals()
        max_tot = max(tot.values()) if tot else 0
        # crews + sums for big games
        crews = defaultdict(list)
        for a in state["assignments"]:
            g = a["game"]
            if (g.get("game_total") or 0) >= _BIG_OPEN and a["day"] not in ():
                crews[(a["day"], a["slot_idx"], id(g))].append(a)
        cand = []
        for key, mem in crews.items():
            if len(mem) != 3:
                continue
            need = mem[0]["game"].get("game_total") or 0
            cur = sum(m["ref"].get("total_score") or 0 for m in mem)
            if cur < need:
                cand.append((need - cur, key, mem))
        cand.sort(key=lambda x: (-x[0], x[1][0], x[1][1]))
        done = False
        for shortfall, (day, si, _gid), mem in cand:
            g = mem[0]["game"]
            def _floor(ref):
                av = sum(1 for d2 in (1, 2) if d2 not in ref.get("unavailable_days", ()))
                return 2 * av          # donor may not drop below 2 games/available day... floor
            donor_ok = [m for m in mem
                        if tot.get(m["ref"]["display"], 0) - 1 >= _floor(m["ref"])]
            if not donor_ok:
                continue
            # prefer NON-upgradeable donors (protect assessment opportunities),
            # then the weakest score
            weakest = min(donor_ok,
                          key=lambda m: (bool(m["ref"].get("upgrade_status")),
                                         m["ref"].get("total_score") or 0,
                                         m["ref"]["display"]))
            w_rid = weakest["ref"]["display"]
            w_score = weakest["ref"].get("total_score") or 0
            # strongest first; idle in this slot; no new workload max
            pool = sorted(referees, key=lambda r: (-(r.get("total_score") or 0),
                                                   r["display"]))
            for c in pool:
                c_rid = c["display"]
                cs = c.get("total_score") or 0
                if cs < w_score + 3:
                    break                      # no improving candidate left
                if c_rid in (m["ref"]["display"] for m in mem):
                    continue
                if c_rid in state["slot_busy"].get((day, si), set()):
                    continue
                if tot.get(c_rid, 0) + 1 > max(max_tot, 1):
                    continue
                _unassign(by_rid[w_rid], g, day, si, state)
                if _hard_ok_to_add(c, g, state, day, si, settings):
                    _assign(c, g, day, si, state)
                    swaps.append(f"Day{day} {str(g.get('slot'))[:5]} "
                                 f"F{g.get('field')} {g.get('division')} "
                                 f"(short {shortfall:.0f}): {w_rid} -> {c_rid} "
                                 f"(+{cs - w_score:.0f})")
                    done = True
                    break
                _assign(by_rid[w_rid], g, day, si, state)   # revert
            if done:
                break
        if not done:
            break
    return swaps


def _pass_cohort_mix_smoothing(referees, state, settings, days):
    """Balance WHO gets the high-value games among near-equal refs.

    Workload and crew-strength passes can leave two refs of the same standard
    with wildly different quality mixes (one on M20 all weekend, the other
    parked on G15 — the director's Thornbury/Van der Berg example, 2026-08-10). For pairs of
    refs assigned to DIFFERENT games in the SAME slot with scores within 4
    points, swap them when it narrows the gap between their average game totals
    by >= 5. Crew sums move only by the small score difference; every hard rule
    is enforced both ways. Deterministic, bounded."""
    by_rid = {r["display"]: r for r in referees}

    def _avgs():
        acc = defaultdict(list)
        for a in state["assignments"]:
            acc[a["ref"]["display"]].append(a["game"].get("game_total") or 0)
        return {rid: sum(v) / len(v) for rid, v in acc.items()},                {rid: len(v) for rid, v in acc.items()}

    swaps = []
    for _ in range(80):
        avg, cnt = _avgs()
        slot_asgn = defaultdict(list)
        for a in state["assignments"]:
            slot_asgn[(a["day"], a["slot_idx"])].append(a)
        best = None
        for key in sorted(slot_asgn):
            mem = slot_asgn[key]
            for i in range(len(mem)):
                for j in range(i + 1, len(mem)):
                    a, b = mem[i], mem[j]
                    ga, gb = a["game"], b["game"]
                    if ga is gb:
                        continue
                    ra, rb = a["ref"], b["ref"]
                    sa = ra.get("total_score") or 0
                    sb = rb.get("total_score") or 0
                    if abs(sa - sb) > 4:
                        continue
                    ta = ga.get("game_total") or 0
                    tb = gb.get("game_total") or 0
                    if ta == tb:
                        continue
                    ia, ib = ra["display"], rb["display"]
                    na, nb = cnt[ia], cnt[ib]
                    gap = abs(avg[ia] - avg[ib])
                    na_new = avg[ia] + (tb - ta) / na
                    nb_new = avg[ib] + (ta - tb) / nb
                    gain = gap - abs(na_new - nb_new)
                    if gain >= 5 and (best is None or gain > best[0]):
                        best = (gain, key, a, b)
        if best is None:
            break
        _, (day, si), a, b = best
        ga, gb = a["game"], b["game"]
        ra, rb = a["ref"], b["ref"]
        _unassign(ra, ga, day, si, state)
        _unassign(rb, gb, day, si, state)
        if _hard_ok_to_add(ra, gb, state, day, si, settings) and \
           _hard_ok_to_add(rb, ga, state, day, si, settings):
            _assign(ra, gb, day, si, state)
            _assign(rb, ga, day, si, state)
            swaps.append(f"Day{day} {str(ga.get('slot'))[:5]}: "
                         f"{ra['display']} ({ga.get('division')} {ga.get('game_total'):.0f}) <-> "
                         f"{rb['display']} ({gb.get('division')} {gb.get('game_total'):.0f})")
        else:
            _assign(ra, ga, day, si, state)
            _assign(rb, gb, day, si, state)
            break
    return swaps


def _pass_f_staffing(referees, games, state, settings, days):
    """
    Reduce UNDER-staffing: a game is under-staffed when the sum of its referees'
    Total Scores is below its Game Total (the combined refereeing value it needs).
    Over-staffing (sum above the game total) is acceptable, so we only move
    referee quality FROM games that can spare it TO games that are short.

    Priority: the BIG (Open-grade, ≥70) games are guaranteed first — their
    shortfall is weighted ~1000× so the pass will pull quality off smaller games
    to fully staff an Open, and will never strip an Open to help a smaller game.
    Smaller games absorb whatever shortfall remains.

    Method: same-slot swaps only, so every referee hard constraint, workload,
    rest and daily count is preserved (the swap helper also guards No-Above/
    No-Below limits, division spread and the team-exposure cap). A swap is made
    only when it strictly lowers the WEIGHTED under-staffing shortfall.
    """
    for day in days:
        day_games = [g for g in games if g["day"] == day]
        slot_order, slot_to_games = _build_slot_index(day_games)

        for slot_idx, slot in enumerate(slot_order):
            slot_games = [g for g in slot_to_games[slot]
                          if g.get("game_total") is not None]

            tried = set()   # (ro,ru,go,gu) swaps rejected by a hard rule this slot
            for _ in range(200):   # bounded improvement loop per slot
                refs_on = {}
                for g in slot_games:
                    gid = id(g)
                    refs_on[gid] = [a["ref"] for a in state["assignments"]
                                    if id(a["game"]) == gid
                                    and a["day"] == day and a["slot_idx"] == slot_idx]
                sums = {id(g): sum((r.get("total_score") or 0) for r in refs_on[id(g)])
                        for g in slot_games}

                best = None   # (weighted_improvement, ref_over, ref_under, g_over, g_under)
                for gu in slot_games:
                    gu_id = id(gu); gt_u = gu["game_total"]; wu = _staffing_weight(gu)
                    short_u = gt_u - sums[gu_id]
                    if short_u <= 0:
                        continue                     # gu not under-staffed
                    for go in slot_games:
                        if go is gu:
                            continue
                        go_id = id(go); gt_o = go["game_total"]; wo = _staffing_weight(go)
                        short_o = max(0.0, gt_o - sums[go_id])
                        for ru in sorted(refs_on[gu_id], key=lambda r: r.get("total_score") or 0):
                            su = ru.get("total_score") or 0
                            for ro in sorted(refs_on[go_id], key=lambda r: -(r.get("total_score") or 0)):
                                so = ro.get("total_score") or 0
                                d = so - su
                                if d <= 0:
                                    break            # ro sorted desc; no gain beyond here
                                if (id(ro), id(ru), go_id, gu_id) in tried:
                                    continue         # a hard rule already blocked this one
                                new_short_u = max(0.0, gt_u - (sums[gu_id] + d))
                                new_short_o = max(0.0, gt_o - (sums[go_id] - d))
                                improvement = (wu * short_u + wo * short_o) \
                                    - (wu * new_short_u + wo * new_short_o)
                                if improvement > 1e-9 and (best is None or improvement > best[0]):
                                    best = (improvement, ro, ru, go, gu)
                if best is None:
                    break
                _, ro, ru, go, gu = best
                # If a HARD rule blocks the best swap, don't abandon the whole slot —
                # exclude it and try the next-best (the old code broke here, leaving
                # other legal Open-staffing swaps unmade).
                if not _try_same_slot_swap(ro, ru, go, gu, day, slot_idx, state):
                    tried.add((id(ro), id(ru), id(go), id(gu)))


def _open_game_score(game, state):
    gid = id(game)
    return sum((a["ref"].get("total_score") or 0)
               for a in state["assignments"] if id(a["game"]) == gid)


def _swap_keeps_opens(ref_a, game_a, ref_b, game_b, state, tolerance=0):
    """True if swapping ref_a (on game_a) with ref_b (on game_b) does not push an
    Open game's shortfall up by more than ``tolerance`` points (0 = never worsen
    an Open at all)."""
    sa = ref_a.get("total_score") or 0
    sb = ref_b.get("total_score") or 0
    d = sb - sa                      # game_a gains d, game_b loses d
    for game, delta in ((game_a, d), (game_b, -d)):
        if (game.get("game_total") or 0) >= STAFFING_BIG_THRESHOLD:
            cur = _open_game_score(game, state)
            new = cur + delta
            gt = game["game_total"]
            old_short = max(0.0, gt - cur)
            new_short = max(0.0, gt - new)
            if new_short - old_short > tolerance:
                return False
    return True


PAIRING_OPEN_TOLERANCE = 0   # never give up Open staffing to break a pairing (0 suffices)


def _pass_g_reduce_pairings(referees, games, state, settings, days,
                            tolerance=None):
    """
    Reduce referee pairs that work together 3+ times, using same-slot swaps that
    preserve every hard constraint and don't cost an Open more than ``tolerance``
    points of staffing. Runs after the staffing pass to clean up pairings it
    introduced. Deterministic: pairs and candidates are processed in sorted order.
    """
    if tolerance is None:
        tolerance = PAIRING_OPEN_TOLERANCE
    ref_lookup = {r["display"]: r for r in referees}

    for _ in range(500):
        game_refs = defaultdict(list)
        by_slot = defaultdict(list)
        for a in state["assignments"]:
            game_refs[id(a["game"])].append(a)
            by_slot[(a["day"], a["slot_idx"])].append(a)

        pair = defaultdict(int)
        for pk, c in state.get("pair_base", {}).items():
            pair[pk] += c
        pair_games = defaultdict(list)
        for gid, al in game_refs.items():
            rids = sorted(x["ref"]["display"] for x in al)
            for i in range(len(rids)):
                for j in range(i + 1, len(rids)):
                    pk = (rids[i], rids[j])
                    pair[pk] += 1
                    pair_games[pk].append(gid)

        hot = sorted((pk for pk, c in pair.items() if c >= 3),
                     key=lambda pk: (-pair[pk], pk))
        if not hot:
            break

        def _game_sort_key(gid):
            a0 = game_refs[gid][0]
            return (a0["day"], a0["slot_idx"], a0["game"].get("field") or 0)

        moved = False
        for pk in hot:
            for gid in sorted(pair_games[pk], key=_game_sort_key):
                al = game_refs[gid]
                game = al[0]["game"]
                day, slot = al[0]["day"], al[0]["slot_idx"]
                for member in pk:
                    other = pk[1] if member == pk[0] else pk[0]
                    if not any(x["ref"]["display"] == member for x in al):
                        continue
                    ref_a = ref_lookup[member]
                    cands = sorted(
                        (x for x in by_slot[(day, slot)] if id(x["game"]) != gid),
                        key=lambda x: x["ref"]["display"])
                    for cand in cands:
                        ref_b, game_b = cand["ref"], cand["game"]
                        b_rid = ref_b["display"]
                        gb_rids = [x["ref"]["display"] for x in game_refs[id(game_b)]]
                        if other in gb_rids:
                            continue          # would just move the pair
                        # Don't create a NEW 3+ pairing: every pair this swap
                        # forms must currently be at ≤1 (so it lands at ≤2).
                        game_other = [x["ref"]["display"] for x in al
                                      if x["ref"]["display"] != member]
                        gb_other = [r for r in gb_rids if r != b_rid]
                        formed = ([tuple(sorted((member, r))) for r in gb_other]
                                  + [tuple(sorted((b_rid, r))) for r in game_other])
                        if any(pair.get(fp, 0) >= 2 for fp in formed):
                            continue
                        if not _swap_keeps_opens(ref_a, game, ref_b, game_b,
                                                 state, tolerance):
                            continue
                        if _try_same_slot_swap(ref_a, ref_b, game, game_b,
                                               day, slot, state):
                            moved = True
                            break
                    if moved:
                        break
                if moved:
                    break
            if moved:
                break
        if not moved:
            break


def _pass_e_cohort_balance(referees, games, state, settings, days):
    """
    Equalise average co-referee badge level within each cohort.
    Target: every ref's avg co-level within ±20% of their cohort mean.

    Cohort = badge-level prefix + constraint signature, so refs with
    different game-level limits form separate sub-cohorts and are balanced
    independently.  Examples:
      "3S"       — unconstrained 3S refs
      "3S (≤59)" — 3S refs whose no_above=59
      "2* (≤69)" — all 2* refs (they all share no_above=69)

    This means constrained refs are compared to peers with the same
    restrictions — their naturally lower avg buddy is benchmarked against
    others in the same game pool, not against unconstrained refs.

    Metric per ref: mean badge_level of all refs they share a game with.
    Finds same-slot swaps that move high-avg refs onto games with lower-level
    panels — reducing within-cohort spread without breaking hard constraints.

    Guard: never push the swap partner above their own cohort ceiling.
    """
    TOLERANCE = 0.20
    N_CO = 8 * (REFS_PER_GAME - 1)   # fixed: 8 games × 2 co-refs = 16 per ref
    DIV_CAP_FACTOR = 0.5              # mirrors validation.py: cap = max(3, ceil(0.5 * n_games))
    ref_lookup = {r["display"]: r for r in referees}

    def get_cohort(rid):
        """Badge prefix + constraint suffix, e.g. '3S (≤59)' or '5S'."""
        prefix = rid.split(" - ")[0].strip()
        r = ref_lookup.get(rid, {})
        na = r.get("no_above")
        nb = r.get("no_below")
        if na is not None or nb is not None:
            parts = []
            if na is not None:
                parts.append(f"≤{int(na)}")
            if nb is not None:
                parts.append(f"≥{int(nb)}")
            return f"{prefix} ({','.join(parts)})"
        return prefix

    def _div_count(rid, division):
        """How many games does rid currently have in this division?"""
        return sum(
            1 for a in state["assignments"]
            if a["ref"]["display"] == rid and a["game"].get("division") == division
        )

    def _would_exceed_div_cap(rid, new_div, n_games=8):
        """True if adding one more game in new_div would breach the division cap."""
        import math
        cap = max(3, math.ceil(DIV_CAP_FACTOR * n_games))
        return _div_count(rid, new_div) + 1 > cap

    def build_stats():
        co_sum = defaultdict(float)
        game_groups = defaultdict(list)
        for a in state["assignments"]:
            game_groups[id(a["game"])].append(a)
        for ass in game_groups.values():
            for a in ass:
                rid = a["ref"]["display"]
                for b in ass:
                    if b["ref"]["display"] != rid:
                        co_sum[rid] += (b["ref"].get("badge_level") or 3)
        avg_co = {rid: s / N_CO for rid, s in co_sum.items()}
        cohort_sums = defaultdict(list)
        for rid, avg in avg_co.items():
            cohort_sums[get_cohort(rid)].append(avg)
        cohort_mean = {c: sum(vs) / len(vs) for c, vs in cohort_sums.items()}
        return avg_co, cohort_mean

    for _ in range(1000):
        avg_co, cohort_mean = build_stats()

        # Collect high violators (above mean + tol), worst first.
        hi_violators = []
        for rid, avg in avg_co.items():
            c = get_cohort(rid)
            cm = cohort_mean.get(c, avg)
            tol = TOLERANCE * cm
            if avg > cm + tol:
                hi_violators.append((rid, avg, c, cm, tol))
        hi_violators.sort(key=lambda x: -(x[1] - x[3]))

        if not hi_violators:
            break

        moved = False
        for hi_rid, hi_avg, hi_c, hi_cm, hi_tol in hi_violators:
            hi_ref = ref_lookup.get(hi_rid)
            if not hi_ref:
                continue

            for ha in state["assignments"]:
                if ha["ref"]["display"] != hi_rid:
                    continue
                day, slot_idx = ha["day"], ha["slot_idx"]
                game_a = ha["game"]
                game_a_id = id(game_a)

                # Co-level sum hi_ref currently carries from game_a
                co_sum_a = sum(
                    (a["ref"].get("badge_level") or 3)
                    for a in state["assignments"]
                    if id(a["game"]) == game_a_id and a["ref"]["display"] != hi_rid
                )

                # Find same-slot candidates on lower-level panels
                for ca in state["assignments"]:
                    if ca["day"] != day or ca["slot_idx"] != slot_idx:
                        continue
                    if id(ca["game"]) == game_a_id:
                        continue
                    if ca["ref"]["display"] == hi_rid:
                        continue

                    ref_b = ca["ref"]
                    rid_b = ref_b["display"]
                    game_b_id = id(ca["game"])

                    # What co-level sum would hi_ref get on game_b?
                    # After swap ref_b leaves game_b; hi_ref joins with the remaining 2.
                    co_sum_b = sum(
                        (a["ref"].get("badge_level") or 3)
                        for a in state["assignments"]
                        if id(a["game"]) == game_b_id and a["ref"]["display"] != rid_b
                    )

                    if co_sum_b >= co_sum_a:
                        continue   # No improvement for hi_ref

                    # Guard: check swap won't push ref_b over their own cohort ceiling.
                    b_c = get_cohort(rid_b)
                    b_cm = cohort_mean.get(b_c, avg_co.get(rid_b, 3))
                    b_tol = TOLERANCE * b_cm
                    b_avg = avg_co.get(rid_b, b_cm)
                    delta = (co_sum_a - co_sum_b) / N_CO
                    if b_avg + delta > b_cm + b_tol:
                        continue   # Would violate ref_b's cohort ceiling

                    # Guard: division cap — hi_ref moving to game_b, ref_b moving to game_a
                    div_b = ca["game"].get("division")
                    div_a = game_a.get("division")
                    if div_b and _would_exceed_div_cap(hi_rid, div_b):
                        continue
                    if div_a and _would_exceed_div_cap(rid_b, div_a):
                        continue

                    if _try_same_slot_swap(hi_ref, ref_b, game_a, ca["game"],
                                           day, slot_idx, state):
                        moved = True
                        break

                if moved:
                    break
            if moved:
                break

        if not moved:
            break


def _respects_limits(ref, game):
    """True if the ref may take this game: No Games Above / No Games Below, no hard
    conflict of interest, AND available that day. Used by same-slot / cross-slot
    swaps so they never move a ref onto a conflicted team or an unavailable day."""
    if game.get("day") in ref.get("unavailable_days", ()):
        return False
    if _slot_unavailable(ref, game):
        return False
    if _conflict_hit(ref, game, "hard"):
        return False
    gt = game.get("game_total")
    if gt is None:
        return True
    no_above = ref.get("no_above")
    no_below = ref.get("no_below")
    if no_above is not None and gt > no_above:
        return False
    if no_below is not None and gt < no_below:
        return False
    return True


def _try_same_slot_swap(ref_a, ref_b, game_a, game_b, day, slot_idx, state,
                        allow_division_overflow=False):
    """
    Attempt to swap ref_a's assignment on game_a with ref_b's on game_b (same slot).
    Guards (all checked before touching state):
      - no_above/no_below score limits (always enforced)
      - division spread cap (_DIV_CAP games in any one division), UNLESS
        allow_division_overflow is set — used by the staffing pass, where fully
        staffing the big games is allowed to relax the (soft) division-spread cap.
    Guards (checked after unassign, before reassign):
      - central team-exposure cap (never push 2 → 3) — always enforced
    Returns True if swap was made.
    """
    rid_a, rid_b = ref_a["display"], ref_b["display"]
    div_a = game_a.get("division")
    div_b = game_b.get("division")

    # Pre-checks before touching state
    if not _respects_limits(ref_a, game_b) or not _respects_limits(ref_b, game_a):
        return False

    # Division cap: ref_a will gain one game in div_b (and lose one in div_a).
    # After unassigning game_a, ref_a's div_a count drops by 1, so the net for div_b is +1.
    # We only need to check the division they're GAINING (the one they're moving TO).
    # If div_b == div_a the count is unchanged for ref_a.
    if not allow_division_overflow:
        if div_b and div_b != div_a:
            if state["div_count"].get((rid_a, div_b), 0) + 1 > _DIV_CAP:
                return False
        if div_a and div_a != div_b:
            if state["div_count"].get((rid_b, div_a), 0) + 1 > _DIV_CAP:
                return False

    # Unassign both (updates div_count)
    _unassign(ref_a, game_a, day, slot_idx, state)
    _unassign(ref_b, game_b, day, slot_idx, state)

    # Check team exposure for new assignments
    a_ok = not _would_exceed_team_cap(ref_a, game_b, state)
    b_ok = not _would_exceed_team_cap(ref_b, game_a, state)

    if a_ok and b_ok:
        _assign(ref_a, game_b, day, slot_idx, state)
        _assign(ref_b, game_a, day, slot_idx, state)
        return True
    else:
        # Revert
        _assign(ref_a, game_a, day, slot_idx, state)
        _assign(ref_b, game_b, day, slot_idx, state)
        return False


def _pass_a_upgrade_low_game(referees, games, state, settings, days):
    """Give 3*/4* upgrade refs a sub-threshold non-Gold-Medal game each day."""
    threshold = settings.get("low_game_threshold", 49)

    for day in days:
        day_games = [g for g in games if g["day"] == day]
        slot_order, slot_to_games = _build_slot_index(day_games)

        upgrade_refs = [r for r in referees if _is_upgrade_group(r, settings)]

        for ref in upgrade_refs:
            rid = ref["display"]
            # Check if this ref already has a low game today
            ref_day_assignments = [
                a for a in state["assignments"]
                if a["ref"]["display"] == rid and a["day"] == day
            ]
            has_low = any(
                a["game"].get("game_total", 999) < threshold
                and not a["game"].get("gold_medal_order")
                for a in ref_day_assignments
            )
            if has_low:
                continue

            # Find a game this ref is on that is NOT low, and try to swap
            # with a ref in the same slot who has a low game
            for slot_idx, slot in enumerate(slot_order):
                slot_games = slot_to_games[slot]
                low_games = [
                    g for g in slot_games
                    if (g.get("game_total") or 999) < threshold
                    and not g.get("gold_medal_order")
                ]
                if not low_games:
                    continue

                # Is this ref on a high game this slot?
                ref_high_in_slot = [
                    a for a in state["assignments"]
                    if a["ref"]["display"] == rid
                    and a["day"] == day
                    and a["slot_idx"] == slot_idx
                    and (a["game"].get("game_total") or 0) >= threshold
                ]
                if not ref_high_in_slot:
                    continue

                game_a = ref_high_in_slot[0]["game"]

                for low_game in low_games:
                    # Find a ref on the low game to swap with
                    low_game_refs = [
                        a["ref"] for a in state["assignments"]
                        if id(a["game"]) == id(low_game)
                        and a["day"] == day
                        and a["slot_idx"] == slot_idx
                    ]
                    for ref_b in low_game_refs:
                        if ref_b["display"] == rid:
                            continue
                        if _try_same_slot_swap(ref, ref_b, game_a, low_game, day, slot_idx, state):
                            break
                    else:
                        continue
                    break


def _pass_b_division_spread(referees, games, state, settings, days):
    """No ref has more than ceil(0.5 × games_for_ref) games in one division."""
    for _ in range(200):
        moved = False
        for ref in referees:
            rid = ref["display"]
            ref_assignments = [a for a in state["assignments"] if a["ref"]["display"] == rid]
            if not ref_assignments:
                continue
            n = len(ref_assignments)
            cap = max(3, math.ceil(0.5 * n))

            div_counts = defaultdict(int)
            for a in ref_assignments:
                div = a["game"].get("division", "")
                if div:
                    div_counts[div] += 1

            heavy_divs = {d: c for d, c in div_counts.items() if c > cap}
            if not heavy_divs:
                continue

            # Try to swap a game in a heavy div with one in a lighter div
            for heavy_div in heavy_divs:
                heavy_as = [
                    a for a in ref_assignments
                    if a["game"].get("division") == heavy_div
                ]
                for ha in heavy_as:
                    day, slot_idx = ha["day"], ha["slot_idx"]
                    # Find refs in same slot on different division games
                    same_slot = [
                        a for a in state["assignments"]
                        if a["day"] == day
                        and a["slot_idx"] == slot_idx
                        and a["ref"]["display"] != rid
                        and a["game"].get("division") != heavy_div
                    ]
                    for candidate_a in same_slot:
                        ref_b = candidate_a["ref"]
                        game_b = candidate_a["game"]
                        if _try_same_slot_swap(ref, ref_b, ha["game"], game_b, day, slot_idx, state):
                            moved = True
                            break
                    if moved:
                        break
                if moved:
                    break
            if moved:
                break

        if not moved:
            break


def _pass_c_team_exposure(referees, games, state, settings, days):
    """Drive team exposure to ≤ TEAM_EXPOSURE_CAP (2). Central guard enforced."""
    for _ in range(300):
        # Find any (ref, team_key) with count > cap
        violations = [
            (rid_tk, count)
            for (rid_tk, count) in state["team_exp"].items()
            if count > TEAM_EXPOSURE_CAP
        ]
        if not violations:
            break

        moved = False
        for (rid, tk), _ in violations:
            # Find an assignment of this ref to a game involving this team
            bad_assignments = [
                a for a in state["assignments"]
                if a["ref"]["display"] == rid and tk in _team_keys(a["game"])
            ]
            for ba in bad_assignments:
                day, slot_idx = ba["day"], ba["slot_idx"]
                same_slot = [
                    a for a in state["assignments"]
                    if a["day"] == day
                    and a["slot_idx"] == slot_idx
                    and a["ref"]["display"] != rid
                    and tk not in _team_keys(a["game"])  # swap target doesn't involve this team
                ]
                for ca in same_slot:
                    ref_a = next(r for r in referees if r["display"] == rid)
                    ref_b = ca["ref"]
                    if _try_same_slot_swap(ref_a, ref_b, ba["game"], ca["game"], day, slot_idx, state):
                        moved = True
                        break
                if moved:
                    break
            if moved:
                break

        if not moved:
            break


def _pass_d_repeated_pairings(referees, games, state, settings, days):
    """
    Aggressive anti-pairing pass: drive max (ref-A, ref-B) pairings toward ≤ 3.
    - Tries BOTH members of each hot pair
    - Shuffles shared games and candidates for diversity
    - Falls back to unconstrained swap when guarded pass stalls
    - Pair members sorted for determinism: tuple(sorted([rid_a, rid_b]))
    """
    ref_lookup = {r["display"]: r for r in referees}
    TARGET_MAX = 3

    def build_pair_data():
        pc = defaultdict(int)
        for pk, c in state.get("pair_base", {}).items():
            pc[pk] += c
        ptg = defaultdict(list)
        gtr = defaultdict(list)
        for a in state["assignments"]:
            gtr[id(a["game"])].append(a)
        for gid, ref_list in gtr.items():
            rids = [x["ref"]["display"] for x in ref_list]
            day = ref_list[0]["day"]
            si = ref_list[0]["slot_idx"]
            for i in range(len(rids)):
                for j in range(i + 1, len(rids)):
                    pk = tuple(sorted([rids[i], rids[j]]))
                    pc[pk] += 1
                    ptg[pk].append((gid, day, si))
        return pc, ptg

    def try_break_pair(rid_a, rid_b, pair_counts, pair_to_games, count, guard):
        """
        Try to swap one member of the pair off a shared game.
        guard=True: skip candidates who'd create a pairing ≥ count with the swapped ref.
        Returns True if a swap was made.
        """
        ref_a = ref_lookup.get(rid_a)
        ref_b = ref_lookup.get(rid_b)
        if not ref_a or not ref_b:
            return False

        pk = tuple(sorted([rid_a, rid_b]))
        shared = list(pair_to_games.get(pk, []))
        random.shuffle(shared)

        for gid, day, slot_idx in shared:
            slot_others = [
                a for a in state["assignments"]
                if a["day"] == day and a["slot_idx"] == slot_idx
                and a["ref"]["display"] not in (rid_a, rid_b)
            ]
            random.shuffle(slot_others)

            for primary_rid, primary_ref in [(rid_a, ref_a), (rid_b, ref_b)]:
                asgn = next(
                    (a for a in state["assignments"]
                     if a["ref"]["display"] == primary_rid and id(a["game"]) == gid), None
                )
                if not asgn:
                    continue
                for ca in slot_others:
                    rid_c = ca["ref"]["display"]
                    if guard:
                        new_pk = tuple(sorted([primary_rid, rid_c]))
                        if pair_counts.get(new_pk, 0) >= count:
                            continue  # would just move the problem
                    if _try_same_slot_swap(primary_ref, ca["ref"], asgn["game"], ca["game"], day, slot_idx, state):
                        return True
        return False

    for _ in range(2000):
        pair_counts, pair_to_games = build_pair_data()
        current_max = max(pair_counts.values()) if pair_counts else 0
        if current_max <= TARGET_MAX:
            break

        hot_pairs = [(p, c) for p, c in pair_counts.items() if c > TARGET_MAX]
        if not hot_pairs:
            break

        # Guarded pass: try each hot pair, don't create an equally bad new pairing
        moved = False
        for pair, count in sorted(hot_pairs, key=lambda x: -x[1]):
            rid_a, rid_b = pair
            if try_break_pair(rid_a, rid_b, pair_counts, pair_to_games, count, guard=True):
                moved = True
                break

        if not moved:
            # Unguarded fallback: try the single hottest pair, accepting any valid swap
            hot_pair, count = sorted(hot_pairs, key=lambda x: -x[1])[0]
            rid_a, rid_b = hot_pair
            if try_break_pair(rid_a, rid_b, pair_counts, pair_to_games, count, guard=False):
                moved = True

        if not moved:
            break  # Truly stuck — hard constraints prevent further improvement


# ─── public solver ───────────────────────────────────────────────────────────

def _run_pipeline(referees_sorted, games, settings, days, history=None):
    """Greedy + all improvement passes over ``games`` on ``days``, seeded with
    carry-forward ``history``. Returns the mutated state."""
    state = _greedy(referees_sorted, games, settings, days, history=history)
    print(f"Greedy: {len(state['assignments'])} assignments made")
    _balance_workload(referees_sorted, state, settings, days)
    print("Pass 1 (balance_workload) done")
    _balance_daily(referees_sorted, state, settings, days)
    print("Pass 2 (balance_daily) done")
    _same_slot_improve(referees_sorted, games, state, settings, days)
    print("Pass 3 (same_slot_improve) done")
    _n_fill, _fill_notes = _pass_guarantee_three(
        referees_sorted, games, state, settings, days)
    if _n_fill:
        print(f"Guaranteed-3 fill: completed {_n_fill} short crew slot(s)")
        for _ln in _fill_notes:
            print("   " + _ln)
        # Completing a crew adds a game to one ref (often a 4th at a saturated
        # slot), which can lift the tight workload spread above max_variation.
        # Move one of that ref's NON-Open games to a lighter ref to bring the
        # spread back within band (count-preserving — the crew stays at 3).
        _relief = _relieve_overload_after_fill(
            referees_sorted, state, settings, days)
        for _ln in _relief:
            print("   " + _ln)
        # Safety net: relief is count-preserving, but re-run the guarantee in case.
        _n_fill2, _notes2 = _pass_guarantee_three(
            referees_sorted, games, state, settings, days)
        if _n_fill2:
            print(f"Guaranteed-3 fill (post-relief): {_n_fill2} more")
            for _ln in _notes2:
                print("   " + _ln)
    print("Pass 4 (guarantee 3 refs + workload relief) done")
    # Pass 5: clear any 4-game DAYS the fill created by handing one game to a ref
    # under the soft cap — rested if possible, else a couple of tight-rest slots
    # (director: avoid 4-game days; relaxing the start-time rule for a couple of refs
    # is acceptable). Count-preserving, so crews stay at 3.
    _ovf_moves, _ovf_breaches = _reduce_daily_overflow(
        referees_sorted, state, settings, days)
    if _ovf_moves:
        print(f"Daily-overflow relief: cleared {len(_ovf_moves)} 4-game day(s)")
        for _ln in _ovf_moves:
            print("   " + _ln)
    if _ovf_breaches:
        print(f"   ({len(_ovf_breaches)} of those used a relaxed rest gap:)")
        for _ln in _ovf_breaches:
            print("   ! " + _ln)
    print("Pass 5 (reduce 4-game days) done")
    # Pass 5b: the 4-game days that COULD NOT be cleared are pigeonhole-forced;
    # spread them evenly across badge cohorts (Avery 2026-07-28: the L2 cohort was
    # carrying nearly all of them). Count-preserving, no rest relaxation.
    _sm_moves = _smooth_overflow_cohorts(referees_sorted, state, settings, days)
    if _sm_moves:
        print(f"Cohort smoothing: {len(_sm_moves)} 4-game day(s) re-homed across cohorts")
        for _ln in _sm_moves:
            print("   " + _ln)
    print("Pass 5b (cohort smoothing) done")
    # Pass 6: FINAL Open-game staffing. Passes 4-5 shuffle strong refs across a
    # slot (guaranteeing crews, clearing 4-game days), which can leave a premier
    # Open game with juniors while an L5 sits on a low game in the SAME slot — the
    # earlier staffing pass (Pass 3) ran before those moves, so it never saw it.
    # Re-run same-slot staffing now so quality follows the settled crews onto the
    # Open games. SAME-SLOT swaps only (no promote pass here) — every ref's total,
    # rest and daily counts are preserved, so this can never create a 4-game day.
    _pass_f_staffing(referees_sorted, games, state, settings, days)
    # The extra staffing swaps can pair refs together a 3rd time; clean that up with
    # the pairing-reduction pass, which is Open-safe (never gives an Open back the
    # staffing we just secured — tolerance 0).
    _pass_g_reduce_pairings(referees_sorted, games, state, settings, days)
    print("Pass 6 (final Open-game staffing) done")
    # Pass 7: cross-slot big-game quality re-check (see docstring).
    _bg_swaps = _pass_final_big_game_recheck(referees_sorted, state, settings, days)
    if _bg_swaps:
        print(f"Big-game re-check: {len(_bg_swaps)} quality swap(s)")
        for _ln in _bg_swaps:
            print("   " + _ln)
    print("Pass 7 (big-game re-check) done")
    # Pass 8: intra-cohort quality-mix smoothing (see docstring).
    _mx = _pass_cohort_mix_smoothing(referees_sorted, state, settings, days)
    if _mx:
        print(f"Quality-mix smoothing: {len(_mx)} same-slot swap(s)")
        for _ln in _mx:
            print("   " + _ln)
    print("Pass 8 (quality-mix smoothing) done")
    # Rest-repair (director, 2026-07-23 — at least one game off between matches) runs as
    # the FINAL referee pass in build_all, via coverage_moves.repair_backtoback,
    # AFTER restaff_opens — the same-slot staffing swaps change each ref's team
    # exposure, which gates who may fill a game, so the repair must see the settled
    # exposures (attempting it here, pre-restaff, wrongly rejects valid replacements).
    return state


def solve(data):
    """
    Main entry point.
    Returns list of assignment dicts: {ref, game, day, slot_idx}.

    Honours two tournament-time inputs on ``data`` (both optional):

    * ``locked_assignments`` / ``history`` — completed days that are FROZEN.
      Their games are not re-solved; their real workload/team/pairing history is
      carried forward so the remaining days stay fair (see daily_lock.py).
    * ``finals_days`` — day(s) solved with the Gold-Medal finals-team allocation
      (see finals.py): finals teams take their allocated games, and every other
      finals-day game is solved normally among the non-finals referees.
    """
    # Fixed seed for fully reproducible output across runs
    random.seed(42)

    referees = data["referees"]
    settings = data["settings"]
    held_days = set(data.get("held_days", []))
    locked_assignments = data.get("locked_assignments", []) or []
    locked_days = set(data.get("locked_days", [])) or {
        a["day"] for a in locked_assignments}
    finals_days = set(data.get("finals_days", []) or [])
    history = data.get("history")

    # Normal appointable days: not held, not already completed, not finals.
    appointable_days = [d for d in range(1, 6)
                        if d not in held_days
                        and d not in locked_days
                        and d not in finals_days]
    appointable_games = []
    for day in appointable_days:
        appointable_games.extend(data["games"][day])

    print(f"Solving: {len(appointable_games)} appointable games, {len(referees)} referees")
    print(f"Held days: {sorted(held_days)}  Locked (completed) days: {sorted(locked_days)}"
          f"  Finals days: {sorted(finals_days)}")
    if locked_assignments:
        print(f"Carrying forward {len(locked_assignments)} locked assignment(s) "
              f"from completed days.")

    referees_sorted = sorted(referees, key=lambda r: r.get("random_number") or 0)

    # 1) Normal appointable days (carry locked history forward).
    assignments = list(locked_assignments)
    if appointable_games:
        state = _run_pipeline(referees_sorted, appointable_games, settings,
                              appointable_days, history=history)
        assignments += state["assignments"]
        print(f"Appointable solve: {len(state['assignments'])} assignments")

    # 2) Finals day(s): finals-team allocation + normal solve of the rest.
    if finals_days:
        from finals import allocate_finals
        for fd in sorted(finals_days):
            print(f"\n--- Finals day {fd} ---")
            fin = allocate_finals(data, fd)
            for line in fin["report"]:
                print(line)
            assignments += fin["assignments"]

            # Solve the leftover finals-day games with the NON-finals referees,
            # carrying forward everything decided so far (locked + solved).
            non_finals = [r for r in referees_sorted
                          if r["display"] not in fin["finals_ref_ids"]]
            if fin["remaining_games"]:
                fhist = _history_from_assignments(assignments)
                fstate = _run_pipeline(non_finals, fin["remaining_games"],
                                       settings, [fd], history=fhist)
                assignments += fstate["assignments"]
                print(f"Finals-day non-finals solve: "
                      f"{len(fstate['assignments'])} assignments")

    # Normalise finals-day slot_idx to the ABSOLUTE full-day slot order. The
    # finals allocation and the leftover non-finals solve index slots on
    # different bases (all day-5 games vs only the remaining games), so re-rank
    # every finals-day assignment by its game's real slot time. This keeps the
    # live-write grid rows and the validation rest checks consistent.
    for fd in sorted(finals_days):
        day_games = data["games"].get(fd, [])
        slots = sorted({g["slot"] for g in day_games if g.get("slot") is not None})
        rank = {s: i for i, s in enumerate(slots)}
        for a in assignments:
            if a["day"] == fd:
                s = a["game"].get("slot")
                if s in rank:
                    a["slot_idx"] = rank[s]

    print(f"Final: {len(assignments)} assignments")
    totals = {}
    for a in assignments:
        rid = a["ref"]["display"]
        totals[rid] = totals.get(rid, 0) + 1
    if totals:
        vals = list(totals.values())
        print(f"Workload: min={min(vals)}, max={max(vals)}, spread={max(vals)-min(vals)}")
    return assignments


def _history_from_assignments(assignments):
    """Build carry-forward history counters from a set of already-decided
    assignments (used to seed the finals-day non-finals solve)."""
    total = defaultdict(int)
    team_exp = defaultdict(int)
    div_count = defaultdict(int)
    pair_base = defaultdict(int)
    by_game = defaultdict(list)
    for a in assignments:
        rid = a["ref"]["display"]
        game = a["game"]
        total[rid] += 1
        for tk in _team_keys(game):
            team_exp[(rid, tk)] += 1
        div = game.get("division")
        if div:
            div_count[(rid, div)] += 1
        by_game[id(game)].append(rid)
    for gid, rids in by_game.items():
        rids = sorted(rids)
        for i in range(len(rids)):
            for j in range(i + 1, len(rids)):
                pair_base[(rids[i], rids[j])] += 1
    return {"total": dict(total), "team_exp": dict(team_exp),
            "div_count": dict(div_count), "pair_base": dict(pair_base)}
