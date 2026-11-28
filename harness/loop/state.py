# harness/loop/state.py
# Purpose: The durable, versioned, hash-chained run state of a loop run (runs/<id>/state/).
# Used by: harness.loop.engine, harness.context.continuity, harness.decide.execution_evidence,
#   harness.delegation.handoff, harness.record.resume_preview, harness.review.tree_binding,
#   harness.ui.composition, harness.ui.context_view, harness.ui.due_view.
#
# One authoritative record of what a run has established, outside any model's
# context window: goal, accepted scope, constraints, milestones, the work ledger,
# decisions, attempts, artifacts, blockers, bounds and sessions (FORMAT). Each
# version is an immutable file v000001.json written atomically (temporary file,
# fsync, rename), and index.jsonl gets one fsynced line per version {version,
# sha256, reason, at, previous_sha256}. Each version names the sha256 of the one
# before it. What is enforced here: read refuses a version whose bytes do not
# match its index line, and write refuses a document that does not continue the
# last indexed version or would overwrite one. The index is not signed, so a
# writer that changes both a version file and its index line is not detected
# here. The fields are built by the engine from records (events, the journal,
# measurements, checks); an agent's own words appear only as proposed.claim,
# attempts[].why and the brief's working-aid section, never as a status.
# Standard library only.

from __future__ import annotations

import copy
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

FORMAT = "haskap-run-state/1"
DIR = "state"
INDEX = "index.jsonl"


# Raised when the run state cannot be written or trusted as it stands (a Haskap defect, or
# a state changed outside the supervisor).
class StateError(RuntimeError):
    pass


# Returns the run's state directory.
def _dir(run_dir: Path) -> Path:
    return Path(run_dir) / DIR


# Returns the file name of a version (v000001.json).
def _name(version: int) -> str:
    return f"v{version:06d}.json"


# Returns the document's canonical bytes: sorted keys, indent 1, UTF-8, final newline.
def canonical(doc: dict[str, Any]) -> bytes:
    return (json.dumps(doc, sort_keys=True, indent=1, ensure_ascii=False) + "\n").encode()


# Returns the sha256 of the document's canonical bytes.
def sha256_of(doc: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(doc)).hexdigest()


# Returns the current UTC time in ISO format, to the second.
def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# Returns the index, oldest first: [{version, sha256, reason, at, previous_sha256}]. A torn
# last line (a crash mid-append) is ignored: its file was renamed into place before the
# line was written, so the version above it is the last complete one.
# Errors: StateError for an unparsable line other than the last.
def versions(run_dir: Path) -> list[dict[str, Any]]:
    path = _dir(run_dir) / INDEX
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return []
    out = []
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            if i == len(lines) - 1:
                break
            raise StateError(f"{path}: line {i + 1} is not JSON") from None
    return out


# Returns one version, checked against its index line.
# Errors: StateError when the version is not in the index, its file is missing, or its
#   bytes do not match the recorded sha256.
def read(run_dir: Path, version: int) -> dict[str, Any]:
    entry = next((e for e in versions(run_dir) if e.get("version") == version), None)
    if entry is None:
        raise StateError(f"run state version {version} is not in the index")
    path = _dir(run_dir) / _name(version)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise StateError(f"run state version {version} is missing ({path})") from None
    if hashlib.sha256(raw).hexdigest() != entry.get("sha256"):
        raise StateError(f"run state version {version} does not match its recorded sha256")
    return json.loads(raw)


# Returns the newest version this run wrote, checked; None when it has none yet. An adopted
# origin's index line (reason "origin") names a file in the origin's run dir and is skipped.
# Errors: StateError through read.
def latest(run_dir: Path) -> dict[str, Any] | None:
    idx = [e for e in versions(run_dir) if e.get("reason") != "origin"]
    return read(run_dir, idx[-1]["version"]) if idx else None


# Fsyncs a directory, so a rename into it is durable.
def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# Makes the index end on a complete line, so an append never glues onto a torn one: a last
# line cut short by a crash (not JSON) is cut off; one that is whole JSON only lacks its
# newline and gets it.
# Errors: OSError when the index cannot be read or changed.
def _end_index_cleanly(path: Path) -> None:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return
    if not raw or raw.endswith(b"\n"):
        return
    head, _, tail = raw.rpartition(b"\n")
    try:
        json.loads(tail)
        whole = True
    except ValueError:
        whole = False
    with open(path, "r+b") as fh:
        if whole:
            fh.seek(0, os.SEEK_END)
            fh.write(b"\n")
        else:
            fh.truncate(len(head) + 1 if b"\n" in raw else 0)
        fh.flush()
        os.fsync(fh.fileno())


# Writes doc as the next version. doc["version"] must be the last version + 1 and
# doc["previous_sha256"] the last version's sha256 ("" and 1 for the first).
# Returns: (version, sha256, path).
# Errors: StateError for a wrong format, version or previous sha256. A version file that is
#   not in the index (a crash between its rename and its index line) is an orphan and is
#   replaced; a torn last index line is cut off before the new line is appended.
# Side effects: writes the version file atomically and appends an fsynced index line.
def write(run_dir: Path, doc: dict[str, Any], reason: str) -> tuple[int, str, Path]:
    d = _dir(run_dir)
    d.mkdir(parents=True, exist_ok=True)
    _end_index_cleanly(d / INDEX)
    idx = versions(run_dir)
    last_v = idx[-1]["version"] if idx else 0
    last_sha = idx[-1]["sha256"] if idx else ""
    if doc.get("format") != FORMAT:
        raise StateError(f"run state must be {FORMAT}")
    if doc.get("version") != last_v + 1:
        raise StateError(f"run state version {doc.get('version')} is not the next "
                         f"version ({last_v + 1})")
    if (doc.get("previous_sha256") or "") != last_sha:
        raise StateError("run state does not continue the last recorded version")
    doc = {**doc, "reason": reason}
    doc.setdefault("written_at", _now())
    body = canonical(doc)
    sha = hashlib.sha256(body).hexdigest()
    path = d / _name(doc["version"])
    # The version is the one after the last indexed, so a file already there was never
    # indexed (a crash before its line): os.replace below puts this write over it.
    tmp = d / f".{path.name}.tmp"
    with open(tmp, "wb") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    _fsync_dir(d)
    line = json.dumps({"version": doc["version"], "sha256": sha, "reason": reason,
                       "at": doc["written_at"], "previous_sha256": last_sha},
                      sort_keys=True) + "\n"
    with open(d / INDEX, "a") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())
    return doc["version"], sha, path


# Returns the next version's document: a deep copy of prev with changes applied, its
# version and previous sha256 set, and its time and reason cleared.
# Errors: StateError when prev is None (use initial for the first version).
def advance(prev: dict[str, Any] | None, **changes: Any) -> dict[str, Any]:
    if prev is None:
        raise StateError("advance needs the previous version; use `initial` for the first")
    doc = copy.deepcopy(prev)
    doc.update(copy.deepcopy(changes))
    doc["version"] = int(prev["version"]) + 1
    doc["previous_sha256"] = sha256_of(prev)
    doc.pop("written_at", None)
    doc.pop("reason", None)
    return doc


# Returns version 1 of a run's state (FORMAT), with every section present so readers can
# rely on them.
def initial(*, run_id: str, root_run_id: str, goal: dict[str, Any], scope: dict[str, Any],
            constraints: list[dict[str, Any]], protected: dict[str, Any],
            permissions: dict[str, Any], workflow: dict[str, Any], ledger: dict[str, Any],
            bounds: dict[str, Any], artifacts: dict[str, Any] | None = None,
            resumed_from: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "format": FORMAT, "run_id": run_id, "root_run_id": root_run_id, "version": 1,
        "previous_sha256": "",
        "goal": goal, "scope": scope, "constraints": constraints, "protected": protected,
        "permissions": permissions, "workflow": workflow, "milestones": [],
        "ledger": ledger, "decisions": [], "attempts": [],
        "artifacts": artifacts or {"current": {}, "best": {}, "environment": {}},
        "blockers": [], "bounds": bounds, "sessions": [],
        "next_actions": "-> see ledger.next_actions",
        "resumed_from": resumed_from or {},
    }


# Starts a resumed run's state: the origin's latest version, carried whole, as this run's
# version origin.version + 1 with resumed_from set. The new index's first line names the
# origin's version (reason "origin") so write's chain check holds.
# Returns: write's (version, sha256, path).
# Errors: StateError when this run already wrote state of its own; through write.
# Side effects: appends the origin line (unless a crash left it there already) and writes
#   the first version.
def adopt(run_dir: Path, origin: dict[str, Any], *, run_id: str, origin_sha256: str
          ) -> tuple[int, str, Path]:
    d = _dir(run_dir)
    idx = versions(run_dir)
    if any(e.get("reason") != "origin" for e in idx):
        raise StateError("this run already has run state; adopt only starts one")
    doc = copy.deepcopy(origin)
    doc["run_id"] = run_id
    doc["version"] = int(origin["version"]) + 1
    doc["previous_sha256"] = origin_sha256
    doc["resumed_from"] = {"run_id": origin.get("run_id", ""), "version": origin["version"],
                           "sha256": origin_sha256}
    doc.pop("written_at", None)
    doc.pop("reason", None)
    d.mkdir(parents=True, exist_ok=True)
    if idx:     # a crash between the origin line and the first write: write it now
        return write(run_dir, doc, "resume")
    # The index's first line names the origin's version, so the chain check in
    # `write` holds for a document continuing it.
    with open(d / INDEX, "a") as fh:
        fh.write(json.dumps({"version": origin["version"], "sha256": origin_sha256,
                             "reason": "origin", "at": origin.get("written_at", ""),
                             "previous_sha256": origin.get("previous_sha256", ""),
                             "origin_run_id": origin.get("run_id", "")}, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return write(run_dir, doc, "resume")
