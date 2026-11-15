# tests/planning/test_chaining.py
# Purpose: Checks that a revision round's worktrees are cut from its baseline and that the gate
#   and the scans read the diff that would ship.
# Used by: pytest (scripts/run_tests.py collects it).
# A revision round starts every builder from one baseline (harness.pipeline.Chain), and its
# candidates' diffs start at the task base, so the gate and the scans see everything that would
# ship, a baseline's denylisted path included. These tests use real git worktrees and read the
# source of harness/agents/sdk_stages.py and harness/pipeline.py with ast;
# tests/execution/test_repair_rounds.py builds rounds through the real stage.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.models import BuildResult, Diff, SuiteResults
from harness.runtime import git_ops
from harness.runtime.greenfield import ensure, is_root_commit

ROOT = Path(__file__).resolve().parents[2]


# A git repository with one seed commit, created by greenfield.ensure under tmp_path.
@pytest.fixture
def project(tmp_path):
    return ensure(objective="chain demo", root=tmp_path / "p")


# Writes files into the worktree, stages everything and commits it with message.
# Returns: the sha of the new HEAD commit.
# Side effects: writes files and creates a commit in the worktree.
def _commit(worktree, files: dict[str, str], message: str) -> str:
    for name, body in files.items():
        (Path(worktree.path) / name).write_text(body)
    subprocess.run(["git", "-C", str(worktree.path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(worktree.path), "commit", "-qm", message],
                   check=True)
    return subprocess.run(["git", "-C", str(worktree.path), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()


# --------------------------------------------------------------------------
# The gate judges what would ship
# --------------------------------------------------------------------------

# BuildResult.gate_diff is the candidate's own diff object, which already starts at the task base.
def test_gate_diff_is_the_candidate_s_diff():
    build = BuildResult(
        builder_id="b", approach_id="A", branch="br", model="m", family="f",
        diff=Diff(patch="p", files=("a.py",), lines_changed=1),
        test_results=SuiteResults(passed=True, command="t", summary="s"),
        worktree_path="/tmp/x")
    assert build.gate_diff is build.diff


# --------------------------------------------------------------------------
# The greenfield exemption falls away on its own
# --------------------------------------------------------------------------

# A worktree cut from a baseline commit has a parent, so is_root_commit stops treating it as a
# fresh project; the first worktree, cut from the seed commit, still counts as a root commit.
def test_a_baseline_ends_the_greenfield_exemption(project, tmp_path):
    w1 = git_ops.create_worktree(repo=project, root=tmp_path / "w",
                                 branch="harness/r1/aaaaaaaaaa")
    assert is_root_commit(project, w1.base_ref) is True
    sha1 = _commit(w1, {"impl.py": "x = 1\n"}, "r1")

    w2 = git_ops.create_worktree(repo=project, root=tmp_path / "w",
                                 branch="harness/r2/bbbbbbbbbb", base_ref=sha1)
    assert is_root_commit(project, w2.base_ref) is False


# --------------------------------------------------------------------------
# Wiring
# --------------------------------------------------------------------------
# Every piece above can be correct while nothing calls it. These assert the
# connections, because a base_ref that is never passed, or a gate that reads
# another diff, leave the pieces passing and the feature absent.

# Returns the ast node of the first function or async function named name in the repository
# file at path (relative to the checkout root).
def _fn(path: str, name: str):
    import ast

    src = (ROOT / path).read_text()
    return next(n for n in ast.walk(ast.parse(src))
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name == name)


# In sdk_stages._build_stage, base_ref is assigned from an attribute (the chain's base_ref) and
# passed on as create_worktree(base_ref=base_ref).
def test_the_build_stage_cuts_from_the_baseline():
    import ast

    fn = _fn("harness/agents/sdk_stages.py", "_build_stage")

    base = next(
        n for n in ast.walk(fn) if isinstance(n, ast.Assign)
        and any(getattr(t, "id", "") == "base_ref" for t in n.targets))
    attrs = {a.attr for a in ast.walk(base.value) if isinstance(a, ast.Attribute)}
    assert "base_ref" in attrs, (
        f"base_ref is set from {ast.dump(base.value)[:60]}, so worktrees are "
        "not cut from the revision round's baseline")

    passed = next(
        k.value for c in ast.walk(fn) if isinstance(c, ast.Call)
        and getattr(c.func, "id", "") == "create_worktree"
        for k in c.keywords if k.arg == "base_ref")
    assert isinstance(passed, ast.Name) and passed.id == "base_ref"


# pipeline.py calls evaluate(diff=...gate_diff), and scan_secrets and extract_dependency_changes
# read only gate_diff, so they all judge the cumulative change from the task base.
def test_the_gate_and_the_scans_read_what_would_ship():
    import ast

    src = (ROOT / "harness/pipeline.py").read_text()
    # The automated checks moved to harness/checks/candidate.py: read with it.
    tree = ast.Module(body=[*ast.parse(src).body, *ast.parse(
        (ROOT / "harness/checks/candidate.py").read_text()).body], type_ignores=[])

    evaluated = next(
        k.value for c in ast.walk(tree) if isinstance(c, ast.Call)
        and getattr(c.func, "id", "") == "evaluate"
        for k in c.keywords if k.arg == "diff")
    assert getattr(evaluated, "attr", "") == "gate_diff", (
        "the gate judges this round's delta, so a denylisted path from an "
        "earlier round is never re-checked")

    scanned = {
        getattr(c.args[0].value, "attr", "")
        for c in ast.walk(tree) if isinstance(c, ast.Call)
        and getattr(c.func, "id", "") in ("scan_secrets",
                                          "extract_dependency_changes")
        and c.args and isinstance(c.args[0], ast.Attribute)
    }
    assert scanned == {"gate_diff"}, (
        f"the scans read {scanned}; a secret carried forward from an earlier "
        "round would stop being seen")
