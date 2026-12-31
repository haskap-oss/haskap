# adapters/hermes_agent_adapter/added.py
# Purpose: The programs Hermes Agent gains after its installation, and who may write each. What
#   its own processes run (they hold the run's grant and its bots' keys) is written by Haskap's own
#   step alone, its "extras" entry point, in which no model works, and read-only in every other
#   run (SHARED, folders of the home Haskap keeps for it):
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
#   Earlier versions let every run write the shared folders. What stood in them is put aside once
#   (set-aside/, never read again but by the person), and what was installed there is noted, to be
#   installed again (ready).
#   NOTE (added.json, in the home itself, where no run writes) holds the names still to install,
#   each with the day it was last tried: one that fails (no network) is tried again another day.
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
from harness.runtime import anchored, file_lock

SHARED = ("packages", "python-extras", "frontends")
PROJECTS = "projects"
NOTE, LOCK, ASIDE = "added.json", ".added.lock", "set-aside"
# A request to its pip that names one package or some of its own extras.
REQUEST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._,-]+\])?")
TOOL = re.compile(r"[a-z0-9][a-z0-9-]*")
# The most of a file a run wrote that is read for the names in it.
MOST = 4 << 20


@contextlib.contextmanager
def _locked(home: Path):
    with open(Path(home) / LOCK, "a+b") as fh:
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# Returns: What NOTE holds ({"extras": {request: day last tried}, "tools": {name: day}}); None
#   before the first.
def _read(home: Path) -> dict | None:
    try:
        doc = json.loads((Path(home) / NOTE).read_text(encoding="utf-8"))
        return {k: {str(n): str(d) for n, d in dict(doc.get(k) or {}).items()}
                for k in ("extras", "tools")}
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _write(home: Path, doc: dict) -> None:
    anchored.put_bytes(home, NOTE, (json.dumps(doc, indent=1) + "\n").encode())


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


# Returns: The extras its own installer built an environment with, by the records in ``installs``
#   (<its Hermes home>/installs), as requests to its pip.
def _built(installs: Path, within: Path) -> list[str]:
    out = []
    try:
        folders = sorted(os.listdir(installs))[:50]
    except OSError:
        return []
    for name in folders:
        venv = _facts(installs / name / "facts.json", within).get("venv") or {}
        extras = venv.get("extras") if venv.get("environment") else None
        out += [f"hermes-agent[{x}]" for x in (extras if isinstance(extras, list) else [])
                if isinstance(x, str)]
    return [x for x in out if REQUEST.fullmatch(x)]


# Returns: The programs its package manager's store ``store`` holds, by its record.
def _tools(store: Path, within: Path) -> list[str]:
    return [n for n, f in _facts(store / "facts.json", within).items()
            if TOOL.fullmatch(n) and f.get("entry")]


def _add(doc: dict, extras: list[str], tools: list[str]) -> bool:
    new = False
    for key, names in (("extras", extras), ("tools", tools)):
        for n in names:
            if n not in doc[key]:
                doc[key][n], new = "", True
    return new


# Makes ``home`` as this version keeps it: the first time, what stands in SHARED (which any run of an
#   earlier version could write) is put aside, and what was installed there is noted to be installed
#   again. Returns: ``home``.
# Errors: OSError when one cannot be put aside (on Windows while a run of it is running).
def ready(home: Path) -> Path:
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    if _read(home) is None:
        with _locked(home):
            if _read(home) is None:
                old = home / ASIDE
                for name in SHARED:
                    here = home / name
                    if os.path.lexists(here) and not os.path.lexists(old / name) \
                            and not (here.is_dir() and not here.is_symlink()
                                     and not any(here.iterdir())):
                        old.mkdir(exist_ok=True)
                        os.rename(here, old / name)
                doc = {"extras": {}, "tools": {}}
                rows = _json(old / "python-extras" / "installed.json", old)
                asked = [w for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)
                         for w in str(r.get("for") or "").split() if REQUEST.fullmatch(w)]
                _add(doc, [*asked, *_built(old / "python-extras" / "hermes" / "installs", old)],
                     _tools(old / "packages", old))
                _write(home, doc)
    for name in SHARED:
        anchored.folder(home, name)
    return home


# Returns: The home of what the agent of project ``name`` installs with pip, in ``home``; the one
#   folder in it (extras.LAYER) that its runs may write.
def project_home(home: Path, name: str) -> Path:
    from adapters.hermes_agent_adapter import extras

    anchored.folder(home, f"{PROJECTS}/{name}/{extras.LAYER}")
    return Path(home) / PROJECTS / name


# Returns: Whether what ``requests`` need of its lock ``lock`` is there, in ``sites``.
# Errors: extras.Refused for one its lock does not pin.
def present(lock: dict, requests: list[str], *sites: Path) -> bool:
    from adapters.hermes_agent_adapter import extras

    pkgs, _ = extras.resolve(lock, requests, extras._environment())
    have = extras.present(*sites)
    return all(extras.norm(p["name"]) in have for p in pkgs)


# Returns: (requests to its pip, programs) that were installed before and are not in ``home`` yet, to be
#   installed now by Haskap's step, from the lock files of its source ``src``; each at most once a day. One
#   that is there, or that its lock files do not pin (now), is forgotten.
def due(home: Path, src: Path, base: Path) -> tuple[list[str], list[str]]:
    from adapters.hermes_agent_adapter import extras

    today = time.strftime("%Y-%m-%d")
    with _locked(home):
        doc = _read(home) or {"extras": {}, "tools": {}}
        if not doc["extras"] and not doc["tools"]:
            return [], []
        before = json.dumps(doc)
        lock = extras.load_lock(src / "uv.lock") if doc["extras"] else {}
        for r in list(doc["extras"]):
            try:
                there = present(lock, [r], base, extras.site_dir(home))
            except extras.Refused:
                there = True
            if there:
                del doc["extras"][r]
        try:
            pinned = json.loads((src / "pm" / "lock.json").read_text(encoding="utf-8"))["packages"]
        except (OSError, ValueError, KeyError):
            pinned = {}
        have = _tools(home / "packages", home)
        doc["tools"] = {n: d for n, d in doc["tools"].items() if n in pinned and n not in have}
        got = tuple([n for n, d in doc[k].items() if d != today] for k in ("extras", "tools"))
        for k in ("extras", "tools"):
            doc[k] = {n: today for n in doc[k]}
        if json.dumps(doc) != before:
            _write(home, doc)
        return got


# Notes what Hermes' own installer added in a run whose Hermes home is ``hermes`` and whose programs are in
#   ``store`` (both in its ``scratch``), but what is shared already.
def note(home: Path, scratch: Path, hermes: Path, store: Path) -> None:
    extras = _built(hermes / "installs", scratch)
    have = _tools(home / "packages", home)
    tools = [n for n in _tools(store, scratch) if n not in have]
    if extras or tools:
        with _locked(home):
            doc = _read(home) or {"extras": {}, "tools": {}}
            if _add(doc, extras, tools):
                _write(home, doc)


# Returns: The extras still to be installed again by Haskap's step, by name.
def waiting(home: Path) -> list[str]:
    doc = _read(home) or {"extras": {}}
    return sorted({x for r in doc["extras"] for m in [re.fullmatch(r"hermes-agent\[(.+)\]", r)] if m
                   for x in m.group(1).split(",")})


# Makes ``store``, a run's own store of its package manager, new: each program of the shared one linked in it
#   by ``link``(program, place), with its record.
def seed(home: Path, store: Path, link) -> None:
    store.mkdir(parents=True)
    shared = home / "packages"
    if not (shared / "facts.json").is_file():
        return
    for p in sorted(shared.iterdir()):
        if p.is_dir() and not p.name.startswith((".", "fetch-")):
            link(p, store / p.name)
    (store / "facts.json").write_bytes((shared / "facts.json").read_bytes())
