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
from harness.github import client as gh_client
from harness.ui import reader
from tests.support.github_world import (
    FULL,
    TOKEN,
    approve_body,
    get,
    git,
    post,
    publish_cmd,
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

# Checks that a run awaiting approval reads as "Ready for review" with the approve action,
#   is eligible for its destination, has no publication, and shows as awaiting in the runs
#   list.
def test_a_run_awaiting_approval_reads_as_needing_you(ui):
    lv = get(ui, "/api/run/run-1/live")
    assert lv["phase"] == {"phase": "awaiting", "action": "approve",
                           "next": reader._PHASE_OF_STATUS["awaiting_approval"][2],
                           "label": "Ready for review"}
    assert lv["eligibility"]["state"] == "eligible" and lv["eligibility"]["destination"] == FULL
    assert lv["publication"] == {"state": "none"}
    [row] = [r for r in get(ui, "/api/runs")["runs"] if r["run_id"] == "run-1"]
    assert row["phase"]["phase"] == "awaiting"


# Checks that the diff endpoint serves the reviewed candidate's patch, findings and
#   destination repository.
def test_the_diff_endpoint_serves_the_candidate_the_reviewers_read(ui):
    d = get(ui, "/api/run/run-1/diff")
    assert d["matches_run"] is True and d["tip"] == ui["world"]["tip"]
    assert "-    return sum(xs) + 1" in d["patch"] and d["truncated"] is False
    assert [f["check"] for f in d["findings"]] == ["tests", "human_approval"]
    assert d["repo"] == FULL, "the page must name where publish will push"


# Checks that approving spawns `harness publish --authorization <id> -- <run>`, never the token in
#   arguments or environment, and that a second approval while one runs is refused as busy.
def test_publish_is_spawned_with_the_authorization_and_never_the_token(ui, monkeypatch):
    seen = {}

    # Process stand-in returned by the stubbed spawn: pid 4242, always running.
    class P:
        pid = 4242
        # Returns: None (still running).
        def poll(self):
            return None

    # Records the spawned argv and environment.
    # Returns: a P stand-in.
    def fake_popen(argv, **kw):
        seen["argv"], seen["env"] = argv, kw.get("env") or {}
        return P()

    ui["state"].spawn = fake_popen
    auth.save_token(TOKEN)
    body = approve_body(ui, "run-1", ui["world"]["tip"])
    _, r = post(ui, "/api/run/run-1/git/authorize", body)
    assert r["started"] is True
    argv = seen["argv"]
    assert argv[-2:] == ["--", "run-1"]
    assert argv[argv.index("--authorization") + 1] == r["auth_id"]
    assert not any(TOKEN in a for a in argv)
    assert TOKEN not in json.dumps(seen["env"])
    _, again = post(ui, "/api/run/run-1/git/authorize", {**body, "draft": False})
    assert again["started"] is False and again["kind"] == "busy"
    assert len(get(ui, "/api/run/run-1/git/status?live=0")["authorizations"]) == 1, \
        "a refused approval records nothing"


# Checks that there is no one-step publish route: the request is not found and publishes
#   nothing.
def test_there_is_no_one_step_publish_route(ui):
    status, r = post(ui, "/api/run/run-1/publish", {"tip": ui["world"]["tip"],
                                                    "destination": FULL})
    assert status == 404 and r.get("started") is not True and ui["fake"].pulls == []


# Checks that an approval whose candidate commit is not the one the run holds is refused, with
#   nothing recorded or started.
@pytest.mark.parametrize("tip", ["", "abc", "G" * 40, "0" * 39, "0" * 40])
def test_publish_needs_the_commit_that_was_read(ui, tip):
    _, r = post(ui, "/api/run/run-1/git/authorize", approve_body(ui, "run-1", tip))
    assert r["started"] is False and r["kind"] == "candidate_changed"
    assert get(ui, "/api/run/run-1/git/status?live=0")["authorizations"] == []


# Checks that approving for an unknown run answers 404.
def test_publish_of_an_unknown_run_is_404(ui):
    status, _ = post(ui, "/api/run/nope/git/authorize", {"operation": "open_pr"})
    assert status == 404


# Checks that the publish child, run in process with the stand-in, opens a draft pull request
#   holding the approved commit (the candidate's tree), and that the run page then reads as
#   finished and published.
def test_the_publish_command_opens_the_pr_and_the_page_reads_it(ui, capsys):
    auth.save_token(TOKEN)
    code = publish_cmd("run-1", ui["world"]["tip"], ui)
    assert code == 0, capsys.readouterr().err
    assert "pull request: https://github.test/" in capsys.readouterr().out
    lv = get(ui, "/api/run/run-1/live")
    assert lv["phase"]["phase"] == "finished" and lv["phase"]["action"] == "open_pr"
    assert lv["publication"]["state"] == "published" and lv["publication"]["pr_number"] == 1
    bare = ui["world"]["bare"]
    assert git(bare, "rev-parse", "refs/heads/haskap/run-1^{tree}") == git(
        ui["world"]["copy"], "rev-parse", f"{ui['world']['tip']}^{{tree}}")


# Checks that a candidate changed after it was approved fails in the child with exit code 3 and
#   a next step, and that the run page reads as blocked and offers a reload.
def test_a_failed_publish_reads_as_blocked_with_the_recovery(ui, capsys):
    from harness import cli

    auth.save_token(TOKEN)
    state, argv = ui["state"], []
    state.spawn = lambda a, **kw: argv.extend(a) or type("X", (), {"pid": 1, "poll": lambda s: 0})()
    _, r = post(ui, "/api/run/run-1/git/authorize", approve_body(ui, "run-1", ui["world"]["tip"]))
    assert r["started"], r
    wt = ui["world"]["wt"]
    (wt.path / "src" / "app.py").write_text("def total(xs):\n    return 0\n")
    git(wt.path, "commit", "-qam", "changed after approval")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cli, "_config_for", lambda _args: ui["config"])
        mp.setattr(gh_client, "urllib_transport", ui["fake"])
        assert cli.main(argv[3:]) == 3
    err = capsys.readouterr().err
    assert "not done" in err and "next:" in err
    lv = get(ui, "/api/run/run-1/live")
    # A candidate that changed is fixed by reading the change again, not by pressing
    # the same button: the page offers a reload.
    assert lv["phase"]["phase"] == "blocked" and lv["phase"]["action"] == "reload"
    assert "review the candidate again" in lv["phase"]["next"]
    assert ui["fake"].pulls == []


# Checks that run ids that are paths or options are refused by the UI and the CLI, and that
#   no publication record is created.
@pytest.mark.parametrize("run_id", ["..", ".", "a..b/c", "--tip=0"])
def test_a_run_id_that_is_a_path_or_an_option_is_refused(ui, run_id):
    from harness import cli
    from harness.github.record import publications_root

    status, r = ui["state"].git_authorize(run_id, {"operation": "open_pr", "confirm": True})
    assert status == 404 and r["kind"] == "input"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cli, "_config_for", lambda _args: ui["config"])
        assert cli.main(["publish", "--tip", "0" * 40, "--destination", FULL, "--",
                         run_id]) == 1
        assert cli.main(["publish", "--authorization", "0" * 16, "--", run_id]) == 1
    assert not publications_root().exists()


# Checks that resuming a run id that is a path does not start anything.
def test_resume_refuses_a_run_id_that_is_a_path(ui):
    _, r = post(ui, "/api/run/../resume", {})
    assert r.get("started") is not True


# --------------------------------------------------------------------------
# The phase table covers everything the reader can say
# --------------------------------------------------------------------------

# Checks that every run status the reader can report has a phase, and that blocked and
#   awaiting phases have a next sentence except for the listed statuses.
def test_every_status_has_a_phase_and_a_way_forward():
    missing = (reader.TERMINAL_STATUSES | {"running", "unknown", "unreadable"}) - set(reader._PHASE_OF_STATUS)
    assert not missing, missing
    for status, (phase, action, sentence) in reader._PHASE_OF_STATUS.items():
        assert phase in reader.PHASES
        if phase in ("blocked", "awaiting") and status not in ("no_work_started", "unreadable",
                                                             "unknown", "spec_interrupted"):
            assert sentence, status


# Checks that a publication's state decides the phase over the run status, and that a quiet
#   run is working while a lost one is blocked.
def test_publication_decides_the_phase_over_the_run_status():
    assert reader.phase_of("awaiting_approval", running=False,
                           publication={"state": "published"})["phase"] == "finished"
    assert reader.phase_of("awaiting_approval", running=False,
                           publication={"state": "in_progress"})["phase"] == "working"
    f = reader.phase_of("awaiting_approval", running=False, publication={
        "state": "failed", "kind": "draft_unsupported", "recovery": "open it yourself"})
    assert f == {"phase": "blocked", "action": "open_compare", "next": "open it yourself"}
    # Quiet is still working; lost (its process gone without an outcome) is not: it is resumed
    # from its record.
    assert reader.phase_of("running", running=True, liveness="quiet")["phase"] == "working"
    lost = reader.phase_of("running", running=False, liveness="lost")
    assert lost["phase"] == "blocked" and lost["action"] == "resume" and lost["lost"] and lost["next"]


# Checks that resuming spawns a run under a new id that the page can follow and stop.
def test_resume_spawns_under_a_new_id_the_page_can_open(ui, monkeypatch):
    seen = {}

    # Process stand-in returned by the stubbed spawn: pid 7, always running.
    class P:
        pid = 7
        # Returns: None (still running).
        def poll(self):
            return None

    ui["state"].spawn = lambda argv, **kw: seen.setdefault("argv", argv) and P()
    _, r = post(ui, "/api/run/run-1/resume", {})
    assert r["started"] is True and r["run_id"] != "run-1"
    argv = seen["argv"]
    assert argv[-2:] == ["--", "run-1"]
    assert argv[argv.index("--new-run-id") + 1] == r["run_id"]
    assert ui["state"].process_state(r["run_id"])["pid"] == 7, "the page can stop it too"


# Checks that a repository can be chosen without configuring its tests, that setup names an
#   unavailable runner or a detected or default command, and that a test command given with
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
    assert v["source"] == "override" and v["status"] == "missing_runtime", v
    s.test_command = ""
    v = ui["state"].verification(s)
    assert v["command"] and v["source"] in ("detected", "default"), v
    status, r = post(ui, "/api/github/select", {"full_name": FULL, "test_command": "git status"})
    assert status == 200 and r["ok"] and r["test_command"] == "git status"


# Checks that an exported GITHUB_TOKEN is passed to the publish child and never to a run
#   child.
def test_an_exported_token_reaches_the_publisher_and_nothing_else(ui, monkeypatch):
    seen = {}

    # Process stand-in returned by the stubbed spawn: pid 1, always running.
    class P:
        pid = 1

        # Returns: None (still running).
        def poll(self):
            return None

    from harness.ui import host_runs

    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    ui["state"].spawn = lambda argv, **kw: seen.update({"publish" if "publish" in argv
                                                        else "run": kw.get("env") or {}}) or P()
    ui["state"].git_authorize("run-1", approve_body(ui, "run-1", ui["world"]["tip"]))
    # A run the page starts is a host run (`harness host run`, host_runs.launch).
    monkeypatch.setattr(ui["state"], "host_runs_root", ui["world"]["tmp"] / "host-runs",
                        raising=False)
    ui["state"].host_spawn = lambda argv, **kw: seen.update(run=kw.get("env") or {}) or P()
    assert host_runs.launch(ui["state"], "host-1", {}, model="claude-code/m", usd=1.0,
                            goal="x", repo="")[0] == 202
    assert seen["publish"].get("GITHUB_TOKEN") == TOKEN
    assert "GITHUB_TOKEN" not in seen["run"], "a run must never inherit the token"
