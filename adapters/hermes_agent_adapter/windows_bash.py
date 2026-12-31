# adapters/hermes_agent_adapter/windows_bash.py
# Purpose: The bash Hermes Agent runs its commands with on Windows (HERMES_GIT_BASH_PATH, its
#   documented override). Upstream uses Git for Windows' bash, whose MSYS runtime keeps its
#   shared memory and pipes in machine-wide places an AppContainer may not open, so it cannot
#   start in the jail. Here each command line runs in the pinned BusyBox's bash instead, a plain
#   Windows program, as Hermes gives it but for what that bash says differently (to_busybox):
#   * the fixed lines of Hermes' own wrapper (tools/environments/base_session_env.py: its
#     snapshot of the shell's variables and aliases, its reading of a pipeline's statuses), in
#     the words BusyBox's bash has for them;
#   * a path as Git for Windows writes it (/c/Users/x, /cygdrive/c/x, /mnt/c/x), which Hermes
#     writes too: C:/Users/x, where that names something there.
#   A command of the model's that uses bash's own arrays or process substitution is refused by
#   that bash, saying so, as in every agent's jail on Windows.
#   The command gets none of the run's grants (tool_shell.command_env, and every other variable
#   holding one: HOLDS), and this process, which held them, is closed to the jail's other
#   programs first (confine.protect_process): nothing runs when it cannot be.
# Used by: adapters/hermes_agent_adapter/runner.py (windows_bash: the bash.exe it writes runs
#   main here), tests/platform/windows/test_hermes_windows_bash.py. Standard library only; run with -I,
#   with adapters/_shared/injail on its sys.path.

from __future__ import annotations

import os
import re
import subprocess
import sys

# Hermes' wrapper's fixed pieces and what says the same in BusyBox's bash:
#   the names of the exported variables starting with a prefix (${!PREFIX*});
_PREFIXED = re.compile(r"\$\{!([A-Za-z_][A-Za-z0-9_]*)\*\}")
_NAMES = r"$(export -p | sed -n 's/^export \({0}[A-Za-z0-9_]*\).*/\1/p')"
#   the functions a profile defined (there is none: no profile is read);
_FUNCTIONS = "__hermes_fns=$(declare -F | awk '{print $3}' | grep -vE '^_[^_]') || true\n"
#   the aliases, as lines that define them again;
_ALIASES = 'alias -p >> "$__hermes_snap_tmp"\n'
_ALIASES_SH = "alias | sed 's/^/alias /' >> \"$__hermes_snap_tmp\"\n"
#   an option BusyBox's bash always has on;
_EXPAND = "echo 'shopt -s expand_aliases' >> \"$__hermes_snap_tmp\"\n"
#   each status of the last pipeline (which it does not keep: Hermes then adds no note on them).
_STATUSES = '__hermes_rc=$? __hermes_ps=("${PIPESTATUS[@]}"); (exit $__hermes_rc) && :'
_STATUSES_SH = "__hermes_rc=$?; (exit $__hermes_rc) && :"
_STATUSES_READ = "${__hermes_ps[*]-}"
# `builtin NAME ...`, which runs the shell's own command of that name.
_BUILTIN = "builtin() { \"$@\"; }\n"
# A path as Git for Windows writes it, where one can start; its drive, and what follows.
_DRIVE_PATH = re.compile(r"(?<![\w./:~$}\\%@+-])/(?:(?:cygdrive|mnt)/)?([A-Za-z])/(?=[^\s/])")
# The first folder or file of such a path, in quotes (its spaces its own) or bare.
_IN_QUOTES, _BARE = re.compile(r"[^/'\"\n]+"), re.compile(r"(?:\\.|[^/\s'\"\;|&<>()$`*?])+")
# The grants of Haskap's services, whatever variable holds one (its search address among them).
HOLDS = re.compile(r"hx-[A-Za-z0-9_-]{32}")


# Returns: Whether ``path`` names something there (one this process may not look at does).
def _there(path: str) -> bool:
    try:
        os.lstat(path)
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False
    return True


# Returns: ``text`` with each path Git for Windows' way that names something there as Windows
#   names it ("/" kept: BusyBox takes both). Anything else (a sed script /c/d, an address) stays.
def drive_paths(text: str, there=_there) -> str:
    def one(m: re.Match) -> str:
        drive, rest = f"{m.group(1).upper()}:/", text[m.end():m.end() + 300]
        firsts = {x.group() for x in (_IN_QUOTES.match(rest), _BARE.match(rest)) if x}
        firsts |= {re.sub(r"\\(.)", r"\1", f) for f in firsts}
        return drive if any(there(drive + f) for f in firsts) else m.group()

    return _DRIVE_PATH.sub(one, text)


# Returns: Hermes' command line ``text`` for BusyBox's bash (see the header).
def to_busybox(text: str, there=_there) -> str:
    text = text.replace(_FUNCTIONS, "__hermes_fns=\n").replace(_ALIASES, _ALIASES_SH)
    text = text.replace(_EXPAND, "").replace(_STATUSES, _STATUSES_SH)
    text = text.replace(_STATUSES_READ, "")
    text = _PREFIXED.sub(lambda m: _NAMES.replace("{0}", m.group(1)), text)
    return _BUILTIN + drive_paths(text, there)


# Returns: Where in ``args`` (a bash's arguments) the command line of its -c is, however its
#   options are written (-c, -l -c, -lic); None when it runs a script file or no line.
def line_at(args: list[str]) -> int | None:
    for i, a in enumerate(args):
        if a in ("--login", "--noprofile", "--norc"):
            continue
        if not re.fullmatch(r"-[lic]+", a):
            return None
        if "c" in a:
            return i + 1 if i + 1 < len(args) else None
    return None


# Runs BusyBox's bash (the program ``busybox``) as a bash given ``args``: the line of -c for it
#   (to_busybox; no profile is read, as there is none in the jail), else the arguments as given.
# Returns: Its status; 65 when this process could not be closed first.
def main(args: list[str], busybox: str) -> int:
    import confine
    import tool_shell

    if not confine.protect_process():
        sys.stderr.write("Haskap could not close this shell to the sandbox's other programs; "
                         "nothing was run.\n")
        return 65
    env = {k: v for k, v in tool_shell.command_env().items() if not HOLDS.search(v)}
    if own := os.environ.get("HASKAP_PROJECT_EXTRAS"):
        # What its agent installed with pip for this project, after all else.
        for name, part in (("PATH", "bin"), ("PYTHONPATH", "site-packages")):
            env[name] = os.pathsep.join([*(p for p in (env.get(name),) if p), os.path.join(own, part)])
    at = line_at(args)
    if at is not None:
        args = ["-c", to_busybox(args[at]), *args[at + 1:]]
    try:
        return subprocess.call([busybox, "bash", *args], env=env)
    except OSError as exc:
        sys.stderr.write(f"Haskap could not start Hermes Agent's shell: {exc}\n")
        return 127
