#!/usr/bin/env python3
"""Generate a fully SYNTHETIC sample event so you can try the pipeline end to end.

Every referee, coach and team below is invented. Nothing here comes from a real
tournament. Run from the repo root:

    python3 examples/make_sample_event.py            # writes examples/sample_event/
    cd scripts
    PYTHONHASHSEED=0 python3 build_all.py --input ../examples/sample_event/input_SAMPLE.xlsx

The workbook is built from assets/templates/AI_Input_TEMPLATE.xlsx with the
formula/IMPORTRANGE cells replaced by plain values (an export of a real AI Input
Google Sheet looks the same to the loader: values only).
"""
import csv, json, os, random, shutil
from datetime import time
import openpyxl

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(HERE, "sample_event")
TEMPLATE = os.path.join(ROOT, "assets", "templates", "AI_Input_TEMPLATE.xlsx")

rng = random.Random(26)

SURNAMES = """ACRE BALLARD CORRIGAN DELANEY ELBOURNE FARNSWORTH GALLOWAY HADLEY IRWIN JOLLIFFE
KEMBLE LOCKHART MANSELL NORTHCOTT ORCHARD PRYCE QUAYLE RAMSDEN SALTER THWAITE UNSWORTH
VICKERS WAINFLEET YEOMAN ASHCROFT BECKWITH CLAYBORNE DANBY EMBLETON FELLOWES GILMOUR
HESKETH INSKIP JUDD KNIGHTLEY LAVERY MAPPLEBECK NAYLOR OAKLEY PENHALIGON REDFERN
SOMERVILLE TALBOT UPWOOD VERITY WHITBREAD YELLAND ARNCLIFFE BRAMHALL CRESSWELL DORSET
EVERARD FAIRCLOUGH GRIMSHAW HOLLIS""".split()
FIRSTS = """Quin Bailey Cameron Dana Eden Frankie Glenn Harley Jamie Kerry Logan Max Nat Oakley
Parker Reese Sam Tegan Rowe Skyler Ash Billie Charlie Drew Elliot Finn Gabe Hayden
Jesse Kendall Leigh Marley Noa Ollie Peyton Riley Shay Toni Val Wynn Arden Blair Corey
Darcy Emerson Flynn Gale Hollis Indy Jody Kai Lane Morgan Nico Perry Rory""".split()

DAYS = 3
FIELDS = 6
SLOTS = [time(8, 30), time(9, 20), time(10, 10), time(11, 0), time(11, 50),
         time(13, 30), time(14, 20)]
DIVISIONS = ["M20", "W20", "X20", "G18", "B15", "X18"]
NATIONS = ["England", "France", "Wales", "Scotland", "Ireland", "Germany",
           "Netherlands", "Belgium"]
DIV_BASE = {"M20": 80, "W20": 70, "X20": 65, "G18": 45, "X18": 40, "B15": 35}
POINTS = {1: 5, 2: 10, 3: 15, 4: 20, 5: 25}


def make_referees(n=54):
    refs = []
    levels = [5] * 8 + [4] * 10 + [3] * 12 + [2] * 16 + [1] * 8
    for i in range(n):
        lvl = levels[i % len(levels)]
        senior = rng.random() < 0.3
        upgrade = lvl in (1, 2, 3, 4) and rng.random() < 0.3
        badge = f"{lvl}{'S' if senior else ''}{'*' if upgrade else ''}"
        name = f"{SURNAMES[i]}, {FIRSTS[i]}"
        avail = {d: "Yes" for d in range(1, DAYS + 1)}
        if i % 11 == 0:
            avail[3] = "No"          # a few part-tournament refs
        score = POINTS[lvl] + (0 if senior else 2) + (3 if upgrade else 0)
        refs.append(dict(display=f"{badge} - {name}", name=name, level=lvl,
                         upgrade="Yes" if upgrade else "", senior="S" if senior else "",
                         avail=avail, score=score,
                         rank={d: ("Yes" if lvl >= 4 else "") for d in (1, 2)}))
    return refs


COACHES = [
    # name, level, initials, panel chair, developing, ranking, upgrade voting, focus
    ("Avery",  5, "AV", "Yes", "",    "Yes", "Yes", ["Ranking", "L2 Upgrades"]),
    ("Emery",  5, "EM", "",    "",    "",    "Yes", ["L2 Upgrades", "Coaching"]),
    ("Finley", 4, "FI", "",    "",    "",    "Yes", ["Coaching", "L2 Upgrades"]),
    ("Gray",   3, "GR", "",    "Yes", "",    "",    ["Coaching", "Coaching"]),
    ("Harper", 2, "HA", "",    "Yes", "",    "",    ["Coaching", "Coaching"]),
]


def clear_rows(ws, first_row):
    for row in ws.iter_rows(min_row=first_row, max_row=ws.max_row):
        for c in row:
            c.value = None


def headers(ws, row):
    return {str(c.value).strip(): c.column for c in ws[row] if c.value is not None}


def main():
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, "input_SAMPLE.xlsx")
    shutil.copy(TEMPLATE, path)
    wb = openpyxl.load_workbook(path)

    # Referee tab (header row 2)
    ws = wb["Referee"]
    clear_rows(ws, 3)
    h = headers(ws, 2)
    refs = make_referees()
    for i, r in enumerate(refs, start=3):
        ws.cell(i, h["Total Score"], r["score"])
        ws.cell(i, h["Referee"], r["display"])
        ws.cell(i, h["Badge Level"], r["level"])
        ws.cell(i, h["Upgrade Status"], r["upgrade"])
        ws.cell(i, h["Senior (S)"], r["senior"])
        for d, v in r["avail"].items():
            ws.cell(i, h[f"Day {d}"], v)
        for d, v in r["rank"].items():
            ws.cell(i, h[f"Rank Day {d}"], v)
        ws.cell(i, h["Base Score"], POINTS[r["level"]])

    # Coach tab (header row 1)
    ws = wb["Coach"]
    clear_rows(ws, 2)
    h = headers(ws, 1)
    for i, (name, lvl, ini, chair, dev, rank, vote, focus) in enumerate(COACHES, start=2):
        ws.cell(i, h["Coach"], name); ws.cell(i, h["Level"], lvl)
        ws.cell(i, h["Initials"], ini); ws.cell(i, h["Panel Chair"], chair)
        ws.cell(i, h["Developing"], dev); ws.cell(i, h["Ranking"], rank)
        ws.cell(i, h["Upgrade Voting"], vote)
        for d in range(1, DAYS + 1):
            ws.cell(i, h[f"Day {d} - Focus 1"], focus[0])
            ws.cell(i, h[f"Day {d} - Focus 2"], focus[1])

    # Games Day N (header row 4)
    for d in range(1, 6):
        ws = wb[f"Games Day {d}"]
        clear_rows(ws, 5)
        if d > DAYS:
            continue
        h = headers(ws, 4)
        row = 5
        for s in SLOTS:
            for f in range(1, FIELDS + 1):
                div = DIVISIONS[(f - 1 + SLOTS.index(s)) % len(DIVISIONS)]
                t1, t2 = rng.sample(NATIONS, 2)
                gtype = "Pool" if d < 3 else ("Semi Final" if s >= time(13, 30) else "Pool")
                total = DIV_BASE[div] + (10 if gtype == "Semi Final" else 0) + rng.randint(-5, 5)
                ws.cell(row, h["Game Total"], total)
                ws.cell(row, h["Slot"], s)
                ws.cell(row, h["Field"], f)
                ws.cell(row, h["Division"], div)
                ws.cell(row, h["Game type"], gtype)
                ws.cell(row, h["Team 1"], f"{t1} {div}")
                ws.cell(row, h["Team 2"], f"{t2} {div}")
                row += 1

    # Ref Unavailable Games / Conflicts: point the examples at sample refs
    ws = wb["Ref Unavailable Games"]
    ws["A2"], ws["B2"], ws["C2"] = refs[0]["display"], 1, "13:30, 14:20"
    ws["A3"], ws["B3"], ws["C3"] = refs[20]["display"], 2, "08:30, 09:20"
    ws = wb["Conflicts of Interest"]
    ws["A2"], ws["C2"] = refs[5]["name"], "B15/WAL"
    ws["A3"], ws["C3"] = refs[9]["name"], "B15/ENG"

    # Scheduler Settings: nothing locked in a fresh event
    ws = wb["Scheduler Settings"]
    for row in ws.iter_rows():
        if row[0].value == "Lock completed days":
            row[1].value = None

    wb.save(path)

    # Cooper run responses (synthetic distances)
    with open(os.path.join(OUT, "fitness_source.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Timestamp", "Full Name", "What was you result in Metres?",
                    "Gender", "Open / Senior /Junior - Badge Holder"])
        for r in refs[:40]:
            sur, first = r["name"].split(", ")
            w.writerow(["01/07/2026 09:00:00", f"{first} {sur.title()}",
                        rng.randint(1900, 2900), "", "Senior" if r["senior"] else "Open"])

    # tournament.json with placeholder ids (live writes need real ones)
    shutil.copy(os.path.join(ROOT, "assets", "config", "tournament.example.json"),
                os.path.join(OUT, "tournament.json"))
    print(f"Wrote {path} ({len(refs)} referees, {len(COACHES)} coaches, "
          f"{DAYS} days x {len(SLOTS)} slots x {FIELDS} fields)")


if __name__ == "__main__":
    main()
