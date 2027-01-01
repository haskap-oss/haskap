# adapters/goose_adapter/taken.py
# Purpose: What a scheduled run of goose's is given of its project's data: a view of its own (``given``), so that what
#   Haskap read and the person agreed to is what goose then does, whatever another run on the project writes meanwhile.
#   In it are copies of the list of jobs and of every file its jobs name, made of the very bytes that were read; all
#   else of the data stands there as a link to where it is, seen by the run as ever. goose alone is pointed at it
#   (GOOSE_PATH_ROOT): the run's commands find the data where they always do, but for what the copies themselves name.
#   Once the run ended, what goose or its job wrote in the view goes back to the project's data (``back``): each job and
#   each file that changed, no other, so a change made meanwhile elsewhere stays.
# Used by: adapters/goose_adapter/kept.py (take), runner.py; tests/entries/test_goose_own_runs.py.

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path

from adapters.goose_adapter import recipes
from harness.runtime import anchored

# The view in the run's scratch: the project's own data folder in ``root``, and goose's folders as it looks for them under
# its GOOSE_PATH_ROOT. What was put there, by which ``back`` tells what changed.
VIEW, ROOT, PUT = "goose-job", "root", "put.json"
# What is added to a file's name to keep the job's change beside it, when the project's changed meanwhile.
KEPT = ".goose-job-kept"


# Makes the view in ``scratch`` of data folder ``data``, goose's in the project's own: its jobs ``jobs``, and ``files``
#   ({where it is in the project's own data folder: its text}); a recipe names no model in its copy. ``config``, ``state``
#   and ``agents``: goose's own folders of the run. ``schedule``: the list's name.
# Returns: The folder goose is given as its GOOSE_PATH_ROOT.
def given(scratch: Path, data: Path, jobs: list, files: dict[str, str], *, config: Path, state: Path, agents: Path,
          schedule: str, jid: str = "") -> Path:
    view, theirs, goose = Path(scratch) / VIEW, Path(data).parent, Path(data).name
    anchored.remove(scratch, VIEW)
    root = anchored.folder(scratch, f"{VIEW}/{ROOT}", mode=0o700)
    there, here = _spelled(recipes.roots(data), r"\$\{XDG_DATA_HOME\}|\$XDG_DATA_HOME"), str(root)
    sources = {recipes.where(str(j.get("source") or ""), data) for j in jobs if isinstance(j, dict)}
    folders = {goose, *(str(p) for f in files for p in Path(f).parents if str(p) != ".")}
    # ``was``: what was read from the project for each file copied (the very bytes, before a recipe's model was taken
    # out and before the view's paths were put in), so ``back`` can tell whether the project's file changed meanwhile.
    put = {"jobs": jobs, "jid": jid, "files": {}, "was": {}, "links": []}

    def link(at: str) -> None:
        with anchored.own_way(root, at) as (held, last):
            anchored.symlink_at(held, last, str(theirs / at))
        put["links"].append(at)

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
            elif at in files and stat.S_ISREG(mode) and recipes.live_db(theirs, at):
                # A live SQLite database cannot be copied whole: the job is pointed at the real one.
                link(at)
            elif at in files and stat.S_ISREG(mode):
                text = there.sub(lambda _m: here, files[at])
                if at in sources:
                    text = recipes.without_model(at, text)
                put["files"][at] = text
                put["was"][at] = files[at]
                anchored.put_bytes(root, at, text.encode("utf-8", "surrogateescape"), mode=stat.S_IMODE(mode) & 0o777)
            else:
                link(at)

    laid("")
    anchored.put_bytes(root, f"{goose}/{schedule}", json.dumps(_told(jobs, there, here), indent=2).encode(), mode=0o600)
    for name, where in {"data": root / goose, "config": config, "state": state, ".agents": agents}.items():
        os.symlink(where, view / name)
    anchored.put_bytes(view, PUT, json.dumps(put).encode(), mode=0o600)
    return view


# Gives back to data folder ``data`` what changed in the view in ``scratch`` since it was made, and its list of jobs
#   ``schedule`` (``now``: that list as it stands there). A file the job changed that another run or the person also
#   changed meanwhile is not written over: where both only added at its end, both additions are put in; else the job's
#   is kept beside it, under its name and ``KEPT``, and ``said`` (appended to) says so. A file gone from the view is
#   left where it changed meanwhile.
# Returns: The list as it then is, None when nothing of it changed or the run had no view.
def back(scratch: Path, data: Path, schedule: str, now: list, said: list | None = None,
         wrote: dict | None = None) -> list | None:
    said = said if said is not None else []
    wrote = wrote if wrote is not None else {}
    root, theirs, goose = f"{VIEW}/{ROOT}", Path(data).parent, Path(data).name
    put = _json(scratch, f"{VIEW}/{PUT}")
    if not isinstance(put, dict) or not isinstance(put.get("jobs"), list):
        return None
    files = put["files"] if isinstance(put.get("files"), dict) else {}
    was = put["was"] if isinstance(put.get("was"), dict) else {}
    links = {str(x) for x in put["links"]} if isinstance(put.get("links"), list) else set()
    top = str(Path(scratch) / root)
    here, there = _spelled((top, os.path.join(os.path.realpath(scratch), root))), str(theirs)

    def told(text: str) -> bytes:
        return here.sub(lambda _m: there, text).encode("utf-8", "surrogateescape")

    # The bytes the project's file ``at`` now holds, None for none there or one Haskap may not read (a link, a pipe).
    def now_bytes(at: str) -> bytes | None:
        try:
            return anchored.read_bytes(theirs, at)
        except (OSError, ValueError):
            return None

    # Gives the project's file ``at`` the bytes ``new`` the job put there, unless it changed meanwhile: see ``back``.
    def give(at: str, new: bytes, mode: int) -> None:
        orig = was[at].encode("utf-8", "surrogateescape") if at in was else None
        current = now_bytes(at)
        if orig is None or current is None or current == orig:
            anchored.put_bytes(theirs, at, new, mode=mode)
            wrote[at] = hashlib.sha256(new).hexdigest()
        elif new.startswith(orig) and current.startswith(orig):
            joined = current + new[len(orig):]
            anchored.put_bytes(theirs, at, joined, mode=mode)
            wrote[at] = hashlib.sha256(joined).hexdigest()
        else:
            anchored.put_bytes(theirs, f"{at}{KEPT}", new, mode=mode)
            said.append(f" It changed {at}, which changed meanwhile on its own, so its change is kept beside it"
                        f" as {os.path.basename(at)}{KEPT}.")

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
                if text is None:
                    # Too large now to read and compare: written back only where the project's did not change.
                    current, orig = now_bytes(at), (was[at].encode("utf-8", "surrogateescape") if at in was else None)
                    if orig is None or current is None or current == orig:
                        anchored.put_file(scratch, f"{root}/{at}", theirs, at)
                    else:
                        anchored.put_file(scratch, f"{root}/{at}", theirs, f"{at}{KEPT}")
                        said.append(f" It changed {at}, which changed meanwhile on its own, so its change is kept"
                                    f" beside it as {os.path.basename(at)}{KEPT}.")
                elif text != files.get(at):
                    give(at, told(text), stat.S_IMODE(mode) & 0o777)
            elif stat.S_ISDIR(mode) and (at in folders or os.path.isdir(theirs / at)):
                brought(at)
            elif stat.S_ISDIR(mode):
                anchored.put_tree(scratch, theirs, at, f"{root}/{at}")
        for at in (*files, *links):
            if os.path.dirname(at) == rel and os.path.basename(at) not in found:
                orig = was[at].encode("utf-8", "surrogateescape") if at in was else None
                current = now_bytes(at)
                if current is None or orig is None or current == orig:
                    anchored.remove(theirs, at)
                else:
                    said.append(f" It removed {at}, which changed meanwhile on its own, so it was left in place.")

    folders = {goose, *(str(p) for f in files for p in Path(f).parents if str(p) != ".")}
    brought("")
    after = _json(scratch, f"{root}/{goose}/{schedule}")
    return _merged(put["jobs"], _told(after, here, there), now) if isinstance(after, list) else None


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


# Returns: The id of the job a scheduled run in ``scratch`` was for, "" for none (given writes it in put.json).
def job_of(scratch: Path) -> str:
    put = _json(scratch, f"{VIEW}/{PUT}")
    return str(put.get("jid") or "") if isinstance(put, dict) else ""


def _json(root: Path, rel: str):
    try:
        return json.loads(anchored.read_bytes(root, rel) or b"null")
    except (OSError, ValueError, RecursionError):
        return None


# Returns: The text of file ``rel`` of ``root``, None for one that is too large to be one of a job's.
def _text(root: Path, rel: str) -> str | None:
    got = anchored.read_bytes(root, rel, recipes.MOST + 1) or b""
    return None if len(got) > recipes.MOST else got.decode("utf-8", "surrogateescape")
