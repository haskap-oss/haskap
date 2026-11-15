# harness/checks/gate.py
# Purpose: The deterministic approval gate: joins reviewer verdicts and decides whether a candidate may be approved.
# Used by: harness.agents.sdk_stages, harness.decide.{change_scope,completeness,execution_evidence,
#   spec_guard,ticket_gate}, harness.loop.{detectors,judge}, harness.pipeline, harness.review.blind,
#   harness.runtime.pathguard, scripts.negative_control.run.
#   Also harness.host.checks, harness.checks.candidate, harness.runtime.sandbox.
#   Moved from harness.decide.gate, kept there as a re-export of this module for the old
#   system until it is deleted.
# No model calls and no SDK, LLM client or network imports
# (tests/review_gate/test_gate_is_deterministic.py checks every module in harness/decide).
# The gate is the backstop that does not depend on how persuasive an agent was. Diff
# limits, the path denylist, the configured required checks and the human-approval switch
# come from harness.config.GateConfig; the caller passes the run's own required checks, the
# ticket's protected inputs and its declared files to `evaluate`.
# Decision policy (DECISION_POLICY): every block a reviewer casts holds against its
# candidate for the round, whatever the evidence re-run found; the re-run's outcome is
# recorded and shown, not decisive. Every layer that judges verdicts uses cast_blocks:
# resolve_consensus (the `consensus` event and the synthesizer's input), the pipeline's
# selection refusal and `evaluate` (both through reviewer_findings);
# tests/planning/test_decision_policy.py holds the three to the same answer.
# What `evaluate` requires for GateResult.passed (every finding passes): every required
# check (configured plus `also_required`) reported a truthy result; no changed path matches
# the denylist; no protected input changed, was deleted or moved; the diff is within the
# file and line limits; every verdict's diff_sha256 equals the reviewed diff's sha256;
# every expected reviewer answered with one verdict of its own; no block was cast; no pass
# is incomplete or inconsistent; and human approval is recorded when the configuration
# requires it. harness.pipeline records `awaiting_approval` when the only failed finding is
# human_approval (or every finding passed with acceptance criteria not all shown met), and
# `ready_for_pr` when every finding passed and the criteria are complete. Path matching is
# fail-closed: an ambiguous glob matches (blocks), case-insensitively.

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Mapping, Sequence

from harness.config import GateConfig
from harness.models import (
    BlockEvidence,
    ConsensusOutcome,
    Diff,
    GateFinding,
    GateResult,
    Role,
)

# Written into every `consensus` event, so an eval comparing approval
# behaviour across versions can group trials by the policy that produced them.
# Bump the suffix when the rule in `cast_blocks` changes meaning.
DECISION_POLICY = "every-cast-block-blocks/1"


# Returns: The verdicts that prevent approval: every block a reviewer cast. The single
#   definition; a block's evidence outcome is deliberately not read here (decision policy).
def cast_blocks(verdicts: Iterable) -> list:
    return [v for v in verdicts if v.verdict.value == "block"]


# Returns: The verdicts that are not one reviewer role's own, in input order: a verdict
#   from a role outside REVIEWER_ROLES (a helper's) and every later verdict of a role
#   already seen. A reviewer's helpers' findings are evidence for its verdict, never
#   reviews; a set containing such a verdict cannot approve.
def not_reviews(verdicts: Iterable) -> list:
    from harness.models import REVIEWER_ROLES

    seen: set = set()
    out = []
    for v in verdicts:
        if v.role not in REVIEWER_ROLES or v.role in seen:
            out.append(v)
        seen.add(v.role)
    return out


# Returns: The passes that are not complete reviews: a pass with test_changes_missing (a
#   changed test it did not analyse), with test_changes_unexplained (equivalent protection
#   claimed without naming a replacement), or one `unsubstantiated` rejects. Such a pass
#   cannot approve and does not block.
def incomplete_passes(verdicts: Iterable) -> list:
    return [v for v in verdicts
            if v.verdict.value == "pass"
            and (getattr(v, "test_changes_missing", ())
                 or getattr(v, "test_changes_unexplained", ())
                 or unsubstantiated(v))]


# Returns: Why a pass is not a review: the `invalid` reasons the review stage stamped after
#   its retry (harness.decide.review_quality), or "gave no reasoning" for a pass with empty
#   reasoning (so a verdict that did not come through review_branch cannot slip past);
#   "" otherwise and for every verdict that is not a pass.
def unsubstantiated(verdict) -> str:
    if verdict.verdict.value != "pass":
        return ""
    if (invalid := getattr(verdict, "invalid", ())):
        return "is not a review (" + "; ".join(invalid) + ")"
    if not (getattr(verdict, "reasoning", "") or "").strip():
        return "gave no reasoning"
    return ""


# Returns: The passes whose own changed-test analysis says protection was lost
#   (non-empty test_changes_lost). They cannot approve and are not rewritten as blocks (the
#   analysis is a model judgement). The review stage first moves a loss on a test whose
#   requirement change was approved out of test_changes_lost
#   (harness.decide.requirement_changes).
def inconsistent_passes(verdicts: Iterable) -> list:
    return [v for v in verdicts
            if v.verdict.value == "pass" and getattr(v, "test_changes_lost", ())]


# Translates a gitignore-style glob into an anchored, case-insensitive regex: `**` crosses
#   directory separators, `*` and `?` do not, a pattern without "/" matches at any depth, and
#   a trailing "/**" also matches the directory itself. Each choice errs toward blocking.
# Returns: The compiled pattern.
def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    pat = pattern.strip().replace("\\", "/")
    anywhere = "/" not in pat.rstrip("/")

    out: list[str] = []
    i = 0
    while i < len(pat):
        ch = pat[i]
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif ch == "*":
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1

    body = "".join(out)
    # A trailing "/**" matches the directory itself as well as everything under
    # it, so a denylisted directory cannot be sidestepped by naming it bare.
    if pat.endswith("/**"):
        body = body[: -len("/.*")] + "(?:/.*)?"
    prefix = "(?:.*/)?" if anywhere else ""
    # Case-insensitive on purpose. On a case-insensitive filesystem ".GITHUB"
    # and ".github" are the same directory, and over-matching is the
    # fail-closed direction: a false block costs a run, a false pass ships.
    return re.compile(rf"^{prefix}{body}$", re.IGNORECASE)


_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13,
              '"': 34, "\\": 92}


# Undoes git's C-quoting of a path (core.quotePath prints names with non-ASCII bytes,
#   quotes or control characters quoted, which would otherwise fall outside every pattern).
# Returns: The unquoted path; a path not wrapped in double quotes is returned unchanged;
#   invalid UTF-8 decodes to the replacement character.
def _git_unquote(path: str) -> str:
    if len(path) < 2 or path[0] != '"' or path[-1] != '"':
        return path
    body, out, i = path[1:-1], bytearray(), 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            n = body[i + 1]
            octal = body[i + 1:i + 4]
            if len(octal) == 3 and all(ch in "01234567" for ch in octal):
                out.append(int(octal, 8) & 0xFF)
                i += 4
                continue
            if n in _C_ESCAPES:
                out.append(_C_ESCAPES[n])
                i += 2
                continue
        out += c.encode("utf-8")
        i += 1
    return out.decode("utf-8", errors="replace")


# Returns: A repository-relative path with git quoting, leading "./" and "/" removed and
#   backslashes turned into "/".
def _normalise(path: str) -> str:
    p = _git_unquote(path.strip()).replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


# Returns: path in one spelling, relative to the repository: _normalise() (git quoting,
#   "./", a leading "/", backslashes), then "." and ".." parts resolved (never above the
#   top) and doubled or trailing "/" removed; "" for none. The one spelling every
#   comparison of a changed path with a ticket's entry uses (protected_hits(),
#   harness.decide.change_scope).
def canonical_path(path) -> str:
    p = _normalise(str(path))
    return posixpath.normpath("/" + p).lstrip("/") if p else ""


# Returns: (file, protected entry) for each changed file that is a protected input or lies
#   under a protected folder (Ticket.protected_files), both in canonical_path() spelling
#   and compared without case: an entry spelled another way ("./Config//", "src/../config")
#   still protects, and so does a file written in other letters (the same file on a
#   case-insensitive disk). Literal comparison, not a glob. A deletion counts, and so does
#   a rename (diffs are taken with --no-renames, so a moved file appears as its old path
#   deleted).
def protected_hits(files: Iterable[str], protected: Iterable[str]) -> tuple[tuple[str, str], ...]:
    entries = [(e, e.casefold()) for e in (canonical_path(p) for p in protected) if e]
    hits: list[tuple[str, str]] = []
    for raw in files:
        path = canonical_path(raw)
        folded = path.casefold()
        for entry, f in entries:
            if folded == f or folded.startswith(f + "/"):
                hits.append((path, entry))
                break
    return tuple(hits)


# Returns: The changed files the ticket neither creates nor names as files it works on
#   (new_files, expected_files; a folder covers what is under it).
def outside_declared(files: Iterable[str], declared: Iterable[str]) -> tuple[str, ...]:
    entries = [e for e in (_normalise(p).rstrip("/") for p in declared) if e]
    out = []
    for raw in files:
        path = _normalise(raw)
        if path and not any(path == e or path.startswith(e + "/") for e in entries):
            out.append(path)
    return tuple(out)


# Returns: (file, pattern) for each changed file matching a denylist glob (first match per file).
def denylisted_paths(
    files: Iterable[str], denylist: Iterable[str]
) -> tuple[tuple[str, str], ...]:
    matchers = [(p, _glob_to_regex(p)) for p in denylist]
    hits: list[tuple[str, str]] = []
    for raw in files:
        path = _normalise(raw)
        if not path:
            continue
        for pattern, rx in matchers:
            if rx.match(path):
                hits.append((path, pattern))
                break
    return tuple(hits)


# Applies the consensus rule (every cast block blocks) to a joined verdict set.
# Returns: (met, detail). False with no verdicts, with any cast block (reported first,
#   complete set or not), or with any missing reviewer. Incomplete, inconsistent and foreign
#   verdicts are judged by reviewer_findings, not here.
def consensus_met(outcome: ConsensusOutcome) -> tuple[bool, str]:
    verdicts = outcome.verdicts
    if not verdicts:
        return False, "no reviewer verdicts were recorded"

    blocking = cast_blocks(verdicts)
    # Blocks are reported first and on their own terms, whether or not the
    # set is complete: a block that was cast is a block, and a reviewer that
    # never answered could only have added another.
    if blocking:
        roles = ", ".join(sorted({v.role.value for v in blocking}))
        return False, f"{len(blocking)}/{len(verdicts)} blocked ({roles})"
    if outcome.missing_roles:
        missing = ", ".join(sorted(r.value for r in outcome.missing_roles))
        return False, (
            f"{len(verdicts)}/{outcome.expected_reviewers} reviewers "
            f"returned; no verdict from {missing}, and an incomplete set "
            "cannot pass"
        )
    return True, f"unanimous pass across {len(verdicts)} reviewers"


# Applies the gate's reviewer rules as three findings. Shared with the pipeline, which asks
#   before the gate whether a synthesis selection could pass at all; none depends on the diff.
# Returns: [reviewer_coverage (some verdict returned, none foreign, none missing),
#   reviewer_consensus (consensus_met), test_change_analysis (no incomplete or inconsistent pass)].
def reviewer_findings(outcome: ConsensusOutcome) -> list[GateFinding]:
    # Coverage is its own finding: whether the reviewers agreed and whether
    # they all answered are different questions, and folding coverage into
    # consensus would misreport a branch with verdicts as having none.
    foreign = not_reviews(outcome.verdicts)
    if not outcome.verdicts:
        # No reviewer returned at all (a packet that could not be built, a
        # re-run that raised) is no coverage, whatever was "expected".
        coverage = GateFinding(
            check="reviewer_coverage", passed=False,
            detail="no reviewer returned a verdict")
    elif foreign:
        who = ", ".join(sorted({v.role.value for v in foreign}))
        coverage = GateFinding(
            check="reviewer_coverage", passed=False,
            detail=(f"{len(foreign)} verdict{'' if len(foreign) == 1 else 's'} that "
                    f"{'is' if len(foreign) == 1 else 'are'} not a reviewer's own ({who}): a "
                    "reviewer's helpers are never counted as reviews, and a role has one "
                    "verdict"))
    elif outcome.missing_roles:
        missing = ", ".join(sorted(r.value for r in outcome.missing_roles))
        coverage = GateFinding(
            check="reviewer_coverage", passed=False,
            detail=(
                f"{len(outcome.verdicts)}/{outcome.expected_reviewers} reviewers "
                f"returned; no verdict from {missing}"
            ),
        )
    else:
        coverage = GateFinding(
            check="reviewer_coverage", passed=True,
            detail=f"all {outcome.expected_reviewers or len(outcome.verdicts)} "
                   "reviewers returned",
        )
    ok, detail = consensus_met(outcome)
    problems: list[str] = []
    for v in incomplete_passes(outcome.verdicts):
        if v.test_changes_missing:
            problems.append(f"{v.role.value} passed without analysing the changed "
                            f"test{'' if len(v.test_changes_missing) == 1 else 's'} "
                            + ", ".join(v.test_changes_missing))
        if v.test_changes_unexplained:
            problems.append(f"{v.role.value} passed claiming equivalent protection "
                            "without saying where for " + ", ".join(v.test_changes_unexplained))
        if (why := unsubstantiated(v)):
            problems.append(f"{v.role.value} passed but {why} (an incomplete review, "
                            "not an approval)")
    for v in inconsistent_passes(outcome.verdicts):
        problems.append(f"{v.role.value} passed while its own analysis says protection "
                        "was lost for " + ", ".join(v.test_changes_lost)
                        + " (inconsistent pass; not a block)")
    if problems:
        analysis = GateFinding(check="test_change_analysis", passed=False,
                               detail="; ".join(problems))
    else:
        analysis = GateFinding(
            check="test_change_analysis", passed=True,
            detail="every pass analysed every changed existing test consistently, "
                   "or none changed",
        )
    return [coverage,
            GateFinding(check="reviewer_consensus", passed=ok, detail=detail),
            analysis]


# Returns: A "diff --git a/<p> b/<p>" line's b-side path; "" for any other line.
def _diff_path(line: str) -> str:
    return line.rsplit(" b/", 1)[-1] if line.startswith("diff --git ") and " b/" in line else ""


# The one rule for the CAD exports a patch may show as generated: only those Haskap's CAD check
# of this candidate made (generated, Diff.generated: harness.cad.check.verified_exports, the
# check's record bound to the candidate's commit and tree, each file's blob the one the check
# found the same as its own export). Any other file, a manifest or a STEP file beside one
# included, is shown in full and counted.
# Returns: {path: (lines added and removed, the model source)} of each such export with
#   changed lines in the patch; {} when none.
def _cad_bound(patch: str, generated: Mapping[str, str]) -> dict[str, tuple[int, str]]:
    if not generated:
        return {}
    per: dict[str, int] = {}
    cur = ""
    for line in str(patch or "").splitlines():
        if line.startswith("diff --git "):
            cur = _diff_path(line)
            per[cur] = 0
        elif cur and not line.startswith(("+++", "---")) and line[:1] in ("+", "-"):
            per[cur] += 1
    return {p: (n, str(generated[p])) for p, n in per.items() if n and p in generated}


# Returns: {path: lines added and removed} of the CAD exports Haskap's CAD check of this
#   candidate made, in a patch (_cad_bound). {} when none.
def cad_exports(patch: str, generated: Mapping[str, str]) -> dict[str, int]:
    return {p: n for p, (n, _source) in _cad_bound(patch, generated).items()}


# Returns: {path: the one line a reader is shown in place of its text} for each export
#   _cad_bound gives: "<path>: the same file Haskap's CAD check of this candidate exported from
#   <source> (apart from the time stamp in its header); N lines, not shown".
def cad_export_notes(patch: str, generated: Mapping[str, str]) -> dict[str, str]:
    return {p: f"{p}: the same file Haskap's CAD check of this candidate exported from "
               f"{source or 'the model source'} (apart from the time stamp in its header); "
               f"{n} line{'' if n == 1 else 's'}, not shown"
            for p, (n, source) in _cad_bound(patch, generated).items()}


# Returns: (patch with each export cad_export_notes names folded: its hunks replaced by its note
#   line under the file's own header lines; the notes). The patch unchanged with {} when it
#   holds none.
def fold_cad_exports(patch: str, generated: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    notes = cad_export_notes(patch, generated)
    if not notes:
        return patch, {}
    out: list[str] = []
    note = ""
    for line in str(patch).splitlines(keepends=True):
        if line.startswith("diff --git "):
            note = notes.get(_diff_path(line.rstrip("\n")), "")
            out.append(line)
        elif not note:
            out.append(line)
        elif line.startswith(("@@", "Binary files ", "GIT binary patch")):
            if note != "shown":
                out.append(note + "\n")
                note = "shown"
        elif note != "shown":
            out.append(line)
    return "".join(out), notes


# Runs every gate rule; all are evaluated even after a failure so the escalation summary
#   can report everything at once.
# Inputs: diff is the full candidate diff (what would ship); outcome the joined verdicts;
#   check_results maps a check name to True (passed), False (failed) or None (could not
#   complete, which fails like a missing one); check_details holds a check's own words (a
#   passing check whose detail starts "not applicable: " is reported as not applicable);
#   also_required adds the run's own required checks; reviewed_diff is the diff the
#   reviewers were given (denylisted paths removed), used only for verdict freshness and
#   defaulting to `diff`; protected_files are refused if changed; declared_files only add
#   an informational ticket_scope finding that always passes.
# Returns: GateResult with every finding; passed only when every finding passed (the list
#   in the module comment).
def evaluate(
    *,
    diff: Diff,
    outcome: ConsensusOutcome,
    check_results: Mapping[str, bool | None],
    human_approved: bool,
    config: GateConfig,
    reviewed_diff: Diff | None = None,
    check_details: Mapping[str, str] | None = None,
    also_required: Sequence[str] = (),
    protected_files: Sequence[str] = (),
    declared_files: Sequence[str] | None = None,
    review_expected: bool = True,
) -> GateResult:
    findings: list[GateFinding] = []

    # 1. Required checks.
    for name in [*config.required_checks, *(n for n in also_required
                                            if n not in config.required_checks)]:
        if name not in check_results:
            findings.append(
                GateFinding(
                    check=f"required_check:{name}",
                    passed=False,
                    detail=f"required check {name!r} did not report a result",
                )
            )
        else:
            result = check_results[name]
            ok = bool(result)
            # The check's own words when it has any: "efficacy: failed" alone
            # would send a reader to the build event to learn that the suite
            # never ran, and the gate is the artifact people read first. The
            # detail is "<name>: <word>", then a U+2014 dash and the reason
            # (harness.record.claims.gate_status parses it).
            why = (check_details or {}).get(name, "")
            word = "passed" if ok else "incomplete" if result is None else "failed"
            if ok and why.startswith("not applicable: "):
                # A check with nothing to judge passes, said as not applicable
                # (never read as an approval).
                word, why = "not applicable", why.removeprefix("not applicable: ")
            findings.append(
                GateFinding(
                    check=f"required_check:{name}",
                    passed=ok,
                    detail=f"{name}: {word}" + (f" — {why}" if why else ""),
                )
            )

    # 2. Denylisted paths.
    hits = denylisted_paths(diff.files, config.denylist_paths)
    findings.append(
        GateFinding(
            check="denylist_paths",
            passed=not hits,
            detail=(
                "no denylisted paths touched"
                if not hits
                else "; ".join(f"{f} matches {p!r}" for f, p in hits)
            ),
        )
    )

    # 2b. The ticket's protected inputs (``Ticket.protected_files``): files
    # the person said must not change. Changed, deleted or moved away, the
    # candidate is refused, whatever any reviewer said.
    if protected_files:
        touched = protected_hits(diff.files, protected_files)
        findings.append(GateFinding(
            check="protected_files", passed=not touched,
            detail=("no protected input changed (" + ", ".join(protected_files) + ")"
                    if not touched else
                    "; ".join(f"{f} is protected by the task ({p})" for f, p in touched))))

    # 2c. Files outside what the task lists (Creates / Modifies). Shown, not
    # refused: the ticket's lists name the files a task is about, and a
    # change routinely adds a test or a helper beside them; nothing in the
    # product promises the change stays inside them. Protected inputs are
    # the files that must not change, and are refused above.
    if declared_files:
        extra = outside_declared(diff.files, declared_files)
        if extra:
            shown = ", ".join(extra[:20]) + (f" and {len(extra) - 20} more" if len(extra) > 20 else "")
            findings.append(GateFinding(
                check="ticket_scope", passed=True,
                detail=(f"{len(extra)} changed file{'' if len(extra) == 1 else 's'} the task "
                        f"does not list: {shown}")))

    # 3. Diff size: what a person reads. The CAD exports Haskap's CAD check of this candidate
    # made (cad_exports: Diff.generated, from the check's record) are not counted, said.
    exports = cad_exports(diff.patch, dict(diff.generated))
    file_count = len(diff.files) - len(exports)
    lines = diff.lines_changed - sum(exports.values())
    not_counted = (f"; {sum(exports.values())} lines of CAD exports Haskap's CAD check made in "
                   f"{len(exports)} file{'' if len(exports) == 1 else 's'} not counted"
                   if exports else "")
    findings.append(
        GateFinding(
            check="max_diff_files",
            passed=file_count <= config.max_diff_files,
            detail=f"{file_count} files changed (limit {config.max_diff_files}){not_counted}",
        )
    )
    findings.append(
        GateFinding(
            check="max_diff_lines",
            passed=lines <= config.max_diff_lines,
            detail=(
                f"{lines} lines changed "
                f"(limit {config.max_diff_lines}){not_counted}"
            ),
        )
    )

    # 4. Reviewer consensus, evaluated against the diff actually being gated.
    # Freshness is asked of the diff the reviewers were *given*, which is not
    # always the whole diff: denylisted paths are removed before review, since
    # the gate refuses them anyway and no verdict on them could change the
    # outcome. Every other check asks about the full diff, because that is
    # what would ship. Defaults to `diff`, so a caller that does not know
    # about the distinction gets the stricter comparison.
    # A workflow with no code independent review (a CAD workflow: its candidate is a
    # parametric model its own CAD Reviewer judges in 3D and Haskap's CAD check measures)
    # has no verdicts to be fresh and no reviewer coverage or consensus to check.
    if review_expected:
        judged = reviewed_diff or diff
        # `diff_sha256` is the verdict's identity sha (the reviewable diff before
        # scrubbing, stamped by harness.review.blind), and `judged` is that same
        # pre-scrub object, so the two are comparable. Comparing against the
        # scrubbed packet's sha would fail on every diff the scrubber rewrites.
        stale = [v for v in outcome.verdicts if v.diff_sha256 != judged.sha256]
        if stale:
            findings.append(
                GateFinding(
                    check="verdict_freshness",
                    passed=False,
                    detail=(
                        f"{len(stale)} verdict{'' if len(stale) == 1 else 's'} "
                        f"refer{'s' if len(stale) == 1 else ''} to a different diff than the "
                        "one being gated"
                    ),
                )
            )
        else:
            findings.append(
                GateFinding(
                    check="verdict_freshness",
                    passed=True,
                    detail="all verdicts refer to the gated diff",
                )
            )

        findings += reviewer_findings(outcome)

    # 5. Human approval.
    if config.require_human_approval:
        findings.append(
            GateFinding(
                check="human_approval",
                passed=bool(human_approved),
                detail=(
                    "human approval recorded"
                    if human_approved
                    else "human approval required and not recorded"
                ),
            )
        )
    else:
        findings.append(
            GateFinding(
                check="human_approval",
                passed=True,
                detail="human approval not required by config",
            )
        )

    return GateResult(
        passed=all(f.passed for f in findings), findings=tuple(findings)
    )


# Joins a branch's verdicts, fail-closed, into a ConsensusOutcome. Any single block blocks,
#   whatever the other verdicts or the witness re-run; verdicts are never averaged. Missing
#   reviewers are asymmetric: a block from those that answered stands, a pass from an
#   incomplete set does not (the missing reviewer might have objected).
# Inputs: expected defaults to the number of verdicts; missing_roles names reviewers that
#   never answered.
# Returns: The outcome; `approved` is True only with at least one verdict, no block, no
#   missing reviewer and no incomplete, inconsistent or foreign verdict. Each block's
#   evidence outcome is carried for display; it changes nothing.
def resolve_consensus(
    *, branch: str, verdicts: Iterable,
    expected: int | None = None, missing_roles: Iterable = (),
) -> ConsensusOutcome:
    joined = tuple(verdicts)
    # Every cast block counts (DECISION_POLICY), through the one function the
    # gate's own rule reads. The evidence outcome is carried beside the
    # decision so a reader can see what each demonstration was worth without
    # joining `evidence_rerun` by hand; it changes nothing here.
    blocks = cast_blocks(joined)
    blocking: list[Role] = [v.role for v in blocks]
    evidence = tuple(
        BlockEvidence(
            role=v.role, model=v.model,
            claim=(v.evidence.claim if v.evidence else ""),
            outcome=v.evidence_outcome,
            detail=v.rerun_detail,
        )
        for v in blocks
    )
    missing = tuple(missing_roles)
    # An incomplete or inconsistent pass cannot approve: the same rules
    # `reviewer_findings` applies, so the consensus event and the gate cannot
    # disagree about them. Neither adds to `blocking`.
    incomplete = tuple(v.role for v in incomplete_passes(joined))
    inconsistent = tuple(v.role for v in inconsistent_passes(joined))
    foreign = tuple(v.role for v in not_reviews(joined))
    return ConsensusOutcome(
        branch=branch,
        verdicts=joined,
        approved=(bool(joined) and not blocking and not missing
                  and not incomplete and not inconsistent and not foreign),
        foreign_roles=foreign,
        incomplete_pass_roles=incomplete,
        inconsistent_pass_roles=inconsistent,
        blocking_roles=tuple(blocking),
        expected_reviewers=len(joined) if expected is None else expected,
        missing_roles=missing,
        block_evidence=evidence,
    )
