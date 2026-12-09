"""
coaching_coverage.py — verify coach-cohort coverage rules from the Focus columns.

The rules panel wants, over the whole tournament:
  • each RANKING coach to see every rankable referee;
  • each upgrade cohort (L4*, L3*, L2*, …) to be seen by its assigned coaches.

Nothing here is hard-coded: a coach is "assigned" a cohort purely because one of
their Focus 1/2/3 columns says so (e.g. "4* Upgrade", "Ranking"), and cohort
membership comes from each referee's Badge Level / Upgrade / Senior-or-Open
columns. Change the sheet → the rules and this report change with it.

Public API:
    cohort_coverage(data, coaching_plan) -> report dict
    summary_lines(report)                -> list[str]
"""
import re
from collections import defaultdict

from coaching_solver import coach_cohort_specs, coach_can_vote


def _cohorts(data):
    """{label: set(ref displays)} for Ranking + one cohort per upgrade badge level.

    The senior/open split (e.g. L3* vs L3S*) is reported as a sub-count but kept in
    ONE cohort per badge level, matching how the 'N* Upgrade' focus works today.
    """
    refs = data["referees"]
    cohorts = {}
    members_rank = {r["display"] for r in refs if r.get("rankable")}
    if members_rank:
        cohorts["Ranking"] = members_rank
    levels = sorted({r.get("badge_level") for r in refs
                     if r.get("upgrade_status") and r.get("badge_level") is not None})
    for lv in levels:
        members = {r["display"] for r in refs
                   if r.get("upgrade_status") and r.get("badge_level") == lv}
        if members:
            cohorts[f"L{lv}* Upgrade"] = members
    return cohorts


def _senior_open_split(data, members):
    """(#open, #senior) within a set of ref displays, for reporting only."""
    byname = {r["display"]: r for r in data["referees"]}
    senior = sum(1 for d in members
                 if (byname.get(d, {}).get("senior_or_open") or "").strip().upper() == "S")
    return len(members) - senior, senior


def _coach_cohorts(coach):
    """Cohort labels a coach is assigned, from the Coach tab Focus columns AND the
    Coaching Rules tab (via the canonical coach_cohort_specs): the Ranking flag or a
    Ranking focus assigns 'Ranking'; an 'N* Upgrade' focus assigns that cohort."""
    labels = set()
    if coach.get("ranking"):
        labels.add("Ranking")
    for pf in coach_cohort_specs(coach):
        if pf["type"] == "ranking":
            labels.add("Ranking")
        elif pf["type"] == "upgrade":
            labels.add(f"L{pf['badge_level']}* Upgrade")
        # 'badge_levels' (general daily focus) and 'coach_coaches' are not
        # cohort-coverage rules, so they don't create a coverage obligation.
    return labels


def _assigned_coaches(data, label):
    """Coaches responsible for a cohort under the NEW model.

    • "Ranking"        → the ranking coaches (Ranking flag / Ranking focus).
    • "L{lv}* Upgrade" → the VOTING PANEL: every coach whose Upgrade Voting set
      contains the upgrade TARGET level (lv + 1). The ideal is that the whole
      panel sees each candidate; the policy floor is checked in validation.
    """
    coaches = data["coaches"]
    if label == "Ranking":
        return [c["name"] for c in coaches if "Ranking" in _coach_cohorts(c)]
    m = re.match(r"L(\d+)\* Upgrade", label)
    if m:
        target = int(m.group(1)) + 1
        return [c["name"] for c in coaches if coach_can_vote(c, target)]
    return []


def cohort_coverage(data, coaching_plan):
    """For each cohort, who is assigned it (from Focus) and how fully each of them
    observed the cohort's referees across the plan's days."""
    cohorts = _cohorts(data)
    seen = defaultdict(set)
    for a in coaching_plan.get("appointments", []):
        cn = a.get("coach_name") or (a.get("coach") or {}).get("name")
        for r in a.get("refs", []):
            seen[cn].add(r["display"] if isinstance(r, dict) else r)

    report = {}
    for label, members in cohorts.items():
        assigned = _assigned_coaches(data, label)
        cov = {}
        for cn in assigned:
            s = seen.get(cn, set()) & members
            cov[cn] = {"seen": len(s), "total": len(members),
                       "missing": sorted(members - s)}
        n_open, n_senior = _senior_open_split(data, members)
        report[label] = {"assigned": assigned, "total": len(members),
                         "open": n_open, "senior": n_senior, "coverage": cov}
    return report


def summary_lines(report, days_note=""):
    lines = ["=== COACHING COHORT COVERAGE ==="]
    if days_note:
        lines.append(days_note)
    for label, info in report.items():
        if not info["assigned"]:
            lines.append(f"{label} ({info['total']} refs): no coach assigned "
                         f"(no Focus column names it).")
            continue
        split = ""
        if info["senior"]:
            split = f" [{info['open']} open + {info['senior']} senior]"
        lines.append(f"{label} ({info['total']} refs{split}) — "
                     f"assigned: {', '.join(info['assigned'])}")
        for cn, c in info["coverage"].items():
            if c["missing"]:
                miss = ", ".join(c["missing"][:3]) + (" …" if len(c["missing"]) > 3 else "")
                lines.append(f"    {cn}: {c['seen']}/{c['total']}  MISSING {len(c['missing'])}: {miss}")
            else:
                lines.append(f"    {cn}: {c['seen']}/{c['total']}  OK")
    return lines
