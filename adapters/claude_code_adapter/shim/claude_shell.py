#!/usr/bin/python3 -I
# adapters/claude_code_adapter/shim/claude_shell.py
# Purpose: What every shell line Claude Code starts in one of its own runs goes through (its
#   CLAUDE_CODE_SHELL_PREFIX), so a line that no PreToolUse hook sees is checked too: a skill's or
#   a command's own "!" lines, the "!" lines a person types in its terminal, what a plugin starts.
#   * a line of its shell (the snapshot of the shell, `eval '<the command>'`, the folder after)
#     is checked by the command inside it (risk_client: the run's safety check). One its hook had
#     checked already is allowed at once (``again``: harness.entries.risk_service keeps what it
#     allowed, for one use);
#   * a hook's or a tool server's line is run as it is when it is one Haskap gave, or starts one of
#     Haskap's programs that check what they are given (``trusted``: {"lines": [[word, ...]],
#     "programs": [path]}, written before the run and sealed), else checked whole.
#   It then runs in Haskap's tool shell (injail/tool_shell.py): without the run's grant, in a
#   Landlock domain of its own. No answer, no run.
# Used by: adapters/claude_code_adapter/own_runs.py (shell). Standard library only, run with the
#   system python and -I.
#   Its native form (harness/platform/shared/sandbox-helpers/src/claude_shell.rs) does exactly what this does and is
#   started in its place where it is built (injail/helper_bin.py): a change here is a change there too
#   (tests/entries/test_native_helpers.py compares them).
#
#   python3 -I claude_shell.py INJAIL TRUSTED LINE

import json
import os
import re
import shlex
import sys

# The status a refused line exits with (a shell's "found but cannot run").
REFUSED = 126
# How Claude Code wraps a command of its shell: `... && eval '<command>' ... && pwd -P >| <file>`.
WRAPPED = re.compile(r"&& eval (?=\S)")
FOLDER = re.compile(r"&& pwd -P >\| \S+$")


# Returns: The command inside a line of Claude Code's shell; None for a line that is not one.
def inner(line):
    at = WRAPPED.search(line)
    if at is None or not FOLDER.search(line):
        return None
    word, i, quote = [], at.end(), ""
    # The one shell word after eval: quoted parts and plain ones, up to a space outside quotes.
    while i < len(line):
        c = line[i]
        if quote == "'":
            if c == "'":
                quote = ""
            else:
                word.append(c)
        elif quote == '"':
            if c == '"':
                quote = ""
            elif c == "\\" and line[i + 1:i + 2] in ('"', "\\", "$", "`"):
                i += 1
                word.append(line[i])
            else:
                word.append(c)
        elif c in "'\"":
            quote = c
        elif c == "\\" and i + 1 < len(line):
            i += 1
            word.append(line[i])
        elif c.isspace():
            break
        else:
            word.append(c)
        i += 1
    return "".join(word) if not quote and word else None


# Returns: The words of ``line`` when it is one program and its arguments, with nothing a shell
#   would act on; None otherwise.
def words(line):
    lex = shlex.shlex(line, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        got = list(lex)
    except ValueError:
        return None
    plain = re.sub(r"'[^']*'", "''", line)
    if re.search(r"[$`\n]", plain) or any(re.fullmatch(r"[();<>|&]+", w) for w in got):
        return None
    return got


# Returns: (whether the safety check allows ``command``, why not). ``again``: it may answer from
#   what it allowed a moment ago.
def ask(command, again):
    import unix_client

    where = os.environ.get("HASKAP_RISK_SOCKET", "")
    if not where:
        return False, "Haskap's safety check is not reachable from this sandbox."
    try:
        with unix_client.connect(where, 90.0) as s:
            s.sendall(json.dumps({"command": command, "cwd": os.getcwd(),
                                  "again": again}).encode() + b"\n")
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
    injail, trusted, given = argv[0], argv[1], argv[2:]
    sys.path.insert(0, injail)
    line = given[0] if len(given) == 1 else shlex.join(given)
    command = inner(line)
    ok = False
    if command is None:
        with open(trusted, encoding="utf-8") as f:
            known = json.load(f)
        got = words(line)
        ok = bool(got) and (got in known["lines"] or got[0] in known["programs"])
    if not ok:
        ok, why = ask(command if command is not None else line, command is not None)
        if not ok:
            sys.stderr.write(f"Haskap's safety check refused this command: "
                             f"{why or 'no reason given'}\n")
            return REFUSED
    os.execv("/usr/bin/python3", ["/usr/bin/python3", "-I", os.path.join(injail, "tool_shell.py"),
                                  *given])
    return REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
