# tests/subscriptions/test_research_reads_repository.py
# Purpose: Checks that research on the investigate path, through the pinned Claude Code
#   on the Claude subscription and on the GLM Coding Plan, reads the repository with
#   Haskap's read-only tools, and how an empty placeholder answer is sent back once.
# Used by: pytest (scripts/run_tests.py collects it).
# A research role offered only its structured answer cannot read the repository the task
# is about and can answer with no approaches or approaches inferred from the ticket.
# Here, as a run makes the call (sdk_stages.compare with the investigation's report
# check, pipeline.run_investigation, the CLI's failure record, the page's reader and
# post-run integrity), against stand-in accounts: research is offered Haskap's file
# viewer (view only) and archive reader over MCP, reads the task's file through them,
# and names it in its approaches. An empty answer calling itself a placeholder is sent
# back once in the same Claude Code session with exactly what is missing; repaired, the
# report is written and the run ends report_ready; still empty, the run ends
# agent_failed with the reason shown, never report_ready. With research made tool-less
# (the defect reproduced), the answer is not sent back and the record says Haskap's
# tools were missing (tool_defect). A tool-less role holding the run's records is served
# them. Scripted answers; nothing here says how a real model behaves.

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.record.audit import AuditLog
from tests.delegation.test_delegation_routes import (  # noqa: F401 - fixtures used by name
    _needs_claude,
    _needs_confined_shell,
    _proxy_rows,
    claude,
)
from tests.support import chain_billing, glm_coding_fixture
from tests.support.claude_standin import (
    acted,
    answer_schema,
    minimal,
    sorted_tools,
    text_of,
)

# The dormant sign-in relay the provider rules keep Haskap from using, lifted
# for stand-ins only, as tests/delegation/test_delegation_routes.py does.
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
glm = glm_coding_fixture.glm
NS = "mcp__haskap__"
MARKER = "NOTES-CLI-SKELETON-7f3a"
CHECKED = "HASKAP CHECKED YOUR ANSWER"
PLACEHOLDER = ("Not yet investigated; placeholder call before reading the repository. This "
               "call is superseded by a later call with the real findings.")
READ_ONLY = {NS + "file_editor", NS + "inspect_archive", "StructuredOutput"}
FOUND = [{"id": "A1", "overview": "Scan the JSON Lines store in notes/cli.py (" + MARKER + ").",
          "tradeoffs": "No index; a full read per search.", "risks": ""},
         {"id": "A2", "overview": "Keep a word index beside the store, written by notes/cli.py.",
          "tradeoffs": "Fast lookups; a second file to keep in step.", "risks": ""}]


# Creates, once per tmp_path, a small git repository with a skeleton notes/cli.py
# carrying MARKER.
# Returns: The repository folder.
def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    if not repo.exists():
        (repo / "notes").mkdir(parents=True)
        (repo / "notes" / "cli.py").write_text(
            f'"""{MARKER}: a note-taking command line."""\n\n\ndef main(argv):\n    pass\n')
        (repo / "pyproject.toml").write_text('[project]\nname = "notes"\ndependencies = []\n')
        for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                     ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "base"]):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return repo


# Returns research's scripted reply: an empty placeholder first; once Haskap's check is
# in the session, a view of notes/cli.py then approaches (repairs), or the same
# placeholder again.
def researcher(repo: Path, *, repairs: bool = True):
    # Scripted reply for one request; non-research schemas get a minimal answer.
    def answer(body: dict, n: int):
        schema = answer_schema(body)
        if "approaches" not in set(schema.get("properties") or {}):
            return {"structured": minimal(schema)}
        full = json.dumps(body)
        if CHECKED not in full or not repairs:
            return {"structured": minimal(schema, value={"approaches": [], "note": PLACEHOLDER})}
        if full.rfind('"tool_result"') < full.find(CHECKED):
            # Relative to its workspace, as the instructions tell it.
            return {"tool": NS + "file_editor",
                    "input": {"command": "view", "path": "notes/cli.py"}}
        return {"structured": minimal(schema, value={"approaches": FOUND})}
    return answer


# Runs the investigation as a [prepare] run makes it, with research on spec, recording a
# research failure as the CLI records a run's failure.
# Returns: The outcome (or None), the ResearchNotFinished error (or None), the run
# folder and the ledger.
def _investigate(tmp_path, config, spec, billing, run_id="run-research"):
    from harness import cli, pipeline
    from harness.agents import sdk_stages
    from harness.decide.research_acceptance import ReportCheck, ResearchNotFinished
    from harness.models import Role, Ticket
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.runtime import proxy as proxy_mod
    from harness.specialists.engine import Hooks
    from harness.subscription import policy

    repo = _repo(tmp_path)
    runs = tmp_path / "runs"
    roles = dict(config.roles)
    roles[Role.RND_COMPARE] = spec
    cfg = config.model_copy(update={"repo_path": repo, "runs_root": runs, "roles": roles})
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"compare": 3.0}, prices=prices.snapshot_for([]))
    audit = AuditLog(runs, run_id)
    from harness.record import events

    audit.record(events.RunStart(objective="", ticket_path="ticket.md", config="pipeline.yaml",
                                 resumed_from=""))
    ticket = Ticket(id="T-R", problem="notes/cli.py is a skeleton for a note-taking command "
                                      "line. Read the repository and propose how `notes search "
                                      "<word>` should be implemented. Report only.",
                    expected_files=["notes/cli.py"],
                    definition_of_done="A short research report: approaches, each with its "
                                       "trade-offs and the repository files it relies on.",
                    acceptance_criteria=(("The report names at least two approaches and the "
                                          "files each relies on."),))
    specialists = Hooks(team=SimpleNamespace(app={}, specialists=[]), traced=None, config=cfg,
                        config_path=ROOT / "config/pipeline.yaml", run_id=run_id, audit=audit,
                        repo=repo, worktree_root=tmp_path / "wt", create_worktree=None,
                        commit_all=None)

    # Runs the investigation under the billing context and the egress proxy.
    async def go():
        btok = policy.BILLING.set(billing)
        try:
            with proxy_mod.egress(runs_root=runs, run_id=run_id, ledger=ledger):
                # Runs sdk_stages.compare with the investigation's report check.
                def research():
                    return sdk_stages.compare(
                        ticket=ticket, config=cfg, config_path=ROOT / "config/pipeline.yaml",
                        ledger=ledger, run_id=run_id, audit=audit,
                        report_check=ReportCheck.for_ticket(ticket, audit))
                return await pipeline.run_investigation(
                    ticket=ticket, config=cfg, stages=SimpleNamespace(specialists=specialists),
                    audit=audit, research=research)
        finally:
            policy.BILLING.reset(btok)

    try:
        return asyncio.run(go()), None, runs / run_id, ledger
    except ResearchNotFinished as exc:
        cli._record_run_failure(audit, exc)
        return None, exc, runs / run_id, ledger


# Returns the run's audit events with the given name.
def _events(run_dir: Path, name: str) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()
            if json.loads(x).get("event") == name]


# Returns the Haskap tools a request offers. Claude Code 2.1.296 adds its inert
# deferred-tool placeholder for some models (Claude Haiku 5.5 here, not Sonnet or GLM),
# recognised by its exact entry (harness.subscription.claude_placeholder).
# Errors: AssertionError when any other non-Haskap tool is offered or a Haskap tool is
# deferred.
def offered(body: dict) -> set[str]:
    got = sorted_tools(body)
    assert not got.foreign and not got.deferred, got
    return set(got.haskap)


# Returns the request bodies whose answer schema is research's.
def _research_requests(messages: list[dict]) -> list[dict]:
    return [m["body"] for m in messages
            if "approaches" in (answer_schema(m["body"]).get("properties") or {})]


# Returns what the run page says of how the run ended (the reader's decision, label and
# next step).
def _decision(run_dir: Path) -> dict:
    from harness.record import events
    from harness.ui import reader

    view = reader.RunView(run_id=run_dir.name)
    reader._fill_decision(view, events.parse_all(AuditLog(run_dir.parent, run_dir.name).entries()))
    d = view.decision
    return {"status": d.status, "reason": d.reason, "detail": d.detail, "meaning": d.meaning,
            "label": reader.STATUS_LABEL.get(d.status, ""),
            "next": reader._PHASE_OF_STATUS.get(d.status, ("", "", ""))[2]}


# Asserts the repaired path: Person review, read-only tools only, the file read, the
# send-back in the same session, one continued call within its bound, the report
# written, the view guarded, no spend.
def _assert_reads_and_is_repaired(run_dir: Path, outcome, ledger, bodies: list[dict]) -> None:
    from harness.decide import postrun

    assert outcome is not None and outcome.status == "awaiting_review", outcome
    # Haskap's read-only tools, and nothing of the runtime's own, in every request.
    assert bodies and all(offered(b) == READ_ONLY for b in bodies), \
        [offered(b) for b in bodies]
    # The file reached the model: the tool result after the view holds it.
    after = bodies[-1]
    assert MARKER in text_of(after) and acted(after)
    # The send-back went on in the same session: the first answer's note is in
    # the history of the request carrying Haskap's check, before it.
    carrying = json.dumps(next(b for b in bodies if CHECKED in json.dumps(b)))
    assert -1 < carrying.find("placeholder call") < carrying.find(CHECKED), "a new session"
    assert "it returned no approaches" in carrying
    # One research call, continued once; within its bound.
    [call] = _events(run_dir, "plan_call")
    assert call["role"] == "rnd_compare" and call["requests"] == len(bodies) == 3
    assert call["requests"] <= 2 * call["request_bound"]
    recs = [json.loads(p.read_text()) for p in (run_dir / "conversations").rglob("plan.json")]
    assert [r.get("followed") for r in recs] == [True]
    assert [f["detector"] for f in _events(run_dir, "ledger_finding")] == ["placeholder"]
    assert len(_events(run_dir, "repair_requested")) == 1
    assert _events(run_dir, "stall_diagnosed") == []
    [found] = _events(run_dir, "approaches")
    assert [a["id"] for a in found["approaches"]] == ["A1", "A2"]
    report = (run_dir / "report.md").read_text()
    assert "### A1" in report and "notes/cli.py" in report
    # The guard checked the view (a read-only role's tool calls are guarded).
    hooks = [json.loads(x) for x in (run_dir / "hooks.jsonl").read_text().splitlines()]
    assert any(h.get("role") == "rnd_compare" for h in hooks), hooks
    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    assert postrun.check_investigation_report(audit) == []
    assert ledger.usd == 0.0 and _proxy_rows(run_dir) == []


# ------------------------------------------------------------------ the Claude subscription

# Returns research's model spec on Claude Haiku 5.5 and a billing for it on the Claude
# subscription with the signed-in account.
def _claude_billing():
    from harness.config import ModelSpec
    from harness.subscription import claude_signin

    billing = chain_billing.billing(("rnd_compare", "claude-code", "anthropic/claude-haiku-5-5"))
    billing.accounts = {"claude-code": claude_signin.account()["org"]}
    return ModelSpec(model="anthropic/claude-haiku-5-5", api_key_env="ANTHROPIC_API_KEY"), billing


# Checks on the Claude subscription that research reads the repository and is repaired
# once, with Haskap's MCP tools offered.
@pytest.mark.toolchain
@_needs_claude()
def test_on_the_claude_subscription_research_reads_the_repository_and_is_repaired_once(
        claude, tmp_path, config):  # noqa: F811 - the routes module's fixture
    _needs_confined_shell()
    claude.reply = researcher(_repo(tmp_path))
    spec, billing = _claude_billing()
    outcome, error, run_dir, ledger = _investigate(tmp_path, config, spec, billing)
    assert error is None, error
    _assert_reads_and_is_repaired(run_dir, outcome, ledger, _research_requests(claude.messages))
    [call] = _events(run_dir, "plan_call")
    assert call["provider"] == "claude-code"
    assert set(call["runtime"]["tools_offered"]) == READ_ONLY
    assert call["runtime"]["mcp_servers"] == {"haskap": "connected"}


# Checks that a placeholder given again after the send-back ends the run agent_failed
# with its reason on the page and no report.
@pytest.mark.toolchain
@_needs_claude()
def test_on_the_claude_subscription_a_placeholder_twice_never_ends_report_ready(
        claude, tmp_path, config):  # noqa: F811 - the routes module's fixture
    from harness.decide import postrun

    _needs_confined_shell()
    claude.reply = researcher(_repo(tmp_path), repairs=False)
    spec, billing = _claude_billing()
    outcome, error, run_dir, _ = _investigate(tmp_path, config, spec, billing)
    assert outcome is None and error is not None and error.outcome == "agent_failed"
    bodies = _research_requests(claude.messages)
    assert len(bodies) == 2, "sent back once, not again"
    assert sum(json.dumps(b).count(CHECKED) for b in bodies[-1:]) == 1
    assert all(offered(b) == READ_ONLY for b in bodies)
    assert _events(run_dir, "ticket_outcome") == [] and _events(run_dir, "investigation_report") == []
    assert not (run_dir / "report.md").exists()
    [failed] = _events(run_dir, "run_failed")
    assert failed["outcome"] == "agent_failed" and failed["stage"] == "compare"
    assert len(_events(run_dir, "ledger_finding")) == 2
    assert len(_events(run_dir, "repair_requested")) == 1
    [stall] = _events(run_dir, "stall_diagnosed")
    assert stall["cause"] == "model_output"
    page = _decision(run_dir)
    assert page["status"] == "agent_failed" and page["label"] == "An agent could not finish"
    assert "returned no approaches" in page["detail"]
    assert "even after Haskap sent it back once" in page["detail"]
    assert "placeholder call" in page["detail"], "its own note, quoted"
    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    assert postrun.check_investigation_report(audit) == []


# Checks that research made tool-less is not sent back and the failure is recorded as a
# Haskap tool defect.
@pytest.mark.toolchain
@_needs_claude()
def test_research_left_without_tools_is_recorded_as_haskaps_defect_not_sent_back(
        claude, tmp_path, config, monkeypatch):  # noqa: F811 - the routes module's fixture
    from harness import models
    from harness.agents import roles

    _needs_confined_shell()
    tool_less = models.TOOL_LESS_ROLES | {models.Role.RND_COMPARE}
    read_only = models.READ_ONLY_ROLES - {models.Role.RND_COMPARE}
    for mod in (models, roles):
        monkeypatch.setattr(mod, "TOOL_LESS_ROLES", tool_less)
        monkeypatch.setattr(mod, "READ_ONLY_ROLES", read_only)
    claude.reply = researcher(_repo(tmp_path))
    spec, billing = _claude_billing()
    outcome, error, run_dir, _ = _investigate(tmp_path, config, spec, billing)
    assert outcome is None and error.outcome == "error" and error.cause == "tool_defect"
    bodies = _research_requests(claude.messages)
    assert len(bodies) == 1 and CHECKED not in json.dumps(bodies[0]), "never sent back"
    assert offered(bodies[0]) == {"StructuredOutput"}, "the live boundary, reproduced"
    assert _events(run_dir, "repair_requested") == []
    [stall] = _events(run_dir, "stall_diagnosed")
    assert stall["cause"] == "tool_defect" and "Haskap defect" in stall["signals"][0]
    [failed] = _events(run_dir, "run_failed")
    assert failed["outcome"] == "error" and failed["detail"].startswith("Haskap defect:")
    page = _decision(run_dir)
    assert page["status"] == "run_failed" and "Haskap defect" in page["detail"]


# Checks that a tool-less role given the run's records is offered run_records from
# Haskap's tool server.
@pytest.mark.toolchain
@_needs_claude()
def test_a_tool_less_role_holding_the_runs_records_is_served_them(
        claude, tmp_path, config):  # noqa: F811 - the routes module's fixture
    from harness.agents import schemas
    from harness.config import ModelSpec
    from harness.context import records_tool
    from harness.models import Role
    from harness.subscription import plan_role

    _needs_confined_shell()
    run_dir = tmp_path / "runs" / "run-rec"
    run_dir.mkdir(parents=True)
    (run_dir / "audit.jsonl").write_text("")
    claude.reply = lambda body, n: {"structured": minimal(answer_schema(body))}
    cfg = config.model_copy(update={"repo_path": _repo(tmp_path), "runs_root": tmp_path / "runs"})
    result, _conv = asyncio.run(plan_role.run_role_on_plan(
        role=Role.SYNTHESIZER, spec=ModelSpec(model="anthropic/claude-haiku-5-5",
                                              api_key_env="ANTHROPIC_API_KEY"),
        message="Decide.", response_schema=schemas.SynthesisOut, config=cfg,
        config_path=ROOT / "config/pipeline.yaml", hook_log=tmp_path / "hooks.jsonl",
        provider="claude-code", records=records_tool.register(run_dir, run_dir.parent)))
    assert result is not None
    [body] = [m["body"] for m in claude.messages]
    assert offered(body) == {NS + "run_records", "StructuredOutput"}


# Checks that research called without a workspace cannot view a file outside the empty
# folder it is given.
@pytest.mark.toolchain
@_needs_claude()
def test_research_called_without_a_workspace_reads_nothing_outside_its_empty_directory(
        claude, tmp_path, config):  # noqa: F811 - the routes module's fixture
    from harness.agents import schemas
    from harness.models import Role
    from harness.subscription import plan_role

    _needs_confined_shell()
    repo = _repo(tmp_path)
    outside = str(repo / "notes" / "cli.py")

    # Scripted reply: views a file outside the folder, then answers.
    def answer(body: dict, n: int):
        if not acted(body):
            return {"tool": NS + "file_editor", "input": {"command": "view", "path": outside}}
        return {"structured": minimal(answer_schema(body), value={"approaches": FOUND})}

    claude.reply = answer
    spec, _ = _claude_billing()
    cfg = config.model_copy(update={"repo_path": repo, "runs_root": tmp_path / "runs"})
    result, _conv = asyncio.run(plan_role.run_role_on_plan(
        role=Role.RND_COMPARE, spec=spec, message="Research it.",
        response_schema=schemas.CompareOut, config=cfg,
        config_path=ROOT / "config/pipeline.yaml", hook_log=tmp_path / "hooks.jsonl",
        provider="claude-code"))
    assert result is not None
    after = text_of(claude.messages[-1]["body"])
    assert MARKER not in after, "a file outside its directory was read"
    assert "escapes the sandbox" in after or "outside" in after, after[-600:]


# ------------------------------------------------------------------ the GLM Coding Plan

# Checks the repaired path on the GLM Coding Plan, with only api.z.ai reached and the
# key in no run file.
@pytest.mark.toolchain
@glm_coding_fixture.needs_claude()
def test_on_the_glm_coding_plan_research_reads_the_repository_and_is_repaired_once(
        glm, tmp_path, config):
    from harness.config import ModelSpec

    _needs_confined_shell()
    glm.world.reply = researcher(_repo(tmp_path))
    spec = ModelSpec(model="glm-coding/glm-5.3", api_key_env="ZAI_CODING_API_KEY")
    billing = chain_billing.billing(("rnd_compare", "glm-coding", "glm-coding/glm-5.3"))
    outcome, error, run_dir, ledger = _investigate(tmp_path, config, spec, billing)
    assert error is None, error
    _assert_reads_and_is_repaired(run_dir, outcome, ledger,
                                  _research_requests(glm.world.messages))
    [call] = _events(run_dir, "plan_call")
    assert call["provider"] == "glm-coding" and call["runtime"]["runtime"] == "glm-coding"
    assert set(call["runtime"]["tools_offered"]) == READ_ONLY
    assert all(m["auth"] == "bearer" for m in glm.world.messages)
    assert glm.world.hosts() == {"api.z.ai"} and glm.world.foreign == []
    for f in run_dir.rglob("*"):
        if f.is_file():
            assert glm.key.encode() not in f.read_bytes(), f


# Checks on the GLM Coding Plan that a placeholder given twice ends agent_failed.
@pytest.mark.toolchain
@glm_coding_fixture.needs_claude()
def test_on_the_glm_coding_plan_a_placeholder_twice_never_ends_report_ready(
        glm, tmp_path, config):
    from harness.config import ModelSpec

    _needs_confined_shell()
    glm.world.reply = researcher(_repo(tmp_path), repairs=False)
    spec = ModelSpec(model="glm-coding/glm-5.3", api_key_env="ZAI_CODING_API_KEY")
    billing = chain_billing.billing(("rnd_compare", "glm-coding", "glm-coding/glm-5.3"))
    outcome, error, run_dir, _ = _investigate(tmp_path, config, spec, billing)
    assert outcome is None and error.outcome == "agent_failed"
    bodies = _research_requests(glm.world.messages)
    assert len(bodies) == 2 and all(offered(b) == READ_ONLY for b in bodies)
    assert _events(run_dir, "ticket_outcome") == []
    assert _decision(run_dir)["status"] == "agent_failed"
