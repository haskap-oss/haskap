# adapters/goose_adapter/runner.py
# Purpose: How Haskap starts goose (its project's own pinned release build, unmodified) and
#   reads how it ended. Everything is set through its documented options and variables:
#   headless (`goose run --text`, started as itself), its sessions kept in its home across
#   runs (a "session:" line names a run's; a "resume:" line, "last" or a session's name or id,
#   continues one as `goose run --resume` does, its saved extensions checked first: a program
#   of its own or a remote server Haskap did not give it this run is refused), the platform extensions
#   it turns on by default (developer: its shell and file editor; analyze, apps, the extension
#   manager, the scheduler, summon: its sub-agents, Top Of Mind, and skills: the project's
#   skills), each in its own process, and the built-in ones the task's "extensions:" line adds
#   (computercontroller, memory, autovisualiser, tutorial, todo, chatrecall, code_execution,
#   summarize); none of the person's own extensions or profile. A "recipe:" line runs one of
#   the working copy's recipes (its --recipe, with "param: key=value" lines as its --params),
#   a "system:" line adds to its instructions (--system), and "goose:" lines give its other
#   options (--max-tool-repetitions, --with-extension...). On Linux it runs behind Haskap's
#   relay (adapters/_shared/grant_relay.py), which holds the run's grant, so an MCP server of
#   the person's or a recipe's own (a stdio extension), a project plugin's hook and an editor
#   run in it with no grant to read, each program they start checked as goose's own are (so
#   too as an orchestrator's agent); on Windows it holds the grant itself and such a server is
#   refused. Its terminal entry point opens its interactive chat (`goose session`) for the
#   person (adapters/_shared/terminal.py), with the same lines and controls; with a task or a
#   recipe it starts on that and goes on as a chat (`goose run --interactive`). Approving its own
#   tool calls (GOOSE_MODE auto: Haskap's check is the approval,
#   at the kernel: every program its tree starts is checked by the execve-audit delivery
#   before it runs), its turn limit, its model through its OpenAI or Anthropic provider at
#   Haskap's proxy with the run's grant token (never a key) and its shell Haskap's tool shell,
#   so no command it runs sees that token, telemetry off, no keyring, and its configuration,
#   data and state folders in the run's scratch.
#   Its own runs on Linux keep its configuration, plugins, skills and schedules too (kept.py), and
#   three more entry points give the rest of its command line: ``commands``, a command line in the
#   person's browser in which `goose` is every command of its (configure, plugin, skills, session
#   list and export, recipe, schedule, `goose term`'s @goose), the shell too behind Haskap's
#   relay; ``cron``, one of its scheduled jobs at its time (Haskap starts it); ``serve``, its
#   server (`goose serve`) at an address of this computer's own for an editor or goose's app. A
#   "goose: --container IMAGE" line runs its extensions in a container (container.py).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import secrets
import shlex
from pathlib import Path

from adapters._shared import model_env, own_sessions, passed_on
from adapters._shared.injail import plain_file
from adapters.goose_adapter import container, kept, taken
from harness.entries.contract import LaunchPlan, Outcome, request_bound
from harness.runtime import anchored, file_lock, request_limit

# Haskap's in-jail helpers, and the shell it is given (adapters/_shared/injail/tool_shell.py).
SHARED = Path(__file__).resolve().parent.parent / "_shared" / "injail"
TOOL_SHELL = "tool_shell.py"
# Where, in its scratch, the program starting the tool shell's native form is written (sealed).
CONFINED_SHELL = "confined-shell"
# The variables its providers read the run's grant token from: never a command's.
GRANT_ENV = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")
# Its platform extensions it turns on by default (crates/goose/src/agents/platform_extensions:
# default_enabled), by the names --with-builtin takes.
DEFAULT_BUILTINS = ("developer", "analyze", "apps", "extensionmanager", "scheduler", "summon",
                    "tom", "skills")
# The others the task's "extensions:" line may add: its platform extensions off by default and
# its bundled MCP servers (crates/goose-mcp).
MORE_BUILTINS = ("todo", "chatrecall", "summarize", "code_execution", "computercontroller",
                 "memory", "autovisualiser", "tutorial")
# Its options a "goose:" line may not give: what Haskap sets for the run.
REFUSED = ("--provider", "--model", "--with-streamable-http-extension",
           "--with-remote-extension", "--with-builtin", "--recipe", "--params", "--text", "-t", "--instructions", "-i", "--resume", "-r", "--profile",
           "--no-profile", "--output-format", "--max-turns", "--name", "-n", "--path", "-p",
           "--session-id", "--id", "--interactive", "-s", "--no-session")
# What a "goose:" line may give only where goose runs behind Haskap's relay: programs that
# would otherwise hold the run's grant.
BEHIND_RELAY = ("--with-extension", "--sub-recipe")
# The editors its /edit opens, the first the computer has.
EDITORS = ("nano", "vim", "vi")
# Its sessions (its sessions.db: every run's conversation, as goose keeps them), in its home
# across runs: its data folder ($XDG_DATA_HOME/goose) there; its configuration and state stay
# in the run's scratch.
DATA = "data"
# On Windows goose finds its folders through Windows (the etcetera crate's known folders, not
# $XDG_DATA_HOME), which no environment variable moves; its own GOOSE_PATH_ROOT (crates/goose/
# src/config/paths.rs) names the one folder it keeps config/, data/ and state/ in instead.
WINDOWS_ROOT = "goose-root"
# The port its server listens at in the jail (goose serve's own default), and the variable it takes
# the key its clients give from.
SERVE_PORT = 3284
SERVE_KEY = "GOOSE_SERVER__SECRET_KEY"
# Where, in its scratch, the start of its command line's shell is written (sealed), and what a run
# of its did not give of its configuration.
SHELL_START = "goose-shell"
WITHHELD = "goose-withheld.json"
# And what else its outcome is to say, in sentences.
TOLD = "goose-told.json"


# Returns: Whether this run is on Windows (install.platform_key).
def on_windows() -> bool:
    from harness.entries import install

    return install.platform_key().startswith("windows")


# Returns: Its GOOSE_SHELL: Haskap's tool shell. Where its native form is built
#   (injail/helper_bin.py), a program in its scratch that starts it (goose takes a shell as one
#   path), sealed (``sealed``) so no command can change what the next one starts in; else the
#   script itself, started by its own #! line.
def tool_shell(ctx) -> str:
    from adapters._shared.injail import helper_bin

    if on_windows() or not helper_bin.binary(SHARED / TOOL_SHELL):
        return str(SHARED / TOOL_SHELL)
    from adapters._shared import host_agents

    return str(host_agents.write_confined_shell(ctx.scratch / CONFINED_SHELL))


# Returns: The folders of its scratch bound read-only over themselves (its tool shell's, when
#   tool_shell wrote one).
def sealed(ctx) -> tuple[Path, ...]:
    folder = ctx.scratch / CONFINED_SHELL
    return (folder,) if folder.is_dir() else ()


# Returns: The folder of its home the project's data is kept in, and the run is given to write: its
#   data folder on Linux and the Mac, its whole GOOSE_PATH_ROOT on Windows.
def data_root(ctx) -> Path:
    root, inside = _data()
    return kept.own(own_sessions.place(ctx), root, inside) / root


# Returns: (the name of that folder, the folder in it that is goose's data folder).
def _data() -> tuple[str, str]:
    return (WINDOWS_ROOT, "data") if on_windows() else (DATA, "goose")


# Returns: The sessions database goose keeps in its home (crates/goose/src/session/
#   session_manager.rs: <its data dir>/sessions/sessions.db).
def sessions_db(ctx) -> Path:
    return data_root(ctx) / _data()[1] / kept.SESSIONS


# Returns: The first row ``sql`` gives in its sessions database, read-only (its schema's own columns),
#   or [] when it has none yet. The database is written in its jail, so it is read as data only.
# Errors: ValueError when it is there and cannot be read.
def _sessions(ctx, sql: str, args: tuple = ()) -> list[tuple]:
    import sqlite3

    from harness.runtime import run_database

    try:
        return run_database.rows(sessions_db(ctx), "sessions", sql, args, wait=30)
    except FileNotFoundError:
        return []
    except (OSError, sqlite3.Error) as exc:
        raise ValueError(f"goose's sessions cannot be read: {getattr(exc, 'strerror', None) or exc}") from None


# Returns: (its id, its saved extensions) of the session a "resume:" line names: "last" (its
#   most recent session, as `goose run --resume` alone picks), else a session's name or id (as
#   its --name and --session-id find one).
# Errors: ValueError when it has no such session.
def resumed_session(ctx, which: str) -> tuple[str, list[dict]]:
    import json

    if which.lower() == "last":
        rows = _sessions(ctx, "SELECT id, extension_data FROM sessions WHERE session_type = "
                              "'user' ORDER BY updated_at DESC, id DESC LIMIT 1")
    else:
        def named():
            return _sessions(ctx, "SELECT id, extension_data FROM sessions WHERE id = ? OR name = ?"
                                  " ORDER BY updated_at DESC, id DESC LIMIT 1", (which, which))

        rows = named()
        if not rows:
            # (Another project's: a copy of it.)
            at = own_sessions.place(ctx)
            kept.fetch(at, own_sessions.own_folder(at), "/".join(_data()), which)
            rows = named()
    if not rows:
        if which.lower() == "last":
            raise own_sessions.NoSession("goose has no session to resume")
        raise ValueError(f"goose has no session to resume named {which!r}")
    sid, data = rows[0]
    try:
        saved = (json.loads(data or "{}").get("enabled_extensions.v0") or {}).get(
            "extensions") or []
    except (ValueError, AttributeError, RecursionError):
        raise ValueError(f"goose's session {sid} cannot be read") from None
    return str(sid), [x for x in saved if isinstance(x, dict)]


# Returns: The commands Haskap's own tool server ``name`` is started by, one of which a saved
#   session names: its Python script, or haskap-helper in front of it (the session may have been
#   made before or after that was built); [] for any other name.
def own_commands(name: str) -> list[list[str]]:
    from adapters._shared import ask_tool, web_tool
    from adapters._shared.injail import helper_bin

    owns = {web_tool.NAME: [[str(web_tool.SCRIPT)]],
            ask_tool.NAME: [[str(ask_tool.SCRIPT)], [str(ask_tool.SCRIPT), "--steps"]],
            ask_tool.TEAM: [[str(ask_tool.SCRIPT), "--team"]]}.get(name, [])
    return [c for own in owns for c in ([helper_bin.PYTHON, "-I", *own],
                                        *([b, *own] for b in helper_bin.candidates()))]


# Returns: Its extensions the run gives that the resumed session does not already hold (goose
#   starts the session's own again, and refuses one given twice).
# Errors: ValueError for a remote server this task's mcp: lines do not name (its jail reaches
#   only theirs), or, unless ``relayed`` (it runs behind Haskap's relay), a program of its own
#   other than Haskap's tools, which would hold the run's grant.
def resume_extensions(saved: list[dict], servers: dict, remote: list[str],
                      relayed: bool = False) -> tuple[set, set]:
    names, urls = set(), set()
    for x in saved:
        kind, name = str(x.get("type", "")).lower(), str(x.get("name", ""))
        if kind in ("builtin", "platform", "frontend"):
            continue
        if kind == "stdio":
            ours = servers.get(name)
            if [x.get("cmd"), *(x.get("args") or [])] in own_commands(name):
                if ours is not None:
                    names.add(name)
                continue
            if relayed and name not in servers:
                continue
        elif kind == "inline_python" and relayed:
            continue
        elif kind == "streamable_http" and str(x.get("uri", "")) in remote:
            urls.add(str(x.get("uri")))
            continue
        elif kind == "streamable_http":
            raise ValueError(f"goose's session reaches the MCP server {x.get('uri')}: name it on "
                             "an mcp: line to resume it")
        raise ValueError(f"goose's session holds an extension Haskap did not give it ({name}, "
                         f"{kind}): it is not resumed")
    return names, urls


# Returns: The task's lines its adapter reads (recipe, param, system, extensions) and the rest
#   of its words, its text: ({key: [values]}, text).
def read_task(text: str) -> tuple[dict[str, list[str]], str]:
    import re

    found: dict[str, list[str]] = {}
    words = []
    for line in text.splitlines():
        m = re.match(r"^\s*(recipe|param|system|extensions|goose|mcp|inference|resume|session)"
                     r"\s*:\s*(.*?)\s*$",
                     line,
                     re.IGNORECASE)
        if m:
            found.setdefault(m.group(1).lower(), []).append(m.group(2))
        else:
            words.append(line)
    return found, "\n".join(words).strip()


# Returns: The GGUF file of the local model the person picked (Haskap's own way of running
#   local models: a llama.cpp model it installed), for goose's own local inference.
# Errors: ValueError when the run is not on the local connection or no such model is picked.
def local_model_file(ctx) -> Path:
    if ctx.connection != "local":
        raise ValueError("goose's own local inference runs the person's local model: choose "
                         "the Local connection")
    from harness.local_llm import catalogue, server

    _r, m = server.picked()
    where = catalogue.model_path(m) if m is not None else None
    if where is None or Path(where).suffix.lower() != ".gguf" or not Path(where).is_file():
        raise ValueError("goose's own local inference reads a GGUF model: pick a llama.cpp "
                         "model in Settings, Models (Local)")
    return Path(where)


# Returns: The recipe file the task's recipe: line names, in the working copy.
# Errors: ValueError for one outside it, missing, or, unless ``relayed`` (goose runs behind
#   Haskap's relay), one that starts an MCP server of its own.
def recipe_file(workspace: Path, name: str, relayed: bool = False) -> Path:
    import yaml

    root = Path(workspace).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"{name!r} is not a recipe file of the working copy")
    if relayed:
        return path
    try:
        doc = yaml.safe_load(plain_file.read_text(path, within=root))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"its recipe {name} cannot be read: {exc}") from None
    for ext in (doc or {}).get("extensions") or () if isinstance(doc, dict) else ():
        if isinstance(ext, dict) and str(ext.get("type", "")).lower() in ("stdio", "command"):
            raise ValueError(f"its recipe {name} starts an MCP server of its own "
                             f"({ext.get('name', 'a stdio extension')}), which would hold the "
                             "run's grant: only its built-in and platform extensions are run")
    return path


# Returns: Whether goose runs behind Haskap's relay in this run (adapters/_shared/
#   grant_relay.py): on Linux, its own runs and an orchestrator's agents alike.
def relayed(ctx) -> bool:
    from adapters._shared import grant_relay

    return grant_relay.available()


# Returns: Whether this is one of goose's own runs that keep and read what the person set in it
#   (kept.py): on Linux, not as an orchestrator's agent.
def own(ctx) -> bool:
    return relayed(ctx) and not on_windows() and not ctx.inputs.get("hosted")


# Returns: ``argv`` (goose and its arguments) started behind Haskap's relay where it runs so,
#   with the run's grant held for goose's own requests and ``tools`` (the variables of Haskap's
#   web tools that hold their token) for those tools' servers. ``of``: goose, where ``argv`` is a
#   shell that starts it.
def behind_relay(ctx, argv, tools=(), of: Path | None = None) -> tuple[str, ...]:
    from adapters._shared import grant_relay, web_tool

    if not relayed(ctx):
        return tuple(argv)
    # (An orchestrator may run several of its agents in one jail: each on a port of its own.)
    port = 0 if ctx.inputs.get("hosted") else grant_relay.PORT
    return grant_relay.command(argv, ctx.proxy_port, GRANT_ENV, tools, (web_tool.SCRIPT,), port, of)


def _provider(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    protocol = wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT
    return "anthropic" if protocol == "anthropic_messages" else "openai"


# Returns: ``env`` with what Haskap's tools ``servers`` ({name: its entry}) are started with, none
#   of it a command's.
def with_servers(env: dict, servers: dict) -> dict:
    more = {k: v for s in servers.values() for k, v in s["env"].items()}
    return {**env, **more, "HASKAP_CLIENT_ONLY": ",".join(dict.fromkeys(
        (*env["HASKAP_CLIENT_ONLY"].split(","), *more)))}


# Returns: The id of the Haskap run whose folder ``scratch`` is in ("" for none).
def run_of(scratch: Path) -> str:
    return next((p.name for p in Path(scratch).parents if (p / "host" / "run.json").is_file()),
                "")


# Returns: What its command line's shell starts on: `goose` is the pinned ``program``, `@goose` (and
#   @g) a session of its for this terminal that sees each command typed (goose term init), and
#   ``text``, the task's words, its first request. Its Telegram gateway stays off, as all control
#   of Haskap's agents from a phone does until that is tested (harness.runtime.remote_access).
def shell_start(program: Path, text: str) -> str:
    from harness.runtime import remote_access

    lines = ["# Written by Haskap (adapters/goose_adapter/runner.py).",
             # (Haskap's exec check stops each program for a moment to look at it, which a shell
             # with job control takes for the person's Ctrl-Z and goes on without waiting. bash turns
             # job control off only once it has read this file, so it is said at its prompt.)
             f"PATH={shlex.quote(str(program.parent))}:$PATH", r"PS1='goose \w \$ '",
             'eval "$(goose term init bash)"',
             "haskap_prompt() {", "    set +m", '    [ -z "$haskap_first" ] && return',
             '    local words=$haskap_first; haskap_first=; eval "$words"', "}",
             'PROMPT_COMMAND="haskap_prompt${PROMPT_COMMAND:+; $PROMPT_COMMAND}"']
    if not remote_access.offered():
        lines += ["goose() {", '    case "$1 $2" in', ("        'gateway start'|'gw start'|"
                  "'gateway pair'|'gw pair')"),
                  ("            echo \"goose's gateway is off in Haskap until messaging from a "
                  "phone is tested\" >&2"), "            return 1;;", "    esac",
                  '    command goose "$@"', "}"]
    if text.strip():
        lines.append("haskap_first=" + shlex.quote(f"@goose {shlex.quote(text.strip())}"))
    return "\n".join(["shopt -s expand_aliases", *lines]) + "\n"


# Returns: The program of its ``gateway`` entry point: starts it, and until someone is paired
#   writes goose's pairing code (good for five minutes) in the run's results.
def gateway_script(ctx, program: Path, config: Path) -> str:
    goose, code = shlex.quote(str(program)), shlex.quote(str(ctx.outputs_dir / "pairing-code.md"))
    return "\n".join([
        "# Written by Haskap (adapters/goose_adapter/runner.py).",
        "(sleep 5; while ! grep -q 'state: paired' "
        + shlex.quote(str(config / "goose" / "config.yaml")) + "; do",
        f"    {goose} gateway pair telegram > {code}.new && mv {code}.new {code}; sleep 240; done",
        f" rm -f {code}) &",
        f'exec {goose} gateway start --bot-token "$TELEGRAM_BOT_TOKEN" telegram', ""])


# Returns: The program of its ``serve`` entry point: says how a client reaches it, and starts it.
def serve_script(ctx, program: Path) -> str:
    return "\n".join([
        "# Written by Haskap (adapters/goose_adapter/runner.py).",
        f"at=${{HASKAP_EXPOSED_ADDRESS:-127.0.0.1:{SERVE_PORT}}}",
        "echo \"goose serves the Agent Client Protocol to this computer while this run is open.\"",
        'echo; echo "  Address:  http://$at/acp   (WebSocket: ws://$at/acp)"',
        f'echo "  Key:      ${SERVE_KEY}   (the X-Secret-Key header)"',
        f"echo \"  Folder:   \"{shlex.quote(str(ctx.workspace))}; echo",
        (f"exec {shlex.quote(str(program))} serve --host 127.0.0.1 --port {SERVE_PORT} "
        f"--with-builtin {','.join(DEFAULT_BUILTINS)}"), ""])


class _Runner:

    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        point = ctx.entry_point.id
        chat = point == "terminal"
        if own(ctx):
            mine = data_root(ctx)
            kept.begins(mine.parent, kept.data(mine.parent, mine), run_of(ctx.scratch), str(ctx.workspace))
        if point in ("commands", "cron", "serve", "gateway"):
            return self._rest(ctx, ctx.install_dir / "goose", task)
        if task is None and ctx.entry_point.id != "review" and not chat:
            raise ValueError("goose needs a task")
        program = ctx.install_dir / "goose"
        if ctx.entry_point.id == "review":
            return self._review(ctx, program, task)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        provider = _provider(ctx.model)
        from adapters._shared import scanner

        found, text = read_task(Path(task).read_text(encoding="utf-8")
                                if task is not None else "")
        own_programs = relayed(ctx)
        more = [x.strip() for line in found.get("extensions", []) for x in line.split(",")
                if x.strip()]
        unknown = [x for x in more if x not in MORE_BUILTINS + DEFAULT_BUILTINS]
        if unknown:
            raise ValueError(f"goose has no built-in extension {', '.join(unknown)} "
                             f"({', '.join(MORE_BUILTINS)})")
        builtins = ",".join(dict.fromkeys((*DEFAULT_BUILTINS, *more)))
        options = scanner.task_options(ctx, "goose", (
            *REFUSED, *(() if own_programs else BEHIND_RELAY)))
        # (Its extensions in a container of the image named, on Haskap's own daemon.)
        image, options = container.asked(options)
        recipe: list[str] = []
        if found.get("recipe"):
            recipe = ["--recipe", str(recipe_file(ctx.workspace, found["recipe"][0],
                                                   own_programs))]
            for p in found.get("param", []):
                if "=" not in p:
                    raise ValueError(f"a param: line is key=value, not {p!r}")
                recipe += ["--params", p]
        system = [x for s in found.get("system", []) for x in ("--system", s)]
        # Haskap's web tools (fetch, and search when the run may search) and its question to
        # the person, as stdio extensions of its own (adapters/_shared/web_tool.py and
        # ask_tool.py): each started by goose, its variables in goose's environment (never on
        # a command line), which its tool shell keeps from every command it runs.
        from adapters._shared import ask_tool, web_tool

        servers = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
        # The person's own remote MCP servers ("mcp: https://..." lines), each reached
        # through its one way out at exactly its host (LaunchPlan.hosts).
        remote = [u.strip() for line in found.get("mcp", []) for u in line.split(",")
                  if u.strip()]
        from urllib.parse import urlsplit

        hosts = []
        for url in remote:
            u = urlsplit(url)
            if u.scheme != "https" or not u.hostname or any(c.isspace() for c in url):
                raise ValueError(f"an mcp: line names a server's https address, not {url!r}")
            hosts.append(u.hostname)
        # Its session, kept in its home: a new one (a "session:" line names it, its --name),
        # or the one a "resume:" line names ("last", or a session's name or id), continued
        # headless as `goose run --resume` continues it, its saved extensions checked first.
        session: list[str] = []
        which = (found.get("resume") or [""])[-1].strip()
        given_names: set = set()
        given_urls: set = set()
        if which:
            if recipe:
                raise ValueError("a resume: line continues a session; a recipe starts a new one")
            sid, saved = resumed_session(ctx, which)
            given_names, given_urls = resume_extensions(saved, servers, remote, own_programs)
            session = ["--resume", "--session-id", sid]
        elif found.get("session"):
            name = found["session"][-1].strip()
            if not name or len(name) > 200:
                raise ValueError("a session: line names its session")
            session = ["--name", name]
        haskap_exts = [x for name, s in servers.items() if name not in given_names
                       for x in ("--with-extension",
                                 f"{name}:{s['command']} {' '.join(s['args'])}")]
        remote_exts = [x for url in remote if url not in given_urls
                       for x in ("--with-streamable-http-extension", url)]
        asked = ["--text", text] if text or not recipe else []
        # Its own local inference ("inference: goose", on the Local connection): goose runs the
        # person's picked GGUF model in its own process (its local provider, the model given by
        # its path), read-only, instead of asking Haskap's local server.
        local = [v.strip().lower() for v in found.get("inference", [])]
        if local and local != ["goose"]:
            raise ValueError("an inference: line is goose (its own local inference)")
        model_file = local_model_file(ctx) if local else None
        if model_file is not None:
            provider, bare = "local", str(model_file)
        # Its interactive chat: `goose session`, or with a task or a recipe `goose run
        # --interactive`, which starts on that and goes on as one.
        # (--no-profile leaves out a recipe's own extensions and the MCP servers of the project's
        # plugins, so it is given only where those may not run; the person's own are not here
        # either way: its configuration starts empty in the run's scratch.)
        bare_start = [] if own_programs else ["--no-profile"]
        if chat:
            start = ["run", *asked, "--interactive"] if text or recipe else ["session"]
        else:
            start = ["run", *asked, "--output-format", "json", "--quiet"]
        argv = [str(program), *start, *recipe, *system,
                *session, *bare_start, "--with-builtin", builtins, *haskap_exts,
                *remote_exts, *options, *(("--container", container.NAME) if image else ()),
                # (No limit: a number past any run's, as its own default is 1000.)
                "--max-turns", str(request_bound(ctx) or request_limit.MAX),
                "--provider", provider, "--model", bare]
        # Started as itself, never through a shell: the launch Haskap makes is the one the
        # kernel's exec check trusts, so the task's own words (which may name a command) are
        # never read as a command to check.
        env = with_servers(self.prepare_env(ctx), servers)
        reads: tuple[Path, ...] = ()
        if own(ctx):
            reads, set_up = self._set_up(ctx, remote)
            hosts += set_up
        from adapters._shared import grant_relay, search_env, terminal

        argv = behind_relay(ctx, argv, (search_env.TOKEN_ENV,))
        if chat:
            # Its terminal, opened from the run's page.
            argv = terminal.command(ctx, argv, "goose")
            env.update(TERM="xterm-256color", COLORTERM="truecolor")
            env.pop("NO_COLOR")
            editor = next((e for e in EDITORS if (Path("/usr/bin") / e).exists()), "")
            if editor:
                env["EDITOR"] = editor
        if image:
            argv = container.around(ctx, image, argv, program, env)
            hosts += container.hosts(image)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          container_daemon=bool(image),
                          preview_exclude=(grant_relay.PORT,) if chat else (),
                          ro=(ctx.install_dir, SHARED, web_tool.SCRIPT.parent, *container.reads(image),
                              *((model_file,) if model_file is not None else ()), *reads),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch,
                              data_root(ctx)),
                          kept_databases=(kept.database(sessions_db(ctx)),),
                          sealed=sealed(ctx),
                          hosts=tuple(dict.fromkeys(hosts)))

    # Gives a run what the person set in goose itself (kept.py), and lets it reach the remote MCP
    #   servers ``remote``, this task's, and those an earlier task of theirs named.
    # Returns: (the kept folders it reads, the hosts of the servers of its configuration).
    def _set_up(self, ctx, remote) -> tuple[tuple[Path, ...], list[str]]:
        from urllib.parse import urlsplit

        from harness.entries import homes

        home = homes.home(ctx.entry.id)
        config, reads, _writes = kept.linked(home, ctx.scratch, False)
        urls, said = kept.ready(config, kept.named_servers(home, remote), remote)
        (ctx.scratch / WITHHELD).write_text(json.dumps(said), encoding="utf-8")
        return reads, [h for u in urls if u.startswith("https://") and (h := urlsplit(u).hostname)]

    # Returns: The launch of its command line, of a scheduled job of its, or of its server (the
    #   header).
    def _rest(self, ctx, program: Path, task):
        from adapters._shared import (
            ask_tool,
            grant_relay,
            search_env,
            terminal,
            web_tool,
        )
        from harness.entries import homes

        point = ctx.entry_point.id
        if not own(ctx):
            raise ValueError(f"goose's {point} runs on Linux only")
        home, text = homes.home(ctx.entry.id), Path(task).read_text(encoding="utf-8") \
            if task is not None else ""
        data_root(ctx)
        servers = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
        env = with_servers(self.prepare_env(ctx), servers)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        env.update(GOOSE_PROVIDER=_provider(ctx.model), GOOSE_MODEL=bare,
                   GOOSE_MAX_TURNS=str(request_bound(ctx) or request_limit.MAX))
        if point in ("commands", "gateway"):
            # (Its gateway keeps who is paired there.)
            config, reads, writes = kept.linked(home, ctx.scratch, True)
            hosts: list[str] = []
        else:
            (reads, hosts), writes = self._set_up(ctx, ()), ()
            config = ctx.scratch / "config"
        env["XDG_CONFIG_HOME"] = str(config)
        kept.extensions(config, DEFAULT_BUILTINS, servers)
        start, tokens = ctx.scratch / SHELL_START, (search_env.TOKEN_ENV,)
        image = ""
        start.mkdir(parents=True, exist_ok=True)
        if point == "cron":
            at, told = own_sessions.place(ctx), []
            mine = own_sessions.own_folder(at)
            data, state = kept.data(mine, data_root(ctx)), ctx.scratch / "state" / "goose"
            state.mkdir(parents=True, exist_ok=True)
            anchored.folder(data, "sessions", mode=0o700)
            job = kept.take(at, mine, "/".join(_data()), text, ctx.workspace, told, lambda jobs, files: taken.given(
                ctx.scratch, data, jobs, files, config=config / "goose", state=state,
                agents=ctx.scratch / ".agents", schedule=kept.SCHEDULE))
            env["GOOSE_PATH_ROOT"] = str(ctx.scratch / taken.VIEW)
            (ctx.scratch / TOLD).write_text(json.dumps(told), encoding="utf-8")
            argv = behind_relay(ctx, [str(program), "schedule", "run-now", "--schedule-id", job],
                                tokens)
        elif point == "gateway":
            from harness.entries import accounts

            got = accounts.env_for(ctx.entry.manifest)
            who = [x.strip() for x in got.get("TELEGRAM_ALLOWED_USERS", "").split(",") if x.strip()]
            if not got.get("TELEGRAM_BOT_TOKEN") or not who:
                raise ValueError("goose's gateway needs your Telegram bot and who may message it")
            # (The key never enters the jail: LaunchPlan.keys_outside.)
            env["TELEGRAM_BOT_TOKEN"] = got["TELEGRAM_BOT_TOKEN"]
            hosts.append("api.telegram.org")
            way = f"http://127.0.0.1:{ctx.proxy_port}"
            env.update(HTTPS_PROXY=way, https_proxy=way, NO_PROXY="127.0.0.1,localhost",
                       no_proxy="127.0.0.1,localhost")
            kept.gateway(config, who, ctx.workspace)
            (start / "start.sh").write_text(gateway_script(ctx, program, config), encoding="utf-8")
            argv = behind_relay(ctx, ["/bin/sh", str(start / "start.sh")], tokens, program)
        else:
            env.update(TERM="xterm-256color", COLORTERM="truecolor")
            env.pop("NO_COLOR")
            env.update(terminal.editor(start, Path(env["GOOSE_SHELL"])))
            file = start / "start.sh"
            if point == "serve":
                env[SERVE_KEY] = secrets.token_urlsafe(24)
                env["HASKAP_CLIENT_ONLY"] += f",{SERVE_KEY}"
                file.write_text(serve_script(ctx, program), encoding="utf-8")
                argv = ["/bin/sh", str(file)]
            else:
                # (A "goose: --container IMAGE" line starts it, for the commands typed there.)
                image, text = container.line(text)
                file.write_text(shell_start(program, text), encoding="utf-8")
                argv = ["/bin/bash", "--rcfile", str(file), "-i"]
            argv = terminal.command(ctx, behind_relay(ctx, argv, tokens, program),
                                    "goose's commands" if point == "commands" else "goose serve")
        if image:
            argv = container.around(ctx, image, argv, program, env)
            hosts += container.hosts(image)
        return LaunchPlan(
            container_daemon=bool(image),
            argv=tuple(argv), env=env, chdir=ctx.workspace,
            preview_exclude=(grant_relay.PORT,),
            exposed_port=SERVE_PORT if point == "serve" else 0,
            keys_outside="full" if point == "gateway" else "",
            ro=(ctx.install_dir, SHARED, web_tool.SCRIPT.parent, *container.reads(image), *reads),
            rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch, data_root(ctx), *writes),
            kept_databases=(kept.database(sessions_db(ctx)),),
            sealed=(*sealed(ctx), start), hosts=tuple(dict.fromkeys(hosts)))

    # Returns: Its environment: its folders in the run's scratch, its provider at Haskap's
    #   proxy on the grant, its shell Haskap's tool shell, telemetry and keyring off.
    def prepare_env(self, ctx) -> dict:
        s = ctx.scratch
        for d in ("config", "state", "cache"):
            (s / d).mkdir(parents=True, exist_ok=True)
        data = data_root(ctx)
        data.mkdir(parents=True, exist_ok=True)
        if on_windows():
            # Only its sessions are kept across runs: its configuration and state start empty,
            # as the run's scratch gives them on Linux.

            for d in ("config", "state"):
                file_lock.rmtree(data / d, ignore_errors=True)
        base = model_env.base_url(ctx)
        env = {
            "HOME": str(s), "TMPDIR": str(s), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "XDG_CONFIG_HOME": str(s / "config"),
            # Its data folder (its sessions) in its home, kept across runs.
            "XDG_DATA_HOME": str(data), "XDG_STATE_HOME": str(s / "state"),
            "XDG_CACHE_HOME": str(s / "cache"),
            **({"GOOSE_PATH_ROOT": str(data)} if on_windows() else {}),
            "GOOSE_MODE": "auto", "GOOSE_TELEMETRY_OFF": "1", "GOOSE_DISABLE_KEYRING": "1",
            "GOOSE_CLI_SHOW_THINKING": "false",
            # Its provider at Haskap's proxy, the run's grant token as its key.
            "OPENAI_HOST": base, "OPENAI_API_KEY": ctx.proxy_token,
            # The proxy's own paths (/chat/completions, /responses), without "v1/".
            "OPENAI_BASE_PATH": "chat/completions",
            "ANTHROPIC_HOST": base, "ANTHROPIC_API_KEY": ctx.proxy_token,
            # Its shell (GOOSE_SHELL, documented) is Haskap's tool shell, which starts bash as
            # goose asks with the grant's variables left out: the token is its provider's
            # alone, never a command's.
            "GOOSE_SHELL": tool_shell(ctx),
            "HASKAP_CLIENT_ONLY": ",".join(GRANT_ENV),
        }
        return env

    # Returns: The launch of `goose review` on the working copy's change (the task's "range:"
    #   line, else its uncommitted changes), its words its instructions, its report kept.
    def _review(self, ctx, program, task):
        import re

        from adapters._shared import scanner

        if not (ctx.workspace / ".git").exists():
            raise ValueError("goose review reads the working copy's git repository: it has none")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        m = re.search(r"^\s*range:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
        words = "\n".join(line for line in text.splitlines()
                          if not re.match(r"^\s*(range|goose)\s*:", line, re.IGNORECASE)).strip()
        options = scanner.task_options(ctx, "goose", ("--provider", "--model",
                                                      "--override-model", "--prompt"))
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        inner = [str(program), "review", *([m.group(1)] if m else []),
                 "--provider", _provider(ctx.model), "--model", bare,
                 *(["--instructions", words] if words else []), *options]
        argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_REVIEW"', "sh",
                *behind_relay(ctx, inner)]
        plan = self.prepare_env(ctx)
        env = {**plan, "HASKAP_REVIEW": str(ctx.outputs_dir / "review.md")}
        reads, hosts = self._set_up(ctx, ()) if own(ctx) else ((), [])
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace, container_daemon=False,
                          ro=(ctx.install_dir, SHARED, ctx.workspace, *reads),
                          rw=(ctx.outputs_dir, ctx.scratch, data_root(ctx)),
                          kept_databases=(kept.database(sessions_db(ctx)),),
                          sealed=sealed(ctx), hosts=tuple(dict.fromkeys(hosts)))

    # However it ended: no key of its command line stays in what its runs share, should one have replaced the link there.
    def ended(self, ctx):
        if own(ctx):
            from harness.entries import homes

            kept.forget_keys(homes.home(ctx.entry.id))

    # What it left for the person's other projects (harness.entries.run puts it in the outcome).
    def passed_on(self, ctx) -> str:
        return passed_on.said(own_sessions.place(ctx))

    # However its program ended: what it kept for the next run (harness.entries.contract).
    def keep(self, ctx) -> str:
        said, point = "", ctx.entry_point.id
        at = own_sessions.place(ctx)
        if point == "cron" and own(ctx):
            mine = own_sessions.own_folder(at)
            said += kept.gave_back(mine, kept.data(mine, data_root(ctx)), ctx.scratch)
        kept.ended(at, own_sessions.own_folder(at), "/".join(_data()))
        if own(ctx):
            mine = data_root(ctx)
            new = kept.noted(mine.parent, kept.data(mine.parent, mine), run_of(ctx.scratch),
                             str(ctx.workspace))
            made = [j for j, n in new.items() if n.get("from") == run_of(ctx.scratch) != ""]
            if made and point != "cron":
                said += (" Its scheduled jobs made here are kept, and Haskap starts them at their "
                         f"times: {', '.join(made)}.")
            changed = [j for j, n in new.items()
                       if run_of(ctx.scratch) in ((n.get("changed") or {}).get("runs") or ()) and run_of(ctx.scratch)]
            if changed:
                said += (" Scheduled jobs made earlier were changed meanwhile, so Haskap starts them only once you read "
                         f"what they say now and turn them on, on goose's page: {', '.join(changed)}.")
            left, told = (_list(ctx.scratch / name) for name in (WITHHELD, TOLD))
            said += "".join(f" {x}" for x in told)
            if left:
                said += f" Not started: {'; '.join(str(x) for x in left)}."
        if point not in ("review", "commands", "serve", "gateway"):
            # Its session of this run (in the working copy it ran in), for a later
            # "resume:" line.
            try:
                rows = _sessions(ctx, "SELECT id, name FROM sessions WHERE working_dir = ? "
                                      "ORDER BY updated_at DESC, id DESC LIMIT 1",
                                 (str(ctx.workspace),))
            except ValueError:
                rows = []
            if rows:
                said += (f" Its session {rows[0][0]} ({rows[0][1]}) is kept: a task's "
                        f'"resume: {rows[0][0]}" line continues it.')
        return said.strip()

    def interpret(self, ctx, returncode, outputs, problems):
        point = ctx.entry_point.id
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs, detail={
                "terminal": "goose's chat was closed.",
                "commands": "goose's command line was closed.",
                "serve": "goose's server was closed.",
                "cron": "goose's scheduled job ran.",
                "gateway": "goose's gateway stopped.",
            }.get(point, "goose finished its task."))
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"goose exited with status {returncode}.")


# Returns: The list in the file ``path`` of a run's scratch, [] for none.
def _list(path: Path) -> list:
    try:
        got = json.loads(anchored.read_bytes(path.parent, path.name) or b"[]")
    except (OSError, ValueError, RecursionError):
        return []
    return got if isinstance(got, list) else []


# Returns: What its home holds, for its Setup (harness.entries.setup): its scheduled jobs.
def home_listing(home: Path) -> dict:
    return {"schedules": home_jobs(home)}


# Returns: Its scheduled jobs, for its Setup's list and Haskap's clock (harness.entries.schedules).
def home_jobs(home: Path) -> list[dict]:
    return kept.all_jobs(home, f"{DATA}/goose")


# Turns one of its scheduled jobs off or on (harness.entries.schedules.turn_job).
def home_turn_job(home: Path, job_id: str, on: bool, seen: str = "") -> str:
    return kept.turn_one(home, f"{DATA}/goose", job_id, on, seen)


RUNNER = _Runner()
