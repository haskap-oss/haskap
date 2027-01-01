# adapters/goose_adapter/taken.py
# Purpose: What a scheduled run of goose's is given of its project's data: a view of its own (``given``), so that what
#   Haskap read and the person agreed to is what goose then does, whatever another run on the project writes meanwhile.
#   In it are copies of the list of jobs and of every file its jobs name, made of the very bytes that were read; all
#   else of the data stands there as a link to where it is, seen by the run as ever. goose alone is pointed at it
#   (GOOSE_PATH_ROOT): the run's commands find the data where they always do, but for what the copies themselves name.
#   Once the run ended, what goose or its job wrote in the view goes back to the project's data (``back``): each job and
#   each file that changed, no other, so a change made meanwhile elsewhere stays.
# Used by: adapters/goose_adapter/kept.py (take), runner.py; tests/entries/test_goose_own_runs.py, test_goose_job_files.py.

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import stat
from pathlib import Path
from typing import NamedTuple

from adapters.goose_adapter import recipes
from harness.runtime import anchored

# The view in the run's scratch: the project's own data folder in ``root``, and goose's folders as it looks for them under
# its GOOSE_PATH_ROOT.
VIEW, ROOT = "goose-job", "root"
# How many files are looked at to tell whether a folder that is a link in the view changed.
SEEN = 5000
# What is added to a file's name to keep the job's change beside it, when the project's changed meanwhile.
KEPT = ".goose-job-kept"


# Makes the view in ``scratch`` of data folder ``data``, goose's in the project's own: its jobs ``jobs``, and ``files``
#   ({where it is in the project's own data folder: its text, None for one that is not there}); a recipe names no model in
#   its copy. ``config``, ``state`` and ``agents``: goose's own folders of the run. ``schedule``: the list's name.
#   The view's folder VIEW in ``scratch`` is given to goose as its GOOSE_PATH_ROOT.
# Returns: What was put there, by which ``back`` tells what changed: kept where no run reaches it (kept.take).
def given(scratch: Path, data: Path, jobs: list, files: dict[str, str | None], *, config: Path, state: Path, agents: Path,
          schedule: str) -> dict:
    view, theirs, goose = Path(scratch) / VIEW, Path(data).parent, Path(data).name
    anchored.remove(scratch, VIEW)
    root = anchored.folder(scratch, f"{VIEW}/{ROOT}", mode=0o700)
    there, here = _spelled(recipes.roots(data), r"\$\{XDG_DATA_HOME\}|\$XDG_DATA_HOME"), str(root)
    sources = {recipes.where(str(j.get("source") or ""), data) for j in jobs if isinstance(j, dict)}
    folders = {goose, *(str(p) for f in files for p in Path(f).parents if str(p) != ".")}
    live = {f for f, text in files.items() if text is not None and recipes.live_db(theirs, f)}
    live |= {f"{f}{x}" for f in live for x in ("-wal", "-shm", "-journal")}
    # "files": of each file copied, a digest of its copy; "was": its text in the project, before a recipe's model was
    # taken out and the view's places were put in; "links": what stood at each place that is a link in the view.
    put = {"scratch": str(scratch), "jobs": jobs, "files": {}, "was": {}, "links": {}}

    # What stands in folder ``rel`` ("" for the top one): a copy of each of ``files``, a folder on the way to one, or a link.
    def laid(rel: str) -> None:
        with anchored.parent_of(theirs, f"{rel}/x" if rel else "x") as (held, _):
            found = {n: anchored.lstat_at(held, n).st_mode for n in anchored.names_at(held)}
        for name, mode in sorted(found.items()):
            at = f"{rel}/{name}" if rel else name
            if at == f"{goose}/{schedule}":
                continue
            if at in folders and stat.S_ISDIR(mode):
                anchored.folder(root, at, mode=0o700)
                laid(at)
            elif files.get(at) is not None and stat.S_ISREG(mode) and at not in live:
                text = files[at]
                # (A file that is no text is as it is, whatever its bytes spell.)
                if "\0" not in text:
                    text = there.sub(lambda _m: here, text)
                if at in sources:
                    text = recipes.without_model(at, text)
                put["files"][at] = recipes.part(text)
                put["was"][at] = files[at]
                anchored.put_bytes(root, at, text.encode("utf-8", "surrogateescape"), mode=stat.S_IMODE(mode) & 0o777)
            else:
                # (A live SQLite database too: it cannot be copied whole, so the job is pointed at the real one.)
                put["links"][at] = standing(theirs, at)
                with anchored.own_way(root, at) as (held, last):
                    anchored.symlink_at(held, last, str(theirs / at))

    laid("")
    anchored.put_bytes(root, f"{goose}/{schedule}", json.dumps(_told(jobs, there, here), indent=2).encode(), mode=0o600)
    for name, where in {"data": root / goose, "config": config, "state": state, ".agents": agents}.items():
        os.symlink(where, view / name)
    return put


# Returns: What stands at ``rel`` of ``root``, as a digest that is another once anything of it changed (of a folder, all
#   that is in it); "" for nothing, and None where that cannot be told (more than SEEN files, or a folder no longer there).
def standing(root: Path, rel: str) -> str | None:
    said, left = hashlib.sha256(), [SEEN]

    def one(at: str, st: os.stat_result) -> None:
        left[0] -= 1
        if left[0] < 0:
            raise ValueError(rel)
        said.update(f"{at}\0{st.st_mode}\0{st.st_ino}\0".encode("utf-8", "surrogateescape"))
        if stat.S_ISDIR(st.st_mode):
            with anchored.parent_of(root, f"{at}/x") as (held, _):
                for name in sorted(anchored.names_at(held)):
                    one(f"{at}/{name}", anchored.lstat_at(held, name))
        else:
            said.update(f"{st.st_size}\0{st.st_mtime_ns}\0{st.st_ctime_ns}\0".encode())

    try:
        with anchored.parent_of(root, rel) as (held, name):
            one(rel, anchored.lstat_at(held, name))
    except FileNotFoundError:
        return ""
    except (OSError, ValueError, RecursionError):
        return None
    return said.hexdigest()


# What ``back`` did: ``jobs``, the list of jobs as it then is, None when nothing of it changed; ``wrote``, by where it is,
#   the text of each file the run wrote that is now there as the run wrote it, None for one it took away; ``joined``, the
#   files that have another's addition beside the run's; ``said``, what the person is told, a sentence each.
class Back(NamedTuple):
    jobs: list | None
    wrote: dict[str, str | None]
    joined: list[str]
    said: list[str]


# Gives back to data folder ``data`` what changed in the view in ``scratch`` since it was made as ``put`` says (given), and
#   its list of jobs ``schedule`` (``now``: that list as it stands there). Nothing that changed meanwhile, by another run or
#   the person, is written over or taken away: where both only added at a file's end, both additions are put in; else what
#   the run wrote is kept beside it, under its name and KEPT.
def back(scratch: Path, data: Path, schedule: str, now: list, put: dict) -> Back:
    done = Back(None, {}, [], [])
    root, theirs, goose = f"{VIEW}/{ROOT}", Path(data).parent, Path(data).name
    files, was, links = put["files"], put["was"], put["links"]
    top = str(Path(scratch) / root)
    here, there = _spelled((top, os.path.join(os.path.realpath(scratch), root))), str(theirs)

    def told(text: str) -> str:
        return text if "\0" in text else here.sub(lambda _m: there, text)

    # Returns: Whether what stands at ``at`` is what stood there when the view was made.
    def same(at: str) -> bool:
        if at in was:
            return recipes.text_of(data, at) == was[at]
        if at in links:
            return links[at] is not None and standing(theirs, at) == links[at]
        over = next((p for p in map(str, Path(at).parents) if p in links), None)
        return standing(theirs, at) == "" if over is None else over in free

    # Gives the project ``at`` as the run wrote it: ``text``, or the file itself where that is None (too large to compare).
    def give(at: str, text: str | None, mode: int) -> None:
        to, mine = at, None if text is None else told(text)
        if not same(at) and mine is not None and recipes.text_of(data, at) != mine:
            there_now, first = recipes.text_of(data, at), was.get(at)
            if first is not None and there_now is not None and mine.startswith(first) and there_now.startswith(first):
                anchored.put_bytes(theirs, at, (there_now + mine[len(first):]).encode("utf-8", "surrogateescape"), mode=mode)
                done.joined.append(at)
                return
        if not same(at) and (mine is None or recipes.text_of(data, at) != mine):
            to = next(x for n in itertools.count(1) if standing(theirs, x := f"{at}{KEPT}{f'-{n}' if n > 1 else ''}") == "")
            done.said.append(f" It changed {at}, which was changed meanwhile, so what it wrote is beside it, in "
                             f"{os.path.basename(to)}.")
        if mine is None:
            anchored.put_file(scratch, f"{root}/{at}", theirs, to)
        else:
            anchored.put_bytes(theirs, to, mine.encode("utf-8", "surrogateescape"), mode=mode)
            done.wrote[to] = mine

    # The linked folders the run put one of its own in the place of, with nothing changed there meanwhile.
    free: set[str] = set()

    # Folder ``rel`` of the view, each that was made for it: what is new or another there, and what is gone.
    def brought(rel: str) -> None:
        with anchored.parent_of(scratch, f"{root}/{rel}/x" if rel else f"{root}/x") as (held, _):
            found = {n: anchored.lstat_at(held, n).st_mode for n in anchored.names_at(held)}
        for name, mode in sorted(found.items()):
            at = f"{rel}/{name}" if rel else name
            if at == f"{goose}/{schedule}" or stat.S_ISLNK(mode):
                continue
            if stat.S_ISREG(mode):
                text = _text(scratch, f"{root}/{at}")
                if text is None or recipes.part(text) != files.get(at):
                    give(at, text, stat.S_IMODE(mode) & 0o777)
            elif stat.S_ISDIR(mode):
                if standing(theirs, at) != "" and not (theirs / at).is_dir():
                    if not same(at):
                        done.said.append(f" It made {at} a folder, which was changed meanwhile, so that is still there.")
                        continue
                    anchored.remove(theirs, at)
                elif at in links and same(at):
                    free.add(at)
                anchored.folder(theirs, at)
                brought(at)
        for at in (*files, *links):
            if os.path.dirname(at) == rel and os.path.basename(at) not in found:
                if same(at):
                    anchored.remove(theirs, at)
                    done.wrote[at] = None
                elif standing(theirs, at) != "":
                    done.said.append(f" It took {at} away, which was changed meanwhile, so that is still there.")

    brought("")
    after = _json(scratch, f"{root}/{goose}/{schedule}")
    return done._replace(jobs=_merged(put["jobs"], _told(after, here, there), now)) if isinstance(after, list) else done


# Returns: The list ``now`` with what changed between ``was`` and ``then``: a job's fields, one new, one gone; None for
#   nothing.
def _merged(was: list, then: list, now: list) -> list | None:
    def by_id(found: list) -> dict[str, dict]:
        return {str(j["id"]): j for j in found if isinstance(j, dict) and j.get("id")}

    old, new = by_id(was), by_id(then)
    out, had = [], by_id(now)
    for j in now:
        i = str(j["id"]) if isinstance(j, dict) and j.get("id") else ""
        if i in old and i not in new:
            continue
        if i in new and new[i] != old.get(i):
            first = old.get(i) or {}
            j = {**{k: v for k, v in j.items() if not (k in first and k not in new[i])},
                 **{k: v for k, v in new[i].items() if k not in first or first[k] != v}}
        out.append(j)
    out += [j for i, j in new.items() if i not in had and i not in old]
    return out if out != now else None


# Returns: What finds one of the spellings ``ways`` of a folder in a text, or what ``more`` (a pattern) finds.
def _spelled(ways, more: str = "") -> re.Pattern:
    names = sorted(map(re.escape, set(ways)), key=len, reverse=True)
    return re.compile("(?:" + "|".join([*names, *([more] if more else [])]) + r")(?![\w.-])")


# Returns: ``value`` of a list of jobs with what ``at`` finds in its texts as ``to``.
def _told(value, at: re.Pattern, to: str):
    if isinstance(value, str):
        return at.sub(lambda _m: to, value)
    if isinstance(value, list):
        return [_told(v, at, to) for v in value]
    return {k: _told(v, at, to) for k, v in value.items()} if isinstance(value, dict) else value


def _json(root: Path, rel: str):
    try:
        return json.loads(anchored.read_bytes(root, rel) or b"null")
    except (OSError, ValueError, RecursionError):
        return None


# Returns: The text of file ``rel`` of ``root``, None for one that is too large to be one of a job's.
def _text(root: Path, rel: str) -> str | None:
    got = anchored.read_bytes(root, rel, recipes.MOST + 1) or b""
    return None if len(got) > recipes.MOST else got.decode("utf-8", "surrogateescape")
