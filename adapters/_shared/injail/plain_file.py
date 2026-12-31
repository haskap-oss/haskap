# adapters/_shared/injail/plain_file.py
# Purpose: Reads a file of the project, where a program of an earlier step may have left a pipe or a device under
#   that name: neither is waited for (opened as any file, a pipe nobody writes to never opens).
# Used by: adapters/_shared/claude_project.py, adapters/spec_kit_adapter/runner.py,
#   adapters/claude_code_adapter/own_runs.py; injail/copilot_plugins.py and project_config.py.
#   Standard library only (it runs on the jail's /usr/bin/python3, beside the other in-jail helpers).

from __future__ import annotations

import errno
import os
import stat


# Returns: The bytes of the plain file at ``path``.
# Errors: OSError when it cannot be read; one that says so (ENXIO) when it is no plain file.
def read_bytes(path) -> bytes:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
                 | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.ENXIO, "it is a pipe or a device, not a file", str(path))
        return f.read()


# Returns: The text of the plain file at ``path``, as Path.read_text gives it.
# Errors: read_bytes'; UnicodeDecodeError.
def read_text(path, encoding: str = "utf-8") -> str:
    return read_bytes(path).decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
