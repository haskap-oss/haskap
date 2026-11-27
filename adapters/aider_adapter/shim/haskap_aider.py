# adapters/aider_adapter/shim/haskap_aider.py
# Purpose: Runs Aider as its own `aider` command does (aider.main:main), with its arguments and
#   the task's own options for it, read from a JSON file (--haskap-options FILE: a list of
#   arguments) and put after them in its own process: the options (a test command, a lint
#   command) are never part of a command line Haskap's exec check reads as the launch's. Its
#   message, from a file (--message-file) so the task is on no command line either, ends as
#   its --message does: a message that is one of its commands switching its chat mode (/help,
#   /ask, /architect...) has answered when it switches, and that is the run's end (aider/main.py
#   catches its SwitchCoder after --message, not after --message-file).
# Used by: adapters/aider_adapter/runner.py (the launch it prepares), on the entry's own
#   venv/bin/python, started by Haskap's grant guard (injail/grant_run.py).
#
#   python grant_run.py haskap_aider [--haskap-options FILE] ARGS...

import json
import sys


def main() -> int:
    args = sys.argv[1:]
    extra: list[str] = []
    if args[:1] == ["--haskap-options"]:
        with open(args[1], encoding="utf-8") as f:
            extra = [str(a) for a in json.load(f)]
        args = args[2:]
    sys.argv = ["aider", *args, *extra]
    from aider.commands import SwitchCoder
    from aider.main import main as aider_main

    try:
        return aider_main() or 0
    except SwitchCoder:
        if "--message-file" not in args:
            raise
        return 0


if __name__ == "__main__":
    sys.exit(main())
