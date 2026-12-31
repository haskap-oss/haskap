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

import re
import threading
import time
from pathlib import Path

from harness.platform import native

# What an item's file is, the search and the checked copies
#   (harness/platform/shared/native/src/record/inputs.rs: a new kind's extensions are added there).
_native = native.part("library_inputs")

# The most Library items one conversation holds for its next run.
MAX_ITEMS = 10
# The most items find_library returns.
MAX_FOUND = 10
# A Library item's id: the sha256 of its bytes.
ITEM_ID = re.compile(r"^[0-9a-f]{64}$")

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


# Returns: The kind id of Library item ``row``'s file (harness.entries.kinds), or "" when Haskap
#   has none for it: the kind a run recorded it as, when an input can take that kind; else
#   by its file's extension.
def kind_of(row: dict) -> str:
    return _native.kind_of(row)


# Returns: What item ``row``'s file is, as a noun with its article for a sentence ("a PDF",
#   "a spreadsheet", "data").
def words_of(row: dict) -> str:
    return _native.words_of(row)


# Returns: The short name of what item ``row``'s file is, for a filter or a chip ("PDF",
#   "Spreadsheet", "Image").
def kind_name(row: dict) -> str:
    return _native.kind_name(row)


# Returns: Item ``row`` as a conversation keeps it: {"id", "name", "kind" (its kind id or ""),
#   "kind_name", "words", "size", "date", "from" (where it came from, in words)}.
def brief(row: dict) -> dict:
    return _native.brief(row)


# Returns: ``n`` bytes in words ("2.1 MB").
def size_words(n: int) -> str:
    return _native.size_words(float(n or 0))


# Returns: The Library items found by ``words`` (each word that says something of an item
#   matched in its name, kind or where it came from: the items with the most of them first,
#   then the newest), only of kind ``kind`` when given (a kind id, or a kind's name such as
#   "spreadsheet"), only from the last ``days`` days when given; at most ``limit``, each as
#   brief gives it. ``rows``: the Library's items (index() when None).
def find(words: str = "", kind: str = "", days: float | None = None,
         limit: int = MAX_FOUND, rows: list[dict] | None = None,
         now: float | None = None) -> list[dict]:
    rows = index() if rows is None else rows
    return _native.find(rows, words, kind, None if days is None else float(days), int(limit),
                        time.time() if now is None else now)


# Returns: The Library items of ``ids`` in that order, as brief gives them.
# Errors: ValueError, in words, for an id that is not an item's or an item that is gone.
def lookup(ids, rows: list[dict] | None = None) -> list[dict]:
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError("The Library items could not be read.")
    if len(dict.fromkeys(ids)) > MAX_ITEMS:
        raise ValueError(f"Give at most {MAX_ITEMS} Library items.")
    if not ids:
        return []
    return _native.lookup(ids, index() if rows is None else rows)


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
    return _native.refusal(refused)


# Returns: The words of a step's Takes for its "library" entries: "report.pdf from your Library".
def takes_words(library: list[dict]) -> list[str]:
    return [f"{x.get('name')} from your Library" for x in library or [] if isinstance(x, dict)]


# ----------------------------------------------------------------- copies

# Returns: ``name`` as a plain file name: its last part, no control characters, never "." or
#   ".." or starting with a dot, at most 120 characters ("item" when nothing is left).
def safe_name(name: str) -> str:
    return _native.safe_name(name)


# Copies each of ``items`` (as brief gives them) from the Library into ``dest`` for a run, each
#   as <dest>/<its id>/<its name>, each file read-only (0444); each copy's bytes are
#   checked to be the item's (its id is their sha256).
# Returns: The items copied.
# Errors: ValueError, in words, for an item that is gone or changed (nothing is left half
#   copied: the folder is removed).
def copy_for_run(items: list[dict], dest: Path, rows: list[dict] | None = None) -> list[dict]:
    if not items:
        return []
    _native.copy_for_run(items, dest, index() if rows is None else rows)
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
    if not items:
        return [], []
    return _native.copy_for_reading(items, dest, index() if rows is None else rows)


# Copies a step's Library items (``library``: its node's [{"item", "name", "port"}]) from the
#   run's copies in ``source`` (copy_for_run's folder) into ``dest`` (the step's inputs
#   folder for them), one folder per input: <dest>/<port>/<name>, each file read-only (0444;
#   the adapter binds the folder read-only); each copy is checked to be the item's bytes. A name given twice to one input is
#   kept apart by the start of its item's id.
# Returns: {input name: its folder}.
# Errors: ValueError, in words, for an entry that is not one, or a copy that is missing,
#   is a link or is not the item's bytes.
def stage(library: list[dict], source: Path, dest: Path) -> dict[str, Path]:
    return dict(_native.stage(library or [], source, dest))


__all__ = ("ITEM_ID", "MAX_FOUND", "MAX_ITEMS", "attach", "brief", "copy_for_run", "find",
           "index", "kind_name", "kind_of", "lookup", "places", "port_for", "refusal",
           "register", "safe_name", "size_words", "stage", "takes_words", "words_of")
