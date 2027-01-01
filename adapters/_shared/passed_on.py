# adapters/_shared/passed_on.py
# Purpose: What a run of a coding agent left in the places it keeps for all the person's projects (what it
#   remembers of the person, its skills, its apps): named in the run's outcome, in a few short lines. Those
#   are the one way on which words from a project nobody trusts reach the agent's runs on other projects.
#   * a place is looked at before and after (``around``), or as the run starts and as it ends when the run
#     writes in the place itself (``started``): another run at work meanwhile then counts too, so the words
#     are of the place as it is now, not of who wrote them;
#   * files by size and times first: only the texts of small ones are kept in between, and only those of
#     changed ones are read again;
#   * what is not looked at, or cannot be read, is said to be so: a run may have put something before it.
#   Each line has no key the person's Haskap knows, no character nobody sees, and no quotation mark like the
#   ones it is told in: what a run wrote never reads as Haskap's own words.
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
# What is told of a place: so many lines or names, each so long; of what acts by itself (a job, a skill) more.
TOLD, LONG = 4, 160
ACTS, LONGER = 8, 240
_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d[\d:.Z+-]*")
# Every mark that could pass for one of those a line is told in.
_MARKS = re.compile("[\u201c-\u201f\u2033\u2036\u275d\u275e\u301d-\u301f\uff02]")


# A place whose words are ``read()``: a text, each line of it told for itself, or {what one of its things says in
# full: how the person is told it}. ``where``: what it is, as the person reads it. ``acts``: it does something by itself.
@dataclass(frozen=True)
class Words:

    where: str
    read: Callable[[], str | dict[str, str]]
    acts: bool = False

    def look(self) -> dict[str, str]:
        got = self.read()
        return got if isinstance(got, dict) else _lines(got)

    # Returns: What is new and what is gone.
    def compare(self, was: dict[str, str]) -> str:
        return _said(self.where, was, self.look(), *((ACTS, LONGER) if self.acts else (TOLD, LONG)))


# A place that is the text files in folder ``rel`` of ``top``.
@dataclass(frozen=True)
class Files:

    where: str
    top: Path
    rel: str

    def look(self) -> dict[str, tuple[tuple, str | None]]:
        out, left = {}, ALL
        for name, is_now in _files(self.top, self.rel)[0].items():
            text, left = _read(self.top, name, is_now, left)
            out[name] = (is_now, text)
        return out

    def compare(self, was: dict) -> str:
        before, after, left = {}, {}, ALL
        now, more = _files(self.top, self.rel)
        # (Where not all is looked at, one that is not seen now need not be gone.)
        for name in sorted({*(() if more else was), *now}):
            (old, text), new = was.get(name, (None, "")), now.get(name)
            if old == new:
                continue
            later, left = ("", left) if new is None else _read(self.top, name, new, left)
            if None not in (text, later):
                before |= _lines(text)
                after |= _lines(later)
                continue
            # (What was in it is not known, or is too much.)
            line = f"(the file {name} is gone)" if new is None else f"(the file {name}, which is new or changed)" \
                if new[0] == "file" else f"({name}, which is new or changed and no file)"
            after[line] = line
        return " ".join(x for x in (_said(self.where, before, after, TOLD, LONG), _unseen(self.where, more)) if x)


# A place that is things in folder ``rel`` of ``top``: ``named`` (a file, every file there) is the name of the
# one that file is of, "" for none. ``ours`` (a file, its size): whether it is as the agent itself brought it.
@dataclass(frozen=True)
class Things:

    what: str
    top: Path
    rel: str
    named: Callable[[str, set[str]], str]
    ours: Callable[[str, int], bool] = lambda _rel, _size: False

    @property
    def where(self) -> str:
        return f"The {self.what}"

    def look(self) -> dict[str, tuple]:
        return _files(self.top, self.rel)[0]

    def compare(self, was: dict) -> str:
        now, more = _files(self.top, self.rel)
        names = {*(() if more else was), *now}
        changed = [f for f in sorted(names) if was.get(f) != now.get(f)
                   and not (f in now and now[f][0] == "file" and self.ours(f, now[f][1]))]
        here = list(dict.fromkeys(n for f in changed if f in now and (n := self.named(f, names))))
        gone = list(dict.fromkeys(n for f in changed if f not in now and (n := self.named(f, names))
                                  and n not in here))
        return " ".join(x for x in (
            *(f"{what} {self.what}, for all your projects: {_few(x, 'more', 'more', ACTS, LONG // 2)}." for what, x in
              (("New or changed", here), ("Taken away", gone)) if x), _unseen(self.where, more)) if x)


def _unseen(where: str, more: bool) -> str:
    return f"{where}, for all your projects: more is there than Haskap looks at, so other changes may not be named here." \
        if more else ""


# By run (_key): the places looked at as it started, and what there is to say.
_BEFORE: dict[tuple, list] = {}
_SAID: dict[tuple, list[str]] = {}


# Returns: What run ``at`` (own_sessions.Place) is known by. (Two of an agent's may be at work in one working copy.)
def _key(at) -> tuple:
    return at.entry, str(at.workspace), at.run


# Looks at ``places`` as the run at ``at`` starts.
def started(at, *places) -> None:
    _SAID.pop(_key(at), None)
    _BEFORE[_key(at)] = [(p, _looked(p)) for p in places]


# What is done in here changes ``places`` for the run at ``at``. No error of looking at them gets out.
@contextlib.contextmanager
def around(at, *places):
    before = [(p, _looked(p)) for p in places]
    yield
    _compared(at, before)


# Returns: What the run at ``at``, which is over, left for the person's other projects; "" for nothing.
def said(at) -> str:
    _compared(at, _BEFORE.pop(_key(at), ()))
    return " ".join(dict.fromkeys(_SAID.pop(_key(at), ())))


def _looked(place):
    try:
        return place.look()
    except Exception:  # noqa: BLE001 - whatever a run left there, the agent works on
        return None


def _compared(at, before) -> None:
    for place, was in before:
        words = None
        if was is not None:
            with contextlib.suppress(Exception):
                words = place.compare(was)
        if words is None:
            words = f"{place.where}, for all your projects: Haskap could not read it, so what changed there is not named here."
        if words:
            _SAID.setdefault(_key(at), []).append(words)


# Returns: ({path in ``top``: ("file", size, times), or ("link" or "other", times)} of what is in its folder ``rel``,
#   no link followed; whether more is there than that).
def _files(top: Path, rel: str) -> tuple[dict[str, tuple], bool]:
    out: dict[str, tuple] = {}
    more = False

    def into(fd: int, at: str, deep: int) -> None:
        nonlocal more
        for name in sorted(anchored.names_at(fd)):
            if len(out) >= FILES:
                more = True
                return
            try:
                st = anchored.lstat_at(fd, name)
                if stat.S_ISREG(st.st_mode):
                    out[f"{at}/{name}"] = ("file", st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                elif not stat.S_ISDIR(st.st_mode):
                    out[f"{at}/{name}"] = ("link" if stat.S_ISLNK(st.st_mode) else "other", st.st_mtime_ns, st.st_ctime_ns)
                elif deep >= DEEP:
                    more = True
                else:
                    below = anchored.descend(fd, name)
                    try:
                        into(below, f"{at}/{name}", deep + 1)
                    finally:
                        os.close(below)
            except FileNotFoundError:
                continue        # (Gone meanwhile.)
            except OSError:
                more = True

    try:
        with anchored.parent_of(top, f"{rel}/x") as (fd, _):
            into(fd, rel, 0)
    except FileNotFoundError:
        pass
    except OSError:
        more = True
    return out, more


# Returns: (the text of ``rel`` of ``top``, which ``_files`` says is ``is_now``, None when it is none or too much; how
#   much may still be read when ``left`` was).
def _read(top: Path, rel: str, is_now: tuple, left: int) -> tuple[str | None, int]:
    if is_now[0] != "file" or is_now[1] > min(EACH, left):
        return None, left
    try:
        got = anchored.read_bytes(top, rel, EACH) or b""
    except OSError:
        return None, left
    return got.decode(errors="replace"), left - len(got)


# Returns: What is in JSON value ``doc``, a line for each thing, with what it is under, but for times.
def texts(doc, under: str = "") -> str:
    if isinstance(doc, dict | list):
        pairs = doc.items() if isinstance(doc, dict) else ((None, x) for x in doc)
        return "\n".join(t for k, x in pairs if (t := texts(x, " > ".join(
            " ".join(str(n).split()) for n in (under, k) if n not in ("", None))))) \
            or (under if under and not doc else "")
    if doc is None or isinstance(doc, str) and _TIME.fullmatch(doc):
        return ""
    said = doc if isinstance(doc, str) else str(doc).lower() if isinstance(doc, bool) else str(doc)
    return "\n".join(f"{under}: {line}" if under else line for x in said.split("\n") if (line := x.strip()))


def _lines(text: str) -> dict[str, str]:
    return {x: x for line in text.split("\n") if any(map(str.isalnum, x := line.strip()))}


# Returns: What place ``where``, which said ``before``, says now that it did not, and no longer says.
def _said(where: str, before: dict[str, str], after: dict[str, str], most: int, long: int) -> str:
    more, gone = [x for k, x in after.items() if k not in before], [x for k, x in before.items() if k not in after]
    out = [f"{where}, for all your projects, now also says: {_few(more, 'more line', 'more lines', most, long)}."] \
        if more else []
    if gone:
        out.append(f"{'It' if more else where + ', for all your projects,'} no longer says: "
                   f"{_few(gone, 'more line', 'more lines', TOLD, LONG)}.")
    return " ".join(out)


# Returns: The first ``most`` of ``lines``, each at most ``long``, in quotation marks, and how many ``one`` or ``many`` there
#   are.
def _few(lines: list[str], one: str, many: str, most: int, long: int) -> str:
    from harness.host import deliverables
    from harness.record import redaction

    hide, out = redaction.hiding(), []
    for line in lines[:most]:
        # (A key is looked for before the line is cut, and before what nobody sees in it is written out.)
        line = _MARKS.sub('"', " ".join(deliverables.visible(hide(line[:EACH])).split()))
        out.append("\u201c" + (line[:long].rstrip() + "\u2026" if len(line) > long else line) + "\u201d")
    left = len(lines) - len(out)
    return "; ".join(out) + (f" and {left} {one if left == 1 else many}" if left else "")
