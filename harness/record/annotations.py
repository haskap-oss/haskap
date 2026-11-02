# harness/record/annotations.py
# Purpose: Records attributable notes anchored to exact artifact versions, including clear/undo and revision resolution.
# Used by: harness.ui.preview, harness.delegation.steering, and person review revisions.

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from pathlib import Path

from harness.record import artifacts, jsonl
from harness.record import lineage as run_lineage

FILE = "annotations.jsonl"
STATUSES = frozenset({"draft", "steering", "sent_back", "resolved"})
ANCHORS = frozenset({"part", "drawing", "text-range"})


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _parts(version: dict, selected) -> list:
    catalog = {str(p.get("name") or ""): p for p in version.get("parts") or ()
               if isinstance(p, dict)}
    if not catalog:
        return list(selected or [])
    out = []
    for item in selected or ():
        name = str(item.get("name") if isinstance(item, dict) else item or "")
        if name not in catalog:
            raise ValueError(f"the selected part or sub-assembly {name!r} is not in this version")
        row = dict(catalog[name])
        if row.get("kind") == "assembly":
            row["members"] = [dict(p) for p in catalog.values()
                              if p.get("parent") == name and p.get("kind") == "part"]
        out.append(row)
    return out


def _anchor(run_dir: Path, raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise TypeError("an annotation anchor must be an object")
    aid, version = str(raw.get("artifact") or ""), raw.get("version")
    artifact = artifacts.get(run_dir, aid)
    version_row = next((v for v in (artifact or {}).get("versions") or ()
                        if v.get("version") == version), None)
    if artifact is None or version_row is None:
        raise ValueError("an annotation anchor must name an artifact and a recorded version")
    kind = str(raw.get("kind") or "")
    if kind not in ANCHORS or kind != artifact["anchor"]:
        raise ValueError("the annotation anchor kind does not match this artifact")
    return {"artifact": aid, "version": int(version), "kind": kind,
            "parts": _parts(version_row, raw.get("parts")), "marks": list(raw.get("marks") or []),
            "crop": dict(raw.get("crop") or {}),
            "resolved_elements": list(raw.get("resolved_elements") or []),
            "text_range": dict(raw.get("text_range") or {})}


def _fold(events, *, include_cleared: bool = False) -> list[dict]:
    latest = {}
    for event in events:
        if event.get("event") != "annotation":
            continue
        note = dict(event.get("note") or {})
        if note.get("id"):
            latest[note["id"]] = note
    return [note for note in latest.values() if include_cleared or not note.get("cleared")]


def listing(run_dir: Path, *, include_cleared: bool = False, lineage: bool = True) -> list[dict]:
    events = []
    directories = run_lineage.dirs(Path(run_dir)) if lineage else [Path(run_dir)]
    for directory in reversed(directories):
        if (directory / FILE).is_file():
            events.extend(jsonl.read_jsonl(directory / FILE))
    return _fold(events, include_cleared=include_cleared)


def get(run_dir: Path, note_id: str, *, include_cleared: bool = False) -> dict | None:
    return next((n for n in listing(run_dir, include_cleared=include_cleared)
                 if n.get("id") == note_id), None)


def create(run_dir: Path, *, text: str, author: str, anchors: list[dict], key: str = "") -> dict:
    run_dir = Path(run_dir)
    if not str(author or "").strip():
        raise ValueError("an annotation needs its author")
    if key and (existing := next((n for n in listing(run_dir, include_cleared=True)
                                  if n.get("key") == key), None)) is not None:
        return existing
    checked = [_anchor(run_dir, a) for a in anchors]
    if not checked:
        raise ValueError("an annotation needs at least one anchor")
    if not str(text or "").strip() and not any(
            a["parts"] or a["marks"] or a["text_range"] for a in checked):
        raise ValueError("write a note or mark what it points at")
    note = {"id": "note-" + secrets.token_hex(8), "key": key, "text": str(text or "").strip(),
            "author": str(author).strip(), "created": _now(), "status": "draft",
            "anchors": checked, "cleared": False}
    jsonl.append(run_dir / FILE, {"event": "annotation", "note": note})
    _record(run_dir, note)
    return note


def _record(run_dir: Path, note: dict) -> None:
    key = ":".join((note["id"], str(note.get("updated") or note["created"]), note["status"],
                    str(bool(note.get("cleared"))), str(len(note["anchors"])),
                    str(note.get("revision") or "")))
    artifacts.record(run_dir, name="annotations.jsonl", kind="annotations", step="person",
                     store="record:" + FILE, update_key=key)


def _change(run_dir: Path, note_id: str, **changes) -> dict:
    run_dir = Path(run_dir)
    note = get(run_dir, note_id, include_cleared=True)
    if note is None:
        raise ValueError("the annotation does not exist")
    if "status" in changes and changes["status"] not in STATUSES:
        raise ValueError("unknown annotation status")
    updated = {**note, **changes, "updated": _now()}
    jsonl.append(run_dir / FILE, {"event": "annotation", "note": updated})
    _record(run_dir, updated)
    return updated


def mark(run_dir: Path, note_ids: list[str], status: str, **evidence) -> list[dict]:
    if status not in STATUSES - {"draft"}:
        raise ValueError("an annotation may be sent as steering, sent back or resolved")
    return [_change(run_dir, nid, status=status, **evidence) for nid in dict.fromkeys(note_ids)]


def clear(run_dir: Path, *, artifact: str = "", all_run: bool = False) -> dict:
    run_dir = Path(run_dir)
    if not all_run and not artifact:
        raise ValueError("choose an artifact or the whole run")
    notes = [n for n in listing(run_dir) if all_run
             or any(a["artifact"] == artifact for a in n["anchors"])]
    transaction = "clear-" + secrets.token_hex(6)
    for note in notes:
        anchors = note["anchors"] if all_run else [a for a in note["anchors"]
                                                  if a["artifact"] != artifact]
        previous = {"anchors": note["anchors"], "cleared": bool(note.get("cleared"))}
        _change(run_dir, note["id"], cleared=all_run or not bool(anchors), anchors=anchors,
                clear_transaction=transaction, clear_previous=previous)
    return {"transaction": transaction, "notes": [n["id"] for n in notes]}


def undo(run_dir: Path, transaction: str) -> list[dict]:
    run_dir = Path(run_dir)
    events = jsonl.read_jsonl(run_dir / FILE) if (run_dir / FILE).is_file() else []
    changed = [e["note"] for e in events if e.get("event") == "annotation"
               and (e.get("note") or {}).get("clear_transaction") == transaction]
    restored = []
    for old in changed:
        note = get(run_dir, old["id"], include_cleared=True)
        if note is not None and note.get("clear_transaction") == transaction:
            previous = old.get("clear_previous") or {"anchors": old["anchors"], "cleared": False}
            restored.append(_change(run_dir, old["id"], cleared=previous["cleared"],
                                    anchors=previous["anchors"], clear_transaction=""))
    return restored
