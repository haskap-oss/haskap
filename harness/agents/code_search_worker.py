# harness/agents/code_search_worker.py
# Purpose: The code search an agent's code_search tool runs: a bounded regex or literal search over one folder, as its own confined process.
# Used by: harness.agents.dev_tools (runs it through harness.runtime.untrusted, "python -I -S <this file> <request file>").
#
# Standard library only: it runs with -I -S, without Haskap or site packages. It reads the
# request (JSON) from the file named on its command line and prints one JSON answer. It never
# follows a symbolic link, reads regular files only, skips files larger than max_bytes and
# files that look binary (a NUL byte in the first 8 KiB), never enters SKIP_DIRS, and stops
# at max_files files read or max_results matches. Paths matching one of the "secret"
# regular expressions (the gate's secret_paths, compiled by the caller) are skipped unread.
# The time limit and the read and write confinement are its caller's.

from __future__ import annotations

import fnmatch
import json
import os
import re
import stat
import sys

SKIP_DIRS = frozenset({".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__",
                       ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox"})
LINE_CHARS = 300


# Returns: line cut to LINE_CHARS characters (with "..." when cut), without its line end.
def _cut(line: str) -> str:
    line = line.rstrip("\r\n")
    return line if len(line) <= LINE_CHARS else line[:LINE_CHARS] + "..."


# Returns: The regular files under start (a file or a folder), as paths relative to root in
#   a stable order, with counts of links and secret paths skipped; never more than limit + 1.
def _files(root: str, start: str, glob: str, secret: list, skipped: dict, limit: int):
    def wanted(rel: str) -> bool:
        if any(rx.match(rel) for rx in secret):
            skipped["secret"] += 1
            return False
        return not glob or fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(
            rel.rsplit("/", 1)[-1], glob)

    full = os.path.join(root, start) if start else root
    try:
        info = os.lstat(full)
    except OSError:
        return
    if stat.S_ISLNK(info.st_mode):
        skipped["links"] += 1
        return
    if stat.S_ISREG(info.st_mode):
        if wanted(start):
            yield start
        return
    seen = 0
    stack = [full]
    while stack:
        here = stack.pop()
        try:
            entries = sorted(os.scandir(here), key=lambda e: e.name)
        except OSError:
            continue
        dirs = []
        for e in entries:
            rel = os.path.relpath(e.path, root).replace(os.sep, "/")
            try:
                if e.is_symlink():
                    skipped["links"] += 1
                elif e.is_dir(follow_symlinks=False):
                    if e.name not in SKIP_DIRS:
                        dirs.append(e.path)
                elif e.is_file(follow_symlinks=False) and wanted(rel):
                    seen += 1
                    yield rel
                    if seen > limit:
                        return
            except OSError:
                continue
        stack.extend(reversed(dirs))


# Returns: The answer to req: {"matches": [{"file", "line", "text", "before", "after"}],
#   "files_read", "files_matched", "truncated": bool, "skipped": {...}} or {"error"}.
def search(req: dict) -> dict:
    root = os.path.realpath(req["root"])
    flags = re.IGNORECASE if req.get("ignore_case") else 0
    query = str(req.get("query") or "")
    try:
        rx = re.compile(re.escape(query) if req.get("literal") else query, flags)
    except re.error as exc:
        return {"error": f"the regular expression does not compile: {exc}"}
    secret = [re.compile(p) for p in req.get("secret") or []]
    ctx = max(0, min(int(req.get("context") or 0), 5))
    max_results = int(req.get("max_results") or 50)
    max_files = int(req.get("max_files") or 20000)
    max_bytes = int(req.get("max_bytes") or 1_000_000)
    skipped = {"links": 0, "secret": 0, "binary": 0, "large": 0, "unreadable": 0}
    matches: list[dict] = []
    read = matched = 0
    truncated = False
    for rel in _files(root, str(req.get("path") or ""), str(req.get("glob") or ""), secret,
                      skipped, max_files):
        if read >= max_files:
            truncated = True
            break
        full = os.path.join(root, rel)
        try:
            fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            skipped["unreadable"] += 1
            continue
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                continue
            data = f.read(max_bytes + 1)
        read += 1
        if len(data) > max_bytes:
            skipped["large"] += 1
            continue
        if b"\0" in data[:8192]:
            skipped["binary"] += 1
            continue
        lines = data.decode("utf-8", "replace").splitlines()
        hit = False
        for i, line in enumerate(lines):
            if not rx.search(line):
                continue
            hit = True
            matches.append({"file": rel, "line": i + 1, "text": _cut(line),
                            "before": [_cut(x) for x in lines[max(0, i - ctx):i]],
                            "after": [_cut(x) for x in lines[i + 1:i + 1 + ctx]]})
            if len(matches) >= max_results:
                truncated = True
                break
        matched += hit
        if truncated:
            break
    return {"matches": matches, "files_read": read, "files_matched": matched,
            "truncated": truncated, "skipped": skipped}


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as fh:
        request = json.load(fh)
    print(json.dumps(search(request)))
