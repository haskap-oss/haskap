# adapters/roo_cli_adapter/own_runs.py
# Purpose: What Roo Code CLI's own runs in Haskap have beyond one task that is forgotten (its
#   ``change`` and ``terminal`` entry points on Linux; ``applies``):
#   * the task's "roo:" lines, its own command line's options (VALUED, ALONE; each not given says
#     why: REFUSED), read by adapters/_shared/own_sessions.py;
#   * its tasks ("sessions" on its command line) kept between runs: its tasks folder is a link to
#     Haskap's home for the entry (tasks/<id>, each its conversation, messages and
#     history_item.json), so `roo: --continue` and `roo: --session-id <id>` go on with an
#     earlier run's. It finds only the tasks of the folder it works in, and an earlier run's copy
#     of the project is gone: Haskap writes this run's folder into the task first (``moved``).
#     Its command line takes no words with one of these, so a run's words come by its documented
#     control stream (--stdin-prompt-stream; ``command``, shim/roo_turns.py). A new task's too:
#     started from a prompt file, it can end before the task's last answer is saved;
#   * its questions, which its print mode has nobody to ask, put to the person (shim/roo_turns.py);
#   * its own terminal on the run's page (adapters/_shared/terminal.py). It does not pass on the
#     shell its command line names, so Haskap's code in its process gives every command Haskap's
#     checked shell (shim/haskap_roo_preload.mjs).
#   A run an orchestrator hosts, a skill pack's (no task is kept), and Windows and Mac runs are as
#   runner.py's header says.
# Used by: adapters/roo_cli_adapter/runner.py; tests/entries/test_roo_own_runs.py.

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from adapters._shared import own_sessions
from harness.runtime import anchored

TERMINAL = "terminal"
TURNS = Path(__file__).resolve().parent / "shim" / "roo_turns.py"
VALUED = ("--consecutive-mistake-limit", "--mode", "--reasoning-effort", "--session-id")
ALONE = ("--continue", "--oneshot", "--require-approval")
ALIASES = {"-c": "--continue", "-a": "--require-approval", "-r": "--reasoning-effort"}
_MODEL = "the run's model is chosen in Haskap, and its grant holds no other"
_READ = "Haskap reads its output"
_HOME = "Haskap keeps its tasks in the home it has for it"
REFUSED = {
    **dict.fromkeys(("--provider", "--model", "-m", "--api-key", "-k"), _MODEL),
    **dict.fromkeys(("--print", "-p", "--output-format", "--debug", "-d", "--exit-on-error",
                     "--stdin-prompt-stream", "--signal-only-exit"), _READ),
    **dict.fromkeys(("--ephemeral", "--create-with-session-id"), _HOME),
    "--prompt-file": "the task is its prompt",
    **dict.fromkeys(("--workspace", "-w"), "it works on the run's working copy"),
    **dict.fromkeys(("--extension", "-e"), "its extension is its release's own, as pinned"),
    "--terminal-shell": "every command runs in Haskap's own shell, which checks it first",
}
TERMINAL_ONLY = ("--oneshot", "--require-approval")

TASKS = "tasks"
_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
ITEM = "history_item.json"
INDEX = "_index.json"
# What Roo Code has beside that list while it writes it: its lock, and the list as it is to be and was.
_WRITING = re.compile(re.escape(INDEX) + r"\.lock|\." + re.escape(INDEX) + r"\.(?:new|bak)_\w+\.tmp")
# What a run is told of its task (its scratch): its id.
RECORD = "roo-session.json"


# Returns: Whether this run is one of Roo Code's own (the header).
def applies(ctx) -> bool:
    return (sys.platform.startswith("linux") and ctx.entry.id == "roo-cli" and not ctx.pack
            and ctx.entry_point.id in ("change", TERMINAL) and not ctx.inputs.get("hosted"))


# Returns: (what the "roo:" lines of task ``text`` give, the text without them).
# Errors: ValueError for an option that is not given, or not in this kind of run.
def read(text: str, terminal: bool) -> tuple[own_sessions.Given, str]:
    given, rest = own_sessions.read(text, "roo", VALUED, ALONE, (), ALIASES, REFUSED)
    for flag, _value in given.options:
        if flag in TERMINAL_ONLY and not terminal:
            raise ValueError(f"the task's roo: line gives {flag}, which works only in its terminal")
    goes_on = [f for f in ("--continue", "--session-id") if given.value(f) is not None]
    if len(goes_on) > 1:
        raise ValueError("a session is continued or named, not both")
    if goes_on and terminal and rest.strip():
        raise ValueError(f"its terminal takes no words with {goes_on[0]}: type them there")
    if goes_on and not terminal and not rest.strip():
        raise ValueError("Roo Code CLI needs words to go on with")
    return given, rest


# Returns: The folder the project's tasks are kept in, the only one its runs are given.
def tasks(at: own_sessions.Place) -> Path:
    keep = _ID.pattern + "|" + re.escape(INDEX)
    # (What another run is writing there now stays; what one left that was cut off does not.)
    if own_sessions.others(at):
        keep += "|" + _WRITING.pattern
    return own_sessions.kept(own_sessions.own(at, _bring), TASKS, re.compile(keep))


# Copies to ``folder`` the project's tasks of when every project's were kept together: those that name a
# working copy of it. (Roo Code writes the list of them again.)
def _bring(at: own_sessions.Place, folder: Path) -> None:
    for item in (at.home / TASKS).glob(f"*/{ITEM}"):
        try:
            doc = json.loads(own_sessions.text(item.parent, ITEM))
        except ValueError:
            continue
        if isinstance(doc, dict) and own_sessions.worked_in(at, str(doc.get("workspace") or "")):
            own_sessions.brought(at.home, f"{TASKS}/{item.parent.name}", folder)


# Returns: (its options for the task the options ``given`` go on with, or for a new one with an id
#   of Haskap's choosing; the task's id; whether it goes on with one), those taken out of them.
# Errors: ValueError when there is none.
def resumed(at: own_sessions.Place, given: own_sessions.Given) -> tuple[list[str], str, bool]:
    import uuid

    named, last = given.pop("--session-id"), given.pop("--continue") is not None
    if named is None and not last:
        sid = str(uuid.uuid4())
        return ["--create-with-session-id", sid], sid, False
    sid = named if named and named.lower() != "last" else own_sessions.last(at, _ID)
    if not sid:
        raise own_sessions.NoSession("there is no earlier session of Roo Code CLI to go on with")
    folder = tasks(at) / sid
    if not _ID.fullmatch(sid) or not own_sessions.fetched(at, folder.parents[1], f"{TASKS}/{sid}") \
            or not own_sessions.text(folder, ITEM):
        raise ValueError(f"Roo Code CLI has no session {sid} kept")
    moved(folder, at.workspace)
    return ["--session-id", sid], sid, True


# Names ``workspace``, this run's working copy, as the folder of the task kept in ``folder``, in
# its own file and in the list of every task beside it.
def moved(folder: Path, workspace: Path) -> None:
    index = folder.parent / INDEX
    here = {"workspace": str(Path(workspace).resolve())}
    own_sessions.put(folder, ITEM, json.dumps(
        {**json.loads(own_sessions.text(folder, ITEM)), **here}))
    try:
        doc = json.loads(own_sessions.text(index.parent, INDEX))
        doc["entries"] = [{**e, **here} if e.get("id") == folder.name else e
                          for e in doc["entries"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        index.unlink(missing_ok=True)       # (Roo Code writes it again from the tasks.)
        return
    own_sessions.put(index.parent, INDEX, json.dumps(doc))


# Returns: The command of its control stream that starts task ``sid`` with ``text``, or that gives
#   it ``text`` when it ``goes_on`` with it.
def command(text: str, sid: str, goes_on: bool) -> dict:
    start = {} if goes_on else {"taskId": sid}
    return {"command": "message" if goes_on else "start", "requestId": "haskap", "prompt": text,
            **start}


# Returns: The id of the task its terminal left (changed last since ``since``, a time in
#   seconds), or "".
def newest_task(at: own_sessions.Place, since: float) -> str:
    item = own_sessions.newest(tasks(at).glob(f"*/{ITEM}"))
    return item.parent.name if item is not None and item.stat().st_mtime >= since else ""


# Notes task ``sid`` as the last one of the project in ``workspace``, when it is kept.
def ended(at: own_sessions.Place, sid: str) -> bool:
    if not _ID.fullmatch(sid or "") or not (tasks(at) / sid / ITEM).is_file():
        return False
    for name in anchored.names_in(tasks(at), sid):
        own_sessions.unbroken(at, tasks(at) / sid, name)
    own_sessions.note_last(at, sid, _ID)
    return True
