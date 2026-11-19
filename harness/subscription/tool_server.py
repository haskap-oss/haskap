# harness/subscription/tool_server.py
# Purpose: Serves a plan role's Haskap tools over MCP on a unix socket inside the run's sandbox, through the same path guard.
# Used by: harness.subscription.plan_role.
# When a role runs on a subscription plan, the provider's runtime drives the loop and
# calls tools through MCP. This serves the tools the role would have on the API path,
# from the same SDK conversation (``build_agent``), so the shell, editor and browser
# are the same confined ones and every call passes the same path guard
# (``pathguard_hooks``) before it runs. The runtimes' own tools are turned off where
# they are started (``codex_runtime``, ``claude_runtime``, ``kimi_server``), apart
# from a web search the session was granted. The server listens on a unix socket in
# the run's private ``/tmp``; the runtime reaches it through ``mcp_bridge``. The
# protocol is MCP's stdio framing: one JSON-RPC message per line. Each call is handed
# to ``on_event`` as the SDK's own action and observation events, so the role's trace
# records tool calls as on the API path. ``finish`` and ``think`` are not offered: the
# answer is the runtime's final message, constrained by the role's schema. An image a
# tool returns (a picture file the editor views, a screenshot) goes to the runtime only
# when the role's model may be sent images (harness.agents.image_gate); otherwise a
# short note takes its place.

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import socket
import threading
import uuid
from pathlib import Path

from openhands.sdk.event import ActionEvent, ObservationEvent
from openhands.sdk.llm import ImageContent, MessageToolCall, TextContent

PROTOCOL = "2025-06-18"
NOT_OFFERED = frozenset({"finish", "think"})
MAX_LINE = 64 * 1024 * 1024
# Tools whose ``path`` names a place in the workspace. A plan's runtime has a
# working directory of its own (Claude Code's is an empty one at the
# workspace's path, ``claude_code.placeholder_dir``); a relative path is the
# workspace's, never the runtime's, so it is made absolute here, before the
# path guard judges it. An absolute path is left exactly as given: the guard judges it, and one
# outside the workspace (the runtime's own directory included) stays refused.
PATH_TOOLS = frozenset({"file_editor", "inspect_archive"})


# ``path`` as the tool should be given it: a relative path (or "" or ``.``) joined to
# ``root`` and normalised; ``~``, ``$VAR`` and absolute paths returned unchanged.
def rooted(path: str, root: Path) -> str:
    p = (path or "").strip()
    if p.startswith(("~", "$")) or os.path.isabs(p):
        return path
    return os.path.normpath(os.path.join(str(root), p or "."))


# The MCP server for one role session. Serves from daemon threads from construction
# until ``close``; ``calls`` records each call (tool, call id, why it was blocked or
# failed, what was returned without the bytes).
class ToolServer:
    # Takes the conversation's tools (less ``NOT_OFFERED``), binds ``socket_path`` (0600,
    # replacing a stale file) and starts the accept thread.
    # Inputs: ``hooks`` is the path guard run before each call; ``on_event`` receives the
    #   SDK events; ``journal`` is the file each call's start and end are written to;
    #   ``images`` whether the role's model may be sent images (None: as the agent's
    #   model client says, image_gate.of_agent_holder, so a client that cannot say sends
    #   none).
    # Errors: OSError through ``bind``; errors from the SDK readying the agent.
    def __init__(self, conversation, *, socket_path: Path, hooks=None, on_event=None,
                 journal: Path | None = None, images: bool | None = None):
        from harness.agents import image_gate

        self.conversation = conversation
        self.images = (image_gate.of_agent_holder(conversation) if images is None
                       else bool(images))
        # Every call's start and end, on disk as they happen (harness.context.
        # continuity.ToolJournal): what a stop in the middle of a tool leaves.
        from harness.context.continuity import ToolJournal

        self.journal = ToolJournal(journal) if journal is not None else None
        conversation._ensure_agent_ready()
        # The control state a call's tools read from their context, taken here, in the role
        # call's own context, and set around each call on the thread that handles it (call):
        # every call is answered on a thread of its own, which starts with an empty context.
        # Exactly this, never a copy of the whole context: the call's terminal scope (what its
        # risky-command check, approve everything, network recording and proxy pause read,
        # terminal_net.captured) and the Python environment its tools use (run_python.captured).
        from harness.runtime import run_python, terminal_net

        self.terminal_scope = terminal_net.captured()
        self.python = run_python.captured()
        self.tools = {n: t for n, t in conversation.agent.tools_map.items() if n not in NOT_OFFERED}
        self.root = Path(conversation.workspace.working_dir)
        self.hooks, self.on_event = hooks, on_event
        # A Documentation call's session: no second whole read of a file it
        # has, terminal output without repeated noise (harness.specialists.doc_tools).
        from harness.specialists import doc_tools

        self.shaper = doc_tools.current(self.root)
        self.path = Path(socket_path)
        self.path.unlink(missing_ok=True)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self.sock.listen(4)
        self.calls: list[dict] = []
        self._closed = False
        # The connections being served, which close ends (a runtime that lives on after the
        # call would otherwise keep each one, and its descriptor, open).
        self._conns: set[socket.socket] = set()
        self._conns_lock = threading.Lock()
        threading.Thread(target=self._serve, daemon=True).start()

    # ---- MCP

    # The ``tools/list`` answer: each tool's MCP entry (name, description, input schema,
    # annotations; no output schema, which would make MCP require structured results),
    # with path tools told the repository root.
    def listing(self) -> list[dict]:
        out = []
        for tool in self.tools.values():
            # No outputSchema: MCP would then require structured results.
            listed = {k: v for k, v in tool.to_mcp_tool().items() if k in
                      ("name", "description", "inputSchema", "annotations")}
            if "annotations" in listed and hasattr(listed["annotations"], "model_dump"):
                listed["annotations"] = listed["annotations"].model_dump(exclude_none=True)
            if listed.get("name") in PATH_TOOLS:
                # First, where a runtime that shortens long descriptions keeps it
                # (Claude Code cut the SDK's own "working directory" sentence off).
                listed["description"] = (f"Repository root: {self.root}. Give paths relative "
                                         "to it ('.' is the root itself).\n\n"
                                         + str(listed.get("description") or ""))
                listed["inputSchema"] = _rooted_schema(listed.get("inputSchema"), self.root)
            out.append(listed)
        return out

    # Accept loop: one daemon thread per connection; returns when the socket is closed.
    def _serve(self) -> None:
        while not self._closed:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    # Serves one connection: one JSON-RPC message per line, at most ``MAX_LINE`` bytes;
    # a line that is not JSON, or an object without an id and a method (a notification),
    # is ignored. JSON that is not an object (a batch included) is answered with error
    # -32600 and id null, and the connection is served on. Each ``tools/call`` runs on a
    # thread of its own; writes are serialised by a lock.
    def _one(self, conn: socket.socket) -> None:
        with self._conns_lock:
            if self._closed:
                conn.close()
                return
            self._conns.add(conn)
        f = conn.makefile("rwb")
        lock = threading.Lock()

        # Writes one JSON-RPC message as a line, under the connection's lock.
        def send(msg: dict) -> None:
            with lock:
                f.write(json.dumps(msg).encode() + b"\n")
                f.flush()

        try:
            while True:
                line = f.readline(MAX_LINE)
                if not line:
                    return
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    send({"jsonrpc": "2.0", "id": None,
                          "error": {"code": -32600, "message": "the request is not a JSON object"}})
                    continue
                if "id" not in msg or "method" not in msg:
                    continue
                if msg["method"] == "tools/call":
                    # Calls may overlap; each answers on its own id.
                    threading.Thread(target=lambda m=msg: send(self._handle(m)), daemon=True).start()
                else:
                    send(self._handle(msg))
        except OSError:
            return
        finally:
            with self._conns_lock:
                self._conns.discard(conn)
            try:
                conn.close()
            except OSError:
                pass

    # The JSON-RPC answer to one request: ``initialize``, ``tools/list``, ``ping`` and
    # ``tools/call``; params that are not an object get error -32602 (nothing is called
    # or recorded), any other method gets error -32601, and a call that raises (an
    # exception ``call`` does not turn into an error result) gets error -32603, so the
    # runtime is answered instead of waiting for its timeout.
    def _handle(self, msg: dict) -> dict:
        method, params, rid = msg["method"], msg.get("params") or {}, msg["id"]
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "params is not an object"}}
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "haskap", "title": "Haskap tools", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": self.listing()}
        elif method == "ping":
            result = {}
        elif method == "tools/call":
            try:
                result = self.call(str(params.get("name") or ""), params.get("arguments") or {},
                                   call_id=runtime_call_id(params.get("_meta")))
            except Exception as exc:  # noqa: BLE001 - answered, never left without a reply
                return {"jsonrpc": "2.0", "id": rid,
                        "error": {"code": -32603,
                                  "message": f"the tool call failed ({type(exc).__name__})"}}
        else:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "not supported"}}
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    # ---- one call, the way the agent loop makes it

    # Runs one tool call (_call) with the control state the server was made with
    # (``terminal_scope``, ``python``), on whichever thread handles it; restored after.
    def call(self, name: str, arguments: dict, call_id: str = "") -> dict:
        from harness.runtime import run_python, terminal_net

        with terminal_net.carried(self.terminal_scope), run_python.carried(self.python):
            return self._call(name, arguments, call_id)

    # Runs one tool call as the SDK's agent loop would: arguments repaired and validated,
    # a relative ``path`` rooted at the workspace, the path guard and then the
    # Documentation shaper asked first, the action and observation events emitted, the
    # call journaled and recorded in ``calls``.
    # Returns: The MCP result (``content``, ``isError``). An unknown tool, invalid
    #   arguments, a block by the guard or shaper, and a ValueError from the tool are
    #   error results.
    # Errors: Any other exception from the guard or the tool propagates (_handle answers it
    #   with a JSON-RPC error).
    def _call(self, name: str, arguments: dict, call_id: str = "") -> dict:
        from openhands.sdk.agent.utils import fix_malformed_tool_arguments

        call_id = call_id or "call_" + uuid.uuid4().hex[:12]
        tool = self.tools.get(name)
        if tool is None:
            return _error(f"Tool '{name}' is not available to this role.")
        arguments = {k: v for k, v in dict(arguments).items() if k != "_meta"}
        if name in PATH_TOOLS and isinstance(arguments.get("path"), str):
            arguments["path"] = rooted(arguments["path"], self.root)
        try:
            arguments = fix_malformed_tool_arguments(arguments, tool.action_type)
            action = tool.action_from_arguments(arguments)
        except Exception as exc:  # noqa: BLE001 - the model sent arguments the tool refuses
            return _error(f"Invalid arguments for {name}: {exc}")
        tool_call = MessageToolCall(id=call_id, name=name, arguments=json.dumps(arguments),
                                    origin="responses")
        event = ActionEvent(thought=[], action=action, tool_name=name, tool_call_id=call_id,
                            tool_call=tool_call, llm_response_id="plan-" + call_id)
        self._emit(event)
        record = {"tool": name, "call_id": call_id, "blocked": "", "error": ""}
        self.calls.append(record)
        if self.journal is not None:
            self.journal.started(call_id, name, arguments)
        if self.hooks is not None:
            go, results = self.hooks.run_pre_tool_use(tool_name=name, tool_input=action.model_dump())
            if not go:
                reason = self.hooks.get_blocking_reason(results) or "Blocked by the path guard"
                record["blocked"] = reason
                # As the SDK's own agent loop records a hook's block. A
                # concrete rejection event: building the abstract Observation
                # raises inside this call's thread, so the refused call would
                # never be answered and the runtime's turn would wait until it
                # timed out.
                from openhands.sdk.event import UserRejectObservation

                self._emit(UserRejectObservation(action_id=event.id, tool_name=name,
                                                 tool_call_id=call_id, rejection_reason=reason,
                                                 rejection_source="hook"))
                if name in PATH_TOOLS:
                    # Where to look instead, so the next call goes there.
                    reason += (f". Your tools work only in the repository, {self.root}: give a "
                               "path relative to it ('.' is its root).")
                if self.journal is not None:
                    self.journal.finished(call_id, blocked=True, result=reason)
                return _error(f"Blocked: {reason}")
        again = self.shaper.refuse(name, arguments, call_id) if self.shaper is not None else ""
        if again:
            from openhands.sdk.event import UserRejectObservation

            record["blocked"] = again
            self._emit(UserRejectObservation(action_id=event.id, tool_name=name,
                                             tool_call_id=call_id, rejection_reason=again,
                                             rejection_source="hook"))
            if self.journal is not None:
                self.journal.finished(call_id, blocked=True, result=again)
            return _error(again)
        from harness.context.continuity import TOOL_CALL_ID

        held = TOOL_CALL_ID.set(call_id)
        try:
            obs = tool(action, self.conversation)
        except ValueError as exc:
            record["error"] = str(exc)
            if self.journal is not None:
                self.journal.finished(call_id, error=True, result=str(exc))
            return _error(f"Error executing tool '{name}': {exc}")
        finally:
            TOOL_CALL_ID.reset(held)
        self._emit(ObservationEvent(observation=obs, action_id=event.id, tool_name=name,
                                    tool_call_id=call_id))
        content = _content(obs.to_llm_content, images=self.images)
        if self.shaper is not None:
            content = self.shaper.after(name, arguments, content,
                                        bool(getattr(obs, "is_error", False)), call_id)
        if self.journal is not None:
            self.journal.finished(call_id, error=bool(getattr(obs, "is_error", False)),
                                  result=" ".join(c.get("text") or "" for c in content
                                                  if c.get("type") == "text"))
        # What went back to the runtime, without the bytes: each image by its
        # digest, so it can be followed into the next request.
        record["returned"] = [
            {"type": "image", "mime": c["mimeType"], "bytes": len(base64.b64decode(c["data"])),
             "sha256": hashlib.sha256(base64.b64decode(c["data"])).hexdigest()}
            if c["type"] == "image" else {"type": "text", "chars": len(c.get("text") or "")}
            for c in content]
        return {"content": content, "isError": bool(getattr(obs, "is_error", False))}

    # Hands an event to ``on_event``; its errors are ignored so the trace cannot end a call.
    def _emit(self, event) -> None:
        if self.on_event is not None:
            with contextlib.suppress(Exception):   # the trace must not end the call
                self.on_event(event)

    # Stops accepting, ends the connections still open (each one's reader sees its end and
    # closes it) and removes the socket file.
    def close(self) -> None:
        with self._conns_lock:
            self._closed = True
            conns = list(self._conns)
        try:
            # Wakes the accept loop (closing alone leaves its thread blocked in accept).
            with contextlib.suppress(OSError):
                self.sock.shutdown(socket.SHUT_RDWR)
            self.sock.close()
        finally:
            self.path.unlink(missing_ok=True)
            for conn in conns:
                with contextlib.suppress(OSError):
                    conn.shutdown(socket.SHUT_RDWR)


# The runtime's own id of a tool call from the MCP request's ``_meta``: the Codex
# app-server's ``callId`` or Claude Code's ``claudecode/toolUseId`` (seen with 2.1.285
# and the pinned 2.1.296); "" otherwise (the Kimi Code CLI passes none).
def runtime_call_id(meta) -> str:
    meta = meta if isinstance(meta, dict) else {}
    return str(meta.get("callId") or meta.get("claudecode/toolUseId") or "")


# A path tool's input schema with its ``path`` described as it is taken here. The
# SDK's editor says "Absolute path to file or directory.", and a model told only that
# reached for the one absolute directory its runtime named (its own, refused).
# Returns: The schema unchanged when it has no ``path`` property.
def _rooted_schema(schema, root: Path):
    if not isinstance(schema, dict) or not isinstance((schema.get("properties") or {}).get("path"), dict):
        return schema
    props = dict(schema["properties"])
    props["path"] = {**props["path"], "description": (
        f"A path relative to the repository root {root} ('.' is the root itself), or an "
        "absolute path inside it.")}
    return {**schema, "properties": props}


# An MCP error result carrying ``text``.
def _error(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": True}


# The SDK's observation content as MCP content: text, and images given as base64 data
# URLs (any other image URL is named in text). Never empty. Without ``images`` each image
# is the note image_gate.NOTE instead, and no image part is returned.
def _content(parts, *, images: bool = False) -> list[dict]:
    from harness.agents import image_gate

    out: list[dict] = []
    for p in image_gate.shown(parts, images):
        if isinstance(p, TextContent):
            out.append({"type": "text", "text": p.text})
        elif isinstance(p, ImageContent):
            for url in p.image_urls:
                if url.startswith("data:") and ";base64," in url:
                    mime, data = url[5:].split(";base64,", 1)
                    out.append({"type": "image", "data": data, "mimeType": mime or "image/png"})
                else:
                    out.append({"type": "text", "text": f"(image at {url})"})
    return out or [{"type": "text", "text": ""}]


