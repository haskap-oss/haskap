# harness/record/library.py
# Purpose: Indexes Library files from host run outputs and uploads,
#   deduplicated by SHA-256, leaving out an entry replaced by an upload of the same name (replace).
# Used by: harness.ui.library_view, harness.ui.uploads (uploads of a name already in the Library),
#   harness.record.library_inputs, harness.voice.call_tools, storage limits, deletion and
#   tombstone rendering.
#
# A run's files in the Library are the outputs each step of a host run (harness.host) ended
# with, as its audit log records them (adapter_finished: each output's name, kind, path in the
# run folder and sha256): the latest of each step's outputs, a file still in the run's folder,
# of a run still going or one that ended with its result (host_ended "completed"). A run that
# ended without it (its checks did not pass, rejected, a step that failed) keeps nothing: its
# page says so, and none of its files are listed.
# The run roots given are host runs folders (harness.ui.host_runs.root_of). Each use links the
# run's page (#entryrun/<id>, which opens a plan's run in its conversation). Records of the
# deleted loop engine (artifacts.jsonl, downloads.jsonl) are not read.

from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

from harness.record import jsonl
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


# Returns: The Library rows of host run run_dir's outputs: the latest version of each output of
#   each step (its last adapter_finished naming it), each a regular file inside the run folder;
#   [] for a folder that is not a host run.
def run_outputs(run_dir: Path) -> list[dict]:
    run_dir = Path(run_dir)
    host = run_dir / "host"
    if not ((host / "run.json").is_file() or (host / "workflow.json").is_file()):
        return []
    latest: dict[tuple[str, str, str], tuple[dict, dict]] = {}
    # The last audit record naming an output wins, even if the clock repeated or went
    # back. One record can give several files for the same output.
    newest: dict[tuple[str, str], dict] = {}
    # How the run ended (its last host_ended's kind), "" while it has not, or it went on after.
    ended = ""
    try:
        with (run_dir / "audit.jsonl").open("rb") as fh:
            for raw in fh:
                if not any(k in raw for k in (b'"adapter_finished"', b'"host_ended"', b'"host_race"')):
                    continue
                try:
                    e = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(e, dict) and e.get("event") == "host_ended":
                    ended = str(e.get("kind") or "ended")
                    continue
                if isinstance(e, dict) and e.get("event") == "host_race":
                    # (Two agents tried this step: what the one whose work did not go on made is the run's.)
                    lost = {str(a.get("node")) for a in e.get("attempts") or () if isinstance(a, dict)
                            and a.get("id") != e.get("winner")}
                    latest = {k: v for k, v in latest.items() if k[0] not in lost}
                    continue
                if not isinstance(e, dict) or e.get("event") != "adapter_finished":
                    continue
                ended = ""
                for o in e.get("outputs") or ():
                    if isinstance(o, dict) and o.get("path"):
                        key = (str(e.get("state") or ""), str(o.get("name") or ""),
                               str(o["path"]))
                        newest[key[:2]] = e
                        latest.pop(key, None)
                        latest[key] = (e, o)
    except OSError:
        return []
    if ended and ended != "completed":
        # It ended without its result (its checks did not pass, it was rejected, a step failed):
        # its page says nothing was kept, so nothing of it is in the Library.
        return []
    settings = _json(host / "run.json")
    started = _json(run_dir.parent / ".ui" / run_dir.name / "started.json")
    plan = started.get("plan") if isinstance(started.get("plan"), dict) else {}
    goal = " ".join(str(plan.get("title") or settings.get("goal") or "").split())[:120]
    rid = run_dir.name
    root = run_dir.resolve()
    rows = []
    for (node, name, path), (e, o) in latest.items():
        if e is not newest[(node, name)]:
            continue
        p = (run_dir / path).resolve()
        if not p.is_relative_to(root):
            continue
        rows.append(_item(p, name=p.name, kind=str(o.get("kind") or ""),
                          sha256=str(o.get("sha256") or ""), date=str(e.get("ts") or ""),
                          use={"kind": "run", "run_id": rid, "title": goal or f"Run {rid}",
                               "path": f"#entryrun/{rid}", "step": node, "output": name}))
    return [r for r in rows if r]


# Returns: The JSON object at path, {} when it cannot be read.
def _json(path: Path) -> dict:
    try:
        v = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return v if isinstance(v, dict) else {}


# Returns: Every Library row: the outputs of the host runs under runs_roots (run_outputs), the
#   uploads under tickets_root, one row per sha256 with every use, newest first; an entry replaced by an upload of the same name is left out.
def index(runs_roots: list[Path], tickets_root: Path) -> list[dict]:
    items: dict[str, dict] = {}
    for root in runs_roots:
        if not root.is_dir():
            continue
        for run_dir in sorted(p for p in root.iterdir()
                              if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")):
            try:
                for row in run_outputs(run_dir):
                    _merge(items, row)
            except (OSError, ValueError):
                continue
    attachment_root = Path(tickets_root) / "attachments"
    if attachment_root.is_dir():
        for directory in sorted(p for p in attachment_root.iterdir() if p.is_dir()):
            try:
                record = json.loads((directory / "record.json").read_text(encoding="utf-8"))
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


# An accepted upload brings the bytes back without erasing the record of a deletion.
def restore_upload(sha256: str) -> None:
    restored = {"event": "library_restored", "sha256": sha256,
                "at": datetime.now(UTC).isoformat(timespec="seconds")}
    if sha256 in replaced():
        jsonl.append(private_json.config_dir() / REPLACED, restored)
    if any(row["sha256"] == sha256 for row in tombstones()):
        jsonl.append(private_json.config_dir() / TOMBSTONES, restored)


def used_bytes() -> int:
    from harness.record import library_inputs

    roots, tickets = library_inputs.places()
    return sum(row["size"] for row in index(roots, tickets))


# Returns: Deletions still in effect, in journal order. A re-upload can happen in the
#   same second as a deletion, so the order of the records decides which came last.
def tombstones() -> list[dict]:
    path = private_json.config_dir() / TOMBSTONES
    deleted = {}
    if path.is_file():
        for row in jsonl.read_jsonl(path):
            sha = row.get("sha256")
            if not isinstance(sha, str):
                continue
            if row.get("event") == "library_deleted":
                deleted[sha] = row
            elif row.get("event") == "library_restored":
                deleted.pop(sha, None)
    return list(deleted.values())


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
