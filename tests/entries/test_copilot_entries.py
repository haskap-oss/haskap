# tests/entries/test_copilot_entries.py
# Purpose: Checks how the catalog's entries work on a GitHub Copilot plan (connection kind
#   copilot_sub): every manifest declares it; an entry with a model client of its own reaches
#   Copilot re-hosted (each of its requests answered by a turn of the GitHub Copilot CLI with the
#   entry's own tools, harness.entries.rehost), a skill pack through its hosts, and an entry that
#   calls no model works on it as on every connection; no cell is refused that works on the
#   other plans re-hosted the same way. End to end, an entry's Chat Completions request is
#   answered through the stand-in CLI, its tool call going back to the entry and its result
#   continuing the same turn.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

from harness.entries import manifest, registry, rehost, support

BASH = {"type": "function", "function": {"name": "bash", "description": "Run a command",
                                         "parameters": {"type": "object"}}}
SYSTEM = {"role": "system", "content": "You are an agent. Use the bash tool."}


def test_copilot_is_a_connection_kind_with_a_name():
    assert "copilot_sub" in manifest.CONNECTIONS
    assert "copilot_sub" in support.AVAILABLE_CONNECTIONS and "copilot_sub" in support.REHOST_PLANS
    assert support.connection_of("copilot") == "copilot_sub"
    assert support.connection_name("copilot_sub") == "a GitHub Copilot plan"
    assert rehost.PLANS["copilot_sub"] == ("copilot", "copilot")
    # Not the plan's own client: no entry uses Copilot "natively".
    assert "copilot_sub" not in support.NATIVE_CLIENTS


# Every entry says how it works on Copilot, the way it says so for the other plans: re-hosted
# for a model client of its own, and on Copilot exactly where it works on Kimi Code (the other
# plan whose client is not a catalog entry).
def test_every_entry_declares_copilot_and_none_is_refused_where_rehosting_works():
    ents = registry.entries()
    assert ents
    for eid, e in ents.items():
        m = e.manifest
        cells = support.adapter_matrix(m)["copilot_sub"]
        if m.models is not None:
            route = m.models.connections["copilot_sub"]
            if m.models.protocol == "none":
                assert route == "unsupported", eid        # calls no model: never used
            else:
                assert route == "rehost", eid
                assert m.models.protocol in support.REHOST_PROTOCOLS, eid
        kimi = support.adapter_matrix(m)["kimi_sub"]
        assert cells == {k: v.replace("a Kimi Code plan", "a GitHub Copilot plan")
                         for k, v in kimi.items()}, eid
        assert not cells["local"], (eid, cells["local"])


# An entry's own client (Chat Completions here) is answered through the GitHub Copilot CLI: the
# CLI is given the entry's system prompt and its tools only; its call goes back to the entry,
# and the entry's next request answers it in the same turn.
def test_an_entrys_request_is_answered_through_the_copilot_cli(copilot):
    copilot.sign_in()
    conv = rehost.Conversation("copilot_sub", "claude-sonnet-4.5")
    task = {"role": "user", "content": 'Make hello.txt\nCALL bash {"command": "touch hello.txt"}'}
    try:
        req = rehost.parse(rehost.CHAT, {"model": "claude-sonnet-4.5",
                                         "messages": [SYSTEM, task], "tools": [BASH]})
        first = rehost.encode(req, conv.answer(req))[0]
        msg = first["choices"][0]["message"]
        assert first["choices"][0]["finish_reason"] == "tool_calls"
        call = msg["tool_calls"][0]
        assert call["function"]["name"] == "bash"
        assert json.loads(call["function"]["arguments"]) == {"command": "touch hello.txt"}
        result = {"role": "tool", "tool_call_id": call["id"], "content": "(no output)"}
        req2 = rehost.parse(rehost.CHAT, {"model": "claude-sonnet-4.5",
                                          "messages": [SYSTEM, task, msg, result],
                                          "tools": [BASH]})
        second = rehost.encode(req2, conv.answer(req2))[0]
    finally:
        conv.close(wait=5)
    assert second["choices"][0]["message"]["content"] == "done: (no output)"
    assert conv.turns == 1
    assert second["usage"]["prompt_tokens"] > 0
