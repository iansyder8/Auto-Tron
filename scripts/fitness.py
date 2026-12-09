"""
Fitness (Cooper Run) — read live results and compute each referee's Fitness Bonus,
so the build never depends on the AI Input sheet's IMPORTRANGE cache being fresh.

Pipeline flow (see load_data.apply_fitness):
  * A CSV/markdown export of the "Cooper Run Score results (Responses)" sheet is
    saved beside the input as ``fitness_source.csv`` (refreshed each build).
  * We dedupe by referee (keep the MOST RECENT submission), match each submitter to
    a canonical Referee-tab name, and compute a linear min-max FITNESS BONUS in
    [1, 6] over the matched referees' distances:  1 + 5*(d-min)/(max-min).
    (Exactly the scale the sheet used: min distance -> 1.0, max -> 6.0.)
  * load_data then substitutes this fresh bonus for the (possibly stale) sheet
    Fitness Bonus inside each ref's total_score.

Name matching is order-independent, accent-folded and token-based, with a small
alias table for the handful of names that don't share tokens with the ref list.
Anything unmatched is returned so the caller can warn (never silently dropped).
"""

import csv
import os
import re
import unicodedata
from datetime import datetime

# Cooper-form spelling  ->  canonical Referee-tab name ("SURNAME, First").
# Only needed where the two share too few tokens for the fuzzy matcher.
NAME_ALIASES = {
    # Add your own event's entries here, e.g.:
    # "jo vdb":   "VAN DER BERG, Johanna",
}

# Submitters who are NOT on the referee list — expected, don't warn about these.
KNOWN_NON_REFS = set()   # e.g. {"first last"} for coaches/panel who also ran the test


def _fold(s):
    """lowercase, strip accents, drop punctuation -> space, collapse spaces."""
    s = unicodedata.normalize("NFKD", str(s))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _tokens(s):
    return set(_fold(s).split())


def _canon_of(display):
    """Referee display "3S - PICKERING, Farah" -> "PICKERING, Farah"."""
    return re.sub(r"^[^-]*-\s*", "", str(display)).strip()


def _parse_dist(v):
    s = str(v).strip()
    if not s:
        return None
    # European submissions use a comma decimal separator (e.g. "2,77" -> 2.77).
    # Safe here: Cooper-Run distances are ~1-4 km, so a comma is always decimal,
    # never a thousands separator. Without this the row parses as None and the
    # ref silently drops to a base-only score.
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _parse_ts(v):
    v = str(v).strip()
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(v, fmt)
        except ValueError:
            continue
    return datetime.min  # undated (e.g. hand-entered) sorts oldest


def _dist_col(header, default=3):
    """Index of the distance column, detected from the header row.

    Cooper forms differ between events: the ETC26 form had distance in column D
    (index 3); the EYTC26 form asks "What was you result in Metres?" in column C
    (index 2). Detect by header keywords so a raw sheet export works for either;
    fall back to the historical index 3 if no header matches (e.g. headerless
    hand-made files)."""
    if not header:
        return default
    for i, h in enumerate(header):
        hl = str(h).lower()
        if any(k in hl for k in ("metre", "meter", "result", "distance", "km")):
            return i
    return default


def read_fitness_source(path):
    """Return list of {name_raw, dist, ts} from a Cooper Run CSV or markdown export."""
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        sample = fh.read()
    if "|" in sample and sample.lstrip().startswith("|"):
        # markdown table export
        di = 3
        for line in sample.splitlines():
            if not line.strip().startswith("|"):
                continue
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) < 4:
                continue
            if cells[0].lower() in ("", "timestamp") or set(cells[0]) <= {":", "-"}:
                if cells[0].lower() == "timestamp":
                    di = _dist_col(cells)
                continue
            rows.append({"name_raw": cells[1], "dist": _parse_dist(cells[di]),
                         "ts": _parse_ts(cells[0])})
    else:
        rd = csv.reader(sample.splitlines())
        header = next(rd, None)
        di = _dist_col(header)
        for c in rd:
            if len(c) <= max(1, di) or not c[1].strip():
                continue
            rows.append({"name_raw": c[1], "dist": _parse_dist(c[di]),
                         "ts": _parse_ts(c[0])})
    return [r for r in rows if r["dist"] is not None]


def _match(name_raw, ref_by_tokens, ref_surname_tokens, canon_fold_to_actual=None):
    """Best canonical ref name for a Cooper submitter, or None.

    Any name returned is guaranteed to be a real ref canonical (a key in the ref
    list). An alias target is resolved through accent/spelling folding so a later
    tweak to the ref-tab spelling (e.g. LEDGARD -> LEDGARD) can never point the
    alias at a name that no longer exists; if the alias target has vanished we
    fall through to token matching instead of returning a dead name."""
    canon_fold_to_actual = canon_fold_to_actual or {}
    key = _fold(name_raw)
    if key in NAME_ALIASES:
        actual = canon_fold_to_actual.get(_fold(NAME_ALIASES[key]))
        if actual is not None:
            return actual
        # alias target no longer on the ref list — ignore it and fuzzy-match below
    ctoks = _tokens(name_raw)
    if not ctoks:
        return None
    best, best_score = None, 0.0
    for canon, rtoks in ref_by_tokens.items():
        inter = ctoks & rtoks
        if not inter:
            continue
        # require the ref's SURNAME to be represented among the shared tokens,
        # so "Idris Vowles" doesn't collide with "Sky Hurstwood".
        if not (ref_surname_tokens[canon] & inter):
            continue
        score = len(inter) / max(len(ctoks), len(rtoks))
        # tie-break: prefer more shared tokens, then higher overlap
        if score > best_score or (score == best_score and best is None):
            best, best_score = canon, score
    return best


def compute_fitness_bonuses(ref_displays, source_path):
    """
    ref_displays : iterable of Referee-tab display strings.
    Returns (bonus_by_display, info) where bonus_by_display maps the ORIGINAL
    display string -> fitness bonus float, and info carries diagnostics.
    """
    canon_by_display = {d: _canon_of(d) for d in ref_displays}
    display_by_canon = {c: d for d, c in canon_by_display.items()}
    ref_by_tokens = {c: _tokens(c) for c in canon_by_display.values()}
    ref_surname_tokens = {c: _tokens(c.split(",")[0]) for c in canon_by_display.values()}
    # folded canonical -> actual canonical, so alias targets survive spelling drift
    canon_fold_to_actual = {_fold(c): c for c in canon_by_display.values()}

    rows = read_fitness_source(source_path)

    # dedupe by matched ref, keep most recent submission
    dist_by_canon = {}   # canon -> (dist, ts)
    unmatched = []
    for r in rows:
        canon = _match(r["name_raw"], ref_by_tokens, ref_surname_tokens,
                       canon_fold_to_actual)
        if canon is None or canon not in display_by_canon:
            if _fold(r["name_raw"]) not in KNOWN_NON_REFS:
                unmatched.append(r["name_raw"])
            continue
        prev = dist_by_canon.get(canon)
        if prev is None or r["ts"] >= prev[1]:
            dist_by_canon[canon] = (r["dist"], r["ts"])

    dists = [d for d, _ in dist_by_canon.values()]
    bonus_by_display = {}
    if dists:
        lo, hi = min(dists), max(dists)
        span = (hi - lo) or 1.0
        for canon, (d, _ts) in dist_by_canon.items():
            disp = display_by_canon.get(canon)
            if disp is None:            # defensive: never KeyError on a dead canon
                continue
            bonus = 1.0 + 5.0 * (d - lo) / span
            bonus_by_display[disp] = round(bonus, 6)

    info = {
        "matched": len(dist_by_canon),
        "unmatched": sorted(set(unmatched)),
        "no_result": sorted(c for c in canon_by_display.values()
                            if c not in dist_by_canon),
        "min_km": min(dists) if dists else None,
        "max_km": max(dists) if dists else None,
    }
    return bonus_by_display, info


def default_source_path(input_path):
    return os.path.join(os.path.dirname(os.path.abspath(input_path)),
                        "fitness_source.csv")


if __name__ == "__main__":
    import sys
    import openpyxl
    inp, src = sys.argv[1], sys.argv[2]
    wb = openpyxl.load_workbook(inp, data_only=True, read_only=True)
    ws = wb["Referee"]
    rows = list(ws.iter_rows(values_only=True))
    displays = [str(r[1]).strip() for r in rows[2:] if len(r) > 1 and r[1]]
    wb.close()
    bonuses, info = compute_fitness_bonuses(displays, src)
    print(f"matched {info['matched']} refs;  "
          f"min={info['min_km']} max={info['max_km']}")
    print(f"UNMATCHED submitters: {info['unmatched']}")
    print(f"refs with NO fitness result: {info['no_result']}")
    for d in sorted(bonuses, key=lambda x: bonuses[x]):
        print(f"  {bonuses[d]:.3f}  {d}")
