"""
coaching_solver.py — Coaching observation plan aligned to referee assignments.

Public API:
    solve_coaching(data, ref_assignments) -> list of coaching assignment dicts

Focus system
------------
Each coach has focus_1 and focus_2 fields (loaded from the Coach tab).
Focus 1 carries slightly more weight than Focus 2 (FOCUS_W1 vs FOCUS_W2).

Supported focus values:
  "1,2,3"      — observe refs at those badge levels
  "4* Upgrade" — observe refs at that badge level with upgrade_status=True
  "Ranking"    — observe rankable refs; urgency ramps up day-by-day since
                 rankings must be complete before Gold Medal day

Timing constraints
------------------
  Ranking:  must be completed by the last appointable day (day before Gold Medal).
            Score multiplied by RANKING_URGENCY[day_index] to front-load coverage.
  Upgrades: can be evaluated on any appointable day, including the last.
"""
import re
from collections import defaultdict

import zones as _zones


def coach_available(coach, day):
    """False only if the coach is Out for the WHOLE ``day`` (optional 'Day N
    Availability' column). A partial 'Out until/from HH:MM' window still leaves
    part of the day available — those slots are handled by coach_available_at.
    Used as a cheap whole-day skip."""
    return day not in (coach.get("unavailable_days") or ())


def coach_available_at(coach, day, slot):
    """False if the coach is Out (unavailable) for this specific ``slot`` — either
    Out all day, or inside a partial 'Out until HH:MM' (out before the time) /
    'Out from HH:MM' (out at/after the time) window."""
    if day in (coach.get("unavailable_days") or ()):
        return False
    ub = (coach.get("unavailable_before") or {}).get(day)
    if ub is not None and slot < ub:
        return False
    ua = (coach.get("unavailable_after") or {}).get(day)
    if ua is not None and slot >= ua:
        return False
    return True


def coach_remote_at(coach, day, slot):
    """True if the coach observes (``day``, ``slot``) REMOTELY, by video — pitch-
    limited, uncapped, and exempt from the physical consecutive-run limit.

    Sources, most specific first (all from 'Day N Availability'), then the global
    'Remote' flag + 'Onsite From' release (unchanged legacy behaviour):
      • Remote all day, • 'Remote until HH:MM' (remote before, on-site from),
      • 'Remote from HH:MM' (on-site before, remote from).
    """
    # Partial-day release times are the most specific — check them first so a
    # per-day split always wins over a whole-day flag if both are somehow set.
    osf = (coach.get("day_onsite_from") or {}).get(day)
    if osf is not None:
        return slot < osf                    # 'Remote until T' — remote before, on-site from
    rf = (coach.get("remote_from") or {}).get(day)
    if rf is not None:
        return slot >= rf                    # 'Remote from T'  — on-site before, remote from
    if day in (coach.get("remote_days") or ()):
        return True                          # Remote all day
    if coach.get("remote"):
        of = coach.get("onsite_from")
        return of is None or (day, slot) < of
    return False


def _effective_pitches(coach, game):
    """Allowed pitches for this coach at this game's day/slot, or None if
    unrestricted.

    Pitch restrictions apply only while the coach is REMOTE (video) for that
    slot; once on-site — via the global 'Onsite From' release or a per-day
    'Remote until HH:MM' — the restriction lifts and any pitch is reachable.
    """
    rp = coach.get("restricted_pitches")
    if not rp:
        return None
    gday, gslot = game.get("day"), game.get("slot")
    if gday is not None and gslot is not None and not coach_remote_at(coach, gday, gslot):
        return None
    return rp


CYCLE = 5           # work-4-rest-1 cadence cycle length
WORK_COUNT = 4      # games to observe before resting
MAX_CONSECUTIVE_NON_REMOTE = 4

# Focus scoring weights (Focus 1 slightly higher than Focus 2)
FOCUS_W1 = 7
FOCUS_W2 = 5

# Per-day ranking urgency multiplier (index 0 = first appointable day).
# Ramps up so ranking coaches prioritise unseen rankable refs on later days.
RANKING_URGENCY = [1.0, 1.5, 2.5, 4.0]   # Days 1-4

# Weight applied per unseen rankable ref when building cross-day coverage.
# Intentionally very high so ranking coaches strongly prefer games that
# cover refs they haven't seen yet anywhere in the tournament.
RANKING_COVERAGE_W = 20

# Soft nudge toward the "focus of the day" (input: Coach Day Focus tab). A
# moderate weight so it steers coaches toward the day's chosen purposes without
# overriding ranking coverage / unseen-ref essentials (director: "priority, soft").
DAY_FOCUS_W = 6

# Coaches-per-game (new model, 2026-07-10): SOFT preference to keep games
# uncrowded (referees dislike lots of coaches on their game). Each on-site coach
# already on a game costs COACH_CROWD_W of priority for the next coach; a hard
# ceiling only stops absurd crowding. Remote (video) coaches don't crowd a game.
COACH_CROWD_W = 9            # penalty per on-site coach already on the game
COACH_PER_GAME_HARD_CEILING = 4   # absolute max on-site coaches (safety only)

# Zone travel (2026-07-17): when an ON-SITE coach's next observation is in a
# far-away zone, there's only the ~5-min between-games gap to get there, so they
# arrive late and miss the start. Penalise a back-to-back (adjacent-slot) move by
# tier: amber = a mild nudge (they still see most of the game — allowed); red =
# strongly avoided (misses a big chunk). Only bites when the coach is physically
# on-site for BOTH adjacent slots; remote/idle-slot moves cost nothing. Green
# (same zone / short hop) is free.
#
# CRITICAL: the red weight is kept STRICTLY BELOW the smallest ranking-coverage
# boost (RANKING_COVERAGE_W * urgency_min * mult_min = 20*1.0*1.0 = 20). So a game
# that gives a ranking coach an unseen rankable ref (>= +20) always beats a green
# alternative that doesn't, even across a red hop — travel can NEVER drop a
# required observation. It only steers among coverage-equivalent games (where it
# still outranks focus/crowd ties). Verified: with these weights the ranking
# coverage is identical to a zones-off build; raising red at/above 20 steals
# coverage (Casey/Avery lost refs at red=45).
TRAVEL_AMBER_W = 3
TRAVEL_RED_W = 15


def _day_focus_boost(purposes, refs_on, coach, ranking_allowed):
    """Priority bonus when a candidate game matches the day's focus purposes.
    ``purposes`` is a list of canonical tokens: ranking/assessing/coaching/mentoring."""
    if not purposes or not refs_on:
        return 0.0
    b = 0.0
    for p in purposes:
        if p == "ranking":
            if ranking_allowed and any(r.get("rankable") for r in refs_on):
                b += 1.0
        elif p == "assessing":          # first look at "*" upgrade candidates
            if any(r.get("upgrade_status") for r in refs_on):
                b += 1.0
        elif p == "coaching":           # development: upgrade candidates / enhanced
            if any(r.get("upgrade_status") or r.get("enhanced") for r in refs_on):
                b += 1.0
        elif p == "mentoring":          # senior working alongside developing coaches
            if coach_has_coach_coaches(coach):
                b += 1.0
    return b


# ─── focus parsing ──────────────────────────────────────────────────────────

def _parse_focus(focus_str):
    """
    Parse a focus string into a structured dict, or None if empty/unrecognised.

    Returns one of:
      {"type": "badge_levels", "levels": [int, ...]}
      {"type": "upgrade",      "badge_level": int}
      {"type": "ranking"}
      {"type": "coach_coaches"}
    """
    if not focus_str:
        return None
    s = str(focus_str).strip()
    if not s:
        return None

    if s.lower() == "ranking":
        return {"type": "ranking"}

    # "Ranking Lead" — a ranking coach who does half-game observations to see as
    # many refs as possible (handled specially in scheduling); for cohort scoring
    # it counts as a ranking focus.
    if s.lower() in ("ranking lead", "ranking-lead", "rankinglead"):
        return {"type": "ranking"}

    # "Coach Coaches" / "Coach the Coaches" — mentor developing coaches
    if re.match(r'^coach\s+(the\s+)?coaches$', s.lower()):
        return {"type": "coach_coaches"}

    # "N* Upgrade" / "N Upgrade" / "LN Upgrades" (EYTC26 style, e.g.
    # "L2 Upgrades" = the badge-2* upgrade cohort)
    m = re.match(r'^L?(\d+)\*?\s+[Uu]pgrades?$', s)
    if m:
        return {"type": "upgrade", "badge_level": int(m.group(1))}

    # Comma-separated badge level integers e.g. "4,5" or "1,2,3"
    try:
        levels = [int(x.strip()) for x in s.split(",") if x.strip()]
        if levels:
            return {"type": "badge_levels", "levels": levels}
    except ValueError:
        pass

    return None


def coach_cohort_specs(coach):
    """The de-duplicated list of a coach's cohort focuses, from BOTH the Coach-tab
    Focus 1/2/3 columns AND any cohort assigned via the Coaching Rules tab
    (``coach['rule_cohorts']`` — a list of focus-label strings like '4* Upgrade').
    Order preserved (Focus columns first) so Focus 1 keeps the higher weight.
    Now also unions the per-day focus labels (Coach tab 'Day N - Focus' columns),
    so a coach's OVERALL cohorts/roles reflect everything they do across the week."""
    labels = [coach.get("focus_1"), coach.get("focus_2"), coach.get("focus_3")]
    labels += list(coach.get("rule_cohorts", []) or [])
    for _labs in (coach.get("day_specs") or {}).values():
        labels += _labs
    specs, seen = [], set()
    for lab in labels:
        pf = _parse_focus(lab)
        if not pf:
            continue
        key = (pf["type"], pf.get("badge_level"), tuple(pf.get("levels", [])))
        if key in seen:
            continue
        seen.add(key)
        specs.append(pf)
    return specs


def coach_cohort_specs_for_day(coach, day):
    """Cohort focuses ACTIVE on a given day: that day's 'Day N - Focus' labels
    plus any standing Coaching-Rules cohorts. Empty list = general coverage that
    day (no special cohort priority). Order preserved (Focus 1 keeps higher weight)."""
    labels = list((coach.get("day_specs") or {}).get(day, []))
    labels += list(coach.get("rule_cohorts", []) or [])
    specs, seen = [], set()
    for lab in labels:
        pf = _parse_focus(lab)
        if not pf:
            continue
        key = (pf["type"], pf.get("badge_level"), tuple(pf.get("levels", [])))
        if key in seen:
            continue
        seen.add(key)
        specs.append(pf)
    return specs


def coach_is_ranking(coach):
    return bool(coach.get("ranking")
                or any(s["type"] == "ranking" for s in coach_cohort_specs(coach)))


def coach_has_coach_coaches(coach):
    return any(s["type"] == "coach_coaches" for s in coach_cohort_specs(coach))


# ─── upgrade voting panels (NEW model) ────────────────────────────────────────
# A referee cohort "N*" = a ref currently at level N upgrading to N+1. The panel
# eligible to VOTE on that upgrade = coaches whose Upgrade Voting set contains the
# TARGET level (N+1). A vote requires a full-game observation.

def upgrade_target_level(ref):
    """The badge level this upgrade candidate is going FOR (current + 1), or None
    if the ref isn't an upgrade candidate / has no numeric badge level."""
    if not ref.get("upgrade_status"):
        return None
    lv = ref.get("badge_level")
    return (lv + 1) if isinstance(lv, int) else None


def coach_can_vote(coach, target_level):
    """True if this coach is eligible to vote on an upgrade to ``target_level``
    (their Upgrade Voting set contains it)."""
    if target_level is None:
        return False
    return target_level in (coach.get("upgrade_voting") or set())


def voting_panel(coaches, ref):
    """Coaches eligible to vote on ``ref``'s upgrade (empty if not a candidate)."""
    t = upgrade_target_level(ref)
    if t is None:
        return []
    return [c for c in coaches if coach_can_vote(c, t)]


def is_senior_coach(coach):
    """A top (L5, non-developing) coach — used for the seniority skew (senior eyes
    onto the harder/higher-star upgrades) and L5-spread anti-clustering."""
    return (coach.get("level") == 5) and not coach.get("developing")


def _rankable_on_day(ref, day):
    """Day-aware rankable: rankable on ``day`` per the per-day 'Rank Day N' list."""
    if day is None:
        return bool(ref.get("rankable"))
    return day in ref.get("rank_days", ())


def _focus_score(focus, refs, day_index, total_days, ranking_allowed=True, day=None):
    """
    Score a candidate set of refs against one focus definition.
    Returns a float; 0 if the focus doesn't apply or no refs match.

    ``ranking_allowed`` is False on the finals day: ranking must be complete
    before the finals day, so a ranking focus scores 0 there (coaches spend the
    finals day on upgrade assessment / coaching instead).
    """
    if focus is None or not refs:
        return 0.0

    ftype = focus["type"]

    if ftype == "badge_levels":
        levels = set(focus["levels"])
        if any(r.get("badge_level") in levels for r in refs):
            return 1.0

    elif ftype == "upgrade":
        target = focus["badge_level"]
        if any(r.get("badge_level") == target and r.get("upgrade_status") for r in refs):
            return 1.0

    elif ftype == "ranking":
        if ranking_allowed and any(_rankable_on_day(r, day) for r in refs):
            urgency = RANKING_URGENCY[min(day_index, len(RANKING_URGENCY) - 1)]
            return urgency

    return 0.0


# ─── helpers ────────────────────────────────────────────────────────────────

def _build_slot_index(games):
    """Return the day's slots in CHRONOLOGICAL order and {slot -> [games]}.

    The slot order drives each coach's work-4-rest-1 cadence (via slot_idx), so it
    MUST be chronological — otherwise a coach's rest slots land at arbitrary times
    of day that the (chronological) ranking gap-fill and coverage passes then
    re-fill, collapsing the cadence and producing 6-12-in-a-row sweeps. Ordering by
    game first-appearance (the old behaviour) scrambled the cadence; sorting by slot
    time makes the main loop agree with every other pass, so rests are preserved.
    """
    slot_to_games = defaultdict(list)
    for g in games:
        slot_to_games[g["slot"]].append(g)
    return sorted(slot_to_games.keys()), slot_to_games


def _refs_on_game(game, ref_assignments):
    """Return list of ref dicts assigned to this game."""
    gid = id(game)
    return [a["ref"] for a in ref_assignments if id(a["game"]) == gid]


def _game_key(game):
    return (game["day"], game["slot"], game.get("field"))


def _is_in_cycle_work(slot_idx, phase_offset):
    """True if this slot_idx (0-based within day) is a work slot for this coach."""
    pos = (slot_idx - phase_offset) % CYCLE
    return pos < WORK_COUNT


# ─── main solver ─────────────────────────────────────────────────────────────

def _is_onsite(coach, day, slot):
    """True if the coach is physically present at (day, slot) — bound by the
    consecutive-run limit and counting toward a game's on-site crowd.

    False if the coach is unavailable that day, or remote (video) at this slot.
    Presence combines the per-day 'Day N Availability' column with the global
    'Remote' flag + 'Onsite From' release (see coach_remote_at)."""
    if not coach_available_at(coach, day, slot):
        return False
    return not coach_remote_at(coach, day, slot)


def solve_coaching(data, ref_assignments):
    """
    Produce coaching assignments.

    Returns list of {coach, game, day, slot_idx, ref_observed}.
    """
    coaches = data["coaches"]
    settings = data["settings"]
    day_focus = settings.get("day_focus", {}) or {}   # {day -> [purpose tokens]}
    zcfg = data.get("zones") or settings.get("zones")  # zone travel model or None
    _held = set(data.get("held_days", []))
    _locked = set(data.get("locked_days", []))
    _finals = set(data.get("finals_days", []))
    # Coaching runs on the finals day too — upgrade candidates are still assessed
    # and coaches still coach — just no RANKING (ranking must finish before the
    # finals day). Locked days are already complete, so excluded.
    appointable_days = [d for d in range(1, 6)
                        if d not in _locked and (d not in _held or d in _finals)]
    ranking_days = set(d for d in appointable_days if d not in _finals)

    # Build index: day -> slot_order, slot -> games with refs
    ref_assign_by_day = defaultdict(list)
    for a in ref_assignments:
        ref_assign_by_day[a["day"]].append(a)

    all_coaching = []

    # Pre-parse every cohort focus for each coach (Focus columns + Coaching Rules
    # tab), so a coach assigned several cohorts is scored on ALL of them.
    coach_specs = {c["name"]: coach_cohort_specs(c) for c in coaches}

    # Identify ranking coaches: those flagged as Ranking OR with a Ranking focus.
    # These coaches must observe every rankable ref at least once across the
    # whole tournament for that ref to receive a ranking.
    ranking_coach_names = {c["name"] for c in coaches if coach_is_ranking(c)}

    # Cross-day seen tracker — persists across all days so each ranking coach
    # knows which rankable refs they still need to observe.
    cross_day_seen = defaultdict(set)   # coach_name -> set of ref display names

    # Regret tracker: each time the solver picks a different game in a slot where
    # an unseen rankable ref was also available, the ref's miss_count increments.
    # Refs with a high miss_count get a multiplied ranking bonus so they eventually
    # beat competing games with more "easy" refs in the same slot.
    miss_count = defaultdict(lambda: defaultdict(int))  # [cname][ref_display]

    # ── Scarcity pre-computation ──────────────────────────────────────────────
    # For each ranking coach × rankable ref, count how many work slots exist
    # across the whole tournament where the coach could potentially observe that
    # ref (right pitch, work slot in cadence, ref actually playing).
    # Refs with few opportunities are "scarce" and get a higher priority boost
    # in the main solver to ensure they are covered before all slots fill up.
    SCARCITY_THRESHOLD = 4   # ≤ this many opportunities → apply multiplier
    SCARCITY_MULTIPLIER = 6  # multiply ranking bonus by this for scarce refs

    scarcity_opps = defaultdict(lambda: defaultdict(int))  # [ref_display][cname]
    for ci, coach in enumerate(coaches):
        cname = coach["name"]
        if cname not in ranking_coach_names:
            continue
        phase = ci % CYCLE
        for d in appointable_days:
            if d not in ranking_days:      # no ranking opportunities on the finals day
                continue
            if not coach_available(coach, d):   # coach is Out this day
                continue
            d_assignments = ref_assign_by_day[d]
            d_slots = sorted(set(a["game"]["slot"] for a in d_assignments))
            for slot_idx, slot in enumerate(d_slots):
                if not _is_in_cycle_work(slot_idx, phase):
                    continue
                if not coach_available_at(coach, d, slot):   # Out this slot
                    continue
                for a in d_assignments:
                    if a["game"]["slot"] != slot:
                        continue
                    _ap = _effective_pitches(coach, a["game"])
                    if _ap is not None and a["game"].get("field") not in _ap:
                        continue
                    if _rankable_on_day(a["ref"], d):
                        scarcity_opps[a["ref"]["display"]][cname] += 1

    for day_index, day in enumerate(appointable_days):
        total_days = len(appointable_days)
        ranking_allowed = day in ranking_days   # False on the finals day
        day_ref_assignments = ref_assign_by_day[day]

        # Get all games with at least one referee today
        games_today = list({id(a["game"]): a["game"] for a in day_ref_assignments}.values())
        if not games_today:
            continue

        slot_order, slot_to_games = _build_slot_index(
            [a["game"] for a in day_ref_assignments]
        )

        # Track per-coach state for the day
        coach_slot_busy = defaultdict(set)   # (day, slot_idx) -> {coach_name}
        coach_consecutive = defaultdict(int)  # coach_name -> consecutive work slots (non-remote)
        coach_last = {}                       # coach_name -> (slot_idx, game) last observed today
        coach_seen_refs = defaultdict(set)    # coach_name -> set of ref display names seen today
        game_coach_count = defaultdict(int)   # game_id -> number of coaches assigned

        # Determine phase offsets: each coach gets offset = index % CYCLE
        for ci, coach in enumerate(coaches):
            phase = ci % CYCLE
            # Per-day availability: a coach marked 'Out' this day is never
            # scheduled (hard). Remote days are handled per-slot below.
            if not coach_available(coach, day):
                continue
            # Per-day cohort focus (Coach tab 'Day N - Focus' cells); empty on a
            # blank day = general coverage (unseen-ref / ranking-coverage boosts
            # still apply).
            specs = coach_cohort_specs_for_day(coach, day)

            for slot_idx, slot in enumerate(slot_order):
                cname = coach["name"]

                # Time-based Out: coach is unavailable for this specific slot
                # (partial 'Out until/from HH:MM' window). Treat like a forced
                # break so the physical consecutive run restarts afterwards.
                if not coach_available_at(coach, day, slot):
                    coach_consecutive[cname] = 0
                    continue

                onsite_now = _is_onsite(coach, day, slot)

                # Cadence check
                if not _is_in_cycle_work(slot_idx, phase):
                    if onsite_now:
                        coach_consecutive[cname] = 0
                    continue

                # Physical consecutive-run limit — applies whenever the coach is
                # ON-SITE (non-remote always, or a remote coach past their on-site
                # release). Off-site remote coaches observe by video, uncapped.
                if onsite_now:
                    if coach_consecutive[cname] >= MAX_CONSECUTIVE_NON_REMOTE:
                        coach_consecutive[cname] = 0
                        continue  # forced rest

                # Slot conflict check
                if cname in coach_slot_busy.get((day, slot_idx), set()):
                    continue

                # Find best game to observe this slot
                slot_games = slot_to_games.get(slot, [])
                candidate_games = []

                for game in slot_games:
                    gid = id(game)

                    # Coaches-per-game is now a SOFT preference (new model, 2026-07-10):
                    # referees dislike crowded games, so extra on-site coaches are
                    # penalised (applied below) rather than hard-blocked. Only a hard
                    # SAFETY ceiling remains so a game can't become absurdly crowded.
                    if (game_coach_count[gid] >= COACH_PER_GAME_HARD_CEILING
                            and not coach_remote_at(coach, day, slot)):
                        continue

                    # Remote coach restricted pitches (time-aware: lifts once on-site)
                    _ap = _effective_pitches(coach, game)
                    if _ap is not None and game.get("field") not in _ap:
                        continue

                    refs_on = _refs_on_game(game, day_ref_assignments)
                    if not refs_on:
                        continue

                    # Score this game for priority
                    priority = 0.0

                    # ── Focus scoring ──────────────────────────────────────
                    # Focus 1 (weight FOCUS_W1) + Focus 2 (weight FOCUS_W2)
                    # Ranking focus applies urgency multiplier based on day_index
                    # Score EVERY cohort the coach covers (Focus columns + rules
                    # tab). The first focus keeps the higher weight; the rest share
                    # FOCUS_W2 so a coach assigned many cohorts still prioritises
                    # each of their referees.
                    for _si, _spec in enumerate(specs):
                        w = FOCUS_W1 if _si == 0 else FOCUS_W2
                        priority += w * _focus_score(_spec, refs_on, day_index,
                                                     total_days, ranking_allowed, day=day)

                    # Legacy ranking boost (retained for coaches with Ranking flag
                    # but no explicit focus entry — keeps backwards compatibility)
                    if coach.get("ranking") and not specs and ranking_allowed:
                        has_rankable = any(_rankable_on_day(r, day) for r in refs_on)
                        if has_rankable:
                            rankable_refs = [r for r in refs_on if _rankable_on_day(r, day)]
                            already_seen = all(
                                r["display"] in coach_seen_refs[cname] for r in rankable_refs
                            )
                            if already_seen:
                                priority -= 5
                            else:
                                priority += 10

                    # ── Focus of the day (soft) ────────────────────────────
                    # Per-coach, per-day purpose priority from the Coach tab's
                    # "Day N Focus 1/2" columns; falls back to the optional global
                    # Coach Day Focus tab if a coach has no focus set that day.
                    _cf = coach.get("day_focus", {}).get(day) or day_focus.get(day, [])
                    priority += DAY_FOCUS_W * _day_focus_boost(
                        _cf, refs_on, coach, ranking_allowed)

                    # Unseen-ref priority boost (day-local, any ref)
                    unseen = [r for r in refs_on if r["display"] not in coach_seen_refs[cname]]
                    priority += len(unseen) * 3

                    # ── Cross-day ranking coverage boost ──────────────────
                    # For ranking coaches: strongly favour games that contain
                    # rankable refs they haven't observed ANYWHERE yet.
                    # Two amplifiers (whichever is larger applies):
                    #  • Scarcity: ref appears in few work-slot opportunities
                    #    for this coach (e.g. The director's remote pitch restriction)
                    #  • Regret: ref has been available but skipped many times
                    #    because competing games had more rankable refs
                    if cname in ranking_coach_names and ranking_allowed:
                        unseen_rankable = [
                            r for r in refs_on
                            if _rankable_on_day(r, day)
                            and r["display"] not in cross_day_seen[cname]
                        ]
                        if unseen_rankable:
                            urgency = RANKING_URGENCY[
                                min(day_index, len(RANKING_URGENCY) - 1)
                            ]
                            for r in unseen_rankable:
                                opps = scarcity_opps[r["display"]][cname]
                                scarcity_mult = (SCARCITY_MULTIPLIER
                                                 if opps <= SCARCITY_THRESHOLD
                                                 else 1.0)
                                # Regret: ramps up slowly (0.5 per miss) and
                                # is capped at SCARCITY_MULTIPLIER to avoid
                                # extreme overcompensation across coaches.
                                misses = miss_count[cname][r["display"]]
                                regret_mult = min(SCARCITY_MULTIPLIER,
                                                  1.0 + misses * 0.5)
                                mult = max(scarcity_mult, regret_mult)
                                priority += RANKING_COVERAGE_W * urgency * mult

                    # Anti-clustering (director): the value of coaching is working ACROSS
                    # levels, not with your own. Compute who is already on this game
                    # this slot and steer accordingly.
                    on_game_now = [a["coach"] for a in all_coaching
                                   if id(a["game"]) == gid and a["day"] == day
                                   and a["slot_idx"] == slot_idx]
                    if coach.get("developing"):
                        # Don't cluster same-level developing coaches (little value,
                        # and it fills the 2-coach cap so no senior can join to
                        # mentor). Same level -> last resort; other developing -> mild.
                        my_lvl = coach.get("level", 0)
                        for oc in on_game_now:
                            if not oc.get("developing"):
                                continue
                            if (oc.get("level", 0)) == my_lvl:
                                priority -= 1e6
                            else:
                                priority -= 50
                    else:
                        # Senior (L5) coach: spread the seniors out so they barely
                        # work together — their value is with the OTHER levels. Avoid
                        # a game already holding another senior unless nothing else is
                        # available.
                        for oc in on_game_now:
                            if not oc.get("developing"):
                                priority -= 1e6

                    # Soft crowd penalty (new model): keep games uncrowded. Only an
                    # ON-SITE coach adds to the crowd, and only existing ON-SITE
                    # coaches count — a remote (video) observer doesn't crowd a game.
                    if onsite_now:
                        crowd = sum(1 for oc in on_game_now
                                    if _is_onsite(oc, day, slot))
                        priority -= COACH_CROWD_W * crowd

                    # ── Zone-travel penalty (soft, weighted high) ──────────
                    # If this coach is on-site and their immediately-preceding
                    # observation was in the adjacent slot (a true back-to-back)
                    # while also on-site, penalise a far zone hop: amber = mild
                    # nudge, red = strongly avoided. Green (reachable in the gap)
                    # is free. A prior appointment with an idle slot between is
                    # not a back-to-back — no penalty.
                    if zcfg and onsite_now:
                        _prev = coach_last.get(cname)
                        if _prev is not None and _prev[0] == slot_idx - 1:
                            _pslot = slot_order[_prev[0]]
                            if _is_onsite(coach, day, _pslot):
                                _t = _zones.tier(zcfg, _prev[1].get("field"),
                                                 game.get("field"))
                                if _t == "amber":
                                    priority -= TRAVEL_AMBER_W
                                elif _t == "red":
                                    priority -= TRAVEL_RED_W

                    candidate_games.append((priority, game, refs_on))

                if not candidate_games:
                    if _is_onsite(coach, day, slot):
                        coach_consecutive[cname] = 0
                    continue

                # Pick highest priority game
                candidate_games.sort(key=lambda x: -x[0])
                _, best_game, best_refs = candidate_games[0]

                # ── Regret recording ──────────────────────────────────────────
                # For ranking coaches: note which unseen rankable refs were
                # available this slot but not chosen.  Their miss_count rises,
                # boosting their priority in future slots.
                if cname in ranking_coach_names:
                    chosen_disp = {r["display"] for r in best_refs}
                    for _, cg, crefs in candidate_games[1:]:   # unchosen games
                        for r in crefs:
                            if (r.get("rankable")
                                    and r["display"] not in cross_day_seen[cname]
                                    and r["display"] not in chosen_disp):
                                miss_count[cname][r["display"]] += 1

                # Record assignment
                gid = id(best_game)
                ref_display = best_refs[0]["display"] if best_refs else ""
                all_coaching.append({
                    "coach":         coach,
                    "game":          best_game,
                    "day":           day,
                    "slot_idx":      slot_idx,
                    "ref_observed":  ref_display,
                })
                coach_slot_busy[(day, slot_idx)].add(cname)
                game_coach_count[gid] += 1
                coach_last[cname] = (slot_idx, best_game)   # for zone-travel adjacency
                for r in best_refs:
                    coach_seen_refs[cname].add(r["display"])
                    cross_day_seen[cname].add(r["display"])  # persist across days

                if _is_onsite(coach, day, slot):
                    coach_consecutive[cname] += 1

        # Dev/senior pairing: ensure developing coaches have seniors alongside them
        _ensure_dev_senior_pairing(coaches, day, all_coaching, coach_slot_busy, slot_order, slot_to_games, day_ref_assignments, game_coach_count)

    print(f"Coaching: {len(all_coaching)} observations scheduled")

    # ── Ranking gap-fill pass ─────────────────────────────────────────────────
    # Insert any remaining uncovered (ranking_coach, rankable_ref) pairs,
    # breaking cadence if a feasible slot exists.
    if ranking_coach_names and ranking_days:
        all_rankable = [r for r in data["referees"] if r.get("rankable")]
        all_coaching = _fill_ranking_gaps(
            coaches, ranking_coach_names, all_rankable, cross_day_seen,
            ref_assign_by_day, all_coaching, sorted(ranking_days),
        )

    # ── Ranking coverage report ───────────────────────────────────────────────
    # When every coaching day is already locked/finals (e.g. a finals-day build),
    # there are no appointable days to schedule coaching on — ranking is complete
    # from earlier runs, so skip the (misleading) 0/32 coverage warning.
    if ranking_coach_names and not ranking_days:
        print("Coaching: no ranking days this run — ranking already complete on "
              "the locked/earlier days (finals day is coaching/upgrades only).")
    elif ranking_coach_names:
        all_rankable = [r for r in data["referees"] if r.get("rankable")]
        print(f"Ranking coverage ({len(all_rankable)} rankable refs, "
              f"{len(ranking_coach_names)} ranking coaches):")
        all_covered = True
        for cname in sorted(ranking_coach_names):
            seen_rankable = {r["display"] for r in all_rankable
                             if r["display"] in cross_day_seen[cname]}
            unseen = [r["display"] for r in all_rankable
                      if r["display"] not in cross_day_seen[cname]]
            if unseen:
                all_covered = False
                print(f"  {cname}: {len(seen_rankable)}/{len(all_rankable)} — "
                      f"MISSING {len(unseen)}: {', '.join(unseen[:5])}"
                      + (" ..." if len(unseen) > 5 else ""))
            else:
                print(f"  {cname}: {len(seen_rankable)}/{len(all_rankable)} ✓")
        if all_covered:
            print("  All ranking coaches achieved full coverage.")
        else:
            print("  WARNING: Some rankable refs not seen by all ranking coaches.")

    return all_coaching


def _fill_ranking_gaps(coaches, ranking_coach_names, all_rankable, cross_day_seen,
                       ref_assign_by_day, all_coaching, appointable_days):
    """
    Post-processing coverage pass — two phases, iterative until stable.

    Phase 1 — Direct insert:
        Find a cadence-WORK slot where the coach is free and the ref is playing.
        Never uses rest slots so consecutive-run counts stay valid.

    Phase 2 — Swap:
        If Phase 1 fails, swap one of the coach's existing work-slot observations
        for the missing ref's game. The traded game loses one coach.
        Still avoids rest slots.

    Key design points:
      - Only on-site coaches count toward the 2-coach-per-game cap; remote coaches
        observe via video and are uncapped.
      - After each Phase 2 swap, the coach's actual seen-set is rebuilt from scratch
        to avoid stale entries (Phase 2 swaps can remove coverage of other refs).
      - Multiple passes are run until no further improvement can be made.
      - Pitch restrictions are always respected.
    """
    coach_phase    = {coaches[i]["name"]: i % CYCLE for i in range(len(coaches))}
    coach_by_name  = {c["name"]: c for c in coaches}
    # Remote-ness is per (day, slot) now (coach_remote_at) — a coach may be on-site
    # some days and video-only on others. Only on-site observations count toward a
    # game's 2-coach cap; remote (video) observers are uncapped.

    # Build game -> all refs lookup from referee assignments (static throughout)
    game_to_all_refs = defaultdict(list)
    for day in appointable_days:
        for a in ref_assign_by_day[day]:
            game_to_all_refs[id(a["game"])].append(a["ref"])

    def _actual_seen(cname):
        """Return the set of ref display names this coach actually observes
        in the current all_coaching list (ALL refs on each assigned game)."""
        seen = set()
        for a in all_coaching:
            if a["coach"]["name"] == cname:
                for r in game_to_all_refs[id(a["game"])]:
                    seen.add(r["display"])
        return seen

    def _rebuild_state():
        """Rebuild slot-busy map and on-site game coach count from all_coaching."""
        cb = defaultdict(set)
        oc = defaultdict(int)
        for a in all_coaching:
            cb[(a["coach"]["name"], a["day"])].add(a["game"]["slot"])
            if not coach_remote_at(a["coach"], a["day"], a["game"]["slot"]):
                oc[id(a["game"])] += 1
        return cb, oc

    total_added = 0

    for _iteration in range(4):          # up to 4 passes
        coach_slot_busy, onsite_game_count = _rebuild_state()

        # Compute which refs are truly rankable right now (seen by ALL ranking
        # coaches).  Phase 2 uses this to avoid wasting vetos on refs that are
        # ALREADY unrankable because another coach can't see them — losing such
        # a ref for the current coach has no effect on the truly-rankable count.
        truly_rankable_set = {
            r["display"] for r in all_rankable
            if all(r["display"] in _actual_seen(cn) for cn in ranking_coach_names)
        }

        # Find all (coach, ref) pairs still missing from actual coaching
        still_missing = [
            (cname, ref)
            for cname in sorted(ranking_coach_names)
            for ref in all_rankable
            if ref["display"] not in _actual_seen(cname)
        ]
        if not still_missing:
            break

        added_this_pass = 0

        for cname, ref in still_missing:
            coach = coach_by_name[cname]
            phase = coach_phase.get(cname, 0)
            placed = False

            # ── Phase 1: direct insert into a free work-slot ──────────────
            # Gather every valid placement, then prefer a game that does NOT
            # already hold another senior coach (director: spread the L5s so they
            # barely work together). Coverage-neutral — the coach still lands on a
            # game where the missing ref plays; we just pick the least-crowded one.
            def _has_other_senior(gid):
                return any(id(a["game"]) == gid
                           and a["coach"]["name"] != cname
                           and not a["coach"].get("developing")
                           for a in all_coaching)

            candidates = []
            for day in appointable_days:
                if not coach_available(coach, day):   # coach is Out this day
                    continue
                day_assignments = ref_assign_by_day[day]
                day_slots = sorted(set(a["game"]["slot"] for a in day_assignments))
                ref_game_ids = sorted({id(a["game"]) for a in day_assignments
                                if a["ref"]["display"] == ref["display"]})
                if not ref_game_ids:
                    continue

                for gid in ref_game_ids:
                    game = next(a["game"] for a in day_assignments
                                if id(a["game"]) == gid)
                    slot_time = game["slot"]
                    slot_idx  = day_slots.index(slot_time)

                    _ap = _effective_pitches(coach, game)
                    if _ap is not None and game.get("field") not in _ap:
                        continue
                    if not _is_in_cycle_work(slot_idx, phase):
                        continue
                    if not coach_available_at(coach, day, slot_time):
                        continue          # Out this slot
                    if slot_time in coach_slot_busy.get((cname, day), set()):
                        continue
                    # Cap check: only on-site coaches count toward per-game limit
                    if (not coach_remote_at(coach, day, slot_time)
                            and onsite_game_count[gid] >= 2):
                        continue

                    crowd = 1 if (not coach.get("developing")
                                  and _has_other_senior(gid)) else 0
                    candidates.append((crowd, day, game, slot_idx, slot_time, gid))

            if candidates:
                # senior-free games first, then earliest day/slot for determinism
                candidates.sort(key=lambda c: (c[0], c[1], c[3], c[5]))
                _crowd, day, game, slot_idx, slot_time, gid = candidates[0]
                all_coaching.append({
                    "coach": coach, "game": game, "day": day,
                    "slot_idx": slot_idx, "ref_observed": ref["display"],
                })
                coach_slot_busy[(cname, day)].add(slot_time)
                if not coach_remote_at(coach, day, slot_time):
                    onsite_game_count[gid] += 1
                added_this_pass += 1
                placed = True

            if placed:
                continue

            # ── Phase 2: swap existing work-slot observation ───────────────
            # Allow a swap if:
            #   (a) we gain at least 1 new rankable ref (the target), AND
            #   (b) every rankable ref we would lose can be recovered via a
            #       free Phase-1 slot elsewhere in the schedule.
            # If (b) holds, the next iteration's Phase 1 will restore coverage
            # of those refs, so the swap is safe.
            rankable_displays = {r["display"] for r in all_rankable}
            current_seen = _actual_seen(cname)

            def _can_recover_elsewhere(r_disp, exclude_gid):
                """Return True if this coach has a free work-slot where r_disp
                plays in a game other than exclude_gid."""
                for d2 in appointable_days:
                    if not coach_available(coach, d2):   # coach is Out this day
                        continue
                    d2_assignments = ref_assign_by_day[d2]
                    d2_slots = sorted(set(a["game"]["slot"] for a in d2_assignments))
                    for a2 in d2_assignments:
                        if a2["ref"]["display"] != r_disp:
                            continue
                        g2id = id(a2["game"])
                        if g2id == exclude_gid:
                            continue
                        g2 = a2["game"]
                        si2 = d2_slots.index(g2["slot"])
                        if not _is_in_cycle_work(si2, phase):
                            continue
                        if not coach_available_at(coach, d2, g2["slot"]):
                            continue          # Out this slot
                        if g2["slot"] in coach_slot_busy.get((cname, d2), set()):
                            continue
                        if (not coach_remote_at(coach, d2, g2["slot"])
                                and onsite_game_count[g2id] >= 2):
                            continue
                        _ap = _effective_pitches(coach, g2)
                        if _ap is not None and g2.get("field") not in _ap:
                            continue
                        return True
                return False

            for day in appointable_days:
                if not coach_available(coach, day):   # coach is Out this day
                    continue
                day_assignments = ref_assign_by_day[day]
                day_slots = sorted(set(a["game"]["slot"] for a in day_assignments))
                ref_game_ids = sorted({id(a["game"]) for a in day_assignments
                                if a["ref"]["display"] == ref["display"]})
                if not ref_game_ids:
                    continue

                for gid in ref_game_ids:
                    game = next(a["game"] for a in day_assignments
                                if id(a["game"]) == gid)
                    slot_time = game["slot"]
                    slot_idx  = day_slots.index(slot_time)

                    _ap = _effective_pitches(coach, game)
                    if _ap is not None and game.get("field") not in _ap:
                        continue
                    if not _is_in_cycle_work(slot_idx, phase):
                        continue
                    if not coach_available_at(coach, day, slot_time):
                        continue          # Out this slot
                    if slot_time not in coach_slot_busy.get((cname, day), set()):
                        continue          # not busy → Phase 1 should have caught it
                    if (not coach_remote_at(coach, day, slot_time)
                            and onsite_game_count[gid] >= 2):
                        continue          # target game already has 2 on-site coaches

                    existing_idx = next(
                        (i for i, a in enumerate(all_coaching)
                         if a["coach"]["name"] == cname
                         and a["day"] == day
                         and a["game"]["slot"] == slot_time),
                        None,
                    )
                    if existing_idx is None:
                        continue

                    old_gid = id(all_coaching[existing_idx]["game"])
                    old_refs = {r["display"] for r in game_to_all_refs[old_gid]}
                    new_refs = {r["display"] for r in game_to_all_refs[gid]}

                    # Refs we'd gain that aren't already seen
                    would_gain = (new_refs & rankable_displays) - current_seen
                    if not would_gain:
                        continue          # nothing new to gain

                    # Refs we'd truly lose (not covered by any other observation AND
                    # not recoverable via a free Phase-1 slot)
                    at_risk = (old_refs & rankable_displays) - new_refs
                    unrecoverable = set()
                    for r_disp in at_risk:
                        covered_in_other_obs = any(
                            a["coach"]["name"] == cname
                            and id(a["game"]) != old_gid
                            and any(rx["display"] == r_disp
                                    for rx in game_to_all_refs[id(a["game"])])
                            for a in all_coaching
                        )
                        if not covered_in_other_obs:
                            # Can this ref be recovered in another free slot?
                            if not _can_recover_elsewhere(r_disp, old_gid):
                                unrecoverable.add(r_disp)

                    if unrecoverable:
                        continue   # swap would permanently lose coverage of some refs

                    if not coach_remote_at(coach, day, slot_time):
                        onsite_game_count[old_gid] -= 1
                    del all_coaching[existing_idx]

                    all_coaching.append({
                        "coach": coach, "game": game, "day": day,
                        "slot_idx": slot_idx, "ref_observed": ref["display"],
                    })
                    if not coach_remote_at(coach, day, slot_time):
                        onsite_game_count[gid] += 1
                    # Refresh current_seen after the swap
                    current_seen = _actual_seen(cname)

                    added_this_pass += 1
                    placed = True
                    break

                if placed:
                    break

        total_added += added_this_pass
        if added_this_pass == 0:
            break   # converged — no further improvement possible

    # ── Phase 3: truly-rankable-aware swap ───────────────────────────────────
    # Phases 1 & 2 are conservative: they reject any swap that loses a rankable
    # ref that can't be recovered for *this* coach, even if that ref is already
    # unrankable because another coach can't see it.
    #
    # Phase 3 relaxes that veto specifically for refs that are ALREADY outside
    # the truly-rankable set (blocked by a different coach's gap).  It only
    # executes a swap when:
    #   (a) the gained ref IS seen by all OTHER ranking coaches (so covering it
    #       for this coach makes it newly truly-rankable), AND
    #   (b) every at-risk ref is EITHER covered elsewhere by this coach OR is
    #       already not truly rankable (losing it here has no effect on the
    #       truly-rankable count).
    #
    # This safely converts "Godwin-type" blocks (Avery can't see Godwin, so
    # losing Godwin for Casey costs nothing) into newly truly-rankable refs.

    phase3_added = 0
    coach_slot_busy, onsite_game_count = _rebuild_state()
    truly_rankable_set = {
        r["display"] for r in all_rankable
        if all(r["display"] in _actual_seen(cn) for cn in ranking_coach_names)
    }

    still_missing_p3 = [
        (cname, ref)
        for cname in sorted(ranking_coach_names)
        for ref in all_rankable
        if ref["display"] not in _actual_seen(cname)
    ]

    for cname, ref in still_missing_p3:
        coach = coach_by_name[cname]
        phase = coach_phase.get(cname, 0)
        placed = False

        # Only pursue refs that all OTHER coaches already see (so covering it
        # for this coach creates a new truly-rankable entry).
        other_coaches = ranking_coach_names - {cname}
        if not all(ref["display"] in _actual_seen(cn) for cn in other_coaches):
            continue   # other coaches also miss this ref — no gain

        current_seen = _actual_seen(cname)
        rankable_displays = {r["display"] for r in all_rankable}

        for day in appointable_days:
            if not coach_available(coach, day):   # coach is Out this day
                continue
            day_assignments = ref_assign_by_day[day]
            day_slots = sorted(set(a["game"]["slot"] for a in day_assignments))
            ref_game_ids = sorted({id(a["game"]) for a in day_assignments
                            if a["ref"]["display"] == ref["display"]})
            if not ref_game_ids:
                continue

            for gid in ref_game_ids:
                game = next(a["game"] for a in day_assignments
                            if id(a["game"]) == gid)
                slot_time = game["slot"]
                slot_idx  = day_slots.index(slot_time)

                _ap = _effective_pitches(coach, game)
                if _ap is not None and game.get("field") not in _ap:
                    continue
                if not _is_in_cycle_work(slot_idx, phase):
                    continue
                if not coach_available_at(coach, day, slot_time):
                    continue          # Out this slot
                # Must be a BUSY slot (free slots would have been caught by P1)
                if slot_time not in coach_slot_busy.get((cname, day), set()):
                    continue
                if (not coach_remote_at(coach, day, slot_time)
                        and onsite_game_count[gid] >= 2):
                    continue

                existing_idx = next(
                    (i for i, a in enumerate(all_coaching)
                     if a["coach"]["name"] == cname
                     and a["day"] == day
                     and a["game"]["slot"] == slot_time),
                    None,
                )
                if existing_idx is None:
                    continue

                old_gid = id(all_coaching[existing_idx]["game"])
                old_refs = {r["display"] for r in game_to_all_refs[old_gid]}
                new_refs = {r["display"] for r in game_to_all_refs[gid]}

                would_gain = (new_refs & rankable_displays) - current_seen
                if not would_gain:
                    continue

                at_risk = (old_refs & rankable_displays) - new_refs
                unrecoverable = set()
                for r_disp in at_risk:
                    # Skip refs already not truly rankable: losing them here
                    # does not reduce the truly-rankable count.
                    if r_disp not in truly_rankable_set:
                        continue
                    # Truly rankable ref — check if this coach covers it elsewhere
                    covered_in_other_obs = any(
                        a["coach"]["name"] == cname
                        and id(a["game"]) != old_gid
                        and any(rx["display"] == r_disp
                                for rx in game_to_all_refs[id(a["game"])])
                        for a in all_coaching
                    )
                    if not covered_in_other_obs:
                        # Would permanently lose a truly-rankable ref — reject
                        unrecoverable.add(r_disp)

                if unrecoverable:
                    continue

                if not coach_remote_at(coach, day, slot_time):
                    onsite_game_count[old_gid] -= 1
                del all_coaching[existing_idx]

                all_coaching.append({
                    "coach": coach, "game": game, "day": day,
                    "slot_idx": slot_idx, "ref_observed": ref["display"],
                })
                if not coach_remote_at(coach, day, slot_time):
                    onsite_game_count[gid] += 1
                current_seen = _actual_seen(cname)
                # Update truly_rankable_set after each swap so subsequent
                # iterations see the latest coverage state.
                truly_rankable_set = {
                    r["display"] for r in all_rankable
                    if all(r["display"] in _actual_seen(cn)
                           for cn in ranking_coach_names)
                }
                # coach_slot_busy is unchanged: coach remains in same slot,
                # just watching a different game.

                phase3_added += 1
                placed = True
                break

            if placed:
                break

    if phase3_added:
        print(f"  Phase 3 (truly-rankable swap): {phase3_added} adjustments")

    if total_added:
        print(f"  Gap-fill: adjusted {total_added} ranking coverage observations")

    # Sync cross_day_seen with what coaches actually observe in the final schedule
    for cname in ranking_coach_names:
        cross_day_seen[cname] = _actual_seen(cname)

    return all_coaching


def _ensure_dev_senior_pairing(coaches, day, all_coaching, coach_slot_busy, slot_order, slot_to_games, day_ref_assignments, game_coach_count):
    """
    Ensure developing coaches have a more-senior coach on the same game where required.
    This is a light pass — adds senior coaches to games where dev coaches are alone.
    """
    dev_coaches = [c for c in coaches if c.get("developing")]

    for day_coaching in [a for a in all_coaching if a["day"] == day]:
        coach = day_coaching["coach"]
        if not coach.get("developing"):
            continue

        game = day_coaching["game"]
        gid = id(game)
        slot_idx = day_coaching["slot_idx"]
        my_level = coach.get("level", 0)

        # "More senior" for developing-coach support = ANY higher-level coach, not
        # only the L5 group (director, 2026-07-10: developing coaches can be mentored by
        # any of the coaches — same level never pairs, so Indigo & Juless, both L2,
        # never mentor each other). Prefer the nearest-above level as the pair.
        senior_coaches = sorted(
            (c for c in coaches if c.get("level", 0) > my_level),
            key=lambda c: c.get("level", 0))

        # Check if there's already a more-senior coach on this game
        seniors_on_game = [
            a for a in all_coaching
            if id(a["game"]) == gid
            and a["coach"]["level"] > my_level
        ]
        if seniors_on_game:
            continue

        # Try to add a senior coach. New model: the developing-support requirement
        # is a % floor (min_senior_frac) over the coach's games, so we pair a senior
        # onto as many of their otherwise-senior-less games as feasible.
        if (coach.get("min_senior_frac", 0.0) or 0.0) <= 0:
            continue

        if game_coach_count[gid] >= COACH_PER_GAME_HARD_CEILING:
            continue  # crowd safety ceiling reached

        for senior in senior_coaches:
            sname = senior["name"]
            if not coach_available_at(senior, day, game["slot"]):   # senior Out this slot
                continue
            if sname in coach_slot_busy.get((day, slot_idx), set()):
                continue
            # Never let pairing push the mentor past a 4-in-a-row run (this pass
            # has no cadence of its own; once any higher-level coach became an
            # eligible mentor it could otherwise stack them into 12-slot runs).
            _s = {a["slot_idx"] for a in all_coaching
                  if a["coach"]["name"] == sname and a["day"] == day}
            _s.add(slot_idx)
            _ss = sorted(_s); _run = 1; _mx = 1
            for _i in range(1, len(_ss)):
                _run = _run + 1 if _ss[_i] == _ss[_i-1] + 1 else 1
                _mx = max(_mx, _run)
            if _mx > 4:
                continue
            _sap = _effective_pitches(senior, game)
            if _sap is not None and game.get("field") not in _sap:
                continue
            # Add senior
            all_coaching.append({
                "coach":         senior,
                "game":          game,
                "day":           day,
                "slot_idx":      slot_idx,
                "ref_observed":  day_coaching["ref_observed"],
            })
            coach_slot_busy[(day, slot_idx)].add(sname)
            game_coach_count[gid] += 1
            break
