# tests/support/planner_standin.py
# Purpose: Haskap of the conversation box for browser tests: a stand-in for the plan's
#   own client (put in place of the session broker) whose sessions answer each turn as the test
#   says, calling Haskap's MCP tools over the real socket as the plan runtimes do, and the Task
#   Planner's connection named as a plan, so every message typed in the conversation box goes to
#   Haskap (harness.haskap_agents) as it does in the product.
# Used by: tests/ui (test_composer_stop.py, test_ui_conversation.py, test_start_page.py and the
#   other tests that send from the conversation box), tests/journeys, tests/planning.
#
# A turn: while ``holding`` is set it waits (and ends as interrupted when the person's Stop
# cancels it); it then takes ``delay`` seconds; with ``failing`` set it fails; else it takes the next queued script of steps
# (``queue``: ("call", tool, arguments) calls a tool, ("write", s) hands the turn's ``on_text``
# its reply so far s, ("tool", name) tells its ``on_text`` the tool call its model is writing
# (as Claude Code's partial messages do), ("wait", name) waits until the test sets ``gate(name)`` (or the turn is
# stopped), ("fail", why) ends it as failed, ("text", s) ends the turn with s), or answers
# ``reply``. Every turn's text is kept in ``texts``; every session's opening keywords in
# ``opened``.

from __future__ import annotations

import json
import threading
import time

from harness.runtime import winsock_unix

CONNECTION = "claude-code/claude-haiku-5-5"
HOLD_SECONDS = 300.0


# The stand-in planner's controls and records.
class PlannerStandin:
    def __init__(self, reply: str = "Noted. Which file holds the code?"):
        self.reply = reply
        self.holding = threading.Event()
        self.failing = False
        self.delay = 0.0                        # seconds each turn takes before it answers
        self.queue: list[list[tuple]] = []
        self.texts: list[str] = []
        self.opened: list[dict] = []
        self.started = threading.Event()        # set when a turn has begun
        self.gates: dict[str, threading.Event] = {}

    # Returns: The gate ``name`` a ("wait", name) step waits for (set it to let the turn go on).
    def gate(self, name: str) -> threading.Event:
        return self.gates.setdefault(name, threading.Event())

    # broker.session's signature. Returns: (a session, {}).
    def open(self, **kw):
        self.opened.append(dict(kw))
        return _Session(self, kw), {}


# One session of the stand-in.
class _Session:
    def __init__(self, ctl: PlannerStandin, kw: dict):
        self.ctl, self.kw = ctl, kw

    def _mcp(self, method: str, params: dict) -> dict:
        with winsock_unix.unix_connect(str(self.kw["tools_socket"])) as c:
            f = c.makefile("rwb")
            f.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                                "params": params}).encode() + b"\n")
            f.flush()
            return json.loads(f.readline())["result"]

    def turn(self, **kw):
        ctl = self.ctl
        ctl.texts.append(kw["text"])
        ctl.started.set()
        deadline = time.monotonic() + HOLD_SECONDS
        while ctl.holding.is_set() and time.monotonic() < deadline:
            if kw["cancelled"]():
                return {"status": "interrupted", "failure": None, "requests": 1}
            time.sleep(0.05)
        time.sleep(ctl.delay)
        if ctl.failing:
            return {"status": "failed", "requests": 1,
                    "failure": {"detail": "the stand-in planner failed"}}
        for step in ctl.queue.pop(0) if ctl.queue else [("text", ctl.reply)]:
            if step[0] == "call":
                self._mcp("tools/call", {"name": step[1], "arguments": step[2]})
            elif step[0] == "write":
                # The reply so far, as a plan runtime that streams hands it on.
                if kw.get("on_text") is not None:
                    kw["on_text"](step[1])
            elif step[0] == "tool":
                said = getattr(kw.get("on_text"), "tool", None)
                if said is not None:
                    said(step[1])
            elif step[0] == "wait":
                gate, until = ctl.gate(step[1]), time.monotonic() + HOLD_SECONDS
                while not gate.wait(0.05) and time.monotonic() < until:
                    if kw["cancelled"]():
                        return {"status": "interrupted", "failure": None, "requests": 1}
            elif step[0] == "fail":
                return {"status": "failed", "requests": 1, "failure": {"detail": step[1]}}
            else:
                return {"status": "completed", "text": step[1], "requests": 1,
                        "usage": {"inputTokens": 10, "outputTokens": 2}}
        return {"status": "completed", "text": "", "requests": 1, "usage": {}}

    def close(self):
        pass


# Puts the stand-in planner in place for this test: Haskap's connection is a plan
# (GET /api/planner "catalog"), and its sessions are the stand-in's.
# Returns: the PlannerStandin.
def install(monkeypatch, *, reply: str | None = None) -> PlannerStandin:
    from harness.haskap_agents import hosting
    from harness.subscription import broker
    from harness.ui import plan_runs

    ctl = PlannerStandin(**({"reply": reply} if reply is not None else {}))
    monkeypatch.setattr(plan_runs, "catalog_connection",
                        lambda selected: {"connection": CONNECTION, "why": ""})
    monkeypatch.setattr(broker, "session", ctl.open)
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [CONNECTION])
    return ctl
