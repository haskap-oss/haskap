# harness/custom_entries/folder.py
# Purpose: The visible folder of custom entries, one sub-folder each (README.md, tool/, adapter/,
#   tests/): where it is, what a folder may hold, its hash, and a clean copy of it.
# Used by: harness.custom_entries (store, checking, archive, making), harness.ui
#   .custom_entries_routes (Open folder).
#
# The folder is where the person finds their entries by themselves: haskap-custom-entries in
# their home (harness.paths.findable_home), never in Haskap's checkout. It is data to Haskap: it
# is listed, read and hashed, never imported (in Rust:
# harness/platform/shared/native/src/custom_entries/folder.rs, by the names and limits here). Only plain files are taken: a link, a device or a
# name another system reads differently refuses the whole folder.

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from harness import paths
from harness.custom_entries.refusals import CustomRefused
from harness.platform import native
from harness.ui.words import saying

NAME = "haskap-custom-entries"
README, TOOL, ADAPTER, TESTS = "README.md", "tool", "adapter", "tests"
MANIFEST, RUNNER, LOCK = "manifest.yaml", "runner.py", "requirements.lock"
TOP = frozenset({README, TOOL, ADAPTER, TESTS, "LICENSE", "LICENSE.txt", "LICENSE.md"})
# Files a system or a tool leaves behind: never hashed, copied, shared or run.
IGNORED = frozenset({"__pycache__", ".git", ".DS_Store", "Thumbs.db", "desktop.ini",
                     ".pytest_cache", ".ruff_cache", ".venv", "node_modules"})
# (So an archive somebody sent cannot fill the disk; a program's own files are far below this.
# What it installs, its packages and downloads, is not counted: none of it is in the folder.)
MAX_FILES, MAX_BYTES, MAX_FILE, MAX_DEPTH = 10_000, 256 << 20, 128 << 20, 24
_RUST = native.part("custom_entry_folder")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
# One file of an entry: its path in the folder (with /), whether it may be run, its size.
@dataclass(frozen=True)
class Item:
    rel: str
    executable: bool
    size: int


# Returns: The folder that holds every custom entry's folder (not created).
# Errors: RealDataRefused for the person's own, in a test or a probe (paths.findable).
def root() -> Path:
    return paths.findable(NAME)


# Returns: Entry ``slug``'s folder (which may not exist).
# Errors: CustomRefused for a name that is no entry's.
def of(slug: str) -> Path:
    if not SLUG.match(str(slug or "")):
        raise CustomRefused("There is no such custom entry.")
    return root() / slug


# Returns: The names of the entries' folders that are there, sorted; a folder whose name could
#   not be an entry's id, and a link, are left out.
def slugs() -> list[str]:
    return _RUST.slugs(root())


# Returns: ``text`` as a folder's name (lower-case letters, digits and dashes), "entry" for one
#   that has none of them.
def slugged(text: str) -> str:
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")[:40].strip("-")
    return slug if SLUG.match(slug) else "entry"


# Returns: Whether every computer allows a file called ``name`` (one part of a path).
name_ok = _RUST.name_ok


# Returns: Why a file is refused, as a saying, by the few reasons there are.
def _why(reason: str) -> dict:
    return {
        "name": saying("not every computer allows its name"),
        "link": saying("it is a link or a special file"),
        "layout": saying("only README.md, tool, adapter, tests and LICENSE may be there"),
        "size": saying("the entry is too large or has too many files"),
    }[reason]


# Returns: The refusal of the file ``rel`` for ``reason`` (_why).
def refused(rel: str, reason: str) -> CustomRefused:
    return CustomRefused("“{file}” cannot be in a custom entry: {why}.",
                         file=rel.encode("unicode_escape").decode()[:120]
                         if reason == "name" else rel, why=_why(reason))


# Returns: The refusal of a folder that cannot be listed, and of file ``rel``, for the system's ``why``.
def _unlisted(why: str | None) -> CustomRefused:
    return CustomRefused("Its folder cannot be read: {why}.", why=why or "error")


def _unread(rel: str, why: str | None) -> CustomRefused:
    return CustomRefused("“{file}” cannot be read: {why}.", file=rel, why=why or "error")


# Returns: ``where`` as text. Errors: CustomRefused when it is no folder, or a link to one.
def _there(where: Path) -> str:
    where = Path(where)
    if where.is_symlink() or not where.is_dir():
        raise CustomRefused("Its folder is not there.")
    return str(where)


# Returns: The files of the entry in folder ``where``, sorted by path.
# Errors: CustomRefused naming the first thing that may not be there: a link or another special
#   file, a name not every computer allows, two names that differ only by case, a file outside
#   the folder's own layout, or more than the limits allow.
def files(where: Path, *, layout: bool = True) -> list[Item]:
    return [Item(*row) for row in _RUST.files(_there(where), layout)]


# Returns: When a file of the entry in ``where`` was last written (0.0 for an empty folder).
# Errors: CustomRefused, as files().
def touched(where: Path) -> float:
    return _RUST.touched(_there(where))


# Returns: The bytes of the file at ``rel`` in ``where``, opened without following a link.
# Errors: CustomRefused when it is not a plain file, or is over the limit.
def read(where: Path, rel: str) -> bytes:
    return _RUST.read(Path(where) / rel, rel)


# Returns: {path: (whether it may be run, sha256 of its content)} of the entry in ``where``.
# Errors: CustomRefused, as files().
def listing(where: Path) -> dict[str, tuple[bool, str]]:
    return _RUST.listing(_there(where))


# Returns: The hash of the entry in ``where``, which its approval is for: every path, whether it
#   may be run and its content.
# Errors: CustomRefused, as files().
def digest(where: Path) -> str:
    return _RUST.digest(_there(where))


# Returns: digest(where), read again only when a file changed: a listing of the Catalog asks for
#   every entry's. (Only a list is made from it: a run checks Haskap's own copy byte for byte,
#   registry.why_not.)
# Errors: CustomRefused, as files().
def quick_digest(where: Path) -> str:
    return _RUST.quick_digest(_there(where))


# Returns: Where the entry in ``where`` names one of the folders ``homes`` or somebody's home
#   folder: [(file, line)], each file's first.
# Errors: CustomRefused, as files().
def personal_paths(where: Path, homes: list[str]) -> list[tuple[str, int]]:
    return _RUST.personal_paths(_there(where), homes)


# Copies the entry in ``src`` to ``dst`` (made here, and must not exist), plain files only, each
#   0644 or 0755 and nothing that is ignored.
# Errors: CustomRefused, as files(); OSError when it cannot be written.
def copy(src: Path, dst: Path) -> None:
    _RUST.copy(_there(src), dst)


# Writes ``data`` to the new file ``rel`` of folder ``where``, making its folders.
# Errors: OSError when it is there already or cannot be written.
def write(where: Path, rel: str, data: bytes, executable: bool = False) -> None:
    _RUST.write(Path(where) / rel, data, executable)


# Returns: The files that differ between two listings: {"added", "removed", "changed"}.
def changes(old: dict, new: dict) -> dict[str, list[str]]:
    return {"added": sorted(set(new) - set(old)), "removed": sorted(set(old) - set(new)),
            "changed": sorted(k for k in set(old) & set(new) if tuple(old[k]) != tuple(new[k]))}


# Shows entry ``slug``'s folder (or with "" the folder that holds them all) in this computer's
#   file manager. The path is always Haskap's own, never one a request gives.
# Errors: CustomRefused when it is not there or no file manager could be started.
def open_in_file_manager(slug: str = "") -> Path:
    import shutil
    import subprocess
    import sys

    from harness.runtime.run_env import subprocess_env

    where = of(slug) if slug else root()
    if not slug:
        where.mkdir(parents=True, exist_ok=True)
    if where.is_symlink() or not where.is_dir():
        raise CustomRefused("Its folder is not there.")
    program = {"darwin": "/usr/bin/open", "win32": "explorer"}.get(
        sys.platform) or shutil.which("xdg-open")
    if not program:
        raise CustomRefused("This computer has no file manager Haskap can open. The folder is "
                            "{path}.", path=str(where))
    try:
        subprocess.Popen([program, str(where)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=subprocess_env(harness_tools=False), start_new_session=True)
    except OSError as exc:
        raise CustomRefused("This computer has no file manager Haskap can open. The folder is "
                            "{path}.", path=str(where)) from exc
    return where
