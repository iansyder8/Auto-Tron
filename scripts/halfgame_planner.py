"""
halfgame_planner.py — "half-game ranking" thought-experiment planner.

Premise: a RANKING observation only needs half a game, so a ranking coach can
rank referees in up to TWO games within a single work slot (first half of one,
second half of another). Coaching an upgrade and working alongside another coach
still need the whole game.

This module starts from the real coaching plan (production solve_coaching, which
schedules all coaches including dev/senior pairing and upgrade focus), then adds
half-game ranking "top-ups" in the ranking coaches' free work slots until every
ranking coach has seen every rankable referee. Each appointment is tagged with a
purpose so it can be written to per-coach sheets.

Public API:
    plan_halfgame(data, ref_assignments) -> dict:
        {
          "appointments": [ {coach, coach_name, day, slot, field, division,
                             team1, team2, refs (all on game), rankable_here,
                             purpose, half (bool), rank_new (list)} , ... ],
          "ranking_coaches": [names],
          "coverage": {coach_name: {"seen": n, "total": N, "missing": [displays]}},
          "all_rankable": [displays],
        }

Purposes: "Ranking" (may be half a game), "Coaching" (4* upgrade — full game),
"Working with other coaches" (senior alongside a developing coach — full game).
"""
from collections import defaultdict

from coaching_solver import (
    _parse_focus, CYCLE, _is_in_cycle_work, _effective_pitches,
    coach_is_ranking, coach_has_coach_coaches,
    _is_onsite, coach_available, coach_available_at, coach_remote_at,
    upgrade_target_level, coach_can_vote,
)

ASSESSING = "Assessing"   # observing a "*" upgrade candidate for the FIRST time (remote OK)
RANKING = "Ranking"       # observing a rankable ref (remote OK, may be half a game)
COACHING = "Coaching"     # a SECOND+ look at an upgrade candidate — nice-to-have, in-person
MENTORING = "Working with other coaches"   # senior alongside a developing coach, in-person

# Activities possible on video (remote). Coaching and mentoring need presence.
REMOTE_OK = {ASSESSING, RANKING}

# Half-game allocation is OPT-IN (director, 2026-12-14). By default every coach
# observation is a FULL game: one game per coach per slot. The two caps below only
# apply when half games are switched on ("Coach half games" = Yes in Scheduler
# Settings, or build_all.py --half-games on); otherwise both are 1.
MAX_RANK_PER_SLOT = 2   # half-games ENABLED (new model, 2026-07-10): up to TWO
                        # ranking-only half-games per slot, for the reach needed to
                        # meet the HARD ranking-coverage guarantee.
RANK_LEAD_PER_SLOT = 2  # a "Ranking Lead" splits each slot into this many part-game
                        # ranking observations (2 = halves). Thirds (3) aren't
                        # physically watchable, so halves is the cap.
BALANCE_DAYS3 = True    # Day 3+ per-day equal-coverage balancing pass (director: Days 1-2
                        # ranking numbers can shift, but must MATCH at end of Days 3
                        # & 4). Uses the non-lead ranking coaches active that day.
BALANCE_K = 2           # target ranking inputs per ref per day on Days 3+ (director: "two
                        # ranking inputs per day per referee" from Avery/Casey/Blake).
COACH_PER_GAME_CEILING = 4  # soft-model safety ceiling on on-site coaches per game
                        # (coaches-per-game is otherwise a soft preference now).


def half_games_enabled(data):
    """True only when the director has opted in to half-game coach allocation.
    Default (no setting) is False: coaches are allocated to full games."""
    return bool(((data or {}).get("settings") or {}).get("half_games", False))


def _is_ranking_coach(c):
    # Ranking flag, a Ranking focus, OR a Ranking assignment from the rules tab.
    return coach_is_ranking(c)


def _has_coach_coaches(c):
    return coach_has_coach_coaches(c)


# _is_onsite / coach_available_at / coach_remote_at are imported from coaching_solver
# so the half-game planner honours the SAME per-day 'Day N Availability' rules
# (Out windows + Remote) as the base solve — its own stale copy used to place
# coaches (e.g. Avery) into slots they were marked Out for.


def _rankable_on(game_refs, day=None):
    """Refs on a game that are rankable. If ``day`` is given, only those rankable
    ON THAT DAY (per the decreasing per-day 'Rank Day N' list); else any day."""
    if day is None:
        return {r["display"] for r in game_refs if r.get("rankable")}
    return {r["display"] for r in game_refs if day in r.get("rank_days", ())}


def _upgrade_on(game_refs):
    """Upgrade candidates (a '*' badge) present on a game — these get assessed."""
    return {r["display"] for r in game_refs if r.get("upgrade_status")}


def _enhanced_on(game_refs):
    """Refs flagged 'Enhanced Coaching' — remote-area refs who should receive
    MORE coaching than others."""
    return {r["display"] for r in game_refs if r.get("enhanced")}


def plan_halfgame(data, ref_assignments):
    from coaching_solver import solve_coaching

    # Canonicalise the referee-assignment order up front. The referee solver's
    # final LIST order is not guaranteed byte-stable run-to-run (later passes may
    # reorder equal-membership assignments), and several coaching passes below
    # break ties by "first in iteration order" (e.g. max(games, ...), for a in
    # assigns). Sorting on a value-based key here makes every downstream
    # iteration deterministic without touching the exported referee assignments
    # (this rebinds the local list only; the caller's list is untouched).
    def _canon_asgn_key(a):
        g = a.get("game", {})
        return (
            a.get("day"),
            str(g.get("slot")),
            str(g.get("field")),
            str(g.get("division")),
            str(g.get("team1")),
            str(g.get("team2")),
            str(a.get("ref", {}).get("display")),
        )
    ref_assignments = sorted(ref_assignments, key=_canon_asgn_key)

    coaches = data["coaches"]
    # Full games by default; half-game splits only when opted in.
    _HALF = half_games_enabled(data)
    _max_rank = MAX_RANK_PER_SLOT if _HALF else 1
    _lead_rank = RANK_LEAD_PER_SLOT if _HALF else 1
    _held = set(data.get("held_days", []))
    _locked = set(data.get("locked_days", []))
    _finals = set(data.get("finals_days", []))
    # Coaching (incl. upgrade assessment + mentoring) runs on the finals day too;
    # RANKING does not (it must be complete before the finals day). Locked days
    # are already done.
    appointable = [d for d in range(1, 6)
                   if d not in _locked and (d not in _held or d in _finals)]
    ranking_days = set(d for d in appointable if d not in _finals)
    idx = {c["name"]: i for i, c in enumerate(coaches)}
    ranking_coaches = [c for c in coaches if _is_ranking_coach(c)]
    dev_names = {c["name"] for c in coaches if c.get("developing")}

    ref_by_day = defaultdict(list)
    for a in ref_assignments:
        ref_by_day[a["day"]].append(a)
    game_refs = defaultdict(list)
    for a in ref_assignments:
        game_refs[id(a["game"])].append(a["ref"])

    all_rankable = [r for r in data["referees"] if r.get("rankable")]
    rankable_disp = {r["display"] for r in all_rankable}
    N = len(all_rankable)

    # ── Per-coach ranking days & targets (per-day decreasing list) ─────────────
    # A coach RANKS on day d when their day-d focus is ranking OR blank (general
    # coverage); a specific non-ranking focus (Coach Coaches, a cohort) that day
    # means no ranking. Each coach's coverage TARGET is the refs rankable on any
    # day they rank (so a coach doing e.g. Coach-Coaches on Days 1-2 and Ranking
    # on Days 3-4 is only graded against Days 3-4's — reduced — list).
    from coaching_solver import coach_cohort_specs_for_day

    def _ranks_on_day(coach, d):
        specs = coach_cohort_specs_for_day(coach, d)
        return (not specs) or any(s["type"] == "ranking" for s in specs)

    def _has_ranking_focus(coach, d):
        """True if the coach's day-d focus EXPLICITLY includes ranking (Ranking or
        Ranking Lead) — such days prioritise ranking over upgrade-assessing so the
        slot stays free for ranking coverage/balancing."""
        return any(s["type"] == "ranking"
                   for s in coach_cohort_specs_for_day(coach, d))

    def _mentor_focus_day(coach, d):
        """True if the coach's day-d focus is EXCLUSIVELY 'Coach Coaches' — a
        dedicated mentor that day (director, 2026-07-21: Blake is Coach-Coaches all days
        and should MENTOR, not assess/rank). On such a day, mentoring a developing
        coach is their primary purpose, above upgrade-assessing; upgrade coverage is
        still guaranteed by the daily upgrade-coverage pass (3g), which re-pulls a
        voting coach where a candidate would otherwise go unseen."""
        specs = coach_cohort_specs_for_day(coach, d)
        if not specs:
            return False
        types = {s["type"] for s in specs}
        return types == {"coach_coaches"}

    # coach_rank_days drives each coach's OWN coverage sweep (_place_topups + the
    # coverage target). A Ranking Lead's sweep is their LEAD days only (Days 1-2),
    # where they must see EVERY ref — so we keep their sweep scoped to those days.
    # Their full-game ranking on other days (Days 3-4) is handled entirely by the
    # balancing pass (its `active` set adds any coach whose focus is ranking that
    # day), so it never dilutes the lead-day sweep.
    def _rank_days_for(c):
        # A coach only carries a ranking-coverage duty on days they're actually
        # AVAILABLE (director, 2026-07-20): a coach out for a whole day (e.g. Morgan, only
        # available Day 1) can't rank the pool, so those days don't count toward
        # their target — and if their availability grows later, they're re-included
        # automatically (no code change).
        if c.get("ranking_lead"):
            return {d for d in (set(c.get("lead_days", set())) & ranking_days)
                    if coach_available(c, d)}
        return {d for d in ranking_days
                if _ranks_on_day(c, d) and coach_available(c, d)}

    coach_rank_days = {c["name"]: _rank_days_for(c) for c in ranking_coaches}

    def _half_day(c, d):
        """A Ranking Lead's lead days: flexible break timing, and (only when half
        games are switched on) two half-game rankings per slot. Else full games."""
        return bool(c.get("ranking_lead")) and d in set(c.get("lead_days", set()))

    # A ref can only be seen on a day they actually play, so the target intersects
    # rankable-that-day with playing-that-day.
    refs_playing_on = {d: {a["ref"]["display"] for a in ref_by_day.get(d, [])}
                       for d in ranking_days}

    def _target_for(cname):
        days = coach_rank_days.get(cname, set())
        t = set()
        for r in all_rankable:
            for d in (r.get("rank_days", set()) & days):
                if r["display"] in refs_playing_on.get(d, set()):
                    t.add(r["display"])
                    break
        return t

    target = {c["name"]: _target_for(c["name"]) for c in ranking_coaches}

    # ── 1. Real production coaching plan (all coaches) ────────────────────────
    production = solve_coaching(data, ref_assignments)

    # Which developing coaches share each game (for pairing labels)
    dev_on_game = defaultdict(set)
    for a in production:
        if a["coach"]["name"] in dev_names:
            dev_on_game[(a["day"], a["game"]["slot"], a["game"].get("field"))].add(
                a["coach"]["name"])

    appts = []

    # ── Frozen sightings from LOCKED (completed) days ─────────────────────────
    # data["locked_coach_actuals"] records where each coach actually was on a
    # locked day (captured from the live coaching grid). Injected here — before
    # any planning pass — so every seen-set below (ranking coverage, panel full
    # coverage, must-see, upgrade voting) counts what already happened. These
    # records are history: flagged locked=True, never moved or filtered, and the
    # live-write/appointment map skips locked days anyway.
    _coach_by_name_l = {c["name"]: c for c in coaches}
    _locked_game_at = {}
    for _a in ref_assignments:
        if _a["day"] in _locked:
            _g = _a["game"]
            _locked_game_at[(_a["day"], str(_g.get("slot"))[:5],
                             _g.get("field"))] = _g
    _n_inj = 0
    for _rec in data.get("locked_coach_actuals", []) or []:
        _c = _coach_by_name_l.get(_rec.get("coach_name"))
        _g = _locked_game_at.get((_rec.get("day"), str(_rec.get("slot"))[:5],
                                  _rec.get("field")))
        if _c is None or _g is None:
            continue
        _refs = game_refs[id(_g)]
        appts.append(dict(
            coach=_c, coach_name=_c["name"], day=_rec["day"], slot=_g["slot"],
            field=_g.get("field"), division=_g.get("division"),
            team1=_g.get("team1"), team2=_g.get("team2"), refs=_refs,
            rankable_here=sorted(_rankable_on(_refs, _rec["day"])),
            purpose=_rec.get("purpose") or "Coaching",
            half=bool(_rec.get("half", False)), locked=True,
            rank_new=[], assess_new=[],
            enhanced_here=sorted(_enhanced_on(_refs)),
        ))
        _n_inj += 1
    if _n_inj:
        print(f"  Locked-day coaching history: {_n_inj} frozen observation(s) "
              f"injected (coverage counts them; they are never re-planned).")

    # Track, per ranking coach, what they've seen and how each work slot is used.
    # A work slot holds TWO halves. Coaching and pairing are unsplittable: they
    # fill the whole slot (block it). A ranking observation is splittable: a slot
    # used for ranking can hold up to two half-game rankings on two pitches. So a
    # slot is either (a) blocked by one coaching/pairing full game, or (b) a
    # ranking slot holding one or two half-game rankings.
    seen = {c["name"]: set() for c in ranking_coaches}
    slot_block = {c["name"]: set() for c in ranking_coaches}         # (day,slot) coaching/pairing
    slot_halves = {c["name"]: defaultdict(int) for c in ranking_coaches}  # (day,slot)->halves used
    slot_games = {c["name"]: defaultdict(set) for c in ranking_coaches}   # (day,slot)->{gids used}
    prod_rank_appt = {c["name"]: {} for c in ranking_coaches}        # (day,slot)->production ranking appt

    rc_names = {c["name"] for c in ranking_coaches}
    coach_by_name = {c["name"]: c for c in coaches}
    assessed = {c["name"]: set() for c in ranking_coaches}   # upgrade refs already assessed
    # Active in-person coaches (coaching / mentoring) per game — capped at 2. A
    # coach on an already-full game just ranks passively (which doesn't crowd).
    game_active = defaultdict(int)   # (day, slot, field) -> active count

    # ── 2. Import each ranking coach's production observations (full game) ─────
    # Processed per coach in chronological order so the FIRST time a coach sees an
    # upgrade candidate is Assessing (the requirement) and later looks are
    # Coaching (nice-to-have). Only Ranking is splittable into half-games;
    # Assessing / Coaching / Mentoring take the whole game. Remote coaches can
    # only Assess or Rank (video); Coaching and Mentoring need them on-site.
    prod_by_coach = defaultdict(list)
    for a in production:
        if a["coach"]["name"] in rc_names:
            prod_by_coach[a["coach"]["name"]].append(a)

    for c in ranking_coaches:
        cname = c["name"]
        cc = _has_coach_coaches(c)
        obs = sorted(prod_by_coach[cname],
                     key=lambda a: (a["day"], a["game"]["slot"],
                                    a["game"].get("field") or 0))
        for a in obs:
            g = a["game"]
            refs = game_refs[id(g)]
            keyf = (a["day"], g["slot"], g.get("field"))
            key = (a["day"], g["slot"])
            onsite = _is_onsite(c, a["day"], g["slot"])
            upgrade_here = _upgrade_on(refs)
            rankable_here = _rankable_on(refs, a["day"])
            new_assess = upgrade_here - assessed[cname]

            crowded = game_active[keyf] >= 2           # already two active coaches
            ranking_ok = a["day"] in ranking_days      # no ranking on the finals day
            # A dedicated-mentor day (focus exclusively Coach Coaches, e.g. Blake):
            # mentoring a developing coach on this game is the primary purpose, above
            # upgrade-assessing/ranking. Upgrade coverage is still guaranteed by pass
            # 3g. Only when no developing coach is on the game does it fall through to
            # assessing/ranking so the observation still does something useful.
            if (_mentor_focus_day(c, a["day"]) and onsite
                    and dev_on_game.get(keyf) and not crowded):
                purpose = MENTORING
            # On any day a coach's focus is explicitly RANKING (incl. a Ranking
            # Lead's lead days), ranking takes priority over assessing/coaching so
            # the slot stays free for ranking coverage/balancing.
            elif _has_ranking_focus(c, a["day"]) and rankable_here and ranking_ok:
                purpose = RANKING
            elif new_assess:
                purpose = ASSESSING                    # requirement — remote OK
            elif onsite and (upgrade_here & assessed[cname]) and not crowded:
                purpose = COACHING                     # 2nd+ look — in-person
            elif rankable_here and ranking_ok:
                purpose = RANKING
            elif onsite and dev_on_game.get(keyf) and not crowded:
                purpose = MENTORING                    # (cc or incidental) present
            elif ranking_ok:
                purpose = RANKING
            else:
                # Finals day: no ranking, and this game gives this coach no
                # upgrade/mentoring role — skip the observation entirely.
                continue
            if purpose in (COACHING, MENTORING):
                game_active[keyf] += 1
            # A full game assesses every upgrade candidate present.
            assessed[cname] |= upgrade_here

            rk = rankable_here
            new = sorted(rk - seen[cname])
            seen[cname] |= rk
            appt = dict(
                coach=c, coach_name=cname, day=a["day"], slot=g["slot"],
                field=g.get("field"), division=g.get("division"),
                team1=g.get("team1"), team2=g.get("team2"), refs=refs,
                rankable_here=sorted(rk), purpose=purpose, half=False,
                rank_new=new, assess_new=sorted(new_assess),
                enhanced_here=sorted(_enhanced_on(refs)),
            )
            appts.append(appt)
            if purpose == RANKING:                     # splittable
                slot_halves[cname][key] = 1
                slot_games[cname][key].add(id(g))
                prod_rank_appt[cname][key] = appt
            else:                                      # full game — blocks slot
                slot_block[cname].add(key)

    # ── 3. Ranking top-ups to close coverage gaps ─────────────────────────────
    # Prefer FULL-game observations in free work slots; only SPLIT a slot (two
    # half-games on two pitches) when no free slot can cover a still-unseen ref.
    # Half-game flags are normalised at the end from actual per-slot occupancy.
    def _place_topups(c, cname, phase, allow_split):
        # On a Ranking Lead's lead days they split each slot into TWO half-game
        # rankings (two pitches) to see as many refs as possible; every other case
        # is one full-game ranking per slot.
        _tgt = target.get(cname, set())
        changed = True
        while changed and len(seen[cname] & _tgt) < len(_tgt):
            changed = False
            for d in appointable:
                # only the days THIS coach ranks, and only where refs are still
                # rankable that day (per-day decreasing list)
                if d not in coach_rank_days.get(cname, set()):
                    continue
                _cap = _lead_rank if _half_day(c, d) else _max_rank
                assigns = ref_by_day[d]
                slots = sorted(set(a["game"]["slot"] for a in assigns))
                for si, slot in enumerate(slots):
                    # Half-game (lead) days: flexible break timing — may use ANY
                    # slot (the ≤4-run pass still gives the same time off). Full-game
                    # days follow the fixed work-4-rest-1 cadence.
                    if not _half_day(c, d) and not _is_in_cycle_work(si, phase):
                        continue
                    key = (d, slot)
                    if key in slot_block[cname]:
                        continue
                    occ = slot_halves[cname][key]
                    if not allow_split and occ != 0:
                        continue                 # free slots only in this pass
                    if occ >= _cap:
                        continue
                    games = {}
                    for a in assigns:
                        if a["game"]["slot"] != slot:
                            continue
                        if id(a["game"]) in slot_games[cname][key]:
                            continue
                        ap = _effective_pitches(c, a["game"])
                        if ap is not None and a["game"].get("field") not in ap:
                            continue
                        games[id(a["game"])] = a["game"]
                    if not games:
                        continue
                    best = max(games, key=lambda g: len(
                        _rankable_on(game_refs[g], d) - seen[cname]))
                    gain = _rankable_on(game_refs[best], d) - seen[cname]
                    if not gain:
                        continue
                    g = games[best]
                    refs = game_refs[best]
                    seen[cname] |= _rankable_on(refs, d)
                    slot_halves[cname][key] += 1
                    slot_games[cname][key].add(best)
                    appts.append(dict(
                        coach=c, coach_name=cname, day=d, slot=slot,
                        field=g.get("field"), division=g.get("division"),
                        team1=g.get("team1"), team2=g.get("team2"), refs=refs,
                        rankable_here=sorted(_rankable_on(refs, d)),
                        purpose=RANKING, half=False, rank_new=sorted(gain),
                        assess_new=[], enhanced_here=sorted(_enhanced_on(refs)),
                    ))
                    changed = True

    for c in ranking_coaches:
        cname = c["name"]
        phase = idx[cname] % CYCLE
        _place_topups(c, cname, phase, allow_split=False)   # full games first
        if _HALF:                                           # opt-in only
            _place_topups(c, cname, phase, allow_split=True)  # split only if needed

    # ── 3a2. Ranking-Lead mop-up (set-cover) ─────────────────────────────────
    # A Ranking Lead sees only 2 games per slot, so the greedy can leave a few
    # target refs stranded in the games it didn't pick. For each still-missing
    # ref, swap one of the coach's REDUNDANT half-games (whose rankable refs are
    # all still seen elsewhere) in a slot where the missing ref plays onto that
    # ref's game — gaining the ref at no coverage cost. Repeat until stable.
    def _mop_up_lead(c, cname):
        # The half-game sweep is the LEAD days only (Days 1-2); Days 3+ are handled
        # by the balancing pass, so scope this mop-up to the lead days.
        _lead = set(c.get("lead_days", set())) & ranking_days
        tgt = {r["display"] for r in all_rankable
               if (r.get("rank_days", set()) & _lead)
               and any(r["display"] in refs_playing_on.get(dd, set()) for dd in _lead)}
        cap = _lead_rank
        # (day, slot, field) -> gid, to manage slot_games precisely on swaps.
        g_by_dsf = {}
        for d in _lead:
            for a in ref_by_day.get(d, []):
                g = a["game"]
                g_by_dsf[(d, g["slot"], g.get("field"))] = id(g)

        def _my_ranking():
            return [a for a in appts
                    if a["coach_name"] == cname and a["purpose"] == RANKING]

        def _seen_now():
            # LEAD-DAY-SCOPED: a Ranking Lead must see every ref WITHIN their lead
            # days, so only lead-day observations count toward the sweep (seeing a
            # ref on Day 3-4 doesn't discharge the Days 1-2 requirement).
            s = set()
            for a in appts:
                if a["coach_name"] == cname and a["day"] in _lead:
                    s.update(a["rankable_here"])
            return s

        def _place(d, g, gid, key):
            refs = game_refs[gid]
            rk = _rankable_on(refs, d)
            slot_halves[cname][key] += 1
            slot_games[cname][key].add(gid)
            appts.append(dict(
                coach=c, coach_name=cname, day=d, slot=g["slot"],
                field=g.get("field"), division=g.get("division"),
                team1=g.get("team1"), team2=g.get("team2"), refs=refs,
                rankable_here=sorted(rk), purpose=RANKING, half=False,
                rank_new=sorted(rk - seen[cname]), assess_new=[],
                enhanced_here=sorted(_enhanced_on(refs)),
            ))

        for _ in range(400):
            seen[cname] = _seen_now()
            missing = tgt - seen[cname]
            if not missing:
                break
            progressed = False
            for rdisp in list(missing):
                # every game (on the coach's LEAD days, pitch-ok) where rdisp is rankable
                cands = []
                for d in _lead:
                    for a in ref_by_day.get(d, []):
                        g = a["game"]; gid = id(g)
                        if rdisp not in _rankable_on(game_refs[gid], d):
                            continue
                        ap = _effective_pitches(c, g)
                        if ap is not None and g.get("field") not in ap:
                            continue
                        key = (d, g["slot"])
                        if key in slot_block[cname] or gid in slot_games[cname][key]:
                            continue
                        cands.append((d, g, gid, key))
                # prefer a slot with a free half; else swap a redundant obs
                cands.sort(key=lambda x: slot_halves[cname][x[3]])
                for d, g, gid, key in cands:
                    if slot_halves[cname][key] < cap:
                        _place(d, g, gid, key)
                        progressed = True
                        break
                    # find a redundant obs in this slot (its refs all covered by
                    # this coach's OTHER observations) to swap out
                    mine_here = [a for a in _my_ranking()
                                 if (a["day"], a["slot"]) == key]
                    victim = None
                    for a in mine_here:
                        others = set()
                        for b in appts:
                            if b["coach_name"] == cname and b is not a:
                                others.update(b["rankable_here"])
                        if set(a["rankable_here"]) <= others:
                            victim = a
                            break
                    if victim is None:
                        continue
                    vgid = g_by_dsf.get((victim["day"], victim["slot"], victim["field"]))
                    appts.remove(victim)
                    slot_halves[cname][key] -= 1
                    if vgid is not None:
                        slot_games[cname][key].discard(vgid)
                    seen[cname] = _seen_now()
                    _place(d, g, gid, key)
                    progressed = True
                    break
                if progressed:
                    break

                # ── 2-step CHAIN swap ──────────────────────────────────────
                # No directly-redundant victim: swap out an observation for the
                # missing ref's game, then re-cover the displaced ref(s) in a slot
                # where the coach still has a free half. Only commit if every
                # displaced ref can be re-placed (net gain = +rdisp, no loss).
                for d, g, gid, key in cands:
                    if slot_halves[cname][key] < cap:
                        continue
                    for victim in [a for a in _my_ranking()
                                   if (a["day"], a["slot"]) == key]:
                        others = set()
                        for b in appts:
                            if b["coach_name"] == cname and b is not victim:
                                others.update(b["rankable_here"])
                        lost = set(victim["rankable_here"]) - others - {rdisp}
                        free = {k: cap - slot_halves[cname][k]
                                for k in {(dd, a2["game"]["slot"])
                                          for dd in _lead
                                          for a2 in ref_by_day.get(dd, [])}}
                        free[key] = free.get(key, 0)   # victim's slot stays full (g fills it)
                        plan_reps, ok = [], True
                        for u in lost:
                            found = None
                            for dd in _lead:
                                for a2 in ref_by_day.get(dd, []):
                                    g2 = a2["game"]; g2id = id(g2)
                                    k2 = (dd, g2["slot"])
                                    if u not in _rankable_on(game_refs[g2id], dd):
                                        continue
                                    ap2 = _effective_pitches(c, g2)
                                    if ap2 is not None and g2.get("field") not in ap2:
                                        continue
                                    if k2 in slot_block[cname] or g2id in slot_games[cname][k2]:
                                        continue
                                    if free.get(k2, 0) > 0:
                                        found = (dd, g2, g2id, k2); break
                                if found:
                                    break
                            if not found:
                                ok = False; break
                            plan_reps.append(found); free[found[3]] -= 1
                        if not ok:
                            continue
                        # commit the chain
                        vgid = g_by_dsf.get((victim["day"], victim["slot"], victim["field"]))
                        appts.remove(victim)
                        slot_halves[cname][key] -= 1
                        if vgid is not None:
                            slot_games[cname][key].discard(vgid)
                        seen[cname] = _seen_now()
                        _place(d, g, gid, key)
                        for dd, g2, g2id, k2 in plan_reps:
                            seen[cname] = _seen_now()
                            _place(dd, g2, g2id, k2)
                        progressed = True
                        break
                    if progressed:
                        break
                if progressed:
                    break
            if not progressed:
                break
        seen[cname] = _seen_now()

    for c in ranking_coaches:
        if c.get("ranking_lead"):
            _mop_up_lead(c, c["name"])

    # ── 3a3. Day 3+ balancing ────────────────────────────────────────────────
    # From Day 3 the (reduced) list must be ranked by the SAME number of coaches
    # per ref each day. Step 1: each active (non-lead) ranking coach covers that
    # day's list ON THAT DAY (full games), so refs aren't split across days.
    # Step 2: equalise — trim any ref watched by more coaches than the day's
    # common level down to it ("park a coach as don't-rank" = drop that ref from
    # their observation) so every ref on the day gets an identical coach count.
    def _balance_day(d):
        # Every ranking coach whose focus is ranking (or general) that day. A
        # Ranking Lead is ALSO available on Days 3-4 (director) and adds to the inputs
        # as a normal full-game ranker; their half-game sweep stays Days 1-2 only.
        active = [c for c in ranking_coaches
                  if _ranks_on_day(c, d) and coach_available(c, d)]
        if not active:
            return
        playing = {a["ref"]["display"] for a in ref_by_day.get(d, [])}
        target_d = {r["display"] for r in all_rankable
                    if d in r.get("rank_days", set()) and r["display"] in playing}
        if not target_d:
            return
        K = min(BALANCE_K, len(active))     # inputs per ref per day, capped by #coaches
        cby = {c["name"]: c for c in active}
        gid_by_sf = {}
        for a2 in ref_by_day.get(d, []):
            g = a2["game"]
            gid_by_sf[(g["slot"], g.get("field"))] = id(g)

        def _obs(cname):
            return [a for a in appts if a["coach_name"] == cname
                    and a["day"] == d and a["purpose"] == RANKING]

        # Rebuild from scratch: clear active coaches' day-d ranking obs, free slots.
        for cname in cby:
            for a in _obs(cname):
                key = (d, a["slot"])
                gid = gid_by_sf.get((a["slot"], a.get("field")))
                appts.remove(a)
                slot_halves[cname][key] = max(0, slot_halves[cname][key] - 1)
                if gid is not None:
                    slot_games[cname][key].discard(gid)
        ref_cov = defaultdict(set)          # ref -> set of coaches covering it today

        # Step 1 — cover every ref up to K DISTINCT coaches. Repeatedly let the
        # least-loaded coach take the game adding the most refs that still need
        # more coverage (and that the coach isn't already covering).
        guard = 0
        while guard < 3000:
            guard += 1
            need = {r for r in target_d if len(ref_cov.get(r, set())) < K}
            if not need:
                break
            placed = False
            for c in sorted(active, key=lambda cc: len(_obs(cc["name"]))):
                cname = c["name"]; cap = _max_rank
                best, best_gain = None, 0
                for a2 in ref_by_day.get(d, []):
                    g = a2["game"]; gid = id(g); key = (d, g["slot"])
                    if key in slot_block[cname] or gid in slot_games[cname][key]:
                        continue
                    if not coach_available_at(c, d, g["slot"]):
                        continue          # coach is Out for this slot
                    if slot_halves[cname][key] >= cap:
                        continue
                    ap = _effective_pitches(c, g)
                    if ap is not None and g.get("field") not in ap:
                        continue
                    # refs on this game that still need coverage AND this coach
                    # isn't already ranking (each coach counts once per ref)
                    gain_set = {r for r in _rankable_on(game_refs[gid], d)
                                if r in need and cname not in ref_cov.get(r, set())}
                    if len(gain_set) > best_gain:
                        best, best_gain = (g, gid, key), len(gain_set)
                if best is None or best_gain == 0:
                    continue
                g, gid, key = best
                refs = game_refs[gid]; rk = _rankable_on(refs, d)
                slot_halves[cname][key] += 1
                slot_games[cname][key].add(gid)
                appts.append(dict(
                    coach=c, coach_name=cname, day=d, slot=g["slot"],
                    field=g.get("field"), division=g.get("division"),
                    team1=g.get("team1"), team2=g.get("team2"), refs=refs,
                    rankable_here=sorted(rk), purpose=RANKING, half=False,
                    rank_new=[], assess_new=[],
                    enhanced_here=sorted(_enhanced_on(refs)),
                ))
                for r in rk:
                    if r in target_d:
                        ref_cov[r].add(cname)
                placed = True
                break
            if not placed:
                break

        # Step 2 — equalise to K coaches/ref: park excess as "don't rank".
        for r in list(target_d):
            while len(ref_cov.get(r, set())) > K:
                drop = sorted(ref_cov[r])[-1]
                for a in _obs(drop):
                    if r in a["rankable_here"]:
                        a["rankable_here"] = [x for x in a["rankable_here"] if x != r]
                        break
                ref_cov[r].discard(drop)

    if BALANCE_DAYS3:
        for _d in sorted(x for x in ranking_days if x >= 3):
            _balance_day(_d)
        # recompute coverage after the rebuild so the summary is accurate
        for c in ranking_coaches:
            cname = c["name"]
            s = set()
            for a in appts:
                if a["coach_name"] == cname and a["purpose"] == RANKING:
                    s.update(a["rankable_here"])
            seen[cname] = s

    # ── 3b. Coach-Coaches mentoring pass ──────────────────────────────────────
    # A coach with the "Coach Coaches" focus is deliberately scheduled onto
    # games where a developing coach is observing, to mentor them (full game).
    # This is a SECONDARY duty: it runs after ranking coverage is secured, so it
    # only uses work slots the coach isn't already committed to and can never
    # cost ranking coverage. Reachable, respects the coach's pitch window.
    dev_game_by_slot = defaultdict(list)   # (day, slot) -> [(gid, game)]
    for d in appointable:
        for a in ref_by_day[d]:
            key = (a["day"], a["game"]["slot"], a["game"].get("field"))
            if dev_on_game.get(key):
                gg = (id(a["game"]), a["game"])
                if gg not in dev_game_by_slot[(d, a["game"]["slot"])]:
                    dev_game_by_slot[(d, a["game"]["slot"])].append(gg)

    # Active in-person coaches (coaching / mentoring) already committed per game,
    # so the mentoring pass never pushes a game past two active coaches.
    ACTIVE = {COACHING, MENTORING}
    game_active = defaultdict(int)
    for a in appts:
        if a["purpose"] in ACTIVE:
            game_active[(a["day"], a["slot"], a["field"])] += 1

    for c in ranking_coaches:
        if not _has_coach_coaches(c):
            continue
        cname = c["name"]
        phase = idx[cname] % CYCLE
        for d in appointable:
            assigns = ref_by_day[d]
            slots = sorted(set(a["game"]["slot"] for a in assigns))
            for si, slot in enumerate(slots):
                if not _is_in_cycle_work(si, phase):
                    continue
                key = (d, slot)
                # Mentoring needs physical presence: a remote coach cannot
                # mentor a developing coach over video, only once on-site.
                if not _is_onsite(c, d, slot):
                    continue
                # Only genuinely free slots (no coaching/pairing block, no
                # ranking half placed) — mentoring must not disturb coverage.
                if key in slot_block[cname] or slot_halves[cname][key] > 0:
                    continue
                # Pick a reachable developing-coach game to mentor on. Closest-level
                # mentoring was DROPPED (2026-07-10): there is NO near-peer priority
                # — a mentor works across all lower levels over the tournament.
                # Coaches-per-game is now soft, so a game already holding active
                # coaches is allowed (up to a safety ceiling) but de-prioritised.
                # Prefer the option that adds the most ranking coverage, then the
                # least-crowded game, then field for a deterministic order.
                eligible = []
                for gid, g in dev_game_by_slot.get((d, slot), []):
                    if gid in slot_games[cname][key]:
                        continue
                    if game_active[(d, slot, g.get("field"))] >= COACH_PER_GAME_CEILING:
                        continue
                    ap = _effective_pitches(c, g)
                    if ap is not None and g.get("field") not in ap:
                        continue
                    refs_g = game_refs[id(g)]
                    new_cov = len(_rankable_on(refs_g, d) - seen[cname])
                    crowd = game_active[(d, slot, g.get("field"))]
                    eligible.append((gid, g, new_cov, crowd))
                if not eligible:
                    continue
                eligible.sort(key=lambda e: (-e[2], e[3], e[1].get("field") or 0))
                chosen = eligible[0][1]
                game_active[(d, slot, chosen.get("field"))] += 1
                refs = game_refs[id(chosen)]
                rk = _rankable_on(refs, d)
                new = sorted(rk - seen[cname])
                seen[cname] |= rk
                slot_block[cname].add(key)
                slot_games[cname][key].add(id(chosen))
                appts.append(dict(
                    coach=c, coach_name=cname, day=d, slot=slot,
                    field=chosen.get("field"), division=chosen.get("division"),
                    team1=chosen.get("team1"), team2=chosen.get("team2"), refs=refs,
                    rankable_here=sorted(rk), purpose=MENTORING, half=False,
                    rank_new=new, assess_new=[],
                    enhanced_here=sorted(_enhanced_on(refs)),
                ))

    # ── 3b2. Enforce the coach consecutive-run limit (≤4 slots in a row) ───────
    # A cluster of games can leave an on-site coach observing 5+ consecutive
    # slots. Insert rests by dropping the least-critical observation whose
    # rankable referees are still covered by the coach elsewhere, so ranking
    # coverage is never lost. The limit is PHYSICAL: only ON-SITE observations
    # count toward the run — an off-site remote coach observes by video (uncapped),
    # but once on-site (past their release, e.g. the finals day) the ≤4 limit
    # applies to them too.
    MAX_CONSEC = 5   # 5-in-a-row tolerated (soft); trim only runs that reach 6+.
    MAX_CONSEC_DEV = 3   # developing coaches: max 3 games, then a break (director, 2026-07-21
                         # — reduce developing-coach workload). Trim runs that reach 4+.
    # Non-ranking observations are the most droppable; a developing coach's general
    # coaching outranks nothing, so it rests first.
    _crit = {MENTORING: 0, COACHING: 1, RANKING: 2, ASSESSING: 3}
    # Refs still in contention on the LAST ranking day (per the Rank Day columns):
    # the ranking guarantee only requires all-4 coverage of THESE. A coach's slot is
    # protected from resting only if it uniquely carries one of them.
    _rank_all_days = {dd for r in data["referees"] for dd in r.get("rank_days", ())}
    _last_rank_day = max(_rank_all_days) if _rank_all_days else None
    _R4 = ({r["display"] for r in data["referees"]
            if _last_rank_day in r.get("rank_days", ())}
           if _last_rank_day is not None else set())
    day_slot_pos = {}
    for d in appointable:
        ts = sorted({a["game"]["slot"] for a in ref_by_day[d]})
        day_slot_pos[d] = {t: i for i, t in enumerate(ts)}

    # Enforce the consecutive-run limit for EVERY coach, not just ranking coaches
    # (developing coaches were previously never trimmed → 6-12 slot runs).
    for c in data["coaches"]:
        cname = c["name"]
        is_rank = _is_ranking_coach(c)
        for d in appointable:
            # Keep a Ranking Lead's intensive sweep on their lead days — that dense
            # split-ranking is their intended role, not an accidental long run.
            if c.get("ranking_lead") and d in c.get("lead_days", set()):
                continue
            for _ in range(30):
                mine = [a for a in appts if a["coach_name"] == cname and a["day"] == d
                        and _is_onsite(c, a["day"], a["slot"])]
                by_pos = defaultdict(list)
                for a in mine:
                    p = day_slot_pos[d].get(a["slot"])
                    if p is not None:
                        by_pos[p].append(a)
                positions = sorted(p for p in by_pos if by_pos[p])
                # earliest run of MAX_CONSEC+1 consecutive occupied slots
                run_start = None
                for i in range(len(positions)):
                    if (i + MAX_CONSEC < len(positions)
                            and positions[i + MAX_CONSEC] == positions[i] + MAX_CONSEC):
                        run_start = positions[i]
                        break
                if run_start is None:
                    break
                window = [run_start + k for k in range(MAX_CONSEC + 1)]
                # Cross-day: refs this coach covers on ANY OTHER observation (any
                # day), so a Day-2 slot for a ref the coach also sees on Day 3/4 is
                # rest-able without losing that ref's required coverage.
                c_all = [a for a in appts if a["coach_name"] == cname]
                def _covered_without(target):
                    seen_o = set()
                    for a in c_all:
                        if a is target:
                            continue
                        seen_o.update(a["rankable_here"])
                    return seen_o
                victim = None
                for pos in window:
                    if len(by_pos[pos]) != 1:      # only rest a single-obs slot
                        continue
                    a = by_pos[pos][0]
                    # On ranking days, never drop an observation that would lose
                    # ranking coverage. On the finals day there is no ranking, so
                    # the physical ≤4 rest limit takes precedence — drop the
                    # lowest-priority observation (mentoring/coaching before
                    # assessing, via _crit) to break the run.
                    # Only protect a slot if it UNIQUELY covers a ref in this
                    # coach's required ranking target (not merely any rankable ref,
                    # and not on a day that isn't part of their coverage duty). This
                    # lets the enforcement rest Day-2 mentoring/assessment slots that
                    # aren't carrying required coverage, breaking the senior packing.
                    _uniq = (set(a["rankable_here"]) & _R4) - _covered_without(a)
                    if is_rank and _uniq:
                        continue
                    if victim is None or _crit.get(a["purpose"], 2) < _crit.get(victim["purpose"], 2):
                        victim = a
                if victim is None:
                    break                          # cannot rest without losing coverage
                appts.remove(victim)

    # ── 3c. Normalise half-game flags ─────────────────────────────────────────
    # A ranking observation is a HALF-game only where the coach genuinely does
    # two ranking observations in the same slot (a split, on two pitches); a lone
    # ranking observation is a FULL game.
    by_coach_slot = defaultdict(list)
    for a in appts:
        if a["purpose"] == RANKING:
            by_coach_slot[(a["coach_name"], a["day"], a["slot"])].append(a)
    for group in by_coach_slot.values():
        is_split = len(group) >= 2
        for a in group:
            a["half"] = is_split
    if not _HALF:
        _dbl = [k for k, g in by_coach_slot.items() if len(g) >= 2]
        if _dbl:
            print(f"  !! Half games are OFF but {len(_dbl)} coach slot(s) hold two "
                  f"ranking observations: {_dbl[:5]} — FLAG")

    # ── 3d. Include the OTHER coaches' production appointments ─────────────────
    # The developing / non-ranking coaches are scheduled by the production
    # coaching solver; carry their observations through so the live coaching
    # sheet shows every coach, not just the four ranking coaches.
    for a in production:
        if a["coach"]["name"] in rc_names:
            continue
        g = a["game"]
        refs = game_refs[id(g)]
        appts.append(dict(
            coach=a["coach"], coach_name=a["coach"]["name"], day=a["day"],
            slot=g["slot"], field=g.get("field"), division=g.get("division"),
            team1=g.get("team1"), team2=g.get("team2"), refs=refs,
            rankable_here=sorted(_rankable_on(refs, a["day"])), purpose="Developing",
            half=False, rank_new=[], assess_new=[],
            enhanced_here=sorted(_enhanced_on(refs)),
        ))

    # ── 3d2. Consecutive-run trim for NON-ranking coaches ─────────────────────
    # The developing / non-ranking coaches are added in 3d, AFTER the ranking-coach
    # trim (3b2), so their runs are trimmed here. Their observations carry no
    # ranking coverage, so a run over the limit is broken by resting the slot just
    # past it. A DEVELOPING coach's limit is MAX_CONSEC_DEV (3 games then a break,
    # Avery 2026-07-21); any other non-ranking coach keeps the tolerated MAX_CONSEC.
    for c in data["coaches"]:
        if _is_ranking_coach(c):
            continue
        cname = c["name"]
        lim = MAX_CONSEC_DEV if c.get("developing") else MAX_CONSEC
        for d in appointable:
            for _ in range(30):
                mine = [a for a in appts if a["coach_name"] == cname and a["day"] == d
                        and _is_onsite(c, a["day"], a["slot"])]
                by_pos = defaultdict(list)
                for a in mine:
                    p = day_slot_pos[d].get(a["slot"])
                    if p is not None:
                        by_pos[p].append(a)
                positions = sorted(p for p in by_pos if by_pos[p])
                run_start = None
                for i in range(len(positions)):
                    if (i + lim < len(positions)
                            and positions[i + lim] == positions[i] + lim):
                        run_start = positions[i]
                        break
                if run_start is None:
                    break
                window = [run_start + k for k in range(lim + 1)]
                victim = None
                for pos in reversed(window):        # rest the slot past the limit
                    if len(by_pos[pos]) == 1:
                        victim = by_pos[pos][0]
                        break
                if victim is None:
                    break
                appts.remove(victim)

    # ── 3e. Drop empty ranking observations ───────────────────────────────────
    # A "Ranking" slot that credits no rankable-on-day ref ranks nobody — wasteful
    # and it needlessly extends a coach's run. Remove them.
    appts = [a for a in appts
             if not (a.get("purpose") == RANKING and not a.get("rankable_here"))]

    # ── 3f-3h shared helpers ──────────────────────────────────────────────────
    import math as _math
    _coach_by_name = {c["name"]: c for c in coaches}

    def _lvl(cn):
        return (_coach_by_name.get(cn, {}) or {}).get("level") or 0

    def _rebuild_occ():
        """occ[(cname,day,slot)] -> {field}; gactive[(day,slot,field)] -> in-person
        active (coaching/mentoring) count, used to respect the per-game ceiling."""
        occ = defaultdict(set)
        gactive = defaultdict(int)
        for a in appts:
            occ[(a["coach_name"], a["day"], a["slot"])].add(a["field"])
            if a["purpose"] in (COACHING, MENTORING) and _is_onsite(a["coach"], a["day"], a["slot"]):
                gactive[(a["day"], a["slot"], a["field"])] += 1
        return occ, gactive

    def _unique_games(day):
        """(slot, field) -> game object for each distinct game appointed that day."""
        out = {}
        for a in ref_by_day[day]:
            g = a["game"]
            out[(g["slot"], g.get("field"))] = g
        return out

    def _mk_obs(coach, day, g, purpose):
        refs = game_refs[id(g)]
        rk = _rankable_on(refs, day)
        return dict(
            coach=coach, coach_name=coach["name"], day=day, slot=g["slot"],
            field=g.get("field"), division=g.get("division"),
            team1=g.get("team1"), team2=g.get("team2"), refs=refs,
            rankable_here=sorted(rk), purpose=purpose, half=False,
            rank_new=[], assess_new=[], enhanced_here=sorted(_enhanced_on(refs)),
        )

    # Slot position index per day, for consecutive-run guarding (these additive
    # passes run AFTER the run-trim, so each must respect the ≤5 tolerated run
    # itself — otherwise a coach could be pushed to an unrealistic 6+ in-a-row).
    _dsp = {}
    for _d in appointable:
        _ts = sorted({a["game"]["slot"] for a in ref_by_day[_d]})
        _dsp[_d] = {t: i for i, t in enumerate(_ts)}

    def _makes_long_run(coach, day, slot):
        """True if giving ``coach`` an on-site observation at (day, slot) would
        create an over-limit consecutive on-site run (video obs don't count). The
        limit is MAX_CONSEC_DEV for a developing coach (so the additive passes below
        can't push them back past 3), else MAX_CONSEC."""
        if coach_remote_at(coach, day, slot):
            return False
        p = _dsp.get(day, {}).get(slot)
        if p is None:
            return False
        cname = coach["name"]
        ps = set()
        for a in appts:
            if a["coach_name"] == cname and a["day"] == day and _is_onsite(a["coach"], day, a["slot"]):
                q = _dsp[day].get(a["slot"])
                if q is not None:
                    ps.add(q)
        ps.add(p)
        run, k = 1, p - 1
        while k in ps:
            run += 1
            k -= 1
        k = p + 1
        while k in ps:
            run += 1
            k += 1
        limit = MAX_CONSEC_DEV if coach.get("developing") else MAX_CONSEC
        return run > limit

    # ── 3f. On-site mentoring — per-day spread for developing coaches ──────────
    # A remote coach (video) cannot mentor. Ensure each developing coach gets their
    # min_senior_frac SHARE OF GAMES EACH DAY alongside a more-senior ON-SITE coach
    # — not merely a tournament-wide total (director, 2026-07-19: Emery/Kit ran short
    # on Day 2). Mentors are any higher-level, on-site, otherwise-free coach; adding
    # a mentor never displaces existing coverage.
    _mentor_added = 0
    for dc in [c for c in coaches if c.get("developing")]:
        dcn = dc["name"]
        dlvl = dc.get("level") or 0
        frac = dc.get("min_senior_frac") or 0.0
        if frac <= 0:
            continue
        for d in appointable:
            my_gf = sorted({(a["slot"], a["field"]) for a in appts
                            if a["coach_name"] == dcn and a["day"] == d})
            if not my_gf:
                continue
            need = _math.ceil(frac * len(my_gf) - 1e-9)

            def _onsite_senior_on(slot, field):
                for a in appts:
                    if (a["day"] == d and a["slot"] == slot and a["field"] == field
                            and a["coach_name"] != dcn
                            and _lvl(a["coach_name"]) > dlvl
                            and _is_onsite(a["coach"], d, slot)):
                        return True
                return False

            have = [gf for gf in my_gf if _onsite_senior_on(*gf)]
            short = need - len(have)
            if short <= 0:
                continue
            occ, gactive = _rebuild_occ()
            games_today = _unique_games(d)
            for (slot, field) in my_gf:
                if short <= 0:
                    break
                if (slot, field) in have:
                    continue
                g = games_today.get((slot, field))
                if g is None or gactive[(d, slot, field)] >= COACH_PER_GAME_CEILING:
                    continue
                cands = []
                for mc in coaches:
                    mcn = mc["name"]
                    if mcn == dcn or (mc.get("level") or 0) <= dlvl:
                        continue
                    if not coach_available_at(mc, d, slot) or not _is_onsite(mc, d, slot):
                        continue
                    if occ[(mcn, d, slot)]:            # only place an otherwise-free coach
                        continue
                    if _makes_long_run(mc, d, slot):   # don't force a 6+ in-a-row run
                        continue
                    ap = _effective_pitches(mc, g)
                    if ap is not None and field not in ap:
                        continue
                    cands.append(mc)
                if not cands:
                    continue
                cands.sort(key=lambda m: (0 if _has_coach_coaches(m) else 1,
                                          -(m.get("level") or 0), m["name"]))
                mentor = cands[0]
                appts.append(_mk_obs(mentor, d, g, MENTORING))
                occ[(mentor["name"], d, slot)].add(field)
                gactive[(d, slot, field)] += 1
                _mentor_added += 1
                short -= 1
    if _mentor_added:
        print(f"  Mentoring spread: added {_mentor_added} on-site mentoring "
              f"observation(s) to meet per-day developing-coach support")

    # ── 3g. HARD daily upgrade-capable coverage ───────────────────────────────
    # Every upgrade candidate must be observed at least once EACH appointed day by
    # a coach who can VOTE their upgrade and is ON-SITE (voting needs presence)
    # (director, 2026-07-19 — HARD: pull a voting coach on even at some ranking cost).
    _ucov_added, _ucov_moved, _ucov_impossible = 0, 0, []
    _cand_days = defaultdict(set)
    for a in ref_assignments:
        if a["ref"].get("upgrade_status") and upgrade_target_level(a["ref"]):
            _cand_days[a["ref"]["display"]].add(a["day"])
    _cands = sorted((r for r in data["referees"]
                     if r.get("upgrade_status") and upgrade_target_level(r)),
                    key=lambda r: r["display"])
    for r in _cands:
        disp = r["display"]
        tl = upgrade_target_level(r)
        for d in sorted(x for x in _cand_days.get(disp, ()) if x in appointable):
            # already covered by an on-site voting coach that day?
            covered = any(
                a["day"] == d and _is_onsite(a["coach"], d, a["slot"])
                and coach_can_vote(a["coach"], tl)
                and disp in [rr["display"] for rr in a["refs"]]
                for a in appts)
            if covered:
                continue
            games_today = _unique_games(d)
            my = [ (slot, field, games_today[(slot, field)])
                   for (slot, field) in sorted(games_today)
                   if disp in [rr["display"] for rr in game_refs[id(games_today[(slot, field)])]] ]
            occ, gactive = _rebuild_occ()
            placed = False

            def _free_pool(slot, field, g, allow_long):
                return sorted((c for c in coaches
                               if coach_can_vote(c, tl)
                               and coach_available_at(c, d, slot) and _is_onsite(c, d, slot)
                               and not occ[(c["name"], d, slot)]
                               and (allow_long or not _makes_long_run(c, d, slot))
                               and (_effective_pitches(c, g) is None
                                    or field in _effective_pitches(c, g))),
                              key=lambda c: (0 if _is_ranking_coach(c) else 1,
                                             -(c.get("level") or 0), c["name"]))

            # Phase A — a voting coach FREE at one of the candidate's slots that
            # doesn't create a 6+ run.
            for (slot, field, g) in my:
                if gactive[(d, slot, field)] >= COACH_PER_GAME_CEILING:
                    continue
                pool = _free_pool(slot, field, g, allow_long=False)
                if pool:
                    appts.append(_mk_obs(pool[0], d, g, COACHING))
                    _ucov_added += 1
                    placed = True
                    break
            if placed:
                continue
            # Phase B — move a busy voting coach off a droppable obs onto the
            # candidate's game in the same slot (run-neutral; costs that obs's coverage).
            for (slot, field, g) in my:
                if gactive[(d, slot, field)] >= COACH_PER_GAME_CEILING:
                    continue
                movable = sorted(
                    (a for a in appts
                     if a["day"] == d and a["slot"] == slot
                     and coach_can_vote(a["coach"], tl) and _is_onsite(a["coach"], d, slot)
                     and a["purpose"] in (RANKING, MENTORING, "Developing", ASSESSING)
                     and field not in occ[(a["coach_name"], d, slot)]
                     # Only move a coach whose obs here is their SOLE one this slot —
                     # converting one of a split's ranking halves to a full-game
                     # coaching would orphan the other half (a same-slot conflict).
                     and sum(1 for x in appts if x["coach_name"] == a["coach_name"]
                             and x["day"] == d and x["slot"] == slot) == 1
                     and (_effective_pitches(a["coach"], g) is None
                          or field in _effective_pitches(a["coach"], g))),
                    key=lambda a: (_crit.get(a["purpose"], 2), a["coach_name"]))
                if movable:
                    mv = movable[0]
                    appts.remove(mv)
                    appts.append(_mk_obs(mv["coach"], d, g, COACHING))
                    _ucov_moved += 1
                    placed = True
                    break
            if placed:
                continue
            # Phase C (last resort, HARD) — a free voting coach even if it extends a
            # run past 5. Upgrade coverage is a hard requirement (director).
            for (slot, field, g) in my:
                if gactive[(d, slot, field)] >= COACH_PER_GAME_CEILING:
                    continue
                pool = _free_pool(slot, field, g, allow_long=True)
                if pool:
                    appts.append(_mk_obs(pool[0], d, g, COACHING))
                    _ucov_added += 1
                    placed = True
                    break
            if not placed:
                _ucov_impossible.append((disp, d))
    if _ucov_added or _ucov_moved:
        print(f"  Upgrade coverage: placed {_ucov_added} free + moved {_ucov_moved} "
              f"voting observation(s) to guarantee a daily upgrade-capable observer")
    if _ucov_impossible:
        print(f"  Upgrade coverage: {len(_ucov_impossible)} (ref,day) IMPOSSIBLE "
              f"(no votable on-site coach free/movable):")
        for disp, d in _ucov_impossible:
            print(f"    ! {disp} day {d}")

    # ── 3g2. PANEL FULL COVERAGE — every L2* candidate seen by EVERY voting
    # coach before 13:00 on Day 3 (director, 2026-08-11, EYTC26) ───────────────────
    # Cohort: upgrade candidates whose (converted) badge level is 2 — the 2*,
    # 2S* and SA2* refs. Each must be observed at least once by EACH coach who
    # can vote their upgrade (Upgrade Voting = Yes: Avery/Emery/Finley/Gray/
    # Devon), and only observations before Day 3 13:00 count. On the current
    # 2-appointable-day shape this means coverage must complete inside Days
    # 1-2 (Devon has no Day 3 anyway); if Day 3 ever becomes appointable, its
    # pre-13:00 slots are usable too.
    from datetime import time as _time
    _PANEL_DEADLINE_DAY, _PANEL_DEADLINE_T = 3, _time(13, 0)

    def _before_deadline(day, slot):
        if day < _PANEL_DEADLINE_DAY:
            return True
        if day > _PANEL_DEADLINE_DAY:
            return False
        s = slot
        if not isinstance(s, _time):
            try:
                hh, mm = str(s)[:5].split(":")
                s = _time(int(hh), int(mm))
            except Exception:
                return False
        return s < _PANEL_DEADLINE_T

    _cohort = sorted((r for r in data["referees"]
                      if r.get("upgrade_status") and r.get("badge_level") == 2
                      and upgrade_target_level(r)),
                     key=lambda r: r["display"])
    _panelists = sorted((c for c in coaches
                         if _cohort and coach_can_vote(c, upgrade_target_level(_cohort[0]))),
                        key=lambda c: (sum(1 for d in appointable
                                           for a in ref_by_day[d]
                                           if coach_available_at(c, d, a["game"]["slot"])),
                                       c["name"]))   # scarcest coach first (Devon)

    def _panel_sees(cname, disp):
        return any(a["coach_name"] == cname
                   and _before_deadline(a["day"], a["slot"])
                   and any(rr["display"] == disp for rr in a["refs"])
                   for a in appts)

    def _cand_games_for(coach, disp):
        """Sorted candidate (day, slot, field, game) where the ref plays and the
        coach could physically observe before the deadline."""
        out = []
        for d in appointable:
            if not coach_available(coach, d):
                continue
            seen_g = set()
            for a in ref_by_day[d]:
                if a["ref"]["display"] != disp:
                    continue
                g = a["game"]
                gid = id(g)
                if gid in seen_g:
                    continue
                seen_g.add(gid)
                fld = g.get("field")
                if fld is None:
                    continue
                if not _before_deadline(d, g["slot"]):
                    continue
                if not coach_available_at(coach, d, g["slot"]):
                    continue
                if not _is_onsite(coach, d, g["slot"]):
                    continue
                _ap = _effective_pitches(coach, g)
                if _ap is not None and fld not in _ap:
                    continue
                out.append((d, g["slot"], fld, g))
        out.sort(key=lambda x: (x[0], str(x[1]), x[2]))
        return out

    _panel_added, _panel_second, _panel_moved, _panel_long = 0, 0, 0, 0
    for _sweep in range(3):
        progressed = False
        missing = [(c, r) for c in _panelists for r in _cohort
                   if not _panel_sees(c["name"], r["display"])]
        if not missing:
            break
        # scarcest (coach, ref) pairs first: fewest candidate games
        missing.sort(key=lambda cr: (len(_cand_games_for(cr[0], cr[1]["display"])),
                                     cr[0]["name"], cr[1]["display"]))
        for coach, ref in missing:
            cname, disp = coach["name"], ref["display"]
            if _panel_sees(cname, disp):
                continue   # covered as a side-effect of an earlier placement
            cands = _cand_games_for(coach, disp)
            if not cands:
                continue
            occ, gactive = _rebuild_occ()
            placed = False

            # Phase A — free slot, run-safe (passive first-look observation)
            for d, slot, fld, g in cands:
                if occ[(cname, d, slot)]:
                    continue
                if gactive[(d, slot, fld)] >= COACH_PER_GAME_CEILING:
                    continue
                if _makes_long_run(coach, d, slot):
                    continue
                appts.append(_mk_obs(coach, d, g, ASSESSING))
                _panel_added += 1
                placed = True
                break

            # Phase B — split a slot the coach already works into TWO half-game
            # observations on distinct pitches (the model's sanctioned way to
            # watch two games in one slot; renders as "3/7" on the live grid).
            # Never split a mentoring slot — mentoring needs full presence.
            # Only when half games are switched on (opt-in).
            if not placed and _HALF:
                for d, slot, fld, g in cands:
                    here = [a for a in appts if a["coach_name"] == cname
                            and a["day"] == d and a["slot"] == slot]
                    if len(here) != 1 or here[0].get("half"):
                        continue
                    if here[0]["purpose"] == MENTORING:
                        continue
                    if fld in occ[(cname, d, slot)] or here[0]["field"] == fld:
                        continue
                    if gactive[(d, slot, fld)] >= COACH_PER_GAME_CEILING:
                        continue
                    here[0]["half"] = True
                    nobs = _mk_obs(coach, d, g, ASSESSING)
                    nobs["half"] = True
                    appts.append(nobs)
                    _panel_second += 1
                    placed = True
                    break

            # Phase C — retarget one of the coach's existing observations, if
            # nothing this coach needs to keep (cohort refs, or rankable refs
            # for a ranking coach) is lost.
            if not placed:
                _coh_disp = {r["display"] for r in _cohort}
                for d, slot, fld, g in cands:
                    here = [a for a in appts if a["coach_name"] == cname
                            and a["day"] == d and a["slot"] == slot]
                    if len(here) != 1 or here[0].get("half"):
                        continue
                    a0 = here[0]
                    if a0["purpose"] == MENTORING or a0["field"] == fld:
                        continue
                    if gactive[(d, slot, fld)] >= COACH_PER_GAME_CEILING:
                        continue
                    protected = {rr["display"] for rr in a0["refs"]
                                 if rr["display"] in _coh_disp}
                    if _is_ranking_coach(coach):
                        protected |= set(a0.get("rankable_here", []))
                    lost = set()
                    for pd in protected:
                        kept = any(x["coach_name"] == cname and x is not a0
                                   and any(rr["display"] == pd for rr in x["refs"])
                                   for x in appts)
                        if not kept:
                            lost.add(pd)
                    if lost:
                        continue
                    _np = a0["purpose"]
                    if _np == RANKING and not _rankable_on(game_refs[id(g)], d):
                        _np = ASSESSING
                    appts.remove(a0)
                    appts.append(_mk_obs(coach, d, g, _np))
                    _panel_moved += 1
                    placed = True
                    break

            # Phase D — free slot even if it stretches the run (last resort;
            # panel coverage is the requirement)
            if not placed:
                for d, slot, fld, g in cands:
                    if occ[(cname, d, slot)]:
                        continue
                    if gactive[(d, slot, fld)] >= COACH_PER_GAME_CEILING:
                        continue
                    appts.append(_mk_obs(coach, d, g, ASSESSING))
                    _panel_long += 1
                    placed = True
                    break

            if placed:
                progressed = True
        if not progressed:
            break

    if _panel_added or _panel_second or _panel_moved or _panel_long:
        print(f"  Panel coverage: +{_panel_added} free, +{_panel_second} second-pitch, "
              f"{_panel_moved} retargeted, +{_panel_long} run-stretch observation(s) "
              f"so every voting coach sees every L2* candidate by Day 3 13:00")
    _panel_missing = [(c["name"], r["display"]) for c in _panelists for r in _cohort
                      if not _panel_sees(c["name"], r["display"])]
    if _panel_missing:
        print(f"  Panel coverage: {len(_panel_missing)} (coach, ref) pair(s) STILL "
              f"UNCOVERED before the Day-3 13:00 deadline:")
        for cn, dp in _panel_missing:
            print(f"    ! {cn} does not see {dp}")
    elif _panelists and _cohort:
        print(f"  Panel coverage COMPLETE: all {len(_panelists)} voting coaches see "
              f"all {len(_cohort)} L2* candidates before Day 3 13:00")

    # ── 3h. Last-slot backfill ────────────────────────────────────────────────
    # The consecutive-run trims can rest coaches on a day's FINAL slot, leaving its
    # games bare. Put an otherwise-free coach back on any final-slot game that ended
    # up with no coach (no cadence override — free coaches only), so the last slot
    # is never empty on the plan (director, 2026-07-19).
    _lastslot_added = 0
    for d in appointable:
        slots = sorted({a["game"]["slot"] for a in ref_by_day[d]})
        if not slots:
            continue
        last = slots[-1]
        games_today = _unique_games(d)
        last_games = [(f, g) for (s, f), g in sorted(games_today.items()) if s == last]
        covered_fields = {a["field"] for a in appts if a["day"] == d and a["slot"] == last}
        occ, _ = _rebuild_occ()
        for field, g in last_games:
            if field in covered_fields:
                continue
            pool = sorted((c for c in coaches
                           if coach_available_at(c, d, last)
                           and not occ[(c["name"], d, last)]
                           and not _makes_long_run(c, d, last)
                           and (_effective_pitches(c, g) is None
                                or field in _effective_pitches(c, g))),
                          key=lambda c: (0 if _is_ranking_coach(c) else 1,
                                         -(c.get("level") or 0), c["name"]))
            if not pool:
                continue
            c = pool[0]
            purpose = RANKING if _rankable_on(game_refs[id(g)], d) else "Developing"
            appts.append(_mk_obs(c, d, g, purpose))
            occ[(c["name"], d, last)].add(field)
            covered_fields.add(field)
            _lastslot_added += 1
    if _lastslot_added:
        print(f"  Last-slot backfill: covered {_lastslot_added} final-slot game(s) "
              f"that had no coach")

    # Recompute each ranking coach's seen-set from the FINAL appts so the coverage
    # summary and the HARD ranking guarantee reflect passes 3f–3h (a Phase-B move in
    # 3g can drop a ranking observation; additions can add one). A full observation
    # of a game — for any purpose — sees its rankable refs (purposes stack).
    for c in ranking_coaches:
        cn = c["name"]
        s = set()
        for a in appts:
            if a["coach_name"] == cn:
                s.update(a["rankable_here"])
        seen[cn] = s

    # ── 4. Coverage summary ───────────────────────────────────────────────────
    coverage = {}
    for c in ranking_coaches:
        cname = c["name"]
        tgt = target.get(cname, set())
        s = seen[cname] & tgt
        missing = sorted(tgt - s)
        coverage[cname] = {"seen": len(s), "total": len(tgt), "missing": missing}

    # ── 5. Shortfalls for the referee-move pass ───────────────────────────────
    # (coach_name, ref_display, day) tuples the coach SHOULD rank that day but
    # doesn't — the move pass tries to place these refs onto a game the coach
    # observes. Ranking Lead: their lead-day sweep; others: Day 3+ K-inputs.
    shortfalls = []
    for c in ranking_coaches:
        cname = c["name"]
        if c.get("ranking_lead"):
            _lead = set(c.get("lead_days", set())) & ranking_days
            seen_lead = set()
            for a in appts:
                if (a["coach_name"] == cname and a["purpose"] == RANKING
                        and a["day"] in _lead):
                    seen_lead.update(a["rankable_here"])
            for dd in _lead:
                tgt_d = {r["display"] for r in all_rankable
                         if dd in r.get("rank_days", set())
                         and r["display"] in refs_playing_on.get(dd, set())}
                for rr in sorted(tgt_d - seen_lead):
                    shortfalls.append((cname, rr, dd))
    for dd in sorted(x for x in ranking_days if x >= 3):
        act = [c for c in ranking_coaches
               if _ranks_on_day(c, dd) and coach_available(c, dd)]
        if not act:
            continue
        Kd = min(BALANCE_K, len(act))
        tgt_d = {r["display"] for r in all_rankable
                 if dd in r.get("rank_days", set())
                 and r["display"] in refs_playing_on.get(dd, set())}
        cov = defaultdict(set)
        act_names = {c["name"] for c in act}
        for a in appts:
            if (a["day"] == dd and a["purpose"] == RANKING
                    and a["coach_name"] in act_names):
                for r in a["rankable_here"]:
                    if r in tgt_d:
                        cov[r].add(a["coach_name"])
        for rr in sorted(tgt_d):
            have = set(cov.get(rr, set()))
            for c in act:
                if len(have) >= Kd:
                    break
                if c["name"] not in have:
                    shortfalls.append((c["name"], rr, dd))
                    have.add(c["name"])

    # ── Safety net: never emit an observation in a slot the coach is Out for ──
    # (per-day 'Day N Availability' Out windows). The placement gates above should
    # already prevent this; this guarantees it even if a future pass forgets to
    # check. Runs last so nothing downstream can re-introduce an Out-slot obs.
    _before = len(appts)
    appts = [a for a in appts
             if a.get("locked")     # frozen history: it happened, keep it
             or coach_available_at(a["coach"], a["day"], a["slot"])]
    if len(appts) != _before:
        print(f"  Availability filter: dropped {_before - len(appts)} "
              f"observation(s) in Out slots")

    return {
        "appointments": appts,
        "ranking_coaches": [c["name"] for c in ranking_coaches],
        "coverage": coverage,
        "all_rankable": sorted(rankable_disp),
        "ranking_active": bool(ranking_days),   # False on a finals-only run
        "shortfalls": shortfalls,
    }


def shift_redundant_ranking_to_mentoring(data, plan):
    """FINAL post-process (director, 2026-07-20): use the coach-coaches seniors — Blake
    ESPECIALLY, and Casey — to do MORE mentoring of developing coaches instead of
    doubling up on the same ranking games.

    A coach flagged ``mentor_first_from_day`` (coach_overrides.json) has each of
    their COVERAGE-REDUNDANT ranking observations, from that day onward, converted
    into on-site mentoring of a developing coach IN THE SAME SLOT (run-neutral — the
    coach was already on-site that slot).

    Redundancy here is measured EXACTLY as the build's HARD ranking gate measures
    coverage (``coaching_coverage.cohort_coverage``): a coach "sees" every rankable
    referee on the FULL crew of every game they observe, against ALL rankable refs.
    An observation is convertible only if every rankable ref on its crew is also on
    the crew of ANOTHER game that coach keeps — so the coach's cohort coverage, and
    thus the HARD last-day guarantee, are provably unchanged. Only a *second*
    same-day ranking input for a ref may be given up (the director's explicit trade).

    Runs as a pure transform on the FINAL plan AFTER referees are frozen, so referee
    assignments (and therefore staffing/workload) are byte-for-byte identical to a
    run without it — only the Blake/Casey ranking↔mentoring split changes. Deterministic.
    Returns the number of observations converted.
    """
    from coaching_solver import _is_onsite

    appts = plan.get("appointments", [])
    coaches = data["coaches"]
    coach_by_name = {c["name"]: c for c in coaches}
    dev_names = {c["name"] for c in coaches if c.get("developing")}

    _held = set(data.get("held_days", []))
    _locked = set(data.get("locked_days", []))
    _finals = set(data.get("finals_days", []))
    appointable = [d for d in range(1, 6)
                   if d not in _locked and (d not in _held or d in _finals)]
    ranking_days = set(d for d in appointable if d not in _finals)

    def _lvl(cn):
        return (coach_by_name.get(cn, {}) or {}).get("level") or 0

    def _rank_crew(appt):
        return {(r["display"] if isinstance(r, dict) else r)
                for r in appt.get("refs", [])
                if isinstance(r, dict) and r.get("rankable")}

    def _active_on(day, slot, field):
        """In-person coaching/mentoring coaches already on a game (crowd count)."""
        n = 0
        for a in appts:
            if (a["day"] == day and a["slot"] == slot and a["field"] == field
                    and a["purpose"] in (COACHING, MENTORING)
                    and _is_onsite(a["coach"], day, slot)):
                n += 1
        return n

    def _dev_short(dcn, d):
        """How many more of dev coach dcn's day-d games still need an on-site senior
        mentor to reach min_senior_frac (>0 = short). Steers mentoring to the neediest."""
        dc = coach_by_name.get(dcn)
        if not dc:
            return -1.0
        frac = dc.get("min_senior_frac") or 0.0
        dlvl = dc.get("level") or 0
        my_gf = {(a["slot"], a["field"]) for a in appts
                 if a["coach_name"] == dcn and a["day"] == d}
        if not my_gf:
            return -1.0
        import math
        need = math.ceil(frac * len(my_gf) - 1e-9)
        have = 0
        for (s, f) in my_gf:
            if any(b["purpose"] == MENTORING and b["day"] == d and b["slot"] == s
                   and b["field"] == f and b["coach_name"] != dcn
                   and _lvl(b["coach_name"]) > dlvl
                   and _is_onsite(b["coach"], d, s) for b in appts):
                have += 1
        return need - have

    def _mentor_obs(coach, template):
        """A MENTORING observation for ``coach`` on the game of ``template`` (an
        existing appt on that game), copying the game's crew/labels."""
        return dict(
            coach=coach, coach_name=coach["name"], day=template["day"],
            slot=template["slot"], field=template["field"],
            division=template.get("division"), team1=template.get("team1"),
            team2=template.get("team2"), refs=template.get("refs", []),
            rankable_here=list(template.get("rankable_here", [])),
            purpose=MENTORING, half=False, rank_new=[], assess_new=[],
            enhanced_here=list(template.get("enhanced_here", [])),
        )

    mentor_first = sorted(
        (c for c in coaches if c.get("mentor_first_from_day")),
        key=lambda c: (c.get("mentor_first_from_day"), c["name"]))
    if not mentor_first:
        return 0

    converted = 0
    for c in mentor_first:
        cname = c["name"]
        fromd = c.get("mentor_first_from_day")
        my_rank = sorted(
            [a for a in appts if a["coach_name"] == cname
             and a["purpose"] == RANKING and a["day"] >= fromd
             and a["day"] in ranking_days],
            key=lambda a: (a["day"], str(a["slot"]), a.get("field") or 0))
        for a in my_rank:
            if a not in appts:                       # already removed this pass
                continue
            d, slot = a["day"], a["slot"]
            if not _is_onsite(c, d, slot):
                continue
            # Only a slot the coach occupies with this SINGLE observation is
            # convertible (never break up a split half-game slot).
            mine_here = [b for b in appts if b["coach_name"] == cname
                         and b["day"] == d and b["slot"] == slot]
            if len(mine_here) != 1:
                continue
            # Cohort-exact redundancy: every rankable ref on this crew is on the
            # crew of ANOTHER game this coach keeps.
            a_rank = _rank_crew(a)
            others = set()
            for b in appts:
                if b["coach_name"] == cname and b is not a:
                    others |= _rank_crew(b)
            if not (a_rank <= others):
                continue
            # Reachable developing-coach game in this slot to mentor on.
            cand_fields = {}
            for b in appts:
                if (b["coach_name"] in dev_names and b["day"] == d
                        and b["slot"] == slot):
                    dc = coach_by_name.get(b["coach_name"])
                    if not dc or _lvl(cname) <= (dc.get("level") or 0):
                        continue
                    if _active_on(d, slot, b["field"]) >= COACH_PER_GAME_CEILING:
                        continue
                    sh = _dev_short(b["coach_name"], d)
                    cur = cand_fields.get(b["field"])
                    tmpl = b
                    if cur is None or sh > cur[0]:
                        cand_fields[b["field"]] = (sh, tmpl)
            if not cand_fields:
                continue
            # neediest dev coach first, then lowest field for determinism
            f, (_, tmpl) = sorted(cand_fields.items(),
                                  key=lambda kv: (-kv[1][0], kv[0] or 0))[0]
            appts.remove(a)
            appts.append(_mentor_obs(c, tmpl))
            converted += 1

    return converted


def balance_mentee_mentoring(data, plan):
    """FINAL post-process (director, 2026-07-21): even out the MENTORING each developing
    coach RECEIVES, within their level BAND, to within 1 of each other. Bands are the
    developing coaches grouped by level (L4 Harper/Emery; L3 Cornwell/Kit/Devon;
    L2 Indigo/Jules). Mentee side only — how much each senior DELIVERS is untouched.

    A developing coach "receives" a mentoring session on a game when a strictly more-
    senior, ON-SITE coach does a MENTORING observation on that same game. We only ever
    RAISE the under-mentored coaches — adding an on-site senior mentor on one of their
    own games — up to within 1 of their band's best; never remove mentoring, never
    displace coverage. Runs on the FINAL plan (after the mentor-first shift) so the
    balance reflects everything. Referees are frozen, so staffing is unchanged.
    Deterministic. Returns the number of observations added.
    """
    from coaching_solver import _is_onsite, coach_available_at

    appts = plan.get("appointments", [])
    coaches = data["coaches"]
    coach_by_name = {c["name"]: c for c in coaches}
    _held = set(data.get("held_days", []))
    _locked = set(data.get("locked_days", []))
    _finals = set(data.get("finals_days", []))
    appointable = [d for d in range(1, 6)
                   if d not in _locked and (d not in _held or d in _finals)]
    MAXRUN = 5   # seniors: keep the tolerated ≤5-in-a-row run (don't force a 6+)

    def _lvl(cn):
        return (coach_by_name.get(cn, {}) or {}).get("level") or 0

    # slot-position index per day (for the run guard)
    dsp = {}
    for d in appointable:
        ts = sorted({a["slot"] for a in appts if a["day"] == d})
        dsp[d] = {t: i for i, t in enumerate(ts)}

    def _occupied_slots(cn, d):
        return {a["slot"] for a in appts if a["coach_name"] == cn and a["day"] == d}

    def _makes_long_run(cn, d, slot):
        pos = sorted(dsp[d][s] for s in (_occupied_slots(cn, d) | {slot}) if s in dsp[d])
        run = best = 1
        for i in range(1, len(pos)):
            run = run + 1 if pos[i] == pos[i - 1] + 1 else 1
            best = max(best, run)
        return best > MAXRUN

    def _active_on(d, slot, field):
        n = 0
        for a in appts:
            if (a["day"] == d and a["slot"] == slot and a["field"] == field
                    and a["purpose"] in (COACHING, MENTORING)
                    and _is_onsite(a["coach"], d, slot)):
                n += 1
        return n

    def _ment_recv(dcn):
        dl = _lvl(dcn)
        seen, cnt = set(), 0
        for a in appts:
            if a["coach_name"] != dcn:
                continue
            key = (a["day"], a["slot"], a["field"])
            if key in seen:
                continue
            seen.add(key)
            if any(b["purpose"] == MENTORING and b["day"] == a["day"]
                   and b["slot"] == a["slot"] and b["field"] == a["field"]
                   and b["coach_name"] != dcn and _lvl(b["coach_name"]) > dl
                   and _is_onsite(b["coach"], a["day"], a["slot"]) for b in appts):
                cnt += 1
        return cnt

    def _mentor_obs(coach, template):
        return dict(
            coach=coach, coach_name=coach["name"], day=template["day"],
            slot=template["slot"], field=template["field"],
            division=template.get("division"), team1=template.get("team1"),
            team2=template.get("team2"), refs=template.get("refs", []),
            rankable_here=list(template.get("rankable_here", [])),
            purpose=MENTORING, half=False, rank_new=[], assess_new=[],
            enhanced_here=list(template.get("enhanced_here", [])),
        )

    def _try_add_mentor(dcn):
        """Add one on-site senior MENTORING obs on a game of ``dcn`` that lacks one.
        Returns True if placed."""
        dl = _lvl(dcn)
        dc_games = sorted({(a["day"], a["slot"], a["field"]) for a in appts
                           if a["coach_name"] == dcn},
                          key=lambda k: (k[0], str(k[1]), k[2] or 0))
        for (d, slot, field) in dc_games:
            if any(b["purpose"] == MENTORING and b["day"] == d and b["slot"] == slot
                   and b["field"] == field and b["coach_name"] != dcn
                   and _lvl(b["coach_name"]) > dl and _is_onsite(b["coach"], d, slot)
                   for b in appts):
                continue                                  # already mentored here
            if _active_on(d, slot, field) >= COACH_PER_GAME_CEILING:
                continue
            tmpl = next((b for b in appts if b["day"] == d and b["slot"] == slot
                         and b["field"] == field), None)
            if tmpl is None:
                continue
            mentors = []
            for mc in coaches:
                mcn = mc["name"]
                # mentors are SENIOR (non-developing) coaches strictly above the mentee —
                # never another developing coach (they're mentees, and burdening them
                # would also blow their 3-in-a-row cap).
                if mcn == dcn or mc.get("developing") or (mc.get("level") or 0) <= dl:
                    continue
                if not coach_available_at(mc, d, slot) or not _is_onsite(mc, d, slot):
                    continue
                if slot in _occupied_slots(mcn, d):        # must be free this slot
                    continue
                if _makes_long_run(mcn, d, slot):
                    continue
                mentors.append(mc)
            if not mentors:
                continue
            mentors.sort(key=lambda m: (0 if _has_coach_coaches(m) else 1,
                                        -(m.get("level") or 0), m["name"]))
            appts.append(_mentor_obs(mentors[0], tmpl))
            return True
        return False

    bands = defaultdict(list)
    for c in coaches:
        if c.get("developing"):
            bands[c.get("level") or 0].append(c["name"])

    added = 0
    for lv in sorted(bands):
        names = bands[lv]
        if len(names) < 2:
            continue
        for _ in range(60):                               # converge to spread ≤1
            counts = {n: _ment_recv(n) for n in names}
            hi, lo = max(counts.values()), min(counts.values())
            if hi - lo <= 1:
                break
            target = hi - 1
            progressed = False
            for dcn in sorted(names, key=lambda n: (counts[n], n)):
                if counts[dcn] >= target:
                    continue
                if _try_add_mentor(dcn):
                    added += 1
                    progressed = True
                    break
            if not progressed:
                break
    if added:
        print(f"  Mentee-mentoring balance: added {added} on-site mentoring "
              f"observation(s) to even developing-coach mentoring within each band")
    return added


def ensure_coach_sees(data, plan, ref_assignments):
    """Config-driven guarantee (director, 2026-07-23): make a named coach observe specific
    referees. Reads ``coach_must_see.json`` at the skill root, e.g.

        { "Avery": ["VANSITTART, Kian", "ABERNETHY, Rhea"] }

    For each (coach, ref) the coach doesn't already see, add ONE ranking observation
    on a game where that ref plays on a SOLVED (appointable, non-locked, non-finals)
    day, choosing the cheapest reachable option, in priority order:
      1. SWAP a redundant observation the coach already has in that ref's slot
         (every rankable ref on it is seen on the coach's OTHER observations → no loss);
      2. ADD a pitch in a slot the coach already occupies (≤2 pitches/slot; no run change);
      3. ADD in a free slot, only if it doesn't push the coach past the ≤5 run.
    Only ever touches the named coaches — referees and every other coach are untouched.
    Deterministic. Returns the number of observations added/swapped.
    """
    import os
    import json as _json
    from coaching_solver import _is_onsite, coach_available_at

    cfg_path = os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "coach_must_see.json"))
    if not os.path.exists(cfg_path):
        return 0
    try:
        cfg = _json.load(open(cfg_path))
    except Exception as e:
        print(f"  Warning: could not read coach_must_see.json ({e})")
        return 0
    if not cfg:
        return 0

    appts = plan.get("appointments", [])
    _half_ok = half_games_enabled(data)   # Priority 2 (half-split) is opt-in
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

    def _match(ref_key, disp):
        return ref_key in disp    # "VANSITTART, Kian" matches "4* - VANSITTART, Kian"

    def _rankable_of(a):
        return set(a.get("rankable_here", []))

    added = 0
    for cname, wanted in cfg.items():
        coach = coach_by_name.get(cname)
        if not coach:
            continue
        for ref_key in wanted:
            my = [a for a in appts if a["coach_name"] == cname]
            # already seen this ref on any of the coach's observations?
            if any(any(_match(ref_key, r) for r in _rankable_of(a)) for a in my):
                continue
            # candidate games where the ref plays (solved days)
            cand_games = set()
            for disp, games in ref_games.items():
                if _match(ref_key, disp):
                    cand_games.update(games)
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
                if not _half_ok:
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
