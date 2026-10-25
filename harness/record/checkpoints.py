# harness/record/checkpoints.py
# Purpose: Pauses a run at its spending threshold and records each decision about the pause exactly once.
# Used by: harness.cli, harness.pipeline, harness.record.{pause_claims,truthful},
#   harness.runtime.newer_base, harness.specialists.engine, harness.subscription.continuation,
#   harness.ui.{reader,scope_view,server,token_pause,working_copy}.
# With `on_threshold: checkpoint` (a workflow parameter; the default in
# harness.workflow.v4) a run that reaches its working allowance pauses instead of
# ending: it writes a checkpoint, records `paused_budget` and exits normally. No process
# waits while a person decides, so a pause survives a restart.
# The allowance: the displayed allowance T includes a reserve R (10% by default). Work
# may use B = T - R; the reserve covers what calls already running spend after the
# threshold and reaching a safe point, never a new call. B is checked between steps and
# when a call is admitted; the whole envelope (T plus approved additions) is enforced
# request by request by the egress proxy (harness.record.budget.Ledger.reserve_request).
# A checkpoint (runs/<run>/checkpoints/<n>.json, written atomically, its SHA-256 in a
# `budget_checkpoint` audit event) holds the stop, the spend by stage and the envelope
# it was written under. A decision (runs/<run>/authorisations.jsonl, append-only, each
# append under an exclusive flock and fsynced) is bound to the latest checkpoint's id
# and SHA-256. States per checkpoint: `approved`, then `applied` by one resumed run, or
# `ended`; `withdrawn` (an unapplied approval) and `released` (applied by a resume that
# refused to start) make the checkpoint undecided again. Every transition checks the
# last standing record under the lock (compare-and-set), and an idempotency key makes a
# resend return the first answer. An approval changes only the envelope
# (`envelope_after`), which harness.cli reads as the resumed run's allowance.
# Deterministic: no model, network or SDK imports.

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import secrets
import tempfile
import time
from contextvars import ContextVar
from pathlib import Path

# Set by the CLI for the run it executes: "checkpoint" or "stop".
MODE: ContextVar[str] = ContextVar("haskap_on_threshold", default="stop")
# The run's directory, for writing a checkpoint where the stop happens.
RUN_DIR: ContextVar[Path | None] = ContextVar("haskap_run_dir", default=None)
# The envelope the run executes under (T plus approved additions).
ENVELOPE: ContextVar[float] = ContextVar("haskap_envelope", default=0.0)
# The digest of the definition the run executes, bound into each checkpoint.
WORKFLOW_SHA: ContextVar[str] = ContextVar("haskap_workflow_sha", default="")
# The run's deadline (harness.record.deadline), so a checkpoint records the
# active time used; a resume continues the same clock.
DEADLINE: ContextVar[object | None] = ContextVar("haskap_deadline", default=None)
MAX_ADDITION_FACTOR = 1.0     # one base allowance per approval
MAX_ENVELOPE_FACTOR = 3.0     # three base allowances in total


# An approval or other decision that cannot be recorded or applied; the message says why.
class AuthorisationError(ValueError):
    pass


# Writes `data` to `path` atomically (temporary file in the same directory, fsync, rename).
# Errors: OSError from the write; the temporary file is removed on any failure.
def _atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Writes the next checkpoint as checkpoints/<n>.json (n is the count of existing files plus 1).
# Returns: {"checkpoint_id": "cp<n>-<sha prefix>", "sha256", "path"} with path relative to run_dir.
#   The caller records the `budget_checkpoint` event that binds the digest.
def write(run_dir: Path, payload: dict) -> dict:
    d = Path(run_dir) / "checkpoints"
    n = len(list(d.glob("*.json"))) + 1 if d.is_dir() else 1
    body = (json.dumps({"n": n, **payload}, indent=1, sort_keys=True) + "\n").encode()
    sha = hashlib.sha256(body).hexdigest()
    cid = f"cp{n}-{sha[:10]}"
    path = d / f"{n}.json"
    _atomic(path, body)
    return {"checkpoint_id": cid, "sha256": sha, "path": str(path.relative_to(run_dir))}


# Returns: The newest `budget_checkpoint` event with the file's parsed JSON under "content",
#   or None when there is none, its path leads out of the run directory (judged by name,
#   harness.runtime.own_data.inside), the file cannot be read, or its SHA-256 differs
#   from the event's.
# Errors: Through harness.record.jsonl when audit.jsonl has a corrupt record.
def latest(run_dir: Path) -> dict | None:
    from harness.record.jsonl import read_jsonl

    ev = [e for e in read_jsonl(Path(run_dir) / "audit.jsonl") if e.get("event") == "budget_checkpoint"]
    if not ev:
        return None
    e = ev[-1]
    from harness.runtime.own_data import inside

    # The run's own file: a path out of its directory is not read.
    where = inside(run_dir, e.get("path"))
    if where is None:
        return None
    try:
        data = where.read_bytes()
    except OSError:
        return None
    if hashlib.sha256(data).hexdigest() != e.get("sha256"):
        return None
    return {**e, "content": json.loads(data)}


# ------------------------------------------------------------------ authorisations

# Returns: The run's authorisations.jsonl path.
def _path(run_dir: Path) -> Path:
    return Path(run_dir) / "authorisations.jsonl"


# Context manager holding authorisations.jsonl's exclusive flock.
# Returns: Yields (open file, its parsed records); the file is created when missing.
# Errors: ValueError (json) when a line of the file is not JSON.
@contextlib.contextmanager
def _locked(run_dir: Path):
    p = _path(run_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.seek(0)
            records = [json.loads(line) for line in fh.read().splitlines() if line.strip()]
            yield fh, records
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# Appends one JSON record at the end of the locked file and fsyncs it.
def _append(fh, record: dict) -> None:
    fh.seek(0, os.SEEK_END)
    fh.write(json.dumps(record, sort_keys=True) + "\n")
    fh.flush()
    os.fsync(fh.fileno())


# Returns: The run's decision records, or [] when the file cannot be read or parsed.
def records(run_dir: Path) -> list[dict]:
    try:
        return [json.loads(x) for x in _path(run_dir).read_text().splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


# Returns: A checkpoint's records after its last `withdrawn` or `released` record (those
#   make the checkpoint undecided again).
def _standing(recs: list[dict], checkpoint_id: str) -> list[dict]:
    mine = [r for r in recs if r.get("checkpoint_id") == checkpoint_id]
    last = max((i for i, r in enumerate(mine) if r.get("state") in ("withdrawn", "released")),
               default=-1)
    return mine[last + 1:]


# Returns: The last standing record for a checkpoint, or None when it is undecided.
def state_of(run_dir: Path, checkpoint_id: str) -> dict | None:
    mine = _standing(records(run_dir), checkpoint_id)
    return mine[-1] if mine else None


# Records an approval of more budget bound to the latest checkpoint.
# Inputs: checkpoint_id and checkpoint_sha must name the latest checkpoint; amount_usd
#   must be above 0 and at most base_usd * MAX_ADDITION_FACTOR; the resulting envelope
#   must not pass base_usd * MAX_ENVELOPE_FACTOR; key is the idempotency key.
# Returns: The new `approved` record; with "repeat": True the earlier record with the same
#   key; with "already": True whatever decision already stands for this checkpoint
#   (it is not changed).
# Errors: AuthorisationError when there is no checkpoint, it is not the latest, or an
#   amount limit is broken.
# Side effects: Appends to authorisations.jsonl under the lock.
def approve(run_dir: Path, *, checkpoint_id: str, checkpoint_sha: str, amount_usd: float,
            key: str, base_usd: float) -> dict:
    cp = latest(run_dir)
    if cp is None:
        raise AuthorisationError("this run has no checkpoint to approve")
    if cp["checkpoint_id"] != checkpoint_id or cp["sha256"] != checkpoint_sha:
        raise AuthorisationError("this is not the run's latest checkpoint; reload the page")
    if not (isinstance(amount_usd, int | float) and 0 < amount_usd <= base_usd * MAX_ADDITION_FACTOR):
        raise AuthorisationError(f"the amount must be above $0 and at most "
                                 f"${base_usd * MAX_ADDITION_FACTOR:.2f} per approval")
    before = float(cp["envelope_usd"])
    after = round(before + float(amount_usd), 2)
    if after > base_usd * MAX_ENVELOPE_FACTOR + 1e-9:
        raise AuthorisationError(f"that would make the total ${after:.2f}, above the "
                                 f"${base_usd * MAX_ENVELOPE_FACTOR:.2f} this run may reach")
    with _locked(run_dir) as (fh, recs):
        mine = _standing(recs, checkpoint_id)
        same = next((r for r in mine if r.get("key") == key), None)
        if same is not None:
            return {**same, "repeat": True}
        if mine:
            return {**mine[-1], "already": True}
        rec = {"state": "approved", "approval_id": "ap-" + secrets.token_hex(6),
               "run_id": Path(run_dir).name, "checkpoint_id": checkpoint_id,
               "checkpoint_sha": checkpoint_sha, "workflow_sha256": cp.get("workflow_sha256", ""),
               "amount_usd": round(float(amount_usd), 2), "envelope_before": before,
               "envelope_after": after, "key": key, "ts": time.time()}
        _append(fh, rec)
        return rec


# Records, once, how a run paused at a plan limit (or at connections that need the
#   person's credentials) continues: along its agent's chain from the entry it was on
#   ("how": "plan"), after a limit reset or a fixed connection.
# Inputs: checkpoint_id and checkpoint_sha must name the latest checkpoint, whose content
#   kind must be "plan_limit"; add_usd optionally raises the run's allowance for the
#   chain's paid entries on the same limits as `approve` (base_usd must then be above 0);
#   by is "you" or "automatic" (the continuation scheduler).
# Returns: The new `approved` record (kind "plan_resume"), or the earlier record marked
#   "repeat" or "already" as in `approve`, so a second tab or scheduler gets the first answer.
# Errors: AuthorisationError when there is no checkpoint, it is not the latest, it is not a
#   plan-limit pause, or an amount limit is broken.
# Side effects: Appends to authorisations.jsonl under the lock.
def continue_plan(run_dir: Path, *, checkpoint_id: str, checkpoint_sha: str, key: str,
                  by: str = "you", add_usd: float = 0.0, base_usd: float = 0.0) -> dict:
    cp = latest(run_dir)
    if cp is None:
        raise AuthorisationError("this run has no checkpoint to continue")
    if cp["checkpoint_id"] != checkpoint_id or cp["sha256"] != checkpoint_sha:
        raise AuthorisationError("this is not the run's latest checkpoint; reload the page")
    if (cp.get("content") or {}).get("kind") != "plan_limit":
        raise AuthorisationError("this run paused at its spending threshold, not a plan limit")
    before = float(cp["envelope_usd"])
    add = 0.0
    if add_usd:
        if not (isinstance(add_usd, int | float) and not isinstance(add_usd, bool) and add_usd > 0
                and base_usd > 0 and add_usd <= base_usd * MAX_ADDITION_FACTOR + 1e-9):
            raise AuthorisationError(
                f"the amount must be above $0 and at most ${base_usd * MAX_ADDITION_FACTOR:.2f} "
                "per approval")
        add = round(float(add_usd), 2)
        if before + add > base_usd * MAX_ENVELOPE_FACTOR + 1e-9:
            raise AuthorisationError(
                f"that would make the total ${before + add:.2f}, above the "
                f"${base_usd * MAX_ENVELOPE_FACTOR:.2f} this run may reach")
    with _locked(run_dir) as (fh, recs):
        mine = _standing(recs, checkpoint_id)
        same = next((r for r in mine if r.get("key") == key), None)
        if same is not None:
            return {**same, "repeat": True}
        if mine:
            return {**mine[-1], "already": True}
        rec = {"state": "approved", "kind": "plan_resume", "how": "plan", "by": by,
               "approval_id": "ap-" + secrets.token_hex(6), "run_id": Path(run_dir).name,
               "checkpoint_id": checkpoint_id, "checkpoint_sha": checkpoint_sha,
               "workflow_sha256": cp.get("workflow_sha256", ""), "amount_usd": add,
               "envelope_before": before, "envelope_after": round(before + add, 2), "key": key,
               "ts": time.time()}
        _append(fh, rec)
        return rec


# Records that the paused run ends and keeps its work.
# Inputs: checkpoint_id must be the latest checkpoint's id (its SHA-256 is not checked here).
# Returns: The new `ended` record, or the standing decision marked "already".
# Errors: AuthorisationError when it is not the latest checkpoint.
def end(run_dir: Path, *, checkpoint_id: str, key: str) -> dict:
    cp = latest(run_dir)
    if cp is None or cp["checkpoint_id"] != checkpoint_id:
        raise AuthorisationError("this is not the run's latest checkpoint; reload the page")
    with _locked(run_dir) as (fh, recs):
        mine = _standing(recs, checkpoint_id)
        if mine:
            return {**mine[-1], "already": True}
        rec = {"state": "ended", "run_id": Path(run_dir).name, "checkpoint_id": checkpoint_id,
               "key": key, "ts": time.time()}
        _append(fh, rec)
        return rec


# Withdraws an approval nothing has applied (a resume that never began), only while it is
#   the checkpoint's standing decision and still `approved`; the checkpoint is undecided
#   again and a resume presenting the withdrawn approval is refused by `apply`.
# Returns: The `withdrawn` record, or the approval marked withdrawn and "already" when
#   nothing stands any more.
# Errors: AuthorisationError when the approval id is unknown or the standing decision is
#   not this approval in state `approved`.
def withdraw(run_dir: Path, *, approval_id: str, key: str) -> dict:
    with _locked(run_dir) as (fh, recs):
        mine = [r for r in recs if r.get("approval_id") == approval_id]
        if not mine:
            raise AuthorisationError(f"no approval {approval_id!r} for this run")
        standing = _standing(recs, mine[0]["checkpoint_id"])
        last = standing[-1] if standing else {}
        if last.get("state") == "withdrawn" or not standing:
            return {**mine[-1], "state": "withdrawn", "already": True}
        if last.get("state") != "approved" or last.get("approval_id") != approval_id:
            raise AuthorisationError(f"approval {approval_id!r} cannot be withdrawn: it was "
                                     f"{last.get('state')}"
                                     + (f" by {last['new_run_id']}" if last.get("new_run_id") else ""))
        rec = {"state": "withdrawn", "approval_id": approval_id, "run_id": Path(run_dir).name,
               "checkpoint_id": mine[0]["checkpoint_id"], "key": key, "ts": time.time()}
        _append(fh, rec)
        return rec


# Releases an approval that a resumed run applied and then refused to start with (its
#   record ends on a `run_failed` refusal before any work), so the checkpoint is
#   undecided again. The applied record stays; only its standing changes.
# Inputs: refused is the refusal reason (first 600 characters kept).
# Returns: The `released` record, or the approval marked released and "already".
# Errors: AuthorisationError when the approval id is unknown or the standing decision is
#   not this approval in state `applied`.
def release(run_dir: Path, *, approval_id: str, key: str, refused: str) -> dict:
    with _locked(run_dir) as (fh, recs):
        mine = [r for r in recs if r.get("approval_id") == approval_id]
        if not mine:
            raise AuthorisationError(f"no approval {approval_id!r} for this run")
        standing = _standing(recs, mine[0]["checkpoint_id"])
        last = standing[-1] if standing else {}
        if not standing or last.get("state") == "released":
            return {**mine[-1], "state": "released", "already": True}
        if last.get("state") != "applied" or last.get("approval_id") != approval_id:
            raise AuthorisationError(f"approval {approval_id!r} is {last.get('state')}, not applied "
                                     "by a resume that refused")
        rec = {"state": "released", "approval_id": approval_id, "run_id": Path(run_dir).name,
               "checkpoint_id": mine[0]["checkpoint_id"], "refused_by": last.get("new_run_id", ""),
               "refused": str(refused)[:600], "key": key, "ts": time.time()}
        _append(fh, rec)
        return rec


# Marks an approval applied by one resumed run.
# Returns: The `applied` record (the approval's fields plus new_run_id, without its key).
# Errors: AuthorisationError when the approval id is unknown or it is no longer the
#   standing `approved` decision: a second resume presenting it is refused.
def apply(run_dir: Path, *, approval_id: str, new_run_id: str) -> dict:
    with _locked(run_dir) as (fh, recs):
        mine = [r for r in recs if r.get("approval_id") == approval_id]
        if not mine:
            raise AuthorisationError(f"no approval {approval_id!r} for this run")
        standing = _standing(recs, mine[0]["checkpoint_id"])
        last = standing[-1] if standing else {"state": "withdrawn"}
        if last.get("state") != "approved" or last.get("approval_id") != approval_id:
            raise AuthorisationError(f"approval {approval_id!r} was already "
                                     f"{last.get('state')} (by {last.get('new_run_id', 'another run')})")
        rec = {**mine[0], "state": "applied", "new_run_id": new_run_id, "ts": time.time()}
        rec.pop("key", None)
        _append(fh, rec)
        return rec
