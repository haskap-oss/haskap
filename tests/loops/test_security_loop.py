# tests/loops/test_security_loop.py
# Purpose: The Security testing workflow runs end to end on the loop engine, with Haskap's proofs
#   re-run on real sealed copies of the application: the Attackers' proofs reproduce on the
#   started copy, a non-reproducing finding is dropped, the proven ones go to the Builder as
#   failing tests, the Builder's fix (SAFE mode) clears them on a fresh copy, and the run reaches
#   approval. A run with no launch information is refused.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The agents are SIMULATED stand-ins (tests.support.loop_world) that return the findings and
# commit the fix; the proofs re-run, the sealed copies and the machine are Haskap's own and real.
# No model runs and nothing leaves the computer: the started copy is the tiny weak application in
# tests.support.vulnerable_app, in a sealed network namespace.

from __future__ import annotations

import json

from harness.loop import state
from harness.workflow import builtin_workflows, custom_workflows
from tests.loops.test_composed_steps import _passing_judge, _run, _said
from tests.security.test_sealed_net import needs_seal
from tests.security.test_terminal_net import needs_sandbox
from tests.support import loop_world as lw
from tests.support import vulnerable_app as va


# The real Security testing steps, compiled from the built-in workflow.
def _steps() -> list[dict]:
    body, problems = custom_workflows.parse(builtin_workflows.get("security-testing")["body"])
    assert body is not None, problems
    return custom_workflows.compile_steps(body)


# The weak application's files for a base repo.
def _weak_files() -> dict[str, str]:
    return {"serve.py": va.SERVE.format(mode="weak"), "public/index.html": "<h1>app</h1>",
            "secret.txt": va.SECRET, "Procfile": "web: python3 serve.py\n"}


# A security-findings answer: one finding carrying one proof.
def _finding(sid: str, weakness: str, where: str, proof: str) -> dict:
    return _said("found " + weakness, {"kind": "security-findings", "text": json.dumps(
        {"findings": [{"id": sid, "weakness": weakness, "where": where,
                       "impact": "demonstrated against the started copy", "proof": proof}]})})


# The whole workflow: the Attackers return proofs (two real, one fake, one nothing), Haskap's
# find re-run keeps the two real ones and drops the fake, the Builder commits the fix, Haskap's
# verify re-run clears it on a fresh copy, and the run completes at approval.
@needs_sandbox
@needs_seal
def test_security_testing_runs_end_to_end_on_real_sealed_copies(tmp_path):
    repo = lw.make_repo(tmp_path, _weak_files())
    agents = lw.Standin(
        repo,
        calls={"s1": [_finding("inj", "injection", "/user", va.PROOF_INJECTION)],
               "s2": [_finding("fake", "injection", "/user", va.PROOF_FAKE)],
               "s3": [_finding("trav", "path traversal", "/file", va.PROOF_TRAVERSAL)],
               "s4": [_said("nothing found", {"kind": "security-findings",
                                              "text": json.dumps({"findings": []})})],
               "s5": [lw.described(_said("fixed the proven weaknesses",
                                         {"kind": "files", "path": "serve.py"}), "serve.py")]},
        builds={"s5": [lw.write({"serve.py": va.SERVE.format(mode="safe")})]})
    _out, log = _run(tmp_path, repo, agents, _steps(), run_id="run-sec1",
                     ticket=lw.ticket(files=("serve.py",)), judge=_passing_judge)
    doc = state.latest(log.dir)
    # The run completed at approval.
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end.get("detail")
    progress = (doc.get("facts") or {}).get("progress") or []
    # The find re-run reproduced the two real findings and dropped the fake.
    find = [p for p in progress if "proofs re-run (find)" in p]
    assert find and "2 reproduced" in find[0] and "1 dropped" in find[0], progress
    # The Builder ran (the fix) and the verify re-run cleared it.
    assert ("build", "s5") in agents.made
    verify = [p for p in progress if "proofs re-run (verify)" in p]
    assert verify and "0 reproduced" in verify[-1], progress
    # The facts record the proven findings and the cleared candidate.
    f = doc.get("facts") or {}
    assert (f.get("proofs") or {}).get("cleared") is True
    assert {x["id"] for x in f.get("proofs_proven") or ()} == {"s1-inj", "s3-trav"}


# A still-exploiting fix sends the work back to the Builder within its rounds (the mutation "the
# fix does nothing" is caught): the first fix keeps the weakness, so the verify re-run sends it
# back; the second fix (SAFE) clears it.
@needs_sandbox
@needs_seal
def test_a_fix_that_does_not_work_sends_the_builder_back(tmp_path):
    repo = lw.make_repo(tmp_path, _weak_files())
    agents = lw.Standin(
        repo,
        calls={"s1": [_finding("trav", "path traversal", "/file", va.PROOF_TRAVERSAL)],
               "s2": [_said("none", {"kind": "security-findings", "text": '{"findings": []}'})],
               "s3": [_said("none", {"kind": "security-findings", "text": '{"findings": []}'})],
               "s4": [_said("none", {"kind": "security-findings", "text": '{"findings": []}'})],
               "s5": [lw.described(_said("attempt", {"kind": "files", "path": "serve.py"}),
                                   "serve.py")]},
        # First fix leaves it weak (does nothing), second fix applies SAFE.
        builds={"s5": [lw.write({"serve.py": va.SERVE.format(mode="weak")}),
                       lw.write({"serve.py": va.SERVE.format(mode="safe")})]})
    _out, log = _run(tmp_path, repo, agents, _steps(), run_id="run-sec2",
                     ticket=lw.ticket(files=("serve.py",)), judge=_passing_judge)
    builds = [r for r in agents.seen if r.__class__.__name__ == "BuildRequest"]
    assert len(builds) == 2, "the still-exploiting fix did not send the Builder back"
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end.get("detail")


# Without launch information the run is refused with a plain sentence, not run without an app.
@needs_sandbox
@needs_seal
def test_refused_without_launch_information(tmp_path):
    # A repo with no Procfile or other native launch declaration.
    repo = lw.make_repo(tmp_path, {"serve.py": va.SERVE.format(mode="weak"),
                                   "secret.txt": va.SECRET})
    agents = lw.Standin(
        repo,
        calls={s: [_said("none", {"kind": "security-findings", "text": '{"findings": []}'})]
               for s in ("s1", "s2", "s3", "s4")})
    _out, log = _run(tmp_path, repo, agents, _steps(), run_id="run-sec3",
                     ticket=lw.ticket(files=("serve.py",)), judge=_passing_judge)
    blockers = state.latest(log.dir).get("blockers") or []
    assert any("how this application starts" in str(b.get("detail", "")) for b in blockers), blockers
