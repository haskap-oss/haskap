# adapters/_shared/injail/windows_argv.py
# Purpose: Starts one program with its arguments exactly as given, for a hook PowerShell runs on
#   Windows (claude_settings.windows_hook). Windows PowerShell 5.1 (and PowerShell 7 before 7.3)
#   hands a program's arguments on as one command line without escaping the double quotes inside
#   them, so an argument holding one (a hook's own shell line: `sh -c 'A="x y"'`), an empty one,
#   or one ending in a backslash after a space reaches the program split or changed. Such a hook
#   comes here instead: its program and its other arguments as they are, each argument
#   PowerShell would change given as one word it passes unchanged ("~" and the argument's UTF-8 in
#   URL-safe base64), the places of those words named first. Python starts the program with them
#   all, quoted as Windows' programs read them back. The hook's input reaches it byte for byte
#   (it inherits this process's standard input, output and error), and its exit status is this
#   one's.
#   Usage: windows_argv.py PLACES PROGRAM [ARG...] (PLACES: the comma-separated places, counted
#   from 0 at PROGRAM, of the words to decode).
# Used by: the hooks adapters/_shared/injail/claude_settings.windows_hook gives (a project's own
#   Claude Code hooks, a plugin's: harness.entries.packs.checked_hooks_of). Standard library only.

from __future__ import annotations

import base64
import subprocess
import sys


# Returns: The word ``arg`` stands for in a hook's arguments: its text, as given.
def encode(arg: str) -> str:
    return "~" + base64.urlsafe_b64encode(arg.encode("utf-8")).decode("ascii")


# Returns: The program and arguments ``argv`` (PLACES first) stand for, each word at PLACES
#   decoded. Errors: ValueError when PLACES or a word there is not one this file writes.
def decode(argv: list[str]) -> list[str]:
    if len(argv) < 2:
        raise ValueError("no program to start")
    command = list(argv[1:])
    for place in (int(p) for p in argv[0].split(",")):
        if not 0 <= place < len(command) or not command[place].startswith("~"):
            raise ValueError(f"no encoded word at place {place}")
        command[place] = base64.urlsafe_b64decode(command[place][1:].encode("ascii")).decode(
            "utf-8")
    return command


# Starts the program ``argv`` names (PLACES first) and waits for it.
# Returns: Its exit status (2 when it could not be started, as a hook that failed).
def main(argv: list[str]) -> int:
    try:
        command = decode(argv)
    except ValueError as e:
        sys.stderr.write(f"windows_argv: {e} (usage: windows_argv.py PLACES PROGRAM [ARG...])\n")
        return 2
    try:
        return subprocess.run(command, check=False).returncode
    except OSError as e:
        sys.stderr.write(f"windows_argv: could not start {command[0]}: {e}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
