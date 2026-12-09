"""
export.py — Formatted output workbook.

Public API:
    export_workbook(data, ref_assignments, coach_assignments, validation_result, output_path)
"""
import math
from collections import defaultdict
import openpyxl
from openpyxl.styles import (
    PatternFill, Font, Alignment, Border, Side
)
from openpyxl.utils import get_column_letter

# Tab colours (openpyxl uses ARGB hex without '#')
TAB_DARK_BLUE  = "FF1F4E79"
TAB_BLUE       = "FF2F75B6"
TAB_GREEN      = "FF375623"
TAB_PURPLE     = "FF7030A0"
TAB_ORANGE     = "FFF4B942"
TAB_TEAL       = "FF1ABC9C"
TAB_GREY       = "FF808080"

BLUE_INPUT_FILL = "FFCFE2F3"   # referee cell fill in live files

# ─── style helpers ────────────────────────────────────────────────────────────

def _fill(hex_colour):
    return PatternFill("solid", fgColor=hex_colour)


def _bold_font(size=11, colour="FF000000"):
    return Font(bold=True, size=size, color=colour)


def _header_font(colour="FFFFFFFF", size=11):
    return Font(bold=True, size=size, color=colour)


def _centre():
    return Alignment(horizontal="center", vertical="center", wrap_text=True)


def _write_header_row(ws, row_num, headers, bg_hex, font_colour="FFFFFFFF"):
    fill = _fill(bg_hex)
    font = _header_font(colour=font_colour)
    for col, text in enumerate(headers, start=1):
        cell = ws.cell(row=row_num, column=col, value=text)
        cell.fill = fill
        cell.font = font
        cell.alignment = _centre()


def _tab_colour(ws, argb_hex):
    ws.sheet_properties.tabColor = argb_hex.replace("FF", "", 1)[:6] if argb_hex.startswith("FF") else argb_hex


def _autofit(ws, min_width=8, max_width=40):
    for col_cells in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col_cells[0].column)
        for cell in col_cells:
            if cell.value:
                max_len = max(max_len, len(str(cell.value)))
        ws.column_dimensions[col_letter].width = min(max_width, max(min_width, max_len + 2))


# ─── summary sheet ───────────────────────────────────────────────────────────

def _write_summary(wb, data, ref_assignments, coach_assignments, vr):
    ws = wb.create_sheet("Summary")
    _tab_colour(ws, TAB_DARK_BLUE)

    held_days = data.get("held_days", [])
    appointable_days = [d for d in range(1, 6) if d not in held_days]
    total_ref = len(ref_assignments)
    total_coach = len(coach_assignments)

    ws["A1"] = "Referee Scheduler + Coaching Plan"
    ws["A1"].font = _bold_font(size=14, colour="FF1F4E79")
    ws["A3"] = "Hard constraint violations"
    ws["B3"] = len(vr.hard_violations)
    ws["A4"] = "Soft items"
    ws["B4"] = len(vr.soft_items)
    ws["A6"] = "Referee assignments"
    ws["B6"] = total_ref
    ws["A7"] = "Coach assignments"
    ws["B7"] = total_coach
    ws["A9"] = "Appointable days"
    ws["B9"] = ", ".join(str(d) for d in appointable_days)
    ws["A10"] = "Held days"
    ws["B10"] = ", ".join(str(d) for d in held_days)

    row = 12
    for key, val in vr.info.items():
        ws.cell(row=row, column=1, value=key)
        ws.cell(row=row, column=2, value=str(val))
        row += 1

    _autofit(ws)


# ─── schedule sheets (per day) ───────────────────────────────────────────────

def _slot_order(day_assignments):
    seen = []
    for a in day_assignments:
        if a["slot_idx"] not in seen:
            seen.append(a["slot_idx"])
    return sorted(seen)


def _write_schedule_day(wb, day, day_assignments, day_coach_assignments):
    ws = wb.create_sheet(f"Schedule Day {day}")
    _tab_colour(ws, TAB_BLUE)

    # Build slot -> field -> [refs] mapping
    from collections import defaultdict
    slot_field_refs = defaultdict(lambda: defaultdict(list))
    slot_field_coaches = defaultdict(lambda: defaultdict(list))
    slot_info = {}  # slot_idx -> {game info}

    for a in day_assignments:
        si = a["slot_idx"]
        f = a["game"].get("field", "?")
        slot_field_refs[si][f].append(a["ref"]["display"])
        slot_info[si] = {"slot": a["game"]["slot"]}

    for a in day_coach_assignments:
        si = a["slot_idx"]
        f = a["game"].get("field", "?")
        slot_field_coaches[si][f].append(a["coach"].get("initials", a["coach"]["name"][:3]))

    # Get all fields
    all_fields = sorted({a["game"].get("field") for a in day_assignments if a["game"].get("field") is not None})

    # Header row
    header = ["Slot", "Time"] + [f"Field {f}" for f in all_fields]
    _write_header_row(ws, 1, header, TAB_BLUE[2:])  # strip FF prefix

    row = 2
    for si in sorted(slot_info.keys()):
        info = slot_info[si]
        # Write refs for each field (3 rows, merge slot/time columns)
        for ref_num in range(3):
            r = row + ref_num
            if ref_num == 0:
                ws.cell(row=r, column=1, value=si + 1)
                ws.cell(row=r, column=2, value=str(info.get("slot", "")))
            for fi, field in enumerate(all_fields, start=3):
                refs = slot_field_refs[si].get(field, [])
                if ref_num < len(refs):
                    ws.cell(row=r, column=fi, value=refs[ref_num])
        # Coaching row
        coach_row = row + 3
        for fi, field in enumerate(all_fields, start=3):
            coaches = slot_field_coaches[si].get(field, [])
            ws.cell(row=coach_row, column=fi, value=", ".join(coaches))
        ws.cell(row=coach_row, column=1, value="Coach")
        ws.cell(row=coach_row, column=1).font = _bold_font(size=9)

        row += 4

    _autofit(ws)


# ─── load summary ────────────────────────────────────────────────────────────

def _write_load_summary(wb, data, ref_assignments):
    ws = wb.create_sheet("Load Summary")
    _tab_colour(ws, TAB_ORANGE)

    held_days = set(data.get("held_days", []))
    days = [d for d in range(1, 6) if d not in held_days]

    headers = ["Referee", "Badge", "Senior/Open", "Rankable", "Upgradeable"] \
              + [f"Day {d}" for d in days] + ["Total"]
    _write_header_row(ws, 1, headers, TAB_ORANGE[2:], font_colour="FF000000")

    # Build per-ref day counts
    ref_daily = defaultdict(int)
    ref_total = defaultdict(int)
    ref_meta = {}

    for a in ref_assignments:
        rid = a["ref"]["display"]
        ref_daily[(rid, a["day"])] += 1
        ref_total[rid] += 1
        ref_meta[rid] = a["ref"]

    row = 2
    for rid in sorted(ref_meta.keys()):
        ref = ref_meta[rid]
        values = [
            rid,
            ref.get("badge_level", ""),
            ref.get("senior_or_open", ""),
            "Y" if ref.get("rankable") else "",
            "Y" if ref.get("upgrade_status") else "",
        ] + [ref_daily.get((rid, d), 0) for d in days] + [ref_total[rid]]

        for col, val in enumerate(values, start=1):
            ws.cell(row=row, column=col, value=val)
        row += 1

    _autofit(ws)


# ─── validation sheets ───────────────────────────────────────────────────────

def _write_validation_summary(wb, vr):
    ws = wb.create_sheet("Validation Summary")
    _tab_colour(ws, TAB_ORANGE)

    ws["A1"] = "Constraint"
    ws["B1"] = "Status"
    ws["C1"] = "Count"
    _write_header_row(ws, 1, ["Constraint", "Status", "Count"], TAB_ORANGE[2:], font_colour="FF000000")

    categories = {}
    for v in vr.hard_violations:
        cat = v["category"]
        categories[cat] = categories.get(cat, 0) + 1
    for s in vr.soft_items:
        cat = s["category"]
        categories[cat] = categories.get(cat, 0) + 1

    hard_cats = {v["category"] for v in vr.hard_violations}

    row = 2
    for key, val in vr.info.items():
        ws.cell(row=row, column=1, value=key)
        ws.cell(row=row, column=2, value=str(val))
        row += 1

    row += 1
    for cat, count in sorted(categories.items()):
        status = "FAIL" if cat in hard_cats else "REVIEW"
        cell = ws.cell(row=row, column=2, value=status)
        if status == "FAIL":
            cell.fill = _fill("FFFF0000")
            cell.font = Font(bold=True, color="FFFFFFFF")
        elif status == "REVIEW":
            cell.fill = _fill("FFFFFF99")
        ws.cell(row=row, column=1, value=cat)
        ws.cell(row=row, column=3, value=count)
        row += 1

    _autofit(ws)


def _write_issues_sheet(wb, vr):
    ws = wb.create_sheet("Issues")
    _tab_colour(ws, TAB_ORANGE)
    _write_header_row(ws, 1, ["Type", "Category", "Description"], TAB_ORANGE[2:], font_colour="FF000000")
    row = 2
    for v in vr.hard_violations:
        ws.cell(row=row, column=1, value="HARD")
        ws.cell(row=row, column=2, value=v["category"])
        ws.cell(row=row, column=3, value=v["msg"])
        ws.cell(row=row, column=1).fill = _fill("FFFF0000")
        ws.cell(row=row, column=1).font = Font(bold=True, color="FFFFFFFF")
        row += 1
    for s in vr.soft_items:
        ws.cell(row=row, column=1, value="SOFT")
        ws.cell(row=row, column=2, value=s["category"])
        ws.cell(row=row, column=3, value=s["msg"])
        ws.cell(row=row, column=1).fill = _fill("FFFFFF99")
        row += 1
    _autofit(ws)


def _write_detail_sheet(wb, cat_name, items, colour):
    ws = wb.create_sheet(cat_name)
    _tab_colour(ws, colour)
    _write_header_row(ws, 1, ["Category", "Description"], colour[2:], font_colour="FF000000")
    for row, item in enumerate(items, start=2):
        ws.cell(row=row, column=1, value=item.get("category", ""))
        ws.cell(row=row, column=2, value=item.get("msg", ""))
    _autofit(ws)


# ─── assignment detail ───────────────────────────────────────────────────────

def _write_assignment_detail(wb, ref_assignments):
    ws = wb.create_sheet("Assignment Detail")
    _tab_colour(ws, TAB_ORANGE)
    headers = ["Day", "Slot", "Field", "Division", "Team 1", "Team 2",
               "Game Total", "Referee", "Badge", "Score", "Ratio"]
    _write_header_row(ws, 1, headers, TAB_ORANGE[2:], font_colour="FF000000")

    for row, a in enumerate(
        sorted(ref_assignments, key=lambda x: (x["day"], x["slot_idx"], x["game"].get("field", 0))),
        start=2
    ):
        ref = a["ref"]
        game = a["game"]
        ts = ref.get("total_score")
        gt = game.get("game_total")
        ratio = round(gt / ts, 3) if ts and gt else ""
        vals = [
            a["day"], a["game"]["slot"], game.get("field"),
            game.get("division"), game.get("team1"), game.get("team2"),
            gt, ref["display"], ref.get("badge_level"), ts, ratio
        ]
        for col, v in enumerate(vals, start=1):
            ws.cell(row=row, column=col, value=v)

    _autofit(ws)


# ─── coaching day sheets ─────────────────────────────────────────────────────

def _write_coaching_day(wb, day, day_coach_assignments):
    ws = wb.create_sheet(f"Coaching Day {day}")
    _tab_colour(ws, TAB_GREEN)

    all_fields = sorted({a["game"].get("field", 0) for a in day_coach_assignments})
    all_slots = sorted({a["slot_idx"] for a in day_coach_assignments})

    slot_field_coaches = defaultdict(lambda: defaultdict(list))
    slot_times = {}
    for a in day_coach_assignments:
        si = a["slot_idx"]
        f = a["game"].get("field", "?")
        initials = a["coach"].get("initials") or a["coach"]["name"][:3]
        slot_field_coaches[si][f].append(initials)
        slot_times[si] = str(a["game"].get("slot", ""))

    header = ["Slot", "Time"] + [str(f) for f in all_fields]
    _write_header_row(ws, 1, header, TAB_GREEN[2:])

    for row, si in enumerate(all_slots, start=2):
        ws.cell(row=row, column=1, value=si + 1)
        ws.cell(row=row, column=2, value=slot_times.get(si, ""))
        for fi, field in enumerate(all_fields, start=3):
            coaches = slot_field_coaches[si].get(field, [])
            ws.cell(row=row, column=fi, value=", ".join(coaches))

    _autofit(ws)


# ─── coaching validation ─────────────────────────────────────────────────────

def _write_coaching_validation(wb, vr):
    ws = wb.create_sheet("Coaching Validation")
    _tab_colour(ws, TAB_TEAL)
    coach_hard = [v for v in vr.hard_violations if "Coach" in v["category"]]
    coach_soft = [s for s in vr.soft_items if "Coach" in s.get("category", "")]
    _write_header_row(ws, 1, ["Type", "Category", "Description"], TAB_TEAL[2:])
    row = 2
    for v in coach_hard:
        ws.cell(row=row, column=1, value="HARD")
        ws.cell(row=row, column=2, value=v["category"])
        ws.cell(row=row, column=3, value=v["msg"])
        row += 1
    for s in coach_soft:
        ws.cell(row=row, column=1, value="SOFT")
        ws.cell(row=row, column=2, value=s.get("category", ""))
        ws.cell(row=row, column=3, value=s.get("msg", ""))
        row += 1
    if row == 2:
        ws.cell(row=2, column=1, value="No coaching violations found")
    _autofit(ws)


# ─── public entry point ───────────────────────────────────────────────────────

def _fmt_slot(s):
    import datetime
    if isinstance(s, datetime.time):
        return s.strftime("%H:%M")
    return str(s) if s is not None else ""


def _write_water_carriers(wb, wc, data):
    """Water-carrier roster: a summary, a per-day by-game sheet, and a by-ref
    sheet. Three refs support each game (crew stays on where it can, else
    green-reachable refs / free agents, spread fairly)."""
    import zones as _zones
    zcfg = data.get("zones")
    roster = wc.get("roster", [])
    by_ref = wc.get("by_ref", {})
    stats = wc.get("stats", {})

    ws = wb.create_sheet("Water Carriers")
    _tab_colour(ws, TAB_TEAL)
    ws.cell(1, 1, "Water-Carrier Roster").font = _bold_font(14, TAB_DARK_BLUE)
    ws.cell(2, 1, ("Two referees support each game. Preferred: refs from the crew that just "
                   "reffed the same pitch stays on. Otherwise green-reachable refs or "
                   "free agents (a run of games off), spread fairly. Green-only — "
                   "carriers are there by kickoff.")).font = Font(italic=True, size=9,
                                                                  color="FF595959")
    r = 4
    for lbl, val in [("Games covered", stats.get("games")),
                     ("By source", str(stats.get("by_source"))),
                     ("Unfilled (gaps)", stats.get("gaps")),
                     ("Distinct carriers used", stats.get("carriers_used")),
                     ("Carry load min / max",
                      f"{stats.get('carry_min')} / {stats.get('carry_max')}")]:
        ws.cell(r, 1, lbl).font = _bold_font()
        ws.cell(r, 2, val)
        r += 1
    _autofit(ws, max_width=70)

    for day in sorted({x["day"] for x in roster}):
        ws = wb.create_sheet(f"Water Carriers Day {day}")
        _tab_colour(ws, TAB_TEAL)
        _write_header_row(ws, 1, ["Time", "Pitch", "Zone", "Division", "Match",
                                  "Water carriers (2)", "Source"], TAB_TEAL[2:])
        rr = 2
        for x in sorted([y for y in roster if y["day"] == day],
                        key=lambda y: (y["slot_pos"] if y["slot_pos"] is not None else 99,
                                       y["field"] or 0)):
            match = f"{x.get('team1') or ''} v {x.get('team2') or ''}".strip(" v")
            ws.cell(rr, 1, _fmt_slot(x["slot"]))
            ws.cell(rr, 2, f"F{x['field']}" if x["field"] is not None else "")
            ws.cell(rr, 3, _zones.zone_of(zcfg, x["field"]) or "")
            ws.cell(rr, 4, x.get("division") or "")
            ws.cell(rr, 5, match)
            ws.cell(rr, 6, ", ".join(x["carriers"]))
            sc = ws.cell(rr, 7, x["source"])
            if x["source"] == "GAP":
                sc.fill = _fill("FFFFC7CE")
                sc.font = _bold_font(colour="FF9C0006")
            rr += 1
        ws.freeze_panes = "A2"
        _autofit(ws, max_width=60)

    ws = wb.create_sheet("Water Carriers - By Ref")
    _tab_colour(ws, TAB_TEAL)
    _write_header_row(ws, 1, ["Referee", "# carries",
                              "When / where (Day time Fpitch)"], TAB_TEAL[2:])
    rr = 2
    for ref in sorted(by_ref):
        items = by_ref[ref]
        where = "; ".join(f"D{a['day']} {_fmt_slot(a['slot'])} F{a['field']}"
                          for a in items)
        ws.cell(rr, 1, ref)
        ws.cell(rr, 2, len(items))
        ws.cell(rr, 3, where)
        rr += 1
    ws.freeze_panes = "A2"
    _autofit(ws, max_width=90)


def _write_coach_travel(wb, ct, data):
    """Coach Zone Travel: tier counts + the amber/red back-to-back moves (green
    ones are omitted — they're fine)."""
    zcfg = data.get("zones")
    ws = wb.create_sheet("Coach Zone Travel")
    _tab_colour(ws, TAB_PURPLE)
    ws.cell(1, 1, "Coach Zone Travel").font = _bold_font(14, TAB_DARK_BLUE)
    ws.cell(2, 1, ("On-site back-to-back (adjacent-slot) coach moves. Green = there "
                   "by kickoff; Amber = arrives ~10 min in, still sees most; Red = "
                   "misses a big chunk (strongly avoided). Only amber/red listed "
                   "below.")).font = Font(italic=True, size=9, color="FF595959")
    tiers = ct.get("tiers", {})
    r = 4
    for lbl, key, col in [("Green (reachable)", "green", "FFC6EFCE"),
                          ("Amber (sees most)", "amber", "FFFFEB9C"),
                          ("Red (misses a lot)", "red", "FFFFC7CE")]:
        c = ws.cell(r, 1, lbl)
        c.fill = _fill(col)
        c.font = _bold_font()
        ws.cell(r, 2, tiers.get(key, 0))
        r += 1
    r += 1
    _write_header_row(ws, r, ["Coach", "Day", "From", "To", "Min late", "Tier"],
                      TAB_PURPLE[2:])
    hdr = r
    r += 1
    for p in ct.get("pairs", []):
        ws.cell(r, 1, p["coach"])
        ws.cell(r, 2, f"D{p['day']}")
        ws.cell(r, 3, f"F{p['from_field']} ({p['from_zone']}) {_fmt_slot(p['from_slot'])}")
        ws.cell(r, 4, f"F{p['to_field']} ({p['to_zone']}) {_fmt_slot(p['to_slot'])}")
        ws.cell(r, 5, round(p["minutes_late"]))
        tc = ws.cell(r, 6, p["tier"])
        tc.fill = _fill("FFFFC7CE" if p["tier"] == "red" else "FFFFEB9C")
        r += 1
    ws.freeze_panes = f"A{hdr + 1}"
    _autofit(ws, max_width=44)


def export_workbook(data, ref_assignments, coach_assignments, vr, output_path,
                    water_carriers=None, coach_travel=None):
    """Write the full formatted output workbook."""
    held_days = set(data.get("held_days", []))
    appointable_days = [d for d in range(1, 6) if d not in held_days]

    wb = openpyxl.Workbook()
    # Remove default sheet
    wb.remove(wb.active)

    # Summary
    _write_summary(wb, data, ref_assignments, coach_assignments, vr)

    # Schedule per day
    for day in appointable_days:
        day_ref = [a for a in ref_assignments if a["day"] == day]
        day_coach = [a for a in coach_assignments if a["day"] == day]
        _write_schedule_day(wb, day, day_ref, day_coach)

    # Assignment detail + Load Summary
    _write_assignment_detail(wb, ref_assignments)
    _write_load_summary(wb, data, ref_assignments)

    # Ref validation sheets
    _write_validation_summary(wb, vr)
    _write_issues_sheet(wb, vr)

    hard_cats_to_write = [
        ("Slot Conflicts", TAB_ORANGE),
        ("Rest Violations", TAB_ORANGE),
        ("Workload Violations", TAB_ORANGE),
        ("Score Violations", TAB_ORANGE),
        ("Over-Stacked Games", TAB_ORANGE),
        ("Repeated Pairings", TAB_ORANGE),
        ("Late Starts", TAB_ORANGE),
        ("Referee Limit Violations", TAB_ORANGE),
        ("Division Spread", TAB_ORANGE),
        ("Team Exposure", TAB_ORANGE),
    ]
    for cat, colour in hard_cats_to_write:
        items = [
            v for v in vr.hard_violations + vr.soft_items
            if v.get("category") == cat
        ]
        _write_detail_sheet(wb, cat, items, colour)

    # Coaching sheets
    for day in appointable_days:
        day_coach = [a for a in coach_assignments if a["day"] == day]
        _write_coaching_day(wb, day, day_coach)

    _write_coaching_validation(wb, vr)

    # Water-carrier roster + coach zone-travel (only when computed)
    if water_carriers:
        _write_water_carriers(wb, water_carriers, data)
    if coach_travel:
        _write_coach_travel(wb, coach_travel, data)

    # Settings echo (grey)
    ws_settings = wb.create_sheet("Scheduler Settings")
    _tab_colour(ws_settings, TAB_GREY)
    settings = data.get("settings", {})
    _write_header_row(ws_settings, 1, ["Setting", "Value"], TAB_GREY[2:])
    for row, (k, v) in enumerate(settings.items(), start=2):
        if k == "zones" and isinstance(v, dict):
            nz = len(set(v.get("zone_of_field", {}).values()))
            v = (f"{len(v.get('zone_of_field', {}))} pitches / {nz} zones, "
                 f"gap {v.get('gap')} min")
        ws_settings.cell(row=row, column=1, value=k)
        ws_settings.cell(row=row, column=2, value=str(v))
    _autofit(ws_settings)

    wb.save(output_path)
    print(f"Workbook saved: {output_path} ({len(wb.sheetnames)} sheets)")
