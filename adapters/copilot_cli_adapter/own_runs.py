# adapters/copilot_cli_adapter/own_runs.py
# Purpose: What GitHub Copilot CLI's own runs in Haskap have beyond one headless task (its
#   ``change`` and ``terminal`` entry points on Linux; ``applies``):
#   * the task's "copilot:" lines, its own options (VALUED, ALONE, EITHER; each it is not given
#     says why: REFUSED), read by adapters/_shared/own_sessions.py;
#   * its sessions kept between runs in Haskap's home for the entry (SESSIONS: its session-state,
#     one folder a session, and its index of them), linked where it looks for them, so `copilot:
#     --continue` and `copilot: --resume <id or name>` go on with an earlier run's session, which
#     first names this run's folder as its own (moved);
#   * its own terminal on the run's page (adapters/_shared/terminal.py), which asks the person as
#     Copilot CLI itself does, the working copy trusted there with every file of the project that
#     would start a program covered (runner.covers), and every command line, a "!" one of the
#     person's too, through Haskap's checked shell (host_agents.copilot_own_shell);
#   * GitHub's own MCP server, where the person connected GitHub on its page (github): the server's
#     program in the jail only passes requests on (shim/haskap_github_mcp.py) to Haskap's sender
#     (sender.py), which holds their token and asks them before anything but reading;
#   * plugins of the project (`copilot: --plugin-dir <folder>`), as a copy whose hooks and servers
#     run through Haskap's checks (plugins.rewrite).
# Used by: adapters/copilot_cli_adapter/runner.py; tests/entries/test_copilot_own_runs.py.

from __future__ import annotations

import contextlib
import json
import re
import sys
import uuid
from pathlib import Path

from adapters._shared import own_sessions
from adapters._shared.project_copy import copy_folder
from harness.runtime import file_lock

# The name of the entry's terminal entry point.
TERMINAL = "terminal"
# In its scratch: which session a run is (started).
RECORD = "copilot-session.json"
PLUGINS = "copilot-own-plugins"
# Its GitHub server's program in the jail.
SHIM = Path(__file__).resolve().parent / "shim" / "haskap_github_mcp.py"

# Its options a task may give (copilot --help, the pinned 1.0.119): with a value, with none, with
# or without.
VALUED = ("--add-github-mcp-tool", "--add-github-mcp-toolset", "--agent", "--allow-tool",
          "--allow-url", "--attachment", "--available-tools", "--context",
          "--deny-tool", "--deny-url", "--disable-mcp-server", "--dynamic-retrieval",
          "--enable-mcp-server", "--excluded-tools", "--max-autopilot-continues", "--mode", "--name",
          "--plugin-dir", "--reasoning-effort", "--stream")
ALONE = ("--allow-all", "--allow-all-mcp-server-instructions", "--allow-all-paths",
         "--allow-all-tools", "--allow-all-urls", "--autopilot", "--banner", "--continue",
         "--disallow-temp-dir", "--enable-all-github-mcp-tools", "--experimental", "--fleet",
         "--no-custom-instructions", "--no-mouse", "--plan", "--screen-reader", "--share", "--trust-folder",
         "--usage-output-file")
EITHER = ("--bash-env", "--mouse", "--resume", "--worktree")
# Its worktrees' folder in the project.
WORKTREES = ".copilot-worktrees"
ALIASES = {"-r": "--resume", "-n": "--name", "--yolo": "--allow-all", "--effort":
           "--reasoning-effort"}
_MODEL = "the run's model and its connection are chosen in Haskap"
_OUTPUT = "Haskap reads its output"
_GITHUB = "it needs Copilot CLI signed in to GitHub, and its sign-in never enters the sandbox"
REFUSED = {
    **dict.fromkeys(("--model", "--auto-tier", "--max-ai-credits"), _MODEL),
    **dict.fromkeys(("--prompt", "-p", "--interactive", "-i", "--output-format", "--silent", "-s",
                     "--acp", "--log-dir", "--log-level", "--decision", "--choice", "--no-color",
                     "--no-ask-user"), _OUTPUT),
    **dict.fromkeys(("--mcp-github-auth", "--share-gist",
                     "--sync-session", "--connect", "--enable-memory", "--assisted-approval"),
                    _GITHUB),
    **dict.fromkeys(("--disable-builtin-mcps", "--disable-client-telemetry", "--no-auto-update",
                     "--no-experimental", "--no-bash-env", "--no-eager-powershell-resolution"),
                    "it is so already"),
    "--sandbox": "the run is in Haskap's sandbox already",
    "--add-dir": "the project and the files you gave are its folders already",
    "--secret-env-vars": "Haskap names those of the run",
    "--additional-mcp-config": "put the servers in the project's .mcp.json and give --trust-folder",
    "--extension-sdk-path": "its extensions join through Haskap's checked one",
    "--session-id": "give --resume <id>",
}
# Those only a run without its terminal takes, and those only its terminal does.
HEADLESS_ONLY = ("--attachment", "--share")
TERMINAL_ONLY = ("--banner", "--mouse", "--no-mouse", "--screen-reader")
# What a run without its terminal has already: nothing waits for the person there.
ALLOWED = ("--allow-all", "--allow-all-paths", "--allow-all-tools", "--allow-all-urls")
MODES = ("interactive", "plan", "autopilot")
# What of those the runner gives itself.
GITHUB_TOOLS = ("--add-github-mcp-tool", "--add-github-mcp-toolset", "--enable-all-github-mcp-tools")
OURS = (*GITHUB_TOOLS, "--trust-folder", "--experimental", "--plugin-dir", "--attachment", "--share",
        "--usage-output-file")

# Its kept places: each session's folder (its own name for them), and its index of them.
SESSIONS, INDEX = "session-state", "session-index"
STORE = "session-store.db"
# A session's id (its folder's name).
ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# The files of a session that name the folder it works in.
_NAMING = ("workspace.yaml", "events.jsonl")


# Returns: Whether this run is one of Copilot CLI's own (the header).
def applies(ctx) -> bool:
    return (sys.platform.startswith("linux") and ctx.entry.id == "copilot-cli"
            and not getattr(ctx, "pack", None) and not getattr(ctx, "skills", ())
            and ctx.entry_point.id in ("change", TERMINAL) and not ctx.inputs.get("hosted"))


# Returns: (what the "copilot:" lines of task ``text`` give, the text without them); "env" holds
#   its variable that gives a project's extensions (runner.PROMPT_MODE_ENV).
# Errors: ValueError for an option that is not given, or not in this kind of run.
def read(text: str, terminal: bool) -> tuple[own_sessions.Given, str]:
    given, rest = own_sessions.read(text, "copilot", VALUED, ALONE, EITHER, ALIASES, REFUSED,
                                    ("GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS",))
    for flag, value in given.options:
        if flag in (HEADLESS_ONLY if terminal else TERMINAL_ONLY):
            raise ValueError(f"the task's copilot: line gives {flag}, which works only "
                             + ("without its terminal" if terminal else "in its terminal"))
        if flag == "--mode" and value not in MODES:
            raise ValueError(f"the task's copilot: line gives --mode {value}, not one of "
                             f"{', '.join(MODES)}")
    if not terminal:
        given.options = [(f, v) for f, v in given.options if f not in ALLOWED]
    if given.value("--continue") is not None and given.value("--resume") is not None:
        raise ValueError("a session is continued or resumed by name, not both")
    return given, rest


# ---- Its kept sessions

# Returns: The folder the project's sessions are kept in; with its index of them beside it the only one its
#   runs are given.
def sessions(at: own_sessions.Place) -> Path:
    return own_sessions.kept(own_sessions.own(at, _bring), SESSIONS, ID)


# Of its index, the column of each table that says whose session a row is.
_OF = {"sessions": "id", "*": "session_id"}
# What it holds beside the sessions, each by what names its project: the skills it proposed, by the folder it
# worked in, and what it noted of a repository's branch. And its word index has the words of the
# sessions taken out until it is made anew.
_THEN = (("DELETE FROM forge_skill_proposals WHERE git_root_path NOT IN "
          "(SELECT cwd FROM sessions WHERE cwd IS NOT NULL)"),
         ("DELETE FROM dynamic_context_items WHERE NOT EXISTS (SELECT 1 FROM sessions s WHERE "
          "s.repository = dynamic_context_items.repository AND s.branch = dynamic_context_items.branch)"),
         "INSERT INTO search_index(search_index) VALUES('optimize')")


# Copies to ``folder`` the project's sessions of when every project's were kept together (those noted as
# in a working copy of it), with what its index has of them.
def _bring(at: own_sessions.Place, folder: Path) -> None:
    mine = []
    for note in (at.home / SESSIONS).glob("*/haskap-folder.txt"):
        if ID.fullmatch(note.parent.name) and own_sessions.worked_in(
                at, own_sessions.text(note.parent, note.name).strip()):
            own_sessions.brought(at.home, f"{SESSIONS}/{note.parent.name}", folder)
            mine.append(note.parent.name)
    if mine:
        (folder / INDEX).mkdir(mode=0o700)
        # (An index it cannot read is made anew by Copilot CLI: the sessions are there without it.)
        with contextlib.suppress(OSError):
            own_sessions.only_of(at.home / INDEX / STORE, folder / INDEX / STORE, _OF, mine, _THEN)


# Links what is kept into ``home``, its own folder in this run's scratch.
# Returns: The kept folders, for the run to write in.
def linked(at: own_sessions.Place, home: Path) -> tuple[Path, ...]:
    state = sessions(at)
    index = own_sessions.kept(state.parent, INDEX, re.compile(re.escape(STORE) + r"(-wal|-shm)?"))
    for link, target in ((home / SESSIONS, state), (home / STORE, index / STORE)):
        own_sessions.remove(link)
        link.symlink_to(target)
    return state, index


# Returns: What the session in ``folder`` says of itself (its "name", as the person gave it, its "cwd"), ""
#   for nothing.
def _said(folder: Path, key: str) -> str:
    import yaml

    try:
        doc = yaml.safe_load(own_sessions.text(folder.parent, f"{folder.name}/workspace.yaml"))
    except (ValueError, yaml.YAMLError):
        return ""
    return str((doc if isinstance(doc, dict) else {}).get(key) or "")


# Returns: (its options that go on with an earlier session, or that name a new one; the session's
#   id, "" when it is chosen in its terminal's list), the options of ``given`` about it taken out.
# Errors: ValueError when there is none.
def resumed(at: own_sessions.Place, given: own_sessions.Given, terminal: bool
            ) -> tuple[list[str], str]:
    last, named = given.pop("--continue") is not None, given.pop("--resume")
    state = sessions(at)
    if not last and named is None:
        if given.value("--worktree") is not None:
            # (A session in a worktree names itself: ``ended`` finds it.)
            return [], ""
        sid = str(uuid.uuid4())
        return [f"--session-id={sid}"], sid
    folders = [p for p in state.iterdir() if p.is_dir() and not p.is_symlink()]
    if named == "" and terminal:
        # (But those another run is working in.)
        others = own_sessions.others(at)
        for folder in folders:
            if not own_sessions.used(others, folder.name, _folder(folder), folder / "events.jsonl"):
                moved(folder, at.workspace)
        return ["--resume"], ""
    if last or (named or "").lower() == "last":
        named = own_sessions.last(at, ID)
        if not named:
            raise own_sessions.NoSession("there is no earlier session of GitHub Copilot CLI to go on with")
    want = (named or "").lower()
    if ID.fullmatch(want) and own_sessions.fetched(at, state.parent, f"{SESSIONS}/{want}"):
        folders = [state / want]
    found = [p for p in folders if p.name == want or len(want) >= 7 and p.name.startswith(want)] \
        or [p for p in folders if want and _said(p, "name").lower() == want]
    if len(found) != 1:
        raise ValueError(f"GitHub Copilot CLI has {'no' if not found else 'more than one'} "
                         f"session {named!r} in Haskap")
    moved(found[0], at.workspace)
    return [f"--resume={found[0].name}"], found[0].name


# Names ``workspace``, this run's working copy, as the folder of the session kept in ``folder``,
# wherever it names the one it was kept from.
def moved(folder: Path, workspace: Path) -> None:
    new = str(Path(workspace).resolve())
    old = _folder(folder)
    if old and old != new:
        for name in _NAMING:
            own_sessions.rewritten(folder, name, lambda text: re.sub(
                re.escape(old) + r"(?![\w.-])", lambda _m: new, text))
    noted(folder, workspace)


# Returns: The folder the session kept in ``folder`` is in: as noted, or as it says itself (its run did
#   not come to an end).
def _folder(folder: Path) -> str:
    return own_sessions.text(folder, "haskap-folder.txt").strip() or _said(folder, "cwd")


# Notes in the session kept in ``folder`` which working copy it is in.
def noted(folder: Path, workspace: Path) -> None:
    own_sessions.put(folder, "haskap-folder.txt", str(Path(workspace).resolve()) + "\n")


# Notes in ``record`` which session a run is, and when it started.
def started(record: Path, sid: str) -> None:
    record.write_text(json.dumps({"session": sid}), encoding="utf-8")


# Notes the session a run left as its project's last: the one ``record`` names, else the one of its
#   own (it names this run's folder; any other is a run's that is going on) written last since it started.
# Returns: The session's id, "" when it left none.
def ended(at: own_sessions.Place, record: Path) -> str:
    try:
        sid = str(json.loads(own_sessions.text(record.parent, record.name, 4096)).get("session") or "")
        since = record.stat().st_mtime
    except (OSError, ValueError, AttributeError):
        return ""
    state, new, here = sessions(at), {}, (str(at.workspace.resolve()),)
    for folder in state.iterdir():
        log = folder / "events.jsonl"
        if not folder.is_symlink() and log.is_file() and not log.is_symlink() \
                and log.stat().st_mtime >= since \
                and (folder.name == sid or own_sessions.names(_said(folder, "cwd"), here)):
            noted(folder, at.workspace)
            new[folder.name] = log.stat().st_mtime
    if sid not in new:
        sid = max(new, key=new.get) if new else ""
    if sid:
        own_sessions.unbroken(at, state / sid, "events.jsonl")
        own_sessions.note_last(at, sid, ID)
    return sid


# ---- GitHub's own MCP server

# Returns: {"github": the server} (as adapters/_shared/ask_tool.py gives one) with the tools
#   ``given`` adds, for a run that can ask the person and whose GitHub is connected; {} for any
#   other.
# Errors: ValueError when ``given`` asks for its tools and there is no such server.
def github(ctx, given: own_sessions.Given) -> dict[str, dict]:
    from adapters._shared.injail import helper_bin
    from harness.entries import accounts, ask_person

    if "github" not in ctx.entry.manifest.accounts or not getattr(ctx, "asks", False) \
            or not accounts.connected("github"):
        if asked := [f for f in GITHUB_TOOLS if given.value(f) is not None]:
            raise ValueError(f"the task's copilot: line gives {asked[0]}: connect GitHub on "
                             "GitHub Copilot CLI's page first")
        return {}
    tools, sets = given.values(GITHUB_TOOLS[0]), given.values(GITHUB_TOOLS[1])
    if given.value(GITHUB_TOOLS[2]) is not None or "*" in tools:
        tools, sets = [], ["all"]
    command, *args = helper_bin.argv(SHIM)
    return {"github": {
        "command": command, "args": [*args, *(["--tools", ",".join(tools)] if tools else []),
                                     *(["--toolsets", ",".join(sets)] if sets else [])],
        "env": {ask_person.SOCKET_ENV: ask_person.SOCKET_INSIDE}, "tools": ["*"]}}


# ---- What its lines name of the project

# Returns: The file or folder ``name`` of the project in ``workspace``.
# Errors: ValueError for one outside it or missing.
def in_project(workspace: Path, name: str) -> Path:
    root = Path(workspace).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.exists():
        raise ValueError(f"the task's copilot: line names {name!r}, which is not in the project")
    return path


# Returns: The options ``given`` as its own arguments, but those given another way (OURS);
#   ``outputs`` the folder of the run's results.
def arguments(given: own_sessions.Given, workspace: Path, outputs: Path) -> list[str]:
    out = [flag if value is None else f"{flag}={value}" for flag, value in given.options
           if flag not in OURS]
    out += [f"--attachment={in_project(workspace, v)}" for v in given.values("--attachment")]
    if given.value("--share") is not None:
        out.append(f"--share={outputs / 'copilot-session.md'}")
    if given.value("--usage-output-file") is not None:
        out.append(f"--usage-output-file={outputs / 'copilot-usage.json'}")
    return out


# Returns: (its options for the plugins of the project ``given`` names, each a copy in ``folder``
#   that starts everything through Haskap's checked ``shell`` and ``server``; what of them is not
#   given, each said).
# Errors: ValueError for one that cannot be given.
def own_plugins(given: own_sessions.Given, workspace: Path, folder: Path, shell: Path,
                server: Path, risk_socket: str, grant: str) -> tuple[list[str], list[str]]:
    from adapters.copilot_cli_adapter import plugins

    out, said = [], []
    file_lock.rmtree(folder, ignore_errors=True)
    for i, name in enumerate(given.values("--plugin-dir")):
        source = in_project(workspace, name)
        copy = folder / str(i) / source.name
        copy_folder(source, Path(workspace), copy)
        try:
            said += [f"its plugin {name}: {s}" for s in plugins.rewrite(
                copy, {}, shell, server, risk_socket, grant, Path(workspace))]
        except plugins.Withheld as exc:
            raise ValueError(f"the plugin {name} is not given: {exc}") from None
        out.append(f"--plugin-dir={copy}")
    return out, said
