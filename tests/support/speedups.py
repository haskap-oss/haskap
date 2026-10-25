# tests/support/speedups.py
# Purpose: Cuts short waits the suite does not need, where the result is the same.
# Used by: tests/conftest.py (the test process); the child-process scripts written by
#   tests/support/standin.py, journey_world.py, model_recorder.py, recovery_run_world.py,
#   tests/execution/test_interrupt.py and 2 other test modules.
# install() runs before anything starts a server or a terminal:
# * A socketserver loop checks for shutdown() every 0.05 s instead of every 0.5 s. Each stand-in,
#   UI server and proxy stop otherwise waited up to half a second.
# * The SDK's subprocess terminal (used where tmux is absent) sleeps a fixed second after sending
#   its prompt setup. Here it returns as soon as the prompt that setup produces is on screen, and
#   still after at most that second. The SDK is vendored unmodified; this patches only the suite's
#   processes.

from __future__ import annotations

import socketserver
import threading

POLL_SECONDS = 0.05
_installed = False


# Installs both speedups once per process.
# Side effects: changes socketserver.BaseServer.serve_forever's default poll interval; patches the
#   SDK's subprocess terminal module.
def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    socketserver.BaseServer.serve_forever.__defaults__ = (POLL_SECONDS,)
    _terminal_waits_for_its_prompt()


# Replaces the subprocess terminal's one-second setup sleep with a wait for its prompt (at most the
# same second); does nothing when the SDK's terminal cannot be imported.
def _terminal_waits_for_its_prompt() -> None:
    try:
        from openhands.tools.terminal.constants import CMD_OUTPUT_PS1_END
        from openhands.tools.terminal.terminal import subprocess_terminal as st
    except ImportError:
        return
    real = st.time
    starting = threading.local()
    marker = CMD_OUTPUT_PS1_END.strip()

    # A stand-in for the terminal module's `time`: everything is the real module's except sleep.
    class _Time:
        # Every other attribute of the real time module.
        def __getattr__(self, name):
            return getattr(real, name)

        # During a terminal's initialize, a 1.0 s sleep ends early once the prompt after the setup line
        # is drawn; any other sleep is the real one.
        @staticmethod
        def sleep(seconds):
            term = getattr(starting, "terminal", None)
            if term is None or seconds != 1.0:
                return real.sleep(seconds)
            deadline = real.monotonic() + seconds
            while real.monotonic() < deadline:
                with term.output_lock:
                    data = "".join(term.output_buffer)
                # The prompt drawn after the setup line was echoed and run
                # (the echo itself carries the marker, inside PS1).
                echoed = data.find("export PS2")
                if echoed != -1 and data.rfind(marker) > echoed:
                    return None
                real.sleep(0.01)
            return None

    st.time = _Time()
    initialize = st.SubprocessTerminal.initialize

    # Runs the real initialize with this thread's terminal noted, so sleep can watch its output.
    def _initialize(self):
        starting.terminal = self
        try:
            return initialize(self)
        finally:
            starting.terminal = None

    st.SubprocessTerminal.initialize = _initialize
