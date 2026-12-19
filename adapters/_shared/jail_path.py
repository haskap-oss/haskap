# adapters/_shared/jail_path.py
# Purpose: The PATH an entry's jail gives its program, on each platform: the entry's own folders
#   first, then the system's (/usr/bin and /bin on Linux and macOS; on Windows the pinned BusyBox's
#   sh and bash, System32, where cmd.exe and Windows' own programs are, and, when asked, the
#   folder of this PC's git).
# Used by: adapters' runners (aider, crewai, mutmut, pynguin, spec-kit, ...);
#   tests/entries/test_jail_path.py.

from __future__ import annotations

import os
import sys
from pathlib import Path


# Returns: ``folders`` (str or Path), then the system's, joined with this platform's separator.
#   ``git``: on Windows, this PC's git's folder too (elsewhere git is in /usr/bin).
def jail_path(*folders, git: bool = False) -> str:
    return os.pathsep.join([*(str(f) for f in folders), *system_folders(git=git)])


# Returns: The system's program folders a jail's PATH ends with. On Windows, first the pinned
#   BusyBox under a POSIX /bin's names (sh, bash: harness.runtime.toolchains.busybox_posix), as a
#   Linux jail's /bin has them, when it is installed (every Windows jail may read its folder);
#   last System32 and Windows PowerShell's folder, as Windows' own PATH has them.
def system_folders(*, git: bool = False) -> list[str]:
    if sys.platform != "win32":
        return ["/usr/bin", "/bin"]
    from harness.runtime import toolchains

    posix = toolchains.busybox_posix()
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return [*((str(posix),) if posix is not None else ()),
            *(str(p) for p in (git_folder() if git else [])), os.path.join(root, "System32"),
            os.path.join(root, "System32", "WindowsPowerShell", "v1.0")]


# Returns: On Windows the folder of this PC's git (harness.runtime.host_git), which a jail that
#   runs git must also be able to read; elsewhere nothing (git is the system's, in /usr/bin).
def git_folder() -> list[Path]:
    if sys.platform != "win32":
        return []
    from harness.runtime import host_git

    try:
        return [Path(host_git.git_binary()).parent]
    except (OSError, RuntimeError, ValueError):
        return []
