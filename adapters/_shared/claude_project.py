# adapters/_shared/claude_project.py
# Purpose: Gives Claude Code (the claude-code entry, and Claude Code hosted for an orchestrator:
#   adapters/_shared/host_agents.py) its working copy's own Claude Code project configuration,
#   as the pinned Claude Code reads it with its default setting sources, through Haskap's
#   controls. Haskap starts it with no setting sources (`--setting-sources ""`, so nothing it
#   reads by itself can start a program outside Haskap's check), which withholds every project
#   file: checked with the pinned binary against a stand-in (2.1.328 on 2026-11-27, 2.1.332 on
#   2026-12-02), it then reads no
#   .claude/settings.json or settings.local.json, no .mcp.json, no project CLAUDE.md,
#   CLAUDE.local.md, .claude/rules or @imports, and no .claude/agents, commands or skills. Here
#   Haskap reads them before the session starts and gives each the way its own controls allow:
#   * the settings: .claude/settings.json, then .claude/settings.local.json over it, merged as
#     Claude Code merges its sources (lists joined without repeats, mappings merged, any other
#     value the later's), then put under Haskap's own --settings (which Claude Code reads as its
#     flag settings, over both): its hooks of every event, each command hook's line run by
#     Haskap's checked shell (checked first, confined, without the grant), those that may decide
#     a tool call (PreToolUse, PermissionRequest) through injail/claude_project_hook.py, which
#     keeps of their answer only what Haskap's controls allow; prompt and agent hooks as they
#     are but on the run's model; its permissions as host_agents.with_permissions gives them
#     (deny and ask rules, allow rules only for a tool Haskap already lets it use:
#     claude_allow_rules; additionalDirectories, disableBypassPermissionsMode; never
#     defaultMode); its project MCP approvals (enableAllProjectMcpServers, enabledMcpjsonServers,
#     disabledMcpjsonServers) for injail/claude_project_mcp.py, which starts each approved
#     .mcp.json server through Haskap's checked server (a headless session approves every
#     server not disabled, as Claude Code does in -p: its non_interactive approval); its other
#     settings as host_agents.with_settings gives them (never its model, plugins, sign-in
#     helpers, sandbox or disableAllHooks);
#   * its instructions (CLAUDE.md, .claude/CLAUDE.md, .claude/rules, their @imports), read by
#     Claude Code itself as it reads a project's: its working folder given by --add-dir with
#     CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1, which the pinned binary reads with no
#     setting sources, as "project instructions, checked into the codebase"; its
#     CLAUDE.local.md, which Claude Code reads only from a local setting source (whose
#     settings.local.json hooks it would run unchecked), by a folder of Haskap's given by
#     --add-dir too, whose CLAUDE.md imports it (injail/claude_project_mcp.local_md_stub):
#     Claude Code reads it there itself, at its own path, its @imports from its own folder,
#     labelled as project instructions (the "private project instructions" label is the local
#     source's alone), after the project's CLAUDE.md files and rules, as it reads it;
#   * its agents (.claude/agents/*.md), as --agents (the fields Claude Code's --agents takes;
#     never an agent's model, permissionMode, mcpServers, memory or isolation, each named); its
#     commands and skills (.claude/commands, .claude/skills) by a folder of Haskap's holding
#     links to them alone, read-only, as a project's .claude folder holds them (write_config_root:
#     the claude-code entry gives it by --project-config-root with the project setting source,
#     so they keep their own names, where its pinned binary is the one that was checked:
#     adapters/claude_code_adapter/runner.py), else as a plugin of links to them, read-only
#     (write_plugin: Claude Code names a plugin's "project:<name>");
#   * the hooks of an agent's, a skill's or a command's frontmatter (which Claude Code runs
#     while that agent, skill or command is active: an --agents agent's, as a flag setting's,
#     and a plugin skill's, as it runs a project's), given as its settings' hooks are
#     (checked_hooks: each command hook's line by Haskap's checked shell, those that may decide
#     a tool call through claude_project_hook.py): an agent's in its --agents definition
#     (agent_hooks), a skill or command with them as a copy of its file with those hooks, in
#     a folder of links to the rest of its own (write_plugin). Each file's frontmatter is found and
#     read as Claude Code itself does (injail/program_yaml.claude_head), so it runs no hook that
#     Haskap has not seen; a file of which that is not sure is not given.
#   The files given are bound read-only for the run (``sealed``); what is not given is named.
# Used by: adapters/claude_code_adapter/runner.py, adapters/_shared/host_agents.py (prepare).

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

# The project's settings files, in the order Claude Code reads them (later over earlier).
SETTINGS = (Path(".claude") / "settings.json", Path(".claude") / "settings.local.json")
MCP_JSON = Path(".mcp.json")
AGENTS = Path(".claude") / "agents"
COMMANDS = Path(".claude") / "commands"
SKILLS = Path(".claude") / "skills"
# The settings that approve its .mcp.json servers, its permission kinds given, the hook events
# whose hooks may decide a tool call, what a command hook may carry, Claude Code's merge of its
# setting sources and how each part of its settings is given (injail/claude_settings.py, which
# Haskap's session-start step in an orchestrator's jail runs too); and its own instructions
# Claude Code reads only from a local setting source, and how Haskap gives them
# (injail/claude_project_mcp.py).
from adapters._shared.injail import plain_file, program_yaml
from adapters._shared.injail.claude_project_mcp import LOCAL_MD, local_md_stub  # noqa: F401
from adapters._shared.injail.claude_settings import (  # noqa: F401
    CLAUDE_COMMAND_SETTINGS,
    DECIDING,
    HOOK_KEYS,
    MCP_KEYS,
    PERMISSIONS,
    checked_hooks,
    merge,
    split,
    with_project_settings,
)

# The fields of an agent file Claude Code's --agents takes as they are (its schema in the
# pinned binary), and those not given, with why.
AGENT_KEYS = ("tools", "disallowedTools", "skills", "maxTurns", "background", "effort",
              "omitClaudeMd", "autoCompactWindow", "initialPrompt")
AGENT_NOT_GIVEN = {"model": "every agent is on the run's model",
                   "permissionMode": "the session's permission mode is Haskap's",
                   "mcpServers": "its own MCP servers would start outside Haskap's check",
                   "memory": "its memory folder is in .claude, which is read-only for the run",
                   "isolation": "its own worktree is not offered"}
# The plugin name Claude Code is given the project's commands and skills under.
PLUGIN = "project"
INJAIL = Path(__file__).resolve().parent / "injail"
HOOK_FILTER = INJAIL / "claude_project_hook.py"


@dataclass
class Project:
    # Its settings, merged (the hooks, permissions and MCP approvals still in them).
    settings: dict = field(default_factory=dict)
    # Its agents for --agents ({name: definition}).
    agents: dict = field(default_factory=dict)
    # Its commands and skills ((name, folder) of each skill; the commands folder or None).
    skills: tuple = ()
    commands: Path | None = None
    # The hooks of an agent's frontmatter ({agent name: its hooks}) and of a command's or
    # skill's ({its file: (its frontmatter, its body)}), as written (agent_hooks, write_plugin
    # give them through Haskap's controls).
    agent_hooks: dict = field(default_factory=dict)
    # What of each agent's file only some runs give ({agent name: {key of AGENT_NOT_GIVEN: value}}:
    # claude_code_adapter/own_runs.agents), said among ``withheld`` until then.
    agent_more: dict = field(default_factory=dict)
    hooked: dict = field(default_factory=dict)
    # Of its commands folder: what is not given ({a file or link there}), and the text of each
    # command that a link there leads to (given as a copy: where it is, the run may write).
    left: set = field(default_factory=set)
    linked: dict = field(default_factory=dict)
    # Whether a command or skill names a model, or Claude Code's question tool.
    names_model: bool = False
    asks: bool = False
    # Its CLAUDE.local.md, or None.
    local_md: Path | None = None
    # The project files given, kept read-only for the run.
    sealed: tuple = ()
    # What is not given, each said.
    withheld: list = field(default_factory=list)

    # Returns: Whether there is anything to give.
    def __bool__(self) -> bool:
        return bool(self.settings or self.agents or self.skills or self.commands)


# Returns: The project's Claude Code configuration in ``folder`` (its working copy), read as
#   described above; nothing for a folder with none.
def read(folder: Path) -> Project:
    folder = Path(folder)
    p = Project()
    for rel in SETTINGS:
        path = folder / rel
        if path.is_symlink() or plain_file.leads_out(path, folder):
            p.withheld.append(f"{rel} (a link, which Haskap does not follow)")
            continue
        if not path.is_file():
            continue
        try:
            doc = json.loads(plain_file.read_text(path, within=folder))
        except (OSError, ValueError) as exc:
            # (Claude Code skips a settings file it cannot parse, saying so.)
            p.withheld.append(f"{rel} (not JSON Claude Code would read: {exc})")
            continue
        if not isinstance(doc, dict):
            p.withheld.append(f"{rel} (not a JSON object)")
            continue
        p.settings = merge(p.settings, doc)
        p.sealed += (path,)
    if (folder / MCP_JSON).is_file() and not (folder / MCP_JSON).is_symlink():
        p.sealed += (folder / MCP_JSON,)
    local = folder / LOCAL_MD
    if local.is_file():
        p.local_md = local
        if not local.is_symlink():
            p.sealed += (local,)
    _read_agents(folder, p)
    _read_skills(folder, p)
    return p


def _tools(value) -> list[str]:
    if isinstance(value, str):
        return [t.strip() for t in value.split(",") if t.strip()]
    return [str(t) for t in value or []]


# Returns: What the outcome says of agent ``name``'s key ``k`` of AGENT_NOT_GIVEN.
def _agent_said(name: str, k: str) -> str:
    return f"its agent {name}'s {k} ({AGENT_NOT_GIVEN[k]})"


# Returns: The folder ``rel`` of the project ``folder``, None for none: one that is a link, or in one that leads out
#   of the project, is said in ``p``.
def _own(rel: Path, folder: Path, p: Project) -> Path | None:
    root = folder / rel
    why = "a link, which Haskap does not follow" if root.is_symlink() else \
        "in a link that leads out of the project" if plain_file.leads_out(root, folder) else ""
    if why and root.is_dir():
        p.withheld.append(f"its {rel} ({why})")
    return root if root.is_dir() and not why else None


def _read_agents(folder: Path, p: Project) -> None:
    root = _own(AGENTS, folder, p)
    if root is None:
        return
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(folder)
        if path.is_symlink() and path.is_dir():
            p.withheld.append(f"its agents in {rel} (a link, which Haskap does not follow)")
            continue
        if path.suffix != ".md":
            continue
        if path.is_symlink():
            p.withheld.append(f"its agent {rel} (a link)")
            continue
        try:
            data, body, _sure = program_yaml.claude_head(plain_file.read_text(path, within=folder))
        except (OSError, ValueError) as exc:
            p.withheld.append(f"its agent {rel} ({exc})")
            continue
        name, description = data.get("name"), data.get("description")
        if not isinstance(name, str) or not name or not isinstance(description, str):
            p.withheld.append(f"its agent {rel} (no name and description)")
            continue
        agent = {"description": description, "prompt": body.strip()}
        for k in AGENT_KEYS:
            if k in data:
                agent[k] = _tools(data[k]) if k in ("tools", "disallowedTools", "skills") \
                    else data[k]
        p.withheld += [_agent_said(name, k) for k, _why in AGENT_NOT_GIVEN.items()
                       if k in data and not (k == "model" and data[k] == "inherit")]
        p.agent_more[name] = {k: data[k] for k in (*AGENT_NOT_GIVEN, "observer") if k in data}
        if data.get("hooks"):
            p.agent_hooks[name] = data["hooks"]
        p.agents[name] = agent
    if p.agents:
        p.sealed += (root,)


def _read_skills(folder: Path, p: Project) -> None:
    def check(path: Path, what: str, linked: bool = False) -> bool:
        try:
            text = plain_file.read_text(path, within=folder)
            data, body, sure = program_yaml.claude_head(text)
        except (OSError, ValueError) as exc:
            p.withheld.append(f"{what} ({exc})")
            return False
        if not sure:
            # (Given through Haskap's controls, in a copy of its file: write_plugin.)
            p.hooked[path] = ({"hooks": {}, **data}, body)
        elif linked:
            p.linked[path] = text
        p.names_model |= "model" in data
        p.asks |= "AskUserQuestion" in json.dumps(data.get("allowed-tools") or "")
        return True

    # Every command of ``at``, one that a link in the project leads to too, as Claude Code finds them;
    # ``above``: the folders it is in.
    def each(at: Path, above: tuple, linked: bool) -> list[Path]:
        found, others = [], []
        for entry in sorted(at.iterdir()):
            link = linked or entry.is_symlink()
            if entry.is_symlink() and plain_file.leads_out(entry, folder):
                p.withheld.append(f"its command {entry.relative_to(folder)} (a link that leads out of the project)")
            elif entry.is_dir():
                real = entry.resolve()
                if real not in above:
                    inner = each(entry, (*above, real), link)
                    found += inner
                    if link and not inner:
                        p.left.add(entry)     # (The run may write one there.)
                    continue
                p.withheld.append(f"its command {entry.relative_to(folder)} (a link to a folder it is in itself)")
            elif entry.suffix != ".md":
                if link:
                    p.left.add(entry)
                    others.append(entry.name)
                continue
            elif check(entry, f"its command {entry.relative_to(folder)}", link):
                found.append(entry)
                continue
            p.left.add(entry)
        if others:
            p.withheld.append(f"what is no command in its {at.relative_to(folder)} (behind a link): "
                              + ", ".join(others[:3]) + f" and {len(others) - 3} more" * (len(others) > 3))
        return found

    commands = _own(COMMANDS, folder, p)
    if commands is not None and each(commands, (commands.resolve(),), False):
        p.commands = commands
        p.sealed += (commands,)
    skills = _own(SKILLS, folder, p)
    if skills is not None:
        given = []
        for d in sorted(skills.iterdir()):
            md = d / "SKILL.md"
            if d.is_symlink() or not md.is_file() or md.is_symlink():
                if d.is_dir() or d.is_symlink():
                    p.withheld.append(f"its skill {d.name} (a link, or no SKILL.md)")
                continue
            if check(md, f"its skill {d.name}"):
                given.append((d.name, d))
        if given:
            p.skills = tuple(given)
            p.sealed += (skills,)


# Takes every command out of ``project`` that Claude Code would start by itself: its hooks, its settings', agents',
#   commands' and skills', and its command settings; that it had any is said among ``withheld``.
def without_hooks(project: Project) -> None:
    had = [k for k in ("hooks", *CLAUDE_COMMAND_SETTINGS) if project.settings.pop(k, None)]
    if had[:1] == ["hooks"] or project.agent_hooks or any(data["hooks"] for data, _body in project.hooked.values()):
        project.withheld.append("its hooks (this saved agent may run no commands)")
    project.withheld += [f"its {k} (this saved agent may run no commands)" for k in had if k != "hooks"]
    project.agent_hooks = {}
    project.hooked = {path: ({**data, "hooks": {}}, body) for path, (data, body) in project.hooked.items()}


# Returns: (Claude Code's control flags ``flags`` with ``project``'s settings given through
#   Haskap's controls (injail/claude_settings.with_project_settings: its permissions, its other
#   settings under the flags' own, its hooks after those already there); its MCP approvals;
#   what is not given, each said). ``env`` is the session's environment, ``shell`` Haskap's
#   checked shell (host_agents.write_checked_shell).
def with_project(flags: tuple[str, ...], env: dict, project: Project,
                 shell: Path) -> tuple[tuple[str, ...], dict, list[str]]:
    return with_project_settings(flags, env, project.settings, shell)


# Returns: (``project``'s agents for --agents, each with its frontmatter's hooks given as its
#   settings' are (checked_hooks: by Haskap's checked shell ``shell``, those that may decide a
#   tool call filtered, told the tools Haskap lets the session use, ``allowed``); what of them
#   is not given, each said).
def agent_hooks(project: Project, shell: Path, allowed) -> tuple[dict, list[str]]:
    out, said = {}, []
    for name, agent in project.agents.items():
        raw = project.agent_hooks.get(name)
        if raw is None:
            out[name] = agent
            continue
        hooks, left = checked_hooks(raw, shell, allowed)
        said += [f"its agent {name}'s {s.removeprefix('its ')}" for s in left]
        out[name] = {**agent, **({"hooks": hooks} if hooks else {})}
    return out, said


# Returns: The text of a command's or skill's file whose frontmatter ``data`` has hooks, those
#   given as its settings' are (checked_hooks), its body ``body`` as it is; what is not given.
def _hooked_text(data: dict, body: str, shell: Path, allowed, what: str
                 ) -> tuple[str, list[str]]:
    hooks, left = checked_hooks(data["hooks"], shell, allowed)
    data = {k: v for k, v in data.items() if k != "hooks"} | ({"hooks": hooks} if hooks else {})
    return program_yaml.claude_text(data, body), [f"{what}'s {s.removeprefix('its ')}" for s in left]


# Makes ``place`` a folder of links to each entry of ``folder`` (a skill's, or the commands
#   folder, its subfolders made the same way) but the files of ``texts`` ({file: its text}),
#   each written there instead, and those of ``left``, which are not there.
def _mirror(folder: Path, place: Path, texts: dict, left=frozenset()) -> None:
    import os

    place.mkdir(parents=True, exist_ok=True)
    for entry in sorted(folder.iterdir()):
        dest = place / entry.name
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        if entry in left:
            continue
        if entry in texts:
            dest.write_text(texts[entry], encoding="utf-8")
        elif entry.is_dir() and any(entry in f.parents for f in (*texts, *left)):
            _mirror(entry, dest, texts, left)
        else:
            os.symlink(entry, dest, target_is_directory=entry.is_dir())


# Returns: (the plugin folder ``dest`` naming ``project``'s commands and skills to Claude Code
#   (PLUGIN; links to them, a command or skill whose frontmatter has hooks a copy of its file
#   with them given through Haskap's controls, _hooked_text, beside links to the rest of its
#   folder), or None when it has none; what of their hooks is not given, each said).
#   ``shell`` is Haskap's checked shell, ``allowed`` the tools Haskap lets the session use.
def write_plugin(project: Project, dest: Path, shell: Path | None = None,
                 allowed=()) -> tuple[Path | None, list[str]]:
    if not project.skills and project.commands is None:
        return None, []
    (dest / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (dest / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": PLUGIN}),
                                                         encoding="utf-8")
    said = _write_tree(project, dest, dest, shell, allowed)
    return dest, said


# Returns: (the folder ``dest`` Claude Code is given as its project configuration root
#   (--project-config-root, with the project setting source: adapters/claude_code_adapter/
#   runner.py), holding only ``project``'s commands and skills as a project's .claude folder
#   holds them (.claude/commands, .claude/skills: links to them, a command or skill whose
#   frontmatter has hooks a copy of its file with them given through Haskap's controls, as for
#   write_plugin), so Claude Code names them as a project's, without a prefix; and nothing else:
#   no settings file, .mcp.json, agents, output styles, workflows or any other file a project's
#   configuration has; or None when it has none; what of their hooks is not given, each said).
def write_config_root(project: Project, dest: Path, shell: Path | None = None,
                      allowed=()) -> tuple[Path | None, list[str]]:
    if not project.skills and project.commands is None:
        return None, []
    (dest / ".claude").mkdir(parents=True, exist_ok=True)
    said = _write_tree(project, dest / ".claude", dest, shell, allowed)
    return dest, said


# Puts ``project``'s commands and skills in ``folder`` (its "skills" folder of links and its
#   "commands" link or folder), each one whose frontmatter has hooks a copy of its file with
#   them given through Haskap's controls (_hooked_text) in ``work`` (a skill's in
#   work/hooked-skills/<name>, beside links to the rest of its folder).
# Returns: What of their hooks is not given, each said.
# Errors: ValueError for hooks to give without Haskap's checked shell ``shell``.
def _write_tree(project: Project, folder: Path, work: Path, shell: Path | None,
                allowed) -> list[str]:
    import os

    from adapters._shared import skills

    if project.hooked and shell is None:
        raise ValueError("a project's skill or command hooks are given only with Haskap's "
                         "checked shell")
    said: list[str] = []
    texts: dict = {}
    for path, (data, body) in project.hooked.items():
        what = (f"its skill {path.parent.name}" if path.name == "SKILL.md"
                else f"its command {path.stem}")
        texts[path], left = _hooked_text(data, body, shell, allowed, what)
        said += left
    given = []
    for name, skill in project.skills:
        if skill / "SKILL.md" in texts:
            copy = work / "hooked-skills" / name
            _mirror(skill, copy, texts)
            given.append((name, copy))
        else:
            given.append((name, skill))
    skills.link(tuple(given), folder / "skills")
    link = folder / "commands"
    if link.is_symlink():
        link.unlink()
    if project.commands is not None:
        texts |= project.linked
        if project.left or any(project.commands in f.parents for f in texts):
            _mirror(project.commands, link, texts, project.left)
        else:
            os.symlink(project.commands, link, target_is_directory=True)
    return said
