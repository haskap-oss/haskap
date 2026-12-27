# adapters/qwen_code_adapter/own_runs.py
# Purpose: What Qwen Code's own runs in Haskap have beyond one headless task (its ``change`` and
#   ``terminal`` entry points on Linux; ``applies``):
#   * the task's "qwen:" lines, its own options (VALUED, ALONE, EITHER; each it is not given says
#     why: REFUSED), read by adapters/_shared/own_sessions.py;
#   * its sessions and its memory kept between runs in Haskap's home for the entry (KEPT): one
#     folder for every working copy of a project (own_sessions.project_key), linked where it looks
#     for this run's (its ~/.qwen/projects/<the folder's path>), so `qwen: --continue` and
#     `qwen: --resume <id>` go on with an earlier run's session, which first names this run's
#     folder as its own (moved);
#   * its own terminal on the run's page (adapters/_shared/terminal.py), which asks the person as
#     Qwen Code itself does;
#   * a project the task trusts (`qwen: --trust-folder`): its own hooks and its language servers
#     (.lsp.json, with --experimental-lsp), as Qwen Code gives a folder its person trusts;
#   * extensions of the project (`qwen: --extensions <folder>`).
#   Every line it starts goes through a `bash` that checks it (adapters/_shared/
#   gemini_family.py): a hook's, a command's own, one a person types after "!".
# Used by: adapters/qwen_code_adapter/runner.py; tests/entries/test_qwen_own_runs.py.

from __future__ import annotations

import json
import re
import shutil
import sys
import uuid
from pathlib import Path

from adapters._shared import own_sessions

# The name of the entry's terminal entry point.
TERMINAL = "terminal"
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
# A session's name (its transcript's file).
ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


# Returns: Whether this run is one of Qwen Code's own (the header).
def applies(ctx) -> bool:
    return (sys.platform.startswith("linux") and ctx.entry.id == "qwen-code" and not ctx.pack
            and ctx.entry_point.id in ("change", TERMINAL) and not ctx.inputs.get("hosted"))


# Returns: (what the "qwen:" lines of task ``text`` give, the text without them).
# Errors: ValueError for an option that is not given, or not in this kind of run.
def read(text: str, terminal: bool) -> tuple[own_sessions.Given, str]:
    given, rest = own_sessions.read(text, "qwen", VALUED, ALONE, EITHER, ALIASES, REFUSED)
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


# ---- Its kept sessions

# Returns: The folder of Haskap's home for the entry that holds ``name`` (one of KEPT).
def kept(entry_id: str, name: str) -> Path:
    return own_sessions.kept(entry_id, name, re.compile(r"[A-Za-z0-9_.-]+"))


# Returns: The folder the sessions and memory of the project in ``workspace`` are kept in.
def project(entry_id: str, workspace: Path) -> Path:
    folder = kept(entry_id, "projects") / own_sessions.project_key(workspace)
    (folder / "chats").mkdir(parents=True, exist_ok=True)
    return folder


# Returns: The name Qwen Code gives the project in ``workspace`` in its own folder
#   (packages/core/src/utils/paths.ts, sanitizeCwd).
def own_name(workspace: Path) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "-", str(Path(workspace).resolve()))


# Links what is kept into ``qwen_dir``, its user folder in this run's scratch, for ``workspace``.
# Returns: The kept folders, for the run to write in.
def linked(entry_id: str, qwen_dir: Path, workspace: Path) -> tuple[Path, ...]:
    (qwen_dir / "projects").mkdir(parents=True, exist_ok=True)
    here = project(entry_id, workspace)
    places = {qwen_dir / "projects" / own_name(workspace): here,
              **{qwen_dir / n: kept(entry_id, n) for n in KEPT[1:]}}
    for link, target in places.items():
        own_sessions.remove(link)
        link.symlink_to(target)
    return tuple(places.values())


# Returns: (its options that go on with an earlier session, or that name a new one; the session's
#   id, "" when Qwen Code chooses it: a branch of one, or its terminal's list), the options of
#   ``given`` about it taken out. A session of another project is copied to this one's.
# Errors: ValueError when there is none.
def resumed(entry_id: str, workspace: Path, given: own_sessions.Given, terminal: bool
            ) -> tuple[list[str], str]:
    fork = given.pop("--fork-session") is not None
    last, named = given.pop("--continue") is not None, given.pop("--resume")
    here = project(entry_id, workspace) / "chats"
    if not last and named is None:
        if fork:
            raise ValueError("a qwen: --fork-session line goes with --continue or --resume")
        sid = str(uuid.uuid4())
        return ["--session-id", sid], sid
    if named == "" and terminal:
        for file in here.glob("*.jsonl"):
            moved(file, workspace)
        return ["--resume"], ""
    if last or (named or "").lower() == "last":
        named = own_sessions.last(entry_id, workspace, ID)
        if not named:
            raise ValueError("there is no earlier session of Qwen Code to go on with")
    if not ID.fullmatch(named.lower()):
        raise ValueError(f"{named!r} is no session's id (its terminal, with a `qwen: --resume` "
                         "line, lists them)")
    named = named.lower()
    found = next((p for p in (here / f"{named}.jsonl", *(kept(entry_id, "projects")
                                                        .glob(f"*/chats/{named}.jsonl")))
                  if p.is_file() and not p.is_symlink()), None)
    if found is None:
        raise ValueError(f"Qwen Code has no session {named} in Haskap")
    if found.parent != here:
        shutil.copy2(found, here / found.name)
    moved(here / found.name, workspace)
    return ["--resume", named, *(["--fork-session"] if fork else [])], "" if fork else named


# Names ``workspace``, this run's working copy, as the folder of the session kept in ``file``,
# wherever it names the one it was kept from (Qwen Code goes on only with a folder's own).
def moved(file: Path, workspace: Path) -> None:
    text = file.read_text(encoding="utf-8", errors="surrogateescape")
    new = json.dumps(str(Path(workspace).resolve()), ensure_ascii=False)[1:-1]
    for old in dict.fromkeys(re.findall(r'"cwd":"((?:[^"\\]|\\.)*)"', text)):
        # (A session of a git worktree of the project's is in that folder's own.)
        old = old.partition("/.qwen/worktrees/")[0]
        if old and old != new:
            text = re.sub(re.escape(old) + r'(?=["/\\])', lambda _m: new, text)
    file.write_text(text, encoding="utf-8", errors="surrogateescape")


# Notes in ``record`` which session a run is, and when it started.
def started(record: Path, sid: str) -> None:
    record.write_text(json.dumps({"session": sid}), encoding="utf-8")


# Notes the session a run left as its project's last: the one ``record`` or its result ``said``
#   names, else the one written last since the run started; one a git worktree of the project
#   holds is taken in first (``qwen_dir``: its user folder in this run's scratch).
# Returns: The session's id, "" when it left none.
def ended(entry_id: str, workspace: Path, record: Path, qwen_dir: Path, said: str = "") -> str:
    try:
        sid = json.loads(record.read_text(encoding="utf-8")).get("session") or said
        since = record.stat().st_mtime
    except (OSError, ValueError):
        return ""
    here = project(entry_id, workspace) / "chats"
    for file in (qwen_dir / "projects").glob("*/chats/*.jsonl"):
        if file.is_file() and not file.is_symlink() and not file.parent.parent.is_symlink() \
                and ID.fullmatch(file.stem):
            shutil.copy2(file, here / file.name)
    if not sid:
        found = own_sessions.newest(p for p in here.glob("*.jsonl") if ID.fullmatch(p.stem))
        sid = found.stem if found is not None and found.stat().st_mtime >= since else ""
    if not ID.fullmatch(sid) or not (here / f"{sid}.jsonl").is_file():
        return ""
    own_sessions.note_last(entry_id, workspace, sid, ID)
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
        out.append("--json-schema=" + (schema if schema.lstrip().startswith("{") else in_project(
            workspace, schema.removeprefix("@")).read_text(encoding="utf-8")))
    return out


# Returns: (the tool servers of the project's file (or JSON) ``name``, --mcp-config's, each through
#   Haskap's checked ``server``; what is not given is added to ``said``).
# Errors: ValueError for a file that is not in the project or holds none.
def servers(workspace: Path, name: str, server: Path, risk_socket: str, grant: str, own,
            said: list[str]) -> dict:
    from adapters._shared.injail import project_config

    try:
        doc = json.loads(name if name.lstrip().startswith("{") else
                         in_project(workspace, name).read_text(encoding="utf-8"))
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
