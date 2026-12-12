# tests/review_gate/test_mechanical_checks_enforce.py
# Purpose: Checks that the gate's mechanical checks (harness.checks.gate) refuse what they
#   exist to refuse, each beside a passing control: approval (no person's approval, reviews of
#   another diff), scope (protected inputs, C-quoted denylisted paths, undeclared files shown
#   not refused) and evidence (a missing required result).
# Used by: pytest (scripts/run_tests.py collects it).
#
# No model is asked anything.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.checks.gate import (
    evaluate,
    outside_declared,
    protected_hits,
    resolve_consensus,
)
from harness.models import (
    BuildResult,
    Diff,
    ReviewVerdict,
    Role,
    SuiteResults,
    Verdict,
)


# Returns a consensus of two passing reviews of the diff with sha `sha`.
def _verdicts(sha: str):
    return resolve_consensus(branch="b", verdicts=[
        ReviewVerdict(role=role, verdict=Verdict.PASS, reasoning="r", model="m", family="f",
                      diff_sha256=sha)
        for role in (Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER)])


OK = {"tests": True, "secrets_scan": True, "dependency_scan": True, "efficacy": True}


# Runs the gate on `diff` with all checks passing, human approval and fresh reviews by
# default; `kw` overrides them. Returns: the gate result.
def _gate(config, diff, **kw):
    kw.setdefault("check_results", OK)
    kw.setdefault("human_approved", True)
    kw.setdefault("outcome", _verdicts(diff.sha256))
    return evaluate(diff=diff, config=config.gate, **kw)


# Returns the names of the gate result's failed checks.
def _failed(result) -> set[str]:
    return {f.check for f in result.failures}


# Runs `git -C cwd args...`. Returns: stdout. Errors: CalledProcessError on failure.
def _git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True).stdout


# --------------------------------------------------------------------------
# Approval
# --------------------------------------------------------------------------

# Checks that the gate passes with approval and fails only human_approval without it.
def test_the_gate_refuses_without_a_persons_approval(config, diff):
    assert _gate(config, diff).passed
    assert _failed(_gate(config, diff, human_approved=False)) == {"human_approval"}


# Checks that passes recorded for another diff's sha fail verdict_freshness.
def test_the_gate_refuses_reviews_of_another_diff(config, diff):
    assert "verdict_freshness" in _failed(_gate(config, diff, outcome=_verdicts("0" * 64)))


# --------------------------------------------------------------------------
# Scope
# --------------------------------------------------------------------------

# Checks, per changed path, that a change, move or differently spelled path of a
# protected file or folder fails protected_files, while siblings, longer folder names
# and glob-like non-matches do not; names are literal, not globs.
@pytest.mark.parametrize("files, hit", [
    (("data/a.zip",), True),                     # changed
    (("data/a.zip", "data/b.zip"), True),        # moved (--no-renames: old path deleted)
    (("inputs/raw/x.step",), True),              # under a protected folder
    (("./data/a.zip",), True),                   # spelled differently
    (("data/a.zip.bak",), False),                # a sibling, not the file
    (("inputs/rawer/x.step",), False),           # a folder with a longer name
    (("data/a[1].zip",), True),                  # literal, not a glob
    (("data/a1.zip",), False),
])
def test_a_protected_input_is_refused_whenever_it_changes(config, files, hit):
    protected = ("data/a.zip", "inputs/raw", "data/a[1].zip")
    d = Diff(patch="p", files=files, lines_changed=1)
    r = _gate(config, d, protected_files=protected)
    assert ("protected_files" in _failed(r)) is hit, r.findings
    assert bool(protected_hits(files, protected)) is hit


# Checks that the gate adds no protected_files finding when no inputs are protected.
def test_no_protected_finding_without_protected_inputs(config, diff):
    assert not any(f.check == "protected_files" for f in _gate(config, diff).findings)


# Checks that files outside the ticket's declared files give a ticket_scope finding
# without failing the gate, and outside_declared lists them.
def test_files_outside_the_tickets_lists_are_shown_not_refused(config, diff):
    d = Diff(patch="p", files=("src/paginate.py", "tests/test_paginate.py"), lines_changed=4)
    r = _gate(config, d, declared_files=("src/paginate.py",))
    scope = [f for f in r.findings if f.check == "ticket_scope"]
    assert r.passed and len(scope) == 1 and "tests/test_paginate.py" in scope[0].detail
    assert not [f for f in _gate(config, d, declared_files=d.files).findings
                if f.check == "ticket_scope"]
    assert outside_declared(("src/x/y.py", "a.py"), ("src/x",)) == ("a.py",)


# Provides a committed project with a buggy src/paginate.py and a data/input.zip.
@pytest.fixture
def project(tmp_path) -> Path:
    r = tmp_path / "project"
    (r / "src").mkdir(parents=True)
    (r / "data").mkdir()
    (r / "src" / "paginate.py").write_text("def last_page(n, per):\n    return (n // per) - 1\n", encoding="utf-8")
    (r / "data" / "input.zip").write_bytes(b"PK\x03\x04original")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    _git(r, "config", "user.email", "t@t"); _git(r, "config", "user.name", "t")
    _git(r, "add", "-A"); _git(r, "commit", "-qm", "init")
    return r


# --------------------------------------------------------------------------
# Evidence
# --------------------------------------------------------------------------

# Returns a BuildResult for `diff` whose suite results are `suite`.
def _build(diff, **suite) -> BuildResult:
    return BuildResult(builder_id="builder-a", approach_id="A1", branch="b", model="m",
                       family="f", diff=diff, worktree_path="/nowhere",
                       test_results=SuiteResults(command="pytest", summary="", **suite))


# Checks that a required check missing from the results fails the gate.
def test_a_required_check_with_no_result_is_refused(config, diff):
    r = _gate(config, diff, check_results={k: v for k, v in OK.items() if k != "tests"},
              also_required=("tests",))
    assert "required_check:tests" in _failed(r)


