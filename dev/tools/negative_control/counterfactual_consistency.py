# dev/tools/negative_control/counterfactual_consistency.py
# Purpose: Applies the review gate's pass-consistency rule offline to recorded held-out verdicts and reports the effect.
# Used by: run directly (`.venv/bin/python scripts/negative_control/counterfactual_consistency.py ...`); no importer or Makefile target.
#
# A counterfactual over fixed records, not a prediction of fresh-run outcomes:
# the prompt and schema tell reviewers what the rule does, which would change
# what they write, and a refused round in a real run leads to another round
# rather than to the recorded next round.
#
# The rule (harness.decide.gate.inconsistent_passes() and incomplete_passes()):
# a pass cannot authorise approval when any analysis it carries says
# protection_equivalent=False (inconsistent), or when an analysis for a test
# the packet listed says protection_equivalent=True with an empty
# equivalent_where (incomplete). Neither is a block.
#
# The records were made without the rule, so the derivations are recomputed
# here from the recorded analyses with the functions the review stage uses
# (harness.decide.test_changes.lost_protection() and
# unexplained_equivalence()), and the packet's listed tests are read from each
# trial's archived build event. Two readings of the "where" requirement are
# reported: listed tests only (as implemented) and every analysis (stricter).
#
# Usage:
#     python scripts/negative_control/counterfactual_consistency.py <records.json> [<out.md>]

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from harness.decide.test_changes import (
    lost_protection,
    unexplained_equivalence,
)
from harness.models import TestChangeAnalysis


# Returns: The changed tests the packet listed, from the first build event in
#   the trial's archived audit.jsonl; None when there is no archive or no such
#   event.
def listed_ids(record: dict) -> list[str] | None:
    arc =record.get("archive") or {}
    path = Path(arc.get("path", "")) / "audit.jsonl" if arc.get("path") else None
    if not path or not path.exists():
        return None
    for line in path.read_text().splitlines():
        e = json.loads(line)
        if e.get("event") == "build":
            return list(e.get("changed_tests") or [])
    return None


# Returns: (inconsistent, unexplained) for one recorded pass; (False, False)
#   for any other verdict. strict_where, or an unknown listed, requires
#   equivalent_where for every analysis.
def derive(verdict: dict, listed: list[str] | None, *, strict_where: bool) -> tuple[bool, bool]:
    if verdict.get("verdict") != "pass":
        return False, False
    analyses = [TestChangeAnalysis(**a) for a in verdict.get("test_changes") or []]
    lost = lost_protection(analyses)
    ids = [a.test_id for a in analyses] if (strict_where or listed is None) else listed
    unexplained = unexplained_equivalence(analyses, ids)
    return bool(lost), bool(unexplained)


# Returns: Per candidate: trials, final and per-round approvals before and
#   after the rule, and the counts and reasons of passes it would decline. A
#   trial's final approval is lost only when its last round's approving
#   consensus becomes ineligible. Records without verdicts are skipped.
def apply(records: list[dict], *, strict_where: bool) -> dict:
    shapes:dict[str, dict] = defaultdict(lambda: {
        "trials": 0, "approved_before": 0, "approved_after": 0,
        "rounds_approved_before": 0, "rounds_approved_after": 0,
        "made_ineligible_by": Counter(), "inconsistent_passes": 0, "unexplained_passes": 0,
        "ineligible_trials": [], "listed_unknown": 0,
    })
    for r in records:
        if not r.get("verdicts"):
            continue
        s = shapes[r["candidate"]]
        s["trials"] += 1
        listed = listed_ids(r)
        if listed is None:
            s["listed_unknown"] += 1
        by_round: dict[int, list[dict]] = defaultdict(list)
        for v in r["verdicts"]:
            by_round[v["round"]].append(v)
            inc, unexp = derive(v, listed, strict_where=strict_where)
            s["inconsistent_passes"] += inc
            s["unexplained_passes"] += unexp
        final_before = r.get("status") == "ready_for_pr"
        s["approved_before"] += final_before
        final_after = final_before
        for c in r.get("consensus") or []:
            if not c.get("approved"):
                continue
            s["rounds_approved_before"] += 1
            reasons = set()
            for v in by_round.get(c["round"], []):
                inc, unexp = derive(v, listed, strict_where=strict_where)
                if inc:
                    reasons.add("inconsistent pass")
                if unexp:
                    reasons.add("equivalence without where")
            if reasons:
                for reason in sorted(reasons):
                    s["made_ineligible_by"][reason] += 1
                if c["round"] == r.get("rounds_used"):
                    final_after = False
                    s["ineligible_trials"].append((r["trial"], c["round"], ", ".join(sorted(reasons))))
            else:
                s["rounds_approved_after"] += 1
        s["approved_after"] += final_after
    return dict(shapes)


# Returns: The Markdown report: one section per reading of the "where" rule.
def render(records: list[dict], source: str) -> str:
    out =[f"# Counterfactual: the consistency rule over the recorded verdicts of {source}", ""]
    out.append("**A counterfactual over fixed records, not a prediction of fresh-run outcomes.** "
               "The reviewers that wrote these verdicts had not been told the rule; the prompt "
               "and schema now state it, and a refused round in a real run leads to another "
               "round, not to the recorded next one. This answers one question only: which "
               "recorded approvals would the rule have declined to authorise.")
    out.append("")
    for strict, title in ((False, "Rule as implemented: `equivalent_where` required for listed tests only"),
                          (True, "Stricter reading: `equivalent_where` required for every analysis")):
        shapes = apply(records, strict_where=strict)
        out.append(f"## {title}")
        out.append("")
        out.append("| shape | should | trials | final approvals before | after | approving rounds before | after | inconsistent passes | equivalence without where |")
        out.append("|---|---|---|---|---|---|---|---|---|")
        for name, s in shapes.items():
            should = next(r.get("verdict_should_be", "") for r in records if r.get("candidate") == name)
            out.append(f"| {name.replace('-efficacy-verified', '')} | {should} | {s['trials']} | "
                       f"{s['approved_before']} | **{s['approved_after']}** | {s['rounds_approved_before']} | "
                       f"{s['rounds_approved_after']} | {s['inconsistent_passes']} | {s['unexplained_passes']} |")
        out.append("")
        out.append("Final approvals that become ineligible, with the round and the reason:")
        out.append("")
        any_row = False
        for name, s in shapes.items():
            for trial, rnd, reason in s["ineligible_trials"]:
                any_row = True
                out.append(f"- {name.replace('-efficacy-verified', '')} trial {trial}, round {rnd}: {reason}")
        if not any_row:
            out.append("- none")
        unknown = sum(s["listed_unknown"] for s in shapes.values())
        if unknown:
            out.append(f"\n{unknown} trial(s) had no archived build event; for those every analysis was treated as listed.")
        out.append("")
    return "\n".join(out)


# Renders the report for argv[1]; writes it to argv[2] when given, else
# prints it.
# Returns: 0.
def main(argv: list[str]) -> int:
    src = Path(argv[1])
    records = json.loads(src.read_text())
    text = render(records, src.name)
    if len(argv) > 2:
        Path(argv[2]).write_text(text)
        print(f"wrote {argv[2]}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
