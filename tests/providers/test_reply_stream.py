# tests/providers/test_reply_stream.py
# Purpose: Checks the Task Planner's reply streamed as the model writes it,
#   from the decoder to the page.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Checked below the turn: the decoder and the stream file (the reply's text in order while the
# model is still answering, reasoning never in it, an attempt the harness did not accept dropped
# from the draft, a route that does not stream saying so), and the stream endpoint (it needs a
# signed-in browser; a turn that ended without saying so reads as ended). The whole path from `harness
# spec-turn` to the page went with that command and its routes, M13 S5.

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents import reply_stream as rs
from harness.agents import roles as roles_mod
from harness.config import ModelSpec, load_config
from harness.decide import spec_session, turn_stream
from harness.models import Role
from harness.runtime import credentials
from harness.runtime import proxy as proxy_mod
from tests.support import kimi_standin

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
REASONING = "PRIVATE-REASONING: the person has not said which module"
REPLY = ('Which file paginates? I read "src/app.py" \\ and saw total() — the café '
         'example 😀.\nIs it\tthat one?')


# --------------------------------------------------------- the reply decoder

# Yields every way of cutting `text` in two, then the text as single
# characters.
def _cuts(text: str):
    for i in range(len(text) + 1):
        yield [text[:i], text[i:]]
    yield list(text)


# FieldText decodes the top-level "reply" wherever the JSON arguments are cut
# (escapes, \u sequences and surrogate pairs split across pieces), ignoring a
# nested "reply" key and "reply" as another key's value.
@pytest.mark.parametrize("ascii_only", [True, False])
def test_the_reply_is_decoded_wherever_its_arguments_are_cut(ascii_only):
    args = json.dumps({"message": "reply", "ticket": {"reply": "nested, not this"},
                       "ready": False, "reply": REPLY, "notes": "after"},
                      ensure_ascii=ascii_only)
    for pieces in _cuts(args):
        dec = turn_stream.FieldText("reply")
        assert "".join(dec.feed(p) for p in pieces) == REPLY
        assert dec.done


# A non-string reply reads as "", a broken escape or lone surrogate as U+FFFD,
# and an opening "{}" before the real arguments is skipped.
def test_a_reply_that_is_not_a_string_or_a_broken_escape_is_read_safely():
    assert turn_stream.FieldText("reply").feed('{"reply": null, "x": "y"}') == ""
    assert turn_stream.FieldText("reply").feed('{"reply": "a\\ud83db"}') == "a�b"
    assert turn_stream.FieldText("reply").feed('{"reply": "\\ude00!"}') == "�!"
    # A finish call some providers open with "{}" before the real arguments.
    dec = turn_stream.FieldText("reply")
    assert dec.feed("{}") + dec.feed('{"reply": "ok"}') == "ok"


# An inline <think> section is never text, wherever it is cut, while an
# unfinished tag-like ending is kept.
def test_an_inline_thinking_section_is_never_text():
    text = "<think>PRIVATE plan</think>Which file?<thi"
    for pieces in _cuts(text):
        hidden = turn_stream.HiddenSections()
        assert "".join(hidden.feed(p) for p in pieces) + hidden.end() == "Which file?<thi"


# From the chunks only text and finish's reply are kept, a blank line apart:
# never the reasoning, another tool's arguments or another field of finish.
def test_only_what_is_said_to_the_person_is_kept_from_the_chunks(tmp_path):
    w = turn_stream.Writer(tmp_path, "spec-unit", "turn-unit", every=0)
    stream = rs.ReplyStream(w)

    # Returns a stand-in streaming chunk with the given delta fields and finish
    # reason.
    def chunk(finish=None, **delta):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
            content=delta.get("content"), tool_calls=delta.get("tool_calls"),
            reasoning_content=delta.get("reasoning")), finish_reason=finish)])

    # Returns a stand-in tool-call delta list for one call.
    def call(index, args, name=None, cid=None):
        return [SimpleNamespace(index=index, id=cid,
                                function=SimpleNamespace(name=name, arguments=args))]

    stream.attempt(True)
    for c in (chunk(reasoning=REASONING), chunk(content="Let me "), chunk(content="look."),
              chunk(tool_calls=call(0, "", "file_editor", "c1")),
              chunk(tool_calls=call(0, '{"command": "view", "reply": "no"}')),
              chunk(finish="tool_calls"),
              chunk(tool_calls=call(0, "", "finish", "c2")),
              chunk(tool_calls=call(0, '{"message": "SECRET", "reply": "Which')),
              chunk(tool_calls=call(0, ' file?"}')), chunk(finish="tool_calls"),
              "not a chunk"):
        stream(c)
    stream.end("answered")
    stream.close()
    got = turn_stream.read(tmp_path, "spec-unit", "turn-unit")
    assert got["text"] == "Let me look.\n\nWhich file?"
    assert (got["done"], got["outcome"], got["streamed"]) == (True, "answered", True)
    raw = w.path.read_text()
    assert "PRIVATE" not in raw and "SECRET" not in raw and '"no"' not in raw


# When the SDK sends the request again after a broken answer, the second
# answer's text replaces the first's in the draft, the finished answer before
# them stays, and the retry is recorded as an attempt.
def test_an_answer_abandoned_part_way_is_taken_back_out_of_the_draft(tmp_path):
    w = turn_stream.Writer(tmp_path, "spec-unit", "turn-unit", every=0)
    stream = rs.ReplyStream(w)

    # Returns a stand-in chunk of answer `cid` with content or tool-call arguments.
    def chunk(cid, finish=None, content=None, args=None, name=None):
        calls = ([SimpleNamespace(index=0, id="c-" + cid if name else None,
                                  function=SimpleNamespace(name=name, arguments=args))]
                 if args is not None else None)
        return SimpleNamespace(id=cid, choices=[SimpleNamespace(delta=SimpleNamespace(
            role=None, content=content, tool_calls=calls), finish_reason=finish)])

    stream.attempt(True)
    for c in (chunk("a", content="Let me look."), chunk("a", finish="stop"),
              chunk("b", args="", name="finish"), chunk("b", args='{"reply": "Which fi'),
              chunk("b2", args="", name="finish"), chunk("b2", args='{"reply": "Which file?"}'),
              chunk("b2", finish="tool_calls")):
        stream(c)
    stream.close()
    got = turn_stream.read(tmp_path, "spec-unit", "turn-unit")
    assert got["text"] == "Let me look.\n\nWhich file?"
    assert [json.loads(x)["reason"] for x in w.path.read_text().splitlines()
            if json.loads(x)["type"] == "attempt"] == ["", "retry"]


# ------------------------------------------------- a turn, through the product

# Provides the Kimi stand-in as the Kimi Code and Kimi Platform upstreams with
# their keys; shuts it down afterwards. Function scope.
@pytest.fixture
def kimi(monkeypatch):
    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code", srv.base + "/coding/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_CODE_API_KEY", kimi_standin.CODE_KEY)
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    yield srv
    srv.shutdown()


# Creates a repository with app.py under tmp_path and returns it.
def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    return repo


# The OpenAI Responses path cannot stream the reply (it passes on no tool-call
# arguments): the attempt is marked not streamed and no token callback is
# given; Anthropic streams through the egress proxy, and without the proxy
# nothing does.
def test_a_route_that_does_not_stream_says_so_before_its_first_request(tmp_path, config,
                                                                      monkeypatch):
    seen: list[dict] = []

    # Stand-in SDK Conversation that records its arguments and does nothing.
    class _Conversation:
        agent = None
        state = None

        # Records the constructor's keyword arguments.
        def __init__(self, **kw):
            seen.append(kw)

        # Accepts and ignores the message.
        def send_message(self, _m):
            pass

        # Does nothing.
        async def arun(self):
            pass

    monkeypatch.setattr(roles_mod, "Conversation", _Conversation)
    monkeypatch.setattr(roles_mod, "_parse_finish", lambda *_a: None)
    monkeypatch.setattr(roles_mod, "stopped_by_the_sdk", lambda _c: True)
    monkeypatch.setitem(credentials._SECRETS, "OPENAI_API_KEY", "sk-standin")
    monkeypatch.setitem(credentials._SECRETS, "ANTHROPIC_API_KEY", "sk-ant-standin")
    from harness.agents.schemas import SpecOut

    # Runs one Task Planner role on `model`, inside the egress proxy or not;
    # returns what the stream was told and the token callbacks the conversation got.
    def attempt(model: str, proxied: bool):
        told: list[tuple] = []
        stream = SimpleNamespace(attempt=lambda streamed, why="": told.append((streamed, why)))
        spec = ModelSpec(model=model, api_key_env="OPENAI_API_KEY"
                         if model.startswith("openai") else "ANTHROPIC_API_KEY")

        # Runs the role, inside roles' egress when `proxied`.
        async def go():
            ctx = (proxy_mod.egress(runs_root=tmp_path / "runs", run_id="run-x") if proxied
                   else contextlib.nullcontext())
            with ctx:
                await roles_mod.run_role(role=Role.SPEC, spec=spec, message="m",
                                         response_schema=SpecOut, config=config,
                                         config_path=CONFIG, workspace=tmp_path,
                                         reply_stream=stream)
        asyncio.run(go())
        return told, seen[-1].get("token_callbacks")

    assert attempt("openai/gpt-5.6-terra", True) == ([(False, "responses_api")], None)
    told, callbacks = attempt("anthropic/claude-opus-5", True)
    assert told == [(True, "")] and len(callbacks) == 1
    assert attempt("anthropic/claude-opus-5", False) == ([(False, "route")], None)


# ------------------------------------------------------------- the page's side

# Provides the real UI server signed in as the owner's browser is, with the Task Planner
# saved on Kimi Platform;
# yields the base URL, session, state and the Kimi stand-in. Function scope.
@pytest.fixture
def ui(tmp_path, kimi, monkeypatch):
    from harness.runtime import agent_profiles, provider_keys
    from harness.ui import server

    # The conversation runs on the model the person saved for the Task Planner:
    # an API connection (Kimi Platform here), never a plan.
    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    agent_profiles.save("spec", {"route": "kimi", "model": "kimi/kimi-k3"}, [])
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=CONFIG, tickets_root=tmp_path / "tickets",
                       port=0)
    state = srv.RequestHandlerClass.state
    state.target_override = _repo(tmp_path)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    from tests.support import signin

    session = signin.owner_session(base)
    yield SimpleNamespace(base=base, session=session, state=state, kimi=kimi)
    srv.shutdown()
    srv.server_close()


# Calls the UI's API (GET, or POST with `body`), with the session unless
# signed_in=False; returns (status, JSON answer).
def _call(ui, path: str, body: dict | None = None, *, signed_in: bool = True):
    req = urllib.request.Request(ui.base + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if signed_in:
        req.add_header("X-Haskap-Session", ui.session)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


# The stream endpoint needs a signed-in browser (401), answers 404 for an
# unknown session and 400 for a malformed "after".
def test_the_stream_needs_a_signed_in_browser_like_every_other_read(ui):
    status, body = _call(ui, "/api/session/spec-000000000000/stream", signed_in=False)
    assert status == 401 and body["locked"] is True
    assert _call(ui, "/api/session/spec-000000000000/stream")[0] == 404
    assert _call(ui, "/api/session/spec-000000000000/stream?after=x")[0] == 400


# A turn whose process was killed (no end line) reads as over with its
# recorded outcome and draft; once a new turn starts, the old one reads as
# ended and the new one as started and not yet streamed.
def test_a_turn_that_ended_without_saying_so_reads_as_ended(ui):
    tickets = ui.state.tickets_root
    s = spec_session.Session(session_id="spec-killed00001", objective="o")
    spec_session.append(s, "human", "o", request_id="r")
    spec_session.begin_operation(s, op_id="turn-killed", request_id="r", kind="first")
    spec_session.end_operation(s, "failed", error="the Task Planner took too long")
    spec_session.save(s, tickets)
    w = turn_stream.Writer(tickets, s.session_id, "turn-killed", every=0)
    w.attempt(True)
    w.delta("Which fi")
    w.close()
    _, got = _call(ui, f"/api/session/{s.session_id}/stream")
    assert (got["turn"], got["text"], got["done"], got["outcome"]) == (
        "turn-killed", "Which fi", True, "failed")
    # A turn that is no longer the current one is over too, and a new turn's
    # file replaces the old one.
    spec_session.begin_operation(s, op_id="turn-next", request_id="r2", kind="retry")
    spec_session.save(s, tickets)
    turn_stream.Writer(tickets, s.session_id, "turn-next").close()
    _, old = _call(ui, f"/api/session/{s.session_id}/stream?turn=turn-killed")
    assert old["done"] is True and old["outcome"] == "ended" and old["started"] is False
    _, new = _call(ui, f"/api/session/{s.session_id}/stream")
    assert new["turn"] == "turn-next" and new["started"] and not new["done"]
    assert new["streamed"] is False, "no attempt has said it streams yet"


