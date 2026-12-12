# harness/host/workspace_skills.py
# Purpose: Offers a host workflow's agent step the skills an earlier step wrote into the run's
#   working copy (Spec Kit's /speckit skills or commands), as its step names them
#   (``skills_from_workspace: [speckit-*]``): each one copied by Haskap, outside the jail, into
#   the step's own folder, then offered to the host agent exactly as a skill pack's skills are
#   (RunContext.skills: Claude Code's plugin folder, Codex's $CODEX_HOME/skills, OpenCode's
#   skills setting), bound into its jail read-only. Only skill text is copied, never settings, hooks, MCP servers or scripts.
# Used by: harness.host.graph (an agent node's run), harness.host.workflow (a step's names).
#
# What is offered, and what never is:
#   * only skills the step names: a name, or a name's beginning and "*" ("speckit-*"); a
#     lone "*" is refused, a name that matches nothing in the working copy refuses the step;
#   * only from the places coding agents keep skills (SKILL_PLACES: a folder per skill holding
#     its SKILL.md) or commands (COMMAND_PLACES: one Markdown file per command, offered as the
#     skill of the same name with its dots as hyphens, "speckit.plan" as "speckit-plan": its
#     body unchanged under frontmatter Haskap writes from its own name and description);
#   * of a skill's folder, only its Markdown and text files (TEXT_SUFFIXES), each a regular
#     file of at most MAX_FILE_BYTES; anything else in it (settings, hooks, MCP servers,
#     scripts, links, other files) is left out and listed as left out;
#   * a skill or command whose frontmatter would change a control (its hooks, the tools it
#     may use without asking, its model, a sub-agent: anything outside SKILL_KEYS or
#     COMMAND_KEYS), or whose text holds a skill's inline shell ("!`"), refuses the step;
#   * nothing is read through a link: a place, skill folder or file that is a link refuses
#     the step (a file is opened without following links, and must be a regular file);
#   * the copies are the step's (``dest``, beside its outputs and scratch, never in a place
#     the jail can write), read-only, and each file's sha256 (and its source's) is recorded
#     by the caller (the host_skills_offered event).
# The host agents that are offered only Haskap's skills (HOSTS): Claude Code (no setting
# sources, so none of the working copy's .claude/skills or commands), Codex (the pinned
# 0.160.0 would read the working copy's .agents/skills and .codex/skills as repository
# skills, codex-rs/ext/skills/src/host_roots.rs; its jail covers both with empty read-only
# folders and its project root is the folder it works in, so it reads neither:
# adapters/codex_adapter/runner.py) and OpenCode (a project's own skills off).

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from harness.runtime import file_lock

# Where coding agents keep a project's skills (a folder per skill, with its SKILL.md), and
# its commands (a Markdown file per command), relative to the working copy.
SKILL_PLACES = (".claude/skills", ".agents/skills", ".opencode/skills")
COMMAND_PLACES = (".claude/commands", ".opencode/commands")
# The host agents offered only Haskap's skills, to which skills from the working copy can be
# offered (see above).
HOSTS = ("claude-code", "codex", "opencode")
# The folder of a step's own folder its copies are kept in.
FOLDER = "offered-skills"
# A skill's name (Agent Skills' and OpenCode's rule), and what a step may name.
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\*?")
MAX_NAME = 64
MAX_PATTERNS = 16
# The frontmatter a skill's SKILL.md may have: what it is and when to use it, never what
# would change a control (hooks, allowed-tools, model, context, agent...).
SKILL_KEYS = frozenset({"name", "description", "license", "compatibility", "metadata",
                        "argument-hint", "user-invocable", "disable-model-invocation"})
# The frontmatter a command may have (Spec Kit's handoffs name the next command to run;
# they are not offered).
COMMAND_KEYS = frozenset({"description", "argument-hint", "handoffs"})
# A skill's inline shell (Claude Code runs "!`command`" when the skill loads, unless off).
INLINE_SHELL = "!`"
# The files of a skill's folder that are offered, and the bounds of what is copied.
TEXT_SUFFIXES = frozenset({".md", ".txt"})
_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
MAX_FILE_BYTES = 256 * 1024
MAX_SKILL_FILES = 32
MAX_DEPTH = 3
MAX_SKILLS = 64


class Refused(ValueError):
    pass


# One skill offered: its name, whether it was a skill's folder or a command, where it was in
# the working copy (relative), the folder of its copy, and each file copied: {"skill",
# "path" (relative to the copies' folder), "source" (relative to the working copy),
# "sha256" (of the copy offered), "source_sha256" (of the file it was made from)}.
@dataclass(frozen=True)
class Offered:
    name: str
    kind: str
    source: str
    folder: Path
    files: tuple[dict[str, str], ...] = ()


# What offer() copied: the skills offered and what was left out of their folders.
@dataclass(frozen=True)
class Offer:
    skills: tuple[Offered, ...] = ()
    left_out: tuple[str, ...] = field(default_factory=tuple)

    # Returns: The skills as RunContext.skills takes them: (name, folder) pairs.
    def pairs(self) -> tuple[tuple[str, Path], ...]:
        return tuple((s.name, s.folder) for s in self.skills)


# Returns: Every problem with a step's names (``skills_from_workspace``) for its host agent
#   ``agent``: too many, one that is not a name or a name's beginning and "*", or a host that
#   cannot be offered only them. [] when they are fine.
def name_problems(patterns: list[str], agent: str) -> list[str]:
    out = pattern_problems(patterns)
    why = host_refusal(agent)
    if why:
        out.append(why)
    return out


# Returns: Every problem with a step's names themselves: too many, or one that is not a name
#   or a name's beginning and "*". [] when they are fine.
def pattern_problems(patterns: list[str]) -> list[str]:
    out = []
    if not patterns:
        out.append("skills_from_workspace names at least one skill")
    if len(patterns) > MAX_PATTERNS:
        out.append(f"skills_from_workspace names at most {MAX_PATTERNS} skills")
    bad = [p for p in patterns if not isinstance(p, str) or not PATTERN.fullmatch(p)]
    if bad:
        out.append(f"skills_from_workspace names skills by name, or a name's beginning and *"
                   f" (as speckit-*), not {bad}")
    return out


# Returns: Why host agent ``agent`` cannot be offered skills from the working copy, or "".
def host_refusal(agent: str) -> str:
    if agent in HOSTS:
        return ""
    return f"skills from the working copy are offered to {', '.join(HOSTS)}, not {agent}"


# Copies the skills of ``workspace`` that ``patterns`` name into ``dest`` (made afresh), read
# only, for a host agent's run.
# Returns: The Offer.
# Errors: Refused naming why, when a name matches no skill, a place or skill is a link, a
#   skill is found in two places, too many are named, or a skill's frontmatter or text is not
#   one Haskap offers; nothing is offered then.
def offer(workspace: Path, patterns: list[str], dest: Path) -> Offer:
    problems = pattern_problems(list(patterns))
    if problems:
        raise Refused("; ".join(problems))
    root = Path(workspace)
    found = _named(root, list(patterns))
    if len(found) > MAX_SKILLS:
        raise Refused(f"the names match {len(found)} skills; at most {MAX_SKILLS} are offered")
    unmatched = [p for p in patterns if not any(fnmatch.fnmatchcase(n, p) for n in found)]
    if unmatched:
        raise Refused(f"no skill in the working copy is named {', '.join(unmatched)} (looked in "
                      f"{', '.join(SKILL_PLACES + COMMAND_PLACES)})")
    dest = Path(dest)
    if dest.is_symlink():
        raise Refused(f"{dest} is a link")
    if dest.exists():
        file_lock.rmtree(dest)
    dest.mkdir(parents=True)
    skills, left_out = [], []
    for name in sorted(found):
        kind, src = found[name]
        if kind == "skill":
            offered, left = _copy_skill(root, src, name, dest / name)
            left_out += left
        else:
            offered = _copy_command(root, src, name, dest / name)
        skills.append(offered)
    return Offer(skills=tuple(skills), left_out=tuple(left_out))


# Returns: {offered name: ("skill" or "command", its path)} of every skill and command in
#   root's SKILL_PLACES and COMMAND_PLACES that one of ``patterns`` names.
# Errors: Refused for a place, skill folder or command that is a link or not what it should
#   be, a command whose name is not a skill's, or a name found in two places.
def _named(root: Path, patterns: list[str]) -> dict[str, tuple[str, Path]]:
    out: dict[str, tuple[str, Path]] = {}

    def add(name: str, kind: str, path: Path) -> None:
        if name in out:
            raise Refused(f"the skill {name} is in both {_rel(out[name][1], root)} and "
                          f"{_rel(path, root)}")
        out[name] = (kind, path)

    for place in SKILL_PLACES:
        folder = _place(root, place)
        for entry in _entries(folder):
            if not any(fnmatch.fnmatchcase(entry.name, p) for p in patterns):
                continue
            path = folder / entry.name
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                raise Refused(f"{_rel(path, root)} is not a skill's folder (skills are not read "
                              "through links)")
            if not NAME.fullmatch(entry.name) or len(entry.name) > MAX_NAME:
                raise Refused(f"{_rel(path, root)}: {entry.name!r} is not a skill's name")
            add(entry.name, "skill", path)
    for place in COMMAND_PLACES:
        folder = _place(root, place)
        for entry in _entries(folder):
            if not entry.name.endswith(".md"):
                continue
            name = entry.name[:-3].replace(".", "-")
            if not any(fnmatch.fnmatchcase(name, p) for p in patterns):
                continue
            path = folder / entry.name
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                raise Refused(f"{_rel(path, root)} is not a command's file (commands are not "
                              "read through links)")
            if not NAME.fullmatch(name) or len(name) > MAX_NAME:
                raise Refused(f"{_rel(path, root)}: {name!r} is not a skill's name")
            add(name, "command", path)
    return out


# Returns: root/place when it is a folder reached through no link, or None when it is not
#   there.
# Errors: Refused when any part of it is a link or not a folder.
def _place(root: Path, place: str) -> Path | None:
    here = root
    for part in place.split("/"):
        here = here / part
        try:
            st = os.lstat(here)
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise Refused(f"{_rel(here, root)} is not a folder (skills are not read through "
                          "links)")
    return here


def _entries(folder: Path | None) -> list[os.DirEntry]:
    if folder is None:
        return []
    with os.scandir(folder) as it:
        return sorted(it, key=lambda e: e.name)


def _rel(path: Path, root: Path) -> str:
    try:
        return Path(path).relative_to(root).as_posix()
    except ValueError:
        return str(path)


# Returns: The bytes of the regular file at ``path``, opened without following a link and
#   without waiting on a pipe.
# Errors: Refused for a link, anything but a regular file, or one larger than MAX_FILE_BYTES.
def _read(path: Path, root: Path) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
    except OSError as exc:
        raise Refused(f"{_rel(path, root)} cannot be read as a file: {exc.strerror}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Refused(f"{_rel(path, root)} is not a regular file")
        if st.st_size > MAX_FILE_BYTES:
            raise Refused(f"{_rel(path, root)} is larger than {MAX_FILE_BYTES} bytes")
        data = b""
        while len(data) <= MAX_FILE_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
        if len(data) > MAX_FILE_BYTES:
            raise Refused(f"{_rel(path, root)} is larger than {MAX_FILE_BYTES} bytes")
        return data
    finally:
        os.close(fd)


# Returns: (the frontmatter of a skill or command's text, its body).
# Errors: Refused when it has none, or it is not a YAML mapping.
def _split(text: str, where: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        raise Refused(f"{where} has no frontmatter (its name and when to use it)")
    head, sep, body = text[3:].partition("\n---")
    if not sep:
        raise Refused(f"{where}'s frontmatter is not closed")
    try:
        data = yaml.safe_load(head)
    except yaml.YAMLError:
        raise Refused(f"{where}'s frontmatter is not YAML") from None
    if not isinstance(data, dict):
        raise Refused(f"{where}'s frontmatter is not a mapping")
    return data, body.split("\n", 1)[1] if "\n" in body else ""


# Errors: Refused when ``data`` (a skill or command's frontmatter, at ``where``) has keys
#   outside ``allowed`` or no description.
def _check_keys(data: dict, allowed: frozenset[str], where: str) -> None:
    extra = sorted(str(k) for k in data if k not in allowed)
    if extra:
        raise Refused(f"{where} sets {', '.join(extra)}, which Haskap does not offer (a skill "
                      "from the working copy may not change hooks, tools, models or agents)")
    if not isinstance(data.get("description"), str) or not data["description"].strip():
        raise Refused(f"{where} does not say when to use it (no description)")


def _text(data: bytes, where: str) -> str:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(f"{where} is not UTF-8 text") from None
    if INLINE_SHELL in text:
        raise Refused(f"{where} holds a skill's inline shell ({INLINE_SHELL}), which is not "
                      "offered")
    return text


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Writes ``data`` at ``path`` (its folders made), read-only.
def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0),
                 0o444)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


# Copies the skill ``name``'s folder ``src`` (in root) to ``to``: its SKILL.md, checked, and
#   its other Markdown and text files.
# Returns: (the Offered, the paths left out, relative to root).
def _copy_skill(root: Path, src: Path, name: str, to: Path) -> tuple[Offered, list[str]]:
    where = _rel(src / "SKILL.md", root)
    data = _read(src / "SKILL.md", root)
    fm, _body = _split(_text(data, where), where)
    _check_keys(fm, SKILL_KEYS, where)
    if fm.get("name") != name:
        raise Refused(f"{where} is named {fm.get('name')!r}, not {name!r}")
    files, left_out = [], []
    for here, dirs, names in os.walk(src, followlinks=False):
        rel_dir = Path(here).relative_to(src)
        keep = []
        for d in sorted(dirs):
            p = Path(here) / d
            if (os.path.islink(p) or not _PART.fullmatch(d)
                    or len(rel_dir.parts) + 1 >= MAX_DEPTH):
                left_out.append(_rel(p, root))
            else:
                keep.append(d)
        dirs[:] = keep
        for n in sorted(names):
            p = Path(here) / n
            rel = (rel_dir / n).as_posix()
            if (not _PART.fullmatch(n) or p.suffix.lower() not in TEXT_SUFFIXES
                    or not stat.S_ISREG(os.lstat(p).st_mode)):
                left_out.append(_rel(p, root))
                continue
            body = data if rel == "SKILL.md" else _read(p, root)
            if rel != "SKILL.md":
                _text(body, _rel(p, root))
            if len(files) >= MAX_SKILL_FILES:
                raise Refused(f"the skill {name} has more than {MAX_SKILL_FILES} files to offer")
            _write(to / rel, body)
            digest = _sha256(body)
            files.append({"skill": name, "path": f"{name}/{rel}", "source": _rel(p, root),
                          "sha256": digest, "source_sha256": digest})
    _seal(to)
    return Offered(name=name, kind="skill", source=_rel(src, root), folder=to,
                   files=tuple(files)), left_out


# Copies the command ``name`` (its file ``src`` in root) to ``to`` as a skill: a SKILL.md
#   whose frontmatter is its name and the command's own description (and argument hint),
#   and whose body is the command's, unchanged.
def _copy_command(root: Path, src: Path, name: str, to: Path) -> Offered:
    where = _rel(src, root)
    data = _read(src, root)
    fm, body = _split(_text(data, where), where)
    _check_keys(fm, COMMAND_KEYS, where)
    head = {"name": name, "description": fm["description"].strip(),
            **({"argument-hint": str(fm["argument-hint"])} if fm.get("argument-hint") else {})}
    skill = ("---\n" + yaml.safe_dump(head, sort_keys=False, allow_unicode=True) + "---\n"
             + body).encode("utf-8")
    _write(to / "SKILL.md", skill)
    _seal(to)
    return Offered(name=name, kind="command", source=where, folder=to, files=(
        {"skill": name, "path": f"{name}/SKILL.md", "source": where, "sha256": _sha256(skill),
         "source_sha256": _sha256(data)},))


# Makes ``folder``'s copies read-only (files 0444; its folders stay the run's to remove).
def _seal(folder: Path) -> None:
    for here, _dirs, names in os.walk(folder):
        for n in names:
            os.chmod(Path(here) / n, 0o444)
