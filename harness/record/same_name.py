# harness/record/same_name.py
# Purpose: One rule for a file whose name is already taken: the next free "name (n).ext", with
#   multi-part extensions kept together ("data (1).tar.gz"), names compared without regard to
#   case; and whether the person wants to be asked about a same-named upload (a setting, on by
#   default).
# Used by: harness.ui.server (uploads: POST /api/attachments, GET/POST /api/uploads/settings),
#   harness.haskap_agents.workspace (copying a file into Haskap's workspace, extracting an
#   archive), tests/record/test_same_name.py.

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

# Extensions of more than one part, kept whole when a number is put before them.
MULTI = (".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst", ".tar.lz", ".tar.lzma")
# A number already at the end of a name's stem: "budget (2)".
_NUMBERED = re.compile(r"^(.*\S) \((\d{1,6})\)$")
# The settings file (in Haskap's settings folder).
SETTINGS_FILE = "uploads.json"


# Returns: (stem, extension) of ``name``: "data.tar.gz" -> ("data", ".tar.gz"), "budget.xlsx"
#   -> ("budget", ".xlsx"), ".env" -> (".env", ""), "README" -> ("README", "").
def split(name: str) -> tuple[str, str]:
    base = Path(str(name or "")).name
    low = base.lower()
    for ext in MULTI:
        if low.endswith(ext) and len(base) > len(ext):
            return base[:-len(ext)], base[-len(ext):]
    stem, dot, ext = base.rpartition(".")
    if not dot or not stem:
        return base, ""
    return stem, "." + ext


# Returns: ``name`` with the number ``n`` before its extension: "budget (1).xlsx".
def numbered(name: str, n: int) -> str:
    stem, ext = split(name)
    m = _NUMBERED.match(stem)
    if m:
        stem = m.group(1)
    return f"{stem} ({n}){ext}"


# Returns: ``name`` itself when no name in ``taken`` is the same (case-insensitive), else the
#   lowest free "name (n).ext" (n from 1). A name that already ends in " (n)" is numbered from
#   its own stem ("budget (1).xlsx" taken too gives "budget (2).xlsx").
def free_name(name: str, taken: Iterable[str]) -> str:
    have = {str(t).lower() for t in taken}
    if str(name).lower() not in have:
        return name
    n = 1
    while numbered(name, n).lower() in have:
        n += 1
    return numbered(name, n)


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
# Returns: {"ask_same_name": value}.  Errors: ValueError for a value that is not true or false.
def set_ask_on_upload(value) -> dict:
    if not isinstance(value, bool):
        raise ValueError("Choose on or off.")
    from harness.runtime import private_json

    with private_json.locked("uploads.lock"):
        private_json.write_json(private_json.config_dir() / SETTINGS_FILE,
                                {"version": 1, "ask_same_name": value})
    return {"ask_same_name": value}


__all__ = ("MULTI", "ask_on_upload", "free_name", "numbered", "set_ask_on_upload", "split")
