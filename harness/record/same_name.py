# harness/record/same_name.py
# Purpose: One rule for a file whose name is already taken: the next free "name (n).ext", with
#   multi-part extensions kept together ("data (1).tar.gz"), names compared without regard to
#   case; and whether the person wants to be asked about a same-named upload (a setting, on by
#   default).
# Used by: harness.ui.server (uploads: POST /api/attachments, GET/POST /api/uploads/settings),
#   harness.haskap_agents.workspace (copying a file into Haskap's workspace, extracting an
#   archive), harness.documents.attachments (recognizing a numbered copy), tests/record/test_same_name.py.

from __future__ import annotations

from collections.abc import Iterable

from harness.platform import native

# A name's parts, and the next free one (harness/platform/shared/native/src/record/same_name.rs).
_native = native.part("same_name")
# The settings file (in Haskap's settings folder).
SETTINGS_FILE = "uploads.json"


# Returns: (stem, extension) of ``name``: "data.tar.gz" -> ("data", ".tar.gz"), "budget.xlsx"
#   -> ("budget", ".xlsx"), ".env" -> (".env", ""), "README" -> ("README", "").
def split(name: str) -> tuple[str, str]:
    return _native.split(str(name or ""))


# Returns: The name before numbering, for file types known by their whole name.
def unnumbered(name: str) -> str:
    return _native.unnumbered(str(name or ""))


# Returns: A name within the attachment limit, reserving room for its extension and copy
#   number. Workspace files have no attachment limit.
def fit(name: str, limit: int | None) -> str:
    return _native.fit(name, limit)


# Returns: ``name`` with the number ``n`` before its extension: "budget (1).xlsx".
def numbered(name: str, n: int) -> str:
    return _native.numbered(str(name or ""), n)


# Returns: ``name`` itself when no name in ``taken`` is the same (case-insensitive), else the
#   lowest free "name (n).ext" (n from 1). A name that already ends in " (n)" is numbered from
#   its own stem ("budget (1).xlsx" taken too gives "budget (2).xlsx").
def free_name(name: str, taken: Iterable[str], *, limit: int | None = None) -> str:
    return _native.free_name(name, taken, limit)


# Returns: Whether the person wants to be asked when an upload's name is already in their
#   Library (Settings, Storage: "Ask when a file with the same name is uploaded"); True unless
#   they turned it off.
def ask_on_upload() -> bool:
    import json

    from harness.runtime import private_json

    try:
        raw = json.loads((private_json.config_dir() / SETTINGS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not (isinstance(raw, dict) and raw.get("ask_same_name") is False)


# Saves whether to ask about a same-named upload.
# Returns: {"ask_same_name": value}.  Errors: TypeError for a value that is not true or false.
def set_ask_on_upload(value) -> dict:
    if not isinstance(value, bool):
        raise TypeError("Choose on or off.")
    from harness.runtime import private_json

    with private_json.locked("uploads.lock"):
        private_json.write_json(private_json.config_dir() / SETTINGS_FILE,
                                {"version": 1, "ask_same_name": value})
    return {"ask_same_name": value}


__all__ = ("ask_on_upload", "fit", "free_name", "numbered", "set_ask_on_upload", "split", "unnumbered")
