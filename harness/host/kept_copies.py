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
#   index-<id>.gz           what each file of one working copy was when it was last read (size, times,
#                           inode, sha256), so only a file that changed is read again
#   git-objects.gz          the names of the project's own Git objects, which are never kept
# A list (its name is its sha256): {"files": {path: [mode, size, mtime_ns, sha256, how]}, "links":
#   {path: target}, "dirs": {path: mode}, "groups": {folder: sha256 of its own list}, "base",
#   "unread": [path]}. how: "s" (kept here), "g" (as commit ``base`` has it), "l" (only listed).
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
import stat
import tempfile
import time
import zlib
from pathlib import Path

from harness.runtime import file_lock

# A folder (or file) .gitignore names is kept whole up to this much; a larger one is only listed.
GROUP_BYTES, GROUP_FILES = 32 * 1024 * 1024, 4000
# A larger file than this is only listed, whatever it is.
FILE_BYTES = 256 * 1024 * 1024
_CHUNK = 1 << 20
# A file changed this shortly before it was read may have changed again with the same times.
_RACY_NS = 20_000_000
GIT_OBJECTS = ".git/objects"


# A working copy that cannot be put back; the message says why.
class KeptError(RuntimeError):
    pass


# Returns: (the sha256, the Git blob id with hash ``git`` ("sha1", "sha256" or "" for none)) of file ``p``.
def _digests(p: Path, size: int, git: str) -> tuple[str, str]:
    h = hashlib.sha256()
    g = hashlib.new(git, b"blob %d\0" % size, usedforsecurity=False) if git else None
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
            if g is not None:
                g.update(chunk)
    return h.hexdigest(), g.hexdigest() if g is not None else ""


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

    # ---------------------------------------------------------------- what was read before

    def _index(self, ws: Path) -> Path:
        key = hashlib.sha256(str(Path(ws).resolve()).encode()).hexdigest()[:16]
        return self.folder / f"index-{key}.gz"

    def _read_gz(self, path: Path, default):
        try:
            return json.loads(gzip.decompress(path.read_bytes()))
        except (OSError, ValueError, EOFError):
            return default

    def _write_gz(self, path: Path, doc) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".new-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(gzip.compress(json.dumps(doc, separators=(",", ":")).encode(), 1))
            file_lock.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # Returns: The sha256 file ``rel`` (its lstat ``st``) had when it was last read, "" when it may
    #   have changed since.
    @staticmethod
    def _known(index: dict, rel: str, st) -> str:
        was = (index.get("files") or {}).get(rel)
        if was and was[:4] == [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino] \
                and max(st.st_mtime_ns, st.st_ctime_ns) < int(index.get("at") or 0) - _RACY_NS:
            return str(was[4])
        return ""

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

    # Returns: {path: (blob id, how it names one: "sha1" or "sha256")} of commit ``base``'s plain
    #   files, read once and kept.
    def _tree(self, ws: Path, base: str) -> dict[str, str]:
        from harness.runtime import host_git

        if not base or not (ws / ".git").is_dir():
            return {}
        at = self.folder / f"base-{base[:40]}.gz"
        got = self._read_gz(at, None)
        if isinstance(got, dict):
            return got
        ls = host_git.run_confined(ws, "ls-tree", "-r", "-z", "--full-tree", base)
        if ls.returncode != 0:
            return {}
        out = {}
        for row in ls.stdout.split("\0"):
            head, _, path = row.partition("\t")
            parts = head.split()
            if len(parts) == 3 and parts[1] == "blob" and parts[0].startswith("100"):
                out[path] = parts[2]
        self._write_gz(at, out)
        return out

    # Returns: The project's own Git objects in ``ws``, by name: those there when the run began.
    def _own_objects(self, ws: Path) -> set[str]:
        at = self.folder / "git-objects.gz"
        got = self._read_gz(at, None)
        if isinstance(got, list):
            return set(got)
        root, names = ws / GIT_OBJECTS, []
        for here, _dirs, files in os.walk(root):
            names += [(Path(here) / f).relative_to(ws).as_posix() for f in files]
        self._write_gz(at, sorted(names))
        return set(names)

    # Keeps working copy ``ws`` as it is now; ``base``: the commit it was cloned at ("" for none).
    #   ``instead``: files at its top whose content is not kept as it is there, but as given (None:
    #   left out).
    # Returns: The name of its list.
    # Errors: OSError when it cannot be read or kept.
    def keep(self, ws: Path, *, base: str = "", instead: dict[str, bytes | None] | None = None
             ) -> str:
        ws, instead, began = Path(ws), dict(instead or {}), time.time_ns()
        index, tree, own = self._read_gz(self._index(ws), {}), self._tree(ws, base), \
            self._own_objects(ws)
        files: dict[str, os.stat_result] = {}
        links: dict[str, str] = {}
        dirs: dict[str, int] = {}
        unread: list[str] = []

        def failed(exc: OSError) -> None:
            unread.append(os.path.relpath(exc.filename or ws, ws))

        for here, inside, names in os.walk(ws, followlinks=False, onerror=failed):
            at = os.path.relpath(here, ws).replace(os.sep, "/")
            pre = "" if at == "." else at + "/"
            for name in list(inside):
                rel, p = pre + name, os.path.join(here, name)
                if os.path.islink(p):
                    inside.remove(name)
                    links[rel] = os.readlink(p)
                else:
                    dirs[rel] = stat.S_IMODE(os.lstat(p).st_mode)
            for name in names:
                rel, p = pre + name, os.path.join(here, name)
                if rel in instead or rel in own:
                    continue
                st = os.lstat(p)
                if stat.S_ISLNK(st.st_mode):
                    links[rel] = os.readlink(p)
                elif stat.S_ISREG(st.st_mode):
                    files[rel] = st
                # (A pipe, a socket or a device is a running program's, not the project's.)
        groups = self._large(self._ignored(ws), files)
        rows: dict[str, list] = {}
        seen: dict[str, list] = {}
        for rel, st in files.items():
            listed = _group_of(rel, groups) != "" or st.st_size > FILE_BYTES
            sha = self._known(index, rel, st)
            how = str(((index.get("files") or {}).get(rel) or [""])[-1]) if sha else ""
            if not how or how == "s" and not self.has(sha) or how == "l" and not listed:
                try:
                    oid = tree.get(rel, "")
                    sha, blob = _digests(ws / rel, st.st_size,
                                         {40: "sha1", 64: "sha256"}.get(len(oid), ""))
                    how = "g" if oid and blob == oid else "l" if listed else "s"
                    if how == "s" and not self.has(sha):
                        with open(ws / rel, "rb") as f:
                            sha = self._put(iter(lambda f=f: f.read(_CHUNK), b""))
                except OSError:
                    unread.append(rel)
                    continue
            rows[rel] = [stat.S_IMODE(st.st_mode), st.st_size, st.st_mtime_ns, sha, how]
            seen[rel] = [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, sha, how]
        for rel, data in instead.items():
            if data is not None:
                rows[rel] = [0o600, len(data), began, self.put(data), "s"]
        self._write_gz(self._index(ws), {"at": began, "files": seen})
        # (A folder that is only listed has a list of its own, kept once while it does not change.)
        parts = {g: self.put_json({"files": _under(rows, g), "links": _under(links, g),
                                   "dirs": _under(dirs, g)}) for g in groups}
        whole = [d if not groups else {k: v for k, v in d.items() if not _group_of(k, groups)}
                 for d in (rows, links, dirs)]
        return self.put_json({"files": whole[0], "links": whole[1], "dirs": whole[2],
                              "groups": parts, "base": base, "unread": sorted(set(unread))})

    # Returns: Those of ``ignored`` too large to be kept whole.
    @staticmethod
    def _large(ignored: list[str], files: dict[str, os.stat_result]) -> list[str]:
        size: dict[str, list[int]] = {}
        names = set(ignored)
        for rel, st in files.items():
            g = _group_of(rel, names)
            if g:
                s = size.setdefault(g, [0, 0])
                s[0] += st.st_size
                s[1] += 1
        return sorted(g for g, (b, n) in size.items() if b > GROUP_BYTES or n > GROUP_FILES)

    # ---------------------------------------------------------------- putting back

    # Returns: What list ``sha`` cannot be given back of the working copies ``sources`` still hold:
    #   {"files": [a path of the project], "folders": [a folder .gitignore names, only listed]}.
    # Errors: KeptError when the list itself is gone.
    def missing(self, sha: str, sources) -> dict:
        doc = self.get_json(sha)
        sources, out = [Path(s) for s in sources], {"files": list(doc["unread"]), "folders": []}
        indexes = [self._read_gz(self._index(s), {}) for s in sources]

        def there(rel: str, row: list) -> bool:
            return any(self._same(s / rel, row, i, rel) for s, i in
                       zip(sources, indexes, strict=True))

        lost = []
        for rel, row in doc["files"].items():
            if row[4] == "s" and self.has(row[3]) or there(rel, row):
                continue
            (lost if row[4] == "g" else out["files"]).append(rel)
        if lost and not self._has_commit(sources, doc["base"]):
            out["files"] += lost
        for g, part in doc["groups"].items():
            if not all(there(rel, row) for rel, row in self.get_json(part)["files"].items()):
                out["folders"].append(g)
        return out

    # Returns: Whether the file at ``p`` is the one ``row`` lists.
    def _same(self, p: Path, row: list, index: dict, rel: str) -> bool:
        try:
            st = os.lstat(p)
            if not stat.S_ISREG(st.st_mode) or st.st_size != row[1]:
                return False
            return (self._known(index, rel, st) or _digests(p, st.st_size, "")[0]) == row[3]
        except OSError:
            return False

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
        doc = self.get_json(sha)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.mkdir()
        try:
            with tempfile.TemporaryDirectory(prefix=".base-", dir=dest.parent) as tmp:
                own = _BaseTree(Path(tmp), sources, doc["base"])
                parts = [doc, *(self.get_json(p) for g, p in doc["groups"].items()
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
        import shutil

        if not (dest / ".git").is_dir():
            return
        for s in sources:
            root = s / GIT_OBJECTS
            for here, inside, names in os.walk(root, followlinks=False):
                to = dest / GIT_OBJECTS / os.path.relpath(here, root)
                to.mkdir(parents=True, exist_ok=True)
                inside[:] = [d for d in inside if not os.path.islink(os.path.join(here, d))]
                for name in names:
                    p = Path(here) / name
                    if not (to / name).exists() and not p.is_symlink() and p.is_file():
                        shutil.copyfile(p, to / name)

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
            for p in (*(s / rel for s in sources), own):
                p = p.file(rel) if isinstance(p, _BaseTree) else p
                if p is not None and _copied(p, to, size, sha):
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
        head = host_git.run_confined(dest, "rev-parse", "--verify", "--quiet", "HEAD")
        if head.returncode == 0 and host_git.run_confined(
                dest, "cat-file", "-e", "HEAD^{tree}").returncode != 0:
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
            for row in doc["files"].values():
                if row[4] == "s" and row[3] not in done:
                    done.add(row[3])
                    self.link(other, row[3])
            todo += list((doc.get("groups") or {}).values())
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

    # Returns: Where the commit's file ``rel`` is, or None when the commit cannot be had.
    def file(self, rel: str) -> Path | None:
        from harness.host import route_copies
        from harness.runtime import host_git

        if not self.base:
            return None
        if self.at is None:
            self.at = self.folder / "tree"
            self.at.mkdir()
            copies = route_copies.Copies(self.folder / "git")
            repo = copies._repo(route_copies.RUN)
            (repo / "objects" / "info").mkdir(parents=True, exist_ok=True)
            (repo / "objects" / "info" / "alternates").write_text("".join(
                f"{(s / GIT_OBJECTS).resolve()}\n" for s in self.sources
                if (s / GIT_OBJECTS).is_dir()), encoding="utf-8")
            with contextlib.suppress(route_copies.CopiesError, host_git.GitError):
                copies.settle(self.base, self.at)
        return self.at / rel


# Copies file ``p`` to ``to`` when it is a plain file of ``size`` bytes and sha256 ``sha``.
# Returns: Whether it was.
def _copied(p: Path, to: Path, size: int, sha: str) -> bool:
    try:
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode) or st.st_size != size:
            return False
        h = hashlib.sha256()
        with open(p, "rb") as f, open(to, "wb") as out:
            for chunk in iter(lambda: f.read(_CHUNK), b""):
                h.update(chunk)
                out.write(chunk)
    except OSError:
        to.unlink(missing_ok=True)
        return False
    if h.hexdigest() == sha:
        return True
    to.unlink(missing_ok=True)
    return False


# Returns: The one of ``groups`` path ``rel`` is, or is in; "" for none.
def _group_of(rel: str, groups) -> str:
    if not groups:
        return ""
    if rel in groups:
        return rel
    at = rel.rfind("/")
    while at > 0:
        if rel[:at] in groups:
            return rel[:at]
        at = rel.rfind("/", 0, at)
    return ""


# Returns: The items of ``d`` whose path is ``folder`` or in it.
def _under(d: dict, folder: str) -> dict:
    return {k: v for k, v in d.items() if k == folder or k.startswith(folder + "/")}


__all__ = ("Kept", "KeptError")
