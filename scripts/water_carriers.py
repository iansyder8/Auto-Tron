"""
water_carriers.py — build the referee water-carrier roster.

For every appointed game, three referees act as water carriers. Design
(agreed with the director 2026-07-17; see project note water-carrier-list.md):

  * PREFERRED — crew stays on: the three refs who just reffed the SAME pitch in
    the previous slot stay put and carry the next game on it. Refs rest >=2 slots
    after officiating, so that crew is already free in the carry slot and the one
    after it — zero travel, and it chains down a pitch.

  * FALLBACK picker (a pitch with no prior-slot game — first slot of the day, or a
    pitch resuming after a gap as pitches move). Every carrier must be free in the
    carry slot AND the next slot. Priority:
      1. Green-reachable local refs — their last game leaves them a GREEN hop away
         (same zone / short hop) so they're at the pitch by kickoff. Prefer an
         intact resting crew, then individuals.
      2. Free agents — refs with a run of games off (idle the slot before, the
         carry slot and the slot after). Not anchored to any zone, so usable
         anywhere; they've had time to pre-position. Spread fairly.
      3. Otherwise leave the game unfilled and flag it (should be rare).

  * Travel bar is GREEN ONLY (carriers must be there from kickoff) — the Zone-2
    green gap is filled by free agents, never by relaxing to amber.

If zone data is absent (data["zones"] is None) every pitch is treated as
reachable, so only the stay-on default + "free in carry/next slot" rules apply.

Public API:
    build_water_carriers(data, ref_assignments) -> dict
"""
from collections import defaultdict

import zones as _zones

TEAM_SIZE = 2   # Avery (EYTC26, 2026-08-13): TWO water carriers per game


def _ref_available(ref, day, slot_time):
    """Ref physically present for a (day, slot). Honours whole-day and per-slot
    unavailability loaded from the input tabs."""
    if day in (ref.get("unavailable_days") or set()):
        return False
    if (day, slot_time) in (ref.get("unavailable_slots") or set()):
        return False
    return True


def build_water_carriers(data, ref_assignments):
    zcfg = data.get("zones")

    # ── index the appointed games and who reffed them ───────────────────────
    # game identity is the dict object; each carries day, field, slot(time).
    crew_of = defaultdict(list)                     # id(game) -> [ref dict, ...]
    game_obj = {}                                   # id(game) -> game
    for a in ref_assignments:
        g = a["game"]
        crew_of[id(g)].append(a["ref"])
        game_obj[id(g)] = g

    # per-day chronological slot positions
    slots_by_day = defaultdict(set)
    for g in game_obj.values():
        if g.get("slot") is not None:
            slots_by_day[g["day"]].add(g["slot"])
    pos_of = {}                                     # day -> {slot_time: pos}
    time_of = {}                                    # day -> {pos: slot_time}
    for d, times in slots_by_day.items():
        ordered = sorted(times)
        pos_of[d] = {t: i for i, t in enumerate(ordered)}
        time_of[d] = {i: t for i, t in enumerate(ordered)}

    def gpos(g):
        return pos_of[g["day"]].get(g["slot"])

    # (day, field, pos) -> crew  and  (day, field, pos) -> game
    crew_at = {}
    game_at = {}
    # ref -> day -> pos -> game (what each ref reffed)
    ref_games = defaultdict(lambda: defaultdict(dict))
    for gid, g in game_obj.items():
        p = gpos(g)
        if p is None or g.get("field") is None:
            continue
        key = (g["day"], g["field"], p)
        crew_at[key] = crew_of[gid]
        game_at[key] = g
        for r in crew_of[gid]:
            ref_games[r["display"]][g["day"]][p] = g

    # busy[(day, pos)] = set of ref displays occupied that slot (reffing OR carrying)
    busy = defaultdict(set)
    for gid, g in game_obj.items():
        p = gpos(g)
        if p is None:
            continue
        for r in crew_of[gid]:
            busy[(g["day"], p)].add(r["display"])

    ref_by_display = {}
    for r in (data.get("referees") or []):
        ref_by_display[r["display"]] = r
    # include any ref that appears in assignments but not in the referee list
    for gid in crew_of:
        for r in crew_of[gid]:
            ref_by_display.setdefault(r["display"], r)

    carry_count = defaultdict(int)                  # fairness: carries per ref

    # ── eligibility helpers ────────────────────────────────────────────────
    def reffing(disp, day, p):
        return p is not None and p in ref_games[disp][day]

    def prev_game(disp, day, p):
        return ref_games[disp][day].get(p - 1) if p is not None else None

    def eligible(disp, day, p, field):
        """Can this ref carry the game at (day, pos=p, field)?"""
        r = ref_by_display.get(disp)
        if r is None:
            return False
        slot_time = time_of[day].get(p)
        if slot_time is None or not _ref_available(r, day, slot_time):
            return False
        if disp in busy[(day, p)]:                  # reffing or already carrying this slot
            return False
        if reffing(disp, day, p + 1):               # must be free the NEXT slot too
            return False
        pg = prev_game(disp, day, p)
        if pg is not None:                          # anchored — must GREEN-reach by kickoff
            return _zones.is_green(zcfg, pg.get("field"), field)
        return True                                 # free agent — reachable anywhere

    def is_free_agent(disp, day, p):
        return prev_game(disp, day, p) is None

    # ── assignment passes ──────────────────────────────────────────────────
    roster = []
    games_sorted = sorted(
        game_obj.values(),
        key=lambda g: (g["day"], gpos(g) if gpos(g) is not None else 99, g.get("field") or 0))

    # Pass 1 — stay-on: same pitch, previous slot. With TEAM_SIZE below the
    # crew size, pick the TEAM_SIZE eligible members with the lightest carry
    # load (deterministic tie-break by name) — the rest of the crew rests.
    stay_on = {}                                    # id(game) -> [disp,...]
    for g in games_sorted:
        d, f, p = g["day"], g.get("field"), gpos(g)
        if p is None or f is None:
            continue
        prev_crew = crew_at.get((d, f, p - 1))
        if not prev_crew:
            continue
        disp = [r["display"] for r in prev_crew]
        # guard per member: not reffing/occupied in carry slot, free the NEXT
        # slot (never carry the slot before you ref), and physically available
        ok_members = [x for x in disp
                      if (x not in busy[(d, p)]) and (not reffing(x, d, p + 1))
                      and _ref_available(ref_by_display.get(x, {}) or {}, d,
                                         time_of[d].get(p))]
        if len(ok_members) < TEAM_SIZE:
            continue
        ok_members.sort(key=lambda x: (carry_count[x], x))
        take = ok_members[:TEAM_SIZE]
        stay_on[id(g)] = take
        for x in take:
            busy[(d, p)].add(x)
            carry_count[x] += 1

    # Pass 2 — fallback picker for games still without carriers.
    def crew_tag(crew_disps, day, p, field):
        """Classify an intact candidate crew: 'green' (anchored, green-reach),
        'free' (all free agents), or None (not usable as an intact crew)."""
        if any(not eligible(x, day, p, field) for x in crew_disps):
            return None
        if all(is_free_agent(x, day, p) for x in crew_disps):
            return "free"
        # anchored: eligible() already guaranteed green-reach for anchored members
        if all((prev_game(x, day, p) is None)
               or _zones.is_green(zcfg, prev_game(x, day, p).get("field"), field)
               for x in crew_disps):
            return "green"
        return None

    for g in games_sorted:
        gid = id(g)
        d, f, p = g["day"], g.get("field"), gpos(g)
        rec = {
            "day": d, "slot": g.get("slot"), "slot_pos": p, "field": f,
            "division": g.get("division"), "team1": g.get("team1"),
            "team2": g.get("team2"), "game_total": g.get("game_total"),
        }
        if gid in stay_on:
            rec.update(carriers=stay_on[gid], source="stay-on", note="")
            roster.append(rec)
            continue
        if p is None or f is None:
            rec.update(carriers=[], source="GAP", note="game has no slot/pitch")
            roster.append(rec)
            continue

        chosen, source = [], None

        # 2a — prefer an intact resting crew (green-anchored first, then free agents)
        candidate_crews = []                        # (tier_rank, tag, sum_carry, key, disps)
        seen_crews = set()
        for (cd, cf, cp), crew in crew_at.items():
            if cd != d or cp >= p or len(crew) < TEAM_SIZE:
                continue
            disps = tuple(sorted(r["display"] for r in crew))
            if disps in seen_crews:
                continue
            seen_crews.add(disps)
            tag = crew_tag(list(disps), d, p, f)
            if tag is None:
                continue
            tier_rank = 0 if tag == "green" else 1
            candidate_crews.append((tier_rank, sum(carry_count[x] for x in disps),
                                    -cp, disps, tag))
        if candidate_crews:
            candidate_crews.sort(key=lambda c: (c[0], c[1], c[2], c[3]))
            best = candidate_crews[0]
            chosen = list(best[3])
            source = "stay-on(green crew)" if best[4] == "green" else "free-agent crew"

        # 2b — otherwise assemble individuals (green-anchored first, then free agents)
        if not chosen:
            pool = [x for x in ref_by_display if eligible(x, d, p, f)]
            # rank: green-anchored (0) before free agents (1); then fairness; then name
            def rank(x):
                anchored_green = (prev_game(x, d, p) is not None)
                return (0 if anchored_green else 1, carry_count[x], x)
            pool.sort(key=rank)
            chosen = pool[:TEAM_SIZE]
            if chosen:
                anymatch = any(prev_game(x, d, p) is not None for x in chosen)
                source = "individuals" if anymatch else "free agents"

        if len(chosen) >= TEAM_SIZE:
            chosen = chosen[:TEAM_SIZE]
            rec.update(carriers=chosen, source=source, note="")
            for x in chosen:
                busy[(d, p)].add(x)
                carry_count[x] += 1
        else:
            rec.update(carriers=chosen, source="GAP",
                       note=f"only {len(chosen)} reachable carrier(s) free")
            for x in chosen:
                busy[(d, p)].add(x)
                carry_count[x] += 1
        roster.append(rec)

    # ── Load-balancing pass (Avery 2026-07-21): pull the carry-count spread down to
    # ≤1. The stay-on default (a crew reffing a pitch carries the next game on it)
    # inherently over-loads refs who ref a lot. Here we swap the MINIMUM number of
    # carriers from over-loaded to under-loaded refs, only where the incoming ref is
    # still eligible() — i.e. free that slot and the next, and GREEN-reachable — so
    # every carrier is still at the pitch by kickoff and no gap is created. Greedy,
    # deterministic (sorted candidates, first eligible swap), and monotone (each swap
    # moves a carry from a strictly-higher-load ref to a strictly-lower one, so the
    # sum of squared loads strictly falls → it terminates).
    present = sorted({r["display"] for crew in crew_of.values() for r in crew})
    rebalanced_games = 0
    if present:
        bal_recs = [r for r in roster
                    if r["source"] != "GAP" and r["slot_pos"] is not None
                    and r["field"] is not None]
        for _ in range(20000):
            L = {x: carry_count.get(x, 0) for x in present}
            hi, lo = max(L.values()), min(L.values())
            if hi - lo <= 1:
                break
            over = sorted((x for x in present if L[x] >= lo + 2), key=lambda x: (-L[x], x))
            under = sorted((x for x in present if L[x] <= hi - 2), key=lambda x: (L[x], x))
            made = False
            for ov in over:
                for r in bal_recs:
                    if ov not in r["carriers"]:
                        continue
                    d, p, f = r["day"], r["slot_pos"], r["field"]
                    for un in under:
                        if carry_count.get(un, 0) >= carry_count.get(ov, 0) - 1:
                            continue                     # swap must strictly reduce spread
                        if un in r["carriers"]:
                            continue
                        if eligible(un, d, p, f):        # free + green-reach → still on-time
                            r["carriers"][r["carriers"].index(ov)] = un
                            note = r.get("note") or ""
                            r["note"] = (note + "; " if note else "") + "load-balanced"
                            busy[(d, p)].discard(ov)
                            busy[(d, p)].add(un)
                            carry_count[ov] -= 1
                            carry_count[un] = carry_count.get(un, 0) + 1
                            rebalanced_games += 1
                            made = True
                            break
                    if made:
                        break
                if made:
                    break
            if not made:
                break                                    # availability-capped: can't improve

    roster.sort(key=lambda r: (r["day"], r["slot_pos"] if r["slot_pos"] is not None else 99,
                               r["field"] or 0))

    # ── by-ref view + stats ─────────────────────────────────────────────────
    by_ref = defaultdict(list)
    for r in roster:
        for disp in r["carriers"]:
            by_ref[disp].append({"day": r["day"], "slot": r["slot"], "field": r["field"]})
    for disp in by_ref:
        by_ref[disp].sort(key=lambda a: (a["day"], str(a["slot"]), a["field"] or 0))

    src_counts = defaultdict(int)
    for r in roster:
        src_counts[r["source"]] += 1
    gaps = [r for r in roster if r["source"] == "GAP"]
    loads = sorted(carry_count.values())
    stats = {
        "games": len(roster),
        "by_source": dict(src_counts),
        "gaps": len(gaps),
        "carriers_used": len(by_ref),
        "carry_min": loads[0] if loads else 0,
        "carry_max": loads[-1] if loads else 0,
        "rebalanced_games": rebalanced_games,
    }
    return {"roster": roster, "by_ref": dict(by_ref), "stats": stats, "gaps": gaps}


# ─────────────────────────────────────────────────────────────────────────────
# Single-carrier model (director, 2026-07-23) — Day 4.
#
# One water carrier per game, chosen to be as FAR (in time slots) from any game
# that referee is officiating that day as possible. Balance FIRST: keep every
# referee's carry count within 1 of each other (with ~98 games < ~105 refs that
# means each ref carries at most once, so as many refs as possible get exactly
# one), and maximise the distance-from-own-games WITHIN that balance. A carrier
# must be free in the carry slot (not refereeing then) and available (whole-day /
# per-slot unavailability honoured). Solved as an optimal bipartite assignment.
# ─────────────────────────────────────────────────────────────────────────────
def assign_single_carriers(data, ref_assignments, day=4):
    import numpy as np
    from scipy.optimize import linear_sum_assignment

    d = [a for a in ref_assignments if a["day"] == day]
    if not d:
        return {"day": day, "assignments": [], "per_ref": {}, "uncovered": [],
                "stats": {"games": 0}}

    games = {}                       # (slot_idx, field) -> game object
    busy = defaultdict(set)          # slot_idx -> {rid reffing that slot}
    own = defaultdict(set)           # rid -> {slot_idx they referee}
    slot_time = {}                   # slot_idx -> time
    for a in d:
        g = a["game"]; si = a["slot_idx"]; f = g.get("field")
        games[(si, f)] = g
        busy[si].add(a["ref"]["display"])
        own[a["ref"]["display"]].add(si)
        slot_time[si] = g["slot"]

    game_keys = sorted(games)                              # (slot_idx, field)
    refs = sorted(data["referees"], key=lambda r: r["display"])
    ref_ids = [r["display"] for r in refs]
    sidxs = sorted(slot_time)
    maxdist = (sidxs[-1] - sidxs[0] + 1) if sidxs else 1

    BIG = 10 ** 6
    C = np.full((len(game_keys), len(refs)), float(BIG))
    for gi, (si, f) in enumerate(game_keys):
        g = games[(si, f)]
        st = g["slot"]
        for ri, r in enumerate(refs):
            rid = r["display"]
            if rid in busy[si]:                            # already refereeing this slot
                continue
            if not _ref_available(r, day, st):             # unavailable that slot/day
                continue
            os = own.get(rid)
            dist = min(abs(si - o) for o in os) if os else maxdist
            # Reward distance; the squared term makes the optimiser lift the WORST
            # (closest) assignments rather than trade a mid distance for a far one.
            C[gi, ri] = -(dist * dist)

    row, col = linear_sum_assignment(C)

    assignments, per_ref, uncovered = [], defaultdict(int), []
    for gi, ri in zip(row, col):
        si, f = game_keys[gi]; g = games[(si, f)]
        if C[gi, ri] >= BIG:                               # no free eligible ref
            uncovered.append({"slot": g["slot"], "field": f,
                              "division": g.get("division")})
            continue
        rid = ref_ids[ri]
        dist = int(round((-C[gi, ri]) ** 0.5))
        per_ref[rid] += 1
        assignments.append({
            "day": day, "slot_idx": si, "slot": g["slot"], "field": f,
            "division": g.get("division"), "team1": g.get("team1"),
            "team2": g.get("team2"), "game_total": g.get("game_total"),
            "game_type": g.get("game_type"), "carrier": rid, "distance": dist,
        })
    assignments.sort(key=lambda a: (a["slot_idx"], a["field"] or 0))

    n_refs_avail = len({r["display"] for r in refs})
    covered = len(per_ref)
    zero = [r["display"] for r in refs if per_ref.get(r["display"], 0) == 0]
    loads = sorted(per_ref.values()) or [0]
    dists = sorted(a["distance"] for a in assignments)
    stats = {
        "games": len(assignments),
        "uncovered": len(uncovered),
        "refs_total": n_refs_avail,
        "refs_used": covered,
        "refs_zero": len(zero),
        "carry_min": min(loads), "carry_max": max(loads),
        "carry_spread": max(loads) - min(loads),
        "dist_min": dists[0] if dists else 0,
        "dist_max": dists[-1] if dists else 0,
        "dist_mean": round(sum(dists) / len(dists), 2) if dists else 0,
        "adjacent_carries": sum(1 for x in dists if x <= 1),
    }
    by_ref = defaultdict(list)
    for a in assignments:
        by_ref[a["carrier"]].append(a)
    for rid in by_ref:
        by_ref[rid].sort(key=lambda a: a["slot_idx"])
    return {"day": day, "assignments": assignments, "per_ref": dict(per_ref),
            "by_ref": dict(by_ref), "zero_refs": sorted(zero),
            "uncovered": uncovered, "stats": stats}
