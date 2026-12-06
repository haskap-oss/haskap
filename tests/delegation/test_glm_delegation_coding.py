# tests/delegation/test_glm_delegation_coding.py
# Purpose: Checks delegation on the GLM Coding Plan through the production path: plan
#   limits, refusals and rate limits inside a helper, paid continuation only with an
#   approved allowance, the account's places, and a resume after a plan limit.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The pinned, unmodified Claude Code runs each role against Z.ai's coding
# endpoint (a loopback stand-in, tests/support/zai_coding_world.py), Haskap's
# tool server hands it delegate, and the helper a builder asks for runs as a
# Haskap role on the same plan route (docs/guides/workflows.md, Delegation). The
# per-token route a covered limit may continue on is the Kimi Platform (the
# stand-in of tests/support/kimi_standin.py); the GLM API is no longer
# supported. Covered: a plan limit inside a helper pauses the run as for its
# agent, the helper interrupted and resumable, nothing sent to the per-token
# route; with the allowance approved the helper continues on the paid backup
# inside the run's one allowance; an authentication refusal pauses at no cost; a
# rate limit is retried on the plan, and one that persists continues on the API
# only with the approved allowance; plan helpers never pass the account's
# places; a resume replays the finished helper and runs the interrupted one
# again. Needs the pinned Claude Code (./setup.sh install claude-code); marked
# toolchain.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness import delegation as dlg
from harness.runtime import confine, sandbox
from tests.delegation import test_delegation_paths as _paths
from tests.delegation.test_delegation_paths import World as _World
from tests.delegation.test_delegation_paths import (
    _events,
    _first_user,
    by_agent,
    call,
    finish,
)
from tests.support import glm_coding_fixture
from tests.support.claude_standin import answer_schema, minimal
from tests.support.zai_coding_world import limit, refusal

glm_coding = glm_coding_fixture.glm
kimi = _paths.kimi      # the Kimi Platform stand-in, a fixture
ROOT = Path(__file__).resolve().parents[2]
# The approved per-token model a covered limit may continue on.
API_MODEL = "kimi/kimi-k3"


# The world of tests/delegation/test_delegation_paths.py with GLM Coding Plan models on
# the plan's own key variable.
class World(_World):
    # Returns: A ModelSpec for model with the GLM Coding Plan or Kimi Platform key
    #   variable.
    def spec(self, model=API_MODEL):
        from harness.config import ModelSpec

        env = "ZAI_CODING_API_KEY" if model.startswith("glm-coding/") else "KIMI_API_KEY"
        return ModelSpec(model=model, api_key_env=env, temperature=1.0, max_output_tokens=4000,
                         num_retries=0)


# Returns: The Chat Completions POSTs the Kimi Platform stand-in received.
def _api_posts(srv) -> list[dict]:
    return [r for r in srv.seen if r["method"] == "POST" and r["path"] == "/v1/chat/completions"]

pytestmark = [
    pytest.mark.toolchain,
    glm_coding_fixture.needs_claude(),
    pytest.mark.skipif(not sandbox.available()[0] or confine.abi() < 6,
                       reason="the confined shell needs bubblewrap and Landlock ABI 6"),
]

BUILDER_DONE = {
    "implemented": True, "no_change_needed": False, "abstain_reason": "", "blocked_reason": "",
    "what_changed": "from helpers", "test_added": "", "unrelated_observations": []}


# Returns: The text of a Messages request's first user message, or "".
def _first_user_of(body: dict) -> str:
    for m in body.get("messages") or []:
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                return c
            return "".join(str(b.get("text", "")) for b in c if isinstance(b, dict))
    return ""


# Returns: How many tool_result blocks a Messages request carries.
def _tool_results(body: dict) -> int:
    return sum(1 for m in body.get("messages") or []
               if isinstance(m.get("content"), list)
               for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result")


# Returns: A Claude Code stand-in reply function in which the plan builder asks for a
#   helper, optionally integrates it, then answers, and the helper's requests are
#   answered by helper(body).
def _builder_script(*, integrate: bool, helper=None):
    # Returns: The reply for the builder's step, or the helper's answer.
    def answer(body, n):
        if _first_user_of(body).startswith("ASSIGNMENT d1"):
            return helper(body)
        acted = _tool_results(body)
        if acted == 0:
            return {"tool": "mcp__haskap__delegate", "input": {
                "operation": "assign", "task": "Write notes.txt", "wait": True}}
        if integrate and acted == 1:
            return {"tool": "mcp__haskap__delegate", "input": {"operation": "integrate",
                                                              "id": "d1"}}
        return {"structured": minimal(answer_schema(body), value=BUILDER_DONE)}
    return answer


# Returns: The run's billing with the builder's and helpers' chains on the GLM Coding
#   Plan then the paid Kimi Platform backup, within allowance.
def _billing(w, *, allowance=0.0):
    return _paths.plan_then_api(w, ("glm-coding", "glm-coding/glm-5.3"), ("kimi", API_MODEL),
                                allowance=allowance)


# Runs the GLM Coding Plan builder with delegation on.
# Returns: The result of World.run.
def _run(w, billing):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role

    return w.run(limits=dlg.Limits(enabled=True, max_depth=1), billing=billing, stage="build",
                 builder_id="builder-glm", role=Role.BUILDER,
                 spec=w.spec("glm-coding/glm-5.3"), message="Add notes.",
                 response_schema=BuilderOut, workspace=w.wt.path)


# A helper at the Coding Plan's usage limit with no allowance pauses the run, is
# interrupted and resumable, nothing reaches the per-token route, and only Z.ai's
# endpoint saw the plan key.
def test_a_plan_limit_in_a_helper_pauses_the_run_without_api_fallback(
        glm_coding, kimi, tmp_path, config):
    from harness.decide import postrun
    from harness.subscription import plan_role

    w = World(tmp_path, config)
    billing = _billing(w)
    glm_coding.world.reply = _builder_script(
        integrate=False, helper=lambda body: limit("1308", reset_at=4_102_444_800))
    with pytest.raises(plan_role.PlanPaused) as stop:
        _run(w, billing)
    assert stop.value.provider == "glm-coding" and stop.value.output is None
    assert _api_posts(kimi) == [], "nothing went to the per-token route"
    node = w.tree.nodes["d1"]
    assert node.status == "interrupted" and node.billing == "subscription"
    assert node.account == "glm-coding" and node.route == "glm-coding"
    assert w.tree.halted["kind"] == "plan_limit"
    assert w.checkpoint["resumable"] == ["d1"] and w.checkpoint["reason"] == "ended"
    stop.value.checkpoint_extra()
    assert _events(w.run_dir, "delegation_halted")[0]["node_id"] == "d1"
    # Only the plan's endpoint was talked to, with the plan's key.
    assert glm_coding.world.hosts() == {"api.z.ai"} and glm_coding.world.foreign == []
    assert all(m["auth"] == "bearer" for m in glm_coding.world.messages)
    assert postrun.check_delegation(w.audit.entries(), w.spans()) == []
    assert w.ledger.usd == 0.0


# With the allowance approved, a helper at the plan limit continues on the Kimi Platform
# model with its own key and a handoff, charged to the run's allowance, with the pause
# and switch recorded.
def test_with_the_approved_allowance_a_helper_continues_on_the_approved_api_model(
        glm_coding, kimi, tmp_path, config):
    from harness.decide import postrun

    w = World(tmp_path, config)
    billing = _billing(w, allowance=3.0)
    glm_coding.world.reply = _builder_script(
        integrate=True, helper=lambda body: limit("1308", reset_at=4_102_444_800))
    kimi.script = by_agent({
        "ASSIGNMENT d1": [call("terminal", command="echo hello > notes.txt"),
                          finish(report="wrote notes.txt", changed_files=["notes.txt"])]})
    out, _ = _run(w, billing)
    assert out.implemented and (w.wt.path / "notes.txt").read_text().strip() == "hello"
    assert billing.state == "api_fallback"
    # The plan call's own pause at the limit, then the chain's move to its paid backup.
    assert [(t["billed_to"], t["role"]) for t in _events(w.run_dir, "billing_transition")] == [
        ("paused", "helper"), ("api_fallback", "helper")]
    rows = [json.loads(ln) for ln in (w.run_dir / "proxy.jsonl").read_text().splitlines()]
    assert {(r["role"], r["provider"], r["billing"], r["model"]) for r in rows} == {
        ("helper", "kimi", "api", API_MODEL)}
    assert w.ledger.usd > 0, "the continuation was charged to the run's one allowance"
    assert w.tree.halted is None
    # The Kimi Platform got its own key and a handoff, never the plan's key, and the
    # plan endpoint never saw the API key.
    from tests.support import kimi_standin

    assert {p["headers"].get("Authorization") for p in _api_posts(kimi)} == {
        "Bearer " + kimi_standin.PLATFORM_KEY}
    assert glm_coding.key != kimi_standin.PLATFORM_KEY
    assert all(m["key"] != kimi_standin.PLATFORM_KEY[:6] for m in glm_coding.world.messages)
    assert "ASSIGNMENT d1" in _first_user(_api_posts(kimi)[0]["body"])
    assert postrun.check_delegation(w.audit.entries(), w.spans()) == []


# A refused plan key pauses the run for the connection, with the paid backup unused and
# nothing spent.
def test_an_authentication_refusal_pauses_and_spends_nothing(glm_coding, kimi, tmp_path,
                                                             config):
    from harness.subscription import classify, plan_role

    w = World(tmp_path, config)
    billing = _billing(w)
    glm_coding.world.reply = _builder_script(
        integrate=False, helper=lambda body: refusal("1000", "Authentication Failed", status=401))
    with pytest.raises(plan_role.PlanPaused) as stop:
        _run(w, billing)
    assert stop.value.failure.kind == classify.AUTH
    assert _api_posts(kimi) == [], "a sign-in problem never reaches the per-token route"
    assert w.ledger.usd == 0.0


# Function-scoped fixture: shortens the bounded backoff after a rate limit.
@pytest.fixture
def quick_retries(monkeypatch):
    from harness.subscription import classify

    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (0.05, 0.05))


# Z.ai's 1302 rate limit is retried on the plan in the same session and the helper
# finishes, with no API spending or billing transition.
def test_a_rate_limit_is_retried_and_the_helper_finishes_on_the_plan(
        quick_retries, glm_coding, kimi, tmp_path, config):
    from harness.decide import postrun

    w = World(tmp_path, config)
    billing = _billing(w, allowance=3.0)
    seen = {"n": 0}

    # Returns: A 1302 refusal on the first call, then the helper's answer.
    def helper(body):
        seen["n"] += 1
        if seen["n"] == 1:
            return refusal("1302", "High concurrency", status=429)
        return {"structured": minimal(answer_schema(body), value={"report": "wrote notes.txt"})}

    glm_coding.world.reply = _builder_script(integrate=False, helper=helper)
    out, _ = _run(w, billing)
    assert out.implemented and seen["n"] == 2
    assert _api_posts(kimi) == [] and w.ledger.usd == 0.0
    assert billing.state != "api_fallback" and not _events(w.run_dir, "billing_transition")
    assert glm_coding.world.count("refused:1302") == 1
    assert postrun.check_delegation(w.audit.entries(), w.spans()) == []


# A rate limit that persists continues on the Kimi Platform with the approved allowance,
# and pauses at no cost without it.
@pytest.mark.parametrize("allowance, continues", [(0.0, False), (3.0, True)],
                         ids=["no-allowance", "allowance-approved"])
def test_a_rate_limit_that_persists_continues_on_the_api_only_with_the_approved_allowance(
        allowance, continues, quick_retries, glm_coding, kimi, tmp_path, config):
    from harness.subscription import plan_role

    w = World(tmp_path, config)
    billing = _billing(w, allowance=allowance)
    glm_coding.world.reply = _builder_script(
        integrate=True, helper=lambda body: refusal("1302", "High concurrency", status=429))
    kimi.script = by_agent({
        "ASSIGNMENT d1": [call("terminal", command="echo hello > notes.txt"),
                          finish(report="wrote notes.txt", changed_files=["notes.txt"])]})
    if continues:
        out, _ = _run(w, billing)
        assert out.implemented and billing.state == "api_fallback"
        assert len(_api_posts(kimi)) == 2
        rows = [json.loads(ln) for ln in (w.run_dir / "proxy.jsonl").read_text().splitlines()]
        assert [(r["provider"], r["status"]) for r in rows] == [("kimi", 200), ("kimi", 200)]
        assert w.ledger.usd > 0
    else:
        with pytest.raises(plan_role.PlanPaused):
            _run(w, billing)
        assert _api_posts(kimi) == [] and w.ledger.usd == 0.0


# Returns: (start, end) of each helper's shell command, as recorded in its own working
#   copy.
def _helper_run_times(w) -> list[tuple[float, float]]:
    spans = []
    for node in w.tree.nodes.values():
        ws = Path(node.workspace)
        starts = sorted(ws.glob("start-*"))
        ends = sorted(ws.glob("end-*"))
        for s_, e_ in zip(starts, ends, strict=False):
            spans.append((float(s_.read_text()), float(e_.read_text())))
    return spans


# Returns: The largest number of the spans that overlap at one time.
def _peak(spans) -> int:
    marks = sorted([(a, 1) for a, _ in spans] + [(b, -1) for _, b in spans])
    now = peak = 0
    for _t, d in marks:
        now += d
        peak = max(peak, now)
    return peak


# Four plan helpers asked at once each work in their own copy on the plan's subscription
# route, and their commands never overlap more than the account's places allow, with
# nothing on the API route.
def test_a_lead_builders_plan_helpers_work_in_separate_copies_and_never_pass_the_accounts_places(
        glm_coding, kimi, tmp_path, config):
    from harness.agents.schemas import BuilderOut  # noqa: F401
    from harness.subscription import plan_role

    w = World(tmp_path, config)
    billing = _billing(w)
    shell = ("date +%s.%N > start-{n}.txt; sleep 3; date +%s.%N > end-{n}.txt; "
             "echo done > file-{n}.txt")

    # Scripted Claude Code model: each helper runs its timed command and reports; the
    # builder assigns four parts, collects them and answers.
    def answer(body, n):
        first = _first_user_of(body)
        if first.startswith("ASSIGNMENT"):
            tag = first.split()[1]
            if _tool_results(body) == 0:
                return {"tool": "mcp__haskap__terminal", "input": {"command": shell.format(n=tag)}}
            return {"structured": minimal(answer_schema(body), value={
                "report": "ran it", "changed_files": [f"file-{tag}.txt"]})}
        acted = _tool_results(body)
        if acted < 4:
            return {"tool": "mcp__haskap__delegate", "input": {
                "operation": "assign", "task": f"Part {acted + 1}", "wait": False}}
        if acted == 4:
            return {"tool": "mcp__haskap__delegate", "input": {"operation": "results"}}
        return {"structured": minimal(answer_schema(body), value=BUILDER_DONE)}

    glm_coding.world.reply = answer
    from harness.agents.schemas import BuilderOut as Out
    from harness.models import Role

    limits = dlg.Limits(enabled=True, max_depth=1, max_children=6, concurrency=4)
    out, _ = w.run(limits=limits, billing=billing, stage="build", builder_id="builder-glm",
                   role=Role.BUILDER, spec=w.spec("glm-coding/glm-5.3"), message="Do four parts.",
                   response_schema=Out, workspace=w.wt.path)
    assert out is not None and out.implemented
    nodes = list(w.tree.nodes.values())
    assert len(nodes) == 4 and {n.status for n in nodes} == {"done"}
    assert len({n.workspace for n in nodes} | {str(w.wt.path)}) == 5, "a copy each"
    assert {(n.billing, n.route, n.account) for n in nodes} == {
        ("subscription", "glm-coding", "glm-coding")}
    spans = _helper_run_times(w)
    assert len(spans) == 4
    peak = _peak(spans)
    cap = min(limits.route_cap("subscription"), plan_role.PLAN_CONCURRENCY)
    # The bound is the point: helpers never exceed the account's places. How much
    # they overlap depends on how loaded the machine is, so a floor of one only.
    assert 1 <= peak <= cap, (peak, cap)
    assert _api_posts(kimi) == [] and w.ledger.usd == 0.0
    assert glm_coding.world.foreign == [] and glm_coding.world.hosts() == {"api.z.ai"}


# When the second of two helpers meets the plan limit the run pauses with the first
# kept; the resume replays the first without a session and runs only the second again.
def test_a_plan_limit_pauses_the_run_and_a_resume_replays_the_finished_helper_and_runs_the_other_again(
        glm_coding, kimi, tmp_path, config):
    from harness.agents import sdk_stages
    from harness.agents.schemas import BuilderOut
    from harness.delegation import durable
    from harness.models import Role
    from harness.subscription import plan_role

    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    first = World(tmp_path / "one", config, run_id="run-one")
    billing = _billing(first)
    limited = {"on": True}

    # Scripted Claude Code model: the second helper hits the limit while it is on; the
    # builder asks for two helpers in turn.
    def answer(body, n):
        text = _first_user_of(body)
        if text.startswith("ASSIGNMENT"):
            if "Second" in text and limited["on"]:
                return limit("1308", reset_at=4_102_444_800)
            tag = "d2" if "Second" in text else "d1"
            return {"structured": minimal(answer_schema(body), value={
                "report": f"{tag} done", "changed_files": []})}
        acted = _tool_results(body)
        if acted == 0:
            return {"tool": "mcp__haskap__delegate", "input": {
                "operation": "assign", "task": "First part", "wait": True}}
        if acted == 1:
            return {"tool": "mcp__haskap__delegate", "input": {
                "operation": "assign", "task": "Second part", "wait": True}}
        return {"structured": minimal(answer_schema(body), value=BUILDER_DONE)}

    glm_coding.world.reply = answer
    with pytest.raises(plan_role.PlanPaused):
        _run(first, billing)
    cp = durable.checkpoint(first.run_dir)
    assert [n["id"] for n in cp["finished"]] == ["d1"] and cp["resumable"] == ["d2"]
    assert first.tree.nodes["d1"].status == "done" and first.tree.nodes["d2"].status == "interrupted"
    sessions_before = len([m for m in glm_coding.world.messages
                           if _first_user_of(m["body"]).startswith("ASSIGNMENT")])

    # The resume: the limit is over (the record of it ends, as the plan's next
    # answer would end it), and the agent asks for the same two helpers again.
    from harness.providers import accounts

    limited["on"] = False
    accounts.clear_limit("glm-coding")
    second = World(tmp_path / "two", config, run_id="run-two")

    # Runs the resumed builder on a tree replaying the first run, inside the egress
    # proxy.
    # Returns: (the builder's result, the tree).
    async def resumed():
        from harness.runtime import proxy as proxy_mod
        from harness.subscription import policy
        from tests.support.delegation_world import lead_for_call

        billing = _billing(second)
        tree = dlg.DelegationTree(dlg.Limits(enabled=True, max_depth=1), run_dir=second.run_dir,
                                  audit=second.audit,
                                  replay_from=first.run_dir,
                                  agents=lead_for_call(Role.BUILDER, "builder-glm",
                                                       second.spec("glm-coding/glm-5.3"), billing))
        tok, btok = dlg.TREE.set(tree), policy.BILLING.set(billing)
        try:
            with proxy_mod.egress(runs_root=second.runs, run_id="run-two", ledger=second.ledger):
                out = await sdk_stages.run_traced_role(
                    tracer=second.tracer, ledger=second.ledger, run_id="run-two",
                    audit=second.audit, ticket_id="T-1", round=1, config=second.config,
                    config_path=ROOT / "config/pipeline.yaml",
                    hook_log=(second.run_dir / "hooks.jsonl").resolve(), stage="build",
                    builder_id="builder-glm", role=Role.BUILDER,
                    spec=second.spec("glm-coding/glm-5.3"), message="Add notes.",
                    response_schema=BuilderOut, workspace=second.wt.path)
                await tree.close(reason="ended", ledger=second.ledger)
                return out, tree
        finally:
            policy.BILLING.reset(btok)
            dlg.TREE.reset(tok)

    (out, _conv), tree = asyncio.run(resumed())
    assert out.implemented
    states = {n.id: n.status for n in tree.nodes.values()}
    assert states == {"d1": "replayed", "d2": "done"}, states
    helper_sessions = [_first_user_of(m["body"]) for m in glm_coding.world.messages
                       if _first_user_of(m["body"]).startswith("ASSIGNMENT")]
    assert len(helper_sessions) == sessions_before + 1, "only the second helper ran again"
    assert helper_sessions[-1].startswith("ASSIGNMENT d2") and "Second part" in helper_sessions[-1]
    assert _api_posts(kimi) == [] and second.ledger.usd == 0.0

