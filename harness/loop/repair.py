# harness/loop/repair.py
# Purpose: The diagnose-and-repair workflow's measurements, checks and process predicates, run by Haskap.
# Used by: harness.loop.engine, harness.ui.loop_graph.
#
# What Haskap itself runs and decides in the diagnose-repair workflow. The
# builder inspects, writes a reproduction and later a repair with a regression
# check; it only proposes. Everything that decides is here, run by Haskap in
# fresh confined copies (harness.loop.measure) and recorded:
# - reproduction (a measure purpose): exactly the node ids its ReproductionOut
#   names, on a fresh copy of the original version (the run's base commit) with
#   only its test files added. Each must fail there (a failure, not a setup error,
#   a skip or "not run"); a reproduction that changes anything but tests (and
#   conftest.py) is refused without a run. Its files are kept in the run state as
#   what the repair is held to.
# - regression: the repair's regression check (the tests RepairOut names plus the
#   recorded reproduction) on the original version with the candidate's test files
#   added (each must fail) and on the candidate (each must pass); and, when the
#   repair changed the reproduction's files, the recorded reproduction as recorded
#   on the candidate (each must pass). Fail-to-pass, decided by Haskap's runs.
# - suite: the original version's own tests, as they were, on the original and on
#   the candidate: every case that passed on the original must still pass
#   (pass-to-pass). The original test files are overlaid on the candidate's copy,
#   so a loosened test cannot make the suite pass.
# - the reproduction and repair_verdict checks decide from those records. A
#   candidate that removes or changes an existing test or the recorded
#   reproduction (harness.decide.test_changes) fails P-pass-to-pass, and the next
#   repair starts from the last candidate that did not.
# Hypotheses, each attempt and the remaining failures of each attempt are kept in
# the run state (hypotheses, attempts, facts.remaining_history); progress for the
# patience bound is a change in the remaining failures. The engine calls these
# through small hooks (e is the Engine); nothing here imports it.

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

BLUEPRINT = "diagnose-repair"
PURPOSES = ("reproduction", "regression", "suite")
# The build states whose contract is tests only, by their answer's schema,
# with why the Documentation role does not run on them (the engine's
# ``_not_documented``): a reproduction that changed a README would be
# refused for it (``_reproduction``).
TESTS_ONLY = {"ReproductionOut": "reproduction build: tests only"}
# Process requirements (harness.loop.engine.PROCESS), each shown from records.
PROCESS = (
    ("P-reproduced", "The symptom is reproduced on the original version by a check Haskap ran",
     "reproduced_on_original"),
    ("P-fail-to-pass", ("Haskap's runs show the regression check failing on the original "
                        "version and passing on the repair"), "fail_to_pass"),
    ("P-pass-to-pass", ("Every test that passed on the original version still passes on the "
                        "repair, and no existing test was removed or weakened"), "pass_to_pass"),
)
PYTEST = ("python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "junit_family=xunit1",
          "--junitxml=$HASKAP_OUT/junit.xml")
TIMEOUT = 600


# Tells whether the engine runs a diagnose-and-repair machine (it has a repair_verdict
# check state).
def applies(e) -> bool:
    return any(st.action == "check" and st.check == "repair_verdict"
               for st in e.spec.states.values())


# Returns the original version: the commit the run started from ("" when unknown).
def original(e) -> str:
    return str((e.doc["artifacts"].get("base") or {}).get("commit") or "")


# Returns a copy of the current candidate record.
def _current(e) -> dict:
    return dict(e.doc["artifacts"].get("current") or {})


# Returns the text of rel in commit's tree; None when either is empty, the file is missing
# or it is not UTF-8.
def _text(e, commit: str, rel: str) -> str | None:
    if not commit or not rel:
        return None
    p = Path(e._tree_at(commit)) / rel
    try:
        return p.read_text(encoding="utf-8") if p.is_file() else None
    except (OSError, UnicodeDecodeError):
        return None


# Tells whether rel is a test file (harness.decide.efficacy.is_test_file).
def _is_test(rel: str) -> bool:
    from harness.decide.efficacy import is_test_file

    return is_test_file(rel)


# Returns the file part of a pytest node id.
def _file_of(tid: str) -> str:
    return tid.split("::", 1)[0].strip()


# Returns why a named test is not a pytest node id Haskap can run (not "path::name", a path
# outside the repository, or not a test file); "" when it is.
def _bad_id(tid: str) -> str:
    path = _file_of(tid)
    if "::" not in tid or not path:
        return f"{tid!r} is not a pytest node id ('path/test_x.py::test_name')"
    p = PurePosixPath(path)
    if p.is_absolute() or ".." in p.parts:
        return f"{tid!r} is not a path inside the repository"
    if not _is_test(path):
        return f"{tid!r} is not in a test file (test_*.py or *_test.py)"
    return ""


# Returns the run state's candidate row for cid, or {}.
def _row(e, cid: str) -> dict:
    return next((c for c in e.doc.get("candidates") or () if c.get("candidate_id") == cid), {})


# Adds a measurement to the run state and records its Measurement event, once per
# measurement id.
def _keep(e, rec: Mapping) -> None:
    from harness.record import events

    known = {m["measurement_id"] for m in e.doc.get("measurements") or ()}
    if rec["measurement_id"] in known:
        return
    e.doc.setdefault("measurements", []).append(dict(rec))
    e._record(events.Measurement(ticket_id=e.tid, **{
        k: rec[k] for k in ("measurement_id", "purpose", "candidate_id", "commit", "command_id",
                            "protected_sha256", "seed", "env_sha256", "metrics", "exit_code",
                            "seconds", "raw_ref", "exploratory", "rerun_of")}))


# Returns the parsed JUnit report a measurement wrote, wherever the run's lineage keeps it;
# None when there is none or it is malformed.
def _report(e, rec: Mapping):
    from harness.decide import junit

    for d in e._dirs():
        p = Path(d) / str(rec.get("raw_ref") or "") / "out" / "junit.xml"
        if p.is_file():
            try:
                return junit.parse_report(p)
            except junit.MalformedReport:
                return None
    return None


# Returns each named test's result: passed, failed (an assertion or an exception in the
# test), error (setup or teardown failed), skipped, or not_run (not collected, or a
# collection error).
def _results(e, rec: Mapping, ids: Sequence[str]) -> dict[str, str]:
    from harness.decide import completeness
    from harness.decide.junit import Report

    rep = _report(e, rec)
    out = completeness.results_from(rep, ids)
    if rep is not None:
        errored = completeness.results_from(
            Report(cases=tuple(c for c in rep.cases if c.status == "error")), ids)
        for tid, r in errored.items():
            if r == "failed":
                out[tid] = "error"
    return out


# Returns each named test's failure message from the measurement's JUnit report (at most
# 200 characters); tests without one are left out.
def _messages(e, rec: Mapping, ids: Sequence[str]) -> dict[str, str]:
    rep = _report(e, rec)
    if rep is None:
        return {}
    out = {}
    for tid in ids:
        func = tid.rsplit("::", 1)[-1]
        for c in rep.cases:
            if c.name.split("[", 1)[0] == func and c.message:
                out[tid] = c.message[:200]
                break
    return out


# Returns every case's status in the measurement's JUnit report, keyed classname::name; a
# case reported twice keeps its worst status. {} when there is no readable report.
def _cases(e, rec: Mapping) -> dict[str, str]:
    rep = _report(e, rec)
    if rep is None:
        return {}
    # One key per case as pytest names it (module or class, and the test with
    # its parameters); a case reported twice (a teardown error after a pass)
    # keeps its worst status.
    rank = {"passed": 0, "skipped": 1, "failed": 2, "error": 3}
    out: dict[str, str] = {}
    for c in rep.cases:
        key = f"{c.classname}::{c.name}"
        if rank.get(c.status, 3) >= rank.get(out.get(key, "passed"), 0):
            out[key] = c.status
    return out


# Runs one protected pytest measurement (e._measure_one with TIMEOUT) with extra files
# overlaid, and keeps it in the run state and the audit record.
# Returns: the measurement record.
async def _run(e, name: str, *, purpose: str, cid: str, commit: str, command: str,
               argv: Sequence[str], extra: Mapping[str, str] | None = None) -> dict:
    rec = await e._measure_one(name, purpose=purpose, cid=cid, commit=commit,
                               cmd={"id": command, "argv": list(argv)}, seed=None,
                               timeout=TIMEOUT, extra_files=dict(extra or {}) or None)
    _keep(e, rec)
    return rec


# Keeps each hypothesis an answer states in the run state, by id with its history. The
# builder's status is its proposal, never a verification.
def _hypotheses(e, data: Mapping, *, state: str, by: str, candidate_id: str = "") -> None:
    hs = e.doc.setdefault("hypotheses", [])
    for h in data.get("hypotheses") or ():
        hid = str(h.get("id") or f"H{len(hs) + 1}")
        row = next((x for x in hs if x["id"] == hid), None)
        said = {"status": h.get("status") or "open", "evidence": str(h.get("evidence") or "")[:600],
                "state": state, "iteration": e.iteration, "by": by,
                **({"candidate_id": candidate_id} if candidate_id else {})}
        if row is None:
            hs.append({"id": hid, "statement": str(h.get("statement") or "")[:600],
                       "test_by": str(h.get("test_by") or "")[:300], **said, "history": [said]})
        else:
            row.update({k: v for k, v in said.items()})
            row.setdefault("history", []).append(said)


# ------------------------------------------------------------------ answers

# Keeps the diagnosis answer (symptom, expected, files, records) and its hypotheses.
def took_diagnosis(e, name, st, res, out) -> None:
    e.facts["diagnosis"] = {k: out.get(k) for k in ("symptom", "expected", "relevant_files",
                                                     "records")}
    _hypotheses(e, out, state=name, by=f"{st.agent}@{res.model}")


# Keeps the reproduction answer as the current candidate's claim (the tests it names, at
# most 20) and its hypotheses.
def took_reproduction(e, name, st, res, out) -> None:
    cur = _current(e)
    e.facts["reproduction_claim"] = {
        "candidate_id": cur.get("candidate_id", ""), "commit": cur.get("commit", ""),
        "tests": [str(t).strip() for t in out.get("tests") or () if str(t).strip()][:20],
        "symptom": str(out.get("symptom") or "")[:600], "expected": str(out.get("expected") or "")[:600]}
    _hypotheses(e, out, state=name, by=f"{st.agent}@{res.model}",
                candidate_id=cur.get("candidate_id", ""))


# Keeps the repair answer as the current candidate's claim (cause, change, regression tests)
# and its hypotheses.
def took_repair(e, name, st, res, out) -> None:
    cur = _current(e)
    cid = cur.get("candidate_id", "")
    e.facts.setdefault("repair_claims", {})[cid] = {
        "cause": str(out.get("cause") or "")[:1000], "change": str(out.get("change") or "")[:1000],
        "regression_tests": [str(t).strip() for t in out.get("regression_tests") or ()
                             if str(t).strip()][:20]}
    _hypotheses(e, out, state=name, by=f"{st.agent}@{res.model}", candidate_id=cid)


# ------------------------------------------------------------------ measurements

# Runs the measurement the state's purpose names (reproduction, regression or suite).
# Errors: KeyError for any other purpose.
async def measure(e, name: str, st) -> None:
    await {"reproduction": _reproduction, "regression": _regression, "suite": _suite}[st.purpose](
        e, name)


# Runs the reproduction's tests on the original version, as the module comment describes,
# and leaves the attempt in facts["reproduction_attempt"] (reproduced, or why not, and
# refused when it was refused as given and never run).
async def _reproduction(e, name: str) -> None:
    claim = dict(e.facts.get("reproduction_claim") or {})
    cur = _current(e)
    cid, commit = cur.get("candidate_id", ""), cur.get("commit", "")
    rep: dict[str, Any] = {"candidate_id": cid, "commit": commit, "tests": [], "files": {},
                           "reproduced": False, "fixable": True}
    e.facts["reproduction_attempt"] = rep
    if e.facts.get("built", 1) == 0:
        return                       # nothing committed: the check says so (not reproduced)
    if claim.get("candidate_id") != cid or not cid:
        rep["why"] = ("the builder named no reproduction tests for this commit (no usable "
                      "ReproductionOut answer)")
        return
    ids = list(dict.fromkeys(claim.get("tests") or ()))
    bad = [w for w in (_bad_id(t) for t in ids) if w]
    changed = [f for f in _row(e, cid).get("files") or () if not _is_test(f)
               and PurePosixPath(f).name != "conftest.py"]
    missing = [t for t in ids if _text(e, commit, _file_of(t)) is None]
    if not ids:
        rep["why"] = "the reproduction names no tests to run"
    elif bad:
        rep["why"] = "; ".join(bad)
    elif changed:
        rep["why"] = ("it changes more than tests (" + ", ".join(changed[:8])
                      + "); a reproduction adds tests only and leaves the original version as it is")
    elif missing:
        rep["why"] = "the named tests are not in the commit: " + ", ".join(missing[:8])
    if rep.get("why"):
        # Refused as it was given: never run, so there is no measurement.
        rep["refused"] = True
        return
    files = {f: _text(e, commit, f) or "" for f in dict.fromkeys(_file_of(t) for t in ids)}
    rec = await _run(e, name, purpose="reproduction", cid="base", commit=original(e),
                     command=f"reproduction:{cid}", argv=[*PYTEST, *ids], extra=files)
    res = _results(e, rec, ids)
    rep.update(tests=ids, files=files, measurement_id=rec["measurement_id"], results=res,
               messages=_messages(e, rec, ids), exit_code=rec["exit_code"])
    wrong = {t: r for t, r in res.items() if r != "failed"}
    if not wrong:
        rep["reproduced"] = True
        return
    words = {"passed": "passes", "error": "errors in setup (its body never ran)",
             "skipped": "is skipped", "not_run": "did not run (not collected, or its file "
                                                 "does not import)"}
    rep["why"] = ("on the original version (measurement " + rec["measurement_id"] + "), "
                  + "; ".join(f"{t} {words.get(r, r)}" for t, r in wrong.items())
                  + ": a reproduction's tests must fail there")


# Runs the fail-to-pass check, as the module comment describes, and leaves it in
# facts["regression"] with every problem found; also records the candidate's weakened tests.
async def _regression(e, name: str) -> None:
    cur = _current(e)
    cid, commit = cur.get("candidate_id", ""), cur.get("commit", "")
    recd = dict(e.facts.get("reproduction") or {})
    claim = (e.facts.get("repair_claims") or {}).get(cid) or {}
    named = list(dict.fromkeys(claim.get("regression_tests") or ()))
    problems: list[str] = []
    bad = [w for w in (_bad_id(t) for t in named) if w]
    problems += bad
    named = [t for t in named if not _bad_id(t)]
    ids = list(dict.fromkeys([*named, *(recd.get("tests") or ())]))
    reg: dict[str, Any] = {"candidate_id": cid, "commit": commit, "named": named, "tests": ids,
                           "problems": problems}
    e.facts["regression"] = reg
    e.facts.setdefault("weakened", {})[cid] = weakened(e, cid, commit)
    if not ids:
        reg["problems"].append("there is no regression check: no test was named and no "
                               "reproduction was recorded")
        return
    missing = [t for t in ids if _text(e, commit, _file_of(t)) is None]
    if missing:
        reg["problems"].append("the regression check's files are not in the repair: "
                               + ", ".join(missing[:8]))
        ids = [t for t in ids if t not in missing]
        if not ids:
            return
    files = {f: _text(e, commit, f) or "" for f in dict.fromkeys(_file_of(t) for t in ids)}
    before = await _run(e, name, purpose="regression", cid="base", commit=original(e),
                        command=f"regression:before:{cid}", argv=[*PYTEST, *ids], extra=files)
    after = await _run(e, name, purpose="regression", cid=cid, commit=commit,
                       command=f"regression:after:{cid}", argv=[*PYTEST, *ids])
    rb, ra = _results(e, before, ids), _results(e, after, ids)
    reg["before"] = {"measurement_id": before["measurement_id"], "results": rb,
                     "exit_code": before["exit_code"]}
    reg["after"] = {"measurement_id": after["measurement_id"], "results": ra,
                    "exit_code": after["exit_code"], "messages": _messages(e, after, ids)}
    not_failing = [t for t in ids if rb.get(t) != "failed"]
    if not_failing:
        reg["problems"].append(
            f"on the original version (measurement {before['measurement_id']}) "
            + ", ".join(f"{t} {rb.get(t)}" for t in not_failing[:8])
            + ": a regression check must fail there, or it does not check this defect")
    not_passing = [t for t in ids if ra.get(t) != "passed"]
    if not_passing:
        msgs = reg["after"]["messages"]
        reg["problems"].append(
            f"on the repair (measurement {after['measurement_id']}) "
            + ", ".join(f"{t} {ra.get(t)}" + (f" ({msgs[t]})" if msgs.get(t) else "")
                        for t in not_passing[:8])
            + ": the regression check must pass there")
    # The reproduction as it was recorded, whatever the repair did to its
    # files: it must pass on the repair.
    rfiles = dict(recd.get("files") or {})
    if rfiles and any(_text(e, commit, f) != t for f, t in rfiles.items()):
        rids = list(recd.get("tests") or ())
        rec = await _run(e, name, purpose="regression", cid=cid, commit=commit,
                         command=f"regression:recorded:{cid}", argv=[*PYTEST, *rids], extra=rfiles)
        rr = _results(e, rec, rids)
        reg["recorded"] = {"measurement_id": rec["measurement_id"], "results": rr}
        if any(rr.get(t) != "passed" for t in rids):
            reg["problems"].append(
                f"the recorded reproduction, as it was recorded, does not pass on the repair "
                f"(measurement {rec['measurement_id']}): "
                + ", ".join(f"{t} {rr.get(t)}" for t in rids if rr.get(t) != "passed"))


# Returns the original version's test files and conftest.py files (hidden directories and
# __pycache__ excluded).
def existing_tests(e) -> list[str]:
    tree = Path(e._tree_at(original(e)))
    out = []
    for p in sorted(tree.rglob("*.py")):
        rel = str(p.relative_to(tree))
        if any(part.startswith(".") or part == "__pycache__" for part in p.relative_to(tree).parts):
            continue
        if _is_test(rel) or p.name == "conftest.py":
            out.append(rel)
    return out


# Runs the pass-to-pass check: the original suite, as it was, on the original (measured
# once per run) and on the repair; leaves the result in facts["suite"].
async def _suite(e, name: str) -> None:
    cur = _current(e)
    cid, commit = cur.get("candidate_id", ""), cur.get("commit", "")
    files = existing_tests(e)
    tests = [f for f in files if _is_test(f)]
    suite: dict[str, Any] = {"candidate_id": cid, "commit": commit, "files": tests}
    e.facts["suite"] = suite
    if not tests:
        suite.update(ok=True, none=True, why="the original version has no tests to preserve")
        return
    orig = e.facts.get("suite_original") or {}
    if not orig.get("measurement_id"):
        rec = await _run(e, name, purpose="suite", cid="base", commit=original(e),
                         command="suite:original", argv=[*PYTEST, *tests])
        orig = {"measurement_id": rec["measurement_id"], "cases": _cases(e, rec),
                "exit_code": rec["exit_code"]}
        e.facts["suite_original"] = orig
    texts = {f: _text(e, original(e), f) or "" for f in files}
    rec = await _run(e, name, purpose="suite", cid=cid, commit=commit,
                     command=f"suite:repaired:{cid}", argv=[*PYTEST, *tests], extra=texts)
    now = _cases(e, rec)
    passing = sorted(k for k, v in (orig.get("cases") or {}).items() if v == "passed")
    broken = [k for k in passing if now.get(k) != "passed"]
    suite.update(original_measurement=orig["measurement_id"], measurement_id=rec["measurement_id"],
                 previously_passing=len(passing), still_passing=len(passing) - len(broken),
                 broken=broken[:40],
                 newly_passing=sorted(k for k, v in now.items() if v == "passed"
                                      and (orig.get("cases") or {}).get(k) not in (None, "passed"))[:40],
                 ok=not broken and bool(now or not passing))
    if not now and passing:
        suite["why"] = f"the suite wrote no readable report on the repair ({rec['measurement_id']})"


# Returns the existing tests the candidate removed or changed, against the original version
# and against the recorded reproduction (harness.decide.test_changes). Additions are not
# counted.
def weakened(e, cid: str, commit: str) -> list[str]:
    from harness.decide import test_changes

    files = list(_row(e, cid).get("files") or ())
    base = original(e)
    hits = test_changes.changed_tests(files=files, before=lambda p: _text(e, base, p),
                                      after=lambda p: _text(e, commit, p))
    out = [f"{c.path}::{c.name} {c.status}" for c in hits]
    rfiles = dict((e.facts.get("reproduction") or {}).get("files") or {})
    if rfiles:
        hits = test_changes.changed_tests(files=list(rfiles), before=lambda p: rfiles.get(p),
                                          after=lambda p: _text(e, commit, p))
        out += [f"{c.path}::{c.name} {c.status} (the recorded reproduction)" for c in hits]
    return out


# ------------------------------------------------------------------ checks

# The reproduction check: decides from the recorded run whether the symptom is reproduced
# on the original version. When it is, the reproduction becomes the repair base and the
# focus moves to fail-to-pass and pass-to-pass. When not, it records a check_failed finding
# with why and, when another attempt can help, a next action (a builder that committed
# nothing is not sent again).
# Side effects: updates facts, the candidate row, the ledger and progress.
def check_reproduction(e, name: str, st) -> None:
    from harness.loop import detectors, ledger

    f = e.facts
    att = dict(f.get("reproduction_attempt") or {})
    cur = _current(e)
    if f.get("built", 1) == 0:
        last = next((a for a in reversed(e.doc.get("attempts") or ()) if a.get("state") == "reproduce"),
                    {})
        att = {"candidate_id": "", "reproduced": False, "fixable": False,
               "why": "the builder committed no reproduction"
               + (f" ({last.get('why')})" if last.get("why") else "")}
    elif att.get("candidate_id") != cur.get("candidate_id"):
        att = {"candidate_id": cur.get("candidate_id", ""), "reproduced": False, "fixable": True,
               "why": "the reproduction was not run (no measurement for this commit)"}
    f.setdefault("reproduction_attempts", []).append(
        {k: att.get(k) for k in ("candidate_id", "measurement_id", "reproduced", "why", "results",
                                 "refused")})
    row = _row(e, str(att.get("candidate_id") or ""))
    if row:
        # Tests only, run on the original version: never a change the loop
        # offers (the run page says so, not "interrupted").
        row["outcome"] = "reproduction"
        # Said as it was: run on the original version only when it was (a
        # refused one never ran there).
        row["why"] = ("the reproduction, run on the original version" if att.get("measurement_id")
                      else "the reproduction") + (
            "" if att.get("reproduced") else
            f"; {'refused' if att.get('refused') else 'not accepted'}: "
            f"{att.get('why') or 'not reproduced'}")
    f["symptom_reproduced"] = bool(att.get("reproduced"))
    lg = e.doc["ledger"]
    if att.get("reproduced"):
        f["reproduction"] = att
        f["repair_base"] = {"candidate_id": att["candidate_id"], "commit": att["commit"]}
        f["repairable"] = False
        f["focus"] = ["P-fail-to-pass", "P-pass-to-pass"]
        for n in lg["next_actions"]:
            if n.get("open", True) and n["state"] == "reproduce":
                n["open"] = False
        e._progress(f"symptom reproduced on the original version ({att['measurement_id']})")
        return
    f["repairable"] = bool(att.get("fixable"))
    f["focus"] = ["P-reproduced"]
    why = str(att.get("why") or "not reproduced")
    f["not_reproduced_why"] = ("the reproduction was refused: " if att.get("refused") else "") + why
    refs = (f"rec:loop/measurements/{att['measurement_id']}/",) if att.get("measurement_id") else ()
    # Haskap's own check of the reproduction failed (refused as given, or its
    # run on the original version did not fail): a check's result, never a
    # claim without evidence (harness.loop.blocks reads these words).
    fid = e._finding(detectors.Finding("check_failed", ("P-reproduced",),
                                       ("Reproduction refused: " if att.get("refused")
                                        else "Not reproduced: ") + why, refs),
                     agent="builder", candidate_id=att.get("candidate_id") or "")
    for n in lg["next_actions"]:
        if n.get("open", True) and n["state"] == "reproduce":
            n["open"] = False
    if f["repairable"]:
        ledger.add_next_action(lg, assignee="builder", requirement_ids=["P-reproduced"],
                               from_findings=[fid], brief=f"The reproduction was not accepted: {why}",
                               state="reproduce", version=e.version + 1)


# The repair_verdict check: the repair's verdict from Haskap's runs (fail-to-pass,
# pass-to-pass, no weakened test). What remains goes back as findings and one next action;
# the same remaining failures as the last attempt are no progress. A repair that weakened
# tests is not built on: the current candidate goes back to the last repair base.
# Side effects: updates facts, attempts, the ledger, the current artifact and progress.
def check_repair(e, name: str, st) -> None:
    from harness.loop import detectors, ledger

    f = e.facts
    cur = _current(e)
    cid = cur.get("candidate_id", "")
    reg = f.get("regression") or {}
    suite = f.get("suite") or {}
    weak = list((f.get("weakened") or {}).get(cid) or ())
    failing: dict[str, list[str]] = {"P-fail-to-pass": [], "P-pass-to-pass": []}
    if reg.get("candidate_id") != cid:
        failing["P-fail-to-pass"].append("the regression check was not run on this repair")
    else:
        failing["P-fail-to-pass"] += list(reg.get("problems") or ())
    if suite.get("candidate_id") != cid:
        failing["P-pass-to-pass"].append("the original tests were not run on this repair")
    else:
        if suite.get("broken"):
            failing["P-pass-to-pass"].append(
                f"{len(suite['broken'])} of {suite.get('previously_passing')} tests that passed on "
                f"the original version fail on the repair (measurement {suite.get('measurement_id')}): "
                + ", ".join(suite["broken"][:8]))
        elif suite.get("why") and not suite.get("ok"):
            failing["P-pass-to-pass"].append(suite["why"])
    if weak:
        failing["P-pass-to-pass"].append(
            "the repair removes or changes existing tests, which are protected: "
            + ", ".join(weak[:8]) + "; restore them and repair the code instead")
    remaining = sorted(x for xs in failing.values() for x in xs)
    hist = f.setdefault("remaining_history", [])
    previous = hist[-1]["remaining"] if hist else None
    hist.append({"candidate_id": cid, "iteration": e.iteration, "remaining": remaining})
    f["remaining"] = remaining
    if previous is None or _shape(remaining) != _shape(previous):
        # The remaining failures changed: new information, so progress for the
        # patience bound.
        e._progress(f"remaining failures on {cid}: {len(remaining)}")
    for a in reversed(e.doc.get("attempts") or []):
        if a.get("candidate_id") == cid:
            a["outcome"] = "failed" if remaining else "verified"
            a["why"] = "; ".join(remaining)[:600]
            a["remaining"] = remaining[:12]
            break
    lg = e.doc["ledger"]
    for n in lg["next_actions"]:
        if n.get("open", True) and n["state"] == "repair":
            n["open"] = False
    if not remaining:
        f["verified"] = True
        f["repairable"] = False
        f["repair_base"] = {"candidate_id": cid, "commit": cur.get("commit", "")}
        return
    f["verified"] = False
    f["repairable"] = True
    fids = []
    for rid, xs in failing.items():
        for x in xs:
            fids.append(e._finding(detectors.Finding(
                "constraint_lost" if x.startswith("the repair removes or changes existing tests")
                else "unsupported_claim", (rid,), x[:1000]), agent="builder", candidate_id=cid))
    ids = [r for r, xs in failing.items() if xs]
    ledger.add_next_action(lg, assignee="builder", requirement_ids=ids, from_findings=fids,
                           brief="; ".join(remaining)[:2000], state="repair",
                           version=e.version + 1)
    if weak and f.get("repair_base"):
        # A refused repair is not built on: the next starts from the last
        # candidate that weakened nothing (the recorded reproduction at first).
        e.doc["artifacts"]["current"] = dict(f["repair_base"])
    elif not weak:
        f["repair_base"] = {"candidate_id": cid, "commit": cur.get("commit", "")}


# Returns the remaining failures without measurement and candidate ids (they change with
# every attempt; what fails may not), sorted.
def _shape(remaining: Sequence[str]) -> list[str]:
    import re

    pat = re.compile(r"\bm\d+-[0-9a-f]+\b|\bc\d+-[\w-]+\b|\bcandidate-[\w-]+\b")
    return sorted(pat.sub("", x) for x in remaining)


# ------------------------------------------------------------------ process items

# The P-reproduced predicate.
# Returns: (held, words, measurement refs); held is None while no reproduction has run.
def p_reproduced(e) -> tuple[bool | None, str, list[str]]:
    rep = e.facts.get("reproduction") or {}
    if rep.get("reproduced"):
        return True, (f"{', '.join(rep.get('tests') or [])} failed on the original version "
                      f"{original(e)[:12]}, run by Haskap"), [str(rep.get("measurement_id"))]
    tries = e.facts.get("reproduction_attempts") or []
    if not tries:
        return None, "no reproduction has been run yet", []
    return False, "not reproduced: " + str(tries[-1].get("why") or ""), \
        [str(t.get("measurement_id")) for t in tries if t.get("measurement_id")][:12]


# The P-fail-to-pass predicate over the current repair's regression record.
# Returns: (held, words, measurement refs); held is None while it has not been run on that
#   repair.
def p_fail_to_pass(e) -> tuple[bool | None, str, list[str]]:
    reg = e.facts.get("regression") or {}
    cid = _current(e).get("candidate_id", "")
    if reg.get("candidate_id") != cid or "before" not in reg:
        return None, "the regression check has not been run on the current repair", []
    refs = [reg["before"]["measurement_id"], reg["after"]["measurement_id"],
            *([reg["recorded"]["measurement_id"]] if reg.get("recorded") else [])]
    if reg.get("problems"):
        return False, "; ".join(reg["problems"])[:600], refs
    return True, (f"{len(reg['tests'])} regression test(s) fail on the original version and pass "
                  f"on {cid}"), refs


# The P-pass-to-pass predicate over the current repair's suite record and weakened tests.
# Returns: (held, words, refs); held is None while the suite has not been run on that repair.
def p_pass_to_pass(e) -> tuple[bool | None, str, list[str]]:
    suite = e.facts.get("suite") or {}
    cid = _current(e).get("candidate_id", "")
    if suite.get("candidate_id") != cid:
        return None, "the original tests have not been run on the current repair", []
    weak = list((e.facts.get("weakened") or {}).get(cid) or ())
    refs = [x for x in (suite.get("original_measurement"), suite.get("measurement_id")) if x]
    if weak:
        return False, "existing tests removed or changed: " + ", ".join(weak[:6]), refs
    if suite.get("none"):
        return True, suite.get("why") or "no tests to preserve", ["no existing tests"]
    if not suite.get("ok"):
        return False, (f"{len(suite.get('broken') or [])} previously passing test(s) fail"
                       if suite.get("broken") else suite.get("why") or "not shown"), refs
    return True, (f"all {suite.get('previously_passing')} tests that passed on the original "
                  f"version pass on {cid}"), refs


PREDICATES = {"reproduced_on_original": p_reproduced, "fail_to_pass": p_fail_to_pass,
              "pass_to_pass": p_pass_to_pass}


# ------------------------------------------------------------------ words

# Returns the change's effect as this loop shows it: Haskap's own fail-to-pass run (it
# stands for the build's revert-and-rerun), as (passed, words). Never None.
def efficacy(e, cid: str) -> tuple[bool, str] | None:
    reg = e.facts.get("regression") or {}
    if reg.get("candidate_id") != cid or "before" not in reg:
        return False, "Haskap's regression check was not run on this candidate"
    if reg.get("problems"):
        return False, "Haskap's regression check: " + "; ".join(reg["problems"])[:400]
    return True, (f"Haskap's regression check: {', '.join(reg['tests'][:6])} fail on the original "
                  f"version (measurement {reg['before']['measurement_id']}) and pass on this "
                  f"candidate (measurement {reg['after']['measurement_id']})")


# Returns what the builder is told beyond the state's assignment, by the state's schema:
# the diagnosis, reproduction or repair rules and the records so far.
def assignment_words(e, name: str, st) -> list[str]:
    f = e.facts
    out: list[str] = []
    if st.schema_ == "DiagnosisOut":
        out.append("Read the task's symptom and expected behaviour, the code it concerns and any "
                   "records in the repository (logs, earlier outputs, tests). State each "
                   "hypothesis about the cause with what bears on it; you change nothing now.")
    if st.schema_ == "ReproductionOut":
        out.append(
            "REPRODUCTION RULES: add test files only (test_*.py), and change nothing else. In "
            "ReproductionOut.tests name the pytest node ids ('tests/test_x.py::test_name') that "
            "show the symptom. Haskap runs exactly those, with python -m pytest from the "
            "repository root, on a fresh copy of the original version with only your test files "
            "added: each must fail there, in its body (an assertion or the error the symptom "
            "is), not in setup or by not importing. If you cannot reproduce the symptom, say so "
            "and commit nothing: that is a valid finding.")
        diag = f.get("diagnosis") or {}
        if diag:
            out.append("Your inspection: " + json.dumps(diag)[:2000])
    if st.schema_ == "RepairOut":
        rep = f.get("reproduction") or {}
        if rep:
            out.append("THE RECORDED REPRODUCTION (Haskap ran it on the original version, "
                       f"measurement {rep.get('measurement_id')}): "
                       + "; ".join(f"{t} failed" + (f": {m}" if (m := (rep.get('messages') or {}).get(t))
                                                     else "") for t in rep.get("tests") or ()))
        out.append(
            "REPAIR RULES: make a focused change to the code that causes the symptom. Name your "
            "regression check in RepairOut.regression_tests (pytest node ids; the recorded "
            "reproduction counts too, and may be all of it). Haskap then runs, each in a fresh "
            "copy: your regression check on the original version (each test must fail) and on "
            "your version (each must pass); the recorded reproduction, as recorded, on your "
            "version (it must pass); and every test of the original version, as it was, on your "
            "version (each that passed must still pass). Existing tests and the recorded "
            "reproduction are protected: deleting, skipping, renaming or loosening one refuses "
            "the repair. You may add tests. Saying it passes is not evidence; Haskap's runs are.")
        hs = [h for h in e.doc.get("hypotheses") or ()]
        if hs:
            out.append("Hypotheses so far: " + "; ".join(
                f"{h['id']} ({h.get('status')}): {h.get('statement', '')[:200]}" for h in hs[:8]))
        if f.get("remaining"):
            out.append("STILL FAILING after the last attempt: " + "; ".join(f["remaining"])[:2000])
    return out


# Returns the loop's outcome in words from the records for negative_result, completed and
# resources_exhausted; "" otherwise (the engine's own words are used).
def outcome_detail(e, kind: str) -> str:
    f = e.facts
    rep = f.get("reproduction") or {}
    if kind == "negative_result":
        tries = f.get("reproduction_attempts") or []
        return (f"no reproduction failed on the original version in {len(tries)} attempt(s); "
                "no repair was made. Last: "
                + str(f.get("not_reproduced_why") or (tries[-1].get("why") if tries else
                                                      "no reproduction")))
    if kind == "completed":
        reg, suite = f.get("regression") or {}, f.get("suite") or {}
        cid = _current(e).get("candidate_id", "")
        kept = (f"all {suite.get('previously_passing')} previously passing tests still pass "
                f"({suite.get('original_measurement')}, {suite.get('measurement_id')})"
                if not suite.get("none") else suite.get("why", ""))
        return (f"Reproduced on the original version ({rep.get('measurement_id')}); repaired by "
                f"{cid}: its regression check fails on the original "
                f"({(reg.get('before') or {}).get('measurement_id')}) and passes on the repair "
                f"({(reg.get('after') or {}).get('measurement_id')}); {kept}. "
                f"Every required item is verified.")
    if kind == "resources_exhausted":
        state = (e.doc.get("workflow") or {}).get("state")
        left = "; ".join(f.get("remaining") or ())[:800] or "see the ledger"
        if state == "no_progress":
            hist = f.get("remaining_history") or []
            return (f"No progress: the remaining failures stopped changing over the last "
                    f"{min(len(hist), int(e.doc['bounds']['limits'].get('patience', 1)) + 1)} "
                    f"repair attempts. Still failing: {left}")
        if f.get("remaining"):
            return f"Stopped by a bound with the repair not verified. Still failing: {left}"
    return ""
