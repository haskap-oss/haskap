# adapters/qwen_code_adapter/person.py
# Purpose: The person's own set-up of Qwen Code, kept in the home Haskap holds for it (HOME: a home
#   folder of its own with Qwen Code's .qwen, and .agents, whose skills it reads too): its settings
#   (its tool servers, hooks, output style...), extensions, skills, commands, agents, output styles,
#   workflows, instructions (QWEN.md) and boards.
#   * It is written by Qwen Code's own commands (`qwen mcp add`, `qwen extensions install`, its
#     terminal there): the ``commands`` entry point, whose home folder it is, and ``channel``, which
#     keeps who is paired there (home).
#   * Every other run of its own on Linux has it (given): its settings as a copy, each tool server in
#     them and in an extension started through Haskap's checked server, its other folders read-only.
#   * Keys and connections typed there are not kept (KEYS): those are connected in Haskap.
#   * A remote tool server is reached in the other runs once a task of the person's named it on an
#     "mcp: https://..." line (remote, named): what a run wrote there opens no way out by itself. One the
#     person signed in to in their browser (signed) is asked by Haskap on this computer, which keeps the
#     sign-in (adapters/_shared/signed_in_mcp.py).
# Used by: adapters/qwen_code_adapter/runner.py; tests/entries/test_qwen_commands.py.

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from adapters._shared import gemini_family as family
from adapters._shared import own_sessions, signed_in_mcp
from adapters._shared.injail import project_config

HOME, DIR, AGENTS = "person", ".qwen", ".agents"
# Its own folder's parts another run reads as they are: what holds no program Qwen Code starts by
# itself (a command's or a skill's own lines go through its shell).
READ = ("skills", "commands", "agents", "output-styles", "workflows")
# What of a run is left there and not kept.
PASSING = ("tmp", "debug", "ide", "daemon")
# What of its settings Haskap decides, or holds a key.
KEYS = ("modelProviders", "proxy", "privacy", "telemetry")
# The addresses of the remote tool servers the person's tasks named (Haskap's own file, beside HOME: no
# run may write it).
SERVERS = "haskap-servers.json"
_MCP = re.compile(r"^[ \t]*mcp:[ \t]*(\S.*?)[ \t]*$", re.IGNORECASE | re.MULTILINE)


# What a run has of the person's set-up (given): the names of its tool servers, the hosts of the remote
# ones, their folders it reads, what in its own user folder it may not change, their instructions, and
# whether it names programs (settings or an extension of theirs).
@dataclass
class Given:

    names: list[str] = field(default_factory=list)
    hosts: list[str] = field(default_factory=list)
    reads: list[Path] = field(default_factory=list)
    sealed: list[Path] = field(default_factory=list)
    told: str = ""
    programs: bool = False


# Returns: The folder of ``entry_id``'s home that is the person's own, its .qwen and .agents made in
#   it; a link a run left in the place of one taken away, so nothing outside is reached through it.
def folder(entry_id: str) -> Path:
    home = own_sessions.kept(entry_id, HOME, re.compile(r"\.qwen|\.agents"))
    for at in (home / DIR, home / AGENTS, home / DIR / "extensions"):
        if at.is_symlink() or at.exists() and not at.is_dir():
            at.unlink()
        at.mkdir(mode=0o700, exist_ok=True)
    return home


# Returns: What the file ``path`` holds, "" for none, or for a link.
def _text(path: Path) -> str:
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), encoding="utf-8") as f:
            return f.read()
    except (OSError, ValueError):
        return ""


# Returns: The JSON object in ``path`` (comments allowed, as Qwen Code allows them), {} for none.
def _json(path: Path) -> dict:
    if path.is_symlink():
        return {}
    doc = project_config.read_json(path)[0]
    return doc if isinstance(doc, dict) else {}


# Writes ``doc`` in ``path`` whole.
def _write(path: Path, doc) -> None:
    tmp = path.with_name(f".{path.name}.haskap")
    tmp.unlink(missing_ok=True)
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# Returns: ``settings`` without what Haskap decides (KEYS, its sign-in, its model).
def _ours_out(settings: dict) -> dict:
    out = {k: v for k, v in settings.items() if k not in KEYS}
    if isinstance(out.get("security"), dict):
        out["security"] = {k: v for k, v in out["security"].items() if k != "auth"}
    if isinstance(out.get("model"), dict):
        out["model"] = {k: v for k, v in out["model"].items() if k not in ("name", "generationConfig")}
    return out


# Makes the person's home folder ready for a run that is in it: what an earlier one left behind and the
#   connections written in it taken away, an extension they turned off for themselves off in any folder
#   (Qwen Code notes it for their home folder, which holds no working copy here).
# Returns: The folder, its HOME.
def home(entry_id: str) -> Path:
    at = folder(entry_id)
    qwen = at / DIR
    for name in (*PASSING, "projects"):
        own_sessions.remove(qwen / name)
    path = qwen / "settings.json"
    had = _json(path)
    if had and (new := _ours_out(had)) != had:
        _write(path, new)
    path = qwen / "extensions" / "extension-enablement.json"
    had = _json(path)
    rule = f"{at}/*"
    new = {}
    for name, x in had.items():
        rules = [r for r in (x.get("overrides") if isinstance(x, dict) else None) or []
                 if isinstance(r, str) and r not in ("/*", "!/*")]
        mine = [r for r in rules if r.lstrip("!") == rule]
        new[name] = {"overrides": [*(["!/*"] if mine and mine[-1].startswith("!") else []), *rules]}
    if new != had:
        _write(path, new)
    return at


# Returns: (the https addresses the "mcp:" lines of task ``text`` name, the text without them).
# Errors: ValueError for one that is no such address.
def remote(text: str) -> tuple[list[str], str]:
    urls = [u.strip() for line in _MCP.findall(text) for u in line.split(",") if u.strip()]
    for url in urls:
        u = urlsplit(url)
        if u.scheme != "https" or not u.hostname or u.port not in (None, 443) \
                or any(c.isspace() for c in url):
            raise ValueError(f"an mcp: line names a server's https address, not {url!r}")
    return urls, _MCP.sub("", text)


# Remembers ``urls``, the remote tool servers a task of the person's named.
# Returns: Every one their tasks named.
def named(entry_id: str, urls=()) -> set[str]:
    path = folder(entry_id).parent / SERVERS
    try:
        had = {str(u) for u in json.loads(_text(path) or "[]")}
    except (ValueError, TypeError):
        had = set()
    if not set(urls) <= had:
        _write(path, sorted(had | set(urls)))
    return had | set(urls)


# Returns: The address of the remote tool server ``cfg`` gives, "" for one that is a program.
def _address(cfg) -> str:
    return next((str(cfg[k]) for k in ("httpUrl", "url", "tcp") if cfg.get(k)), "") \
        if isinstance(cfg, dict) else ""


# Returns: The name a remote tool server only a task named goes by.
def name_of(url: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", urlsplit(url).netloc + urlsplit(url).path).strip("-")


# Returns: The addresses of the person's own remote tool servers that have a key of their own in their
#   headers: they take no sign-in.
def keyed(entry_id: str) -> set[str]:
    listed = _json(folder(entry_id) / DIR / "settings.json").get("mcpServers")
    return {_address(x) for x in (listed.values() if isinstance(listed, dict) else ())
            if isinstance(x, dict) and any(str(h).lower() == "authorization" for h in x.get("headers") or ())}


# Returns: The settings of tool server ``cfg`` at ``url``, which the person signed in to, for a run: Haskap's
#   program in its place, what else they chose for it kept. ``grant``: the variable it must not hold.
def signed(cfg: dict, url: str, grant: str) -> dict:
    got = signed_in_mcp.server(url)
    return {**{k: v for k, v in cfg.items() if k in ("includeTools", "excludeTools", "trust", "timeout",
                                                     "description")},
            "command": got["command"], "args": got["args"], "env": {**got["env"], grant: ""}}


# Returns: {name: settings} of the tool servers named by the person's tasks that they signed in to, as
#   ``commands`` is given them (over those of its own settings, whose names they keep).
def signed_servers(entry_id: str, grant: str) -> dict:
    from harness.entries import named_servers

    listed = _json(folder(entry_id) / DIR / "settings.json").get("mcpServers")
    listed = listed if isinstance(listed, dict) else {}
    out = {}
    for url in named(entry_id):
        if url not in keyed(entry_id) and named_servers.signed_in(entry_id, url):
            theirs = {n: x for n, x in listed.items() if _address(x) == url} or {name_of(url): {}}
            out.update({n: signed(x, url, grant) for n, x in theirs.items()})
    return out


# Gives a run the person's set-up in ``qwen_dir``, its own user folder there: every tool server through
#   Haskap's checked ``server`` (``risk_socket``, ``grant``: project_config.wrap); ``own``: the names of
#   Haskap's servers; ``urls``: the remote ones this task named; what is not given is added to ``said``.
def given(entry_id: str, qwen_dir: Path, server: Path, risk_socket: str, grant: str, own,
          urls: list[str], said: list[str]) -> Given:
    home(entry_id)
    from harness.entries import named_servers

    qwen, known = folder(entry_id) / DIR, named(entry_id, urls)
    with_key = keyed(entry_id)
    mine = {u for u in known - with_key if named_servers.signed_in(entry_id, u)}
    out_of_it = {u for u in known - with_key - mine
                 if named_servers.asks(entry_id, u) == named_servers.SIGN_IN}
    settings = project_config.without_names(_ours_out(_json(qwen / "settings.json")), (grant,))
    settings.pop("channels", None)
    had = Given(programs=bool(settings))
    names, hosts = had.names, had.hosts

    # Returns: Those of ``servers`` this run can have, each through the checked server; ``whose``: how
    #   they are said.
    def ready(servers, whose: str) -> dict:
        out = {}
        for n, cfg in servers.items() if isinstance(servers, dict) else ():
            at = _address(cfg)
            if n in own:
                continue
            if at and at not in known:
                said.append(f"{whose} tool server {n} ({at}): name it once on an mcp: line")
                continue
            if at in mine:
                out[n] = signed(cfg, at, grant)
                continue
            if at in out_of_it:
                said.append(f"{whose} tool server {n} ({at}): sign in to it on this entry's page")
                continue
            wrapped, why = project_config.wrap(cfg, server, risk_socket, grant)
            if wrapped is None:
                said.append(f"{whose} tool server {n} ({why})")
                continue
            out[n] = wrapped
            if at:
                hosts.append(urlsplit(at).hostname or "")
        names.extend(out)
        return out

    listed = settings.pop("mcpServers", None)
    servers = ready(listed, "your")
    there = {_address(listed[n]) for n in servers}
    for url in dict.fromkeys((*urls, *sorted(mine))):
        if url not in there:
            # (One only this task names, or one they signed in to.)
            servers |= ready({name_of(url): {"httpUrl": url}}, "the task's")
    if servers:
        settings["mcpServers"] = servers
    if settings:
        _write(qwen_dir / "settings.json", settings)

    enabled = _json(qwen / "extensions" / "extension-enablement.json")
    for source in sorted((qwen / "extensions").iterdir()):
        if source.is_symlink() or not (source / "qwen-extension.json").is_file():
            continue
        rules = (enabled.get(source.name) or {}).get("overrides") or []
        if "!/*" in rules:
            continue
        try:
            name, theirs = family.extension(source, qwen_dir / "extensions", "qwen-extension.json",
                                            server, risk_socket, grant, said)
        except (OSError, ValueError) as exc:
            said.append(f"your extension {source.name} ({exc})")
            continue
        path = qwen_dir / "extensions" / name / "qwen-extension.json"
        doc = _json(path)
        if isinstance(doc.get("mcpServers"), dict):
            # (Its programs are through the checked server already.)
            kept = {n: x for n, x in doc["mcpServers"].items()
                    if n not in own and (not _address(x) or _address(x) in known)}
            said += [f"your extension {name}'s tool server {n} ({_address(x)}): name it once on an "
                     "mcp: line" for n, x in doc["mcpServers"].items() if n not in own and n not in kept]
            for n, x in list(kept.items()):
                if (at := _address(x)) in mine:
                    kept[n] = signed(x, at, grant)
                elif at in out_of_it:
                    del kept[n]
                    said.append(f"your extension {name}'s tool server {n} ({at}): sign in to it on this "
                                "entry's page")
            hosts += [urlsplit(a).hostname or "" for x in kept.values() if (a := _address(x))]
            if kept != doc["mcpServers"]:
                _write(path, {**doc, "mcpServers": kept})
            theirs = sorted(kept)
        names += theirs
        had.sealed.append(qwen_dir / "extensions" / name)
        had.programs = True
    for name in READ:
        at = qwen / name
        if at.is_dir() and not at.is_symlink() and not (qwen_dir / name).exists():
            (qwen_dir / name).symlink_to(at, target_is_directory=True)
            had.reads.append(at)
    agents = folder(entry_id) / AGENTS
    if not (qwen_dir.parent / AGENTS).exists():
        (qwen_dir.parent / AGENTS).symlink_to(agents, target_is_directory=True)
        had.reads.append(agents)
    had.names, had.hosts = list(dict.fromkeys(names)), list(dict.fromkeys(h for h in hosts if h))
    had.told = _text(qwen / "QWEN.md")
    return had


# Returns: The folder its channels keep who is paired and their chats in, for the ``channel`` runs to write.
def channels(entry_id: str) -> Path:
    at = folder(entry_id) / DIR / "channels"
    if at.is_symlink() or at.exists() and not at.is_dir():
        at.unlink()
    at.mkdir(mode=0o700, exist_ok=True)
    return at
