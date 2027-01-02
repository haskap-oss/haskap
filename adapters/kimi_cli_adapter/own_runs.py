# adapters/kimi_cli_adapter/own_runs.py
# Purpose: What Kimi CLI's own runs in Haskap have beyond one task that is forgotten (its
#   ``change``, ``terminal``, ``web`` and ``vis`` entry points on Linux; ``applies``):
#   * the task's "kimi:" lines, its own command line's options (VALUED, ALONE; each not given says
#     why: REFUSED), read by adapters/_shared/own_sessions.py;
#   * its sessions kept between runs, in Haskap's home for the entry (sessions/<id>/), shown to it
#     where it looks for those of the folder it works in (``linked``: its sessions/<md5 of the
#     folder> is a link to them, its kimi.json names this run's folder), so `kimi: --continue`
#     and `kimi: --session <id>`, its terminal's /sessions, its web page and its visualizer have
#     them. A session's system prompt, kept with it, names the folder it was in: it is given this
#     run's (``moved``);
#   * a plugin of the project (`kimi: --plugin <folder>`, what `kimi plugin install <folder>`
#     does): its skills and its tools, each tool's command started by Haskap's checked server
#     (checked first, without the run's grant, each program it starts checked at exec). A plugin
#     that asks for the model's key is not given it: the key never reaches a program it starts;
#   * the MCP servers of a file of the project (`kimi: --mcp-config-file <file>`), each started by
#     the same checked server;
#   * an agent file of the project (`kimi: --agent-file <file>`), or Kimi CLI's other built-in
#     agent (`kimi: --agent okabe`), its own web tools off as in the default's. One that names a
#     Python tool of the project is refused: it would run in Kimi CLI's own process, which holds
#     the run's grant;
#   * its own terminal on the run's page (adapters/_shared/terminal.py), its shell mode's lines
#     (Ctrl-X) run by Haskap's checked shell, as in an orchestrator's terminal.
#   A run an orchestrator hosts, a skill pack's (no session is kept), and Windows and Mac runs are
#   as runner.py's header says.
# Used by: adapters/kimi_cli_adapter/runner.py; tests/entries/test_kimi_own_runs.py.

from __future__ import annotations

import json
import re
import shlex
import sys
import time
from hashlib import md5
from pathlib import Path

from adapters._shared import own_sessions
from adapters._shared.injail import plain_file
from adapters._shared.project_copy import copy_plugin
from harness.runtime import file_lock

TERMINAL = "terminal"
POINTS = ("change", TERMINAL, "web", "vis")
# Haskap's launcher of its own runs (see its header).
SERVER = Path(__file__).resolve().parent / "shim" / "haskap_kimi_server.py"
LAUNCHER = Path(__file__).resolve().parent / "shim" / "haskap_kimi_start.py"
VALUED = ("--agent", "--agent-file", "--max-ralph-iterations", "--max-retries-per-step",
          "--max-steps-per-turn", "--mcp-config-file", "--plugin", "--session", "--skills-dir")
ALONE = ("--afk", "--continue", "--no-thinking", "--plan", "--thinking", "--yolo")
ALIASES = {"-S": "--session", "-r": "--session", "--resume": "--session", "-C": "--continue",
           "-y": "--yolo", "--yes": "--yolo", "--auto-approve": "--yolo"}
_MODEL = "the run's model is chosen in Haskap, and its grant holds no other"
_READ = "Haskap reads its output"
REFUSED = {
    **dict.fromkeys(("--model", "-m"), _MODEL),
    **dict.fromkeys(("--config", "--config-file"),
                    "its configuration holds Haskap's check of its commands and the run's model"),
    **dict.fromkeys(("--print", "--input-format", "--output-format", "--final-message-only",
                     "--quiet", "--acp", "--wire", "--verbose", "--debug"), _READ),
    **dict.fromkeys(("--prompt", "-p", "--command", "-c"), "the task is its prompt"),
    **dict.fromkeys(("--work-dir", "-w"), "it works on the run's working copy"),
    "--add-dir": "it sees the working copy, and the Library files you add to the run",
    "--mcp-config": "put the servers in a file of the project and give --mcp-config-file",
}
TERMINAL_ONLY = ("--afk", "--yolo")

SESSIONS = "sessions"
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,79}")
CONTEXT = "context.jsonl"
# Which folder a kept session was last worked on in (Haskap's note, in the session's folder).
FOLDER = "haskap-folder.txt"
# What a run is told of its session (its scratch): its id.
RECORD = "kimi-session.json"
# Kimi CLI's own web tools aside, the tools an agent file may name: Kimi CLI's.
OWN_TOOLS = "kimi_cli."


# Returns: Whether this run is one of Kimi CLI's own (the header).
def applies(ctx) -> bool:
    return (sys.platform.startswith("linux") and ctx.entry.id == "kimi-cli" and not ctx.pack
            and ctx.entry_point.id in POINTS and not (ctx.inputs or {}).get("hosted"))


# Returns: (what the "kimi:" lines of task ``text`` give, the text without them).
# Errors: ValueError for an option that is not given, or not in this kind of run.
def read(text: str, terminal: bool) -> tuple[own_sessions.Given, str]:
    given, rest = own_sessions.read(text, "kimi", VALUED, ALONE, (), ALIASES, REFUSED)
    for flag, _value in given.options:
        if flag in TERMINAL_ONLY and not terminal:
            raise ValueError(f"the task's kimi: line gives {flag}, which works only in its "
                             "terminal (here nothing waits for you)")
    for pair in (("--continue", "--session"), ("--agent", "--agent-file"),
                 ("--thinking", "--no-thinking")):
        if all(given.value(f) is not None for f in pair):
            raise ValueError(f"the task's kimi: line gives {pair[0]} or {pair[1]}, not both")
    if (given.value("--agent") or "default") not in ("default", "okabe"):
        raise ValueError("Kimi CLI's built-in agents are default and okabe")
    return given, rest


# ---- Its kept sessions

# Returns: The folder the project's sessions are kept in, the only one its runs are given.
def sessions(at: own_sessions.Place) -> Path:
    return own_sessions.kept(own_sessions.own(at, _bring), SESSIONS, ID)


# Copies to ``folder`` the project's sessions of when every project's were kept together: those noted as
# in a working copy of it.
def _bring(at: own_sessions.Place, folder: Path) -> None:
    for note in (at.home / SESSIONS).glob(f"*/{FOLDER}"):
        if own_sessions.worked_in(at, own_sessions.text(note.parent, FOLDER).strip()):
            own_sessions.brought(at.home, f"{SESSIONS}/{note.parent.name}", folder)


# Shows its kept sessions to Kimi CLI in its folder ``share`` as those of this run's working copy (the
# header), the last one named ``last`` (when there is one).
def linked(at: own_sessions.Place, share: Path, last: str = "") -> None:
    here = str(at.workspace.resolve())
    root = share / "sessions"
    root.mkdir(exist_ok=True)
    (root / md5(here.encode("utf-8")).hexdigest()).symlink_to(sessions(at))
    (share / "kimi.json").write_text(json.dumps({"work_dirs": [
        {"path": here, "kaos": "local", "last_session_id": last or None}]}), encoding="utf-8")


# Returns: (the id of the session this run works in: the one the options ``given`` go on with,
#   those taken out of them, else a new one's; whether it goes on with one).
# Errors: ValueError when there is none to go on with.
def resumed(at: own_sessions.Place, given: own_sessions.Given) -> tuple[str, bool]:
    import uuid

    named, last = given.pop("--session"), given.pop("--continue") is not None
    if named is None and not last:
        return str(uuid.uuid4()), False
    sid = named if named and named.lower() != "last" else own_sessions.last(at, ID)
    if not sid:
        raise own_sessions.NoSession("there is no earlier session of Kimi CLI to go on with")
    folder = sessions(at) / sid
    if not ID.fullmatch(sid) or not own_sessions.fetched(at, folder.parents[1], f"{SESSIONS}/{sid}") \
            or not (folder / CONTEXT).is_file():
        raise ValueError(f"Kimi CLI has no session {sid} kept")
    moved(folder, at.workspace)
    return sid, True


# Names ``workspace``, this run's working copy, where the session kept in ``folder`` names the one
# it was in last: its system prompt, and its sub-agents'.
def moved(folder: Path, workspace: Path) -> None:
    here = str(Path(workspace).resolve())
    was = own_sessions.text(folder, FOLDER).strip()
    if not was or was == here:
        return
    for file in (folder / CONTEXT, *folder.glob(f"subagents/*/{CONTEXT}")):
        own_sessions.rewritten(folder, file.relative_to(folder).as_posix(),
                               lambda text: "\n".join(_line_in(x, was, here) for x in text.split("\n")))
    own_sessions.put(folder, FOLDER, here)


# Returns: Line ``line`` of a session's context, its folder ``here`` where a system prompt names ``was``.
def _line_in(line: str, was: str, here: str) -> str:
    said = _system_prompt(line)
    if was not in said:
        return line
    return json.dumps({**json.loads(line), "content": said.replace(was, here)})


# Returns: The system prompt that ``line`` of a session's context is, "" for any other line.
def _system_prompt(line: str) -> str:
    try:
        m = json.loads(line)
    except ValueError:
        return ""
    said = m.get("content") if isinstance(m, dict) and m.get("role") == "_system_prompt" else ""
    return said if isinstance(said, str) else ""


# As ``moved``, every kept session but those another run is working in (a page or terminal that lets the
# person open any of them).
def all_moved(at: own_sessions.Place) -> None:
    others = own_sessions.others(at)
    for folder in sessions(at).iterdir():
        if folder.is_dir() and not (others and own_sessions.used(
                others, folder.name, own_sessions.text(folder, FOLDER), folder / CONTEXT)):
            moved(folder, at.workspace)


# Returns: The session a run left as its last (``record``, RECORD in its scratch; ``share`` its
#   folder, whose kimi.json names what its terminal or page ended in), or "" for none.
def session_of(at: own_sessions.Place, record: Path, share: Path) -> str:
    try:
        doc = json.loads(own_sessions.text(record.parent, record.name, 4096))
    except (OSError, ValueError):
        return ""
    try:
        meta = json.loads(own_sessions.text(share, "kimi.json", 1 << 20))
        left = str(meta["work_dirs"][0].get("last_session_id") or "")
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        left = ""
    # (Its web page notes none: the one changed last while it was open.)
    changed = own_sessions.newest(sessions(at).glob(f"*/{CONTEXT}"))
    if changed is not None and changed.stat().st_mtime < float(doc.get("since") or 0):
        changed = None
    found = (left, str(doc.get("id") or ""), changed.parent.name if changed is not None else "")
    return next((s for s in found if s and ID.fullmatch(s)
                 and (sessions(at) / s / CONTEXT).is_file()), "")


# Notes that a run in ``workspace`` started on session ``sid`` in ``record``.
def started(record: Path, sid: str) -> None:
    record.write_text(json.dumps({"id": sid, "since": time.time() - 1}), encoding="utf-8")


# Notes session ``sid`` as the last one of the project in ``workspace``, and for each session of
# this run's (it, and those whose system prompt names this folder: its page may start several; any
# other new one is a run's that is going on) which folder it was in.
def ended(at: own_sessions.Place, sid: str) -> bool:
    here = str(at.workspace.resolve())
    for folder in sessions(at).iterdir():
        if folder.is_dir() and not own_sessions.text(folder, FOLDER) and (folder.name == sid or any(
                own_sessions.names(_system_prompt(line), (here,))
                for line in own_sessions.text(folder, CONTEXT).split("\n"))):
            own_sessions.put(folder, FOLDER, here)
    if ID.fullmatch(sid):
        own_sessions.unbroken(at, sessions(at) / sid, CONTEXT)
    own_sessions.note_last(at, sid, ID)
    return bool(sid)


# ---- What a task's lines name of the project

# Returns: The path ``value`` names in the project ``workspace``.
# Errors: ValueError when it is not there.
def in_project(workspace: Path, value: str, folder: bool) -> Path:
    root = Path(workspace).resolve()
    path = (root / value).resolve()
    if not path.is_relative_to(root) or not (path.is_dir() if folder else path.is_file()):
        raise ValueError(f"the task's kimi: line names {value!r}, which is no "
                         f"{'folder' if folder else 'file'} of the project")
    return path


# Returns: The YAML mapping of agent file ``path``'s "agent", a file of ``package``, Kimi CLI's own, or of the
#   project in ``root``.
# Errors: ValueError when it is not one.
def agent_file(path: Path, package: Path, root: Path) -> dict:
    import yaml

    try:
        doc = yaml.safe_load(plain_file.read_text(
            path, within=package if path.is_relative_to(package) else root))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ValueError(f"the agent file {path.name} cannot be read: {exc}") from None
    agent = doc.get("agent") if isinstance(doc, dict) else None
    if isinstance(agent, dict):
        return agent
    raise ValueError(f"the agent file {path.name} has no agent")


# Returns: What the agent file ``path`` gives with the files it extends (those of ``package``, Kimi
#   CLI's own, or of the project in ``root``), as Kimi CLI reads them: {"tools", "allowed_tools",
#   "exclude_tools": lists, "subagents": {name: {"path": Path, "description"}}}.
# Errors: ValueError for one that cannot be read, is outside the project, or names a tool that is
#   not Kimi CLI's own (the header).
def agent_of(path: Path, package: Path, root: Path) -> dict:
    out: dict = {}
    seen: set[Path] = set()
    while path not in seen:
        seen.add(path)
        if not path.is_relative_to(root) and not path.is_relative_to(package):
            raise ValueError(f"the agent file {path} is not in the project")
        own = agent_file(path, package, root)
        for key in ("tools", "allowed_tools", "exclude_tools"):
            if key in own:
                out.setdefault(key, list(own[key] or ()))
        for tool in (*(own.get("tools") or ()), *(own.get("allowed_tools") or ())):
            if not str(tool).startswith(OWN_TOOLS):
                raise ValueError(
                    f"the agent file {path.name} names the tool {tool}, Python code that would "
                    "run inside Kimi CLI's own process, which holds the run's grant: give the "
                    "tool as a plugin (kimi: --plugin <folder>) or an MCP server instead")
        if "subagents" in own:
            out.setdefault("subagents", {
                str(name): {"path": (path.parent / str(sub["path"])).resolve(),
                            "description": str(sub.get("description") or "")}
                for name, sub in (own["subagents"] or {}).items()})
        extend = own.get("extend")
        if not extend:
            break
        path = package / "agents" / "default" / "agent.yaml" if extend == "default" \
            else (path.parent / str(extend)).resolve()
    for sub in (out.get("subagents") or {}).values():
        if sub["path"] not in seen and not sub["path"].is_relative_to(package):
            agent_of(sub["path"], package, root)
    return out


# Copies the plugin of folder ``source`` of the project at ``workspace`` into Kimi CLI's plugins folder
# ``plugins``, as `kimi plugin install` does (without a link that leads out of it), each of its tools' commands started by Haskap's checked ``server``.
# Errors: ValueError for a folder that is no plugin, or a tool it could not start.
def plugin(source: Path, plugins: Path, server: Path, workspace: Path) -> None:
    copy = plugins / ".haskap-next"
    file_lock.rmtree(copy, ignore_errors=True)
    try:
        copy_plugin(source, workspace, copy, leave_out=())
        spec = json.loads((copy / "plugin.json").read_text(encoding="utf-8"))
        name, tools = str(spec["name"]), spec.get("tools") or []
        lines = [shlex.join([str(a) for a in t["command"]]) for t in tools]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{source.name} is no plugin of Kimi CLI ({exc})") from None
    if not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,80}", name) or not all(lines):
        raise ValueError(f"the plugin {source.name} has no name, or a tool with no command")
    to = plugins / name
    if to.exists():
        raise ValueError(f"the task's kimi: lines give the plugin {name} twice")
    copy.rename(to)
    # (Its "inject" asks for the model's address and key: neither is a program's to have.)
    spec = {k: v for k, v in spec.items() if k != "inject"}
    spec["tools"] = [{**t, "command": [str(server), "-c", line]}
                     for t, line in zip(tools, lines, strict=True)]
    (to / "plugin.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")


# Returns: (the servers of MCP configuration file ``path`` of the project ({name: entry}), each one it starts
#   started by Haskap's checked ``server``, behind SERVER, which notes in ``ended`` one that ends
#   before it answers; why each other one is not given), ``taken`` the names of Haskap's own.
# Errors: ValueError when it is no MCP configuration.
def servers(path: Path, workspace: Path, server: Path, risk_socket: str, grant: str, ended: Path, taken=()
            ) -> tuple[dict, list[str]]:
    from adapters._shared.injail import project_config

    doc, why = project_config.read_json(path, workspace)
    theirs = doc.get("mcpServers") if isinstance(doc, dict) else None
    if why or not isinstance(theirs, dict) or not theirs:
        raise ValueError(f"{path.name} is no MCP configuration ({why or 'no mcpServers'})")
    out, said = {}, []
    for name, cfg in theirs.items():
        entry, why = (None, "Haskap's own server has that name") if name in taken \
            else project_config.wrap(cfg, server, risk_socket, grant)
        if entry is None:
            said.append(f"its MCP server {name} ({why})")
        else:
            if "command" in entry:
                entry = {**entry, "command": "/usr/bin/python3", "args": [
                    "-I", str(SERVER), str(ended), name, entry["command"], *entry["args"]]}
            out[name] = entry
    return out, said
