"""Adapt the workbook must-see pass to exact IDs supplied in a Firebase request."""
from collections import defaultdict

from coaching_solver import _is_onsite, coach_available_at
from halfgame_planner import COACHING, COACH_PER_GAME_CEILING, MENTORING, RANKING


def ensure_coach_sees(data, plan, ref_assignments, *, required):
    """Schedule outstanding observations by swap, split or an available slot."""
    if not required:
        return 0

    appts = plan.get("appointments", [])
    coach_by_name = {c["name"]: c for c in data["coaches"]}
    _held = set(data.get("held_days", []))
    _locked = set(data.get("locked_days", []))
    _finals = set(data.get("finals_days", []))
    solved = [d for d in range(1, 6)
              if d not in _locked and d not in _held and d not in _finals]

    # ref display -> list of (day, slot, field) it plays on solved days
    def _disp(a):
        r = a["ref"]
        return r["display"] if isinstance(r, dict) else r
    ref_games = defaultdict(list)
    for a in ref_assignments:
        if a["day"] in solved and a["game"].get("field") is not None:
            ref_games[_disp(a)].append((a["day"], a["game"]["slot"], a["game"]["field"]))

    # slot-position index per day (run guard)
    dsp = {}
    for d in solved:
        ts = sorted({a["slot"] for a in appts if a["day"] == d})
        dsp[d] = {t: i for i, t in enumerate(ts)}

    def _rankable_of(a):
        return set(a.get("rankable_here", []))

    added = 0
    for cname, wanted in required.items():
        coach = coach_by_name.get(cname)
        if not coach:
            continue
        for ref_key in wanted:
            my = [a for a in appts if a["coach_name"] == cname]
            # already seen this ref on any of the coach's observations?
            if any(ref_key in _rankable_of(a) for a in my):
                continue
            # candidate games where the ref plays (solved days)
            cand_games = set(ref_games.get(ref_key, ()))
            if not cand_games:
                continue

            def _my_at(d, slot):
                return [a for a in appts if a["coach_name"] == cname
                        and a["day"] == d and a["slot"] == slot]

            def _seen_excluding(exclude):
                s = set()
                for a in appts:
                    if a["coach_name"] == cname and a is not exclude:
                        s |= _rankable_of(a)
                return s

            def _active_on(d, slot, field):
                return sum(1 for a in appts if a["day"] == d and a["slot"] == slot
                           and a["field"] == field and a["purpose"] in (COACHING, MENTORING, RANKING)
                           and _is_onsite(a["coach"], d, slot))

            def _makes_long_run(d, slot):
                occ = {a["slot"] for a in appts if a["coach_name"] == cname and a["day"] == d}
                pos = sorted(dsp[d][s] for s in (occ | {slot}) if s in dsp[d])
                run = best = 1
                for i in range(1, len(pos)):
                    run = run + 1 if pos[i] == pos[i - 1] + 1 else 1
                    best = max(best, run)
                return best > 5

            def _game_obj(d, slot, field):
                for a in ref_assignments:
                    if a["day"] == d and a["game"]["slot"] == slot and a["game"].get("field") == field:
                        return a["game"]
                return None

            def _mk(d, slot, field):
                g = _game_obj(d, slot, field)
                if g is None:
                    return None
                refs = [x["ref"] for x in ref_assignments
                        if x["day"] == d and x["game"]["slot"] == slot and x["game"].get("field") == field]
                rank = sorted(r["display"] for r in refs
                              if isinstance(r, dict) and r.get("rankable"))
                return dict(coach=coach, coach_name=cname, day=d, slot=slot, field=field,
                            division=g.get("division"), team1=g.get("team1"), team2=g.get("team2"),
                            refs=refs, rankable_here=rank, purpose=RANKING, half=False,
                            rank_new=[], assess_new=[], enhanced_here=[])

            placed = False
            cg = sorted(cand_games, key=lambda k: (k[0], str(k[1]), k[2] or 0))

            # Priority 1: swap a redundant obs in the ref's slot
            for (d, slot, field) in cg:
                if not (coach_available_at(coach, d, slot) and _is_onsite(coach, d, slot)):
                    continue
                for a in _my_at(d, slot):
                    if a["field"] == field or a.get("purpose") != RANKING:
                        continue
                    if _rankable_of(a) <= _seen_excluding(a):   # redundant → safe to move
                        nobs = _mk(d, slot, field)
                        if nobs is None:
                            continue
                        appts.remove(a); appts.append(nobs)
                        added += 1; placed = True
                        print(f"  Must-see: {cname} → swapped D{d} {str(slot)[:5]} "
                              f"F{a['field']}→F{field} to observe {ref_key}")
                        break
                if placed:
                    break
            if placed:
                continue

            # Priority 2: add a pitch in a slot the coach already occupies —
            # as a two-half split (both obs half=True, distinct pitches), the
            # model's sanctioned way to watch two games in one slot. Never
            # splits a mentoring slot (mentoring needs full presence).
            for (d, slot, field) in cg:
                if not data["settings"].get("half_games"):
                    break                    # full games only: no half-splits
                here = _my_at(d, slot)
                if len(here) != 1 or here[0].get("half"):
                    continue
                if here[0].get("purpose") == MENTORING:
                    continue
                if any(a["field"] == field for a in here):
                    continue
                if not (coach_available_at(coach, d, slot) and _is_onsite(coach, d, slot)):
                    continue
                if _active_on(d, slot, field) >= COACH_PER_GAME_CEILING:
                    continue
                nobs = _mk(d, slot, field)
                if nobs is None:
                    continue
                here[0]["half"] = True
                nobs["half"] = True
                appts.append(nobs); added += 1; placed = True
                print(f"  Must-see: {cname} → added D{d} {str(slot)[:5]} F{field} "
                      f"(2nd pitch, half-split) to observe {ref_key}")
                break
            if placed:
                continue

            # Priority 3: add in a free slot (only if it keeps the run ≤5)
            for (d, slot, field) in cg:
                if _my_at(d, slot):
                    continue
                if not (coach_available_at(coach, d, slot) and _is_onsite(coach, d, slot)):
                    continue
                if _makes_long_run(d, slot) or _active_on(d, slot, field) >= COACH_PER_GAME_CEILING:
                    continue
                nobs = _mk(d, slot, field)
                if nobs is None:
                    continue
                appts.append(nobs); added += 1; placed = True
                print(f"  Must-see: {cname} → added D{d} {str(slot)[:5]} F{field} "
                      f"(free slot) to observe {ref_key}")
                break
            if not placed:
                print(f"  Must-see: {cname} — could NOT place an observation of "
                      f"{ref_key} without displacing coverage or breaking the run cap.")
    return added
