# harness/runtime/tool_paths.py
# Purpose: Reads a path a model gives one of Haskap's own tools as a path inside the agent's working copy.
# Used by: harness.documents.attachments, harness.haskap_agents.tools,
#   harness.haskap_agents.workspace, harness.haskap_agents.workspace_tools.
#
# A model names a file relative to its working copy, or by its absolute path: a runtime can
# tell it the copy's absolute path (the file editor's description does). Both forms are
# accepted when the path is inside the copy with every link resolved. A path outside the
# copy is refused, also when it leaves through ".." or through a link, and the refusal says
# what is accepted. The tools then work on the relative form only. Haskap's tools also
# take ATTACHED_PREFIX + <id>/<name> for an attached file (attached_file), held to the same
# rules inside the folder of attached files.

from __future__ import annotations

import os
from contextvars import ContextVar
from pathlib import Path

# The prefix by which Haskap call's read-only tools name the conversation's attached
# files, and the folder of their copies for the call in progress (set around the call;
# harness.documents.attachments.view_folder makes it); "" outside one.
ATTACHED_PREFIX = "@attachments/"
ATTACHED: ContextVar[str] = ContextVar("haskap_attached_view", default="")


# Returns: Whether path is root or under it (both real paths, compared by component).
def _under(path: str, root: str) -> bool:
    # normcase: Windows compares paths without case (a no-op elsewhere).
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


# Returns: The sentence (starting with "!") that refuses raw as what and says what is
#   accepted, with example as a relative path and root as the absolute form.
def refusal(raw: str, root: str | Path, *, what: str = "The path",
            example: str = "tests/test_x.py") -> str:
    return (f"!{what} {raw!r} is outside your working copy. Give a path inside your working "
            f"copy: relative to it, e.g. {example}, or absolute under {root}.")


# Returns: The path raw names, relative to root in POSIX form with "." and ".." parts
#   collapsed ("" for root itself or an empty raw), or a refusal sentence starting with "!"
#   (refusal). raw may be relative to root or absolute; it is refused when it holds NUL or
#   when, with every link resolved, it is outside root. An absolute raw is read against root
#   as given and as resolved, so a copy reached through a link is still recognised.
def in_copy(root: str | Path, raw: str, *, what: str = "The path",
            example: str = "tests/test_x.py") -> str:
    text = str(raw or "").strip()
    real_root = os.path.realpath(root)
    if "\0" in text:
        return refusal(text.replace("\0", ""), root, what=what, example=example)
    if not text or text in (".", "./"):
        return ""
    if os.path.isabs(text):
        norm = os.path.normpath(text)
        rel = None
        for base in dict.fromkeys((os.path.normpath(os.path.abspath(root)), real_root)):
            if _under(norm, base):
                rel = os.path.relpath(norm, base)
                break
        if rel is None:
            real = os.path.realpath(norm)
            if not _under(real, real_root):
                return refusal(text, root, what=what, example=example)
            rel = os.path.relpath(real, real_root)
    else:
        rel = os.path.normpath(text)
    if rel == ".." or rel.startswith(".." + os.sep):
        return refusal(text, root, what=what, example=example)
    if not _under(os.path.realpath(os.path.join(real_root, rel)), real_root):
        return refusal(text, root, what=what, example=example)
    return "" if rel == "." else Path(rel).as_posix()


# Returns: The file raw names under folder when raw starts with ATTACHED_PREFIX: the real path
#   (links resolved) of a file inside folder, or a refusal sentence starting with "!" (outside
#   it, no such file, or no attached files in this call); None when raw does not start with it.
def attached_file(raw: str, folder: str | Path) -> Path | str | None:
    text = str(raw or "").strip()
    if not text.startswith(ATTACHED_PREFIX):
        return None
    if not folder:
        return f"!{text}: this conversation has no attached files to read."
    rel = in_copy(folder, text[len(ATTACHED_PREFIX):], what="The attached file",
                  example=ATTACHED_PREFIX + "att-.../report.pdf")
    if rel.startswith("!"):
        return "!" + rel[1:].replace("your working copy", "the attached files")
    full = (Path(folder).resolve() / rel).resolve()
    if not rel or not full.is_file():
        return f"!There is no attached file {text}."
    return full
