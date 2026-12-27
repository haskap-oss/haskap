# adapters/bernstein_adapter/shim/sitecustomize.py
# Purpose: On Windows, closes each Python process of Bernstein's jail that holds the run's grant
#   (HASKAP_HOST_GRANT, which Bernstein passes on to its agents: haskap_bernstein_compete.py
#   _windows_grant) to the jail's other programs before anything of it runs, so none can read
#   the grant from its memory: Bernstein's workers (python -m bernstein.core.orchestration.worker,
#   one per agent, each holding its agent's environment), which a Windows process of the same
#   AppContainer could otherwise read. Bernstein watches its workers by their ids (whether one
#   runs, its exit status, ending it), so they stay observable to the jail, never readable
#   (confine.protect_process ``observable``). When Windows refuses, the process ends at once:
#   nothing holding the grant runs open to the jail.
# Used by: Python, as the jail's own sitecustomize (harness/platform/windows/windows_python) runs the next
#   one on its path: this folder is on Bernstein's PYTHONPATH (adapters/bernstein_adapter/
#   runner.py), which Bernstein passes on to its workers.
#   Where HASKAP_BERNSTEIN_AGENTS is set (its whole orchestration, on Linux: `bernstein run` and
#   each of its own processes), it installs what holds for every program they start
#   (haskap_bernstein_guard.py). Elsewhere it does nothing.

import os
import sys

if sys.platform == "win32" and os.environ.get("HASKAP_HOST_GRANT"):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), "_shared", "injail"))
    try:
        import confine
    finally:
        del sys.path[0]
    if not confine.protect_process(observable=True):
        sys.stderr.write("Haskap could not close this Bernstein process, which holds the run's "
                         "grant, to the other programs of its jail; it is not run.\n")
        os._exit(65)
elif os.environ.get("HASKAP_BERNSTEIN_AGENTS"):
    sys.path.append(os.environ.get("HASKAP_INJAIL", ""))
    try:
        import haskap_bernstein_guard

        haskap_bernstein_guard.install()
    except BaseException as exc:  # noqa: BLE001 - whatever stopped it
        # (Python goes on after an error here: this process would start programs unchecked.)
        sys.stderr.write(f"Haskap could not guard this Bernstein process: {exc!r}\n")
        os._exit(65)
