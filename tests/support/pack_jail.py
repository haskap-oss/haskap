# tests/support/pack_jail.py
# Purpose: Runs one command line in a skill pack's host jail, as its host's shell runs it: the
#   broker's own jail for the host (Claude Code) with the pack's tools first on its PATH and its
#   source read-only, offline. On Linux and macOS through /bin/sh; on Windows through Windows
#   PowerShell, the shell a host runs commands in there (Claude Code's PowerShell tool, Codex's
#   shell), or the pinned BusyBox's sh for a POSIX line.
# Used by: the tests of skill packs' own tools and scripts (tests/entries/test_review_skill_packs.py
#   and the packs' own test files).

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# Windows PowerShell, part of Windows (readable in every AppContainer).
POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / \
    "WindowsPowerShell" / "v1.0" / "powershell.exe"


# Returns: Whether this computer can jail a pack's host (bubblewrap, Seatbelt or Windows' sandbox).
def jail_works() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _bwrap_works()


# Returns: The argv that runs a command line: /bin/sh -c; on Windows PowerShell -Command, or with
#   ``posix`` the pinned BusyBox's sh, either copied into ``into`` (a folder the jail may use: the
#   broker starts no program from outside what a run binds; a host starts its shell itself).
def shell(into: Path, posix: bool = False) -> list[str]:
    if sys.platform != "win32":
        return ["/bin/sh", "-c"]
    if not posix:
        return [shutil.copy2(POWERSHELL, Path(into) / POWERSHELL.name), "-NoLogo", "-NoProfile",
                "-NonInteractive", "-Command"]
    from harness.runtime import toolchains

    busybox = toolchains.busybox()
    if busybox is None:
        pytest.skip("BusyBox, the shell of POSIX commands on Windows, is not installed")
    return [str(shutil.copy2(busybox, Path(into) / busybox.name)), "sh", "-c"]


# Runs ``line`` (``windows``: its PowerShell form on Windows, else ``line`` itself) in ``pack``'s
#   host jail with ``ws`` (made under ``tmp_path``) its working folder and HOME, offline.
# Returns: (the finished process, the working folder).
def run(tmp_path: Path, pack: str, line: str, *, windows: str | None = None,
        posix: bool = False, host: str = "claude-code", env: dict | None = None,
        timeout: int = 900) -> tuple[subprocess.CompletedProcess, Path]:
    from harness.entries import broker
    from harness.runtime import winsock_unix
    from harness.runtime.run_env import subprocess_env

    run_dir, ptmp = Path(tmp_path) / "run", Path(tmp_path) / "ptmp"
    ws = run_dir / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    ptmp.mkdir(exist_ok=True)
    argv = [*shell(run_dir, posix), windows if (windows is not None and sys.platform == "win32"
                                                and not posix) else line]
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run_dir])
    req = {"entry": host, "pack": pack, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": argv, "env": {"HOME": str(ws), "TMPDIR": str(ws), **(env or {})},
                    "chdir": str(ws), "ro": [], "rw": [str(run_dir)]}}
    cmd, jail_env, tok = b.command(req)
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(jail_env, harness_tools=False), **tok},
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, check=False)
    finally:
        relay.close()
    return proc, ws
