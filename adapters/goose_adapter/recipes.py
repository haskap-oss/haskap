# adapters/goose_adapter/recipes.py
# Purpose: What one of goose's scheduled jobs does, read once: a digest of it, by which Haskap sees that a run changed
#   it (kept.py), and what the person is shown of it before they turn it on. Both cover the job's own values (its
#   times, its recipe's parameters, the folder its recipe finds files in) and every file it names that lies where a
#   later run of the project can write: its recipe, wherever in the project's own data folder it is, and the files
#   that names there. A recipe is a template goose fills in, so what it starts is named as far as its text tells, and
#   the text is shown as it is.
# Used by: adapters/goose_adapter/kept.py; tests/entries/test_goose_own_runs.py.

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from collections.abc import Callable
from pathlib import Path

from harness.runtime import anchored

# What of a job goose obeys. (A field a later goose adds is shown, and makes no job wait.)
_DOES = ("cron", "parameters")
# What goose notes in a job of how its runs went, and what is not shown as one of its values.
_WENT = ("last_run", "currently_running", "current_session_id", "process_start_time", "paused", "id")
# How many letters are shown of a job; how many files, and of how many bytes together, are read for one; and how long a
# text is taken apart to be shown (goose schedules no longer recipe).
SHOWN, FILES, MOST, LONGEST = 20_000, 200, 16 << 20, 1 << 20
# What may stand around a file's name in a recipe, and a letter written by its number.
_AROUND = re.compile(r"[\s\"'`,;:=()\[\]{}<>|&]+")
_NUMBERED = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U000([0-9a-fA-F]{5})|/)")


# Returns: (a digest of what the jobs ``them`` (of one name) of data folder ``data`` do, "" when it could not all be read;
#   what gives what is shown of just that: {"says" (each job's values and files), "starts" (what it starts itself, a
#   line each), "more" (how many letters of the two are left out), "whole" (whether "starts" may lack something),
#   "nested" (whether goose does only what is under "recipe:")}). ``places``: the working copies its folder can be in.
def look(them: list[dict], data: Path, places) -> tuple[str, Callable[[], dict]]:
    does, found = [], [(j, *_files(j, Path(data))) for j in them]
    for j, files, _read in found:
        base = str(j.get("recipe_base_dir") or "")
        rel = inside(base, places)
        does.append([[j.get(k) or [] for k in _DOES], base if rel is None else rel,
                     [(name, hashlib.sha256(without_model(name, text).encode("utf-8", "surrogateescape")).hexdigest())
                      for name, text in files]])
    read = all(r for _j, _files, r in found)
    digest = hashlib.sha256(json.dumps(does, sort_keys=True).encode()).hexdigest() if read else ""
    return digest, lambda: _shown([(j, files) for j, files, _r in found], read)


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
#   each could be read). One that is a link, is no plain file or is too large could not.
def _files(j: dict, data: Path) -> tuple[list[tuple[str, str]], bool]:
    source, base = str(j.get("source") or ""), str(j.get("recipe_base_dir") or "")
    out, seen, read, left = [], set(), True, MOST
    names = [source, *_named(json.dumps(j.get("parameters") or [], ensure_ascii=False), data, base)]
    while names:
        name = names.pop(0)
        rel = where(name, data)
        if rel is None or rel in seen:
            continue
        seen.add(rel)
        text = _text(name, rel, data, left) if len(out) < FILES else None
        left -= len(text or "")
        if text is None:
            read = False
        elif text or rel == where(source, data):
            out.append((rel, text))
            names += _named(text, data, base, os.path.dirname(name))
    if where(source, data) is None:
        out.insert(0, (source, ""))
    return out, read


# Returns: The files in what the project's runs can write that ``text`` names, looked for from the folders ``froms``.
def _named(text: str, data: Path, *froms: str) -> list[str]:
    text = _NUMBERED.sub(lambda m: chr(int(next((g for g in m.groups() if g), "2f"), 16)), text)
    text = re.sub(r"\$\{?XDG_DATA_HOME\}?", lambda _m: str(Path(data).parent), text)
    # (A name with a space in it stands alone in its line, or behind its key.)
    whole = (re.sub(r"^[-\s]*(?:[\w-]+:)?\s*[\"']?|[\"']?,?\s*$", "", line) for line in text.splitlines())
    out = []
    for word in dict.fromkeys((*_AROUND.split(text), *whole)):
        if word and len(word) < 4096 and "\0" not in word:
            out += [p for f in dict.fromkeys(froms or ("",)) if where(p := os.path.join(f, word), data)]
    return out


# Returns: Where in the project's own data folder (``data`` is goose's in it) the file ``name`` is, None for elsewhere.
def where(name: str, data: Path) -> str | None:
    root = Path(data).parent
    if not name or not os.path.isabs(name):
        return None
    at = Path(os.path.normpath(name))
    return next((at.relative_to(r).as_posix() for r in dict.fromkeys((root, root.resolve()))
                 if at != r and at.is_relative_to(r)), None)


# Returns: The text of file ``rel`` of the project's own data folder, "" for none there or a folder, None for one that
#   is there and cannot be read, or has more than ``most`` bytes.
def _text(name: str, rel: str, data: Path, most: int = MOST) -> str | None:
    try:
        got = anchored.read_bytes(Path(data).parent, rel, max(most, 0) + 1)
    except (OSError, ValueError):
        return "" if os.path.isdir(name) and os.path.realpath(name) == os.path.join(
            os.path.realpath(Path(data).parent), *rel.split("/")) else None
    return None if got is not None and len(got) > most else (got or b"").decode("utf-8", "surrogateescape")


# Takes the model a scheduled recipe names out of its file ``source`` names: a run's model is the one chosen in
#   Haskap, as in every other run. (A run writes that name: it is taken as it is spelled, in the project's own data
#   folder, and read and written from there with no link followed.)
# Returns: Whether it names such a file.
def unmodelled(source: str, data: Path) -> bool:
    rel = where(source, data)
    text = _text(source, rel, data) if rel else ""
    if not text:
        return False
    new = without_model(rel, text)
    if new != text:
        anchored.put_bytes(Path(data).parent, rel, new.encode("utf-8", "surrogateescape"), mode=0o600)
    return True


# Returns: ``text``, that of recipe file ``rel``, without the model it names.
def without_model(rel: str, text: str) -> str:
    if rel.endswith(".json"):
        try:
            doc = json.loads(text)
        except (ValueError, RecursionError):
            doc = None
        left = _unset(doc)
        return json.dumps(left, indent=2) if left != doc else text
    new = re.sub(r"(?m)^[ \t]+goose_(?:provider|model)[ \t]*:.*\n?", "", text)
    return re.sub(r"(?m)^settings:[ \t]*\n(?![ \t])", "", new)


# Returns: Recipe ``doc`` without the model it names, nor the recipe under its "recipe:".
def _unset(doc):
    if not isinstance(doc, dict):
        return doc
    out = dict(doc)
    if isinstance(doc.get("settings"), dict):
        out["settings"] = {k: v for k, v in doc["settings"].items() if k not in ("goose_provider", "goose_model")}
    if isinstance(doc.get("recipe"), dict):
        out["recipe"] = _unset(doc["recipe"])
    return out


# Returns: (what recipe ``text`` starts or reaches by itself: its extensions' programs and servers, the commands of its
#   checks, its sub-recipes, a line each; whether that is all, as far as a text that is a template can tell; whether
#   goose does only what is under its "recipe:").
def _starts(text: str) -> tuple[list[str], bool, bool]:
    import yaml

    # (One that repeats a part by its name can be endless written out: it is not taken apart.)
    class Loader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise yaml.YAMLError("a part repeated by its name")
            return super().compose_node(parent, index)

    try:
        doc = yaml.load(text, Loader) if len(text) <= LONGEST else None
    except (ValueError, RecursionError, yaml.YAMLError):
        doc = None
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
