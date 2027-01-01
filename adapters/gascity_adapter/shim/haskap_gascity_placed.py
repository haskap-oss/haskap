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
#   3. the MCP servers of the project's pack, in place of those that are there (internal/materialize/mcp_project.go).
#   Where the project has something of its own at such a path, it stays as it was. What an agent or the person changed in
#   the same file comes back without Gas City's part.
#   left_over knows the links of 1. that an earlier run, or a Gas City of the person's own, left in a project: Gas City takes
#   them for the person's, and would not put its skills there.
# Used by: adapters/gascity_adapter/shim/haskap_gascity_collaborate.py (in the jail: standard library only),
#   tests/entries/test_gascity_placed.py.

import json
import os
import re
from pathlib import Path

OWNERSHIP = ".gc-skill-ownership.json"
# Where a file holds MCP servers, by its path (BuildMCPProjection).
MCP_FILES = {".mcp.json": "mcpServers", ".gemini/settings.json": "mcpServers", "opencode.json": "mcp",
             "mimocode.json": "mcp", ".cursor/mcp.json": "mcpServers"}
# Where a link to a skill of Gas City's leads: into the store of packs of some Gas City, or into the project's own pack as a
# run's city had it, from the project (an earlier run made its links relative) or by its whole path.
_SKILL = re.compile(r"(?:(?:^\.\./gc-home/|^/.*/)cache/repos/[0-9a-f]{40,64}/|(?:^\.\./|/gascity/)city/packs/own/)"
                    r"(?:.+/)?skills/([^/]+)$")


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


# What Gas City puts among the files of the city whose work folder is ``work``.
class Placed:

    def __init__(self, work: Path) -> None:
        self.work = os.path.abspath(work)
        # (Gas City resolves the links of a path. Its state can be in a folder of the jail's own: the shim's acp_home.)
        self.tops = list(dict.fromkeys((self.work, os.path.realpath(work))))
        home = os.environ.get("GC_HOME", "")
        self.homes = [os.path.join(self.work, "gc-home"), *([os.path.abspath(home), os.path.realpath(home)] if home else [])]
        self._files: dict[str, list[bytes]] | None = None
        self._servers: set[str] = set()
        # Folders of the project that are repositories of their own, by their paths: none of their files came back.
        self.repositories: list[str] = []

    # Reads, once, what the packs of the city hold: each overlay's files by the path they are put at, and the names of the
    #   MCP servers of the project's pack.
    def _read(self) -> dict[str, list[bytes]]:
        if self._files is not None:
            return self._files
        self._files = {}
        city = os.path.join(self.work, "city")
        for top in dict.fromkeys((city, *(os.path.join(h, "cache", "repos") for h in self.homes))):
            for folder, dirs, files in os.walk(top):
                dirs[:] = [d for d in dirs if d not in (".git", ".gc", ".beads", "node_modules")]
                parts = os.path.relpath(folder, top).split(os.sep)
                if top == city and parts[0] == "packs" and parts[-1] == "mcp":
                    for name in files:
                        if name.endswith(".toml"):
                            said = re.search(rb'(?m)^\s*name\s*=\s*["\']([^"\']+)', self._bytes(folder, name))
                            self._servers.add(said.group(1).decode("utf-8", "replace") if said else
                                              name.removesuffix(".toml").removesuffix(".template"))
                if "overlay" not in parts:
                    continue
                at = parts[parts.index("overlay") + 1:]
                if at[:1] == ["per-provider"]:
                    at = at[2:]
                for name in files:
                    self._files.setdefault("/".join((*at, name)), []).append(self._bytes(folder, name))
        return self._files

    @staticmethod
    def _bytes(folder: str, name: str) -> bytes:
        try:
            return Path(folder, name).read_bytes()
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
        if path.rsplit("/", 1)[-1] == OWNERSHIP:
            return None
        files = self._read()
        # (An agent can open in a folder below the project's.)
        ends = ["/".join(path.split("/")[n:]) for n in range(path.count("/") + 1)]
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
        if json.dumps(now) == before:
            return data
        if now == had:
            return None
        return (json.dumps(now, indent=2, ensure_ascii=False) + "\n").encode("utf-8", "surrogatepass")


# Takes each link to a skill of Gas City's that an earlier city, or a Gas City of the person's own, left in the project out
#   of ``copy``, a copy of it: this city's own are put in their place.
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
