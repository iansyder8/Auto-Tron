"""
gen_water_write.py — turn the Water-Carrier roster workbook (built by
build_all.py) into an Apps Script that writes carriers into the live
"Water Carrier Online" Google Sheet, validated against that sheet's own
referee dropdown list so nothing is rejected on write.

Why a separate step: the live water sheet has LIST data-validation on every
carrier cell (Referees!$B$3:$B$123, values like "# First Last"). Writing any
string that isn't EXACTLY in that list throws
"The data that you entered in cell B7 violates the data validation rules".
So we (1) export the live sheet, (2) read its allowed list, (3) map every
roster name onto an allowed value, and (4) refuse to emit the script if any
name is unmapped. Never ship a payload with nulls.

Sheet layout (per Day-N tab): row 3 = first slot; 6-row blocks per slot
(row = time + games, 3 crew rows via IMPORTRANGE, then the TWO carrier rows);
carrier rows for slot k are 7+6k and 8+6k; column = field + 1.

Usage:
    python3 gen_water_write.py --roster Water_Carrier_Roster_EVENT.xlsx \
        --live-export water_target.xlsx --day 3 [--day 2 ...] \
        --out water_write.gs [--exclude-game-type "Gold Medal" --input INPUT.xlsx]
    --exclude-game-type skips carriers on those games (director: no carriers on
    Gold Medal finals); needs --input to know each game's type.
"""
import argparse
import json
import os
import re
import sys
import unicodedata

import openpyxl

sys.path.insert(0, os.path.dirname(__file__))


def _fold(s):
    s = unicodedata.normalize("NFKD", str(s))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", s)).strip()


def _split_carriers(cell):
    """'2 - REDMAYNE, Gus, 1 - OKAFORO, Tunde' -> ['2 - REDMAYNE, Gus', '1 - OKAFORO, Tunde']"""
    toks = [t.strip() for t in str(cell).split(",")]
    out, cur = [], []
    for t in toks:
        if " - " in t and cur:
            out.append(", ".join(cur)); cur = [t]
        else:
            cur.append(t)
    if cur:
        out.append(", ".join(cur))
    return out


def allowed_list(live_xlsx, sheet="Referees", col=2, first=3, last=123):
    ws = openpyxl.load_workbook(live_xlsx, data_only=True)[sheet]
    return [str(ws.cell(r, col).value).strip() for r in range(first, last + 1)
            if ws.cell(r, col).value not in (None, "")]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--roster", required=True)
    ap.add_argument("--live-export", required=True,
                    help="xlsx export of the live Water Carrier Online sheet (fresh!)")
    ap.add_argument("--day", type=int, action="append", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--exclude-game-type", action="append", default=[])
    ap.add_argument("--input", default=None, help="input workbook (for game types)")
    ap.add_argument("--water-file-id", default=None,
                    help="Drive id of the live water sheet (else tournament.json)")
    a = ap.parse_args()

    water_id = a.water_file_id
    if not water_id:
        from live_write import load_tournament_config
        cfg = load_tournament_config(a.input)
        water_id = cfg.get("water_file_id")
    if not water_id:
        sys.exit("!! No water_file_id — pass --water-file-id or set it in tournament.json")

    allowed = allowed_list(a.live_export)
    by_fold = {frozenset(_fold(x.lstrip("#").strip()).split()): x for x in allowed}

    def to_allowed(name):
        t = frozenset(_fold(name).split())
        if t in by_fold:
            return by_fold[t]
        c = [(k, v) for k, v in by_fold.items() if t <= k or k <= t]
        return c[0][1] if len(c) == 1 else None

    excluded = set()
    if a.exclude_game_type:
        if not a.input:
            sys.exit("--exclude-game-type needs --input")
        from load_data import load_all
        import io, contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            data = load_all(a.input)
        want = {x.strip().lower() for x in a.exclude_game_type}
        for d, gs in data["games"].items():
            for g in gs:
                if str(g.get("game_type") or "").strip().lower() in want:
                    excluded.add((d, str(g["slot"])[:5], int(g["field"])))

    live = openpyxl.load_workbook(a.live_export, data_only=True)
    rwb = openpyxl.load_workbook(a.roster, data_only=True)
    payload, unmapped, first_slot = {}, [], {}
    for day in a.day:
        ws = rwb[f"Water Carriers Day {day}"]
        rows = list(ws.iter_rows(values_only=True))[1:]
        slots = []
        for r in rows:
            if r[0] and str(r[0]) not in slots:
                slots.append(str(r[0]))
        first_slot[day] = slots[0]
        # sanity: live tab row 3 must be that first slot
        lv = live[f"Day {day}"].cell(3, 1).value
        lv = lv.strftime("%H:%M") if hasattr(lv, "strftime") else str(lv)[:5]
        if lv != slots[0]:
            sys.exit(f"!! Day {day}: live tab row 3 = {lv!r} but roster first slot = "
                     f"{slots[0]!r} — layout mismatch, aborting")
        cells, skipped = [], 0
        for r in rows:
            if not r[0]:
                continue
            slot = str(r[0]); field = int(re.sub(r"\D", "", str(r[1])))
            if (day, slot, field) in excluded:
                skipped += 1
                continue
            k = slots.index(slot)
            cs = _split_carriers(r[5])
            if len(cs) != 2:
                print(f"  ! Day {day} {slot} F{field}: expected 2 carriers, got {cs}")
            for i, c in enumerate(cs[:2]):
                nm = re.sub(r"^[^-]*-\s*", "", c).strip()
                v = to_allowed(nm)
                if v is None:
                    unmapped.append((day, slot, field, nm))
                cells.append([7 + 6 * k + i, field + 1, v])
        payload[str(day)] = cells
        print(f"Day {day}: {len(cells)} carrier cell(s)"
              + (f", {skipped} game(s) excluded" if skipped else ""))

    if unmapped:
        print("!! UNMAPPED names (not in the live sheet's Referees list) — fix before shipping:")
        for u in unmapped:
            print("   ", u)
        sys.exit(2)
    if any(c[2] is None for cs in payload.values() for c in cs):
        sys.exit("!! null values in payload — refusing to write")

    guard = "; ".join(f'"{d}": "{first_slot[int(d)]}"' for d in payload)
    gs = f'''/**
 * WATER-CARRIER write — generated by gen_water_write.py.
 * Days: {sorted(payload)}. Paste over the WaterCarriers script file (NOT the
 * referee live-write file), run waterWriteAll(). Every value below is already
 * validated against the live sheet's Referees dropdown list.
 */
var DRY_RUN = false;
var WATER_FILE_ID = {json.dumps(water_id)};
var FIRST_SLOT = {{{guard}}};   // row-3 layout guard per day
var WATER_DATA = {json.dumps(payload)};

function waterWriteAll() {{
  var ss = SpreadsheetApp.openById(WATER_FILE_ID);
  var total = 0;
  for (var day in WATER_DATA) {{
    var sh = ss.getSheetByName("Day " + day);
    if (!sh) {{ Logger.log("!! missing tab Day " + day); continue; }}
    var t0 = String(sh.getRange(3, 1).getDisplayValue()).slice(0, 5);
    if (t0 !== FIRST_SLOT[day]) {{ throw new Error("Day " + day + ": layout changed (row 3 = " + t0 + ") - aborting."); }}
    var cells = WATER_DATA[day];
    Logger.log("Day " + day + ": " + cells.length + " carrier cell(s)");
    if (!DRY_RUN) {{ for (var i = 0; i < cells.length; i++) {{ sh.getRange(cells[i][0], cells[i][1]).setValue(cells[i][2]); total++; }} }}
  }}
  Logger.log(DRY_RUN ? "DRY RUN complete." : "WATER WRITE COMPLETE - " + total + " cell(s).");
}}
'''
    open(a.out, "w").write(gs)
    print(f"Wrote {a.out} — {sum(len(v) for v in payload.values())} cells, 0 unmapped.")


if __name__ == "__main__":
    main()
