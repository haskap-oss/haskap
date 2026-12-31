# adapters/gascity_adapter/pack_folders.py
# Purpose: The agents of a project's own Gas City pack as the city will have them, and the
#   folders their sessions open in, worked out before the city starts. Codex's and GitHub
#   Copilot CLI's terminals open only in folders Haskap has covered first, and an agent with a
#   coding agent of its own may write only its own folders, so both need them named beforehand.
#   The rules are Gas City's own, read from its pinned source: which agents a pack gives the
#   city and its rig (internal/config/pack.go: an unscoped one both, a patch over its pack's and
#   its imports'), how many sessions one may have and what each is called
#   (internal/config/session_capacity.go, cmd/gc/build_desired_state.go poolInstanceName), and
#   the folder a session of that name opens in (internal/workdir/workdir.go
#   ResolveWorkDirPathStrict).
#   A folder that cannot be known (an agent with any number of sessions, each in a folder of its
#   own; a work_dir that is more than names filled in; one outside the city) is an error that
#   names the agent and says why and what to write instead.
# Used by: adapters/gascity_adapter/runner.py; tests/entries/test_gascity_pack_folders.py.

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from adapters._shared.injail import plain_file

# What a pack's work_dir may name (internal/workdir PathContext). A default branch is not known
# before the city starts.
_NAMES = ("Agent", "AgentBase", "Rig", "RigRoot", "CityRoot", "CityName", "WorktreesRoot")
_FIELD = re.compile(r"\{\{-?\s*\.(\w+)\s*-?\}\}")
# The settings of an agent that say where its sessions open, how many it may have and which
# coding agent it is.
_KEYS = ("work_dir", "scope", "max_active_sessions", "min_active_sessions", "scale_check",
         "namepool", "tmux_alias", "pre_start", "provider", "env")


# One agent of a pack: its name, its settings (_KEYS), the names of its pool, the named
# sessions of it ((name, scope) each) and its pack's folder.
@dataclass
class PackAgent:

    name: str
    settings: dict = field(default_factory=dict)
    pool: tuple[str, ...] = ()
    named: tuple[tuple[str, str], ...] = ()
    pack: Path | None = None

    # Returns: its setting ``key`` (None when not set).
    def get(self, key: str):
        return self.settings.get(key)

    # Returns: the most sessions it may have at once (None for any number).
    def most(self) -> int | None:
        n = self.get("max_active_sessions")
        return n if isinstance(n, int) and n >= 0 else None

    # Returns: whether its sessions are always called by its own name alone (session_capacity.go
    #   UsesCanonicalSingletonPoolIdentity).
    def single(self) -> bool:
        return not self.pool and self.most() == 1

    # Returns: whether the pack itself says it may have several sessions (internal/workdir
    #   RequiresPoolWorkDirIsolationCheck).
    def pooled(self) -> bool:
        if self.most() == 0 or self.single():
            return False
        return bool(self.pool or self.get("min_active_sessions") is not None
                    or str(self.get("scale_check") or "").strip()
                    or self.get("max_active_sessions") is not None)


# Returns: The TOML file at ``path``, a file of ``within``, or {} when there is none.
def _toml(path: Path, within: Path) -> dict:
    try:
        return tomllib.loads(plain_file.read_text(path, within=within))
    except FileNotFoundError:
        return {}


# Returns: The names in the pool file at ``path`` (internal/config/namepool.go), a file of ``within``.
def _pool(path: Path, within: Path) -> tuple[str, ...]:
    try:
        lines = plain_file.read_text(path, within=within).splitlines()
    except OSError:
        return ()
    return tuple(s for s in (ln.strip() for ln in lines) if s and not s.startswith("#"))


# Returns: Every agent of the pack at ``pack`` (as own_pack.take copied it, or a project's own in the folder
#   ``project``) and of the packs it imports, each once by name, its pack's patches applied.
def agents(pack: Path, project: Path | None = None) -> list[PackAgent]:
    seen: set[Path] = set()
    within = project or pack

    # Reads one pack and those it imports. Returns: its agents and theirs, by name.
    def read(at: Path) -> dict[str, PackAgent]:
        real = at.resolve()
        if real in seen:
            return {}
        seen.add(real)
        doc = _toml(at / "pack.toml", within)
        mine: dict[str, PackAgent] = {}
        for one in (doc.get("imports") or {}).values():
            source = one.get("source") if isinstance(one, dict) else one
            if isinstance(source, str) and source.startswith((".", "..")):
                for name, agent in read(Path(os.path.normpath(at / source))).items():
                    mine.setdefault(name, agent)
        for folder in sorted(p for p in (at / "agents").glob("*") if p.is_dir()):
            if folder.name.startswith((".", "_")):
                continue
            own = _toml(folder / "agent.toml", within)
            pool = at / str(own["namepool"]) if own.get("namepool") else folder / "namepool.txt"
            mine[folder.name] = PackAgent(
                folder.name, {k: own[k] for k in _KEYS if k in own}, _pool(pool, within), pack=at)
        for one in (doc.get("patches") or {}).get("agent") or []:
            agent = mine.get(str(one.get("name") or "").rsplit(".", 1)[-1])
            if agent is None:
                continue
            agent.settings.update({k: one[k] for k in _KEYS if k in one})
            if one.get("namepool"):
                agent.pool = _pool(at / str(one["namepool"]), within)
            if one.get("pre_start_append"):
                agent.settings["pre_start"] = [*(agent.get("pre_start") or []),
                                               *one["pre_start_append"]]
        for one in doc.get("named_session") or []:
            agent = mine.get(str(one.get("template") or "").rsplit(".", 1)[-1])
            if agent is not None:
                agent.named = (*agent.named, (str(one.get("name") or one.get("template")),
                                              str(one.get("scope") or "")))
        return mine

    return list(read(pack).values())


# The city the folders are of: its folder, the rig's name and folder, and the name the pack is
# imported by.
@dataclass(frozen=True)
class City:

    root: Path
    rig: str
    rig_root: Path
    binding: str


# Returns: The folder a session called ``base`` ("own.reviewer", "own.reviewer-2") of ``agent``
#   opens in, for the city's own (``rig`` "") or the rig's.
# Errors: ValueError when its work_dir cannot be worked out.
def _folder(agent: PackAgent, base: str, rig: str, city: City) -> Path:
    spec = str(agent.get("work_dir") or "")
    trees = city.root / ".gc" / "worktrees"
    if not spec:
        if rig:
            return city.rig_root
        if base != f"{city.binding}.{agent.name}" and not agent.pooled():
            return trees / base.replace("/", "--").replace(".", "__")
        return city.root
    known = {"Agent": f"{rig}/{base}" if rig else base, "AgentBase": base, "Rig": rig,
             "RigRoot": str(city.rig_root) if rig else "", "CityRoot": str(city.root),
             "CityName": city.root.name, "WorktreesRoot": str(trees)}
    odd = [m for m in _FIELD.findall(spec) if m not in _NAMES]
    text = _FIELD.sub(lambda m: known.get(m.group(1), ""), spec)
    if odd or "{{" in text:
        raise ValueError(f"its work_dir ({spec}) is more than names Haskap can fill in before the "
                         f"city starts ({', '.join('{{.' + n + '}}' for n in _NAMES)})")
    at = Path(os.path.normpath(city.root / text))
    if not any(at == r or r in at.parents for r in (city.root, city.rig_root)):
        raise ValueError(f"its work_dir ({spec}) is outside the city and its rig")
    return at


# Returns: Every folder the sessions of ``agent`` can open in, in order.
# Errors: ValueError, said of the agent by name, when they cannot all be known.
def folders(agent: PackAgent, city: City) -> tuple[Path, ...]:
    out: list[Path] = []
    said = f"agent {agent.name}: "
    scope = str(agent.get("scope") or "")
    for rig in ("", city.rig):
        if (scope == "city" and rig) or (scope == "rig" and not rig):
            continue
        names = [agent.name]
        most = agent.most()
        if not agent.single() and most != 0:
            names += [n for n, where in agent.named
                      if not (where == "city" and rig) and not (where == "rig" and not rig)]
            names += [*agent.pool[:most],
                      *(f"{agent.name}-{i}" for i in range(len(agent.pool) + 1, (most or 0) + 1))]
        try:
            got = [_folder(agent, f"{city.binding}.{n}", rig, city) for n in names]
            if agent.get("tmux_alias"):
                # (A session may be called by its alias; its folder is then by that name.)
                got += [_folder(agent, f"{city.binding}.{_alias(agent, rig, city)}", rig, city)]
            if most is None and _folder(agent, f"{city.binding}.a-1", rig, city) != _folder(
                    agent, f"{city.binding}.a-2", rig, city):
                raise ValueError("it may have any number of sessions, each in a folder of its "
                                 "own, so they cannot be named before the city starts; give it "
                                 "max_active_sessions in its agent.toml")
        except ValueError as exc:
            raise ValueError(said + str(exc)) from None
        out += got
    return tuple(dict.fromkeys(out))


# Returns: The name ``agent``'s tmux_alias gives a session (internal/workdir ResolveTmuxAlias).
# Errors: ValueError when it cannot be worked out.
def _alias(agent: PackAgent, rig: str, city: City) -> str:
    base = f"{city.binding}.{agent.name}"
    known = {"Agent": f"{rig}/{base}" if rig else base, "AgentBase": base, "Rig": rig,
             "CityName": city.root.name}
    spec = str(agent.get("tmux_alias"))
    text = _FIELD.sub(lambda m: known.get(m.group(1), "{{"), spec)
    if "{{" in text:
        raise ValueError(f"its tmux_alias ({spec}) is more than names Haskap can fill in before "
                         "the city starts")
    return text.strip().replace("/", "--").replace(".", "__")


# Returns: Whether ``agent`` makes a git worktree of its folder as it starts (its pre_start, or a
#   script of its pack that names, says so): Haskap then makes it first where it covers a part of
#   that folder, as git adds none in a folder that holds anything.
def makes_worktree(agent: PackAgent) -> bool:
    for line in map(str, agent.get("pre_start") or []):
        if "worktree" in line:
            return True
        for named in re.findall(r"assets/[\w./-]+", line):
            script = (agent.pack or Path()) / named
            if ".." not in Path(named).parts and script.is_file() \
                    and b"git worktree" in script.read_bytes():
                return True
    return False


# How a session of each host is started: ``folders``, those it may open in, ``trees``, those of
# them that hold the rig's files, ``meter``, Haskap's meter socket for a Claude Code that reports
# to it, ``city``, the city's folder, ``settings``, its own Claude settings.
@dataclass(frozen=True)
class Seat:

    folders: tuple[Path, ...]
    trees: tuple[Path, ...]
    city: Path
    settings: Path
    meter: Path | None = None


# A project's own pack as the city is given it: the folder that holds it, each agent's host by
# name, and of the agents the city's own host runs the folders they open in (``folders``) and
# those of them that hold the rig's files (``trees``).
@dataclass
class Own:

    at: Path
    shell: Path
    hosts: dict[str, str] = field(default_factory=dict)
    agents: list = field(default_factory=list)
    folders: tuple[Path, ...] = ()
    trees: tuple[Path, ...] = ()

    # Returns: (the folders the agents run by ``host`` open in, those that hold the rig's files).
    # Errors: ValueError naming an agent whose folders cannot be known.
    def places(self, host: str, city: City) -> tuple[tuple[Path, ...], tuple]:
        mine = [(a, folders(a, city)) for a in self.agents
                if self.hosts[a.name] == host]
        return tuple(dict.fromkeys(f for _a, fs in mine for f in fs)), tuple(dict.fromkeys(
            f for a, fs in mine for f in fs
            if f == city.rig_root or (makes_worktree(a) and f != city.root)))
