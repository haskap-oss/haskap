# adapters/_shared/injail/checked_powershell.py
# Purpose: Haskap's checked shell (checked_shell.py) for an agent whose shell on Windows is
#   PowerShell: the program it is given as that shell. The agent starts it as it starts
#   PowerShell (`-NoLogo -NoProfile -NonInteractive -Command <line>`); the line is shown to
#   Haskap's safety check first (risk_client.py), and an allowed one runs in Windows PowerShell
#   with the same options, without the agent's grant or a variable that changes what a program
#   loads (confine.py). Fails closed as the checked shell does: no answer, a refusal, or a start
#   with no one line to check runs nothing (exit 126).
# Used by: the powershell.exe adapters/_shared/host_agents.py writes (write_checked_powershell),
#   inside an entry's jail on Windows. Standard library only; imports nothing from Haskap but
#   what is beside it.

from __future__ import annotations

import ctypes
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import checked_shell
import confine
import risk_client

# The options a line may come after: none runs or loads anything.
PLAIN = ("-nologo", "-noprofile", "-noninteractive")


# The PowerShell an allowed line runs in when it is not Windows PowerShell: an agent's own, whose
#   shell on Windows is PowerShell 7 (GitHub Copilot CLI's pinned pwsh), set by the program
#   Haskap writes (host_agents.write_checked_powershell); "" for Windows PowerShell.
PROGRAM = ""


# Returns: The PowerShell an allowed line runs in: PROGRAM, or Windows PowerShell's program in the
#   system folder Windows names (not a variable, which a program could set).
def program() -> str:
    if PROGRAM:
        return PROGRAM
    buf = ctypes.create_unicode_buffer(512)
    ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
    return os.path.join(buf.value, "WindowsPowerShell", "v1.0", "powershell.exe")


# Returns: The one command line ``args`` runs (after PLAIN options and -Command), or None.
def command_line(args: list[str]) -> str | None:
    if len(args) < 2 or args[-2].lower() not in ("-command", "-c") \
            or any(a.lower() not in PLAIN for a in args[:-2]) or args[-1].strip() in ("", "-"):
        return None
    return args[-1]


# Returns: The status of running ``args``' line when it is allowed; checked_shell.REFUSED, saying
#   why on standard error, when it is not or there is none.
def main(args: list[str]) -> int:
    line = command_line(args)
    if line is None:
        sys.stderr.write("Haskap's checked shell runs only a command line given with -Command; "
                         "nothing was run.\n")
        return checked_shell.REFUSED
    allowed, reason = risk_client.ask(line, os.getcwd())
    if not allowed:
        sys.stderr.write("Haskap's safety check refused this command: "
                         f"{reason or 'no reason given'}\n")
        return checked_shell.REFUSED
    env = confine.without_loader_env(confine.without_client_only(os.environ))
    return checked_shell.run([program(), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
                              line], env)
