#!/usr/bin/python3
# adapters/_shared/injail/command_prompt.py
# Purpose: A prompt for a project whose own program is a command line of many commands rather
#   than one screen: the person types its commands one after another in the run's terminal
#   (adapters/_shared/terminal.py), with a history, and each runs as the project's program with
#   those arguments (so a command that opens a screen of its own does). It runs nothing else: a
#   line is split into words as a shell would, and no shell reads it. `help` asks the program for
#   its help, `exit` leaves.
# Used by: adapters/bernstein_adapter/shim/haskap_bernstein_run.py;
#   adapters/ralph_orchestrator_adapter/runner.py; adapters/gascity_adapter/shim (their terminal
#   entry points); adapters/hermes_agent_adapter/commands.py; adapters/qwen_code_adapter/commands.py;
#   run in the jail by the system's python or the entry's own. Standard library only.
#
#   command_prompt.py --name NAME [--hello TEXT] [--first "ARGS"] [--done FILE] -- PROGRAM [ARG...]

from __future__ import annotations

import argparse
import contextlib
import json
import shlex
import subprocess
import sys

try:
    import termios
except ImportError:  # Windows, where no terminal entry point opens.
    termios = None


# Runs ``argv`` in this terminal and gives the terminal back as it was.
# Returns: its exit status.
def run(argv: list[str], env: dict | None = None) -> int:
    was = None
    if termios is not None:
        with contextlib.suppress(termios.error, OSError, ValueError):
            was = termios.tcgetattr(sys.stdin.fileno())
    try:
        proc = subprocess.Popen(argv, env=env)
        while True:
            try:
                return proc.wait()
            except KeyboardInterrupt:
                pass        # The program's own to answer: it was sent to it too.
    except OSError as exc:
        print(f"it could not be started: {exc}")
        return 127
    finally:
        if was is not None:
            with contextlib.suppress(termios.error, OSError, ValueError):
                termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, was)


# Returns: The next command's words, as the person typed them, or None when they leave.
#   ``name``: the program's own name, which they may type first or leave out.
def typed(name: str) -> list[str] | None:
    while True:
        try:
            line = input(f"{name}> ").strip()
        except EOFError:
            return None
        except KeyboardInterrupt:
            print()
            continue
        try:
            words = shlex.split(line)
        except ValueError as exc:
            print(f"not read: {exc}")
            continue
        if words == [name]:
            return []           # The program as it is started with nothing after its name.
        words = words[1:] if words[:1] == [name] else words
        if words[:1] in (["exit"], ["quit"]):
            return None
        if words:
            return ["--help"] if words == ["help"] else words


# Prompts until the person leaves; ``first``: a command run before the first prompt; ``refused``:
#   given a command's words, why it is not run here ("" when it is); ``change``: given them, the
#   words the program is given instead; ``env``: its environment, or, given them, that.
# Returns: The commands run, [{"command", "status"}].
def prompt(name: str, program: list[str], *, hello: str = "", first: list[str] | None = None,
           refused=None, env=None, change=None) -> list[dict]:
    with contextlib.suppress(ImportError):
        import readline  # noqa: F401 - line editing and the session's history

    if hello:
        print(hello + "\n")
    ran: list[dict] = []
    words = list(first or []) or typed(name)
    while words is not None:
        why = refused(words) if refused is not None else ""
        if why:
            print(why)
        else:
            given = change(words) if change is not None else words
            ran.append({"command": shlex.join(words),
                        "status": run([*program, *given], env(words) if callable(env) else env)})
        words = typed(name)
    return ran


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--hello", default="")
    ap.add_argument("--first", default="")
    ap.add_argument("--done", default="")
    ap.add_argument("program", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    program = args.program[1:] if args.program[:1] == ["--"] else args.program
    ran = prompt(args.name, program, hello=args.hello, first=shlex.split(args.first))
    if args.done:
        with open(args.done, "w", encoding="utf-8") as f:
            json.dump(ran, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
