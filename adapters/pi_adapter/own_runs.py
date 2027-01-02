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
#   * the settings of a trusted project's .pi/settings.json (injail/project_config.py,
#     pi_settings), but those
#     that are the run's (its model, its shell, where sessions go).
#   A run an orchestrator hosts, a skill pack's (no session is kept), and Windows and Mac runs
#   are as runner.py's header says.
# Used by: adapters/pi_adapter/runner.py; tests/entries/test_pi_own_runs.py.

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path

from adapters._shared import own_sessions
from harness.runtime import anchored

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

# Returns: The folder the project's sessions are kept in, the only one its runs are given.
def sessions(at: own_sessions.Place) -> Path:
    return own_sessions.kept(own_sessions.own(at, _bring), SESSIONS, _FILE)


# Copies to ``folder`` the project's sessions of when every project's were kept together: those whose
# first line names a working copy of it.
def _bring(at: own_sessions.Place, folder: Path) -> None:
    for file in (at.home / SESSIONS).glob("*.jsonl"):
        head = own_sessions.first_line(file.parent, file.name)
        if own_sessions.worked_in(at, str(head.get("cwd") or "")):
            own_sessions.brought(at.home, f"{SESSIONS}/{file.name}", folder)


# Returns: The file of the session ``sid`` names (its id, or how it starts).
# Errors: ValueError when none, or several, have it.
def _file_of(at: own_sessions.Place, sid: str) -> Path:
    if not _ID.fullmatch(sid):
        raise ValueError(f"{sid!r} is no session's id")
    folder = sessions(at)
    exact = list(folder.glob(f"*_{sid}.jsonl"))
    if not exact:
        # (Another project's, named by its whole id: a copy of it.)
        there = next((p.name for p in (at.home).glob(f"{SESSIONS}/*_{sid}.jsonl")), "") or next(
            (p.name for p in at.home.glob(f"{own_sessions.APART}/*/{SESSIONS}/*_{sid}.jsonl")), "")
        if there and own_sessions.fetched(at, folder.parent, f"{SESSIONS}/{there}"):
            exact = [folder / there]
    found = exact or list(folder.glob(f"*_{sid}*.jsonl"))
    if len(found) != 1:
        raise ValueError(f"pi has {'more than one session' if found else 'no session'} {sid} kept")
    return found[0]


# Returns: pi's options for the session the options ``given`` go on with ([] for a new one),
#   those taken out of them.
# Errors: ValueError when there is none.
def resumed(at: own_sessions.Place, given: own_sessions.Given) -> list[str]:
    named, fork = given.pop("--session"), given.pop("--fork")
    if given.pop("--continue") is not None or "last" in (named, fork):
        sid = own_sessions.last(at, _ID)
        if not sid:
            raise own_sessions.NoSession("there is no earlier session of pi to go on with")
        named, fork = (None, sid) if fork else (sid, None)
    if not named and not fork:
        return []
    file = _file_of(at, named or fork)
    if fork:
        return ["--fork", str(file)]
    moved(file, at.workspace)
    return ["--session", str(file)]


# Names ``workspace``, this run's working copy, as the folder of the session kept in ``file`` (the
# header).
def moved(file: Path, workspace: Path) -> None:
    first, _, rest = own_sessions.text(file.parent, file.name).partition("\n")
    try:
        head = json.loads(first)
    except ValueError:
        return
    if isinstance(head, dict) and head.get("type") == "session":
        own_sessions.put(file.parent, file.name, json.dumps(
            {**head, "cwd": str(Path(workspace).resolve())}, separators=(",", ":")) + "\n" + rest)


# Returns: The id of the session a run left: the one its events ``seen`` name, or for its
#   terminal (``since``, a time in seconds) the one written last; "" for none.
def session_of(at: own_sessions.Place, seen: Iterable[dict], since: float | None) -> str:
    if since is None:
        return next((str(e.get("id") or "") for e in seen if e.get("type") == "session"), "")
    file = own_sessions.newest(sessions(at).glob("*.jsonl"))
    if file is None or file.stat().st_mtime < since:
        return ""
    return file.stem.partition("_")[2]


# Notes session ``sid`` as the last one of the project in ``workspace``.
def ended(at: own_sessions.Place, sid: str) -> bool:
    if _ID.fullmatch(sid or ""):
        folder = sessions(at)
        for name in anchored.names_in(folder.parent, folder.name):
            if name.endswith(f"_{sid}.jsonl"):
                own_sessions.unbroken(at, folder, name)
    own_sessions.note_last(at, sid, _ID)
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
