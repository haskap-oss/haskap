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
# roles and on OpenCode as agents, with its commands. A plugin's parts are read as Claude Code
# reads them: its commands at any depth of commands/ (plugin_commands), an agent whose front
# matter does not parse (frontmatter_read), a skill named oddly offered under its folder's
# name (folder_named).
# A skill whose SKILL.md has no front matter naming and describing it (Scientific Writer's
# scholar-evaluation) is offered all the same: Haskap derives its name and description from its
# first heading and paragraph and gives the host its own copy of the folder with that front
# matter first (derived_skill, under Haskap's cache), the pinned source left as it is.

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from harness.entries import registry
from harness.entries.manifest import PACK_PERSON, EntryManifest
from harness.runtime import file_lock, once


# Returns: Skill pack ``entry`` as its host's run has it: without the accounts it declares when they
#   are for its own entry points alone (pack.host_accounts false).
def for_host(entry: registry.Entry) -> registry.Entry:
    import dataclasses

    p = entry.manifest.pack
    if p is None or p.host_accounts or not entry.manifest.accounts:
        return entry
    return dataclasses.replace(entry, manifest=entry.manifest.model_copy(update={"accounts": ()}))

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
    return _joined(m, connection, compute, base, lambda h: once.about(
        _support().adapter_refusal, h.manifest, connection, compute))


# Returns: What this computer (or the machines added to it) lacks for every host of ``m`` that
#   supports ``connection`` and ``compute`` ("" when one of them can run there now).
def here_refusal(m: EntryManifest, connection: str, compute: str = "local",
                 base: Path | None = None) -> str:
    try:
        found = [h for h in once.about(hosts, m, base)
                 if not once.about(_support().adapter_refusal, h.manifest, connection, compute)]
    except ValueError as exc:
        return str(exc)
    if not found:
        return ""
    reasons = []
    for h in found:
        why = once.about(_support().here_refusal, h.manifest, connection, compute)
        if not why:
            return ""
        reasons.append(why)
    return _runs_on(m, found, reasons)


def _support():
    from harness.entries import support

    return support


# Returns: "" when ``why`` of one of ``m``'s hosts is "", else every host's reason joined.
def _joined(m: EntryManifest, connection: str, compute: str, base: Path | None, why) -> str:
    try:
        found = once.about(hosts, m, base)
    except ValueError as exc:
        return str(exc)
    reasons = []
    for h in found:
        got = why(h)
        if not got:
            return ""
        reasons.append(got)
    return _runs_on(m, found, reasons)


# Returns: "<pack> runs on <host> or <host>: <reason>; <reason>", its English keeping its saying
#   (harness.runtime.language.kept), each host's reason a part of it (said in the person's
#   language too when kept with its saying).
def _runs_on(m: EntryManifest, found, reasons) -> str:
    from harness.runtime.language import kept
    from harness.ui.words import saying

    # (Two or three, the most a pack has, are one saying each: a saying is said at most five
    # parts deep, and a host's reason may have parts of its own.)
    names = [h.manifest.name for h in found]
    if len(names) == 2:
        hosts_said = saying("{a} or {b}", a=names[0], b=names[1])
    elif len(names) == 3:
        hosts_said = saying("{a} or {b} or {c}", a=names[0], b=names[1], c=names[2])
    else:
        hosts_said = " or ".join(names)
    if len(reasons) == 3:
        why = saying("{a}; {b}; {c}", a=reasons[0], b=reasons[1], c=reasons[2])
    else:
        why = reasons[0] if reasons else ""
        for r in reasons[1:]:
            why = saying("{a}; {b}", a=why, b=r)
    return kept(saying("{name} runs on {hosts}: {why}", name=m.name, hosts=hosts_said, why=why))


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
#   skills_source) for its own; its non-free part's (PackSkill.part) for one of a part's; for one of a companion's (PackSkill.source), that entry's
#   source where the companion is installed here (its licence accepted, if it asks for one)
#   and its source is as pinned, so its programs are given with it (harness.entries.broker,
#   _companions); else None, and it is not offered in this run.
def skill_root(pack: registry.Entry, s, own: Path | None) -> Path | None:
    if getattr(s, "part", ""):
        # A skill of one of its non-free parts: that part's own pinned copy (manifest
        # NonFreePart), fetched like the entry's own when missing (skills).
        return pack.part_dir(s.part)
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


# Returns: The platform the skills of ``m``'s pack run on here: this computer's, or its Linux
#   VM's where ``m`` runs there (vm_session.run_platform) or has no build for this computer.
def _skill_platform(m: EntryManifest) -> str:
    from harness.entries import install
    from harness.machines import local_vm, vm_session

    if install.platform_key() not in m.platforms:
        return local_vm.guest_platform()
    return vm_session.run_platform(m)


# Returns: Whether pack skill ``s`` of ``m`` is offered on this computer: one that names no
#   platforms (PackSkill.platforms) everywhere its entry runs, one that does only on those.
def offered_here(m: EntryManifest, s) -> bool:
    return not getattr(s, "platforms", ()) or _skill_platform(m) in s.platforms


# Returns: ``m``'s pack skills offered on some platforms only, grouped by those platforms, for its
#   page: [{"platforms": [...], "skills": [names, in its order], "here": whether they are
#   offered on this computer}]; [] for a pack whose skills all run everywhere it does.
def platform_skills(m: EntryManifest) -> list[dict]:
    groups: dict[tuple[str, ...], list[str]] = {}
    for s in m.pack.skills if m.pack is not None else ():
        if getattr(s, "platforms", ()):
            groups.setdefault(tuple(s.platforms), []).append(s.name)
    return [{"platforms": list(p), "skills": names,
             "here": _skill_platform(m) in p} for p, names in groups.items()]


# A pack's pinned source that is not on this computer (its record alone: a new installation, an
#   update that replaced the code copy holding it, or the folder cleared) is fetched now, the way
#   an install fetches it (upstream.restore_from: the pinned commit, kept only when its tree hash
#   is the pinned one), so an installed pack never fails a run for a source it can fetch.
# Errors: ValueError naming the pack and why, when it is missing and cannot be fetched.
def _fetch_if_missing(name: str, root: Path) -> None:
    from harness.entries import upstream

    if not upstream.missing_source(root):
        return
    try:
        upstream.restore_from(root)
    except Exception as exc:  # said plainly, never a silent fallback
        raise ValueError(f"{name}: its pinned source is not on this computer and could not be "
                         f"fetched ({str(exc)[:300]}); connect to the internet and try again"
                         ) from exc


# Returns: Each skill ``pack`` offers as (its name, its folder in the pinned source, links
#   resolved), in the manifest's order.
# Errors: ValueError for a folder that is missing, has no SKILL.md, or leads out of the
#   pack's source; for a pinned source missing here that cannot be fetched (_fetch_if_missing).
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
        if not offered_here(m, s):
            # Its packages or programs are published or built for other platforms alone.
            continue
        root = skill_root(pack, s, source)
        if root is None:
            continue
        _fetch_if_missing(m.name, root)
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
# The form of those copies, part of each one's name (derived_skill): "l", links kept as links.
DERIVED_FORM = "l"


# Raises ValueError (``what`` first) for a link anywhere in ``folder`` (none followed on the
# way) that is absolute or, resolved, is not inside ``folder``.
def _links_inside(folder: Path, what: str) -> None:
    import os

    top = os.path.realpath(folder)
    for here, dirs, files in os.walk(top, followlinks=False):
        for n in (*dirs, *files):
            p = os.path.join(here, n)
            if not os.path.islink(p):
                continue
            to = os.readlink(p)
            real = os.path.realpath(p)
            if os.path.isabs(to) or os.path.commonpath([top, real]) != top:
                rel = os.path.relpath(p, top)
                raise ValueError(f"{what}: {rel} is a link out of its folder ({to})")


# shutil.copytree ignore: leaves out what is neither a file, a folder nor a link (a pipe, a
# socket, a device), none followed.
def _not_plain_or_link(folder: str, names: list[str]) -> list[str]:
    import os
    import stat

    out = []
    for n in names:
        try:
            mode = os.lstat(os.path.join(folder, n)).st_mode
        except OSError:
            out.append(n)
            continue
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            out.append(n)
    return out


# Returns: For skill ``name`` of ``pack`` at ``folder``, whose SKILL.md has no front matter
#   naming and describing it, Haskap's copy of the folder with that front matter put first
#   in its SKILL.md (given_frontmatter), the rest of the text and every other file as pinned:
#   made once under the cache (by the pack's pin and the SKILL.md's sha256, so a new pin or
#   text makes a new copy), never written into the pinned source. None for a skill with its
#   own front matter, or one nothing can be derived for (``problems`` says so).
#   The copy is made on the host, unjailed, and given to the jail, so no link in the folder is
#   followed: each is copied as a link, and anything but a file, folder or link left out.
# Errors: ValueError for a link in the folder that is absolute or leads out of it (a pinned
#   tree may hold one, and following it would copy a host file into the jail's skill).
def derived_skill(pack: registry.Entry, name: str, folder: Path) -> Path | None:
    import hashlib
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
    _links_inside(Path(folder), f"{pack.manifest.name}: skill {name}")
    pin = (pack.manifest.pin or "unpinned")[:12]
    # DERIVED_FORM in the name: a copy made before links were kept as links (which may hold a
    # file a link led to) is never taken for this one.
    where = (cache_dir() / DERIVED_DIR / pack.id / pin
             / f"{name}-{hashlib.sha256(raw).hexdigest()[:12]}-{DERIVED_FORM}")
    target = where / "SKILL.md"
    try:
        if target.is_file() and not target.is_symlink() \
                and target.read_text(encoding="utf-8") == body:
            return where.resolve()
    except OSError:
        pass
    where.parent.mkdir(parents=True, exist_ok=True)
    tmp = where.with_name(f".{where.name}.{secrets.token_hex(4)}.tmp")
    shutil.copytree(folder, tmp, symlinks=True, ignore=_not_plain_or_link)
    # Its own SKILL.md may be a link (inside the folder): the copy's is made anew, not written
    # through it.
    (tmp / "SKILL.md").unlink()
    (tmp / "SKILL.md").write_text(body, encoding="utf-8")
    old = where.with_name(f".{where.name}.{secrets.token_hex(4)}.old")
    if where.exists():
        file_lock.replace(where, old)
    try:
        file_lock.replace(tmp, where)
    except OSError:
        # Another process made it first: its copy is the same.
        file_lock.rmtree(tmp, ignore_errors=True)
    file_lock.rmtree(old, ignore_errors=True)
    return where.resolve()


# Returns: The frontmatter of a SKILL.md (the YAML between its first two "---" lines), {}
#   when it has none or it is not a mapping.
def frontmatter(path: Path) -> dict:
    return frontmatter_read(path)[0]


# Returns: (the frontmatter of the Markdown file at ``path``, as ``frontmatter``; whether it
#   has front matter that reads: a block between its first two "---" lines, at its very
#   start, that is a YAML mapping). False for a file that has none (Sentry's code-simplifier
#   agent, an HTML comment before its block) or whose YAML does not parse (its senpai agent,
#   a description with ": " in it unquoted).
def frontmatter_read(path: Path) -> tuple[dict, bool]:
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    if not text.startswith("---"):
        return {}, False
    head, sep, _rest = text[3:].partition("\n---")
    if not sep:
        return {}, False
    try:
        data = yaml.safe_load(head)
    except yaml.YAMLError:
        return {}, False
    return (data, True) if isinstance(data, dict) else ({}, False)


# Returns: A line for everything in ``pack`` that does not hold up ([] when sound): its
#   hosts listed and host agents, each entry point using an entry point every host has (each of
#   an own client's agent mode that uses one), its controls (an agent mode's pack.controls)
#   delivered exactly as its hosts deliver them, and each skill a SKILL.md whose
#   name is the manifest's and which says when to use it.
def problems(pack: registry.Entry, base: Path | None = None) -> list[str]:
    m = pack.manifest
    out: list[str] = []
    try:
        found = hosts(m, base)
    except ValueError as exc:
        return [str(exc)]
    # Its controls on its hosts: a skill pack's own, an own client's agent mode's (pack.controls).
    ctl = (m.pack.controls if m.pack is not None and m.pack.controls else m.controls)
    for h in found:
        points = {p.id for p in h.manifest.entry_points}
        out += [f"entry point {p.id} uses {p.uses}, which {h.manifest.name} does not have"
                for p in m.entry_points if p.uses and p.uses not in points]
        if h.manifest.controls != ctl:
            out.append(f"its controls are not delivered as {h.manifest.name} delivers them")
        if h.manifest.risk.tier > m.risk.tier:
            out.append(f"its risk tier {m.risk.tier} is below {h.manifest.name}'s "
                       f"({h.manifest.risk.tier})")
    try:
        offered = skills(pack)
    except ValueError as exc:
        return [*out, str(exc)]
    try:
        owners = {n: p.name for p in pack_plugins(pack)
                  for n, _f in skills_by_plugin((p,), offered)[0][p.name]}
    except ValueError:
        owners = {}
    for name, folder in offered:
        fm = frontmatter(folder / "SKILL.md")
        if fm.get("name") != name and not folder_named(fm.get("name"), name, folder) \
                and not qualified(fm.get("name"), name, owners.get(name, "")):
            out.append(f"skill {name}: its SKILL.md is named {fm.get('name')!r}")
        if not str(fm.get("description") or "").strip():
            out.append(f"skill {name}: its SKILL.md does not say when to use it")
    out += plugin_problems(pack)
    try:
        codex_agents(pack)
    except ValueError as exc:
        out.append(str(exc))
    return out


# A skill's name as Claude Code takes it from its SKILL.md: lower-case letters, digits and
# hyphens. A SKILL.md whose name is anything else (Zoom's ui-toolkit, "ui-toolkit/web") is
# loaded all the same, under its folder's name (`claude plugin validate` lists it as
# zoom-plugin:ui-toolkit); Codex and OpenCode list it under its own name as written.
PLAIN_SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


# Returns: Whether skill ``name`` of a manifest is offered under its folder's name as Claude
#   Code names it: its SKILL.md's ``given`` name is not a plain skill name (PLAIN_SKILL_NAME)
#   and ``name`` is the name of ``folder``, the skill's folder (linked to its host under that
#   name, unmodified).
def folder_named(given, name: str, folder: Path) -> bool:
    return isinstance(given, str) and bool(given.strip()) \
        and not PLAIN_SKILL_NAME.fullmatch(given) and Path(folder).name == name


# Returns: Whether skill ``name`` of a pack of several plugins (pack.plugins) is listed under
#   its plugin's name: its SKILL.md's ``given`` name with ``plugin`` (the plugin it is in, ""
#   for none) and a dash before it ("sales-call-prep" for sales' call-prep). A pack lists each
#   skill once (pack.skills), and two of its plugins may each have a skill of one name, which
#   Claude Code tells apart as "<plugin>:<name>" (Knowledge Work's sales:call-prep and
#   common-room:call-prep); each is linked into its plugin under its own folder's name
#   (adapters/_shared/skills.make_pack_plugins), so its host calls it as its marketplace does.
def qualified(given, name: str, plugin: str) -> bool:
    return bool(plugin) and isinstance(given, str) and name == f"{plugin}-{given}"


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
# What a sub-agent of a plugin of a pack of several plugins (pack.plugins) may have besides: a
# bound on its turns (Knowledge Work's brand-voice plugin's agents), which only ever gives it less.
PACK_PLUGIN_AGENT_KEYS = PLUGIN_AGENT_KEYS | {"maxTurns"}
# How a plugin's hook names a program of its own, as Claude Code fills it in.
_ROOT_PATH = re.compile(r"\$\{CLAUDE_PLUGIN_ROOT(?::-\.)?\}\"?/([^\"'\s;|&<>]+)")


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
        ([("commands", p.commands)] if p.commands else []) + \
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


# Returns: The agent files of ``pack``'s plugin kept outside its agents folder (manifest
#   pack.plugin more_agents), links resolved; () for a pack with none.
# Errors: ValueError for one that is missing, not a Markdown file or leads out of the source.
def more_agents(pack: registry.Entry) -> tuple[Path, ...]:
    m = pack.manifest
    p = m.pack.plugin if m.pack is not None else None
    if p is None or not p.more_agents or pack.source_dir is None:
        return ()
    root = pack.source_dir.resolve()
    out = tuple((root / rel).resolve() for rel in p.more_agents)
    bad = [f.name for f in out if root not in f.parents or not f.is_file() or f.suffix != ".md"]
    if bad:
        raise ValueError(f"{m.name}: plugin agents {bad} are not Markdown files of its source")
    return out


# Returns: The tools ``named`` (an agent's front matter ``tools``: a list, or names split by commas)
#   in Claude Code's own words, for a pack whose agents are written in words of their own
#   (pack.plugin agent_tools): each word it maps is those tools, each "<server>/<tool>" that tool
#   of the pack's MCP server, any other name itself.
def agent_tools(pack: registry.Entry, named) -> list[str]:
    words = named if isinstance(named, list) else str(named or "").split(",")
    of = pack.manifest.pack.plugin.agent_tools
    out: list[str] = []
    for w in (str(w).strip() for w in words):
        server, slash, tool = w.partition("/")
        out += of.get(w) or ([f"mcp__{server}__{tool}"] if slash else [w] if w else [])
    return list(dict.fromkeys(out))


# Returns: Agent file ``f`` of ``pack`` as text with its front matter's tools in Claude Code's
#   words (agent_tools), everything else as it is.
def agent_text(pack: registry.Entry, f: Path) -> str:
    import yaml

    fm = frontmatter(f)
    if fm.get("tools"):
        fm = {**fm, "tools": ", ".join(agent_tools(pack, fm["tools"]))}
    return "---\n" + yaml.safe_dump(fm, sort_keys=False, allow_unicode=True, width=10_000) \
        + "---\n\n" + body(f)


# Returns: A line for each tool an agent of a pack with agent_tools names that is no tool of the
#   pack's MCP server it names.
def _agent_tool_problems(pack: registry.Entry) -> list[str]:
    if not pack.manifest.pack.plugin.agent_tools:
        return []
    has = {f"mcp__{name}__{t}" for name, s in pack.manifest.pack.mcp.items() for t in s.tools}
    out = []
    for f in more_agents(pack):
        lost = [t for t in agent_tools(pack, frontmatter(f).get("tools"))
                if t.startswith("mcp__") and t not in has]
        if lost:
            out.append(f"plugin agent {f.name}: {lost} are no tools of its MCP server")
    return out


# Returns: The shell line command hook ``h`` of a hooks.json runs: its command, or, for one in
#   Claude Code's exec form (a program and its ``args``, each given whole with no shell:
#   code.claude.com/docs/en/hooks), the program and each argument as one word. An argument that
#   names the plugin's folder still does; any other placeholder of it (${tool_input.file_path})
#   is given as written, never put in a line a shell reads: the hook has the same in its JSON
#   on stdin.
def hook_line(h: dict) -> str:
    import shlex

    command, args = str(h.get("command") or ""), h.get("args")
    if not isinstance(args, list):
        return command
    root = "${CLAUDE_PLUGIN_ROOT}"

    def word(text: str) -> str:
        if not text.startswith(root + "/"):
            return shlex.quote(text)
        rest = text[len(root):]
        return f'"{root}{rest}"' if re.fullmatch(r"[A-Za-z0-9_./-]+", rest) \
            else f'"{root}"{shlex.quote(rest)}'

    return " ".join(word(str(a)) for a in (command, *args))


# Returns: ``pack``'s plugin hooks document ({"hooks": {event: [groups]}}): its hooks folder's
#   hooks.json, or, for a pack whose hooks are in a project settings file (pack.plugin
#   hooks_settings), that file's "hooks" with each "$CLAUDE_PROJECT_DIR/<hooks folder>/" (as
#   "$CLAUDE_PROJECT_DIR" or "${CLAUDE_PROJECT_DIR}", or an example's "/ABSOLUTE/PATH/<folder>")
#   made "${CLAUDE_PLUGIN_ROOT}/hooks/"; then its pack.plugin more_hooks.
# Errors: OSError, ValueError when it cannot be read.
def hooks_doc(pack: registry.Entry) -> dict:
    import json

    p = pack.manifest.pack.plugin
    root = pack.source_dir.resolve()
    if not p.hooks_settings:
        return json.loads((root / p.hooks / "hooks.json").read_text(encoding="utf-8"))
    doc = json.loads((root / p.hooks_settings).read_text(encoding="utf-8"))
    folder = p.hooks.strip("/")
    place = re.compile(r"(?:\$\{CLAUDE_PROJECT_DIR\}|\$CLAUDE_PROJECT_DIR|/ABSOLUTE/PATH(?:/[\w.-]+)?)/"
                       + re.escape(folder) + "/")

    def plugin_path(text: str) -> str:
        return place.sub("${CLAUDE_PLUGIN_ROOT}/hooks/", text)

    hooks = doc.get("hooks") if isinstance(doc, dict) else None
    out: dict = {}
    for event, groups in (hooks or {}).items():
        out[event] = [{**g, "hooks": [{**h, "command": plugin_path(str(h.get("command") or ""))}
                                      if isinstance(h, dict) and "command" in h else h
                                      for h in g.get("hooks") or []]}
                      if isinstance(g, dict) else g for g in groups or []]
    for event, scripts in p.more_hooks.items():
        out[event] = [*out.get(event, ()), *({"hooks": [{
            "type": "command", "command": f'bash "${{CLAUDE_PLUGIN_ROOT}}/hooks/{s}"'}]}
            for s in scripts)]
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
    own = parts.get("agents")
    plugin = pack.manifest.pack.plugin if pack.manifest.pack is not None else None
    if own is not None or (plugin is not None and plugin.more_agents):
        every = plugin.everywhere
        out += _agent_problems(own or (), "plugin agent", any_model=every,
                               keys=PROJECT_AGENT_KEYS if every else PLUGIN_AGENT_KEYS)
        try:
            extra = more_agents(pack)
        except ValueError as exc:
            return [*out, str(exc)]
        out += _agent_problems(extra, "plugin agent", any_model=every,
                               keys=PROJECT_AGENT_KEYS if every else PLUGIN_AGENT_KEYS)
        twice = {f.name for f in extra} & {f.name for f in (own.iterdir() if own else ())}
        if twice or len({f.name for f in extra}) != len(extra):
            out.append(f"two of its plugin agents have one file name {sorted(twice)}")
        if own is not None and not any(own.iterdir()):
            out.append("its plugin agents folder is empty")
        out += _agent_tool_problems(pack)
    if "commands" in parts:
        out += _command_problems(parts["commands"], "plugin command")
    if "hooks" in parts:
        try:
            doc = hooks_doc(pack)
        except (OSError, ValueError):
            doc = None
        out += _hook_problems(parts["hooks"], parts, "its", doc=doc)
    return out


# A note about a folder of agents or commands, which is neither (it is left out of what a host is
# given).
READ_ME = "README.md"


# Returns: A line for each agent file in ``folder`` (or of those files) that does not hold up (``said`` names
#   it): a Markdown file with a name and a description and only ``keys``, its model "inherit"
#   if any unless ``any_model`` (a pack of several plugins, or agents given everywhere: every
#   sub-agent runs on the run's model whatever it names, CLAUDE_CODE_SUBAGENT_MODEL).
#   An agent whose front matter does not read (frontmatter_read) is sound as Claude Code reads
#   it, its file given unmodified: Claude Code loads it with every field ignored, named after
#   its file and described as "Agent from <plugin> plugin" (code.claude.com/docs/en/plugins/
#   components, "Frontmatter that doesn't parse"; `claude plugin validate` says the same), so
#   it has its host's tools and the run's model, and nothing more.
def _agent_problems(folder: Path | tuple[Path, ...], said: str, any_model: bool = False,
                    keys: frozenset = PLUGIN_AGENT_KEYS) -> list[str]:
    out: list[str] = []
    for f in sorted(folder.iterdir() if isinstance(folder, Path) else folder):
        if f.name == READ_ME:
            continue
        if f.suffix != ".md" or not f.is_file() or f.is_symlink():
            out.append(f"{said} {f.name}: not a Markdown file")
            continue
        fm, reads = frontmatter_read(f)
        if not reads:
            continue
        extra = sorted(set(fm) - keys)
        if extra:
            out.append(f"{said} {f.name}: its front matter sets {extra}")
        if not fm.get("name") or not str(fm.get("description") or "").strip():
            out.append(f"{said} {f.name}: it has no name or description")
        if not any_model and fm.get("model", "inherit") != "inherit":
            out.append(f"{said} {f.name}: it picks its own model ({fm.get('model')!r})")
    return out


# Returns: A line for each slash command in ``folder`` that does not hold up (``said`` names its
#   plugin): every Markdown file at any depth is one (plugin_commands), its front matter setting
#   only PLUGIN_COMMAND_KEYS, no two of one name; a link anywhere in the folder is refused,
#   never followed.
def _command_problems(folder: Path, said: str) -> list[str]:
    links = sorted(os.path.relpath(os.path.join(here, n), folder)
                   for here, dirs, files in os.walk(folder, followlinks=False)
                   for n in (*dirs, *files) if os.path.islink(os.path.join(here, n)))
    out = [f"{said} {rel}: a link, not a file" for rel in links]
    names: dict[str, str] = {}
    for name, f in plugin_commands(folder):
        rel = str(f.relative_to(folder))
        if name in names:
            out.append(f"{said}s {names[name]} and {rel} are both {name}")
        names[name] = rel
        extra = sorted(set(frontmatter(f)) - PLUGIN_COMMAND_KEYS)
        if extra:
            out.append(f"{said} {rel}: its front matter sets {extra}")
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
                found = _ROOT_PATH.findall(hook_line(h))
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
# The front matter a pack plugin's slash command may have: its name (the last part of its
# command name, as a skill's name is: Claude Code's commands take a skill's front matter), words
# for it, the tools it may use (Claude Code still refuses those Haskap's runner refuses whatever
# a command allows: its own web search and fetch, its question tool) and whether only a person
# may start it, and notes of its author's that Claude Code does not read (wshobson/agents'
# version, tags, tool_access, globs and keywords). A model one names is left out of what a run is
# given (adapters/_shared/skills.make_pack_plugins): it runs on the run's.
PLUGIN_COMMAND_KEYS = frozenset({"name", "description", "argument-hint", "allowed-tools",
                                 "disable-model-invocation", "version", "tags", "tool_access",
                                 "globs", "keywords", "model"})


# Returns: The slash commands of a plugin's commands folder ``folder`` as Claude Code reads
#   that folder (code.claude.com/docs/en/plugins/components, Commands): each Markdown file in
#   it or in a folder of it at any depth, by its command name after the plugin's: its folders
#   and its file's name joined by ":" (commands/spec/create.md is "spec:create"), its front
#   matter's ``name`` replacing the last part where it is a plain name. Anything else in the
#   folder is not a command and is not read (Claude Skills' YAML companion files beside its
#   commands, which its own docs tooling reads). Links are not followed. In name order.
def plugin_commands(folder: Path) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []

    def walk(here: Path, parts: tuple[str, ...]) -> None:
        for f in sorted(here.iterdir()):
            if f.is_symlink() or f.name == READ_ME:
                continue
            if f.is_dir():
                walk(f, (*parts, f.name))
            elif f.is_file() and f.suffix == ".md":
                given = frontmatter(f).get("name")
                last = given if isinstance(given, str) and PLAIN_SKILL_NAME.fullmatch(given) \
                    else f.stem
                out.append((":".join((*parts, last)), f))

    walk(Path(folder), ())
    return sorted(out)


# A task that starts one of a pack's slash commands: "/<plugin>:<command>" or "/<command>", first.
_COMMAND_LINE = re.compile(r"\s*/([a-z0-9][A-Za-z0-9_:.-]*)(?=\s|$)")


# Returns: Task ``text`` for a run of ``pack``: when it begins with one of its plugins' slash
#   commands (role_sets: "/<plugin>:<command>" as Claude Code names it, or "/<command>" when
#   one plugin alone has it), what that command says, as its file has it, with what follows it as
#   its arguments, so a person starts a command by typing it on every host, also one only a person
#   may start (disable-model-invocation); any other task as it is. ${CLAUDE_PLUGIN_ROOT} is the
#   plugin's folder in ``source`` (the pack's pinned source where the run reads it).
def command_task(pack: registry.Entry, text: str, source: str = "") -> str:
    m = _COMMAND_LINE.match(text)
    if m is None:
        return text
    found = [(p, name, f) for p in role_sets(pack) if p.commands is not None
             for name, f in plugin_commands(p.commands)
             if m.group(1) in (f"{p.name}:{name}", name)]
    if len(found) != 1:
        return text
    plugin, name, f = found[0]
    given = text[m.end():].strip()
    root = plugin.root.relative_to(pack.source_dir.resolve()).as_posix()
    here = str(source or Path(pack.source_dir).as_posix()) + ("" if root == "." else f"/{root}")
    said = body(f).replace("${CLAUDE_PLUGIN_ROOT}", here)
    words = given.split()
    filled = re.sub(r"\$ARGUMENTS(?:\[(\d+)\])?", lambda x: given if x.group(1) is None else (
        words[int(x.group(1))] if int(x.group(1)) < len(words) else ""), said)
    if given and "$ARGUMENTS" not in said:
        filled = f"{filled.rstrip()}\n\nARGUMENTS: {given}"
    return (f"The person started this pack's command /{plugin.name}:{name}. Do what it says (a line "
            f"of it that starts with !` is a command to run first, for its output):\n\n"
            f"{filled.strip()}\n")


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
    more_agents: tuple[Path, ...] = ()      # agent files of it kept elsewhere (more_agents)
    hooks_when: tuple[str, ...] = ()        # its hooks run only where one of these files is

    # Its agents' Markdown files, in name order.
    @property
    def agent_files(self) -> list[Path]:
        own = (f for f in (self.agents.glob("*.md") if self.agents is not None else ())
               if f.name != READ_ME)
        return sorted((*own, *self.more_agents), key=lambda f: f.name)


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
        # ("." for a source that is one plugin itself.)
        root = (src / rel).resolve()
        if src not in (root, *root.parents) or not root.is_dir():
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
                              workflows=_folder(named.get("workflows")),
                              hooks_when=m.pack.hooks_when.get(name, ())))
    names = [p.name for p in out]
    if len(set(names)) != len(names):
        raise ValueError(f"{m.name}: two of its plugins have one name")
    odd = sorted(set(m.pack.hooks_when) - {p.name for p in out if p.hooks is not None})
    if odd:
        raise ValueError(f"{m.name}: pack.hooks_when names {odd}, no plugin of it with hooks")
    return tuple(out)


# Returns: The sub-agents (and slash commands) Codex and OpenCode are given for ``pack``: its
#   plugins (pack_plugins), or its one plugin's agents and commands when they are given everywhere
#   (manifest pack.plugin everywhere), named by the pack; () for any other pack.
# Errors: ValueError as pack_plugins and plugin_parts.
def role_sets(pack: registry.Entry) -> tuple[PackPlugin, ...]:
    got = pack_plugins(pack)
    m = pack.manifest
    p = m.pack.plugin if m.pack is not None else None
    if got or p is None or not p.everywhere or pack.source_dir is None:
        return got
    parts = dict(plugin_parts(pack))
    return (PackPlugin(name=m.id, root=pack.source_dir.resolve(), parts=(), hooks=None,
                       agents=parts.get("agents"), commands=parts.get("commands"), workflows=None,
                       more_agents=more_agents(pack)),)


# A sub-agent a pack's author wrote for Codex (manifest pack.codex_agents).
@dataclass(frozen=True)
class CodexAgent:
    name: str           # as Codex calls it ("impeccable_finish_reviewer")
    description: str
    instructions: str
    path: Path          # its TOML file in the pinned source

    # Its name on Claude Code and OpenCode, whose names have "-" for "_".
    @property
    def dashed(self) -> str:
        return self.name.replace("_", "-")


# What such an agent's file may set: what it is told and how it is shown, and how hard it thinks.
# Its model, tools, servers and permissions stay the run's.
CODEX_AGENT_KEYS = frozenset({"name", "description", "developer_instructions",
                              "model_reasoning_effort", "nickname_candidates"})


# Returns: The sub-agents of ``pack``'s own Codex agents folder (manifest pack.codex_agents), one per
#   TOML file, in name order; () for a pack without one.
# Errors: ValueError for a folder that is missing, empty or leads out of its source, or a file that
#   does not read, lacks its name, description or instructions, or sets anything else
#   (CODEX_AGENT_KEYS).
def codex_agents(pack: registry.Entry) -> tuple[CodexAgent, ...]:
    import tomllib

    m = pack.manifest
    rel = m.pack.codex_agents if m.pack is not None else ""
    if not rel or pack.source_dir is None:
        return ()
    src = pack.source_dir.resolve()
    folder = (src / rel).resolve()
    if src not in folder.parents or not folder.is_dir():
        raise ValueError(f"{m.name}: its Codex agents folder {rel} is not a folder of its source")
    out = []
    for f in sorted(folder.glob("*.toml")):
        try:
            if f.is_symlink():
                raise ValueError("a link")
            doc = tomllib.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"{m.name}: its agent {f.name} cannot be read ({exc})") from exc
        parts = [doc.get(k) for k in ("name", "description", "developer_instructions")]
        if not all(isinstance(v, str) and v.strip() for v in parts) \
                or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", parts[0]):
            raise ValueError(f"{m.name}: its agent {f.name} needs a plain name, a description and "
                             "its instructions")
        if odd := sorted(set(doc) - CODEX_AGENT_KEYS):
            raise ValueError(f"{m.name}: its agent {f.name} sets {odd}, which stay the run's")
        out.append(CodexAgent(*parts, path=f))
    if not out:
        raise ValueError(f"{m.name}: its Codex agents folder {rel} holds none")
    if len({a.dashed for a in out}) != len(out):
        raise ValueError(f"{m.name}: two of its Codex agents have one name")
    return tuple(out)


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
            out += _agent_problems(p.agents, f"{p.name} agent", any_model=True,
                                   keys=PACK_PLUGIN_AGENT_KEYS)
        if p.commands is not None:
            out += _command_problems(p.commands, f"{p.name} command")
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
    return None if p.hooks is None else checked_hooks_of(p.hooks, shared, when=p.hooks_when)


# Returns: The hooks.json of hooks folder ``hooks`` (a pack plugin's, or a pack's own plugin's:
#   pack.plugin) with every command hook's command run through Haskap's check first
#   (checked_hooks). On Windows, where Claude Code runs Haskap's hooks in PowerShell and there is
#   no /bin/sh, each is the PowerShell line (claude_settings.windows_hook, "shell": "powershell")
#   that runs the check's Windows form (injail/windows_hook_check.py, on Haskap's own
#   interpreter), which runs the hook's POSIX line in the pinned BusyBox's sh once allowed: told
#   the plugin's folder (CLAUDE_PLUGIN_ROOT, given the hook when Claude Code gives none) and the
#   line base64-encoded (Windows PowerShell drops the double quotes of a program's argument:
#   windows_hook_line). ``plugin`` is the plugin's folder Claude Code reads (the folder above
#   ``hooks`` when not given); ``bash`` the pack's own bash.exe on Windows, when it pins one;
#   ``when`` the files of the working copy one of which must be there for a hook to do anything
#   (manifest pack.hooks_when), looked for each time.
# Errors: ValueError on Windows when BusyBox is not installed (a hook could not run).
def checked_hooks_of(hooks: Path, shared: Path, doc: dict | None = None,
                     plugin: Path | None = None, bash: Path | None = None,
                     when: tuple[str, ...] = ()) -> dict:
    import copy
    import json
    import shlex

    doc = (copy.deepcopy(doc) if doc is not None
           else json.loads((hooks / "hooks.json").read_text(encoding="utf-8")))
    from adapters._shared.injail import helper_bin

    if sys.platform == "win32":
        from adapters._shared.injail.claude_settings import windows_hook
        from harness.runtime import toolchains
        from harness.subscription import codex_runtime

        busybox = toolchains.busybox()
        if busybox is None:
            raise ValueError("a plugin's hooks run on Windows in BusyBox's sh, which is not "
                             "installed yet (.\\setup.ps1 install busybox)")
    else:
        check = helper_bin.command(shared / "hook_check.py", shared, "--")
    for groups in doc.get("hooks", {}).values():
        for group in groups if isinstance(groups, list) else []:
            for h in group.get("hooks", []) if isinstance(group, dict) else []:
                if isinstance(h, dict) and h.get("type") == "command":
                    # (The exec form's arguments are in the line the check is shown and runs.)
                    line = hook_line(h)
                    if when:
                        there = " || ".join(f"[ -e {shlex.quote('./' + f)} ]" for f in when)
                        line = f"{{ {there}; }} || exit 0; {line}"
                    h.pop("args", None)
                    if sys.platform == "win32":
                        h["command"] = windows_hook(windows_hook_line(
                            codex_runtime.system_python(), shared, busybox,
                            plugin or hooks.parent, line, bash=bash))
                        h["shell"] = "powershell"
                    else:
                        h["command"] = f"{check} {shlex.quote(line)}"
    return doc


# Returns: The program and arguments of the PowerShell line that runs a plugin's hook ``command``
#   on Windows: ``python`` running windows_hook_check.py in ``shared``, told ``busybox``, the
#   plugin's folder ``plugin`` and the command base64-encoded, so that Windows PowerShell, which
#   passes a program an argument holding double quotes without them, passes it as it is; and
#   the pack's own bash.exe (``bash``, pack.platform_tools windows-x64 ``bash``) when it pins one,
#   which then runs the line's `bash` instead of BusyBox's applet.
def windows_hook_line(python, shared: Path, busybox, plugin: Path, command: str,
                      bash: Path | None = None) -> tuple:
    import base64

    return (str(python), "-I", str(Path(shared) / "windows_hook_check.py"), str(shared),
            str(busybox), str(plugin), "--b64",
            base64.b64encode(command.encode("utf-8")).decode("ascii"),
            *(("--bash", str(bash)) if bash is not None else ()))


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


# Returns: The settings a pack's manifest gives its tools on this computer (pack.env and its
#   platform's), with the person's name and email where it has its git's commits be theirs
#   (manifest.PACK_PERSON); its other placeholders are the caller's to fill in.
def settings(m: EntryManifest) -> dict[str, str]:
    from harness.entries import install
    from harness.github import person

    env = m.pack.env_on(install.platform_key())
    if not any(PACK_PERSON.get(k) == v for k, v in env.items()):
        return env
    who = person.variables()
    return {k: who[k] if PACK_PERSON.get(k) == v else v for k, v in env.items()}


# Returns: (the pack's installation, each tool it gives its host as (command name, program
#   in that installation, or a shim of its adapter folder, links resolved)); (None, ()) for a
#   pack without tools or a Python environment of its own (pack.python: its installation,
#   and no tools).
# Errors: ValueError when its installation is not the pinned one, or a tool is not a file
#   inside it.
def tools(pack: registry.Entry) -> tuple[Path | None, tuple[tuple[str, Path], ...]]:
    m = pack.manifest
    if m.pack is None or not (m.pack.tools or m.pack.platform_tools or m.pack.python
                              or m.pack.adapter_tools or m.pack.platform_adapter_tools
                              or (m.pack.workdir and m.pack.workdir.links)):
        return None, ()
    if m.install.method == "none" and m.install.platform_method and not (
            m.pack.adapter_tools or (m.pack.workdir and m.pack.workdir.links)):
        # Installed otherwise elsewhere (install.platform_method), nothing here: its tools are
        # another platform's.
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
        if sys.platform == "win32" and not real.exists() \
                and real.with_name(real.name + ".exe").is_file():
            # Its Windows build, named as on Linux and macOS with .exe (bun/bun is bun.exe).
            real = real.with_name(real.name + ".exe")
        elif sys.platform == "win32" and not real.exists() \
                and real.with_name(real.name + ".bat").is_file():
            # Or its start script there (a Java program's: the Android SDK's sdkmanager.bat).
            real = real.with_name(real.name + ".bat")
        if root not in real.parents or not real.is_file():
            raise ValueError(f"{m.name}: tool {name} ({rel}) is not a program in its "
                             "installation")
        out.append((name, real))
    # Haskap's own shims in its adapter folder (pack.adapter_tools, and those of this platform
    # alone: pack.platform_adapter_tools), which its host's jail reads.
    adapter = pack.adapter_dir.resolve()
    shims = {**m.pack.adapter_tools,
             **m.pack.platform_adapter_tools.get(install.platform_key(), {})}
    for name, rel in sorted(shims.items()):
        real = (adapter / rel).resolve()
        if adapter not in real.parents or not real.is_file() or not os.access(real, os.X_OK):
            raise ValueError(f"{m.name}: tool {name} ({rel}) is not a program in its adapter "
                             "folder")
        out.append((name, real))
    if m.pack.python and not (install.venv_bin(root / m.pack.python)
                              / ("python.exe" if sys.platform == "win32" else "python3")).exists():
        raise ValueError(f"{m.name}: its Python environment ({m.pack.python}) is not in its "
                         "installation")
    return root, tuple(out)


# What runs a Java program's Windows start script (a .bat) in a jail, where cmd.exe cannot.
JAVA_BAT = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" / "java_bat.py"


# Returns: On Windows, the command that runs pack tool ``program`` (a file of ``pack``'s
#   installation ``root``, or of its adapter folder), given its arguments after it: [program]
#   itself for a Windows program (.exe); for a script, the interpreter its #! line (or, without
#   one, its extension) names, then the script, as a #! line runs it on Linux and macOS:
#   * Python (python, python3, python3.N; .py): the pack's own Python environment (pack.python),
#     else Haskap's own interpreter, which the Windows jail trusts;
#   * sh, bash, dash (.sh): the pinned BusyBox's sh;
#   * node (.js, .mjs, .cjs): the pack's own Node (its tool "node"), else Haskap's pinned Node;
#   * bun: the pack's own Bun (its tool "bun"), /dev/null in its options named NUL;
#   * ruby (.rb): the pack's own Ruby (its tool "ruby": RubyGems' gem, Bundler's bundle);
#   * a Java program's start script (.bat): JAVA_BAT, which starts its Java as it says;
#   the #! line's own options kept. ``found``: the pack's tools, (name, program).
# Errors: ValueError for a script whose interpreter has no Windows form here.
def windows_command(pack: registry.Entry, root: Path | None, program: Path,
                    found: tuple[tuple[str, Path], ...] = ()) -> list[str]:
    import shlex

    from harness.entries import install
    from harness.runtime import toolchains

    program = Path(program)
    if program.suffix.lower() == ".exe":
        return [str(program)]
    if program.suffix.lower() == ".bat":
        return [sys.executable, str(JAVA_BAT), str(program)]
    try:
        with open(program, "rb") as fh:
            first = fh.readline(512)
    except OSError as exc:
        raise ValueError(f"{pack.manifest.name}: tool {program.name} cannot be read: {exc}") \
            from exc
    words: list[str] = []
    if first.startswith(b"#!"):
        words = shlex.split(first[2:].decode("utf-8", "replace").strip())
        if words and os.path.basename(words[0]) == "env":
            words = [w for w in words[1:] if w != "-S"]
    name = os.path.basename(words[0]) if words else {
        ".py": "python3", ".sh": "sh", ".js": "node", ".mjs": "node",
        ".cjs": "node", ".rb": "ruby"}.get(program.suffix.lower(), "")
    options = words[1:]
    if name in ("python", "python3") or (name.startswith("python3.") and name[8:].isdigit()):
        m = pack.manifest
        own = (install.venv_python(Path(root) / m.pack.python)
               if root is not None and m.pack is not None and m.pack.python else None)
        python = str(own) if own is not None and own.is_file() else sys.executable
        return [python, *options, str(program)]
    if name in ("sh", "bash", "dash"):
        busybox = toolchains.busybox()
        if busybox is None:
            raise ValueError(f"{pack.manifest.name}: tool {program.name} is a shell script, which "
                             "runs on Windows in BusyBox's sh, not installed yet (.\\setup.ps1 "
                             "install busybox)")
        return [str(busybox), "sh", *[o for o in options if o != "-e"], *(
            ["-e"] if "-e" in options else []), str(program)]
    if name == "bun":
        # The pack's own Bun (its tool "bun"); /dev/null in its options is Windows' NUL.
        bun = dict(found).get("bun")
        if bun is None:
            raise ValueError(f"{pack.manifest.name}: tool {program.name} runs on Bun, which the "
                             "pack does not give")
        return [str(bun), *[o.replace("/dev/null", "NUL") for o in options], str(program)]
    if name == "ruby":
        # The pack's own Ruby (its tool "ruby"), which a Windows jail has no other of.
        ruby = dict(found).get("ruby")
        if ruby is None:
            raise ValueError(f"{pack.manifest.name}: tool {program.name} runs on Ruby, which the "
                             "pack does not give")
        return [str(ruby), *options, str(program)]
    if name == "node":
        node = dict(found).get("node")
        if node is None:
            pinned = toolchains.node()
            node = pinned["bin"] / "node.exe" if pinned is not None else None
        if node is None:
            raise ValueError(f"{pack.manifest.name}: tool {program.name} runs on Node, which is "
                             "not installed here")
        return [str(node), *options, str(program)]
    raise ValueError(f"{pack.manifest.name}: tool {program.name} has no Windows form here (its "
                     f"interpreter {name or 'is not named'})")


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
    from harness.entries import install

    return str(install.venv_bin(Path(root).resolve() / m.pack.python))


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
    file_lock.rmtree(dest, ignore_errors=True)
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
                file_lock.rmtree(place)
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
# The checkout is bound read-write into the host's jail and kept across runs, so what is in it
# is the jail's to plant, and this runs unjailed: nothing here follows a link in it. Every step
# works from a descriptor of the checkout, one component at a time (harness.runtime.anchored);
# a link, file or anything else where a folder of the layout belongs is removed (the entry
# itself) and the folder made; each file the copy or the hub writes is made anew (the old
# entry removed, the new one created exclusively), never written through; the marker is read
# without following a link. Every step is harness.runtime.anchored's, the same on Windows (each
# entry opened by its name in a held folder's handle, a junction taken for a link): there a
# set's folder is laid out as a junction to it and a set's file as a copy (anchored.link_at),
# since an ordinary user may make no symbolic link; a link in the source has no Windows form and
# is refused.
# Returns: The checkout's folder, or None for a pack without one or without its source
#   (checkout_source).
# Errors: ValueError when it is not installed as pinned, or its source is outside it;
#   anchored.UnsafePath when the checkout folder itself is a link.
def prepare_checkout(pack: registry.Entry) -> Path | None:
    import os

    from harness.entries import install
    from harness.runtime import anchored

    dest = checkout_dir(pack)
    if dest is None:
        return None
    c = pack.manifest.pack.checkout
    src = checkout_source(pack)
    if src is None:
        return None
    sets = pack.manifest.install.optional_data
    data_links = [f"{where}/{f.to}" for where, name in sorted(c.data.items())
                  for f in sets[name].files]
    pin = f"{src}\n".encode()
    dest.mkdir(parents=True, exist_ok=True)
    top = anchored.open_anchor(dest)
    try:
        try:
            mark = anchored.read_bytes(dest, CHECKOUT_MARK)
        except OSError:
            # A link, a FIFO or a folder at the marker: not the host's, so copied again.
            mark = None
        if mark != pin:
            for place in (*c.links, *data_links):
                # A folder bound over, or a link to a set's file, is never copied into.
                _remove_entry(top, place, folders=False)
            _copy_into(src, top, tuple(Path(w).name for w in c.links))
            _write_new(top, CHECKOUT_MARK, pin, 0o644)
        for where in c.links:
            with _beneath(top, where) as (d, name):
                os.close(_folder_at(d, name))
        if c.hub:
            with _beneath(top, c.hub) as (d, name):
                _clear(d, name)
                hub = _folder_at(d, name)
            try:
                for set_name, od in sorted(sets.items()):
                    ready = install.optional_ready(pack, set_name) if od.hub else None
                    if ready is None:
                        continue
                    repo, _, commit = od.hub.partition("@")
                    model = "models--" + repo.replace("/", "--")
                    # refs/main, or the tag its tool loads it by (hub_ref), as the Hub's
                    # download of that revision leaves it.
                    with _beneath(hub, f"{model}/refs/{od.hub_ref}") as (at, ref):
                        _write_new(at, ref, commit.encode(), 0o644)
                    for f in od.files:
                        with _beneath(hub, f"{model}/snapshots/{commit}/{f.to}") as (at, ln):
                            _clear(at, ln)
                            anchored.link_at(at, ln, _in_set(ready, f.to))
            finally:
                os.close(hub)
        for where, set_name in sorted(c.data.items()):
            # Each set laid out where its setup downloads it, made anew: its links, over the
            # copy's own file at the same place (as the download replaces it).
            ready = install.optional_ready(pack, set_name)
            for f in sets[set_name].files:
                rel = f"{where}/{f.to}"
                if ready is None:
                    _remove_entry(top, rel, folders=False)
                    continue
                with _beneath(top, rel) as (d, ln):
                    _clear(d, ln)
                    anchored.link_at(d, ln, _in_set(ready, f.to))
    finally:
        os.close(top)
    return dest


# Returns: The file or folder ``to`` of the data set at ``ready`` (its installed folder), resolved,
#   as the checkout's link to it names it.
# Errors: ValueError when it resolves outside the set's folder (a link in it to elsewhere).
def _in_set(ready: Path, to: str) -> Path:
    root = ready.resolve()
    target = (root / to).resolve()
    if root not in target.parents:
        raise ValueError(f"{to} of the data set at {ready} is not inside it")
    return target


# Removes the entry ``name`` in the folder open as ``d`` whatever it is, never following a
# link: a link (a junction on Windows), file or other entry removed itself, a folder removed
# with all it holds, no link inside it followed (anchored.remove_at). Nothing there is no error.
def _clear(d: int, name: str) -> None:
    from harness.runtime import anchored

    anchored.remove_at(d, name)


# Returns: A descriptor (the caller closes it) of the real folder ``name`` in the folder open
#   as ``d``, made when missing; anything else there (a link planted in its place, a file) is
#   removed first, never followed.
def _folder_at(d: int, name: str) -> int:
    from harness.runtime import anchored

    try:
        return anchored.descend(d, name, create=True)
    except anchored.UnsafePath:
        _clear(d, name)
        anchored.mkdir_at(d, name)
        return anchored.descend(d, name)


# Yields: (a descriptor of the folder that holds ``rel`` beneath the folder open as ``top``,
#   rel's last name), each folder on the way a real one (_folder_at), closed on exit.
# Errors: anchored.UnsafePath for an absolute rel or one with a "..".
@contextlib.contextmanager
def _beneath(top: int, rel: str):
    import os

    from harness.runtime import anchored

    names = anchored.parts_of(rel)
    fds: list[int] = []
    try:
        d = top
        for name in names[:-1]:
            d = _folder_at(d, name)
            fds.append(d)
        yield d, names[-1]
    finally:
        for fd in fds:
            os.close(fd)


# Removes the entry ``rel`` beneath the folder open as ``top`` (a folder too unless
# ``folders`` is false), never following a link: a link or anything but a folder on the way
# means nothing of the checkout's own is there, and nothing is removed through it.
def _remove_entry(top: int, rel: str, folders: bool = True) -> None:
    import os
    import stat

    from harness.runtime import anchored

    names = anchored.parts_of(rel)
    fds: list[int] = []
    try:
        d = top
        for name in names[:-1]:
            try:
                d = anchored.descend(d, name)
            except (anchored.UnsafePath, FileNotFoundError):
                return
            fds.append(d)
        try:
            st = anchored.lstat_at(d, names[-1])
        except FileNotFoundError:
            return
        if folders or not stat.S_ISDIR(st.st_mode):
            _clear(d, names[-1])
    finally:
        for fd in fds:
            os.close(fd)


# Puts a new regular file ``name`` holding ``data`` in the folder open as ``d``: whatever was
# there removed first (_clear), the file then made exclusively (O_EXCL | O_NOFOLLOW), so
# nothing planted there (a link, a hard link to a file elsewhere) is written through.
def _write_new(d: int, name: str, data: bytes, mode: int) -> None:
    import os

    from harness.runtime import anchored

    _clear(d, name)
    fd = anchored.create_at(d, name, 0o600)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        file_lock.fchmod(fd, mode)
    finally:
        os.close(fd)


# Copies the folder ``src`` (the installation's, which the jail cannot change) into the folder
# open as ``d``, over what is there: links copied as links, each file made anew (as
# _write_new) with its mode and times plus its owner's write bit (the installation's files are
# read-only; the copy's are the checkout's own), each folder a real one (_folder_at); names
# matching ``skip`` (glob patterns, at any depth) left out; entries ``src`` does not hold kept.
# A link in ``src`` (a junction too) is copied as a link (anchored.symlink_at: refused on
# Windows, where none may be made).
def _copy_into(src: Path, d: int, skip: tuple[str, ...]) -> None:
    import fnmatch
    import os
    import shutil
    import stat

    from harness.runtime import anchored

    for entry in sorted(os.scandir(src), key=lambda e: e.name):
        if any(fnmatch.fnmatch(entry.name, p) for p in skip):
            continue
        st = entry.stat(follow_symlinks=False)
        if stat.S_ISLNK(st.st_mode) or entry.is_junction():
            _clear(d, entry.name)
            anchored.symlink_at(d, entry.name, os.readlink(entry.path))
        elif stat.S_ISDIR(st.st_mode):
            sub = _folder_at(d, entry.name)
            try:
                file_lock.fchmod(sub, stat.S_IMODE(os.fstat(sub).st_mode) | 0o700)
                _copy_into(Path(entry.path), sub, skip)
                file_lock.fchmod(sub, stat.S_IMODE(st.st_mode) | 0o700)
            finally:
                os.close(sub)
        elif stat.S_ISREG(st.st_mode):
            _clear(d, entry.name)
            fd = anchored.create_at(d, entry.name, 0o600)
            try:
                with open(entry.path, "rb") as fin, os.fdopen(fd, "wb", closefd=False) as fout:
                    shutil.copyfileobj(fin, fout)
                file_lock.fchmod(fd, stat.S_IMODE(st.st_mode) | 0o200)
                anchored.set_times(fd, st.st_atime_ns, st.st_mtime_ns)
            finally:
                os.close(fd)


# Returns: The text of ``pack``'s brief (manifest pack.brief, a file in its adapter folder;
#   entry point ``point``'s own brief instead, when it names one) with "{outputs}" made ``outputs_dir``, "{workdir}" its working copy (``workdir``,
#   prepare_workdir), "{install}" its installation, "{exe}" what a program's name ends with
#   here (".exe" on Windows), "{bin}" the folder of a Python environment's programs here
#   ("Scripts" on Windows, "bin" elsewhere: install.venv_bin), "{java_bat}" the program that
#   runs a Java start script (.bat) in a Windows jail (JAVA_BAT, in the folder of Haskap's every
#   host's jail reads), "{source}" its
#   pinned source (bound read-only into its host's jail by the broker, so the host runs the
#   pack's own programs, unmodified), "{<id>}" the installation of a vendor program it needs
#   (pack.requires) and "{entry_point}" the id of the entry point it runs
#   as (one brief for a pack whose entry points each start a different skill of it); "" for
#   a pack without one. Its lines between "<!-- windows -->" and "<!-- /windows -->" are kept
#   only on Windows, and those between "<!-- not windows -->" and "<!-- /not windows -->"
#   only elsewhere (each marker on a line of its own, left out). Each folder is written with /
#   on Windows too, which its programs, PowerShell and BusyBox's shell all read: in a shell's
#   command or a JavaScript string, Windows' \ is an escape and would be lost.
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
    text = platform_sections(text, sys.platform == "win32")
    if "{install}" in text:
        root, _found = tools(pack)
        text = text.replace("{install}", root.as_posix())
    # What a program's file name ends with on this computer (.exe on Windows).
    text = text.replace("{exe}", ".exe" if sys.platform == "win32" else "")
    # Where a Python environment keeps its programs on this computer (Scripts on Windows).
    text = text.replace("{bin}", "Scripts" if sys.platform == "win32" else "bin")
    text = text.replace("{java_bat}", JAVA_BAT.as_posix())
    from harness.entries import install

    for need in install.requirements(pack):
        # A vendor program it needs (pack.requires): where it is installed.
        if "{" + need.id + "}" in text:
            here = install.own_installed(need)
            if here is None:
                raise ValueError(f"{need.manifest.name} is not installed as pinned (harness "
                                 f"entries install {pack.id})")
            text = text.replace("{" + need.id + "}", here.resolve().as_posix())
    text = text.replace("{source}", Path(pack.source_dir or "").as_posix())
    text = text.replace("{entry_point}", str(getattr(point, "id", "") or ""))
    if workdir is not None:
        text = text.replace("{workdir}", Path(workdir).as_posix())
    return text.replace("{outputs}", Path(outputs_dir).as_posix()).strip() + "\n"


# Returns: ``text`` (a brief) with its Windows sections (between "<!-- windows -->" and
#   "<!-- /windows -->" lines) kept when ``windows`` and its other sections (between
#   "<!-- not windows -->" and "<!-- /not windows -->") kept when not, the others left out, and
#   each marker's line left out.
def platform_sections(text: str, windows: bool) -> str:
    def keep(match: re.Match) -> str:
        return match.group(2) if (match.group(1) == "windows") == windows else ""

    return re.sub(r"^<!-- (windows|not windows) -->\n(.*?)^<!-- /\1 -->\n", keep, text,
                  flags=re.DOTALL | re.MULTILINE)


# Returns: What the host's pre-tool check sees of MCP server ``server``'s tools (mcp_servers'
#   "code_tools").
def _checked_tools(server) -> dict:
    out: dict = {t: arg if server.code_language == "python"
                 else {"arg": arg, "language": server.code_language,
                       **({"file": server.code_files[t]} if t in server.code_files else {})}
                 for t, arg in server.code_tools.items()}
    for t, ops in server.ops.items():
        spec = out.get(t)
        if isinstance(spec, str):
            spec = {"arg": spec, "language": "python"}
        out[t] = {**(spec or {}), "ops": list(ops)}
    return out


# Returns: Argument ``arg`` of an MCP server of the installation at ``root``; on Windows, where
#   it names a program of that installation (itself, or an option's value "--name=<path>") that
#   has no file by that name, its Windows build there: the name with .exe (as a program its
#   pack.env names, broker._windows_build).
def _windows_arg(arg: str, root: str) -> str:
    if sys.platform != "win32":
        return arg
    option, eq, value = arg.partition("=")
    head, path = ("", arg) if arg.startswith(root) else (option + eq, value)
    if (eq or head == "") and path.startswith(root) and not os.path.exists(path) \
            and os.path.isfile(path + ".exe"):
        return f"{head}{path}.exe"
    return arg


# Returns: The MCP servers ``pack`` gives its host, by name, each as {"command", "args",
#   "env", "tools", "code_tools"} with its folders filled in ("{install}", "{source}",
#   "{adapter}", "{adapter_url}") and the person's theme ("{theme}"); {} for a pack without
#   any. "code_tools" holds what the host's pre-tool check sees: each code tool maps to the
#   argument holding its code (Python), or to {"arg", "language"} for code in another language
#   (GDScript), and a tool offered for some of its ops alone (its ops) to {"ops"} (with "arg"
#   and "language" when it runs code too), as the shared pre-tool hook
#   (adapters/_shared/injail/pretooluse_hook.py) and OpenCode's plugin read it. What of a
#   server needs one of the pack's accounts (its by_account) is in it only when the person
#   connected that account: those tools added, those variables of its env left out; a whole
#   server on one of them (its account) is given only then too. A server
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
              "{adapter_url}": pack.adapter_dir.resolve().as_uri(),
              "{adapter}": str(pack.adapter_dir)}
    if any("{theme}" in v for s in m.pack.mcp.values() for v in s.env.values()):
        from harness.record import theme

        places["{theme}"] = json.dumps(theme.current() or {})

    def fill(text: str) -> str:
        for token, value in places.items():
            text = text.replace(token, value)
        return text

    # The accounts the person connected, for what of a server needs one (its by_account).
    connected: set[str] = set()
    if any(s.by_account or s.account for s in m.pack.mcp.values()):
        from harness.entries import accounts

        saved = accounts.env_for(m)
        connected = {a for a in m.accounts if (acc := accounts.ACCOUNTS.get(a)) is not None
                     and all(saved.get(f.env) for f in acc.fields if f.required)}
    for name, server in sorted(m.pack.mcp.items()):
        if server.account and server.account not in connected:
            continue
        # Its program on this platform (its platform_commands', else its command).
        command = Path(found) / server.platform_commands.get(install.platform_key(),
                                                             server.command)
        if sys.platform == "win32" and command.parent.name == "bin" \
                and command.name.startswith("python"):
            command = install.venv_python(command.parent.parent)
        elif sys.platform == "win32" and command.parent.name == "bin" \
                and (command.parent.parent / "pyvenv.cfg").is_file():
            # (A Python environment's console script: Scripts\<name>.exe on Windows.)
            command = install.venv_bin(command.parent.parent) / (command.name + ".exe")
        if sys.platform == "win32" and not command.exists() and command.suffix != ".exe" \
                and command.with_name(command.name + ".exe").is_file():
            # (A release's Windows build of the same program: its name with .exe.)
            command = command.with_name(command.name + ".exe")
        if not command.exists():
            raise ValueError(f"{m.name}: MCP server {name}'s {server.command} is not in its "
                             "installation")
        mine = [a for n, a in sorted(server.by_account.items()) if n in connected]
        unset = {v for a in mine for v in a.unset}
        out[name] = {"command": str(command),
                     "args": [_windows_arg(fill(a), str(found)) for a in server.args],
                     "env": {k: fill(v) for k, v in server.env.items() if k not in unset},
                     "tools": [*server.tools, *(t for a in mine for t in a.tools)],
                     "code_tools": _checked_tools(server)}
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
