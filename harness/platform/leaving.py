# harness/platform/leaving.py
# Purpose: How a process of Haskap's ends while other threads of it still run. A Python program does not wait
#   for its daemon threads: Python 3.12 and 3.13 end each one at the moment it next wants to run Python, by
#   pthread_exit, which on Linux walks back through all that thread was in. Where that is Haskap's
#   Rust (a proxy's request, a page's request: Rust that has called Python), the walk cannot pass and
#   the whole process dies with SIGSEGV or SIGABRT in place of its own exit code.
#   So every program of Haskap's is run inside ``process()``, and when it is over all is done that Python does
#   first: its error or last words are printed, threads that are not daemons are waited for, what was asked for at
#   exit is done, and what was written is flushed. Then, where other threads are still there, the process ends at
#   once with the same exit code, and Python never begins to take itself apart under them. With none left
#   Python ends it as always. No other thread is touched.
#   Not so ended: a program that is not Haskap's own (a script, or ``python -c``, that imports Haskap and leaves a
#   proxy answering) and does not use process() or ended() itself. Nothing in Python tells its exit code.
#   macOS and Windows end a thread without walking back through it, and Python 3.14 lets it wait for good:
#   both need none of this.
# Used by: whatever starts a program: harness.cli, harness.host.forker, harness.entries.local_pins, harness.machines.vm_guest,
#   harness.runtime.app_install and login_start, harness.voice.install, harness.tool_search.install,
#   desktop/macos/runtime/launcher.py (Linux's desktop app too), desktop/windows/backend/entrypoint.py, scripts/;
#   tests/conftest.py; tests/platform/test_leaving.py.

from __future__ import annotations

import atexit
import os
import signal
import sys
import traceback

from harness.platform import native

NEEDED = sys.platform == "linux" and sys.version_info < (3, 14)


# Returns: The exit code Python gives a program that ended by ``error`` (None: it came to its end), or None for
#   Ctrl+C, where Python ends the process by that signal.
def code_of(error: BaseException | None) -> int | None:
    if error is None:
        return 0
    if isinstance(error, KeyboardInterrupt):
        return None
    code = error.code if isinstance(error, SystemExit) else 1
    if code is None:
        return 0
    if isinstance(code, int):
        # (One that no C long holds is -1.)
        return code & 0xFF if -(2**63) <= code < 2**63 else 0xFF
    return 1            # (its text is printed)


# Flushes what was written. Returns: Whether that went well; stdout's failure is told as Python tells it.
def _flush() -> bool:
    went = True
    for out in (sys.stdout, sys.stderr):
        try:
            if out is not None and not out.closed:
                out.flush()
        except BaseException as e:  # noqa: BLE001 - as Python does: it is told, and the process ends
            went = False
            if out is sys.stdout and sys.stderr is not None:
                said = "".join(traceback.format_exception_only(e))
                print(f"Exception ignored in: {out!r}\n{said}", end="", file=sys.stderr)
    return went


# Ends the process now: with ``code``, or (None) by Ctrl+C's signal.
def _leave(code: int | None) -> None:
    went = True
    try:
        went = _flush()
        if code is None:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.kill(os.getpid(), signal.SIGINT)
    finally:
        os._exit(128 + signal.SIGINT if code is None else code if went else 120)


# Has the process end by ``error``'s exit code as soon as Python has done the rest: the last thing a program does.
def ended(error: BaseException | None) -> None:
    if not NEEDED:
        return
    code, mine = code_of(error), os.getpid()

    # (Asked for last, so done first: it does the others itself, for nothing is done after it.)
    def leave() -> None:
        atexit.unregister(leave)
        if os.getpid() != mine or not native.loaded():
            return
        try:
            atexit._run_exitfuncs()
        finally:            # (Ctrl+C may come now too.)
            if len(os.listdir("/proc/self/task")) > 1:
                _leave(code)

    atexit.register(leave)


# Around a whole program: ``with leaving.process(): sys.exit(main())``.
class process:
    def __enter__(self) -> None:
        pass

    def __exit__(self, _kind, error, _trace) -> None:
        ended(error)
