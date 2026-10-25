# tests/providers/test_reply_stream.py
# Purpose: Checks the Task Planner's reply streamed as the model writes it,
#   from the decoder to the page.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The turns go through the production path: `harness spec-turn`'s own function
# (cli.cmd_spec_turn), advance, run_traced_role, the SDK with stream=True and
# its token callback, litellm, and the egress proxy, which passes the stream on
# as it arrives. Only the provider is a stand-in, streaming in the documented
# shapes: Kimi Code (tests/support/kimi_standin.py, with reasoning_content) and
# Anthropic Messages (tests/support/stream_standin.py, with thinking blocks).
# The page's side is the real UI server's endpoint, asked with a signed-in
# browser's session. Checked: the reply's text reaches the turn's stream file
# in order while the model is still answering, and the endpoint gives a page
# the text so far; reasoning never reaches either; the finished reply is the
# session's, and the stream says when it is; an attempt the harness did not
# accept is dropped from the draft; a resent request and a reconnecting page
# find the same turn and its draft; a route that does not stream says so.

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import cli
from harness.agents import reply_stream as rs
from harness.agents import roles as roles_mod
from harness.config import ModelSpec, load_config
from harness.decide import spec_session, turn_stream
from harness.models import Role
from harness.runtime import credentials
from harness.runtime import proxy as proxy_mod
from tests.support import kimi_standin, stream_standin

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401
from tests.support.shots import shots_folder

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


# Provides the streaming Anthropic stand-in as the upstream with a key; shuts
# it down afterwards. Function scope.
@pytest.fixture
def anthropic(monkeypatch):
    srv = stream_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", srv.base)
    monkeypatch.setitem(credentials._SECRETS, "ANTHROPIC_API_KEY", "sk-ant-standin-000000000000")
    yield srv
    srv.shutdown()
    srv.server_close()


# Returns finish arguments asking a question with `reply`.
def _finish(reply: str, **fields) -> dict:
    return {"message": "asked", "ready": False, "reply": reply, "ticket": None, **fields}


# Creates a repository with app.py under tmp_path and returns it.
def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    return repo


# Takes one turn on `planner` with its route connected; returns the exit code,
# the session id and the tickets folder.
def _turn(tmp_path: Path, planner: str, *, op_id: str = "turn-0001") -> tuple:
    from tests.support.planner_world import connected

    with pytest.MonkeyPatch.context() as mp:
        connected(mp, planner.split("/")[0])
        return _turn_connected(tmp_path, planner, op_id=op_id)


# Saves a session as the server leaves it when a message starts a turn, then
# runs cli.cmd_spec_turn on it; returns the exit code, session id and tickets
# folder.
def _turn_connected(tmp_path: Path, planner: str, *, op_id: str = "turn-0001") -> tuple:
    repo = _repo(tmp_path)
    tickets = tmp_path / "tickets"
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                    "repo_path": repo})
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="total() is off",
                             repo_path=str(repo),
                             planner={"model": planner, "route": planner.split("/")[0],
                                      # Room for the planner's first request at its
                                      # worst case (its instructions, ~$0.40 on Opus 5).
                                      "allowance_usd": 1.0})
    spec_session.append(s, "human", "total() is off", request_id="req-1")
    spec_session.begin_operation(s, op_id=op_id, request_id="req-1", kind="first")
    spec_session.save(s, tickets)
    ns = argparse.Namespace(session_id=s.session_id, max_turns=3, tickets_root=str(tickets),
                            config=str(CONFIG), _config=config)
    with contextlib.redirect_stderr(io.StringIO()):
        code = cli.cmd_spec_turn(ns)
    return code, s.session_id, tickets


# Returns the turn's stream file lines as dicts.
def _lines(tickets: Path, sid: str, turn: str) -> list[dict]:
    return [json.loads(x) for x in turn_stream.path_for(tickets, sid, turn).read_text().splitlines()]


# On Kimi Code and Anthropic, a turn's stream file is numbered in order: start,
# attempt (streamed), the reply in several deltas, end "answered"; the deltas
# join to the reply, no reasoning or other finish field is written, the
# session's reply is the same, and the streamed request was accounted.
@pytest.mark.parametrize("route", ["kimi-code", "anthropic"])
def test_a_turn_streams_its_reply_in_order_and_never_its_reasoning(route, request, tmp_path):
    if route == "kimi-code":
        srv = request.getfixturevalue("kimi")
        srv.fragment, srv.delay = 9, 0.02
        srv.replies = [{"tool_call": ("finish", _finish(REPLY)), "reasoning": REASONING}]
        planner = "kimi-code/kimi-for-coding"
    else:
        srv = request.getfixturevalue("anthropic")
        srv.fragment, srv.delay = 9, 0.02
        srv.tool, srv.reasoning = ("finish", _finish(REPLY)), REASONING
        planner = "anthropic/claude-opus-5"
    code, sid, tickets = _turn(tmp_path, planner)
    assert code == 0
    lines = _lines(tickets, sid, "turn-0001")
    assert [ln["seq"] for ln in lines] == list(range(1, len(lines) + 1))
    assert all(ln["turn"] == "turn-0001" for ln in lines)
    kinds = [ln["type"] for ln in lines]
    assert kinds[:2] == ["start", "attempt"] and kinds[-1] == "end"
    assert set(kinds[2:-1]) == {"delta"} and len(kinds) - 3 > 2, "written as it came, in pieces"
    assert lines[1]["streamed"] is True and lines[-1]["outcome"] == "answered"
    assert "".join(ln["text"] for ln in lines if ln["type"] == "delta") == REPLY
    raw = turn_stream.path_for(tickets, sid, "turn-0001").read_text()
    assert "PRIVATE" not in raw and "asked" not in raw
    session = spec_session.load(tickets, sid)
    assert session.turns[-1].who == "spec" and session.turns[-1].text == REPLY
    [run_id] = session.run_ids
    [row] = [json.loads(x) for x in (tmp_path / "runs" / run_id / "proxy.jsonl")
             .read_text().splitlines()]
    assert row["usage"] and not row["usage_unknown"], "the streamed request was accounted"


# A first answer whose ticket fails validation is not for the person: the agent
# tries again, the draft starts over (reset), and the session gets the second
# reply.
def test_an_attempt_the_harness_did_not_accept_is_dropped_from_the_draft(kimi, tmp_path):
    bad = {"id": "T-1", "problem": "total() adds one.", "expected_files": [],
           "definition_of_done": "total([1, 2]) returns 3 and the suite passes.",
           "new_files": ["app.py"], "new_symbols": [], "external_names": []}
    kimi.replies = [{"tool_call": ("finish", _finish("Here is your task.", ready=True,
                                                     ticket=bad))},
                    {"tool_call": ("finish", _finish("Which file should change?"))}]
    code, sid, tickets = _turn(tmp_path, "kimi-code/kimi-for-coding")
    assert code == 0
    kinds = [ln["type"] for ln in _lines(tickets, sid, "turn-0001")]
    assert kinds.count("attempt") == 2
    got = turn_stream.read(tickets, sid, "turn-0001")
    assert got["text"] == "Which file should change?" and got["outcome"] == "answered"
    assert turn_stream.read(tickets, sid, "turn-0001", after=3)["reset"] is True
    assert spec_session.load(tickets, sid).turns[-1].text == "Which file should change?"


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

# Provides the real UI server signed in as the owner's browser is, with spec
# turns taken in this process and the Task Planner saved on Kimi Platform;
# yields the base URL, session, state and the Kimi stand-in. Function scope.
@pytest.fixture
def ui(tmp_path, kimi, monkeypatch):
    from harness.runtime import agent_profiles, provider_keys
    from harness.ui import server
    from tests.support.ui_helpers import spec_turns_in_process

    # The conversation runs on the model the person saved for the Task Planner:
    # an API connection (Kimi Platform here), never a plan.
    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    agent_profiles.save("spec", {"route": "kimi", "model": "kimi/kimi-k3"}, [])
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=CONFIG, tickets_root=tmp_path / "tickets",
                       port=0)
    state = srv.RequestHandlerClass.state
    spec_turns_in_process(state)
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


# Polls `fn` every 50 ms until it returns something truthy and returns it;
# raises AssertionError naming `what` after `timeout`.
def _until(fn, what: str, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        got = fn()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


# With the model held part-way through the reply, the page already reads the
# text so far for that turn, a resent request and a reconnecting page find the
# same turn and draft, polling returns only later deltas; then the reply
# finishes, the stream says answered, and the session has it.
def test_a_page_reads_the_draft_while_the_turn_runs_then_the_reply(ui):
    kimi = ui.kimi
    kimi.fragment, kimi.delay = 9, 0.02
    # Held in the middle of the reply: six chunks of reasoning, the call, and
    # the arguments nine characters at a time, the reply from the sixth.
    kimi.gate, kimi.gate_at = threading.Event(), 20
    kimi.replies = [{"tool_call": ("finish", _finish(REPLY)), "reasoning": REASONING}]
    first = {"objective": "total() is off by one", "request_id": "req-open-1",
             "planner": {"model": "kimi/kimi-k3"}}
    status, opened = _call(ui, "/api/session", first)
    assert status == 202, opened
    sid, turn = opened["session_id"], opened["turn"]["id"]
    url = f"/api/session/{sid}/stream?turn={turn}"

    # Returns the stream answer once it has some text, else None.
    def draft():
        _, got = _call(ui, url + "&after=0")
        return got if got["text"] else None

    during = _until(draft, "the first words of the reply")
    assert during["done"] is False and during["streamed"] is True and during["started"]
    assert REPLY.startswith(during["text"]) and len(during["text"]) < len(REPLY)
    assert kimi.gate_opened is None, "the model has not finished: it is still held"
    # A resent request finds the same conversation and turn; a page that
    # reconnects with no turn named gets the current one's draft.
    status, again = _call(ui, "/api/session", first)
    assert status == 200 and again["duplicate"] is True and again["turn"]["id"] == turn
    _, current = _call(ui, f"/api/session/{sid}/stream")
    assert current["turn"] == turn and current["text"].startswith(during["text"])
    # Polling from what it has: only what came after.
    _, later = _call(ui, url + f"&after={during['seq']}")
    assert later["reset"] is False and all(d["seq"] > during["seq"] for d in later["deltas"])

    kimi.gate.set()

    # Returns the stream answer once it is done, else None.
    def finished():
        _, got = _call(ui, url + "&after=0")
        return got if got["done"] else None

    done = finished() or _until(finished, "the end of the turn")
    assert done["outcome"] == "answered" and done["text"] == REPLY
    assert "".join(d["text"] for d in done["deltas"]) == REPLY
    assert "PRIVATE" not in json.dumps(done)
    # Returns the session view once no turn is in flight, else None.
    def settled():
        _, v = _call(ui, f"/api/session/{sid}")
        return v if not v["in_flight"] else None

    view = _until(settled, "the conversation to settle")
    assert view["turns"][-1]["who"] == "spec" and view["turns"][-1]["text"] == REPLY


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


# In Chrome, while the model is held, the working bubble shows the draft and the
# transcript has no reply; when it finishes the saved reply is shown once and
# the draft is gone, with no reasoning shown.
def test_the_page_shows_the_draft_as_it_arrives_and_the_reply_once(ui, tmp_path):
    from tests.support.browser import CHROME

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    from tests.support.browser import Page

    kimi = ui.kimi
    kimi.fragment, kimi.delay = 9, 0.02
    kimi.gate, kimi.gate_at = threading.Event(), 20
    kimi.replies = [{"tool_call": ("finish", _finish(REPLY)), "reasoning": REASONING}]
    status, opened = _call(ui, "/api/session", {"objective": "total() is off by one",
                                                "request_id": "req-page-1",
                                                "planner": {"model": "kimi/kimi-k3"}})
    assert status == 202, opened
    sid = opened["session_id"]
    page = Page(tmp_path / "chrome")
    try:
        from tests.support import signin

        signin.open_signed_in(page, ui.base, session=ui.session)
        page.js(f"await until(() => document.getElementById('input')); location.hash = '#session/{sid}';"
                " return 1")
        during = page.js("const d = await until(() => { const x = document.querySelector('.working-turn .draft');"
                         " return x && !x.hidden && x.textContent.trim() ? x : null; }, 30000);"
                         " return {draft: d.textContent.trim(),"
                         " replies: document.querySelectorAll('[data-part=message][data-who=agent]:not(.working-turn) .txt').length}")

        shots = shots_folder("reply-stream")
        if shots.name:
            shots.mkdir(parents=True, exist_ok=True)
            for wd, ht, tag in ((1280, 800, "desktop"), (390, 844, "mobile")):
                page.size(wd, ht)
                page.shot(shots / f"{tag}-10-conversation-streaming.png")
            page.size(1280, 900)
        kimi.gate.set()
        after = page.js("await until(() => !document.querySelector('.working-turn')"
                        " && document.querySelector('[data-part=message][data-who=agent] .txt'), 30000);"
                        " return {texts: [...document.querySelectorAll('[data-part=message][data-who=agent] .txt')].map(t => t.textContent.trim()),"
                        " drafts: document.querySelectorAll('.draft').length}")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert during["replies"] == 0, "the draft is not in the transcript"
    assert after["texts"][0].startswith(during["draft"][:12]), (during, after)
    assert len(during["draft"]) < len(after["texts"][0]), "the draft was part of the reply"
    assert after["drafts"] == 0 and len(after["texts"]) == 1, after
    assert "PRIVATE" not in during["draft"] and "PRIVATE" not in " ".join(after["texts"])


# The draw polls (poll and pollStream) redraw the open conversation with drawSession, which reaches
# the page parts added after the inline script (page/trash.js trashNote and the rest). They must not
# start until the page has finished parsing those parts, or a tick that fires mid-parse draws a
# conversation and calls a part not defined yet ("trashNote is not defined"). Both timers are started
# in startApp, which runs on DOMContentLoaded, not at the top level.
def test_the_draw_polls_wait_for_the_page_parts(ui, tmp_path):
    from tests.support.browser import CHROME

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    from tests.support import signin
    from tests.support.browser import Page

    # A conversation the page would draw: its planner turn is still running, so a poll that fired too
    # early would take the drawSession path through the page parts.
    status, opened = _call(ui, "/api/session", {"objective": "total() is off by one",
                                                "request_id": "req-early-draw",
                                                "planner": {"model": "kimi/kimi-k3"}})
    assert status == 202, opened
    sid = opened["session_id"]
    page = Page(tmp_path / "chrome")
    try:
        # Before any page script runs, record which interval timers are scheduled while the document
        # is still parsing (readyState 'loading'), by the callback's name.
        page.call("Page.enable")
        page.call("Page.addScriptToEvaluateOnNewDocument", source=(
            "window.__intervalsWhileLoading = [];"
            "const __si = window.setInterval;"
            "window.setInterval = function(fn, ms){"
            "  if (document.readyState === 'loading')"
            "    window.__intervalsWhileLoading.push((fn && fn.name) || '(anonymous)');"
            "  return __si.apply(this, arguments); };"))
        signin.open_signed_in(page, ui.base, session=ui.session)
        page.js(f"await until(() => document.getElementById('input')); location.hash = '#session/{sid}';"
                " await until(() => document.getElementById('thread').textContent); return 1")
        early = page.js("return window.__intervalsWhileLoading")
        assert not page.errors, page.errors
    finally:
        page.close()
    # The one-second time ticker may start during parsing (it touches no page part); the draw polls
    # must not.
    assert "poll" not in early and "pollStream" not in early, early
