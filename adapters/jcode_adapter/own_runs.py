# adapters/jcode_adapter/own_runs.py
# Purpose: What jcode keeps between runs, each project's apart (adapters/_shared/own_sessions.py):
#   * its sessions, in the project's own folder: the only ones a run on it is given, for its screen's
#     list, its search and a "resume: last" line. One the person names by its whole id goes on in any
#     project, as a copy there;
#   * what it remembers. jcode has a file of what is of the person, for every project, and one for each
#     project, named by a digest of the folder it works in (``memory_name``), which here is another
#     working copy each run. A run is given the first and its project's in a folder of its own
#     (``begin``), so no run can write in what another remembers, and what it added, changed and forgot
#     is taken over once it is over (``settle``), also when Haskap itself was ended before that.
# Used by: adapters/jcode_adapter/runner.py; tests/entries/test_jcode_adapter.py,
#   tests/entries/test_projects_apart.py.

from __future__ import annotations

import json
import re
import secrets
from pathlib import Path

from adapters._shared import own_sessions, passed_on
from harness.runtime import anchored

# Its folder in its home and in each project's own there, and that of its sessions in both.
HOME_DIR = "jcode"
SESSIONS = f"{HOME_DIR}/sessions"
# In its memory's folder: what it remembers of the person, and the folder of what it does of each project.
PERSON, PROJECTS = "global.json", "projects"
# In the project's own folder: what it remembers of the project, and the folders of the runs at work
# (<key>/, with Haskap's note of what each was given beside it).
MEMORY, RUNS = f"{HOME_DIR}/memory.json", f"{HOME_DIR}/memory-runs"
_NAME = re.compile(r"session_[A-Za-z0-9_-]{1,200}")


# Returns: The project's own folder of its home, made (own_sessions.own).
def own(at: own_sessions.Place) -> Path:
    folder = own_sessions.own(at, _bring)
    anchored.folder(folder, SESSIONS)
    return folder


# Copies to ``making`` the project's sessions of those kept together, and what jcode remembers of the
#   working copies they were in.
def _bring(at: own_sessions.Place, making: Path) -> None:
    where: dict[str, None] = {}
    for file in sorted((at.home / SESSIONS).glob("session_*.json")):
        folder = str(_doc(at.home, f"{SESSIONS}/{file.name}").get("working_dir") or "")
        if _NAME.fullmatch(file.stem) and own_sessions.worked_in(at, folder):
            where[folder] = None
            for rel in _files(file.stem):
                own_sessions.brought(at.home, rel, making)
    memory: dict = {}
    for folder in where:
        got = _memory(at.home, f"{HOME_DIR}/memory/{PROJECTS}/{memory_name(folder)}.json")
        new = own_sessions.merged({}, got, memory)
        if own_sessions.readable(json.dumps(new).encode()):
            memory = new
        else:
            passed_on.note(at, f"What jcode remembers of {folder} was not put with the rest of the project's: it would be too "
                               "much. It stays kept.")
    if memory:
        own_sessions.put(making, MEMORY, json.dumps(memory))


# Returns: The files of session ``sid``, in the home or a project's own folder; its own first.
def _files(sid: str) -> tuple[str, ...]:
    return tuple(f"{SESSIONS}/{name}" for name in (
        f"{sid}.json", f"{sid}.journal.jsonl", f"{sid}.bak", f"edit-stats/{sid}.json"))


# Returns: Whether session ``sid``, named by the person, is in the project's own folder, brought there
#   when it is kept elsewhere.
def fetch(at: own_sessions.Place, sid: str) -> bool:
    return own_sessions.fetched(at, own(at), *_files(sid))


def _doc(folder: Path, rel: str) -> dict:
    try:
        doc = json.loads(own_sessions.text(folder, rel) or "null")
    except (ValueError, RecursionError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: What jcode remembers by the file ``rel`` of ``folder``, which a run may have written: {} for none, and for what
#   jcode itself would read as none.
def _memory(folder: Path, rel: str) -> dict:
    return own_sessions.remembered(folder, rel, _fits) or {}


def _fits(doc: dict) -> bool:
    return all(isinstance(doc.get(k, {}), dict) for k in ("memories", "tags", "clusters", "edges")) \
        and isinstance(doc.get("entries", []), list) \
        and all(isinstance(m, dict) for m in (*doc.get("memories", {}).values(), *doc.get("entries", [])))


# Returns: What of the memory ``doc`` its model is given, a line each: what each says, whether it is set aside, what it is
#   filed under when that is no kind of jcode's, and its tags. (Its other fields only say which comes first.)
def _says(doc: dict, room: passed_on.Room) -> str:
    out, more = [], []
    for m in (*doc.get("memories", {}).values(), *doc.get("entries", [])):
        says = passed_on.texts(m.get("content"), room)
        out += [says] if m.get("active") is not False else [f"(set aside) {line}" for line in says.split("\n")]
        if m.get("category") not in ("correction", "fact", "preference", "entity", None):
            more.append("filed under " + ", ".join(passed_on.texts(m["category"], room).split("\n")))
        if m.get("tags"):
            more.append("tagged " + ", ".join(passed_on.texts(m["tags"], room).split("\n")))
    return "\n".join((*out, *more))


# Returns: How jcode names what it remembers of the project in ``folder``: the digest its language's own
#   library makes of a path (Rust's std::path::Path in its DefaultHasher: SipHash-1-3, its key zero).
def memory_name(folder: str) -> str:
    parts, count = [p for p in folder.encode("utf-8", "surrogateescape").split(b"/") if p], 0
    for p in parts:
        count = _turned(count + len(p) & _ALL, 62)
    return f"{_siphash(b''.join(parts) + count.to_bytes(8, 'little')):016x}"


_ALL = (1 << 64) - 1


def _turned(x: int, by: int) -> int:
    return (x << by | x >> 64 - by) & _ALL


def _siphash(data: bytes) -> int:
    a, b, c, d = 0x736F6D6570736575, 0x646F72616E646F6D, 0x6C7967656E657261, 0x7465646279746573

    def turn() -> None:
        nonlocal a, b, c, d
        a, c = a + b & _ALL, c + d & _ALL
        b, d = _turned(b, 13) ^ a, _turned(d, 16) ^ c
        a = _turned(a, 32)
        c, a = c + b & _ALL, a + d & _ALL
        b, d = _turned(b, 17) ^ c, _turned(d, 21) ^ a
        c = _turned(c, 32)

    whole = len(data) // 8 * 8
    last = int.from_bytes(data[whole:], "little") | (len(data) & 0xFF) << 56
    for word in (*(int.from_bytes(data[i:i + 8], "little") for i in range(0, whole, 8)), last):
        d ^= word
        turn()
        a ^= word
    c ^= 0xFF
    for _ in range(3):
        turn()
    return a ^ b ^ c ^ d


# Gives the run with ``scratch`` what jcode remembers of the person and of the project.
# Returns: The folder it is given it in, and may write.
def begin(at: own_sessions.Place, scratch: Path) -> Path:
    settle(at)
    mine, key = own(at), secrets.token_hex(8)
    with own_sessions.alone(at):
        places = {PERSON: (at.home, f"{HOME_DIR}/memory/{PERSON}"),
                  f"{PROJECTS}/{memory_name(str(at.workspace))}.json": (mine, MEMORY)}
        given = {rel: own_sessions.remembered(*place, _fits) for rel, place in places.items()}
        for rel, doc in given.items():
            if doc is None:
                passed_on.note(at, f"What jcode remembers of {'you' if rel == PERSON else 'the project'} was not given to this "
                                   "run: Haskap cannot read it, or it is too much. It stays kept.")
        anchored.folder(mine, f"{RUNS}/{key}/{PROJECTS}")
        for rel, doc in given.items():
            if doc:
                own_sessions.put(mine, f"{RUNS}/{key}/{rel}", json.dumps(doc))
        own_sessions.put(mine, f"{RUNS}/{key}.json", json.dumps({"scratch": str(scratch), "given": {
            rel: doc or {} for rel, doc in given.items()}}))
    return mine / RUNS / key


# Takes over what the project's runs that are over changed in what they were given: the run ``key`` (the name
#   of its folder), which is, and any that never said so.
def settle(at: own_sessions.Place, key: str = "") -> None:
    from adapters.jcode_adapter import wakes

    mine = own(at)
    memory = own_sessions.remembering(at.home, f"{HOME_DIR}/memory/{PERSON}", _fits)
    remembers = passed_on.Words("What jcode remembers of you", lambda room: _says(memory(), room))
    with own_sessions.alone(at), passed_on.around(at, remembers):
        for path in sorted((mine / RUNS).glob("*.json")):
            note = _doc(mine, f"{RUNS}/{path.name}")
            if path.stem != key and not wakes._over(note):
                continue
            folder, given = path.with_suffix(""), note.get("given") or {}
            for rel in (PERSON, *sorted(f"{PROJECTS}/{p.name}" for p in (folder / PROJECTS).glob("*.json"))):
                where = (at.home, f"{HOME_DIR}/memory/{PERSON}") if rel == PERSON else (mine, MEMORY)
                got, had = (own_sessions.remembered(*place, _fits) for place in ((folder, rel), where))
                now, why = had or {}, "Haskap cannot read it, or it is too much"
                try:
                    new = own_sessions.merged(given.get(rel) or {}, got, now) if got else now
                    if new != now and not own_sessions.readable((text := json.dumps(new)).encode()):
                        got, why = None, "with what was remembered already it is too much"
                    elif new != now:
                        (own_sessions.put_beside if had is None else own_sessions.put)(*where, text)
                except RecursionError:
                    got = None      # (No memory of jcode's is that deep.)
                if got is None:
                    passed_on.note(at, f"What this run had jcode remember of {'you' if rel == PERSON else 'the project'} was "
                                       f"not kept: {why}.")
            own_sessions.remove(folder)
            path.unlink(missing_ok=True)
