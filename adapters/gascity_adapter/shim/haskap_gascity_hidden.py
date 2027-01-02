# adapters/gascity_adapter/shim/haskap_gascity_hidden.py
# Purpose: What an agent made in its own worktree and git there does not show: Gas City's worktree-setup.sh has git hide the
#   folders of coding agents (FOLDERS), so `git add -A` leaves a new skill or command out of the agent's commit, and nobody
#   is told. Each such file is kept in the run's outputs (KEPT), as the worktree goes once its work is merged, and named at
#   the end if the project did not get it all the same. What Gas City puts there itself is none (haskap_gascity_placed.py).
#   The same goes for what an agent, and not Gas City, wrote in Gas City's own folder there, .gc, which never comes back.
# Used by: adapters/gascity_adapter/shim/haskap_gascity_collaborate.py (in the jail: standard library only),
#   tests/entries/test_gascity_placed.py.

import contextlib
import os
import stat
import subprocess
from pathlib import Path

from haskap_gascity_placed import plain

# The folders of a project's that are its coding agents'.
FOLDERS = (".claude", ".codex", ".gemini", ".opencode", ".github")
# The folder of the run's outputs for them, one for each worktree in it.
KEPT = "left-by-agents"
# What Gas City keeps below .gc in a folder an agent opens in (cmd/gc, internal/hooks, internal/materialize).
_STATE = ("settings.json", "mcp-managed", "mcp-adopted", "mcp-locks", "tmp")


# Returns: Whether ``path`` of such a folder is below .gc, and no file of Gas City's own.
def in_its_folder(path: str) -> bool:
    return path.startswith(".gc/") and path.split("/")[1] not in _STATE


# Returns: The new files of git's folder ``at`` in the coding agents' folders, and those of an agent's below .gc, that its
#   .gitignore files do not hide, whatever else hides them; of a repository made there, each of its files. Errors: OSError, subprocess.SubprocessError.
def hidden(at: Path) -> list[str]:
    got = subprocess.run(["git", "-C", str(at), "ls-files", "-o", "-z", "--exclude-per-directory=.gitignore", "--", ":(top).gc",
                          *(f":(top,glob)**/{d}/**" for d in FOLDERS)], capture_output=True, check=True, timeout=120).stdout
    files = []
    for path in filter(None, os.fsdecode(got).split("\0")):
        files += [os.path.relpath(os.path.join(folder, name), at) for folder, _, names in os.walk(at / path) for name in names
                  ] if path.endswith("/") else [path]
    return [f for f in files if in_its_folder(f) or not f.startswith(".gc/")]


class Hidden:

    # ``trees``: the folder the worktrees of the rig ``rig`` are made in; ``placed``: a haskap_gascity_placed.Placed; ``covered``:
    # the paths in one that Haskap covers; ``out``: the run's outputs.
    def __init__(self, trees: Path, rig: Path, placed, covered: list[str], out: Path) -> None:
        self.trees, self.rig, self.placed, self.covered, self.to = trees, rig, placed, covered, out / KEPT
        # {(worktree, file in it): what it was like when it was kept last}
        self._seen: dict[tuple[str, str], tuple[int, int]] = {}
        # {the path of a worktree: its name in KEPT, and which one of that path it is}: a later agent may get the same.
        self._names: dict[Path, tuple[str, tuple[int, int]]] = {}

    # Keeps what is there now, and no longer what its agent took away again. Errors: OSError, subprocess.SubprocessError (when
    #   all folders are looked at).
    def look(self) -> None:
        failed = None
        for git in (self.rig / ".git", *self.trees.glob("*/.git"), *self.trees.glob("*/*/.git")):
            try:
                self._look(git.parent, self._name(git))
            except (OSError, subprocess.SubprocessError) as exc:
                # (A folder that goes at this moment is none to tell of.)
                failed = exc if git.exists() else failed
        if failed:
            raise failed

    def _name(self, git: Path) -> str:
        at, is_ = git.parent, git.lstat()
        which = (is_.st_ino, is_.st_ctime_ns) if at != self.rig else (0, 0)
        name, was = self._names.get(at, ("", None))
        if was != which:
            name = first = "rig" if at == self.rig else at.relative_to(self.trees).as_posix()
            n = 1
            while any(tree == name for tree, _ in self._seen):
                n += 1
                name = f"{first}-{n}"
            self._names[at] = (name, which)
        return name

    def _look(self, at: Path, tree: str) -> None:
        there: set[str] = set()
        failed = None
        self.placed.look_in(at)
        for path in hidden(at):
            # (Of the rig itself the rest comes back: haskap_gascity_collaborate.tree_of.)
            if at == self.rig and not in_its_folder(path) or any(path == c or path.startswith(f"{c}/") for c in self.covered):
                continue
            try:
                self._keep(at, tree, path, there)
            except FileNotFoundError:
                pass
            except OSError as exc:
                failed = exc
        for key in [k for k in self._seen if k[0] == tree and k[1] not in there]:
            del self._seen[key]
            (self.to / tree / key[1]).unlink(missing_ok=True)
        if failed:
            raise failed

    def _keep(self, at: Path, tree: str, path: str, there: set[str]) -> None:
        file, to = at / path, self.to / tree / path
        is_ = file.lstat()
        what = (is_.st_mtime_ns, is_.st_size)
        if self._seen.get((tree, path)) == what:
            there.add(path)
            return
        link, got = os.readlink(file) if stat.S_ISLNK(is_.st_mode) else None, None
        if link is None:
            # (In a repository there can be anything.)
            got = plain(file) if stat.S_ISREG(is_.st_mode) else None
            if got is None:
                return
        if not path.startswith(".gc/") and (self.placed.state(path) or (
                self.placed.link(path, link) if link is not None else self.placed.file(path, got[0], None)) is None):
            return
        to.parent.mkdir(parents=True, exist_ok=True)
        to.unlink(missing_ok=True)
        if link is not None:
            os.symlink(link, to)
        else:
            to.write_bytes(got[0])
            to.chmod(got[1] | 0o600)
        self._seen[tree, path] = what
        there.add(path)

    # Takes away again what project ``ws`` has all the same, and keeps what was merged of .gc (Placed.apart) and what could not
    #   be put there (Placed.failed, which the run names itself).
    # Returns: What the project has not: "<worktree>/<file>" in KEPT, each (but for git's own of a repository). Errors: OSError.
    def ended(self, ws: Path) -> list[str]:
        out = []
        more = {path: data for path, (_, data) in self.placed.failed.items() if data is not None}
        for path, data in sorted({**self.placed.apart, **more}.items()):
            to = self.to / "merged" / path
            to.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(data, str):
                os.symlink(data, to)
            else:
                to.write_bytes(data)
            out += [f"merged/{path}"] * (path not in more)
        for tree, path in sorted(self._seen):
            kept, mine = self.to / tree / path, ws / path
            same = os.readlink(kept) == os.readlink(mine) if kept.is_symlink() and mine.is_symlink() else (
                not kept.is_symlink() and not mine.is_symlink() and mine.is_file() and kept.read_bytes() == mine.read_bytes())
            if same:
                kept.unlink()
            elif "/.git/" not in path:
                out.append(f"{tree}/{path}")
        for folder, _, _ in os.walk(self.to, topdown=False):
            with contextlib.suppress(OSError):
                os.rmdir(folder)
        return out
