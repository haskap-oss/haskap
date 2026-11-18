# tests/support/journey_world.py
# Purpose: Whole journeys on real execution paths, against local stand-ins only (JourneyWorld and its script).
# Used by: tests/support/journeys.py, tests/support/loop_journeys.py, tests/support/approval_path.py,
#   tests/journeys/test_journey_graph.py, tests/journeys/test_journey_handoff.py and 13 other test
#   modules.
# JourneyWorld is the product as a person meets it, on one machine with no real provider, account
# or e-mail: the real UI server (signed in as the owner of the instance), the real `harness run`
# it starts as a child process (the full pipeline: the research, builds, independent reviews, the
# coordinator, the final checks and the post-run integrity validation), the real egress proxy that
# holds the keys, and, where a route is a subscription, the real pinned Claude Code. Only the
# providers are stand-ins, each on 127.0.0.1:
# * the Anthropic and OpenAI APIs: tests/support/provider_standin.py (also the address the access
#   checks use);
# * the GLM API, which Haskap does not support: tests/support/zai_standin.py (`world.api`) stays
#   up only so a journey can show it is never asked;
# * the Kimi Platform (`JourneyWorld(kimi=True)`): tests/support/kimi_standin.py;
# * the GLM Coding Plan and the Claude subscription: the pinned Claude Code run by Haskap against
#   JourneyCoding, one simulated service answering as `api.z.ai` and as Anthropic's hosts
#   (tests/support/zai_coding_world.py, tests/support/claude_standin.py).
# Model answers are scripted ONLY at those stand-ins (Scripted, by role and by what the request
# carries); nothing here writes a record, a verdict or an audit event. What a journey shows is what
# the product wrote. `python -m tests.support.journeys NAME ROOT` runs a journey and leaves the UI
# up for screenshots; the functions in tests/support/journeys.py return the run's ids.

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from tests.support import model_recorder as mr
from tests.support import shots as _shots
from tests.support.claude_fixture import (
    _ROOT as TOOLCHAINS,  # found before any state is isolated
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
TICKET_FILE = "0001-T-1.md"
TICKET = ("# T-1: total_pages drops the final partial page.\n\n"
          "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
          "## Problem\n\nsrc/paginate.py:total_pages floors where it must round up: "
          "total_pages([1,2,3], 2) returns 1 where it must return 2. Use ceiling division and "
          "add a regression test.\n\n"
          "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n\n"
          "## Definition of done\n\n1. total_pages([1,2,3], 2) == 2. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# ------------------------------------------------------------------ one request, read

# What one model request carried, in a form the script reads whatever the protocol: Anthropic
# Messages, OpenAI Responses or Chat Completions.
@dataclass
class Seen:
    route: str                      # the connection: anthropic, openai, glm, kimi, glm-coding, claude-code
    model: str
    role: object                    # harness.models.Role or None
    user: list[str]                 # the user turns' texts, in order
    system: str
    results: int                    # tool results the conversation carries
    tools: set[str]
    body: dict
    text: str = ""                  # everything the request says, joined

    # The turn that opens the conversation: the task, never a system reminder around it.
    @property
    def first_user(self) -> str:
        return next((u for u in self.user if u.strip() and not u.lstrip().startswith("<system-reminder")), "")


# Every text in a request value (model_recorder's reader).
def _texts(value) -> list[str]:
    return mr._texts(value)


# Reads an Anthropic Messages request as a Seen (tool names without the mcp__haskap__ prefix).
def read_anthropic(route: str, path: str, body: dict) -> Seen:
    req = mr._anthropic(path, body)
    req.role = mr.role_of(req.system)
    names = {str(t.get("name")).removeprefix("mcp__haskap__") for t in body.get("tools") or []}
    return Seen(route, str(body.get("model") or ""), req.role, req.user, req.system,
                req.tool_results, names, body, "\n".join(_texts(body)))


# The text of one OpenAI input item or chat message (its text parts joined).
def _openai_text(item) -> str:
    content = item.get("content")
    if isinstance(content, list):
        return "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return content if isinstance(content, str) else ""


# Reads an OpenAI Responses request as a Seen (only the user turns' own text).
def read_openai(route: str, path: str, body: dict) -> Seen:
    req = mr._openai(path, body)
    # The user turns' own text (the recorder's reader also joins each part's type).
    req.user = [_openai_text(i) for i in body.get("input") or []
                if isinstance(i, dict) and (i.get("type") or "message") == "message"
                and i.get("role") == "user"]
    req.role = mr.role_of(req.system)
    return Seen(route, str(body.get("model") or ""), req.role, req.user, req.system,
                req.tool_results,
                {t.get("name") for t in body.get("tools") or [] if t.get("type") == "function"},
                body, "\n".join(_texts(body)))


# Reads a Chat Completions request (the GLM API or the Kimi Platform) as a Seen.
def read_chat(route: str, body: dict) -> Seen:
    system, user, results = "", [], 0
    for m in body.get("messages") or []:
        # A turn's own text: the Kimi Platform's turns are lists of `{"type": "text", ...}`
        # parts (the recorder's reader would also join each part's type).
        content = (_openai_text(m) if isinstance(m.get("content"), list)
                   else "\n".join(_texts(m.get("content"))))
        if m.get("role") in ("system", "developer"):
            system += "\n" + content
        elif m.get("role") == "user":
            user.append(content)
        elif m.get("role") == "tool":
            results += 1
    names = {(t.get("function") or {}).get("name") for t in body.get("tools") or []}
    return Seen(route, str(body.get("model") or ""), mr.role_of(system), user, system, results,
                names, body, "\n".join(_texts(body)))


# ------------------------------------------------------------------ the script

FIX_BASIC = mr.FIX
# The careful change: also refuses a per_page below 1 (what the architecture
# reviewer asked for when it blocked round one), with its test.
FIX_CAREFUL = (
    "printf 'def total_pages(items, per_page):\\n    if per_page < 1:\\n"
    "        raise ValueError(per_page)\\n"
    "    return -(-len(items) // per_page)\\n' > src/paginate.py && "
    "printf '\\nfrom src.paginate import total_pages\\n\\n\\n"
    "def test_a_partial_last_page_counts():\\n    assert total_pages([1, 2, 3], 2) == 2\\n"
    "\\n\\ndef test_per_page_below_one_is_refused():\\n    import pytest\\n"
    "    with pytest.raises(ValueError):\\n        total_pages([1], 0)\\n' >> test_paginate.py")


# What the tools answered, as the request carries it: the text of each tool result in the
# conversation, in order, whatever the protocol (Anthropic tool_result blocks, OpenAI
# function_call_output items, chat tool messages).
def tool_outputs(s: Seen) -> list[str]:
    body, out = s.body or {}, []

    # The text of a tool result's content, nested lists and dicts included.
    def text_of(c) -> str:
        if isinstance(c, str):
            return c
        if isinstance(c, list):
            return "\n".join(text_of(x) for x in c)
        if isinstance(c, dict):
            return str(c.get("text") or c.get("output") or "") or text_of(c.get("content"))
        return ""

    for m in body.get("messages") or []:
        if not isinstance(m, dict):
            continue
        if m.get("role") == "tool":
            out.append(text_of(m.get("content")))
        elif isinstance(m.get("content"), list):
            out += [text_of(b.get("content")) for b in m["content"]
                    if isinstance(b, dict) and b.get("type") == "tool_result"]
    for i in body.get("input") or []:
        if isinstance(i, dict) and i.get("type") == "function_call_output":
            out.append(text_of(i.get("output")))
    return out


# Whether the request is the SDK's second user turn after a prose answer (finish asked again).
def _is_nudge(s: Seen) -> bool:
    return len([u for u in s.user if u.strip() and not u.lstrip().startswith("<system-reminder")]) > 1


# One scripted answer: a tool call (finish is the structured answer), a prose reply, or a raw
# answer such as a provider's refusal `{"status", ...}`.
@dataclass
class Step:
    tool: str = ""
    args: dict = field(default_factory=dict)
    text: str = ""
    raw: dict | None = None


# A tool-call Step.
def say(tool: str, **args) -> Step:
    return Step(tool=tool, args=args)


# The model's answers for the whole pipeline, by role and by what the request carries, as
# tests/support/model_recorder.py's Script does, plus: a careful second round after a block, a
# reviewer that blocks in the first round only, and seams for the agents of a hierarchy.
# State: `custom` (callables asked first, each returning a Step or None), `observers` (told of
#   every request), `log` (one row per request the stand-ins saw), `unscripted` (requests with no
#   role's instructions). Guarded by `lock`: stand-ins answer from several threads.
class Scripted(mr.Script):
    # Starts with every reviewer passing, the given first-round blockers and careful mode.
    def __init__(self, *, block_first: tuple[str, ...] = (), careful: bool = False):
        super().__init__("pass")
        self.block_first = set(block_first)
        self.careful = careful
        self.custom: list = []          # callables (Seen) -> Step | None, asked first
        self.observers: list = []       # callables (Seen), told of every request; answer nothing
        self.log: list[dict] = []
        self.lock = threading.Lock()
        self._fresh: dict[str, int] = {}
        self.unscripted: list[str] = []

    # The Step for one request: the first custom answer, else by role (builder, reviewers, a
    # first-round revision for the coordinator), else model_recorder's Script.
    # Side effects: counts each role's fresh conversations; notes requests with no role.
    def answer(self, s: Seen) -> Step:
        for fn in self.custom:
            step = fn(s)
            if step is not None:
                return step
        role = s.role
        if role is None:
            self.unscripted.append(f"{s.route} {s.model}: no role's instructions in the request")
            return Step(text="No role's instructions were in this request.")
        with self.lock:
            if s.results == 0 and not _is_nudge(s):
                self._fresh[role.value] = self._fresh.get(role.value, 0) + 1
            fresh = self._fresh.get(role.value, 0)
        careful = self.careful or fresh > 1
        if role.value == "builder":
            if s.results == 0:
                return say("terminal", command=FIX_CAREFUL if careful else FIX_BASIC)
            return say("finish", message="done", implemented=True, no_change_needed=False,
                       abstain_reason="", blocked_reason="",
                       what_changed="Ceiling division, so a partial last page counts"
                                    + ("; per_page below 1 is refused" if careful else ""),
                       test_added="test_a_partial_last_page_counts", unrelated_observations=[])
        if role.value in ("security_reviewer", "architecture_reviewer"):
            if s.results == 0:
                return say("terminal", command="cat src/paginate.py")
            if role.value in self.block_first and fresh == 1:
                return say("finish", message="done", verdict="block",
                           reasoning="The definition of done needs a per_page below 1 refused in "
                                     "`src/paginate.py`; it is neither checked nor tested.",
                           findings=["per_page below 1 is not refused"],
                           checked=["src/paginate.py", "test_paginate.py"],
                           evidence_claim="a per_page below 1 is not refused, and no test covers it",
                           evidence_command="python -m pytest -q test_paginate.py",
                           evidence_observed="no test exercises per_page below 1")
        if role.value == "synthesizer" and self.block_first and fresh == 1:
            return say("finish", message="done", action="revise",
                       rationale="The change is blocked.",
                       revision_instructions="Refuse a per_page below 1 and add a test for it.")
        req = mr.Request(s.route, "", s.body, s.system, s.user, s.results, {}, s.role)
        reply = mr.Script.__call__(self, req)
        return Step(tool=reply.tool, args=reply.args, text=reply.text)

    # Tells the observers about the request and appends its row to `log`.
    def note(self, s: Seen, step: Step) -> None:
        for look in self.observers:
            look(s)
        with self.lock:
            self.log.append({"route": s.route, "model": s.model,
                             "role": s.role.value if s.role else None,
                             "who": s.first_user.split("\n", 1)[0][:60], "results": s.results,
                             "tool": step.tool or ("text" if step.text else "raw"),
                             "args": step.args, "text": s.text, "user": s.first_user,
                             "tools": sorted(s.tools), "outputs": tool_outputs(s), "system": s.system,
                             "at": time.time()})

    # ---- one stand-in each, in the shape it answers in

    # The Anthropic/OpenAI stand-in's answer for request `n` of `provider`, in its own shape.
    def provider(self, provider: str, body: dict, n: int) -> dict:
        path = "/v1/messages" if provider == "anthropic" else "/v1/responses"
        s = (read_anthropic if provider == "anthropic" else read_openai)(provider, path, body)
        step = self.answer(s)
        self.note(s, step)
        if step.raw is not None:
            return step.raw
        return {"tool": step.tool, "args": step.args} if step.tool else {"text": step.text}

    # The GLM API stand-in's answer, in its own shape.
    def zai(self, body: dict) -> dict:
        s = read_chat("glm", body)
        step = self.answer(s)
        self.note(s, step)
        if step.raw is not None:
            return step.raw
        return {"tool": (step.tool, step.args)} if step.tool else {"text": step.text}

    # The Kimi Platform stand-in's answer (tests/support/kimi_standin.py's own shape).
    # Errors: AssertionError for a raw step (that stand-in answers refusals by its mode).
    def kimi(self, body: dict) -> dict:
        s = read_chat("kimi", body)
        step = self.answer(s)
        self.note(s, step)
        assert step.raw is None, "the Kimi stand-in answers by mode, not by a scripted refusal"
        return {"tool_call": (step.tool, step.args)} if step.tool else {"content": step.text}

    # Returns the reply function of a Claude Code stand-in (`route`: glm-coding or claude-code).
    def coding(self, route: str):
        from tests.support.claude_standin import answer_schema, minimal

        # The Claude Code stand-in's reply: text, a structured answer filled to the request's schema, or an
        # mcp__haskap__ tool call.
        def reply(body: dict, n: int) -> dict:
            s = read_anthropic(route, "/v1/messages", body)
            step = self.answer(s)
            self.note(s, step)
            if step.raw is not None:
                return step.raw
            if not step.tool:
                return {"text": step.text}
            if step.tool == "finish":
                return {"structured": minimal(answer_schema(body), value={
                    k: v for k, v in step.args.items() if k != "message"})}
            return {"tool": f"mcp__haskap__{step.tool}", "input": step.args}

        return reply


# Scripted agents of a hierarchy, each answered by the number of tool results its conversation
# carries (the i-th request of an agent gets its i-th step). An agent is found by `match(Seen)`: its
# role and tools, or the tag its lead put in the task. A step is a Step or a function of Seen
# returning one. `unscripted` collects the requests a matching agent made beyond its script.
class Roster:
    # No agents yet.
    def __init__(self) -> None:
        self.actors: list[tuple[str, object, list]] = []
        self.unscripted: list[str] = []

    # Adds agent `name` with its matcher and steps.
    def add(self, name: str, match, *steps) -> None:
        self.actors.append((name, match, list(steps)))

    # The matching agent's step for this request, a placeholder text past its script (noted in
    # `unscripted`), or None when no agent matches.
    def __call__(self, s: Seen):
        for name, match, steps in self.actors:
            if not match(s):
                continue
            i = s.results
            if i >= len(steps):
                self.unscripted.append(f"{name} asked for step {i} of {len(steps)}")
                return Step(text="(nothing more scripted)")
            step = steps[i]
            return step(s) if callable(step) else step
        return None


# A matcher for an agent whose assignment carries `tag` (the lead writes it into the task).
def tagged(tag: str):
    return lambda s: tag in s.first_user and s.first_user.lstrip().startswith("ASSIGNMENT")


# A matcher for a top-level agent of `role` (optionally on `route`) that may delegate (the
# request offers `delegate`).
def leading(role: str, route: str | None = None):
    return lambda s: (s.role is not None and s.role.value == role and "delegate" in s.tools
                      and not s.first_user.lstrip().startswith("ASSIGNMENT")
                      and route in (None, s.route))


# ------------------------------------------------------------------ the child

WRAPPER = '''\
"""`harness` with only the API stand-ins' addresses replaced (tests only): the
proxy's upstreams for them are the stand-ins, named by the environment. Nothing in
the model stack is patched."""
import json, os, sys
sys.path.insert(0, {root!r})
from harness.runtime import proxy as proxy_mod
from tests.support import speedups
speedups.install()
proxy_mod.UPSTREAM.update(json.loads(os.environ.get("HASKAP_JOURNEY_UPSTREAM") or "{{}}"))
from harness import cli
raise SystemExit(cli.main(sys.argv[1:]))
'''

SECRET_ENV = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ZAI_API_KEY", "ZAI_CODING_API_KEY",
              "ANTHROPIC_AUTH_TOKEN", "KIMI_API_KEY")


# The simulated service of both Claude Code routes in one: Z.ai's coding endpoint (api.z.ai) and
# Anthropic's hosts (the sign-in page, the account and the Messages API), as
# scripts/demo_walkthrough.py's DemoWorld. `zai_log` and `anthropic_log` hold what each service
# was sent, with the credential of every request.
class JourneyCoding:
    # Starts the combined world under `root`, answering both routes from `script`.
    def __init__(self, root: Path, script: Scripted):
        from tests.support.claude_standin import ClaudeWorld
        from tests.support.zai_coding_world import HOST, ZaiCodingWorld

        self.zai_log: list[dict] = []
        self.anthropic_log: list[dict] = []
        self.route = threading.local()
        outer = self
        zai_reply = script.coding("glm-coding")
        claude_reply = script.coding("claude-code")

        # The reply function of the route the current request came in on (per thread).
        def reply(body, n):
            return (zai_reply if getattr(outer.route, "name", "") == "glm-coding"
                    else claude_reply)(body, n)

        # ZaiCodingWorld that also serves Anthropic's hosts and logs every request by service.
        class World(ZaiCodingWorld):
            # Logs the request under its service, then answers it as that service.
            def _answer(self, host, method, path, headers, body):
                row = {"host": host, "method": method, "path": path.split("?", 1)[0],
                       "authorization": headers.get("authorization", ""),
                       "x_api_key": headers.get("x-api-key", ""), "at": time.time()}
                if host == HOST:
                    outer.zai_log.append(row)
                    return super()._answer(host, method, path, headers, body)
                outer.anthropic_log.append(row)
                return ClaudeWorld._answer(self, host, method, path, headers, body)

            # Marks the thread's route glm-coding, then answers the Z.ai Messages request.
            def _z_messages(self, rec, headers, body):
                outer.route.name = "glm-coding"
                return super()._z_messages(rec, headers, body)

            # Marks the thread's route claude-code, then answers the Anthropic Messages request.
            def _messages(self, headers, body):
                outer.route.name = "claude-code"
                return ClaudeWorld._messages(self, headers, body)

        self.world = World(root, answer=reply)

    # The environment that points Claude Code at this world.
    def env(self) -> dict:
        return self.world.env()

    # Stops the world.
    def close(self) -> None:
        self.world.close()


# A context manager that watches what the processes below this one (the run, Claude Code and its
# tools) hold, read from /proc every 30 ms while they run: for each kind of process and each Claude
# Code configuration directory, which of the named secrets are in its environment or its arguments.
# `secrets` maps a label to a function returning the secret values it stands for now (the sign-in's
# tokens exist only once signed in).
# State: holds (kind, config dir, label), kinds seen, where each was found, every hit.
class Watcher:
    # Stores the secrets to look for; the watching thread starts on enter.
    def __init__(self, secrets: dict):
        self.secrets = secrets
        self.holds: set[tuple[str, str, str]] = set()     # (kind, config dir, label)
        self.kinds: set[tuple[str, str]] = set()           # (kind, config dir) seen at all
        self.all_hits: set = set()
        self.where: dict[tuple[str, str, str], str] = {}    # what held it: an env name or "argv"
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    # The kind of a process by its argv: bwrap, forward, claude, bridge or other.
    @staticmethod
    def kind(argv: list[str]) -> str:
        if argv and argv[0].endswith("bwrap"):
            return "bwrap"
        if any(a.endswith("haskap-forward.py") for a in argv[:4]):
            return "forward"
        if argv and "claude-code" in argv[0] and "--model" in argv:
            return "claude"
        if len(argv) > 2 and argv[2].endswith("mcp_bridge.py"):
            return "bridge"
        return "other"

    # The watching loop (see the class comment), until stopped.
    def _run(self) -> None:
        from tests.support import procs

        mine = os.getpid()
        while not self._stop.is_set():
            wanted = {label: [v.encode() for v in fn() if v] for label, fn in self.secrets.items()}
            argvs = procs.commands()
            for pid in procs.descendants(mine):
                argv = argvs.get(pid)
                if not argv:
                    continue
                try:
                    env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
                except OSError:
                    continue
                config = next((e.split(b"=", 1)[1].decode() for e in env
                               if e.startswith(b"CLAUDE_CONFIG_DIR=")), "")
                kind = self.kind(argv)
                self.kinds.add((kind, config))
                for label, values in wanted.items():
                    for e in env:
                        if any(v in e for v in values):
                            self.holds.add((kind, config, label))
                            self.where.setdefault((kind, config, label), e.split(b"=", 1)[0].decode()
                                                  + " in " + " ".join(argv)[:200])
                            self.all_hits.add((e.split(b"=", 1)[0].decode(), " ".join(argv)[:70]))
                    if any(v in a.encode() for v in values for a in argv):
                        self.holds.add((kind, config, label))
                        self.where.setdefault((kind, config, label), "argv: " + " ".join(argv)[:160])
            time.sleep(0.03)

    # Starts watching.
    def __enter__(self):
        self._t.start()
        return self

    # Stops watching (waits up to 5 s for the thread).
    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._t.join(5)


# A copy of the process environment.
def environ_snapshot() -> dict:
    return dict(os.environ)


# One journey's whole machine, under `root` (see the module comment). close() puts the process
# environment back, stops every server and every run the UI started, and removes what the world
# made outside `root`.
class JourneyWorld:
    # Starts the real UI server on the stand-ins, the GLM API stand-in, optionally the Kimi stand-in
    # (`kimi`) and the Claude Code world (`plans`), writes the child wrapper that names the stand-ins'
    # addresses, reroutes the UI's children to it, saves the GitHub token and selects the target.
    # Side effects: changes os.environ (restored by close); writes under `root` and a switches folder.
    # Errors: AssertionError when the GitHub target cannot be selected.
    def __init__(self, root: Path, *, plans: bool = False, port: int = 0,
                 script: Scripted | None = None, kimi: bool = False):
        from harness.github import client as gh_client
        from tests.support import standin, zai_standin

        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._environ = environ_snapshot()
        self._transport = gh_client.urllib_transport
        self.script = script or Scripted()
        self.closed = False
        for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", *SECRET_ENV,
                     "HASKAP_JOURNEY_BARE", "HASKAP_JOURNEY_HOLD", "HASKAP_PROVIDER_ENDPOINTS"):
            os.environ.pop(name, None)
        self.switches = standin.switches_dir("journey", self.root.name)
        # The real UI server, on the stand-ins (its GitHub, its sign-in, its
        # configuration); the child it starts is replaced below by the same
        # command with only the providers' addresses named.
        self.ui = standin.start_ui(self.root, self.switches, port=port)
        self.state = self.ui["state"]
        self.base = self.ui["base"]
        self.providers = self.ui["isolation"]["provider_standin"]
        self.providers.script = self.script.provider
        self.api = zai_standin.start()
        self.api.script = self.script.zai
        # The Kimi Platform stand-in, when a journey puts an agent on it.
        self.kimi_api = None
        upstream = {"glm": self.api.base}
        if kimi:
            from tests.support import kimi_standin

            self.kimi_api = kimi_standin.start()
            self.kimi_api.script = self.script.kimi
            upstream["kimi"] = self.kimi_api.base + "/v1"
        self.coding: JourneyCoding | None = None
        os.environ["HASKAP_TOOLCHAINS"] = str(_toolchains_root())
        os.environ["HASKAP_GLM_CODING_HOME"] = str(self.root / "glm-coding")
        os.environ["HASKAP_CLAUDE_CODE_HOME"] = str(self.root / "claude-code")
        if plans:
            self.coding = JourneyCoding(self.root / "claude-world", self.script)
            os.environ.update(self.coding.env())
        os.environ["HASKAP_JOURNEY_UPSTREAM"] = json.dumps(upstream)
        self.wrapper = self.switches / "journey_harness.py"
        self.wrapper.write_text(WRAPPER.format(root=str(ROOT)))
        self._reroute()
        # What a person has done before any task: the GitHub target (provider
        # keys are saved by `connect`; nothing is sent anywhere by saving).
        from harness.github import auth
        auth.save_token(standin.TOKEN)
        assert self.state.github_select(standin.FULL)["ok"]
        tickets = Path(self.state.tickets_root)
        tickets.mkdir(parents=True, exist_ok=True)
        self.freeze_env()

    # Records the environment this world needs as it stands, so apply_env can put it back in a test
    # that runs later (the suite gives every test its own state directories).
    def freeze_env(self) -> None:
        self.env_set = {k: v for k, v in os.environ.items() if self._environ.get(k) != v}
        self.env_cut = [k for k in self._environ if k not in os.environ]

    # Puts the frozen environment back for one test (monkeypatch undoes it).
    def apply_env(self, monkeypatch) -> None:
        for k, v in self.env_set.items():
            monkeypatch.setenv(k, v)
        for k in self.env_cut:
            monkeypatch.delenv(k, raising=False)

    # ---- the child process: the same command, the providers' addresses named

    # Makes the UI start its spec-turn, run, resume and publish children through the wrapper.
    def _reroute(self) -> None:
        wrapper = str(self.wrapper)

        # The same argv with `-m harness.cli` replaced by the wrapper for those commands.
        def mine(argv):
            argv = list(argv)
            if argv[1:3] == ["-m", "harness.cli"] and {"spec-turn", "run", "resume",
                                                       "publish"} & set(argv):
                argv[1:3] = [wrapper]
            return argv

        state = self.state
        cls_argv = type(state).cli_argv
        state.cli_argv = lambda *a, **kw: mine(cls_argv(state, *a, **kw))
        state.spawn = lambda argv, **kw: subprocess.Popen(mine(argv), **kw)

    # ---- the person's side

    # Saves the keys of `routes` the way a person saves them (the provider key store): nothing is sent.
    def connect(self, *routes: str) -> None:
        from harness.runtime import provider_keys
        from tests.support import kimi_standin, provider_standin, zai_standin
        from tests.support.zai_coding_world import KEY

        for r in routes:
            key = ({"glm": zai_standin.KEY, "glm-coding": KEY, "kimi": kimi_standin.PLATFORM_KEY}.get(r)
                   or provider_standin.GOOD.get(r))
            provider_keys.save(r, key)

    # Signs in with Claude through the pinned Claude Code's own sign-in command (its page simulated),
    # driven as a terminal would (claude_fixture.sign_in, docs/providers-policy.md).
    # Returns: the connected account.
    # Errors: AssertionError without the Claude Code world (`plans`) or when not connected after.
    def sign_in_claude(self) -> dict:
        from harness.subscription import claude_signin
        from tests.support.policy_lift import lifted

        assert self.coding is not None
        # Claude Code's own sign-in command, driven as a terminal would
        # (claude_fixture.sign_in, docs/providers-policy.md).
        with lifted("claude-code:signin_relay"):
            view = claude_signin.start()
            claude_signin.submit(self.coding.world.approve(view["url"]))
        account = claude_signin.account()
        assert account["state"] == "connected", claude_signin.view()
        return account

    # Saves agent profiles as a person does: `{profile id: (primary, [backups])}`, each choice
    # `{"route", "model"}`.
    def save_profiles(self, plan: dict) -> None:
        from harness.runtime import agent_profiles as ap
        from harness.workflow import agents

        rts = agents.static_routes()
        for pid, (primary, backups) in plan.items():
            ap.save(pid, primary, list(backups), rts=rts)

    # Writes the task a conversation would end with (the ticket the Task Planner would have written)
    # and saves the ready conversation that holds it.
    # Returns: its session id.
    def task(self) -> str:
        from harness.decide import spec_session

        tickets = Path(self.state.tickets_root)
        (tickets / TICKET_FILE).write_text(TICKET)
        s = spec_session.Session(session_id=spec_session.new_session_id(),
                                 objective="Count a partial last page in total_pages",
                                 status="ready")
        s.ticket_path = str(tickets / TICKET_FILE)
        spec_session.save(s, tickets)
        return s.session_id

    # The setup page's own resolution of the team from the saved profiles, an optional run-specific
    # edit, and the allowance approval the page asks for, checked as a workflow.
    # Returns: the checked definition.
    # Errors: AssertionError when the setup or the check fails.
    def setup(self, sid: str, *, stack: list[str] | None = None, builders: int = 1,
              variants: dict | None = None, edit=None, approve: bool = True) -> dict:
        from harness.workflow import stack as stack_mod

        setup = self.state.setup(sid, builders, variants=variants,
                                 stack=list(stack or stack_mod.DEFAULT))
        assert setup["ok"], setup
        params = setup["parameters"]
        params["allowance_approved"] = approve
        if edit:
            edit(params)
        checked = self.state.workflow_check(parameters=params, version=4)
        assert checked["ok"], [(p["path"], p["message"]) for p in checked.get("problems", [])]
        return checked["definition"]

    # Starts a run of `definition` on the task's ticket.
    # Returns: the run id.
    def start(self, definition: dict, *, request_id: str = "journey-run") -> str:
        run = self.state.start_run(ticket_path=TICKET_FILE, mode=definition["mode"],
                                   workflow=definition, request_id=request_id)
        assert "run_id" in run, run
        return run["run_id"]

    # Waits until the run's process has ended and its post-run validation is written.
    # Returns: the run directory.
    # Errors: AssertionError when the run does not end within `timeout`.
    def wait_end(self, run_id: str, timeout: float = 600) -> Path:
        from harness.decide import integrity
        from harness.record import run_dirs

        run_dir = self.state.runs_root / run_id
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if (run_dir / "audit.jsonl").exists() and not run_dirs.is_running(run_dir):
                break
            time.sleep(0.5)
        else:
            raise AssertionError(f"{run_id} did not end in {timeout}s")
        proc = self.state.started[run_id].process
        proc.wait(timeout=120)
        while time.monotonic() < deadline:
            if integrity.state(run_dir)["state"] != "pending":
                break
            time.sleep(0.5)
        return run_dir

    # The run's directory.
    def run_dir(self, run_id: str) -> Path:
        return self.state.runs_root / run_id

    # ---- what happened

    # The JSON lines of a run file (audit.jsonl by default); [] when it is missing.
    @staticmethod
    def records(run_dir: Path, name: str = "audit.jsonl") -> list[dict]:
        path = Path(run_dir) / name
        return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []

    # The run's audit events named `name`.
    def events(self, run_dir: Path, name: str) -> list[dict]:
        return [e for e in self.records(run_dir) if e.get("event") == name]

    # Requests the scripted hierarchies' agents made beyond their scripts.
    def custom_unscripted(self) -> list[str]:
        return [u for fn in self.script.custom for u in getattr(fn, "unscripted", [])]

    # The model requests the stand-ins answered (`route`: the connection, `role`: the engine role),
    # in order.
    def seen(self, route: str | None = None, role: str | None = None) -> list[dict]:
        return [r for r in self.script.log
                if route in (None, r["route"]) and role in (None, r["role"])]

    # What the stand-ins saw, one line per model request, in order.
    def transcript(self) -> list[str]:
        out = []
        for r in self.script.log:
            out.append(f"{r['route']:<11} {r['model']:<26} {r['role'] or '?':<22} "
                       f"{r['who'][:34]!r:<38} -> {r['tool']}")
        return out

    # ---- end

    # Stops the runs, the UI, the sign-in mailbox and every stand-in, restores the GitHub transport,
    # removes the switches folder and restores the process environment. Only the first call acts.
    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        from tests.support import standin

        with contextlib.suppress(Exception):
            standin.stop_runs(self.ui)
        for child in list(self.state.started.values()):
            with contextlib.suppress(Exception):
                child.process.wait(timeout=30)
        with contextlib.suppress(Exception):
            self.ui["httpd"].shutdown()
            self.ui["httpd"].server_close()
        with contextlib.suppress(Exception):
            standin.stop_signin(self.ui)
        if self.coding is not None:
            with contextlib.suppress(Exception):
                self.coding.close()
        with contextlib.suppress(Exception):
            self.api.release.set()
            self.api.shutdown()
            self.api.server_close()
        if self.kimi_api is not None:
            with contextlib.suppress(Exception):
                self.kimi_api.shutdown()
                self.kimi_api.server_close()
        with contextlib.suppress(Exception):
            self.providers.shutdown()
            self.providers.server_close()
        from harness.github import client as gh_client
        gh_client.urllib_transport = self._transport
        shutil.rmtree(self.switches, ignore_errors=True)
        os.environ.clear()
        os.environ.update(self._environ)


# The pinned toolchains root found before any state was isolated.
def _toolchains_root() -> Path:
    return TOOLCHAINS


# ------------------------------------------------------------------ reading the page


# The files under `root` that hold `secret` (as bytes), skipping paths with a part in `skip`.
def secret_in(root: Path, secret: str, *, skip=()) -> list[str]:
    needle = secret.encode()
    found = []
    for p in Path(root).rglob("*"):
        if not p.is_file() or any(s in p.parts for s in skip):
            continue
        try:
            if needle in p.read_bytes():
                found.append(str(p))
        except OSError:
            continue
    return found


# The journeys' screenshot folder, or None when no screenshot is wanted.
def shots_dir() -> Path | None:
    return _shots.shots_dir("journeys")


# Takes a screenshot into HASKAP_TEST_SHOTS when it is set (nothing otherwise).
# Inputs: target is a selector scrolled to (once the scroll has come to rest) first; full takes
#   the whole page.
def shot(page, name: str, *, target: str = "", full: bool = False) -> None:
    out = shots_dir()
    if out is None:
        return
    out.mkdir(parents=True, exist_ok=True)
    if target:
        # Shot once the scroll has come to rest (two equal reads) and the fonts are in.
        page.js(f"const e = document.querySelector({json.dumps(target)});"
                " if (e) { e.scrollIntoView({block: 'start'}); let last = null;"
                "   for (let i = 0; i < 50; i++) { await new Promise(r => setTimeout(r, 40));"
                "     const top = e.getBoundingClientRect().top; if (top === last) break; last = top; } }"
                " await document.fonts.ready; return 1")
    if full:
        page.screenshot(out / name, width=page.js("return innerWidth"))
    else:
        page.shot(out / name)


# ------------------------------------------------------------------ the setup page, driven

# The setup page of a task in a real browser, driven with the clicks a person makes (as
# tests/planning/test_team_tree_ui.py does): the editable team tree, the routing summary and Start.
class SetupPage:
    # Opens the setup page for session `sid`, signed in, and waits for it to settle.
    def __init__(self, page, world, sid: str):
        from tests.support import signin

        self.page, self.world, self.sid = page, world, sid
        signin.open_signed_in(page, world.ui, f"/#setup/{sid}")
        self.settled()

    # Waits until the team tree is drawn, not stale, and the routing summary is there.
    def settled(self) -> None:
        self.page.js("await until(() => document.querySelector('ul.agent-tree') && !document.querySelector("
                     "'ul.agent-tree.stale') && document.getElementById('routing')); return 1", timeout=120)

    # Scrolls to and clicks the element `selector` (waiting for it).
    def click(self, selector: str) -> None:
        self.page.js(f"const e = await until(() => document.querySelector({json.dumps(selector)}));"
                     " e.scrollIntoView({block: 'center'}); e.click(); return 1")

    # Opens an agent's controls (Edit).
    def edit(self, agent: str) -> None:
        self.click(f"#edit-{agent}")
        self.page.js(f"await until(() => document.getElementById('agent-edit-{agent}')); return 1")

    # Makes `agent` a lead with `profile` and waits for its lead tag.
    def make_lead(self, agent: str, profile: str) -> None:
        self.edit(agent)
        self.click(f"#lead-{agent}-{profile}")
        self.settled()
        self.page.js(f"await until(() => document.querySelector('li[data-agent=\"{agent}\"] > [data-part=agent-card]"
                     " [data-part=lead-tag]')); return 1")

    # Adds a helper template `profile` under `parent`.
    # Returns: the new agent's id.
    # Errors: AssertionError when not exactly one agent appears.
    def add_child(self, parent: str, profile: str) -> str:
        before = set(self.shape())
        self.edit(parent) if not self.page.js(
            f"return !!document.getElementById('add-child-{parent}')") else None
        self.page.js(f"const s = await until(() => document.getElementById('add-child-{parent}'));"
                     f" s.value = {json.dumps(profile)}; return s.value")
        self.click(f"#add-child-go-{parent}")
        self.settled()
        self.page.js(f"const before = {json.dumps(sorted(before))};"
                     " await until(() => [...document.querySelectorAll('li.agent-node')]"
                     ".some(li => !before.includes(li.dataset.agent))); return 1")
        new = [a for a in self.shape() if a not in before]
        assert len(new) == 1, (profile, new)
        return new[0]

    # Moves `agent` under `under` and waits until the tree shows it there.
    def move(self, agent: str, under: str) -> None:
        self.edit(agent) if not self.page.js(f"return !!document.getElementById('move-{agent}')") else None
        self.page.js(f"const s = await until(() => document.getElementById('move-{agent}'));"
                     f" s.value = {json.dumps(under)}; return s.value")
        self.click(f"#move-go-{agent}")
        self.settled()
        self.page.js(f"await until(() => document.querySelector('li[data-agent=\"{under}\"] ul.agent-children "
                     f"li[data-agent=\"{agent}\"]')); return 1")

    # Removes `agent` and waits until it is gone.
    def remove(self, agent: str) -> None:
        self.edit(agent) if not self.page.js(f"return !!document.getElementById('remove-{agent}')") else None
        self.click(f"#remove-{agent}")
        self.settled()
        self.page.js(f"await until(() => !document.querySelector('li[data-agent=\"{agent}\"]')); return 1")

    # Picks a model and connection for one entry of an agent's chain (this run only) and waits for its
    # edited tag.
    def choose(self, agent: str, slot: int, route: str, model: str) -> None:
        prefix = f"pick-{agent}-{slot}"
        if not self.page.js(f"return !!document.getElementById('{prefix}')"):
            self.edit(agent)
        self.page.js(f"const b = await until(() => document.getElementById('{prefix}')); b.scrollIntoView("
                     f"{{block: 'center'}}); b.click(); await until(() => document.getElementById('{prefix}-list')); return 1")
        option = f"#{prefix}-list [role=option][data-key=\"{route}::{model}\"]"
        self.page.js(f"const o = await until(() => document.querySelector({json.dumps(option)})); o.click(); return 1")
        self.settled()
        self.page.js(f"await until(() => document.querySelector('li[data-agent=\"{agent}\"] > [data-part=agent-card]"
                     " [data-part=edited-tag]')); return 1")

    # The nesting the page draws: {agent id: [child ids]}.
    def shape(self) -> dict:
        return self.page.js("""const out = {};
            for (const li of document.querySelectorAll('li.agent-node')) {
              out[li.dataset.agent] = [...li.querySelectorAll(':scope > ul.agent-children > li.agent-node')].map(x => x.dataset.agent); }
            return out""")

    # Each agent's card text, as the page shows it.
    def cards(self) -> dict:
        return self.page.js("""const out = {};
            for (const li of document.querySelectorAll('li.agent-node'))
              out[li.dataset.agent] = li.querySelector(':scope > [data-part=agent-card]').innerText;
            return out""")

    # Whether each agent's card is marked as changed for this run.
    def edited(self) -> dict:
        return self.page.js("""const out = {};
            for (const li of document.querySelectorAll('li.agent-node'))
              out[li.dataset.agent] = !!li.querySelector(':scope > [data-part=agent-card] [data-part=edited-tag]');
            return out""")

    # Presses Start (approving the allowance when the page asks) and waits for the run page.
    # Returns: the run's id. Sets `was_blocked` to whether Start waited for the allowance.
    def approve_and_start(self) -> str:
        from tests.support.ui_helpers import START

        # Start waits for the allowance approval a team with an API route needs.
        self.was_blocked = self.page.js(
            "const lim = document.getElementById('wf-allowance');"
            " return !!lim && !lim.value && document.getElementById('start').disabled")
        self.page.js(START + " return 1", timeout=120)
        self.page.js("await until(() => /^#run\\//.test(location.hash), 60000); return 1", timeout=90)
        return self.page.js("return location.hash.split('/')[1]")
