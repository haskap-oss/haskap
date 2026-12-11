# tests/support/speedups.py
# Purpose: Cuts short waits the suite does not need, where the result is the same.
# Used by: tests/conftest.py (the test process).
# install() runs before anything starts a server: a socketserver loop checks for shutdown() every
# 0.05 s instead of every 0.5 s. Each stand-in, UI server and proxy stop otherwise waited up to half
# a second.

from __future__ import annotations

import socketserver

POLL_SECONDS = 0.05
_installed = False


# Installs the speedup once per process.
# Side effects: changes socketserver.BaseServer.serve_forever's default poll interval.
def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    socketserver.BaseServer.serve_forever.__defaults__ = (POLL_SECONDS,)
