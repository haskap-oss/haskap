# adapters/_shared/injail/grant_run.py
# Purpose: Runs a Python program's module as `python -m MODULE` would (or a script, as
#   `python SCRIPT.py`), with Haskap's grant guard
#   installed in its process first (grant_guard.py: the process non-dumpable, the variables
#   HASKAP_CLIENT_ONLY names read in-process only and kept from every program it starts, each
#   of those in a Landlock domain of its own), for an entry whose shim starts its program as
#   a process of its own (ShinkaEvolve's shinka_run, Pynguin, AI-Scientist-v3's pipeline).
#   ``--forked``: also confine a child it makes by fork alone (grant_guard.install(forked)).
#   ``--checked-shell SHELL`` (with ``--unchecked-shell-from MODULE``, repeated): every command
#   line the program runs through asyncio.create_subprocess_shell runs through SHELL (Haskap's
#   checked shell: `SHELL -c LINE`, checked before it runs) instead of /bin/sh, but those of
#   the modules named (grant_guard.check_shell_lines): an interactive Kimi CLI's shell mode,
#   whose lines have no hook (adapters/_shared/host_agents.py).
#   ``--hand-on MODULE=SCRIPT`` (repeated, first): a worker the program starts as `python -m
#   MODULE` runs as `python grant_run.py SCRIPT`, under the same guard and given the grant
#   (grant_guard.hand_on): Kimi CLI's web server's session workers.
# Used by: the shims of those entries, with the program's own Python:
#   python /…/injail/grant_run.py [--hand-on MODULE=SCRIPT]... [--forked] [--checked-shell SHELL
#     [--unchecked-shell-from MODULE]...] MODULE|SCRIPT.py [ARGS...]
#   Standard library only.

import os
import runpy
import sys


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    # The path as Python made it for this script, less the script's own folder (its first
    # entry), which the program never sees as its own (it may be on PYTHONPATH as well).
    given = sys.path[1:]
    sys.path.insert(0, here)
    import grant_guard

    args = sys.argv[1:]
    workers = {}
    while args[:1] == ["--hand-on"] and len(args) > 1 and "=" in args[1]:
        module, _, script = args[1].partition("=")
        workers[module] = script
        args = args[2:]
    forked = args[:1] == ["--forked"]
    if forked:
        args = args[1:]
    checked, exempt = "", []
    if args[:1] == ["--checked-shell"] and len(args) > 1:
        checked, args = args[1], args[2:]
        while args[:1] == ["--unchecked-shell-from"] and len(args) > 1:
            exempt.append(args[1])
            args = args[2:]
    if not args or args[0].startswith("--"):
        raise SystemExit("usage: grant_run.py [--forked] [--checked-shell SHELL "
                         "[--unchecked-shell-from MODULE]...] MODULE [ARGS...]")
    grant_guard.install(forked=forked)
    if workers:
        grant_guard.hand_on(workers)
    if checked:
        grant_guard.check_shell_lines(checked, tuple(exempt))
    sys.argv = [args[0], *args[1:]]
    if (os.sep in args[0] or (os.altsep or os.sep) in args[0]) and os.path.isfile(args[0]):
        # A script, as `python SCRIPT`: its own folder first on the path.
        sys.path[:] = [os.path.dirname(os.path.abspath(args[0])), *given]
        runpy.run_path(args[0], run_name="__main__")
        return
    # As `python -m MODULE`: the working folder first on the path (not this folder).
    sys.path[:] = [os.getcwd(), *given]
    runpy.run_module(args[0], run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
