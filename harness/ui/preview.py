# harness/ui/preview.py
# Purpose: Builds the run Preview payload and authorizes content only by recorded artifact version and store.
# Used by: harness.ui.server.

from __future__ import annotations

import hashlib
from pathlib import Path

from harness.record import annotations, artifacts, jsonl, person_review


def view(run_dir: Path) -> dict:
    run_dir = Path(run_dir)
    rows = [a for a in artifacts.listing(run_dir) if a["viewable"]]
    return {"revision": sum(len(a["versions"]) for a in rows)
            + len(annotations.listing(run_dir, include_cleared=True)),
            "artifacts": rows, "annotations": annotations.listing(run_dir),
            "findings": findings(run_dir),
            "person_review": person_review.latest(run_dir, inherited=False),
            "status": status(run_dir)}


def status(run_dir: Path) -> str:
    run_dir = Path(run_dir)
    if not (run_dir / "audit.jsonl").is_file():
        return ""
    for row in reversed(jsonl.read_jsonl(run_dir / "audit.jsonl")):
        if row.get("status"):
            return str(row["status"])
    return ""


def findings(run_dir: Path) -> list[dict]:
    run_dir = Path(run_dir)
    if not (run_dir / "audit.jsonl").is_file():
        return []
    out = []
    for row in jsonl.read_jsonl(run_dir / "audit.jsonl"):
        if row.get("event") not in ("verdict", "specialist_checked"):
            continue
        out.append({"id": row.get("span_id") or f"{row.get('event')}:{len(out) + 1}",
                    "agent": row.get("role") or row.get("stage") or "reviewer",
                    "text": row.get("reasoning") or row.get("summary") or row.get("detail") or "",
                    "verdict": row.get("verdict") or row.get("outcome") or "",
                    "round": row.get("round"), "candidate_id": row.get("candidate_id") or "",
                    "change_requests": list(row.get("change_requests") or []),
                    "findings": list(row.get("findings") or [])})
    return out


def _read(directory: Path, raw: str) -> tuple[Path, bytes]:
    rel = artifacts._relative(raw)
    if rel is None:
        raise ValueError("the artifact's content is unavailable: its path is not a safe record")
    data, error = artifacts._read_regular(directory, rel)
    if data is None:
        raise ValueError(f"the artifact's content is unavailable: {error}")
    return directory.joinpath(*rel.parts), data


def content(run_dir: Path, artifact_id: str, version: int) -> tuple[Path, dict]:
    run_dir = Path(run_dir)
    artifact = artifacts.get(run_dir, artifact_id)
    if artifact is None:
        raise ValueError("no such artifact")
    version_row = next((v for v in reversed(artifact["versions"])
                        if v.get("version") == version), None)
    if version_row is None:
        raise ValueError("no such artifact version")
    from harness.record import lineage

    origin_id = str(version_row.get("run_id") or "")
    origins = [directory for directory in lineage.dirs(run_dir) if directory.name == origin_id]
    if len(origins) != 1:
        raise ValueError("the artifact's content is unavailable: its originating run is ambiguous")
    origin = origins[0]
    snapshot = str(version_row.get("snapshot") or "")
    recorded = bool(snapshot)
    store = str(version_row.get("store") or "")
    if not snapshot:
        if version_row.get("content_status") == "unavailable" or store.startswith("candidate:"):
            reason = str(version_row.get("content_error") or "no immutable snapshot was recorded")
            raise ValueError(f"the artifact's content is unavailable: {reason}")
        prefix, separator, raw = store.partition(":")
        store = raw if separator and prefix in ("rec", "record", "evidence") else store
        snapshot = store
    expected = str(version_row.get("sha256") or "")
    from harness.record import library

    if library.tombstone(expected):
        raise ValueError("File deleted")
    target, data = _read(origin, snapshot)
    digest = hashlib.sha256(data).hexdigest()
    if recorded and not expected:
        raise ValueError("the artifact's content is unavailable: its snapshot has no recorded digest")
    if expected and digest != expected:
        raise ValueError("the artifact's recorded content does not match its SHA256 digest")
    return target, {"media": artifact["media"], "name": artifact["name"], "kind": artifact["kind"],
                    "version": version, "sha256": expected or digest, "run_id": origin_id,
                    "content_status": "recorded" if recorded else "legacy"}
