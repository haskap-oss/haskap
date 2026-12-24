# tests/support/github_world.py
# Purpose: The world (the stand-in GitHub, tests/support/fake_github.py, and Haskap's clone of it) the
#   GitHub and UI tests share.
# Used by: tests/conftest.py (registers the world and ui fixtures), tests/support/standin.py,
#   tests/github/test_github_publish.py,
#   tests/github/test_git_stages.py, tests/github/test_git_stages_ui.py,
#   tests/github/test_github_ui.py and 67
#   other test modules.
# `world` is that GitHub with Haskap's clone of it; `ui` serves the real UI with it, signed in.

from __future__ import annotations

import json
import os
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.config import load_config
from harness.github.client import GitHubClient
from harness.github.clones import ensure_clone
from harness.ui import server
from tests.support import signin
from tests.support.fake_github import FULL, TOKEN, FakeGitHub


# Runs git in `cwd` and returns its stripped stdout.
# Errors: subprocess.CalledProcessError when check is true and git fails.
def git(cwd, *args, check=True):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=check).stdout.strip()


# Sets a local commit identity in `repo` (a fresh machine has no ~/.gitconfig).
def _ident(repo):
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")


# Fixture (function scope): GitHub (bare) and the harness's clone of it.
# Returns: a dict of those paths, the FakeGitHub, a GitHubClient on it and the base commit.
@pytest.fixture
def world(tmp_path):
    return make_world(tmp_path)


# Builds the world fixture's GitHub and clone under tmp_path (run_id and base_by are not read).
# Inputs: default_branch is the bare repository's (and FakeGitHub's) default branch; empty=True
#   leaves GitHub with no commits, and the candidate adds src/app.py; base_by is not read.
#   run_id names
#   the run (a second world in one test needs its own: publication records are kept by run id).
#   root ({"name", "email", "message"}) makes GitHub's default branch hold one commit with no
#   files and no parent, made with plain git by that author at 2000-01-01 (a repository's
#   first commit made earlier, by another tool or an earlier version); the run's base is it.
# Returns: the world dict (see the world fixture).
def make_world(tmp_path, *, default_branch="main", empty=False, run_id="run-1",
               base_by="account", root=None):
    gh = tmp_path / "gh"
    bare = gh / f"{FULL}.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", default_branch, str(bare)], check=True)
    if root:
        when = "2000-01-01T00:00:00Z"
        made = subprocess.run(
            ["git", "-C", str(bare), "commit-tree", "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
             "-m", root["message"]], check=True, capture_output=True, text=True,
            env={**os.environ, "GIT_AUTHOR_NAME": root["name"], "GIT_AUTHOR_EMAIL": root["email"],
                 "GIT_COMMITTER_NAME": root["name"], "GIT_COMMITTER_EMAIL": root["email"],
                 "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}).stdout.strip()
        git(bare, "update-ref", f"refs/heads/{default_branch}", made)
    elif not empty:
        seed = tmp_path / "seed"
        subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True,
                       capture_output=True)
        _ident(seed)
        git(seed, "checkout", "-q", "-B", default_branch)
        (seed / "src").mkdir()
        (seed / "src" / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n", encoding="utf-8")
        git(seed, "add", "-A"); git(seed, "commit", "-qm", "seed")
        git(seed, "push", "-q", "origin", default_branch)
    base_git = f"file://{gh}"

    clone = ensure_clone(FULL, default_branch, token=None, root=tmp_path / "clones",
                         git_base=base_git)

    if empty or root:
        base_sha = git(clone, "rev-parse", "--verify", "--quiet", "HEAD", check=False)
    else:
        base_sha = git(clone, "rev-parse", "HEAD")
    fake = FakeGitHub(bare, default_branch=default_branch)
    client = GitHubClient(TOKEN, api="https://api.test", transport=fake)
    return {"gh": gh, "bare": bare, "git_base": base_git, "clone": clone, "fake": fake,
            "client": client, "base_sha": base_sha, "tmp": tmp_path}


# Returns: The account the stand-in GitHub fake answers GET /user with, as
#   GitHubClient.viewer() reads it (no request is sent): the commit identity an approval
#   through the UI would use.
def viewer_of(fake):
    from harness.github.client import Viewer

    email = fake.public_email or ""
    rows = fake.emails
    verified = None if not email or rows is None else any(
        r.get("email") == email and r.get("verified") and r.get("visibility") != "private"
        for r in rows)
    return Viewer(login=fake.login, name=fake.name, scopes=("repo",), id=fake.user_id,
                  email=email, email_verified=verified)


ROOT = Path(__file__).resolve().parents[2]


# A FakeGitHub that answers 401 "Bad credentials" to any token but TOKEN, as GitHub does.
class TokenCheckingGitHub(FakeGitHub):
    # Checks the token, answers the repository list itself, else defers to FakeGitHub.
    def __call__(self, method, url, headers, body):
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return 401, {}, b'{"message": "Bad credentials"}'
        path = url.split("api.test", 1)[1]
        if path.startswith("/user/repos"):
            return 200, {}, json.dumps([] if "page=2" in path else [
                {"full_name": FULL, "default_branch": "main", "private": True,
                 "permissions": {"push": True}, "description": "widgets"}]).encode()
        return super().__call__(method, url, headers, body)


# Fixture (function scope): the real UI server over the world's runs, with GitHub stood in by
# TokenCheckingGitHub and the world's clone chosen as the target, signed in.
# Returns: yields base, state, fake, world, config and session; shuts the server down after.
# Side effects: sets XDG_CONFIG_HOME under tmp_path and removes GITHUB_TOKEN for the test.
@pytest.fixture
def ui(world, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": runs, "archive_root": tmp_path / "archive",
                "copy_root": tmp_path / "copies"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    state = srv.RequestHandlerClass.state
    fake = TokenCheckingGitHub(world["bare"])
    state.github_api = "https://api.test"
    state.github_transport = fake
    state.github_git = world["git_base"]
    state.clones_root = tmp_path / "ui-clones"
    # Chosen, as a person would before anything runs: nothing is targeted
    # until someone picks it.
    state.target_override = world["clone"]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    # Signed in, as every request to the UI must be (tests.support.signin).
    session = signin.owner_session(base)
    yield {"base": base, "state": state, "fake": fake, "world": world, "config": config,
           "session": session}
    srv.shutdown()
    srv.server_close()


# GETs `path` from the UI with the signed-in session and returns the decoded JSON.
def get(ui, path):
    req = urllib.request.Request(ui["base"] + path, headers=signin.headers(ui["session"]))
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# POSTs JSON to `path` with the signed-in session.
# Returns: (status, decoded JSON body), for error statuses too.
def post(ui, path, body):
    req = urllib.request.Request(ui["base"] + path, data=json.dumps(body).encode(),
                                 method="POST", headers={"Content-Type": "application/json",
                                                         **signin.headers(ui["session"])})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())
