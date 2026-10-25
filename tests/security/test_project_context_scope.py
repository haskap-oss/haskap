# tests/security/test_project_context_scope.py
# Purpose: Checks the record service's project_context operation: only a conversation turn may ask, the conversation is the command's own (never one the request names), tool calls are limited per command, failures answer an error, and the context modules import no provider or network code.
# Used by: pytest (scripts/run_tests.py collects it).
# The service runs in this process (harness.runtime.record_scope.View and Service on the
# test's own tickets folder); the retrieval functions are stand-ins that record what they were
# asked, so these checks are about who may ask and for what, not about ranking
# (tests/context/test_project_retrieval.py). Every record is synthetic and isolated.

from __future__ import annotations

import ast
import json
import shutil
import socket
import tempfile
from pathlib import Path

import pytest

from harness.context import project_context as pc
from harness.decide import spec_session
from harness.runtime import record_scope

ROOT = Path(__file__).resolve().parents[2]


# A tickets folder with two saved conversations, "spec-mine" and "spec-other".
@pytest.fixture
def world(tmp_path):
    tickets = tmp_path / "tickets"
    for sid, words in (("spec-mine", "Add a CSV export"), ("spec-other", "Secret plans")):
        s = spec_session.Session(session_id=sid, objective=words)
        spec_session.append(s, "human", words)
        spec_session.save(s, tickets)
    runs = tmp_path / "runs"
    runs.mkdir()
    return {"tickets": tickets, "runs": runs}


# Returns: A View for command on world's folder (the conversation spec-mine, writable when
#   writable), with the run folders given to with_service.
def _view(world, command="spec-turn", *, writable=True, sid="spec-mine"):
    scope = record_scope.build(command, tickets_root=world["tickets"], runs_root=world["runs"],
                               run_id="run-turn1", session_id=sid, writable=writable)
    view = record_scope.View(scope)
    record_scope.with_service(view, roots=[("live", world["runs"])])
    return view


# Stand-ins for pack, search and detail that record their conversation and answer a fixed item.
@pytest.fixture
def asked(monkeypatch):
    calls = []

    def pack(root, roots, session, **kw):
        calls.append(("pack", session.session_id, kw))
        return {"v": 1, "state": "supplied", "items": [{"ref": "Kaaaaaa", "key": "s:spec-x:goal"}]}

    def search(root, roots, sid, query, **kw):
        calls.append(("search", sid, query))
        return {"items": [{"ref": "Kbbbbbb", "key": "s:spec-y:goal"}]}

    def detail(root, roots, sid, ref, **kw):
        calls.append(("read", sid, ref, kw.get("keys")))
        return {"item": {"ref": ref, "key": "k"}, "related": []}
    monkeypatch.setattr(pc, "pack", pack)
    monkeypatch.setattr(pc, "search", search)
    monkeypatch.setattr(pc, "detail", detail)
    return calls


# A command that is not a conversation turn (a run, the checks) and a turn whose conversation
# is not writable are refused, and each refusal is recorded in the command's refusal log.
def test_only_a_conversation_turn_may_ask_and_a_refusal_is_recorded(world, asked):
    for command, writable in (("run", False), ("preflight", False), ("spec-turn", False)):
        view = _view(world, command, writable=writable)
        svc = record_scope.Service.__new__(record_scope.Service)
        svc.key, svc.view = "k", view
        out = svc.answer({"key": "k", "op": "project_context", "mode": "pack"})
        assert out["error"].startswith("refused"), (command, out)
        rows = record_scope.refusals(world["runs"] / "run-turn1")
        assert rows and rows[-1]["id"] == "project_context" and rows[-1]["command"] == command
        view.close()
    assert asked == []
    view = _view(world)
    svc = record_scope.Service.__new__(record_scope.Service)
    svc.key, svc.view = "k", view
    assert svc.answer({"key": "wrong", "op": "project_context", "mode": "pack"})["error"]
    assert asked == []
    view.close()


# The conversation is the command's own whatever the request names: a session id, a project id
# or another conversation's scope in the request change nothing.
def test_the_conversation_comes_from_the_scope_never_the_request(world, asked):
    view = _view(world)
    msg = {"mode": "pack", "session_id": "spec-other", "project_id": "prj-0123456789",
           "scope": {"sessions": ["spec-other"]}, "chain": [{"route": "r", "model": "m"}],
           "transcript_chars": "12", "exclude_runs": ["run-a", 5], "query": "csv"}
    view.project_context(msg)
    view.project_context({**msg, "mode": "search"})
    view.project_context({**msg, "mode": "read", "ref": "Kaaaaaa"})
    assert [c[1] for c in asked] == ["spec-mine"] * 3
    kw = asked[0][2]
    assert kw["exclude_runs"] == ["run-a"] and kw["transcript_chars"] == 12
    assert kw["chain"] == [{"route": "r", "model": "m"}]
    # A reference given earlier resolves through the view's own record of it.
    assert asked[2][3] == {"Kaaaaaa": "s:spec-x:goal", "Kbbbbbb": "s:spec-y:goal"}
    view.close()


# At most MAX_TOOL_CALLS_PER_COMMAND search and read calls and MAX_PACKS_PER_COMMAND packs per
# command; each answer says how many calls are left.
def test_tool_calls_are_limited_per_command(world, asked):
    view = _view(world)
    lefts = [view.project_context({"mode": "search", "query": "csv"})["calls_left"]
             for _ in range(record_scope.MAX_TOOL_CALLS_PER_COMMAND)]
    assert lefts == list(range(record_scope.MAX_TOOL_CALLS_PER_COMMAND - 1, -1, -1))
    assert view.project_context({"mode": "read", "ref": "Kaaaaaa"}) == {"error": "limit",
                                                                         "calls_left": 0}
    for _ in range(record_scope.MAX_PACKS_PER_COMMAND):
        assert view.project_context({"mode": "pack"})["state"] == "supplied"
    assert view.project_context({"mode": "pack"}) == {"error": "limit"}
    assert view.project_context({"mode": "other"})["error"]
    assert len(asked) == record_scope.MAX_TOOL_CALLS_PER_COMMAND \
        + record_scope.MAX_PACKS_PER_COMMAND
    view.close()


# A failure inside retrieval answers an error (the turn goes on without project context); the
# client returns None outside a scoped sandbox, an error inside one with no service, and the
# service's answer over its socket with the key.
def test_failures_answer_an_error_and_the_client_uses_the_socket(world, asked, monkeypatch):
    view = _view(world)

    def broken(*a, **k):
        raise RuntimeError("index exploded")
    monkeypatch.setattr(pc, "search", broken)
    assert view.project_context({"mode": "search", "query": "x"})["error"].startswith(
        "project context is not available")
    monkeypatch.delenv(record_scope.ENV, raising=False)
    monkeypatch.delenv(record_scope.SOCKET_ENV, raising=False)
    assert record_scope.project_context({"mode": "pack"}) is None
    monkeypatch.setenv(record_scope.ENV, view.scope.to_env())
    assert "no record service" in record_scope.project_context({"mode": "pack"})["error"]
    d = Path(tempfile.mkdtemp(prefix="hpc", dir="/tmp"))
    try:
        svc = record_scope.Service(d / "r.sock", "the-key", view)
        monkeypatch.setenv(record_scope.SOCKET_ENV, str(d / "r.sock"))
        monkeypatch.setenv(record_scope.KEY_ENV, "the-key")
        out = record_scope.project_context({"mode": "pack", "op": "promote"})
        assert out["state"] == "supplied" and asked[-1][1] == "spec-mine"
        monkeypatch.setenv(record_scope.KEY_ENV, "not-the-key")
        assert record_scope.project_context({"mode": "pack"})["error"].startswith("refused")
        svc.stop()
    finally:
        shutil.rmtree(d, ignore_errors=True)
    view.close()


# The modules that index, retrieve and keep project knowledge import nothing that can reach a
# provider or the network, and retrieval with every socket connection refused still answers.
def test_context_modules_import_no_provider_or_network_code(world, monkeypatch):
    banned = ("harness.providers", "harness.subscription", "harness.agents", "harness.research",
              "litellm", "anthropic", "openai", "httpx", "requests", "urllib", "http",
              "socket", "aiohttp", "harness.github.client", "harness.github.auth",
              "harness.github.publish", "harness.github.remote", "harness.github.clones")
    files = [ROOT / "harness/context/project_context.py",
             ROOT / "harness/decide/project_knowledge.py"]
    files += [p for p in (ROOT / "harness/context").glob("project_*.py")
              if p.name not in ("project_context_tool.py",) and p not in files]
    for f in files:
        for node in ast.walk(ast.parse(f.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
            for n in names:
                assert not n.startswith(banned), f"{f.name} imports {n}"

    def refuse(*a, **k):
        raise AssertionError("project context opened a network connection")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    s = spec_session.load(world["tickets"], "spec-mine")
    out = pc.pack(world["tickets"], [("live", world["runs"])], s, chain=[],
                  transcript_chars=10)
    assert out["state"] in ("off", "none", "unavailable") and out["why"] == "ungrouped"
    assert json.dumps(out)
