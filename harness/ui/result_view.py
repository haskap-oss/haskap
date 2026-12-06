# harness/ui/result_view.py
# Purpose: What a run produced, for the run page's Results viewers: each output a catalog entry
#   recorded, the viewer that shows it (report, diff, image, audio, video, findings table, JSON,
#   slide deck or 3D model download, a web or game build in a sandboxed frame), and its bytes.
# Used by: harness.ui.entries_routes (GET /api/run/<id>/results, /api/run/<id>/result, POST
#   /api/run/<id>/result-frame) and harness.ui.server (GET /result-frame/<token>/<path>);
#   harness.ui.workspace_routes (the viewer and content type of a file of Haskap's workspace).
#
# Read only. The outputs are the ones the run recorded in its audit log (adapter_finished:
# name, artifact kind, path inside the run folder, sha256); nothing in a request names a file
# outside them. A file is served only from inside the run folder (symbolic links resolved and
# refused when they lead out), only when its digest still matches the one recorded, at most
# MAX_BYTES, with a fixed content type by suffix and a policy that runs nothing. HTML is never
# served on the app's own address: a web or game build is opened in a frame on
# /result-frame/<token>/, where the token is random, made for one output only by a signed-in
# request, read only, and expires after FRAME_TTL; every frame response carries a sandboxing
# policy (FRAME_POLICY: an opaque origin, no network, no forms, no navigation of the page), so
# the build cannot reach the app, the owner's session or anything else.

from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
from pathlib import Path, PurePosixPath

# The largest file served (as the run page's artifact route).
MAX_BYTES = 50 * 1024 * 1024
# How long a frame token lasts, in seconds.
FRAME_TTL = 15 * 60
# The policy of every file served in a result frame: its own files and inline code only (and
# WebAssembly, which a game engine's web build is), no requests anywhere but its own folder
# (frame_policy), an opaque origin (sandbox without allow-same-origin: no storage, no service
# worker), no forms, popups or navigation of the page around it; embeddable by this server's
# page only.
_FRAME_POLICY = ("sandbox allow-scripts; default-src 'none'; "
                 "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; "
                 "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                 "media-src 'self' data: blob:; font-src 'self' data:; connect-src {connect}; "
                 "base-uri 'none'; form-action 'none'; frame-ancestors 'self'")
FRAME_POLICY = _FRAME_POLICY.format(connect="'none'")
# A frame token as frame_for makes it.
_TOKEN = re.compile(r"[A-Za-z0-9_-]{20,64}")
# A Host header's value as a policy may name it.
_HOST = re.compile(r"[A-Za-z0-9.\-]+(?::[0-9]{1,5})?|\[[0-9A-Fa-f:.]+\](?::[0-9]{1,5})?")
# The policy of every result file served on the app's address: nothing in it runs.
FILE_POLICY = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"

# Each suffix the viewers know: (viewer, content type served).
SUFFIXES: dict[str, tuple[str, str]] = {
    ".md": ("markdown", "text/plain; charset=utf-8"),
    ".markdown": ("markdown", "text/plain; charset=utf-8"),
    ".txt": ("text", "text/plain; charset=utf-8"),
    ".log": ("text", "text/plain; charset=utf-8"),
    ".csv": ("table", "text/plain; charset=utf-8"),
    ".diff": ("diff", "text/plain; charset=utf-8"),
    ".patch": ("diff", "text/plain; charset=utf-8"),
    ".json": ("json", "application/json"),
    ".sarif": ("findings", "application/json"),
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".gif": ("image", "image/gif"),
    ".webp": ("image", "image/webp"),
    ".svg": ("image", "image/svg+xml"),
    ".mp3": ("audio", "audio/mpeg"),
    ".wav": ("audio", "audio/wav"),
    ".ogg": ("audio", "audio/ogg"),
    ".m4a": ("audio", "audio/mp4"),
    ".flac": ("audio", "audio/flac"),
    ".mp4": ("video", "video/mp4"),
    ".webm": ("video", "video/webm"),
    ".mov": ("video", "video/quicktime"),
    ".pptx": ("slides", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    ".odp": ("slides", "application/vnd.oasis.opendocument.presentation"),
    ".key": ("slides", "application/octet-stream"),
    ".pdf": ("document", "application/pdf"),
    ".glb": ("model3d", "model/gltf-binary"),
    ".gltf": ("model3d", "model/gltf+json"),
    ".stl": ("model3d", "model/stl"),
    ".obj": ("model3d", "model/obj"),
    ".step": ("model3d", "model/step"),
    ".stp": ("model3d", "model/step"),
    ".html": ("web", "text/plain; charset=utf-8"),
    ".htm": ("web", "text/plain; charset=utf-8"),
}
# Content types inside a result frame, by suffix (a web build's own files).
FRAME_TYPES = {".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
               ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
               ".json": "application/json", ".wasm": "application/wasm",
               ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
               ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
               ".mp4": "video/mp4", ".webm": "video/webm", ".woff2": "font/woff2",
               ".woff": "font/woff", ".ttf": "font/ttf", ".txt": "text/plain; charset=utf-8",
               # A Godot web build's data pack.
               ".pck": "application/octet-stream"}
# The viewer of an artifact kind whose files do not say (a folder, an unknown suffix).
KIND_VIEWERS = {"files": "diff", "candidate": "diff", "report": "markdown",
                "document": "markdown", "plan": "markdown", "analysis": "markdown",
                "assessment": "markdown", "data": "json", "findings": "findings",
                "review-findings": "findings", "security-findings": "findings",
                "scan-findings": "findings", "figure": "image", "diagram": "image", "browser-screenshots": "image",
                "paper": "document", "cad-model": "model3d", "3d-model": "model3d",
                "game-build": "web", "image": "image", "pdf": "document", "audio": "audio",
                "video": "video", "deck": "slides", "word": "download"}
# What each viewer is called on the page, in English (viewer_name says it in the page's language).
VIEWER_WORDS = {"markdown": "Report", "text": "Text", "table": "Table", "diff": "Code change",
                "json": "Data", "findings": "Findings", "image": "Image", "audio": "Audio",
                "video": "Video", "slides": "Slide deck", "document": "Document",
                "model3d": "3D model", "web": "Web or game build", "download": "File"}



# Returns: What viewer is called on the page (VIEWER_WORDS) in the language in force; "File" for
#   a viewer it does not know.
def viewer_name(viewer: str) -> str:
    from harness.ui.words import tr

    words = {"markdown": lambda: tr("Report"), "text": lambda: tr("Text"),
             "table": lambda: tr("Table"), "diff": lambda: tr("Code change"),
             "json": lambda: tr("Data"), "findings": lambda: tr("Findings"),
             "image": lambda: tr("Image"), "audio": lambda: tr("Audio"),
             "video": lambda: tr("Video"), "slides": lambda: tr("Slide deck"),
             "document": lambda: tr("Document"), "model3d": lambda: tr("3D model"),
             "web": lambda: tr("Web or game build"), "download": lambda: tr("File")}
    return words.get(viewer, words["download"])()


# Frame tokens: token -> (run directory, the folder served, expiry, the one file served when
# only one is: a single HTML file directly in the run folder).
_FRAMES: dict[str, tuple[Path, Path, float, str]] = {}
_FRAMES_LOCK = threading.Lock()


# The outputs last read per audit log, by its path: ((size, modification time), outputs), so the
# run page's frequent reads do not read a long log again until it changes.
_RECORDED: dict[str, tuple[tuple[int, int], list[dict]]] = {}
_RECORDED_LOCK = threading.Lock()


# Returns: The recorded outputs of every catalog entry that ran in run_dir, in order: [{"entry",
#   "entry_point", "name", "kind", "path", "sha256", "problems"}].
def recorded(run_dir: Path) -> list[dict]:
    path = Path(run_dir) / "audit.jsonl"
    try:
        st = path.stat()
    except OSError:
        return []
    sig = (st.st_size, st.st_mtime_ns)
    with _RECORDED_LOCK:
        got = _RECORDED.get(str(path))
    if got is not None and got[0] == sig:
        return [dict(o) for o in got[1]]
    out = _read_recorded(path)
    with _RECORDED_LOCK:
        if len(_RECORDED) > 512:
            _RECORDED.clear()
        _RECORDED[str(path)] = (sig, out)
    return [dict(o) for o in out]


# Returns: recorded() read from the audit log at path.
def _read_recorded(path: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        raw = read_jsonl(path)
    except (OSError, ValueError):
        return []
    out = []
    for r in raw:
        if not isinstance(r, dict) or r.get("event") != "adapter_finished":
            continue
        for o in r.get("outputs") or []:
            if isinstance(o, dict) and isinstance(o.get("path"), str):
                out.append({"entry": str(r.get("entry_id") or ""),
                            "entry_point": str(r.get("entry_point") or ""),
                            "name": str(o.get("name") or ""), "kind": str(o.get("kind") or ""),
                            "path": o["path"], "sha256": str(o.get("sha256") or ""),
                            "problems": [str(p) for p in r.get("problems") or []]})
    return out


# Returns: The file or folder an output names, inside run_dir, or None when its path is
#   absolute, climbs out, or resolves (through a symbolic link) outside the run folder.
def _inside(run_dir: Path, rel: str) -> Path | None:
    p = PurePosixPath(rel)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        return None
    root = Path(run_dir).resolve()
    found = (root / Path(*p.parts)).resolve()
    if found != root and root not in found.parents:
        return None
    return found


# Returns: The viewer for a file at path of artifact kind ("download" when none knows it). A
#   JSON file of a findings kind, or one shaped like SARIF, is "findings".
def viewer_of(path: Path, kind: str) -> str:
    if path.is_dir():
        if (path / "index.html").is_file():
            return "web"
        return KIND_VIEWERS.get(kind, "download")
    name = path.name.lower()
    if name.endswith(".sarif.json"):
        return "findings"
    viewer = SUFFIXES.get(path.suffix.lower(), ("", ""))[0]
    if viewer == "json" and KIND_VIEWERS.get(kind) == "findings":
        return "findings"
    return viewer or KIND_VIEWERS.get(kind, "download")


# Returns: The sha256 hex digest of a file, read in pieces.
def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# Returns: The run's results for the page: [{"n", "entry", "entry_point", "name", "kind",
#   "viewer", "viewer_name", "file" (its name), "size", "inside" (its path is inside the run
#   folder; one outside is never served), "present", "intact" (its digest
#   still the recorded one; None for a folder), "problems"}].
def results(run_dir: Path) -> list[dict]:
    from harness.entries import kinds as artifacts

    out = []
    for n, o in enumerate(recorded(run_dir)):
        found = _inside(run_dir, o["path"])
        present = found is not None and found.exists()
        viewer = viewer_of(found, o["kind"]) if present else KIND_VIEWERS.get(o["kind"],
                                                                                "download")
        size = found.stat().st_size if present and found.is_file() else None
        intact = None
        if present and found.is_file() and o["sha256"] and (size or 0) <= MAX_BYTES:
            intact = _digest(found) == o["sha256"]
        kind = artifacts.get(o["kind"])
        out.append({"n": n, "entry": o["entry"], "entry_point": o["entry_point"],
                    "name": o["name"], "kind": o["kind"],
                    "kind_name": kind.name if kind is not None else o["kind"],
                    "viewer": viewer, "viewer_name": viewer_name(viewer),
                    "file": found.name if found is not None else "", "size": size,
                    "inside": found is not None, "present": present, "intact": intact,
                    "problems": o["problems"]})
    return out


# Returns: (status, bytes or an error dict, content type, file name) for output n of run_dir:
#   the file itself when it is inside the run folder, still matches its recorded digest and is
#   at most MAX_BYTES. A folder output is not served here (a web build opens in a frame).
def file_of(run_dir: Path, n: int) -> tuple[int, bytes | dict, str, str]:
    from harness.ui.words import tr

    outs = recorded(run_dir)
    if not 0 <= n < len(outs):
        return 404, {"error": tr("This run recorded no such result.")}, "", ""
    o = outs[n]
    found = _inside(run_dir, o["path"])
    if found is None:
        return 404, {"error": tr("This result is not inside the run's folder, so it is not "
                                 "served.")}, "", ""
    if not found.is_file():
        return 404, {"error": tr("This result is not a file here any more.")
                     if not found.exists() else tr("This result is a folder: open it in its "
                                                    "viewer.")}, "", ""
    if found.stat().st_size > MAX_BYTES:
        return 413, {"error": tr("This result is larger than Haskap shows on the page.")}, "", ""
    data = found.read_bytes()
    if o["sha256"] and hashlib.sha256(data).hexdigest() != o["sha256"]:
        return 409, {"error": tr("This result changed after the run recorded it, so it is not "
                                 "shown.")}, "", ""
    ctype = SUFFIXES.get(found.suffix.lower(), ("", "application/octet-stream"))[1]
    return 200, data, ctype, found.name


# The folder of a run where its decks' slide pictures are kept, one folder per deck version
# (its sha256), made the first time the page asks (harness.documents.decks).
PREVIEWS = "slide-previews"


# Returns: (status, the deck file or an error dict, its recorded sha256) for output n of
#   run_dir when it is a slide deck (.pptx) inside the run folder, still as recorded and at
#   most MAX_BYTES.
def _deck(run_dir: Path, n: int) -> tuple[int, Path | dict, str]:
    from harness.ui.words import tr

    outs = recorded(run_dir)
    if not 0 <= n < len(outs):
        return 404, {"error": tr("This run recorded no such result.")}, ""
    found = _inside(run_dir, outs[n]["path"])
    if found is None or not found.is_file():
        return 404, {"error": tr("This result is not a file in the run's folder.")}, ""
    if found.suffix.lower() != ".pptx":
        return 409, {"error": tr("This result is not a PowerPoint deck.")}, ""
    if found.stat().st_size > MAX_BYTES:
        return 413, {"error": tr("This deck is larger than Haskap shows on the page.")}, ""
    sha = _digest(found)
    if outs[n]["sha256"] and sha != outs[n]["sha256"]:
        return 409, {"error": tr("This result changed after the run recorded it, so it is not "
                                 "shown.")}, ""
    return 200, found, sha


# Returns: (status, {"slides": [{"n", "text"}], "count", "width", "height", "note"}) for
#   output n of run_dir when it is a slide deck: each slide drawn as a picture by Haskap's
#   light preview, confined, once per deck version; or (status, {"error"}).
def slides_of(run_dir: Path, n: int) -> tuple[int, dict]:
    from harness.documents import decks
    from harness.ui.words import tr

    status, found, sha = _deck(run_dir, n)
    if status != 200:
        return status, found
    got = decks.preview(found, Path(run_dir) / PREVIEWS / sha)
    if not got.get("ok"):
        return 422, {"error": str(got.get("error") or tr("Its slides could not be drawn."))}
    # (What the page says of the pictures.)
    note = tr("Haskap's own preview of each slide: its layout, colours, shapes, pictures and "
              "words, not PowerPoint's exact drawing. Download the deck to see it as made.")
    return 200, {"slides": [{"n": s["n"], "text": s.get("text", "")} for s in got["slides"]],
                 "count": got.get("count"), "width": got.get("width"),
                 "height": got.get("height"), "note": note}


# Returns: (status, PNG bytes or an error dict) of slide k (from 1) of output n's preview,
#   made by slides_of.
def slide_picture(run_dir: Path, n: int, k: int) -> tuple[int, bytes | dict]:
    status, found, sha = _deck(run_dir, n)
    if status != 200:
        return status, found
    import json

    from harness.ui.words import tr

    folder = Path(run_dir) / PREVIEWS / sha
    try:
        made = json.loads((folder / "slides.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 404, {"error": tr("This deck's slides are not drawn yet.")}
    files = {s.get("n"): s.get("file") for s in made.get("slides") or []
             if isinstance(s, dict)}
    name = files.get(k)
    if made.get("sha256") != sha or not isinstance(name, str) \
            or not re.fullmatch(r"slide-[0-9]{2,3}\.png", name) or not (folder / name).is_file():
        return 404, {"error": tr("This deck has no such slide picture.")}
    return 200, (folder / name).read_bytes()


# Makes a frame token for output n of run_dir when it is a web or game build (a folder with
#   index.html, or one HTML file).
# Returns: (200, {"url"}) or (404|409, {"error"}).
def frame_for(run_dir: Path, n: int) -> tuple[int, dict]:
    from harness.ui.words import tr

    outs = recorded(run_dir)
    if not 0 <= n < len(outs):
        return 404, {"error": tr("This run recorded no such result.")}
    found = _inside(run_dir, outs[n]["path"])
    if found is None or not found.exists():
        return 404, {"error": tr("This result is not in the run's folder.")}
    if viewer_of(found, outs[n]["kind"]) != "web":
        return 409, {"error": tr("This result is not a web or game build.")}
    if found.is_file():
        if outs[n]["sha256"] and _digest(found) != outs[n]["sha256"]:
            return 409, {"error": tr("This result changed after the run recorded it, so it is "
                                     "not opened.")}
        root, start = found.parent, found.name
    else:
        root, start = found, "index.html"
    # A single file directly in the run folder: that file only, never the run's records.
    only = start if root == Path(run_dir).resolve() else ""
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _FRAMES_LOCK:
        for k in [k for k, v in _FRAMES.items() if v[2] < now]:
            _FRAMES.pop(k, None)
        _FRAMES[token] = (Path(run_dir).resolve(), root, now + FRAME_TTL, only)
    return 200, {"url": f"/result-frame/{token}/{start}", "expires_in": FRAME_TTL}


# Returns: (status, bytes, content type) for a file of a result frame at rest (the part of the
#   address after /result-frame/): the token's folder only, a known suffix, inside the run
#   folder, at most MAX_BYTES. An unknown or expired token, or any other file, is 404.
def frame_file(rest: str) -> tuple[int, bytes, str]:
    token, _, rel = rest.partition("/")
    with _FRAMES_LOCK:
        got = _FRAMES.get(token)
    if got is None or got[2] < time.time() or not rel:
        return 404, b"not found", "text/plain; charset=utf-8"
    run_dir, root, _exp, only = got
    p = PurePosixPath(rel)
    if p.is_absolute() or ".." in p.parts or (only and rel != only):
        return 404, b"not found", "text/plain; charset=utf-8"
    found = (root / Path(*p.parts)).resolve()
    if root not in found.parents or (run_dir != found.parent and run_dir not in found.parents):
        return 404, b"not found", "text/plain; charset=utf-8"
    ctype = FRAME_TYPES.get(found.suffix.lower())
    if ctype is None or not found.is_file() or found.stat().st_size > MAX_BYTES:
        return 404, b"not found", "text/plain; charset=utf-8"
    return 200, found.read_bytes(), ctype


# Returns: The policy of a result frame file at rest (the part of the address after
#   /result-frame/) asked for on host (the request's Host): FRAME_POLICY, with requests allowed
#   to that frame's own folder only (/result-frame/<token>/ on host: a game engine fetches its
#   own .wasm and data files), never anywhere else; none at all when host or the token is not
#   one.
def frame_policy(host: str, rest: str) -> str:
    token = rest.partition("/")[0]
    if not (_HOST.fullmatch(host or "") and _TOKEN.fullmatch(token)):
        return FRAME_POLICY
    return _FRAME_POLICY.format(connect=f"{host}/result-frame/{token}/")


# Returns: The rows of a SARIF log as a findings table: [{"rule", "level", "message",
#   "where"}], or None when data is not SARIF. Used by tests and the page's table.
def sarif_rows(data) -> list[dict] | None:
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        return None
    rows = []
    for run in data["runs"]:
        for r in (run or {}).get("results") or []:
            if not isinstance(r, dict):
                continue
            loc = ((r.get("locations") or [{}])[0] or {}).get("physicalLocation") or {}
            where = str((loc.get("artifactLocation") or {}).get("uri") or "")
            line = (loc.get("region") or {}).get("startLine")
            rows.append({"rule": str(r.get("ruleId") or ""), "level": str(r.get("level") or ""),
                         "message": str((r.get("message") or {}).get("text") or ""),
                         "where": f"{where}:{line}" if where and line else where})
    return rows


__all__ = (
    "FILE_POLICY",
    "FRAME_POLICY",
    "MAX_BYTES",
    "file_of",
    "frame_file",
    "frame_for",
    "frame_policy",
    "results",
    "sarif_rows",
    "slide_picture",
    "slides_of",
    "viewer_of",
)
