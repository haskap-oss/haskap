# harness/specialists/doc_tools.py
# Purpose: Shapes what the Documentation role's tools send back to its model (no repeated reads or noise).
# Used by: harness.subscription.tool_server, harness.specialists.documentation,
#   harness.agents.confined_tools, harness.agents.confined_terminal, harness.agents.roles.

# Every tool result is sent again with each later request of a call, so a repeated
# whole read of a file the model already has, the shell's control sequences, repeated
# working directory, interpreter and exit code lines, and the echo of a multi-line
# command all cost input tokens on every later request. A Shaper removes them: it
# refuses a whole-file view of a file whose current text the call already has (a
# view_range view is still allowed), and it strips that noise from terminal results
# and caps them at TERMINAL_CHARS. File editor views are never cut by a Shaper.
#
# Plan route: while ACTIVE is set (documentation.run_for_build), the tool server
# (harness.subscription.tool_server) gets a Shaper per session from current().
# API route: no tool server stands between the tools and the model, so roles.run_role
# registers the call's workspace (api_route) and the file editor and terminal
# executors (confined_tools, confined_terminal) get a Shaper from for_executor().
# The registry is keyed by workspace, not a context variable, because the SDK
# builds the tools on a thread of its own.

from __future__ import annotations

import contextvars
import hashlib
import re
import threading
from pathlib import Path

# Set around a Documentation call: its plan sessions' tool servers shape
# what the tools send back (Shaper).
ACTIVE: contextvars.ContextVar[bool] = contextvars.ContextVar("haskap_doc_tools", default=False)
# Resolved workspace path of each Documentation call running on an API route, with a
# count of calls open in it; their tools' executors shape what they return (for_executor).
_API_ROOTS: dict[str, int] = {}
_ROOTS_LOCK = threading.Lock()

# A terminal result longer than this is its first HEAD and last TAIL characters.
TERMINAL_CHARS = 4000
HEAD, TAIL = 1500, 2400

_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[()][0-9A-Za-z]|\x1b[=>]")
_FOOTER = re.compile(r"^\[(Current working directory|Python interpreter): (.*)\]$")
_COMPLETED = re.compile(r"^\[The command completed with exit code (-?\d+)\.\]$")
_FINISHED = re.compile(r"^\[Command finished with exit code (-?\d+)\]$")
_CLIPPED = "<response clipped>"
_EDITS = ("str_replace", "insert", "create")


# Returns a new Shaper for a tool-server session in root while ACTIVE is set, else None.
def current(root) -> Shaper | None:
    return Shaper(root) if ACTIVE.get() else None


# Returns the registry key for a workspace: its resolved path as a string.
def _key(root) -> str:
    return str(Path(root).resolve())


# Registers an API-route call in root so that tool executors made for root from now
# on get a Shaper (for_executor).
# Returns: the registry key to pass to api_route_end, or None (nothing registered)
#   when ACTIVE is not set or root is None.
# Side effects: increments root's count in the process-wide _API_ROOTS, under its lock.
def api_route(root) -> str | None:
    if not ACTIVE.get() or root is None:
        return None
    key = _key(root)
    with _ROOTS_LOCK:
        _API_ROOTS[key] = _API_ROOTS.get(key, 0) + 1
    return key


# Ends an API-route call begun by api_route: decrements the key's count and drops
# the key at zero. A None key does nothing.
def api_route_end(key: str | None) -> None:
    if key is None:
        return
    with _ROOTS_LOCK:
        n = _API_ROOTS.get(key, 0) - 1
        if n > 0:
            _API_ROOTS[key] = n
        else:
            _API_ROOTS.pop(key, None)


# Returns a new Shaper for a tool executor working in root when root is registered
# by api_route (a Documentation call's workspace on an API route), else None.
def for_executor(root) -> Shaper | None:
    with _ROOTS_LOCK:
        on = root is not None and _key(root) in _API_ROOTS
    return Shaper(root) if on else None


# Returns the SHA-256 hex digest of a regular file's bytes, or None when it is not a
# file or cannot be read.
def _sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    except OSError:
        return None


# Returns the concatenated text of the "text" items of a tool result's content list.
def _text(content: list[dict]) -> str:
    return "".join(c.get("text") or "" for c in content if c.get("type") == "text")


# Returns the message sent to the model when a second whole view of path is refused,
# telling it how to view some lines instead.
def refused_view(path: str) -> str:
    return (f"{path} has not changed since you read it whole in this call (or since your own "
            "edit of it, whose result you were shown): its text is above in this conversation. "
            "To see some of its lines again, view them with view_range [start, end].")


# Shapes one session's tool results.
# State: known maps a file path to the digest of the whole text the model has seen
#   (or written); shown maps a footer name ("Current working directory", "Python
#   interpreter") to the value last shown; _before holds each file_editor call's
#   pre-call digest between refuse() and after(), keyed by call id.
# A file stays in known only while its digest on disk matches, so a change by anything
# else makes the next whole view allowed again.
class Shaper:
    # Starts with no known files; root is the base for relative file_editor paths.
    def __init__(self, root) -> None:
        self.root = Path(root) if root is not None else None
        self.known: dict[str, str] = {}
        self.shown: dict[str, str] = {}
        self._before: dict[str, str | None] = {}

    # Returns the file a file_editor call names, made absolute against root; None when
    # no path is given, it starts with "$" or "~", or it is relative and root is None.
    def _path(self, arguments: dict) -> Path | None:
        raw = str(arguments.get("path") or "")
        if not raw or raw.startswith(("$", "~")):
            return None
        p = Path(raw)
        if not p.is_absolute():
            if self.root is None:
                return None
            p = self.root / p
        return p

    # Decides, before a tool call runs, whether to refuse it.
    # Returns: refused_view's message for a file_editor "view" without view_range of a
    #   file whose current digest is in known; "" for every other call.
    # Side effects: for a file_editor call with a usable path, records the file's
    #   current digest under call_id for after().
    def refuse(self, name: str, arguments: dict, call_id: str = "") -> str:
        if name != "file_editor":
            return ""
        p = self._path(arguments)
        if p is None:
            return ""
        now = _sha(p)
        self._before[call_id] = now
        if str(arguments.get("command") or "") != "view" or arguments.get("view_range"):
            return ""
        if now is not None and self.known.get(str(p)) == now:
            return refused_view(str(arguments.get("path") or p))
        return ""

    # Shapes the result of a tool call that ran.
    # Returns: content unchanged for file_editor (after updating known through _note)
    #   and for other tools; for terminal, content with each text item passed
    #   through terminal().
    def after(self, name: str, arguments: dict, content: list[dict], is_error: bool,
              call_id: str = "") -> list[dict]:
        if name == "file_editor":
            self._note(arguments, content, is_error, self._before.pop(call_id, None))
            return content
        if name == "terminal":
            return [{**c, "text": self.terminal(c.get("text") or "",
                                                str(arguments.get("command") or ""))}
                    if c.get("type") == "text" else c for c in content]
        return content

    # Updates known after a file_editor call. The file's new digest is kept after a
    # whole view whose result was not clipped, a create, or a str_replace / insert of
    # a file whose pre-call digest was the known one. It is dropped after an error,
    # when the file is gone, or after any other command (for example undo_edit).
    # A ranged or clipped view leaves known unchanged.
    def _note(self, arguments: dict, content: list[dict], is_error: bool,
              before: str | None) -> None:
        p = self._path(arguments)
        if p is None:
            return
        key, command = str(p), str(arguments.get("command") or "")
        now = _sha(p)
        if is_error or now is None:
            self.known.pop(key, None)
            return
        if command == "view":
            if not arguments.get("view_range") and _CLIPPED not in _text(content):
                self.known[key] = now
            return
        if command == "create" or (command in _EDITS and before is not None
                                   and self.known.get(key) == before):
            # Its whole text: what it wrote, or what it read and changed.
            self.known[key] = now
            return
        self.known.pop(key, None)

    # Shapes a terminal observation on an API route (called by confined_terminal).
    # Returns: a copy of obs whose content is its text passed through terminal(), and
    #   whose metadata has working_dir / py_interpreter_path set to None when equal to
    #   the value last shown, and, when exit_code is not -1, the "[The command completed
    #   with exit code N.]" line removed from suffix. metadata.exit_code is unchanged.
    # Side effects: updates shown.
    def terminal_observation(self, obs, command: str):
        from openhands.sdk.llm import TextContent

        md = obs.metadata
        change: dict = {}
        for field, name in (("working_dir", "Current working directory"),
                            ("py_interpreter_path", "Python interpreter")):
            value = getattr(md, field, None)
            if value:
                if self.shown.get(name) == str(value):
                    change[field] = None
                self.shown[name] = str(value)
        suffix = str(md.suffix or "")
        if md.exit_code != -1:
            suffix = "\n".join(ln for ln in suffix.split("\n")
                               if not _COMPLETED.match(ln.strip()))
            if suffix != md.suffix:
                change["suffix"] = suffix
        body = self.terminal(obs.text, command)
        return obs.model_copy(update={"content": [TextContent(text=body)],
                                      **({"metadata": md.model_copy(update=change)}
                                         if change else {})})

    # Shapes a terminal result's text: removes ANSI control sequences and the CR of each
    # CRLF line end (a lone CR stays), the echo of a multi-line command, a working
    # directory or interpreter footer equal to the one last shown, and a
    # "[Command finished with exit code N]" line that repeats an
    # earlier completed line's code. Text over TERMINAL_CHARS keeps its first HEAD and
    # last TAIL characters around a note of how many were left out.
    # Returns: the shaped text. Side effects: updates shown.
    def terminal(self, text: str, command: str) -> str:
        text = _CSI.sub("", text).replace("\r\n", "\n")
        lines = text.split("\n")
        cmd = [ln.strip() for ln in command.strip().split("\n")]
        if len(cmd) > 1:
            # A multi-line command echoed back first, line by line.
            body = list(lines)
            while body and not body[0].strip():
                body.pop(0)
            if len(body) >= len(cmd) and all(b.strip() == c for b, c in zip(body, cmd,
                                                                            strict=False)):
                lines = body[len(cmd):]
        out: list[str] = []
        completed: str | None = None
        for ln in lines:
            s = ln.strip()
            m = _COMPLETED.match(s)
            if m:
                completed = m.group(1)
            m = _FINISHED.match(s)
            if m and completed == m.group(1):
                continue
            m = _FOOTER.match(s)
            if m:
                if self.shown.get(m.group(1)) == m.group(2):
                    continue
                self.shown[m.group(1)] = m.group(2)
            out.append(ln)
        text = "\n".join(out).strip("\n")
        if len(text) > TERMINAL_CHARS:
            left = len(text) - HEAD - TAIL
            text = (text[:HEAD] + f"\n[... {left} characters of this output not shown: run the "
                    "command again with its output filtered (grep, head, tail) for the part "
                    "you need ...]\n" + text[-TAIL:])
        return text
