# adapters/_shared/skills.py
# Purpose: Names a skill pack's skills to a host agent where it looks for them: a folder in
#   the run's scratch holding one link per skill, named by the skill, to its folder in the
#   pack's pinned source. The links are the run's own; the folders they lead to are bound
#   into the jail read-only (each runner adds them to its LaunchPlan's ``ro``), and the
#   folder of links itself is bound read-only after the scratch it is in (LaunchPlan
#   .sealed), so the host reads every skill exactly as pinned, can change none and can add
#   none.
#   A pack that is a Claude Code plugin also has its own agents and hooks linked into that
#   plugin folder the same way (link_plugin_parts), for Claude Code alone; a pack of several
#   plugins (pack.plugins) has one plugin folder made per plugin (make_pack_plugins).
# Used by: adapters/claude_code_adapter/runner.py (a plugin folder given by --plugin-dir),
#   adapters/codex_adapter/runner.py ($CODEX_HOME/skills), adapters/opencode_adapter/runner.py
#   (its "skills" setting).

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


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
# agents, its hooks and the folders its hooks run programs from) in ``plugin``, the plugin
# folder Claude Code is given, one link each named as Claude Code reads it, leading to its
# folder in the pack's pinned source; its hooks folder made of links to its own files with
# Haskap's hooks.json, every command hook run through Haskap's check first (checked_hooks_folder,
# injail folder ``shared``); nothing for a run of no pack, or a pack with none.
# Returns: The folders the jail must bind read-only, in order.
def link_plugin_parts(pack_id: str, plugin: Path, shared: Path) -> tuple[Path, ...]:
    if not pack_id:
        return ()
    from harness.entries import packs, registry

    pack = registry.get(pack_id)
    parts = packs.plugin_parts(pack) if pack is not None else ()
    more = packs.more_agents(pack) if parts else ()
    for name, target in parts:
        place = plugin / name
        _unlink(place)
        if name == "hooks":
            checked_hooks_folder(target, place, shared, doc=packs.hooks_doc(pack),
                                 bash=windows_bash(pack))
        elif name == "agents" and more:
            # Its agents folder's files with those it keeps elsewhere (pack.plugin
            # more_agents), each a link in a folder made for this run.
            place.mkdir(parents=True, exist_ok=True)
            for f in (*sorted(target.iterdir()), *more):
                _unlink(place / f.name)
                link_to(f, place / f.name)
        else:
            link_to(target, place)
    return tuple(dict.fromkeys((*(target for _name, target in parts),
                                *(f.parent for f in more))))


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


# A pack of several Claude Code plugins made ready for one run (make_pack_plugins).
@dataclass(frozen=True)
class MadePlugins:
    folders: tuple[Path, ...]       # each plugin's folder, for --plugin-dir
    ro: tuple[Path, ...]            # what the jail must bind read-only
    rest: tuple[tuple[str, Path], ...]  # the skills offered that are in none of its plugins
    workflows: bool                 # some plugin offers Workflow scripts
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
            link_to(target, place)
        # Its whole folder, read-only: every entry linked here, and its hooks, are in it.
        ro.append(p.root)
        if p.hooks is not None:
            checked_hooks_folder(p.hooks, folder / "hooks", shared, bash=windows_bash(pack))
        folders.append(folder)
    return MadePlugins(folders=tuple(folders), ro=tuple(dict.fromkeys(ro)), rest=rest,
                       workflows=any(p.workflows is not None for p in plugins),
                       commands=any(p.commands is not None for p in plugins))
