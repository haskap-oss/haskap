# tests/host/test_commit_names.py
# Purpose: Checks that the commit an approval puts into the person's repository is theirs
#   (harness.host.checks.make_candidate, harness.host.apply): by them, one commit on the run's base with
#   exactly the checked files, its message about the change and never of Haskap, whatever commits a step
#   made itself; without a network, a git configuration or a write to one; approved again it is the same
#   commit; and it is published as before.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess

import pytest

from harness.github import auth, person
from harness.host import apply, checks, publish
from tests.host.host_world import APP, FIXED, World, act
from tests.host.test_host_checks import SETTINGS, _fix, _git, _wf
from tests.host.test_host_jail import _bwrap_works
from tests.host.test_publish import ACCOUNT, _act, _world

pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="the sandbox the tests run in cannot start here")

BRANCH = "haskap/host-test"
WHO = "--format=%an <%ae>|%cn <%ce>"


# git knows nobody on this computer, whose account is Ada's. Returns: the person's own configuration.
@pytest.fixture(autouse=True)
def config(tmp_path, monkeypatch):
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(name)
    (tmp_path / "gitconfig").write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(person, "_computer_account", lambda: ("Ada Lovelace", "ada"))
    return tmp_path / "gitconfig"


# A run whose change is checked and approved. Returns: (the world, its last status).
def _approved(tmp_path, monkeypatch, script=_fix, **settings):
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": script}
    settings = {**SETTINGS, **settings}
    assert w.host(_wf(), **settings).start()["status"] == "waiting"
    status = w.host(_wf(), **settings).resume({"decision": "approve"})
    assert status["outcome"] == "completed" and status["applied"]["ok"], status
    return w, status


def _by(w) -> str:
    return _git(w.repo, "log", "-1", WHO, BRANCH)


def test_no_identity_at_all(tmp_path, monkeypatch, config):
    w, status = _approved(tmp_path, monkeypatch)
    assert _by(w) == "Ada Lovelace <ada@localhost>|Ada Lovelace <ada@localhost>"
    # One commit on the run's base, about the change.
    assert _git(w.repo, "rev-list", f"{w.base}..{BRANCH}") == status["applied"]["commit"]
    assert _git(w.repo, "rev-parse", f"{BRANCH}^") == w.base
    message = _git(w.repo, "log", "-1", "--format=%B", BRANCH)
    assert message == publish.draft(w.run_dir)["commit_message"]
    assert "greet()" in message.splitlines()[0] and "app.py" in message and "haskap" not in message.lower()
    # Nothing was written to a configuration.
    assert config.read_text() == "" and "user." not in _git(w.repo, "config", "--local", "--list")


def test_gits_configuration(tmp_path, monkeypatch, config):
    config.write_text("[user]\n\tname = Ada G\n\temail = ada@global.example\n")
    w, _status = _approved(tmp_path, monkeypatch)
    assert _by(w) == "Ada G <ada@global.example>|Ada G <ada@global.example>"


# Connected, with GitHub out of reach (a test's process reaches nothing): as it was last seen.
def test_the_connected_account_offline(tmp_path, monkeypatch, config):
    from tests.github.test_person import TOKEN, _seen

    config.write_text("[user]\n\tname = Ada G\n\temail = ada@global.example\n")
    auth.save_token(TOKEN)
    _seen(tmp_path)
    w, _status = _approved(tmp_path, monkeypatch)
    assert _by(w) == f"{ACCOUNT}|{ACCOUNT}"
    # Connected, but never seen: git's configuration.
    auth.identity_path().unlink()
    (tmp_path / "two").mkdir()
    w, _status = _approved(tmp_path / "two", monkeypatch)
    assert _by(w) == "Ada G <ada@global.example>|Ada G <ada@global.example>"


# A step that commits its own work: what is approved is one commit all the same, with none of the
# step's names, messages or files it had and took away again.
def test_a_steps_own_commits_stay_in_the_run(tmp_path, monkeypatch):
    held = {}

    def commits(_n):
        ws = held["w"].workspace
        git = ["git", "-C", str(ws), "-c", "user.name=haskap", "-c", "user.email=haskap@localhost"]
        for name, text in (("draft.txt", "a draft\n"), ("app.py", FIXED)):
            (ws / name).write_text(text, encoding="utf-8")
            subprocess.run([*git, "add", "-A"], check=True)
            subprocess.run([*git, "commit", "-qm", f"wip {name}"], check=True)
        subprocess.run([*git, "rm", "-q", "draft.txt"], check=True)
        subprocess.run([*git, "commit", "-qm", "wip"], check=True)
        return act()

    w = held["w"] = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": commits}
    assert w.host(_wf(), **SETTINGS).start()["status"] == "waiting"
    status = w.host(_wf(), **SETTINGS).resume({"decision": "approve"})
    assert status["outcome"] == "completed", status
    assert _git(w.repo, "log", "--format=%an|%s", f"{w.base}..{BRANCH}").startswith("Ada Lovelace|")
    assert _git(w.repo, "rev-parse", f"{BRANCH}^") == w.base
    assert _git(w.repo, "ls-tree", "-r", "--name-only", BRANCH).split() == ["app.py", "tests/test_app.py"]
    # The step's own commits did not reach the person's repository.
    step = _git(w.workspace, "rev-parse", "HEAD")
    assert subprocess.run(["git", "-C", str(w.repo), "cat-file", "-e", step], check=False,
                          capture_output=True).returncode


def test_approved_again_and_the_refusals(tmp_path, monkeypatch):
    w, status = _approved(tmp_path, monkeypatch)
    first = status["applied"]
    run = w.host(_wf(), **SETTINGS).run
    # The identity of a commit made is not looked up again: another account since changes nothing.
    monkeypatch.setattr(person, "_computer_account", lambda: ("Someone Else", "other"))
    again = apply.apply_change(run, "approve", by="you")
    assert again["ok"] and again["repeated"] and again["commit"] == first["commit"]
    # The branch taken away: the same commit comes back.
    _git(w.repo, "update-ref", "-d", f"refs/heads/{BRANCH}")
    again = apply.apply_change(run, "approve", by="you")
    assert again["ok"] and not again["repeated"] and again["commit"] == first["commit"]
    assert _by(w).startswith("Ada Lovelace")
    # The branch at another commit is refused, and left.
    _git(w.repo, "update-ref", f"refs/heads/{BRANCH}", w.base)
    no = apply.apply_change(run, "approve", by="you")
    assert not no["ok"] and "at another commit" in no["why"]
    assert _git(w.repo, "rev-parse", BRANCH) == w.base
    # A frozen candidate that is not the checked commit any more is refused.
    _git(w.repo, "update-ref", "-d", f"refs/heads/{BRANCH}")
    frozen = publish._read(w.run_dir / "host" / "candidate.json")["frozen"]
    _git(frozen, "update-ref", "refs/frozen/candidate", w.base)
    no = apply.apply_change(run, "approve", by="you")
    assert not no["ok"] and "cannot be read as it was checked" in no["why"]


# git making another commit than the one asked for is no candidate.
def test_a_commit_that_is_not_the_change_is_refused(tmp_path, monkeypatch):
    from harness.github import identity

    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": _fix}
    real = identity.commit_facts
    monkeypatch.setattr(identity, "commit_facts", lambda repo, sha: {**real(repo, sha), "tree": "0" * 40})
    w.host(_wf(), **SETTINGS).start()
    res = w.host(_wf(), **SETTINGS).results()["check"]
    assert res["outcome"] != "passed" and "cannot be checked" in str(res), res
    assert not (w.run_dir / "host" / checks.LATEST).exists()


def test_applied_then_published(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    mine = _git(w.repo, "rev-parse", BRANCH)
    assert _by(w).startswith("Ada Lovelace")
    final = _act(w, g, "push")["record"]["final_commit"]
    assert _git(g["bare"], "log", "-1", WHO, final) == f"{ACCOUNT}|{ACCOUNT}"
    assert _git(g["bare"], "rev-parse", f"{final}^{{tree}}") == _git(w.repo, "rev-parse", f"{mine}^{{tree}}")
    assert _git(g["bare"], "rev-parse", f"{final}^") == w.base and _git(w.repo, "rev-parse", BRANCH) == mine
    assert _git(w.repo, "show", f"{w.base}:app.py") + "\n" == APP
