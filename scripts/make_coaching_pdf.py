"""
make_coaching_pdf.py — one-coach-per-page coaching allocation PDF for a day.

Format agreed with the director (EYTC26): referee level AFTER the name ("ROWNTREE,
Ines (4S)"), "(½)" on half-game splits, bold = watch specifically,
[CAS] = L2 upgrade candidate, [R] = rankable (ranking coach only), an
"Also on pitch: …" line whenever another coach observes the same pitch-slot,
a "Slots off" summary under the coach name and greyed "time slot off" rows so
the timeline reads as the full day. First/2nd-look tags are computed from
every earlier observation in the plan (locked-day actuals included).

Usage (run from the folder holding the build outputs):
    python3 make_coaching_pdf.py DAY "TITLE" "BUILD NOTE" out.pdf \
        [--input INPUT.xlsx] [--event EVENT] [--ranking-coach Avery]
Reads <stem>_coaching_plan.json + the workbook beside it.
"""
import json, re, sys, os, argparse
from collections import defaultdict
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, PageBreak
ap = argparse.ArgumentParser()
ap.add_argument("day", type=int); ap.add_argument("title"); ap.add_argument("build"); ap.add_argument("out")
ap.add_argument("--stem", default="Match_Referee_Assignments_With_Coaching_Plan")
ap.add_argument("--input", default=None, help="input workbook, to derive the rankable set")
ap.add_argument("--event", default=None)
ap.add_argument("--ranking-coach", default="Avery")
ap.add_argument("--coach-order", default="", help="comma list; others appended alphabetically")
A = ap.parse_args()
DAY, TITLE, BUILD, OUT = A.day, A.title, A.build, A.out
plan = json.load(open(f'{A.stem}_coaching_plan.json'))
rankable = set()
if A.input:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        from load_data import load_all
        _d = load_all(A.input)
    rankable = {r["display"] for r in _d["referees"] if r.get("rankable")}
EVENT = A.event
if not EVENT:
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from live_write import load_tournament_config, EVENT_NAME
        load_tournament_config(A.input); import live_write as _lw; EVENT = _lw.EVENT_NAME
    except Exception:
        EVENT = "Tournament"
RANKING_COACH = A.ranking_coach
import openpyxl
wb = openpyxl.load_workbook(f'{A.stem}.xlsx', data_only=True, read_only=True)
ALL_SLOTS = sorted({str(r[1])[:5] for r in list(wb['Assignment Detail'].iter_rows(values_only=True))[1:] if r[0]==DAY})
def canon(d): return re.sub(r'^[^-]*-\s*','',str(d)).strip()
def level(d):
    m = re.match(r'^([^-]+)-', str(d)); return m.group(1).strip() if m else ''
def name_first(d): lv=level(d); return f"{canon(d)} ({lv})" if lv else canon(d)
def is_cas(d): return level(d) in ('2*','2S*','SA2*')
SO = lambda s:(int(s[:2]),int(s[3:5]))
obs_sorted = sorted(plan, key=lambda a:(a['day'],SO(a['slot']),a['field']))
seen_ct = defaultdict(lambda: defaultdict(int)); look_num={}
for a in obs_sorted:
    look_num[id(a)] = {canon(rd): seen_ct[a['coach']][canon(rd)]+1 for rd in a['refs']}
    for rd in a['refs']: seen_ct[a['coach']][canon(rd)] += 1
share = defaultdict(list)
for a in plan: share[(a['day'],a['slot'],a['field'])].append(a['coach'])
def ordinal(n): return {1:'first',2:'2nd',3:'3rd'}.get(n,f'{n}th')
def esc(s): return s.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
st = {'title':ParagraphStyle('t',fontName='Helvetica-Bold',fontSize=15,spaceAfter=2),
 'sub':ParagraphStyle('s',fontName='Helvetica',fontSize=7.6,textColor=colors.HexColor('#444444'),spaceAfter=6),
 'coach':ParagraphStyle('c',fontName='Helvetica-Bold',fontSize=13,spaceBefore=2,spaceAfter=1,textColor=colors.HexColor('#0f2f55')),
 'coachsub':ParagraphStyle('cs',fontName='Helvetica',fontSize=8.4,textColor=colors.HexColor('#444444'),spaceAfter=5),
 'cell':ParagraphStyle('ce',fontName='Helvetica',fontSize=7.8,leading=9.6),
 'off':ParagraphStyle('off',fontName='Helvetica-Oblique',fontSize=7.8,leading=9.6,textColor=colors.HexColor('#8a8f98'))}
_all = sorted({a['coach'] for a in plan if a['day']==DAY})
order = [c for c in A.coach_order.split(',') if c] + [c for c in _all if c not in A.coach_order.split(',')]
dd = [a for a in plan if a['day']==DAY]
story=[]; first=True
for cname in order:
    mine = sorted((a for a in dd if a['coach']==cname), key=lambda a:(SO(a['slot']),a['field']))
    if not mine: continue
    if not first: story.append(PageBreak())
    first=False
    nsplit = len({a['slot'] for a in mine if a['half']})
    off = [s for s in ALL_SLOTS if s not in {a['slot'] for a in mine}]
    story.append(Paragraph(f'{EVENT} — Coaching Allocation · {TITLE}', st['title']))
    story.append(Paragraph(f'{BUILD} · referee level after name · (½) = half-game split across two pitches · '
        '<b>bold ref</b> = watch specifically · [CAS] = 2*/2S* upgrade candidate · [R] = rankable (ranking coach) · '
        '<b>“Also on pitch”</b> = another coach observes the same pitch that slot · TBC = teams not yet known.', st['sub']))
    story.append(Paragraph(f'{cname} — {len(mine)} observation(s)' + (f', {nsplit} split slot(s)' if nsplit else ''), st['coach']))
    story.append(Paragraph(f'<b>Slots off:</b> {", ".join(off) if off else "none — full day"} ({len(off)} of {len(ALL_SLOTS)})', st['coachsub']))
    rows=[[Paragraph('<b>Time</b>',st['cell']),Paragraph('<b>Game</b>',st['cell']),Paragraph('<b>Referees on game</b>',st['cell']),Paragraph('<b>What is needed</b>',st['cell'])]]
    offi=[]
    for slot in ALL_SLOTS:
        so = [a for a in mine if a['slot']==slot]
        if not so:
            offi.append(len(rows)); rows.append([Paragraph(slot,st['off']),Paragraph('— time slot off —',st['off']),Paragraph('',st['off']),Paragraph('',st['off'])]); continue
        for a in so:
            looks=look_num[id(a)]; cas=[rd for rd in a['refs'] if is_cas(rd)]
            rk=[rd for rd in a['refs'] if rd in rankable] if cname==RANKING_COACH else []
            watch=set(); need=[]; p=a['purpose']
            if cname==RANKING_COACH and rk:
                firsts=[canon(rd) for rd in rk if looks[canon(rd)]==1]
                need.append('<b>RANK:</b> '+', '.join(canon(r) for r in rk)+(f" (first look: {', '.join(firsts)})" if firsts else ' (all seen before)')); watch.update(rk)
            if p=='Assessing':
                if cas:
                    bl=defaultdict(list)
                    for rd in cas: bl[ordinal(looks[canon(rd)])].append(canon(rd))
                    need.append('<b>UPGRADE</b> — '+'; '.join(f"{lk} look: {', '.join(ns)}" for lk,ns in bl.items())); watch.update(cas)
                elif not need: need.append('Assess the game (general observation)')
            elif p=='Working with other coaches':
                o=sorted(set(share[(DAY,a['slot'],a['field'])])-{cname}); need.append('<b>MENTORING</b> alongside '+(', '.join(o) if o else 'assigned coach'))
            elif p in ('Coaching','Developing'):
                need.append('Coach the game (general observation)')
                if cas: need.append('upgrade candidates on game: '+', '.join(canon(r) for r in cas)); watch.update(cas)
            o=sorted(set(share[(DAY,a['slot'],a['field'])])-{cname})
            t1=a['team1'] or 'TBC'; t2=a['team2'] or 'TBC'
            g=f"P{a['field']} {a['division']} {t1}–{t2}"+(' (½)' if a['half'] else '')
            gp=[esc(g)]+([f"<b>Also on pitch: {esc(', '.join(o))}</b>"] if o else [])
            rp=[]
            for rd in a['refs']:
                s=esc(name_first(rd))+esc((' [CAS]' if is_cas(rd) else '')+(' [R]' if cname==RANKING_COACH and rd in rankable else ''))
                if rd in watch: s=f'<b>{s}</b>'
                rp.append(s)
            rows.append([Paragraph(a['slot'],st['cell']),Paragraph('<br/>'.join(gp),st['cell']),Paragraph(', '.join(rp),st['cell']),Paragraph('<br/>'.join(need) if need else '—',st['cell'])])
    t=Table(rows,colWidths=[13*mm,42*mm,68*mm,60*mm],repeatRows=1)
    ts=[('GRID',(0,0),(-1,-1),0.4,colors.HexColor('#b9c4d4')),('BACKGROUND',(0,0),(-1,0),colors.HexColor('#e4ebf5')),('VALIGN',(0,0),(-1,-1),'TOP'),
        ('LEFTPADDING',(0,0),(-1,-1),3),('RIGHTPADDING',(0,0),(-1,-1),3),('TOPPADDING',(0,0),(-1,-1),2),('BOTTOMPADDING',(0,0),(-1,-1),2)]
    for i in offi: ts += [('BACKGROUND',(0,i),(-1,i),colors.HexColor('#eeeff2')),('SPAN',(1,i),(3,i))]
    t.setStyle(TableStyle(ts)); story.append(t)
SimpleDocTemplate(OUT,pagesize=A4,leftMargin=12*mm,rightMargin=12*mm,topMargin=10*mm,bottomMargin=10*mm).build(story)
print('built', OUT)
