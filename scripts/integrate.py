"""
integrate.py — combined referee + coaching build.

The referee assignment and the coaching plan used to be built in isolation: the
referee solver knew nothing about coaching, so the referees a coach needed to
observe often landed on pitches or in slots that coach couldn't reach. This
module closes that loop:

    1. Solve referees (staffing-aware — see referee_solver).
    2. COACHING-AWARE refinement: for each ranking coach still missing a rankable
       referee, try to move that referee onto a pitch/slot the coach can reach,
       using same-slot referee swaps that preserve every referee hard constraint
       and never worsen big-game staffing. Re-plan coaching and repeat.
    3. Build the full coaching plan (half-game ranking, assessment/coaching
       purposes, remote = assess/rank only, Coach Coaches mentoring, on-site
       release, enhanced-coaching priority) via halfgame_planner.

Public API:
    build(data) -> {"ref_assignments", "coaching_plan"}
"""
from collections import defaultdict

from referee_solver import solve as solve_referees
from referee_solver import _team_keys, _respects_limits, TEAM_EXPOSURE_CAP
from coaching_solver import CYCLE, _is_in_cycle_work, _effective_pitches
from halfgame_planner import plan_halfgame, _is_ranking_coach

BIG_THRESHOLD = 70   # Opens — never worsen their staffing during refinement


# ─── lightweight referee-assignment state (for safe same-slot swaps) ──────────

def _index(assignments):
    game_refs = defaultdict(list)      # gid -> list of assignment dicts
    team_exp = defaultdict(int)        # (rid, team_key) -> count
    for a in assignments:
        game_refs[id(a["game"])].append(a)
        for tk in _team_keys(a["game"]):
            team_exp[(a["ref"]["display"], tk)] += 1
    return game_refs, team_exp


def _game_score(game, game_refs):
    return sum((a["ref"].get("total_score") or 0) for a in game_refs[id(game)])


def _swap_ok(ref_a, game_a, ref_b, game_b, game_refs, team_exp):
    """Same-slot swap of ref_a (on game_a) with ref_b (on game_b): keep every
    referee hard constraint and never push an Open game further under-staffed."""
    if ref_a["display"] == ref_b["display"]:
        return False
    # No-Above / No-Below limits
    if not _respects_limits(ref_a, game_b) or not _respects_limits(ref_b, game_a):
        return False
    # Team exposure cap (2). Recompute for the teams each ref would newly see.
    ra, rb = ref_a["display"], ref_b["display"]
    for tk in _team_keys(game_b):
        base = team_exp.get((ra, tk), 0) - (1 if tk in _team_keys(game_a) else 0)
        if base + 1 > TEAM_EXPOSURE_CAP:
            return False
    for tk in _team_keys(game_a):
        base = team_exp.get((rb, tk), 0) - (1 if tk in _team_keys(game_b) else 0)
        if base + 1 > TEAM_EXPOSURE_CAP:
            return False
    # Staffing: never make an Open game newly short or an already-short Open worse.
    sa, sb = ref_a.get("total_score") or 0, ref_b.get("total_score") or 0
    d = sb - sa                      # game_a gains d, game_b loses d
    for game, delta in ((game_a, d), (game_b, -d)):
        if (game.get("game_total") or 0) >= BIG_THRESHOLD:
            cur = _game_score(game, game_refs)
            new = cur + delta
            gt = game["game_total"]
            if new < gt and new < cur:      # ends up short AND got worse
                return False
    return True


def _do_swap(a_assign, b_assign, game_refs, team_exp):
    """Apply a validated same-slot swap on the assignment dicts in place."""
    ref_a, game_a = a_assign["ref"], a_assign["game"]
    ref_b, game_b = b_assign["ref"], b_assign["game"]
    for tk in _team_keys(game_a):
        team_exp[(ref_a["display"], tk)] -= 1
    for tk in _team_keys(game_b):
        team_exp[(ref_b["display"], tk)] -= 1
    game_refs[id(game_a)].remove(a_assign)
    game_refs[id(game_b)].remove(b_assign)
    a_assign["game"], b_assign["game"] = game_b, game_a
    game_refs[id(game_b)].append(a_assign)
    game_refs[id(game_a)].append(b_assign)
    for tk in _team_keys(game_b):
        team_exp[(ref_a["display"], tk)] += 1
    for tk in _team_keys(game_a):
        team_exp[(ref_b["display"], tk)] += 1


# ─── coach reachability ───────────────────────────────────────────────────────

def _coach_work_slots(coach, coach_idx, day, day_slots):
    """Indices of slots (within the day) that are cadence work slots for coach."""
    phase = coach_idx % CYCLE
    return {si for si in range(len(day_slots)) if _is_in_cycle_work(si, phase)}


# ─── coaching-aware refinement ────────────────────────────────────────────────

def coaching_aware_refine(data, assignments, rounds=6):
    """Move rankable referees a ranking coach is missing onto a pitch/slot that
    coach can reach, via safe same-slot swaps. Returns the (mutated) assignments."""
    coaches = data["coaches"]
    coach_index = {c["name"]: i for i, c in enumerate(coaches)}
    ranking_coaches = [c for c in coaches if _is_ranking_coach(c)]
    _excluded = (set(data.get("held_days", [])) | set(data.get("locked_days", []))
                 | set(data.get("finals_days", [])))
    appointable = [d for d in range(1, 6) if d not in _excluded]

    total_moves = 0
    for _round in range(rounds):
        plan = plan_halfgame(data, assignments)
        gaps = [(cn, r) for cn, cov in plan["coverage"].items() for r in cov["missing"]]
        if not gaps:
            break

        game_refs, team_exp = _index(assignments)
        # Current pairing counts, so a coverage swap never creates a 3+ pairing.
        pair = defaultdict(int)
        for gid, al in game_refs.items():
            rids = sorted(x["ref"]["display"] for x in al)
            for i in range(len(rids)):
                for j in range(i + 1, len(rids)):
                    pair[(rids[i], rids[j])] += 1
        # day -> ordered slot times
        day_slots = {}
        by_day_slot = defaultdict(lambda: defaultdict(list))   # day -> slot -> assignments
        for a in assignments:
            by_day_slot[a["day"]][a["game"]["slot"]].append(a)
        for d in appointable:
            day_slots[d] = sorted(by_day_slot[d].keys())

        moved_this_round = 0
        for cname, ref_disp in gaps:
            coach = next(c for c in coaches if c["name"] == cname)
            ci = coach_index[cname]
            placed = False
            for d in appointable:
                if placed:
                    break
                slots = day_slots[d]
                work = _coach_work_slots(coach, ci, d, slots)
                for si, slot in enumerate(slots):
                    if si not in work:
                        continue
                    slot_assigns = by_day_slot[d][slot]
                    # is the missing ref playing this slot?
                    ref_here = next((a for a in slot_assigns
                                     if a["ref"]["display"] == ref_disp), None)
                    if ref_here is None:
                        continue
                    cur_game = ref_here["game"]
                    # already on a reachable pitch? then coach should already see them
                    ap = _effective_pitches(coach, cur_game)
                    if ap is None or cur_game.get("field") in ap:
                        continue
                    # find a reachable-pitch game this slot to move the ref onto
                    for target in slot_assigns:
                        tg = target["game"]
                        if id(tg) == id(cur_game):
                            continue
                        tap = _effective_pitches(coach, tg)
                        if tap is not None and tg.get("field") not in tap:
                            continue        # target pitch also unreachable
                        # Don't create a new 3+ pairing with this swap.
                        a_rid = ref_here["ref"]["display"]
                        b_rid = target["ref"]["display"]
                        cur_other = [x["ref"]["display"] for x in game_refs[id(cur_game)]
                                     if x["ref"]["display"] != a_rid]
                        tg_other = [x["ref"]["display"] for x in game_refs[id(tg)]
                                    if x["ref"]["display"] != b_rid]
                        formed = ([tuple(sorted((a_rid, r))) for r in tg_other]
                                  + [tuple(sorted((b_rid, r))) for r in cur_other])
                        if any(pair.get(fp, 0) >= 2 for fp in formed):
                            continue
                        if _swap_ok(ref_here["ref"], cur_game,
                                    target["ref"], tg, game_refs, team_exp):
                            _do_swap(ref_here, target, game_refs, team_exp)
                            moved_this_round += 1
                            total_moves += 1
                            placed = True
                            break
                    if placed:
                        break
        if moved_this_round == 0:
            break

    return assignments, total_moves


# ─── orchestration ────────────────────────────────────────────────────────────

def build(data):
    ref_assignments = solve_referees(data)
    ref_assignments, moves = coaching_aware_refine(data, ref_assignments)
    print(f"Coaching-aware refinement: {moves} referee swap(s) to improve coverage")
    coaching_plan = plan_halfgame(data, ref_assignments)
    return {"ref_assignments": ref_assignments, "coaching_plan": coaching_plan}
