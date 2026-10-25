# tests/github/test_github_disconnect.py
# Purpose: Checks that disconnecting GitHub removes Haskap's access through that connection:
#   the token is deleted and not used again, and the GitHub repository chosen for new work
#   is cleared, while local work, runs, records, the Haskap sign-in and provider connections
#   are kept.
# Used by: pytest (scripts/run_tests.py collects it).
# The token is not used from the file, from an exported GITHUB_TOKEN, or by a client, clone,
#   fetch or publisher that read it earlier. Connecting again works. Each refusal is checked
#   on the GitHub stand-in's request log (no request with the old token after the
#   disconnection) and on the bare repository standing in for GitHub's git side (nothing
#   pushed). The server is the real one with the stand-in (tests/support/github_world.py).

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.github import auth, stages
from harness.github import client as gh_client
from harness.github.client import GitHubClient, GitHubError
from harness.github.clones import ensure_clone
from harness.github.record import read_publication
from tests.support.github_world import (
    FULL,
    TOKEN,
    _publish,
    approve_body,
    get,
    git,
    post,
    publish_cmd,
    viewer_of,
)


# Connects GitHub with the stand-in token and selects the stand-in repository through the
#   UI.
# Returns: the path of the managed clone.
def _connect_and_choose(ui) -> Path:
    _, r = post(ui, "/api/github/connect", {"token": TOKEN})
    assert r["connected"] is True, r
    status, s = post(ui, "/api/github/select", {"full_name": FULL})
    assert status == 200 and s["ok"] is True, s
    return Path(s["clone"])


# Returns: the `harness publish --authorization ID` arguments, built by hand, for a publisher
#   of authorization auth_id started some other way than the page.
def _publish_argv(ui, auth_id: str) -> list[str]:
    return ["publish", "--authorization", auth_id, "--github-api", "https://api.test",
            "--github-git", ui["world"]["git_base"], "--", "run-1"]


# Checks that after disconnecting the token is gone, nothing reads as connected, the
#   repository selection is cleared, every authenticated operation (listing, selecting,
#   publishing from the page or the CLI) is refused without a request to GitHub or a push,
#   an exported GITHUB_TOKEN is ignored, local clones, changes, runs and the provider key
#   are kept, and connecting again allows selecting and publishing.
def test_disconnect_removes_access_clears_the_selection_and_keeps_local_work(ui, monkeypatch, capsys):
    from harness import cli
    from harness.runtime import provider_keys

    fake = ui["fake"]
    provider_keys.save("anthropic", "sk-ant-unrelated-connection-000000000000")
    clone = _connect_and_choose(ui)
    meta = get(ui, "/api/meta")
    assert meta["repo_chosen"] is True and meta["repo_clone_of"] == FULL
    # A local change in the clone, made by hand, and the run's record.
    (clone / "notes.txt").write_text("mine\n")
    run_before = get(ui, "/api/run/run-1/live")
    assert run_before["eligibility"]["destination"] == FULL
    # An approval recorded while connected, whose publisher had not started.
    w = ui["world"]
    approved = stages.authorize(w["run_dir"], approve_body(ui, "run-1", w["tip"]),
                                where=w["where"], git_base=w["git_base"],
                                viewer=viewer_of(ui["fake"]))

    _, r = post(ui, "/api/github/disconnect", {})
    seen = len(fake.calls)
    assert r["connected"] is False and r["source"] == "disconnected"
    assert r["cleared_selection"] == FULL and r["revoke_url"].startswith("https://github.com/")
    assert not auth.token_path().exists() and auth.disconnected() is not None
    assert auth.load_token() == (None, "disconnected")
    # Nothing reads as connected, and no GitHub repository is chosen for new work.
    assert get(ui, "/api/github")["connected"] is False
    meta = get(ui, "/api/meta")
    assert meta["repo_chosen"] is False and meta["repo_path"] == "" and meta["repo_clone_of"] is None

    # Every authenticated operation is refused, and none reaches GitHub.
    repos = get(ui, "/api/github/repos")
    assert repos["repos"] == [] and repos["kind"] == "disconnected" and repos["recovery"]
    _, sel = post(ui, "/api/github/select", {"full_name": FULL})
    assert sel["ok"] is False and sel["kind"] == "disconnected"
    _, started = post(ui, "/api/run/run-1/git/authorize",
                      approve_body(ui, "run-1", ui["world"]["tip"]))
    assert started["started"] is False and started["kind"] == "disconnected"
    assert "disconnected" in started["error"] and started["recovery"]
    # A publisher started anyway (the page bypassed) refuses on its own, and
    # records why, so the run page can say it.
    monkeypatch.setattr(gh_client, "urllib_transport", fake)
    monkeypatch.setattr(cli, "_config_for", lambda _args: ui["config"])
    assert cli.main(_publish_argv(ui, approved["auth_id"])) == 3
    assert "disconnected" in capsys.readouterr().err
    [failed] = [e for e in read_publication("run-1") if e.get("event") == "failed"]
    assert failed["kind"] == "disconnected" and failed["step"] == "start"
    assert fake.calls[seen:] == [], "a request reached GitHub after the disconnection"
    assert git(ui["world"]["bare"], "branch", "--list", "haskap/*") == "", "something was pushed"

    # An exported GITHUB_TOKEN is not used either until GitHub is connected again.
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    assert get(ui, "/api/github")["connected"] is False
    assert get(ui, "/api/github/repos")["kind"] == "disconnected"
    assert fake.calls[seen:] == []
    monkeypatch.delenv("GITHUB_TOKEN")

    # Kept: the clone and its local change, the run and its repository reference,
    # the Haskap sign-in (these requests carry it) and the provider connection.
    assert (clone / "notes.txt").read_text() == "mine\n" and (clone / ".git").is_dir()
    run_after = get(ui, "/api/run/run-1/live")
    assert run_after["eligibility"]["destination"] == FULL
    assert provider_keys.saved_key("ANTHROPIC_API_KEY") == "sk-ant-unrelated-connection-000000000000"
    diff = get(ui, "/api/run/run-1/diff")
    assert diff["repo"] == FULL and diff["tip"] == ui["world"]["tip"]
    assert diff["freshness"]["known"] is False and diff["freshness"]["kind"] == "disconnected"

    # Connecting again works: the repository can be chosen and published.
    (clone / "notes.txt").unlink()
    _, again = post(ui, "/api/github/connect", {"token": TOKEN})
    assert again["connected"] is True and auth.disconnected() is None
    _, s = post(ui, "/api/github/select", {"full_name": FULL})
    assert s["ok"] is True, s
    assert get(ui, "/api/meta")["repo_clone_of"] == FULL
    assert publish_cmd("run-1", ui["world"]["tip"], ui) == 0, capsys.readouterr().err
    assert git(ui["world"]["bare"], "rev-parse", "refs/heads/haskap/run-1^{tree}") == git(
        ui["world"]["copy"], "rev-parse", f"{ui['world']['tip']}^{{tree}}")


# Checks that a person's own checkout chosen by path stays chosen after disconnecting; only
#   a managed GitHub clone is the GitHub selection.
def test_a_local_checkout_chosen_by_path_is_not_cleared(ui, tmp_path):
    post(ui, "/api/github/connect", {"token": TOKEN})
    own = ui["world"]["copy"]
    ui["state"].target_override = Path(own)
    _, r = post(ui, "/api/github/disconnect", {})
    assert r["cleared_selection"] == ""
    assert Path(get(ui, "/api/meta")["repo_path"]) == Path(own)


# Checks that a publisher whose token is forgotten after its /user request raises a
#   disconnected GitHubError, sends no further request, records no approval, push or pull
#   request, and pushes nothing.
def test_a_publisher_holding_the_old_token_stops_before_its_next_request(world):
    auth.save_token(TOKEN)
    fake, calls_at_disconnect = world["fake"], []

    # Transport that forwards to the stand-in and forgets the token right after the first
    #   /user request.
    # Returns: the stand-in's answer.
    def disconnect_after_user(method, url, headers, body):
        out = fake(method, url, headers, body)
        if url.endswith("/user") and not calls_at_disconnect:
            auth.forget_token()
            calls_at_disconnect.append(len(fake.calls))
        return out

    client = GitHubClient(TOKEN, api="https://api.test", transport=disconnect_after_user,
                          live=True)
    with pytest.raises(GitHubError) as exc:
        _publish(world, client=client)
    assert exc.value.kind == "disconnected"
    assert fake.calls[calls_at_disconnect[0]:] == []
    assert not any(e.get("event") in ("approved", "pushed", "pr_opened")
                   for e in read_publication("run-1"))
    assert subprocess.run(["git", "-C", str(world["bare"]), "branch", "--list", "haskap/*"],
                          capture_output=True, text=True, check=True).stdout.strip() == ""


# Checks that a token forgotten between the checks and the push makes the push re-check and
#   refuse (disconnected), so no branch is pushed.
def test_a_push_with_the_old_token_is_refused(world):
    auth.save_token(TOKEN)
    fake = world["fake"]

    # Transport that forwards to the stand-in and forgets the token when the haskap/ branch
    #   is looked up.
    # Returns: the stand-in's answer.
    def disconnect_on_branch_lookup(method, url, headers, body):
        out = fake(method, url, headers, body)
        if "/git/ref/heads/haskap" in url:
            auth.forget_token()
        return out

    client = GitHubClient(TOKEN, api="https://api.test", transport=disconnect_on_branch_lookup,
                          live=True)
    with pytest.raises(GitHubError) as exc:
        _publish(world, client=client)
    assert exc.value.kind == "disconnected"
    assert subprocess.run(["git", "-C", str(world["bare"]), "branch", "--list", "haskap/*"],
                          capture_output=True, text=True, check=True).stdout.strip() == "", "pushed"


# Checks that a clone refresh holding a token forgotten since raises a disconnected
#   GitHubError and leaves the clone and its origin/main unchanged.
def test_a_fetch_with_the_old_token_is_refused(world):
    auth.save_token(TOKEN)
    seed = world["tmp"] / "seed"
    (seed / "later.txt").write_text("later\n")
    git(seed, "add", "-A"); git(seed, "commit", "-qm", "later"); git(seed, "push", "-q", "origin", "main")
    before = git(world["clone"], "rev-parse", "HEAD")
    auth.forget_token()
    with pytest.raises(GitHubError) as exc:
        ensure_clone(FULL, "main", token=TOKEN, root=world["clone"].parent.parent,
                     git_base=world["git_base"], live=True)
    assert exc.value.kind == "disconnected"
    assert git(world["clone"], "rev-parse", "HEAD") == before
    assert git(world["clone"], "rev-parse", "origin/main") == before, "fetched with the old token"


# Checks that a client holding the old token is refused (disconnected) without a request
#   after a different token was connected.
def test_a_different_token_connected_since_is_not_the_old_one(world):
    auth.save_token(TOKEN)
    client = GitHubClient(TOKEN, api="https://api.test", transport=world["fake"], live=True)
    auth.save_token("ghp_" + "N" * 36)
    with pytest.raises(GitHubError) as exc:
        client.viewer()
    assert exc.value.kind == "disconnected" and world["fake"].calls == []
