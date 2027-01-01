# adapters/goose_adapter/recipes.py
# Purpose: What one of goose's scheduled jobs does, read once: a digest of it, by which Haskap sees that a run changed
#   it (kept.py), and what the person is shown of it before they turn it on. Both cover the job's own values (its
#   times, its recipe's parameters, the folder its recipe finds files in) and every file it names that lies where a
#   later run of the project can write: its recipe, wherever in the project's own data folder it is, and the files
#   that names there, each byte of them. A recipe is a template goose fills in, so what it starts is named as far as its
#   text tells, and the text is shown as it is; a path Haskap cannot fill in is said to be one (Look.unknown).
# Used by: adapters/goose_adapter/kept.py, taken.py; tests/entries/test_goose_own_runs.py.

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
# The extensions of a program that loads what is beside it (its own folder goes into the digest, not the file alone).
_LOADS = (".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".cjs", ".rb", ".pl", ".lua", ".ps1", ".r")
# Stands in a digest for a data file the job's own scheduled run wrote, in the place of its bytes, so its own writing
# is no change (point: a job that keeps a journal of its own runs on by itself).
_AGREED = "=the job's own="
# What names a file only goose can fill in, and what spells a glob: a folder Haskap reads whole stands for it.
_GLOB = re.compile(r"[*?\[\]]")
# goose's and Haskap's own files in the data folder, left out of a folder's digest: they change on their own (a run's
# schedules, Haskap's notes, goose's sessions and keys), not by a change the person should see.
_CONTROL = re.compile(r"(?:^|/)(?:haskap[^/]*|schedule\.json|secrets\.yaml)$|(?:^|/)sessions(?:/|$)")
# Where a path a job names ends in a text: at a space, a quote, or a shell or list mark.
_ENDS = re.compile(r"[^\s\"'`:;|&<>\n\r]*")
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
#   under "recipe:")}; ``files``, their text by where they are in the project's own data folder; ``unknown``, the paths
#   they name that only goose can fill in: a change of what is there is not seen.
class Look(NamedTuple):
    digest: str
    shown: Callable[[], dict]
    files: dict[str, str]
    unknown: list[str]
    # {where it is: a digest of it} for each plain data file the job names that nothing loads as a program or recipe:
    # what the person agrees to when they turn the job on, so the job's own later writing of it is no change (``agreed``).
    data_hashes: dict[str, str]


# Returns: What the jobs ``them`` (of one name) of data folder ``data`` do. ``places``: the working copies their folder can
#   be in.
def look(them: list[dict], data: Path, places, agreed: dict[str, str] | None = None) -> Look:
    agreed = agreed or {}
    does, found, data_hashes = [], [(j, *_files(j, Path(data))) for j in them], {}
    for j, files, _read, _unknown, fold in found:
        base = str(j.get("recipe_base_dir") or "")
        rel, src = inside(base, places), where(str(j.get("source") or ""), Path(data))
        hashes = []
        for name, text in files:
            h = hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()
            # A plain data file the job's own scheduled run wrote (agreed) and nothing loads as a program or recipe does
            # not change the digest: its bytes count as agreed from the bringing-back, so its schedule runs on by itself.
            data_file = name != src and not name.endswith((*_RECIPES, *_LOADS))
            if data_file:
                data_hashes[name] = h
            hashes.append((name, _AGREED if data_file and agreed.get(name) == h else h))
        does.append([[j.get(k) or [] for k in _DOES], base if rel is None else rel, hashes, fold])
    read = all(r for _j, _files, r, _u, _f in found)
    digest = hashlib.sha256(json.dumps(does, sort_keys=True).encode()).hexdigest() if read else ""
    return Look(digest, lambda: _shown([(j, files) for j, files, _r, _u, _f in found], read),
                {name: text for _j, files, _r, _u, _f in found for name, text in files if text},
                list(dict.fromkeys(u for _j, _files, _r, unknown, _f in found for u in unknown))[:_SAID],
                data_hashes)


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


# Returns: (the files job ``j`` names in what the project's runs can write, its recipe first: [(name, text)]; whether
#   each could be read; the paths it names that only goose can fill in). One that is a link, is no plain file or is too
#   large could not be read.
def _files(j: dict, data: Path) -> tuple[list[tuple[str, str]], bool, list[str], list[tuple[str, str]]]:
    source, base = str(j.get("source") or ""), str(j.get("recipe_base_dir") or "")
    there, out, seen, read, left, unknown, folders = _There(data), [], set(), True, MOST, [], {}
    given = [p for p in j.get("parameters") or [] if isinstance(p, list) and len(p) == 2] \
        if isinstance(j.get("parameters"), list) else []
    values = {str(k): str(v) for k, v in given}

    # The files and folders ``text`` names by a data-folder spelling, added to what is looked at (folder_refs).
    def also(text: str, *froms: str) -> list[str]:
        more, these, said = _folder_refs(text, there, values, *froms)
        folders.update(these)
        unknown.extend(said)
        return more

    params = json.dumps(j.get("parameters") or [], ensure_ascii=False)
    names = [source, *_named(params, there, {}, base), *also(params, base)]
    while names:
        name = names.pop(0)
        rel = there.where(name)
        if rel is None or rel in seen:
            continue
        seen.add(rel)
        text = _text(name, rel, data, left) if len(out) < FILES else None
        left -= len(text or "")
        if text is None:
            read = False
        elif text or rel == there.where(source):
            out.append((rel, text))
            if name == source:
                values = {**_defaults(text), **values}
            # (goose gives a recipe its folder: the job's, and a sub-recipe its own.)
            froms = (base or os.path.dirname(name), os.path.dirname(name))
            names += [*_named(text, there, values, *froms), *also(text, *froms)]
            if name == source or rel.endswith(_RECIPES):
                unknown += _unfilled(_filled(text, {**values, "recipe_dir": froms[0]}))
    if there.where(source) is None:
        out.insert(0, (source, ""))
    fold = []
    for rel in sorted(folders):
        digest = _folder_digest(there, rel)
        if digest is None:
            unknown.append((rel + "/" if rel else "") + "\u2026")
        else:
            fold.append((rel, digest))
    return out, read, unknown, fold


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


# Returns: The deepest folder of the project's own data that is a prefix of ``rel`` ("" for the data folder itself).
def _existing_dir(there: _There, rel: str) -> str:
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    while parts:
        at = "/".join(parts)
        if _kind(there, at) == "dir":
            return at
        parts.pop()
    return ""


# Returns: How the path ``seg`` (what stands after a data-folder mark) names something in the data: ("file", where) for
#   a plain file (read as one of the job's); ("folder", where) for a folder read whole into the digest (a folder it
#   names, a glob, a not-yet file, or a program that loads what is beside it); ("unknown", text) for one outside or a
#   link; None for nothing to note.
def _classify(there: _There, seg: str) -> tuple[str, str] | None:
    rel0 = seg.strip().lstrip("/")
    if not rel0:
        return None
    if _GLOB.search(rel0):
        before = rel0[:_GLOB.search(rel0).start()]
        folder = before.rsplit("/", 1)[0] if "/" in before else ""
        return ("folder", folder) if _kind(there, folder) == "dir" else ("unknown", seg.strip())
    rel = there.where(os.path.join(str(there.data.parent), rel0))
    if rel is None:
        return ("unknown", seg.strip())
    kind = _kind(there, rel)
    if kind == "dir":
        return ("folder", rel)
    if kind == "file":
        return ("folder", rel.rsplit("/", 1)[0]) if rel.endswith(_LOADS) and "/" in rel \
            else ("file", os.path.join(str(there.data.parent), *rel.split("/")))
    if kind in ("link", "other"):
        return ("unknown", seg.strip())
    # Nothing is there yet: its folder is read whole, so making the file it names is seen.
    return ("folder", _existing_dir(there, rel.rsplit("/", 1)[0] if "/" in rel else ""))


# Returns: (the files ``text`` names by a data-folder spelling, decoded; the folders it names to read whole; the
#   references Haskap cannot tell), looked for filled in from the folders ``froms``. The spelling of the data folder is
#   put by a mark before the text is taken apart, so a name is found however a list, a command or a template wrote it.
def _folder_refs(text: str, there: _There, values: dict[str, str], *froms: str) -> tuple[list[str], dict, list[str]]:
    text = re.sub(r"\$\{?XDG_DATA_HOME\}?", lambda _m: str(there.data.parent), _demark(text))
    roots_re = re.compile("|".join(re.escape(r) for r in sorted(there._roots, key=len, reverse=True)))
    files, folders, unknown = {}, {}, []
    for said in dict.fromkeys(_filled(text, {**values, "recipe_dir": f}) for f in dict.fromkeys(froms or ("",))):
        for m in roots_re.finditer(said):
            got = _classify(there, _ENDS.match(said, m.end()).group())
            if got is None:
                continue
            kind, val = got
            if kind == "file":
                files[val] = None
            elif kind == "folder":
                folders[val] = None
            else:
                unknown.append(plain(val)[:_LONG])
    return list(files), folders, unknown


# Returns: A digest of every byte of folder ``rel`` of the project's own data, so any change in it is seen; None when
#   it holds more than the bound (FOLDER_FILES, FOLDER_BYTES) or a link is in the way: then it is said to be one
#   Haskap cannot tell.
def _folder_digest(there: _There, rel: str) -> str | None:
    root, h, count, total = there.data.parent, hashlib.sha256(), [0], [0]

    def walk(r: str) -> bool:
        try:
            with anchored.parent_of(root, f"{r}/x" if r else "x") as (held, _):
                found = {n: anchored.lstat_at(held, n).st_mode for n in anchored.names_at(held)}
        except (OSError, ValueError):
            return False
        for name, mode in sorted(found.items()):
            at = f"{r}/{name}" if r else name
            if _CONTROL.search(at):
                continue
            if stat.S_ISLNK(mode):
                h.update(b"l\0" + at.encode("utf-8", "surrogateescape") + b"\0")
            elif stat.S_ISDIR(mode):
                h.update(b"d\0" + at.encode("utf-8", "surrogateescape") + b"\0")
                if not walk(at):
                    return False
            elif stat.S_ISREG(mode):
                count[0] += 1
                if count[0] > FOLDER_FILES:
                    return False
                try:
                    got = anchored.read_bytes(root, at, FOLDER_BYTES - total[0] + 1) or b""
                except (OSError, ValueError):
                    return False
                total[0] += len(got)
                if total[0] > FOLDER_BYTES:
                    return False
                h.update(b"f\0" + at.encode("utf-8", "surrogateescape") + b"\0" + hashlib.sha256(got).digest())
            else:
                h.update(b"o\0" + at.encode("utf-8", "surrogateescape") + b"\0")
        return True

    return h.hexdigest() if walk(rel) else None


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


# Returns: The text of file ``rel`` of the project's own data folder, "" for none there or a folder, None for one that
#   is there and cannot be read, or has more than ``most`` bytes.
def _text(name: str, rel: str, data: Path, most: int = MOST) -> str | None:
    try:
        got = anchored.read_bytes(Path(data).parent, rel, max(most, 0) + 1)
    except (OSError, ValueError):
        return "" if os.path.isdir(name) and os.path.realpath(name) == os.path.join(
            os.path.realpath(Path(data).parent), *rel.split("/")) else None
    return None if got is not None and len(got) > most else (got or b"").decode("utf-8", "surrogateescape")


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
