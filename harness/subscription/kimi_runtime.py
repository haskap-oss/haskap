# harness/subscription/kimi_runtime.py
# Purpose: Drives the pinned Kimi Code CLI (``kimi acp``, ACP over stdio, in its own sandbox) for Kimi sign-in turns.
# Used by: harness.subscription.broker.
# Kimi documents ACP mode as the way another program drives the CLI's sessions and
# tool calls (kimi.com/code/docs/en/kimi-code-cli/reference/kimi-acp.html), with MCP
# servers given per session in ``session/new`` and ``session/load``, and agents whose
# ``tools`` allow-list names the tools they may use (.../customization/agents.html). The
# CLI calls the model with the account signed in with Continue with Kimi, from its own
# credential; Haskap never holds or sends that credential. Kimi Code is used this way
# in Haskap and in a run's roles alike. What Haskap adds is configuration
# through the CLI's own settings: no tools of its own (the global tool policy,
# ``kimi_server.prepare_home``, and the session's agent file each allow only Haskap's
# MCP tools, plus ``WebSearch`` in a session granted search; together they keep the
# pinned CLI's built-in tools out of every request); the role's instructions as the
# system prompt (the agent file's body, in a home of this session's own); every
# permission request answered by Haskap (Haskap's tools approved once, anything else
# rejected); no hidden retries (``KIMI_LOOP_MAX_ATTEMPTS_PER_STEP=1``); the turn's
# request grant as the CLI's own step limit (``KIMI_LOOP_MAX_STEPS_PER_TURN``); and its
# own sandbox (``kimi_server.jail_argv``: bubblewrap, or on a Mac Seatbelt with the Kimi gate
# as its only network, harness.subscription.kimi_macos). What each turn did is read from the CLI's
# own record of the session (``sessions/<dir>/<id>/agents/main/wire.jsonl``): tools
# offered (``llm.tools_snapshot``), each model request (``llm.request``) and its tokens
# (``step.end``), and how the turn ended (``turn.ended``). ACP's own answer says less:
# a turn the sign-in stopped still ends with ``end_turn``.

from __future__ import annotations

import base64
import contextlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness import paths
from harness.platform import native
from harness.runtime import file_lock, run_control
from harness.subscription import classify
from harness.subscription import kimi_server as ks
from harness.subscription.codex_runtime import (
    BRIDGE,
    RpcError,
    RuntimeUnavailable,
    TurnResult,
)

# What the CLI says read, and the turn followed (src/subscription/kimi_runtime.rs of the native library).
_RULES = native.part("kimi_runtime")

PROVIDER = "kimi-code-signin"
MCP_SERVER = "haskap"
TOOL_PREFIX = f"mcp__{MCP_SERVER}__"
ACP_VERSION = 1
# The session's main agent file: Haskap's role instructions as its body (the CLI's
# ``${name}`` placeholders kept literal), Haskap's tools only, ``WebSearch`` when the
# session was granted search, and no sub-agents.
def agent_file(instructions: str, search: bool = False) -> str:
    return _RULES.agent_file(instructions, search)


# The instruction to answer with one JSON object matching ``schema`` ("" without a
# schema): ACP has no structured-output field.
def schema_note(schema: dict | None) -> str:
    if not schema:
        return ""
    return ("\n\nWhen you have finished, reply with only one JSON object, with no other text, "
            "that matches this JSON schema:\n" + json.dumps(schema, separators=(",", ":")))


# A failure as Rust gives it: its fields, or the one ``limits.classify_http`` made.
def _failure(found) -> classify.Failure:
    return found if isinstance(found, classify.Failure) else classify.Failure(*found)


# What a failed turn was, from the CLI's own record of it (error name, code and the
# provider's HTTP status), else from the ACP error's message: a refused sign-in is
# AUTH, the request bound or step limit BOUND, an HTTP status through
# ``limits.classify_http`` for kimi-code, else AMBIGUOUS.
def classify_turn(error: dict | None, rpc_error: dict | None = None) -> classify.Failure:
    return _failure(_RULES.classify_turn(error, rpc_error))


# One ``kimi acp`` process for one role session: ``start``, sessions and turns,
# ``close``; the same calls as ``codex_runtime.AppServer``. Holds the session's search
# allowance and gate state, the running process's step limit (``steps``), sessions
# the CLI has a record of, prompts not yet answered, the boundary record, and
# ``on_item``/``on_started`` callbacks that get ``mcpToolCall`` and ``agentMessage``
# items. ``cut`` makes it unable to start again.
class AcpRuntime:
    # Sets up the session; nothing starts until ``start``.
    # Inputs: ``home`` is the session's own home (made by ``start`` when None);
    #   ``max_steps`` the CLI's step limit per turn; ``search``, ``search_cap``,
    #   ``search_budget``, ``search_strict`` the session's web search grant; ``context``
    #   the call's context strategy.
    def __init__(self, *, instructions: str, tools_socket: Path | None = None, on_item=None,
                 home: Path | None = None, max_steps: int | None = None,
                 search: bool = False, search_cap: int | None = None, search_budget=None,
                 search_strict: bool = False, context=None):
        self.instructions = instructions
        # How the conversation is kept inside the model's window
        # (harness.runtime.context_strategy.Strategy; None: the CLI's own
        # default): its reserve, and each step's output cap at the model's own.
        self.context = context
        # Web search granted to this session (``kimi_server.SEARCH_TOOL``).
        self.search = bool(search)
        # The searches the session may start: the CLI takes no cap, but runs
        # Haskap's hook before each one (``kimi_server.GATE_HOOK``), so each is
        # allowed or refused before it is sent (``_gate``); ``search_budget``
        # the run's searches left, shared with its other sessions
        # (``harness.subscription.search_cap``).
        from harness.subscription import search_cap as _cap

        self.allowance = _cap.Allowance(search_cap if search else None,
                                        search_budget if search else None)
        # Strict search limits (the grant's ``search_strict``):
        # search only once the hook answered a check
        # (``search_gate_check``), and turned off for the rest of the session
        # once a search runs without asking the hook, or no search is left
        # (``_withdraw``); ``withdrawn`` says why ("" while it is not).
        self.search_strict = bool(search_strict)
        self.withdrawn = ""
        self._gate_failed = ""
        self._threads: dict[str, tuple[str, str]] = {}
        self._reader: threading.Thread | None = None
        # This turn's searches, by the CLI's call id, as Haskap answered when
        # the CLI asked: allowed, or refused past the allowance.
        self._permitted: set[str] = set()
        self._refused: dict[str, dict] = {}
        self._gate_lock = threading.Lock()
        self.tools_socket, self.on_item = tools_socket, on_item
        # The CLI's own step limit for each turn (the call's request bound,
        # then each turn's grant); ``steps`` the one the running process was
        # started with: a turn granted another number starts it again with
        # that (``run_turn``).
        self.max_steps = max_steps
        self.steps: int | None = None
        # Sessions the CLI has a record of (prompted, or loaded from one): a
        # session never prompted is not kept by the CLI and cannot be loaded
        # in a new process; one made in its place is named in ``moved``.
        self._said: set[str] = set()
        self.moved: dict[str, str] = {}
        # Loaded sessions' working directories made again
        # (``_recorded_workdir``), removed with the process.
        self._remade: list[Path] = []
        self.proc: subprocess.Popen | None = None
        # The running process's identity (pid, start time, boot id), read when it started:
        # it alone is signalled (run_control.end_group), never a process that took its pid.
        self._ident: run_control.Identity | None = None
        self._next = 0
        self._wlock = threading.Lock()
        self._pending: dict[int, tuple[threading.Event, list]] = {}
        self._events: queue.Queue = queue.Queue()
        # Each session's prompts the CLI has not answered yet, oldest first
        # (``_read`` binds every update to one of them, ``run_turn``), and the prompt the CLI
        # answered last: its context report (``usage_update``) comes after that answer
        # (Kimi Code CLI 2.1.1 ``emitUsageUpdate``) and is that turn's.
        self._prompts = _RULES.Prompts()
        # Called with each tool call as the CLI announces it, before its result.
        self.on_started = None
        self._tag = threading.Lock()
        # Set once the CLI's output has ended (it exited or was killed).
        self._gone = threading.Event()
        self.stderr_tail: list[str] = []
        self.declined: list[str] = []
        self.mcp_servers: dict[str, str] = {}
        # The turn being sent and its grant (``_past_grant``).
        self._grant: dict | None = None
        self.boundary: dict = {}
        self.session_home: Path | None = home
        self.workdir: Path | None = None
        self.models: list[str] = []
        # Turned off (``cut``): the process is killed and no other starts.
        self._cut = False
        self._plock = threading.Lock()

    # The connection was turned off: kills the CLI's process tree and returns once none is
    # left; no process starts after this. A request already written is not recalled.
    def cut(self) -> None:
        with self._plock:
            self._cut = True
            p, ident = self.proc, self._ident
        if ident is not None:
            run_control.end_group(ident, grace=0, term=False)
        if p is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(timeout=5)

    # After ``cut`` on a Disconnect: removes the session's own home and working
    # directory. The CLI's sign-in is removed by its own logout afterwards.
    def purge(self) -> None:
        if self.session_home is not None:
            file_lock.rmtree(self.session_home.parent, ignore_errors=True)

    # ---- process

    # The context strategy's documented settings, or {}.
    def _settings(self) -> dict:
        return dict(self.context.settings) if self.context is not None else {}

    # Starts ``kimi acp`` in its sandbox: prepares the CLI's home for this session's
    # search and compaction, makes the session's home and working directory, checks the
    # search hook under strict limits (withdrawing search when it fails), writes the agent
    # file and the MCP bridge, sets the step limit (the call's bound, else
    # ``HASKAP_PLAN_MAX_REQUESTS``) and the per-step output cap (the configured output
    # bound and the model's own maximum, the smaller), then ``initialize``.
    # Returns: The CLI's ``initialize`` answer.
    # Errors: RuntimeUnavailable when not installed, refused outside stand-ins, the home
    #   cannot be set, turned off, or the CLI speaks another ACP version; RpcError through
    #   ``request``.
    def start(self) -> dict:
        found = ks.installed()
        if found is None:
            raise RuntimeUnavailable(f"Kimi Code CLI {ks.pinned_version()} is not installed: run "
                                     "./setup.sh install kimi-code")
        try:
            ks._refuse_outside_standins()
            cli = ks.prepare_home(self.search, self._settings())
        except ks.ServerError as exc:
            raise RuntimeUnavailable(str(exc)) from exc
        stamp = f"{int(time.time() * 1000)}-{os.getpid()}-{threading.get_ident()}"
        root = ks.kimi_code_home() / "sessions" / stamp
        self.session_home = root / "home"
        self.workdir = root / "work"
        for d in (root, self.session_home, self.workdir):
            d.mkdir(parents=True, exist_ok=True)
            os.chmod(d, 0o700)
        if self.search and self.search_strict:
            # The hook answers a check, run as the CLI runs it, or this
            # session searches not at all (``search_gate_check``).
            from harness.subscription import search_gate_check

            command = search_gate_check.hook_command((
                ks.hook_python(), "-I", str(ks.kimi_code_home() / ks.GATE_HOOK.name),
                str(ks.gate_root())))
            why = search_gate_check.check(
                command, ks.gate_root(), tool_name=ks.SEARCH_TOOL, id_key="tool_call_id",
                jail=lambda a: ks.jail_argv(a, ro=[], home=self.session_home,
                                            workdir=self.workdir, network=False),
                env=ks.hook_env())
            if why:
                self.withdrawn, self.search = why, False
                try:
                    cli = ks.prepare_home(False, self._settings())
                except ks.ServerError as exc:
                    raise RuntimeUnavailable(str(exc)) from exc
        agents = self.session_home / ".agents" / "agents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "agent.md").write_text(agent_file(self.instructions, self.search), encoding="utf-8")
        bridge = ks.kimi_code_home() / "mcp_bridge.py"
        if not bridge.is_file() or bridge.read_text(encoding="utf-8") != BRIDGE.read_text(encoding="utf-8"):
            bridge.write_text(BRIDGE.read_text(encoding="utf-8"), encoding="utf-8")
        self._bridge = bridge
        argv, ro = ks.cli_argv(found, "acp")
        bound = (str(int(self.max_steps)) if self.max_steps
                 else (paths.env("PLAN_MAX_REQUESTS", "") or ""))
        self.steps = int(bound) if bound.isdigit() else None
        # Haskap's configured output bound (``HASKAP_MAX_OUTPUT_TOKENS``) as the variable
        # Kimi documents: KIMI_MODEL_MAX_COMPLETION_TOKENS, "Hard cap on
        # max_completion_tokens per LLM step; applies to the kimi provider only"
        # (https://www.kimi.com/code/docs/en/kimi-code-cli/configuration/env-vars.html,
        # read 2026-10-11; the pinned 2.1.1 reads it into every request's limit).
        from harness.record.prices import owner_output_bound

        out_bound = owner_output_bound()
        # And the model's own maximum (the context strategy's figure, from the
        # capability registry): without a cap the CLI asks for its whole window.
        model_out = int(self._settings().get("KIMI_MODEL_MAX_COMPLETION_TOKENS") or 0)
        if model_out:
            out_bound = min(out_bound, model_out) if out_bound is not None else model_out
        env = ks._env(self.session_home, KIMI_LOOP_MAX_ATTEMPTS_PER_STEP="1",
                      KIMI_CODE_MODEL_CATALOG_REFRESH_ON_START="0",
                      **({"KIMI_LOOP_MAX_STEPS_PER_TURN": bound} if bound.isdigit() else {}),
                      **({"KIMI_MODEL_MAX_COMPLETION_TOKENS": str(out_bound)}
                         if out_bound is not None else {}))
        sockets = [self.tools_socket] if self.tools_socket is not None else []
        jailed = ks.jail_argv(argv, ro=ro, home=self.session_home, workdir=self.workdir,
                              sockets=sockets)
        self.boundary = {"sandbox": "sandbox-exec" if sys.platform == "darwin" else Path(jailed[0]).name,
                         "writable": str(ks.kimi_code_home()),
                         "sockets": [str(s) for s in sockets],
                         "tools_policy": list(ks.tools_enabled(self.search)),
                         "agent_tools": [TOOL_PREFIX + "*",
                                         *([ks.SEARCH_TOOL] if self.search else [])],
                         "search_tool": ks.SEARCH_TOOL if self.search else "",
                         "cli_version": found["version"],
                         "standin": bool(found.get("standin")),
                         "mcp_command": ["python3", "-I", "mcp_bridge.py"] if sockets else [],
                         "max_output_tokens": out_bound,
                         **({"search_strict": True} if self.search_strict else {}),
                         **({"search_withdrawn": self.withdrawn} if self.withdrawn else {})}
        with self._plock:
            if self._cut:
                raise RuntimeUnavailable("the connection was turned off")
            self.proc = ks._spawn(jailed, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env, cwd=str(self.workdir),
                                  text=True, encoding="utf-8", bufsize=1,
                                  start_new_session=True)
            # Read before anything can reap it.
            self._ident = run_control.identify(self.proc.pid)
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        threading.Thread(target=self._read_err, daemon=True).start()
        info = self.request("initialize", {
            "protocolVersion": ACP_VERSION,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                   "terminal": False},
            "clientInfo": {"name": "haskap", "title": "Haskap", "version": _version()}},
            # (Its sandbox's start, as the server's: longer on Windows, where the launch may
            # first wait on the computer's one access-list lock.)
            timeout=max(120, ks.START_SECONDS))
        if (info or {}).get("protocolVersion") != ACP_VERSION:
            raise RuntimeUnavailable("the Kimi Code CLI speaks another ACP version")
        del cli
        return info

    # Turns search off for the rest of this session (strict limits): the CLI's tools are
    # fixed for a running process, so it is started again without search.
    # Returns: The session to go on in (``_restart``).
    def _withdraw(self, why: str, thread_id: str = "") -> str:
        self.withdrawn, self._gate_failed = why, ""
        self.search = False
        return self._restart(thread_id)

    # Starts the CLI again with this session's settings as they are now and loads
    # ``thread_id`` in it (no model request: read from the CLI's record). A session never
    # prompted has no record: a new one takes its place (``moved``).
    # Returns: The session id to go on in.
    # Errors: Through ``start``, ``start_thread`` and ``resume_thread``.
    def _restart(self, thread_id: str = "") -> str:
        self.close()
        if self._reader is not None:
            self._reader.join(10)
        self._events, self._gone = queue.Queue(), threading.Event()
        self.start()
        if thread_id in self._threads:
            model, instructions = self._threads[thread_id]
            if thread_id not in self._said:
                new = str(self.start_thread(model=model, instructions=instructions)["id"])
                self.moved[thread_id] = new
                return new
            self.resume_thread(thread_id, model=model, instructions=instructions)
        return thread_id

    # Ends the CLI (closes its input, waits 5 s, then kills its process group and tree,
    # run_control.end_group) and removes this session's home and remade working
    # directories. The CLI keeps its record of the session.
    def close(self) -> None:
        p, ident, self.proc = self.proc, self._ident, None
        if p is None:
            return
        with contextlib.suppress(OSError):
            p.stdin.close()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            if ident is not None:
                run_control.end_group(ident, grace=0, term=False)
            p.wait(timeout=5)
        if self.session_home is not None:
            # The session's own home held only its agent file, and its
            # working directory nothing; the CLI keeps the session itself.
            file_lock.rmtree(self.session_home.parent, ignore_errors=True)
        for d in self._remade:
            file_lock.rmtree(d, ignore_errors=True)
        self._remade.clear()

    # Whether the CLI process is running.
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    # ---- wire

    # Writes one JSON-RPC line under the write lock.
    # Errors: RuntimeUnavailable when the CLI is not running.
    def _send(self, msg: dict) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise RuntimeUnavailable("the Kimi Code CLI is not running")
        with self._wlock:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()

    # Sends a JSON-RPC request and waits for its answer.
    # Returns: Its ``result``.
    # Errors: RpcError for an error answer (also when the CLI exits meanwhile);
    #   RuntimeUnavailable when none comes within ``timeout``; through ``_send``.
    def request(self, method: str, params: dict, timeout: float = 120):
        done: tuple[threading.Event, list] = (threading.Event(), [])
        with self._tag:
            self._next += 1
            rid = self._next
            self._pending[rid] = done
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        except BaseException:
            self._pending.pop(rid, None)
            raise
        if not done[0].wait(timeout):
            self._pending.pop(rid, None)
            raise RuntimeUnavailable(f"the Kimi Code CLI did not answer {method}")
        msg = done[1][0]
        if "error" in msg:
            raise RpcError(method, msg["error"])
        return msg.get("result")

    # Sends ``session/prompt`` and registers it as the session's open prompt. Its answer
    # arrives in the event queue (``_answered``) after every update sent before it.
    # Returns: The request id. Errors: through ``_send`` (the prompt is closed first).
    def _prompt(self, thread_id: str, prompt: list[dict]) -> int:
        with self._tag:
            self._next += 1
            rid = self._next
            self._prompts.sent(rid, thread_id)
            self._said.add(thread_id)
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": "session/prompt",
                        "params": {"sessionId": thread_id, "prompt": prompt}})
        except BaseException:
            self._prompts.settle(rid)
            raise
        return rid

    # Reads the CLI's output in order on one thread: answers its requests, hands responses
    # to waiting requests, and queues each ``session/update`` bound to the oldest
    # unanswered prompt of its session (the CLI runs one turn at a time per session, sends
    # a turn's updates before its answer and drops its events after; CLI 2.1.1). An update
    # with no prompt open belongs to no turn (``_after`` names the answer it followed). A
    # prompt's answer is queued as ``_answered`` behind its turn's updates. At the end
    # queues ``_exit`` and fails every pending request.
    def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                _RULES.take(self, self._prompts, line)
        except (OSError, ValueError):
            pass      # the pipe was closed under the reader: the CLI is gone
        self._prompts.clear()
        self._gone.set()
        self._events.put({"method": "_exit"})
        for waiting in list(self._pending.values()):
            waiting[1].append({"error": {"message": "the Kimi Code CLI exited"}})
            waiting[0].set()

    # Keeps the last 40 lines of the CLI's stderr.
    def _read_err(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr_tail = (self.stderr_tail + [line.rstrip()[:400]])[-40:]

    # Answers the CLI's requests: a permission for one of Haskap's tools is approved once,
    # unless the turn has sent its whole grant (then the turn is cancelled and the
    # permission answered ``cancelled``, so the tool never runs and no request follows);
    # every other permission is rejected, and any other method gets error -32601.
    def _answer(self, msg: dict) -> None:
        _RULES.answer(self, msg)

    # How long a permission waits for the CLI's record of its tool call.
    RECORD_WAIT = 5.0

    # ---- sessions and turns

    # The session's ``mcpServers``: Haskap's bridge, when the session has tools.
    def _mcp(self) -> list[dict]:
        if self.tools_socket is None:
            return []
        return [{"name": MCP_SERVER, "command": ks._system_python(),
                 "args": ["-I", str(self._bridge), str(self.tools_socket)], "env": []}]

    # Sets the session's mode (``default``) and model.
    # Errors: RpcError ``model_unavailable`` when the account does not list ``model``;
    #   through ``request``.
    def _configure(self, sid: str, model: str, opened: dict) -> None:
        values, listed = _RULES.listed(model, opened)
        self.models = values
        if listed is None:
            raise RpcError("session/set_config_option", {
                "message": f"{model} is not among the models this Kimi account lists "
                           f"({', '.join(values)})", "code": "model_unavailable"})
        self.request("session/set_mode", {"sessionId": sid, "modeId": "default"})
        self.request("session/set_config_option", {"sessionId": sid, "configId": "model",
                                                   "value": listed})

    # A new ACP session (``session/new``) on ``model``, with its search gate directory.
    # Returns: {"id"}. Errors: through ``request`` and ``_configure``.
    def start_thread(self, *, model: str, instructions: str) -> dict:
        assert self.workdir is not None
        opened = self.request("session/new", {"cwd": str(self.workdir), "mcpServers": self._mcp()},
                              timeout=180)
        sid = str(opened["sessionId"])
        self._configure(sid, model, opened)
        self._gate_dir(sid)
        self._threads[sid] = (model, instructions)
        return {"id": sid}

    # Makes again the working directory the CLI recorded for ``thread_id``, which went
    # with the process that made the session. The pinned 2.1.1 loads a session in that
    # directory whatever ``session/load`` names and starts its MCP servers there; with it
    # gone the start fails and the session has no Haskap tools. Only a directory inside
    # Haskap's own Kimi sessions is made.
    # Errors: RpcError ``workdir_elsewhere`` for a session recorded elsewhere (the broker
    #   then opens a new one).
    def _recorded_workdir(self, thread_id: str) -> None:
        p = self.journal(thread_id)
        try:
            cwd = str(json.loads((p.parents[2] / "state.json").read_text(encoding="utf-8"))["cwd"]) if p else ""
        except (OSError, ValueError, KeyError, TypeError):
            cwd = ""
        if not cwd:
            return   # not in the CLI's record: session/load says so
        here, ours = Path(cwd), ks.kimi_code_home() / "sessions"
        if here.parent.parent != ours or here.name != "work" or ".." in here.parts:
            raise RpcError("session/load", {
                "message": "the session was recorded outside Haskap's Kimi sessions, so its "
                           "tools cannot be given back to it", "code": "workdir_elsewhere"})
        if not here.is_dir():
            file_lock.mkdir_private(here, parents=True)
            self._remade.append(here.parent)

    # Loads a session the CLI recorded (``session/load``, its working directory made again
    # first) on ``model``.
    # Returns: {"id"}. Errors: through ``_recorded_workdir``, ``request``, ``_configure``.
    def resume_thread(self, thread_id: str, *, model: str, instructions: str) -> dict:
        assert self.workdir is not None
        self._recorded_workdir(thread_id)
        opened = self.request("session/load", {"sessionId": thread_id, "cwd": str(self.workdir),
                                               "mcpServers": self._mcp()}, timeout=180)
        self._configure(thread_id, model, opened or {})
        self._said.add(thread_id)
        self._gate_dir(thread_id)
        self._threads[thread_id] = (model, instructions)
        return {"id": thread_id}

    # The directory the CLI's search hook asks in for this session, made only for a
    # session granted search, so in any other session every search is blocked by the hook.
    def _gate_dir(self, thread_id: str) -> Path | None:
        if not self.search or not thread_id or "/" in thread_id or thread_id in (".", ".."):
            return None
        here = ks.gate_root() / thread_id
        file_lock.mkdir_private(here, parents=True, exist_ok=True)
        return here

    # Answers the CLI's search hook during a turn until ``stop``: a search is allowed while
    # the session's allowance (and the run's shared searches) has one left, taken as it is
    # allowed, before the CLI sends it; a late, foreign or repeated question, or one past
    # the allowance, gets the refusal text. Answers are written atomically.
    def _gate(self, here: Path, stop: threading.Event) -> None:
        _RULES.gate(self, here, stop)

    # Sends ``session/cancel``; a failure to send is ignored.
    def interrupt(self, thread_id: str, turn_id: str = "") -> None:
        with contextlib.suppress(RuntimeUnavailable, OSError):
            self._send({"jsonrpc": "2.0", "method": "session/cancel",
                        "params": {"sessionId": thread_id}})

    # The CLI's own record of the session (its ``wire.jsonl``), or None.
    def journal(self, thread_id: str) -> Path | None:
        return _RULES.journal(ks.cli_home() / "sessions", thread_id)

    # Runs one turn (``session/prompt``). First withdraws search under strict limits when
    # the hook failed open or none is left, and restarts the CLI when the turn's grant
    # differs from the running process's step limit. Reads the prompt's updates up to its
    # answer and the CLI's record of the turn; stops it (``session/cancel``) on
    # ``cancelled()``, at ``timeout``, at the request bound, after ``idle_seconds``
    # without a word, or for a search that did not ask the hook under strict limits; gives
    # up ``STOP_GRACE`` after asking to stop. A completed turn's answer is the text the CLI
    # recorded (for a JSON-answering role, the last step's answer, ``answer_step``).
    # ``on_text``, when given, gets the reply so far as the CLI streams it: the text of the
    # prompt's ``agent_message_chunk`` updates, which the turn reads anyway, all of the turn's
    # chunks together, as its answer is (``draft_text``). A CLI that sends none never calls it.
    # Returns: The TurnResult; failures, including a failed restart or prompt, are in it.
    # Errors: OSError reading an input image.
    def run_turn(self, thread_id: str, inputs: list[dict], *, output_schema: dict | None,
                 effort: str | None = None, timeout: float = 5400,
                 cancelled=lambda: False, max_requests: int | None = None,
                 idle_seconds: float | None = None, on_text=None) -> TurnResult:
        from harness.subscription import draft_text, idle_bound

        draft = draft_text.Draft(on_text)

        if self.search and self.search_strict:
            # Strict limits: the hook failed open in an earlier turn, or no
            # search is left for this session: none from now on.
            left = self.allowance.left()
            why = self._gate_failed or ("no search is left for this session"
                                        if left is not None and left <= 0 else "")
            if why:
                thread_id = self._withdraw(why, thread_id)
        if max_requests is not None and self.steps != max(1, int(max_requests)):
            # Each turn's grant is the CLI's own step limit, which
            # the CLI checks before each request (one per step, no retries),
            # however quickly the tools return; Haskap's stop below reads the
            # CLI's record after the fact, and under load landed up to three
            # requests late. The limit is fixed for a running process, which
            # is started again with it (``_restart``, no model request): a
            # session the CLI holds is loaded in it, with its tools
            # (``_recorded_workdir``), and one never prompted is replaced by a
            # new one. Haskap's hold at each tool's permission (``_past_grant``)
            # stays behind it.
            self.max_steps = max(1, int(max_requests))
            try:
                thread_id = self._restart(thread_id)
            except (RuntimeUnavailable, RpcError, OSError) as exc:
                return self._result(TurnResult(turn_id=f"{thread_id}:{time.time_ns()}",
                                               status="inProgress"), [],
                                    ("exit", {"message": str(exc) or "the Kimi Code CLI did not "
                                              "start again with the turn's request bound"}),
                                    "", {}, None, {"source": "none", "answered": False})
        self.boundary.pop("idle", None)
        # Every update of this prompt and every new line of the CLI's record
        # of the session is the turn being heard from (``idle_bound``); a
        # thought streams as ``agent_thought_chunk``.
        watch = idle_bound.Watch(idle_seconds)
        prompt: list[dict] = []
        for i, item in enumerate(inputs):
            if item.get("type") == "text":
                text = item["text"] + (schema_note(output_schema) if i == 0 else "")
                if text.startswith("/"):
                    # A leading slash is read as a command, not a message.
                    text = " " + text
                prompt.append({"type": "text", "text": text})
            elif item.get("type") == "localImage":
                p = Path(item["path"])
                mime = "image/jpeg" if p.suffix.lower() in (".jpg", ".jpeg") else "image/png"
                prompt.append({"type": "image", "mimeType": mime,
                               "data": base64.b64encode(p.read_bytes()).decode()})
        p = self.journal(thread_id)
        offset = p.stat().st_size if p is not None and p.exists() else 0
        out = TurnResult(turn_id=f"{thread_id}:{time.time_ns()}", status="inProgress")
        # This turn's searches, as Haskap answered when the CLI asked (``_gate``).
        with self._gate_lock:
            self._permitted, self._refused = set(), {}
        gate_stop = threading.Event()
        here = self._gate_dir(thread_id)
        if here is not None:
            for old in here.iterdir():
                old.unlink(missing_ok=True)
            threading.Thread(target=self._gate, args=(here, gate_stop), daemon=True).start()
        self._grant = ({"thread": thread_id, "offset": offset, "n": max(1, int(max_requests)),
                        "held": False} if max_requests is not None else None)
        try:
            rid = self._prompt(thread_id, prompt)
        except (RuntimeUnavailable, OSError, ValueError) as exc:
            gate_stop.set()
            self._grant = None
            return self._result(out, [], ("exit", {"message": str(exc) or
                                                       "the Kimi Code CLI is not running"}),
                                "", {}, None, {"source": "none", "answered": False})

        # The turn is read up to the CLI's answer to its prompt (the reader queues that answer
        # behind every update the CLI sent before it), then the CLI's own record of it.
        first_text = next((b["text"] for b in prompt if b.get("type") == "text"), "")
        _RULES.follow(self, thread_id, out, rid, first_text, offset, bool(output_schema),
                      max_requests, timeout, cancelled, watch, draft, gate_stop.set)
        return out

    # How long the CLI has to answer a prompt once it was asked to stop (a
    # cancel, the time limit, the request bound) before the turn gives up.
    STOP_GRACE = 60.0
    # How long, once the CLI answered, its record has to show the turn's end.
    RECORD_GRACE = 10.0
    # How long, once the turn's end is on record, its context report may take.
    REPORT_GRACE = 1.0

    # Completes ``out`` from the turn's records: the answer and what was said around it,
    # compactions, request count and usage, tool and search items (searches refused when
    # the hook asked, or run without asking), the tools offered (anything but Haskap's and
    # a granted ``WebSearch`` fails the turn as ``haskapToolBoundary``), and the status and
    # error from how the turn ended or was stopped.
    # Returns: ``out``.
    def _result(self, out: TurnResult, records: list[dict], answer: tuple, text: str,
                stop_note: dict, ended: dict | None, collection: dict, *,
                turn_no=None, narration: str = "") -> TurnResult:
        _RULES.result(self, out, records, answer, text, stop_note, ended, collection, turn_no,
                      narration)
        return out


# The CLI's WebSearch calls in its session record (``tool.call`` and ``tool.result``
# loop events), of turn ``turn_no`` when given, as ``webSearch`` items: query, the text
# the model was given (at most 20,000 characters), and whether it failed.
def search_items(records: list[dict], turn_no=None) -> list[dict]:
    return _RULES.search_items(records, turn_no)


# (what was said around the answer, the answer) of turn ``turn_no``'s recorded
# ``text``, for a role that answers in one JSON object: the whole text when it is one;
# else the last step's text when it is one and the steps make up the whole; else the
# one JSON object the last step gives with a few words around it (``answer_text.find``);
# else ("", the whole text).
def answer_step(records: list[dict], turn_no, text: str) -> tuple[str, str]:
    return _RULES.answer_step(records, turn_no, text)


# What a failed turn was: Haskap's own stop codes first (request bound, time limit,
# idle bound, runtime exited, tool boundary, search limit), else ``classify_turn``
# from the CLI's record and the ACP error. None for a completed turn.
def failure_of(result: TurnResult) -> classify.Failure | None:
    found = _RULES.failure_of(result)
    return None if found is None else _failure(found)


# The client version the CLI is told.
def _version() -> str:
    from harness.subscription.codex_runtime import _haskap_version

    return _haskap_version()
