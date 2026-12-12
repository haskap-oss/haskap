# adapters/_shared/injail/helper_bin.py
# Purpose: Chooses how Haskap's per-tool-call helpers in an entry's jail are started: by
#   haskap-helper, their native form (native/helpers: about 1 ms a start), or by the system
#   Python running the scripts beside this file (tens of ms on a busy laptop). The scripts are
#   the reference; the binary is chosen only when it is here, is a static program for this
#   machine (so it runs whatever C library a jail's root has), and was built from exactly these
#   scripts (`haskap-helper --references` against their SHA-256); otherwise the Python command,
#   unchanged. Commands keep the script's path as their first argument (`<binary> <script>
#   ARGS`, in place of `/usr/bin/python3 -I <script> ARGS`), so every hook line still names its
#   script, and the binary itself falls back to the script when it finds it changed.
#   Where the binary is looked for, first found wins:
#   * <checkout>/native/bin/haskap-helper: where a desktop build stages it (the staged checkout,
#     desktop/electron/staged/Haskap, is the packaged app's root), and where the Docker
#     backend image's build stage puts its own (desktop/windows/backend/Dockerfile);
#   * <checkout>/native/helpers/target/<arch>-unknown-linux-musl/release/haskap-helper,
#     .../<arch>-unknown-linux-gnu/release/..., .../target/release/... (a developer's
#     `cargo build --release` in native/helpers; on a Mac <arch>-apple-darwin and release).
#   HASKAP_HELPERS=python chooses the scripts whatever is here; HASKAP_HELPERS=native requires
#   the binary (an error without a usable one: the tests' switch, tests/conftest.py).
#   On Windows the helpers are not started this way at all: always the scripts.
#   The broker binds the chosen binary read-only into every jail that has this folder
#   (harness.entries.broker), at the same path, so commands built here run inside.
# Used by: the runners and modules that start these helpers (adapters/*/runner.py,
#   adapters/_shared/host_agents.py, harness.entries.packs, harness.entries.broker,
#   harness.entries.signals), and in a jail injail/nested_claude.py and Bernstein's shim.
#   Standard library only.

from __future__ import annotations

import functools
import hashlib
import os
import platform
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
NAME = "haskap-helper"
PYTHON = "/usr/bin/python3"
ENV = "HASKAP_HELPERS"
# The scripts the binary acts for, and every script it was built from (theirs and the modules
# they import).
IMPLEMENTED = ("pretooluse_hook.py", "meter_hook.py", "tool_shell.py", "checked_shell.py",
               "hook_check.py")
REFERENCES = (*IMPLEMENTED, "risk_client.py", "confine.py", "unix_client.py")
# ELF machine numbers by platform.machine().
_ELF_MACHINE = {"x86_64": 62, "amd64": 62, "aarch64": 183, "arm64": 183}


# Returns: This machine's architecture as Rust's targets name it ("x86_64", "aarch64").
def _arch() -> str:
    m = platform.machine().lower()
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(m, m)


# Returns: Where the binary may be, in the order looked at (see the header).
def candidates() -> list[str]:
    target = os.path.join(ROOT, "native", "helpers", "target")
    staged = os.path.join(ROOT, "native", "bin", NAME)
    arch = _arch()
    if sys.platform.startswith("linux"):
        triples = (f"{arch}-unknown-linux-musl", f"{arch}-unknown-linux-gnu")
    elif sys.platform == "darwin":
        triples = (f"{arch}-apple-darwin",)
    else:
        return []
    return [staged, *(os.path.join(target, t, "release", NAME) for t in triples),
            os.path.join(target, "release", NAME)]


# Returns: Whether the ELF program at ``path`` is for this machine and static (no program
#   interpreter): one a jail runs whatever its root's C library is. True off Linux.
def _static_here(path: str) -> bool:
    if not sys.platform.startswith("linux"):
        return True
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if len(head) < 64 or head[:4] != b"\x7fELF" or head[4] != 2 or head[5] != 1:
                return False
            if int.from_bytes(head[18:20], "little") != _ELF_MACHINE.get(
                    platform.machine().lower()):
                return False
            phoff = int.from_bytes(head[32:40], "little")
            phentsize = int.from_bytes(head[54:56], "little")
            phnum = int.from_bytes(head[56:58], "little")
            f.seek(phoff)
            table = f.read(phentsize * phnum)
    except OSError:
        return False
    # PT_INTERP (3): a dynamically linked program.
    return not any(int.from_bytes(table[i:i + 4], "little") == 3
                   for i in range(0, len(table), phentsize))


# Returns: Whether the binary at ``path`` was built from exactly the scripts in this folder.
def _current(path: str) -> bool:
    try:
        out = subprocess.run([path, "--references"], capture_output=True, timeout=30,
                             check=True, env={"PATH": "/usr/bin:/bin"}).stdout.decode()
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return False
    built = dict(line.split(" ", 1) for line in out.splitlines() if " " in line)
    for name in REFERENCES:
        try:
            with open(os.path.join(HERE, name), "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
        except OSError:
            return False
        if built.get(name) != digest:
            return False
    return True


# Returns: The usable binary at ``path`` (keyed by its change time, so a rebuild is seen).
@functools.lru_cache(maxsize=8)
def _usable(path: str, _stamp: tuple) -> bool:
    return os.access(path, os.X_OK) and _static_here(path) and _current(path)


# Returns: The real path of this folder (computed once).
@functools.lru_cache(maxsize=1)
def _here_real() -> str:
    return os.path.realpath(HERE)


# Returns: The binary to start the helpers with, or None for the Python scripts (see the
#   header). With ``script``, None too for any script but one of this folder's IMPLEMENTED
#   (the only ones the binary was checked against). Errors: RuntimeError under
#   HASKAP_HELPERS=native without a usable binary for such a script.
def binary(script=None) -> str | None:
    choice = os.environ.get(ENV, "")
    if choice == "python" or sys.platform == "win32":
        return None
    if script is not None:
        script = str(script)
        if os.path.basename(script) not in IMPLEMENTED \
                or os.path.realpath(os.path.dirname(script) or ".") != _here_real():
            return None
    found = built()
    if found is None and choice == "native":
        raise RuntimeError(f"{ENV}=native, and no current haskap-helper is built for this "
                           f"checkout (cargo build --release in {ROOT}/native/helpers)")
    return found


# Returns: The first usable binary here (see the header), whatever HASKAP_HELPERS says; None
#   when there is none (and always on Windows).
def built() -> str | None:
    if sys.platform == "win32":
        return None
    for path in candidates():
        try:
            st = os.stat(path)
        except OSError:
            continue
        if _usable(path, (st.st_mtime_ns, st.st_size, st.st_ino)):
            return path
    return None


# Returns: The argv starting helper ``script`` (a path) with ``args``: [binary, script, args]
#   or [python, "-I", script, args] (``python``: the system Python the runner starts scripts
#   with).
def argv(script, *args, python: str = PYTHON) -> list[str]:
    native = binary(script)
    return [*([native] if native else [python, "-I"]), str(script), *(str(a) for a in args)]


# Returns: The shell command line starting helper ``script`` with ``args``, each word quoted as
#   a shell reads it (the Python form's interpreter words as they always were).
def command(script, *args, python: str = PYTHON) -> str:
    native = binary(script)
    head = shlex.quote(native) if native else f"{python} -I"
    return " ".join([head, *(shlex.quote(str(a)) for a in (script, *args))])


# Returns: What a jail must have read-only for these commands to run (the binary), or ().
def ro() -> tuple[str, ...]:
    native = binary()
    return (native,) if native else ()


# Returns: One program's path that starts helper ``script`` with the arguments it is given, for
#   a setting that takes a single executable (Claude Code's CLAUDE_CODE_SHELL_PREFIX, which it
#   also starts each MCP server and hook through as one path): where the binary is chosen, a
#   two-line shell program written in ``folder``, named as the script (so the setting still
#   names the tool shell), which the caller must seal; else the script itself (started by its
#   own #! line).
def program(script, folder) -> str:
    native, script = binary(script), str(script)
    if not native:
        return script
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(str(folder), os.path.basename(script))
    text = ("#!/bin/sh\n"
            f"# Written by Haskap (injail/helper_bin.py): {os.path.basename(script)}, natively.\n"
            f'exec {shlex.quote(native)} {shlex.quote(script)} "$@"\n')
    tmp = path + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o755)
    os.replace(tmp, path)
    return path
