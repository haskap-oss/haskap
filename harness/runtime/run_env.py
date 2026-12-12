# harness/runtime/run_env.py
# Purpose: Builds the environment for a harness-launched subprocess (credentials stripped, PATH and PYTHONPATH set).
# Used by: adapters.copilot_cli_adapter.plugins, dev.tools.release_archive,
#   dev.tools.trial.seed_disposable_repo, harness.documents.attach_worker,
#   harness.documents.install, harness.documents.runtime and 56 other modules.
# A command run with shell=True (a test command) resolves pytest, ruff or mypy through
# PATH, which under `python -m harness.cli` need not contain the interpreter's script
# directory. sysconfig.get_path("scripts") is where the running environment installs
# console scripts; it is prepended (not substituted, a suite still needs git, node,
# make) so the command resolves from any cwd and any inherited environment.
# Path(sys.executable).resolve() is not used: in a uv venv bin/python links to the
# base interpreter, outside the environment.
# Credentials are stripped here, not by the caller: every name credential_names()
# lists (exact match) and every name ending in _API_KEY (any case) is removed from
# the base mapping, so no caller passes an exported key on by shelling out. Other
# secrets under names not listed there are not removed.

from __future__ import annotations

import os
import sys
import sysconfig
from pathlib import Path

from harness.paths import TEST_MODE_ENV, test_mode
from harness.runtime.credentials import credential_names


# Where the running environment's console scripts live, best first.
# Returns: sysconfig's scripts path, then the directory of sys.executable, without
#   duplicates or empty entries; neither is resolved through symlinks. The second is
#   the fallback for an embedded or relocated interpreter whose sysconfig points
#   elsewhere.
def script_dirs() -> list[str]:
    out: list[str] = []
    for d in (sysconfig.get_path("scripts"), str(Path(sys.executable).parent)):
        if d and d not in out:
            out.append(d)
    return out


# Builds the environment for a harness-launched subprocess.
# Inputs: base is the starting mapping (default: a copy of os.environ); cwd is the
#   tree the command runs in; harness_tools=False is for a command that is not the
#   harness's own (an application under test); grant maps credential names to values
#   meant for this one process.
# Returns: A new dict. Credentials removed (credential_names() and *_API_KEY, from an
#   explicit base too). PATH: <cwd>/.venv/bin when it exists, then the script_dirs()
#   not already at the head of PATH, then the inherited PATH. With harness_tools=False
#   no script directory is added and script_dirs() and the active venv's bin are
#   removed from PATH (empty becomes /usr/bin:/bin); <cwd>/.venv/bin is still put
#   first when it exists. With cwd, its resolved path is put first on PYTHONPATH (left
#   where it is when already there):
#   the bare pytest script, unlike python -m pytest, does not put the working
#   directory on sys.path, and suites run from a worktree must import their package.
#   grant values are added last, so they are the only credentials that pass.
#   Under a test (harness.paths.test_mode), HASKAP_TEST_MODE=1 is set, from an
#   explicit base too, so the child refuses the person's own data as well. On Windows
#   WINDOWS_SYSTEM_ENV is kept, from an explicit base too.
# Errors: ValueError for a grant name that credential_names() does not list.
# Where Homebrew keeps the programs it installs on a Mac (Apple silicon, then Intel).
MAC_TOOL_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")
# The variables naming where Windows is, which every Windows program needs (none is a secret).
WINDOWS_SYSTEM_ENV = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE")


def subprocess_env(
    base: dict[str, str] | None = None, *, cwd: Path | str | None = None,
    harness_tools: bool = True, grant: dict[str, str] | None = None,
) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    # Enforced here, not assumed of the caller. Applies to an explicit `base`
    # too: a mapping handed in is no more trustworthy than os.environ, and a
    # credential in one is the same credential.
    for name in credential_names():
        env.pop(name, None)
    for name in [n for n in env if n.upper().endswith("_API_KEY")]:
        env.pop(name)
    if test_mode():
        env[TEST_MODE_ENV] = "1"
    if sys.platform == "win32":
        # Where Windows itself is, from an explicit base too: without SYSTEMROOT a program
        # cannot load Winsock's providers (WSAEPROVIDERFAILUREINIT, then failed name lookups).
        have = {n.upper() for n in env}
        for name in WINDOWS_SYSTEM_ENV:
            if name not in have and os.environ.get(name):
                env[name] = os.environ[name]
    existing = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    if not harness_tools:
        ours = set(script_dirs())
        if sys.prefix != sys.base_prefix:
            ours.add(str(Path(sys.prefix) / "bin"))
        existing = [p for p in existing if p not in ours] or ["/usr/bin", "/bin"]
    front = ([d for d in script_dirs() if d not in existing[: len(script_dirs())]]
             if harness_tools else [])
    # The tree's own environment first, when it has one: otherwise a target
    # with its own venv would have its suite run under the harness's
    # interpreter and packages. Ours stays behind as the fallback, which is
    # what makes a target without a venv work at all.
    if cwd is not None:
        local = Path(cwd) / ".venv" / ("Scripts" if sys.platform == "win32" else "bin")
        if local.is_dir() and str(local) not in front:
            front = [str(local), *front]
    # A Mac app is started with only the system's PATH (/usr/bin:/bin:/usr/sbin:/sbin), not the
    # person's shell's: the toolchains Homebrew installs (node, go, cargo) are found after the
    # system's own, as a Terminal finds them.
    later = [d for d in MAC_TOOL_DIRS if sys.platform == "darwin" and d not in existing
             and d not in front and os.path.isdir(d)]
    env["PATH"] = os.pathsep.join([*front, *existing, *later])
    for name, value in (grant or {}).items():
        if name not in credential_names():
            raise ValueError(f"{name} is not a known credential name; set it in the "
                             "environment mapping instead")
        env[name] = value
    if cwd is not None:
        # Absolute. A relative PYTHONPATH is resolved against the *child's*
        # working directory, which is this same tree, so "worktrees/x" would
        # become "worktrees/x/worktrees/x" and import nothing.
        root = str(Path(cwd).resolve())
        parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
        if root not in parts:
            parts.insert(0, root)
        env["PYTHONPATH"] = os.pathsep.join(parts)
    return env
