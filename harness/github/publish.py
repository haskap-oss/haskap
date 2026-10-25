# harness/github/publish.py
# Purpose: Reads and checks the candidate a run's gate judged, for the Git stages that publish it.
# Used by: harness.cli, harness.ui.server, harness.ui.reader, harness.github.stages,
#   harness.decide.criterion_checks.
#
# Nothing here pushes, opens or merges anything. Publishing is
# harness.github.stages only: each operation is an authorization recorded on
# the run's Approve tab and carried out by `harness publish RUN --authorization
# ID` (the UI's POST /api/run/<id>/publish is retired and answers 410). The
# stages ask the checks here when an operation is authorized and again when it
# is carried out. What the checks enforce:
#   * Only a candidate the automated checks accepted, as far as the record
#     says. The run must have ended in a PUBLISHABLE status (awaiting_approval
#     or ready_for_pr), its last gate may fail on human_approval only, every
#     review must have examined the candidate's commit and tree, every
#     required check must have passed on it, the post-run integrity validation
#     must have passed for this candidate, and the diff must hash to the
#     diff_sha256 the build recorded. These facts come from audit.jsonl, which
#     the run's own process writes inside the run's sandbox. Agents' tools
#     cannot change it (Landlock confines them to their working copies;
#     tests/security/test_sandbox_masking.py), but it is still a claim from
#     inside the sandbox: these checks are not proof against a forged record.
#     A forged record cannot choose the commit or the destination, or point
#     the harness at a path of its choosing (check_locations()).
#   * The candidate is read from its branch in a clean room (git never runs in
#     the agent-written copy), with its commit, tree and diff hash compared
#     with what the checks examined (_diff_in()).
#   * Acceptance criteria. A criterion whose check failed is refused whatever
#     the approver says (refuse_failed_criteria(), kind criterion_failed); the
#     criteria left not covered need the approver's acceptance naming exactly
#     them (refuse_unaccepted_incomplete(), kind incomplete).
#   * The base: freshness() says whether a branch on GitHub still points at
#     the run's base commit, and how far it moved.

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from harness.github.cleanroom import MissingCandidate, cleanroom
from harness.github.cleanroom import git as clean_git
from harness.github.client import GitHubClient, GitHubError
from harness.github.record import PUBLISHABLE, publications_root
from harness.github.record import append as _append_line
from harness.paths import current_path
from harness.record import events
from harness.record.jsonl import read_jsonl
from harness.runtime.host_git import DIFF_FLAGS


# The candidate cannot be published as it stands; kind says why. Raised before
# anything is pushed for that step.
class PublishRefused(GitHubError):
    pass


# A finished run's candidate as read from its record: branch, base, working
# copy and origin paths, the diff hash, findings and verdicts, the ticket
# text, the acceptance criteria left not covered (incomplete, which approval
# must name exactly), and the commit, tree and evidence the checks examined.
# Paths in it are claims until check_locations() accepts them.
@dataclass
class Candidate:
    run_id: str
    status: str
    branch: str
    base_sha: str
    copy_path: Path
    origin_path: Path
    diff_sha256: str
    findings: list[dict] = field(default_factory=list)
    verdicts: list[dict] = field(default_factory=list)
    title: str = ""
    problem: str = ""
    definition_of_done: str = ""
    # The acceptance criteria the run left not covered (the `completeness`
    # record for the gated candidate): approving it needs the approver's
    # explicit "accept as incomplete" naming exactly these.
    incomplete: list[str] = field(default_factory=list)
    criteria: list[dict] = field(default_factory=list)
    # The commit and tree its checks examined (harness.record.taken_up_candidate
    # .judged), which the branch must still hold to be read or pushed; for a
    # candidate the run judged without building it, the run that built it.
    commit: str = ""
    tree: str = ""
    built_in: str = ""
    candidate_id: str = ""
    # What the approval rests on, named on its record: the gate's
    # round, each review with the commit and tree it examined, and each
    # required check with the revision it ran on (``evidence_of``).
    evidence: dict = field(default_factory=dict)


# Where a run's record may point, from the harness's own config. The record is
# written inside the run's sandbox, so its paths are claims. The working copy
# may be agent-writable (it is only read through a clean room) but must be
# under a copy root; the origin decides the destination and has git run in it,
# so it must be outside every agent-writable root.
@dataclass(frozen=True)
class Locations:
    copy_roots: tuple[Path, ...]
    agent_writable: tuple[Path, ...]

    # Returns: The copy root and the sandbox's writable roots for config.
    @classmethod
    def of(cls, config, *, tickets_root: Path | None = None) -> Locations:
        from harness.runtime.sandbox import HARNESS_ROOT, writable_roots

        return cls(copy_roots=(Path(config.resolved_copy_root),),
                   agent_writable=tuple(writable_roots(config, harness_root=HARNESS_ROOT,
                                                       tickets_root=tickets_root)))


# Returns: True when path, resolved, is inside one of roots (resolved).
def _within(path: Path, roots: Sequence[Path]) -> bool:
    real = path.resolve()
    return any(real.is_relative_to(Path(r).expanduser().resolve()) for r in roots)


# The names the harness gives candidate branches (git_ops.opaque_branch_name).
# The branch is interpolated into a fetch refspec, so nothing else is accepted.
_BRANCH = re.compile(r"harness/[A-Za-z0-9._-]{1,100}/[0-9a-f]{10}")


# Refuses a record whose identity or paths point outside the harness's own
# places.
# Errors: Raises PublishRefused ("record_untrusted") for a base that is not a
#   40-hex commit id, a branch not of the harness's form (_BRANCH), a working
#   copy outside the copy roots, an origin inside an agent-writable root, or
#   either in another installation's data; ("config") when the publication
#   records themselves would be agent-writable.
def check_locations(c: Candidate, where: Locations) -> None:
    # Returns: The PublishRefused ("record_untrusted") for what the record names.
    def refuse(what: str) -> PublishRefused:
        return PublishRefused(f"this run's record {what}; it cannot be approved",
                              kind="record_untrusted",
                              recovery="the record was edited after the harness wrote it, or "
                                       "the configuration changed; run the task again")
    if not re.fullmatch(r"[0-9a-f]{40}", c.base_sha):
        raise refuse(f"names a base that is not a commit id ({c.base_sha[:60]!r})")
    if not _BRANCH.fullmatch(c.branch) or ".." in c.branch or c.branch.endswith(".lock"):
        raise refuse(f"names a branch the harness does not make ({c.branch!r})")
    if not c.copy_path.is_absolute() or not _within(c.copy_path, where.copy_roots):
        raise refuse(f"places the working copy outside the copy directory ({c.copy_path})")
    if not c.origin_path.is_absolute() or _within(c.origin_path, where.agent_writable):
        raise refuse(f"names an origin repository agents can write ({c.origin_path})")
    from harness.runtime.own_data import other_installation

    # Nothing is run in another installation's data (records copied from elsewhere).
    if other_installation(c.origin_path) or other_installation(c.copy_path):
        raise refuse(f"names a repository in another Haskap installation's data ({c.origin_path})")
    if _within(publications_root(), where.agent_writable):
        raise PublishRefused(
            f"publication records would be kept in {publications_root()}, which agents can "
            "write", kind="config",
            recovery="set HASKAP_HOME outside the runs, copies, tickets and project roots")


# Returns: The current UTC time in ISO 8601.
def _now() -> str:
    return datetime.now(UTC).isoformat()


# --------------------------------------------------------------------------
# What the run says
# --------------------------------------------------------------------------

# Lists each required specialist check (workflow.definition.required_checks()
# of the run's saved definition) without a pass on the judged candidate j in
# the gate's round (taken_up_candidate.result_of()), read from the record
# again so a gate that did not list it still cannot publish it.
# Returns: Sentences, one per check that failed, has no result, or passed on
#   another revision or none named; a sentence when the saved definition is
#   missing, is not the one run_start recorded, or names no required checks
#   readably; [] for a run started without a definition.
def _required_not_passed(run_dir: Path, raw: list[dict], j: dict) -> list[str]:
    from harness.record import taken_up_candidate
    from harness.workflow import definition as wf

    start = next((e for e in raw if e.get("event") == "run_start"), {}) or {}
    recorded = start.get("workflow_sha256") or ""
    if not recorded:
        # Started with no definition, so with no specialists; a definition
        # file found in its directory (writable in the sandbox) later is not its own.
        return []
    saved = wf.load_saved(run_dir)
    if saved is None or wf.sha256(saved) != recorded:
        return ["the run's saved definition is missing or not the one it recorded"]
    try:
        required = wf.required_checks(saved)
    except Exception:  # noqa: BLE001 - a definition read as no required checks would pass them
        return ["the run's saved definition does not say which checks it requires"]
    out = []
    for role in required:
        name = role.replace("_", " ")
        _i, got, why = taken_up_candidate.result_of(raw, j, role)
        if why == "revision":
            rev = str(got.get("revision") or "")
            out.append(f"{name}: its result is of "
                       + (f"another revision ({rev[:12]})" if rev else "no named revision")
                       + f", not {str(j.get('commit') or 'the reviewed commit')[:12]}")
        elif why:
            out.append(f"{name}: no result on this candidate")
        elif got.get("outcome") != "passed":
            out.append(f"{name}: {got.get('outcome')}"
                       + (f" ({str(got.get('classification')).replace('_', ' ')})"
                          if got.get("classification") else ""))
    return out


# Refuses unless the run's post-run integrity validation passed
# (harness.decide.integrity), for this candidate when c is given, and the gate
# still holds under the current rules (require_current_rules()). Nothing
# overrides it. Asked again when the candidate is read, before the approval is
# recorded and before every write to GitHub.
# Errors: Raises PublishRefused for a pending, failed or indeterminate
#   validation (integrity.refusal()), for a validation bound to another
#   candidate ("integrity_indeterminate"), and through require_current_rules().
def require_integrity(run_dir: Path, c: Candidate | None = None) -> None:
    from harness.decide import integrity

    st = integrity.state(run_dir)
    why = integrity.refusal(st)
    if why is not None:
        raise PublishRefused(why[0], kind=why[1], recovery=why[2])
    why = None if c is None else _not_validated(st, c)
    if why:
        raise PublishRefused(why,
                             kind="integrity_indeterminate",
                             recovery="run the task again rather than publishing it")
    require_current_rules(run_dir)


# Returns: Why c is not the candidate the validation in st bound (every
#   identity field in taken_up_candidate.BOUND compared with the candidate read
#   now; none may be unknown), or "" when it is.
def _not_validated(st: dict, c: Candidate) -> str:
    from harness.record import taken_up_candidate

    why = taken_up_candidate.not_bound(
        st.get("candidate") or {}, {k: getattr(c, k) for k in taken_up_candidate.BOUND})
    return f"the candidate is not the one the integrity validation judged: {why}" if why else ""


# Errors: Raises PublishRefused ("not_approvable") when
#   harness.record.reassess.gate_now() finds a required check the gate counted
#   as passed that is not a pass under the current rules.
def require_current_rules(run_dir: Path) -> None:
    from harness.record import reassess

    changed = (reassess.gate_now(run_dir) or {}).get("changed") or ()
    if changed:
        raise PublishRefused("a required check did not pass on this candidate: "
                             + "; ".join(c["words"] for c in changed), kind="not_approvable",
                             recovery="approval cannot stand in for a required check; resume the "
                                      "run or run the task again so the check is made under the "
                                      "current rules")


# Returns: The publishable candidate of a finished run: gated_candidate() with
#   its locations checked, then require_integrity() for it.
# Errors: Raises PublishRefused through both.
def candidate_of(run_dir: Path, where: Locations) -> Candidate:
    c = gated_candidate(run_dir, where)
    require_integrity(run_dir, c)
    return c


# Reads the candidate a finished run's gate accepted, for reading: its tests,
# reviews and required checks passed. Not by itself publishable (candidate_of()
# adds the integrity validation).
# Inputs: where None reads the candidate's identity from the record alone and
#   skips the location checks.
# Returns: The Candidate with its evidence.
# Errors: Raises PublishRefused: "record_only" for a record this version did not
#   write from its first line or that cannot be parsed; "not_ready" when no
#   ticket outcome exists; "not_approvable" for several tickets, a status not
#   in PUBLISHABLE, no gate, a gate failing on anything but human_approval, no
#   recorded candidate location, a taken-up candidate without a commit or on
#   another base, reviews of different commits, reviews not bound to the
#   commit's tree (_bound_to()), or a required check not passed; and the
#   check_locations() refusals.
def gated_candidate(run_dir: Path, where: Locations | None) -> Candidate:
    raw = read_jsonl(run_dir / "audit.jsonl")
    # Only a run this version wrote, from its first line, is publishable. The
    # reader can *display* evaluation trials (no `run_start`); being
    # displayable does not make a record something to approve. Its candidate was judged by other code, or
    # by an experiment whose forced builder nobody asked for.
    why = events.untrusted_because(raw[0] if raw else {})
    if why:
        raise PublishRefused(f"this run is a historical record, {why}; it cannot be published",
                             kind="record_only",
                             recovery="run the task again to get a candidate you can approve")
    # A run an unsupported development version made (its in-run behaviours or saved
    # definition are not this build's) is never approved or published.
    from harness.record import run_build

    why = run_build.unsupported_because(run_dir, raw)
    if why:
        raise PublishRefused(f"{why}; it cannot be approved or published", kind="record_only",
                             recovery="run the task again to get a candidate you can approve")
    try:
        audit = events.parse_all(raw)
    except events.UnreadableEvent as exc:
        raise PublishRefused(f"this run's record cannot be read: {exc}", kind="record_only",
                             recovery="run the task again") from None
    run_id = run_dir.name
    outcomes = [e for e in audit if isinstance(e, events.TicketOutcome)]
    if not outcomes:
        raise PublishRefused("this run has not finished", kind="not_ready",
                             recovery="wait for the run to end")
    if len({o.ticket_id for o in outcomes}) > 1:
        # The gate, the build and the ticket text below would be read from
        # whichever ticket came last, mixed with the first ticket's plan.
        raise PublishRefused("this run worked on several tickets; publishing one of them "
                             "is not supported", kind="not_approvable",
                             recovery="run the ticket you want published on its own")
    status = outcomes[-1].status
    if status not in PUBLISHABLE:
        raise PublishRefused(f"this run ended {status}, which is not approvable",
                             kind="not_approvable",
                             recovery="only a run whose checks all passed can be approved; "
                                      "read the findings, revise the task and run it again")
    gates = [e for e in audit if isinstance(e, events.Gate)]
    if not gates:
        raise PublishRefused("the run recorded no gate decision", kind="not_approvable")
    gate = gates[-1]
    if set(gate.failures) - {"human_approval"}:
        raise PublishRefused("the gate refused this candidate on "
                             + ", ".join(sorted(set(gate.failures) - {"human_approval"})),
                             kind="not_approvable",
                             recovery="approval cannot override a failed check")
    copies = [e for e in audit if isinstance(e, events.WorkingCopy)]
    # The candidate the gate judged (harness.record.taken_up_candidate.judged:
    # one built in this run, or one a run of its lineage built, taken up),
    # the same answer the integrity validation bound.
    from harness.record import taken_up_candidate

    j = taken_up_candidate.judged(raw)
    if not j.get("how") or (not copies and where is not None):
        raise PublishRefused("the run does not say where its candidate is",
                             kind="not_approvable")
    taken = taken_up_candidate.of_gate(run_dir, raw) if j["how"] == "taken_up" else None
    if taken is not None and not j["commit"]:
        raise PublishRefused("the run's record of its candidate names no commit",
                             kind="not_approvable", recovery="run the task again")
    if taken is None and len(j["reviewed"]) > 1:
        # Which commit was judged cannot be told (candidate identity).
        raise PublishRefused(
            "the reviews of this candidate examined different commits ("
            + ", ".join(c[:12] for c in j["reviewed"]) + ")", kind="not_approvable",
            recovery="its checks are not of one commit; run the task again")
    if j["commit"]:
        # Every review of it examined its commit and that commit's tree.
        _bound_to(run_dir, raw, gate, j)
    unpassed = _required_not_passed(run_dir, raw, j)
    if unpassed:
        raise PublishRefused("a required check did not pass on this candidate: "
                             + "; ".join(unpassed), kind="not_approvable",
                             recovery="approval cannot stand in for a required check; make the "
                                      "check possible here (see its evidence) and run again")
    final_round = gate.round
    verdicts = [
        {"role": e.role.value, "model": e.model, "verdict": e.verdict,
         "reasoning": e.reasoning}
        for e in audit if isinstance(e, events.Verdict)
        and e.round == final_round and e.branch == gate.branch]
    title = problem = done_text = ""
    plans = [e for e in audit if isinstance(e, events.Plan)]
    ticket = (plans[-1].tickets[0] if plans and plans[-1].tickets else {}) or {}
    if isinstance(ticket, dict):
        title = str(ticket.get("title") or "")
        problem = str(ticket.get("problem") or "")
        done_text = str(ticket.get("definition_of_done") or "")
    starts = [e for e in audit if isinstance(e, events.RunStart)]
    done = [e for e in audit if isinstance(e, events.Completeness)
            and e.branch == gate.branch and e.round == gate.round]
    if not title:
        title = (problem or (starts[0].objective if starts else "") or run_id).strip()
    # The criteria as approval reads them: with the targeted objective checks recorded
    # since for this commit (harness.decide.criterion_checks.overlay).
    from harness.decide import criterion_checks

    met = (criterion_checks.overlay(run_dir, {
        "branch": done[-1].branch, "round": done[-1].round, "candidate_id": done[-1].candidate_id,
        "criteria": list(done[-1].criteria), "incomplete": list(done[-1].incomplete)},
        commit=j["commit"]) if done else {})
    c = Candidate(
        run_id=run_id, status=status, branch=j["branch"],
        base_sha=j["base_sha"], copy_path=current_path(copies[0].path) if copies else Path(),
        origin_path=current_path(copies[0].origin) if copies else Path(),
        diff_sha256=j["diff_sha256"],
        commit=j["commit"], tree=j["tree"], built_in=j["built_in"],
        candidate_id=j["candidate_id"],
        findings=list(gate.findings), verdicts=verdicts,
        title=title.splitlines()[0][:72] if title else run_id,
        problem=problem, definition_of_done=done_text,
        incomplete=list(met.get("incomplete") or []),
        criteria=list(met.get("criteria") or []),
    )
    c.evidence = evidence_of(raw, gate, set(j["ids"]))
    if taken is not None and taken.get("base_sha") and taken["base_sha"] != c.base_sha:
        raise PublishRefused("the taken-up candidate was recorded on another base than the "
                             "run's", kind="not_approvable",
                             recovery="run the task again rather than publishing it")
    if where is not None:
        check_locations(c, where)
    return c


# Says before Approve is offered (harness.ui.reader.eligibility) why the
# record of a run that ended approvable does not bind the candidate it would
# approve. The publisher checks everything again.
# Returns: gated_candidate()'s "not_approvable" refusal from the record alone,
#   a sentence when the record cannot be read, or, when the integrity
#   validation passed, why it is not this candidate's; else "".
def not_approvable(run_dir: Path) -> str:
    from harness.decide import integrity

    try:
        c = gated_candidate(Path(run_dir), None)
    except PublishRefused as exc:
        return str(exc) if exc.kind == "not_approvable" else ""
    except Exception:  # noqa: BLE001 - not shown bound is not bound
        return "the run's record of its candidate's checks cannot be read"
    st = integrity.state(Path(run_dir))
    # Integrity not passed is said by its own state; passed, it must be this candidate's.
    return _not_validated(st, c) if st.get("state") == integrity.PASSED else ""


# Returns: What an approval of the gated candidate rests on, from the record:
#   the gate's round, branch and failures, each review in that round with its
#   verdict and the commit and tree its snapshot was (scrub_verified), and each
#   specialist check with its outcome and revision. Stored on the approved
#   record.
def evidence_of(raw: list[dict], gate, ids: set) -> dict:
    scrubs = {str(e.get("role")): e for e in raw if e.get("event") == "scrub_verified"
              and e.get("round") == gate.round and e.get("candidate_id") in ids}
    reviews = [{"role": str(e.get("role")), "verdict": e.get("verdict"),
                "commit": str((scrubs.get(str(e.get("role"))) or {}).get("commit") or ""),
                "tree": str((scrubs.get(str(e.get("role"))) or {}).get("tree") or "")}
               for e in raw if e.get("event") == "verdict" and e.get("round") == gate.round
               and e.get("branch") == gate.branch]
    checks = [{"role": str(e.get("role")), "outcome": e.get("outcome"),
               "revision": str(e.get("revision") or "")}
              for e in raw if e.get("event") == "specialist_checked"
              and e.get("round") == gate.round and e.get("candidate_id") in ids]
    return {"gate_round": gate.round, "gate_branch": gate.branch,
            "gate_failures": list(gate.failures), "reviews": reviews, "checks": checks}


# Errors: Raises PublishRefused ("not_approvable") when a review snapshot in
#   the gate's round was of another commit, of the commit with another tree
#   (or with differing trees), or was set aside as having examined the wrong
#   tree (harness.review.tree_binding.invalid_verdicts(); an error reading
#   that also refuses).
def _bound_to(run_dir: Path, raw: list[dict], gate, j: dict) -> None:
    from harness.review import tree_binding

    ids = set(j["ids"])
    scrubs = [e for e in raw if e.get("event") == "scrub_verified"
              and e.get("round") == gate.round and e.get("candidate_id") in ids]
    other = sorted({str(e.get("commit")) for e in scrubs
                    if e.get("commit") and e.get("commit") != j["commit"]})
    # A snapshot of its commit whose tree is not the commit's: it examined
    # something else.
    trees = {str(e.get("tree")) for e in scrubs if e.get("commit") == j["commit"] and e.get("tree")}
    other += sorted(t for t in trees if (j.get("tree") and t != j["tree"]) or len(trees) > 1)
    try:
        invalid = {k for k in tree_binding.invalid_verdicts(run_dir)
                   if k[0] == gate.round and k[1] in ids}
    except Exception:  # noqa: BLE001 - not shown sound is not sound
        invalid = {("?",)}
    if other or invalid:
        raise PublishRefused(
            f"a review of {j['candidate_id']} examined another tree than its commit "
            f"{j['commit'][:12]}" + (f" ({', '.join(c[:12] for c in other)})" if other else ""),
            kind="not_approvable", recovery="its checks are not of this commit; resume the run so "
                                            "they are made again on it")


# Returns: A candidate branch the run recorded building (or took up), whatever
#   the run's outcome, for reading only, never for publishing. The location
#   checks apply.
# Errors: Raises PublishRefused ("input") when the run recorded no candidate on
#   branch or no working copy; check_locations() refusals.
def any_candidate(run_dir: Path, branch: str, where: Locations) -> Candidate:
    from harness.record import taken_up_candidate

    raw = read_jsonl(run_dir / "audit.jsonl")
    audit = events.parse_all(raw)
    built = {e.branch: e for e in audit if isinstance(e, events.Build)}
    # And a candidate it judged without building it, on the branch its build made.
    taken = {t["branch"]: t for t in taken_up_candidate.every(run_dir, raw)}
    copies = [e for e in audit if isinstance(e, events.WorkingCopy)]
    if branch not in built and branch not in taken:
        raise PublishRefused(f"the run recorded no candidate on {branch!r}", kind="input",
                             recovery="use a branch the run's output names")
    if not copies:
        raise PublishRefused("the run's record names no working copy, so this candidate's files "
                             "cannot be read", kind="input",
                             recovery="run the task again to get files you can read")
    t = taken.get(branch) if branch not in built else None
    c = Candidate(run_id=run_dir.name, status="(reading only)", branch=branch,
                  base_sha=copies[0].base_sha, copy_path=current_path(copies[0].path),
                  origin_path=current_path(copies[0].origin),
                  diff_sha256=t["diff_sha256"] if t else built[branch].diff_sha256,
                  commit=t["commit"] if t else "", tree=str(t.get("tree") or "") if t else "",
                  built_in=t["built_in"] if t else "", candidate_id=t["candidate_id"] if t else "")
    check_locations(c, where)
    return c


# Reads the diff from the run's base to tip_sha in the clean room, the way the
# run hashed it (git_ops.diff_between()), with per-file numstat and the tip's
# tree.
# Returns: A dict with branch, base, tip, patch, files, diff_sha256, tree,
#   matches_run (hash equal to the recorded one and no mismatch) and mismatch
#   when not_verified() finds one; with cad_run (the run's folder), generated:
#   {path: model source} of the CAD exports Haskap's CAD check of the tip made
#   (harness.cad.check.verified_exports, read in the clean room), when any.
# Errors: Raises PublishRefused ("missing_branch") when the diff cannot be read.
def _diff_in(room: Path, c: Candidate, tip_sha: str, cad_run: Path | None = None) -> dict:
    from harness.review import tree_binding
    from harness.runtime import git_ops

    try:
        d = git_ops.diff_between(room, c.base_sha, tip_sha,
                                 git=lambda *args: clean_git(room, *args))
    except git_ops.GitError as exc:
        raise PublishRefused(f"the candidate's diff could not be read: {exc}",
                             kind="missing_branch", recovery="run the task again") from None
    stat = clean_git(room, "diff", *DIFF_FLAGS, "--numstat", "--end-of-options", c.base_sha,
                     tip_sha, "--").stdout
    files = []
    for row in stat.splitlines():
        parts = row.split("\t")
        if len(parts) >= 3:
            files.append({"path": parts[2], "added": parts[0], "removed": parts[1]})
    sha, tree = d.sha256, tree_binding.tree_of(room, tip_sha)
    mismatch = not_verified(c, tip_sha, tree)
    generated: dict[str, str] = {}
    if cad_run is not None:
        from harness.cad import check as cad_check

        generated = cad_check.verified_exports(Path(cad_run), tip_sha, tree,
                                               lambda *args: clean_git(room, *args))
    return {"branch": c.branch, "base_sha": c.base_sha, "tip": tip_sha, "patch": d.patch,
            "files": files, "diff_sha256": sha, "tree": tree,
            "matches_run": sha == c.diff_sha256 and not mismatch,
            **({"mismatch": mismatch} if mismatch else {}),
            **({"generated": generated} if generated else {}),
            **({"built_in": c.built_in, "commit": c.commit, "candidate_id": c.candidate_id}
               if c.built_in else {})}


# Returns: Why the branch head is not the candidate the run's checks examined:
#   a recorded commit the tip does not equal, or a recorded tree the tip's tree
#   does not equal; "" when it is (or nothing was recorded to compare).
def not_verified(c: Candidate, tip_sha: str, tree: str) -> str:
    if c.commit and tip_sha != c.commit:
        return (f"the branch {c.branch} is at {tip_sha[:12]}, not at {c.commit[:12]}, the commit "
                "the run's checks examined")
    if c.tree and tree != c.tree:
        return (f"the commit's tree is {tree[:12] or 'unreadable'}, not {c.tree[:12]}, the tree "
                "the run's reviews examined")
    return ""


# Returns: cleanroom() for the candidate (git never runs in the copy).
# Errors: Raises PublishRefused ("missing_copy") when the working copy is gone.
def _room(c: Candidate):
    if not c.copy_path.is_dir():
        raise PublishRefused(f"the working copy {c.copy_path} is gone", kind="missing_copy",
                             recovery="the candidate cannot be recovered; run the task again")
    return cleanroom(c.copy_path, c.branch)


# Returns: The diff a person approves: base to the candidate branch's head
#   (_diff_in(); with cad_run, the run's folder, the CAD exports its CAD check
#   made); matches_run says whether it is what the run recorded.
# Errors: Raises PublishRefused ("missing_branch") when the branch is no longer
#   in the working copy; _room() and _diff_in() refusals.
def candidate_diff(c: Candidate, cad_run: Path | None = None) -> dict:
    try:
        with _room(c) as (room, tip):
            return _diff_in(room, c, tip, cad_run)
    except MissingCandidate:
        raise PublishRefused(f"the candidate branch {c.branch} is no longer in the working copy",
                             kind="missing_branch",
                             recovery="it was pruned; run the task again") from None


# --------------------------------------------------------------------------
# The record
# --------------------------------------------------------------------------

# Appends record, stamped with the time, to the run's publication record.
def _append(run_id: str, record: dict) -> None:
    _append_line(run_id, json.dumps({"ts": _now(), **record}) + "\n")


# --------------------------------------------------------------------------
# The step
# --------------------------------------------------------------------------

# Returns: True when sha is the empty base commit the harness makes for a
#   repository with no commits (harness.runtime.repo_copy.empty_base_commit): the empty
#   tree, no parent, the message INITIAL_MESSAGE and its fixed dates, whatever its author.
#   Any other commit is an ordinary base, published on top of as it is.
def is_empty_base(repo: Path, sha: str) -> bool:
    from harness.runtime.repo_copy import EMPTY_BASE_EPOCH, EMPTY_TREE, INITIAL_MESSAGE

    out = clean_git(Path(repo), "cat-file", "-p", sha)
    if out.returncode:
        return False
    head, _, message = out.stdout.partition("\n\n")
    lines = head.splitlines()
    if not lines or lines[0] != f"tree {EMPTY_TREE}" or any(x.startswith("parent ")
                                                             for x in lines):
        return False
    when = [x.rsplit(" ", 2)[-2] for x in lines if x.startswith(("author ", "committer "))]
    return (message.strip() == INITIAL_MESSAGE and len(when) == 2
            and all(w == str(EMPTY_BASE_EPOCH) for w in when))


# Checks whether the default branch still points at the commit the run built
# on.
# Returns: {"fresh", "default_branch", "base_sha", "head_sha", "ahead_by"}:
#   fresh True only when the head is the base (or, for an empty base, the
#   remote is still empty, with empty_remote True); otherwise ahead_by commits
#   have landed since and the checks say nothing about them.
# Errors: Raises PublishRefused ("base_elsewhere") when the branch is missing,
#   an empty base's repository now has commits, or the base is no longer an
#   ancestor of the head; GitHubError through the client.
def freshness(c: Candidate, client: GitHubClient, full: str, default_branch: str,
              empty_base: bool = False) -> dict:
    head = client.branch_sha(full, default_branch)
    if empty_base:
        # The run started from an empty repository. Still empty: publishing
        # creates the default branch at the empty base. Not empty any more:
        # the run was built on nothing that is there now.
        if head is None:
            return {"fresh": True, "empty_remote": True, "default_branch": default_branch,
                    "base_sha": c.base_sha, "head_sha": "", "ahead_by": 0}
        if head != c.base_sha:
            raise PublishRefused(
                f"{full} was empty when the run started and now has commits on {default_branch}",
                kind="base_elsewhere",
                recovery="run the task again on the repository as it is now")
    if head is None:
        raise PublishRefused(f"{full} has no branch {default_branch}", kind="base_elsewhere",
                             recovery="check the repository's default branch on GitHub")
    if head == c.base_sha:
        return {"fresh": True, "default_branch": default_branch, "base_sha": c.base_sha,
                "head_sha": head, "ahead_by": 0}
    cmp = client.compare(full, c.base_sha, head)
    if cmp["status"] not in ("ahead", "identical"):
        raise PublishRefused(
            f"the run's base commit is not an ancestor of {default_branch} any more",
            kind="base_elsewhere",
            recovery=f"{default_branch} was rewritten; run the task again on it")
    return {"fresh": cmp["status"] == "identical", "default_branch": default_branch,
            "base_sha": c.base_sha, "head_sha": head, "ahead_by": int(cmp["ahead_by"] or 0)}


# Returns: The ids of c's acceptance criteria whose state is failed: a failing
#   test or check, or a targeted objective check that refuted it after the run
#   (gated_candidate() reads criterion_checks.overlay()).
def failed_criteria(c: Candidate) -> list[str]:
    return [str(x.get("id")) for x in c.criteria if isinstance(x, dict)
            and (x.get("status") == "failing" or x.get("state") == "failed")]


# Errors: Raises PublishRefused ("criterion_failed") naming every failed
#   criterion: no approval, acceptance or operation publishes, opens, marks or
#   merges a candidate a check shows wrong. "Accept as incomplete" covers only
#   criteria that are unverified or a reviewer's account only.
def refuse_failed_criteria(c: Candidate) -> None:
    failed = failed_criteria(c)
    if failed:
        n = len(failed)
        raise PublishRefused(
            f"acceptance criteri{'on' if n == 1 else 'a'} {', '.join(failed)} failed on this "
            "candidate: a check shows it is not met, and accepting it as incomplete does not "
            "cover a failure", kind="criterion_failed",
            recovery="read the failing check, change the task or the code, and run it again")


# Errors: Raises PublishRefused ("criterion_failed") for any failed criterion
#   (refuse_failed_criteria()), then ("incomplete") unless the approver named
#   exactly the acceptance criteria the run left not covered (case-insensitive,
#   comma-separated). A candidate with none needs nothing, and one that names criteria
#   verified since (a stale approval page) is refused ("approval_mismatch").
def refuse_unaccepted_incomplete(c: Candidate, accept_incomplete: str) -> None:
    refuse_failed_criteria(c)
    named = sorted({x.strip().upper() for x in (accept_incomplete or "").split(",") if x.strip()})
    if named == sorted(c.incomplete):
        return
    if not c.incomplete:
        raise PublishRefused(
            f"you accepted {', '.join(named)} as not verified, and every criterion is verified "
            "now", kind="approval_mismatch",
            recovery="reload the run, read what it shows now, and approve again")
    n = len(c.incomplete)
    raise PublishRefused(
        (f"{n} acceptance criteri{'on is' if n == 1 else 'a are'} not covered "
         f"({', '.join(c.incomplete)}); approving needs your decision to accept the change "
         "as incomplete" if not named else
         f"the criteria you accepted as not covered ({', '.join(named)}) are not the ones this "
         f"run left uncovered ({', '.join(c.incomplete)})"),
        kind="incomplete",
        recovery="read the completeness report, then approve it as incomplete, or change the "
                 "task and run it again")
