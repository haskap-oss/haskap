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


# --- The workflow a run executes (harness/workflow/definition.py) ------------


# Resolves a team's parameters as the setup page does (version 4, with search permissions kept
#   in them, as UIState.workflow_check does) and validates the result.
# Returns: the validated definition.
def _resolve(parameters, config, config_path):
    from harness.research import search_policy
    from harness.workflow import definition as wf
    from harness.workflow import v4

    return wf.validate(v4.resolve_parameters(search_policy.attach(parameters), config,
                                             config_path), config, config_path)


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


