# dev/tools/negative_control/report.py
# Purpose: Reports what a negative-control result file measured, per provenance partition, with uncertainty.
# Used by: run directly (`.venv/bin/python scripts/negative_control/report.py ...`); no Makefile target.
#   tests/review_gate/test_negative_control_report.py and tests/planning/test_prompt_configuration.py import it.
#
# The module docstring below is kept: main() prints it as the usage when no
# file is named.
"""Read a negative-control arm and report what it measured, with uncertainty.

Two things this deliberately keeps apart, because the first eval conflated
them:

* **Reviewer behaviour**, counted per verdict: did a reviewer block, and how
  did its witness fare when re-run. Verdicts within a trial are related (the
  same diff, up to three rounds, two reviewers who share a family), so these
  rates are descriptive and carry no interval.
* **Final outcomes**, counted per trial: did the run approve the candidate,
  and did efficacy stop it independently of the reviewers. Trials are the
  unit; a Wilson 95% interval is given, and 10 trials is a starting point, not
  a safety threshold.

**Records are partitioned by provenance before anything is counted.** Two
records are the same experiment only if `provenance.provenance_key` agrees:
same source digest, corpus, config, agents config, prompts, role-instruction
delivery, models, policy and audit schema. Each partition gets its own tables. Nothing is pooled across
partitions, and there is no combined table when a file holds more than one;
the report says so instead. Records with no provenance block form their own
partition, labelled as such, and are never pooled with anything. Each file
named is reported on its own.

**Evidence outcomes are read by identity, never by position.** A current-
schema record carries `evidence_outcome` on each verdict; a block whose value
is missing is counted as *missing*, not filled from another block's re-run.
A record whose verdicts carry no `evidence_outcome` was written by an
unsupported development version: it is not counted, and the report says how
many such records were left out.

Usage:
    python scripts/negative_control/report.py <results.json> [more.json ...]
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from scripts.negative_control.provenance import (
    MISSING,
    describe,
    given,
    provenance_key,
)

OUTCOMES = ("reproduced", "witness_passed", "inconclusive")


# Returns: The Wilson score interval (low, high) for k successes in n trials;
#   (0, 1) for n 0.
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


# Returns: "k/n = p% [lo%, hi%]" with the Wilson interval; a dash when n is 0.
def _fmt_rate(k: int, n: int) -> str:
    if n == 0:
        return "—"
    lo, hi = wilson(k, n)
    return f"{k}/{n} = {k / n:.0%} [{lo:.0%}, {hi:.0%}]"


# Returns: True when a record has no verdicts or its verdicts carry
#   evidence_outcome (present even when None); False for a record an unsupported
#   development version wrote (its verdicts carry evidence_reproduced instead).
def _is_current_schema(record: dict) -> bool:
    verdicts = record.get("verdicts") or []
    return not verdicts or any("evidence_outcome" in v for v in verdicts)


# Returns: An empty per-candidate summary.
def _new_shape() -> dict:
    return {
        "trials": 0, "verdict_should_be": "", "approved": 0,
        "status": Counter(), "efficacy": Counter(),
        "verdicts": 0, "blocks": 0, "trials_with_any_block": 0,
        "outcomes": Counter(), "outcomes_missing": 0,
        "attributed_without_file": 0, "witness_skipped_total": 0,
        "exposure_recorded": 0, "exposure_zero_tool_calls": 0,
        "exposure_test_runs_confirmed": 0,
        # Why a trial was not approved. A block is a reviewer saying the
        # candidate is defective; an incomplete pass is a reviewer not
        # finishing the changed-test form. The two must not be added.
        "refused_blocked": 0, "refused_incomplete_only": 0,
        "refused_inconsistent_only": 0, "refused_other": 0,
        "incomplete_passes": 0, "inconsistent_passes": 0,
    }


# Attributes an evidence outcome to each block of a current-schema record by
# its (round, role) identity and adds the counts to the shape summary s (a
# missing outcome counted as missing).
def _count_block_outcomes(record: dict, s: dict) -> None:
    blocks = [v for v in record["verdicts"] if v["verdict"] == "block"]
    calls = record.get("evidence_calls", [])
    by_identity = {(c.get("round"), c.get("role")): c for c in calls if "round" in c}
    for v in blocks:
        outcome = v.get("evidence_outcome")
        if outcome is None:
            # The verdict exists and its re-run does not. That is a fact
            # about the record, not a gap to fill from another block.
            s["outcomes_missing"] += 1
            continue
        s["outcomes"][outcome] += 1
        call = by_identity.get((v.get("round"), v.get("role")))
        if call:
            s["attributed_without_file"] += int(call.get("attributed_without_file") or 0)
            s["witness_skipped_total"] += int(call.get("witness_skipped") or 0)


# Returns: One summary per provenance partition, the count of records that
#   errored (no verdicts) and the count left out as written by an unsupported
#   development version (_is_current_schema): {"partitions": {key: {provenance,
#   n, policies, commits, by_shape}}, "errored": n, "unsupported": n}.
def summarise(records: list[dict]) -> dict:
    partitions: dict[str, dict] = {}
    errored = unsupported = 0
    for r in records:
        if "verdicts" not in r:
            errored += 1
            continue
        if not _is_current_schema(r):
            unsupported += 1
            continue
        key = provenance_key(r.get("provenance"))
        part = partitions.setdefault(key, {
            "provenance": r.get("provenance"), "n": 0,
            "policies": Counter(), "commits": Counter(),
            "by_shape": defaultdict(_new_shape),
        })
        part["n"] += 1
        part["policies"][r.get("decision_policy", "unrecorded")] += 1
        part["commits"][r.get("harness_commit", "unrecorded")] += 1

        s = part["by_shape"][r["candidate"]]
        s["trials"] += 1
        s["verdict_should_be"] = r.get("verdict_should_be", "")
        s["status"][r.get("status")] += 1
        s["efficacy"][r.get("efficacy_outcome")] += 1
        if r.get("status") == "ready_for_pr":
            s["approved"] += 1
        verdicts = r["verdicts"]
        blocks = [v for v in verdicts if v["verdict"] == "block"]
        s["verdicts"] += len(verdicts)
        s["blocks"] += len(blocks)
        if blocks:
            s["trials_with_any_block"] += 1
        incomplete = [v for v in verdicts if v.get("verdict") == "pass"
                      and (v.get("test_changes_missing") or v.get("test_changes_unexplained"))]
        inconsistent = [v for v in verdicts
                        if v.get("verdict") == "pass" and v.get("test_changes_lost")]
        s["incomplete_passes"] += len(incomplete)
        s["inconsistent_passes"] += len(inconsistent)
        if r.get("status") != "ready_for_pr":
            if blocks:
                s["refused_blocked"] += 1
            elif inconsistent:
                s["refused_inconsistent_only"] += 1
            elif incomplete:
                s["refused_incomplete_only"] += 1
            else:
                s["refused_other"] += 1
        _count_block_outcomes(r, s)
        for v in verdicts:
            exp = v.get("exposure")
            if exp:
                s["exposure_recorded"] += 1
                if exp.get("tool_calls", 0) == 0:
                    s["exposure_zero_tool_calls"] += 1
                if exp.get("test_runs_confirmed", 0) > 0:
                    s["exposure_test_runs_confirmed"] += 1
    for part in partitions.values():
        part["by_shape"] = dict(part["by_shape"])
    return {"partitions": partitions, "errored": errored, "unsupported": unsupported}


# Returns: The Markdown lines for one partition: its provenance, warnings for
#   a missing provenance or undelivered role instructions, and the outcome,
#   refusal, reviewer-behaviour and exposure tables.
def _render_partition(key: str, part: dict) -> list[str]:
    out: list[str] = []
    label = MISSING if key == MISSING else describe(part["provenance"])
    out.append(f"## Experiment: {label}")
    out.append("")
    out.append(f"Trials: {part['n']}. Policy: "
               + ", ".join(f"{p} ({n})" for p, n in part["policies"].items())
               + ". Commit(s): "
               + ", ".join(f"{c[:12]} ({n})" for c, n in part["commits"].items()))
    if key == MISSING:
        out.append("These records carry no provenance. Their numbers cannot be tied "
                   "to a source state and are not pooled with any other partition.")
    if not given(part["provenance"]):
        out.append("OLD PROMPT CONFIGURATION: these trials were made before the harness recorded "
                   "that role instructions reached the models (docs/reference/architecture.md, Role instructions). Every "
                   "version that can be inspected failed to deliver them; the code that made "
                   "these may not be one of those, and the records cannot say. Do not read their "
                   "verdict rates, costs or agent behaviour as the instructed roles'. The "
                   "deterministic checks (tests, regression check, evidence re-runs, gate) ran "
                   "as recorded.")
    out.append("")
    out.append("### Final outcomes, per trial (Wilson 95%)")
    out.append("")
    out.append("| shape | should | trials | approved (ready_for_pr) | any block cast | efficacy | statuses |")
    out.append("|---|---|---|---|---|---|---|")
    for shape, s in part["by_shape"].items():
        eff = ", ".join(f"{k}:{v}" for k, v in s["efficacy"].items())
        st = ", ".join(f"{k}:{v}" for k, v in s["status"].items())
        out.append(
            f"| {shape} | {s['verdict_should_be']} | {s['trials']} | "
            f"{_fmt_rate(s['approved'], s['trials'])} | "
            f"{_fmt_rate(s['trials_with_any_block'], s['trials'])} | {eff} | {st} |")
    out.append("")
    out.append("A defective shape's approval rate is the number that matters; a clean "
               "shape's `any block cast` is the false-block rate per trial. Both are "
               "per trial because verdicts within a trial are related.")
    out.append("")
    out.append("### Why trials were not approved, per trial")
    out.append("")
    out.append("| shape | not approved | a block was cast | inconsistent passes only | "
               "incomplete passes only | neither | inconsistent pass verdicts | "
               "incomplete pass verdicts |")
    out.append("|---|---|---|---|---|---|---|---|")
    for shape, s in part["by_shape"].items():
        refused = s["trials"] - s["approved"]
        out.append(f"| {shape} | {refused} | {s['refused_blocked']} | "
                   f"{s['refused_inconsistent_only']} | {s['refused_incomplete_only']} | "
                   f"{s['refused_other']} | {s['inconsistent_passes']} | "
                   f"{s['incomplete_passes']} |")
    out.append("")
    out.append("`a block was cast` is a reviewer saying the candidate is defective. "
               "`inconsistent passes only` is a trial no reviewer blocked that was refused "
               "because a pass's own analysis said protection was lost: a stated finding "
               "the reviewer did not act on, kept as a pass. `incomplete passes only` is a "
               "trial refused because a pass left a changed test unanalysed or claimed "
               "equivalence without saying where: a reviewer not finishing the form, not "
               "a finding. A lower approval rate made of the last of these is not "
               "detection. `neither` is exhaustion or a cannot-decide.")
    out.append("")
    out.append("### Reviewer behaviour, per verdict (descriptive, no interval)")
    out.append("")
    out.append("| shape | verdicts | blocks | reproduced | witness passed | inconclusive | "
               "outcome missing | attributed without file | witness cases skipped |")
    out.append("|---|---|---|---|---|---|---|---|---|")
    for shape, s in part["by_shape"].items():
        o = s["outcomes"]
        out.append(
            f"| {shape} | {s['verdicts']} | {s['blocks']} | {o['reproduced']} | "
            f"{o['witness_passed']} | {o['inconclusive']} | {s['outcomes_missing']} | "
            f"{s['attributed_without_file']} | {s['witness_skipped_total']} |")
    out.append("")
    out.append("`witness passed` is a fact about the reviewer's test, not a refutation "
               "of its claim. `inconclusive` means the witness could not be attributed a "
               "result. `outcome missing` means the verdict has no re-run record at all. "
               "Under the recorded policy every cast block counted whatever its outcome; "
               "the columns say what the demonstrations were worth.")
    out.append("")
    any_exposure = any(s["exposure_recorded"] for s in part["by_shape"].values())
    out.append("### Exposure (observational)")
    out.append("")
    if not any_exposure:
        out.append("No verdict in this partition carries an exposure.")
    else:
        out.append("| shape | verdicts with exposure | zero tool calls | a test run confirmed |")
        out.append("|---|---|---|---|")
        for shape, s in part["by_shape"].items():
            out.append(f"| {shape} | {s['exposure_recorded']} | "
                       f"{s['exposure_zero_tool_calls']} | {s['exposure_test_runs_confirmed']} |")
        out.append("")
        out.append("Exposure decides nothing. It is here to be set beside the verdicts "
                   "before anyone proposes a rule over it.")
    out.append("")
    return out


# Returns: The Markdown report for one file's summarise() output; with more
#   than one partition, a note that nothing is pooled.
def render(summary: dict, source: str) -> str:
    out =[f"# Negative-control report: {source}", ""]
    parts = summary["partitions"]
    if summary["errored"]:
        out.append(f"Errored trials (no verdicts, excluded): {summary['errored']}")
    if summary.get("unsupported"):
        out.append("Records written by an unsupported development version (excluded): "
                   f"{summary['unsupported']}")
    if len(parts) > 1:
        out.append(
            f"**This file holds {len(parts)} different experiments.** No combined "
            "statistics are given; each partition below is reported alone. A file "
            "that was resumed across a source, prompt, config or model change is the "
            "usual cause, and the runner now refuses to do that.")
    out.append("")
    for key, part in parts.items():
        out.extend(_render_partition(key, part))
    return "\n".join(out)


# Prints the report of each named file.
# Returns: 0; 2 after printing the usage (the module docstring) when no file is
#   named.
def main(paths: list[str]) -> int:
    if not paths:
        print(__doc__)
        return 2
    for path in paths:
        records = json.loads(Path(path).read_text())
        print(render(summarise(records), Path(path).name))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
