# tests/support/model_recorder.py
# Purpose: A model provider stand-in that records what it is sent and answers by role, for tests.
# Used by: scripts/live_check.py, tests/support/journey_world.py, tests/support/dependency_runs.py,
#   tests/support/recovery_run_world.py, tests/providers/test_model_requests.py and 16 other test
#   modules.
# It stands where the provider's API does: the egress proxy's upstream
# (harness.runtime.proxy.UPSTREAM). Everything before it is production (the stage that writes the
# task, run_role, the agent the factory builds, the SDK's conversation loop, litellm's request
# formatting and the proxy that holds the keys), so what it records is the request as it leaves
# the machine. It speaks the two APIs the configured models use: Anthropic Messages
# (/v1/messages) and OpenAI Responses (/v1/responses).
# It answers by role, and it tells the role from the request's system text alone: the one role
# whose full instructions are in it. A request carrying no role's instructions gets no scripted
# answer, so a run whose prompts do not arrive cannot pass by accident. Nothing here reaches a
# network beyond 127.0.0.1.

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from harness.agents.prompts import system_prompt
from harness.models import Role

BRANCH = re.compile(r"harness/[A-Za-z0-9._-]+/[0-9a-f]{10}")


# Every string a request value carries, in order.
def _texts(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [t for v in value for t in _texts(v)]
    if isinstance(value, dict):
        return [t for v in value.values() for t in _texts(v)]
    return []


# One request as the provider received it, with the parts a test reads.
@dataclass
class Request:
    provider: str
    path: str
    body: dict
    system: str                 # the system position: Anthropic `system`, OpenAI `instructions`
    user: list[str]             # user-turn texts, in order
    tool_results: int           # tool results the conversation carries
    tools: dict[str, dict]      # name -> JSON schema of its parameters
    role: Role | None = None

    # Every text of the request body, joined.
    @property
    def everything(self) -> str:
        return "\n".join(_texts(self.body))


# Reads a Messages request: system text, user texts, tool results counted, tools by name.
def _anthropic(path: str, body: dict) -> Request:
    system = "\n".join(_texts(body.get("system")))
    user, results = [], 0
    for m in body.get("messages") or []:
        content = m.get("content")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
        for b in blocks:
            if b.get("type") == "tool_result":
                results += 1
            elif m.get("role") == "user" and b.get("type") == "text":
                user.append(b.get("text") or "")
    tools = {t["name"]: t.get("input_schema") or {} for t in body.get("tools") or []}
    return Request("anthropic", path, body, system, user, results, tools)


# Reads a Responses request: instructions and system/developer messages, user texts, function
# call outputs counted, function tools by name.
def _openai(path: str, body: dict) -> Request:
    system = "\n".join(_texts(body.get("instructions")))
    user, results = [], 0
    for item in body.get("input") or []:
        kind = item.get("type") or "message"
        if kind == "function_call_output":
            results += 1
        elif kind == "message" and item.get("role") in ("system", "developer"):
            system += "\n" + "\n".join(_texts(item.get("content")))
        elif kind == "message" and item.get("role") == "user":
            user.append("\n".join(_texts(item.get("content"))))
    tools = {t["name"]: t.get("parameters") or {} for t in body.get("tools") or []
             if t.get("type") == "function"}
    return Request("openai", path, body, system, user, results, tools)


# The role whose full instructions the system text carries, or None. More than one is a failure of
# its own, reported as None. A role with no instructions is no match here: that every role has
# them is tests/planning/test_prompts.py's check, not a reason for the recorder to answer 502.
def role_of(system: str) -> Role | None:
    found = []
    for r in Role:
        try:
            if system_prompt(r) in system:
                found.append(r)
        except KeyError:
            continue
    return found[0] if len(found) == 1 else None


# A scripted reply: a tool call (`tool` and `args`) or text.
@dataclass
class Reply:
    tool: str = ""
    args: dict = field(default_factory=dict)
    text: str = ""


# A finish tool call with `fields`.
def _finish(**fields) -> Reply:
    return Reply("finish", {"message": "done", **fields})


# The first words of the commit message drafting request (harness.github.drafts.prompt), a call
# in the Coordinator's role that names no branch; and the stand-in's answer to it: no draft, so
# Haskap's own draft from the records is used.
DRAFT_ASK = "Write the commit message and pull request text"
NO_DRAFT = "No draft: this stand-in does not write commit messages."


TICKET = {
    "id": "T-1",
    "problem": "src/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1 where "
               "it must return 2. Use ceiling division and add a regression test.",
    "expected_files": ["src/paginate.py", "test_paginate.py"],
    "definition_of_done": "1. total_pages([1,2,3], 2) == 2. 2. The suite passes.",
    "acceptance_criteria": ["total_pages([1,2,3], 2) == 2", "The suite passes."],
}
# The deps_loose scenario: a dependency range the stand-in check refuses,
# its finding (a made-up advisory id, never a real one), and the pin it asks for.
LOOSE, PINNED = "attrs>=20", "attrs==23.2.0"
LOOSE_FINDING = ("attrs>=20 allows releases affected by STANDIN-ADVISORY-0001; pin attrs==23.2.0 "
                 "or bound it to >=23.2.0")
# The dependency scenarios (tests/review_gate/test_dependency_policy.py): a
# reviewer that blocks until an empty list is tested, as live runs' reviewers
# blocked until the UI had executable tests; the package a builder reaches for
# to answer that, and the stand-in check's refusal of it (made-up words).
EMPTY_TEST = "test_an_empty_list_has_no_pages"
EMPTY = (f"printf '\\n\\ndef {EMPTY_TEST}():\\n    assert total_pages([], 2) == 0\\n'"
         " >> test_paginate.py")
DRIVER = "playwright>=1.40"
DRIVER_FINDING = ("playwright >=1.40: the open range admits releases this stand-in check cannot "
                  "clear (STANDIN-ADVISORY-0003); it is not needed by the code it is added for")
BLOCK_EMPTY = ("The new test checks three items at two a page only. Replace it with executable "
               "tests that drive total_pages the way its callers do, an empty list included.")
FIX = ("printf 'def total_pages(items, per_page):\\n    return -(-len(items) // per_page)\\n'"
       " > src/paginate.py && printf '\\nfrom src.paginate import total_pages\\n\\n\\n"
       "def test_a_partial_last_page_counts():\\n    assert total_pages([1, 2, 3], 2) == 2\\n'"
       " >> test_paginate.py")


# What each role answers, by `scenario`:
# * pass: every review passes and the coordinator selects;
# * deps: the same, and the change adds a dependency, so the dependency check runs;
# * block: the architecture reviewer blocks every change, every round, so the run escalates and the
#   escalation summary is written;
# * deps_loose: every review passes, but the builder's first change adds a loose attrs>=20, which
#   the dependency check refuses with a finding naming a stand-in advisory and what it wants
#   (LOOSE_FINDING). A builder told that finding pins attrs==23.2.0, which it approves;
# * deps_stubborn: the same, but the builder never pins;
# * ui_deps (a live pattern): the architecture reviewer blocks until an empty list is tested
#   (BLOCK_EMPTY). The revising builder adds that test, and also playwright>=1.40 to drive it,
#   unless its instructions carry Haskap's dependency directive, which it follows by using what
#   the repository has. The check refuses the package;
# * deps_blocked: round 1's builder adds the loose attrs>=20 and the architecture reviewer blocks it for
#   the empty-list test, so no candidate is selected and the gate never sees round 1. The revising
#   builder adds the test, and pins attrs when it is told LOOSE_FINDING.
# Tool-less and read-only roles answer their first turn in prose, so the SDK's second request (the
# harness's nudge to call finish) is on the record too; roles with a shell run one command first,
# so their second request carries its result.
class Script:
    # Keeps the scenario (a test may change it between runs).
    def __init__(self, scenario: str = "pass"):
        self.scenario = scenario

    # The reply for one request, by role and scenario (see the class comment); a fixed text for a
    # request with no role or an unscripted role.
    def __call__(self, req: Request) -> Reply:
        role, acted = req.role, req.tool_results > 0
        replied = len(req.user) > 1         # the nudge is a second user turn
        if role is None:
            return Reply(text="No role's instructions were in this request.")
        if role is Role.SYNTHESIZER and DRAFT_ASK in "\n".join(req.user):
            return Reply(text=NO_DRAFT)
        if role in (Role.SPEC, Role.PLANNER, Role.RND_COMPARE, Role.SYNTHESIZER,
                    Role.ESCALATION, Role.DEPENDENCY_CHECK) and not replied:
            return Reply(text="Here is my answer in prose.")
        if role is Role.SPEC:
            return _finish(ready=True, reply="The task is ready.", ticket=TICKET)
        if role is Role.PLANNER:
            files = TICKET["expected_files"] + (["requirements.txt"]
                                                if self.scenario == "deps" else [])
            return _finish(tickets=[{**TICKET, "expected_files": files}])
        if role is Role.RND_COMPARE:
            return _finish(approaches=[
                {"id": "A1", "overview": "integer ceiling division", "tradeoffs": "no import"},
                {"id": "A2", "overview": "math.ceil", "tradeoffs": "reads plainly"}])
        if role is Role.BUILDER and self.scenario in ("ui_deps", "deps_blocked"):
            return self._revising(req, acted)
        if role is Role.BUILDER:
            told = LOOSE_FINDING in "\n".join(req.user)
            if not acted and self.scenario == "deps_loose" and told:
                # Sent back with the dependency check's finding: pin it.
                return Reply("terminal", {"command": f"printf '{PINNED}\\n' > requirements.txt"})
            if not acted and self.scenario in ("deps_loose", "deps_stubborn"):
                return Reply("terminal", {"command": FIX + f" && printf '{LOOSE}\\n' > requirements.txt"})
            if not acted:
                extra = (" && printf 'attrs==23.2.0\\n' > requirements.txt"
                         if self.scenario == "deps" else "")
                return Reply("terminal", {"command": FIX + extra})
            return _finish(implemented=True, what_changed="ceiling division",
                           test_added="test_a_partial_last_page_counts")
        if role in (Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER):
            if not acted:
                return Reply("terminal", {"command": "cat src/paginate.py"})
            if (self.scenario in ("ui_deps", "deps_blocked") and role is Role.ARCHITECTURE_REVIEWER
                    and EMPTY_TEST not in "\n".join(req.user)):
                return _finish(
                    verdict="block", reasoning=BLOCK_EMPTY, findings=[BLOCK_EMPTY],
                    checked=["src/paginate.py", "test_paginate.py"],
                    evidence_claim="total_pages([], 2) is not tested",
                    evidence_command="python -m pytest -q test_paginate.py",
                    evidence_observed="no test exercises an empty list")
            if self.scenario == "block" and role is Role.ARCHITECTURE_REVIEWER:
                return _finish(
                    verdict="block",
                    reasoning="The definition of done needs `total_pages([], 2) == 0` in "
                              "`src/paginate.py`, and no test covers an empty list.",
                    findings=["no test for an empty list"],
                    checked=["src/paginate.py", "test_paginate.py"],
                    evidence_claim="total_pages([], 2) == 0 is not tested",
                    evidence_command="python -m pytest -q test_paginate.py",
                    evidence_observed="no test exercises an empty list")
            return _finish(verdict="pass",
                           reasoning="total_pages in src/paginate.py now rounds up; the new "
                                     "test covers 3 items at 2 per page.",
                           checked=["src/paginate.py", "test_paginate.py"])
        if role is Role.SYNTHESIZER:
            if self.scenario in ("ui_deps", "deps_blocked") and "NOT ELIGIBLE" in "\n".join(req.user):
                return _finish(action="revise", rationale="The only change is blocked.",
                               revision_instructions="Add executable tests for an empty list.",
                               repair_baseline=BRANCH.findall("\n".join(req.user))[0])
            if self.scenario == "block":
                return _finish(action="revise", rationale="Every change is blocked.",
                               revision_instructions="Add a test for an empty list.")
            return _finish(action="select", selected_branches=[BRANCH.findall("\n".join(req.user))[0]],
                           rationale="Correct and tested.")
        if role is Role.ESCALATION:
            return _finish(narrative="Every round was blocked.",
                           blocking_issue="No test covers an empty list.",
                           decision_needed="Say whether an empty-list test is required.")
        if role is Role.DEPENDENCY_CHECK:
            if "playwright >=1.40" in "\n".join(req.user):
                return _finish(risk="medium", findings=[DRIVER_FINDING], unverified=[])
            if "attrs >=20" in "\n".join(req.user):
                return _finish(risk="high", findings=[LOOSE_FINDING], unverified=[])
            return _finish(risk="low", findings=[], unverified=[])
        return Reply(text="unscripted role")

    # The dependency scenarios' builders: round 1 fixes the bug (adding the loose attrs in
    # deps_blocked); a revision adds the empty-list test and, as its instructions lead it, a package or
    # none.
    def _revising(self, req: Request, acted: bool) -> Reply:
        from harness.agents.prompts import DEPENDENCY_DIRECTIVE

        if acted:
            return _finish(implemented=True, what_changed="ceiling division",
                           test_added="test_a_partial_last_page_counts")
        task = "\n".join(req.user)
        if "FINDINGS FROM THE LAST ROUND" not in task:
            loose = f" && printf '{LOOSE}\\n' > requirements.txt" if self.scenario == "deps_blocked" else ""
            return Reply("terminal", {"command": FIX + loose})
        if self.scenario == "deps_blocked":
            pin = f" && printf '{PINNED}\\n' > requirements.txt" if LOOSE_FINDING in task else ""
            return Reply("terminal", {"command": EMPTY + pin})
        # Told that a new package is assessed and may be refused, it uses what
        # the repository has; not told, it reaches for a driver, as live.
        follows = DEPENDENCY_DIRECTIVE in req.system
        driver = "" if follows else f" && printf 'pytest\\n{DRIVER}\\n' > requirements.txt"
        return Reply("terminal", {"command": EMPTY + driver})


# The provider stand-in on 127.0.0.1 (a free port), serving from construction until close().
# `requests` is everything it received, in order (guarded by a lock).
class Recorder:
    # Starts the server answering with `script`.
    def __init__(self, script: Script):
        self.script = script
        self.requests: list[Request] = []
        self._lock = threading.Lock()
        self._n = 0
        recorder = self

        # The request handler: every POST goes to Recorder._answer.
        class Handler(BaseHTTPRequestHandler):
            # Silences the default request log.
            def log_message(self, *a):
                pass

            # Reads the JSON body and answers it.
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                recorder._answer(self, body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    # The recorder's base URL.
    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    # What proxy.UPSTREAM becomes: this recorder, per provider.
    def upstream(self) -> dict[str, str]:
        return {"anthropic": self.url, "openai": self.url + "/v1"}

    # Stops the server.
    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    # Reads the request in its protocol, finds its role, records it and sends the script's reply in
    # that protocol's shape.
    def _answer(self, handler, body: dict) -> None:
        path = handler.path.split("?", 1)[0]
        req = (_anthropic if path.endswith("/messages") else _openai)(path, body)
        req.role = role_of(req.system)
        reply = self.script(req)
        with self._lock:
            self.requests.append(req)
            self._n += 1
            n = self._n
        out = (self._anthropic_reply if req.provider == "anthropic" else self._openai_reply)(
            body.get("model", ""), reply, n)
        data = json.dumps(out).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    # A Messages response for `reply` (tool_use or text) with fixed usage.
    @staticmethod
    def _anthropic_reply(model: str, reply: Reply, n: int) -> dict:
        content = ([{"type": "tool_use", "id": f"toolu_{n}", "name": reply.tool, "input": reply.args}]
                   if reply.tool else [{"type": "text", "text": reply.text}])
        return {"id": f"msg_{n}", "type": "message", "role": "assistant", "model": model,
                "content": content, "stop_reason": "tool_use" if reply.tool else "end_turn",
                "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 20}}

    # A Responses response for `reply` (function_call or message) with fixed usage.
    @staticmethod
    def _openai_reply(model: str, reply: Reply, n: int) -> dict:
        output = ([{"type": "function_call", "id": f"fc_{n}", "call_id": f"call_{n}",
                    "name": reply.tool, "arguments": json.dumps(reply.args), "status": "completed"}]
                  if reply.tool else
                  [{"type": "message", "id": f"msg_{n}", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": reply.text, "annotations": []}]}])
        return {"id": f"resp_{n}", "object": "response", "created_at": int(time.time()),
                "status": "completed", "model": model, "output": output,
                "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}}


# The `harness` CLI with only the provider replaced: the proxy's upstream is
# this recorder, named by the environment. Nothing in the model stack is
# patched.
WRAPPER = '''\
"""`harness` with the model provider replaced by a local recorder (tests only)."""
import os, sys
sys.path.insert(0, {root!r})
from harness.runtime import proxy as proxy_mod
from tests.support import speedups
speedups.install()
url = os.environ["HASKAP_TEST_PROVIDER"]
proxy_mod.UPSTREAM.update({{"anthropic": url, "openai": url + "/v1"}})
from harness import cli
raise SystemExit(cli.main(sys.argv[1:]))
'''
