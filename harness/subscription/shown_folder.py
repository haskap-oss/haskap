# harness/subscription/shown_folder.py
# Purpose: The working directory a plan's own client tells the model, when Haskap runs that client
#   for work done elsewhere: the folder the tools it is given work in, never the client's own
#   private one. Told a private folder of Haskap's, a model builds there, and nothing it makes is
#   in the project.
# Used by: harness.subscription.claude_code and claude_runtime (Claude Code), copilot_cli and
#   copilot_runtime (the GitHub Copilot CLI).
#
# Which clients name one was read from the requests each pinned client sends (tests/subscriptions/
# test_told_folder.py): Claude Code ("Primary working directory") and the GitHub Copilot CLI
# ("Current working directory") do, whatever system prompt they are given. The Kimi Code CLI, the
# Antigravity CLI and Codex, as Haskap configures them, name none.
#
# On Linux the client runs in an empty folder at the named place in its own sandbox (``place``),
# so what it says is right by itself. A Mac's sandbox and Windows' show no folder at a place of
# its own, so there (and for a folder ``place`` refuses) its instructions say it (``note``).

from __future__ import annotations

import os
import sys
from pathlib import Path

# Where the sandbox has the host's own files (read-only) or the kernel's: a
# directory there cannot be replaced by an empty one.
SYSTEM_DIRS = ("/usr", "/etc", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/proc", "/dev",
               "/sys", "/run")


# Returns: ``workspace`` as the place of an empty folder in a client's own sandbox, or None where
#   it cannot be one: on a Mac or Windows, for a path that is not absolute, has a control
#   character, is the root, or lies in a host system directory or one of ``own`` (the client's
#   folder and its installation).
def place(workspace, own=()) -> Path | None:
    raw = str(workspace or "")
    if not sys.platform.startswith("linux") or not raw or not os.path.isabs(raw) \
            or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        return None
    p = Path(os.path.normpath(raw))
    if p == Path("/"):
        return None
    for d in (*SYSTEM_DIRS, *own):
        d = Path(os.path.normpath(str(d)))
        if p == d or d in p.parents:
            return None
    return p


# Returns: What a client's instructions end with where no folder is shown at ``workspace``'s place
#   and the client names its own private one: that the work is in ``workspace``; "" for none, or
#   one that is not a line of text.
def note(workspace) -> str:
    raw = str(workspace or "")
    if not raw or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        return ""
    return (f"\n\nUnless these instructions or the task name another, your working directory is "
            f"{raw}: your tools work there, and what you make goes there. The working directory "
            "that the program carrying this conversation names as its own is private to it; your "
            "tools do not have it.")
