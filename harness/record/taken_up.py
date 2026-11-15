# harness/record/taken_up.py
# Purpose: Finds the checks a resumed run takes up from the run it resumes instead of running them again.
# Used by: harness.agents.sdk_stages, harness.record.resume_identity, harness.specialists.engine.
# Taken up: the candidate's suite, the efficacy check, the reviewers' witness re-runs,
# the acceptance tests, the browser roles' results and app launch records, each only for
# the same revision (the same tree, or the same commit) the origin recorded it for.
# Running a finished check again is not neutral: its output names a temporary directory
# that differs every time, and the environment may have changed since, so the result read
# again is rarely the recorded text. That text is part of what the reviewers and the
# coordinator were asked, so a recomputed check would make every later finished call a new
# call. A resume keeps the recorded result, says so on its record (`check_ended.taken_up_from`,
# `resume_take_up`), and runs only what the origin did not finish. Nothing is taken up
# that cannot be shown whole and the same: a summary the record may have cut, a failed
# suite that names no failing test, a witness for other evidence, another tree.

from __future__ import annotations

import json
from pathlib import Path

from harness.record import events
from harness.record.checks import DETAIL_CHARS


# The finished checks of the run being resumed, by round and candidate, read across its
# lineage (harness.record.lineage): a place (round, candidate) belongs to the nearest run
# that recorded anything there, with that run's revision; an older run's checks count
# only at places no nearer run reached. `found_in` names the run each place was read
# from; `trees` holds the candidate trees from each run's working-state index.
class Origin:
    # Reads the run (and, with lineage, every run it continues, nearest first).
    # Side effects: Reads audit.jsonl and working-state/index.jsonl of each run; unreadable
    #   files contribute nothing.
    def __init__(self, run_dir: Path, *, lineage: bool = True):
        from harness.record import lineage as _lineage

        self.run_dir = Path(run_dir)
        self.run_id = self.run_dir.name
        self.trees: dict[tuple, str] = {}
        self.ended: dict[tuple, dict] = {}
        self.builds: dict[tuple, dict] = {}
        self.reruns: dict[tuple, dict] = {}
        self.verdicts: dict[tuple, dict] = {}
        self.verdict_roles: dict[tuple, list[str]] = {}
        self.test_runs: dict[tuple, dict] = {}
        self.specialist: dict[tuple, dict] = {}
        self.launch: dict[tuple, dict] = {}
        self.found_in: dict[tuple, str] = {}
        self.chain = chain = _lineage.dirs(self.run_dir) if lineage else [self.run_dir]
        claimed: set[tuple] = set()
        for d in chain:
            reached = self._read(d, claimed)
            claimed |= reached

    # Reads one run's records at the places no nearer run reached.
    # Returns: The places (round, candidate) this run reached.
    def _read(self, run_dir: Path, claimed: set[tuple]) -> set[tuple]:
        from harness.record.jsonl import read_jsonl

        reached: set[tuple] = set()
        try:
            for row in read_jsonl(run_dir / "working-state" / "index.jsonl"):
                at = (row.get("round"), row.get("candidate_id"))
                if row.get("kind") == "candidate" and row.get("tree") and at not in claimed:
                    self.trees[at] = str(row["tree"])
                    reached.add(at)
        except Exception:  # noqa: BLE001,S110 - no index: no revision can be shown the same
            pass
        try:
            rows = list(read_jsonl(run_dir / "audit.jsonl"))
        except Exception:  # noqa: BLE001 - an unreadable origin offers nothing
            rows = []
        for e in rows:
            at = (e.get("round"), e.get("candidate_id"))
            name = e.get("event")
            if name not in ("check_ended", "build", "evidence_rerun", "verdict",
                            "acceptance_tests_run", "specialist_checked", "app_launch",
                            "app_readiness"):
                continue
            if at in claimed:
                continue
            reached.add(at)
            self.found_in[at] = run_dir.name
            if name == "check_ended":
                self.ended[(e.get("check"), *at, e.get("reviewer_role"))] = e
            elif name == "build":
                self.builds[at] = e
            elif name == "evidence_rerun":
                self.reruns[(*at, e.get("role"))] = e
            elif name == "verdict":
                self.verdicts[(*at, e.get("role"))] = e
                self.verdict_roles.setdefault(at, []).append(str(e.get("role")))
            elif name == "acceptance_tests_run":
                self.test_runs[at] = e
            elif name == "specialist_checked":
                self.specialist[(*at, e.get("role"))] = e
            elif name in ("app_launch", "app_readiness"):
                self.launch[(name, *at)] = e
        return reached

    # Returns: The run whose records a place's results were read from (this run's id when unknown).
    def run_of(self, round_no, candidate_id) -> str:
        return self.found_in.get((round_no, candidate_id)) or self.run_id

    # Returns: The Origin for `resumed_from` under runs_root (with its lineage), or None when
    #   the name is empty or that run has no audit.jsonl.
    @classmethod
    def load(cls, runs_root: Path, resumed_from: str) -> Origin | None:
        if not resumed_from:
            return None
        run_dir = Path(runs_root) / resumed_from
        return cls(run_dir) if (run_dir / "audit.jsonl").is_file() else None

    # Returns: True when `tree` is non-empty and equals the tree the origin recorded for the place.
    def same_tree(self, round_no: int, candidate_id: str, tree: str) -> bool:
        return bool(tree) and self.trees.get((round_no, candidate_id)) == tree

    # ------------------------------------------------------------ the suite

    # Returns: The candidate's suite result (harness.models.SuiteResults) as the origin recorded
    #   it on the same tree, or None (run it): None for another tree, no check_ended or build
    #   record, a detail that may be cut (DETAIL_CHARS or longer), a failure that names no
    #   failing test, or any other outcome.
    def suite(self, round_no: int, candidate_id: str, tree: str, command: str):
        from harness.checks.exit_codes import collected_nothing
        from harness.models import SuiteResults

        if not self.same_tree(round_no, candidate_id, tree):
            return None
        ended = self.ended.get(("tests", round_no, candidate_id, None))
        build = self.builds.get((round_no, candidate_id))
        # (A result the origin itself took up is the same result: a resume of
        # a resume keeps it too.)
        if not ended or not build:
            return None
        detail = str(ended.get("detail") or "")
        if len(detail) >= DETAIL_CHARS:
            return None      # the record may hold only its tail
        failing = tuple(build.get("failing_tests") or ())
        flaky = bool(build.get("flaky_suspected"))
        outcome = ended.get("outcome")
        if outcome == "passed":
            return SuiteResults(passed=True, command=command, summary=detail,
                                reran_after_failure=flaky, flaky_suspected=flaky,
                                failing_tests=failing if flaky else (),
                                collected_nothing=collected_nothing(0, detail))
        if outcome == "failed" and failing:
            return SuiteResults(passed=False, command=command, summary=detail,
                                reran_after_failure=True, failing_tests=failing)
        if outcome == "collected_nothing":
            return SuiteResults(passed=False, command=command, summary=detail,
                                reran_after_failure=True, collected_nothing=True)
        return None

    # Returns: The efficacy result (harness.decide.efficacy.EfficacyResult) as the origin recorded
    #   it on the same tree, or None when the tree differs, a record is missing, the build's
    #   and the check's recorded reasons disagree, or the result was decided under another rule
    #   or other inputs than `rule` (harness.decide.efficacy.rule_of; none recorded is another).
    def efficacy(self, round_no: int, candidate_id: str, tree: str, *, rule: str):
        from harness.checks.efficacy import EfficacyResult

        if not self.same_tree(round_no, candidate_id, tree):
            return None
        ended = self.ended.get(("efficacy", round_no, candidate_id, None))
        build = self.builds.get((round_no, candidate_id))
        if not ended or not build or not build.get("efficacy_outcome"):
            return None
        if not rule or str(build.get("efficacy_rule") or "") != rule:
            return None      # decided by another rule or with other inputs: decide again
        reason = str(build.get("efficacy_detail") or "")
        if reason != str(ended.get("detail") or ""):
            return None      # the two records disagree: not shown whole
        return EfficacyResult(outcome=build["efficacy_outcome"], reason=reason,
                              already_failing=tuple(build.get("efficacy_already_failing") or ()),
                              base_has_no_suite=bool(build.get("base_has_no_suite")))

    # Returns: The rule key the origin's build of the place recorded its efficacy result under
    #   (harness.decide.efficacy.rule_of), "" when none was recorded.
    def efficacy_rule(self, round_no: int, candidate_id: str) -> str:
        return str((self.builds.get((round_no, candidate_id)) or {}).get("efficacy_rule") or "")

    # ------------------------------------------------------------ witnesses

    # Returns: The origin's evidence re-run of this reviewer's witness on the same tree when the
    #   verdict carried the same evidence (every recorded field equal, any field added since
    #   empty); else None.
    def witness(self, round_no: int, candidate_id: str, role: str, tree: str,
                evidence: dict | None) -> dict | None:
        if evidence is None or not self.same_tree(round_no, candidate_id, tree):
            return None
        rerun = self.reruns.get((round_no, candidate_id, role))
        verdict = self.verdicts.get((round_no, candidate_id, role))
        if not rerun or not verdict or not isinstance(verdict.get("evidence"), dict):
            return None
        then = verdict["evidence"]
        # The same witness: every field it was recorded with is the same, and
        # any field added to the evidence since is empty.
        if _canon(then) != _canon({k: evidence.get(k) for k in then}) or any(
                evidence.get(k) for k in set(evidence) - set(then)):
            return None
        return rerun

    # Returns: The reviewers of this candidate in the order the origin recorded their verdicts
    #   (the order its coordinator was given them).
    def verdict_order(self, round_no: int, candidate_id: str) -> list[str]:
        return list(self.verdict_roles.get((round_no, candidate_id), ()))

    # ------------------------------------------------------------ acceptance tests

    # Returns: The acceptance tests' results the origin recorded on this revision, or None
    #   when there is no record or the revision differs or is empty.
    def acceptance_tests(self, round_no: int, candidate_id: str, revision: str) -> dict | None:
        run = self.test_runs.get((round_no, candidate_id))
        if not run or not revision or run.get("revision") != revision:
            return None
        return dict(run.get("results") or {})

    # Returns: Why those tests failed as the origin recorded it (failures, runner, log), so the
    #   briefs built from them are the origin's word for word; {} for an older record.
    def acceptance_report(self, round_no: int, candidate_id: str) -> dict:
        run = self.test_runs.get((round_no, candidate_id)) or {}
        return {k: run[k] for k in ("failures", "runner", "log") if run.get(k)}

    # ------------------------------------------------------------ browser roles

    # Returns: The browser roles' results the origin recorded on this revision, by role. They
    #   were measured in the agent's own browser session and cannot be recomputed from a
    #   replayed answer: taken up or not at all.
    def specialists(self, round_no: int, candidate_id: str, revision: str) -> dict[str, dict]:
        return {role: e for (r, c, role), e in self.specialist.items()
                if r == round_no and c == candidate_id and revision
                and e.get("revision") == revision}

    # Returns: The same, matched by round and revision only: a loop candidate a resumed run
    #   rebuilds is named by its loop id ("candidate-a-b7") while its checks were recorded
    #   under its build's id ("candidate-a"). The revision is the candidate's commit.
    def specialists_at(self, round_no: int, revision: str) -> dict[str, dict]:
        return {role: e for (r, _c, role), e in self.specialist.items()
                if r == round_no and revision and e.get("revision") == revision}

    # Returns: The origin's app_launch and app_readiness records for this place and revision.
    def launch_records(self, round_no: int, candidate_id: str, revision: str) -> list[dict]:
        return [e for (name, r, c), e in self.launch.items()
                if r == round_no and c == candidate_id and e.get("revision") == revision]

    # Copies an artifact folder of the origin (relative to its run) into this run, so the
    #   paths its records name are this run's too, from the nearest run of the lineage that
    #   has it. Nothing is copied when the destination exists, the source is not a directory,
    #   or the source resolves outside its run directory. Symlinks are copied as links.
    # Side effects: Creates <run_dir>/<rel>; the origin is only read.
    # Errors: OSError (shutil.Error) from the copy.
    def copy_artifacts(self, rel: str, run_dir: Path) -> None:
        import shutil

        if not rel:
            return
        dest = Path(run_dir) / rel
        # From the nearest run of the lineage that kept it (the run a place
        # was read from, when the run being resumed never reached it).
        for d in self.chain:
            src = d / rel
            if src.is_dir() and not dest.exists() and src.resolve().is_relative_to(d.resolve()):
                shutil.copytree(src, dest, symlinks=True)
                return


# Returns: A canonical JSON text of a value (sorted keys, str() for other types).
def _canon(value) -> str:
    return json.dumps(value, sort_keys=True, default=str)


# Records a taken-up check on the resumed run's record: check_started and check_ended
#   (zero duration, the end naming the run whose result it is, with the environment and
#   the provenance the origin recorded, the provenance marked earlier_candidate with the
#   take-up rule), and a resume_take_up event with the resume's account.
# Side effects: Appends audit events; when the origin recorded an environment, records
#   through harness.runtime.run_python.evidence_made that the result came from that
#   package set (said to be from an earlier one when the environment changed since).
def record(audit, *, origin: Origin, check: str, outcome: str, detail: str, ids: dict,
           revision: str = "", reviewer_role=None) -> None:
    # The environment named is the one the origin recorded, never the
    # environment as it is now.
    was = origin.ended.get((check, ids.get("round"), ids.get("candidate_id"),
                            getattr(reviewer_role, "value", reviewer_role))) or {}
    env = dict(was.get("environment") or {})
    audit.record(events.CheckStarted(check=check, reviewer_role=reviewer_role,
                                     environment=env, **ids))
    src = origin.run_of(ids.get("round"), ids.get("candidate_id"))
    # The origin's own provenance, said as taken up from it under the same-tree rule;
    # none when the origin recorded none (never made up here).
    from harness.record import check_provenance

    audit.record(events.CheckEnded(check=check, outcome=outcome, duration_ms=0,
                                   detail=detail[-DETAIL_CHARS:], taken_up_from=src,
                                   reviewer_role=reviewer_role, environment=env,
                                   provenance=check_provenance.taken_up(was, run_id=src), **ids))
    if env:
        from harness.runtime import run_python

        run_python.evidence_made(audit, env, {
            "check": check, "taken_up_from": src,
            "reviewer_role": getattr(reviewer_role, "value", reviewer_role),
            **{k: v for k, v in ids.items() if k != "builder_id"}},
            now=run_python.identity(), by=f"resumed: the {check} check {src} recorded")
    audit.record(events.ResumeTakeUp(
        kind="evidence_rerun" if check == "evidence_rerun" else "check",
        origin_run_id=src, check=check, outcome=outcome, revision=revision,
        ticket_id=ids.get("ticket_id"), round=ids.get("round"),
        candidate_id=ids.get("candidate_id"), builder_id=ids.get("builder_id"),
        agent_role=getattr(reviewer_role, "value", reviewer_role),
        detail=(f"{check.replace('_', ' ')}: the result {src} recorded on the same "
                "revision is kept, not run again (its outcome: " + outcome + ")")))
