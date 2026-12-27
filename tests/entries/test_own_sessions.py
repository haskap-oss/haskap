# tests/entries/test_own_sessions.py
# Purpose: What the coding agents' own runs share (adapters/_shared/own_sessions.py): the task's
#   "<agent>:" lines as options, given or refused with a reason; the home kept between runs with
#   only what is allowed in it; and one name for every working copy of a project.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re
import subprocess

import pytest

from adapters._shared import own_sessions

KIND = {"valued": ("--effort", "--dir"), "alone": ("--continue",), "either": ("--resume",),
        "aliases": {"-c": "--continue"}, "refused": {"--model": "the model is the run's"},
        "variables": ("AGENT_FLAG",)}


# A line's options are read as a shell reads them, and only a line that starts with one is taken.
def test_a_tasks_lines_are_read_as_options():
    given, rest = own_sessions.read(
        "Fix it.\nagent: --effort=high --dir 'a b' -c\n  Agent: --resume\nagent: AGENT_FLAG=1\n"
        "agent: is the word I use\nDone.\n", "agent", **KIND)
    assert rest == "Fix it.\nagent: is the word I use\nDone.\n"
    assert given.options == [("--effort", "high"), ("--dir", "a b"), ("--continue", None),
                             ("--resume", None)]
    assert given.env == {"AGENT_FLAG": "1"}
    assert given.args() == ["--effort=high", "--dir=a b", "--continue", "--resume"]
    assert given.value("--resume") == "" and given.value("--none") is None
    assert given.pop("--dir") == "a b" and given.value("--dir") is None


@pytest.mark.parametrize("line, why", [
    ("--model x", "the model is the run's"), ("--nothing", "does not know"),
    ("--effort", "with no value"), ("--continue=yes", "does not take"),
    ("--dir 'a", "cannot be read")])
def test_a_wrong_option_is_said(line, why):
    with pytest.raises(ValueError, match=why):
        own_sessions.read(f"agent: {line}\n", "agent", **KIND)


# Every clone of a project has one name; another project another.
def test_each_copy_of_a_project_has_one_name(tmp_path):
    one = tmp_path / "one"
    one.mkdir()
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q", str(one)], check=True)
    subprocess.run([*git, "-C", str(one), "commit", "-q", "--allow-empty", "-m", "first"],
                   check=True)
    subprocess.run(["git", "clone", "-q", str(one), str(tmp_path / "two")], check=True)
    key = own_sessions.project_key(one)
    assert key == own_sessions.project_key(tmp_path / "two")
    (tmp_path / "plain dir").mkdir()
    other = own_sessions.project_key(tmp_path / "plain dir")
    assert other != key and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", other)


# What the home may not keep is gone before the next run, links always.
def test_only_what_is_allowed_stays(tmp_path, monkeypatch):
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path)
    home = tmp_path / "config"
    (home / "sessions").mkdir(parents=True)
    (home / "sessions" / "a.jsonl").write_text("{}")
    (home / "settings.json").write_text("{}")
    (home / "plugins").mkdir()
    (home / "history").symlink_to(tmp_path)
    keep = re.compile(r"sessions|history")
    assert own_sessions.kept("agent", "config", keep) == home
    assert [p.name for p in home.iterdir()] == ["sessions"]
    (home / "sessions" / "b.jsonl").write_text("{}")
    import os

    os.utime(home / "sessions" / "a.jsonl", (1, 1))
    assert own_sessions.newest((home / "sessions").glob("*")).name == "b.jsonl"
    assert own_sessions.newest([]) is None
