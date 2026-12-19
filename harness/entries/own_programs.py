# harness/entries/own_programs.py
# Purpose: Programs the person installed themselves that an entry's runs use and Haskap cannot
#   ship (manifest pack.own_programs: Unity's editors, an Unreal Engine installation): the
#   folder the person names in the entry's Setup (a plain field of one of its accounts,
#   harness.entries.accounts), checked before every run to be a real folder holding that program
#   (no link anywhere on its path, not Haskap's own data, not a folder of secrets, nor one that
#   holds them), and given to its host's jail read-only at its own path, with its program folders
#   first on PATH and the folder under its field's variable (harness.entries.broker).
#   On a machine (harness.entries.remote) the folder is the machine's own at the same path: the
#   path the person saved, checked there by the machine's agent with the same checks (its own
#   system folders, home, Haskap folder and secret folders: harness.entries.remote_agent
#   _own_programs) and bound read-only in the machine's jail at its own path (for_machine).
# Used by: harness.entries.broker (the pack's own and its companions'), harness.entries.manifest
#   (PackOwnProgram), harness.entries.remote, tests/entries.

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

# System folders a program of the person's own is never in, nor is one of them itself.
_SYSTEM = ("/", "/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/libx32", "/proc",
           "/root", "/run", "/sbin", "/sys", "/tmp", "/usr", "/var", "/home", "/mnt", "/media",
           "/srv", "/opt", "/snap")


# Returns: The system folders of this computer no program of the person's own is (``_SYSTEM``;
#   on Windows its drives' roots, Windows, both Program Files, ProgramData and the Users
#   folder: an engine is in a folder of its own inside one of them).
def _system() -> set[str]:
    if sys.platform != "win32":
        return set(_SYSTEM)
    out = {f"{d}:\\" for d in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}
    for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData",
                 "SystemDrive"):
        value = os.environ.get(name)
        if value:
            out.add(os.path.normpath(value + ("\\" if value.endswith(":") else "")))
    out.add(os.path.dirname(os.path.normpath(str(Path.home()))))
    return {o.lower() for o in out}


class Refused(ValueError):
    pass


# Returns: The folder the person saved for ``prog`` (its account's field), or None when none is
#   saved. Never checked here (``checked``).
def saved(prog) -> Path | None:
    from harness.entries import accounts

    value = (accounts._read().get(prog.account, {}) or {}).get(prog.field) or ""
    value = str(value).strip()
    return Path(value) if value else None


# Returns: The folders no program of the person's own may be in, be, or hold: Haskap's data,
#   settings, state, cache and toolchains, its checkout, and every folder or file of secrets the
#   sandbox hides (harness.runtime.sandbox.secret_paths: its keys, the entries' own accounts,
#   ~/.ssh, ~/.gnupg, keyrings and the rest).
def _guarded() -> list[Path]:
    from harness import paths
    from harness.runtime import sandbox, toolchains

    out = []
    for f in (paths.haskap_home, paths.config_dir, paths.state_dir, paths.data_dir,
              paths.cache_dir, toolchains.install_root, paths.harness_root):
        try:
            out.append(Path(os.path.realpath(f())))
        except Exception:  # noqa: BLE001, S112 - a root that cannot be found guards nothing
            continue
    out += [Path(os.path.realpath(p)) for p in sandbox.secret_paths()]
    return out


def _inside(a: Path, b: Path) -> bool:
    return a == b or b in a.parents


# Returns: ``raw`` as the folder of ``prog`` it is: an absolute path, with no link on it (each
#   folder on its path the folder itself, so the path bound is the one checked), a folder (not a
#   link to one), neither a system folder nor the home folder itself, outside Haskap's own
#   places and every folder of secrets and holding none of them, and holding the program (one
#   of ``prog.marks`` is a file in it).
# Errors: Refused, in words for the person.
def checked(prog, raw: Path | str) -> Path:
    text = str(raw)
    where = Path(text)
    win = sys.platform == "win32"
    if not where.is_absolute():
        start = "a drive, as C:\\" if win else "/"
        raise Refused(f"{prog.name}: the folder is a full path (it begins with {start}), not "
                      f"{text!r}")
    norm = Path(os.path.normpath(text))
    # (On Windows also written with / or ending in \, as Explorer copies a path.)
    plain = os.path.normpath(text) if win and ".." not in where.parts else text.rstrip("/")
    if str(norm) != plain or ".." in where.parts:
        raise Refused(f"{prog.name}: {text} is not written as a plain path")
    if (str(norm).lower() if win else str(norm)) in _system() \
            or norm in {Path.home(), *_homes()}:
        raise Refused(f"{prog.name}: {norm} is a system or home folder, not the program's own")
    try:
        st = os.lstat(norm)
    except OSError:
        raise Refused(f"{prog.name}: there is no folder {norm}") from None
    if stat.S_ISLNK(st.st_mode) or Path(os.path.realpath(norm)) != norm:
        raise Refused(f"{prog.name}: {norm} leads through a link; name the folder it leads to")
    if not stat.S_ISDIR(st.st_mode):
        raise Refused(f"{prog.name}: {norm} is not a folder")
    for g in _guarded():
        if _inside(norm, g) or _inside(g, norm):
            raise Refused(f"{prog.name}: {norm} is or holds one of Haskap's own or private "
                          "folders, which no run is given")
    if not any(m.is_file() for mark in prog.marks for m in norm.glob(mark)):
        raise Refused(f"{prog.name}: {norm} does not hold it ({' or '.join(prog.marks)} is not "
                      "there)")
    return norm


def _homes() -> list[Path]:
    from harness.runtime import sandbox

    return [Path(os.path.realpath(h)) for h in sandbox.homes()]


# Returns: (the jail arguments, the environment, the folders for PATH) giving ``entry``'s own
#   programs (pack.own_programs) that the person named: each folder read-only at its own path
#   (its ``writes`` folders that are there read-write over it), its field's variable naming it,
#   its ``bin`` folders that are there, in order. A program
#   whose folder is not saved is left out (its skills say what works without it).
# Errors: Refused when a saved folder fails its checks (``checked``).
def mounts(entry) -> tuple[list[tuple[str, ...]], dict[str, str], list[str]]:
    p = getattr(entry.manifest, "pack", None)
    out: list[tuple[str, ...]] = []
    env: dict[str, str] = {}
    path: list[str] = []
    for prog in (p.own_programs if p is not None else ()):
        raw = saved(prog)
        if raw is None:
            continue
        where = checked(prog, raw)
        out.append(("--ro-bind", str(where), str(where)))
        for rel in prog.writes:
            d = where / rel
            if d.is_dir() and not d.is_symlink() and Path(os.path.realpath(d)) == d:
                out.append(("--bind", str(d), str(d)))
        env[prog.field] = str(where)
        for rel in prog.bin:
            d = where / rel
            if d.is_dir() and Path(os.path.realpath(d)) == d:
                path.append(str(d))
    return out, env, path


# Returns: The secret folders and files of a home (sandbox.secret_paths under this computer's
#   home), as paths relative to it: what the machine's agent guards under its own home.
def secret_rel() -> list[str]:
    from harness.runtime import sandbox

    out = []
    for h in _homes():
        for p in sandbox.secret_paths():
            try:
                rel = Path(os.path.realpath(p)).relative_to(h).as_posix()
            except ValueError:
                continue
            if rel not in (".", *out):
                out.append(rel)
    return out


# Returns: What a launch of ``entry`` on a machine gives of its own programs (pack.own_programs)
#   that the person named: for each, its folder as saved (an absolute plain path: the machine's
#   folder at that path, checked there), its marks, bin and writes folders, its field; and the
#   environment (its field's variable naming it) and the PATH folders (its bin folders), as
#   ``mounts`` gives them here. A program whose folder is not saved is left out.
# Errors: Refused when a saved path is not an absolute plain path.
def for_machine(entry) -> tuple[list[dict], dict[str, str], list[str]]:
    p = getattr(entry.manifest, "pack", None)
    out: list[dict] = []
    env: dict[str, str] = {}
    path: list[str] = []
    for prog in (p.own_programs if p is not None else ()):
        raw = saved(prog)
        if raw is None:
            continue
        text = str(raw)
        norm = os.path.normpath(text)
        if not os.path.isabs(text) or norm != text.rstrip("/") or ".." in Path(text).parts:
            raise Refused(f"{prog.name}: the folder is a full plain path (it begins with /), "
                          f"not {text!r}")
        out.append({"name": prog.name, "path": norm, "marks": list(prog.marks),
                     "bin": list(prog.bin), "writes": list(prog.writes), "field": prog.field})
        env[prog.field] = norm
        path += [f"{norm}/{rel}" for rel in prog.bin]
    return out, env, path
