# adapters/_shared/skills.py
# Purpose: Names a skill pack's skills to a host agent where it looks for them: a folder in
#   the run's scratch holding one link per skill, named by the skill, to its folder in the
#   pack's pinned source. The links are the run's own; the folders they lead to are bound
#   into the jail read-only (each runner adds them to its LaunchPlan's ``ro``), and the
#   folder of links itself is bound read-only after the scratch it is in (LaunchPlan
#   .sealed), so the host reads every skill exactly as pinned, can change none and can add
#   none.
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
