# harness/haskap_agents/activity.py
# Purpose: What Haskap and its guests do in a conversation, recorded call by call while the turn
#   runs: every tool call made through Haskap's MCP server (harness.haskap_agents.tools.Server:
#   its workspace tools, its readers read_document, query_data and inspect_archive, its catalog
#   lookups, Library finds, web searches and page reads, the guests' tools),
#   each with its start and end time, the tool, a short safe summary of its arguments (paths, the
#   query, the command; never a file's contents or a secret, each value capped), a summary of its
#   result (counts, exit status, matches, the size written), its state (running, done, failed,
#   refused with the refusal's reason, or waiting for the person's yes on a voice call until they
#   answer: wait_for_yes, answered), for an edit its diff (capped, the whole of it kept
#   beside the record) and for a command its output's tail, live while it runs. The conversation's
#   view returns it grouped by turn (view), the running turn included; a voice call's poll reads
#   the running turn alone (running).
# Used by: harness.haskap_agents.tools (Server.call: Recorder), harness.haskap_agents.conversation
#   (a turn of Haskap's: turn; Conversation.add tags each message with the running turn;
#   Conversation.view: view), harness.haskap_agents.groupchat (a guest's turn), harness.
#   haskap_agents.workspace_tools and research (what a call adds: note, refuse), harness.ui.
#   workspace_routes (the whole diff: diff_of), harness.voice.call (a question waiting for the
#   person's yes: wait_for_yes, answered; the running turn for the call's tiles: running),
#   tests/haskap_agents/test_activity.py.
#
# This only records: nothing a control enforces reads it or changes because of it, and a record
# that cannot be written never fails the call. The workspace's own audit (workspace-audit.jsonl)
# and the conversation's messages are kept as they were.
#
# Kept in the conversation's memory folder (harness.haskap_agents.ledger.folder), beside the
# workspace, never in it:
#   activity.jsonl       one line per event: {"e": "turn", "turn", "who", "name", "t0"} when a turn
#                        starts; {"e": "act", ...the action} when a call ends; {"e": "end", "turn",
#                        "t1", "state"} when the turn ends
#   activity-diffs/<id>.diff   an edit's whole diff (a unified diff, at most DIFF_FILE_BYTES)
# The running turns and their calls under way are held in this process (several agents may write
# at once in a text chat: harness.haskap_agents.groupchat._turns), so the view shows them while
# they run.
#
# An action: {"id", "turn", "who" (agent id: "haskap" or a guest's), "name", "tool", "kind" (what
# the page words it by: read, run, edit, web_search, look, ...), "group" (like actions in a row
# are shown together: "read", "look", "web"), "target" (what it acts on, in a few words), "code"
# (the target is a command), "helpers" (those it asked: harness.haskap_agents.helpers), "args" (the safe summary), "t0", "t1", "state", "why", "meta" (its
# result in a few words), "result" (counts), and when it has them: "diff" ({"path", "status",
# "added", "removed", "hunks", "cut", "whole"}: harness.host.deliverables.parse_patch's shape),
# "out" ({"lines" (the tail, an error line starting "!"), "total", "saved", "code",
# "timed_out"}), "files" ([{"path", "change": "new" | "changed" | "deleted"}]: what it changed in
# the workspace), "results" (a web search's titles and sites).

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import stat
import threading
import time
from pathlib import Path

from harness.runtime.data_copy import deepcopy

RECORD = "activity.jsonl"
DIFFS = "activity-diffs"
# One value of an argument summary: at most this many characters (a command, the query).
ARG_CHARS = 300
# A failure's or refusal's reason, and a result's few words.
WHY_CHARS = 300
# The diff an action carries: at most this many lines (the whole diff is kept beside it).
DIFF_LINES = 80
DIFF_FILE_BYTES = 2_000_000
# A command's output tail: at most this many lines and characters.
TAIL_LINES = 40
TAIL_CHARS = 6000
# The view: at most this many turns, read from at most this much of the record's end.
VIEW_TURNS = 40
READ_BYTES = 3_000_000
# How many web results an action keeps (title and site only).
WEB_RESULTS = 8

_MU = threading.RLock()
# The running turns of each conversation, oldest first: [{"id", "who", "name", "t0",
#   "actions": [...]}].
_TURNS: dict[str, list[dict]] = {}
# The call under way in this thread: (conversation id, action).
_LOCAL = threading.local()
# The actions waiting for the person's yes now (wait_for_yes), in this process: action id ->
#   {"cid", "turn", "root"}. One the record says waits that is not here (its question went with
#   a restart or the call) shows as not answered.
_WAITING: dict[str, dict] = {}

# What each tool is, for the page: (kind, group). A tool not here is "tool".
KINDS = {
    "workspace_list": ("list", ""), "workspace_read": ("read", "read"),
    "workspace_search": ("search", ""), "workspace_write": ("write", ""),
    "workspace_edit": ("edit", ""), "workspace_delete": ("delete", ""),
    "workspace_copy_in": ("copy_in", ""), "workspace_extract": ("extract", ""),
    "workspace_run": ("run", ""), "workspace_give": ("give", ""),
    "read_document": ("read", "read"), "query_data": ("query", ""),
    "inspect_archive": ("archive", "read"),
    "list_entries": ("list_entries", "look"), "read_entry": ("read_entry", "look"),
    "compare_entries": ("read_entry", "look"),
    "search_tools": ("search_tools", "look"), "list_agents": ("list_agents", "look"),
    "list_saved_agents": ("list_agents", "look"),
    "list_machines": ("list_machines", "look"), "check_fit": ("check_fit", "look"),
    "find_library": ("library", ""), "search_memory": ("memory", ""),
    "web_search": ("web_search", "web"), "read_page": ("read_page", "web"),
    "research_report": ("deep_research", ""),
    "ask_questions": ("ask_questions", ""), "propose_task": ("propose_task", ""),
    "propose_workflow": ("propose_workflow", ""), "invite_guest": ("invite_guest", ""),
    "propose_agent": ("propose_agent", ""),
    "remember": ("remember", ""),
    "give_verdict": ("give_verdict", ""), "remember_request": ("standing", ""),
    "forget_request": ("standing", ""), "show_deliverable": ("show_deliverable", ""),
    "propose_change": ("propose_change", ""), "tell_step": ("tell_step", ""),
    # Reusable workflows (harness.haskap_agents.workflow_recipes).
    "propose_reusable_workflow": ("propose_reusable_workflow", ""),
    "save_proposed_workflow": ("save_proposed_workflow", ""),
    "list_saved_workflows": ("list_saved_workflows", "look"),
    "read_saved_workflow": ("read_saved_workflow", "look"),
    # The workflow before a project's merges (harness.haskap_agents.merge_workflow).
    "set_before_merge": ("set_before_merge", ""),
    # A saved workflow at set times (harness.haskap_agents.schedule_workflow).
    "schedule_workflow": ("schedule_workflow", ""),
    # A chat of its own for another goal (harness.haskap_agents.new_chat).
    "suggest_new_chat": ("suggest_new_chat", ""),
    # Its chat opened to agents that join by themselves, or its places (places.py).
    "set_places": ("set_places", ""),
    # Offering to save something as the person asked (harness.haskap_agents.saving).
    "propose_save": ("propose_save", ""),
    # Having one of the person's custom entries do something (harness.haskap_agents.entry_tools).
    "use_custom_entry": ("custom_entry", ""),
    # A voice call's: asking the person to approve an action, or to confirm one (Yes or No).
    "ask_person": ("ask_yes", ""), "ask_to_do": ("ask_yes", ""),
    # Haskap's own, not a tool: its turn waiting for an install the person chose (planner).
    "wait_install": ("wait_install", ""),
    # Haskap's own, not a tool: an agent moving to the next model on its list when its model
    # failed (harness.haskap_agents.groupchat.on_backups), said only in its turn's steps.
    "model_switch": ("model_switch", ""),
    # Helpers an agent asked (harness.haskap_agents.helpers), each kept on the action ("helpers").
    "ask_helpers": ("ask_helpers", ""), "report": ("report", ""),
}

# Argument keys that may be summarized, by tool; every other key is left out (a file's text, an
# edit's find and replace, a remembered fact) or only counted.
_SAFE = {
    "workspace_list": ("path",), "workspace_read": ("path", "offset"),
    "workspace_search": ("text", "path", "regex"), "workspace_write": ("path", "append", "about"),
    "workspace_edit": ("path", "all"), "workspace_delete": ("path",),
    "workspace_copy_in": ("item", "attachment", "into", "about"),
    "workspace_extract": ("path", "into"), "workspace_run": ("command", "seconds"),
    "workspace_give": ("paths",), "read_document": ("path", "pages", "sheet", "range"),
    "query_data": ("sources", "sql", "max_rows"), "inspect_archive": ("command", "path", "entry"),
    "read_entry": ("id",), "compare_entries": ("entries",), "check_fit": ("entry", "machine"), "search_tools": ("query", "needs", "k"),
    "find_library": ("words", "kind", "days", "attach"), "search_memory": ("query", "scope"),
    "web_search": ("query",), "read_page": ("url",), "research_report": ("question",),
    "invite_guest": ("guest",),
    "give_verdict": ("verdict",), "propose_task": ("title",), "propose_agent": ("name",),
    "propose_save": ("name",), "use_custom_entry": ("tool",),
    "wait_install": ("entry", "name"), "model_switch": ("from", "to", "why"),
    "ask_helpers": (), "report": (),
}
# Keys only counted (their size), never shown.
_COUNTED = ("text", "find", "replace", "instructions", "answer", "summary", "points", "plan",
            "workflow", "questions", "sources_list", "disagreement")
# For a tool with no list above: these keys, when a short string, a number or a flag.
_GENERIC = ("id", "name", "path", "query", "entry", "guest", "machine", "topic", "kind", "step",
            "node", "title")


def _now() -> float:
    return round(time.time(), 3)


# Returns: The folder this record is kept in (the conversation's memory folder).
def _folder(cid: str, root: Path | None) -> Path:
    from harness.haskap_agents import ledger

    return ledger.folder(cid, root)


def record_path(cid: str, root: Path | None = None) -> Path:
    return _folder(cid, root) / RECORD


# Returns: ``text`` with secret-shaped strings removed (harness.record.redaction), whitespace
#   folded when ``fold``, cut to ``limit`` characters with "…".
def safe(text, limit: int = ARG_CHARS, *, fold: bool = True) -> str:
    s = str(text if text is not None else "")
    if fold:
        s = " ".join(s.split())
    with contextlib.suppress(Exception):
        from harness.record import redaction

        s = redaction.redact(s)
    return s if len(s) <= limit else s[:max(0, limit - 1)] + "…"


# Returns: A path as the person reads it: a workspace path without its prefix, an attached file
#   by its name ("attached: budget.xlsx").
def _path(raw) -> str:
    p = str(raw or "").strip()
    if p.startswith("@workspace/"):
        p = p[len("@workspace/"):]
    elif p.startswith("@attachments/"):
        p = p.rsplit("/", 1)[-1]
    return safe(p, 200)


# Returns: A web address without its query or fragment (where a token could be): host and path.
def _url(raw) -> str:
    from urllib.parse import urlsplit

    try:
        u = urlsplit(str(raw or "").strip())
    except ValueError:
        return ""
    return safe((u.netloc + u.path) if u.netloc else "", 200)


# Returns: The safe summary of a call's ``args`` to ``tool`` (see the module header).
def summarize_args(tool: str, args) -> dict:
    a = args if isinstance(args, dict) else {}
    out: dict = {}
    keys = _SAFE.get(tool)
    from harness.record import redaction

    for k, v in a.items():
        if redaction.secret_key(k):
            continue
        allowed = k in keys if keys is not None else (k in _GENERIC and k not in _COUNTED)
        if not allowed:
            if isinstance(v, str):
                out[f"{k}_chars"] = len(v)
            elif isinstance(v, list | dict):
                out[f"{k}_count"] = len(v)
            continue
        if isinstance(v, bool | int | float):
            out[k] = v
        elif k in ("path", "attachment", "into"):
            out[k] = _path(v)
        elif k == "url":
            out[k] = _url(v)
        elif k == "paths" and isinstance(v, list):
            out[k] = [_path(x) for x in v[:10]]
        elif k == "sources" and isinstance(v, list):
            out[k] = [_path((x or {}).get("path") if isinstance(x, dict) else x) for x in v[:10]]
        elif isinstance(v, str):
            if keys is None and len(v) > 80:
                continue
            out[k] = safe(v)
    return out


# ----------------------------------------------------------------- turns

# Starts a turn of ``who`` (an agent id; ``name`` how the person knows it) in conversation
#   ``cid``. Returns: The turn (its "id").
def begin_turn(cid: str, root: Path | None, who: str, name: str) -> dict:
    t = {"id": "t" + secrets.token_hex(6), "who": str(who), "name": str(name), "t0": _now(),
         "actions": [], "root": root}
    with _MU:
        _TURNS.setdefault(cid, []).append(t)
    # (What this thread says from now is said in this turn: running_turn.)
    _LOCAL.turn = (cid, t)
    _append(cid, root, {"e": "turn", "turn": t["id"], "who": t["who"], "name": t["name"],
                        "t0": t["t0"]})
    return t


# Ends turn ``t`` of ``cid`` as ``state`` (done, stopped or failed); a call still marked running
#   (its result never came) ends as failed.
def end_turn(cid: str, root: Path | None, t: dict, state: str = "done") -> None:
    with _MU:
        live = _TURNS.get(cid) or []
        live[:] = [x for x in live if x is not t]
        if not live:
            _TURNS.pop(cid, None)
        left = [a for a in t["actions"] if a.get("state") == "running"]
    for a in left:
        a.update(state="failed", t1=_now(), why="The turn ended before this call answered.")
        a.pop("live", None)
        _append(cid, root, {"e": "act", **a})
    if getattr(_LOCAL, "turn", None) and _LOCAL.turn[1] is t:
        _LOCAL.turn = None
    _append(cid, root, {"e": "end", "turn": t["id"], "t1": _now(), "state": str(state)})


# Notes that agent ``who``'s running turn in ``cid`` is writing a call to ``tool`` (its model is
#   writing the call's arguments, which can take a minute for a whole plan; nothing has run yet),
#   or, with ``tool`` empty, that it no longer is. Shown as the turn's "preparing", {"tool", "kind",
#   "t0"}, until the call starts (Recorder.start) or the model's next response begins. Only a
#   runtime that says so gives it (Claude Code's partial messages: claude_runtime._partial);
#   with any other the turn shows its steps as before. Nothing when ``who`` has no running turn.
#   An MCP tool's name as Claude Code gives it ("mcp__haskap__propose_task") is taken as its own.
# Returns: None.
def preparing(cid: str, who: str, tool: str = "") -> None:
    name = str(tool or "")
    if name.startswith("mcp__"):
        name = name.rsplit("__", 1)[-1]
    with _MU:
        t = next((x for x in reversed(_TURNS.get(str(cid)) or []) if x["who"] == who), None)
        if t is None:
            return
        if not name:
            t.pop("preparing", None)
        elif (t.get("preparing") or {}).get("tool") != name:
            t["preparing"] = {"tool": name, "kind": KINDS.get(name, ("tool", ""))[0],
                              "t0": _now()}


# Returns: Conversation ``cid``'s running turn of agent ``who`` (the latest), else its latest
#   running turn of anyone (a call made for the turn under way),
#   or None. Hold _MU.
def _turn_of(cid: str, who: str = "") -> dict | None:
    live = _TURNS.get(cid) or []
    return next((t for t in reversed(live) if t["who"] == who), None) or (live[-1] if live else None)


# Returns: Conversation ``cid``'s running turn with id ``tid``, or None. Hold _MU.
def _turn_id(cid: str, tid) -> dict | None:
    return next((t for t in _TURNS.get(cid) or [] if t["id"] == tid), None)


# A turn of ``who`` in ``cid`` for a with-block: its state is ``t["state"]`` when the block set
#   it, else "done" (or "failed" when the block raised).
@contextlib.contextmanager
def turn(cid: str, root: Path | None, who: str, name: str):
    t = None
    with contextlib.suppress(Exception):
        t = begin_turn(cid, root, who, name)
    if t is None:
        yield {}
        return
    try:
        yield t
    except BaseException:
        with contextlib.suppress(Exception):
            end_turn(cid, root, t, t.get("state") or "failed")
        raise
    with contextlib.suppress(Exception):
        end_turn(cid, root, t, t.get("state") or "done")


# Returns: The id of conversation ``cid``'s running turn this thread speaks in (else its latest),
#   or "".
def running_turn(cid: str) -> str:
    mine = getattr(_LOCAL, "turn", None)
    with _MU:
        if mine and mine[0] == cid and any(x is mine[1] for x in _TURNS.get(cid) or []):
            return mine[1]["id"]
        t = _turn_of(cid)
        return t["id"] if t else ""


# ----------------------------------------------------------------- calls

# Records the calls one MCP server answers for conversation ``cid``, as agent ``who`` (named
# ``name``): given to harness.haskap_agents.tools.Server.
class Recorder:
    def __init__(self, cid: str, root: Path | None = None, who: str = "haskap",
                 name: str = "Haskap"):
        self.cid, self.root, self.who, self.name = cid, root, who, name

    # Notes a call to ``tool`` with ``args`` as running (in a turn: the running one, else one of
    #   its own). Returns: The action.
    def start(self, tool: str, args) -> dict:
        with _MU:
            t = _turn_of(self.cid, self.who)
        own = None
        if t is None:
            t = own = begin_turn(self.cid, self.root, self.who, self.name)
        kind, group = KINDS.get(tool, ("tool", ""))
        with _MU:
            t.pop("preparing", None)          # the call it was writing runs now
        safe_args = summarize_args(tool, args)
        a = {"id": "a" + secrets.token_hex(6), "turn": t["id"], "who": self.who,
             "name": self.name, "tool": tool, "kind": kind, "group": group,
             "target": _target(tool, safe_args), "code": kind == "run", "args": safe_args,
             "t0": _now(), "t1": None, "state": "running"}
        with _MU:
            t["actions"].append(a)
        _LOCAL.call = (self.cid, a, own)
        return a

    # Notes action ``a``'s end: its handler answered ``text`` (``error`` when refused or failed).
    def finish(self, a: dict, text: str, error: bool) -> None:
        cur = getattr(_LOCAL, "call", None)
        own = cur[2] if cur and cur[1] is a else None
        _LOCAL.call = None
        with _MU:
            noted = a.pop("noted", {})
            live = a.pop("live", None)
            result = _result(a["tool"], a["args"], str(text or ""), bool(error))
            if result.get("target"):
                a["target"] = result.pop("target")
            for k, v in result.items():
                a.setdefault(k, v)
            for k, v in noted.items():
                if v is not None:
                    a[k] = v
            state = noted.get("state") or ("failed" if error else "done")
            a["state"] = state
            if state in ("failed", "refused") and not a.get("why"):
                a["why"] = _first_line(text)
            a["t1"] = _now()
            if live and "out" not in a:
                a["out"] = _tail_of(live)
            rec = deepcopy(a)
        _append(self.cid, self.root, {"e": "act", **rec})
        if own is not None:
            end_turn(self.cid, self.root, own, "done")


# Adds ``fields`` to the call under way in this thread (what its tool knows best: the diff, the
#   output, what it changed, a refusal): kept when the call ends. Nothing when no call runs.
def note(**fields) -> None:
    cur = getattr(_LOCAL, "call", None)
    if not cur:
        return
    with _MU:
        a = cur[1]
        if "live" in fields:
            a["live"] = fields.pop("live")
        a.setdefault("noted", {}).update(fields)


# Puts ``fields`` on the call under way in this thread at once, for the page to show while it runs
#   (its helpers: harness.haskap_agents.helpers); they are kept with it when it ends. A value that
#   goes on changing is changed only while held().
def show(**fields) -> None:
    cur = getattr(_LOCAL, "call", None)
    if cur:
        with _MU:
            cur[1].update(fields)


# Returns: The lock under which what a running call shows is read, for a with-block that changes it.
def held():
    return _MU


# Returns: A call to ``tool`` with ``args`` as one of a helper's steps: {"tool", "kind", "target",
#   "state": "running", "t0"}, summarized as an action is.
def step_of(tool: str, args) -> dict:
    a = summarize_args(tool, args)
    return {"tool": tool, "kind": KINDS.get(tool, ("tool", ""))[0], "target": _target(tool, a),
            "state": "running", "t0": _now()}


# Returns: What changes on helper step ``s`` when its call answered ``text`` (``error``: refused or
#   failed).
def step_done(s: dict, text: str, error: bool) -> dict:
    got = _result(s["tool"], {}, str(text or ""), bool(error))
    return {"state": "failed" if error else "done", "t1": _now(),
            **({"why": _first_line(text)} if error else {}),
            **{k: got[k] for k in ("meta", "target") if got.get(k)}}


# Marks the call under way in this thread as refused, with ``why``.
def refuse(why: str) -> None:
    note(state="refused", why=safe(why, WHY_CHARS))


# Marks the call under way in this thread as waiting for the person's yes to ``what`` (a few
#   words: what would be done), until answered says how it ended. Only records: the question
#   itself is asked and answered where it always was (a voice call's Yes and No). Only a call of
#   conversation ``of`` that has not ended counts: one left behind in this thread (its answer never
#   came) would take the question to where nobody sees it.
# Returns: The action's id, or "" when no such call is under way here.
def wait_for_yes(what: str, of: str) -> str:
    cur = getattr(_LOCAL, "call", None)
    if not cur or cur[0] != of or cur[1].get("state") != "running":
        return ""
    cid, a = cur[0], cur[1]
    with _MU:
        t = _turn_id(cid, a.get("turn"))
        root = t.get("root") if t is not None else None
        _WAITING[a["id"]] = {"cid": cid, "turn": a.get("turn"), "root": root}
    note(state="waiting", target=safe(what, 200))
    return a["id"]


# Notes how action ``aid`` (wait_for_yes's) ended: ``state`` "done" (answered: ``meta`` says
#   how, "you said yes"), "failed" (``why``) or "stopped" (not answered). Nothing when it no
#   longer waits.
def answered(aid: str, state: str, meta: str = "", why: str = "") -> None:
    with _MU:
        w = _WAITING.pop(str(aid or ""), None)
    if w is None:
        return
    cid, root = w["cid"], w["root"]
    fields = {"state": str(state), "t1": _now()}
    if meta:
        fields["meta"] = safe(meta, WHY_CHARS)
    if why:
        fields["why"] = safe(why, WHY_CHARS)
    rec = None
    with _MU:
        t = _turn_id(cid, w["turn"])
        a = next((x for x in t["actions"] if x.get("id") == aid), None) if t is not None else None
        if a is not None:
            if a.get("state") == "running":         # its tool has not answered yet
                a.setdefault("noted", {}).update(fields)
                return
            a.update(fields)
            rec = {k: v for k, v in a.items()}
    if rec is None:
        last = next((d for d in reversed(_lines(cid, root))
                     if d.get("e") == "act" and d.get("id") == aid), None)
        if last is None:
            return
        rec = {**{k: v for k, v in last.items() if k != "e"}, **fields}
    _append(cid, root, {"e": "act", **rec})


# Action ``a`` as shown: one the record says waits for a yes nobody can give any more (not in
#   _WAITING) is not answered.
def _settled(a: dict) -> dict:
    if a.get("state") == "waiting":
        with _MU:
            still = a.get("id") in _WAITING
        if not still:
            a.update(state="stopped", meta="not answered")
    return a


def _first_line(text) -> str:
    s = str(text or "").strip()
    first = s.splitlines()[0] if s else ""
    return safe(first, WHY_CHARS)


# Returns: What a call to ``tool`` acts on, in a few words, from its safe arguments.
def _target(tool: str, a: dict) -> str:
    def q(s):
        return f"“{s}”" if s else ""
    if tool == "workspace_list":
        return a.get("path") or "the workspace"
    if tool in ("workspace_read", "workspace_write", "workspace_edit", "workspace_delete",
                "workspace_extract", "read_document", "inspect_archive"):
        return a.get("path") or ""
    if tool == "workspace_search":
        return q(a.get("text"))
    if tool == "workspace_copy_in":
        return a.get("attachment") or (f"Library item {str(a.get('item') or '')[:12]}"
                                       if a.get("item") else "a file")
    if tool == "workspace_run":
        return a.get("command") or ""
    if tool == "workspace_give":
        return ", ".join(a.get("paths") or [])
    if tool == "query_data":
        return ", ".join(a.get("sources") or []) or "data"
    if tool == "search_tools" and a.get("needs"):
        # (A search per need: the needs, one after another.)
        return "; ".join(str(n) for n in a.get("needs") or [] if n)[:ARG_CHARS]
    if tool in ("search_tools", "web_search", "search_memory"):
        return q(a.get("query"))
    if tool == "read_entry":
        return str(a.get("id") or "")
    if tool == "compare_entries":
        return ", ".join(str(i) for i in a.get("entries") or [])
    if tool == "wait_install":
        return str(a.get("name") or a.get("entry") or "")
    if tool == "model_switch":
        return f"{a.get('from') or ''} → {a.get('to') or ''}" + (
            f" · {a['why']}" if a.get("why") else "")
    if tool == "use_custom_entry":
        return str(a.get("tool") or "")
    if tool == "check_fit":
        return f"{a.get('entry') or ''} on {a.get('machine') or ''}".strip()
    if tool == "list_entries":
        return "catalog entries"
    if tool == "list_agents":
        return "agents in the catalog"
    if tool == "list_saved_agents":
        return "your saved agents"
    if tool == "list_machines":
        return "machines"
    if tool == "find_library":
        return q(a.get("words")) or (f"item {str(a.get('attach'))[:12]}" if a.get("attach")
                                      else "your Library")
    if tool == "read_page":
        return a.get("url") or ""
    if tool == "research_report":
        return q(a.get("question"))
    if tool == "invite_guest":
        return str(a.get("guest") or "a guest")
    if tool == "propose_task":
        return str(a.get("title") or "a plan")
    if tool == "suggest_new_chat":
        return str(a.get("title") or "another goal")
    if tool == "schedule_workflow":
        return str(a.get("when") or "a workflow")
    if tool == "propose_agent":
        return str(a.get("name") or "an agent")
    if tool == "give_verdict":
        return str(a.get("verdict") or "its verdict")
    if tool == "ask_helpers":
        n = a.get("helpers_count") or 0
        return f"{n} helper{'s' if n != 1 else ''}" if n else "helpers"
    if tool == "ask_questions":
        n = a.get("questions_count") or 0
        return f"{n} question{'s' if n != 1 else ''}" if n else "questions"
    return str(a.get("path") or a.get("query") or a.get("id") or a.get("name") or "")


def _num(n: int) -> str:
    return f"{int(n):,}"


def _json_after(text: str):
    i = text.find("{")
    if i < 0:
        return None
    with contextlib.suppress(ValueError):
        return json.loads(text[i:])
    return None


# Returns: What a call's answer says, in a few words and counts: {"meta", "result",
#   "results"?} (the parts its tool's answer gives; the tool's own note wins over these).
def _result(tool: str, args: dict, text: str, error: bool) -> dict:
    if error:
        return {}
    out: dict = {}
    try:
        if tool == "workspace_list":
            d = json.loads(text) if text.startswith("{") else None
            if d:
                out["meta"] = f"{_num(d.get('files') or 0)} files · {d.get('bytes') or ''}".strip(" ·")
                out["result"] = {"files": d.get("files") or 0}
            else:
                out["meta"] = "empty"
        elif tool == "workspace_read":
            m = re.match(r"^.*?: characters ([\d,]+) to ([\d,]+) of ([\d,]+)", text)
            if m:
                total = int(m.group(3).replace(",", ""))
                start, end = (int(m.group(i).replace(",", "")) for i in (1, 2))
                out["meta"] = (f"{_num(total)} characters" if start == 0 and end >= total else
                               f"characters {_num(start)}–{_num(end)} of {_num(total)}")
                out["result"] = {"chars": end - start}
        elif tool == "workspace_search":
            m = re.match(r"^(\d+) matching line", text)
            n = int(m.group(1)) if m else 0
            out["meta"] = f"{n} match{'es' if n != 1 else ''}" if m else "no matches"
            out["result"] = {"matches": n}
        elif tool == "read_document":
            first = text.split("\n", 1)[0]
            m = re.search(r"characters (\d+)-(\d+) of (\d+)", first)
            if m:
                out["meta"] = f"{_num(int(m.group(3)))} characters"
            else:
                m = re.search(r"(\d+) rows x (\d+) columns", first)
                out["meta"] = f"{m.group(1)} rows" if m else ""
        elif tool == "query_data":
            m = re.search(r"Result: (\d+) row", text)
            out["meta"] = f"{m.group(1)} rows" if m else "tables listed"
            out["result"] = {"rows": int(m.group(1)) if m else 0}
        elif tool == "inspect_archive":
            m = re.search(r"(\d[\d,]*) (?:entries|files)", text)
            out["meta"] = f"{m.group(1)} entries" if m else ""
        elif tool in ("list_entries", "list_agents", "list_machines", "list_saved_agents"):
            d = json.loads(text)
            rows = d if isinstance(d, list) else (d.get("entries") or d.get("machines")
                                                   or d.get("agents") or []) \
                if isinstance(d, dict) else []
            n = len(rows) if isinstance(rows, list) else 0
            word = {"list_entries": "entries", "list_agents": "agents",
                    "list_saved_agents": "agents", "list_machines": "machines"}[tool]
            out["meta"] = f"{n} {word}" if n else ""
        elif tool == "read_entry":
            d = json.loads(text)
            if isinstance(d, dict):
                name = safe(d.get("name") or "", 80)
                if name:
                    out["target"] = name
                inst = d.get("installed")
                out["meta"] = "installed here" if inst is True else (
                    "not installed here" if inst is False else "")
        elif tool == "search_tools":
            d = json.loads(text)
            n = 0
            if isinstance(d, dict):
                n = len(d.get("results") or []) + sum(
                    len(g.get("results") or []) for g in d.get("needs") or []
                    if isinstance(g, dict))
            out["meta"] = f"{n} skill{'s' if n != 1 else ''}"
            out["result"] = {"skills": n}
        elif tool == "check_fit":
            d = _json_after(text)
            if isinstance(d, dict) and "fits" in d:
                out["meta"] = "fits" if d.get("fits") else "does not fit"
        elif tool == "web_search":
            d = _json_after(text.split("\n", 1)[1] if "\n" in text else text)
            hits = (d or {}).get("results") or []
            out["meta"] = f"{len(hits)} result{'s' if len(hits) != 1 else ''}"
            out["results"] = [{"title": safe(h.get("title") or "", 120),
                               "site": safe(h.get("site") or "", 80)}
                              for h in hits[:WEB_RESULTS] if isinstance(h, dict)]
            out["result"] = {"results": len(hits)}
        elif tool == "read_page":
            d = _json_after(text.split("\n", 1)[1] if "\n" in text else text)
            if isinstance(d, dict):
                out["meta"] = safe(d.get("title") or "1 page", 120)
        elif tool == "find_library":
            d = _json_after(text)
            items = (d or {}).get("items") if isinstance(d, dict) else None
            if isinstance(items, list):
                out["meta"] = f"{len(items)} item{'s' if len(items) != 1 else ''}"
        elif tool == "ask_questions":
            out["meta"] = "the plan waits for your answers"
    except (ValueError, TypeError, AttributeError, KeyError):
        pass
    return out


# ----------------------------------------------------------------- a command's live output

# Returns: The end of file ``path`` (at most ``limit`` bytes; never through a link, only a plain
#   file) as text, and its size; ("", 0) when it cannot be read.
def _end_of(path: Path, limit: int = TAIL_CHARS * 2) -> tuple[str, int]:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return "", 0
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return "", 0
        size = st.st_size
        os.lseek(fd, max(0, size - limit), os.SEEK_SET)
        data = os.read(fd, limit)
    except OSError:
        return "", 0
    finally:
        os.close(fd)
    text = data.decode("utf-8", "replace")
    if size > limit and "\n" in text:
        text = text.split("\n", 1)[1]           # the first line read may be cut
    return text, size


# Returns: The output tail ({"lines", "total"?, "running"?}) of a command still running, from
#   its worker's folder ``scratch`` (its stdout.txt and stderr.txt): the last TAIL_LINES lines,
#   errors marked with "!", secrets removed.
def _tail_of(scratch) -> dict:
    lines: list[str] = []
    more = False
    for name, mark in (("stdout.txt", ""), ("stderr.txt", "!")):
        text, size = _end_of(Path(str(scratch)) / name)
        if size > len(text.encode("utf-8")):
            more = True
        lines += [mark + safe(x, 400, fold=False) for x in text.splitlines()]
    cut = len(lines) > TAIL_LINES
    return {"lines": lines[-TAIL_LINES:], "more": more or cut, "running": True}


# Returns: A finished command's output tail from its answer ``stdout`` and ``stderr`` (each the
#   start of its output) and, when the whole of it was kept, that file's end (``saved_text``).
def tail(stdout: str, stderr: str, saved_text: str = "", total_lines: int | None = None) -> dict:
    body = saved_text or stdout
    lines = [safe(x, 400, fold=False) for x in str(body or "").splitlines()]
    errs = ["!" + safe(x, 400, fold=False) for x in str(stderr or "").splitlines()]
    if saved_text and "--- what it printed as errors ---" in saved_text:
        errs = []                                 # the kept file holds them, after a line
    both = lines + errs
    out = {"lines": both[-TAIL_LINES:]}
    total = total_lines if total_lines is not None else len(both)
    out["total"] = total
    if total > len(out["lines"]):
        out["more"] = True
    # A tail no longer than TAIL_CHARS in all.
    while out["lines"] and sum(len(x) + 1 for x in out["lines"]) > TAIL_CHARS:
        out["lines"].pop(0)
        out["more"] = True
    return out


# ----------------------------------------------------------------- an edit's diff

# Returns: The diff of a workspace file ``path`` from ``old`` (None: it was new) to ``new``
#   (None: deleted), in harness.host.deliverables.parse_patch's shape with at most DIFF_LINES
#   lines ("cut" says how many more), secrets removed; and the whole unified diff as text.
def diff(path: str, old: str | None, new: str | None) -> tuple[dict, str]:
    import difflib

    from harness.host import deliverables

    a = [] if old is None else str(old).splitlines()
    b = [] if new is None else str(new).splitlines()
    head = [f"diff --git a/{path} b/{path}"]
    if old is None:
        head.append("new file mode 100600")
    elif new is None:
        head.append("deleted file mode 100600")
    body = list(difflib.unified_diff(a, b, "/dev/null" if old is None else f"a/{path}",
                                     "/dev/null" if new is None else f"b/{path}", lineterm="",
                                     n=3))
    whole = safe("\n".join(head + body), DIFF_FILE_BYTES, fold=False)
    files = deliverables.parse_patch(whole)
    f = files[0] if files else {"path": path, "old_path": path, "status": "changed",
                                "binary": False, "added": 0, "removed": 0, "hunks": [], "cut": 0}
    f.pop("old_path", None)
    shown, cut = 0, int(f.get("cut") or 0)
    hunks = []
    for h in f.get("hunks") or []:
        if shown >= DIFF_LINES:
            cut += len(h["lines"])
            continue
        room = DIFF_LINES - shown
        keep = h["lines"][:room]
        cut += len(h["lines"]) - len(keep)
        shown += len(keep)
        hunks.append({"header": h["header"], "lines": keep})
    f["hunks"], f["cut"] = hunks, cut
    f["path"] = path
    return f, whole


# Keeps action ``aid``'s whole diff ``text`` beside the record (0600).
def keep_diff(cid: str, root: Path | None, aid: str, text: str) -> bool:
    if not re.match(r"^a[0-9a-f]{12}$", aid):
        return False
    folder = _folder(cid, root) / DIFFS
    try:
        from harness.runtime import file_lock
        file_lock.mkdir_private(folder, parents=True, exist_ok=True)
        p = folder / f"{aid}.diff"
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text[:DIFF_FILE_BYTES])
        return True
    except OSError:
        return False


# Notes on the call under way in this thread the diff of workspace file ``path`` from ``old`` to
#   ``new`` (see diff), keeping the whole of it beside the record for conversation ``cid``.
def note_diff(cid: str, root: Path | None, path: str, old: str | None, new: str | None) -> None:
    cur = getattr(_LOCAL, "call", None)
    if not cur:
        return
    f, whole = diff(path, old, new)
    f["whole"] = keep_diff(cid, root, cur[1]["id"], whole)
    note(diff=f)


# Returns: Action ``aid``'s whole diff of conversation ``cid`` in parse_patch's shape (one file),
#   or None when none was kept.
def diff_of(cid: str, aid: str, root: Path | None = None) -> dict | None:
    from harness.host import deliverables

    if not isinstance(aid, str) or not re.match(r"^a[0-9a-f]{12}$", aid):
        return None
    text, _size = _end_of(_folder(cid, root) / DIFFS / f"{aid}.diff", DIFF_FILE_BYTES)
    if not text:
        return None
    files = deliverables.parse_patch(text)
    if not files:
        return None
    f = files[0]
    f.pop("old_path", None)
    return f


# ----------------------------------------------------------------- the record

def _append(cid: str, root: Path | None, rec: dict) -> None:
    from harness.record import jsonl

    rec = {k: v for k, v in rec.items() if k not in ("root", "noted", "live")}
    with contextlib.suppress(Exception):
        jsonl.append(record_path(cid, root), rec)


# Returns: The record's lines (its last READ_BYTES), oldest first.
def _lines(cid: str, root: Path | None) -> list[dict]:
    p = record_path(cid, root)
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return []
    try:
        size = os.fstat(fd).st_size
        os.lseek(fd, max(0, size - READ_BYTES), os.SEEK_SET)
        data = os.read(fd, READ_BYTES)
    except OSError:
        return []
    finally:
        os.close(fd)
    text = data.decode("utf-8", "replace")
    if size > READ_BYTES and "\n" in text:
        text = text.split("\n", 1)[1]
    out = []
    for line in text.splitlines():
        with contextlib.suppress(ValueError):
            d = json.loads(line)
            if isinstance(d, dict):
                out.append(d)
    return out


# Returns: Conversation ``cid``'s activity for its view: {"turns": [{"id", "who", "name", "t0",
#   "t1", "state" ("working" while it runs), "actions": [...]}] (the last VIEW_TURNS that did
#   something, and the running one), "working" (a turn runs now), "now" (this computer's time,
#   so the page's timers agree with it)}.
def view(cid: str, root: Path | None = None, *, turns: int = VIEW_TURNS) -> dict:
    live = running_all(cid)
    now = {t["id"] for t in live}
    by: dict[str, dict] = {}
    order: list[str] = []
    for d in _lines(cid, root):
        e, tid = d.get("e"), str(d.get("turn") or "")
        if not tid or tid in now:
            continue
        if e == "turn":
            by[tid] = {"id": tid, "who": d.get("who") or "", "name": d.get("name") or "",
                       "t0": d.get("t0"), "t1": None, "state": "working", "actions": []}
            order.append(tid)
        elif e == "act" and tid in by:
            a = {k: v for k, v in d.items() if k != "e"}
            acts = by[tid]["actions"]
            acts[:] = [x for x in acts if x.get("id") != a.get("id")] + [a]
        elif e == "end" and tid in by:
            by[tid].update(t1=d.get("t1"), state=d.get("state") or "done")
    out = []
    for tid in order:
        t = by[tid]
        if t["state"] == "working":
            t["state"] = "stopped"            # it never ended here: Haskap was stopped
        if t["actions"]:
            t["actions"].sort(key=lambda a: a.get("t0") or 0)
            for a in t["actions"]:
                _settled(a)
            out.append(t)
    out = out[-turns:] + live
    return {"turns": out, "working": bool(live), "now": _now()}


# Returns: Conversation ``cid``'s running turn as view gives it ({"id", "who", "name", "t0",
#   "t1": None, "state": "working", "actions"}: a running command with its output's tail so far),
#   or None. Read from this process only, so it is cheap to read often (a voice call's poll).
#   brief: each action without its diff, output, results and arguments (what a call tile needs).
def running(cid: str, *, brief: bool = False) -> dict | None:
    with _MU:
        t = _turn_of(cid)
    return _shown(t, brief) if t is not None else None


# Returns: Every running turn of conversation ``cid`` as running gives one, oldest first.
def running_all(cid: str, *, brief: bool = False) -> list[dict]:
    with _MU:
        live = list(_TURNS.get(cid) or [])
    return [_shown(t, brief) for t in live]


# Returns: Running turn ``t`` as running gives it.
def _shown(t: dict, brief: bool) -> dict:
    heavy = ("diff", "out", "results", "args", "live", "noted", "helpers")
    with _MU:
        head = {k: t[k] for k in ("id", "who", "name", "t0")}
        if t.get("preparing"):
            head["preparing"] = dict(t["preparing"])
        acts = [{k: v for k, v in a.items() if k not in heavy} for a in t["actions"]] if brief \
            else deepcopy(t["actions"])
    for a in acts:
        a.pop("noted", None)
        scratch = a.pop("live", None)
        if a.get("state") == "running" and scratch:
            a["out"] = _tail_of(scratch)
        _settled(a)
    return {**head, "t1": None, "state": "working", "actions": acts}


# Deletes conversation ``cid``'s record of what was done (a permanent deletion, with the
#   conversation).
def remove(cid: str, root: Path | None = None) -> None:
    import shutil

    with contextlib.suppress(Exception):
        record_path(cid, root).unlink()
    with contextlib.suppress(Exception):
        shutil.rmtree(_folder(cid, root) / DIFFS, ignore_errors=True)


__all__ = ("KINDS", "Recorder", "answered", "begin_turn", "diff", "diff_of", "end_turn",
           "held", "keep_diff", "note", "record_path", "refuse", "remove", "running", "running_all",
           "running_turn", "safe", "show", "step_done", "step_of", "summarize_args", "tail", "turn",
           "view", "wait_for_yes")
