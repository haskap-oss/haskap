# harness/cad/reference.py
# Purpose: Local SQLite FTS5 reference for build123d's installed API, checked docs/examples, Haskap recipes and parametric blocks.
# Used by: harness.cad.install, harness.cad.runtime, harness.agents.cad_reference_tool and CAD tests.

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

FORMAT = 2
DIR = "reference"
DB = "reference.sqlite3"
MANIFEST = "manifest.json"
MARKER = ".haskap-reference"
UPSTREAM = "upstream"
RECIPES = Path(__file__).with_name("recipes")
BLOCKS = Path(__file__).with_name("blocks")
KINDS = ("recipe", "example", "doc", "api", "block")
MAX_QUERY = 300
MAX_RESULTS = 10
DEFAULT_RESULTS = 6
SNIPPET_TOKENS = 28
KIND_WEIGHT = {"recipe": 2.5, "block": 2.2, "example": 1.1, "doc": 1.0, "api": 0.25}
_POOL = 5
PAGE = 8000
SPLIT_AT = 7000
MESH_API = frozenset({"mesh", "export_stl", "export_glb", "export_gltf", "export_obj", "import_stl"})
_STOP = frozenset({"a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "by",
                   "is", "are", "be", "it", "its", "at", "as", "from", "that", "this", "how",
                   "what", "which", "into", "use", "using", "make", "made", "i", "do", "can",
                   "mm", "should", "must", "has", "have"})
_TOKENIZE = "porter unicode61 remove_diacritics 2"
HASKAP_NOTES = """# Using this reference in Haskap

Techniques: Haskap tools, cad_run, cad_measure, cad_render, cad_export, source contract, blocks
Use for: mapping build123d examples to Haskap's confined model-source contract

Write `cad/model.py` with build123d. End it with `PARTS = [...]` and set every part's
`.label`; optionally declare `PARAMS`, `UNITS` and `ASSEMBLY`. Parts are valid separate solids
in world coordinates. Do not export, show, write files or use the network: Haskap exports STEP,
the assembly manifest and a parameter-linked SVG/PDF drawing after a successful build.

The `block` entries are importable parametric components. Their examples use the installed
`haskap_cad_blocks` package; also import build123d in your source. Compose blocks and write
custom glue in build123d. Every block declares parameters, units, mounting points and mating
faces. Search by component or standard (`hex bolt ISO 4017`, `L profile`, `snap fit`).

Upstream examples may show geometry, export files or use optional packages. Keep only the
geometry: Haskap owns rendering, export and measurements. `cad_run` starts a new process each
time, so nothing persists between calls. The bundled font files are not installed; give `Text`
a font supplied by the task.
"""


def _clip(text: str, n: int) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= n else text[: n - 3].rstrip() + "..."


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def content_key() -> str:
    h = hashlib.sha256(f"format {FORMAT}".encode())
    paths = [Path(__file__), Path(__file__).with_name("api_dump.py"),
             *sorted(RECIPES.glob("*.md")), *sorted(p for p in BLOCKS.rglob("*") if p.is_file())]
    for path in paths:
        h.update(path.name.encode() + b"\0")
        try:
            h.update(path.read_bytes())
        except OSError:
            h.update(b"")
    return h.hexdigest()


def _pins(home: Path) -> str:
    from harness.runtime import toolchains

    try:
        return (Path(home) / toolchains.MARKER).read_text().strip()
    except OSError:
        return ""


def _key(home: Path) -> str:
    return f"{_pins(home)} {content_key()}"


def parse_recipe(path: Path) -> dict:
    text = Path(path).read_text()
    title = re.search(r"^# (.+)$", text, re.MULTILINE)
    tech = re.search(r"^Techniques: (.+)$", text, re.MULTILINE)
    use = re.search(r"^Use for: (.+)$", text, re.MULTILINE)
    code = re.findall(r"```python\n(.*?)```", text, re.DOTALL)
    if not title or not tech or not code:
        raise ValueError(f"{Path(path).name}: a recipe needs a title, Techniques line and Python block")
    checks = re.findall(r"^- (.+)$", text.split("\nChecks:\n", 1)[1], re.MULTILINE) \
        if "\nChecks:\n" in text else []
    return {"id": f"recipe/{Path(path).stem}", "title": title.group(1).strip(),
            "keywords": f"{tech.group(1)}; {use.group(1) if use else ''}", "text": text,
            "code": code[-1], "checks": checks}


def recipes() -> list[dict]:
    return [parse_recipe(path) for path in sorted(RECIPES.glob("*.md"))]


def block_entries() -> list[dict]:
    registry = json.loads((BLOCKS / "registry.json").read_text(encoding="utf-8"))
    out = []
    for block in registry.get("blocks") or []:
        bid = str(block["id"])
        title = bid.rsplit(".", 1)[-1].replace("_", " ").title()
        params = json.dumps(block.get("parameters") or {}, indent=1)
        code = (f"from build123d import *\n{block.get('example')}\n"
                "PARTS = list(shape.solids())\n"
                "for index, part in enumerate(PARTS, 1):\n"
                "    part.label = f\"{shape.label} · {index}\"\n")
        text = (f"# {title} `{bid}`\n\n{block.get('summary')}\n\n"
                f"When to use: {block.get('when_to_use')}\n\nParameters:\n```json\n{params}\n```\n\n"
                f"Mounting points: {json.dumps(block.get('mounting_points') or [])}\n\n"
                f"Mating faces: {json.dumps(block.get('mating_faces') or [])}\n\n"
                f"Example:\n```python\n{code}```\n")
        out.append({"id": f"block/{bid}", "kind": "block", "title": f"{title} ({bid})",
                    "keywords": f"{bid} {block.get('summary')} {block.get('when_to_use')}",
                    "source": "Haskap parametric block registry", "licence": "Haskap",
                    "text": text, "code": code})
    return out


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


def _title(text: str, fallback: str) -> str:
    match = re.search(r"^# (.+)$", text, re.MULTILINE)
    return match.group(1).strip() if match else fallback


def _page_entries(eid: str, text: str, *, source: str, licence: str, keywords: str) -> list[dict]:
    title = _title(text, eid.rsplit("/", 1)[-1])
    if len(text) <= SPLIT_AT:
        return [{"id": eid, "kind": "doc", "title": title, "keywords": keywords,
                 "source": source, "licence": licence, "text": text, "code": ""}]
    out, seen = [], set()
    for head, body in _sections(text):
        slug = re.sub(r"[^a-z0-9]+", "-", head.lower()).strip("-") or "intro"
        sid, number = f"{eid}#{slug}", 1
        while sid in seen:
            number += 1
            sid = f"{eid}#{slug}-{number}"
        seen.add(sid)
        out.append({"id": sid, "kind": "doc", "title": f"{title}: {head}" if head else title,
                    "keywords": keywords, "source": source, "licence": licence,
                    "text": body, "code": ""})
    return out


def _api_entries(dump: dict, *, version: str) -> list[dict]:
    out = []
    source = f"build123d {version}: generated from the installed package"
    for item in dump.get("names") or []:
        name, kind = str(item.get("name")), str(item.get("kind"))
        if name in MESH_API:
            continue
        signature = str(item.get("signature") or "")
        head = f"{name}{signature}" if kind in ("function", "class") else name
        lines = [f"# {head}", "", f"{kind} in {item.get('module')}", "", str(item.get("doc") or "")]
        if item.get("values"):
            lines += ["", "Values:", *(f"- {value}" for value in item["values"])]
        members = [member for member in item.get("members") or []
                   if member.get("name") not in MESH_API]
        if members:
            lines += ["", "Members:"]
            for member in members:
                first = str(member.get("doc") or "").strip().splitlines()[:1]
                lines.append(f"- {member['name']}{member.get('signature') or ''} ({member['kind']}"
                             + (f", from {member['owner']}" if member.get("owner") != name else "") + ")"
                             + (f": {first[0]}" if first else ""))
        out.append({"id": f"api/{name}", "kind": "api", "title": head[:200],
                    "keywords": f"{name} {kind} {' '.join(m['name'] for m in members)}",
                    "source": source, "licence": "Apache-2.0", "text": "\n".join(lines) + "\n",
                    "code": ""})
        for member in members:
            msig = str(member.get("signature") or "")
            title = f"{name}.{member['name']}{msig}"
            out.append({"id": f"api/{name}.{member['name']}", "kind": "api", "title": title[:200],
                        "keywords": f"{name} {member['name']} {member['kind']}", "source": source,
                        "licence": "Apache-2.0", "text": f"# {title}\n\n{member['kind']} of {name} "
                        f"(defined on {member['owner']})\n\n{member.get('doc') or ''}\n", "code": ""})
    return out


def api_dump(home: Path) -> dict:
    from harness.runtime.run_env import subprocess_env

    python = Path(home) / "python" / "bin" / "python"
    if not python.exists():
        raise RuntimeError(f"the CAD tools' Python is missing in {home}")
    # The caller's environment, with its HOME and XDG folders (what build123d imports keeps a
    # cache under the cache folder; without HOME that is the account's own ~/.cache), one thread.
    env = subprocess_env({**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
                         harness_tools=False)
    done = subprocess.run([str(python), "-I", str(Path(__file__).with_name("api_dump.py"))],
                          capture_output=True, text=True, timeout=180, check=False,
                          cwd=str(home), env=env)
    if done.returncode != 0:
        tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no output"]
        raise RuntimeError(f"listing build123d's API failed: {tail[0][:300]}")
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise RuntimeError("listing build123d's API printed no JSON") from exc


def _json(path: Path) -> dict:
    try:
        got = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def collect(home: Path) -> tuple[list[dict], list[dict], str]:
    home = Path(home)
    dump = api_dump(home)
    version = str(dump.get("version") or "")
    package = Path(str(dump.get("package_dir") or "")).resolve()
    if not package.is_relative_to((home / "python").resolve()):
        raise ValueError(f"the build123d the CAD Python imports is not the one in {home}")
    entries = [{"id": "doc/haskap-notes", "kind": "doc", "title": "Using this reference in Haskap",
                "keywords": "Haskap tools source contract blocks", "source": "Haskap",
                "licence": "Haskap", "text": HASKAP_NOTES, "code": ""}]
    sources = [{"what": "Haskap notes, recipes and parametric blocks", "path": "harness/cad",
                "licence": "Haskap", "entries": 1}]
    for recipe in recipes():
        entries.append({"id": recipe["id"], "kind": "recipe", "title": recipe["title"],
                        "keywords": recipe["keywords"], "source": "Haskap recipe, checked by CAD tests",
                        "licence": "Haskap", "text": recipe["text"], "code": recipe["code"]})
    entries += block_entries()
    sources[0]["entries"] = len(entries)
    upstream = home / UPSTREAM
    provenance = _json(upstream / "provenance.json")
    start = len(entries)
    for folder in ("docs", "examples"):
        for page in sorted((upstream / folder).rglob("*")) if (upstream / folder).is_dir() else []:
            if not page.is_file():
                continue
            rel = page.relative_to(upstream).as_posix()
            text = page.read_text(errors="replace")
            if page.suffix == ".py" and folder == "examples":
                entries.append({"id": f"example/{page.stem}-{len(entries)}", "kind": "example",
                                "title": f"Example: {page.stem}", "keywords": f"{page.stem} build123d example",
                                "source": f"build123d {version}: {rel}", "licence": "Apache-2.0",
                                "text": f"# {page.stem}\n\nAdapt geometry to Haskap's PARTS contract; Haskap owns export.\n\n```python\n{text}```\n",
                                "code": text})
            else:
                entries += _page_entries(f"doc/{rel}", text,
                                         source=f"build123d {version}: {rel}", licence="Apache-2.0",
                                         keywords=page.stem.replace("-", " ").replace("_", " "))
    sources.append({"what": f"build123d {version} checked documentation and examples",
                    "path": f"{UPSTREAM}/docs, {UPSTREAM}/examples", "licence": "Apache-2.0",
                    "sdist": provenance, "entries": len(entries) - start})
    start = len(entries)
    entries += _api_entries(dump, version=version)
    sources.append({"what": f"build123d {version} installed API reference",
                    "path": f"python/{package.relative_to((home / 'python').resolve())}",
                    "licence": "Apache-2.0", "entries": len(entries) - start})
    return entries, sources, version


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
        con.executemany("INSERT INTO entries(id, kind, title, keywords, source, licence, version, text, code)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [(e["id"], e["kind"], e["title"], e["keywords"], e["source"], e["licence"],
                          version, e["text"], e["code"]) for e in entries])
        con.execute("INSERT INTO entries_fts(rowid, title, keywords, text) "
                    "SELECT rowid, title, keywords, text FROM entries")
        con.commit()
    finally:
        con.close()


def build(home: Path, dest: Path | None = None) -> dict:
    home = Path(home)
    dest = Path(dest) if dest is not None else home / DIR
    entries, sources, version = collect(home)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=dest.parent, prefix=f".{dest.name}-"))
    tmp.chmod(0o755)
    try:
        _write_db(tmp / DB, entries, version)
        for name in ("LICENSE", "LICENSE.txt", "NOTICE"):
            source = home / UPSTREAM / name
            if source.is_file():
                shutil.copyfile(source, tmp / (name + ".build123d"))
        counts = {}
        for entry in entries:
            counts[entry["kind"]] = counts.get(entry["kind"], 0) + 1
        manifest = {"format": FORMAT, "build123d": version, "entries": len(entries),
                    "kinds": counts, "sources": sources,
                    "licence_files": sorted(p.name for p in tmp.glob("*.build123d")),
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


def find(home: Path | None = None) -> Path | None:
    if home is None:
        from harness.cad import runtime

        found = runtime.find()
        if found is None:
            return None
        home = found.home
    ref = Path(home) / DIR
    try:
        marker = (ref / MARKER).read_text().split()
    except OSError:
        return None
    pins = _pins(Path(home))
    if not marker or (pins and marker[0] != pins) or (not pins and not marker[0]) \
            or not (ref / DB).is_file():
        return None
    return ref / DB


def state(home: Path) -> dict:
    db = find(home)
    if db is None:
        return {"state": "missing", "entries": 0, "build123d": "",
                "detail": "CAD reference: missing. ./setup.sh builds it."}
    manifest = _json(db.parent / MANIFEST)
    pins = _pins(Path(home))
    marker = (db.parent / MARKER).read_text().strip()
    current = marker == _key(Path(home)) if pins else marker.split()[-1] == content_key()
    count, version = int(manifest.get("entries") or 0), str(manifest.get("build123d") or "")
    if not current:
        return {"state": "stale", "entries": count, "build123d": version,
                "detail": f"CAD reference: out of date ({count} entries for build123d {version}). "
                          "./setup.sh builds it again."}
    return {"state": "ready", "entries": count, "build123d": version,
            "detail": f"CAD reference: ready ({count} entries for build123d {version})."}


def terms(query: str) -> list[str]:
    from harness.context.project_index import _clean_terms

    words = _clean_terms(re.split(r"[\s/_.,;:()\[\]-]+", str(query or "")[:MAX_QUERY]))
    return [word for word in words if word not in _STOP][:24]


def _open(db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{Path(db)}?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    return con


def search(query: str, *, kind: str = "any", limit: int = DEFAULT_RESULTS,
           db: Path | None = None) -> dict:
    db = db if db is not None else find()
    if db is None:
        return {"ok": False, "error": "The CAD reference is not installed here: ./setup.sh builds it."}
    words = terms(query)
    if not words:
        return {"ok": False, "error": "Give words to search for (a component, technique or API name)."}
    limit = max(1, min(int(limit or DEFAULT_RESULTS), MAX_RESULTS))
    match = " OR ".join(f'"{word}"' for word in words)
    sql = ("SELECT e.id, e.kind, e.title, e.source, e.version, "
           f"snippet(entries_fts, 2, '[', ']', ' ... ', {SNIPPET_TOKENS}) AS snip, "
           "bm25(entries_fts, 4.0, 4.0, 1.0) AS score FROM entries_fts "
           "JOIN entries e ON e.rowid = entries_fts.rowid WHERE entries_fts MATCH ? ")
    args = [match]
    if kind in KINDS:
        sql += "AND e.kind = ? "
        args.append(kind)
    sql += "ORDER BY score LIMIT ?"
    args.append(limit * _POOL)
    found = re.findall(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?", str(query)[:MAX_QUERY])
    names = [f"api/{name}" for name in dict.fromkeys(found)
             if len(found) == 1 or name != name.lower() or "." in name or "_" in name][:8]
    con = _open(db)
    try:
        rows = con.execute(sql, args).fetchall()
        exact = [] if kind not in ("any", "api") else con.execute(
            "SELECT id, kind, title, source, version, substr(text, 1, 600) AS snip, 0.0 AS score "
            f"FROM entries WHERE id IN ({','.join('?' * len(names))})", names).fetchall() if names else []
    finally:
        con.close()
    ranked = sorted(rows, key=lambda row: float(row["score"]) * KIND_WEIGHT.get(row["kind"], 1.0))
    seen, out = set(), []
    for row in [*exact, *ranked]:
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        out.append({"id": row["id"], "kind": row["kind"], "title": _clip(row["title"], 160),
                    "source": _clip(row["source"], 200), "version": row["version"],
                    "snippet": _clip(row["snip"], 420)})
    return {"ok": True, "terms": words, "results": out[:limit]}


def read(eid: str, *, page: int = 1, db: Path | None = None) -> dict:
    db = db if db is not None else find()
    if db is None:
        return {"ok": False, "error": "The CAD reference is not installed here: ./setup.sh builds it."}
    eid = str(eid or "").strip()[:200]
    con = _open(db)
    try:
        row = con.execute("SELECT * FROM entries WHERE id = ?", (eid,)).fetchone()
    finally:
        con.close()
    if row is None:
        return {"ok": False, "error": f"There is no entry {eid!r}: use an id that search returned."}
    text = str(row["text"])
    pages = max(1, -(-len(text) // PAGE))
    page = max(1, min(int(page or 1), pages))
    return {"ok": True, "id": row["id"], "kind": row["kind"], "title": row["title"],
            "source": row["source"], "licence": row["licence"], "version": row["version"],
            "text": text[(page - 1) * PAGE:page * PAGE], "page": page, "pages": pages}


def entries(db: Path) -> list[dict]:
    con = _open(db)
    try:
        return [dict(row) for row in con.execute("SELECT id, kind, title, code, source FROM entries")]
    finally:
        con.close()
