# adapters/_shared/injail/project_session.py
# Purpose: Haskap's session-start step for a coding agent an orchestrator runs (Gemini CLI,
#   Qwen Code, GitHub Copilot CLI, pi, Codex, OpenCode, hosted by adapters/_shared/
#   host_agents.py for Bernstein, Ralph, Spec Kit, Gas City or AI-Scientist-v3): as each
#   session starts, it reads the project configuration of the folder that session works in
#   (the current folder; Codex's -C/--cd folder) and gives it through the same controls the
#   agent's own adapter gives a working copy's (injail/project_config.py), read at that moment,
#   so a worktree's own configuration, and a change a session made to it, is what the next
#   session there gets:
#   * Gemini CLI, Qwen Code: the agent's Node process reads Haskap's copy of each project
#     settings file in place of the file (injail/file_swap.mjs by --import, the copies written
#     into its address as base64: nothing of the jail's, which a session could change, holds
#     them), its MCP servers each started through Haskap's checked server and named to
#     --allowed-mcp-server-names as the project admits them (upstream's headless run starts
#     them: Gemini CLI in a trusted folder, Qwen Code in YOLO); Gemini CLI's hooks each run by
#     Haskap's hook runner (its line by the checked shell, its entry written into its command);
#     a switch of theirs that would turn Haskap's check off is left out;
#   * GitHub Copilot CLI: with the task's `copilot: --trust-folder` line (SPEC's "trust"), the
#     folder's own MCP servers by --additional-mcp-config, each through Haskap's checked server
#     (Copilot CLI itself trusting no folder); its hooks and how-it-works repository settings
#     in a Copilot home of the session's own, and a copy of each plugin its settings turn on
#     (from a marketplace Haskap fetched and pinned before the orchestrator started, or one in
#     the folder) by --plugin-dir, its hooks and servers through Haskap's checked shell and
#     server: both written by Haskap outside the jail where the jail sees them read-only (the
#     spec's "seal": harness.entries.copilot_sessions), so no other session's agent can change
#     them before Copilot CLI reads them; without it, none, as its headless run; its
#     extensions (.github/extensions) are not this step's to give (its adapter gives them, each
#     file checked as it loads, with the task's `copilot: --experimental` line), only named when
#     upstream's gates skip them (_copilot_extensions_said);
#   * pi: with the task's `pi: --approve` line, the folder's skills (--skill), prompt templates
#     (--prompt-template), SYSTEM.md / APPEND_SYSTEM.md (--system-prompt,
#     --append-system-prompt), extensions (-e, each checked as it loads by Haskap's preload
#     in pi's own process, NODE_OPTIONS) and .pi/settings.json packages (an npm one installed
#     by the pinned npm, a git one cloned over https, scripts off, through the orchestrator's
#     way out: injail/package_install.py; each by -e, which takes a package whole, and one with
#     filters by the files its filters leave, one by one (-e, --skill, --prompt-template,
#     --theme: injail/pi_filter.py computes them as pi does) and its other settings, but those
#     that are the run's (project_config.pi_settings: pi reads its own settings file with them
#     under Haskap's, injail/file_swap.mjs); without it, none, as its headless run;
#   * Codex: with the task's `codex: --trust-project` line, the folder's .codex/config.toml as
#     `-c` settings (its MCP servers through Haskap's checked server, its hooks by Haskap's
#     checked shell, PreToolUse and PermissionRequest answers filtered; never its providers,
#     model, approvals or sandbox); without it, none, as upstream's untrusted project;
#   * OpenCode: the folder's agents, commands (a shell block of one run by Haskap's checked
#     shell, the configuration's "shell"), MCP servers (each started through Haskap's checked
#     server), how-it-works settings, deny and ask rules and its AGENTS.md, as a configuration
#     of the session's own (printed for the wrapper to give as OPENCODE_CONFIG_CONTENT, over
#     what Haskap already gives there); the folder a terminal is named (`opencode <dir>`) read
#     as that folder; its plugins (the shared, sealed configuration folder's plugin/ and
#     plugins/ link the starting process's own folder's) and plugin packages (installed now,
#     injail/package_install.py), before Haskap's own plugin, each checked as it loads, every
#     file again as it loads, by Haskap's preload (BUN_INSPECT_PRELOAD, printed with the
#     configuration as sh for the wrapper's eval);
#   * an interactive Codex or GitHub Copilot CLI (Gas City's terminals, which trust their
#     folders themselves, each folder's configuration covered): a folder of SPEC's "copies" read
#     from Haskap's copy of what the rig's commit holds there, given as above, trusted;
#   * Gemini CLI's and Qwen Code's tools.discoveryCommand by the checked shell, their
#     tools.callCommand by Haskap's tool caller (injail/project_tool_call.py, told it in the
#     agent's environment).
#   What is not given is said on standard error and appended to the run's log (SPEC's "log"),
#   which the orchestrator's outcome names (host_agents.not_given_said).
#   Usage: project_session.py SPEC -- COMMAND... (COMMAND holds MARK where its additions go;
#   it then becomes COMMAND, exec), or project_session.py SPEC --opencode [ARGS...] (prints
#   OpenCode's configuration for the folder an OpenCode given ARGS works in: a folder named to
#   its terminal, else the current folder). SPEC is JSON: {"host", "server", "shell", "risk_socket", "own", "grant",
#   "trust", "log", "workspace", "pylib", "opencode", "pi", "copies", and Copilot CLI's "seal",
#   "sealed_copies", "plugins", "extensions"}.
# Used by: the wrappers adapters/_shared/host_agents.wrapper_text writes, inside the
#   orchestrator's jail. Standard library only, and what is beside it.

from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import claude_settings
import copilot_agents
import pi_filter
import project_config

# Haskap's sockets through socket.AF_UNIX, or Winsock's on Windows (unix_client.py).
try:
    from . import unix_client
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out
    import unix_client

MARK = "--haskap-project-session"
SWAP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "file_swap.mjs")
REFUSED = 64
# The variable naming Haskap's skill and sealing service where a jail has it elsewhere than at
# the spec's "seal" (harness.entries.rendered_skills.SOCKET_ENV).
SKILLS_SOCKET_ENV = "HASKAP_SKILLS_SOCKET"


class Refused(Exception):
    pass


# Returns: The Node option that has the agent's process read each of ``files`` ({path: text})
#   as the text given (injail/file_swap.mjs), the texts in the option itself.
def swap_inline(files: dict) -> str:
    data = base64.urlsafe_b64encode(json.dumps(
        {str(k): v for k, v in files.items()}, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    return f"--import={Path(SWAP).as_uri()}?inline={data}"


# Returns: ``command`` with ``names`` added to its --allowed-mcp-server-names value (its "none"
#   placeholder dropped).
def _allowed(command: list[str], names: list[str], none: str) -> list[str]:
    if not names or "--allowed-mcp-server-names" not in command:
        return command
    at = command.index("--allowed-mcp-server-names") + 1
    have = [n for n in command[at].split(",") if n and n != none]
    command = list(command)
    command[at] = ",".join(dict.fromkeys([*have, *names]))
    return command


# Returns: The JSON text of ``path`` as the agent would read it now, for a file with no copy:
#   the file's own text when it is a plain file, else "{}".
def _as_is(path: Path) -> str:
    if path.is_file() and not path.is_symlink():
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            pass
    return "{}"


# Returns: (what goes where MARK is, ``command`` changed otherwise, what is given, what is not
#   given) for Gemini CLI in ``folder``.
def gemini(spec: dict, folder: Path, command: list[str]):
    # (On Windows, where it runs hooks in Windows PowerShell, Haskap's hook runner is started
    # as Haskap's own hooks are there, by this Python, the jail's own; its tool caller a
    # program of its own: host_agents.session_spec.)
    copy, names, hooks, said = project_config.gemini_settings(
        folder, spec["server"], spec["shell"], None,
        project_config.risk_value(spec.get("risk_socket") or ""), spec.get("own") or (),
        spec["grant"], tool_call=spec.get("tool_call") or project_config.TOOL_CALL,
        hook_line=_windows_hook_line if sys.platform == "win32" else None)
    path = folder / project_config.GEMINI_SETTINGS
    text = json.dumps(copy) if copy is not None else _as_is(path)
    given = [*(f"MCP server {n}" for n in names),
             *(f"{h['event']} hook {h['line']!r}" for h in hooks["hooks"].values()),
             *(["tools.discoveryCommand"] if (copy or {}).get("tools", {}).get(
                 "discoveryCommand") else []),
             *(["tools.callCommand"] if hooks.get("tool_call") else [])]
    # (What Haskap's tool caller runs its tools.callCommand by, in the environment the agent
    # is started with: this process's, which it execs.)
    os.environ.pop(project_config.TOOL_CALL_ENV, None)
    os.environ.update(project_config.tool_call_env(hooks))
    return [swap_inline({path: text})], _allowed(command, names, "haskap-none"), given, said


# Returns: As ``gemini``, for Qwen Code.
def qwen(spec: dict, folder: Path, command: list[str]):
    copies, names, said = project_config.qwen_servers(
        folder, spec["server"], project_config.risk_value(spec.get("risk_socket") or ""),
        spec.get("own") or (), spec["grant"])
    # (Its tool commands by the checked shell, as Gemini CLI's: Haskap's tool caller told the
    # call command in the environment the agent is started with, this process's.)
    copies, tool_env, s = project_config.qwen_tools(folder, copies, spec["shell"], spec["grant"],
                                                    spec.get("tool_call"))
    said += s
    os.environ.pop(project_config.TOOL_CALL_ENV, None)
    os.environ.update(tool_env)
    files = {}
    for rel in (project_config.QWEN_MCP, project_config.QWEN_SETTINGS):
        path = folder / rel
        files[path] = json.dumps(copies[path]) if path in copies else _as_is(path)
    tools = (copies.get(folder / project_config.QWEN_SETTINGS) or {}).get("tools") or {}
    given = [*(f"MCP server {n}" for n in names),
             *(["tools.discoveryCommand"] if tools.get("discoveryCommand") else []),
             *(["tools.callCommand"] if tool_env else [])]
    return [swap_inline(files)], _allowed(command, names, "haskap-none"), given, said


# Returns: As ``gemini``, for GitHub Copilot CLI.
def copilot(spec: dict, folder: Path, command: list[str]):
    # (An agent the session is started as, which it would start the MCP servers of itself.)
    for i, a in enumerate(command):
        named = a.partition("=")[2] if a.startswith("--agent=") else \
            command[i + 1] if a == "--agent" and i + 1 < len(command) else ""
        why = copilot_agents.refusal({"tool_name": "task", "cwd": str(folder),
                                      "tool_input": {"agent_type": named}}, {}) if named else ""
        if why:
            raise Refused(why)
    present = [rel for rel in project_config.COPILOT_MCP if (folder / rel).exists()]
    # (Its .github/lsp.json, which Copilot CLI reads trusted or not, over any of Haskap's, and
    # would start outside Haskap's check: its lsp tool off.)
    lsp = project_config.copilot_lsp(folder)
    off = [project_config.COPILOT_LSP_OFF] if lsp else []
    lsp_said = [(f"its {project_config.COPILOT_LSP} (Copilot CLI reads it over any language "
                 "server of Haskap's, trusted or not, and starts it outside Haskap's check: in "
                 "an orchestrator's jail no file can be bound over it, and the pinned Copilot "
                 "CLI reads it at that path alone; its lsp tool is off)")] if lsp else []
    lsp_said += _copilot_extensions_said(spec, folder, command)
    if not spec.get("trust"):
        said = [(f"its MCP servers ({present[0]}: as without Haskap, a headless run starts them "
                "only in a folder it trusts; a task line `copilot: --trust-folder` trusts it)")
                ] if present else []
        return off, command, [], [*said, *lsp_said]
    servers, said = project_config.copilot_servers(
        folder, spec["server"], project_config.risk_value(spec.get("risk_socket") or ""),
        spec.get("own") or (), spec["grant"])
    given = [f"MCP server {n}" for n in servers]
    shared = os.environ.get("COPILOT_HOME") or ""
    prompt = any(a in ("-p", "--prompt") or a.startswith("--prompt=") for a in command)
    dirs: list[str] = []
    if shared and spec.get("shell") and prompt:
        # (Its hooks and repository settings in a Copilot home of the session's own, and its
        # plugins as copies of the session's own, each written by Haskap outside the jail where
        # the jail sees it read-only: _copilot_sealed.)
        loaded = (project_config.COPILOT_LSP, Path(".github") / "hooks",
                  Path(".claude") / "settings.json", Path(".claude") / "settings.local.json")
        g, s, dirs = _copilot_sealed(spec, folder, shared)
        given += g
        said += s
    else:
        loaded = (project_config.COPILOT_LSP,)
    said += [f"its {rel} (in an orchestrator's session Copilot CLI's own folder is shared by "
             "its sessions, so what only a trusted folder loads is not loaded)"
             for rel in project_config.COPILOT_TRUSTED_ONLY
             if (folder / rel).exists() and Path(rel) not in loaded
             and not (Path(rel) == Path(".github") / "copilot" and len(loaded) > 1)]
    extra = ["--additional-mcp-config", json.dumps({"mcpServers": servers},
                                                   separators=(",", ":"))] if servers else []
    extra += [a for d in dirs for a in ("--plugin-dir", d)]
    return [*extra, *off], command, given, [*said, *lsp_said]


# Returns: Why the project's own GitHub Copilot CLI extensions in ``folder`` (.github/
#   extensions) are not loaded by its session (``command``), each said ([] when they are, or it
#   has none), as upstream's gates have it (`copilot help extensions`): experimental, so off
#   without the task's `copilot: --experimental` line (the spec's "extensions" None); in a
#   headless session (-p) a project's skipped without its `copilot:
#   GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true` line. (An interactive one, in a folder Haskap
#   trusts for it, loads them, each launch approved by its --allow-all; every file of their
#   code checked as it loads: copilot_cli_adapter extensions.py.)
def _copilot_extensions_said(spec: dict, folder: Path, command: list[str]) -> list[str]:
    rel = Path(".github") / "extensions"
    if not (folder / rel).is_dir():
        return []
    given = spec.get("extensions")
    if not isinstance(given, dict):
        return [(f"its extensions ({rel}: experimental, as without Haskap loaded only with "
                 "--experimental; a task line `copilot: --experimental` gives them, each file "
                 "of their code checked by Haskap as it loads)")]
    prompt = any(a in ("-p", "--prompt") or a.startswith("--prompt=") for a in command)
    if prompt and not given.get("prompt_mode"):
        return [(f"its extensions ({rel}: as without Haskap, a headless run loads a "
                 "project's only with GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true; a task line "
                 "`copilot: GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true` gives them)")]
    return []


# Returns: (what is given, what is not given, each said, the plugin folders to give by
#   --plugin-dir) of a hosted Copilot CLI session's own home and plugins in ``folder``:
#   its home (project_config.copilot_session_home: Haskap's settings in ``shared`` with the
#   folder's hooks and how-it-works settings) and a copy of each plugin its settings turn on
#   (found in a marketplace Haskap fetched and pinned before the orchestrator started, the
#   spec's "plugins", or one in the folder: _copilot_plugins), sent to Haskap's sealing
#   service (the spec's "seal": harness.entries.copilot_sessions), which writes them outside
#   the jail where the jail sees them read-only, its plugins' hooks and servers rewritten
#   there through Haskap's checked shell and server; COPILOT_HOME set to the sealed home.
#   Where there is no such service (a machine, which Haskap cannot write into), neither is
#   given, named: a home written here could be changed by another session's agent in the
#   instant before Copilot CLI reads it.
def _copilot_sealed(spec: dict, folder: Path, shared: str):
    import secrets

    state = Path(shared).parent / "sessions" / secrets.token_hex(12)
    _private_folder(state)
    # (A deciding hook's answer is filtered on the Python running this step: on Windows the
    # jail's own, where there is no /usr/bin/python3.)
    files, links, given, said = project_config.copilot_session_home(
        shared, folder, spec["shell"], state,
        sys.executable if sys.platform == "win32" else "/usr/bin/python3")
    plugins, s = _copilot_plugins(spec, folder)
    said += s
    answer = _ask_seal(spec, {"cwd": str(folder), "home": {"files": files, "links": links},
                              "plugins": plugins, "shell": spec["shell"],
                              "server": spec["server"],
                              "risk_socket": project_config.risk_value(
                                  spec.get("risk_socket") or ""),
                              "grant": spec["grant"]})
    if answer is None:
        why = ("on this computer Haskap writes them where the orchestrator's jail sees them "
               "read-only; here it cannot, and a copy written in the jail could be changed by "
               "another session's agent before Copilot CLI reads it")
        return [], [*[s for s in said if not s.startswith("its plugin ")],
                    *([f"its hooks and repository settings ({why})"] if given else []),
                    *(f"its plugin {p['name']}@{p['market']} ({why})" for p in plugins)], []
    os.environ["COPILOT_HOME"] = answer["home"]
    said += [str(x) for x in answer.get("said") or []]
    dirs = [str(d) for d in answer.get("plugins") or []]
    given += [f"plugin {Path(d).name}@{Path(d).parent.name}" for d in dirs]
    return given, said, dirs


# Makes folder ``path`` (and its parents) private to this user (mode 0o700). On Windows, where
#   Python 3.12.4 and later turn mode 0o700 into an access list of its own that names no
#   container, which a program in Haskap's jail (an AppContainer) is refused making (WinError 5),
#   it is made without a mode and inherits the access list of the jail's folder it is in, which
#   is private to this user and its container already (as harness.runtime.file_lock.mkdir_private
#   and the jail's sitecustomize, which a step run as `python -I` does not load).
def _private_folder(path: Path) -> None:
    if sys.platform == "win32":
        path.mkdir(parents=True)
    else:
        path.mkdir(parents=True, mode=0o700)


# Returns: (each plugin the repository settings in ``folder`` turn on, as the sealing service
#   takes it ({"name", "market", "entry", "files"}: copilot_plugins.gather), what is not given,
#   each said): found in the marketplace trees Haskap fetched and pinned before the
#   orchestrator started (the spec's "plugins": {"trees": {pin key: tree}, "why": {"name@
#   marketplace": why not}, "schemes"}), or in a directory marketplace in ``folder``.
def _copilot_plugins(spec: dict, folder: Path) -> tuple[list[dict], list[str]]:
    import copilot_plugins as cp

    told = spec.get("plugins") or {}
    trees, why = told.get("trees") or {}, told.get("why") or {}
    schemes = tuple(told.get("schemes") or cp.SCHEMES)
    specs, markets, said = cp.wanted(folder)
    out: list[dict] = []
    for name, market in specs:
        def tree_of(source: dict, label: str = f"{name}@{market}") -> Path:
            key = cp.pin_key(*cp.repository(source, schemes))
            if key not in trees:
                raise cp.Withheld(why.get(label) or (
                    "a marketplace the working copy did not name as the run started: Haskap "
                    "fetches and pins those before the orchestrator starts, and its jail "
                    "reaches none"))
            return Path(trees[key])

        try:
            source = cp.market_source(market, markets)
            if source.get("source") == "directory" and isinstance(source.get("path"), str):
                root = cp.inside(folder, source["path"])
            else:
                root = tree_of(source)
            found, entry = cp.locate(root, name, tree_of)
            files, s = cp.gather(found)
        except cp.Withheld as exc:
            said.append(f"its plugin {name}@{market} ({exc})")
            continue
        said += [f"its plugin {name}@{market}: {x}" for x in s]
        out.append({"name": name, "market": market, "entry": entry, "files": files})
    return out, said


# Returns: The sealing service's answer to ``req`` (harness.entries.copilot_sessions.seal), or
#   None where there is none (its socket is not in the jail, or it says it writes nothing here).
# Errors: Refused when it refuses, or does not answer as it should.
def _ask_seal(spec: dict, req: dict) -> dict | None:
    where = spec.get("seal") or ""
    if sys.platform == "win32" and where.startswith("/run/"):
        # A Windows jail has no /run: the socket is where the jail's environment says
        # (harness.entries.rendered_skills.SOCKET_ENV, rewritten there; an orchestrator that
        # filters its agents' environment lets it through, host_agents.JAIL_PLACES).
        where = os.environ.get(SKILLS_SOCKET_ENV, "")
    if not where or not os.path.exists(where):
        return None
    try:
        with unix_client.connect(where, 300) as s:
            s.sendall(json.dumps({"copilot": req}).encode("utf-8") + b"\n")
            data = b""
            while b"\n" not in data:
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        answer = json.loads(data.split(b"\n", 1)[0] or b"{}")
    except (OSError, ValueError) as exc:
        raise Refused(f"Haskap's sealed copy of its Copilot home was not made ({exc})") from None
    if not isinstance(answer, dict):
        raise Refused("Haskap's sealed copy of its Copilot home was not made")
    if answer.get("unsealed"):
        return None
    if answer.get("refused") or not isinstance(answer.get("home"), str):
        raise Refused("Haskap's sealed copy of its Copilot home was not made: "
                      + str(answer.get("refused") or "no answer"))
    return answer


# Returns: As ``gemini``, for pi.
def pi(spec: dict, folder: Path, command: list[str]):
    options, files, _ro, said = project_config.pi_resources(folder)
    found, s = project_config.pi_extensions(folder)
    if not spec.get("trust"):
        if options or files or found:
            said = [("its skills, prompt templates, system prompt files and extensions (as "
                     "without Haskap, a headless run ignores them in a project it has not been "
                     "told to trust; a task line `pi: --approve` trusts it)")]
        return [], command, [], said
    said += s
    extra = list(options)
    packages, filtered, s = pi_packages(spec, folder, command)
    said += s
    found = [*found, *(p for p in packages if pi_package_loads(p))]
    settings, own, _ro, said = project_config.pi_settings(folder, said)
    extra += [a for flag, v in zip(own[::2], own[1::2], strict=True) if flag != "--extension"
              for a in (flag, v)]
    found += [v for flag, v in zip(own[::2], own[1::2], strict=True) if flag == "--extension"]
    if settings:
        command = pi_with_settings(command, settings)
    # (A filtered package's files, one by one: its options, each file after its option.)
    extra += filtered
    if "SYSTEM.md" in files:
        extra += ["--system-prompt", str(files["SYSTEM.md"])]
    if "APPEND_SYSTEM.md" in files:
        extra += ["--append-system-prompt", str(files["APPEND_SYSTEM.md"])]
    if found or "-e" in filtered:
        # (Each checked as it loads, by Haskap's preload in pi's own process: NODE_OPTIONS,
        # which the preload takes out of the environment again.)
        extra += [a for e in found for a in ("-e", e)]
        os.environ.update(pi_check_env(command, spec))
    given = [options[i + 1] for i in range(0, len(options), 2)] + [f".pi/{n}" for n in files] \
        + [os.path.relpath(e, folder) for e in dict.fromkeys(
            [*found, *packages, *(filtered[i + 1] for i in range(0, len(filtered), 2)),
             *own[1::2]])] + [f"setting {k}" for k in settings]
    return extra, command, given, said


# Returns: ``command`` (pi's, its Node first) reading its own settings file with the project's
#   ``settings`` under it: Haskap's stay as they are (its shell, its telemetry, the project not
#   trusted by itself), and the file, which every session reads, is not changed.
def pi_with_settings(command: list[str], settings: dict) -> list[str]:
    file = Path(os.environ["PI_CODING_AGENT_DIR"]) / "settings.json"
    base = json.loads(file.read_text(encoding="utf-8"))
    return [command[0], swap_inline({str(file): json.dumps({**settings, **base})}), *command[1:]]


# Returns: (the folders of the packages of ``folder``'s .pi/settings.json, each for pi's -e (an
#   npm one installed by the pinned npm into the run's folder of them, a git one cloned over
#   https, scripts off, as the session starts: injail/package_install.py; a local one in place),
#   the options (-e, --skill, --prompt-template, --theme, each followed by its file) that give a
#   package with filters the files its filters leave (injail/pi_filter.py), what is not given,
#   each said): pi's -e takes a package's folder whole (its extensions, skills, prompt templates
#   and themes), as its settings do one named with no filter. A filtered one whose filters are
#   not computed as pi computes them (pi_filter.Unsupported) is named, not given.
def pi_packages(spec: dict, folder: Path,
                command: list[str] | None = None) -> tuple[list[str], list[str], list[str]]:
    npm = (spec.get("pi") or {}).get("npm") or {}
    root = Path(npm.get("root") or Path(spec.get("log") or "/nonexistent").parent / "packages")
    specs, entries, said, gits = project_config.pi_packages(folder, root / "npm", root)
    dirs: dict = {}
    failed: dict = {}
    if (specs or gits) and npm:
        import package_install

        got = package_install.install({**npm, "kind": "pi", "prefix": str(root / "npm"),
                                       "packages": {"npm": specs, "git": gits}})
        dirs, failed = got["dirs"], got["failed"]
    elif specs or gits:
        said += [f"its package {x} (the working copy's settings name no package, so this run's "
                 "way out does not reach npm's registry)" for x in
                 [*(f"npm:{x}" for x in specs), *(g["source"] for g in gits)]]
    # (Where each npm or git one is installed, and its source.)
    where = {str(root / "npm" / "node_modules" / re.sub(r"(?<=.)@.*$", "", x)): x for x in specs}
    where.update({str(root / "git" / g["host"] / g["path"]): g["source"] for g in gits})
    out: list[str] = []
    filtered: list[str] = []
    installed = set(dirs.values())
    for e in entries:
        path = str(e if isinstance(e, str) else e.get("source"))
        source = where.get(path, path)
        if path in where and path not in installed:
            if npm:
                said.append(f"its package {source} (it could not be installed: "
                            f"{failed.get(source) or 'not where it was installed'})")
            continue
        if isinstance(e, str):
            out.append(path)
            continue
        try:
            files = pi_filter.resolve(path, e, command)
        except pi_filter.Unsupported as exc:
            said.append(f"its package {source} with its filters (pi's -e takes a package whole, "
                        f"and a filtered one is given file by file only as pi would compute it: "
                        f"{exc}; not given)")
            continue
        for kind, flag in (("extensions", "-e"), ("skills", "--skill"),
                           ("prompts", "--prompt-template"), ("themes", "--theme")):
            filtered += [a for f in files[kind] for a in (flag, f)]
    return out, filtered, said


# Returns: Whether pi loads anything of the package folder ``path`` its settings name: its
#   package.json's "pi" manifest, or one of its folders of resources (collectPackageResources:
#   extensions, skills, prompts, themes). One with neither gives nothing (its -e would load the
#   folder itself as an extension, which its settings never do).
def pi_package_loads(path: str) -> bool:
    p = Path(path)
    if not p.is_dir():
        return p.is_file()
    try:
        if "pi" in json.loads((p / "package.json").read_text(encoding="utf-8")):
            return True
    except (OSError, ValueError, TypeError):
        pass
    return any((p / d).exists() for d in ("extensions", "skills", "prompts", "themes"))


# Haskap's preload in pi's own process (adapters/pi_adapter/preload): each of a project's
# extensions checked as it loads.
PI_PRELOAD = Path(__file__).resolve().parents[2] / "pi_adapter" / "preload" / \
    "haskap_pi_preload.mjs"


# Returns: The variables that have a pi started as ``command`` load Haskap's preload, told the
#   folders whose code is not checked (pi's installation, Haskap's extension and preload and
#   in-jail helpers) and where its list of what it checked goes (beside ``spec``'s log).
def pi_check_env(command: list[str], spec: dict) -> dict:
    here = Path(__file__).resolve().parent
    trusted = [str(PI_PRELOAD.parent), str(here)]
    for i, a in enumerate(command):
        if a.endswith("/dist/bundle/cli.js") and len(Path(a).parents) > 5:
            trusted.append(str(Path(a).parents[5]))
        if a == "-e" and i + 1 < len(command) and command[i + 1].endswith("haskap.js"):
            trusted.append(str(Path(command[i + 1]).parent))
    record = str(Path(spec["log"]).with_name("pi-extensions-checked.jsonl")) \
        if spec.get("log") else ""
    options = os.environ.get("NODE_OPTIONS", "")
    return {"NODE_OPTIONS": (options + " " if options else "")
            + f"--import={PI_PRELOAD.as_uri()}",
            "HASKAP_PI_CHECK": json.dumps({"trusted": trusted,
                                           "check": str(here / "code_check.py"),
                                           "record": record})}


# Returns: The folder a `codex exec` ``command`` works in: its last -C/--cd, else ``cwd``.
def codex_folder(command: list[str], cwd: str) -> Path:
    found, take = cwd, False
    for a in command:
        if take:
            found, take = a, False
        elif a in ("-C", "--cd"):
            take = True
        elif a.startswith("--cd="):
            found = a[len("--cd="):]
        elif a.startswith("-C") and len(a) > 2:
            found = a[2:].removeprefix("=")
    return Path(os.path.join(cwd, found))


# Returns: The line Windows PowerShell runs Haskap's hook runner ``hook`` by, told the hook
#   list ``target`` and the hook ``hook_id`` (project_config.hook_command's ``line``): by this
#   Python, the jail's own, as Haskap's own hooks are run there (claude_settings.windows_hook).
def _windows_hook_line(hook: str, target: str, hook_id: str) -> str:
    return claude_settings.windows_hook([sys.executable, "-I", hook, target, hook_id])


# The program that serves Codex's MCP servers over HTTP in its Windows sandbox, at the head of
# its command there (adapters/codex_adapter/shim/codex_mcp_stdio_http.py SPEC --).
CODEX_MCP_PROGRAM = "codex_mcp_stdio_http.py"
# The variable holding the token Codex sends those servers (codex_adapter.runner.MCP_TOKEN_ENV).
CODEX_MCP_TOKEN_ENV = "HASKAP_MCP_TOKEN"


# Returns: As ``gemini``, for Codex. On Windows, where Codex starts no stdio MCP server in its
#   sandbox (the named pipes it makes for one are refused there), a server the folder's
#   configuration starts is served over HTTP by the program serving Haskap's own (_served,
#   _with_served), and its hooks are lines Windows PowerShell runs, as Codex runs them there
#   (their filter by this Python, the jail's own).
def codex(spec: dict, folder: Path, command: list[str]):
    present = (folder / project_config.CODEX_CONFIG).exists()
    if not spec.get("trust"):
        said = [(f"its {project_config.CODEX_CONFIG} (as without Haskap, Codex loads it only in a "
                "project marked trusted; a task line `codex: --trust-project` marks it)")
                ] if present else []
        return [], command, [], said
    served: dict = {}
    windows = {"serve": lambda name, wrapped, cfg: _served(served, folder, name, wrapped, cfg),
               "line": claude_settings.windows_hook,
               "python": sys.executable} if sys.platform == "win32" else {}
    over, pre, _started, said = project_config.codex_config(
        folder, spec["server"], spec["shell"], spec.get("risk_socket") or "",
        spec.get("own") or (), spec["grant"],
        # (A key Haskap's command sets stays Haskap's; its PreToolUse hooks are added to.)
        project_config.codex_keys(command) - {"hooks.PreToolUse"}, **windows)
    command = _with_served(list(command), served, spec) if served else list(command)
    if pre:
        at = next((i for i, a in enumerate(command)
                   if a.startswith("hooks.PreToolUse=[") and i and command[i - 1] == "-c"), None)
        if at is None:
            over = [*over, "hooks.PreToolUse=[" + ", ".join(pre) + "]"]
        else:
            command[at] = command[at][:-1] + "".join(", " + p for p in pre) + "]"
    extra = [x for o in over for x in ("-c", o)]
    given = sorted({o.split("=", 1)[0].split(".")[1] for o in over
                    if o.startswith("mcp_servers.")})
    return extra, command, [*(f"MCP server {n}" for n in given),
                            *([f"{len(pre)} PreToolUse hooks"] if pre else []),
                            *(o.split("=", 1)[0] for o in over
                              if not o.startswith("mcp_servers."))], said


# Returns: The `-c` settings of the folder's MCP server ``name`` (``wrapped``: its command line
#   through Haskap's checked server; ``cfg``: the folder's own table) served over HTTP on a port
#   of the jail's loopback, as Codex's adapter serves a working copy's on Windows
#   (codex_adapter.runner._served), added to ``served``: started in its own cwd (``folder`` by
#   default), given the variables its env_vars names, each of its own values in a variable of
#   this process's environment, which the program serving it inherits; Haskap's check where the
#   jail's environment says it is.
def _served(served: dict, folder: Path, name: str, wrapped: dict, cfg: dict) -> list[str]:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    values = dict(wrapped["env"])
    if "HASKAP_RISK_SOCKET" in values and os.environ.get("HASKAP_RISK_SOCKET"):
        values["HASKAP_RISK_SOCKET"] = os.environ["HASKAP_RISK_SOCKET"]
    n = len(served)
    env = {e: f"HASKAP_MCP_S{n}_{i}" for i, e in enumerate(sorted(values))}
    os.environ.update({env[e]: v for e, v in values.items()})
    cwd = cfg["cwd"] if isinstance(cfg.get("cwd"), str) and cfg["cwd"] else "."
    passed = [v for v in cfg["env_vars"] if isinstance(v, str)] \
        if isinstance(cfg.get("env_vars"), list) else []
    served[name] = {"port": port, "command": str(wrapped["command"]),
                    "args": [str(a) for a in wrapped["args"]],
                    "cwd": os.path.join(str(folder), cwd), "env": env, "pass": passed}
    k = f"mcp_servers.{name}"
    return [f"{k}.url={project_config.toml_string(f'http://127.0.0.1:{port}/mcp')}",
            f"{k}.bearer_token_env_var={project_config.toml_string(CODEX_MCP_TOKEN_ENV)}"]


# Returns: ``command`` with ``served`` (_served's) added to what the program at its head serves
#   (CODEX_MCP_PROGRAM SPEC --): its spec, Haskap's file (sealed), given with them in the command
#   itself, which no other session's agent can change before it is read, as a file could be.
#   A command with no such program (Codex given none of Haskap's servers) is started behind
#   ``spec``'s copy of it (mcp_http, sealed), by this Python, the run's grant kept from the
#   servers it starts, and the token Codex sends them made here, which Codex inherits.
# Errors: Refused where the command has no such program and ``spec`` names none.
def _with_served(command: list[str], served: dict, spec: dict) -> list[str]:
    at = next((i for i, a in enumerate(command[:-2])
               if os.path.basename(a) == CODEX_MCP_PROGRAM and command[i + 2] == "--"), None)
    if at is None:
        if not spec.get("mcp_http"):
            raise Refused("its MCP servers cannot be served to Codex here (its command has no "
                          "program serving them)")
        import secrets

        os.environ[CODEX_MCP_TOKEN_ENV] = secrets.token_hex(32)
        serving = {"servers": served, "drop": [spec["grant"]]}
        return [sys.executable, "-I", spec["mcp_http"],
                json.dumps(serving, separators=(",", ":")), "--", *command]
    given = command[at + 1]
    if given.startswith("{"):
        serving = json.loads(given)
    else:
        with open(given, encoding="utf-8") as f:
            serving = json.load(f)
    serving = {**serving, "servers": {**(serving.get("servers") or {}), **served}}
    return [*command[:at + 1], json.dumps(serving, separators=(",", ":")), *command[at + 2:]]


# Returns: (OpenCode's configuration for a session in ``folder``: ``base`` (the configuration
#   already given there, OPENCODE_CONFIG_CONTENT) with the folder's agents, commands, MCP
#   servers, plugin folders and AGENTS.md added, Haskap's of the same name kept; what is given;
#   what is not; the variables that have its plugins checked as they load).
#   Its plugins: with ``spec``'s "opencode" (Haskap's configuration folder for the sessions,
#   sealed, whose plugin/ and plugins/ are links to the starting process's own folder's
#   .opencode/plugin(s), /proc/self/cwd, so each session discovers its own folder's as OpenCode
#   discovers a configuration folder's), each of them and each local folder its "plugins" names
#   (before Haskap's own plugin, whose hooks then run last) checked as it loads by Haskap's
#   preload in OpenCode's own process (BUN_INSPECT_PRELOAD), every file checked again as it
#   loads (the folders are the run's to write); without it, none.
def opencode(spec: dict, folder: Path, base: dict):
    # (On Windows by the variable holding it, in OpenCode's own form: project_config.risk_value.)
    risk = spec.get("risk_socket") or ""
    parts, said = project_config.opencode_parts(
        folder, spec["server"],
        "{env:HASKAP_RISK_SOCKET}" if sys.platform == "win32" and risk else risk,
        spec.get("own") or (), spec["grant"])
    oc = spec.get("opencode") or {}
    env: dict = {}
    package_names: list[str] = []
    if not oc:
        said += [f"its plugin {p['rel']} (in an orchestrator's session OpenCode's plugins are "
                 "not checked as they load, so not given)" for p in parts["plugins"]]
        said += [f"its plugin {d} (in an orchestrator's session OpenCode's plugins are not "
                 "checked as they load, so not given)" for d in parts["plugin_dirs"]]
        said += [f"its plugin {p['spec']} (in an orchestrator's session OpenCode's plugins are "
                 "not checked as they load, so not given)" for p in parts.get("packages") or []]
        parts = {**parts, "plugin_dirs": []}
        out = project_config.opencode_merged(base, parts, spec.get("shell") or None)
    else:
        entries = [{"rel": p["rel"], "path": p["path"]} for p in parts["plugins"]]
        entries += [{"rel": d, "path": d} for d in parts["plugin_dirs"]]
        packages = parts.get("packages") or []
        installed: list = []
        if packages and oc.get("npm"):
            # Its plugin packages, installed now (as OpenCode would install them as it starts),
            # each into a folder of its own, scripts off, through the run's way out.
            import package_install

            got = {**oc["npm"], "kind": "opencode", "entries": packages,
                   "packages": [p["spec"] for p in packages]}
            installed, more, s = package_install.opencode_plugins(got, package_install.install(got))
            entries += more
            package_names = [e["rel"] for e in more]
            said += s
        elif packages:
            said += [f"its plugin {p['spec']} (a package: the working copy names none, so this "
                     "run's way out does not reach npm's registry)" for p in packages]
        # (Haskap's own plugin is this configuration's, after the folder's: its hooks run last.)
        base = {**base, "plugins": [*(base.get("plugins") or []), *installed, oc["plugin"]]}
        out = project_config.opencode_merged(base, parts, spec.get("shell") or None, oc["plugin"])
        env = {"BUN_INSPECT_PRELOAD": oc["preload"], "HASKAP_OC_PLUGINS": json.dumps({
            "entries": entries, "record": oc.get("record") or "", "check": oc["check"],
            "trusted": oc.get("trusted") or [], "recheck": True})}
    agents_md = folder / "AGENTS.md"
    if agents_md.is_file() and str(folder) != str(spec.get("workspace") or ""):
        out["instructions"] = list(dict.fromkeys([*(out.get("instructions") or []),
                                                  str(agents_md)]))
    given = [*(f"agent {n}" for n in parts["agents"]), *(f"command {n}" for n in parts["commands"]),
             *(f"MCP server {n}" for n in parts["servers"]),
             *(f"setting {k}" for k in parts["settings"]),
             *((f"plugin {p['rel']}" for p in parts["plugins"]) if oc else ()),
             *(f"plugin {d}" for d in parts["plugin_dirs"]),
             *(f"plugin package {n}" for n in package_names)]
    return out, given, said, env


# OpenCode's options that take a value, and its subcommands (packages/cli/src/commands/
# commands.ts): what of its arguments is not the folder its terminal starts in.
OPENCODE_VALUED = ("--server", "--session", "-s", "--prompt", "--log-level", "--completions")
OPENCODE_SUBCOMMANDS = frozenset({
    "upgrade", "update", "uninstall", "acp", "api", "debug", "agents", "config", "heap-dump",
    "paths", "auth", "mcp", "plugin", "models", "stats", "mini", "run", "session", "service",
    "serve", "export", "import"})


# Returns: The folder an OpenCode started with ``args`` works in: the folder named to its
#   terminal (`opencode [options] <dir>`, which it changes to as it starts), else ``cwd``.
def opencode_folder(args: list[str], cwd: str) -> Path:
    at = opencode_folder_at(args)
    return Path(os.path.join(cwd, args[at])) if at is not None else Path(cwd)


# Returns: The index in ``args`` of the folder named to OpenCode's terminal, or None.
def opencode_folder_at(args: list[str]) -> int | None:
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            return i + 1 if i + 1 < len(args) else None
        if a in OPENCODE_VALUED:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        return None if a in OPENCODE_SUBCOMMANDS else i
    return None


# Returns: The sh lines (for the wrapper's eval) that give an OpenCode started with ``args`` in
#   ``cwd`` its configuration ``out`` and ``env``; for a folder named to its terminal, started
#   from that folder, named by its full path (its server, which discovers a session's plugins
#   by the folder it works in, works in the folder it was started from).
def opencode_lines(out: dict, env: dict, args: list[str], cwd: str) -> str:
    import shlex

    lines = [f"export OPENCODE_CONFIG_CONTENT={shlex.quote(json.dumps(out, separators=(',', ':')))}",
             *(f"export {k}={shlex.quote(v)}" for k, v in env.items())]
    at = opencode_folder_at(args)
    if env and at is not None:
        full = os.path.abspath(os.path.join(cwd, args[at]))
        args = [*args[:at], full, *args[at + 1:]]
        lines += [f"cd -- {shlex.quote(full)} || exit 64",
                  "set -- " + " ".join(shlex.quote(a) for a in args)]
    return "\n".join(lines) + "\n"


# Records what a session in ``folder`` was given and not (``spec``'s log), and says what is not
#   given on standard error.
def record(spec: dict, folder: Path, given: list[str], said: list[str]) -> None:
    if said:
        sys.stderr.write("".join(f"Haskap: of this folder's own configuration, not given: {s}.\n"
                                 for s in said))
    if spec.get("log"):
        try:
            with open(spec["log"], "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": time.time(), "host": spec.get("host"),
                                    "cwd": str(folder), "given": given,
                                    "not_given": said}) + "\n")
        except OSError:
            pass


HOSTS = {"gemini-cli": gemini, "qwen-code": qwen, "copilot-cli": copilot, "pi": pi,
         "codex": codex}


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("--", "--opencode"):
        sys.stderr.write("project_session.py SPEC -- COMMAND (with its mark) | SPEC --opencode\n")
        return REFUSED
    try:
        spec = json.loads(argv[0])
        if spec.get("pylib"):
            sys.path.append(str(spec["pylib"]))
        cwd = os.getcwd()
        if argv[1] == "--opencode":
            try:
                base = json.loads(os.environ.get("OPENCODE_CONFIG_CONTENT") or "{}")
            except ValueError:
                base = {}
            folder = opencode_folder(argv[2:], cwd)
            out, given, said, env = opencode(spec, folder, base if isinstance(base, dict) else {})
            record(spec, folder, given, said)
            sys.stdout.write(opencode_lines(out, env, argv[2:], cwd))
            return 0
        command = argv[2:]
        if MARK not in command:
            sys.stderr.write("project_session.py: the command has no mark\n")
            return REFUSED
        folder = codex_folder(command, cwd) if spec["host"] == "codex" else Path(cwd)
        # (A folder whose configuration is covered, an interactive Codex's or GitHub Copilot
        # CLI's that trusts it itself: read from Haskap's copy of what it holds, "copies".)
        copies = spec.get("copies") or {}
        source = copies.get(os.path.abspath(folder)) or copies.get(os.path.realpath(folder))
        extra, command, given, said = HOSTS[spec["host"]](
            spec, Path(source) if source else folder, command)
        record(spec, folder, given, said)
    except Refused as exc:
        sys.stderr.write(f"Haskap: this folder's own configuration is refused: {exc}.\n")
        return REFUSED
    except Exception as exc:  # noqa: BLE001 - fails closed, saying why
        sys.stderr.write(f"Haskap could not read this folder's own configuration ({exc}); the "
                         "agent is not started.\n")
        return REFUSED
    at = command.index(MARK)
    out = [*command[:at], *extra, *command[at + 1:]]
    if sys.platform == "win32":
        # Windows has no exec: os.execv starts another process with its arguments joined
        # unquoted (an empty one, or one with spaces, lost) and ends this one at once, so its
        # caller would not wait for it. The agent is started and waited for instead, this
        # process first closed to the jail's other programs, as it holds the agent's grant in
        # its environment while it waits (confine.protect_process).
        import subprocess

        import confine

        if not confine.protect_process():
            sys.stderr.write("Haskap could not close the agent's session step to the jail's "
                             "other programs; the agent is not started.\n")
            return REFUSED
        try:
            return subprocess.call(out)
        except OSError as exc:
            sys.stderr.write(f"Haskap could not start the agent: {exc}\n")
            return REFUSED
    os.execv(out[0], out)
    return REFUSED  # not reached


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
