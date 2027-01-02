# adapters/pm_claude_skills_adapter/kept_by_project.py
# Purpose: What of PM Claude Skills' is each project's own (harness.entries.pack_kept): the table its CLI writes its schedules
#   in, so that no run on another project sets one, changes one or takes one away. Haskap looks at the table before each
#   run and after it (schedules.py), and the run says what it did with them. What the person told it of themself, its
#   sessions and its ledger are every project's.
# Used by: harness.entries.pack_kept, tests/entries/test_pm_claude_skills.py.

from __future__ import annotations

from pathlib import Path

from adapters.pm_claude_skills_adapter import schedules

BY_PROJECT = (schedules.FOLDER,)
# Haskap starts them, also those that a run in the Linux VM set.
HERE = (schedules.TABLE,)


# Writes in ``making``, the folder of a project that has none yet, the schedules that were set on it while every project's
#   were in one table of home ``home``.
def first(home: Path, making: Path) -> None:
    schedules.brought(Path(home), making)


# Looks at the schedules before a run on the project with folder ``mine`` starts. Returns: What the person is told.
def before(mine: Path, run_dir: Path | None, _entry, _given: dict) -> list[str]:
    if run_dir is not None:
        schedules.begins(mine.parents[1], mine.name, str(run_dir))
    return []


# Looks at them once the run in ``run_dir`` ended. Returns: What the person is told of what it did with them.
def after(mine: Path, run_dir: Path | None, _entry) -> list[str]:
    return schedules.ended(mine.parents[1], mine.name, str(run_dir)) if run_dir is not None else []
