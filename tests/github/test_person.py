# tests/github/test_person.py
# Purpose: Checks who a commit in the person's own repository is by (harness.github.person): the
#   connected GitHub account, also while GitHub cannot be reached; else git's own configuration, the
#   repository's before the person's; else their account on this computer; never Haskap. The account is
#   remembered only for the token it belongs to, in the settings folder no sandbox shows, and
#   forgotten on a disconnection; nothing is written to a git configuration; and what Haskap once
#   wrote to one is taken out, and nothing else.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess

import pytest

from harness.github import auth, identity, person
from harness.github.client import GitHubClient, GitHubError
from harness.runtime import sandbox
from tests.support.fake_github import TOKEN, FakeGitHub

OCTO = {"name": "Octo", "email": "4242+octo@users.noreply.github.com", "source": "github"}
OTHER = "ghp_" + "Z" * 36


def _git(repo, *args) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


# A computer whose git knows nobody, whose account is Ada's, and a repository on it. GitHub does not
# answer. Returns: the repository.
@pytest.fixture
def repo(tmp_path, monkeypatch):
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "gitconfig").write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(person, "_computer_account", lambda: ("Ada Lovelace", "ada"))
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    return tmp_path / "repo"


# Has GitHub say whose ``token`` is, as the page does. Returns: the stand-in.
def _seen(tmp_path, token=TOKEN, live=True, **named) -> FakeGitHub:
    fake = FakeGitHub(tmp_path / "none.git", token=None)
    for k, v in named.items():
        setattr(fake, k, v)
    GitHubClient(token, api="https://api.test", transport=fake, live=live).viewer()
    return fake


def test_with_nothing_configured_it_is_the_account_on_this_computer(repo):
    assert person.of(repo) == {"name": "Ada Lovelace", "email": "ada@localhost", "source": "computer"}
    assert person.of(None) == person.of(repo) == person.of(repo / "not there")


def test_the_real_account_of_this_computer_has_a_name(repo, monkeypatch):
    monkeypatch.undo()
    name, login = person._computer_account()
    assert login and "\n" not in name + login
    # (The desktop app's container has one account, called haskap.)
    monkeypatch.setenv("HASKAP_DESKTOP_CONTAINER", "1")
    assert person._computer_account() == ("Owner", "owner")


def test_gits_configuration_the_repositorys_first(repo, tmp_path):
    (tmp_path / "gitconfig").write_text("[user]\n\tname = Ada G\n\temail = ada@global.example\n")
    assert person.of(repo) == {"name": "Ada G", "email": "ada@global.example", "source": "git"}
    assert person.of(None)["name"] == "Ada G"
    _git(repo, "config", "user.email", "ada@work.example")
    assert person.of(repo) == {"name": "Ada G", "email": "ada@work.example", "source": "git"}
    # What Haskap itself once wrote there is not the person's answer.
    _git(repo, "config", "user.name", "haskap harness")
    _git(repo, "config", "user.email", "harness@localhost")
    assert person.of(repo) == {"name": "Ada G", "email": "ada@global.example", "source": "git"}


def test_a_name_alone_gets_an_email(repo):
    _git(repo, "config", "user.name", "Ada W")
    assert person.of(repo) == {"name": "Ada W", "email": "ada@localhost", "source": "git"}


def test_the_connected_account_comes_first_also_offline(repo, tmp_path):
    _git(repo, "config", "user.name", "Ada W")
    auth.save_token(TOKEN)
    # Connected, but GitHub has not said whose it is and does not answer now.
    assert person.of(repo)["name"] == "Ada W"
    _seen(tmp_path)
    assert person.of(repo) == OCTO
    # It is kept with the token, for the person alone, without the token.
    at = auth.identity_path()
    assert at.parent == auth.token_path().parent and at.parent in sandbox.secret_paths()
    assert at.stat().st_mode & 0o077 == 0 and TOKEN not in at.read_text()
    # The account's name changed on GitHub.
    _seen(tmp_path, name="Octavia")
    assert person.of(repo)["name"] == "Octavia"
    assert _git(repo, "config", "--local", "--list").count("user.") == 1


def test_github_is_asked_once_when_nothing_is_remembered(repo, tmp_path, monkeypatch):
    from harness.github import client

    fake, waits = FakeGitHub(tmp_path / "none.git"), []

    def send(method, url, headers, body, *, timeout=30):
        waits.append(timeout)
        return fake(method, url.replace("api.github.com", "api.test"), headers, body)

    monkeypatch.setattr(client, "urllib_transport", send)
    auth.save_token(TOKEN)
    assert person.of(repo) == person.of(repo) == OCTO
    assert waits == [person.READ_SECONDS] and len(fake.calls) == 1


def test_a_github_that_asks_to_wait_is_not_waited_for(repo, monkeypatch):
    from harness.github import client

    sent = []

    def limited(*_a, **_kw):
        sent.append(1)
        return 429, {"retry-after": "5"}, b"{}"

    monkeypatch.setattr(client, "urllib_transport", limited)
    auth.save_token(TOKEN)
    assert person.of(repo)["source"] == "computer" and len(sent) == 1


def test_it_is_forgotten_with_the_connection(repo, tmp_path):
    auth.save_token(TOKEN)
    _seen(tmp_path)
    auth.forget_token()
    assert not auth.identity_path().exists() and person.of(repo)["source"] == "computer"
    # A read that was under way when the person disconnected is not remembered.
    fake = FakeGitHub(tmp_path / "none.git")
    person.remember(GitHubClient(TOKEN, api="https://api.test", transport=fake).viewer(), TOKEN)
    assert not auth.identity_path().exists()
    # Another account's token: what was remembered was the other's.
    auth.save_token(TOKEN)
    _seen(tmp_path)
    auth.save_token(OTHER)
    assert person.of(repo)["source"] == "computer"
    _seen(tmp_path, OTHER, name="Hex", login="hex", user_id=7)
    assert person.of(repo) == {"name": "Hex", "email": "7+hex@users.noreply.github.com", "source": "github"}


def test_a_token_not_connected_is_never_remembered(repo, tmp_path):
    _seen(tmp_path, live=False)
    assert not auth.identity_path().exists()
    auth.save_token(TOKEN)
    with pytest.raises(GitHubError):
        _seen(tmp_path, OTHER)
    assert not auth.identity_path().exists()


# A run's process is not given the token exported to the page's server, but is told whose it is.
def test_an_exported_tokens_account_reaches_a_runs_process(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    _seen(tmp_path)
    monkeypatch.delenv("GITHUB_TOKEN")
    assert auth.load_token() == (None, "none") and person.of(repo) == OCTO
    # The token's file gone, the account it was is not connected any more.
    auth.save_token(TOKEN)
    _seen(tmp_path)
    auth.token_path().unlink()
    assert person.of(repo)["source"] == "computer"


# git leaves these marks out at the ends of a name; the commit must be the one foretold.
@pytest.mark.parametrize("name", ["Ada,", "'Ada'", " Ada <x>;", "Ada\\", "Ada Jr.", "Ada\nL"])
def test_a_name_is_the_one_git_writes(repo, name):
    from types import SimpleNamespace

    who = identity.resolve(SimpleNamespace(login="ada", id=1, name=name, email=""))
    sha = subprocess.run(["git", "-C", str(repo), "commit-tree", identity_tree(repo), "-m", "x"], check=True,
                         capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", **identity.commit_env(who, "@1 +0000")}).stdout.strip()
    assert identity.commit_facts(repo, sha)["author"] == identity.author_of(who)


def identity_tree(repo) -> str:
    return subprocess.run(["git", "-C", str(repo), "hash-object", "-t", "tree", "-w", "--stdin"], input="",
                          check=True, capture_output=True, text=True).stdout.strip()


# An older Haskap's name is taken out of a project's configuration, exactly it and nothing else.
@pytest.mark.parametrize("given, left", [
    ({"user.name": "haskap harness", "user.email": "harness@localhost"}, {}),
    ({"user.name": "Ada", "user.email": "harness@localhost"}, {"user.name": "Ada"}),
    ({"user.name": "haskap harness", "user.email": "a@x"}, {"user.email": "a@x"}),
    ({"user.name": "Ada of haskap harness", "user.email": "a@x"},
     {"user.name": "Ada of haskap harness", "user.email": "a@x"}),
])
def test_what_haskap_once_wrote_is_taken_out(repo, given, left):
    _git(repo, "config", "core.longpaths", "true")
    before = _git(repo, "config", "--local", "--list")
    for k, v in given.items():
        _git(repo, "config", k, v)
    assert person.drop_old(repo) is (given != left)
    want = before + "".join(f"{k}={v}\n" for k, v in left.items())
    assert _git(repo, "config", "--local", "--list") == want
    assert person.drop_old(repo) is False


def test_a_folder_that_is_no_repository_is_left(tmp_path):
    (tmp_path / "x.txt").write_text("harness@localhost")
    assert person.drop_old(tmp_path) is False and person.drop_old(tmp_path / "gone") is False


# Choosing the project on the page, and disconnecting there.
def test_the_page_opens_a_project_without_the_old_name(ui, tmp_path):
    from tests.support.github_world import post

    _, r = post(ui, "/api/github/connect", {"token": TOKEN})
    assert r["connected"] is True and json.loads(auth.identity_path().read_text())["login"] == "octo"
    old = tmp_path / "old"
    subprocess.run(["git", "clone", "-q", str(ui["world"]["clone"]), str(old)], check=True, capture_output=True)
    _git(old, "config", "user.name", "haskap harness")
    _git(old, "config", "user.email", "harness@localhost")
    assert ui["state"].set_target(str(old))["ok"]
    assert "user." not in _git(old, "config", "--local", "--list")
    post(ui, "/api/github/disconnect", {})
    assert not auth.identity_path().exists()
