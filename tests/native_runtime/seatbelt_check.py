# tests/native_runtime/seatbelt_check.py
# Purpose: Asks macOS whether a live process's sandbox denies an operation (libsandbox's
#   sandbox_check), so the Mac tests check the kernel's real answer, not an environment marker.
# Used by: tests/native_runtime/test_chrome_policy.py, test_codex_workflows.py,
#   test_workflow_security.py.

from __future__ import annotations

import ctypes
import os
import sys


# Returns: Whether process ``pid``'s sandbox denies ``operation`` (on ``path``, for a file
#   operation); False off macOS.
def sandbox_denies(pid, operation, path=None):
    if sys.platform != "darwin":
        return False
    library = ctypes.CDLL("/usr/lib/libsandbox.dylib", use_errno=True)
    check = library.sandbox_check
    # sandbox_check is variadic: arm64 requires the fixed arguments to be declared before ctypes
    # can place a following path in its vararg slot.
    check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    check.restype = ctypes.c_int
    # SANDBOX_FILTER_PATH=1; no argument for operation-only checks.
    return check(
        ctypes.c_int(pid),
        ctypes.c_char_p(operation.encode()),
        ctypes.c_int(1 if path is not None else 0),
        *([ctypes.c_char_p(os.fsencode(path))] if path is not None else []),
    ) > 0
