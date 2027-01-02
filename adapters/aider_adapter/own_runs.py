# adapters/aider_adapter/own_runs.py
# Purpose: What Aider's own runs in Haskap keep and are given beyond one message (its ``change``,
#   ``gui`` and ``terminal`` entry points; ``applies``):
#   * its chat kept between runs in Haskap's home for the entry (SESSIONS: each run's chat history,
#     named by an id of Haskap's, as Aider itself keeps one Markdown file a project), so
#     `aider: --restore-chat-history` goes on with the project's last chat, as Aider's own option
#     does, and `aider: --session <id>` with the one named;
#   * what the person typed in its terminal, one list for each project (its input history);
#   * other models for its helpers (`aider: --weak-model <model>`, `--editor-model <model>`), each
#     one the run's own connection serves (models).
#   Its other options are read by runner.task_options.
# Used by: adapters/aider_adapter/runner.py; tests/entries/test_aider_own_runs.py.

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

from adapters._shared import own_sessions
from harness.runtime import anchored

# The name of the entry's terminal entry point.
TERMINAL = "terminal"
# The kept folders: each chat, and each project's input history.
SESSIONS, INPUTS = "sessions", "inputs"
# In its scratch: which chat a run is.
RECORD = "aider-session.json"
ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_FILE = re.compile(ID.pattern + r"\.md")
# The options Haskap reads itself: which chat to go on with, and its helpers' models.
RESTORE, SESSION, CONTINUE = "--restore-chat-history", "--session", "--continue"
MODELS = ("--weak-model", "--editor-model")


# Returns: Whether this run keeps its chat (not a skill pack's, nor an orchestrator's).
def applies(ctx) -> bool:
    return ctx.entry.id == "aider" and not getattr(ctx, "pack", None) \
        and not ctx.inputs.get("hosted")


# Takes Haskap's own options out of ``options`` (runner.task_options' list).
# Returns: ({option: its value, "" for none}, the options left).
# Errors: ValueError for one with no value, or two ways of naming a chat.
def taken(options: list[str]) -> tuple[dict[str, str], list[str]]:
    found, left, i = {}, [], 0
    while i < len(options):
        flag, eq, value = options[i].partition("=")
        i += 1
        if flag in (RESTORE, CONTINUE):
            found[RESTORE] = ""
        elif flag == SESSION or flag in MODELS:
            if not eq:
                value = options[i] if i < len(options) else ""
                i += 1
            if not value:
                raise ValueError(f"the task's aider: line gives {flag} with no value")
            found[flag] = value
        else:
            left.append(options[i - 1])
    if RESTORE in found and SESSION in found:
        raise ValueError("a chat is restored or named, not both")
    return found, left


# Returns: The folder the project's chats are kept in.
def sessions(at: own_sessions.Place) -> Path:
    return own_sessions.kept(own_sessions.own(at, _bring), SESSIONS, _FILE)


# Copies to ``folder`` what was the project's when every project's was kept together: its last chat (a
# chat says nothing of its project; the others are found by their ids) and what was typed in it.
def _bring(at: own_sessions.Place, folder: Path) -> None:
    if sid := own_sessions.last(at, ID):
        own_sessions.brought(at.home, f"{SESSIONS}/{sid}.md", folder)
    typed = "".join(own_sessions.text(at.home / INPUTS, n) for n in (*at.before, at.name))
    own_sessions.put(folder, f"{INPUTS}/{at.name}", typed)


# Returns: The file of what the person typed in the terminal for the project, alone in its folder.
def inputs(at: own_sessions.Place) -> Path:
    return own_sessions.kept(own_sessions.own(at, _bring), INPUTS, re.compile(re.escape(at.name))) \
        / at.name


# Returns: The folder Aider's own caches are in (the index its /help builds), which the project has alone, made. One of
#   every project's together, as it was before, is given to no run.
def caches(at: own_sessions.Place) -> Path:
    return anchored.folder(own_sessions.own(at, _bring), "caches", mode=0o700, always=True)


# Writes the chat a run goes on with (``found``: taken's) in ``history``, its chat history file, and
#   notes in ``record`` which chat the run is, and that chat as it was then.
# Returns: Aider's own options for it.
# Errors: ValueError when there is none.
def resumed(at: own_sessions.Place, found: dict[str, str], history: Path, record: Path
            ) -> list[str]:
    sid = found.get(SESSION, "").lower()
    if RESTORE in found or sid == "last":
        sid = own_sessions.last(at, ID)
        if not sid:
            raise own_sessions.NoSession("there is no earlier chat of Aider to go on with")
    if not sid:
        record.write_text(json.dumps({"session": str(uuid.uuid4()), "was": ""}), encoding="utf-8")
        return []
    file = sessions(at) / f"{sid}.md"
    if not ID.fullmatch(sid) or not own_sessions.fetched(at, file.parents[1], f"{SESSIONS}/{sid}.md") \
            or not file.is_file():
        raise ValueError(f"Aider has no chat {sid} in Haskap")
    history.parent.mkdir(parents=True, exist_ok=True)
    anchored.put_file(file.parent, file.name, history.parent, history.name)
    was = anchored.digest(history.parent, history.name)
    record.write_text(json.dumps({"session": sid, "was": was}), encoding="utf-8")
    return [RESTORE]


# Keeps the chat a run left in ``history``, noted as its project's last. When another run went on with the
#   same chat meanwhile and has kept it, this run's is kept beside it, under an id of its own.
# Returns: (its id, "" when the run said nothing; whether it is kept beside another's).
def ended(at: own_sessions.Place, history: Path, record: Path) -> tuple[str, bool]:
    try:
        doc = json.loads(own_sessions.text(record.parent, record.name, 4096))
        sid, was = doc["session"], doc["was"]
    except (ValueError, KeyError, TypeError):
        return "", False
    if not ID.fullmatch(sid) or not history.is_file() or history.is_symlink():
        return "", False
    folder, beside = sessions(at), False
    with own_sessions.alone(at):
        now = anchored.digest(folder, f"{sid}.md") if (folder / f"{sid}.md").is_file() else was
        # (One that added nothing to it leaves it as the other kept it.)
        if now == was or anchored.digest(history.parent, history.name) != was:
            if beside := now != was:
                sid = str(uuid.uuid4())
            anchored.put_file(history.parent, history.name, folder, f"{sid}.md")
    own_sessions.note_last(at, sid, ID)
    return sid, beside


# Returns: (Aider's options naming the helpers' models ``found`` names (taken's); the models for the
#   run's grant), ``model`` the run's.
def models(model: str, found: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    options: list[str] = []
    roles: dict[str, str] = {}
    for flag in MODELS:
        if flag in found:
            own = own_sessions.other_models(model, [found[flag]])
            roles.update(own)
            options += [flag, "openai/" + next(iter(own), model.split("/", 1)[-1])]
    return options, roles
