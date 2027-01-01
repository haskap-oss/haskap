# adapters/goose_adapter/recipes.py
# Purpose: What one of goose's scheduled jobs does, read once: a digest of it, by which Haskap sees that a run changed
#   it (kept.py), and what the person is shown of it before they turn it on. Both cover the job's own values (its
#   times, its recipe's parameters, the folder its recipe finds files in) and every file it names that lies where a
#   later run of the project can write: its recipe, wherever in the project's own data folder it is, and the files
#   that names there, each byte of them. A recipe is a template goose fills in, so what it starts is named as far as its
#   text tells, and the text is shown as it is; a path Haskap cannot fill in is said to be one (Look.unknown). A folder
#   it names is read whole, and so is the folder of a program it starts that loads what is beside it. Which of the files
#   it may start or load (Look.starts) is told from how each is named, never from its name alone: whatever is not
#   plainly told to its model alone may be.
# Used by: adapters/goose_adapter/kept.py, taken.py; tests/entries/test_goose_own_runs.py, test_goose_job_files.py.

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from harness.runtime import anchored

# What of a job goose obeys. (A field a later goose adds is shown, and makes no job wait.)
_DOES = ("cron", "parameters")
# What goose notes in a job of how its runs went, and what is not shown as one of its values.
_WENT = ("last_run", "currently_running", "current_session_id", "process_start_time", "paused", "id")
# How many letters are shown of a job; how many files, and of how many bytes together, are read for one; and how long a
# text is taken apart to be shown (goose schedules no longer recipe).
SHOWN, FILES, MOST, LONGEST = 20_000, 200, 16 << 20, 1 << 20
# A folder a job names is read whole into its digest, so any change in it is seen, up to this many files and bytes;
# a bigger one is said to be one Haskap cannot tell (Look.unknown).
FOLDER_FILES, FOLDER_BYTES = 256, 4 << 20
# The extensions of a program that loads what is beside it (its folder is read whole, not the file alone).
_LOADS = (".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".cjs", ".rb", ".pl", ".lua", ".ps1", ".r")
# What names a file only goose or a shell can fill in, and what spells a glob: a folder Haskap reads whole stands for it.
_GLOB = re.compile(r"[*?\[\]]|\{\{|\$")
# What goose itself writes in its data folder as it goes, at its exact places there, which is no change of a job's: its
# list of jobs (each job's own part of it is looked at by itself) and its sessions' database.
_CONTROL = ("schedule.json", *(f"sessions/sessions.db{x}" for x in ("", "-wal", "-shm", "-journal")))
# What of a recipe its model alone is told. Every other part may start or load what it names.
_TOLD = ("prompt", "instructions", "title", "description", "activities", "author", "version", "parameters")
# In such a text, what may be a command all the same: a block or a piece marked as code (of more than one word), and a
# line with a shell's marks, or with a program that starts or loads what stands behind it.
_FENCED = re.compile(r"^[ \t]*(```|~~~)[^\n]*\n(.*?)(?:^[ \t]*\1|\Z)", re.DOTALL | re.MULTILINE)
_CODE = re.compile(r"`([^`\n]*[^\s`][ \t]+[^\s`][^`\n]*)`")
_STARTER = (r"(?<![\w./-])(?:sudo|env|sh|bash|dash|zsh|ksh|fish|source|\.|exec|eval|xargs|nohup|python[\d.]*|pypy\d*|uv run|uvx|node|"
            r"deno|bun|npx|tsx|ts-node|perl|ruby|php|lua|Rscript|pwsh|powershell|osascript|make|just)[ \t]+(?:-\S*[ \t]+)*[\"'`]?")
_SHELL = re.compile(r"&&|\|\||\s\|\s|>>|\s>\s|\$\(|^\s*\$\s|" + _STARTER + r"(?:\$\{?XDG_DATA_HOME|[/~])")
_BEFORE = re.compile(_STARTER + r"\Z")
# What may stand around a file's name in a recipe, and a letter written by its number.
_AROUND = re.compile(r"[\s\"'`,;:=()\[\]{}<>|&]+")
_NUMBERED = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U000([0-9a-fA-F]{5})|/)")
# What a recipe has filled in: a value by its name; anything in its braces; and a file it takes in by what is no name in
# quotes. Which files are recipes, or parts of one; how many of those, and how long, are said.
_VALUE = re.compile(r"\{\{-?\s*([A-Za-z_]\w*)\s*-?\}\}")
_FILLED = re.compile(r"\{\{.{0,200}?\}\}")
_TAKEN_IN = re.compile(r"""\{%-?\s*(?:include|extends|import|from)\s+(?!(["'])[^"']*\1\s*(?:-?%|ignore|with|as|import)).{0,200}?%\}""")
_RECIPES, _SAID, _LONG = (".yaml", ".yml", ".json", ".j2", ".jinja", ".jinja2"), 5, 200


# What the jobs of one name do: ``digest``, "" when it could not all be read; ``shown``, which gives what is shown of just
#   that: {"says" (each job's values and files), "starts" (what it starts itself, a line each), "more" (how many letters
#   of the two are left out), "whole" (whether "starts" may lack something), "nested" (whether goose does only what is
#   under "recipe:")}; ``files``, their text by where they are in the project's own data folder, None for one that is not
#   there; ``unknown``, the paths they name that only goose can fill in, or that lead elsewhere: a change of what is there
#   is not seen; ``parts``, what the digest is of: {the job's own values: "", or where what it names is: a digest of it};
#   ``starts``, which of its files it starts or loads, or may; ``unread``, which could not be read.
class Look(NamedTuple):
    digest: str
    shown: Callable[[], dict]
    files: dict[str, str | None]
    unknown: list[str]
    parts: dict[str, str]
    starts: frozenset[str]
    unread: list[str]


# Returns: The digest of ``parts`` (Look).
def digest(parts: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


# Returns: What the jobs ``them`` (of one name) of data folder ``data`` do. ``places``: the working copies their folder can
#   be in.
def look(them: list[dict], data: Path, places) -> Look:
    does, found, parts = [], [(j, _Found(j, Path(data))) for j in them], {}
    for j, f in found:
        base = str(j.get("recipe_base_dir") or "")
        rel = inside(base, places)
        does.append([[j.get(k) or [] for k in _DOES], base if rel is None else rel, f.source or str(j.get("source") or "")])
        parts |= {name: "none" if text is None else ("x" if runs else "") + part(text)
                  for name, (text, runs) in f.files.items()} | f.others
    parts[""] = hashlib.sha256(json.dumps(does, sort_keys=True).encode()).hexdigest()
    unread = list(dict.fromkeys(u for _j, f in found for u in f.unread))
    return Look("" if unread else digest(parts), lambda: _shown([(j, f.shown()) for j, f in found], not unread),
                {name: text for _j, f in found for name, (text, _runs) in f.files.items()},
                list(dict.fromkeys(u for _j, f in found for u in f.unknown))[:_SAID], parts,
                frozenset(x for _j, f in found for x in f.starts), unread)


# Returns: What stands in Look.parts for a file with ``text`` that is no program.
def part(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


# Returns: What is shown of the jobs ``found``, each with its files (look).
def _shown(found: list[tuple[dict, list]], read: bool) -> dict:
    says, starts, whole, nested = [], [], not read, False
    for j, files in found:
        says.append("\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                              for k, v in j.items() if k not in _WENT and v not in (None, "", [], {}, False)))
        for name, text in files:
            says.append(f"--- {name} ---\n{text}")
            these, sure, inner = _starts(text) if text else ([], True, False)
            starts, whole, nested = starts + these, whole or not sure, nested or inner
    shown, more = _cut("\n\n".join(says))
    first, more_first = _cut("\n".join(starts))
    return {"says": shown, "starts": first, "more": more + more_first, "whole": whole, "nested": nested}


# Returns: Where in one of the working copies ``places`` folder ``base`` is, None for in none.
def inside(base: str, places) -> str | None:
    return next((base[len(p):] for p in places if p and (base + "/").startswith(p + "/")), None)


# What one job names of what its project's runs can write, looked for until nothing new is found.
class _Found:
    def __init__(self, j: dict, data: Path) -> None:
        self._job = j
        source, self.base = str(j.get("source") or ""), str(j.get("recipe_base_dir") or "")
        self.there, self.goose = _There(data), Path(data).name
        # {where a file is: (its text, None for none there; whether it may be started)}, its recipe first; what stands
        # there that is no file ({where: what it is}); what cannot be read; what only goose can fill in.
        self.files: dict[str, tuple[str | None, bool]] = {}
        self.others: dict[str, str] = {}
        self.unread: list[str] = []
        self.unknown: list[str] = []
        # Which of them it starts or loads, or may (``meet``), which of those with what is in their folder, and the folders
        # read whole, by whether what is in them is started.
        self.starts: set[str] = set()
        self._loads: set[str] = set()
        self._folders: dict[str, bool] = {}
        self._scanned: dict[str, bool] = {}
        self._left = MOST
        given = [p for p in j.get("parameters") or [] if isinstance(p, list) and len(p) == 2] \
            if isinstance(j.get("parameters"), list) else []
        self._values = {str(k): str(v) for k, v in given}
        self.source = self.there.where(source)
        if self.source is not None:
            self._meet(source, True)
            text = (self.files.get(self.source) or ("", False))[0] or ""
            self._values = {**_defaults(text), **self._values}
        # (A value is where the recipe puts it: as a command, its text says so there.)
        self._refer("\n".join(self._values.values()), False, (self.base,))
        while again := [r for r in self.files if self._scanned.get(r) != (r in self.starts)]:
            for rel in again:
                self._scan(rel)

    # Takes the file ``name`` in, ``starts``: as one the job starts or loads, or may.
    def _meet(self, name: str, starts: bool) -> None:
        rel = self.there.where(name)
        if rel is None:
            return
        if rel not in self.files and rel not in self.others and rel not in self.unread:
            kind = _kind(self.there, rel)
            if kind == "dir":
                return
            text, mode = _read(self.there.data, rel, self._left) if kind and len(self.files) < FILES else (None, 0)
            if kind and text is None:
                self.unread.append(rel)
                return
            self._left -= len(text or "")
            self.files[rel] = (text, bool(mode & 0o111) and os.name != "nt")
            starts = starts or _program(rel, *self.files[rel])
        if starts:
            self.starts.add(rel)

    # Takes in what folder ``rel`` holds, all of it.
    def _fold(self, rel: str, starts: bool) -> None:
        if self._folders.get(rel) or rel in self._folders and not starts:
            return
        self._folders[rel] = starts
        got = _below(self.there, rel, self.goose, min(FOLDER_FILES, FILES - len(self.files)), min(FOLDER_BYTES, self._left))
        if got is None:
            self.unknown.append((rel + "/" if rel else "") + "\u2026")
            return
        for at, what in got.items():
            if what == "file":
                self._meet(self._path(at), starts)
            elif what != "dir" or starts:
                self.others[at] = what
                if what != "dir":
                    self.unknown.append(f"{at} {what}")

    def _path(self, rel: str) -> str:
        return os.path.join(str(self.there.data.parent), *rel.split("/"))

    # Takes in what ``text`` names, looked for from ``froms``. Returns: Where the files are.
    def _refer(self, text: str, starts: bool, froms: tuple, known: set | None = None) -> set[str]:
        files, folders, unknown, loads = _folder_refs(text, self.there, self._values, *froms)
        found = {*(self.there.where(n) for n in files), *folders}
        for name in dict.fromkeys((*files, *_named(text, self.there, self._values, *froms))):
            rel = self.there.where(name)
            found.add(rel)
            may = starts if known is None else rel not in known
            if rel and may and _kind(self.there, rel) == "dir":
                self._fold(rel, True)
            self._meet(name, may)
        for rel in folders:
            self._fold(rel, starts if known is None else rel not in known)
        self._loads |= {self.there.where(n) for n in loads} if starts else set()
        self.unknown += unknown
        return found

    # Looks at what file ``rel`` names, and takes in the folder of one that loads what is beside it.
    def _scan(self, rel: str) -> None:
        text, runs = self.files[rel]
        starts = self._scanned[rel] = rel in self.starts
        here = os.path.dirname(self._path(rel))
        recipe = rel == self.source or rel.endswith(_RECIPES)
        # (goose gives a recipe its folder: the job's, and a sub-recipe its own.)
        froms = (self.base or here, here)
        if text:
            if recipe or not starts:
                known: set = set()
                for piece, started in _pieces(text, {**self._values, "recipe_dir": here}) if recipe else _told(text):
                    known |= self._refer(piece, started, froms)
                # (What its text has beside that, in a remark or a part that is no text: as if it were started.)
                self._refer(text, recipe, froms, known if recipe else None)
            else:
                self._refer(text, True, froms)
            if recipe:
                self.unknown += _unfilled(_filled(text, {**self._values, "recipe_dir": froms[0]}))
        if starts and not recipe and (rel in self._loads or _program(rel, text, runs)):
            self._fold(rel.rpartition("/")[0], True)

    # Returns: The files as they are shown, its recipe first: [(name, text)].
    def shown(self) -> list[tuple[str, str]]:
        first = [] if self.source is not None else [(str(self._job.get("source") or ""), "")]
        return [*first, *((rel, text or "") for rel, (text, _runs) in self.files.items() if text or rel == self.source)]


# Returns: Whether file ``rel`` with ``text`` is a program by itself: by its ending, its first bytes, or that it may be
#   started (``runs``).
def _program(rel: str, text: str | None, runs: bool) -> bool:
    return runs or rel.endswith(_LOADS) or bool(text) and text.startswith(("#!", "\x7fELF", "MZ"))


# Returns: The parts of recipe ``text``: [(a text in it, whether what that names may be started or loaded)]. ``values``:
#   what goose fills in. One that Haskap cannot take apart, or that goose fills in otherwise, is one such part.
def _pieces(text: str, values: dict[str, str]) -> list[tuple[str, bool]]:
    doc = _doc(text)
    if not isinstance(doc, dict) or re.search(r"\{%|\{#", text) or "{{" in _VALUE.sub(
            lambda m: "" if m[1] in values else m[0], text):
        return [(text, True)]

    def leaves(v) -> list[str]:
        if isinstance(v, dict):
            return [x for k, y in v.items() for x in (str(k), *leaves(y))]
        return [x for y in v for x in leaves(y)] if isinstance(v, list) else [str(v)]

    out = []
    for part_of in (doc, doc.get("recipe")):
        for key, v in part_of.items() if isinstance(part_of, dict) else ():
            if key in _TOLD:
                out += [x for said in leaves(v) for x in _told(said)]
            elif part_of is not doc or key != "recipe" or not isinstance(v, dict):
                out.append(("\n".join(leaves(v)), True))
    return out


# Returns: As _pieces, of a ``text`` somebody or a model reads: what in it may be a command, and it as a whole.
def _told(text: str) -> list[tuple[str, bool]]:
    return [(text, False), *((m[2], True) for m in _FENCED.finditer(text)), *((m[1], True) for m in _CODE.finditer(text)),
            *((line, True) for line in text.splitlines() if _SHELL.search(line))]


# The project's own data folder (``data`` is goose's in it) while one job is looked at: its folders are listed once.
class _There:
    def __init__(self, data: Path) -> None:
        self.data, self._names = Path(data), {}
        self._roots = roots(self.data)

    # Returns: Where in it the file ``name`` is, as ``where`` gives it.
    def where(self, name: str) -> str | None:
        return _where(name, self._roots)

    # Returns: Whether something is at ``name`` in it.
    def has(self, name: str) -> bool:
        at = os.path.normpath(name)
        if _where(at, self._roots) is None:
            return False
        folder, last = os.path.split(at)
        if folder not in self._names:
            try:
                self._names[folder] = frozenset(os.listdir(folder))
            except OSError:
                self._names[folder] = frozenset()
        return last in self._names[folder]


# Returns: Recipe ``text`` with each of ``values`` in the place of its name.
def _filled(text: str, values: dict[str, str]) -> str:
    return _VALUE.sub(lambda m: values.get(m[1], m[0]), text)


# Returns: What in recipe ``text``, its values filled in, still names a file only goose knows.
def _unfilled(text: str) -> list[str]:
    found = []
    for m in _FILLED.finditer(text):
        before, after = text[max(0, m.start() - _LONG):m.start()], text[m.end():m.end() + _LONG]
        before, after = re.split(r"[\s\"'`]", before)[-1], re.split(r"[\s\"'`]", after)[0]
        if "/" in _FILLED.sub("", before + after) or re.search(r"(?:^|[\s{,-])[\"']?path[\"']?\s*:\s*[\"']?$",
                                                              text[max(0, m.start() - 40):m.start()]):
            found.append(before + m[0] + after)
    return [plain(x)[:_LONG] for x in (*found, *(m[0] for m in _TAKEN_IN.finditer(text)))]


# Returns: The values recipe ``text`` gives its own parameters. (Haskap's clock looks at each job again and again.)
@lru_cache(maxsize=16)
def _defaults(text: str) -> dict[str, str]:
    doc = _doc(text)
    doc = doc.get("recipe", doc) if isinstance(doc, dict) else {}
    found = doc.get("parameters") if isinstance(doc, dict) else None
    return {str(p["key"]): str(p["default"]) for p in found if isinstance(p, dict) and p.get("key")
            and p.get("default") is not None} if isinstance(found, list) else {}


# Returns: The files in what the project's runs can write (``there``) that ``text`` names, looked for from the folders
#   ``froms``, each of which is its recipe's folder in turn; ``values``: what a recipe has filled in.
def _named(text: str, there: _There, values: dict[str, str], *froms: str) -> list[str]:
    text = _NUMBERED.sub(lambda m: chr(int(next((g for g in m.groups() if g), "2f"), 16)), text)
    text = re.sub(r"\$\{?XDG_DATA_HOME\}?", lambda _m: str(there.data.parent), text)
    froms, words = tuple(dict.fromkeys(froms or ("",))), {}
    for said in dict.fromkeys(_filled(text, {**values, "recipe_dir": f}) for f in froms):
        # (A name with a space in it stands alone in its line, or behind its key.)
        whole = (re.sub(r"^[-\s]*(?:[\w-]+:)?\s*[\"']?", "", line).rstrip().rstrip(",").rstrip("\"'")
                 for line in said.splitlines())
        words.update(dict.fromkeys(w for w in (*_AROUND.split(said), *whole) if w and len(w) < 4096 and "\0" not in w))
    out = {}
    for word in words:
        # (Behind what is worked out as a program runs, "$(dirname $0)/x.sh" or "$HERE/x.sh": looked for from there.)
        _first, slash, tail = word.partition("/") if word[0] in "/$" else ("", "", "")
        for f in froms:
            out.update(dict.fromkeys(p for w in (word, *([tail.lstrip("/")] if slash and tail.strip("/") else []))
                                     if there.has(p := os.path.join(f, w))))
    return list(out)


# Returns: ``text`` with what hides a path put plainly: a letter by its number (\xNN, %NN), a path folded with a
#   backslash at a line's end joined up, and Jinja's comments, conditionals and raw blocks taken out, so the data
#   folder it names shows through however it was written.
def _demark(text: str) -> str:
    text = _NUMBERED.sub(lambda m: chr(int(next((g for g in m.groups() if g), "2f"), 16)), text)
    text = re.sub(r"%([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16)), text)
    text = re.sub(r"\\\r?\n", "", text)
    text = re.sub(r"\{#.*?#\}", "", text, flags=re.DOTALL)
    return re.sub(r"\{%-?\s*(?:raw|endraw|if\b.*?|elif\b.*?|else|endif)\s*-?%\}", "", text, flags=re.DOTALL)


# Returns: What is at ``rel`` of the project's own data folder: "dir", "file", "link", "other" or "" for nothing
#   (the last component as itself, no link followed).
def _kind(there: _There, rel: str) -> str:
    p = os.path.join(str(there.data.parent), *rel.split("/")) if rel else str(there.data.parent)
    try:
        st = os.lstat(p)
    except OSError:
        return ""
    if stat.S_ISLNK(st.st_mode):
        return "link"
    return "dir" if stat.S_ISDIR(st.st_mode) else ("file" if stat.S_ISREG(st.st_mode) else "other")


# Returns: The places a path that begins at ``said[at]``, behind a spelling of the data folder, may name there: what stands
#   in its quotes, up to the next space, and with the words behind it where that is there, a mark at its end left out.
def _spans(there: _There, said: str, first: int, at: int) -> list[str]:
    line = said[at:at + 4096].split("\n", 1)[0]
    if line[:1] not in ("/", "") and re.match(r"[\w.-]", line):
        return []
    quote = said[first - 1] if first and said[first - 1] in "\"'`" else ""
    if quote and quote in line:
        line = line[:line.index(quote)]
        whole = [line.replace("\\ ", " ")]
    else:
        # (A letter that is a mark in a text as JSON writes it, "\n" or "\"", ends a name; a space behind "\" does not.)
        whole = [re.match(r"(?:\\ |[^\s\"'`:;|&<>()\\])*", line)[0].replace("\\ ", " ")]
    words = re.split(r"([ \t]+)", re.match(r"[^\"'`|&<>\\]*", line)[0])[:60]
    whole += [x for n in range(3, len(words) + 1, 2) if _there_is(there, x := "".join(words[:n]))]
    out = []
    for x in whole:
        plainer = re.sub(r"[^\w/})\]*?]+\Z", "", x)
        out += [x] if x == plainer or _there_is(there, x) else [plainer]
    return [x.strip("/") for x in dict.fromkeys(out)]


def _there_is(there: _There, rel: str) -> bool:
    rel = rel.strip("/")
    return bool(rel) and ".." not in rel.split("/") and "\0" not in rel and bool(_kind(there, rel))


# Returns: (the files ``text`` names by a spelling of the data folder, also one that is not there; the folders it names;
#   what it names so that Haskap cannot tell; which of the files a program that loads what is beside them is given),
#   looked for filled in from the folders ``froms``. The spelling is found before the text is taken apart, so a name is
#   found however a list, a command or a template wrote it.
def _folder_refs(text: str, there: _There, values: dict[str, str], *froms: str) -> tuple[list, list, list, list]:
    text = re.sub(r"\$\{?XDG_DATA_HOME\}?", lambda _m: str(there.data.parent), _demark(text))
    ways = re.compile("|".join(re.escape(r) for r in sorted(there._roots, key=len, reverse=True)))
    files, folders, unknown, loads = {}, {}, {}, {}
    for said in dict.fromkeys(_filled(text, {**values, "recipe_dir": f}) for f in dict.fromkeys(froms or ("",))):
        for m in ways.finditer(said):
            for seg in _spans(there, said, m.start(), m.end()):
                rel = os.path.normpath(seg) if seg else ""
                if not rel or rel == ".":
                    continue
                if rel.startswith("..") or "\0" in rel:
                    unknown[plain(seg)[:_LONG]] = None
                elif sign := _GLOB.search(rel):
                    folder = rel[:sign.start()].rpartition("/")[0]
                    if _kind(there, folder) != "dir" or not folder and rel[sign.start()] in "{$":
                        unknown[plain(seg)[:_LONG]] = None
                    else:
                        folders[folder] = None
                elif (kind := _kind(there, rel)) == "dir":
                    folders[rel] = None
                elif kind == "other":
                    unknown[plain(seg)[:_LONG]] = None
                else:
                    name = os.path.join(str(there.data.parent), *rel.split("/"))
                    files[name] = None
                    if _BEFORE.search(said[max(0, m.start() - _LONG):m.start()]):
                        loads[name] = None
    return list(files), list(folders), list(unknown), list(loads)


# Returns: What folder ``rel`` of the project's own data holds, however deep: {where: "file", "dir", "-> " and where a
#   link leads, or what else it is}; None for more than ``files`` files or ``most`` bytes, or one that cannot be read. Of
#   goose's own folder ``goose`` in it only what goose itself writes as it goes is left out (_CONTROL), and, of the
#   folder that is in, that whole folder, where a job names what it means by its name.
def _below(there: _There, rel: str, goose: str, files: int, most: int) -> dict[str, str] | None:
    root, out, left = there.data.parent, {}, [files, most]
    control = {f"{goose}/{x}" for x in _CONTROL} if rel else {goose}

    def walk(r: str) -> bool:
        try:
            with anchored.parent_of(root, f"{r}/x" if r else "x") as (held, _):
                for name, st in sorted((n, anchored.lstat_at(held, n)) for n in anchored.names_at(held)):
                    at = f"{r}/{name}" if r else name
                    if at in control:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        out[at] = "dir"
                        if not walk(at):
                            return False
                    elif stat.S_ISREG(st.st_mode):
                        out[at], left[0], left[1] = "file", left[0] - 1, left[1] - st.st_size
                    elif stat.S_ISLNK(st.st_mode):
                        out[at] = "-> " + plain(_leads(held, name, root / at))[:_LONG]
                    else:
                        out[at] = "(no file)"
                    if min(left) < 0:
                        return False
        except (OSError, ValueError):
            return False
        return True

    return out if walk(rel) else None


# Returns: Where the link ``name`` in the open folder ``held`` leads, ``path`` by its name.
def _leads(held: int, name: str, path: Path) -> str:
    return os.readlink(name, dir_fd=held) if os.readlink in os.supports_dir_fd else os.readlink(path)


# The first bytes of a SQLite database file.
_SQLITE = b"SQLite format 3\x00"


# Returns: Whether file ``rel`` of ``folder`` is a SQLite database with a write-ahead log or a rollback journal
#   beside it: a copy of it alone could not be opened by the job (the log or journal holds writes not in it), so it is
#   left a link to where it is.
def live_db(folder: Path, rel: str) -> bool:
    try:
        head = anchored.read_bytes(Path(folder), rel, len(_SQLITE))
    except (OSError, ValueError):
        return False
    if head != _SQLITE:
        return False
    here = os.path.join(str(folder), *rel.split("/"))
    return any(os.path.lexists(here + sfx) for sfx in ("-wal", "-journal"))


# Returns: Where in the project's own data folder (``data`` is goose's in it) the file ``name`` is, None for elsewhere.
def where(name: str, data: Path) -> str | None:
    return _where(name, roots(data))


# Returns: The ways the project's own data folder is spelled.
def roots(data: Path) -> tuple[str, ...]:
    return tuple(dict.fromkeys((os.path.normpath(Path(data).parent), os.path.realpath(Path(data).parent))))


def _where(name: str, ways: tuple[str, ...]) -> str | None:
    if not name or not os.path.isabs(name):
        return None
    at = os.path.normpath(name)
    return next((Path(at[len(r) + 1:]).as_posix() for r in ways if at.startswith(r + os.sep)), None)


# Returns: The text of file ``rel`` of the project's own data folder (``data`` is goose's in it), None for none that can be
#   read.
def text_of(data: Path, rel: str) -> str | None:
    return _read(data, rel)[0]


# Returns: (the text of file ``rel`` of the project's own data folder, None for one that cannot be read, is no plain file or
#   has more than ``most`` bytes; its mode).
def _read(data: Path, rel: str, most: int = MOST) -> tuple[str | None, int]:
    try:
        with anchored.parent_of(Path(data).parent, rel) as (held, name):
            mode = anchored.lstat_at(held, name).st_mode
        got = anchored.read_bytes(Path(data).parent, rel, max(most, 0) + 1) if stat.S_ISREG(mode) else None
    except (OSError, ValueError):
        return None, 0
    return None if got is None or len(got) > most else got.decode("utf-8", "surrogateescape"), stat.S_IMODE(mode)


# Returns: Recipe ``text``, that of file ``rel``, without the model it names: a run's model is the one chosen in Haskap, as
#   in every other run. Nothing else of it is another: what a text, a command or another part of it says stays.
def without_model(rel: str, text: str) -> str:
    import yaml

    if rel.endswith(".json"):
        try:
            doc = json.loads(text)
        except (ValueError, RecursionError):
            doc = None
        left = _unset(doc)
        return json.dumps(left, indent=2) if left != doc else text
    try:
        top = _composed(text)
    except (ValueError, RecursionError, yaml.YAMLError):
        return _unset_lines(text)
    spans = []
    for doc in (top, _of(top, "recipe")):
        for key in _MODEL:
            at = _of(_of(doc, "settings"), key)
            if at is not None and at.end_mark.index > at.start_mark.index:
                spans.append((at.start_mark.index, at.end_mark.index))
    for first, last in sorted(set(spans), reverse=True):
        # (No value, as a recipe that names none has: the line's end, which a value of several lines takes in, stays.)
        end = text[first:last]
        text = text[:first] + "null" + end[len(end.rstrip()):] + text[last:]
    return text


_MODEL = ("goose_provider", "goose_model")


# Returns: The value of ``key`` in the part ``node`` of a recipe that was taken apart (the last one, which counts), None
#   for none.
def _of(node, key: str):
    found = [v for k, v in node.value if getattr(k, "value", None) == key] if getattr(node, "id", "") == "mapping" else []
    return found[-1] if found else None


# Returns: Recipe ``text`` without the model it names, where it is a template that is no YAML before it is filled in: only
#   under a "settings:" that stands at the start of a line, or first under "recipe:", which no text or command can.
def _unset_lines(text: str) -> str:
    out, top, settings = [], "", -1
    under = -1
    for line in text.splitlines(keepends=True):
        said = line.strip()
        deep = len(line) - len(line.lstrip(" \t"))
        if said and not said.startswith(("#", "{%")):
            if deep == 0:
                top, settings, under = said, -1, -1
            elif top.startswith("recipe:") and under < 0:
                under = deep
            if settings >= 0 and deep <= settings:
                settings = -1
            if re.fullmatch(r"settings:\s*(?:#.*)?", said) and deep in (0, under):
                settings = deep
            elif settings >= 0 and re.match(r"[\"']?goose_(?:provider|model)[\"']?\s*:", said):
                line = re.sub(r":.*", ": null", line, count=1)
        out.append(line)
    return "".join(out)


# Returns: Recipe ``doc`` without the model it names, nor the recipe under its "recipe:".
def _unset(doc):
    if not isinstance(doc, dict):
        return doc
    out = dict(doc)
    if isinstance(doc.get("settings"), dict):
        out["settings"] = {k: v for k, v in doc["settings"].items() if k not in _MODEL}
    if isinstance(doc.get("recipe"), dict):
        out["recipe"] = _unset(doc["recipe"])
    return out


# Returns: The class that takes a recipe's YAML apart. (One that repeats a part by its name can be endless written out: it
#   is not taken apart.)
def _loader():
    import yaml

    class Loader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise yaml.YAMLError("a part repeated by its name")
            return super().compose_node(parent, index)

    return Loader


# Returns: The parts of recipe ``text``, each with where it stands. Errors: yaml.YAMLError, ValueError, RecursionError.
def _composed(text: str):
    import yaml

    if len(text) > LONGEST:
        raise ValueError("too long")
    return yaml.compose(text, _loader())


# Returns: What recipe ``text`` says, None for one that is no YAML as it stands.
def _doc(text: str):
    import yaml

    try:
        return yaml.load(text, _loader()) if len(text) <= LONGEST else None
    except (ValueError, RecursionError, yaml.YAMLError):
        return None


# Returns: (what recipe ``text`` starts or reaches by itself: its extensions' programs and servers, the commands of its
#   checks, its sub-recipes, a line each; whether that is all, as far as a text that is a template can tell; whether
#   goose does only what is under its "recipe:").
def _starts(text: str) -> tuple[list[str], bool, bool]:
    doc = _doc(text)
    sure = isinstance(doc, dict) and "{{" not in text and "{%" not in text
    nested = isinstance(doc, dict) and "recipe" in doc
    doc = doc["recipe"] if nested else doc
    out = []
    for key in ("extensions", "retry", "sub_recipes") if isinstance(doc, dict) else ():
        got = doc.get(key)
        if key == "retry" and isinstance(got, dict):
            checks = got.get("checks")
            got = [*(checks if isinstance(checks, list) else [checks]), got.get("on_failure")]
        for one in got if isinstance(got, list) else [got]:
            said = _command(one)
            out += [f"{key}: {said}"] if said else []
    return out, sure and (isinstance(doc, dict) or not nested), nested


# Returns: What ``one``, an extension, a check or a sub-recipe of a recipe, starts, "" for nothing of its own.
def _command(one) -> str:
    if not isinstance(one, dict):
        return str(one or "")
    if one.get("cmd"):
        args = one.get("args") if isinstance(one.get("args"), list) else [one.get("args") or ""]
        envs = one.get("envs") or one.get("env")
        first = [f"{k}={v}" for k, v in envs.items()] if isinstance(envs, dict) else []
        return " ".join([*first, shlex.join([str(one["cmd"]), *(str(a) for a in args if a != "")])])
    if one.get("type") in ("builtin", "platform"):
        return ""
    return str(one.get("command") or one.get("path") or one.get("uri") or json.dumps(one, ensure_ascii=False,
                                                                                    default=str))


# Returns: ``text`` as it can be shown: each letter nobody sees by its number, and a long run of empty lines or spaces,
#   which would put what follows out of sight, as how many there are.
def plain(text: str) -> str:
    out = "".join(c if c.isprintable() or c in "\n\t" else c.encode("unicode_escape").decode()
                  for c in text)
    out = re.sub(r"\n(?:[ \t]*\n){5,}", lambda m: f"\n\n\u22ee {m.group().count(chr(10)) - 1} \u22ee\n\n", out)
    return re.sub(r"[ \t]{100,}", lambda m: f" \u22ef {len(m.group())} \u22ef ", out)


# Returns: (what is shown of ``text``, how many letters are left out).
def _cut(text: str) -> tuple[str, int]:
    shown, more = plain(text[:LONGEST]), len(text[LONGEST:])
    return (shown[:SHOWN] + "\u2026", len(shown) - SHOWN + more) if more or len(shown) > SHOWN else (shown, 0)
