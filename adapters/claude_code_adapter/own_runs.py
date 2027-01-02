# adapters/claude_code_adapter/own_runs.py
# Purpose: What Claude Code's own runs in Haskap have beyond one headless turn (its ``change`` and
#   ``terminal`` entry points on Linux; ``applies``):
#   * the task's "claude:" lines, its own options (OPTIONS; each it is not given says why:
#     REFUSED), read by adapters/_shared/own_sessions.py;
#   * its configuration folder kept between runs (Haskap's home for the entry, cleaned to KEPT; on a
#     Claude plan its sign-in is in a folder apart: harness.subscription.signin_home): its sessions
#     and its memory of each project, one folder for every working copy of a project
#     (CLAUDE_CODE_PROJECT_DIR_NAME: own_sessions.Place), so `claude: --continue` and
#     `claude: --resume <id>` go on with an earlier run's session;
#   * its own terminal on the run's page (adapters/_shared/terminal.py): what its settings do not
#     allow is asked of the person there;
#   * the shell prefix that checks each line no hook of Haskap's sees (shim/claude_shell.py), so
#     a skill's and a command's own "!" lines, and a person's in the terminal, work;
#   * its plugins: a folder of the project named by `claude: --plugin-dir`, and those the
#     project's settings turn on (enabledPlugins, from the marketplaces they name, each pinned on
#     first use: adapters/copilot_cli_adapter/plugins.py), each a sealed copy whose hooks, servers and
#     watchers start through Haskap's checks (plugin).
#   A saved agent's turn, a run an orchestrator hosts, and Windows and Mac runs are as
#   runner.py's header says.
# Used by: adapters/claude_code_adapter/runner.py; tests/entries/test_claude_own_runs.py.

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

from adapters._shared import own_sessions, passed_on
from adapters._shared.injail import (
    claude_settings,
    helper_bin,
    plain_file,
    program_yaml,
)
from adapters._shared.project_copy import copy_plugin
from harness.runtime import anchored, file_lock

HERE = Path(__file__).resolve().parent
SHELL = HERE / "shim" / "claude_shell.py"
# The name of the entry's terminal entry point.
TERMINAL = "terminal"
# In its scratch: the shell prefix, what it lets by unchecked, the editor its terminal opens; and
# the plugins it is given.
SHELL_DIR = "claude-shell"
PLUGINS = "claude-plugins"
# The start of a run, to tell its session from earlier ones (session_said).
STARTED = "claude-started"

# Its options a task may give (claude --help, the pinned 2.1.332): with a value, with none, with
# or without.
VALUED = ("--add-dir", "--agent", "--allowedTools", "--append-system-prompt", "--autocompact",
          "--disallowedTools", "--effort", "--fallback-model", "--json-schema", "--max-budget-usd", "--max-turns",
          "--name", "--permission-mode", "--plugin-dir", "--settings", "--system-prompt",
          "--system-prompt-snapshot", "--tools")
ALONE = ("--ax-screen-reader", "--brief", "--continue", "--disable-slash-commands",
         "--exclude-dynamic-system-prompt-sections", "--fork-session")
EITHER = ("--resume", "--worktree")
ALIASES = {"-c": "--continue", "-r": "--resume", "-n": "--name", "-w": "--worktree",
           "--allowed-tools": "--allowedTools", "--disallowed-tools": "--disallowedTools"}
_MODEL = "the run's model is chosen in Haskap (--fallback-model names others of its connection)"
_CHECKS = "it would turn off Haskap's check"
_ACCOUNT = ("it works on Anthropic's own computers with your account's sign-in, which a run in "
            "Haskap's sandbox does not reach")
_SCREEN = "it opens a program of your own computer, which the sandbox does not reach"
_OUTPUT = "Haskap reads its output"
REFUSED = {
    "--model": _MODEL,
    "--dangerously-skip-permissions": _CHECKS, "--allow-dangerously-skip-permissions": _CHECKS,
    "--bare": _CHECKS, "--safe-mode": _CHECKS, "--restricted": _CHECKS,
    "--setting-sources": "the project's settings are given through Haskap's checks already",
    "--strict-mcp-config": "it always runs with it",
    "--mcp-config": "name the servers in the project's .mcp.json, which is given",
    "--agents": "write the agents in the project's .claude/agents, which are given",
    "--betas": "the pinned version sends the ones its features need",
    **dict.fromkeys(("--cloud", "--environment", "--teleport", "--remote-control",
                     "--remote-control-session-name-prefix", "--file", "--from-pr"), _ACCOUNT),
    **dict.fromkeys(("--chrome", "--no-chrome", "--desktop", "--ide"), _SCREEN),
    "--plugin-url": "put the plugin in the project and name its folder with --plugin-dir",
    "--bg": "a run's Claude Code ends with the run", "--background": "a run's Claude Code ends "
    "with the run", "--tmux": "the run's page shows one terminal",
    "--session-id": "each run's session has a name of its own already",
    "--no-session-persistence": "remove its session with /purge in its terminal instead",
    **dict.fromkeys(("--print", "-p", "--output-format", "--input-format", "--verbose",
                     "--include-hook-events", "--include-partial-messages",
                     "--forward-subagent-text", "--replay-user-messages", "--debug", "-d",
                     "--debug-file", "--permission-prompts", "--prompt-suggestions"), _OUTPUT),
}
# Its own switches for what is still being made upstream.
VARIABLES = ("CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS",)
# Those only a run without its terminal takes, and those only its terminal does.
HEADLESS_ONLY = ("--json-schema", "--max-budget-usd", "--max-turns")
TERMINAL_ONLY = ("--ax-screen-reader",)
MODES = ("acceptEdits", "auto", "manual", "dontAsk", "plan")

# What of its configuration folder is kept between runs: its sessions, the
# memory in them, its plans, tasks and to-do lists, what it changed (for its rewind) and its
# prompt history. Anything else (settings, plugins, skills, agents, commands, a sign-in) goes, so
# nothing a command wrote there is read as its own configuration by the next run.
KEPT = re.compile(r"projects|sessions|todos|tasks|teams|plans|file-history"
                  r"|agent-memory|history\.jsonl|paste-cache|image-cache|stats-cache\.json")
# What its shell runs before each command (what the session's hooks set, how the shell was at its start):
# each run has these empty and to itself (``each_own``), and Claude Code makes them anew at each start. The
# two in the folder itself stay, empty: a run at work has its own over them.
# Each is bound (broker._own_folders) from the run's own scratch over the one in the kept config, so what a
# run writes there is never read by a later run or by a run of another project. A command cannot rename or
# unmount the bind away to reach the shared folder under it: the jail holds no capability and bubblewrap
# locks its binds (proved against the real jail in tests/entries/test_private_shell_folders.py, which also checks this
# run is the only kind given the kept config).
EACH_OWN = ("session-env", "shell-snapshots")
# A session's name (its transcript's file).
_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


# Returns: Whether this run is one of Claude Code's own (the header).
def applies(ctx) -> bool:
    return (sys.platform.startswith("linux") and ctx.entry.id == "claude-code"
            and ctx.entry_point.id in ("change", TERMINAL) and not ctx.inputs.get("hosted")
            and ctx.capabilities is None)


# Returns: (what the "claude:" lines of task ``text`` give, the text without them).
# Errors: ValueError for an option that is not given, or not in this kind of run.
def read(text: str, terminal: bool) -> tuple[own_sessions.Given, str]:
    given, rest = own_sessions.read(text, "claude", VALUED, ALONE, EITHER, ALIASES, REFUSED,
                                    VARIABLES)
    for flag, value in given.options:
        if flag in (HEADLESS_ONLY if terminal else TERMINAL_ONLY):
            raise ValueError(f"the task's claude: line gives {flag}, which works only "
                             + ("without its terminal" if terminal else "in its terminal"))
        if flag == "--permission-mode" and value not in MODES:
            raise ValueError(f"the task's claude: line gives --permission-mode {value}, not one of "
                             f"{', '.join(MODES)}")
    if given.value("--continue") is not None and given.value("--resume") is not None:
        raise ValueError("a session is continued or resumed by name, not both")
    return given, rest


# ---- Its kept configuration folder

# Of those, the one that is the person's in every project (what its agents with a memory of the user's
# learn): each project's folder has a copy, given what changed in the others' before a run and
# giving what changed in it after.
PERSONS = "agent-memory"


# Returns: Its configuration folder of the project, kept between runs, with the answers to its
#   first-start questions (its theme, that this folder is trusted) already in it.
def kept_config(ctx) -> Path:
    at = own_sessions.place(ctx)
    config = own_sessions.kept(own_sessions.own(at, _bring), "config",
                               re.compile("|".join((KEPT.pattern, *EACH_OWN))))
    shared = own_sessions.kept(at.home, "config", KEPT)
    _from_plan(shared)
    own_sessions.newer(shared, config, PERSONS)
    first_start(config)
    return config


# Returns: The folders the run has to itself in ``config`` (LaunchPlan.own_folders), made. On a machine, whose
#   copy of ``config`` is the run's alone, none: the two are emptied before they are sent there.
def each_own(ctx, config: Path) -> tuple[tuple[Path, Path], ...]:
    out = []
    for name in EACH_OWN:
        mine, there = ctx.scratch / "claude-own" / name, config / name
        mine.mkdir(parents=True, exist_ok=True)
        if there.is_symlink() or not there.is_dir():
            own_sessions.remove(there)
            there.mkdir(mode=0o700, exist_ok=True)
        if getattr(ctx, "compute", "local") == "machine":
            # (By what is held open: a run at work could put a link in its place, and what that leads to be deleted.)
            with anchored.parent_of(config, f"{name}/any") as (held, _):
                for left in anchored.names_at(held):
                    anchored.remove_at(held, left)
        else:
            out.append((mine, there))
    return tuple(out)


# Copies to ``shared``, once, what its agents learned of the person on the plan, which was kept in the folder
#   of the plan's sign-in: each file that is newer there. What is of another kind here (a folder where a file
#   belongs) stays.
# Errors: OSError when the disk is full: the next run's start goes on with it.
def _from_plan(shared: Path) -> None:
    old, note = _of_plan(), shared.parent / "plan-sessions-brought"
    if note.exists() or old is None:
        return
    # (No run is given the folder it is in: nothing there is a run's.)
    held = os.open(shared.parent / "plan-sessions.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        file_lock.flock(held, file_lock.LOCK_EX)
        if note.exists():
            return
        for p in (f for top in _in(old, PERSONS) for f in (top, *top.rglob("*"))):
            to = shared / p.relative_to(old)
            if not p.is_symlink() and p.is_file() \
                    and not (to.is_file() and to.stat().st_mtime_ns >= p.stat().st_mtime_ns):
                own_sessions.brought(old, p.relative_to(old).as_posix(), shared)
        note.touch(mode=0o600)
    finally:
        os.close(held)


# Copies to ``folder`` what was the project's when every project's was together, in the folder of its
# runs on a key and in that of the plan's: its sessions and memory, with what is kept by their ids (what
# each changed, its tasks), their plans and what was typed in it.
def _bring(at: own_sessions.Place, folder: Path) -> None:
    here = f"projects/{at.name}"
    for old in (_of_plan(), at.home / "config"):
        if old is None or old.is_symlink():
            continue
        config = folder / "config"
        for name in (*at.before, at.name):
            own_sessions.brought(old, f"projects/{name}", config, here)
        files = [p for p in (config / here).glob("*.jsonl") if _ID.fullmatch(p.stem)]
        mine = {p.stem for p in files}
        for part in ("sessions", "todos", "tasks", "file-history"):
            for p in _in(old, part):
                if p.name[:36] in mine:
                    own_sessions.brought(old, f"{part}/{p.name}", config)
        plans = {m for f in files for m in re.findall(r'"slug":"([A-Za-z0-9_-]+)"',
                                                      own_sessions.text(f.parent, f.name))}
        for name in plans:
            own_sessions.brought(old, f"plans/{name}.md", config)
        if config.is_dir():
            own_sessions.lines_of(old, "history.jsonl", config, lambda d, mine=mine: d.get("sessionId") in mine
                                  or own_sessions.worked_in(at, str(d.get("project") or "")))


# Returns: What is in the folder ``part`` of ``old``, no link: one a run left there could lead to the person's whole
#   disk, which would then be walked.
def _in(old: Path, part: str) -> list[Path]:
    return [] if (old / part).is_symlink() else [p for p in (old / part).glob("*") if not p.is_symlink()]


# Returns: The folder Claude Code kept every project's sessions of the plan in, in an earlier Haskap; None where that is
#   the person's own (their Mac's sign-in, with their own sessions).
def _of_plan() -> Path | None:
    from harness.subscription import claude_code

    old = Path(claude_code.config_dir())
    return None if claude_code.signin_dir() == old else old


# Writes ``config``'s .claude.json so its terminal opens without its first-start questions; ``plan``:
#   with whose the plan's sign-in is, which Claude Code keeps there, apart from the sign-in.
def first_start(config: Path, plan: bool = False) -> None:
    from harness.subscription import claude_code, signin_home

    whose = signin_home.account(claude_code.home()) if plan else {}
    own_sessions.put(config, ".claude.json", json.dumps(
        {"hasCompletedOnboarding": True, "theme": "dark", **({"oauthAccount": whose} if whose else {})}))


# Returns: The folder of ``config`` that holds the sessions and memory of the project, made.
def project_folder(config: Path, at: own_sessions.Place) -> Path:
    return own_sessions.project_folder(at, anchored.folder(config, "projects"))


# Returns: The files session ``sid`` has with other projects: in their own folders, and where every
#   project's were together.
def _others(at: own_sessions.Place, sid: str) -> list[Path]:
    folders = [p / "config" for p in own_sessions.elsewhere(at, own_sessions.own_folder(at))]
    return [p for f in (*folders, *filter(None, [_of_plan()])) for p in (f / "projects").glob(f"*/{sid}.jsonl")]


# Returns: The arguments that go on with an earlier session (none for a run that starts one):
#   --continue the project's last one; --resume the one
#   named, by its id or in the terminal by a part of its name (or its list, for no value). A
#   session of another project is copied to this one's, where Claude Code looks for it.
# Errors: ValueError when there is none.
def resumed(given: own_sessions.Given, config: Path, at: own_sessions.Place, terminal: bool) -> list[str]:
    here = project_folder(config, at)
    fork = ["--fork-session"] if given.pop("--fork-session") is not None else []
    last, named = given.pop("--continue") is not None, given.pop("--resume")
    if not last and named is None:
        if fork:
            raise ValueError("a claude: --fork-session line goes with --continue or --resume")
        return []
    if named is not None and named.lower() == "last":
        last = True
    if last:
        found = own_sessions.newest(here.glob("*.jsonl"))
        if found is None:
            raise own_sessions.NoSession("there is no earlier session of Claude Code to go on with")
    elif not _ID.fullmatch(named.lower()):
        if not terminal:
            raise ValueError(f"{named!r} is no session's id (its terminal, with a "
                             "`claude: --resume` line, lists them)")
        return ["--resume", *([named] if named else []), *fork]
    else:
        # (Of several other projects' the one that went on last: the earlier folder keeps what it had.)
        found = own_sessions.newest([here / f"{named.lower()}.jsonl"]) \
            or own_sessions.newest(_others(at, named.lower()))
        if found is None:
            raise ValueError(f"Claude Code has no session {named} in Haskap")
    if found.parent != here:
        # (A run could write there: a session or a folder of one that is a link out is none.)
        to, theirs = here.relative_to(config).as_posix(), found.parent / found.stem
        try:
            own_sessions.copied(found, found.parents[2], config, f"{to}/{found.name}")
        except OSError:
            raise ValueError(f"Claude Code has no session {found.stem} in Haskap") from None
        own_sessions.brought(found.parents[2], theirs.relative_to(found.parents[2]).as_posix(), config,
                             f"{to}/{found.stem}")
    return ["--resume", found.stem, *fork]


# Gives the person's other projects what this run's agents changed in their memory of the user (PERSONS).
def ended(ctx, config: Path) -> None:
    at = own_sessions.place(ctx)
    if (ctx.scratch / STARTED).exists():
        shared = own_sessions.kept(at.home, "config", KEPT)
        with passed_on.around(at, passed_on.Files("What Claude Code's agents remember of you", shared, PERSONS)):
            own_sessions.shared_again(config, shared, PERSONS)


# Returns: What the outcome says of the run's session: its line for a next run; "" when it kept
#   none. ``sid``: the id its output named ("" in its terminal: the project's one changed since
#   the run started).
def session_said(ctx, config: Path, sid: str = "") -> str:
    try:
        since = (ctx.scratch / STARTED).stat().st_mtime
    except OSError:
        return ""
    here = project_folder(config, own_sessions.place(ctx))
    if not sid:
        found = own_sessions.newest(here.glob("*.jsonl"))
        sid = found.stem if found is not None and found.stat().st_mtime >= since else ""
    if not _ID.fullmatch(sid) or not (here / f"{sid}.jsonl").is_file():
        return ""
    own_sessions.unbroken(own_sessions.place(ctx), here, f"{sid}.jsonl")
    return own_sessions.goes_on(sid, "claude: --resume")


# ---- Its options

# Returns: The models ``given`` names to go on with while the run's is overloaded, as
#   LaunchPlan.role_models takes them.
def fallbacks(model: str, given: own_sessions.Given | None) -> dict[str, str]:
    return own_sessions.other_models(model, (given.value("--fallback-model") or "").split(",")) \
        if given is not None else {}


# Returns: ``inner`` (its command: runner.prepare) with what the task's lines gave, ``given``:
#   its tool rules and settings under Haskap's (injail/claude_settings.py: a rule that allows
#   what Haskap's controls do not is not given), a schema or folder of the working copy by its
#   path, the others as they are; what is not given is added to ``said``. ``shell``: a function
#   that writes Haskap's checked shell.
# Errors: ValueError for a file or folder that is not in the working copy.
def options(ctx, inner: list[str], given: own_sessions.Given, env: dict, shell, said: list[str]
            ) -> list[str]:
    at = {k: inner.index(k) + 1 for k in ("--settings", "--allowedTools", "--disallowedTools")}
    allow = _listed(given.values("--allowedTools"))
    deny = _listed(given.values("--disallowedTools"))
    settings: dict = {}
    for name in given.values("--settings"):
        try:
            doc = json.loads(name) if name.lstrip().startswith("{") \
                else json.loads(plain_file.read_text(in_workspace(ctx, name), within=ctx.workspace))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"the settings {name[:80]!r} cannot be read: {exc}") from None
        if not isinstance(doc, dict):
            raise ValueError(f"the settings {name[:80]!r} are not a JSON object")  # noqa: TRY004
        settings = claude_settings.merge(settings, doc)
    if allow or deny:
        settings = claude_settings.merge(settings, {"permissions": {
            **({"allow": allow} if allow else {}), **({"deny": deny} if deny else {})}})
    if settings:
        flags = tuple(x for k, i in at.items() for x in (k, inner[i]))
        flags, _approvals, left = claude_settings.with_project_settings(flags, env, settings,
                                                                        shell())
        said += [f"of the task's claude: line {s}" for s in left]
        for k, v in zip(flags[::2], flags[1::2], strict=True):
            inner[at[k]] = v
    for flag, value in given.options:
        if flag in ("--allowedTools", "--disallowedTools", "--settings", "--plugin-dir",
                    "--permission-mode", "--max-turns"):
            continue
        if flag == "--add-dir":
            value = str(in_workspace(ctx, value))
        elif flag == "--fallback-model":
            value = ",".join(fallbacks(ctx.model, given)) or ctx.model.split("/", 1)[-1]
        elif flag == "--json-schema" and not value.lstrip().startswith("{"):
            value = plain_file.read_text(in_workspace(ctx, value), within=ctx.workspace)
        inner = [*inner, flag if value is None else f"{flag}={value}"]
    if given.value("--permission-mode"):
        inner[inner.index("--permission-mode") + 1] = given.value("--permission-mode")
    turns = given.value("--max-turns")
    if turns is not None:
        if not turns.isdigit() or not int(turns):
            raise ValueError(f"--max-turns takes a number, not {turns!r}")
        if "--max-turns" in inner:
            i = inner.index("--max-turns") + 1
            inner[i] = str(min(int(inner[i]), int(turns)))
        else:
            inner += ["--max-turns", turns]
    return inner


# Returns: The tool rules of ``values`` (each "Bash(git *) Edit" or comma separated), one each.
def _listed(values: list[str]) -> list[str]:
    return [r for v in values for r in re.findall(r"[^\s,(]+(?:\([^)]*\))?", v)]


# Returns: The file or folder ``name`` of the working copy.
# Errors: ValueError for one outside it or missing.
def in_workspace(ctx, name: str) -> Path:
    root = Path(ctx.workspace).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.exists():
        raise ValueError(f"the task's claude: line names {name!r}, which is not in the project")
    return path


# ---- What its shell prefix lets by

# Writes Haskap's shell prefix (SHELL) in ``ctx``'s scratch, to be sealed.
# Returns: (its program, for CLAUDE_CODE_SHELL_PREFIX; the editor its terminal opens, a program
#   that starts it without the run's grant).
def write_shell(ctx, shared: Path) -> tuple[Path, Path]:
    folder = ctx.scratch / SHELL_DIR
    folder.mkdir(parents=True, exist_ok=True)
    trusted = folder / "trusted.json"
    if not trusted.is_file():
        trusted.write_text(json.dumps({"lines": [], "programs": []}), encoding="utf-8")

    def program(name: str, *line) -> Path:
        path = folder / name
        path.write_text("#!/bin/sh\n# Written by Haskap (claude_code_adapter/own_runs.py).\n"
                        f'exec {shlex.join(map(str, line))} "$@"\n', encoding="utf-8")
        path.chmod(0o755)
        return path

    editor = next((p for p in ("/usr/bin/nano", "/usr/bin/vim", "/usr/bin/vi")
                   if os.path.exists(p)), "/usr/bin/vi")
    return (program("shell", *helper_bin.argv(SHELL, shared, trusted)),
            program("editor", *helper_bin.argv(shared / "tool_shell.py"), editor))


# Says what of the final command ``inner`` the shell prefix lets by: Haskap's own hooks and tool
# servers, each as its line's words, and ``programs``, Haskap's own that check what they are given.
def trust(ctx, inner: list[str], programs) -> None:
    lines = []
    for doc in [json.loads(inner[inner.index("--settings") + 1]),
                *(_json(p) for p in (ctx.scratch / PLUGINS).glob("*/hooks/hooks.json"))]:
        for entries in (doc.get("hooks") or {}).values():
            for e in entries:
                for h in e.get("hooks") or []:
                    if isinstance(h.get("command"), str):
                        lines.append(shlex.split(h["command"]))
    if "--mcp-config" in inner:
        for s in (_json(Path(inner[inner.index("--mcp-config") + 1])).get("mcpServers")
                  or {}).values():
            if "command" in s:
                lines.append([s["command"], *s.get("args", [])])
    (ctx.scratch / SHELL_DIR / "trusted.json").write_text(
        json.dumps({"lines": lines, "programs": sorted({str(p) for p in programs})}),
        encoding="utf-8")


# Returns: The JSON object in ``p``, {} when it is none (or not truly in the project ``within``, when given).
def _json(p: Path, within: Path | None = None) -> dict:
    try:
        got = json.loads(plain_file.read_text(p, within=within))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# ---- Its project's agents

# Gives ``project``'s agents (adapters/_shared/claude_project.py) what only these runs give: their
#   memory (a project's in its .claude, as upstream), a git worktree of their own (isolation),
#   an observer, and their own tool servers, each through Haskap's checked server (``server``
#   writes it).
# Returns: The names of their servers.
def agents(ctx, project, server) -> list[str]:
    from adapters._shared import claude_project
    from adapters._shared.injail import project_config

    found = []
    for name, more in project.agent_more.items():
        for k in ("memory", "isolation", "observer", "mcpServers"):
            if k not in more:
                continue
            value = more[k]
            if k == "mcpServers":
                value = []
                for item in more[k] if isinstance(more[k], list) else [more[k]]:
                    if not isinstance(item, dict):
                        value.append(item)      # (one the run has already, by its name)
                        continue
                    for n, cfg in item.items():
                        wrapped, why = project_config.wrap(cfg, server(), ctx.risk_socket or "",
                                                           "ANTHROPIC_AUTH_TOKEN")
                        if wrapped is None:
                            project.withheld.append(f"its agent {name}'s MCP server {n} ({why})")
                            continue
                        value.append({n: wrapped})
                        found.append(n)
            project.agents[name][k] = value
            if k in claude_project.AGENT_NOT_GIVEN:
                said = claude_project._agent_said(name, k)
                project.withheld = [w for w in project.withheld if w != said]
    return found


# ---- Its plugins

# Anthropic's own marketplace, which Claude Code knows without being told.
MARKETS = {"claude-plugins-official": {"source": "github",
                                       "repo": "anthropics/claude-plugins-official"}}
# What of a plugin starts nothing, given as it is; hooks, servers, watchers and settings are given
# by plugin().
MANIFEST_KEYS = ("name", "version", "description", "author", "homepage", "repository", "license",
                 "keywords", "commands", "agents", "skills", "outputStyles", "themes",
                 "workflows", "userConfig")
# A hook kind that is code in Claude Code's own process, and why it is not given.
_MODULE = "a hooks module runs inside Claude Code itself, which holds the run's grant"


# Returns: The plugins the settings of the project in ``workspace`` turn on, each (its name, its
#   folder in the marketplace, its marketplace's entry), pinned on first use as
#   adapters/copilot_cli_adapter/plugins.py says; what is not given is added to ``said``.
def from_marketplaces(workspace: Path, said: list[str]) -> list[tuple[str, Path, dict]]:
    from adapters._shared.injail import copilot_plugins
    from adapters.copilot_cli_adapter import plugins as market_mod
    from harness import paths

    enabled: dict = {}
    markets: dict = dict(MARKETS)
    for rel in (Path(".claude") / "settings.json", Path(".claude") / "settings.local.json"):
        doc = _json(Path(workspace) / rel, workspace) if not (Path(workspace) / rel).is_symlink() else {}
        if isinstance(doc.get("enabledPlugins"), dict):
            enabled.update(doc["enabledPlugins"])
        for m, v in (doc.get("extraKnownMarketplaces") or {}).items() \
                if isinstance(doc.get("extraKnownMarketplaces"), dict) else ():
            markets[m] = v.get("source") if isinstance(v, dict) else None
    pins = paths.data_dir() / "claude-plugins" / market_mod.PINS
    trees = paths.cache_dir() / "claude-plugins" / "trees"
    out = []
    for spec, on in enabled.items():
        if on is False:
            continue
        name, _, market = str(spec).partition("@")
        try:
            if not (copilot_plugins.NAME.fullmatch(name) and copilot_plugins.NAME.fullmatch(market)):
                raise copilot_plugins.Withheld("not name@marketplace")
            root = market_mod.market_root(workspace, market, markets,
                                          lambda s: market_mod.pinned(s, pins, trees)[0])
            out.append((name, *market_mod.locate(root, name, pins, trees)))
        except copilot_plugins.Withheld as exc:
            said.append(f"its plugin {spec} ({exc})")
    return out


# What a run is given of its plugins: their folders (each a --plugin-dir), their tool servers for
# --mcp-config, the folders they keep things in between runs, whether one has language servers or Workflow scripts.
class Plugins:

    def __init__(self) -> None:
        self.folders: list[Path] = []
        self.data: list[Path] = []
        self.servers: dict[str, dict] = {}
        self.languages = self.workflows = self.names_model = False


# The folder of a project's plugins' data, by their names (${CLAUDE_PLUGIN_DATA}), which they choose
# themselves: in the home while every project's was together, now in the project's own folder.
PLUGIN_DATA = "plugin-data"


# Returns: The folder plugin ``name`` keeps things in between the project's runs, made. The first time,
#   what a plugin of that name kept while every project's was together is moved there when the versions of
#   Haskap that kept it so had run on no other project; else nobody can say whose it is: it stays where it
#   is, given to no run, and ``said`` gets where.
def plugin_data(at: own_sessions.Place, name: str, said: list[str]) -> Path:
    top = own_sessions.own(at, _bring) / PLUGIN_DATA
    folder, old = top / name, at.home / PLUGIN_DATA / name
    if folder.is_dir():
        return folder
    top.mkdir(mode=0o700, exist_ok=True)
    with own_sessions.alone(at):
        if not folder.is_dir():
            if old.is_dir() and any(old.iterdir()):
                if _only(at):
                    os.replace(old, folder)
                    return folder
                said.append(f"what a plugin named {name} kept while every project's was together (it is in {old})")
            folder.mkdir(mode=0o700)
    return folder


# Returns: Whether this project is the only one whose plugins could keep something there: by Haskap's own
#   record of its runs, which no run writes. (Folders of sessions, which a run or Claude Code itself may
#   have taken away or renamed, can only say no.)
def _only(at: own_sessions.Place) -> bool:
    from harness.entries import project_names
    from harness.subscription import claude_code

    names: set[str] = set()
    for config in (at.home / "config", Path(claude_code.config_dir())):
        if (config / "projects").is_dir():
            # (Claude Code's own name of a folder starts with a dash: Haskap's own sessions.)
            names |= {p.name for p in (config / "projects").iterdir()
                      if not p.name.startswith("-")}
    return project_names.alone(at.name, names)


# Adds to ``out`` the plugin in folder ``source`` (``entry``: its marketplace's entry, its manifest
#   where it has none), as a copy in ``ctx``'s scratch: each command of its hooks (its files', its
#   commands', skills' and agents' own) and watchers run by Haskap's checked ``shell``, a deciding hook's
#   answer filtered (``allowed``: the tools the run may use), each of its tool and language
#   servers started by Haskap's checked ``server``. What is not given is added to ``said``.
# Errors: ValueError when it is no plugin, or holds a link that leaves it.
def plugin(ctx, source: Path, entry: dict, shell: Path, server: Path, allowed, out: Plugins,
           said: list[str]) -> None:
    from adapters._shared import claude_project
    from adapters._shared.injail import project_config

    source, copy = Path(source), ctx.scratch / PLUGINS / ".next"
    file_lock.rmtree(copy, ignore_errors=True)
    if left := copy_plugin(source, ctx.workspace, copy, follow=True):
        raise ValueError(f"the plugin {source.name} links to {left[0]}, outside its folder")
    at = Path(".claude-plugin") / "plugin.json"
    doc = _json(copy / at) or {k: v for k, v in entry.items() if k != "source"}
    if not doc and not any((copy / d).is_dir() for d in ("skills", "commands", "agents",
                                                           "hooks")):
        raise ValueError(f"{source.name!r} is not a Claude Code plugin (it has no {at})")
    name = re.sub(r"[^A-Za-z0-9_-]", "-", str(doc.get("name") or source.name))
    root = ctx.scratch / PLUGINS / name
    if root in out.folders:
        file_lock.rmtree(copy)
        said.append(f"a second plugin named {name}")
        return
    file_lock.rmtree(root, ignore_errors=True)
    copy.rename(root)
    data = plugin_data(own_sessions.place(ctx), name, said)

    # Returns: ``v`` with the plugin's own folders filled in wherever it names them.
    def filled(v):
        if isinstance(v, str):
            return v.replace("${CLAUDE_PLUGIN_ROOT}", str(root)).replace("${CLAUDE_PLUGIN_DATA}",
                                                                        str(data))
        if isinstance(v, list):
            return [filled(x) for x in v]
        return {k: filled(x) for k, x in v.items()} if isinstance(v, dict) else v

    # Returns: The objects manifest key ``key`` gives (inline, or files it names) and the file
    #   ``default``, each file taken out of the copy.
    def parts(key: str, default: str) -> list[dict]:
        v = doc.get(key)
        named = v if isinstance(v, list) else [v] if v is not None else []
        docs, places = [], [root / default]
        for x in named:
            if isinstance(x, dict):
                docs.append(x)
            elif isinstance(x, str):
                places.append((root / x).resolve())
        for p in dict.fromkeys(places):
            if p.is_relative_to(root) and p.is_file():
                text = p.read_text(encoding="utf-8", errors="replace")
                p.unlink()
                try:
                    docs.append(json.loads(text))
                except ValueError:
                    said.append(f"its plugin {name}'s {p.name} (not JSON)")
        return docs

    hooks: dict = {}
    for part in parts("hooks", "hooks/hooks.json"):
        if not isinstance(part, dict):
            continue
        if part.get("module") or part.get("modules"):
            said.append(f"its plugin {name}'s hooks module ({_MODULE})")
        given = filled(part.get("hooks") if isinstance(part.get("hooks"), dict) else
                       {k: v for k, v in part.items() if isinstance(v, list)})
        for groups in given.values():
            for h in (h for g in groups if isinstance(g, dict) for h in g.get("hooks") or []
                      if isinstance(h, dict) and isinstance(h.get("command"), str)):
                if isinstance(h.get("args"), list):
                    h["command"] = shlex.join([h["command"], *map(str, h.pop("args"))])
        checked, left = claude_settings.checked_hooks(given, shell, allowed)
        said += [f"its plugin {name}'s {s.removeprefix('its ')}" for s in left]
        for event, groups in checked.items():
            hooks.setdefault(event, []).extend(groups)
    for p in root.glob("hooks/register.*"):
        p.unlink()
        said.append(f"its plugin {name}'s hooks module ({_MODULE})")
    if hooks:
        (root / "hooks").mkdir(exist_ok=True)
        (root / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    env = {"CLAUDE_PLUGIN_ROOT": str(root), "CLAUDE_PLUGIN_DATA": str(data)}

    # Returns: The servers of ``docs`` ({name: configuration}), each through the checked server.
    def servers(docs: list[dict], inner: str) -> dict:
        got = {}
        for d in docs:
            d = filled(d.get(inner) if isinstance(d.get(inner), dict) else d)
            for n, cfg in d.items():
                if isinstance(cfg, dict) and "command" in cfg:
                    cfg = {**cfg, "env": {**(cfg.get("env") or {}), **env}}
                wrapped, why = project_config.wrap(cfg, server, ctx.risk_socket or "",
                                                   "ANTHROPIC_AUTH_TOKEN")
                if wrapped is None:
                    said.append(f"its plugin {name}'s server {n} ({why})")
                else:
                    got[n] = wrapped
        return got

    for n, cfg in servers(parts("mcpServers", ".mcp.json"), "mcpServers").items():
        out.servers[f"plugin_{name}_{re.sub(r'[^A-Za-z0-9_-]', '_', n)}"] = cfg
    languages = servers(parts("lspServers", ".lsp.json"), "lspServers")
    if languages:
        (root / ".lsp.json").write_text(json.dumps(languages), encoding="utf-8")
        out.languages = True
    # (A watcher's line runs in Claude Code's shell, so its shell prefix checks it.)
    watchers = [filled(m)
                for part in parts("monitors", "monitors/monitors.json")
                for m in (part if isinstance(part, list) else part.get("monitors") or [part])
                if isinstance(m, dict) and isinstance(m.get("command"), str)]
    if watchers:
        (root / "monitors").mkdir(exist_ok=True)
        (root / "monitors" / "monitors.json").write_text(json.dumps(watchers), encoding="utf-8")
    keep = _json(root / "settings.json")
    if (root / "settings.json").exists():
        (root / "settings.json").unlink()
        if isinstance(keep.get("agent"), str):
            (root / "settings.json").write_text(json.dumps({"agent": keep["agent"]}),
                                                encoding="utf-8")
        said += [f"its plugin {name}'s setting {k}" for k in keep if k != "agent"]
    (root / at.parent).mkdir(exist_ok=True)
    (root / at).write_text(json.dumps(
        {**{k: v for k, v in doc.items() if k in MANIFEST_KEYS}, "name": name}), encoding="utf-8")
    for f in sorted(root.rglob("*.md")):
        if f.name != "SKILL.md" and f.relative_to(root).parts[0] not in ("commands", "agents"):
            continue
        try:
            # (Bytes that are no UTF-8 are signs of their own to Claude Code, which reads on.)
            data_, body, _why = program_yaml.claude_head(plain_file.read_text(f, errors="replace", within=root))
        except OSError:
            continue
        except ValueError as exc:
            f.unlink()
            said.append(f"its plugin {name}'s {f.relative_to(root)} ({exc})")
            continue
        if ctx.entry_point.id == TERMINAL and f.relative_to(root).parts[0] == "agents" \
                and "model" in data_:
            # (In its terminal no list of models keeps an agent on the run's: runner.prepare.)
            data_ = {k: v for k, v in data_.items() if k != "model"}
            f.write_text(program_yaml.claude_text(data_, body), encoding="utf-8")
        out.names_model |= "model" in data_
        if data_.get("hooks"):
            text, left = claude_project._hooked_text(
                {**data_, "hooks": filled(data_["hooks"])}, body, shell, allowed,
                f"its plugin {name}'s {f.stem}")
            f.write_text(text, encoding="utf-8")
            said += left
    out.workflows |= (root / "workflows").is_dir() or bool(doc.get("workflows"))
    out.folders.append(root)
    out.data.append(data)


# Returns: Its folders in ``ctx``'s scratch that the run may only read.
def sealed(ctx) -> tuple[Path, ...]:
    from adapters.claude_code_adapter import runner

    return tuple(p for p in (ctx.scratch / d for d in dict.fromkeys(
        (SHELL_DIR, PLUGINS, *(d for d, _ in runner.OWN_PROGRAMS)))) if p.is_dir())
