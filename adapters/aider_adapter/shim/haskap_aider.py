# adapters/aider_adapter/shim/haskap_aider.py
# Purpose: Runs Aider as its own `aider` command does (aider.main:main), with its arguments and
#   the task's own options for it, read from a JSON file (--haskap-options FILE: a list of
#   arguments) and put after them in its own process: the options (a test command, a lint
#   command) are never part of a command line Haskap's exec check reads as the launch's. Its
#   message, from a file (--message-file) so the task is on no command line either, ends as
#   its --message does: a message that is one of its commands switching its chat mode (/help,
#   /ask, /architect...) has answered when it switches, and that is the run's end (aider/main.py
#   catches its SwitchCoder after --message, not after --message-file). In its terminal the task's
#   words, from a file (--haskap-first FILE), are the first line it reads, as if typed there: its
#   own --message would end after them. Its model searches the web and reads pages with Haskap's web
#   tools (haskap_web_asks.py).
# Used by: adapters/aider_adapter/runner.py (the launch it prepares), on the entry's own
#   venv/bin/python, started by Haskap's grant guard (injail/grant_run.py).
#
#   python grant_run.py haskap_aider [--haskap-options FILE] [--haskap-first FILE] ARGS...

import json
import sys


# Has its terminal read ``words`` first, then what the person types.
def first_words(words: str) -> None:
    from aider.io import InputOutput

    theirs = InputOutput.get_input

    def get_input(self, *args, **kw):
        InputOutput.get_input = theirs
        self.user_input(words)
        return words

    InputOutput.get_input = get_input


# Starts each command its terminal runs in a terminal of its own (aider/run_cmd.py: pexpect, which
# Haskap's grant guard does not see) in a Landlock domain of its own, as the guard starts every
# other program: it cannot read the grant in the environment of a process above it. (It closes every
# file of the new process first, so the domain is made in there, not before.)
def confine_commands() -> None:
    import functools

    import pexpect

    confine = sys.modules.get("confine")
    def confined():
        confine.restrict()
        confine.dumpable_again()

    if confine is not None and hasattr(pexpect, "spawn"):
        pexpect.spawn = functools.partial(pexpect.spawn, preexec_fn=confined)


def main() -> int:
    args = sys.argv[1:]
    extra: list[str] = []
    if args[:1] == ["--haskap-options"]:
        with open(args[1], encoding="utf-8") as f:
            extra = [str(a) for a in json.load(f)]
        args = args[2:]
    if args[:1] == ["--haskap-first"]:
        with open(args[1], encoding="utf-8") as f:
            first_words(f.read().strip())
        args = args[2:]
    if sys.stdin is not None and sys.stdin.isatty():
        confine_commands()
    sys.argv = ["aider", *args, *extra]
    import haskap_web_asks

    haskap_web_asks.install()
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
