# harness/record/artifacts.py
# Purpose: Records viewable artifacts, their versions and source links in an append-only run journal.
# Used by: harness.loop.steps, harness.loop.engine, harness.loop.handoff, harness.pipeline,
#   harness.decide.archive, and person review.

from __future__ import annotations

import hashlib
import os
import stat
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from harness.entries import kinds
from harness.record import jsonl
from harness.record import lineage as run_lineage
from harness.runtime import anchored

FILE = "artifacts.jsonl"
SNAPSHOT_DIR = "artifact-versions"
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def artifact_id(name: str, kind: str, step: str) -> str:
    # A later step updates the same artifact; the producer is metadata, not identity.
    return "art-" + _sha(f"{kind}\0{name}")[:16]


def _version_key(version: dict) -> str:
    return str(version.get("update_key") or "")


def _relative(raw: str) -> PurePosixPath | None:
    if not raw or raw.startswith(("/", "~")) or "\\" in raw:
        return None
    if any(part in ("", ".", "..") for part in raw.split("/")):
        return None
    path = PurePosixPath(raw)
    return path if not path.is_absolute() and path.parts else None


def _read_regular(root: Path, rel: PurePosixPath) -> tuple[bytes | None, str]:
    try:
        with anchored.parent_of(root, rel) as (directory, name):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                         dir_fd=directory)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    return None, "the source is not a regular file"
                if info.st_size > MAX_SNAPSHOT_BYTES:
                    return None, "the source is larger than 32 MiB"
                with os.fdopen(fd, "rb", closefd=False) as source:
                    data = source.read(MAX_SNAPSHOT_BYTES + 1)
            finally:
                os.close(fd)
    except (OSError, ValueError):
        return None, "the source is missing or cannot be read safely"
    if len(data) > MAX_SNAPSHOT_BYTES:
        return None, "the source grew beyond 32 MiB while it was read"
    return data, ""


def _capture(run_dir: Path, store: str, commit: str) -> tuple[bytes | None, str]:
    prefix, separator, raw = store.partition(":")
    candidate = separator and prefix == "candidate"
    if not separator or prefix not in ("candidate", "rec", "record", "evidence"):
        raw = store
    rel = _relative(raw)
    if rel is None:
        return None, "the artifact store is not a safe relative path"
    if candidate:
        if not commit or len(commit) < 16 or any(c not in "0123456789abcdefABCDEF" for c in commit):
            return None, "candidate content has no recorded commit to resolve"
        rel = PurePosixPath("loop") / "trees" / commit[:16] / rel
    return _read_regular(run_dir, rel)


def _keep_snapshot(run_dir: Path, aid: str, number: int, data: bytes,
                   digest: str) -> tuple[str, str]:
    rel = PurePosixPath(SNAPSHOT_DIR) / aid / f"v{number:06d}-{digest}"
    try:
        with anchored.parent_of(run_dir, rel, create=True) as (directory, name):
            try:
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                             | os.O_NONBLOCK | os.O_CLOEXEC, 0o600, dir_fd=directory)
            except FileExistsError:
                existing, _ = _read_regular(run_dir, rel)
                if existing == data:
                    return rel.as_posix(), ""
                return "", "the recorded snapshot conflicts with an existing file"
            try:
                with os.fdopen(fd, "wb", closefd=False) as target:
                    target.write(data)
                    target.flush()
                    os.fsync(fd)
            except OSError:
                try:
                    os.unlink(name, dir_fd=directory)
                except OSError:
                    pass
                return "", "the artifact snapshot could not be written"
            finally:
                os.close(fd)
    except (OSError, ValueError):
        return "", "the artifact snapshot could not be written safely"
    return rel.as_posix(), ""


def record(run_dir: Path, *, name: str, kind: str, step: str, store: str,
           agent: str = "", at: str = "", commit: str = "", tree: str = "", sha256: str = "",
           source_artifact: str = "", source_version: int | None = None,
           update_key: str = "", final: bool = False, parts=(), elements=(), viewer: str = "",
           interrupts: str = "") -> dict:
    run_dir = Path(run_dir)
    declaration = kinds.get(kind)
    if declaration is None:
        raise ValueError(f"unknown artifact kind {kind!r}")
    if not store:
        raise ValueError("an artifact version needs its recorded store")
    aid = artifact_id(name, kind, step)
    existing = next((a for a in listing(run_dir) if a["id"] == aid), None)
    versions = list((existing or {}).get("versions") or [])
    data, content_error = _capture(run_dir, store, commit)
    content_sha256 = hashlib.sha256(data).hexdigest() if data is not None else ""
    key = update_key or _sha("|".join((store, content_sha256 or sha256, commit, tree,
                                      str(source_version))))
    duplicate = next((v for v in versions if _version_key(v) == key), None)
    if duplicate is not None and (data is None or duplicate.get("snapshot")):
        return existing
    if not declaration.live:
        versions = []
    number = len(versions) + 1 if declaration.live else 1
    snapshot = ""
    if data is not None:
        from harness.record import storage

        storage.check(run_dir, len(data), agent=agent or step, interrupts=interrupts)
        snapshot, content_error = _keep_snapshot(run_dir, aid, number, data, content_sha256)
    version = {"version": number, "at": at or datetime.now(UTC).isoformat(timespec="seconds"),
               "step": step, "store": store, "commit": commit, "tree": tree,
               "sha256": content_sha256 or sha256, "run_id": run_dir.name, "snapshot": snapshot,
               "content_status": "recorded" if snapshot else "unavailable",
               "content_error": "" if snapshot else content_error,
               "source_artifact": source_artifact, "source_version": source_version,
               "update_key": key, "final": final, "parts": list(parts),
               "element_map": list(elements), "viewer": viewer}
    event = {"event": "artifact", "id": aid, "name": name, "kind": kind, "step": step,
             "agent": agent, "media": declaration.media, "from": source_artifact,
             "from_kind": declaration.from_,
             "anchor": declaration.anchor, "live": declaration.live, "follows": declaration.follows,
             "element_map": declaration.element_map, "version": version}
    jsonl.append(run_dir / FILE, event)
    return {**{k: v for k, v in event.items() if k not in ("event", "version")},
            "versions": [*versions, version], "latest_version": number, "latest": version}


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


def snapshot_paths(run_dir: Path) -> list[Path]:
    run_dir = Path(run_dir)
    if not (run_dir / FILE).is_file():
        return []
    paths = []
    seen = set()
    for event in jsonl.read_jsonl(run_dir / FILE):
        version = event.get("version")
        if event.get("event") != "artifact" or not isinstance(version, dict):
            continue
        raw = str(version.get("snapshot") or "")
        if not raw:
            continue
        rel = _relative(raw)
        if rel is None or not rel.parts or rel.parts[0] != SNAPSHOT_DIR:
            raise ValueError("an artifact journal records an unsafe snapshot path")
        data, error = _read_regular(run_dir, rel)
        if data is None:
            raise ValueError(f"a recorded artifact snapshot is unavailable: {error}")
        expected = str(version.get("sha256") or "")
        if not expected or hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("a recorded artifact snapshot does not match its digest")
        if raw not in seen:
            seen.add(raw)
            paths.append(run_dir.joinpath(*rel.parts))
    return paths


def get(run_dir: Path, artifact: str, *, lineage: bool = True) -> dict | None:
    return next((a for a in listing(run_dir, lineage=lineage) if a["id"] == artifact), None)
