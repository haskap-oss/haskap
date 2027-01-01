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

import time

from harness.platform import native

NAME = "before-merge.json"
LOCK = "before-merge.lock"
# What the file holds and each change of it (harness/platform/shared/native/src/record/before_merge.rs).
_native = native.part("before_merge")


# Why a choice cannot be kept, in plain English (its callers word it for the person).
class BeforeMergeError(ValueError):
    pass


# Returns: The file's bytes, None when it cannot be read.
def _data() -> bytes | None:
    from harness.runtime import private_json

    try:
        return (private_json.config_dir() / NAME).read_bytes()
    except OSError:
        return None


# Returns: Every choice, by repository name: [{"repo", "workflow", "inputs", "path", "pushes", "at"}].
def every() -> list[dict]:
    return _native.every(_data())


# Returns: The choice for repository ``full`` ("owner/name"), or None.
def of(full: str) -> dict | None:
    return _native.of(_data(), str(full or ""))


# Returns: (the inputs saved workflow ``rec`` is given, [{"name", "value"}]: what ``given`` says, else
#   each one's default; the names of those with neither).
def filled(rec: dict, given: dict | None) -> tuple[list[dict], list[str]]:
    return _native.filled(rec, given)


# Has saved workflow ``workflow`` run before the changes of repository ``full`` are merged, in place
#   of the one it had, with ``inputs`` ({name: value}); ``path``: the project's folder ("" keeps the
#   one known); ``pushes``: also on pull requests the person pushes themselves; ``protected``: the files it may not
#   change (None: those set for that repository before stay).
# Returns: The choice as kept.  Errors: BeforeMergeError.
def choose(full: str, workflow: str, inputs: dict | None = None, *, path: str = "",
           pushes: bool = True, protected: list[str] | None = None) -> dict:
    from harness.record import saved_workflows
    from harness.runtime import private_json

    rec = saved_workflows.find(str(workflow or ""))
    with private_json.locked(LOCK):
        row, doc = _native.choose(_data(), str(full or ""), rec, inputs, str(path or ""), bool(pushes), protected, time.time())
        private_json.write_json(private_json.config_dir() / NAME, doc)
    return row


# Has no workflow run before the changes of repository ``full`` are merged any more.
# Returns: Whether one did.
def clear(full: str) -> bool:
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        doc = _native.clear(_data(), str(full or ""))
        if doc is not None:
            private_json.write_json(private_json.config_dir() / NAME, doc)
    return doc is not None


__all__ = ("BeforeMergeError", "choose", "clear", "every", "filled", "of")
