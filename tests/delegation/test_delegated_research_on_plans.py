# tests/delegation/test_delegated_research_on_plans.py
# Purpose: Checks a Delegated research and preparation lead on each subscription
#   runtime: it is offered Haskap's delegate, and Haskap's correction for a missing
#   delegation goes on in the same call and thread.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/delegation/test_replayed_research_lineage.py imports its helpers.
#
# The Lead Researcher runs as the research role, which answers in one
# structured reply and holds no tools of its own (models.TOOL_LESS_ROLES). On
# the pinned Codex, Claude Code and Kimi Code CLI against stand-in accounts: the
# lead is offered Haskap's delegate (and nothing of the runtime's own) in every
# request; it first answers without delegating; Haskap's correction
# (blueprint_run) goes on in the same call and thread, so research has one plan
# call whose record is "followed" and the corrected request carries the lead's
# first answer before the correction; the lead then asks its helper, which
# answers; the requirement is recorded met after the correction. Stand-in
# accounts and scripted answers only.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness import delegation as dlg
from harness.record.audit import AuditLog
from tests.delegation.test_delegation_routes import (  # noqa: F401 - fixtures used by name
    KNS,
    NS,
    _needs_claude,
    _needs_codex,
    _needs_confined_shell,
    _needs_kimi_cli,
    _proxy_rows,
    chatgpt,
    claude,
)

# The dormant sign-in relay the provider rules keep Haskap from using, lifted
# for stand-ins only, as tests/delegation/test_delegation_routes.py does.
from tests.support.policy_lift import lift_claude_relay, lift_kimi_key  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
CORRECTION = "HASKAP CHECKED THE DELEGATION RECORDS"
LAZY = "lazy-first-answer"
ASSIGN = {"operation": "assign", "task": "Verify what total() must return for an empty list.",
          "context": "Read app.py and report the line.", "wait": True}
FIRST = [{"id": "A1", "overview": LAZY, "tradeoffs": "t", "risks": ""},
         {"id": "A2", "overview": "o2", "tradeoffs": "t", "risks": ""},
         {"id": "A3", "overview": "o3", "tradeoffs": "t", "risks": ""}]
AFTER = [{**a, "risks": "verified by a helper"} for a in FIRST]
HELPER = {"report": "total([]) must be 0 (app.py line 1)", "findings": ["app.py:1"]}


# Returns: "answer-first" before the correction, then "delegate", then "answer-after"
#   once a tool result follows the correction in the request.
def lead_step(body: dict, tool_result_marker: str) -> str:
    full = json.dumps(body)
    at = full.find(CORRECTION)
    if at < 0:
        return "answer-first"
    return "answer-after" if full.rfind(tool_result_marker) > at else "delegate"


# Returns: The declared team of a Delegated research run: research as a Lead Researcher on
#   route and model, with one Research helper ("research.helper") under it on the same.
def research_team(route: str, model: str) -> dict:
    chain = [{"route": route, "model": model}]
    return {"research": {"profile": "lead-researcher", "parent": None, "edited": False,
                         "chain": chain},
            "research.helper": {"profile": "research-helper", "parent": "research",
                                "edited": False, "chain": list(chain)}}


# Returns: The run's billing with research as a Lead Researcher on route and model and
#   its helpers on the same (research_team), the team kept as `declared` for the tree.
def lead_research_on(route: str, model: str, **kw):
    from tests.support.chain_billing import billing

    agents = research_team(route, model)
    b = billing(agents=agents, **kw)
    b.declared = agents
    return b


# Runs sdk_stages.compare as a Delegated research plan runs it: the Lead Researcher's
# instructions and the workflow's delegation requirement on the configuration, the run's
# delegation tree and billing, in a small git repository.
# Returns: (the approaches, the run directory, the ledger).
def _compare(tmp_path, config, spec, billing, run_id="run-research", resumed_from=""):
    import subprocess

    from harness import catalog as cat_mod
    from harness.agents import sdk_stages
    from harness.models import Role, Ticket
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.runtime import proxy as proxy_mod
    from harness.subscription import policy
    from harness.workflow import blueprint_run, blueprints

    repo = tmp_path / "repo"
    if not repo.exists():
        repo.mkdir()
        (repo / "app.py").write_text("def total(items):\n    return sum(items)\n")
        for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                     ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "base"]):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    runs = tmp_path / "runs"
    roles = dict(config.roles)
    roles[Role.RND_COMPARE] = spec
    cfg = config.model_copy(update={
        "repo_path": repo, "runs_root": runs, "roles": roles,
        "variant_instructions": {"rnd_compare":
                                 cat_mod.catalog().variant("lead-researcher").instructions}})
    cfg = blueprint_run.configure(cfg, {"stack": {"plan": {
        "delegation_required": blueprints.required_delegation(["prepare-delegated"])}}})
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"compare": 3.0}, prices=prices.snapshot_for([]))
    audit = AuditLog(runs, run_id)
    ticket = Ticket(id="T-1", problem="total() of an empty list", expected_files=["app.py"],
                    definition_of_done="total([]) returns 0.")

    # Runs compare with the delegation tree and billing set, inside the egress proxy.
    # Returns: The approaches.
    async def go():
        # The run's declared team: the billing's (lead_research_on), else research on the
        # lead's own model and route.
        team = getattr(billing, "declared", None) or research_team(spec.model.split("/", 1)[0],
                                                                    spec.model)
        tok = dlg.TREE.set(dlg.DelegationTree(
            dlg.Limits(enabled=True, max_depth=1, max_children=2, concurrency=1),
            run_dir=runs / run_id, audit=audit, agents=team,
            **({"replay_from": runs / resumed_from} if resumed_from else {})))
        btok = policy.BILLING.set(billing)
        try:
            with proxy_mod.egress(runs_root=runs, run_id=run_id, ledger=ledger):
                return await sdk_stages.compare(ticket=ticket, config=cfg,
                                                config_path=ROOT / "config/pipeline.yaml",
                                                ledger=ledger, run_id=run_id, audit=audit,
                                                resumed_from=resumed_from)
        finally:
            policy.BILLING.reset(btok)
            dlg.TREE.reset(tok)

    blueprint_run.reset("T-1")
    approaches = asyncio.run(go())
    return approaches, runs / run_id, ledger


# Returns: The audit rows of run_dir whose event is name.
def _events(run_dir: Path, name: str) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()
            if json.loads(x).get("event") == name]


# Asserts that the corrected answer is used, research made one followed plan call plus
# one helper call, the requirement is met after correction, and nothing was paid or
# proxied.
def _assert_one_call_corrected_and_met(run_dir: Path, approaches, ledger) -> None:
    # The corrected answer is the one used.
    assert approaches and all(a.risks == "verified by a helper" for a in approaches)
    calls = _events(run_dir, "plan_call")
    assert sorted(c["role"] for c in calls) == ["helper", "rnd_compare"], calls
    [cond] = _events(run_dir, "blueprint_condition")
    assert cond["met"] and cond["corrected"] and cond["role"] == "rnd_compare", cond
    assert len(cond["helpers"]) == 1
    assert [e["outcome"] for e in _events(run_dir, "delegation_finished")] == ["done"]
    # One research call, continued: its record says the follow-up went on in it.
    recs = [json.loads(p.read_text()) for p in (run_dir / "conversations").rglob("plan.json")]
    lead = [r for r in recs if r.get("role") == "rnd_compare"]
    assert len(lead) == 1 and lead[0].get("followed") is True, lead
    assert ledger.usd == 0.0 and _proxy_rows(run_dir) == []


# Scripted Codex model for the lead (lazy, delegate, corrected) and the helper.
# Returns: The Responses stand-in reply.
def _codex_answer(body: dict, n: int):
    from tests.support.plan_standin import fill
    from tests.support.standin_responses import call, text

    schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
    props = set(schema.get("properties") or {})
    if "approaches" in props:
        step = lead_step(body, "function_call_output")
        if step == "delegate":
            return call("delegate", ASSIGN, namespace=NS)
        return text(json.dumps(fill({"approaches": FIRST if step == "answer-first" else AFTER},
                                    schema)))
    if "report" in props:
        return text(json.dumps(fill(HELPER, schema)))
    return {"status": 400, "error": {"code": "unscripted", "message": str(sorted(props))}}


# On the ChatGPT plan the lead is offered delegate in every request and is corrected in
# the same thread, its lazy answer before the correction.
@pytest.mark.toolchain
@_needs_codex()
def test_a_lead_researcher_on_the_chatgpt_plan_is_offered_delegate_and_corrected_in_its_thread(
        chatgpt, tmp_path, config):  # noqa: F811 - the routes module's fixture
    from harness.config import ModelSpec
    from tests.delegation.test_delegation_routes import codex_tools

    _needs_confined_shell()
    chatgpt.script = _codex_answer
    billing = lead_research_on("chatgpt", "openai/gpt-5.6-terra")
    spec = ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY")
    approaches, run_dir, ledger = _compare(tmp_path, config, spec, billing)
    _assert_one_call_corrected_and_met(run_dir, approaches, ledger)
    reqs = [r for r in chatgpt.requests if r["path"].endswith("/responses")]
    lead = [r for r in reqs if "approaches" in ((((r["body"].get("text") or {}).get("format")
                                                  or {}).get("schema") or {}).get("properties")
                                                or {})]
    assert len(lead) >= 3, len(lead)          # lazy answer, delegate, corrected answer
    for r in lead:
        assert f"{NS}.delegate" in codex_tools(r["body"]), codex_tools(r["body"])
    # The correction went on in the same conversation: the lead's first
    # answer is in the history of the request that carries the correction.
    corrected = json.dumps(next(r["body"] for r in lead if CORRECTION in json.dumps(r["body"])))
    assert corrected.find(LAZY) < corrected.find(CORRECTION), "a new thread, not the same one"


# Scripted Claude Code model for the lead (lazy, delegate, corrected) and the helper.
# Returns: The Claude stand-in reply.
def _claude_answer(body: dict, n: int):
    from tests.support.claude_standin import answer_schema, minimal

    schema = answer_schema(body)
    props = set(schema.get("properties") or {})
    if "approaches" in props:
        step = lead_step(body, "tool_result")
        if step == "delegate":
            return {"tool": "mcp__haskap__delegate", "input": ASSIGN}
        return {"structured": minimal(schema, value={
            "approaches": FIRST if step == "answer-first" else AFTER})}
    if "report" in props:
        return {"structured": minimal(schema, value=HELPER)}
    return {"status": 400, "body": {"type": "error", "error": {
        "type": "invalid_request_error", "message": "unscripted " + str(sorted(props))}}}


# On the Claude subscription the lead is offered delegate in every request and is
# corrected in the same session.
@pytest.mark.toolchain
@_needs_claude()
def test_a_lead_researcher_on_the_claude_subscription_is_offered_delegate_and_corrected_in_its_session(
        claude, tmp_path, config):  # noqa: F811 - the routes module's fixture
    from harness.config import ModelSpec
    from harness.subscription import claude_signin
    from tests.support.claude_standin import tools_offered

    _needs_confined_shell()
    claude.reply = _claude_answer
    billing = lead_research_on("claude-code", "anthropic/claude-sonnet-5")
    billing.accounts = {"claude-code": claude_signin.account()["org"]}
    spec = ModelSpec(model="anthropic/claude-sonnet-5", api_key_env="ANTHROPIC_API_KEY")
    approaches, run_dir, ledger = _compare(tmp_path, config, spec, billing)
    _assert_one_call_corrected_and_met(run_dir, approaches, ledger)
    from tests.support.claude_standin import answer_schema

    lead = [m for m in claude.messages
            if "approaches" in (answer_schema(m["body"]).get("properties") or {})]
    assert lead and all("mcp__haskap__delegate" in tools_offered(m["body"]) for m in lead), \
        [tools_offered(m["body"]) for m in lead]
    carrying = next(m for m in lead if CORRECTION in json.dumps(m["body"]))
    body = json.dumps(carrying["body"])
    assert body.find(LAZY) < body.find(CORRECTION), "a new session, not the same one"


# Scripted Kimi model for the lead (lazy, delegate, corrected) and the helper's
# assignment.
# Returns: The Kimi stand-in reply.
def _kimi_answer(body: dict, n: int) -> dict:
    from tests.support.kimi_world import reply_call, reply_text

    first = json.dumps(next((m for m in body.get("messages") or [] if m.get("role") == "user"),
                            {}).get("content"))
    if "ASSIGNMENT d1" in first:
        return reply_text(json.dumps(HELPER))
    step = lead_step(body, '"role": "tool"')
    if step == "delegate":
        return reply_call(KNS + "delegate", ASSIGN)
    return reply_text(json.dumps({"approaches": FIRST if step == "answer-first" else AFTER}))


# On Kimi Code through the Kimi sign-in the lead is offered delegate in every request
# and is corrected in the same session.
@pytest.mark.toolchain
@_needs_kimi_cli()
def test_a_lead_researcher_on_kimi_code_is_offered_delegate_and_corrected_in_its_session(
        kimi, tmp_path, config):
    from harness.config import ModelSpec
    from harness.subscription import policy

    _needs_confined_shell()
    kimi.real()
    kimi.world.script = _kimi_answer
    kimi.sign_in()
    billing = policy.RunBilling(kimi_via="signin")   # its model's own adapter, Kimi Code
    spec = ModelSpec(model="kimi-code/kimi-for-coding", api_key_env="KIMI_CODE_API_KEY",
                     temperature=1.0, max_output_tokens=8000, num_retries=0)
    approaches, run_dir, ledger = _compare(tmp_path, config, spec, billing)
    _assert_one_call_corrected_and_met(run_dir, approaches, ledger)
    reqs = kimi.world.chat_requests()
    lead = [r for r in reqs if "ASSIGNMENT d1" not in json.dumps(
        next((m for m in r["body"].get("messages") or [] if m.get("role") == "user"), {}))]
    assert lead and all(KNS + "delegate" in {t["function"]["name"] for t in r["body"].get("tools")
                                             or []} for r in lead)
    carrying = next(r for r in lead if CORRECTION in json.dumps(r["body"]))
    body = json.dumps(carrying["body"])
    assert body.find(LAZY) < body.find(CORRECTION), "a new session, not the same one"


# A research call that finished without delegating and without a correction is taken up
# by the resume, not asked again, and the correction continues that call's own Codex
# thread, where the lead then delegates.
@pytest.mark.toolchain
@_needs_codex()
def test_a_finished_research_call_taken_up_on_resume_is_corrected_in_its_own_thread(
        chatgpt, tmp_path, config, monkeypatch):  # noqa: F811 - the routes module's fixture
    from harness.config import ModelSpec
    from harness.workflow import blueprint_run

    _needs_confined_shell()
    chatgpt.script = _codex_answer
    billing = lead_research_on("chatgpt", "openai/gpt-5.6-terra")
    spec = ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY")
    # The origin: the same call (same instructions, requirement included), no
    # correction in it.
    real = blueprint_run.needed
    monkeypatch.setattr(blueprint_run, "needed", lambda *a, **k: None)
    first, origin_dir, _ = _compare(tmp_path, config, spec, billing, run_id="run-origin")
    assert first[0].summary == LAZY
    [rec] = [json.loads(p.read_text()) for p in (origin_dir / "conversations").rglob("plan.json")]
    assert rec["status"] == "completed" and not rec.get("followed")
    asked = len(chatgpt.requests)
    monkeypatch.setattr(blueprint_run, "needed", real)
    # The resume.
    approaches, run_dir, _ = _compare(tmp_path, config, spec, billing, run_id="run-resumed",
                                      resumed_from="run-origin")
    assert all(a.risks == "verified by a helper" for a in approaches)
    [cond] = _events(run_dir, "blueprint_condition")
    assert cond["met"] and cond["corrected"], cond
    [mine] = [json.loads(p.read_text()) for p in (run_dir / "conversations").rglob("plan.json")
              if json.loads(p.read_text()).get("role") == "rnd_compare"]
    assert mine["key"] == rec["key"], "the same call, taken up"
    assert mine.get("followed") is True and mine["thread_id"] == rec["thread_id"], (
        mine.get("thread_id"), rec["thread_id"])
    # Not asked again: the first request of the resume already carries the correction.
    reqs = [r for r in chatgpt.requests[asked:] if r["path"].endswith("/responses")]
    lead = [r for r in reqs if "approaches" in ((((r["body"].get("text") or {}).get("format")
                                                  or {}).get("schema") or {}).get("properties")
                                                or {})]
    assert lead and CORRECTION in json.dumps(lead[0]["body"]), "the task was asked again"
    body = json.dumps(lead[0]["body"])
    assert body.find(LAZY) < body.find(CORRECTION), "not its own thread"
