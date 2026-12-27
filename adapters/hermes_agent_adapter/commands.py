# adapters/hermes_agent_adapter/commands.py
# Purpose: Hermes Agent's own commands (sessions, skills, memory, cron...), typed one after another by
#   the person in the run's terminal, once a "command:" line started it with one of them: most of them
#   answer and end at once, so the terminal stays open for the answer to be read and for the next
#   one. What a "command:" line may not say is not taken here either (choices.py).
# Used by: adapters/hermes_agent_adapter/runner.py (its terminal entry point), in the run's jail with
#   the system's python. Standard library only.
#
#   python3 -I commands.py "FIRST COMMAND" -- HERMES [ARG...]

from __future__ import annotations

import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "_shared" / "injail")]

import choices  # beside this file, which -I leaves off the path
import command_prompt

HELLO = ("Hermes Agent's own commands. For example: sessions list, chat --resume latest, skills list, "
         "memory status.\nhelp lists them all; exit closes the terminal.")


def main(argv: list[str]) -> int:
    command_prompt.prompt("hermes", argv[2:], hello=HELLO, first=shlex.split(argv[0]),
                          refused=choices.refused)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
