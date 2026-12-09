#!/usr/bin/env python3
"""
make_printables.py — clean print-ready PDFs from a live build:
  * Water_Carrier_Roster_Printable_ETC26.pdf  (per day/slot game cards, no badges)
  * Coaches_Plan_Printable_ETC26.pdf           (overview grid + a page per coach)

Usage:
  PYTHONHASHSEED=0 python3 scripts/make_printables.py \
     --input input_ETC26.xlsx --actuals-dir actuals --outdir .

Needs Playwright + Chromium (present in the Cowork cloud build env). Names are
de-badged ("5 - SMITH, Jo" -> "SMITH, Jo"). Dates default to Day 1 = 18/07/2026,
consecutive; override with --day1 DD/MM/YYYY.
"""
import argparse
import collections
import datetime
import html
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _clean(n):
    return re.sub(r'^[^-]*-\s*', '', str(n)).strip()


def _ss(s):
    return str(s)[:5]


def build_data(input_path, actuals_dir, day1):
    from load_data import load_all, apply_rank_pool_reduction
    from integrate import build
    from water_carriers import build_water_carriers
    import build_all
    data = load_all(input_path)
    apply_rank_pool_reduction(data)
    build_all.apply_tournament_state(data, actuals_dir)
    res = build(data)
    ra = res['ref_assignments']
    # Match the DEPLOYED pipeline exactly so the printables mirror the live sheet:
    # ranking-coverage referee moves → final Open-game staffing sweep → recompute →
    # mentor-first redundant-ranking → mentoring shift (Blake/Casey mentor more).
    from coverage_moves import (improve_coverage_by_moves, restaff_opens,
                                 repair_backtoback)
    from halfgame_planner import plan_halfgame, shift_redundant_ranking_to_mentoring
    ra, plan, _ = improve_coverage_by_moves(data, ra)
    _changed = bool(restaff_opens(data, ra))
    # FINAL referee pass — rest-repair (at least one game off between matches), same
    # position as build_all so the printables mirror the deployed workbook exactly.
    _rr_fixed, _ = repair_backtoback(data, ra)
    if _changed or _rr_fixed:
        plan = plan_halfgame(data, ra)
    shift_redundant_ranking_to_mentoring(data, plan)
    # Mentee-mentoring balance DISABLED per the director (2026-07-22, "leave as-is").
    from halfgame_planner import ensure_coach_sees
    ensure_coach_sees(data, plan, ra)   # config-driven must-see (coach_must_see.json)
    apps = plan['appointments']
    d1 = datetime.datetime.strptime(day1, '%d/%m/%Y').date()
    dates = {d: (d1 + datetime.timedelta(days=d - 1)).strftime('%d/%m/%Y')
             for d in range(1, 6)}

    gt_of = {}
    for d in data['games']:
        for g in data['games'][d]:
            gt_of[(d, _ss(g['slot']), g.get('field'))] = g.get('game_type') or 'Pool'

    wc = build_water_carriers(data, ra)['roster']
    byday = collections.defaultdict(list)
    for e in wc:
        byday[e['day']].append(e)
    wcd = {'days': []}
    for d in sorted(byday):
        games = [{'slot': _ss(e['slot']), 'field': e['field'], 'division': e['division'],
                  'game_type': gt_of.get((d, _ss(e['slot']), e['field']), 'Pool'),
                  'team1': e['team1'], 'team2': e['team2'],
                  'carriers': [_clean(c) for c in e['carriers']]}
                 for e in sorted(byday[d], key=lambda x: (x['slot_pos'], x['field']))]
        wcd['days'].append({'day': d, 'date': dates.get(d, ''), 'games': games})

    order = [c['name'] for c in data['coaches']]
    dev_names = {c['name'] for c in data['coaches'] if c.get('developing')}
    # Referee badge lookup (Avery 2026-07-21): show level / senior / upgradeable per
    # observed ref. Keyed by the cleaned "SURNAME, First" so it matches whether the
    # observation's ref came from a ref dict or a rankable_here display string.
    ref_badge = {}
    for r in (data.get('referees') or []):
        nm = _clean(r['display'])
        ref_badge[nm] = {
            'level': r.get('badge_level'),
            'senior': str(r.get('senior_or_open') or '').upper().startswith('S'),
            'upg': bool(r.get('upgrade_status')),
        }
    # coaches on each game, for the mentoring mentee lookup + co-coach markers
    game_coaches = collections.defaultdict(list)
    for a in apps:
        game_coaches[(a['day'], _ss(a['slot']), a['field'])].append(a['coach_name'])

    def obs_detail(a):
        crew = [_clean(r['display'] if isinstance(r, dict) else r) for r in a['refs']]
        rankable = [_clean(x) for x in a.get('rankable_here', [])]
        cands = [_clean(r['display']) for r in a['refs']
                 if isinstance(r, dict) and r.get('upgrade_status')]
        key = (a['day'], _ss(a['slot']), a['field'])
        cocoaches = [o for o in game_coaches[key] if o != a['coach_name']]
        pp = a['purpose']
        mentee = None
        if pp == 'Working with other coaches':
            label = 'Mentoring'
            focus = crew
            oth = [o for o in game_coaches[(a['day'], _ss(a['slot']), a['field'])]
                   if o != a['coach_name'] and o in dev_names]
            mentee = oth[0] if oth else None
        elif pp == 'Ranking':
            label, focus = 'Ranking', (rankable or crew)
        elif pp == 'Coaching':
            label, focus = 'Coaching (upgrade)', (cands or crew)
        elif pp == 'Assessing':
            label, focus = 'Assessing (upgrade)', (cands or crew)
        else:                                   # Developing — general coaching
            label, focus = 'Coaching', crew
        return {'field': a['field'], 'label': label,
                'division': a.get('division', ''),
                'teams': f"{a.get('team1') or ''}–{a.get('team2') or ''}".strip('–'),
                'refs': focus, 'mentee': mentee, 'cocoaches': cocoaches}

    cpd = {'days': []}
    for d in sorted({a['day'] for a in apps}):
        slots = sorted({_ss(a['slot']) for a in apps if a['day'] == d})
        per = {}
        for cn in order:
            cell = {}
            for a in apps:
                if a['coach_name'] == cn and a['day'] == d:
                    cell.setdefault(_ss(a['slot']), []).append(obs_detail(a))
            if cell:
                # order each slot's observations by field, dedup identical
                for s in cell:
                    seen, out = set(), []
                    for o in sorted(cell[s], key=lambda x: x['field']):
                        k = (o['field'], o['label'])
                        if k not in seen:
                            seen.add(k); out.append(o)
                    cell[s] = out
                per[cn] = cell
        cpd['days'].append({'day': d, 'date': dates.get(d, ''), 'slots': slots,
                            'coaches': [{'name': cn, 'cells': per[cn]}
                                        for cn in order if cn in per]})

    # Full roster (in Coach-tab order). Each coach's page shows ONLY the live days
    # they are available on (director, 2026-07-20: "only include coaches on days they
    # are available"); a coach available on no live day gets an availability note
    # page instead. The note (live-day-scoped) explains any partial availability.
    from coaching_solver import (coach_available as _cav,
                                 coach_available_at as _cav_at)
    live_days = sorted({a['day'] for a in apps})
    # the time-objects for each live day's slots (to test slot-level availability)
    slot_times = {d: sorted({a['slot'] for a in apps if a['day'] == d})
                  for d in live_days}

    def _avail_note(c):
        av = [d for d in live_days if _cav(c, d)]
        out = [d for d in live_days if d not in av]
        parts = []
        if out:
            parts.append(
                f"Available Day{'s' if len(av) != 1 else ''} "
                f"{', '.join(map(str, av)) or 'none'} "
                f"(unavailable Day{'s' if len(out) != 1 else ''} "
                f"{', '.join(map(str, out))})")
        for dd, t in sorted((c.get('unavailable_before') or {}).items()):
            if dd in live_days:
                parts.append(f"Day {dd} out until {t.strftime('%H:%M')}")
        for dd, t in sorted((c.get('unavailable_after') or {}).items()):
            if dd in live_days:
                parts.append(f"Day {dd} out from {t.strftime('%H:%M')}")
        for dd, t in sorted((c.get('day_onsite_from') or {}).items()):
            if dd in live_days:
                parts.append(f"Day {dd} remote until {t.strftime('%H:%M')} (on-site after)")
        for dd, t in sorted((c.get('remote_from') or {}).items()):
            if dd in live_days:
                parts.append(f"Day {dd} on-site until {t.strftime('%H:%M')} (remote after)")
        rd = [d for d in sorted(c.get('remote_days') or []) if d in live_days]
        if rd:
            parts.append(f"remote all day Day{'s' if len(rd) != 1 else ''} "
                         f"{', '.join(map(str, rd))}")
        # A restricted-pitch coach only observes over video (limited feed).
        rp = c.get('restricted_pitches')
        if rp:
            parts.append(f"remote/video only, pitches {', '.join(map(str, rp))}")
        return "; ".join(parts)

    def _avail_slots(c):
        # per available day, the slot strings the coach is available for (slot-level:
        # honours 'out until/from HH:MM' windows) — Morgan is Day 2 morning only.
        m = {}
        for d in live_days:
            if not _cav(c, d):
                continue
            m[d] = [_ss(t) for t in slot_times.get(d, []) if _cav_at(c, d, t)]
        return m

    cpd['live_days'] = live_days
    cpd['ref_badge'] = ref_badge
    cpd['roster'] = [{'name': c['name'], 'avail': _avail_note(c),
                      'avail_days': [d for d in live_days if _cav(c, d)],
                      'avail_slots': _avail_slots(c)}
                     for c in data['coaches']]
    return wcd, cpd


def div_class(div):
    d = (div or '').upper()
    if d.startswith('W'):
        return 'w'
    if d.startswith('M'):
        return 'm'
    return 'x'


def act_class(label):
    if label.startswith('Ranking'):
        return 'a-rank'
    if label.startswith('Assessing'):
        return 'a-assess'
    if label.startswith('Mentoring'):
        return 'a-ment'
    return 'a-coach'


GRID_LABEL = {'Ranking': 'Rank', 'Coaching (upgrade)': 'Coach', 'Coaching': 'Coach',
              'Assessing (upgrade)': 'Assess', 'Mentoring': 'Mentor'}

BASE_CSS = """
* { box-sizing: border-box; }
body { font-family: 'Helvetica Neue', Arial, sans-serif; color:#1a1a1a; margin:0; }
h1 { font-size:20px; margin:0 0 2px 0; }
.sub { color:#666; font-size:12px; margin-bottom:14px; }
.daybar { background:#123b63; color:#fff; padding:8px 12px; border-radius:6px;
          font-size:15px; font-weight:700; margin:18px 0 10px 0; }
.daybar .date { float:right; font-weight:400; opacity:.85; }
.slotlabel { font-size:12px; font-weight:700; color:#123b63; letter-spacing:.4px;
             margin:12px 0 6px 2px; border-bottom:1px solid #d8dee6; padding-bottom:2px; }
"""


def wc_html(wc):
    css = BASE_CSS + """
@page { size:A4 landscape; margin:9mm; }
h1 { font-size:18px; }
.day { page-break-before:always; }
.day.nobreak { page-break-before:avoid; }
table { border-collapse:collapse; width:100%; table-layout:fixed; }
tr { break-inside:avoid; page-break-inside:avoid; }
th, td { border:1px solid #cfd6de; vertical-align:top; padding:0; }
th { background:#123b63; color:#fff; font-size:9px; padding:3px 2px; text-align:center; }
th.time, td.time { width:30px; }
td.time { background:#eef2f6; font-weight:700; text-align:center; font-size:11px;
          vertical-align:middle; }
.gm { padding:3px 4px; height:100%; }
.gm .teams { font-weight:700; font-size:9px; line-height:1.1; }
.gm .gt { font-size:7.5px; color:#555; }
.gm .nm { padding-top:2px; }
.gm .nm div { font-size:8.5px; padding:0.5px 0; line-height:1.15; }
.note { font-size:10px; color:#666; margin:2px 0 8px; }
"""
    p = [f"<html><head><meta charset='utf-8'><style>{css}</style></head><body>"]
    p.append("<h1>Water Carrier Roster — ETC26</h1>")
    p.append("<div class='note'>Three referees support each game.</div>")
    for i, day in enumerate(wc['days']):
        p.append(f"<div class='day{' nobreak' if i == 0 else ''}'>")
        p.append(f"<div class='daybar'>DAY {day['day']}"
                 f"<span class='date'>{html.escape(day['date'])}</span></div>")
        # columns = the pitches used that day; rows = time slots
        fields = sorted({g['field'] for g in day['games']})
        byslot = {}
        for g in day['games']:
            byslot.setdefault(g['slot'], {})[g['field']] = g
        p.append("<table><tr><th class='time'>Time</th>"
                 + "".join(f"<th>Field {f}</th>" for f in fields) + "</tr>")
        for slot in sorted(byslot):
            row = [f"<td class='time'>{html.escape(slot)}</td>"]
            for f in fields:
                g = byslot[slot].get(f)
                if not g:
                    row.append("<td></td>")
                    continue
                gt = f"{html.escape(g['division'])} {html.escape(g.get('game_type') or '')}".strip()
                teams = f"{html.escape(g['team1'] or '')} – {html.escape(g['team2'] or '')}"
                names = "".join(f"<div>{html.escape(n)}</div>" for n in g['carriers'])
                row.append(f"<td><div class='gm'>"
                           f"<div class='teams'>{teams}</div><div class='gt'>{gt}</div>"
                           f"<div class='nm'>{names}</div></div></td>")
            p.append("<tr>" + "".join(row) + "</tr>")
        p.append("</table>")
        p.append("</div>")
    p.append("</body></html>")
    return "".join(p)


def coach_grid_html(cp):
    css = BASE_CSS + """
@page { size:A4 landscape; margin:10mm; }
table { border-collapse:collapse; width:100%; font-size:9.5px; table-layout:fixed; }
th, td { border:1px solid #d0d7df; padding:2px 3px; vertical-align:top; }
th { background:#123b63; color:#fff; font-size:9px; }
td.time { background:#eef2f6; font-weight:700; white-space:nowrap; width:34px; text-align:center; }
.cell { display:block; border-radius:3px; padding:1px 2px; margin:1px 0; font-size:8.5px; }
.a-rank { background:#e2edfb; } .a-coach { background:#e3f4e6; }
.a-ment { background:#fbeede; } .a-assess { background:#eceef0; }
.f { font-weight:700; }
.legend { font-size:9px; margin:6px 0 0; }
.legend span { padding:1px 8px; border-radius:8px; margin-right:8px; }
"""
    p = [f"<html><head><meta charset='utf-8'><style>{css}</style></head><body>"]
    p.append("<h1>Coaches Plan — Overview Grid — ETC26</h1>")
    p.append("<div class='legend'>"
             "<span class='a-rank'>Ranking</span><span class='a-coach'>Coaching</span>"
             "<span class='a-ment'>Mentoring</span><span class='a-assess'>Assessing</span>"
             " &nbsp; F# = pitch number</div>")
    for day in cp['days']:
        names = [c['name'] for c in day['coaches']]
        p.append(f"<div class='daybar'>DAY {day['day']}"
                 f"<span class='date'>{html.escape(day['date'])}</span></div>")
        p.append("<table><tr><th class='time'>Time</th>"
                 + "".join(f"<th>{html.escape(n)}</th>" for n in names) + "</tr>")
        cmap = {c['name']: c['cells'] for c in day['coaches']}
        for slot in day['slots']:
            row = [f"<td class='time'>{html.escape(slot)}</td>"]
            for n in names:
                obs = cmap[n].get(slot, [])
                if not obs:
                    row.append("<td></td>")
                    continue
                cells = "".join(
                    f"<span class='cell {act_class(o['label'])}'>"
                    f"<span class='f'>F{o['field']}</span> "
                    f"{html.escape(GRID_LABEL.get(o['label'], o['label']))}</span>"
                    for o in obs)
                row.append(f"<td>{cells}</td>")
            p.append("<tr>" + "".join(row) + "</tr>")
        p.append("</table>")
    p.append("</body></html>")
    return "".join(p)


def coach_percoach_html(cp):
    css = BASE_CSS + """
@page { size:A4 landscape; margin:7mm; }
.coach { page-break-before:always; }
.coach.nobreak { page-break-before:avoid; }
.cname { font-size:19px; font-weight:800; color:#123b63; margin:0; display:inline-block; }
.chead { border-bottom:2px solid #123b63; margin-bottom:3px; padding-bottom:2px; }
.chead .role { color:#666; font-size:10px; margin-left:10px; }
.legend { font-size:8px; color:#555; margin:0 0 4px; }
.legend span { padding:1px 6px; border-radius:8px; margin-right:5px; }
.days { display:flex; gap:6px; align-items:flex-start; }
.daycol { flex:1; }
.dtitle { background:#123b63; color:#fff; font-size:10px; font-weight:700;
          padding:2px 6px; border-radius:4px; margin-bottom:2px; }
.dtitle .date { float:right; font-weight:400; opacity:.85; }
table { border-collapse:collapse; width:100%; font-size:8px; table-layout:fixed; }
th, td { border:1px solid #d5dbe2; padding:1px 3px; vertical-align:top; }
th { background:#eef2f6; font-size:7.5px; }
td.t { font-weight:700; white-space:nowrap; width:26px; text-align:center; vertical-align:middle; }
td.rest { color:#aab2bb; font-style:italic; }
.ob { padding:0.5px 0; line-height:1.15; }
.ob + .ob { border-top:1px dotted #e0e0e0; margin-top:1px; padding-top:1.5px; }
.ob .hd { font-weight:700; }
.tag { display:inline-block; padding:0 4px; border-radius:7px; font-size:7px; font-weight:700; }
.a-rank { background:#e2edfb; } .a-coach { background:#e3f4e6; }
.a-ment { background:#fbeede; } .a-assess { background:#eceef0; }
.refs { color:#333; }
.rb { color:#1663a8; font-weight:700; font-size:6.5px; white-space:nowrap; }
.rb .sen { color:#8a5a00; } .rb .upg { color:#0a7d3b; }
.cc { color:#7a4bbd; font-size:7px; margin-top:0.5px; }
"""
    css += """
.avail { font-size:10px; color:#833c00; background:#fdf1e3; border:1px solid #f0d6b8;
         border-radius:5px; padding:5px 8px; margin:2px 0 6px; }
.noobs { font-size:11px; color:#555; margin:6px 0; }
"""
    # date + slot list for each live day, and each coach's cells per day
    dayinfo = {day['day']: (day['date'], day['slots']) for day in cp['days']}
    cells_of = {}
    for day in cp['days']:
        for c in day['coaches']:
            cells_of.setdefault(c['name'], {})[day['day']] = c['cells']
    roster = cp.get('roster') or [{'name': n, 'avail': '',
                                   'avail_days': sorted(cells_of.get(n, {}))}
                                  for n in cells_of]
    avail_map = {r['name']: r['avail'] for r in roster}
    availdays_map = {r['name']: r.get('avail_days', []) for r in roster}
    availslots_map = {r['name']: r.get('avail_slots', {}) for r in roster}
    order = [r['name'] for r in roster]
    ref_badge = cp.get('ref_badge', {})

    def rb(nm):
        """Referee name + compact badge: L<level>, S = senior, ↑ = upgradeable."""
        b = ref_badge.get(nm)
        if not b or b.get('level') is None:
            return html.escape(nm)
        marks = [f"L{b['level']}"]
        if b.get('senior'):
            marks.append("<span class='sen'>S</span>")
        if b.get('upg'):
            marks.append("<span class='upg'>&#8593;</span>")
        return f"{html.escape(nm)} <span class='rb'>{' '.join(marks)}</span>"
    live_days = cp.get('live_days', [])
    live_txt = (", ".join(f"Day {d}" for d in live_days) if live_days else "the live days")
    p = [f"<html><head><meta charset='utf-8'><style>{css}</style></head><body>"]
    for i, name in enumerate(order):
        p.append(f"<div class='coach{' nobreak' if i == 0 else ''}'>")
        p.append(f"<div class='chead'><span class='cname'>{html.escape(name)}</span>"
                 "<span class='role'>Coaching schedule — ETC26</span></div>")
        note = avail_map.get(name, '')
        if note:
            p.append(f"<div class='avail'><b>Availability:</b> {html.escape(note)}</div>")
        ad = availdays_map.get(name, [])
        if not ad:
            # Available on no live day — show the availability page only.
            p.append(f"<div class='noobs'>Not available on the live tournament days "
                     f"({html.escape(live_txt)}); no coaching observations scheduled.</div>")
            p.append("</div>")
            continue
        p.append("<div class='legend'>"
                 "<span class='a-rank'>Ranking</span><span class='a-coach'>Coaching</span>"
                 "<span class='a-ment'>Mentoring</span><span class='a-assess'>Assessing</span>"
                 " &nbsp; referee badge: <b>L#</b> level · <b>S</b> senior · <b>&#8593;</b> upgradeable"
                 " &nbsp; <b>+ also on this game</b> = other coach(es) observing the same game</div>")
        p.append("<div class='days'>")
        for day in ad:                      # ONLY the days this coach is available
            date, _full_slots = dayinfo.get(day, ('', []))
            # ONLY the slots this coach is available for (slot-level: honours
            # 'out until/from HH:MM' windows) — Morgan shows Day 2 morning only.
            slots = availslots_map.get(name, {}).get(day, _full_slots)
            cells = cells_of.get(name, {}).get(day, {})
            p.append("<div class='daycol'>")
            p.append(f"<div class='dtitle'>DAY {day}<span class='date'>{html.escape(date)}</span></div>")
            p.append("<table><tr><th class='t'>Time</th><th>Pitch · game · referee(s)</th></tr>")
            for slot in slots:
                obs = cells.get(slot, [])
                if not obs:
                    p.append(f"<tr><td class='t'>{html.escape(slot)}</td>"
                             f"<td class='rest'>rest</td></tr>")
                    continue
                blocks = []
                for o in obs:
                    tag = f"<span class='tag {act_class(o['label'])}'>{html.escape(o['label'])}</span>"
                    game = f"F{o['field']}"
                    if o['teams']:
                        game += f" · {html.escape(o['division'])} {html.escape(o['teams'])}"
                    who = ", ".join(rb(r) for r in o['refs'])
                    if o.get('mentee'):
                        who = (f"mentoring <b>{html.escape(o['mentee'])}</b>"
                               + (f" · crew {who}" if who else ""))
                    # co-coaches on the SAME game (exclude a mentee already named)
                    others = [c for c in o.get('cocoaches', []) if c != o.get('mentee')]
                    cc = (f"<div class='cc'>+ also on this game: "
                          f"{', '.join(html.escape(c) for c in others)}</div>" if others else "")
                    blocks.append(f"<div class='ob'><div class='hd'>{game} &nbsp; {tag}</div>"
                                  f"<div class='refs'>{who}</div>{cc}</div>")
                p.append(f"<tr><td class='t'>{html.escape(slot)}</td><td>{''.join(blocks)}</td></tr>")
            p.append("</table></div>")
        p.append("</div></div>")
    p.append("</body></html>")
    return "".join(p)


def render(html_str, out_pdf, landscape=False):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page()
        pg.set_content(html_str, wait_until='networkidle')
        pg.pdf(path=out_pdf, landscape=landscape, print_background=True,
               prefer_css_page_size=True)
        b.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--input', required=True)
    ap.add_argument('--actuals-dir', default='actuals')
    ap.add_argument('--outdir', default='.')
    ap.add_argument('--day1', default='21/07/2026')
    a = ap.parse_args()
    from pypdf import PdfReader, PdfWriter
    wc, cp = build_data(a.input, a.actuals_dir, a.day1)
    td = tempfile.mkdtemp()
    render(wc_html(wc), os.path.join(td, 'wc.pdf'), landscape=True)
    render(coach_grid_html(cp), os.path.join(td, 'cg.pdf'), landscape=True)
    render(coach_percoach_html(cp), os.path.join(td, 'cpc.pdf'))
    import shutil
    shutil.copy(os.path.join(td, 'wc.pdf'),
                os.path.join(a.outdir, 'Water_Carrier_Roster_Printable_ETC26.pdf'))
    w = PdfWriter()
    for f in ('cg.pdf', 'cpc.pdf'):
        for pageobj in PdfReader(os.path.join(td, f)).pages:
            w.add_page(pageobj)
    with open(os.path.join(a.outdir, 'Coaches_Plan_Printable_ETC26.pdf'), 'wb') as fh:
        w.write(fh)
    print('Wrote Water_Carrier_Roster_Printable_ETC26.pdf and '
          'Coaches_Plan_Printable_ETC26.pdf')


if __name__ == '__main__':
    main()
