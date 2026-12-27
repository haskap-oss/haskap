# adapters/gascity_adapter/own_pack.py
# Purpose: A project's own Gas City pack (a task's "pack: FOLDER" line): its agents, named
#   sessions, formulas, orders, skills, prompt fragments and scripts, given to the city beside
#   the Gastown pack. It is read here, on Haskap's side, and copied into the run's scratch; the
#   shim imports the copy into the city and its rig (Gas City's documented [imports]).
#   What a pack may say is Gas City's pack format (docs/reference/specs/pack-spec.md). Every
#   command line of it (pre_start, session_setup, session_live, on_boot, on_death, scale_check,
#   an order's exec and check, a formula's check script) is run by Gas City as `sh -c <line>`,
#   and the shell the city finds first is Haskap's checked one (checked_sh): checked first, then
#   run confined and without the run's grant. A formula's check script, which Gas City starts by
#   its path, is started through that shell too (``_check_scripts``).
#   What would run a program with no check, or start an agent another way than through Haskap's
#   wrapper, is refused by name, with the reason (NOT_TAKEN, AGENT_KEYS): never left out in
#   silence.
# Used by: adapters/gascity_adapter/runner.py; tests/entries/test_gascity_city.py.

from __future__ import annotations

import os
import re
import shlex
import shutil
import tomllib
from pathlib import Path

# The name the city imports it by: its agents are own.<name>.
BINDING = "own"
# What of a pack is taken, by its place in the folder.
TAKEN = ("agents", "assets", "formulas", "orders", "skills", "template-fragments", "prompts")
# What is not, and why.
NOT_TAKEN = {
    "commands": "Gas City starts a pack's own commands with no check",
    "doctor": "Gas City starts a pack's own doctor checks with no check",
    "mcp": "put MCP servers in the project's .mcp.json, which Haskap gives its agents",
    "overlay": "it would write an agent's own settings into its folder; put them in the project",
    "providers": "every agent runs as the run's own agent and model",
    "runtimes": "every session runs in this sandbox's tmux",
    "service": "Gas City starts a pack's own services with no check",
    "webhook": "nothing reaches this sandbox from outside",
    "agent": "give each agent a folder of its own, agents/<name>/",
    "doctors": "Gas City starts a pack's own doctor checks with no check",
}
# The tables of pack.toml that are taken.
TABLES = ("pack", "imports", "named_session", "patches", "global", "pricing", "formulas", "orders")
# What an agent may set (Gas City's agent.toml): what it is, when it runs and the lines it runs.
AGENT_KEYS = frozenset({
    "append_fragments", "assigned_work_defer_limit", "attach", "auto_reclaim_stale_claims",
    "context_advisory", "default_sling_formula", "depends_on", "description", "dir",
    "drain_timeout", "env", "idle_timeout", "inject_assigned_skills", "inject_fragments",
    "lifecycle", "max_active_sessions", "max_session_age", "max_session_age_jitter",
    "min_active_sessions", "name", "namepool", "nudge", "on_boot", "on_death", "pre_start",
    "prompt_template", "scale_check", "scope", "session_live", "session_setup",
    "sleep_after_idle", "sling_query", "suspended", "tmux_alias", "wake_mode", "work_dir",
    "work_query"})
# Why the others are not.
AGENT_NOT = {
    "session_setup_script": 'write it as session_setup = ["sh the-script.sh"], which is checked',
    "overlay_dir": NOT_TAKEN["overlay"], "mcp": NOT_TAKEN["mcp"],
}
# The variables an agent's env may not set: what finds its programs, what carries Haskap's
# controls, Gas City's own and the agents' own settings.
_ENV_KEPT = re.compile(
    r"(?i)^(PATH|HOME|SHELL|USER|LOGNAME|TERM|TMPDIR|.*_PROXY)$"
    r"|^(HASKAP|GC|BD|BEADS|DOLT|TMUX|XDG|GIT|ANTHROPIC|CLAUDE|OPENAI|CODEX|GEMINI|GOOGLE|COPILOT|"
    r"GH|GITHUB|KIMI|MOONSHOT|OPENCODE|PI)_")
# The packs the city already has: an import of one is what it has.
_THERE = re.compile(r"github\.com/gastownhall/(gascity|gascity-packs)\b")


# Returns: Why agent settings ``doc`` cannot be taken, a sentence for each, said of ``where``.
def _agent_problems(doc: dict, where: str) -> list[str]:
    from adapters._shared.injail import confine

    out = [f"{where} sets {k}: " + AGENT_NOT.get(k, "every agent is started as Haskap starts "
                                                    "the run's own agent")
           for k in doc if k not in AGENT_KEYS]
    env = doc.get("env") if isinstance(doc.get("env"), dict) else {}
    out += [f"{where} sets env {k}, which Haskap or Gas City sets" for k in env
            if _ENV_KEPT.match(k) or confine.is_loader_env(k)]
    return out


# Returns: ``path`` read as TOML.
# Errors: ValueError when it cannot be.
def _toml(path: Path, said: str) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"the pack's {said} could not be read: {exc}") from exc


# Returns: Every check script a formula ``doc`` names (its steps' [steps.check.check] path,
#   wherever a step is).
def _checks(doc) -> set[str]:
    out: set[str] = set()
    if isinstance(doc, dict):
        inner = doc.get("check")
        if isinstance(inner, dict) and isinstance(inner.get("path"), str):
            out.add(inner["path"])
        for v in doc.values():
            out |= _checks(v)
    elif isinstance(doc, list):
        for v in doc:
            out |= _checks(v)
    return out


# Has each check script of the formula at ``path`` started through Haskap's checked shell
# ``shell``: a program of its own in ``to`` that runs the script by that shell, its path in the
# formula's place of the script's.
def _check_scripts(path: Path, shell: Path, to: Path) -> None:
    from adapters._shared import host_agents

    text = path.read_text(encoding="utf-8")
    for script in sorted(_checks(_toml(path, f"formulas/{path.name}"))):
        name = re.sub(r"[^A-Za-z0-9]+", "-", f"{path.stem}-{script}").strip("-")
        program = host_agents.safe_write_program(to / name, (
            "#!/bin/sh\n# Written by Haskap: the pack's check script, checked first, run confined.\n"
            f"exec {shlex.quote(str(shell))} -c {shlex.quote(shlex.quote(script))}\n"))
        text, n = re.subn(rf'(?m)^(\s*path\s*=\s*)(["\']){re.escape(script)}\2',
                          lambda m, p=program: f'{m.group(1)}"{p}"', text)
        if not n:
            raise ValueError(f"the pack's formula {path.name} names its check script {script!r} in "
                             'a way Haskap does not read; write it as path = "..." on its own line')
    path.write_text(text, encoding="utf-8")


# Writes Haskap's checked shell as the city's own ``sh`` (``folder``/bin/sh), each line it runs
# without the variables ``grants`` that hold the run's grant. Gas City only ever starts it as
# `sh -c <line>`; a script a checked line starts by `sh FILE` runs in the real one, inside the
# confinement that line has already. Returns: the shell those lines run in, as a program.
def checked_sh(folder: Path, grants: tuple[str, ...]) -> Path:
    from adapters._shared import host_agents

    checked = host_agents.write_checked_shell(folder / "checked")
    # (Said here and not in the city's environment, where tmux would start a Codex terminal
    # without the grant it needs: tmux starts it by the same checked shell.)
    shell = host_agents.safe_write_program(folder / "pack" / "bash", (
        "#!/bin/sh\n# Written by Haskap: the pack's command lines have none of the run's grant.\n"
        f'HASKAP_CLIENT_ONLY={shlex.quote(",".join(grants))} exec {shlex.quote(str(checked))} "$@"\n'))
    host_agents.safe_write_program(folder / "bin" / "sh", (
        "#!/bin/sh\n# Written by Haskap: each command line Gas City runs is checked first.\n"
        f'case "${{1:-}}" in -c|-lc|-ec) exec {shlex.quote(str(shell))} "$@";; esac\n'
        'exec /bin/sh "$@"\n'))
    return shell


# Copies the pack at ``src`` (a folder of the working copy) into ``dest`` as the city is given
# it; ``shell``: Haskap's checked shell its formulas' check scripts are started by, ``scripts``:
# the folder those are written into. Returns: what of its imports the city already has, each
# said.
# Errors: ValueError naming everything of it that cannot be taken.
def take(src: Path, dest: Path, shell: Path, scripts: Path) -> list[str]:
    if src.is_symlink() or not (src / "pack.toml").is_file():
        raise ValueError(f"pack: {src.name} is not a Gas City pack: it has no pack.toml")
    doc = _toml(src / "pack.toml", "pack.toml")
    wrong = [f"it has {n}: {NOT_TAKEN.get(n, 'Haskap does not know what it would run')}"
             for n in doc if n not in TABLES]
    wrong += [f"it has {d.name}/: {NOT_TAKEN[d.name]}" for d in sorted(src.iterdir())
              if d.is_dir() and d.name in NOT_TAKEN]
    notes = []
    for name, one in (doc.get("imports") or {}).items():
        source = str(one.get("source") if isinstance(one, dict) else one)
        if _THERE.search(source):
            notes.append(f"its import {name} is the city's own already")
        else:
            wrong.append(f"it imports {name} ({source}), which cannot be fetched in this sandbox: "
                         "put what you need of it in the pack")
    for one in (doc.get("patches") or {}).get("agent") or []:
        wrong += _agent_problems(one, f"its patch of {one.get('name')}")
    links = [p for d in TAKEN for p in (src / d).rglob("*") if p.is_symlink()]
    wrong += [f"{p.relative_to(src)} is a link" for p in links[:5]]
    for path in sorted((src / "agents").glob("*/agent.toml")):
        where = f"agent {path.parent.name}"
        wrong += _agent_problems(_toml(path, f"agents/{path.parent.name}/agent.toml"), where)
    if wrong:
        raise ValueError("the pack cannot be used as it is: " + "; ".join(wrong))
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    for name in TAKEN:
        if (src / name).is_dir():
            shutil.copytree(src / name, dest / name)
    # (Its imports are the city's: its own tables are written without them.)
    text = (src / "pack.toml").read_text(encoding="utf-8")
    (dest / "pack.toml").write_text(_without_imports(text), encoding="utf-8")
    left = _toml(dest / "pack.toml", "pack.toml")
    if left.get("imports") or {k: v for k, v in doc.items() if k != "imports"} != left:
        raise ValueError("the pack's pack.toml writes its imports in a way Haskap does not read; "
                         "write each as a table of its own, [imports.name]")
    for path in sorted((dest / "formulas").rglob("*.toml")):
        _check_scripts(path, shell, scripts)
    return notes


# Returns: pack.toml's ``text`` without its [imports...] tables.
def _without_imports(text: str) -> str:
    out, skip = [], False
    for line in text.splitlines():
        head = re.match(r"\s*\[+\s*([^\]]+?)\s*\]+\s*(#.*)?$", line)
        if head:
            skip = head.group(1).split(".")[0].strip().strip('"') == "imports"
        if not skip:
            out.append(line)
    return "\n".join(out) + "\n"


# Returns: Whether ``path`` (as the task names it) is a folder in ``ws``, not reached by a link.
def inside(ws: Path, path: str) -> bool:
    at = os.path.normpath(os.path.join(ws, path))
    return at.startswith(str(ws) + os.sep) and os.path.realpath(at) == os.path.realpath(
        ws) + at[len(str(ws)):] and os.path.isdir(at)
