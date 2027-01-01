# harness/entries/project_homes.py
# Purpose: The home a custom entry keeps across its runs (manifest sandbox.home), apart for each project when the entry
#   has an account of the person's among its own: what a run on one project writes there, no run on another reads, so
#   that no project says where another's run sends a key, or what it starts with it. A run sees its project's folder at
#   the place its home always had (harness.entries.broker), and knows no other.
#   The manifest says what is every project's all the same (sandbox.shared_home: folders in the home, or "." for all
#   of it, which is also for an adapter that keeps the projects apart in there itself). What a pack keeps
#   (pack.keeps) is apart by harness.entries.pack_kept, and is seen in this home too.
#   The projects' folders are beside the home (harness.entries.homes.programs), where no run of any version could write:
#     projects/<the project's name>/home    what its runs see as the home ("no-project": the runs on no project, as the
#                                            entry's Setup and its services are)
#     projects/<the project's name>/haskap-kept.json   Haskap's note of the first copy, or that it waits for the person
#   What was kept while the home was every project's stays where it was, and only the entry's Setup looks at it. Any
#   project's run may have written it, so it is copied to a project (harness.entries.pack_kept.copied) only when Haskap's
#   records name no run of the entry on another one, and to the runs on no project only when they name none on any
#   (pack_kept.only_on). Else the project begins with nothing, and the
#   person says in the entry's Setup whether it may be used there (waits, use, stays). The first run's end says which.
# Used by: harness.entries.broker (given), harness.entries.run and harness.machines.vm_guest (before), harness.entries.setup
#   and .schedules (views, use), harness.custom_entries.confined (Setup's hooks), tests/custom_entries/test_project_homes.py.

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from harness.entries import homes, pack_kept, project_names
from harness.runtime import anchored, file_lock

# The folder beside a home with one folder a project, what a run sees in that, and "." of sandbox.shared_home.
FOLDER, HOME, ALL = "projects", "home", "."
# In place of a project's name: what was kept while the home was every project's, for the entry's Setup alone.
EARLIER = "-earlier-"


# What one run of a custom entry is given of the home ``home`` it names.
@dataclass(frozen=True)
class Given:
    home: Path
    # What it sees there.
    mine: Path
    # What it sees at places of its own in there: (the place in the home, the folder seen), a folder after those it is in.
    over: tuple[tuple[str, Path], ...] = ()
    # Folders in the home it sees empty.
    hidden: tuple[str, ...] = ()

    # Returns: Where ``path``, a place as the run names it, really is; itself when it is not in the home.
    # Errors: ValueError for a place outside it by "..".
    def real(self, path: Path) -> Path:
        for top in dict.fromkeys((self.home, self.home.resolve())):
            if path != top and top not in path.parents:
                continue
            rel = path.relative_to(top)
            if ".." in rel.parts:
                raise ValueError(f"{path} is not a place in its home")
            at, seen = self.mine / rel, 0
            for place, there in self.over:
                if rel.is_relative_to(place) and len(Path(place).parts) > seen:
                    at, seen = there / rel.relative_to(place), len(Path(place).parts)
            return at
        return path

    # Returns: ``plan`` (a launch's, as JSON) with each place in the home it names as where that really is, for a system
    #   whose jails show no folder at another's place; the folders it sees at places of their own are given there too.
    #   (Their own files are found by their full names alone there.)
    def spelled(self, plan: dict) -> dict:
        tops = sorted({str(self.home), str(self.home.resolve())}, key=len, reverse=True)
        named = re.compile("(?:" + "|".join(map(re.escape, tops)) + r")(?P<rest>(?:[\\/][^\"':;,|<>\r\n]*)?)(?![\w.-])")

        def said(v):
            if isinstance(v, str):
                return named.sub(lambda m: str(self.real(self.home / m["rest"].lstrip("\\/"))), v)
            if isinstance(v, dict):
                return {k: said(x) for k, x in v.items()}
            return [said(x) for x in v] if isinstance(v, list) else v

        out = said(plan)
        for kind in ("ro", "rw"):
            if str(self.mine) in (out.get(kind) or ()):
                out[kind] = [*out[kind], *(str(there) for _place, there in self.over)]
        return out

    # Returns: The folders it may be given something of, as they really are.
    def places(self) -> list[Path]:
        return [self.mine.resolve(), *(p.resolve() for _place, p in self.over)]


# Returns: Whether each project has its own of what entry ``entry`` keeps in its home.
def apart(entry) -> bool:
    m = entry.manifest
    return bool(getattr(entry, "custom", False) and m.sandbox.home and m.accounts and ALL not in m.sandbox.shared_home)


# Returns: What a run of entry ``entry`` on project ``project`` ("" for none; EARLIER, for its Setup) is given of its
#   home, made; None for an entry that keeps none, or one of the catalog's own, which is given it as it is.
# Errors: OSError, ValueError: it cannot be made.
def given(entry, project: str) -> Given | None:
    if not getattr(entry, "custom", False) or not entry.manifest.sandbox.home:
        return None
    home, hidden = homes.home(entry.id), ()
    if kept := pack_kept.apart(entry):
        # (The projects' own of what its pack keeps is in there: no run sees another's.)
        anchored.folder(home, pack_kept.FOLDER, mode=0o700)
        hidden = (pack_kept.FOLDER,)
    if not apart(entry) or project == EARLIER:
        return Given(home, home, (), hidden)
    mine, over = _mine(entry, project or project_names.NONE), []
    for place in entry.manifest.sandbox.shared_home:
        over.append((PurePosixPath(place).as_posix(), anchored.folder(home, place)))
    if kept:
        own = pack_kept.folder(entry, project)
        over += [(PurePosixPath(p).as_posix(), anchored.folder(own, p)) for p in kept]
    out = []
    for place, there in sorted(over, key=lambda x: len(PurePosixPath(x[0]).parts)):
        # (Each folder on the way to one is a mount of its own too, so that no run moves it and puts a link there.)
        for up in reversed(PurePosixPath(place).parents[:-1]):
            if not any(up.is_relative_to(p) for p, _t in out):
                out.append((up.as_posix(), anchored.folder(mine, up.as_posix())))
        # (Where it is mounted: a folder, whatever an earlier run left in its place.)
        at = Given(home, mine, tuple(out)).real(home / place)
        anchored.folder(at.parent, at.name)
        out.append((place, there))
    return Given(home, mine, tuple(out))


# Returns: The folder project ``name``'s runs of entry ``entry`` see as the home, made; the first time with a copy of what
#   was kept for every project, where that can be this project's alone.
def _mine(entry, name: str) -> Path:
    if not pack_kept.NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not a project's name")
    home = homes.home(entry.id)
    beside = homes.closed(home)
    mine = beside / FOLDER / name
    if not (mine / HOME).is_dir():
        with pack_kept.alone(beside):
            if not (mine / HOME).is_dir():
                anchored.folder(beside, FOLDER, mode=0o700)
                making = f"{FOLDER}/{pack_kept.MAKING}{name}"
                anchored.remove(beside, making)
                anchored.remove(beside, f"{FOLDER}/{name}")
                at = anchored.folder(beside, making, mode=0o700)
                anchored.folder(at, HOME, mode=0o700)
                if _earlier(entry, home) and not pack_kept.only_on(entry, name):
                    pack_kept.waiting(at, True)
                else:
                    pack_kept.noted(at, *_copied(entry, at))
                file_lock.replace(at, mine)
    return mine / HOME


# Copies what was kept for every project to folder ``at`` of a project. Returns: as pack_kept.copied.
def _copied(entry, at: Path, over: bool = True) -> tuple[list[str], int]:
    return pack_kept.copied(homes.home(entry.id), "", at, HOME, whole=True, over=over, skip=(
        pack_kept.FOLDER, pack_kept.LOCK, *entry.manifest.sandbox.shared_home, *pack_kept.apart(entry)))


# Returns: The folders of project ``name`` that began with nothing of what entry ``entry``, one of the catalog's own or the
#   person's, had kept for every project, and wait for the person's word on it: [(the folder, whether it is that of the
#   folders harness.entries.pack_kept has for it)].
def _waiting(entry, name: str) -> list[tuple[Path, bool]]:
    home = homes.home(entry.id)
    if not pack_kept.NAME.fullmatch(name):
        return []
    found = [(homes.programs(home) / FOLDER / name, False)] if apart(entry) and _earlier(entry, home) else []
    found += [(home / pack_kept.FOLDER / name, True)] if pack_kept.apart(entry) else []
    return [(at, its) for at, its in found if pack_kept.waits(at)]


# Returns: Whether project ``name`` waits for the person's word so.
def waits(entry, name: str) -> bool:
    return bool(_waiting(entry, name))


# The person's yes: project ``name`` is given what entry ``entry`` had kept for every project. What it has by now stays.
def use(entry, name: str) -> None:
    for at, its_pack in _waiting(entry, name):
        if its_pack:
            pack_kept.use(entry, name)
            continue
        with pack_kept.alone(at.parents[1]):
            pack_kept.noted(at, _copied(entry, at, over=False)[0], 0)


# The person's no: project ``name`` goes on without it, and is asked no more.
def stays(entry, name: str) -> None:
    for at, _its in _waiting(entry, name):
        pack_kept.waiting(at, False)


# Makes ready what a run of entry ``entry`` on project ``project`` sees as its home, before anything of it starts.
# Returns: What the person is told of it once the run ended, a sentence each.
# Errors: as ``given``'s.
def before(entry, project: str) -> list[str]:
    if not apart(entry):
        return []
    mine = given(entry, project).mine.parent
    with pack_kept.alone(mine.parents[1]):
        said = pack_kept.told(entry, mine)
    if pack_kept.apart(entry):
        of_pack, home = pack_kept.folder(entry, project), homes.home(entry.id)
        with pack_kept.alone(home):
            said += pack_kept.told(entry, of_pack)
    return list(dict.fromkeys(said))


# Returns: [(the project's name, its folder)] of what entry ``entry`` keeps by project, "" the name of the home of one
#   that keeps none apart; with EARLIER last while there is something from before. Nothing is made.
def views(entry, home: Path) -> list[tuple[str, Path]]:
    if not apart(entry):
        return [("", home)]
    top = homes.programs(home) / FOLDER
    found = sorted(p for p in top.iterdir() if pack_kept.NAME.fullmatch(p.name) and (p / HOME).is_dir()) \
        if top.is_dir() else []
    return [*((p.name, p / HOME) for p in found), *([(EARLIER, home)] if _earlier(entry, home) else [])]


# Returns: Whether home ``home`` holds something from before its entry kept its projects apart.
def _earlier(entry, home: Path) -> bool:
    not_it = {pack_kept.FOLDER, pack_kept.LOCK, *(PurePosixPath(p).parts[0] for p in (
        *entry.manifest.sandbox.shared_home, *pack_kept.apart(entry)))}
    return home.is_dir() and any(p.name not in not_it for p in home.iterdir())


# Returns: Which of ``views`` folder ``path`` is, "" for none.
def view_of(entry, path: Path) -> str:
    home = homes.home(entry.id)
    return next((name for name, at in views(entry, home) if at == path), "") if apart(entry) else ""
