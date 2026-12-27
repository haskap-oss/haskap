# adapters/pi_adapter/own_runs.py
# Purpose: What pi's own runs in Haskap have beyond one turn that is forgotten (its ``change`` and
#   ``terminal`` entry points on Linux; ``applies``):
#   * the task's "pi:" lines, pi's own command line (OPTIONS; each not given says why: REFUSED),
#     read by adapters/_shared/own_sessions.py: its thinking level, its tools, its system prompt,
#     files and pictures of the project it starts with ("pi: @shot.png"), an extension, skill,
#     prompt template or theme of the project, and, with an extension, that extension's own
#     options;
#   * its sessions kept between runs in Haskap's home for the entry (sessions/, given by
#     --session-dir), so `pi: --continue` and `pi: --session <id>` go on with an earlier run's
#     session and `pi: --fork <id>` branches it. pi keeps a session's project folder in its
#     file's first line (docs/session-format.md) and stops where that folder is gone, which an
#     earlier run's copy is: Haskap writes this run's there first (``moved``);
#   * its own terminal on the run's page (adapters/_shared/terminal.py): its "!" commands are
#     checked by Haskap's extension as its shell tool's are;
#   * the settings of a trusted project's .pi/settings.json (``project_settings``), but those
#     that are the run's (its model, its shell, where sessions go).
#   A run an orchestrator hosts, a skill pack's (no session is kept), and Windows and Mac runs
#   are as runner.py's header says.
# Used by: adapters/pi_adapter/runner.py; tests/entries/test_pi_own_runs.py.

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from adapters._shared import own_sessions

TERMINAL = "terminal"
VALUED = ("--append-system-prompt", "--exclude-tools", "--extension", "--fork", "--models", "--name",
          "--prompt-template", "--session", "--skill", "--system-prompt", "--theme", "--thinking",
          "--tools", "--tui-mode", "--use-theme")
ALONE = ("--approve", "--continue", "--no-builtin-tools", "--no-context-files", "--no-tools",
         "--verbose")
ALIASES = {"-a": "--approve", "-c": "--continue", "-e": "--extension", "-n": "--name",
           "-nbt": "--no-builtin-tools", "-nc": "--no-context-files", "-nt": "--no-tools",
           "-t": "--tools", "-xt": "--exclude-tools"}
_MODEL = "the run's model is chosen in Haskap (--models names others of its connection)"
_READ = "Haskap reads its output"
_HOME = "Haskap keeps its sessions in the home it has for it"
_PICK = "name the session with --session, or go on with the last with --continue"
_TRUST = "without a pi: --approve line nothing of the project's is given"
REFUSED = {
    **dict.fromkeys(("--provider", "--model", "--api-key", "--list-models"), _MODEL),
    **dict.fromkeys(("--mode", "--print", "-p"), _READ),
    **dict.fromkeys(("--no-session", "--session-dir", "--session-id"), _HOME),
    **dict.fromkeys(("--resume", "-r"), _PICK),
    **dict.fromkeys(("--no-approve", "-na", "--no-extensions", "-ne", "--no-skills", "-ns",
                     "--no-prompt-templates", "-np", "--no-themes"), _TRUST),
    "--export": "its terminal's /export writes a session as a page",
    "--offline": "Haskap's setting is the run's",
}
# Those whose value is a file or folder of the project, and those only its terminal takes.
PATHS = ("--extension", "--prompt-template", "--skill", "--theme")
TERMINAL_ONLY = ("--models", "--tui-mode", "--use-theme", "--verbose")

# Its sessions in its home: <time>_<id>.jsonl each.
SESSIONS = "sessions"
_FILE = re.compile(r"[\w.-]{1,200}\.jsonl")
_ID = re.compile(r"[A-Za-z0-9][\w-]{3,80}")

# Its settings (docs/settings.md) that are the run's, each with why a project's is not given.
RUNS_OWN = {
    **dict.fromkeys(("defaultProvider", "defaultModel", "enabledModels"), _MODEL),
    **dict.fromkeys(("shellPath", "shellCommandPrefix"),
                    "every command runs in Haskap's own shell"),
    "npmCommand": "Haskap's pinned npm installs its packages",
    "externalEditor": "its terminal's editor is this computer's, started without the grant",
    "sessionDir": _HOME,
    **dict.fromkeys(("defaultProjectTrust", "httpProxy"), "pi reads it from no project"),
    **dict.fromkeys(("enableInstallTelemetry", "enableAnalytics", "trackingId"),
                    "Haskap turns its telemetry off"),
}
# Its settings that name files to load, by the option that gives one.
LOADS = {"extensions": "--extension", "skills": "--skill", "prompts": "--prompt-template",
         "themes": "--theme"}


# Returns: Whether this run is one of pi's own (the header).
def applies(ctx) -> bool:
    return (sys.platform.startswith("linux") and ctx.entry.id == "pi" and not ctx.pack
            and ctx.entry_point.id in ("change", TERMINAL) and not ctx.inputs.get("hosted"))


# Returns: (what the "pi:" lines of task ``text`` give, the text without them).
# Errors: ValueError for an option that is not given, or not in this kind of run.
def read(text: str, terminal: bool) -> tuple[own_sessions.Given, str]:
    # (An extension's own options are known to it alone, so they need a line that loads one.)
    extended = bool(re.search(r"^[ \t]*pi[ \t]*:.*(?:^|\s)(?:--approve|-a|--extension|-e)(?:[\s=]|$)",
                              text, re.MULTILINE | re.IGNORECASE))
    given, rest = own_sessions.read(text, "pi", VALUED, ALONE, (), ALIASES, REFUSED, files=True,
                                    others=extended)
    for flag, _value in given.options:
        if flag in TERMINAL_ONLY and not terminal:
            raise ValueError(f"the task's pi: line gives {flag}, which works only in its terminal")
    if sum(given.value(f) is not None for f in ("--continue", "--session", "--fork")) > 1:
        raise ValueError("a session is continued, named or branched, one of them")
    return given, rest


# Returns: The models ``given``'s --models names beside the run's ``model``, to switch to in its
#   terminal (each may end in ":<thinking level>"), as LaunchPlan.role_models takes them.
def other_models(model: str, given: own_sessions.Given | None) -> dict[str, str]:
    names = (given.value("--models") or "").split(",") if given is not None else []
    return own_sessions.other_models(model, [
        re.sub(r":(?:off|minimal|low|medium|high|xhigh|max)$", "", n.strip()) for n in names])


# ---- Its kept sessions

# Returns: The folder its sessions are kept in.
def sessions(entry_id: str) -> Path:
    return own_sessions.kept(entry_id, SESSIONS, _FILE)


# Returns: The file of the session ``sid`` names (its id, or how it starts).
# Errors: ValueError when none, or several, have it.
def _file_of(entry_id: str, sid: str) -> Path:
    if not _ID.fullmatch(sid):
        raise ValueError(f"{sid!r} is no session's id")
    folder = sessions(entry_id)
    exact = list(folder.glob(f"*_{sid}.jsonl"))
    found = exact or list(folder.glob(f"*_{sid}*.jsonl"))
    if len(found) != 1:
        raise ValueError(f"pi has {'more than one session' if found else 'no session'} {sid} kept")
    return found[0]


# Returns: pi's options for the session the options ``given`` go on with ([] for a new one),
#   those taken out of them.
# Errors: ValueError when there is none.
def resumed(entry_id: str, workspace: Path, given: own_sessions.Given) -> list[str]:
    named, fork = given.pop("--session"), given.pop("--fork")
    if given.pop("--continue") is not None or "last" in (named, fork):
        sid = own_sessions.last(entry_id, workspace, _ID)
        if not sid:
            raise ValueError("there is no earlier session of pi to go on with")
        named, fork = (None, sid) if fork else (sid, None)
    if not named and not fork:
        return []
    file = _file_of(entry_id, named or fork)
    if fork:
        return ["--fork", str(file)]
    moved(file, workspace)
    return ["--session", str(file)]


# Names ``workspace``, this run's working copy, as the folder of the session kept in ``file`` (the
# header).
def moved(file: Path, workspace: Path) -> None:
    first, _, rest = file.read_text(encoding="utf-8").partition("\n")
    try:
        head = json.loads(first)
    except ValueError:
        return
    if isinstance(head, dict) and head.get("type") == "session":
        file.write_text(json.dumps({**head, "cwd": str(Path(workspace).resolve())},
                                   separators=(",", ":")) + "\n" + rest, encoding="utf-8")


# Returns: The id of the session a run left: the one its events ``seen`` name, or for its
#   terminal (``since``, a time in seconds) the one written last; "" for none.
def session_of(entry_id: str, seen: list[dict], since: float | None) -> str:
    if since is None:
        return next((str(e.get("id") or "") for e in seen if e.get("type") == "session"), "")
    file = own_sessions.newest(sessions(entry_id).glob("*.jsonl"))
    if file is None or file.stat().st_mtime < since:
        return ""
    return file.stem.partition("_")[2]


# Notes session ``sid`` as the last one of the project in ``workspace``.
def ended(entry_id: str, workspace: Path, sid: str) -> bool:
    own_sessions.note_last(entry_id, workspace, sid, _ID)
    return bool(_ID.fullmatch(sid or ""))


# ---- Its options and settings

# Returns: (pi's own arguments for the options ``given``, the project's paths they name): a path
#   is one of the project's (``workspace``), "@" files as pi's own command line takes them.
# Errors: ValueError for a path that is not in the project.
def arguments(given: own_sessions.Given, workspace: Path, model: str = ""
              ) -> tuple[list[str], list[str], list[Path]]:
    root = Path(workspace).resolve()
    options: list[str] = []
    files: list[str] = []
    named: list[Path] = []
    for flag, value in given.options:
        if flag == "--approve":
            continue
        if flag == "@" or flag in PATHS:
            path = (root / value).resolve()
            if not path.is_relative_to(root) or not path.exists():
                raise ValueError(f"the task's pi: line names {value!r}, which is not in the project")
            if flag == "@":
                files.append(f"@{path}")
                continue
            named.append(path)
            value = str(path)
        if flag == "--models":
            # (Its models are "haskap/<name>" to it, whatever connection serves them.)
            value = ",".join(n.strip().removeprefix(model.split("/", 1)[0] + "/")
                             for n in value.split(",") if n.strip())
        if value is None:
            options.append(flag)
        elif flag in VALUED:
            options += [flag, value]
        else:
            options.append(f"{flag}={value}" if value else flag)
    return options, files, named


# Returns: (the settings of the project's .pi/settings.json these runs give, pi's options for the
#   files its settings name (LOADS), the paths to keep read-only, ``said`` (what is not given)
#   without them): ``workspace`` the project, which the task trusts.
def project_settings(workspace: Path, said: list[str]
                     ) -> tuple[dict, list[str], tuple[Path, ...], list[str]]:
    from adapters._shared.injail import project_config

    doc, _why = project_config.read_json(Path(workspace) / ".pi" / "settings.json")
    if not isinstance(doc, dict):
        return {}, [], (), said
    root = Path(workspace).resolve()
    said = [s for s in said if not s.startswith("its .pi/settings.json's ")]
    given, options, ro = {}, [], []
    for key, value in doc.items():
        if key in RUNS_OWN:
            said.append(f"its .pi/settings.json's {key} ({RUNS_OWN[key]})")
        elif key not in LOADS:
            if key != "packages":
                given[key] = value
        else:
            for name in value if isinstance(value, list) else ():
                path = (root / ".pi" / str(name)).resolve()
                if path.is_relative_to(root) and path.exists():
                    options += [LOADS[key], str(path)]
                    ro.append(path)
                else:
                    said.append(f"its .pi/settings.json's {key} {name} (not a path in the project "
                                "Haskap can give)")
    themes = root / ".pi" / "themes"
    if themes.is_dir() and not themes.is_symlink():
        options += ["--theme", str(themes)]
        ro.append(themes)
    return given, options, tuple(ro), said
