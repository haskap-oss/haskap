# harness/cad/reference.py
# Purpose: The CAD reference: a local index of the installed smlibpy's API, its upstream documentation and examples, and Haskap's CAD recipes, for agents that build CAD models.
# Used by: harness.cad.install (built with the CAD tools), harness.cad.runtime (preflight),
#   harness.agents.cad_reference_tool (search, read), tests/cad/test_cad_reference.py.
#
# Built at install time from local files only, never from the network at run time:
#   * the API reference: harness/cad/api_dump.py run on the CAD tools' own Python lists what the
#     installed smlibpy exports (names, signatures, docstrings, enum members);
#   * the upstream documentation in the installed package (smlibpy/skill: per-API pages and
#     recipes), and the user documentation and examples copied from the pinned source
#     distribution into the CAD tools folder (UPSTREAM, by harness.cad.install), MIT licensed:
#     the licence and notice files are kept beside the index, each entry names its source;
#   * Haskap's recipes (harness/cad/recipes/*.md): general techniques written for Haskap's
#     model source (PARTS, PARAMS, UNITS, ASSEMBLY), each a complete source that the tests run
#     through Haskap's CAD check. None is keyed to a particular task.
# The index is SQLite FTS5 (BM25 over title, keywords and text; the tokenizer of
# harness.context.project_index), in <CAD tools>/reference/, with the marker written last. It
# belongs to one CAD tools folder (the pinned versions), so a changed pin builds a new one;
# changed recipes or builder make it stale until ./setup.sh builds it again. Lexical search
# only: no embedding model is installed (none would be local, small and permissively licensed
# with all its parts), and the entries name their techniques in words.
# Queries are untrusted words: letters and digits only reach MATCH; results and pages are
# bounded.

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path

FORMAT = 1
DIR = "reference"
DB = "reference.sqlite3"
MANIFEST = "manifest.json"
MARKER = ".haskap-reference"
# In the CAD tools folder: the upstream documentation and examples copied from the pinned
# source distribution (harness.cad.install.copy_upstream).
UPSTREAM = "upstream"
UPSTREAM_DOCS = ("index", "getting-started", "concepts", "sketches", "parts", "features",
                 "selecting", "analysis", "files", "surfaces", "deform", "sheet-metal", "kernel")
RECIPES = Path(__file__).with_name("recipes")
KINDS = ("recipe", "example", "doc", "api")
MAX_QUERY = 300
MAX_RESULTS = 10
DEFAULT_RESULTS = 6
SNIPPET_TOKENS = 28
# How much each kind's BM25 score counts when results are ranked: recipes are written for
# Haskap's source and teach whole techniques, an API member answers a narrow question.
KIND_WEIGHT = {"recipe": 1.3, "example": 1.1, "doc": 1.0, "api": 0.8}
# How many candidates per result are ranked again by KIND_WEIGHT.
_POOL = 5
PAGE = 8000
# A section of an upstream page is its own entry when the page is longer than this.
SPLIT_AT = 7000
# Upstream text left out of the index, with why (recorded in the manifest).
OMITTED = (
    ("smlibpy/skill/SKILL.md section 'smlibpy or ClassCAD': it sends the reader to another "
     "product and its MCP server, which Haskap does not offer"),
    ("docs/api.md (mkdocstrings stubs: the API reference is generated from the installed "
     "package instead), docs/examples.md (the same examples as examples/*.py), docs/mcp.md (the "
     "MCP module is removed from the installed package), docs/javascript.md (the JavaScript API "
     "is not installed)"),
    ("the pages, sections and API entries about triangle meshes (MESH_PAGES, MESH_API, the "
     "'mesh' member of every shape): Haskap offers no mesh, and its exports are STEP and the "
     "assembly manifest only"))
# The upstream pages and sections about triangle meshes, left out of the index (entry ids).
MESH_PAGES = frozenset({"doc/skill/references/files/Mesh", "doc/skill/references/files/export_stl",
                        "doc/skill/references/files/export_glb",
                        "doc/skill/references/files/export_obj",
                        "doc/skill/references/files/import_stl", "doc/user/analysis#meshes"})
# The API names about triangle meshes, left out with their members; a shape's "mesh" member too.
MESH_API = frozenset({"Mesh", "tessellate", "export_stl", "export_glb", "export_gltf",
                      "export_obj", "import_stl"})
_STOP = frozenset({"a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "by",
                   "is", "are", "be", "it", "its", "at", "as", "from", "that", "this", "how",
                   "what", "which", "into", "use", "using", "make", "made", "i", "do", "can",
                   "mm", "should", "must", "has", "have"})
_TOKENIZE = "porter unicode61 remove_diacritics 2"
# What Haskap's tools are called where the upstream pages name the smlibpy MCP server's.
HASKAP_NOTES = """# Using this reference in Haskap

Techniques: Haskap tools, cad_run, cad_measure, cad_render, cad_export, source contract
Use for: reading the upstream smlibpy pages, which were written for smlibpy's own MCP server

The upstream smlibpy pages mention the tools of smlibpy's MCP server. In Haskap:

| upstream | in Haskap |
|---|---|
| `run_script`, running a script | cad_run on your cad/model.py (each run is a new confined process; nothing persists between runs) |
| `snapshot(...)`, `show(...)` | cad_render (views and a section from the geometry) |
| measuring in a script | print() in the source, or cad_measure queries |
| `docs`, `describe_method` | this reference: haskap_cad_reference search and read |
| `export_step(...)`, `part.export(...)` | cad_export (and Haskap's CAD check exports the candidate itself) |

The source must end with `PARTS = [...]` (named parts) and may set PARAMS, UNITS and ASSEMBLY;
see the recipe "The model source Haskap runs". It must not write files or call show(). Haskap's
CAD tools hold no font file, so `Text` needs a font the task provides.
"""


# Returns: The text with spaces collapsed, cut to n characters.
def _clip(text: str, n: int) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    return t if len(t) <= n else t[: n - 3].rstrip() + "..."


# Returns: The sha256 hex digest of bytes.
def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Returns: The digest of what the reference is built from besides the CAD tools folder: this
#   module, the API lister and every recipe.
def content_key() -> str:
    h = hashlib.sha256(f"format {FORMAT}".encode())
    for p in (Path(__file__), Path(__file__).with_name("api_dump.py"),
              *sorted(RECIPES.glob("*.md"))):
        h.update(p.name.encode() + b"\0")
        try:
            h.update(p.read_bytes())
        except OSError:
            h.update(b"")
    return h.hexdigest()


# Returns: The CAD tools folder's own marker (the digest of its pins), "" when unreadable.
def _pins(home: Path) -> str:
    from harness.runtime import toolchains

    try:
        return (Path(home) / toolchains.MARKER).read_text().strip()
    except OSError:
        return ""


# Returns: The marker text a reference built in the CAD tools folder home carries: the
#   folder's pins (_pins) and content_key().
def _key(home: Path) -> str:
    return f"{_pins(home)} {content_key()}"


# ------------------------------------------------------------------ recipes and pages

# One recipe file parsed: {"id", "title", "keywords", "text", "code", "checks"}.
# Errors: ValueError when it has no title, no Techniques line or no python code block.
def parse_recipe(path: Path) -> dict:
    text = Path(path).read_text()
    title = re.search(r"^# (.+)$", text, re.MULTILINE)
    tech = re.search(r"^Techniques: (.+)$", text, re.MULTILINE)
    use = re.search(r"^Use for: (.+)$", text, re.MULTILINE)
    code = re.findall(r"```python\n(.*?)```", text, re.DOTALL)
    if not title or not tech or not code:
        raise ValueError(f"{Path(path).name}: a recipe needs a '# ' title, a 'Techniques:' line "
                         "and a python code block")
    checks = re.findall(r"^- (.+)$", text.split("\nChecks:\n", 1)[1], re.MULTILINE) \
        if "\nChecks:\n" in text else []
    return {"id": f"recipe/{Path(path).stem}", "title": title.group(1).strip(),
            "keywords": f"{tech.group(1)}; {use.group(1) if use else ''}", "text": text,
            "code": code[-1], "checks": checks}


# Returns: The recipes of harness/cad/recipes, in name order.
def recipes() -> list[dict]:
    return [parse_recipe(p) for p in sorted(RECIPES.glob("*.md"))]


# Splits a Markdown page into (heading, text) sections at its "## " headings outside code
# fences; the text before the first one is the first section (heading "").
def _sections(text: str) -> list[tuple[str, str]]:
    out, head, buf, fenced = [], "", [], False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        if not fenced and line.startswith("## "):
            if "".join(buf).strip():
                out.append((head, "\n".join(buf).strip() + "\n"))
            head, buf = line[3:].strip(), [line]
            continue
        buf.append(line)
    if "".join(buf).strip():
        out.append((head, "\n".join(buf).strip() + "\n"))
    return out


# Returns: The page's title (its first "# " line, else fallback).
def _title(text: str, fallback: str) -> str:
    m = re.search(r"^# (.+)$", text, re.MULTILINE)
    return m.group(1).strip() if m else fallback


# Returns: Entries of one upstream page: the whole page, or one per section when it is longer
#   than SPLIT_AT (each section titled "<page>: <heading>"); none of MESH_PAGES.
def _page_entries(eid: str, text: str, *, source: str, licence: str, keywords: str) -> list[dict]:
    title = _title(text, eid.rsplit("/", 1)[-1])
    if eid in MESH_PAGES:
        return []
    if len(text) <= SPLIT_AT:
        return [{"id": eid, "kind": "doc", "title": title, "keywords": keywords,
                 "source": source, "licence": licence, "text": text, "code": ""}]
    out, seen = [], set()
    for head, body in _sections(text):
        slug = re.sub(r"[^a-z0-9]+", "-", head.lower()).strip("-") or "intro"
        sid, n = f"{eid}#{slug}", 1
        while sid in seen:
            n += 1
            sid = f"{eid}#{slug}-{n}"
        seen.add(sid)
        out.append({"id": sid, "kind": "doc", "title": f"{title}: {head}" if head else title,
                    "keywords": keywords, "source": source, "licence": licence,
                    "text": body, "code": ""})
    return [e for e in out if e["id"] not in MESH_PAGES]


# Returns: The SKILL.md text without OMITTED's section.
def _skill_text(text: str) -> str:
    return re.sub(r"\n## smlibpy or ClassCAD\n.*?(?=\n## )", "\n", text, flags=re.DOTALL)


# ------------------------------------------------------------------ API reference

# Returns: The API entries from api_dump's document: one per exported name (a class lists its
#   members' signatures) and one per class member.
def _api_entries(dump: dict, *, version: str, licence: str) -> list[dict]:
    out = []
    src = f"smlibpy {version}: generated from the installed package"
    for n in dump.get("names") or []:
        name, kind = str(n.get("name")), str(n.get("kind"))
        if name in MESH_API:
            continue
        sig = str(n.get("signature") or "")
        head = f"{name}{sig}" if kind in ("function", "class") else name
        lines = [f"# {head}", "", f"{kind} in {n.get('module')}", "", str(n.get("doc") or "")]
        if n.get("values"):
            lines += ["", "Values:", *(f"- {v}" for v in n["values"])]
        members = [m for m in n.get("members") or [] if m.get("name") != "mesh"]
        if members:
            lines += ["", "Members:"]
            for m in members:
                first = str(m.get("doc") or "").strip().splitlines()[:1]
                lines.append(f"- {m['name']}{m.get('signature') or ''} ({m['kind']}"
                             + (f", from {m['owner']}" if m.get("owner") != name else "") + ")"
                             + (f": {first[0]}" if first else ""))
        out.append({"id": f"api/{name}", "kind": "api", "title": head[:200],
                    "keywords": f"{name} {kind} {' '.join(m['name'] for m in members)}",
                    "source": src, "licence": licence, "text": "\n".join(lines) + "\n",
                    "code": ""})
        for m in members:
            msig = str(m.get("signature") or "")
            mt = f"{name}.{m['name']}{msig}"
            out.append({"id": f"api/{name}.{m['name']}", "kind": "api", "title": mt[:200],
                        "keywords": f"{name} {m['name']} {m['kind']}", "source": src,
                        "licence": licence,
                        "text": f"# {mt}\n\n{m['kind']} of {name} (defined on {m['owner']})\n\n"
                                f"{m.get('doc') or ''}\n", "code": ""})
    return out


# Runs api_dump.py on the CAD tools' Python of home.
# Returns: Its JSON document.
# Errors: RuntimeError naming what failed (the Python missing, a failed run, no JSON).
def api_dump(home: Path) -> dict:
    from harness.runtime.run_env import subprocess_env

    python = Path(home) / "python" / "bin" / "python"
    if not python.exists():
        raise RuntimeError(f"the CAD tools' Python is missing in {home}")
    done = subprocess.run([str(python), "-I", str(Path(__file__).with_name("api_dump.py"))],
                          capture_output=True, text=True, timeout=180, check=False,
                          cwd=str(home), env=subprocess_env(harness_tools=False))
    if done.returncode != 0:
        tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no output"]
        raise RuntimeError(f"listing smlibpy's API failed: {tail[0][:300]}")
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise RuntimeError("listing smlibpy's API printed no JSON") from exc


# ------------------------------------------------------------------ build

# Collects every entry of the reference from the CAD tools folder home.
# Returns: (entries, sources, smlibpy version): entries as dicts {"id", "kind", "title",
#   "keywords", "source", "licence", "text", "code"}; sources as the manifest's "sources" list.
# Errors: RuntimeError from api_dump; ValueError for a malformed recipe or a package outside
#   home.
def collect(home: Path) -> tuple[list[dict], list[dict], str]:
    home = Path(home)
    dump = api_dump(home)
    version = str(dump.get("version") or "")
    pkg = Path(str(dump.get("package_dir") or "")).resolve()
    if not pkg.is_relative_to((home / "python").resolve()):
        raise ValueError(f"the smlibpy the CAD Python imports is not the one in {home}")
    mit = f"MIT (smlibpy {version}, Copyright (c) 2026 AWV Informatik AG; LICENSE, NOTICE)"
    entries: list[dict] = [{"id": "doc/haskap-notes", "kind": "doc",
                            "title": _title(HASKAP_NOTES, "Haskap notes"),
                            "keywords": "Haskap tools mapping", "source": "Haskap",
                            "licence": "Haskap", "text": HASKAP_NOTES, "code": ""}]
    sources = [{"what": "Haskap's notes and recipes", "path": "harness/cad/recipes",
                "licence": "Haskap", "entries": 0}]
    for r in recipes():
        entries.append({"id": r["id"], "kind": "recipe", "title": r["title"],
                        "keywords": r["keywords"], "source": "Haskap recipe (for Haskap's model "
                        "source; runs through Haskap's CAD check in the tests)",
                        "licence": "Haskap", "text": r["text"], "code": r["code"]})
    sources[0]["entries"] = len(entries)
    skill = pkg / "skill"
    n0 = len(entries)
    for page in sorted(skill.rglob("*.md")) if skill.is_dir() else []:
        rel = page.relative_to(skill).with_suffix("")
        text = page.read_text(errors="replace")
        if str(rel) == "SKILL":
            text = _skill_text(text)
        entries += _page_entries(f"doc/skill/{rel}", text, source=f"smlibpy {version} "
                                 f"(installed package): smlibpy/skill/{rel}.md", licence=mit,
                                 keywords=" ".join(rel.parts))
    sources.append({"what": f"smlibpy {version} documentation for agents (installed package)",
                    "path": "smlibpy/skill", "licence": mit, "entries": len(entries) - n0})
    upstream = home / UPSTREAM
    prov = _json(upstream / "provenance.json")
    sdist = f"{prov.get('sdist', 'the pinned source')} (sha256 {str(prov.get('sha256', ''))[:16]})"
    n0 = len(entries)
    for name in UPSTREAM_DOCS:
        page = upstream / "docs" / f"{name}.md"
        if page.is_file():
            entries += _page_entries(f"doc/user/{name}", page.read_text(errors="replace"),
                                     source=f"smlibpy {version}: docs/{name}.md of {sdist}",
                                     licence=mit, keywords=name.replace("-", " "))
    for ex in sorted((upstream / "examples").glob("*.py")) if (upstream / "examples").is_dir() else []:
        code = ex.read_text(errors="replace")
        doc = re.match(r'\s*"""(.*?)"""', code, re.DOTALL)
        title = (doc.group(1).strip().splitlines()[0] if doc else ex.stem).rstrip(".")
        text = (f"# Example: {title}\n\nUpstream example {ex.name} (a complete script with a "
                "`model()` function). In Haskap's cad/model.py keep `model()` and replace the "
                "`if __name__ == \"__main__\":` block with `PARTS = [model()]` (or "
                "`PARTS = list(model())` when it returns several parts): the source must not "
                f"export or show.\n\n```python\n{code}```\n")
        entries.append({"id": f"example/{ex.stem}", "kind": "example", "title": f"Example: {title}",
                        "keywords": f"{ex.stem} example complete model", "licence": mit,
                        "source": f"smlibpy {version}: examples/{ex.name} of {sdist}",
                        "text": text, "code": code})
    sources.append({"what": f"smlibpy {version} user documentation and examples (source "
                    "distribution)", "path": f"{UPSTREAM}/docs, {UPSTREAM}/examples",
                    "licence": mit, "sdist": prov, "entries": len(entries) - n0})
    n0 = len(entries)
    entries += _api_entries(dump, version=version, licence=mit)
    sources.append({"what": f"smlibpy {version} API reference, generated from the installed "
                    "package (names, signatures, docstrings)",
                    "path": f"python/{pkg.relative_to((home / 'python').resolve())}",
                    "licence": mit, "entries": len(entries) - n0})
    return entries, sources, version


# Returns: A JSON file as a dict ({} when missing or not an object).
def _json(path: Path) -> dict:
    try:
        got = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# Writes the index of entries into db (a new file).
# Errors: RuntimeError when this Python's SQLite has no FTS5; sqlite3.Error.
def _write_db(db: Path, entries: list[dict], version: str) -> None:
    from harness.context.project_index import _fts5_available

    if not _fts5_available():
        raise RuntimeError("this Python's SQLite has no FTS5, which the CAD reference needs")
    con = sqlite3.connect(str(db))
    try:
        con.executescript(f"""
            CREATE TABLE entries(rowid INTEGER PRIMARY KEY, id TEXT UNIQUE, kind TEXT,
                title TEXT, keywords TEXT, source TEXT, licence TEXT, version TEXT, text TEXT,
                code TEXT);
            CREATE VIRTUAL TABLE entries_fts USING fts5(title, keywords, text,
                content='entries', content_rowid='rowid', tokenize='{_TOKENIZE}');
        """)
        con.executemany(
            "INSERT INTO entries(id, kind, title, keywords, source, licence, version, text, code)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(e["id"], e["kind"], e["title"], e["keywords"], e["source"], e["licence"],
              version, e["text"], e["code"]) for e in entries])
        con.execute("INSERT INTO entries_fts(rowid, title, keywords, text) "
                    "SELECT rowid, title, keywords, text FROM entries")
        con.commit()
    finally:
        con.close()


# Builds the reference of the CAD tools folder home into dest (default home/DIR): the index,
# the manifest, smlibpy's LICENSE and NOTICE, the marker last. Replaces an earlier one whole.
# Returns: The manifest.
# Errors: RuntimeError, ValueError (collect, _write_db); OSError.
def build(home: Path, dest: Path | None = None) -> dict:
    home = Path(home)
    dest = Path(dest) if dest is not None else home / DIR
    entries, sources, version = collect(home)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=dest.parent, prefix=f".{dest.name}-"))
    tmp.chmod(0o755)
    try:
        _write_db(tmp / DB, entries, version)
        for name in ("LICENSE", "NOTICE"):
            src = home / UPSTREAM / name
            if src.is_file():
                shutil.copyfile(src, tmp / f"{name}.smlibpy")
        counts: dict[str, int] = {}
        for e in entries:
            counts[e["kind"]] = counts.get(e["kind"], 0) + 1
        manifest = {"format": FORMAT, "smlibpy": version, "entries": len(entries),
                    "kinds": counts, "sources": sources, "omitted": list(OMITTED),
                    "licence_files": sorted(p.name for p in tmp.glob("*.smlibpy")),
                    "key": _key(home), "db_sha256": _sha((tmp / DB).read_bytes())}
        (tmp / MANIFEST).write_text(json.dumps(manifest, indent=1) + "\n")
        (tmp / MARKER).write_text(manifest["key"] + "\n")
        old = None
        if dest.exists():
            old = dest.with_name(f".{dest.name}-old-{os.getpid()}")
            shutil.rmtree(old, ignore_errors=True)
            dest.rename(old)
        tmp.rename(dest)
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return manifest


# ------------------------------------------------------------------ state, search, read

# Returns: The index file of the installed CAD tools' reference, or None: it exists and its
#   marker belongs to that folder's pins (it may be stale: state()).
def find(home: Path | None = None) -> Path | None:
    if home is None:
        from harness.cad import runtime

        rt = runtime.find()
        if rt is None:
            return None
        home = rt.home
    ref = Path(home) / DIR
    try:
        marker = (ref / MARKER).read_text().split()
    except OSError:
        return None
    if not marker or marker[0] != _pins(Path(home)) or not (ref / DB).is_file():
        return None
    return ref / DB


# Says whether the reference of the CAD tools folder home is there and current.
# Returns: {"state": "ready"|"stale"|"missing", "entries": int, "smlibpy": str, "detail": str}.
#   stale: built for these CAD tools from other recipes or another builder (still usable).
def state(home: Path) -> dict:
    db = find(home)
    if db is None:
        return {"state": "missing", "entries": 0, "smlibpy": "",
                "detail": "CAD reference: missing. ./setup.sh builds it."}
    man = _json(db.parent / MANIFEST)
    current = (db.parent / MARKER).read_text().strip() == _key(Path(home))
    n, ver = int(man.get("entries") or 0), str(man.get("smlibpy") or "")
    if not current:
        return {"state": "stale", "entries": n, "smlibpy": ver,
                "detail": f"CAD reference: out of date ({n} entries for smlibpy {ver}). "
                          "./setup.sh builds it again."}
    return {"state": "ready", "entries": n, "smlibpy": ver,
            "detail": f"CAD reference: ready ({n} entries for smlibpy {ver})."}


# Returns: The query's search words: letters and digits, lowercased, without common words,
#   at most 24 (harness.context.project_index._clean_terms), from at most MAX_QUERY
#   characters.
def terms(query: str) -> list[str]:
    from harness.context.project_index import _clean_terms

    words = _clean_terms(re.split(r"[\s/_.,;:()\[\]-]+", str(query or "")[:MAX_QUERY]))
    return [w for w in words if w not in _STOP][:24]


# Returns: A read-only connection to the index db.
def _open(db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{Path(db)}?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    return con


# Searches the reference.
# Inputs: query is untrusted words; kind is one of KINDS or "any"; limit is capped at
#   MAX_RESULTS; db is the index (default find()).
# Returns: {"ok": True, "results": [{"id", "kind", "title", "source", "version", "snippet"}],
#   "terms": [...]} best first, or {"ok": False, "error"} (no reference, no search words).
def search(query: str, *, kind: str = "any", limit: int = DEFAULT_RESULTS,
           db: Path | None = None) -> dict:
    db = db if db is not None else find()
    if db is None:
        return {"ok": False, "error": "The CAD reference is not installed here: ./setup.sh "
                                      "builds it with the CAD tools."}
    words = terms(query)
    if not words:
        return {"ok": False, "error": "Give some words to search for (what you want to model "
                                      "or the API name)."}
    limit = max(1, min(int(limit or DEFAULT_RESULTS), MAX_RESULTS))
    match = " OR ".join(f'"{w}"' for w in words)
    sql = ("SELECT e.id, e.kind, e.title, e.source, e.version, "
           f"snippet(entries_fts, 2, '[', ']', ' ... ', {SNIPPET_TOKENS}) AS snip, "
           "bm25(entries_fts, 4.0, 4.0, 1.0) AS score FROM entries_fts "
           "JOIN entries e ON e.rowid = entries_fts.rowid WHERE entries_fts MATCH ? ")
    args: list = [match]
    if kind in KINDS:
        sql += "AND e.kind = ? "
        args.append(kind)
    sql += "ORDER BY score LIMIT ?"
    args.append(limit * _POOL)
    # API names the query spells exactly come first: a name with a capital, a dot or an
    # underscore (Part.fillet, PolarLocations, export_step), or a query that is one name.
    found = re.findall(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?", str(query)[:MAX_QUERY])
    names = [f"api/{n}" for n in dict.fromkeys(found)
             if len(found) == 1 or n != n.lower() or "." in n or "_" in n][:8]
    con = _open(db)
    try:
        rows = con.execute(sql, args).fetchall()
        exact = [] if kind not in ("any", "api") else con.execute(
            "SELECT id, kind, title, source, version, substr(text, 1, 600) AS snip, 0.0 AS score "
            f"FROM entries WHERE id IN ({','.join('?' * len(names))})", names).fetchall() \
            if names else []
    finally:
        con.close()
    ranked = sorted(rows, key=lambda r: float(r["score"]) * KIND_WEIGHT.get(r["kind"], 1.0))
    seen: set[str] = set()
    out = []
    for r in [*exact, *ranked]:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        out.append({"id": r["id"], "kind": r["kind"], "title": _clip(r["title"], 160),
                    "source": _clip(r["source"], 200), "version": r["version"],
                    "snippet": _clip(r["snip"], 420)})
    return {"ok": True, "terms": words, "results": out[:limit]}


# Reads one entry, a page of PAGE characters at a time.
# Inputs: eid is an id search returned (untrusted: only looked up, never a path); page from 1.
# Returns: {"ok": True, "id", "kind", "title", "source", "licence", "version", "text", "page",
#   "pages"} or {"ok": False, "error"}.
def read(eid: str, *, page: int = 1, db: Path | None = None) -> dict:
    db = db if db is not None else find()
    if db is None:
        return {"ok": False, "error": "The CAD reference is not installed here: ./setup.sh "
                                      "builds it with the CAD tools."}
    eid = str(eid or "").strip()[:200]
    con = _open(db)
    try:
        row = con.execute("SELECT * FROM entries WHERE id = ?", (eid,)).fetchone()
    finally:
        con.close()
    if row is None:
        return {"ok": False, "error": f"There is no entry {eid!r}: use an id that search "
                                      "returned."}
    text = str(row["text"])
    pages = max(1, -(-len(text) // PAGE))
    page = max(1, min(int(page or 1), pages))
    return {"ok": True, "id": row["id"], "kind": row["kind"], "title": row["title"],
            "source": row["source"], "licence": row["licence"], "version": row["version"],
            "text": text[(page - 1) * PAGE: page * PAGE], "page": page, "pages": pages}


# Returns: Every entry of an index as dicts (id, kind, title, code), for the tests.
def entries(db: Path) -> list[dict]:
    con = _open(db)
    try:
        return [dict(r) for r in con.execute("SELECT id, kind, title, code, source FROM entries")]
    finally:
        con.close()
