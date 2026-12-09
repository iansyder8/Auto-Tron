"""
Condition Report (injuries / illness / day-of availability) — reads an export of
the EYTC26_Referee_Condition_Report workbook saved beside the input as
``condition_report.xlsx`` (refreshed each build, like fitness_source.csv) and
folds team-leader fitness-to-play updates into the solve.

Status -> scheduling effect:

  Not attending today        -> that day fully unavailable (hard)
  Unavailable - injury       -> that day fully unavailable (hard)
  Unavailable - illness      -> that day fully unavailable (hard)
  Restricted - reduce load   -> detail parsed:
                                  "first N (time) slots"   -> those slots blocked
                                  explicit HH:MM times     -> those slots blocked
                                  otherwise                -> daily cap 2 that day
  Managing - minor niggle    -> WARNING only (no scheduling effect)
  Needs physio / medical     -> WARNING only (no scheduling effect)
  Fit / blank                -> no effect ("blank means no update, not fit")

Every applied effect is printed by the build; names that don't match a referee
are surfaced loudly, never silently dropped. Name matching reuses the fitness
module's accent-folded token matcher (handles "HOLT, Rafael" vs "HOLT,
Raphael" etc.).
"""

import os
import re

import fitness as _fit

_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}

_UNAVAILABLE = {"not attending today", "unavailable - injury",
                "unavailable - illness", "unavailable"}
_RESTRICTED = "restricted - reduce load"
_WARN_ONLY = {"managing - minor niggle", "needs physio / medical",
              "needs physio/medical"}

RESTRICTED_DAILY_CAP = 2


def default_source_path(input_path):
    return os.path.join(os.path.dirname(os.path.abspath(input_path)),
                        "condition_report.xlsx")


def read_condition_report(path):
    """Return records [{name_raw, team, day, status, detail, notes}] from the
    Team N tabs (rows 7+; day columns C/D, E/F, G/H; panel notes col I)."""
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    records = []
    for ws in wb.worksheets:
        if not re.match(r"^Team \d+$", ws.title):
            continue
        rows = list(ws.iter_rows(min_row=7, values_only=True))
        for row in rows:
            if not row or len(row) < 2 or row[1] in (None, ""):
                continue
            # "YARDLEY, Orla   (team leader)" -> "YARDLEY, Orla"
            name = re.sub(r"\s*\(.*?\)\s*$", "", str(row[1])).strip()
            if not name:
                continue
            notes = str(row[8]).strip() if len(row) > 8 and row[8] not in (None, "") else ""
            for day, (sc, dc) in {1: (2, 3), 2: (4, 5), 3: (6, 7)}.items():
                status = str(row[sc]).strip() if len(row) > sc and row[sc] not in (None, "") else ""
                detail = str(row[dc]).strip() if len(row) > dc and row[dc] not in (None, "") else ""
                if status or detail:
                    records.append({"name_raw": name, "team": ws.title, "day": day,
                                    "status": status, "detail": detail, "notes": notes})
    return records


def _parse_restricted_slots(detail, day_slots):
    """Slots blocked by a Restricted detail, or None if not slot-specific.

    Understands "first N (time) slots" and explicit HH:MM times that match the
    day's slot times. day_slots is the day's ordered list of slot values."""
    d = (detail or "").lower()
    m = re.search(r"first\s+(\w+)\s+(?:time\s*)?slots?", d)
    if m:
        n = _NUM_WORDS.get(m.group(1)) or (int(m.group(1)) if m.group(1).isdigit() else None)
        if n:
            return list(day_slots[:n])
    times = re.findall(r"\b(\d{1,2}[:.]\d{2})\b", d)
    if times:
        hits = []
        for t in times:
            t = t.replace(".", ":")
            for sv in day_slots:
                if str(sv)[:5].lstrip("0") == t.lstrip("0") or str(sv)[:5] == t:
                    hits.append(sv)
        if hits:
            return hits
    return None


def apply_condition_report(referees, records, games):
    """Apply condition records to the referee list in place.

    games: the load_all games dict {day: [game, ...]} — used for slot times.
    Returns (applied, warnings, unmatched): three lists of printable strings."""
    day_slots = {}
    for day, day_games in games.items():
        seen = []
        for g in day_games:
            sv = g.get("slot")
            if sv is not None and sv not in seen:
                seen.append(sv)
        day_slots[day] = seen

    canon_of = {}
    ref_by_tokens = {}
    surname_tokens = {}
    for r in referees:
        canon = _fit._canon_of(r["display"])
        canon_of[_fit._fold(canon)] = r
        ref_by_tokens[canon] = _fit._tokens(canon)
        surname = canon.split(",")[0]
        surname_tokens[canon] = _fit._tokens(surname)
    canon_fold_to_actual = {_fit._fold(c): c for c in ref_by_tokens}

    def _leave_time(detail):
        """'needs to leave at 4pm' / 'leave at 16:00' / 'leaves after the first
        slot' style phrases -> ('time', HH:MM) or ('after_first', None) or None."""
        d = (detail or "").lower()
        if not re.search(r"\bleav\w*\b|\bcan'?t do the last\b|\bhas a train\b", d):
            return None
        if re.search(r"after the first slot|first slot only", d):
            return ("after_first", None)
        m = re.search(r"(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?", d)
        if m:
            hh = int(m.group(1)); mm = int(m.group(2) or 0)
            if m.group(3) == "pm" and hh < 12:
                hh += 12
            return ("time", f"{hh:02d}:{mm:02d}")
        if re.search(r"last slot", d):
            return ("last", None)
        return None

    def _avoid_first(detail):
        return bool(re.search(r"avoid (?:the )?(?:first|1st) slot|avoid slot (?:one|1)\b",
                              (detail or "").lower()))

    applied, warnings, unmatched = [], [], []
    for rec in records:
        status_l = rec["status"].lower()
        # Time-window phrases are honoured on ANY status — a "Fit" ref who
        # "needs to leave at 16:00" is still unavailable after 16:00 (the panel
        # writes these in the detail column regardless of status).
        _lv = _leave_time(rec["detail"])
        _af = _avoid_first(rec["detail"])
        if (_lv or _af) and rec["name_raw"]:
            canon0 = _fit._match(rec["name_raw"], ref_by_tokens, surname_tokens,
                                 canon_fold_to_actual)
            if canon0 is not None:
                ref0 = canon_of[_fit._fold(canon0)]
                dslots = day_slots.get(rec["day"], [])
                blocked = []
                if _lv:
                    kind, t = _lv
                    if kind == "time":
                        blocked = [sv for sv in dslots if str(sv)[:5] >= t]
                    elif kind == "after_first":
                        blocked = list(dslots[1:])
                    elif kind == "last":
                        blocked = list(dslots[-1:])
                if _af and dslots:
                    blocked = list(blocked) + [dslots[0]]
                if blocked:
                    ref0.setdefault("unavailable_slots", set()).update(
                        (rec["day"], sv) for sv in blocked)
                    applied.append(f"{ref0['display']} Day {rec['day']}: blocked slot(s) "
                                   f"{', '.join(str(s)[:5] for s in blocked)} "
                                   f"({rec['status'] or 'note'} — {rec['detail']})")
        if not status_l or status_l == "fit":
            continue
        canon = _fit._match(rec["name_raw"], ref_by_tokens, surname_tokens,
                            canon_fold_to_actual)
        if canon is None:
            unmatched.append(f"{rec['name_raw']} ({rec['team']}, Day {rec['day']}: "
                             f"{rec['status']})")
            continue
        ref = canon_of[_fit._fold(canon)]
        day = rec["day"]
        tag = f"{ref['display']} Day {day}"

        if status_l in _UNAVAILABLE:
            ref.setdefault("unavailable_days", set()).add(day)
            applied.append(f"{tag}: OUT ({rec['status']})"
                           + (f" — {rec['detail']}" if rec['detail'] else ""))
        elif status_l == _RESTRICTED:
            slots = _parse_restricted_slots(rec["detail"], day_slots.get(day, []))
            if slots:
                ref.setdefault("unavailable_slots", set()).update(
                    (day, sv) for sv in slots)
                applied.append(f"{tag}: blocked slot(s) "
                               f"{', '.join(str(s)[:5] for s in slots)} "
                               f"({rec['status']} — {rec['detail']})")
            else:
                ref.setdefault("daily_cap_map", {})[day] = RESTRICTED_DAILY_CAP
                applied.append(f"{tag}: daily cap {RESTRICTED_DAILY_CAP} "
                               f"({rec['status']}"
                               + (f" — {rec['detail']}" if rec['detail'] else "") + ")")
        elif status_l in _WARN_ONLY:
            warnings.append(f"{tag}: {rec['status']}"
                            + (f" — {rec['detail']}" if rec['detail'] else ""))
        else:
            warnings.append(f"{tag}: UNRECOGNISED status {rec['status']!r}"
                            + (f" — {rec['detail']}" if rec['detail'] else ""))
    return applied, warnings, unmatched
