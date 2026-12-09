"""
restrictions_checkpoint.py — a CHECKPOINT printed (and written to xlsx) on
every build: which referees are running under a restricted level of games or
game quality, what they actually got, and whether badge COHORTS are being
treated differently from each other.

Why: restrictions arrive from many places (No-Games-Above/Below caps in the
Referee tab, condition-report daily caps, whole-day unavailability, per-slot
blocks from Ref Unavailable Games or parsed free text, pins) and the solver
honours each one quietly. The director wants one place, every build, that lists those
referees side by side with their outcome — so a ref who is quietly getting
fewer or smaller games is seen, and so a whole cohort (2*, 2S, 5 …) drifting
away from the others is caught rather than discovered on the final day.

Output (stdout block "=== RESTRICTIONS & COHORT CHECKPOINT ===" + a
Restrictions_Cohort_Checkpoint_<EVENT>.xlsx beside the workbook):
  1. Restricted referees — one row each: restriction(s) in plain words, games
     per available day vs their cohort's median, avg game total vs cohort,
     breaches (a No-Above/Below cap exceeded, a daily cap exceeded).
  2. Cohort summary — per badge cohort: refs, avail-days, games, games/avail-
     day (mean/min/max), avg game total, big-game share, coached obs per ref;
     FLAG when a cohort's games/avail-day or avg-game-total deviates from the
     all-panel figure by more than the thresholds below.
  3. Within-cohort split: restricted vs unrestricted refs in the same cohort,
     so "are the restricted ones being squeezed" is answered directly.

Finals-team refs are exempt (their crews are fixed by design). Locked days are
counted (they are what actually happened). Thresholds are soft; nothing here
fails a build.
"""
import os
import re
import statistics
from collections import defaultdict

BIG_GAME = 70                      # "big game" threshold for share stats
COHORT_GPD_FLAG = 0.5              # games/avail-day deviation from panel mean that flags a cohort
COHORT_GT_FLAG = 8.0               # avg game-total deviation from panel mean that flags a cohort
RESTRICTED_GPD_FLAG = 0.75         # restricted ref below cohort median by this → flag


def _cohort(ref):
    """Badge cohort label: the prefix of the display ('2*', '2S', 'NZ4', '5')."""
    m = re.match(r"^\s*([^-]+?)\s*-", str(ref.get("display", "")))
    return m.group(1).strip() if m else (ref.get("badge_raw") or str(ref.get("badge_level")))


def _restrictions(ref, n_days):
    """Plain-words list of restrictions on this ref."""
    out = []
    if ref.get("no_above") not in (None, ""):
        out.append(f"no games above {ref['no_above']:g}")
    if ref.get("no_below") not in (None, ""):
        out.append(f"no games below {ref['no_below']:g}")
    ud = sorted(ref.get("unavailable_days") or [])
    if ud:
        out.append("out Day " + ", ".join(map(str, ud)))
    us = ref.get("unavailable_slots") or set()
    if us:
        by = defaultdict(list)
        for d, s in us:
            by[d].append(str(s)[:5])
        out.append("; ".join(f"D{d} blocked {len(v)} slot(s)" for d, v in sorted(by.items())))
    for d, cap in sorted((ref.get("daily_cap_map") or {}).items()):
        out.append(f"D{d} daily cap {cap}")
    return out


def run_checkpoint(data, assignments, coach_assignments=None, out_dir=None, event="EVENT"):
    refs = data["referees"]
    appointable_days = sorted({a["day"] for a in assignments})
    finals_ids = {a["ref"]["display"] for a in assignments if a.get("finals_team") is not None}

    games = defaultdict(list)          # rid -> [(day, total)]
    daily = defaultdict(int)
    for a in assignments:
        rid = a["ref"]["display"]
        if rid in finals_ids:
            continue
        g = a["game"]
        games[rid].append((a["day"], float(g.get("game_total") or 0)))
        daily[(rid, a["day"])] += 1
    # coached = number of coach observations whose game this ref was on
    game_refs = defaultdict(set)
    for a in assignments:
        game_refs[id(a["game"])].add(a["ref"]["display"])
    coached = defaultdict(int)
    for ca in coach_assignments or []:
        g = ca.get("game") if isinstance(ca, dict) else None
        if g is None:
            continue
        for rid in game_refs.get(id(g), ()):
            coached[rid] += 1

    rows = []
    for r in refs:
        rid = r["display"]
        if rid in finals_ids:
            continue
        avail = [d for d in appointable_days if d not in (r.get("unavailable_days") or set())]
        if not avail:
            continue
        gl = games.get(rid, [])
        n = len(gl)
        gpd = n / len(avail)
        avg_gt = statistics.mean([t for _, t in gl]) if gl else 0.0
        big = sum(1 for _, t in gl if t >= BIG_GAME)
        restr = _restrictions(r, len(appointable_days))
        breaches = []
        na, nb = r.get("no_above"), r.get("no_below")
        for d, t in gl:
            if na not in (None, "") and t > float(na):
                breaches.append(f"D{d} game {t:g} > cap {float(na):g}")
            if nb not in (None, "") and t < float(nb):
                breaches.append(f"D{d} game {t:g} < floor {float(nb):g}")
        for d, cap in (r.get("daily_cap_map") or {}).items():
            if daily.get((rid, d), 0) > cap:
                breaches.append(f"D{d} {daily[(rid, d)]} games > cap {cap}")
        rows.append({"rid": rid, "cohort": _cohort(r), "avail": len(avail), "games": n,
                     "gpd": gpd, "avg_gt": avg_gt, "big": big, "coached": coached.get(rid, 0),
                     "restrictions": restr, "breaches": breaches,
                     "upgrade": bool(r.get("upgrade_status"))})

    # cohort stats
    by_c = defaultdict(list)
    for x in rows:
        by_c[x["cohort"]].append(x)
    panel_gpd = statistics.mean([x["gpd"] for x in rows]) if rows else 0
    panel_gt = statistics.mean([x["avg_gt"] for x in rows if x["games"]]) if rows else 0
    cohort_rows = []
    for c in sorted(by_c, key=lambda k: (re.sub(r"\D", "", k) or "0", k)):
        xs = by_c[c]
        gpds = [x["gpd"] for x in xs]; gts = [x["avg_gt"] for x in xs if x["games"]]
        tot_g = sum(x["games"] for x in xs); big = sum(x["big"] for x in xs)
        flags = []
        mg = statistics.mean(gpds)
        if abs(mg - panel_gpd) > COHORT_GPD_FLAG:
            flags.append(f"games/day {mg:.2f} vs panel {panel_gpd:.2f}")
        mgt = statistics.mean(gts) if gts else 0
        if gts and abs(mgt - panel_gt) > COHORT_GT_FLAG:
            flags.append(f"avg game total {mgt:.1f} vs panel {panel_gt:.1f}")
        r_ = [x for x in xs if x["restrictions"]]; u_ = [x for x in xs if not x["restrictions"]]
        split = ""
        if r_ and u_:
            rg = statistics.mean(x["gpd"] for x in r_); ug = statistics.mean(x["gpd"] for x in u_)
            rt = statistics.mean(x["avg_gt"] for x in r_ if x["games"]) if any(x["games"] for x in r_) else 0
            ut = statistics.mean(x["avg_gt"] for x in u_ if x["games"]) if any(x["games"] for x in u_) else 0
            split = f"restricted {len(r_)}: {rg:.2f} g/d, {rt:.1f} avg GT | unrestricted {len(u_)}: {ug:.2f} g/d, {ut:.1f} avg GT"
            if ug - rg > RESTRICTED_GPD_FLAG:
                flags.append(f"restricted refs {ug - rg:.2f} g/d below unrestricted peers")
        cohort_rows.append({"cohort": c, "refs": len(xs), "games": tot_g,
                            "gpd_mean": mg, "gpd_min": min(gpds), "gpd_max": max(gpds),
                            "avg_gt": mgt, "big_share": (big / tot_g) if tot_g else 0,
                            "coached_per_ref": sum(x["coached"] for x in xs) / len(xs),
                            "split": split, "flags": flags})

    # restricted refs vs cohort median
    med = {c: statistics.median([x["gpd"] for x in xs]) for c, xs in by_c.items()}
    medgt = {c: statistics.median([x["avg_gt"] for x in xs if x["games"]] or [0]) for c, xs in by_c.items()}
    restricted = [x for x in rows if x["restrictions"]]
    for x in restricted:
        x["vs_cohort_gpd"] = x["gpd"] - med[x["cohort"]]
        x["vs_cohort_gt"] = x["avg_gt"] - medgt[x["cohort"]]
        x["flag"] = (med[x["cohort"]] - x["gpd"] > RESTRICTED_GPD_FLAG) or bool(x["breaches"])

    # ── print ──
    print("\n=== RESTRICTIONS & COHORT CHECKPOINT ===")
    print(f"(days counted: {appointable_days}; finals-team refs exempt: {len(finals_ids)}; "
          f"panel mean {panel_gpd:.2f} games/avail-day, avg game total {panel_gt:.1f})")
    print(f"-- Restricted referees: {len(restricted)} --")
    for x in sorted(restricted, key=lambda x: (not x["flag"], x["cohort"], x["rid"])):
        tag = "!! " if x["flag"] else "   "
        print(f"{tag}{x['rid']:<30} {x['games']}g/{x['avail']}d={x['gpd']:.2f} "
              f"(cohort med {med[x['cohort']]:.2f}) avgGT {x['avg_gt']:.1f} "
              f"(med {medgt[x['cohort']]:.1f}) | {'; '.join(x['restrictions'])}"
              + (f" | BREACH: {'; '.join(x['breaches'])}" if x["breaches"] else ""))
    print("-- Cohorts --")
    for c in cohort_rows:
        tag = "!! " if c["flags"] else "   "
        print(f"{tag}{c['cohort']:<5} refs {c['refs']:>2} games {c['games']:>3} "
              f"g/d {c['gpd_mean']:.2f} [{c['gpd_min']:.2f}-{c['gpd_max']:.2f}] "
              f"avgGT {c['avg_gt']:.1f} big {c['big_share']:.0%} coached/ref {c['coached_per_ref']:.1f}"
              + (f" | {c['split']}" if c["split"] else "")
              + (f" | FLAG: {'; '.join(c['flags'])}" if c["flags"] else ""))
    nflag = sum(1 for x in restricted if x["flag"]) + sum(1 for c in cohort_rows if c["flags"])
    print(f"Checkpoint flags: {nflag}\n")

    # ── xlsx ──
    if out_dir:
        try:
            import openpyxl
            wb = openpyxl.Workbook()
            ws = wb.active; ws.title = "Restricted Referees"
            ws.append(["Referee", "Cohort", "Upgrade cand.", "Avail days", "Games", "Games/avail day",
                       "Cohort median g/d", "Avg game total", "Cohort median GT", "Big games",
                       "Coached obs", "Restrictions", "Breaches", "Flag"])
            for x in sorted(restricted, key=lambda x: (not x["flag"], x["cohort"], x["rid"])):
                ws.append([x["rid"], x["cohort"], "Yes" if x["upgrade"] else "", x["avail"], x["games"],
                           round(x["gpd"], 2), round(med[x["cohort"]], 2), round(x["avg_gt"], 1),
                           round(medgt[x["cohort"]], 1), x["big"], x["coached"],
                           "; ".join(x["restrictions"]), "; ".join(x["breaches"]), "FLAG" if x["flag"] else ""])
            ws2 = wb.create_sheet("Cohort Summary")
            ws2.append(["Cohort", "Refs", "Games", "Games/avail day (mean)", "min", "max", "Avg game total",
                        "Big-game share", "Coached obs per ref", "Restricted vs unrestricted", "Flags"])
            for c in cohort_rows:
                ws2.append([c["cohort"], c["refs"], c["games"], round(c["gpd_mean"], 2), round(c["gpd_min"], 2),
                            round(c["gpd_max"], 2), round(c["avg_gt"], 1), round(c["big_share"], 3),
                            round(c["coached_per_ref"], 2), c["split"], "; ".join(c["flags"])])
            ws3 = wb.create_sheet("All Referees")
            ws3.append(["Referee", "Cohort", "Avail days", "Games", "Games/avail day", "Avg game total",
                        "Big games", "Coached obs", "Restrictions"])
            for x in sorted(rows, key=lambda x: (x["cohort"], x["rid"])):
                ws3.append([x["rid"], x["cohort"], x["avail"], x["games"], round(x["gpd"], 2),
                            round(x["avg_gt"], 1), x["big"], x["coached"], "; ".join(x["restrictions"])])
            for w in (ws, ws2, ws3):
                w.freeze_panes = "A2"
            path = os.path.join(out_dir, f"Restrictions_Cohort_Checkpoint_{event}.xlsx")
            wb.save(path)
            print(f"Checkpoint workbook: {path}")
        except Exception as e:
            print(f"  (checkpoint xlsx skipped: {e})")
    return {"restricted": restricted, "cohorts": cohort_rows, "flags": nflag}
