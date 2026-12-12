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
import os
import re
import tarfile
from pathlib import Path

from harness.crews import wire
from harness.runtime import file_lock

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
    if not rel or rel.startswith("/") or "\\" in rel or "\x00" in rel or re.match(r"^[A-Za-z]:", rel):
        return False
    parts = rel.split("/")
    return all(p not in ("", ".", "..") for p in parts) and ".git" not in parts


# Packs folder ``src`` into the tar ``dest``: its regular files and folders (never .git, a link,
#   or a device), each at its path under ``src``.
# Returns: (files packed, bytes packed).
# Errors: CopyError past MAX_FILES files or wire.MAX_BODY bytes.
def pack(src: Path, dest: Path) -> tuple[int, int]:
    src = Path(src)
    files = size = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(dest, "w", format=tarfile.PAX_FORMAT) as tar:
        if not src.is_dir():
            return 0, 0
        for here, dirs, names in os.walk(src, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d != ".git"
                             and not os.path.islink(os.path.join(here, d)))
            for d in dirs:
                p = Path(here) / d
                info = tarfile.TarInfo(p.relative_to(src).as_posix())
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(info)
            for name in sorted(names):
                p = Path(here) / name
                if p.is_symlink() or not p.is_file():
                    continue
                files += 1
                st = p.stat()
                size += st.st_size
                if files > MAX_FILES or size > wire.MAX_BODY:
                    raise CopyError("the working copy is too large to send to a teammate "
                                    f"(more than {MAX_FILES} files or "
                                    f"{wire.MAX_BODY // (1024 * 1024)} MB)")
                info = tarfile.TarInfo(p.relative_to(src).as_posix())
                info.size, info.mode = st.st_size, 0o755 if st.st_mode & 0o111 else 0o644
                info.mtime = int(st.st_mtime)
                with open(p, "rb") as f:
                    tar.addfile(info, f)
    return files, size


# Unpacks the tar ``src`` (from a teammate) into folder ``dest``: only regular files and
#   folders, each at a safe path (safe_path); anything else is refused, and nothing is written
#   outside ``dest``.
# Returns: The files written.
# Errors: CopyError for a tar that is not one, or holds a member Haskap refuses.
def unpack(src: Path, dest: Path) -> int:
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    files = size = 0
    try:
        with tarfile.open(src, "r:") as tar:
            for info in tar:
                name = info.name.rstrip("/")
                if not safe_path(name):
                    raise CopyError(f"the copy holds a path Haskap refuses: {name[:200]!r}")
                target = (root / name)
                if root not in target.resolve().parents:
                    raise CopyError(f"the copy holds a path outside it: {name[:200]!r}")
                if info.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not info.isreg():
                    raise CopyError(f"the copy holds something other than a file: {name[:200]!r}")
                files += 1
                size += info.size
                if files > MAX_FILES or size > wire.MAX_BODY:
                    raise CopyError("the copy is larger than Haskap takes")
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.is_symlink() or target.exists() and not target.is_file():
                    raise CopyError(f"the copy names a path twice: {name[:200]!r}")
                f = tar.extractfile(info)
                if f is None:
                    raise CopyError(f"{name[:200]!r} could not be read")
                with f, open(target, "wb") as out:
                    while chunk := f.read(1 << 20):
                        out.write(chunk)
                os.chmod(target, 0o755 if info.mode & 0o111 else 0o644)
    except tarfile.TarError as exc:
        raise CopyError(f"the copy could not be read: {exc}") from None
    return files


# Returns: Why the Git patch ``patch`` (bytes) may not be applied to a working copy, or "": a
#   path outside it or inside .git, or a link it would make (mode 120000).
def patch_problem(patch: bytes) -> str:
    for raw in patch.split(b"\n"):
        line = raw.decode("utf-8", "replace").rstrip("\r")
        if line.startswith("diff --git "):
            m = re.fullmatch(r'diff --git "?a/(.+?)"? "?b/(.+?)"?', line)
            paths = [m.group(1), m.group(2)] if m else [""]
        elif line.startswith(("--- ", "+++ ")):
            p = line[4:].strip().strip('"')
            if p == "/dev/null":
                continue
            paths = [p[2:] if p[:2] in ("a/", "b/") else ""]
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            paths = [line.split(" ", 2)[2].strip('"')]
        elif re.match(r"^(new file mode|new mode|old mode|deleted file mode) 120000", line) \
                or re.match(r"^index [0-9a-f]+\.\.[0-9a-f]+ 120000", line):
            return "the change makes a link, which Haskap does not take from a teammate"
        else:
            continue
        for p in paths:
            if not safe_path(p):
                return f"the change touches a path Haskap does not take: {p[:200]!r}"
    return ""


# Packs a step's result into the tar ``dest``: result.json (``meta`` and the outputs named),
#   change.patch (``patch``, bytes, when there is one) and each output's file under outputs/.
# ``outputs``: [{"name", "kind", "path" (a file on this computer)}].
def pack_result(dest: Path, meta: dict, patch: bytes, outputs: list[dict]) -> None:
    listed = []
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(dest, "w", format=tarfile.PAX_FORMAT) as tar:
        for k, o in enumerate(outputs[:MAX_OUTPUTS]):
            p = Path(o["path"])
            if p.is_symlink() or not p.is_file():
                continue
            file = f"outputs/{k}-{_plain(p.name)}"
            tar.add(str(p), arcname=file, recursive=False)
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
