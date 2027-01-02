# adapters/opencode_adapter/own_runs.py
# Purpose: What OpenCode's own runs in Haskap have beyond one headless turn with its file tools
#   (its ``change``, ``terminal`` and ``web`` entry points on Linux; ``applies``):
#   * the task's "opencode:" lines, the options of `opencode run` and of its terminal (OPTIONS;
#     each not given says why: REFUSED), read by adapters/_shared/own_sessions.py;
#   * its data and state kept between runs in Haskap's home for the entry (its sessions, saved
#     prompts), so `opencode: --continue` and `opencode: --session <id>` go on with
#     an earlier run's session (Haskap keeps which session was each project's last);
#   * its own terminal on the run's page (adapters/_shared/terminal.py), with its question tool and
#     its undo (snapshots);
#   * its web page (`opencode serve`: its sessions, files, changes and terminals in the browser) at an
#     address of this computer's own for the run (LaunchPlan.exposed_port), signed in to with the link
#     its terminal page shows, good once (`opencode pair`'s): a command in the jail reaches the port and
#     is let in by nothing it can read (web_script);
#   * the tools a run of one turn has no use for or Haskap's sessions keep off: Code Mode (its web
#     fetch refused: web pages are read by Haskap's tool), its session, worktree and model tools,
#     schedules and artifacts (off upstream too until its flags turn them on), and pictures
#     when a connection makes images (harness.runtime.images);
#   * the project's own skills (.opencode/skill(s), .agents/skills, .claude/skills) and its
#     formatters. Every program OpenCode itself starts is started through Haskap's checks
#     (preload/haskap_preload.js "programs"): git and its search tool confined and without the
#     grant, any other (a formatter) checked first too.
#   A run an orchestrator hosts, a skill pack's (its skills are the pack's; no session is kept),
#   and Windows and Mac runs are as runner.py's header says.
# Used by: adapters/opencode_adapter/runner.py; tests/entries/test_opencode_own_runs.py.

from __future__ import annotations

import fnmatch
import json
import re
import shlex
import sys
import uuid
from pathlib import Path

from adapters._shared import own_sessions
from harness.entries.contract import KeptDatabase
from harness.runtime import anchored, run_database, run_database_change

TERMINAL, WEB = "terminal", "web"
# The port its web page listens at in the jail (its own default), and the variable it takes the page's
# password from.
WEB_PORT, PASSWORD_ENV = 4096, "OPENCODE_PASSWORD"
VALUED = ("--agent", "--file", "--session", "--small-model", "--title")
# Its "small_model" setting (the model that names its sessions), as an option of a task's line: another
# model of the run's connection.
SMALL = "--small-model"
ALONE = ("--archived", "--continue", "--fork", "--mini", "--thinking")
EITHER = ("--worktree",)
ALIASES = {"-c": "--continue", "-s": "--session", "-f": "--file", "-w": "--worktree"}
_MODEL = "the run's model is chosen in Haskap, and its grant holds no other"
_ASKS = "Haskap's rules are the run's: every command is checked, whatever OpenCode would ask"
_SERVER = "a run has a private server of its own"
REFUSED = {"--model": _MODEL, "-m": _MODEL, "--auto": _ASKS, "--yolo": _ASKS,
           "--dangerously-skip-permissions": _ASKS, "--server": _SERVER, "--standalone": _SERVER,
           "--format": "Haskap reads its output", "--print-logs": "Haskap reads its output",
           "--prompt": "the task is its prompt"}
# Its switches for what is still being made upstream (schedules, artifacts and the rest).
VARIABLES = ("OPENCODE_FLAGS",)
# Those only its terminal takes, and those only a run without it does.
TERMINAL_ONLY = ("--mini", SMALL)
HEADLESS_ONLY = ("--archived", "--file", "--thinking", "--title", "--worktree")

# Its built-in plugins these runs have that Haskap's other runs of it do not (runner.PLUGINS_OFF).
TOOLS_ON = ("opencode.tool.schedule", "opencode.tool.artifact", "opencode.tools",
            "opencode.tools.mcp-resources")
IMAGES = "opencode.tool.image-generate"
QUESTION = "opencode.tool.question"
IMAGE_ACTION = "experimental_image_generate"

# What of its data and state is kept between runs: its database (sessions, saved prompts), its
# snapshots and tool results, and Haskap's note of the database (injail/opencode_first.py). (What
# it downloads, its logs, a sign-in and its installed plugins are not.)
KEPT = {"data": re.compile(r"opencode[a-z-]*\.db(?:-wal|-shm)?|storage|snapshot"
                           r"|snapshots|shell|tool-output|artifacts?|plans|haskap-first"),
        "state": re.compile(r"prompt-history\.jsonl|frecency\.jsonl|kv\.json|locks")}
_ID = re.compile(r"ses_[A-Za-z0-9]{10,60}")

# Where its worktrees go, so that what is done in one is in the run's change (its own place for them
# is its data folder).
WORKTREES = ".opencode/worktrees"

# Where a project keeps skills OpenCode reads.
SKILLS = (".opencode/skill", ".opencode/skills", ".agents/skills", ".claude/skills")


# Returns: Whether this run is one of OpenCode's own (the header).
def applies(ctx) -> bool:
    return (sys.platform.startswith("linux") and ctx.entry.id == "opencode" and not ctx.pack
            and ctx.entry_point.id in ("change", TERMINAL, WEB) and not ctx.inputs.get("hosted"))


# Returns: (what the "opencode:" lines of task ``text`` give, the text without them).
# Errors: ValueError for an option that is not given, or not in this kind of run.
def read(text: str, terminal: bool) -> tuple[own_sessions.Given, str]:
    given, rest = own_sessions.read(text, "opencode", VALUED, ALONE, EITHER, ALIASES, REFUSED,
                                    VARIABLES)
    mini = given.value("--mini") is not None
    for flag, _value in given.options:
        if flag in (HEADLESS_ONLY if terminal else TERMINAL_ONLY):
            raise ValueError(f"the task's opencode: line gives {flag}, which works only "
                             + ("without its terminal" if terminal else "in its terminal"))
        if terminal and not mini and flag in ("--agent", "--fork"):
            raise ValueError(f"the task's opencode: line gives {flag}, which its terminal takes "
                             "only with --mini (its full one has a key and a command for it)")
    if given.value("--continue") is not None and given.value("--session") is not None:
        raise ValueError("a session is continued or named, not both")
    if given.value("--fork") is not None and given.value("--continue") is None \
            and given.value("--session") is None:
        raise ValueError("an opencode: --fork line goes with --continue or --session")
    return given, rest


# Returns: The bash script that serves its web page from ``program`` and shows the link that signs a browser in
#   (a new one each time the person presses Enter: one is good once, for five minutes), until they close
#   it. ``log``: where what its server says goes, shown when it does not start.
def web_script(program: str, log: Path) -> str:
    here, name, said = f"http://127.0.0.1:{WEB_PORT}", shlex.quote(program), shlex.quote(str(log))
    return "\n".join([
        f"{name} serve --hostname 127.0.0.1 --port {WEB_PORT} > {said} 2>&1 &",
        "server=$!", "trap 'kill $server 2> /dev/null' EXIT",
        f"at=${{HASKAP_EXPOSED_ADDRESS:-127.0.0.1:{WEB_PORT}}}",
        "link() {",
        f"    code=$({name} api --server {here} POST /api/pair 2> /dev/null \\",
        "        | sed -n 's/.*\"code\" *: *\"\\([^\"]*\\)\".*/\\1/p')",
        '    [ -n "$code" ]', "}",
        'echo "OpenCode is starting..."',
        "until link; do",
        f"    kill -0 $server 2> /dev/null || {{ cat {said}; exit 1; }}", "    sleep 0.3", "done",
        "while true; do",
        '    printf \'\\033[2J\\033[HOpenCode is open in your browser at:\\n\\n  %s\\n\\n\' "http://$at/auth/connect/$code"',
        '    echo "The link works once, within 5 minutes. Press Enter for a new one."',
        '    echo "To close OpenCode, type q and press Enter."',
        "    while true; do",
        "        line=; read -r -t 2 line", "        got=$?",
        "        [ $got -eq 0 ] && break",
        "        [ $got -gt 128 ] || exit 0",
        f"        kill -0 $server 2> /dev/null || {{ cat {said}; exit 1; }}", "    done",
        '    case $line in q|Q) exit 0;; esac', "    link", "done", ""])


# ---- Its kept home

# Returns: (its XDG data folder, its XDG state folder) of the project, kept between runs, only what KEPT
#   names in each.
def kept_home(at: own_sessions.Place) -> tuple[Path, Path]:
    out = []
    for kind, keep in KEPT.items():
        folder = own_sessions.kept(own_sessions.own(at, _bring), kind, re.compile("opencode"))
        # (Another run may be writing there: in the folder that is open, whatever is put in its place.)
        own_sessions.folder(folder, "opencode")
        own_sessions.only(folder, "opencode", keep)
        out.append(folder)
    return out[0], out[1]


# Returns: Its kept XDG data folder of the project.
def data(at: own_sessions.Place) -> Path:
    return own_sessions.own(at, _bring) / "data"


# In its database, the column of each table that says whose session a row is, and what goes with the
# sessions taken out: what no session left has (their pictures, instructions, projects).
_OF = {"session_v2": "id", "event": "aggregate_id", "event_sequence": "aggregate_id", "*": "session_id"}
_THEN = ("DELETE FROM blob WHERE hash NOT IN (SELECT hash FROM blob_ref)",
         ("DELETE FROM instruction_blob WHERE NOT EXISTS (SELECT 1 FROM instruction_state WHERE "
         "instr(initial_values || current_values, instruction_blob.hash))"),
         *(f"DELETE FROM {t} WHERE {c} NOT IN (SELECT project_id FROM session_v2)" for t, c in (
             ("permission", "project_id"), ("project_directory", "project_id"),
             ("worktree", "project_id"), ("project", "id"))))
# Its folders with a file or folder a tool's result or artifact, named in what the session holds.
_NAMED = ("tool-output", "shell", "artifact", "artifacts", "storage")
_HOLDS = {"session_part": "data", "session_message": "data"}


# Copies to ``folder`` the project's sessions of when every project's were kept together: those that
# worked in a working copy of it, and its last one.
def _bring(at: own_sessions.Place, folder: Path) -> None:
    last = own_sessions.last(at, _ID)
    for db in _databases(at.home / "data"):
        rows = own_sessions.rows(db, "session_v2", "select id, directory from session_v2")
        _take(at.home, folder, db.name, [str(i) for i, where in rows
                                         if str(i) == last or own_sessions.worked_in(at, str(where))])


# Copies to ``folder`` the sessions ``ids`` (and their sub-agents') of database ``name`` of ``source``, an
#   earlier home or another project's own, with the files kept of them.
def _take(source: Path, folder: Path, name: str, ids: list[str]) -> None:
    held, db = source / "data" / "opencode", folder / "data" / "opencode" / name
    parents = dict(own_sessions.rows(held / name, "session_v2", "select id, parent_id from session_v2"))
    for _ in parents:
        more = [i for i, p in parents.items() if p in ids and i not in ids]
        if not more:
            break
        ids = [*ids, *more]
    if not ids:
        return
    db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    files = [(part, p.name) for part in _NAMED if (held / part).is_dir() for p in (held / part).iterdir()]
    named = own_sessions.only_of(held / name, db, _OF, ids, _THEN, _HOLDS, sorted({n for _part, n in files}))
    for (project,) in own_sessions.rows(db, "session_v2", "select distinct project_id from session_v2"):
        if re.fullmatch(r"[A-Za-z0-9_-]+", str(project)):
            own_sessions.brought(source, f"data/opencode/snapshot/{project}", folder)
    for part, file in files:
        if file in named:
            own_sessions.brought(source, f"data/opencode/{part}/{file}", folder)


# Brings the project session ``sid``, named by its whole id, from where another project has it.
def _fetch(at: own_sessions.Place, sid: str) -> None:
    mine, found = own_sessions.own(at, _bring), []
    for source in own_sessions.elsewhere(at, mine):
        for db in _databases(source / "data"):
            # (A database that does not say when a session went on last is an earlier OpenCode's.)
            if had := own_sessions.rows(db, "session_v2", "select time_updated from session_v2 where id = ?", (sid,)) \
                    or own_sessions.rows(db, "session_v2", "select 0 from session_v2 where id = ?", (sid,)):
                found.append((had[0][0] if isinstance(had[0][0], (int, float)) else 0, source, db.name))
    if not found:
        return
    # (Of several the one that went on last: the home of when every project's were together keeps what it had.)
    _when, source, name = max(found, key=lambda f: f[0])
    making = at.home / own_sessions.APART / f"{own_sessions.MAKING}{at.name}-{uuid.uuid4().hex}"
    making.mkdir(mode=0o700)
    try:
        _take(source, making, name, [sid])
        there = mine / "data" / "opencode" / name
        if there.is_file() and not there.is_symlink():
            run_database_change.add(making / "data" / "opencode" / name, there)
            own_sessions.remove(making / "data" / "opencode" / name)
        anchored.put_tree(making / "data" / "opencode", mine, "data/opencode")
    finally:
        own_sessions.remove(making)


# Notes session ``sid`` as the last one of the project in ``workspace``.
def ended(at: own_sessions.Place, sid: str) -> None:
    own_sessions.note_last(at, sid, _ID)


# Returns: The session the options ``given`` go on with ("" for a new one), taken out of them.
# Errors: ValueError when there is none, or its sessions cannot be read.
def resumed(at: own_sessions.Place, given: own_sessions.Given) -> str:
    named, last = given.pop("--session"), given.pop("--continue") is not None
    if named and named.lower() != "last":
        if not _ID.fullmatch(named):
            raise ValueError(f"{named!r} is no session's id (\"ses_...\")")
        if not place_of(data(at), named):
            _fetch(at, named)
        if not place_of(data(at), named):
            raise ValueError(f"OpenCode has no session {named} kept")
        return named
    if not last and named is None:
        return ""
    sid = own_sessions.last(at, _ID)
    if sid and not place_of(data(at), sid):
        _fetch(at, sid)
    if not sid or not place_of(data(at), sid):
        raise own_sessions.NoSession("there is no earlier session of OpenCode to go on with")
    return sid


# Returns: The folder session ``sid`` works in, by the database of its data folder ``data``; "" when
#   it has none of that name.
# Errors: ValueError when they cannot be read.
def place_of(data: Path, sid: str) -> str:
    return str((_row(data, "select directory from session_v2 where id = ?", (sid,)) or ("",))[0])


# Returns: The first row ``query`` gives with ``values`` in the databases of its data folder
#   ``data``, read as they are, or None.
# Errors: ValueError when it gives none in those that can be read, and there is one that cannot.
def _row(data: Path, query: str, values: tuple):
    import sqlite3

    unread = ""
    for db in _databases(data):
        try:
            found = run_database.rows(db, "session_v2", query, values)
        except (FileNotFoundError, sqlite3.OperationalError):
            # (Gone, or of an OpenCode that did not have what is asked for yet.)
            continue
        except OSError as exc:
            unread = exc.strerror or str(exc)
            continue
        if found:
            return found[0]
    if unread:
        raise ValueError(f"OpenCode's sessions cannot be read now: {unread}")
    return None


# Returns: What the databases of its data folder ``data`` hold (the one it makes at its first start too), for what a run on a
#   machine brings back.
def databases(data: Path) -> tuple[KeptDatabase, ...]:
    return tuple(KeptDatabase(db, _OF) for db in sorted({*_databases(data), data / "opencode" / "opencode.db"}))


# Returns: Where the databases of its data folder ``data`` are.
def _databases(data: Path) -> list[Path]:
    return [data / "opencode" / name for name in anchored.names_in(data, "opencode")
            if fnmatch.fnmatchcase(name, "opencode*.db")]


# Returns: The session changed last since ``since`` (a time in seconds) in the database of its data
#   folder ``data``, or "": what its terminal left, which prints no events.
# Errors: ValueError when they cannot be read.
def newest_session(data: Path, since: float) -> str:
    row = _row(data, "select id from session_v2 where parent_id is null and time_updated >= ? "
                     "order by time_updated desc limit 1", (int(since * 1000),))
    return str(row[0]) if row and _ID.fullmatch(str(row[0])) else ""


# Returns: The shell words that bring session ``sid``, which works in folder ``place``, to
#   ``workspace``, this run's working copy, before ``program`` goes on with it (its own "move",
#   as its terminal's /move does it); "" when it is there.
def moved(program: str, sid: str, place: str, workspace: Path) -> str:
    if not sid or Path(place).resolve() == Path(workspace).resolve():
        return ""
    return shlex.join([program, "api", "--standalone", "POST", f"/api/session/{sid}/move",
                       "-d", json.dumps({"directory": str(Path(workspace).resolve())})]) \
        + " > /dev/null || exit 66; "


# ---- Its configuration

# Returns: ``doc`` (runner.config's) with what these runs have beyond it: ``workspace`` the
#   project, ``images`` whether a connection makes them (its model's name), ``skill_folders``
#   those of the project.
def configured(doc: dict, workspace: Path, terminal: bool, image_model: str, base: str) -> dict:
    off = {f"-{p}" for p in (*TOOLS_ON, *((QUESTION,) if terminal else ()),
                             *((IMAGES,) if image_model else ()))}
    allowed = {"execute", "skill", *(("question",) if terminal else ()),
               *((IMAGE_ACTION,) if image_model else ())}
    folders = [str(Path(workspace) / s) for s in skill_folders(workspace)]
    out = {**doc, "plugins": [p for p in doc["plugins"] if p not in off],
           "permissions": [r for r in doc["permissions"]
                           if not (r["action"] in allowed and r["effect"] == "deny"
                                   and r["resource"] == "*")],
           **({"skills": [*doc.get("skills", []), *folders]} if folders else {}),
           "snapshots": terminal}
    if image_model:
        name = next(iter(doc["providers"]))
        provider = doc["providers"][name]
        out["providers"] = {name: {**provider, "models": {**provider["models"], image_model: {
            "name": image_model, "type": "image", "package": "@opencode/ai/providers/openai/images",
            "settings": {"baseURL": base},
            "capabilities": {"input": ["text", "image"], "output": ["image"]}}}}}
    return out


# Gives ``doc`` (the project's settings in it) the model that names its sessions, ``bare`` of the run's
#   connection, with ``limits``: as OpenCode reads its small_model setting, its title agent's model.
def small_model(doc: dict, bare: str, limits: dict) -> None:
    name = next(iter(doc["providers"]))
    provider = doc["providers"][name]
    # (The run's own model stays the first: a terminal that is asked before it has read its settings takes
    # that one.)
    models = provider["models"]
    doc["providers"] = {name: {**provider, "models": {
        **models, bare: models.get(bare) or {"name": bare, **({"limit": limits} if limits else {})}}}}
    agents = dict(doc.get("agents") or {})
    agents["title"] = {**(agents.get("title") or {}), "model": f"{name}/{bare}"}
    doc["agents"] = agents


# Returns: The folders of skills the project has (SKILLS), but a link.
def skill_folders(workspace: Path) -> list[str]:
    return [s for s in SKILLS if (Path(workspace) / s).is_dir()
            and not any(p.is_symlink() for p in ((Path(workspace) / s),
                                                 (Path(workspace) / s).parent))]


# Gives ``doc`` the project's settings only these runs give (``own``: project_config.OPENCODE_OWN):
#   its formatters, their commands started as the header says, and what of upstream's is still
#   being made (its flags, how deep sub-agents go), but the settings that are the run's; and a
#   folder for its worktrees in the project (WORKTREES) when it names none.
# Returns: ``said`` (what is not given) without them.
def project_settings(doc: dict, own: dict, said: list[str]) -> list[str]:
    doc.setdefault("worktree", {"directory": WORKTREES})
    if "formatter" in own:
        doc["formatter"] = own["formatter"]
        said = [s for s in said if "'s formatter (" not in s]
    made = own.get("experimental")
    if isinstance(made, dict):
        kept = {k: v for k, v in made.items() if k not in ("policies", "image_generate")}
        doc["experimental"] = kept
        said = [s for s in said if "'s experimental (" not in s]
        said += [f"its experimental {k} (Haskap's setting is the run's)" for k in made
                 if k not in kept]
    return said


# Returns: What Haskap's preload is told of the programs OpenCode itself starts ("programs"):
#   ``confined`` Haskap's shell that confines a line, ``server`` its program that checks one first,
#   ``free`` the folders whose programs are Haskap's or OpenCode's own.
def programs(confined: Path, server: Path, free) -> dict:
    return {"confined": str(confined), "checked": str(server), "free": [str(p) for p in free]}
