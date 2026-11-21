# adapters/_shared/injail/grant_run.py
# Purpose: Runs a Python program's module as `python -m MODULE` would (or a script, as
#   `python SCRIPT.py`), with Haskap's grant guard
#   installed in its process first (grant_guard.py: the process non-dumpable, the variables
#   HASKAP_CLIENT_ONLY names read in-process only and kept from every program it starts, each
#   of those in a Landlock domain of its own), for an entry whose shim starts its program as
#   a process of its own (ShinkaEvolve's shinka_run, Pynguin, AI-Scientist-v3's pipeline).
#   ``--forked``: also confine a child it makes by fork alone (grant_guard.install(forked)).
# Used by: the shims of those entries, with the program's own Python:
#   python /…/injail/grant_run.py [--forked] MODULE|SCRIPT.py [ARGS...]
#   Standard library only.

import os
import runpy
import sys


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    import grant_guard

    args = sys.argv[1:]
    forked = args[:1] == ["--forked"]
    if forked:
        args = args[1:]
    if not args:
        raise SystemExit("usage: grant_run.py [--forked] MODULE [ARGS...]")
    grant_guard.install(forked=forked)
    sys.argv = [args[0], *args[1:]]
    if args[0].endswith(".py"):
        # A script, as `python SCRIPT`: its own folder first on the path.
        sys.path[:] = [os.path.dirname(os.path.abspath(args[0])),
                       *(p for p in sys.path if p != here)]
        runpy.run_path(args[0], run_name="__main__")
        return
    # As `python -m MODULE`: the working folder first on the path (not this folder).
    sys.path[:] = [os.getcwd(), *(p for p in sys.path if p != here)]
    runpy.run_module(args[0], run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
