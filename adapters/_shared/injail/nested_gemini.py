#!/usr/bin/python3 -I
# adapters/_shared/injail/nested_gemini.py
# Purpose: The `gemini` command a skill pack's scripts start inside its host's jail (gstack's
#   benchmark-models and outside voices run `gemini -p PROMPT --output-format stream-json
#   --yolo [--model M]`): the pinned Gemini CLI (the gemini-cli entry's installation:
#   HASKAP_NESTED_GEMINI_NODE and HASKAP_NESTED_GEMINI_CLI, bound read-only by the broker for a
#   pack whose manifest names "gemini-cli" in pack.clients), started headless under the same
#   controls as Haskap's own Gemini CLI entry (adapters/gemini_cli_adapter/runner.py):
#   * no settings of the person's or the project's: a user folder of its own (GEMINI_CLI_HOME),
#     made fresh for each start in the jail's TMPDIR, holding Haskap's settings alone (its
#     telemetry, usage statistics, update check and IDE link off, its own web tools off, the
#     API-key sign-in the only one, folder trust off);
#   * every shell command checked first by Haskap's BeforeTool hook (on the run's risk socket),
#     HASKAP_NESTED_DEPTH set so neither it nor a command it runs starts another nested client;
#   * its model requests through Haskap's proxy on a grant of the run (the pack's "gemini" tool
#     route: its address and token in the variables HASKAP_NESTED_GEMINI_ROUTE names), paid by
#     the person's Gemini API key connection; never a sign-in of its own.
#   Only the arguments a headless prompt needs are taken (-p/--prompt, -m/--model,
#   --output-format, --yolo, --approval-mode yolo|auto_edit|default, --version, --help); any
#   other is refused.
#   On Windows its hook is the line PowerShell runs (HASKAP_NESTED_HOOK, which the broker
#   writes; Gemini CLI runs its hooks and commands in PowerShell there), its grant kept out of
#   what it starts by the jail's launcher too (HASKAP_CLIENT_PROGRAM,
#   harness.runtime.windows_private); this process, which holds the grant, is closed to the
#   jail's other programs first (confine.protect_process), and its Node is started and waited for
#   (Windows has no exec), its status this one's.
# Used by: harness.entries.broker (a link to this file named `gemini`, first on the host's
#   PATH, for a pack with pack.clients ["gemini-cli"]; on Windows a program of that name that
#   runs it). Standard library only.

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
WINDOWS = sys.platform == "win32"
# On Windows, the hook line the broker gives it, and Windows' own variables a program there
# needs, kept beside the rest.
HOOK_ENV = "HASKAP_NESTED_HOOK"
WINDOWS_KEEP = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
                "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS")
FLAGS = {"--yolo", "-y", "--version", "-v", "--help", "-h"}
VALUED = {"-p", "--prompt", "-m", "--model", "--output-format", "-o", "--approval-mode"}
MODES = {"yolo", "auto_edit", "default"}


# Returns: (the arguments to pass on, why they are refused or "").
def args_of(argv: list[str]) -> tuple[list[str], str]:
    out, i = [], 0
    while i < len(argv):
        a = argv[i]
        key, eq, val = a.partition("=")
        if key in VALUED:
            if not eq:
                if i + 1 >= len(argv):
                    return [], f"{a} needs a value"
                i += 1
                val = argv[i]
            if key == "--approval-mode" and val not in MODES:
                return [], f"--approval-mode {val} is not one Haskap's nested Gemini CLI takes"
            out += [key, val]
        elif a in FLAGS:
            out.append(a)
        elif a.startswith("-"):
            return [], (f"{a} is not one Haskap's nested Gemini CLI takes (it runs under the "
                        "run's own controls)")
        else:
            out.append(a)
        i += 1
    return out, ""


# Returns: Haskap's settings for it, its shell commands checked by ``hook``.
def settings_of(hook: str) -> dict:
    return {
        "tools": {"exclude": ["google_web_search", "web_fetch"]},
        "general": {"enableAutoUpdate": False, "enableAutoUpdateNotification": False},
        "privacy": {"usageStatisticsEnabled": False},
        "telemetry": {"enabled": False, "logPrompts": False},
        "ide": {"enabled": False},
        "security": {"auth": {"selectedType": "gemini-api-key",
                              "enforcedType": "gemini-api-key"},
                     "folderTrust": {"enabled": False}},
        "hooksConfig": {"enabled": True},
        "hooks": {"BeforeTool": [{"matcher": "run_shell_command", "hooks": [
            {"type": "command", "name": "haskap-check", "command": hook,
             "timeout": 120000}]}]},
    }


def main(argv: list[str]) -> int:
    sys.path.insert(0, HERE)
    if WINDOWS:
        import confine

        if not confine.protect_process():
            sys.stderr.write("gemini: Haskap could not close this process to the run's other "
                             "programs; nothing was run\n")
            return 65
    node = os.environ.get("HASKAP_NESTED_GEMINI_NODE", "")
    cli = os.environ.get("HASKAP_NESTED_GEMINI_CLI", "")
    if not (node and cli and os.path.isfile(node) and os.path.isfile(cli)):
        sys.stderr.write("gemini: Haskap's pinned Gemini CLI is not given to this run\n")
        return 127
    if os.environ.get("HASKAP_NESTED_DEPTH"):
        sys.stderr.write("gemini: a nested client may not start another\n")
        return 2
    args, why = args_of(argv)
    if why:
        sys.stderr.write(f"gemini: {why}\n")
        return 2
    try:
        base_var, key_var = json.loads(os.environ.get("HASKAP_NESTED_GEMINI_ROUTE") or "[]")
    except ValueError:
        base_var, key_var = "", ""
    base, key = os.environ.get(base_var or "-", ""), os.environ.get(key_var or "-", "")
    if not base or not key:
        sys.stderr.write("gemini: this run has no grant for Gemini's models (connect a Gemini "
                         "API key)\n")
        return 2
    if WINDOWS:
        hook = os.environ.get(HOOK_ENV, "")
        if not hook:
            sys.stderr.write("gemini: Haskap's command check is not given to this run\n")
            return 2
    else:
        import helper_bin

        hook = helper_bin.command(os.path.join(HERE, "pretooluse_hook.py"), HERE)
    if WINDOWS:
        # A folder made private by Python's own mode names no AppContainer (confine's header).
        home = confine.private_folder("nested-gemini-", os.environ.get("TMPDIR") or None)
    else:
        home = tempfile.mkdtemp(prefix="nested-gemini-", dir=os.environ.get("TMPDIR") or None)
    os.makedirs(os.path.join(home, ".gemini"))
    with open(os.path.join(home, ".gemini", "settings.json"), "w", encoding="utf-8") as fh:
        json.dump(settings_of(hook), fh)
    keep = ("PATH", "LANG", "TERM", "TMPDIR", "HASKAP_RISK_SOCKET", "SSL_CERT_FILE", "NO_COLOR",
            *(WINDOWS_KEEP if WINDOWS else ()))
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update({"HOME": home, "GEMINI_CLI_HOME": home, "GEMINI_CLI_TRUST_WORKSPACE": "true",
                "GEMINI_TELEMETRY_ENABLED": "false", "GOOGLE_GEMINI_BASE_URL": base,
                "GEMINI_API_KEY": key, "HASKAP_SHELL_TOOLS": json.dumps(["run_shell_command"]),
                "HASKAP_NESTED_DEPTH": "1", "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost", "CI": "1"})
    if WINDOWS:
        import shutil
        import subprocess

        env.update({"HASKAP_CLIENT_PROGRAM": node, "HASKAP_CLIENT_ONLY": "GEMINI_API_KEY"})
        try:
            return subprocess.call([node, cli, *args], env=env)
        finally:
            shutil.rmtree(home, ignore_errors=True)
    os.execve(node, [node, cli, *args], env)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
