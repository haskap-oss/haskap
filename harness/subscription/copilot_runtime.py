# harness/subscription/copilot_runtime.py
# Purpose: Drives the pinned GitHub Copilot CLI (one `copilot -p` process per turn, in its own
#   sandbox) for turns on a GitHub Copilot plan, with Haskap's tools only.
# Used by: harness.subscription.broker (Session._start_copilot), tests/subscriptions/test_copilot_*.
#
# GitHub documents `-p` for running the CLI "in scripts, CI/CD pipelines, and automation
# workflows" and asks for minimal permissions (copilot-cli-docs in harness/catalog/models.yaml).
# Each turn is one process of the unmodified CLI (copilot_cli.command: bubblewrap, an empty
# home, its own folder only) with:
# * the role's instructions as a custom agent of the session's own
#   (``agents/haskap-<id>.agent.md``: its body, and ``tools: ["haskap/*"]``, Haskap's MCP tools
#   only; an empty list without them), chosen with ``--agent``;
# * Haskap's tools through Haskap's MCP bridge (``--additional-mcp-config``), allowed by name
#   (``--allow-tool haskap``), and the CLI's own tools denied (``--deny-tool`` for shell, write,
#   read, url and memory: "Deny rules win over every allow"); in -p mode a tool request no rule
#   allows is denied, never asked. Its built-in MCP servers, the working folder's instructions,
#   the ask-user tool, the temporary folder, its telemetry and its history sync are off.
# * in a session granted web search only, one tool of GitHub's own built-in MCP server,
#   ``web_search`` (named in the agent file and by ``--add-github-mcp-tool``, which gives that tool
#   in place of the server's others). The CLI reports each search with its query and, in its
#   result, ``citableSources``: the title, address and excerpt of each page it found (checked on
#   the pinned 1.0.119 against a local stand-in, 2026-12-15). Those are the search's results; the
#   answer GitHub's search wrote beside them is not read.
# * the session continued with ``--session-id`` (the CLI keeps it in its own folder).
# What the turn did is read from the CLI's JSONL output (``--output-format json``): each model
# request as it starts (``assistant.turn_start``) and its tokens (``assistant.usage``), each tool
# call (``tool.execution_start``/``_complete``), the answer (``assistant.message``), an error
# (``session.error``) and the end (``result``, with the premium requests it cost).
# The request grant: the CLI has no per-turn request limit (1.0.119), so Haskap holds it at the
# one hop it controls. The CLI's MCP bridge reaches Haskap's tool server only through the
# session's ``ToolGate``; a tool call's result goes on to the CLI only when the request it
# would go back in is within the turn's grant. At the grant the call is held (never passed on,
# never answered) and the process ended, so no request past the grant can follow a Haskap tool,
# however fast the CLI is. What Haskap cannot hold: a round in which the model calls only tools
# the CLI answers itself (one it was not given, or one of its own, denied by rule); the CLI
# sends the next request at once, with no hop of Haskap's in between. Haskap ends the process
# the moment such a call starts at the grant, which can be one request late; so each turn on
# this route reserves one request more than its grant in the run's ledger
# (models.yaml's request_bound for copilot, overshoot 1): the run's limit is never passed,
# at the cost of stopping up to one request early. A tool the CLI ran that is not Haskap's ends
# the turn as a broken boundary.

from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from harness.runtime import file_lock, run_control, winsock_unix
from harness.subscription import classify
from harness.subscription import copilot_cli as cli
from harness.subscription.codex_runtime import (
    BRIDGE,
    RpcError,
    RuntimeUnavailable,
    TurnResult,
)

PROVIDER = "copilot"
MCP_SERVER = "haskap"
# The CLI's built-in MCP servers: GitHub's, whose web search a session may be granted, and the
# other, always off.
SEARCH_SERVER, OTHER_SERVER = "github-mcp-server", "githubiq"
SEARCH_TOOL = "web_search"
# The CLI's own tools, denied by kind (`copilot help permissions`): every shell command, every
# file write and read by its built-in tools, every URL and memory.
DENIED = ("shell", "write", "read", "url", "memory")
# The CLI also tells the model of its "Session folder", for plans and other files of the session,
# which is in Haskap's folder for the CLI: the tools of a session with a workspace do not have it.
SESSION_FOLDER_NOTE = ("\n\nThe session folder named above is private to the program that carries "
                       "this conversation: your tools do not have it, so make no file there.")
# The custom agent prompt GitHub documents a limit for ("up to 30,000 characters"): longer
# instructions are given at the start of the session's first message instead.
AGENT_PROMPT_MAX = 30_000
# A prompt longer than this is piped on standard input (one argument is limited by the kernel).
ARG_MAX_TEXT = 100_000
# How long the gate waits for the CLI's own report of a Haskap tool call (its
# ``tool.execution_start``, written before the call is made) before holding the call unseen.
GATE_WAIT_S = 20.0


# Returns: The instruction to answer with one JSON object matching ``schema`` ("" without one):
#   -p has no structured-output option.
def schema_note(schema: dict | None) -> str:
    if not schema:
        return ""
    return ("\n\nWhen you have finished, reply with only one JSON object, with no other text, "
            "that matches this JSON schema:\n" + json.dumps(schema, separators=(",", ":")))


# Returns: The session's agent file: its name, Haskap's tools only (none without a tool server),
#   GitHub's web search when granted (``search``), and the instructions as its body when they fit GitHub's limit.
def agent_file(name: str, instructions: str, tools: bool, search: bool = False) -> str:
    body = instructions.strip()
    if len(body) > AGENT_PROMPT_MAX:
        body = "Follow the instructions given at the start of the first message."
    allowed = ([f"{MCP_SERVER}/*"] if tools else []) \
        + ([f"{SEARCH_SERVER}/{SEARCH_TOOL}"] if search else [])
    return ("---\n" f"name: {name}\n"
            "description: A Haskap role, with Haskap's tools only\n"
            f"tools: {json.dumps(allowed)}\n---\n"
            f"{body or 'Follow the instructions in the message.'}\n")


# The key a Haskap tool call is matched by: its tool and its arguments.
def _call_key(tool: str, arguments) -> tuple[str, str]:
    try:
        args = json.dumps(arguments if arguments is not None else {}, sort_keys=True)
    except (TypeError, ValueError):
        args = repr(arguments)
    return str(tool), args


# Haskap's tool server for one session, held at each turn's request grant. The CLI's MCP bridge
# connects to this socket (``path``, in a folder of its own) in place of Haskap's tool server;
# every line goes on to that server and back unchanged, except a ``tools/call`` whose result would
# go back to the model in a request past the turn's grant: that call is held (not passed on,
# never answered), ``held`` is set and the runtime ends the process. Which request a call's
# result would go in is read from the CLI's own report: the requests started when it reported
# the call (``started``, after ``request``); a call the CLI did not report within GATE_WAIT_S is
# held too (never one late).
class ToolGate:
    def __init__(self, upstream: Path):
        self.upstream = Path(upstream)
        self.dir = Path(tempfile.mkdtemp(prefix="hk-cop-"))
        os.chmod(self.dir, 0o700)
        self.path = self.dir / "tools.sock"
        # (Windows' own AF_UNIX there: harness.runtime.winsock_unix.)
        self._sock = winsock_unix.unix_listen(str(self.path), 8)
        os.chmod(self.path, 0o600)
        self._cv = threading.Condition()
        self._conns: list[socket.socket] = []
        self._closed = False
        self.held = threading.Event()
        self.grant: int | None = None
        self.requests = 0
        # Haskap tool calls the CLI reported and the gate has not yet matched:
        # (key, requests started when reported).
        self._reported: list[tuple[tuple[str, str], int]] = []
        self.passed = 0
        self.held_calls = 0
        threading.Thread(target=self._accept, daemon=True).start()

    # A new turn: ``grant`` requests (None: no bound).
    def begin(self, grant: int | None) -> None:
        with self._cv:
            self.grant = None if grant is None else max(1, int(grant))
            self.requests = 0
            self._reported = []
            self.held.clear()

    # The CLI started a model request. Calls it reported before it are answered by now (the
    # request carries their results), so any left unmatched were never made.
    def request(self) -> None:
        with self._cv:
            self.requests += 1
            self._reported = []
            self._cv.notify_all()

    # The CLI reported a call of Haskap's tool ``tool`` with ``arguments``.
    def started(self, tool: str, arguments) -> None:
        with self._cv:
            self._reported.append((_call_key(tool, arguments), self.requests))
            self._cv.notify_all()

    # The turn ended: a call still waiting is held.
    def end(self) -> None:
        with self._cv:
            self.grant = 0
            self._cv.notify_all()
        # Shut down, then closed (harness.runtime.served.close): a closed socket does not wake
        # the bridge thread blocked reading it, which would stay for the process's life.
        from harness.runtime import served

        for c in self._take_conns():
            served.close(c)

    def close(self) -> None:
        from harness.runtime import served

        self._closed = True
        self.end()
        served.close(self._sock)
        file_lock.rmtree(self.dir, ignore_errors=True)

    def _take_conns(self) -> list[socket.socket]:
        with self._cv:
            out, self._conns = self._conns, []
        return out

    # Whether the call ``params`` may go on: its result would go back in the request after the
    # one it was reported in, which must be within the grant.
    def admit(self, params: dict) -> bool:
        key = _call_key(params.get("name") or "", params.get("arguments"))
        deadline = time.monotonic() + GATE_WAIT_S
        with self._cv:
            while True:
                if self.held.is_set() or self.grant == 0:
                    break
                found = next((i for i, (k, _) in enumerate(self._reported) if k == key), None)
                if found is None:
                    found = next((i for i, (k, _) in enumerate(self._reported)
                                  if k[0] == key[0]), None)
                if found is not None:
                    _, sent = self._reported.pop(found)
                    if self.grant is None or sent < self.grant:
                        self.passed += 1
                        return True
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cv.wait(timeout=min(left, 0.5))
            self.held_calls += 1
            self.held.set()
            return False

    def _accept(self) -> None:
        while not self._closed:
            try:
                c, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    # Joins one bridge connection to Haskap's tool server, line by line towards the server.
    def _serve(self, c: socket.socket) -> None:
        try:
            up = winsock_unix.unix_connect(str(self.upstream))
        except OSError:
            with contextlib.suppress(OSError):
                c.close()
            return
        with self._cv:
            self._conns += [c, up]

        def back() -> None:
            with contextlib.suppress(OSError):
                while True:
                    data = up.recv(65536)
                    if not data:
                        break
                    c.sendall(data)
            with contextlib.suppress(OSError):
                c.shutdown(socket.SHUT_WR)

        threading.Thread(target=back, daemon=True).start()
        buf = b""
        with contextlib.suppress(OSError):
            while True:
                data = c.recv(65536)
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if self._passes(line):
                        up.sendall(line + b"\n")
        # Shut down, then closed: the thread copying back (blocked reading up) would not wake
        # on a close alone, and it and Haskap's side of the connection would stay.
        from harness.runtime import served

        for s in (up, c):
            served.close(s)

    # Whether one line from the CLI goes on: everything but a held ``tools/call``.
    def _passes(self, line: bytes) -> bool:
        try:
            msg = json.loads(line)
        except ValueError:
            return True
        if not isinstance(msg, dict) or msg.get("method") != "tools/call":
            return True
        return self.admit(msg.get("params") if isinstance(msg.get("params"), dict) else {})


# One role session on the GitHub Copilot CLI: ``start``, ``start_thread``/``resume_thread``,
# ``run_turn`` (one process each), ``close``; the same calls as ``codex_runtime.AppServer``.
class CopilotRuntime:
    # Inputs: ``instructions`` the role's system prompt; ``tools_socket`` Haskap's tool server
    #   for the session; ``on_item`` gets each completed ``mcpToolCall`` and the
    #   ``agentMessage``; ``context`` the call's context strategy; ``search`` refused (the
    #   session has no web search of its own here); ``workspace`` the folder the tools work in,
    #   which the CLI is run at the path of (an empty one, ``cli.placeholder_dir``; where it
    #   cannot be, the instructions name it).
    def __init__(self, *, instructions: str, tools_socket: Path | None = None, on_item=None,
                 search: bool = False, search_cap: int | None = None, search_budget=None,
                 context=None, workspace: Path | None = None, **_ignored):
        from harness.subscription import shown_folder

        self.workspace = workspace
        shown = cli.placeholder_dir(workspace) if workspace else None
        self.instructions = instructions + (SESSION_FOLDER_NOTE if workspace else "") \
            + ("" if shown else shown_folder.note(workspace))
        self.tools_socket = Path(tools_socket) if tools_socket else None
        self.on_item = on_item
        self.on_started = None
        self.search = bool(search)
        self.context = context
        # The searches this session may start (none limited unless a cap is given): counted as the
        # CLI reports each starting, the turn ended at the first one past them.
        from harness.subscription import search_cap as _cap

        self.allowance = _cap.Allowance(search_cap, budget=search_budget) if self.search else None
        self.boundary: dict = {}
        self.proc: subprocess.Popen | None = None
        self._plock = threading.Lock()
        self._cut = False
        self.gate: ToolGate | None = None
        self._name = "haskap-" + uuid.uuid4().hex[:12]
        self._threads: set[str] = set()
        self._first: dict[str, bool] = {}
        self.model = ""

    # ---- the session's own files

    def _dir(self) -> Path:
        return cli.copilot_home() / "sessions" / self._name

    def _agent_path(self) -> Path:
        return cli.agents_dir() / f"{self._name}.agent.md"

    # Checks the CLI can run, writes the session's agent file, MCP configuration and the
    # bridge, and records the session's ``boundary``. Sends nothing.
    # Returns: {"version"}.
    # Errors: RuntimeUnavailable.
    def start(self) -> dict:
        why = cli.refusal()
        if why:
            raise RuntimeUnavailable(why)
        try:
            cli.prepare_home()
        except OSError as exc:
            raise RuntimeUnavailable(f"the GitHub Copilot CLI's folder could not be prepared: "
                                     f"{exc}") from exc
        found = cli.installed() or {}
        d = self._dir()
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        self._agent_path().write_text(agent_file(self._name, self.instructions,
                                                 self.tools_socket is not None, self.search),
                                      encoding="utf-8")
        bridge = cli.copilot_home() / "mcp_bridge.py"
        if not bridge.is_file() or bridge.read_text(encoding="utf-8") != BRIDGE.read_text(encoding="utf-8"):
            bridge.write_text(BRIDGE.read_text(encoding="utf-8"), encoding="utf-8")
        if self.tools_socket is not None:
            # The CLI reaches Haskap's tools only through the session's gate (the request grant).
            if self.gate is None:
                self.gate = ToolGate(self.tools_socket)
            mcp = {"mcpServers": {MCP_SERVER: {
                "type": "local", "command": cli.system_python(),
                "args": ["-I", str(bridge), str(self.gate.path)], "tools": ["*"]}}}
            (d / "mcp.json").write_text(json.dumps(mcp, indent=1), encoding="utf-8")
        self.boundary = {"runtime": "copilot", "cli_version": str(found.get("version") or ""),
                         "sandbox": "bwrap", "writable": str(cli.copilot_home()),
                         "sockets": [str(self.gate.path)] if self.gate else [],
                         "tool_server": str(self.tools_socket) if self.tools_socket else "",
                         "request_gate": self.gate is not None,
                         "standin": bool(found.get("standin")), "native_tools": False,
                         "denied_tools": list(DENIED), "agent": self._name,
                         # The directory the model is told it works in (an empty one there).
                         "working_dir": str((cli.placeholder_dir(self.workspace)
                                             if self.workspace else None) or cli.work_dir()),
                         "working_dir_empty": True,
                         "mcp_command": (["python3", "-I", "mcp_bridge.py"]
                                         if self.tools_socket else []),
                         "credential_owner": "github-copilot-cli"}
        if self.context is not None:
            self.boundary["context"] = {"behaviour": self.context.behaviour,
                                        "working": self.context.working,
                                        "settings": dict(self.context.settings)}
        return {"version": self.boundary["cli_version"]}

    # Returns: {"id"}: a new session id (the CLI makes the session at its first turn).
    def start_thread(self, *, model: str, instructions: str) -> dict:
        self.model = model
        tid = str(uuid.uuid4())
        self._threads.add(tid)
        self._first[tid] = True
        return {"id": tid}

    # Returns: {"id"} of a session the CLI holds.
    # Errors: RpcError when the CLI has no record of it.
    def resume_thread(self, thread_id: str, *, model: str, instructions: str) -> dict:
        self.model = model
        try:
            uuid.UUID(str(thread_id))
        except ValueError:
            raise RpcError("resume", {"message": "not a GitHub Copilot session id"}) from None
        if not (cli.config_home() / "session-state" / str(thread_id)).is_dir():
            raise RpcError("resume", {"message": "the GitHub Copilot CLI has no such session"})
        self._threads.add(thread_id)
        self._first[thread_id] = False
        return {"id": thread_id}

    # ---- a turn

    # Returns: The CLI's arguments for one turn of ``thread_id``.
    def flags(self, thread_id: str, text: str, *, images: list[str], effort: str | None,
              usage_file: Path) -> list[str]:
        out = ["--no-auto-update", "--output-format", "json", "--session-id", thread_id,
               "--agent", self._name, "--no-ask-user",
               *(("--disable-mcp-server", OTHER_SERVER, "--add-github-mcp-tool", SEARCH_TOOL,
                  "--allow-tool", f"{SEARCH_SERVER}({SEARCH_TOOL})")
                 if self.search else ("--disable-builtin-mcps",)),
               "--no-custom-instructions", "--disallow-temp-dir", "--disable-client-telemetry",
               "--sync-session=off", "--no-color", "--log-level", "error",
               "--usage-output-file", str(usage_file)]
        if self.model:
            out += ["--model", self.model]
        if effort:
            out += ["--reasoning-effort", effort]
        mcp = self._dir() / "mcp.json"
        if self.tools_socket is not None and mcp.is_file():
            out += ["--additional-mcp-config", "@" + str(mcp), "--allow-tool", MCP_SERVER]
        for kind in DENIED:
            out += ["--deny-tool", kind]
        for p in images:
            out += ["--attachment", p]
        if len(text) <= ARG_MAX_TEXT:
            out += ["-p", text]
        return out

    # Runs one turn: ``inputs`` (text, and pictures as ``localImage`` paths in the CLI's folder).
    # Returns: The TurnResult: completed with the answer, or failed with its error (a Haskap
    #   stop: ``haskapRequestBound``, ``haskapTimeout``, ``haskapTurnedOff``, ``haskap_boundary``;
    #   else what the CLI reported).
    # ``on_text``, when given, gets the reply so far from the CLI's ``assistant.message_delta``
    # events ({messageId, deltaContent}), which ``--output-format json`` prints with its other
    # session events, streaming being the pinned 1.0.119's default (``--stream``; nothing is
    # added to its command line). A CLI that prints none never calls it (``_drive``).
    def run_turn(self, thread_id: str, inputs: list[dict], *, output_schema: dict | None,
                 effort: str | None = None, timeout: float = 5400,
                 cancelled=lambda: False, max_requests: int | None = None,
                 idle_seconds: float | None = None, on_text=None) -> TurnResult:
        out = TurnResult(turn_id=f"{thread_id}:{time.time_ns()}", status="inProgress")
        text = "\n\n".join(str(i.get("text") or "") for i in inputs if i.get("type") == "text")
        images = [str(i["path"]) for i in inputs if i.get("type") == "localImage" and i.get("path")]
        if self._first.get(thread_id) and len(self.instructions.strip()) > AGENT_PROMPT_MAX:
            text = f"Instructions:\n{self.instructions.strip()}\n\n---\n\n{text}"
        text += schema_note(output_schema)
        usage_file = self._dir() / f"usage-{uuid.uuid4().hex[:8]}.json"
        try:
            argv = cli.command(*self.flags(thread_id, text, images=images, effort=effort,
                                           usage_file=usage_file),
                               sockets=[self.gate.path] if self.gate else [],
                               workspace=self.workspace)
        except cli.Unavailable as exc:
            out.status, out.error = "failed", {"code": "haskapRuntimeUnavailable",
                                               "message": str(exc)}
            return out
        from harness.runtime.run_env import subprocess_env

        # (cli.env is built by subprocess_env already; passed through it at the spawn too.)
        extra = dict(self.context.settings) if self.context is not None else {}
        piped = len(text) > ARG_MAX_TEXT
        if self.gate is not None:
            self.gate.begin(max_requests)
        with self._plock:
            if self._cut:
                out.status, out.error = "failed", {"code": "haskapTurnedOff",
                                                   "message": "the connection was turned off"}
                return out
            try:
                self.proc = subprocess.Popen(
                    argv, stdin=subprocess.PIPE if piped else subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    env=subprocess_env(cli.env(**extra), harness_tools=False),
                    cwd=str(cli.work_dir()), start_new_session=True)
            except OSError as exc:
                out.status, out.error = "failed", {"code": "haskapRuntimeUnavailable",
                                                   "message": f"the GitHub Copilot CLI did not "
                                                              f"start: {exc}"}
                return out
            proc = self.proc
        if piped:
            def feed() -> None:
                with contextlib.suppress(OSError):
                    proc.stdin.write(text.encode())
                    proc.stdin.close()
            threading.Thread(target=feed, daemon=True).start()
        self._first[thread_id] = False
        try:
            return self._drive(proc, out, timeout, cancelled, max_requests, usage_file,
                               on_text)
        finally:
            if self.gate is not None:
                self.gate.end()
            with self._plock:
                if self.proc is proc:
                    self.proc = None
            usage_file.unlink(missing_ok=True)

    # Reads the turn's JSONL events to its end, stopping the process at the request grant, a
    # broken boundary, the time limit or a cancel. The reply so far goes to ``on_text``: each
    # top-level message's deltas (a sub-agent's, ``agentId``, and any after Haskap's stop are
    # skipped), a new message starting the draft again, since the answer is the last message.
    def _drive(self, proc, out: TurnResult, timeout, cancelled, max_requests,
               usage_file: Path, on_text=None) -> TurnResult:
        from harness.subscription import draft_text

        draft = draft_text.Draft(on_text)
        lines: queue.Queue = queue.Queue()
        err_tail: list[str] = []

        def read() -> None:
            for raw in proc.stdout:
                lines.put(raw)
            lines.put(None)

        def read_err() -> None:
            for raw in proc.stderr:
                err_tail[:] = (err_tail + [raw.decode("utf-8", "replace").strip()])[-6:]

        threading.Thread(target=read, daemon=True).start()
        threading.Thread(target=read_err, daemon=True).start()
        deadline = time.monotonic() + float(timeout)
        calls: dict[str, dict] = {}
        texts: list[str] = []
        stop: dict = {}
        # Why the account's policy keeps GitHub's server, and its search, off ("" when it does not).
        policy = ""
        bound = {"code": "haskapRequestBound",
                 "message": f"stopped at the request bound of {max_requests}"}

        # Whether the turn's requests reached its grant (the next would be past it).
        def at_grant() -> bool:
            return max_requests is not None and out.requests >= max(1, int(max_requests))

        result: dict | None = None
        session_error: dict | None = None
        while True:
            if not stop:
                if self._cut:
                    stop = {"code": "haskapTurnedOff", "message": "the connection was turned off"}
                elif cancelled():
                    stop = {"code": "haskapCancelled", "message": "the turn was cancelled"}
                elif time.monotonic() > deadline:
                    stop = {"code": "haskapTimeout",
                            "message": f"the turn did not end within {int(timeout)}s"}
                elif self.gate is not None and self.gate.held.is_set():
                    # A tool result would have gone back past the grant: held, the turn ends.
                    stop = bound
                if stop:
                    _end(proc)
            # The last delta of a burst, passed on once its quarter second is up.
            draft.tick()
            try:
                raw = lines.get(timeout=0.25)
            except queue.Empty:
                continue
            if raw is None:
                break
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            kind, data = ev.get("type"), ev.get("data") if isinstance(ev.get("data"), dict) else {}
            if kind == "assistant.turn_start":
                out.requests += 1
                if self.gate is not None:
                    self.gate.request()
                if stop and proc.poll() is None:
                    # A request after Haskap's stop: counted, and the process killed at once.
                    _end(proc, hard=True)
            elif kind == "assistant.usage":
                u = {"model": str(data.get("model") or ""),
                     "inputTokens": int(data.get("inputTokens") or 0),
                     "outputTokens": int(data.get("outputTokens") or 0),
                     "cachedInputTokens": int(data.get("cacheReadTokens") or 0)}
                out.request_usage.append(u)
            elif kind == "assistant.message_delta":
                # The reply so far, for the page only: never the turn's answer.
                if not stop and not ev.get("agentId") and not data.get("parentToolCallId"):
                    draft.add(data.get("deltaContent"), data.get("messageId"))
            elif kind == "assistant.message" and not data.get("parentToolCallId") and not stop:
                # (What it says after Haskap stopped it is not the turn's answer.)
                content = str(data.get("content") or "").strip()
                if content:
                    texts.append(content)
            elif kind == "tool.execution_start":
                cid = str(data.get("toolCallId") or "")
                server = str(data.get("mcpServerName") or data.get("mcpConfigServerName") or "")
                tool = str(data.get("mcpToolName") or data.get("toolName") or "")
                calls[cid] = {"tool": tool, "server": server,
                              "arguments": data.get("arguments") or {}}
                if self._is_search(server, tool):
                    if not self.allowance.start(cid):
                        self._over_allowance(cid, data.get("arguments") or {}, out)
                        calls.pop(cid, None)
                        if not stop:
                            from harness.subscription import search_cap

                            stop = {"code": search_cap.CODE,
                                    "message": search_cap.message(int(self.allowance.cap or 0))}
                            _end(proc)
                        continue
                    if self.on_started is not None:
                        self.on_started({"type": "webSearch", "id": cid, "status": "inProgress",
                                         "query": str((data.get("arguments") or {}).get("query")
                                                      or "")})
                if server == MCP_SERVER and self.gate is not None:
                    self.gate.started(tool, data.get("arguments") or {})
                if server != MCP_SERVER and at_grant() and not stop:
                    # A call the CLI answers itself, at the grant: its answer would go back in
                    # a request past it, with no hop of Haskap's to hold. Ended now (the route's
                    # reserve covers a request already on its way).
                    stop = bound
                    _end(proc)
                if server == MCP_SERVER and self.on_started is not None:
                    self.on_started({"type": "mcpToolCall", "id": cid, "tool": tool,
                                     "arguments": data.get("arguments") or {},
                                     "status": "inProgress"})
            elif kind == "tool.execution_complete":
                cid = str(data.get("toolCallId") or "")
                c = calls.pop(cid, {"tool": "", "server": "", "arguments": {}})
                ok = bool(data.get("success"))
                res = data.get("result") if isinstance(data.get("result"), dict) else {}
                body = str(res.get("content") or "")
                if self._is_search(c["server"], c["tool"]):
                    item = self._search_item(cid, c["arguments"], ok, res, data.get("error"))
                    out.items.append(item)
                    if self.on_item is not None:
                        self.on_item(item)
                    continue
                if c["server"] != MCP_SERVER:
                    if ok and not stop:
                        # A tool of the CLI's own ran: outside what Haskap allows.
                        stop = {"code": "haskap_boundary",
                                "message": f"the GitHub Copilot CLI ran its own tool "
                                           f"{c['tool'] or '(unnamed)'!r}, which Haskap does not "
                                           "allow"}
                        self.boundary["broken"] = stop["message"]
                        _end(proc)
                    continue
                failed = not ok
                why = ((data.get("error") or {}).get("message") if isinstance(
                    data.get("error"), dict) else "") or body
                item = {"type": "mcpToolCall", "server": MCP_SERVER, "id": cid,
                        "tool": c["tool"], "arguments": c["arguments"],
                        "status": "failed" if failed else "completed",
                        "error": {"message": str(why)[:400]} if failed else None,
                        "result": {"content": [{"type": "text", "text": body[:4000]}]}}
                out.items.append(item)
                if self.on_item is not None:
                    self.on_item(item)
                if at_grant() and not stop:
                    # The grant is used: the next request would be past it (a call the gate
                    # passed only within the grant; this holds a turn without one).
                    stop = bound
                    _end(proc)
            elif kind == "session.warning" and data.get("warningType") == "policy":
                policy = str(data.get("message") or "")[:400]
            elif kind == "session.error":
                session_error = {
                    "code": "copilot_" + str(data.get("errorType") or "error"),
                    "message": str(data.get("message") or "")[:400],
                    "errorType": str(data.get("errorType") or ""),
                    "errorCode": str(data.get("errorCode") or ""),
                    "statusCode": data.get("statusCode")}
            elif kind == "result":
                result = ev
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=10)
        if proc.poll() is None:
            _end(proc, hard=True)
        if self.search and policy and not any(i.get("type") == "webSearch" for i in out.items):
            # The account may not use GitHub's server: said as the search it could not run.
            item = self._search_item("policy", {}, False, {}, {"message": policy})
            out.items.append(item)
            if self.on_item is not None:
                self.on_item(item)
        usage = _usage_file(usage_file)
        out.usage = {"inputTokens": sum(u["inputTokens"] for u in out.request_usage),
                     "outputTokens": sum(u["outputTokens"] for u in out.request_usage),
                     "cachedInputTokens": sum(u["cachedInputTokens"] for u in out.request_usage)}
        premium = ((result or {}).get("usage") or {}).get("premiumRequests")
        if premium is None:
            premium = usage.get("totalPremiumRequestCost")
        if isinstance(premium, (int, float)):
            out.usage["premiumRequests"] = premium
        if isinstance(usage.get("totalNanoAiu"), (int, float)) and usage["totalNanoAiu"]:
            out.usage["aiCredits"] = usage["totalNanoAiu"] / 1e9
        out.text = texts[-1] if texts else ""
        if texts:
            item = {"type": "agentMessage", "text": out.text}
            if self.on_item is not None:
                self.on_item(item)
        out.collection = {"source": "copilot-jsonl", "answered": bool(texts),
                          "messages": len(texts)}
        if stop:
            out.status, out.error = "failed", stop
        elif session_error is not None:
            out.status, out.error = "failed", session_error
        elif result is not None and int(result.get("exitCode") or 0) == 0:
            out.status = "completed"
        else:
            code = (result or {}).get("exitCode", proc.returncode)
            out.status, out.error = "failed", {
                "code": "haskapRuntimeExited",
                "message": (f"the GitHub Copilot CLI ended with code {code}"
                            + (f": {' '.join(err_tail)[:300]}" if err_tail else ""))}
        return out

    # ---- web search

    # Whether a call of ``server``'s ``tool`` is the web search this session was granted.
    def _is_search(self, server: str, tool: str) -> bool:
        return self.search and server == SEARCH_SERVER and tool == SEARCH_TOOL

    # Returns: The record of search ``cid``: its query and, when it ran, the pages the CLI reports it
    #   found (``citableSources``), never a link only the answer beside them names; else why not.
    def _search_item(self, cid: str, arguments: dict, ok: bool, result: dict, error) -> dict:
        found = [{"title": str(s.get("title") or ""), "url": str(s.get("url") or ""),
                  "snippet": str(s.get("content") or "")}
                 for s in result.get("citableSources") or [] if isinstance(s, dict)]
        why = (error.get("message") if isinstance(error, dict) else "") or result.get("content")
        return self.allowance.stamp({
            "type": "webSearch", "id": cid, "query": str(arguments.get("query") or ""),
            "action": {"type": "search"}, "tool": f"{SEARCH_SERVER}/{SEARCH_TOOL}",
            "results": found if ok else None, "status": "completed" if ok else "failed",
            **({} if ok else {"error": {"message": str(
                why or "the search failed and the Copilot CLI gave no reason")[:400]}})})

    # Records search ``cid``, started past the session's allowance: no results are taken from it.
    def _over_allowance(self, cid: str, arguments: dict, out: TurnResult) -> None:
        from harness.subscription import search_cap

        item = search_cap.limit_item({"id": cid, "query": str(arguments.get("query") or "")},
                                     int(self.allowance.cap or 0),
                                     tool=f"{SEARCH_SERVER}/{SEARCH_TOOL}",
                                     run=self.allowance.why == "run")
        out.items.append(item)
        if self.on_item is not None:
            self.on_item(item)

    # ---- ending

    # Ends the running turn's process, if any.
    def interrupt(self, thread_id: str = "", turn_id: str = "") -> None:
        with self._plock:
            p = self.proc
        if p is not None:
            _end(p)

    # The connection was turned off or disconnected: no turn starts again; the running one ends.
    def cut(self) -> None:
        with self._plock:
            self._cut = True
            p = self.proc
        if p is not None:
            _end(p, hard=True)

    # Drops the session's own files (its agent and MCP configuration).
    def purge(self) -> None:
        self._agent_path().unlink(missing_ok=True)
        file_lock.rmtree(self._dir(), ignore_errors=True)
        if self.gate is not None:
            self.gate.close()
            self.gate = None

    def alive(self) -> bool:
        return not self._cut

    def close(self) -> None:
        self.interrupt()
        self.purge()


# Ends ``proc``'s process group: SIGINT first (the CLI's own clean stop), then SIGKILL.
def _end(proc: subprocess.Popen, hard: bool = False) -> None:
    if proc.poll() is not None:
        return
    with contextlib.suppress(OSError, ProcessLookupError):
        run_control.signal_popen_group(proc, run_control.KILL if hard else signal.SIGINT)
    if not hard:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError, ProcessLookupError):
                run_control.signal_popen_group(proc, run_control.KILL)


# Returns: The CLI's final usage file (``--usage-output-file``), or {}.
def _usage_file(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# Returns: What a failed turn was: a Haskap stop by its code; the CLI's ``session.error`` by its
#   ``errorType`` (authentication: the sign-in; quota: the plan's allowance; rate_limit: a rate
#   limit without a reset time; authorization or policy: the model is not enabled for the
#   account); else ambiguous. None for a completed turn.
def failure_of(result: TurnResult) -> classify.Failure | None:
    if result.status == "completed":
        return None
    e = result.error or {}
    code = str(e.get("code") or "")
    msg = str(e.get("message") or "the turn failed")
    if code == "haskapRequestBound":
        return classify.Failure(classify.BOUND, msg, None, "haskapRequestBound")
    if code == "haskap_boundary":
        return classify.Failure(classify.REFUSED, msg, None, code)
    if code in ("haskapTimeout", "haskapCancelled"):
        return classify.Failure(classify.ROLE, msg, None, code)
    if code == "haskapTurnedOff":
        return classify.Failure(classify.REFUSED, msg, None, code)
    if code in ("haskapRuntimeExited", "haskapRuntimeUnavailable"):
        return classify.Failure(classify.AMBIGUOUS, msg, None, code)
    kind = str(e.get("errorType") or "")
    status = e.get("statusCode") if isinstance(e.get("statusCode"), int) else None
    sub = str(e.get("errorCode") or "")
    if kind == "authentication":
        return classify.Failure(classify.AUTH, "GitHub refused the Copilot sign-in; sign in "
                                "again in Settings, Models.", status or 401,
                                "copilot_signin_refused")
    if kind == "quota":
        return classify.Failure(classify.EXHAUSTED, msg, status or 402,
                                "copilot_" + (sub or "quota"))
    if kind == "rate_limit":
        return classify.Failure(classify.RATE_UNKNOWN, msg, status or 429,
                                "copilot_" + (sub or "rate_limited"))
    if kind in ("authorization", "policy"):
        return classify.Failure(classify.UNSUPPORTED, msg, status or 403, "copilot_model_policy")
    if kind == "context_limit":
        return classify.Failure(classify.ROLE, msg, status, "haskapContextLimit")
    if isinstance(status, int) and status >= 500:
        return classify.Failure(classify.OUTAGE, msg, status, "copilot_service")
    return classify.Failure(classify.AMBIGUOUS, msg[:400], status, code or "copilot_error")
