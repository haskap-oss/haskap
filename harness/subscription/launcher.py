# harness/subscription/launcher.py
# Purpose: Starts the Codex and Kimi Code CLI sandboxes from one long-lived thread, so
#   ``--die-with-parent`` ties each one to this process, not to the thread that asked.
# Used by: harness.subscription.codex_runtime, harness.subscription.kimi_server.
# These runtimes are started in bwrap with ``--die-with-parent``. The death
# signal (``PR_SET_PDEATHSIG``) fires when the thread that started it ends,
# not the process. Many starting threads end soon after: the UI's request
# threads, and a sandboxed run's broker turn threads, from which Codex and the
# Kimi Code CLI are started again mid-session (search withdrawn, a new grant).
# ``spawn`` hands the ``Popen`` to a launcher thread that never ends, so the
# sandbox ends with this process (or its own ``close``), never with a turn.

from __future__ import annotations

import queue
import subprocess
import threading

from harness.runtime.run_env import subprocess_env

_lock = threading.Lock()
# [thread, job queue] of the running launcher; empty until the first spawn.
_launcher: list = []


# Runs ``subprocess.Popen(argv, **kw)`` on the launcher thread and waits for it.
# Inputs: base_env is the environment to strip (None: this process's); grant
#   names the credentials this one process may have (run_env.subprocess_env).
#   The environment is built with ``harness_tools=False``, credentials stripped.
# Returns: The started ``Popen``.
# Errors: Re-raises here whatever ``Popen`` or ``subprocess_env`` raised on the
#   launcher thread.
# Side effects: Starts the daemon launcher thread on first use, or again if it died.
#   Starts the process.
def spawn(argv: list[str], *, base_env: dict[str, str] | None,
          grant: dict[str, str] | None = None, **kw) -> subprocess.Popen:
    with _lock:
        if not _launcher or not _launcher[0].is_alive():
            jobs: queue.Queue = queue.Queue()

            # The launcher thread's loop: starts each queued process and hands
            # back the Popen or the exception; never returns.
            def run() -> None:
                while True:
                    args, (base, granted), kwargs, box, done = jobs.get()
                    try:
                        box.append(subprocess.Popen(args, env=subprocess_env(
                            base, harness_tools=False, grant=granted), **kwargs))
                    except BaseException as exc:  # noqa: BLE001 - handed back to the caller
                        box.append(exc)
                    done.set()

            t = threading.Thread(target=run, daemon=True, name="runtime-launcher")
            t.start()
            _launcher[:] = [t, jobs]
        jobs = _launcher[1]
    box: list = []
    done = threading.Event()
    jobs.put((argv, (base_env, grant), kw, box, done))
    done.wait()
    if isinstance(box[0], BaseException):
        raise box[0]
    return box[0]
