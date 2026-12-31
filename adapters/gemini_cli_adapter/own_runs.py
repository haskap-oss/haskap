# adapters/gemini_cli_adapter/own_runs.py
# Purpose: What Gemini CLI's own runs in Haskap have beyond one headless task (its ``change`` and
#   ``terminal`` entry points on Linux; ``applies``):
#   * the task's "gemini:" lines, its own options (VALUED, ALONE, EITHER; each it is not given says
#     why: REFUSED), read by adapters/_shared/own_sessions.py;
#   * its sessions, checkpoints and memory kept between runs in Haskap's home for the entry (KEPT):
#     one folder for every working copy of a project (own_sessions.project_key), linked where it
#     looks for this run's (its projects.json names it), so `gemini: --resume latest` and
#     `gemini: --resume <id>` go on with an earlier run's session, which first names this run's
#     folder as its own (linked); and what it remembers of the person (its user GEMINI.md: MEMORY),
#     apart from the project's notes Haskap writes there too;
#   * its own terminal on the run's page (adapters/_shared/terminal.py), which asks the person as
#     Gemini CLI itself does;
#   * extensions of the project (`gemini: --extensions <folder>`).
#   Every line it starts goes through a `bash` that checks it (adapters/_shared/gemini_family.py): an extension's hook, a
#   command's own, one a person types after "!".
# Used by: adapters/gemini_cli_adapter/runner.py; tests/entries/test_gemini_own_runs.py.

from __future__ import annotations

import json
import re
import sys
import uuid
from pathlib import Path

from adapters._shared import own_sessions
from harness.runtime import anchored

# The name of the entry's terminal entry point.
TERMINAL = "terminal"
# In its scratch: which session a run is (started).
RECORD = "gemini-session.json"

# Its options a task may give (gemini --help, the pinned version): with a value, with none, with
# or without.
VALUED = ("--allowed-tools", "--approval-mode", "--extensions", "--policy", "--session-file")
ALONE = ("--continue", "--screen-reader")
EITHER = ("--resume", "--worktree")
ALIASES = {"-c": "--continue", "-r": "--resume", "-e": "--extensions", "-w": "--worktree"}
_MODEL = "the run's model is chosen in Haskap, and its grant holds no other"
_OUTPUT = "Haskap reads its output"
REFUSED = {
    **dict.fromkeys(("--model", "-m", "--list-models"), _MODEL),
    **dict.fromkeys(("--prompt", "-p", "--prompt-interactive", "-i", "--output-format", "-o",
                     "--debug", "-d", "--acp", "--experimental-acp", "--list-extensions", "-l",
                     "--raw-output", "--accept-raw-output-risk"), _OUTPUT),
    **dict.fromkeys(("--sandbox", "-s"), "the run is in Haskap's sandbox already"),
    "--include-directories": "the project and the files you gave are its folders already",
    "--allowed-mcp-server-names": "name them in the project's settings (mcp.allowed)",
    "--admin-policy": "give the file with --policy",
    "--skip-trust": "Haskap trusts the project you started it on already",
    "--session-id": "each run's session has a name of its own already",
    **dict.fromkeys(("--list-sessions", "--delete-session"),
                    "its terminal lists its sessions (/resume), and removes them there"),
    "--yolo": "give --approval-mode yolo", "-y": "give --approval-mode yolo",
}
TERMINAL_ONLY = ("--screen-reader",)
MODES = ("default", "auto_edit", "yolo", "plan")
# Those the runner gives itself.
OURS = ("--approval-mode", "--extensions")

# What of its user folder is kept, by a project's name: what it writes for the project (its
# sessions, its memory of it) and its checkpoints.
KEPT = ("tmp", "history")
# What it remembers of the person, in that home, and the line after which its file for a run holds
# the project's notes.
MEMORY = "memory.md"
NOTES = "\n<!-- Haskap's notes about this project -->\n"
# A session's id, and its file's name.
ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_FILES = ("session-*.jsonl", "session-*.json")


# Returns: Whether this run is one of Gemini CLI's own (the header).
def applies(ctx) -> bool:
    return (sys.platform.startswith("linux") and ctx.entry.id == "gemini-cli" and not ctx.pack
            and ctx.entry_point.id in ("change", TERMINAL) and not ctx.inputs.get("hosted"))


# Returns: (what the "gemini:" lines of task ``text`` give, the text without them).
# Errors: ValueError for an option that is not given, or not in this kind of run.
def read(text: str, terminal: bool) -> tuple[own_sessions.Given, str]:
    given, rest = own_sessions.read(text, "gemini", VALUED, ALONE, EITHER, ALIASES, REFUSED)
    for flag, value in given.options:
        if flag in TERMINAL_ONLY and not terminal:
            raise ValueError(f"the task's gemini: line gives {flag}, which works only in its "
                             "terminal")
        if flag == "--approval-mode" and value not in MODES:
            raise ValueError(f"the task's gemini: line gives --approval-mode {value}, not one of "
                             f"{', '.join(MODES)}")
    if sum(given.value(f) is not None for f in ("--continue", "--resume", "--session-file")) > 1:
        raise ValueError("a session is continued, named or read from a file, one of them")
    return given, rest


# ---- Its kept sessions

# Returns: The name of the project in ``workspace`` as Gemini CLI takes one (projectRegistry.ts).
def name_of(workspace: Path) -> str:
    return re.sub(r"[^a-z0-9-]", "-", own_sessions.project_key(workspace).lower())


# Returns: The folder of Haskap's home for the entry that holds ``part`` (one of KEPT) of the
#   projects.
def kept(entry_id: str, part: str) -> Path:
    return own_sessions.kept(entry_id, part, re.compile(r"[a-z0-9-]+"))


# Returns: The session files in ``folder``.
def _sessions(folder: Path) -> list[Path]:
    # (Its folder of them a link: one a run left, to files that are not its sessions.)
    if (folder / "chats").is_symlink():
        return []
    return [p for f in _FILES for p in folder.glob(f"chats/{f}")
            if p.is_file() and not p.is_symlink()]


# Returns: The id of the session in ``file`` (of a folder's chats: _sessions), "" when it names none.
def _id(file: Path) -> str:
    m = re.search(r'"sessionId"\s*:\s*"([^"]+)"',
                  own_sessions.text(file.parents[1], f"chats/{file.name}")[:20000])
    return m.group(1) if m else ""


# Links what is kept of the project in ``workspace`` into ``gemini_dir``, its user folder in this
#   run's scratch; what it keeps names this run's folder instead of the one it was kept from.
# Returns: The kept folders, for the run to write in.
def linked(entry_id: str, gemini_dir: Path, workspace: Path) -> tuple[Path, ...]:
    name, new = name_of(workspace), str(Path(workspace).resolve())
    out = []
    for part in KEPT:
        folder = kept(entry_id, part) / name
        folder.mkdir(exist_ok=True)
        old = own_sessions.text(folder, ".project_root").strip() or new
        own_sessions.put(folder, ".project_root", new)
        if part == "tmp" and old != new:
            for file in _sessions(folder):
                moved(folder, file, old, new)
        link = gemini_dir / part / name
        link.parent.mkdir(parents=True, exist_ok=True)
        own_sessions.remove(link)
        link.symlink_to(folder)
        out.append(folder)
    (gemini_dir / "projects.json").write_text(json.dumps({"projects": {new: name}}),
                                              encoding="utf-8")
    return tuple(out)


# Names folder ``new`` in session ``file``, kept in ``folder``, wherever it names ``old``.
def moved(folder: Path, file: Path, old: str, new: str) -> None:
    rel = file.relative_to(folder).as_posix()
    text = own_sessions.text(folder, rel)
    old, new = (json.dumps(p, ensure_ascii=False)[1:-1] for p in (old, new))
    own_sessions.put(folder, rel, re.sub(re.escape(old) + r"(?![\w.-])", lambda _m: new, text))


# Returns: (its options that go on with an earlier session, or that name a new one; the session's
#   id, "" when Gemini CLI chooses it), the options of ``given`` about it taken out. A session of
#   another project is copied to this one's. After ``linked``.
# Errors: ValueError when there is none.
def resumed(entry_id: str, workspace: Path, given: own_sessions.Given) -> tuple[list[str], str]:
    last, named = given.pop("--continue") is not None, given.pop("--resume")
    if given.value("--session-file") is not None:
        return [], ""
    if not last and named is None:
        sid = str(uuid.uuid4())
        return ["--session-id", sid], sid
    here = kept(entry_id, "tmp") / name_of(workspace)
    if last or (named or "").lower() in ("", "last", "latest"):
        named = own_sessions.last(entry_id, workspace, ID)
        if not named:
            raise ValueError("there is no earlier session of Gemini CLI to go on with")
    if not ID.fullmatch(named.lower()):
        raise ValueError(f"{named!r} is no session's id (its terminal lists them: /resume)")
    named = named.lower()
    places = [here, *(p for p in kept(entry_id, "tmp").iterdir() if p != here)]
    found = next((f for p in places for f in _sessions(p) if _id(f) == named), None)
    if found is None:
        raise ValueError(f"Gemini CLI has no session {named} in Haskap")
    theirs = found.parent.parent
    if theirs != here:
        copy = here / "chats" / found.name
        own_sessions.copied(found, theirs, here, f"chats/{found.name}")
        if owner := own_sessions.text(theirs, ".project_root").strip():
            moved(here, copy, owner, str(Path(workspace).resolve()))
    return ["--resume", named], named


# Writes its user GEMINI.md in ``gemini_dir``: what it remembers of the person, then ``notes``.
def remembered(entry_id: str, gemini_dir: Path, notes: str) -> None:
    from harness.entries import homes

    known = homes.home(entry_id) / MEMORY
    text = known.read_text(encoding="utf-8") if known.is_file() and not known.is_symlink() else ""
    if text or notes:
        (gemini_dir / "GEMINI.md").write_text(text + (NOTES + notes if notes else ""),
                                              encoding="utf-8")


# Notes in ``record`` which session a run is, and when it started.
def started(record: Path, sid: str) -> None:
    record.write_text(json.dumps({"session": sid}), encoding="utf-8")


# Keeps what a run left: what it remembers of the person, and its session, noted as its project's
#   last (the one ``record`` names, else the one written last since the run started); one a git
#   worktree of the project holds is taken in first (``gemini_dir``: its user folder in this run's
#   scratch).
# Returns: The session's id, "" when it left none.
def ended(entry_id: str, workspace: Path, record: Path, gemini_dir: Path) -> str:
    from harness.entries import homes

    memory = gemini_dir / "GEMINI.md"
    if memory.is_file() and not memory.is_symlink():
        text = memory.read_text(encoding="utf-8", errors="replace").partition(NOTES)[0]
        (homes.home(entry_id) / MEMORY).write_text(text, encoding="utf-8")
    try:
        sid = json.loads(record.read_text(encoding="utf-8")).get("session")
        since = record.stat().st_mtime
    except (OSError, ValueError):
        return ""
    here = kept(entry_id, "tmp") / name_of(workspace)
    anchored.folder(here, "chats")
    for folder in (gemini_dir / "tmp").iterdir() if (gemini_dir / "tmp").is_dir() else ():
        if folder.is_dir() and not folder.is_symlink():
            for file in _sessions(folder):
                own_sessions.copied(file, folder, here, f"chats/{file.name}")
    files = _sessions(here)
    if not sid:
        found = own_sessions.newest(files)
        sid = _id(found) if found is not None and found.stat().st_mtime >= since else ""
    if not ID.fullmatch(sid) or not any(_id(f) == sid for f in files):
        return ""
    own_sessions.note_last(entry_id, workspace, sid, ID)
    return sid


# ---- What its lines name of the project

# Returns: The file or folder ``name`` of the project in ``workspace``.
# Errors: ValueError for one outside it or missing.
def in_project(workspace: Path, name: str) -> Path:
    root = Path(workspace).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.exists():
        raise ValueError(f"the task's gemini: line names {name!r}, which is not in the project")
    return path


# Returns: (the options ``given`` as its own arguments, but those given another way (OURS); the
#   project's files they name, to be kept read-only).
def arguments(given: own_sessions.Given, workspace: Path) -> tuple[list[str], tuple[Path, ...]]:
    out, files = [], []
    for flag, value in given.options:
        if flag in OURS:
            continue
        if flag in ("--policy", "--session-file"):
            files.append(in_project(workspace, value))
            value = str(files[-1])
        out.append(flag if value is None else f"{flag}={value}")
    return out, tuple(files)
