# adapters/_shared/project_home.py
# Purpose: What an entry keeps for a project between its runs (its state to go on from), under the project's own name in
#   the home Haskap keeps for it (harness.entries.pack_kept; the adapter's kept_by_project.py names the folder), so the
#   next run on the same project finds it, in whatever working copy it works, and no run on another does.
#   Where its program works in that folder itself, each run has one of its own there, named by when it began ("turn"),
#   held by a lock its jail cannot reach until the run is over: a later run goes on in the last one (``last``), never
#   while another run uses it, and the ones before it are taken away once it has made its own. Two runs at once on one
#   project are so never in one folder. Where it keeps only a few files, a run has copies, and the adapter puts them back.
#   What is kept was written by earlier runs: each adapter takes from it only what its program reads as data (its own
#   kept_by_project.py or runner), before anything of the run starts.
#   Earlier versions named those folders by the run's working copy, a new one for each run, so nothing was found again:
#   they may hold work of the person's, are given to no run, and its Setup lists them with their size and Forget (Shown).
# Used by: the runners of adapters/bernstein_adapter, adapters/ralph_orchestrator_adapter, adapters/gascity_adapter,
#   adapters/mutmut_adapter and adapters/shinka_evolve_adapter; tests/entries/test_kept_by_name.py.

from __future__ import annotations

import contextlib
import os
import re
import stat
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from harness.runtime import anchored, file_lock

TURN = re.compile(r"\d{8}-\d{6}")
# A folder of an earlier version's, named by a working copy.
_BY_COPY = re.compile(r"[0-9a-f]{16}")
# The most of one file of its own that an item's text shows, in bytes, and how many names of files.
SHOWN, NAMES = 64 << 10, 200


# One turn a run holds: its lock's descriptor, the folder it is in, and what is in one that a later run can go on from.
@dataclass
class _Held:
    fd: int
    place: Path
    name: str
    holds: str
    only_last: bool


# What each run now going on holds, by its private folder.
_HELD: dict[str, list[_Held]] = {}


# The run that used it last is still going on.
class InUse(ValueError):
    pass


# Returns: The folder ``rel`` that ``ctx``'s entry keeps for its project, made.
# Errors: ValueError when it cannot be made.
def folder(ctx, rel: str) -> Path:
    from harness.entries import pack_kept

    try:
        # (A jail writes below it: a link in its place is replaced by a folder.)
        return anchored.folder(pack_kept.folder(ctx.entry, ctx.project), rel, mode=0o700, always=True)
    except OSError as exc:
        raise ValueError(f"what {ctx.entry.manifest.name} keeps for this project cannot be read: {exc}") from exc


# Returns: The turns in ``place``, oldest first; ``holds``: those alone with a folder of that name in them.
def turns(place: Path, holds: str = "") -> list[str]:
    from harness.entries import pack_kept

    def ours(name: str) -> bool:
        try:
            return TURN.fullmatch(name) is not None and all(
                stat.S_ISDIR(os.lstat(p).st_mode) for p in (place / name, place / name / holds))
        except OSError:
            return False

    return sorted(n for n in pack_kept.names(place.parent, place.name) if ours(n))


# Returns: A new turn in ``place``, which ``ctx``'s run holds. ``holds``: the folder in it that a later run can go on
#   from, once it is there; ``only_last``: the turns before it are then taken away.
def new(ctx, place: Path, holds: str = "", only_last: bool = True) -> Path:
    from harness.entries import homes, pack_kept

    at = datetime.now(UTC)
    with pack_kept.alone(homes.home(ctx.entry.id)):
        while os.path.lexists(place / (name := at.strftime("%Y%m%d-%H%M%S"))):
            at += timedelta(seconds=1)
        made = anchored.folder(place, name, mode=0o700)
        _hold(ctx, place, name, holds, only_last)
    return made


# Returns: The last turn in ``place`` that holds ``holds`` (or the one called ``name``), which ``ctx``'s run holds now;
#   None when there is none.
# Errors: InUse while another run uses it.
def last(ctx, place: Path, holds: str = "", name: str = "", only_last: bool = True) -> Path | None:
    from harness.entries import homes, pack_kept

    with pack_kept.alone(homes.home(ctx.entry.id)):
        found = [n for n in turns(place, holds) if not name or n == name]
        if not found:
            return None
        if not _hold(ctx, place, found[-1], holds, only_last):
            raise InUse(f"another run of {ctx.entry.manifest.name} on this project is using what it kept: run this "
                        "again when that one ends")
    return place / found[-1]


# Returns: (the turn ``ctx``'s run works in; whether it goes on from what ``holds`` names there). ``resume``: it goes on in
#   the last one, if there is one; ``must``: the task asks for that itself. Where it does not and another run uses the
#   last one, this run begins anew, beside it. ``only_data`` takes out of that turn what a run is not to have of it; where
#   it raises OSError (what was left is not what its program leaves), this run begins anew too.
# Errors: InUse where it must and cannot.
def turn(ctx, place: Path, holds: str, only_data, *, resume: bool, must: bool) -> tuple[Path, bool]:
    try:
        found = last(ctx, place, holds) if resume else None
        if found is not None:
            only_data(found)
            return found, True
    except InUse:
        if must:
            raise
    except OSError:
        pass
    return new(ctx, place, holds), False


# Returns: Whether ``ctx``'s run holds turn ``name`` of ``place`` now: nobody else did.
def _hold(ctx, place: Path, name: str, holds: str, only_last: bool) -> bool:
    fd = _free(place, name)
    if fd is not None:
        _HELD.setdefault(str(ctx.scratch), []).append(_Held(fd, place, name, holds, only_last))
    return fd is not None


# Returns: A descriptor with the lock of turn ``name``, None while a run has it.
def _free(place: Path, name: str) -> int | None:
    fd = anchored.lock_file(place, f"{name}.lock")
    try:
        file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


# Lets go of what ``ctx``'s run held, once it is over however it ended (Runner.ended): a turn it left empty is taken
#   away, and where it left something to go on from, the turns before it that no run uses are (``only_last``).
def ended(ctx) -> None:
    from harness.entries import homes, pack_kept

    for one in _HELD.pop(str(ctx.scratch), []):
        try:
            with pack_kept.alone(homes.home(ctx.entry.id)):
                if not pack_kept.names(one.place, one.name):
                    anchored.remove(one.place, one.name)
                elif one.only_last and one.name in turns(one.place, one.holds):
                    for name in turns(one.place):
                        if name < one.name:
                            _forget(one.place, name)
        finally:
            os.close(one.fd)        # (Which releases its lock.)


# Takes away turn ``name`` of ``place`` and its lock, unless a run uses it. Returns: whether it did.
def _forget(place: Path, name: str) -> bool:
    fd = _free(place, name)
    if fd is None:
        return False
    try:
        anchored.remove(place, name)
    finally:
        os.close(fd)
    with contextlib.suppress(OSError):
        anchored.remove(place, f"{name}.lock")
    return True


# What an entry's Setup shows of it (harness.entries.setup: home_items, home_item_text, home_forget): each project's, as
#   one thing, and what earlier versions kept by working copy. ``kept``: the folder each project has; ``before``: the one
#   of the home with those of earlier versions; ``texts``: the files of its last turn a person reads, shown with it.
class Shown:

    def __init__(self, kept: str, before: str, texts: tuple[str, ...] = ()) -> None:
        self.kept, self.before, self.texts = kept, before, texts

    # (Its Markdown files are its program's, listed with the project they belong to: none is listed by itself.)
    def listing(self, _home: Path) -> dict:
        return {}

    def _places(self, home: Path) -> dict[str, str]:
        from harness.entries import pack_kept

        mine = {f"project:{n}": f"{pack_kept.FOLDER}/{n}/{self.kept}" for n in sorted(pack_kept.names(home, pack_kept.FOLDER))
                if pack_kept.NAME.fullmatch(n) and pack_kept.names(home, f"{pack_kept.FOLDER}/{n}/{self.kept}")}
        old = {f"before:{n}": f"{self.before}/{n}" for n in sorted(pack_kept.names(home, self.before))
               if _BY_COPY.fullmatch(n)}
        return {**mine, **old}

    def items(self, home: Path) -> list[dict]:
        from harness.entries import project_names
        from harness.platform import native
        from harness.ui.words import tr

        out, places = [], self._places(home)
        names = [i.partition(":")[2] for i in places if i.startswith("project:")]
        olds = [i for i in places if i.startswith("before:")]
        for item, rel in places.items():
            kind, _, name = item.partition(":")
            size, changed = native.part("sizes").files(home / rel)
            short, _, mark = name.rpartition("-")
            # (Two projects whose folders have one name are told apart by the start of their mark.)
            same = sum(n.rpartition("-")[0] == short for n in names) > 1
            shown = tr("What an earlier version left ({number})", number=olds.index(item) + 1) if kind == "before" \
                else tr("Runs on no project") if name == project_names.NONE \
                else tr("Project {name}", name=f"{short} ({mark[:6]})" if same else short)
            out.append({"kind": "other", "id": item, "name": shown, "size": size, "changed": changed, "needs_idle": True,
                        "detail": tr("put aside, not used") if kind == "before" else ""})
        return out

    def _place(self, home: Path, item: str) -> str:
        from harness.ui.words import tr

        rel = self._places(home).get(item)
        if rel is None:
            raise ValueError(tr("It keeps no such thing now."))
        return rel

    def text(self, home: Path, item: str) -> str:
        from harness.ui.words import tr

        rel, old = self._place(home, item), item.startswith("before:")
        said = [tr("An earlier version kept this for the working copy of one run. No run uses it any more, and it may "
                   "hold work of yours. It is in {folder}: look there before you forget it.", folder=str(home / rel))
                if old else
                tr("Later runs on this project can go on from this. Earlier runs on it wrote it. It is in {folder}.",
                   folder=str(home / rel))]
        found = turns(home / rel)
        top = f"{rel}/{found[-1]}" if found and not old else rel
        for name in self.texts:
            with contextlib.suppress(OSError):
                if data := anchored.read_bytes(home, f"{top}/{name}", SHOWN):
                    said.append(data.decode("utf-8", "replace").strip())
        names, more = [], False
        for at, folders, files in os.walk(home / top):
            folders[:] = sorted(f for f in folders if f != ".git")
            names += [Path(at, f).relative_to(home / top).as_posix() for f in sorted(files)]
            if more := len(names) > NAMES:
                break
        said.append("\n".join("- `" + "".join(c if c.isprintable() and c != "`" else "?" for c in n) + "`"
                              for n in names[:NAMES]))
        return "\n\n".join([*said, *([tr("And more.")] if more else [])])

    def forget(self, home: Path, item: str) -> None:
        from harness.entries import pack_kept

        rel = self._place(home, item)
        with pack_kept.alone(home):
            anchored.remove(home, rel)
