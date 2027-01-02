# adapters/qwen_code_adapter/own_runs.py
# Purpose: What Qwen Code's own runs in Haskap have beyond one headless task (its ``change``,
#   ``terminal`` and ``web`` entry points on Linux; ``applies``):
#   * the task's "qwen:" lines, its own options (VALUED, ALONE, EITHER; each it is not given says
#     why: REFUSED), read by adapters/_shared/own_sessions.py;
#   * its sessions and its memory kept between runs in Haskap's home for the entry (KEPT): one
#     folder for every working copy of a project (own_sessions.project_folder), linked where it looks
#     for this run's (its ~/.qwen/projects/<the folder's path>), so `qwen: --continue` and
#     `qwen: --resume <id>` go on with an earlier run's session, which first names this run's
#     folder as its own (moved);
#   * its own terminal on the run's page (adapters/_shared/terminal.py), which asks the person as
#     Qwen Code itself does;
#   * its Web Shell (`qwen serve`: its chats, files and terminal in the browser) at an address of this
#     computer's own for the run (LaunchPlan.exposed_port), opened with the link its terminal page shows,
#     whose key no command in the jail can read (web_script);
#   * a project the task trusts (`qwen: --trust-folder`): its own hooks and its language servers
#     (.lsp.json, with --experimental-lsp), as Qwen Code gives a folder its person trusts;
#   * extensions of the project (`qwen: --extensions <folder>`).
#   Every line it starts goes through a `bash` that checks it (adapters/_shared/
#   gemini_family.py): a hook's, a command's own, one a person types after "!".
# Used by: adapters/qwen_code_adapter/runner.py; tests/entries/test_qwen_own_runs.py.

from __future__ import annotations

import contextlib
import json
import re
import shlex
import sys
import uuid
from pathlib import Path

from adapters._shared import own_sessions, passed_on
from adapters._shared.injail import plain_file
from harness.runtime import anchored

# The name of the entry's terminal entry point.
TERMINAL, WEB = "terminal", "web"
# The port its Web Shell listens at in the jail (its own default), the variable it takes the key its pages
# bring from, and the options a task may give it.
WEB_PORT, KEY_ENV = 4170, "QWEN_SERVER_TOKEN"
WEB_OPTIONS = ("--approval-mode", "--experimental-lsp", "--trust-folder")
# In its scratch: which session a run is (started).
RECORD = "qwen-session.json"

# Its options a task may give (qwen --help, the pinned 0.27.2): with a value, with none, with or
# without.
VALUED = ("--advisor", "--allowed-tools", "--append-system-prompt", "--approval-mode", "--core-tools",
          "--disable-mcp-server", "--disabled-slash-commands", "--exclude-tools", "--extensions",
          "--fallback-model",
          "--json-schema", "--max-session-turns", "--max-subagent-depth", "--max-tool-calls",
          "--max-wall-time", "--mcp-config", "--output-style", "--system-prompt",
          "--workflow-mode")
ALONE = ("--continue", "--experimental-lsp", "--fork-session", "--screen-reader",
         "--trust-folder")
EITHER = ("--resume", "--worktree")
ALIASES = {"-c": "--continue", "-r": "--resume", "-e": "--extensions"}
_MODEL = "the run's model and its connection are chosen in Haskap"
_CHECKS = "it would turn off Haskap's check"
_SENT = "it sends what the run does to another service"
_OUTPUT = "Haskap reads its output"
_BOX = "the run is in Haskap's sandbox already"
REFUSED = {
    **dict.fromkeys(("--model", "-m", "--auth-type",
                     "--openai-api-key", "--openai-base-url", "--proxy", "--insecure"), _MODEL),
    **dict.fromkeys(("--bare", "--safe-mode"), _CHECKS),
    **dict.fromkeys(("--telemetry", "--telemetry-target", "--telemetry-otlp-endpoint",
                     "--telemetry-otlp-protocol", "--telemetry-log-prompts",
                     "--telemetry-outfile"), _SENT),
    **dict.fromkeys(("--prompt", "-p", "--prompt-interactive", "-i", "--output-format", "-o",
                     "--input-format", "--include-partial-messages", "--json-fd", "--json-file",
                     "--input-file", "--debug", "-d", "--channel", "--acp", "--experimental-acp",
                     "--restore-ask-user-question", "--list-extensions", "-l"), _OUTPUT),
    **dict.fromkeys(("--sandbox", "-s", "--sandbox-image"), _BOX),
    **dict.fromkeys(("--openai-logging", "--openai-logging-dir"),
                    "Haskap's record of the run holds its model requests"),
    "--include-directories": "the project and the files you gave are its folders already",
    "--add-dir": "the project and the files you gave are its folders already",
    "--allowed-mcp-server-names": "leave a server out with --disable-mcp-server",
    "--session-id": "each run's session has a name of its own already",
    "--chat-recording": "a run's session is kept so another can go on with it; remove it in its "
                        "terminal instead",
    "--yolo": "give --approval-mode yolo", "-y": "give --approval-mode yolo",
}
# Those only a run without its terminal takes, and those only its terminal does.
HEADLESS_ONLY = ("--json-schema", "--max-wall-time", "--max-tool-calls")
TERMINAL_ONLY = ("--screen-reader",)
MODES = ("plan", "default", "auto-edit", "auto", "yolo")
# What of those this module or the runner gives itself, not as an option.
OURS = ("--approval-mode", "--extensions", "--json-schema", "--mcp-config", "--trust-folder",
        "--disable-mcp-server")

# What of its user folder is kept, under the same names: its sessions with each project's memory,
# its memory of the person, what it changed (for its rewind), its plans.
KEPT = ("projects", "memories", "file-history", "plans")
# Of those, the one that is the person's in every project (what it remembers of them).
PERSONS = "memories"
_ANY = re.compile(r"[A-Za-z0-9_.-]+")
# A session's name (its transcript's file).
ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


# Returns: Whether this run is one of Qwen Code's own (the header).
def applies(ctx) -> bool:
    return (sys.platform.startswith("linux") and ctx.entry.id == "qwen-code" and not ctx.pack
            and ctx.entry_point.id in ("change", TERMINAL, WEB) and not ctx.inputs.get("hosted"))


# Returns: (what the "qwen:" lines of task ``text`` give, the text without them).
# Errors: ValueError for an option that is not given, or not in this kind of run.
def read(text: str, terminal: bool, web: bool = False) -> tuple[own_sessions.Given, str]:
    given, rest = own_sessions.read(text, "qwen", VALUED, ALONE, EITHER, ALIASES, REFUSED)
    if web and rest.strip():
        raise ValueError("a task of Qwen Code's Web Shell holds only qwen: lines: what it should do is "
                         "said in its page")
    if web and (other := [f for f, _v in given.options if f not in WEB_OPTIONS]):
        raise ValueError(f"the task's qwen: line gives {other[0]}, which its Web Shell does not take: "
                         f"it takes {', '.join(WEB_OPTIONS)}, and its page has the rest")
    for flag, value in given.options:
        if flag in (HEADLESS_ONLY if terminal else TERMINAL_ONLY):
            raise ValueError(f"the task's qwen: line gives {flag}, which works only "
                             + ("without its terminal" if terminal else "in its terminal"))
        if flag == "--approval-mode" and value not in MODES:
            raise ValueError(f"the task's qwen: line gives --approval-mode {value}, not one of "
                             f"{', '.join(MODES)}")
    if given.value("--continue") is not None and given.value("--resume") is not None:
        raise ValueError("a session is continued or resumed by name, not both")
    return given, rest


# ---- Its Web Shell

# Returns: A port free on this computer now for its Web Shell, its own default when that is: it answers only a
#   browser that names the port it listens at, so the jail's is this computer's.
def web_port() -> int:
    import socket

    for port in (WEB_PORT, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return s.getsockname()[1]
    raise ValueError("no port is free on this computer for Qwen Code's Web Shell")


# Returns: The bash script that serves its Web Shell with ``inner`` (its program and what comes before `serve`)
#   at ``port`` on the project in ``workspace``, and shows the link that opens it until the person
#   closes it. ``log``: where what it says goes, shown when it does not start.
def web_script(inner: list[str], options: list[str], port: int, workspace: Path, log: Path) -> str:
    line = shlex.join([*inner, "serve", "--hostname", "127.0.0.1", "--port", str(port), "--require-auth",
                       "--workspace", str(Path(workspace).resolve()), *options])
    said, here = shlex.quote(str(log)), f"http://127.0.0.1:{port}"
    return "\n".join([
        f"{line} > {said} 2>&1 &",
        "server=$!", "trap 'kill $server 2> /dev/null' EXIT",
        "here() {", f"    kill -0 $server 2> /dev/null || {{ cat {said}; exit 1; }}", "}",
        'echo "Qwen Code is starting..."',
        f"until curl -s -o /dev/null {here}/; do", "    here; sleep 0.3", "done",
        ("printf '\\033[2J\\033[HQwen Code is open in your browser at:\\n\\n  %s\\n\\n' "
         f'"http://${{HASKAP_EXPOSED_ADDRESS:-127.0.0.1:{port}}}/#token=${KEY_ENV}"'),
        'echo "The link is yours alone: whoever has it can use this run."',
        'echo "To close Qwen Code, type q and press Enter."',
        "while true; do",
        "    line=; read -r -t 2 line", "    got=$?",
        "    [ $got -eq 0 ] || [ $got -gt 128 ] || exit 0",
        "    case $line in q|Q) exit 0;; esac", "    here", "done", ""])


# Returns: The Node program its Web Shell starts each session with in place of ``cli``, its own: that one,
#   with ``options`` after its arguments (Haskap's tool servers alone, whatever a settings file written
#   during the run names).
def session_script(cli: Path, options: list[str]) -> str:
    return (f"process.argv[1] = {json.dumps(str(cli))};\nprocess.argv.push(...{json.dumps(options)});\n"
            f"await import({json.dumps(Path(cli).as_uri())});\n")


# Makes every kept session of the project in ``workspace`` this run's working copy's, so its page or terminal
#   lists them; but those another run is working in (Qwen Code may stop writing in one that another
#   program changed).
def all_moved(at: own_sessions.Place) -> None:
    others = own_sessions.others(at)
    for file in (project(at) / "chats").glob("*.jsonl"):
        if file.is_file() and not file.is_symlink() \
                and not (others and own_sessions.used(
                    others, file.stem, own_sessions.text(file.parent, file.name), file,
                    lambda p: f'"cwd":"{_json(p)}')):
            moved(file, at.workspace)


# ---- Its kept sessions

# Returns: The folder of Haskap's home for the entry that holds ``name`` (one of KEPT).
def kept(at: own_sessions.Place, name: str) -> Path:
    return own_sessions.kept(at.home, name, _ANY)


# Returns: The folder the sessions and memory of the project are kept in.
def project(at: own_sessions.Place) -> Path:
    folder = own_sessions.project_folder(at, kept(at, "projects"))
    anchored.folder(folder, "chats")
    return folder


# Copies to ``folder`` what was kept of the project's sessions when every project's was together: what
# each changed, its plan (both named by the session's id).
def _bring(at: own_sessions.Place, folder: Path) -> None:
    mine = {p.stem for p in (project(at) / "chats").glob("*.jsonl")}
    for part in KEPT:
        if part not in ("projects", PERSONS) and (at.home / part).is_dir():
            for p in list((at.home / part).iterdir()):
                if any(p.name.startswith(sid) for sid in mine):
                    own_sessions.brought(at.home, f"{part}/{p.name}", folder)


# Returns: The name Qwen Code gives the project in ``workspace`` in its own folder
#   (packages/core/src/utils/paths.ts, sanitizeCwd).
def own_name(workspace: Path) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "-", str(Path(workspace).resolve()))


# Links what is kept into ``qwen_dir``, its user folder in this run's scratch, for its working copy.
# Returns: The kept folders, for the run to write in.
def linked(at: own_sessions.Place, qwen_dir: Path) -> tuple[Path, ...]:
    (qwen_dir / "projects").mkdir(parents=True, exist_ok=True)
    here = project(at)
    places = {qwen_dir / "projects" / own_name(at.workspace): here,
              qwen_dir / PERSONS: kept(at, PERSONS),
              **{qwen_dir / n: own_sessions.kept(own_sessions.own(at, _bring), n, _ANY)
                 for n in KEPT if n not in ("projects", PERSONS)}}
    for link, target in places.items():
        own_sessions.remove(link)
        link.symlink_to(target)
    passed_on.started(at, passed_on.Files("What Qwen Code remembers of you", at.home, PERSONS))
    return tuple(places.values())


# Returns: (its options that go on with an earlier session, or that name a new one; the session's
#   id, "" when Qwen Code chooses it: a branch of one, or its terminal's list), the options of
#   ``given`` about it taken out. A session of another project is copied to this one's.
# Errors: ValueError when there is none.
def resumed(at: own_sessions.Place, given: own_sessions.Given, terminal: bool
            ) -> tuple[list[str], str]:
    fork = given.pop("--fork-session") is not None
    last, named = given.pop("--continue") is not None, given.pop("--resume")
    here = project(at) / "chats"
    if not last and named is None:
        if fork:
            raise ValueError("a qwen: --fork-session line goes with --continue or --resume")
        sid = str(uuid.uuid4())
        return ["--session-id", sid], sid
    if named == "" and terminal:
        all_moved(at)
        return ["--resume"], ""
    if last or (named or "").lower() == "last":
        named = own_sessions.last(at, ID)
        if not named:
            raise own_sessions.NoSession("there is no earlier session of Qwen Code to go on with")
    if not ID.fullmatch(named.lower()):
        raise ValueError(f"{named!r} is no session's id (its terminal, with a `qwen: --resume` "
                         "line, lists them)")
    named = named.lower()
    # (Of several other projects' the one that went on last.)
    found = own_sessions.newest([here / f"{named}.jsonl"]) \
        or own_sessions.newest(kept(at, "projects").glob(f"*/chats/{named}.jsonl"))
    if found is None:
        raise ValueError(f"Qwen Code has no session {named} in Haskap")
    if found.parent != here:
        top = kept(at, "projects")
        try:
            own_sessions.copied(found, top, here, found.name)
        except OSError:
            raise ValueError(f"Qwen Code has no session {named} in Haskap") from None
    moved(here / found.name, at.workspace)
    return ["--resume", named, *(["--fork-session"] if fork else [])], "" if fork else named


# Names ``workspace``, this run's working copy, as the folder of the session kept in ``file``,
# wherever it names the one it was kept from (Qwen Code goes on only with a folder's own).
def moved(file: Path, workspace: Path) -> None:
    new = _json(str(Path(workspace).resolve()))

    def change(text: str) -> str:
        for old in dict.fromkeys(re.findall(r'"cwd":"((?:[^"\\]|\\.)*)"', text)):
            # (A session of a git worktree of the project's is in that folder's own.)
            old = old.partition("/.qwen/worktrees/")[0]
            if old and old != new:
                text = re.sub(re.escape(old) + r'(?=["/\\])', lambda _m: new, text)
        return text

    own_sessions.rewritten(file.parent, file.name, change)


# Returns: Folder ``path`` as its sessions write one.
def _json(path: str) -> str:
    return json.dumps(path, ensure_ascii=False)[1:-1]


# Notes in ``record`` which session a run is, and when it started.
def started(record: Path, sid: str) -> None:
    record.write_text(json.dumps({"session": sid}), encoding="utf-8")


# Notes the session a run left as its project's last: the one ``record`` or its result ``said``
#   names, else the one written last since the run started; one a git worktree of the project
#   holds is taken in first (``qwen_dir``: its user folder in this run's scratch).
# Returns: The session's id, "" when it left none.
def ended(at: own_sessions.Place, record: Path, qwen_dir: Path, said: str = "") -> str:
    try:
        sid = json.loads(own_sessions.text(record.parent, record.name, 4096)).get("session") or said
        since = record.stat().st_mtime
    except (OSError, ValueError, AttributeError):
        return ""
    here = project(at) / "chats"
    # (The run could write there: what a link leads to, any folder of it, is none of its sessions.)
    top, projects = record.parent, (qwen_dir / "projects").relative_to(record.parent).as_posix()
    for name in anchored.names_in(top, projects):
        for file in anchored.names_in(top, f"{projects}/{name}/chats"):
            if file.endswith(".jsonl") and ID.fullmatch(file.removesuffix(".jsonl")):
                with contextlib.suppress(anchored.UnsafePath):
                    anchored.put_file(top, f"{projects}/{name}/chats/{file}", here, file)
    if not sid:
        found = own_sessions.newest(p for p in here.glob("*.jsonl") if ID.fullmatch(p.stem))
        sid = found.stem if found is not None and found.stat().st_mtime >= since else ""
    if not ID.fullmatch(sid) or not (here / f"{sid}.jsonl").is_file():
        return ""
    own_sessions.unbroken(at, here, f"{sid}.jsonl")
    own_sessions.note_last(at, sid, ID)
    return sid


# Returns: The other models the options ``given`` name, its advisor's and those it falls back to
#   ("off" is none), as own_sessions.other_models gives them, each option naming them bare.
def models(model: str, given: own_sessions.Given) -> dict[str, str]:
    named = {f: [n for v in given.values(f) for n in v.split(",")]
             for f in ("--advisor", "--fallback-model")}
    roles = {f: own_sessions.other_models(model, [n for n in ns if n != "off"])
             for f, ns in named.items()}
    for flag, ns in named.items():
        if ns and given.value(flag) != "off":
            given.pop(flag)
            given.options += [(flag, n) for n in roles[flag] or [model.split("/", 1)[-1]]]
    return {n: m for r in roles.values() for n, m in r.items()}


# ---- What its lines name of the project

# Returns: The file or folder ``name`` of the project in ``workspace``.
# Errors: ValueError for one outside it or missing.
def in_project(workspace: Path, name: str) -> Path:
    root = Path(workspace).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.exists():
        raise ValueError(f"the task's qwen: line names {name!r}, which is not in the project")
    return path


# Returns: The options ``given`` as its own arguments, but those given another way (OURS).
def arguments(given: own_sessions.Given, workspace: Path) -> list[str]:
    out = [x for flag, value in given.options if flag not in OURS
           for x in ((flag,) if value is None else (f"{flag}={value}",))]
    schema = given.value("--json-schema")
    if schema is not None:
        out.append("--json-schema=" + (schema if schema.lstrip().startswith("{") else plain_file.read_text(
            in_project(workspace, schema.removeprefix("@")), within=workspace)))
    return out


# Returns: (the tool servers of the project's file (or JSON) ``name``, --mcp-config's, each through
#   Haskap's checked ``server``; what is not given is added to ``said``).
# Errors: ValueError for a file that is not in the project or holds none.
def servers(workspace: Path, name: str, server: Path, risk_socket: str, grant: str, own,
            said: list[str]) -> dict:
    from adapters._shared.injail import project_config

    try:
        doc = json.loads(name if name.lstrip().startswith("{") else
                         plain_file.read_text(in_project(workspace, name), within=workspace))
        listed = doc["mcpServers"]
        listed.items  # noqa: B018 - a mapping
    except (OSError, json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"the tool servers {name[:80]!r} cannot be read ({exc!r})") from None
    out = {}
    for n, cfg in listed.items():
        wrapped, why = (None, "named as one of Haskap's own") if n in own else \
            project_config.wrap(cfg, server, risk_socket, grant)
        if wrapped is None:
            said.append(f"the tool server {n} ({why})")
        else:
            out[n] = wrapped
    return out
