# harness/runtime/macos_staging.py
# Purpose: Workspace staging for native macOS worker execution: copies of the trees a worker
#   tool may use, inside its leased slot's run root, and validated return of what it changed.
# Used by: harness.runtime.macos_exec (Service with a worker lease).

"""Stage a run's working trees into a worker slot and return results safely.

A worker UID cannot traverse the owner's home, so a tool launched in a slot
cannot use the owner's real candidate, snapshot, check, scratch or runtime
paths. Every path a tool request names (after the broker has authorised it
against the run's grants) is mapped to a copy beneath the lease's run root:

- the topmost requested path becomes one staged *tree*; later requests inside
  it reuse that copy, refreshed from the owner side first;
- read-only runtime inputs the worker cannot reach (the Haskap source, the
  harness's own files) are staged read-only, only when a request names them;
- a Python venv a request names is never part of a tree: it is relocated as a
  read-only copy onto a worker-readable interpreter (harness.runtime.macos_venv),
  or refused when its interpreter exists only in the owner's home;
- the run's credential denials, masked places and the broker's own private
  files are never copied; links are never followed, and a link is copied only
  when it stays inside its tree or names a worker-readable system place.

Results go back only from the owner process, from a scan of the staged tree
that never follows a link, after validating every changed entry: no special
files, no link that leaves its tree or reaches an excluded place, no change to
a protected input, and no change where the owner side also changed (a conflict
refuses rather than guessing). Nothing is executed to transfer results, and
the owner's existing snapshot, review, final-check and Git approval flows read
the owner's trees exactly as before.

Synchronisation is three-way against the state recorded at the last transfer,
so neither side's unrelated changes are overwritten. Standard library only.
"""

from __future__ import annotations

import errno
import importlib.util
import os
import pwd
import re
import secrets
import shutil
import stat
import threading
import time
from pathlib import Path

MAX_FILES = 250_000
MAX_BYTES = 8 * 1024 ** 3
MAX_LINK_HOPS = 40
MAX_INTERVAL = 2.0
STAGE_DIR_MODE = 0o700
STAGE_FILE_MODE = 0o600
STAGE_EXEC_MODE = 0o700
OWNER_FILE_MODE = 0o644
OWNER_EXEC_MODE = 0o755
RUNTIME_SKIP = frozenset({"__pycache__"})
TEMP_PREFIX = ".haskap-stage-"
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC
_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC


class StagingError(ValueError):
    """A refused staging or return; the owner's trees are left as they were."""


def _sibling(name):
    spec = importlib.util.spec_from_file_location(
        "_haskap_native_" + name, Path(__file__).resolve().with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Venv relocation (harness.runtime.macos_venv); its VenvError is reported as StagingError.
venvs = _sibling("macos_venv")


class VenvCopy:
    """A relocated read-only venv (or bundled runtime) copy beneath the stage."""

    def __init__(self, owner, stage, key, check, runtime=None):
        self.owner = owner
        self.stage = stage
        self.key = key
        self.check = check
        self.runtime = runtime
        self.live = 0


# Paths embedded in one argument: "--opt=/path", "-X/path" (also "-X=/path")
# and "key=/path". Only a value that starts with "/" is a path candidate, so
# relative values, URLs ("https://...") and plain words are left alone.
_LONG_OPTION = re.compile(r"(--[A-Za-z0-9][A-Za-z0-9._-]*=)(/.*)", re.DOTALL)
_SHORT_OPTION = re.compile(r"(-[A-Za-z]=?)(/.*)", re.DOTALL)
_KEY_VALUE = re.compile(r"([A-Za-z_][A-Za-z0-9_.-]*=)(/.*)", re.DOTALL)
# Option or key names whose value a tool writes. Any other embedded path is
# authorised as a read; a misclassified write still meets the per-tool
# Seatbelt policy, which grants writes only to staged write grants, and a
# read-only tree's changes are never returned.
WRITE_OPTIONS = frozenset({
    "o", "of", "out", "output", "outdir", "out-dir", "out_dir", "output-dir", "output_dir",
    "outfile", "out-file", "output-file", "output_file", "dest", "destination", "target-dir",
    "build-dir", "cache-dir", "log-file", "logfile", "report-dir", "junitxml", "basetemp",
})


def embedded_path(arg):
    """(prefix, values, writes) for an argument that embeds absolute paths, else None.

    ``values`` holds one path, or each element of a ":"-separated list whose
    elements are all absolute (``PATH=/a/bin:/b/bin``). A whole-path argument,
    a multi-line argument (a script) or a value holding "://" is not one.
    """
    if not isinstance(arg, str) or arg.startswith("/") or "\n" in arg:
        return None
    for pattern in (_LONG_OPTION, _SHORT_OPTION, _KEY_VALUE):
        match = pattern.fullmatch(arg)
        if match is None:
            continue
        prefix, value = match.groups()
        if "://" in value:
            return None
        parts = value.split(os.pathsep)
        if len(parts) > 1 and not all(p.startswith("/") for p in parts):
            parts = [value]
        name = prefix.lstrip("-").rstrip("=").lower()
        return prefix, parts, name in WRITE_OPTIONS
    return None


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _join(rel: str, name: str) -> str:
    return name if not rel else rel + "/" + name


def _depth(rel: str) -> int:
    return 0 if not rel else rel.count("/") + 1


def _signature(info, link=None):
    mode = info.st_mode
    if stat.S_ISLNK(mode):
        return ("l", link)
    if stat.S_ISDIR(mode):
        return ("d",)
    if stat.S_ISREG(mode):
        return ("f", info.st_size, info.st_mtime_ns, bool(mode & 0o100))
    return ("x",)


def open_dir(path) -> int:
    """A directory fd reached without following any link, from "/" down."""
    path = os.fspath(path)
    if not os.path.isabs(path):
        raise StagingError("staging paths must be absolute")
    fd = os.open("/", _DIR)
    try:
        for part in Path(path).parts[1:]:
            if part in (".", ".."):
                raise StagingError("staging paths must be normalised")
            try:
                nxt = os.open(part, _DIR, dir_fd=fd)
            except OSError as error:
                raise StagingError("a staging directory is missing or is a link") from error
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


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


def owner_home() -> str:
    try:
        return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        return os.path.realpath(os.path.expanduser("~"))


def split_defaults(defaults, *, home=None):
    """(worker-readable system places, owner-only places a worker cannot reach)."""
    home = home or owner_home()
    system, owner = [], []
    for item in dict.fromkeys(os.path.realpath(p) for p in defaults):
        if _under(item, home) or _under(home, item) or not world_reachable(item):
            owner.append(item)
        else:
            system.append(item)
    return system, owner


class Tree:
    """One staged copy: an owner path and its place beneath the stage root."""

    def __init__(self, owner: str, stage: str, *, runtime: bool, skip):
        self.owner = owner
        self.stage = stage
        self.runtime = runtime
        self.skip = skip
        self.writable = False
        self.live = 0
        # rel -> (owner signature, stage signature) at the last transfer.
        self.base: dict = {}
        self.skipped: set = set()
        # Staged protected inputs named by the latest request using this tree.
        self.protected: list = []

    def side(self, which):
        return self.owner if which == "owner" else self.stage


class Workspace:
    """The staged trees of one leased worker run, owned by the broker."""

    def __init__(self, root, *, exclude=(), system=(), runtime_roots=(), home=None,
                 min_interval=0.1, bundled=None):
        self.root = Path(root)
        if self.root.exists() or self.root.is_symlink():
            raise StagingError("the stage root already exists")
        self.root.mkdir(mode=STAGE_DIR_MODE)
        os.chmod(self.root, STAGE_DIR_MODE)
        self.empty = self.root / "empty"
        self.empty.mkdir(mode=STAGE_DIR_MODE)
        self.exclude = [os.path.realpath(p) for p in exclude]
        self.system = [os.path.realpath(p) for p in system]
        self.runtime_roots = sorted({os.path.realpath(p) for p in runtime_roots},
                                    key=lambda p: (len(p), p))
        self.home = home or owner_home()
        self.trees: list[Tree] = []
        self.lock = threading.RLock()
        self.count = 0
        self.min_interval = min_interval
        self.last = 0.0
        self.closed = False
        # Relocated venvs: owner venv -> VenvCopy; replaced copies still in use;
        # verified bundled runtime copies by (manifest digest, with site-packages).
        self.bundled = [os.path.realpath(p) for p in (
            venvs.bundled_runtimes() if bundled is None else bundled)]
        self.venvs: dict = {}
        self.retired: list = []
        self.runtimes: dict = {}
        self.venv_count = 0

    # ------------------------------------------------------------ mapping

    def _tree_for(self, path: str):
        for tree in self.trees:
            if _under(path, tree.owner):
                return tree
        return None

    def _translate(self, path: str):
        for copy in self.venvs.values():
            if _under(path, copy.owner):
                return copy.stage + path[len(copy.owner):]
        tree = self._tree_for(path)
        if tree is None:
            return None
        return tree.stage + path[len(tree.owner):]

    def translate(self, value: str) -> str:
        """An absolute owner path inside a staged tree as its staged path; else unchanged."""
        if not isinstance(value, str) or not os.path.isabs(value):
            return value
        with self.lock:
            mapped = self._translate(os.path.normpath(value))
            if mapped is None:
                real = os.path.realpath(value)
                mapped = self._translate(real)
        return value if mapped is None else mapped

    def _excluded(self, path: str) -> bool:
        return any(_under(path, e) for e in self.exclude)

    def _skip_for(self, owner: str, runtime: bool):
        def skip(rel: str) -> bool:
            if runtime and rel.rsplit("/", 1)[-1] in RUNTIME_SKIP:
                return True
            if rel.rsplit("/", 1)[-1].startswith(TEMP_PREFIX):
                return True
            return self._excluded(owner if not rel else owner + "/" + rel)
        return skip

    def _runtime_root(self, path: str):
        for root in self.runtime_roots:
            if _under(path, root):
                return root
        return None

    def _stage_root_allowed(self, path: str):
        if path == "/" or _under(self.home, path) or path == self.home:
            raise StagingError("refusing to stage a home folder or one of its parents")
        if self._excluded(path):
            raise StagingError("refusing to stage an excluded place")
        if _under(path, str(self.root)) or _under(str(self.root), path):
            raise StagingError("refusing to stage the stage itself")

    def _new_tree(self, path: str, *, runtime: bool) -> Tree:
        self._stage_root_allowed(path)
        if not (os.path.isdir(path) or os.path.isfile(path)) or os.path.islink(path):
            raise StagingError("a staged path must be an existing file or directory")
        self.count += 1
        holder = self.root / ("%s%02d" % ("rt" if runtime else "t", self.count))
        holder.mkdir(mode=STAGE_DIR_MODE)
        name = os.path.basename(path) or "root"
        tree = Tree(path, str(holder / name), runtime=runtime,
                    skip=self._skip_for(path, runtime))
        try:
            self._reconcile(tree, "in")
        except BaseException:
            shutil.rmtree(holder, ignore_errors=True)
            raise
        self.trees.append(tree)
        return tree

    def _drop(self, tree: Tree):
        self.trees.remove(tree)
        shutil.rmtree(Path(tree.stage).parent, ignore_errors=True)

    def _ensure(self, path: str, *, runtime=False) -> Tree:
        """The tree holding path, staging (or absorbing nested trees) when needed."""
        tree = self._tree_for(path)
        if tree is not None:
            return tree
        inner = [t for t in self.trees if _under(t.owner, path)]
        if any(t.live for t in inner):
            raise StagingError("a staged tree inside this path is in use by a worker tool")
        for t in inner:
            if t.writable:
                self._reconcile(t, "out")
            self._drop(t)
        return self._new_tree(path, runtime=runtime)

    # ------------------------------------------------------------ venvs

    def _holder(self, label: str) -> Path:
        parent = self.root / "venvs"
        if not parent.exists():
            parent.mkdir(mode=STAGE_DIR_MODE)
        self.venv_count += 1
        holder = parent / ("%s%02d-%s" % (label[0], self.venv_count, label[1:17]))
        holder.mkdir(mode=STAGE_DIR_MODE)
        return holder

    @staticmethod
    def _validate(copy: VenvCopy):
        """A cached copy is used again only if nothing changed it since it was made."""
        for item in (copy, copy.runtime):
            if item is not None and venvs.snapshot(item.stage) != item.check:
                raise StagingError("a relocated Python venv changed after it was copied; "
                                   "it is not used again")

    def _runtime_copy(self, plan) -> VenvCopy:
        """The verified copy of Haskap's bundled runtime a relocated venv runs on."""
        key = (plan.manifest["digest"], plan.include_system)
        copy = self.runtimes.get(key)
        if copy is not None:
            self._validate(copy)
            return copy
        holder = self._holder("r" + plan.manifest["digest"])
        dest = str(holder / "runtime")
        try:
            venvs.copy_runtime(plan, dest)
            copy = VenvCopy(plan.runtime, dest, key, venvs.snapshot(dest))
        except BaseException:
            remove_tree(holder)
            raise
        self.runtimes[key] = copy
        return copy

    def _venv(self, owner: str) -> VenvCopy:
        """The validated, read-only relocated copy of one owner venv, made when needed.

        Keyed by the owner venv's metadata and its relocation plan: an
        unchanged venv is not copied again, a changed one gets a new copy (the
        old one is removed once no tool uses it).
        """
        try:
            plan = venvs.plan(owner, system=self.system, home=self.home, bundled=self.bundled)
            skip = self._skip_for(owner, True)
            key = venvs.fingerprint(owner, skip, owner + "\0" + plan.identity())
            current = self.venvs.get(owner)
            if current is not None and current.key == key:
                self._validate(current)
                return current
            runtime = None
            interpreter = plan.base
            if plan.mode == "bundled":
                runtime = self._runtime_copy(plan)
                interpreter = os.path.join(runtime.stage,
                                           venvs.interpreter_files(plan.manifest)[0])
            holder = self._holder("v" + key)
            dest = str(holder / os.path.basename(owner))
            try:
                venvs.relocate(plan, dest, interpreter=interpreter, skip=skip)
                copy = VenvCopy(owner, dest, key, venvs.snapshot(dest), runtime)
            except BaseException:
                remove_tree(holder)
                raise
        except venvs.VenvError as error:
            raise StagingError(str(error)) from None
        except OSError as error:
            raise StagingError("a Python venv could not be relocated (%s)"
                               % type(error).__name__) from None
        if current is not None:
            self.retired.append(current)
        self.venvs[owner] = copy
        self._purge()
        return copy

    def _purge(self):
        """Remove replaced or vanished venv copies that no tool is using."""
        for owner, copy in list(self.venvs.items()):
            if not copy.live and not os.path.lexists(owner):
                del self.venvs[owner]
                self.retired.append(copy)
        for copy in list(self.retired):
            if not copy.live:
                self.retired.remove(copy)
                remove_tree(Path(copy.stage).parent)

    # ------------------------------------------------------------ requests

    def prepare(self, *, argv, writes, readable, hidden, protected, env, cwd, run_root):
        """Stage what one authorised request names and translate it.

        Returns (job, argv, writes, readable, hidden, protected, env, cwd) where
        every path is staged, in the run root, or a worker-readable system
        place. ``job`` is passed to ``sync`` and ``finish``.
        """
        run_root = os.path.realpath(run_root)
        with self.lock:
            if self.closed:
                raise StagingError("the staged workspace is closed")
            for tree in [t for t in self.trees if not t.live and not os.path.lexists(t.owner)]:
                self._drop(tree)
            self._purge()
            used, wrote, used_venvs = [], [], []

            def keep(path):
                return _under(path, run_root) or any(_under(path, s) for s in self.system)

            stage_root = str(self.root)

            def use_venv(venv):
                if self._excluded(venv):
                    raise StagingError("refusing to stage an excluded place")
                copy = self._venv(venv)
                for item in (copy, copy.runtime):
                    if item is not None and item not in used_venvs:
                        used_venvs.append(item)
                return copy

            def stage(path, *, write=False):
                real = os.path.realpath(path)
                if _under(real, run_root) and (_under(real, stage_root)
                                               or _under(stage_root, real)):
                    # Only through a tree: a direct grant would expose every copy.
                    raise StagingError("a worker grant cannot name the staged workspace")
                if keep(real):
                    return real
                venv = venvs.find_venv(real)
                if venv is not None and not keep(venv):
                    # A venv is a read-only relocated copy, never part of a tree.
                    if write:
                        raise StagingError("worker tools cannot write a Python venv; "
                                           "it is staged read-only")
                    use_venv(venv)
                    return self._translate(real)
                runtime = self._runtime_root(real)
                if write and runtime is not None:
                    raise StagingError("worker tools cannot write a runtime input")
                if not os.path.lexists(real):
                    tree = self._tree_for(real)
                    if tree is None:
                        return None
                else:
                    tree = self._ensure(runtime or real, runtime=runtime is not None)
                if tree.runtime and write:
                    raise StagingError("worker tools cannot write a runtime input")
                if tree not in used:
                    used.append(tree)
                if write and tree not in wrote:
                    wrote.append(tree)
                return self._translate(real)

            new_writes = [p for p in (stage(str(w), write=True) for w in writes) if p]
            new_reads = [p for p in (stage(str(r)) for r in readable) if p]
            new_protected = [p for p in (stage(str(x)) for x in protected) if p]
            grant_w = [os.path.realpath(str(w)) for w in writes]
            grant_p = [os.path.realpath(str(x)) for x in protected]
            grant_r = [*grant_w, *grant_p, *(os.path.realpath(str(r)) for r in readable)]
            masked = [os.path.realpath(str(h)) for h in hidden]

            def relocated(value):
                """A whole path inside an authorised venv as its relocated copy, else None.

                The venv (found without resolving the path's last component, so
                ``venv/bin/python`` stays in its venv) must lie in this
                request's grants or a runtime input; the whole read-only copy
                and its interpreter become readable, nothing else.
                """
                if not isinstance(value, str) or not os.path.isabs(value) or "\0" in value:
                    return None
                named = venvs.parents_resolved(value)
                venv = venvs.find_venv(named)
                if venv is None or keep(venv) or self._excluded(venv) or \
                        any(_under(venv, h) for h in masked) or \
                        _under(venv, stage_root) or _under(stage_root, venv):
                    return None
                if not (any(_under(venv, g) for g in grant_r)
                        or self._runtime_root(venv) is not None):
                    return None
                copy = use_venv(venv)
                new_reads.append(copy.stage)
                if copy.runtime is not None:
                    new_reads.append(copy.runtime.stage)
                return copy.stage + named[len(venv):]

            def embedded(value, write):
                """The staged path for one path embedded in an argument, or refuse.

                Authorised against this request's (already checked) grants on
                the owner's real path first; anything else is refused rather
                than passed through untranslated.
                """
                if not write:
                    mapped = relocated(value)
                    if mapped is not None:
                        return mapped + ("/" if value.endswith("/") else "")
                real = os.path.realpath(value)
                if self._excluded(real) or any(_under(real, h) for h in masked):
                    raise StagingError("an argument names a hidden or excluded path")
                if _under(real, stage_root) or _under(stage_root, real):
                    raise StagingError("a worker grant cannot name the staged workspace")
                if _under(real, run_root):
                    return real
                if write:
                    if not any(_under(real, g) for g in grant_w):
                        raise StagingError("an argument writes a path outside this tool's "
                                           "write grants")
                    if any(_under(real, p) for p in grant_p):
                        raise StagingError("an argument writes a protected input")
                elif any(_under(real, s) for s in self.system):
                    return real
                elif not (any(_under(real, g) for g in grant_r)
                          or self._runtime_root(real) is not None):
                    raise StagingError("an argument names a path outside this tool's grants")
                mapped = stage(real, write=write)
                if mapped is None:
                    raise StagingError("an argument names a path that is not staged")
                runtime = self._runtime_root(real)
                if runtime is not None:
                    new_reads.append(self._translate(runtime))
                if value.endswith("/") and not mapped.endswith("/"):
                    mapped += "/"
                return mapped

            new_argv = []
            for arg in argv:
                mapped = relocated(arg) if os.path.isabs(arg) else None
                if mapped is not None:
                    new_argv.append(mapped)
                    continue
                if os.path.isabs(arg) and not keep(os.path.realpath(arg)) and \
                        self._runtime_root(os.path.realpath(arg)) is not None:
                    # The whole read-only runtime tree (a package needs its
                    # siblings), never more than that tree.
                    if stage(arg):
                        new_reads.append(self._translate(
                            self._runtime_root(os.path.realpath(arg))))
                found = embedded_path(arg)
                if found is not None:
                    prefix, values, write = found
                    new_argv.append(prefix + os.pathsep.join(
                        embedded(v, write) for v in values))
                    continue
                new_argv.append(self.translate(arg))
            def env_path(part):
                # A venv in PATH or VIRTUAL_ENV is relocated like an argument;
                # one that cannot run in a slot only fails the tool if the tool
                # names it, so the value then stays as it was.
                try:
                    return relocated(part) or self.translate(part)
                except StagingError:
                    return self.translate(part)

            new_env = {}
            for key, value in env.items():
                parts = value.split(os.pathsep) if os.pathsep in value else [value]
                new_env[key] = os.pathsep.join(env_path(p) for p in parts)
            real_cwd = os.path.realpath(cwd)
            if keep(real_cwd):
                new_cwd = real_cwd
            else:
                new_cwd = self._translate(real_cwd)
                if new_cwd is None or not os.path.isdir(new_cwd):
                    new_cwd = str(self.empty)
            new_hidden = []
            for item in hidden:
                mapped = self._translate(os.path.realpath(str(item)))
                if mapped is not None:
                    new_hidden.append(mapped)
            for tree in used:
                tree.protected = [p for p in new_protected if _under(p, tree.stage)]
            # Owner-side changes since the last transfer reach the copies first.
            for tree in used:
                self._reconcile(tree, "in")
            for tree in used:
                tree.live += 1
            runtime_copies = list(self.runtimes.values())
            for copy in used_venvs:
                copy.live += 1
                if copy in runtime_copies:
                    # The verified interpreter a relocated venv runs on: read-only.
                    new_reads.append(copy.stage)
            for tree in wrote:
                tree.writable = True
            job = {"used": used, "wrote": wrote, "protected": new_protected, "last": 0.0,
                   "venvs": used_venvs}
            return (job, new_argv, new_writes, list(dict.fromkeys(new_reads)), new_hidden,
                    new_protected, new_env, new_cwd)

    def sync(self, job, *, force=False):
        """Return a tool's staged changes to the owner side (validated, three-way)."""
        if not job["wrote"]:
            return
        wait = self.min_interval - (time.monotonic() - job["last"])
        if wait > 0 and not force:
            time.sleep(wait)
        with self.lock:
            started = time.monotonic()
            for tree in job["wrote"]:
                if tree in self.trees:
                    self._reconcile(tree, "out", protected=job["protected"])
            job["last"] = time.monotonic()
            # Back off on large trees: at most half the time is spent scanning.
            self.min_interval = min(MAX_INTERVAL, max(self.min_interval,
                                                      2 * (job["last"] - started)))

    def finish(self, job):
        """After the tool ended: its final return, then it no longer holds its trees."""
        try:
            self.sync(job, force=True)
        finally:
            with self.lock:
                for tree in job["used"]:
                    tree.live = max(0, tree.live - 1)
                for copy in job.get("venvs", ()):
                    copy.live = max(0, copy.live - 1)
                job["used"], job["wrote"], job["venvs"] = [], [], []
                self._purge()

    def close(self) -> list:
        """Final return of every writable tree, then remove the whole stage."""
        problems = []
        with self.lock:
            if self.closed:
                return problems
            self.closed = True
            for tree in list(self.trees):
                if tree.writable:
                    try:
                        self._reconcile(tree, "out")
                    except (OSError, StagingError) as error:
                        problems.append("staged results were not returned: %s" % (
                            error if isinstance(error, StagingError) else type(error).__name__))
            self.trees = []
            remove_tree(self.root)
            if os.path.lexists(self.root):
                problems.append("the staged workspace could not be removed")
        return problems

    # ------------------------------------------------------------ transfer

    def _scan(self, tree: Tree, which: str) -> dict:
        base = tree.side(which)
        parent, name = os.path.dirname(base), os.path.basename(base)
        found = {}
        totals = [0, 0]
        pfd = open_dir(parent)
        try:
            try:
                info = os.stat(name, dir_fd=pfd, follow_symlinks=False)
            except FileNotFoundError:
                return found
            if stat.S_ISLNK(info.st_mode):
                raise StagingError("a staged tree root was replaced by a link")
            found[""] = _signature(info)
            if stat.S_ISDIR(info.st_mode):
                fd = os.open(name, _DIR, dir_fd=pfd)
                try:
                    self._walk(fd, "", tree.skip, found, totals)
                finally:
                    os.close(fd)
        finally:
            os.close(pfd)
        return found

    def _walk(self, fd, rel, skip, found, totals):
        with os.scandir(fd) as entries:
            items = list(entries)
        for entry in items:
            child = _join(rel, entry.name)
            if skip(child):
                continue
            info = entry.stat(follow_symlinks=False)
            link = os.readlink(entry.name, dir_fd=fd) if stat.S_ISLNK(info.st_mode) else None
            sig = _signature(info, link)
            found[child] = sig
            totals[0] += 1
            totals[1] += info.st_size if sig[0] == "f" else 0
            if totals[0] > MAX_FILES or totals[1] > MAX_BYTES:
                raise StagingError("the staged tree is larger than the staging limit")
            if sig[0] == "d":
                sub = os.open(entry.name, _DIR, dir_fd=fd)
                try:
                    if venvs.is_venv_fd(sub):
                        # A venv never travels with a tree: it is relocated
                        # read-only when a request names it, and never returned.
                        del found[child]
                        totals[0] -= 1
                        continue
                    self._walk(sub, child, skip, found, totals)
                finally:
                    os.close(sub)

    def _link_inside(self, tree: Tree, rel: str, target: str, lookup) -> bool:
        """Whether a relative link resolves inside its tree, never to an excluded place.

        ``lookup(rel)`` gives the signature each component will have; a link
        component is followed (an absolute one refuses), so a chain of links
        cannot step out through a shallower link either.
        """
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
            here = "/".join(parts)
            if tree.skip(here):
                return False
            sig = lookup(here)
            if sig is not None and sig[0] == "l":
                hops += 1
                if hops > MAX_LINK_HOPS or not sig[1] or os.path.isabs(sig[1]):
                    return False
                parts.pop()
                todo = sig[1].split("/") + todo
        return True

    def _system_link(self, target: str) -> bool:
        if not os.path.isabs(target):
            return False
        norm = os.path.normpath(target)
        return any(_under(norm, s) for s in self.system)

    def _reconcile(self, tree: Tree, direction: str, *, protected=()):
        """Copy one side's changes since the last transfer to the other side."""
        src, dst = ("owner", "stage") if direction == "in" else ("stage", "owner")
        si, di = (0, 1) if direction == "in" else (1, 0)
        src_now = self._scan(tree, src)
        dst_now = self._scan(tree, dst)
        if direction == "in":
            if "" not in src_now:
                raise StagingError("the owner path to stage is missing")
            tree.skipped = set()
            for rel, sig in list(src_now.items()):
                # Special files never; a link only inside its tree or to a
                # worker-readable system place (a venv's interpreter link).
                if sig[0] == "x" or (sig[0] == "l" and not (
                        self._link_inside(tree, rel, sig[1], src_now.get)
                        or self._system_link(sig[1]))):
                    tree.skipped.add(rel)
                    del src_now[rel]
        protected_rels = set()
        for item in [*protected, *tree.protected]:
            if _under(item, tree.stage):
                protected_rels.add(item[len(tree.stage):].lstrip("/"))
        changes = []
        for rel in sorted(set(src_now) | set(tree.base), key=lambda r: (_depth(r), r)):
            before = tree.base.get(rel, (None, None))
            now, there = src_now.get(rel), dst_now.get(rel)
            if now == before[si]:
                continue
            if there != before[di]:
                if now is None and there is None:
                    tree.base.pop(rel, None)
                    continue
                if now is not None and there is not None and now[0] == there[0] == "d":
                    tree.base[rel] = (now, there) if si == 0 else (there, now)
                    continue
                raise StagingError("the staged tree and the owner's tree both changed one path")
            if direction == "out":
                if any(_under(rel, p) for p in protected_rels if p) or rel in protected_rels:
                    raise StagingError("a worker tool changed a protected input")
                if now is not None and now[0] == "x":
                    raise StagingError("a worker tool created a special file")
                if rel == "" and now is None:
                    raise StagingError("a worker tool removed a staged tree root")
            changes.append((rel, now))
        if direction == "out" and changes:
            # Every link that will exist, changed or not: a new shallow link can
            # redirect an unchanged one's "..". Components resolve as the
            # owner's tree will have them (owner-only entries included).
            def lookup(rel):
                return src_now[rel] if rel in src_now else dst_now.get(rel)

            for rel, sig in src_now.items():
                if sig[0] != "l" or self._link_inside(tree, rel, sig[1], lookup):
                    continue
                # Unchanged since it was staged from the owner's own system link.
                if tree.base.get(rel, (None, None))[1] == sig and self._system_link(sig[1]):
                    continue
                raise StagingError("a worker tool created a link that leaves its tree")
        removals = sorted((c for c in changes if c[1] is None),
                          key=lambda c: (-_depth(c[0]), c[0]))
        updates = [c for c in changes if c[1] is not None]
        for rel, _ in removals:
            left = self._remove(tree, dst, rel)
            if left is None:
                tree.base.pop(rel, None)
            else:
                # (owner, stage): the side that kept a non-empty directory.
                tree.base[rel] = (left, None) if di == 0 else (None, left)
        for rel, now in updates:
            src_sig, dst_sig = self._copy(tree, src, dst, rel, now)
            tree.base[rel] = (src_sig, dst_sig) if si == 0 else (dst_sig, src_sig)

    def _parent_fd(self, tree: Tree, which: str, rel: str):
        base = tree.side(which)
        fd = open_dir(os.path.dirname(base))
        parts = [os.path.basename(base)] + (rel.split("/") if rel else [])
        try:
            for part in parts[:-1]:
                try:
                    nxt = os.open(part, _DIR, dir_fd=fd)
                except OSError as error:
                    raise StagingError("a staged parent directory is missing or is a link") \
                        from error
                os.close(fd)
                fd = nxt
        except BaseException:
            os.close(fd)
            raise
        return fd, parts[-1]

    def _remove(self, tree: Tree, which: str, rel: str):
        """Remove one entry; a directory that still holds unknown entries stays."""
        fd, name = self._parent_fd(tree, which, rel)
        try:
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return None
            if stat.S_ISDIR(info.st_mode):
                try:
                    os.rmdir(name, dir_fd=fd)
                except OSError as error:
                    if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                        return ("d",)
                    raise
            else:
                os.unlink(name, dir_fd=fd)
            return None
        finally:
            os.close(fd)

    def _copy(self, tree: Tree, src: str, dst: str, rel: str, sig):
        to_stage = dst == "stage"
        sfd, sname = self._parent_fd(tree, src, rel)
        try:
            dfd, dname = self._parent_fd(tree, dst, rel)
        except BaseException:
            os.close(sfd)
            raise
        try:
            try:
                existing = os.stat(dname, dir_fd=dfd, follow_symlinks=False)
            except FileNotFoundError:
                existing = None
            kind = sig[0]
            if existing is not None and (stat.S_ISDIR(existing.st_mode) != (kind == "d")):
                if stat.S_ISDIR(existing.st_mode):
                    try:
                        os.rmdir(dname, dir_fd=dfd)
                    except OSError as error:
                        raise StagingError("a directory replaced on one side is not empty "
                                           "on the other") from error
                else:
                    os.unlink(dname, dir_fd=dfd)
                existing = None
            if kind == "d":
                if existing is None:
                    os.mkdir(dname, STAGE_DIR_MODE if to_stage else 0o777, dir_fd=dfd)
                    if to_stage:
                        os.chmod(dname, STAGE_DIR_MODE, dir_fd=dfd, follow_symlinks=False)
                src_sig = _signature(os.stat(sname, dir_fd=sfd, follow_symlinks=False))
                if src_sig[0] != "d":
                    raise StagingError("a staged directory changed while it was copied")
            elif kind == "l":
                target = os.readlink(sname, dir_fd=sfd)
                if target != sig[1]:
                    raise StagingError("a staged link changed while it was copied")
                temp = TEMP_PREFIX + secrets.token_hex(8)
                os.symlink(target, temp, dir_fd=dfd)
                os.replace(temp, dname, src_dir_fd=dfd, dst_dir_fd=dfd)
                src_sig = sig
            else:
                src_sig = self._copy_file(sfd, sname, dfd, dname, to_stage)
            after = os.stat(dname, dir_fd=dfd, follow_symlinks=False)
            link = os.readlink(dname, dir_fd=dfd) if stat.S_ISLNK(after.st_mode) else None
            return src_sig, _signature(after, link)
        finally:
            os.close(sfd)
            os.close(dfd)

    @staticmethod
    def _copy_file(sfd, sname, dfd, dname, to_stage):
        try:
            rfd = os.open(sname, _READ, dir_fd=sfd)
        except OSError as error:
            raise StagingError("a staged file could not be read without following a link") \
                from error
        try:
            info = os.fstat(rfd)
            if not stat.S_ISREG(info.st_mode):
                raise StagingError("a staged entry is not a regular file")
            os.set_blocking(rfd, True)
            executable = bool(info.st_mode & 0o100)
            if to_stage:
                mode = STAGE_EXEC_MODE if executable else STAGE_FILE_MODE
            else:
                mode = OWNER_EXEC_MODE if executable else OWNER_FILE_MODE
            temp = TEMP_PREFIX + secrets.token_hex(8)
            wfd = os.open(temp, _CREATE, mode, dir_fd=dfd)
            try:
                while chunk := os.read(rfd, 1024 * 1024):
                    view = memoryview(chunk)
                    while view:
                        view = view[os.write(wfd, view):]
                os.fchmod(wfd, mode)
                if os.utime in os.supports_fd:
                    # Build tools compare times: a copy keeps its source's.
                    os.utime(wfd, ns=(info.st_atime_ns, info.st_mtime_ns))
            except BaseException:
                os.close(wfd)
                os.unlink(temp, dir_fd=dfd)
                raise
            os.close(wfd)
            os.replace(temp, dname, src_dir_fd=dfd, dst_dir_fd=dfd)
            return _signature(info)
        finally:
            os.close(rfd)


def remove_tree(path) -> None:
    """Remove a stage, never following a link out of it; errors leave it in place."""
    path = Path(path)
    if path.is_symlink():
        path.unlink()
        return
    if not path.exists():
        return

    def retry(func, name, _exc):
        # A read-only directory left by a tool: make it writable, then retry.
        try:
            parent = os.path.dirname(name)
            if not os.path.islink(parent):
                os.chmod(parent, STAGE_DIR_MODE)
            func(name)
        except OSError:
            pass

    shutil.rmtree(path, onexc=retry)
