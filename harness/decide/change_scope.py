# harness/decide/change_scope.py
# Purpose: Classifies each file a candidate changes as in the task's scope, supporting documentation the Documentation role was allowed to write, or outside the scope without sanction.
# Used by: harness.ui.evidence_view.
# The task's scope is the files its ticket names (new_files and expected_files, a folder
# covering what is under it; harness.decide.gate.outside_declared). The Documentation role
# may write Markdown only (its copy's path guard, HARNESS_DOCS_ONLY, and Haskap takes back
# only *.md files: harness.specialists.documentation); a Markdown file Haskap took from it
# for this candidate (documentation_update.files, outcome updated or taken_up) is
# supporting documentation it was allowed to write. Any other file outside the named ones
# is out of scope and unsanctioned: a builder's own README edit is not made safe by being
# Markdown. Blocking: a protected input changed (Ticket.protected_files, a file or a folder
# as in harness.decide.gate.protected_hits), a denylisted path the final checks refused, or a
# file outside what a criterion says is the only thing that may change ("only README.md
# changes", harness.decide.criterion_kind.SCOPE); the Documentation role's permission never
# covers those. Every path and entry is compared in one spelling (the gate's
# canonical_path: no "./", no trailing or doubled "/", ".." resolved), and protected and
# denylisted ones also without case, as the gate does (_hit()), so another spelling of a
# protected path still blocks. Deterministic; reads only its inputs.

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

IN_SCOPE, SUPPORTING_DOCS, UNSANCTIONED = ("in_task_scope", "supporting_docs_authorized",
                                           "out_of_scope_unsanctioned")


# Returns: True when path is one of entries or under one of them (a folder).
def _under(path: str, entries: Iterable[str]) -> bool:
    return any(path == e or path.startswith(e + "/") for e in entries)


# Returns: path in one spelling (harness.decide.gate.canonical_path, the gate's own).
def _norm(path) -> str:
    from harness.decide.gate import canonical_path

    return canonical_path(path)


# Returns: The entry of entries (in one spelling) that path is, or is under, compared
#   without case as the gate compares protected inputs (harness.decide.gate.protected_hits);
#   "" when none.
def _hit(path: str, entries: Iterable[str]) -> str:
    from harness.decide.gate import protected_hits

    hits = protected_hits([path], entries)
    return hits[0][1] if hits else ""


# Classifies the changed files.
# Inputs: files are the diff's paths; declared the ticket's new_files and expected_files;
#   documentation the Markdown files Haskap took from the Documentation role for this
#   candidate; protected the ticket's protected_files; denylisted the files the final
#   checks found on the denylist; only the paths criteria say are the only ones to change
#   ([] when no criterion says so).
# Returns: {"files": [{"path", "class", "reason", "blocking"}], one list of paths per
#   class, "blocking": [{"path", "reason"}]}.
def classify(files: Sequence[str], *, declared: Sequence[str] = (),
             documentation: Sequence[str] = (), protected: Sequence[str] = (),
             denylisted: Sequence[str] = (), only: Sequence[str] = ()) -> dict:
    from harness.specialists.documentation import is_docs

    norm = [n for n in (_norm(e) for e in declared) if n]
    docs = {_norm(d) for d in documentation if is_docs(str(d))}
    limits = [n for n in (_norm(p) for p in only) if n]
    out: dict = {"files": [], IN_SCOPE: [], SUPPORTING_DOCS: [], UNSANCTIONED: [], "blocking": []}
    for raw in files:
        path = _norm(raw)
        if not path:
            continue
        if _under(path, norm):
            cls, reason = IN_SCOPE, "the task names it"
        elif path in docs:
            cls, reason = SUPPORTING_DOCS, ("Markdown the Documentation role wrote for this "
                                            "change, within its permission (Markdown files only)")
        else:
            cls, reason = UNSANCTIONED, ("the task does not name it"
                                         + (", and the builder, not the Documentation role, "
                                            "changed it" if is_docs(path) else ""))
        block = ""
        shield = _hit(path, protected)
        if shield:
            block = f"a protected input of the task ({shield}) changed"
        elif _hit(path, denylisted):
            block = "a denylisted path changed"
        elif limits and not _under(path, limits):
            block = "a criterion says only " + ", ".join(limits) + " may change"
        out["files"].append({"path": path, "class": cls, "reason": reason, "blocking": bool(block)})
        out[cls].append(path)
        if block:
            out["blocking"].append({"path": path, "reason": block})
    return out


# Returns: The Markdown files Haskap took from the Documentation role for one candidate,
#   from its documentation_update records (outcome updated or taken_up; the last one).
def documentation_files(audit: Sequence[Mapping], *, candidate_id: str, round_no=None) -> list[str]:
    found = [e for e in audit if e.get("event") == "documentation_update"
             and str(e.get("candidate_id") or "") == candidate_id
             and (round_no is None or e.get("round") == round_no)]
    if not found or found[-1].get("outcome") not in ("updated", "taken_up"):
        return []
    return [str(f) for f in found[-1].get("files") or []]
