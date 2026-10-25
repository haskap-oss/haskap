# tests/execution/test_run_history.py
# Purpose: Checks run history: the spec session a ticket came from is linked and copied into the
#   run, scanned and archived with it, and read back with cost from spans; and the target
#   repository and test command checks made before a run.
# Used by: pytest (scripts/run_tests.py collects it).
# The link between a run and the spec conversation that produced its ticket is made at run
# start and the transcript is copied into the run directory, so history shows the conversation
# as it stood when work began; the session can later be resumed and its ticket edited or deleted.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.decide import archive, spec_session
from harness.ui import reader
from tests.support import audit_fixture

# The repository checkout, and an Anthropic-shaped key for the secret scan.
ROOT = Path(__file__).resolve().parents[2]
SECRET = "sk-ant-" + "q" * 60


# Saves a ready spec session spec-abc123def456 with turns that claims ticket_path.
# Returns: the Session.
def _session(tickets_root: Path, ticket_path: Path, *, turns=(("human", "fix it"),
                                                              ("spec", "on it"))):
    s = spec_session.Session(session_id="spec-abc123def456",
                             objective="fix the thing")
    for who, text in turns:
        spec_session.append(s, who, text)
    s.ticket_path = str(ticket_path)
    s.status = "ready"
    spec_session.save(s, tickets_root)
    return s


# Creates runs/run-hist with a finished ready_for_pr audit and two spans costing 1.25 and
#   0.75 USD.
# Returns: the run directory.
def _run_dir(tmp_path: Path) -> Path:
    d = tmp_path / "runs" / "run-hist"
    d.mkdir(parents=True)
    audit_fixture.finished(d, "ready_for_pr")
    (d / "spans.jsonl").write_text(
        json.dumps({"stage": "build", "cost_usd": 1.25, "grant_id": "grant-a"}) + "\n"
        + json.dumps({"stage": "review", "cost_usd": 0.75, "grant_id": "grant-b"}) + "\n")
    return d


# Writes an in-run spec transcript with turns, in the shape spec_session.save writes.
def _transcript(run_dir: Path, *turns: tuple[str, str], session_id="spec-x") -> None:
    s = spec_session.Session(session_id=session_id, objective="o", status="ready")
    for who, text in turns:
        spec_session.append(s, who, text)
    head = {"v": spec_session.FORMAT_VERSION,
            **{k: v for k, v in s.to_json().items() if k != "turns"}}
    (run_dir / spec_session.IN_RUN_NAME).write_text(
        "\n".join(json.dumps(x) for x in [head, *(t.to_json() for t in s.turns)])
        + "\n")


# find_for_ticket finds the session that claims a ticket.
def test_a_ticket_is_traced_back_to_the_session_that_wrote_it(tmp_path):
    tickets = tmp_path / "tickets"
    tickets.mkdir()
    ticket = tickets / "0001-T-1.md"
    ticket.write_text("# T-1: x")
    _session(tickets, ticket)

    found = spec_session.find_for_ticket(tickets, ticket)
    assert found is not None
    assert found.stem == "spec-abc123def456"


# A relative ticket path (as in `--ticket tickets/x.md`) finds a session that stored the
#   absolute path.
def test_a_relative_and_an_absolute_ticket_path_find_the_same_session(tmp_path,
                                                                     monkeypatch):
    tickets = tmp_path / "tickets"
    tickets.mkdir()
    ticket = tickets / "0001-T-1.md"
    ticket.write_text("# T-1: x")
    _session(tickets, ticket)

    monkeypatch.chdir(tmp_path)
    assert spec_session.find_for_ticket(Path("tickets"),
                                        "tickets/0001-T-1.md") is not None


# copy_into_run with no ticket returns None without an error.
def test_a_run_from_an_objective_has_no_session_and_that_is_not_an_error(tmp_path):
    assert spec_session.copy_into_run(
        tickets_root=tmp_path, ticket_path=None, run_dir=tmp_path / "r") is None


# A ticket that no session claims copies nothing.
def test_a_hand_written_ticket_no_session_claims_copies_nothing(tmp_path):
    tickets = tmp_path / "tickets"
    (tickets / "sessions").mkdir(parents=True)
    other = tickets / "written-by-hand.md"
    other.write_text("# T-9: x")
    assert spec_session.copy_into_run(
        tickets_root=tickets, ticket_path=other, run_dir=tmp_path / "r") is None


# The transcript is copied into the run, not referenced, so it survives the session's deletion;
#   a reader during the copy finds no transcript, never an empty one.
def test_the_transcript_is_copied_into_the_run_not_referenced(tmp_path, monkeypatch):
    import shutil

    tickets = tmp_path / "tickets"
    tickets.mkdir()
    ticket = tickets / "0001-T-1.md"
    ticket.write_text("# T-1: x")
    _session(tickets, ticket)
    run_dir = tmp_path / "runs" / "run-x"
    real, seen = shutil.copyfile, []

    # Stand-in for shutil.copyfile: creates dst empty, reads the run's transcript as the run page
    #   would, then copies.
    def copying(src, dst, **kw):
        Path(dst).write_text("")            # created, nothing written yet
        seen.append(reader._read_spec(run_dir))
        return real(src, dst, **kw)
    monkeypatch.setattr(shutil, "copyfile", copying)

    out = spec_session.copy_into_run(tickets_root=tickets, ticket_path=ticket,
                                     run_dir=run_dir)
    assert seen == [None]
    assert out == run_dir / spec_session.IN_RUN_NAME
    assert [p.name for p in run_dir.iterdir()] == [spec_session.IN_RUN_NAME]
    assert out.exists()

    # The original is untouched, and the copy survives its deletion.
    spec_session.path_for(tickets, "spec-abc123def456").unlink()
    convo = reader._read_spec(run_dir)
    assert convo is not None
    assert [t.who for t in convo.turns] == ["human", "spec"]


# A secret in the copied transcript makes archive_run refuse and write nothing: it scans every
#   file in the run directory, so the transcript needs no write path of its own.
def test_the_copied_transcript_is_scanned_and_archived_like_any_artifact(tmp_path):
    run_dir = _run_dir(tmp_path)
    (run_dir / spec_session.IN_RUN_NAME).write_text(
        json.dumps({"session_id": "spec-x", "objective": f"key is {SECRET}"}) + "\n")

    with pytest.raises(archive.SecretInArtifactError, match="ANTHROPIC_API_KEY"):
        archive.archive_run(runs_root=tmp_path / "runs", run_id="run-hist",
                            destination_root=tmp_path / "durable",
                            secrets={"ANTHROPIC_API_KEY": SECRET})
    assert not (tmp_path / "durable" / "run-hist").exists(), (
        "a refused archive still wrote something")


# An archived run includes its transcript, readable from the archive.
def test_an_archived_run_carries_its_transcript(tmp_path):
    run_dir = _run_dir(tmp_path)
    _transcript(run_dir, ("human", "fix it"))

    result = archive.archive_run(runs_root=tmp_path / "runs", run_id="run-hist",
                                 destination_root=tmp_path / "durable",
                                 secrets={"ANTHROPIC_API_KEY": SECRET})
    assert spec_session.IN_RUN_NAME in result.files
    convo = reader._read_spec(result.path)
    assert convo.turns[0].text == "fix it"


# archive_run notes a missing transcript.
def test_an_absent_transcript_is_reported_not_assumed_benign(tmp_path):
    _run_dir(tmp_path)
    result = archive.archive_run(runs_root=tmp_path / "runs", run_id="run-hist",
                                 destination_root=tmp_path / "durable",
                                 secrets={"ANTHROPIC_API_KEY": SECRET})
    assert any(spec_session.IN_RUN_NAME in n for n in result.notes), result.notes


# An unreadable transcript makes build_view raise UnreadableRun rather than show nothing.
def test_a_transcript_that_cannot_be_read_raises_rather_than_showing_nothing(
        tmp_path):
    run_dir = _run_dir(tmp_path)
    (run_dir / spec_session.IN_RUN_NAME).write_text("not json at all\n")
    with pytest.raises(reader.UnreadableRun):
        reader.build_view(run_dir)


# A run with no run_end reports the cost of its spans: run_end carries the ledger summary, and
#   reading cost only from it would report a killed run as free.
def test_history_reports_cost_from_spans_not_from_the_end_event(tmp_path):
    run_dir = _run_dir(tmp_path)
    (run_dir / "audit.jsonl").unlink()
    audit_fixture.write(run_dir, audit_fixture.run_start(),
                        audit_fixture.outcome("escalated_gate"))

    view = reader.build_view(run_dir)
    assert view.cost_usd == pytest.approx(2.0)
    assert not view.spend, "the fixture has no run_end; spend should be empty"


# The detail view carries the spec conversation, the ticket, the approaches in order and the
#   tool calls with their hook decisions and reasons.
def test_the_detail_view_carries_the_run_in_logical_order(tmp_path):
    from harness.record import events
    from harness.runtime.pathguard import hook_line

    run_dir = _run_dir(tmp_path)
    (run_dir / "audit.jsonl").unlink()
    audit_fixture.write(
        run_dir, audit_fixture.run_start(),
        events.Plan(tickets=[{"id": "T-1", "problem": "p"}], ticket_path=""),
        events.Approaches(ticket_id="T-1", approaches=[
            {"id": "A1", "summary": "one"}, {"id": "A2", "summary": "two"}],
            offered=["A1", "A2"]),
        audit_fixture.outcome("ready_for_pr"))
    (run_dir / "hooks.jsonl").write_text(
        json.dumps(hook_line({"tool_name": "terminal"}, "allow", "",
                             run_id="run-hist")) + "\n"
        + json.dumps(hook_line({"tool_name": "file_editor"}, "deny",
                               "outside the worktree", run_id="run-hist")) + "\n")
    _transcript(run_dir, ("human", "fix it"))

    v = reader.build_view(run_dir)
    assert v.spec.session_id == "spec-x"
    assert v.ticket["id"] == "T-1"
    assert [a["id"] for a in v.approaches] == ["A1", "A2"]
    assert [t.tool_name for t in v.tool_calls] == ["terminal", "file_editor"]
    assert v.tool_calls[1].decision == "deny"
    assert v.tool_calls[1].reason == "outside the worktree"


# --------------------------------------------------------------------------
# Pointing a run at another repository
# --------------------------------------------------------------------------

# A repo_path override goes into load_config before validation (model_copy would not re-run
#   the validators), so "/", which contains the snapshot root, is refused.
def test_a_repo_override_is_validated_not_just_applied(tmp_path):
    from harness.config import load_config

    inside = tmp_path / "repo"
    inside.mkdir()
    cfg = load_config(ROOT / "config/pipeline.yaml", repo_path=inside)
    assert Path(cfg.repo_path) == inside.resolve()

    # "/" contains the snapshot root, so containment must refuse it.
    with pytest.raises(ValueError, match="snapshot_root"):
        load_config(ROOT / "config/pipeline.yaml", repo_path="/")


# repo_target.check reports every problem of a target at once, each with a fix.
def test_every_problem_with_a_target_is_reported_not_just_the_first(tmp_path):
    from harness.decide import repo_target

    target = tmp_path / "notarepo"
    target.mkdir()
    problems = repo_target.check(
        repo_path=target, snapshot_root=target / "snaps",
        archive_root=tmp_path / "arch", test_command="definitely-not-a-runner",
    )
    checks = {p.check for p in problems}
    assert "repo_is_git" in checks
    assert "snapshot_root_outside_repo" in checks
    assert "test_command_runs" in checks
    assert all(p.fix for p in problems), "a problem was reported with no fix"


# A test command that does not split into shell words is a test_command_set problem with a fix,
#   not an exception.
def test_a_test_command_that_is_not_shell_words_is_a_problem_not_an_error(tmp_path):
    from harness.decide import repo_target

    problems = repo_target.check(repo_path=tmp_path, snapshot_root=tmp_path.parent / "s",
                                 archive_root=tmp_path.parent / "a",
                                 test_command="pytest -k 'unclosed", probe_runner=False)
    [p] = [p for p in problems if p.check == "test_command_set"]
    assert "unclosed" in p.detail and p.fix


# A repository with no commits is accepted: the run's working copy supplies an empty base
#   commit to diff and revert against (repo_copy).
def test_a_repo_with_no_commits_is_accepted(tmp_path):
    import subprocess

    from harness.decide import repo_target

    target = tmp_path / "fresh"
    target.mkdir()
    subprocess.run(["git", "init", "-q", str(target)], check=True)
    problems = repo_target.check(
        repo_path=target, snapshot_root=tmp_path / "s",
        archive_root=tmp_path / "a", test_command="python")
    assert "repo_has_a_commit" not in {p.check for p in problems}


# A subdirectory of a repository is refused, with the repository root named in the fix.
def test_a_subdirectory_of_a_repo_is_refused_with_the_root_named(tmp_path):
    import subprocess

    from harness.decide import repo_target

    target = tmp_path / "repo"
    (target / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(target)], check=True)
    problems = repo_target.check(
        repo_path=target / "sub", snapshot_root=tmp_path / "s",
        archive_root=tmp_path / "a", test_command="python")
    named = [p for p in problems if p.check == "repo_is_the_root"]
    assert named and str(target.resolve()) in named[0].fix


# cmd_preflight returns 1 for a target with problems, not only prints them.
def test_preflight_fails_when_the_target_is_unusable(tmp_path):
    import argparse

    from harness import cli

    args = argparse.Namespace(config=str(ROOT / "config/pipeline.yaml"),
                              repo=str(tmp_path))
    assert cli.cmd_preflight(args) == 1


# The run repeats the target check, since nothing makes preflight a precondition: an unusable
#   target, or this harness without allow_self, is refused.
def test_a_run_refuses_an_unusable_target_before_any_model_call(tmp_path):
    from harness.cli import _refuse_unusable_target
    from harness.config import load_config

    empty = tmp_path / "norepo"
    empty.mkdir()
    config = load_config(ROOT / "config/pipeline.yaml", repo_path=empty)
    assert _refuse_unusable_target(config) == 1

    # The shipped config points at this harness, which is refused unless the
    # operator says so.
    itself = load_config(ROOT / "config/pipeline.yaml")
    assert _refuse_unusable_target(itself) == 1
    assert _refuse_unusable_target(itself, allow_self=True) is None


# Targeting this harness (what the shipped config's repo_path "." gives when run from this
#   checkout without --repo) is a target_is_the_harness problem unless allow_self is set.
def test_forgetting_the_repo_flag_does_not_run_against_the_harness(tmp_path):
    from harness.decide import repo_target

    problems = repo_target.check(
        repo_path=repo_target.harness_root(),
        snapshot_root=tmp_path / "s", archive_root=tmp_path / "a",
        test_command="python")
    checks = {p.check for p in problems}
    assert "target_is_the_harness" in checks

    allowed = repo_target.check(
        repo_path=repo_target.harness_root(),
        snapshot_root=tmp_path / "s", archive_root=tmp_path / "a",
        test_command="python", allow_self=True)
    assert "target_is_the_harness" not in {p.check for p in allowed}


# Another git repository is not reported as the harness.
def test_another_repository_is_never_mistaken_for_the_harness(tmp_path):
    import subprocess

    from harness.decide import repo_target

    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    problems = repo_target.check(
        repo_path=other, snapshot_root=tmp_path / "s",
        archive_root=tmp_path / "a", test_command="python")
    assert "target_is_the_harness" not in {p.check for p in problems}


# load_config's test_command argument overrides the config's test command.
def test_the_test_command_can_be_named_without_editing_the_config():
    from harness.config import load_config

    cfg = load_config(ROOT / "config/pipeline.yaml", test_command="npm test")
    assert cfg.test_command == "npm test"


# The test command probed in the target is the overriding one.
def test_an_overridden_test_command_is_the_one_checked_in_the_target(tmp_path):
    import subprocess

    from harness.decide import repo_target

    target = tmp_path / "js"
    target.mkdir()
    subprocess.run(["git", "init", "-q", str(target)], check=True)
    problems = repo_target.check(
        repo_path=target, snapshot_root=tmp_path / "s",
        archive_root=tmp_path / "a", test_command="definitely-not-installed x")
    runner = [p for p in problems if p.check == "test_command_runs"]
    assert runner and "definitely-not-installed" in runner[0].detail


# _config_for passes --repo and --test-command through to the loaded config; a flag dropped
#   before the loader would report success for a setting that never took effect.
def test_the_cli_threads_both_overrides_into_the_config(tmp_path):
    import argparse
    import subprocess

    from harness.cli import _config_for

    target = tmp_path / "elsewhere"
    target.mkdir()
    subprocess.run(["git", "init", "-q", str(target)], check=True)

    args = argparse.Namespace(
        config=str(ROOT / "config/pipeline.yaml"),
        repo=str(target), test_command="npm test")
    cfg = _config_for(args)
    assert Path(cfg.repo_path) == target.resolve()
    assert cfg.test_command == "npm test"


# --tickets-root is a global option, given before the command, that run, spec, ui and resume
#   all receive (run --ticket passes args.tickets_root to spec_session.copy_into_run).
@pytest.mark.parametrize("argv", [["run"], ["spec", "x"], ["ui"], ["resume", "r"]])
def test_every_command_that_reads_tickets_can_find_them(argv):
    from harness.cli import build_parser

    parsed = build_parser().parse_args(["--tickets-root", "/elsewhere", *argv])
    assert parsed.tickets_root == "/elsewhere"

# cmd_spec, read from harness/cli.py's syntax tree, passes repo_path when it creates a Session.
def test_a_spec_session_records_the_repository_it_was_about():
    import ast

    src = (ROOT / "harness/cli.py").read_text()
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "cmd_spec")
    made = next(
        n for n in ast.walk(fn)
        if isinstance(n, ast.Call)
        and getattr(n.func, "attr", "") == "Session")
    assert "repo_path" in {k.arg for k in made.keywords}, (
        "cmd_spec creates a Session without recording its repository")


# harness.config.harness_root equals pathguard's own root, and repo_target uses the same
#   function. pathguard computes the root to put it on sys.path, which makes `harness` importable,
#   so it cannot import the shared one; this test ties the two (as tests/storage/test_archive.py
#   does for ARCHIVE_MARKER).
def test_one_definition_of_the_harness_root():
    from harness.config import harness_root
    from harness.decide.repo_target import harness_root as via_repo_target
    from harness.runtime import pathguard

    assert harness_root() == pathguard._REPO_ROOT
    assert via_repo_target is harness_root, (
        "repo_target derives the root again instead of using the one definition")


# test_command has no default in harness/config.py (read from its syntax tree) and is declared
#   in config/pipeline.yaml, so the two files cannot disagree.
def test_the_test_command_is_declared_in_one_place():
    import ast

    src = (ROOT / "harness/config.py").read_text()
    field = next(
        n for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.AnnAssign)
        and getattr(n.target, "id", "") == "test_command")
    assert field.value is None, (
        "test_command has a default in config.py as well as a value in "
        "config/pipeline.yaml")

    import yaml
    raw = yaml.safe_load((ROOT / "config/pipeline.yaml").read_text())
    assert "test_command" in raw, "nothing declares test_command"


# The id that links a ticket to its conversation is the session's own (spec-<id>, what
#   `harness spec --session-id` takes), not the in-run copy's fixed name spec_session.jsonl.
def test_the_linked_session_id_is_the_session_not_the_copy(tmp_path):
    from harness.decide import spec_session

    tickets = tmp_path / "tickets"
    tickets.mkdir()
    ticket = tickets / "0001-T-1.md"
    ticket.write_text("# T-1: x")
    session = _session(tickets, ticket)

    assert spec_session.session_id_for_ticket(tickets, ticket) == session.session_id
    assert session.session_id.startswith("spec-")
    # And the copy it is recorded alongside still lands under its fixed name.
    out = spec_session.copy_into_run(tickets_root=tickets, ticket_path=ticket,
                                     run_dir=tmp_path / "run")
    assert out is not None and out.name == "spec_session.jsonl"
    assert out.stem != spec_session.session_id_for_ticket(tickets, ticket)


# No ticket, or a ticket no session claims (an ordinary hand-written one), gives an empty id.
def test_no_session_means_no_id_rather_than_a_guess(tmp_path):
    from harness.decide import spec_session

    tickets = tmp_path / "tickets"
    (tickets / "sessions").mkdir(parents=True)
    assert spec_session.session_id_for_ticket(tickets, None) == ""
    assert spec_session.session_id_for_ticket(tickets, tickets / "nope.md") == ""




# The probe looks past leading VAR=value assignments to the runner, since the suite runs as
#   `/bin/sh -c <test_command>` (a src-layout project needs `PYTHONPATH=src python -m pytest`);
#   an unknown runner after them is still a problem.
def test_a_test_command_with_leading_shell_assignments_is_probed_by_its_runner(tmp_path):
    import subprocess

    from harness.decide import repo_target

    target = tmp_path / "repo"
    target.mkdir()
    subprocess.run(["git", "init", "-q", str(target)], check=True)
    (target / "f").write_text("x")
    subprocess.run(["git", "-C", str(target), "add", "f"], check=True)
    subprocess.run(["git", "-C", str(target), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-qm", "c"], check=True)
    ok = repo_target.check(repo_path=target, snapshot_root=tmp_path / "s",
                           archive_root=tmp_path / "a",
                           test_command="PYTHONPATH=src LC_ALL=C python -m pytest -q tests")
    assert "test_command_runs" not in {p.check for p in ok}, [p.detail for p in ok]
    bad = repo_target.check(repo_path=target, snapshot_root=tmp_path / "s",
                            archive_root=tmp_path / "a",
                            test_command="PYTHONPATH=src definitely-not-a-runner")
    assert "test_command_runs" in {p.check for p in bad}
