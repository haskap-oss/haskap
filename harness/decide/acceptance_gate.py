# harness/decide/acceptance_gate.py
# Purpose: Turns the completeness report into the final gate's acceptance_criteria required check and the builders' send-back findings.
# Used by: harness.loop.judge, harness.pipeline.
# The test engineer's acceptance tests are written before any builder starts, fail on the
# base, and run on every candidate: they are the run's fixed measure of its criteria. On
# the selected candidate (harness.decide.completeness, run afresh there): every test
# passed and no criterion has a failing test, check or execution record, so the check
# passes; a criterion failed, or an acceptance test that names no criterion failed, so
# the check fails (harness.pipeline sends the change back to the builders while rounds
# remain, and on the last round the run ends not ready); or a criterion's test has no
# result on that candidate (not run, skipped, suspected test defect), so the check could
# not complete, which also fails the gate and is never sent back (a builder cannot make
# a test run). An objective check that refuted a criterion (harness.decide.criterion_checks:
# a named file missing, a name not defined, a changed path) fails it like a failed test.
# Criteria not shown met for other reasons (no test names them) are not a
# failed check; the run still waits for the person's decision, labelled with what is not
# shown met (harness.ui.completeness_view). Deterministic: reads the report, calls nothing.

from __future__ import annotations

from collections.abc import Mapping

CHECK = "acceptance_criteria"
FINDING = f"required_check:{CHECK}"


# Returns: The ids of a criterion's test evidence whose result is one of `results`.
def _tests(c: Mapping, results: tuple[str, ...]) -> list[str]:
    return [str(e.get("test")) for e in c.get("evidence") or []
            if isinstance(e, Mapping) and e.get("kind") == "test" and e.get("result") in results]


# Lists what failed and what has no result on the candidate.
# Inputs: report is a completeness report (its `criteria` rows and `acceptance` summary).
# Returns: (failed, unknown): one line per failing or unverified criterion, plus one per
#   acceptance test that names no criterion and failed or has no result.
def problems(report) -> tuple[list[str], list[str]]:
    failed, unknown = [], []
    named: set[str] = set()
    for c in report.criteria:
        if c["status"] == "failing":
            tests = _tests(c, ("failed",))
            named |= set(tests)
            # An objective check says what it found (criterion_checks): the
            # builders are told the fact, not only that a check failed.
            others = [str(e.get("name") or e.get("kind"))
                      + (f" ({str(e.get('detail'))[:200]})" if e.get("kind") == "objective"
                         and e.get("detail") else "")
                      for e in c.get("evidence") or []
                      if e.get("result") == "failed" and e.get("kind") != "test"]
            failed.append(f"{c['id']}: " + "; ".join(
                [*(f"{t} failed" for t in tests), *(f"{o} failed" for o in others)]))
        elif c["status"] == "unverified":
            tests = _tests(c, ("not_run", "skipped", "suspect_test"))
            named |= set(tests)
            unknown.append(f"{c['id']}: " + "; ".join(f"{t} has no result" for t in tests))
    acc = report.acceptance or {}
    failed += [f"{t} failed (it names no criterion)" for t in acc.get("failed") or []
               if t not in named]
    unknown += [f"{t} has no result (it names no criterion)" for t in acc.get("unknown") or []
                if t not in named]
    return failed, unknown


# Computes the gate's result for the acceptance_criteria check.
# Inputs: revision is named in the words (first 12 characters).
# Returns: (True, words) when all acceptance tests passed; (False, words) when something
#   failed; (None, words) when something has no result (the gate counts that as incomplete
#   and fails); None instead of a pair when there is no acceptance test and nothing failed
#   or lacks a result (nothing to require).
def gate_check(report, revision: str = "") -> tuple[bool | None, str] | None:
    failed, unknown = problems(report)
    acc = report.acceptance or {}
    if not failed and not unknown:
        if not acc.get("total"):
            return None
        return True, (f"all {acc['total']} acceptance test(s) passed"
                      + (f" on revision {revision[:12]}" if revision else ""))
    on = f" on revision {revision[:12]}" if revision else ""
    if failed:
        return False, f"failed{on}: " + "; ".join([*failed, *unknown])
    return None, f"no result{on}: " + "; ".join(unknown)


# Returns: What the builders are given when sent back: each failed criterion with its
#   unchanged text (up to 300 characters), and each failing test's recorded cause from
#   `failures` (keyed by test id, parametrized ids included).
def findings(report, failures: Mapping[str, Mapping] | None = None) -> list[str]:
    failures = failures or {}
    out = []
    by_id = {c["id"]: c for c in report.criteria}
    failed, _unknown = problems(report)
    for line in failed:
        cid = line.split(":", 1)[0]
        c = by_id.get(cid)
        text = f" (criterion, unchanged: {c['text'][:300]})" if c else ""
        out.append(line + text)
        for t in _tests(c or {}, ("failed",)):
            for key, f in failures.items():
                if isinstance(f, Mapping) and (key == t or key.startswith(t + "[")):
                    out.append(f"  {key}: {f.get('kind') or 'failed'}: "
                               + str(f.get("cause") or "")[:160])
    return out


INSTRUCTIONS = (
    "The final checks refused the selected change because the acceptance tests the test "
    "engineer wrote before building failed on it; they are required checks of the task's "
    "acceptance criteria. This round starts from that change. Make the change meet each "
    "criterion named under FINDINGS FROM THE LAST ROUND, so its acceptance test passes, keep "
    "the rest of the change and its tests passing. The criteria and the acceptance tests are "
    "fixed: do not edit, skip or work around a test (the test engineer corrects tests, never "
    "a builder).")
