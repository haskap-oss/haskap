# harness/runtime/record_scope.py
# Purpose: The view of the saved records (tickets, attachments) a sandboxed command is shown: none of them.
# Used by: harness.cli, harness.runtime.sandbox, harness.runtime.macos_sandbox.
# The tickets folder holds the tasks (*.md) and the attachments (attachments/<id>/). Anything
# a sandbox shows can be read by what runs in it, so a sandboxed command (`harness
# sandbox-check`) is shown a view in place of the folder: the supervisor makes it (View)
# before the sandbox starts, a fresh empty staging directory mounted writable where the
# tickets folder is. The command learns where the folder is from HASKAP_RECORD_SCOPE
# (Scope), and sandbox.verify checks from inside that no record of the folder is visible
# (visible_problems). Records are never moved or deleted for any of this. The UI server,
# outside every sandbox, reads every record.

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

ENV = "HASKAP_RECORD_SCOPE"


# What a sandboxed command is told about its records, handed into the sandbox as JSON in
# HASKAP_RECORD_SCOPE: where the tickets folder it is shown is. Not a secret.
@dataclass
class Scope:
    tickets_root: str

    # Returns the scope as sorted JSON, the value of HASKAP_RECORD_SCOPE.
    def to_env(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    # Builds a Scope from HASKAP_RECORD_SCOPE's JSON, ignoring unknown keys. Field types are
    #   not checked.
    # Errors: ValueError for invalid JSON; TypeError for a value that is not an object or
    #   one without tickets_root.
    @classmethod
    def from_env(cls, text: str) -> Scope:
        raw = json.loads(text)
        return cls(**{k: raw[k] for k in cls.__dataclass_fields__ if k in raw})


# Returns this process's scope from HASKAP_RECORD_SCOPE, or None when the variable is
# unset (outside a scoped sandbox).
# A value that cannot be read gives a scope with no tickets folder.
def current() -> Scope | None:
    text = os.environ.get(ENV)
    if not text:
        return None
    try:
        return Scope.from_env(text)
    except (ValueError, TypeError, KeyError):
        return Scope(tickets_root="")


# The tickets folder as one sandboxed command sees it, made by the supervisor on the host.
# State: stage is a private (mkdtemp, 0700) directory mounted writable in place of the
# tickets folder. Lifecycle: mount() before the sandbox starts, close() after it ends.
class View:
    # Creates the view and its empty staging directory for scope.
    # Side effects: Creates a temporary directory (haskap-records-*) in the host's temp dir.
    def __init__(self, scope: Scope):
        self.scope = scope
        self.root = Path(scope.tickets_root)
        self.stage = Path(tempfile.mkdtemp(prefix="haskap-records-")).resolve()
        # Seatbelt cannot mount a staging directory over the real tickets root.
        # Native commands use this private root explicitly instead.
        self.native = sys.platform == "darwin"

    # Adds the view's bind mount to binds.views: the stage writable over the tickets folder.
    # Errors: OSError through mkdir.
    # Side effects: Creates the tickets folder if missing.
    def mount(self, binds) -> None:
        if self.native:
            self._native_mount(binds)
            return
        # A bind needs its mount point: the folder, as a writable bind of it
        # always made it, so bubblewrap never has to create it in a parent
        # that is read-only inside.
        self.root.mkdir(parents=True, exist_ok=True)
        binds.views.append((self.stage, self.root, True))

    # The native policy grants the stage writable, never the shared root; the outer
    # supervisor rewrites only --tickets-root to it (macos_sandbox._record_argv).
    def _native_mount(self, binds) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        binds.add_rw(self.stage)
        binds.native_records = (self.root.resolve(), self.stage.resolve())

    # Returns the scope the command is told: on macOS its tickets folder is the stage.
    def child_scope(self) -> Scope:
        if not self.native:
            return self.scope
        return Scope(tickets_root=str(self.stage.resolve()))

    # Returns the environment that tells the command its scope (HASKAP_RECORD_SCOPE), for
    # sandbox.run_supervised's env_extra.
    def env(self) -> dict[str, str]:
        return {ENV: self.child_scope().to_env()}

    # Ends the view: removes the staging directory.
    def close(self) -> None:
        shutil.rmtree(self.stage, ignore_errors=True)


# Lists records of the tickets folder this process can see, for sandbox.verify run inside
# the sandbox.
# Returns: One line per non-empty attachment folder or non-empty top-level ticket; [] when
#   the view holds none, or when the scope names no existing folder.
# Tickets below the top level are not checked; listing errors are ignored.
def visible_problems(scope: Scope) -> list[str]:
    from harness.documents import attachments

    root = Path(scope.tickets_root)
    if not scope.tickets_root or not root.is_dir():
        return []
    out: list[str] = []
    with contextlib.suppress(OSError):
        for p in attachments.root_of(root).iterdir():
            if any(p.iterdir()):
                out.append(f"attachment {p.name} is visible here")
    with contextlib.suppress(OSError):
        for p in root.glob("*.md"):
            if p.stat().st_size:
                out.append(f"ticket {p.name} is visible here")
    return out
