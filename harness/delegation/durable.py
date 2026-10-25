# harness/delegation/durable.py
# Purpose: The delegation tree on disk, as read by the run page, a resume and an audit.
# Used by: harness.record.resume_identity, harness.ui.reader, harness.delegation.
#
# Written by the run (harness.delegation.DelegationTree) on every change of a
# helper's state, atomically, so a reader sees one whole tree:
#   * delegations/tree.json: the tree. Each helper with its identity (run,
#     parent and the parent's role, round, candidate, depth), the agent it is
#     an instance of and that agent's declared chain, its assignment (task,
#     expected output, scope, required checks), what it ran as (model, route,
#     billing kind and account, permissions, and entries: each chain entry
#     that ran its work, with its model family), where it worked (workspace,
#     branch, base and tip commits), its state and times, and the call ids it
#     spent under. Beside the helpers: whether the run stopped dispatching
#     (halted, and why), the model families that ran any helper's work, and
#     the run's last checkpoint.
#   * delegations/<id>.json: one ended helper's whole record, its result and,
#     for a helper that changed code, its diff (at most PATCH_LIMIT). A resumed
#     run takes it instead of running the helper again.
# The checkpoint, written when the run ends however it ends, says what
# finished, what remains and what can resume. read() is what the page calls.
#
# Claims: two resumes of one run must not both run the same unfinished helper.
# Each resumed run takes a claim (an flock on a file under the runs root's
# claims/delegation directory) before running a helper of the tree it
# continues; another holder makes it wait, and it takes the first one's result
# when that finished.

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path

DIR = "delegations"
TREE = "tree.json"
FORMAT = "haskap-delegation-tree/1"
# A helper's diff kept in its record, at most (bytes of text).
PATCH_LIMIT = 4_000_000


# Returns: The run's delegations/tree.json.
def tree_path(run_dir: Path) -> Path:
    return Path(run_dir) / DIR / TREE


# Returns: The run's delegations/<node_id>.json.
def node_path(run_dir: Path, node_id: str) -> Path:
    return Path(run_dir) / DIR / f"{node_id}.json"


# Writes body as key-sorted JSON whole or not at all (temporary file, fsync,
# rename).
# Returns: The sha256 of the bytes written.
# Errors: Re-raises any failure after removing the temporary file.
def write_json(path: Path, body: dict) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return hashlib.sha256(data).hexdigest()


# Returns: A JSON object read from path, or None when it is missing,
#   unreadable or not an object.
def _load(path: Path) -> dict | None:
    try:
        body = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return body if isinstance(body, dict) else None


# Returns: The run's delegation tree as the run last wrote it ({format, run_id,
#   root_run, resumed_from, updated, limits, halted, nodes, checkpoint}; each
#   ended node names its record), or None when there is none or its format is
#   not FORMAT.
def read(run_dir: Path) -> dict | None:
    body = _load(tree_path(run_dir))
    if body is None or body.get("format") != FORMAT:
        return None
    return body


# Returns: The run's last delegation checkpoint, or None.
def checkpoint(run_dir: Path) -> dict | None:
    body = read(run_dir)
    return (body or {}).get("checkpoint")


# Returns: (the tree's header, its nodes merged with their whole records) for a
#   run being resumed. Ended-helper records with no node in the tree are
#   returned as nodes too.
def load_nodes(run_dir: Path) -> tuple[dict, list[dict]]:
    head = read(run_dir) or {}
    by_id: dict[str, dict] = {}
    for n in head.get("nodes") or []:
        if isinstance(n, dict) and n.get("id"):
            by_id[str(n["id"])] = dict(n)
    d = Path(run_dir) / DIR
    if d.is_dir():
        for f in sorted(d.glob("*.json")):
            if f.name == TREE or f.name.startswith("."):
                continue
            rec = _load(f)
            if rec is None or not rec.get("id"):
                continue
            nid = str(rec["id"])
            by_id[nid] = {**by_id.get(nid, {}), **rec}
    return head, list(by_id.values())


# ------------------------------------------------------------------ claims

# Returns: One helper's claim file: claims/delegation/<tree's first run>/<hash
#   of run and key>.lock under the runs root. That folder is the one part of
#   the claims a run's sandbox mounts (harness.runtime.sandbox.binds_for),
#   shared by the resumes of that tree only.
def claim_path(runs_root: Path, root_run: str, key: str) -> Path:
    token = hashlib.sha256(f"{root_run}:{key}".encode()).hexdigest()[:32]
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in root_run).strip(".") or "_"
    return Path(runs_root) / "claims" / "delegation" / safe / f"{token}.lock"


# A held claim on one helper of a resumed tree: an open, flocked file
# descriptor. record is what the previous holder left ({} when none).
class Claim:
    # Stores the path, the locked descriptor and the previous record.
    def __init__(self, path: Path, fd: int, record: dict) -> None:
        self.path, self._fd, self.record = path, fd, record

    # Replaces the claim file's content with body and syncs it; write errors are
    # ignored.
    def write(self, body: dict) -> None:
        data = json.dumps(body, sort_keys=True, default=str).encode()
        with contextlib.suppress(OSError):
            os.ftruncate(self._fd, 0)
            os.pwrite(self._fd, data, 0)
            os.fsync(self._fd)

    # Writes body (when given), unlocks and closes the claim; later calls do
    # nothing.
    def release(self, body: dict | None = None) -> None:
        if self._fd < 0:
            return
        if body is not None:
            self.write(body)
        with contextlib.suppress(OSError):
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(self._fd)
        self._fd = -1


# Takes the claim at path without blocking (the file is opened with
# O_NOFOLLOW).
# Returns: The Claim, its record stamped with this holder, run id, pid and
#   time; None while another process holds the lock.
def try_claim(path: Path, run_id: str) -> Claim | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    try:
        raw = os.pread(fd, 1 << 20, 0)
        record = json.loads(raw) if raw.strip() else {}
    except (OSError, ValueError):
        record = {}
    claim = Claim(path, fd, record if isinstance(record, dict) else {})
    claim.write({**claim.record, "holder": run_id, "pid": os.getpid(), "since": time.time()})
    return claim
