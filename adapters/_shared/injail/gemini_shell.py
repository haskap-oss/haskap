#!/usr/bin/python3 -I
# adapters/_shared/injail/gemini_shell.py
# Purpose: The `bash` an own run of Gemini CLI or of Qwen Code (made from it) finds on its PATH, and
#   the shell of GitHub Copilot CLI's terminal (host_agents.copilot_own_shell), so
#   every line it starts is checked, one that no hook of its sees too: the "!" lines a person types
#   in its terminal, a command's or a skill's own ("!{...}"), the project's and an extension's
#   hooks.
#   * Haskap's own hook (KNOWN: {"lines": [line]}, written before the run and sealed) is run as it
#     is;
#   * a line it wraps (WRAPPED: the fixed text it puts round a command to learn the folder or the
#     background programs it leaves) is checked by the command inside, any other as it is. One its
#     hook had checked already is allowed at once (harness.entries.risk_service, "again");
#   * a use of the shell that gives no command line (a file, an interactive shell) runs nothing
#     (checked_shell.py says why).
#   It then runs in Haskap's tool shell (injail/tool_shell.py): without the run's grants, in a
#   Landlock domain of its own. No answer, no run.
#   KNOWN's "starts": its tree is marked for the exec check (injail/checked_server.py), which then
#   lets the line it allowed start.
# Used by: adapters/_shared/gemini_family.py (write_programs), host_agents.py. Standard library only, run with
#   the system python and -I.
#
#   python3 -I gemini_shell.py INJAIL KNOWN BASH-ARGUMENTS...

import json
import os
import re
import sys

# The status a refused line exits with (a shell's "found but cannot run").
REFUSED = 126
_FILE = r"(?:'[^']*'|\"[^\"$`\\]*\"|[A-Za-z0-9_./-]+)"
WRAPPED = (
    # Qwen Code's terminal (packages/cli/src/ui/hooks/shellCommandProcessor.ts).
    re.compile(rf"\{{ (?P<c>.*?);?\n\}}; __code=\$\?; pwd > {_FILE}; exit \$__code", re.DOTALL),
    # Gemini CLI's terminal (packages/cli/src/ui/hooks/useExecutionLifecycle.ts).
    re.compile(rf"\{{\n(?P<c>.*)\n\}}\n__code=\$\?; pwd > {_FILE}; exit \$__code", re.DOTALL),
    # Gemini CLI's shell tool (packages/core/src/tools/shell.ts, wrapCommandForBackgroundPIDs).
    re.compile(rf"_bgpids_file={_FILE}\n\(\n  trap 'jobs -p > \"\$_bgpids_file\"' EXIT\n"
               r"(?P<c>.*)\n\)\n__code=\$\?\nexit \$__code", re.DOTALL),
)
# What Gemini CLI sets first in a bash it starts (shellExecutionService.ts, BASH_SHOPT_GUARD).
GUARD = re.compile(r"shopt -u [a-z ]+; ")


# Returns: The command inside a line of the agent's shell; the line itself when it wraps none.
def inner(line):
    bare = GUARD.sub("", line, count=1) if GUARD.match(line) else line
    for form in WRAPPED:
        m = form.fullmatch(bare)
        if m:
            return m.group("c")
    return bare


# Returns: (whether the safety check allows ``command``, why not), from what it allowed a moment
#   ago where that is the same command.
#   ``starts``: the exec check checks the programs this one starts, and lets this line's own start
#   by (the same service).
def ask(command, starts=False):
    import unix_client

    where = os.environ.get("HASKAP_RISK_SOCKET", "")
    if not where:
        return False, "Haskap's safety check is not reachable from this sandbox."
    try:
        with unix_client.connect(where, 90.0) as s:
            s.sendall(json.dumps({"command": command, "cwd": os.getcwd(),
                                  "again": True, "starts": starts}).encode() + b"\n")
            data = b""
            while b"\n" not in data and len(data) < 65536:
                got = s.recv(4096)
                if not got:
                    break
                data += got
        answer = json.loads(data.split(b"\n", 1)[0] or b"{}")
    except (OSError, ValueError) as exc:
        return False, f"Haskap's safety check did not answer ({type(exc).__name__})."
    if not isinstance(answer, dict) or answer.get("allowed") is not True:
        return False, str(answer.get("reason") or "") if isinstance(answer, dict) else ""
    return True, ""


def main(argv):
    injail, known, given = argv[0], argv[1], argv[2:]
    sys.path.insert(0, injail)
    import checked_shell
    import confine

    at = checked_shell.line_at(given)
    if at is None:
        return checked_shell.main(given)
    with open(known, encoding="utf-8") as f:
        settings = json.load(f)
    lines = settings["lines"]
    if given[at] not in lines or given[at + 1:]:
        command = inner(given[at]) if not given[at + 1:] else \
            checked_shell.asked_line(given, at)
        ok, why = ask(command, settings.get("starts") is True)
        if not ok:
            sys.stderr.write(f"Haskap's safety check refused this command: "
                             f"{why or 'no reason given'}\n")
            return REFUSED
    os.execve("/usr/bin/python3", ["/usr/bin/python3", "-I", os.path.join(injail, "tool_shell.py"),
                                   "-c", *given[at:]], confine.without_loader_env(os.environ))
    return REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
