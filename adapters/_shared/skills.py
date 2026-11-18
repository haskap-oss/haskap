# adapters/_shared/skills.py
# Purpose: Names a skill pack's skills to a host agent where it looks for them: a folder in
#   the run's scratch holding one link per skill, named by the skill, to its folder in the
#   pack's pinned source. The links are the run's own; the folders they lead to are bound
#   into the jail read-only (each runner adds them to its LaunchPlan's ``ro``), and the
#   folder of links itself is bound read-only after the scratch it is in (LaunchPlan
#   .sealed), so the host reads every skill exactly as pinned, can change none and can add
#   none.
#   A pack that is a Claude Code plugin also has its own agents and hooks linked into that
#   plugin folder the same way (link_plugin_parts), for Claude Code alone.
# Used by: adapters/claude_code_adapter/runner.py (a plugin folder given by --plugin-dir),
#   adapters/codex_adapter/runner.py ($CODEX_HOME/skills), adapters/opencode_adapter/runner.py
#   (its "skills" setting).

from __future__ import annotations

import os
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
# folder in the pack's pinned source; nothing for a run of no pack, or a pack with none.
# Returns: The folders the jail must bind read-only, in order.
def link_plugin_parts(pack_id: str, plugin: Path) -> tuple[Path, ...]:
    if not pack_id:
        return ()
    from harness.entries import packs, registry

    pack = registry.get(pack_id)
    parts = packs.plugin_parts(pack) if pack is not None else ()
    for name, target in parts:
        place = plugin / name
        if place.is_symlink():
            place.unlink()
        os.symlink(target, place, target_is_directory=True)
    return tuple(target for _name, target in parts)
