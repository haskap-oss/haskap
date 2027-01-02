# harness/entries/key_files.py
# Purpose: The files of a run's own folder that hold a key or a sign-in of the person's: each adapter names its own
#   (Runner.key_files), and Haskap removes them when the run is over, however it ended; when Haskap was killed, as the
#   next run of any such entry begins; and once those that versions before left in the folders of earlier runs. Only the
#   named file goes, never through a link the run left, and never anything outside the run's own folder.
# Used by: harness.entries.run, tests/entries/test_key_files.py.

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import re
from pathlib import Path

from harness.entries import left_over
from harness.runtime import anchored

KIND = "key-files"
# The folders of a run that hold none of its steps' own.
NO_STEPS = ("scratch", "workspace", "outputs", "inputs", "given", ".git")
# {a run's own folder: its note}, of the runs of this process.
_HELD: dict[str, left_over.Note] = {}


# Returns: What the runner ``runner`` names: paths in the run's own folder, "*" for any one name.
def named(runner) -> tuple[str, ...]:
    return tuple(getattr(runner, "key_files", ()) or ())


# Begins a run of entry ``entry_id`` in ``scratch``, before its adapter writes there: what earlier ones left goes, and
#   this one's files are noted for whoever comes after it. Errors: OSError when that cannot be noted.
def begin(entry_id: str, runner, scratch: Path) -> None:
    for one in left_over.gone(KIND):
        where, names = one.what.get("scratch"), one.what.get("files")
        if isinstance(where, str) and isinstance(names, list) and where not in _HELD \
                and remove(Path(where), [n for n in names if isinstance(n, str)]):
            one.done()
    if names := named(runner):
        also(scratch, *names)
        with contextlib.suppress(OSError):
            _older(entry_id, names, Path(scratch))


# Notes ``names`` too, files of the run in ``scratch`` that Haskap is about to write. Errors: OSError.
def also(scratch: Path, *names: str) -> None:
    where = os.path.realpath(scratch)
    before = _HELD.get(where)
    had = before.what["files"] if before is not None else []
    _HELD[where] = left_over.note(KIND, {"scratch": where, "files": list(dict.fromkeys([*had, *names]))})
    if before is not None:
        before.done()


# The run of ``runner`` in ``scratch`` is over: its files go. (Also where it could not be noted.)
def over(runner, scratch: Path) -> None:
    one = _HELD.pop(os.path.realpath(scratch), None)
    gone = remove(Path(os.path.realpath(scratch)), [*named(runner), *(one.what["files"] if one is not None else ())])
    if one is not None:
        if gone:
            one.done()
        else:
            one.kept()


# Removes each file of ``scratch`` that ``names`` names. Returns: Whether none is left.
def remove(scratch: Path, names) -> bool:
    if os.path.islink(scratch) or not scratch.is_dir():
        return not os.path.lexists(scratch)
    gone = True
    for name in names:
        for rel in _files(scratch, name.split("/")):
            try:
                anchored.unlink(scratch, rel)
            except anchored.UnsafePath:
                continue            # (A link of the run's own stands there: none of Haskap's files is behind it.)
            except (OSError, ValueError):
                gone = gone and os.path.isdir(scratch / rel)        # (No file of Haskap's.)
    return gone


# Returns: The paths in ``scratch`` that the parts ``parts`` name ("*": any one name), no link on the way followed.
def _files(scratch: Path, parts: list[str], at: str = "") -> list[str]:
    here, rest = parts[0], parts[1:]
    if "*" in here:
        try:
            found = [n for n in (anchored.names_in(scratch, at) if at else os.listdir(scratch))
                     if fnmatch.fnmatchcase(n, here)]
        except (OSError, ValueError):
            return []
    else:
        found = [here]
    paths = [f"{at}/{n}" if at else n for n in found]
    return [p for q in paths for p in _files(scratch, rest, q)] if rest else paths


# Removes, once, the files ``names`` that versions before left in the folders of earlier runs' steps of entry ``entry_id``.
#   A run that goes on meanwhile is left alone, and looked at the next time.
def _older(entry_id: str, names: tuple[str, ...], scratch: Path) -> None:
    from harness.host import cli

    mark = left_over.folder(KIND) / f"{re.sub(r'[^a-z0-9-]', '-', entry_id)}.looked"
    if mark.exists():
        return
    roots = {Path(os.path.realpath(cli.runs_root()))}
    roots |= {p.parent.parent for p in Path(os.path.realpath(scratch)).parents if p.name == "host"}
    held, all_gone = {*_HELD, *_noted()}, True
    for run_dir in [d for root in roots if root.is_dir() for d in sorted(root.iterdir()) if (d / "host").is_dir()]:
        runs_now = None
        for folder in _steps(run_dir / "host", entry_id):
            if str(folder) in held:
                continue
            if runs_now is None:
                runs_now = _runs_now(run_dir)
            all_gone = not runs_now and remove(folder, names) and all_gone
    if all_gone:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()


# Returns: Whether a process drives the run in ``run_dir`` now, or may: one that waits for the person has no step at work.
def _runs_now(run_dir: Path) -> bool:
    from harness.host import runs

    try:
        return (runs.describe(run_dir) or {}).get("state", "running") == "running"
    except OSError:
        return True


# Returns: The runs' own folders that are noted now, each of a run that goes on here or in another process of Haskap.
def _noted() -> set[str]:
    out = set()
    for path in left_over.folder(KIND).glob("*.json"):
        with contextlib.suppress(OSError, ValueError, AttributeError):
            out.add(str(json.loads(path.read_text(encoding="utf-8")).get("scratch") or ""))
    return out


# Returns: The names a step's folder ``name`` may be of: without the number of its visit, and of its attempt.
def _stems(name: str) -> list[str]:
    out = []
    while cut := re.fullmatch(r"(.+)-\d+", name):
        out.append(name := cut[1])
    return out


# Returns: The own folders of the steps of entry ``entry_id`` in the run whose folder of steps is ``host``.
def _steps(host: Path, entry_id: str) -> list[Path]:
    try:
        text = (host / "workflow.json").read_text(encoding="utf-8")
        nodes = {str(n.get("id")): n.get("entry") for n in json.loads(text).get("nodes") or () if isinstance(n, dict)}
    except (OSError, ValueError, AttributeError):
        text, nodes = "", {}
    out = []
    for top, dirs, _files_ in os.walk(host):
        if "scratch" in dirs:
            step = next((s for p in reversed(Path(top).relative_to(host).parts) for s in _stems(p) if s in nodes), "")
            # (A step of its own, a check by it, or a tool an agent was given.)
            if nodes.get(step) == entry_id or f"check-{entry_id}-" in top or (
                    not nodes.get(step) or Path(top).name[:1].isdigit()) and f'"{entry_id}"' in text:
                out.append(Path(os.path.realpath(top)) / "scratch")
        dirs[:] = [d for d in dirs if d not in NO_STEPS and not os.path.islink(os.path.join(top, d))]
    return out
