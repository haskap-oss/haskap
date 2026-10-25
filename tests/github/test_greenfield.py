# tests/github/test_greenfield.py
# Purpose: Checks starting a new project (harness.runtime.greenfield) and the one round that
#   cannot be efficacy-checked: a candidate whose base has no test suite is exempted
#   explicitly and countably, and only then.
# Used by: pytest (scripts/run_tests.py collects it).
# Efficacy reverts a candidate's source and tests to its base commit and runs the suite
#   again. A new project creates that base but has no prior behaviour, so its first round is
#   exempted. The exemption rests on the measured fact (the baseline run at the candidate's
#   base collected no tests), not on the base being a root commit: a repository squashed to
#   one commit is a root commit with a full tree and a working suite.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.config import load_config
from harness.models import BuildResult, Diff, SuiteResults
from harness.pipeline import automated_checks, efficacy_check_result
from harness.runtime import greenfield

ROOT = Path(__file__).resolve().parents[2]


# Per test: the gate configuration of config/pipeline.yaml.
@pytest.fixture
def gate():
    return load_config(ROOT / "config/pipeline.yaml").gate


# Returns: a passing BuildResult with the given efficacy outcome and detail and base flags.
def _build(outcome="could_not_run", detail="suite collected no tests",
           base_is_root=False, base_has_no_suite=False):
    return BuildResult(
        base_ref="0" * 40, base_is_root=base_is_root,
        base_has_no_suite=base_has_no_suite,
        builder_id="b", approach_id="A", branch="br", model="m", family="f",
        diff=Diff(patch="p", files=("a.py",), lines_changed=1),
        test_results=SuiteResults(passed=True, command="t", summary="s"),
        worktree_path="/tmp/x", efficacy_outcome=outcome,
        efficacy_detail=detail)


# --------------------------------------------------------------------------
# Creating the project
# --------------------------------------------------------------------------

# Checks that ensure creates a named project directory with a commit, a README and a tests
#   directory (so the runner reports no tests rather than a missing directory).
def test_a_project_is_a_real_repository_with_a_real_commit(tmp_path):
    proj = greenfield.ensure(objective="build a CSV parser", root=tmp_path)
    assert proj == tmp_path / "csv-parser"
    assert greenfield.has_commits(proj)
    assert (proj / "README.md").exists()
    assert (proj / "tests").is_dir(), (
        "the configured runner needs a suite directory to report 'no tests' "
        "rather than 'no such directory'")


# Checks that ensure called twice for the same objective returns the same project with
#   exactly one commit.
def test_creating_is_idempotent(tmp_path):
    first = greenfield.ensure(objective="build a CSV parser", root=tmp_path)
    head = subprocess.run(["git", "-C", str(first), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout
    second = greenfield.ensure(objective="build a CSV parser", root=tmp_path)
    assert second == first
    again = subprocess.run(["git", "-C", str(second), "rev-parse", "HEAD"],
                           capture_output=True, text=True, check=True).stdout
    assert again == head, "a second call made a second commit"
    # Counted, not just compared. Re-seeding writes no new files, so `git
    # commit` finds nothing staged and fails quietly: HEAD is unchanged for
    # the wrong reason, and comparing it alone passes either way.
    count = subprocess.run(["git", "-C", str(second), "rev-list", "--count", "HEAD"],
                           capture_output=True, text=True, check=True).stdout.strip()
    assert count == "1", f"the project has {count} commits"


# Checks that the first commit succeeds without a home directory or global git config.
def test_the_commit_does_not_depend_on_a_global_git_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "nonexistent"))
    proj = greenfield.ensure(objective="a thing", root=tmp_path / "p")
    assert greenfield.has_commits(proj)


# Checks that slug_for turns objectives into short readable directory names, with "project"
#   for an empty one.
@pytest.mark.parametrize("objective,expected", [
    ("build a CSV parser", "csv-parser"),
    ("Fix the retry loop that drops the last error", "fix-retry-loop-drops"),
    ("", "project"),
])
def test_the_directory_name_is_readable(objective, expected):
    assert greenfield.slug_for(objective) == expected


# --------------------------------------------------------------------------
# The exemption, and its edge
# --------------------------------------------------------------------------

# Checks that is_root_commit is true for the new project and false after a second commit.
def test_a_root_commit_is_recognised_and_a_later_one_is_not(tmp_path):
    proj = greenfield.ensure(objective="thing", root=tmp_path)
    assert greenfield.is_root_commit(proj) is True

    (proj / "x.py").write_text("y = 1\n")
    subprocess.run(["git", "-C", str(proj), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(proj), "commit", "-qm", "second"], check=True)
    assert greenfield.is_root_commit(proj) is False, (
        "round two has a base and must be checked normally")


# Checks that a root-commit base whose baseline has a suite is not exempted and is reported
#   like any suite that could not run.
def test_a_root_commit_alone_buys_no_exemption(gate):
    ok, why = efficacy_check_result(
        _build(base_is_root=True, base_has_no_suite=False), gate)
    assert not ok, "a root commit was exempted without an empty baseline"
    # Said as any other suite that could not run, root commit or not.
    assert why == efficacy_check_result(_build(base_is_root=False), gate)[1]


# Checks that an unverified outcome (the suite ran and the candidate's test did not catch
#   the bug) fails even on a base without a suite.
def test_the_exemption_does_not_cover_a_candidate_that_simply_failed(gate):
    ok, why = efficacy_check_result(
        _build(outcome="unverified", detail="the test passed either way",
               base_is_root=True, base_has_no_suite=True), gate)
    assert not ok, why


# Checks that an exempted efficacy check passes with a reason of its own, recorded in the
#   check details, distinct from a verified pass.
def test_the_exemption_is_visible_rather_than_a_silent_pass(gate):
    checks = automated_checks(_build(base_has_no_suite=True), gate)
    assert checks["efficacy"] is True
    reason = checks["_details"]["efficacy"]
    # Reported as the exemption it is, not as an ordinary pass.
    verified = efficacy_check_result(_build(outcome="verified"), gate)[1]
    assert reason and reason != verified and checks["_efficacy_detail"] == reason, (
        f"the exemption is not reported anywhere in {checks}")


# Checks that an exempted round still runs every other automated check, and that a leaked
#   key still fails the secrets scan.
def test_every_other_check_still_applies_on_a_greenfield_round(gate):
    build = _build(base_has_no_suite=True)
    checks = automated_checks(build, gate)
    assert set(checks) >= {"tests", "secrets_scan", "dependency_scan", "efficacy"}
    # `scan_secrets` reads added lines of a patch, so this has to be one.
    patch = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n"
             "@@ -0,0 +1 @@\n+AKIAIOSFODNN7EXAMPLE\n")
    leaked = build.model_copy(update={
        "diff": Diff(patch=patch, files=("a.py",), lines_changed=1)})
    assert automated_checks(leaked, gate)["secrets_scan"] is False, (
        "the exemption relaxed a check it has nothing to do with")


# --------------------------------------------------------------------------
# Greenfield is not a way around --self
# --------------------------------------------------------------------------

# Checks that a greenfield target is created under the project root, never the harness
#   checkout.
def test_greenfield_does_not_target_the_harness(tmp_path):
    import argparse

    from harness.cli import _greenfield_target

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"project_root": tmp_path})
    args = argparse.Namespace(repo=None, self_target=False,
                              objective="build something", ticket=None)
    target = _greenfield_target(args, config)
    from harness.decide.repo_target import harness_root

    assert target != harness_root()
    assert Path(target).is_relative_to(tmp_path)


# Checks that naming a repository or --self gives no greenfield target.
def test_naming_a_target_turns_greenfield_off(tmp_path):
    import argparse

    from harness.cli import _greenfield_target

    config = load_config(ROOT / "config/pipeline.yaml")
    assert _greenfield_target(
        argparse.Namespace(repo=str(tmp_path), self_target=False,
                           objective="", ticket=None), config) is None
    assert _greenfield_target(
        argparse.Namespace(repo=None, self_target=True,
                           objective="", ticket=None), config) is None


# Checks that run --ticket targets the project recorded in the ticket's spec session.
def test_a_ticket_lands_on_the_project_its_conversation_was_about(tmp_path):
    import argparse

    from harness.cli import _greenfield_target
    from harness.decide import spec_session

    tickets = tmp_path / "tickets"
    (tickets / "sessions").mkdir(parents=True)
    ticket = tickets / "0001-T-1.md"
    ticket.write_text("# T-1: x")
    project = tmp_path / "projects" / "the-one"
    project.mkdir(parents=True)

    session = spec_session.Session(session_id="spec-abcdef123456",
                                   objective="o")
    session.ticket_path = str(ticket)
    session.repo_path = str(project)
    spec_session.save(session, tickets)

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"project_root": tmp_path / "projects"})
    args = argparse.Namespace(repo=None, self_target=False, objective="",
                              ticket=str(ticket), tickets_root=str(tickets))
    assert _greenfield_target(args, config) == project


# Checks that _greenfield_target with create=False creates no directory.
def test_preflight_reports_greenfield_without_creating_anything(tmp_path):
    import argparse

    from harness.cli import _greenfield_target

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"project_root": tmp_path / "nothing-here"})
    args = argparse.Namespace(repo=None, self_target=False,
                              objective="build a thing", ticket=None)
    _greenfield_target(args, config, create=False)
    assert not (tmp_path / "nothing-here").exists()


# Checks from the real parser that only run and spec opt in to creating a project; audit,
#   metrics, weekly, prune, ui and resume do not.
@pytest.mark.parametrize("argv", [["audit", "r"], ["metrics", "r"], ["weekly"], ["prune"],
                                  ["ui"], ["resume", "r"]])
def test_only_run_and_spec_may_create_a_project(argv):
    from harness.cli import build_parser

    parser = build_parser()
    assert not getattr(parser.parse_args(argv), "_greenfield_create", False), (
        f"{argv[0]} may create a project")
    assert parser.parse_args(["run"])._greenfield_create is True
    assert parser.parse_args(["spec", "x"])._greenfield_create is True

# Checks through real worktrees that is_root_commit is asked about each candidate's base:
#   true for a candidate cut from the root commit, false for one cut from a commit with a
#   parent.
def test_the_exemption_is_keyed_to_the_candidates_own_base(tmp_path):
    from harness.runtime import git_ops
    from harness.runtime.greenfield import is_root_commit

    proj = greenfield.ensure(objective="thing", root=tmp_path)
    first = git_ops.create_worktree(repo=proj, root=tmp_path / "w1",
                                    branch="harness/run-1-r1/aaaaaaaaaa")
    assert is_root_commit(proj, first.base_ref) is True

    subprocess.run(["git", "-C", str(proj), "commit", "-q", "--allow-empty",
                    "-m", "second"], check=True)
    later = git_ops.create_worktree(repo=proj, root=tmp_path / "w2",
                                    branch="harness/run-1-r2/bbbbbbbbbb")
    assert is_root_commit(proj, later.base_ref) is False, (
        "a candidate cut from a commit with a parent still looks greenfield")


# Checks that _config_for on a Namespace without the opt-in flag creates no project
#   directory.
def test_a_command_that_does_not_opt_in_creates_nothing(tmp_path, monkeypatch):
    import argparse

    from harness.cli import _config_for

    monkeypatch.setenv("HOME", str(tmp_path))
    args = argparse.Namespace(
        config=str(ROOT / "config/pipeline.yaml"), repo=None,
        self_target=False, test_command=None, objective="", ticket=None)
    _config_for(args)
    assert not (tmp_path / "haskap-projects").exists(), (
        "a command that did not opt in started a project")


# Checks that ensure does not re-seed a project that already has commits (a deleted README
#   stays deleted).
def test_an_existing_project_is_left_alone(tmp_path):
    proj = greenfield.ensure(objective="thing", root=tmp_path)
    (proj / "README.md").unlink()
    subprocess.run(["git", "-C", str(proj), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(proj), "commit", "-qm", "drop readme"],
                   check=True)

    greenfield.ensure(objective="thing", root=tmp_path)
    assert not (proj / "README.md").exists(), (
        "ensure re-seeded a project that already had commits")


# Checks in harness/agents/sdk_stages.py that is_root_commit is called with two arguments,
#   the second the worktree's base_ref (with one argument it answers about HEAD, which does
#   not move during a run).
def test_the_base_asked_about_is_the_candidates_own():
    import ast

    src = (ROOT / "harness/agents/sdk_stages.py").read_text()
    call = next(n for n in ast.walk(ast.parse(src))
                if isinstance(n, ast.Call)
                and getattr(n.func, "id", "") == "is_root_commit")
    assert len(call.args) == 2, (
        "is_root_commit is called with one argument, so it answers about HEAD "
        "rather than about this candidate's base")
    ref = call.args[1]
    assert isinstance(ref, ast.Attribute) and ref.attr == "base_ref", (
        f"asked about {ast.dump(ref)[:60]} rather than the worktree's base_ref")


# Checks that harness/pipeline.py records efficacy_exempted and that EfficacyExempted
#   requires both reason and detail, so exemptions can be counted by reason.
def test_both_kinds_of_exemption_carry_a_reason():
    import ast

    from harness.record.events import EfficacyExempted
    from tests.support.audit_source import recorded

    src = (ROOT / "harness/pipeline.py").read_text()
    assert "efficacy_exempted" in recorded(ast.parse(src)), (
        "nothing records an exemption")
    # One class, so one shape; both fields required, so neither kind can omit
    # them.
    fields = EfficacyExempted.model_fields
    assert fields["reason"].is_required() and fields["detail"].is_required()


# Checks that every BuildResult constructed in harness/agents/sdk_stages.py passes base_ref
#   and base_is_root.
def test_every_candidate_records_the_base_it_was_cut_from():
    import ast

    src = (ROOT / "harness/agents/sdk_stages.py").read_text()
    built = [n for n in ast.walk(ast.parse(src))
             if isinstance(n, ast.Call)
             and getattr(n.func, "id", "") == "BuildResult"]
    assert built, "no BuildResult is constructed in the build stage"
    for call in built:
        keys = {k.arg for k in call.keywords}
        assert {"base_ref", "base_is_root"} <= keys, (
            f"a BuildResult is constructed with {sorted(keys)} and no base")


# Checks on a real repository with a working suite, squashed to one root commit, that
#   efficacy finds the suite at base and the candidate is not exempted.
def test_a_squashed_repository_with_a_suite_is_not_exempt(tmp_path):
    import sys

    from harness.decide.efficacy import check
    from harness.runtime.greenfield import is_root_commit

    repo = tmp_path / "squashed"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "src" / "m.py").write_text("def half(n):\n    return n // 2\n")
    (repo / "tests" / "test_m.py").write_text(
        "from src.m import half\n\ndef test_h():\n    assert half(4) == 2\n")

    # Returns: the completed git -C repo process with args, output captured.
    # Errors: Raises subprocess.CalledProcessError when check and git fails.
    def git(*args, check=True):
        return subprocess.run(["git", "-C", str(repo), *args], check=check,
                              capture_output=True, text=True)

    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    git("config", "user.email", "t@t.t")
    git("config", "user.name", "t")
    git("add", "-A")
    git("commit", "-qm", "first")
    (repo / "src" / "extra.py").write_text("X = 1\n")
    git("add", "-A")
    git("commit", "-qm", "second")

    # The squash, exactly as `git reset --soft <root> && git commit --amend`.
    root = git("rev-list", "--max-parents=0", "HEAD").stdout.strip()
    git("reset", "--soft", root)
    git("commit", "--amend", "-qm", "squashed")
    base = git("rev-parse", "HEAD").stdout.strip()

    assert is_root_commit(repo, base) is True, "precondition: the base is a root commit"
    assert (repo / "tests" / "test_m.py").exists(), "precondition: the suite survived"

    # A candidate that edits the source and adds a test which does not catch it.
    (repo / "src" / "m.py").write_text("def half(n):\n    return round(n / 2)\n")
    (repo / "tests" / "test_new.py").write_text(
        "from src.m import half\n\ndef test_r():\n    assert half(4) == 2\n")

    result = check(worktree=repo, base_ref=base,
                   files=("src/m.py", "tests/test_new.py"),
                   test_command=f"{sys.executable} -m pytest -q")
    assert result.base_has_no_suite is False, (
        "a squashed repo with a working suite was read as having none")

    build = _build(outcome=result.outcome, detail=result.reason,
                   base_is_root=True, base_has_no_suite=result.base_has_no_suite)
    ok, why = efficacy_check_result(build, load_config(ROOT / "config/pipeline.yaml").gate)
    assert not ok, f"a squashed repository was exempted from efficacy: {why}"


# Checks that exemption_reason is no_suite_at_base when the base has no suite and
#   already_failing otherwise, whether or not the base is a root commit.
def test_the_recorded_reason_names_the_fact_that_excused_the_candidate():
    from harness.pipeline import exemption_reason

    assert exemption_reason(_build(base_has_no_suite=True)) == "no_suite_at_base"
    assert exemption_reason(
        _build(base_has_no_suite=True, base_is_root=True)) == "no_suite_at_base"
    # A root commit whose baseline ran: not this exemption, and not this name.
    assert exemption_reason(
        _build(base_is_root=True, base_has_no_suite=False)) == "already_failing"
    assert exemption_reason(_build()) == "already_failing"
