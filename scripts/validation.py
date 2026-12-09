"""
validation.py — Full deep-dive validation of referee and coaching assignments.

Public API:
    validate(data, ref_assignments, coach_assignments) -> ValidationResult
"""
from collections import defaultdict

try:
    from coaching_solver import coach_remote_at as _coach_remote_at
except Exception:                      # pragma: no cover - defensive
    def _coach_remote_at(coach, day, slot):
        return bool(coach.get("remote"))


TEAM_EXPOSURE_CAP = 3  # lifted from 2 (Avery 2026-08-10)
REFS_PER_GAME = 3
DAILY_SOFT_CAP = 3
DAILY_HARD_CAP = 4
REST_SLOTS = 2
MAX_CONSECUTIVE_NON_REMOTE = 4    # ideal cadence ceiling
CONSEC_TOLERATED = 5              # 5-in-a-row tolerated; 6+ is a hard violation
MAX_COACHES_PER_GAME = 2


class ValidationResult:
    def __init__(self):
        self.hard_violations = []
        self.soft_items = []
        self.info = {}

    def add_hard(self, category, msg, **kwargs):
        self.hard_violations.append({"category": category, "msg": msg, **kwargs})

    def add_soft(self, category, msg, **kwargs):
        self.soft_items.append({"category": category, "msg": msg, **kwargs})

    def add_info(self, key, value):
        self.info[key] = value

    @property
    def is_clean(self):
        return len(self.hard_violations) == 0

    def summary(self):
        lines = ["=== VALIDATION SUMMARY ==="]
        lines.append(f"Hard violations: {len(self.hard_violations)}")
        lines.append(f"Soft items:      {len(self.soft_items)}")
        for k, v in self.info.items():
            lines.append(f"  {k}: {v}")
        if self.hard_violations:
            lines.append("\n--- HARD VIOLATIONS ---")
            for v in self.hard_violations:
                lines.append(f"  [{v['category']}] {v['msg']}")
        if self.soft_items:
            lines.append("\n--- SOFT ITEMS ---")
            for s in self.soft_items:
                lines.append(f"  [{s['category']}] {s['msg']}")
        return "\n".join(lines)


def _team_keys(game):
    div = game.get("division", "")
    t1 = (div, game.get("team1", "")) if game.get("team1") else None
    t2 = (div, game.get("team2", "")) if game.get("team2") else None
    return [k for k in (t1, t2) if k and k[1]]


def validate(data, ref_assignments, coach_assignments):
    vr = ValidationResult()
    held_days = set(data.get("held_days", []))
    settings = data["settings"]
    max_var = settings.get("max_variation", 2)
    low_threshold = settings.get("low_game_threshold", 49)

    # Coaching happens on the finals day (upgrades) but not on locked days, so its
    # skip-set differs from the referee held_days: skip locked + held, but keep the
    # finals day in scope.
    locked_days = set(data.get("locked_days", []))
    finals_days = set(data.get("finals_days", []))
    coach_skip_days = (held_days | locked_days) - finals_days

    _validate_refs(vr, data, ref_assignments, held_days, settings, max_var, low_threshold)
    _validate_coaching(vr, data, coach_assignments, coach_skip_days)
    return vr


# ─── referee validation ──────────────────────────────────────────────────────

def _validate_refs(vr, data, assignments, held_days, settings, max_var, low_threshold):
    # Index assignments
    game_to_refs = defaultdict(list)
    ref_day_slots = defaultdict(list)   # (rid, day) -> [slot_idx, ...]
    ref_total = defaultdict(int)
    ref_daily = defaultdict(int)
    team_exp = defaultdict(int)         # (rid, (div, side)) -> count
    pairing_count = defaultdict(int)    # frozenset({rid_a, rid_b}) -> count

    # Finals-team assignments are hand-picked crews that Avery removed from the
    # usual match-selection considerations (workload spread, team exposure,
    # No-Above/Below, staffing, pairings, division spread). Only the physical
    # constraints — 3-ref crews, no slot clash, and the minimum 2-slot break —
    # still apply, so those checks keep every assignment. Everything else skips
    # finals-team assignments/games.
    def _is_finals(a):
        return a.get("finals_team") is not None
    finals_gids = {id(a["game"]) for a in assignments if _is_finals(a)}
    # Referees on ANY finals team are removed from the usual considerations
    # entirely — they must not appear in the workload-spread / daily / team /
    # division checks (counting only their non-finals games would make them look
    # under-worked and create a false spread). Only rest/break, slot conflicts
    # and match completeness still apply to their games.
    finals_ref_ids = {a["ref"]["display"] for a in assignments if _is_finals(a)}
    n_finals = sum(1 for a in assignments if _is_finals(a))

    for a in assignments:
        rid = a["ref"]["display"]
        day = a["day"]
        slot_idx = a["slot_idx"]
        game = a["game"]
        gid = id(game)

        game_to_refs[gid].append(a)
        ref_day_slots[(rid, day)].append(slot_idx)   # rest/break: all assignments
        if rid in finals_ref_ids:
            continue
        ref_total[rid] += 1
        ref_daily[(rid, day)] += 1
        for tk in _team_keys(game):
            team_exp[(rid, tk)] += 1

    # Pairings (finals crews are fixed 3-person teams — exempt).
    for gid, alist in game_to_refs.items():
        if gid in finals_gids:
            continue
        rids = [a["ref"]["display"] for a in alist]
        for i in range(len(rids)):
            for j in range(i + 1, len(rids)):
                pair = tuple(sorted([rids[i], rids[j]]))
                pairing_count[pair] += 1

    # ── Hard: incomplete matches ──
    all_games_in_assignments = {id(a["game"]): a["game"] for a in assignments}
    for gid, game in all_games_in_assignments.items():
        refs = game_to_refs[gid]
        if len(refs) != REFS_PER_GAME:
            vr.add_hard("Incomplete Matches",
                f"Game Day{game['day']} Slot{game['slot']} Field{game['field']} "
                f"Div={game.get('division')} has {len(refs)} refs (need {REFS_PER_GAME})",
                day=game["day"], slot=game["slot"], field=game["field"])

    # ── Hard: slot conflicts ──
    slot_ref_map = defaultdict(set)
    for a in assignments:
        key = (a["ref"]["display"], a["day"], a["slot_idx"])
        if key in slot_ref_map:
            vr.add_hard("Slot Conflicts",
                f"{a['ref']['display']} has 2+ games in Day{a['day']} Slot{a['slot_idx']}")
        slot_ref_map[key].add(id(a["game"]))

    # ── Hard: rest violations ──
    # A referee must have AT LEAST ONE GAME OFF between matches (director, 2026-07-23).
    # That is the hard floor: a gap of 2 slots = 1 game off = ACCEPTABLE. Only a
    # BACK-TO-BACK (gap=1, zero games off) is a violation — tolerated solely when no
    # rested referee exists, and then it must be flagged unmistakably.
    for (rid, day), slots in ref_day_slots.items():
        slots_sorted = sorted(slots)
        for i in range(len(slots_sorted) - 1):
            gap = slots_sorted[i + 1] - slots_sorted[i]
            games_off = gap - 1
            if games_off <= 0:
                vr.add_hard("Rest Violations",
                    f"{rid} Day{day}: slots {slots_sorted[i]} and {slots_sorted[i+1]} "
                    f"— ⚠ BACK-TO-BACK (0 games off) — EXTREME, verify")

    # ── Hard: daily cap ──
    for (rid, day), count in ref_daily.items():
        if count > DAILY_HARD_CAP:
            vr.add_hard("Workload Violations",
                f"{rid} Day{day}: {count} games (hard cap {DAILY_HARD_CAP})")

    # ── Hard: workload spread ──
    # A referee whose availability caps them below the tournament max (e.g. only
    # available 2 of 4 days → at most 2×daily-cap games) can't reach the same
    # total as fully-available refs, so they're excluded from the strict spread
    # check and reported separately rather than flagged as an imbalance.
    if ref_total:
        appt_days = [d for d in range(1, 6) if d not in held_days]
        ref_of = {a["ref"]["display"]: a["ref"] for a in assignments}
        def _reach(rid):
            r = ref_of.get(rid, {})
            avail = sum(1 for d in appt_days if d not in r.get("unavailable_days", set()))
            return avail * DAILY_SOFT_CAP
        max_all = max(ref_total.values())
        eligible = {rid: g for rid, g in ref_total.items() if _reach(rid) >= max_all}
        capped = [rid for rid in ref_total if _reach(rid) < max_all]
        min_g = min(eligible.values()) if eligible else min(ref_total.values())
        max_g = max(eligible.values()) if eligible else max_all
        spread = max_g - min_g
        vr.add_info("Workload min", min_g)
        vr.add_info("Workload max", max_g)
        vr.add_info("Workload spread", spread)
        vr.add_info("Workload limit", max_var)
        if capped:
            vr.add_info("Availability-capped refs (excluded from spread)", len(capped))
            for rid in sorted(capped):
                vr.add_soft("Workload (availability-capped)",
                    f"{rid}: {ref_total[rid]} games — limited to ~{_reach(rid)} by availability")
        if spread > max_var:
            vr.add_hard("Workload Violations",
                f"Tournament spread = {spread} (limit {max_var}): "
                f"min={min_g}, max={max_g}")

    # ── Hard: No Games Above / No Games Below (finals-day crews exempt) ──
    for a in assignments:
        if _is_finals(a):
            continue
        ref = a["ref"]
        rid = ref["display"]
        gt = a["game"].get("game_total")
        if gt is None:
            continue
        no_above = ref.get("no_above")
        no_below = ref.get("no_below")
        if no_above is not None and gt > no_above:
            vr.add_hard("Referee Limit Violations",
                f"{rid} assigned to game with total {gt} > No-Above limit {no_above}")
        if no_below is not None and gt < no_below:
            vr.add_hard("Referee Limit Violations",
                f"{rid} assigned to game with total {gt} < No-Below limit {no_below}")

    # ── Hard: team exposure (key on (division, side)) ──
    sides_above_cap = 0
    for (rid, tk), count in team_exp.items():
        if count > TEAM_EXPOSURE_CAP:
            vr.add_hard("Team Exposure",
                f"{rid} sees {tk[0]}/{tk[1]} {count} times (cap {TEAM_EXPOSURE_CAP})")
            sides_above_cap += 1
    vr.add_info("Team sides above 2", sides_above_cap)
    vr.add_info("Team exposure cap", TEAM_EXPOSURE_CAP)

    # ── Soft: daily > 3 ──
    daily_over_3 = [(k, v) for k, v in ref_daily.items() if v > DAILY_SOFT_CAP]
    for (rid, day), count in daily_over_3:
        vr.add_soft("Workload Violations", f"{rid} Day{day}: {count} games (soft cap {DAILY_SOFT_CAP})")
    vr.add_info("Daily >3 count", len(daily_over_3))

    # ── Soft: game staffing ──
    # A game's "Game Total" is the combined refereeing value it needs; a game is
    # UNDER-staffed when the sum of its referees' Total Scores falls short of it.
    # Over-staffing (sum above the total) is acceptable and not reported as a
    # problem. Keyed per game, not per referee.
    game_ref_scores = defaultdict(list)
    game_lookup = {}
    for a in assignments:
        if _is_finals(a):          # finals crews are fixed — staffing sum exempt
            continue
        gid = id(a["game"])
        game_lookup[gid] = a["game"]
        game_ref_scores[gid].append(a["ref"].get("total_score") or 0)
    understaffed = 0
    total_shortfall = 0.0
    for gid, scores in game_ref_scores.items():
        gt = game_lookup[gid].get("game_total")
        if gt is None:
            continue
        s = sum(scores)
        if s < gt * 0.95:                       # >5% short of what the game needs
            understaffed += 1
            shortfall = gt - s
            total_shortfall += shortfall
            g = game_lookup[gid]
            vr.add_soft("Under-Staffed Games",
                f"Day{g['day']} {g['slot']} F{g.get('field')} {g.get('division')}: "
                f"needs {gt:.0f}, referees sum {s:.0f} (short {shortfall:.0f})")
    vr.add_info("Under-staffed games", understaffed)
    vr.add_info("Under-staffing total shortfall", round(total_shortfall))

    # ── Soft: repeated pairings ──
    pairs_at_3 = [(p, c) for p, c in pairing_count.items() if c >= 3]
    max_pair = max(pairing_count.values()) if pairing_count else 0
    vr.add_info("Repeated pairings max", max_pair)
    vr.add_info("Pairs at 3+", len(pairs_at_3))
    for pair, count in sorted(pairs_at_3, key=lambda x: -x[1]):
        vr.add_soft("Repeated Pairings",
            f"{pair[0]} & {pair[1]}: seen together {count} times")

    # ── Soft: late starts ──
    late_starts = [
        a for a in assignments
        if isinstance(a["slot_idx"], int) and a["slot_idx"] >= 4  # 0-based, slot 4 = 5th slot
    ]
    vr.add_info("Late starts (slot>=5)", len(late_starts))

    # ── Soft: division spread ──
    import math
    div_violations = 0
    for ref in {a["ref"]["display"]: a["ref"] for a in assignments}.values():
        rid = ref["display"]
        ref_as = [a for a in assignments
                  if a["ref"]["display"] == rid and not _is_finals(a)]
        n = len(ref_as)
        if n == 0:
            continue
        cap = max(3, math.ceil(0.5 * n))
        div_counts = defaultdict(int)
        for a in ref_as:
            d = a["game"].get("division", "")
            if d:
                div_counts[d] += 1
        for div, cnt in div_counts.items():
            if cnt > cap:
                vr.add_soft("Division Spread",
                    f"{rid}: {cnt} games in {div} (cap {cap} for {n} total games)")
                div_violations += 1
    vr.add_info("Division spread violations", div_violations)

    # ── Conflict of interest ──
    from referee_solver import _conflict_hit
    hard_coi = 0
    soft_coi = 0
    for a in assignments:
        rid = a["ref"]["display"]
        g = a["game"]
        label = f"{g.get('division')} {g.get('team1')}-{g.get('team2')}"
        if _conflict_hit(a["ref"], g, "hard"):
            if a.get("locked") or a.get("finals_team") is not None:
                vr.add_soft("Conflict of Interest",
                    f"{rid} on {label} — hard COI but locked/finals (not changeable)")
            else:
                vr.add_hard("Conflict of Interest",
                    f"{rid} appointed to a HARD conflict team: {label}")
                hard_coi += 1
        elif _conflict_hit(a["ref"], g, "soft"):
            soft_coi += 1
            vr.add_soft("Conflict of Interest (soft)",
                f"{rid} on {label} — soft preference not met")
    vr.add_info("Hard COI violations", hard_coi)
    vr.add_info("Soft COI preferences broken", soft_coi)

    # ── Availability (hard) ──
    avail_viol = 0
    for a in assignments:
        if a.get("locked") or a.get("finals_team") is not None:
            continue
        if a["day"] in a["ref"].get("unavailable_days", ()):
            avail_viol += 1
            vr.add_hard("Availability",
                f"{a['ref']['display']} appointed on Day {a['day']} but marked "
                f"unavailable")
        slots_out = a["ref"].get("unavailable_slots")
        if slots_out and (a["day"], a["game"].get("slot")) in slots_out:
            avail_viol += 1
            vr.add_hard("Availability",
                f"{a['ref']['display']} appointed Day {a['day']} "
                f"{a['game'].get('slot')} but marked unavailable for that slot")
    vr.add_info("Availability violations", avail_viol)

    # ── Held days info ──
    vr.add_info("Held days", sorted(held_days))
    vr.add_info("Finals-team assignments (exempt from limits)", n_finals)
    vr.add_info("Total ref assignments", len(assignments))

    # ── Soft: referee cluster check (same-day pairs, trios, identical crews) ──
    # The pairwise rule above can't see three refs sharing six games between
    # them; pairing_clusters.py reports those. All soft; finals crews exempt.
    try:
        from pairing_clusters import check_pairing_clusters
        check_pairing_clusters(vr, assignments)
    except Exception as _e:          # never let an audit break a build
        vr.add_info("Cluster check", f"skipped ({_e})")


# ─── coaching validation ─────────────────────────────────────────────────────

def _validate_coaching(vr, data, coach_assignments, held_days):
    coaches = data["coaches"]

    # ── Hard: a coach scheduled for a slot they are marked unavailable ('Out') ──
    # ('Day N Availability' column — whole-day or a partial 'Out until/from HH:MM'
    # window). The solver never does this; the check guards against a locked/finals
    # carry-forward or a manual edit slipping one in.
    from coaching_solver import coach_available_at as _avail_at
    _seen_unavail = set()
    for a in coach_assignments:
        c = a["coach"]; d = a["day"]; slot = a["game"].get("slot")
        if not _avail_at(c, d, slot):
            key = (c["name"], d, slot)
            if key not in _seen_unavail:
                _seen_unavail.add(key)
                vr.add_hard("Coach Availability",
                    f"{c['name']} scheduled Day{d} {slot} but marked unavailable (Out)")

    # Active in-person duties that "occupy" a coach: only ranking may be split
    # into two half-game observations; coaching/mentoring/assessing take a slot.
    ACTIVE_INPERSON = {"Coaching", "Working with other coaches"}

    # Slot occupancy: a coach may hold at most TWO part-game ranking observations
    # in one slot (two pitches), or ONE full-game observation. A "Ranking Lead"
    # splits a slot further (thirds) to see more, so they may hold up to
    # RANK_LEAD_PER_SLOT part-game ranking observations on distinct pitches.
    coach_by_name = {c["name"]: c for c in coaches}
    try:
        from halfgame_planner import RANK_LEAD_PER_SLOT as _LEAD_CAP
    except Exception:
        _LEAD_CAP = 3
    slot_obs = defaultdict(list)
    for a in coach_assignments:
        slot_obs[(a["coach"]["name"], a["day"], a["slot_idx"])].append(a)
    for (cname, day, slot_idx), obs in slot_obs.items():
        is_lead = bool(coach_by_name.get(cname, {}).get("ranking_lead"))
        cap = _LEAD_CAP if is_lead else 2
        if len(obs) > cap:
            vr.add_hard("Coach Slot Conflicts",
                f"{cname} Day{day} Slot{slot_idx}: {len(obs)} assignments")
        elif len(obs) >= 2:
            all_part = all(o.get("half") for o in obs)
            distinct_games = len({id(o["game"]) for o in obs}) == len(obs)
            if not (all_part and distinct_games):
                vr.add_hard("Coach Slot Conflicts",
                    f"{cname} Day{day} Slot{slot_idx}: full-game or same-pitch "
                    f"observations")

    # >2 ACTIVE in-person coaches per game. Passive observation (assessing a "*"
    # candidate or ranking) does not crowd a game and is uncapped; only coaching
    # and mentoring count toward the limit.
    active_count = defaultdict(int)
    for a in coach_assignments:
        if a.get("purpose") in ACTIVE_INPERSON:
            active_count[id(a["game"])] += 1
    # Coaches-per-game is a SOFT preference now (new model, 2026-07-10): keep games
    # uncrowded (refs dislike crowds). >2 active coaches is a soft item; only a
    # breach of the absolute safety ceiling is a hard violation.
    COACH_SAFETY_CEILING = 4
    for gid, count in active_count.items():
        if count <= MAX_COACHES_PER_GAME:
            continue
        game = next(a["game"] for a in coach_assignments if id(a["game"]) == gid)
        where = f"Day{game['day']} Slot{game['slot']} Field{game['field']}"
        if count > COACH_SAFETY_CEILING:
            vr.add_hard("Coach Overload",
                f"{where}: {count} active coaches (safety ceiling {COACH_SAFETY_CEILING})")
        else:
            vr.add_soft("Crowded Game",
                f"{where}: {count} active coaches (prefer <= {MAX_COACHES_PER_GAME})")

    # Non-remote consecutive runs, over UNIQUE slots (a split slot is still one).
    from coaching_solver import coach_remote_at as _remote_at, coach_available_at as _avail_at

    def _coach_onsite(coach, a):
        """A coach is physically on-site (so bound by the consecutive-run limit)
        if available for that slot and not remote (video) — combining the per-day
        'Day N Availability' column with the global Remote / Onsite From."""
        d, slot = a["day"], a["game"].get("slot")
        return _avail_at(coach, d, slot) and not _remote_at(coach, d, slot)

    for coach in coaches:
        cname = coach["name"]
        for day in range(1, 6):
            if day in held_days:
                continue
            # Only ON-SITE observations count toward the physical consecutive run
            # (a remote coach's off-site video observations are uncapped).
            slots = sorted({a["slot_idx"] for a in coach_assignments
                            if a["coach"]["name"] == cname and a["day"] == day
                            and _coach_onsite(coach, a)})
            if not slots:
                continue
            # Consecutive-run rule (2026-07-10): ideal <= 4, but 5 in a row is
            # TOLERATED (accepted trade-off for ranking coverage); 6+ is a hard
            # violation.
            run = 1
            maxrun = 1
            for i in range(1, len(slots)):
                run = run + 1 if slots[i] == slots[i-1] + 1 else 1
                maxrun = max(maxrun, run)
            if maxrun > CONSEC_TOLERATED:
                vr.add_hard("Coach Consecutive Run",
                    f"{cname} Day{day}: {maxrun} consecutive on-site slots "
                    f"(hard cap {CONSEC_TOLERATED})")
            elif maxrun > MAX_CONSECUTIVE_NON_REMOTE:
                vr.add_soft("Coach Consecutive Run",
                    f"{cname} Day{day}: {maxrun} consecutive on-site slots "
                    f"(tolerated; ideal <= {MAX_CONSECUTIVE_NON_REMOTE})")

    # Restricted pitch violations. A restricted-pitch coach may only observe their
    # allowed pitches WHILE REMOTE (video); once on-site the restriction lifts. Use
    # coach_remote_at so the per-day 'Remote until HH:MM' window (day_onsite_from) is
    # honoured the same way the planner honours it — the global onsite_from alone
    # wrongly treats a per-day remote coach (e.g. Morgan: Day 2 remote until 14:00)
    # as remote ALL day and false-flags their on-site afternoon games.
    for a in coach_assignments:
        coach = a["coach"]
        if not coach.get("restricted_pitches"):
            continue
        day = a["game"].get("day")
        slot = a["game"].get("slot")
        field = a["game"].get("field")
        if day is None or slot is None:
            continue
        if _coach_remote_at(coach, day, slot) and field not in coach["restricted_pitches"]:
            vr.add_hard("Restricted Pitch Violations",
                f"{coach['name']} (remote) assigned to field {field} "
                f"(allowed: {coach['restricted_pitches']})")

    # Developing-coach support (NEW model, 2026-07-10): a HARD floor. At least
    # min_senior_frac of a developing coach's games ACROSS THE TOURNAMENT must be
    # observed alongside a more-senior coach (the old "senior on every game" rule
    # is replaced by this fraction).
    dev_coaches = [c for c in coaches if c.get("developing")]
    for coach in dev_coaches:
        cname = coach["name"]
        frac = coach.get("min_senior_frac", 0.0) or 0.0
        if frac <= 0:
            continue
        my = [a for a in coach_assignments
              if a["coach"]["name"] == cname and a["day"] not in held_days]
        gid_day = {id(a["game"]): a["day"] for a in my}   # unique games -> day
        total = len(gid_day)
        if total == 0:
            continue
        with_senior = 0
        for gid, day in gid_day.items():
            # A mentor must be physically present: a coach observing REMOTELY
            # (by video) cannot mentor a developing coach, so a remote senior on
            # the same game does NOT count toward developing support (director, 2026-07-19).
            has_onsite_senior = False
            for a in coach_assignments:
                if id(a["game"]) != gid or a["day"] != day:
                    continue
                oc = a["coach"]
                if oc["level"] <= coach.get("level", 0):
                    continue
                slot = a["game"].get("slot")
                if not _coach_remote_at(oc, day, slot):
                    has_onsite_senior = True
                    break
            if has_onsite_senior:
                with_senior += 1
        got = with_senior / total
        import math as _m
        need = _m.ceil(frac * total - 1e-9)   # smallest count meeting the % floor
        if with_senior < need:
            # Strong SOFT target (2026-07-10): aim for the %, flag shortfalls, but
            # don't override ranking coverage. "More senior" = any higher-level
            # coach (not only the L5 group).
            vr.add_soft("Developing Coach Support",
                f"{cname}: {with_senior}/{total} games with a more-senior coach "
                f"({got:.0%}) < target floor {frac:.0%} (aim >= {need})")
        vr.add_info(f"DevSupport {cname}",
                    f"{with_senior}/{total} ({got:.0%}) vs floor {frac:.0%}")

    vr.add_info("Total coach assignments", len(coach_assignments))
