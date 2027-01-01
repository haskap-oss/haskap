# adapters/_shared/project_copy.py
# Purpose: Copies of what is in the working copy, made on Haskap's side for a tool that changes, runs or is given
#   it: the whole project (mutmut mutates it, Pynguin imports it), some of its files (a linter's documents), or a
#   folder of it (an agent's plugin). An agent may be changing the project at that very moment, so every copy goes
#   through harness/runtime/plain_copy.py: a folder swapped for a link leads it to no file outside the project.
# Used by: adapters/{mutmut,pynguin}_adapter/runner.py (copy_project); adapters/{crewai,gascity,markdownlint_cli2,vale}_adapter/
#   runner.py (copy_files); adapters/{claude_code,codex,kimi_cli}_adapter/own_runs.py and
#   adapters/_shared/gemini_family.py (copy_plugin); adapters/copilot_cli_adapter/{own_runs,plugins}.py and
#   adapters/gascity_adapter/own_pack.py (copy_folder).

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from pathlib import Path, PurePath

from harness.runtime import anchored, file_lock, plain_copy

# Not copied: environments, caches and earlier runs' mutants.
SKIPPED = (".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".tox",
           ".nox", "mutants", ".mypy_cache", ".ruff_cache")
MAX_BYTES = 256 * 1024 * 1024


# Returns: The copy of ``workspace`` (without SKIPPED) made at ``dest``.
# Errors: ValueError past MAX_BYTES.
def copy_project(workspace: Path, dest: Path) -> Path:
    if dest.exists():
        file_lock.rmtree(dest)
    if not plain_copy.copy_tree(Path(workspace).resolve(), dest, links=False, leave_out=SKIPPED, most=MAX_BYTES):
        raise ValueError(f"the working copy is over {MAX_BYTES >> 20} MB")
    return dest


# Copies the plain files of ``workspace`` that ``wanted`` takes (it is given each one's path in there), those of
#   ``only`` when given instead of all, to the same paths in ``dest``. No link is copied or gone through.
# Returns: Their paths, sorted.
# Errors: ValueError, naming them as ``what``, when they hold more than ``most`` bytes.
def copy_files(workspace: Path, dest: Path, wanted: Callable[[PurePath], bool], *, most: int | None = None,
               what: str = "the working copy", only: Iterable[str] | None = None) -> list[str]:
    root, left, out = Path(workspace).resolve(), most, []
    if only is None:
        only = (os.path.relpath(os.path.join(at, name), root) for at, _dirs, names in os.walk(root) for name in names)
    for rel in sorted(map(PurePath, only)):
        if not wanted(rel):
            continue
        to = Path(dest) / rel
        if plain_copy.copy_file(root, rel.as_posix(), to, most=left):
            left = None if left is None else left - to.stat().st_size
            out.append(rel.as_posix())
        elif left is not None and (root / rel).is_file() and not (root / rel).is_symlink() \
                and (root / rel).stat().st_size > left:
            raise ValueError(f"{what} is over {most >> 20} MB")
    return out


# Returns: Where ``folder`` is, as plain_copy takes it: (the project at ``workspace``, its path in there, "" for the
#   project itself), or (the folder, "") for one that is not in the project.
def place(folder: Path, workspace: Path) -> tuple[Path, str]:
    folder, top = Path(folder), Path(workspace)
    for base in (top, top.resolve()):
        if folder.is_relative_to(base):
            rel = folder.relative_to(base).as_posix()
            return top.resolve(), "" if rel == "." else rel
    return folder, ""


# Copies ``folder`` to the new folder ``dest``, links as links: one in the project at ``workspace``, from there down
#   through no link. Nothing called as one of ``leave_out`` is copied.
# Errors: OSError.
def copy_folder(folder: Path, workspace: Path, dest: Path, leave_out: Iterable[str] = ()) -> None:
    root, rel = place(folder, workspace)
    plain_copy.copy_tree(root, dest, rel=rel, leave_out=leave_out)


# Copies ``folder``, a plugin or extension (which may be in the project at ``workspace``), to the new folder
#   ``dest``, nothing called as one of ``leave_out``. A link in it that leads to something in it does so in the copy,
#   or with ``follow`` is a copy of that instead; of one that leads out of it (or with ``follow`` to nothing, or round
#   in a circle) ``dest`` has nothing, and what follows says so.
# Returns: The paths of those links, sorted.
# Errors: OSError.
def copy_plugin(folder: Path, workspace: Path, dest: Path, *, follow: bool = False,
                leave_out: Iterable[str] = (".git",)) -> list[str]:
    folder, dest = Path(folder), Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    copy = dest.with_name(f".{dest.name}.haskap-copy")
    file_lock.rmtree(copy, ignore_errors=True)
    copy_folder(folder, workspace, copy, leave_out)
    # (Nobody else writes in the copy, so what is in it stays what it is looked at as.)
    top, left = Path(os.path.realpath(copy)), []
    links = [Path(at, n) for at, dirs, names in os.walk(top) for n in (*dirs, *names) if os.path.islink(os.path.join(at, n))]
    for link in links:
        to = Path(os.readlink(link))
        base = next((b for b in (folder, folder.resolve()) if to.is_absolute() and to.is_relative_to(b)), None)
        if base is not None:
            link.unlink()
            link.symlink_to(os.path.relpath(top / to.relative_to(base), link.parent))
    for link in links:
        if not Path(os.path.realpath(link)).is_relative_to(top):
            left.append(link.relative_to(top).as_posix())
    for rel in left:
        (top / rel).unlink()
    if follow:
        left += anchored.put_tree(top, dest.parent, dest.name)
        file_lock.rmtree(copy)
    else:
        copy.rename(dest)
    return sorted(left)
