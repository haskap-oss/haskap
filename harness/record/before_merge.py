# harness/record/before_merge.py
# Purpose: Which saved workflow a repository's changes go through before they are merged ("develop in
#   Python, then translate what changed to Rust and audit it"): one per GitHub repository, chosen by
#   the person, with the inputs it asks for filled once, and whether it also runs on pull requests
#   they push themselves.
# Used by: harness.ui.before_merge (runs it on a pull request, its routes),
#   harness.haskap_agents.merge_workflow (what Haskap is told of it, and its tool),
#   tests/ui/test_before_merge.py.
#
# Kept in <config dir>/before-merge.json, private (0600), one writer at a time:
#     {"version": 1, "repos": {"<owner/name, lower case>": {"repo": "<owner/name>", "workflow":
#         <the saved workflow's id>, "inputs": {<name>: <value>}, "path": <the project's folder on
#         this computer, or "">, "pushes": <bool>, "protected": [<the files, folders and patterns
#         it may not change>] (left out when it never was set), "at": <time>}}}
# Nothing here runs a workflow or reads GitHub; a file that cannot be read says nothing is chosen.

from __future__ import annotations

import json
import re
import time

NAME = "before-merge.json"
LOCK = "before-merge.lock"
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
VALUE_MAX = 500


# Why a choice cannot be kept, in plain English (its callers word it for the person).
class BeforeMergeError(ValueError):
    pass


# Returns: Every repository's choice by its key, as the file has them ({} when it cannot be read).
def _repos() -> dict:
    from harness.runtime import private_json

    try:
        doc = json.loads((private_json.config_dir() / NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    repos = doc.get("repos") if isinstance(doc, dict) else None
    return {k: v for k, v in repos.items() if isinstance(v, dict) and v.get("workflow")} \
        if isinstance(repos, dict) else {}


# Returns: Every choice, by repository name: [{"repo", "workflow", "inputs", "path", "pushes", "at"}].
def every() -> list[dict]:
    return sorted(_repos().values(), key=lambda r: str(r.get("repo") or "").lower())


# Returns: The choice for repository ``full`` ("owner/name"), or None.
def of(full: str) -> dict | None:
    return _repos().get(str(full or "").lower())


# Returns: (the inputs saved workflow ``rec`` is given, [{"name", "value"}]: what ``given`` says, else
#   each one's default; the names of those with neither).
def filled(rec: dict, given: dict | None) -> tuple[list[dict], list[str]]:
    said = {str(k).strip().lower(): " ".join(str(v or "").split())[:VALUE_MAX]
            for k, v in (given or {}).items()}
    values, missing = [], []
    for i in rec.get("inputs") or []:
        v = said.get(str(i["name"]).lower()) or i.get("default") or ""
        if v:
            values.append({"name": i["name"], "value": v})
        else:
            missing.append(str(i["name"]))
    return values, missing


# Has saved workflow ``workflow`` run before the changes of repository ``full`` are merged, in place
#   of the one it had, with ``inputs`` ({name: value}); ``path``: the project's folder ("" keeps the
#   one known); ``pushes``: also on pull requests the person pushes themselves; ``protected``: the files it may not
#   change (None: those set for that repository before stay).
# Returns: The choice as kept.  Errors: BeforeMergeError.
def choose(full: str, workflow: str, inputs: dict | None = None, *, path: str = "",
           pushes: bool = True, protected: list[str] | None = None) -> dict:
    from harness.record import saved_workflows
    from harness.runtime import private_json

    if not _REPO.match(str(full or "")):
        raise BeforeMergeError("choose a GitHub repository (owner/name)")
    rec = saved_workflows.find(str(workflow or ""))
    if rec is None:
        raise BeforeMergeError("there is no such saved workflow")
    values, missing = filled(rec, inputs)
    if missing:
        raise BeforeMergeError("it asks for " + ", ".join(missing))
    with private_json.locked(LOCK):
        repos = _repos()
        old = repos.get(full.lower()) or {}
        row = {"repo": full, "workflow": rec["id"],
               "inputs": {v["name"]: v["value"] for v in values},
               "path": str(path or old.get("path") or ""), "pushes": bool(pushes),
               **({"protected": list(kept)} if (kept := old.get("protected") if protected is None
                                                else protected) is not None else {}),
               "at": time.time()}
        private_json.write_json(private_json.config_dir() / NAME,
                                {"version": 1, "repos": {**repos, full.lower(): row}})
    return row


# Has no workflow run before the changes of repository ``full`` are merged any more.
# Returns: Whether one did.
def clear(full: str) -> bool:
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        repos = _repos()
        had = repos.pop(str(full or "").lower(), None)
        if had is not None:
            private_json.write_json(private_json.config_dir() / NAME,
                                    {"version": 1, "repos": repos})
    return had is not None


__all__ = ("BeforeMergeError", "choose", "clear", "every", "filled", "of")
