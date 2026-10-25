# tests/context/test_run_records.py
# Purpose: Checks that the run_records tool (harness/context/records_tool.py) reads this
#   run's records and its lineage's and nothing else, redacts what it shows, and is offered
#   to agents with a records handle and served over MCP to plan runtimes.
# Used by: pytest (scripts/run_tests.py collects it).
# The runs root is synthetic: run-origin (the run continued), run-now (resumed from it; its
#   run_start names it) and run-other (unrelated). The agent side uses the SDK tool from
#   roles.build_agent and the same tool served by tool_server.

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.context import records_tool as rt
from harness.models import Role
from harness.record import events

SECRET = "sk-ant-api03-" + "Q" * 40
PROXY_SECRET = "PROXY-LOG-ONLY-7f3c"


# Writes text to path, creating its parent directories.
def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


# Returns: audit log text for run_id: a run_start (with resumed_from), a context_usage
#   record and an undeclared event.
def _audit(run_id: str, resumed_from: str = "") -> str:
    start = {"ts": "2026-10-13T08:00:00Z", "run_id": run_id, "event": "run_start",
             "resumed_from": resumed_from}
    usage = events.ContextUsage(ticket_id="T-1", agent="builder-a", role=Role.BUILDER,
                                conversation_id="c1", runtime="codex", measured_by="runtime",
                                last_input_tokens=9000, context_window=258400,
                                window_source="runtime", supplied_chars=4000)
    junk = {"ts": "2026-10-13T08:00:02Z", "run_id": run_id, "event": "made_up", "secret": "x"}
    return "\n".join(json.dumps(x) for x in (start, usage.to_record(run_id), junk)) + "\n"


# Per test: the synthetic runs root, with run-now's state, measurements, protected copy,
#   research and request logs, spans, checkpoints and a conversation plan, and symbolic
#   links that point at another run, at the request log and out of the root.
@pytest.fixture
def runs(tmp_path) -> Path:
    root = tmp_path / "runs"
    origin, now, other = root / "run-origin", root / "run-now", root / "run-other"
    _write(origin / "audit.jsonl", _audit("run-origin"))
    _write(origin / "state" / "v000001.json", json.dumps({"version": 1, "goal": {"title": "ORIGIN-GOAL"}}))
    _write(now / "audit.jsonl", _audit("run-now", resumed_from="run-origin"))
    _write(now / "state" / "v000002.json", json.dumps(
        {"version": 2, "goal": {"title": "NOW-GOAL"},
         "constraints": [{"id": "C1", "text": "no third-party dependencies"}],
         "note": f"api_key = '{SECRET}'"}, indent=1))
    _write(now / "loop" / "measurements" / "m1" / "metrics.json", json.dumps({"seconds": 0.012}))
    _write(now / "loop" / "protected" / ("a" * 64), "evaluator source")
    _write(now / "research.jsonl", json.dumps({"kind": "source", "id": "s1", "url": "https://e.org"}) + "\n")
    _write(now / "proxy.jsonl", json.dumps({"auth": PROXY_SECRET}) + "\n")
    _write(now / "requests.jsonl", json.dumps({"auth": PROXY_SECRET}) + "\n")
    # Not on the allow-list (a span holds every prompt, the checkpoint the budget).
    _write(now / "spans.jsonl", json.dumps({"prompt": PROXY_SECRET}) + "\n")
    _write(now / "checkpoints" / "1.json", json.dumps({"spent": PROXY_SECRET}))
    _write(now / "conversations" / "k1" / "plan.json", json.dumps(
        {"role": "builder", "model": "gpt", "provider": "openai", "status": "answered",
         "answer": "{\"implemented\": true}", "items": [{"tool": "terminal", "result": PROXY_SECRET}],
         "runtime": {"token": PROXY_SECRET}}))
    _write(other / "audit.jsonl", _audit("run-other"))
    _write(other / "state" / "v000001.json", json.dumps({"goal": {"title": "OTHER-RUN-GOAL"}}))
    # Escapes by link: to another run, to the run's own request log, out of the root.
    os.symlink(other / "state" / "v000001.json", now / "state" / "v000099.json")
    os.symlink(now / "proxy.jsonl", now / "loop" / "proxy-copy.jsonl")
    (now / "completeness").mkdir()
    os.symlink("/etc/hostname", now / "completeness" / "host")
    os.symlink(other / "state", now / "state" / "elsewhere")
    return root


# Returns: the records scope of run-now.
def scope(runs: Path) -> rt.Scope:
    return rt.Scope.of(runs / "run-now", runs)


# Returns: the text of a tool result.
# Errors: Raises AssertionError when the result is an error.
def ok(text_error: tuple[str, bool]) -> str:
    text, error = text_error
    assert not error, text
    return text


# Returns: the text of a tool result.
# Errors: Raises AssertionError unless the result is an error starting with "Refused".
def refused(text_error: tuple[str, bool]) -> str:
    text, error = text_error
    assert error and text.startswith("Refused"), text
    return text


# Checks that the scope covers run-now and run-origin, that read, list and find work across
#   both, and that protected copies are readable by digest but not listed.
def test_reads_its_own_run_and_its_lineage(runs):
    s = scope(runs)
    assert s.runs() == ["run-now", "run-origin"]
    own = ok(rt.run(s, "read", ref="rec:state/v000002.json#/goal/title"))
    assert "NOW-GOAL" in own
    origin = ok(rt.run(s, "read", ref="rec:run-origin/state/v000001.json"))
    assert "ORIGIN-GOAL" in origin
    listed = ok(rt.run(s, "list"))
    assert "rec:state/v000002.json" in listed and "rec:run-origin/state/v000001.json" in listed
    assert "rec:loop/measurements/m1/metrics.json" in listed
    # The protected copies are read by digest, never listed.
    assert "protected" not in listed
    assert "evaluator source" in ok(rt.run(s, "read", ref="rec:loop/protected/" + "a" * 64))
    hits = ok(rt.run(s, "find", text="GOAL"))
    assert "rec:state/v000002.json#L" in hits and "rec:run-origin/state/v000001.json#L1" in hits


# Checks that reads of another run, request and proxy logs, spans, checkpoints, the
#   heartbeat, path traversal and link escapes are refused, not listed, and not found by
#   find.
def test_refuses_another_run_request_logs_and_link_escapes(runs):
    s = scope(runs)
    for ref in ("rec:run-other/state/v000001.json", "rec:proxy.jsonl", "rec:requests.jsonl",
                "rec:../run-other/state/v000001.json", "/etc/hostname", "rec:state/v000099.json",
                "rec:loop/proxy-copy.jsonl", "rec:completeness/host",
                "rec:state/elsewhere/v000001.json", "rec:conversations/k1/../../proxy.jsonl",
                "rec:heartbeat.json", "rec:loop/protected", "rec:spans.jsonl",
                "rec:checkpoints/1.json"):
        refused(rt.run(s, "read", ref=ref))
    listed = ok(rt.run(s, "list"))
    assert "run-other" not in listed and "proxy" not in listed and "requests" not in listed
    assert "v000099" not in listed and "host" not in listed and "elsewhere" not in listed
    assert "spans" not in listed and "checkpoints" not in listed
    # Nothing behind a refused record is found either.
    for text in ("OTHER-RUN-GOAL", PROXY_SECRET):
        assert ok(rt.run(s, "find", text=text)).endswith("does not occur in the readable records.")


# Checks that a key in state is redacted, audit lines show only declared events, a
#   conversation plan shows only its declared fields, and long records are paged.
def test_output_is_redacted_and_records_are_shown_as_declared(runs):
    s = scope(runs)
    state = ok(rt.run(s, "read", ref="rec:state/v000002.json"))
    assert SECRET not in state and "C1" in state
    audit = ok(rt.run(s, "read", ref="rec:audit.jsonl"))
    lines = audit.splitlines()[1:]
    assert any('"event": "context_usage"' in x and '"last_input_tokens": 9000' in x for x in lines)
    # A line that is not a declared event shows nothing of itself.
    assert '"made_up"' not in audit and "(not a declared event)" in audit
    plan = json.loads(ok(rt.run(s, "read", ref="rec:conversations/k1/plan.json")).split("\n", 1)[1])
    assert plan == {"role": "builder", "model": "gpt", "provider": "openai", "status": "answered",
                    "answer": "{\"implemented\": true}"}
    page = ok(rt.run(s, "read", ref="rec:state/v000002.json", limit=40))
    assert "more: read again with offset=40" in page


# Minimal response schema (pydantic model) for the agents built here.
class _Out(BaseModel):
    answer: str = ""


# Checks that an agent built with a records handle serves run_records over the MCP tool
#   server (its own run readable, another run refused), and that one built without a handle
#   has no such tool.
def test_the_tool_as_an_agent_has_it_and_as_a_plan_runtime_is_served_it(runs, tmp_path):
    from openhands.sdk import Conversation

    from harness.agents import roles
    from harness.config import ModelSpec
    from harness.subscription.plan_role import _placeholder_llm
    from harness.subscription.tool_server import ToolServer
    from tests.support import testroot

    handle = rt.register(runs / "run-now", runs)
    ws = tmp_path / "ws"
    ws.mkdir()
    agent = roles.build_agent(role=Role.HELPER, spec=ModelSpec(model="openai/gpt-5.6-terra",
                                                              api_key_env="OPENAI_API_KEY"),
                              response_schema=_Out, usage_id="t", llm=_placeholder_llm(),
                              permissions="reader", records=handle,
                              sandbox_root=ws, confined=([], tmp_path / "scratch"))
    without = roles.build_agent(role=Role.HELPER, spec=ModelSpec(model="openai/gpt-5.6-terra",
                                                                api_key_env="OPENAI_API_KEY"),
                                response_schema=_Out, usage_id="t", llm=_placeholder_llm(),
                                permissions="reader", sandbox_root=ws,
                                confined=([], tmp_path / "scratch"))
    conv = Conversation(agent=agent, workspace=str(ws), max_iteration_per_run=1,
                        stuck_detection=False)
    bare = Conversation(agent=without, workspace=str(ws), max_iteration_per_run=1,
                        stuck_detection=False)
    server = ToolServer(conv, socket_path=testroot.tools_socket())
    try:
        assert "run_records" in {t["name"] for t in server.listing()}
        got = server.call("run_records", {"command": "read", "ref": "rec:state/v000002.json"})
        assert not got["isError"] and "NOW-GOAL" in got["content"][0]["text"]
        other = server.call("run_records", {"command": "read",
                                            "ref": "rec:run-other/state/v000001.json"})
        assert other["isError"] and "OTHER-RUN-GOAL" not in other["content"][0]["text"]
    finally:
        server.close()
    bare._ensure_agent_ready()
    assert "run_records" not in bare.agent.tools_map


# Checks that an event log holding a run_records action reads back; the SDK refuses to read
#   events of a class defined inside a function, so the action class must be module-level.
def test_a_conversation_with_a_run_records_call_reads_back(tmp_path):
    import json as _json

    from openhands.sdk.conversation import EventLog
    from openhands.sdk.event import ActionEvent
    from openhands.sdk.io import LocalFileStore
    from openhands.sdk.llm.message import MessageToolCall, TextContent

    args = {"command": "read", "ref": "rec:state/v000001.json"}
    log = EventLog(LocalFileStore(str(tmp_path / "conv")))
    log.append(ActionEvent(thought=[TextContent(text="")], tool_name="run_records",
                           tool_call_id="c1", action=rt.HaskapRunRecordsAction(**args),
                           tool_call=MessageToolCall(id="c1", name="run_records",
                                                     arguments=_json.dumps(args),
                                                     origin="completion"),
                           llm_response_id="r1"))
    [ev] = list(EventLog(LocalFileStore(str(tmp_path / "conv"))))
    assert ev.action.ref == "rec:state/v000001.json"
