# adapters/bambooai_adapter/shim/haskap_bamboo_export.py
# Purpose: Plotly's picture export in BambooAI's process, which Kaleido does (its 0.2 release: a Chromium
#   of its own), made to end. Now and then that Chromium never answered, and Plotly waits without end:
#   BambooAI starts it with --single-process, in which its page can ask for a place to draw on for ever
#   (RequestNewLayerTreeFrameSink, EstablishGpuChannelSync: a full core, and no picture), so here it is
#   started without that, as Kaleido itself does. An export that takes longer than the first of LIMITS_S
#   all the same has its Chromium ended and is asked once more of a new one, which has the second; then
#   it is an error like any other of the export, which BambooAI and Haskap's own shim go on from.
# Used by: shim/haskap_bamboo_run.py and shim/haskap_bamboo_app.py, inside the jail,
#   tests/entries/test_bambooai_adapter.py.

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
from types import SimpleNamespace

# How long the first and the second try have: an export takes under a second, a few for a very large
#   figure, and more of that on a slow computer.
LIMITS_S = (20, 120)


# Ends Kaleido's process ``proc`` with the Chromium it started (its launcher is a shell script, which
# does not pass a signal on).
def _end(proc) -> None:
    with contextlib.suppress(OSError):
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()


# Gives each export of this process its time limits, and its Chromium its own processes.
def limit_exports(limits_s: tuple[float, float] = LIMITS_S) -> None:
    from kaleido.scopes import base

    # Its process, in a group of its own.
    def popen(*args, **kwargs):
        return subprocess.Popen(*args, **({"start_new_session": True} if os.name == "posix" else {}),
                                **kwargs)

    base.subprocess = SimpleNamespace(Popen=popen, PIPE=subprocess.PIPE)
    ask, args = base.BaseScope._perform_transform, base.BaseScope._build_proc_args

    def build(self) -> list[str]:
        return [a for a in args(self) if a != "--single-process"]

    base.BaseScope._build_proc_args = build

    # One export, at most twice.
    def bounded(self, data, **kwargs):
        for limit_s in limits_s:
            late, done = threading.Event(), threading.Event()

            # Once its time is up, what it waits for ends, and with it the wait; also where that only starts then
            # (a disk that is busy can hold that up).
            def watch(limit_s=limit_s, late=late, done=done) -> None:
                if done.wait(limit_s):
                    return
                late.set()
                while not done.is_set():
                    if (proc := self._proc) is not None and proc.poll() is None:
                        _end(proc)
                    done.wait(0.2)

            threading.Thread(target=watch, daemon=True).start()
            try:
                return ask(self, data, **kwargs)
            except (OSError, ValueError):
                if not late.is_set():
                    raise
                if limit_s is limits_s[-1]:
                    raise ValueError(f"its picture was not drawn within {limit_s:g} seconds") from None
            finally:
                done.set()

    base.BaseScope._perform_transform = bounded
