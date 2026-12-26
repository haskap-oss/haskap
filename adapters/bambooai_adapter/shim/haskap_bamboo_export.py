# adapters/bambooai_adapter/shim/haskap_bamboo_export.py
# Purpose: A time limit on Plotly's picture export in BambooAI's process. Plotly asks Kaleido (its
#   0.2 release: a Chromium of its own) for each picture and waits for the answer without end; now and
#   then that Chromium never answers, and the whole analysis stood still with it. Here an export that
#   takes longer than LIMIT_S has its Chromium ended and is asked once more of a new one; the second
#   time it is an error like any other of the export, which BambooAI and Haskap's own shim go on from.
# Used by: shim/haskap_bamboo_run.py and shim/haskap_bamboo_app.py, inside the jail,
#   tests/entries/test_bambooai_adapter.py.

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
from types import SimpleNamespace

# Far longer than an export takes (under a second; a few for a very large figure).
LIMIT_S = 60


# Ends Kaleido's process ``proc`` with the Chromium it started (its launcher is a shell script, which
# does not pass a signal on).
def _end(proc) -> None:
    with contextlib.suppress(OSError):
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()


# Gives each export of this process its time limit.
def limit_exports(limit_s: float = LIMIT_S) -> None:
    from kaleido.scopes import base

    # Its process, in a group of its own.
    def popen(*args, **kwargs):
        return subprocess.Popen(*args, **({"start_new_session": True} if os.name == "posix" else {}),
                                **kwargs)

    base.subprocess = SimpleNamespace(Popen=popen, PIPE=subprocess.PIPE)
    ask = base.BaseScope._perform_transform

    # One export, at most twice.
    def bounded(self, data, **kwargs):
        for last in (False, True):
            late = threading.Event()

            # Its time is up: what it waits for ends, and with it the wait.
            def stop(late=late) -> None:
                late.set()
                if self._proc is not None:
                    _end(self._proc)

            clock = threading.Timer(limit_s, stop)
            clock.daemon = True
            clock.start()
            try:
                return ask(self, data, **kwargs)
            except (OSError, ValueError):
                if not late.is_set():
                    raise
                if last:
                    raise ValueError(f"its picture was not drawn within {limit_s:g} seconds") from None
            finally:
                clock.cancel()

    base.BaseScope._perform_transform = bounded
