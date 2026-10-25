# harness/specialists/test_defects.py
# Purpose: Tells a broken acceptance test apart from a candidate's failure, from the test runs' reports.
# Used by: harness.specialists.engine.

# A test the test engineer wrote can fail for a reason no builder can remove: it calls a
# library wrongly and raises in its own code before it reaches the candidate's. suspects()
# finds such tests by fixed rules from the test runs' reports (test_report), with no model.
# engine.Hooks then leaves them out of the candidate's counted results in the coordinator's
# brief, names them to builders and the coordinator, and gives them to the test engineer's
# one correction turn of the run (between rounds, or at the gate).
# A test can also be wrong by what it asserts; no fixed rule can tell that from a candidate
# that keeps failing, so such a test is never discounted. persistent() only finds tests that
# failed at the same assertion over the two latest rounds, for the same correction turn,
# where the test engineer judges each against its criterion's unchanged text.

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence

# Frames of installed packages, the standard library and "<frozen ...>"-style pseudo files.
_LIBRARY = re.compile(r"(?:^|/)(?:site-packages|dist-packages)/|(?:^|/)lib/python3\.\d+/|^<")
# A number or hex address in a message.
_NUMBERS = re.compile(r"0x[0-9a-fA-F]+|\d+")
# A path in a message (a temporary directory differs from run to run).
_PATHS = re.compile(r"(?:[A-Za-z]:)?(?:/[^\s'\"/:]+)+/?")


# Returns the way a test failed, comparable across runs: "kind|cause" with each path in the
# cause replaced by <path> and each number or hex address by #.
def signature(failure: Mapping) -> str:
    cause = _PATHS.sub("<path>", str(failure.get("cause") or ""))
    return f"{failure.get('kind') or ''}|" + _NUMBERS.sub("#", cause).strip()


# Returns the file of the deepest traceback frame that is not a library's (_LIBRARY), or ""
# when the failure records no such frame.
def raised_in(failure: Mapping) -> str:
    frames = [f for f in failure.get("frames") or [] if isinstance(f, str)]
    own = [f for f in frames if not _LIBRARY.search(f)]
    return own[-1] if own else ""


# Whether the failure is of kind "exception" and its deepest own frame (raised_in) is one of
# test_files (compared without a leading "./", also as a path suffix).
def raised_in_test(failure: Mapping, test_files: Iterable[str]) -> bool:
    if failure.get("kind") != "exception":
        return False
    where = raised_in(failure).lstrip("./")
    if not where:
        return False
    files = {str(f).lstrip("./") for f in test_files}
    return where in files or any(where.endswith("/" + f) for f in files)


# Finds the failing acceptance tests that are suspected test defects.
# Inputs: runs are (results, failures) of the candidate runs since the tests were last
#   written, the latest last; base is the base's (results, failures), failures None when
#   its report was not kept.
# Returns: test id -> {"cause" (first 300 characters), "where" (raised_in), "runs" (count)}
#   for each test that failed in the latest run with raised_in_test true and the same
#   signature in every run given; and, when the base's failures are known, failed on the
#   base the same way; otherwise at least two runs and a base result that is missing or
#   "failed". {} when runs is empty.
def suspects(test_files: Iterable[str], runs: Sequence[tuple[Mapping[str, str], Mapping[str, Mapping]]],
             base: tuple[Mapping[str, str], Mapping[str, Mapping] | None] | None = None) -> dict[str, dict]:
    files = list(test_files)
    if not runs:
        return {}
    latest_results, latest_failures = runs[-1]
    out: dict[str, dict] = {}
    for tid, outcome in latest_results.items():
        f = latest_failures.get(tid) or {}
        if outcome != "failed" or not raised_in_test(f, files):
            continue
        sig = signature(f)
        same = all(res.get(tid) == "failed" and raised_in_test((fails or {}).get(tid) or {}, files)
                   and signature((fails or {}).get(tid) or {}) == sig for res, fails in runs)
        if not same:
            continue
        if base is not None and base[1] is not None:
            bres, bfails = base
            ok = (bres.get(tid) == "failed" and raised_in_test(bfails.get(tid) or {}, files)
                  and signature(bfails.get(tid) or {}) == sig)
        else:
            ok = (base is None or (base[0] or {}).get(tid) in (None, "failed")) and len(runs) >= 2
        if ok:
            out[tid] = {"cause": str(f.get("cause") or "")[:300], "where": raised_in(f),
                        "runs": len(runs)}
    return out


_FAILING_LINE = re.compile(r"^>\s*(.+?)\s*$", re.MULTILINE)
_AT = re.compile(r"^([^\s:]+\.py):(\d+):", re.MULTILINE)


# Returns where and how a test failed, comparable across runs: "<last source line marked
# '>' in its excerpt>|<last file.py:line it names>"; "" when the excerpt shows neither.
def assertion_at(failure: Mapping) -> str:
    excerpt = str(failure.get("excerpt") or "")
    lines = _FAILING_LINE.findall(excerpt)
    at = _AT.findall(excerpt)
    if not lines and not at:
        return ""
    return (lines[-1] if lines else "") + "|" + (":".join(at[-1]) if at else "")


# Finds acceptance tests that failed at the same assertion over the two latest rounds.
# Inputs: runs are (round, results, failures) since the tests were last written; skip holds
#   tests already read as suspected defects.
# Returns: test id -> {"cause", "where" (file:line of assertion_at), "rounds" (the two
#   latest rounds)} for each test, not in skip and not "passed" in base_results, that failed
#   with one non-empty assertion_at on every run of the two latest rounds. {} when fewer
#   than two rounds are given. A result is a reason to have the test checked against its
#   criterion, never to discount it.
def persistent(runs: Sequence[tuple[int, Mapping[str, str], Mapping[str, Mapping]]],
               base_results: Mapping[str, str] | None = None,
               skip: Iterable[str] = ()) -> dict[str, dict]:
    skip = set(skip)
    rounds = sorted({r for r, _res, _f in runs})
    if len(rounds) < 2:
        return {}
    latest = [x for x in runs if x[0] in rounds[-2:]]
    out: dict[str, dict] = {}
    for tid in sorted({t for _r, res, _f in latest for t, v in res.items() if v == "failed"}):
        if tid in skip or (base_results or {}).get(tid) == "passed":
            continue
        marks = {assertion_at((f or {}).get(tid) or {}) if res.get(tid) == "failed" else None
                 for _r, res, f in latest}
        if len(marks) != 1 or None in marks or "" in marks:
            continue
        f = (latest[-1][2] or {}).get(tid) or {}
        out[tid] = {"cause": str(f.get("cause") or "")[:300],
                    "where": next(iter(marks)).split("|", 1)[-1],
                    "rounds": rounds[-2:]}
    return out


# Writes the correction-turn text for persistent tests: each test, where it failed, the
# criteria it names (from found[tid]["criteria"]) quoted unchanged from criteria, its
# excerpt bounded to 1200 characters, and the rules for correcting or keeping it.
def review(found: Mapping[str, Mapping], fails: Mapping[str, Mapping],
           criteria: Mapping[str, str]) -> str:
    from harness.decide.runner_end import bounded

    parts = [("\nSOME OF YOUR ACCEPTANCE TESTS FAILED AT THE SAME ASSERTION ON THE CANDIDATES OF "
              "SEVERAL ROUNDS, AFTER THE BUILDERS WERE TOLD WHY (read by fixed rules from the test "
              "runs' output). Check each against the acceptance criterion it names, quoted "
              "unchanged from the task below; the criteria are fixed and you cannot change them.")]
    for tid, v in sorted(found.items()):
        excerpt = str((fails.get(tid) or {}).get("excerpt") or "")
        named = [f"    {cid}: {text}" for cid, text in sorted(criteria.items())
                 if cid in set(v.get("criteria") or ())]
        parts.append(f"- {tid}: failed at {v.get('where') or 'the same assertion'}"
                     + ("\n  The criteria it names:\n" + "\n".join(named) if named else "")
                     + (("\n    " + bounded(excerpt, 1200)[0].replace("\n", "\n    "))
                        if excerpt else ""))
    parts.append("If an assertion demands something its criterion does not (where the code does "
                  "it, wording or markup the criterion does not ask for), correct how the test "
                  "checks: keep the test's name, the criteria it names (`covers:`) and every "
                  "behaviour the criterion requires, and make it fail on the base as before. If "
                  "the test checks only what the criterion requires, leave it unchanged: the "
                  "candidate is then at fault. Never delete a test, skip it, or loosen what a "
                  "criterion requires. Run your tests and give your whole answer again (every "
                  "test, the contract, decisions and untestable items). Do not change any other "
                  "file.\n")
    return "\n".join(parts)


# Returns the suspected defects as lines for a builder's or the coordinator's brief; "" for none.
def brief(found: Mapping[str, Mapping]) -> str:
    if not found:
        return ""
    lines = [("SUSPECTED ACCEPTANCE TEST DEFECTS (each raised in the test's own code, the same way "
              "on the base and on every candidate; not counted as this candidate's failure, and "
              "sent back to the test engineer):")]
    lines += [f"- {tid}: {v.get('cause') or 'an exception'} (raised in {v.get('where') or 'the test'})"
              for tid, v in sorted(found.items())]
    return "\n".join(lines)


# Writes the correction-turn text for suspected defects: each test, its cause and where it
# raised, its excerpt bounded to 1200 characters, and what the test engineer may change.
def correction(found: Mapping[str, Mapping], fails: Mapping[str, Mapping]) -> str:
    from harness.decide.runner_end import bounded

    parts = [("\nSOME OF YOUR ACCEPTANCE TESTS FAIL IN THEIR OWN CODE, THE SAME WAY ON THE BASE AND ON "
              "EVERY CANDIDATE, SO NO BUILDER CAN MAKE THEM PASS (read by fixed rules from the test "
              "runs' output):")]
    for tid, v in sorted(found.items()):
        excerpt = str((fails.get(tid) or {}).get("excerpt") or "")
        parts.append(f"- {tid}: {v.get('cause')} (raised in {v.get('where')})"
                     + (("\n    " + bounded(excerpt, 1200)[0].replace("\n", "\n    ")) if excerpt else ""))
    parts.append("Correct these tests in your working directory: keep their names and the behaviour "
                 "they check, fix only how they check it, run them, and give your whole answer again "
                 "(every test, the contract, decisions and untestable items). Do not change any other "
                 "file.\n")
    return "\n".join(parts)


# Returns results without the suspected tests: the results that count for the candidate.
def counted(results: Mapping[str, str], found: Iterable[str]) -> dict[str, str]:
    skip = set(found)
    return {k: v for k, v in results.items() if k not in skip}
