# adapters/jcode_adapter/runner.py
# Purpose: How Haskap starts jcode (1jehuang/jcode's own pinned release build, unmodified) as a
#   catalog entry, and reads how it ended. Everything is set through its documented options,
#   variables and configuration (docs/WRAPPERS.md, crates/jcode-config-types in
#   catalog_upstream/jcode):
#   * `jcode run --ndjson <task>`, headless, its events kept in its scratch; an "effort:" line
#     its --effort, "video:" lines its --video (files of the working copy or the Library);
#   * a folder of its own for the run (JCODE_HOME, in its scratch: nothing of the person's), with
#     its project's sessions and what it remembers, kept across runs in the home Haskap has for it
#     (own_runs.py), linked there.
#     A "resume:" line ("last" or a session's id) continues a kept session in this run's working
#     copy, on this run's model (``resumed``);
#   * its model at Haskap's proxy through a provider profile of its own ([providers.haskap],
#     OpenAI-compatible, the run's grant token as its key from GRANT_ENV), with no other
#     provider signed in and none to fail over to: on a provider that speaks Chat Completions
#     the proxy forwards it, on every other connection it is translated;
#   * its swarm: agents it starts itself for parts of the task, all in one more process (its
#     server, which ends with the run), each on the run's model and grant;
#   * its web search and page reading are Haskap's (adapters/_shared/web_tool.py), beside its
#     question to the person (ask_tool.py), as MCP servers of its own; the tools in TOOLS_OFF are
#     off, each for the reason beside it;
#   * its browser tool on the browser Haskap runs for the run, behind its relay, in place of the
#     extension in the person's own browser it drives upstream (``write_browser``); with a
#     "browser: mine" line (or "browser: mine firefox"), in the person's own, through the bridge
#     they set up there, each change asked of them (sender.py);
#   * its mail and calendar tools, when the person connected their Google account on its page: a
#     program of Haskap's starts it (``google_way``) and stands in for Google's two addresses in its
#     jail, each request done outside it (google_account.py), so the sign-in is never in it;
#   * the project's own MCP servers (.jcode/mcp.json, .mcp.json, .claude/mcp.json), each started
#     through Haskap's checked server: it reads Haskap's copy of each file in place of the file
#     (LaunchPlan.swapped). "mcp:" lines name the person's remote servers, each reached through
#     the run's one way out at exactly its host;
#   * its shell (`bash`, by name) Haskap's confined shell (``write_shell``) and its `git` the
#     system's through the same, so no command it runs holds the grant or can read it from its
#     process. Every program its tree starts is checked at the kernel before it runs (execve-audit):
#     its own pre_tool hook lets a call through when the hook fails, so it is not what Haskap relies
#     on;
#   * the wake-ups it sets itself (its schedule tool) kept by Haskap and fired at their time, each as
#     a run of its entry point ``wake``, on the project it was set in (wakes.py);
#   * its report to its maintainer (maintainer_feedback) sent by Haskap, once the person said yes to
#     exactly what it says (feedback.py), and on a Mac its work in the person's own apps
#     (macos_computer_use), done by Haskap once they said yes (mac_computer.py): ``asking_tools``;
#   * jcode on jcode itself: its entry point ``selfdev`` in a copy of its own source, or a project
#     that is a checkout of it, with what it builds with (selfdev.py), and the person's own build in
#     place of the pinned one once they chose it;
#   * its own terminal screen (the entry point ``terminal``: `jcode`, its client and its server),
#     which the person sees and types in from the run's page (adapters/_shared/terminal.py), with
#     everything above the same in it; the task's words are its first message. There it hears the
#     person and speaks to them too (voice.py: /voice, /jarvis, a "jarvis:" line), and what the screen
#     holds for that stays with it alone (fenced.py);
#   * its telemetry, update checks and transcript sharing off.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import secrets
import shlex
import stat
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from adapters._shared import model_env, own_sessions, passed_on
from adapters.jcode_adapter import own_runs
from harness.entries.contract import LaunchPlan, Outcome

SHARED = Path(__file__).resolve().parent.parent / "_shared" / "injail"
SHIM = Path(__file__).resolve().parent / "shim"
# Its events (one JSON object a line), kept in its scratch for ``interpret``.
EVENTS = "jcode-events.jsonl"
HOME_DIR = own_runs.HOME_DIR
# Haskap's programs for the run in its scratch, read-only to it: its shell, its git, the checked
# server and the copies of the project's MCP files.
TOOLS_DIR = "jcode-tools"
PROFILE = "haskap"
# The variable that holds the run's grant token, read by it alone.
GRANT_ENV = "HASKAP_JCODE_GRANT"
# The variable it hands a command to its shell in.
DETACHED = "JCODE_RELOAD_DETACH_COMMAND"
# The entry point its own screen opens in, and the port its way to Google stands on there: Haskap's
# own, no page of the run's.
SCREEN = "terminal"
WAY_PORT = 7682
# The port the services of its voice stand on there (shim/haskap_jcode_door.mjs).
DOOR_PORT = 7683
# The key of the folder its run keeps its wake-ups in (wakes.begin), in TOOLS_DIR.
QUEUE_KEY = "queue"
# How a cycle of its ambient mode went (settle), in TOOLS_DIR.
CYCLE = "cycle.json"
# The version of the person's own build a run uses (selfdev.chosen), in TOOLS_DIR.
OWN_BUILD = "own-build"
# The key of the folder its run is given what it remembers in (own_runs.begin), in TOOLS_DIR.
MEMORY_KEY = "memory"
# Its own tools that are off:
TOOLS_OFF = (
    # Haskap's search and page reading take their place.
    "websearch", "webfetch",
    # On in a run on jcode itself, where they build a copy of it (selfdev.py).
    "selfdev", "desktop_selfdev",
    # Sends to jcode's maintainer without asking: asking_tools has it in its place.
    "maintainer_feedback",
    # Works the person's own Mac, which its jail cannot: asking_tools has it in its place there.
    "macos_computer_use",
)
# The tools a run on jcode itself (selfdev.kind_of) has of those.
SELFDEV_TOOLS = {"cli": ("selfdev",), "desktop": ("desktop_selfdev",)}
# What marks a session as one on jcode itself.
SELFDEV = {"is_canary": True, "testing_build": "self-dev"}
# Its tools on the person's Google account, off until they connect it (google_account.services).
ON_GOOGLE = ("gmail", "calendar")
# The browsers its bridge works in (crates/jcode-base/src/browser.rs, BrowserKind).
BROWSERS = ("firefox", "chrome", "chromium", "edge", "brave", "safari")
# The project's files that name MCP servers, in the order it reads them (each over the last).
PROJECT_MCP = (Path(".jcode") / "mcp.json", Path(".mcp.json"), Path(".claude") / "mcp.json")
_LINE = re.compile(r"^\s*(resume|effort|video|mcp|browser|jarvis)\s*:\s*(.*?)\s*$", re.IGNORECASE)
_SESSION = re.compile(r"^session_[A-Za-z0-9_-]{1,200}$")
_EFFORT = re.compile(r"^[A-Za-z]{1,20}$")


# Returns: The task's lines this adapter reads (resume, effort, video, mcp, browser, jarvis) and the rest
#   of its words: ({key: [values]}, text).
def read_task(text: str) -> tuple[dict[str, list[str]], str]:
    found: dict[str, list[str]] = {}
    words = []
    for line in text.splitlines():
        m = _LINE.match(line)
        if m and m.group(2):
            found.setdefault(m.group(1).lower(), []).append(m.group(2))
        else:
            words.append(line)
    return found, "\n".join(words).strip()


def _bare(ctx) -> str:
    return ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model


# Returns: The folder of its home with what it keeps for every project: its wake-ups, the person's own
#   build of it, and what it remembers of the person.
def kept_root(ctx) -> Path:
    from harness.entries import homes

    return homes.home(ctx.entry.id) / HOME_DIR


# Returns: The folder of the sessions of the run's project.
def sessions(ctx) -> Path:
    return own_runs.own(own_sessions.place(ctx)) / own_runs.SESSIONS


# What keeps it from sending statistics, holding the computer awake or reading another agent's servers.
QUIET_ENV = {"JCODE_NO_TELEMETRY": "1", "DO_NOT_TRACK": "1", "JCODE_DISABLE_CLAUDE_MCP": "1",
             "JCODE_DISABLE_POWER_INHIBIT": "1"}


# Returns: Its config.toml for the run; ``given``: which of its tools that are off otherwise it is
#   given (on the person's Google account, on jcode itself); ``speech``: the model and the voice of
#   the person's speech service, or None.
def config(ctx, given: tuple[str, ...] = (), speech: tuple[str, str] | None = None) -> str:
    from adapters._shared.injail.project_config import toml_string
    from adapters.jcode_adapter import voice

    text = config_text(model_env.base_url(ctx), _bare(ctx),
                       tuple(t for t in (*TOOLS_OFF, *ON_GOOGLE) if t not in given),
                       model_env.context_window(ctx))
    if speech is None:
        return text
    return text + "\n".join([
        "[jarvis.speech]", f'endpoint = "http://127.0.0.1:{DOOR_PORT}/speech"',
        f"model = {toml_string(speech[0])}", f"voice = {toml_string(speech[1])}",
        f'api_key_env = "{voice.WORD_ENV}"']) + "\n"


# Returns: The config.toml of a jcode on the model ``model`` at ``base_url`` (its key in GRANT_ENV),
#   without its tools ``off``.
def config_text(base_url: str, model: str, off: tuple[str, ...], context=None) -> str:
    from adapters._shared.injail.project_config import toml_list, toml_string

    return "\n".join([
        "# Written by Haskap for this run (adapters/jcode_adapter/runner.py).",
        "[features]",
        "check_updates = false",
        "[tools]",
        # Each MCP tool in its tool list as any other: it need not look for Haskap's first.
        'mcp_tools = "eager"',
        f"disabled = {toml_list(off)}",
        "[provider]",
        f"default_provider = {toml_string(PROFILE)}",
        f"default_model = {toml_string(model)}",
        'cross_provider_failover = "manual"',
        "[companion]",
        "autostart = false",
        "[power]",
        "prevent_sleep_while_streaming = false",
        f"[providers.{PROFILE}]",
        'type = "openai-compatible"',
        f"base_url = {toml_string(base_url)}",
        'auth = "bearer"',
        f"api_key_env = {toml_string(GRANT_ENV)}",
        "requires_api_key = true",
        "model_catalog = false",
        f"default_model = {toml_string(model)}",
        f"[[providers.{PROFILE}.models]]",
        f"id = {toml_string(model)}",
        *([f"context_window = {int(context)}"] if context else []),
    ]) + "\n"


# Returns: The `bash` its PATH starts (``folder``/bash): Haskap's confined shell. jcode hands most
#   commands to `bash -lc` in a variable (DETACHED) that a fixed line runs with eval
#   (crates/jcode-app-core/src/tool/bash.rs, build_detached_shell_wrapper), where the kernel's
#   check would see each program by itself and never the line it is part of (a download fed to
#   a shell). So such a command is given to the confined shell as its own line, and what that
#   fixed line does after it (its last line of output, its exit status) is done here.
def write_shell(folder: Path) -> Path:
    from adapters._shared import host_agents
    from adapters._shared.injail import helper_bin

    confined = helper_bin.command(SHARED / "tool_shell.py")
    return host_agents.safe_write_program(Path(folder) / "bash", "\n".join([
        "#!/bin/sh",
        "# Written by Haskap (adapters/jcode_adapter/runner.py): each command jcode runs, in a",
        "# Landlock domain of its own and without the grant (injail/tool_shell.py).",
        f'if [ "$1" = -lc ] && [ -n "${DETACHED}" ]; then',
        f"  line=${DETACHED}",
        f"  unset {DETACHED}",
        f'  {confined} -lc "$line"',
        "  status=$?",
        r"""  printf '\n--- Command finished with exit code: %s ---\n' "$status" """.rstrip(),
        '  exit "$status"',
        "fi",
        "# (What it is given is bash's: a script's name too, as `#!/usr/bin/env bash` gives it.)",
        f'exec {confined} /bin/bash "$@"']) + "\n")


# Returns: The pinned Node of its installation, which runs Haskap's programs for it.
def node(install_dir: Path) -> str:
    return str(Path(install_dir) / "node" / "bin" / "node")


# Writes the folder ``home``/browser its browser tool looks in: the `browser` command it runs
# for each action, which works on the browser Haskap runs for the run (shim/
# haskap_jcode_browser.mjs, on the pinned Node and Browser Agent Bridge's own pinned scripts), or,
# with ``mine``, asks Haskap for it in the person's own; set up as far as jcode asks
# (crates/jcode-base/src/browser.rs, is_setup_complete).
# Returns: The folder, which the run may never change: jcode starts that command itself.
def write_browser(home: Path, install_dir: Path, mine: bool = False) -> Path:
    from adapters._shared import host_agents

    folder, installed = Path(home) / "browser", Path(install_dir)
    said = "# Written by Haskap (adapters/jcode_adapter/runner.py)."
    host_agents.safe_write_program(folder / "browser", "\n".join([
        "#!/bin/sh", said,
        f"unset {GRANT_ENV}",
        f"export HASKAP_BRIDGE_DIR={shlex.quote(str(installed / 'bridge'))}",
        *(["export HASKAP_BROWSER_MINE=1"] if mine else []),
        f'exec {shlex.join([node(installed), str(SHIM / "haskap_jcode_browser.mjs")])} "$@"',
    ]) + "\n")
    # (Upstream's program between its command and its extension: here part of the command.)
    host_agents.safe_write_program(folder / "firefox-agent-bridge-host",
                                   f"#!/bin/sh\n{said}\nexit 0\n")
    (folder / ".setup-complete").write_text("Haskap\n", encoding="utf-8")
    return folder


# Returns: What starts jcode with the person's connected services answered by Haskap, before its own
#   command.
def way_starter(install_dir: Path) -> list[str]:
    return [node(install_dir), str(SHIM / "haskap_jcode_way.mjs"), "--"]


# Makes what jcode needs for the person's Google account in ``home`` (its token file, without the
# token) and ``tools`` (certificates for Google's two addresses, for this run alone).
# Returns: (what starts jcode with them before its own command, the variables that takes).
def google_way(home: Path, tools: Path, install_dir: Path) -> tuple[list[str], dict[str, str]]:
    from adapters.jcode_adapter import google_account
    from harness.entries import intercept

    (Path(home) / "google_oauth.json").write_text(google_account.placeholder(), encoding="utf-8")
    certs = Path(tools) / "google"
    intercept.certificates(certs, google_account.HOSTS)
    return way_starter(install_dir), {"HASKAP_JCODE_CERTS": str(certs)}


# Returns: {name: the MCP server} of its tools that ask the person first (maintainer_feedback, and on
#   a Mac macos_computer_use), for a run that can ask them.
def asking_tools(ctx) -> dict[str, dict]:
    from adapters._shared import ask_tool
    from adapters.jcode_adapter import mac_computer
    from harness.entries import ask_person

    if not ctx.asks:
        return {}
    return {"jcode": {"command": node(ctx.install_dir),
                      "args": [str(SHIM / "haskap_jcode_tools.mjs"),
                               *(["mac"] if mac_computer.offered(ctx) else [])],
                      "env": {ask_person.SOCKET_ENV: ask_person.SOCKET_INSIDE},
                      "tool_timeout_s": ask_tool.tool_timeout_s()}}


# Returns: (whether the task's browser: lines ask for the person's own browser, its name: "" for
#   whichever they connected).
# Errors: ValueError for a line that says neither "mine" nor one of BROWSERS after it.
def own_browser(lines: list[str]) -> tuple[bool, str]:
    if not lines:
        return False, ""
    words = lines[-1].lower().split()
    if words[0] != "mine" or len(words) > 2 or (words[1:] and words[1] not in BROWSERS):
        raise ValueError('a browser: line says "mine" (your own browser, once connected), or '
                         f'"mine" and one of {", ".join(BROWSERS)}')
    return True, words[1] if words[1:] else ""


# Returns: ({name: its entry} of the person's remote MCP servers the task's mcp: lines name,
#   their hosts).
# Errors: ValueError for a line that is not a server's https address.
def remote_servers(lines: list[str]) -> tuple[dict, tuple[str, ...]]:
    from urllib.parse import urlsplit

    servers, hosts = {}, []
    for url in (u.strip() for line in lines for u in line.split(",") if u.strip()):
        u = urlsplit(url)
        if u.scheme != "https" or not u.hostname or any(c.isspace() for c in url):
            raise ValueError(f"an mcp: line names a server's https address, not {url!r}")
        name = re.sub(r"[^a-z0-9]+", "-", u.hostname.lower()).strip("-")
        servers[name if name not in servers else f"{name}-{len(servers) + 1}"] = \
            {"type": "http", "url": url}
        hosts.append(u.hostname)
    return servers, tuple(dict.fromkeys(hosts))


# Returns: ({each of the project's files in ``workspace`` that names MCP servers: Haskap's copy
#   of it}, what is not given, each said): each server it starts through ``server`` (Haskap's
#   checked server); one named as one of ``own``, or that Haskap cannot give, left out. A file
#   it could not read is given empty, as jcode itself passes over one.
def project_servers(workspace: Path, server: Path, risk_socket: str, own
                    ) -> tuple[dict[Path, dict], list[str]]:
    from adapters._shared.injail import plain_file, project_config

    copies: dict[Path, dict] = {}
    said: list[str] = []
    for rel in PROJECT_MCP:
        path = Path(workspace) / rel
        if path.is_symlink():
            raise ValueError(f"the project's {rel.as_posix()} is a link, which Haskap does not "
                             "follow: make it a file")
        if not path.is_file():
            continue
        if plain_file.leads_out(path, workspace):
            # (Refused, not left out: jcode itself would start what it finds there unchecked.)
            raise ValueError(f"the project's {rel.parts[0]} is a link that leads out of the project, "
                             f"which Haskap does not follow: make it a folder, or take its {rel.name} "
                             "away")
        try:
            doc = json.loads(plain_file.read_text(path, within=workspace))
        except (OSError, ValueError):
            doc = None
        servers = doc.get("mcpServers", doc.get("servers")) if isinstance(doc, dict) else None
        out = {}
        for name, cfg in servers.items() if isinstance(servers, dict) else ():
            if name in own:
                said.append(f"its MCP server {name} (named as one of Haskap's own)")
                continue
            wrapped, why = project_config.wrap(cfg, server, risk_socket, GRANT_ENV)
            if wrapped is None:
                said.append(f"its MCP server {name} ({why})")
            else:
                out[name] = wrapped
        copies[path] = {"mcpServers": out}
    return copies, said


# Returns: The id of the kept session a "resume:" line names, made ready for this run: its
#   working folder this run's copy (the one it was in is gone) and its model this run's, with
#   ``more`` of what jcode keeps of a session.
# Errors: ValueError when it keeps no such session, or cannot be read.
def resumed(ctx, which: str, more: dict | None = None) -> str:
    folder = sessions(ctx)
    if which.lower() == "last":
        # (An agent of its swarm has a parent: the last session is one a run started.)
        found = sorted(((p.lstat().st_mtime, p) for p in folder.glob("session_*.json")),
                       reverse=True)
        sid = next((p.stem for _t, p in found
                    if (d := _session(p)) and not d.get("parent_id")
                    # (One of its ambient mode's is marked so: no session of the person's.)
                    and not d.get("is_debug")), "")
    else:
        sid = which if _SESSION.match(which) else ""
    path = folder / f"{sid}.json"
    if not sid or not own_runs.fetch(own_sessions.place(ctx), sid):
        if which.lower() == "last":
            raise own_sessions.NoSession("jcode has no session of this project to resume")
        raise ValueError(f"jcode has no session to resume named {which!r}")
    doc = _session(path)
    if doc is None:
        raise ValueError(f"jcode's session {sid} cannot be read")
    now = {"working_dir": str(ctx.workspace), "model": _bare(ctx), "provider_key": PROFILE,
           **(more or {})}
    _replace(path, json.dumps({**doc, **now}))
    # What it had not yet written into the session's file when it was stopped.
    journal = folder / f"{sid}.journal.jsonl"
    old = _read(journal)
    if old is not None:
        lines = []
        for line in old.splitlines():
            try:
                x = json.loads(line)
            except ValueError:
                continue
            if isinstance(x, dict) and isinstance(x.get("meta"), dict):
                x["meta"].update(now)
            lines.append(json.dumps(x))
        _replace(journal, "".join(x + "\n" for x in lines))
    return sid


# Returns: The id of a new session with ``more`` of what jcode keeps of one: for a run on jcode
#   itself, as jcode gives its selfdev tool whole only to a session marked for it (`jcode self-dev`,
#   src/cli/selfdev.rs), and for its screen to begin with.
def new_session(ctx, more: dict) -> str:
    now, itself = datetime.now(UTC).isoformat(), bool(more.get("is_canary"))
    sid = f"session_{'selfdev' if itself else 'haskap'}_{int(time.time() * 1000)}_" \
          f"{secrets.token_hex(8)}"
    _replace(sessions(ctx) / f"{sid}.json", json.dumps({
        "id": sid, "parent_id": None, "title": "Self-development session" if itself else None,
        "created_at": now, "updated_at": now, "messages": [], "working_dir": str(ctx.workspace),
        "model": _bare(ctx), "provider_key": PROFILE, **more}))
    return sid


# Returns: The id of the kept session the person last used in this run's working copy, "" for none.
def last_here(ctx) -> str:
    found = sorted(((p.lstat().st_mtime, p) for p in sessions(ctx).glob("session_*.json")),
                   reverse=True)
    return next((p.stem for _t, p in found if (d := _session(p)) and not d.get("parent_id")
                 and d.get("working_dir") == str(ctx.workspace)), "")


# Returns: The program ``folder``/editor its screen opens a file in: this computer's own editor, without
#   the run's grant, as any program it starts; None when there is none.
def write_editor(folder: Path) -> Path | None:
    from adapters._shared import host_agents
    from adapters._shared.injail import helper_bin
    from adapters.goose_adapter.runner import EDITORS

    found = next((e for e in EDITORS if (Path("/usr/bin") / e).exists()), "")
    if not found:
        return None
    return host_agents.safe_write_program(Path(folder) / "editor", "\n".join([
        "#!/bin/sh", "# Written by Haskap (adapters/jcode_adapter/runner.py).",
        f'exec {helper_bin.command(SHARED / "tool_shell.py")} /usr/bin/{found} "$@"']) + "\n")


# Returns: The text of a file its jail wrote, or None: never through a link, which could lead to
#   a file of the person's.
def _read(path: Path) -> str | None:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    except OSError:
        return None
    with open(fd, encoding="utf-8", errors="replace") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return None
        return f.read()


# Puts ``text`` in the place of the file ``path``, as a new file (a link there is replaced, not
# followed).
def _replace(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".haskap-")
    with open(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# Returns: One session's file as an object, or None (written in its jail, so read as data only).
def _session(path: Path) -> dict | None:
    try:
        doc = json.loads(_read(path) or "")
    except (ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) else None


# Returns: The folders a file of the person's may be in: the working copy and, when it is given, their
#   Library.
def roots_of(ctx) -> tuple[Path, ...]:
    return (Path(ctx.workspace).resolve(),
            *(Path(p).resolve() for p in (ctx.inputs.get("library"),) if p is not None))


# Returns: The files its "video:" lines name.
# Errors: ValueError for one that is not a file of the working copy or the Library.
def videos(ctx, lines: list[str]) -> list[str]:
    roots = roots_of(ctx)
    out = []
    for name in lines:
        path = (roots[0] / name).resolve()
        if not path.is_file() or not any(path == r or path.is_relative_to(r) for r in roots):
            raise ValueError(f"{name!r} is not a file of the working copy or the Library")
        out.append(str(path))
    return out


# Returns: What is not given of the project's own MCP servers (the list ``prepare`` wrote), as a
#   sentence for the outcome; "" for nothing.
def withheld_said(scratch: Path) -> str:
    try:
        said = json.loads((Path(scratch) / TOOLS_DIR / "withheld.json").read_text("utf-8"))
    except (OSError, ValueError):
        return ""
    return (" Of the project's own MCP servers, not given: " + "; ".join(said) + ".") \
        if said else ""


# Returns: Which build of jcode the run used when it was the person's own, as a sentence for the
#   outcome; "" for the pinned one.
def build_said(scratch: Path) -> str:
    try:
        version = (Path(scratch) / TOOLS_DIR / OWN_BUILD).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return f" It ran on your own build of jcode ({version}); forget it on jcode's Setup to go back."


class _Runner:

    # Returns: The LaunchPlan: its program in a folder of its own, its events written to its
    #   scratch.
    # Errors: ValueError when it is not installed as pinned, has no task, or a line of the task
    #   cannot be followed.
    def prepare(self, ctx):
        from adapters._shared import ask_tool, web_tool
        from adapters._shared.injail import confine, project_config
        from adapters.claude_code_adapter import runner as claude
        from adapters.jcode_adapter import (
            ambient,
            fenced,
            google_account,
            person_browser,
            replies,
            selfdev,
            voice,
            wakes,
        )
        from adapters.roo_cli_adapter import runner as roo
        from harness.entries import install
        from harness.runtime import browser_relay

        task, screen = ctx.inputs.get("task"), ctx.entry_point.id == SCREEN
        cycle = ctx.entry_point.id == ambient.POINT
        if task is None and not screen and not cycle:
            raise ValueError("jcode needs a task")
        words = Path(task).read_text(encoding="utf-8") if task is not None else ""
        job = None
        kept = kept_root(ctx)
        own_build = selfdev.chosen(kept)
        program = own_build["program"] if own_build else install.program(ctx.entry,
                                                                         ctx.install_dir)
        if ctx.entry_point.id == "wake":
            jid, words = wakes.read_task(words)
            cycle = jid.startswith(ambient.PREFIX)
            job = None if cycle else wakes.take(kept, jid)
        found, text = read_task(words)
        if job is not None and not (job["again"] and text):
            text = wakes.message(job["item"], ctx.workspace)
        if not text and not screen and not cycle:
            raise ValueError("jcode needs a task")
        effort = (found.get("effort") or [""])[-1]
        if effort and not _EFFORT.match(effort):
            raise ValueError("an effort: line names one level, such as high")
        remote, hosts = remote_servers(found.get("mcp", []))

        home = ctx.scratch / HOME_DIR
        home.mkdir(parents=True, exist_ok=True)
        talks = sessions(ctx)
        queue = wakes.begin(kept, ctx.scratch, cycle)
        if cycle:
            ambient.begin(kept, ctx.scratch, queue, text, ctx.entry_point.id == ambient.POINT)
        memory = own_runs.begin(own_sessions.place(ctx), ctx.scratch)
        for name, folder in (("sessions", talks), ("memory", memory), (wakes.FOLDER, queue)):
            (home / name).unlink(missing_ok=True)
            (home / name).symlink_to(folder, target_is_directory=True)
        which = wakes.session_of(talks.parent, job) if job is not None \
            else (found.get("resume") or [""])[-1]
        itself = selfdev.kind_of(ctx)
        if ctx.entry_point.id == "selfdev":
            selfdev.lay_out(ctx)
        marked, clips = itself == "cli", videos(ctx, found.get("video", []))
        # (Its screen takes what it starts with from its session.)
        more = {**(SELFDEV if marked else {}),
                **({"reasoning_effort": effort} if screen and effort else {})}
        sid = resumed(ctx, which, more) if which \
            else new_session(ctx, more) if more or (screen and (text or clips)) else ""
        session = ["--resume", sid] if sid else []
        # (Each change to the account is asked of the person: only where they can be.)
        google = google_account.services()[0] if ctx.asks else ()
        # (The microphone and the speakers are asked for: only where the person can be, on its screen.)
        mode = voice.jarvis((found.get("jarvis") or [""])[-1])
        voiced = voice.offered() if ctx.asks else ()
        (home / "config.toml").write_text(config(
            ctx, (*google, *SELFDEV_TOOLS.get(itself, ()),
                  *(("websearch",) if cycle and ambient.searches(ctx) else ())),
            voice.speech(ctx.entry) if screen and voiced else None)
            + (ambient.config(ctx) if cycle else ""), encoding="utf-8")
        own = {**web_tool.servers(ctx), **ask_tool.servers(ctx), **asking_tools(ctx)}
        # (Each waits as long as its tool may take: jcode's own limit is 30 seconds. Those variables
        # emptied, so no server holds the grant token or its voice's word.)
        (home / "mcp.json").write_text(json.dumps({"mcpServers": {
            **{name: {"command": s["command"], "args": list(s["args"]),
                      "env": {**dict(s["env"]), **dict.fromkeys((GRANT_ENV, *voice.WORDS), "")},
                      "timeout_secs": int(s["tool_timeout_s"])} for name, s in own.items()},
            **remote}}, indent=2) + "\n", encoding="utf-8")

        tools = ctx.scratch / TOOLS_DIR
        tools.mkdir(parents=True, exist_ok=True)
        (tools / QUEUE_KEY).write_text(queue.name + "\n", encoding="utf-8")
        (tools / MEMORY_KEY).write_text(memory.name + "\n", encoding="utf-8")
        if own_build:
            (tools / OWN_BUILD).write_text(own_build["version"] + "\n", encoding="utf-8")
        mine, theirs = own_browser(found.get("browser", []))
        if mine:
            (ctx.scratch / person_browser.CHOSEN).write_text(theirs + "\n", encoding="utf-8")
        browser = write_browser(home, ctx.install_dir, mine)
        shell = write_shell(tools / "bin")
        roo.write_git(tools / "bin", SHARED)
        server = roo.write_checked_server(tools / "server", SHARED)
        copies, said = project_servers(ctx.workspace, server,
                                       project_config.risk_value(ctx.risk_socket or ""),
                                       {*own, *remote})
        (tools / "withheld.json").write_text(json.dumps(said) + "\n", encoding="utf-8")
        swapped = []
        for i, (path, doc) in enumerate(copies.items()):
            copy = tools / f"{i}-{path.name}"
            copy.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
            swapped.append((copy, path))

        starter, way = google_way(home, tools, ctx.install_dir) if google else ([], {})
        if cycle and ambient.searches(ctx):
            way[ambient.SEARCH_ENV] = f"Bearer {ctx.search_token}"
        path, ro, covers, found_in = [str(shell.parent)], [], [], ""
        if ctx.asks and (screen or voice.JEV in voiced):
            # (A jcode it built itself is a program its model wrote: that hears nobody.)
            alone = screen and not itself and not own_build
            way |= self._voice(tools, voiced, mode, screen, alone)
            if alone:
                # (Its server's own place, which nothing of jcode's may write in then.)
                found_in, builds = fenced.write(home, tools, program, ":".join(
                    [*path, "/usr/bin", "/bin"]), shell.parent)
                covers += [builds]
                way["JCODE_INSTALL_DIR"] = str(found_in)
                if voice.NARI in voiced and ctx.compute == "local" \
                        and confine.abi() >= confine.MIN_ABI:
                    way[fenced.KEY] = voice.key(ctx.entry)
                    hosts = (*hosts, voice.NARI_HOST)
            if not starter:
                starter = way_starter(ctx.install_dir)
        if itself:
            build = selfdev.Tools(ctx, kept, tools, node(ctx.install_dir), SHIM)
            # (Its crates read-only: what a later build is made of, no run can change.)
            path, ro = [*path, *build.path], [*ro, *build.ro, build.cargo_home]
            way |= build.env
            if ctx.entry_point.id == "selfdev":
                way["HASKAP_JCODE_PATCH"] = str(ctx.outputs_dir / "jcode.patch")
            starter = [node(ctx.install_dir), str(SHIM / "haskap_jcode_selfdev.mjs"), "--",
                       *starter]
            note = selfdev.NOTE.format(
                what="Jcode Desktop" if itself == "desktop" else "jcode itself",
                where=ctx.workspace, more=selfdev.CLI_NOTE if marked else "")
            if screen:
                # (Its instructions for every session: the person may begin with any words.)
                (home / "external").mkdir(parents=True, exist_ok=True)
                (home / "external" / "AGENTS.md").write_text(note.strip() + "\n", encoding="utf-8")
            else:
                text += note
        # (Its screen in its terminal; what goes around jcode goes around that, where it can be read.)
        argv = starter + (self._screen(ctx, home, program, sid, marked, text, clips, mode, str(found_in))
                          if screen else [
            node(ctx.install_dir), str(SHIM / "haskap_jcode_ambient.mjs"),
            *(["--replies"] if replies.offered() else []), "--",
            str(program), "--no-update", *([] if marked else ["--no-selfdev"]),
            "--provider-profile", PROFILE, "-m", _bare(ctx), "serve"]
                          if cycle else claude.streamed([
            str(program), "--quiet", "--no-update", *([] if marked else ["--no-selfdev"]),
            "--provider-profile", PROFILE, "-m", _bare(ctx), *session, "run", "--ndjson",
            *(["--effort", effort] if effort else []),
            *(x for v in clips for x in ("--video", v)),
            # (Its message last, after "--": one that begins with a dash is still its message.)
            "--", text]))
        env = {
            "HOME": str(home / "home"), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "CI": "1",
            "PATH": ":".join([*path, "/usr/bin", "/bin"]),
            "JCODE_HOME": str(home),
            # Its swarm's socket: a short path, the jail's own /tmp (a Unix socket's path is
            # capped at 108 bytes). A Mac's jail has no /tmp of its own.
            "JCODE_RUNTIME_DIR": str(ctx.scratch / "r") if sys.platform == "darwin"
            else "/tmp/jcode",
            **QUIET_ENV,
            # Its browser tool on the run's own browser: named, never looked for, started or
            # updated by it.
            "JCODE_BROWSER": theirs or "chrome", "FAB_BROWSER": theirs or "chrome",
            "JCODE_BROWSER_AUTOLAUNCH": "0", "JCODE_BROWSER_AUTO_UPDATE": "0",
            "HASKAP_STREAM": str(ctx.scratch / EVENTS),
            # The grant token, read by it alone and kept out of every command it runs
            # (HASKAP_CLIENT_ONLY), never written into a file.
            GRANT_ENV: ctx.proxy_token,
            **way,
            "HASKAP_CLIENT_ONLY": ",".join(
                (GRANT_ENV, *(voice.WORDS if voice.WORD_ENV in way else ()),
                 *((ambient.SEARCH_ENV,) if ambient.SEARCH_ENV in way else ()))),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        if screen:
            for name in ("NO_COLOR", "CI"):
                env.pop(name)
            # (The page draws pictures in iTerm2's way, which jcode uses for the terminal named here.)
            env.update(TERM="xterm-256color", COLORTERM="truecolor", LC_TERMINAL="WezTerm",
                       HASKAP_JCODE_WAY_PORT=str(WAY_PORT))
            editor = write_editor(tools / "bin")
            if editor is not None:
                env.update(EDITOR=str(editor), VISUAL=str(editor))
        for d in (home / "home", Path(env["JCODE_RUNTIME_DIR"])):
            if d.is_relative_to(ctx.scratch):
                d.mkdir(parents=True, exist_ok=True)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, SHARED, SHIM, *ro,
                              *([own_build["program"].parent] if own_build else [])),
                          browser_uploads=(ctx.workspace,),
                          preview_exclude=(WAY_PORT, DOOR_PORT, browser_relay.CDP_PORT)
                          if screen else (),
                          # (Each kept folder by itself: neither can be put in another place.)
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch,
                              talks, memory, queue),
                          sealed=(tools, browser, *covers), swapped=tuple(swapped), hosts=hosts,
                          direct=fenced.KEY in way)

    # Makes what its voice and its Jev decisions go through (voice.py), with the accounts ``voiced``
    #   connected and the ``mode`` its "jarvis:" line asks for (voice.jarvis). ``fenced``: the pinned jcode on
    #   its screen, whose server and other programs are kept from what it holds (fenced.py); only
    #   there does it hear the person.
    # Returns: The variables that takes.
    def _voice(self, tools: Path, voiced, mode, screen: bool, fenced: bool) -> dict[str, str]:
        from adapters.jcode_adapter import voice

        _replies, always, titles = mode
        word, other = voice.begin(tools, SHIM / "haskap_jcode_sound.py", always,
                                  voice.ALL if fenced else voice.SOUND)
        env = {voice.WORD_ENV: word if screen else other,
               "HASKAP_JCODE_VOICE_SOCKET": str(tools / voice.SOCKET),
               "HASKAP_JCODE_DOOR_PORT": str(DOOR_PORT if screen else 0)}
        if fenced:
            env[voice.SERVER_ENV] = other
        if voice.JEV in voiced:
            # (Haskap's stand-in is reached as jcode's own kind of private server for it, "laya". A
            # key's variable is not let into a jail: what starts jcode gives it that word.)
            env |= {"HASKAP_JCODE_KEYS": "LAYA_API_KEY", "JCODE_BROWSER_HANDOFF": "1",
                    **{f"JCODE_{what}_JEV_{k}": v for what in ("MEMORY", "BROWSER", "VOICE")
                       for k, v in (("PROVIDER", "laya"), ("MODEL", "jev-latest"))}}
        if screen and always:
            env |= {"HASKAP_JCODE_BUS": "/tmp/jcode-bus", "XDG_RUNTIME_DIR": "/tmp"}
        if fenced and titles:
            env["NIRI_SOCKET"] = "/tmp/jcode-niri"
        return env

    # Returns: The command of its own screen, opened from the run's page: session ``sid`` ("" for a new
    #   one), which begins with ``text`` and the videos ``clips``, if there are any, and in the
    #   ``mode`` of its voice asked for. As jcode hands a message to a window it opens itself
    #   (jcode-tui, save_startup_submission_for_session).
    def _screen(self, ctx, home: Path, program, sid: str, marked: bool, text: str,
                clips: list[str], mode, found_in: str) -> list[str]:
        from adapters._shared import terminal
        from adapters._shared.injail import plain_file
        from harness.ui.words import tr

        # (Set up already: no first-run questions, and none about this computer's shortcuts.)
        (home / "setup_hints.json").write_text(json.dumps({
            "launch_count": 100, "onboarding_start_choice_shown": True, "hotkey_dismissed": True,
            "alacritty_dismissed": True, "mac_ghostty_dismissed": True,
            "desktop_shortcut_created": True, "startup_spawn_hint_dismissed": True}),
            encoding="utf-8")
        if text or clips:
            marks = "".join(f"[video {n}] " for n in range(1, len(clips) + 1))
            (home / f"client-input-{sid}").write_text(json.dumps({
                "cursor": 0, "input": marks + text, "submit_on_restore": True, "pending_images": [
                    {"media_type": kind, "data": base64.b64encode(
                        plain_file.read_bytes(v, within=roots_of(ctx))).decode()}
                    for v in clips
                    for kind in [mimetypes.guess_type(v)[0] or "video/mp4"]]}), encoding="utf-8")
        return list(terminal.command(ctx, [
            "/usr/bin/python3", "-I", str(SHIM / "haskap_jcode_screen.py"),
            tr("jcode keeps what is worth remembering from this conversation."), found_in,
            str(program), "--no-update", *([] if marked else ["--no-selfdev"]),
            "--provider-profile", PROFILE, "-m", _bare(ctx),
            *(flag for flag, on in zip(("--jarvis", "--jarvis-always-on", "--jarvis-screen"), mode,
                                       strict=True) if on),
            *(["--resume", sid] if sid else [])], "jcode"))

    # Reads its wake-ups back however it ended (one stopped is not interpreted).
    def ended(self, ctx) -> None:
        from adapters.jcode_adapter import voice

        voice.close(ctx.scratch / TOOLS_DIR)
        settle(ctx, "")

    # What it left for the person's other projects (harness.entries.run puts it in the outcome).
    def passed_on(self, ctx) -> str:
        return passed_on.said(own_sessions.place(ctx))

    # Returns: completed when its last event says it is done; failed otherwise, saying what it
    #   reported. Its session's id is named for a later "resume:" line.
    def interpret(self, ctx, returncode, outputs, problems):
        if ctx.entry_point.id == SCREEN:
            sid = last_here(ctx)
            settle(ctx, sid)
            said = (f' Its session is kept: a task\'s "resume: {sid}" line continues it.'
                    if sid else "") + withheld_said(ctx.scratch) + build_said(ctx.scratch)
            well = returncode == 0 and not problems
            return Outcome(status="completed" if well else "failed", outputs=outputs,
                           problems=problems, detail=(
                "jcode's screen was closed." if well else
                f"jcode's screen ended with status {returncode}.") + said)
        if (went := settle(ctx, "")) is not None:
            how, summary = went
            well = returncode == 0 and bool(how) and not problems
            return Outcome(status="completed" if well else "failed", outputs=outputs,
                           problems=problems, detail=(
                f"jcode's background cycle ended: {summary[:1000]}" if how else
                f"jcode's background cycle did not end (status {returncode}).")
                           + withheld_said(ctx.scratch) + build_said(ctx.scratch))
        seen = events(ctx.scratch / EVENTS)
        done = next((e for e in reversed(seen) if e.get("type") == "done"), None)
        sid = str((done or next((e for e in seen if e.get("type") == "start"), {}))
                  .get("session_id") or "")
        settle(ctx, sid)
        said = (f' Its session is kept: a task\'s "resume: {sid}" line continues it.'
                if _SESSION.match(sid) else "") + withheld_said(ctx.scratch) \
            + build_said(ctx.scratch)
        if returncode == 0 and done is not None and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="jcode finished its task." + said)
        error = next((e for e in reversed(seen) if e.get("type") == "error"), {})
        why = str(error.get("message") or error.get("error") or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"jcode exited with status {returncode}"
                              + (f": {why}." if why else ".") + said)


# What it keeps, for Settings > Memory and its Setup: as any entry's home is shown, with the
# person's own build of it, which they go back from by forgetting it.
def home_items(home: Path) -> list[dict]:
    from adapters.jcode_adapter import selfdev
    from harness.entries import registry, setup
    from harness.ui.words import tr

    items = setup._plain_items(registry.get("jcode"), home)
    build = selfdev.chosen(Path(home) / HOME_DIR)
    return items + ([{"kind": "other", "id": OWN_BUILD, "name": tr("Your own build of jcode"),
                      "detail": build["version"], "size": build["size"],
                      "changed": build["at"]}] if build else [])


def home_item_text(home: Path, item: str) -> str:
    from adapters.jcode_adapter import selfdev
    from harness.ui.words import tr

    build = selfdev.chosen(Path(home) / HOME_DIR) if item == OWN_BUILD else None
    if build is None:
        raise ValueError("it keeps no such thing now")
    return "\n\n".join([
        "# " + tr("Your own build of jcode"),
        tr("Version {version}, built by a run of jcode on itself from jcode {tag}. Its runs use it in "
           "place of that one, because you said yes to it. Forget it to go back to the jcode Haskap "
           "pins.", version=build["version"], tag=build["from"]),
        f"sha256: `{build['sha256']}`"])


def home_forget(home: Path, item: str) -> None:
    from adapters.jcode_adapter import selfdev

    if item != OWN_BUILD:
        raise ValueError("it keeps no such thing now")
    selfdev.forget(Path(home) / HOME_DIR)


# Reads back what the run remembered and the wake-ups it set or cancelled, and, for a wake-up's own run,
# keeps the session ``sid`` it went on in.
# Returns: For a cycle of its ambient mode, how it went and its summary (wakes.end); None for any other
#   run.
def settle(ctx, sid: str) -> tuple[str, str] | None:
    from adapters.jcode_adapter import ambient, wakes

    kept = kept_root(ctx)
    try:
        key = (ctx.scratch / TOOLS_DIR / QUEUE_KEY).read_text(encoding="utf-8").strip()
        memory = (ctx.scratch / TOOLS_DIR / MEMORY_KEY).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    own_runs.settle(own_sessions.place(ctx), memory)
    jid = wakes.read_task(Path(ctx.inputs["task"]).read_text(encoding="utf-8"))[0] \
        if ctx.entry_point.id == "wake" else ""
    went = ctx.scratch / TOOLS_DIR / CYCLE
    got = wakes.end(kept, kept / wakes.FOLDER / "runs" / key)
    if jid.startswith(ambient.PREFIX) or ctx.entry_point.id == ambient.POINT:
        if got[0] or not went.is_file():
            went.write_text(json.dumps(got) + "\n", encoding="utf-8")
        return tuple(json.loads(went.read_text(encoding="utf-8")))
    if jid and _SESSION.match(sid):
        wakes.went_on_in(kept, jid, sid)
    return None


# Returns: What its home holds, for its Setup (harness.entries.setup): its memory's Markdown files and the
#   wake-ups it set.
def home_listing(home: Path) -> dict:
    from adapters.jcode_adapter import wakes

    kept = Path(home) / HOME_DIR
    return {"memory": sorted(p.relative_to(home).as_posix() for p in kept.rglob("*.md")
                             if p.is_file() and not p.is_symlink()),
            "schedules": wakes.jobs(kept)}


# Returns: The wake-ups it set, for its Setup's list (harness.entries.schedules.jobs_view).
def home_jobs(home: Path) -> list[dict]:
    from adapters.jcode_adapter import wakes

    return wakes.jobs(Path(home) / HOME_DIR)


# Looks for what the person wrote to its ambient mode (harness.entries.listening; off: replies.py).
def home_listen(home: Path) -> bool:
    from adapters.jcode_adapter import replies

    return replies.listen(Path(home) / HOME_DIR)


# Turns one of its wake-ups off or on (harness.entries.schedules.turn_job).
def home_turn_job(home: Path, job_id: str, on: bool) -> str:
    from adapters.jcode_adapter import wakes

    return wakes.turn(Path(home) / HOME_DIR, job_id, on)


# Returns: Its events, in order ([] when unreadable).
def events(path: Path) -> list[dict]:
    from adapters.qwen_code_adapter import runner as qwen

    return qwen.events(path)


RUNNER = _Runner()
