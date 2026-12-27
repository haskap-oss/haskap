# adapters/codex_adapter/shim/codex_turns.py
# Purpose: Drives the pinned Codex's own app server (`codex app-server`, the server its editor
#   extension and its `codex exec` use) for one task, in the run's jail, so that what Codex
#   leaves out of `codex exec` works in a Haskap run too:
#   * its questions: `codex exec` refuses its request_user_input tool and cancels every
#     question an MCP server asks (codex-rs/exec/src/lib.rs, handle_server_request); here each
#     goes to the person through Haskap (harness.entries.ask_person's socket) and the answer
#     goes back to Codex;
#   * its goals: `codex exec` ends with its first turn; here a turn Codex starts by itself to
#     go on with an active goal is followed, until the goal is done, blocked or out of budget;
#   * its second version's sub-agents: one still working when the first turn ends is waited for;
#   * its memories: Codex writes them only from sessions of its interactive clients (codex-rs/
#     rollout/src/lib.rs, INTERACTIVE_SESSION_SOURCES), in the background; here the session is
#     kept, and the memories being written are waited for before Codex is stopped;
#   * a kept session is continued or branched (`--resume`, `--fork` lines).
#   What it prints is what `codex exec --json` prints (exec/src/
#   event_processor_with_jsonl_output.rs), one JSON event a line, and its last message is
#   written where `codex exec -o` writes it. It decides nothing about commands: Codex's hook has
#   each checked by Haskap first, and Codex asks for no approval (APPROVALS).
# Usage: codex_turns.py <spec.json> -- <codex> app-server <its options>
#   spec.json: {"prompt", "cwd", "model", "provider", "last_message": path, "goal": bool,
#   "goal_tokens": int | null, "resume" / "fork": a session's id or "last" | "",
#   "images": [path], "output_schema": JSON schema | null, "pictures": folder the pictures it
#   makes are copied to, "memories": folder of its state databases | "", "session": file its
#   session's id is written to, "ask": the socket the person is asked through | "", "confine":
#   the folder of Haskap's confine.py}
# Used by: adapters/codex_adapter/runner.py (the `change` entry point on Linux);
#   tests/entries/test_codex_turns.py.

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

# (As `codex exec` names itself to the provider: login/src/auth/default_client.rs.)
CLIENT = {"name": "codex_exec", "title": "Codex", "version": "0.171.0"}
# It asks for no approval (as "never"): a command it would stop to ask about is refused, and each
# is checked by Haskap in its hook first. Only an MCP server's questions reach the person.
APPROVALS = {"granular": {"sandbox_approval": False, "rules": False, "skill_approval": False,
                          "request_permissions": False, "mcp_elicitations": True}}
# A session's id.
ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# How long a turn that should follow by itself (a goal's next one, or one a sub-agent's answer
# starts) is waited for before the task counts as done.
FOLLOWS_S = 20
# How often the memories being written are looked for, and how many looks in a row that find none
# mean they are done (its second phase starts a moment after its first).
MEMORY_LOOK_S, MEMORY_LOOKS = 1.0, 4
# Its item kinds as `codex exec --json` names them.
STATUS = {"inProgress": "in_progress", "completed": "completed", "failed": "failed",
          "declined": "declined"}
COLLAB_TOOLS = {"spawnAgent": "spawn_agent", "sendInput": "send_input", "resumeAgent": "wait",
                "wait": "wait", "closeAgent": "close_agent"}
AGENT_STATUS = {"pendingInit": "pending_init", "notFound": "not_found"}


# What `codex exec` would not say either: how Haskap starts it, each run.
UNSAID = ("--dangerously-bypass-hook-trust",)
# The socket the person is asked through (the spec's "ask"), "" when this run cannot ask.
WHERE = {"ask": ""}


# Prints one event line.
def emit(event: dict) -> None:
    print(json.dumps(event, ensure_ascii=False, separators=(",", ":")), flush=True)


class Failed(Exception):
    pass


# The app server: requests out, answers and events in.
class Server:

    # ``ready``: called in the child before it becomes Codex.
    def __init__(self, argv: list[str], ready=None) -> None:
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     encoding="utf-8", preexec_fn=ready)  # noqa: PLW1509
        self.events: queue.Queue = queue.Queue()
        self.answers: dict[int, queue.Queue] = {}
        self.next = 0
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    # Sorts what the server sends: an answer to its request, the rest to ``events``; None there
    # once it has ended.
    def _read(self) -> None:
        for line in self.proc.stdout:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if "method" not in m and m.get("id") in self.answers:
                self.answers[m["id"]].put(m)
            else:
                self.events.put(m)
        self.events.put(None)
        for q in list(self.answers.values()):
            q.put({"error": {"message": "Codex ended"}})

    def send(self, m: dict) -> None:
        with self.lock:
            try:
                self.proc.stdin.write(json.dumps(m) + "\n")
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass        # It ended: _read says so.

    # Returns: The result of request ``method``.
    # Errors: Failed with Codex's own words when it refuses it.
    def request(self, method: str, params: dict) -> dict:
        with self.lock:
            self.next += 1
            n = self.next
            q = self.answers[n] = queue.Queue()
        self.send({"id": n, "method": method, "params": params})
        got = q.get()
        del self.answers[n]
        if "error" in got:
            raise Failed(f"{method}: {got['error'].get('message') or 'refused'}")
        return got.get("result") or {}

    # Ends it: its thread let go, its input closed, then stopped if it goes on.
    def close(self, thread: str = "") -> None:
        if thread and self.proc.poll() is None:
            try:
                self.request("thread/unsubscribe", {"threadId": thread})
            except Failed:
                pass
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        for sig in (None, signal.SIGTERM, signal.SIGKILL):
            if sig is not None:
                self.proc.send_signal(sig)
            try:
                self.proc.wait(10)
                return
            except subprocess.TimeoutExpired:
                continue


# Returns: The person's answer to ``question`` (its words), or None when none came or this run
#   cannot ask. ``choices``: [{"label", "detail"}]; ``other``: whether own words are taken too.
def ask(question: str, choices: list[dict] | None = None, other: bool = True) -> str | None:
    where = WHERE["ask"]
    if not where:
        return None
    emit({"type": "question.asked", "question": question[:500]})
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(where)
            s.sendall(json.dumps({"op": "ask", "question": question, "choices": choices or [],
                                  "other": other}).encode() + b"\n")
            got = b""
            while not got.endswith(b"\n"):
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                got += chunk
        answer = json.loads(got or b"{}")
    except (OSError, ValueError):
        return None
    return str(answer.get("answer") or "") if answer.get("answered") else None


# Returns: Codex's own question (item/tool/requestUserInput) answered by the person, as the
#   protocol takes it; a question left unanswered has no answers. One that asks for a secret is
#   never put to the person: an answer is kept with the run.
def user_input(params: dict) -> dict:
    out = {}
    for q in params.get("questions") or []:
        said = None
        if not q.get("isSecret"):
            options = [{"label": str(o.get("label") or ""), "detail": str(o.get("description") or "")}
                       for o in q.get("options") or []]
            said = ask(str(q.get("question") or q.get("header") or ""), options,
                       bool(q.get("isOther")) or not options)
        out[q["id"]] = {"answers": [said] if said is not None else []}
    return {"answers": out}


# Returns: (what a form's field ``schema`` offers to choose from as ask's choices, {a choice's
#   label: the value it stands for}).
def field_choices(schema: dict) -> tuple[list[dict], dict]:
    if schema.get("type") == "boolean":
        values = {"Yes": True, "No": False}
    elif isinstance(schema.get("enum"), list):
        names = schema.get("enumNames") or schema["enum"]
        values = {str(n): v for n, v in zip(names, schema["enum"], strict=False)}
    elif isinstance(schema.get("oneOf"), list):
        values = {str(o.get("title") or o.get("const")): o.get("const") for o in schema["oneOf"]
                  if isinstance(o, dict)}
    else:
        values = {}
    return [{"label": k, "detail": ""} for k in values], values


# Returns: ``said`` (the person's words) as the value field ``schema`` takes.
# Errors: ValueError when it is not one.
def field_value(schema: dict, said: str, values: dict):
    if values:
        # (A choice may come with a note after it.)
        for label, value in values.items():
            if said == label or said.startswith(label + "\n"):
                return value
        raise ValueError("not one of its choices")
    kind = schema.get("type")
    if kind == "integer":
        return int(said.strip())
    if kind == "number":
        return float(said.strip())
    if kind == "array":
        items = schema.get("items") or {}
        known = {str(o.get("title") or o.get("const")): o.get("const")
                 for o in items.get("anyOf") or [] if isinstance(o, dict)} \
            or {str(v): v for v in items.get("enum") or []}
        picked = [p.strip() for p in said.replace("\n", ",").split(",") if p.strip()]
        if known and any(p not in known for p in picked):
            raise ValueError("not among its choices")
        return [known.get(p, p) for p in picked]
    return said


# Returns: An MCP server's question to the person (mcpServer/elicitation/request) answered by
#   them: a form field by field, a page to open by whether they did; "cancel" when no answer
#   came, "decline" when they chose not to answer.
def elicitation(params: dict) -> dict:
    who = f"The MCP server {params.get('serverName')} asks: "
    text = str(params.get("message") or "")
    if params.get("mode") == "url":
        said = ask(f"{who}{text}\n\nIt asks you to open this page: {params.get('url')}",
                   [{"label": "Done", "detail": "I opened it and finished there"},
                    {"label": "Decline", "detail": "Do not go on with this"}], other=False)
        return {"action": "cancel" if said is None else
                "accept" if said.startswith("Done") else "decline"}
    if params.get("mode") != "form":
        return {"action": "cancel"}
    schema = params.get("requestedSchema") or {}
    fields, needed = schema.get("properties") or {}, set(schema.get("required") or [])
    if not fields:
        said = ask(who + text, [{"label": "Accept", "detail": ""},
                                {"label": "Decline", "detail": ""}], other=False)
        return {"action": "cancel"} if said is None else \
            {"action": "accept", "content": {}} if said.startswith("Accept") else \
            {"action": "decline"}
    content = {}
    for name, field in fields.items():
        choices, values = field_choices(field)
        about = str(field.get("title") or name)
        if field.get("description"):
            about += f": {field['description']}"
        if field.get("type") == "array":
            items = field.get("items") or {}
            offered = [str(o.get("title") or o.get("const")) for o in items.get("anyOf") or []] \
                or [str(v) for v in items.get("enum") or []]
            about += f" (separate several with commas{': ' + ', '.join(offered) if offered else ''})"
        skip = {"label": "Leave it out", "detail": ""}
        end = {"label": "Decline", "detail": "Do not answer this server"}
        wrong = ""
        while True:
            said = ask(f"{who}{text}\n\n{about}{wrong}",
                       [*choices, *([] if name in needed else [skip]), end], other=not values)
            if said is None:
                return {"action": "cancel"}
            if said.startswith(end["label"]) and end["label"] not in values:
                return {"action": "decline"}
            if name not in needed and said.startswith(skip["label"]):
                break
            try:
                content[name] = field_value(field, said, values)
                break
            except ValueError:
                wrong = f"\n\n\"{said}\" cannot be used here. Please answer again."
    return {"action": "accept", "content": content}


# One task on the server: its thread, its turns, its events printed.
class Task:

    def __init__(self, server: Server, spec: dict) -> None:
        self.server, self.spec = server, spec
        self.thread = ""
        self.running = False
        self.status = ""
        self.others: set[str] = set()        # Sub-agents still working, by thread.
        self.final: str | None = None
        self.usage: dict = {}
        self.error = ""
        self.items: dict[str, str] = {}      # Codex's item ids: the event ids they were given.
        self.count = 0
        self.plan: tuple[str, list] | None = None

    def item_id(self) -> str:
        self.count += 1
        return f"item_{self.count - 1}"

    # Prints an error item, as `codex exec` prints a warning.
    def warn(self, message: str) -> None:
        if any(u in message for u in UNSAID):
            return
        emit({"type": "item.completed",
              "item": {"id": self.item_id(), "type": "error", "message": message}})

    # Starts (or continues, or branches) the thread and its first turn.
    def start(self) -> None:
        s = self.spec
        common = {"model": s["model"], "modelProvider": s["provider"],
                  "approvalPolicy": APPROVALS, "sandbox": "danger-full-access",
                  "config": {"bypass_hook_trust": True}}
        which = s.get("resume") or s.get("fork")
        if which:
            got = self.server.request("thread/resume" if s.get("resume") else "thread/fork",
                                      {"threadId": self.session(which), "excludeTurns": True,
                                       "cwd": s["cwd"], **common})
        else:
            # (No folder named, as `codex exec` names none: it works where it is started, and a
            # folder named here would be marked trusted, its own .codex loaded unchecked.)
            got = self.server.request("thread/start", {"ephemeral": False, **common})
        self.thread = got["thread"]["id"]
        if s.get("session"):
            Path(s["session"]).write_text(json.dumps({"id": self.thread, "kept": s.get("kept")}),
                                          encoding="utf-8")
        emit({"type": "thread.started", "thread_id": self.thread})
        self.running = True
        self.server.request("turn/start", {
            "threadId": self.thread, "turnTrigger": "exec",
            "input": [*({"type": "localImage", "path": i} for i in s.get("images") or []),
                      {"type": "text", "text": s["prompt"], "text_elements": []}],
            **({"outputSchema": s["output_schema"]} if s.get("output_schema") else {})})
        if s.get("goal"):
            # Its own goal, as its /goal command sets one: this turn works on it, and the next
            # ones follow by themselves until it is done.
            self.server.request("thread/goal/set", {
                "threadId": self.thread, "objective": s["prompt"], "status": "active",
                **({"tokenBudget": s["goal_tokens"]} if s.get("goal_tokens") else {})})

    # Returns: The id of the kept session ``which`` names: its most recent for "last", else the one
    #   with that id or name.
    # Errors: Failed when there is none.
    def session(self, which: str) -> str:
        if ID.fullmatch(which):
            return which
        cursor = None
        while True:
            got = self.server.request("thread/list", {
                "sortKey": "updated_at", "modelProviders": [], "limit": 100,
                **({"cursor": cursor} if cursor else {})})
            for t in got.get("data") or []:
                if which.lower() == "last" or which == t.get("name"):
                    return t["id"]
            cursor = got.get("nextCursor")
            if not cursor:
                break
        raise Failed("Codex has no session to go on with" if which.lower() == "last"
                     else f"Codex has no session named {which!r}")

    # Returns: ``item`` as `codex exec --json` gives it ({"type", ...}), or None for one it
    #   leaves out.
    def item(self, i: dict) -> dict | None:
        kind = i.get("type")
        if kind == "agentMessage":
            return {"type": "agent_message", "text": i.get("text") or ""}
        if kind == "reasoning":
            text = "\n".join(i.get("summary") or [])
            return {"type": "reasoning", "text": text} if text.strip() else None
        if kind == "commandExecution":
            return {"type": "command_execution", "command": i.get("command"),
                    "aggregated_output": i.get("aggregatedOutput") or "",
                    "exit_code": i.get("exitCode"),
                    "status": STATUS.get(i.get("status"), i.get("status"))}
        if kind == "fileChange":
            return {"type": "file_change", "changes": [
                {"path": c.get("path"), "kind": (c.get("kind") or {}).get("type")}
                for c in i.get("changes") or []],
                "status": "failed" if i.get("status") == "declined"
                else STATUS.get(i.get("status"), i.get("status"))}
        if kind == "mcpToolCall":
            r, e = i.get("result"), i.get("error")
            return {"type": "mcp_tool_call", "server": i.get("server"), "tool": i.get("tool"),
                    "arguments": i.get("arguments"),
                    "result": {"content": r.get("content"),
                               "structured_content": r.get("structuredContent")} if r else None,
                    "error": {"message": e.get("message")} if e else None,
                    "status": STATUS.get(i.get("status"), i.get("status"))}
        if kind == "collabAgentToolCall" and i.get("tool") in COLLAB_TOOLS:
            return {"type": "collab_tool_call", "tool": COLLAB_TOOLS[i["tool"]],
                    "sender_thread_id": i.get("senderThreadId"),
                    "receiver_thread_ids": i.get("receiverThreadIds") or [],
                    "prompt": i.get("prompt"),
                    "agents_states": {k: {"status": AGENT_STATUS.get(v.get("status"), v.get("status")),
                                          "message": v.get("message")}
                                      for k, v in (i.get("agentsStates") or {}).items()},
                    "status": STATUS.get(i.get("status"), i.get("status"))}
        # Its second version's sub-agents, which `codex exec` prints nothing for: the same event.
        if kind == "subAgentActivity" and i.get("kind") == "started":
            return {"type": "collab_tool_call", "tool": "spawn_agent",
                    "sender_thread_id": self.thread,
                    "receiver_thread_ids": [i.get("agentThreadId")], "prompt": None,
                    "agents_states": {}, "status": "completed", "agent": i.get("agentPath")}
        if kind == "webSearch":
            return {"type": "web_search", "query": i.get("query"), "action": i.get("action")}
        if kind == "imageGeneration":
            return {"type": "image_generation", "status": i.get("status"),
                    "path": self.picture(i.get("savedPath"))}
        return None

    # Returns: Where a picture it made (saved in its home) was copied to for the person, or its own
    #   place.
    def picture(self, saved: str | None) -> str | None:
        folder = self.spec.get("pictures")
        if not (saved and folder and Path(saved).is_file()):
            return saved
        Path(folder).mkdir(parents=True, exist_ok=True)
        place = Path(folder) / Path(saved).name
        try:
            shutil.copyfile(saved, place)
        except OSError:
            return saved
        return str(place)

    # Prints one event of the task's own thread.
    def event(self, method: str, p: dict) -> None:
        if method == "turn/started":
            self.running, self.status = True, ""
            emit({"type": "turn.started"})
        elif method in ("item/started", "item/completed"):
            raw = p.get("item") or {}
            got = self.item(raw)
            if got is None or method == "item/started" and got["type"] in ("agent_message",
                                                                           "reasoning"):
                return
            if method == "item/started":
                at = self.items.setdefault(raw["id"], "") or self.item_id()
                self.items[raw["id"]] = at
            else:
                at = self.items.pop(raw["id"], "") or self.item_id()
                if got["type"] == "agent_message":
                    self.final = got["text"]
            emit({"type": method.replace("/", "."), "item": {"id": at, **got}})
        elif method == "turn/plan/updated":
            todo = [{"text": s.get("step"), "completed": s.get("status") == "completed"}
                    for s in p.get("plan") or []]
            kind = "item.updated" if self.plan else "item.started"
            self.plan = (self.plan[0] if self.plan else self.item_id(), todo)
            emit({"type": kind, "item": {"id": self.plan[0], "type": "todo_list", "items": todo}})
        elif method == "thread/tokenUsage/updated":
            self.usage = (p.get("tokenUsage") or {}).get("total") or {}
        elif method == "error":
            e = p.get("error") or {}
            self.error = str(e.get("message") or "")
            if e.get("additionalDetails"):
                self.error += f" ({e['additionalDetails']})"
            emit({"type": "error", "message": self.error})
        elif method == "turn/completed":
            self.turn_done(p.get("turn") or {})

    def turn_done(self, turn: dict) -> None:
        if self.plan:
            emit({"type": "item.completed", "item": {"id": self.plan[0], "type": "todo_list",
                                                     "items": self.plan[1]}})
            self.plan = None
        self.running, self.status = False, str(turn.get("status") or "")
        if self.status == "completed":
            u = self.usage
            emit({"type": "turn.completed", "usage": {
                "input_tokens": u.get("inputTokens", 0),
                "cached_input_tokens": u.get("cachedInputTokens", 0),
                "output_tokens": u.get("outputTokens", 0),
                "reasoning_output_tokens": u.get("reasoningOutputTokens", 0)}})
        else:
            e = turn.get("error") or {}
            message = e.get("message") or self.error or "turn " + (self.status or "failed")
            emit({"type": "turn.failed", "error": {"message": message}})

    # Answers one request of the server's, each in a thread of its own (a question waits as long
    #   as the person takes, while Codex goes on).
    def answer(self, m: dict) -> None:
        method, params = m.get("method"), m.get("params") or {}
        if method == "item/tool/requestUserInput":
            out = {"result": user_input(params)}
        elif method == "mcpServer/elicitation/request":
            out = {"result": elicitation(params)}
        else:
            # (Codex asks for no approval here; every command is checked in its hook.)
            out = {"error": {"code": -32601, "message": f"{method} is not used in a Haskap run"}}
        self.server.send({"id": m["id"], **out})

    # Returns: Whether another turn follows by itself: an active goal's, or a sub-agent is still
    #   working, whose answer may start one.
    def goes_on(self) -> bool:
        if self.status != "completed":
            return False
        if self.others:
            return True
        try:
            goal = self.server.request("thread/goal/get", {"threadId": self.thread}).get("goal")
        except Failed:
            return False        # (Its goals are off.)
        return bool(goal) and goal.get("status") == "active"

    # Follows the task to its end.
    # Returns: Whether its last turn completed.
    def follow(self) -> bool:
        waited = None        # Since when no turn runs, though one may follow.
        while True:
            try:
                m = self.server.events.get(timeout=1.0)
            except queue.Empty:
                m = {}
            if m is None:
                self.error = self.error or "Codex ended before its turn did"
                if self.running:
                    emit({"type": "turn.failed", "error": {"message": self.error}})
                return not self.running and self.status == "completed"
            method, p = m.get("method", ""), m.get("params") or {}
            if method and "id" in m:
                threading.Thread(target=self.answer, args=(m,), daemon=True).start()
            elif method == "thread/status/changed" and p.get("threadId") != self.thread:
                busy = (p.get("status") or {}).get("type") == "active"
                (self.others.add if busy else self.others.discard)(p.get("threadId"))
            elif method in ("configWarning", "deprecationNotice"):
                self.warn(str(p.get("summary") or "")
                          + (f" ({p['details']})" if p.get("details") else ""))
            elif method == "warning" and p.get("threadId") in (None, self.thread):
                self.warn(str(p.get("message") or ""))
            elif method and p.get("threadId") == self.thread:
                self.event(method, p)
            if self.running:
                waited = None
                continue
            if waited is None or self.others:
                waited = time.monotonic()
                if not self.goes_on():
                    return self.status == "completed"
            elif time.monotonic() - waited > FOLLOWS_S:
                return self.status == "completed"


# Returns: Whether this session (``thread``) is writing memories: a job of its own under way in
#   Codex's memories database in ``folder`` (codex-rs/state/memory_migrations, jobs).
def writing_memories(folder: Path, thread: str) -> bool:
    for db in sorted(folder.glob("memories*.sqlite")):
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
            try:
                n = con.execute("SELECT count(*) FROM jobs WHERE status = 'running' AND "
                                "worker_id = ?", (thread,)).fetchone()[0]
            finally:
                con.close()
        except sqlite3.Error:
            continue
        if n:
            return True
    return False


# Waits until the memories Codex writes in the background (from earlier sessions) are written.
def wait_for_memories(folder: Path, thread: str, server: Server) -> None:
    quiet = 0
    said = False
    while quiet < MEMORY_LOOKS and server.proc.poll() is None:
        if writing_memories(folder, thread):
            quiet = 0
            if not said:
                emit({"type": "memories.started"})
                said = True
        else:
            quiet += 1
        time.sleep(MEMORY_LOOK_S)
    if said:
        emit({"type": "memories.completed"})


def main() -> int:
    at = sys.argv.index("--")
    spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    WHERE["ask"] = str(spec.get("ask") or "")
    ready = None
    if spec.get("confine"):
        # (Its environment holds the run's grant, as Codex's: closed to the jail's programs.)
        sys.path.insert(0, spec["confine"])
        import confine

        confine.not_dumpable()
        ready = confine.dumpable_again
    server = Server(sys.argv[at + 1:], ready)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: (server.close(), os._exit(130)))
    task = Task(server, spec)
    try:
        server.request("initialize", {"clientInfo": CLIENT,
                                      "capabilities": {"experimentalApi": True}})
        server.send({"method": "initialized"})
        task.start()
        done = task.follow()
        if done and task.final is not None:
            Path(spec["last_message"]).write_text(task.final, encoding="utf-8")
        if done and spec.get("memories"):
            wait_for_memories(Path(spec["memories"]), task.thread, server)
    except Failed as exc:
        emit({"type": "error", "message": str(exc)})
        done = False
    finally:
        server.close(task.thread)
    return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main())
