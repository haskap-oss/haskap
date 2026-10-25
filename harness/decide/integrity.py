# harness/decide/integrity.py
# Purpose: Decides a run's post-run integrity state (pending, passed, failed, indeterminate) and whether it blocks approval.
# Used by: harness.cli (writes postrun_result through result_fields), harness.decide.postrun,
#   harness.github.publish (require_integrity refuses), harness.ui.{reader,server,troubleshooting}.
# The gate says whether the change passed its tests and reviews. Post-run validation
# (harness.decide.postrun) says whether the run's own records show it was produced the way
# it was configured: every call accounted for, every tool call guarded, every billing route
# as set. Only state "passed" permits approval and publication:
# harness.github.publish.require_integrity refuses every other state through `refusal`
# (and a validation bound to another candidate). harness.github.stages asks it through
# publish.candidate_of when the UI checks or authorizes an operation, and again before the
# approval is recorded and before every write to GitHub. Approval cannot stand in for it.
# States: pending (the run is still going, or ended less than GRACE_SECONDS ago by its
# heartbeat and its checks may still be running); passed (the last postrun_result found no
# required violation, nothing that changes the outcome was recorded after it, its evidence
# digest still matches the files on disk, and the candidate it bound is the one the last
# gate judged); failed (a required check found a violation); indeterminate (required
# evidence missing, a damaged audit line, no result after the grace period, a run refused
# before anything ran, evidence or candidate changed after validation, or an inconsistent
# result). Nothing is backfilled.
# INFORMATIONAL findings are warnings and never block; MISSING_EVIDENCE findings make the
# state indeterminate; every other invariant (listed in FAILED_CHECKS or not) is a failure.
# Deterministic: no SDK, litellm or HTTP imports.

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path

PENDING, PASSED, FAILED, INDETERMINATE = "pending", "passed", "failed", "indeterminate"
STATES = (PENDING, PASSED, FAILED, INDETERMINATE)

# Required: the evidence is there and shows a violation. Listed for readers:
# classify() treats every invariant not in the two sets below as one.
FAILED_CHECKS = frozenset({
    "stage-ceiling-unused", "model-slot-never-invoked", "gate-rule-not-evaluated",
    "proxy-call-without-span", "unmetered-spend", "replayed-span-spent",
    "role-instructions-missing", "unexpected-billing-route", "scrub-not-verified",
    "archive-unverified", "delegation-unaccounted", "delegation-misattributed",
    "research-unaccounted", "review-independence",
    # An investigation ended report_ready with nothing found.
    "report-without-findings",
})
# Required: the evidence a check needs is missing or cannot be attributed.
MISSING_EVIDENCE = frozenset({
    "pathguard-not-enforced", "proxy-log-missing", "span-without-grant",
    "subscription-call-unverified", "plan-call-without-span", "scrub-not-recorded",
    "archive-empty", "archive-incomplete", "archive-not-written", "archive-record-incomplete",
})
# Informational: reported, never blocking. A call the egress proxy refused is
# the boundary holding, not a gap in the record.
INFORMATIONAL = frozenset({"proxy-refused-a-call"})

# What a result is bound to, besides the audit before it.
EVIDENCE_FILES = ("spans.jsonl", "hooks.jsonl", "proxy.jsonl", "workflow.json")
# How long after a run ends its validation may still be running.
GRACE_SECONDS = 120


# Sorts violations ({"invariant", "detail"}) into required failures, missing evidence and warnings.
# Returns: {"state", "failed", "missing", "warnings"}: state is failed with any failure,
#   else indeterminate with any missing evidence, else passed.
def classify(violations: Sequence[Mapping]) -> dict:
    failed, missing, warnings = [], [], []
    for v in violations:
        row = {"invariant": str(v.get("invariant") or ""), "detail": str(v.get("detail") or "")}
        name = row["invariant"]
        if name in INFORMATIONAL:
            warnings.append(row)
        elif name in MISSING_EVIDENCE:
            missing.append(row)
        else:
            failed.append(row)
    state = FAILED if failed else INDETERMINATE if missing else PASSED
    return {"state": state, "failed": failed, "missing": missing, "warnings": warnings}


# Returns: The audit log's lines, or [] when it cannot be read.
def _lines(run_dir: Path) -> list[str]:
    try:
        return (Path(run_dir) / "audit.jsonl").read_text().splitlines()
    except OSError:
        return []


# Returns: The line numbers of completed audit lines that are not JSON objects (an
#   unfinished last line is being written, not damaged); [] on any error.
def damaged_lines(run_dir: Path) -> list[int]:
    from harness.record import jsonl

    try:
        return [int(p["line"]) for p in jsonl.read_tolerant(Path(run_dir) / "audit.jsonl").problems]
    except Exception:  # noqa: BLE001 - never a reason there is no answer
        return []


# Returns: One dict per line ({} for a line that is not a JSON object), keeping positions.
def _parse(lines: Sequence[str]) -> list[dict]:
    out = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            e = {}
        out.append(e if isinstance(e, dict) else {})
    return out


# Returns: One SHA-256 over what a validation read: the given audit lines, then the SHA-256
#   (or "absent") of spans.jsonl, hooks.jsonl, proxy.jsonl and workflow.json.
def evidence_digest(run_dir: Path, audit_lines: Sequence[str]) -> str:
    h = hashlib.sha256()
    for line in audit_lines:
        h.update(line.encode() + b"\n")
    for name in EVIDENCE_FILES:
        p = Path(run_dir) / name
        try:
            part = hashlib.sha256(p.read_bytes()).hexdigest()
        except OSError:
            part = "absent"
        h.update(f"{name}:{part}\n".encode())
    return h.hexdigest()


# Returns: The bound identity of the candidate the last gate judged in these records
#   (taken_up_candidate.bound(judged(...)): branch, diff, base, commit, tree, identity
#   version); {} with no gate.
def candidate_in(audit: Sequence[Mapping]) -> dict:
    from harness.record import taken_up_candidate

    return taken_up_candidate.bound(taken_up_candidate.judged(audit))


# Returns: The fields of the run's postrun_result: the classified violations, the evidence
#   digest of the audit and evidence files on disk now, and the gated candidate. The caller
#   (harness.cli) writes it as the run's last record.
def result_fields(run_dir: Path, violations: Sequence[Mapping]) -> dict:
    lines = _lines(run_dir)
    return {**classify(violations), "evidence_sha256": evidence_digest(run_dir, lines),
            "gated_candidate": candidate_in(_parse(lines))}


# Returns: When the run's heartbeat says it ended (POSIX seconds), or None when it has not
#   ended or the heartbeat cannot be read.
def _ended_at(run_dir: Path) -> float | None:
    try:
        hb = json.loads((Path(run_dir) / "heartbeat.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(hb, dict) or not hb.get("ended"):
        return None
    try:
        return datetime.fromisoformat(str(hb.get("ts"))).timestamp()
    except ValueError:
        return None


# Computes the run's integrity state from audit.jsonl and heartbeat.json.
# Inputs: now (POSIX seconds, default the current time) is compared with the run's end
#   for the GRACE_SECONDS period.
# Returns: {"state", "reasons" (sentences saying why it is not passed), "warnings",
#   "candidate"}. Only the last postrun_result counts, and it is indeterminate when a gate,
#   build or ticket_outcome was recorded after it, when evidence_digest of the lines before
#   it differs from the recorded one, when its gated_candidate is not the judged candidate
#   (taken_up_candidate.not_bound, which compares every BOUND field as text), when it binds
#   another identity version, or when any BOUND field (branch, change, base, commit, tree)
#   is unknown on either side, when it names an unknown state, or when it says passed while
#   listing required findings. A damaged completed audit line makes the state indeterminate
#   whatever the result says.
def state(run_dir: Path, *, now: float | None = None) -> dict:
    lines = _lines(run_dir)
    audit = _parse(lines)
    cut = damaged_lines(run_dir)
    if cut:
        # A completed line that is not a record: whatever it held (a result, an
        # approval, a failure) cannot be told, so the record cannot vouch for
        # the run, even when a result that survives matches the evidence.
        shown = ", ".join(str(n) for n in cut[:6]) + (f" and {len(cut) - 6} more" if len(cut) > 6 else "")
        return {"state": INDETERMINATE, "warnings": [], "candidate": candidate_in(audit),
                "reasons": [(f"The run's decision trail is damaged ({'line' if len(cut) == 1 else 'lines'} "
                             f"{shown}), so no validation result can be relied on.")]}
    found = [i for i, e in enumerate(audit) if e.get("event") == "postrun_result"]
    if not found:
        ended = any(e.get("event") == "run_end" for e in audit)
        if any(e.get("event") == "run_failed" and e.get("outcome") == "refused" for e in audit):
            return {"state": INDETERMINATE, "warnings": [], "candidate": candidate_in(audit),
                    "reasons": [("The run was refused before anything ran, so there is nothing "
                                 "to validate or approve.")]}
        if not ended:
            return {"state": PENDING, "warnings": [], "candidate": candidate_in(audit),
                    "reasons": ["The run has not finished; its post-run checks run when it ends."]}
        at = _ended_at(run_dir)
        if at is not None and (now or time.time()) - at < GRACE_SECONDS:
            return {"state": PENDING, "warnings": [], "candidate": candidate_in(audit),
                    "reasons": ["The run's post-run checks are running."]}
        return {"state": INDETERMINATE, "warnings": [], "candidate": candidate_in(audit),
                "reasons": [("The run ended and its post-run validation never completed, so "
                             "there is no integrity result.")]}
    i = found[-1]
    r = audit[i]
    reasons: list[str] = []
    if any(e.get("event") in ("gate", "build", "ticket_outcome") for e in audit[i + 1:]):
        reasons.append("The run recorded more work after its validation.")
    if r.get("evidence_sha256") != evidence_digest(run_dir, lines[:i]):
        reasons.append("The run's evidence changed after it was validated.")
    cand = candidate_in(audit[:i])
    from harness.record import taken_up_candidate

    # Every identity field must be known: an unknown value matches nothing, so a
    # candidate whose branch, change, base, commit or tree the record cannot tell is
    # bound by no validation.
    why = taken_up_candidate.not_bound(r.get("gated_candidate") or {},
                                       taken_up_candidate.judged(audit[:i]))
    if why:
        reasons.append(f"The validation applies to no candidate: {why}.")
    warnings = [f"{w.get('invariant')}: {w.get('detail')}" for w in r.get("warnings") or []]
    if reasons:
        return {"state": INDETERMINATE, "reasons": reasons, "warnings": warnings, "candidate": cand}
    recorded = r.get("state")
    if recorded not in (PASSED, FAILED, INDETERMINATE):
        return {"state": INDETERMINATE, "warnings": warnings, "candidate": cand,
                "reasons": [f"The run's integrity result names no known state ({recorded!r})."]}
    found_reasons = [f"{v.get('invariant')}: {v.get('detail')}"
                     for v in [*(r.get("failed") or []), *(r.get("missing") or [])]]
    if recorded == PASSED and found_reasons:
        return {"state": INDETERMINATE, "warnings": warnings, "candidate": cand,
                "reasons": ["The run's integrity result says passed but lists required findings."]
                + found_reasons}
    return {"state": recorded, "reasons": found_reasons, "warnings": warnings, "candidate": cand}


# Returns: Why a run in this integrity state cannot be approved or published, as
#   (sentence, kind, recovery) with kind integrity_pending, integrity_failed or
#   integrity_indeterminate; None only for state "passed".
def refusal(st: Mapping) -> tuple[str, str, str] | None:
    s = st.get("state")
    if s == PASSED:
        return None
    first = (st.get("reasons") or [""])[0]
    if s == PENDING:
        return ("post-run integrity validation has not completed" + (f": {first}" if first else ""),
                "integrity_pending", "wait for the run's post-run checks to finish, then approve")
    if s == FAILED:
        return ("post-run integrity validation failed: " + "; ".join(st.get("reasons") or []),
                "integrity_failed", ("approval cannot override a failed integrity check; read "
                                     "the findings and run the task again"))
    return ("post-run integrity validation is indeterminate: " + "; ".join(st.get("reasons") or []),
            "integrity_indeterminate", ("approval cannot stand in for missing integrity "
                                        "evidence; run the task again"))
