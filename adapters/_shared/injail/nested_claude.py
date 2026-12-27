#!/usr/bin/python3 -I
# adapters/_shared/injail/nested_claude.py
# Purpose: The `claude` command a skill pack's scripts start inside its host's jail (Anthropic
#   Skills' skill-creator runs `claude -p` to test when a skill triggers and to improve its
#   description): the pinned Claude Code (HASKAP_NESTED_CLAUDE, bound read-only by the broker
#   for a pack whose manifest names it in pack.clients), started headless under the same
#   controls as Haskap's own Claude Code entry: no settings of the person's or the project's,
#   no MCP servers, its built-in tools approved by name with its own web search and fetch off,
#   every shell command checked first by Haskap's PreToolUse hook (on the run's risk socket),
#   inline shell in skills off, and a turn limit. Its model requests go to Haskap's proxy on a
#   grant of the run (the pack's tool route: its base address and token in the variables named
#   by HASKAP_NESTED_CLAUDE_ROUTE), never with the host's own sign-in and never with a key.
#   Commands the calling script wrote into the project's .claude/commands/ (how skill-creator
#   offers the skill it tests) are given to it as a plugin of its own, read from a copy, so no
#   project settings file is ever read. Only the arguments skill-creator passes are taken, and
#   those of Matt Pocock Skills' claude-handoff (`claude --bg --name NAME -- PROMPT`: a fresh
#   agent seeded with its handoff summary, run headless here to the end of its work, within the
#   run and under its controls, its name said on stderr), and those claude-agent-sdk passes for a
#   plain query (Cloud and DevOps Skills' plugin-eval: its judge and its simulated runs); any
#   other is refused.
#   On Windows it runs as Haskap's own Claude Code entry runs there: its shell its PowerShell
#   tool beside Bash, both checked by the hook in the form PowerShell runs (HASKAP_NESTED_HOOK,
#   which the broker writes), its grant kept out of what it starts by its own scrub
#   (CLAUDE_CODE_SUBPROCESS_ENV_SCRUB) and by the jail's launcher (HASKAP_CLIENT_PROGRAM,
#   harness.platform.windows.windows_private); this process, which holds the grant too, is closed to the
#   jail's other programs first (confine.protect_process), and Claude Code is started and waited
#   for (Windows has no exec), its status this one's.
# Used by: harness.entries.broker (a link to this file named `claude`, first on the host's
#   PATH, for a pack with pack.clients ["claude-code"]; on Windows a program of that name that
#   runs it). Standard library only.

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
WINDOWS = sys.platform == "win32"
# Its shells: on Windows its PowerShell tool too, as Haskap's Claude Code entry's there.
SHELLS = ("Bash", "PowerShell") if WINDOWS else ("Bash",)
# The built-in tools it is allowed, as Haskap's Claude Code entry allows them (with Skill, for
# the commands it is offered), and those it never has.
TOOLS = (*SHELLS, "Read", "Edit", "Write", "MultiEdit", "Glob", "Grep", "LS", "NotebookEdit",
         "TodoWrite", "Agent", "Task", "Skill")
# On Windows, the hook line the broker gives it (the form PowerShell runs), and Windows' own
# variables a program there needs, kept beside the rest.
HOOK_ENV = "HASKAP_NESTED_HOOK"
WINDOWS_KEEP = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
                "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS")
DENIED = ("WebSearch", "WebFetch")
MAX_TURNS = "30"
# The arguments taken: flags alone, and flags with a value.
FLAGS = {"-p", "--print", "--verbose", "--include-partial-messages"}
VALUED = {"--output-format", "--model", "--input-format", "--max-turns", "--system-prompt"}
# A background agent's (claude --bg): run headless here, to the end of its work, with more turns
# than a single prompt's; its display name (--name, -n) is said, never passed on.
BACKGROUND = "--bg"
NAMES = {"--name", "-n"}
BACKGROUND_TURNS = "200"


# Returns: (the arguments to pass on, why they are refused or ""). A --bg agent is run as
#   `-p` (headless, to its end) with BACKGROUND_TURNS unless --max-turns is given; its --name
#   is dropped (said by main); everything after `--` is its prompt.
def _args(argv: list[str]) -> tuple[list[str], str]:
    out, i = [], 0
    background = False
    while i < len(argv):
        a = argv[i]
        key = a.split("=", 1)[0]
        if a == "--":
            out += argv[i + 1:]
            break
        if a == BACKGROUND:
            background = True
        elif key in NAMES:
            if "=" not in a:
                if i + 1 >= len(argv):
                    return [], f"{a} needs a value"
                i += 1
        elif key in VALUED:
            if "=" in a:
                out.append(a)
            elif i + 1 < len(argv):
                out += [a, argv[i + 1]]
                i += 1
            else:
                return [], f"{a} needs a value"
        elif a in FLAGS:
            out.append(a)
        elif a.startswith("-"):
            return [], (f"{a} is not one Haskap's nested Claude Code takes (it runs under the "
                        "run's own controls)")
        else:
            out.append(a)
        i += 1
    if not any(a in ("-p", "--print") for a in out) and (background or any(
            a.split("=", 1)[0] == "--input-format" for a in out)):
        # (claude-agent-sdk, which talks to it in stream-json, names no -p.)
        out.insert(0, "-p")
    if background:
        if not any(a.split("=", 1)[0] == "--max-turns" for a in out):
            out += ["--max-turns", BACKGROUND_TURNS]
    return out, ""


# Returns: The plugin folder (in ``tmp``) giving it the commands of the project at ``cwd``
#   (.claude/commands/*.md, copied, read from the nearest folder up that has .claude/), or
#   None when there are none.
def _commands_plugin(cwd: str, tmp: str):
    here = os.path.realpath(cwd)
    while True:
        found = os.path.join(here, ".claude", "commands")
        if os.path.isdir(os.path.join(here, ".claude")):
            break
        parent = os.path.dirname(here)
        if parent == here:
            return None
        here = parent
    if not os.path.isdir(found) or os.path.islink(found):
        return None
    plugin = os.path.join(tmp, "plugin")
    os.makedirs(os.path.join(plugin, ".claude-plugin"))
    os.makedirs(os.path.join(plugin, "commands"))
    with open(os.path.join(plugin, ".claude-plugin", "plugin.json"), "w") as fh:
        json.dump({"name": "project"}, fh)
    n = 0
    for name in sorted(os.listdir(found)):
        src = os.path.join(found, name)
        if name.endswith(".md") and os.path.isfile(src) and not os.path.islink(src):
            shutil.copyfile(src, os.path.join(plugin, "commands", name))
            n += 1
    return plugin if n else None


def main(argv: list[str]) -> int:
    sys.path.insert(0, HERE)
    if WINDOWS:
        import confine

        if not confine.protect_process():
            sys.stderr.write("claude: Haskap could not close this process to the run's other "
                             "programs; nothing was run\n")
            return 65
    binary = os.environ.get("HASKAP_NESTED_CLAUDE", "")
    if not binary or not os.path.isfile(binary):
        sys.stderr.write("claude: Haskap's pinned Claude Code is not given to this run\n")
        return 127
    if os.environ.get("HASKAP_NESTED_DEPTH"):
        sys.stderr.write("claude: a nested Claude Code may not start another\n")
        return 2
    args, why = _args(argv)
    if why:
        sys.stderr.write(f"claude: {why}\n")
        return 2
    if BACKGROUND in argv[:argv.index("--") if "--" in argv else len(argv)]:
        name = next((argv[j + 1] if "=" not in a else a.split("=", 1)[1]
                     for j, a in enumerate(argv) if a.split("=", 1)[0] in NAMES
                     and ("=" in a or j + 1 < len(argv))), "")
        sys.stderr.write(f"claude: {name or 'the handoff agent'} works here, under the run's "
                         "own controls, until it is done\n")
    try:
        base_var, key_var = json.loads(os.environ.get("HASKAP_NESTED_CLAUDE_ROUTE") or "[]")
    except ValueError:
        base_var, key_var = "", ""
    base, key = os.environ.get(base_var or "-", ""), os.environ.get(key_var or "-", "")
    if not base or not key:
        sys.stderr.write("claude: this run has no grant for Anthropic's models (connect an "
                         "Anthropic key, or run on the Claude plan)\n")
        return 2
    if WINDOWS:
        hook = os.environ.get(HOOK_ENV, "")
        if not hook:
            sys.stderr.write("claude: Haskap's command check is not given to this run\n")
            return 2
    else:
        import helper_bin

        hook = helper_bin.command(os.path.join(HERE, "pretooluse_hook.py"), HERE)
    if WINDOWS:
        # A folder made private by Python's own mode names no AppContainer (confine's header).
        tmp = confine.private_folder("nested-claude-", os.environ.get("TMPDIR") or None)
    else:
        tmp = tempfile.mkdtemp(prefix="nested-claude-", dir=os.environ.get("TMPDIR") or None)
    settings = {"hooks": {"PreToolUse": [{"matcher": "|".join(SHELLS), "hooks": [
        {"type": "command", "command": hook, "timeout": 120,
         **({"shell": "powershell"} if WINDOWS else {})}]}]},
        "disableSkillShellExecution": True}
    plugin = _commands_plugin(os.getcwd(), tmp)
    try:
        quiet = json.loads(os.environ.get("HASKAP_NESTED_CLAUDE_ENV") or "{}")
    except ValueError:
        quiet = {}
    keep = ("PATH", "LANG", "TERM", "TMPDIR", "HOME", "HASKAP_RISK_SOCKET", "SSL_CERT_FILE",
            "NO_COLOR", *(WINDOWS_KEEP if WINDOWS else ()))
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update({str(k): str(v) for k, v in quiet.items()})
    config = os.path.join(tmp, "config")
    os.makedirs(config)
    env.update({"CLAUDE_CONFIG_DIR": config, "ANTHROPIC_BASE_URL": base,
                "ANTHROPIC_API_KEY": key, "ENABLE_TOOL_SEARCH": "false",
                "HASKAP_NESTED_DEPTH": "1", "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost",
                **({"CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1"} if plugin else {})})
    if WINDOWS:
        # Its PowerShell tool, its own scrub of its grant from what it starts, and the jail's
        # launcher told which program's children hold none of it.
        env.update({"CLAUDE_CODE_USE_POWERSHELL_TOOL": "1",
                    "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1",
                    "HASKAP_SHELL_TOOLS": json.dumps(list(SHELLS)),
                    "HASKAP_CLIENT_PROGRAM": binary, "HASKAP_CLIENT_ONLY": "ANTHROPIC_API_KEY"})
    if not any(a.split("=", 1)[0] == "--max-turns" for a in args):
        args += ["--max-turns", MAX_TURNS]
    cmd = [binary, *args, "--setting-sources", "", "--settings", json.dumps(settings),
           "--strict-mcp-config", "--permission-mode", "dontAsk",
           "--allowedTools", ",".join(TOOLS), "--disallowedTools", ",".join(DENIED),
           *(["--plugin-dir", plugin] if plugin else [])]
    if WINDOWS:
        import subprocess

        try:
            return subprocess.call(cmd, env=env)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    os.execve(binary, cmd, env)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
