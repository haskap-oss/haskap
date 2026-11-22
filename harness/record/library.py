# harness/record/library.py
# Purpose: Indexes Library files from run, attachment and download records, deduplicated by SHA-256,
#   leaving out an entry replaced by an upload of the same name (replace).
# Used by: harness.ui.library_view, harness.ui.server (uploads of a name already in the Library),
#   storage limits, deletion and tombstone rendering.

from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

from harness.record import artifacts, downloads, jsonl
from harness.runtime import private_json

TOMBSTONES = "library-tombstones.jsonl"
# Library entries replaced by an upload of the same name (replace, replaced).
REPLACED = "library-replaced.jsonl"


def _regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _item(path: Path, *, name: str, kind: str, use: dict, sha256: str = "",
          date: str = "") -> dict:
    if not _regular(path):
        return {}
    from harness.documents.attachments import file_type

    with path.open("rb") as source:
        head = source.read(65536)
    return {"id": sha256 or _sha(path), "sha256": sha256 or _sha(path), "name": name,
            "kind": kind, "size": path.stat().st_size, "date": date or _time(path),
            "path": str(path), "uses": [use], **file_type(name, head)}


def _time(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec="seconds")


def _merge(items: dict[str, dict], row: dict) -> None:
    if not row:
        return
    old = items.get(row["id"])
    if old is None:
        items[row["id"]] = row
        return
    old["uses"].extend(use for use in row["uses"] if use not in old["uses"])
    old["date"] = max(old["date"], row["date"])


def index(runs_roots: list[Path], tickets_root: Path) -> list[dict]:
    items: dict[str, dict] = {}
    for root in runs_roots:
        if not root.is_dir():
            continue
        for run_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            run_id = run_dir.name
            try:
                for artifact in artifacts.listing(run_dir):
                    latest = artifact.get("latest") or {}
                    snapshot = str(latest.get("snapshot") or "")
                    if not snapshot:
                        continue
                    _merge(items, _item(run_dir / snapshot, name=artifact["name"],
                                        kind=artifact["kind"], sha256=latest.get("sha256", ""),
                                        date=latest.get("at", ""),
                                        use={"kind": "run", "run_id": run_id,
                                             "title": f"Run {run_id}",
                                             "path": f"#run/{run_id}/files/{artifact['id']}",
                                             "artifact": artifact["id"],
                                             "version": latest.get("version")}))
                for record in downloads.listing(run_dir):
                    from urllib.parse import urlsplit

                    path = Path(str(record.get("path") or ""))
                    host = urlsplit(str(record.get("final_url") or record.get("url") or "")).hostname
                    _merge(items, _item(path, name=path.name, kind="download",
                                        sha256=str(record.get("sha256") or ""),
                                        date=str(record.get("fetched_at") or ""),
                                        use={"kind": "download", "run_id": run_id,
                                             "title": f"Downloaded · {host}" if host else f"Run {run_id}",
                                             "path": f"#run/{run_id}/files"}))
            except (OSError, ValueError):
                continue
    attachment_root = Path(tickets_root) / "attachments"
    if attachment_root.is_dir():
        for directory in sorted(p for p in attachment_root.iterdir() if p.is_dir()):
            try:
                record = json.loads((directory / "record.json").read_text())
            except (OSError, ValueError):
                continue
            session = str(record.get("session_id") or "")
            origin = record.get("origin") if isinstance(record.get("origin"), dict) else {}
            if origin.get("from") == "workspace":
                # A file of Haskap's workspace handed to a run (attachments.index_file).
                use = {"kind": "conversation", "conversation_id": session,
                       "title": f"From Haskap's workspace · {origin.get('path') or ''}".rstrip(" ·"),
                       "path": f"#planner/{session}" if session else "", "origin": "workspace"}
            else:
                use = {"kind": "conversation", "conversation_id": session,
                       "title": f"Uploaded to {session}" if session else "Uploaded",
                       "path": f"#conversation/{session}" if session else ""}
            _merge(items, _item(directory / "original", name=str(record.get("name") or directory.name),
                                kind="upload", sha256=str(record.get("sha256") or ""),
                                date=str(record.get("uploaded") or ""), use=use))
    from harness.sources import library as sources

    for mount in sources.mounts():
        path = Path(mount["path"])
        _merge(items, _item(path, name=str(mount.get("name") or path.name), kind="source-cache",
                            date=_time(path), use={"kind": "source", "title": mount["name"],
                                                  "path": path.name}))
    for row in items.values():
        row["uses"].sort(key=lambda use: (use.get("kind") or "", use.get("run_id") or "",
                                          use.get("conversation_id") or ""))
    # An entry replaced by an upload of the same name (replace) is no longer listed; what used
    # its file keeps its own copy.
    gone = replaced()
    return sorted((row for row in items.values() if row["id"] not in gone),
                  key=lambda row: (row["date"], row["id"]), reverse=True)


# Returns: The sha256 of every Library entry replaced by an upload of the same name, and not
#   brought back since (the same bytes uploaded again bring it back).
def replaced() -> set[str]:
    path = private_json.config_dir() / REPLACED
    out: set[str] = set()
    if not path.is_file():
        return out
    for row in jsonl.read_jsonl(path):
        sha = str(row.get("sha256") or "")
        if row.get("event") == "library_replaced":
            out.add(sha)
        elif row.get("event") == "library_restored":
            out.discard(sha)
    return out


# Records that Library entry ``row`` was replaced by the upload ``by`` (an attachment record)
#   of the same name: it is no longer listed. Nothing is deleted: a run or a conversation that
#   used its file keeps its own copy, so history never changes.
# Used by: harness.ui.uploads (an upload of the same name).
def mark_replaced(row: dict, by: dict) -> dict:
    line = {"event": "library_replaced", "sha256": str(row.get("sha256") or row.get("id")),
            "name": str(row.get("name") or ""), "by": str(by.get("id") or ""),
            "by_sha256": str(by.get("sha256") or ""),
            "at": datetime.now(UTC).isoformat(timespec="seconds")}
    jsonl.append(private_json.config_dir() / REPLACED, line)
    return line


# Brings back a replaced entry whose bytes (``sha256``) were uploaded again.
def unreplace(sha256: str) -> None:
    if sha256 in replaced():
        jsonl.append(private_json.config_dir() / REPLACED,
                     {"event": "library_restored", "sha256": sha256,
                      "at": datetime.now(UTC).isoformat(timespec="seconds")})


def used_bytes() -> int:
    from harness import paths

    return sum(row["size"] for row in index([paths.resolve("runs"), paths.resolve("archive")],
                                            paths.resolve("tickets")))


def biggest(count: int = 5) -> list[dict]:
    from harness import paths

    return sorted(index([paths.resolve("runs"), paths.resolve("archive")], paths.resolve("tickets")),
                  key=lambda row: row["size"], reverse=True)[:count]


def tombstones() -> list[dict]:
    path = private_json.config_dir() / TOMBSTONES
    return jsonl.read_jsonl(path) if path.is_file() else []


def tombstone(sha256: str) -> dict | None:
    return next((row for row in reversed(tombstones()) if row.get("sha256") == sha256), None)


def active_uses(runs_roots: list[Path], row: dict) -> list[str]:
    from harness.record import run_dirs

    active = []
    for use in row.get("uses") or []:
        run_id = str(use.get("run_id") or "")
        if not run_id:
            continue
        for root in runs_roots:
            run_dir = root / run_id
            if not run_dir.is_dir():
                continue
            if run_dirs.is_running(run_dir):
                active.append(run_id)
    return sorted(set(active))


def delete(runs_roots: list[Path], ids: list[str]) -> dict:
    wanted = set(ids)
    rows = index(runs_roots, _tickets_root())
    selected = [row for row in rows if row["id"] in wanted]
    if len(selected) != len(wanted):
        raise ValueError("Choose existing Library items.")
    for row in selected:
        active = active_uses(runs_roots, row)
        if active:
            raise ValueError("This file is used by an active run: " + ", ".join(active))
    freed, made = 0, []
    for row in selected:
        for path in {row["path"], *(use.get("path") for use in row["uses"] if use.get("path"))}:
            candidate = Path(path)
            if _regular(candidate):
                candidate.unlink()
        freed += row["size"]
        tomb = {"event": "library_deleted", "name": row["name"], "sha256": row["sha256"],
                "size": row["size"], "deleted_at": datetime.now(UTC).isoformat(timespec="seconds")}
        jsonl.append(private_json.config_dir() / TOMBSTONES, tomb)
        made.append(tomb)
    return {"ok": True, "freed": freed, "tombstones": made}


def _tickets_root() -> Path:
    from harness import paths

    return paths.resolve("tickets")
