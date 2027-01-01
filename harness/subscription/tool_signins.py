# harness/subscription/tool_signins.py
# Purpose: Keeps the sign-ins a person made in a Claude Code run to its tool servers, and what they gave its plugins
#   (signin_home.TOOLS_KEPT), for each project apart. Claude Code stores them in one file with the sign-in to Claude,
#   which every run on the plan is given to write in, as it renews that sign-in there. So that file holds them only while
#   a run is at work, those of its project alone, and Haskap has each project's in a file no run is given.
# Used by: harness/entries/run.py, harness/subscription/claude_signin.py; tests/subscriptions/test_tool_signins.py.
#
# While runs on two projects are at work at once, the one file holds both projects': each could read and change the
# other's. A sign-in that is new in it then may be of either: it is there while those runs last, and no project keeps it
# until the person says whose it is, asked once on the page of each project's next run (_asked). An entry that both
# projects have under one name is the first run's meanwhile; what becomes of one that is changed then, _taken_over says.
# Each run is told in its outcome what of this was so (during).
#
# In FOLDER of Haskap's folder for Claude Code: <project>.json, its entries as Claude Code stores them; AT_WORK, a note
# of each run at work, locked by the process it is of for as long as it lasts: its project and which entries it was
# given; WHOSE, the sign-ins nobody has said yet whose they are; and LOCK, held while any of it is changed.

from __future__ import annotations

import contextlib
import json
import os
import secrets
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from harness.runtime import anchored, file_lock
from harness.subscription import claude_code, signin_home

FOLDER, AT_WORK, LOCK = signin_home.TOOLS_APART, "at-work", "lock"
# {id: {"kind", "name", "entry", "projects": those it may be of, "runs": the notes of their runs that were at work then}}.
#   (No project's file has this name.)
WHOSE = "whose.json"
# In a run's note, as one that made a sign-in: nobody the person is to be asked of again, as they spoke of it.
SPOKEN_OF = ""
# Where those go of which nobody can say whose they are (signin_home.ASIDE).
UNKNOWN = "tool-sign-ins.json"

# {one of signin_home.TOOLS_KEPT: {name: entry}}
Tools = dict[str, dict[str, dict]]

# How long a run that starts waits for a mark of a renewal to go, in seconds: until it is too old to be one, whatever
#   it says (claude_code._mark_left: its time may be that much ahead). A renewal takes a few seconds; a run that left a
#   mark, or something else of its name, would have the next project's find its entries.
WAIT = 2 * claude_code.CLAUDE_MARK_OLDEST + 5
# A sign-in is renewed when its access is over, or this close to it, in seconds.
RENEWED_BEFORE = 600
# What of a sign-in says which server it is to, and as which program: the same when it is renewed.
OF_SERVER = ("serverName", "serverUrl", "clientId", "clientSecret")
# What of it a renewal changes.
OF_RENEWAL = ("accessToken", "refreshToken", "expiresAt")

# What a run is told, by what was so.
SAID = {
    "others": "While this run was at work, the sign-in to {names} was another project's, not this one's: Claude Code keeps "
              "one of a name at a time, and a run of that project was at work too or had just ended.",
    "kept": "The sign-in to {names} was changed while runs of several projects were at work, and Haskap cannot tell in "
            "which: each project keeps what it had. To sign in anew, do it while no other project's run is at work.",
    "mine": "The sign-in to {names} was made anew while a run of another project was at work too. It is this project's from "
            "now on; if it is not the one you want here, sign out of it in this project's next run.",
    "theirs": "The sign-in to {names} was made anew while this run was at work, and is another project's, which had one "
              "before. For one of this project's own, sign in while no run of that project is at work.",
    "either": "A sign-in to {names} was made while runs of several projects were at work, and Haskap cannot tell in which. "
              "No project keeps it yet: whose it is you are asked on the page of this project's next run that has one.",
    "changed": "The sign-in to {names}, which no project keeps yet, was changed once more, and Haskap cannot tell that it is "
               "the same one renewed: it goes on with the first, and kept the other aside. Some servers take the first no "
               "more once it is renewed: if this one does not, sign in again.",
    "gone": "The sign-in to {names} was signed out of while a run of another project was at work too. If that was not "
            "you, sign in again in this project's next run.",
}
# What the person is asked of one (_asked).
QUESTION = ("A sign-in to {name} was made while runs of several projects were at work, this one's among them. Haskap cannot "
            "tell in which, so no project has it. Did you make it for this project?")
MORE = " Haskap asks of {n} more after these."
LEFT = ("{n} sign-ins to tool servers may be this project's, and you have not said of them whether they are: Haskap asks again "
        "on the page of its next run.")
CHOICES = [{"label": "Use it on this project", "detail": "From its next run on"},
           {"label": "Not this project's", "detail": "Its runs never get it"}]


# Gives the runs on the plan ``project``'s entries for as long as a run on it goes on; what the run signed in to, or
#   out of, is the project's from then on. What cannot be done (no space, a renewal that does not end) keeps no run
#   from starting: it is made up for when the next one starts or ends. ``run_dir``: the run's folder, on whose page the
#   person can be asked (None for a run without one).
# Yields: A list that holds, once it is over, what the person should know of it, a sentence each.
@contextlib.contextmanager
def during(project: str, run_dir: Path | None = None):
    from harness.subscription import native_claude

    said: list[str] = []
    if native_claude.enabled():
        yield said
        return
    note = None
    with contextlib.suppress(OSError):
        _no_mark()
        note = _changed(project)
    over = threading.Event()
    with contextlib.suppress(OSError, ValueError):
        _asked(project, run_dir, over)
    try:
        yield said
    finally:
        over.set()
        with contextlib.suppress(OSError):
            _changed("", note)
        if note is not None:
            with contextlib.suppress(OSError, ValueError):
                os.lseek(note, 0, os.SEEK_SET)
                told = json.loads(os.read(note, 1 << 24)).get("said") or {}
                open_still = [w for w in _whose(_folder()).values() if project in w["projects"]]
                if "either" in told:
                    # (Of one the person has spoken of since, nothing is asked any more.)
                    told["either"] = [x for x in told["either"] if x in {_plain(w["kind"], w["name"]) for w in open_still}]
                if run_dir is not None and len(open_still) > 1:
                    said.append(LEFT.format(n=len(open_still)))
                said += [SAID[k].format(names=", ".join(told[k])) for k in SAID if told.get(k)]
            os.close(note)


# Forgets every project's: the person signed out of Claude, and Claude Code forgets them with its own sign-in.
def forget() -> None:
    folder = _folder()
    if folder.is_dir():
        with _locked(folder):
            for name in anchored.names_in(folder.parent, FOLDER):
                if name.endswith(".json"):
                    anchored.remove(folder, name)
            for file, doc, _alive in _notes(folder, None):
                _write(file, {**doc, "given": {}, "either": {}})
            with contextlib.suppress(OSError):
                anchored.unlink(claude_code.home() / signin_home.ASIDE, UNKNOWN)


# Asks the person on the page of the run in ``run_dir``, which goes on meanwhile, of each sign-in that may be
#   ``project``'s whether it is, a few at once (ask_person.MAX_WAITING), until the run is ``over``; one they do not answer is
#   asked of again in its next run.
def _asked(project: str, run_dir: Path | None, over: threading.Event) -> None:
    from harness.entries import ask_person

    folder = _folder()
    if run_dir is None or not any(project in w["projects"] for w in _whose(folder).values()):
        return
    mine, waiting = _read(folder, project), []
    for key, one in _whose(folder).items():
        if project in one["projects"] and _signed(mine.get(one["kind"], {}).get(one["name"])):
            # (The person signed in again meanwhile.)
            _is_of(folder, key, project, False)
        elif project in one["projects"]:
            waiting.append((key, one))
    words = [_plain(one["kind"], one["name"]) + _where(one["entry"]) for _key, one in waiting]
    # (Of two that read alike also what Claude Code tells them apart by.)
    asks = [(key, w if words.count(w) == 1 else f"{w}, \u201c{_word(one['name'].rpartition('|')[2])}\u201d")
            for (key, one), w in zip(waiting, words, strict=True)]

    def ask(key: str, word: str) -> tuple[str, str, float]:
        question = QUESTION.format(name=word) + (MORE.format(n=len(asks)) if asks else "")
        q = ask_person.ask(run_dir, question, CHOICES, other=False, entry_id="claude-code", step="setup")
        return key, q["id"], time.monotonic() + ask_person.question_max_s()

    def go_on(out: list[tuple[str, str, float]]) -> None:
        while out:
            ended = over.wait(1)
            for row in list(out):
                key, qid, until = row
                got = ask_person.take(run_dir, qid)
                if got is None and not ended and time.monotonic() < until:
                    continue
                out.remove(row)
                with contextlib.suppress(OSError, ValueError):
                    if got is not None:
                        _is_of(folder, key, project, got.get("choice") == 0)
                    ask_person.finish(run_dir, qid, "answered" if got else "unanswered", got=got,
                                      why="" if got else "no answer came in time")
                    if asks and not ended:
                        out.append(ask(*asks.pop(0)))

    first = [ask(*asks.pop(0)) for _ in range(min(len(asks), ask_person.MAX_WAITING))]
    if first:
        threading.Thread(target=go_on, args=(first,), name="haskap-ask-sign-in", daemon=True).start()


# Keeps the sign-in ``key`` of WHOSE for ``project`` alone from now on, or (not ``its``) never for it. One that may be of
#   no project any more is kept aside.
def _is_of(folder: Path, key: str, project: str, its: bool) -> None:
    with _locked(folder):
        whose = _whose(folder)
        one = whose.get(key)
        if one is None or project not in one["projects"]:
            return
        found = {one["kind"]: {one["name"]: one["entry"]}}
        if its:
            mine = _read(folder, project)
            _keep(folder, project, {k: {**mine.get(k, {}), **found.get(k, {})} for k in {**mine, **found}})
            # (The runs that were at work then may still be: its own goes on with it. A later one was not given it.)
            for file, doc, alive in _notes(folder, None):
                if alive and doc.get("either", {}).get(one["kind"], {}).get(one["name"]) == key:
                    doc["either"][one["kind"]].pop(one["name"])
                    if doc["project"] == project and file.stem in one.get("runs", ()):
                        doc["given"].setdefault(one["kind"], []).append(one["name"])
                    else:
                        # (It may store it again: it is no new one of its project's then.)
                        _saw(doc, one["kind"], one["name"], one["entry"], {project})
                    _write(file, doc)
        one["projects"].remove(project)
        if its or not one["projects"]:
            whose.pop(key)
        if not its and not one["projects"]:
            _aside(claude_code.home(), found)
        _put_whose(folder, whose)


# Returns: What WHOSE says.
def _whose(folder: Path) -> dict[str, dict]:
    return {k: w for k, w in _json(folder, WHOSE).items() if isinstance(w, dict) and isinstance(w.get("projects"), list)
            and isinstance(w.get("entry"), dict) and isinstance(w.get("kind"), str) and isinstance(w.get("name"), str)}


def _put_whose(folder: Path, whose: dict[str, dict]) -> None:
    if whose:
        anchored.put_bytes(folder, WHOSE, json.dumps(whose).encode(), mode=0o600)
    else:
        anchored.unlink(folder, WHOSE)


def _folder() -> Path:
    return claude_code.home() / FOLDER


# Waits until nothing has the name of a renewal's mark, at most WAIT seconds.
def _no_mark() -> None:
    until, mark = time.monotonic() + WAIT, claude_code.signin_dir() / claude_code.CLAUDE_MARK
    while os.path.lexists(mark) and time.monotonic() < until:
        claude_code._settle_mark(claude_code.CLAUDE)


# Takes over what the runs at work changed in the stored entries, then leaves there those of the runs that go on: with one
#   on ``starting`` when it is named, without the one whose note is open as ``ending``.
# Returns: The note of the run that starts, open and locked.
def _changed(starting: str, ending: int | None = None) -> int | None:
    home, folder = claude_code.home(), _folder()
    for d in (folder, folder / AT_WORK):
        file_lock.mkdir_private(d, parents=True, exist_ok=True)
    made = None
    with _locked(folder):
        # (An earlier Claude Code that ended in the middle of a renewal left its mark.)
        claude_code._settle_mark(claude_code.CLAUDE)
        note = folder / AT_WORK / f"{secrets.token_hex(8)}.json"
        if starting:
            made = os.open(note, os.O_RDWR | os.O_CREAT | os.O_EXCL | file_lock.BINARY, 0o600)
            file_lock.flock(made, file_lock.LOCK_EX)
            os.write(made, json.dumps({"project": starting, "given": {}}).encode())
        try:
            with signin_home.marked(home, claude_code.CLAUDE_MARK):
                stored = signin_home.tools(home)
                notes = [(f, d, alive and f != note) for f, d, alive in _notes(folder, ending) if f != note]
                if stored is not None:
                    _taken_over(folder, home, notes, stored, starting)
                    left = _left(folder, notes, stored, starting, note)
                    if left != stored:
                        signin_home.set_tools(home, left)
                for file, doc, alive in notes:
                    if not alive:
                        _write(file, doc)       # (Its run may still have it open, to read what it is told.)
                        file.unlink(missing_ok=True)
        except FileExistsError:
            # (A renewal is under way: what it stores is not to be written over. What is there is of others.)
            if starting:
                stored, own = signin_home.tools(home) or {}, _read(folder, starting)
                doc = {"project": starting, "given": {}}
                others = [row for row in _notes(folder, None) if row[0] != note]
                for kind, entries in stored.items():
                    for name, entry in entries.items():
                        if _signed(entry):
                            _saw(doc, kind, name, entry, _made_by(others, kind, name, entry)[1])
                        if _signed(entry) and own.get(kind, {}).get(name) != entry:
                            _tell([doc], "others", kind, name)
                _write(note, doc)
        except OSError:
            if made is not None:
                os.close(made)
            raise
    return made


# Puts the entries ``stored`` in the files of the projects they are of: those a run was given are its project's, a new
#   one that of each run at work since. One a run was given and is no longer there was taken away. One that was changed
#   while another project's run was at work too may have been changed by either: it is the project's whose it was when it
#   is the same sign-in renewed, or when the other project has none of its name; where both have one and it may be a
#   new one, each keeps what it had, and the changed one is kept aside. (Where its time was over it is taken for
#   renewed: the one before it would be of no use.) The runs are told, but of one that is only renewed.
def _taken_over(folder: Path, home: Path, notes: list, stored: Tools, starting: str) -> None:
    kept = {doc["project"]: _read(folder, doc["project"]) for _f, doc, _a in notes}
    unknown: Tools = {}
    whose = _whose(folder)
    gone: set[str] = set()
    for kind, entries in stored.items():
        for name, entry in entries.items():
            if _may_be_of_either(folder, whose, notes, kept, kind, name, entry):
                continue
            holders = [doc for _f, doc, _a in notes if name in doc["given"].get(kind, ())
                       and _signed(kept[doc["project"]].get(kind, {}).get(name))]
            new, makers, first = _made_by(notes, kind, name, entry)
            if first and not holders:
                entry = _renewal_of(first, entry)
            if not _goes_on(home, notes, kept, holders or new, None if holders else makers, kind, name, entry):
                continue
            for doc in holders or new:
                kept[doc["project"]].setdefault(kind, {})[name] = entry
                if name not in doc["given"].get(kind, ()):
                    doc["given"].setdefault(kind, []).append(name)
            there = [e for doc in (d for _f, d, _a in notes) if (e := kept[doc["project"]].get(kind, {}).get(name)) is not None]
            if not there or not new and not holders and _signed(entry) and not any(_same(e, entry) for e in there):
                unknown.setdefault(kind, {})[name] = entry
    for f, doc, _a in notes:
        for kind, names in doc["given"].items():
            for name in [n for n in names if n not in stored.get(kind, {})]:
                others = _others(notes, kept, [doc], kind, name)
                if others and name in kept[doc["project"]].get(kind, {}):
                    _tell([doc, *others], "kept", kind, name)
                    continue
                was = kept[doc["project"]].get(kind, {}).pop(name, None)
                names.remove(name)
                if _signed(was) and any(d["project"] != doc["project"] for _f, d, _a in notes):
                    _tell([doc], "gone", kind, name)
        for kind, ids in doc.get("either", {}).items():
            for name in [n for n in ids if n not in stored.get(kind, {})]:
                # (From a run that is none of those it may be of, Haskap itself took it: _left.)
                if f.stem in whose.get(ids[name], {}).get("runs", ()):
                    gone.add(ids.pop(name))
                    _tell([doc], "gone", kind, name)
    for key in gone:
        whose.pop(key)
    if whose != _whose(folder):
        _put_whose(folder, whose)
    if unknown:
        _of_before(folder, home, unknown, starting)
    for project, tools in kept.items():
        _keep(folder, project, tools)
    for file, doc, alive in notes:
        if alive:
            _write(file, doc)


# Returns: Whether ``entry``, stored now under ``name``, is a sign-in that nobody can say whose it is: one made while runs on
#   several projects were at work of which none had one, or that was there when a run started and that no project it may be
#   of has kept. It is noted in ``whose`` then, and the runs are told; those that were at work have it until they are over.
def _may_be_of_either(folder: Path, whose: dict[str, dict], notes: list, kept: dict[str, Tools], kind: str, name: str,
                      entry: dict) -> bool:
    asked = [doc for _f, doc, _a in notes if name in doc.get("either", {}).get(kind, {})]
    had = {doc["either"][kind][name] for doc in asked}
    # (Also one that a run which was not given it stores again.)
    had |= {k for k, w in whose.items() if (w["kind"], w["name"]) == (kind, name) and _same(w["entry"], entry)}
    for key in had & {*whose}:
        first = whose[key]["entry"]
        if entry == first:
            continue
        # (Only of a run that is over the person may say that it made it: whoever is at work now could have put another
        # sign-in in its place, or other words beside the same one.)
        if _same(first, entry):
            whose[key]["entry"] = _renewal_of(first, entry)
        else:
            _aside(claude_code.home(), {kind: {name: entry}})
            _tell(asked, "changed", kind, name)
    if had:
        return True
    if not _signed(entry) or any(_signed(kept[doc["project"]].get(kind, {}).get(name)) for _f, doc, _a in notes):
        return False
    new, projects, first = _made_by(notes, kind, name, entry)
    if len(projects) < 2 and (first is None or new):
        return False
    projects.discard(SPOKEN_OF)
    if first is not None and any(_same(_read(folder, p).get(kind, {}).get(name) or {}, entry) for p in projects):
        # (The person said whose it is, and a run that saw it before stores it again.)
        _aside(claude_code.home(), {kind: {name: entry}})
        return True
    if not projects:
        return False
    entry = _renewal_of(first or entry, entry)
    key = secrets.token_hex(8)
    may = [(f, doc) for f, doc, _a in notes if doc["project"] in projects]
    whose[key] = {"kind": kind, "name": name, "entry": entry, "projects": sorted(projects), "runs": [f.stem for f, _d in may]}
    for _f, doc, _a in notes:
        doc.setdefault("either", {}).setdefault(kind, {})[name] = key
    _tell([doc for _f, doc in may], "either", kind, name)
    return True


# Notes in a run's note ``doc`` that the sign-in ``entry`` was stored when it started, and is not its project's but may be
#   of any of ``makers``.
def _saw(doc: dict, kind: str, name: str, entry: dict, makers: set[str]) -> None:
    doc.setdefault("seen", {}).setdefault(kind, {})[name] = entry
    doc.setdefault("makers", {}).setdefault(kind, {})[name] = sorted(makers)


# Returns: Who can have made ``entry``, stored now under ``name``: the runs ``notes`` that did not find it there when they
#   started; the projects of these and of whoever was at work when it was found by the others (a run that is over may have
#   made it, and a later one of its project have stored it again); and it as it was found first, None when nobody did.
def _made_by(notes: list, kind: str, name: str, entry: dict) -> tuple[list[dict], set[str], dict | None]:
    new, projects, first = [], set(), None
    for _f, doc, _a in notes:
        there = _was_there(doc, kind, name, entry)
        if there is not True:
            new.append(doc)
            projects.add(doc["project"])
        if there is not False:
            makers = (doc.get("makers") or {}).get(kind, {}).get(name)
            # (The note of an older Haskap's run does not say it.)
            projects |= {d["project"] for _f2, d, _a2 in notes} if makers is None else {*makers}
        if there and first is None:
            seen = doc["seen"][kind]
            first = entry if isinstance(seen, list) else seen[name]
    return new, projects, first


# Returns: Whether ``entry``, stored now under ``name``, is one that the run of ``doc`` found there; None when it may be.
def _was_there(doc: dict, kind: str, name: str, entry: dict) -> bool | None:
    seen = (doc.get("seen") or {}).get(kind) or {}
    if name not in seen:
        return False
    # (The note of an older Haskap's run has the names alone.)
    if isinstance(seen, list) or _same(seen[name], entry):
        return True
    return None if _renewed(seen[name], entry) is None else False


# Returns: Whether the entry ``now`` is the sign-in ``was``, maybe renewed, to the same server.
def _same(was: dict, now: dict) -> bool:
    return was == now or bool(_renewed(was, now)) and all(was.get(k) == now.get(k) for k in OF_SERVER)


# Returns: The sign-in ``first`` with what its renewal ``now`` changes: whatever else a run put beside that is left out.
def _renewal_of(first: dict, now: dict) -> dict:
    return {**first, **{k: now[k] for k in OF_RENEWAL if k in now}} if first != now else first


# Returns: Whether ``entry`` is a sign-in (or what a plugin keeps), not only what Claude Code found out of a server.
def _signed(entry: dict | None) -> bool:
    return bool(entry) and ("serverName" not in entry or bool(entry.get("accessToken") or entry.get("refreshToken")))


# Returns: The runs ``notes`` of other projects than those of ``docs`` that have a sign-in ``name`` of their own kept
#   (``kept``: each project's) and were not given it.
def _others(notes: list, kept: dict[str, Tools], docs: list[dict], kind: str, name: str) -> list[dict]:
    projects = {doc["project"] for doc in docs}
    return [doc for _f, doc, _a in notes if doc["project"] not in projects
            and _signed(kept[doc["project"]].get(kind, {}).get(name)) and name not in doc["given"].get(kind, ())]


# Returns: Whether ``entry``, stored now under ``name``, goes to the projects of the runs ``docs``: of those that were
#   given the sign-in before it (``makers`` is None), else of the ones it may be of (``makers``: _made_by). When it does
#   not, it is kept aside. The runs are told of it.
def _goes_on(home: Path, notes: list, kept: dict[str, Tools], docs: list[dict], makers: set[str] | None, kind: str, name: str,
             entry: dict) -> bool:
    if not docs:
        return True
    if makers is not None:
        # (One of them may have its own, which an other project's run that is over now had the place of.)
        others = _others(notes, kept, [], kind, name)
        if len(makers) < 2 or not others or not _signed(entry):
            return True
        _aside(home, {kind: {name: entry}})
        _tell(docs, "kept", kind, name)
        return False
    projects = {doc["project"] for doc in docs}
    was = kept[docs[0]["project"]][kind][name]
    rest = [doc for _f, doc, _a in notes if doc["project"] not in projects]
    others = _others(notes, kept, docs, kind, name)
    renewed = was == entry or not rest or _renewed(was, entry)
    if renewed or not others and (renewed is None or not _signed(entry)):
        return True
    if others and renewed is False:
        _aside(home, {kind: {name: entry}})
        _tell([*docs, *others], "kept", kind, name)
        return False
    _tell(docs, "mine", kind, name)
    _tell(others or rest, "theirs", kind, name)
    return True


# Returns: Whether the entry ``now`` is the sign-in ``was`` renewed, not a new one; None when it may be either, as the
#   access of ``was`` is over.
def _renewed(was: dict, now: dict) -> bool | None:
    if was.get("refreshToken") and was["refreshToken"] == now.get("refreshToken"):
        return True
    if "accessToken" in was and all(was.get(k) == now.get(k) for k in ("accessToken", "refreshToken")):
        return True
    ends = was.get("expiresAt")
    if was.get("refreshToken") and now.get("accessToken") and isinstance(ends, (int, float)) \
            and ends / 1000 < time.time() + RENEWED_BEFORE:
        return None
    return False


# Notes in each of ``docs`` (a run's) what its run is told (SAID) of the entry ``name``.
def _tell(docs: list[dict], what: str, kind: str, name: str) -> None:
    word = _plain(kind, name)
    for doc in docs:
        told = doc.setdefault("said", {}).setdefault(what, [])
        if word not in told and len(told) < 5:
            told.append(word)


# Returns: ``text``, which a run may have chosen, as one plain word: it cannot pass for what Haskap says.
def _word(text: str, most: int = 40) -> str:
    return "".join(c if c.isalnum() or c in "._@/-" else "_" for c in text.strip())[:most] or "_"


# Returns: " at " and the address of the server of ``entry``, when it has one: its host, in plain letters (one of another
#   alphabet can look like another site's), and its port and path.
def _where(entry: dict) -> str:
    try:
        url = urlsplit(str(entry.get("serverUrl") or ""))
        host, port = url.hostname, url.port
        host = ".".join(x if x.isascii() else "xn--" + x.encode("punycode").decode("ascii")
                        for x in unicodedata.normalize("NFKC", host or "").lower().split("."))
    except ValueError:
        return ""
    return f" at \u201c{_word(host, 100)}{f':{port}' if port else ''}{_word(url.path) if url.path else ''}\u201d" if host else ""


# Returns: The entry ``name`` as the person and the steps after a run are told of it, in quotes.
def _plain(kind: str, name: str) -> str:
    word = _word(name.partition("|")[0])
    return f"the plugin \u201c{word}\u201d" if kind == "pluginSecrets" else f"\u201c{word}\u201d"


# Entries of when every project's were together (or an older Haskap that still runs): project ``starting``'s when Haskap's
#   own records show runs on no other, else kept aside for the person, who signs in again where they need it.
def _of_before(folder: Path, home: Path, found: Tools, starting: str) -> None:
    from harness.entries import project_names

    if starting and project_names.alone(starting, set()):
        mine = _read(folder, starting)
        _keep(folder, starting, {k: {**found.get(k, {}), **mine.get(k, {})} for k in {**found, **mine}})
        return
    _aside(home, found)


# Keeps the entries ``found`` aside (UNKNOWN), in place of those of their names there.
def _aside(home: Path, found: Tools) -> None:
    aside = home / signin_home.ASIDE
    file_lock.mkdir_private(aside, exist_ok=True)
    had = _json(aside, UNKNOWN)
    _write(aside / UNKNOWN, {k: {**(had.get(k) or {}), **found.get(k, {})} for k in {**had, **found}})


# Returns: The entries of the runs that go on. Of two projects' entries of one name (a tool server with two accounts) the
#   one a run is at work with stays; ``starting`` has none of that name meanwhile. Notes in ``note`` what it is given. One
#   that is nobody's yet (``stored`` holds them) stays as long as a run goes on that it may be of.
def _left(folder: Path, notes: list, stored: Tools, starting: str, note: Path) -> Tools:
    out: Tools = {}
    whose = _whose(folder)
    for f, doc, alive in notes:
        if alive:
            tools = _read(folder, doc["project"])
            for kind, names in doc["given"].items():
                out.setdefault(kind, {}).update({n: tools[kind][n] for n in names if n in tools.get(kind, {})})
            unsaid = [(kind, n, i) for kind, ids in doc.get("either", {}).items() for n, i in ids.items()]
            for kind, n, i in unsaid:
                if f.stem in whose.get(i, {}).get("runs", ()):
                    out.setdefault(kind, {})[n] = whose[i]["entry"]
                    continue
                doc["either"][kind].pop(n)
                if i not in whose and n in stored.get(kind, {}):
                    _saw(doc, kind, n, stored[kind][n], {SPOKEN_OF})
                _write(f, doc)
    if starting:
        given: dict[str, list[str]] = {}
        doc = {"project": starting, "given": given}
        # (What is nobody's yet is there for this run too, and would be stored again by it.)
        for _f, other, alive in notes:
            for kind, ids in other.get("either", {}).items() if alive else ():
                for n, i in ids.items():
                    doc.setdefault("either", {}).setdefault(kind, {})[n] = i
                    _saw(doc, kind, n, whose[i]["entry"], {*whose[i]["projects"]})
        for kind, entries in _read(folder, starting).items():
            here = out.setdefault(kind, {})
            for name, entry in entries.items():
                if _signed(entry) and not _signed(here.get(name)):
                    here[name] = entry
                if here.setdefault(name, entry) == entry:
                    given.setdefault(kind, []).append(name)
                elif _signed(entry):
                    _tell([doc], "others", kind, name)
        _write(note, doc)
    return {k: v for k, v in out.items() if v}


# Returns: (its file, what it says, whether its run goes on) of each run noted; not the one whose note is open as ``ending``.
def _notes(folder: Path, ending: int | None) -> list[tuple[Path, dict, bool]]:
    out = []
    mine = os.fstat(ending) if ending is not None else None
    for file in sorted((folder / AT_WORK).glob("*.json")) if (folder / AT_WORK).is_dir() else ():
        doc = _json(file.parent, file.name)
        ends = mine is not None and os.path.samestat(mine, file.stat())
        if isinstance(doc.get("project"), str) and isinstance(doc.get("given"), dict):
            out.append((file, doc, not ends and _held(file)))
        elif ends or not _held(file):
            file.unlink(missing_ok=True)
    return out


# Returns: Whether a process holds ``file`` locked.
def _held(file: Path) -> bool:
    fd = os.open(file, os.O_RDWR | file_lock.BINARY)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def _read(folder: Path, project: str) -> Tools:
    return {k: v for k, v in _json(folder, f"{project}.json").items() if isinstance(v, dict)}


def _keep(folder: Path, project: str, tools: Tools) -> None:
    tools = {k: v for k, v in tools.items() if v}
    if tools != _read(folder, project):
        if tools:
            anchored.put_bytes(folder, f"{project}.json", json.dumps(tools).encode(), mode=0o600)
        else:
            anchored.unlink(folder, f"{project}.json")


def _json(folder: Path, name: str) -> dict:
    try:
        doc = json.loads(anchored.read_bytes(folder, name) or b"{}")
    except (OSError, ValueError, RecursionError):
        return {}
    return doc if isinstance(doc, dict) else {}


# (In its place: whoever holds a note locked holds this very file.)
def _write(file: Path, doc: dict) -> None:
    fd = os.open(file, os.O_RDWR | os.O_CREAT | file_lock.BINARY, 0o600)
    with os.fdopen(fd, "r+b") as out:
        out.write(json.dumps(doc).encode())
        out.truncate()
        out.flush()


@contextlib.contextmanager
def _locked(folder: Path):
    fd = os.open(folder / LOCK, os.O_RDWR | os.O_CREAT | file_lock.BINARY, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        yield
    finally:
        os.close(fd)
