# harness/runtime/macos_venv.py
# Purpose: Relocate Python virtual environments a native macOS worker tool names onto an
#   interpreter a worker UID can run, as read-only copies inside the slot's run root.
# Used by: harness.runtime.macos_staging (Workspace, with a worker lease).

"""Python venvs for native worker slots, without access to the owner's home.

A venv is a small tree (``pyvenv.cfg``, ``bin/``, ``lib/pythonX.Y/site-packages``)
whose ``bin/python`` links to a *base* interpreter and whose console scripts
carry the venv's absolute path in their ``#!`` line. A worker UID cannot
traverse the owner's home, so a venv there, or one whose base interpreter is
there (a uv-managed Python in ``~/.local/share/uv``), cannot run in a slot.

``plan`` decides how a venv can run, without executing anything from it:

- ``system``: its base interpreter and standard library are in a
  worker-readable system place the worker policy already grants (Homebrew,
  Command Line Tools, a python.org framework, or Haskap's bundled runtime
  installed outside the home). If the base is inside a bundled runtime
  (``RUNTIME-MANIFEST.json``), its interpreter files must match the manifest.
- ``bundled``: its base is Haskap's bundled runtime but that runtime is only in
  the owner's home (a development build). The interpreter and standard
  library (and ``site-packages`` only if the venv includes system packages)
  are copied, every file checked against the manifest's sha256, and the venv
  is pointed at the copy.
- anything else is refused with the reason: an interpreter that exists only in
  the owner's home and is not manifest-verified cannot be relocated safely.

``relocate`` copies the venv (never following a link; links that leave it or
reach owner-only places are dropped) and rewrites only what names the old
locations: ``pyvenv.cfg`` ``home``/``executable``, the ``bin/python*`` links
to the base interpreter, and the venv's own path in ``bin/`` scripts. Python
then derives ``sys.prefix`` from the copy's location. Copies are created with
read-only modes (0400/0500 files, 0500 directories); the worker policy grants
them for reading only and copy-back never returns them.

``fingerprint`` keys a copy by the owner venv's metadata and the relocation
plan; ``snapshot`` records the copy's own metadata (including ctime and inode,
which a writer cannot restore) so a cached copy is validated before every
reuse. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path

PYVENV = "pyvenv.cfg"
MANIFEST = "RUNTIME-MANIFEST.json"
HERE = Path(__file__).resolve()
MAX_CFG = 64 * 1024
MAX_MANIFEST = 64 * 1024 * 1024
MAX_SCRIPT = 1024 * 1024
MAX_FILES = 250_000
MAX_BYTES = 8 * 1024 ** 3
MAX_DEPTH = 64
MAX_LINK_HOPS = 40
DIR_MODE = 0o500
FILE_MODE = 0o400
EXEC_MODE = 0o500
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC
_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC
_VERSION = re.compile(r"(\d+)\.(\d+)")

REFUSED_HOME = (
    "a Python venv's base interpreter is only in the owner's home (for example a "
    "uv-managed Python) and is not Haskap's manifest-verified bundled runtime, so a "
    "worker slot cannot run it; recreate the venv with a system Python (Homebrew, "
    "python.org, Command Line Tools) or Haskap's bundled Python")


class VenvError(ValueError):
    """A venv that cannot be relocated safely; nothing was granted or copied."""


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _join(rel: str, name: str) -> str:
    return name if not rel else rel + "/" + name


def world_reachable(path) -> bool:
    """Whether another non-root UID can read path by its mode bits alone."""
    try:
        real = Path(os.path.realpath(path))
        for parent in reversed(real.parents):
            if not os.stat(parent).st_mode & stat.S_IXOTH:
                return False
        info = os.stat(real)
    except OSError:
        return False
    need = stat.S_IROTH | (stat.S_IXOTH if stat.S_ISDIR(info.st_mode) else 0)
    return info.st_mode & need == need


def _open_dir(path) -> int:
    """A directory fd reached without following any link, from "/" down."""
    path = os.fspath(path)
    if not os.path.isabs(path):
        raise VenvError("venv paths must be absolute")
    fd = os.open("/", _DIR)
    try:
        for part in Path(path).parts[1:]:
            if part in (".", ".."):
                raise VenvError("venv paths must be normalised")
            try:
                nxt = os.open(part, _DIR, dir_fd=fd)
            except OSError as error:
                raise VenvError("a venv directory is missing or is a link") from error
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read_small(path, limit) -> bytes:
    parent = _open_dir(os.path.dirname(path))
    try:
        try:
            fd = os.open(os.path.basename(path), _READ, dir_fd=parent)
        except OSError as error:
            raise VenvError("a venv file is missing or is a link") from error
    finally:
        os.close(parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise VenvError("a venv file is not a small regular file")
        os.set_blocking(fd, True)
        data = b""
        while chunk := os.read(fd, 1024 * 1024):
            data += chunk
            if len(data) > limit:
                raise VenvError("a venv file is not a small regular file")
        return data
    finally:
        os.close(fd)


# ------------------------------------------------------------------ discovery

def parents_resolved(path: str) -> str:
    """path normalised with every parent resolved; its final component is kept as named."""
    norm = os.path.normpath(path)
    head, tail = os.path.split(norm)
    return os.path.join(os.path.realpath(head), tail) if tail else norm


def find_venv(path):
    """The venv directory holding path (one with its own pyvenv.cfg), or None.

    The final component is not resolved, so ``venv/bin/python`` (a link to the
    base interpreter) still belongs to its venv. A venv directory that is
    itself a link is not one.
    """
    if not isinstance(path, str) or not os.path.isabs(path) or "\0" in path:
        return None
    current = parents_resolved(path)
    for _ in range(MAX_DEPTH):
        try:
            cfg = os.lstat(os.path.join(current, PYVENV))
            if stat.S_ISREG(cfg.st_mode) and stat.S_ISDIR(os.lstat(current).st_mode):
                return current
        except OSError:
            pass
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent
    return None


def is_venv_fd(fd) -> bool:
    """Whether the directory open at fd is a venv (holds a regular pyvenv.cfg)."""
    try:
        return stat.S_ISREG(os.stat(PYVENV, dir_fd=fd, follow_symlinks=False).st_mode)
    except OSError:
        return False


def read_cfg(venv: str) -> dict:
    """pyvenv.cfg as {lower-case key: value}; never follows a link."""
    data = _read_small(os.path.join(venv, PYVENV), MAX_CFG)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise VenvError("a venv's pyvenv.cfg is not UTF-8") from error
    cfg = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            cfg[key.strip().lower()] = value.strip()
    return cfg


def _version(cfg: dict, venv: str) -> str:
    for key in ("version_info", "version"):
        match = _VERSION.match(cfg.get(key, ""))
        if match:
            return "{}.{}".format(*match.groups())
    try:
        libs = [n for n in os.listdir(os.path.join(venv, "lib"))
                if re.fullmatch(r"python\d+\.\d+", n)]
    except OSError:
        libs = []
    if len(libs) == 1:
        return libs[0][len("python"):]
    raise VenvError("a venv's Python version could not be determined")


def base_interpreter(venv: str, cfg: dict, version: str) -> str:
    """The real path of a venv's base interpreter (bin/python's link, else pyvenv.cfg home)."""
    names = ("python" + version, "python3", "python")
    candidates = []
    for name in names:
        link = os.path.join(venv, "bin", name)
        if os.path.islink(link):
            candidates.append(os.path.realpath(link))
    home = cfg.get("home", "")
    if os.path.isabs(home):
        candidates += [os.path.realpath(os.path.join(home, n)) for n in names]
    for candidate in candidates:
        if _under(candidate, venv):
            continue
        try:
            info = os.stat(candidate)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_mode & 0o111:
            return candidate
    raise VenvError("a venv's base interpreter could not be found")


def bundled_runtimes():
    """Haskap's bundled runtime roots (each with RUNTIME-MANIFEST.json) this process knows.

    The packaged app runs on its bundled runtime (``sys.base_prefix`` is its
    ``python/`` folder); a development checkout may hold a staged one.
    """
    found = []
    for root in (Path(sys.base_prefix).parent, Path(sys.prefix).parent,
                 HERE.parents[2] / "desktop" / "electron" / "staged" / "runtime"):
        if (root / MANIFEST).is_file() and not (root / MANIFEST).is_symlink():
            found.append(os.path.realpath(root))
    return list(dict.fromkeys(found))


def _sha256_fd(fd) -> str:
    digest = hashlib.sha256()
    while chunk := os.read(fd, 1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def tree_digest(files: dict, links: dict) -> str:
    """The manifest digest (stage_runtime.py / runtime_manifest.cjs treeDigest)."""
    digest = hashlib.sha256()
    for rel in sorted(files, key=lambda r: r.encode()):
        digest.update(b"F\0" + rel.encode() + b"\0" + files[rel].encode() + b"\n")
    for rel in sorted(links, key=lambda r: r.encode()):
        digest.update(b"L\0" + rel.encode() + b"\0" + links[rel].encode() + b"\n")
    return digest.hexdigest()


def _file_sha256(root: str, rel: str) -> str:
    parent = _open_dir(os.path.dirname(os.path.join(root, rel)))
    try:
        fd = os.open(os.path.basename(rel), _READ, dir_fd=parent)
    except OSError as error:
        raise VenvError("a bundled runtime file is missing or is a link") from error
    finally:
        os.close(parent)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise VenvError("a bundled runtime file is not a regular file")
        os.set_blocking(fd, True)
        return _sha256_fd(fd)
    finally:
        os.close(fd)


def read_manifest(runtime: str) -> dict:
    """A bundled runtime's manifest, internally consistent (its digest matches its entries)."""
    try:
        manifest = json.loads(_read_small(os.path.join(runtime, MANIFEST), MAX_MANIFEST))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise VenvError("the bundled runtime manifest is not readable") from error
    if (not isinstance(manifest, dict) or manifest.get("format") != 1
            or not isinstance(manifest.get("files"), dict)
            or not isinstance(manifest.get("symlinks", {}), dict)
            or not isinstance(manifest.get("digest"), str)):
        raise VenvError("the bundled runtime manifest is not readable")
    if tree_digest(manifest["files"], manifest.get("symlinks", {})) != manifest["digest"]:
        raise VenvError("the bundled runtime manifest digest does not match its entries")
    return manifest


def interpreter_files(manifest: dict):
    """(interpreter, libpython) relative paths the manifest names (runtime_manifest.cjs INTERPRETER)."""
    python = manifest.get("python") if isinstance(manifest.get("python"), dict) else {}
    binary = python.get("binary") or "python/bin/python3.12"
    match = re.fullmatch(r"python/bin/python(\d+\.\d+)", binary)
    if not match:
        raise VenvError("the bundled runtime manifest names an unexpected interpreter")
    return binary, f"python/lib/libpython{match.group(1)}.dylib"


def verify_interpreter(runtime: str) -> dict:
    """The manifest, after the interpreter files are checked against it (as on every app start)."""
    manifest = read_manifest(runtime)
    for rel in interpreter_files(manifest):
        expected = manifest["files"].get(rel)
        if not expected or _file_sha256(runtime, rel) != expected:
            raise VenvError("the bundled Python differs from its manifest; reinstall Haskap")
    return manifest


# ------------------------------------------------------------------ planning

class Plan:
    """How one venv runs in a worker slot."""

    def __init__(self, venv, cfg, version, base, prefix, include_system, mode,
                 runtime=None, manifest=None):
        self.venv = venv
        self.cfg = cfg
        self.version = version
        self.base = base
        self.prefix = prefix
        self.include_system = include_system
        self.mode = mode
        self.runtime = runtime
        self.manifest = manifest

    def identity(self) -> str:
        return "\0".join([self.mode, self.base, self.version, str(self.include_system),
                          (self.manifest or {}).get("digest", "")])


def plan(venv: str, *, system, home, bundled=()) -> Plan:
    """Decide how venv can run in a worker slot, or refuse (VenvError) with the reason."""
    cfg = read_cfg(venv)
    version = _version(cfg, venv)
    base = base_interpreter(venv, cfg, version)
    prefix = os.path.dirname(os.path.dirname(base))
    stdlib = os.path.join(prefix, "lib", "python" + version)
    if not os.path.isfile(os.path.join(stdlib, "os.py")):
        raise VenvError("a venv's base interpreter has no standard library beside it")
    include_system = cfg.get("include-system-site-packages", "false").lower() == "true"
    runtime = manifest = None
    for root in bundled:
        root = os.path.realpath(root)
        if _under(base, root):
            manifest = verify_interpreter(root)
            if base != os.path.join(root, interpreter_files(manifest)[0]):
                raise VenvError("a venv's base interpreter is not the bundled runtime's Python")
            runtime = root
            break
    system = [os.path.realpath(s) for s in system]
    in_place = (not _under(base, home) and not _under(prefix, home)
                and any(_under(base, s) for s in system)
                and any(_under(prefix, s) for s in system)
                and world_reachable(base) and world_reachable(stdlib))
    if in_place:
        return Plan(venv, cfg, version, base, prefix, include_system, "system",
                    runtime, manifest)
    if runtime is not None:
        return Plan(venv, cfg, version, base, prefix, include_system, "bundled",
                    runtime, manifest)
    raise VenvError(REFUSED_HOME)


# ------------------------------------------------------------------ scanning

def _scan(root: str, skip) -> dict:
    """{rel: (kind, info, link)} beneath root, never following a link; size-limited."""
    found = {}
    totals = [0, 0]
    fd = _open_dir(root)
    try:
        _walk(fd, "", skip, found, totals)
    finally:
        os.close(fd)
    return found


def _walk(fd, rel, skip, found, totals):
    with os.scandir(fd) as entries:
        items = sorted(entries, key=lambda e: e.name)
    for entry in items:
        child = _join(rel, entry.name)
        if skip(child):
            continue
        info = entry.stat(follow_symlinks=False)
        mode = info.st_mode
        kind = ("l" if stat.S_ISLNK(mode) else "d" if stat.S_ISDIR(mode)
                else "f" if stat.S_ISREG(mode) else "x")
        link = os.readlink(entry.name, dir_fd=fd) if kind == "l" else None
        found[child] = (kind, info, link)
        totals[0] += 1
        totals[1] += info.st_size if kind == "f" else 0
        if totals[0] > MAX_FILES or totals[1] > MAX_BYTES:
            raise VenvError("a venv is larger than the staging limit")
        if kind == "d":
            sub = os.open(entry.name, _DIR, dir_fd=fd)
            try:
                _walk(sub, child, skip, found, totals)
            finally:
                os.close(sub)


def fingerprint(venv: str, skip, extra: str = "") -> str:
    """A key for the owner venv's current state (names, kinds, sizes, times, modes, links)."""
    digest = hashlib.sha256(extra.encode() + b"\n")
    for rel, (kind, info, link) in sorted(_scan(venv, skip).items()):
        digest.update((f"{rel}\0{kind}\0{info.st_size:d}\0{info.st_mtime_ns:d}\0"
                       f"{stat.S_IMODE(info.st_mode):o}\0{link or ''}\n").encode())
    return digest.hexdigest()


def snapshot(root: str) -> str:
    """The copy's own state, including ctime and inode, which a writer cannot restore."""
    digest = hashlib.sha256()
    try:
        top = os.stat(root, follow_symlinks=False)
    except OSError:
        return ""
    digest.update(f"{top.st_ino:d}\0{top.st_ctime_ns:d}\0{top.st_mode:o}\n".encode())
    for rel, (kind, info, link) in sorted(_scan(root, lambda rel: False).items()):
        digest.update((f"{rel}\0{kind}\0{info.st_ino:d}\0{info.st_size:d}\0"
                       f"{info.st_mtime_ns:d}\0{info.st_ctime_ns:d}\0{info.st_mode:o}\0"
                       f"{link or ''}\n").encode())
    return digest.hexdigest()


def _link_inside(rel: str, target: str, lookup) -> bool:
    """Whether a relative link resolves inside its tree, following link components."""
    if not target or os.path.isabs(target) or "\0" in target or not rel:
        return False
    parts = rel.split("/")[:-1]
    todo = target.split("/")
    hops = 0
    while todo:
        part = todo.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return False
            parts.pop()
            continue
        parts.append(part)
        sig = lookup("/".join(parts))
        if sig is not None and sig[0] == "l":
            hops += 1
            if hops > MAX_LINK_HOPS or not sig[2] or os.path.isabs(sig[2]):
                return False
            parts.pop()
            todo = sig[2].split("/") + todo
    return True


# ------------------------------------------------------------------ copying

def _mkdirs(root_fd, parts):
    """An fd for root/parts..., creating missing directories (0700); never follows a link."""
    fd = os.dup(root_fd)
    try:
        for part in parts:
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            nxt = os.open(part, _DIR, dir_fd=fd)
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


def _write(dfd, name, data: bytes, executable: bool):
    wfd = os.open(name, _CREATE, EXEC_MODE if executable else FILE_MODE, dir_fd=dfd)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(wfd, view):]
    finally:
        os.close(wfd)


def _copy_fd(sfd, sname, dfd, dname, *, expect=None, edit=None):
    """Copy one regular file without following a link; returns its source sha256."""
    try:
        rfd = os.open(sname, _READ, dir_fd=sfd)
    except OSError as error:
        raise VenvError("a venv file could not be read without following a link") from error
    try:
        info = os.fstat(rfd)
        if not stat.S_ISREG(info.st_mode):
            raise VenvError("a venv entry is not a regular file")
        os.set_blocking(rfd, True)
        executable = bool(info.st_mode & 0o100)
        digest = hashlib.sha256()
        if edit is not None and info.st_size <= MAX_SCRIPT:
            data = b""
            while chunk := os.read(rfd, 1024 * 1024):
                data += chunk
            digest.update(data)
            if expect is not None and digest.hexdigest() != expect:
                raise VenvError("a bundled runtime file differs from its manifest")
            _write(dfd, dname, edit(data), executable)
            return digest.hexdigest()
        wfd = os.open(dname, _CREATE, EXEC_MODE if executable else FILE_MODE, dir_fd=dfd)
        try:
            while chunk := os.read(rfd, 1024 * 1024):
                digest.update(chunk)
                view = memoryview(chunk)
                while view:
                    view = view[os.write(wfd, view):]
            if os.utime in os.supports_fd:
                os.utime(wfd, ns=(info.st_atime_ns, info.st_mtime_ns))
        finally:
            os.close(wfd)
        if expect is not None and digest.hexdigest() != expect:
            raise VenvError("a bundled runtime file differs from its manifest")
        return digest.hexdigest()
    finally:
        os.close(rfd)


def _seal(path: str):
    """Make a finished copy read-only: directories 0500, bottom-up, never through a link."""
    fd = _open_dir(path)
    try:
        _seal_fd(fd)
        os.fchmod(fd, DIR_MODE)
    finally:
        os.close(fd)


def _seal_fd(fd):
    with os.scandir(fd) as entries:
        names = [e.name for e in entries if e.is_dir(follow_symlinks=False)]
    for name in names:
        sub = os.open(name, _DIR, dir_fd=fd)
        try:
            _seal_fd(sub)
            os.fchmod(sub, DIR_MODE)
        finally:
            os.close(sub)


def _script_prefixes(data: bytes, venv: str):
    """Old venv locations a bin/ script names in its #! line (or pip's 'exec' form)."""
    found = set()
    for line in data.split(b"\n", 2)[:2]:
        match = re.match(rb"""(?:#!\s*|'''exec'\s+["']?)(/[^\s"']+)/bin/[^\s/"']+""", line)
        if match:
            prefix = match.group(1).decode("utf-8", "surrogateescape")
            if os.path.realpath(prefix) == venv:
                found.add(prefix)
    return found


def relocate(plan: Plan, dest: str, *, interpreter: str, skip) -> dict:
    """Copy plan.venv to dest (which must not exist), pointed at interpreter; read-only.

    Returns {rel: sha256} of every copied file. Only the venv's own entries
    are copied. A ``bin/`` link that resolves to the base interpreter becomes a
    link to ``interpreter`` (a relative one that stays inside is kept); every
    other link is kept only when it resolves inside the venv, else dropped.
    """
    venv = plan.venv
    found = _scan(venv, skip)
    lookup = found.get
    prefixes = {venv}
    bin_files = [r for r, s in found.items() if s[0] == "f" and r.startswith("bin/")
                 and r.count("/") == 1 and s[1].st_size <= MAX_SCRIPT]
    for rel in bin_files:
        try:
            prefixes |= _script_prefixes(_read_small(os.path.join(venv, rel), MAX_SCRIPT), venv)
        except VenvError:
            continue
    pattern = re.compile(b"(" + b"|".join(re.escape(p.encode("utf-8", "surrogateescape"))
                                         for p in sorted(prefixes, key=len, reverse=True))
                         + rb""")(?=[/"'\s:]|$)""")
    new = dest.encode("utf-8", "surrogateescape")

    # A #! line cannot hold a path with whitespace (a slot's run root is under
    # "Application Support") or one longer than 127 bytes; pip then writes the
    # same /bin/sh wrapper used here, which Python reads as a string literal.
    wrap = bool((len(new) > 110 or re.search(rb"\s", new))
                and not re.search(rb"""["$`\\]|'''""", new))

    def edit_script(data: bytes) -> bytes:
        first, _sep, rest = data.partition(b"\n")
        match = re.fullmatch(rb"#!\s*(\S+)/bin/([^\s/]+)\s*", first)
        if wrap and match and pattern.fullmatch(match.group(1)):
            data = (b"#!/bin/sh\n'''exec' \"" + new + b"/bin/" + match.group(2)
                    + b"\" \"$0\" \"$@\"\n' '''\n" + rest)
        return pattern.sub(lambda m: new, data)

    def edit_cfg(data: bytes) -> bytes:
        lines = []
        for line in data.decode("utf-8").splitlines():
            key = line.split("=", 1)[0].strip().lower() if "=" in line else ""
            if key == "home":
                line = "home = " + os.path.dirname(interpreter)
            elif key in ("executable", "base-executable"):
                line = f"{key} = {interpreter}"
            elif key == "command":
                continue
            lines.append(line)
        return ("\n".join(lines) + "\n").encode("utf-8")

    os.mkdir(dest, 0o700)
    hashes = {}
    sfd_root = _open_dir(venv)
    dfd_root = _open_dir(dest)
    try:
        for rel in sorted(found, key=lambda r: (r.count("/"), r)):
            kind, _info, link = found[rel]
            parts = rel.split("/")
            sfd = _mkdirs_src(sfd_root, parts[:-1])
            try:
                dfd = _mkdirs(dfd_root, parts[:-1])
                try:
                    name = parts[-1]
                    if kind == "d":
                        try:
                            os.mkdir(name, 0o700, dir_fd=dfd)
                        except FileExistsError:
                            pass
                    elif kind == "l":
                        target = None
                        absolute = os.path.join(venv, os.path.dirname(rel), link)
                        inside = _link_inside(rel, link, lookup)
                        if parts[0] == "bin" and len(parts) == 2 and \
                                os.path.realpath(absolute) == plan.base:
                            target = link if inside else interpreter
                        elif inside:
                            target = link
                        if target is not None:
                            os.symlink(target, name, dir_fd=dfd)
                    elif kind == "f":
                        edit = None
                        if rel == PYVENV:
                            edit = edit_cfg
                        elif rel in bin_files:
                            edit = edit_script
                        hashes[rel] = _copy_fd(sfd, name, dfd, name, edit=edit)
                finally:
                    os.close(dfd)
            finally:
                os.close(sfd)
    finally:
        os.close(sfd_root)
        os.close(dfd_root)
    _seal(dest)
    return hashes


def _mkdirs_src(root_fd, parts):
    fd = os.dup(root_fd)
    try:
        for part in parts:
            try:
                nxt = os.open(part, _DIR, dir_fd=fd)
            except OSError as error:
                raise VenvError("a venv directory changed while it was copied") from error
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


def copy_runtime(plan: Plan, dest: str) -> dict:
    """Copy the bundled runtime's interpreter and standard library to dest, verified.

    Every file is checked against the manifest's sha256 while it is copied and
    every link must be relative and stay inside ``python/``. ``site-packages``
    is copied only for a venv that includes system packages. Returns
    {rel: sha256}. The copy is read-only.
    """
    manifest = plan.manifest
    runtime = plan.runtime
    site = f"python/lib/python{plan.version}/site-packages/"
    links = manifest.get("symlinks", {})

    def wanted(rel):
        return rel.startswith("python/") and (plan.include_system or not rel.startswith(site))

    files = {r: h for r, h in manifest["files"].items() if wanted(r)}
    chosen = {r: t for r, t in links.items() if wanted(r)}
    for rel in interpreter_files(manifest):
        if rel not in files:
            raise VenvError("the bundled runtime manifest omits its interpreter")
    if len(files) + len(chosen) > MAX_FILES:
        raise VenvError("the bundled runtime is larger than the staging limit")
    for rel in [*files, *chosen]:
        if rel.startswith("/") or any(p in ("", ".", "..") for p in rel.split("/")):
            raise VenvError("the bundled runtime manifest names an unsafe path")

    def lookup(rel):
        return ("l", None, chosen[rel]) if rel in chosen else None

    for rel, target in chosen.items():
        if not _link_inside(rel, target, lookup) or not _under(
                os.path.normpath(os.path.join(os.path.dirname(rel), target)), "python"):
            raise VenvError("a bundled runtime link leaves the runtime")
    os.mkdir(dest, 0o700)
    hashes = {}
    sfd_root = _open_dir(runtime)
    dfd_root = _open_dir(dest)
    try:
        for rel in sorted(files):
            parts = rel.split("/")
            sfd = _mkdirs_src(sfd_root, parts[:-1])
            try:
                dfd = _mkdirs(dfd_root, parts[:-1])
                try:
                    hashes[rel] = _copy_fd(sfd, parts[-1], dfd, parts[-1], expect=files[rel])
                finally:
                    os.close(dfd)
            finally:
                os.close(sfd)
        for rel, target in sorted(chosen.items()):
            parts = rel.split("/")
            dfd = _mkdirs(dfd_root, parts[:-1])
            try:
                os.symlink(target, parts[-1], dir_fd=dfd)
            finally:
                os.close(dfd)
    finally:
        os.close(sfd_root)
        os.close(dfd_root)
    _seal(dest)
    return hashes
