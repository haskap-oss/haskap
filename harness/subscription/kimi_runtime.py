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
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness import paths
from harness.runtime import file_lock, run_control
from harness.subscription import classify
from harness.subscription import kimi_server as ks
from harness.subscription.codex_runtime import (
    BRIDGE,
    RpcError,
    RuntimeUnavailable,
    TurnResult,
)

PROVIDER = "kimi-code-signin"
MCP_SERVER = "haskap"
TOOL_PREFIX = f"mcp__{MCP_SERVER}__"
ACP_VERSION = 1
# The CLI's own placeholders in an agent file's body (``${name}``); a role's
# instructions never use them, and any that appear are kept literal.
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_STATUS = re.compile(r"^(\d{3})\s+(.*)$", re.DOTALL)


# The session's main agent file: Haskap's role instructions as its body (the CLI's
# ``${name}`` placeholders kept literal), Haskap's tools only, ``WebSearch`` when the
# session was granted search, and no sub-agents.
def agent_file(instructions: str, search: bool = False) -> str:
    body = _PLACEHOLDER.sub(lambda m: "$⁠{" + m.group(1) + "}", instructions.strip())
    tools = [TOOL_PREFIX + "*", *([ks.SEARCH_TOOL] if search else [])]
    return ("---\nname: agent\ndescription: A Haskap role, with Haskap's tools only\n"
            f"override: true\ntools: {json.dumps(tools)}\nsubagents: []\n---\n"
            f"{body or 'Follow the instructions in the message.'}\n")


# The instruction to answer with one JSON object matching ``schema`` ("" without a
# schema): ACP has no structured-output field.
def schema_note(schema: dict | None) -> str:
    if not schema:
        return ""
    return ("\n\nWhen you have finished, reply with only one JSON object, with no other text, "
            "that matches this JSON schema:\n" + json.dumps(schema, separators=(",", ":")))


# What a failed turn was, from the CLI's own record of it (error name, code and the
# provider's HTTP status), else from the ACP error's message: a refused sign-in is
# AUTH, the request bound or step limit BOUND, an HTTP status through
# ``limits.classify_http`` for kimi-code, else AMBIGUOUS.
def classify_turn(error: dict | None, rpc_error: dict | None = None) -> classify.Failure:
    from harness.providers.limits import classify_http

    e = error or {}
    status = (e.get("details") or {}).get("statusCode")
    message = str(e.get("message") or "")
    if status is None and rpc_error:
        m = _STATUS.match(str(rpc_error.get("message") or "").split(": ", 1)[-1])
        if m:
            status, message = int(m.group(1)), m.group(0)
    if e.get("name") == "OAuthUnauthorizedError" or (
            status is None and "auth" in str(e.get("code") or "").lower()):
        return classify.Failure(classify.AUTH, "The Kimi sign-in was refused; sign in again "
                                               "with Continue with Kimi.", 401, "kimi_signin_refused")
    if e.get("code") == "haskap_request_bound":
        return classify.Failure(classify.BOUND, message, None, "haskapRequestBound")
    if isinstance(status, int):
        m = _STATUS.match(message)
        text = m.group(2) if m else message
        f = classify_http("kimi-code", status, {"error": {"message": text}})
        if f is not None:
            return f
    if e.get("code") in ("max_steps", "loop.max_steps_exceeded") or e.get("name") == "MaxStepsReached":
        return classify.Failure(classify.BOUND, "stopped at the request bound: " + message,
                                None, "haskapRequestBound")
    detail = message or str((rpc_error or {}).get("message") or "the turn failed without a reason")
    return classify.Failure(classify.AMBIGUOUS, detail[:400])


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
        # (``_read`` binds every update to one of them, ``run_turn``).
        self._open_prompts: dict[str, list[int]] = {}
        self._prompt_ids: set[int] = set()
        # Each prompt's session, and each session's prompt the CLI answered
        # last: its context report (``usage_update``) comes after that answer
        # (Kimi Code CLI 2.1.1 ``emitUsageUpdate``) and is that turn's.
        self._prompt_sid: dict[int, str] = {}
        self._answered_last: dict[str, int] = {}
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
            self._prompt_ids.add(rid)
            self._prompt_sid[rid] = thread_id
            self._open_prompts.setdefault(thread_id, []).append(rid)
            self._said.add(thread_id)
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": "session/prompt",
                        "params": {"sessionId": thread_id, "prompt": prompt}})
        except BaseException:
            self._settle_prompt(rid)
            raise
        return rid

    # Closes prompt ``rid``. Returns False when it was not open.
    def _settle_prompt(self, rid: int) -> bool:
        with self._tag:
            if rid not in self._prompt_ids:
                return False
            self._prompt_ids.discard(rid)
            for rids in self._open_prompts.values():
                if rid in rids:
                    rids.remove(rid)
            return True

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
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "id" in msg and "method" in msg:
                    self._answer(msg)
                elif "id" in msg:
                    if self._settle_prompt(msg["id"]):
                        with self._tag:
                            sid = self._prompt_sid.pop(msg["id"], None)
                            if sid is not None:
                                self._answered_last[sid] = msg["id"]
                        self._events.put({"method": "_answered", "id": msg["id"], "message": msg})
                        continue
                    waiting = self._pending.pop(msg["id"], None)
                    if waiting is not None:
                        waiting[1].append(msg)
                        waiting[0].set()
                else:
                    if msg.get("method") == "session/update":
                        sid = str((msg.get("params") or {}).get("sessionId") or "")
                        with self._tag:
                            rids = self._open_prompts.get(sid) or []
                            msg["_prompt"] = rids[0] if rids else None
                            # With no prompt open: after which answer it came.
                            msg["_after"] = None if rids else self._answered_last.get(sid)
                    self._events.put(msg)
        except (OSError, ValueError):
            pass      # the pipe was closed under the reader: the CLI is gone
        with self._tag:
            self._open_prompts.clear()
            self._prompt_ids.clear()
        self._gone.set()
        self._events.put({"method": "_exit"})
        for _rid, waiting in list(self._pending.items()):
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
        method = msg.get("method", "")
        params = msg.get("params") or {}
        if method == "session/request_permission":
            title = str((params.get("toolCall") or {}).get("title") or "")
            ok = title.startswith(TOOL_PREFIX)
            if ok and self._past_grant(params):
                # The turn has sent all it was granted and the model asked for
                # a tool: the turn is cancelled and the tool never runs, so no
                # request follows it (ACP: a client answers a permission it
                # holds at a cancel with ``cancelled``).
                self.interrupt(str(params.get("sessionId") or ""))
                self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {
                    "outcome": {"outcome": "cancelled"}}})
                return
            if not ok:
                self.declined.append(title or method)
            option = "approve_once" if ok else "reject"
            offered = {o.get("optionId") for o in params.get("options") or []}
            if option not in offered:
                option = "reject" if "reject" in offered else next(iter(offered), "reject")
            self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "outcome": {"outcome": "selected", "optionId": option}}})
            return
        self.declined.append(method)
        self._send({"jsonrpc": "2.0", "id": msg["id"],
                    "error": {"code": -32601, "message": "not supported by Haskap"}})

    # How long a permission waits for the CLI's record of its tool call.
    RECORD_WAIT = 5.0

    # Whether the turn asking for a tool has already sent its grant: the ``llm.request``
    # records in the CLI's session record before this permission's ``interaction.request``
    # (waited for up to ``RECORD_WAIT``; without it, the requests recorded by then). Once
    # true it stays true for the turn.
    def _past_grant(self, params: dict) -> bool:
        g = self._grant
        if g is None or str(params.get("sessionId") or "") != g["thread"]:
            return False
        if g["held"]:
            return True
        call = str((params.get("toolCall") or {}).get("toolCallId") or "")
        call = call.split(":", 1)[1] if ":" in call else call
        until = time.monotonic() + self.RECORD_WAIT
        while True:
            sent, found = 0, False
            p = self.journal(g["thread"])
            try:
                with open(p, "rb") as fh:
                    fh.seek(g["offset"])
                    raw = fh.read()
            except (OSError, TypeError):
                raw = b""
            for line in raw.splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("type") == "interaction.request" and str(r.get("toolCallId")) == call:
                    found = True
                    break
                sent += r.get("type") == "llm.request"
            if found or time.monotonic() >= until:
                break
            time.sleep(0.005)
        g["held"] = sent >= g["n"]
        return g["held"]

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
        options = next((o for o in (opened or {}).get("configOptions") or []
                        if o.get("id") == "model"), None)
        values = [str(v.get("value")) for v in (options or {}).get("options") or []]
        self.models = values
        if values and model not in values:
            # The CLI lists each model under its provider ("kimi-code/kimi-for-coding"); a
            # re-hosted entry's client names it bare ("kimi-for-coding"), as its request's model:
            # the one listed model of that name is the one meant.
            same = [v for v in values if v.rsplit("/", 1)[-1] == model]
            if len(same) == 1:
                model = same[0]
        if values and model not in values:
            raise RpcError("session/set_config_option", {
                "message": f"{model} is not among the models this Kimi account lists "
                           f"({', '.join(values)})", "code": "model_unavailable"})
        self.request("session/set_mode", {"sessionId": sid, "modeId": "default"})
        self.request("session/set_config_option", {"sessionId": sid, "configId": "model",
                                                   "value": model})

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
        while True:
            for ask in sorted(here.glob("ask-*.json")):
                answer = here / ("answer-" + ask.name[len("ask-"):-len(".json")])
                if answer.exists():
                    continue
                try:
                    q = json.loads(ask.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                cid = _call_id(q.get("tool_call_id"))
                from harness.subscription import search_gate_check

                with self._gate_lock:
                    # Too late for the hook to read a yes: refused, nothing taken.
                    ok = (not search_gate_check.late(ask) and q.get("tool_name") == ks.SEARCH_TOOL
                          and bool(cid)
                          and cid not in self._permitted and cid not in self._refused
                          and self.allowance.start(cid))
                    if ok:
                        self._permitted.add(cid)
                    elif cid:
                        args = q.get("tool_input") if isinstance(q.get("tool_input"), dict) else {}
                        self._refused[cid] = {"id": cid, "query": str(args.get("query") or ""),
                                              "run": self.allowance.why == "run"}
                tmp = answer.with_suffix(".tmp")
                tmp.write_text("allow" if ok else self.allowance.note(), encoding="utf-8")
                tmp.replace(answer)
            if stop.wait(0.02):
                return

    # Whether this turn's ``records`` hold the result of a WebSearch Haskap was not asked
    # about (the hook failed open).
    def _unasked(self, records: list[dict]) -> bool:
        with self._gate_lock:
            known = self._permitted | set(self._refused)
        return any(item["status"] != "inProgress" and item["id"] not in known
                   for item in search_items(records))

    # Sends ``session/cancel``; a failure to send is ignored.
    def interrupt(self, thread_id: str, turn_id: str = "") -> None:
        with contextlib.suppress(RuntimeUnavailable, OSError):
            self._send({"jsonrpc": "2.0", "method": "session/cancel",
                        "params": {"sessionId": thread_id}})

    # The CLI's own record of the session (its ``wire.jsonl``), or None.
    def journal(self, thread_id: str) -> Path | None:
        found = sorted((ks.cli_home() / "sessions").glob(f"*/{thread_id}/agents/main/wire.jsonl"))
        return found[0] if found else None

    # The complete JSON lines of the session's record after ``offset``, and the offset
    # after the last one.
    def _new_lines(self, thread_id: str, offset: int) -> tuple[list[dict], int]:
        p = self.journal(thread_id)
        if p is None:
            return [], offset
        try:
            with open(p, "rb") as fh:
                fh.seek(offset)
                raw = fh.read()
        except OSError:
            return [], offset
        end = raw.rfind(b"\n") + 1
        out = []
        for line in raw[:end].splitlines():
            with contextlib.suppress(ValueError):
                out.append(json.loads(line))
        return out, offset + end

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
        calls: dict[str, dict] = {}
        text_parts: list[str] = []
        records: list[dict] = []
        stop_note: dict = {}
        foreign = {"updates": 0}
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
            return self._result(out, records, ("exit", {"message": str(exc) or
                                                       "the Kimi Code CLI is not running"}),
                                "", stop_note, None, {"source": "none", "answered": False})

        # Takes one queued update of this prompt: text chunks, tool calls (stopping the turn
        # at the bound before a tool runs), tool results as ``mcpToolCall`` items, and context
        # reports. Updates of other prompts are counted as foreign.
        def handle(msg: dict) -> None:
            if msg.get("method") != "session/update":
                return
            if msg.get("_prompt") != rid:
                # Another prompt's (one given up on before its answer came),
                # or no prompt's: a replayed history, a report after an answer.
                foreign["updates"] += 1
                return
            up = (msg.get("params") or {}).get("update") or {}
            kind = up.get("sessionUpdate")
            watch.heard(str(kind or "session/update"))
            if kind == "tool_call" and up.get("toolCallId"):
                watch.tool_started(str(up["toolCallId"]))
                if max_requests is not None and not stop_note and at_bound(fresh=True):
                    # A tool call past the bound: stopped now, before it runs
                    # and before another request (a quick tool would let the
                    # CLI go on before the loop below reads the journal).
                    stop("bound")
            elif kind == "tool_call_update" and up.get("status") in ("completed", "failed"):
                watch.tool_ended(str(up.get("toolCallId")))
            if kind == "agent_message_chunk":
                c = up.get("content") or {}
                if c.get("type") == "text":
                    text_parts.append(c.get("text") or "")
                    # The reply so far, for the page (a chunk that is not text is skipped).
                    draft.add(c.get("text"))
            elif kind == "tool_call":
                calls[str(up.get("toolCallId"))] = {"tool": up.get("title") or "", "arguments": {}}
                if self.on_started is not None and up.get("toolCallId"):
                    self.on_started({"type": "mcpToolCall", "id": str(up["toolCallId"]),
                                     "tool": str(up.get("title") or "").removeprefix(TOOL_PREFIX),
                                     "arguments": up.get("rawInput") if isinstance(
                                         up.get("rawInput"), dict) else {},
                                     "status": "inProgress"})
            elif kind == "tool_call_update":
                c = calls.setdefault(str(up.get("toolCallId")), {"tool": up.get("title") or ""})
                if up.get("title"):
                    c["tool"] = up["title"]
                if isinstance(up.get("rawInput"), dict):
                    c["arguments"] = up["rawInput"]
                    refused = self._refused.get(_call_id(up.get("toolCallId")))
                    if refused is not None:
                        refused["query"] = str(up["rawInput"].get("query") or "")
                if up.get("status") in ("completed", "failed"):
                    raw = up.get("rawOutput")
                    item = {"type": "mcpToolCall", "server": MCP_SERVER,
                            "id": str(up.get("toolCallId")),
                            "tool": str(c.get("tool") or "").removeprefix(TOOL_PREFIX),
                            "arguments": c.get("arguments") or {}, "status": up["status"],
                            "error": None if up["status"] == "completed" else {"message": str(raw)[:400]},
                            "result": {"content": [{"type": "text", "text": str(raw or "")[:4000]}]}}
                    out.items.append(item)
                    if self.on_item is not None:
                        self.on_item(item)
            elif kind == "usage_update":
                _context_report(out, up)

        # Cancels the turn and notes why and when.
        def stop(kind: str) -> None:
            self.interrupt(thread_id)
            stop_note.update(kind=kind, at=time.monotonic())

        # Whether the turn reached its request bound and the model asked for more: as many
        # step ends as the bound, the last for a tool (for a bound of one, any tool call),
        # read from every step end read so far.
        def at_bound(fresh: bool = False) -> bool:
            nonlocal offset
            if fresh:
                new, offset = self._new_lines(thread_id, offset)
                records.extend(new)
            if max_requests == 1 and fresh:
                return True
            ends = [e for e in map(_step_end, records) if e]
            return len(ends) >= max_requests and ends[-1].get("finishReason") == "tool_use"

        # The turn is read up to the CLI's answer to its prompt: the reader
        # queues that answer behind every update the CLI sent before it.
        deadline = time.monotonic() + timeout
        answer: tuple | None = None
        while answer is None:
            now = time.monotonic()
            if cancelled() and not stop_note:
                stop("cancelled")
            if now > deadline and stop_note.get("kind") != "timeout":
                stop_note.pop("at", None)
                stop("timeout")
            if stop_note and now - stop_note["at"] > self.STOP_GRACE:
                # Asked to stop and still no answer: given up on. Its prompt
                # stays open, so whatever it still sends is bound to it and
                # never read as another turn's.
                answer = ("unanswered", {})
                break
            new, offset = self._new_lines(thread_id, offset)
            records += new
            if new:
                watch.heard(str(new[-1].get("type") or "a record of the session"))
            if new and self.search and self.search_strict and not stop_note \
                    and self._unasked(records):
                # Strict limits: a search ran without asking the hook (it
                # failed open). Stopped here, before the model can start
                # another; search is off for the session's later turns.
                self._gate_failed = "a search ran without asking Haskap's search hook"
                stop("search_gate")
            if not stop_note and watch.due():
                # No word of the turn for the idle bound: ended as a dropped
                # connection, as the provider's own drop would end it.
                self.boundary["idle"] = watch.fire()
                stop("idle")
            # The bound is reached and the model asked for more: no request
            # after this one.
            if self._grant is not None and self._grant["held"] and not stop_note:
                # Cancelled where Haskap held a tool's permission (``_answer``).
                stop_note.update(kind="bound", at=time.monotonic())
            if max_requests is not None and not stop_note and at_bound():
                stop("bound")
            # The last chunk of a burst, passed on once its quarter second is up.
            draft.tick()
            try:
                msg = self._events.get(timeout=0.2)
            except queue.Empty:
                continue
            while True:
                method = msg.get("method")
                if method == "_exit":
                    self._events.put(msg)      # for every later turn too
                    answer = ("exit", {})
                    break
                if method == "_answered":
                    if msg.get("id") == rid:
                        m = msg.get("message") or {}
                        answer = (("error", m["error"]) if "error" in m
                                  else ("ok", m.get("result")))
                        break
                    # An earlier prompt's answer, after its turn gave up on it.
                else:
                    handle(msg)
                try:
                    msg = self._events.get_nowait()
                except queue.Empty:
                    break

        if self._grant is not None and self._grant["held"] and not stop_note:
            # Held at a tool's permission just before the CLI answered.
            stop_note.update(kind="bound", at=time.monotonic())
        # The CLI's own record of the turn: its number, its message and how
        # it ended (``turn.ended``), written as the turn ends; waited for, a
        # bounded time, once the CLI has answered.
        first_text = next((b["text"] for b in prompt if b.get("type") == "text"), "")
        turn_no = ended = None
        until = time.monotonic() + (self.RECORD_GRACE if answer[0] in ("ok", "error") else 0)
        # The turn's context report follows the answer (``usage_update``):
        # waited for a short while once the turn's end is on record.
        reported = {"done": answer[0] != "ok"}
        report_until: float | None = None
        while True:
            new, offset = self._new_lines(thread_id, offset)
            records += new
            if turn_no is None:
                turn_no = _turn_of(records, first_text)
            ended = _ended(records, turn_no)
            self._after_answer(rid, out, reported)
            if ended is not None and report_until is None:
                report_until = time.monotonic() + self.REPORT_GRACE
            if (ended is not None and (reported["done"] or time.monotonic() >= report_until)) \
                    or time.monotonic() >= until or self._gone.is_set() \
                    or (answer[0] == "error" and turn_no is None):
                break
            self._gone.wait(0.02)
        if ended is None and self._gone.is_set():
            new, offset = self._new_lines(thread_id, offset)
            records += new
            turn_no = turn_no if turn_no is not None else _turn_of(records, first_text)
            ended = _ended(records, turn_no)
        streamed = "".join(text_parts)
        recorded = _recorded_text(records, turn_no) if turn_no is not None else ""
        complete = ended is not None and ended.get("reason") == "completed" and answer[0] == "ok"
        # A completed turn's answer is the message the CLI recorded for it;
        # the stream is its progress, checked against it. Otherwise (stopped,
        # failed, no record) what was streamed is what there is.
        text = recorded if complete and recorded else streamed
        # A role that must answer in one JSON object: its answer is the last
        # step's text when the whole turn's is not one (what it said between
        # its tool calls comes first; otherwise the role is asked for its
        # answer again, one more request with all its context).
        narration = ""
        if output_schema and complete and recorded:
            narration, text = answer_step(records, turn_no, text)
        collection = {
            "source": "record" if complete and recorded else "stream",
            "turn": turn_no, "answered": answer[0] in ("ok", "error"),
            "turn_ended": (ended or {}).get("reason"),
            "streamed_chars": len(streamed), "recorded_chars": len(recorded),
            "stream_matches_record": (streamed.strip() == recorded.strip()) if recorded else None,
            "foreign_updates": foreign["updates"]}
        if narration:
            collection["answer_from_last_step"] = True
        # No search is allowed once the turn is over.
        gate_stop.set()
        self._grant = None
        return self._result(out, records, answer, text, stop_note, ended, collection,
                            turn_no=turn_no, narration=narration)

    # How long the CLI has to answer a prompt once it was asked to stop (a
    # cancel, the time limit, the request bound) before the turn gives up.
    STOP_GRACE = 60.0
    # How long, once the CLI answered, its record has to show the turn's end.
    RECORD_GRACE = 10.0
    # How long, once the turn's end is on record, its context report may take.
    REPORT_GRACE = 1.0

    # Takes what the CLI sent after answering ``rid``: its context report
    # (``usage_update``) is this turn's; nothing else after an answer belongs to a turn.
    # The ``_exit`` marker is put back for later turns.
    def _after_answer(self, rid: int, out: TurnResult, reported: dict) -> None:
        while True:
            try:
                msg = self._events.get_nowait()
            except queue.Empty:
                return
            if msg.get("method") == "_exit":
                self._events.put(msg)
                return
            up = ((msg.get("params") or {}).get("update") or {}) \
                if msg.get("method") == "session/update" else {}
            if up.get("sessionUpdate") == "usage_update" and msg.get("_after") == rid:
                _context_report(out, up)
                reported["done"] = True

    # Completes ``out`` from the turn's records: the answer and what was said around it,
    # compactions, request count and usage, tool and search items (searches refused when
    # the hook asked, or run without asking), the tools offered (anything but Haskap's and
    # a granted ``WebSearch`` fails the turn as ``haskapToolBoundary``), and the status and
    # error from how the turn ended or was stopped.
    # Returns: ``out``.
    def _result(self, out: TurnResult, records: list[dict], answer: tuple, text: str,
                stop_note: dict, ended: dict | None, collection: dict, *,
                turn_no=None, narration: str = "") -> TurnResult:
        out.text = text.strip()
        out.collection = collection
        self.boundary["collection"] = collection
        if narration:
            # What it said before its answer, kept on the record as said.
            item = {"type": "agentMessage", "text": narration}
            out.items.append(item)
            if self.on_item is not None:
                self.on_item(item)
        if out.text:
            item = {"type": "agentMessage", "text": out.text}
            out.items.append(item)
            if self.on_item is not None:
                self.on_item(item)
        from harness.context import observe

        found = observe.kimi_compactions(records)
        if found:
            out.context.setdefault("compactions", []).extend(found)
        mine = [r for r in records if _step_end(r) is None
                or turn_no is None or str(_step_end(r).get("turnId")) == str(turn_no)]
        out.requests = sum(1 for r in records if r.get("type") == "llm.request")
        for r in mine:
            u = (_step_end(r) or {}).get("usage")
            if isinstance(u, dict):
                one = {"inputTokens": int(u.get("inputOther") or 0) + int(u.get("inputCacheRead") or 0)
                       + int(u.get("inputCacheCreation") or 0),
                       "cachedInputTokens": int(u.get("inputCacheRead") or 0),
                       "outputTokens": int(u.get("output") or 0)}
                out.request_usage.append(one)
                for k, v in one.items():
                    out.usage[k] = out.usage.get(k, 0) + v
        offered = next((r.get("tools") for r in reversed(records)
                        if r.get("type") == "llm.tools_snapshot"), None)
        foreign: list[str] = []
        if offered is not None:
            names = [str(t.get("name")) for t in offered if isinstance(t, dict)]
            self.boundary["tools_offered"] = names
            self.mcp_servers[MCP_SERVER] = ("connected" if any(n.startswith(TOOL_PREFIX)
                                                               for n in names) else "no tools")
            # Haskap's tools, and the CLI's WebSearch only when granted: any
            # other tool offered fails the turn.
            foreign = [n for n in names if not n.startswith(TOOL_PREFIX)
                       and not (self.search and n == ks.SEARCH_TOOL)]
        from harness.subscription import search_cap

        refused = dict(self._refused)
        cap = int(self.allowance.cap or 0)
        found = search_items(records, turn_no)
        for item in found:
            if not self.search:
                foreign.append(ks.SEARCH_TOOL)
            if item["id"] in refused:
                # Refused when the CLI's search hook asked (``_gate``): never sent.
                started = refused.pop(item["id"])
                item = search_cap.limit_item({**item, **started}, cap, tool=ks.SEARCH_TOOL,
                                             asked=True, run=bool(started.get("run")))
            elif self.search and item["id"] not in self._permitted and self.search_strict:
                # Strict limits: run without asking the hook (it failed
                # open); its results unused, the turn stopped
                # (``search_cap.GATE_MESSAGE``), search off from now on.
                self._gate_failed = "a search ran without asking Haskap's search hook"
                item = search_cap.limit_item(item, cap, tool=ks.SEARCH_TOOL, gate=True)
            elif self.search and item["id"] not in self._permitted:
                # Run without asking Haskap first: outside the session's limits.
                foreign.append(f"{ks.SEARCH_TOOL} (not asked)")
            else:
                self.allowance.stamp(item)
            out.items.append(item)
            if self.on_item is not None:
                self.on_item(item)
        for started in refused.values():
            # Refused when the CLI asked, and not in its record of the turn.
            item = search_cap.limit_item(started, cap, tool=ks.SEARCH_TOOL, asked=True,
                                         run=bool(started.get("run")))
            out.items.append(item)
            if self.on_item is not None:
                self.on_item(item)
        if self.allowance.stopped:
            self.boundary["search_allowance"] = {**self.allowance.view(),
                                                 "enforced_by": "hook"}
        if foreign:
            self.boundary["foreign_tools"] = sorted(set(foreign))
        if ended is None and turn_no is None:
            # No record names this turn (an older CLI record): its last end.
            ended = next((r for r in reversed(records) if r.get("type") == "turn.ended"), None)
        kind, value = answer
        if foreign:
            out.status = "failed"
            out.error = {"message": "the Kimi Code CLI offered or ran tools other than "
                                    f"Haskap's: {', '.join(sorted(set(foreign)))}",
                         "code": "haskapToolBoundary"}
            return out
        if self._gate_failed and self.search_strict:
            self.boundary["search_gate"] = "failed: " + self._gate_failed
            out.status = "failed"
            out.error = {"message": search_cap.GATE_MESSAGE, "code": search_cap.CODE}
            return out
        if stop_note.get("kind") == "idle":
            from harness.subscription import idle_bound

            fired = self.boundary.get("idle") or {}
            out.status = "failed"
            out.error = {"message": idle_bound.message(fired.get("bound_seconds") or 0),
                         "code": idle_bound.CODE, "haskapIdle": fired}
        elif stop_note.get("kind") == "bound":
            out.status = "failed"
            out.error = {"message": f"stopped at the request bound of {out.requests}",
                         "code": "haskap_request_bound"}
        elif stop_note.get("kind") == "timeout":
            out.status = "failed"
            out.error = {"message": "the turn exceeded its time limit", "code": "haskapTimeout"}
        elif kind == "exit":
            out.status = "failed"
            out.error = {"message": value.get("message") or "the Kimi Code CLI exited",
                         "code": "haskapRuntimeExited"}
        elif stop_note.get("kind") == "cancelled" or (
                kind == "ok" and (value or {}).get("stopReason") == "cancelled"):
            out.status = "interrupted"
        elif ended is not None and ended.get("reason") == "completed" and kind == "ok" or kind == "ok" and ended is None and (value or {}).get("stopReason") == "end_turn" \
                and out.requests:
            out.status = "completed"
        else:
            out.status = "failed"
            out.error = {"journal": (ended or {}).get("error"),
                         "rpc": value if kind == "error" else None,
                         "message": str(((ended or {}).get("error") or {}).get("message")
                                        or (value or {}).get("message") or
                                        f"the turn ended: {(value or {}).get('stopReason')}")}
        return out


# A tool call's id as the CLI's record has it (its ACP id without the ``<step>:``
# prefix).
def _call_id(acp_id) -> str:
    head, sep, rest = str(acp_id or "").partition(":")
    return rest if sep and head.isdigit() else str(acp_id or "")


# The CLI's WebSearch calls in its session record (``tool.call`` and ``tool.result``
# loop events), of turn ``turn_no`` when given, as ``webSearch`` items: query, the text
# the model was given (at most 20,000 characters), and whether it failed.
def search_items(records: list[dict], turn_no=None) -> list[dict]:
    calls: dict[str, dict] = {}
    order: list[str] = []
    for r in records:
        if r.get("type") != "context.append_loop_event":
            continue
        ev = r.get("event") or {}
        if ev.get("type") == "tool.call" and ev.get("name") == ks.SEARCH_TOOL:
            if turn_no is not None and str(ev.get("turnId")) != str(turn_no):
                continue
            cid = str(ev.get("toolCallId") or "")
            args = ev.get("args") if isinstance(ev.get("args"), dict) else {}
            calls[cid] = {"type": "webSearch", "id": cid, "tool": ks.SEARCH_TOOL,
                          "query": str(args.get("query") or ""), "arguments": args,
                          "status": "inProgress", "error": None, "text": ""}
            order.append(cid)
        elif ev.get("type") == "tool.result" and str(ev.get("toolCallId") or "") in calls:
            c = calls[str(ev["toolCallId"])]
            res = ev.get("result") if isinstance(ev.get("result"), dict) else {}
            text = res.get("output")
            c["text"] = (text if isinstance(text, str) else json.dumps(text))[:20000]
            failed = bool(res.get("isError") or res.get("error"))
            c["status"] = "failed" if failed else "completed"
            if failed:
                c["error"] = {"message": str(res.get("error") or c["text"])[:400]}
    return [calls[c] for c in order]


# Records a ``usage_update``: the context token count (``used``) and the model's
# context size (``size``) when positive.
def _context_report(out: TurnResult, up: dict) -> None:
    used, size = up.get("used"), up.get("size")
    if isinstance(used, int | float) and used > 0:
        out.context["last_input_tokens"] = int(used)
    if isinstance(size, int | float) and size > 0:
        out.context["context_window"] = int(size)


# The CLI's number for the turn whose prompt held ``first_text`` (its ``turn.prompt``
# record), else the first turn begun in ``records``; None when none has begun.
def _turn_of(records: list[dict], first_text: str):
    prompts = [r for r in records if r.get("type") == "turn.prompt" and "turnId" in r]
    for r in prompts:
        texts = [b.get("text") for b in r.get("input") or [] if isinstance(b, dict)]
        if first_text and first_text in texts:
            return r["turnId"]
    return prompts[0]["turnId"] if prompts else None


# The ``turn.ended`` record of turn ``turn_no``, or None.
def _ended(records: list[dict], turn_no) -> dict | None:
    if turn_no is None:
        return None
    return next((r for r in records if r.get("type") == "turn.ended"
                 and str(r.get("turnId")) == str(turn_no)), None)


# The text the model gave in turn ``turn_no``, from the CLI's record: each text part
# of each step, in order (reasoning is a ``think`` part, not text).
def _recorded_text(records: list[dict], turn_no) -> str:
    out = []
    for r in records:
        ev = r.get("event") if r.get("type") == "context.append_loop_event" else None
        if not isinstance(ev, dict) or ev.get("type") != "content.part" \
                or str(ev.get("turnId")) != str(turn_no):
            continue
        part = ev.get("part") or {}
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            out.append(part["text"])
    return "".join(out)


# (what was said around the answer, the answer) of turn ``turn_no``'s recorded
# ``text``, for a role that answers in one JSON object: the whole text when it is one;
# else the last step's text when it is one and the steps make up the whole; else the
# one JSON object the last step gives with a few words around it (``answer_text.find``);
# else ("", the whole text).
def answer_step(records: list[dict], turn_no, text: str) -> tuple[str, str]:
    from harness.subscription import answer_text, schema

    # Whether ``t`` reads as a JSON answer (``schema._json_of``).
    def json_answer(t: str) -> bool:
        try:
            schema._json_of(t.strip())
        except ValueError:
            return False
        return True

    if json_answer(text):
        return "", text
    steps: dict[str, list[str]] | None = {}
    for r in records:
        ev = r.get("event") if r.get("type") == "context.append_loop_event" else None
        if not isinstance(ev, dict) or ev.get("type") != "content.part" \
                or str(ev.get("turnId")) != str(turn_no):
            continue
        part = ev.get("part") or {}
        if part.get("type") != "text" or not isinstance(part.get("text"), str):
            continue
        if ev.get("step") is None:
            steps = None
            break
        steps.setdefault(str(ev["step"]), []).append(part["text"])
    texts = ["".join(v) for v in steps.values()] if steps is not None else [text]
    if not texts or "".join(texts) != text:
        return "", text
    if len(texts) >= 2 and json_answer(texts[-1]):
        return "\n\n".join(t.strip() for t in texts[:-1] if t.strip()), texts[-1]
    # Words and the JSON in the same step (Kimi often says what it did first).
    found = answer_text.find(texts[-1])
    if not found.answer:
        return "", text
    said = [*texts[:-1], found.before, found.after]
    return "\n\n".join(t.strip() for t in said if t.strip()), found.answer


# The ``step.end`` event a record carries, or None.
def _step_end(r: dict) -> dict | None:
    ev = r.get("event") if r.get("type") == "context.append_loop_event" else None
    return ev if isinstance(ev, dict) and ev.get("type") == "step.end" else None


# What a failed turn was: Haskap's own stop codes first (request bound, time limit,
# idle bound, runtime exited, tool boundary, search limit), else ``classify_turn``
# from the CLI's record and the ACP error. None for a completed turn.
def failure_of(result: TurnResult) -> classify.Failure | None:
    if result.status == "completed":
        return None
    e = result.error or {}
    if e.get("code") == "haskap_request_bound":
        return classify.Failure(classify.BOUND, e["message"], None, "haskapRequestBound")
    if e.get("code") == "haskapTimeout":
        return classify.Failure(classify.ROLE, e["message"], None, "haskapTimeout")
    if e.get("code") == "haskapStreamIdle":
        return classify.idle_failure(e)
    if e.get("code") == "haskapRuntimeExited":
        return classify.Failure(classify.AMBIGUOUS, e["message"], None, "haskapRuntimeExited")
    if e.get("code") == "haskapToolBoundary":
        return classify.Failure(classify.REFUSED, e["message"], None, "haskapToolBoundary")
    if e.get("code") == "haskapSearchLimit":
        return classify.Failure(classify.ROLE, e["message"], None, "haskapSearchLimit")
    return classify_turn(e.get("journal"), e.get("rpc"))


# The client version the CLI is told.
def _version() -> str:
    from harness.subscription.codex_runtime import _haskap_version

    return _haskap_version()
