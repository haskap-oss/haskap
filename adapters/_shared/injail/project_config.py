# adapters/_shared/injail/project_config.py
# Purpose: How a working copy's own configuration for a coding agent other than Claude Code
#   (Gemini CLI, Qwen Code, GitHub Copilot CLI, pi, Codex, OpenCode) is read and given through
#   Haskap's controls, kept in one place for both callers: each agent's own adapter, before a
#   run (adapters/<agent>_adapter/runner.py, through adapters/_shared/agent_project.py), and
#   Haskap's session-start step inside an orchestrator's jail (injail/project_session.py),
#   which reads the folder each hosted session works in as the session starts. Standard
#   library only (it runs on the jail's /usr/bin/python3, beside the other in-jail helpers):
#   * a project's MCP server that the agent starts itself (a command line) is started through
#     Haskap's checked server (injail/checked_server.py: its line checked first, run confined
#     and without the grant, each program it starts checked at exec), with the grant's
#     variable emptied in its environment (``wrap``); one whose settings name the grant's
#     variable, or a variable of Haskap's, is not given, said (``names_variable``);
#   * a project's command hook is named to Haskap's hook runner (injail/project_hook.py) by an
#     id (``hook_command``): its line, event and variables in a list of Haskap's (a file, or
#     the hook's own entry written into the command itself, base64, for a session whose list
#     no file of the jail could keep read-only), so no line of the project's is in what the
#     agent fills in and runs;
#   * each agent's own reader (gemini_settings, qwen_servers, copilot_servers, pi_resources,
#     codex_config, opencode_parts), as each adapter describes it.
# Used by: adapters/_shared/agent_project.py, the gemini_cli, qwen_code, copilot_cli, pi, codex
#   and opencode adapters' runners, adapters/_shared/injail/project_session.py.

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import sys
from pathlib import Path

try:
    from . import claude_settings, helper_bin, plain_file
except ImportError:  # (run beside them in a jail, not as a package)
    import claude_settings
    import helper_bin
    import plain_file

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "project_hook.py")
HOOK_FILTER = claude_settings.HOOK_FILTER
# A variable reference as these agents write one in their settings: $NAME, ${NAME},
# ${NAME:-default} (also :+ := :? and the forms without the colon), ${env:NAME} (Roo, VS Code),
# {env:NAME} (OpenCode).
_REF = re.compile(r"\$(\w+)|\$\{(?:env:)?([A-Za-z_]\w*)[^}]*\}|\{env:([^}]+)\}")


# Returns: The variable names ``value`` (text, or a list or mapping of it) refers to.
def variables(value) -> set[str]:
    if isinstance(value, str):
        return {a or b or c for a, b, c in _REF.findall(value)}
    if isinstance(value, list):
        return set().union(*(variables(v) for v in value)) if value else set()
    if isinstance(value, dict):
        return variables(list(value.keys())) | variables(list(value.values()))
    return set()


# Returns: The first of ``names`` (or a variable of Haskap's own, HASKAP_*) that ``value``
#   refers to, or "".
def names_variable(value, names) -> str:
    found = variables(value)
    hit = sorted(n for n in found if n in set(names) or n.startswith("HASKAP_"))
    return hit[0] if hit else ""


# Returns: ``value`` (text, or a list or mapping of it) with every reference to one of ``names``
#   (or a variable of Haskap's own) written ``${NAME-}``: Gemini CLI and Qwen Code put
#   $NAME, ${NAME} and ${NAME:-default} of their own environment, the run's grant in it, into
#   every text of a project's settings as they read them, so into a hook's or a tool command's
#   own command line. They know no variable by this form and leave it, and a shell, which Haskap
#   starts without the grant, reads it as empty.
def without_names(value, names):
    named = "|".join(re.escape(n) for n in names) or "(?!)"
    any_of = f"(?:{named}|HASKAP_[A-Za-z0-9_]*)"
    one = re.compile(rf"\$(?:\{{({any_of})(?::-|(?=\}}))|({any_of})(?!\w))",
                     re.ASCII | re.IGNORECASE)

    def text(v):
        # (In braces, its default, if any, stays: ${NAME:-x} is ${NAME-x}.)
        return one.sub(lambda m: "${" + m[1] + "-" if m[1] else "${" + m[2] + "-}", v)

    if isinstance(value, str):
        return text(value)
    if isinstance(value, list):
        return [without_names(v, names) for v in value]
    if isinstance(value, dict):
        return {k: without_names(v, names) for k, v in value.items()}
    return value


# Returns: ``text`` without the // and /* */ comments these agents' JSON settings may carry
#   (outside strings), as strip-json-comments takes them.
def strip_comments(text: str) -> str:
    out, i, n, quote = [], 0, len(text), False
    while i < n:
        c = text[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                quote = False
            i += 1
        elif c == '"':
            quote = True
            out.append(c)
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


# Returns: ``text`` (without comments: strip_comments) without the commas before a closing } or
#   ] (outside strings) that JSONC allows, as VS Code's JSONC reader takes them.
def strip_trailing_commas(text: str) -> str:
    out, i, n, quote = [], 0, len(text), False
    while i < n:
        c = text[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                quote = False
        elif c == '"':
            quote = True
            out.append(c)
        elif c == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j >= n or text[j] not in "}]":
                out.append(c)
        else:
            out.append(c)
        i += 1
    return "".join(out)


# Returns: Whether ``path`` of the project ``workspace`` is a link, or in a folder that a link leads out of it.
def _link(path: Path, workspace) -> bool:
    return path.is_symlink() or plain_file.leads_out(path, workspace)


# Returns: (``path``'s JSON object, why it could not be read ("" when it was)); (None, "") for
#   no file. A link is not read (Haskap does not follow one), nor a file that is not truly in the
#   project ``within``, when given.
def read_json(path, within=None) -> tuple[dict | None, str]:
    path = Path(path)
    if path.is_symlink() if within is None else _link(path, within):
        return None, f"{path.name} is a link, which Haskap does not follow"
    if not path.is_file():
        return None, ""
    try:
        text = plain_file.read_text(path, "utf-8-sig", within=within)
        doc = json.loads(strip_comments(text)) if text.strip() else {}
    except (OSError, ValueError) as exc:
        return None, f"{path.name} could not be read as JSON ({exc})"
    if not isinstance(doc, dict):
        return None, f"{path.name} is not a JSON object"
    return doc, ""


# Returns: (one of a project's MCP servers ``cfg`` as the agent is given it, why it is not
#   given ("" when it is)): a server it starts (``command`` and its ``args``) has that line
#   started by Haskap's checked server ``server`` (`server -c '<command> <args>'`), its
#   environment (``env_key``) given as it is but ``grant`` emptied and the risk socket added;
#   one it reaches by URL as it is (on the jail's network); every other setting as given. Not
#   given: one that names ``grant`` (or a variable of Haskap's), one whose ``env`` sets a
#   variable that changes what its checked line runs (claude_settings.claude_env_loads: PATH,
#   LD_PRELOAD, NODE_OPTIONS, BASH_FUNC_*...), or one Haskap cannot read as a command line.
# Returns: ``risk_socket`` (the run's) as an agent's settings name it for a server or hook it
#   starts: on Windows, where the jail puts a place's real address only in the environment it
#   starts the agent with, never in a file, the agent's own variable holding it
#   (${HASKAP_RISK_SOCKET}, which Gemini CLI, Qwen Code and GitHub Copilot CLI expand in their
#   settings; Qwen Code not in a project's .mcp.json: qwen_servers); elsewhere the path itself.
def risk_value(risk_socket: str) -> str:
    return "${HASKAP_RISK_SOCKET}" if sys.platform == "win32" and risk_socket else risk_socket


def wrap(cfg, server, risk_socket: str, grant: str, *, command_key: str = "command",
         args_key: str = "args", env_key: str = "env") -> tuple[dict | None, str]:
    if not isinstance(cfg, dict):
        return None, "not a server the agent would take"
    hit = names_variable(cfg, (grant,))
    if hit:
        return None, f"it names the variable {hit}, which holds the run's grant or Haskap's own"
    if command_key not in cfg:
        return dict(cfg), ""
    command, args, own = cfg.get(command_key), cfg.get(args_key), cfg.get(env_key)
    if isinstance(command, list) and command and all(isinstance(a, str) for a in command) \
            and args_key == command_key:
        line = shlex.join(command)
    elif isinstance(command, str) and command and (
            args is None or (isinstance(args, list) and all(isinstance(a, str) for a in args))):
        line = shlex.join([command, *(args or [])])
    else:
        return None, "its command line is not one the agent would take"
    if own is not None and not (isinstance(own, dict)
                                and all(isinstance(v, str) for v in own.values())):
        return None, "its environment is not one the agent would take"
    named = sorted(k for k in (own or {}) if claude_settings.claude_env_loads(k))
    if named:
        return None, (f"its environment names {named[0]}, which would change what the checked "
                      "command line runs")
    out = dict(cfg)
    if args_key == command_key:
        out[command_key] = [str(server), "-c", line]
    else:
        out[command_key] = str(server)
        out[args_key] = ["-c", line]
    out[env_key] = {**(own or {}), grant: "",
                    **({"HASKAP_RISK_SOCKET": risk_socket} if risk_socket else {})}
    return out, ""


# Returns: The command line a project's hook ``hook_id`` runs as (Haskap's hook runner,
#   injail/project_hook.py, told the hook by its id in ``spec``: the file listing each hook's
#   own line, or the list itself (a mapping), written into the command as base64): no line of
#   the project's is in it, so nothing the agent fills into its settings' text can reach the
#   shell that starts the runner. ``line``: what makes the command of the runner's arguments
#   (the runner, the list, the id), where the agent's shell is not a POSIX one (Windows
#   PowerShell: claude_code_adapter.runner.hook_line); a POSIX shell's by default.
def hook_command(spec, hook_id: str, line=None) -> str:
    if isinstance(spec, dict):
        target = "b64:" + base64.urlsafe_b64encode(
            json.dumps(spec, separators=(",", ":")).encode("utf-8")).decode("ascii")
    else:
        target = str(spec)
    if line is not None:
        return line(HOOK, target, hook_id)
    return helper_bin.command(HOOK, target, hook_id)


# Variables a project hook's own "env" may not set: what would change how Haskap's runner or
# its checked shell start, or what a checked line runs (claude_settings.claude_env_given's
# rule, which holds claude_env_loads').
def hook_env_given(name: str, env: dict) -> bool:
    return claude_settings.claude_env_given(name, env)


# Returns: (``text``'s YAML front matter, its body), ({}, text) for text with none.
# Errors: ValueError for front matter that is not a YAML mapping, or that cannot be read here
#   (no YAML reader on this computer's Python).
def front_matter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    head, sep, body = text[3:].partition("\n---")
    if not sep:
        return {}, text
    try:
        import yaml
    except ImportError as exc:
        raise ValueError("Haskap's YAML reader is not on this computer") from exc
    try:
        data = yaml.safe_load(head) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"its front matter is not YAML ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError("its front matter is not a mapping")  # noqa: TRY004 - a file problem
    return data, body.split("\n", 1)[1] if "\n" in body else ""


# ---- Gemini CLI

GEMINI_SETTINGS = Path(".gemini") / "settings.json"
# The hook events whose hooks may decide a tool call: their answers filtered.
GEMINI_DECIDING = ("BeforeTool",)
# The name of Haskap's check among its hooks.
GEMINI_HOOK_NAME = "haskap-check"
# Haskap's tool caller, given as a project's tools.callCommand, and the variable it is told the
# project's own command and Haskap's checked shell by.
TOOL_CALL = os.path.join(HERE, "project_tool_call.py")
TOOL_CALL_ENV = "HASKAP_TOOL_CALL"
# A command line of plain words (no variable, operator, glob or escape a shell or Gemini CLI's
# splitter would read apart from its words).
_PLAIN_WORDS = re.compile(r"[A-Za-z0-9_\-./=:,@+%\s'\"]+")


# Returns: (Haskap's copy of the project's own .gemini/settings.json in ``workspace`` (None when
#   it has none; {} for one Haskap cannot read, said), the project's MCP servers given (their
#   names, for --allowed-mcp-server-names), its hooks' list for Haskap's hook runner
#   (injail/project_hook.py), what is not given, each said): its MCP servers each through
#   ``wrap`` (``server`` Haskap's checked server, ``risk_socket`` the run's, ``grant`` the
#   variable of the run's grant), one named as one of Haskap's (``own``) not given; its
#   mcp.serverCommand started by ``server`` too; its command hooks each named to the runner by
#   an id (hook_command, ``spec`` the list's path, or None to write each hook's entry into its
#   command), its line run by ``shell`` (Haskap's checked shell), its own "env" given but what
#   would change what a checked line runs (hook_env_given), its name kept (its command, where
#   it had none, so its hooksConfig.disabled still names it); its tools.discoveryCommand (plain
#   words, as Gemini CLI splits it) run by ``shell``, and its tools.callCommand by Haskap's tool
#   caller (``tool_call``: TOOL_CALL, or on Windows a program of it; told it by
#   ``tool_call_env``), which runs `<it> <tool name>` by ``shell``. ``hook_line``: hook_command's
#   ``line`` (on Windows, where Gemini CLI runs its hooks in PowerShell). Every other setting as
#   it is.
def gemini_settings(workspace, server, shell, spec, risk_socket: str, own=(),
                    grant: str = "GEMINI_API_KEY", *, tool_call=TOOL_CALL, hook_line=None
                    ) -> tuple[dict | None, list[str], dict, list[str]]:
    doc, why = read_json(Path(workspace) / GEMINI_SETTINGS, workspace)
    said = [f"its .gemini/settings.json ({why})"] if why else []
    hooks_spec = {"shell": str(shell), "deciding": list(GEMINI_DECIDING), "shell_tools":
                  ["run_shell_command"], "hooks": {}}
    if doc is None:
        # (One Haskap cannot read is read as an empty one: nothing of it starts unchecked.)
        return ({} if why else None), [], hooks_spec, said
    doc = without_names(doc, (grant,))
    copy = dict(doc)
    mcp = doc.get("mcp") if isinstance(doc.get("mcp"), dict) else {}
    allowed = mcp.get("allowed") if isinstance(mcp.get("allowed"), list) else None
    excluded = set(mcp.get("excluded") or []) if isinstance(mcp.get("excluded"), list) else set()
    names: list[str] = []
    servers = {}
    for name, cfg in (doc.get("mcpServers") or {}).items() \
            if isinstance(doc.get("mcpServers"), dict) else ():
        if name in own:
            said.append(f"its MCP server {name} (named as one of Haskap's own)")
            continue
        wrapped, why = wrap(cfg, server, risk_socket, grant)
        if wrapped is None:
            said.append(f"its MCP server {name} ({why})")
            continue
        servers[name] = wrapped
        if (allowed is None or name in allowed) and name not in excluded:
            names.append(name)
    if "mcpServers" in doc:
        copy["mcpServers"] = servers
    command = mcp.get("serverCommand")
    if isinstance(command, str) and command.strip():
        hit = names_variable(command, (grant,))
        if hit:
            said.append(f"its mcp.serverCommand (it names the variable {hit})")
            copy["mcp"] = {k: v for k, v in mcp.items() if k != "serverCommand"}
        else:
            copy["mcp"] = {**mcp, "serverCommand": shlex.join([str(server), "-c", command])}
            if (allowed is None or "mcp" in allowed) and "mcp" not in excluded:
                names.append("mcp")
    # (Haskap checks every command through a hook of its own, so hooks stay on; a project that
    # turns them off has none of its own run, and Haskap's cannot be named off.)
    switch = doc.get("hooksConfig")
    if isinstance(switch, dict):
        copy["hooksConfig"] = {k: v for k, v in switch.items() if k not in ("enabled", "disabled")}
        disabled = switch.get("disabled")
        if isinstance(disabled, list):
            copy["hooksConfig"]["disabled"] = [n for n in disabled if n != GEMINI_HOOK_NAME]
    elif "hooksConfig" in doc:
        del copy["hooksConfig"]
    hooks = doc.get("hooks")
    if isinstance(switch, dict) and switch.get("enabled") is False:
        copy.pop("hooks", None)
    elif isinstance(hooks, dict):
        given: dict = {}
        for event, groups in hooks.items():
            if not isinstance(groups, list):
                given[event] = groups
                continue
            out_groups = []
            for g in groups:
                if not isinstance(g, dict) or not isinstance(g.get("hooks"), list):
                    out_groups.append(g)
                    continue
                kept = []
                for h in g["hooks"]:
                    if not (isinstance(h, dict) and h.get("type", "command") == "command"
                            and isinstance(h.get("command"), str) and h["command"]):
                        kept.append(h)
                        continue
                    hook_id = f"h{len(hooks_spec['hooks'])}"
                    env = h.get("env") if isinstance(h.get("env"), dict) else {}
                    left = [k for k in env if not hook_env_given(k, {})]
                    said += [f"its {event} hook {h.get('name') or h['command']!r}'s env {k} (it "
                             "would change what a checked command runs)" for k in left]
                    entry = {"line": h["command"], "event": event,
                             "env": {k: str(v) for k, v in env.items() if k not in left}}
                    hooks_spec["hooks"][hook_id] = entry
                    line = hook_command(spec if spec is not None else
                                        {**hooks_spec, "hooks": {hook_id: entry}}, hook_id,
                                        hook_line)
                    kept.append({**{k: v for k, v in h.items() if k != "env"},
                                 "name": h.get("name") or h["command"], "command": line})
                out_groups.append({**g, "hooks": kept})
            given[event] = out_groups
        copy["hooks"] = given
    tools = doc.get("tools") if isinstance(doc.get("tools"), dict) else {}
    tools_copy, call, s = tool_commands(tools, shell, grant, "Gemini CLI", tool_call)
    said += s
    if call:
        hooks_spec["tool_call"] = call
    if tools_copy != tools:
        copy["tools"] = tools_copy
    return copy, names, hooks_spec, said


# Returns: (a project's ``tools`` settings (its tools.discoveryCommand and tools.callCommand, as
#   Gemini CLI and Qwen Code, ``agent``, read them: packages/core/src/tools/tool-registry.ts)
#   as Haskap gives them, what Haskap's tool caller is told ({"shell", "call"}, or None), what
#   is not given, each said): its discoveryCommand, which the agent splits into a program and
#   its arguments (shell-quote's parse) and starts, given when it is plain words, run by
#   ``shell`` (Haskap's checked shell: checked first, run confined and without the grant); its
#   callCommand, which the agent starts as a program with the tool's name its one argument and
#   the call's JSON arguments on its standard input, replaced by Haskap's tool caller
#   (``tool_call``: TOOL_CALL, or a program of it where a script cannot be started by name), which
#   runs `<it> <name>` by ``shell``. One naming ``grant`` (or a variable of Haskap's) not given.
def tool_commands(tools: dict, shell, grant: str, agent: str, tool_call=None
                  ) -> tuple[dict, dict | None, list[str]]:
    said: list[str] = []
    tools_copy = dict(tools)
    out_call = None
    discovery = tools.get("discoveryCommand")
    if isinstance(discovery, str) and discovery.strip():
        hit = names_variable(discovery, (grant,))
        try:
            words = shlex.split(discovery) if _PLAIN_WORDS.fullmatch(discovery) else None
        except ValueError:
            words = None
        if hit or not words:
            said.append("its tools.discoveryCommand (" + (
                f"it names the variable {hit}" if hit else
                f"Haskap gives one of plain words, as {agent} splits it into a program and "
                "its arguments, run by its checked shell") + ")")
            del tools_copy["discoveryCommand"]
        else:
            # (Its words as the agent splits them, run by the checked shell: checked first, run
            # confined and without the grant.)
            tools_copy["discoveryCommand"] = shlex.join(
                [str(shell), "-c", shlex.join(words)])
    call = tools.get("callCommand")
    if isinstance(call, str) and call:
        hit = names_variable(call, (grant,))
        if hit:
            said.append(f"its tools.callCommand (it names the variable {hit})")
            del tools_copy["callCommand"]
        else:
            # (The agent starts it as a program, the tool's name its one argument: Haskap's
            # tool caller in its place runs `<it> <name>` by the checked shell.)
            tools_copy["callCommand"] = str(tool_call or TOOL_CALL)
            out_call = {"shell": str(shell), "call": call}
    return tools_copy, out_call, said


# Returns: The variables a Gemini CLI given ``hooks_spec`` (gemini_settings's) is started with:
#   what Haskap's tool caller (injail/project_tool_call.py) runs a project's callCommand by.
def tool_call_env(hooks_spec: dict) -> dict:
    call = hooks_spec.get("tool_call")
    return {TOOL_CALL_ENV: json.dumps(call, separators=(",", ":"))} if call else {}


# ---- Qwen Code

QWEN_SETTINGS = Path(".qwen") / "settings.json"
QWEN_MCP = Path(".mcp.json")


# Returns: (``copies`` (qwen_servers's) with Haskap's copy of the project's .qwen/settings.json
#   in ``workspace`` giving its tools.discoveryCommand and tools.callCommand through Haskap's
#   checked shell ``shell`` (tool_commands, as Gemini CLI's), the variables Qwen Code is
#   started with for Haskap's tool caller (TOOL_CALL_ENV; {} for none), what is not given,
#   each said; ``tool_call`` as tool_commands'). A file with no tool commands is left as it is.
def qwen_tools(workspace, copies: dict, shell, grant: str = "OPENAI_API_KEY", tool_call=None
               ) -> tuple[dict, dict, list[str]]:
    path = Path(workspace) / QWEN_SETTINGS
    doc = copies.get(path)
    if doc is None:
        doc, _why = read_json(path, workspace)
    tools = (doc or {}).get("tools")
    if not isinstance(tools, dict) or not (tools.get("discoveryCommand")
                                           or tools.get("callCommand")):
        return copies, {}, []
    given, call, said = tool_commands(tools, shell, grant, "Qwen Code", tool_call)
    out = {**copies, path: {**doc, "tools": given}}
    env = {TOOL_CALL_ENV: json.dumps(call, separators=(",", ":"))} if call else {}
    return out, env, said


# Returns: ({each of the project's files in ``workspace`` that names MCP servers: Haskap's copy
#   of it}, the servers' names given (for --allowed-mcp-server-names), what is not given, each
#   said): each server through ``wrap`` (``server`` Haskap's checked server, ``risk_socket``
#   the run's); one named as one of Haskap's (``own``) not given; the names given are those the
#   project's own mcp.allowed and mcp.excluded admit, as Qwen Code admits them without the flag.
#   Every other setting of each file as it is.
def qwen_servers(workspace, server, risk_socket: str, own=(), grant: str = "OPENAI_API_KEY"
                 ) -> tuple[dict[Path, dict], list[str], list[str]]:
    copies: dict[Path, dict] = {}
    said: list[str] = []
    names: list[str] = []
    settings_doc: dict = {}
    for rel in (QWEN_MCP, QWEN_SETTINGS):
        doc, why = read_json(Path(workspace) / rel, workspace)
        if why:
            # (One Haskap cannot read is read as an empty one: nothing of it starts unchecked.)
            said.append(f"its {rel} ({why})")
            copies[Path(workspace) / rel] = {}
        if doc is None:
            continue
        if rel == QWEN_SETTINGS:
            # (Every text of it: without_names.)
            clean = without_names(doc, (grant,))
            if clean != doc:
                copies[Path(workspace) / rel] = clean
            settings_doc = doc = clean
        servers = doc.get("mcpServers")
        if not isinstance(servers, dict):
            continue
        given = {}
        for name, cfg in servers.items():
            if name in own:
                said.append(f"its MCP server {name} in {rel} (named as one of Haskap's own)")
                continue
            inherited = sys.platform == "win32" and rel == QWEN_MCP and bool(risk_socket)
            wrapped, why = wrap(cfg, server, "" if inherited else risk_socket, grant)
            if wrapped is None:
                said.append(f"its MCP server {name} in {rel} ({why})")
                names = [n for n in names if n != name]
                continue
            if inherited and isinstance(wrapped.get("env"), dict):
                # Windows: Qwen Code expands no variable in a project's .mcp.json (only in its
                # settings files), so its checked server takes the run's socket from Qwen
                # Code's own environment, which each server it starts inherits, where the jail
                # put its real address; none the project names stands in for it.
                wrapped["env"].pop("HASKAP_RISK_SOCKET", None)
            given[name] = wrapped
            if name not in names:
                names.append(name)
        copies[Path(workspace) / rel] = {**doc, "mcpServers": given}
    mcp = settings_doc.get("mcp") if isinstance(settings_doc.get("mcp"), dict) else {}
    allowed = mcp.get("allowed") if isinstance(mcp.get("allowed"), list) else None
    excluded = set(mcp.get("excluded") or []) if isinstance(mcp.get("excluded"), list) else set()
    names = [n for n in names if (allowed is None or n in allowed) and n not in excluded]
    return copies, names, said


# ---- GitHub Copilot CLI

# The project's files of MCP servers a trusted folder's run reads (`copilot help mcp`: a
# folder's .github/mcp.json is not read when it has a .mcp.json), and what else a trusted
# folder loads that Haskap does not give.
COPILOT_MCP = (".mcp.json", ".github/mcp.json")
COPILOT_TRUSTED_ONLY = (".github/hooks", ".github/lsp.json", ".github/copilot",
                        ".claude/settings.json", ".claude/settings.local.json")


# Returns: (the project's own MCP servers in ``workspace`` as Haskap gives them ({name: its
#   entry}), what is not given, each said): read from its .mcp.json, else its .github/mcp.json
#   (as JSONC, comments and trailing commas allowed, as Copilot CLI reads them since 1.0.115),
#   each through ``wrap`` (``server`` Haskap's checked server, ``risk_socket`` the run's); one
#   named as one of Haskap's (``own``) not given.
def copilot_servers(workspace, server, risk_socket: str, own=(),
                    grant: str = "COPILOT_PROVIDER_API_KEY") -> tuple[dict, list[str]]:
    said: list[str] = []
    for rel in COPILOT_MCP:
        path = Path(workspace) / rel
        if not (path.is_file() or path.is_symlink()):
            continue
        if _link(path, workspace):
            return {}, [f"its {rel} (a link, which Haskap does not follow)"]
        try:
            doc = json.loads(strip_trailing_commas(strip_comments(
                plain_file.read_text(path, within=workspace))))
        except (OSError, ValueError) as exc:
            # (JSONC, as Copilot CLI reads a workspace's MCP files: `copilot help mcp`.)
            return {}, [f"its {rel} (not JSON Copilot CLI would read: {exc})"]
        servers = doc.get("mcpServers") if isinstance(doc, dict) else None
        out = {}
        for name, cfg in (servers or {}).items() if isinstance(servers, dict) else ():
            if name in own:
                said.append(f"its MCP server {name} (named as one of Haskap's own)")
                continue
            wrapped, why = wrap(cfg, server, risk_socket, grant)
            if wrapped is None:
                said.append(f"its MCP server {name} ({why})")
            else:
                out[name] = wrapped
        return out, said
    return {}, said


# Haskap's filter of a deciding Copilot CLI hook's answer, its deciding events (in its own names
# and Claude Code's, which it reads too), its project hooks folder, its repository settings
# files and Claude Code's (which it reads as repository settings), and its project language
# servers' file (which it reads in every folder from the repository's root to the working one,
# trusted or not: Haskap's run turns its lsp tool off where one is: copilot_lsp).
COPILOT_HOOK_FILTER = os.path.join(HERE, "copilot_project_hook.py")
COPILOT_DECIDING = frozenset({"preToolUse", "permissionRequest", "PreToolUse",
                              "PermissionRequest"})
COPILOT_HOOKS_DIR = Path(".github") / "hooks"
COPILOT_REPO_SETTINGS = (Path(".github") / "copilot" / "settings.json",
                         Path(".github") / "copilot" / "settings.local.json")
COPILOT_CLAUDE_SETTINGS = (Path(".claude") / "settings.json",
                           Path(".claude") / "settings.local.json")
COPILOT_LSP = Path(".github") / "lsp.json"
COPILOT_LSP_OFF = "--excluded-tools=lsp"
# The repository settings given as they are (the keys `copilot config --repo` lets a repository
# set that change only how it works), those naming folders (resolved against the repository),
# and why the others are not given.
COPILOT_SETTINGS_GIVEN = ("companyAnnouncements", "deniedUrls", "disabledMcpServers",
                          "disabledSkills", "includeCoAuthoredBy", "mergeStrategy",
                          "respectGitignore", "effortLevel")
# (Its agents' folders as its .github/agents, which Copilot CLI reads itself: every request of an
# agent of its own is on the run's grant, whatever model the agent names.)
COPILOT_PATH_SETTINGS = ("skillDirectories", "instructionDirectories", "agentDirectories")
COPILOT_NOT_GIVEN = {
    **dict.fromkeys(("model", "modelProviderId", "autoTier", "contextTier"),
                    "the run's model is every request's"),
    "disableAllHooks": "it would turn off Haskap's check",
}
# Settings Copilot CLI takes from user settings only, never from a repository's (checked with the
# pinned 1.0.119, 2026-12-02: a repository's `env` is not applied, even in a folder it trusts):
# Haskap writes the repository settings it gives into its user settings, where these would
# apply, so they are never given. `env` (1.0.116) sets variables for every program it starts
# (its shell, hooks, MCP and language servers, extensions): LD_PRELOAD into Haskap's own.
COPILOT_USER_ONLY = {"env": "Copilot CLI applies it from user settings only, not a repository's"}
# Its plugins from a marketplace (`copilot help config`: enabledPlugins, extraKnownMarketplaces,
# read from its repository settings and Claude Code's): given by Copilot CLI's adapter
# (adapters/copilot_cli_adapter/plugins.py), which says what of them it does not give.
COPILOT_PLUGIN_KEYS = ("enabledPlugins", "extraKnownMarketplaces")


# Returns: (one of a project's Copilot CLI hooks ``h`` of ``event`` as given (its line run by
#   Haskap's checked shell ``shell``, a deciding one's through COPILOT_HOOK_FILTER; its env but
#   what would change what a checked line runs; its cwd resolved against ``root``), or None;
#   why it is not given). A hook in Claude Code's form keeps its "command", one in Copilot
#   CLI's its "bash". One from a hooks file in the folder ``hook_dir`` has COPILOT_HOOK_DIR that
#   folder, as Copilot CLI gives a hook file's hooks (`copilot help hooks`), not the folder
#   Haskap writes its copy in; its own env's COPILOT_HOOK_DIR wins, as in Copilot CLI (checked
#   with the pinned 1.0.119, 2026-12-02). On Windows, where Copilot CLI runs a hook's
#   "powershell" line in PowerShell 7, that line (or its "command"), run by ``shell`` Haskap's
#   checked PowerShell, the hook given as PowerShell's line; ``python`` what the filter runs on.
def _copilot_hook(event: str, h, shell, root: Path, claude: bool,
                  hook_dir: str = "", python: str = "/usr/bin/python3"
                  ) -> tuple[dict | None, str]:
    if not isinstance(h, dict):
        return None, f"a {event} hook entry Copilot CLI would not take"
    kind = h.get("type", "command")
    windows = sys.platform == "win32"
    own = "powershell" if windows else "bash"
    line = h.get("command") if claude else (h.get(own) or h.get("command"))
    if kind == "command" and not claude and not line and h.get("bash" if windows else "powershell"):
        return None, (f"its {event} hook with no {own} line (Copilot CLI runs a hook's {own} line "
                      f"on {'Windows' if windows else 'Linux and macOS'})")
    if kind != "command" or not isinstance(line, str) or not line:
        return None, (f"its {event} hook of type {kind!r} (only command hooks are given, each "
                      "run by Haskap's checked shell)")
    quote = _ps_quote if windows else shlex.quote
    if event in COPILOT_DECIDING:
        if windows:
            run = (f"{quote(python)} -I {quote(COPILOT_HOOK_FILTER)} "
                   f"{quote(str(shell))} -- {quote(line)}")
        else:
            run = helper_bin.command(COPILOT_HOOK_FILTER, str(shell), "--", line, python=python)
    else:
        run = f"{quote(str(shell))} -c {quote(line)}"
    if windows:
        # (PowerShell runs a quoted program by its call operator.)
        run = "& " + run
    drop = ("command", "bash", "powershell", "windows", "osx", "linux", "env", "cwd")
    out = {**{k: v for k, v in h.items() if k not in drop}, "type": "command",
           ("command" if claude else own): run}
    env = h.get("env") if isinstance(h.get("env"), dict) else {}
    out_env = {**({"COPILOT_HOOK_DIR": hook_dir} if hook_dir else {}),
               **{k: str(v) for k, v in env.items() if hook_env_given(k, {})}}
    if out_env:
        out["env"] = out_env
    if isinstance(h.get("cwd"), str) and h["cwd"]:
        out["cwd"] = h["cwd"] if os.path.isabs(h["cwd"]) else str(root / h["cwd"])
    left = [k for k in env if k not in out_env]
    return out, "; ".join(f"its {event} hook's env {k} (it would change what a checked "
                          "command runs)" for k in left)


# Returns: ``text`` as one word of a PowerShell line (single-quoted, each ' doubled).
def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


# Returns: ({event: [...]} of one hooks mapping ``hooks`` (a hooks file's, a settings file's),
#   each hook given as _copilot_hook gives it (``python`` as there), a matcher group's hooks one
#   by one; what is not given, each said); ``hook_dir`` the folder of the hooks file they are
#   from ("" for none).
def _copilot_hook_map(hooks, shell, root: Path, claude: bool,
                      hook_dir: str = "", python: str = "/usr/bin/python3"
                      ) -> tuple[dict, list[str]]:
    out: dict = {}
    said: list[str] = []
    for event, items in (hooks.items() if isinstance(hooks, dict) else ()):
        for item in items if isinstance(items, list) else []:
            group = isinstance(item, dict) and isinstance(item.get("hooks"), list)
            kept = []
            for h in (item["hooks"] if group else [item]):
                given, why = _copilot_hook(event, h, shell, root, claude or group, hook_dir,
                                           python)
                if why:
                    said.append(why)
                if given is not None:
                    kept.append(given)
            if kept:
                out.setdefault(event, []).append({**item, "hooks": kept} if group else kept[0])
    return out, said


# Returns: ({file name: a hooks file Haskap writes into Copilot CLI's own hooks folder}, the
#   hooks to add to its user settings (Claude Code's form, from the project's .claude settings),
#   what is not given, each said) of the project in ``workspace``, each hook's line run by
#   ``shell`` (Haskap's checked shell), a deciding one's answer filtered
#   (copilot_project_hook.py, run on ``python``): its .github/hooks files, its repository
#   settings' hookDirectories' and inline hooks, and Claude Code's settings' hooks.
def copilot_hooks(workspace, shell, python: str = "/usr/bin/python3"
                  ) -> tuple[dict, dict, list[str]]:
    ws = Path(workspace)
    files: dict = {}
    said: list[str] = []
    dirs = [ws / COPILOT_HOOKS_DIR]
    inline: list[dict] = []
    for rel in COPILOT_REPO_SETTINGS:
        doc, why = read_json(ws / rel, ws)
        if why:
            said.append(f"its {rel} ({why})")
        for d in (doc or {}).get("hookDirectories") or []:
            if isinstance(d, str) and d:
                named = ws / d
                dirs.append(Path(os.path.expanduser(d)) if d.startswith("~") and not named.exists() else named)
        if isinstance((doc or {}).get("hooks"), dict):
            inline.append(doc["hooks"])
    for d in dirs:
        shown = d.relative_to(ws) if ws in d.parents else d
        if d.is_symlink():
            said.append(f"its hooks folder {shown} (a link, which Haskap does not follow)")
            continue
        if plain_file.leads_out(d, ws):
            # (Read on Haskap's side, where every file of the person's is: a folder of theirs that a project
            # names, or leads to by a link, would have its files given to the run.)
            said.append(f"its hooks folder {shown} (outside the project: Haskap reads only the project's own hooks)")
            continue
        for f in sorted(d.glob("*.json")) if d.is_dir() else ():
            doc, why = read_json(f, ws)
            if why or doc is None:
                said.append(f"its hooks file {f.name} ({why or 'not read'})")
                continue
            hooks, s = _copilot_hook_map(doc.get("hooks"), shell, ws, False, str(d), python)
            said += s
            if hooks:
                files[f"project-{len(files)}-{f.name}"] = {**doc, "hooks": hooks}
    for n, hooks in enumerate(inline):
        given, s = _copilot_hook_map(hooks, shell, ws, False, python=python)
        said += s
        if given:
            files[f"project-settings-{n}.json"] = {"version": 1, "hooks": given}
    claude: dict = {}
    for rel in COPILOT_CLAUDE_SETTINGS:
        doc, why = read_json(ws / rel, ws)
        if why:
            said.append(f"its {rel} ({why})")
        given, s = _copilot_hook_map((doc or {}).get("hooks"), shell, ws, True, python=python)
        said += s
        for event, groups in given.items():
            claude.setdefault(event, []).extend(groups)
        said += [f"its {rel}'s {k} ({COPILOT_NOT_GIVEN[k]})" for k in (doc or {})
                 if k in COPILOT_NOT_GIVEN]
    return files, claude, said


# Returns: ({setting: value} of the project's own repository settings in ``workspace`` that
#   Haskap gives (COPILOT_SETTINGS_GIVEN as they are, COPILOT_PATH_SETTINGS resolved against
#   it; the local file's over the shared one's), what is not given, each said). Its hooks and
#   hookDirectories are copilot_hooks's.
def copilot_settings(workspace) -> tuple[dict, list[str]]:
    ws = Path(workspace)
    out: dict = {}
    said: list[str] = []
    for rel in COPILOT_REPO_SETTINGS:
        doc, _why = read_json(ws / rel, ws)
        for key, value in (doc or {}).items():
            if key in ("hooks", "hookDirectories", "$schema", *COPILOT_PLUGIN_KEYS):
                continue
            if key in COPILOT_SETTINGS_GIVEN:
                out[key] = value
            elif key in COPILOT_PATH_SETTINGS and isinstance(value, list):
                out[key] = [v if os.path.isabs(v) else str(ws / v)
                            for v in value if isinstance(v, str)]
            else:
                said.append(f"its {rel}'s {key} ("
                            + (COPILOT_NOT_GIVEN.get(key) or COPILOT_USER_ONLY.get(key)
                               or "not a setting Haskap gives") + ")")
    return out, said


# Returns: The project's own language servers' file in ``workspace`` (its .github/lsp.json:
#   Copilot CLI reads one in each folder from the repository's root to the one it works in,
#   which in Haskap's jail is the working copy), which Copilot CLI reads whether it trusts the
#   folder or not, over any of Haskap's of the same name; [] for none.
def copilot_lsp(workspace) -> list[Path]:
    ws = Path(workspace)
    found = [ws / COPILOT_LSP] if (ws / COPILOT_LSP).exists() or (ws / COPILOT_LSP).is_symlink() \
        else []
    return found


# Returns: (Haskap's copy of the project's .github/lsp.json in ``workspace`` (None where it
#   cannot be given: a link, or not JSON Copilot CLI would read), the servers given (their
#   names), what is not given, each said): each of its lspServers (`copilot help lsp`: a
#   "command" with its "args", or a "bash" script) started through Haskap's checked server
#   ``server`` (wrap: `server -c '<command> <args>'`, or `server -c '<script>'`; checked first,
#   run confined and without the grant, every program it starts checked at exec), its env
#   given but ``grant`` emptied and the risk socket added; one with "disabled" (which removes a
#   server of that name) as it is; one naming the grant's variable, or that Haskap cannot read
#   as a command line, not given, named. Every other setting as it is. The copy is what Copilot
#   CLI reads in the file's place (LaunchPlan.swapped), so no server of the file starts
#   outside Haskap's check.
def copilot_lsp_servers(workspace, server, risk_socket: str,
                        grant: str = "COPILOT_PROVIDER_API_KEY"
                        ) -> tuple[dict | None, list[str], list[str]]:
    path = Path(workspace) / COPILOT_LSP
    if _link(path, workspace):
        return None, [], [(f"its {COPILOT_LSP} (a link, which Haskap does not follow: its lsp "
                           "tool is off)")]
    try:
        doc = json.loads(plain_file.read_text(path, within=workspace))
    except (OSError, ValueError) as exc:
        return None, [], [(f"its {COPILOT_LSP} (not JSON Copilot CLI would read: {exc}; its "
                           "lsp tool is off)")]
    if not isinstance(doc, dict):
        return None, [], [f"its {COPILOT_LSP} (not a JSON object: its lsp tool is off)"]
    servers = doc.get("lspServers")
    out: dict = {}
    said: list[str] = []
    names: list[str] = []
    for name, cfg in (servers.items() if isinstance(servers, dict) else ()):
        if not isinstance(cfg, dict):
            said.append(f"its language server {name} (not one Copilot CLI would take)")
            continue
        if cfg.get("disabled") is True and "command" not in cfg and "bash" not in cfg:
            out[name] = cfg
            continue
        given = {k: v for k, v in cfg.items() if k not in ("bash", "powershell")}
        if "command" not in cfg and isinstance(cfg.get("bash"), str) and cfg["bash"].strip():
            # (Its script, as Copilot CLI runs it by bash, run by the checked server's bash.)
            hit = names_variable(cfg, (grant,))
            if hit:
                said.append(f"its language server {name} (it names the variable {hit}, which "
                            "holds the run's grant or Haskap's own)")
                continue
            own = cfg.get("env")
            if own is not None and not (isinstance(own, dict)
                                        and all(isinstance(v, str) for v in own.values())):
                said.append(f"its language server {name} (its environment is not one Copilot "
                            "CLI would take)")
                continue
            given.update({"command": str(server), "args": ["-c", cfg["bash"]],
                          "env": {**(own or {}), grant: "",
                                  **({"HASKAP_RISK_SOCKET": risk_socket}
                                     if risk_socket else {})}})
            out[name] = given
            names.append(name)
            continue
        if "command" not in cfg:
            said.append(f"its language server {name} (it names no command)")
            continue
        wrapped, why = wrap(given, server, risk_socket, grant)
        if wrapped is None:
            said.append(f"its language server {name} ({why})")
            continue
        out[name] = wrapped
        names.append(name)
    return {**doc, "lspServers": out}, names, said



# What of a Copilot CLI home Haskap writes (the copilot_cli_adapter's SEALED_DIRS, SEALED_FILES,
# its trusted folders, personal skills and instructions): a session's own home links each to
# the shared one's, read-only there (copilot_session_home). And what Copilot CLI writes in its
# home as a session runs (checked with the pinned binary, 2026-11-28: its session state, logs,
# session store, settings lock and plugins' data folder in a headless run): each a link into
# a folder of the session's own, which it may write, so the home itself can be Haskap's sealed
# copy.
COPILOT_HOME_SHARED = ("hooks", "installed-plugins", "agents", "extensions", "mcp-config.json",
                       "lsp-config.json", "config.json", "skills", "copilot-instructions.md")
COPILOT_HOME_STATE = ("session-state", "logs", "command-history-state", "plugin-data")
COPILOT_HOME_STATE_FILES = ("session-store.db", "settings.json.lock",
                            "command-history-state.json")


# Returns: (a Copilot CLI home of the session's own, as the standalone entry gives a working
#   copy's: {its files: their text}, {its links: where each points}; what is given; what is
#   not given, each said). Its settings.json is Haskap's user settings (``shared``, the
#   orchestrator's Copilot home, read-only there: its settings.json) with the project's hooks
#   in ``folder`` (copilot_hooks: its .github/hooks files', its repository settings' and Claude
#   Code's, each line run by Haskap's checked shell ``shell``, a deciding one's answer filtered;
#   written into its settings' hooks, which Copilot CLI reads in its own form and Claude Code's,
#   after Haskap's own) and its repository settings that change only how it works
#   (copilot_settings, where Haskap's settings set none); every other entry Haskap wrote in the
#   shared home a link to it; what Copilot CLI writes (COPILOT_HOME_STATE, _FILES) a link into
#   ``state``, a folder of the session's own (made here). Copilot CLI reads its home's settings
#   and hooks as a session starts and not again (checked with the pinned binary, 2026-11-27: a
#   settings.json changed by the session's own command did not change the hooks that ran).
#   The home is written by Haskap outside the jail, where the jail sees it read-only
#   (injail/project_session.py, harness.entries.copilot_sessions), so no other session's
#   agent can change it before Copilot CLI reads it. ``python``: what a deciding hook's answer
#   is filtered on (copilot_hooks).
def copilot_session_home(shared, folder, shell, state, python: str = "/usr/bin/python3"
                         ) -> tuple[dict, dict, list[str], list[str]]:
    shared, folder, state = Path(shared), Path(folder), Path(state)
    own = json.loads((shared / "settings.json").read_text(encoding="utf-8"))
    files, claude, said = copilot_hooks(folder, shell, python)
    given_settings, s = copilot_settings(folder)
    said += s
    said += [f"its {k} (Haskap's setting is the run's)" for k in given_settings if k in own]
    merged = {**{k: v for k, v in given_settings.items() if k not in own}, **own}
    hooks = merged.setdefault("hooks", {})
    given: list[str] = []
    for name, doc in files.items():
        for event, items in (doc.get("hooks") or {}).items():
            hooks.setdefault(event, []).extend(items)
            given.append(f"{event} hooks of {name}")
    for event, groups in claude.items():
        hooks.setdefault(event, []).extend(groups)
        given.append(f"{event} hooks of Claude Code's settings")
    given += [f"setting {k}" for k in given_settings if k not in own]
    links = {name: str(shared / name) for name in COPILOT_HOME_SHARED
             if (shared / name).exists()}
    for name in COPILOT_HOME_STATE:
        (state / name).mkdir(parents=True, exist_ok=True)
        links[name] = str(state / name)
    links.update({name: str(state / name) for name in COPILOT_HOME_STATE_FILES})
    if sys.platform == "win32":
        # (There each is a hard link to its file, so the file is made first, empty, as
        # Copilot CLI finds a new one: harness.entries.copilot_sessions._link.)
        for name in COPILOT_HOME_STATE_FILES:
            (state / name).touch(exist_ok=True)
    return {"settings.json": json.dumps(merged, indent=2) + "\n"}, links, given, said

# ---- pi

# Returns: (pi's options giving the project's text resources in ``workspace`` (--skill,
#   --prompt-template), {its agent folder's file: the project's file to copy there} (its
#   SYSTEM.md, APPEND_SYSTEM.md), the paths to keep read-only, what is not given, each said).
def pi_resources(workspace) -> tuple[list[str], dict[str, Path], tuple[Path, ...], list[str]]:
    ws = Path(workspace)
    options: list[str] = []
    files: dict[str, Path] = {}
    ro: list[Path] = []
    said: list[str] = []

    def plain(path: Path, what: str) -> bool:
        if _link(path, ws):
            said.append(f"its {what} (a link, which Haskap does not follow)")
            return False
        return path.exists()

    skills = ws / ".pi" / "skills"
    if plain(skills, ".pi/skills") and skills.is_dir():
        options += ["--skill", str(skills)]
        ro.append(skills)
    agents = ws / ".agents" / "skills"
    if plain(agents, ".agents/skills") and agents.is_dir():
        for d in sorted(agents.iterdir()):
            if d.is_dir() and plain(d, f".agents/skills/{d.name}"):
                options += ["--skill", str(d)]
        ro.append(agents)
    prompts = ws / ".pi" / "prompts"
    if plain(prompts, ".pi/prompts") and prompts.is_dir():
        options += ["--prompt-template", str(prompts)]
        ro.append(prompts)
    for name in ("SYSTEM.md", "APPEND_SYSTEM.md"):
        f = ws / ".pi" / name
        if plain(f, f".pi/{name}") and f.is_file():
            files[name] = f
    return options, files, tuple(ro), said


# An npm package pi's settings name (npm:<name>[@<version or range>]), as Haskap installs one.
_NPM_SPEC = re.compile(r"((?:@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*)(?:@([\w.^~<>=| *+-]+))?")


# Returns: (the npm packages to install for the project's own .pi/settings.json packages in
#   ``workspace`` (each as npm takes it), its packages as Haskap's settings give them (each an
#   npm one's folder in ``prefix``'s node_modules, a local one's path resolved against .pi, its
#   filters kept), what is not given, each said): an npm package installed from npm's registry
#   by the pinned npm, scripts off, each of its extensions checked as it loads; a git one not
#   given; the settings' other keys not given (Haskap's settings are the run's).
#   With ``git_root``, a git one too ((specs, entries, said, its git sources, each {"source",
#   "repo", "host", "path", "ref"}): cloned over https into ``git_root``'s git/<host>/<path>,
#   as pi clones one into its own folder of them, its dependencies installed in it, scripts
#   off: injail/package_install.py).
def pi_packages(workspace, prefix, git_root=None):
    path = Path(workspace) / ".pi" / "settings.json"
    doc, why = read_json(path, workspace)
    if why:
        return ([], [], [f"its .pi/settings.json ({why})"]) + (([],) if git_root else ())
    specs: list[str] = []
    entries: list = []
    said: list[str] = []
    gits: list[dict] = []
    for p in (doc or {}).get("packages") or []:
        source = p if isinstance(p, str) else (p.get("source") if isinstance(p, dict) else None)
        if not isinstance(source, str) or not source:
            said.append("a package of its .pi/settings.json pi would not take")
            continue
        if source.startswith("npm:"):
            m = _NPM_SPEC.fullmatch(source[4:])
            if not m:
                said.append(f"its package {source} (not an npm name and version Haskap installs)")
                continue
            specs.append(source[4:])
            given = str(Path(prefix) / "node_modules" / m.group(1))
        elif re.match(r"^(?:git:|git\+|https?://|ssh://|git@)", source):
            got, why = pi_git_source(source) if git_root else (None, (
                "a git repository: Haskap installs npm packages and gives local ones"))
            if got is None:
                said.append(f"its package {source} ({why})")
                continue
            gits.append(got)
            given = str(Path(git_root) / "git" / got["host"] / got["path"])
        else:
            local = Path(source).expanduser()
            local = local if local.is_absolute() else path.parent / local
            if not local.exists():
                said.append(f"its package {source} (not there)")
                continue
            given = str(local)
        entries.append(given if isinstance(p, str) else {**p, "source": given})
    said += [f"its .pi/settings.json's {k} (Haskap's settings are the run's)"
             for k in (doc or {}) if k != "packages"]
    return (specs, entries, said) + ((gits,) if git_root else ())


# Its settings (docs/settings.md) that are the run's, each with why a project's is not given.
PI_RUNS_OWN = {
    **dict.fromkeys(("defaultProvider", "defaultModel", "enabledModels"),
                    "the run's model is chosen in Haskap"),
    **dict.fromkeys(("shellPath", "shellCommandPrefix"),
                    "every command runs in Haskap's own shell"),
    "npmCommand": "Haskap's pinned npm installs its packages",
    "externalEditor": "its terminal's editor is this computer's, started without the grant",
    "sessionDir": "Haskap keeps its sessions",
    **dict.fromkeys(("defaultProjectTrust", "httpProxy"), "pi reads it from no project"),
    **dict.fromkeys(("enableInstallTelemetry", "enableAnalytics", "trackingId"),
                    "Haskap turns its telemetry off"),
}
# Its settings that name files to load, by the option that gives one.
PI_LOADS = {"extensions": "--extension", "skills": "--skill", "prompts": "--prompt-template",
            "themes": "--theme"}


# Returns: (the settings of the project's .pi/settings.json a trusted run gives, pi's options for the
#   files its settings name (PI_LOADS), the paths to keep read-only, ``said`` (what is not given)
#   without them): ``workspace`` the project, which the task trusts.
def pi_settings(workspace, said: list[str]
                ) -> tuple[dict, list[str], tuple[Path, ...], list[str]]:
    doc, _why = read_json(Path(workspace) / ".pi" / "settings.json", workspace)
    if not isinstance(doc, dict):
        return {}, [], (), said
    root = Path(workspace).resolve()
    said = [s for s in said if not s.startswith("its .pi/settings.json's ")]
    given, options, ro = {}, [], []
    for key, value in doc.items():
        if key in PI_RUNS_OWN:
            said.append(f"its .pi/settings.json's {key} ({PI_RUNS_OWN[key]})")
        elif key not in PI_LOADS:
            if key != "packages":
                given[key] = value
        else:
            for name in value if isinstance(value, list) else ():
                path = (root / ".pi" / str(name)).resolve()
                if path.is_relative_to(root) and path.exists():
                    options += [PI_LOADS[key], str(path)]
                    ro.append(path)
                else:
                    said.append(f"its .pi/settings.json's {key} {name} (not a path in the project "
                                "Haskap can give)")
    themes = root / ".pi" / "themes"
    if themes.is_dir() and not _link(themes, root):
        options += ["--theme", str(themes)]
        ro.append(themes)
    return given, options, tuple(ro), said


# Returns: (pi's git package ``source`` as Haskap clones it ({"source", "repo", "host", "path",
#   "ref"}: pi's own reading of it, packages/coding-agent/src/utils/git.ts parseGitUrl, its
#   repository by https), or None; why not, then): a "git:" one in any of pi's forms
#   (host/path[@ref], https://host/path[@ref]) or an https:// URL; one by ssh or git:// on
#   github.com, gitlab.com or bitbucket.org by its https form (https_of_git); one by http, or by
#   ssh or git:// on another host, not, as the run's way out is https alone.
def pi_git_source(source: str) -> tuple[dict | None, str]:
    from urllib.parse import urlsplit

    s = source.strip()
    url = s[4:].strip() if s.startswith("git:") and not s.startswith("git://") else s
    swapped = https_of_git(url)
    if swapped is not None:
        # (By ssh or git:// on a host that serves https too: cloned over https.)
        host, path, ref = swapped
        url = f"https://{host}/{path}" + (f"#{ref}" if ref else "")
    if url.startswith("git@") or re.match(r"^(?:ssh|git|http)://", url, re.IGNORECASE):
        return None, ("a git repository by a protocol other than https: Haskap clones a package "
                      "over https, through the run's way out")
    if url.lower().startswith("https://"):
        parts = urlsplit(url)
        host, rest = (parts.hostname or "").lower(), parts.path.lstrip("/")
        ref = parts.fragment or None
    else:
        host, _, rest = url.partition("/")
        host, ref = host.lower(), None
        if "#" in rest:
            rest, ref = rest.split("#", 1)
    if "@" in rest:
        rest, ref = rest.split("@", 1)
    path = rest.strip("/").removesuffix(".git")
    if ref and (ref.startswith("-") or not re.fullmatch(r"[\w./-]+", ref)):
        return None, "a git ref pi would not take (it starts with - or holds odd characters)"
    if (not host or ("." not in host and host != "localhost") or len(path.split("/")) < 2
            or any(p in ("", "..") for p in path.split("/")) or "\\" in path):
        return None, "not a git repository pi would clone"
    return {"source": source, "repo": f"https://{host}/{rest.strip('/')}", "host": host,
            "path": path, "ref": ref or ""}, ""


# Returns: (the project's own extensions in ``workspace`` as pi discovers them in its
#   .pi/extensions (each .ts or .js file in it, and each folder in it: one whose package.json
#   names its extensions, else its index.ts or index.js), each for its -e option, what is not
#   given, each said): each checked as it loads by Haskap's preload in pi's own process
#   (adapters/pi_adapter/preload/haskap_pi_preload.mjs).
def pi_extensions(workspace) -> tuple[list[str], list[str]]:
    root = Path(workspace) / ".pi" / "extensions"
    if _link(root, workspace):
        return [], ["its .pi/extensions (a link, which Haskap does not follow)"]
    out: list[str] = []
    said: list[str] = []
    for p in sorted(root.iterdir()) if root.is_dir() else ():
        if p.is_symlink():
            said.append(f"its extension .pi/extensions/{p.name} (a link, which Haskap does not "
                        "follow)")
        elif (p.is_file() and p.suffix in (".ts", ".js")) or (p.is_dir() and any(
                (p / n).is_file() for n in ("package.json", "index.ts", "index.js"))):
            out.append(str(p))
    return out, said


# ---- Codex

CODEX_CONFIG = Path(".codex") / "config.toml"
# A project's settings given as they are: how it works, nothing Haskap sets or controls.
CODEX_SETTINGS = frozenset({
    "model_reasoning_effort", "model_reasoning_summary", "model_verbosity",
    "model_supports_reasoning_summaries", "hide_agent_reasoning", "show_raw_agent_reasoning",
    "developer_instructions", "project_doc_max_bytes", "project_doc_fallback_filenames",
    "tool_output_token_limit", "model_auto_compact_token_limit", "file_opener",
    "personality",
    # (The pinned 0.171.0's other how-it-works settings: codex-rs/config/src/config_toml.rs
    # ConfigToml. A mapping among them is given leaf by leaf, each one Haskap's command does
    # not set itself: ``taken``.)
    "model_auto_compact_token_limit_scope", "model_post_turn_compact_threshold_percent",
    "plan_mode_reasoning_effort", "instructions", "compact_prompt",
    "include_permissions_instructions", "include_apps_instructions",
    "include_collaboration_mode_instructions", "include_environment_context",
    "include_environment_context_time", "background_terminal_max_timeout",
    "thread_unload_delay_secs", "mcp_optional_startup_grace_ms", "tui", "notice",
    "disable_paste_burst", "suppress_unstable_features_warning", "ghost_snapshot", "history",
    "responses", "code_mode", "tools", "desktop", "project_root_markers",
    "model_instructions_file", "experimental_compact_prompt_file"})
# Of those, the ones naming a file (resolved against the project's .codex folder, as Codex
# resolves a project config's paths).
CODEX_PATH_SETTINGS = ("model_instructions_file", "experimental_compact_prompt_file")
# Of those mappings, the parts that are Haskap's (its web search, which is Haskap's own tools).
CODEX_SETTINGS_NOT_GIVEN = {"tools.web_search": "web search is Haskap's own tools",
                            "tools.client_search_provider": "web search is Haskap's own tools"}
# Why the other settings are not given (any other is not known to Haskap, so not given).
CODEX_NOT_GIVEN = {
    **dict.fromkeys(("model", "review_model", "model_provider", "model_providers",
                     "model_context_window", "model_catalog_json", "oss_provider",
                     "service_tier", "daybreak"),
                    "the run's model and its provider are Haskap's"),
    **dict.fromkeys(("approval_policy", "approvals_reviewer", "auto_review"),
                    "Haskap's check decides every command, nothing waits for approval"),
    **dict.fromkeys(("sandbox_mode", "sandbox_workspace_write", "default_permissions",
                     "permissions", "allow_login_shell", "shell_environment_policy",
                     "windows"),
                    "Haskap's jail is its sandbox, and what a command is given Haskap's"),
    **dict.fromkeys(("features", "experimental_use_unified_exec_tool", "browser_use",
                     "computer_use", "memories", "goals", "realtime", "audio",
                     "experimental_realtime_ws_model", "experimental_realtime_ws_backend_prompt",
                     "experimental_realtime_ws_startup_context",
                     "experimental_realtime_start_instructions"),
                    "its features are Haskap's, as the run's"),
    **dict.fromkeys(("profile", "profiles", "notify", "openai_base_url", "chatgpt_base_url",
                     "apps_mcp_product_sku", "responses_api_metadata", "otel",
                     "experimental_realtime_webrtc_call_base_url",
                     "experimental_realtime_ws_base_url"),
                    "Codex itself ignores it in a project's config"),
    **dict.fromkeys(("forced_chatgpt_workspace_id", "forced_login_method",
                     "cli_auth_credentials_store", "mcp_oauth_credentials_store",
                     "mcp_oauth_callback_port", "mcp_oauth_callback_url",
                     "mcp_enterprise_managed_auth"),
                    "its sign-in is Haskap's"),
    **dict.fromkeys(("plugins", "marketplaces", "apps", "tool_suggest"),
                    "plugins and apps come only as Haskap's checked skill packs"),
    "skills": "its skills are those Haskap offers",
    "agents": "its sub-agents are Haskap's (a role's own config file could set its model)",
    "web_search": "web search is Haskap's own tools",
    **dict.fromkeys(("check_for_update_on_startup", "analytics", "feedback",
                     "rollout_trace"), "Haskap's setting is the run's"),
    **dict.fromkeys(("sqlite_home", "log_dir", "allow_symlinked_codex_home",
                     "js_repl_node_path", "js_repl_node_module_dirs"),
                    "where it keeps its state and what it starts are Haskap's"),
    **dict.fromkeys(("cloud", "orchestrator", "experimental_thread_store",
                     "experimental_thread_store_endpoint"),
                    "it reaches services outside the run"),
    "projects": "its trust is the task's `codex: --trust-project` line",
}
# An MCP server's settings given as they are (but its command, args, env and env_vars).
CODEX_MCP_KEYS = frozenset({"cwd", "enabled", "required", "startup_timeout_sec",
                            "tool_timeout_sec", "enabled_tools", "disabled_tools", "tools", "url",
                            "default_tools_approval_mode",
                            "http_headers", "env_http_headers", "bearer_token_env_var", "scopes",
                            "oauth_resource"})
# The hook events whose hooks may decide a tool call: their answers filtered.
CODEX_DECIDING = ("PreToolUse", "PermissionRequest")
# Codex's hook events (codex-rs/protocol/src/hooks.rs HookEventsToml), and the MCP server names
# it takes.
CODEX_HOOK_EVENTS = frozenset({"PreModelRequest", "PostModelRequest", "PreToolUse",
                               "PermissionRequest", "PostToolUse", "PreCompact", "PostCompact",
                               "SessionStart", "SessionEnd", "UserPromptSubmit", "SubagentStart",
                               "SubagentStop", "Stop", "Interrupt"})
_CODEX_NAME = re.compile(r"^[A-Za-z0-9_-]+$")


# Returns: ``v`` as a TOML basic string.
def toml_string(v: str) -> str:
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


# Returns: ``items`` as a TOML array of strings.
def toml_list(items) -> str:
    return "[" + ", ".join(toml_string(i) for i in items) + "]"


# Returns: ``v`` (a TOML value as tomllib reads one) written as TOML for a `-c` setting.
def toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, list):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{json.dumps(str(k))}={toml_value(x)}"
                               for k, x in v.items()) + "}"
    raise ValueError(f"a TOML value Haskap does not write: {type(v).__name__}")


# Returns: Whether the `-c` key ``key`` is one of ``taken`` (a key Haskap's command sets itself),
#   inside one or holding one.
def codex_taken(key: str, taken) -> bool:
    return any(t == key or t.startswith(key + ".") or key.startswith(t + ".") for t in taken)


# Returns: The keys a Codex command line's `-c` settings set (``command``'s own, Haskap's).
def codex_keys(command) -> set[str]:
    command = list(command)
    return {command[i + 1].split("=", 1)[0].strip() for i, a in enumerate(command[:-1])
            if a in ("-c", "--config")}


# Returns: (the `-c` settings of a project setting ``key`` = ``value`` given leaf by leaf, each
#   not one of ``taken``; what is not given, each said).
def _codex_leaves(key: str, value, taken) -> tuple[list[str], list[str]]:
    if key in CODEX_SETTINGS_NOT_GIVEN:
        return [], [f"its {key} ({CODEX_SETTINGS_NOT_GIVEN[key]})"]
    if isinstance(value, dict) and value:
        over: list[str] = []
        said: list[str] = []
        for k, v in value.items():
            if not _CODEX_NAME.match(str(k)):
                said.append(f"its {key}.{k} (not a name Haskap can give as a setting)")
                continue
            o, s = _codex_leaves(f"{key}.{k}", v, taken)
            over += o
            said += s
        return over, said
    if codex_taken(key, taken):
        return [], [f"its {key} (Haskap's setting is the run's)"]
    try:
        return [f"{key}={toml_value(value)}"], []
    except ValueError as exc:
        return [], [f"its {key} ({exc})"]


# Returns: (one of a project's mcp_tool hooks ``h`` of ``event`` (in a group of ``matcher``) as an
#   inline TOML entry, or None; why it is not given): it calls a tool of one of the project's own
#   servers Haskap gives (``servers``: started through Haskap's checked server), never one of
#   Haskap's or a pack's (a call no tool check of Haskap's sees); one that may decide a tool
#   call (CODEX_DECIDING: its answer is the tool's text, which may rewrite the call, and Haskap
#   cannot filter it) only when its matcher names exactly the tools whose input Haskap does not
#   check (apply_patch and its aliases, the project's own servers' tools), never a shell
#   command or one of Haskap's tools.
def _codex_mcp_hook(event: str, matcher, h: dict, servers) -> tuple[str | None, str]:
    server, tool = h.get("server"), h.get("tool")
    what = f"its {event} hook calling {server}'s {tool}"
    if not (isinstance(server, str) and isinstance(tool, str) and server and tool):
        return None, f"its {event} mcp_tool hook (it names no server and tool)"
    if server not in servers:
        return None, (f"{what} (a hook calls only a tool of the project's own MCP servers "
                      "Haskap gives)")
    if event in CODEX_DECIDING:
        names = matcher.split("|") if isinstance(matcher, str) and matcher not in ("", "*") \
            and re.fullmatch(r"[A-Za-z0-9_|]+", matcher) else None
        own = tuple(f"mcp__{s}__" for s in servers)
        if names is None or not all(n in ("apply_patch", "Write", "Edit") or n.startswith(own)
                                    for n in names if n):
            return None, (f"{what} (its answer may rewrite the call, which Haskap cannot check "
                          "again: given only with a matcher naming exactly apply_patch or the "
                          "project's own servers' tools)")
    inp = h.get("input") if isinstance(h.get("input"), dict) else {}
    try:
        text = ("{type=\"mcp_tool\", server=" + toml_string(server) + ", tool="
                + toml_string(tool) + (f", input={toml_value(inp)}" if inp else "")
                + (f", timeout={int(h['timeout'])}" if isinstance(h.get("timeout"), int) else "")
                + (f", statusMessage={toml_string(h['statusMessage'])}"
                   if isinstance(h.get("statusMessage"), str) else "") + "}")
    except ValueError as exc:
        return None, f"{what} ({exc})"
    return text, ""


# Returns: (the `-c` settings giving the project's own .codex/config.toml in ``workspace``
#   through Haskap's controls, its PreToolUse hook entries to add to Haskap's own (inline TOML),
#   whether a server it starts is given, what is not given, each said): ``server`` Haskap's
#   checked server, ``shell`` its checked shell, ``risk_socket`` the run's, ``own`` Haskap's
#   own servers' names (a project server named so is not given), ``key_env`` the variable of
#   the run's grant, ``taken`` the `-c` keys Haskap's command sets itself (a project setting
#   among them, in one or holding one, is not given: Haskap's is the run's). Its MCP servers
#   (through ``wrap``), its command hooks (each line by ``shell``; PreToolUse and
#   PermissionRequest answers filtered by claude_project_hook.py) and mcp_tool hooks
#   (_codex_mcp_hook), its how-it-works settings (CODEX_SETTINGS, leaf by leaf); never what
#   CODEX_NOT_GIVEN names. Where Codex starts no stdio server (Windows' sandbox), ``serve``
#   (name, the wrapped server, the project's table) gives a server it would start, as the `-c`
#   settings of where it is served (its cwd with it); ``line`` makes a hook's command of its
#   arguments (``python`` running the filter) in the shell Codex runs hooks in, a POSIX
#   shell's by default. ``doc``: a configuration read from elsewhere (a plugin's servers and
#   hooks: adapters/codex_adapter/own_runs.py) in place of that file.
def codex_config(workspace, server, shell, risk_socket: str, own=(),
                 key_env: str = "HASKAP_CODEX_GRANT", taken=(), *, serve=None, line=None,
                 python: str = "/usr/bin/python3", doc: dict | None = None
                 ) -> tuple[list[str], list[str], bool, list[str]]:
    import tomllib

    project = doc is None
    if project:
        path = Path(workspace) / CODEX_CONFIG
        if _link(path, workspace):
            return [], [], False, [f"its {CODEX_CONFIG} (a link, which Haskap does not follow)"]
        try:
            doc = tomllib.loads(plain_file.read_text(path, within=workspace))
        except FileNotFoundError:
            return [], [], False, []
        except (OSError, ValueError) as exc:
            return [], [], False, [f"its {CODEX_CONFIG} (not TOML Codex would read: {exc})"]
    over: list[str] = []
    said: list[str] = []
    started = False
    given_servers: list[str] = []
    servers = doc.get("mcp_servers") if isinstance(doc.get("mcp_servers"), dict) else {}
    for name, cfg in servers.items():
        if not _CODEX_NAME.match(name):
            said.append(f"its MCP server {name!r} (not a name Codex takes)")
            continue
        mine = name in own or codex_taken(f"mcp_servers.{name}", taken)
        if mine or not isinstance(cfg, dict):
            said.append(f"its MCP server {name} ("
                        + ("named as one of Haskap's own)" if mine else "not a table)"))
            continue
        hit = names_variable(cfg, (key_env,)) or next(
            (v for v in [*(cfg.get("env_vars") or []), cfg.get("bearer_token_env_var") or "",
                         *(cfg.get("env_http_headers") or {}).values()]
             if isinstance(v, str) and (v == key_env or v.startswith("HASKAP_"))), "")
        if hit:
            said.append(f"its MCP server {name} (it names the variable {hit}, which holds the "
                        "run's grant or Haskap's own)")
            continue
        k = f"mcp_servers.{name}"
        if "command" in cfg:
            wrapped, why = wrap(cfg, server, risk_socket, key_env)
            if wrapped is None:
                said.append(f"its MCP server {name} ({why})")
                continue
            started = True
            over += serve(name, wrapped, cfg) if serve is not None else [
                f"{k}.command={toml_string(wrapped['command'])}",
                f"{k}.args={toml_list(wrapped['args'])}",
                *(f"{k}.env.{e}={toml_string(v)}" for e, v in sorted(wrapped["env"].items())),
                *([f"{k}.env_vars={toml_list(cfg['env_vars'])}"]
                  if isinstance(cfg.get("env_vars"), list) else [])]
        elif "url" not in cfg:
            said.append(f"its MCP server {name} (neither a command nor a URL)")
            continue
        given_servers.append(name)
        # (A served server's cwd is where it is started, given with it by ``serve``.)
        served = serve is not None and "command" in cfg
        over += [f"{k}.{key}={toml_value(v)}" for key, v in cfg.items()
                 if key in CODEX_MCP_KEYS and not (served and key == "cwd")]
        said += [f"its MCP server {name}'s {key}" for key in cfg
                 if key not in CODEX_MCP_KEYS and key not in ("command", "args", "env", "env_vars")]
    pre: list[str] = []
    hooks = doc.get("hooks") if isinstance(doc.get("hooks"), dict) else {}
    allowed = ",".join(["Bash", "apply_patch", *(f"mcp__{n}" for n in (*own, *servers))])
    for event, groups in hooks.items():
        if event not in CODEX_HOOK_EVENTS:
            if event != "state":
                said.append(f"its hooks.{event} (not an event Codex knows)")
            continue
        entries = []
        for g in groups if isinstance(groups, list) else []:
            kept = []
            matcher = g.get("matcher") if isinstance(g, dict) else None
            for h in (g.get("hooks") or []) if isinstance(g, dict) else []:
                if isinstance(h, dict) and h.get("type") == "mcp_tool":
                    entry, why = _codex_mcp_hook(event, matcher, h, given_servers)
                    if entry is None:
                        said.append(why)
                    else:
                        kept.append(entry)
                    continue
                if not (isinstance(h, dict) and h.get("type") == "command"
                        and isinstance(h.get("command"), str) and h["command"]):
                    said.append(f"its {event} hook of type "
                                f"{h.get('type') if isinstance(h, dict) else h!r} (only command "
                                "hooks, run by Haskap's checked shell, and mcp_tool hooks are "
                                "given)")
                    continue
                own_line = h["command"]
                if line is not None:
                    # (Windows: the agent's shell is PowerShell, its line made by ``line``.)
                    command = line(
                        [python, "-I", str(HOOK_FILTER), str(shell), allowed, "--", own_line]
                        if event in CODEX_DECIDING else [str(shell), "-c", own_line])
                elif event in CODEX_DECIDING:
                    command = helper_bin.command(HOOK_FILTER, str(shell), allowed, "--",
                                                 own_line, python=python)
                else:
                    command = f"{shlex.quote(str(shell))} -c {shlex.quote(own_line)}"
                kept.append("{type=\"command\", command=" + toml_string(command)
                            + (f", timeout={int(h['timeout'])}"
                               if isinstance(h.get("timeout"), int) else "")
                            + (", async=true" if h.get("async") is True else "")
                            + (f", statusMessage={toml_string(h['statusMessage'])}"
                               if isinstance(h.get("statusMessage"), str) else "")
                            + (f", additionalContextLimit={int(h['additionalContextLimit'])}"
                               if isinstance(h.get("additionalContextLimit"), int) else "")
                            + "}")
            if kept:
                entries.append("{" + (f"matcher={toml_string(matcher)}, "
                                      if isinstance(matcher, str) else "")
                               + "hooks=[" + ", ".join(kept) + "]}")
        if event == "PreToolUse":
            pre += entries
        elif entries:
            if codex_taken(f"hooks.{event}", taken):
                said.append(f"its hooks.{event} (Haskap's own hooks of that event are the run's)")
            else:
                over.append(f"hooks.{event}=[" + ", ".join(entries) + "]")
    for key, v in doc.items():
        if key in ("mcp_servers", "hooks"):
            continue
        if key in CODEX_SETTINGS:
            if key in CODEX_PATH_SETTINGS and isinstance(v, str) and not os.path.isabs(v):
                v = str(Path(workspace) / ".codex" / v)
            o, s = _codex_leaves(key, v, taken)
            over += o
            said += s
        else:
            said.append(f"its {key} ({CODEX_NOT_GIVEN.get(key, 'not a setting Haskap gives')})")
    if project and (Path(workspace) / ".codex" / "rules").exists():
        said.append("its .codex/rules (exec policies: Haskap's check decides every command)")
    return over, pre, started, said


# ---- OpenCode

# The project's configuration files OpenCode reads, and its folders of plugins (code it loads
# into its own process: the pinned 2.2.7 discovers a config folder's plugin/ and plugins/,
# packages/core/src/plugin/source-directory.ts; it reads no tool/ or tools/ folder, its custom
# tools being plugins' now).
OPENCODE_CONFIGS = ("opencode.json", "opencode.jsonc", ".opencode/opencode.json",
                    ".opencode/opencode.jsonc")
OPENCODE_CODE = (".opencode/plugins", ".opencode/plugin")
# An agent's fields given as they are (its display and run settings: packages/schema/src/config/
# agent.ts; temperature, top_p and variant are the V1 names, which it drops).
OPENCODE_AGENT_KEYS = ("description", "mode", "hidden", "color", "temperature", "top_p", "steps",
                       "variant", "disable", "disabled")
OPENCODE_COMMAND_KEYS = ("description", "agent", "subagent", "subtask")
_SHELL_BLOCK = re.compile(r"!`")
# The settings of its opencode.json given as they are: how it works (packages/schema/src/
# config.ts), each one Haskap's configuration does not set (a mapping merged under Haskap's).
OPENCODE_SETTINGS = ("compaction", "tool_output", "media", "watcher", "timezone", "username",
                     "default_agent", "worktree")
# Why its other settings are not given (any other is not known to Haskap, so not given).
OPENCODE_NOT_GIVEN = {
    **dict.fromkeys(("model", "providers", "warming"), "the run's model is every request's"),
    "policies": "Haskap's policies are the run's",
    "shell": "every shell block it runs is run by Haskap's checked shell",
    **dict.fromkeys(("update", "share", "enterprise", "snapshots"),
                    "Haskap's setting is the run's"),
    "formatter": "it starts programs outside Haskap's check",
    "lsp": "this version of OpenCode runs no language servers",
    "websearch": "web search is Haskap's own tools",
    "experimental": "its features are Haskap's, as the run's",
    "skills": "its skills are those Haskap offers",
}
# Those of them OpenCode's own runs give (adapters/opencode_adapter/own_runs.py).
OPENCODE_OWN = ("formatter", "experimental")
# A plugin file OpenCode discovers in a plugin folder.
_PLUGIN_FILE = re.compile(r".*\.(?:[cm]?[jt]s|[jt]sx)$")


# Returns: ({"agents", "commands", "servers", "settings", "permissions", "instructions",
#   "plugins", "plugin_dirs"} of the project's own OpenCode configuration in ``workspace``,
#   given through Haskap's controls as adapters/opencode_adapter/runner.py describes
#   (``server`` Haskap's checked server, ``risk_socket`` the run's; a server named as one of
#   Haskap's, ``own``, not given; an agent or command whose text names ``grant``, which OpenCode
#   would fill in, not given), what is not given, each said): its agents and commands (its
#   Markdown files', and its opencode.json's), its MCP servers, its how-it-works settings
#   (OPENCODE_SETTINGS), its deny and ask rules, its instructions (a path resolved against its
#   file's folder), its plugins (those of .opencode/plugin(s), each {"name", "path"}, and the
#   local folders its "plugins" names), for Haskap to check before they load, and "own_runs" its
#   settings only OpenCode's own runs give (OPENCODE_OWN, each also said not given).
def opencode_parts(workspace, server, risk_socket: str, own=(), grant: str = "HASKAP_GRANT"
                   ) -> tuple[dict, list[str]]:
    ws = Path(workspace)
    said: list[str] = []
    agents: dict = {}
    commands: dict = {}
    # Its settings only some runs give (OPENCODE_OWN), said not given until one does.
    own_runs: dict = {}

    def markdown(root: Path, what: str):
        if _link(root, ws):
            said.append(f"its {what} (a link, which Haskap does not follow)")
            return
        for f in sorted(root.rglob("*.md")) if root.is_dir() else ():
            rel = f.relative_to(root).with_suffix("").as_posix()
            if f.is_symlink():
                said.append(f"its {what} {rel} (a link)")
                continue
            try:
                text = plain_file.read_text(f, within=ws)
                fm, body = front_matter(text)
            except (OSError, ValueError) as exc:
                said.append(f"its {what} {rel} (OpenCode would not read it: {exc})")
                continue
            yield rel, fm, body.strip(), text

    def agent_of(rel: str, fm: dict, body: str | None) -> dict:
        agent = {k: fm[k] for k in OPENCODE_AGENT_KEYS if k in fm}
        if body is not None:
            agent["system"] = body
        elif isinstance(fm.get("system"), str):
            agent["system"] = fm["system"]
        rules = fm.get("permissions") if isinstance(fm.get("permissions"), list) else []
        kept = [r for r in rules if isinstance(r, dict) and r.get("effect") in ("deny", "ask")]
        if kept:
            agent["permissions"] = kept
        if len(kept) < len(rules):
            said.append(f"its agent {rel}'s allow rules (an agent only narrows what the run "
                        "allows)")
        if "model" in fm:
            said.append(f"its agent {rel}'s model (every agent is on the run's model)")
        if "request" in fm:
            said.append(f"its agent {rel}'s request (what goes to the provider is Haskap's)")
        return agent

    def command_of(rel: str, fm: dict, body: str | None) -> dict:
        template = body if body is not None else fm.get("template")
        if "model" in fm:
            said.append(f"its command {rel}'s model (the run's model is every request's)")
        # (A shell block, !`...`, is run by Haskap's checked shell: the run's "shell".)
        return {"template": str(template or ""),
                **{k: fm[k] for k in OPENCODE_COMMAND_KEYS if k in fm}}

    def named(rel: str, what: str, value) -> bool:
        hit = names_variable(value, (grant,))
        if hit:
            said.append(f"its {what} {rel} (it names the variable {hit}, which holds the "
                        "run's grant or Haskap's own)")
        return bool(hit)

    for rel, fm, body, text in markdown(ws / ".opencode" / "agents", "agent"):
        if not named(rel, "agent", text):
            agents[rel] = agent_of(rel, fm, body)
    for rel, fm, body, text in markdown(ws / ".opencode" / "commands", "command"):
        if not named(rel, "command", text):
            commands[rel] = command_of(rel, fm, body)
    servers: dict = {}
    settings: dict = {}
    permissions: list = []
    instructions: list[str] = []
    plugin_dirs: list[str] = []
    packages: list[dict] = []
    package_hosts: set[str] = set()
    package_http_hosts: set[str] = set()
    for rel in OPENCODE_CONFIGS:
        doc, why = read_json(ws / rel, ws)
        if why:
            said.append(f"its {rel} ({why})")
        if doc is None:
            continue
        base = (ws / rel).parent
        mcp = doc.get("mcp") if isinstance(doc.get("mcp"), dict) else {}
        found = mcp.get("servers") if isinstance(mcp.get("servers"), dict) else \
            {k: v for k, v in mcp.items() if isinstance(v, dict) and "type" in v}
        for name, cfg in found.items():
            if name in own:
                said.append(f"its MCP server {name} (named as one of Haskap's own)")
                continue
            wrapped, why = wrap(cfg, server, risk_socket, grant, args_key="command",
                                env_key="environment")
            if wrapped is None:
                said.append(f"its MCP server {name} ({why})")
            else:
                servers[name] = wrapped
        if isinstance(mcp.get("timeout"), (int, float, dict)):
            settings["mcp_timeout"] = mcp["timeout"]
        for key, value in doc.items():
            if key in ("$schema", "mcp"):
                continue
            if key in OPENCODE_SETTINGS:
                settings[key] = value
            elif key in ("agents", "commands") and isinstance(value, dict):
                for name, entry in value.items():
                    if not isinstance(entry, dict) or named(name, key[:-1], entry):
                        continue
                    if key == "agents":
                        agents[name] = agent_of(name, entry, None)
                    else:
                        commands[name] = command_of(name, entry, None)
            elif key == "permissions" and isinstance(value, list):
                kept = [r for r in value
                        if isinstance(r, dict) and r.get("effect") in ("deny", "ask")]
                permissions += kept
                if len(kept) < len(value):
                    said.append(f"its {rel}'s allow rules (the project only narrows what the "
                                "run allows)")
            elif key == "instructions" and isinstance(value, list):
                for i in value:
                    if not isinstance(i, str) or not i:
                        continue
                    instructions.append(i if re.match(r"^[a-z]+://", i) or os.path.isabs(i)
                                        else str(base / i))
            elif key == "references" and isinstance(value, dict):
                for name, ref in value.items():
                    if isinstance(ref, dict) and "repository" in ref:
                        said.append(f"its reference {name} (a repository OpenCode would "
                                    "fetch: Haskap gives a local one)")
                        continue
                    p = ref if isinstance(ref, str) else (ref.get("path") if isinstance(
                        ref, dict) else None)
                    if not isinstance(p, str) or re.match(r"^[a-z+]+://|^git@", p):
                        said.append(f"its reference {name} (a repository OpenCode would "
                                    "fetch: Haskap gives a local one)")
                        continue
                    full = p if os.path.isabs(p) else str(base / p)
                    settings.setdefault("references", {})[name] = \
                        full if isinstance(ref, str) else {**ref, "path": full}
            elif key == "plugins" and isinstance(value, list):
                for entry in value:
                    spec = entry.get("package") if isinstance(entry, dict) else entry
                    if not isinstance(spec, str):
                        continue
                    local = spec.startswith(("./", "../", "/", "file://"))
                    path = (Path(spec[len("file://"):]) if spec.startswith("file://")
                            else Path(spec))
                    path = path if path.is_absolute() else base / path
                    if local and path.is_dir() and not path.is_symlink():
                        plugin_dirs.append(str(path))
                        continue
                    hosts, why = (None, "") if local or spec.startswith("-") \
                        else opencode_package_hosts(spec)
                    if hosts is not None:
                        # (A package OpenCode would install: Haskap installs it before the run,
                        # each checked as it loads.)
                        packages.append({"spec": spec, "entry": entry,
                                         "from": opencode_install_spec(spec)})
                        package_hosts.update(hosts)
                        if opencode_package_http_host(spec):
                            package_http_hosts.add(opencode_package_http_host(spec))
                        continue
                    said.append(f"its plugin {spec} (" + (
                        "a built-in's removal: Haskap's set of OpenCode's own is the run's"
                        if spec.startswith("-") else
                        "a local plugin OpenCode would not load: not a folder" if local else
                        why) + ")")
            else:
                if key in OPENCODE_OWN:
                    own_runs[key] = {**own_runs.get(key, {}), **value} if isinstance(value, dict) \
                        and isinstance(own_runs.get(key), dict) else value
                said.append(f"its {rel}'s {key} ("
                            + OPENCODE_NOT_GIVEN.get(key, "not a setting Haskap gives") + ")")
    plugins: list[dict] = []
    for rel in OPENCODE_CODE:
        root = ws / rel
        if _link(root, ws):
            said.append(f"its {rel} (a link, which Haskap does not follow)")
            continue
        for p in sorted(root.iterdir()) if root.is_dir() else ():
            if p.is_symlink():
                said.append(f"its plugin {rel}/{p.name} (a link, which Haskap does not follow)")
            elif p.is_dir() or (p.is_file() and _PLUGIN_FILE.fullmatch(p.name)):
                plugins.append({"name": p.name, "path": str(p), "rel": f"{rel}/{p.name}"})
    return {"agents": agents, "commands": commands, "servers": servers, "settings": settings,
            "permissions": permissions, "instructions": instructions, "plugins": plugins,
            "plugin_dirs": plugin_dirs, "packages": packages, "own_runs": own_runs,
            "package_hosts": sorted(package_hosts),
            "package_http_hosts": sorted(package_http_hosts)}, said


# The path depth of a repository on the git hosts whose layout is known ("org/repo"; gitlab's
# with subgroups, any depth from 2); a repository on any other host has a path of 2 or more.
_HTTPS_GIT_HOSTS = {"github.com": 2, "gitlab.com": 0, "bitbucket.org": 2}
_SSH_GIT = re.compile(r"(?:(?:git\+)?ssh://(?:git@)?(?P<h1>[^/:@\s]+)[/:](?!\d+/)"
                      r"|git://(?P<h2>[^/:@\s]+)/|git\+http://(?P<h4>[^/:@\s]+)/"
                      r"|git@(?P<h3>[^/:@\s]+):)(?P<rest>\S+)", re.IGNORECASE)


# Returns: (host, path, ref) of git ``url`` by ssh (ssh://[git@]host/path, git+ssh://git@host/
#   path or npm's git+ssh://git@host:path, git@host:path), git:// or git+http:// on any host,
#   for the same repository over https (the path "org/repo", gitlab's with subgroups, on another
#   host 2 parts or more; ref from a "#ref" or "@ref" ending), else None: a port, another user,
#   an odd path or ref is not rewritten. ssh needs the person's keys, git:// and http are
#   unencrypted, and the run's way out is https: the same repository over https is what git
#   hosts serve (Codeberg, Gitea, Forgejo, GitLab, sourcehut alike), and a host that does not
#   fails at the install, said.
def https_of_git(url: str) -> tuple[str, str, str] | None:
    m = _SSH_GIT.fullmatch(url.strip())
    if not m:
        return None
    host = (m.group("h1") or m.group("h2") or m.group("h3") or m.group("h4")).lower()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+",
                        host):
        return None
    found = re.fullmatch(r"(?P<path>[\w./~-]+?)(?:[#@](?P<ref>[\w./-]+))?", m.group("rest"))
    if not found:
        return None
    path = found.group("path").strip("/").removesuffix(".git")
    parts = path.split("/")
    depth = _HTTPS_GIT_HOSTS.get(host, 0)
    if (len(parts) < 2 or (depth and len(parts) != depth)
            or any(not re.fullmatch(r"~?[\w.-]+", p) or p in (".", "..") for p in parts)):
        return None
    ref = found.group("ref") or ""
    if ref.startswith("-"):
        return None
    return host, path, ref


# Returns: The npm spec ``spec`` (an OpenCode plugin package) is installed from: its https form
#   when it names a repository by ssh or git:// on a host that serves https (https_of_git), else
#   ``spec`` itself.
def opencode_install_spec(spec: str) -> str:
    got = https_of_git(spec)
    if got is None:
        return spec
    host, path, ref = got
    return f"git+https://{host}/{path}.git" + (f"#{ref}" if ref else "")


# npm's hosted git shorthands (npm-package-arg, hosted-git-info): their https hosts, and the
# host each fetches a commit's archive from.
_GIT_HOSTED = {"github": ("github.com", "codeload.github.com"), "gitlab": ("gitlab.com",),
               "bitbucket": ("bitbucket.org",),
               "gist": ("gist.github.com", "codeload.github.com", "api.github.com"),
               "sourcehut": ("git.sr.ht",)}
# An npm alias ("name@npm:other@range"), installed from npm's registry.
_NPM_ALIAS = re.compile(r"(?:@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*@npm:"
                        r"(?:@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*(?:@[\w.^~<>=| *+-]+)?")


# Returns: (the hosts an OpenCode plugin package ``spec`` (its "plugins" entry: an npm name and
#   version, range or tag, or a git repository, as npm-package-arg reads it) is installed from,
#   over https through the run's way out, or None; why it is not, then). A repository by ssh or
#   git:// on github.com, gitlab.com or bitbucket.org is installed over https
#   (opencode_install_spec); one by http, or on another host, is not.
def opencode_package_hosts(spec: str) -> tuple[set[str] | None, str]:
    from urllib.parse import urlsplit

    if _NPM_SPEC.fullmatch(spec) or _NPM_ALIAS.fullmatch(spec):
        return {"registry.npmjs.org"}, ""
    found = (re.match(r"^(github|gitlab|bitbucket):[\w.-]+/[\w.-]+(#.*)?$", spec)
             or re.match(r"^(gist):(?:[\w.-]+/)?[0-9a-f]+(#.*)?$", spec)
             or re.match(r"^(sourcehut):~[\w.-]+/[\w.-]+(#.*)?$", spec))
    if found or re.match(r"^[\w.-]+/[\w.-]+(#.*)?$", spec):
        return {"registry.npmjs.org", *_GIT_HOSTED[found.group(1) if found else "github"]}, ""
    if spec.startswith("git+https://") or (spec.startswith("https://")
                                           and urlsplit(spec).path.endswith(".git")):
        host = (urlsplit(spec.removeprefix("git+")).hostname or "").lower()
        if host:
            return {"registry.npmjs.org", host,
                    *(_GIT_HOSTED["github"][1:] if host == "github.com" else ())}, ""
    if https_of_git(spec) is not None:
        # (By ssh, git:// or git+http://: the same repository installed over https.)
        return opencode_package_hosts(opencode_install_spec(spec))
    if re.match(r"^(?:git\+ssh://|git\+http://|git://|ssh://|git@)", spec):
        return None, ("a git repository by ssh, git:// or http whose address Haskap cannot read "
                      "as a repository over https (a port, a user other than git, or an odd "
                      "path): Haskap installs a package over https, through the run's way out")
    host = opencode_package_http_host(spec)
    if host:
        # (A tarball by plain http, on port 80: as OpenCode's installer fetches it.)
        return {"registry.npmjs.org", host}, ""
    try:
        u = urlsplit(spec)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        u, host, port = None, "", None
    if u is not None and u.scheme == "https" and host and port in (None, 443):
        # (A tarball by https: npm-package-arg's "remote".)
        return {"registry.npmjs.org", host}, ""
    return None, ("not an npm name and version, a tarball's https or http address (on its "
                  "usual port) or a git repository Haskap installs: OpenCode's installer reads "
                  "it as none of them")


# Returns: The host an OpenCode plugin package ``spec`` that is a tarball by plain http (an
#   http:// URL on port 80, npm-package-arg's "remote") is fetched from, else "". Plain http can
#   be changed on its way; OpenCode's installer fetches it so all the same, and so does Haskap's
#   (through the run's way out, port 80, public addresses only, each connection recorded).
def opencode_package_http_host(spec: str) -> str:
    from urllib.parse import urlsplit

    try:
        u = urlsplit(spec)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return ""
    if u.scheme != "http" or not host or port not in (None, 80) or u.username or u.password:
        return ""
    return host


# Returns: ``doc`` (OpenCode's configuration for the run, Haskap's) with ``parts``
#   (opencode_parts's) added: its agents and commands under Haskap's of the same name, its MCP
#   servers beside Haskap's, its settings where Haskap's sets none (a mapping merged under
#   Haskap's), its deny and ask rules after Haskap's (each only narrows), its instructions
#   after Haskap's, its plugin folders before Haskap's own plugin (whose hooks then run last,
#   seeing what the project's changed), ``shell`` (Haskap's checked shell) its shell. Its
#   plugin files are given by the caller (a link in its configuration folder's plugins).
def opencode_merged(doc: dict, parts: dict, shell=None, haskap_plugin: str = "") -> dict:
    out = dict(doc)
    for key in ("agents", "commands"):
        if parts.get(key):
            out[key] = {**parts[key], **(out.get(key) or {})}
    if parts.get("servers"):
        mcp = dict(out.get("mcp") or {})
        mcp["servers"] = {**parts["servers"], **(mcp.get("servers") or {})}
        out["mcp"] = mcp
    settings = dict(parts.get("settings") or {})
    if "mcp_timeout" in settings:
        mcp = dict(out.get("mcp") or {})
        mcp.setdefault("timeout", settings.pop("mcp_timeout"))
        out["mcp"] = mcp
    for key, value in settings.items():
        if key not in out:
            out[key] = value
        elif isinstance(out[key], dict) and isinstance(value, dict):
            out[key] = {**value, **out[key]}
    if parts.get("permissions"):
        out["permissions"] = [*(out.get("permissions") or []), *parts["permissions"]]
    if parts.get("instructions"):
        out["instructions"] = list(dict.fromkeys([*(out.get("instructions") or []),
                                                  *parts["instructions"]]))
    if parts.get("plugin_dirs"):
        plugins = list(out.get("plugins") or [])
        at = plugins.index(haskap_plugin) if haskap_plugin in plugins else len(plugins)
        out["plugins"] = [*plugins[:at], *parts["plugin_dirs"], *plugins[at:]]
    if shell is not None:
        out["shell"] = str(shell)
    return out
