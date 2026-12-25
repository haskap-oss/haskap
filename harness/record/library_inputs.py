# harness/record/library_inputs.py
# Purpose: Library items handed to a run: the kind of an item's file (harness.entries.kinds),
#   finding items by words, kind and age, which input of a step's entry point takes an item
#   (its manifest's declared inputs), the plain refusal when no step takes one, the read-only
#   copies a run is given, staging those copies into one step's inputs folder, and the copies
#   Haskap's document readers read in a conversation.
# Used by: harness.ui.library_view (each item's kind), harness.ui.plan_runs (matching a plan's
#   steps, the copies at Start), harness.ui.agents_routes (items sent with a message),
#   harness.haskap_agents.tools (find_library), harness.haskap_agents.planner (the
#   conversation's items, and their copies for its readers), harness.host.graph (staging a
#   step's copies), harness.entries.run (what each file is, in the task), harness.ui.plan_graph
#   (a step's Takes), tests/record/test_library_inputs.py,
#   tests/entries/test_library_files_in_jail.py.
#
# An item is matched by kind, never by its name: a step takes it when its entry point declares
# an input of that kind, or of a kind it satisfies (kinds.satisfies), or a folder of any files
# (an input of kind "files"), else its input of files from the person's Library (the input
# named "library", harness.entries.manifest.LIBRARY_INPUT: every host agent, the skill packs
# that run on them, and the coding agents that read files declare it). A file whose kind
# Haskap has no name for (a spreadsheet, an archive) is taken only by such a files input; a
# step with none (a scanner of the working copy) takes nothing. Items are always copied: the
# run's copy is in
# its own folder (read-only files), the step's copy is made again from it
# in the step's inputs folder, and the adapter binds that folder read-only. The Library's own
# file is never given to a run.

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import threading
import time
import unicodedata
from pathlib import Path

from harness.runtime import file_lock

# The most Library items one conversation holds for its next run.
MAX_ITEMS = 10
# The most items find_library returns.
MAX_FOUND = 10
# A Library item's id: the sha256 of its bytes.
ITEM_ID = re.compile(r"^[0-9a-f]{64}$")

# The kind of a file by its extension, for the kinds an entry point can take as an input.
_KIND_BY_EXT: dict[str, str] = {
    **dict.fromkeys(("pdf",), "pdf"),
    **dict.fromkeys(("png", "jpg", "jpeg", "webp", "gif", "svg"), "image"),
    **dict.fromkeys(("pptx",), "deck"),
    **dict.fromkeys(("docx",), "word"),
    **dict.fromkeys(("wav", "mp3", "ogg", "flac", "m4a"), "audio"),
    **dict.fromkeys(("mp4", "webm", "mov"), "video"),
    **dict.fromkeys(("glb", "blend"), "3d-model"),
    **dict.fromkeys(("md", "markdown", "txt", "rst"), "document"),
    **dict.fromkeys(("json", "jsonl", "csv", "tsv"), "data"),
    **dict.fromkeys(("sarif",), "scan-findings"),
    **dict.fromkeys(("tex", "bib"), "latex-source"),
    **dict.fromkeys(("step", "stp"), "cad-model"),
    **dict.fromkeys(("dot", "mmd"), "diagram-source"),
}
# What a file with no kind is called, by its extension.
_PLAIN_BY_EXT: dict[str, str] = {
    **dict.fromkeys(("xlsx", "xlsm", "xls", "ods"), "spreadsheet"),
    **dict.fromkeys(("zip", "tar", "gz", "tgz", "bz2", "xz", "7z"), "archive"),
    **dict.fromkeys(("sqlite", "sqlite3", "db"), "database"),
    **dict.fromkeys(("odt", "doc", "rtf"), "text document"),
    **dict.fromkeys(("html", "htm"), "web page"),
    **dict.fromkeys(("py", "js", "ts", "css", "yaml", "yml", "sh", "c", "h", "rs", "go",
                     "java"), "code file"),
}
# Kinds an item recorded by a run keeps as its own (a run's report is a report).
_RUN_KINDS_KEPT = frozenset({"report", "plan", "analysis", "assessment", "pdf", "image", "deck",
                             "word", "audio", "video", "3d-model", "document", "data",
                             "scan-findings", "latex-source", "cad-model", "diagram-source",
                             "figure", "diagram", "paper"})

# Where the Library is read from: (host runs folders, tickets root) as registered by the UI
#   server; Haskap's own places when none were.
_PLACES: list[tuple[tuple[Path, ...], Path]] = []
_LOCK = threading.Lock()


# Registers where the Library is read from: the host runs folders and the tickets folder (the
#   UI server does, as harness.ui.library_view reads them).
def register(runs_roots, tickets_root) -> None:
    group = (tuple(Path(p) for p in runs_roots if p), Path(tickets_root))
    with _LOCK:
        _PLACES[:] = [group]


# Returns: (host runs folders, tickets root) the Library is read from.
def places() -> tuple[list[Path], Path]:
    with _LOCK:
        if _PLACES:
            roots, tickets = _PLACES[0]
            return list(roots), tickets
    from harness import paths
    from harness.host import cli

    return [cli.runs_root()], paths.resolve("tickets")


# Returns: Every Library item (harness.record.library.index) from ``places``.
def index(where: tuple[list[Path], Path] | None = None) -> list[dict]:
    from harness.record import library

    roots, tickets = where or places()
    return library.index(roots, tickets)


def _ext(name: str) -> str:
    low = Path(str(name or "")).name.lower()
    return low.rsplit(".", 1)[1] if "." in low else ""


# Returns: The kind id of Library item ``row``'s file (harness.entries.kinds), or "" when Haskap
#   has none for it: the kind a run recorded it as, when an input can take that kind; else
#   by its file's extension.
def kind_of(row: dict) -> str:
    recorded = str(row.get("kind") or "")
    if recorded in _RUN_KINDS_KEPT:
        return recorded
    return _KIND_BY_EXT.get(_ext(str(row.get("name") or "")), "")


# Returns: What item ``row``'s file is, as a noun with its article for a sentence ("a PDF",
#   "a spreadsheet", "data").
def words_of(row: dict) -> str:
    from harness.entries import kinds

    kid = kind_of(row)
    if kid:
        return kinds.words(kid)
    plain = _PLAIN_BY_EXT.get(_ext(str(row.get("name") or "")), "file")
    return ("an " if plain[:1] in "aeiou" else "a ") + plain


# Returns: The short name of what item ``row``'s file is, for a filter or a chip ("PDF",
#   "Spreadsheet", "Image").
def kind_name(row: dict) -> str:
    from harness.entries import kinds

    kid = kind_of(row)
    if kid:
        k = kinds.get(kid)
        return k.name if k is not None else kid
    plain = _PLAIN_BY_EXT.get(_ext(str(row.get("name") or "")), "file")
    return plain[:1].upper() + plain[1:]


# Returns: Item ``row`` as a conversation keeps it: {"id", "name", "kind" (its kind id or ""),
#   "kind_name", "words", "size", "date", "from" (where it came from, in words)}.
def brief(row: dict) -> dict:
    uses = row.get("uses") or []
    return {"id": str(row["id"]), "name": str(row.get("name") or ""), "kind": kind_of(row),
            "kind_name": kind_name(row), "words": words_of(row), "size": int(row.get("size") or 0),
            "date": str(row.get("date") or ""),
            "from": str((uses[0] if uses else {}).get("title") or "")}


# Returns: ``n`` bytes in words ("2.1 MB").
def size_words(n: int) -> str:
    v, units = float(n or 0), ["B", "KB", "MB", "GB", "TB"]
    i = 0
    while v >= 1024 and i < len(units) - 1:
        v /= 1024
        i += 1
    return f"{v:.0f} {units[i]}" if v >= 10 or i == 0 else f"{v:.1f} {units[i]}"


# Words a search for an item ignores: they say nothing of its name or kind.
_STOP = frozenset({"a", "an", "the", "my", "our", "your", "of", "from", "for", "to", "in", "on",
                   "last", "this", "that", "week", "weeks", "week's", "month", "month's",
                   "year", "year's", "yesterday", "today", "recent", "latest", "new", "old",
                   "file", "files", "use", "with", "and", "or", "me", "it"})


# Returns: Searchable text in the same form for the query and the Library's records.
def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text.casefold()).replace("’", "'")


# Returns: The words that identify an item. Keep combining marks with their letters
#   and punctuation inside filenames. One character can be a whole word, as in 猫.
def _terms(words: str) -> list[str]:
    text = "".join(c if c.isalnum() or c in "._'-" or unicodedata.category(c).startswith("M")
                   else " " for c in _fold(words))
    terms = []
    for word in text.split():
        term = word.strip("._'-")
        if not term or term in _STOP or (len(term) == 1 and term.isascii()):
            continue
        # Match "Alex's" and "reports" without shortening "CSS" to "c" or "class" to "cla".
        if term.endswith("'s"):
            term = term[:-2]
        elif term.isascii() and term.isalpha() and len(term) > 3 and not term.endswith("ss"):
            term = term.removesuffix("s")
        terms.append(term)
    return terms


# Returns: The item's searchable names, type and sources.
def _haystack(row: dict) -> str:
    uses = row.get("uses") or []
    return _fold(" ".join([
        str(row.get("name") or ""), str(row.get("kind") or ""), kind_name(row),
        words_of(row), str(row.get("label") or ""),
        *(str(u.get("title") or "") for u in uses),
        *(str(u.get("run_id") or "") for u in uses),
        *(str(u.get("conversation_id") or "") for u in uses)]))


def _age_days(row: dict, now: float) -> float | None:
    from datetime import datetime

    try:
        return (now - datetime.fromisoformat(str(row.get("date") or "")).timestamp()) / 86400
    except ValueError:
        return None


# Returns: The Library items found by ``words`` (each word that says something of an item
#   matched in its name, kind or where it came from: the items with the most of them first,
#   then the newest), only of kind ``kind`` when given (a kind id, or a kind's name such as
#   "spreadsheet"), only from the last ``days`` days when given; at most ``limit``, each as
#   brief gives it. ``rows``: the Library's items (index() when None).
def find(words: str = "", kind: str = "", days: float | None = None,
         limit: int = MAX_FOUND, rows: list[dict] | None = None,
         now: float | None = None) -> list[dict]:
    rows = index() if rows is None else rows
    now = time.time() if now is None else now
    want = str(kind or "").strip().lower()
    tokens = _terms(str(words or ""))
    scored = []
    for row in rows:
        if want and want not in (kind_of(row), kind_name(row).lower(),
                                 words_of(row).split(" ", 1)[-1]):
            continue
        if days is not None:
            age = _age_days(row, now)
            if age is None or age > float(days):
                continue
        hay = _haystack(row)
        hits = sum(1 for t in tokens if t in hay)
        if tokens and not hits:
            continue
        scored.append((hits, str(row.get("date") or ""), row))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [brief(r) for _h, _d, r in scored[:max(1, int(limit))]]


# Returns: The Library items of ``ids`` in that order, as brief gives them.
# Errors: ValueError, in words, for an id that is not an item's or an item that is gone.
def lookup(ids, rows: list[dict] | None = None) -> list[dict]:
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError("The Library items could not be read.")
    if len(dict.fromkeys(ids)) > MAX_ITEMS:
        raise ValueError(f"Give at most {MAX_ITEMS} Library items.")
    if not ids:
        return []
    rows = index() if rows is None else rows
    by_id = {r["id"]: r for r in rows}
    out = []
    for i in dict.fromkeys(ids):
        row = by_id.get(i) if ITEM_ID.match(i) else None
        if row is None:
            raise ValueError("A Library item is gone: it was deleted or changed. Remove it, "
                             "then try again.")
        out.append(brief(row))
    return out


# ----------------------------------------------------------------- matching steps

# Returns: The name of the input of entry point ``point`` (harness.entries.manifest.EntryPoint)
#   that takes an item of kind ``kind`` ("" for a file with no kind): its first input of that
#   kind or of a kind it satisfies, else its first input of any files, else its input of files
#   from the person's Library (manifest.LIBRARY_INPUT: an agent that reads files, given them
#   beside its work); "" when none takes it.
def port_for(point, kind: str) -> str:
    from harness.entries import kinds
    from harness.entries.manifest import LIBRARY_INPUT

    ports = [p for p in getattr(point, "inputs", ()) if p.kind != "task"]
    own = [p for p in ports if p.name != LIBRARY_INPUT]
    if kind:
        hit = next((p for p in own if kinds.satisfies(kind, p.kind)), None)
        if hit is not None:
            return hit.name
    hit = next((p for p in own if p.kind == "files"), None) or next(
        (p for p in ports if p.name == LIBRARY_INPUT), None)
    return hit.name if hit is not None else ""


# Returns: The entry point an entry node of a host workflow (as data) runs, or None (a node of
#   another type, a check, an entry not in the catalog).
def _point_of(node: dict):
    if node.get("type") != "entry" or not node.get("entry") or node.get("check"):
        return None
    from harness.entries import registry

    try:
        e = registry.get(str(node["entry"]))
    except ValueError:
        return None
    if e is None:
        return None
    pid = str(node.get("entry_point") or "")
    points = e.manifest.entry_points
    return next((p for p in points if p.id == pid), points[0] if points and not pid else None)


# Returns: Host workflow ``wf`` (as data) with each of ``items`` (as brief gives them) given to
#   every entry step that takes its kind: the step's "library" lists them [{"item", "name",
#   "kind", "port"}]; any "library" the workflow already had is dropped first (only Haskap's
#   matching puts one there). And the items no step takes.
def attach(wf: dict, items: list[dict]) -> tuple[dict, list[dict]]:
    import copy

    out = copy.deepcopy(wf)
    taken: set[str] = set()
    for node in out.get("nodes") or []:
        if isinstance(node, dict):
            node.pop("library", None)
    for node in out.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        point = _point_of(node)
        if point is None:
            continue
        given = []
        for it in items:
            port = port_for(point, str(it.get("kind") or ""))
            if port:
                given.append({"item": it["id"], "name": safe_name(it["name"]),
                              "kind": str(it.get("kind") or ""), "port": port})
                taken.add(it["id"])
        if given:
            node["library"] = given
    return out, [it for it in items if it["id"] not in taken]


# Returns: A step's "library" (as data or as workflow.LibraryInput) as entry ``entry_id`` takes it, which
#   tries the same step (harness.host.race): each item to its entry point's own input for that kind, those
#   it does not take left out; None for none.
def for_entry(library, entry_id: str, entry_point: str) -> list[dict] | None:
    point = _point_of({"type": "entry", "entry": entry_id, "entry_point": entry_point})
    out = []
    for x in library or ():
        row = x if isinstance(x, dict) else x.model_dump()
        port = port_for(point, str(row.get("kind") or "")) if point is not None else ""
        if port:
            out.append({**row, "port": port})
    return out or None


# Returns: The plain sentence for ``refused`` items no step takes ("Nothing in this plan takes a
#   spreadsheet (budget.xlsx). Ask Haskap to change the plan, or remove it."), or "" for none.
def refusal(refused: list[dict]) -> str:
    if not refused:
        return ""
    by_words: dict[str, list[str]] = {}
    for it in refused:
        by_words.setdefault(str(it.get("words") or "a file"), []).append(str(it.get("name")))
    parts = [f"{w} ({', '.join(names)})" for w, names in by_words.items()]
    said = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " or " + parts[-1]
    one = len(refused) == 1
    return (f"Nothing in this plan takes {said}. Ask Haskap to change the plan, or remove "
            + ("it." if one else "them."))


# Returns: The words of a step's Takes for its "library" entries: "report.pdf from your Library".
def takes_words(library: list[dict]) -> list[str]:
    return [f"{x.get('name')} from your Library" for x in library or [] if isinstance(x, dict)]


# ----------------------------------------------------------------- copies

# Returns: ``name`` as a plain file name: its last part, no control characters, never "." or
#   ".." or starting with a dot, at most 120 characters ("item" when nothing is left).
def safe_name(name: str) -> str:
    base = re.sub(r"[\x00-\x1f\x7f/\\]", "", Path(str(name or "")).name).strip().lstrip(".")
    return base[:120] or "item"


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# Copies ``src`` to ``dest`` (never through a link) and makes the copy read-only.
def _copy_ro(src: Path, dest: Path) -> None:
    fd = os.open(src, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as f_in, open(dest, "xb") as f_out:
        shutil.copyfileobj(f_in, f_out, 1024 * 1024)
    os.chmod(dest, 0o444)


# Copies each of ``items`` (as brief gives them) from the Library into ``dest`` for a run, each
#   as <dest>/<its id>/<its name>, each file read-only (0444); each copy's bytes are
#   checked to be the item's (its id is their sha256).
# Returns: The items copied.
# Errors: ValueError, in words, for an item that is gone or changed (nothing is left half
#   copied: the folder is removed).
def copy_for_run(items: list[dict], dest: Path, rows: list[dict] | None = None) -> list[dict]:
    if not items:
        return []
    rows = index() if rows is None else rows
    by_id = {r["id"]: r for r in rows}
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    try:
        for it in items:
            row = by_id.get(it["id"])
            src = Path(str((row or {}).get("path") or ""))
            if row is None or src.is_symlink() or not src.is_file():
                raise ValueError(f"{it['name']} is no longer in your Library. Remove it, then "
                                 "start again.")
            folder = dest / it["id"]
            folder.mkdir()
            copy = folder / safe_name(it["name"])
            _copy_ro(src, copy)
            if _sha(copy) != it["id"]:
                raise ValueError(f"{it['name']} changed in your Library since it was added. "
                                 "Remove it and add it again.")
    except BaseException:
        file_lock.rmtree(dest, ignore_errors=True)
        raise
    return list(items)


# The prefix of the id a Library item has among a conversation's attached files (its first 16
#   hex digits after it), so Haskap's readers name it as an attachment: @attachments/<id>/<name>.
READ_PREFIX = "lib-"


# Copies each of ``items`` (as brief gives them) that Haskap's document readers read into
#   ``dest`` (a conversation's folder of read-only copies of its attached files,
#   harness.haskap_agents.planner.Planner.files_place), as <dest>/lib-<id>/<name>, read-only
#   (0444), its bytes checked to be the item's: under the same limits an attached file has
#   (harness.documents.attachments: its size, and a kind the readers read: PDF, Word,
#   OpenDocument, spreadsheets, CSV, SQLite, text; never a picture, an archive or a file of
#   another kind).
# Returns: (the conversation's file rows of those copied: {"id", "name", "kind", "path",
#   "picture", "library"}, [(name, why it cannot be read)] for the others).
def copy_for_reading(items: list[dict], dest: Path,
                     rows: list[dict] | None = None) -> tuple[list[dict], list[tuple[str, str]]]:
    from harness.documents import attachments

    if not items:
        return [], []
    rows = index() if rows is None else rows
    by_id = {r["id"]: r for r in rows}
    limits = attachments.Limits()
    done, refused = [], []
    for it in items:
        row = by_id.get(it["id"])
        src = Path(str((row or {}).get("path") or ""))
        name = safe_name(it["name"])
        if row is None or src.is_symlink() or not src.is_file():
            refused.append((name, "it is no longer in the Library"))
            continue
        if src.stat().st_size > limits.max_bytes:
            refused.append((name, (f"it is larger than {limits.max_bytes // (1024 * 1024)} MB, "
                                   "the most an attached file may be")))
            continue
        try:
            with src.open("rb") as f:
                head = f.read(65536)
            kind = attachments.kind_of(name, head, limits)
        except (OSError, attachments.AttachmentError) as exc:
            refused.append((name, str(exc)))
            continue
        if kind in ("image", "archive"):
            refused.append((name, "the readers read no " + ("picture" if kind == "image"
                                                            else "archive")))
            continue
        fid = READ_PREFIX + it["id"][:16]
        folder = Path(dest) / fid
        target = folder / name
        try:
            if not target.is_file():
                folder.mkdir(parents=True, exist_ok=True)
                _copy_ro(src, target)
            if _sha(target) != it["id"]:
                target.unlink()
                refused.append((name, "it changed in the Library since it was added"))
                continue
        except OSError as exc:
            refused.append((name, f"it could not be copied ({type(exc).__name__})"))
            continue
        done.append({"id": fid, "name": name, "kind": kind,
                     "path": f"{attachments.VIEW_PREFIX}{fid}/{name}", "picture": "",
                     "library": it["id"]})
    return done, refused


# Copies a step's Library items (``library``: its node's [{"item", "name", "port"}]) from the
#   run's copies in ``source`` (copy_for_run's folder) into ``dest`` (the step's inputs
#   folder for them), one folder per input: <dest>/<port>/<name>, each file read-only (0444;
#   the adapter binds the folder read-only); each copy is checked to be the item's bytes. A name given twice to one input is
#   kept apart by the start of its item's id.
# Returns: {input name: its folder}.
# Errors: ValueError, in words, for an entry that is not one, or a copy that is missing,
#   is a link or is not the item's bytes.
def stage(library: list[dict], source: Path, dest: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    if not library:
        return out
    source, dest = Path(source), Path(dest)
    if dest.exists():
        file_lock.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    for x in library:
        item, name, port = str(x.get("item") or ""), str(x.get("name") or ""), str(
            x.get("port") or "")
        if not ITEM_ID.match(item) or name != safe_name(name) or not port \
                or port != safe_name(port):
            raise ValueError("a Library input of this step is not one")
        src = source / item / name
        if not src.is_file() or src.is_symlink() or stat.S_ISLNK(os.lstat(src).st_mode):
            raise ValueError(f"the run's copy of {name} from your Library is missing")
        folder = dest / port
        folder.mkdir(exist_ok=True)
        target = folder / name
        if target.exists():
            target = folder / f"{item[:8]}-{name}"
        _copy_ro(src, target)
        if _sha(target) != item:
            raise ValueError(f"the run's copy of {name} from your Library is not the item's")
        out[port] = folder
    return out


__all__ = ("ITEM_ID", "MAX_FOUND", "MAX_ITEMS", "attach", "brief", "copy_for_run", "find",
           "index", "kind_name", "kind_of", "lookup", "places", "port_for", "refusal",
           "register", "safe_name", "size_words", "stage", "takes_words", "words_of")
