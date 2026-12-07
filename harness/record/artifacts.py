# harness/record/artifacts.py
# Purpose: Records viewable artifacts, their versions and source links in an append-only run journal.
# Used by: harness.record.library.

from __future__ import annotations

from pathlib import Path

from harness.entries import kinds
from harness.record import jsonl
from harness.record import lineage as run_lineage

FILE = "artifacts.jsonl"
SNAPSHOT_DIR = "artifact-versions"
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024


def _version_key(version: dict) -> str:
    return str(version.get("update_key") or "")


def _fold(events) -> dict:
    out = {}
    for event in events:
        if event.get("event") != "artifact" or not isinstance(event.get("version"), dict):
            continue
        aid = str(event.get("id") or "")
        if not aid:
            continue
        row = out.setdefault(aid, {"id": aid, "name": "", "kind": "", "step": "", "agent": "",
                                   "media": "", "from": "", "versions": []})
        for key in ("name", "kind", "step", "agent", "media", "from", "from_kind", "anchor",
                    "live", "follows", "element_map"):
            row[key] = str(event.get(key) or "")
        version = dict(event["version"])
        if not any(_version_key(v) == _version_key(version) for v in row["versions"]):
            row["versions"].append(version)
    for row in out.values():
        row["versions"].sort(key=lambda v: (str(v.get("at") or ""), int(v.get("version") or 0)))
        latest = row["versions"][-1] if row["versions"] else {}
        row["latest_version"] = latest.get("version", 0)
        row["latest"] = latest
        row["viewable"] = kinds.viewable(row["kind"])
    return out


def listing(run_dir: Path, *, lineage: bool = True) -> list[dict]:
    run_dir = Path(run_dir)
    events = []
    dirs = run_lineage.dirs(run_dir) if lineage else [run_dir]
    for directory in reversed(dirs):
        if not (directory / FILE).is_file():
            continue
        for event in jsonl.read_jsonl(directory / FILE):
            version = event.get("version")
            if isinstance(version, dict) and not version.get("run_id"):
                event = {**event, "version": {**version, "run_id": directory.name}}
            events.append(event)
    return list(_fold(events).values())


def get(run_dir: Path, artifact: str, *, lineage: bool = True) -> dict | None:
    return next((a for a in listing(run_dir, lineage=lineage) if a["id"] == artifact), None)
