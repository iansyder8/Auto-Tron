"""
diff_inputs.py — "what changed since last build?" in the director's terms.

Compares two AI Input workbooks (old = the one the last build used, new = the
fresh export) at the LOADED level — settings (lock days!), panel add/remove,
per-referee fields (scores, caps, upgrade flag, gold-medal team, availability),
games (fixture/total/type), unavailable-slot rows — and optionally two
condition reports and two Cooper CSVs. Print this to the director BEFORE the
build results; a rerun that shows nothing here should produce a byte-identical
.gs (md5 it).

Usage:
    python3 diff_inputs.py OLD.xlsx NEW.xlsx [--condition OLD.xlsx NEW.xlsx] [--cooper OLD.csv NEW.csv]
"""
import argparse
import contextlib
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _load(p):
    from load_data import load_all
    with contextlib.redirect_stdout(io.StringIO()):
        return load_all(p)


def _gkey(d):
    out = {}
    for day, gs in d["games"].items():
        for g in gs:
            out[(day, str(g.get("slot"))[:5], g.get("field"))] = (
                g.get("division"), g.get("team1"), g.get("team2"),
                g.get("game_total"), g.get("game_type"))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("old"); ap.add_argument("new")
    ap.add_argument("--condition", nargs=2)
    ap.add_argument("--cooper", nargs=2)
    a = ap.parse_args()
    o, n = _load(a.old), _load(a.new)

    print("=== SETTINGS ===")
    ch = False
    for k in sorted(set(o["settings"]) | set(n["settings"])):
        if o["settings"].get(k) != n["settings"].get(k):
            print(f"  {k}: {o['settings'].get(k)} -> {n['settings'].get(k)}"); ch = True
    if not ch: print("  (no change)")
    print(f"held days: {o.get('held_days')} -> {n.get('held_days')}")

    po = {r["display"] for r in o["referees"]}; pn = {r["display"] for r in n["referees"]}
    print(f"=== PANEL {len(po)} -> {len(pn)} ===")
    for d in sorted(pn - po): print("  + ", d)
    for d in sorted(po - pn): print("  - ", d)
    ro = {r["display"]: r for r in o["referees"]}; rn = {r["display"]: r for r in n["referees"]}
    print("=== REFEREE FIELDS ===")
    nd = 0
    for d in sorted(po & pn):
        for k in sorted(set(ro[d]) | set(rn[d])):
            va, vb = ro[d].get(k), rn[d].get(k)
            if isinstance(va, set) or isinstance(vb, set):
                va, vb = sorted(va or []), sorted(vb or [])
            if str(va) != str(vb):
                print(f"  {d} | {k}: {va} -> {vb}"); nd += 1
    if not nd: print("  (no change)")

    go, gn = _gkey(o), _gkey(n)
    gd = [(k, go.get(k), gn.get(k)) for k in sorted(set(go) | set(gn), key=str) if go.get(k) != gn.get(k)]
    print(f"=== GAMES: {len(gd)} diff(s) ===")
    for k, x, y in gd[:60]:
        print(f"  D{k[0]} {k[1]} F{k[2]}: {x} -> {y}")

    if a.condition:
        from condition import read_condition_report
        co = {tuple(sorted(r.items())) for r in read_condition_report(a.condition[0])}
        cn = {tuple(sorted(r.items())) for r in read_condition_report(a.condition[1])}
        print(f"=== CONDITION: {len(co)} -> {len(cn)} records ===")
        for r in sorted(cn - co, key=lambda t: (dict(t)["day"], dict(t)["name_raw"])):
            d = dict(r)
            if d["status"].lower() != "fit" or d["detail"]:
                print(f"  + D{d['day']} {d['name_raw']}: {d['status']} — {d['detail']}")
        plain = sum(1 for r in cn - co if dict(r)["status"].lower() == "fit" and not dict(r)["detail"])
        if plain: print(f"  (+{plain} plain 'Fit' rows)")
        for r in co - cn: print("  - REMOVED", dict(r))

    if a.cooper:
        ol = open(a.cooper[0], encoding="utf-8").read().replace("\r", "").strip().splitlines()
        nl = open(a.cooper[1], encoding="utf-8").read().replace("\r", "").strip().splitlines()
        print(f"=== COOPER: {len(ol)-1} -> {len(nl)-1} rows ===")
        for line in nl:
            if line not in ol: print("  +", line)
        for line in ol:
            if line not in nl: print("  -", line)


if __name__ == "__main__":
    main()
