# tests/github/test_scripts_sign_as_the_account.py
# Purpose: Checks that the maintainers' scripts that push to a repository on GitHub commit as the
#   connected account, with messages that say what each commit is: scripts/live_before_merge.py (its
#   local stand-in, and a private repository used once or again) and
#   dev/tools/trial/seed_disposable_repo.py. GitHub is the local stand-in.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

from harness.github import auth, client, remote
from tests.support.fake_github import FULL, TOKEN, FakeGitHub

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT = "Octo <4242+octo@users.noreply.github.com>"


def _load(rel: str):
    before = os.getcwd()
    spec = importlib.util.spec_from_file_location(Path(rel).stem, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    finally:
        os.chdir(before)
    return mod


# Returns: [who made it, its message] of each commit on ``bare``'s main, newest first.
def _log(bare) -> list[list[str]]:
    out = subprocess.run(["git", "-C", str(bare), "log", "-z", "--format=%an <%ae>|%cn <%ce>%n%B", "main"], check=True,
                         capture_output=True, text=True).stdout
    return [x.strip().split("\n", 1) for x in out.split("\0") if x.strip()]


# A private, empty repository of the account's on the stand-in. Returns: (the bare repository, its GitHub).
@pytest.fixture
def hub(tmp_path, monkeypatch):
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(name)
    bare = tmp_path / "gh" / f"{FULL}.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    fake = FakeGitHub(bare)
    monkeypatch.setattr(client, "urllib_transport", lambda method, url, headers, body, **_kw: fake(
        method, url.replace("https://api.github.com", "https://api.test"), headers, body))
    real = remote.git_url
    monkeypatch.setattr(remote, "git_url", lambda full, base="": real(full, base=f"file://{tmp_path / 'gh'}"))
    auth.save_token(TOKEN)
    return bare, fake


def test_the_live_check_starts_its_repository_as_the_account(hub, tmp_path, monkeypatch):
    bare, _fake = hub
    real = client.GitHubClient.repo
    monkeypatch.setattr(client.GitHubClient, "repo", lambda self, full: _private(real(self, full)))
    live = _load("scripts/live_before_merge.py")
    for n in ("one", "two"):
        (tmp_path / n).mkdir()
        live.RealGitHub(tmp_path / n, FULL)
    again, first = _log(bare)
    assert again == [f"{ACCOUNT}|{ACCOUNT}", "Put back the unfinished slug module and its test"]
    assert first[0] == f"{ACCOUNT}|{ACCOUNT}" and first[1].startswith("Add an unfinished slug module")
    assert "haskap" not in (again[1] + first[1]).lower()


def _private(repo):
    repo.private = True
    return repo


# A repository that holds anything else is not touched.
def test_the_live_check_leaves_any_other_repository(hub, tmp_path, monkeypatch):
    bare, _fake = hub
    real = client.GitHubClient.repo
    monkeypatch.setattr(client.GitHubClient, "repo", lambda self, full: _private(real(self, full)))
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "clone", "-q", str(bare), str(tmp_path / "theirs")], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "Theirs"], cwd=tmp_path / "theirs", check=True)
    subprocess.run(["git", "push", "-q", "origin", "HEAD:main"], cwd=tmp_path / "theirs", check=True)
    live = _load("scripts/live_before_merge.py")
    (tmp_path / "one").mkdir()
    with pytest.raises(SystemExit, match="holds something else"):
        live.RealGitHub(tmp_path / "one", FULL)
    assert [x[1] for x in _log(bare)] == ["Theirs"]


def test_the_live_checks_stand_in_too(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "load_token", auth.load_token)     # (the script replaces it)
    live = _load("scripts/live_before_merge.py")
    (tmp_path / "x").mkdir()
    got = live.StandIn(tmp_path / "x")
    assert [x[0] for x in _log(got.bare)] == [f"{ACCOUNT}|{ACCOUNT}"]


def test_the_trials_first_commit(hub, tmp_path, capsys):
    bare, _fake = hub
    seed = _load("dev/tools/trial/seed_disposable_repo.py")
    assert seed.main([FULL, "--github-git", f"file://{tmp_path / 'gh'}"]) == 0, capsys.readouterr()
    ((who, message),) = _log(bare)
    assert who == f"{ACCOUNT}|{ACCOUNT}" and "haskap" not in message.lower()
