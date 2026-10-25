# tests/support/trouble_world.py
# Purpose: Run directories for the troubleshooting tests, written by the real writers.
# Used by: tests/troubleshooting/test_troubleshooting_explain.py, tests/troubleshooting/test_troubleshooting_report.py,
#   tests/troubleshooting/test_troubleshooting_ui.py, tests/review_gate/test_truthful.py,
#   tests/support/demo_records.py and 9 other test modules.
# Each builder returns the run directory it made under `root`. Events the audit schema declares go
# through AuditLog.record (so a fixture that does not fit the schema fails where it is built);
# events the schema does not declare, and records an older version wrote, are appended as plain
# lines, which is also what a reader of an older or newer log has to cope with. Spans go through
# TraceLog so their hash chain is the writer's own.
# Nothing here talks to a provider: every row is what the harness would have written, with
# stand-in names and keys that are obviously planted.

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from harness.record import events
from harness.record.audit import AuditLog
from harness.record.observability import Span, TraceLog
from harness.subscription.policy import CHAINS
from tests.support import audit_fixture as af

T0 = datetime(2026, 10, 8, 12, 0, 0, tzinfo=UTC)

# Planted secrets: shaped like the real thing, recognisable in a test failure.
ZAI_KEY = "0123456789abcdef0123456789abcdef.PlantedZaiSecret01"
OPENAI_KEY = "sk-proj-PlantedOpenAiKey0123456789abcdefghij"
ANTHROPIC_KEY = "sk-ant-api03-PlantedAnthropicKey0123456789abcdefghijkl"
SESSION_ID = "PlantedOwnerSessionIdAbCdEfGhIjKlMnOpQrStUv"
SETUP_LINK = "http://127.0.0.1:8765/#setup=PlantedSetupTokenAbCdEfGhIjKlMnOpQrStUvWxYz"
# An owner session as the sign-in makes one, and as a stray copy of it looks.
SESSION_HEX = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4"
MAIL_TEXT = "Your Haskap verification code is 482913. It expires in 10 minutes."


# The ISO time `seconds` after T0, in UTC with a Z.
def at(seconds: float = 0) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


# Appends one record as a plain line: an event this version's schema does not declare (or a
# hand-damaged one).
def raw(run_dir: Path, name: str, seconds: float = 0, **fields) -> None:
    with open(Path(run_dir) / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": at(seconds), "run_id": Path(run_dir).name, "event": name, **fields}) + "\n")


# Appends rows as JSON lines to the run file `name`.
def jsonl_append(run_dir: Path, name: str, *rows: dict) -> None:
    with open(Path(run_dir) / name, "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)


# Starts a run's audit log with its run_start (objective "fix totals" unless given).
# Returns: (audit log, run directory).
def start(root: Path, run_id: str, **kw) -> tuple[AuditLog, Path]:
    run_dir = Path(root) / run_id
    log = AuditLog(Path(root), run_id)
    log.record(af.run_start(objective=kw.pop("objective", "fix totals"), **kw))
    return log, run_dir


# Appends spans through the hash-chained writer (stage build, role builder unless given).
def spans(run_dir: Path, *rows: dict) -> None:
    log = TraceLog(Path(run_dir).parent, Path(run_dir).name)
    for r in rows:
        log.append(Span(**{"run_id": Path(run_dir).name, "stage": "build", "role": "builder", **r}))


# Appends one proxy.jsonl row built by audit_fixture.proxy_row.
# Returns: the row.
def proxy(run_dir: Path, **kw) -> dict:
    row = af.proxy_row(run_id=Path(run_dir).name, **kw)
    jsonl_append(run_dir, "proxy.jsonl", row)
    return row


# --------------------------------------------------------------- scenarios

# Two builders on different models and billing routes (Builder A on the Claude subscription,
# Builder B on the OpenAI API), both built, the gate waiting for approval. Everything the run says
# about where it ran is in its own records; the saved definition is not needed to read it.
# Returns: the run directory (with its integrity validation).
def mixed_team_completed(root: Path, run_id: str = "run-mixed") -> Path:
    log, run_dir = start(root, run_id)
    log.record(events.ResolvedRoutes(routes=[
        {"slot": "builder-a", "role": "builder", "model": "anthropic/claude-sonnet-5", "route": "claude-code"},
        {"slot": "builder-b", "role": "builder", "model": "openai/gpt-5.6-terra", "route": "openai"}]))
    log.record(events.BillingRoutes(policy=CHAINS, plan_roles=[["builder", "anthropic/claude-sonnet-5"]],
                                    chain_routes=[
                                        {"agent": "builder-a", "model": "anthropic/claude-sonnet-5",
                                         "route": "claude-code", "kind": "plan"},
                                        {"agent": "builder-b", "model": "openai/gpt-5.6-terra",
                                         "route": "openai", "kind": "api"}],
                                    allowance_approved_usd=5.0))
    log.record(af.round_start(1))
    for builder, model, cid in (("builder-a", "anthropic/claude-sonnet-5", "candidate-a"),
                                ("builder-b", "openai/gpt-5.6-terra", "candidate-b")):
        log.record(af.role_started(builder_id=builder, candidate_id=cid))
        log.record(events.CallDispatched(call_id=f"call-{builder}", stage="build", role="builder", model=model,
                                         builder_id=builder, candidate_id=cid, round=1, ticket_id="T-1",
                                         ceiling_usd=1.0, overshoot_usd=0.1, hold_usd=1.1, basis="estimated"))
        if builder == "builder-a":
            log.record(events.PlanCall(call_id=f"call-{builder}", stage="build", role="builder", model=model,
                                       provider="claude-code", outcome="completed", requests=3,
                                       input_tokens=900, output_tokens=200, builder_id=builder,
                                       candidate_id=cid, round=1, ticket_id="T-1"))
        else:
            proxy(run_dir, call_id=f"call-{builder}", builder_id=builder, model=model, provider="openai",
                  billing="api", calculated_usd=0.12, tokens=1500)
        log.record(events.CallCharged(call_id=f"call-{builder}", stage="build", role="builder",
                                      calculated_usd=0.0 if builder == "builder-a" else 0.12, tokens=1100,
                                      requests=3, outcome="ok"))
        log.record(af.role_ended(builder_id=builder, candidate_id=cid))
        log.record(af.build(builder_id=builder, candidate_id=cid, model=model, branch=f"b-{builder}",
                            family="anthropic" if builder == "builder-a" else "openai"))
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end(usd=0.12))
    af.validated(run_dir)
    return run_dir


# Builder A on the GLM Coding Plan hit a usage limit: the call paused, a checkpoint was written,
# the run ended paused_limit with its work saved. No backup was authorised, so nothing moved to API
# keys.
# Returns: the run directory.
def plan_limit_pause(root: Path, run_id: str = "run-limit") -> Path:
    log, run_dir = start(root, run_id)
    log.record(events.BillingRoutes(policy=CHAINS, plan_roles=[["builder", "glm-coding/glm-5.3"]],
                                    chain_routes=[{"agent": "builder-a", "model": "glm-coding/glm-5.3",
                                                   "route": "glm-coding", "kind": "plan"}]))
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(events.PlanCall(call_id="call-glm", stage="build", role="builder", model="glm-coding/glm-5.3",
                               provider="glm-coding", outcome="paused", requests=4, builder_id="builder-a",
                               candidate_id="candidate-a", round=1, ticket_id="T-1", failure="usage_limit",
                               thread_id="thr-1"))
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a", outcome="paused",
                             detail="GLM Coding Plan usage limit reached"))
    log.record(events.BillingTransition(billed_from="plan", billed_to="paused", reason="usage_limit",
                                        role="builder", model="glm-coding/glm-5.3", policy=CHAINS,
                                        detail="no allowance was approved"))
    jsonl_append(run_dir, "billing.jsonl", {
        "at": T0.timestamp() + 30, "from": "plan", "to": "paused", "reason": "usage_limit", "role": "builder",
        "model": "glm-coding/glm-5.3", "policy": CHAINS, "allowance_usd": 0.0,
        "detail": "no allowance was approved", "route": "glm-coding",
        "failure": {"kind": "usage_limit", "label": "GLM Coding Plan usage limit", "reset_at": T0.timestamp() + 3600,
                    "http_status": 429, "code": "1308"}})
    cp_dir = run_dir / "checkpoints"
    cp_dir.mkdir()
    body = json.dumps({"n": 1, "kind": "plan_limit", "provider": "glm-coding", "model": "glm-coding/glm-5.3",
                       "role": "builder", "thread_id": "thr-1", "reset_at": T0.timestamp() + 3600,
                       "failure": {"kind": "usage_limit", "label": "GLM Coding Plan usage limit", "code": "1308"},
                       "on_limit": "ask_me", "policy": CHAINS, "fallback_usd": 0.0},
                      indent=1, sort_keys=True) + "\n"
    (cp_dir / "1.json").write_text(body)
    import hashlib

    log.record(events.BudgetCheckpoint(ticket_id="T-1", round=1, stage="build", checkpoint_id="cp1-aaaaaaaaaa",
                                       sha256=hashlib.sha256(body.encode()).hexdigest(), path="checkpoints/1.json",
                                       detail="plan limit", recorded_usd=0.0, envelope_usd=40.0, working_usd=36.0))
    log.record(af.outcome("paused_limit"))
    log.record(af.run_end())
    af.validated(run_dir)
    return run_dir


# Builder A's primary (GLM Coding Plan) hit its limit and the call moved to its saved backup (the
# GLM API), then finished. Recorded as the chain events and the billing transition the run wrote.
# Returns: the run directory.
def chain_fallback(root: Path, run_id: str = "run-chain") -> Path:
    log, run_dir = start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(events.PlanCall(call_id="call-1", stage="build", role="builder", model="glm-coding/glm-5.3",
                               provider="glm-coding", outcome="handed_off", requests=2, builder_id="builder-a",
                               candidate_id="candidate-a", round=1, ticket_id="T-1", failure="usage_limit"))
    log.record(events.ChainTransition(
        agent_id="builder-a", profile="builder", role="builder", stage="build", from_index=0,
        from_route="glm-coding", from_model="glm-coding/glm-5.3", to_index=1, to_route="glm",
        to_model="glm/glm-5.3", outcome="switched", allowance_admitted=True, builder_id="builder-a",
        candidate_id="candidate-a", round=1, ticket_id="T-1",
        cause={"kind": "usage_limit", "label": "GLM Coding Plan usage limit", "class": "limit", "code": "1308"},
        constraints={"capability": {"ok": True, "applies": True, "reason": ""},
                     "availability": {"ok": True, "applies": True, "reason": ""},
                     "spending": {"ok": True, "applies": True, "reason": ""},
                     "independence": {"ok": True, "applies": False, "reason": ""}}))
    log.record(events.BillingTransition(billed_from="plan", billed_to="api_fallback", reason="usage_limit",
                                        role="builder", model="glm-coding/glm-5.3", policy=CHAINS,
                                        allowance_usd=5.0))
    log.record(events.CallDispatched(call_id="call-2", stage="build", role="builder", model="glm/glm-5.3",
                                     builder_id="builder-a", candidate_id="candidate-a", round=1, ticket_id="T-1",
                                     ceiling_usd=1.0, overshoot_usd=0.1, hold_usd=1.1, basis="estimated"))
    proxy(run_dir, call_id="call-2", builder_id="builder-a", model="glm/glm-5.3", provider="glm", billing="api",
          calculated_usd=0.05)
    log.record(events.CallCharged(call_id="call-2", stage="build", role="builder", calculated_usd=0.05,
                                  tokens=900, requests=2, outcome="ok"))
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(af.build(builder_id="builder-a", candidate_id="candidate-a", model="glm/glm-5.3", family="zai"))
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end(usd=0.05))
    return run_dir


# Every entry of Builder A's chain was tried or ruled out; the run stopped with a chain_exhausted
# record naming each entry's reason.
# Returns: the run directory.
def chain_exhausted(root: Path, run_id: str = "run-exhausted") -> Path:
    log, run_dir = start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(events.ChainExhausted(
        agent_id="builder-a", profile="builder", role="builder", stage="build", action="paused",
        reset_at=T0.timestamp() + 7200, builder_id="builder-a", candidate_id="candidate-a", round=1,
        entries=[{"index": 0, "route": "glm-coding", "model": "glm-coding/glm-5.3", "outcome": "failed",
                  "reason": "GLM Coding Plan usage limit"},
                 {"index": 1, "route": "glm", "model": "glm/glm-5.3", "outcome": "skipped",
                  "reason": "No API allowance was approved for this run.", "failed_checks": ["spending"]}]))
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a", outcome="paused",
                             detail="no backup is left in builder-a's chain"))
    log.record(af.outcome("paused_limit"))
    log.record(af.run_end())
    return run_dir


# A lead builder on one model asked two helpers, on other models and connections, one of which was
# itself a lead and asked a helper (which failed).
# Returns: the run directory.
def nested_delegation(root: Path, run_id: str = "run-nested") -> Path:
    log, run_dir = start(root, run_id)
    log.record(af.round_start(1))

    # Records one helper's request, admission and finish.
    def helper(node, parent, asker_role, parent_node, depth, model, route, billing, family, status="done"):
        log.record(events.DelegationRequested(node_id=node, parent=parent, parent_role=asker_role,
                                              depth=depth, task=f"task of {node}", parent_node=parent_node))
        log.record(events.DelegationAdmitted(node_id=node, permissions="builder", model=model, route=route,
                                             builder_id=f"{parent}.{node}", parent=parent, depth=depth,
                                             parent_node=parent_node, billing=billing, family=family,
                                             chain=[{"route": route, "model": model, "family": family}]))
        log.record(events.DelegationFinished(node_id=node, outcome=status, summary=f"{node} finished"))

    helper("h1", "builder-a", "builder", "", 1, "openai/gpt-5.6-terra", "openai", "api", "openai")
    helper("h2", "builder-a", "builder", "", 1, "glm-coding/glm-5.3", "glm-coding", "subscription", "zai")
    helper("h2.1", "builder-a", "builder", "h2", 2, "anthropic/claude-sonnet-5", "anthropic", "api", "anthropic",
           status="failed")
    log.record(events.DelegationIntegrated(node_id="h1", builder_id="builder-a", branch="b-h1", model="openai/gpt-5.6-terra",
                                           family="openai"))
    log.record(events.DelegationCheckpoint(reason="ended", path="delegations/tree.json", sha256="0" * 64,
                                           finished=["h1", "h2"], failed=["h2.1"]))
    log.record(af.outcome("escalated_gate"))
    log.record(af.run_end())
    return run_dir


# The review team of tests/delegation/test_nested_lead_reviewer.py, with explicit dotted ids as the
# journeys give them: what a helper is named on the page comes from these.
REVIEW_ASKS = {"security-reviewer": ["security-reviewer.lead", "security-reviewer.read"],
               "security-reviewer.lead": ["security-reviewer.lead.deep", "security-reviewer.lead.oai",
                                          "security-reviewer.lead.writer"]}


# A Lead Reviewer (security) asked a nested Lead Reviewer and a Lead Researcher; the nested lead
# asked two review helpers of its own and one nobody configured (security-reviewer.lead.writer,
# refused). Every assignment carries the scripted journeys' tag naming its helper by id
# (`[helper security-reviewer.lead.deep]`). The delegation records are the real delegation tree's
# (harness.delegation), with the helpers' model calls left out (a stand-in runner records what
# run_helper records before one); the reviewer's call and the run's end around them are the
# harness's own events. Uses helpers from tests/delegation/test_delegation_agents.py and
# tests/delegation/test_nested_lead_reviewer.py.
# Returns: the run directory.
def review_helpers(root: Path, run_id: str = "run-review-helpers") -> Path:
    import asyncio

    from harness import delegation as dlg
    from harness.agents import chain
    from tests.delegation.test_delegation_agents import _ask, _parent, _sub_parent
    from tests.delegation.test_nested_lead_reviewer import _admit, _reviewing_roster

    log, run_dir = start(root, run_id)
    roster = _reviewing_roster()
    (run_dir / "workflow.json").write_text(json.dumps(
        {"version": 4, "parameters": {"stack": ["implement"], "agents": roster}}))
    log.record(af.round_start(1))
    log.record(af.role_started(stage="review", role="security_reviewer", builder_id=None,
                               candidate_id="candidate-a"))

    # Asks each helper REVIEW_ASKS lists for `agent`, then waits for their results.
    async def asks(tree, handle, agent):
        out = [await _ask(tree, handle, f"Run the suite on the candidate and report [helper {a}]", agent=a)
               for a in REVIEW_ASKS.get(agent, [])]
        await asyncio.to_thread(tree.results, handle)
        return out

    # The stand-in helper runner: admits the node and, for a lead, asks its own helpers.
    async def runner(tree, node, parent):
        _admit(tree, node)
        token = dlg.HELPER_NODE.set((tree, node))
        try:
            if node.agent in REVIEW_ASKS:
                h = tree.offer(_sub_parent(node, tree))
                try:
                    await asks(tree, h, node.agent)
                finally:
                    await tree.end(h)
            return {"report": f"{node.agent} found nothing wrong"}
        finally:
            dlg.HELPER_NODE.reset(token)

    # Builds the tree, lets the security reviewer ask its helpers, ends it and closes the tree.
    async def main():
        token = chain.CANDIDATE_FAMILIES.set(frozenset({"zai"}))
        try:
            tree = dlg.DelegationTree(dlg.Limits(enabled=True, max_depth=2, max_children=12, concurrency=4),
                                      run_dir=run_dir, audit=log, runner=runner, agents=roster)
            h = tree.offer(_parent("security-reviewer", label="security_reviewer of candidate-a"))
        finally:
            chain.CANDIDATE_FAMILIES.reset(token)
        await asks(tree, h, "security-reviewer")
        await tree.end(h)
        await tree.close(reason="ended")

    asyncio.run(main())
    log.record(af.role_ended(stage="review", role="security_reviewer", builder_id=None,
                             candidate_id="candidate-a"))
    log.record(af.verdict(model="anthropic/claude-sonnet-5", family="anthropic"))
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end())
    return run_dir


# A picture of the conversation kept with the run (as image_inspection.link_into_run copies it)
# and shown to an OpenAI Task Planner, the work then done by GLM roles; one request line shows
# what carried image bytes.
# Returns: the run directory.
def vision_run(root: Path, run_id: str = "run-vision") -> Path:
    log, run_dir = start(root, run_id)
    kept = run_dir / "attachments" / "att-1"
    kept.mkdir(parents=True)
    (kept / "record.json").write_text(json.dumps({"id": "att-1", "name": "screenshot.png",
                                                  "kind": "image", "sha256": "a" * 64}))
    jsonl_append(run_dir, "requests.jsonl",
                 {"run_id": run_id, "role": "spec", "provider": "openai", "model": "openai/gpt-5.6-terra",
                  "images": ["att-1"], "image_tokens": 300, "request_id": "req-1", "call_id": "call-v"},
                 {"run_id": run_id, "role": "builder", "provider": "glm", "model": "glm/glm-5.3",
                  "images": [], "request_id": "req-2", "call_id": "call-b"})
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end())
    return run_dir


# A run started as the resume of `origin`.
# Returns: the run directory.
def restarted(root: Path, origin: str = "run-mixed", run_id: str = "run-resumed") -> Path:
    log = AuditLog(Path(root), run_id)
    log.record(af.run_start(objective="fix totals", resumed_from=origin))
    log.record(events.RunResumed(resumed_from=origin, conversations="copied", detail="took over 2 finished roles"))
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end())
    return Path(root) / run_id


# A run still working: a role started, no outcome, a live heartbeat, and a last line the writer
# has not finished.
# Returns: the run directory.
def running(root: Path, run_id: str = "run-live") -> Path:
    log, run_dir = start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    (run_dir / "heartbeat.json").write_text(json.dumps({
        "run_id": run_id, "pid": 1, "started": at(0), "ts": datetime.now(UTC).isoformat(), "ended": False}))
    with open(run_dir / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write('{"ts": "2026-10-08T12:00:09Z", "run_id": "run-live", "event": "role_ended", "stage"')
    return run_dir


# A finished run with one line in the middle of its log that is not JSON.
# Returns: the run directory.
def damaged(root: Path, run_id: str = "run-damaged") -> Path:
    run_dir = mixed_team_completed(root, run_id)
    lines = (run_dir / "audit.jsonl").read_text().splitlines(keepends=True)
    lines.insert(5, "{this line was cut and is not json\n")
    (run_dir / "audit.jsonl").write_text("".join(lines))
    return run_dir


# A log written under schema 3 by a version that is gone: its events carry names and fields this
# version does not know. It must render what it can and say what it cannot, never read it as current.
# Returns: the run directory.
def old_schema(root: Path, run_id: str = "run-old") -> Path:
    run_dir = Path(root) / run_id
    run_dir.mkdir(parents=True)
    rows = [
        {"ts": at(0), "run_id": run_id, "event": "run_start", "schema_version": 3, "objective": "old task",
         "ticket_path": "", "config": "c", "resumed_from": ""},
        {"ts": at(1), "run_id": run_id, "event": "agent_started", "agent": "builder", "model": "old/model"},
        {"ts": at(2), "run_id": run_id, "event": "build", "candidate": "candidate-a", "model": "openai/gpt-4o"},
        {"ts": at(3), "run_id": run_id, "event": "ticket_outcome", "ticket_id": "T-1", "status": "escalated_gate",
         "rounds_used": 1},
    ]
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run_dir


# A failed run whose records carry every kind of secret in the places they really turn up: a
# provider's error text, a tool command that dumped its environment, a verdict's prose, a guard
# decision, a proxy failure.
# Returns: the run directory.
def planted_secrets(root: Path, run_id: str = "run-secrets") -> Path:
    log, run_dir = start(root, run_id, objective=f"fix totals; key {ANTHROPIC_KEY}")
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a", outcome="error",
                             detail=f"AuthenticationError: invalid x-api-key {ANTHROPIC_KEY}; "
                                    f"Authorization: Bearer {OPENAI_KEY}"))
    log.record(af.verdict(reasoning=f"The env dump shows ZAI_API_KEY={ZAI_KEY} and {SETUP_LINK}; {MAIL_TEXT}"))
    log.record(events.RunFailed(stage="build", outcome="error",
                                detail=f"upstream said: OPENAI_API_KEY={OPENAI_KEY} X-Haskap-Session: {SESSION_ID}"))
    jsonl_append(run_dir, "hooks.jsonl", {**af.hook_row("terminal", "deny", "secret", session_id="c1", run_id=run_id),
                                          "attempted": f"export ZAI_API_KEY={ZAI_KEY}"})
    proxy(run_dir, call_id="call-x", model="glm/glm-5.3", provider="glm", billing="api", status=401,
          failure={"kind": "auth", "label": "GLM API key rejected",
                   "detail": f"bad key {ZAI_KEY} sent as Authorization: Bearer {ZAI_KEY}", "http_status": 401})
    log.record(af.outcome("run_failed", rounds_used=0))
    log.record(af.run_end())
    return run_dir


# A finished run recorded under the older subscription_first billing policy: one builder on Kimi
# Code (the CLI sign-in), one on the Kimi Platform API. A historical record keeps the identity it
# was written with, whatever is connected now.
# Returns: the run directory.
def historical_kimi(root: Path, run_id: str = "run-kimi") -> Path:
    log, run_dir = start(root, run_id)
    log.record(events.BillingRoutes(policy="subscription_first", provider="kimi-code", fallback_usd=2.0,
                                    fallback_on=["usage_limit"], kimi_via="signin",
                                    plan_roles=[["builder", "kimi-code/kimi-for-coding"]]))
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(events.PlanCall(call_id="call-k1", stage="build", role="builder", model="kimi-code/kimi-for-coding",
                               provider="kimi-code-signin", outcome="completed", requests=5, builder_id="builder-a",
                               candidate_id="candidate-a", round=1, ticket_id="T-1"))
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(af.role_started(builder_id="builder-b", candidate_id="candidate-b"))
    proxy(run_dir, call_id="call-k2", builder_id="builder-b", model="kimi/kimi-k2", provider="kimi", billing="api",
          calculated_usd=0.03)
    log.record(events.CallDispatched(call_id="call-k2", stage="build", role="builder", model="kimi/kimi-k2",
                                     builder_id="builder-b", candidate_id="candidate-b", round=1, ticket_id="T-1",
                                     ceiling_usd=1.0, overshoot_usd=0.1, hold_usd=1.1, basis="estimated"))
    log.record(events.CallCharged(call_id="call-k2", stage="build", role="builder", calculated_usd=0.03,
                                  tokens=500, requests=1, outcome="ok"))
    log.record(af.role_ended(builder_id="builder-b", candidate_id="candidate-b"))
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end(usd=0.03))
    return run_dir
