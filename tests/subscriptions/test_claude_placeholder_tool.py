# tests/subscriptions/test_claude_placeholder_tool.py
# Purpose: Checks how Haskap accounts for Claude Code's deferred-tool placeholder by its
#   exact entry (harness.subscription.claude_placeholder).
# Used by: pytest (scripts/run_tests.py collects it).
# On Claude Haiku 5.5 the pinned Claude Code 2.1.296 adds a tool entry that is not
# Haskap's to every request: DeferredToolPlaceholder ("never call this tool",
# defer_loading). The tools Claude Code reports at the start of a turn (system/init)
# never list it, so the requests themselves are checked. Runs the pinned Claude Code
# against the stand-in Anthropic and the stand-in Z.ai, through plan_role with Haskap's
# own tool server. Haiku 5.5's requests carry exactly that entry and Sonnet 5's and the
# GLM Coding Plan's do not; nothing else foreign is in any request, Haskap's tools are
# never deferred, and the call's evidence is Haskap's. A model that calls it is answered
# by Claude Code with "No such tool available", nothing runs, the answer is still taken,
# and the record counts the calls. Only the exact entry is inert: the name in any other
# shape, and every other tool, is foreign; the name among Claude Code's reported tools
# breaks the boundary, as does any non-Haskap tool answered as run (checked on Claude
# Code's stream through Haskap's parser, since the pinned binary cannot be made to do
# either). Scripted answers; nothing here says how a real model behaves.

from __future__ import annotations

import json

import pytest

from harness.subscription import claude_placeholder as ph
from harness.subscription import claude_runtime as cr
from tests.subscriptions.test_claude_runtime import (  # noqa: F401 - fixture by name
    CONFIG,
    world,
)
from tests.support import glm_coding_fixture
from tests.support.claude_standin import (
    needs_claude_code,
    sorted_tools,
)

# The dormant sign-in relay the provider rules keep Haskap from using, lifted
# for stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

glm = glm_coding_fixture.glm
NS = "mcp__haskap__"


# Checks that no GLM Coding Plan request carries the placeholder or any foreign tool.
@pytest.mark.toolchain
@needs_claude_code()
def test_on_the_glm_coding_plan_no_request_carries_it(glm):
    glm.world.queue({"structured": {"ok": True}})
    _, _, out = glm.turn(schema=glm_coding_fixture.SCHEMA)
    assert out.status == "completed" and glm.world.messages
    for m in glm.world.messages:
        got = sorted_tools(m["body"])
        assert got.inert == () and not got.foreign, got


# ------------------------------------------------------------------ only the exact entry

# Returns a copy of the exact placeholder entry with fields changed (None removes one).
def _with(**changes):
    entry = json.loads(json.dumps(ph.ENTRY))
    for k, v in changes.items():
        if v is None:
            entry.pop(k)
        else:
            entry[k] = v
    return entry


# Checks that the placeholder name in any other shape is foreign, not inert.
@pytest.mark.parametrize("entry", [
    _with(description="Loads deferred tools."),
    _with(input_schema={"type": "object", "properties": {"command": {"type": "string"}}}),
    _with(defer_loading=False),
    _with(defer_loading=None),
    _with(cache_control={"type": "ephemeral"}),
    _with(name="DeferredToolPlaceholder2"),
    {"name": ph.NAME},
    ph.NAME,
])
def test_the_name_in_another_shape_is_foreign(entry):
    got = ph.offered([entry])
    assert got.inert == () and len(got.foreign) == 1, got


# Checks how offered sorts a mixed tool list into inert, foreign, Haskap and deferred.
def test_only_the_exact_entry_is_inert_and_every_other_tool_is_foreign():
    tools = [{"name": NS + "terminal", "input_schema": {}}, dict(ph.ENTRY),
             {"name": "StructuredOutput", "input_schema": {}},
             {"name": "Bash", "input_schema": {}}, {"name": "ToolSearch", "input_schema": {}},
             {"name": "mcp__other__tool", "input_schema": {}},
             {"name": NS + "file_editor", "input_schema": {}, "defer_loading": True}]
    got = ph.offered(tools)
    assert got.inert == (ph.NAME,)
    assert got.foreign == ("Bash", "ToolSearch", "mcp__other__tool")
    assert got.haskap == (NS + "terminal", "StructuredOutput", NS + "file_editor")
    assert got.deferred == (NS + "file_editor",)


# ------------------------------------------------------------------ the boundary, from the stream

# Feeds stream events through ClaudeRuntime's event handling.
# Returns: The runtime and the turn state.
def _parse(*events) -> tuple[cr.ClaudeRuntime, cr._Turn]:
    rt = cr.ClaudeRuntime(instructions="R")
    st, out = cr._Turn(), cr.TurnResult()
    for ev in events:
        rt._event(ev, st, out)
    return rt, st


INIT = {"type": "system", "subtype": "init", "session_id": "s", "model": "claude-haiku-5-5",
        "tools": ["StructuredOutput", NS + "terminal"], "mcp_servers": [
            {"name": "haskap", "status": "connected"}], "apiKeySource": "none",
        "claude_code_version": "2.1.296"}


# Returns an assistant tool_use event for name and its tool_result, marked as an error
# when refused.
def _call(name: str, *, refused: bool, text: str = "") -> list[dict]:
    use = {"type": "assistant", "parent_tool_use_id": None, "message": {
        "id": "msg_1", "model": "claude-haiku-5-5", "content": [
            {"type": "tool_use", "id": "toolu_1", "name": name, "input": {}}]}}
    result = {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": text,
         **({"is_error": True} if refused else {})}]}}
    return [use, result]


# Checks that a refused placeholder call is counted, any non-Haskap tool answered as run
# breaks the boundary, and a refused other tool is not counted as the placeholder.
def test_a_refused_call_to_it_is_recorded_and_one_answered_as_run_breaks_the_boundary():
    rt, st = _parse(INIT, *_call(ph.NAME, refused=True,
                                 text=f"<tool_use_error>Error: {ph.REFUSAL}</tool_use_error>"))
    assert not st.boundary_broken and rt.boundary["placeholder_calls"] == 1
    # Claude Code answering it, or any tool that is not Haskap's, as run.
    for name in (ph.NAME, "Bash"):
        rt, st = _parse(INIT, *_call(name, refused=False, text="ran"))
        assert st.boundary_broken and name in st.boundary_detail, name
        assert "placeholder_calls" not in rt.boundary
    # Another tool that is not Haskap's, refused, is not the placeholder.
    rt, st = _parse(INIT, *_call("Bash", refused=True, text="No such tool available: Bash"))
    assert not st.boundary_broken and "placeholder_calls" not in rt.boundary
