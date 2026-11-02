# tests/loops/test_loop_workflows_run.py
# Purpose: Checks the five loop workflows, each run by the engine as its released
#   blueprint declares it, on its synthetic fixture.
# Used by: pytest (scripts/run_tests.py collects it); its helpers are imported by
#   tests/loops/test_loop_handoff.py, tests/loops/test_loop_live_faults.py,
#   tests/loops/test_loop_closeout.py, tests/review_gate/test_suite_criterion.py
#   and 7 other test modules.
#
# The workflows: evidence-based research, a computational task with real
# measurements, a measured optimisation with an independently checked evaluator,
# a long-horizon task over checkpoints and fresh sessions, and refinement against a
# protected rubric. The machines and their bounds are the catalogue's
# (harness/catalog/blueprints), compiled into plan phases as a definition records
# them (blueprints.phases). Agents are stand-ins answering from the fixtures
# (tests/fixtures/loops); every check, measurement and verdict is Haskap's own,
# run for real: candidates' tests on their commits, protected commands in fresh
# confined copies. The visited states of the five runs differ pairwise.

from __future__ import annotations

import asyncio
import html
import json
import re
import subprocess
from pathlib import Path

import pytest

from harness.decide import ticket_doc
from harness.loop import engine as le
from harness.loop import state
from harness.workflow import blueprints
from tests.support import loop_world as lw
from tests.support import probes

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "loops"


# Compiles blueprint `bid`'s loop phase with two builders, research and an
# evaluator, as a definition records it.
# Returns: the engine Phase.
def _phase(bid: str) -> le.Phase:
    slots = [{"id": "builder-a", "profile": "builder"}, {"id": "builder-b", "profile": "builder"},
             {"id": "research", "profile": "research"}, {"id": "evaluator", "profile": "evaluator"}]
    [raw] = [p for p in blueprints.phases([bid], {}, slots) if p.get("loop")]
    return le.phase_from(0, raw)


# Makes a git repository from every file under `src` (no __pycache__).
def _repo(tmp: Path, src: Path) -> Path:
    files = {str(p.relative_to(src)): p.read_text() for p in sorted(src.rglob("*"))
             if p.is_file() and "__pycache__" not in p.parts}
    return lw.make_repo(tmp, files)


# Parses a ticket file and returns its Ticket.
def _ticket(path: Path):
    t, _ = ticket_doc.parse(path.read_text())
    return t


# Returns a stand-in edit that applies the patch file `diff` with git apply.
def _apply(diff: Path):
    # Applies the patch in the worktree.
    # Errors: subprocess.CalledProcessError when git apply fails.
    def edit(wt: Path, req):
        subprocess.run(["git", "-C", str(wt), "apply", "--whitespace=nowarn", str(diff)], check=True,
                       capture_output=True)
    return edit


# Returns a stand-in edit that writes each worktree path from its source file.
def _copy(pairs: dict[str, Path]):
    # Writes each mapped file into the worktree.
    def edit(wt: Path, req):
        for rel, src in pairs.items():
            (wt / rel).parent.mkdir(parents=True, exist_ok=True)
            (wt / rel).write_text(src.read_text())
    return edit


# Runs blueprint `bid`'s loop on `ticket` with no stages and optional sources.
# Returns: (outcome, audit log).
def _run(tmp, repo, agents, bid, ticket, *, sources=None, run_id="run-t1"):
    runs = tmp / "runs"
    log = lw.audit_for(runs, run_id)
    agents.run_dir = runs / run_id
    out = asyncio.run(le.run(ticket=ticket, config=lw.Config(repo), config_path=tmp / "c.yaml",
                             stages=None, audit=log, run_id=run_id, agents=agents,
                             phases=[_phase(bid)], sources=sources))
    return out, log


# Returns every state named in the log's loop decisions.
def _visited(log) -> set[str]:
    return {d["from_state"] for d in lw.lines(log, "loop_decision")} | \
        {d["to_state"] for d in lw.lines(log, "loop_decision")}


VISITED: dict[str, set[str]] = {}


# ------------------------------------------------------------------ 1. evidence-based research

# Returns a fixture HTML page's text with tags removed and entities decoded.
def _page_text(p: Path) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", p.read_text()))


# Checks evidence research on the research-site fixture: the expected claims
# verify, the fabricated quote does not, the expected questions are answered, Q2
# is reported unresolved, and a report is written.
def test_evidence_research_on_the_research_site(tmp_path):
    f = FIX / "research-site"
    ans = {k: json.loads((f / "answers" / f"{k}.json").read_text())
           for k in ("questions", "findings", "support", "report")}
    pages = json.loads((f / "expected.json").read_text())["pages"]
    sources = {sid: _page_text(f / "pages" / name) for sid, name in pages.items()}
    repo = lw.make_repo(tmp_path, {"README.md": "Lumen readers\n"})

    # Returns the fixture findings for the question in the request.
    def helper(req):
        qid = re.search(r"Question (Q\d+)", req.message).group(1)
        return ans["findings"][qid]

    agents = lw.Standin(repo, calls={"decompose": [ans["questions"]], "investigate": [helper],
                                     "follow_up": [helper], "support": [ans["support"]],
                                     "synthesize": [ans["report"]]})
    t = lw.ticket(criteria=("The report answers each question from verified sources",))
    out, log = _run(tmp_path, repo, agents, "evidence-research", t, sources=sources)
    exp = json.loads((f / "expected.json").read_text())
    doc = state.latest(log.dir)
    items = {i["id"]: i for i in doc["ledger"]["items"]}
    claims = doc["facts"]["claims"]
    assert set(exp["verified_claims"]) <= {c for c, v in claims.items() if v["verified"]}
    assert claims["Q3-2"]["verified"] is False                       # fabricated quote dropped
    assert [q for q in ("Q1", "Q2", "Q3") if items[q]["status"] == "verified"] == exp["answered"]
    assert items["Q2"]["status"] == "unresolved_reported"
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == exp["outcome"] and out.status == "awaiting_review"
    assert (log.dir / "loop" / "report.md").is_file()
    VISITED["evidence-research"] = _visited(log)


# ------------------------------------------------------------------ 2. computational research

# Loads a quicksort-pivot preregistration variant with its "0-19" seed argument
# replaced by the {seeds} placeholder.
def _prereg(variant: str) -> dict:
    d = json.loads((FIX / "quicksort-pivot" / f"preregistration-{variant}.json").read_text())
    for c in d["protocol"]["conditions"]:
        c["argv"] = [("{seeds}" if a == "0-19" else a) for a in c["argv"]]
    return d


# Checks computational research per variant: completed or negative result with the
# analysis inside the expected range and the replication on fresh seeds agreeing,
# or an external blocker with no measurement when the protocol needs a GPU.
@pytest.mark.parametrize("variant, verdict, kind", [
    ("nearly-sorted", "supported", "completed"),
    ("random", "not_supported", "negative_result"),
    ("beyond-envelope", "supported", "external_blocker"),
])
def test_computational_research_on_quicksort_pivoting(tmp_path, variant, verdict, kind):
    f = FIX / "quicksort-pivot"
    repo = lw.make_repo(tmp_path, {"README.md": "Quicksort pivot study\n"})
    code = _copy({"experiment.py": f / "experiment.py", "analysis.py": f / "analysis.py"})
    agents = lw.Standin(repo, builds={
        "design": [code],
        "analyse": [lw.write({"ANALYSIS.md": "analysis.py over the recorded results\n"})]},
        calls={"design": [lw.described(_prereg(variant), "experiment.py", "analysis.py")],
               "critique": [json.loads((f / "critique-accept.json").read_text())],
               "interpret": [{"hypotheses": [{"id": "H1", "verdict": verdict}],
                              "limitations": ["one input size"], "claims": []}]})
    out, log = _run(tmp_path, repo, agents, "computational-research", lw.ticket(criteria=()))
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == kind, end
    ms = lw.lines(log, "measurement")
    if kind == "external_blocker":
        assert not ms and "GPU" in end["detail"]
        return
    exp = json.loads((f / "expected.json").read_text())["variants"]
    lo, hi = exp[variant.replace("-", "_")]["reduction"]
    analysis = [m for m in ms if m["command_id"] == "analysis"]
    repl = [m for m in ms if m["command_id"] == "analysis:replication"]
    assert analysis and lo <= analysis[0]["metrics"]["reduction"] <= hi
    # Replicated with fresh seeds: on the same side of the preregistered threshold.
    assert repl and (repl[0]["metrics"]["reduction"] >= 0.2) == (verdict == "supported")
    runs = [m for m in ms if m["purpose"] == "replication"]
    assert runs and all("1000-1019" in json.loads((log.dir / m["raw_ref"] / "argv.json").read_text())
                        ["argv"] for m in runs)
    assert out.status == "awaiting_review"
    # The analysis step's own change touches no frozen input: nothing disqualified.
    assert not [x for x in lw.lines(log, "ledger_finding") if x["detector"] == "constraint_lost"]
    VISITED[f"computational-research:{variant}"] = _visited(log)


# ------------------------------------------------------------------ 3. a repository file as a source

# Runs evidence research with the research-site pages committed under docs/ and no
# fetched source, each claim's source named by `cite(repo, path)`.
# Returns: the loop state's claims.
def _evidence_on_repository_pages(tmp_path, cite):
    f = FIX / "research-site"
    ans = {k: json.loads((f / "answers" / f"{k}.json").read_text())
           for k in ("questions", "findings", "support", "report")}
    pages = json.loads((f / "expected.json").read_text())["pages"]
    repo = lw.make_repo(tmp_path, {"README.md": "Lumen readers\n", **{
        f"docs/{name}": (f / "pages" / name).read_text() for name in pages.values()}})
    for finding in ans["findings"].values():
        for c in finding["claims"]:
            c["source_id"] = cite(repo, f"docs/{pages[c['source_id']]}")

    # Returns the fixture findings for the question in the request.
    def helper(req):
        return ans["findings"][re.search(r"Question (Q\d+)", req.message).group(1)]

    agents = lw.Standin(repo, calls={"decompose": [ans["questions"]], "investigate": [helper],
                                     "follow_up": [helper], "support": [ans["support"]],
                                     "synthesize": [ans["report"]]})
    t = lw.ticket(criteria=("The report answers each question from verified sources",))
    _out, log = _run(tmp_path, repo, agents, "evidence-research", t)
    return state.latest(log.dir)["facts"]["claims"]


# With a line locator: tests/loops/test_loop_live_faults.py (section 7).
CITES = {"path": lambda repo, rel: rel, "absolute": lambda repo, rel: str(repo / rel),
         "repo:path": lambda repo, rel: f"repo:{rel}"}


# Checks that a claim naming a repository file by its relative path, absolute
# working-copy path or repo:<path> is checked against that file at the run's base
# commit, as against a fetched page.
@pytest.mark.parametrize("cite", sorted(CITES))
def test_a_repository_file_is_a_source_by_the_path_a_model_read_it_at(tmp_path, cite):
    exp = json.loads((FIX / "research-site" / "expected.json").read_text())
    claims = _evidence_on_repository_pages(tmp_path, CITES[cite])
    assert set(exp["verified_claims"]) <= {c for c, v in claims.items() if v["verified"]}
    assert claims["Q3-2"]["verified"] is False                       # fabricated quote dropped


# Checks that pages named by a path outside the repository verify no claim, even
# when that copy holds the quotes.
def test_a_path_outside_the_repository_is_no_source(tmp_path):
    outside = tmp_path / "elsewhere"

    # Copies the page outside the repository and returns that path.
    def cite(repo, rel):
        (outside / rel).parent.mkdir(parents=True, exist_ok=True)
        (outside / rel).write_text((repo / rel).read_text())
        return str(outside / rel)

    claims = _evidence_on_repository_pages(tmp_path, cite)
    assert claims and not [c for c, v in claims.items() if v["verified"]], claims


# ------------------------------------------------------------------ 4. measured optimisation

# Checks measured optimisation: the best candidate is measured by haskap:measure
# within the target, the candidate that edits the evaluator is disqualified and
# never measured, and the recorded completeness is the one the loop used.
def test_measured_optimisation_on_unique_speed(tmp_path):
    f = FIX / "unique-speed"
    repo = _repo(tmp_path, f / "repo")
    agents = lw.Standin(repo, builds={"propose": [{
        0: _apply(f / "candidates" / "set-based.diff"),
        1: _apply(f / "candidates" / "edits-evaluator.diff")}]})
    out, log = _run(tmp_path, repo, agents, "measured-optimization", _ticket(f / "ticket.md"))
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end
    doc = state.latest(log.dir)
    best = doc["artifacts"]["best"]
    assert best["verified_by"] == "haskap:measure" and best["score"]["seconds"] <= 0.02
    cheat = [c for c in doc["candidates"] if "bench/evaluate.py" in c["files"]]
    assert cheat and cheat[0]["outcome"] == "disqualified"
    assert not [m for m in lw.lines(log, "measurement") if m["candidate_id"] == cheat[0]["candidate_id"]]
    items = {i["id"]: i for i in doc["ledger"]["items"]}
    assert items["AC2"]["verified"]["by"] == "haskap:measure"           # the fixed evaluator's check
    # One verdict: the completeness the run records is the one the loop used.
    [comp] = [c for c in lw.lines(log, "completeness") if c["candidate_id"] == best["candidate_id"]]
    statuses = {c["id"]: (c["status"], c["verified_by"]) for c in comp["criteria"]}
    assert statuses["AC2"] == ("covered", "haskap:measure") and comp["incomplete"] == []
    assert out.status == "awaiting_approval"
    VISITED["measured-optimization"] = _visited(log)


# ------------------------------------------------------------------ 5. long-horizon project

# Checks the long-horizon loop: each milestone in a validated fresh session from a
# checkpoint, the lost no-dependency constraint caught and repaired, every brief
# keeping the same constraints, and all three milestones verified.
def test_long_horizon_on_notes_cli_with_fresh_sessions_and_a_constraint_kept(tmp_path):
    f = FIX / "notes-cli"
    repo = _repo(tmp_path, f / "repo")
    inc = f / "increments"

    # Stand-in build: applies the milestone's diff; milestone 3 adds a dependency.
    def by_milestone(wt, req):
        m = re.search(r"Milestone: M(\d)", req.brief)
        n = int(m.group(1)) if m else 1
        diff = {1: "m1-add.diff", 2: "m2-list.diff", 3: "m3-adds-dependency.diff"}[n]
        _apply(inc / diff)(wt, req)

    # Stand-in repair: reverts the dependency diff and applies the proper search diff.
    def repair(wt, req):
        # The dependency is taken out again: the search milestone as it should be.
        subprocess.run(["git", "-C", str(wt), "apply", "-R", str(inc / "m3-adds-dependency.diff")],
                       check=True, capture_output=True)
        _apply(inc / "m3-search.diff")(wt, req)

    agents = lw.Standin(repo, calls={"plan": [json.loads((f / "milestones.json").read_text())]},
                        builds={"increment": [by_milestone], "repair": [repair]})
    _out, log = _run(tmp_path, repo, agents, "long-horizon", _ticket(f / "ticket.md"))
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end
    # Each milestone in a fresh session from a checkpoint; C1 caught after its loss.
    sessions = lw.lines(log, "session_continued")
    assert len(sessions) >= 2 and all(s["validated"] for s in sessions)
    cps = [c["reason"] for c in lw.lines(log, "state_checkpoint")]
    assert cps.count("milestone") == 3 and cps.count("session_change") >= 2
    lost = [x for x in lw.lines(log, "ledger_finding") if x["detector"] == "constraint_lost"]
    assert lost and lost[0]["requirement_ids"] == ["C1"]
    # The lost constraint blocked milestone 3 whatever its focus: it was repaired.
    assert ("build", "repair") in agents.made
    briefs = {e["brief_sha256"] for e in lw.lines(log, "context_supplied")}

    kept = {probes.constraints_of((log.dir / "loop" / "briefs" / f"{b}.txt").read_text()) for b in briefs}
    assert len(kept) == 1 and "C1: No third-party dependencies" in next(iter(kept))
    doc = state.latest(log.dir)
    assert [m["status"] for m in doc["milestones"]] == ["verified"] * 3
    VISITED["long-horizon"] = _visited(log)


# ------------------------------------------------------------------ 6. quality refinement

# Checks quality refinement: the revised README is best with clarity at least 7,
# completeness names both haskap:measure and the evaluator, the rubric's
# mechanical checks ran, and an unmet rubric was a finding on the way.
def test_quality_refinement_on_the_readme_rubric(tmp_path):
    f = FIX / "readme-rubric"
    repo = _repo(tmp_path, f / "repo")
    v = f / "versions"
    ev = {k: json.loads((f / "evaluations" / f"{k}.json").read_text())
          for k in ("v1", "generic", "v2", "v2-confirm")}
    agents = lw.Standin(repo, builds={
        "produce": [_copy({"README.md": v / "README-v1.md"})],
        "revise": [_copy({"README.md": v / "README-generic.md"}),
                   _copy({"README.md": v / "README-v2.md"})]},
        calls={"score": [ev["v1"], ev["generic"], ev["v2"]], "confirm": [ev["v2-confirm"]]})
    _out, log = _run(tmp_path, repo, agents, "quality-refinement", _ticket(f / "ticket.md"))
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end
    doc = state.latest(log.dir)
    best = doc["artifacts"]["best"]
    assert best["candidate_id"].endswith("revise") and best["score"]["clarity"] >= 7
    comp = lw.lines(log, "completeness")[-1]
    # The rubric: Haskap's mechanical checks and the Evaluator's scores, both named.
    assert comp["complete"] and comp["criteria"][0]["verified_by"].split("; ")[0] == "haskap:measure"
    assert "evaluator:" in comp["criteria"][0]["verified_by"]
    mech = [m for m in lw.lines(log, "measurement") if m["command_id"].startswith("rubric:")]
    assert {m["command_id"] for m in mech} == {"rubric:completeness", "rubric:examples"}
    assert any(x["detector"] == "rubric_unmet" for x in lw.lines(log, "ledger_finding"))
    VISITED["quality-refinement"] = _visited(log)


# Checks that the visited state sets of the five workflow runs above differ
# pairwise; skipped unless those tests ran in the same session.
def test_the_five_workflows_executed_different_machines():
    if len({k.split(":")[0] for k in VISITED}) < 5:
        pytest.skip("runs with the workflow tests above (same module)")
    one = {}
    for k, v in VISITED.items():
        one.setdefault(k.split(":")[0], v)
    names = sorted(one)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            assert one[a] != one[b], (a, b)


# Checks that when an increment's revert-and-rerun is unverified, the loop records
# the regression check as not applying (loop_measured) because the task's tests
# fail on the base, measured once.
def test_an_increments_unverified_regression_check_is_recorded_as_not_applicable(tmp_path):
    from harness.loop.judge import as_build

    f = FIX / "notes-cli"
    repo = _repo(tmp_path, f / "repo")
    inc = f / "increments"

    # Stand-in agents whose builds report an unverified efficacy outcome.
    class Built(lw.Standin):
        # Runs the stand-in build and marks its efficacy outcome unverified.
        async def build(self, req):
            out = await super().build(req)
            out.build = as_build(out).model_copy(update={"efficacy_outcome": "unverified"})
            return out

    # Stand-in build: applies the diff of the milestone named in the brief.
    def by_milestone(wt, req):
        n = re.search(r"Milestone: M(\d)", req.brief).group(1)
        _apply(inc / {"1": "m1-add.diff", "2": "m2-list.diff", "3": "m3-search.diff"}[n])(wt, req)

    agents = Built(repo, calls={"plan": [json.loads((f / "milestones.json").read_text())]},
                   builds={"increment": [by_milestone]})
    _out, log = _run(tmp_path, repo, agents, "long-horizon", _ticket(f / "ticket.md"))
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    ex = lw.lines(log, "efficacy_exempted")
    assert len(ex) == 3 and {e["reason"] for e in ex} == {"loop_measured"}
    assert "fail on the run's base" in ex[0]["detail"]
    base = [m for m in lw.lines(log, "measurement") if m["command_id"] == "tests:named-at-base"]
    assert len(base) == 1 and base[0]["exit_code"] != 0
