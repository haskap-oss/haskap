# adapters/_shared/project_home.py
# Purpose: What an entry keeps for a project between its runs (its state to go on from), under the project's own name in
#   the home Haskap keeps for it (harness.entries.pack_kept; the adapter's kept_by_project.py names the folder), so the
#   next run on the same project finds it, in whatever working copy it works, and no run on another does.
#   Where its program works in that folder itself, each run has one of its own there, named by when it began ("turn"),
#   held by a lock its jail cannot reach until the run is over: a later run goes on in the last one that has work in it
#   (``turn``), never while another run uses it. The ones before a turn are taken away only once the run in it completed
#   and put work there that was not in it as the run began, so one that fails or does nothing takes nothing away. Two
#   runs at once on one project are so never in one folder. Where it keeps only a few files, a run has copies, and the adapter puts them back.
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
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from harness.runtime import anchored, file_lock

TURN = re.compile(r"\d{8}-\d{6}")
# Haskap's note beside a turn of whether there is work in it, once its run ended.
WORKED = ".work"
# A folder of an earlier version's, named by a working copy.
_BY_COPY = re.compile(r"[0-9a-f]{16}")
# The most of one file of its own that an item's text shows, in bytes, and how many names of files.
SHOWN, NAMES = 64 << 10, 200


# What an adapter says of a turn of its own. ``holds``: the folder in it that a later run goes on from. ``only_data`` takes
#   out of a turn what a later run is not to have of it, and raises OSError where what is left is not what its program
#   leaves. ``work``: what work of runs is in it that a later one can go on from, more than what each run begins with; it
#   takes nothing away, and reads what it looks at by Look.
@dataclass(frozen=True)
class Kind:
    holds: str
    only_data: Callable[[Path], None]
    work: Callable[[Path], Work]


# The work in a turn: how much there is of each thing its program names; ``whole``: all of it was looked at.
@dataclass(frozen=True)
class Work:
    items: dict[str, int] = field(default_factory=dict)
    whole: bool = True

    # (What is too much to be looked at is work.)
    def __bool__(self) -> bool:
        return bool(self.items) or not self.whole

    # Returns: Whether there is surely something here that was not there when it was ``had``.
    def is_more_than(self, had: Work) -> bool:
        return had.whole and any(n > had.items.get(k, 0) for k, n in self.items.items())


# Looks at what runs left in folder ``root``, in Haskap's own process: no more than ``names`` names, ``size`` bytes and
#   ``lines`` lines of it in all, no link gone through, and no file that has another name too.
class Look:

    def __init__(self, root: Path, names: int, size: int, lines: int = 0) -> None:
        self.root, self.names, self.size, self.rows = root, names, size, lines
        self.whole = True

    # (What nobody may look at, as where a run took the rights to it away, was not looked at; what is gone, or a link, is nothing.)
    def _missed(self, exc: OSError) -> None:
        if not isinstance(exc, FileNotFoundError | anchored.UnsafePath):
            self.whole = False

    # Returns: The names in folder ``at``; none of one that cannot be looked at.
    def names_in(self, at: str) -> list[str]:
        try:
            return anchored.names_in(self.root, at)
        except OSError as exc:
            self._missed(exc)
            return []

    # Returns: (the place, the size) of each file in folder ``at``, and in those in it, ``deep`` of them in one another.
    def files(self, at: str, deep: int) -> Iterator[tuple[str, int]]:
        todo = [(at, deep)]
        while todo:
            where, deep = todo.pop()
            for name in self.names_in(where):
                if self.names <= 0:
                    self.whole = False
                    return
                self.names -= 1
                rel = f"{where}/{name}"
                try:
                    with anchored.parent_of(self.root, rel) as (d, last):
                        st = anchored.lstat_at(d, last)
                except OSError as exc:
                    self._missed(exc)
                    continue
                if stat.S_ISDIR(st.st_mode):
                    if deep:
                        todo.append((rel, deep - 1))
                    else:
                        self.whole = False
                elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                    yield rel, st.st_size

    # Returns: The first ``most`` bytes of file ``rel`` (all for None); none of one that cannot be read, or that is too much.
    def read(self, rel: str, most: int | None = None) -> bytes:
        try:
            with anchored.opened(self.root, rel) as f:
                st = os.fstat(f.fileno())
                want = st.st_size if most is None else min(most, st.st_size)
                if st.st_nlink != 1:
                    return b""
                if want > self.size:
                    self.whole = False
                    return b""
                self.size -= want
                return f.read(want)
        except OSError as exc:
            self._missed(exc)
            return b""

    # Returns: Each line of ``data`` with ``word`` in it.
    def lines(self, data: bytes, word: bytes) -> Iterator[bytes]:
        end = 0
        while (at := data.find(word, end)) >= 0:
            if self.rows <= 0:
                self.whole = False
                return
            self.rows -= 1
            start = data.rfind(b"\n", end, at) + 1 or end
            end = data.find(b"\n", at)
            end = len(data) if end < 0 else end
            yield data[start:end]


# One turn a run holds: its lock's descriptor, the folder it is in, its kind (None: every turn there stays), the work that was
#   in it as the run began, and whether the run completed.
@dataclass
class _Held:
    fd: int
    place: Path
    name: str
    kind: Kind | None = None
    had: Work = field(default_factory=Work)
    completed: bool = False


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


# Returns: A new turn in ``place``, which ``ctx``'s run holds.
def new(ctx, place: Path, kind: Kind | None = None) -> Path:
    from harness.entries import homes, pack_kept

    at = datetime.now(UTC)
    with pack_kept.alone(homes.home(ctx.entry.id)):
        while os.path.lexists(place / (name := at.strftime("%Y%m%d-%H%M%S"))):
            at += timedelta(seconds=1)
        made = anchored.folder(place, name, mode=0o700)
        _hold(ctx, place, name, kind)
    return made


# Returns: The last turn in ``place`` (or the one called ``name``), which ``ctx``'s run holds now; None when there is none.
# Errors: InUse while another run uses it.
def last(ctx, place: Path, name: str = "", kind: Kind | None = None) -> Path | None:
    from harness.entries import homes, pack_kept

    with pack_kept.alone(homes.home(ctx.entry.id)):
        found = [n for n in turns(place) if not name or n == name]
        if not found:
            return None
        if not _hold(ctx, place, found[-1], kind):
            raise InUse(f"another run of {ctx.entry.manifest.name} on this project is using what it kept: run this "
                        "again when that one ends")
    if found[-1] not in turns(place):       # (A run that ended has just taken it away.)
        _let_go(ctx, place, found[-1])
        return None
    return place / found[-1]


# Returns: (the turn ``ctx``'s run works in; whether it goes on from what an earlier one left there). ``resume``: it goes on
#   in the last one with work in it, or else in the last one its program left as it does; ``must``: the task asks for
#   that itself. Where it does not and there is none, or another run uses that one, this run begins anew, beside it.
#   ``stopped``: (the turn of a run stopped in this same working copy, where its work still is; that work): with some in it
#   it is the last one, and it is gone on with also where no other is.
# Errors: where it must and cannot: InUse, or ValueError saying that there is nothing to go on from.
def turn(ctx, place: Path, kind: Kind, *, resume: bool, must: bool, stopped: tuple[str, Work] = ("", Work())
         ) -> tuple[Path, bool]:
    found = turns(place, kind.holds)[::-1] if resume else []
    # (Sorted once more, each part still newest first.)
    found.sort(key=lambda n: not _worked(kind, place, n))
    if resume and stopped[0]:
        found = [n for n in found if n != stopped[0]]
        found.insert(0 if stopped[1] else len(found), stopped[0])
    for name in found:
        try:
            at = last(ctx, place, name, kind)
        except InUse:
            if must:
                raise
            break
        if at is None:
            continue
        try:
            kind.only_data(at)
            had = _work(kind, at)
            if name == stopped[0]:
                had = Work({**had.items, **stopped[1].items}, had.whole and stopped[1].whole)
            for one in _HELD[str(ctx.scratch)]:
                if (one.place, one.name) == (place, name):
                    one.had = had
            return at, True
        except OSError:
            _let_go(ctx, place, name)
    if must:
        raise ValueError(f"resume: on, but {ctx.entry.manifest.name} has nothing of this project to go on from")
    return new(ctx, place, kind), False


# Returns: The work in turn ``at``. (What cannot be looked at may be some.)
def _work(kind: Kind, at: Path) -> Work:
    try:
        return kind.work(at)
    except OSError:
        return Work(whole=False)


# Returns: Whether work is in turn ``name`` of ``place``: as it was found when the last run in it ended, else looked at now.
def _worked(kind: Kind, place: Path, name: str) -> bool:
    try:
        said = anchored.read_bytes(place, f"{name}{WORKED}", 4)
    except OSError:
        said = None
    return said == b"yes" if said in (b"yes", b"no") else bool(_work(kind, place / name))


# Returns: Whether ``ctx``'s run holds turn ``name`` of ``place`` now: nobody else did.
def _hold(ctx, place: Path, name: str, kind: Kind | None) -> bool:
    fd = _free(place, name)
    if fd is not None:
        anchored.remove(place, f"{name}{WORKED}")
        _HELD.setdefault(str(ctx.scratch), []).append(_Held(fd, place, name, kind))
    return fd is not None


# Lets go of turn ``name`` of ``place``, which ``ctx``'s run holds and will not work in.
def _let_go(ctx, place: Path, name: str) -> None:
    mine = _HELD.get(str(ctx.scratch), [])
    for one in [h for h in mine if (h.place, h.name) == (place, name)]:
        mine.remove(one)
        os.close(one.fd)


# Returns: A descriptor with the lock of turn ``name``, None while a run has it.
def _free(place: Path, name: str) -> int | None:
    fd = anchored.lock_file(place, f"{name}.lock")
    try:
        file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


# ``ctx``'s run completed (its adapter says so as it reads how it ended).
def completed(ctx) -> None:
    for one in _HELD.get(str(ctx.scratch), []):
        one.completed = True


# Lets go of what ``ctx``'s run held, once it is over however it ended (Runner.ended). A turn with nothing in it is taken
#   away. The turns before it that no run uses are only where the run completed, and there is more work in it than as the
#   run began. (None of the entry's other runs waits for this: what a run left may be much.)
def ended(ctx) -> None:
    for one in _HELD.pop(str(ctx.scratch), []):
        try:
            if _empty(one):
                anchored.remove(one.place, one.name)
            elif one.kind is not None:
                now = _work(one.kind, one.place / one.name)
                anchored.put_bytes(one.place, f"{one.name}{WORKED}", b"yes" if now else b"no", mode=0o600)
                if one.completed and now.is_more_than(one.had):
                    for name in turns(one.place):
                        if name < one.name:
                            _forget(one.place, name)
        finally:
            os.close(one.fd)        # (Which releases its lock.)


# Returns: Whether the turn holds nothing, or only the empty folder its adapter made for its program.
def _empty(one: _Held) -> bool:
    from harness.entries import pack_kept

    found = pack_kept.names(one.place, one.name)
    return not found or one.kind is not None and found == [one.kind.holds] \
        and stat.S_ISDIR(os.lstat(one.place / one.name / one.kind.holds).st_mode) \
        and not anchored.names_in(one.place, f"{one.name}/{one.kind.holds}")


# Takes away turn ``name`` of ``place`` and its lock, unless a run uses it. Returns: whether it did.
def _forget(place: Path, name: str) -> bool:
    fd = _free(place, name)
    if fd is None:
        return False
    try:
        anchored.remove(place, name)
    finally:
        os.close(fd)
    for end in (WORKED, ".lock"):
        with contextlib.suppress(OSError):
            anchored.remove(place, f"{name}{end}")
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
