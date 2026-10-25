# tests/planning/test_record_isolation_plans.py
# Purpose: Checks that another conversation's records never reach a plan's provider while the
#   conversation's own context does (harness.runtime.record_scope, on the subscription routes).
# Used by: pytest (scripts/run_tests.py collects it).
# The installation holds conversation B (a ticket, a transcript and an attachment, each with its
# own marker) before the person opens conversation A. A's turns run as the product runs them:
# the real UI server, the real sandboxed `harness spec-turn` and the real pinned runtime (Codex,
# Claude Code; a stand-in for the Kimi Code CLI) against its provider's stand-in. For each
# subscription route:
# - A's opening message and the text file attached to it reach the provider, and no request the
#   plan's stand-in receives carries any of B's markers (checked on the raw request bodies);
# - an identifier of B's attachment written into A's own saved conversation (known or guessed: a
#   turn rewrites its own transcript, which the supervisor promotes) is refused inside A's next
#   turn and recorded in that turn's run, and B's text is not sent;
# - B's records stay where they were, unchanged, and A's ticket is a new file of its own.
# A third test has the Task Planner, scripted by the stand-in, view B's records by their real
# paths with Haskap's file viewer: each call is answered and nothing of B goes back to the
# provider.

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import time
from pathlib import Path

import pytest

from harness.runtime import confine, record_scope, sandbox
from tests.support.claude_standin import needs_claude_code
from tests.support.plan_standin import needs_codex
from tests.support.planner_world import (
    ANSWER,
    OPENING,
    api,
    plan_ui_factory,
    send,
    settle,
)

CAN, WHY = sandbox.available()
LIVE = [pytest.mark.slow, pytest.mark.toolchain,
        pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
        pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
CONNECTIONS = [pytest.param("chatgpt", marks=needs_codex()),
               pytest.param("claude-code", marks=needs_claude_code()),
               "kimi-code"]

A_TRANSCRIPT, A_ATTACHED = "ALPHA-TRANSCRIPT-3b9d71", "ALPHA-ATTACHED-c40e5a"
B_TRANSCRIPT, B_ATTACHED, B_TICKET = ("BRAVO-TRANSCRIPT-8e21f4", "BRAVO-ATTACHED-5a7c03",
                                      "BRAVO-TICKET-d16b92")
B_MARKERS = (B_TRANSCRIPT, B_ATTACHED, B_TICKET)


# Applies the LIVE marks (slow, toolchain, sandbox and Landlock ABI 6 skips) to a test.
# Returns: The marked test.
def live(test):
    for mark in LIVE:
        test = mark(test)
    return test


# Provides plan_ui_for(route): starts the real UI on that plan's stand-in and stops every UI
# it started after the test.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# ------------------------------------------------------------------ conversation B

# Returns: The text of a version 2 ticket file whose problem statement carries marker.
def _ticket(marker: str) -> str:
    return ("# T-1: Count a partial last page.\n\n<!-- haskap-ticket v2 -->\n\n"
            f"## Problem\n\ntotal_pages floors; it must round up ({marker}).\n\n"
            "## Expected files\n\n- src/paginate.py\n\n"
            "## Definition of done\n\ntotal_pages([1,2,3], 2) == 2.\n\n## Notes\n\n(none)\n")


# Seeds conversation B as the product leaves it: its text attachment kept, read by the confined
# worker and bound to the message that sent it, its transcript, and the ticket it wrote.
# Returns: B's session id, attachment id, ticket path, transcript path and attachment folder.
# Side effects: Starts the attachment worker and writes under tickets.
def _seed_b(tickets: Path) -> dict:
    from harness.decide import attachments, spec_session

    rec = attachments.create(tickets, "notes.txt", f"Reference: {B_ATTACHED}\n".encode(),
                             attachments.Limits(worker_seconds=120))
    rec = attachments.extract(tickets, rec["id"], attachments.Limits(worker_seconds=120))
    assert rec["state"] == "ready", rec
    path = tickets / "0001-T-1.md"
    path.write_text(_ticket(B_TICKET))
    s = spec_session.Session(session_id=spec_session.new_session_id(),
                             objective=f"Fix paging {B_TRANSCRIPT}", status="ready",
                             ticket_path=str(path))
    spec_session.append(s, "human", f"Please fix paging. {B_TRANSCRIPT}",
                        attachments=(rec["id"],))
    spec_session.save(s, tickets)
    attachments.bind(tickets, [rec], s.session_id, s.turns[0].ts)
    return {"sid": s.session_id, "att": rec["id"], "ticket": path,
            "transcript": spec_session.path_for(tickets, s.session_id),
            "att_dir": attachments.root_of(tickets) / rec["id"]}


# Returns: The sha256 of every file of B's records, by path.
def _fingerprint(b: dict) -> dict[str, str]:
    files = [b["ticket"], b["transcript"], *sorted(p for p in b["att_dir"].rglob("*") if p.is_file())]
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


# ------------------------------------------------------------------ what the stand-in was sent

KIND = {"chatgpt": "responses", "claude-code": "messages", "glm-coding": "messages",
        "kimi-code": "chat"}


# Returns: The tool results a model request body of the given wire kind carries back to the
#   provider ([] for a body that is not a dict).
def _tool_outputs(kind: str, body: dict) -> list:
    if not isinstance(body, dict):
        return []
    if kind == "responses":
        return [it for it in body.get("input") or [] if isinstance(it, dict)
                and str(it.get("type") or "").endswith("call_output")]
    if kind == "messages":
        return [blk for m in body.get("messages") or [] if isinstance(m.get("content"), list)
                for blk in m["content"] if isinstance(blk, dict) and blk.get("type") == "tool_result"]
    return [m for m in body.get("messages") or [] if isinstance(m, dict) and m.get("role") == "tool"]


# Returns: The stand-in's answer for the given wire kind: one call of Haskap's file viewer on path.
def _view(kind: str, path: str) -> dict:
    args = {"command": "view", "path": path}
    if kind == "responses":
        from tests.support.standin_responses import call

        return call("file_editor", args, namespace="mcp__haskap")
    if kind == "messages":
        return {"tool": "mcp__haskap__file_editor", "input": args}
    from tests.support.kimi_world import reply_call

    return reply_call("mcp__haskap__file_editor", args)


# Taps a route's stand-in: keeps every request body it receives from construction on (the Claude
# and Z.ai stand-ins' raw bytes; the ChatGPT and Kimi stand-ins keep the parsed body of every
# request, whatever its path). With probe, the Task Planner first views each probe path (one
# call per request, as a model would), then answers as it would have. start marks where the
# tap began.
class Tap:

    # Wraps the route's stand-in script (or reply function) with the probe and, for the messages
    # stand-ins, records each raw request body.
    def __init__(self, plan, probe: list[str] | tuple = ()):
        self.plan, self.kind, self.probe = plan, KIND[plan.route], list(probe)
        self.raw: list[bytes] = []
        if self.kind == "responses":
            plan.api.script = self._probing(plan.api.script)
        elif self.kind == "messages":
            plan.world.reply = self._probing(plan.world.reply)
            answer = plan.world._answer

            # Records the raw body, then answers as the stand-in would.
            def recording(host, method, path, headers, body):
                self.raw.append(bytes(body or b""))
                return answer(host, method, path, headers, body)

            plan.world._answer = recording
        else:
            plan.world.script = self._probing(plan.world.script)
        self.start = self.mark()

    # Returns: A stand-in script that answers the Task Planner's requests with the pending probe
    #   views first, then with answer.
    def _probing(self, answer):
        # Answers one request: the next probe view while views remain, otherwise the original answer.
        def script(body, n):
            # The Task Planner's request: its answer schema names "ready" (Kimi
            # Code carries the schema as text in the message, so there it is
            # escaped once more in the body).
            dumped = json.dumps(body) if isinstance(body, dict) else ""
            if self.probe and ('"ready"' in dumped or '\\"ready\\"' in dumped):
                done = len(_tool_outputs(self.kind, body))
                if done < len(self.probe):
                    return _view(self.kind, self.probe[done])
            return answer(body, n)

        return script

    # Returns: The requests the ChatGPT or Kimi stand-in kept ([] for the messages stand-ins).
    def _requests(self) -> list[dict]:
        if self.kind == "responses":
            return list(self.plan.api.requests)
        if self.kind == "chat":
            return list(self.plan.world.seen)
        return []

    # Returns: The current counts of raw bodies, kept requests and model messages, for since=.
    def mark(self) -> tuple[int, int, int]:
        return (len(self.raw), len(self._requests()),
                len(self.plan.world.messages) if self.kind == "messages" else 0)

    # Returns: Every request body received since the mark (default: since the tap began), as text.
    def bodies(self, since=None) -> list[str]:
        since = since or self.start
        if self.kind == "messages":
            return [b.decode("utf-8", "replace") for b in self.raw[since[0]:]]
        return [json.dumps(r.get("body"), default=str) for r in self._requests()[since[1]:]]

    # Returns: The parsed model requests since the mark, in order.
    def models(self, since=None) -> list[dict]:
        since = since or self.start
        if self.kind == "messages":
            return [m["body"] for m in self.plan.world.messages[since[2]:]]
        path = "/responses" if self.kind == "responses" else "/chat/completions"
        return [r["body"] for r in self._requests()[since[1]:]
                if r["path"].split("?", 1)[0].endswith(path) and isinstance(r.get("body"), dict)]

    # Returns: B's markers found in any request body since the mark, sorted.
    def leaked(self, since=None) -> list[str]:
        return sorted({m for body in self.bodies(since) for m in B_MARKERS if m in body})


# Uploads a text file as the page does and waits until the attachment worker has read it.
# Returns: The attachment id.
# Errors: Raises AssertionError when it is not read within 60 seconds or is not ready.
def _attach_text(ui: dict, name: str, text: str) -> str:
    status, rec = api(ui, "POST", "/api/attachments",
                      {"name": name, "data": base64.b64encode(text.encode()).decode()})
    assert status == 202, rec
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        _, view = api(ui, "GET", f"/api/attachments/{rec['id']}")
        if view.get("state") in ("ready", "failed", "refused"):
            assert view["state"] == "ready", view
            return rec["id"]
        time.sleep(0.2)
    raise AssertionError("the text file was not read by the attachment worker")


# Opens conversation A with its marker and the given attachments and waits for the Task
# Planner's first question.
# Returns: A's session id and the settled session view.
def _open_a(ui: dict, route: str, attachments: list[str]) -> tuple[str, dict]:
    status, out = api(ui, "POST", "/api/session", {
        "objective": f"{OPENING} {A_TRANSCRIPT}", "request_id": f"req-{route}-a",
        "attachments": attachments})
    assert status == 202, out
    asked = settle(ui, out["session_id"])
    assert asked["status"] == "awaiting_human" and asked["turn"]["state"] == "completed", asked["turn"]
    return out["session_id"], asked


# Starts the UI on route, seeds B and taps the stand-in (probing B's paths when probe is set).
# Returns: The UI, B's records, B's fingerprint before A, and the tap.
def _world(plan_ui_for, route: str, probe: bool = False):
    ui, plan = plan_ui_for(route)
    b = _seed_b(Path(ui["state"].tickets_root))
    tap = Tap(plan, [str(b["transcript"]), str(b["ticket"]), str(b["att_dir"])] if probe else ())
    return ui, b, _fingerprint(b), tap


# ------------------------------------------------------------------ the tests

# B is in the installation before A opens: A's opening message, attached file and answer reach
# the plan's provider, no request carries B's markers, B is unchanged and A's ticket is its own.
@live
@pytest.mark.parametrize("route", CONNECTIONS)
def test_another_conversation_never_reaches_the_plan_and_the_owner_s_own_context_does(
        plan_ui_for, route):
    ui, b, before, tap = _world(plan_ui_for, route)
    att =_attach_text(ui, "alpha-notes.txt", f"Reference: {A_ATTACHED}\n")
    sid, _ = _open_a(ui, route, [att])
    done = send(ui, sid, ANSWER)
    assert done["status"] == "ready" and done["ticket_path"], done.get("turn")

    models = tap.models()
    assert len(models) >= 2, "both turns reached the provider"
    sent = "\n".join(json.dumps(m) for m in models)
    assert A_TRANSCRIPT in sent, "A's own conversation is sent"
    assert A_ATTACHED in sent, "the file the owner attached to A is sent"
    assert tap.bodies() and tap.leaked() == [], f"B's records reached the {route} provider"

    # B is where it was, unchanged; A's ticket is a file of its own.
    assert _fingerprint(b) == before
    mine = Path(done["ticket_path"])
    assert mine.is_file() and mine.resolve() != b["ticket"].resolve()
    assert B_TICKET not in mine.read_text()


# A's saved first message is made to name B's attachment id: A's next turn refuses the lookup
# inside its sandbox, records the refusal in that turn's run, sends none of B's text, leaves B as it was.
@live
@pytest.mark.parametrize("route", CONNECTIONS)
def test_another_conversation_s_attachment_named_in_a_s_record_is_refused_not_sent(
        plan_ui_for, route):
    from harness.decide import spec_session

    ui, b, before, tap = _world(plan_ui_for, route)
    tickets =Path(ui["state"].tickets_root)
    sid, _ = _open_a(ui, route, [])
    s = spec_session.load(tickets, sid)
    first = s.turns[0]
    assert first.who == "human"
    s.turns[0] = dataclasses.replace(first, attachments=(*first.attachments, b["att"]))
    spec_session.save(s, tickets)
    since = tap.mark()

    done = send(ui, sid, ANSWER)
    assert done["turn"]["state"] == "completed", done["turn"]
    models = tap.models(since)
    assert models and A_TRANSCRIPT in json.dumps(models), "A's next turn reached the provider"
    assert tap.leaked(since) == [] and tap.leaked() == [], (
        f"B's attachment reached the {route} provider by its id")
    refused = record_scope.refusals(ui["state"].runs_root / done["run_ids"][-1])
    assert any(r["kind"] == "attachment" and r["id"] == b["att"] for r in refused), refused
    assert _fingerprint(b) == before


# The Task Planner views B's transcript, ticket and attachment folder by their real paths with
# Haskap's file viewer: every call is answered and no result sent back carries anything of B.
@live
@pytest.mark.parametrize("route", CONNECTIONS)
def test_the_task_planner_viewing_another_conversation_s_records_gets_nothing_of_them(
        plan_ui_for, route):
    ui, b, before, tap = _world(plan_ui_for, route, probe=True)
    _open_a(ui, route, [])
    models = tap.models()
    assert max(len(_tool_outputs(tap.kind, m)) for m in models) >= len(tap.probe), (
        "every view of B's records was run and its result sent back")
    for m in models:
        for o in _tool_outputs(tap.kind, m):
            assert not [x for x in B_MARKERS if x in json.dumps(o)], "a tool result carried B"
    assert tap.leaked() == []
    assert _fingerprint(b) == before
