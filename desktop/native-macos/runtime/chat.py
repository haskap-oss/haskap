"""Explicit text-only Mac conversations through an already signed-in provider CLI.

This is not the planner or an agent-runtime escape hatch. Claude is launched
with an empty tool list, no MCP servers or customizations, in an empty private
directory. Existing Linux workflow/isolation checks are never changed. Codex
accounts can be connected, but chat stays disabled until an equivalent complete
tool-disable boundary is available and verified.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import selectors
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

MAX_INPUT = 64 * 1024
MAX_TEXT = 16 * 1024
MAX_REPLY = 64 * 1024
MAX_OUTPUT = 1024 * 1024
MAX_JOBS = 64
REQUEST_ID = re.compile(r"[-A-Za-z0-9_]{8,128}\Z")
SYSTEM = (
    "You are Haskap's native conversation assistant. This is text-only chat, "
    "not an agent workflow. You have no tools, cannot inspect files, execute "
    "commands, modify repositories, or publish anything. Never claim those "
    "actions happened. Answer the user's conversation using only the supplied "
    "messages. If asked to implement changes, explain that native agent "
    "execution remains unavailable and discuss the request in text."
)


class ChatError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


def arguments(route: str) -> list[str]:
    if route != "claude-code":
        raise ChatError(409, "ChatGPT is connected separately; native ChatGPT chat is not enabled "
                            "until its complete tool-disable boundary is verified. Use Claude for text-only chat.")
    return ["--print", "--safe-mode", "--restricted", "--tools", "",
            "--strict-mcp-config", "--permission-mode", "plan",
            "--permission-prompts", "none", "--no-session-persistence",
            "--output-format", "json", "--system-prompt", SYSTEM]


def normalize(body: object) -> dict:
    if not isinstance(body, dict):
        raise ChatError(400, "The native conversation request must be an object.")
    route, request_id, text = (body.get(key) for key in ("route", "request_id", "text"))
    if route not in ("claude-code", "chatgpt"):
        raise ChatError(400, "Choose a supported native conversation connection.")
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        raise ChatError(400, "A native conversation needs a valid request id.")
    if not isinstance(text, str) or not text.strip():
        raise ChatError(400, "Enter a message of at most 16 KiB.")
    try:
        text_size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ChatError(400, "Use valid Unicode text in native conversations.") from exc
    if text_size > MAX_TEXT:
        raise ChatError(400, "Enter a message of at most 16 KiB.")
    history = body.get("history", [])
    if not isinstance(history, list) or len(history) > 12:
        raise ChatError(400, "Native conversations accept at most twelve recent messages.")
    clean = []
    for message in history:
        if (not isinstance(message, dict) or message.get("role") not in ("user", "assistant")
                or not isinstance(message.get("text"), str)):
            raise ChatError(400, "Conversation history must contain user or assistant text only.")
        clean.append({"role": message["role"], "text": message["text"]})
    result = {"route": route, "request_id": request_id, "text": text, "history": clean}
    try:
        request_size = len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ChatError(400, "Use valid Unicode text in conversation history.") from exc
    if request_size > MAX_INPUT:
        raise ChatError(400, "The native conversation exceeds 64 KiB; start a new conversation.")
    arguments(route)  # Refuse unsupported runtime capabilities before creating a job.
    return result


def _stop_process(process) -> None:
    if process.poll() is not None:
        return
    # start_new_session below makes this process group private to this call.
    # Never look up other processes by executable name or terminate a shared CLI.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)


def run_text(route: str, text: str, history: list[dict], *, stop: threading.Event | None = None,
             timeout: float = 90, executable_path: Path | None = None,
             environment: dict[str, str] | None = None) -> str:
    from accounts import account_environment, executable

    argv = arguments(route)
    command = executable_path or executable(route)
    if command is None:
        raise ChatError(409, "Claude Code is not installed on this Mac.")
    prompt = json.dumps({"conversation": history + [{"role": "user", "text": text}]},
                        ensure_ascii=False).encode("utf-8")
    if len(prompt) > MAX_INPUT:
        raise ChatError(400, "The native conversation is too long.")
    with tempfile.TemporaryDirectory(prefix="haskap-native-conversation-") as temporary:
        os.chmod(temporary, 0o700)
        process = subprocess.Popen([str(command), *argv], cwd=temporary,
                                   env=environment if environment is not None else account_environment(),
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, shell=False, start_new_session=True)
        selector = selectors.DefaultSelector()
        output, count, sent = bytearray(), 0, 0
        deadline = time.monotonic() + timeout
        try:
            for file, event, tag in ((process.stdin, selectors.EVENT_WRITE, "input"),
                                     (process.stdout, selectors.EVENT_READ, "output"),
                                     (process.stderr, selectors.EVENT_READ, "diagnostic")):
                os.set_blocking(file.fileno(), False)
                selector.register(file, event, tag)
            while selector.get_map() or process.poll() is None:
                if stop is not None and stop.is_set():
                    raise ChatError(409, "Native conversation stopped. No repository tools were enabled.")
                if time.monotonic() >= deadline:
                    raise ChatError(504, "Claude did not answer within 90 seconds. Check its connection or usage limits.")
                for key, _ in selector.select(timeout=0.1):
                    file = key.fileobj
                    if key.data == "input":
                        try:
                            sent += os.write(file.fileno(), prompt[sent:sent + 16384])
                        except BrokenPipeError:
                            sent = len(prompt)
                        if sent >= len(prompt):
                            selector.unregister(file)
                            file.close()
                    else:
                        data = os.read(file.fileno(), 16384)
                        if not data:
                            selector.unregister(file)
                            file.close()
                            continue
                        count += len(data)
                        if count > MAX_OUTPUT:
                            raise ChatError(502, "Claude returned too much output; the reply was discarded.")
                        if key.data == "output":
                            output.extend(data)
                        # Provider diagnostics can contain private data. Drain but
                        # never log, persist, return or render them.
            if process.returncode != 0:
                raise ChatError(502, "Claude could not complete this message. Check sign-in and subscription usage.")
        finally:
            selector.close()
            _stop_process(process)
            for file in (process.stdin, process.stdout, process.stderr):
                if not file.closed:
                    file.close()
    try:
        result = json.loads(output)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ChatError(502, "Claude returned an unreadable reply.") from exc
    if not isinstance(result, dict) or result.get("is_error") or result.get("permission_denials"):
        raise ChatError(502, "Claude did not complete a tools-disabled conversation reply.")
    reply = result.get("result")
    if not isinstance(reply, str) or not reply.strip() or len(reply.encode("utf-8")) > MAX_REPLY:
        raise ChatError(502, "Claude returned an empty or oversized reply.")
    return reply


class ChatService:
    """In-memory, per-session jobs with explicit idempotency and one active call.

    IDs remain reserved for this service's whole lifetime, including failed
    calls; retries cannot silently make another billable call. At 64 jobs the
    service refuses new work instead of evicting idempotency records. Restarting
    the application deliberately clears this in-memory conversation session.
    """
    def __init__(self, runner: Callable = run_text):
        self._runner = runner
        self._lock = threading.Lock()
        self._jobs: dict[tuple[str, str], dict] = {}
        self._active: tuple[str, str] | None = None
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None

    @staticmethod
    def _public(job: dict) -> dict:
        result = {"ok": job["status"] != "error", "status": job["status"],
                  "request_id": job["request"]["request_id"], "route": job["request"]["route"],
                  "conversation_only": True, "agent_execution": False}
        if job["status"] == "done":
            result["text"] = job["text"]
        if job["status"] == "error":
            result["error"] = job["error"]
        return result

    def submit(self, owner_scope: str, body: object) -> tuple[int, dict]:
        if not isinstance(owner_scope, str) or not owner_scope or len(owner_scope) > 512:
            return 401, {"error": "Sign in to use native conversations."}
        try:
            request = normalize(body)
        except ChatError as exc:
            return exc.status, {"error": str(exc)}
        key = owner_scope, request["request_id"]
        fingerprint = hashlib.sha256(json.dumps(request, sort_keys=True).encode("utf-8")).hexdigest()
        with self._lock:
            if self._stop.is_set():
                return 503, {"error": "The native conversation service is stopping."}
            if key in self._jobs:
                job = self._jobs[key]
                if job["fingerprint"] != fingerprint:
                    return 409, {"error": "This request id belongs to a different message; nothing new was sent."}
                return (202 if job["status"] == "working" else 200), self._public(job)
            if self._active is not None:
                return 409, {"error": "Wait for the current native conversation reply before sending another message."}
            if len(self._jobs) >= MAX_JOBS:
                return 503, {"error": "This native chat session has reached its 64-message limit. Restart the app for a new session."}
            job = {"request": request, "fingerprint": fingerprint, "status": "working"}
            self._jobs[key] = job
            self._active = key
            self._worker = threading.Thread(target=self._run, args=(key,), name="native-text-conversation", daemon=True)
            self._worker.start()
            return 202, self._public(job)

    def _run(self, key: tuple[str, str]) -> None:
        with self._lock:
            request = self._jobs[key]["request"]
        try:
            reply = self._runner(request["route"], request["text"], request["history"], stop=self._stop)
            if not isinstance(reply, str) or not reply.strip() or len(reply.encode("utf-8")) > MAX_REPLY:
                raise ChatError(502, "Claude returned an empty or oversized reply.")
            result = {"status": "done", "text": reply}
        except ChatError as exc:
            result = {"status": "error", "error": str(exc)}
        except Exception:
            result = {"status": "error", "error": "The native conversation could not complete. Check the connection and try a new message."}
        with self._lock:
            self._jobs[key].update(result)
            self._active = None

    def status(self, owner_scope: str, request_id: str) -> tuple[int, dict]:
        if not isinstance(owner_scope, str) or not owner_scope:
            return 401, {"error": "Sign in to read native conversations."}
        with self._lock:
            job = self._jobs.get((owner_scope, request_id))
            if job is None:
                return 404, {"error": "That native conversation request was not found."}
            return 200, self._public(job)

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            # Let the worker terminate its private CLI group before the owning
            # API process exits; daemon-thread shutdown must not orphan it.
            worker.join(timeout=8)
