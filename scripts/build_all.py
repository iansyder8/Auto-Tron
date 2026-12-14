"""
build_all.py — production entry point for the COMBINED referee + coaching build.

Pipeline:
    load → referees (staffing-aware) → coaching-aware refinement → full coaching
    plan (half-game ranking, assess/coach purposes, remote=assess+rank, Coach
    Coaches mentoring, on-site release, enhanced-coaching) → validate → export
    referee+coaching workbook, appointment map + Apps Script.

Usage:
    python3 scripts/build_all.py --input INPUT.xlsx --output OUTPUT.xlsx
"""
import argparse
import datetime
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from load_data import load_all
from integrate import build
from validation import validate
from export import export_workbook
from live_write import generate_live_write
from daily_lock import (actuals_dir_for, load_locked_days,
                        bind_locked_assignments, compute_history)
from finals import has_finals_teams, finals_teams, gold_days


def apply_tournament_state(data, actuals_dir, finals_mode="auto",
                           lock_days_override=None):
    """Attach end-of-day locked actuals and finals-day handling to ``data``.

    * Completed days recorded under ``actuals_dir`` are FROZEN and their history
      carried forward (see daily_lock.py).
    * If finals teams are nominated (Referee Gold Medal Team) and ``finals_mode``
      allows it, the gold-medal day(s) are solved with the finals allocation
      (see finals.py). ``finals_mode`` is "auto" (on iff teams nominated), "on",
      or "off".
    * ``lock_days_override`` (list of ints), when given, REPLACES the sheet's
      "Lock completed days" setting for this run — used to lock a day the sheet
      hasn't been updated for yet (e.g. Day 5 after manual finals changes). Set
      the Scheduler-Settings cell too to make it permanent across input pulls.
    """
    # ── locked / completed days ──
    # WHICH days are locked can be chosen in two ways (the sheet wins):
    #   • the "Lock completed days" setting in the Scheduler Settings tab
    #     (a comma list of day numbers, e.g. 1,2,3) — the authoritative control;
    #   • otherwise, whatever capture_actuals.py recorded in the manifest.
    # A day is only actually frozen if its captured actuals exist.
    from daily_lock import load_manifest
    captured = load_locked_days(actuals_dir) if actuals_dir else {}
    if lock_days_override is not None:
        sheet_days = list(lock_days_override)
        print(f"  (lock-days override: {sorted(set(sheet_days))} — replaces the "
              f"sheet setting for this run)")
    else:
        sheet_days = list(data.get("settings", {}).get("lock_days", []) or [])
    # The "Lock completed days" setting in the sheet is AUTHORITATIVE. If it is empty
    # (the director cleared it), nothing is locked — even if the actuals/ folder still holds
    # captures from an earlier run. (No silent fall-back to the manifest.)
    selected = sorted(set(sheet_days))
    print(f"Lock control (Scheduler Settings): days {selected or 'none'}")

    locked = {d: rec for d, rec in captured.items() if d in selected}
    missing = [d for d in selected if d not in captured]
    if missing:
        print(f"  ! Days marked locked but with NO captured actuals: {missing} — "
              f"capture them from the live sheet first (capture_actuals.py); "
              f"they will NOT be frozen this run.")

    if locked:
        locked_assignments, unmatched = bind_locked_assignments(data, locked)
        data["locked_assignments"] = locked_assignments
        data["locked_days"] = sorted(locked.keys())
        data["history"] = compute_history(locked_assignments)
        # Coaching actuals from locked days (captured from the live coaching
        # grid): who was at which pitch each slot. Carried into the coaching
        # planner as frozen sightings so ranking / panel coverage counts what
        # ALREADY happened instead of trying to re-cover it on later days.
        _lca = []
        for _d, _rec in sorted(locked.items()):
            for _g in _rec.get("games", []):
                for _c in _g.get("coaches", []) or []:
                    _lca.append({"coach_name": _c.get("coach"), "day": _d,
                                 "slot": str(_g.get("slot"))[:5],
                                 "field": _g.get("field"),
                                 "half": bool(_c.get("half", False)),
                                 "purpose": _c.get("purpose") or "Coaching"})
        data["locked_coach_actuals"] = _lca
        if _lca:
            print(f"  Locked coaching actuals: {len(_lca)} observation(s) "
                  f"carried forward as frozen sightings.")
        print(f"Locked (completed) days: {sorted(locked.keys())} — "
              f"{len(locked_assignments)} frozen assignment(s) carried forward.")
        if unmatched["refs"]:
            print(f"  ! Unmatched referee names in actuals: "
                  f"{sorted(unmatched['refs'])}")
        if unmatched["games"]:
            print(f"  ! Unmatched games in actuals: {unmatched['games']}")
    else:
        data["locked_assignments"] = []
        data["locked_days"] = []

    # ── finals day(s) ──
    want_finals = (finals_mode == "on" or
                   (finals_mode == "auto" and has_finals_teams(data["referees"])))
    if want_finals:
        # A LOCKED finals day is history — its real crews (incl. any manual finals
        # changes) are frozen from the captured actuals, so it must NOT also be
        # finals-solved (that would double-assign the day). Once Day 5 is captured
        # and locked, the actuals win over the finals allocation (director, 2026-07-24).
        _locked_now = set(data.get("locked_days", []))
        fdays = [d for d in gold_days(data) if d not in _locked_now]
        if not has_finals_teams(data["referees"]):
            print("  ! Finals mode requested but no finals teams nominated "
                  "(Referee Gold Medal Team blank) — finals day solved normally.")
            fdays = []
        data["finals_days"] = fdays
        if fdays:
            teams = finals_teams(data["referees"])
            print(f"Finals day(s): {fdays} — {len(teams)} finals team(s): "
                  + "; ".join(f"Team {o} ({len(r)} refs)" for o, r in teams))
    else:
        data["finals_days"] = []
    return data


_STATE_FILE = os.path.join(os.path.dirname(__file__), ".input_state.json")


def check_input_changed(input_path):
    """Fingerprint the input workbook and compare it to the previous run's,
    so every run reports whether the input actually changed. Returns True if
    the input differs from (or has no) prior record."""
    with open(input_path, "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    mtime = datetime.datetime.fromtimestamp(
        os.path.getmtime(input_path)).strftime("%Y-%m-%d %H:%M:%S")
    key = os.path.abspath(input_path)

    state = {}
    if os.path.exists(_STATE_FILE):
        try:
            with open(_STATE_FILE) as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            state = {}

    prev = state.get(key)
    print("-" * 60)
    if prev is None:
        print(f"Input check: no previous record — treating as NEW.")
        changed = True
    elif prev.get("sha256") != digest:
        print(f"Input check: CHANGED since last run "
              f"(last run {prev.get('run_at', '?')}).")
        changed = True
    else:
        print(f"Input check: UNCHANGED since last run "
              f"({prev.get('run_at', '?')}) — you may be re-running on the same "
              f"data. File modified {mtime}.")
        changed = False
    print(f"  file: {os.path.basename(input_path)}  |  modified {mtime}"
          f"  |  sha256 {digest[:12]}…")
    print("-" * 60)

    state[key] = {"sha256": digest, "mtime": mtime,
                  "run_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    try:
        with open(_STATE_FILE, "w") as fh:
            json.dump(state, fh, indent=2)
    except OSError as e:
        print(f"  (could not save input state: {e})")
    return changed


def plan_to_coach_assignments(ref_assignments, plan):
    """Convert half-game plan appointments into the {coach, game, day, slot_idx,
    ref_observed, purpose, half} shape that export/live_write expect."""
    slot_idx = {}
    game_lookup = {}
    for a in ref_assignments:
        g = a["game"]
        slot_idx[(a["day"], g["slot"])] = a["slot_idx"]
        game_lookup[(a["day"], g["slot"], g.get("field"))] = g
    out = []
    for ap in plan["appointments"]:
        si = slot_idx.get((ap["day"], ap["slot"]))
        g = game_lookup.get((ap["day"], ap["slot"], ap["field"]))
        if si is None or g is None:
            continue
        observed = (ap["rankable_here"][0] if ap["rankable_here"]
                    else (ap["refs"][0]["display"] if ap["refs"] else ""))
        out.append({
            "coach": ap["coach"], "game": g, "day": ap["day"],
            "slot_idx": si, "ref_observed": observed,
            "purpose": ap["purpose"], "half": ap["half"],
        })
    return out


def write_coverage_check(plan, out_path, data=None):
    """Write Ranking_Coverage_Check.xlsx: a Summary of each ranking coach's
    rankable coverage plus a coach × referee matrix (green = seen, red = not).
    The per-coach appointments document is intentionally NOT produced — coaching
    appointments live in the main workbook and the live-write coaching sheet."""
    import datetime
    from collections import defaultdict
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    coaches = plan["ranking_coaches"]
    cov = plan["coverage"]
    allr = sorted(plan["all_rankable"])

    matrix = defaultdict(lambda: defaultdict(int))       # ref -> coach -> times seen
    detail = defaultdict(lambda: defaultdict(list))      # ref -> coach -> "D# HH:MM F#"
    for a in plan["appointments"]:
        t = a["slot"].strftime("%H:%M") if isinstance(a["slot"], datetime.time) else str(a["slot"])
        for rd in a["rankable_here"]:
            matrix[rd][a["coach_name"]] += 1
            detail[rd][a["coach_name"]].append(f"D{a['day']} {t} F{a['field']}")

    ar = lambda **k: Font(name="Arial", **k)
    thin = Side(style="thin", color="D0D0D0"); BORDER = Border(thin, thin, thin, thin)
    HDR_FILL = PatternFill("solid", fgColor="1F3864"); HDR_FONT = ar(bold=True, color="FFFFFF", size=11)
    TITLE = ar(bold=True, size=14, color="1F3864")
    GREEN = PatternFill("solid", fgColor="C6EFCE"); GREEN_T = ar(color="006100")
    RED = PatternFill("solid", fgColor="FFC7CE"); RED_T = ar(color="9C0006", bold=True)
    CTR = Alignment(horizontal="center", vertical="center")
    LEFT = Alignment(horizontal="left", vertical="center", wrap_text=True)

    def head(ws, row, n):
        for c in range(1, n + 1):
            cell = ws.cell(row=row, column=c)
            cell.fill = HDR_FILL; cell.font = HDR_FONT; cell.alignment = CTR; cell.border = BORDER

    wb = Workbook(); ws = wb.active; ws.title = "Summary"
    ws["A1"] = "Ranking Coverage Check"; ws["A1"].font = TITLE
    ws["A2"] = "Every ranking coach must observe every rankable referee (full-game observations)."
    ws["A2"].font = ar(italic=True, size=10, color="595959")
    hdrs = ["Coach", "Referees seen", "Total rankable", "Coverage", "Status"]; r = 4
    for i, h in enumerate(hdrs, 1):
        ws.cell(r, i, h)
    head(ws, r, len(hdrs)); r += 1; first = r
    for cn in coaches:
        c = cov[cn]
        ws.cell(r, 1, cn).font = ar(bold=True)
        ws.cell(r, 2, c["seen"]); ws.cell(r, 3, c["total"])
        ws.cell(r, 4, f"=B{r}/C{r}").number_format = "0%"
        st = "COMPLETE" if not c["missing"] else "GAPS: " + ", ".join(c["missing"])
        cell = ws.cell(r, 5, st)
        cell.fill = GREEN if not c["missing"] else RED
        cell.font = GREEN_T if not c["missing"] else RED_T
        for cc in range(1, 6):
            ws.cell(r, cc).border = BORDER; ws.cell(r, cc).alignment = CTR
        ws.cell(r, 5).alignment = LEFT; r += 1
    ws.cell(r, 1, "ALL").font = ar(bold=True)
    ws.cell(r, 5, f'=IF(COUNTIF(E{first}:E{r-1},"COMPLETE")={len(coaches)},'
                  f'"ALL COMPLETE","REVIEW GAPS")').font = ar(bold=True)
    for cc in range(1, 6):
        ws.cell(r, cc).border = BORDER
    for i, w in enumerate([10, 16, 16, 12, 46], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A5"

    m = wb.create_sheet("Coverage Matrix")
    m["A1"] = "Times each coach sees each rankable referee (0 = not seen)"; m["A1"].font = TITLE
    hr = 3; m.cell(hr, 1, "Rankable Referee")
    for i, cn in enumerate(coaches, 2):
        m.cell(hr, i, cn)
    m.cell(hr, len(coaches) + 2, "Seen by all?"); head(m, hr, len(coaches) + 2); rr = hr + 1
    for rd in allr:
        m.cell(rr, 1, rd).border = BORDER
        for i, cn in enumerate(coaches, 2):
            n = matrix.get(rd, {}).get(cn, 0)
            cell = m.cell(rr, i, n); cell.alignment = CTR; cell.border = BORDER
            cell.fill = GREEN if n > 0 else RED; cell.font = GREEN_T if n > 0 else RED_T
        lc = len(coaches) + 2
        m.cell(rr, lc, f'=IF(COUNTIF(B{rr}:{get_column_letter(len(coaches)+1)}{rr},0)=0,"YES","NO")')
        m.cell(rr, lc).alignment = CTR; m.cell(rr, lc).border = BORDER
        rr += 1
    m.column_dimensions["A"].width = 30
    for i in range(2, len(coaches) + 2):
        m.column_dimensions[get_column_letter(i)].width = 8
    m.column_dimensions[get_column_letter(len(coaches) + 2)].width = 13
    m.freeze_panes = "B4"

    # ── Per-day "Refs to Rank" plan ───────────────────────────────────────────
    # For each day, which rankable referees are scheduled to be ranked, and by
    # which ranking coach(es) / where. Built from the RANKING observations.
    RANKING = "Ranking"
    by_day = defaultdict(lambda: defaultdict(list))   # day -> ref -> ["COACH D# HH:MM F#", ...]
    day_refs = defaultdict(set)                        # day -> {ref}
    for a in plan["appointments"]:
        if a.get("purpose") != RANKING:
            continue
        t = a["slot"].strftime("%H:%M") if isinstance(a["slot"], datetime.time) else str(a["slot"])
        for rd in a["rankable_here"]:
            by_day[a["day"]][rd].append((a["coach_name"], f"{t} F{a['field']}"))
            day_refs[a["day"]].add(rd)
    for day in sorted(by_day):
        ws = wb.create_sheet(f"Day {day} Rankings")
        ws["A1"] = f"Day {day} — referees to rank"; ws["A1"].font = TITLE
        ws["A2"] = (f"{len(day_refs[day])} rankable referee(s) scheduled to be ranked on Day {day}.")
        ws["A2"].font = ar(italic=True, size=10, color="595959")
        hh = ["Referee", "Ranked by (coach)", "When / where"]; hr2 = 4
        for i, h in enumerate(hh, 1):
            ws.cell(hr2, i, h)
        head(ws, hr2, len(hh)); rr = hr2 + 1
        for rd in sorted(by_day[day]):
            obs = by_day[day][rd]
            coaches_seen = sorted({c for c, _ in obs})
            where = "; ".join(f"{c} {w}" for c, w in obs)
            ws.cell(rr, 1, rd).font = ar(bold=True)
            ws.cell(rr, 2, ", ".join(coaches_seen))
            ws.cell(rr, 3, where)
            for cc in range(1, 4):
                ws.cell(rr, cc).border = BORDER; ws.cell(rr, cc).alignment = LEFT
            rr += 1
        for i, w in enumerate([30, 26, 52], 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "A5"

    # ── Per-coach ranking itinerary ───────────────────────────────────────────
    # For each ranking coach: where they go, the crew they'll see, which refs to
    # rank, and whether each ranking must be completed that day (the ref drops off
    # the next day's list) or can be carried to a later day.
    rank_days_map = {}
    ranking_day_set = set()
    if data is not None:
        for r in data.get("referees", []):
            rank_days_map[r["display"]] = set(r.get("rank_days", set()))
        _held = set(data.get("held_days", [])); _locked = set(data.get("locked_days", []))
        _finals = set(data.get("finals_days", []))
        ranking_day_set = {d for d in range(1, 6)
                           if d not in _locked and d not in _held and d not in _finals}

    def _complete_today(ref_disp, day):
        # must complete today if the ref has no LATER ranking day on their list
        later = [dd for dd in ranking_day_set
                 if dd > day and dd in rank_days_map.get(ref_disp, set())]
        return not later

    ORANGE = PatternFill("solid", fgColor="FCE4D6"); ORANGE_T = ar(color="833C00", bold=True)
    by_coach = defaultdict(list)
    for a in plan["appointments"]:
        if a.get("purpose") == RANKING and a.get("rankable_here"):
            by_coach[a["coach_name"]].append(a)
    for cn in [c for c in plan["ranking_coaches"] if by_coach.get(c)]:
        ws = wb.create_sheet(f"Plan - {cn}")
        ws["A1"] = f"{cn} — ranking itinerary"; ws["A1"].font = TITLE
        ws["A2"] = ("Where to go, the crew you'll see, who to rank, and whether the "
                    "ranking must be finished that day.")
        ws["A2"].font = ar(italic=True, size=10, color="595959")
        hh = ["Day", "Time", "Field", "Division", "Match", "Referees to RANK (this game)",
              "Must finish today", "Rest of crew (also seeing)"]
        hr = 4
        for i, h in enumerate(hh, 1):
            ws.cell(hr, i, h)
        head(ws, hr, len(hh)); rr = hr + 1
        # one row per GAME the coach visits (a coach ranks EVERY rankable ref on it)
        obs = sorted(by_coach[cn], key=lambda a: (a["day"], str(a["slot"]),
                                                  a.get("field") or 0))
        for a in obs:
            t = a["slot"].strftime("%H:%M") if isinstance(a["slot"], datetime.time) else str(a["slot"])
            match = f"{a.get('team1','')} v {a.get('team2','')}".strip(" v")
            crew_disp = [r["display"] if isinstance(r, dict) else str(r)
                         for r in a.get("refs", [])]
            rank_refs = list(a["rankable_here"])
            today = [r for r in rank_refs if _complete_today(r, a["day"])]
            others = [x for x in crew_disp if x not in rank_refs]
            ws.cell(rr, 1, f"Day {a['day']}")
            ws.cell(rr, 2, t)
            ws.cell(rr, 3, f"F{a.get('field','')}")
            ws.cell(rr, 4, a.get("division", ""))
            ws.cell(rr, 5, match)
            ws.cell(rr, 6, f"{', '.join(rank_refs)}  ({len(rank_refs)})").font = ar(bold=True)
            fc = ws.cell(rr, 7, ", ".join(today) if today else "— none (all can carry)")
            if today:
                fc.fill = ORANGE; fc.font = ORANGE_T
            ws.cell(rr, 8, ", ".join(others))
            for cc in range(1, len(hh) + 1):
                ws.cell(rr, cc).border = BORDER; ws.cell(rr, cc).alignment = LEFT
            rr += 1
        ws.cell(rr + 1, 1, f"Total: {rr - hr - 1} game visit(s), "
                           f"{sum(len(a['rankable_here']) for a in obs)} ranking(s)").font = \
            ar(italic=True, color="595959")
        for i, w in enumerate([7, 8, 8, 12, 20, 34, 30, 30], 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "A5"

    wb.save(out_path)


def write_understaffing(ref_assignments, out_path):
    """Write Understaffed_Games.xlsx: every appointed game whose crew's
    combined referee Total Score is below the Game Total, sorted worst-first, with
    the three referees and their scores. Regenerated every build."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    from collections import defaultdict

    bygame = defaultdict(list)
    for a in ref_assignments:
        bygame[id(a["game"])].append(a)
    rows = []
    for gid, al in bygame.items():
        g = al[0]["game"]
        gt = g.get("game_total") or 0
        crew = sorted(al, key=lambda a: -(a["ref"].get("total_score") or 0))
        s = sum((a["ref"].get("total_score") or 0) for a in crew)
        short = gt - s
        if short <= 0.05:
            continue
        refs = [(a["ref"]["display"], round(a["ref"].get("total_score") or 0, 1))
                for a in crew]
        while len(refs) < 3:
            refs.append(("", ""))
        teams = f"{g.get('team1') or ''} - {g.get('team2') or ''}".strip(" -")
        rows.append((short, g.get("day"), str(g.get("slot"))[:5], g.get("field"),
                     g.get("division"), g.get("game_type") or "", teams,
                     gt, round(s, 1), round(short, 1), refs))
    rows.sort(key=lambda r: -r[0])

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Understaffing"
    TITLE = Font(bold=True, size=14)
    HDR = Font(bold=True, color="FFFFFF")
    HFILL = PatternFill("solid", fgColor="123B63")
    ws["A1"] = "Under-Staffed Games — crew Total Score below the Game Total"
    ws["A1"].font = TITLE
    ws["A2"] = (f"{len(rows)} game(s), worst shortfall first. "
                f"Score is shown after each referee.")
    hdr = ["Day", "Time", "Field", "Division", "Stage", "Match", "Needed",
           "Crew total", "Short", "Referee 1", "Score", "Referee 2", "Score",
           "Referee 3", "Score"]
    r0 = 4
    for c, h in enumerate(hdr, 1):
        cell = ws.cell(row=r0, column=c, value=h)
        cell.font = HDR
        cell.fill = HFILL
    for i, (short, day, tm, f, div, stage, teams, gt, s, sh, refs) in enumerate(rows):
        r = r0 + 1 + i
        vals = [day, tm, f, div, stage, teams, gt, s, sh,
                refs[0][0], refs[0][1], refs[1][0], refs[1][1],
                refs[2][0], refs[2][1]]
        for c, v in enumerate(vals, 1):
            ws.cell(row=r, column=c, value=v)
    for c, w in enumerate([5, 7, 6, 9, 15, 16, 8, 10, 7, 26, 7, 26, 7, 26, 7], 1):
        ws.column_dimensions[get_column_letter(c)].width = w
    ws.freeze_panes = "A5"
    wb.save(out_path)
    return len(rows)


def main():
    # Reproducibility: pin the hash seed so set/dict iteration order is stable and
    # the coaching plan is IDENTICAL on every run (the referee solve already sorts
    # its iterations; the coaching solver relied on hash order). Re-exec once with
    # PYTHONHASHSEED=0 if it isn't already set.
    if os.environ.get("PYTHONHASHSEED") != "0":
        os.environ["PYTHONHASHSEED"] = "0"
        os.execv(sys.executable, [sys.executable] + sys.argv)

    ap = argparse.ArgumentParser(description="Combined referee + coaching build")
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", default=None)
    ap.add_argument("--coaching-layout", default=None)
    ap.add_argument("--condition", default=None, help="condition_report.xlsx path (default: beside input)")
    ap.add_argument("--actuals-dir", default=None,
                    help="Directory of locked end-of-day actuals "
                         "(default: ./actuals beside the input).")
    ap.add_argument("--finals", choices=["auto", "on", "off"], default="auto",
                    help="Gold-medal finals-day allocation: auto (on iff finals "
                         "teams nominated), on, or off.")
    ap.add_argument("--lock-days", default=None,
                    help="Comma list of days to lock, e.g. '1,2,3,4,5'. Overrides "
                         "the sheet's 'Lock completed days' for this run (only days "
                         "with captured actuals are actually frozen).")
    ap.add_argument("--half-games", choices=["on", "off"], default=None,
                    help="Coach half-game allocation. Default comes from the "
                         "'Coach half games' Scheduler Setting, which defaults to "
                         "off (every coach observation is a full game).")
    args = ap.parse_args()
    from live_write import load_tournament_config
    load_tournament_config(args.input)

    _lock_override = None
    if args.lock_days is not None:
        _lock_override = sorted({int(x) for x in args.lock_days.split(",")
                                 if x.strip().isdigit()})

    input_dir = os.path.dirname(os.path.abspath(args.input))
    out_xlsx = args.output or os.path.join(
        input_dir, "Match_Referee_Assignments_With_Coaching_Plan.xlsx")
    stem = out_xlsx.replace(".xlsx", "")

    print("=" * 60)
    print("COMBINED referee + coaching build")
    print("=" * 60)
    check_input_changed(args.input)
    data = load_all(args.input, condition_source=args.condition)
    data.setdefault("settings", {})
    if args.half_games is not None:
        data["settings"]["half_games"] = (args.half_games == "on")
    print("Coach allocation: "
          + ("HALF games allowed (opt-in: up to two half-game observations per slot)"
             if data["settings"].get("half_games") else
             "FULL games (default; half games off)"))

    # Interim: derive the shrinking ranking pool (Day 3 -> top 30, Day 4 -> top 25
    # by Total Score) because the sheet's Rank Day 3/4 columns are still blank.
    from load_data import apply_rank_pool_reduction
    apply_rank_pool_reduction(data)
    _rd = {}
    for r in data["referees"]:
        for d in r.get("rank_days", ()):
            _rd[d] = _rd.get(d, 0) + 1
    print(f"Ranking pool per day (rank_days): {dict(sorted(_rd.items()))}")

    actuals_dir = args.actuals_dir or actuals_dir_for(args.input)
    apply_tournament_state(data, actuals_dir, finals_mode=args.finals,
                           lock_days_override=_lock_override)

    res = build(data)
    ref_assignments = res["ref_assignments"]
    plan = res["coaching_plan"]

    # Referee-move pass: same-slot swaps to close ranking-coverage shortfalls
    # (a Ranking Lead's sweep + Day 3+ K-inputs), without breaking hard rules.
    try:
        from coverage_moves import improve_coverage_by_moves
        ref_assignments, plan, _nmoves = improve_coverage_by_moves(data, ref_assignments)
        if _nmoves:
            print(f"Referee-move pass: {_nmoves} same-slot swap(s) to improve ranking coverage")
    except Exception as _e:
        print(f"  (referee-move pass skipped: {_e})")

    # FINAL Open-game staffing sweep — runs AFTER the ranking-coverage moves, which
    # can strip a strong ref off an Open. Same-slot swaps only (workload/rest/daily
    # preserved); Open games weighted ~1000x. Its Open staffing is final and may cost
    # a little ranking coverage (the director's trade). Recompute the plan after so the coaching
    # sheets/coverage reflect the final crews.
    try:
        from coverage_moves import restaff_opens
        _nrestaff = restaff_opens(data, ref_assignments)
        if _nrestaff:
            from halfgame_planner import plan_halfgame
            plan = plan_halfgame(data, ref_assignments)
            print(f"Final Open-staffing sweep (post-coverage): {_nrestaff} same-slot swap(s)")
    except Exception as _e:
        print(f"  (final Open-staffing sweep skipped: {_e})")

    # FINAL referee pass — rest-repair (director, 2026-07-23: at least one game off between
    # matches). Runs AFTER restaff so it sees the settled crews and, crucially, the
    # settled team exposures (staffing swaps change which teams each ref sees, which
    # gates who may fill a game). Eliminates every AVOIDABLE back-to-back by swapping
    # the tight ref off one clashing game for a rested, fully-eligible replacement
    # (crew stays at 3). Any that survive are genuine extreme circumstances — FLAG
    # them loudly. Recompute the plan if any assignment changed.
    try:
        from coverage_moves import repair_backtoback
        _rr_fixed, _rr_extreme = repair_backtoback(data, ref_assignments)
        if _rr_fixed:
            from halfgame_planner import plan_halfgame
            plan = plan_halfgame(data, ref_assignments)
            print(f"Rest-repair: eliminated {len(_rr_fixed)} avoidable back-to-back(s)")
            for _ln in _rr_fixed:
                print("   " + _ln)
        if _rr_extreme:
            print("=" * 64)
            print(f"  !! EXTREME CIRCUMSTANCE — {len(_rr_extreme)} back-to-back(s) could "
                  f"NOT be avoided")
            print(f"     (no rested, eligible referee is free anywhere in the slot):")
            for (rid, day, s1, s2, gap, f1, f2) in _rr_extreme:
                print(f"     !! {rid} Day{day}: slots {s1} (F{f1}) & {s2} (F{f2}) — "
                      f"0 games off (need >=1). Crew kept at 3; MUST be reviewed.")
            print("=" * 64)
    except Exception as _e:
        print(f"  (rest-repair pass skipped: {_e})")

    # FORCED APPOINTMENTS (director, EYTC26 2026-08-13): pin an exact crew onto a
    # game, overriding the solver. Reads ``forced_appointments.json`` at the
    # skill root:
    #   [{"day": 1, "slot": "08:30", "field": 4,
    #     "referees": ["MARLOWE, Cato", "SANDIFORD, Gil", "VAN DER BERG, Joost"]}]
    # Each pinned ref already on another game in the SAME slot is SWAPPED with a
    # displaced member of the pinned crew (that member takes the pinned ref's
    # old game — crews everywhere stay at 3). A pinned ref with no game that
    # slot simply replaces a displaced member (their workload +1, the displaced
    # member's -1). Hard-rule warnings (e.g. No-Games-Above) are printed loudly
    # but do NOT block — a pin is an explicit instruction. Recomputes the
    # coaching plan when anything changed.
    try:
        import json as _json
        _fa_path = os.path.normpath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..",
            "forced_appointments.json"))
        _fa = _json.load(open(_fa_path)) if os.path.exists(_fa_path) else []
        _fa_changed = False
        _locked_set = set((data or {}).get("locked_days", []))
        for _pin in _fa:
            _pday = int(_pin["day"])
            if _pday in _locked_set:
                print(f"  Forced appt D{_pday} {_pin['slot']} F{_pin['field']}: "
                      f"day is LOCKED (actuals govern) — pin skipped.")
                continue
            _pslot = str(_pin["slot"])[:5]
            _pfield = int(_pin["field"])
            _wanted = list(_pin["referees"])
            _game_as = [a for a in ref_assignments if a["day"] == _pday
                        and str(a["game"].get("slot"))[:5] == _pslot
                        and int(a["game"].get("field") or -1) == _pfield]
            if not _game_as:
                print(f"  !! Forced appt: no game found D{_pday} {_pslot} F{_pfield} — skipped")
                continue
            _game = _game_as[0]["game"]
            _sidx = _game_as[0]["slot_idx"]

            def _find_ref(key):
                for r in data["referees"]:
                    if key.lower() in r["display"].lower():
                        return r
                return None

            _targets = []
            for _k in _wanted:
                _r = _find_ref(_k)
                if _r is None:
                    print(f"  !! Forced appt: referee {_k!r} not found — skipped pin")
                    _targets = None
                    break
                _targets.append(_r)
            if not _targets:
                continue
            _tset = {r["display"] for r in _targets}
            _crew = [a for a in ref_assignments if a["day"] == _pday
                     and id(a["game"]) == id(_game)]
            _displaceable = [a for a in _crew if a["ref"]["display"] not in _tset]
            # deterministic displacement order: highest tournament total first
            def _tot(disp):
                return sum(1 for a in ref_assignments if a["ref"]["display"] == disp)
            _displaceable.sort(key=lambda a: (-_tot(a["ref"]["display"]),
                                              a["ref"]["display"]))
            for _t in _targets:
                if any(a["ref"]["display"] == _t["display"] for a in _crew):
                    continue   # already on the game
                _out = _displaceable.pop(0) if _displaceable else None
                # is the target on another game this slot?
                _other = next((a for a in ref_assignments
                               if a["ref"]["display"] == _t["display"]
                               and a["day"] == _pday and a["slot_idx"] == _sidx
                               and id(a["game"]) != id(_game)), None)
                if _other is not None:
                    _other_game = _other["game"]
                    _other["game"] = _game
                    if _out is not None:
                        _out["game"] = _other_game   # displaced takes the old game
                        print(f"  Forced appt: {_t['display']} <-> {_out['ref']['display']} "
                              f"(D{_pday} {_pslot}: F{_pfield} <-> F{_other_game.get('field')})")
                    else:
                        print(f"  Forced appt: {_t['display']} moved onto D{_pday} "
                              f"{_pslot} F{_pfield}")
                else:
                    if _out is not None:
                        print(f"  Forced appt: {_t['display']} IN (+1 game), "
                              f"{_out['ref']['display']} OUT (-1 game) at "
                              f"D{_pday} {_pslot} F{_pfield}")
                        ref_assignments.remove(_out)
                    ref_assignments.append({"ref": _t, "game": _game,
                                            "day": _pday, "slot_idx": _sidx})
                _fa_changed = True
                _crew = [a for a in ref_assignments if a["day"] == _pday
                         and id(a["game"]) == id(_game)]
                # loud hard-rule warnings (do not block)
                _gt = _game.get("game_total")
                if _gt is not None and _t.get("no_above") is not None and _gt > _t["no_above"]:
                    print(f"  !! Forced appt WARNING: {_t['display']} has No-Games-Above "
                          f"{_t['no_above']:.0f} but this game totals {_gt:.0f} — "
                          f"pinned per the director's instruction")
        if _fa_changed:
            from halfgame_planner import plan_halfgame
            plan = plan_halfgame(data, ref_assignments)
            print("  Forced appointments applied — coaching plan recomputed")
    except Exception as _e:
        print(f"  (forced appointments skipped: {_e})")

    # DAILY BALANCE (director, 2026-08-13): no referee works more than 3 games in a
    # day, and within each day the busiest and quietest AVAILABLE referees are
    # at most 1 game apart. Runs LAST (after pins, which it never moves — a
    # pinned crew member sheds their OTHER games instead). Moves are one-for-one
    # replacements (crew stays 3) and every hard rule is enforced via the
    # solver's own _hard_ok_to_add. Referees that cannot legally be raised
    # (availability windows, No-Above caps, condition slots) are exempted from
    # the spread floor and FLAGGED. Smallest-total games move first so big-game
    # crews are protected; the strongest eligible low-count ref receives.
    try:
        from collections import defaultdict as _dd
        from referee_solver import (_hard_ok_to_add as _hok, _team_keys as _tks,
                                    _daily_cap as _dcap)
        _pinned_pairs = set()
        try:
            for _pin in _fa:
                _pd, _ps, _pf = int(_pin["day"]), str(_pin["slot"])[:5], int(_pin["field"])
                for a in ref_assignments:
                    if (a["day"] == _pd and str(a["game"].get("slot"))[:5] == _ps
                            and int(a["game"].get("field") or -1) == _pf):
                        _pinned_pairs.add((id(a["game"]), a["ref"]["display"]))
        except Exception:
            pass

        def _mk_state():
            st = {"assignments": ref_assignments, "slot_busy": _dd(set),
                  "daily": _dd(int), "team_exp": _dd(int), "div_count": _dd(int)}
            for a in ref_assignments:
                rid = a["ref"]["display"]
                st["slot_busy"][(a["day"], a["slot_idx"])].add(rid)
                st["daily"][(a["day"], rid)] += 1
                for tk in _tks(a["game"]):
                    st["team_exp"][(rid, tk)] += 1
                dv = a["game"].get("division")
                if dv:
                    st["div_count"][(rid, dv)] += 1
            return st

        _bal_moves, _bal_stuck = [], []
        _bal_locked = set((data or {}).get("locked_days", []))
        _days_used = sorted({a["day"] for a in ref_assignments}
                            - _bal_locked)
        if _bal_locked:
            print(f"  Daily balance: locked day(s) {sorted(_bal_locked)} "
                  f"skipped (actuals are history, never rebalanced).")
        for _day in _days_used:
            _avail = [r for r in data["referees"]
                      if _day not in (r.get("unavailable_days") or set())]
            _by_disp = {r["display"]: r for r in _avail}
            _stuck = set()
            for _round in range(300):
                st = _mk_state()
                _cnt = {d: st["daily"].get((_day, d), 0) for d in _by_disp}
                # 1) cap: any ref above 3 (or their personal daily cap)
                _over = sorted((d for d in _cnt
                                if _cnt[d] > min(3, _dcap(_by_disp[d], _day))),
                               key=lambda d: (-_cnt[d], d))
                if _over:
                    _donors = _over
                    _rx_max = 2       # receiver must end at <= 3
                else:
                    _floor_pool = {d: c for d, c in _cnt.items() if d not in _stuck}
                    if not _floor_pool:
                        break
                    _mx = max(_cnt.values())
                    _mn = min(_floor_pool.values())
                    if _mx - _mn <= 1:
                        break
                    _donors = sorted((d for d in _cnt if _cnt[d] == _mx),
                                     key=lambda d: d)
                    _rx_max = _mx - 2   # receiver strictly below max-1
                _receivers = sorted(
                    (d for d in _cnt if _cnt[d] <= _rx_max and d not in _stuck),
                    key=lambda d: (_cnt[d], -(_by_disp[d].get("total_score") or 0), d))
                _moved = False
                for _don in _donors:
                    _dgames = sorted(
                        (a for a in ref_assignments
                         if a["ref"]["display"] == _don and a["day"] == _day
                         and (id(a["game"]), _don) not in _pinned_pairs),
                        key=lambda a: (a["game"].get("game_total") or 0,
                                       str(a["game"].get("slot"))))
                    for _a in _dgames:
                        for _rx in _receivers:
                            _rref = _by_disp[_rx]
                            if _hok(_rref, _a["game"], st, _day, _a["slot_idx"],
                                    data["settings"]):
                                _bal_moves.append(
                                    f"Day{_day} {str(_a['game'].get('slot'))[:5]} "
                                    f"F{_a['game'].get('field')} "
                                    f"({_a['game'].get('division')} "
                                    f"{_a['game'].get('game_total')}): "
                                    f"{_don} -> {_rx}")
                                _a["ref"] = _rref
                                _moved = True
                                break
                        if _moved:
                            break
                    if _moved:
                        break
                if not _moved:
                    if _over:
                        _bal_stuck.append(f"Day{_day}: could not shed a game from "
                                          f"over-cap {_over[0]} — FLAG")
                        break
                    # the current minimum ref can't be raised — exempt & continue
                    _mn_ref = min(_floor_pool, key=lambda d: (_floor_pool[d], d))
                    _stuck.add(_mn_ref)
            if _stuck:
                st = _mk_state()
                for _srid in sorted(_stuck):
                    _bal_stuck.append(
                        f"Day{_day}: {_srid} stuck at "
                        f"{st['daily'].get((_day, _srid), 0)} game(s) — no legal "
                        f"game could be moved to them (availability/caps)")
        if _bal_moves:
            print(f"Daily balance: {len(_bal_moves)} move(s) so no ref exceeds 3/day "
                  f"and each day's loads are within 1:")
            for _m in _bal_moves:
                print("   " + _m)
            from halfgame_planner import plan_halfgame
            plan = plan_halfgame(data, ref_assignments)
        for _s in _bal_stuck:
            print("  !! Daily balance: " + _s)
    except Exception as _e:
        print(f"  (daily balance pass skipped: {_e})")

    # Mentor-first shift (director, 2026-07-20): Blake (especially) and Casey do MORE
    # mentoring of developing coaches by giving up COVERAGE-REDUNDANT ranking on
    # Day 3+. A pure transform on the FINAL plan — referee assignments are frozen,
    # so staffing/workload are untouched — and redundancy is measured exactly as the
    # HARD ranking gate measures coverage, so each coach's ranking coverage is
    # provably unchanged (only a second same-day input for a ref may be given up).
    try:
        from halfgame_planner import shift_redundant_ranking_to_mentoring
        _nshift = shift_redundant_ranking_to_mentoring(data, plan)
        if _nshift:
            print(f"Mentor-first shift: {_nshift} redundant ranking observation(s) "
                  f"→ mentoring (Blake/Casey do more coach-mentoring)")
    except Exception as _e:
        print(f"  (mentor-first shift skipped: {_e})")

    # COACH RUN REPAIR (2026-08-14): the additive coaching passes can pile a
    # coach past the 5-consecutive-on-site hard cap. For each over-run, free a
    # middle slot whose UNIQUE coverage (rankables for a ranking coach, L2*
    # cohort refs for any voter) can be recovered by half-splitting another of
    # the coach's SAME-DAY observations onto a game where the missing ref also
    # plays. Deterministic; only applies when every unique ref is recoverable.
    try:
        from coaching_solver import _is_onsite
        _appts = plan.get("appointments", [])
        _COHORT_PRE = ("2*", "2S*", "SA2*")

        def _dispof(r):
            return r["display"] if isinstance(r, dict) else str(r)

        def _slot_positions(day):
            ts = sorted({a["game"]["slot"] for a in ref_assignments if a["day"] == day})
            return {t: i for i, t in enumerate(ts)}, ts

        def _ref_games_at(day):
            m = {}
            for a in ref_assignments:
                if a["day"] != day:
                    continue
                m.setdefault(_dispof(a["ref"]), []).append(a["game"])
            return m

        _rr_fixed = 0
        _rr_locked = set((data or {}).get("locked_days", []))
        for _cd in sorted({(a["coach_name"], a["day"]) for a in _appts}):
            _cn, _dy = _cd
            if _dy in _rr_locked:
                continue        # locked day: coaching history, never re-planned
            pos_of, ts = _slot_positions(_dy)
            my = [a for a in _appts if a["coach_name"] == _cn and a["day"] == _dy]
            coach = my[0]["coach"]
            onsite_pos = sorted({pos_of[a["slot"]] for a in my
                                 if a["slot"] in pos_of and _is_onsite(coach, _dy, a["slot"])})
            # longest consecutive run
            runs, cur = [], []
            for p in onsite_pos:
                if cur and p == cur[-1] + 1:
                    cur.append(p)
                else:
                    if cur:
                        runs.append(cur)
                    cur = [p]
            if cur:
                runs.append(cur)
            worst = max(runs, key=len) if runs else []
            if len(worst) <= 5:
                continue
            # coverage sets across the coach's WHOLE plan
            def _seen_count(disp, exclude_pos=None):
                n = 0
                for a in _appts:
                    if a["coach_name"] != _cn:
                        continue
                    if exclude_pos is not None and a["day"] == _dy \
                            and pos_of.get(a["slot"]) == exclude_pos:
                        continue
                    if any(_dispof(r) == disp for r in (a.get("refs") or [])):
                        n += 1
                return n
            rankable_set = {r["display"] for r in data["referees"] if r.get("rankable")}
            is_ranking = any(a.get("purpose") == "Ranking" for a in _appts
                             if a["coach_name"] == _cn)
            ref_games = _ref_games_at(_dy)
            fixed_here = False
            # middle candidates whose removal splits the run into <=5 chunks
            for _idx in range(1, len(worst) - 1):
                p = worst[_idx]
                left, right = _idx, len(worst) - _idx - 1
                if left > 5 or right > 5:
                    continue
                slot_t = ts[p]
                here = [a for a in my if pos_of.get(a["slot"]) == p]
                if any(a.get("purpose") == "Working with other coaches" for a in here):
                    continue        # never strip a mentoring slot
                # refs uniquely covered at this slot
                protected = set()
                for a in here:
                    for r in (a.get("refs") or []):
                        d = _dispof(r)
                        if ((d in rankable_set and is_ranking)
                                or d.split(" - ")[0] in _COHORT_PRE):
                            if _seen_count(d, exclude_pos=p) == 0:
                                protected.add(d)
                # plan half-split recoveries for every protected ref
                # (half games off => a slot with unique coverage can't be freed)
                if protected and not data["settings"].get("half_games"):
                    continue
                splits = []
                ok = True
                for d in sorted(protected):
                    found = None
                    for a2 in my:
                        p2 = pos_of.get(a2["slot"])
                        if p2 is None or p2 == p or a2.get("half"):
                            continue
                        if a2.get("purpose") == "Working with other coaches":
                            continue
                        # does d play another game in a2's slot on a different field?
                        for g2 in ref_games.get(d, []):
                            if g2["slot"] == a2["slot"] and g2.get("field") not in \
                                    (None, a2.get("field")):
                                found = (a2, g2)
                                break
                        if found:
                            break
                    if not found:
                        ok = False
                        break
                    splits.append(found)
                if not ok:
                    continue
                # apply: split each host obs, drop the slot's observations
                for a2, g2 in splits:
                    a2["half"] = True
                    refs2 = [x["ref"] for x in ref_assignments
                             if x["day"] == _dy and id(x["game"]) == id(g2)]
                    rank2 = sorted(_dispof(r) for r in refs2
                                   if isinstance(r, dict) and r.get("rankable"))
                    _appts.append(dict(coach=coach, coach_name=_cn, day=_dy,
                                       slot=g2["slot"], field=g2.get("field"),
                                       division=g2.get("division"),
                                       team1=g2.get("team1"), team2=g2.get("team2"),
                                       refs=refs2, rankable_here=rank2,
                                       purpose=a2.get("purpose", "Ranking"),
                                       half=True, rank_new=[], assess_new=[],
                                       enhanced_here=[]))
                for a in here:
                    _appts.remove(a)
                print(f"Coach run repair: {_cn} Day{_dy} — freed "
                      f"{str(slot_t)[:5]} (run {len(worst)}→≤5); recovered "
                      f"{len(splits)} unique ref(s) via half-splits")
                _rr_fixed += 1
                fixed_here = True
                break
            if not fixed_here and len(worst) > 5:
                print(f"  !! Coach run repair: {_cn} Day{_dy} run of {len(worst)} "
                      f"could NOT be repaired without losing unique coverage — FLAG")
        if _rr_fixed:
            my_total = len(plan.get("appointments", []))
            print(f"Coach run repair: {_rr_fixed} over-run(s) fixed "
                  f"({my_total} observations in plan)")
    except Exception as _e:
        print(f"  (coach run repair skipped: {_e})")

    # Mentee-mentoring band balance (director, 2026-07-21): DISABLED per the director's call to
    # "leave as-is" (2026-07-22). Raising under-served mentees is infeasible anyway —
    # the free seniors are all at the ≤5-in-a-row cap — so the natural plan stands.
    # `balance_mentee_mentoring(data, plan)` remains in halfgame_planner if we ever
    # want to revisit (it only ADDS on-site senior mentors; never removes coverage).

    # Config-driven must-see (director, 2026-07-23): guarantee a named coach observes
    # specific refs (coach_must_see.json) — only ever touches that coach.
    try:
        from halfgame_planner import ensure_coach_sees
        _nsee = ensure_coach_sees(data, plan, ref_assignments)
        if _nsee:
            print(f"Must-see coverage: {_nsee} observation(s) added/swapped so named "
                  f"coaches see their required refs")
    except Exception as _e:
        print(f"  (must-see coverage skipped: {_e})")

    coach_assignments = plan_to_coach_assignments(ref_assignments, plan)

    if plan.get("ranking_active", True):
        print("\nCoaching coverage (rankable refs seen by each ranking coach):")
        for cn, cov in plan["coverage"].items():
            tag = "complete" if not cov["missing"] else f"MISSING {cov['missing']}"
            print(f"  {cn}: {cov['seen']}/{cov['total']} {tag}")
    else:
        print("\nCoaching: finals-day run — ranking already complete on earlier/"
              "locked days; day 5 is upgrade assessment + coaching only.")

    # Cohort-coverage rules (Ranking + each upgrade level) verified straight from
    # the Coach-tab Focus columns — nothing hard-coded.
    from coaching_coverage import cohort_coverage, summary_lines
    note = ("(coverage over day 5 only — days 1-4 locked)"
            if data.get("locked_days") else "(coverage over all appointed days)")
    print("\n" + "\n".join(summary_lines(cohort_coverage(data, plan), days_note=note)))

    vr = validate(data, ref_assignments, coach_assignments)

    # HARD ranking-coverage guarantee (2026-07-10): every ranking coach must have
    # observed every rankable referee. Surface any gap as a hard violation so it
    # fails loudly rather than passing silently.
    if plan.get("ranking_active", True):
        from coaching_coverage import cohort_coverage as _cohort_cov
        # The guarantee applies to refs still in contention on the LAST ranking day
        # (the pool shrinks over the event, per the Rank Day columns); refs that
        # dropped out earlier don't need all-4 coverage.
        _rank_all_days = {dd for r in data["referees"] for dd in r.get("rank_days", ())}
        _last_rank_day = max(_rank_all_days) if _rank_all_days else None
        _R4 = ({r["display"] for r in data["referees"]
                if _last_rank_day in r.get("rank_days", ())}
               if _last_rank_day is not None else set())
        # A ranking coach who is OUT for the whole last ranking day can't observe
        # those refs, so the guarantee doesn't apply to them (director, 2026-07-20 — e.g.
        # Morgan, currently available Day 1 only; if their availability grows to cover
        # the last ranking day they're held to the guarantee again automatically).
        from coaching_solver import coach_available as _coach_avail
        _coach_by_name = {c["name"]: c for c in data["coaches"]}
        _rank = _cohort_cov(data, plan).get("Ranking")
        if _rank:
            for _cn, _c in _rank["coverage"].items():
                _cobj = _coach_by_name.get(_cn)
                if (_last_rank_day is not None and _cobj is not None
                        and not _coach_avail(_cobj, _last_rank_day)):
                    continue
                _miss4 = [m for m in _c["missing"] if m in _R4]
                if _miss4:
                    vr.add_hard("Ranking Coverage",
                                f"{_cn}: missing {len(_miss4)} Day-4-active rankable "
                                f"ref(s) — {', '.join(_miss4[:3])}"
                                + (" …" if len(_miss4) > 3 else ""))

    print("\n" + vr.summary())

    # RESTRICTIONS & COHORT CHECKPOINT (director, 2026-08-19): every build, list the
    # referees running under a restricted level of games/quality (caps, out
    # days, blocked slots, condition daily caps) with what they actually got,
    # and whether any badge cohort is being treated differently. Soft; also
    # written to Restrictions_Cohort_Checkpoint_<EVENT>.xlsx beside the workbook.
    try:
        from restrictions_checkpoint import run_checkpoint
        from live_write import EVENT_NAME as _EVN
        run_checkpoint(data, ref_assignments, coach_assignments,
                       out_dir=os.path.dirname(os.path.abspath(args.input)), event=_EVN)
    except Exception as _e:
        print(f"  (restrictions checkpoint skipped: {_e})")

    layout = args.coaching_layout
    if layout is None:
        cand = os.path.join(os.path.dirname(__file__), "..",
                            "coaching_appointments_layout.xlsx")
        layout = cand if os.path.exists(cand) else None

    # ── Water-carrier roster + coach zone-travel ─────────────────────────────
    # Water carriers now build with or without zone data (EYTC26, Avery
    # 2026-08-13: 2 carriers/game; never carrying the slot before they ref;
    # stay-on-pitch preferred). Coach zone travel still needs zones.
    wc = None
    ct = None
    from water_carriers import build_water_carriers
    wc = build_water_carriers(data, ref_assignments)
    s = wc["stats"]
    print("\nWater carriers: "
          f"{s['games']} games — {s['by_source']}; "
          f"{s['gaps']} gap(s); {s['carriers_used']} refs, "
          f"load {s['carry_min']}–{s['carry_max']}.")
    if data.get("zones"):
        import coach_travel
        ct = coach_travel.analyze(plan, data)
        _t = ct["tiers"]
        print(f"Coach zone travel (on-site back-to-back): "
              f"green {_t.get('green', 0)}, amber {_t.get('amber', 0)}, "
              f"red {_t.get('red', 0)}.")
        if _t.get("red"):
            for p in ct["pairs"]:
                if p["tier"] == "red":
                    print(f"   RED {p['coach']} D{p['day']} "
                          f"F{p['from_field']}({p['from_zone']})→"
                          f"F{p['to_field']}({p['to_zone']}) "
                          f"{p['minutes_late']:.0f}min late")

    print(f"\nExporting workbook → {out_xlsx}")
    export_workbook(data, ref_assignments, coach_assignments, vr, out_xlsx,
                    water_carriers=wc, coach_travel=ct)

    # Coaching-plan dump (2026-08-13): per-observation purposes + target refs
    # for the "fuller" coaching allocation PDF. Written beside the workbook.
    try:
        import json as _json
        _pl_path = os.path.splitext(out_xlsx)[0] + "_coaching_plan.json"
        _pl = []
        for _a in plan.get("appointments", []):
            _pl.append({
                "coach": _a.get("coach_name"),
                "day": _a.get("day"),
                "slot": str(_a.get("slot"))[:5],
                "field": _a.get("field"),
                "division": _a.get("division"),
                "team1": _a.get("team1"), "team2": _a.get("team2"),
                "purpose": _a.get("purpose"),
                "half": bool(_a.get("half")),
                "refs": [(r["display"] if isinstance(r, dict) else str(r))
                         for r in (_a.get("refs") or [])],
                "rankable_here": list(_a.get("rankable_here") or []),
            })
        with open(_pl_path, "w") as _fh:
            _json.dump(_pl, _fh, indent=1)
        print(f"Coaching plan dump: {_pl_path} ({len(_pl)} observations)")
    except Exception as _e:
        print(f"  (coaching plan dump skipped: {_e})")

    print("Generating appointment map + Apps Script")
    json_path, gs_path = generate_live_write(
        data, ref_assignments, coach_assignments, stem,
        coaching_layout_path=layout)

    cov_path = os.path.join(os.path.dirname(out_xlsx), "Ranking_Coverage_Check.xlsx")
    print(f"Writing coverage check → {cov_path}")
    write_coverage_check(plan, cov_path, data=data)

    und_path = os.path.join(os.path.dirname(out_xlsx), "Understaffed_Games.xlsx")
    _n_und = write_understaffing(ref_assignments, und_path)
    print(f"Writing under-staffing list → {und_path} ({_n_und} game(s))")

    # Standalone printable water-carrier roster (mirrors the coach cheat sheets).
    roster_path = None
    if wc is not None:
        import openpyxl as _oxl
        from export import _write_water_carriers
        from live_write import EVENT_NAME as _EV
        roster_path = os.path.join(os.path.dirname(out_xlsx),
                                   f"Water_Carrier_Roster_{_EV}.xlsx")
        _wb = _oxl.Workbook()
        _wb.remove(_wb.active)
        _write_water_carriers(_wb, wc, data)
        _wb.save(roster_path)
        print(f"Writing water-carrier roster → {roster_path}")

    print("\nDONE")
    print(f"  Workbook:        {out_xlsx}")
    print(f"  Appointment map: {json_path}")
    print(f"  Apps Script:     {gs_path}")
    print(f"  Coverage check:  {cov_path}")
    print(f"  Understaffing:   {und_path}")
    if roster_path:
        print(f"  Water carriers:  {roster_path}")


if __name__ == "__main__":
    main()
