# adapters/_shared/injail/helper_bin.py
# Purpose: Chooses how Haskap's per-tool-call helpers in an entry's jail are started: by
#   haskap-helper, their native form (harness/platform/shared/sandbox-helpers: about 1 ms a start), or by the system
#   Python running the scripts beside this file (tens of ms on a busy laptop). The scripts are
#   the reference; the binary is chosen only when it is here, is a static program for this
#   machine (so it runs whatever C library a jail's root has), and was built from exactly these
#   scripts (`haskap-helper --references` against their SHA-256); otherwise the Python command,
#   unchanged. Commands keep the script's path as their first argument (`<binary> <script>
#   ARGS`, in place of `/usr/bin/python3 -I <script> ARGS`), so every hook line still names its
#   script, and the binary itself falls back to the script when it finds it changed.
#   Where the binary is looked for, first found wins:
#   * <checkout>/harness/platform/bin/haskap-helper: where a desktop build stages it (the staged checkout,
#     desktop/electron/staged/Haskap, is the packaged app's root), and where the Docker
#     backend image's build stage puts its own (desktop/windows/backend/Dockerfile);
#   * <checkout>/harness/platform/shared/sandbox-helpers/target/<arch>-unknown-linux-musl/release/haskap-helper,
#     .../<arch>-unknown-linux-gnu/release/..., .../target/release/... (a developer's
#     `cargo build --release` in harness/platform/shared/sandbox-helpers; on a Mac <arch>-apple-darwin and release).
#   HASKAP_HELPERS=python chooses the scripts whatever is here; HASKAP_HELPERS=native requires
#   the binary (an error without a usable one: the tests' switch, tests/conftest.py).
#   Which script the binary acts for on which system is HELPERS, below: elsewhere the script
#   runs as it always did. On Windows the helpers are not started this way at all: always the
#   scripts. On Linux only, it also stands in for the relays a jail starts behind: a
#   transparent way out's, and the launcher that makes that jail's network
#   (harness/platform/linux/netjail_forward.py, netjail.py; harness.entries.broker gives it to
#   harness.runtime.jail.Forward), a live preview's or webhooks' (preview_bridge.py) and a
#   target app's (target_forward.py), which the broker starts and binds itself; every other
#   jail's way out (harness/subscription/claude_forward.py, also through Forward) and the
#   starter of a jail's program with its environment from a descriptor
#   (harness/runtime/env_exec.py, JailSpec.env_helper); an agent container's way out on
#   Haskap's container daemon (way_out_relay.py: AI-Scientist-v3's shim); and for the
#   hooks that run a working copy's own agent hooks (project_hook.py, claude_project_hook.py,
#   copilot_project_hook.py: the commands project_config.py and claude_settings.py write); and for
#   what each shell line of Claude Code's own runs goes through
#   (adapters/claude_code_adapter/shim/claude_shell.py); and it
#   waits in front of Haskap's MCP servers (haskap_web_mcp.py, haskap_ask_mcp.py) until a tool of
#   theirs is called, so an agent that never calls one keeps no Python for each.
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
RUNTIME = os.path.join(ROOT, "harness", "runtime")
LINUX = os.path.join(ROOT, "harness", "platform", "linux")
SUBSCRIPTION = os.path.join(ROOT, "harness", "subscription")
CLAUDE_SHIM = os.path.join(ROOT, "adapters", "claude_code_adapter", "shim")
NAME = "haskap-helper"
PYTHON = "/usr/bin/python3"
ENV = "HASKAP_HELPERS"
# Each script the binary acts for: its folder, and the systems (sys.platform) it is chosen on.
# A port to Rust starts on Linux; its Python stays the form everywhere else.
_UNIX = ("linux", "darwin")
HELPERS = {
    "pretooluse_hook.py": (HERE, _UNIX),
    "meter_hook.py": (HERE, _UNIX),
    "tool_shell.py": (HERE, _UNIX),
    "checked_shell.py": (HERE, _UNIX),
    "hook_check.py": (HERE, _UNIX),
    "netjail_forward.py": (LINUX, ("linux",)),
    "netjail.py": (LINUX, ("linux",)),
    "claude_forward.py": (SUBSCRIPTION, ("linux",)),
    "env_exec.py": (RUNTIME, ("linux",)),
    "way_out_relay.py": (HERE, ("linux",)),
    "preview_bridge.py": (HERE, ("linux",)),
    "target_forward.py": (HERE, ("linux",)),
    "project_hook.py": (HERE, ("linux",)),
    "claude_project_hook.py": (HERE, ("linux",)),
    "copilot_project_hook.py": (HERE, ("linux",)),
    "claude_shell.py": (CLAUDE_SHIM, ("linux",)),
    "haskap_web_mcp.py": (HERE, ("linux",)),
    "haskap_ask_mcp.py": (HERE, ("linux",)),
}
# The modules those scripts import, which the binary was built from too.
MODULES = {"risk_client.py": HERE, "confine.py": HERE, "unix_client.py": HERE}
# ELF machine numbers by platform.machine().
_ELF_MACHINE = {"x86_64": 62, "amd64": 62, "aarch64": 183, "arm64": 183}


# Returns: This machine's architecture as Rust's targets name it ("x86_64", "aarch64").
def _arch() -> str:
    m = platform.machine().lower()
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(m, m)


# Returns: Where the binary may be, in the order looked at (see the header).
def candidates() -> list[str]:
    target = os.path.join(ROOT, "harness", "platform", "shared", "sandbox-helpers", "target")
    staged = os.path.join(ROOT, "harness", "platform", "bin", NAME)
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


# Returns: Each script the binary was built from (HELPERS and MODULES), by name: its path.
def references() -> dict[str, str]:
    folders = {**{n: d for n, (d, _systems) in HELPERS.items()}, **MODULES}
    return {n: os.path.join(d, n) for n, d in folders.items()}


# Returns: Whether the binary at ``path`` was built from exactly the scripts it names that are
#   here (a script absent here, such as the jail's relay inside a jail that binds only this
#   folder, cannot be started here, and the binary checks each script it is given anyway).
def _current(path: str) -> bool:
    try:
        out = subprocess.run([path, "--references"], capture_output=True, timeout=30,
                             check=True, env={"PATH": "/usr/bin:/bin"}).stdout.decode()
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return False
    built = dict(line.split(" ", 1) for line in out.splitlines() if " " in line)
    for name, script in references().items():
        try:
            with open(script, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
        except FileNotFoundError:
            continue
        except OSError:
            return False
        if built.get(name) != digest:
            return False
    return True


# Returns: The usable binary at ``path`` (keyed by its change time, so a rebuild is seen).
@functools.lru_cache(maxsize=8)
def _usable(path: str, _stamp: tuple) -> bool:
    return os.access(path, os.X_OK) and _static_here(path) and _current(path)


# Returns: The real path of ``folder`` (computed once each).
@functools.lru_cache(maxsize=4)
def _real(folder: str) -> str:
    return os.path.realpath(folder)


# Returns: The binary to start the helpers with, or None for the Python scripts (see the
#   header). With ``script``, None too for any script but one of HELPERS in its own folder (the
#   only ones the binary was checked against) on a system it is chosen on. Errors:
#   RuntimeError under HASKAP_HELPERS=native without a usable binary for such a script.
def binary(script=None) -> str | None:
    choice = os.environ.get(ENV, "")
    if choice == "python" or sys.platform == "win32":
        return None
    if script is not None:
        script = str(script)
        folder, systems = HELPERS.get(os.path.basename(script), ("", ()))
        if sys.platform not in systems \
                or os.path.realpath(os.path.dirname(script) or ".") != _real(folder):
            return None
    found = built()
    if found is None and choice == "native":
        raise RuntimeError(f"{ENV}=native, and no current haskap-helper is built for this "
                           f"checkout (cargo build --release in {ROOT}/harness/platform/shared/sandbox-helpers)")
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
