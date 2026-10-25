# tests/subscriptions/test_codex_limit_in_words.py
# Purpose: Checks that a ChatGPT plan limit the pinned Codex passes on in words is
#   classified as the plan's limit, and that a cut stream is not.
# Used by: pytest (scripts/run_tests.py collects it).
# When OpenAI ends a response stream because the plan's allowance for apps is used up,
# Codex (0.160.0) reports it as plain text, "stream disconnected before completion: The
# ChatGPT user has reached their Subscription Sharing usage limit. ...", with
# codexErrorInfo "other". Haskap must classify that wording as the plan's limit, keep
# the limit on the connection and move the agent's chain to its next route. Runs the
# pinned Codex against the stand-in Responses API (tests/support/standin_responses.py):
# the stream ends in response.failed with OpenAI's words, with and without the code; a
# stream that is only cut stays an interrupted connection and keeps no limit.

from __future__ import annotations

import json

import pytest

from harness.agents import chain
from harness.subscription import classify, plan_role, store
from tests.subscriptions.test_subscription_codex import (  # noqa: F401
    _run,
    plan,
    pytestmark,
    world,
)
from tests.support.standin_responses import text

WORDS = ("The ChatGPT user has reached their Subscription Sharing usage limit. Ask the user to "
         "try again after their usage limit resets or use an API key instead.")


# Checks that a failed stream carrying the sharing-limit words, with or without the
# code, pauses the call as a confirmed sharing limit with no invented reset, sends one
# request, and keeps the limit on the connection and in plan.json. Codex passes on the
# message of a failed stream, not its code.
@pytest.mark.parametrize("fail", [
    {"message": WORDS},
    {"code": classify.SHARING_LIMIT, "message": WORDS},
], ids=["words", "words-and-code"])
def test_the_plan_s_limit_in_a_failed_stream_is_the_plan_s_limit(plan, world, config, fail):  # noqa: F811
    plan["script"] = lambda body, n: {"fail": fail}
    with pytest.raises(plan_role.PlanPaused) as exc:
        _run(world, config, resume_dir=world["tmp"] / "conv")
    f = exc.value.failure
    assert (f.kind, f.code) == (classify.EXHAUSTED, classify.SHARING_LIMIT), f
    assert f.confirmed and f.label == "Usage limit for apps on this plan reached"
    assert f.reset_at is None, "no reset time is invented"
    assert len(plan["api"].responses()) == 1, "a plan at its limit is not asked again"
    kept = store.public("openai")["limit"]
    assert kept["kind"] == classify.EXHAUSTED, "the limit is kept on the connection"
    rec = json.loads(next((world["tmp"] / "conv").rglob("plan.json")).read_text())
    assert rec["failure"]["kind"] == classify.EXHAUSTED


# Checks that a stream cut without limit words pauses as AMBIGUOUS and keeps no limit.
def test_a_cut_stream_stays_an_interrupted_connection_and_keeps_no_limit(plan, world, config):  # noqa: F811
    plan["script"] = lambda body, n: {**text('{"answer": "x", "note": null}'), "fault": "cut"}
    with pytest.raises(plan_role.PlanPaused) as exc:
        _run(world, config)
    assert exc.value.failure.kind == classify.AMBIGUOUS, exc.value.failure
    assert (store.public("openai").get("limit") or {}).get("kind") != classify.EXHAUSTED


# Checks that the sharing limit in words is a LIMIT cause, so the run moves the work to
# the agent's next route (harness.agents.chain).
def test_the_plan_s_limit_in_words_moves_the_agents_chain_on(plan, world, config):  # noqa: F811
    plan["script"] = lambda body, n: {"fail": {"message": WORDS}}
    with pytest.raises(plan_role.PlanPaused) as exc:
        _run(world, config)
    f = exc.value.failure
    assert (f.kind, f.code) == (classify.EXHAUSTED, classify.SHARING_LIMIT)
    assert chain.cause_of(f).klass == chain.LIMIT
    assert len(plan["api"].responses()) == 1
