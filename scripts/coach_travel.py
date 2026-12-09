"""
coach_travel.py — analyse zone travel in a finished coaching plan.

Finds every ON-SITE back-to-back (adjacent-slot) coach appointment pair and
classifies the pitch-to-pitch move green / amber / red (see zones.py). Used for
the "Coach Zone Travel" report and for build-time verification. Read-only.
"""
from collections import defaultdict

import zones as _zones
from coaching_solver import _is_onsite


def _coach_name(a):
    if a.get("coach_name"):
        return a["coach_name"]
    c = a.get("coach")
    return c["name"] if isinstance(c, dict) else None


def analyze(plan, data):
    """Return {'tiers': {green/amber/red: n}, 'pairs': [amber/red pair dicts]}.
    Pairs list only the amber/red moves (green is fine); each carries coach, day,
    from/to slot+field+zone, minutes_late and tier. Empty/green everywhere when
    zone data is off."""
    zcfg = data.get("zones") or (data.get("settings") or {}).get("zones")
    appts = plan.get("appointments", []) if isinstance(plan, dict) else []

    slots_by_day = defaultdict(set)
    for a in appts:
        if a.get("slot") is not None:
            slots_by_day[a["day"]].add(a["slot"])
    pos_of = {d: {t: i for i, t in enumerate(sorted(ts))}
              for d, ts in slots_by_day.items()}

    by_coach = defaultdict(list)
    for a in appts:
        cn = _coach_name(a)
        if cn is not None:
            by_coach[(cn, a["day"])].append(a)

    tiers = defaultdict(int)
    pairs = []
    for (cn, day), items in by_coach.items():
        items = sorted(items, key=lambda a: pos_of[day].get(a["slot"], 99))
        for i in range(len(items) - 1):
            a, b = items[i], items[i + 1]
            pa, pb = pos_of[day].get(a["slot"]), pos_of[day].get(b["slot"])
            if pa is None or pb is None or pb - pa != 1:
                continue                       # not a back-to-back (idle slot between)
            ca = a.get("coach") if isinstance(a.get("coach"), dict) else None
            if ca is None:
                continue
            if not (_is_onsite(ca, day, a["slot"]) and _is_onsite(ca, day, b["slot"])):
                continue                       # remote/off-site — no travel
            t = _zones.tier(zcfg, a.get("field"), b.get("field")) if zcfg else "green"
            tiers[t] += 1
            if t in ("amber", "red"):
                pairs.append({
                    "coach": cn, "day": day,
                    "from_slot": a["slot"], "to_slot": b["slot"],
                    "from_field": a.get("field"), "to_field": b.get("field"),
                    "from_zone": _zones.zone_of(zcfg, a.get("field")),
                    "to_zone": _zones.zone_of(zcfg, b.get("field")),
                    "minutes_late": _zones.minutes_late(zcfg, a.get("field"), b.get("field")),
                    "tier": t,
                })
    pairs.sort(key=lambda p: ({"red": 0, "amber": 1}[p["tier"]], p["day"], p["coach"],
                              str(p["from_slot"])))
    return {"tiers": dict(tiers), "pairs": pairs}
