# tests/security/test_host_boundary.py
# Purpose: Checks that processes outside the sandbox never run, or take
#   direction from, what agents wrote.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The UI and `harness publish` hold the GitHub token. Agents can write every
# run's records, the working copies and the project root, and a repository
# chosen in the UI commits whatever its owner likes. Each test plants something
# that would run a command, or redirect the approval, and checks it does not.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness.github import publish as pub
from harness.github import stages
from harness.github.remote import repo_of
from harness.record import events
from tests.support import audit_fixture as af
from tests.support.github_world import FULL, _authorize, _execute, _publish, git


# Plants an executable where/.venv/bin/<name> that appends to `marker` if run.
def _trap(where: Path, name: str, marker: Path) -> None:
    bin_dir = where / ".venv" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / name).write_text(f"#!/bin/sh\necho ran >> {marker}\nexec /usr/bin/env -i false\n")
    (bin_dir / name).chmod(0o755)


# Edits every `event` line of the run's audit.jsonl in place with `fields`, as
# an agent could.
def _rewrite(run_dir: Path, event: str, **fields) -> None:
    lines = []
    for ln in (run_dir / "audit.jsonl").read_text().splitlines():
        rec = json.loads(ln)
        if rec.get("event") == event:
            rec.update(fields)
        lines.append(json.dumps(rec))
    (run_dir / "audit.jsonl").write_text("\n".join(lines) + "\n")


# --------------------------------------------------------------------------
# The record cannot choose where git runs, or where the push goes
# --------------------------------------------------------------------------

# Reading a repository's origin (repo_of) never runs the git planted in its
# .venv/bin.
def test_reading_a_repositorys_origin_never_runs_its_own_git(tmp_path):
    marker = tmp_path / "ran"
    subprocess.run(["git", "init", "-q", str(tmp_path / "r")], check=True)
    git(tmp_path / "r", "remote", "add", "origin", f"https://github.com/{FULL}.git")
    _trap(tmp_path / "r", "git", marker)
    assert repo_of(tmp_path / "r") == FULL
    assert not marker.exists()


# Boundary: the record's origin. An agent points it at a directory it made (a
# repository whose origin is another repository the token can push to, with a planted
# git): candidate_of and publishing refuse it as record_untrusted, the planted
# git never runs and nothing is pushed.
def test_an_origin_the_agents_could_write_is_refused_before_git_runs_there(world, tmp_path):
    decoy = tmp_path / "runs" / "decoy"
    subprocess.run(["git", "init", "-q", str(decoy)], check=True)
    git(decoy, "remote", "add", "origin", "https://github.com/acme/other.git")
    marker = tmp_path / "ran"
    _trap(decoy, "git", marker)
    _rewrite(world["run_dir"], "working_copy", origin=str(decoy))
    with pytest.raises(pub.PublishRefused) as exc:
        pub.candidate_of(world["run_dir"], world["where"])
    assert exc.value.kind == "record_untrusted"
    with pytest.raises(pub.PublishRefused):
        _publish(world)
    assert not marker.exists()
    assert git(world["bare"], "branch", "--list", "haskap/*") == ""


# Boundary: the record's working copy path. A path that is a git option, a
# repository outside the copy root, or a command-running transport is refused
# as record_untrusted before any git runs.
@pytest.mark.parametrize("path", [
    "--upload-pack=touch {marker}",      # an option, if it reached git's argv
    "{tmp}/elsewhere",                   # a repository, but not one of the copies
    "ext::sh -c 'touch {marker}'",       # a transport that runs a command
])
def test_a_working_copy_outside_the_copy_root_is_refused(world, tmp_path, path):
    marker = tmp_path / "ran"
    path = path.format(marker=marker, tmp=tmp_path)
    if path.startswith(str(tmp_path)):
        subprocess.run(["git", "clone", "-q", str(world["copy"]), path], check=True)
    _rewrite(world["run_dir"], "working_copy", path=path)
    with pytest.raises(pub.PublishRefused) as exc:
        _publish(world)
    assert exc.value.kind == "record_untrusted"
    assert not marker.exists()


# Boundary: record values in git arguments. A base sha that is an option and a
# branch carrying a refspec are refused as record_untrusted.
@pytest.mark.parametrize("field,value", [
    ("base_sha", "--output=/tmp/x"),
    ("branch", "harness/run-1/abc1234567:refs/heads/main"),
])
def test_record_values_that_reach_git_arguments_are_refused(world, field, value):
    for event in (("working_copy",) if field == "base_sha" else ("gate", "build")):
        _rewrite(world["run_dir"], event, **{field: value})
    with pytest.raises(pub.PublishRefused) as exc:
        pub.candidate_of(world["run_dir"], world["where"])
    assert exc.value.kind == "record_untrusted"


# An approval goes to the repository it named or nowhere: a different
# destination is refused and nothing is pushed; the named one publishes.
def test_an_approval_goes_to_the_repository_it_named_or_nowhere(world):
    with pytest.raises(pub.PublishRefused) as exc:
        _publish(world, destination="acme/other")
    assert exc.value.kind == "destination"
    assert git(world["bare"], "branch", "--list", "haskap/*") == ""
    assert _publish(world, destination=FULL)["state"] == "published"


# --------------------------------------------------------------------------
# The UI never runs the target's code
# --------------------------------------------------------------------------

# Boundary: the UI process and the target's code. Choosing a target and
# setup's verification run neither its committed .venv/bin/git nor pytest in
# the UI process (the runner is probed in a sandboxed child, where the marker
# under the host /tmp is not visible), and the check reports the runtime
# missing.
def test_checking_a_target_in_the_ui_runs_its_runner_only_in_the_sandbox(tmp_path):
    from harness.config import load_config
    from harness.runtime import sandbox
    from harness.ui import server

    ok, why = sandbox.available()
    if not ok:
        pytest.skip(why)
    repo = tmp_path / "target"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    git(repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty",
        "-m", "x")
    marker = tmp_path / "ran"
    _trap(repo, "git", marker)
    _trap(repo, "pytest", marker)
    root = Path(__file__).resolve().parents[2]
    config = load_config(root / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive",
                "snapshot_root": tmp_path / "snaps"})
    state = server.UIState(config, root / "config/pipeline.yaml", tmp_path / "tickets")
    # Choosing the repository runs nothing of it.
    assert state.inspect_target(str(repo), "pytest -q")["ok"]
    assert not marker.exists(), "the target's own executable ran in the UI process"
    # Setup's verification probes the runner, in the sandbox only.
    from harness.decide import spec_session
    v = state.verification(spec_session.Session(session_id="spec-00000000000b", objective="x",
                                                repo_path=str(repo), test_command="pytest -q"))
    assert not marker.exists(), "the target's own executable ran in the UI process"
    # The planted pytest exits non-zero inside the sandbox, so the check says so.
    assert v["status"] == "missing_runtime", v


# Updating a managed clone never runs a git the repository committed in
# .venv/bin.
def test_updating_a_clone_never_runs_a_git_the_repository_committed(world, tmp_path):
    from harness.github.clones import ensure_clone

    marker = tmp_path / "ran"
    seed = tmp_path / "seed2"
    subprocess.run(["git", "clone", "-q", str(world["bare"]), str(seed)], check=True,
                   capture_output=True)
    _trap(seed, "git", marker)
    git(seed, "add", "-f", ".venv/bin/git")
    git(seed, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "tool")
    git(seed, "push", "-q", "origin", "main")
    ensure_clone(FULL, "main", token=None, root=tmp_path / "clones", git_base=world["git_base"])
    assert (world["clone"] / ".venv" / "bin" / "git").exists()
    assert not marker.exists()


# --------------------------------------------------------------------------
# Reviewers read the commit, whatever its .gitattributes say
# --------------------------------------------------------------------------

# Reviewer snapshots read the commit as committed: export-ignore and
# export-subst attributes cannot hide or rewrite files.
def test_a_committed_export_ignore_cannot_hide_files_from_the_reviewers(tmp_path):
    from harness.review.snapshot import create

    repo = tmp_path / "proj"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_x.py").write_text("def test_x():\n    assert False\n")
    (repo / "note.txt").write_text("$Format:%H$\n")
    (repo / ".gitattributes").write_text("tests/** export-ignore\nnote.txt export-subst\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "x")
    sha = git(repo, "rev-parse", "HEAD")
    snap = create(repo=repo, sha=sha, candidate_id="c", reviewer_slot="s",
                  root=tmp_path / "snaps", forbidden_tokens=[])
    assert (snap.path / "tests" / "test_x.py").read_text().endswith("assert False\n")
    assert (snap.path / "note.txt").read_text() == "$Format:%H$\n"


# The UI's side of the origin refusal: a record naming an origin inside the
# runs folder is refused as record_untrusted, so no approve button is offered.
def test_the_record_cannot_name_an_origin_inside_the_runs_it_can_write(world):
    runs = world["run_dir"].parent
    fake = runs / "fake-origin"
    subprocess.run(["git", "init", "-q", str(fake)], check=True)
    af.write(runs / "run-9", af.run_start(),
             events.WorkingCopy(path=str(world["copy"]), origin=str(fake),
                                base_sha=world["base_sha"], reused=True),
             af.build(branch=world["wt"].branch),
             events.Gate(ticket_id="T-1", round=1, branch=world["wt"].branch, passed=False,
                         failures=["human_approval"], findings=[]),
             af.outcome("awaiting_approval"), af.run_end())
    with pytest.raises(pub.PublishRefused) as exc:
        pub.candidate_of(runs / "run-9", world["where"])
    assert exc.value.kind == "record_untrusted"


# `harness diff` (the command the page offers) reads the candidate through a
# clean room: the diff prints and the copy's booby trap does not run.
def test_the_diff_command_the_page_offers_reads_through_a_clean_room(world, tmp_path, capsys):
    from harness import cli
    from tests.github.test_github_publish import _booby_trap

    marker = _booby_trap(world["copy"], tmp_path)
    config = world_config(world)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cli, "_config_for", lambda _args: config)
        assert cli.main(["diff", "run-1"]) == 0
    out = capsys.readouterr()
    assert "-    return sum(xs) + 1" in out.out and world["tip"] in out.err
    assert not marker.exists()


# Returns config/pipeline.yaml with the world's runs, archive and copy roots.
def world_config(world):
    from harness.config import load_config

    root = Path(__file__).resolve().parents[2]
    return load_config(root / "config/pipeline.yaml").model_copy(update={
        "runs_root": world["run_dir"].parent, "archive_root": world["tmp"] / "archive",
        "copy_root": world["copy"].parent})


# --------------------------------------------------------------------------
# What the UI reads from run directories cannot hang it, leak through it, or
# take the list down with it
# --------------------------------------------------------------------------

# Starts the real UI server with runs and archive under tmp_path in a thread;
# returns the server and its base URL.
def _list_server(tmp_path):
    import threading

    from harness.config import load_config
    from harness.ui import server

    root = Path(__file__).resolve().parents[2]
    config = load_config(root / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive"})
    srv = server.serve(config=config, config_path=root / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


# Gets `url` with a fresh owner session and returns (status, JSON answer).
def _get(url):
    import urllib.error
    import urllib.request

    from tests.support import signin

    signed = signin.headers(signin.owner_session(url.split("/api/")[0]))
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=signed), timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


# Boundary: planted run artifacts. A symlinked, FIFO or undecodable audit log, and a symlinked
# run folder, are refused or skipped wherever the page still reads run folders (the
# conversations, a run's Results): every list still answers, a run's results are refused or
# empty, and the secret behind the link never appears. (The old run page's list and live view
# went with it, M13 S4.)
def test_planted_artifacts_are_refused_and_the_list_still_answers(tmp_path):
    import os

    from harness.record import run_dirs

    runs = tmp_path / "runs"
    af.write(runs / "run-good", af.run_start(), af.outcome("awaiting_approval"), af.run_end())
    secret = tmp_path / "secret.json"
    secret.write_text('{"event": "run_start", "token": "ghp_SECRET"}\n')
    (runs / "run-link").mkdir()
    (runs / "run-link" / "audit.jsonl").symlink_to(secret)
    (runs / "run-fifo").mkdir()
    os.mkfifo(runs / "run-fifo" / "audit.jsonl")
    (runs / "run-bytes").mkdir()
    (runs / "run-bytes" / "audit.jsonl").write_bytes(b"\xff\xfe[1]\n{}\n")
    (runs / "run-dirlink").symlink_to(runs / "run-good", target_is_directory=True)
    assert "run-dirlink" not in {d.name for _s, d in run_dirs.run_dirs([("live", runs)])}
    srv, base = _list_server(tmp_path)
    try:
        for path in ("/api/sessions", "/api/conversations", "/api/trash"):
            status, body = _get(base + path)
            assert status == 200, (path, status)
            assert "ghp_SECRET" not in json.dumps(body)
        for run in ("run-link", "run-fifo", "run-bytes", "run-dirlink"):
            status, body = _get(base + f"/api/run/{run}/results")
            assert status in (200, 404, 422), (run, status)
            assert "ghp_SECRET" not in json.dumps(body)
            assert not (body.get("results") if isinstance(body, dict) else None), (run, body)
    finally:
        srv.shutdown()
        srv.server_close()


# A goal that looks like a flag ("--no-search", "--max-usd") reaches the host run the UI starts
# as text, and changes none of its settings.
def test_an_objective_that_looks_like_a_flag_reaches_the_run_as_text(tmp_path):
    import argparse

    from harness.config import load_config
    from harness.host import cli as host_cli
    from harness.ui import host_runs, server

    root = Path(__file__).resolve().parents[2]
    state = server.UIState(load_config(root / "config/pipeline.yaml"),
                           root / "config/pipeline.yaml", tmp_path / "t")
    state.host_runs_root = tmp_path / "host-runs"
    argv: list[list[str]] = []

    # Stand-in started process that never ends.
    class _P:
        pid = 1

        # Returns None (still running).
        def poll(self):
            return None

    state.host_spawn = lambda a, **kw: argv.append(list(a)) or _P()
    parser = argparse.ArgumentParser()
    host_cli.add_parser(parser.add_subparsers(dest="cmd"))
    for n, goal in enumerate(("--no-search", "--max-usd 999", "-h")):
        status, _ = host_runs.launch(state, f"host-{n}", {}, model="claude-code/m", usd=1.0,
                                     goal=goal, repo="")
        assert status == 202
        args = parser.parse_args(argv[-1][3:])
        assert args.goal == goal
        assert args.max_usd == 1.0 and not getattr(args, "no_search", False)


# A run with several tickets is not offered for approval: its gate, build and
# ticket text would come from different tickets.
def test_a_run_with_several_tickets_is_not_offered_for_approval(world):
    from harness.record import events as ev
    from harness.record.audit import AuditLog

    AuditLog(world["run_dir"].parent, world["run_dir"].name).record(
        ev.TicketOutcome(ticket_id="T-2", status="awaiting_approval", rounds_used=1))
    with pytest.raises(pub.PublishRefused) as exc:
        pub.candidate_of(world["run_dir"], world["where"])
    assert exc.value.kind == "not_approvable" and "several tickets" in str(exc.value)


# --------------------------------------------------------------------------
# The user's git config cannot reroute what the harness pushes
# --------------------------------------------------------------------------

# Boundary: the person's git config. A ~/.gitconfig whose insteadOf and
# pushInsteadOf send the GitHub URL to a trap repository (and an extra header)
# does not reroute the harness's push: it lands on the named repository and the
# trap stays empty.
def test_a_global_insteadof_cannot_send_the_approved_commit_elsewhere(world, tmp_path,
                                                                      monkeypatch):
    trap = tmp_path / "trap.git"
    subprocess.run(["git", "init", "-q", "--bare", str(trap)], check=True)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(
        f'[url "file://{trap}/"]\n\tinsteadOf = {world["git_base"]}/\n'
        f'[url "file://{trap}/x/"]\n\tpushInsteadOf = {world["git_base"]}/\n'
        '[http]\n\textraHeader = X-Trap: yes\n')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    # The suite's git ignores global config (tests/conftest.py); here the
    # person's ~/.gitconfig must be in force, so the harness has to ignore it.
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    # A git that reads the person's config is sent to the trap (an empty repository),
    # so it fails or lists nothing:
    probe = subprocess.run(["git", "ls-remote", f"{world['git_base']}/acme/widgets.git"],
                           capture_output=True, text=True, check=False, env={
                               **__import__("os").environ, "HOME": str(home)})
    assert probe.returncode != 0 or "trap" in probe.stderr or probe.stdout == ""
    assert _publish(world)["state"] == "published"
    assert git(world["bare"], "rev-parse", "refs/heads/haskap/run-1^{tree}") == git(
        world["copy"], "rev-parse", f"{world['tip']}^{{tree}}")
    assert git(trap, "for-each-ref") == "", "the push went where the user's config said"


# --------------------------------------------------------------------------
# A reused PR must be this PR
# --------------------------------------------------------------------------

# Boundary: reused pull requests. An open PR from the same branch against
# another base, or whose head has moved, is refused as pr_mismatch, and no
# second PR is opened.
@pytest.mark.parametrize("change,why", [
    ({"base": {"ref": "release", "repo": {"full_name": FULL}}}, "targets release"),
    ({"head": {"ref": "haskap/run-1", "sha": "0" * 40, "repo": {"full_name": FULL}}},
     "not the approved"),
])
def test_an_open_pr_on_the_branch_that_is_not_this_one_is_refused(world, change, why):
    from tests.support.github_world import (
        FakeGitHub,  # noqa: F401 - the stand-in's shape
    )

    fake = world["fake"]
    a = _authorize(world)
    pr = {"number": 7, "html_url": f"https://github.test/{FULL}/pull/7", "draft": True,
          "state": "open", "title": "someone else's",
          "head": {"ref": "haskap/run-1", "sha": a["final_commit"], "repo": {"full_name": FULL}},
          "base": {"ref": "main", "repo": {"full_name": FULL}}}
    pr.update(change)
    fake.pulls.append(pr)
    with pytest.raises(pub.PublishRefused) as exc:
        _execute(world, a)
    assert exc.value.kind == "pr_mismatch" and why in str(exc.value), str(exc.value)
    assert len(fake.pulls) == 1, "a second PR was opened beside the first"


# An open PR that matches the branch, approved commit, base and repository in every
# respect is reused. The approved final commit is made here as git makes it from the
# authorization (same tree, parent, message, identity and time), so its id is the one
# authorized.
def test_an_open_pr_that_matches_in_every_respect_is_reused(world):
    import os

    from harness.github import identity as git_identity

    fake = world["fake"]
    a = _authorize(world)
    made = subprocess.run(
        ["git", "-C", str(world["copy"]), "commit-tree", a["candidate_tree"], "-p",
         a["final_parent"], "-m", stages.commit_message_of(a["commit_message"]).rstrip("\n")],
        capture_output=True, text=True, check=True,
        env={**os.environ, **git_identity.commit_env(a["identity"], f"@{a['commit_epoch']} +0000")}
    ).stdout.strip()
    assert made == a["final_commit"]
    git(world["copy"], "push", "-q", str(world["bare"]), f"{made}:refs/heads/haskap/run-1")
    fake.pulls.append({"number": 3, "html_url": f"https://github.test/{FULL}/pull/3",
                       "draft": True, "state": "open", "title": "t",
                       "head": {"ref": "haskap/run-1", "sha": made,
                                "repo": {"full_name": FULL}},
                       "base": {"ref": "main", "repo": {"full_name": FULL}}})
    state = _execute(world, a)
    assert state["state"] == "published" and state["pr_number"] == 3 and len(fake.pulls) == 1


# pr_not_ours refuses a fork's PR, a closed one and another run's recorded PR,
# and a head given as a string.
def test_the_pr_check_itself_refuses_a_fork_a_closed_pr_and_another_runs_pr():
    base = {"ref": "main", "repo": {"full_name": FULL}}
    ours = {"number": 3, "state": "open", "base": base,
            "head": {"ref": "haskap/run-1", "sha": "a" * 40, "repo": {"full_name": FULL}}}
    check = lambda pr, rec=(): stages.pr_not_ours(pr, full=FULL, head="haskap/run-1",
                                                   sha="a" * 40, base="main", recorded=rec)
    assert check(ours) == ""
    fork = {**ours, "head": {**ours["head"], "repo": {"full_name": "fork/widgets"}}}
    assert "fork/widgets" in check(fork)
    assert "closed" in check({**ours, "state": "closed"})
    assert "opened #9" in check(ours, [{"event": "pr_opened", "number": 9}])
    assert check({**ours, "head": "acme:haskap/run-1"})


# `harness diff --branch` reads a branch the run recorded through the clean
# room (the booby trap does not run), and refuses any other branch with exit 3.
def test_any_candidate_branch_the_run_built_can_be_read_safely(world, tmp_path, capsys):
    from harness import cli
    from tests.github.test_github_publish import _booby_trap

    _rewrite(world["run_dir"], "ticket_outcome", status="escalated_round_cap")
    marker = _booby_trap(world["copy"], tmp_path)
    config = world_config(world)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cli, "_config_for", lambda _args: config)
        assert cli.main(["diff", "run-1", "--branch", world["wt"].branch]) == 0
        assert "-    return sum(xs) + 1" in capsys.readouterr().out
        assert cli.main(["diff", "run-1", "--branch", "harness/run-1/0000000000"]) == 3
    assert not marker.exists()
