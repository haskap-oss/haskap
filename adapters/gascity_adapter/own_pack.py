# adapters/gascity_adapter/own_pack.py
# Purpose: A project's own Gas City pack (a task's "pack: FOLDER" line): its agents, named
#   sessions, formulas, orders, skills, prompt fragments, overlays, MCP servers, scripts,
#   commands, doctor checks and services, and the packs it imports, given to the city beside
#   the Gastown pack. It is read here, on Haskap's side, and copied into the run's scratch; the
#   shim imports the copy into the city and its rig (Gas City's documented [imports]).
#   What a pack may say is Gas City's pack format (docs/reference/specs/pack-spec.md). Every
#   command line of it (pre_start, session_setup, session_live, on_boot, on_death, scale_check,
#   an order's exec and check, a formula's check script) is run by Gas City as `sh -c <line>`,
#   and the shell the city finds first is Haskap's checked one (checked_sh): checked first, then
#   run confined and without the run's grant. A formula's check script, which Gas City starts by
#   its path, is started through that shell too (``_check_scripts``), and so are a pack's own
#   commands, doctor checks and their fixes (``_programs``) and its services (``_services``:
#   given to the city alone, in a pack of their own, as Gas City refuses a rig's pack that has
#   any). An overlay's files and the MCP servers land in a session's own folder, where each agent
#   is given what its folder holds through Haskap's controls as its session starts
#   (injail/claude_project_mcp.py, injail/project_session.py).
#   The packs it imports are found and pinned by pack_imports.py, each taken as the pack itself
#   is, into packs/ of the copy.
#   What would run a program with no check, or start an agent another way than through Haskap's
#   wrapper, is refused by name, with the reason (NOT_TAKEN, AGENT_KEYS): never left out in
#   silence.
# Used by: adapters/gascity_adapter/runner.py; tests/entries/test_gascity_city.py,
#   tests/entries/test_gascity_own_pack.py.

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import tomllib
from pathlib import Path

from adapters._shared import project_copy
from adapters._shared.injail import plain_file
from adapters.gascity_adapter import pack_imports
from harness.runtime import file_lock, plain_copy

# The name the city imports it by: its agents are own.<name>.
BINDING = "own"
# What of a pack is taken, by its place in the folder.
TAKEN = ("agents", "assets", "commands", "doctor", "formulas", "mcp", "orders", "overlay",
         "skills", "template-fragments", "prompts")
# What is not, and why.
NOT_TAKEN = {
    "commands": "write each as commands/<name>/run.sh, Gas City's current form",
    "doctor": "write each as doctor/<name>/run.sh, Gas City's current form",
    "providers": "Haskap starts each agent itself; name the coding agent of one in its agent.toml "
                 "(provider = \"codex\")",
    "runtimes": "every session runs in this sandbox's tmux",
    "webhook": "nothing reaches this sandbox from outside",
    "agent": "give each agent a folder of its own, agents/<name>/",
}
# The agents Gas City gives a pack's MCP servers to (internal/materialize/mcp_project.go) that a
# pack works with here.
MCP_HOSTS = ("claude-code", "gemini-cli", "opencode")
# The agents Gas City puts a pack's skills in the folder of (internal/materialize/skills.go); the
# others are told of them in their prompts (_tell_skills). (Codex too in Gas City, but the folder
# it reads them from is covered by Haskap, which offers it checked skills only.)
SKILL_HOSTS = ("claude-code", "gemini-cli", "opencode", "pi")
# Where in the copy the packs it imports are, its services (a pack of the city's alone) and, in
# assets/, what starts its formulas' check scripts.
IMPORTED = "packs"
SERVICES = "services"
CHECKS = "haskap-checks"
# The tables of pack.toml that are taken.
TABLES = ("pack", "imports", "named_session", "patches", "global", "pricing", "formulas", "orders",
          "service", "agent_defaults")
# What its [agent_defaults] may set: what every agent of it is given, but not which agent it is.
DEFAULTS = ("append_fragments", "context_advisory", "default_sling_formula", "wake_mode")
# What an agent may set (Gas City's agent.toml): what it is, when it runs and the lines it runs
# (`fallback`, which its own packs still write, does nothing any more).
AGENT_KEYS = frozenset({
    "append_fragments", "assigned_work_defer_limit", "attach", "auto_reclaim_stale_claims",
    "context_advisory", "default_sling_formula", "depends_on", "description", "dir",
    "drain_timeout", "env", "fallback", "idle_timeout", "inject_assigned_skills", "inject_fragments",
    "lifecycle", "max_active_sessions", "max_session_age", "max_session_age_jitter",
    "min_active_sessions", "mouse_mode", "name", "namepool", "nudge", "on_boot", "on_death",
    "overlay_dir", "pre_start", "prompt_template", "provider", "scale_check", "scope", "session_live",
    "session_setup", "session_setup_script", "sleep_after_idle", "sling_query", "suspended",
    "tmux_alias", "wake_mode", "work_dir", "work_query"})
# What a [[patches.agent]] may set besides: what it adds to an agent's lists or takes from its env.
PATCH_KEYS = AGENT_KEYS | {"env_remove", "inject_fragments_append", "pre_start_append",
                           "session_live_append", "session_setup_append"}
# Why the others are not.
AGENT_NOT = {
    "mcp": "put them in the pack's mcp/ folder, Gas City's current form",
    "skills": "put them in the pack's skills/ folder, Gas City's current form",
    "pool": "write each as the agent's own setting (min_active_sessions, scale_check and so on), "
            "Gas City's current form",
}
# The names Haskap reads in a pack's files. Gas City takes each in capitals too (its TOML reader
# finds a field whatever the case of its name), so one written so is refused, not passed over.
_READ = AGENT_KEYS | {
    "agent", "check", "command", "fix", "imports", "includes", "kind", "pack", "patches", "path",
    "process", "run", "service", "source", "start_command", "version", "provider", "args"}
# The tables whose names are the pack's own: imports, variables.
_NAMED = ("imports", "env", "vars", "metadata")
# The variables an agent's env may not set: what finds its programs, what carries Haskap's
# controls, Gas City's own and the agents' own settings.
_ENV_KEPT = re.compile(
    r"(?i)^(PATH|HOME|SHELL|USER|LOGNAME|TERM|TMPDIR|.*_PROXY)$"
    r"|^(HASKAP|GC|BD|BEADS|DOLT|TMUX|XDG|GIT|ANTHROPIC|CLAUDE|OPENAI|CODEX|GEMINI|GOOGLE|COPILOT|"
    r"GH|GITHUB|KIMI|MOONSHOT|OPENCODE|PI)_")


# Returns: The names in ``doc`` that Haskap reads (_READ) written in another case, wherever they
#   are, but for the names of a table of the pack's own (_NAMED).
def _other_case(doc, own: bool = False) -> list[str]:
    if isinstance(doc, list):
        return [n for v in doc for n in _other_case(v)]
    if not isinstance(doc, dict):
        return []
    odd = [] if own else [k for k in doc if k not in _READ and k.casefold() in _READ]
    return odd + [n for k, v in doc.items() for n in _other_case(v, k in _NAMED and not own)]


# Returns: Why agent settings ``doc`` cannot be taken, a sentence for each, said of ``where``;
#   ``keys``: those that can be set there.
def _agent_problems(doc: dict, where: str, keys: frozenset[str] = AGENT_KEYS) -> list[str]:
    from adapters._shared.injail import confine

    out = [f"{where} sets {k}: " + AGENT_NOT.get(k, "Haskap starts each agent itself, with its "
                                                    "own controls")
           for k in doc if k not in keys]
    if ".." in Path(str(doc.get("overlay_dir") or "")).parts \
            or os.path.isabs(str(doc.get("overlay_dir") or "")):
        out.append(f"{where} sets overlay_dir outside the pack")
    env = doc.get("env") if isinstance(doc.get("env"), dict) else {}
    out += [f"{where} sets env {k}, which Haskap or Gas City sets"
            for k in (*env, *(doc.get("env_remove") or ()))
            if _ENV_KEPT.match(str(k)) or confine.is_loader_env(str(k))]
    return out


# Returns: ``path`` read as TOML.
# Errors: ValueError when it cannot be, or writes a name Haskap reads in another case.
def _toml(path: Path, said: str) -> dict:
    try:
        doc = tomllib.loads(plain_file.read_text(path))
    except (OSError, ValueError) as exc:
        raise ValueError(f"the pack's {said} could not be read: {exc}") from exc
    if odd := _other_case(doc):
        raise ValueError(f"the pack's {said} writes {', '.join(sorted(set(odd)))} with capitals, "
                         "which Haskap does not read; write each in small letters")
    return doc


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


# Has each check script of the formula at ``path``, of the pack at ``dest``, started through
# Haskap's checked shell ``shell``: a program of its own in the pack's assets/ (Gas City starts a
# check only from a pack or the city: internal/dispatch/ralph.go) that runs the script by that
# shell, its path in the formula's place of the script's.
# Errors: ValueError for one Haskap cannot follow.
def _check_scripts(path: Path, shell: Path, dest: Path) -> None:
    from adapters._shared import host_agents

    text = path.read_text(encoding="utf-8")
    said = f"formulas/{path.name}"
    for script in sorted(_checks(_toml(path, said))):
        name = re.sub(r"[^A-Za-z0-9]+", "-", f"{dest.name}-{path.stem}-{script}").strip("-")
        folder, at = dest / "assets" / CHECKS, os.path.normpath(script)
        if at.startswith("../assets/"):
            # (A name with a formula's variable in it, "{target}.sh": each file it can be.)
            there, last = dest / os.path.dirname(at)[3:], os.path.basename(at)
            every = [p for p in sorted(there.glob("*")) if p.is_file() and re.fullmatch(
                re.sub(r"(\\\{)+.*?(\\\})+", ".*", re.escape(last)), p.name)]
            if not every or "{" in os.path.dirname(at):
                raise ValueError(f"the pack's {said} names the check script {script!r}, which its "
                                 "assets/ do not hold")
            for one in every:
                host_agents.safe_write_program(folder / name / one.name, (
                    "#!/bin/sh\n# Written by Haskap: the pack's check script, checked first, run "
                    f"confined.\n{_checked(shell, [str(one)])}\n"))
            name += f"/{last}"
        elif "{" in script:
            raise ValueError(f"the pack's {said} names its check script {script!r} by a variable; "
                             "keep the scripts it may be in assets/ (../assets/{name}.sh)")
        else:
            # (Where Gas City looks for it: the task's folder, then the rig.)
            quoted = shlex.quote(script)
            host_agents.safe_write_program(folder / name, (
                "#!/bin/sh\n# Written by Haskap: the pack's check script, checked first, run "
                f"confined.\nif [ ! -e {quoted} ] && [ -e \"$GC_STORE_PATH\"/{quoted} ]; then\n"
                f"  exec {shlex.quote(str(shell))} -c "
                f"{shlex.quote('"$GC_STORE_PATH"/' + quoted)}\nfi\n"
                f"exec {shlex.quote(str(shell))} -c {shlex.quote(quoted)}\n"))
        text = re.sub(rf'(?m)^(\s*path\s*=\s*)(["\']){re.escape(script)}\2',
                      lambda m, p=name: f'{m.group(1)}"../assets/{CHECKS}/{p}"', text)
    path.write_text(text, encoding="utf-8")
    if left := [c for c in _checks(_toml(path, said)) if not c.startswith(f"../assets/{CHECKS}/")]:
        raise ValueError(f"the pack's {said} names its check script {left[0]!r} in a way Haskap "
                         'does not read; write it as path = "..." on its own line')


# What tells Gas City's own start of a session from a line of the pack's.
LAUNCH = Path(__file__).resolve().parent / "shim" / "haskap_gc_launch.py"


# Writes Haskap's checked shell as the city's own ``sh`` (``folder``/bin/sh), each line it runs
# without the variables ``grants`` that hold the run's grant. Gas City only ever starts it as
# `sh -c <line>`; a script a checked line starts by `sh FILE` runs in the real one, inside the
# confinement that line has already. Gas City's own start of a session with a long prompt, which is
# such a line too, is run as it is (shim/haskap_gc_launch.py). ``risk``: the socket of Haskap's check in the jail, said
# here too, as Gas City starts a formula's check with an environment of its own making
# (internal/convergence/condition.go Environ). Returns: the shell those lines run in, as a program.
def checked_sh(folder: Path, grants: tuple[str, ...], risk: str = "") -> Path:
    from adapters._shared import host_agents

    checked = host_agents.write_checked_shell(folder / "checked")
    # (Said here and not in the city's environment, where tmux would start a Codex terminal
    # without the grant it needs: tmux starts it by the same checked shell.)
    shell = host_agents.safe_write_program(folder / "pack" / "bash", (
        "#!/bin/sh\n# Written by Haskap: the pack's command lines have none of the run's grant.\n"
        + (f"HASKAP_RISK_SOCKET={shlex.quote(risk)} " if risk else "")
        + f'HASKAP_CLIENT_ONLY={shlex.quote(",".join(grants))} exec {shlex.quote(str(checked))} "$@"\n'))
    host_agents.safe_write_program(folder / "bin" / "sh", (
        "#!/bin/sh\n# Written by Haskap: each command line Gas City runs is checked first.\n"
        "case \"${2:-}\" in '__gc_prompt='*) exec /usr/bin/python3 -I "
        f'{shlex.quote(str(LAUNCH))} {shlex.quote(str(shell))} "$@";; esac\n'
        f'case "${{1:-}}" in -c|-lc|-ec) exec {shlex.quote(str(shell))} "$@";; esac\n'
        'exec /bin/sh "$@"\n'))
    return shell


# Returns: The line that has Haskap's checked shell ``shell`` run ``words``, with the arguments its
#   program is given after them.
def _checked(shell: Path, words: list[str]) -> str:
    return f"exec {shlex.quote(str(shell))} -c {shlex.quote(shlex.join(words) + ' \"$@\"')} " \
           f'{shlex.quote(words[0])} "$@"'


# Returns: ``value`` as TOML (what a pack.toml or a manifest of one can hold).
def _toml_of(value) -> str:
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(str(k))} = {_toml_of(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_toml_of(v) for v in value) + "]"
    # (JSON's strings, numbers and true and false are TOML's, but for DEL, escaped here.)
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


# Moves each .claude/settings.json of the overlays of the pack at ``dest`` (overlay/, an agent's, and
# each folder ``named`` as an overlay_dir) into the settings.local.json beside it. Gas City copies
# an overlay into the folder a session starts in, and the city's own settings.json is read-only to
# the whole run, so a session there could not start. Claude Code's sessions are given both files
# the same way, through Haskap's controls (injail/claude_project_mcp.py).
# Errors: ValueError for one that is not a JSON object.
def _overlay_settings(dest: Path, named: set[str]) -> None:
    from adapters._shared.injail import claude_settings

    overlays = {dest / "overlay", *dest.glob("agents/*/overlay"), *(dest / n for n in named),
                *(a / n for a in dest.glob("agents/*") for n in named)}
    for path in sorted({p for o in overlays for p in o.rglob("settings.json")
                        if p.parent.name == ".claude"}):
        local, both = path.with_name("settings.local.json"), {}
        for one in (path, local):
            if not one.is_file():
                continue
            try:
                doc = json.loads(one.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                doc = None
            if not isinstance(doc, dict):
                raise ValueError(f"the pack's {one.relative_to(dest)} is not a JSON object")  # noqa: TRY004
            both = claude_settings.merge(both, doc)
        path.unlink()
        local.write_text(json.dumps(both, indent=1) + "\n", encoding="utf-8")


# Has each program the pack at ``dest`` offers as a command of its own (commands/) or a doctor
# check (doctor/, its fix too) started through Haskap's checked shell ``shell``: a program beside
# it that runs it by that shell, named in its manifest in the program's place.
# Returns: What cannot be, each said.
def _programs(dest: Path, shell: Path) -> list[str]:
    from adapters._shared import host_agents

    wrong = []
    for kind, manifest, scripts in (("commands", "command.toml", {"run": "run.sh"}),
                                    ("doctor", "doctor.toml", {"run": "run.sh", "fix": "fix.sh"})):
        for folder in sorted(p for p in (dest / kind).rglob("*") if p.is_dir()):
            said = folder.relative_to(dest)
            doc = _toml(folder / manifest, f"{said}/{manifest}") \
                if (folder / manifest).is_file() else {}
            for key, usual in scripts.items():
                named = str(doc.get(key) or usual)
                script = Path(os.path.normpath(folder / named))
                if not script.is_relative_to(dest) or "{{" in named:
                    wrong.append(f"{said} names a script Haskap cannot follow ({named})")
                elif script.is_file():
                    doc[key] = f"haskap-{key}"
                    host_agents.safe_write_program(folder / doc[key], (
                        "#!/bin/sh\n# Written by Haskap: the pack's program, checked first, run "
                        f"confined.\n{_checked(shell, [str(script)])}\n"))
            if any(str(doc.get(k, "")).startswith("haskap-") for k in scripts):
                (folder / manifest).unlink(missing_ok=True)
                (folder / manifest).write_text(
                    "".join(f"{json.dumps(k)} = {_toml_of(v)}\n" for k, v in doc.items()),
                    encoding="utf-8")
    return wrong


# Returns: The pack's ``services`` (its [[service]] tables) as the city is given them: one that
#   runs a program has it started by Haskap's checked shell ``shell`` in the pack's own folder
#   ``home``, through a program in ``scripts``.
# Errors: ValueError for one that cannot be read.
def _services(services: list, home: Path, shell: Path, scripts: Path) -> list[dict]:
    from adapters._shared import host_agents

    out = []
    for one in services:
        one = json.loads(json.dumps(one, default=str))
        if one.get("kind") == "proxy_process":
            words = (one.get("process") or {}).get("command") or []
            if not words or not all(isinstance(w, str) for w in words) \
                    or not re.fullmatch(r"[A-Za-z0-9][\w-]*", str(one.get("name"))):
                raise ValueError(f"the pack's service {one.get('name')} names no command to run")
            program = host_agents.safe_write_program(scripts / f"service-{one['name']}", (
                "#!/bin/sh\n# Written by Haskap: the pack's service, checked first, run confined.\n"
                f"cd {shlex.quote(str(home))} && {_checked(shell, words)}\n"))
            one["process"]["command"] = [str(program)]
        out.append(one)
    return out


# Copies the pack at ``src`` (a folder of the working copy) into ``dest`` as the city is given
# it, the packs it imports with it; ``shell``: Haskap's checked shell its programs are started
# by, ``scripts``: the folder Haskap's own of them are written into, ``root``: the folder a pack
# it imports from beside it must be in, ``host``: the city's agent. Returns: what of its imports the
# city already has and which were fetched, each said.
# Errors: ValueError naming everything of it that cannot be taken.
def take(src: Path, dest: Path, shell: Path, scripts: Path, root: Path | None = None,
         host: str = "claude-code") -> list[str]:
    file_lock.rmtree(dest, ignore_errors=True)
    notes: list[str] = []
    services: list[dict] = []
    # (Every pack taken, by where it is from: one two packs import is taken once.)
    places: dict[Path, Path] = {src.resolve(): dest}
    todo = [(src, root or src.parent, "the pack")]
    try:
        while todo:
            at, top, said = todo.pop(0)
            for path, its_top, name in _take_one(at, places[at.resolve()], shell, scripts, top,
                                                 host, said, notes, services, places, dest):
                todo.append((path, its_top, name))
    except ValueError:
        file_lock.rmtree(dest, ignore_errors=True)
        raise
    if services:
        (dest / SERVICES).mkdir()
        (dest / SERVICES / "pack.toml").write_text(
            f'[pack]\nname = "{BINDING}-{SERVICES}"\nschema = 2\n' + "".join(
                "\n[[service]]\n" + "".join(f"{json.dumps(k)} = {_toml_of(v)}\n"
                                            for k, v in one.items()) for one in services),
            encoding="utf-8")
    return notes


# Fits the packs in ``dest`` (as ``take`` copied them) to the coding agents that run them: ``hosts``,
# each of their agents' by name; ``names``, what the city calls each provider an agent.toml or a
# patch names; ``covers``, the paths of a session's folder Haskap covers for a host; ``seat``, where
# ``dest`` will be in the city. An agent Gas City gives no skills to is told of them in its prompt.
# Returns: the agents not told, each said.
# Errors: ValueError naming every overlay and every agent's MCP servers a session could not be given.
def fit(dest: Path, hosts: dict[str, str], names: dict[str, str],
        covers: dict[str, tuple[str, ...]], seat: Path) -> list[str]:
    wrong = [w for h in dict.fromkeys(hosts.values()) if covers.get(h)
             for w in _under_covers(dest, h, covers[h], hosts)]
    # (A pack's own mcp/ is every one of its agents'.)
    packs = [dest, *(p for p in (dest / IMPORTED).glob("*") if p.is_dir())]
    wrong += [f"its agent {a.name} would be given MCP servers, which Gas City gives to Claude Code, "
              "Gemini CLI and OpenCode, not to the coding agent it is" for p in packs
              for a in sorted((p / "agents").glob("*")) if hosts.get(a.name, MCP_HOSTS[0])
              not in MCP_HOSTS and ((p / "mcp").is_dir() or (a / "mcp").is_dir())]
    if wrong:
        raise ValueError("the pack cannot be used as it is: " + "; ".join(wrong))
    for path in (*dest.rglob("agent.toml"), *dest.rglob("pack.toml")):
        _name_providers(path, names)
    return _tell_skills(dest, seat, hosts)


# Has the agent.toml or the patches of the pack.toml at ``path`` name each provider as ``names``
# does.
# Errors: ValueError when one is written in a way Haskap does not read.
def _name_providers(path: Path, names: dict[str, str]) -> None:
    text = path.read_text(encoding="utf-8")
    out, inside = [], path.name == "agent.toml"
    for line in text.splitlines():
        head = re.match(r"\s*\[+\s*([^\]]+?)\s*\]+\s*(#.*)?$", line)
        if head:
            inside = head.group(1).replace(" ", "") == "patches.agent" \
                and path.name == "pack.toml"
        named = re.match(r"""(\s*provider\s*=\s*)(["'])([^"']*)\2(\s*(?:#.*)?)$""", line)
        if inside and named and named.group(3) in names:
            line = f"{named.group(1)}{json.dumps(names[named.group(3)])}{named.group(4)}"
        out.append(line)
    text = "\n".join(out) + "\n"
    doc = tomllib.loads(text)
    tables = [doc] if path.name == "agent.toml" else (doc.get("patches") or {}).get("agent") or []
    if left := [t["provider"] for t in tables if t.get("provider")
                and t["provider"] not in names.values()]:
        raise ValueError(f"the pack's {path.parent.name}/{path.name} names its provider "
                         f"{left[0]!r} in a way Haskap does not read; write it as provider = "
                         '"..." on its own line')
    path.unlink()
    path.write_text(text, encoding="utf-8")


# Returns: What of the overlays of the packs in ``dest`` a session of ``host`` could not be given
#   (``hosts``: each agent's), each said: what lands where Haskap covers its folder (``covers``),
#   and an overlay for Gas City's own provider of it, as Haskap starts that agent as a provider of
#   its own.
def _under_covers(dest: Path, host: str, covers: tuple[str, ...],
                  hosts: dict[str, str]) -> list[str]:
    name = "Codex" if host == "codex" else "GitHub Copilot CLI"
    own = "codex" if host == "codex" else "copilot"
    out = []
    for path in sorted(p for p in dest.rglob("*") if p.is_file()):
        rel = path.relative_to(dest)
        parts = rel.parts
        if "overlay" not in parts:
            continue
        at = parts.index("overlay")
        if at > 1 and parts[at - 2] == "agents" and hosts.get(parts[at - 1]) != host:
            continue
        inside = parts[at + 1:]
        if inside[:1] == ("per-provider",):
            if inside[1:2] == (own,):
                out.append(f"it has {rel}: Haskap starts {name} as a provider of its own, which "
                           "Gas City gives no overlay of its own; put it in overlay/ itself")
            continue
        there = "/".join(inside)
        if any(there == c or there.startswith(c + "/") for c in covers):
            out.append(f"it has {rel}: {name} trusts the folder it opens in, so what would run "
                       "there unchecked is given from your project's own files only")
    return out


# Tells each agent of the packs in ``dest`` whose host (``hosts``) Gas City gives no skills of
# them, at the end of its prompt: each one's file in the city (``seat``: where ``dest`` will be), to
# read when its work is what the skill is for. Returns: the agents not told, each said.
def _tell_skills(dest: Path, seat: Path, hosts: dict[str, str]) -> list[str]:
    # Returns: a line for each skill in ``folder``.
    def lines(folder: Path) -> list[str]:
        out = []
        for skill in sorted(folder.glob("*/SKILL.md")):
            head = re.search(r"(?m)^description:\s*(.+)$",
                             skill.read_text(encoding="utf-8", errors="replace"))
            said = head.group(1).strip().strip("\"'").replace("{{", "{ {") if head else ""
            out.append(f"- `{skill.parent.name}`{': ' + said if said else ''} "
                       f"(`{seat / skill.relative_to(dest)}`)")
        return out

    packs = [dest, *sorted(p for p in (dest / IMPORTED).glob("*") if p.is_dir())]
    shared = [ln for p in packs for ln in lines(p / "skills")]
    notes = []
    for agent in sorted(a for p in packs for a in (p / "agents").glob("*") if a.is_dir()):
        told = [*lines(agent / "skills"), *shared]
        if not told or hosts.get(agent.name, SKILL_HOSTS[0]) in SKILL_HOSTS:
            continue
        prompt = next((agent / n for n in ("prompt.template.md", "prompt.md.tmpl", "prompt.md")
                       if (agent / n).is_file()), None)
        if prompt is None:
            notes.append(f"its agent {agent.name} is not told of its skills: it has no prompt of "
                         "its own (agents/<name>/prompt.md)")
            continue
        with prompt.open("a", encoding="utf-8") as f:
            f.write("\n\n## Skills available to this session\n\nWhen your work is what one of "
                    "these is for, read its file first and follow it:\n\n" + "\n".join(told)
                    + "\n")
    return notes


# Copies the one pack at ``src``, ``said`` in words, into ``dest`` as ``take`` says; adds its
# services to ``services``, what is said of it to ``notes`` and the place of each pack it imports,
# in ``main``, to ``places``. Returns: the packs it imports that are not taken yet: (its folder,
# the folder its own neighbours must be in, what it is in words).
def _take_one(src: Path, dest: Path, shell: Path, scripts: Path, root: Path, host: str, said: str,
              notes: list[str], services: list[dict], places: dict[Path, Path],
              main: Path) -> list[tuple[Path, Path, str]]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with file_lock.temporary_folder(dir=dest.parent, prefix=".pack-") as held:
        _hold(src, root, Path(held))
        return _take_held(Path(held), src, dest, shell, scripts, root, host, said, notes, services,
                          places, main)


# Copies what is taken of the pack at ``src`` (in the folder ``root``) to ``held``, where no agent of the project can
#   change it: what is looked at is then what is given. A link in it is one there too, and refused as such.
# Errors: ValueError when it is no pack; OSError.
def _hold(src: Path, root: Path, held: Path) -> None:
    top, rel = project_copy.place(src, root)
    if src.is_symlink() or not plain_copy.copy_file(top, f"{rel}/pack.toml".lstrip("/"), held / "pack.toml"):
        raise ValueError(f"pack: {src.name} is not a Gas City pack: it has no pack.toml")
    for name in TAKEN:
        if (src / name).is_symlink():
            (held / name).symlink_to(".")
        elif (src / name).is_dir():
            project_copy.copy_folder(src / name, root, held / name)


# As _take_one, with ``held``, Haskap's own copy of the pack at ``src``.
def _take_held(held: Path, src: Path, dest: Path, shell: Path, scripts: Path, root: Path, host: str,
               said: str, notes: list[str], services: list[dict], places: dict[Path, Path],
               main: Path) -> list[tuple[Path, Path, str]]:
    doc = _toml(held / "pack.toml", "pack.toml")
    wrong = [f"it has {n}: {NOT_TAKEN.get(n, 'Haskap does not know what it would run')}"
             for n in doc if n not in TABLES]
    if host not in MCP_HOSTS and (held / "mcp").is_dir():
        wrong.append("it has mcp/: Gas City gives MCP servers to Claude Code, Gemini CLI and "
                     "OpenCode, not to this city's agent")
    if (doc.get("pack") or {}).get("includes"):
        wrong.append("it has pack.includes: write each as [imports.<name>], Gas City's current form")
    imports, more = {}, []
    for name, one in (doc.get("imports") or {}).items():
        try:
            path, top, what = _import(name, one, src, root)
        except ValueError as exc:
            wrong.append(f"it imports {name}: {exc}")
            continue
        notes.append(what)
        if path is None:
            continue
        key = path.resolve()
        if key not in places:
            slug = re.sub(r"[^A-Za-z0-9]+", "-", str(name)).strip("-") or "pack"
            places[key] = main / IMPORTED / f"{slug}-{len(places)}"
            more.append((path, top, f"the pack {name} it imports"))
        imports[name] = {**{k: v for k, v in (one if isinstance(one, dict) else {}).items()
                            if k not in ("source", "version")},
                         "source": os.path.relpath(places[key], dest)}
        if not imports[name]["source"].startswith("."):
            imports[name]["source"] = "./" + imports[name]["source"]
    for one in (doc.get("patches") or {}).get("agent") or []:
        wrong += _agent_problems(one, f"its patch of {one.get('name')}", PATCH_KEYS)
    wrong += [f"its agent_defaults set {k}: " + (
        "name the coding agent of each in its own agent.toml" if k == "provider" else
        "Haskap starts each agent itself, with its own controls")
        for k in doc.get("agent_defaults") or {} if k not in DEFAULTS]
    if list((held / "formulas").rglob("*.formula.json")):
        wrong.append("it has a .formula.json: write it as .toml, Gas City's current form")
    links = [p for d in TAKEN for p in ((held / d), *(held / d).rglob("*")) if p.is_symlink()]
    wrong += [f"{p.relative_to(held)} is a link" for p in links[:5]]
    settings = list((doc.get("patches") or {}).get("agent") or [])
    if not links:
        for path in sorted((held / "agents").glob("*/agent.toml")):
            where = f"agent {path.parent.name}"
            settings.append(_toml(path, f"agents/{path.parent.name}/agent.toml"))
            wrong += _agent_problems(settings[-1], where)
    if wrong:
        raise ValueError(f"{said} cannot be used as it is: " + "; ".join(wrong))
    dest.mkdir(parents=True)
    for name in TAKEN:
        if (held / name).is_dir():
            shutil.copytree(held / name, dest / name)
    _overlay_settings(dest, {str(a["overlay_dir"]) for a in settings if a.get("overlay_dir")})
    # (Its imports are this copy's own folders, and its services the city's alone.)
    text = _without_tables((held / "pack.toml").read_text(encoding="utf-8"), ("imports", "service"))
    (dest / "pack.toml").write_text(text, encoding="utf-8")
    left = _toml(dest / "pack.toml", "pack.toml")
    if {k: v for k, v in doc.items() if k not in ("imports", "service")} != left:
        raise ValueError("the pack's pack.toml writes its imports or services in a way Haskap does "
                         "not read; write each as a table of its own, [imports.name] or [[service]]")
    (dest / "pack.toml").write_text(text + "".join(
        f"\n[imports.{json.dumps(name)}]\n" + "".join(f"{json.dumps(k)} = {_toml_of(v)}\n"
                                                      for k, v in one.items())
        for name, one in imports.items()), encoding="utf-8")
    if wrong := _programs(dest, shell):
        raise ValueError(f"{said} cannot be used as it is: " + "; ".join(wrong))
    services += _services(doc.get("service") or [], dest, shell, scripts)
    for path in sorted((dest / "formulas").rglob("*.toml")):
        _check_scripts(path, shell, dest)
    return more


# Returns: (the folder of the pack ``one`` imports by ``name`` for the pack at ``src``, or None
#   when the city has it already; the folder its own neighbours must be in; what is said of it).
# Errors: ValueError when it cannot be had.
def _import(name: str, one, src: Path, root: Path) -> tuple[Path | None, Path, str]:
    given = one if isinstance(one, dict) else {"source": one}
    source = pack_imports.read_source(str(given.get("source") or ""))
    if pack_imports.is_bundled(source):
        return None, root, f"its import {name} is the city's own already"
    if not source.url:
        path = Path(os.path.normpath(src / source.folder))
        if not path.is_relative_to(root) or os.path.realpath(path) != str(
                Path(os.path.realpath(root)) / path.relative_to(root)) or not path.is_dir():
            raise ValueError(f"there is no folder {source.folder!r} for it in the project")
        return path, root, f"its import {name} is {source.folder}"
    try:
        # (A neighbour of a fetched pack is in the repository fetched.)
        tree, path, what = pack_imports.fetched(source, str(given.get("version") or ""))
    except pack_imports.Withheld as exc:
        raise ValueError(str(exc)) from None
    return path, tree, f"its import {name} is {what}"


# Returns: pack.toml's ``text`` without its [name...] and [[name...]] tables for each of ``names``.
def _without_tables(text: str, names: tuple[str, ...]) -> str:
    out, skip = [], False
    for line in text.splitlines():
        head = re.match(r"\s*\[+\s*([^\]]+?)\s*\]+\s*(#.*)?$", line)
        if head:
            skip = head.group(1).split(".")[0].strip().strip('"') in names
        if not skip:
            out.append(line)
    return "\n".join(out) + "\n"


# Returns: Whether ``path`` (as the task names it) is a folder in ``ws``, not reached by a link.
def inside(ws: Path, path: str) -> bool:
    at = os.path.normpath(os.path.join(ws, path))
    return at.startswith(str(ws) + os.sep) and os.path.realpath(at) == os.path.realpath(
        ws) + at[len(str(ws)):] and os.path.isdir(at)
