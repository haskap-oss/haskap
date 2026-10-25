# harness/specialists/proofs.py
# Purpose: Re-runs each security-testing proof against a fresh sealed copy of the application and keeps only the ones that still exploit.
# Used by: the security-testing proofs re-run step (harness.loop.engine), tests/security/test_security_testing.py.
#
# A testing agent returns each weakness as a structured finding with an executable proof: a
# short script that reads the started application's base URL from HASKAP_APP_URL and exits 0
# only while the weakness is present. rerun starts ONE fresh sealed copy of the application
# (harness.specialists.browser.SealedTarget, on the Step 1 sealed network namespace) and runs
# every proof against it, each in its own confined process whose terminal is app-scoped and
# joined to the sealed namespace, so a proof reaches only the started copy and nothing else. A
# proof that exits 0 reproduces (it still exploits); one that exits non-zero did not reproduce
# and is dropped; a proof the runner could not finish (a signal, an exec failure) is
# inconclusive and is not kept as reproduced (fail closed: only a demonstrated weakness goes
# on). The same call is used before the Builder (to keep only reproduced findings) and after it
# (to confirm the fix on a fresh copy); only the current candidate's code is tested, because the
# copy is made from it.

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# The environment variable each proof reads the started application's base URL from.
APP_URL_ENV = "HASKAP_APP_URL"
# How long one proof may run.
PROOF_SECONDS = 60
# How much of a proof's output a result keeps.
OUTPUT_CHARS = 8000


# One finding a testing agent returned: its weakness class, where it is (an endpoint or file),
# the impact in words, and the proof script that demonstrates it.
@dataclass(frozen=True)
class Finding:
    id: str
    weakness: str
    where: str
    impact: str
    proof: str


# One finding's re-run outcome: "reproduced" (the proof still exploits), "not_reproduced" (it
# did not, so the finding is dropped) or "inconclusive" (the runner could not finish).
@dataclass
class ProofResult:
    finding: Finding
    outcome: str
    exit_code: int | None = None
    detail: str = ""
    output: str = ""

    # True when the finding still exploits the fresh copy.
    @property
    def reproduced(self) -> bool:
        return self.outcome == "reproduced"


# What a re-run of a set of findings found.
@dataclass
class Rerun:
    address: str
    results: list[ProofResult] = field(default_factory=list)

    # The findings whose proof still exploits (these go on, to the Builder or to Approve).
    @property
    def reproduced(self) -> list[ProofResult]:
        return [r for r in self.results if r.outcome == "reproduced"]

    # The findings whose proof did not exploit (shown and dropped).
    @property
    def dropped(self) -> list[ProofResult]:
        return [r for r in self.results if r.outcome == "not_reproduced"]

    # The findings whose proof could not be run to a verdict.
    @property
    def inconclusive(self) -> list[ProofResult]:
        return [r for r in self.results if r.outcome == "inconclusive"]

    # A plain record of the re-run for the run's facts and the person.
    def summary(self) -> dict:
        return {"address": self.address,
                "reproduced": [_entry(r) for r in self.reproduced],
                "dropped": [_entry(r) for r in self.dropped],
                "inconclusive": [_entry(r) for r in self.inconclusive]}


# Returns: One finding's record for a summary.
def _entry(r: ProofResult) -> dict:
    return {"id": r.finding.id, "weakness": r.finding.weakness, "where": r.finding.where,
            "impact": r.finding.impact, "outcome": r.outcome, "detail": r.detail}


# Returns: The findings parsed from an agent's structured answer (a list of objects, or an
#   object with a "findings" list). A finding needs a non-empty proof; items without one are
#   skipped. Ids are filled in order when absent.
def findings_from(data) -> list[Finding]:
    items = data.get("findings") if isinstance(data, dict) else data
    out: list[Finding] = []
    for i, it in enumerate(items if isinstance(items, list) else []):
        if not isinstance(it, dict):
            continue
        proof = str(it.get("proof") or "")
        if not proof.strip():
            continue
        out.append(Finding(id=str(it.get("id") or f"f{i + 1}"),
                           weakness=str(it.get("weakness") or it.get("class") or ""),
                           where=str(it.get("where") or it.get("endpoint") or it.get("file") or ""),
                           impact=str(it.get("impact") or ""), proof=proof))
    return out


# Runs every finding's proof against ONE fresh sealed copy of the application and classifies
# each.
# Inputs: app_dir, artifacts, launch and python are as browser.SealedTarget / open_session;
#   findings are the structured findings to re-run.
# Returns: A Rerun. With no findings, a Rerun with no results (no copy is started).
# Errors: sealed_net.SealedNetUnavailable when the sealed namespace cannot be made, and
#   browser.BrowserError when the application does not start: the caller refuses the step.
# Side effects: Starts and tears down one sealed application copy; writes each proof to a
#   throwaway file in a private temporary directory, removed with it.
def rerun(app_dir: Path, artifacts: Path, launch: dict, findings: list[Finding], *,
          python=None, seconds: int = 300, start_seconds: int | None = None,
          local: bool = False) -> Rerun:
    from harness.specialists import browser

    if not findings:
        return Rerun(address="")
    # Inside a run's sandbox a process cannot make a namespace, so the sealed copy is started
    # on the supervisor side through the run's broker; it runs this same rerun there. local is
    # set when the broker runs it (it is already the supervisor side): it must start the sealed
    # copy here, never open another broker connection, which would recurse through the broker
    # without bound and exhaust the host with one thread per connection.
    socket_path = None if local else browser.broker_socket()
    if socket_path:
        out = browser.sealed_proofs(
            socket_path, app_dir, artifacts, launch,
            [{"id": f.id, "weakness": f.weakness, "where": f.where, "impact": f.impact,
              "proof": f.proof} for f in findings],
            seconds=seconds, start_seconds=start_seconds)
        return Rerun(address=str(out.get("address") or ""), results=[
            ProofResult(Finding(id=str(d.get("id") or ""), weakness=str(d.get("weakness") or ""),
                                where=str(d.get("where") or ""), impact=str(d.get("impact") or ""),
                                proof=str(d.get("proof") or "")),
                        outcome=str(d.get("outcome") or "inconclusive"),
                        detail=str(d.get("detail") or ""))
            for d in out.get("results") or []])
    target = browser.SealedTarget(app_dir, artifacts, launch, python=python, seconds=seconds,
                                  start_seconds=start_seconds)
    address = target.address
    try:
        work = Path(tempfile.mkdtemp(prefix="haskap-proofs-"))
        try:
            results = [_run_one(target, f, work) for f in findings]
        finally:
            import shutil

            shutil.rmtree(work, ignore_errors=True)
    finally:
        target.close()
    return Rerun(address=address, results=results)


# Runs one proof against the started copy, confined (app-scoped) and joined to the sealed
# namespace, and classifies the outcome.
def _run_one(target, finding: Finding, work: Path) -> ProofResult:
    from harness.runtime import confine

    if not target.address:
        return ProofResult(finding, "inconclusive", detail="the application did not start")
    d = work / finding.id
    d.mkdir(parents=True, exist_ok=True)
    proof = d / "proof.py"
    proof.write_text(finding.proof)
    base = f"http://{target.address}"
    from harness.runtime.run_env import subprocess_env

    argv = target.net.join(confine.command(
        [sys.executable, "-I", str(proof)], writable=[d], net=confine.APP,
        app=[target.address]))
    # Credentials stripped; the proof's confined process keeps only PASSED_ENV, so the base URL
    # (HASKAP_APP_URL, in PASSED_ENV) is the only address it learns.
    try:
        proc = subprocess.run(
            argv, env=subprocess_env(base={"PATH": os.environ.get("PATH", ""), "HOME": str(d),
                                           APP_URL_ENV: base}),
            cwd=d, capture_output=True, text=True, timeout=PROOF_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        return ProofResult(finding, "inconclusive", detail="the proof did not finish in time")
    except OSError as exc:
        return ProofResult(finding, "inconclusive", detail=f"the proof could not run: {exc}")
    out = ((proc.stdout or "") + (proc.stderr or ""))[:OUTPUT_CHARS]
    if proc.returncode == 0:
        return ProofResult(finding, "reproduced", exit_code=0,
                           detail="the proof still exploits the started copy", output=out)
    if proc.returncode < 0:
        return ProofResult(finding, "inconclusive", exit_code=proc.returncode,
                           detail=f"the proof was killed by signal {-proc.returncode}", output=out)
    return ProofResult(finding, "not_reproduced", exit_code=proc.returncode,
                       detail="the proof no longer exploits the started copy", output=out)
