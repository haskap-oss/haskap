# harness/host/sites.py
# Purpose: The web page a step of a run built, kept as that step left it, so its Deliverables can show the page
#   itself and not only the files that changed. After a step that worked in the run's working copy, the folder a
#   browser can open (a build's dist, build, out…, or a plain site with its own index.html) is looked for, and
#   when the step changed it, its files are copied into the run's folder (host/sites/<step>). Nothing is built or
#   run for it: a project with no built page has none, and one a step left as it was is not shown as its work.
# Used by: harness.host.graph (_run_entry: before and after each such step), harness.host.deliverables (of),
#   harness.ui.site_view (serves the copy, on an address of its own), tests/host/test_sites.py.

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

from harness.host import run_files
from harness.platform import native
from harness.runtime import file_lock

# (Looked for, told apart and copied in Rust: harness/platform/shared/native/src/host/sites.rs.)
_native = native.part("sites")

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
_NODE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,120}")


# Returns: What counts as a page, for _native.
def _rules() -> dict:
    return {"built": set(BUILT), "nests": set(NESTS), "skipped": set(SKIPPED), "types": set(TYPES),
            "most_files": MAX_FILES, "most_bytes": MAX_BYTES}


# Returns: The folder of the page in ``workspace`` a browser can open: a build's, the latest built when there are
#   several, else a plain site's; None for none.
def find(workspace: Path) -> Path | None:
    return _native.find(Path(workspace), _rules())


# Returns: What tells the page in ``workspace`` as it is now from itself changed, or "" when it has none.
# Errors: OSError and ValueError (a file's name that is no text).
def digest(workspace: Path) -> str:
    return _native.digest(Path(workspace), _rules())


# Keeps the page step ``node`` left in ``workspace`` in the run's folder, in place of the one it left before, when it
#   is not the one that was there (``before``: digest, as the step began).
# Returns: Whether it was kept.  Errors: digest's.
def keep(run_dir: Path, node: str, workspace: Path, before: str) -> bool:
    if not _NODE.fullmatch(node):
        return False
    home = Path(run_dir) / "host" / DIR
    got = _native.copied(Path(workspace), before, home, _rules())
    if got is None:
        return False
    made, now, at, files, size = got
    try:
        (made / RECORD).write_text(json.dumps({
            "digest": now, "from": at, "files": files, "bytes": size, "at": round(time.time(), 3)}), encoding="utf-8")
        file_lock.rmtree(home / node, ignore_errors=True)
        made.rename(home / node)
    finally:
        file_lock.rmtree(made, ignore_errors=True)
    return True


# Keeps the page attempt ``node`` of the two at step ``step`` left (harness.host.race) as the step's, its work
#   being the one that goes on; with none, the step has none.
def adopt(run_dir: Path, node: str, step: str) -> None:
    home = Path(run_dir) / "host" / DIR
    if not _NODE.fullmatch(node) or not _NODE.fullmatch(step):
        return
    file_lock.rmtree(home / step, ignore_errors=True)
    if of(run_dir, node) is not None:
        shutil.copytree(home / node, home / step)


# Returns: The page step ``node`` of the run in ``run_dir`` left: {"digest", "from" (its folder in the project),
#   "files", "bytes", "at"}, or None for none.
def of(run_dir: Path, node: str) -> dict | None:
    if not _NODE.fullmatch(node or ""):
        return None
    doc = run_files.read_json(Path(run_dir) / "host" / DIR / node / RECORD)
    return doc if isinstance(doc, dict) and doc.get("digest") else None


# Returns: The folder holding the files of the page step ``node`` left (of), which is there.
def folder(run_dir: Path, node: str) -> Path | None:
    at = Path(run_dir) / "host" / DIR / node / "files"
    return at.resolve() if of(run_dir, node) is not None and at.is_dir() else None
