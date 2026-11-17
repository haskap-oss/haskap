# tests/execution/test_interrupt.py
# Purpose: Checks that a cancel, signal or Ctrl+C stops a run or role promptly and still
#   leaves its record (spans, charges, run_interrupted, run_end, archive, postrun), and that
#   a stuck planner or failing builders still end the record.
# Used by: pytest (scripts/run_tests.py collects it).
# The SDK's arun() swallows a cancellation (by design, for conversation.interrupt()), so a
# role must not read the stopped loop as a prose answer and nudge the model again, and the
# role's wall-clock ceiling must still fire. The role tests use real SDK conversations with
# only litellm's call scripted; the run tests start the real `harness run` in a subprocess
# and read what it wrote.

from __future__ import annotations

import asyncio
import textwrap
import time
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.agents import roles as roles_mod
from harness.agents import sdk_stages
from harness.config import ModelSpec
from harness.decide import postrun
from harness.models import Role
from harness.record.budget import Ledger
from harness.record.observability import TraceLog, Tracer
from tests.support import scripted_model

ROOT = Path(__file__).resolve().parents[2]


# Response schema for the scripted roles: a single answer field.
class _Out(BaseModel):
    answer: str = "done"


FINISH = ("finish", {"message": "done", "answer": "from the model"})


# Scripts litellm's async completion for the SDK and refuses the synchronous path.
# Each call pops a step from state["script"]: "hang" (also when the script is empty), "503",
# ("text", s) or ("finish", args); state["calls"] counts calls and state["hanging"] counts
# calls that reached their hang.
# Returns: the mutable state dict.
@pytest.fixture
def model(monkeypatch):
    import litellm
    import openhands.sdk.llm.llm as llm_mod

    state = {"script": [], "calls": 0, "hanging": 0}

    # Stand-in for litellm_acompletion: plays the next scripted step.
    async def afake(**kw):
        state["calls"] += 1
        step = state["script"].pop(0) if state["script"] else "hang"
        if step == "hang":
            state["hanging"] += 1
            await asyncio.sleep(3600)
        if step == "503":
            raise litellm.ServiceUnavailableError(
                message="503 high demand", llm_provider="anthropic", model="m")
        kind, value = step
        return (scripted_model.text(value) if kind == "text"
                else scripted_model.tool_call("finish", value))

    # Stand-in for litellm_completion: fails the test if the sync path is used.
    def refuse(**kw):
        raise AssertionError("the synchronous completion path was used")

    monkeypatch.setattr(llm_mod, "litellm_acompletion", afake)
    monkeypatch.setattr(llm_mod, "litellm_completion", refuse)
    monkeypatch.setenv("AK", "test-key")
    return state


# Builds run_role keyword arguments for a synthesizer on a scripted Anthropic model.
# Inputs: spec holds extra ModelSpec fields (retry settings).
# Side effects: creates tmp_path/ws.
def _role(tmp_path, config, **spec):
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    return {
        "role": Role.SYNTHESIZER,
        "spec": ModelSpec(model="anthropic/claude-sonnet-4-6", api_key_env="AK", **spec),
        "message": "do the thing", "response_schema": _Out, "config": config,
        "config_path": ROOT / "config/pipeline.yaml", "workspace": workspace,
        "hook_log": tmp_path / "hooks.jsonl",
    }


# Runs coro as a task and cancels it once ready() holds.
# Returns: seconds from the cancel to the task's end.
# Errors: AssertionError when the task ends first, ready() never holds within 30 s, or the
#   task does not end with CancelledError within 10 s.
async def _cancelled_when(coro, ready) -> float:
    task = asyncio.ensure_future(coro)
    deadline = time.monotonic() + 30
    while not ready():
        assert not task.done(), f"it ended before it could be cancelled: {task}"
        assert time.monotonic() < deadline, "the point to cancel at never came"
        await asyncio.sleep(0.01)
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=10)
    return time.monotonic() - started


# A role cancelled during a model call stops after that one call instead of reading the
# swallowed cancel as a prose answer and nudging the model into a second call.
def test_a_role_cancelled_mid_call_stops_instead_of_nudging(config, tmp_path, model):
    model["script"] = ["hang", FINISH]
    asyncio.run(_cancelled_when(roles_mod.run_role(**_role(tmp_path, config)),
                                lambda: model["hanging"] == 1))
    assert model["calls"] == 1


# A role cancelled while the retry decorator waits after a 503 (at least eight seconds
# here) stops within three seconds with no further call.
def test_a_role_cancelled_between_retries_stops_without_waiting_them_out(
        config, tmp_path, model):
    model["script"] = ["503", "503", FINISH, FINISH]
    took = asyncio.run(_cancelled_when(
        roles_mod.run_role(**_role(tmp_path, config, num_retries=5, retry_min_wait=8,
                                   retry_max_wait=64)),
        lambda: model["calls"] == 1))           # the first 503 is in: the retry waits
    assert took < 3
    assert model["calls"] == 1


# The role's wall-clock ceiling raises RoleTimeout on a hung call instead of letting the
# role answer from a second call.
def test_the_role_ceiling_stops_a_hung_role(config, tmp_path, model, monkeypatch):
    model["script"] = ["hang", FINISH]
    monkeypatch.setattr(sdk_stages, "_role_ceiling", lambda _config: 1.0)
    tracer = Tracer(TraceLog(tmp_path / "runs", "run-t"))
    with pytest.raises(sdk_stages.RoleTimeout):
        asyncio.run(sdk_stages.run_traced_role(
            stage="synthesize", tracer=tracer, ledger=None, **_role(tmp_path, config)))
    assert model["calls"] == 1


# A role cancelled after one answered call records a span with outcome interrupted (not
# failed) carrying that call's tokens, and the ledger charges them to the stage.
def test_an_interrupted_role_records_its_span_and_charges_what_it_spent(
        config, tmp_path, model):
    model["script"] = [("text", "thinking out loud"), "hang"]
    tracer = Tracer(TraceLog(tmp_path / "runs", "run-t"))
    ledger = Ledger(run_usd_ceiling=10.0)
    asyncio.run(_cancelled_when(sdk_stages.run_traced_role(
        stage="synthesize", tracer=tracer, ledger=ledger, **_role(tmp_path, config)),
        lambda: model["hanging"] == 1))
    [span] = [s for s in tracer.log.read() if not s.get("tool_name")]
    assert span["outcome"] == "interrupted"
    assert (span["tokens_in"], span["tokens_out"]) == (10, 5)
    assert ledger.tokens == 15
    assert ledger.usd_by_stage.get("synthesize", 0.0) == span["cost_usd"]


# ------------------------------------------------------------------ postrun

# Builds a builder span record for the postrun checks (interrupted, no cost by default).
def _span(stage="build", *, outcome="interrupted", grant="grant-a", tokens=0):
    return {"stage": stage, "role": "builder", "outcome": outcome, "grant_id": grant,
            "tokens_in": tokens, "tokens_out": 0, "cost_usd": 0.0}


# An interrupted call with no tokens expects no proxy row: the proxy writes a row only when
# the provider answers.
def test_a_call_interrupted_before_any_answer_needs_no_proxy_row():
    assert postrun.check_proxy_calls([_span()], []) == []


# An interrupted call that carries tokens was answered, so an empty proxy log is reported
# as proxy-log-missing.
def test_an_interrupted_call_that_was_answered_still_needs_its_rows():
    v = postrun.check_proxy_calls([_span(tokens=900)], [])
    assert {x.invariant for x in v} == {"proxy-log-missing"}


# An uncharged stage whose calls were interrupted is explained as interrupted before the
# provider answered, never as failed.
def test_an_interrupted_stage_is_reported_as_interrupted_not_failed():
    why = postrun.uncharged_stages([_span(), _span()], [])["build"]
    assert "2 interrupted before the provider answered" in why
    assert "failed" not in why


# A span with tokens counts as answered, so its stage is not listed as uncharged.
def test_tokens_on_a_span_are_an_answer_whatever_the_proxy_log_holds():
    assert postrun.uncharged_stages([_span(tokens=15)], []) == {}


# A run interrupted before it had a ticket excuses every phase as interrupted, with reasons
# different from those of a planner that exited with no ticket.
def test_a_run_interrupted_before_it_had_a_ticket_says_so():
    audit = [{"event": "run_start"}, {"event": "run_interrupted"}, {"event": "run_end"}]
    reasons = postrun.not_applicable(audit)
    assert reasons and all("interrupted" in r for r in reasons.values())
    # Said as itself, not as the planner's empty-handed exit it is told from.
    plain = postrun.not_applicable([e for e in audit if e["event"] != "run_interrupted"])
    assert plain.keys() == reasons.keys()
    assert all(reasons[k] != plain[k] for k in reasons)


# ---------------------------------------------------------- the whole run

# --------------------------------------------------------------------------
# A planner that returns nothing still ends the run's record
# --------------------------------------------------------------------------

# Program for the run subprocess where every model answers with empty text, so the SDK's
# stuck detector stops the planner.
_PLANNER_STUCK_RUN = textwrap.dedent('''
    """`harness run` where the planner answers with empty messages until the
    SDK's stuck detector stops it -- what claude-fable-5-1 did in the planner
    slot of a high-mode self-audit."""
    import sys
    sys.path.insert(0, {root!r})
    import openhands.sdk.llm.llm as llm_mod
    from harness.runtime import proxy as proxy_mod
    from tests.support import scripted_model, speedups

    speedups.install()

    async def acompletion(**kw):
        return scripted_model.text("")          # empty, every time

    async def aresponses(**kw):
        return scripted_model.text("")

    def refuse(*a, **kw):
        raise AssertionError("E2E: a call tried to leave the machine")

    llm_mod.litellm_acompletion = acompletion
    llm_mod.litellm_aresponses = aresponses
    llm_mod.litellm_completion = refuse
    llm_mod.litellm_responses = refuse
    proxy_mod._Handler._forward = refuse

    from harness import cli
    raise SystemExit(cli.main(sys.argv[1:]))
''')


# The stuck-planner program with approaches answered and every other call raising, so every
# builder fails.
_EVERY_BUILDER_FAILS_RUN = _PLANNER_STUCK_RUN.replace(
    '''async def acompletion(**kw):
    return scripted_model.text("")          # empty, every time''',
    '''def finish_properties(kw):
    for tool in kw.get("tools") or []:
        fn = tool.get("function", {{}}) if isinstance(tool, dict) else {{}}
        if fn.get("name") == "finish":
            return set((fn.get("parameters") or {{}}).get("properties") or {{}})
    return set()

async def acompletion(**kw):
    if "approaches" in finish_properties(kw):
        return scripted_model.tool_call("finish", {{"message": "done", "approaches": [
            {{"id": f"A{{i}}", "overview": f"approach {{i}}", "tradeoffs": "t"}}
            for i in (1, 2)]}})
    raise RuntimeError("E2E: the provider is down")    # every builder fails''')
assert _EVERY_BUILDER_FAILS_RUN != _PLANNER_STUCK_RUN


