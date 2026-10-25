# harness/loop/ledger.py
# Purpose: The work ledger of a loop run: requirement statuses, evidence, findings and next actions.
# Used by: harness.loop.engine, harness.loop.detectors, harness.loop.repair, harness.ui.due_view.
#
# The ledger section of the run state: requirements, their status, the evidence
# behind each status, the open findings and the next actions. What this module
# enforces: propose (a worker's completion.claims_done) only moves an item to
# proposed and never verifies; verify and fail accept only a verifier named
# haskap:tests|measure|records|citations or evaluator:<agent>@<model> (LedgerError
# otherwise), and verify needs at least one evidence reference. Evidence is bound
# to the commit it was produced on, and reopen_for re-opens items bound to another
# commit unless a recorded rule carries them. Who may set waived (a person's
# "accept as incomplete") or unresolved_reported (where the workflow's success
# allows it) is decided by the callers, not checked here. The verdict on ticket
# criteria is the completeness report's (harness.decide.completeness: covered is
# the only status that verifies, by its verified_by); from_completeness maps it
# and does not judge again. Pure functions over the ledger dict: no SDK, no model.

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

STATUSES = ("open", "proposed", "verified", "failed", "unresolved_reported", "waived")
# Each status in a person's words, as a loop's report says it (harness.loop.engine).
STATUS_WORDS = {"open": "Open", "proposed": "Answered, not verified yet", "verified": "Verified",
                "failed": "Failed", "unresolved_reported": "Unresolved: reported as open",
                "waived": "Waived"}
# What a person may accept as done for a required item.
DONE = frozenset({"verified", "waived"})
# Haskap's own verifiers; "haskap:check" is an objective check of the candidate (a criterion
# checked by its own facts, such as the CAD check's measurements: harness.decide.completeness).
HASKAP_BY = ("haskap:tests", "haskap:measure", "haskap:records", "haskap:citations",
             "haskap:check")


# Raised for a status change the ledger's rules do not allow, or an unknown item (a Haskap
# defect).
class LedgerError(ValueError):
    pass


# Returns the identity of the frozen requirement and constraint list: sha256 of their ids,
# texts and required flags as canonical JSON.
def accepted_sha256(items: Sequence[Mapping], constraints: Sequence[Mapping]) -> str:
    body = {"items": [{"id": i["id"], "text": i["text"], "required": i.get("required", True)}
                      for i in items],
            "constraints": [{"id": c["id"], "text": c["text"]} for c in constraints]}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# Returns a new ledger item, open with no evidence; predicate marks a process requirement
# shown by a closed predicate over records.
def item(id: str, text: str, kind: str, *, source: str, required: bool = True,
         predicate: str = "") -> dict[str, Any]:
    out = {"id": id, "text": text, "kind": kind, "required": required, "source": source,
           "status": "open", "proposed": {}, "verified": {}, "evidence": [], "attempts": 0,
           "repairs": 0, "last_finding": ""}
    if predicate:
        # A process requirement: the closed predicate over records that shows it.
        out["predicate"] = predicate
    return out


# Returns a new ledger over items with the accepted list's digest.
# Errors: LedgerError on duplicate requirement ids.
def seed(items: Sequence[Mapping], constraints: Sequence[Mapping]) -> dict[str, Any]:
    items = [dict(i) for i in items]
    ids = [i["id"] for i in items]
    if len(ids) != len(set(ids)):
        raise LedgerError("duplicate requirement ids: " + ", ".join(sorted(
            {x for x in ids if ids.count(x) > 1})))
    return {"accepted_sha256": accepted_sha256(items, constraints), "items": items,
            "findings": [], "next_actions": []}


# Returns the item rid.
# Errors: LedgerError when the ledger has none.
def get(ledger: Mapping, rid: str) -> dict[str, Any]:
    for it in ledger["items"]:
        if it["id"] == rid:
            return it
    raise LedgerError(f"no requirement {rid!r} in the ledger")


# Tells whether rid is a process item (P-..., or kind "process"): Haskap's own, judged from
# its records at the final verification, never a builder's milestone work.
def haskap_item(ledger: Mapping, rid: str) -> bool:
    if rid.startswith("P-"):
        return True
    return any(i["id"] == rid and i["kind"] == "process" for i in ledger["items"])


# Takes an item no milestone can verify off the milestone's requirements (required False,
# moved_to_final set) so it is judged at the final verification; a done item is left as it is.
# Errors: LedgerError through get.
def to_final(ledger: dict, rid: str, why: str) -> None:
    it = get(ledger, rid)
    if it["status"] not in DONE:
        it["required"] = False
        it["moved_to_final"] = why


# Returns the item ids, filtered by kind and required when given.
def ids(ledger: Mapping, *, kind: str | None = None, required: bool | None = None) -> list[str]:
    return [i["id"] for i in ledger["items"]
            if (kind is None or i["kind"] == kind)
            and (required is None or bool(i.get("required", True)) == required)]


# Adds an item the accepted scope already implies (a question, a milestone, a claim under
# reproduction) when its id is not there.
# Returns: True when added.
def add(ledger: dict, new: Mapping) -> bool:
    if any(i["id"] == new["id"] for i in ledger["items"]):
        return False
    ledger["items"].append(dict(new))
    return True


# Records a worker's claim that these items are done: open, failed or proposed items move
# to proposed; verified and other statuses stay; unknown ids are ignored.
# Returns: the ids moved to proposed.
def propose(ledger: dict, rids: Iterable[str], *, by: str, call: str, version: int,
            claim: str = "") -> list[str]:
    moved = []
    for rid in rids:
        try:
            it = get(ledger, rid)
        except LedgerError:
            continue
        if it["status"] in ("open", "failed", "proposed"):
            it["status"] = "proposed"
            it["proposed"] = {"by": by, "call": call, "version": version, "claim": claim[:300]}
            moved.append(rid)
    return moved


# Records Haskap's (or the Evaluator's) verification of rid, binding each evidence entry to
# commit unless it names its own.
# Inputs: by is one verifier or several joined by "; ", each in HASKAP_BY or "evaluator:...".
# Returns: True when the status changed.
# Errors: LedgerError for any other verifier, no evidence, or an unknown rid.
def verify(ledger: dict, rid: str, *, by: str, evidence: Sequence[Mapping], version: int,
           at: str = "", commit: str = "") -> bool:
    # One verifier, or several that verified it together ("haskap:measure;
    # evaluator:..." for a rubric): each must be Haskap's or the Evaluator's.
    if not all(p in HASKAP_BY or p.startswith("evaluator:") for p in by.split("; ")):
        raise LedgerError(f"{by!r} cannot verify a requirement")
    if not evidence:
        raise LedgerError(f"{rid}: verified with no evidence reference")
    it = get(ledger, rid)
    changed = it["status"] != "verified"
    it["status"] = "verified"
    it["verified"] = {"by": by, "version": version, "at": at, "commit": commit}
    it["evidence"] = [dict(e, commit=e.get("commit", commit)) for e in evidence]
    return changed


# Records Haskap's (or the Evaluator's) failure of rid with its evidence on commit.
# Returns: True when the status or its evidence references changed.
# Errors: LedgerError for any other by, or an unknown rid.
def fail(ledger: dict, rid: str, *, by: str, evidence: Sequence[Mapping], version: int,
         commit: str = "") -> bool:
    if not (by in HASKAP_BY or by.startswith("evaluator:")):
        raise LedgerError(f"{by!r} cannot fail a requirement")
    it = get(ledger, rid)
    changed = it["status"] != "failed" or [e.get("ref") for e in it["evidence"]] != \
        [e.get("ref") for e in evidence]
    it["status"] = "failed"
    it["verified"] = {}
    it["evidence"] = [dict(e, commit=e.get("commit", commit)) for e in evidence]
    it["failed_at"] = {"by": by, "version": version, "commit": commit}
    return changed


# Marks rid as having no result on the current artifact: a verified, failed or proposed item
# goes back to open (with note).
# Returns: True when the status changed.
def unknown(ledger: dict, rid: str, *, note: str = "") -> bool:
    it = get(ledger, rid)
    if it["status"] in ("verified", "failed", "proposed"):
        it["status"] = "open"
        it["verified"] = {}
        if note:
            it["note"] = note
        return True
    return False


# Marks rid unresolved_reported with why and the records it cites. Not checked against the
# workflow here.
def report_unresolved(ledger: dict, rid: str, *, why: str, refs: Sequence[str], version: int
                      ) -> None:
    it = get(ledger, rid)
    it["status"] = "unresolved_reported"
    it["unresolved"] = {"why": why, "refs": list(refs), "version": version}


# Re-opens, for a new candidate commit, the verified or failed items whose evidence is bound
# only to other commits, except carried (a recorded rule keeps them, such as a milestone's
# criteria while its regression re-run passes).
# Returns: the re-opened ids.
def reopen_for(ledger: dict, commit: str, *, carried: Iterable[str] = ()) -> list[str]:
    keep = set(carried)
    out = []
    for it in ledger["items"]:
        if it["id"] in keep or it["status"] not in ("verified", "failed"):
            continue
        bound = {e.get("commit") for e in it["evidence"] if e.get("commit")}
        if bound and commit not in bound:
            it["status"] = "open"
            it["verified"] = {}
            out.append(it["id"])
    return out


# Returns the required items (in focus when given) that are not done (verified or waived,
# plus unresolved_reported when allowed). An item carried to a later loop's verdict
# (due_later) is not counted here.
def unmet(ledger: Mapping, focus: Iterable[str] | None = None, *,
          allow_unresolved: bool = False) -> list[str]:
    done = DONE | ({"unresolved_reported"} if allow_unresolved else set())
    want = set(focus) if focus is not None else None
    return [i["id"] for i in ledger["items"]
            if i.get("required", True) and i["status"] not in done and not i.get("due_later")
            and (want is None or i["id"] in want)]


# In a composed plan's earlier loop: keeps rid open here, due at the final loop's verdict
# (harness.loop.carry). A done item is left as it is.
# Returns: True when newly carried or carried with a different due record.
def carry_later(ledger: dict, rid: str, due: Mapping) -> bool:
    it = get(ledger, rid)
    if it["status"] in DONE:
        return False
    new = it.get("due_later") != dict(due)
    it["status"] = "open"
    it["verified"] = {}
    it["due_later"] = dict(due)
    return new


# Tells whether no required item is left undone.
def complete(ledger: Mapping, *, allow_unresolved: bool = False) -> bool:
    return not unmet(ledger, allow_unresolved=allow_unresolved)


# Returns the ids of the verified items.
def verified_ids(ledger: Mapping) -> list[str]:
    return [i["id"] for i in ledger["items"] if i["status"] == "verified"]


# Appends an open finding and marks it as the last finding of each item it names (unknown
# ids are skipped).
# Returns: its id (F<n>).
def add_finding(ledger: dict, *, detector: str, requirement_ids: Sequence[str], detail: str,
                refs: Sequence[str] = (), blocking: bool, iteration: int, version: int) -> str:
    fid = f"F{len(ledger['findings']) + 1}"
    ledger["findings"].append({"id": fid, "detector": detector,
                               "requirement_ids": list(requirement_ids), "detail": detail,
                               "refs": list(refs), "blocking": blocking, "open": True,
                               "iteration": iteration, "version": version})
    for rid in requirement_ids:
        try:
            get(ledger, rid)["last_finding"] = fid
        except LedgerError:
            pass
    return fid


# Returns the open findings, only the blocking or non-blocking ones when blocking is given.
def open_findings(ledger: Mapping, *, blocking: bool | None = None) -> list[dict]:
    return [f for f in ledger["findings"] if f["open"]
            and (blocking is None or f["blocking"] == blocking)]


# Closes the open findings whose items are all in requirement_ids (the evidence answered
# them).
# Returns: the closed ids.
def close_findings(ledger: dict, requirement_ids: Iterable[str]) -> list[str]:
    done = set(requirement_ids)
    out = []
    for f in ledger["findings"]:
        if f["open"] and f["requirement_ids"] and set(f["requirement_ids"]) <= done:
            f["open"] = False
            out.append(f["id"])
    return out


# Appends an open next action for assignee.
# Returns: its id (N<n>).
def add_next_action(ledger: dict, *, assignee: str, requirement_ids: Sequence[str],
                    from_findings: Sequence[str], brief: str, state: str, version: int) -> str:
    nid = f"N{len(ledger['next_actions']) + 1}"
    ledger["next_actions"].append({"id": nid, "assignee": assignee,
                                   "requirement_ids": list(requirement_ids),
                                   "from_findings": list(from_findings), "brief": brief,
                                   "state": state, "version": version, "open": True})
    return nid


# Closes the open next actions whose items are all in requirement_ids.
# Returns: their ids.
def close_actions(ledger: dict, requirement_ids: Iterable[str]) -> list[str]:
    done = set(requirement_ids)
    out = []
    for n in ledger["next_actions"]:
        if n.get("open", True) and n["requirement_ids"] and set(n["requirement_ids"]) <= done:
            n["open"] = False
            out.append(n["id"])
    return out


# Applies a completeness report (Report.record()) to the ticket criteria items in the
# ledger (in focus when given): covered with Haskap's verified_by verifies; covered by a
# reviewer's judgement or left to the person (the CAD Reviewer's 3D statement, a dispute the
# person decides: verified_by not Haskap's) stays unverified and is the person's on Approve,
# not required of the loop on this candidate (for_person); failing fails (by haskap:tests,
# haskap:measure or haskap:records according to its basis); anything else (unverified,
# review_only, uncovered) is set unknown.
# Returns: {"verified", "failed", "unknown", "not_repairable", "for_person"} id lists;
#   not_repairable are unknown items no builder's repair can show.
def from_completeness(ledger: dict, report_record: Mapping, *, version: int, commit: str,
                      ref: str, focus: Iterable[str] | None = None) -> dict[str, list[str]]:
    want = set(focus) if focus is not None else None
    out: dict[str, list[str]] = {"verified": [], "failed": [], "unknown": [], "not_repairable": [],
                                 "for_person": []}
    for c in report_record.get("criteria") or ():
        rid = c["id"]
        if want is not None and rid not in want:
            continue
        try:
            it = get(ledger, rid)
        except LedgerError:
            continue
        if "for_person" in it:
            # Left to the person on an earlier candidate: required again on this one.
            it["required"] = bool(it.pop("for_person"))
        by = str(c.get("verified_by") or "")
        if c["status"] == "covered" and by and not all(
                p in HASKAP_BY or p.startswith("evaluator:") for p in by.split("; ")):
            it["for_person"] = bool(it.get("required", True))
            it["required"] = False
            it["status"], it["verified"] = "open", {}
            it["note"] = f"{by}: judged, not verified by Haskap; you decide on Approve"
            out["for_person"].append(rid)
            continue
        ev = [{"kind": e.get("kind", "test"),
               "ref": f"{ref}#{e.get('test') or e.get('name') or e.get('role') or ''}",
               "result": e.get("result", "")} for e in c.get("evidence") or ()]
        if c["status"] == "covered" and c.get("verified_by"):
            verify(ledger, rid, by=c["verified_by"],
                   evidence=[e for e in ev if e["result"] == "passed"] or ev,
                   version=version, commit=commit)
            out["verified"].append(rid)
        elif c["status"] == "failing":
            fail(ledger, rid, by="haskap:tests" if c.get("basis") == "test" else
                 "haskap:measure" if c.get("basis") == "check" else "haskap:records",
                 evidence=[e for e in ev if e["result"] == "failed"] or ev,
                 version=version, commit=commit)
            out["failed"].append(rid)
        else:
            unknown(ledger, rid, note=f"{c['status']}: " + "; ".join(c.get("notes") or ())[:300])
            out["unknown"].append(rid)
            # Not the builders' to repair: Haskap has no record that can show
            # it, or it is about how the run went (reviews held, delegation, a
            # protected input) and the run's records hold nothing for it
            # (harness.decide.criterion_kind). A repair would ask a model for
            # what only Haskap's own records can show.
            if c.get("evidence_path") is False or (
                    c.get("kind") in ("process", "protected") and c["status"] == "uncovered"
                    and not set(c.get("unshown") or ()) & {"tests", "measure"}):
                out["not_repairable"].append(rid)
    return out
