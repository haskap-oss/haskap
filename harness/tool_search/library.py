# harness/tool_search/library.py
# Purpose: Haskap's tool library: every skill (SKILL.md) of the catalog's listed entries, with its entry's pinned version, licence area and the written "People ask for this when..." lines that search reads beside it.
# Used by: harness.haskap_agents.tool_search (what is searched), scripts/tool_search_lines.py
#   (which skills need lines written), scripts/tool_search_skills.py (the shipped skills),
#   tests/tool_search/.
#
# A skill is a SKILL.md file anywhere in a listed entry's pinned upstream folder
# (catalog_upstream/<id>/ or nonfree_upstream/<id>/), named and described by its front matter
# (name, description; the folder's name when it names none). Its id is "<entry>/<name>". Those
# sources are fetched only when an entry is installed, so what search reads of each skill is
# shipped as data (data/tool_search/skills.json, SKILLS), made from the sources by
# scripts/tool_search_skills.py and keyed to the entry's pinned commit. Only
# the entries adapters/index.yaml lists are searched: an unlisted adapter's skills are not
# offered, and only skill packs (manifest kind "skill-pack"), and of each only the skills its
# manifest offers (pack.skills): their skills are the product.
# Another entry's SKILL.md files (Ralph's, Bernstein's, Codex's, Gas City's...) are its own
# instructions for its own agents, never tools for a person's task; that entry is offered whole.
# Each skill carries its entry's licence facts (harness.entries.areas): its area, and
# for an entry outside main its licence line, what the licence allows and the question Haskap
# asks before a plan uses it.
#
# The lines (data/tool_search/expansions.json, LINES) are written ahead of time, by a person or
# a model, never at run time: three to five sentences, each starting "People ask for this
# when", saying in a person's words the situations a skill is for. Each skill's lines record
# the pinned version (the entry's upstream commit) they were written for; stale() lists the
# skills whose entry has moved to another commit or that have no lines, so they can be
# written again (scripts/tool_search_lines.py).

from __future__ import annotations

# The entry kind whose skills make the tool library.
PACK = "skill-pack"

import hashlib
import json
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

import yaml

LINES = Path("data") / "tool_search" / "expansions.json"
SKILLS = Path("data") / "tool_search" / "skills.json"
SKILLS_ABOUT = ("Each listed catalog entry's skills (SKILL.md) as tool search reads them: name, "
                "description and file, with the entry's pinned upstream commit and licence area. "
                "Made from the pinned sources by scripts/tool_search_skills.py, so entries whose "
                "source is not fetched (not installed) are searched too.")
FORMAT = 1
PREFIX = "People ask for this when"
MIN_LINES, MAX_LINES = 3, 5


# One skill of the library.
@dataclass(frozen=True)
class Skill:
    id: str
    entry: str
    name: str
    description: str
    path: str                   # the SKILL.md, relative to the checkout
    pinned: str                 # the entry's upstream commit
    area: str = "main"
    licence: str = ""
    licence_line: str = ""
    allows: str = ""
    question: str = ""
    lines: tuple[str, ...] = field(default_factory=tuple)

    # Returns: The text search reads for this skill: its name (hyphens as spaces), its
    #   description and its lines, one per line.
    def document(self) -> str:
        return "\n".join([self.name.replace("-", " "), self.description, *self.lines])

    # Returns: The sha256 of document() and the pinned version: what an index row was built from.
    def digest(self) -> str:
        return self._digest

    # (Worked out once: a search compares every skill's.)
    @cached_property
    def _digest(self) -> str:
        return hashlib.sha256(f"{self.pinned}\n{self.document()}".encode()).hexdigest()


# Returns: (name, description) from a SKILL.md's front matter; without one, the folder's name
#   and the body's first paragraph that is not a heading (at most 400 characters).
def front_matter(text: str, folder: str) -> tuple[str, str]:
    name, description, body = folder, "", text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            body = text[end + 4:]
            try:
                meta = yaml.safe_load(text[3:end]) or {}
            except yaml.YAMLError:
                meta = {}
            if isinstance(meta, dict):
                name = str(meta.get("name") or folder).strip()
                description = " ".join(str(meta.get("description") or "").split())
    if not description:
        para = next((p for p in body.split("\n\n") if p.strip() and not p.lstrip().startswith("#")),
                    "")
        description = " ".join(para.split())[:400]
    return name, description


# Returns: The written lines file of the checkout (or of base): {"format", "about", "skills":
#   {id: {"pinned", "lines"}}}; an empty one when it is missing or unreadable.
def read_lines(base: Path | None = None) -> dict:
    from harness.paths import harness_root

    path = (Path(base) if base is not None else harness_root()) / LINES
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"format": FORMAT, "skills": {}}
    if not isinstance(doc, dict) or not isinstance(doc.get("skills"), dict):
        return {"format": FORMAT, "skills": {}}
    return doc


# Returns: The shipped skills file of the checkout (or of base): {"format", "about", "entries":
#   {entry id: {"pinned", "area", "skills": [{"name", "description", "path"}]}}}; an empty one
#   when it is missing or unreadable.
def read_skills(base: Path | None = None) -> dict:
    from harness.paths import harness_root

    path = (Path(base) if base is not None else harness_root()) / SKILLS
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"format": FORMAT, "entries": {}}
    if not isinstance(doc, dict) or not isinstance(doc.get("entries"), dict):
        return {"format": FORMAT, "entries": {}}
    return doc


# Returns: ``path``'s key in the library's order of files: its names from the top, case kept
#   (what sorting a PosixPath compares), so a library generated on Windows lists them as one
#   generated on Linux does.
def _in_order(path: Path) -> list[str]:
    return path.as_posix().split("/")


# Returns: What the pinned upstream folder of entry e holds: [{"name", "description", "path"}]
#   for each SKILL.md (the first of two with the same name), path relative to the checkout
#   (root; a source fetched under $HASKAP_UPSTREAM_ROOT by its place in the checkout,
#   registry.checkout_path); None when its source is not fetched here (only its pin record is).
def from_source(e, root: Path) -> list[dict] | None:
    from harness.entries import registry, upstream

    if e.source_dir is None:
        return []
    other = e.manifest.pack.skills_from if e.manifest.pack is not None else ""
    if other:
        # A pack whose skills are another entry's (pack.skills_from): the skills it offers,
        # from that entry's pinned source.
        found = registry.get(other)
        src = found.source_dir if found is not None else None
        if src is None or not src.is_dir() or upstream.missing_source(src):
            return None
        files = [src / s.path / "SKILL.md" for s in e.manifest.pack.skills if not s.source]
    else:
        if not e.source_dir.is_dir() or upstream.missing_source(e.source_dir):
            return None
        # (In one order on every system: name by name, case kept, as Linux sorts paths, never
        # in Windows' case-blind order, so the first of two skills of one name is the same.)
        files = sorted(e.source_dir.rglob("SKILL.md"), key=_in_order)
        # And each non-free part's own copy (manifest nonfree_parts), its skills beside the
        # entry's.
        for part in e.manifest.nonfree_parts:
            d = e.part_dir(part)
            if not d.is_dir() or upstream.missing_source(d):
                return None
            files += sorted(d.rglob("SKILL.md"), key=_in_order)
    # A skill the manifest lists under its plugin's name, as two of its plugins name a skill
    # alike (harness.entries.packs.qualified: Knowledge Work's sales-call-prep), is read under
    # that name.
    listed = {s.path.strip("/"): s.name for s in (e.manifest.pack.skills
                                                 if e.manifest.pack is not None else ())
              if not s.source and not s.part}
    out, seen = [], set()
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name, description = front_matter(text, f.parent.name)
        try:
            given = listed.get(f.parent.relative_to(e.source_dir).as_posix(), "")
        except ValueError:
            given = ""
        if given and given != name and given.endswith(f"-{name}"):
            name = given
        if name in seen:
            continue
        seen.add(name)
        out.append({"name": name, "description": description,
                    "path": registry.checkout_path(f, root)})
    return out


# Returns: Every skill of the listed entries (of the checkout, or of base), in catalog order,
#   from the shipped skills file (SKILLS), so an entry whose source is not fetched here (not
#   installed) is searched too; each with its lines when they were written (for any version:
#   stale() says which are out of date) and its entry's licence facts from its manifest. An
#   entry that fails to load is left out (the catalog's own tests name it).
def skills(base: Path | None = None, lines: dict | None = None,
           shipped: dict | None = None) -> list[Skill]:
    from harness.entries import areas, registry
    from harness.entries import manifest as manifest_mod

    written = (lines if lines is not None else read_lines(base)).get("skills") or {}
    known = (shipped if shipped is not None else read_skills(base)).get("entries") or {}
    out: list[Skill] = []
    try:
        listed = registry.entries(base)
    except ValueError:
        listed = {}
    for entry_id, e in listed.items():
        m = e.manifest
        # A skill pack, or an own client whose agent mode offers skills (its pack).
        if m.kind != PACK and (m.pack is None or not m.pack.skills):
            continue
        # Only the skills the pack's manifest offers (pack.skills): a skill it leaves out (one
        # that needs the network, an account or the pack's own commands) is never searched.
        # (One it offers from a companion's source is searched as that entry's own.)
        offered_names = {sk.name for sk in m.pack.skills if not sk.source}
        offered_paths = {sk.path.strip("/") for sk in m.pack.skills if not sk.source}
        whole = areas.facts(m)
        # A non-free part's skill has its part's licence facts and question (areas.part).
        parts = {f"{manifest_mod.part_path(m, n)}/": areas.part(m, n) for n in m.nonfree_parts}
        for row in (known.get(entry_id) or {}).get("skills") or []:
            folder = str(row.get("path") or "").rsplit("/SKILL.md", 1)[0]
            if row["name"] not in offered_names and not any(
                    folder.endswith("/" + op) or folder == op for op in offered_paths):
                continue
            held = next((v for pre, v in parts.items() if folder.startswith(pre)), m)
            facts = whole if held is m else areas.facts(held)
            outside = facts["area"] != areas.MAIN
            sid = f"{entry_id}/{row['name']}"
            got = written.get(sid) or {}
            out.append(Skill(
                id=sid, entry=entry_id, name=str(row["name"]),
                description=str(row.get("description") or ""), path=str(row.get("path") or ""),
                pinned=m.upstream.commit, area=facts["area"], licence=m.upstream.licence,
                licence_line=facts["licence_line"] if outside else "",
                allows=facts["allows"] if outside else "",
                question=areas.question(held) if outside else "",
                lines=tuple(str(x) for x in (got.get("lines") or []))))
    return out


# Returns: The skills file as the sources fetched here give it: each listed entry's pinned
#   commit, area and skills (from_source); an entry whose source is not fetched keeps what
#   current (the shipped file) says of it. And the entries whose shipped skills were made for
#   another commit than their pin but whose source is not here to make them again.
def generate(base: Path | None = None, current: dict | None = None) -> tuple[dict, list[str]]:
    from harness.entries import areas, registry

    current = (current if current is not None else read_skills(base)).get("entries") or {}
    root = registry.root(base)
    entries, behind = {}, []
    for entry_id, e in registry.entries(base).items():
        m = e.manifest
        if e.source_dir is None or (m.kind != PACK and (m.pack is None or not m.pack.skills)):
            continue
        rows = from_source(e, root)
        pin = e.manifest.upstream.commit
        if rows is None:
            old = current.get(entry_id)
            if old is None or old.get("pinned") != pin:
                behind.append(entry_id)
            if old is None:
                continue
            rows = old.get("skills") or []
        entries[entry_id] = {"pinned": pin, "area": areas.area(e.manifest), "skills": rows}
    return {"format": FORMAT, "about": SKILLS_ABOUT, "entries": entries}, behind


# Returns: The skills whose lines need writing: [{"id", "path", "why"}], why "no lines" or "the
#   entry moved from <old> to <new>"; and lines kept for skills no longer in the library
#   (why "not in the library").
def stale(base: Path | None = None) -> list[dict]:
    doc = read_lines(base)
    written = doc.get("skills") or {}
    out = []
    lib = skills(base, doc)
    for s in lib:
        got = written.get(s.id)
        if not got or not got.get("lines"):
            out.append({"id": s.id, "path": s.path, "why": "no lines"})
        elif got.get("pinned") != s.pinned:
            out.append({"id": s.id, "path": s.path,
                        "why": f"the entry moved from {str(got.get('pinned'))[:12]} to "
                               f"{s.pinned[:12]}"})
    ids = {s.id for s in lib}
    out += [{"id": k, "path": "", "why": "not in the library"} for k in sorted(written)
            if k not in ids]
    return out


# Returns: What is wrong with one skill's written lines ("" when nothing): between MIN_LINES
#   and MAX_LINES lines, each a sentence starting with PREFIX.
def line_problem(lines) -> str:
    if not isinstance(lines, list) or not MIN_LINES <= len(lines) <= MAX_LINES:
        return f"it needs {MIN_LINES} to {MAX_LINES} lines"
    bad = [x for x in lines if not isinstance(x, str) or not x.startswith(PREFIX)
           or len(x) > 400]
    return f"a line does not start with {PREFIX!r} or is too long" if bad else ""
