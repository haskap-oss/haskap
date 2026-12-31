# adapters/hermes_agent_adapter/added.py
# Purpose: The programs Hermes Agent gains after its installation, and who may write each. What
#   its own processes run (they hold the run's grant and its bots' keys) is written by Haskap's own
#   step alone, its "extras" entry point, in which no model works, and read-only in every other
#   run (SHARED, in the folder beside its home: programs, harness.entries.homes):
#   * packages/: its package manager's programs (Node, uv, ...);
#   * python-extras/: the Python extras Setup added, from its own uv.lock (extras.py);
#   * frontends/: the browser pages of its dashboard, its Webapp and its terminal, per commit.
#   What a run installs is its own:
#   * a program or an extra Hermes' own installer adds in a run is in that run's scratch
#     (seeded: the shared programs linked, new ones beside them), and its name noted when the run
#     ends (note); Haskap's step then installs it again, from its lock files, before the next run
#     (due), so that later runs have it as they always had, and none of the bytes a run wrote;
#   * what its agent installs with pip is kept for the later runs of the same project
#     (project_home), for the programs its agent starts, never for its own processes.
#   Earlier versions kept the three folders in the home itself and let every run write them, some the
#   whole home; one that is still open, or gone back to, does so now. So nothing trusted is in the home,
#   and nothing runs those folders (SHARED in the home): what stands there as a run starts is put aside,
#   each folder in one rename (set-aside/, never read again but by the person), and what was installed
#   there noted, to be installed again (ready). No version gives a run the folder beside the home.
#   NOTE (added.json, in that folder) holds the names still to install, each with the day it was last
#   tried: one that fails (no network) is tried again another day. A run chose those names, so only what
#   the lock files of Hermes pin is noted and asked for, each once.
# Used by: adapters/hermes_agent_adapter/runner.py, kept.py, extras.py (Setup's list),
#   tests/entries/test_hermes_agent_programs.py.

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from pathlib import Path

from adapters._shared.injail import plain_file
from harness.entries.homes import programs
from harness.runtime import anchored, file_lock

SHARED = ("packages", "python-extras", "frontends")
PROJECTS = "projects"
NOTE, LOCK, ASIDE = "added.json", ".added.lock", "set-aside"
# A request to its pip that names one package, or some extras of one.
REQUEST = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[([A-Za-z0-9._,-]+)\])?(?:[=<>!~].*)?")
TOOL = re.compile(r"[a-z0-9][a-z0-9-]*")
# The most of a file a run wrote that is read for the names in it.
MOST = 4 << 20


@contextlib.contextmanager
def _locked(home: Path):
    with open(programs(home) / LOCK, "a+b") as fh:
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# Returns: What NOTE holds: {"extras": {request: day last tried}, "tools": {name: day}}.
def _read(home: Path) -> dict:
    try:
        doc = json.loads(plain_file.read_bytes(programs(home) / NOTE, within=programs(home), most=MOST))
        return {k: {str(n): str(d) for n, d in dict(doc.get(k) or {}).items()}
                for k in ("extras", "tools")}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"extras": {}, "tools": {}}


def _write(home: Path, doc: dict) -> None:
    anchored.put_bytes(programs(home), NOTE, (json.dumps(doc, indent=1) + "\n").encode())


# Returns: The JSON file at ``path`` in ``within``, which a run may have written; None when it is
#   none, too large, or not a plain file there.
def _json(path: Path, within: Path):
    try:
        return json.loads(plain_file.read_bytes(path, within=within, most=MOST))
    except (OSError, ValueError, RecursionError):
        return None


# Returns: The packages of a facts.json of its package manager ({name: what it says of it}).
def _facts(path: Path, within: Path) -> dict:
    doc = _json(path, within)
    rows = doc.get("packages") if isinstance(doc, dict) else None
    return {k: v for k, v in rows.items() if isinstance(v, dict)} if isinstance(rows, dict) else {}


# Returns: The names in folder ``rel`` of ``root``, no link followed on the way to it; [] when it is none.
def _names(root: Path, rel: str) -> list[str]:
    try:
        with anchored.parent_of(root, f"{rel}/x") as (fd, _):
            return sorted(anchored.names_at(fd))
    except OSError:
        return []


# Returns: The requests to its pip that its own installer answered, by the records in folder ``installs``
#   (<its Hermes home>/installs) of ``root``.
def _built(root: Path, installs: str) -> list[str]:
    out = []
    for name in _names(root, installs)[:50]:
        venv = _facts(root / installs / name / "facts.json", root).get("venv") or {}
        extras = venv.get("extras") if venv.get("environment") else None
        out += [f"hermes-agent[{x}]" for x in (extras if isinstance(extras, list) else [])
                if isinstance(x, str)]
    return out


# Returns: The programs its package manager's store ``store`` in ``within`` holds, by its record.
def _tools(store: Path, within: Path) -> list[str]:
    return [n for n, f in _facts(store / "facts.json", within).items()
            if TOOL.fullmatch(n) and f.get("entry")]


# Returns: What of ``requests`` its uv.lock in its source ``src`` pins, each package and each extra by
#   itself, once.
def _pinned(src: Path, requests) -> list[str]:
    from adapters.hermes_agent_adapter import extras

    asked = {(extras.norm(m[1]), x) for q in set(requests) if (m := REQUEST.fullmatch(q))
             for x in (m[2] or "").split(",")}
    lock = extras.load_lock(src / "uv.lock") if asked else {}
    out = []
    for name, x in sorted(asked):
        entry = (lock.get(name) or [None])[0]
        if entry is None or (x not in entry.get("optional-dependencies", {}) if x else name == extras.OWN):
            continue
        out.append(f"{name}[{x}]" if x else name)
    return out


# Returns: The programs its package manager's lock in its source ``src`` pins.
def _programs(src: Path) -> dict:
    try:
        return json.loads((src / "pm" / "lock.json").read_text(encoding="utf-8"))["packages"]
    except (OSError, ValueError, KeyError):
        return {}


def _add(doc: dict, extras: list[str], tools: list[str]) -> bool:
    new = False
    for key, names in (("extras", extras), ("tools", tools)):
        for n in names:
            if n not in doc[key]:
                doc[key][n], new = "", True
    return new


# Returns: What was installed in the folders of an earlier version (SHARED in ``home``), as (requests to its pip,
#   programs), only what the lock files of its source ``src`` pin.
def _had(home: Path, src: Path) -> tuple[list[str], list[str]]:
    rows = _json(home / "python-extras" / "installed.json", home)
    asked = [w for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)
             for w in str(r.get("for") or "").split()]
    tools = _tools(home / "packages", home)
    pinned = _programs(src) if tools else {}
    return (_pinned(src, [*asked, *_built(home, "python-extras/hermes/installs")]),
            [n for n in tools if n in pinned])


# Returns: Whether something is in its folder ``name`` of an earlier version, or in its place.
def _stands(home: Path, name: str) -> bool:
    here = home / name
    return os.path.lexists(here) and (here.is_symlink() or not here.is_dir() or bool(_names(home, name)))


# Makes the folder of its programs beside ``home`` as this version keeps it. What stands in the folders an earlier
#   version has for them in ``home`` is put aside, and what was installed there, of what the lock files of its source
#   ``src`` pin, noted to be installed again. (One that cannot be put aside, on Windows while a run of that version
#   is running, stays: nothing runs it.)
# Returns: ``home``.
def ready(home: Path, src: Path) -> Path:
    home, own = Path(home), programs(home)
    for folder in (home, own):
        file_lock.mkdir_private(folder, parents=True, exist_ok=True)
    for name in SHARED:
        anchored.folder(own, name)
    if any(_stands(home, n) for n in SHARED):
        with _locked(home):
            doc = _read(home)
            if _add(doc, *_had(home, src)):
                _write(home, doc)
            old = anchored.folder(own, ASIDE)
            for name in (n for n in SHARED if _stands(home, n)):
                to, n = old / name, 1
                while os.path.lexists(to):
                    to, n = old / f"{name} ({n})", n + 1
                with contextlib.suppress(OSError):
                    os.rename(home / name, to)
    return home


# Returns: The home of what the agent of project ``name`` installs with pip, beside ``home``; the one
#   folder in it (extras.LAYER) that its runs may write.
def project_home(home: Path, name: str) -> Path:
    from adapters.hermes_agent_adapter import extras

    anchored.folder(programs(home), f"{PROJECTS}/{name}/{extras.LAYER}")
    return programs(home) / PROJECTS / name


# Returns: Whether what ``requests`` need of its lock ``lock`` is there, in ``sites``.
# Errors: extras.Refused for one its lock does not pin.
def present(lock: dict, requests: list[str], *sites: Path) -> bool:
    from adapters.hermes_agent_adapter import extras

    return _is_there(lock, requests, extras.present(*sites))


def _is_there(lock: dict, requests: list[str], have) -> bool:
    from adapters.hermes_agent_adapter import extras

    return all(extras.norm(p["name"]) in have for p in extras.resolve(lock, requests, extras._environment())[0])


# Takes out of ``doc`` (_read) what is in ``home`` or in Hermes' own site-packages ``base``, and what the lock files of its
#   source ``src`` do not pin (now).
def _less_there(doc: dict, home: Path, src: Path, base: Path) -> None:
    from adapters.hermes_agent_adapter import extras

    doc["extras"] = {r: doc["extras"].get(r, "") for r in _pinned(src, doc["extras"])}
    lock = extras.load_lock(src / "uv.lock") if doc["extras"] else {}
    have = extras.present(base, extras.site_dir(programs(home)))
    for r in list(doc["extras"]):
        try:
            there = _is_there(lock, [r], have)
        except extras.Refused:
            there = True
        if there:
            del doc["extras"][r]
    pinned, tools = _programs(src), _tools(programs(home) / "packages", programs(home))
    doc["tools"] = {n: d for n, d in doc["tools"].items() if n in pinned and n not in tools}


# Forgets what Haskap's step has installed now (due), as Setup lists what is still to install (waiting).
def settled(home: Path, src: Path, base: Path) -> None:
    with _locked(home):
        doc = _read(home)
        before = json.dumps(doc)
        _less_there(doc, home, src, base)
        if json.dumps(doc) != before:
            _write(home, doc)


# Returns: (requests to its pip, programs) that were installed before and are not in ``home`` yet, to be
#   installed now by Haskap's step, from the lock files of its source ``src``; each at most once a day. One
#   that is there, or that its lock files do not pin (now), is forgotten.
def due(home: Path, src: Path, base: Path) -> tuple[list[str], list[str]]:
    today = time.strftime("%Y-%m-%d")
    with _locked(home):
        doc = _read(home)
        if not doc["extras"] and not doc["tools"]:
            return [], []
        before = json.dumps(doc)
        _less_there(doc, home, src, base)
        got = tuple([n for n, d in doc[k].items() if d != today] for k in ("extras", "tools"))
        for k in ("extras", "tools"):
            doc[k] = {n: today for n in doc[k]}
        if json.dumps(doc) != before:
            _write(home, doc)
        return got


# Notes what Hermes' own installer added in a run whose scratch is ``scratch``, in its Hermes home and in the store of
#   its programs (folders ``hermes`` and ``store`` of it): of what the lock files of its source ``src`` pin, what is
#   not shared already.
def note(home: Path, src: Path, scratch: Path, hermes: str, store: str) -> None:
    extras, tools = _pinned(src, _built(scratch, f"{hermes}/installs")), _tools(scratch / store, scratch)
    if tools:
        have, pinned = _tools(programs(home) / "packages", programs(home)), _programs(src)
        tools = [n for n in tools if n in pinned and n not in have]
    if extras or tools:
        with _locked(home):
            doc = _read(home)
            if _add(doc, extras, tools):
                _write(home, doc)


# Returns: The extras its next run's step installs, by name: those noted, and those an earlier version has in its own
#   folders of ``home``.
def waiting(home: Path, src: Path) -> list[str]:
    asked = {*_read(home)["extras"], *_had(Path(home), src)[0]}
    return sorted(m[1] for r in asked if (m := re.fullmatch(r"hermes-agent\[(.+)\]", r)))


# Makes ``store``, a run's own store of its package manager, new: each program of the shared one linked in it
#   by ``link``(program, place), with its record.
def seed(home: Path, store: Path, link) -> None:
    store.mkdir(parents=True)
    shared = programs(home) / "packages"
    try:
        facts = plain_file.read_bytes(shared / "facts.json", within=shared, most=MOST)
    except OSError:
        return
    for name in _names(programs(home), "packages"):
        if (shared / name).is_dir() and not name.startswith((".", "fetch-")):
            link(shared / name, store / name)
    (store / "facts.json").write_bytes(facts)
