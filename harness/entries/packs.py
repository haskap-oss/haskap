# harness/entries/packs.py
# Purpose: Skill packs: catalog entries that are a set of Agent Skills (SKILL.md folders) from
#   a pinned open-source repository, run on a host agent entry (Claude Code or Codex CLI)
#   with the pack's skills offered to it read-only. Says where a pack works (wherever one of
#   its hosts does), which host runs it on a connection, which skill folders it offers, and
#   what in a pack's manifest or source does not hold up.
# Used by: harness.entries.support (a pack's support matrix), harness.entries.run (runs a
#   pack on its host), harness.entries.broker (lets the host read the pack's skills),
#   tests/entries/test_skill_packs.py, tests/entries/test_academic_research_skills_pack.py.
#
# A pack adds no control of its own and removes none: its run is its host's run, through the
# host's adapter, in the host's jail, with the host's command check, routes and limits. The
# only difference is that the pack's skill folders, unmodified at the pinned commit, are
# bound into the jail read-only and named to the host where it looks for skills
# (adapters/_shared/skills.py). The run's credit names the pack (its repository and commit).
# A pack that is a Claude Code plugin may also give Claude Code its plugin's own agents and
# hooks the same way (plugin_parts): an agent may only have fewer tools than its host allows,
# and a hook only adds its own refusal beside Haskap's checks (plugin_problems). A pack that is
# a marketplace of several plugins (pack.plugins: pack_plugins) gives each whole, under its own
# name: on Claude Code its skills, agents, slash commands, hooks (every command a hook runs
# checked by Haskap first: checked_hooks) and Workflow scripts; on Codex its agents as agent
# roles and on OpenCode as agents, with its commands.
# A skill whose SKILL.md has no front matter naming and describing it (Scientific Writer's
# scholar-evaluation) is offered all the same: Haskap derives its name and description from its
# first heading and paragraph and gives the host its own copy of the folder with that front
# matter first (derived_skill, under Haskap's cache), the pinned source left as it is.

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from harness.entries import registry
from harness.entries.manifest import EntryManifest

# A connection's provider (the route of "route/model") and the client protocol of the host
# that speaks to it with an API key: an Anthropic key is Claude Code's, an OpenAI key Codex's.
_PROVIDER_PROTOCOL = {"anthropic": "anthropic-messages", "openai": "openai-responses"}


# Returns: The host entries ``m`` names, in its order of preference.
# Errors: ValueError when one is not a listed entry, or is not a host agent.
def hosts(m: EntryManifest, base: Path | None = None) -> list[registry.Entry]:
    out = []
    for host_id in (m.pack.hosts if m.pack else ()):
        h = registry.get(host_id, base)
        if h is None:
            raise ValueError(f"{m.name} runs on {host_id}, which this catalog does not list")
        if h.manifest.kind != "host-agent":
            raise ValueError(f"{m.name} runs on {host_id}, which is not a host agent")
        out.append(h)
    return out


# Returns: What runs what, plainly, for a pack that needs a vendor's program (pack.requires):
#   "Android Skills, run by Claude Code, Codex or OpenCode. Needs Google's Android SDK and your
#   acceptance of its licence."; "" for a pack that needs none. Haskap supplies the vendor's
#   program to the agent: its card, View workflow and a plan's step say so in these words.
def run_by(m: EntryManifest, base: Path | None = None) -> str:
    if m.pack is None or not m.pack.requires:
        return ""
    names = [h.manifest.name.removesuffix(" CLI") for h in hosts(m, base)]
    by = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
    needs = " and ".join(m.pack.requires.values())
    return f"{m.name}, run by {by}. Needs {needs}."


# Returns: Why skill pack ``m`` cannot run on ``connection`` and ``compute`` ("" when one of
#   its hosts can): its support is its hosts', never more (harness.entries.support.refusal,
#   which also checks the pack's own compute and needs).
def refusal(m: EntryManifest, connection: str, compute: str = "local",
            base: Path | None = None) -> str:
    return _joined(m, connection, compute, base, lambda h: _support().refusal(
        h.manifest, connection, compute))


# Returns: What none of ``m``'s hosts' adapters does on ``connection`` and ``compute``, on
#   any computer ("" when one of them does): each host's support.adapter_refusal.
def gap(m: EntryManifest, connection: str, compute: str = "local",
        base: Path | None = None) -> str:
    return _joined(m, connection, compute, base, lambda h: _support().adapter_refusal(
        h.manifest, connection, compute))


# Returns: What this computer (or the machines added to it) lacks for every host of ``m`` that
#   supports ``connection`` and ``compute`` ("" when one of them can run there now).
def here_refusal(m: EntryManifest, connection: str, compute: str = "local",
                 base: Path | None = None) -> str:
    try:
        found = [h for h in hosts(m, base)
                 if not _support().adapter_refusal(h.manifest, connection, compute)]
    except ValueError as exc:
        return str(exc)
    if not found:
        return ""
    reasons = []
    for h in found:
        why = _support().here_refusal(h.manifest, connection, compute)
        if not why:
            return ""
        reasons.append(why)
    return f"{m.name} runs on {' or '.join(h.manifest.name for h in found)}: " \
        + "; ".join(reasons)


def _support():
    from harness.entries import support

    return support


# Returns: "" when ``why`` of one of ``m``'s hosts is "", else every host's reason joined.
def _joined(m: EntryManifest, connection: str, compute: str, base: Path | None, why) -> str:
    try:
        found = hosts(m, base)
    except ValueError as exc:
        return str(exc)
    reasons = []
    for h in found:
        got = why(h)
        if not got:
            return ""
        reasons.append(got)
    return f"{m.name} runs on {' or '.join(h.manifest.name for h in found)}: " \
        + "; ".join(reasons)


# Returns: The host that runs ``pack`` on ``connection`` with ``model`` ("route/model") on
#   ``compute``: the plan's own client when it is one of the pack's hosts and can run there,
#   else on an API key the host whose client speaks that provider's protocol, else the first
#   host that works there.
# Errors: ValueError naming why no host can, or what in the pack is unsound.
def choose_host(pack: registry.Entry, connection: str, model: str,
                base: Path | None = None, compute: str = "local") -> registry.Entry:
    from harness.entries import support

    m = pack.manifest
    found = hosts(m, base)
    able = [h for h in found if not support.refusal(h.manifest, connection, compute)]
    if not able:
        raise ValueError(refusal(m, connection, compute, base) or f"{m.name} has no host")
    native = [h for h in able if h.manifest.models.connections.get(connection) == "native"]
    if native:
        return native[0]
    want = _PROVIDER_PROTOCOL.get(model.split("/", 1)[0]) if connection == "api_key" else None
    return next((h for h in able if h.manifest.models.protocol == want), able[0])


# Returns: The pinned source ``pack``'s skills are in: its own, or that of the entry its
#   pack.skills_from names (None when it has none).
# Errors: ValueError when that entry is not listed or its source is not as pinned.
def skills_source(pack: registry.Entry) -> Path | None:
    m = pack.manifest
    other = m.pack.skills_from if m.pack is not None else ""
    if not other:
        return pack.source_dir
    found = registry.get(other)
    if found is None or found.source_dir is None:
        raise ValueError(f"{m.name}: its skills are in {other}'s source, which is not listed")
    why = found.source_refusal()
    if why:
        raise ValueError(f"{m.name}: its skills' source ({other}) is not as pinned: {why}")
    return found.source_dir


# Returns: The pinned source skill ``s`` of ``pack`` is read from: ``own`` (the pack's,
#   skills_source) for its own; for one of a companion's (PackSkill.source), that entry's
#   source where the companion is installed here (its licence accepted, if it asks for one)
#   and its source is as pinned, so its programs are given with it (harness.entries.broker,
#   _companions); else None, and it is not offered in this run.
def skill_root(pack: registry.Entry, s, own: Path | None) -> Path | None:
    if not getattr(s, "source", ""):
        return own
    from harness.entries import install, licence_accept

    other = registry.get(s.source)
    if other is None or other.source_dir is None or other.manifest.pack is None:
        return None
    if install.installed(other) is None or not licence_accept.accepted(other) \
            or other.source_refusal():
        return None
    return other.source_dir


# Returns: Each skill ``pack`` offers as (its name, its folder in the pinned source, links
#   resolved), in the manifest's order.
# Errors: ValueError for a folder that is missing, has no SKILL.md, or leads out of the
#   pack's source.
#   A skill whose SKILL.md has no front matter naming and describing it is given as
#   Haskap's copy of its folder with that front matter derived (derived_skill), never by
#   editing the pinned source.
def skills(pack: registry.Entry) -> tuple[tuple[str, Path], ...]:
    m = pack.manifest
    if m.pack is None:
        return ()
    source = skills_source(pack)
    if source is None:
        return ()
    out = []
    for s in m.pack.skills:
        root = skill_root(pack, s, source)
        if root is None:
            continue
        root = root.resolve()
        folder = (root / s.path).resolve()
        if folder != root and root not in folder.parents:
            raise ValueError(f"{m.name}: skill {s.name} leads out of its source ({s.path})")
        if not (folder / "SKILL.md").is_file():
            raise ValueError(f"{m.name}: skill {s.name} has no SKILL.md at {s.path}")
        out.append((s.name, derived_skill(pack, s.name, folder) or folder))
    return tuple(out)


# Returns: The name and description a SKILL.md with no front matter is given (``derived``):
#   the name its first heading makes (lower-case words joined by dashes: "# Scholar
#   Evaluation" is "scholar-evaluation") and the first paragraph after it that is not a
#   heading, at most DERIVED_DESCRIPTION characters; {} when it has no heading or no such
#   paragraph.
DERIVED_DESCRIPTION = 1024


def derived(text: str) -> dict:
    lines = text.splitlines()
    head = next((i for i, ln in enumerate(lines) if re.match(r"^#\s+\S", ln)), None)
    if head is None:
        return {}
    name = re.sub(r"[^a-z0-9]+", "-", lines[head].lstrip("#").strip().lower()).strip("-")
    paras = "\n".join(lines[head + 1:]).split("\n\n")
    para = next((p for p in paras if p.strip() and not p.lstrip().startswith(("#", "```",
                                                                            "<!--"))), "")
    description = " ".join(para.split())[:DERIVED_DESCRIPTION]
    if not name or not description:
        return {}
    return {"name": name[:64], "description": description}


# Returns: The front matter a host is given for the SKILL.md at ``path``: its own when it names
#   and describes the skill, else what Haskap derives from its first heading and paragraph
#   (``derived``), else its own as it is.
def given_frontmatter(path: Path) -> dict:
    fm = frontmatter(path)
    if fm.get("name") and str(fm.get("description") or "").strip():
        return fm
    got = derived(Path(path).read_text(encoding="utf-8", errors="replace"))
    return {**fm, **{k: v for k, v in got.items() if not fm.get(k)}} if got else fm


# The folder under Haskap's cache that holds its copies of skills given derived front matter.
DERIVED_DIR = "derived-skills"


# Returns: For skill ``name`` of ``pack`` at ``folder``, whose SKILL.md has no front matter
#   naming and describing it, Haskap's copy of the folder with that front matter put first
#   in its SKILL.md (given_frontmatter), the rest of the text and every other file as pinned:
#   made once under the cache (by the pack's pin and the SKILL.md's sha256, so a new pin or
#   text makes a new copy), never written into the pinned source. None for a skill with its
#   own front matter, or one nothing can be derived for (``problems`` says so).
def derived_skill(pack: registry.Entry, name: str, folder: Path) -> Path | None:
    import hashlib
    import os
    import secrets
    import shutil

    from harness.paths import cache_dir

    skill_md = Path(folder) / "SKILL.md"
    own = frontmatter(skill_md)
    if own.get("name") and str(own.get("description") or "").strip():
        return None
    fm = given_frontmatter(skill_md)
    if not fm.get("name") or not str(fm.get("description") or "").strip():
        return None
    raw = skill_md.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    if text.startswith("---"):
        # Front matter of its own that names or describes nothing: what follows it is kept.
        _h, sep, rest = text[3:].partition("\n---")
        text = rest.split("\n", 1)[1] if sep and "\n" in rest else text
    body = ("---\n" + yaml.safe_dump({"name": fm["name"], "description": fm["description"]},
                                     sort_keys=False, allow_unicode=True, width=1 << 16)
            + "---\n\n" + text)
    pin = (pack.manifest.pin or "unpinned")[:12]
    where = (cache_dir() / DERIVED_DIR / pack.id / pin
             / f"{name}-{hashlib.sha256(raw).hexdigest()[:12]}")
    target = where / "SKILL.md"
    try:
        if target.is_file() and not target.is_symlink() \
                and target.read_text(encoding="utf-8") == body:
            return where.resolve()
    except OSError:
        pass
    where.parent.mkdir(parents=True, exist_ok=True)
    tmp = where.with_name(f".{where.name}.{secrets.token_hex(4)}.tmp")
    shutil.copytree(folder, tmp, symlinks=False, ignore_dangling_symlinks=True)
    (tmp / "SKILL.md").write_text(body, encoding="utf-8")
    old = where.with_name(f".{where.name}.{secrets.token_hex(4)}.old")
    if where.exists():
        os.replace(where, old)
    try:
        os.replace(tmp, where)
    except OSError:
        # Another process made it first: its copy is the same.
        shutil.rmtree(tmp, ignore_errors=True)
    shutil.rmtree(old, ignore_errors=True)
    return where.resolve()


# Returns: The frontmatter of a SKILL.md (the YAML between its first two "---" lines), {}
#   when it has none or it is not a mapping.
def frontmatter(path: Path) -> dict:
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    if not text.startswith("---"):
        return {}
    head, sep, _rest = text[3:].partition("\n---")
    if not sep:
        return {}
    try:
        data = yaml.safe_load(head)
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


# Returns: A line for everything in ``pack`` that does not hold up ([] when sound): its
#   hosts listed and host agents, each entry point using an entry point every host has, its
#   controls delivered exactly as its hosts deliver them, and each skill a SKILL.md whose
#   name is the manifest's and which says when to use it.
def problems(pack: registry.Entry, base: Path | None = None) -> list[str]:
    m = pack.manifest
    out: list[str] = []
    try:
        found = hosts(m, base)
    except ValueError as exc:
        return [str(exc)]
    for h in found:
        points = {p.id for p in h.manifest.entry_points}
        out += [f"entry point {p.id} uses {p.uses}, which {h.manifest.name} does not have"
                for p in m.entry_points if p.uses not in points]
        if h.manifest.controls != m.controls:
            out.append(f"its controls are not delivered as {h.manifest.name} delivers them")
        if h.manifest.risk.tier > m.risk.tier:
            out.append(f"its risk tier {m.risk.tier} is below {h.manifest.name}'s "
                       f"({h.manifest.risk.tier})")
    try:
        offered = skills(pack)
    except ValueError as exc:
        return [*out, str(exc)]
    for name, folder in offered:
        fm = frontmatter(folder / "SKILL.md")
        if fm.get("name") != name:
            out.append(f"skill {name}: its SKILL.md is named {fm.get('name')!r}")
        if not str(fm.get("description") or "").strip():
            out.append(f"skill {name}: its SKILL.md does not say when to use it")
    out += plugin_problems(pack)
    return out


# The front matter a plugin agent of a pack may have: words for the agent, the tools it may
# use (only ever fewer than its host allows) and "inherit" as its model (the run's model in
# any case: CLAUDE_CODE_SUBAGENT_MODEL). Never hooks, MCP servers, a permission mode, skills
# or a memory of its own.
PLUGIN_AGENT_KEYS = frozenset({"name", "description", "tools", "model", "color"})
# What else a project's own Claude Code agents may have (a pack.plugin that is given
# everywhere): a bound on their turns, tools they are refused, a notes folder in the working
# copy, a working copy of their own inside it, and skills of the pack they start with. None
# gives an agent more than its host's run has.
PROJECT_AGENT_KEYS = PLUGIN_AGENT_KEYS | {"maxTurns", "disallowedTools", "memory", "isolation",
                                          "skills"}
# How a plugin's hook names a program of its own, as Claude Code fills it in.
_ROOT_PATH = re.compile(r"\$\{CLAUDE_PLUGIN_ROOT(?::-\.)?\}/([^\"'\s;|&<>]+)")


# Returns: What of its Claude Code plugin ``pack`` offers besides its skills (manifest
#   pack.plugin), each as (its name in the plugin folder, its folder in the pinned source,
#   links resolved): "agents", "hooks", then each folder its hooks run programs from;
#   () for a pack without any.
# Errors: ValueError for a folder that is missing or leads out of the pack's source, or a
#   hooks folder without hooks.json.
def plugin_parts(pack: registry.Entry) -> tuple[tuple[str, Path], ...]:
    m = pack.manifest
    p = m.pack.plugin if m.pack is not None else None
    if p is None or pack.source_dir is None:
        return ()
    root = pack.source_dir.resolve()
    named = ([("agents", p.agents)] if p.agents else []) + \
        ([("hooks", p.hooks)] if p.hooks else []) + [(Path(f).name, f) for f in p.folders]
    out = []
    for name, rel in named:
        folder = (root / rel).resolve()
        if root not in folder.parents or not folder.is_dir():
            raise ValueError(f"{m.name}: plugin folder {rel} is not a folder of its source")
        out.append((name, folder))
    if p.hooks and not p.hooks_settings and not (dict(out)["hooks"] / "hooks.json").is_file():
        raise ValueError(f"{m.name}: its hooks folder {p.hooks} has no hooks.json")
    if p.hooks_settings:
        settings = (root / p.hooks_settings).resolve()
        if root not in settings.parents or not settings.is_file():
            raise ValueError(f"{m.name}: its hooks settings {p.hooks_settings} is not a file "
                             "of its source")
    return tuple(out)


# Returns: ``pack``'s plugin hooks document ({"hooks": {event: [groups]}}): its hooks folder's
#   hooks.json, or, for a pack whose hooks are in a project settings file (pack.plugin
#   hooks_settings), that file's "hooks" with each "$CLAUDE_PROJECT_DIR/<hooks folder>/" (as
#   "$CLAUDE_PROJECT_DIR" or "${CLAUDE_PROJECT_DIR}") made "${CLAUDE_PLUGIN_ROOT}/hooks/".
# Errors: OSError, ValueError when it cannot be read.
def hooks_doc(pack: registry.Entry) -> dict:
    import json

    p = pack.manifest.pack.plugin
    root = pack.source_dir.resolve()
    if not p.hooks_settings:
        return json.loads((root / p.hooks / "hooks.json").read_text(encoding="utf-8"))
    doc = json.loads((root / p.hooks_settings).read_text(encoding="utf-8"))
    folder = p.hooks.strip("/")

    def plugin_path(text: str) -> str:
        for var in ("${CLAUDE_PROJECT_DIR}", "$CLAUDE_PROJECT_DIR"):
            text = text.replace(f"{var}/{folder}/", "${CLAUDE_PLUGIN_ROOT}/hooks/")
        return text

    hooks = doc.get("hooks") if isinstance(doc, dict) else None
    out: dict = {}
    for event, groups in (hooks or {}).items():
        out[event] = [{**g, "hooks": [{**h, "command": plugin_path(str(h.get("command") or ""))}
                                      if isinstance(h, dict) and "command" in h else h
                                      for h in g.get("hooks") or []]}
                      if isinstance(g, dict) else g for g in groups or []]
    return {"hooks": out}


# Returns: A line for everything in ``pack``'s plugin agents and hooks that does not hold up
#   ([] when sound or when it offers none): each agent a Markdown file with a name and a
#   description and only PLUGIN_AGENT_KEYS, its model "inherit" if any; each hook a command
#   (no prompt or agent hooks) that runs a file of the plugin's own folders by
#   ${CLAUDE_PLUGIN_ROOT}, and names no other place of the plugin. For a pack of several
#   plugins (pack.plugins), the same of each (pack_plugin_problems).
def plugin_problems(pack: registry.Entry) -> list[str]:
    if pack.manifest.pack is not None and pack.manifest.pack.plugins:
        return pack_plugin_problems(pack)
    try:
        parts = dict(plugin_parts(pack))
    except ValueError as exc:
        return [str(exc)]
    out: list[str] = []
    if "agents" in parts:
        every = pack.manifest.pack.plugin.everywhere
        out += _agent_problems(parts["agents"], "plugin agent", any_model=every,
                               keys=PROJECT_AGENT_KEYS if every else PLUGIN_AGENT_KEYS)
        if not any(parts["agents"].iterdir()):
            out.append("its plugin agents folder is empty")
    if "hooks" in parts:
        try:
            doc = hooks_doc(pack)
        except (OSError, ValueError):
            doc = None
        out += _hook_problems(parts["hooks"], parts, "its", doc=doc)
    return out


# Returns: A line for each agent file in ``folder`` that does not hold up (``said`` names
#   it): a Markdown file with a name and a description and only ``keys``, its model "inherit"
#   if any unless ``any_model`` (a pack of several plugins, or agents given everywhere: every
#   sub-agent runs on the run's model whatever it names, CLAUDE_CODE_SUBAGENT_MODEL).
def _agent_problems(folder: Path, said: str, any_model: bool = False,
                    keys: frozenset = PLUGIN_AGENT_KEYS) -> list[str]:
    out: list[str] = []
    for f in sorted(folder.iterdir()):
        if f.suffix != ".md" or not f.is_file() or f.is_symlink():
            out.append(f"{said} {f.name}: not a Markdown file")
            continue
        fm = frontmatter(f)
        extra = sorted(set(fm) - keys)
        if extra:
            out.append(f"{said} {f.name}: its front matter sets {extra}")
        if not fm.get("name") or not str(fm.get("description") or "").strip():
            out.append(f"{said} {f.name}: it has no name or description")
        if not any_model and fm.get("model", "inherit") != "inherit":
            out.append(f"{said} {f.name}: it picks its own model ({fm.get('model')!r})")
    return out


# Returns: A line for each hook in ``hooks``/hooks.json that does not hold up (``said`` names
#   its plugin): a command that runs a file of the plugin's own folders (``parts``, by their
#   names at its root) by ${CLAUDE_PLUGIN_ROOT}, never leading out of them; with
#   ``prompts`` (a pack of several plugins) also a prompt hook on Stop or SubagentStop, which
#   runs no program and can only ask the session to go on.
def _hook_problems(hooks: Path, parts: dict, said: str, prompts: bool = False,
                   doc: dict | None = None) -> list[str]:
    import json

    try:
        if doc is None:
            doc = json.loads((hooks / "hooks.json").read_text(encoding="utf-8"))
        events = doc["hooks"].items()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [f"{said} hooks.json cannot be read"]
    out: list[str] = []
    for event, groups in events:
        for group in groups if isinstance(groups, list) else [None]:
            entries = group.get("hooks") if isinstance(group, dict) else None
            for h in entries if isinstance(entries, list) else [None]:
                if prompts and isinstance(h, dict) and h.get("type") == "prompt" \
                        and event in PROMPT_HOOK_EVENTS and str(h.get("prompt") or "").strip():
                    continue
                if not isinstance(h, dict) or h.get("type") != "command":
                    out.append(f"{said} {event} hook is not a command")
                    continue
                found = _ROOT_PATH.findall(str(h.get("command") or ""))
                if not found:
                    out.append(f"{said} {event} hook runs nothing of the plugin's own")
                for rel in found:
                    top, _, rest = rel.partition("/")
                    base = parts.get(top)
                    target = (base / rest).resolve() if base is not None and rest else None
                    if top == "agents" or target is None or not target.is_file() \
                            or base.resolve() not in target.parents:
                        out.append(f"{said} {event} hook runs {rel}, which is not a file of "
                                   "its plugin folders")
    return out


# The hook events a pack plugin's prompt hook may be on (_hook_problems): those that end a
# turn or a sub-agent's, where it can only ask the session to go on.
PROMPT_HOOK_EVENTS = frozenset({"Stop", "SubagentStop"})
# The front matter a pack plugin's slash command may have: words for it, the tools it may
# use (Claude Code still refuses those Haskap's runner refuses whatever a command allows:
# its own web search and fetch, its question tool) and whether only a person may start it.
# Never a model of its own.
PLUGIN_COMMAND_KEYS = frozenset({"description", "argument-hint", "allowed-tools",
                                 "disable-model-invocation"})
# The entries of a plugin Claude Code reads that Haskap makes itself (pack_plugins): its
# skills (the pack's offered skills), its manifest (its name) and its hooks (each command
# checked first).
_MADE = ("skills", ".claude-plugin", "hooks")


# One Claude Code plugin of a pack of several (manifest pack.plugins), as Haskap offers it.
@dataclass(frozen=True)
class PackPlugin:
    name: str                               # its name, from its .claude-plugin/plugin.json
    root: Path                              # its folder in the pinned source, resolved
    parts: tuple[tuple[str, Path], ...]     # every other entry at its root, by name
    hooks: Path | None                      # its hooks folder (holding hooks.json), if any
    agents: Path | None                     # its agents folder, if any
    commands: Path | None                   # its slash commands folder, if any
    workflows: Path | None                  # its Workflow scripts folder, if any


# Returns: The plugins of pack ``pack`` (manifest pack.plugins), each read from its folder in
#   the pinned source: its name from its .claude-plugin/plugin.json, and every entry at its
#   root but those Haskap makes (_MADE), links resolved; () for a pack without them.
# Errors: ValueError for a folder that is missing or leads out of its source, a plugin
#   manifest that cannot be read or names it oddly, two plugins of one name, or an entry
#   leading out of its plugin.
def pack_plugins(pack: registry.Entry) -> tuple[PackPlugin, ...]:
    import json

    m = pack.manifest
    if m.pack is None or not m.pack.plugins or pack.source_dir is None:
        return ()
    src = pack.source_dir.resolve()
    out: list[PackPlugin] = []
    for rel in m.pack.plugins:
        root = (src / rel).resolve()
        if src not in root.parents or not root.is_dir():
            raise ValueError(f"{m.name}: plugin folder {rel} is not a folder of its source")
        try:
            name = json.loads((root / ".claude-plugin" / "plugin.json").read_text(
                encoding="utf-8"))["name"]
        except (OSError, ValueError, KeyError, TypeError):
            raise ValueError(f"{m.name}: {rel}/.claude-plugin/plugin.json cannot be read") \
                from None
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name):
            raise ValueError(f"{m.name}: plugin {rel} is named {name!r}, not a plain name")
        parts = []
        for entry in sorted(root.iterdir()):
            if entry.name in _MADE:
                continue
            real = entry.resolve()
            if root not in real.parents:
                raise ValueError(f"{m.name}: {rel}/{entry.name} leads out of its plugin")
            parts.append((entry.name, real))
        hooks = (root / "hooks").resolve() if (root / "hooks").is_dir() else None
        if hooks is not None and (root not in hooks.parents
                                  or not (hooks / "hooks.json").is_file()):
            raise ValueError(f"{m.name}: plugin {name}'s hooks folder has no hooks.json")
        named = dict(parts)
        out.append(PackPlugin(name=name, root=root, parts=tuple(parts), hooks=hooks,
                              agents=_folder(named.get("agents")),
                              commands=_folder(named.get("commands")),
                              workflows=_folder(named.get("workflows"))))
    names = [p.name for p in out]
    if len(set(names)) != len(names):
        raise ValueError(f"{m.name}: two of its plugins have one name")
    return tuple(out)


# Returns: The sub-agents (and slash commands) Codex and OpenCode are given for ``pack``: its
#   plugins (pack_plugins), or its one plugin's agents when they are given everywhere
#   (manifest pack.plugin everywhere), named by the pack; () for any other pack.
# Errors: ValueError as pack_plugins and plugin_parts.
def role_sets(pack: registry.Entry) -> tuple[PackPlugin, ...]:
    got = pack_plugins(pack)
    m = pack.manifest
    p = m.pack.plugin if m.pack is not None else None
    if got or p is None or not p.everywhere or pack.source_dir is None:
        return got
    agents = dict(plugin_parts(pack)).get("agents")
    return (PackPlugin(name=m.id, root=pack.source_dir.resolve(), parts=(), hooks=None,
                       agents=agents, commands=None, workflows=None),)


# Returns: Whether some skill of ``skills`` ((name, folder) pairs) names ``key`` in its front
#   matter, with ``word`` in its value when one is given.
def skills_name(skills: tuple[tuple[str, Path], ...], key: str, word: str = "") -> bool:
    for _name, folder in skills:
        v = frontmatter(Path(folder) / "SKILL.md").get(key)
        if v and (not word or word in str(v)):
            return True
    return False


def _folder(p: Path | None) -> Path | None:
    return p if p is not None and p.is_dir() else None


# Returns: ({plugin name: its skills of ``skills`` ((name, folder) pairs, RunContext.skills)},
#   the skills in none of ``plugins``).
def skills_by_plugin(plugins: tuple[PackPlugin, ...],
                     skills: tuple[tuple[str, Path], ...]) -> tuple[dict, tuple]:
    by: dict[str, list] = {p.name: [] for p in plugins}
    rest = []
    for name, folder in skills:
        real = Path(folder).resolve()
        owner = next((p for p in plugins if p.root in real.parents), None)
        (by[owner.name] if owner is not None else rest).append((name, folder))
    return {k: tuple(v) for k, v in by.items()}, tuple(rest)


# Returns: A line for everything in pack ``pack``'s plugins (pack.plugins) that does not hold
#   up: each one's agents (_agent_problems; any model one names is the run's), its slash
#   commands (Markdown with only PLUGIN_COMMAND_KEYS in their front matter), its hooks
#   (_hook_problems, prompt hooks on Stop and SubagentStop allowed) and its Workflow scripts
#   (JavaScript files).
def pack_plugin_problems(pack: registry.Entry) -> list[str]:
    try:
        plugins = pack_plugins(pack)
    except ValueError as exc:
        return [str(exc)]
    out: list[str] = []
    for p in plugins:
        if p.agents is not None:
            out += _agent_problems(p.agents, f"{p.name} agent", any_model=True)
        if p.commands is not None:
            for f in sorted(p.commands.iterdir()):
                if f.suffix != ".md" or not f.is_file() or f.is_symlink():
                    out.append(f"{p.name} command {f.name}: not a Markdown file")
                    continue
                extra = sorted(set(frontmatter(f)) - PLUGIN_COMMAND_KEYS)
                if extra:
                    out.append(f"{p.name} command {f.name}: its front matter sets {extra}")
        if p.hooks is not None:
            out += _hook_problems(p.hooks, {**dict(p.parts), "hooks": p.hooks},
                                  f"{p.name}'s", prompts=True)
        if p.workflows is not None:
            bad = [f.name for f in p.workflows.iterdir()
                   if f.suffix != ".js" or not f.is_file() or f.is_symlink()]
            if bad:
                out.append(f"{p.name}'s workflows folder holds {sorted(bad)}, not scripts")
    return out


# Returns: The hooks.json pack plugin ``p``'s hooks are given by: its own, every command
#   hook's command run through Haskap's check first (adapters/_shared/injail/hook_check.py in
#   ``shared``, the injail folder, which asks the run's risk service about the command as it
#   will run, then runs it unchanged with what Claude Code gives it); None for a plugin
#   without hooks.
def checked_hooks(p: PackPlugin, shared: Path) -> dict | None:
    return None if p.hooks is None else checked_hooks_of(p.hooks, shared)


# Returns: The hooks.json of hooks folder ``hooks`` (a pack plugin's, or a pack's own plugin's:
#   pack.plugin) with every command hook's command run through Haskap's check first
#   (checked_hooks).
def checked_hooks_of(hooks: Path, shared: Path, doc: dict | None = None) -> dict:
    import copy
    import json
    import shlex

    doc = (copy.deepcopy(doc) if doc is not None
           else json.loads((hooks / "hooks.json").read_text(encoding="utf-8")))
    check = f"/usr/bin/python3 -I {shared / 'hook_check.py'} {shared} --"
    for groups in doc.get("hooks", {}).values():
        for group in groups if isinstance(groups, list) else []:
            for h in group.get("hooks", []) if isinstance(group, dict) else []:
                if isinstance(h, dict) and h.get("type") == "command":
                    h["command"] = f"{check} {shlex.quote(str(h['command']))}"
    return doc


# Returns: The Markdown body of ``path`` after its front matter ("" when unreadable).
def body(path: Path) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4:].lstrip("\n")
    return text


# The folder inside a host's jail holding one link per tool a pack gives it (each named by
# its command, leading to the program in the pack's installation), first on the host's PATH.
TOOLS_INSIDE = "/run/haskap-pack-tools"
# Where a pack whose scripts start the pinned Codex (pack.clients "codex") finds its read-only
# placeholder home in its host's jail: CODEX_HOME for its scripts, holding only a placeholder
# sign-in (adapters/_shared/injail/nested_codex.placeholder_auth), so a script that checks how
# Codex is signed in before it runs it (`codex login status`, an auth.json there) sees the
# run's way to OpenAI's models.
NESTED_CODEX_HOME = "/run/haskap-nested-codex"


# Returns: (the pack's installation, each tool it gives its host as (command name, program
#   in that installation, links resolved)); (None, ()) for a pack without tools or a Python
#   environment of its own (pack.python: its installation, and no tools).
# Errors: ValueError when its installation is not the pinned one, or a tool is not a file
#   inside it.
def tools(pack: registry.Entry) -> tuple[Path | None, tuple[tuple[str, Path], ...]]:
    m = pack.manifest
    if m.pack is None or not (m.pack.tools or m.pack.platform_tools or m.pack.python
                              or (m.pack.workdir and m.pack.workdir.links)):
        return None, ()
    from harness.entries import install

    found = install.installed(pack)
    if found is None:
        raise ValueError(f"{m.name}'s tools are not installed as pinned (harness entries "
                         f"install {pack.id})")
    root = found.resolve()
    out = []
    # Its tools everywhere, and those of this platform alone (pack.platform_tools).
    here = {**m.pack.tools, **m.pack.platform_tools.get(install.platform_key(), {})}
    for name, rel in sorted(here.items()):
        real = (root / rel).resolve()
        if root not in real.parents or not real.is_file():
            raise ValueError(f"{m.name}: tool {name} ({rel}) is not a program in its "
                             "installation")
        out.append((name, real))
    if m.pack.python and not (root / m.pack.python / "bin" / "python3").exists():
        raise ValueError(f"{m.name}: its Python environment ({m.pack.python}) is not in its "
                         "installation")
    return root, tuple(out)


# The container tool every link of a pack's container tools leads to (manifest
# pack.container_tools), read-only in its host's jail: it asks Haskap's container engine to run
# the program on its pinned image (harness.entries.broker).
CONTAINER_TOOL = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" \
    / "container_tool.py"


# Returns: What ``pack``'s host's container tool is told of each of its container tools, by
#   command name: {"image": ref, "argv": [...], "env": {...}} ({} for a pack without any).
def container_tools(pack: registry.Entry) -> dict[str, dict]:
    m = pack.manifest
    if m.pack is None:
        return {}
    return {name: {"image": t.image, "argv": list(t.argv), "env": dict(t.env)}
            for name, t in sorted(m.pack.container_tools.items())}


# Returns: The read-only folders of ``pack``'s installation its containers are given, by image
#   ref, each (folder, path inside the container, read-only) ({} for a pack without any).
# Errors: ValueError when it is not installed as pinned, or a folder is not in its
#   installation.
def container_mounts(pack: registry.Entry) -> dict[str, list[tuple[Path, str, bool]]]:
    m = pack.manifest
    if m.pack is None or not any(t.mounts for t in m.pack.container_tools.values()):
        return {}
    from harness.entries import install

    found = install.installed(pack)
    if found is None:
        raise ValueError(f"{m.name} is not installed as pinned (harness entries install "
                         f"{pack.id})")
    root = found.resolve()
    out: dict[str, list[tuple[Path, str, bool]]] = {}
    for _name, t in sorted(m.pack.container_tools.items()):
        for inside, rel in sorted(t.mounts.items()):
            real = (root / rel).resolve()
            if root not in real.parents or not real.is_dir():
                raise ValueError(f"{m.name}: {rel} is not a folder of its installation")
            got = out.setdefault(t.image, [])
            if (real, inside, True) not in got:
                got.append((real, inside, True))
    return out


# Returns: The folder ``pack``'s host finds first on its PATH for its Python environment
#   (pack.python: <its installation>/<pack.python>/bin), or None for a pack without one.
def python_bin(pack: registry.Entry, root: Path | None) -> str | None:
    m = pack.manifest
    if m.pack is None or not m.pack.python or root is None:
        return None
    return str(Path(root).resolve() / m.pack.python / "bin")


# Makes ``pack``'s working copy (manifest pack.workdir) in ``scratch``: its pinned source,
# checked unchanged, copied anew (links kept as links), an empty folder at each place its
# installed packages are bound to, each named adapter file put over the copy's own.
# Returns: The copy's folder, or None for a pack without one.
# Errors: ValueError when its source changed, or a link's target is not in its installation.
def prepare_workdir(pack: registry.Entry, scratch: Path) -> Path | None:
    import shutil

    m = pack.manifest
    w = m.pack.workdir if m.pack is not None else None
    if w is None:
        return None
    if pack.source_dir is None or pack.source_refusal():
        raise ValueError(f"{m.name}'s pinned source is not as imported")
    dest = Path(scratch) / w.name
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(pack.source_dir, dest, symlinks=True,
                    ignore=shutil.ignore_patterns(".haskap-upstream.json"))
    if w.links:
        # Each is an empty folder here, where the broker binds the installed packages
        # read-only (broker._workdir_mounts): a link out of the copy would be refused when a
        # machine's run is brought back.
        root, _found = tools(pack)
        for where, rel in sorted(w.links.items()):
            target = (Path(root) / rel).resolve()
            if root not in target.parents or not target.is_dir():
                raise ValueError(f"{m.name}: {rel} is not in its installation")
            place = dest / where
            if place.is_symlink() or place.is_file():
                place.unlink()
            elif place.is_dir():
                shutil.rmtree(place)
            place.mkdir(parents=True)
    for where, rel in sorted(w.files.items()):
        shutil.copyfile(pack.adapter_dir / rel, dest / where)
    return dest


# The marker in a pack's checkout (pack.checkout) of the installation it was copied from.
CHECKOUT_MARK = ".haskap-checkout"


# Returns: The folder of ``pack``'s checkout (manifest pack.checkout) in Haskap's data, kept
#   across its runs, or None for a pack without one.
def checkout_dir(pack: registry.Entry) -> Path | None:
    m = pack.manifest
    c = m.pack.checkout if m.pack is not None else None
    if c is None:
        return None
    from harness import paths

    return paths.data_dir() / "pack-checkouts" / pack.id / c.name


# Returns: The folder ``pack``'s checkout (manifest pack.checkout) is copied from: its
#   ``source`` in its installation, or with ``optional`` in that optional data set's folder;
#   None for a pack without one, a source not here (this platform's downloads lack it) or a set
#   not fetched (the person has not said yes to it).
# Errors: ValueError when it is not installed as pinned, or its source is outside its folder.
def checkout_source(pack: registry.Entry) -> Path | None:
    from harness.entries import install

    c = pack.manifest.pack.checkout if pack.manifest.pack is not None else None
    if c is None:
        return None
    root = install.installed(pack)
    if root is None:
        raise ValueError(f"{pack.manifest.name} is not installed as pinned")
    if c.optional:
        root = install.optional_ready(pack, c.optional)
        if root is None:
            return None
    root = root.resolve()
    src = (root / c.source).resolve()
    if root not in src.parents:
        raise ValueError(f"{pack.manifest.name}: {c.source} is not in its installation")
    return src if src.is_dir() else None


# Makes or refreshes ``pack``'s checkout (manifest pack.checkout): a copy of its
# ``source`` folder (checkout_source), copied again over what is there only when that folder
# changed (its marker; what a tool or the host wrote stays), an empty folder at each of its
# links (bound read-only by the broker where the installation has that folder); with ``hub``,
# a Hugging Face Hub cache of its optional data sets that are Hub snapshots and are here:
# models--<org>--<name>/refs/main (refs/<hub_ref>) and snapshots/<commit>/<file>, each file a
# link to the set's own (bound read-only at its own path), made anew each time; and with
# ``data``, each set
# named there that is here laid out at its folder in the copy the same way (<folder>/<to> a link
# to the set's file or folder, over the copy's own file there), the links of one that is not
# here removed.
# Returns: The checkout's folder, or None for a pack without one or without its source
#   (checkout_source).
# Errors: ValueError when it is not installed as pinned, or its source is outside it.
def prepare_checkout(pack: registry.Entry) -> Path | None:
    import shutil

    from harness.entries import install

    dest = checkout_dir(pack)
    if dest is None:
        return None
    c = pack.manifest.pack.checkout
    src = checkout_source(pack)
    if src is None:
        return None
    sets = pack.manifest.install.optional_data
    data_links = [dest / where / f.to for where, name in sorted(c.data.items())
                  for f in sets[name].files]
    mark = dest / CHECKOUT_MARK
    pin = f"{src}\n"
    if not mark.is_file() or mark.is_symlink() or mark.read_text(encoding="utf-8") != pin:
        dest.mkdir(parents=True, exist_ok=True)
        for place in (*(dest / where for where in c.links), *data_links):
            # A folder bound over, or a link to a set's file, is never copied into.
            if place.is_symlink() or place.is_file():
                place.unlink()
        shutil.copytree(src, dest, symlinks=True, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(*(Path(w).name for w in c.links)))
        for f in dest.rglob("*"):
            # The installation's files are read-only; the copy's are the checkout's own.
            if not f.is_symlink():
                f.chmod(f.stat().st_mode | 0o200)
        mark.write_text(pin, encoding="utf-8")
    for where in c.links:
        place = dest / where
        if place.is_symlink() or place.is_file():
            place.unlink()
        place.mkdir(parents=True, exist_ok=True)
    if c.hub:
        hub = dest / c.hub
        shutil.rmtree(hub, ignore_errors=True)
        hub.mkdir(parents=True)
        for name, d in sorted(pack.manifest.install.optional_data.items()):
            ready = install.optional_ready(pack, name) if d.hub else None
            if ready is None:
                continue
            repo, _, commit = d.hub.partition("@")
            top = hub / ("models--" + repo.replace("/", "--"))
            (top / "refs").mkdir(parents=True, exist_ok=True)
            # refs/main, or the tag its tool loads it by (hub_ref), as the Hub's download of
            # that revision leaves it.
            (top / "refs" / d.hub_ref).write_text(commit, encoding="utf-8")
            for f in d.files:
                link = top / "snapshots" / commit / f.to
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to((ready / f.to).resolve())
    for where, name in sorted(c.data.items()):
        # Each set laid out where its setup downloads it, made anew: its links, over the
        # copy's own file at the same place (as the download replaces it).
        ready = install.optional_ready(pack, name)
        for f in sets[name].files:
            link = dest / where / f.to
            if link.is_symlink() or link.is_file():
                link.unlink()
            if ready is None:
                continue
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to((ready / f.to).resolve())
    return dest


# Returns: The text of ``pack``'s brief (manifest pack.brief, a file in its adapter folder;
#   entry point ``point``'s own brief instead, when it names one) with "{outputs}" made ``outputs_dir``, "{workdir}" its working copy (``workdir``,
#   prepare_workdir), "{install}" its installation, "{source}" its
#   pinned source (bound read-only into its host's jail by the broker, so the host runs the
#   pack's own programs, unmodified), "{<id>}" the installation of a vendor program it needs
#   (pack.requires) and "{entry_point}" the id of the entry point it runs
#   as (one brief for a pack whose entry points each start a different skill of it); "" for
#   a pack without one.
# Errors: ValueError when the brief names its installation and the pack is not installed.
def brief(pack: registry.Entry, outputs_dir: Path, workdir: Path | None = None,
          point=None) -> str:
    m = pack.manifest
    name = (getattr(point, "brief", "") or (m.pack.brief if m.pack is not None else ""))
    if m.pack is None or not name:
        return ""
    text = (pack.adapter_dir / name).read_text(encoding="utf-8")
    if text.startswith("<!--"):
        # Its file's own header comment is for maintainers, not the host.
        text = text.split("-->", 1)[-1]
    if "{install}" in text:
        root, _found = tools(pack)
        text = text.replace("{install}", str(root))
    from harness.entries import install

    for need in install.requirements(pack):
        # A vendor program it needs (pack.requires): where it is installed.
        if "{" + need.id + "}" in text:
            here = install.own_installed(need)
            if here is None:
                raise ValueError(f"{need.manifest.name} is not installed as pinned (harness "
                                 f"entries install {pack.id})")
            text = text.replace("{" + need.id + "}", str(here.resolve()))
    text = text.replace("{source}", str(pack.source_dir))
    text = text.replace("{entry_point}", str(getattr(point, "id", "") or ""))
    if workdir is not None:
        text = text.replace("{workdir}", str(workdir))
    return text.replace("{outputs}", str(outputs_dir)).strip() + "\n"


# Returns: The MCP servers ``pack`` gives its host, by name, each as {"command", "args",
#   "env", "tools", "code_tools"} with its folders filled in ("{install}", "{source}",
#   "{adapter}"); {} for a pack without any. Each code tool maps to the argument holding its
#   code (Python), or to {"arg", "language"} for code in another language (GDScript), as the
#   shared pre-tool hook (adapters/_shared/injail/pretooluse_hook.py) reads it. What of a
#   server needs one of the pack's accounts (its by_account) is in it only when the person
#   connected that account: those tools added, those variables of its env left out. A server
#   whose tool waits for the person (its asks) has the run's ask socket in its env and
#   "tool_timeout_s" too.
# Errors: ValueError when its installation is not the pinned one, or a server's program is
#   not in it.
def mcp_servers(pack: registry.Entry) -> dict[str, dict]:
    m = pack.manifest
    if m.pack is None:
        return {}
    out = stack_mcp_server(pack)
    if not m.pack.mcp:
        return out
    from harness.entries import install

    found = install.installed(pack)
    if found is None:
        raise ValueError(f"{m.name}'s MCP server is not installed as pinned (harness entries "
                         f"install {pack.id})")
    places = {"{install}": str(found), "{source}": str(pack.source_dir),
              "{adapter}": str(pack.adapter_dir)}

    def fill(text: str) -> str:
        for token, value in places.items():
            text = text.replace(token, value)
        return text

    # The accounts the person connected, for what of a server needs one (its by_account).
    connected: set[str] = set()
    if any(s.by_account for s in m.pack.mcp.values()):
        from harness.entries import accounts

        saved = accounts.env_for(m)
        connected = {a for a in m.accounts if (acc := accounts.ACCOUNTS.get(a)) is not None
                     and all(saved.get(f.env) for f in acc.fields if f.required)}
    for name, server in sorted(m.pack.mcp.items()):
        command = Path(found) / server.command
        if not command.exists():
            raise ValueError(f"{m.name}: MCP server {name}'s {server.command} is not in its "
                             "installation")
        mine = [a for n, a in sorted(server.by_account.items()) if n in connected]
        unset = {v for a in mine for v in a.unset}
        out[name] = {"command": str(command), "args": [fill(a) for a in server.args],
                     "env": {k: fill(v) for k, v in server.env.items() if k not in unset},
                     "tools": [*server.tools, *(t for a in mine for t in a.tools)],
                     "code_tools": {t: arg if server.code_language == "python"
                                    else {"arg": arg, "language": server.code_language}
                                    for t, arg in server.code_tools.items()}}
        if server.asks:
            # A tool of it waits for the person's answer to its sender's question
            # (harness.entries.senders): the run's ask socket, and as long as a question waits.
            from adapters._shared import ask_tool
            from harness.entries import ask_person

            out[name]["env"][ask_person.SOCKET_ENV] = ask_person.SOCKET_INSIDE
            out[name]["tool_timeout_s"] = ask_tool.tool_timeout_s()
    return out


# Returns: {name: {"url", "host", "header", "scheme", "token_env"}} for each of ``pack``'s remote
#   MCP servers (manifest pack.remote_mcp) whose account the person connected (its token, and
#   its address when the account holds it, saved), {} for a pack with none connected. The
#   token itself is never in what this returns: the host reads it from its environment
#   (``token_env``), where the broker puts the pack's connected accounts.
# Errors: ValueError for a connected account whose saved address is not an https:// URL.
def remote_mcp_servers(pack: registry.Entry) -> dict[str, dict]:
    m = pack.manifest
    if m.pack is None or not m.pack.remote_mcp:
        return {}
    from urllib.parse import urlsplit

    from harness.entries import accounts

    saved = accounts.env_for(m)
    out: dict[str, dict] = {}
    for name, r in sorted(m.pack.remote_mcp.items()):
        token = bool(saved.get(r.token_env))
        if not token and not r.token_optional:
            continue
        url = r.url or saved.get(r.url_env, "")
        if not url:
            continue
        parts = urlsplit(url.strip())
        if parts.scheme != "https" or not parts.hostname or parts.port not in (None, 443):
            raise ValueError(f"{m.name}: the address saved for its {name} connector is not an "
                             "https:// address on port 443; connect it again on its page")
        # ("token_env" "" when no account is connected and the server takes none: no header.
        # With Basic credentials the variable holds the whole header value, so no scheme.)
        if r.basic_user_env:
            from harness.entries.manifest import basic_auth_env

            if not saved.get(basic_auth_env(r.token_env)):
                continue
            out[name] = {"url": url.strip(), "host": parts.hostname.lower(),
                         "header": r.header, "scheme": "",
                         "token_env": basic_auth_env(r.token_env)}
            continue
        out[name] = {"url": url.strip(), "host": parts.hostname.lower(), "header": r.header,
                     "scheme": r.scheme, "token_env": r.token_env if token else ""}
    return out


# The bridge a pack's host runs as the MCP server of the pack's service stack
# (adapters/_shared/injail/stack_mcp_bridge.py), and where it finds Haskap's gate in the jail
# (harness.entries.broker binds the gate's socket there; harness.entries.stack_gate).
STACK_BRIDGE = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" \
    / "stack_mcp_bridge.py"
STACK_MCP_INSIDE = "/run/haskap-stack-mcp.sock"


# Returns: {name: {"command", "args", "env", "tools", "code_tools"}} for the MCP server of
#   ``pack``'s service stack (sandbox.stack.mcp), {} for a pack without one. Its code tools
#   are checked by Haskap's gate outside the host's jail (harness.entries.stack_gate), not
#   by the host's hook, so the host is told of none.
def stack_mcp_server(pack: registry.Entry) -> dict[str, dict]:
    stack = pack.manifest.sandbox.stack
    if stack is None or stack.mcp is None:
        return {}
    return {stack.mcp.name: {
        "command": "/usr/bin/python3", "args": ["-I", str(STACK_BRIDGE)],
        "env": {"HASKAP_STACK_MCP_SOCKET": STACK_MCP_INSIDE,
                "HASKAP_STACK_MCP_PATH": stack.mcp.path},
        "tools": list(stack.mcp.tools), "code_tools": {}}}
