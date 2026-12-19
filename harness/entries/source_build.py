# harness/entries/source_build.py
# Purpose: Builds a program of a release installation from its pinned source (manifest
#   install.builds: AFL++, published only as source; LÖVE and selene on Linux ARM, whose
#   projects publish no build there), at install time, inside a bubblewrap sandbox of its own:
#   * no network (its source and everything it builds from were downloaded and checked
#     against their sha256 first);
#   * pinned compilers and build tools only: the installation's own folders the build names
#     (a pack's pinned LLVM, Rust, Make, OCaml), then the pinned tools of
#     config/toolchains.yaml (Zig as cc, c++, ar and ranlib; CMake; Ninja), installed first
#     when missing; the computer's own C and C++ compilers are hidden (each bound over with an
#     empty file), so nothing of the computer's own toolchain is built into it;
#   * its installation folder (still being made) is its only writable place besides its own
#     scratch, seen at the path it will have once installed, so what a build records of its
#     own place (an install prefix, a run path) is right;
#   * the computer's system places read-only, as every jail sees them (harness.runtime
#     .host_view), an empty home.
#   Each step's output is kept in the scratch; a failed step, or a build that did not make
#   what it names, refuses the installation with the end of its output.
# Used by: harness.entries.install (_release, lock_sha256), tests/entries/test_source_build.py.

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from harness.runtime import file_lock, jail, toolchains
from harness.runtime.toolchain_install import InstallError

# The programs a build's "zig" toolchain gives, each the pinned Zig's own subcommand.
ZIG_PROGRAMS = {"cc": "cc", "c++": "c++", "ar": "ar", "ranlib": "ranlib"}
# The computer's own compiler drivers, hidden from a build (bound over with an empty file).
HIDDEN = ("cc", "c++", "gcc", "g++", "cpp", "clang", "clang++", "c89", "c99", "ocamlfind",
          "ocamlopt", "ocamlc", "rustc", "cargo")
# How long one step may take.
STEP_TIMEOUT_S = 5400


# Returns: What pins the tools ``entry``'s builds run with, every platform's: each pinned
#   tool's version and sha256 as config/toolchains.yaml declares it.
def tools_pin(entry) -> dict[str, dict[str, str]]:
    names = sorted({t for bs in entry.manifest.install.builds.values() for b in bs
                    for t in b.toolchains})
    return {n: {"version": str(toolchains.declared_one(n).get("version", "")),
                "sha256": str(toolchains.declared_one(n).get("sha256", ""))} for n in names}


# Returns: ``value`` with "{install}" and "{source}" filled in.
def _fill(value: str, dest: Path, source: Path) -> str:
    return value.replace("{install}", str(dest)).replace("{source}", str(source))


# Returns: (the folders for its PATH from its pinned tools, the variables naming them, the
#   folders to bind read-only), for build ``b`` with ``shared`` the scratch every build of the
#   installation shares (Zig's programs are made there once, at one path, so a compiler a build
#   records, such as OCaml's, is still there for the next build); each tool installed first
#   when missing.
def _tools(b, shared: Path) -> tuple[list[str], dict[str, str], list[Path]]:
    from harness.runtime.toolchain_install import install_pinned_tool

    folders: list[str] = []
    env: dict[str, str] = {}
    ro: list[Path] = []
    decl = toolchains.declared()
    for name in b.toolchains:
        program = install_pinned_tool(name)
        ro.append(toolchains.pinned_tool_home(name, decl.get(name) or {}))
        if name == "zig":
            bin_dir = shared / "zig-bin"
            bin_dir.mkdir(parents=True, exist_ok=True)
            for prog, sub in ZIG_PROGRAMS.items():
                f = bin_dir / prog
                f.write_text(f"#!/bin/sh\nexec {shlex.quote(str(program))} {sub} \"$@\"\n",
                             encoding="utf-8")
                f.chmod(0o755)
            folders.append(str(bin_dir))
            ro.append(bin_dir)
            (shared / "zig-cache").mkdir(exist_ok=True)
            env.update(CC=str(bin_dir / "cc"), CXX=str(bin_dir / "c++"),
                       AR=str(bin_dir / "ar"), RANLIB=str(bin_dir / "ranlib"),
                       ZIG_GLOBAL_CACHE_DIR=str(shared / "zig-cache"),
                       ZIG_LOCAL_CACHE_DIR=str(shared / "zig-cache"))
        else:
            folders.append(str(program.parent))
            if name == "ninja":
                env.update(CMAKE_GENERATOR="Ninja", CMAKE_MAKE_PROGRAM=str(program))
    return folders, env, ro


# Returns: The bwrap arguments hiding the computer's own compilers: each found in /usr/bin,
#   its real file bound over with an empty one.
def _hide_compilers(empty: Path) -> list[tuple[str, ...]]:
    seen: set[str] = set()
    out: list[tuple[str, ...]] = []
    for name in HIDDEN:
        for where in (f"/usr/bin/{name}", f"/bin/{name}"):
            real = os.path.realpath(where)
            if real.startswith("/usr/") and os.path.isfile(real) and real not in seen:
                seen.add(real)
                out.append(("--ro-bind", str(empty), real))
    return out


# Builds ``b`` of ``entry`` in installation folder ``work`` (to be installed at ``dest``),
# with ``scratch`` for its home, temporary files and logs; ``extra_ro`` are more folders it
# reads (a test's installation it links its pinned compilers from).
#   On Windows in Windows' sandbox (harness.runtime.windows_jail), its installation seen where
#   it is being made.
# Errors: InstallError on macOS (no sandbox to build in), when bubblewrap is missing, its
#   source folder is missing, a step fails or times out, or it did not make what it names.
def build(entry, b, work: Path, dest: Path, scratch: Path,
          extra_ro: tuple[Path, ...] = ()) -> None:
    if sys.platform == "darwin":
        # Its sandbox is bubblewrap's alone; on macOS it is refused, never run outside one
        # (harness.entries.install.mac_refusal says so before anything is downloaded).
        raise InstallError(f"refused: building {b.name} from source runs only in bubblewrap's "
                           "sandbox on Linux; on macOS it is not built unconfined")
    source_rel = work / b.source
    if not source_rel.is_dir():
        raise InstallError(f"refused: {entry.manifest.name}'s build of {b.name} has no source "
                           f"at {b.source}")
    shared = scratch
    scratch = scratch / ("build-" + re.sub(r"[^a-z0-9]+", "-", b.name.lower()).strip("-"))
    home, tmp = scratch / "home", scratch / "tmp"
    for d in (home, tmp):
        d.mkdir(parents=True, exist_ok=True)
    empty = scratch / "empty"
    empty.write_text("", encoding="utf-8")
    empty.chmod(0o444)
    # On Windows a jail shows no folder at a place other than its own (an AppContainer is
    # given folders where they are): the build sees its installation where it is being made,
    # and "{install}" is that folder; elsewhere the path it will have once installed.
    windows = sys.platform == "win32"
    where = work if windows else dest
    source = where / b.source
    folders, tool_env, ro = _tools(b, shared)
    from adapters._shared.jail_path import system_folders

    path = [str(where / p) for p in b.path] + folders + system_folders()
    env = {**tool_env, **{k: _fill(v, where, source) for k, v in b.env.items()},
           "PATH": os.pathsep.join(path), "HOME": str(home), "TMPDIR": str(tmp),
           "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "SOURCE_DATE_EPOCH": "0",
           "DO_NOT_TRACK": "1"}
    mounts: list[tuple[str, ...]] = [("--unshare-net",), ("--bind", str(work), str(where)),
                                     ("--bind", str(scratch), str(scratch))]
    busybox = toolchains.busybox() if windows else None
    if windows and any(step[0] == "sh" for step in b.steps):
        if busybox is None:
            raise InstallError(f"refused: building {b.name} runs a shell script, which needs "
                               "BusyBox's sh on Windows, not installed yet (.\\setup.ps1 install "
                               "busybox)")
        ro = [*ro, busybox.parent]
    mounts += [("--ro-bind", str(p), str(p)) for p in (*ro, *extra_ro)]
    if "zig" in b.toolchains:
        # Zig's cache, shared by the installation's builds (its libc built once).
        mounts.append(("--bind", str(shared / "zig-cache"), str(shared / "zig-cache")))
    mounts += _hide_compilers(empty)
    # (A Windows jail's program is given its launcher's start environment, which is this one's
    # PATH alone, with these over it: Windows has no form for clearing it.)
    mounts += [] if windows else [("--clearenv",)]
    mounts += [jail.setenv(k, v) for k, v in sorted(env.items())]
    layout = jail.JailSpec(chdir=source, mounts=tuple(mounts))
    missing = InstallError("refused: bubblewrap (bwrap) is not installed, and a build from "
                           "source runs only in its sandbox")
    log = scratch / "build.log"
    # The jail's launcher's own environment: on Windows also where Windows is, which every
    # program there needs (Winsock, cmd), and its system folder.
    start = {"PATH": "/usr/bin:/bin"}
    if windows:
        from harness.runtime.run_env import WINDOWS_SYSTEM_ENV

        start = {**{k: os.environ[k] for k in WINDOWS_SYSTEM_ENV if k in os.environ},
                 "PATH": os.pathsep.join(system_folders())}
    for n, step in enumerate(b.steps):
        argv = [_fill(a, where, source) for a in step]
        if windows and argv[0] == "sh":
            # Windows has no shell of its own for a shell script: the pinned BusyBox's.
            argv[:1] = [str(busybox), "sh"]
        elif windows and not os.path.isabs(argv[0]):
            # A Windows program is started by its path: its name found on the build's PATH.
            import shutil

            argv[0] = shutil.which(argv[0], path=os.pathsep.join(path)) or argv[0]
        cmd = jail.argv(layout, argv, missing=missing)
        try:
            with log.open("a", encoding="utf-8") as out:
                out.write(f"$ {shlex.join(argv)}\n")
                out.flush()
                proc = subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, timeout=STEP_TIMEOUT_S,
                                      check=False, env=start)
        except subprocess.TimeoutExpired as exc:
            raise InstallError(f"refused: building {b.name} took too long (step {n + 1}: "
                               f"{argv[0]})") from exc
        if proc.returncode != 0:
            raise InstallError(f"refused: building {b.name} failed (step {n + 1}: "
                               f"{shlex.join(argv)[:200]}): {_tail(log)}")
    missing_made = [m for m in b.makes if not os.path.lexists(work / m)]
    if missing_made:
        raise InstallError(f"refused: building {b.name} did not make {', '.join(missing_made)}: "
                           f"{_tail(log)}")
    _no_link_out(work, b.name)
    file_lock.rmtree(scratch, ignore_errors=True)


# Refuses what build ``name`` left in installation folder ``work`` when any link in it leads
# (links followed) out of ``work``: the installer writes into ``work`` after a build (its
# marker, a program's mode, its Python and Node packages) and never through such a link. A
# link leading inside (a library's soname link) is kept.
# Errors: InstallError naming the first such link.
def _no_link_out(work: Path, name: str) -> None:
    root = os.path.realpath(work)
    if Path(work).is_symlink():
        raise InstallError(f"refused: building {name} left its folder a link")
    for folder, dirs, files in os.walk(work):
        for n in (*dirs, *files):
            p = os.path.join(folder, n)
            if not os.path.islink(p):
                continue
            real = os.path.realpath(p)
            if real != root and not real.startswith(root + os.sep):
                raise InstallError(f"refused: building {name} left "
                                   f"{os.path.relpath(p, work)}, a link that leads out of its "
                                   "folder")


# Returns: The last lines of build log ``log``, for a refusal.
def _tail(log: Path, lines: int = 12) -> str:
    try:
        text = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return "no output"
    return " | ".join(text[-lines:])[-1500:] or "no output"
