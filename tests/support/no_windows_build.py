# tests/support/no_windows_build.py
# Purpose: What the support matrix says on Windows of a catalog entry that has no Windows
#   build: each connection refused for that alone ("<name> runs only on Linux and macOS, and
#   this computer is Windows on x64"), so a test that an entry works on every connection
#   still checks, on Windows, that its adapter takes every one of them.
# Used by: tests/entries/test_*_adapter.py and test_*_pack.py (their "works on every
#   connection" checks).

from __future__ import annotations

import sys


# Returns: What support.refusal must say of manifest ``m`` on every connection on this
#   computer when its adapter takes them all: "" off Windows (as before), and on Windows, which
#   its platforms do not name, its platform refusal.
# Errors: AssertionError on Windows when its platforms name Windows (it has a build there,
#   so its test is not one this answers).
def refusal(m) -> str:
    if sys.platform != "win32":
        return ""
    from harness.entries import install, support

    assert install.platform_key() not in (m.platforms or ()), m.id
    why = support.here_refusal(m, "api_key")
    assert "runs only on" in why, why
    return why
