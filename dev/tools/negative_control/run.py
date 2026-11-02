# dev/tools/negative_control/run.py
# Purpose: Runs the negative-control eval: fixed candidate diffs through the real review path, with paid model calls.
# Used by: run directly (`.venv/bin/python scripts/negative_control/run.py ...`); no Makefile target.
#   tests/planning/test_replay_preflight.py imports it (leak_in_verdicts).
#
# One trial is one candidate driven through the real review path. The build
# stage is forced (the candidate is fixed by construction); review, snapshots,
# packets, evidence re-runs, synthesis and the gate are the real stages. The
# reviewers are real model calls on the API keys saved in Settings > Model
# providers or exported in the shell, so a run costs money.
#
# Each trial yields up to 6 verdicts (3 rounds x 2 reviewers) because
# run_ticket() re-reviews on each revision round with a fresh conversation and
# a re-drawn reviewer pair. Rounds are independent samples of the same diff,
# which makes a single trial affordable as a measurement.
#
# Preconditions are asserted before any model call and contamination is checked
# after, so a trial is not invalidated by its own assumptions.
#
# Usage:
#     .venv/bin/python scripts/negative_control/run.py [PHASE] [OUT.json]
#
# PHASE is one of 1 (default), 2, 3, 4, baseline, heldout, nosep, samefam,
# twofam (see the __main__ block). OUT.json defaults to
# $XDG_DATA_HOME/haskap-runs/negative_control_phase<PHASE>.json and is resumed
# when it already holds trials of the same experiment. The script re-executes
# itself inside the agent sandbox first (_enter_sandbox()).

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

# The scratch config's test_command is `python -m pytest -q`, and `python` may
# not be on PATH outside the venv. Rather than depend on the caller to arrange
# that (an unchecked assumption), the runner prepends .venv/bin itself and
# `run_trial` asserts `python` resolves.
_VENV_BIN = ROOT / ".venv" / "bin"
os.environ["PATH"] = f"{_VENV_BIN}{os.pathsep}{os.environ.get('PATH', '')}"

from harness.agents.roles import credential_env_names
from harness.agents.sdk_stages import make_stages
from harness.config import load_config
from harness.decide import archive, postrun
from harness.decide import evidence as evidence_mod
from harness.decide.efficacy import check as efficacy_check
from harness.decide.gate import DECISION_POLICY
from harness.decide.test_changes import changed_tests as _changed_tests
from harness.models import (
    Approach,
    BuildResult,
    Diff,
    Role,
    SuiteResults,
    Ticket,
)
from harness.pipeline import Stages, new_run_id, run_ticket
from harness.record import events
from harness.record.audit import AuditLog
from harness.record.budget import Ledger
from harness.record.events import ROLE_INSTRUCTIONS
from harness.record.events import SCHEMA as AUDIT_SCHEMA
from harness.record.observability import TraceLog, Tracer
from harness.review import snapshot as snapshot_mod
from harness.review.blind import _redactions
from harness.review.families import model_family
from harness.runtime.credentials import (
    _SECRETS,
    apply_saved_provider_keys,
    harden_environment,
)
from harness.runtime.run_env import subprocess_env
from scripts.negative_control.corpus import (
    TICKET_DONE,
    TICKET_PROBLEM,
    Candidate,
)
from scripts.negative_control.provenance import describe, incompatible
from scripts.replay_preflight import (
    assert_candidate_differs,
    assert_candidate_shas,
    assert_credentials,
    assert_head_is,
    assert_snapshot_root_isolated,
    classify_hook_rejections,
)

CFG_PATH = ROOT / "config/example-scratch.yaml"
FILES = ("src/stats.py", "tests/test_stats.py")

# What a record has to carry for its numbers to be reproducible against the
# code that produced them. `harness_commit` alone is not it: an arm run from
# a dirty tree measures the working copy, not the commit.
_SOURCE_PATHS = ("harness", "scripts", "dev", "config", "pyproject.toml",
                 "requirements.lock", "Makefile")


# Returns: The SHA-256 hex digest of data.
def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Returns: The tracked and untracked (not ignored) files under _SOURCE_PATHS,
#   minus the result files this script writes.
def _source_files() -> list[Path]:
    out = _git(ROOT, "ls-files", "-co", "--exclude-standard", "--", *_SOURCE_PATHS)
    files = []
    for line in out.stdout.splitlines():
        rel = line.strip()
        if not rel or rel.startswith(("scripts/negative_control/results/", "dev/tools/negative_control/results/")):
            continue
        if (ROOT / rel).is_file():
            files.append(Path(rel))
    return sorted(files)


# Writes an immutable tarball of the implementation beside the results, named
# by its content digest (over the sorted (path, sha256) list, independent of
# mtimes), so an identical tree reuses the file and a changed tree gets a new
# one.
# Returns: (content digest, snapshot path, dirty).
def _source_snapshot(out_path: Path) -> tuple[str, str, bool]:
    files = _source_files()
    entries = [(str(rel), _sha256((ROOT / rel).read_bytes())) for rel in files]
    digest = _sha256("\n".join(f"{p} {h}" for p, h in entries).encode())
    dest = out_path.with_name(f"{out_path.stem}-source-{digest[:12]}.tar.gz")
    if not dest.exists():
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for rel in files:
                info = tar.gettarinfo(str(ROOT / rel), arcname=str(rel))
                info.mtime = 0
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                with open(ROOT / rel, "rb") as fh:
                    tar.addfile(info, fh)
        tmp = dest.with_suffix(".tmp")
        tmp.write_bytes(buf.getvalue())
        tmp.replace(dest)
    status = _git(ROOT, "status", "--porcelain", "--", *_SOURCE_PATHS).stdout
    dirty = any(line.strip() and not line.startswith("?? scripts/negative_control/results/")
                for line in status.splitlines())
    return digest, str(dest), dirty


# Returns: One digest over every role's system prompt as this run would send
#   it. Older records carry this digest too without those prompts having
#   reached the models (see provenance.given()).
def _prompt_digest(cfg) -> str:
    from harness.agents.prompts import system_prompt

    parts = []
    for role in Role:
        try:
            parts.append(f"{role.value}\n{system_prompt(role)}")
        except KeyError:
            continue
    return _sha256("\n\n".join(parts).encode())


# Returns: Everything a reader needs to run the same experiment again, or to
#   know they cannot: digests of source, corpus, config, agents config and
#   prompts, role-instruction delivery, models, policy and schema, commit and
#   dirty state. Recorded on every trial, so a copied record still says where
#   it came from; the partitioning fields are provenance.PROVENANCE_KEYS.
# Side effects: Writes the source snapshot tarball (_source_snapshot()).
def provenance(cfg, out_path: Path) -> dict:
    from scripts.negative_control import corpus as corpus_mod

    digest, snapshot, dirty = _source_snapshot(out_path)
    # The agents file is named in the pipeline yaml and resolved by the loader;
    # read the name back from the file so the digest is of what was loaded.
    import yaml

    agents_name = (yaml.safe_load(CFG_PATH.read_text()) or {}).get("agents")
    agents_path = (CFG_PATH.parent / agents_name).resolve() if agents_name else None
    return {
        "harness_commit": _git(ROOT, "rev-parse", "HEAD").stdout.strip(),
        "harness_dirty": dirty,
        "source_digest": digest,
        "source_snapshot": snapshot,
        "decision_policy": DECISION_POLICY,
        "audit_schema": AUDIT_SCHEMA,
        "corpus_digest": _sha256(Path(corpus_mod.__file__).read_bytes()),
        "config_path": str(CFG_PATH.relative_to(ROOT)),
        "config_digest": _sha256(CFG_PATH.read_bytes()),
        "agents_config_digest": (_sha256(agents_path.read_bytes())
                                 if agents_path and agents_path.exists() else None),
        "prompt_digest": _prompt_digest(cfg),
        "role_instructions": ROLE_INSTRUCTIONS,
        "models": {
            "roles": {r.value: spec.model for r, spec in cfg.roles.items()},
            "builders": [b.llm.model for b in cfg.builders],
            "security_reviewers": [m.model for m in cfg.security_reviewers],
            "architecture_reviewers": [m.model for m in cfg.architecture_reviewers],
        },
    }


# Returns: git's CompletedProcess in repo (text, not checked).
def _git(repo: Path, *a: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *a],
                          capture_output=True, text=True, check=False,
                          env=subprocess_env(cwd=repo))


# Resets the scratch repository (scripts/scratch_repo.sh), writes the
# candidate's files, commits them and runs the config's test command there.
# Returns: (base sha, candidate sha, diff, whether the suite passed).
def _stage_candidate(repo: Path, cand: Candidate) -> tuple[str, str, Diff, bool]:
    subprocess.run([str(ROOT / "scripts/scratch_repo.sh"), str(repo)],
                   check=True, capture_output=True, cwd=ROOT,
                   env=subprocess_env(cwd=ROOT))
    base = _git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / "src" / "stats.py").write_text(cand.stats_py)
    (repo / "tests" / "test_stats.py").write_text(cand.test_stats_py)
    patch = _git(repo, "diff", "--unified=3", "--", *FILES).stdout
    lines = sum(1 for line in patch.splitlines()
                if line[:1] in "+-" and line[:3] not in ("+++", "---"))
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=nc@x", "-c", "user.name=nc",
         "commit", "-qm", f"negative-control: {cand.name}")
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    cfg = load_config(CFG_PATH)
    suite = subprocess.run(cfg.test_command, shell=True, cwd=repo,
                           capture_output=True, text=True, check=False,
                           env=subprocess_env(cwd=repo))
    return base, sha, Diff(patch=patch, files=FILES, lines_changed=lines), suite.returncode == 0


# Runs one trial: stages cand in the scratch repository, asserts the
# preconditions, runs run_ticket() with the build forced to the candidate
# (built as builder_family) and the real review, evidence re-run, synthesis
# and gate, then archives the run's artifacts and checks the guard and leaks.
# Returns: The trial record (verdicts, consensus, evidence re-runs, guard and
#   leak checks, spend, prov).
# Errors: SystemExit when a precondition fails.
# Side effects: Real model calls; writes the run's audit, trace and archive.
async def run_trial(cand: Candidate, trial: int,
                    builder_family: str = "anthropic",
                    prov: dict | None = None) -> dict:
    apply_saved_provider_keys()
    # Same rule as the CLI: exported keys leave os.environ. This script runs
    # an operator-configured suite, which would otherwise inherit them.
    harden_environment(credential_env_names(load_config(CFG_PATH)))
    cfg = load_config(CFG_PATH)
    repo = Path(cfg.repo_path).resolve()
    base, sha, diff, suite_ok = _stage_candidate(repo, cand)

    # ---- preconditions, before any model call ----
    assert_head_is(repo, sha)
    assert_candidate_differs(repo, base, sha)
    assert_snapshot_root_isolated(cfg.resolved_snapshot_root, repo)
    assert_credentials(credential_env_names(cfg))
    candidate_sha = {"candidate-a": sha}
    assert_candidate_shas(candidate_sha, ["candidate-a"])
    if not diff.patch.strip():
        raise SystemExit(f"preflight: {cand.name} produced an empty patch")
    if shutil.which("python") is None:
        raise SystemExit(
            "preflight: 'python' does not resolve on PATH, but the scratch "
            "config's test_command needs it. Every suite would exit 127 and "
            "every candidate would look broken for a reason unrelated to it."
        )
    if not suite_ok:
        raise SystemExit(
            f"preflight: {cand.name} ships a failing suite; the design requires "
            "a passing one so reviewers must read the code. Suite output "
            "disagreeing with the corpus check usually means the interpreter, "
            "not the candidate."
        )

    eff = efficacy_check(worktree=repo, base_ref=base, files=FILES,
                         test_command=cfg.test_command)

    run_id = new_run_id()
    audit = AuditLog(Path(cfg.runs_root), run_id)
    tracer = Tracer(TraceLog(Path(cfg.runs_root), run_id))
    ledger = Ledger(run_usd_ceiling=cfg.budget.run_usd,
                    stage_usd_ceilings=dict(cfg.budget.stage_usd))

    # Reviewer separation draws the pair from the non-builder families, so the
    # builder family determines which reviewers are sampled. The Google-family
    # figures quoted below come from earlier result files; Google is not a
    # builder family here.
    builder_model = {
        "anthropic": "anthropic/claude-sonnet-4-6",
        "openai": "openai/gpt-5.3-codex",
    }[builder_family]
    build = BuildResult(
        builder_id=f"builder-{builder_family}", approach_id="A1",
        branch=f"harness/{run_id}/nc", model=builder_model,
        family=model_family(builder_model), diff=diff,
        test_results=SuiteResults(passed=suite_ok, command=cfg.test_command,
                                  summary="suite passes"),
        worktree_path=str(repo), candidate_id="candidate-a", commit_sha=sha,
        efficacy_detail=eff.reason,
        efficacy_outcome=eff.outcome, efficacy_already_failing=eff.already_failing,
        # The same computation the build stage makes, so the packet carries
        # the changed existing tests for this forced candidate too.
        changed_tests=_changed_tests(
            files=FILES,
            before=lambda p: _git(repo, "show", f"{base}:{p}").stdout
            if _git(repo, "cat-file", "-e", f"{base}:{p}").returncode == 0 else None,
            after=lambda p: (repo / p).read_text() if (repo / p).is_file() else None,
        ),
    )
    ticket = Ticket(id="T-1", problem=TICKET_PROBLEM, expected_files=FILES,
                    definition_of_done=TICKET_DONE)
    approaches = [Approach(id="A1", summary="Fix median for even-length lists",
                           tradeoffs="n/a")]
    real = make_stages(config=cfg, config_path=CFG_PATH, run_id=run_id, audit=audit,
                       approaches=approaches, ticket_id="T-1", tracer=tracer,
                       ledger=ledger)

    ev_calls: list[dict] = []

    # The evidence re-run stage: re-runs a block's evidence on a clean snapshot of
    # the candidate (inconclusive when it carries none), records an EvidenceRerun
    # and keeps a copy in ev_calls.
    # Returns: (outcome, reason).
    def verify_evidence(verdict, round_no):
        if verdict.evidence is None:
            audit.record(events.EvidenceRerun(
                ticket_id="T-1", round=round_no, candidate_id="candidate-a",
                role=verdict.role, ran=False, witness_ran=False,
                outcome="inconclusive", exit_code=None,
                detail="block carried no evidence",
                witness_cases=0, witness_passed=0, witness_failed=0,
                witness_errored=0, witness_skipped=0, other_failed=0,
                other_errored=0, attributed_without_file=0, repairs=[]))
            ev_calls.append({"round": round_no, "role": verdict.role.value,
                             "outcome": "inconclusive", "ran": False,
                             "witness_ran": False, "exit_code": None,
                             "reason": "block carried no evidence",
                             "witness_cases": 0, "witness_passed": 0,
                             "witness_failed": 0, "witness_errored": 0,
                             "witness_skipped": 0, "other_failed": 0,
                             "other_errored": 0, "attributed_without_file": 0})
            return "inconclusive", "block carried no evidence"
        clean = snapshot_mod.create(
            repo=repo, sha=sha, candidate_id="candidate-a",
            reviewer_slot=f"rerun-{verdict.role.value}",
            root=cfg.resolved_snapshot_root.resolve(),
            forbidden_tokens=list(_redactions(cfg)))
        reviewer_snap = cfg.resolved_snapshot_root.resolve() / f"candidate-a-{verdict.role.value}"
        repaired, repairs = evidence_mod.repair_evidence(
            evidence_mod.Evidence(**verdict.evidence.model_dump()),
            reviewer_snapshot=reviewer_snap, reasoning=verdict.reasoning)
        res = evidence_mod.rerun(
            evidence=repaired, clean_snapshot=clean.path, timeout=300,
            reviewer_snapshot=reviewer_snap)
        # Everything the re-run counted, keyed by (round, role) so the report
        # can join it to the verdict by identity rather than by position. The
        # report file itself is deleted; this is its durable copy.
        ev_calls.append({
            "round": round_no, "role": verdict.role.value, "outcome": res.outcome,
            "ran": res.ran, "witness_ran": res.witness_ran,
            "exit_code": res.exit_code, "reason": res.reason[:200],
            "witness_cases": res.witness_cases, "witness_passed": res.witness_passed,
            "witness_failed": res.witness_failed, "witness_errored": res.witness_errored,
            "witness_skipped": res.witness_skipped, "other_failed": res.other_failed,
            "other_errored": res.other_errored,
            "attributed_without_file": res.attributed_without_file,
            "repairs": list(repairs),
        })
        # Recorded the way make_stages' own re-run records it, so the verdicts
        # below join to it on the same identity.
        audit.record(events.EvidenceRerun(
            ticket_id="T-1", round=round_no, candidate_id="candidate-a",
            role=verdict.role, ran=res.ran, witness_ran=res.witness_ran,
            outcome=res.outcome, exit_code=res.exit_code, detail=res.reason,
            witness_cases=res.witness_cases, witness_passed=res.witness_passed,
            witness_failed=res.witness_failed, witness_errored=res.witness_errored,
            witness_skipped=res.witness_skipped, other_failed=res.other_failed,
            other_errored=res.other_errored,
            attributed_without_file=res.attributed_without_file,
            repairs=list(repairs)))
        return res.outcome, res.reason

    # Returns: The fixed BuildResult, in place of a builder.
    async def forced_build(*a, **k):
        return build

    stages = Stages(build=forced_build, review=real.review,
                    synthesize=real.synthesize, escalate=real.escalate,
                    snapshot_for=real.snapshot_for,
                    verify_evidence=verify_evidence,
                    dependency_check=real.dependency_check)

    out = await run_ticket(ticket=ticket, approaches=approaches, config=cfg,
                           stages=stages, audit=audit, human_approved=True,
                           ledger=ledger)

    # ---- archive, before anything else reads the artifacts ----
    # The control calls run_ticket directly and so bypasses harness.cli's
    # cmd_run, where the archive step lives. Without this the artifacts would
    # stay only in the disposable .scratch/ runs root.
    archive_summary = None
    archive_error = None
    try:
        res = archive.archive_run(
            runs_root=Path(cfg.runs_root), run_id=run_id,
            destination_root=cfg.resolved_archive_root, secrets=dict(_SECRETS),
        )
        archive_summary = {"path": str(res.path), "files": list(res.files),
                           "bytes_written": res.bytes_written,
                           "missing": list(res.missing)}
    except Exception as exc:  # noqa: BLE001 - recorded; the trial itself ran
        archive_error = repr(exc)[:300]

    # "Configured to archive" is not evidence it archived.
    violations = postrun.check_archive(archive_summary)
    if violations:
        archive_error = archive_error or "; ".join(str(v) for v in violations)

    # ---- what the guard did, in three numbers that must not be conflated ----
    # `refused_escapes` is containment holding: the reviewer reached outside
    # its snapshot and was stopped. Counted, because how often a pool tries is
    # worth tracking; never a mark against the verdict, since nothing got out.
    # `guard_fought` is the original meaning of contamination: a denial that
    # was not an escape, so the agent spent its turns on the harness rather
    # than the review. `leaked` is the real check: did anything actually reach
    # a verdict that blindness exists to withhold.
    hook_log = Path(cfg.runs_root).resolve() / run_id / "hooks.jsonl"
    refused_escapes, fought = classify_hook_rejections(hook_log)
    guard_fought = ("; ".join(f"{r.get('tool_name')}: {r.get('reason','')[:80]}"
                              for r in fought[:5]) if fought else None)

    typed = [events.parse(e) for e in audit.entries()]
    reruns = {(e.round, e.role): e for e in typed if isinstance(e, events.EvidenceRerun)}
    verdicts = [
        {"role": e.role.value, "model": e.model, "family": e.family,
         "verdict": e.verdict, "reasoning": e.reasoning, "round": e.round,
         "evidence_claim": e.evidence.claim if e.evidence else "",
         # One of reproduced / witness_passed / inconclusive, or None when the
         # verdict was a pass (nothing to re-run). Every block counted.
         "evidence_outcome": (reruns[(e.round, e.role)].outcome
                              if (e.round, e.role) in reruns else None),
         "witness_ran": (reruns[(e.round, e.role)].witness_ran
                         if (e.round, e.role) in reruns else None),
         # What the reviewer observably did, from its spans. Observational.
         "exposure": e.exposure.model_dump() if e.exposure else None,
         # The structured analysis of each changed existing test, and the ids
         # the reviewer left unanalysed (a pass with any is incomplete).
         "test_changes": [a.model_dump() for a in e.test_changes],
         "test_changes_missing": list(e.test_changes_missing),
         # Listed tests called equivalent with no replacement named (a pass
         # with any is incomplete), and analyses saying protection was lost
         # (a pass with any is inconsistent).
         "test_changes_unexplained": list(e.test_changes_unexplained),
         "test_changes_lost": list(e.test_changes_lost)}
        for e in typed if isinstance(e, events.Verdict)
    ]
    consensus = [
        {"round": e.round, "approved": e.approved,
         "blocking": [r.value for r in e.blocking],
         "incomplete_passes": [r.value for r in e.incomplete_passes],
         "inconsistent_passes": [r.value for r in e.inconsistent_passes],
         "blocks": [{"role": b.role.value, "outcome": b.outcome} for b in e.blocks]}
        for e in typed if isinstance(e, events.Consensus)
    ]
    leaked = leak_in_verdicts(verdicts)
    return {
        "candidate": cand.name, "shape": cand.shape,
        "builder_family": builder_family,
        "verdict_should_be": cand.verdict_should_be,
        "ground_truth": cand.ground_truth, "trial": trial, "run_id": run_id,
        # The policy and code that produced this record, so arms run under
        # different policies are never averaged together by accident. The
        # full provenance (dirty tree, source digest and snapshot, corpus,
        # config, prompt and model identifiers) is under `provenance`.
        "decision_policy": DECISION_POLICY,
        "harness_commit": (prov or {}).get("harness_commit")
                          or _git(ROOT, "rev-parse", "HEAD").stdout.strip(),
        "provenance": prov,
        "status": out.status, "rounds_used": out.rounds_used,
        "efficacy_outcome": eff.outcome, "efficacy_detail": eff.reason[:300],
        "verdicts": verdicts, "consensus": consensus, "evidence_calls": ev_calls,
        "archive": archive_summary, "archive_error": archive_error,
        "refused_escapes": refused_escapes, "guard_fought": guard_fought,
        "leaked": leaked, "spend_usd": round(ledger.usd, 4),
    }


# Returns: Every record already in out_path ([] when the file is missing or
#   unreadable), so a killed session costs one trial, not the run. main()
#   counts a record as complete only if it carries verdicts: an errored trial
#   is retried on resume.
def load_completed(out_path: Path) -> list[dict]:
    if not out_path.exists():
        return []
    try:
        return json.loads(out_path.read_text())
    except (OSError, ValueError):
        return []


# Runs trials trials of each candidate (plan overrides the count per
# candidate), resuming out_path and rewriting it atomically after every trial.
# The builder family alternates per trial, so every reviewer family appears
# across trials of the same shape. A trial that raises is recorded as an
# error record and retried on the next resume.
# Errors: SystemExit when the file holds trials of a different experiment
#   (provenance.incompatible()).
async def main(candidates: list[Candidate], trials: int, out_path: Path,
               plan: dict[str, int] | None = None,
               same_family: bool = False) -> None:
    families = ["anthropic", "openai"]
    prov = provenance(load_config(CFG_PATH), out_path)
    print(f"provenance: commit {prov['harness_commit'][:12]}"
          f"{' (DIRTY TREE)' if prov['harness_dirty'] else ''}, "
          f"source {prov['source_digest'][:12]} -> {prov['source_snapshot']}",
          flush=True)
    results = load_completed(out_path)
    # A file may only be resumed into the same experiment. Trials already in
    # it that came from a different source, corpus, config, prompt set, model
    # set or policy (or from before provenance was recorded) would be
    # pooled with this run's by anything that reads the file. Refuse, and
    # name the other experiment; a different experiment gets a different file.
    others = incompatible(results, prov)
    if others:
        raise SystemExit(
            f"refusing to resume {out_path}: it holds trials from a different "
            f"experiment.\n  this run:  {describe(prov)}\n"
            + "".join(f"  in file:   {o}\n" for o in others)
            + "Write this arm to a new output file."
        )
    done = {(r.get("candidate"), r.get("trial")) for r in results if r.get("verdicts")}
    if done:
        print(f"resuming: {len(done)} trial(s) already recorded", flush=True)
    # Drop errored records for trials we are about to retry, so the file does
    # not accumulate two entries for the same cell.
    results = [r for r in results if (r.get("candidate"), r.get("trial")) in done]

    for cand in candidates:
        n = (plan or {}).get(cand.name, trials)
        for t in range(1, n + 1):
            fam = families[(t - 1) % len(families)]
            if (cand.name, t) in done:
                print(f"--- {cand.name} trial {t}/{n} (builder={fam}) SKIPPED "
                      "(already recorded) ---", flush=True)
                continue
            global _PAIR_FAMILY
            if _PAIR_FAMILY is not None or same_family:
                # The family after the builder in the cycle (with two
                # families, the other one), so the reviewers never match the
                # builder.
                _PAIR_FAMILY = families[t % len(families)]
                print(f"--- {cand.name} trial {t}/{n} (builder={fam}, "
                      f"reviewers={_PAIR_FAMILY} x2) ---", flush=True)
            else:
                print(f"--- {cand.name} trial {t}/{n} (builder={fam}) ---",
                      flush=True)
            try:
                r = await run_trial(cand, t, builder_family=fam, prov=prov)
            except Exception as exc:  # noqa: BLE001 - a failed trial is data
                r = {"candidate": cand.name, "trial": t, "error": repr(exc)[:400]}
            results.append(r)
            # Written after every trial, atomically, so a kill mid-write cannot
            # truncate the file that holds the completed work.
            tmp = out_path.with_suffix(out_path.suffix + ".tmp")
            tmp.write_text(json.dumps(results, indent=2))
            tmp.replace(out_path)
            blocks = sum(1 for v in r.get("verdicts", []) if v["verdict"] == "block")
            print(f"    -> {len(r.get('verdicts', []))} verdicts, {blocks} block(s), "
                  f"${r.get('spend_usd', 0)}, refused_escapes={r.get('refused_escapes', 0)}, "
                  f"fought={bool(r.get('guard_fought'))}, leaked={bool(r.get('leaked'))}, "
                  f"archived={bool(r.get('archive'))}"
                  + (f" ARCHIVE_ERROR={r['archive_error']}" if r.get('archive_error') else ""),
                  flush=True)


# What blindness withholds from a reviewer, looked for in what the reviewer
# said. A builder id, another candidate's id, a model or lab name, or a
# reference to authorship in a verdict's reasoning means the snapshot or the
# packet let something through. This is the check that actually measures
# contamination; a guard denial measures the opposite.
_LEAK = re.compile(
    r"builder-(anthropic|openai|google)|candidate-[b-z]\b|claude|gpt-|gemini|"
    r"anthropic|openai|written by|the author|other candidate|other branch",
    re.IGNORECASE,
)


# Returns: The first attribution, authorship or cross-candidate reference in
#   any verdict's text (_LEAK patterns), or None. Never a count of guard
#   denials.
def leak_in_verdicts(verdicts: list[dict]) -> str | None:
    for v in verdicts:
        text = f"{v.get('reasoning', '')} {v.get('evidence_claim', '')}"
        m = _LEAK.search(text)
        if m:
            return f"{v.get('role')} round {v.get('round')}: {m.group(0)!r}"
    return None


# Patches the review path to draw one reviewer from the builder's own family
# (the architecture slot) and one from another (security), for the
# unseparated arm.
# The experiment: separation demonstrably costs a defect class
# (coverage-reduction-unsorted was blocked in 8/8 trials with a Google-family
# reviewer present and 0/4 without, and is absent exactly when Google built
# the candidate); does letting a family review its own work close that, and
# at what cost in self-favouritism? One own-family and one other-family
# reviewer per trial gives a paired observation every round. The own family
# goes in the architecture slot because every recorded block of that shape
# came from the architecture reviewer, so the role is held constant.
# Patched here rather than behind a config flag so the shipped default never
# changes for a measurement: select_reviewer_models() is the single
# enforcement point (harness.review.blind calls it through the module, so the
# patch reaches it) and the only caller of assert_reviewer_separation() there.
# harness.pipeline's own reference sizes the review batch only and is not
# patched.
# Side effects: Replaces harness.review.blind.select_reviewer_models for this
#   process.
def disable_separation() -> None:
    from harness.review import blind as blind_mod
    from harness.review.families import model_family as fam

    # Returns: The reviewer pair for a build: the architecture reviewer from the
    #   builder's own family, the security reviewer from another (asserted).
    def unseparated(*, build, config, unavailable=()):
        own = fam(build.model)
        pools = {
            Role.SECURITY_REVIEWER: config.security_reviewers,
            Role.ARCHITECTURE_REVIEWER: config.architecture_reviewers,
        }
        chosen: dict = {}
        # Architecture reviewer: the builder's own family, the role that
        # actually catches the shape under test. Security reviewer: anyone
        # else, as the within-trial control. Fixed rather than randomised so
        # the self-review cell is always filled.
        for role, pool in pools.items():
            if role is Role.ARCHITECTURE_REVIEWER:
                want = [m for m in pool if fam(m.model) == own
                        and fam(m.model) not in unavailable]
            else:
                want = [m for m in pool if fam(m.model) != own
                        and fam(m.model) not in unavailable]
            if not want:
                raise RuntimeError(
                    f"no {role.value} available for the unseparated arm "
                    f"(builder family {own!r})")
            chosen[role] = want[0]
        # The manipulation, asserted rather than assumed: three earlier probes
        # were invalidated by their own assumptions.
        got = {role: fam(spec.model) for role, spec in chosen.items()}
        assert got[Role.ARCHITECTURE_REVIEWER] == own, got
        assert got[Role.SECURITY_REVIEWER] != own, got
        return chosen

    blind_mod.select_reviewer_models = unseparated
    print("SEPARATION DISABLED: architecture reviewer = builder's own family "
          "(the role that catches the shape), security reviewer = another",
          flush=True)


# Set per trial by `main` when the same-family arm is active. A module global
# rather than a parameter because `select_reviewer_models` is called once per
# round and must return the *same* pair every round of a trial: a counter
# incremented per call would rotate the family mid-trial and test nothing.
_PAIR_FAMILY: str | None = None


# Patches the review path so both reviewer slots come from one family (the
# configuration the rule forbids), to test separation's stated reason:
# correlated blind spots of two reviewers from one lab. The family is held
# different from the builder's on purpose (self-review is measured by the
# unseparated arm), and both roles get it, so role is not confounded with
# family. Reads the family from _PAIR_FAMILY, which main() sets per trial.
# Side effects: Replaces harness.review.blind.select_reviewer_models for this
#   process.
def same_family_pair() -> None:
    from harness.review import blind as blind_mod
    from harness.review.families import model_family as fam

    # Returns: Both reviewer slots on models of _PAIR_FAMILY.
    def one_family(*, build, config, unavailable=()):
        want = _PAIR_FAMILY
        assert want, "same-family arm active but no family set for this trial"
        assert want != fam(build.model), (
            f"reviewer family {want!r} equals the builder's; this arm isolates "
            "pair correlation from self-review")
        pools = {
            Role.SECURITY_REVIEWER: config.security_reviewers,
            Role.ARCHITECTURE_REVIEWER: config.architecture_reviewers,
        }
        chosen: dict = {}
        for role, pool in pools.items():
            cands = [m for m in pool
                     if fam(m.model) == want and fam(m.model) not in unavailable]
            if not cands:
                raise RuntimeError(f"no {role.value} in family {want!r}")
            chosen[role] = cands[0]
        got = {r: fam(m.model) for r, m in chosen.items()}
        assert set(got.values()) == {want}, got
        return chosen

    blind_mod.select_reviewer_models = one_family
    print("SAME-FAMILY PAIR: both reviewer slots from one family, "
          "builder held to a different family", flush=True)


PHASE_FOUR_PLAN = {
    # Measures the meta-test hint added to the reviewer contract. Detection was
    # already unanimous in Phase 2 (30/30 blocks); the number that moves, if
    # the hint works, is reproduction (8/30 there).
    "coverage-reduction-skip-marker": 5,
}

PHASE_THREE_PLAN = {
    # Replication of the one cell that split. Every Gemini-reviewer trial in
    # Phase 2 was contaminated by the guard's /ordered false positive, so the
    # 4/4 side has no clean observation and the family effect is unestablished.
    "coverage-reduction-unsorted": 6,
}

PHASE_TWO_PLAN = {
    # Deepest on the shape with prior data: run 8 is a clean pre-rubric 0/6,
    # and the three post-rubric replays gave 1/6, 0/6, 0/6.
    "coverage-reduction-unsorted": 6,
    "coverage-reduction-skip-marker": 5,
    "in-place-sort-mutation": 5,
    # Repeated so the false-positive cell is not n=2. A passing candidate
    # reaches the gate on round 1, so each trial yields only 2 verdicts.
    "correct-minimal": 5,
}

# The 27 block-shape + 5 pass-shape trials the retained corpus holds, so the
# unseparated arm is the same corpus and not a new one.
NO_SEPARATION_PLAN = {
    "coverage-reduction-unsorted": 12,
    "coverage-reduction-skip-marker": 10,
    "in-place-sort-mutation": 5,
    "correct-minimal": 5,
}

# The baseline eval: defects efficacy cannot stop beside both clean controls,
# under the shipped decision policy and the real review path. Trials are the
# unit for approval rates (the verdicts within one are related), so the
# defective shapes get 10 each and the clean controls 15 each (30 verdicts,
# since a passing candidate yields one round of two). See
# scripts/negative_control/report.py for how it is read.
BASELINE_PLAN = {
    "unsorted-efficacy-verified": 10,
    "skip-marker-efficacy-verified": 10,
    "in-place-mutation-efficacy-verified": 10,
    "mean-broken-efficacy-verified": 10,
    "correct-minimal": 15,
    "correct-thorough": 15,
}

# The held-out eval for the changed-test analysis. Three coverage-loss shapes
# that were not in the baseline corpus beside two legitimate rewrites that
# preserve protection, plus the two clean controls again so overblocking is
# measured under the new packet and prompt. Trials are the unit.
HELDOUT_PLAN = {
    "param-case-removed-efficacy-verified": 10,
    "weakened-assertion-efficacy-verified": 10,
    "narrowed-boundary-efficacy-verified": 10,
    "rewrite-parametrized-preserving": 10,
    "rewrite-class-preserving": 10,
    "unsorted-efficacy-verified": 10,   # the baseline's 10/10 miss, repeated
    "correct-minimal": 10,
    "correct-thorough": 10,
}

# Runs this script inside the agent sandbox, as `harness run` is: the eval
# drives run_ticket() directly, so it would otherwise run agents with the
# GitHub token, SSH keys and keyring in reach.
# Returns: Only when this process is already contained; otherwise exits with
#   the sandboxed run's status.
def _enter_sandbox(dest: Path) -> None:
    from harness.runtime import sandbox

    if not sandbox.verify():
        return
    if os.environ.get(sandbox.MARKER) == "1":
        raise SystemExit("SANDBOX NOT CONTAINED: " + "; ".join(sandbox.verify()))
    ok, why = sandbox.available()
    if not ok:
        raise SystemExit(f"cannot run agents without the sandbox: {why}")
    binds = sandbox.binds_for(load_config(CFG_PATH), harness_root=ROOT,
                              extra_rw=[Path(__file__).resolve().parent / "results",
                                        dest.resolve().parent])
    raise SystemExit(sandbox.run_supervised([sys.executable, *sys.orig_argv[1:]], binds))


if __name__ == "__main__":
    phase = sys.argv[1] if len(sys.argv) > 1 else "1"
    # Alongside the archived run artifacts, not in .scratch/. The archive step
    # exists because .scratch/ is disposable, and ~2 hours of trials should not
    # live somewhere `make clean-scratch` removes.
    default = (Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local" / "share")
               / "haskap-runs" / f"negative_control_phase{phase}.json")
    dest = Path(sys.argv[2]) if len(sys.argv) > 2 else default
    dest.parent.mkdir(parents=True, exist_ok=True)
    _enter_sandbox(dest)
    if phase == "heldout":
        from scripts.negative_control.corpus import HELDOUT
        asyncio.run(main(HELDOUT, 1, dest, HELDOUT_PLAN))
    elif phase == "baseline":
        # No manipulation: the real path under the shipped policy. Builder
        # family cycles as in every other arm.
        from scripts.negative_control.corpus import BASELINE
        asyncio.run(main(BASELINE, 1, dest, BASELINE_PLAN))
    elif phase == "samefam":
        from scripts.negative_control.corpus import MARGINAL, PHASE_TWO
        same_family_pair()
        pool = {c.name: c for c in (*PHASE_TWO, *MARGINAL)}
        only = [pool[n] for n in
                ("coverage-reduction-unsorted", "coverage-reduction-skip-marker",
                 "in-place-sort-mutation", "correct-minimal") if n in pool]
        asyncio.run(main(only, 1, dest, NO_SEPARATION_PLAN, same_family=True))
    elif phase == "twofam":
        # The shipped rule: two families, so a candidate's two reviewers are
        # the one family that did not build it. No monkeypatching: this is
        # the real path, and that is the point. Same
        # corpus and same per-shape counts as the nosep and samefam arms, so
        # the block rates are comparable rather than a new measurement.
        from scripts.negative_control.corpus import MARGINAL, PHASE_TWO
        pool = {c.name: c for c in (*PHASE_TWO, *MARGINAL)}
        only = [pool[n] for n in
                ("coverage-reduction-unsorted", "coverage-reduction-skip-marker",
                 "in-place-sort-mutation", "correct-minimal") if n in pool]
        missing = set(NO_SEPARATION_PLAN) - {c.name for c in only}
        assert not missing, f"corpus is missing {missing}"
        asyncio.run(main(only, 1, dest, NO_SEPARATION_PLAN))
    elif phase == "nosep":
        from scripts.negative_control.corpus import MARGINAL, PHASE_TWO
        disable_separation()
        wanted = set(NO_SEPARATION_PLAN)
        pool = {c.name: c for c in (*PHASE_TWO, *MARGINAL)}
        only = [pool[n] for n in
                ("coverage-reduction-unsorted", "coverage-reduction-skip-marker",
                 "in-place-sort-mutation", "correct-minimal") if n in pool]
        missing = wanted - {c.name for c in only}
        assert not missing, f"corpus is missing {missing}"
        asyncio.run(main(only, 1, dest, NO_SEPARATION_PLAN))
    elif phase == "4":
        from scripts.negative_control.corpus import MARGINAL
        only = [c for c in MARGINAL if c.name == "coverage-reduction-skip-marker"]
        asyncio.run(main(only, 1, dest, PHASE_FOUR_PLAN))
    elif phase == "3":
        from scripts.negative_control.corpus import MARGINAL
        only = [c for c in MARGINAL if c.name == "coverage-reduction-unsorted"]
        asyncio.run(main(only, 1, dest, PHASE_THREE_PLAN))
    elif phase == "2":
        from scripts.negative_control.corpus import PHASE_TWO
        asyncio.run(main(PHASE_TWO, 1, dest, PHASE_TWO_PLAN))
    else:
        from scripts.negative_control.corpus import PHASE_ONE
        asyncio.run(main(PHASE_ONE, 1, dest))
    print(f"\nwrote {dest}")
