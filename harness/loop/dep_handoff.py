# harness/loop/dep_handoff.py
# Purpose: Rebuilds a handed candidate's dependencies from its tree and compares them at a hand-off.
# Used by: harness.loop.engine, harness.agents.sdk_stages.
#
# A later workflow of a composed plan works in environments of its own
# (run_python.namespace): each is made from the run's own environment and what the
# tree it works on declares and locks (run_python.install_declared), never copied
# from the earlier workflow's, so what an earlier builder installed without
# declaring it does not come along. At the hand-off, reconstruct rebuilds the
# handed candidate's environment that way (the one its checks then run in) and
# compares it with the set its build recorded (dependency_set, point build):
# - hidden: installed for it upstream, declared nowhere in its tree, so missing
#   now; it blocks the handed candidate (findings) until a version declares it,
#   and a later build that installs it again without declaring it is blocked the
#   same way (still_hidden);
# - drift: a declared package that resolves to another version now; recorded,
#   not blocking;
# - missing: declared and not installed (the install failed); blocking;
# - problems: dependency files that cannot be rebuilt from (dep_set.problems);
#   nothing is guessed, and it blocks until a version puts it right.
# Both sets are recorded (dependency_set point handoff, and dependency_handoff).

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from harness.record import events


# Returns the environment namespace of a composed plan's loop at index: "p<index>", or ""
# for the first loop.
def namespace_of(index: int) -> str:
    return f"p{index}" if index > 0 else ""


# Returns every dependency_set record in the audit.jsonl of each run directory in dirs; an
# unreadable audit contributes nothing.
def _rows(dirs: Sequence[Path]) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    out: list[dict] = []
    for d in dirs:
        try:
            out += [r for r in read_jsonl(Path(d) / "audit.jsonl")
                    if r.get("event") == events.DependencySet.EVENT]
        except Exception:  # noqa: BLE001, S112 - an unreadable run says nothing here
            continue
    return out


# Returns the latest dependency_set record (point build) for commit in this run or one it
# continues; None when there is none or commit is empty.
def built_with(dirs: Sequence[Path], commit: str) -> dict | None:
    for r in reversed(_rows(dirs)):
        if r.get("point") == "build" and commit and r.get("commit") == commit:
            return r
    return None


# Returns the handed commit's tree, exported once under <run_dir>/loop/trees/<commit[:16]>
# and reused after that.
# Errors: through git_ops.export_tree.
# Side effects: writes the exported tree.
def _tree(run_dir: Path, repo: Path, commit: str) -> Path:
    from harness.runtime import git_ops

    dest = Path(run_dir) / "loop" / "trees" / (commit[:16] or "head")
    if not dest.exists():
        git_dir = repo / ".git" if (repo / ".git").exists() else repo
        git_ops.export_tree(git_dir, commit, dest)
    return dest


# Returns one line describing a hand-off comparison, for the record and Activity.
def words(rec: Mapping) -> str:
    parts = []
    if rec.get("hidden"):
        parts.append("hidden dependenc" + ("y" if len(rec["hidden"]) == 1 else "ies") + " "
                     + ", ".join(rec["hidden"][:6]) + " (installed for it upstream, declared "
                     "nowhere in its tree)")
    if rec.get("drift"):
        parts.append("version drift " + ", ".join(rec["drift"][:6]))
    if rec.get("missing"):
        parts.append("not installed " + ", ".join(rec["missing"][:6]))
    if rec.get("problems"):
        parts.append("cannot be rebuilt from its files: " + "; ".join(rec["problems"][:3]))
    who = rec.get("candidate_id") or "the handed candidate"
    if not parts:
        return (f"{who}'s dependencies rebuilt from its tree"
                + (f" ({rec['lock']})" if rec.get("lock") else "") + ": the same set it was "
                "built with" + ("" if rec.get("upstream_known") else
                                " (its build recorded none to compare)"))
    return f"{who}'s dependencies rebuilt from its tree: " + "; ".join(parts)


# Rebuilds the handed candidate's environment from its tree in the later loop's namespace
# (the caller's run_python.namespace), records both sets and what differs.
# Returns: {candidate_id, commit, sha256, lock, outcome, upstream_known, hidden, drift,
#   missing, problems, words}; {} for a hand-off with no candidate or commit.
# Side effects: exports the commit's tree under the run directory; makes the candidate's
#   environment and installs what the tree declares into it (when the run has a base
#   environment); records dependency_set (point handoff) and dependency_handoff.
def reconstruct(handed: Mapping, *, run_dir: Path, repo: Path, dirs: Sequence[Path], audit,
                ticket_id: str, to_phase: int, to_blueprint: str, config=None,
                agent: str = "") -> dict:
    from harness.runtime import dep_set, run_python

    c = handed.get("candidate") or {}
    cid, commit = str(c.get("candidate_id") or ""), str(c.get("commit") or "")
    if not cid or not commit:
        return {}
    tree = _tree(run_dir, Path(repo), commit)
    before = built_with(dirs, commit)
    base = run_python.base()
    base_set = run_python.packages(base) if base is not None else {}
    outcome = "no environment"
    now: dict[str, str] = {}
    ident: dict = {}
    rp = None
    if base is not None:
        rp = run_python.ensure_candidate(cid, audit)
        if rp is None:
            outcome = "not made"
        else:
            with run_python.use(cid, writable=False):
                got = run_python.install_declared(
                    tree, audit, tree_kind="handoff", candidate_id=cid,
                    approval=run_python.approval_for(config, agent, run_dir))
            outcome = (got or {}).get("outcome") or "nothing declared"
            now = run_python.packages(rp)
            ident = run_python.identity(rp)
    rec = dep_set.record(tree, now, base_set,
                         req=dep_set.requires(rp.site_packages()) if now else None)
    audit.record(events.DependencySet(
        ticket_id=ticket_id, point="handoff", candidate_id=cid, commit=commit,
        manifests=rec["manifests"], sha256=rec["sha256"], lock=rec["lock"],
        declared=rec["declared"], installed=rec["installed"], undeclared=rec["undeclared"],
        environment=ident, problems=rec["problems"]))
    diff = (dep_set.compare(before.get("installed") or {}, now, declared_names=rec["declared"],
                            base=base_set)
            if before is not None and base is not None else {"hidden": [], "drift": [],
                                                              "missing": []})
    if base is not None and before is None:
        # Nothing recorded to compare: what was declared and is not there
        # still shows.
        diff["missing"] = dep_set.compare({}, now, declared_names=rec["declared"],
                                          base=base_set)["missing"]
    out = {"candidate_id": cid, "commit": commit, "sha256": rec["sha256"], "lock": rec["lock"],
           "outcome": outcome, "upstream_known": before is not None, **diff,
           "problems": rec["problems"]}
    out["words"] = words(out)
    frm = handed.get("from") or {}
    audit.record(events.DependencyHandoff(
        ticket_id=ticket_id, from_blueprint=str(frm.get("blueprint") or ""),
        to_blueprint=to_blueprint, to_phase=to_phase, candidate_id=cid, commit=commit,
        upstream=({"sha256": before.get("sha256"), "installed": before.get("installed") or {},
                   "environment": before.get("environment") or {}} if before else {}),
        reconstructed={"sha256": rec["sha256"], "lock": rec["lock"], "installed": now,
                       "environment": ident},
        outcome=outcome, hidden=diff["hidden"], drift=diff["drift"], missing=diff["missing"],
        words=out["words"], problems=rec["problems"]))
    return out


# Returns (detector, detail, blocking) tuples for the later loop to open about the handed
# candidate: unreadable dependency files, a hidden dependency or a missing one block it;
# drift is reported without blocking.
def findings(deps: Mapping) -> list[tuple[str, str, bool]]:
    out = []
    if deps.get("problems"):
        out.append(("dependency_files",
                    "Its dependencies cannot be rebuilt from what its tree declares: "
                    + "; ".join(deps["problems"][:4]) + ". Haskap rebuilds an environment only "
                    "from declared, readable dependency files and does not guess; put the files "
                    "right in the tree.", True))
    if deps.get("hidden"):
        out.append(("hidden_dependency",
                    "Hidden dependency: " + ", ".join(deps["hidden"][:8]) + " installed for "
                    f"{deps.get('candidate_id') or 'the handed candidate'} by an earlier workflow "
                    "and declared nowhere in its tree (requirements, pyproject.toml or a "
                    "lockfile), so the environment rebuilt from the tree does not have it. "
                    "Declare it in the tree.", True))
    if deps.get("missing"):
        out.append(("hidden_dependency",
                    "Declared but not installed when its environment was rebuilt from the tree: "
                    + ", ".join(deps["missing"][:8]) + ".", True))
    if deps.get("drift"):
        out.append(("dependency_drift",
                    "Version drift from the set it was built with: " + ", ".join(deps["drift"][:8])
                    + " (each version is verified afresh on the set it has; pin it in a "
                    "lockfile to keep it).", False))
    return out


# Returns the hand-off's hidden dependencies that a later build of commit installed again
# without declaring them (that build's dependency_set undeclared), sorted.
def still_hidden(dirs: Sequence[Path], commit: str, hidden: Sequence[str]) -> list[str]:
    from harness.runtime import dep_set

    rec = built_with(dirs, commit)
    if rec is None or not hidden:
        return []
    want = dep_set.names_of(hidden)
    return sorted(x for x in rec.get("undeclared") or () if dep_set.names_of([x]) & want)


# Reads the dependency set of a build's tree in the environment it was built and checked
# in (the caller's run_python.use) and records it (dependency_set, point build) when audit
# is set.
# Returns: the dep_set.record result.
def note_build(tree: Path, audit, *, ticket_id: str, round_no: int, candidate_id: str,
               commit: str) -> dict | None:
    from harness.runtime import dep_set, run_python

    rp = run_python.current()
    base = run_python.base()
    now = run_python.packages(rp) if rp is not None else {}
    rec = dep_set.record(Path(tree), now, run_python.packages(base) if base is not None else {},
                         req=dep_set.requires(rp.site_packages()) if rp is not None else None)
    if audit is not None:
        audit.record(events.DependencySet(
            ticket_id=ticket_id, point="build", round=int(round_no or 0),
            candidate_id=candidate_id, commit=commit, manifests=rec["manifests"],
            sha256=rec["sha256"], lock=rec["lock"], declared=rec["declared"],
            installed=rec["installed"], undeclared=rec["undeclared"],
            environment=run_python.identity(rp) if rp is not None else {},
            problems=rec["problems"]))
    return rec
