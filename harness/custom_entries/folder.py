# harness/custom_entries/folder.py
# Purpose: The visible folder of custom entries, one sub-folder each (README.md, tool/, adapter/,
#   tests/): where it is, what a folder may hold, its hash, and a clean copy of it.
# Used by: harness.custom_entries (store, checking, archive, making), harness.ui
#   .custom_entries_routes (Open folder).
#
# The folder is where the person finds their entries by themselves: haskap-custom-entries in
# their home (harness.paths.findable_home), never in Haskap's checkout. It is data to Haskap: it
# is listed, read and hashed, never imported. Only plain files are taken: a link, a device or a
# name another system reads differently refuses the whole folder.

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import stat
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from harness import paths
from harness.custom_entries.refusals import CustomRefused
from harness.ui.words import saying

NAME = "haskap-custom-entries"
README, TOOL, ADAPTER, TESTS = "README.md", "tool", "adapter", "tests"
MANIFEST, RUNNER, LOCK = "manifest.yaml", "runner.py", "requirements.lock"
# The files an adapter folder may hold. A built-in adapter's other files (sender.py, setup code,
# browser sign-ins) run in Haskap's own process, so a custom entry has none of them.
ADAPTER_FILES = frozenset({MANIFEST, RUNNER, LOCK})
TOP = frozenset({README, TOOL, ADAPTER, TESTS, "LICENSE", "LICENSE.txt", "LICENSE.md"})
# Files a system or a tool leaves behind: never hashed, copied, shared or run.
IGNORED = frozenset({"__pycache__", ".git", ".DS_Store", "Thumbs.db", "desktop.ini",
                     ".pytest_cache", ".ruff_cache", ".venv", "node_modules"})
MAX_FILES, MAX_BYTES, MAX_FILE, MAX_DEPTH = 1000, 32 << 20, 16 << 20, 12
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
# Names Windows reads as a device whatever their ending.
_DEVICES = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$", re.IGNORECASE)


# One file of an entry: its path in the folder (with /), whether it may be run, its size.
@dataclass(frozen=True)
class Item:
    rel: str
    executable: bool
    size: int


# Returns: The folder that holds every custom entry's folder (not created).
def root() -> Path:
    return paths.findable_home() / NAME


# Returns: Entry ``slug``'s folder (which may not exist).
# Errors: CustomRefused for a name that is no entry's.
def of(slug: str) -> Path:
    if not SLUG.match(str(slug or "")):
        raise CustomRefused("There is no such custom entry.")
    return root() / slug


# Returns: The names of the entries' folders that are there, sorted; a folder whose name could
#   not be an entry's id, and a link, are left out.
def slugs() -> list[str]:
    try:
        found = list(os.scandir(root()))
    except OSError:
        return []
    return sorted(d.name for d in found
                  if SLUG.match(d.name) and not d.is_symlink() and d.is_dir())


# Returns: ``text`` as a folder's name (lower-case letters, digits and dashes), "entry" for one
#   that has none of them.
def slugged(text: str) -> str:
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")[:40].strip("-")
    return slug if SLUG.match(slug) else "entry"


# Returns: Whether every computer allows a file called ``name`` (one part of a path).
def name_ok(name: str) -> bool:
    return not (name in ("", ".", "..") or len(name) > 120
                or name != unicodedata.normalize("NFC", name)
                or any(c in '\\/:*?"<>|' or unicodedata.category(c) in ("Cf", "Cc", "Co", "Cs")
                       for c in name)
                or name.endswith((" ", ".")) or _DEVICES.match(name))


# Returns: Why a file is refused, as a saying, by the few reasons there are.
def _why(reason: str) -> dict:
    return {
        "name": saying("not every computer allows its name"),
        "link": saying("it is a link or a special file"),
        "layout": saying("only README.md, tool, adapter, tests and LICENSE may be there"),
        "adapter": saying("its adapter may only be manifest.yaml, runner.py and "
                          "requirements.lock, as other files would run outside the sandbox"),
        "size": saying("the entry is too large or has too many files"),
    }[reason]


# Returns: The refusal of the file ``rel`` for ``reason`` (_why).
def refused(rel: str, reason: str) -> CustomRefused:
    return CustomRefused("“{file}” cannot be in a custom entry: {why}.",
                         file=rel.encode("unicode_escape").decode()[:120]
                         if reason == "name" else rel, why=_why(reason))


# Returns: The files of the entry in folder ``where``, sorted by path.
# Errors: CustomRefused naming the first thing that may not be there: a link or another special
#   file, a name not every computer allows, two names that differ only by case, a file outside
#   the folder's own layout, or more than the limits allow.
def files(where: Path, *, layout: bool = True) -> list[Item]:
    where = Path(where)
    out: list[Item] = []
    seen: set[str] = set()
    total = 0

    def walk(d: Path, rel: str, depth: int) -> None:
        nonlocal total
        if depth > MAX_DEPTH:
            raise refused(rel, "size")
        try:
            rows = sorted(os.scandir(d), key=lambda x: x.name)
        except OSError as exc:
            raise CustomRefused("Its folder cannot be read: {why}.",
                                why=exc.strerror or "error") from exc
        for x in rows:
            if x.name in IGNORED:
                continue
            path = f"{rel}{x.name}"
            if not name_ok(x.name) or path.casefold() in seen:
                raise refused(path, "name")
            seen.add(path.casefold())
            st = x.stat(follow_symlinks=False)
            if layout and depth == 0 and x.name not in TOP:
                raise refused(path, "layout")
            if layout and rel == ADAPTER + "/" and x.name not in ADAPTER_FILES:
                raise refused(path, "adapter")
            if stat.S_ISDIR(st.st_mode):
                walk(Path(x.path), path + "/", depth + 1)
                continue
            if not stat.S_ISREG(st.st_mode):
                raise refused(path, "link")
            if layout and depth == 0 and x.name in (TOOL, ADAPTER, TESTS):
                raise refused(path, "layout")
            total += st.st_size
            if st.st_size > MAX_FILE or total > MAX_BYTES:
                raise refused(path, "size")
            out.append(Item(path, bool(st.st_mode & 0o111), st.st_size))
            if len(out) > MAX_FILES:
                raise refused(path, "size")

    if where.is_symlink() or not where.is_dir():
        raise CustomRefused("Its folder is not there.")
    walk(where, "", 0)
    return sorted(out, key=lambda i: i.rel)


# Returns: The bytes of the file at ``rel`` in ``where``, opened without following a link.
# Errors: CustomRefused when it is not a plain file, or is over the limit.
def read(where: Path, rel: str) -> bytes:
    path = Path(where) / rel
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            data = f.read(MAX_FILE + 1) if stat.S_ISREG(st.st_mode) else None
    except OSError as exc:
        raise CustomRefused("“{file}” cannot be read: {why}.", file=rel,
                            why=exc.strerror or "error") from exc
    if data is None or len(data) > MAX_FILE:
        raise refused(rel, "link" if data is None else "size")
    return data


# Returns: {path: (whether it may be run, sha256 of its content)} of the entry in ``where``.
# Errors: CustomRefused, as files().
def listing(where: Path) -> dict[str, tuple[bool, str]]:
    return {i.rel: (i.executable, hashlib.sha256(read(where, i.rel)).hexdigest())
            for i in files(where)}


# Returns: The hash of a listing: every path, whether it may be run and its content.
def digest_of(rows: dict[str, tuple[bool, str]]) -> str:
    h = hashlib.sha256(b"haskap-custom-entry/1\n")
    for rel, (run, sha) in sorted(rows.items()):
        h.update(f"{rel}\0{'exec' if run else 'file'}\0{sha}\n".encode())
    return h.hexdigest()


# Returns: The hash of the entry in ``where``, which its approval is for.
# Errors: CustomRefused, as files().
def digest(where: Path) -> str:
    return digest_of(listing(where))


# Copies the entry in ``src`` to ``dst`` (made here, and must not exist), plain files only, each
#   0644 or 0755 and nothing that is ignored.
# Errors: CustomRefused, as files(); OSError when it cannot be written.
def copy(src: Path, dst: Path) -> None:
    items = files(src)
    Path(dst).mkdir(parents=True, mode=0o700)
    for i in items:
        write(dst, i.rel, read(src, i.rel), i.executable)


# Writes ``data`` to the new file ``rel`` of folder ``where``, making its folders.
# Errors: OSError when it is there already or cannot be written.
def write(where: Path, rel: str, data: bytes, executable: bool = False) -> None:
    path = Path(where) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_BINARY", 0), 0o755 if executable else 0o644)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o755 if executable else 0o644)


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
