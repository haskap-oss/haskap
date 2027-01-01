# adapters/_shared/skills.py
# Purpose: Names a skill pack's skills to a host agent where it looks for them: a folder in
#   the run's scratch holding one link per skill, named by the skill, to its folder in the
#   pack's pinned source. The links are the run's own; the folders they lead to are bound
#   into the jail read-only (each runner adds them to its LaunchPlan's ``ro``), and the
#   folder of links itself is bound read-only after the scratch it is in (LaunchPlan
#   .sealed), so the host reads every skill exactly as pinned, can change none and can add
#   none.
#   A pack that is a Claude Code plugin also has its own agents and hooks linked into that
#   plugin folder the same way (link_plugin_parts), for Claude Code; a pack of several
#   plugins (pack.plugins) has one plugin folder made per plugin (make_pack_plugins). A
#   plugin's hooks run on Codex and OpenCode too, through injail/plugin_hooks.py (plugin_hooks).
# Used by: adapters/claude_code_adapter/runner.py (a plugin folder given by --plugin-dir),
#   adapters/codex_adapter/runner.py ($CODEX_HOME/skills), adapters/opencode_adapter/runner.py
#   (its "skills" setting).

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import file_lock


# Makes ``place`` lead to ``target``: a symbolic link; on Windows, where a symbolic link needs
# an administrator or Developer Mode, a directory junction for a folder (which needs neither)
# and a copy of a file (what is placed here is read-only to the run either way).
def link_to(target: Path, place: Path) -> None:
    target = Path(target)
    if sys.platform != "win32":
        os.symlink(target, place, target_is_directory=target.is_dir())
    elif target.is_dir():
        import _winapi

        _winapi.CreateJunction(str(target.resolve()), str(place))
    else:
        shutil.copy2(target, place)


# Takes away what link_to put at ``place`` before (a link, a junction or a copied file).
def _unlink(place: Path) -> None:
    if place.is_symlink():
        place.unlink()
    elif sys.platform == "win32" and place.is_junction():
        place.rmdir()
    elif sys.platform == "win32" and place.is_file():
        place.unlink()


# Makes ``folder`` hold exactly one link per skill in ``skills`` ((name, folder) pairs, from
# RunContext.skills), each named by its skill and leading to its folder.
# Returns: The skill folders the jail must bind read-only, in order.
def link(skills: tuple[tuple[str, Path], ...], folder: Path) -> tuple[Path, ...]:
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        _unlink(old)
    for name, target in skills:
        link_to(target, folder / name)
    return tuple(target for _name, target in skills)


# Puts a skill pack's own Claude Code plugin parts (harness.entries.packs.plugin_parts: its
# agents, commands, hooks and the folders its hooks run programs from) in ``plugin``, the plugin
# folder Claude Code is given, one link each named as Claude Code reads it, leading to its
# folder in the pack's pinned source; its hooks folder made of links to its own files with
# Haskap's hooks.json, every command hook run through Haskap's check first (checked_hooks_folder,
# injail folder ``shared``); nothing for a run of no pack, or a pack with none.
# The sub-agents its author wrote for Codex (harness.entries.packs.codex_agents) are written there as
# Claude Code's, with the same instructions.
# Without ``agents`` its agents and commands are left out (a host that is not Claude Code: plugin_hooks).
# Returns: The folders the jail must bind read-only, in order.
def link_plugin_parts(pack_id: str, plugin: Path, shared: Path,
                      agents: bool = True) -> tuple[Path, ...]:
    if not pack_id:
        return ()
    import json

    from harness.entries import packs, registry

    pack = registry.get(pack_id)
    parts = tuple(p for p in (packs.plugin_parts(pack) if pack is not None else ())
                  if agents or p[0] not in ("agents", "commands"))
    more = packs.more_agents(pack) if pack is not None and agents else ()
    if more and "agents" not in dict(parts):
        _agent_files(pack, more, plugin / "agents")
    for name, target in parts:
        place = plugin / name
        _unlink(place)
        if name == "hooks":
            checked_hooks_folder(target, place, shared, doc=packs.hooks_doc(pack),
                                 bash=windows_bash(pack))
        elif name == "commands":
            commands_on_the_runs_model(target, place)
        elif name == "agents" and (more or (target / packs.READ_ME).exists()):
            # Its agents folder's files with those it keeps elsewhere (pack.plugin
            # more_agents), each a link in a folder made for this run; a note about the
            # folder is no agent.
            _agent_files(pack, (*(f for f in sorted(target.iterdir())
                                  if f.name != packs.READ_ME), *more), place)
        else:
            link_to(target, place)
    own = packs.codex_agents(pack) if pack is not None and agents else ()
    if own:
        if "agents" in dict(parts):
            raise ValueError(f"{pack_id} names its agents twice (pack.plugin and codex_agents)")
        place = plugin / "agents"
        _unlink(place)
        place.mkdir(parents=True, exist_ok=True)
        for a in own:
            (place / f"{a.dashed}.md").write_text(
                f"---\nname: {a.dashed}\n"
                f"description: {json.dumps(a.description, ensure_ascii=False)}\n---\n"
                + a.instructions, encoding="utf-8")
    return tuple(dict.fromkeys((*(target for _name, target in parts),
                                *(f.parent for f in more))))


# Puts agent files ``files`` of ``pack`` in folder ``place``, made when missing: a link to each, or, for
# agents written in words of their own (pack.plugin agent_tools), each with its tools in Claude
# Code's words (harness.entries.packs.agent_text).
def _agent_files(pack, files, place: Path) -> None:
    from harness.entries import packs

    place.mkdir(parents=True, exist_ok=True)
    for f in files:
        _unlink(place / f.name)
        if pack.manifest.pack.plugin.agent_tools:
            (place / f.name).write_text(packs.agent_text(pack, f), encoding="utf-8")
        else:
            link_to(f, place / f.name)


# Returns: On Windows, the bash.exe pack ``pack`` pins for its hook scripts (its tool ``bash``,
#   pack.platform_tools windows-x64: MSYS2's, for a script BusyBox's bash applet cannot run),
#   in its installation; None elsewhere, for a pack with none, or one not installed as pinned.
def windows_bash(pack) -> Path | None:
    if sys.platform != "win32" or pack is None:
        return None
    from harness.entries import packs

    try:
        return dict(packs.tools(pack)[1]).get("bash")
    except ValueError:
        return None


# Makes ``place`` the hooks folder Claude Code reads for hooks folder ``hooks`` of a pack's
#   pinned source: a link to each of its own files and folders (the programs its hooks run, as
#   ${CLAUDE_PLUGIN_ROOT}/hooks/... names them), and Haskap's hooks.json, its own with every
#   command hook run through Haskap's check first (harness.entries.packs.checked_hooks_of:
#   adapters/_shared/injail/hook_check.py in ``shared``), told the plugin's folder Claude Code
#   reads, the one above ``place``, and on Windows the pack's own bash (``bash``, windows_bash).
def checked_hooks_folder(hooks: Path, place: Path, shared: Path,
                         doc: dict | None = None, bash: Path | None = None) -> None:
    import json

    from harness.entries import packs

    place.mkdir(parents=True, exist_ok=True)
    for entry in sorted(hooks.iterdir()):
        if entry.name == "hooks.json":
            continue
        _unlink(place / entry.name)
        link_to(entry.resolve(), place / entry.name)
    (place / "hooks.json").write_text(json.dumps(
        packs.checked_hooks_of(hooks, shared, doc, plugin=place.parent, bash=bash), indent=2),
        encoding="utf-8")


# Copies commands folder ``commands`` of a plugin to ``place`` with the model a command names left
# out of its front matter, so that it runs on the run's, and without a note about the folder (a
# README.md); everything else as it is.
def commands_on_the_runs_model(commands: Path, place: Path) -> None:
    if place.exists():
        file_lock.rmtree(place)
    shutil.copytree(commands, place, symlinks=False,
                    ignore=shutil.ignore_patterns("README.md"))
    for f in place.rglob("*.md"):
        text = f.read_text(encoding="utf-8")
        end = text.find("\n---", 3) if text.startswith("---") else -1
        if end > 0:
            head = [line for line in text[:end].split("\n") if not line.startswith("model:")]
            f.chmod(0o644)
            f.write_text("\n".join(head) + text[end:], encoding="utf-8")


# A pack of several Claude Code plugins made ready for one run (make_pack_plugins).
@dataclass(frozen=True)
class MadePlugins:
    folders: tuple[Path, ...]       # each plugin's folder, for --plugin-dir
    ro: tuple[Path, ...]            # what the jail must bind read-only
    rest: tuple[tuple[str, Path], ...]  # the skills offered that are in none of its plugins
    workflows: bool                 # some plugin offers Workflow scripts, or writes them
    commands: bool                  # some plugin offers slash commands


# Makes one plugin folder per plugin of pack ``pack_id`` (manifest pack.plugins,
#   harness.entries.packs.pack_plugins) under ``under``, as its marketplace would install it:
#   its plugin.json naming it, a link per skill of ``skills`` that is in it (skills/<its
#   folder's name>),
#   a link to each other entry at its root (its agents, commands, Workflow scripts and every
#   folder they use, as ${CLAUDE_PLUGIN_ROOT} names them), and its hooks folder made of links
#   to its own files with its hooks.json Haskap's (packs.checked_hooks: each command hook run
#   through Haskap's check, injail folder ``shared``). None for a pack without plugins.
def make_pack_plugins(pack_id: str, skills: tuple[tuple[str, Path], ...], under: Path,
                      shared: Path) -> MadePlugins | None:
    import json

    from harness.entries import packs, registry

    pack = registry.get(pack_id) if pack_id else None
    plugins = packs.pack_plugins(pack) if pack is not None else ()
    if not plugins:
        return None
    by, rest = packs.skills_by_plugin(plugins, skills)
    # Each skill under its own folder's name in its plugin, as its marketplace installs it
    # (a skill listed under its plugin's name, packs.qualified, is "call-prep" there).
    folder_of = {s.name: Path(s.path).name for s in pack.manifest.pack.skills}
    folders, ro = [], []
    for p in plugins:
        folder = under / p.name
        (folder / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (folder / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": p.name}), encoding="utf-8")
        ro += link(tuple((folder_of.get(n, n), f) for n, f in by[p.name]), folder / "skills")
        for name, target in p.parts:
            place = folder / name
            _unlink(place)
            if target == p.commands and ((target / packs.READ_ME).exists() or any(
                    packs.frontmatter(f).get("model") for _n, f in packs.plugin_commands(target))):
                commands_on_the_runs_model(target, place)
            else:
                link_to(target, place)
        # Its whole folder, read-only: every entry linked here, and its hooks, are in it.
        ro.append(p.root)
        if p.hooks is not None:
            checked_hooks_folder(p.hooks, folder / "hooks", shared, bash=windows_bash(pack))
        folders.append(folder)
    return MadePlugins(folders=tuple(folders), ro=tuple(dict.fromkeys(ro)), rest=rest,
                       workflows=(pack.manifest.pack.workflow_tool
                                  or any(p.workflows is not None for p in plugins)),
                       commands=any(p.commands is not None for p in plugins))


# A skill pack's plugin hooks for a host that is not Claude Code (plugin_hooks).
@dataclass(frozen=True)
class PluginHooks:
    spec: str                           # what injail/plugin_hooks.py is told (base64)
    events: dict[str, int]              # each event with a hook: its hooks' limits added up
    ro: tuple[Path, ...]                # what the jail must bind read-only


# The longest one event's hooks may take together on Codex, in seconds, where a hook names no
# limit (injail/plugin_hooks.py DEFAULT_TIMEOUT is each one's).
HOOK_S = 600


# Returns: The command hooks of pack ``pack_id``'s Claude Code plugin or plugins (manifest
#   pack.plugin hooks, pack.plugins), each command run through Haskap's check first (injail
#   folder ``shared``), as injail/plugin_hooks.py runs them on Codex and OpenCode; a pack's one
#   plugin made of links in ``under``. None for a run of no pack, or a pack with none. A prompt
#   hook (a question to Claude Code's own model) has no like there and is left out.
def plugin_hooks(pack_id: str, under: Path, shared: Path) -> PluginHooks | None:
    import base64
    import json

    from harness.entries import packs, registry

    pack = registry.get(pack_id) if pack_id else None
    if pack is None or pack.manifest.pack is None:
        return None
    found: list[tuple[Path, dict]] = []
    ro: list[Path] = []
    if pack.manifest.pack.plugin is not None and pack.manifest.pack.plugin.hooks:
        place = under / pack.id
        place.mkdir(parents=True, exist_ok=True)
        ro += link_plugin_parts(pack_id, place, shared, agents=False)
        found.append((place, json.loads((place / "hooks" / "hooks.json").read_text(
            encoding="utf-8"))))
    for p in packs.pack_plugins(pack):
        if (doc := packs.checked_hooks(p, shared)) is not None:
            found.append((p.root, doc))
            ro.append(p.root)
    plugins, events = [], {}
    for root, doc in found:
        kept: dict[str, list] = {}
        for event, groups in doc["hooks"].items():
            for g in groups:
                hooks = [{k: h[k] for k in ("command", "timeout", "shell") if k in h}
                         for h in g["hooks"] if h.get("type") == "command"]
                if hooks:
                    kept.setdefault(event, []).append({"matcher": g.get("matcher") or "",
                                                       "hooks": hooks})
                    events[event] = events.get(event, 0) + sum(
                        int(h.get("timeout") or HOOK_S) for h in hooks)
        if kept:
            plugins.append({"root": str(root), "hooks": kept})
    if not plugins:
        return None
    spec = base64.b64encode(json.dumps({"plugins": plugins}).encode()).decode()
    return PluginHooks(spec=spec, events=events, ro=tuple(dict.fromkeys(ro)))
