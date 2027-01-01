# harness/crews/copies.py
# Purpose: The files a crew's step travels with. The host's Haskap packs the run's working copy
#   (a tar of its regular files and folders, never .git, a link or anything else) for the
#   step's owner; the owner's Haskap unpacks it into a folder of its own, refusing any member
#   that would land outside it, and later packs what the step made: its change as a binary Git
#   patch and the files of its outputs. The host checks that patch before Git applies it: no
#   path outside the working copy, none in .git, no link made.
# Used by: harness.host.crew_step (the host's run), harness.crews.runs (both sides),
#   tests/crews.
# No network here.

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
from pathlib import Path

from harness.crews import wire
from harness.platform import native
from harness.runtime import anchored, file_lock

# The most files a working copy or a result may hold.
MAX_FILES = 50_000
# The most outputs a step's result names.
MAX_OUTPUTS = 200
# The members of a result's tar besides its outputs.
RESULT_JSON = "result.json"
RESULT_PATCH = "change.patch"
_NAME = re.compile(r"^[^/\\\x00-\x1f]{1,200}$")


# The files cannot be packed or unpacked (said to the person as it is).
class CopyError(ValueError):
    pass


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Returns: Whether relative path ``rel`` (POSIX) stays inside its folder and outside .git.
def safe_path(rel: str) -> bool:
    return native.part("crew_copies").safe_path(rel)


# Why a copy was refused, by the reason harness.platform.native's part gives.
_REFUSED = {"path": "the copy holds a path Haskap refuses: {name}",
            "outside": "the copy holds a path outside it: {name}",
            "kind": "the copy holds something other than a file: {name}",
            "twice": "the copy names a path twice: {name}",
            "larger": "the copy is larger than Haskap takes"}


# Packs folder ``src`` into the tar ``dest``: its regular files and folders (never .git, a link,
#   or a device), each at its path under ``src``.
# Returns: (files packed, bytes packed).
# Errors: CopyError past MAX_FILES files or wire.MAX_BODY bytes.
def pack(src: Path, dest: Path) -> tuple[int, int]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    files, size, why, _about = native.part("crew_copies").pack(src, dest, (MAX_FILES, wire.MAX_BODY))
    if why:
        raise CopyError(f"the working copy is too large to send to a teammate (more than {MAX_FILES} files or "
                        f"{wire.MAX_BODY // (1024 * 1024)} MB)")
    return files, size


# Unpacks the tar ``src`` (from a teammate) into folder ``dest``: only regular files and
#   folders, each at a safe path (safe_path); anything else is refused, and nothing is written
#   outside ``dest``.
# Returns: The files written.
# Errors: CopyError for a tar that is not one, or holds a member Haskap refuses.
def unpack(src: Path, dest: Path) -> int:
    try:
        with open(src, "rb") as tar:
            files, _size, why, name = native.part("crew_copies").unpack(tar, dest, (MAX_FILES, wire.MAX_BODY))
    except tarfile.TarError as exc:
        raise CopyError(f"the copy could not be read: {exc}") from None
    if why:
        raise CopyError(_REFUSED[why].format(name=repr(name.decode("utf-8", "surrogateescape")[:200])))
    return files


# Returns: Why the Git patch ``patch`` (bytes) may not be applied to a working copy, or "": a
#   path outside it or inside .git, or a link it would make (mode 120000).
def patch_problem(patch: bytes) -> str:
    why, path = native.part("crew_copies").patch_problem(patch) or ("", "")
    if why == "link":
        return "the change makes a link, which Haskap does not take from a teammate"
    return f"the change touches a path Haskap does not take: {path[:200]!r}" if why else ""


# Packs a step's result into the tar ``dest``: result.json (``meta`` and the outputs named),
#   change.patch (``patch``, bytes, when there is one) and each output's file under outputs/.
# ``outputs``: [{"name", "kind", "path" (a file in folder ``root``, by its path there)}]: one that is no plain file there, or
#   has a link on the way to it, is left out.
def pack_result(dest: Path, meta: dict, patch: bytes, outputs: list[dict], root: Path) -> None:
    listed = []
    dest.parent.mkdir(parents=True, exist_ok=True)
    # (Two names of one file are packed as two files: a link is no output where it is unpacked.)
    with tarfile.open(dest, "w", format=tarfile.PAX_FORMAT, dereference=True) as tar:
        for k, o in enumerate(outputs[:MAX_OUTPUTS]):
            file = f"outputs/{k}-{_plain(Path(o['path']).name)}"
            try:
                with anchored.opened(root, o["path"]) as f:
                    tar.addfile(tar.gettarinfo(arcname=file, fileobj=f), f)
            except (anchored.UnsafePath, FileNotFoundError):
                continue
            listed.append({"name": str(o.get("name") or "")[:120],
                           "kind": str(o.get("kind") or "")[:60], "file": file})
        if patch:
            info = tarfile.TarInfo(RESULT_PATCH)
            info.size = len(patch)
            tar.addfile(info, io.BytesIO(patch))
        raw = json.dumps({**meta, "outputs": listed}).encode()
        info = tarfile.TarInfo(RESULT_JSON)
        info.size = len(raw)
        tar.addfile(info, io.BytesIO(raw))


def _plain(name: str) -> str:
    name = re.sub(r"[^\w.\- ]+", "_", name).strip(" .") or "output"
    return name[:120]


# Unpacks a step's result tar ``src`` (from its owner's Haskap) into ``dest``.
# Returns: (meta, outputs [{"name", "kind", "file" (under dest)}], whether a patch came).
# Errors: CopyError for a result that is not one.
def unpack_result(src: Path, dest: Path) -> tuple[dict, list[dict], bool]:
    unpack(src, dest)
    try:
        meta = json.loads(file_lock.read_text(dest / RESULT_JSON, encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        raise CopyError("the result has no result.json") from None
    if not isinstance(meta, dict):
        raise CopyError("the result's result.json is not an object")
    outputs = []
    for o in wire.items(meta, "outputs", MAX_OUTPUTS, []):
        if not isinstance(o, dict):
            continue
        file = str(o.get("file") or "")
        if not file.startswith("outputs/") or not safe_path(file) \
                or not (dest / file).is_file():
            continue
        name, kind = str(o.get("name") or ""), str(o.get("kind") or "")
        if not _NAME.match(name) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,59}", kind):
            continue
        outputs.append({"name": name, "kind": kind, "file": file})
    return meta, outputs, (dest / RESULT_PATCH).is_file()
