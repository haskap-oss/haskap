# harness/record/taken_up_candidate.py
# Purpose: Identifies the candidate a run's last gate judged, including one taken up from the
#   run it resumes, from the run's records.
# Used by: harness.context.project_sources.

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

EVENT = "candidate_taken_up"


# Returns: The run's own `candidate_taken_up` records, the last of each (round, candidate),
#   each with "recorded_as" (its branch) and "how": "recorded".
def recorded(raw: Sequence[Mapping]) -> list[dict]:
    out: dict[tuple, dict] = {}
    for e in raw:
        if e.get("event") == EVENT:
            out[(e.get("round"), e.get("candidate_id"))] = {**e, "recorded_as": e.get("branch"),
                                                            "how": "recorded"}
    return list(out.values())


# Returns: The `candidate_taken_up` record of the candidate the last gate judged (same
#   branch and round), or None when there is no gate or no such record (run_dir is not used).
def of_gate(run_dir: Path | None, raw: Sequence[Mapping]) -> dict | None:
    gates = [e for e in raw if e.get("event") == "gate"]
    if not gates:
        return None
    gate = gates[-1]
    mine = [e for e in recorded(raw) if e.get("branch") == gate.get("branch")
            and e.get("round") == gate.get("round")]
    return mine[-1] if mine else None


# ---------------------------------------------------------------- identity

_LOOP_ID = re.compile(r"(.+)-b([0-9]+)")


# Returns: The loop's id of a build, "<candidate_id>-b<n>" (n is the round its build record names).
def loop_id(candidate_id: str, n: int) -> str:
    return f"{candidate_id}-b{int(n)}"


# Returns: (candidate_id, serial) of a loop id; None for any other name.
def loop_parts(cid: str) -> tuple[str, int] | None:
    m = _LOOP_ID.fullmatch(cid or "")
    return (m.group(1), int(m.group(2))) if m else None


# Identifies the candidate the run's last gate judged, from the records.
# Returns: {round, branch, candidate_id, ids, commit, tree, diff_sha256, base_sha, built_in,
#   how, reviewed}, or {} with no gate. how: "built" (a build of the gate's branch in this
#   run), "taken_up" (its candidate_taken_up record) or "" (none on record: not a candidate
#   anything approves). ids: the names its records use. reviewed: the commits its reviews in
#   the gate's round examined (`scrub_verified`). commit and tree: a taken-up candidate's
#   recorded ones; otherwise (built, or none on record) the single commit its reviews
#   examined (tree only when exactly one is recorded for it), or for a gate recorded with
#   reviewed false (no shared code review) the ones the gate names; "" when none or several
#   (unknown). base_sha is the first `working_copy` record's.
def judged(raw: Sequence[Mapping]) -> dict:
    gates = [e for e in raw if e.get("event") == "gate"]
    if not gates:
        return {}
    gate = gates[-1]
    rnd, branch = gate.get("round"), str(gate.get("branch") or "")
    builds = [e for e in raw if e.get("event") == "build" and e.get("branch") == branch]
    copies = [e for e in raw if e.get("event") == "working_copy"]
    taken = None if builds else of_gate(None, raw)
    commit = tree = built_in = ""
    if builds:
        b = builds[-1]
        how, cid, diff = "built", str(b.get("candidate_id") or ""), str(b.get("diff_sha256") or "")
        ids = {cid, loop_id(cid, int(b.get("round") or 0))} if cid else set()
    elif taken is not None:
        how, cid, diff = "taken_up", str(taken.get("candidate_id") or ""), str(
            taken.get("diff_sha256") or "")
        ids = {cid, str(taken.get("build_candidate_id") or cid)}
        commit, tree = str(taken.get("commit") or ""), str(taken.get("tree") or "")
        built_in = str(taken.get("built_in") or "")
    else:
        # Nothing on record is the candidate: the gate's name says which
        # records were of it (a loop id), and no more.
        how, cid, diff = "", branch, ""
        parts = loop_parts(branch)
        ids = {branch, parts[0]} if parts else set()
    ids.discard("")
    scrubs = [e for e in raw if e.get("event") == "scrub_verified" and e.get("round") == rnd
              and str(e.get("candidate_id") or "") in ids]
    reviewed = sorted({str(e["commit"]) for e in scrubs if e.get("commit")})
    if how != "taken_up" and len(reviewed) == 1:
        commit = reviewed[0]
        trees = {str(e.get("tree") or "") for e in scrubs if e.get("commit") == commit} - {""}
        tree = trees.pop() if len(trees) == 1 else ""
    elif how != "taken_up" and gate.get("reviewed") is False and gate.get("commit"):
        # A candidate whose kinds declare no shared code review: its gate names it.
        commit, tree = str(gate["commit"]), str(gate.get("tree") or "")
    return {"round": rnd, "branch": str(taken.get("branch")) if taken else branch,
            "candidate_id": cid, "ids": sorted(ids), "commit": commit, "tree": tree,
            "diff_sha256": diff,
            "base_sha": str(copies[0].get("base_sha") or "") if copies else "",
            "built_in": built_in, "how": how, "reviewed": reviewed}


