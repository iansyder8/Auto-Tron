"""
daily_lock.py — end-of-day "actuals" locking for the running tournament.

During the tournament, at the end of each completed day the director records WHAT
ACTUALLY HAPPENED — the referee crews that actually took each game, plus any
deviations from the planned coaching observations. Once a day is locked its
assignments are FROZEN: subsequent pipeline runs never re-solve that day, but
its real workload/team-exposure/pairing/coaching history is carried forward so
the remaining days stay fair and consistent with what actually occurred.

Design
------
* Capture is done by Claude reading back the live per-day Google Sheet (the
  source of truth for what happened) and writing one JSON file per locked day
  into an ``actuals/`` directory next to the input workbook:

      actuals/
        manifest.json         # {"locked_days": [1,2,3], "notes": {...}}
        day_1.json
        day_2.json
        day_3.json

  ``day_N.json`` shape::

      {
        "day": 1,
        "captured_at": "2026-07-04 19:40:00",
        "source": "live-sheet",              # or "plan-baseline"
        "games": [
          {"slot": "08:30", "field": 1, "division": "W27",
           "game_total": 55, "refs": ["A. Smith (5)", "B. Jones (4)", ...],
           "coaches": [{"coach": "…", "ref_observed": "…", "purpose": "assess"}]}
        ]
      }

* This module only READS/WRITES those files and converts them into
  (a) fixed assignment dicts bound to the real referee + game objects, and
  (b) carry-forward history counters the solver seeds itself with.

Nothing here mutates the source workbook.
"""
import datetime
import json
import os


MANIFEST = "manifest.json"


# ─── paths ────────────────────────────────────────────────────────────────────

def actuals_dir_for(input_path):
    """Default actuals directory: an ``actuals/`` folder beside the input."""
    return os.path.join(os.path.dirname(os.path.abspath(input_path)), "actuals")


def _day_file(actuals_dir, day):
    return os.path.join(actuals_dir, f"day_{day}.json")


# ─── read ─────────────────────────────────────────────────────────────────────

def load_manifest(actuals_dir):
    path = os.path.join(actuals_dir, MANIFEST)
    if not os.path.exists(path):
        return {"locked_days": [], "notes": {}}
    try:
        with open(path) as fh:
            m = json.load(fh)
    except (OSError, ValueError):
        return {"locked_days": [], "notes": {}}
    m.setdefault("locked_days", [])
    m.setdefault("notes", {})
    return m


def load_locked_days(actuals_dir):
    """Return {day: day_record} for every locked day that has a file."""
    if not actuals_dir or not os.path.isdir(actuals_dir):
        return {}
    manifest = load_manifest(actuals_dir)
    out = {}
    for day in sorted(set(manifest.get("locked_days", []))):
        path = _day_file(actuals_dir, day)
        if not os.path.exists(path):
            print(f"  Warning: day {day} is marked locked but {path} is missing.")
            continue
        try:
            with open(path) as fh:
                out[day] = json.load(fh)
        except (OSError, ValueError) as e:
            print(f"  Warning: could not read {path} ({e})")
    return out


# ─── binding actuals to the loaded data objects ───────────────────────────────

def _norm_slot(v):
    """Normalise a slot value ('08:30', '08:30:00', datetime.time) to 'HH:MM'."""
    if v is None:
        return None
    if isinstance(v, datetime.time):
        return v.strftime("%H:%M")
    s = str(v).strip()
    # take HH:MM from HH:MM or HH:MM:SS
    parts = s.split(":")
    if len(parts) >= 2 and parts[0].isdigit():
        return f"{int(parts[0]):02d}:{int(parts[1]):02d}"
    return s


def _game_key(game):
    return (_norm_slot(game.get("slot")), game.get("field"))


def bind_locked_assignments(data, locked_days):
    """Convert locked day records into fixed assignment dicts that reference the
    SAME referee and game objects as ``data`` (so _team_keys / total_score /
    division all resolve identically to a solved assignment).

    Returns (assignments, unmatched) where assignments each carry
    ``"locked": True`` and a stable ``slot_idx`` derived from the day's slot
    order.
    """
    ref_by_name = {r["display"]: r for r in data["referees"]}
    # Canonical (badge-stripped, folded) fallback: the live sheet can hold a
    # STALE badge prefix for a ref whose grade changed mid-tournament (e.g.
    # "SA2* - FOXCOTE, Wade" written before the badge changed to "2* - FOXCOTE, Wade").
    # The person is the same — match on the name, not the badge.
    import fitness as _fit
    ref_by_canon = {_fit._fold(_fit._canon_of(r["display"])): r
                    for r in data["referees"]}
    assignments = []
    unmatched = {"refs": set(), "games": []}

    for day, rec in sorted(locked_days.items()):
        day_games = data["games"].get(day, [])
        game_by_key = {_game_key(g): g for g in day_games}
        # Stable slot_idx = position of the slot in the sorted unique slot list.
        slots = sorted({_norm_slot(g.get("slot")) for g in day_games
                        if g.get("slot") is not None})
        slot_idx_of = {s: i for i, s in enumerate(slots)}

        for grec in rec.get("games", []):
            key = (_norm_slot(grec.get("slot")), grec.get("field"))
            game = game_by_key.get(key)
            if game is None:
                unmatched["games"].append((day, key))
                continue
            si = slot_idx_of.get(_norm_slot(grec.get("slot")), 0)
            for name in grec.get("refs", []):
                ref = ref_by_name.get(name)
                if ref is None:
                    ref = ref_by_canon.get(_fit._fold(_fit._canon_of(name)))
                if ref is None:
                    unmatched["refs"].add(name)
                    continue
                assignments.append({
                    "ref": ref, "game": game, "day": day,
                    "slot_idx": si, "locked": True,
                })
    return assignments, unmatched


# ─── carry-forward history counters ───────────────────────────────────────────

def compute_history(locked_assignments):
    """Aggregate locked assignments into the counters the solver seeds a fresh
    state with, so every remaining-day decision accounts for what already
    happened. Slot-local counters (daily / last_slot / slot_busy) are NOT
    carried — completed days can't collide with future-day slots.

    Returns dict with:
        total      : {rid: games}
        team_exp   : {(rid, (div, side)): count}
        div_count  : {(rid, div): count}
        pair_base  : {(rid_a, rid_b) sorted: count}
    """
    from collections import defaultdict
    from referee_solver import _team_keys

    total = defaultdict(int)
    team_exp = defaultdict(int)
    div_count = defaultdict(int)
    pair_base = defaultdict(int)

    by_game = defaultdict(list)
    for a in locked_assignments:
        rid = a["ref"]["display"]
        game = a["game"]
        total[rid] += 1
        for tk in _team_keys(game):
            team_exp[(rid, tk)] += 1
        div = game.get("division")
        if div:
            div_count[(rid, div)] += 1
        by_game[id(game)].append(rid)

    for gid, rids in by_game.items():
        rids = sorted(rids)
        for i in range(len(rids)):
            for j in range(i + 1, len(rids)):
                pair_base[(rids[i], rids[j])] += 1

    return {
        "total": dict(total),
        "team_exp": dict(team_exp),
        "div_count": dict(div_count),
        "pair_base": dict(pair_base),
    }


# ─── write (capture) ──────────────────────────────────────────────────────────

def save_day(actuals_dir, day, games, source="live-sheet", note=None):
    """Write day_N.json and add the day to the manifest's locked_days.

    ``games`` is a list of dicts: {slot, field, division, game_total, refs[,
    coaches]}. Idempotent: re-saving a day overwrites its file and keeps a
    single manifest entry. Refuses nothing — locking is the director's explicit action.
    """
    os.makedirs(actuals_dir, exist_ok=True)
    rec = {
        "day": day,
        "captured_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
        "games": games,
    }
    with open(_day_file(actuals_dir, day), "w") as fh:
        json.dump(rec, fh, indent=2)

    manifest = load_manifest(actuals_dir)
    locked = sorted(set(manifest.get("locked_days", [])) | {day})
    manifest["locked_days"] = locked
    if note:
        manifest.setdefault("notes", {})[str(day)] = note
    with open(os.path.join(actuals_dir, MANIFEST), "w") as fh:
        json.dump(manifest, fh, indent=2)
    return _day_file(actuals_dir, day)


def baseline_from_appointment_map(appointment_map_path, day):
    """Build a day's 'games' list from a generated appointment-map JSON so a
    locked day can be bootstrapped as "exactly as planned" and then edited for
    deviations. Returns a list in save_day() shape (refs only)."""
    with open(appointment_map_path) as fh:
        amap = json.load(fh)
    entries = amap if isinstance(amap, list) else amap.get("appointments", amap.get("games", []))
    out = []
    for e in entries:
        if int(e.get("day", -1)) != int(day):
            continue
        refs = e.get("refs") or e.get("referees") or []
        refs = [r.get("display", r) if isinstance(r, dict) else r for r in refs]
        out.append({
            "slot": _norm_slot(e.get("slot")),
            "field": e.get("field"),
            "division": e.get("division"),
            "game_total": e.get("game_total"),
            "refs": refs,
        })
    return out
