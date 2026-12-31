# harness/host/run_key_files.py
# Purpose: Puts the keys for runs the person ticked at a run's Start (harness.runtime.run_keys)
#   into the run's working folder as `.env` (NAME=value lines, mode 0600) before its first step,
#   kept out of Git (the folder's .git/info/exclude), and takes them out when the run ends: a
#   `.env` the folder had of its own is put back as it was, else the file is removed. The run's
#   records keep only the keys' names (its settings' "run_keys"); a value is never logged.
# Used by: harness.host.graph (Host.start, Host._end), tests/runtime/test_run_keys.py.

from __future__ import annotations

import contextlib
import os
import re
from pathlib import Path

from harness.runtime import anchored, file_lock

ENV = ".env"
# Where the folder's own `.env` is kept while the run has its keys in it (in the run's host
# folder, never the working folder).
KEPT = "env-before-run-keys"
# A value written as it is; any other is written in double quotes.
_PLAIN = re.compile(r"^[A-Za-z0-9_\-.:/+=@~]*$")


# Returns: ``value`` as a .env line's value.
def _quoted(value: str) -> str:
    if _PLAIN.match(value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


# Writes ``text`` as working folder ``workspace``'s .env, in place of whatever a run left there: never through a link.
def _put(workspace: Path, text: str) -> None:
    env = workspace / ENV
    env.unlink(missing_ok=True)
    fd = os.open(env, os.O_WRONLY | os.O_CREAT | os.O_EXCL | file_lock.NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


# Has Git leave .env out of ``workspace``. A link a run put in the place of the file that says so, or of its folder, is
#   taken away, never written through.
def _leave_out(workspace: Path) -> None:
    git = workspace / ".git"
    if git.is_symlink() or not git.is_dir():
        return
    for p in (git / "info", git / "info" / "exclude"):
        if p.is_symlink():
            p.unlink()
    have = ""
    with contextlib.suppress(anchored.UnsafePath):
        have = (anchored.read_bytes(git, "info/exclude") or b"").decode("utf-8")
    if "/.env" not in have.splitlines():
        have += "" if not have or have.endswith("\n") else "\n"
        anchored.write_bytes(git, "info/exclude", f"{have}/.env\n".encode())


# Writes keys ``names`` into ``workspace``'s .env, the folder's own .env (if any) kept in
#   ``host_dir`` and its lines for other names kept. Adds .env to the folder's
#   .git/info/exclude when it is a Git folder.
# Returns: The names written (those still saved).
def write(workspace: Path, host_dir: Path, names) -> list[str]:
    from harness.runtime import run_keys

    got = run_keys.values(names)
    if not got:
        return []
    workspace, host_dir = Path(workspace), Path(host_dir)
    env = workspace / ENV
    own = ""
    if env.is_file() and not env.is_symlink():
        own = env.read_text(encoding="utf-8", errors="replace")
        kept = host_dir / KEPT
        fd = os.open(kept, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(own)
    lines = [ln for ln in own.splitlines()
             if ln.split("=", 1)[0].strip().removeprefix("export ").strip() not in got]
    lines += [f"{n}={_quoted(v)}" for n, v in got.items()]
    _put(workspace, "\n".join(lines) + "\n")
    os.chmod(env, 0o600)
    _leave_out(workspace)
    return list(got)


# Takes the keys out of ``workspace``: its own .env (kept in ``host_dir``) put back, else .env
#   removed. Never raises for a file already gone.
def remove(workspace: Path, host_dir: Path) -> None:
    env, kept = Path(workspace) / ENV, Path(host_dir) / KEPT
    if kept.is_file():
        _put(Path(workspace), kept.read_text(encoding="utf-8"))
        kept.unlink(missing_ok=True)
    else:
        env.unlink(missing_ok=True)
