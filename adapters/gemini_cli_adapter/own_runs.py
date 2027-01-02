# adapters/gemini_cli_adapter/own_runs.py
# Purpose: What Gemini CLI's own runs in Haskap have beyond one headless task (its ``change`` and
#   ``terminal`` entry points on Linux; ``applies``):
#   * the task's "gemini:" lines, its own options (VALUED, ALONE, EITHER; each it is not given says
#     why: REFUSED), read by adapters/_shared/own_sessions.py;
#   * its sessions, checkpoints and memory kept between runs in Haskap's home for the entry (KEPT):
#     one folder for every working copy of a project (own_sessions.Place), linked where it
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

import bisect
import contextlib
import fnmatch
import hashlib
import json
import re
import sys
import uuid
from collections import Counter
from pathlib import Path

from adapters._shared import own_sessions, passed_on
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
# In that home, where no run writes: a file for each run, with the run's folder in its first line and then that file as
# the run was given it.
GIVEN = "given"
# In what is kept of a project: the working copies its sessions may name, one a line.
COPIES = "haskap-copies.txt"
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

# Returns: The project's name ``name`` as Gemini CLI takes one (projectRegistry.ts).
def name_of(name: str) -> str:
    return re.sub(r"[^a-z0-9-]", "-", name.lower())


# Returns: The folder of Haskap's home for the entry that holds ``part`` (one of KEPT) of the
#   projects.
def kept(at: own_sessions.Place, part: str) -> Path:
    return own_sessions.kept(at.home, part, re.compile(r"[a-z0-9-]+"))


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


# Links what is kept of the project into ``gemini_dir``, its user folder in this
#   run's scratch; what it keeps names this run's folder instead of the ones it was kept from, but not a
#   session another run is working in.
# Returns: The kept folders, for the run to write in.
def linked(at: own_sessions.Place, gemini_dir: Path) -> tuple[Path, ...]:
    name, new = name_of(at.name), str(at.workspace.resolve())
    out, others = [], own_sessions.others(at)
    for part in KEPT:
        folder = own_sessions.project_folder(at, kept(at, part), name_of)
        old = own_sessions.text(folder, ".project_root").strip()
        own_sessions.put(folder, ".project_root", new)
        if part == "tmp":
            were = {p for p in (*own_sessions.text(folder, COPIES).splitlines(), old, *others) if p} - {new}
            # (One of those may name an earlier copy too: that is kept in mind until no other run goes on.)
            for file in _sessions(folder) if were else ():
                rel = file.relative_to(folder).as_posix()
                if not others or not own_sessions.used(others, _id(file), own_sessions.text(folder, rel), file, _json):
                    moved(folder, file, were, new)
            own_sessions.put(folder, COPIES, "\n".join((*(sorted(were) if others else ()), new)) + "\n")
        link = gemini_dir / part / name
        link.parent.mkdir(parents=True, exist_ok=True)
        own_sessions.remove(link)
        link.symlink_to(folder)
        out.append(folder)
    (gemini_dir / "projects.json").write_text(json.dumps({"projects": {new: name}}),
                                              encoding="utf-8")
    return tuple(out)


# Returns: Folder ``path`` as its sessions write one.
def _json(path: str) -> str:
    return json.dumps(path, ensure_ascii=False)[1:-1]


# Names folder ``new`` in session ``file``, kept in ``folder``, wherever it names one of ``olds``.
def moved(folder: Path, file: Path, olds, new: str) -> None:
    olds = "|".join(re.escape(_json(p)) for p in sorted(olds, key=len, reverse=True))
    own_sessions.rewritten(folder, file.relative_to(folder).as_posix(), lambda text: re.sub(
        rf"(?:{olds})(?![\w.-])", lambda _m: _json(new), text))


# Returns: (its options that go on with an earlier session, or that name a new one; the session's
#   id, "" when Gemini CLI chooses it), the options of ``given`` about it taken out. A session of
#   another project is copied to this one's. After ``linked``.
# Errors: ValueError when there is none.
def resumed(at: own_sessions.Place, given: own_sessions.Given) -> tuple[list[str], str]:
    last, named = given.pop("--continue") is not None, given.pop("--resume")
    if given.value("--session-file") is not None:
        return [], ""
    if not last and named is None:
        sid = str(uuid.uuid4())
        return ["--session-id", sid], sid
    here = kept(at, "tmp") / name_of(at.name)
    if last or (named or "").lower() in ("", "last", "latest"):
        named = own_sessions.last(at, ID)
        if not named:
            raise own_sessions.NoSession("there is no earlier session of Gemini CLI to go on with")
    if not ID.fullmatch(named.lower()):
        raise ValueError(f"{named!r} is no session's id (its terminal lists them: /resume)")
    named = named.lower()
    # (Of several other projects' the one that went on last.)
    found = own_sessions.newest(f for f in _sessions(here) if _id(f) == named) or own_sessions.newest(
        f for p in kept(at, "tmp").iterdir() if p != here for f in _sessions(p) if _id(f) == named)
    if found is None:
        raise ValueError(f"Gemini CLI has no session {named} in Haskap")
    theirs, new = found.parent.parent, str(at.workspace.resolve())
    if theirs != here:
        own_sessions.copied(found, theirs, here, f"chats/{found.name}")
    # (Of a run that is going on too: the person named it.)
    olds = {p for p in (*own_sessions.text(theirs, COPIES).splitlines(),
                        own_sessions.text(theirs, ".project_root").strip()) if p} - {new}
    if olds:
        moved(here, here / "chats" / found.name, olds, new)
    return ["--resume", named], named


# Writes its user GEMINI.md in ``gemini_dir``: what it remembers of the person, then ``notes``.
def remembered(at: own_sessions.Place, gemini_dir: Path, notes: str) -> None:
    given = own_sessions.text(at.home, MEMORY) + (NOTES + notes if notes else "")
    # (What runs were given that were cut off is taken away once the run's folder is gone.)
    for name in anchored.names_in(at.home, GIVEN):
        run = (anchored.read_bytes(at.home, f"{GIVEN}/{name}", 4096) or b"").partition(b"\n")[0].decode(errors="surrogateescape")
        if not run or not Path(run).exists():
            anchored.unlink(at.home, f"{GIVEN}/{name}")
    own_sessions.put(at.home, _given(at), f"{_run(at)}\n{given}")
    if given:
        own_sessions.put(gemini_dir, "GEMINI.md", given)


# Returns: The folder run ``at`` is known by, in one line.
def _run(at: own_sessions.Place) -> str:
    return " ".join((at.run or str(at.workspace)).split("\n"))


def _given(at: own_sessions.Place) -> str:
    return f"{GIVEN}/{hashlib.sha256(_run(at).encode(errors='surrogateescape')).hexdigest()[:20]}.md"


def _lines(text: str) -> list[str]:
    return text.removesuffix("\n").split("\n") if text else []


# Returns: The lines of ``before`` and ``after`` that are the same ones, as (its place in the one, in the other), both
#   ascending: what they begin and end with, and between that the lines each has once, with those beside them. (Work
#   for each line once, whatever a run wrote.)
def _same(before: list[str], after: list[str]) -> list[tuple[int, int]]:
    least = min(len(before), len(after))
    top = next((i for i in range(least) if before[i] != after[i]), least)
    end = next((i for i in range(least - top) if before[-1 - i] != after[-1 - i]), least - top)
    ends = len(before) - end, len(after) - end
    mine, theirs = Counter(before[top:ends[0]]), Counter(after[top:ends[1]])
    there = {line: k for k, line in enumerate(after[top:ends[1]], top) if theirs[line] == 1}
    # Of those, the most that are in the same order in both: ``last`` has the one each length of it ends with.
    both = [(i, there[line]) for i, line in enumerate(before[top:ends[0]], top) if mine[line] == 1 and line in there]
    last, at, came = [], [], [-1] * len(both)
    for n, (_i, k) in enumerate(both):
        place = bisect.bisect(last, k)
        last[place:place + 1], at[place:place + 1] = [k], [n]
        came[n] = at[place - 1] if place else -1
    chain, n = [], at[-1] if at else -1
    while n >= 0:
        chain.append(both[n])
        n = came[n]
    out = [(i, i) for i in range(top)]
    for i, k in (*reversed(chain), ends):
        a, b = out[-1] if out else (-1, -1)
        while a + 1 < i and b + 1 < k and before[a + 1] == after[b + 1]:
            a, b = a + 1, b + 1
            out.append((a, b))
        back = 1
        while i - back > a and k - back > b and before[i - back] == after[k - back]:
            back += 1
        out += [(i - n, k - n) for n in range(back - 1, 0, -1)]
        if (i, k) != ends:
            out.append((i, k))
    return out + [(ends[0] + n, ends[1] + n) for n in range(end)]


# Returns: ``now``, what is remembered of the person, with what a run that was ``given`` its user
#   GEMINI.md so and ``left`` it so changed of it: the lines it added (after the project's notes too: they
#   are the file's end) and took away. What another run changed of it meanwhile stays.
def _merged(given: str, left: str, now: str) -> str:
    (known, mark, notes), rest = given.partition(NOTES), left
    if mark and left.endswith(mark + notes):
        rest, mark, notes = left.removesuffix(mark + notes), "", ""
    if now == known and not mark:
        return rest
    mine, out, after, before = (_lines(text) for text in (known, now, rest, known + mark + notes))
    first: dict[str, int] = {}
    for n, line in enumerate(out):
        first.setdefault(line, n)
    have, more = set(out), {}
    i = k = seen = 0
    near = None
    for j, m in (*_same(before, after), (len(before), len(after))):
        # Lines i to j of what it was given are k to m of what it left. (What it put in place of the project's notes alone is
        # no word about the person.)
        if k < m and not len(mine) <= i < j:
            # After the line it follows, when that is there still; else at the end.
            for line in before[seen:i]:
                near = first[line] + 1 if line and line in first else near
            seen = max(seen, i)
            at = 0 if i == 0 and mine else len(out) if near is None or i >= len(mine) else near
            more.setdefault(at, []).extend(line for line in after[k:m] if not line or line not in have)
            have.update(after[k:m])
        i, k = j + 1, m + 1
    stays = set(after)
    gone = Counter(line for line in mine if line and line not in stays)
    new = []
    for n, line in enumerate(out):
        new += more.get(n, ())
        if gone[line] > 0:
            gone[line] -= 1
        else:
            new.append(line)
    new += more.get(len(out), ())
    return "\n".join(new) + ("\n" if new else "")


# Notes in ``record`` which session a run is, and when it started.
def started(record: Path, sid: str) -> None:
    record.write_text(json.dumps({"session": sid}), encoding="utf-8")


# Keeps what the run at ``at`` changed in its user GEMINI.md in ``gemini_dir``. One that Haskap does not read is left
#   out, which is said: what is remembered stays as it is.
def _take_over(at: own_sessions.Place, gemini_dir: Path) -> None:
    kept, what = anchored.read_bytes(at.home, _given(at)), "What Gemini CLI remembers of you"
    if kept is None:
        return
    given = kept.decode("utf-8", "surrogateescape").partition("\n")[2]
    anchored.unlink(at.home, _given(at))
    try:
        data = anchored.read_bytes(gemini_dir, "GEMINI.md", own_sessions.REMEMBERED + 1)
    except OSError:
        data = b"\n" * (own_sessions.PIECES + 1)
    left = "" if data is None else data.decode("utf-8", "surrogateescape")
    if data is None or left == given:
        return
    remembers = passed_on.Words(what, lambda room: room.take(own_sessions.text(at.home, MEMORY)))
    with own_sessions.alone(at), passed_on.around(at, remembers):
        now = own_sessions.text(at.home, MEMORY)
        why = "Haskap cannot read it, or it is too much"
        if len(data) <= own_sessions.REMEMBERED and max(text.count("\n") for text in (given, left, now)) <= own_sessions.PIECES:
            new = _merged(given, left, now)
            # (With the project's notes, as a run is given it: what is left of that would be read no more.)
            full, why = new + "".join(given.partition(NOTES)[1:]), "with what was remembered already it is too much"
            if len(full.encode("utf-8", "surrogateescape")) <= own_sessions.REMEMBERED and full.count("\n") <= own_sessions.PIECES:
                own_sessions.put(at.home, MEMORY, new)
                return
        passed_on.note(at, f"{what} was not taken over from this run: {why}.")


# Keeps what a run left: what it remembers of the person, and its session, noted as its project's
#   last (the one ``record`` names, else the one written last since the run started); one a git
#   worktree of the project holds is taken in first (``gemini_dir``: its user folder in this run's
#   scratch).
# Returns: The session's id, "" when it left none.
def ended(at: own_sessions.Place, record: Path, gemini_dir: Path) -> str:
    _take_over(at, gemini_dir)
    try:
        sid = json.loads(own_sessions.text(record.parent, record.name, 4096)).get("session")
        since = record.lstat().st_mtime
    except (OSError, ValueError, AttributeError):
        return ""
    here = kept(at, "tmp") / name_of(at.name)
    anchored.folder(here, "chats")
    # (The run could write there: what a link leads to, any folder of it, is none of its sessions.)
    top, tmp = record.parent, (gemini_dir / "tmp").relative_to(record.parent).as_posix()
    for name in anchored.names_in(top, tmp):
        for file in anchored.names_in(top, f"{tmp}/{name}/chats"):
            if any(fnmatch.fnmatchcase(file, f) for f in _FILES):
                with contextlib.suppress(anchored.UnsafePath):
                    anchored.put_file(top, f"{tmp}/{name}/chats/{file}", here, f"chats/{file}")
    files = _sessions(here)
    if not sid:
        found = own_sessions.newest(files)
        sid = _id(found) if found is not None and found.stat().st_mtime >= since else ""
    if not ID.fullmatch(sid) or not any(_id(f) == sid for f in files):
        return ""
    for f in files:
        if _id(f) == sid:
            own_sessions.unbroken(at, f.parent, f.name)
    own_sessions.note_last(at, sid, ID)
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
