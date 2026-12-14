"""
load_data.py — Defensive loader for the ETC tournament input workbook.

Entry point: load_all(path) -> dict
"""
import os
import openpyxl
from collections import OrderedDict


# ─── helpers ────────────────────────────────────────────────────────────────

def _cell_val(cell):
    v = cell.value
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        return v if v else None
    return v


def _bool_col(v):
    """True if cell is non-empty, 'Y', 'Yes', 1, True."""
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v).strip().upper() in ("Y", "YES", "TRUE", "1", "X")


def _parse_pitches(v):
    """Parse a restricted-pitches value like '1,2,12' into a list of ints."""
    if v is None:
        return None  # None means unrestricted
    s = str(v).strip()
    if not s:
        return None
    try:
        return [int(p.strip()) for p in s.split(",") if p.strip()]
    except ValueError:
        return None


def _parse_levels(v):
    """Parse a comma list of levels like '2,3,4' into a set of ints (e.g. the
    Upgrade Voting column = the upgrade TARGET levels a coach may vote on).

    Also accepts plain Yes/All (EYTC26 Coach-tab style) meaning "may vote on
    any upgrade target level"."""
    if v is not None and str(v).strip().lower() in ("yes", "y", "all", "true"):
        return set(range(1, 7))
    lst = _parse_pitches(v)
    return set(lst) if lst else set()


def _to_frac(v):
    """Parse a fractional/percentage value (e.g. Min With More Senior Coach =
    0.4 meaning 40% of the coach's games). Accepts 0.4 or '40%' style. Returns a
    float in 0..1, or 0.0 if blank/invalid."""
    if v is None:
        return 0.0
    s = str(v).strip().rstrip("%").strip()
    if not s:
        return 0.0
    try:
        f = float(s)
    except ValueError:
        return 0.0
    return f / 100.0 if f > 1.0 else f


def _parse_onsite_from(v):
    """Parse an 'Onsite From' cell into (day:int, datetime.time) or None.

    A remote coach's pitch restriction lifts from this point on (they are then
    physically on-site and can move to any pitch). Accepts strings like
    'Day 3 14:00', '3 14:00', '3, 2:00 PM', or an already-parsed datetime.
    None / blank means the coach is never released (restriction always applies).
    """
    import datetime as _dt
    import re as _re
    if v is None:
        return None
    # Already a datetime? Treat its date-agnostic pieces: we need a day number,
    # so a bare datetime is ambiguous — require the string form for the day.
    if isinstance(v, _dt.datetime):
        return None
    s = str(v).strip()
    if not s:
        return None
    # First integer = day number.
    day_m = _re.search(r'(\d+)', s)
    if not day_m:
        return None
    day = int(day_m.group(1))
    # Time: HH:MM (optional am/pm) after the day number.
    rest = s[day_m.end():]
    tm = _re.search(r'(\d{1,2}):(\d{2})\s*([APap][Mm])?', rest)
    if not tm:
        return None
    hh, mm = int(tm.group(1)), int(tm.group(2))
    ap = tm.group(3)
    if ap:
        ap = ap.lower()
        if ap == "pm" and hh != 12:
            hh += 12
        elif ap == "am" and hh == 12:
            hh = 0
    try:
        return (day, _dt.time(hh, mm))
    except ValueError:
        return None


def _parse_avail_value(v):
    """Parse a 'Day N Availability' cell into (status, time, edge).

    ``status`` is one of 'out' | 'remote' | 'onsite' | None.
    ``time`` is a ``datetime.time`` or None (a partial-day split point).
    ``edge`` is 'until' | 'from' | None and only meaningful when ``time`` is set:
      • 'until' — the status applies BEFORE the time; on-site from it.
      • 'from'  — on-site before the time; the status applies FROM it onward.

    So 'Out until 14:00' = out mornings, on-site from 2pm; 'Out from 14:00' =
    on-site until 2pm, then gone. 'Remote until 14:00' = the existing Avery pattern.
    A bare time with no until/from word is treated as whole-day (time ignored).
    Blank / unrecognised = (None, None, None) = the coach's default presence.

    Accepted (case-insensitive):
      out:    out, unavailable, unavail, absent, away, off, no, n, n/a, na, x
      remote: remote, video, online, virtual
      onsite: onsite, on-site, on site, in person, in-person, present, attending,
              live, yes, y
    Partial words: until / til / till / before / to  (=> 'until'),
                   from / after                      (=> 'from').
    """
    import re as _re, datetime as _dt
    if v is None:
        return (None, None, None)
    s = str(v).strip().lower()
    if not s:
        return (None, None, None)

    def _split(text):
        """Extract (time, edge) from a partial-day phrase, or (None, None)."""
        m = _re.search(r'\b(until|til|till|before|to|from|after)\b\s*'
                       r'(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?', text)
        if not m:
            return (None, None)
        word = m.group(1)
        hh = int(m.group(2)); mm = int(m.group(3) or 0)
        ap = (m.group(4) or "").replace(".", "")
        if ap == "pm" and hh != 12:
            hh += 12
        elif ap == "am" and hh == 12:
            hh = 0
        edge = "from" if word in ("from", "after") else "until"
        try:
            return (_dt.time(hh, mm), edge)
        except ValueError:
            return (None, None)

    first = s.split()[0].rstrip(".,;")
    if first in ("out", "unavailable", "unavail", "absent", "away", "off",
                 "no", "n", "n/a", "na", "x", "none"):
        t, edge = _split(s)
        return ("out", t, edge)
    if first in ("remote", "video", "online", "virtual"):
        t, edge = _split(s)
        return ("remote", t, edge)
    if s in ("onsite", "on-site", "on site", "in person", "in-person", "present",
             "attending", "live", "yes", "y"):
        return ("onsite", None, None)
    return (None, None, None)


def _find_header_row(ws, expected_col, search_rows=10):
    """Find the row index (0-based) where expected_col first appears as a header."""
    for i, row in enumerate(ws.iter_rows(max_row=search_rows, values_only=True)):
        row_strs = [str(c).strip() if c is not None else "" for c in row]
        if expected_col in row_strs:
            return i
    return None


def _header_map(row_vals):
    """Return {header_string: col_index} for a header row."""
    return {str(v).strip(): i for i, v in enumerate(row_vals) if v is not None}


# ─── referee tab ─────────────────────────────────────────────────────────────

def parse_referee_tab(ws):
    """
    Returns list of referee dicts.  Uses EXPLICIT columns only — never regex on
    the pre-formatted Referee display string.
    """
    header_row_idx = _find_header_row(ws, "Referee")
    if header_row_idx is None:
        raise ValueError("Cannot find 'Referee' column header in Referee tab")

    rows = list(ws.iter_rows(values_only=True))
    headers = _header_map(rows[header_row_idx])

    def col(row, name):
        idx = headers.get(name)
        if idx is None:
            return None
        v = row[idx] if idx < len(row) else None
        if v is None:
            return None
        if isinstance(v, str):
            v = v.strip()
            return v if v else None
        return v

    referees = []
    for row in rows[header_row_idx + 1:]:
        if all(v is None for v in row):
            continue
        name = col(row, "Referee")
        if not name:
            continue

        # No Games Above / Below — blank means no limit
        def _limit(v):
            if v is None:
                return None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        referees.append({
            "display":         str(name),
            "total_score":     col(row, "Total Score"),
            # sheet's (possibly stale, IMPORTRANGE-cached) fitness bonus — kept so
            # apply_fitness can subtract it before adding the freshly-computed one.
            "fitness_bonus_sheet": _limit(col(row, "Fitness Bonus")),
            "badge_level":     _to_int(col(row, "Badge Level")),
            "badge_raw":       col(row, "Badge Level"),   # keep raw for non-EU codes
            "upgrade_status":  _bool_col(col(row, "Upgrade Status")),
            "senior_or_open":  str(col(row, "Senior (S)") or col(row, "Senior or Open")
                                   or col(row, "Senior") or "").strip(),
            "random_number":   col(row, "Random Number"),
            "rankable":        _bool_col(col(row, "Rankable")),
            # Per-day rankable list (decreasing): optional "Rank Day 1".."Rank Day 5"
            # columns (Yes/blank). A ref is rankable on day d iff that cell is truthy.
            # If NONE of the columns exist, fall back to the single Rankable flag
            # applying to every appointable day (set later once we know held days).
            "rank_days":       {d for d in range(1, 6)
                                if _bool_col(col(row, f"Rank Day {d}")
                                             or col(row, f"Rankable Day {d}"))},
            "_has_rankday_cols": any(headers.get(f"Rank Day {d}") is not None
                                     or headers.get(f"Rankable Day {d}") is not None
                                     for d in range(1, 6)),
            "enhanced":        _bool_col(col(row, "Enhanced Coaching")),
            "gold_medal_team": col(row, "Referee Gold Medal Team"),
            "no_above":        _limit(col(row, "No Games Above")),
            "no_below":        _limit(col(row, "No Games Below")),
            # Availability (mapped from Tournament_information): a day is only
            # BLOCKED when the cell explicitly says "No". Blank / "Yes" = available.
            "unavailable_days": {d for d in range(1, 6)
                                 if str(col(row, f"Day {d}") or "").strip().lower()
                                 in ("no", "n", "false", "0")},
        })

    # Fallback: if the tab has no per-day "Rank Day N" columns, a rankable ref is
    # rankable on EVERY day (coverage logic later intersects with appointable
    # non-finals days). Keeps behaviour identical to the old single-Rankable model.
    for r in referees:
        if not r.pop("_has_rankday_cols", False):
            r["rank_days"] = set(range(1, 6)) if r.get("rankable") else set()
        else:
            # per-day columns present: rankable overall = rankable on any day
            r["rankable"] = bool(r["rank_days"])

    return referees


def apply_rank_pool_reduction(data, pool_by_day=None):
    """Interim (2026-07-10): the Rank Day columns in the sheet only mark Days 1-2,
    so the ranking pool never shrinks. Until Rank Day 3/4 are filled in, DERIVE a
    shrinking per-day pool from Total Score — the highest-scored referees stay in
    contention longest.

    pool_by_day maps day -> how many top-scored refs remain rankable that day
    (default: Day 3 -> 30, Day 4 -> 25; Day 2 keeps all). A day already specified
    in the sheet (any ref rankable that day) is left untouched.
    """
    pool_by_day = pool_by_day or {3: 30, 4: 25}
    rankable = [r for r in data["referees"] if r.get("rankable")]
    by_score = sorted(rankable, key=lambda r: (r.get("total_score") or 0), reverse=True)
    for day, keep in sorted(pool_by_day.items()):
        if any(day in r.get("rank_days", ()) for r in rankable):
            continue                      # sheet already specifies this day
        keep_ids = {id(r) for r in by_score[:keep]}
        for r in rankable:
            if id(r) in keep_ids:
                r.setdefault("rank_days", set()).add(day)
    return data


def _to_int(v):
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _to_time(v):
    """Normalise a slot value to datetime.time.

    Excel stores clock times as a fraction of a day. Cells formatted as 'time'
    load as datetime.time, but unformatted ones (common in freshly-added rows)
    load as a bare float like 0.75 (= 18:00). Convert those so every slot is a
    time and slots sort consistently.
    """
    import datetime
    if v is None:
        return None
    if isinstance(v, datetime.datetime):
        return v.time()
    if isinstance(v, datetime.time):
        return v
    if isinstance(v, (int, float)):
        total_min = round((float(v) % 1.0) * 24 * 60)
        h, m = divmod(total_min, 60)
        return datetime.time(h % 24, m)
    return v


def _apply_coach_overrides(coaches):
    """Apply operational coach overrides from an optional sidecar JSON.

    The Coach tab is IMPORTRANGE-driven and the local workbook is regenerated on
    each Drive export, so operational tweaks that don't belong in the source
    (e.g. a remote coach going on-site partway through) live in
    ``coach_overrides.json`` at the skill root:

        { "Avery": { "onsite_from": "Day 3 14:00" } }

    A real "Onsite From" column in the sheet takes precedence — overrides only
    fill a field that the sheet left unset.
    """
    import os
    import json
    path = os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "coach_overrides.json"))
    if not os.path.exists(path):
        return
    try:
        with open(path) as fh:
            overrides = json.load(fh)
    except (OSError, ValueError) as e:
        print(f"  Warning: could not read coach_overrides.json ({e})")
        return
    by_name = {c["name"]: c for c in coaches}
    for name, ov in (overrides or {}).items():
        coach = by_name.get(name)
        if not coach:
            continue
        if "onsite_from" in ov and coach.get("onsite_from") is None:
            coach["onsite_from"] = _parse_onsite_from(ov["onsite_from"])
            print(f"  Override: {name} onsite_from = {coach['onsite_from']}")
        # focus_3 = a tertiary priority (the sheet only has Focus 1 & 2). A real
        # "Focus 3" column, if present, takes precedence over the override.
        if "focus_3" in ov and not coach.get("focus_3"):
            coach["focus_3"] = str(ov["focus_3"]).strip()
            print(f"  Override: {name} focus_3 = {coach['focus_3']!r}")
        # mentor_first_from_day (director, 2026-07-20): from this day onward the coach's
        # COVERAGE-REDUNDANT ranking observations are converted to on-site mentoring
        # of developing coaches (halfgame_planner pass 3b+). Used to have Blake (and
        # Casey) mentor more instead of doubling up on the same ranking games. An
        # operational tweak that doesn't belong in the IMPORTRANGE-driven sheet.
        if "mentor_first_from_day" in ov and not coach.get("mentor_first_from_day"):
            try:
                coach["mentor_first_from_day"] = int(ov["mentor_first_from_day"])
                print(f"  Override: {name} mentor_first_from_day = "
                      f"{coach['mentor_first_from_day']}")
            except (TypeError, ValueError):
                print(f"  Warning: {name} mentor_first_from_day not an int "
                      f"({ov['mentor_first_from_day']!r}) — ignored")


# ─── coach tab ───────────────────────────────────────────────────────────────

def parse_coach_tab(ws):
    """Returns list of coach dicts."""
    import re as _re
    header_row_idx = _find_header_row(ws, "Coach")
    if header_row_idx is None:
        raise ValueError("Cannot find 'Coach' column header in Coach tab")

    rows = list(ws.iter_rows(values_only=True))
    headers = _header_map(rows[header_row_idx])

    def col(row, name):
        idx = headers.get(name)
        if idx is None:
            return None
        v = row[idx] if idx < len(row) else None
        return v if v is not None else None

    # Normalised header lookup for the per-coach, per-day focus columns
    # ("Day 1 Focus 1", "Day 1 Focus 2", … "Day 5 Focus 2"). Punctuation/space
    # insensitive so "Day1Focus1", "D1 Focus 1" etc. also match.
    norm_hdr = {_re.sub(r"[^a-z0-9]", "", str(h).lower()): i
                for h, i in headers.items()}

    def _day_specs(row):
        """Per-day focus cells as RAW labels: {day -> [label, ...]}. Labels are
        the same grammar as the old Focus columns ('4,5', '3* Upgrade', 'Ranking',
        'Coach Coaches', 'Ranking Lead')."""
        df = {}
        for d in range(1, 6):
            labs = []
            for k in (1, 2):
                idx = (norm_hdr.get(f"day{d}focus{k}")
                       or norm_hdr.get(f"d{d}focus{k}"))
                if idx is not None and idx < len(row) and row[idx] is not None:
                    lab = str(row[idx]).strip()
                    if lab:
                        labs.append(lab)
            if labs:
                df[d] = labs
        return df

    def _day_avail(row):
        """Per-day availability from the optional 'Day N Availability' columns.

        Returns six containers keyed by day:
          unavailable_days   set   — Out all day
          unavailable_before dict  — 'Out until T': out for slots before T
          unavailable_after  dict  — 'Out from T':  out for slots at/after T
          remote_days        set   — Remote (video) all day
          day_onsite_from    dict  — 'Remote until T': remote before T, on-site from T
          remote_from        dict  — 'Remote from T':  on-site before T, remote from T
        Header spelling is flexible: 'Day 1 Availability', 'Day1 Avail',
        'D1 Availability' all match. Blank cells / no columns = default present.
        """
        una, ub, ua = set(), {}, {}
        rem, onsite_from, rfrom = set(), {}, {}
        for d in range(1, 6):
            idx = (norm_hdr.get(f"day{d}availability")
                   or norm_hdr.get(f"day{d}avail")
                   or norm_hdr.get(f"day{d}available")
                   or norm_hdr.get(f"day{d}attendance")
                   or norm_hdr.get(f"d{d}availability")
                   or norm_hdr.get(f"d{d}avail"))
            if idx is None or idx >= len(row):
                continue
            status, t, edge = _parse_avail_value(row[idx])
            if status == "out":
                if t is None:
                    una.add(d)
                elif edge == "until":
                    ub[d] = t
                elif edge == "from":
                    ua[d] = t
                else:
                    una.add(d)
            elif status == "remote":
                if t is None:
                    rem.add(d)
                elif edge == "until":
                    onsite_from[d] = t
                elif edge == "from":
                    rfrom[d] = t
                else:
                    rem.add(d)
        return una, ub, ua, rem, onsite_from, rfrom

    coaches = []
    for row in rows[header_row_idx + 1:]:
        if all(v is None for v in row):
            continue
        name = col(row, "Coach")
        if not name:
            continue
        def _str(v):
            return str(v).strip() if v is not None else ""

        _dsr = _day_specs(row)
        _una, _ub, _ua, _rem, _osf, _rfrom = _day_avail(row)
        coaches.append({
            "name":               str(name).strip(),
            # Per-day availability (optional 'Day N Availability' columns).
            # Out (hard: never scheduled) may be whole-day or time-bounded:
            #   unavailable_days   = days Out all day
            #   unavailable_before = {day -> time}: Out for slots before the time
            #   unavailable_after  = {day -> time}: Out for slots at/after the time
            # Remote = video observer (uncapped, pitch-limited, no run cap):
            #   remote_days     = days remote all day
            #   day_onsite_from = {day -> time} for 'Remote until HH:MM'
            #   remote_from     = {day -> time} for 'Remote from HH:MM'
            "unavailable_days":   _una,
            "unavailable_before": _ub,
            "unavailable_after":  _ua,
            "remote_days":        _rem,
            "day_onsite_from":    _osf,
            "remote_from":        _rfrom,
            "level":              _to_int(col(row, "Level")),
            "initials":           str(col(row, "Initials") or "").strip(),
            "panel_chair":        _bool_col(col(row, "Panel Chair")),
            "developing":         _bool_col(col(row, "Developing")),
            # Kept for back-compat; now derived from the fraction (rounded) but the
            # new model uses min_senior_frac (a % of the coach's games) instead.
            "min_with_senior":    _to_int(col(row, "Min With More Senior Coach")) or 0,
            # NEW model: Min With More Senior Coach = the fraction (0..1) of this
            # developing coach's games that must be observed alongside a senior.
            "min_senior_frac":    _to_frac(col(row, "Min With More Senior Coach")),
            "ranking":            _bool_col(col(row, "Ranking")),
            "remote":             _bool_col(col(row, "Remote")),
            "restricted_pitches": _parse_pitches(col(row, "Restricted Pitches")),
            # NEW: Upgrade Voting = set of upgrade TARGET levels this coach may vote
            # on. A candidate upgrading to level T is votable by coaches whose set
            # contains T (e.g. a 4* candidate -> L5 needs coaches with 5).
            "upgrade_voting":     _parse_levels(col(row, "Upgrade Voting")),
            "onsite_from":        _parse_onsite_from(col(row, "Onsite From")),
            "focus_1":            _str(col(row, "Focus 1")),
            "focus_2":            _str(col(row, "Focus 2")),
            "focus_3":            _str(col(row, "Focus 3")),
            # Per-coach, per-day focus (Coach tab 'Day N - Focus 1/2' columns):
            # {day -> [raw label, ...]}. Drives that day's cohort/role focus.
            # Blank day = general coverage (still works, no special priority).
            "day_specs":          _dsr,
            # "Ranking Lead" role: half-game ranking to maximise refs seen, with
            # flexible break timing but the same total daily time off as others.
            "ranking_lead":       any("ranking lead" in l.lower()
                                      for labs in _dsr.values() for l in labs),
            # The days a Ranking Lead actually ranks = the days marked "Ranking
            # Lead" (e.g. Days 1-2). A Ranking Lead does NOT rank on other days.
            "lead_days":          {d for d, labs in _dsr.items()
                                   if any("ranking lead" in l.lower() for l in labs)},
        })

    return coaches


# ─── ref logic tab: non-EU badge → equivalent level ──────────────────────────

def parse_ref_logic_tab(ws):
    """Read the Ref Logic points table. Returns (code_points, level_points):
    {non-EU badge code (e.g. 'AU2'): points} and {EU level int: points}."""
    code_points, level_points = {}, {}
    for row in ws.iter_rows(values_only=True):
        if not row or row[0] is None or len(row) < 2 or row[1] is None:
            continue
        try:
            pts = float(row[1])
        except (TypeError, ValueError):
            continue
        try:
            level_points[int(row[0])] = pts       # numeric EU level
        except (TypeError, ValueError):
            code_points[str(row[0]).strip().upper()] = pts   # AU/US/FIT code


    return code_points, level_points


def _convert_foreign_badges(referees, code_points, level_points):
    """Give every referee whose Badge Level isn't an EU number an equivalent EU
    level, by matching their badge's points to the nearest EU level's points
    (from the Ref Logic tab). Reports the conversions."""
    if not level_points:
        return
    def nearest(pts):
        return min(level_points, key=lambda L: abs(level_points[L] - pts))
    converted = []
    for r in referees:
        if r.get("badge_level") is not None:
            continue
        raw = str(r.get("badge_raw") or "").strip().upper()
        pts = code_points.get(raw)
        if pts is not None:
            lv = nearest(pts)
            r["badge_level"] = lv
            converted.append((r["display"], raw, pts, lv))
    if converted:
        print("Converted non-EU badges to an equivalent level (via Ref Logic points):")
        for disp, raw, pts, lv in converted:
            print(f"    {disp}: {raw} ({pts:.0f} pts) → Level {lv}")


# ─── coaching rules tab (optional) ───────────────────────────────────────────

def parse_coaching_rules_tab(ws):
    """Parse the optional 'Coaching Rules' tab. One row per cohort, listing the
    coaches assigned to it by name/initials and/or a coach-Level selector:

        | Cohort | Coaches                    | Coach Level | Target |
        | Ranking|                            |             |  30    |
        | L4*    |                            |     5       |        |   (all L5 coaches)
        | L3*    | Blake, Emery, 126, MS     |             |        |
        | L2*    | Indigo, Juless, Kit, Noel… |             |        |

    Returns a list of {cohort, coaches:[tokens], level:int|None, target:int|None}.
    """
    rows = list(ws.iter_rows(values_only=True))
    hdr_idx = None
    for i, r in enumerate(rows[:12]):
        cells = [str(c).strip().lower() if c is not None else "" for c in r]
        if any(c in ("cohort", "group", "rule", "cohort/group") for c in cells):
            hdr_idx = i
            break
    if hdr_idx is None:
        return []
    headers = {str(v).strip().lower(): j
               for j, v in enumerate(rows[hdr_idx]) if v is not None}

    def col(row, *names):
        for n in names:
            j = headers.get(n)
            if j is not None and j < len(row) and row[j] is not None:
                return row[j]
        return None

    rules = []
    for row in rows[hdr_idx + 1:]:
        if all(v is None for v in row):
            continue
        cohort = col(row, "cohort", "group", "rule")
        if not cohort:
            continue
        coaches_raw = col(row, "coaches", "coach")
        level_raw = col(row, "coach level", "level", "min level")
        target_raw = col(row, "target", "count", "number")
        coaches = ([t.strip() for t in str(coaches_raw).replace(";", ",").split(",")
                    if t.strip()] if coaches_raw else [])
        try:
            level = (int(str(level_raw).strip().lstrip(">= ").strip())
                     if level_raw not in (None, "") else None)
        except ValueError:
            level = None
        try:
            target = int(float(str(target_raw))) if target_raw not in (None, "") else None
        except ValueError:
            target = None
        rules.append({"cohort": str(cohort).strip(), "coaches": coaches,
                      "level": level, "target": target})
    return rules


def _cohort_to_label(cohort):
    """Normalise a cohort name to a focus label: 'ranking' or 'N* Upgrade'."""
    import re as _re
    s = str(cohort).strip().lower()
    if "rank" in s:
        return "ranking"
    m = _re.search(r"(\d+)", s)
    return f"{int(m.group(1))}* Upgrade" if m else None


def apply_coaching_rules(coaches, rules):
    """Assign cohorts to coaches from the rules: resolve each cohort's coaches by
    name/initials plus any Level>=N selector, then record the assignment on the
    coach (Ranking → the ranking flag; upgrade cohorts → ``rule_cohorts``). The
    scheduler and the coverage report read these, so nothing is hard-coded."""
    by_name = {c["name"].strip().lower(): c for c in coaches}
    by_init = {}
    for c in coaches:
        ini = str(c.get("initials") or "").strip().lower()
        if ini:
            by_init.setdefault(ini, c)
    for c in coaches:
        c.setdefault("rule_cohorts", [])
    unmatched = set()
    for rule in rules:
        label = _cohort_to_label(rule["cohort"])
        if label is None:
            print(f"  ! Coaching rule: unrecognised cohort {rule['cohort']!r} — skipped.")
            continue
        targets = []
        for tok in rule["coaches"]:
            c = by_name.get(tok.lower()) or by_init.get(tok.lower())
            if c:
                targets.append(c)
            else:
                unmatched.add(tok)
        if rule["level"] is not None:
            targets += [c for c in coaches
                        if c.get("level") is not None and c["level"] >= rule["level"]]
        for c in targets:
            if label == "ranking":
                c["ranking"] = True
            elif label not in c["rule_cohorts"]:
                c["rule_cohorts"].append(label)
    if unmatched:
        print(f"  ! Coaching rules: unmatched coach name/initials {sorted(unmatched)} "
              f"— check the Coaches column against the Coach tab.")


# ─── conflicts of interest tab (optional) ────────────────────────────────────

# The Divisions tab uses M30/M50 but the game tabs still label those M35/M55.
# Canonicalise both sides so a conflict written as M30/M50 matches an M35/M55 game
# (and keeps matching if the game tabs are ever renamed to M30/M50).
_DIV_CANON = {"M35": "M30", "M55": "M50"}

def _canon_div(d):
    if d is None:
        return None
    d = str(d).strip().upper()
    return _DIV_CANON.get(d, d)


def _parse_conflict_codes(text):
    """Parse a 'Conflicted Team(s)' cell like 'W27/BEL, ALL CHL' into a list of
    (division_or_None, nation) tuples. 'ALL NAT' -> (None, NAT) = whole nation;
    'DIV/NAT' -> (canon_div, NAT). Parenthetical notes and '—' (no match) skipped."""
    import re as _re
    out = []
    if not text:
        return out
    s = _re.sub(r"\(.*?\)", "", str(text))          # drop "(...)" notes
    for tok in _re.split(r"[,;]", s):
        tok = tok.strip()
        if not tok or tok.startswith("—") or tok == "-":
            continue
        up = tok.upper()
        if up.startswith("ALL "):
            nat = up[4:].strip()
            if nat:
                out.append((None, nat))
        elif "/" in tok:
            dv, nat = tok.split("/", 1)
            nat = nat.strip().upper()
            if nat:
                out.append((_canon_div(dv.strip()), nat))
    return out


def parse_conflicts_tab(ws):
    """Parse the optional 'Conflicts of Interest' tab. Columns (matched by header
    keyword): Referee | … | Conflicted Team(s) | Hard/Soft. Returns a list of
    {referee, teams:[(div_or_None, nation)], rule:'hard'|'soft'}."""
    rows = list(ws.iter_rows(values_only=True))
    hdr = None
    for i, r in enumerate(rows[:6]):
        if any(str(c).strip().lower() == "referee" for c in r if c is not None):
            hdr = i
            break
    if hdr is None:
        return []
    H = {str(v).strip().lower(): j for j, v in enumerate(rows[hdr]) if v is not None}

    def find(*names):
        for n in names:
            for k, j in H.items():
                if n in k:
                    return j
        return None

    j_ref = find("referee")
    j_team = find("team")
    j_rule = find("hard", "soft", "rule")
    out = []
    for r in rows[hdr + 1:]:
        if not r or j_ref is None or j_ref >= len(r):
            continue
        name = r[j_ref]
        if not name:
            continue
        teams = _parse_conflict_codes(
            r[j_team] if (j_team is not None and j_team < len(r)) else "")
        rr = (str(r[j_rule]).strip().lower()
              if (j_rule is not None and j_rule < len(r) and r[j_rule]) else "hard")
        rule = "soft" if "soft" in rr else "hard"
        if teams:
            out.append({"referee": str(name).strip(), "teams": teams, "rule": rule})
    return out


# Day-focus labels → canonical coaching purpose tokens.
_FOCUS_PURPOSE_ALIASES = {
    "ranking": "ranking", "rank": "ranking", "rankings": "ranking",
    "upgrade": "assessing", "upgrades": "assessing", "upgrade assessment": "assessing",
    "assess": "assessing", "assessing": "assessing", "assessment": "assessing",
    "development": "coaching", "developing": "coaching", "develop": "coaching",
    "coaching": "coaching",
    "mentoring": "mentoring", "mentor": "mentoring", "coach coaching": "mentoring",
    "coach development": "mentoring", "working with other coaches": "mentoring",
}


def _canon_focus_purpose(s):
    """Normalise a free-text focus label to a canonical purpose token, or None."""
    k = str(s or "").strip().lower()
    if not k:
        return None
    if k in _FOCUS_PURPOSE_ALIASES:
        return _FOCUS_PURPOSE_ALIASES[k]
    for alias, canon in _FOCUS_PURPOSE_ALIASES.items():
        if alias in k:
            return canon
    return None


def parse_day_focus_tab(ws):
    """Parse the optional 'Coach Day Focus' tab.

    Columns (matched by header keyword): Day | Focus 1 | Focus 2 (any number of
    Focus columns is accepted). Each Focus cell is a coaching purpose the coaches
    should PRIORITISE that day (soft). Returns {day:int -> [purpose_token,...]}
    preserving column order (Focus 1 first).
    """
    rows = list(ws.iter_rows(values_only=True))
    hdr = None
    for i, r in enumerate(rows[:6]):
        if any("day" == str(c).strip().lower() for c in r if c is not None):
            hdr = i
            break
    if hdr is None:
        return {}
    header = [str(v).strip().lower() if v is not None else "" for v in rows[hdr]]
    j_day = next((j for j, h in enumerate(header) if h == "day"), None)
    focus_cols = [j for j, h in enumerate(header) if "focus" in h]
    if j_day is None or not focus_cols:
        return {}
    out = {}
    for r in rows[hdr + 1:]:
        if not r or j_day >= len(r) or r[j_day] is None:
            continue
        try:
            day = int(float(str(r[j_day]).strip()))
        except (TypeError, ValueError):
            continue
        if not (1 <= day <= 5):
            continue
        purposes = []
        for j in focus_cols:
            if j < len(r):
                p = _canon_focus_purpose(r[j])
                if p and p not in purposes:
                    purposes.append(p)
        if purposes:
            out[day] = purposes
    return out


def _norm_slot_time(v):
    """Normalise a slot cell to datetime.time.

    Accepts what parse_games_tab produces (datetime.time via _to_time), plus
    free-typed strings like '10:00', '10:00 AM', '9', that a user is likely to
    enter on the unavailability tab. Returns None if unparseable.
    """
    import datetime
    import re as _re
    if v is None:
        return None
    if isinstance(v, datetime.datetime):
        return v.time()
    if isinstance(v, datetime.time):
        return v
    if isinstance(v, (int, float)):
        return _to_time(v)
    s = str(v).strip().lower()
    if not s:
        return None
    m = _re.match(r'^(\d{1,2}):(\d{2})\s*([ap]m)?$', s)
    if m:
        h, mn = int(m.group(1)), int(m.group(2))
        if m.group(3) == 'pm' and h < 12:
            h += 12
        if m.group(3) == 'am' and h == 12:
            h = 0
        return datetime.time(h % 24, mn)
    m = _re.match(r'^(\d{1,2})\s*([ap]m)?$', s)
    if m:
        h = int(m.group(1))
        if m.group(2) == 'pm' and h < 12:
            h += 12
        if m.group(2) == 'am' and h == 12:
            h = 0
        return datetime.time(h % 24, 0)
    return None


def _split_slot_cell(v):
    """Split a Time cell into individual slot tokens. A single cell may list
    several slots (e.g. '08:30,9:25,10:20') — split on comma/semicolon/slash/
    newline. Real time/number cells are returned as a single token."""
    import datetime
    import re as _re
    if v is None:
        return []
    if isinstance(v, (datetime.time, datetime.datetime, int, float)):
        return [v]
    return [p for p in _re.split(r'[,;/\n]+', str(v)) if p.strip()]


def parse_ref_unavailable_slots_tab(ws):
    """Parse the optional 'Ref Unavailable Games' tab.

    Columns (matched by header keyword): Referee | Day | Time (or 'Slot').
    Each row marks a referee as unavailable for EVERY game in the given day's
    time slot(s) (all pitches). The Time cell may hold one slot or a
    comma/semicolon list of slots. Returns a list of
    {referee:str, day:int, slot:time} — one item per slot.
    """
    rows = list(ws.iter_rows(values_only=True))
    hdr = None
    for i, r in enumerate(rows[:6]):
        if any(str(c).strip().lower() == "referee" for c in r if c is not None):
            hdr = i
            break
    if hdr is None:
        return []
    H = {str(v).strip().lower(): j for j, v in enumerate(rows[hdr]) if v is not None}

    def find(*names):
        for n in names:
            for k, j in H.items():
                if n in k:
                    return j
        return None

    j_ref = find("referee")
    j_day = find("day")
    j_slot = find("time", "slot")
    if j_ref is None or j_day is None or j_slot is None:
        return []
    out = []
    for r in rows[hdr + 1:]:
        if not r or j_ref >= len(r) or not r[j_ref]:
            continue
        try:
            day = int(float(str(r[j_day]).strip())) if j_day < len(r) and r[j_day] is not None else None
        except (TypeError, ValueError):
            day = None
        if day is None or not (1 <= day <= 5):
            continue
        raw_slot = r[j_slot] if j_slot < len(r) else None
        for tok in _split_slot_cell(raw_slot):
            slot = _norm_slot_time(tok)
            if slot is None:
                continue
            out.append({"referee": str(r[j_ref]).strip(), "day": day, "slot": slot})
    return out


def _fold_name(s):
    """Normalise a referee name for tolerant matching: drop any 'badge - ' prefix,
    fold accents (Renée -> renee), lowercase, collapse whitespace."""
    import unicodedata, re as _re
    s = _re.sub(r'^[^-]*-\s*', '', str(s))          # strip "3S* - " style prefix
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return _re.sub(r'\s+', ' ', s.strip().lower())


def _make_ref_resolver(referees):
    """Return match(query) -> (ref | None, note | None).

    Tolerant of accents and minor spelling slips so a stray typo in the
    Unavailable-Games / Conflicts tabs still APPLIES (and warns) instead of being
    silently dropped — e.g. 'DUPRÉ, Renee' still resolves to 'DUPRÉ, Renée'.
    Order: exact folded name -> same surname with a close first name -> high-cutoff
    whole-name fuzzy. A non-exact hit returns a human note for the caller to warn.
    A wrong person who merely shares a surname is rejected (first names must be
    similar), so it never mis-assigns."""
    import difflib
    folded, by_surname = {}, {}
    for r in referees:
        f = _fold_name(r["display"])
        folded.setdefault(f, r)
        by_surname.setdefault(f.split(",")[0].strip(), []).append(r)
    keys = list(folded.keys())

    def _first(f):
        p = f.split(",", 1)
        return p[1].strip() if len(p) > 1 else ""

    def match(query):
        q = _fold_name(query)
        if q in folded:
            return folded[q], None
        sur = q.split(",")[0].strip()
        qf = _first(q)
        cands = by_surname.get(sur, [])
        if cands:
            if not qf and len(cands) == 1:
                r = cands[0]
                return r, f"{query!r} -> {r['display']!r} (surname only)"
            best_r, best_ratio = None, 0.0
            for c in cands:
                cf = _first(_fold_name(c["display"]))
                ratio = difflib.SequenceMatcher(None, qf, cf).ratio()
                if ratio > best_ratio:
                    best_r, best_ratio = c, ratio
            if best_r is not None and best_ratio >= 0.6:
                return best_r, f"{query!r} -> {best_r['display']!r} (spelling differs)"
        best = difflib.get_close_matches(q, keys, n=1, cutoff=0.9)
        if best:
            r = folded[best[0]]
            return r, f"{query!r} -> {r['display']!r} (fuzzy)"
        return None, None

    return match


def _attach_unavailable_slots(referees, entries):
    """Attach parsed per-slot unavailability to referees. Matching is accent/typo
    tolerant (see _make_ref_resolver): a near-miss name is still applied and warned,
    never silently dropped. Each ref gains an 'unavailable_slots' set of
    (day:int, slot:time) keys."""
    match = _make_ref_resolver(referees)
    for r in referees:
        r.setdefault("unavailable_slots", set())
    unmatched, notes = [], []
    for e in entries:
        ref, note = match(e["referee"])
        if not ref:
            unmatched.append(e["referee"])
            continue
        if note:
            notes.append(note)
        ref["unavailable_slots"].add((e["day"], e["slot"]))
    if entries:
        n = sum(1 for r in referees if r.get("unavailable_slots"))
        print(f"Loaded per-slot unavailability: {len(entries)} row(s) on {n} ref(s).")
        for note in sorted(set(notes)):
            print(f"  ~ Unavailable-games name auto-matched: {note} "
                  f"— fix the tab spelling to silence.")
        if unmatched:
            print(f"  ! Unavailable-games rows unmatched to a referee: {sorted(set(unmatched))}")


def _attach_conflicts(referees, conflicts):
    """Attach parsed conflicts to referees. Same accent/typo-tolerant matching as
    the unavailability tab."""
    match = _make_ref_resolver(referees)
    for r in referees:
        r["conflicts_hard"] = set()
        r["conflicts_soft"] = set()
    unmatched, notes = [], []
    for c in conflicts:
        ref, note = match(c["referee"])
        if not ref:
            unmatched.append(c["referee"])
            continue
        if note:
            notes.append(note)
        key = "conflicts_hard" if c["rule"] == "hard" else "conflicts_soft"
        for t in c["teams"]:
            ref[key].add(t)
    if conflicts:
        nh = sum(1 for r in referees if r["conflicts_hard"])
        ns = sum(1 for r in referees if r["conflicts_soft"])
        print(f"Loaded conflicts of interest: {len(conflicts)} rule(s) "
              f"(hard on {nh} refs, soft on {ns} refs).")
        for note in sorted(set(notes)):
            print(f"  ~ Conflict name auto-matched: {note} "
                  f"— fix the tab spelling to silence.")
        if unmatched:
            print(f"  ! Conflicts unmatched to a referee: {unmatched}")


# ─── scheduler settings tab ──────────────────────────────────────────────────

def parse_settings_tab(ws):
    """
    Returns dict with scheduler settings.
    Falls back to defaults if a setting is missing.
    """
    defaults = {
        "max_variation": 2,
        "low_game_threshold": 49,
        "low_game_badge_groups": ["3*", "4*"],
        "lock_days": [],
        "experience_spread": True,
        "spread_protect_observed": False,
        # Coach half-game allocation (two half-game observations on two pitches
        # in one slot). OFF by default since 2026-12-14: a coach is allocated to
        # a FULL game. Set "Coach half games" = Yes in Scheduler Settings (or
        # pass --half-games on to build_all.py) to opt in.
        "half_games": False,
    }
    settings = dict(defaults)

    # Settings tab is key–value layout; scan for known keys
    for row in ws.iter_rows(values_only=True):
        if not row or row[0] is None:
            continue
        key = str(row[0]).strip().lower().replace(" ", "_").replace("-", "_")
        val = row[1] if len(row) > 1 else None
        if val is None:
            continue

        if "max_variation" in key or "max_tournament" in key:
            try:
                settings["max_variation"] = int(val)
            except (TypeError, ValueError):
                pass
        elif "low_game_threshold" in key:
            try:
                settings["low_game_threshold"] = float(val)
            except (TypeError, ValueError):
                pass
        elif "low_game_badge" in key:
            raw = str(val).strip()
            settings["low_game_badge_groups"] = [
                g.strip() for g in raw.split(",") if g.strip()
            ]
        elif "experience_spread" in key or ("spread" in key and "experi" in key):
            settings["experience_spread"] = str(val).strip().lower() not in (
                "no", "n", "false", "0", "off")
        elif "protect_observed" in key or ("protect" in key and "observ" in key):
            settings["spread_protect_observed"] = str(val).strip().lower() in (
                "yes", "y", "true", "1", "on")
        elif "half" in key and "game" in key:
            # "Coach half games" — Yes opts in to half-game coach allocation.
            settings["half_games"] = str(val).strip().lower() in (
                "yes", "y", "true", "1", "on")
        elif "lock" in key and "day" in key:
            # "Lock completed days" — a comma list of day numbers the director marks as
            # finished (frozen). Accepts "1,2,3", "Day 1, Day 2", "1 2 3", etc.
            import re as _re
            days = [int(m) for m in _re.findall(r"\d+", str(val))]
            settings["lock_days"] = sorted({d for d in days if 1 <= d <= 5})

    return settings


# ─── games tab ───────────────────────────────────────────────────────────────

GAMES_HEADER_ROW_INDEX = 3  # 0-based; rows 0-2 are preamble

def parse_games_tab(ws, day_number):
    """
    Returns list of game dicts for one day.
    Header row is at row index 3 (0-based).
    Skips empty padding rows.
    """
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) <= GAMES_HEADER_ROW_INDEX:
        return []

    header_row = rows[GAMES_HEADER_ROW_INDEX]
    headers = _header_map(header_row)

    def col(row, *names):
        for name in names:
            idx = headers.get(name)
            if idx is not None and idx < len(row) and row[idx] is not None:
                v = row[idx]
                if isinstance(v, str):
                    v = v.strip()
                    return v if v else None
                return v
        return None

    games = []
    for row in rows[GAMES_HEADER_ROW_INDEX + 1:]:
        if all(v is None for v in row):
            continue
        game_total = col(row, "Game Total", "GameTotal")
        slot = col(row, "Slot")
        field = col(row, "Field")
        if game_total is None and slot is None and field is None:
            continue  # empty padding row

        division = col(row, "Division")
        game_type = col(row, "Game type", "Game Type", "GameType")
        team1 = col(row, "Team 1", "Team1")
        team2 = col(row, "Team 2", "Team2")
        gold_order = col(row, "Gold Medal Order", "GoldMedalOrder")

        try:
            gt = float(game_total) if game_total is not None else None
        except (TypeError, ValueError):
            gt = None

        try:
            field_num = int(float(str(field))) if field is not None else None
        except (TypeError, ValueError):
            field_num = None

        # Skip padding rows: formula cells evaluate to 0 with no slot/field
        if (not slot) and (field_num is None):
            continue
        if gt is not None and gt == 0 and not slot:
            continue

        games.append({
            "day":           day_number,
            "slot":          _to_time(slot),
            "field":         field_num,
            "division":      division,
            "game_type":     game_type,
            "team1":         team1,
            "team2":         team2,
            "game_total":    gt,
            "gold_medal_order": gold_order,
        })

    return games


def apply_fitness(referees, source_path):
    """
    Substitute the FRESH Cooper-Run fitness bonus for the sheet's (possibly stale,
    IMPORTRANGE-cached) one inside each ref's total_score:
        total_score := total_score - sheet_fitness_bonus + fresh_fitness_bonus

    Reads the live results file (``fitness_source.csv`` beside the input, refreshed
    each build) so the build never depends on the sheet cache. No-op if the file is
    missing. Returns the info dict from fitness.compute_fitness_bonuses (or None).
    """
    import fitness as _fit
    if not source_path or not os.path.exists(source_path):
        print(f"  (no fitness source at {source_path} — using sheet fitness as-is)")
        return None
    displays = [r["display"] for r in referees]
    bonuses, info = _fit.compute_fitness_bonuses(displays, source_path)
    for r in referees:
        fresh = bonuses.get(r["display"])
        r["fitness_km"] = None
        r["fitness_bonus"] = fresh
        old = r.get("fitness_bonus_sheet") or 0.0
        base = r.get("total_score")
        if base is None:
            continue
        try:
            r["total_score"] = float(base) - float(old) + float(fresh or 0.0)
        except (TypeError, ValueError):
            pass
    print(f"Fitness (live Cooper Run): matched {info['matched']} refs "
          f"(min={info['min_km']}km max={info['max_km']}km → bonus 1–6).")
    if info["unmatched"]:
        print(f"  ! Fitness submitters not matched to a referee: {info['unmatched']} "
              f"— check spelling / add an alias in fitness.NAME_ALIASES.")
    return info


# ─── zones tab (optional) ────────────────────────────────────────────────────

def parse_zones_tab(ws):
    """Parse the optional 'Zones' tab into a raw zones dict (fed to
    zones.normalize_zone_config). Layout is forgiving — three labelled blocks in
    any order on the tab:

      1. A Pitch -> Zone map: a header row containing 'Pitch' and 'Zone', then one
         row per pitch (Pitch number, Zone name).
      2. A Zone-to-zone travel matrix: a header row listing the zone names across
         the top (col A blank or 'Zone'), then one row per zone with the minutes
         to each column zone. Made symmetric downstream.
      3. Key/value settings rows (col A label, col B value): 'Gap between games',
         'Within zone', 'Green late max', 'Amber late max'.

    Returns a raw dict {zone_of_field, travel, gap, within_zone, ...} or None.
    """
    rows = list(ws.iter_rows(values_only=True))
    zone_of_field, travel, extra = {}, {}, {}

    # 1) Pitch -> Zone
    jp = jz = None
    pitch_hdr = None
    for i, r in enumerate(rows):
        cells = [str(c).strip().lower() if c is not None else "" for c in r]
        if "pitch" in cells and "zone" in cells:
            pitch_hdr = i
            jp = cells.index("pitch")
            jz = cells.index("zone")
            break
    if pitch_hdr is not None:
        for r in rows[pitch_hdr + 1:]:
            if not r or all(c is None for c in r):
                break
            if jp >= len(r) or r[jp] is None:
                continue
            try:
                p = int(float(str(r[jp]).strip()))
            except (TypeError, ValueError):
                continue
            z = r[jz] if jz < len(r) else None
            if z is None:
                continue
            zone_of_field[p] = str(z).strip()

    zones_set = set(zone_of_field.values())

    # 2) Travel matrix — a header row where >=2 cells (after col A) are zone names.
    if zones_set:
        for i, r in enumerate(rows):
            cells = [str(c).strip() if c is not None else "" for c in r]
            col_zones = {j: cells[j] for j in range(1, len(cells))
                         if cells[j] in zones_set}
            if len(col_zones) >= 2:
                for r2 in rows[i + 1:]:
                    if not r2 or all(c is None for c in r2):
                        break
                    za = str(r2[0]).strip() if r2[0] is not None else ""
                    if za not in zones_set:
                        continue
                    travel.setdefault(za, {})
                    for j, zb in col_zones.items():
                        if j < len(r2) and r2[j] is not None:
                            try:
                                travel[za][zb] = float(r2[j])
                            except (TypeError, ValueError):
                                pass
                break

    # 3) Key/value settings
    for r in rows:
        if not r or r[0] is None or len(r) < 2 or r[1] is None:
            continue
        key = str(r[0]).strip().lower()
        val = r[1]
        try:
            if "gap" in key:
                extra["gap"] = float(val)
            elif "within" in key:
                extra["within_zone"] = float(val)
            elif "green" in key:
                extra["green_late_max"] = float(val)
            elif "amber" in key:
                extra["amber_late_max"] = float(val)
        except (TypeError, ValueError):
            pass

    if not zone_of_field:
        return None
    return {"zone_of_field": zone_of_field, "travel": travel, **extra}


def _load_zones_sidecar(input_path):
    """Fallback zone config from a 'zones.json' sidecar (beside the input, then the
    skill root), mirroring coach_overrides.json. Used only when the input has no
    'Zones' tab — so the sheet always wins for future events."""
    import json
    cands = []
    if input_path:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(input_path)),
                                  "zones.json"))
    cands.append(os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "zones.json")))
    for p in cands:
        if os.path.exists(p):
            try:
                with open(p) as fh:
                    return json.load(fh)
            except (OSError, ValueError) as e:
                print(f"  Warning: could not read {p} ({e})")
    return None


# ─── main entry point ─────────────────────────────────────────────────────────

def load_all(path, fitness_source=None, condition_source=None):
    """
    Load the full input workbook.

    Returns:
        {
            "referees":  [...],
            "coaches":   [...],
            "settings":  {...},
            "games":     {1: [...], 2: [...], 3: [...], 4: [...], 5: [...]},
            "held_days": [5],
        }
    """
    wb = openpyxl.load_workbook(path, data_only=True)
    sheet_names = [s.lower() for s in wb.sheetnames]

    def get_ws(candidates):
        for name in candidates:
            for sn in wb.sheetnames:
                if sn.lower() == name.lower():
                    return wb[sn]
        return None

    # Referee tab
    ref_ws = get_ws(["Referee", "Referees"])
    if ref_ws is None:
        raise ValueError("No Referee tab found in workbook")
    referees = parse_referee_tab(ref_ws)

    # Coach tab
    coach_ws = get_ws(["Coach", "Coaches"])
    if coach_ws is None:
        raise ValueError("No Coach tab found in workbook")
    coaches = parse_coach_tab(coach_ws)
    _apply_coach_overrides(coaches)

    # Optional 'Coaching Rules' tab: cohort → coaches (by name/initials and/or a
    # coach-Level selector). Drives cohort assignment from the sheet, no hard-coding.
    rules_ws = get_ws(["Coaching Rules", "Coach Rules", "Coaching Rules Tab"])
    if rules_ws is not None:
        rules = parse_coaching_rules_tab(rules_ws)
        if rules:
            apply_coaching_rules(coaches, rules)
            print(f"Applied {len(rules)} coaching rule(s) from the 'Coaching Rules' tab.")

    # Optional 'Conflicts of Interest' tab: referee → team(s) they must not (hard)
    # or should preferably not (soft) referee.
    conflicts_ws = get_ws(["Conflicts of Interest", "Conflicts", "Referee Conflicts"])
    conflicts = parse_conflicts_tab(conflicts_ws) if conflicts_ws is not None else []
    _attach_conflicts(referees, conflicts)

    # Optional 'Ref Unavailable Games' tab: referee out for specific time slots
    # (all pitches in that slot on that day), as opposed to a whole day.
    unavail_ws = get_ws(["Ref Unavailable Games", "Unavailable Games",
                         "Ref Unavailable Slots", "Referee Unavailable Games"])
    unavail_slots = parse_ref_unavailable_slots_tab(unavail_ws) if unavail_ws is not None else []
    _attach_unavailable_slots(referees, unavail_slots)

    # Ref Logic tab: convert non-EU badge codes (AU/US/FIT) to an equivalent EU
    # level so badge-based scheduling logic works for international referees.
    reflogic_ws = get_ws(["Ref Logic", "Referee Logic", "RefLogic"])
    if reflogic_ws is not None:
        code_points, level_points = parse_ref_logic_tab(reflogic_ws)
        _convert_foreign_badges(referees, code_points, level_points)

    # Live fitness: fold the freshest Cooper-Run bonus into total_score, so the
    # build never relies on the sheet's IMPORTRANGE cache being refreshed.
    import fitness as _fit
    fsrc = fitness_source or _fit.default_source_path(path)
    apply_fitness(referees, fsrc)

    # Settings tab
    settings_ws = get_ws(["Scheduler Settings", "Settings"])
    if settings_ws is None:
        settings = {"max_variation": 2, "low_game_threshold": 49, "low_game_badge_groups": ["3*", "4*"]}
    else:
        settings = parse_settings_tab(settings_ws)

    # Optional 'Coach Day Focus' tab: per-day coaching purpose priorities (soft).
    dayfocus_ws = get_ws(["Coach Day Focus", "Day Focus", "Coaching Day Focus",
                          "Coach Focus"])
    day_focus = parse_day_focus_tab(dayfocus_ws) if dayfocus_ws is not None else {}
    settings["day_focus"] = day_focus
    if day_focus:
        _lbl = {d: ", ".join(v) for d, v in sorted(day_focus.items())}
        print(f"Coach day-focus (soft priority): {_lbl}")

    # Optional 'Zones' tab (pitch -> zone + zone-to-zone travel matrix) driving
    # coach-travel awareness and the water-carrier roster. Falls back to a
    # zones.json sidecar (beside the input or at the skill root); absent entirely
    # => zone-awareness OFF and both features use their zone-agnostic behaviour.
    import zones as _zones
    zraw = None
    zones_ws = get_ws(["Zones", "Zone Travel", "Pitch Zones", "Zone Map"])
    if zones_ws is not None:
        zraw = parse_zones_tab(zones_ws)
    if not zraw:
        zraw = _load_zones_sidecar(path)
    zcfg = _zones.normalize_zone_config(zraw) if zraw else None
    settings["zones"] = zcfg
    if zcfg:
        _nz = len(set(zcfg["zone_of_field"].values()))
        _src = "Zones tab" if zones_ws is not None else "zones.json sidecar"
        print(f"Zones ({_src}): {len(zcfg['zone_of_field'])} pitches across "
              f"{_nz} zone(s), gap {zcfg['gap']:.0f} min "
              f"(coach travel + water carriers ON).")
    else:
        print("Zones: none — coach travel + water carriers use zone-agnostic fallback.")

    # Games tabs (Days 1–5)
    games = {}
    for day in range(1, 6):
        games_ws = get_ws([f"Games Day {day}", f"Day {day}", f"Games {day}"])
        if games_ws is None:
            print(f"  Warning: no tab found for Day {day}")
            games[day] = []
        else:
            games[day] = parse_games_tab(games_ws, day)

    # Determine held days
    held_days = []
    for day, day_games in games.items():
        if _day_is_held(day_games):
            held_days.append(day)

    # Condition Report (injuries / illness / day-of availability): fold the
    # team leaders' latest fitness-to-play statuses into the solve.
    import condition as _cond
    csrc = condition_source or _cond.default_source_path(path)
    if os.path.exists(csrc):
        _crecs = _cond.read_condition_report(csrc)
        _capp, _cwarn, _cunm = _cond.apply_condition_report(referees, _crecs, games)
        print(f"Condition report: {len(_crecs)} update(s) — "
              f"{len(_capp)} scheduling effect(s), {len(_cwarn)} warning(s).")
        for _ln in _capp:
            print("  [condition] " + _ln)
        for _ln in _cwarn:
            print("  [condition-warn] " + _ln)
        if _cunm:
            print(f"  ! Condition rows unmatched to a referee: {_cunm}")
    else:
        print(f"(no condition report at {csrc} — statuses not applied)")

    print(f"Loaded: {len(referees)} referees, {len(coaches)} coaches")
    for day in range(1, 6):
        status = "HELD" if day in held_days else "appointable"
        print(f"  Day {day}: {len(games[day])} games ({status})")
    print(f"Settings: {settings}")

    return {
        "referees":  referees,
        "coaches":   coaches,
        "settings":  settings,
        "games":     games,
        "held_days": held_days,
        "zones":     settings.get("zones"),
    }


def _day_is_held(day_games):
    """
    True if this day has Gold Medal games with blank/unresolved teams.
    Triggers on game_type == 'Gold Medal' with blank teams (gold_medal_order
    column is not required — it may be blank even for genuine Gold Medal games).
    """
    for g in day_games:
        gtype = str(g.get("game_type") or "").strip()
        is_gold = (gtype == "Gold Medal") or bool(g.get("gold_medal_order"))
        if is_gold and (not g.get("team1") or not g.get("team2")):
            return True
    return False


if __name__ == "__main__":
    import sys
    data = load_all(sys.argv[1])
    print("Done.")
