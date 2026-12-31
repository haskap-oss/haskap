# harness/host/sites.py
# Purpose: The web page a step of a run built, kept as that step left it, so its Deliverables can show the page
#   itself and not only the files that changed. After a step that worked in the run's working copy, the folder a
#   browser can open (a build's dist, build, out…, or a plain site with its own index.html) is looked for, and
#   when the step changed it, its files are copied into the run's folder (host/sites/<step>). Nothing is built or
#   run for it: a project with no built page has none, and one a step left as it was is not shown as its work.
# Used by: harness.host.graph (_run_entry: before and after each such step), harness.host.deliverables (of),
#   harness.ui.site_view (serves the copy, on an address of its own), tests/host/test_sites.py.

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

DIR = "sites"
RECORD = "site.json"
# The folders a build leaves its page in, and the ones that hold an app of a project of several.
BUILT = ("dist", "build", "out", "_site", "www", "public")
NESTS = ("apps", "packages", "sites", "examples")
SKIPPED = frozenset(("node_modules", "vendor", "target", "__pycache__", "venv"))
# What a page is made of, by suffix, with the type each is served as.
TYPES = {
    ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json",
    ".wasm": "application/wasm", ".txt": "text/plain; charset=utf-8", ".xml": "application/xml",
    ".webmanifest": "application/manifest+json", ".vtt": "text/vtt",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".avif": "image/avif", ".svg": "image/svg+xml", ".ico": "image/x-icon",
    ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".otf": "font/otf",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".m4a": "audio/mp4",
    ".mp4": "video/mp4", ".webm": "video/webm",
    ".glb": "model/gltf-binary", ".gltf": "model/gltf+json",
    **dict.fromkeys((".bin", ".hdr", ".exr", ".ktx2", ".basis", ".drc", ".pck", ".data"), "application/octet-stream"),
}
# The most files of a page and bytes of them all that are kept; a larger one is not shown.
MAX_FILES, MAX_BYTES = 5000, 150 * 1024 * 1024
# A page that a build has still to make: its scripts are sources, or it is a template.
_SOURCES = re.compile(r"""<script[^>]+src=["'](?:/?src/|[^"']+\.(?:tsx?|jsx|vue|svelte)["'])|%PUBLIC_URL%|\{\{|<%""", re.IGNORECASE)
_NODE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,120}")


# Returns: Whether the index.html of folder ``at`` is a page a browser can open as it is (``plain``: it is no
#   build's folder, so a project beside it that has a build of its own is not built yet).
def _ready(at: Path, plain: bool) -> bool:
    page = at / "index.html"
    try:
        if page.is_symlink() or not page.is_file() or _SOURCES.search(page.read_text(encoding="utf-8", errors="replace")[:200_000]):
            return False
        if plain and (at / "package.json").is_file():
            doc = json.loads((at / "package.json").read_text(encoding="utf-8"))
            return "build" not in ((doc.get("scripts") if isinstance(doc, dict) else None) or {})
    except (OSError, ValueError):
        return False
    return True


# Returns: The folders directly in ``at`` that may hold a page or an app (no links, nothing hidden).
def _folders(at: Path) -> list[Path]:
    try:
        return sorted(p for p in at.iterdir() if p.is_dir() and not p.is_symlink()
                      and not p.name.startswith(".") and p.name not in SKIPPED)
    except OSError:
        return []


# Returns: The folder of the page in ``workspace`` a browser can open: a build's, the latest built when there are
#   several, else a plain site's; None for none.
def find(workspace: Path) -> Path | None:
    workspace = Path(workspace)
    tops = _folders(workspace)
    homes = [workspace, *tops, *(p for t in tops if t.name in NESTS for p in _folders(t))]
    built = []
    for home in homes:
        for at in (d for d in _folders(home) if d.name in BUILT):
            # (Some builds put the page a folder or two down: dist/<app>/browser.)
            deeper = [p for a in _folders(at) for p in (a, a / "browser")]
            built += [p for p in (at, at / "client", at / "browser", *deeper)
                      if not p.is_symlink() and _ready(p, False)][:1]
    if built:
        return max(built, key=lambda p: (p / "index.html").stat().st_mtime)
    return next((h for h in homes if _ready(h, True)), None)


# Returns: The files of the page in ``site``: [(path in it, size)], in order; None for one too large to keep.
def _files(site: Path) -> list[tuple[str, int]] | None:
    out, total = [], 0
    for here, dirs, names in os.walk(site, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIPPED)
        for name in sorted(names):
            p = Path(here) / name
            if name.startswith(".") or p.suffix.lower() not in TYPES or p.is_symlink() or not p.is_file():
                continue
            size = p.stat().st_size
            total += size
            out.append((p.relative_to(site).as_posix(), size))
            if len(out) > MAX_FILES or total > MAX_BYTES:
                return None
    return out


# Returns: What tells the page in ``workspace`` as it is now from itself changed, or "" when it has none.
def digest(workspace: Path) -> str:
    site = find(workspace)
    files = _files(site) if site is not None else None
    if not files:
        return ""
    h = hashlib.sha256(site.relative_to(workspace).as_posix().encode())
    for rel, _size in files:
        h.update(b"\0" + rel.encode() + b"\0")
        with (site / rel).open("rb") as fh:
            h.update(hashlib.file_digest(fh, "sha256").digest())
    return h.hexdigest()


# Keeps the page step ``node`` left in ``workspace`` in the run's folder, in place of the one it left before, when it
#   is not the one that was there (``before``: digest, as the step began).
# Returns: Whether it was kept.  Errors: OSError.
def keep(run_dir: Path, node: str, workspace: Path, before: str) -> bool:
    now = digest(workspace)
    site = find(workspace)
    if not now or now == before or site is None or not _NODE.fullmatch(node):
        return False
    files = _files(site) or []
    home = Path(run_dir) / "host" / DIR
    home.mkdir(parents=True, exist_ok=True)
    made = Path(tempfile.mkdtemp(prefix=".new-", dir=home))
    try:
        for rel, _size in files:
            to = made / "files" / rel
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(site / rel, to, follow_symlinks=False)
        (made / RECORD).write_text(json.dumps({
            "digest": now, "from": site.relative_to(workspace).as_posix(), "files": len(files),
            "bytes": sum(s for _r, s in files), "at": round(time.time(), 3)}), encoding="utf-8")
        shutil.rmtree(home / node, ignore_errors=True)
        made.rename(home / node)
    finally:
        shutil.rmtree(made, ignore_errors=True)
    return True


# Keeps the page attempt ``node`` of the two at step ``step`` left (harness.host.race) as the step's, its work
#   being the one that goes on; with none, the step has none.
def adopt(run_dir: Path, node: str, step: str) -> None:
    home = Path(run_dir) / "host" / DIR
    if not _NODE.fullmatch(node) or not _NODE.fullmatch(step):
        return
    shutil.rmtree(home / step, ignore_errors=True)
    if of(run_dir, node) is not None:
        shutil.copytree(home / node, home / step)


# Returns: The page step ``node`` of the run in ``run_dir`` left: {"digest", "from" (its folder in the project),
#   "files", "bytes", "at"}, or None for none.
def of(run_dir: Path, node: str) -> dict | None:
    if not _NODE.fullmatch(node or ""):
        return None
    try:
        doc = json.loads((Path(run_dir) / "host" / DIR / node / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("digest") else None


# Returns: The folder holding the files of the page step ``node`` left (of), which is there.
def folder(run_dir: Path, node: str) -> Path | None:
    at = Path(run_dir) / "host" / DIR / node / "files"
    return at.resolve() if of(run_dir, node) is not None and at.is_dir() else None
