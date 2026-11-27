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
from dataclasses import dataclass
from pathlib import Path


# Makes ``folder`` hold exactly one link per skill in ``skills`` ((name, folder) pairs, from
# RunContext.skills), each named by its skill and leading to its folder.
# Returns: The skill folders the jail must bind read-only, in order.
def link(skills: tuple[tuple[str, Path], ...], folder: Path) -> tuple[Path, ...]:
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        if old.is_symlink():
            old.unlink()
    for name, target in skills:
        os.symlink(target, folder / name, target_is_directory=True)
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
    for name, target in parts:
        place = plugin / name
        if place.is_symlink():
            place.unlink()
        if name == "hooks":
            checked_hooks_folder(target, place, shared, doc=packs.hooks_doc(pack))
        else:
            os.symlink(target, place, target_is_directory=True)
    return tuple(target for _name, target in parts)


# Makes ``place`` the hooks folder Claude Code reads for hooks folder ``hooks`` of a pack's
#   pinned source: a link to each of its own files and folders (the programs its hooks run, as
#   ${CLAUDE_PLUGIN_ROOT}/hooks/... names them), and Haskap's hooks.json, its own with every
#   command hook run through Haskap's check first (harness.entries.packs.checked_hooks_of:
#   adapters/_shared/injail/hook_check.py in ``shared``).
def checked_hooks_folder(hooks: Path, place: Path, shared: Path,
                         doc: dict | None = None) -> None:
    import json

    from harness.entries import packs

    place.mkdir(parents=True, exist_ok=True)
    for entry in sorted(hooks.iterdir()):
        if entry.name == "hooks.json":
            continue
        if (place / entry.name).is_symlink():
            (place / entry.name).unlink()
        os.symlink(entry.resolve(), place / entry.name, target_is_directory=entry.is_dir())
    (place / "hooks.json").write_text(json.dumps(packs.checked_hooks_of(hooks, shared, doc),
                                                 indent=2), encoding="utf-8")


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
#   its plugin.json naming it, a link per skill of ``skills`` that is in it (skills/<name>),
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
    folders, ro = [], []
    for p in plugins:
        folder = under / p.name
        (folder / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (folder / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": p.name}), encoding="utf-8")
        ro += link(by[p.name], folder / "skills")
        for name, target in p.parts:
            place = folder / name
            if place.is_symlink():
                place.unlink()
            os.symlink(target, place, target_is_directory=target.is_dir())
        # Its whole folder, read-only: every entry linked here, and its hooks, are in it.
        ro.append(p.root)
        if p.hooks is not None:
            checked_hooks_folder(p.hooks, folder / "hooks", shared)
        folders.append(folder)
    return MadePlugins(folders=tuple(folders), ro=tuple(dict.fromkeys(ro)), rest=rest,
                       workflows=any(p.workflows is not None for p in plugins),
                       commands=any(p.commands is not None for p in plugins))
