# harness/runtime/changed.py
# Purpose: Reads the files of a change of which git says only that they differ: what is text is shown as any other file, and
#   in what is none keys are looked for.
# Used by: harness.runtime.git_ops, harness.host.{commits,deliverables}.
# Git calls a file binary for one NUL in its first 8,000 bytes (or because the repository it is in says so), and a patch
# then holds no line of it. Node, pip and others read such a file all the same: a key or a package in it would pass every
# check, and no reviewer would hear of it. So each such file is read by its content. The reading is in Rust, a piece of
# 1 MB at a time, so a picture or a model of any size fills no memory:
# harness/platform/shared/native/src/runtime/changed.rs.

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from harness.platform import native
from harness.runtime import host_git
from harness.runtime.host_git import GitError

_native = native.part("changed")

PIECE = 1024 * 1024
# The most of one content, and of all of a change together, that git calls binary and is shown as text all the same (what
# is mostly text, a program, and what its name says is text): it is held in memory, and compared. What is longer is
# looked through for keys as what is no text is, and its lines are counted. (A file of packages is read whatever its
# length, as one without a NUL is. Of a program over 1 MB that is hardly text, only what can be read is shown: a video
# has the ending of one too.)
MOST_SHOWN, MOST_TOGETHER = 16 * PIECE, 64 * PIECE


# A change read whole: its ``patch`` with the lines of each file that is text; what looks like a key in the others, as a
#   patch of its own; and how many ``lines`` more changed than git counted (which counts two for a binary file).
@dataclass(frozen=True)
class Read:
    patch: str
    keys: str = ""
    lines: int = 0


# The contents git keeps in repository ``repo``; confined and readable as host_git.reading's.
class Contents:
    def __init__(self, repo: Path, *, confined: bool = False, readable: Sequence[Path] = ()):
        self.repo, self.how = repo, {"confined": confined, "readable": readable}

    # Yields: (size, its pieces) of each content of ``wanted``, (id, path, whether it is the one after the change), in
    #   order. The pieces are read before the next one is asked for, or are passed over.
    # Errors: GitError when git cannot give one.
    def each(self, wanted: Sequence[tuple[str, str, bool]]) -> Iterator[tuple[int, Iterable[bytes]]]:
        asked = "".join(f"{one}\n" for one, _path, _new in wanted).encode()
        # (bigFileThreshold: git too hands on a large one as it reads it.)
        with host_git.reading(self.repo, "-c", "core.bigFileThreshold=1m", "cat-file", "--batch", "--buffer",
                              asked=asked, **self.how) as out:
            for one, path, _new in wanted:
                said = out.readline().split()
                if len(said) != 3 or said[1] != b"blob":
                    raise GitError(f"git could not show {path or one}")
                size = left = int(said[2])

                def pieces(path=path) -> Iterator[bytes]:
                    nonlocal left
                    while left:
                        piece = out.read(min(left, PIECE))
                        if not piece:
                            raise GitError(f"git did not show all of {path}")
                        left -= len(piece)
                        yield piece

                yield size, pieces()
                for _ in pieces():
                    pass
                out.readline()


# Returns: Patch ``patch`` read whole (Read). ``ids``: {path: (id before, id after)}, for a patch that names its contents
#   by the start of their ids alone. Without ``keys`` none are looked for.
# Errors: GitError.
def read(patch: str, contents: Contents, ids: dict[str, tuple[str, str]] | None = None, *, keys: bool = True) -> Read:
    if "\nBinary files " not in patch:
        return Read(patch)
    from harness.checks import secrets

    parts = _native.sections(patch)
    wanted, of = [], []
    for i, (path, _text, binary, *short) in enumerate(parts):
        for new in (False, True):
            if binary and short[new]:
                # (The start of an id alone could be the name of a branch.)
                full = ids.get(path, ("", ""))[new] if ids is not None else short[new]
                if not full.startswith(short[new]):
                    raise GitError(f"git did not say which content of {path} it compared")
                wanted.append((full, path, new))
                of.append(i)
    texts: dict[int, list[bytes | None]] = {i: [None, None] for i in of}
    found: dict[int, list] = {i: [([], False, 0, False)] * 2 for i in of}
    # What looks like a key in a text that is shown, and is seen there.
    seen: dict[int, set[str]] = {i: set() for i in of}
    together = 0
    # (The contents come first: they are read to their end, where git says whether it failed.)
    for (size, pieces), i, (_id, path, new) in zip(contents.each(wanted), of, wanted, strict=False):
        if _native.names_packages(path) or (size <= MOST_SHOWN and together + size <= MOST_TOGETHER):
            data = b"".join(pieces)
            pieces = [data]
            if (got := _native.as_text(path, data)) is not None:
                texts[i][new], otherwise = got
                together += size
                if not otherwise:
                    continue
                if keys:
                    look = secrets.hunt()
                    look.feed(got[0])
                    seen[i].update(what for _line, what in look.end()[0])
        if keys:
            look = secrets.hunt()
            for piece in pieces:
                look.feed(piece)
            found[i][new] = look.end()
    # What is text now; what was there before counts where it was text too.
    shown = {i: (old, new) for i, (old, new) in texts.items() if new is not None or not parts[i][4]}
    hunks = _hunks(shown)
    lines, more = 0, []
    for i, sides in texts.items():
        path, text, *_ = parts[i]
        names = _names(text)
        if i in hunks:
            head = "".join(f"{x}\n" for x in text.split("\n")[:-1] if not x.startswith("Binary files "))
            # (What was no text before is not shown, but was there.)
            before = names[0] if sides[0] is not None or parts[i][3] else "/dev/null\n"
            after = names[1] if sides[1] is not None else "/dev/null\n"
            parts[i] = (path, f"{head}--- {before}+++ {after}{hunks[i]}")
            lines += sum(x[:1] in ("+", "-") for x in hunks[i].split("\n")) - 2
        else:
            lines += max(0, sum(n for _f, _full, n, is_text in found[i] if is_text) - 2)
        more += _pieces(names, found[i], seen[i])
    return Read("".join(p[1] for p in parts), "".join(more), lines)


# Returns: The two names of a file's part of a patch, as its first line has them, each as a "---" or "+++" line does.
def _names(text: str) -> tuple[str, str]:
    said = text.partition("\n")[0].removeprefix("diff --git ")
    half = len(said) // 2
    return tuple(n + ("\t\n" if n[:1] != '"' and any(c.isspace() for c in n) else "\n")
                 for n in (said[:half], said[half + 1:]))


# Returns: What looks like a key in the file after a change, and was not in it before, as a patch of those pieces alone.
#   ``found``: what Look.end said of the file before and after; ``seen``: what is seen in its text.
def _pieces(names: tuple[str, str], found: list, seen: set[str]) -> list[str]:
    (before, cut, *_), (after, *_) = found
    had = set() if cut else {what for _line, what in before}
    new = [(line, what) for line, what in after if what not in had and what not in seen]
    return [f"--- {names[0]}+++ {names[1]}", *(f"@@ -0,0 +{line} @@\n+{what}\n" for line, what in new)] if new else []


# Returns: {i: the hunks git shows between the two texts of ``pairs[i]`` (None: there is none)}, without those that are
#   the same.
# Errors: GitError.
def _hunks(pairs: dict[int, tuple[bytes | None, bytes | None]]) -> dict[int, str]:
    if not pairs:
        return {}
    with tempfile.TemporaryDirectory(prefix="haskap-changed-") as room:
        for k, side in enumerate(("old", "new")):
            (Path(room) / side).mkdir()
            for i, pair in pairs.items():
                if pair[k] is not None:
                    (Path(room) / side / str(i)).write_bytes(pair[k])
        got = host_git.run(room, "-c", f"core.attributesFile={os.devnull}", "diff", "--no-index", "--text",
                           *host_git.DIFF_FLAGS, "old", "new",
                           extra_env={"GIT_CEILING_DIRECTORIES": str(Path(room).parent)})
    if got.returncode not in (0, 1):
        raise GitError(f"git could not compare two texts: {got.stderr.strip()[:300]}")
    out = {}
    for path, text, *_ in _native.sections(got.stdout):
        _head, at, rest = text.partition("\n@@ ")
        if at:
            out[int(path.rpartition("/")[2])] = at[1:] + rest
    return out
