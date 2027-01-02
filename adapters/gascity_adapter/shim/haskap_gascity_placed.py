# adapters/gascity_adapter/shim/haskap_gascity_placed.py
# Purpose: What Gas City itself puts among the project's files for its agents, told from what an agent or the person did
#   there, so that only theirs reaches the working copy. In the folder an agent opens in (the rig, a polecat's worktree of
#   it) Gas City puts:
#   1. a link to each skill of its packs, in the skills folder of each coding agent (internal/materialize/skills.go:
#      .claude/skills, .agents/skills, .gemini/skills, .opencode/skills and so on), with a list of them (OWNERSHIP). Known
#      by where such a link leads, never by its name: by an absolute path into the run's own folder, which is gone after it;
#   2. the files of its packs' overlays, its agents' hooks among them (internal/overlay, internal/hooks: .gemini/settings.json,
#      .opencode/plugins/gascity.js, .pi/extensions/gc-hooks.js). Known by what they hold: what an overlay in this city holds
#      at that path. Into settings that are there it merges its own (internal/overlay/merge.go), which are taken out again;
#   3. the MCP servers of the project's pack, in place of those that are there (internal/materialize/mcp_project.go);
#   4. its lines in .gitignore (cmd/gc/gitignore.go), in place of older ones for the same;
#   5. its own state, and that of its beads (STATE), the project's .mcp.json as it was among it.
#   Each only in such a folder itself (Placed.places): a file alike elsewhere is the project's. Of plain files Gas City
#   deletes two kinds there (Placed.gone): one of 3. once the project's pack has no such server any more, and a skill as
#   its version 0.15.0 wrote it. Each other one that is gone is an agent's doing, or the person's.
#   Where the project has something of its own at such a path, it stays as it was. What an agent or the person changed in
#   the same file comes back without Gas City's part.
#   A city is not given the project's own STATE, nor its lists of links: it would take them for its own (own_state, left_over).
#   left_over knows the links of 1. that an earlier run, or a Gas City of the person's own, left in a project: Gas City takes
#   them for the person's, and would not put its skills there.
# Used by: adapters/gascity_adapter/shim/haskap_gascity_collaborate.py (in the jail: standard library only),
#   tests/entries/test_gascity_placed.py.

import difflib
import json
import os
import re
import stat
from pathlib import Path
from typing import NamedTuple

OWNERSHIP = ".gc-skill-ownership.json"
# The folders Gas City, and bd for its beads, keep their state in; and what there is in one that is not a city's (a rig's).
STATE, MANAGED = (".gc", ".beads"), "mcp-managed"
# What Gas City writes in a .gitignore below the line IGNORES: for a city, a rig, and where it puts MCP servers.
IGNORES = "# Gas City"
IGNORED = (".gc/", ".beads/*", "!.beads/identity.toml", "hooks/", ".mcp.json", ".gemini/settings.json", ".codex/config.toml",
           ".cursor/mcp.json", "opencode.json", "mimocode.json")
# The lines it takes out of one for that (isLegacyWholeBeadsIgnore, isObsoleteBeadsRuntimeUnignore).
_OLDER = re.compile(r"/?\.beads/?|!(?:/|\*\*/)?\.beads/(?:config\.yaml|metadata\.json)")
# Where a file holds MCP servers, by its path (BuildMCPProjection).
MCP_FILES = {".mcp.json": "mcpServers", ".gemini/settings.json": "mcpServers", "opencode.json": "mcp",
             "mimocode.json": "mcp", ".cursor/mcp.json": "mcpServers"}
# Whose file of servers it is, by its path: the name of what Gas City keeps of it below .gc (MCPProjection).
_SERVED = {".mcp.json": "claude", ".codex/config.toml": "codex", ".gemini/settings.json": "gemini", "opencode.json": "opencode",
           "mimocode.json": "mimocode", ".cursor/mcp.json": "cursor"}
# A skill as Gas City's version 0.15.0 wrote it (legacyStubBodies).
_STUB = re.compile(rb"---\nname: gc-([a-z]+)\ndescription: [^\n]+\n---\n!`gc skills \1`\n")
# Where a link to a skill of Gas City's leads: into the store of packs of some Gas City, or into the project's own pack as a
# run's city had it, from the project (an earlier run made its links relative) or by its whole path.
_SKILL = re.compile(r"(?:(?:^\.\./gc-home/|^/.*/)cache/repos/[0-9a-f]{40,64}/|(?:^\.\./|/gascity/)city/packs/own/)"
                    r"(?:.+/)?skills/([^/]+)$")


# Returns: What the plain file ``path`` holds, and its mode; None for what is none, such as a pipe, for which nobody waits.
# Errors: OSError.
def plain(path) -> tuple[bytes, int] | None:
    with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC), "rb") as f:
        mode = os.fstat(f.fileno()).st_mode
        return (f.read(), stat.S_IMODE(mode)) if stat.S_ISREG(mode) else None


# Returns: ``data`` as a JSON object; None when it is none.
def _doc(data: bytes | None) -> dict | None:
    try:
        got = json.loads(data or b"")
    except (ValueError, RecursionError):
        return None
    return got if isinstance(got, dict) else None


# Returns: The commands of the hook entry ``one`` itself.
def _commands(one: dict) -> set[str]:
    return {str(one[k]) for k in ("command", "bash") if k in one}


# Returns: What Gas City merges the hook entry ``one`` by: one of the same replaces it (merge.go, its identity).
def _same(one) -> str:
    if not isinstance(one, dict):
        return ""
    for k in ("matcher", "command", "bash"):
        if k in one:
            return f"{k}:{one[k]}"
    return "hooks:" + json.dumps(one.get("hooks"), sort_keys=True)


# Returns: The hooks ``now`` of one event without those of Gas City's overlay, ``theirs``, and with those of the project,
#   ``was``, that the overlay's replaced.
def _entries(now, theirs, was) -> list:
    now, theirs, was = ([x for x in v if isinstance(x, dict)] if isinstance(v, list) else [] for v in (now, theirs, was))
    inner = [h for x in theirs for h in x.get("hooks") or [] if isinstance(h, dict)]
    gone = set().union(*map(_commands, (*theirs, *inner)))
    out = []
    for one in now:
        if one in was:
            out.append(one)
        elif _commands(one) & gone:
            continue
        elif isinstance(one.get("hooks"), list):
            rest = [h for h in one["hooks"] if not (isinstance(h, dict) and _commands(h) & gone)]
            if rest or not one["hooks"]:
                out.append({**one, "hooks": rest})
        else:
            out.append(one)
    had = {_same(x) for x in theirs}
    out = [*(x for x in was if x not in out and _same(x) in had), *out]
    return was if sorted(map(json.dumps, out)) == sorted(map(json.dumps, was)) else out


# Takes what the overlay ``theirs`` merged into the settings ``now`` out of them, as they were (``was``) at that place.
def _unmerge(now: dict, theirs: dict, was: dict) -> None:
    for k, v in theirs.items():
        if k == "hooks" and isinstance(v, dict) and isinstance(now.get(k), dict):
            had = was.get(k) if isinstance(was.get(k), dict) else {}
            for event, entries in v.items():
                left = _entries(now[k].get(event), entries, had.get(event))
                if left or event in had:
                    now[k][event] = left
                else:
                    now[k].pop(event, None)
            if now[k] or k in was:
                continue
        elif now.get(k) != v:
            continue
        if k in was:
            now[k] = was[k]
        else:
            now.pop(k, None)


# Returns: The .gitignore ``now`` without what Gas City wrote in it, and with what it took out of the project's, ``was``.
def _own_lines(now: bytes, was: bytes | None) -> bytes:
    text, had = (x.decode("utf-8", "surrogateescape").splitlines(keepends=True) for x in (now, was or b""))
    bare = [[x.strip() for x in lines] for lines in (had, text)]
    out: list[str] = []
    for how, a, b, c, d in difflib.SequenceMatcher(None, *bare, autojunk=False).get_opcodes():
        if how == "equal":
            out += had[a:b]
            continue
        out += [x for x in had[a:b] if _OLDER.fullmatch(x.strip())]
        theirs, start = False, len(out)
        for line in text[c:d]:
            if line.strip() == IGNORES:
                theirs = True
                if len(out) > start and not out[-1].strip():
                    out.pop()
            elif not (theirs and line.strip() in IGNORED):
                theirs = False
                out.append(line)
    if [x.strip() for x in out] == bare[0]:
        return was or b""
    return "".join(x if x.endswith("\n") or n == len(out) else x + "\n" for n, x in enumerate(out, 1)).encode(
        "utf-8", "surrogateescape")


# What a run left at a path of the project (None: nothing), and what was there before, with git's mode of it.
class Wrote(NamedTuple):
    left: bytes | None
    first: tuple[bytes | None, str]


# What Gas City puts among the files of the city whose work folder is ``work``. ``covered``: the folders and files of the
#   project that Haskap covers in the jail, which look empty there.
class Placed:

    def __init__(self, work: Path, covered=()) -> None:
        self.work, self.covered = os.path.abspath(work), tuple(covered)
        # (Gas City resolves the links of a path. Its state can be in a folder of the jail's own: the shim's acp_home.)
        self.tops = list(dict.fromkeys((self.work, os.path.realpath(work))))
        home = os.environ.get("GC_HOME", "")
        self.homes = [os.path.join(self.work, "gc-home"), *([os.path.abspath(home), os.path.realpath(home)] if home else [])]
        self._files: dict[str, list[bytes]] | None = None
        self._servers: set[str] = set()
        # The folders of the project an agent opens in, as far as is known (look).
        self.places = {""}
        # Folders of the project that are repositories of their own, by their paths: none of their files came back.
        self.repositories: list[str] = []
        # What agents, and not Gas City, wrote in its folder .gc, by its path: it did not come back either.
        self.apart: dict[str, bytes] = {}
        # What could not be put in the project, by its path: why, and what it is (a link's target as text; None: a deletion).
        self.failed: dict[str, tuple[str, bytes | str | None]] = {}
        # What this run itself put in the project, by its path.
        self.wrote: dict[str, Wrote] = {}
        # The files of 3. that Gas City took its servers out of again, as they are in a folder an agent opens in.
        self._taken_back: set[str] = set()

    # Takes note of the folders agents open in by ``paths``, files of the project: each has a list OWNERSHIP of the skills put
    #   there.
    def look(self, paths) -> None:
        self.places |= {"/".join(p.split("/")[:-3]) for p in paths if p.endswith("/" + OWNERSHIP)}

    # Takes note of what Gas City took its servers out of in the folder ``at`` an agent opens in: what was there first is
    #   still kept, and the mark that it is Gas City's is gone.
    def look_in(self, at: Path) -> None:
        self._taken_back |= {path for path, name in _SERVED.items() if (at / ".gc/mcp-adopted" / name).is_dir()
                             and not (at / ".gc" / MANAGED / f"{name}.json").exists()}

    # Returns: Whether Gas City itself deleted ``path`` of the project, which held ``data``.
    def gone(self, path: str, data: bytes) -> bool:
        ends = self._within(path)
        return bool(self._taken_back.intersection(ends)) or _STUB.fullmatch(data) is not None and any(
            re.search(r"(^|/)skills/gc-[a-z]+/SKILL\.md$", end) for end in ends)

    # Returns: How ``path`` of the project, which held ``had`` when the run started (None: nothing) and holds ``there`` now,
    #   is another than this run itself left it, as an error's words: the person, or another program, was at it. "" when not.
    def by_another(self, path: str, had: bytes | None, there: bytes | None) -> str:
        if any(path == c or path.startswith(c + "/") for c in self.covered):
            return ""
        if path in self.wrote:
            known = [self.wrote[path].left]
        else:
            # (git may hold it with other line ends than the project has: the copy has them as they were.)
            known = [had]
            try:
                copy = Path(self.work, "snapshot", path)
                known.append(os.fsencode(os.readlink(copy)) if copy.is_symlink() else (plain(copy) or (had,))[0])
            except OSError:
                pass
        if there in known:
            return ""
        return "it was changed there while the city was at work" if there is not None else "it was deleted there while the city was at work"

    # Returns: ``path`` of the project as it is in each folder an agent opens in that holds it.
    def _within(self, path: str) -> list[str]:
        return [path[len(top) + 1:] if top else path for top in self.places if not top or path.startswith(top + "/")]

    # Returns: Whether ``path`` of the project is of the state of Gas City or of its beads.
    def state(self, path: str) -> bool:
        return path.rsplit("/", 1)[-1] == OWNERSHIP or path.split("/", 1)[0] in STATE \
            or any(p.startswith(STATE[0] + "/") for p in self._within(path))

    # Reads, once, what the packs of the city hold: each overlay's files by the path they are put at, and the names of the
    #   MCP servers of the project's pack.
    def _read(self) -> dict[str, list[bytes]]:
        if self._files is not None:
            return self._files
        # (Several threads ask: what is known is all there is.)
        out: dict[str, list[bytes]] = {}
        servers: set[str] = set()
        city = os.path.join(self.work, "city")
        for top in dict.fromkeys((city, *(os.path.join(h, "cache", "repos") for h in self.homes))):
            for folder, dirs, files in os.walk(top):
                dirs[:] = [d for d in dirs if d not in (".git", ".gc", ".beads", "node_modules")]
                parts = os.path.relpath(folder, top).split(os.sep)
                if top == city and parts[0] == "packs" and parts[-1] == "mcp":
                    for name in files:
                        if name.endswith(".toml"):
                            said = re.search(rb'(?m)^\s*name\s*=\s*["\']([^"\']+)', self._bytes(folder, name))
                            servers.add(said.group(1).decode("utf-8", "replace") if said else
                                        name.removesuffix(".toml").removesuffix(".template"))
                if "overlay" not in parts:
                    continue
                at = parts[parts.index("overlay") + 1:]
                if at[:1] == ["per-provider"]:
                    at = at[2:]
                for name in files:
                    out.setdefault("/".join((*at, name)), []).append(self._bytes(folder, name))
        self._servers, self._files = servers, out
        return out

    @staticmethod
    def _bytes(folder: str, name: str) -> bytes:
        try:
            return (plain(Path(folder, name)) or (b"",))[0]
        except OSError:
            return b""

    # Returns: The path, within the rig or the worktree of it that holds it, of ``target``, a path within the run's folder;
    #   "" when it is in none.
    def _in_the_project(self, target: str) -> str:
        parts = target.split("/")
        if parts[0] == "rig":
            return "/".join(parts[1:]) or "."
        if parts[:3] != ["city", ".gc", "worktrees"] or len(parts) < 5:
            return ""
        for n in range(5, len(parts) + 1):
            if os.path.lexists(os.path.join(self.work, *parts[:n], ".git")):
                return "/".join(parts[n:]) or "."
        # (A polecat's is taken away once its work is merged.)
        return "/".join(parts[6 if parts[4] == "polecats" else 5:]) or "."

    # Returns: Where the link at ``path`` of the project, which says ``target``, is to lead in the working copy; None when it
    #   is Gas City's own. (One into the rig by its whole path leads to the same file of the project.)
    def link(self, path: str, target: str) -> str | None:
        if not os.path.isabs(target):
            return target
        real = os.path.normpath(target)
        if any(real == h or real.startswith(h + "/") for h in self.homes):
            return None
        top = next((t for t in self.tops if real.startswith(t + "/")), "")
        if not top:
            return target
        there = self._in_the_project(real[len(top) + 1:])
        return os.path.relpath(there, os.path.dirname(path) or ".") if there else None

    # Returns: What of ``data``, the file at ``path`` of the project, is not Gas City's own, ``was`` being what the project
    #   has there (None: nothing); None when that is nothing but what the project has.
    def file(self, path: str, data: bytes, was: bytes | None) -> bytes | None:
        files, ends = self._read(), self._within(path)
        if ".gitignore" in ends:
            own = _own_lines(data, was)
            return None if own == (was or b"") else own
        theirs = [x for end in ends for x in files.get(end, ())]
        if data in theirs:
            return None
        now, had = _doc(data), _doc(was)
        if now is None:
            return data
        before, had = json.dumps(now), had or {}
        for one in map(_doc, theirs):
            if one is not None:
                _unmerge(now, one, had)
        key = next((MCP_FILES[end] for end in ends if end in MCP_FILES), "")
        if key and isinstance(now.get(key), dict) and self._servers & set(now[key]) and now[key] != had.get(key):
            if key in had:
                now[key] = had[key]
            else:
                del now[key]
        elif key in had and key not in now and self._taken_back.intersection(ends):
            now[key] = had[key]
        if json.dumps(now) == before:
            return data
        if now == had:
            return None
        return (json.dumps(now, indent=2, ensure_ascii=False) + "\n").encode("utf-8", "surrogatepass")


# Returns: Those of ``names``, what is in ``folder`` of the project ``top``, that no city is given: its git's folder, and the
#   STATE of a Gas City or a bd of the person's own, which would hold the city to it, and which it would change.
def own_state(top: Path, folder: str, names: list[str]) -> set[str]:
    return {n for n in names if n == ".git" or n in STATE and Path(folder) == top
            or n == STATE[0] and os.path.isdir(os.path.join(folder, n, MANAGED))}


# Takes each link to a skill of Gas City's that an earlier city, or a Gas City of the person's own, left in the project out
#   of ``copy``, a copy of it: this city's own are put in their place. So are the lists OWNERSHIP of them: a city deletes
#   what is in one and not in itself, the links to the skills of the person's own city too.
# Returns: Their paths.
def left_over(copy: Path) -> list[str]:
    out = []
    for folder, dirs, files in os.walk(copy):
        if folder == str(copy) and ".git" in dirs:
            dirs.remove(".git")
        if os.path.basename(folder) != "skills":
            continue
        for name in (*dirs, *files):
            at = os.path.join(folder, name)
            if name == OWNERSHIP:
                os.unlink(at)
            if not os.path.islink(at):
                continue
            target = os.readlink(at)
            if not os.path.isabs(target):
                target = os.path.relpath(os.path.normpath(os.path.join(folder, target)), copy)
            skill = _SKILL.search(os.path.normpath(target))
            if skill and name in (skill[1], name.split(".", 1)[0] + "." + skill[1]):
                os.unlink(at)
                out.append(os.path.relpath(at, copy))
    return sorted(out)
