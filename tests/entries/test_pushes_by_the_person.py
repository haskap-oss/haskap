# tests/entries/test_pushes_by_the_person.py
# Purpose: Checks that what an entry's own git commits is by the person (harness.github.person) where that
#   git can push with the person's account: Qwen Code's (adapters/qwen_code_adapter/github.py) and that of
#   the skill packs that push (pack.env's PACK_PERSON lines, put in by harness.entries.packs) and Hermes
#   Agent's (its runner); that a name the person set in Qwen Code itself wins; and that nothing is
#   written to a git configuration.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
import sys

import pytest

from adapters.qwen_code_adapter import github
from harness.entries import intercept, packs, registry
from harness.entries.manifest import PACK_PERSON, Pack
from harness.github import person

PUSH = ("gstack", "sentry-skills", "claude-skills", "trail-of-bits-skills", "matt-pocock-skills")
WHO = "Ada O'Hara <ada@work.example>"


# The person's project names her in its own configuration, the computer's does not; her account is Ada's.
@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    for name in person.VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(person, "_project", None)
    repo = tmp_path / "project"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for key, value in (("user.name", "Ada O'Hara"), ("user.email", "ada@work.example")):
        subprocess.run(["git", "-C", str(repo), "config", key, value], check=True)
    person.work_on(repo)
    yield repo


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Qwen Code's own git is Linux's")
def test_qwen_codes_git_commits_as_the_person(tmp_path, monkeypatch):
    monkeypatch.setattr(intercept, "stand_in", lambda _names: (b"", b""))
    at, ws, home = tmp_path / "bin", tmp_path / "ws", tmp_path / "home"
    for d in (at, ws, home):
        d.mkdir()
    github.write(at, registry.get("qwen-code").manifest, tmp_path, ["/usr/bin/env"], tmp_path)

    # Runs the run's git, as a run whose environment has ``more``. Returns: what it printed.
    def git(*args, **more):
        return subprocess.run([str(at / "git"), *args], cwd=ws, check=True, capture_output=True, text=True,
                              env={"HOME": str(home), "PATH": f"{at}:/usr/bin:/bin", **more}).stdout.strip()

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "one")
    assert git("log", "-1", "--format=%an <%ae>|%cn <%ce>") == f"{WHO}|{WHO}"
    # A name an agent gives its copy's configuration, or the command, is not whose commit it is.
    git("config", "user.name", "Qwen")
    git("-c", "user.name=Qwen", "commit", "-q", "--allow-empty", "-m", "two")
    assert git("log", "-1", "--format=%an <%ae>|%cn <%ce>") == f"{WHO}|{WHO}"
    # The person's own setting in Qwen Code ("env") is in its environment, and wins.
    git("commit", "-q", "--allow-empty", "-m", "three", GIT_AUTHOR_NAME="Ada at Qwen", GIT_AUTHOR_EMAIL="ada@qwen")
    assert git("log", "-1", "--format=%an <%ae>|%cn <%ce>") == f"Ada at Qwen <ada@qwen>|{WHO}"
    assert not (home / ".gitconfig").exists()


def test_a_pack_that_pushes_commits_as_the_person():
    for eid in PUSH:
        env = packs.settings(registry.get(eid).manifest)
        assert {k: env[k] for k in PACK_PERSON} == {
            "GIT_AUTHOR_NAME": "Ada O'Hara", "GIT_AUTHOR_EMAIL": "ada@work.example",
            "GIT_COMMITTER_NAME": "Ada O'Hara", "GIT_COMMITTER_EMAIL": "ada@work.example"}, eid
        assert "{person:" not in "".join(env.values())


# Who the person is, is asked for no other pack.
def test_another_pack_is_not_told_who_the_person_is(monkeypatch):
    monkeypatch.setattr(person, "of", lambda _repo=None: pytest.fail("asked"))
    m = registry.get("agent-skills").manifest
    assert not set(packs.settings(m)) & set(PACK_PERSON)


# Hermes Agent's GitHub skill pushes with the person's token: by them once it is connected, else not named.
def test_hermes_agents_git_commits_as_the_person(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from adapters.hermes_agent_adapter import runner
    from harness.entries import accounts

    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "entry-accounts.json")
    ctx = SimpleNamespace(entry=registry.get("hermes-agent"))
    assert runner._by_the_person(ctx) == {}
    accounts.save("github-api", {"GITHUB_TOKEN": "not-a-token"})
    assert runner._by_the_person(ctx) == {
        "GIT_AUTHOR_NAME": "Ada O'Hara", "GIT_AUTHOR_EMAIL": "ada@work.example",
        "GIT_COMMITTER_NAME": "Ada O'Hara", "GIT_COMMITTER_EMAIL": "ada@work.example"}


@pytest.mark.parametrize("env", [
    {"GIT_AUTHOR_NAME": "haskap"}, {"GIT_AUTHOR_NAME": "{person:email}"}, {"GIT_DIR": "{person:name}"},
    {"TOOL_USER": "{person:name}"}])
def test_a_pack_names_nobody_else(env):
    with pytest.raises(ValueError, match="pack.env may not set"):
        Pack(hosts=("claude-code",), brief="b", env=env)
    assert Pack(hosts=("claude-code",), brief="b", env=dict(PACK_PERSON)).env == PACK_PERSON
