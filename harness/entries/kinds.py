# harness/entries/kinds.py
# Purpose: One registry of output kinds: what each is, which store carries it, who may make
#   it, and the run-time checks of what a step says it made.
# Used by: adapters._shared.outputs, harness.catalog.custom, harness.entries.entry_graph,
#   harness.entries.manifest, harness.host.deliverables, harness.host.graph and 5 other modules.
#
# The kinds and their rules are Rust (harness/platform/shared/native/src/entries/kinds.rs: a new kind
# is added there); this module is how the rest of Haskap, and every adapter, uses them.
# Compatibility is by kind, never by label (satisfies). check_file is the run-time check of what
# a step says it made: it reads the file with Python's own readers (its ZIP container, its JSON),
# and what was read is judged in Rust. No model, network or SDK imports.

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from harness.platform import native

_RULES = native.part("kinds")
# The kinds that are Office files: ZIP containers, known by the parts they hold.
_ZIPPED = ("deck", "word")


# One artifact kind.
@dataclass(frozen=True)
class Kind:
    id: str
    name: str
    carrier: str                    # candidate | record | evidence | task
    produced_by: str                # agent | workflow | haskap | task
    description: str
    # File formats a kind accepts (extensions without the dot); empty: any file.
    formats: tuple[str, ...] = field(default=())
    # Presentation and run-history declarations, all data rather than workflow identity.
    media: str = ""
    anchor: str = "none"             # part | drawing | text-range | none
    live: bool = False
    from_: str = ""                  # source artifact kind, serialized as "from"
    follows: bool = False
    element_map: str = ""
    # The shared reviewer a writing step's kind asks for ("code": the code review).
    reviewer: str = ""


# The registry, every kind by id: the built-in workflows' artifacts first, then the added ones.
KINDS: dict[str, Kind] = {k["id"]: Kind(**{**k, "formats": tuple(k["formats"])}) for k in _RULES.rows()}
# A wanted kind that another kind also satisfies.
ACCEPTS: dict[str, frozenset[str]] = {want: frozenset(have) for want, have in _RULES.accepts().items()}
# Viewer formats with one shared viewer each. Unknown formats are Files only.
VIEWER_FORMATS = frozenset(_RULES.viewer_formats())


# Returns: The registry {id: Kind}.
def kinds() -> dict[str, Kind]:
    return KINDS


# Returns: The kind of id, or None.
def get(kid: str) -> Kind | None:
    return KINDS.get(kid) if isinstance(kid, str) else None


# Returns: The kind's name in lower case for a sentence ("a CAD model"), or the id.
def words(kid: str) -> str:
    return _RULES.words(native.text(kid))


# Returns: True when an artifact of kind have satisfies an input that wants kind want.
def satisfies(have: str, want: str) -> bool:
    return have == want or _RULES.satisfies(native.text(have), native.text(want))


# Returns: Whether a kind has a registered viewer.
def viewable(kid: str) -> bool:
    return _RULES.viewable(native.text(kid))


# Returns: Why the file at path (inside a checked-out candidate tree) is not a kid
#   artifact, or "" when it is. Checks the extension against the kind's formats and the
#   content of the formats Haskap can recognise.
def check_file(kid: str, path: Path) -> str:
    if get(kid) is None:
        return f"there is no artifact kind {kid!r}"
    if not path.is_file():
        return f"{path.name} is not a file"
    ext = path.suffix.lower().lstrip(".")
    why = _RULES.format_problem(kid, native.text(ext))
    if why:
        return f"{path.name} {why}"
    try:
        with path.open("rb") as fh:
            head = fh.read(4096)
        size = path.stat().st_size
    except OSError as exc:
        return f"{path.name} cannot be read: {exc}"
    why = "is empty" if size == 0 else \
        _RULES.content_problem(kid, native.text(ext), head, _parts(path) if kid in _ZIPPED else None) \
        or (_json_problem(kid, path) if ext == "json" else "")
    return f"{path.name} {why}" if why else ""


# Returns: The names in the ZIP container at ``path`` (nothing unpacked), or None when it is none.
def _parts(path: Path) -> list[str] | None:
    try:
        with zipfile.ZipFile(path) as z:
            return z.namelist()
    except (zipfile.BadZipFile, OSError, ValueError):
        return None


# Returns: Why the file at ``path`` is not JSON, or, for a scanner's findings, not a SARIF 2.1.0
#   log; else "".
def _json_problem(kid: str, path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "is not valid JSON"
    if kid == "scan-findings" and not (isinstance(data, dict) and data.get("version") == "2.1.0"
                                       and isinstance(data.get("runs"), list)):
        return "is not a SARIF 2.1.0 log (version 2.1.0 with runs)"
    return ""


# Returns: The files under tree matching pattern (a path or a glob, relative, never
#   leaving the tree), sorted.
def matches(tree: Path, pattern: str) -> list[Path]:
    rel = PurePosixPath(str(pattern or "").strip().lstrip("/"))
    if not str(rel) or ".." in rel.parts:
        return []
    root = tree.resolve()
    out = []
    for p in sorted(tree.glob(str(rel))):
        try:
            p.resolve().relative_to(root)
        except ValueError:
            continue
        if p.is_file():
            out.append(p)
    return out


# Returns: Why an agent cannot declare kid as an output it makes, or "": Haskap's own
#   evidence and the task's inputs never come from an agent.
def agent_output_problem(kid: str) -> str:
    if get(kid) is None:
        return f"There is no artifact kind {kid!r}. Choose one from the list."
    return _RULES.agent_output_problem(kid)
