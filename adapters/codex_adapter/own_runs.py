# adapters/codex_adapter/own_runs.py
# Purpose: What Codex's own runs in Haskap have beyond `codex exec` (its ``change`` entry point on
#   Linux, driven by shim/codex_turns.py, and its ``terminal`` entry point): which of its features
#   are on, with the exact reason for each that stays off (KEPT_OFF), the task's "codex:" lines
#   that use them, the home its sessions and memories are kept in, and a plugin of the project
#   given through Haskap's checks. Haskap's own agent sessions on the plan
#   (harness/subscription/codex_runtime.py FEATURES_OFF) keep their own, shorter list; so do a
#   review, an orchestrator's Codex and one another entry starts, and Windows and Mac runs.
# Used by: adapters/codex_adapter/runner.py; tests/entries/test_codex_own_runs.py,
#   tests/entries/test_codex_turns.py.

from __future__ import annotations

import json
import re
import shlex
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from adapters._shared import own_sessions
from adapters._shared.injail import plain_file
from adapters._shared.project_copy import copy_plugin
from harness.entries.contract import KeptDatabase
from harness.runtime import anchored, file_lock

HERE = Path(__file__).resolve().parent
TURNS = HERE / "shim" / "codex_turns.py"
# The name of the entry's terminal entry point.
TERMINAL = "terminal"

# The features of the pinned Codex that Haskap's own sessions turn off and these runs have on, as
# upstream has them.
ON = ("goals", "default_mode_request_user_input", "tool_call_mcp_elicitation", "sleep_tool")
# Those with a cost or a need of their own: on when the task asks (memories, which upstream has
# off too), when a connection makes images, or when the model's provider reads what they send.
MEMORIES = "memories"
IMAGES = "image_generation"
SECOND_AGENTS = "multi_agent_v2"
TOOL_LISTS = "incremental_tools"
_DESKTOP = ("a switch for OpenAI's desktop app: nothing in the pinned command line program reads "
            "it")
_CHATGPT = ("it needs Codex itself signed in to ChatGPT, and that sign-in never enters the "
            "sandbox")
# Why each other one stays off (codex-rs at rust-v0.171.0): none would give a run anything.
KEPT_OFF = {
    **dict.fromkeys(("browser_annotation_api", "browser_use", "browser_use_external",
                     "browser_use_full_cdp_access", "computer_use", "in_app_browser",
                     "in_app_chat", "in_app_dictation", "in_app_local_automation",
                     "in_app_updates", "in_app_voice", "workspace_dependencies"), _DESKTOP),
    **dict.fromkeys(("realtime_conversation", "worktrees"),
                    "removed upstream: the name is still taken and does nothing"),
    **dict.fromkeys(("apps", "auth_elicitation", "tool_suggest", "remote_plugin",
                     "plugin_sharing", "cli_daybreak", "api_key_cyber_access_programs"), _CHATGPT),
    "api_key_model_discovery": "Haskap gives Codex its model list",
    "daemon_auto_start": "a run's Codex is one process that ends with the run",
    "plugins": "a plugin is given by a `codex: --plugin <folder>` line, through Haskap's checks",
    "skill_mcp_dependency_install": "only for OpenAI's own clients; it starts servers unchecked",
    "skill_search": "it only records which skills a search would have picked",
    "system_proxy_fallback": "the sandbox's only way out is Haskap's",
    "unbounded_connection_retries": "Haskap's proxy, in the same computer, is all it connects to",
}
# The task's "codex:" lines of these runs: those that take a value and those that take none.
VALUED = ("--goal-tokens", "--resume", "--fork", "--enable", "--disable", "--plugin", "--image",
          "--output-schema", "--review-model")
ALONE = ("--goal",)
# The one whose model its own /review works with (its review_model setting), in its terminal; a line of
# the review entry point's task too (runner.review_args).
REVIEW_MODEL = "--review-model"


# What a task's "codex:" lines ask for.
@dataclass
class Options:

    goal: bool = False
    goal_tokens: int | None = None
    resume: str = ""
    fork: str = ""
    on: set[str] = field(default_factory=set)
    off: set[str] = field(default_factory=set)
    plugins: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    output_schema: str = ""
    review_model: str = ""
    trust: bool = False


# Returns: (what the "codex:" lines of task ``text`` ask for, the text without them). A line whose
#   words do not start with an option is the task's own. ``trust``: the option that marks the
#   project trusted.
# Errors: ValueError for an option Haskap does not know, or one with a value left off or wrong.
def read_options(text: str, trust: str) -> tuple[Options, str]:
    out = Options()
    kept: list[str] = []
    for line in text.splitlines(keepends=True):
        m = re.match(r"^[ \t]*codex[ \t]*:[ \t]*(--.*?)[ \t]*\r?\n?$", line, re.IGNORECASE)
        if not m:
            kept.append(line)
            continue
        try:
            args = shlex.split(m.group(1))
        except ValueError as exc:
            raise ValueError(f"the task's codex: line cannot be read: {exc}") from None
        i = 0
        while i < len(args):
            flag, eq, value = args[i].partition("=")
            i += 1
            if flag == trust or flag in ALONE:
                if eq:
                    raise ValueError(f"the task's codex: line gives {flag} a value it does not take")
                out.goal = out.goal or flag == "--goal"
                out.trust = out.trust or flag == trust
                continue
            if flag not in VALUED:
                raise ValueError(f"the task's codex: line gives {flag}, which Haskap does not know "
                                 f"({', '.join((*ALONE, *VALUED, trust))})")
            if not eq:
                value = args[i] if i < len(args) else ""
                i += 1
            if not value or value.startswith("--"):
                raise ValueError(f"the task's codex: line gives {flag} with no value")
            _take(out, flag, value)
    if out.goal_tokens and not out.goal:
        raise ValueError("a codex: --goal-tokens line goes with a codex: --goal line")
    if out.resume and out.fork:
        raise ValueError("a session is resumed or forked, not both")
    return out, "".join(kept).strip("\n")


# Returns: Whether task ``text`` asks for anything only these runs do.
def needs_linux(text: str, trust: str) -> bool:
    return read_options(text, trust)[0] not in (Options(), Options(trust=True))


# Puts option ``flag``'s ``value`` in ``out``.
# Errors: ValueError for one it does not take.
def _take(out: Options, flag: str, value: str) -> None:
    if flag == "--goal-tokens":
        if not value.isdigit() or not int(value):
            raise ValueError(f"--goal-tokens takes a number of tokens, not {value!r}")
        out.goal_tokens = int(value)
    elif flag in ("--resume", "--fork"):
        setattr(out, flag[2:], value)
    elif flag in ("--enable", "--disable"):
        if value in KEPT_OFF:
            raise ValueError(f"Codex's {value} is not used in Haskap: {KEPT_OFF[value]}")
        if value not in (*ON, MEMORIES, IMAGES, SECOND_AGENTS):
            raise ValueError(f"Haskap does not turn Codex's {value} on or off "
                             f"({', '.join((*ON, MEMORIES, IMAGES, SECOND_AGENTS))})")
        (out.on if flag == "--enable" else out.off).add(value)
    elif flag == "--plugin":
        out.plugins.append(value)
    elif flag == "--image":
        out.images.append(value)
    elif flag == REVIEW_MODEL:
        out.review_model = value
    else:
        out.output_schema = value


# Returns: The file or folder ``name`` of the working copy ``workspace``.
# Errors: ValueError for one outside it or missing.
def in_workspace(workspace: Path, name: str, what: str) -> Path:
    root = Path(workspace).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.exists():
        raise ValueError(f"{name!r} is not {what} of the working copy")
    return path


# Returns: Whether this run is one of Codex's own (this file's kind): its ``change`` and
#   ``terminal`` entry points on Linux, started by a person's run or a workflow's step; not as
#   an orchestrator's agent (``hosted``), nor another entry's Codex (``binary``).
def applies(ctx, binary=None) -> bool:
    return (binary is None and sys.platform.startswith("linux") and ctx.entry.id == "codex"
            and ctx.entry_point.id in ("change", TERMINAL) and not ctx.inputs.get("hosted"))


# Returns: The `-c` settings of these runs' features: ``options`` the task's, ``own`` the run's
#   model in the pinned catalogue (None when it does not know it), ``openai`` whether that
#   model is OpenAI's own, asked as Codex asks it,
#   ``images`` whether a connection makes images, ``model`` the run's.
def settings(options: Options, own: dict | None, openai: bool, images: bool, model: str
             ) -> list[str]:
    def on(name: str, by_default: bool) -> bool:
        return name not in options.off and (by_default or name in options.on)

    out = [f"features.{f}=false" for f in KEPT_OFF]
    out += [f"features.{f}={'true' if on(f, True) else 'false'}" for f in ON]
    memories = on(MEMORIES, False)
    out.append(f"features.{MEMORIES}={'true' if memories else 'false'}")
    if memories:
        # (Upstream names models of its own for these; the run's grant has the run's.)
        out += [f"memories.extract_model={json.dumps(model)}",
                f"memories.consolidation_model={json.dumps(model)}"]
    if IMAGES in options.on and not images:
        from harness.runtime import images as images_mod

        raise ValueError(images_mod.CONNECT)
    makes = on(IMAGES, images) and images
    out.append(f"features.{IMAGES}={'true' if makes else 'false'}")
    if makes:
        # Codex gives its image tool (codex-rs/ext/image-generation) to a provider that names an
        # actor; its requests go to Haskap's image route.
        out.append('model_providers.haskap.http_headers={"x-openai-actor-authorization"="haskap"}')
    second = second_agents(options, own, openai)
    if SECOND_AGENTS in options.on and not second:
        raise ValueError("Codex's multi_agent_v2 needs an OpenAI model that works in code mode, on "
                         "an OpenAI key or a ChatGPT plan: elsewhere what its sub-agents are told "
                         "is lost on the way")
    if second:
        # Asked for from code mode, where what a sub-agent is told is plain text Haskap can read;
        # as a tool of its own it would be encrypted by the provider.
        out += ["features.multi_agent_v2.enabled=true",
                "features.multi_agent_v2.non_code_mode_only=false"]
    else:
        out.append("features.multi_agent_v2=false")
    out.append(f"features.{TOOL_LISTS}={'true' if openai else 'false'}")
    # (Which features are still being made upstream is no news to the person each run.)
    out.append("suppress_unstable_features_warning=true")
    return out


# Returns: Whether the run's sub-agents are the second version: as the pinned catalogue says for
#   its model ``own``, unless the task turned it off.
def second_agents(options: Options, own: dict | None, openai: bool) -> bool:
    return bool(openai and own and SECOND_AGENTS not in options.off
                and own.get("multi_agent_version") == "v2"
                and own.get("tool_mode") == "code_mode_only")


# ---- Its kept home

# What of its home is kept between runs: its sessions, its databases, its memories, its terminal's
# history, its bundled skills. Anything else a run left there is taken away before the next one
# starts, so nothing a command wrote is read as Codex's own settings, rules or plugins.
KEPT = re.compile(r"^(?:[a-z_]+(?:_\d+)?\.sqlite(?:-wal|-shm|-journal)?|sessions|archived_sessions"
                  r"|memories(?:_v2|_extensions)?(?:\.lock)?|session_index\.jsonl|history\.jsonl"
                  r"|thread-writer-locks|\.sandbox_migration|tmp|shell_snapshots|skills|log"
                  r"|generated_images|config\.toml|hooks\.json|\.env|AGENTS\.md|agents|rules"
                  r"|plugins)$")
# Its files Haskap writes for each run, seen by it as Haskap's read-only copies.
GIVEN = ("config.toml", "hooks.json", ".env", "AGENTS.md")
# Its folders it sees empty: they would add roles, command rules and plugins of its own.
EMPTY = ("agents", "rules", "plugins")
# Its folders each run has empty and to itself (each_own): of helper programs, first on its commands' PATH,
# and the state of the shell each command starts with. Codex makes both anew at each start.
# Each is bound (broker._own_folders) from the run's own scratch over the one in the kept home, so
# what a run writes there is never read by a later run or by a run of another project. A command
# cannot rename or unmount the bind away to reach the shared folder under it: the jail holds no
# capability and bubblewrap locks its binds (proved against the real jail in
# tests/entries/test_private_shell_folders.py, which also checks this run is the only kind given the kept home).
EACH_OWN = ("tmp", "shell_snapshots")
# Pictures it made in a session are in the run's results too; the home's copies go after a day.
PICTURES_KEPT_S = 24 * 3600


# A session's rollout file, its id in it.
_ROLLOUT = re.compile(r"rollout-.*-([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.jsonl(?:\.[a-z]+)?")
# In its databases, the column of each table that says whose session a row is (and in "jobs", which one a
# job is about), and what goes with the sessions taken out: its projects, and that a memory is in the
# notes it makes of them all (they are made again, of these alone).
_OF = {"threads": "id", "thread_spawn_edges": "child_thread_id", "jobs": "job_key",
       "session_model_ids": "session_id", "*": "thread_id"}
_THEN = (("DELETE FROM projects WHERE id NOT IN (SELECT project_id FROM threads WHERE project_id "
         "IS NOT NULL)"), "DELETE FROM project_roots WHERE project_id NOT IN (SELECT id FROM projects)",
         "DELETE FROM project_idempotency_keys WHERE project_id NOT IN (SELECT id FROM projects)",
         "DELETE FROM rollout_migration_skipped_rollouts",
         ("UPDATE stage1_outputs SET selected_for_phase2 = 0, "
         "selected_for_phase2_source_updated_at = NULL"))


# Its databases (codex-rs/state), and whether Codex makes what each says of a session anew from the session's file.
_DATABASES = {"state_5": True, "logs_2": True, "thread_history_1": True, "goals_1": False, "queue_1": False,
              "memories_1": False, "memories_v2_1": False}


# Returns: What the databases of its home ``home`` hold, for what a run on a machine brings back.
def databases(home: Path) -> tuple[KeptDatabase, ...]:
    return tuple(KeptDatabase(home / f"{name}.sqlite", _OF, ("logs",), files=files) for name, files in _DATABASES.items())


# Copies to ``folder`` the project's sessions of when every project's were kept together: those whose
# first line names a working copy of it, with what its databases and lists have of them.
def _bring(at: own_sessions.Place, folder: Path) -> None:
    old, new = at.home / "codex", folder / "codex"
    mine = []
    # (A packed one's first line cannot be read here: its database says where it worked.)
    known = {str(i): str(where) for db in old.glob("state_*.sqlite")
             for i, where in own_sessions.rows(db, "threads", "select id, cwd from threads")}
    for file in rollouts(old):
        got = _ROLLOUT.fullmatch(file.name)
        said = own_sessions.first_line(old, file.relative_to(old).as_posix()).get("payload")
        where = said.get("cwd") if isinstance(said, dict) else ""
        if got and own_sessions.worked_in(at, str(where or known.get(got[1]) or "")):
            own_sessions.brought(at.home, file.relative_to(at.home).as_posix(), folder)
            mine.append(got[1])
    if not mine:
        return
    new.mkdir(mode=0o700, exist_ok=True)
    here = own_sessions.own_folder(at) / "codex"
    then = (*_THEN, ("UPDATE threads SET rollout_path = replace(rollout_path, "
            f"{_sql(str(old) + '/')}, {_sql(str(here) + '/')})"))
    for db in old.glob("*.sqlite"):
        if re.fullmatch(r"[a-z0-9_]+\.sqlite", db.name) and not db.name.startswith("logs"):
            own_sessions.only_of(db, new / db.name, _OF, mine, then)
    own_sessions.lines_of(old, "history.jsonl", new, lambda d: d.get("session_id") in mine)
    own_sessions.lines_of(old, "session_index.jsonl", new, lambda d: d.get("id") in mine)
    for part in ("shell_snapshots", "generated_images"):
        for p in list((old / part).iterdir()) if (old / part).is_dir() else []:
            if p.name[:36] in mine:
                own_sessions.brought(old, f"{part}/{p.name}", new)


def _sql(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


# Returns: Every session's file in Codex's home ``codex``, but a link.
def rollouts(codex: Path) -> list[Path]:
    return [p for part in ("sessions", "archived_sessions") if not (codex / part).is_symlink()
            for p in sorted((codex / part).rglob("rollout-*")) if p.is_file() and not p.is_symlink()]


# Brings the project the session ``which``, when that is a session's whole id, from where another
#   project has it (its file: Codex finds one it does not know by its name).
def fetch(at: own_sessions.Place, which: str | None) -> None:
    mine, which = own_sessions.own(at, _bring), (which or "").lower()

    def of(folder: Path) -> list[Path]:
        return [p for p in rollouts(folder / "codex")
                if (got := _ROLLOUT.fullmatch(p.name)) and got[1] == which]

    if not re.fullmatch(r"[0-9a-f-]{36}", which) or of(mine):
        return
    # (Of several the one that went on last.)
    found = [(own_sessions.changed(place, rel), rel) for place in own_sessions.elsewhere(at, mine)
             for file in of(place) for rel in (file.relative_to(place).as_posix(),)]
    for _when, rel in sorted(found, reverse=True):
        if own_sessions.fetched(at, mine, rel):
            return


# Makes Codex's kept home of the project ready: only what is kept (KEPT) stays.
# Returns: The home ($CODEX_HOME).
def kept_home(at: own_sessions.Place) -> Path:
    # (Another run of the project may be writing there at this moment: each folder is tidied in the one that is
    # open, whatever is put in its place.)
    mine = own_sessions.own(at, _bring)
    home = own_sessions.kept(mine, "codex", KEPT)
    for name in EMPTY:
        own_sessions.folder(home, name)
        anchored.swept(mine, f"codex/{name}", lambda _n, _st: True)
    old = time.time() - PICTURES_KEPT_S
    if (home / "generated_images").is_dir():
        anchored.swept(mine, "codex/generated_images", lambda _n, st: st.st_mtime < old)
    return home


# Returns: The folders the run has to itself in ``home`` (LaunchPlan.own_folders), made. On a machine, whose copy
#   of ``home`` is the run's alone, none.
def each_own(ctx, home: Path) -> tuple[tuple[Path, Path], ...]:
    if getattr(ctx, "compute", "local") == "machine":
        return ()
    out = []
    for name in EACH_OWN:
        mine = ctx.scratch / "codex-each-own" / name
        mine.mkdir(parents=True, exist_ok=True)
        out.append((mine, anchored.folder(home, name, mode=0o700)))
    return tuple(out)


# Returns: Haskap's copies of the files it gives in ``home`` ((copy, place) pairs), written in
#   ``folder``: ``config`` its config.toml, ``notes`` the notes from Haskap's memory, no hooks and
#   no variables. Each place is made (empty) where it is missing.
def given_files(home: Path, folder: Path, config: str, notes: str) -> tuple[tuple[Path, Path], ...]:
    folder.mkdir(parents=True, exist_ok=True)
    text = {"config.toml": config, "hooks.json": '{"hooks": {}}\n', ".env": "", "AGENTS.md": notes}
    for name in GIVEN:
        (folder / name).write_text(text[name], encoding="utf-8")
        try:
            there = anchored.read_bytes(home, name, 0) is not None
        except OSError:
            there = False
        if not there:
            anchored.remove(home, name)
            anchored.put_bytes(home, name, b"", mode=0o600)
    return tuple((folder / name, home / name) for name in GIVEN)


# The file of the run's scratch that names its session.
SESSION = "codex-session.json"


# Returns: What the outcome says of the run's session, kept in its home; "" for one that is not.
def session_said(scratch: Path) -> str:
    try:
        got = json.loads((Path(scratch) / SESSION).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    sid = str(got.get("id") or "") if isinstance(got, dict) else ""
    return f" Its session is kept: a `codex: --resume {sid}` line goes on with it." \
        if re.fullmatch(r"[0-9a-f-]{36}", sid) and got.get("kept") else ""


# ---- The project's own agent roles

# What of a role's file is given: what it is told and how hard it thinks. Its model, tools, servers
# and permissions stay the run's.
ROLE_KEYS = ("developer_instructions", "model_reasoning_effort")


# Returns: (the `-c` settings giving the agent roles of the project's .codex (its agents/*.toml
#   files, and the [agents.<role>] tables of its config.toml), each from Haskap's own copy of it in
#   ``folder``; what is not given, each said).
def project_roles(workspace: Path, folder: Path) -> tuple[list[str], list[str]]:
    import tomllib

    base = Path(workspace) / ".codex"
    said: list[str] = []

    # Returns: The TOML file ``p`` of the project as a table; None, said, for one not given.
    def read(p: Path) -> dict | None:
        try:
            if p.is_symlink() or not p.resolve().is_relative_to(Path(workspace).resolve()):
                raise ValueError("a link, or outside the project")
            return tomllib.loads(plain_file.read_text(p, within=workspace))
        except (OSError, ValueError) as exc:
            said.append(f"its agent role file {p.name} ({exc})")
            return None

    roles: dict[str, dict] = {}
    config = base / "config.toml"
    declared = (read(config) or {}).get("agents") if config.is_file() else None
    for name, role in (declared if isinstance(declared, dict) else {}).items():
        if not isinstance(role, dict):
            continue
        file = role.get("config_file")
        got = read(base / file) if isinstance(file, str) else {}
        if got is not None:
            roles[name] = {**got, **{k: v for k, v in role.items() if k != "config_file"}}
    for f in sorted((base / "agents").glob("*.toml")) if not (base / "agents").is_symlink() else ():
        got = read(f)
        if got is not None:
            roles.setdefault(str(got.get("name") or f.stem), got)
    over: list[str] = []
    for name, role in roles.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or not isinstance(role.get("description"), str):
            said.append(f"its agent role {name!r} (it needs a plain name and a description)")
            continue
        folder.mkdir(parents=True, exist_ok=True)
        text = "".join(f"{k} = {json.dumps(role[k], ensure_ascii=False)}\n"
                       for k in ROLE_KEYS if isinstance(role.get(k), str))
        (folder / f"{name}.toml").write_text(text, encoding="utf-8")
        over += [f"agents.{name}.description={json.dumps(role['description'], ensure_ascii=False)}",
                 f"agents.{name}.config_file={json.dumps(str(folder / f'{name}.toml'))}"]
        said += [f"its agent role {name}'s {k} (a sub-agent runs with the run's)" for k in role
                 if k not in (*ROLE_KEYS, "name", "description", "nickname_candidates")]
    return over, said


# ---- A plugin of the project

# Its manifest's places (codex-rs/utils/plugins: the first there is).
MANIFESTS = (Path(".codex-plugin") / "plugin.json", Path(".claude-plugin") / "plugin.json")


# Names the skill in ``file``, a plugin's copy, as Codex names a plugin's own: "<plugin>:<skill>".
def _named(file: Path, plugin_name: str) -> None:
    text = file.read_text(encoding="utf-8", errors="surrogateescape")
    m = re.match(r"---[ \t]*\r?\n(.*?)\r?\n---", text, re.DOTALL)
    if m is None:
        return
    line = re.search(r"(?m)^name:[ \t]*(.*?)[ \t\r]*$", m[1])
    name = line[1].strip("\"'") if line and line[1] else file.parent.name
    new = f'name: {json.dumps(f"{plugin_name}:{name}", ensure_ascii=False)}'
    head = m[1][:line.start()] + new + m[1][line.end():] if line else new + "\n" + m[1]
    file.unlink()
    file.write_text(text[:m.start(1)] + head + text[m.end(1):], encoding="utf-8",
                    errors="surrogateescape")


# A plugin of the project as Haskap gives it: its skills ((name, folder) pairs), its MCP servers
# and hooks as a Codex configuration, and what of it is not given.
@dataclass
class Plugin:

    name: str
    skills: tuple[tuple[str, Path], ...]
    config: dict
    said: list[str]


# Returns: ``v`` with ${PLUGIN_ROOT}, ${CLAUDE_PLUGIN_ROOT} and ${PLUGIN_DATA} filled in.
def _filled(v, root: str, data: str):
    if isinstance(v, str):
        for name, value in (("PLUGIN_ROOT", root), ("CLAUDE_PLUGIN_ROOT", root),
                            ("PLUGIN_DATA", data)):
            v = v.replace("${" + name + "}", value)
        return v
    if isinstance(v, list):
        return [_filled(x, root, data) for x in v]
    if isinstance(v, dict):
        return {k: _filled(x, root, data) for k, x in v.items()}
    return v


# Returns: The plugin in folder ``name`` of ``workspace``, as Codex reads one (codex-rs/
#   core-plugins/src/loader.rs): its skills, its MCP servers and its hooks, from a copy of it in
#   ``folder`` (to be sealed: what the run changes in the project does not change what is given);
#   ``data`` the folder its programs may keep things in. Its apps are ChatGPT's (KEPT_OFF).
# Errors: ValueError when it is no plugin, or holds a link that leaves it.
def plugin(workspace: Path, name: str, folder: Path, data: Path) -> Plugin:
    source = in_workspace(workspace, name, "a folder")
    copy = folder / ".haskap-next"
    file_lock.rmtree(copy, ignore_errors=True)
    left = copy_plugin(source, workspace, copy, leave_out=(".git",) if source != Path(workspace).resolve()
                       else (".git", "node_modules"))
    where = next((m for m in MANIFESTS if (copy / m).is_file()), None)
    if where is None:
        raise ValueError(f"{name!r} is not a Codex plugin (it has no {MANIFESTS[0].as_posix()})")
    if left:
        raise ValueError(f"the plugin {name!r} links to {left[0]}, outside its folder")
    try:
        doc = json.loads((copy / where).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"the plugin {name!r} cannot be read: {exc}") from None
    doc = doc if isinstance(doc, dict) else {}
    called = re.sub(r"[^A-Za-z0-9_-]", "-", str(doc.get("name") or source.name))
    root = folder / called
    if root.exists():
        raise ValueError(f"two plugins are named {called}")
    copy.rename(root)
    data.mkdir(parents=True, exist_ok=True)

    # Returns: The path ``rel`` of the manifest, in the copy; None for one outside it.
    def inside(rel) -> Path | None:
        p = (root / str(rel)).resolve()
        return p if p.is_relative_to(root.resolve()) and p.exists() else None

    # Returns: The paths manifest key ``key`` names, else ``default`` when it is there.
    def paths(key: str, default: str) -> list[Path]:
        v = doc.get(key)
        named = [v] if isinstance(v, str) else v if isinstance(v, list) else [default]
        return [p for p in (inside(x) for x in named if isinstance(x, str)) if p is not None]

    said: list[str] = []
    skills = {}
    for place in paths("skills", "skills"):
        for f in ([place / "SKILL.md"] if (place / "SKILL.md").is_file()
                  else sorted(place.rglob("SKILL.md"))):
            _named(f, called)
            skills.setdefault(f"{called}-{f.parent.name}", f.parent)
    raw = doc.get("mcpServers")
    if not isinstance(raw, dict):
        raw = {}
        for p in paths("mcpServers", ".mcp.json"):
            got = _json(p, said)
            raw.update(got.get("mcpServers", got) if isinstance(got, dict) else {})
    env = {"PLUGIN_ROOT": str(root), "CLAUDE_PLUGIN_ROOT": str(root), "PLUGIN_DATA": str(data)}
    servers = {}
    for n, s in raw.items():
        if not isinstance(s, dict):
            continue
        s = _filled(s, str(root), str(data))
        cfg = {k: v for k, v in s.items() if k not in ("type", "headers")}
        if isinstance(s.get("headers"), dict):
            cfg["http_headers"] = s["headers"]
        if "command" in cfg:
            cfg["env"] = {**(cfg.get("env") or {}), **env}
            cfg["cwd"] = str(root / str(cfg.get("cwd") or "."))
        servers[n] = cfg
    hooks: dict[str, list] = {}
    inline = doc.get("hooks")
    parts = [h for h in (inline if isinstance(inline, list) else [inline]) if isinstance(h, dict)] \
        or [_json(p, said) for p in paths("hooks", "hooks/hooks.json")]
    exports = "export " + " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items()) + "; "
    for part in parts:
        for event, groups in ((part or {}).get("hooks") or {}).items():
            for g in groups if isinstance(groups, list) else []:
                if isinstance(g, dict):
                    hooks.setdefault(event, []).append({**g, "hooks": [
                        {**h, "command": exports + h["command"]}
                        if isinstance(h, dict) and isinstance(h.get("command"), str) else h
                        for h in g.get("hooks") or []]})
    if doc.get("apps") or (root / ".app.json").is_file():
        said.append(f"its apps ({_CHATGPT})")
    return Plugin(called, tuple(skills.items()),
                  {k: v for k, v in (("mcp_servers", servers), ("hooks", hooks)) if v}, said)


# Returns: The JSON object in ``p``, {} (said in ``said``) when it is none.
def _json(p: Path, said: list[str]) -> dict:
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        said.append(f"its {p.name} ({exc})")
        return {}
    return got if isinstance(got, dict) else {}


# Returns: ``over`` (`-c` settings) with the hooks of one event that several of them set as one
#   setting: Codex would keep the last alone.
def joined_hooks(over: list[str]) -> list[str]:
    out: dict[str, str] = {}
    for n, o in enumerate(over):
        key, _eq, value = o.partition("=")
        if key.startswith("hooks.") and key in out:
            out[key] = out[key][:-1] + ", " + value[1:]
        else:
            out[key if key.startswith("hooks.") else f"\0{n}"] = value if key.startswith("hooks.") \
                else o
    return [v if k.startswith("\0") else f"{k}={v}" for k, v in out.items()]
