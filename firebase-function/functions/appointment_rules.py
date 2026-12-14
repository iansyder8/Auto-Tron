"""Workbook post-processing rules adapted to the Firebase request data."""

from validation import validate


def plan_to_coach_assignments(ref_assignments, plan):
    """Convert half-game plan appointments into the {coach, game, day, slot_idx,
    ref_observed, purpose, half} shape that export/live_write expect."""
    slot_idx = {}
    game_lookup = {}
    for a in ref_assignments:
        g = a["game"]
        slot_idx[(a["day"], g["slot"])] = a["slot_idx"]
        game_lookup[(a["day"], g["slot"], g.get("field"))] = g
    out = []
    for ap in plan["appointments"]:
        si = slot_idx.get((ap["day"], ap["slot"]))
        g = game_lookup.get((ap["day"], ap["slot"], ap["field"]))
        if si is None or g is None:
            continue
        observed = (ap["rankable_here"][0] if ap["rankable_here"]
                    else (ap["refs"][0]["display"] if ap["refs"] else ""))
        out.append({
            "coach": ap["coach"], "game": g, "day": ap["day"],
            "slot_idx": si, "ref_observed": ap.get("observed") or observed,
            "purpose": ap["purpose"], "half": ap["half"],
        })
    return out


def apply_pins(data, ref_assignments, pins, *, protect_finals=True):
    _fa_changed = False
    refs_by_display = {r["display"]: r for r in data["referees"]}
    _locked_set = set((data or {}).get("locked_days", []))
    for _pin in pins:
        _pday = int(_pin["day"])
        if _pday in _locked_set:
            print(f"  Forced appt D{_pday} {_pin['slot']} F{_pin['field']}: "
                  f"day is LOCKED (actuals govern) — pin skipped.")
            continue
        _pslot = str(_pin["slot"])[:5]
        _pfield = int(_pin["field"])
        _wanted = list(_pin["referees"])
        _game_as = [a for a in ref_assignments if a["day"] == _pday
                    and str(a["game"].get("slot"))[:5] == _pslot
                    and int(a["game"].get("field") or -1) == _pfield]
        if _game_as:
            _game = _game_as[0]["game"]
            _sidx = _game_as[0]["slot_idx"]
        else:
            # The API accepts pins on any requested game, including an empty crew.
            day_games = data["games"][_pday]
            _game = next(g for g in day_games if g["field"] == _pfield
                         and str(g["slot"])[:5] == _pslot)
            _sidx = sorted({g["slot"] for g in day_games}).index(_game["slot"])

        _targets = [refs_by_display[key] for key in _wanted]
        if protect_finals and _pday in data.get("finals_days", ()):
            if any(a.get("finals_team") is not None for a in _game_as):
                continue
            _targets = [r for r in _targets if not r.get("gold_medal_team")]
        if not _targets:
            continue
        _tset = {r["display"] for r in _targets}
        _crew = [a for a in ref_assignments if a["day"] == _pday
                 and id(a["game"]) == id(_game)]
        _displaceable = [a for a in _crew if a["ref"]["display"] not in _tset]
        # deterministic displacement order: highest tournament total first
        def _tot(disp):
            return sum(1 for a in ref_assignments if a["ref"]["display"] == disp)
        _displaceable.sort(key=lambda a: (-_tot(a["ref"]["display"]),
                                          a["ref"]["display"]))
        for _t in _targets:
            if any(a["ref"]["display"] == _t["display"] for a in _crew):
                continue   # already on the game
            _out = None
            if _displaceable and len(_crew) >= 3:
                _out = _displaceable.pop(0)
            # is the target on another game this slot?
            _other = next((a for a in ref_assignments
                           if a["ref"]["display"] == _t["display"]
                           and a["day"] == _pday and a["slot_idx"] == _sidx
                           and id(a["game"]) != id(_game)), None)
            if _other is not None:
                _other_game = _other["game"]
                _other["game"] = _game
                if _out is not None:
                    _out["game"] = _other_game   # displaced takes the old game
                    print(f"  Forced appt: {_t['display']} <-> {_out['ref']['display']} "
                          f"(D{_pday} {_pslot}: F{_pfield} <-> F{_other_game.get('field')})")
                else:
                    print(f"  Forced appt: {_t['display']} moved onto D{_pday} "
                          f"{_pslot} F{_pfield}")
            else:
                if _out is not None:
                    print(f"  Forced appt: {_t['display']} IN (+1 game), "
                          f"{_out['ref']['display']} OUT (-1 game) at "
                          f"D{_pday} {_pslot} F{_pfield}")
                    ref_assignments.remove(_out)
                ref_assignments.append({"ref": _t, "game": _game,
                                        "day": _pday, "slot_idx": _sidx})
            _fa_changed = True
            _crew = [a for a in ref_assignments if a["day"] == _pday
                     and id(a["game"]) == id(_game)]
            # loud hard-rule warnings (do not block)
            _gt = _game.get("game_total")
            if _gt is not None and _t.get("no_above") is not None and _gt > _t["no_above"]:
                print(f"  !! Forced appt WARNING: {_t['display']} has No-Games-Above "
                      f"{_t['no_above']:.0f} but this game totals {_gt:.0f} — "
                      f"pinned per the director's instruction")
    return _fa_changed


def balance_daily(data, ref_assignments, pins, *, protect_finals=True):
    from collections import defaultdict as _dd
    from referee_solver import (_hard_ok_to_add as _hok, _team_keys as _tks,
                                _daily_cap as _dcap)
    _pinned_pairs = set()
    try:
        for _pin in pins:
            _pd, _ps, _pf = int(_pin["day"]), str(_pin["slot"])[:5], int(_pin["field"])
            for a in ref_assignments:
                if (a["day"] == _pd and str(a["game"].get("slot"))[:5] == _ps
                        and int(a["game"].get("field") or -1) == _pf):
                    _pinned_pairs.add((id(a["game"]), a["ref"]["display"]))
    except Exception:
        pass

    def _mk_state():
        st = {"assignments": ref_assignments, "slot_busy": _dd(set),
              "daily": _dd(int), "team_exp": _dd(int), "div_count": _dd(int)}
        for a in ref_assignments:
            rid = a["ref"]["display"]
            st["slot_busy"][(a["day"], a["slot_idx"])].add(rid)
            st["daily"][(a["day"], rid)] += 1
            for tk in _tks(a["game"]):
                st["team_exp"][(rid, tk)] += 1
            dv = a["game"].get("division")
            if dv:
                st["div_count"][(rid, dv)] += 1
        return st

    _bal_moves, _bal_stuck = [], []
    _bal_locked = set(data.get("locked_days", []))
    if protect_finals:
        _bal_locked.update(data.get("finals_days", []))
    _days_used = sorted({a["day"] for a in ref_assignments}
                        - _bal_locked)
    if _bal_locked:
        print(f"  Daily balance: locked day(s) {sorted(_bal_locked)} "
              f"skipped (actuals are history, never rebalanced).")
    for _day in _days_used:
        _avail = [r for r in data["referees"]
                  if _day not in (r.get("unavailable_days") or set())]
        _by_disp = {r["display"]: r for r in _avail}
        _stuck = set()
        for _round in range(300):
            st = _mk_state()
            _cnt = {d: st["daily"].get((_day, d), 0) for d in _by_disp}
            # 1) cap: any ref above 3 (or their personal daily cap)
            _over = sorted((d for d in _cnt
                            if _cnt[d] > min(3, _dcap(_by_disp[d], _day))),
                           key=lambda d: (-_cnt[d], d))
            if _over:
                _donors = _over
                _rx_max = 2       # receiver must end at <= 3
            else:
                _floor_pool = {d: c for d, c in _cnt.items() if d not in _stuck}
                if not _floor_pool:
                    break
                _mx = max(_cnt.values())
                _mn = min(_floor_pool.values())
                if _mx - _mn <= 1:
                    break
                _donors = sorted((d for d in _cnt if _cnt[d] == _mx),
                                 key=lambda d: d)
                _rx_max = _mx - 2   # receiver strictly below max-1
            _receivers = sorted(
                (d for d in _cnt if _cnt[d] <= _rx_max and d not in _stuck),
                key=lambda d: (_cnt[d], -(_by_disp[d].get("total_score") or 0), d))
            _moved = False
            for _don in _donors:
                _dgames = sorted(
                    (a for a in ref_assignments
                     if a["ref"]["display"] == _don and a["day"] == _day
                     and (id(a["game"]), _don) not in _pinned_pairs),
                    key=lambda a: (a["game"].get("game_total") or 0,
                                   str(a["game"].get("slot"))))
                for _a in _dgames:
                    for _rx in _receivers:
                        _rref = _by_disp[_rx]
                        if _hok(_rref, _a["game"], st, _day, _a["slot_idx"],
                                data["settings"]):
                            _bal_moves.append(
                                f"Day{_day} {str(_a['game'].get('slot'))[:5]} "
                                f"F{_a['game'].get('field')} "
                                f"({_a['game'].get('division')} "
                                f"{_a['game'].get('game_total')}): "
                                f"{_don} -> {_rx}")
                            _a["ref"] = _rref
                            _moved = True
                            break
                    if _moved:
                        break
                if _moved:
                    break
            if not _moved:
                if _over:
                    _bal_stuck.append(f"Day{_day}: could not shed a game from "
                                      f"over-cap {_over[0]} — FLAG")
                    break
                # the current minimum ref can't be raised — exempt & continue
                _mn_ref = min(_floor_pool, key=lambda d: (_floor_pool[d], d))
                _stuck.add(_mn_ref)
        if _stuck:
            st = _mk_state()
            for _srid in sorted(_stuck):
                _bal_stuck.append(
                    f"Day{_day}: {_srid} stuck at "
                    f"{st['daily'].get((_day, _srid), 0)} game(s) — no legal "
                    f"game could be moved to them (availability/caps)")
    return _bal_moves, _bal_stuck


def repair_coach_runs(data, ref_assignments, plan):
    from coaching_solver import _is_onsite
    _appts = plan.get("appointments", [])
    _COHORT_PRE = ("2*", "2S*", "SA2*")

    def _dispof(r):
        return r["display"] if isinstance(r, dict) else str(r)

    def _slot_positions(day):
        ts = sorted({a["game"]["slot"] for a in ref_assignments if a["day"] == day})
        return {t: i for i, t in enumerate(ts)}, ts

    def _ref_games_at(day):
        m = {}
        for a in ref_assignments:
            if a["day"] != day:
                continue
            m.setdefault(_dispof(a["ref"]), []).append(a["game"])
        return m

    _rr_fixed = 0
    _rr_locked = set((data or {}).get("locked_days", []))
    for _cd in sorted({(a["coach_name"], a["day"]) for a in _appts}):
        _cn, _dy = _cd
        if _dy in _rr_locked:
            continue        # locked day: coaching history, never re-planned
        pos_of, ts = _slot_positions(_dy)
        my = [a for a in _appts if a["coach_name"] == _cn and a["day"] == _dy]
        coach = my[0]["coach"]
        onsite_pos = sorted({pos_of[a["slot"]] for a in my
                             if a["slot"] in pos_of and _is_onsite(coach, _dy, a["slot"])})
        # longest consecutive run
        runs, cur = [], []
        for p in onsite_pos:
            if cur and p == cur[-1] + 1:
                cur.append(p)
            else:
                if cur:
                    runs.append(cur)
                cur = [p]
        if cur:
            runs.append(cur)
        worst = max(runs, key=len) if runs else []
        if len(worst) <= 5:
            continue
        # coverage sets across the coach's WHOLE plan
        def _seen_count(disp, exclude_pos=None):
            n = 0
            for a in _appts:
                if a["coach_name"] != _cn:
                    continue
                if exclude_pos is not None and a["day"] == _dy \
                        and pos_of.get(a["slot"]) == exclude_pos:
                    continue
                if any(_dispof(r) == disp for r in (a.get("refs") or [])):
                    n += 1
            return n
        rankable_set = {r["display"] for r in data["referees"] if r.get("rankable")}
        is_ranking = any(a.get("purpose") == "Ranking" for a in _appts
                         if a["coach_name"] == _cn)
        ref_games = _ref_games_at(_dy)
        fixed_here = False
        # middle candidates whose removal splits the run into <=5 chunks
        for _idx in range(1, len(worst) - 1):
            p = worst[_idx]
            left, right = _idx, len(worst) - _idx - 1
            if left > 5 or right > 5:
                continue
            slot_t = ts[p]
            here = [a for a in my if pos_of.get(a["slot"]) == p]
            if any(a.get("purpose") == "Working with other coaches" for a in here):
                continue        # never strip a mentoring slot
            # refs uniquely covered at this slot
            protected = set()
            for a in here:
                for r in (a.get("refs") or []):
                    d = _dispof(r)
                    if ((d in rankable_set and is_ranking)
                            or d.split(" - ")[0] in _COHORT_PRE):
                        if _seen_count(d, exclude_pos=p) == 0:
                            protected.add(d)
            # plan half-split recoveries for every protected ref
            # (half games off => a slot with unique coverage can't be freed)
            if protected and not data["settings"].get("half_games"):
                continue
            splits = []
            ok = True
            for d in sorted(protected):
                found = None
                for a2 in my:
                    p2 = pos_of.get(a2["slot"])
                    if p2 is None or p2 == p or a2.get("half"):
                        continue
                    if a2.get("purpose") == "Working with other coaches":
                        continue
                    # does d play another game in a2's slot on a different field?
                    for g2 in ref_games.get(d, []):
                        if g2["slot"] == a2["slot"] and g2.get("field") not in \
                                (None, a2.get("field")):
                            found = (a2, g2)
                            break
                    if found:
                        break
                if not found:
                    ok = False
                    break
                splits.append(found)
            if not ok:
                continue
            # apply: split each host obs, drop the slot's observations
            for a2, g2 in splits:
                a2["half"] = True
                refs2 = [x["ref"] for x in ref_assignments
                         if x["day"] == _dy and id(x["game"]) == id(g2)]
                rank2 = sorted(_dispof(r) for r in refs2
                               if isinstance(r, dict) and r.get("rankable"))
                _appts.append(dict(coach=coach, coach_name=_cn, day=_dy,
                                   slot=g2["slot"], field=g2.get("field"),
                                   division=g2.get("division"),
                                   team1=g2.get("team1"), team2=g2.get("team2"),
                                   refs=refs2, rankable_here=rank2,
                                   purpose=a2.get("purpose", "Ranking"),
                                   half=True, rank_new=[], assess_new=[],
                                   enhanced_here=[]))
            for a in here:
                _appts.remove(a)
            print(f"Coach run repair: {_cn} Day{_dy} — freed "
                  f"{str(slot_t)[:5]} (run {len(worst)}→≤5); recovered "
                  f"{len(splits)} unique ref(s) via half-splits")
            _rr_fixed += 1
            fixed_here = True
            break
        if not fixed_here and len(worst) > 5:
            print(f"  !! Coach run repair: {_cn} Day{_dy} run of {len(worst)} "
                  f"could NOT be repaired without losing unique coverage — FLAG")
    if _rr_fixed:
        my_total = len(plan.get("appointments", []))
        print(f"Coach run repair: {_rr_fixed} over-run(s) fixed "
              f"({my_total} observations in plan)")


def validate_plan(data, ref_assignments, coach_assignments, plan):
    vr = validate(data, ref_assignments, coach_assignments)

    # HARD ranking-coverage guarantee (2026-07-10): every ranking coach must have
    # observed every rankable referee. Surface any gap as a hard violation so it
    # fails loudly rather than passing silently.
    if plan.get("ranking_active", True):
        from coaching_coverage import cohort_coverage as _cohort_cov
        # The guarantee applies to refs still in contention on the LAST ranking day
        # (the pool shrinks over the event, per the Rank Day columns); refs that
        # dropped out earlier don't need all-4 coverage.
        _rank_all_days = {dd for r in data["referees"] for dd in r.get("rank_days", ())}
        _last_rank_day = max(_rank_all_days) if _rank_all_days else None
        _R4 = ({r["display"] for r in data["referees"]
                if _last_rank_day in r.get("rank_days", ())}
               if _last_rank_day is not None else set())
        # A ranking coach who is OUT for the whole last ranking day can't observe
        # those refs, so the guarantee doesn't apply to them (director, 2026-07-20 — e.g.
        # Morgan, currently available Day 1 only; if their availability grows to cover
        # the last ranking day they're held to the guarantee again automatically).
        from coaching_solver import coach_available as _coach_avail
        _coach_by_name = {c["name"]: c for c in data["coaches"]}
        _rank = _cohort_cov(data, plan).get("Ranking")
        if _rank:
            for _cn, _c in _rank["coverage"].items():
                _cobj = _coach_by_name.get(_cn)
                if (_last_rank_day is not None and _cobj is not None
                        and not _coach_avail(_cobj, _last_rank_day)):
                    continue
                _miss4 = [m for m in _c["missing"] if m in _R4]
                if _miss4:
                    vr.add_hard("Ranking Coverage",
                                f"{_cn}: missing {len(_miss4)} Day-4-active rankable "
                                f"ref(s) — {', '.join(_miss4[:3])}"
                                + (" …" if len(_miss4) > 3 else ""))

    return vr
