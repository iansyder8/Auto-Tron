"""
coverage_moves.py — referee-move pass for ranking coverage.

Director: "we can move referees to get the numbers up, without breaking any hard rules."

After the coaching plan is built, some rankable refs can't be covered (a Ranking
Lead's Days 1-2 sweep, or a Day 3+ ref short of its K inputs) simply because they
never play a game the right coach observes. This pass performs SAME-SLOT referee
swaps: it moves a stranded ref onto a game the coach already observes, swapping it
with a ref on that game who is redundant for the coach.

Because both refs are already playing that slot, a same-slot swap preserves rest,
daily cap, availability, slot-conflict and staffing counts — only the badge limits
(No Games Above/Below) and hard conflicts of interest are re-checked. After each
round of swaps the coaching plan is recomputed, so coverage/balance self-corrects.
"""
from collections import defaultdict


TEAM_EXPOSURE_CAP = 2


def _is_finals(a):
    """True if this assignment is part of an ENFORCED finals-team allocation
    (Referee Gold Medal Team crews on the finals day). Such assignments are fixed
    — no post-solve pass may move the ref or swap the game, or the finals crews /
    Gold-Medal-Order placement would be broken."""
    return a.get("finals_team") is not None


def _team_keys(game):
    div = game.get("division", "")
    return [(div, t) for t in (game.get("team1"), game.get("team2")) if t]


def _ref_ok_on(ref, game):
    """Hard-rule check for putting ``ref`` on ``game`` (badge limits + hard COI)."""
    from referee_solver import _conflict_hit
    gt = game.get("game_total")
    if gt is not None:
        na = ref.get("no_above")
        nb = ref.get("no_below")
        if na is not None and gt > na:
            return False
        if nb is not None and gt < nb:
            return False
    if _conflict_hit(ref, game, "hard"):
        return False
    return True


def _move_team_ok(rid, old_g, new_g, team_exp):
    """True if moving rid from old_g to new_g keeps every team exposure <= cap."""
    delta = defaultdict(int)
    for tk in _team_keys(old_g):
        delta[tk] -= 1
    for tk in _team_keys(new_g):
        delta[tk] += 1
    for tk, d in delta.items():
        if d > 0 and team_exp.get((rid, tk), 0) + d > TEAM_EXPOSURE_CAP:
            return False
    return True


def _apply_team_delta(rid, old_g, new_g, team_exp):
    for tk in _team_keys(old_g):
        team_exp[(rid, tk)] -= 1
    for tk in _team_keys(new_g):
        team_exp[(rid, tk)] += 1


def improve_coverage_by_moves(data, ref_assignments, max_iter=12):
    """Swap referees (same slot) to close ranking-coverage shortfalls. Returns
    (ref_assignments, final_plan, n_moves)."""
    from halfgame_planner import plan_halfgame

    plan = plan_halfgame(data, ref_assignments)
    total = 0
    for _ in range(max_iter):
        shortfalls = plan.get("shortfalls", [])
        if not shortfalls:
            break

        by_slot = defaultdict(lambda: defaultdict(list))   # (day,slot)->gid->[asg]
        team_exp = defaultdict(int)                         # (rid, (div,team)) -> count
        _locked_cm = set(data.get("locked_days", []))
        for a in ref_assignments:
            if a["day"] not in _locked_cm:   # locked days are history: no swaps
                by_slot[(a["day"], a["game"]["slot"])][id(a["game"])].append(a)
            for tk in _team_keys(a["game"]):
                team_exp[(a["ref"]["display"], tk)] += 1

        # games each coach OBSERVES for ranking, and how many times the coach sees
        # each ref that day (redundancy check).
        obs_fields = defaultdict(set)                       # (coach,day)->{(slot,field)}
        seen_ct = defaultdict(lambda: defaultdict(int))     # (coach,day)->ref->count
        for ap in plan["appointments"]:
            if ap.get("purpose") == "Ranking":
                obs_fields[(ap["coach_name"], ap["day"])].add((ap["slot"], ap.get("field")))
                for r in ap["rankable_here"]:
                    seen_ct[(ap["coach_name"], ap["day"])][r] += 1

        moved = 0
        touched = set()                                    # game ids changed this round
        for (cname, rdisp, day) in shortfalls:
            done = False
            for a_R in [a for a in ref_assignments
                        if a["ref"]["display"] == rdisp and a["day"] == day]:
                gidA = id(a_R["game"])
                if gidA in touched:
                    continue
                if _is_finals(a_R):                    # enforced finals crew — never move
                    continue
                slot = a_R["game"]["slot"]
                key = (day, slot)
                for (oslot, ofield) in obs_fields.get((cname, day), set()):
                    if oslot != slot:
                        continue
                    # locate game B (this slot, that field), != A
                    B = None
                    for gid, alist in by_slot[key].items():
                        if gid == gidA or gid in touched:
                            continue
                        if alist[0]["game"].get("field") == ofield:
                            B, gidB = alist, gid
                            break
                    if B is None:
                        continue
                    gameB = B[0]["game"]
                    if any(a["ref"]["display"] == rdisp for a in B):
                        continue
                    for a_R2 in B:
                        R2 = a_R2["ref"]
                        if R2["display"] == rdisp:
                            continue
                        if _is_finals(a_R2):           # enforced finals crew — never move
                            continue
                        # only swap out a ref the coach doesn't NEED here: either
                        # non-rankable, or the coach still sees them elsewhere.
                        if R2.get("rankable") and seen_ct[(cname, day)].get(R2["display"], 0) <= 1:
                            continue
                        if not _ref_ok_on(a_R["ref"], gameB):
                            continue
                        if not _ref_ok_on(R2, a_R["game"]):
                            continue
                        gA = a_R["game"]
                        rid_R = a_R["ref"]["display"]; rid_R2 = R2["display"]
                        if not _move_team_ok(rid_R, gA, gameB, team_exp):
                            continue
                        if not _move_team_ok(rid_R2, gameB, gA, team_exp):
                            continue
                        # apply the swap + keep team_exp current
                        a_R["game"] = gameB
                        a_R2["game"] = gA
                        _apply_team_delta(rid_R, gA, gameB, team_exp)
                        _apply_team_delta(rid_R2, gameB, gA, team_exp)
                        touched.add(gidA)
                        touched.add(gidB)
                        moved += 1
                        done = True
                        break
                    if done:
                        break
                if done:
                    break
        total += moved
        if moved == 0:
            break
        plan = plan_halfgame(data, ref_assignments)
    return ref_assignments, plan, total


STAFFING_BIG_THRESHOLD = 70   # Open-grade games (MO/WO/XO run 70–82)


def _staffing_weight(game):
    return 1000 if (game.get("game_total") or 0) >= STAFFING_BIG_THRESHOLD else 1


def restaff_opens(data, ref_assignments, max_rounds=200):
    """FINAL Open-game staffing sweep — runs AFTER improve_coverage_by_moves.

    The ranking-coverage moves can pull a strong ref off an Open game so a ranking
    coach can see them elsewhere, leaving the Open under-staffed. This sweep pulls
    quality back onto under-staffed games with SAME-SLOT swaps only (so rest, daily
    count and workload are all preserved), re-checking the same hard rules the
    coverage pass does (badge No-Above/Below, hard COI, team-exposure cap). Open
    games (Game Total >= 70) are weighted ~1000x, so quality is only ever pulled
    TOWARD an Open, never stripped from one to help a smaller game.

    Because it runs after the coverage moves and is not followed by another coverage
    pass, its Open staffing is final — it may cost a little ranking coverage (the director's
    explicit trade, 2026-07-19). Deterministic. Returns the number of swaps made.
    """
    team_exp = defaultdict(int)
    for a in ref_assignments:
        for tk in _team_keys(a["game"]):
            team_exp[(a["ref"]["display"], tk)] += 1

    _locked = set(data.get("locked_days", []))
    by_slot = defaultdict(list)                     # (day, slot) -> [assignment]
    for a in ref_assignments:
        if a["day"] in _locked:
            continue        # completed day: actuals are history, never restaffed
        by_slot[(a["day"], a["game"]["slot"])].append(a)

    moves = 0
    for key in sorted(by_slot, key=lambda k: (k[0], str(k[1]))):
        alist = by_slot[key]
        for _ in range(max_rounds):
            games = defaultdict(list)
            for a in alist:
                games[id(a["game"])].append(a)
            gobj = {gid: al[0]["game"] for gid, al in games.items()}
            sums = {gid: sum((a["ref"].get("total_score") or 0) for a in al)
                    for gid, al in games.items()}
            best = None                             # (imp, a_ru, a_ro, gu, go)
            for gu_id in sorted(gobj, key=lambda g: gobj[g].get("field") or 0):
                gu = gobj[gu_id]
                gt_u = gu.get("game_total")
                if gt_u is None:
                    continue
                wu = _staffing_weight(gu)
                short_u = gt_u - sums[gu_id]
                if short_u <= 0:
                    continue
                for go_id in sorted(gobj, key=lambda g: gobj[g].get("field") or 0):
                    if go_id == gu_id:
                        continue
                    go = gobj[go_id]
                    gt_o = go.get("game_total")
                    if gt_o is None:
                        continue
                    wo = _staffing_weight(go)
                    short_o = max(0.0, gt_o - sums[go_id])
                    for a_ru in sorted(games[gu_id],
                                       key=lambda a: a["ref"].get("total_score") or 0):
                        if _is_finals(a_ru):           # enforced finals crew — never move
                            continue
                        su = a_ru["ref"].get("total_score") or 0
                        for a_ro in sorted(games[go_id],
                                           key=lambda a: -(a["ref"].get("total_score") or 0)):
                            if _is_finals(a_ro):       # enforced finals crew — never move
                                continue
                            so = a_ro["ref"].get("total_score") or 0
                            d = so - su
                            if d <= 0:
                                break
                            nsu = max(0.0, gt_u - (sums[gu_id] + d))
                            nso = max(0.0, gt_o - (sums[go_id] - d))
                            imp = (wu * short_u + wo * short_o) - (wu * nsu + wo * nso)
                            if imp <= 1e-9 or (best is not None and imp <= best[0]):
                                continue
                            if not _ref_ok_on(a_ru["ref"], go):
                                continue
                            if not _ref_ok_on(a_ro["ref"], gu):
                                continue
                            rid_u = a_ru["ref"]["display"]
                            rid_o = a_ro["ref"]["display"]
                            if not _move_team_ok(rid_u, gu, go, team_exp):
                                continue
                            if not _move_team_ok(rid_o, go, gu, team_exp):
                                continue
                            best = (imp, a_ru, a_ro, gu, go)
            if best is None:
                break
            _, a_ru, a_ro, gu, go = best
            _apply_team_delta(a_ru["ref"]["display"], gu, go, team_exp)
            _apply_team_delta(a_ro["ref"]["display"], go, gu, team_exp)
            a_ru["game"], a_ro["game"] = go, gu
            moves += 1
    return moves


def repair_backtoback(data, ref_assignments):
    """Avery (2026-07-23): a referee must have AT LEAST ONE GAME OFF between matches.
    A back-to-back is tolerable only in a genuine extreme circumstance and MUST be
    flagged.

    This is the FINAL referee pass — it runs AFTER ``restaff_opens`` so it sees both
    the settled crews AND the settled team exposures. (The same-slot staffing swaps
    change which teams each ref sees, and team exposure gates who may fill a game, so
    a repair attempted earlier — inside the solver — can wrongly conclude a slot is
    unfillable.) For each remaining back-to-back, replace the tight ref on ONE of the
    two clashing games with a referee who is FREE in that slot and RESTED (no other
    same-day game within REST_SLOTS), passing every hard rule (availability, slot-
    unavail, hard COI, No-Above/Below, team-exposure ≤2, division cap, daily cap).
    Crew size preserved; a strict improvement (only ever removes a rest breach).
    Locked days are history and are never touched. Any breach with no rested eligible
    replacement is a true extreme case, left in place and returned for loud flagging.

    Deterministic. Returns (repaired_notes, extreme_breaches)."""
    from referee_solver import (REST_SLOTS, _slot_unavailable, _daily_cap,
                                _DIV_CAP)
    locked = set(data.get("locked_days", []))
    repaired, extreme = [], []

    team_exp = defaultdict(int)
    div_cnt = defaultdict(int)
    daily = defaultdict(int)
    total = defaultdict(int)
    for a in ref_assignments:
        rid = a["ref"]["display"]
        for tk in _team_keys(a["game"]):
            team_exp[(rid, tk)] += 1
        dv = a["game"].get("division")
        if dv:
            div_cnt[(rid, dv)] += 1
        daily[(rid, a["day"])] += 1
        total[rid] += 1

    by_display = {r["display"]: r for r in data["referees"]}
    # Enforced finals-team refs: never move them, and never use them to fill a gap
    # (they only referee their own team's finals games — the director's rule).
    finals_ref_ids = {a["ref"]["display"] for a in ref_assignments if _is_finals(a)}
    days = sorted({a["day"] for a in ref_assignments if a["day"] not in locked})

    for day in days:
        slots = sorted({a["game"]["slot"] for a in ref_assignments
                        if a["day"] == day}, key=str)
        sidx = {s: i for i, s in enumerate(slots)}

        def _ref_day_slots(rid):
            return sorted((sidx[a["game"]["slot"]] for a in ref_assignments
                           if a["day"] == day and a["ref"]["display"] == rid))

        def _occupied(slot):
            return {a["ref"]["display"] for a in ref_assignments
                    if a["day"] == day and a["game"]["slot"] == slot}

        def _find_repl(game, slot):
            occ = _occupied(slot)
            si = sidx[slot]
            cands = []
            for r in data["referees"]:
                rid = r["display"]
                if rid in occ:
                    continue
                if rid in finals_ref_ids:              # finals crews are committed
                    continue
                if day in r.get("unavailable_days", ()):
                    continue
                if _slot_unavailable(r, game):
                    continue
                # Rested to the hard floor: the replacement must keep at least ONE
                # game off (director, 2026-07-23) — i.e. no other same-day game in an
                # ADJACENT slot. A gap of 2 (one game off) is acceptable, so only a
                # would-be back-to-back (gap ≤ 1) disqualifies them.
                if any(abs(other - si) <= 1 for other in _ref_day_slots(rid)):
                    continue
                if daily.get((rid, day), 0) >= _daily_cap(r):
                    continue
                if not _ref_ok_on(r, game):        # No-Above/Below + hard COI
                    continue
                if not all(team_exp.get((rid, tk), 0) < TEAM_EXPOSURE_CAP
                           for tk in _team_keys(game)):
                    continue
                dv = game.get("division")
                if dv and div_cnt.get((rid, dv), 0) >= _DIV_CAP:
                    continue
                cands.append(r)
            if not cands:
                return None
            cands.sort(key=lambda r: (daily.get((r["display"], day), 0),
                                      total.get(r["display"], 0),
                                      -(r.get("badge_level") or 0),
                                      r["display"]))
            return cands[0]

        # deterministic order over refs that have a same-day clash
        rids = sorted({a["ref"]["display"] for a in ref_assignments
                       if a["day"] == day})
        for rid in rids:
            if rid in finals_ref_ids:                  # enforced finals crew — never move
                continue
            guard = 0
            while guard < 20:
                guard += 1
                mine = sorted(((sidx[a["game"]["slot"]], a) for a in ref_assignments
                               if a["day"] == day and a["ref"]["display"] == rid),
                              key=lambda e: e[0])
                # Only a BACK-TO-BACK (gap ≤ 1, zero games off) breaches the hard
                # floor; a gap of 2 is one game off and is acceptable.
                breach = None
                for i in range(len(mine) - 1):
                    if mine[i + 1][0] - mine[i][0] <= 1:
                        breach = (mine[i], mine[i + 1])
                        break
                if breach is None:
                    break
                (si1, a1), (si2, a2) = breach
                gap = si2 - si1
                fixed = False
                for (aX, siX) in ((a2, si2), (a1, si1)):
                    repl = _find_repl(aX["game"], aX["game"]["slot"])
                    if repl is None:
                        continue
                    old = aX["ref"]
                    oldid = old["display"]
                    newid = repl["display"]
                    g = aX["game"]
                    # rewrite counters for the swap
                    for tk in _team_keys(g):
                        team_exp[(oldid, tk)] -= 1
                        team_exp[(newid, tk)] += 1
                    dv = g.get("division")
                    if dv:
                        div_cnt[(oldid, dv)] -= 1
                        div_cnt[(newid, dv)] += 1
                    daily[(oldid, day)] -= 1
                    daily[(newid, day)] += 1
                    total[oldid] -= 1
                    total[newid] += 1
                    aX["ref"] = repl
                    repaired.append(
                        f"Day{day}: {oldid} rest gap={gap} "
                        f"(slots {si1}&{si2}) repaired — {newid} (rested) "
                        f"takes F{g.get('field')} @slot{siX}")
                    fixed = True
                    break
                if not fixed:
                    extreme.append((rid, day, si1, si2, gap,
                                    a1["game"].get("field"), a2["game"].get("field")))
                    break
    return repaired, extreme

