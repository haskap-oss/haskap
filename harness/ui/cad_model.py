# harness/ui/cad_model.py
# Purpose: The run page's Model view: the CAD check's model of a candidate, its evidence, and what belongs to an older candidate.
# Used by: harness.ui.server (GET /api/run/<id>/model, /model/viewer, /model/file, /model/download
#   and the model frame's files under /cad-frame/).
#
# Read only. The model shown is the one the CAD check bound to a candidate (harness.cad.check:
# <run>/cad/<commit[:12]>/validation.json and its exports): its viewer data is made by the CAD
# kernel from that exact export (harness.specialists.cad_viewer, the export's digest checked),
# in a confined process that writes only its own scratch folder; this module writes nothing.
# Every item is labelled with the candidate it belongs to. The current candidate is the one the
# page names; when the newest model, a preview, a measurement or a reviewer's capture belongs to
# another candidate, it is marked stale, never shown as the current candidate's. The files the
# check bound to a candidate (its STEP files and assembly manifest) are downloaded through the record
# they belong to, for the commit that record is bound to, each file's digest checked again.
# The frame (cad_frame/) is the viewer page the run page embeds: served from fixed files with a
# policy of its own (FRAME_POLICY), it is sent the viewer data by the run page and needs no
# session.

from __future__ import annotations

import hashlib
import re
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRAME = HERE / "cad_frame"
# The frame's own files (and three-cad-viewer's two, from the CAD runtime), by name.
_FRAME_FILES = {"index.html": "text/html; charset=utf-8", "frame.js": "text/javascript",
                "viewer.js": "text/javascript"}
_TCV_FILES = {"tcv/three-cad-viewer.esm.min.js": "text/javascript",
              "tcv/three-cad-viewer.css": "text/css"}
# The frame may load only its own files, draw images from data and blob URLs, and be embedded
# only by this server's own page.
FRAME_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'none'; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'self'")
# The reviewer's record of captures and measurements (harness.agents.cad_view_tool.CAPTURES).
CAPTURES = "cad-views.json"
# Viewer data made for the page, by (record folder, export digest); a few kept.
_DATA: dict[tuple[str, str], bytes] = {}
_DATA_LOCK = threading.Lock()
_DATA_KEEP = 4
# The largest file the Model view downloads.
_DOWNLOAD_MAX = 200 << 20
# What each kind of bound file is, as the Model view says it.
_KIND_WORDS = {"cad-model": "STEP, exact geometry", "cad-assembly": "assembly: parts and hierarchy"}


# Returns a frame file's bytes and content type, or None for a name not served.
def frame_file(name: str) -> tuple[bytes, str] | None:
    from harness.specialists import cad_viewer

    if name in _FRAME_FILES:
        return (FRAME / name).read_bytes(), _FRAME_FILES[name]
    if name in _TCV_FILES:
        tcv = cad_viewer.viewer_assets()
        if tcv is not None:
            return (tcv / name[len("tcv/"):]).read_bytes(), _TCV_FILES[name]
    return None


# Returns the CAD check records of a run whose files are as the check left them
# (harness.cad.check.bound), newest first: [{"key" (folder name), "dir", "record"}], and how many
# records were left out because a file changed since.
def records(run_dir: Path) -> tuple[list[dict], int]:
    from harness.cad import check
    from harness.specialists import cad_viewer

    out, altered = [], 0
    for f in (Path(run_dir) / "cad").glob(f"*/{check.RECORD}"):
        commit = str((cad_viewer.read_json(f).get("candidate") or {}).get("commit") or "")
        rec = check.bound(Path(run_dir), commit)
        if rec is None:
            altered += bool(commit)
            continue
        out.append({"key": f.parent.name, "dir": f.parent, "record": rec,
                    "mtime": f.stat().st_mtime})
    return sorted(out, key=lambda r: r["mtime"], reverse=True), altered


# Returns a candidate's short label: its id, else its commit's first 12 characters.
def _label(cand: dict) -> str:
    return str(cand.get("id") or str(cand.get("commit") or "")[:12] or "unknown")


# Says whether cand is the current candidate: the same id (and commit, when the page gave one),
# or, when the page gave a commit, the same commit (a loop names a candidate's build
# "candidate-a-b1" where the run's page names the candidate "candidate-a").
def _is(cand: dict, current: str, commit: str) -> bool:
    if commit and str(cand.get("commit") or "") == commit:
        return True
    return bool(current) and str(cand.get("id") or "") == current and not commit


# Returns: The commit of the run's current candidate current as its loop records it (the latest
#   loop state's current candidate, when its id is current or one of its builds,
#   "<current>-b<n>"); "" otherwise. Read only.
def _loop_commit(run_dir: Path, current: str) -> str:
    from harness.loop import state

    try:
        cur = ((state.latest(run_dir) or {}).get("artifacts") or {}).get("current") or {}
    except Exception:  # noqa: BLE001 - no readable loop state: nothing to match by
        return ""
    cid = str(cur.get("candidate_id") or "")
    if current and (cid == current or re.fullmatch(re.escape(current) + r"-b\d+", cid)):
        return str(cur.get("commit") or "")
    return ""


# Returns the files of a CAD check record a person may download: its exports (the named
# multi-body assembly.step, one STEP file per part, assembly.json; no other kind), each bound
# to the record by its digest: [{"path" (in the record folder),
# "name", "file" (the name it is saved as: "<candidate>-<name>"), "kind", "what", "bytes",
# "sha256"}].
def downloads(rec: dict) -> list[dict]:
    files = rec.get("files") or {}
    out = []
    for x in rec.get("exports") or []:
        rel = str(x.get("path") or "") if isinstance(x, dict) else ""
        if rel and x.get("kind") in _KIND_WORDS and files.get(rel) \
                and files.get(rel) == x.get("sha256"):
            out.append({"path": rel, "kind": str(x.get("kind") or ""), "bytes": x.get("bytes"),
                        "sha256": files[rel]})
    label = _label(rec.get("candidate") or {})
    for d in out:
        d["name"] = d["path"].removeprefix("exports/")
        # Joined, not str.replace: the UI's read-only AST test takes any .replace() call for
        # Path.replace.
        d["file"] = f"{label}-{'-'.join(d['name'].split('/'))}"
        d["what"] = ("all parts as named bodies, " if d["name"] == "assembly.step" else "") \
            + _KIND_WORDS.get(d["kind"], d["kind"])
    return out


# Returns a bound file of the CAD check record key for download: only a file downloads() lists,
# only when the page asks for it as the commit the record is bound to, its bytes' digest the
# record's, inside the record folder. Read only.
# Returns: (200, bytes) or (404, {"error"}).
def download(run_dir: Path, key: str, commit: str, rel: str) -> tuple[int, bytes | dict]:
    no = {"error": "no such file of this candidate's CAD check"}
    found = next((r for r in records(run_dir)[0] if r["key"] == key), None)
    cand = (found or {}).get("record", {}).get("candidate") or {}
    if found is None or not commit or str(cand.get("commit") or "") != commit:
        return 404, no
    item = next((d for d in downloads(found["record"]) if d["path"] == rel), None)
    target = found["dir"] / rel if item else None
    if target is None or target.is_symlink() or not target.is_file() \
            or found["dir"].resolve() not in target.resolve().parents \
            or target.stat().st_size > _DOWNLOAD_MAX:
        return 404, no
    data = target.read_bytes()
    if hashlib.sha256(data).hexdigest() != item["sha256"]:
        return 404, no
    return 200, data


# Returns the reviewers' captures and measurements in a run: their records (CAPTURES) under the
# run's loop records, each item with its candidate and whether it is the current one's.
def _reviews(run_dir: Path, current: str, commit: str) -> tuple[list[dict], list[dict]]:
    from harness.specialists import cad_viewer

    caps, meas = [], []
    for f in sorted((Path(run_dir) / "loop").rglob(CAPTURES)) if (Path(run_dir) / "loop").is_dir() else []:
        doc = cad_viewer.read_json(f)
        cand = doc.get("candidate") or {}
        here = _is(cand, current, commit)
        rel = f.parent.relative_to(run_dir).as_posix()
        for c in doc.get("captures") or []:
            caps.append({"id": c.get("id"), "name": c.get("name"), "note": c.get("note"),
                         "file": f"{rel}/{c.get('path')}", "candidate": _label(cand),
                         "stale": not here})
        for m in doc.get("measurements") or []:
            meas.append({**{k: m.get(k) for k in ("what", "of", "value", "units")},
                         "candidate": _label(cand), "stale": not here})
    return caps, meas


# The Model view of a run for the current candidate (the page's final candidate: its id, and its
# commit when known).
# Returns: {"state": "none" (no CAD check in this run) | "current" | "stale" (the newest model
#   is another candidate's) | "altered" (every record's files changed since the check), "current", "model": the record shown {key, candidate, label,
#   state, checks, criteria, parts, pairs, exports, downloads (downloads()), previews} | None, "others": [{key, label,
#   state}], "altered" (records left out: a file changed since the check),
#   "captures", "measurements" (the reviewers', each with candidate and stale), "viewer":
#   {"available", "why"}}.
def view(run_dir: Path, current: str, commit: str = "") -> dict:
    from harness.specialists import cad_viewer

    recs, altered = records(run_dir)
    # The page names the candidate; its commit, when the page has none, is the loop's.
    commit = commit or _loop_commit(run_dir, current)
    out = {"state": "altered" if altered else "none", "current": current, "model": None,
           "others": [], "altered": altered, "captures": [], "measurements": [],
           "viewer": {"available": False, "why": ""}}
    if not recs:
        return out
    out["captures"], out["measurements"] = _reviews(run_dir, current, commit)
    missing = cad_viewer.missing()
    out["viewer"] = {"available": not missing, "why": "; ".join(missing)}
    mine = next((r for r in recs if _is(r["record"].get("candidate") or {}, current, commit)), None)
    shown = mine or recs[0]
    rec, cand = shown["record"], shown["record"].get("candidate") or {}
    # The kernel's measurements of the re-opened exports (harness.cad.check: measurements.json).
    measured = cad_viewer.read_json(shown["dir"] / str(rec.get("measurements") or "")) \
        if isinstance(rec.get("measurements"), str) else {}
    parts = measured.get("parts") or {}
    out["state"] = "current" if mine else "stale"
    out["model"] = {
        "key": shown["key"], "candidate": {k: str(cand.get(k) or "") for k in ("id", "commit", "tree")},
        "label": _label(cand), "state": rec.get("state") or "",
        "checks": [{k: c.get(k) for k in ("id", "label", "ok", "detail")}
                   for c in rec.get("checks") or [] if isinstance(c, dict)],
        "criteria": rec.get("criteria") or {},
        "parts": [{"name": n, **{k: p.get(k) for k in ("volume", "area", "bbox", "solids", "faces",
                                                      "valid")}}
                  for n, p in parts.items() if isinstance(p, dict)],
        "pairs": [{k: x.get(k) for k in ("a", "b", "distance", "overlap")}
                  for x in measured.get("pairs") or [] if isinstance(x, dict)],
        "exports": [{k: x.get(k) for k in ("path", "kind", "sha256", "bytes")}
                    for x in rec.get("exports") or [] if isinstance(x, dict)],
        "downloads": [{**d, "bytes": d["bytes"] if d["bytes"] is not None
                       else _size(shown["dir"] / d["path"])} for d in downloads(rec)],
        "previews": [{"name": v.get("name"), "file": f"cad/{shown['key']}/{v.get('path')}"}
                     for v in rec.get("views") or [] if isinstance(v, dict) and v.get("path")]}
    out["others"] = [{"key": r["key"], "label": _label(r["record"].get("candidate") or {}),
                      "state": r["record"].get("state") or ""} for r in recs if r is not shown]
    return out


# Returns: The size of a file in bytes (None when unreadable).
def _size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


# Returns the viewer data (three-cad-viewer Shapes JSON) of the model in the record folder key:
# made by the CAD kernel from the export the record binds, its digest checked.
# Returns: (200, bytes) or (status, {"error"}).
def viewer_data(run_dir: Path, key: str) -> tuple[int, bytes | dict]:
    from harness.specialists import cad_viewer

    found = next((r for r in records(run_dir)[0] if r["key"] == key), None)
    if found is None:
        return 404, {"error": "no CAD check result with that name in this run"}
    missing = cad_viewer.missing()
    if missing:
        return 409, {"error": "; ".join(missing)}
    cand = found["record"].get("candidate") or {}
    _, want = cad_viewer.model_export(found["record"])
    with _DATA_LOCK:
        hit = _DATA.get((str(found["dir"]), want))
        if hit is not None:
            return 200, hit
        review, said = cad_viewer.open_bound(Path(run_dir), cand)
        if review is None:
            return 409, {"error": said}
        try:
            made = review.ask({"op": "tessellate", "out": str(review.work / "kernel" / "viewer.json"),
                               "root": review.root})
            if not made.get("ok"):
                return 422, {"error": f"the model could not be prepared for viewing: {made.get('error')}"}
            data = Path(made["path"]).read_bytes()
        except cad_viewer.ViewerError as exc:
            return 422, {"error": str(exc)}
        finally:
            review.close()
        while len(_DATA) >= _DATA_KEEP:
            _DATA.pop(next(iter(_DATA)))
        _DATA[(str(found["dir"]), want)] = data
        return 200, data


# Returns the exact part hit by a frame camera ray, through the candidate-bound CAD worker.
def pick(run_dir: Path, key: str, ray: dict, state: dict) -> tuple[int, dict]:
    from harness.specialists import cad_viewer

    found = next((r for r in records(run_dir)[0] if r["key"] == key), None)
    if found is None:
        return 404, {"error": "no CAD check result with that name in this run"}
    try:
        origin = [float(x) for x in ray.get("origin") or ()]
        direction = [float(x) for x in ray.get("direction") or ()]
        if len(origin) != 3 or len(direction) != 3:
            raise ValueError
    except (TypeError, ValueError):
        return 422, {"error": "the pick needs a three-dimensional camera ray"}
    review, said = cad_viewer.open_bound(Path(run_dir), found["record"].get("candidate") or {})
    if review is None:
        return 409, {"error": said}
    try:
        section = state.get("section")
        shown = [n for n, on in (state.get("shown") or {}).items() if on]
        hit = review.ask({"op": "raycast", "origin": origin, "direction": direction,
                          "parts": shown, "clip": [section] if section else []})
        if not hit.get("ok"):
            return 422, {"error": str(hit.get("error") or "the pick could not be resolved")}
        return 200, {"hit": bool(hit.get("hit")), "part": str(hit.get("part") or ""),
                     "point": hit.get("point"), "normal": hit.get("normal")}
    except cad_viewer.ViewerError as exc:
        return 422, {"error": str(exc)}
    finally:
        review.close()


# Returns a picture of the Model view (a CAD check's preview or a reviewer's capture) by its
# path in the run's records, or None for anything else: only PNG files in the run's CAD check
# folders, or in a folder that holds a reviewer's record (CAPTURES).
def picture(run_dir: Path, rel: str) -> bytes | None:
    root = Path(run_dir).resolve()
    target = (root / str(rel or "")).resolve()
    if not rel or root not in target.parents or target.suffix != ".png" or not target.is_file():
        return None
    in_cad = target.is_relative_to(root / "cad")
    in_review = (target.is_relative_to(root / "loop")
                 and any((p / CAPTURES).is_file() for p in target.parents
                         if p.is_relative_to(root / "loop")))
    if not (in_cad or in_review) or target.stat().st_size > 20 << 20:
        return None
    return target.read_bytes()


# Answers GET /api/run/<id>/<tail> for the Model view.
# Returns: (status, body, content type): a dict body ("json") is sent as JSON; bytes as they are.
def route(run_dir: Path, tail: str, query: dict) -> tuple[int, dict | bytes, str]:
    q = {k: (v[0] if isinstance(v, list) and v else v) for k, v in query.items()}
    if tail == "model":
        return 200, view(run_dir, str(q.get("candidate") or ""), str(q.get("commit") or "")), "json"
    if tail == "model/viewer":
        status, body = viewer_data(run_dir, str(q.get("record") or ""))
        return status, body, "application/json"
    if tail == "model/file":
        data = picture(run_dir, str(q.get("path") or ""))
        if data is None:
            return 404, {"error": "no such picture in this run's model records"}, "json"
        return 200, data, "image/png"
    if tail == "model/download":
        status, body = download(run_dir, str(q.get("record") or ""), str(q.get("commit") or ""),
                                      str(q.get("path") or ""))
        return status, body, ("application/octet-stream" if status == 200 else "json")
    return 404, {"error": "no such model route"}, "json"
