# adapters/_shared/injail/windows_hook_check.py
# Purpose: hook_check.py's Windows form: runs one command hook of a skill pack's Claude Code
#   plugin (harness.entries.packs.checked_hooks_of on Windows, the line PowerShell runs:
#   `<python> -I windows_hook_check.py <this folder> <busybox> -- <the hook's command>`) under
#   Haskap's command check, as hook_check.py does on Linux and macOS: before the hook's command
#   runs, asks Haskap's safety check (risk_client, on the run's risk socket) about the command
#   line as it will run (${CLAUDE_PLUGIN_ROOT} filled in); a command it refuses does not run (the
#   hook exits 2 with the reason, so Claude Code blocks a PreToolUse hook's tool call); one
#   allowed is not asked about again in this session (a mark in the jail's TMPDIR, named by its
#   digest). It then runs the command unchanged in the pinned BusyBox's sh (``<busybox>``, the
#   POSIX shell a plugin's hook lines are written for, `bash "${CLAUDE_PLUGIN_ROOT}/hooks/x.sh"`
#   among them: BusyBox's own bash applet), given exactly what Claude Code gives the hook (its
#   JSON on stdin, its variables), started and waited for (Windows has no exec), its output and
#   exit status passed back.
# Used by: adapters/claude_code_adapter/runner.py on Windows (the hooks.json of each pack plugin's
#   folder, adapters/_shared/skills.checked_hooks_folder). Standard library only, run with
#   Haskap's own interpreter and -I; imports nothing from Haskap but risk_client beside it.
#   hook_check.py is the reference for the check: a change to it is a change here too.

import hashlib
import os
import subprocess
import sys


# Returns: The hook's exit status (2 when the check refuses it or nothing can decide).
def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[2] != "--":
        sys.stderr.write("windows_hook_check: usage: windows_hook_check.py <folder> <busybox> "
                         "-- <command>\n")
        return 2
    sys.path.insert(0, argv[0])
    busybox, command = argv[1], argv[3]
    root = os.environ.get("CLAUDE_PLUGIN_ROOT", "")
    shown = command.replace("${CLAUDE_PLUGIN_ROOT:-.}", root or ".") \
        .replace("${CLAUDE_PLUGIN_ROOT}", root)
    marks = os.path.join(os.environ.get("TMPDIR") or os.environ.get("TEMP") or ".",
                         "haskap-hook-checks")
    mark = os.path.join(marks, hashlib.sha256(shown.encode()).hexdigest())
    if not os.path.isfile(mark):
        try:
            from risk_client import ask

            allowed, reason = ask(shown, os.getcwd())
        except Exception as exc:  # noqa: BLE001 (any failure to ask refuses: fails closed)
            allowed, reason = False, f"it could not decide ({type(exc).__name__})"
        if not allowed:
            sys.stderr.write(f"Haskap's safety check did not allow this plugin hook: "
                             f"{reason}\n")
            return 2
        try:
            os.makedirs(marks, mode=0o700, exist_ok=True)
            os.close(os.open(mark, os.O_WRONLY | os.O_CREAT, 0o600))
        except OSError:
            pass
    if not os.path.isfile(busybox):
        sys.stderr.write("windows_hook_check: BusyBox, the shell a plugin hook runs in on "
                         "Windows, is not installed (.\\setup.ps1 install busybox)\n")
        return 2
    sys.stdout.flush()
    # Its stdin, stdout and stderr are the hook's own, passed on as they are.
    return subprocess.run([busybox, "sh", "-c", command], check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
