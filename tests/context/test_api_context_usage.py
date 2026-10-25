# tests/context/test_api_context_usage.py
# Purpose: Checks that an API-key call's context size is read from the SDK's own metrics for
#   the request it last made (harness.context.observe.sdk_reported) and recorded as
#   context_usage with measured_by "runtime".
# Used by: pytest (scripts/run_tests.py collects it).
# The call runs through the production path (run_traced_role, the egress proxy, the ledger)
#   against the provider stand-ins of tests/support/chain_world.py.

from __future__ import annotations

from tests.execution.test_chain_execution import apis, connected, kimi_api  # noqa: F401
from tests.support import chain_world as cw
from tests.support.chain_world import agent, definition, entry


# Checks that one research call on the Anthropic stand-in records one context_usage event
#   measured by the API runtime, with a positive last input token count, the agent and role,
#   and the supplied character count, and no context_condensed event.
def test_an_api_call_records_its_last_request_size_from_the_sdk(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):  # noqa: F811
    w = cw.ChainWorld(tmp_path, config, definition({"research": agent(
        "research", entry("anthropic", "anthropic/claude-sonnet-5"))}), monkeypatch)
    apis.default["anthropic"] = {"tool": "finish", "args": cw.FINISH_RESEARCH}
    out, _conv = w.call("research")
    assert out is not None
    [use] = w.events("context_usage")
    assert use["measured_by"] == "runtime" and use["runtime"] == "api"
    assert use["last_input_tokens"] and use["last_input_tokens"] > 0
    assert use["agent"] == "research" and use["role"] == "rnd_compare"
    assert use["supplied_chars"] == len("Compare.")
    assert not w.events("context_condensed")
