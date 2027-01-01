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
#                        starts; {"e": "act", ...the action, "rules" (those for secrets it was
#                        cleaned by)} when a call ends; {"e": "end", "turn", "t1", "state"} when
#                        the turn ends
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
import functools
import os
import re
import secrets
import threading
import time
from pathlib import Path

from harness.platform import native
from harness.runtime import file_lock
from harness.runtime.data_copy import deepcopy

# The record read for the view (harness/platform/shared/native/src/haskap_agents/activity.rs).
_native = native.part("activity")
# What a call is said with (actions.rs there).
_SAID = native.part("actions")


# Returns: What takes the secrets out of what was done. ``codes``: also what may be a code to sign in with, as a mail a tool read
#   holds it; not for a title or a line of Haskap's own, where such digits are part of the work ("Login page at 1440 wide").
@functools.cache
def cleaner(codes: bool = True):
    from harness.record import redaction

    return redaction.Redactor(codes=codes)


# Returns: What says it, with every secret taken out.
@functools.cache
def _actions():
    return _SAID.Actions(cleaner())



RECORD = "activity.jsonl"
DIFFS = "activity-diffs"
# One value of an argument summary: at most this many characters (a command, the query); what else is cut, and where, and
#   what each tool is and may show: harness/platform/shared/native/src/haskap_agents/actions.rs.
ARG_CHARS = 300
# A failure's or refusal's reason, and a result's few words.
WHY_CHARS = 300
# The diff an action carries: at most this many lines (the whole diff is kept beside it).
DIFF_LINES = 80
DIFF_FILE_BYTES = 2_000_000
# A command's output tail: at most this many lines.
TAIL_LINES = 40
# The view: at most this many turns, read from at most this much of the record's end.
VIEW_TURNS = 40
READ_BYTES = 3_000_000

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
    return _actions().safe(text, limit, fold=fold)


# Returns: The safe summary of a call's ``args`` to ``tool`` (see the module header).
def summarize_args(tool: str, args) -> dict:
    return _actions().arguments(tool, args)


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
            t["preparing"] = {"tool": name, "kind": _SAID.kind(name)[0],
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
        kind, group = _SAID.kind(tool)
        with _MU:
            t.pop("preparing", None)          # the call it was writing runs now
        safe_args = summarize_args(tool, args)
        a = {"id": "a" + secrets.token_hex(6), "turn": t["id"], "who": self.who,
             "name": self.name, "tool": tool, "kind": kind, "group": group,
             "target": _SAID.target(tool, safe_args), "code": kind == "run", "args": safe_args,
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
            result = _actions().result(a["tool"], str(text or ""), bool(error))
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
                a["why"] = _actions().first_line(text, WHY_CHARS)
            a["t1"] = _now()
            if live and "out" not in a:
                a["out"] = _actions().running_tail(str(live))
            rec = deepcopy(a)
        _append(self.cid, self.root, {"e": "act", **rec})
        if own is not None:
            end_turn(self.cid, self.root, own, "done")


# The most of a path that is shown: as long as a system takes one.
PATH_CHARS = 4096


# Returns: ``fields`` of a call with no secret in a path they name, or in its few words (a file can be called after a key; what
#   opens a change is the call's id, never its path).
def _paths_cleaned(fields: dict) -> dict:
    def clean(row, name: str):
        if not isinstance(row, dict) or not isinstance(row.get(name), str):
            return row
        return {**row, name: safe(row[name], PATH_CHARS, fold=False)}

    out = clean(fields, "meta")
    for name, of in (("diff", "path"), ("out", "saved")):
        if name in out:
            out = {**out, name: clean(out[name], of)}
    if isinstance(out.get("files"), list):
        out = {**out, "files": [clean(f, "path") for f in out["files"]]}
    return out


# Adds ``fields`` to the call under way in this thread (what its tool knows best: the diff, the
#   output, what it changed, a refusal): kept when the call ends. Nothing when no call runs.
def note(**fields) -> None:
    cur = getattr(_LOCAL, "call", None)
    if not cur:
        return
    fields = _paths_cleaned(fields)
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
    return {"tool": tool, "kind": _SAID.kind(tool)[0], "target": _SAID.target(tool, a),
            "state": "running", "t0": _now()}


# Returns: What changes on helper step ``s`` when its call answered ``text`` (``error``: refused or
#   failed).
def step_done(s: dict, text: str, error: bool) -> dict:
    got = _actions().result(s["tool"], str(text or ""), bool(error))
    return {"state": "failed" if error else "done", "t1": _now(),
            **({"why": _actions().first_line(text, WHY_CHARS)} if error else {}),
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
        last = _native.last(record_path(cid, root), READ_BYTES, str(aid))
        if last is None:
            return
        rec = {**last, **fields}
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


# ----------------------------------------------------------------- a command's live output

# Returns: A finished command's output tail from its answer ``stdout`` and ``stderr`` (each the
#   start of its output) and, when the whole of it was kept, that file's end (``saved_text``).
def tail(stdout: str, stderr: str, saved_text: str = "", total_lines: int | None = None) -> dict:
    return _actions().tail(stdout, stderr, saved_text, total_lines)


# ----------------------------------------------------------------- an edit's diff

# Returns: The diff of a workspace file ``path`` from ``old`` (None: it was new) to ``new``
#   (None: deleted), in harness.host.deliverables.parse_patch's shape with at most DIFF_LINES
#   lines ("cut" says how many more), secrets removed; and the whole unified diff as text.
def diff(path: str, old: str | None, new: str | None) -> tuple[dict, str]:
    from harness.host import deliverables

    return _actions().diff(path, (old, new), DIFF_LINES, DIFF_FILE_BYTES,
                           (deliverables.MAX_FILES, deliverables.MAX_FILE_LINES))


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
    text = _SAID.end_of(_folder(cid, root) / DIFFS / f"{aid}.diff", DIFF_FILE_BYTES)
    if not text:
        return None
    files = deliverables.parse_patch(text)
    if not files:
        return None
    f = files[0]
    f.pop("old_path", None)
    return cleaner().free_text(f)


# ----------------------------------------------------------------- the record

def _append(cid: str, root: Path | None, rec: dict) -> None:
    from harness.record import jsonl

    rec = {k: v for k, v in rec.items() if k not in ("root", "noted", "live")}
    with contextlib.suppress(Exception):
        # (A call says which rules for secrets it was gone over by: it is not again until they change.)
        if rec["e"] == "act":
            rec = {**cleaner().free_text(rec), "rules": cleaner().rules}
        jsonl.append(record_path(cid, root), rec)


# Returns: Conversation ``cid``'s activity for its view: {"turns": [{"id", "who", "name", "t0",
#   "t1", "state" ("working" while it runs), "actions": [...]}] (the last VIEW_TURNS that did
#   something, and the running one), "working" (a turn runs now), "now" (this computer's time,
#   so the page's timers agree with it)}.
def view(cid: str, root: Path | None = None, *, turns: int = VIEW_TURNS) -> dict:
    live, waiting = running_now(cid)
    # (One that never ended here is stopped: Haskap was. A wait for a yes nobody can give any more is not answered.)
    # (What was recorded before a rule for secrets was there is shown by the rules of now. The record stays as it is.)
    out = _native.turns(record_path(cid, root), READ_BYTES, turns, {t["id"] for t in live}, set(waiting), cleaner())
    return {"turns": out + live, "working": bool(live), "now": _now()}


# Returns: What view shows that the record does not have: conversation ``cid``'s running turns, and the
#   calls that wait for the person's yes.
def running_now(cid: str) -> tuple[list[dict], list[str]]:
    live = running_all(cid)
    with _MU:
        return live, sorted(_WAITING)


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
            a["out"] = _actions().running_tail(str(scratch))
        _settled(a)
    return {**head, "t1": None, "state": "working", "actions": acts}


# Deletes conversation ``cid``'s record of what was done (a permanent deletion, with the
#   conversation).
def remove(cid: str, root: Path | None = None) -> None:

    with contextlib.suppress(Exception):
        record_path(cid, root).unlink()
    with contextlib.suppress(Exception):
        file_lock.rmtree(_folder(cid, root) / DIFFS, ignore_errors=True)


__all__ = ("Recorder", "answered", "begin_turn", "diff", "diff_of", "end_turn",
           "held", "keep_diff", "note", "record_path", "refuse", "remove", "running", "running_all",
           "running_turn", "safe", "show", "step_done", "step_of", "summarize_args", "tail", "turn",
           "view", "wait_for_yes")
