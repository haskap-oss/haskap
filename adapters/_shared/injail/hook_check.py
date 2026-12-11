#!/usr/bin/python3 -I
# adapters/_shared/injail/hook_check.py
# Purpose: Runs one command hook of a skill pack's Claude Code plugin (harness.entries.packs
#   .checked_hooks: `hook_check.py <this folder> -- <the hook's command>`) under Haskap's
#   command check: before the hook's command runs, asks Haskap's safety check (risk_client,
#   on the run's risk socket) about the command line as it will run (${CLAUDE_PLUGIN_ROOT}
#   filled in), then runs it unchanged with /bin/sh, given exactly what Claude Code gives the
#   hook (its JSON on stdin, its variables), its output and exit status passed back. A
#   command the check refuses does not run: the hook exits 2 with the reason (for a
#   PreToolUse hook Claude Code then blocks the tool call, as a refusal of the hook's own
#   would). The same command line, once allowed, is not asked about again in this session
#   (a mark in the jail's TMPDIR, named by its digest): a plugin's hooks run their pinned
#   scripts on every tool call.
# Used by: adapters/claude_code_adapter/runner.py (the hooks.json of each pack plugin's
#   folder). Standard library only, run with the system python and -I.
#   Its native form, haskap-helper (native/helpers/src/hook_check.rs), does exactly what this does and is started in
#   its place where it is built (injail/helper_bin.py): this script is the reference, and a
#   change here is a change there too (tests/entries/test_native_helpers.py compares them;
#   the binary runs this script instead while they differ).

import hashlib
import os
import sys


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] != "--":
        sys.stderr.write("hook_check: usage: hook_check.py <folder> -- <command>\n")
        return 2
    sys.path.insert(0, argv[0])
    command = argv[2]
    root = os.environ.get("CLAUDE_PLUGIN_ROOT", "")
    shown = command.replace("${CLAUDE_PLUGIN_ROOT:-.}", root or ".") \
        .replace("${CLAUDE_PLUGIN_ROOT}", root)
    marks = os.path.join(os.environ.get("TMPDIR") or "/tmp", "haskap-hook-checks")
    mark = os.path.join(marks, hashlib.sha256(shown.encode()).hexdigest())
    if not os.path.isfile(mark):
        try:
            from risk_client import ask

            allowed, reason = ask(shown, os.getcwd())
        except Exception as exc:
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
    os.execv("/bin/sh", ["/bin/sh", "-c", command])
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
