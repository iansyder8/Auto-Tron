"""
zones.py — pitch/zone travel model shared by coach allocation and the
water-carrier roster.

Zone data is OPTIONAL and future-proof. It is read (by load_data) from the input
workbook's 'Zones' tab if present, else from a 'zones.json' sidecar beside the
input or at the skill root — the same pattern as coach_overrides.json. If neither
exists, zone-awareness is DISABLED and both features fall back to their
zone-agnostic behaviour (every pitch treated as mutually reachable). So a future
tournament just fills in a Zones tab (pitch -> zone, and a zone-to-zone travel
matrix) and it works with no code change.

Normalised config shape (what the rest of the code consumes):
    {
      "zone_of_field": {1: "Zone 3", 2: "Zone 1", ...},   # pitch -> zone
      "travel":  {"Zone 1": {"Zone 1": 0, "Zone 2": 15, "Zone 3": 6}, ...},
                                                           # symmetric, minutes
      "gap": 5,             # minutes between consecutive games (travel budget)
      "green_late_max": 2,  # arrive <= this many min after kickoff => GREEN (on time)
      "amber_late_max": 12, # arrive <= this many min after kickoff => AMBER (sees most)
      "zones": ["Zone 1", "Zone 2", "Zone 3"],
    }
"""

DEFAULT_GAP = 5
DEFAULT_GREEN_LATE_MAX = 2
DEFAULT_AMBER_LATE_MAX = 12


def normalize_zone_config(raw):
    """Turn a raw zones dict (from the sheet tab or the json sidecar) into the
    normalised config above, or return None if it carries no usable pitch->zone
    map. Accepts either:
      raw["zone_of_field"] = {pitch: zone}   OR
      raw["zones"]         = {zone: [pitches]}
    and a travel matrix under raw["travel"] (may be upper-triangular; it is made
    symmetric). raw["within_zone"] (default 0) fills the diagonal; raw["gap"]
    (default 5) is the between-games budget.
    """
    if not raw:
        return None

    # ── pitch -> zone ──
    zone_of_field = {}
    if raw.get("zone_of_field"):
        for k, v in raw["zone_of_field"].items():
            try:
                zone_of_field[int(k)] = str(v).strip()
            except (TypeError, ValueError):
                continue
    elif raw.get("zones") and isinstance(raw["zones"], dict):
        for zone, pitches in raw["zones"].items():
            for p in (pitches or []):
                try:
                    zone_of_field[int(p)] = str(zone).strip()
                except (TypeError, ValueError):
                    continue
    if not zone_of_field:
        return None

    zones = sorted(set(zone_of_field.values()))

    # ── travel matrix (symmetric, minutes) ──
    within = raw.get("within_zone", 0) or 0
    travel = {a: {b: (0 if a == b else within) for b in zones} for a in zones}
    for a in zones:
        travel[a][a] = within if within else 0
    for a, row in (raw.get("travel") or {}).items():
        a = str(a).strip()
        if a not in travel:
            continue
        for b, mins in (row or {}).items():
            b = str(b).strip()
            if b not in travel[a]:
                continue
            try:
                m = float(mins)
            except (TypeError, ValueError):
                continue
            travel[a][b] = m
            travel[b][a] = m          # enforce symmetry

    return {
        "zone_of_field": zone_of_field,
        "zones": zones,
        "travel": travel,
        "gap": float(raw.get("gap", DEFAULT_GAP) or DEFAULT_GAP),
        "green_late_max": float(raw.get("green_late_max", DEFAULT_GREEN_LATE_MAX)
                                or DEFAULT_GREEN_LATE_MAX),
        "amber_late_max": float(raw.get("amber_late_max", DEFAULT_AMBER_LATE_MAX)
                                or DEFAULT_AMBER_LATE_MAX),
    }


def zone_of(cfg, field):
    """Zone name for a pitch, or None if unknown/unmapped."""
    if not cfg or field is None:
        return None
    try:
        return cfg["zone_of_field"].get(int(field))
    except (TypeError, ValueError):
        return None


def travel_minutes(cfg, field_a, field_b):
    """Zone-to-zone travel time (minutes) between two pitches. 0 for same zone or
    when either pitch is unmapped (unknown => treat as reachable, no penalty)."""
    if not cfg:
        return 0.0
    za, zb = zone_of(cfg, field_a), zone_of(cfg, field_b)
    if za is None or zb is None or za == zb:
        return 0.0
    return cfg["travel"].get(za, {}).get(zb, 0.0)


def minutes_late(cfg, field_a, field_b):
    """How many minutes late a person finishing a game on field_a arrives at a
    game starting on field_b, given only the between-games gap to travel:
        max(0, travel(a, b) - gap).
    0 when zones are unknown or the same (i.e. reachable in the gap)."""
    if not cfg:
        return 0.0
    return max(0.0, travel_minutes(cfg, field_a, field_b) - cfg["gap"])


def tier(cfg, field_a, field_b):
    """'green' | 'amber' | 'red' for a back-to-back pitch move.
      green — on time (<= green_late_max late): same zone or a short hop.
      amber — sees most of the game (<= amber_late_max late).
      red   — misses a big chunk (> amber_late_max late).
    'green' when zones are unknown (no penalty)."""
    if not cfg:
        return "green"
    late = minutes_late(cfg, field_a, field_b)
    if late <= cfg["green_late_max"]:
        return "green"
    if late <= cfg["amber_late_max"]:
        return "amber"
    return "red"


def is_green(cfg, field_a, field_b):
    """True if a carrier finishing on field_a is at field_b by kickoff (green).
    Always True when zone-awareness is off."""
    return tier(cfg, field_a, field_b) == "green"


# Soft penalty used to bias coach game selection. Ordered so red >> amber > green,
# scaled off minutes_late with an extra jump for red so a red back-to-back is
# strongly avoided but never a hard block (coverage can still override it).
_RED_JUMP = 100.0

def coach_penalty(cfg, field_a, field_b):
    """Non-negative soft penalty for putting a coach's back-to-back appointments
    on field_a then field_b. 0 = green (free)."""
    if not cfg:
        return 0.0
    t = tier(cfg, field_a, field_b)
    if t == "green":
        return 0.0
    late = minutes_late(cfg, field_a, field_b)
    return late + (_RED_JUMP if t == "red" else 0.0)
