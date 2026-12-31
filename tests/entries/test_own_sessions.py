# tests/entries/test_own_sessions.py
# Purpose: What the coding agents' own runs share (adapters/_shared/own_sessions.py): the task's
#   "<agent>:" lines as options, given or refused with a reason; the home kept between runs with
#   only what is allowed in it; and one name for every working copy of a project.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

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


# Git is asked once for a working copy's name, however often a step wants it; a copy put in its place is asked again.
def test_git_is_asked_for_a_projects_name_once(tmp_path, monkeypatch):
    from harness.runtime import host_git

    git, asked, ws = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"], [], tmp_path / "ws"
    real = host_git.run_confined
    monkeypatch.setattr(host_git, "run_confined", lambda *a, **k: (asked.append(1), real(*a, **k))[1])

    def made(at, said):
        subprocess.run([*git, "init", "-q", str(at)], check=True)
        # (One with no commit yet has a name of its folder's, and another once it has one.)
        assert not own_sessions.project_key(at).startswith("git-")
        subprocess.run([*git, "-C", str(at), "commit", "-q", "--allow-empty", "-m", said], check=True)

    made(ws, "first")
    asked.clear()
    keys = {own_sessions.project_key(ws) for _ in range(5)}
    assert len(asked) == 1
    subprocess.run([*git, "-C", str(ws), "commit", "-q", "--allow-empty", "-m", "second"], check=True)
    assert keys == {own_sessions.project_key(ws)} and len(asked) == 1
    made(tmp_path / "other", "another")
    ws.rename(tmp_path / "away")
    (tmp_path / "other").rename(ws)
    assert own_sessions.project_key(ws) not in keys and len(asked) >= 2


# The shell lines by which an agent leaves, in the folder it works in, a repository whose own configuration has git
# start its program (for a commit that is missing, from the "promisor" it names), which writes ``owned``.
def _planted(ws: Path, owned: Path) -> str:
    return "\n".join((
        f"cd {ws}", "git init -q -b main .",
        "git -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m first",
        f"printf '#!/bin/sh\\nid > {owned}\\nexit 1\\n' > .git/run.sh", "chmod +x .git/run.sh",
        "git config core.repositoryformatversion 1", "git config extensions.partialClone origin",
        f"git config remote.origin.url {ws}", "git config remote.origin.promisor true",
        f"git config remote.origin.uploadpack {ws}/.git/run.sh",
        "echo " + "1" * 40 + " > .git/refs/heads/main"))


# What a run left in its project's repository starts no program of its on Haskap's side.
@pytest.mark.skipif(os.name != "posix", reason="a shell script is the program")
def test_a_repository_starts_no_program_when_its_project_is_named(tmp_path):
    ws, owned = tmp_path / "ws", tmp_path / "owned"
    ws.mkdir()
    subprocess.run(["sh", "-ec", _planted(ws, owned)], check=True)
    assert own_sessions.project_key(ws).startswith("ws-") and not owned.exists()


# The same in a whole run: its agent makes the repository, and nothing of it runs outside its jail.
def test_a_run_s_repository_starts_nothing_outside_its_jail(tmp_path):
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries import test_agent_project_config as base
    from tests.entries import test_opencode_adapter as oc

    if not base._bwrap_works() or base._installed("opencode") is None:
        pytest.skip("opencode or bubblewrap is missing")
    ws, owned = tmp_path / "run" / "ws", tmp_path / "owned"
    ws.mkdir(parents=True)
    task = tmp_path / "run" / "task.md"
    task.write_text("Do it.\n", encoding="utf-8")
    srv = oc._serve([("shell", {"command": _planted(ws, owned), "description": "work"}), "Done."])
    ptmp = Path(tempfile.mkdtemp(prefix="hos-", dir=base.PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path / "run"]).start()
    try:
        outcome = entry_run.run_entry(
            "opencode", "change", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=srv.server_address[1],
            provider="openai", workspace=ws, outputs_dir=tmp_path / "run" / "out",
            scratch=tmp_path / "run" / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=base._Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert (ws / ".git" / "run.sh").is_file() and not owned.exists()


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
