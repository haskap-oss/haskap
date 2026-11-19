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
#   allows is denied, never asked. Its built-in MCP servers (GitHub's, with web search), the
#   working folder's instructions, the ask-user tool, the temporary folder, its telemetry and
#   its history sync are off.
# * the session continued with ``--session-id`` (the CLI keeps it in its own folder).
# What the turn did is read from the CLI's JSONL output (``--output-format json``): each model
# request as it starts (``assistant.turn_start``) and its tokens (``assistant.usage``), each tool
# call (``tool.execution_start``/``_complete``), the answer (``assistant.message``), an error
# (``session.error``) and the end (``result``, with the premium requests it cost). The CLI has
# no per-turn request limit: at the turn's grant Haskap ends the process once a tool call
# completes, before its result could go back for one more request (best effort, recorded in
# models.yaml). A tool the CLI ran that is not Haskap's ends the turn as a broken boundary.

from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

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
# The CLI's own tools, denied by kind (`copilot help permissions`): every shell command, every
# file write and read by its built-in tools, every URL and memory.
DENIED = ("shell", "write", "read", "url", "memory")
# The custom agent prompt GitHub documents a limit for ("up to 30,000 characters"): longer
# instructions are given at the start of the session's first message instead.
AGENT_PROMPT_MAX = 30_000
# A prompt longer than this is piped on standard input (one argument is limited by the kernel).
ARG_MAX_TEXT = 100_000


# Returns: The instruction to answer with one JSON object matching ``schema`` ("" without one):
#   -p has no structured-output option.
def schema_note(schema: dict | None) -> str:
    if not schema:
        return ""
    return ("\n\nWhen you have finished, reply with only one JSON object, with no other text, "
            "that matches this JSON schema:\n" + json.dumps(schema, separators=(",", ":")))


# Returns: The session's agent file: its name, Haskap's tools only (none without a tool server),
#   and the instructions as its body when they fit GitHub's limit.
def agent_file(name: str, instructions: str, tools: bool) -> str:
    body = instructions.strip()
    if len(body) > AGENT_PROMPT_MAX:
        body = "Follow the instructions given at the start of the first message."
    allowed = [f"{MCP_SERVER}/*"] if tools else []
    return ("---\n" f"name: {name}\n"
            "description: A Haskap role, with Haskap's tools only\n"
            f"tools: {json.dumps(allowed)}\n---\n"
            f"{body or 'Follow the instructions in the message.'}\n")


# One role session on the GitHub Copilot CLI: ``start``, ``start_thread``/``resume_thread``,
# ``run_turn`` (one process each), ``close``; the same calls as ``codex_runtime.AppServer``.
class CopilotRuntime:
    # Inputs: ``instructions`` the role's system prompt; ``tools_socket`` Haskap's tool server
    #   for the session; ``on_item`` gets each completed ``mcpToolCall`` and the
    #   ``agentMessage``; ``context`` the call's context strategy; ``search`` refused (the
    #   session has no web search of its own here).
    def __init__(self, *, instructions: str, tools_socket: Path | None = None, on_item=None,
                 search: bool = False, context=None, **_ignored):
        self.instructions = instructions
        self.tools_socket = Path(tools_socket) if tools_socket else None
        self.on_item = on_item
        self.on_started = None
        self.search = bool(search)
        self.context = context
        self.allowance = None
        self.boundary: dict = {}
        self.proc: subprocess.Popen | None = None
        self._plock = threading.Lock()
        self._cut = False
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
        if self.search:
            raise RuntimeUnavailable("a GitHub Copilot session in Haskap has no web search of "
                                     "its own; Haskap's search is used instead")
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
                                                 self.tools_socket is not None))
        bridge = cli.copilot_home() / "mcp_bridge.py"
        if not bridge.is_file() or bridge.read_text() != BRIDGE.read_text():
            bridge.write_text(BRIDGE.read_text())
        if self.tools_socket is not None:
            mcp = {"mcpServers": {MCP_SERVER: {
                "type": "local", "command": cli.system_python(),
                "args": ["-I", str(bridge), str(self.tools_socket)], "tools": ["*"]}}}
            (d / "mcp.json").write_text(json.dumps(mcp, indent=1))
        self.boundary = {"runtime": "copilot", "cli_version": str(found.get("version") or ""),
                         "sandbox": "bwrap", "writable": str(cli.copilot_home()),
                         "sockets": [str(self.tools_socket)] if self.tools_socket else [],
                         "standin": bool(found.get("standin")), "native_tools": False,
                         "denied_tools": list(DENIED), "agent": self._name,
                         "working_dir": str(cli.work_dir()), "working_dir_empty": True,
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
               "--agent", self._name, "--no-ask-user", "--disable-builtin-mcps",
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
    def run_turn(self, thread_id: str, inputs: list[dict], *, output_schema: dict | None,
                 effort: str | None = None, timeout: float = 5400,
                 cancelled=lambda: False, max_requests: int | None = None,
                 idle_seconds: float | None = None) -> TurnResult:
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
                               sockets=[self.tools_socket] if self.tools_socket else [])
        except cli.Unavailable as exc:
            out.status, out.error = "failed", {"code": "haskapRuntimeUnavailable",
                                               "message": str(exc)}
            return out
        extra = dict(self.context.settings) if self.context is not None else {}
        piped = len(text) > ARG_MAX_TEXT
        with self._plock:
            if self._cut:
                out.status, out.error = "failed", {"code": "haskapTurnedOff",
                                                   "message": "the connection was turned off"}
                return out
            try:
                self.proc = subprocess.Popen(
                    argv, stdin=subprocess.PIPE if piped else subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=cli.env(**extra),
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
            return self._drive(proc, out, timeout, cancelled, max_requests, usage_file)
        finally:
            with self._plock:
                if self.proc is proc:
                    self.proc = None
            usage_file.unlink(missing_ok=True)

    # Reads the turn's JSONL events to its end, stopping the process at the request grant, a
    # broken boundary, the time limit or a cancel.
    def _drive(self, proc, out: TurnResult, timeout, cancelled, max_requests,
               usage_file: Path) -> TurnResult:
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
                if stop:
                    _end(proc)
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
            elif kind == "assistant.usage":
                u = {"model": str(data.get("model") or ""),
                     "inputTokens": int(data.get("inputTokens") or 0),
                     "outputTokens": int(data.get("outputTokens") or 0),
                     "cachedInputTokens": int(data.get("cacheReadTokens") or 0)}
                out.request_usage.append(u)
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
                if (max_requests is not None and out.requests >= max(1, int(max_requests))
                        and not stop):
                    # The grant is used: the next request would be past it.
                    stop = {"code": "haskapRequestBound",
                            "message": f"stopped at the request bound of {max_requests}"}
                    _end(proc)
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
        shutil.rmtree(self._dir(), ignore_errors=True)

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
        os.killpg(proc.pid, signal.SIGKILL if hard else signal.SIGINT)
    if not hard:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError, ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)


# Returns: The CLI's final usage file (``--usage-output-file``), or {}.
def _usage_file(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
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
                                "again in Settings, Models & usage.", status or 401,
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
