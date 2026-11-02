# tests/execution/test_resume_tool_calls.py
# Purpose: Checks how a paused agent call resumes from its own record, by tool: paused after a
#   tool finished it goes on from the recorded result; cut off while a tool ran it is not
#   continued, and the run page says so before anyone resumes.
# Used by: pytest (scripts/run_tests.py collects it).
# A real agent and the SDK's own persistence write each conversation; the model is a scripted
# stand-in whose every request is logged, and a request it is not scripted for fails the test.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.agents import roles as roles_mod
from harness.config import ModelSpec
from harness.models import Role
from tests.support import scripted_model

ROOT = Path(__file__).resolve().parents[2]
MODEL = "anthropic/claude-sonnet-4-6"
# The scripted stand-in answers in-process; the base URL is a loopback address because an
# isolated test process may only name loopback endpoints.
STANDIN = "http://127.0.0.1:9250"


# Response schema for the calls: one string field with a default.
class _Out(BaseModel):
    answer: str = "done"


# Snapshots every file under `root`.
# Returns: relative path -> file bytes, so two snapshots compare equal only if nothing changed.
def tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file()}


# Scripted provider: patches the SDK's litellm completion calls so each request is logged
# (messages and tool names) and pops the next scripted reply ("raise", "text" or a tool call).
# A request with an empty script fails the test. Provides the {"script", "log"} state dict.
@pytest.fixture
def model(monkeypatch):
    import openhands.sdk.llm.llm as llm_mod

    state = {"script": [], "log": []}

    # Logs the request and returns or raises the next scripted reply.
    def reply(**kw):
        state["log"].append({"messages": json.dumps(kw.get("messages") or [], default=str),
                             "tools": [t.get("function", {}).get("name") for t in kw.get("tools")
                                       or [] if isinstance(t, dict)]})
        if not state["script"]:
            raise AssertionError("the provider was asked something already answered")
        kind, value = state["script"].pop(0)
        if kind == "raise":
            raise value
        if kind == "text":
            return scripted_model.text(value)
        return scripted_model.tool_call(kind, value, model=kw.get("model", "m"))

    # Async form of reply for litellm_acompletion.
    async def areply(**kw):
        return reply(**kw)

    monkeypatch.setattr(llm_mod, "litellm_completion", reply)
    monkeypatch.setattr(llm_mod, "litellm_acompletion", areply)
    monkeypatch.setenv("AK", "test-key")
    return state


# Runs one role call through roles_mod.run_role against the scripted stand-in, in the
# workspace tmp_path/ws.
# Inputs: store is the call's resume_dir; replay_from and sink pass through as replay_from
#   and replayed_sink; extra keywords go to run_role.
# Returns: run_role's (answer, conversation) pair.
def call(tmp_path, config, role, message, *, store, replay_from=None, sink=None,
         identity=None, **kw):
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    return asyncio.run(roles_mod.run_role(
        role=role, spec=ModelSpec(model=MODEL, api_key_env="AK", base_url=STANDIN),
        message=message,
        identity=identity, response_schema=_Out, config=config,
        config_path=ROOT / "config/pipeline.yaml", workspace=workspace,
        hook_log=tmp_path / "hooks.jsonl", resume_dir=store, replay_from=replay_from,
        replayed_sink=sink, **kw))


ANSWER = ("finish", {"message": "done", "answer": "recorded"})


# Search backend that records every query it is asked: the side effect a resumed call must
# not repeat. Always returns one fixed hit.
class _Counting:
    name, label, max_cost_usd = "counting", "counting search", 0.0

    # Starts with no queries asked.
    def __init__(self):
        self.asked: list[str] = []

    # Records the query and returns a single "Pagination" hit at no cost.
    def search(self, query, limit=5):
        from harness.research.search import Hit, SearchResult

        self.asked.append(query)
        return SearchResult(query=query, backend=self.name, cost_usd=0.0,
                            hits=(Hit(title="Pagination", url="https://example.test/p",
                                      snippet="a partial last page counts"),))


# Installs the research tools with a _Counting backend, no-op charge and permit callbacks,
# and a reviewer research log; uninstalls them afterwards.
# Provides (install handle, backend).
@pytest.fixture
def research(tmp_path):
    from harness.research import tools as T
    from harness.research.records import ResearchLog

    backend = _Counting()
    handle = T.install(T.ResearchSetup(log=ResearchLog(tmp_path, agent="reviewer"),
                                       charge=lambda usd, detail: None,
                                       permit=lambda tool, usd: None, backend=backend))
    yield handle, backend
    T.uninstall(handle)


# A call paused after its search ran and before it answered resumes from the recorded
# result: the search is not run again, the task is not sent again, the only request is the
# one the pause left unanswered, and the origin store is not modified.
def test_an_unfinished_call_goes_on_from_its_completed_tool_call(model, tmp_path, config,
                                                                  research):
    handle, backend = research
    origin, own = tmp_path / "old" / "conversations", tmp_path / "new" / "conversations"
    model["script"] = [("web_search", {"query": "partial last page"}),
                       ("raise", RuntimeError("usage limit reached"))]
    with pytest.raises(Exception, match="usage limit"):
        call(tmp_path, config, Role.SECURITY_REVIEWER, "review the change", store=origin,
             research=handle)
    assert backend.asked == ["partial last page"]
    before = tree(origin)
    assert roles_mod.continuable(role=Role.SECURITY_REVIEWER, spec=ModelSpec(model=MODEL),
                                 response_schema=_Out, identity="review the change",
                                 config=config, replay_from=origin)

    model["script"] = [ANSWER]
    asked_before = len(model["log"])
    out, _ = call(tmp_path, config, Role.SECURITY_REVIEWER, "review the change", store=own,
                  replay_from=origin, research=handle, continue_origin=True)
    assert out.answer == "recorded"
    assert backend.asked == ["partial last page"], "the completed search ran again"
    [resumed] = model["log"][asked_before:]
    assert "a partial last page counts" in resumed["messages"], "the recorded result is above it"
    assert "has now resumed" in resumed["messages"]
    assert resumed["messages"].count("review the change") == 1, "the task was sent again"
    assert tree(origin) == before


# A call whose record ends at a tool's action (cut off while the tool ran) is not
# continuable, since going on could run the tool twice or skip it; resume_limits reports
# the cut call and says the tool may run again.
def test_a_call_cut_off_while_its_tool_ran_is_not_continued(model, tmp_path, config,
                                                             research):
    handle, _ = research
    origin = tmp_path / "old" / "conversations"
    model["script"] = [("web_search", {"query": "partial last page"}), ANSWER]
    call(tmp_path, config, Role.SECURITY_REVIEWER, "review the change", store=origin,
         research=handle)
    [made] = list(origin.iterdir())
    events = sorted((made / "events").glob("*.json"))
    # Drop everything after the search's action: a run killed while it ran.
    recorded = [json.loads(p.read_text()) for p in events]
    cut = next(i for i, e in enumerate(recorded)
               if e.get("kind") == "ActionEvent" and e.get("tool_name") == "web_search")
    for p in events[cut + 1:]:
        p.unlink()
    # The run page says so, by tool, before anyone resumes.
    from harness.subscription import continuation

    notes = continuation.resume_limits(origin.parent)
    assert notes["cut"] == 1, notes
    assert any("stopped while a tool was running" in t and "may run again" in t
               for t in notes["lines"]), notes["lines"]
    assert not roles_mod.continuable(role=Role.SECURITY_REVIEWER, spec=ModelSpec(model=MODEL),
                                     response_schema=_Out, identity="review the change",
                                     config=config, replay_from=origin)


def test_ask_person_pauses_durably_and_resume_delivers_the_recorded_answer(model, tmp_path, config):
    from harness.record import interruptions, jsonl

    config = config.model_copy(update={"effective_agent_settings": {
        "security_reviewer": {"communication": "handoffs", "interrupts": "asks", "web_search": "off"}}})
    origin, own = tmp_path / "old" / "conversations", tmp_path / "new" / "conversations"
    model["script"] = [("ask_person", {"question": "Continue with the compatible interface?",
                                      "options": ["yes", "no"]})]
    with pytest.raises(interruptions.PersonPaused):
        call(tmp_path, config, Role.SECURITY_REVIEWER, "review the change", store=origin)
    [made] = interruptions.pending(origin.parent)
    assert made["question"] == "Continue with the compatible interface?"
    assert len(model["log"]) == 1
    decided = interruptions.decide(origin.parent, request_id=made["id"],
                                   request_sha256=made["sha256"], action="answered",
                                   key="person-tab", answer="yes")
    jsonl.append(own.parent / "audit.jsonl", {"event": "run_start", "resumed_from": "old"})

    model["script"] = [ANSWER]
    out, _ = call(tmp_path, config, Role.SECURITY_REVIEWER, "review the change", store=own,
                  replay_from=origin, continue_origin=True)
    assert out.answer == "recorded"
    assert len(model["log"]) == 2
    assert "Their decision was: answered. Their answer was: yes" in model["log"][1]["messages"]
    assert model["log"][1]["messages"].count("review the change") == 1
    applied = [r for r in interruptions.history(own.parent) if r["event"] == "person_decision_applied"]
    assert len(applied) == 1 and applied[0]["decision_id"] == decided["decision_id"]
    assert interruptions.decision_for(own.parent, made["conversation_id"]) is None
