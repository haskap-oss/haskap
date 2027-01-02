# harness/paths.py
# Purpose: Resolves where Haskap keeps its settings, state, caches and data.
# Used by: adapters.copilot_cli_adapter.plugins, adapters.opengrep_adapter.runner,
#   harness.access.files, harness.access.mailer, harness.catalog, harness.cli and 126 other modules.
#
# Where Haskap keeps everything it owns: settings and credentials, state
# (runtime homes, logs), caches, and its data (projects, working copies, runs,
# tickets, the run archive, managed clones, toolchains). By default one folder
# inside the checkout Haskap is installed from:
#
#     <checkout>/haskap-data/          (haskap_home(); 0700)
#         config/    settings and credentials (owner, sessions, keys)   0700
#         state/     runtime homes, provider status, logs, publications 0700
#         cache/     what can be fetched again
#         projects/ copies/ runs/ runs-archive/ tickets/ worktrees/ clones/ toolchains/
#         .haskap-root.json   where this folder was last used (relocation)
#
# The checkout is the directory this package is installed from (harness_root(),
# holding setup.sh and pyproject.toml), never the working directory: a clone
# under any name, started from anywhere, finds its own folder.
#
# Which root, in order (./setup.sh computes the same in shell):
#   1. HASKAP_LAYOUT=xdg: the isolation layout under the XDG base directories
#      (~/.config/haskap, ~/.local/state/haskap, ~/.local/share/haskap,
#      ~/.cache/haskap). The test suite and the demo use it with XDG_*.
#   2. HASKAP_HOME: a root of the person's choosing (relative: to the checkout).
#   3. <checkout>/haskap-data; for an installation that is not a checkout (no
#      setup.sh beside the package), the XDG layout.
# Inside it, HASKAP_DATA_HOME names a separate data root, HASKAP_TOOLCHAINS the
# toolchains, HASKAP_ARCHIVE_ROOT the run archive, and the pipeline
# configuration's roots (copy_root and others) a custom place each (resolve()).
# Otherwise the XDG_* variables are not used.
#
# A folder is worked out once and given again while the environment it follows from stays the same
# (_folder); what keeps it is harness/platform/shared/native/src/paths.rs, loaded when first asked for.
#
# This module imports nothing from the harness at import time, except, under a
# test or in an ad hoc process, harness.runtime.legacy_names (which imports only
# the standard library),
# so the sandbox and the GitHub code can both depend on it rather than on each
# other.
#
# Under a test (test_mode()), the person's own places (real_roots()) are
# refused: every root above raises RealDataRefused when it is, or resolves
# into, one of them; the storage writers refuse a file outside a test's own
# root (guard_write); and a write hook refuses this process's writes there.
# Outside a test, an ad hoc process (ad_hoc(): python -c, a script from standard
# input, the interactive interpreter, or a script outside this checkout) is
# refused every root in those places too, unless HASKAP_REAL_DATA=1 says it uses
# them on purpose. Haskap's own programs (the harness command, python -m
# harness..., the checkout's scripts) are not ad hoc.

from __future__ import annotations

import contextlib
import contextvars
import functools
import os
import sys
from collections.abc import Iterable
from pathlib import Path

from harness.runtime import file_lock


# Returns: The XDG base directory named by the variable, else ~/<default>.
def _xdg(name: str, default: str) -> Path:
    return Path(os.environ.get(name) or Path.home() / default)


# The application's own directory name under each XDG base directory (the
# isolation layout).
APP = "haskap"
# The folder in the checkout that holds everything Haskap owns.
ROOT_DIR_NAME = "haskap-data"
HOME_ENV = "HASKAP_HOME"
LAYOUT_ENV = "HASKAP_LAYOUT"
DATA_HOME_ENV = "HASKAP_DATA_HOME"


# Returns: harness_root() when it holds setup.sh and pyproject.toml (a
#   checkout ./setup.sh installed from), else None. A copy inside an app bundle (a
#   folder named *.app above it, as the Mac app ships one) is never a checkout: data
#   written there would break the bundle's code signature.
def checkout_root() -> Path | None:
    root = harness_root()
    if any(p.suffix == ".app" for p in root.parents):
        return None
    if (root / "setup.sh").is_file() and (root / "pyproject.toml").is_file():
        return root
    return None


# Returns: "xdg" (HASKAP_LAYOUT=xdg, or no checkout), "custom" (HASKAP_HOME
#   set) or "checkout" (the default).
def layout() -> str:
    if (os.environ.get(LAYOUT_ENV) or "").strip().lower() == "xdg":
        return "xdg"
    if (os.environ.get(HOME_ENV) or "").strip():
        return "custom"
    return "checkout" if checkout_root() is not None else "xdg"


# Returns: <checkout>/haskap-data, or None when there is no checkout.
def default_home() -> Path | None:
    root = checkout_root()
    return root / ROOT_DIR_NAME if root is not None else None


# The environment variables the folders below follow from. (USERPROFILE, HOMEDRIVE and HOMEPATH name
# the home directory on Windows; the last three say whether a folder may be used at all: _root.)
_FOLLOWS = (LAYOUT_ENV, HOME_ENV, DATA_HOME_ENV, "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME",
            "XDG_CACHE_HOME", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "HASKAP_REAL_DATA",
            "HASKAP_TEST_MODE", "PYTEST_CURRENT_TEST")
# What Haskap's native library does here, once asked for: [(how links are followed, the folders kept)].
_NATIVE: list = []


# Returns: How links are followed (os.path.realpath's answer) and the folders kept
#   (harness/platform/shared/native/src/paths.rs Folders). Where the library is not (./setup.sh, which
#   builds it; the few files of Haskap an entry's remote machine is given), Python follows the links and
#   no folder is kept: each is worked out at every call.
def _native() -> tuple:
    if not _NATIVE:
        # (So asked again while the library loads, by the write hook under a test, this answers.)
        _NATIVE.append((os.path.realpath, None))
        with contextlib.suppress(ImportError):
            from harness.platform import native

            if not hasattr(native, "part"):
                # (Asked while that module is itself being imported: the next to ask gets the library.)
                return _NATIVE.pop()
            part = native.part("paths")
            _NATIVE[0] = (os.path.realpath if sys.platform == "win32" else part.realpath,
                          part.Folders(_FOLLOWS))
    return _NATIVE[0]


# Every page and every translated sentence asks for these folders, so each is worked out once and given
# again until an environment variable it follows from changes, or the program running (ad_hoc). Under a
# test, in an ad hoc process and in reference_only() it is always worked out, so every refusal stays live.
# One worked out while another thread changed any of these is given but not kept.
# Returns: The folder ``name``: the one kept, else what ``work_out`` answers.
# Errors: work_out's.
def _folder(name: str, work_out) -> Path:
    folders = _native()[1]
    kept = folders.get(name) if folders is not None else None
    if kept is not None:
        return kept
    began = folders.now() if folders is not None else None
    folder = work_out()
    if began is not None and not (_REFERENCE.get() or test_mode() or ad_hoc()):
        folders.keep(name, folder, began)
    return folder


# Returns: The folder that holds everything Haskap owns: HASKAP_HOME (absolute;
#   a relative value is taken against the checkout), <checkout>/haskap-data, or
#   under the isolation layout $XDG_DATA_HOME/haskap (where the root marker and
#   a move's journal are kept).
def haskap_home() -> Path:
    return _folder("home", _haskap_home)


def _haskap_home() -> Path:
    kind = layout()
    if kind == "custom":
        value = Path(os.environ[HOME_ENV].strip()).expanduser()
        if not value.is_absolute():
            value = (checkout_root() or harness_root()) / value
        return _root(Path(os.path.abspath(value)))
    if kind == "checkout":
        return _root(default_home())  # type: ignore[arg-type]
    return _root(_xdg("XDG_DATA_HOME", ".local/share") / APP)


# Returns: The settings and credentials folder: <root>/config, or
#   $XDG_CONFIG_HOME/haskap under the isolation layout. Does not create it.
def config_dir() -> Path:
    return _folder("config", _config_dir)


def _config_dir() -> Path:
    if layout() == "xdg":
        return _root(_xdg("XDG_CONFIG_HOME", ".config") / APP)
    return _root(haskap_home() / "config")


# Returns: The state folder: <root>/state, or $XDG_STATE_HOME/haskap under the
#   isolation layout. Does not create it.
def state_dir() -> Path:
    return _folder("state", _state_dir)


def _state_dir() -> Path:
    if layout() == "xdg":
        return _root(_xdg("XDG_STATE_HOME", ".local/state") / APP)
    return _root(haskap_home() / "state")


# Returns: Haskap's data root: $HASKAP_DATA_HOME when set (relative values are
#   taken against the checkout, never the working directory), else
#   haskap_home(). Everything that is not settings, state or a cache lives under
#   it, by kind (see DATA_KINDS and resolve()).
def data_dir() -> Path:
    return _folder("data", _data_dir)


def _data_dir() -> Path:
    override = (env("DATA_HOME") or "").strip()
    if override:
        value = Path(override).expanduser()
        if not value.is_absolute():         # never the working directory
            value = (checkout_root() or harness_root()) / value
        return _root(Path(os.path.abspath(value)))
    return haskap_home()


# What lives under the data root, by kind, and its folder there.
DATA_KINDS = {
    "projects": "projects",          # new projects (greenfield)
    "copies": "copies",              # working copies, one per target repository
    "runs": "runs",                  # run records: audit logs, spans, working state
    "archive": "runs-archive",       # the durable copy of finished runs
    "tickets": "tickets",            # tickets and conversation (spec) sessions
    "worktrees": "worktrees",        # worktrees of a run made without a working copy
    "clones": "clones",              # managed GitHub clones
    "toolchains": "toolchains",      # pinned runtimes (harness.runtime.toolchains)
}

# The value a configuration setting has when it is left at its default. These
# legacy names stay the settings' values so the settings digest a saved
# workflow definition binds still matches; each means the folder under the
# data root, not a folder of that name.
DEFAULT_VALUES = {
    "copies": ("haskap-copies",),
    "projects": ("haskap-projects",),
    "archive": ("haskap-runs",),
    "runs": ("runs",),
    "worktrees": ("worktrees",),
}

# Kinds whose other relative values resolve under the home directory (folders
# a person opens). The other kinds (run records, worktrees) resolve under the
# checkout. Neither ever resolves against the working directory.
_HOME_RELATIVE = frozenset({"copies", "projects", "archive"})


# Returns: The directory a relative custom copy, project or archive root
#   resolves under: $HASKAP_ROOTS_HOME when set (an isolated process such as
#   the test suite or the demo), else the home directory.
def findable_home() -> Path:
    override = (env("ROOTS_HOME") or "").strip()
    return Path(override).expanduser() if override else Path.home()


# Returns: Folder name of the person's in findable_home(), where they find it themselves.
# Errors: RealDataRefused when it is the person's own and this process is under a test or ad hoc
#   (_root), or runs on a test root: $HASKAP_HOME does not move this folder, $HASKAP_ROOTS_HOME does.
def findable(name: str) -> Path:
    path = findable_home() / name
    home = (env("HOME") or "").strip()
    if home and not (env("ROOTS_HOME") or "").strip() and scratch_root_of(Path(home).expanduser()):
        place = real_root_of(path)
        if place:
            raise RealDataRefused(f"refused: {path} is in the person's own Haskap data ({place}), and "
                                  f"HASKAP_HOME ({home}) is a test's. Set HASKAP_ROOTS_HOME to a folder "
                                  "of the test's too")
    return _root(path)


# Returns: Where kind lives when nothing names another place: <data
#   root>/<folder>, or for "archive" $HASKAP_ARCHIVE_ROOT when set.
# Errors: KeyError for a kind not in DATA_KINDS; RealDataRefused (see _root),
#   except for "toolchains", which a test reads where ./setup.sh installed them.
def default_location(kind: str) -> Path:
    if kind == "archive":
        # An isolated process (the test suite, the demo) names its own
        # archive, so it never reads or writes a person's.
        override = (env("ARCHIVE_ROOT") or "").strip()
        if override:
            return _root(Path(override).expanduser())
    if kind == "toolchains":
        with reference_only():
            return data_dir() / DATA_KINDS[kind]
    return data_dir() / DATA_KINDS[kind]


# Returns: True when a configured value means the default location: None, an
#   empty string, or one of DEFAULT_VALUES[kind]. "." is not a default.
def is_default(kind: str, configured: str | Path | None) -> bool:
    if configured is None or str(configured).strip() in ("", "."):
        return configured is None or str(configured).strip() == ""
    name = str(Path(str(configured)))
    return name in DEFAULT_VALUES.get(kind, ())


# Decides where a kind of data lives.
# Inputs: configured is the setting's value.
# Returns: For an unset or default value, default_location(kind); for an
#   absolute path (~ expanded), that path unchanged; for "archive" with
#   $HASKAP_ARCHIVE_ROOT set, that root; for any other relative value, the
#   value under findable_home() (copies, projects, archive) or harness_root()
#   (the other kinds). Never relative to the working directory.
# Errors: Raises KeyError for a kind not in DATA_KINDS; RealDataRefused (see
#   _root) for a place in real_roots() under a test, except for "toolchains".
def resolve(kind: str, configured: str | Path | None = None) -> Path:
    if kind not in DATA_KINDS:
        raise KeyError(kind)
    if kind == "toolchains":
        with reference_only():
            return _resolve(kind, configured)
    return _root(_resolve(kind, configured))


# resolve() without its test-mode check.
def _resolve(kind: str, configured: str | Path | None) -> Path:
    if is_default(kind, configured):
        return default_location(kind)
    value = Path(str(configured)).expanduser()
    if value.is_absolute():
        return value
    if kind == "archive":
        override = (env("ARCHIVE_ROOT") or "").strip()
        if override:
            return Path(override).expanduser()
    base = findable_home() if kind in _HOME_RELATIVE else harness_root()
    return base / value


# Builds a root-relative reference, stored beside the absolute path in records
# so the place is found again if the data root moves.
# Returns: {"root": kind, "rel": "<relative path>"} when path lies strictly
#   under kind's default location, else None.
def ref(path: str | Path, kind: str) -> dict | None:
    try:
        rel = Path(path).resolve().relative_to(default_location(kind).resolve())
    except (OSError, ValueError):
        return None
    if not rel.parts:
        return None
    return {"root": kind, "rel": rel.as_posix()}


# Returns: The absolute path a ref() reference names under the current root, or
#   None for anything that is not a valid reference (unknown kind, empty,
#   absolute or containing "..").
def from_ref(reference: object) -> Path | None:
    if not isinstance(reference, dict):
        return None
    kind, rel = reference.get("root"), str(reference.get("rel") or "")
    if kind not in DATA_KINDS or not rel or rel.startswith("/") or ".." in rel.split("/"):
        return None
    return default_location(str(kind)) / rel


# Returns: Where a recorded path is now, through harness.runtime.storage's
#   relocation mapping; else the path as recorded. Records are not rewritten.
def current_path(recorded: str | Path) -> Path:
    from harness.runtime import storage

    return storage.current_path(recorded)


# Finds the files records name (runs' tickets) where they are now, all looked at together.
# Inputs: A relative path is tried against the working directory, then the
#   checkout.
# Returns: For each the current path of the first candidate that exists and is not in
#   another Haskap installation's data (harness.runtime.own_data); "" for an
#   empty value, one in another installation or one that cannot be looked at; otherwise the
#   text as recorded.
def recorded_files(recorded: Iterable[str | Path | None]) -> list[str]:
    from harness.platform import native
    from harness.runtime import own_data, storage

    texts = [str(path or "") for path in recorded]
    found = dict.fromkeys(texts, "")
    each = [text for text in found if text]
    bases: list[Path] = []
    tries: list[tuple[str, Path]] = []
    for text in each:
        p = Path(text)
        if not p.is_absolute() and not bases:
            try:
                bases = [Path.cwd(), harness_root()]
            except OSError:         # (The working directory is gone.)
                continue
        tries += [(text, p)] if p.is_absolute() else [(text, base / p) for base in bases]
    now = storage.current_paths([path for _, path in tries])
    other = own_data.other_installations([*now, *each])
    as_recorded = dict(zip(each, other[len(now):], strict=True))
    open_ = [i for i in range(len(now)) if other[i] == ""]
    there = dict(zip(open_, native.part("own_data").there([now[i] for i in open_], True) if open_ else (),
                     strict=True))
    settled = set()
    for i, (text, _) in enumerate(tries):
        if text in settled or other[i]:
            continue
        # (None: it cannot be told of this one, so no other is taken in its place.)
        is_there = there.get(i)
        if is_there is not False:
            settled.add(text)
            found[text] = str(now[i]) if is_there else ""
    for text, _ in tries:
        if text not in settled and as_recorded[text] == "":
            found[text] = text
    return [found[text] for text in texts]


# recorded_files for one path.
def recorded_file(recorded: str | Path | None) -> str:
    return recorded_files([recorded])[0]


# Returns: The cache folder: <root>/cache, or $XDG_CACHE_HOME/haskap under the
#   isolation layout.
def cache_dir() -> Path:
    return _folder("cache", _cache_dir)


def _cache_dir() -> Path:
    if layout() == "xdg":
        return _root(_xdg("XDG_CACHE_HOME", ".cache") / APP)
    return _root(haskap_home() / "cache")


# Returns: The value of HASKAP_<name> (name given with or without the HASKAP_
#   prefix), else default.
def env(name: str, default: str | None = None) -> str | None:
    return os.environ.get("HASKAP_" + name.removeprefix("HASKAP_"), default)


# A demo or test stand-in keeps every request local.
LOCAL_ONLY_ENV = "HASKAP_LOCAL_ONLY"


# Returns: True when HASKAP_LOCAL_ONLY=1 (a demo or stand-in). Provider and
#   GitHub request code checks it and refuses any host other than loopback.
def local_only() -> bool:
    return env(LOCAL_ONLY_ENV) == "1"


# The test suite's run root (tests/support/testroot.py): a ``haskap-tests-*``
# directory holding the suite's ownership marker, which names that very path.
TEST_ROOT_ENV, TEST_ROOT_PREFIX, TEST_OWNER_FILE = (
    "HASKAP_TEST_ROOT", "haskap-tests-", ".haskap-test-owner")


# Returns: True only when this process is local-only and $HASKAP_TEST_ROOT is a
#   real (not symlinked) haskap-tests-* directory whose owner marker is a
#   regular file holding a uuid and that directory's resolved path. An
#   installed Haskap is never one: the marker is a file the test suite writes.
def test_process() -> bool:
    import json
    import stat

    value = os.environ.get(TEST_ROOT_ENV) or ""
    if not local_only() or not value:
        return False
    root = Path(value)
    try:
        if root.is_symlink() or not root.is_dir() or not root.name.startswith(TEST_ROOT_PREFIX):
            return False
        marker = root / TEST_OWNER_FILE
        if not stat.S_ISREG(os.lstat(marker).st_mode):
            return False
        owner = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(owner, dict) and bool(owner.get("uuid")) \
        and owner.get("root") == str(root.resolve())


# ------------------------------------------------------------ test mode
# A test that lost its isolation (pytest started on a test file outside the
# checkout, so no conftest.py loaded; a child started with an emptied
# environment) resolves the default roots, which are the person's own data.
# In test mode those places are refused before anything is written:
# * every root this module returns (_root): RealDataRefused for a place in
#   real_roots(), links followed;
# * the storage writers (guard_write): also a file outside every test root, a
#   directory holding a valid TEST_OWNER_FILE (tests/support/testroot.py and
#   mark_scratch_root write one);
# * every write of this Python process (the write hook): open for writing,
#   create, remove, rename, chmod, link, utime under real_roots().
# Inherited by a child through HASKAP_TEST_MODE, or, when its environment was
# emptied, through its ancestors. A program that is not Python and was handed
# a path is not checked: the test suite's mount namespace hides those places
# (tests/support/readguard.py).
TEST_MODE_ENV = "HASKAP_TEST_MODE"
_ANCESTRY: list = [0, False]            # [pid, whether an ancestor is under test]
_REAL: list = []                        # real_roots(), once worked out
_SCRATCH: set[str] = set()              # test roots found so far
_HOOKED: list = []
_REFERENCE: contextvars.ContextVar[bool] = contextvars.ContextVar("haskap_paths_reference", default=False)


# Raised under a test for a root or a write that would reach the person's own
# Haskap data, or (guard_write) a write outside every test root.
class RealDataRefused(RuntimeError):
    pass


# Returns: True when argv (a /proc cmdline split at NUL) runs pytest: one of its
#   first three words is pytest or py.test, or they hold "-m pytest".
def _runs_pytest(argv: list[bytes]) -> bool:
    head = [os.path.basename(a.decode(errors="replace")) for a in argv[:3]]
    return any(h in ("pytest", "py.test") for h in head) or "-m pytest" in " ".join(head)


# Returns: True when an ancestor of this process (its parent first, at most 64)
#   was started with HASKAP_TEST_MODE set or runs pytest: what a child started
#   with an emptied environment (env -i) still has. Worked out once per
#   process. An ancestor whose environment cannot be read is judged by its
#   command line alone; the walk ends at one whose command line or stat cannot
#   be read (where /proc ends: another PID namespace, not Linux).
def _ancestor_under_test() -> bool:
    if _ANCESTRY[0]:                    # worked out in this process (a fork forgets it)
        return _ANCESTRY[1]
    mark = TEST_MODE_ENV.encode() + b"="
    found, seen = False, 0
    if sys.platform == "darwin":
        from harness.platform.macos import macos_process

        pid = os.getppid()
        while pid > 1 and seen < 64 and not found:
            seen += 1
            argv, environ = macos_process.args_environment(pid)
            found = (any(e.startswith(mark) and len(e) > len(mark) for e in environ)
                     or _runs_pytest(argv))
            row = macos_process.stat(pid)
            if not row:
                break
            pid = int(row["ppid"])
        _ANCESTRY[:] = [os.getpid(), found]
        return found
    if sys.platform == "win32":
        # Another process's environment cannot be read on Windows: each ancestor is judged by
        # its command line. Windows does not re-parent a process whose parent ended, so a
        # "parent" created after its child is a later process that took the number: the walk
        # ends there.
        from harness.platform.windows import windows_process

        table = windows_process.parents()
        born = (windows_process.stat(os.getpid(), table) or {}).get("start")
        pid = os.getppid()
        while pid > 4 and seen < 64 and not found:
            seen += 1
            row = windows_process.stat(pid, table)
            if not row or (born and int(row["start"]) > int(born)):
                break
            found = _runs_pytest([a.encode() for a in windows_process.argv(pid)])
            born, pid = row["start"], int(row["ppid"])
        _ANCESTRY[:] = [os.getpid(), found]
        return found
    found, pid = False, os.getppid()
    while pid > 1 and seen < 64 and not found:
        seen += 1
        try:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                environ = fh.read().split(b"\0")
        except OSError:
            environ = []
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                argv = fh.read().split(b"\0")
            with open(f"/proc/{pid}/stat", "rb") as fh:
                raw = fh.read()
            parent = int(raw[raw.rindex(b")") + 2:].split()[1])
        except (OSError, ValueError, IndexError):
            break
        found = any(e.startswith(mark) and len(e) > len(mark) for e in environ) or _runs_pytest(argv)
        pid = parent
    _ANCESTRY[:] = [os.getpid(), found]
    return found


# A forked child is another process with other ancestors: it works the answer out again.
# Windows has no fork (every child starts afresh), so there is nothing to forget there.
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=lambda: _ANCESTRY.__setitem__(slice(None), [0, False]))


# Returns: True when this process runs under a test: HASKAP_TEST_MODE is set
#   to anything (scripts/run_tests.py and the suite's conftest files set it,
#   and children keep it), pytest is loaded or running a test here, or an
#   ancestor is under test (_ancestor_under_test). There is no way to turn it
#   off for a process that is under a test.
# Side effects: The first time it finds test mode, sets HASKAP_TEST_MODE=1 for
#   the children and installs the write hook.
def test_mode() -> bool:
    if not (os.environ.get(TEST_MODE_ENV) or "").strip():
        if not (os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules
                or "_pytest" in sys.modules or _ancestor_under_test()):
            return False
        os.environ[TEST_MODE_ENV] = "1"
    if not _HOOKED:
        real_roots()                    # its imports done before the hook sees them
        _HOOKED.append(True)
        sys.addaudithook(_write_hook)
    return True


# Returns: The account's home directory from the password database (not
#   $HOME, which a test points elsewhere); "" when there is none.
def _account_home() -> str:
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError):
        return ""


# Returns: The checkout this file is in, by the walk of harness_root() (kept
#   here: a test that replaces harness_root does not move it), when it holds
#   setup.sh and pyproject.toml; else None.
def _own_checkout() -> Path | None:
    here = Path(__file__).resolve()
    root = next((c.parent for c in here.parents if c.name == "harness"), here.parent.parent)
    return root if (root / "setup.sh").is_file() and (root / "pyproject.toml").is_file() else None


# Returns: The person's own Haskap places, links resolved: this checkout's
#   haskap-data, and in the account's home directory the haskap folders (and
#   their earlier name's) under each XDG default, the earlier ~/haskap-projects,
#   ~/haskap-copies and ~/haskap-runs, and the folders a person opens (findable).
#   Worked out once per process.
def real_roots() -> tuple[str, ...]:
    if not _REAL:
        from harness.runtime.legacy_names import LEGACY

        home, places = _account_home(), []
        for name in (APP, LEGACY) if home else ():
            places += [os.path.join(home, d, name) for d in (".config", ".local/share", ".local/state", ".cache")]
            places += [os.path.join(home, f"{name}-{k}") for k in ("projects", "copies", "runs", "custom-entries",
                                                                   "gateway")]
        own = _own_checkout()
        if own is not None:
            places.append(str(own / ROOT_DIR_NAME))
        _REAL.append(tuple(dict.fromkeys(os.path.realpath(p) for p in places)))
    return _REAL[0]


# Returns: path made absolute with links resolved (as far as it exists). On Windows a path
#   given without the \\?\ prefix comes back without it: realpath leaves it on when its last
#   check of the path meets another error than its first (a file another thread holds locked
#   at that moment), and a test root's marker names its root without it.
def _real(path: str | bytes | os.PathLike) -> str:
    given = os.path.abspath(os.fsdecode(path))
    real = _native()[0](given)
    if sys.platform == "win32" and not given.startswith("\\\\?\\"):
        if real.startswith("\\\\?\\UNC\\"):
            real = "\\\\" + real[8:]
        elif real.startswith("\\\\?\\"):
            real = real[4:]
    return real


# Returns: True when path is root or lies under it.
def _within(path: str, root: str) -> bool:
    # normcase: on Windows "/" and "\" are one separator and case does not matter; elsewhere
    # it changes nothing.
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip("/" + os.sep) + os.sep)


# Returns: The place of real_roots() path is in (links followed), else None.
def real_root_of(path: str | bytes | os.PathLike) -> str | None:
    real = os.path.normcase(_real(path))
    return next((root for root, whole, under in _judged(real_roots())
                 if real == whole or real.startswith(under)), None)


# Returns: (a root, the path that is it, how a path under it begins) for each of ``roots``, as _within
#   judges them: worked out once, for real_root_of, which every write under a test asks.
@functools.lru_cache(maxsize=2)
def _judged(roots: tuple[str, ...]) -> tuple[tuple[str, str, str], ...]:
    whole = [(root, os.path.normcase(root)) for root in roots]
    return tuple((root, path, path.rstrip("/" + os.sep) + os.sep) for root, path in whole)


# Lets the block name the person's own places under a test without the
# refusal: for code that lists them in order to hide them (the test suite's
# read guard) and the pinned toolchains a test reads. Writes there are still
# refused (guard_write, the write hook).
@contextlib.contextmanager
def reference_only():
    token = _REFERENCE.set(True)
    try:
        yield
    finally:
        _REFERENCE.reset(token)


# Returns: The refusal of path under a test, naming the place and what to do.
def _refused(path, place: str) -> str:
    return (f"refused under a test: {path} is in the person's own Haskap data ({place}). "
            "Run tests through scripts/run_tests.py (or pytest from the checkout), or give a "
            "probe scratch HASKAP_HOME, HASKAP_ROOTS_HOME and XDG_* folders with HASKAP_LAYOUT=xdg")


# Set to 1 so that an ad hoc process (ad_hoc()) may use the person's own places.
REAL_DATA_ENV = "HASKAP_REAL_DATA"
_MAIN_JUDGED: dict[str, bool] = {}      # ad_hoc() by the main program's file ("" for none)


# Returns: True when this process runs no program of Haskap's: its main module has no file
#   (python -c, a script read from standard input, the interactive interpreter) or is a script
#   outside this checkout other than the harness command; False when HASKAP_REAL_DATA=1, and
#   while python -m still looks for its module (sys.argv[0] "-m"). A script outside the
#   package of an installation that is not a checkout is not judged ad hoc.
def ad_hoc() -> bool:
    if (os.environ.get(REAL_DATA_ENV) or "").strip() == "1":
        return False
    argv = getattr(sys, "argv", None) or [""]
    if argv[0] == "-m":
        return False
    main = getattr(sys.modules.get("__main__"), "__file__", None) or ""
    if main not in _MAIN_JUDGED:
        own = _own_checkout()           # "<stdin>" is no file
        _MAIN_JUDGED[main] = not os.path.isfile(main) or (
            os.path.basename(main) != "harness" and own is not None
            and not _within(_real(main), str(own)))
    return _MAIN_JUDGED[main]


# Returns: The refusal of path to an ad hoc process, naming the place and what to do.
def _ad_hoc_refused(path, place: str) -> str:
    return (f"refused: {path} is in the person's own Haskap data ({place}), and this process is "
            "not a Haskap program (python -c, standard input, the interactive interpreter or a "
            "script outside the checkout). Give a probe scratch HASKAP_HOME, HASKAP_ROOTS_HOME and XDG_* folders "
            f"with HASKAP_LAYOUT=xdg, or set {REAL_DATA_ENV}=1 to use this data on purpose")


# Returns: path, a root a caller is about to use.
# Errors: RealDataRefused (outside reference_only) when path is, or resolves
#   into, a place of real_roots(), under a test or in an ad hoc process.
def _root(path: Path) -> Path:
    if not _REFERENCE.get():
        if test_mode():
            place = real_root_of(path)
            if place:
                raise RealDataRefused(_refused(path, place))
        elif ad_hoc():
            place = real_root_of(path)
            if place:
                raise RealDataRefused(_ad_hoc_refused(path, place))
    return path


# Returns: True when directory d (resolved) holds a valid test root marker: a
#   regular file TEST_OWNER_FILE whose JSON object names a uuid and d itself.
#   A directory that holds a place of real_roots() is never one.
def _marked(d: str) -> bool:
    import json
    import stat

    if any(_within(r, d) for r in real_roots()):
        return False
    marker = os.path.join(d, TEST_OWNER_FILE)
    try:
        if not stat.S_ISREG(os.lstat(marker).st_mode):
            return False
        with open(marker, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("uuid")) and data.get("root") == d


# Returns: The test root path is in (links followed): the nearest directory,
#   path itself or above it, with a valid marker (_marked); None when there is
#   none.
# Side effects: Remembers each root found (_SCRATCH) for the rest of the process,
#   so a root whose marker is removed later still counts.
def scratch_root_of(path: str | bytes | os.PathLike) -> str | None:
    probe = _real(path)
    while True:
        if probe in _SCRATCH or _marked(probe):
            _SCRATCH.add(probe)
            return probe
        parent = os.path.dirname(probe)
        if parent == probe:
            return None
        probe = parent


# Returns: Why a write to path is refused under a test: path is in a place of
#   real_roots(), or outside every test root; "" when it is allowed or this
#   process is not under a test. Inside the agents' sandbox (HASKAP_SANDBOX=1,
#   harness.runtime.sandbox) the test root's marker is out of sight, as is the
#   person's home directory: there only real_roots() are refused.
def write_refusal(path: str | bytes | os.PathLike) -> str:
    if not test_mode():
        return ""
    place = real_root_of(path)
    if place:
        return _refused(os.fsdecode(path), place)
    if os.environ.get("HASKAP_SANDBOX") != "1" and scratch_root_of(path) is None:
        return (f"refused under a test: {os.fsdecode(path)} is outside every test root (no "
                f"{TEST_OWNER_FILE} in it or above it); a test writes only in its own root")
    return ""


# Called by the storage writers before they write path (a file or folder).
# Errors: RealDataRefused with write_refusal's reason.
def guard_write(path: str | bytes | os.PathLike) -> None:
    why = write_refusal(path)
    if why:
        raise RealDataRefused(why)


# Makes root a test root: creates it and writes its marker (unless a valid one
# is there), so guard_write accepts what is under it. For a process's scratch
# folder (harness.runtime.isolation.isolate_process, a demo, a probe).
# Returns: root, resolved.
# Errors: RealDataRefused when root is in, or holds, a place of real_roots().
def mark_scratch_root(root: str | os.PathLike) -> Path:
    import json
    import uuid

    real = _real(root)
    place = next((r for r in real_roots() if _within(real, r) or _within(r, real)), None)
    if place:
        raise RealDataRefused(f"{root} cannot be a scratch root: it is or holds {place}, "
                              "the person's own Haskap data")
    os.makedirs(real, exist_ok=True)
    if not _marked(real):
        tmp = os.path.join(real, f"{TEST_OWNER_FILE}.{os.getpid()}.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"uuid": uuid.uuid4().hex, "root": real, "kind": "scratch"}, fh)
        file_lock.replace(tmp, os.path.join(real, TEST_OWNER_FILE))
    return Path(real)


# The audit events that write: the positions of each path argument and of the
# directory descriptor a relative one is taken against (None: the working
# directory).
_WRITE_EVENTS = {"os.mkdir": ((0, 2),), "os.rmdir": ((0, 1),), "os.remove": ((0, 1),),
                 "os.rename": ((0, 2), (1, 3)), "os.chmod": ((0, 2),), "os.chown": ((0, 3),),
                 "os.truncate": ((0, None),), "os.symlink": ((1, 2),), "os.link": ((1, 3),),
                 "os.utime": ((0, 3),), "shutil.rmtree": ((0, None),),
                 "shutil.copyfile": ((1, None),), "shutil.copytree": ((1, None),)}
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# The events that change the entry itself, never what a link there points to:
# only the directory it is in is resolved.
_ENTRY_EVENTS = frozenset({"os.mkdir", "os.rmdir", "os.remove", "os.rename", "os.symlink",
                           "os.link"})


# The write hook (sys.addaudithook), installed by test_mode(): refuses an open
# for writing and every event of _WRITE_EVENTS whose path is in real_roots()
# (for _ENTRY_EVENTS, whose directory is: removing a link in a test's root that
# points into them changes nothing there). A relative path is taken against its
# directory descriptor when the event names one (os.open's is not in its event:
# there, the working directory).
# Errors: RealDataRefused.
def _write_hook(event: str, args: tuple) -> None:
    if event == "open":
        if len(args) < 3:
            return
        path, mode, flags = args[:3]
        if not ((isinstance(mode, str) and any(c in mode for c in "wax+"))
                or (isinstance(flags, int) and flags & _WRITE_FLAGS)):
            return
        targets: list = [(path, None)]
    elif event in _WRITE_EVENTS:
        targets = [(args[i], args[d] if d is not None and d < len(args) else None)
                   for i, d in _WRITE_EVENTS[event] if i < len(args)]
    else:
        return
    for target, dir_fd in targets:
        if not isinstance(target, (str, bytes, os.PathLike)):
            continue
        name = os.fsdecode(target)
        if isinstance(dir_fd, int) and not os.path.isabs(name):
            try:
                name = os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}"), name)
            except OSError:
                continue
        if event in _ENTRY_EVENTS:
            name = os.path.abspath(name)
            name = os.path.join(_real(os.path.dirname(name)), os.path.basename(name))
            place = next((r for r in real_roots() if _within(name, r)), None)
        else:
            place = real_root_of(name)
        if place:
            raise RealDataRefused(_refused(name, place) + f" ({event})")


# Returns: True when the URL's host is 127.0.0.1, localhost or ::1.
def is_loopback(url: str) -> bool:
    from urllib.parse import urlsplit

    return (urlsplit(url).hostname or "") in ("127.0.0.1", "localhost", "::1")


# Returns: The GitHub token file (kept 0600 by its writer) in the settings
#   folder, which sandboxes hide.
def token_path() -> Path:
    return config_dir() / "github-token"


# Returns: The file of provider API keys saved from the Providers page, in the
#   settings folder, which sandboxes hide.
def provider_keys_path() -> Path:
    return config_dir() / "provider-keys.json"


# Returns: The folder of subscription sign-ins (one 0600 file per provider,
#   kept apart from the API keys) under the settings folder;
#   $HASKAP_SUBSCRIPTIONS names a stand-in's own.
def subscriptions_path() -> Path:
    override = env("SUBSCRIPTIONS")
    return Path(override) if override else token_path().parent / "subscriptions"


# Returns: The pinned Codex runtime's home (its thread histories, which resume a
#   role after a pause or restart). The access token is not stored here: it
#   reaches the runtime through its environment.
def codex_home() -> Path:
    return state_dir() / "codex"


# Returns: The file of what the last access check of each key found (no
#   secret).
def provider_status_path() -> Path:
    return state_dir() / "provider-status.json"


# Returns: The file of provider refusals that outlast a run (a used-up balance,
#   a rate limit, a model the account lacks), per key fingerprint; no key or
#   secret (written by harness.providers.api_limits).
def api_limits_path() -> Path:
    return state_dir() / "api-limits.json"


# Returns: The data directory of Haskap's own Kimi Code CLI (its
#   KIMI_CODE_HOME: the Kimi sign-in's OAuth credential, the local server's
#   bearer token, sessions and logs), not the person's ~/.kimi-code. It is in
#   the state folder and among the sandbox's secret paths.
#   $HASKAP_KIMI_CODE_HOME names a stand-in's own.
def kimi_code_home() -> Path:
    override = env("KIMI_CODE_HOME")
    return Path(override) if override else (
        state_dir() / "kimi-code")


# Returns: Haskap's directory for Claude Code: its stored sign-in, its
#   CLAUDE_CONFIG_DIR with its sessions, that of a sign-in in a terminal
#   (harness.subscription.signin_home), the empty directory sessions run in,
#   and the images a turn sends. In the state folder and among the sandbox's secret paths.
#   $HASKAP_CLAUDE_CODE_HOME names a stand-in's own.
def claude_code_home() -> Path:
    override = env("CLAUDE_CODE_HOME")
    return Path(override) if override else (
        state_dir() / "claude-code")


# Returns: Haskap's directory for the GLM Coding Plan route: its own Claude
#   Code CLAUDE_CONFIG_DIR, session records, the empty directory sessions run
#   in, and the images a turn sends. Separate from claude_code_home(), so the
#   Anthropic sign-in and the Z.ai key never share a configuration, and never
#   the person's ~/.claude. In the state folder and among the sandbox's secret
#   paths. $HASKAP_GLM_CODING_HOME names a stand-in's own.
def glm_coding_home() -> Path:
    override = env("GLM_CODING_HOME")
    return Path(override) if override else (
        state_dir() / "glm-coding")


# Returns: Haskap's directory for the GitHub Copilot CLI: ``config`` is its COPILOT_HOME (its
#   settings, its sessions and the sign-in it keeps itself, which Haskap does not read), beside
#   the empty directory its sessions run in, the per-session agent files and the account record
#   (no secret).
def copilot_home() -> Path:
    override = env("COPILOT_HOME")
    return Path(override) if override else (state_dir() / "copilot")


# Returns: Haskap's directory for the Antigravity CLI: ``home`` is its HOME (its settings in
#   ``.gemini/antigravity-cli``, its conversations and the sign-in it keeps itself in a file there,
#   which Haskap does not read), beside the empty directory its turns run in, which holds the
#   session's agent file, and the account record (no secret).
def antigravity_home() -> Path:
    override = env("ANTIGRAVITY_HOME")
    return Path(override) if override else (state_dir() / "antigravity")


# Returns: The GLM Coding Plan connection record (when connected, models a call
#   completed on, the last limit, the local usage count). No credential: the
#   key is in the provider key store.
def glm_coding_account_path() -> Path:
    return state_dir() / "glm-coding-account.json"


# Returns: The record of Kimi Code's membership-key connection (its last usage
#   limit for the key in use), beside and never inside the Kimi sign-in's
#   directory. No key or secret.
def kimi_code_key_account_path() -> Path:
    return kimi_code_home().parent / "kimi-code-key-account.json"


# Returns: Haskap's record of the Kimi Code CLI server it started (process,
#   port, version). No secret.
def kimi_code_runtime_path() -> Path:
    return kimi_code_home().parent / "kimi-code-runtime.json"


# Returns: The file of the last Kimi Code usage read. No secret.
def kimi_code_usage_path() -> Path:
    return state_dir() / "kimi-code-usage.json"


# Returns: The folder of managed clones, one per GitHub repository.
def clones_root() -> Path:
    return data_dir() / DATA_KINDS["clones"]


# Returns: The repository this harness is installed from: the parent of the
#   nearest ancestor directory named "harness" (falls back to two levels up).
def harness_root() -> Path:
    return _harness_root(__file__)


# Returns: harness_root() for this file, worked out once (it resolves links, and is asked
#   for on every settings read).
@functools.lru_cache(maxsize=4)
def _harness_root(file: str) -> Path:
    here = Path(file).resolve()
    for candidate in here.parents:
        if candidate.name == "harness":
            return candidate.parent
    return here.parent.parent


# A process under a test has the write hook from its first import of harness.paths.
test_mode()
