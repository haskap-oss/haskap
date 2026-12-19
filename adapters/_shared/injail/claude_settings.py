# adapters/_shared/injail/claude_settings.py
# Purpose: How Claude Code settings that are not Haskap's (an orchestrator's own, such as Gas
#   City's city-wide .claude/settings.json; a project's own .claude/settings.json and
#   settings.local.json) are given to a Claude Code session through Haskap's controls, kept in
#   one place for every caller: Haskap itself before a session starts
#   (adapters/_shared/host_agents.py and claude_project.py re-export these names), and Haskap's
#   session-start step inside an orchestrator's jail (injail/claude_project_mcp.py), which reads
#   each session's own folder's project settings as the session starts. Standard library only
#   (it runs on the jail's /usr/bin/python3, wherever the in-jail helpers are bound):
#   * merge: Claude Code's merge of its setting sources;
#   * with_permissions, claude_allow_rules: permission rules added after Haskap's own, allow
#     rules only where they allow nothing Haskap's controls do not already;
#   * with_settings (CLAUDE_GIVEN_SETTINGS, CLAUDE_COMMAND_SETTINGS, CLAUDE_NOT_GIVEN,
#     claude_env_given): other settings under the flags' own, a command setting's command by
#     Haskap's checked shell, never what would change Haskap's controls;
#   * checked_hooks, split, with_project_settings: a project's settings (adapters/_shared/
#     claude_project.py describes how each part is given).
# Used by: adapters/_shared/host_agents.py, adapters/_shared/claude_project.py,
#   adapters/_shared/injail/claude_project_mcp.py.

from __future__ import annotations

import base64
import json
import os
import shlex
import sys

# Haskap's filter of a deciding project hook's answer, beside this file.
HOOK_FILTER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "claude_project_hook.py")
# What starts a Windows hook's program with arguments PowerShell would not pass whole
# (windows_hook), beside this file.
WINDOWS_ARGV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "windows_argv.py")
# The project's settings files, in the order Claude Code reads them (later over earlier).
SETTINGS_FILES = (os.path.join(".claude", "settings.json"),
                  os.path.join(".claude", "settings.local.json"))
# The settings that approve its .mcp.json servers.
MCP_KEYS = ("enableAllProjectMcpServers", "enabledMcpjsonServers", "disabledMcpjsonServers")
PERMISSIONS = ("deny", "ask", "allow", "additionalDirectories", "disableBypassPermissionsMode")
# The hook events whose hooks may decide a tool call: run through claude_project_hook.py.
DECIDING = frozenset({"PreToolUse", "PermissionRequest"})
# What a command hook may carry beside its command (code.claude.com/docs/en/hooks).
HOOK_KEYS = frozenset({"type", "command", "timeout", "if", "async", "asyncRewake",
                       "statusMessage", "once", "shell"})


# Returns: ``b`` merged over ``a`` as Claude Code merges its setting sources: lists joined
#   (repeats left out), mappings merged key by key, any other value ``b``'s.
def merge(a, b):
    if isinstance(a, list) and isinstance(b, list):
        out, seen = [], set()
        for v in (*a, *b):
            k = json.dumps(v, sort_keys=True)
            if k not in seen:
                seen.add(k)
                out.append(v)
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        out = dict(a)
        for k, v in b.items():
            out[k] = merge(a[k], v) if k in a else v
        return out
    return b


# Returns: Claude Code's control flags ``flags`` with ``permissions`` added to the permissions
#   of the one --settings they pass, after Haskap's own: rules that only take away ("deny",
#   "ask": a tool refused, or asked about), allow rules only where they allow nothing Haskap's
#   controls do not already (claude_allow_rules), the folders it may also work in
#   ("additionalDirectories": the jail still bounds every path) and "disableBypassPermissionsMode"
#   (which only takes away).
# Errors: ValueError for another kind of rule, a rule that is not text, an allow rule that would
#   allow more, or flags that pass no settings.
def with_permissions(flags: tuple[str, ...], permissions: dict) -> tuple[str, ...]:
    kinds = {"deny", "ask", "allow", "additionalDirectories", "disableBypassPermissionsMode"}
    if not isinstance(permissions, dict) or set(permissions) - kinds:
        raise ValueError("only deny, ask and allow rules, additionalDirectories and "
                         "disableBypassPermissionsMode are added to Claude Code's permissions")
    out = list(flags)
    if "--settings" not in out:
        raise ValueError("Claude Code's adapter passes no settings to add permissions to")
    if claude_allow_rules(flags, permissions.get("allow") or [])[1]:
        raise ValueError("an allow rule added to Claude Code's permissions would allow more than "
                         "Haskap's controls do")
    at = out.index("--settings") + 1
    settings = json.loads(out[at])
    own = settings.setdefault("permissions", {})
    for kind, rules in permissions.items():
        if kind == "disableBypassPermissionsMode":
            if rules != "disable":
                raise ValueError("Claude Code's disableBypassPermissionsMode is \"disable\"")
            own[kind] = rules
            continue
        if not isinstance(rules, list) or not all(isinstance(r, str) and r for r in rules):
            raise ValueError(f"Claude Code's {kind} rules are a list of rules")
        own[kind] = list(dict.fromkeys((*own.get(kind, []), *rules)))
    out[at] = json.dumps(settings)
    return tuple(out)


# Returns: The tools Claude Code's control flags ``flags`` allow (its --allowedTools) less those
#   they refuse (its --disallowedTools).
def _claude_tools(flags) -> set[str]:
    def named(opts):
        return {t.strip() for i, f in enumerate(flags[:-1]) if f in opts
                for t in str(flags[i + 1]).split(",") if t.strip()}
    return (named(("--allowedTools", "--allowed-tools"))
            - named(("--disallowedTools", "--disallowed-tools")))


# Returns: (the allow rules of ``rules`` ("Tool" or "Tool(specifier)") that allow nothing more
#   than Claude Code's control flags ``flags`` already do: their tool among those it allows and
#   does not refuse, since every call is still checked as before; the others, each said).
def claude_allow_rules(flags, rules) -> tuple[list[str], list[str]]:
    tools = _claude_tools(flags)
    kept, said = [], []
    for r in rules:
        tool = r.split("(", 1)[0].strip() if isinstance(r, str) else ""
        if tool and tool in tools:
            kept.append(r)
        else:
            said.append(f"its allow rule {r!r}: {tool or 'it'} is not among the tools Haskap "
                        "lets its sessions use (a project MCP server Haskap gives has every "
                        "tool allowed)")
    return kept, said


# The Claude Code settings an orchestrator's own Claude settings (Gas City's city-wide
# .claude/settings.json) give its sessions as they are: how it looks, talks, compacts and
# keeps its files, none of which starts a program, reaches out, signs in, picks a model or
# changes Haskap's controls (code.claude.com/docs/en/settings; the pinned 2.1.332's schema).
CLAUDE_GIVEN_SETTINGS = frozenset({
    "alwaysThinkingEnabled", "attribution", "autoCompactEnabled", "autoCompactWindow",
    "autoScrollEnabled", "awaySummaryEnabled", "bashOutputMaxChars", "cleanupPeriodDays",
    "companyAnnouncements", "disableAutoMode", "editorMode", "effortLevel",
    "emojiCompletionEnabled", "fileCheckpointingEnabled", "includeCoAuthoredBy",
    "includeGitInstructions", "keybindingFlavor", "language", "maxProseWidth", "outputStyle",
    "plansDirectory", "prefersReducedMotion", "promptSuggestionEnabled", "respectGitignore",
    "showClearContextOnPlanAccept", "showMessageTimestamps", "showThinkingSummaries",
    "showTurnDuration", "skipDangerousModePermissionPrompt", "spellcheck",
    "spinnerTipsEnabled", "spinnerTipsOverride", "spinnerVerbs", "syntaxHighlightingDisabled",
    "taskOutputMaxChars", "terminalProgressBarEnabled", "terminalTitleFromRename", "theme",
    "timeFormat", "timeZone", "todoFeatureEnabled", "tui", "verbose", "viewMode",
    "vimInsertModeRemaps"})
# Those that run a command ({"type": "command", "command"}), given with the command run by
# Haskap's checked shell (checked first, confined, without the grant).
CLAUDE_COMMAND_SETTINGS = ("statusLine", "subagentStatusLine", "fileSuggestion")
# Why other settings are not given (any other is not known to Haskap, so not given).
CLAUDE_NOT_GIVEN = {
    **dict.fromkeys(("model", "fallbackModel", "availableModels", "availableModelsMatch",
                     "advisorModel", "modelOverrides", "enforceAvailableModels",
                     "deniedModels", "maxEffortLevel", "fastMode"),
                    "the run's model is every session's"),
    "disableAllHooks": "it would turn off Haskap's check",
    **dict.fromkeys(("apiKeyHelper", "awsAuthRefresh", "awsCredentialExport",
                     "gcpAuthRefresh", "otelHeadersHelper", "proxyAuthHelper", "forceLoginMethod",
                     "forceLoginOrgUUID", "forceLoginGatewayUrl"),
                    "the session's sign-in and its way out are Haskap's"),
    **dict.fromkeys(("enabledPlugins", "extraKnownMarketplaces", "additionalMarketplaces",
                     "strictKnownMarketplaces", "pluginConfigs", "prependPlugins",
                     "appendPlugins"),
                    "plugins come only as Haskap's checked skill packs"),
    "sandbox": "Haskap's jail is the session's sandbox",
    **dict.fromkeys(("processWrapper", "defaultShell", "sshConfigs", "sshHostCommands",
                     "policyHelper", "policyHelpers"),
                    "it starts programs outside Haskap's check"),
}
# Variables of a settings "env" that are not given: Haskap's controls (Claude Code's client,
# sign-in, model, telemetry and way out; Haskap's own), and those that name a program a command
# runs or what it loads (a command's line is checked, not what these would make it run).
_ENV_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "HASKAP_", "AWS_", "GOOGLE_", "VERTEX_", "CLOUD_ML_",
                 "OTEL_", "NODE_", "NPM_CONFIG_", "BUN_", "LD_", "DYLD_", "GIT_", "PYTHON",
                 "PERL", "RUBY", "JAVA_", "_JAVA_", "SSL_", "DISABLE_", "ENABLE_",
                 "BASH_FUNC_")
_ENV_NAMES = frozenset({"PATH", "HOME", "SHELL", "BASH_ENV", "ENV", "TMPDIR", "EDITOR",
                        "VISUAL", "PAGER", "BROWSER", "PROMPT_COMMAND", "REQUESTS_CA_BUNDLE",
                        "CURL_CA_BUNDLE", "USE_BUILTIN_RIPGREP", "MCP_TIMEOUT",
                        "MCP_TOOL_TIMEOUT", "MAX_MCP_OUTPUT_TOKENS"})
# Claude Code's own tuning variables among those prefixes that change none of Haskap's
# controls: given.
_ENV_TUNING = frozenset({"CLAUDE_CODE_MAX_OUTPUT_TOKENS", "BASH_DEFAULT_TIMEOUT_MS",
                         "BASH_MAX_TIMEOUT_MS", "BASH_MAX_OUTPUT_LENGTH", "MAX_THINKING_TOKENS",
                         "CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR"})


# Variables that change what a program a project's MCP server or hook starts runs or loads (a
# library, a module path, startup code, shell options and functions, where programs are found,
# the home its tools read their configuration from): a checked command line does not show them.
_ENV_LOADS = frozenset({"NODE_OPTIONS", "NODE_PATH", "PYTHONPATH", "PYTHONSTARTUP",
                        "PYTHONHOME", "PYTHONINSPECT", "PYTHONUSERBASE", "PERL5OPT", "PERL5LIB",
                        "PERLLIB", "RUBYOPT", "RUBYLIB", "SHELLOPTS", "BASHOPTS", "PS4", "IFS",
                        "GLOBIGNORE", "CDPATH", "GCONV_PATH", "LOCPATH", "NLSPATH", "HOSTALIASES",
                        "PATH", "HOME", "TMPDIR", "SHELL", "BASH_ENV", "ENV", "PROMPT_COMMAND",
                        "EDITOR", "VISUAL", "PAGER", "PS0", "PS1", "PS2"})
_ENV_LOADS_PREFIXES = ("LD_", "DYLD_", "BASH_FUNC_")


# Returns: Whether the environment variable ``name`` of a project's MCP server or hook is one
#   of those.
def claude_env_loads(name: str) -> bool:
    return name in _ENV_LOADS or name.startswith(_ENV_LOADS_PREFIXES)


# Returns: Whether a settings "env" variable ``name`` may be given to a session whose own
#   environment is ``env``.
def claude_env_given(name: str, env: dict) -> bool:
    if name in _ENV_TUNING and name not in env:
        return True
    upper = name.upper()
    return not (name in env or upper in _ENV_NAMES or claude_env_loads(name) or "PROXY" in upper
                or upper.endswith(("_COMMAND", "_SSH", "_EDITOR", "_PAGER", "PATH", "OPTS",
                                   "OPTIONS"))
                or upper.startswith(_ENV_PREFIXES))


# Returns: (Claude Code's control flags ``flags`` with ``settings`` (an orchestrator's own Claude
#   settings but its hooks, permissions and project MCP servers, which are given apart) added to
#   the one --settings they pass, under Haskap's own (a key they already hold keeps their
#   value, a mapping merged under theirs): each of CLAUDE_GIVEN_SETTINGS as it is,
#   each of CLAUDE_COMMAND_SETTINGS with its command run by Haskap's checked shell ``shell``, its
#   "env" but the variables claude_env_given keeps out (``env`` is the session's own); what is
#   not given, each said).
# Errors: ValueError for flags that pass no settings, or a command setting without ``shell``.
def with_settings(flags: tuple[str, ...], env: dict, settings: dict,
                  shell) -> tuple[tuple[str, ...], list[str]]:
    out = list(flags)
    if "--settings" not in out:
        raise ValueError("Claude Code's adapter passes no settings to add to")
    at = out.index("--settings") + 1
    own = json.loads(out[at])
    said = []
    for key, value in settings.items():
        if key in own and key in CLAUDE_GIVEN_SETTINGS and isinstance(own[key], dict) \
                and isinstance(value, dict):
            # (Both a mapping: merged, the flags' own over it, as Claude Code merges its flag
            # settings over another source's.)
            own[key] = merge(value, own[key])
        elif key in own:
            said.append(f"its {key} (Haskap's own is kept)")
        elif key in CLAUDE_GIVEN_SETTINGS:
            own[key] = value
        elif key in CLAUDE_COMMAND_SETTINGS:
            if not (isinstance(value, dict) and value.get("type", "command") == "command"
                    and isinstance(value.get("command"), str) and value["command"]):
                said.append(f"its {key} (not a command setting Claude Code would take)")
                continue
            if shell is None:
                raise ValueError(f"Claude Code's {key} is given only with Haskap's checked shell")
            own[key] = {**value, "type": "command",
                        "command": f"{shlex.quote(str(shell))} -c {shlex.quote(value['command'])}"}
        elif key == "env" and isinstance(value, dict):
            given = {k: str(v) for k, v in value.items()
                     if isinstance(k, str) and claude_env_given(k, env)}
            said += [f"its env {k} (it would change Haskap's controls or what a command runs)"
                     for k in value if k not in given]
            if given:
                own["env"] = given
        else:
            said.append(f"its {key} ({CLAUDE_NOT_GIVEN.get(key, 'not a setting Haskap gives')})")
    out[at] = json.dumps(own)
    return tuple(out), said


# A hook PowerShell runs in Windows' sandbox (harness.subscription.search_gate_check's
# _POWERSHELL, the form of Haskap's own hooks there; standard library only here): from a drive
# rooted at its working folder, stopping on any error, its program's exit status its own.
_POWERSHELL = ("& {{ $ErrorActionPreference = 'Stop'; $PSModuleAutoLoadingPreference = 'None'; "
               "$null = New-PSDrive -Name HaskapHook -PSProvider FileSystem "
               "-Root ([Environment]::CurrentDirectory); Set-Location -LiteralPath HaskapHook:; "
               "& {0}; if ($LASTEXITCODE) {{ exit $LASTEXITCODE }} }}")


# Returns: Whether every PowerShell passes ``arg`` to a program unchanged: Windows PowerShell
#   5.1 (and PowerShell 7 before 7.3) leave a double quote inside it unescaped, drop an empty
#   one, and wrap one holding a space in quotes after a last backslash, which then escapes them.
def _passed_whole(arg: str) -> bool:
    return bool(arg) and '"' not in arg and not (arg.endswith("\\")
                                                 and any(c.isspace() for c in arg))


# Returns: The PowerShell line that runs the program and arguments ``parts``, each a literal
#   string (search_gate_check.hook_command's PowerShell form); when one of them would not reach
#   the program whole (_passed_whole: a hook's own shell line with a quote in it), they are
#   given instead to windows_argv.py beside this file, which starts them: each such argument as
#   one word ("~" and its UTF-8 in URL-safe base64, windows_argv.encode), the program and the
#   rest as they are, so the hook still names what it runs; by the program itself when it is
#   Python, else by this interpreter.
def windows_hook(parts) -> str:
    parts = [str(a) for a in parts]
    places = [i for i, a in enumerate(parts) if not _passed_whole(a)]
    if places:
        python = (parts[0] if os.path.basename(parts[0]).lower().startswith("python")
                  else sys.executable)
        words = [("~" + base64.urlsafe_b64encode(a.encode("utf-8")).decode("ascii"))
                 if i in places else a for i, a in enumerate(parts)]
        parts = [python, "-I", WINDOWS_ARGV, ",".join(map(str, places)), *words]
    return _POWERSHELL.format(" ".join("'" + a.replace("'", "''") + "'" for a in parts))


# Returns: (``hooks`` (a settings "hooks" mapping), each hook given through Haskap's controls
#   (adapters/_shared/claude_project.py describes them): a command hook's line run by Haskap's checked shell ``shell``, those of
#   DECIDING events through claude_project_hook.py told the tools Haskap lets the session use
#   (``allowed``); what is not given, each said).
def checked_hooks(hooks, shell, allowed) -> tuple[dict, list[str]]:
    out: dict = {}
    said: list[str] = []
    if not isinstance(hooks, dict):
        return out, ["its hooks (not a mapping of hook events)"] if hooks else []
    tools = ",".join(sorted(set(allowed)))
    for event, entries in hooks.items():
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                said.append(f"a {event} hook entry Claude Code would not take")
                continue
            kept = []
            for h in entry["hooks"]:
                kind = h.get("type") if isinstance(h, dict) else None
                if kind == "command" and isinstance(h.get("command"), str) and h["command"] \
                        and h.get("shell", "bash") == "bash":
                    line = h["command"]
                    if sys.platform == "win32":
                        # Windows: the line PowerShell runs, as Haskap's own hooks there
                        # (windows_hook), by this interpreter, Haskap's.
                        parts = ([sys.executable, "-I", HOOK_FILTER, str(shell), tools, "--",
                                  line] if event in DECIDING else [str(shell), "-c", line])
                        command = windows_hook(parts)
                    elif event in DECIDING:
                        command = (f"/usr/bin/python3 -I {shlex.quote(str(HOOK_FILTER))} "
                                   f"{shlex.quote(str(shell))} {shlex.quote(tools)} -- "
                                   f"{shlex.quote(line)}")
                    else:
                        command = f"{shlex.quote(str(shell))} -c {shlex.quote(line)}"
                    kept.append({**{k: v for k, v in h.items()
                                    if k in HOOK_KEYS and k != "shell"}, "command": command,
                                 **({"shell": "powershell"} if sys.platform == "win32"
                                    else {})})
                elif kind in ("prompt", "agent") and isinstance(h, dict):
                    # On the run's model, as every request of the session.
                    kept.append({k: v for k, v in h.items() if k != "model"})
                    if "model" in h:
                        said.append(f"its {event} {kind} hook's model (the run's model is "
                                    "every request's)")
                else:
                    said.append(f"its {event} hook of type {kind!r}"
                                + (" in PowerShell" if kind == "command" else "")
                                + " (only command, prompt and agent hooks are run, a command "
                                  "hook by Haskap's checked shell)")
            if kept:
                out.setdefault(event, []).append(
                    {**({"matcher": entry["matcher"]} if isinstance(entry.get("matcher"), str)
                        else {}), "hooks": kept})
    return out, said


# Returns: (its permissions to give (PERMISSIONS kinds only, as with_permissions
#   takes them, allow rules not yet filtered), its MCP approvals ({"all", "enabled",
#   "disabled"}), its other settings; what is not given, each said) of merged ``settings``.
def split(settings: dict) -> tuple[dict, dict, dict, list[str]]:
    said: list[str] = []
    perms = settings.get("permissions") if isinstance(settings.get("permissions"), dict) else {}
    permissions = {}
    for k in PERMISSIONS:
        v = perms.get(k)
        if k == "disableBypassPermissionsMode":
            if v == "disable":
                permissions[k] = v
            elif v is not None:
                said.append("its disableBypassPermissionsMode (not \"disable\")")
        elif isinstance(v, list) and v:
            permissions[k] = [r for r in v if isinstance(r, str) and r]
    said += [f"its {k} permissions (Haskap's are kept)" for k in perms if k not in PERMISSIONS]
    lists = {k: [str(n) for n in settings.get(k) or [] if isinstance(n, str)]
             for k in ("enabledMcpjsonServers", "disabledMcpjsonServers")}
    approvals = {"all": settings.get("enableAllProjectMcpServers") is True,
                 "enabled": lists["enabledMcpjsonServers"],
                 "disabled": lists["disabledMcpjsonServers"]}
    rest = {k: v for k, v in settings.items()
            if k not in ("hooks", "permissions", "$schema", *MCP_KEYS)}
    return permissions, approvals, rest, said


# Returns: (Claude Code's control flags ``flags`` with a project's merged ``settings`` given through
#   Haskap's controls: its permissions (with_permissions, allow rules filtered by
#   claude_allow_rules), its other settings (with_settings: a key the flags' settings already
#   hold keeps their value, as Claude Code keeps its flag settings' over a project's), its hooks after those already there; its MCP
#   approvals; what is not given, each said). ``env`` is the session's environment, ``shell``
#   Haskap's checked shell (host_agents.write_checked_shell).
def with_project_settings(flags, env: dict, settings: dict,
                          shell) -> tuple[tuple[str, ...], dict, list[str]]:
    permissions, approvals, rest, said = split(settings)
    if permissions.get("allow"):
        permissions["allow"], left = claude_allow_rules(flags, permissions["allow"])
        said += left
    permissions = {k: v for k, v in permissions.items() if v}
    if permissions:
        flags = with_permissions(flags, permissions)
    # Its env merged into the flags' own, as Claude Code merges a source's env (the flags'
    # value of a variable kept), but the variables claude_env_given keeps out.
    extra = rest.pop("env", None)
    if isinstance(extra, dict):
        out = list(flags)
        at = out.index("--settings") + 1
        doc = json.loads(out[at])
        own = doc.get("env") or {}
        given = {k: str(v) for k, v in extra.items() if isinstance(k, str) and k not in own
                 and claude_env_given(k, env)}
        said += [f"its env {k} (it would change Haskap's controls or what a command runs)"
                 for k in extra if k not in given and k not in own]
        if given:
            doc["env"] = {**own, **given}
            out[at] = json.dumps(doc)
            flags = tuple(out)
    elif extra is not None:
        said.append("its env (not a mapping)")
    if rest:
        flags, left = with_settings(flags, env, rest, shell)
        said += [s.replace("(Haskap's own is kept)", "(the value Haskap gives is kept)")
                 for s in left]
    hooks, left = checked_hooks(settings.get("hooks"), shell, _claude_tools(flags))
    said += left
    if hooks:
        out = list(flags)
        at = out.index("--settings") + 1
        doc = json.loads(out[at])
        own = doc.setdefault("hooks", {})
        for event, entries in hooks.items():
            own[event] = [*own.get(event, []), *entries]
        out[at] = json.dumps(doc)
        flags = tuple(out)
    return flags, approvals, said


