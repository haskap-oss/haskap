# harness/record/taken_up_candidate.py
# Purpose: Identifies the candidate a run's last gate judged, including one taken up from the run it resumes.
# Used by: harness.decide.integrity, harness.github.publish, harness.loop.{calls,engine},
#   harness.record.{claims,reassess}, harness.ui.{completeness_view,evidence_view,execution,
#   reader}.
# A resumed loop takes its candidates up from their saved rows: the version it judges
# was built by a run of its lineage, and the resuming run has no build of it. Without a
# record, its gate would name a loop id ("candidate-a-b7") that is no branch, its
# post-run record would hold no diff, and nothing could be approved. So `built_by` finds
# the build that made a commit as a loop candidate in the run or the runs it continues
# (the branch from that run's loop journal, the build record on that branch); the loop
# records `candidate_taken_up` before its gate (branch, commit, tree and diff hash), and
# the gate names that branch. A run recorded before that has no candidate here; none is
# assembled for it from its lineage.
# Identity: `judged` is the one answer to "which candidate did the last gate judge" for
# integrity, publish, reassess and the pages; `bound` is what a `postrun_result` binds of
# it (version IDENTITY); `not_bound` compares a recorded binding with the candidate;
# `belongs` and `result_of` are the one rule for whether a check result is of it.
# Records only, no git: whoever uses the branch checks that it holds the commit and the
# tree (harness.github.publish).

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

EVENT = "candidate_taken_up"
# The names the harness gives candidate branches (git_ops.opaque_branch_name).
BRANCH = re.compile(r"harness/[A-Za-z0-9._-]{1,100}/[0-9a-f]{10}")


# Returns: True when `name` is a candidate branch name the harness makes
#   ("harness/<name>/<10 hex>", no "..").
def is_branch(name: str) -> bool:
    return bool(name) and bool(BRANCH.fullmatch(name)) and ".." not in name


# Returns: The file's records, or [] when it cannot be read.
def _rows(path: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return [r for r in read_jsonl(path) if isinstance(r, dict)]
    except Exception:  # noqa: BLE001 - an unreadable record offers nothing
        return []


# Finds the build that made `commit` as loop candidate `candidate_id`, in the first of
#   `dirs` that recorded it. The run's loop journal names the branch (its finished build
#   step with this candidate, commit and a valid branch name). A run without a journal
#   (an archived run keeps only its audit) is matched by its build record of `round_no`
#   whose diff hash is `expect_diff`, only when exactly one matches.
# Returns: {branch, built_in, commit, round, build_candidate_id, builder_id, model, family,
#   files, lines_changed, tests_passed, diff_sha256, base_ref}; None when no run recorded
#   it or candidate_id or commit is empty.
def built_by(dirs: Sequence[Path], candidate_id: str, commit: str, *,
             expect_diff: str = "", round_no: int | None = None) -> dict | None:
    if not candidate_id or not commit:
        return None
    for d in dirs:
        d = Path(d)
        branch = ""
        journal = _rows(d / "loop" / "journal.jsonl")
        for line in journal:
            r = line.get("result") if line.get("event") == "finished" else None
            if (isinstance(r, dict) and r.get("candidate_id") == candidate_id
                    and r.get("commit") == commit and is_branch(str(r.get("branch") or ""))):
                branch = str(r["branch"])
        builds = [e for e in _rows(d / "audit.jsonl") if e.get("event") == "build"]
        b = next((e for e in reversed(builds) if branch and e.get("branch") == branch), None)
        if not branch and not journal and expect_diff and round_no is not None:
            hits = [e for e in builds if e.get("round") == round_no
                    and e.get("diff_sha256") == expect_diff
                    and is_branch(str(e.get("branch") or ""))]
            if len(hits) == 1:
                b, branch = hits[0], str(hits[0]["branch"])
        if not branch:
            continue
        b = b or {}
        return {"branch": branch, "built_in": d.name, "commit": commit,
                "round": b.get("round"), "build_candidate_id": str(b.get("candidate_id") or ""),
                "builder_id": str(b.get("builder_id") or ""), "model": str(b.get("model") or ""),
                "family": str(b.get("family") or ""), "files": list(b.get("files") or []),
                "lines_changed": int(b.get("lines_changed") or 0),
                "tests_passed": b.get("tests_passed"),
                "diff_sha256": str(b.get("diff_sha256") or ""),
                "base_ref": str(b.get("base_ref") or ""),
                # What the build's own checks recorded (efficacy, the base's suite): the
                # gate of a run that judges it without building it reads them.
                "recorded": {k: b[k] for k in RECORDED if k in b}}
    return None


# The fields of a build record a judge of the taken-up candidate reads (harness.loop.judge
# as_build): its efficacy check and what was true of its base.
RECORDED = ("efficacy_outcome", "efficacy_detail", "efficacy_already_failing", "efficacy_rule",
            "base_has_no_suite", "base_is_root", "production_deletes_only")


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
#
# One answer to "which candidate did the run's last gate judge" for every
# consumer (integrity, publish, reassess, the pages), and one rule for
# whether a check result belongs to it.

# The version of the identity a ``postrun_result`` binds (``gated_candidate``):
# a record without it bound no commit or tree, so its result applies to no
# candidate (``harness.decide.integrity``: indeterminate, never passed).
IDENTITY = "2"
BOUND = ("branch", "diff_sha256", "base_sha", "commit", "tree")
_WORD = {"branch": "branch", "diff_sha256": "change", "base_sha": "base", "commit": "commit",
         "tree": "tree"}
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


# Returns: What a `postrun_result` binds of the judged candidate (`gated_candidate`): the
#   identity version and every BOUND field as text; {} when there is no candidate.
def bound(j: Mapping) -> dict:
    return {"identity": IDENTITY, **{k: str(j.get(k) or "") for k in BOUND}} if j else {}


# Explains why a recorded binding (a postrun_result's `gated_candidate`) is not the
#   identity of the judged candidate `j`. An unknown value ("") is never equal to
#   anything, an unknown one included: every BOUND field must be known on both sides.
# Returns: "" when they match, or when neither names a candidate (no gate); otherwise the
#   reason: the record has another identity version (it bound no commit or tree, so it
#   applies to no candidate), a BOUND field of `j` or of the record is unknown, or a BOUND
#   field differs.
def not_bound(recorded: Mapping, j: Mapping) -> str:
    if not recorded and not j:
        return ""
    if recorded.get("identity") != IDENTITY:
        return ("it was validated by an unsupported development version that did not bind "
                "the candidate's commit and tree, so which candidate it judged cannot be told")
    unknown = [k for k in BOUND if not str(j.get(k) or "") or not str(recorded.get(k) or "")]
    if unknown:
        return "the candidate's " + " and ".join(_WORD[k] for k in unknown) \
            + " cannot be told from the record"
    if any(str(recorded.get(k)) != str(j.get(k)) for k in BOUND):
        return "the candidate is not the one that was validated"
    return ""


# Returns: "" when a check result (`specialist_checked`) is of the judged candidate `j` and
#   its revision; otherwise "round" (another round, or no candidate), "candidate" (not one
#   of j's ids) or "revision". With j's commit known, the result's revision must equal it;
#   with commit unknown, a result belongs only when no review examined a commit.
def belongs(rec: Mapping, j: Mapping) -> str:
    if not j or rec.get("round") != j.get("round"):
        return "round"
    if str(rec.get("candidate_id") or "") not in set(j.get("ids") or ()):
        return "candidate"
    want = str(j.get("commit") or "")
    if want:
        return "" if str(rec.get("revision") or "") == want else "revision"
    return "revision" if j.get("reviewed") else ""


# Finds the result of check `role` that stands for the judged candidate: the last one of
#   it in the gate's round. The one rule reassess and publish read.
# Returns: (row index, record, why): why is "" when it belongs, "revision" when it is of
#   another revision, "candidate" when every result of that role in the round is another
#   candidate's (record: the last of them), "none" with (-1, None) when the round has none.
def result_of(rows: Sequence[Mapping], j: Mapping, role: str) -> tuple[int, Mapping | None, str]:
    recs = [(i, r) for i, r in enumerate(rows) if r.get("event") == "specialist_checked"
            and r.get("role") == role and j and r.get("round") == j.get("round")]
    if not recs:
        return -1, None, "none"
    own = [(i, r) for i, r in recs if belongs(r, j) != "candidate"]
    if not own:
        return recs[-1][0], recs[-1][1], "candidate"
    i, r = own[-1]
    return i, r, belongs(r, j)


# Returns: Every candidate the run judged without building it, for the pages (its
#   candidate_taken_up records; run_dir is not used).
def every(run_dir: Path | None, raw: Sequence[Mapping]) -> list[dict]:
    return recorded(raw)
