# adapters/mini_swe_agent_adapter/shim/haskap_mswea_run.py
# Purpose: Runs a module of mini-swe-agent (its first argument, as python -m runs it) with the
#   rest of its arguments, on Windows with prompt_toolkit doing what it does on Linux and macOS
#   for a process with no terminal. mini-swe-agent makes its prompt sessions when it is
#   imported (minisweagent.agents.utils.prompt_user), and prompt_toolkit's Windows output and
#   input need a console, which a program in Haskap's jail has not (NoConsoleScreenBufferError,
#   and nothing runs). On Linux and macOS it writes plain text to an output that is no terminal
#   and reads an input that is none as it is; here such an output is the same plain text, and
#   such an input gives end of input to a prompt (prompt_toolkit's DummyInput: the run never
#   prompts, with -y and --exit-immediately). With a console (its inspector, in ttyd's
#   terminal) nothing changes. On every platform, a run that worked in the person's Modal account
#   (haskap_mswea_modal) has its work brought back and its sandbox ended when it is over, however
#   it ended.
# Used by: adapters/mini_swe_agent_adapter/runner.py on Windows, and for a run in a Modal sandbox
#   (python -m haskap_mswea_run minisweagent.run.mini ARGS...). Runs under the entry's own
#   Python; imports prompt_toolkit only.

from __future__ import annotations

import runpy
import signal
import sys


def _no_console(stream) -> bool:
    try:
        return stream is not None and not stream.isatty()
    except (AttributeError, ValueError):
        return True


def without_a_console() -> None:
    import prompt_toolkit.input as pt_input
    import prompt_toolkit.output as pt_output
    import prompt_toolkit.shortcuts.utils as pt_utils
    from prompt_toolkit.input import defaults as input_defaults
    from prompt_toolkit.input.base import DummyInput
    from prompt_toolkit.output import defaults as output_defaults
    from prompt_toolkit.output.plain_text import PlainTextOutput

    make_output = output_defaults.create_output
    make_input = input_defaults.create_input

    def create_output(stdout=None, always_prefer_tty: bool = False):
        if stdout is None and all(_no_console(s) for s in (sys.stdout, sys.stderr)):
            return PlainTextOutput(sys.stdout)
        return make_output(stdout, always_prefer_tty)

    def create_input(stdin=None, always_prefer_tty: bool = False):
        if stdin is None and _no_console(sys.stdin):
            return DummyInput()
        return make_input(stdin, always_prefer_tty)

    output_defaults.create_output = pt_output.create_output = create_output
    pt_utils.create_output = create_output
    input_defaults.create_input = pt_input.create_input = create_input


# A stop (SIGTERM) ends the program as leaving it does, so what follows it still runs.
def _stopped(*_) -> None:
    raise SystemExit(143)


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("usage: haskap_mswea_run MODULE [ARGS...]")
    if sys.platform == "win32":
        without_a_console()
    module = sys.argv[1]
    sys.argv = [module, *sys.argv[2:]]
    signal.signal(signal.SIGTERM, _stopped)
    try:
        runpy.run_module(module, run_name="__main__", alter_sys=True)
    finally:
        if "haskap_mswea_modal" in sys.modules:
            sys.modules["haskap_mswea_modal"].finish()


if __name__ == "__main__":
    main()
