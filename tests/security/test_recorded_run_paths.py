# tests/security/test_recorded_run_paths.py
# Purpose: Checks that the places reading a run's recorded paths stay inside
#   this installation's own data (harness.runtime.own_data).
# Used by: pytest (scripts/run_tests.py collects it).
#
# A run id a record names (resumed_from, a helper's origin run) is a plain name
# beside the run; a file it names relative to the run stays inside it; a
# repository, tree, configuration or earlier ticket in another installation's
# data is not listed, opened or run in. The "other installation" is a synthetic
# checkout's haskap-data under the test's own directory, and an audit hook
# records every file opened, folder listed or scanned and process started
# there: none may be.

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.runtime import own_data

_WATCH: list[str] = []
_SEEN: list[str] = []


# Audit hook: while _WATCH is set, records open, listdir, scandir, process,
# chdir and glob events whose arguments mention a watched path into _SEEN.
def _hook(event: str, args) -> None:
    if not _WATCH or event not in ("open", "os.listdir", "os.scandir", "subprocess.Popen", "os.exec",
                                   "os.chdir", "glob.glob", "glob.glob/2"):
        return
    text = repr(args)
    if any(w in text for w in _WATCH):
        _SEEN.append(f"{event} {text[:200]}")


sys.addaudithook(_hook)


# Provides another installation's data (a run with helpers and spend, a
# configuration, a ticket, a checkpoint and a repository) and starts watching
# it; yields the paths and the list of events seen there. Function scope.
@pytest.fixture
def other(tmp_path):
    data = tmp_path / "livetest" / "checkout" / "haskap-data"
    run = data / "runs" / "run-live0000001"
    (run / "delegations").mkdir(parents=True)
    (run / "audit.jsonl").write_text(json.dumps({"event": "run_start", "run_id": run.name}) + "\n")
    (run / "spans.jsonl").write_text(json.dumps({"cost_usd": 9.5, "stage": "build"}) + "\n")
    (run / "delegations" / "tree.json").write_text(json.dumps({"nodes": [{"id": "d1", "result": "SECRET"}]}))
    config = data / "config" / "pipeline.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("SECRET: 1\n")
    ticket = data / "tickets" / "0044-T-1.md"
    ticket.parent.mkdir(parents=True)
    ticket.write_text("# SECRET\n")
    checkpoint = run / "checkpoint.json"
    checkpoint.write_text("{}")
    repo = data / "projects" / "notes"
    repo.mkdir(parents=True)
    _WATCH[:] = [str(data)]
    _SEEN.clear()
    yield SimpleNamespace(data=data, run=run, config=config, ticket=ticket, repo=repo,
                          checkpoint=checkpoint, seen=_SEEN)
    _WATCH.clear()
    _SEEN.clear()


# Creates this installation's run folder with `records` as its audit.jsonl and
# returns it.
def _ours(tmp_path: Path, *records: dict) -> Path:
    run = tmp_path / "ours" / "runs" / "run-ours0000001"
    run.mkdir(parents=True)
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    return run


# Unit check: own_data.run_named accepts only a plain run name, and
# own_data.inside accepts only a relative path that stays inside the root.
def test_a_run_id_is_a_plain_name_and_a_relative_path_stays_inside(tmp_path):
    root = tmp_path / "runs"
    assert own_data.run_named(root, "run-abc") == root / "run-abc"
    for bad in ("/elsewhere/runs/run-abc", "../run-abc", "a/b", "..", ".", "", None):
        assert own_data.run_named(root, bad) is None, bad
    assert own_data.inside(root, "checkpoints/1.json") == root / "checkpoints" / "1.json"
    for bad in ("/etc/passwd", "../x", "a/../../x", "~/x", ""):
        assert own_data.inside(root, bad) is None, bad


# Boundary: a resumed run's spend (cli._spent_by). A resumed_from naming another
# installation's run by absolute path adds nothing and touches nothing there.
def test_the_spend_of_a_resumed_lineage_does_not_follow_an_absolute_origin(tmp_path, other):
    from harness.cli import _spent_by

    audit = [{"event": "run_start", "run_id": "run-ours0000001", "resumed_from": str(other.run)}]
    run = _ours(tmp_path, *audit)
    spent = _spent_by(run, audit)
    assert spent["usd"] == 0.0
    assert other.seen == []


# Boundary: lineage_audits. An absolute resumed_from is not followed; only the
# run's own audit is returned and nothing there is touched.
def test_the_lineage_audits_do_not_follow_an_absolute_origin(tmp_path, other):
    from harness.decide.execution_evidence import lineage_audits

    audit = [{"event": "run_start", "resumed_from": str(other.run)}]
    run = _ours(tmp_path, *audit)
    assert lineage_audits(run, audit) == audit
    assert other.seen == []


# Boundary: DelegationTree._carried_record. A helper whose origin names another
# installation's run is returned as recorded without reading that run.
def test_a_carried_helper_is_not_read_from_another_installations_run(tmp_path, other):
    from harness.delegation import DelegationTree

    run = _ours(tmp_path)
    rec = {"id": "d1", "status": "dormant", "origin": {"run": str(other.run)}}
    assert DelegationTree._carried_record(run, rec) == rec
    assert other.seen == []


# Boundary: checkpoints.latest. A checkpoint path outside the run is not read
# and no checkpoint is returned.
def test_a_checkpoint_named_outside_the_run_is_not_read(tmp_path, other):
    from harness.record import checkpoints

    run = _ours(tmp_path, {"event": "budget_checkpoint", "path": str(other.checkpoint),
                           "sha256": "x"})
    assert checkpoints.latest(run) is None
    assert other.seen == []


# Boundary: resume_needs.config_path_of. A configuration in another
# installation is not taken.
def test_a_configuration_in_another_installation_is_not_taken(tmp_path, other):
    from harness.record import resume_needs

    run = _ours(tmp_path, {"event": "run_start", "config": str(other.config)})
    assert resume_needs.config_path_of(run) != other.config


# Boundary: a saved conversation naming another installation's repository and
# tickets. Loading drops the repository (the server would run git there), and
# its ticket versions are not put into the record scope bound into a sandbox.
def test_a_conversation_naming_another_installations_repository_and_tickets(tmp_path, other):
    from harness.decide import spec_session
    from harness.runtime import record_scope

    tickets = tmp_path / "ours" / "tickets"
    sid = spec_session.new_session_id()
    spec_session.save(spec_session.Session(
        session_id=sid, repo_path=str(other.repo),
        ticket_versions=[{"path": str(other.ticket), "sha256": "x", "version": 1}]), tickets)
    assert spec_session.load(tickets, sid).repo_path == ""
    scope = record_scope.build("spec", tickets_root=tickets, runs_root=tmp_path / "ours" / "runs",
                               session_id=sid)
    assert str(other.ticket) not in scope.tickets and os_real(other.ticket) not in scope.tickets
    assert other.seen == []


# Returns the resolved path as a string.
def os_real(p: Path) -> str:
    return str(Path(p).resolve())


# Boundary: publish.check_locations. A candidate whose origin repository is in
# another installation is refused with PublishRefused.
def test_publishing_refuses_a_repository_in_another_installation(tmp_path, other):
    from harness.github import publish

    copies = tmp_path / "ours" / "copies"
    c = SimpleNamespace(base_sha="a" * 40, branch="harness/run-ours0000001-r1/0123456789",
                        copy_path=copies / "notes", origin_path=other.repo)
    where = SimpleNamespace(copy_roots=(copies,), agent_writable=())
    with pytest.raises(publish.PublishRefused, match="another Haskap installation"):
        publish.check_locations(c, where)
    assert other.seen == []


# Boundary: Engine._tree_bound. A taken-up tree in another installation is not
# read to compare it with the commit (an AttributeError from the stand-in
# engine is tolerated).
def test_a_taken_up_tree_in_another_installation_is_not_checked_there(tmp_path, other):
    import subprocess

    from harness.loop.engine import Engine

    repo = tmp_path / "ours" / "repo"
    repo.mkdir(parents=True)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org"]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "a.txt").write_text("a\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "c"], check=True)
    commit = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True,
                            text=True).stdout.strip()
    (other.repo / "a.txt").write_text("a\n")
    other.seen.clear()
    out = SimpleNamespace(commit=commit, worktree=str(other.repo), candidate_id="candidate-a-b1")
    me = SimpleNamespace(repo=repo)
    try:
        Engine._tree_bound(me, out, False)
    except AttributeError:
        pass                    # the defect is recorded through the engine's own records
    assert other.seen == []
