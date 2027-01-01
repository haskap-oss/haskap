# harness/entries/pack_kept.py
# Purpose: What a skill pack's scripts keep for a later run (manifest pack.keeps), apart for each project where an
#   adapter says so (its kept_by_project.py: BY_PROJECT, those folders): what a run on one project writes there, no run
#   on another reads. Each project has a folder of its own in the home Haskap keeps for the pack (FOLDER/<the
#   project's name>), and only it is given to the project's runs. The first time, the adapter copies to it what was
#   kept while every project's was together (``first``), which stays where it is, given to no run any more. Before each
#   run the adapter looks at it (``before``), with nothing of the run started yet, and once it ended (``after``).
#   Of some of those folders a run may have one that every project's runs have, when its task's line asks for it (the
#   adapter's TOGETHER: those folders; LINE: the line; MEANS: what the person is told of it). It is a folder of its own
#   (COMMON), where only such runs write.
#   A custom entry goes by the same rules for the same folders, as it may be made of that pack's scripts; with an
#   account of the person's among its own, every other folder it keeps is apart for each project too, but for those its
#   manifest says are every project's (sandbox.shared_home). What such an entry had kept for every project is copied to
#   a project only when Haskap's records name its runs, and none on another project (only_on): else the project begins
#   with nothing, and the person says in the entry's Setup whether it may be used there (harness.entries.project_homes).
#   An entry that is no pack, whose own program keeps something there, has the same of its adapter, which names it
#   (ENTRY): those folders are its alone. Where an adapter names its folders and no ``first``, what was kept in them for
#   every project goes by that same rule; it may say how it is copied (``take``: promptfoo's database, row by row).
#   In the Linux VM, and on a saved machine from Windows, a pack keeps its folders there. Of a file in them that Haskap
#   itself reads (the adapter's HERE, each of JSON: PM Claude Skills' schedules, which Haskap starts), each run there is
#   given what it says here, and what the run changed in it comes back (given_there, there, back_there, brought). So does
#   a count that holds over all computers (the adapter's ``counted``, ``count_of``: what DataForSEO cost today), each way.
# Used by: harness.entries.run (before, after), harness.machines.vm_guest (before, after), harness.entries.broker (folder,
#   apart), harness.entries.project_homes (the rest of a custom entry's home),
#   adapters/claude_seo_adapter/kept_by_project.py, tests/entries/test_claude_seo_kept.py.

from __future__ import annotations

import contextlib
import importlib
import json
import os
import re
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from harness.entries import homes, project_names, registry
from harness.runtime import anchored, file_lock

# The folder of the home with one folder a project; the start of the name of one still being made (no project's name
# starts with a dash); and the lock they are made and looked at under. (As adapters/_shared/own_sessions.py has them.)
FOLDER, MAKING, LOCK = "by-project", "-making-", "projects.lock"
# The folder beside the projects' that the runs whose task asks for it have in common.
COMMON = f"{FOLDER}/-all-projects"
# Haskap's own note in a project's folder, beside what its runs are given: what was copied to it of the folders no
# adapter has rules for, or that it waits for the person's yes ("waits").
NOTE = "haskap-kept.json"
# Haskap's note beside an entry's home of the projects it had run on before they were apart (only_on).
BY = "haskap-before.json"
# In a project's folder in the guest: what the files of HERE said when they were last the same here and there. And the
# longest such file, in bytes.
SAME, MOST = "haskap-here.json", 8 << 20
# How deep such a file's lists may be in one another: what goes deeper is no such file, and stops whoever reads on.
NESTED = 40
# Beside what those files say, between the computers: the counts. No such file has a name like it.
COUNTS = "/counts"
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
# How much is copied the first time: files, folders within folders, the bytes of one file and of all.
FILES, DEEP, ONE, ALL = 5000, 16, 64 << 20, 256 << 20


# What another machine is sent of a file that is never sent whole, as an adapter's ``stays`` says it: ``write`` is given
#   a copy of that file, beside copies of its neighbours, and writes the part to the path it is given, a new file of Haskap's own. ``joined`` puts what a run there did of it in the one here: given where
#   that is, in a folder where runs write (only to be read and written with harness.runtime.anchored), what was sent and what
#   came back, it returns whether that could be done (None: it is a database, whose rows are joined by ``columns``, as
#   harness.entries.contract.KeptDatabase has them). The one here is never replaced by what came back, nor taken away.
#   Anything but a plain file of that name stays here whole.
@dataclass(frozen=True)
class Part:
    write: Callable[[Path, Path], object]
    joined: Callable[[Path, bytes, bytes], bool] | None = None
    columns: dict[str, str] | None = None


# Returns: The rules of the adapters under ``root`` that keep a folder by project.
@lru_cache(maxsize=4)
def _all_rules(root: Path) -> tuple:
    return tuple(importlib.import_module(f"adapters.{p.parent.name}.kept_by_project")
                 for p in sorted((root / "adapters").glob("*/kept_by_project.py")))


# Returns: (what the adapters say of what ``entry`` keeps, those of its folders each project has its own of). One that is no
#   pack keeps what its own adapter names.
def _of(entry) -> tuple[list, tuple[str, ...]]:
    def parts(rel: str) -> tuple[str, ...]:
        return tuple(x.casefold() for x in PurePosixPath(rel).parts)

    m = entry.manifest
    if m.pack is None:
        own = [r for r in _all_rules(registry.root()) if getattr(r, "ENTRY", "") == entry.id]
        return own, tuple(k for r in own for k in r.BY_PROJECT)
    keeps = tuple(getattr(m.pack, "keeps", ()) or ())
    rules, places = [], []
    for one in _all_rules(registry.root()) if keeps else ():
        if getattr(one, "ENTRY", ""):
            continue
        tops = [parts(x) for x in one.BY_PROJECT]
        if mine := [k for k in keeps if any(parts(k)[:len(t)] == t for t in tops)]:
            rules.append(one)
            places += mine
    every = bool(getattr(entry, "custom", False) and getattr(m, "accounts", ()))
    shared = [parts(x) for x in getattr(m.sandbox, "shared_home", ())] if every else ()
    return rules, tuple(k for k in keeps if k in places
                        or every and not any(parts(k)[:len(t)] == t for t in shared))


# Returns: Those of them with rules of their own for what was kept before. What an adapter that only names its folders keeps
#   goes by what holds for an entry of the person's own.
def _rules(entry) -> list:
    return [r for r in _of(entry)[0] if hasattr(r, "first")]


# Returns: The folders pack ``entry`` keeps (manifest pack.keeps) that each project has its own of.
def apart(entry) -> tuple[str, ...]:
    return _of(entry)[1]


# Returns: The folders pack ``entry`` keeps of which ``text`` asks for the one that every project's runs have; () for none.
#   Only the person's own words give them to a run (harness.host.asked).
def in_common(entry, text: str) -> tuple[str, ...]:
    if getattr(entry, "custom", False):
        return ()
    one = _common(entry)
    return one.TOGETHER if one is not None and re.search(one.LINE, text, re.MULTILINE | re.IGNORECASE) else ()


# Returns: What the person is told of a run that had those; of one that asked for them on another machine.
def means(entry) -> str:
    return _common(entry).MEANS


def not_in_common(entry) -> str:
    return (f"This run was on another machine, which is not given what {entry.manifest.name} keeps on this computer: it did "
            "not have what it keeps for all projects, as its task asks.")


# Returns: What the person is told of one whose task has the line in words that are not known to be theirs.
def not_asked(entry) -> str:
    return (f"This run had only what {entry.manifest.name} keeps for its own project: its task asks for what is kept for all "
            "projects, but not in words you wrote or started.")


def _common(entry):
    keeps = entry.manifest.pack.keeps if entry.manifest.pack is not None else ()
    return next((r for r in _all_rules(registry.root()) if hasattr(r, "TOGETHER") and set(r.BY_PROJECT) & set(keeps)), None)


# Returns: [(each of those folders, where it is in the home Haskap holds for the pack, made)], for a run that has them.
def common_folders(entry) -> list[tuple[str, Path]]:
    one, home = _common(entry), homes.home(entry.id)
    return [(k, anchored.folder(home, f"{COMMON}/{k}", mode=0o700)) for k in one.TOGETHER] if one is not None else []


# Returns: The folder of the pack's home that holds what is project ``project``'s alone ("" for the runs on no
#   project), made; the first time with what its adapter copies to it. A copy that was cut off is begun again.
# Errors: ValueError for what is no project's name; OSError.
def folder(entry, project: str) -> Path:
    home, name = homes.home(entry.id), project or project_names.NONE
    if not NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not a project's name")
    mine = home / FOLDER / name
    if mine.is_dir() and not mine.is_symlink():
        return mine
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with alone(home):
        if not mine.is_dir() or mine.is_symlink():
            anchored.folder(home, FOLDER, mode=0o700)
            for old in (f"{FOLDER}/{name}", f"{FOLDER}/{MAKING}{name}"):
                anchored.remove(home, old)
            making = anchored.folder(home, f"{FOLDER}/{MAKING}{name}", mode=0o700)
            for one in _rules(entry):
                one.first(home, making)
            ours = _no_rules_for(entry)
            if any(_holds(home, k) for k in ours) and not only_on(entry, name):
                waiting(making, True)
            else:
                noted(making, *_brought(entry, home, making))
            file_lock.replace(making, mine)
    return mine


# Returns: The folders entry ``entry`` keeps apart that no adapter has rules for.
def _no_rules_for(entry) -> list[str]:
    return _but(_of(entry)[1], _rules(entry))


# Returns: Those of the folders ``places`` that none of ``adapters`` names.
def _but(places, adapters) -> list[str]:
    theirs = {p for one in adapters for p in one.BY_PROJECT}
    return [k for k in places if not any(PurePosixPath(k).is_relative_to(t) for t in theirs)]


# Copies to ``to``, a project's folder, what ``entry`` kept in those folders of ``home`` for every project. ``over``: as
#   copied's. Returns: as copied.
def _brought(entry, home: Path, to: Path, over: bool = True) -> tuple[list[str], int]:
    takes = [r for r in _of(entry)[0] if hasattr(r, "take")]
    got = [r.take(home, to) for r in takes]
    got += [copied(home, k, to, k, over=over) for k in _but(_no_rules_for(entry), takes)]
    return [x for left, _n in got for x in left], sum(n for _left, n in got)


# Returns: Whether folder ``rel`` of ``home`` holds anything.
def _holds(home: Path, rel: str) -> bool:
    return bool(names(home, rel))


# Returns: Whether what ``entry`` kept for every project can be of project ``name``'s runs alone, and of those on no
#   project: Haskap's records name runs of the entry from before its projects were apart, and none on another project;
#   for the runs on no project, none on any. Without such a record nobody can tell whose it is. (Who had run it by then is
#   noted as the first of its projects is made: the run that is being made ready then, and each later one, was given none
#   of what was kept for every project, so its own record says nothing of that.)
def only_on(entry, name: str) -> bool:
    beside = homes.closed(homes.home(entry.id))
    try:
        note = json.loads(anchored.read_bytes(beside, BY) or b"{}")
        had, began = set(note["had"]), note["began"]
    except (OSError, ValueError, KeyError, TypeError):
        had, began = project_names.worked_on(entry.id), bool(project_names.worked_on(entry.id, began=True) - {None})
        anchored.put_bytes(beside, BY, json.dumps({"had": list(had), "began": began}).encode(), mode=0o600)
    return bool(began) and had | project_names.worked_on(entry.id) <= {name, project_names.NONE}


# Copies what ``entry`` kept for every project in those folders to project ``name`` after all, which began with nothing:
#   the person said so. What the project has by now stays.
def use(entry, name: str) -> None:
    home = homes.home(entry.id)
    mine = home / FOLDER / name
    if not waits(mine):
        return
    with alone(home):
        noted(mine, _brought(entry, home, mine, over=False)[0], 0, given=True)


# Returns: Whether the project with folder ``mine`` began with nothing of what was kept before, and the person has not said
#   yet whether it may be used there.
def waits(mine: Path) -> bool:
    return bool(_noted(mine).get("waits"))


# Returns: The names of the projects of ``entry`` that wait so for what it keeps in ``home``; none while the disk that is
#   on is not there.
def waiting_ones(entry, home: Path) -> list[str]:
    top = home / FOLDER
    if not _no_rules_for(entry) or not top.is_dir():
        return []
    return sorted(p.name for p in top.iterdir() if NAME.fullmatch(p.name) and waits(p))


# Returns: Whether the project with folder ``mine`` was given what was kept before.
def given(mine: Path) -> bool:
    return bool(_noted(mine).get("given"))


# Returns: Whether runs on another project may have made what the project with folder ``mine`` was given of that: the person
#   said it may be used there, where it was not known to be this project's alone.
def of_others(mine: Path) -> bool:
    if not given(mine):
        return False
    try:
        note = json.loads(anchored.read_bytes(homes.closed(mine.parents[1]), BY) or b"{}")
        return not note["began"] or not set(note["had"]) <= {mine.name, project_names.NONE}
    except (OSError, ValueError, KeyError, TypeError):
        return True


# Notes of folder ``mine`` that it ``waits``, or no longer does.
def waiting(mine: Path, waits: bool) -> None:
    anchored.put_bytes(mine, NOTE, json.dumps({"waits": waits}).encode(), mode=0o600)


def _noted(mine: Path) -> dict:
    try:
        note = json.loads(anchored.read_bytes(mine, NOTE) or b"{}")
    except (OSError, ValueError):
        return {}
    return note if isinstance(note, dict) else {}


# Returns: What tells whether a file of the home of ``entry`` (its name there, where it is) stays on this computer when a run
#   on another machine is sent the rest, or what is sent of it: an adapter's ``stays`` says so of the folders it names (given
#   the file's name there, where it is, and the folder of the project it is of, None for no project's).
def staying(entry):
    home = homes.home(entry.id)
    rules = [(f"/{k}/", r.stays) for r in _of(entry)[0] if hasattr(r, "stays") for k in r.BY_PROJECT]

    def stays(rel: str, at: Path) -> bool | Part:
        # (It may be in a project's folder, which may have any name, and in a home of one's own there.)
        parts = rel.split("/")
        mine = home / FOLDER / parts[1] if parts[0] == FOLDER and len(parts) > 1 else None
        whole = f"/{'/'.join(parts[2:] if parts[0] == FOLDER else parts)}/"
        said = [says(whole[i + 1:-1], at, mine) for top, says in rules if (i := whole.find(top)) >= 0]
        return True in said or next((s for s in said if isinstance(s, Part)), False)

    return stays


# Returns: What the person is told before a run of ``entry`` on ``project`` on another machine of what stays here that it may
#   miss there (the adapter's ``left_here``). Errors: as ``folder``'s.
def left_here(entry, project: str) -> list[str]:
    rules = [r for r in _of(entry)[0] if hasattr(r, "left_here")]
    return [s for r in rules for s in r.left_here(folder(entry, project), entry.manifest.name)]


# Returns: That sentence for ``accounts``, whose keys or sign-ins are in files of entry ``name``'s.
def keys_stay(name: str, accounts: list[str]) -> str:
    return (f"This run is on another machine, where it goes without what {name}'s own files hold on this computer: "
            f"{', '.join(accounts)}. Keys and sign-ins stay here, and what the run stores there in their place is not brought "
            f"back. Connect them in {name}'s Setup to use them there too: Haskap then puts the key in from here.")


# Returns: The files pack ``entry`` keeps for each project that Haskap itself reads.
def here(entry) -> tuple[str, ...]:
    return tuple(f for one in _rules(entry) for f in getattr(one, "HERE", ()))


# Returns: {each of those files: what it says for ``project``}, where there is one that can be read; with the counts for
#   computer ``machine``, where a run is about to start, when one is named. Errors: as ``folder``'s.
def there(entry, project: str, machine: str = "") -> dict:
    counts = _counted(entry, machine) if machine else {}
    return {**_say(entry, project), **({COUNTS: counts} if counts else {})}


# Returns: {adapter: what it counted here and on other computers but ``machine``}; "": the one the person is at.
def _counted(entry, machine: str) -> dict:
    home = homes.home(entry.id)
    rules = [r for r in _rules(entry) if hasattr(r, "counted")]
    with alone(home) if rules else contextlib.nullcontext():
        return {r.__name__.split(".")[1]: r.counted(home, machine) for r in rules}


# Notes that a run starts on computer ``machine`` now, whose counts are known once it ended (brought).
# Returns: The adapters whose counts it has something to say of, by its accounts. Errors: ValueError.
def starts(entry, machine: str) -> tuple[str, ...]:
    home, rules = homes.home(entry.id), [r for r in _rules(entry) if hasattr(r, "starts")] if machine else []
    given = _given(entry) if rules else {}
    try:
        with alone(home) if rules else contextlib.nullcontext():
            return tuple(r.__name__.split(".")[1] for r in rules if r.starts(home, machine, given))
    except OSError as exc:
        raise ValueError(f"what {entry.manifest.name} keeps cannot be written: {exc}") from exc


# Takes note of the ``counts`` that computer ``machine`` gave, of the adapters ``counting`` (None: of all).
def _count_of(entry, machine: str, counts, counting: tuple[str, ...] | None = None) -> None:
    home = homes.home(entry.id)
    for r in _rules(entry):
        if hasattr(r, "count_of") and isinstance(counts, dict) and (
                name := r.__name__.split(".")[1]) in counts and (counting is None or name in counting):
            with alone(home):
                r.count_of(home, machine, counts[name])


def _say(entry, project: str) -> dict:
    out, mine = {}, folder(entry, project) if here(entry) else None
    for rel in here(entry):
        with contextlib.suppress(OSError, ValueError, RecursionError):
            data = anchored.read_bytes(mine, rel, MOST + 1)
            if data is not None and len(data) <= MOST and _is_shallow(got := json.loads(data)):
                out[rel] = got
    return out


def _is_shallow(value) -> bool:
    now = [value]
    for _ in range(NESTED):
        now = [x for v in now if isinstance(v, (dict, list)) for x in (v.values() if isinstance(v, dict) else v)]
        if not now:
            return True
    return False


# Returns: What the guest said of those files (back_there), None for one that cannot be read.
def readable(said) -> dict:
    return {rel: v if _is_shallow(v) else None for rel, v in said.items()} if isinstance(said, dict) else {}


# Puts in ``project``'s files what was changed in them since they said ``was`` and until they said ``now``; what was changed
#   here meanwhile stays. ``machine``: the computer that said it; ``counting``: what ``starts`` said. Returns: What the person is told: a file there that could
#   not be read, or that was never heard of (the connection broke). Errors: as ``folder``'s.
def brought(entry, project: str, was: dict, now: dict | None, machine: str = "",
            counting: tuple[str, ...] = ()) -> list[str]:
    name, told = entry.manifest.name, readable(now)
    if machine:
        _count_of(entry, machine, told.get(COUNTS), counting)
    with alone(homes.home(entry.id)):
        _merged(entry, project, was, {rel: v for rel, v in told.items() if v is not None})
    if here(entry) and now is None:
        return [(f"What this run changed of what {name} keeps was not heard of, as the connection ended first: a schedule it "
                 "set or took away there is not known here. What is here stays as it was.")]
    lost = [rel for rel in here(entry) if rel in told and told[rel] is None]
    return [f"What this run made of {rel.rsplit('/', 1)[-1]}, which {name} keeps, cannot be read: what is here stays as it was."
            for rel in lost]


def _merged(entry, project: str, was: dict, now: dict) -> None:
    from adapters._shared import own_sessions

    had = _say(entry, project)
    for rel in here(entry):
        if rel in now and (new := own_sessions.merged(was.get(rel), now[rel], had.get(rel, now[rel]))) != had.get(rel):
            anchored.put_bytes(folder(entry, project), rel, json.dumps(new, indent=1).encode(), mode=0o600)


# In the guest, before a run on ``project``: the files there say what they say on the person's computer (``theirs``), with
#   what a run there has changed since. Errors: as ``folder``'s.
def given_there(entry, project: str, theirs: dict) -> None:
    _count_of(entry, "", theirs.pop(COUNTS, None))
    if not here(entry):
        return
    mine = folder(entry, project)
    with alone(homes.home(entry.id)):
        try:
            was = json.loads(anchored.read_bytes(mine, SAME) or b"{}")
        except (OSError, ValueError):
            was = {}
        # (One that is none any more on the person's computer says nothing.)
        _merged(entry, project, was, {**{rel: {} for rel in was}, **theirs})
        anchored.put_bytes(mine, SAME, json.dumps(theirs).encode(), mode=0o600)


# In the guest, once such a run ended. Returns: as ``there``, for the person's computer (brought).
def back_there(entry, project: str) -> dict:
    counts = {COUNTS: got} if (got := _counted(entry, "")) else {}
    if not here(entry):
        return counts
    with alone(homes.home(entry.id)):
        now, mine = _say(entry, project), folder(entry, project)
        anchored.put_bytes(mine, SAME, json.dumps(now).encode(), mode=0o600)
    # (None for one a run there left so that it cannot be read.)
    return {**{rel: None for rel in here(entry) if os.path.lexists(mine / rel)}, **now, **counts}


# Looks at what the next run on ``project`` is given, before anything of it starts. ``run_dir``: the run's folder,
#   where the person can be asked on its page (None for a run without one). ``ours``: only with the rules of what Haskap
#   itself reads here, for a run in the guest.
# Returns: What the person is told of it once the run ended, a sentence each.
# Errors: as ``folder``'s.
def before(entry, project: str, run_dir: Path | None, ours: bool = False) -> list[str]:
    if not (here(entry) if ours else apart(entry)):
        return []
    mine, given, said = folder(entry, project), _given(entry), []
    with alone(homes.home(entry.id)):
        for one in _looking(entry, ours):
            said += one.before(mine, run_dir, entry, given)
        said += told(entry, mine)
    return said


# Looks at what ``project`` keeps once a run on it, the one in ``run_dir``, ended. Returns: as before.
def after(entry, project: str, run_dir: Path | None, ours: bool = False) -> list[str]:
    rules = _looking(entry, ours)
    if not rules:
        return []
    mine = folder(entry, project)
    with alone(homes.home(entry.id)):
        return [x for one in rules for x in one.after(mine, run_dir, entry)]


def _looking(entry, ours: bool) -> list:
    return [r for r in _rules(entry) if not ours or getattr(r, "HERE", ())]


# Notes in folder ``mine`` what its first copy left out (``left``) and how much it copied; ``given``: also when it is none.
def noted(mine: Path, left: list[str], copied: int, given: bool = False) -> None:
    anchored.put_bytes(mine, NOTE, json.dumps({
        "left": len(left), "copied": copied, "given": given or copied > 0}).encode(), mode=0o600)


# Returns: What the person is told, once, of the first copy to project folder ``mine`` of pack or entry ``entry``: that
#   runs on any project may have written what was copied, and how much was left out; or that nothing was, and why.
def told(entry, mine: Path) -> list[str]:
    note = _noted(mine)
    try:
        had, left = int(note.get("copied") or 0), int(note.get("left") or 0)
    except (ValueError, TypeError):
        return []
    new = bool(note.get("waits") and not note.get("said"))
    if had or left or new:
        anchored.put_bytes(mine, NOTE, json.dumps(
            {"waits": True, "said": True} if new else {"given": given(mine)}).encode(), mode=0o600)
    name, where = entry.manifest.name, homes.home(entry.id)
    out = []
    if new:
        whose, by = ("runs on no project begin", "your") if mine.name == project_names.NONE else ("this one begins", "other")
        out.append(f"Each project now has its own of what {name} keeps, and {whose} with nothing. Runs on {by} projects may "
                   f"have written what {name} had kept until now, and it can say where {name} sends your keys and what it "
                   f"starts. It is still in {where}. To have it here too, choose \u201cUse it here\u201d under what {name} "
                   "keeps, in its Setup.")
    if had:
        out.append(f"Each project now has its own of what {name} keeps. What it had kept for every project until now was "
                   "copied to this one, as Haskap's records name no run of it on another project. All the same, a run on "
                   f"any project may have written it. If {name} ever worked on a project you do not trust, look at it in "
                   f"{where} before you go on.")
    if left:
        out.append(f"Of what {name} had kept for every project, {left} files or folders were not copied to this project "
                   f"(a link, too large, there already, or a database's part that is not as {name} writes it). They are still in {where}.")
    return out


# Returns: {variable: value} of the person's accounts that a run of pack ``entry`` is given.
def _given(entry) -> dict[str, str]:
    from harness.entries import accounts

    not_its = getattr(entry.manifest.pack, "accounts_apart", ()) or ()
    m = SimpleNamespace(accounts=[a for a in entry.manifest.accounts if a not in not_its], pack=None)
    return {**accounts.env_for(m), **accounts.files_for(m)}


# Holds what the projects have in home ``home`` to itself, across processes.
@contextlib.contextmanager
def alone(home: Path):
    held = anchored.lock_file(home, LOCK)
    try:
        file_lock.flock(held, file_lock.LOCK_EX)
        yield
    finally:
        os.close(held)


# Returns: The names in folder ``rel`` of ``root``, [] for none there, or a link.
def names(root: Path, rel: str) -> list[str]:
    try:
        with anchored.parent_of(root, f"{rel}/x") as (d, _):
            return anchored.names_at(d)
    except (OSError, ValueError):
        return []


# Copies folder ``rel`` of ``home`` ("" for all of it), one that any run could write in, to folder ``to`` in ``root``:
#   ordinary files alone, each opened with no link followed on the way to it, whatever is put in its place meanwhile,
#   and no more than the limits above. ``whole`` (for the home a run has to itself: harness.entries.project_homes): a
#   link is copied as the text it is, and a program stays one that can be started. ``skip``: places left where they are;
#   ``over``: whether what is there already is written over.
# Returns: (what was left out, by its place in the home; how many files and links were copied).
def copied(home: Path, rel: str, root: Path, to: str, *, whole: bool = False, skip=(), over: bool = True
           ) -> tuple[list[str], int]:
    left, had = [], [0, 0]
    without = {tuple(x.casefold() for x in PurePosixPath(s).parts) for s in skip}

    def one(d: int, name: str, st: os.stat_result, at: str, out: str) -> bool:
        if had[0] >= FILES or not over and os.path.lexists(root / out):
            return False
        if whole and os.name == "posix" and stat.S_ISLNK(st.st_mode):
            text = os.readlink(name, dir_fd=d)
            with anchored.parent_of(root, out, create=True) as (there, mine):
                anchored.symlink_at(there, mine, text)
        elif stat.S_ISREG(st.st_mode):
            most = min(ONE, ALL - had[1])
            data = anchored.read_bytes(home, at, most + 1)
            if data is None or len(data) > most:
                return False
            anchored.put_bytes(root, out, data, mode=0o700 if whole and st.st_mode & 0o100 else 0o600)
            had[1] += len(data)
        else:
            return False
        had[0] += 1
        return True

    def tree(place: str, out: str, deep: int) -> None:
        start = f"{place}/" if place else ""
        try:
            with anchored.parent_of(home, f"{start}x") as (d, _):
                for name, st in sorted((n, anchored.lstat_at(d, n)) for n in anchored.names_at(d)):
                    at = f"{start}{name}"
                    if tuple(x.casefold() for x in PurePosixPath(at).parts) in without:
                        continue
                    if stat.S_ISDIR(st.st_mode) and deep < DEEP:
                        tree(at, f"{out}/{name}", deep + 1)
                        continue
                    done = False
                    with contextlib.suppress(OSError, ValueError):
                        done = one(d, name, st, at, f"{out}/{name}")
                    if not done:
                        left.append(at)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            left.append(place or ".")

    tree(rel, to, 0)
    return left, had[0]


# Asks the person ``question`` on the page of the run in ``run_dir``, which goes on meanwhile, with ``choices``
#   ([(label, detail)]), for pack ``entry_id``; the answer is waited for as long as an entry's question is, and
#   ``answered`` called with the choice's place in the list, under the lock of the projects.
# Returns: The question's id.
def ask(run_dir: Path, entry_id: str, question: str, choices: list, answered) -> str:
    from harness.entries import ask_person

    q = ask_person.ask(run_dir, question, [{"label": a, "detail": b} for a, b in choices],
                       other=False, entry_id=entry_id, step="setup")

    def wait() -> None:
        deadline, got = time.monotonic() + ask_person.question_max_s(), None
        while got is None and time.monotonic() < deadline:
            got = ask_person.take(run_dir, q["id"])
            if got is None:
                time.sleep(1)
        if got is not None:
            with alone(homes.home(entry_id)):
                answered(got.get("choice"))
        ask_person.finish(run_dir, q["id"], "answered" if got else "unanswered", got=got,
                          why="" if got else "no answer came in time")

    threading.Thread(target=wait, name=f"haskap-ask-kept-{entry_id}", daemon=True).start()
    return q["id"]


# Returns: The answer to question ``qid``, asked at ``asked`` (Unix time) of the run in ``run_dir``, a choice's place in
#   the list: None while it waits, -1 when nobody can answer it any more (it is on the run's page while that goes on).
def answer(run_dir: str, qid: str, asked: float) -> int | None:
    from harness.entries import ask_person
    from harness.host import runs

    run = Path(run_dir)
    try:
        done = {d.get("id"): d for d in ask_person.ended(run)}
        got = ask_person.take(run, qid) or done.get(qid) or {}
        going = (runs.describe(run) or {}).get("state") == "running"
    except (OSError, ValueError):
        return -1
    if isinstance(got.get("choice"), int):
        return got["choice"]
    return None if going and qid not in done and time.time() < asked + ask_person.question_max_s() else -1
