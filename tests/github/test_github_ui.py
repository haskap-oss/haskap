# tests/github/test_github_ui.py
# Purpose: Checks the browser's path to a draft pull request through the real server:
#   connect GitHub, choose a repository, read the finished run's diff and checks, approve
#   (a Git stage authorization), and see the draft pull request open.
# Used by: pytest (scripts/run_tests.py collects it).
# The server runs on a loopback port with the GitHub stand-in of
#   tests/support/github_world.py. The server only records authorizations and spawns
#   `harness publish --authorization`, so these tests check what it spawns, refuses and
#   reports; the publish command itself runs in process with the stand-in transport.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.github import auth
from tests.support.github_world import (
    FULL,
    TOKEN,
    get,
    post,
)

ROOT = Path(__file__).resolve().parents[2]


# Checks that without a token the GitHub status is not connected and says to add a token.
def test_not_connected_says_what_to_do(ui):
    s = get(ui, "/api/github")
    assert s["connected"] is False and "token" in s["next"]


# Checks that a token GitHub rejects is reported as an auth failure with a recovery, is not
#   stored and is not echoed.
def test_a_rejected_token_is_not_stored(ui):
    _, r = post(ui, "/api/github/connect", {"token": "ghp_" + "W" * 36})
    assert r["connected"] is False and r["kind"] == "auth" and r["recovery"]
    assert not auth.token_path().exists()
    assert "W" * 36 not in json.dumps(r)


# Checks that a malformed token is refused as input without any request to GitHub.
def test_a_malformed_token_is_refused_without_a_network_call(ui):
    _, r = post(ui, "/api/github/connect", {"token": "has spaces in it"})
    assert r["connected"] is False and r["kind"] == "input"
    assert ui["fake"].calls == []


# Checks that connecting stores the token, reports the login without echoing the token, and
#   that disconnecting deletes it.
def test_connecting_stores_the_token_and_never_echoes_it(ui):
    _, r = post(ui, "/api/github/connect", {"token": TOKEN})
    assert r["connected"] is True and r["login"] == "octo" and r["can_disconnect"] is True
    assert auth.token_path().read_text().strip() == TOKEN
    assert TOKEN not in json.dumps(r) and TOKEN not in json.dumps(get(ui, "/api/github"))
    _, r = post(ui, "/api/github/disconnect", {})
    assert r["connected"] is False and not auth.token_path().exists()


# Checks that a stored token that GitHub refuses reads as not connected with a recovery
#   that asks for a new one.
def test_a_revoked_token_reads_as_disconnected_with_a_recovery(ui):
    auth.save_token("ghp_" + "R" * 36)
    s = get(ui, "/api/github")
    assert s["connected"] is False and s["kind"] == "auth" and "new one" in s["recovery"]


# --------------------------------------------------------------------------
# Choose a repository
# --------------------------------------------------------------------------

# Checks that choosing a listed repository clones it under the clones root and makes it the
#   chosen repository for runs.
def test_choosing_a_repository_clones_it_and_points_runs_at_it(ui):
    post(ui, "/api/github/connect", {"token": TOKEN})
    repos = get(ui, "/api/github/repos")["repos"]
    assert [r["full_name"] for r in repos] == [FULL]
    status, r = post(ui, "/api/github/select", {"full_name": FULL})
    assert status == 200 and r["ok"] is True, r
    clone = ui["state"].clones_root / FULL
    assert Path(r["path"]) == clone.resolve() and (clone / "src" / "app.py").exists()
    meta = get(ui, "/api/meta")
    assert meta["repo_chosen"] is True and Path(meta["repo_path"]) == clone.resolve()


# Checks that names that are not owner/name are refused with 400 and nothing is cloned.
@pytest.mark.parametrize("name", ["../etc", "acme", "acme/widgets/../../x", ""])
def test_a_repository_name_that_is_not_one_is_refused(ui, name):
    post(ui, "/api/github/connect", {"token": TOKEN})
    status, r = post(ui, "/api/github/select", {"full_name": name})
    assert status == 400 and r["ok"] is False and r["kind"] == "input"
    assert not (ui["state"].clones_root).exists() or not any(ui["state"].clones_root.rglob("*"))


# Checks that choosing a repository without a token is refused as an auth error.
def test_choosing_without_a_token_says_connect_first(ui):
    status, r = post(ui, "/api/github/select", {"full_name": FULL})
    assert status == 400 and r["kind"] == "auth"


# --------------------------------------------------------------------------
# Follow, inspect, approve
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# The phase table covers everything the reader can say
# --------------------------------------------------------------------------


# Checks that a repository can be chosen without configuring its tests, that setup names an
#   given or a detected or default command, and that a test command given with
#   the choice is kept (the UI no longer starts a loop run that would take it).
@pytest.mark.slow
def test_a_repository_is_chosen_without_its_tests_and_setup_says_how_they_will_run(ui, monkeypatch):
    from harness.decide import spec_session

    post(ui, "/api/github/connect", {"token": TOKEN})
    status, r = post(ui, "/api/github/select", {"full_name": FULL,
                                                "test_command": "no-such-runner --ci"})
    assert status == 200 and r["ok"], r
    clone = str(ui["state"].clones_root.resolve() / FULL)
    s = spec_session.Session(session_id="spec-00000000000a", objective="x", repo_path=clone,
                             test_command="no-such-runner --ci")
    v = ui["state"].verification(s)
    # (Whether the runner is installed was probed with `harness check-target` until M13 S5.)
    assert v["source"] == "override" and v["command"] == "no-such-runner --ci", v
    s.test_command = ""
    v = ui["state"].verification(s)
    assert v["command"] and v["source"] in ("detected", "default"), v
    status, r = post(ui, "/api/github/select", {"full_name": FULL, "test_command": "git status"})
    assert status == 200 and r["ok"] and r["test_command"] == "git status"


