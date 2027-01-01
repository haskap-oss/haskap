# adapters/_shared/passed_on.py
# Purpose: What a run of a coding agent left in the places it keeps for all the person's projects (what it
#   remembers of the person, its skills, its apps): named in the run's outcome, in a few short lines. Those
#   are the one way on which words from a project nobody trusts reach the agent's runs on other projects.
#   * a place is looked at before and after (``around``), or as the run starts and as it ends when the run
#     writes in the place itself (``started``): another run at work meanwhile then counts too, so the words
#     are of the place as it is now, not of who wrote them;
#   * files by size and times first: only the texts of small ones are kept in between, and only those of
#     changed ones are read again.
#   Each line has no key the person's Haskap knows, and no character nobody sees.
# Used by: the coding agents' adapters that keep such a place (claude_code, gemini_cli, goose, hermes_agent,
#   jcode, openhands, qwen_code: runner.py, own_runs.py, kept.py); tests/entries/test_passed_on.py.

from __future__ import annotations

import contextlib
import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import anchored

# What is looked at: so many files of a place, so deep; the texts of files of this size, and in all.
FILES, DEEP, EACH, ALL = 5000, 24, 64 * 1024, 1024 * 1024
# What is told of a place: so many lines or names, each so long.
TOLD, LONG = 4, 160
_TIME = re.compile(r"[\d:.TZ+ -]+")


# A place whose words are ``read()``. ``where``: what it is, as the person reads it.
@dataclass(frozen=True)
class Words:

    where: str
    read: Callable[[], str]

    def look(self) -> str:
        return self.read()

    # Returns: What is new and what is gone.
    def compare(self, was: str) -> str:
        return _said(self.where, was, self.read())


# A place that is the text files in folder ``rel`` of ``top``.
@dataclass(frozen=True)
class Files:

    where: str
    top: Path
    rel: str

    def look(self) -> dict[str, tuple[tuple, str | None]]:
        out, left = {}, ALL
        for name, (size, *times) in _files(self.top, self.rel).items():
            text = _text(self.top, name) if size <= min(EACH, left) else None
            left -= size if text is not None else 0
            out[name] = ((size, *times), text)
        return out

    def compare(self, was: dict) -> str:
        before, after = [], []
        now = _files(self.top, self.rel)
        for name in sorted({*was, *now}):
            (old, text), new = was.get(name, (None, "")), now.get(name)
            if old == new:
                continue
            later = "" if new is None else _text(self.top, name) if new[0] <= EACH else None
            if None in (text, later):
                # (What was in it is not known, or is too much.)
                after.append(f"(the file {name}, which is new or changed)" if new else f"(the file {name} is gone)")
            else:
                before.append(text)
                after.append(later)
        return _said(self.where, "\n".join(before), "\n".join(after))


# A place that is things in folder ``rel`` of ``top``: ``named`` (a file, every file there) is the name of the
# one that file is of, "" for none. ``ours`` (a file): whether it is as the agent itself brought it.
@dataclass(frozen=True)
class Things:

    what: str
    top: Path
    rel: str
    named: Callable[[str, set[str]], str]
    ours: Callable[[str], bool] = lambda _rel: False

    def look(self) -> dict[str, tuple]:
        return _files(self.top, self.rel)

    def compare(self, was: dict) -> str:
        now = self.look()
        names = {*was, *now}
        changed = [f for f in sorted(names) if was.get(f) != now.get(f) and not (f in now and self.ours(f))]
        here = list(dict.fromkeys(n for f in changed if f in now and (n := self.named(f, names))))
        gone = list(dict.fromkeys(n for f in changed if f not in now and (n := self.named(f, names))
                                  and n not in here))
        return " ".join(f"{what} {self.what}, for all your projects: {_few(x, 'more', 'more')}." for what, x in
                        (("New or changed", here), ("Taken away", gone)) if x)


# By run (its entry and its working copy): the places looked at as it started, and what there is to say.
_BEFORE: dict[tuple[str, str], list] = {}
_SAID: dict[tuple[str, str], list[str]] = {}


def _key(at) -> tuple[str, str]:
    return at.entry, str(at.workspace)


# Looks at ``places`` as the run at ``at`` (own_sessions.Place) starts.
def started(at, *places) -> None:
    _SAID.pop(_key(at), None)
    _BEFORE[_key(at)] = [(p, _looked(p)) for p in places]


# What is done in here changes ``places`` for the run at ``at``.
@contextlib.contextmanager
def around(at, *places):
    before = [(p, _looked(p)) for p in places]
    yield
    _compared(at, before)


# Returns: What the run at ``at``, which is over, left for the person's other projects; "" for nothing.
def said(at) -> str:
    _compared(at, _BEFORE.pop(_key(at), ()))
    return " ".join(_SAID.pop(_key(at), ()))


def _looked(place):
    try:
        return place.look()
    except (OSError, ValueError, RecursionError):
        return None


def _compared(at, before) -> None:
    for place, was in before:
        with contextlib.suppress(OSError, ValueError, RecursionError):
            if was is not None and (words := place.compare(was)):
                _SAID.setdefault(_key(at), []).append(words)


# Returns: {path in ``top``: (size, times)} of the files in its folder ``rel``, no link followed.
def _files(top: Path, rel: str) -> dict[str, tuple]:
    out: dict[str, tuple] = {}

    def into(fd: int, at: str, deep: int) -> None:
        for name in sorted(anchored.names_at(fd)):
            if len(out) >= FILES:
                return
            # (Gone meanwhile, or a link put there.)
            with contextlib.suppress(OSError):
                st = anchored.lstat_at(fd, name)
                if stat.S_ISREG(st.st_mode):
                    out[f"{at}/{name}"] = (st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                elif stat.S_ISDIR(st.st_mode) and deep < DEEP:
                    below = anchored.descend(fd, name)
                    try:
                        into(below, f"{at}/{name}", deep + 1)
                    finally:
                        os.close(below)

    with contextlib.suppress(OSError), anchored.parent_of(top, f"{rel}/x") as (fd, _):
        into(fd, rel, 0)
    return out


def _text(top: Path, rel: str) -> str | None:
    try:
        return (anchored.read_bytes(top, rel, EACH) or b"").decode(errors="replace")
    except OSError:
        return None


# Returns: The texts in JSON value ``doc``, a line each, but for times.
def texts(doc) -> str:
    if isinstance(doc, dict | list):
        return "\n".join(t for x in (doc.values() if isinstance(doc, dict) else doc) if (t := texts(x)))
    return doc if isinstance(doc, str) and not _TIME.fullmatch(doc) else ""


# Returns: What place ``where``, which said ``before``, says now that it did not, and no longer says.
def _said(where: str, before: str, after: str) -> str:
    old, new = (dict.fromkeys(x for line in t.split("\n") if any(map(str.isalnum, x := line.strip())))
                for t in (before, after))
    more, gone = [x for x in new if x not in old], [x for x in old if x not in new]
    out = [f"{where}, for all your projects, now also says: {_few(more, 'more line', 'more lines')}."] if more else []
    if gone:
        out.append(f"{'It' if more else where + ', for all your projects,'} no longer says: "
                   f"{_few(gone, 'more line', 'more lines')}.")
    return " ".join(out)


# Returns: The first of ``lines``, each short, in quotation marks, and how many ``one`` or ``many`` there are.
def _few(lines: list[str], one: str, many: str) -> str:
    from harness.host import deliverables
    from harness.record import redaction

    hide, out = redaction.hiding(), []
    for line in lines[:TOLD]:
        # (A key is looked for before the line is cut, and before what nobody sees in it is written out.)
        line = " ".join(deliverables.visible(hide(line[:EACH])).split())
        out.append("\u201c" + (line[:LONG].rstrip() + "\u2026" if len(line) > LONG else line) + "\u201d")
    left = len(lines) - len(out)
    return "; ".join(out) + (f" and {left} {one if left == 1 else many}" if left else "")
