# harness/ui/protected_activity.py
# Purpose: Turns refused attempts to change a task's protected inputs into plain Activity lines.
# Used by: harness.ui.reader.
#
# Two things refuse a change to a task's protected inputs: the path guard, which refuses
# the agent's own tool call before it runs (a "deny" row in hooks.jsonl whose reason
# starts "protected input:"), and the filesystem for anything that got past the guard
# (a program the agent wrote, sed -i, git checkout), where the protected path is mounted
# read-only (harness.runtime.protected_fs) and the command fails with "Read-only file
# system" or "Device or resource busy". attempts() turns both into one Activity line
# each, naming the role and the repository path only (no span, run or conversation
# identifiers). It reads no files itself.

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping

# What the kernel says when a write meets the read-only mount (EROFS), or a
# rename or removal meets a mount point (EBUSY).
FS_REFUSALS = ("Read-only file system", "Device or resource busy")
_TOOLS = ("terminal", "file_editor", "str_replace_editor")
_GUARD_PREFIX = "protected input:"


# Returns p as a string without surrounding whitespace and slashes.
def _norm(p: str) -> str:
    return str(p).strip().strip("/")


# Tells whether text names the protected entry by its repository path or, for an entry
# whose base name has a dot (a file), by that base name.
def _named(text: str, entry: str) -> bool:
    if not entry:
        return False
    if entry in text:
        return True
    base = os.path.basename(entry)
    return "." in base and base in text


# Returns the display name for role from names, else the role in words ("An agent" when empty).
def _who(role: str, names: Mapping[str, str]) -> str:
    return names.get(role) or " ".join((role or "An agent").split("_")).capitalize()


# Returns the Activity sentence "<who> tried to change protected file|folder <entry>; <how>."
def _line(who: str, entry: str, folders: set[str], how: str) -> str:
    kind = "protected folder" if entry in folders else "protected file"
    return f"{who} tried to change {kind} {entry}; {how}."


# Lists refused attempts to change protected inputs.
# Inputs: spans are tool spans (tool_name, tool_input, tool_output, role, ts); hook_rows
#   are hooks.jsonl rows; protected are the task's protected paths and folders the ones
#   among them that are folders; names maps roles to display names.
# Returns: [{"ts", "role", "path", "by", "text"}] sorted by ts, one per (role, path,
#   refuser), by being "guard" or "filesystem". With no protected entries every guard
#   refusal is listed and spans are not checked. A filesystem refusal counts for an
#   entry named on a refusing output line or in the command.
def attempts(spans: Iterable[Mapping], hook_rows: Iterable[Mapping],
             protected: Iterable[str], *, names: Mapping[str, str] | None = None,
             folders: Iterable[str] = ()) -> list[dict]:
    names = dict(names or {})
    entries = [e for e in dict.fromkeys(_norm(p) for p in protected or ()) if e]
    folder_set = {_norm(f) for f in folders}
    out: dict[tuple[str, str, str], dict] = {}

    # Records one attempt unless the same (role, entry, refuser) is already recorded.
    def add(ts, role, entry, by):
        key = (role, entry, by)
        if key in out:
            return
        how = "it is read-only" if by == "filesystem" else "the change was refused"
        out[key] = {"ts": ts or "", "role": role, "path": entry, "by": by,
                    "text": _line(_who(role, names), entry, folder_set, how)}

    for row in hook_rows or ():
        reason = str(row.get("reason") or "")
        if row.get("decision") != "deny" or not reason.startswith(_GUARD_PREFIX):
            continue
        hit = [_norm(p) for p in reason[len(_GUARD_PREFIX):].split(",") if _norm(p)]
        for entry in hit:
            if entry in entries or not entries:
                add(row.get("ts"), str(row.get("role") or ""), entry, "guard")
    if not entries:
        return sorted(out.values(), key=lambda r: str(r["ts"]))
    for sp in spans or ():
        if sp.get("tool_name") not in _TOOLS:
            continue
        output = str(sp.get("tool_output") or "")
        if not any(m in output for m in FS_REFUSALS):
            continue
        command = sp.get("tool_input")
        if not isinstance(command, str):
            command = json.dumps(command or {})
        refused_lines = [ln for ln in output.splitlines() if any(m in ln for m in FS_REFUSALS)]
        for entry in entries:
            # Named on a refused line, or by the command whose output it is.
            if any(_named(ln, entry) for ln in refused_lines) or _named(command, entry):
                add(sp.get("ts") or sp.get("timestamp"), str(sp.get("role") or ""), entry,
                    "filesystem")
    return sorted(out.values(), key=lambda r: str(r["ts"]))
