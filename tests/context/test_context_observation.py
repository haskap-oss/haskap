# tests/context/test_context_observation.py
# Purpose: Checks what Haskap observes of an agent's context on each pinned runtime, and
#   only that (harness.context.observe): compactions, the last request's context size, the
#   context window, and the fallback when nothing is reported.
# Used by: pytest (scripts/run_tests.py collects it).
# Codex 0.160.0: a contextCompaction item is a compaction, not a tool action; of its usage
#   updates only one whose total grew is a request; the size is last.inputTokens (cached
#   tokens included) and the window modelContextWindow. Claude Code: compact_boundary is a
#   compaction with its trigger and pre-compaction tokens; the size is the last request's
#   whole input and the window modelUsage[model].contextWindow; in a loop run the next turn
#   Haskap sends carries the constraints first. Kimi Code CLI 2.1.1: the usage_update sent
#   after the answer is that turn's size, and context.apply_compaction in its journal a
#   compaction. With nothing reported: an estimate from what Haskap supplied, or
#   unavailable; never a request count or quota. The runtimes are the pinned ones; the
#   providers are stand-ins on 127.0.0.1.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.context import observe
from harness.models import Role
from tests.support.claude_standin import (
    answer_schema,
    minimal,
    needs_claude_code,
    text_of,
)
from tests.support.plan_standin import needs_codex

pytestmark = [pytest.mark.toolchain]


# Audit log stand-in that keeps the events recorded to it.
class Audit:
    # Starts with no events.
    def __init__(self):
        self.events = []

    # Keeps ev.
    def record(self, ev):
        self.events.append(ev)

    # Returns: the kept events whose EVENT is name.
    def of(self, name):
        return [e for e in self.events if e.EVENT == name]


# ------------------------------------------------------------------ Codex

# Checks on pinned Codex, with a low auto-compact limit, that the second turn reports one
#   automatic compaction, counts two provider requests (the summary and the answer), and
#   takes its size and window from the runtime, not from the quota header.
@needs_codex()
def test_codex_compaction_is_observed_counted_once_and_sized_from_the_runtime(tmp_path, monkeypatch):
    from harness.subscription import codex_runtime as cr
    from tests.support.standin_responses import Responses, text

    big = {"input_tokens": 9000, "output_tokens": 50, "cached": 4000}
    api = Responses(lambda body, n: text(f"answer {n}", usage=big,
                                         headers={"x-codex-primary-used-percent": "97"}))
    real = cr.config_args
    # The pinned runtime's own setting, so a small stand-in thread is compacted.
    monkeypatch.setattr(cr, "config_args", lambda **kw: [*real(**kw), "-c",
                                                          "model_auto_compact_token_limit=2000"])
    srv = cr.AppServer(token="standin", base_url=api.base_url, home=tmp_path / "home",
                       workdir=cr.fresh_workdir(tmp_path / "home"))
    try:
        srv.start()
        tid = srv.start_thread(model="gpt-5.6-terra", instructions="t")["id"]
        one = srv.run_turn(tid, [{"type": "text", "text": "first"}], output_schema=None, timeout=60)
        sent = len(api.responses())
        two = srv.run_turn(tid, [{"type": "text", "text": "second"}], output_schema=None, timeout=60)
    finally:
        srv.close()
        api.close()
    assert one.status == two.status == "completed" and two.text == "answer 2"
    assert one.context.get("compactions") is None
    # The compaction: one item, one provider request (its summary), no tool action.
    assert two.context["compactions"] == [{"trigger": "auto", "pre_tokens": None, "post_tokens": None}]
    assert len(api.responses()) - sent == 2 == two.requests, two.request_usage
    assert [u["inputTokens"] for u in two.request_usage] == [9000, 9000]
    assert two.usage["totalTokens"] == 2 * 9050
    # Its size: the last request's input (the cached part is inside it) and the
    # window the runtime named; the quota header is not context.
    assert two.context["last_input_tokens"] == 9000 and two.context["context_window"] == 258400
    u = observe.usage(runtime="openai", reported=two.context, supplied_chars=6)
    assert (u["measured_by"], u["last_input_tokens"], u["context_window"], u["window_source"],
            u["compactions"]) == ("runtime", 9000, 258400, "runtime", 1)


# ------------------------------------------------------------------ Claude Code

from tests.subscriptions.test_claude_runtime import (  # noqa: F401
    lift_claude_relay,
    world,
)

BIG = {"input_tokens": 3000, "cache_read_input_tokens": 985000,
       "cache_creation_input_tokens": 5000, "output_tokens": 50}
COMPACTING = "Your task is to create a detailed summary of the conversation so far"


# Checks on pinned Claude Code that compact_boundary is recorded as one automatic compaction
#   with its pre-compaction tokens, that the size is the last request's input and the window
#   1,000,000, and that observe.events yields matching context_condensed and context_usage
#   events.
@needs_claude_code()
def test_claude_code_compact_boundary_is_a_compaction_with_its_reported_size(world):  # noqa: F811
    from harness.subscription import claude_runtime as cr

    # Stand-in provider answer: a summary for the compaction request, a large tool call
    #   first, then a short text answer.
    # Returns: the scripted reply.
    def reply(body, n):
        if COMPACTING in text_of(body):
            return {"text": "<summary>the summary</summary>", "usage": {"input_tokens": 2000}}
        if n == 0:
            return {"tool": "mcp__haskap__nothing", "input": {"x": 1}, "usage": BIG}
        return {"text": "done", "usage": {"input_tokens": 1200, "output_tokens": 20}}

    world.reply = reply
    rt = cr.ClaudeRuntime(instructions="ROLE: probe.")
    rt.start()
    sid = rt.start_thread(model="claude-sonnet-5", instructions="ROLE: probe.")["id"]
    out = rt.run_turn(sid, [{"type": "text", "text": "go"}], output_schema=None, timeout=180)
    rt.close()
    assert out.status == "completed", out.error
    [c] = out.context["compactions"]
    assert c["trigger"] == "auto" and c["pre_tokens"] >= 993000 and c["post_tokens"] is not None
    assert out.context["last_input_tokens"] == 1200
    assert out.context["context_window"] == 1_000_000
    audit = Audit()
    for ev in observe.events(ticket_id="T-1", agent="builder-a", role=Role.BUILDER,
                             conversation_id="c1", runtime="claude-code", reported=out.context,
                             supplied_chars=2):
        audit.record(ev)
    [cond] = audit.of("context_condensed")
    assert (cond.trigger, cond.pre_tokens, cond.observed_by) == ("auto", c["pre_tokens"], "runtime_event")
    [use] = audit.of("context_usage")
    assert (use.measured_by, use.last_input_tokens, use.context_window, use.window_source,
            use.compactions) == ("runtime", 1200, 1_000_000, "runtime", 1)


# Checks that after Claude Code compacts in a loop run's builder call, the follow-up turn
#   Haskap sends starts with the run's constraints (C1 verbatim) before the caller's words,
#   the first turn does not, and a context_supplied event of kind reanchor is recorded.
@needs_claude_code()
def test_after_a_compaction_the_next_haskap_turn_carries_the_constraints_first(world, tmp_path):  # noqa: F811
    from harness.agents import schemas
    from harness.config import ModelSpec, load_config
    from harness.context import continuity
    from harness.loop import state as st
    from harness.subscription import plan_role

    run = tmp_path / "runs" / "run-loop"
    run.mkdir(parents=True)
    doc = st.initial(run_id="run-loop", root_run_id="run-loop",
                     goal={"ticket_id": "T-1", "title": "notes", "ticket_sha256": "a" * 64,
                           "summary": "a notes CLI"},
                     scope={"accepted_sha256": "b" * 64, "requirements": ["AC1"]},
                     constraints=[{"id": "C1", "text": "no third-party dependencies"}],
                     protected={"manifest_sha256": "c" * 64, "paths": []},
                     permissions={}, workflow={"phase": "long-horizon"},
                     ledger={"items": [{"id": "AC1", "text": "add a note", "required": True,
                                        "status": "open"}]},
                     bounds={"limits": {"iterations": 6}, "used": {"iterations": 1}})
    st.write(run, doc, "start")
    asked: list[str] = []

    # Stand-in provider answer: a summary for compaction requests; otherwise records the
    #   messages and returns a terminal call first, then the structured builder answer.
    # Returns: the scripted reply.
    def reply(body, n):
        whole = text_of(body)
        if COMPACTING in whole:
            return {"text": "<summary>the summary</summary>"}
        asked.append(json.dumps(body.get("messages")))
        if n == 0:
            return {"tool": "mcp__haskap__terminal", "input": {"command": "echo hi"}, "usage": BIG}
        return {"structured": minimal(answer_schema(body), value={
            "implemented": True, "what_changed": "added", "test_added": "none"})}

    world.reply = reply
    audit = Audit()
    token = continuity.ACTIVE.set(continuity.LoopCall(
        run_dir=run, audit=audit, ticket_id="T-1", agent="builder-a", role=Role.BUILDER,
        assignment={"text": "Milestone M1: add a note.", "focus": ["AC1"]}))
    config = load_config(Path(__file__).resolve().parents[2] / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "repo_path": tmp_path})
    (tmp_path / "ws").mkdir()
    follow = {"n": 0}

    # Returns: one follow-up message the first time, then None.
    def followup(result):
        follow["n"] += 1
        return "Also confirm the storage format." if follow["n"] == 1 else None

    try:
        out, conv = asyncio.run(plan_role.run_role_on_plan(
            role=Role.BUILDER, spec=ModelSpec(model="anthropic/claude-sonnet-5",
                                              api_key_env="ANTHROPIC_API_KEY"),
            message="Do milestone M1.", response_schema=schemas.BuilderOut, config=config,
            config_path=Path(__file__).resolve().parents[2] / "config/pipeline.yaml",
            workspace=tmp_path / "ws", hook_log=tmp_path / "hooks.jsonl",
            provider="claude-code", resume_dir=run / "conversations", followup=followup))
    finally:
        continuity.ACTIVE.reset(token)
    assert out is not None and len(conv.context["compactions"]) == 1
    # The follow-up turn: the anchor first, with C1 verbatim, then the caller's words.
    assert len(asked) >= 2, asked
    turn2 = next((a for a in asked if "Also confirm the storage format." in a), None)
    assert turn2 is not None, [a[-600:] for a in asked]
    assert "BEFORE YOU GO ON" in turn2 and "C1: no third-party dependencies" in turn2
    assert turn2.index("C1: no third-party") < turn2.index("Also confirm the storage format.")
    assert not any("BEFORE YOU GO ON" in a for a in asked[:1])
    [sup] = audit.of("context_supplied")
    assert sup.kind == "reanchor" and sup.included["constraints"] == ["C1"]
    assert (run / "loop" / "briefs").is_dir()


# ------------------------------------------------------------------ Kimi Code CLI

from tests.support.kimi_fixture import kimi, needs_real_cli  # noqa: F401


# Checks on the real Kimi Code CLI that each turn's context is the usage update sent after
#   its answer, that one automatic compaction is recorded from the journal, and that context
#   is not reported as a rate limit.
@needs_real_cli()
def test_kimi_usage_update_after_the_answer_is_that_turns_context(kimi):  # noqa: F811
    from harness.subscription import broker
    from tests.support.kimi_world import reply_text

    kimi.real()
    kimi.world.models[0]["context_length"] = 60000
    big = {"prompt_tokens": 40000, "completion_tokens": 30, "total_tokens": 40030}

    # Stand-in provider answer: an ok JSON answer, with large usage for the second and third
    #   turns.
    # Returns: the scripted reply.
    def script(body, n):
        last = json.dumps(body["messages"][-3:])
        return {**reply_text('{"answer": "ok"}'), **({"usage": big} if "SECOND" in last
                                                     or "THIRD" in last else {})}

    kimi.world.script = script
    kimi.sign_in()
    s = broker.Session(provider=broker.KIMI, model="kimi-code/kimi-for-coding",
                       instructions="Answer.", tools_socket=None)
    s.open()
    try:
        one = s.turn(text="FIRST", images=[], output_schema={"type": "object"})
        two = s.turn(text="SECOND", images=[], output_schema={"type": "object"})
        three = s.turn(text="THIRD", images=[], output_schema={"type": "object"})
    finally:
        s.close()
    assert one["status"] == two["status"] == three["status"] == "completed"
    # The report sent after each answer, kept for the turn it closes.
    assert (one["context"]["last_input_tokens"], one["context"]["context_window"]) == (150, 60000)
    assert two["context"]["last_input_tokens"] == 40030
    # The CLI compacted once less than its own 50,000-token reserve was left of
    # this 60,000-token window (its default; Haskap sets none
    # unless a strategy is lean), after that step: recorded in its journal.
    [c] = two["context"].get("compactions") or three["context"]["compactions"]
    assert c["trigger"] == "auto" and isinstance(c["pre_tokens"], int)
    assert three["rate_limits"] == {}, "context is not a rate limit"


# ------------------------------------------------------------------ nothing reported

# Checks that without a runtime figure usage is an estimate (with supplied characters) or
#   unavailable, and that quota and request counts are never read as context.
def test_without_a_runtime_figure_it_is_an_estimate_or_unavailable_never_quota():
    est = observe.usage(runtime="kimi-code-signin", reported={}, supplied_chars=4000,
                        model_ref="anthropic/claude-sonnet-5")
    assert (est["measured_by"], est["last_input_tokens"], est["supplied_chars"]) == ("estimate", None, 4000)
    assert est["window_source"] in ("catalogue", "none")
    none = observe.usage(runtime="api", reported={}, supplied_chars=0)
    assert (none["measured_by"], none["last_input_tokens"], none["context_window"],
            none["window_source"]) == ("unavailable", None, None, "none")
    # Only the fields a runtime reports about its context are read: quota and
    # request counts have no way in.
    quota = observe.usage(runtime="openai", reported={"requests": 40, "used_percent": 97,
                                                      "rate_limits": {"primary": 97}},
                          supplied_chars=0)
    assert quota["measured_by"] == "unavailable" and quota["last_input_tokens"] is None


# Checks that on a resumed Claude Code session, including after a runtime restart, each
#   turn's usage and estimated cost are its own (modelUsage less the session's last cost
#   state) and the size is the last request's input. Claude Code reports modelUsage for the
#   whole session on a resumed one.
@needs_claude_code()
def test_a_resumed_claude_session_reports_each_turns_own_usage_never_the_session_total(world):  # noqa: F811
    from harness.subscription import claude_runtime as cr

    sizes = iter([5000, 1200, 700])
    world.reply = lambda body, n: {"text": f"turn {n}", "usage": {
        "input_tokens": next(sizes), "output_tokens": 10}}
    rt = cr.ClaudeRuntime(instructions="ROLE: probe.")
    rt.start()
    sid = rt.start_thread(model="claude-sonnet-5", instructions="ROLE: probe.")["id"]
    one = rt.run_turn(sid, [{"type": "text", "text": "one"}], output_schema=None, timeout=180)
    cost_one = rt.boundary["estimated_cost_usd"]
    two = rt.run_turn(sid, [{"type": "text", "text": "two"}], output_schema=None, timeout=180)
    rt.close()
    again = cr.ClaudeRuntime(instructions="ROLE: probe.")       # the run restarted
    again.start()
    again.resume_thread(sid, model="claude-sonnet-5", instructions="ROLE: probe.")
    three = again.run_turn(sid, [{"type": "text", "text": "three"}], output_schema=None, timeout=180)
    again.close()
    assert [t.status for t in (one, two, three)] == ["completed"] * 3
    assert [t.usage["inputTokens"] for t in (one, two, three)] == [5000, 1200, 700]
    assert [t.context["usage_method"] for t in (one, two, three)] == [
        "modelUsage_first_turn", "modelUsage_delta", "modelUsage_delta"]
    assert [t.context["last_input_tokens"] for t in (one, two, three)] == [5000, 1200, 700]
    assert all(t.context["size_method"] == "last_request_usage" for t in (one, two, three))
    # The turn's estimated cost is its own too, not the session's.
    assert 0 < again.boundary["estimated_cost_usd"] < rt.boundary["estimated_cost_usd"] < cost_one
    u = observe.usage(runtime="claude-code", reported=three.context, supplied_chars=5)
    assert (u["measured_by"], u["last_input_tokens"]) == ("runtime", 700)
