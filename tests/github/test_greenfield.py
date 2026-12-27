# tests/github/test_greenfield.py
# Purpose: Checks starting a new project (harness.runtime.greenfield): a real repository with a
#   commit, made once, named from the task, and never the harness itself or a named target.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.config import load_config
from harness.runtime import greenfield

ROOT = Path(__file__).resolve().parents[2]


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


# Checks that a new project's first commit is by the person, says what it is and nothing of Haskap
#   (nor does a file of it), and that nobody's name is written to its configuration: the person's own
#   later commits there are by whoever their git says.
def test_the_first_commit_is_the_persons(tmp_path, monkeypatch):
    from harness.github import person

    git = lambda *a: subprocess.run(["git", "-C", str(proj), *a], capture_output=True, text=True, check=True).stdout
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(name)
    mine = tmp_path / "gitconfig"
    mine.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(mine))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(person, "_computer_account", lambda: ("Ada Lovelace", "ada"))
    proj = greenfield.ensure(objective="a thing", root=tmp_path / "p")
    assert git("log", "--format=%an <%ae>|%cn <%ce>|%B").strip() == (
        "Ada Lovelace <ada@localhost>|Ada Lovelace <ada@localhost>|Initial commit")
    assert "user." not in git("config", "--local", "--list") and mine.read_text() == ""
    said = "".join(p.read_text() for p in proj.rglob("*") if p.is_file() and ".git" not in p.parts).lower()
    assert "haskap" not in said and "harness" not in said and (proj / "README.md").read_text() == "# thing\n"
    mine.write_text("[user]\n\tname = Ada G\n\temail = ada@global.example\n")
    (proj / "x.txt").write_text("x\n")
    git("add", "-A")
    git("commit", "-qm", "Mine")
    assert git("log", "-1", "--format=%an <%ae>").strip() == "Ada G <ada@global.example>"
    other = greenfield.ensure(objective="another", root=tmp_path / "p")
    said = subprocess.run(["git", "-C", str(other), "log", "--format=%an <%ae>"], capture_output=True, text=True,
                          check=True).stdout
    assert said.strip() == "Ada G <ada@global.example>"


# Checks that opening a project an older Haskap made takes its name out of the configuration, and
#   makes no commit.
def test_an_older_projects_configuration_loses_the_old_name(tmp_path):
    proj = greenfield.ensure(objective="a thing", root=tmp_path)
    for k, v in (("user.name", "haskap harness"), ("user.email", "harness@localhost"), ("user.signingkey", "K")):
        subprocess.run(["git", "-C", str(proj), "config", k, v], check=True)
    head = (proj / ".git" / "refs" / "heads").iterdir().__next__().read_text()
    assert greenfield.ensure(objective="a thing", root=tmp_path) == proj
    kept = subprocess.run(["git", "-C", str(proj), "config", "--local", "--get-regexp", "^user"],
                          capture_output=True, text=True, check=True).stdout
    assert kept == "user.signingkey K\n"
    assert (proj / ".git" / "refs" / "heads").iterdir().__next__().read_text() == head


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
# Greenfield is not a way around --self
# --------------------------------------------------------------------------

# Checks that a greenfield target is created under the project root, never the harness
#   checkout.
def test_greenfield_does_not_target_the_harness(tmp_path):
    import argparse

    from harness.cli import _greenfield_target

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"project_root": tmp_path})
    args = argparse.Namespace(objective="build something", ticket=None)
    target = _greenfield_target(args, config)
    from harness.checks.repo_target import harness_root

    assert target != harness_root()
    assert Path(target).is_relative_to(tmp_path)


# Checks that Haskap takes no folder to work on from its command line: a repository is chosen
# from GitHub in the page.
@pytest.mark.parametrize("flag", [["--repo", "/tmp"], ["--self"]])
def test_no_folder_is_named_on_the_command_line(flag):
    from harness.cli import build_parser

    with pytest.raises(SystemExit):
        build_parser().parse_args([*flag, "ui"])


# Checks that _greenfield_target with create=False creates no directory.
def test_preflight_reports_greenfield_without_creating_anything(tmp_path):
    import argparse

    from harness.cli import _greenfield_target

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"project_root": tmp_path / "nothing-here"})
    args = argparse.Namespace(objective="build a thing", ticket=None)
    _greenfield_target(args, config, create=False)
    assert not (tmp_path / "nothing-here").exists()


# Checks from the real parser that no command opts in to creating a project: only run and
#   spec did, and they went with the loop CLI (M13 S5).
@pytest.mark.parametrize("argv", [["ui"], ["sandbox-check"]])
def test_only_run_and_spec_may_create_a_project(argv):
    from harness.cli import build_parser

    parser = build_parser()
    assert not getattr(parser.parse_args(argv), "_greenfield_create", False), (
        f"{argv[0]} may create a project")


# Checks that _config_for on a Namespace without the opt-in flag creates no project
#   directory.
def test_a_command_that_does_not_opt_in_creates_nothing(tmp_path, monkeypatch):
    import argparse

    from harness.cli import _config_for

    monkeypatch.setenv("HOME", str(tmp_path))
    args = argparse.Namespace(
        config=str(ROOT / "config/pipeline.yaml"), test_command=None, objective="",
        ticket=None)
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


