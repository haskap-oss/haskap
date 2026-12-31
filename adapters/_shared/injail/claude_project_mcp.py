# adapters/_shared/injail/claude_project_mcp.py
# Purpose: Gives a hosted Claude Code session the MCP servers of the folder it starts in (the
#   .mcp.json files Claude Code reads as its project's: the one in its folder and in each folder
#   above it, a nearer one's server replacing a farther one's of the same name), approved as the
#   orchestrator's own Claude settings approve them (Gas City's city-wide settings:
#   enableAllProjectMcpServers, enabledMcpjsonServers, disabledMcpjsonServers, as Claude Code
#   decides: a disabled server never, then an enabled one or every one), each through Haskap's
#   controls: a server it starts (stdio) has its command line started by Haskap's checked server
#   (checked_server.py: checked first, run confined and without the grant, every program it then
#   starts checked at exec), its ${VAR} and ${VAR:-default} references given here as Claude Code
#   would give them, but the grant's variables (HASKAP_CLIENT_ONLY), which are given as "", and
#   those variables emptied in its environment; a server it reaches by URL on this computer's
#   loopback, or by https on port 443 at one of SPEC's "hosts" (the hosts of the project's own
#   URL servers Haskap read before the run started, url_hosts, which the run's way out opens
#   for this run alone, each connection recorded: LaunchPlan.hosts), its headers helper (a
#   command Claude Code runs for its headers) run by Haskap's checked shell (SPEC's "shell":
#   checked first, confined, without the grant), never without it. Each server given is
#   passed by --mcp-config as
#   JSON (beside Haskap's own servers), its tools allowed whole ("mcp__<name>": the orchestrator
#   runs its sessions with every tool allowed, so upstream would ask about none), the city's deny
#   rules still refusing any. Claude Code itself reads no .mcp.json (--strict-mcp-config, no
#   setting sources). What it does not give is said on its standard error and in the run's log.
#   Also for a project's own settings (adapters/_shared/claude_project.py): SPEC's "headless"
#   approves, in a headless session (-p, --print), every server not disabled, as Claude Code
#   does there (its non_interactive approval, with its project settings source on); its
#   "whose" names whose settings approve them; its "add_cwd" adds the session's folder by
#   --add-dir, so Claude Code reads that folder's CLAUDE.md files as a project's
#   (CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD, which the wrapper's environment sets), and
#   its CLAUDE.local.md, which Claude Code reads only from a local setting source (one that
#   would also run that folder's settings.local.json hooks unchecked), by a folder of its own
#   under SPEC's "local_md" given by --add-dir too, whose CLAUDE.md imports it
#   (local_md_stub): Claude Code reads it there itself, its own @imports from its own folder.
#   With SPEC's "settings" (hosted Claude Code: adapters/_shared/host_agents.py), the session's
#   own folder's project settings too, read as it starts (its .claude/settings.json and
#   settings.local.json, merged as Claude Code merges them), so a worktree's own settings, and
#   a change a session made to them, are what the next session there gets: given under the
#   orchestrator's (the command's --settings, which Claude Code reads as its flag settings, over
#   a project's: a key both set keeps the orchestrator's) through Haskap's controls
#   (injail/claude_settings.with_project_settings: its hooks by Haskap's checked shell, its
#   deciding hooks' answers filtered, its permissions, its other settings), its MCP approvals
#   with the orchestrator's (the orchestrator's enableAllProjectMcpServers where it sets one, as
#   Claude Code keeps a flag setting's; the lists joined); a file that is the orchestrator's
#   own settings (SPEC's settings "same_as": Gas City's city-wide settings, which a session in
#   the city folder would read again as its project's) is not read twice.
#   Run by Haskap's Claude Code wrapper (adapters/_shared/host_agents.py, wrapper_text) as
#   `claude_project_mcp.py SPEC -- COMMAND...`: SPEC is JSON ({"all", "enabled", "disabled",
#   "server", "risk_socket", "env", "log", and optionally "hosts", "shell", "all_set",
#   "headless", "whose",
#   "add_cwd", "local_md", "settings": {"shell", "same_as", "controls_env"}});
#   COMMAND is the session's own command, whose one
#   MARK argument is where the servers go (it is left out when none is given); its first
#   --allowedTools value gets the servers' tools. It then becomes COMMAND (exec).
# Used by: the Claude Code wrapper host_agents.wrapper_text writes, inside the orchestrator's
#   jail. Standard library only, and what is beside it (claude_settings.py,
#   plain_file.py).

from __future__ import annotations

import ipaddress
import json
import os
import re
import shlex
import sys
import time
import urllib.parse

try:
    from . import claude_settings, plain_file
except ImportError:  # (run as a program in a jail, beside it)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import claude_settings
    import plain_file

MARK = "--haskap-project-mcp"
CLIENT_ONLY_ENV = "HASKAP_CLIENT_ONLY"
# Claude Code's variable references in a .mcp.json: ${NAME} and ${NAME:-default}.
_REF = re.compile(r"\$\{([^}:]+)(?::-([^}]*))?\}")
# What Claude Code puts in a tool's name for a server's name (anything but these is "_").
_NAME = re.compile(r"[^A-Za-z0-9_-]")
_LOOPBACK = ("localhost",)


# Returns: The .mcp.json files Claude Code reads for a session in ``cwd``: the one in each folder
#   from the root's child down to ``cwd`` (the root's own is not read), farthest first.
def mcp_files(cwd: str) -> list[str]:
    out, here = [], os.path.abspath(cwd)
    while here != os.path.dirname(here):
        out.append(os.path.join(here, ".mcp.json"))
        here = os.path.dirname(here)
    return list(reversed(out))


# Returns: ``value`` (text, or a list or mapping of it) with each variable reference given as
#   Claude Code gives it: from ``env``, else its default, else left as it is; a grant variable
#   (``hidden``) as "".
def expand(value, env: dict, hidden: set):
    if isinstance(value, str):
        def one(m):
            name, default = m.group(1), m.group(2)
            if name in hidden:
                return ""
            if name in env:
                return env[name]
            return default if default is not None else m.group(0)
        return _REF.sub(one, value)
    if isinstance(value, list):
        return [expand(v, env, hidden) for v in value]
    if isinstance(value, dict):
        return {k: expand(v, env, hidden) for k, v in value.items()}
    return value


# A host name the run's way out may open (harness.entries.manifest _HOST's form).
_HOSTNAME = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$")


# Returns: The host the run's way out would open for a server at ``url``: its name, for an
#   https URL on port 443 naming a host (not an address); "" for any other.
def way_out_host(url: str) -> str:
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:
        return ""
    host = (u.hostname or "").lower().rstrip(".")
    return host if u.scheme == "https" and port in (None, 443) and _HOSTNAME.match(host) \
        else ""


# Returns: The hosts of the URL servers (http, sse) of the .mcp.json ``path`` that are not on
#   this computer's loopback, each as the run's way out would open it (way_out_host), and not
#   disabled (``disabled``); ``env`` gives their ${VAR} references as a session would. A file
#   that is not one, or not truly in ``within`` when given, is read as none.
def url_hosts(path, disabled=(), env=None, within=None) -> list[str]:
    try:
        doc = json.loads(plain_file.read_text(path, within=within))
    except (OSError, ValueError):
        return []
    got = doc.get("mcpServers") if isinstance(doc, dict) else None
    out = []
    for name, cfg in (got or {}).items() if isinstance(got, dict) else ():
        if name in disabled or not isinstance(cfg, dict):
            continue
        cfg = expand(cfg, env or {}, set())
        url = cfg.get("url")
        if cfg.get("type") in ("http", "sse") and isinstance(url, str) and not loopback(url):
            host = way_out_host(url)
            if host:
                out.append(host)
    return list(dict.fromkeys(out))


# Returns: Whether ``url`` is on this computer's loopback.
def loopback(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname or ""
    if host in _LOOPBACK:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# Returns: (the servers to give, by name, each in Claude Code's --mcp-config form, through
#   Haskap's controls; what is not given, each said) for a session in ``cwd`` under ``spec``,
#   with ``env`` its environment.
def servers(cwd: str, spec: dict, env: dict, headless: bool = False) -> tuple[dict, list[str]]:
    found: dict = {}
    whose = str(spec.get("whose") or "the city's settings")
    said: list[str] = []
    for path in mcp_files(cwd):
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError) as exc:
            said.append(f"{path} could not be read as JSON ({exc}), so none of its servers "
                        "is started (as Claude Code would)")
            continue
        got = doc.get("mcpServers") if isinstance(doc, dict) else None
        if isinstance(got, dict):
            found.update(got)
    hidden = {n.strip() for n in str(env.get(CLIENT_ONLY_ENV) or "").split(",") if n.strip()}
    known = {k: v for k, v in {**env, **(spec.get("env") or {})}.items() if k not in hidden}
    enabled, disabled = set(spec.get("enabled") or ()), set(spec.get("disabled") or ())
    out: dict = {}
    for name, cfg in found.items():
        if name in disabled:
            said.append(f"{name}: disabled by {whose} (disabledMcpjsonServers)")
            continue
        if not (spec.get("all") or name in enabled or (headless and spec.get("headless"))):
            said.append(f"{name}: not approved by {whose} (enableAllProjectMcpServers "
                        "or enabledMcpjsonServers)")
            continue
        if not isinstance(cfg, dict):
            said.append(f"{name}: not a server Claude Code would take")
            continue
        cfg = expand(cfg, known, hidden)
        # (Claude Code gives the references left again: none may name the grant's.)
        if any(m.group(1) in hidden for m in _REF.finditer(json.dumps(cfg))):
            said.append(f"{name}: it would be given a variable of the grant's")
            continue
        kind = cfg.get("type") or ("stdio" if "command" in cfg else "")
        if kind == "stdio":
            command, args, own = cfg.get("command"), cfg.get("args") or [], cfg.get("env") or {}
            if not isinstance(command, str) or not command \
                    or not isinstance(args, list) or not all(isinstance(a, str) for a in args) \
                    or not isinstance(own, dict) \
                    or not all(isinstance(v, str) for v in own.values()):
                said.append(f"{name}: not a server Claude Code would take")
                continue
            loads = sorted(k for k in own if claude_settings.claude_env_loads(k))
            if loads:
                said.append(f"{name}: its environment names {loads[0]}, which would change "
                            "what the checked command line runs")
                continue
            out[name] = {"type": "stdio", "command": spec["server"],
                         "args": ["-c", shlex.join([command, *args])],
                         "env": {**own, **{n: "" for n in hidden},
                                 **({"HASKAP_RISK_SOCKET": spec["risk_socket"]}
                                    if spec.get("risk_socket") else {})}}
        elif kind in ("http", "sse") and isinstance(cfg.get("url"), str):
            helper = cfg.get("headersHelper")
            opened = {str(h).lower() for h in spec.get("hosts") or ()}
            if helper is not None and not (isinstance(helper, str) and helper
                                           and spec.get("shell")):
                said.append(f"{name}: its headersHelper is a command Haskap's check does not "
                            "see, so it is not reached")
            elif not loopback(cfg["url"]) and way_out_host(cfg["url"]) not in opened:
                said.append(f"{name}: {cfg['url']} is not on this computer, and the run's way "
                            "out opens only the hosts of the project's own servers by https on "
                            "port 443, read before the run started")
            else:
                out[name] = {k: v for k, v in cfg.items()
                             if k in ("type", "url", "headers")} | {"type": kind}
                if helper is not None:
                    # (Claude Code runs it by its shell: here by Haskap's checked shell.)
                    out[name]["headersHelper"] = (f"{shlex.quote(str(spec['shell']))} -c "
                                                  f"{shlex.quote(helper)}")
        else:
            said.append(f"{name}: a {kind or 'kind of'} server Haskap does not start")
    return out, said


# Returns: ``command`` with the servers ``given`` in place of its MARK (beside its own
#   --mcp-config value, where it has one) and their tools added to its first --allowedTools
#   value; the MARK left out when none is given.
def with_servers(command: list[str], given: dict) -> list[str]:
    at = command.index(MARK)
    head, tail = command[:at], command[at + 1:]
    if not given:
        return [*head, *tail]
    config = json.dumps({"mcpServers": given}, separators=(",", ":"))
    tools = ",".join(f"mcp__{_NAME.sub('_', n)}" for n in given)
    if "--allowedTools" in head:
        i = head.index("--allowedTools") + 1
        head[i] = f"{head[i]},{tools}" if head[i] else tools
        extra = []
    else:
        extra = ["--allowedTools", tools]
    if "--mcp-config" in head:
        i = head.index("--mcp-config") + 2
        head[i:i] = [config]
    else:
        extra = ["--mcp-config", config, *extra]
    return [*head, *extra, *tail]


# A working folder's own instructions Claude Code reads only from a local setting source.
LOCAL_MD = "CLAUDE.local.md"


# Returns: The folder under ``root`` (one per working folder) whose CLAUDE.md imports ``local``
#   (a working folder's CLAUDE.local.md, "@<its path>", a space in it escaped as Claude Code
#   reads an import's), so a session given that folder by --add-dir (with
#   CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD) reads it as the pinned 2.1.332 reads an
#   imported file: at its own path, its own @imports from its own folder, labelled as project
#   instructions (its "private project instructions" label is a local setting source's alone);
#   None for a path an import cannot name (another kind of white space in it).
def local_md_stub(local: str, root: str) -> str | None:
    import hashlib

    local = os.path.abspath(local)
    if re.search(r"[^\S ]", local):
        return None
    folder = os.path.join(root, hashlib.sha256(local.encode("utf-8")).hexdigest()[:16])
    os.makedirs(folder, exist_ok=True)
    text = "@" + local.replace(" ", "\\ ") + "\n"
    target = os.path.join(folder, "CLAUDE.md")
    try:
        with open(target, encoding="utf-8") as f:
            if f.read() == text:
                return folder
    except OSError:
        pass
    tmp = f"{target}.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, target)
    return folder


# Returns: (the project settings of the folder ``cwd`` as Claude Code merges them (its
#   .claude/settings.json, then settings.local.json over it), what of them is not read, each
#   said); a file of ``same_as`` (the orchestrator's own settings) is not read again.
def project_settings(cwd: str, same_as=()) -> tuple[dict, list[str]]:
    merged: dict = {}
    said: list[str] = []
    own = {os.path.realpath(p) for p in same_as}
    for rel in claude_settings.SETTINGS_FILES:
        path = os.path.join(cwd, rel)
        if os.path.islink(path):
            said.append(f"{rel} (a link, which Haskap does not follow)")
            continue
        if not os.path.isfile(path) or os.path.realpath(path) in own:
            continue
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError) as exc:
            # (Claude Code skips a settings file it cannot parse, saying so.)
            said.append(f"{rel} (not JSON Claude Code would read: {exc})")
            continue
        if not isinstance(doc, dict):
            said.append(f"{rel} (not a JSON object)")
            continue
        merged = claude_settings.merge(merged, doc)
    return merged, said


# Returns: (``command`` with the session's own folder's project settings given through Haskap's
#   controls (SPEC's "settings"), ``spec`` with their MCP approvals joined to the orchestrator's,
#   what is not given, each said).
def with_folder_settings(command: list[str], spec: dict, cwd: str
                         ) -> tuple[list[str], dict, list[str]]:
    told = spec["settings"]
    settings, said = project_settings(cwd, told.get("same_as") or ())
    if not settings:
        return command, spec, said
    env = {k: "" for k in told.get("controls_env") or ()}
    flags, approvals, left = claude_settings.with_project_settings(
        tuple(command), env, settings, told["shell"])
    said += left
    spec = dict(spec)
    # (A flag setting's enableAllProjectMcpServers is kept over a project's, as Claude Code keeps
    # it; the server lists are joined, as Claude Code joins a setting's lists.)
    if not spec.get("all_set"):
        spec["all"] = bool(spec.get("all") or approvals.get("all"))
    spec["enabled"] = [*(spec.get("enabled") or ()), *approvals.get("enabled", ())]
    spec["disabled"] = [*(spec.get("disabled") or ()), *approvals.get("disabled", ())]
    return list(flags), spec, said


# Returns: The --add-dir arguments that have a session in ``cwd`` read its folder's CLAUDE.md
#   files as a project's, and its CLAUDE.local.md by a folder of its own under SPEC's
#   "local_md" (local_md_stub).
def folder_dirs(spec: dict, cwd: str) -> list[str]:
    added = [f"--add-dir={cwd}"]
    local = os.path.join(cwd, LOCAL_MD)
    if spec.get("local_md") and os.path.isfile(local):
        stub = local_md_stub(local, spec["local_md"])
        if stub is not None:
            added.append(f"--add-dir={stub}")
    return added


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] != "--" or MARK not in argv[2:]:
        sys.stderr.write("claude_project_mcp.py SPEC -- COMMAND (with its mark)\n")
        return 64
    spec, command = json.loads(argv[0]), argv[2:]
    headless = any(a in ("-p", "--print") for a in command)
    settings_said: list[str] = []
    if spec.get("settings"):
        try:
            command, spec, settings_said = with_folder_settings(command, spec, os.getcwd())
        except Exception as exc:  # noqa: BLE001 - fails closed, saying why
            sys.stderr.write(f"Haskap could not read this folder's own Claude Code settings "
                             f"({exc}); the session is not started.\n")
            return 64
        if settings_said:
            sys.stderr.write("".join(f"Haskap: of this folder's own Claude Code settings, not "
                                     f"given: {s}.\n" for s in settings_said))
    given, said = servers(os.getcwd(), spec, dict(os.environ), headless)
    if said:
        sys.stderr.write("".join(f"Haskap: project MCP server {s}.\n" for s in said))
    if spec.get("log"):
        try:
            with open(spec["log"], "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": time.time(), "cwd": os.getcwd(),
                                    "given": sorted(given), "not_given": said,
                                    **({"settings_not_given": settings_said}
                                       if settings_said else {})}) + "\n")
        except OSError:
            pass
    if spec.get("add_cwd"):
        # (Where its mark is: after Haskap's flags, before the orchestrator's arguments.)
        at = command.index(MARK)
        command = [*command[:at], *folder_dirs(spec, os.getcwd()), *command[at:]]
    out = with_servers(command, given)
    if sys.platform == "win32":
        # Windows has no exec: os.execv starts another process with its arguments joined
        # unquoted (an empty one, or one with spaces, lost) and ends this one at once, so its
        # caller would not wait for it. The agent is started and waited for instead.
        import subprocess

        try:
            return subprocess.call(out)
        except OSError as exc:
            sys.stderr.write(f"Haskap could not start the agent: {exc}\n")
            return 64
    os.execv(out[0], out)
    return 64  # not reached


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
