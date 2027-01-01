# harness/host/kept_copies.py
# Purpose: Keeps a run's working copy as it was at several moments, cheaply, and puts one of them
#   back, exactly, in a new folder. Every file is kept by its content, once for the whole run, and
#   what need not be kept is not: a file that is as the project's own commit has it is read back
#   from Git, and a large folder .gitignore names (installed packages, build output) is only listed
#   with each file's sha256, and taken from the copy it is still in.
# Used by: harness.host.step_starts (a step's start), harness.host.go_back, tests/host/test_kept_copies.py.
#
# Files, in the folder it is given (<run>/host/steps/files):
#   objects/<aa>/<sha256>   a file's content, or a list, compressed (zlib)
#   index-<id>.gz           what each file of one working copy was when it was read (size, times, inode,
#                           sha256), so only a file that changed is read again; the program that keeps the
#                           copy knows it itself, and writes it again once enough of it is another
#   git-objects.gz          the names of the project's own Git objects, which are never kept
# A list (its name is its sha256): {"files": {path: [mode, size, mtime_ns, sha256, how]}, "links":
#   {path: target}, "dirs": {path: mode}, "groups": {folder: sha256 of its own list}, "base",
#   "unread": [path]}. how: "s" (kept here), "g" (as commit ``base`` has it), "l" (only listed).
#   One that is much as an earlier whole one tells only what is another: {"on": the sha256 of that one,
#   "changed": {path: its row}, "gone": [path]} in place of "files", and "links" and "dirs" only where
#   they are not as there (Kept.list_of puts it together).
#
# A working copy is written by agents, so nothing in it decides what runs: Git reads it confined
# (harness.runtime.host_git.run_confined), no link is followed, and what is put back is checked
# against its sha256, so a file that is not the one that was there is never passed off as it.

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import os
import tempfile
import time
import zlib
from pathlib import Path

from harness.platform import native
from harness.runtime import file_lock

# (A working copy is gone over in Rust: harness/platform/shared/native/src/host/kept_copies.rs.)
_native = native.part("kept_copies")
# A folder (or file) .gitignore names is kept whole up to this much; a larger one is only listed.
GROUP_BYTES, GROUP_FILES = 32 * 1024 * 1024, 4000
# A larger file than this is only listed, whatever it is.
FILE_BYTES = 256 * 1024 * 1024
GIT_OBJECTS = ".git/objects"
# The files of a run's contents this process read or wrote whole, each with which file it was then (_holds).
_READ: dict[Path, tuple] = {}


# A working copy that cannot be put back; the message says why.
class KeptError(RuntimeError):
    pass


# Returns: The project's own Git objects in working copy ``ws``, None for none. (Where a run put a link in their place, or in
#   the place of a folder on the way there, they are not the project's, and nothing is read there.)
def _objects(ws: Path) -> Path | None:
    way = (ws, ws / ".git", ws / GIT_OBJECTS)
    return way[-1] if all(p.is_dir() and not p.is_symlink() and not p.is_junction() for p in way) else None


# Returns: Whether relative path ``rel`` stays inside the folder it is put in.
def _plain(rel: str) -> bool:
    return bool(rel) and not rel.startswith("/") and ".." not in rel.split("/") and "\0" not in rel


class Kept:

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

    # ---------------------------------------------------------------- contents

    def _path(self, sha: str) -> Path:
        return self.folder / "objects" / sha[:2] / sha

    # Returns: Whether content ``sha`` is kept here.
    def has(self, sha: str) -> bool:
        return bool(sha) and self._path(sha).is_file()

    # Keeps the content ``chunks`` give, whole or not at all.
    # Returns: Its sha256.
    def _put(self, chunks) -> str:
        at = self.folder / "objects"
        at.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".new-", dir=at)
        try:
            h, z = hashlib.sha256(), zlib.compressobj(1)
            with os.fdopen(fd, "wb") as f:
                for c in chunks:
                    h.update(c)
                    f.write(z.compress(c))
                f.write(z.flush())
            dest = self._path(h.hexdigest())
            dest.parent.mkdir(exist_ok=True)
            file_lock.replace(tmp, dest)
            return h.hexdigest()
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # Keeps ``data``. Returns: its sha256.
    def put(self, data: bytes) -> str:
        sha = hashlib.sha256(data).hexdigest()
        return sha if self.has(sha) else self._put([data])

    # Keeps ``doc`` as JSON. Returns: its sha256.
    def put_json(self, doc) -> str:
        return self.put(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode())

    # Returns: Content ``sha``, checked.
    # Errors: KeptError when it is not kept here, or not whole.
    def get(self, sha: str) -> bytes:
        try:
            data = zlib.decompress(self._path(sha).read_bytes())
        except (OSError, zlib.error) as exc:
            raise KeptError(f"a kept file cannot be read: {type(exc).__name__}") from exc
        if hashlib.sha256(data).hexdigest() != sha:
            raise KeptError("a kept file is not as it was kept")
        return data

    # Returns: The JSON kept as ``sha``. Errors: KeptError.
    def get_json(self, sha: str):
        try:
            return json.loads(self.get(sha))
        except ValueError as exc:
            raise KeptError("a kept list cannot be read") from exc

    # Returns: List ``sha``, whole, also when it tells only what is another than in an earlier one. Errors: KeptError.
    def list_of(self, sha: str) -> dict:
        doc = self.get_json(sha)
        if "on" not in doc:
            return doc
        on, gone = self.get_json(doc["on"]), set(doc["gone"])
        files = {p: row for p, row in on["files"].items() if p not in gone} | doc["changed"]
        return {**on, **{k: v for k, v in doc.items() if k not in ("on", "changed", "gone")},
                "files": dict(sorted(files.items()))}

    # ---------------------------------------------------------------- what was read before

    def _index(self, ws: Path) -> Path:
        key = hashlib.sha256(str(Path(ws).resolve()).encode()).hexdigest()[:16]
        return self.folder / f"index-{key}.gz"

    def _read_gz(self, path: Path, default):
        try:
            return json.loads(gzip.decompress(path.read_bytes()))
        except (OSError, ValueError, EOFError):
            return default

    # Returns: Whether file ``path`` holds a ``kind`` (dict or list): read once for as long as it stays the same file.
    def _holds(self, path: Path, kind: type) -> bool:
        try:
            st = path.stat()
        except OSError:
            return False
        now = st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
        if _READ.get(path) != now:
            if not isinstance(self._read_gz(path, None), kind):
                return False
            if len(_READ) >= 64:
                _READ.clear()
            _READ[path] = now
        return True

    def _write_gz(self, path: Path, doc) -> None:
        self._zip(path, json.dumps(doc, separators=(",", ":")).encode())

    # Writes ``data`` compressed as file ``path``, whole or not at all.
    def _zip(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".new-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(gzip.compress(data, 1))
            file_lock.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # ---------------------------------------------------------------- keeping

    # Returns: The folders and files .gitignore keeps out of the project in ``ws``, the topmost of
    #   each; [] for a folder that is no Git repository.
    def _ignored(self, ws: Path) -> list[str]:
        from harness.runtime import host_git

        if not (ws / ".git").exists():
            return []
        got = host_git.run_confined(ws, "ls-files", "-o", "-i", "--exclude-standard",
                                    "--directory", "-z")
        return [p.rstrip("/") for p in got.stdout.split("\0") if p] if got.returncode == 0 else []

    # Returns: Where the plain files of commit ``base`` are listed ({path: blob id}), read once and kept; None when they
    #   cannot be told.
    def _tree(self, ws: Path, base: str) -> Path | None:
        from harness.runtime import host_git

        if not base or not (ws / ".git").is_dir():
            return None
        at = self.folder / f"base-{base[:40]}.gz"
        if self._holds(at, dict):
            return at
        ls = host_git.run_confined(ws, "ls-tree", "-r", "-z", "--full-tree", base)
        if ls.returncode != 0:
            return None
        out = {}
        for row in ls.stdout.split("\0"):
            head, _, path = row.partition("\t")
            parts = head.split()
            if len(parts) == 3 and parts[1] == "blob" and parts[0].startswith("100"):
                out[path] = parts[2]
        self._write_gz(at, out)
        return at

    # Returns: Where the project's own Git objects in ``ws`` are named: those there when the run began.
    def _own_objects(self, ws: Path) -> Path:
        at = self.folder / "git-objects.gz"
        if not self._holds(at, list):
            self._write_gz(at, _native.names(ws, GIT_OBJECTS))
        return at

    # Keeps working copy ``ws`` as it is now; ``base``: the commit it was cloned at ("" for none).
    #   ``instead``: files at its top whose content is not kept as it is there, but as given (None:
    #   left out).
    # Returns: The name of its list.
    # Errors: OSError when it cannot be read or kept.
    def keep(self, ws: Path, *, base: str = "", instead: dict[str, bytes | None] | None = None
             ) -> str:
        ws, began = Path(ws), time.time_ns()
        tree, own, index = self._tree(ws, base), self._own_objects(ws), self._index(ws)
        sha, read = _native.keep(self.folder / "objects", {
            "ws": ws, "base": base, "index": index, "tree": tree, "own": own,
            "ignored": lambda: self._ignored(ws),
            "limits": {"group_bytes": GROUP_BYTES, "group_files": GROUP_FILES, "file_bytes": FILE_BYTES},
            "began": began}, list((instead or {}).items()))
        if read is not None:
            self._zip(index, read)
        return sha

    # ---------------------------------------------------------------- putting back

    # Returns: What list ``sha`` cannot be given back of the working copies ``sources`` still hold:
    #   {"files": [a path of the project], "folders": [a folder .gitignore names, only listed]}.
    # Errors: KeptError when the list itself is gone.
    def missing(self, sha: str, sources) -> dict:
        doc = self.list_of(sha)
        sources, out = [Path(s) for s in sources], {"files": list(doc["unread"]), "folders": []}
        copies = [(s, self._index(s)) for s in sources]
        gone, lost = _native.missing(self.folder / "objects", doc["files"], True, copies), []
        for rel, how in gone:
            (lost if how == "g" else out["files"]).append(rel)
        if lost and not self._has_commit(sources, doc["base"]):
            out["files"] += lost
        for g, part in doc["groups"].items():
            if _native.missing(self.folder / "objects", self.list_of(part)["files"], False, copies):
                out["folders"].append(g)
        return out

    @staticmethod
    def _has_commit(sources: list[Path], base: str) -> bool:
        from harness.runtime import host_git

        return bool(base) and any((s / ".git").is_dir() and host_git.run_confined(
            s, "cat-file", "-e", f"{base}^{{tree}}").returncode == 0 for s in sources)

    # Puts list ``sha`` back as folder ``dest`` (which must not exist), taking what is not kept here
    #   from the working copies ``sources``.
    # Returns: The folders left out, whole, because what was in them is there no more (missing).
    # Errors: KeptError when a file of the project cannot be had, OSError; ``dest`` is removed.
    def restore(self, sha: str, dest: Path, sources) -> list[str]:
        dest, sources = Path(dest), [Path(s) for s in sources]
        lost = self.missing(sha, sources)
        if lost["files"]:
            raise KeptError("not kept: " + ", ".join(sorted(lost["files"])[:5]))
        doc = self.list_of(sha)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.mkdir()
        try:
            with tempfile.TemporaryDirectory(prefix=".base-", dir=dest.parent) as tmp:
                own = _BaseTree(Path(tmp), sources, doc["base"])
                parts = [doc, *(self.list_of(p) for g, p in doc["groups"].items()
                                if g not in lost["folders"])]
                for part in parts:
                    for rel in sorted(part["dirs"]):
                        if _plain(rel):
                            (dest / rel).mkdir(parents=True, exist_ok=True)
                self._git_objects(dest, sources)
                for part in parts:
                    for rel, row in part["files"].items():
                        self._put_back(dest, rel, row, sources, own)
                    for rel, target in part["links"].items():
                        if _plain(rel):
                            os.symlink(target, dest / rel)
                # (Modes last, and from the inside out: a folder may be read only.)
                for part in parts:
                    for rel in sorted(part["dirs"], reverse=True):
                        if _plain(rel):
                            os.chmod(dest / rel, int(part["dirs"][rel]))
            self._whole(dest)
        except BaseException:
            file_lock.rmtree(dest, ignore_errors=True)
            raise
        return lost["folders"]

    # Copies the Git objects of ``sources`` into ``dest``: more than its history needs does no harm,
    #   as each is named by its content.
    @staticmethod
    def _git_objects(dest: Path, sources: list[Path]) -> None:
        if not (dest / ".git").is_dir():
            return
        for ws in filter(_objects, sources):
            _native.add(ws, GIT_OBJECTS, dest / GIT_OBJECTS)

    # Writes the file ``row`` lists at ``rel`` in ``dest``.
    # Errors: KeptError when no source has it as it was.
    def _put_back(self, dest: Path, rel: str, row: list, sources: list[Path], own) -> None:
        if not _plain(rel):
            raise KeptError(f"{rel!r} is no path of the project")
        mode, size, mtime, sha, how = row
        to = dest / rel
        to.parent.mkdir(parents=True, exist_ok=True)
        if to.exists() and rel.startswith(GIT_OBJECTS + "/"):
            return
        if how == "s" and self.has(sha):
            to.write_bytes(self.get(sha))
        else:
            # (Each read by handles, from the folder down: a working copy may be changing.)
            for at in (*sources, own):
                at = at.tree() if isinstance(at, _BaseTree) else at
                if at is not None and _native.take(at, rel, to, size, sha):
                    break
            else:
                raise KeptError(f"not kept: {rel}")
        os.chmod(to, int(mode))
        os.utime(to, ns=(int(mtime), int(mtime)))

    # Errors: KeptError when ``dest`` is a Git repository whose commit cannot be read.
    @staticmethod
    def _whole(dest: Path) -> None:
        from harness.runtime import host_git

        if not (dest / ".git").is_dir():
            return
        head, tree = host_git.run_confined_each(dest, ("rev-parse", "--verify", "--quiet", "HEAD"),
                                                ("cat-file", "-e", "HEAD^{tree}"))
        if head.returncode == 0 and tree.returncode != 0:
            raise KeptError("the history of the working copy is not whole")

    # Takes what lists ``shas`` name over into ``other``, another run's: a kept file never changes, so
    #   both name the same one on disk.
    def share(self, other: Kept, shas) -> None:
        todo, done = [s for s in shas if s], set()
        while todo:
            sha = todo.pop()
            if sha in done:
                continue
            done.add(sha)
            self.link(other, sha)
            doc = self.get_json(sha)
            for row in (doc["changed"] if "on" in doc else doc["files"]).values():
                if row[4] == "s" and row[3] not in done:
                    done.add(row[3])
                    self.link(other, row[3])
            todo += [*(doc.get("groups") or {}).values(), *([doc["on"]] if "on" in doc else [])]
        other.folder.mkdir(parents=True, exist_ok=True)
        for p in (*self.folder.glob("base-*.gz"), self.folder / "git-objects.gz"):
            if p.is_file():
                (other.folder / p.name).write_bytes(p.read_bytes())

    # Puts content ``sha`` in ``other`` as well.
    def link(self, other: Kept, sha: str) -> None:
        if not sha or other.has(sha) or not self.has(sha):
            return
        to = other._path(sha)
        to.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(self._path(sha), to)
        except OSError:
            to.write_bytes(self._path(sha).read_bytes())


# The project's files as commit ``base`` has them, laid out in ``folder`` when the first is asked for.
class _BaseTree:

    def __init__(self, folder: Path, sources: list[Path], base: str) -> None:
        self.folder, self.sources, self.base = folder, sources, base
        self.at: Path | None = None

    # Returns: The folder with the commit's files (none when it cannot be read), None with no commit.
    def tree(self) -> Path | None:
        from harness.host import route_copies
        from harness.runtime import host_git

        if not self.base:
            return None
        if self.at is None:
            self.at = self.folder / "tree"
            self.at.mkdir()
            copies = route_copies.Copies(self.folder / "git")
            copies.objects_from = tuple(at.resolve() for at in map(_objects, self.sources) if at)
            with contextlib.suppress(route_copies.CopiesError, host_git.GitError):
                copies.settle(self.base, self.at)
        return self.at


__all__ = ("Kept", "KeptError")
