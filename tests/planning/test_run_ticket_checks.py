# tests/planning/test_run_ticket_checks.py
# Purpose: Checks that a loop run checks its ticket before any build, that a ticket file of another
#   format version is refused, and that the loop's planner role holds only a reader.
# Used by: pytest (scripts/run_tests.py collects it).
# The property under test is not that an agent behaves well, but that it cannot do what it is
# not supposed to do, whatever it emits: no route to a build that skips the ticket's check, and
# no tool beyond a reader for the planner.

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from harness.agents.archive_tool import ARCHIVE_TOOL
from harness.agents.confined_tools import EDITOR_TOOL
from harness.agents.roles import (
    TerminalTool,
    build_agent,
)
from harness.config import load_config
from harness.decide import ticket_doc
from harness.models import Role, Ticket

ROOT = Path(__file__).resolve().parents[2]


# Provides the pipeline settings from config/pipeline.yaml (module-scoped).
@pytest.fixture(scope="module")
def config():
    return load_config(ROOT / "config/pipeline.yaml")


# Sets a placeholder for the planner role's API key variable: build_agent needs a credential to
# exist, and nothing here makes a model call.
@pytest.fixture
def stub_credential(config, monkeypatch):
    monkeypatch.setenv(config.roles[Role.PLANNER].api_key_env, "not-a-real-key")


# --------------------------------------------------------------------------
# No path around ticket_gate in the run path
# --------------------------------------------------------------------------

# run_ticket itself refuses a ticket naming a missing file before any build, recording
# ticket_rejected before ticket_outcome (validation is not left to the CLI).
def test_run_ticket_refuses_a_malformed_ticket_before_building(config, tmp_path):
    from harness.pipeline import run_ticket
    from harness.record.audit import AuditLog

    # Fails the test if the build stage runs.
    async def never(*a, **k):
        raise AssertionError("the build stage ran on a malformed ticket")

    stages = MagicMock()
    stages.build = never
    audit = AuditLog(tmp_path, "run-test")

    outcome = asyncio.run(run_ticket(
        ticket=Ticket(id="T-bad", problem="fix the thing",
                      expected_files=("src/does_not_exist.py",),
                      definition_of_done="a test covers the new behaviour"),
        approaches=[], config=config, stages=stages, audit=audit,
    ))
    assert outcome.status == "ticket_invalid"
    assert outcome.rounds_used == 0
    assert "src/does_not_exist.py" in outcome.escalation
    events = [e["event"] for e in audit.entries()]
    # Both events, the detail before the outcome. Asserted as membership plus
    # ordering rather than an exact list: an added event elsewhere in the
    # rejection path is not a regression in what this test is about.
    assert {"ticket_rejected", "ticket_outcome"} <= set(events)
    assert events.index("ticket_rejected") < events.index("ticket_outcome")
    outcome = audit.entries()[-1]
    assert outcome["status"] == "ticket_invalid"
    assert outcome["rounds_used"] == 0


# A well-formed ticket reaches the build stage (a sentinel raises there), so the gate is what
# stops the malformed one above.
def test_run_ticket_lets_a_well_formed_ticket_through(config, tmp_path):
    from harness.models import Approach
    from harness.pipeline import run_ticket
    from harness.record.audit import AuditLog

    # Raises a sentinel AssertionError to show the build stage was reached.
    async def sentinel(*a, **k):
        raise AssertionError("SENTINEL")

    stages = MagicMock()
    stages.build = sentinel
    audit = AuditLog(tmp_path, "run-test")

    with pytest.raises(BaseException) as exc:
        asyncio.run(run_ticket(
            # Not harness/decide/**: that is denylisted and validate refuses it before the build stage, so a
            # well-formed ticket must name a path agents may modify.
            ticket=Ticket(id="T-ok", problem="`propose` rejects nothing today",
                          expected_files=("harness/agents/chain.py",),
                          definition_of_done="a malformed ticket returns valid=False"),
            approaches=[Approach(id="a1", summary="s", tradeoffs="t")],
            config=config, stages=stages, audit=audit,
        ))
    assert "SENTINEL" in str(exc.value) or any(
        "SENTINEL" in str(e) for e in getattr(exc.value, "exceptions", ())
    ), "a well-formed ticket did not reach the build stage"


# A ticket marked with a format version this parser cannot read (v0 or v3) is refused, naming it.
def test_a_ticket_marked_with_an_older_format_is_refused():
    good = ticket_doc.render(Ticket(
        id="T-1", problem="p", expected_files=("harness/agents/chain.py",),
        definition_of_done="d"))
    for bad_version in ("0", "3"):
        text = good.replace(f"haskap-ticket v{ticket_doc.FORMAT_VERSION}",
                            f"haskap-ticket v{bad_version}")
        with pytest.raises(ticket_doc.TicketDocError, match=f"v{bad_version}"):
            ticket_doc.parse(text)


# --------------------------------------------------------------------------
# The planner reads the repository it plans against, and nothing else
# --------------------------------------------------------------------------

# The planner is a read-only role built with the viewer, the archive reader and finish only.
def test_the_planner_gets_only_a_reader(config, stub_credential):
    from harness.agents.roles import READ_ONLY_ROLES
    from harness.agents.schemas import PlanOut

    assert Role.PLANNER in READ_ONLY_ROLES
    agent = build_agent(
        role=Role.PLANNER, spec=config.roles[Role.PLANNER],
        response_schema=PlanOut, usage_id="test",
    )
    names = {t.name for t in agent.tools}
    assert names == {"FinishTool", EDITOR_TOOL, ARCHIVE_TOOL}, names
    assert TerminalTool.name not in names, "the planner has a shell"


# sdk_stages.plan passes the repository path as the planner's workspace.
def test_plan_hands_the_planner_the_repository():
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "harness/agents/sdk_stages.py").read_text()
    tree = ast.parse(src)
    [plan] = [n for n in ast.walk(tree)
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "plan"]
    calls = [c for c in ast.walk(plan) if isinstance(c, ast.Call)
             and ast.unparse(c.func).endswith("run_traced_role")]
    assert calls, "plan() no longer calls run_traced_role"
    for c in calls:
        kw = {k.arg: ast.unparse(k.value) for k in c.keywords}
        assert "workspace" in kw, "plan() gives the planner no workspace"
        assert "repo_path" in kw["workspace"], (
            f"the planner's workspace is {kw['workspace']}, not the repository")


# A read-only planner's path guard allows a view inside its sandbox root and refuses a view
# outside it or any write.
# Side effects: Sets and restores HARNESS_* environment variables and sys.stdin.
def test_the_planners_sandbox_refuses_the_rest_of_the_machine(tmp_path):
    import contextlib
    import io
    import json
    import os
    import sys

    from harness.runtime import pathguard

    repo = tmp_path / "repo"; (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("x = 1\n")
    root = Path(__file__).resolve().parents[2]
    env = {"HARNESS_CONFIG": str(root / "config/example-scratch.yaml"),
           "HARNESS_SANDBOX_ROOT": str(repo), "HARNESS_READ_ONLY": "1"}
    saved = {k: os.environ.get(k) for k in env}; os.environ.update(env)
    saved_stdin = sys.stdin
    try:
        # Runs the path guard on one tool call. Returns: Its exit code (0 allow, 2 deny).
        def decide(tool_input, tool_name):
            sys.stdin = io.StringIO(json.dumps({
                "event_type": "PreToolUse", "tool_name": tool_name,
                "tool_input": tool_input, "working_dir": str(repo)}))
            with contextlib.redirect_stdout(io.StringIO()):
                return pathguard.main([])
        assert decide({"command": "view", "path": str(repo / "src" / "a.py")}, "file_editor") == 0
        assert decide({"command": "view", "path": str(Path.home())}, "file_editor") == 2
        assert decide({"command": "create", "path": str(repo / "x.py"), "file_text": ""},
                      "file_editor") == 2, "a read-only planner may only view"
    finally:
        sys.stdin = saved_stdin
        for k, v in saved.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v


