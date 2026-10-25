# tests/execution/test_run_frame.py
# Purpose: Checks what cmd_run's frame hands to the work and records around it: one deadline and
#   ledger per run, worktree removal, budget, deadline and overflow stops, the saved and verified
#   workflow definition, and refusals before paid work, also on resume.
# Used by: pytest (scripts/run_tests.py collects it); the frame fixture is reused by
#   tests/planning/test_planning_requests.py, tests/planning/test_requirement_changes.py,
#   tests/access/test_record_permissions.py and tests/review_gate/test_paused_spans.py (the first
#   and last also use _ticket).
# cmd_run is driven for real with the target checks, the copy, the planner, compare, the stage
# builder and run_ticket replaced by recorders, so what is checked is the frame's behaviour, not
# its source text. The full path, unstubbed, is tests/journeys/test_end_to_end.py.

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.models import Approach, Ticket
from harness.pipeline import TicketOutcome, conclude
from harness.record.budget import BudgetExceeded
from harness.record.events import ROLE_INSTRUCTIONS, SCHEMA
from harness.record.run_build import FEATURES

# What this build's run_start always records (harness.cli): its schema, in-run behaviours and
# role instructions.
START = {"schema_version": SCHEMA, "features": list(FEATURES), "role_instructions": ROLE_INSTRUCTIONS}

# The repository checkout, for its config/pipeline.yaml.
ROOT = Path(__file__).resolve().parents[2]


# Returns a minimal ticket T-<i> expecting a.py.
def _ticket(i: int) -> Ticket:
    return Ticket(id=f"T-{i}", problem="p", expected_files=("a.py",), definition_of_done="d")


# Provides cmd_run with its surroundings stood in: config loads, the copy, plan (seen["tickets"]
#   tickets), compare, make_stages, run_ticket (concludes no_change_needed, or raises
#   seen["raise"]), result display and worktree removal all record into seen. Returns a
#   namespace of cli, args for run-f, seen, config and audit() (run-f's audit records).
@pytest.fixture
def frame(tmp_path, monkeypatch):
    from harness import cli
    from harness.agents import sdk_stages
    from harness.config import load_config
    from harness.runtime import repo_copy

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive"})
    seen: dict = {"load_config": [], "plan": [], "compare": [], "stages": [],
                  "run_ticket": [], "removed": [], "raise": None, "tickets": 2, "order": []}
    copy = SimpleNamespace(path=tmp_path / "copy", worktree_root=tmp_path / "copy" / "wt",
                           reused=False, base_sha="0" * 40)

    # Records the load's keyword arguments and returns the one config.
    def load(*a, **kw):
        seen["load_config"].append(kw)
        return config

    # Records the call and returns seen["tickets"] tickets.
    async def plan(**kw):
        seen["plan"].append(kw)
        return [_ticket(i) for i in range(1, seen["tickets"] + 1)]

    # Records the call and returns one approach.
    async def compare(**kw):
        seen["compare"].append(kw)
        return [Approach(id="A1", summary="s", tradeoffs="t")]

    # Records the call; raises seen["raise"] when set, else concludes the ticket as
    #   no_change_needed.
    async def run_ticket(**kw):
        seen["run_ticket"].append(kw)
        if seen["raise"] is not None:
            raise seen["raise"]
        return conclude(kw["audit"], TicketOutcome(ticket_id=kw["ticket"].id,
                                                   status="no_change_needed", rounds_used=1))

    monkeypatch.setattr(cli, "_config_for", lambda _a: config)
    monkeypatch.setattr(cli, "load_config", load)
    monkeypatch.setattr(cli, "env_is_ready", lambda *_a: [])
    monkeypatch.setattr(cli, "_unusable_target", lambda *a, **k: None)
    monkeypatch.setattr(cli, "run_ticket", run_ticket)
    monkeypatch.setattr(cli, "_show_result", lambda *a: seen["order"].append("show"))
    monkeypatch.setattr(cli.git_ops, "remove_run_worktrees",
                        lambda **kw: seen["removed"].append(kw["run_id"])
                        or seen["order"].append("remove") or [])
    monkeypatch.setattr(repo_copy, "prepare", lambda **_k: copy)
    monkeypatch.setattr(repo_copy, "release", lambda p: None)
    monkeypatch.setattr(sdk_stages, "plan", plan)
    monkeypatch.setattr(sdk_stages, "compare", compare)
    monkeypatch.setattr(sdk_stages, "make_stages",
                        lambda **kw: seen["stages"].append(kw) or object())
    args = cli.argparse.Namespace(
        run_id="run-f", fresh_copy=False, config=str(ROOT / "config/pipeline.yaml"), tickets_root=str(tmp_path / "t"),
        ticket=None, objective="do it", self_target=False, human_approved=False,
        max_tickets=5, test_command="make check")
    return SimpleNamespace(cli=cli, args=args, seen=seen, config=config,
                           audit=lambda: [json.loads(x) for x in (
                               tmp_path / "runs" / "run-f" / "audit.jsonl").read_text().splitlines()])


# Every ticket of a run gets the same deadline and ledger, since a ceiling per ticket would
#   multiply by --max-tickets.
def test_one_deadline_and_one_ledger_bound_every_ticket_of_a_run(frame):
    frame.cli.cmd_run(frame.args)
    calls = frame.seen["run_ticket"]
    assert len(calls) == 2
    assert calls[0]["deadline"] is calls[1]["deadline"] is not None
    assert calls[0]["ledger"] is calls[1]["ledger"] is not None
    assert calls[0]["deadline"].seconds == frame.config.run_timeout_seconds


# plan, compare and make_stages are all given the run id to persist under.
def test_plan_compare_and_the_stages_are_given_the_run_to_persist_under(frame):
    frame.cli.cmd_run(frame.args)
    assert frame.seen["plan"][0]["run_id"] == "run-f"
    assert all(c["run_id"] == "run-f" for c in frame.seen["compare"])
    assert all(s["run_id"] == "run-f" for s in frame.seen["stages"])


# A ticket's worktrees are removed even when run_ticket raises.
def test_each_tickets_worktrees_are_removed_when_it_ends(frame):
    frame.seen["raise"] = RuntimeError("the pipeline failed")
    frame.seen["tickets"] = 1
    with pytest.raises(RuntimeError):
        frame.cli.cmd_run(frame.args)
    assert frame.seen["removed"] == ["run-f"], "removed even when the ticket raised"


# A budget stop yields exit code 3 and one ticket_outcome: the frame records one only when the
#   pipeline has not already recorded and marked it (a ceiling tripped in compare, say).
@pytest.mark.parametrize("recorded", [False, True])
def test_a_budget_stop_is_recorded_once(frame, recorded):
    stop = BudgetExceeded("stage 'build'", 2.0, 1.0, "USD", stage="build")
    stop.recorded = recorded
    frame.seen["raise"], frame.seen["tickets"] = stop, 1
    assert frame.cli.cmd_run(frame.args) == 3
    outcomes = [e for e in frame.audit() if e["event"] == "ticket_outcome"]
    assert len(outcomes) == (0 if recorded else 1)


# The config reload onto the working copy keeps the chosen test command.
def test_the_copy_reload_keeps_the_chosen_test_command(frame):
    frame.cli.cmd_run(frame.args)
    reloaded = [kw for kw in frame.seen["load_config"] if "repo_path" in kw]
    assert reloaded and reloaded[0]["test_command"] == "make check"


# A ticket from a spec session records spec_session's session id, not the copied file's name,
#   in spec_session_linked.
def test_a_ticket_from_a_spec_session_records_the_session_id(frame, tmp_path, monkeypatch):
    from harness.decide import spec_session, ticket_doc

    ticket = tmp_path / "t" / "0001-T-1.md"
    ticket.parent.mkdir()
    ticket.write_text("x")
    monkeypatch.setattr(ticket_doc, "parse", lambda _t: (_ticket(1), ""))
    monkeypatch.setattr(spec_session, "copy_into_run",
                        lambda **kw: Path(kw["run_dir"]) / "spec_session.jsonl")
    monkeypatch.setattr(spec_session, "session_id_for_ticket", lambda *_a: "sess-42")
    frame.args.ticket = str(ticket)
    frame.cli.cmd_run(frame.args)
    [linked] = [e for e in frame.audit() if e["event"] == "spec_session_linked"]
    assert linked["session_id"] == "sess-42" and linked["file"] == "spec_session.jsonl"


# The result is shown only after the worktrees are removed: git refuses to check out a branch
#   that is still checked out in a builder's worktree.
def test_the_result_is_presented_only_after_the_worktrees_are_gone(frame):
    frame.seen["tickets"] = 1
    frame.cli.cmd_run(frame.args)
    assert frame.seen["order"] == ["remove", "show"]


# _show_result moves the copy's HEAD onto the work only for an accepted outcome, so HEAD at the
#   base means nothing was accepted; the output points to `harness diff`, not raw git.
@pytest.mark.parametrize("status,adopted", [("ready_for_pr", True), ("no_change_needed", True),
                                            ("awaiting_approval", False),
                                            ("escalated_round_cap", False)])
def test_the_copy_is_moved_onto_the_work_only_when_it_was_accepted(monkeypatch, capsys,
                                                                  status, adopted):
    from harness import cli
    from harness.runtime import repo_copy

    moved = []
    monkeypatch.setattr(repo_copy, "present_result",
                        lambda path, branch: moved.append(branch) or (True, branch))
    copy = SimpleNamespace(path=Path("/c"), base_sha="0" * 40)
    cli._show_result(copy, SimpleNamespace(status=status, selected_branches=("b",)), "run-x")
    assert bool(moved) is adopted
    out = capsys.readouterr().out
    assert "git -C" not in out and "harness diff run-x" in out


# Once the run's ceiling is spent, the next ticket makes no call (the ledger checks only after a
#   call returns, so the frame checks before a ticket's first one); both pause at the threshold
#   with a budget checkpoint.
def test_a_ticket_started_after_the_run_ceiling_is_spent_pays_for_nothing(frame, monkeypatch):
    # Stand-in run_ticket that charges the whole run ceiling and raises BudgetExceeded.
    async def spend_it(**kw):
        frame.seen["run_ticket"].append(kw)
        kw["ledger"].charge(stage="build", role="builder", builder_id="b",
                            cost_usd=kw["ledger"].run_usd_ceiling, tokens=1)
        raise BudgetExceeded("run", 1.0, 1.0, "USD", stage="build")

    monkeypatch.setattr(frame.cli, "run_ticket", spend_it)
    assert frame.cli.cmd_run(frame.args) == 3
    assert len(frame.seen["compare"]) == 1, "the second ticket made no call"
    outcomes = [e for e in frame.audit() if e["event"] == "ticket_outcome"]
    assert [o["ticket_id"] for o in outcomes] == ["T-1", "T-2"]
    # The default definition pauses at the threshold instead of ending
    # (harness.record.checkpoints), each with a checkpoint on record.
    assert all(o["status"] == "paused_budget" for o in outcomes)
    assert len([e for e in frame.audit() if e["event"] == "budget_checkpoint"]) == 2


# With the deadline expired, no ticket is compared or run and each is recorded as
#   escalated_deadline (exit code 2).
def test_a_ticket_started_after_the_deadline_is_recorded_not_run(frame, monkeypatch):
    from harness.record import deadline as deadline_mod

    monkeypatch.setattr(deadline_mod.Deadline, "expired", lambda self: True)
    assert frame.cli.cmd_run(frame.args) == 2
    assert frame.seen["compare"] == [] and frame.seen["run_ticket"] == []
    outcomes = [e for e in frame.audit() if e["event"] == "ticket_outcome"]
    assert [o["status"] for o in outcomes] == ["escalated_deadline"] * 2


# Replaces the planner with one whose single model call leaves a span with a grant and no
#   tokens, and whose grant the egress proxy logs with status and tokens.
def _plan_that_leaves(frame, monkeypatch, *, status: int, tokens: int):
    from harness.agents import sdk_stages
    from harness.models import Role
    from harness.runtime import proxy as proxy_mod

    # Records the call, opens and closes a failed planner span with grant-p, logs a proxy call for
    #   grant-p, and returns one ticket.
    async def plan(**kw):
        frame.seen["plan"].append(kw)
        with kw["tracer"].span(stage="plan", role=Role.PLANNER, model="m",
                               grant_id="grant-p", outcome="error"):
            pass
        proxy_mod._PROXY.get().state.calls.append(proxy_mod.CallRecord(
            grant_id="grant-p", role="planner", builder_id=None, provider="anthropic",
            route="/v1/messages", status=status, tokens=tokens))
        return [_ticket(1)]

    monkeypatch.setattr(sdk_stages, "plan", plan)


# Postrun is given the proxy log's whole rows, token count included, so the unmetered-spend
#   check fails the run (exit code 4) for tokens no span charged.
def test_postrun_is_given_the_proxy_logs_whole_rows(frame, monkeypatch):
    _plan_that_leaves(frame, monkeypatch, status=200, tokens=50_000)
    frame.args.ticket = None
    assert frame.cli.cmd_run(frame.args) == 4
    [failed] = [e for e in frame.audit() if e["event"] == "postrun_failed"]
    assert "unmetered-spend" in {v["invariant"] for v in failed["violations"]}


# The uncharged-stage report reads the same proxy rows as the checks: a stage whose only call
#   the provider answered bought something and is not listed; one whose call failed at the proxy
#   is.
@pytest.mark.parametrize("status,listed", [(200, False), (502, True)])
def test_the_uncharged_stage_report_reads_the_same_rows(frame, monkeypatch, capsys,
                                                        status, listed):
    _plan_that_leaves(frame, monkeypatch, status=status, tokens=0)
    frame.args.ticket = None
    frame.cli.cmd_run(frame.args)
    out = capsys.readouterr().out
    from harness.decide import postrun

    uncharged = postrun.format_report([], {}, uncharged={"_": "_"}).splitlines()[0]
    assert (uncharged in out) is listed


# A run_ticket failure caused by a context-window overflow is recorded as
#   escalated_context_overflow with a context_overflow event (exit code 6).
def test_a_context_overflow_is_recorded_as_one(frame, monkeypatch):
    # Stand-in matched by class name, like litellm's (see tests/execution/test_faults.py).
    class ContextWindowExceededError(Exception):
        pass

    # Stand-in run_ticket that raises with the overflow as the cause.
    async def overflow(**kw):
        frame.seen["run_ticket"].append(kw)
        raise RuntimeError("conversation failed") from ContextWindowExceededError("too long")

    monkeypatch.setattr(frame.cli, "run_ticket", overflow)
    frame.seen["tickets"] = 1
    assert frame.cli.cmd_run(frame.args) == 6
    [outcome] = [e for e in frame.audit() if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "escalated_context_overflow"
    assert [e for e in frame.audit() if e["event"] == "context_overflow"]


# --- The workflow a run executes (harness/workflow/definition.py) ------------

# A run saves the definition it executes (the configuration's default with search permissions
#   worked out for the task) and records its digest on run_start.
def test_a_run_saves_the_definition_it_executes_and_records_its_digest(frame, tmp_path):
    from harness.research import search_policy
    from harness.workflow import definition as wf

    frame.cli.cmd_run(frame.args)
    saved = wf.load_saved(tmp_path / "runs" / "run-f")
    # The configuration's team (version 4, each agent's chain from it), with
    # who may search worked out for this task, as a fresh run keeps it.
    assert saved == search_policy.for_new_run(
        wf.default_definition(frame.config, ROOT / "config/pipeline.yaml"), objective="do it")
    start = next(e for e in frame.audit() if e["event"] == "run_start")
    assert start["workflow_sha256"] == wf.sha256(saved)


# Submitted workflow parameters (one round, $3) reach run_ticket's config and ledger.
def test_the_submitted_parameters_are_what_the_engine_is_given(frame):
    from harness.workflow import definition as wf

    config_path = Path(frame.args.config).resolve()
    d = wf.default_definition(frame.config, ROOT / "config/pipeline.yaml")
    p = {**d["parameters"], "max_rounds": 1, "run_usd": 3}
    frame.args.workflow_json = json.dumps(_resolve(p, frame.config, config_path))
    frame.cli.cmd_run(frame.args)
    given = frame.seen["run_ticket"][0]["config"]
    assert len(given.builders) == 1 and given.max_rounds == 1
    assert frame.seen["run_ticket"][0]["ledger"].run_usd_ceiling == 2.7


# An invalid submitted definition is refused before planning, recorded as run_failed naming the
#   bad field, and not saved.
def test_a_definition_that_cannot_run_is_refused_and_recorded(frame, tmp_path):
    from harness.workflow import definition as wf

    d = wf.default_definition(frame.config, ROOT / "config/pipeline.yaml")
    d["steps"][8]["kind"] = "agent"
    frame.args.workflow_json = json.dumps(d)
    assert frame.cli.cmd_run(frame.args) != 0
    assert not frame.seen["plan"] and not frame.seen["run_ticket"]
    assert wf.load_saved(tmp_path / "runs" / "run-f") is None
    failed = [e for e in frame.audit() if e["event"] == "run_failed"]
    assert failed and "steps[8].kind" in json.dumps(failed)


# Resolves a team's parameters as the setup page does (version 4, with search permissions kept
#   in them, as UIState.workflow_check does) and validates the result.
# Returns: the validated definition.
def _resolve(parameters, config, config_path):
    from harness.research import search_policy
    from harness.workflow import definition as wf
    from harness.workflow import v4

    return wf.validate(v4.resolve_parameters(search_policy.attach(parameters), config,
                                             config_path), config, config_path)


# Runs cmd_resume on an interrupted origin run-o, optionally with a recorded workflow digest and
#   a saved definition (altered: the saved file rewritten afterwards), with cmd_run stood in.
# Returns: the arguments cmd_resume handed to cmd_run, as a dict.
def _resumed(tmp_path, monkeypatch, *, recorded_sha=None, saved=None, altered=False):
    import argparse

    from harness import cli
    from harness.workflow import definition as wf

    run = tmp_path / "runs" / "run-o"
    (run / "conversations").mkdir(parents=True)
    start = {"event": "run_start", **START, "ticket_path": "", "objective": "o"}
    if recorded_sha is not None:
        start["workflow_sha256"] = recorded_sha
    records = [start, {"event": "ticket_outcome", "status": "interrupted"}]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    if saved is not None:
        wf.save(run, saved)
        if altered:
            (run / wf.FILE_NAME).write_text(json.dumps({**saved, "mode": "fast"}))
    seen: dict = {}
    monkeypatch.setattr(cli, "_config_for", lambda _a: SimpleNamespace(runs_root=tmp_path / "runs"))
    monkeypatch.setattr(cli, "_spent_by", lambda *_a: {})
    monkeypatch.setattr(cli, "cmd_run", lambda a: seen.update(vars(a)) or 0)
    cli.cmd_resume(argparse.Namespace(run_id="run-o"))
    return seen


# Writes the origin's request ledger showing it sent nothing (a run with no ledger but recorded
#   work counts as unknown, never 0).
def _empty_request_ledger(run) -> None:
    from harness.subscription import request_ledger

    (run / request_ledger.FILE).write_text(json.dumps({"op": "limit", "limit": None}) + "\n")


# Returns the default workflow definition for the trial mode of config/pipeline.yaml.
def _trial_default():
    from harness.config import load_config
    from harness.workflow import definition as wf

    return wf.default_definition(load_config(ROOT / "config/pipeline.yaml", mode="trial"),
                                ROOT / "config/pipeline.yaml")


# A resume hands cmd_run the definition its origin saved, when it matches the recorded digest.
def test_a_resume_runs_the_definition_its_origin_recorded(tmp_path, monkeypatch):
    from harness.workflow import definition as wf

    d = _trial_default()
    seen = _resumed(tmp_path, monkeypatch, recorded_sha=wf.sha256(d), saved=d)
    assert json.loads(seen["workflow_json"]) == d and not seen.get("workflow_refusal")


# A recorded digest whose saved definition is missing or altered gives a refusal, never today's
#   default definition.
@pytest.mark.parametrize("case", ["missing", "altered"])
def test_a_resume_never_substitutes_todays_defaults(tmp_path, monkeypatch, case):
    from harness.workflow import definition as wf

    d = _trial_default()
    seen = _resumed(tmp_path, monkeypatch, recorded_sha=wf.sha256(d),
                    saved=None if case == "missing" else d, altered=case == "altered")
    assert "workflow_json" not in seen
    assert seen["workflow_refusal"] and "not resuming" in seen["workflow_refusal"]


# An origin with no recorded digest and no saved definition resumes with neither a definition
#   nor a refusal.
def test_an_origin_without_a_recorded_digest_resumes_with_no_definition_and_no_refusal(tmp_path, monkeypatch):
    seen = _resumed(tmp_path, monkeypatch)
    assert "workflow_json" not in seen and "workflow_refusal" not in seen


# A refusal handed to cmd_run is recorded as run_failed before planning, and nothing is saved.
def test_a_resume_refusal_is_recorded_before_anything_is_paid_for(frame, tmp_path):
    from harness.workflow import definition as wf

    frame.args.workflow_refusal = "run 'run-o''s workflow.json is not the definition it recorded"
    assert frame.cli.cmd_run(frame.args) != 0
    assert not frame.seen["plan"] and not frame.seen["run_ticket"]
    assert wf.load_saved(tmp_path / "runs" / "run-f") is None
    [failed] = [e for e in frame.audit() if e["event"] == "run_failed"]
    assert "not the definition it recorded" in json.dumps(failed)


# A team, the default one included, whose builder has no security reviewer of another family is
#   refused before paid work, and the record names that builder.
def test_a_team_no_reviewer_family_can_cover_is_refused_and_recorded(frame, monkeypatch):
    one_family = frame.config.model_copy(update={
        "security_reviewers": tuple(m for m in frame.config.security_reviewers
                                    if "anthropic" in m.model)})
    monkeypatch.setattr(frame.cli, "_config_for", lambda _a: one_family)
    assert frame.cli.cmd_run(frame.args) != 0
    assert not frame.seen["plan"] and not frame.seen["compare"] and not frame.seen["run_ticket"]
    [failed] = [e for e in frame.audit() if e["event"] == "run_failed"]
    assert failed["outcome"] == "refused" and "security-reviewer" in failed["detail"]
    # It names the builder whose family no reviewer is outside of.
    assert "with Builder (Anthropic)" in failed["detail"], failed


# --- The reload onto the working copy (cli._run_prepared, prepare) ------------
#
# Real config files and the real loader: the frame's own `load` stub returns
# one object for every load, which could not show a difference.

# Copies the real config folder under tmp_path with its run, archive, copy and snapshot roots
#   there, and makes cmd_run load it with the real loader in trial mode for tmp_path/repo.
# Returns: the copied config folder.
def _real_config(frame, tmp_path, monkeypatch):
    import shutil

    from harness.config import load_config

    cfg = tmp_path / "cfg"
    shutil.copytree(ROOT / "config", cfg)
    text = (cfg / "pipeline.yaml").read_text()
    lines = [f'runs_root: "{tmp_path / "runs"}"' if ln.startswith("runs_root:") else ln
             for ln in text.splitlines()]
    lines += [f'archive_root: "{tmp_path / "archive"}"', f'copy_root: "{tmp_path / "copies"}"',
              f'snapshot_root: "{tmp_path / "snapshots"}"']
    (cfg / "pipeline.yaml").write_text("\n".join(lines) + "\n")
    frame.args.config = str(cfg / "pipeline.yaml")
    repo = tmp_path / "repo"
    repo.mkdir()
    real = lambda **kw: load_config(cfg / "pipeline.yaml", mode="trial", **kw)
    monkeypatch.setattr(frame.cli, "load_config", load_config)
    monkeypatch.setattr(frame.cli, "_config_for",
                        lambda a: real(repo_path=repo, test_command=a.test_command))
    frame.args.mode = "trial"
    return cfg


# A config/pipeline.yaml inside the working copy is not read: what runs, and is saved, is the
#   submitted definition as checked against the harness's own config.
def test_the_copys_own_config_file_is_never_what_runs(frame, tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.workflow import definition as wf

    cfg = _real_config(frame, tmp_path, monkeypatch)
    (tmp_path / "copy" / "config").mkdir(parents=True)
    (tmp_path / "copy" / "config" / "pipeline.yaml").write_text(
        (cfg / "pipeline.yaml").read_text().replace("max_rounds:", "max_rounds: 1 #") +
        "\nbudget:\n  run_usd: 999\n")
    trial = load_config(cfg / "pipeline.yaml", mode="trial", repo_path=tmp_path / "repo",
                        test_command=frame.args.test_command)
    d = wf.default_definition(trial, cfg / "pipeline.yaml")
    p = {**d["parameters"], "run_usd": 3}
    submitted = _resolve(p, trial, cfg / "pipeline.yaml")
    frame.args.workflow_json = json.dumps(submitted)
    frame.seen["tickets"] = 1
    frame.cli.cmd_run(frame.args)
    [call] = frame.seen["run_ticket"]
    given = call["config"]
    assert given.repo_path == (tmp_path / "copy").resolve() or given.repo_path == tmp_path / "copy"
    assert not wf.settings_drift(wf.compile_config(submitted, trial, cfg / "pipeline.yaml"), given)
    assert [b.llm.model for b in given.builders] == [p["models"]["builder-a"]]
    assert given.max_rounds == p["max_rounds"] and call["ledger"].run_usd_ceiling == 2.7
    assert call["deadline"].seconds == submitted["budget"]["deadline_seconds"]
    assert wf.load_saved(tmp_path / "runs" / "run-f") == submitted


# A config file edited between the check and the reload onto the copy makes the run refuse,
#   recorded and naming the change, before any model call; the checked definition stays the
#   saved record.
@pytest.mark.parametrize(("file", "old", "new", "named"), [
    ("pipeline.yaml", "max_iterations_per_agent: 40", "max_iterations_per_agent: 7",
     "max_iterations_per_agent"),                      # a setting no parameter names
    ("modes/trial.yaml", "    review: 2.5", "    review: 0.5", "budget"),    # a stage limit
    # The plan's default rounds: not a bound (rounds may go to
    # definition.ROUNDS_LIMIT), but a setting the digest covers.
    ("modes/trial.yaml", "max_rounds: 2", "max_rounds: 1", "settings.sha256"),
])
def test_a_config_edited_after_the_check_is_refused_and_recorded(frame, tmp_path, monkeypatch,
                                                                 file, old, new, named):
    from harness.runtime import repo_copy
    from harness.workflow import definition as wf

    cfg = _real_config(frame, tmp_path, monkeypatch)
    assert old in (cfg / file).read_text()
    copy = SimpleNamespace(path=tmp_path / "copy", worktree_root=tmp_path / "copy" / "wt",
                           reused=False, base_sha="0" * 40)

    # Stand-in for repo_copy.prepare that edits the config file, then returns the copy.
    def prepare_and_edit(**_kw):
        (cfg / file).write_text((cfg / file).read_text().replace(old, new))
        return copy

    monkeypatch.setattr(repo_copy, "prepare", prepare_and_edit)
    assert frame.cli.cmd_run(frame.args) != 0
    assert not frame.seen["plan"] and not frame.seen["compare"] and not frame.seen["run_ticket"]
    [failed] = [e for e in frame.audit() if e["event"] == "run_failed"]
    assert "configuration" in failed["detail"] and named in failed["detail"], failed["detail"]
    saved = wf.load_saved(tmp_path / "runs" / "run-f")
    assert saved is not None, "the definition checked is the record, unrewritten"
    [start] = [e for e in frame.audit() if e["event"] == "run_start"]
    assert start["workflow_sha256"] == wf.sha256(saved)


# Through cmd_resume and cmd_run, a resume of an origin that ran one builder for one round at $3
#   runs the same and saves the same definition.
def test_a_resumed_run_executes_the_verified_definition_not_the_defaults(frame, tmp_path,
                                                                        monkeypatch):
    from harness.workflow import definition as wf

    config_path = Path(frame.args.config).resolve()
    d = wf.default_definition(frame.config, ROOT / "config/pipeline.yaml")
    p = {**d["parameters"], "max_rounds": 1, "run_usd": 3}
    origin_def = _resolve(p, frame.config, config_path)
    origin = tmp_path / "runs" / "run-o"
    (origin / "conversations").mkdir(parents=True)
    records = [{"event": "run_start", **START, "ticket_path": "", "objective": "do it",
                "mode": frame.config.mode, "workflow_sha256": wf.sha256(origin_def)},
               {"event": "ticket_outcome", "status": "interrupted"}]
    (origin / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    _empty_request_ledger(origin)
    wf.save(origin, origin_def)
    monkeypatch.setattr(frame.cli, "_spent_by", lambda *_a: None)
    frame.args.run_id, frame.args.new_run_id, frame.seen["tickets"] = "run-o", "run-f", 1
    frame.cli.cmd_resume(frame.args)
    [call] = frame.seen["run_ticket"]
    assert len(call["config"].builders) == 1 and call["config"].max_rounds == 1
    assert call["ledger"].run_usd_ceiling == 2.7
    assert wf.load_saved(tmp_path / "runs" / "run-f") == origin_def


# A resume whose config files changed since the saved definition refuses before planning, on
#   the settings digest, rather than running it with other settings; unchanged, it resumes.
@pytest.mark.parametrize(("old", "new"), [
    (None, None),                                                   # unchanged: it resumes
    ("max_iterations_per_agent: 40", "max_iterations_per_agent: 50"),
    ("max_diff_lines: 800", "max_diff_lines: 810"),
])
def test_a_resume_after_the_configuration_changed_refuses_before_paid_work(
        frame, tmp_path, monkeypatch, old, new):
    from harness.config import load_config
    from harness.workflow import definition as wf

    cfg = _real_config(frame, tmp_path, monkeypatch)
    before = load_config(cfg / "pipeline.yaml", mode="trial", repo_path=tmp_path / "repo",
                         test_command=frame.args.test_command)
    saved = wf.default_definition(before, cfg / "pipeline.yaml")
    origin = tmp_path / "runs" / "run-o"
    (origin / "conversations").mkdir(parents=True)
    records = [{"event": "run_start", **START, "ticket_path": "", "objective": "do it", "mode": "trial",
                "workflow_sha256": wf.sha256(saved)},
               {"event": "ticket_outcome", "status": "interrupted"}]
    (origin / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    _empty_request_ledger(origin)
    wf.save(origin, saved)
    if old:
        text = (cfg / "pipeline.yaml").read_text()
        assert old in text
        (cfg / "pipeline.yaml").write_text(text.replace(old, new))
    monkeypatch.setattr(frame.cli, "_spent_by", lambda *_a: None)
    frame.args.run_id, frame.args.new_run_id, frame.seen["tickets"] = "run-o", "run-f", 1
    code = frame.cli.cmd_resume(frame.args)
    if old is None:
        [call] = frame.seen["run_ticket"]
        assert not wf.settings_drift(wf.compile_config(saved, before, cfg / "pipeline.yaml"),
                                     call["config"])
        return
    assert code != 0
    assert not frame.seen["plan"] and not frame.seen["compare"] and not frame.seen["run_ticket"]
    [failed] = [e for e in frame.audit() if e["event"] == "run_failed"]
    assert "settings.sha256" in failed["detail"] and "changed since" in failed["detail"]
