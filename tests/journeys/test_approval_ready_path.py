# tests/journeys/test_approval_ready_path.py
# Purpose: Runs the approval-ready path end to end on local stand-ins
#   (tests/support/approval_path.py) and checks its records, pages and resume.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Simulated end to end: the models and the package index are scripted stand-ins;
# the runs, sandbox, proxy, pinned Claude Code, Chrome, checks, records and pages
# are the product. One composed run (Research and preparation, then Long-horizon
# project, then Quality refinement) is checked for: the Task Planner turn that
# requires search and the researcher's cited WebSearch; the plan and the
# candidate handed on, the candidate adopted and not rebuilt; the final checks
# bound to the final candidate, with a gate that fails only on human approval;
# records, Review data, Graph, Approve tab and approval box in agreement; the
# request limit and each role's terminal network. A second run is killed as the
# hand-off is recorded and resumed from the run page. A third run with a lower
# request limit pauses before sending.

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support.glm_coding_fixture import needs_claude
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.browser, pytest.mark.toolchain, needs_claude(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("approval-ready-path")

# What the path asks, by role, as Haskap counts it (each request the egress
# proxy forwarded, and each plan turn's reported requests, a Claude Code
# WebSearch's own request among them): fixed by the scripted answers. The
# planner's turn is its own process, counted apart.
PATH_REQUESTS = {"rnd_compare": 3, "builder": 7, "documentation": 6, "evaluator": 3,
                 "browser_acceptance": 6, "security_reviewer": 2, "architecture_reviewer": 2,
                 "dependency_check": 1}
# Before the hand-off to Quality refinement: the research, the milestone plan,
# two increments and their documentation.
UPSTREAM = {"rnd_compare": 3, "builder": 5, "documentation": 4}


# Reads a run's audit.jsonl.
# Returns: All event rows, or only those whose "event" is name.
def _events(run_dir: Path, name: str | None = None) -> list[dict]:
    rows = [json.loads(x) for x in (Path(run_dir) / "audit.jsonl").read_text().splitlines()
            if x.strip()]
    return [r for r in rows if name is None or r.get("event") == name]


# Runs git in cwd and returns its stripped stdout.
# Errors: subprocess.CalledProcessError when git fails.
def _git(cwd, *args) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# Skips the test when bubblewrap, Chrome or Playwright is missing, or fails it when
# HASKAP_BROWSER_TESTS=required (tests/planning/test_specialists.py's check).
def _need_browser():
    from tests.planning.test_specialists import _need_browser as need

    need()


# Module-scoped fixture: one complete approval-ready run.
# Returns: The approval_path.ready() result dict (world, run_dir, session, definition,
#   and the stand-ins' counters); closed after the module.
@pytest.fixture(scope="module")
def ready(tmp_path_factory):
    from tests.support import approval_path as ap

    _need_browser()
    out = ap.ready(tmp_path_factory.mktemp("ready") / "w")
    yield out
    ap.close(out)


# Module-scoped fixture: a run killed after the hand-off to Quality refinement and
# resumed from the run page.
# Returns: The approval_path.kill_after_handoff() result dict; closed after the module.
@pytest.fixture(scope="module")
def resumed(tmp_path_factory):
    from tests.support import approval_path as ap

    _need_browser()
    out = ap.kill_after_handoff(tmp_path_factory.mktemp("resumed") / "w")
    yield out
    ap.close(out)


# ------------------------------------------------------------------ the path


# The planner's setup requires search for the research role, the researcher used Claude
# Code's own WebSearch once, and its citation reached the milestone plan.
def test_the_planner_requires_search_and_the_researcher_searches_and_cites(ready, monkeypatch):
    from harness.research import evidence
    from harness.research import search_policy as sp
    from tests.support import approval_path as ap

    w, run_dir = ready["world"], ready["run_dir"]
    w.apply_env(monkeypatch)
    # The Task Planner's turn: the task and a setup that requires search.
    rec = ready["session"].recommendation
    assert rec["search_required"] is True and rec["stack"] == ap.STACK, rec
    assert rec["search"]["use"] is True and rec["search"]["members"] == ["research"]
    assert [r["role"] for r in w.script.log[:ready["planner_requests"]]] == ["spec"]
    params = ready["definition"]["parameters"]
    assert params["search_required"] is True and params["stack"] == ap.STACK
    assert params["search_policy"]["required"] is True
    assert params["search_policy"]["agents"]["research"]["search"] is True
    assert sp.for_run(ready["definition"]).allows("web_search", "research") is True
    # The researcher on the Claude subscription was offered Claude Code's own
    # search and used it once; the search and its citation are on the record.
    assert ready["research"].searches == 1
    assert ready["research"].offered and "WebSearch" in ready["research"].offered[0]
    rows = w.records(run_dir, "research.jsonl")
    [search] = [r for r in rows if r["kind"] == "search"]
    assert (search["role"], search["via"], search["connection"], search["query"],
            search["result_count"]) == ("rnd_compare", "own", "claude-code", ap.QUERY, 1)
    [cited] = evidence.searches(run_dir)
    assert ap.SOURCE in cited["citations"], cited
    [plan_call] = [e for e in _events(run_dir, "plan_call") if e["role"] == "rnd_compare"]
    assert plan_call["provider"] == "claude-code" and plan_call["outcome"] == "ok"
    # The plan, with its cited source, reached Long-horizon project's milestone plan.
    asked = [r for r in w.script.log if r["role"] == "builder" and "MilestonesOut" in r["text"]]
    assert asked and "THE PLAN FROM RESEARCH AND PREPARATION" in asked[0]["text"]
    assert ap.SOURCE in asked[0]["text"]


# Both loop hand-offs are recorded, and Quality refinement adopts the handed commit
# instead of building its first version again.
def test_the_plan_and_the_candidate_are_handed_on_and_the_candidate_adopted(ready):
    run_dir = ready["run_dir"]
    plan_h, cand_h = _events(run_dir, "loop_handoff")
    assert (plan_h["from_blueprint"], plan_h["to_blueprint"], plan_h["outcome"]) == (
        "prepare", "long-horizon", "handed")
    [approaches] = _events(run_dir, "approaches")
    assert plan_h["carried"]["approaches"] == [a["id"] for a in approaches["approaches"]]
    assert (cand_h["from_blueprint"], cand_h["to_blueprint"], cand_h["outcome"]) == (
        "long-horizon", "quality-refinement", "handed")
    ends = [(e["blueprint"], e["kind"], e["status"]) for e in _events(run_dir, "loop_outcome")]
    assert ends == [("long-horizon", "completed", "handed_on"),
                    ("quality-refinement", "completed", "awaiting_approval")]
    # Adopted: no build for the refinement's first version, which is the
    # handed commit; the revision is built on it.
    [taken] = _events(run_dir, "candidate_taken_up")
    assert ready["builds"].states == ["increment", "increment", "revise"]
    builds = {e["round"]: e for e in _events(run_dir, "build")}
    assert sorted(builds) == [1, 2, 3] and builds[3]["parent_ref"] == cand_h["commit"]
    assert taken["round"] == 2
    [dh] = _events(run_dir, "dependency_handoff")
    assert (dh["candidate_id"], dh["commit"], dh["hidden"]) == (
        cand_h["candidate_id"], cand_h["commit"], [])


# Reads the final candidate as the publisher reads it (what Approve would push).
# Returns: {"c": the publish candidate, "tree": the tree id of its commit}.
def _final(ready) -> dict:
    from harness.github import publish as pub

    w = ready["world"]
    c = pub.candidate_of(ready["run_dir"], pub.Locations.of(
        w.state.config, tickets_root=Path(w.state.tickets_root)))
    return {"c": c, "tree": _git(c.copy_path, "rev-parse", c.commit + "^{tree}")}


# The reviews, browser check, dependency check and gate all name the final commit, tree
# and round 3, and the approval evidence lists them.
def test_every_final_check_is_bound_to_the_final_candidate(ready, monkeypatch):
    ready["world"].apply_env(monkeypatch)
    run_dir = ready["run_dir"]
    f = _final(ready)
    c = f["c"]
    [gate] = _events(run_dir, "gate")
    assert c.commit and c.tree == f["tree"] and c.branch == gate["branch"]
    assert _git(c.copy_path, "rev-parse", gate["branch"]) == c.commit
    [cand_h] = [e for e in _events(run_dir, "loop_handoff") if e["to_blueprint"] ==
                "quality-refinement"]
    assert c.commit != cand_h["commit"]
    assert _git(c.copy_path, "rev-parse", c.commit + "^") == cand_h["commit"]
    # Both reviews examined exactly that commit and tree.
    scrubs = _events(run_dir, "scrub_verified")
    assert sorted(s["role"] for s in scrubs) == ["architecture_reviewer", "security_reviewer"]
    assert {(s["commit"], s["tree"], s["round"]) for s in scrubs} == {(c.commit, c.tree, 3)}
    verdicts = _events(run_dir, "verdict")
    assert {(v["role"], v["branch"], v["verdict"]) for v in verdicts} == {
        ("architecture_reviewer", gate["branch"], "pass"),
        ("security_reviewer", gate["branch"], "pass")}
    # The browser check ran on that revision; the dependency check on that branch.
    [b] = _events(run_dir, "specialist_checked")
    assert (b["role"], b["revision"], b["round"]) == ("browser_acceptance", c.commit, 3)
    [d] = _events(run_dir, "dependency_check")
    assert (d["branch"], d["round"], d["when"]) == (gate["branch"], 3, "gate")
    # The final verdict ran once, on the final candidate only.
    for ev in ("verdict", "gate", "app_launch", "dependency_check", "specialist_checked"):
        assert {e["round"] for e in _events(run_dir, ev)} == {3}, ev
    # Its approval evidence names them (the record Approve would write).
    ev = c.evidence
    assert (ev["gate_round"], ev["gate_branch"], ev["gate_failures"]) == (
        3, gate["branch"], ["human_approval"]), ev
    assert sorted((r["role"], r["verdict"], r["commit"], r["tree"]) for r in ev["reviews"]) == [
        ("architecture_reviewer", "pass", c.commit, c.tree),
        ("security_reviewer", "pass", c.commit, c.tree)], ev["reviews"]
    assert [(x["role"], x["outcome"], x["revision"]) for x in ev["checks"]] == [
        ("browser_acceptance", "passed", c.commit)], ev["checks"]


# The dependency check approves the added package with its note, the gate's dependency
# scan passes, and the Graph and Review data agree.
def test_the_dependency_check_is_satisfied_with_its_note(ready, monkeypatch):
    from harness.decide.checks import dependency_status as ds
    from harness.ui import reader, run_graph
    from tests.support import approval_path as ap
    from tests.support.standin import FULL

    ready["world"].apply_env(monkeypatch)
    run_dir = ready["run_dir"]
    [d] = _events(run_dir, "dependency_check")
    assert (d["changes"], d["outcome"], d["approved"], d["risk"]) == (
        [ap.PACKAGE], "approved", True, "low")
    assert d["specs"] == ["added tinypkg ==1.0 (requirements.txt)"]
    assert d["notes"] == [ap.NOTE] and d["findings"] == [] and d["unknown_packages"] == []
    assert ds.of_record(d) == ds.SATISFIED
    [gate] = _events(run_dir, "gate")
    [scan] = [f for f in gate["findings"] if f["check"] == "required_check:dependency_scan"]
    assert scan["passed"] is True and scan["detail"].startswith("dependency_scan: passed")
    # Installed from the run's index (the stand-in), recorded with the build.
    installs = _events(run_dir, "run_python_install")
    assert installs and {i["outcome"] for i in installs} == {"installed"}
    [built] = [e for e in _events(run_dir, "dependency_set") if e.get("round") == 3]
    assert built["installed"].get(ap.PACKAGE) == "1.0", built
    # The Graph and the Review data say the same.
    nodes = {n["id"]: n for n in run_graph.build(run_dir, destination=FULL)["nodes"]}
    assert (nodes["agent:dependency-check"]["state"], nodes["agent:dependency-check"]["result"]) \
        == ("completed", "Dependencies approved")
    view = reader.live_view(run_dir, destination=FULL)
    [cand] = [c for c in view["candidates"] if c.get("gate")]
    [f] = [f for f in cand["gate"]["findings"] if f["check"] == "required_check:dependency_scan"]
    assert f["passed"] is True


# The browser check passed both assertions, and Haskap's replay at the recorded pace
# held the same assertions.
def test_the_browser_check_and_haskaps_paced_replay_agree(ready):
    from harness.specialists import replay_agreement as ra

    run_dir = ready["run_dir"]
    [b] = _events(run_dir, "specialist_checked")
    assert b["outcome"] == "passed" and b["candidate_id"] == "candidate-a"
    assert [(a["id"], a["passed"], a["actual"]) for a in b["assertions"]] == [
        ("A1", True, "0"), ("A2", True, "1")]
    assert b["summary"] == ("All 2 assertions held. Haskap's replay of the same steps, "
                            "without the model, held them too.")
    assert not ra.disagreements(b["assertions"])
    art = run_dir / b["artifacts"]
    steps = json.loads((art / "steps.json").read_text())
    assert steps and all(isinstance(s.get("gap_ms"), (int, float)) for s in steps)
    # Haskap's replay, at the session's recorded pace, held the same assertions.
    pacing = json.loads((art / "replay" / "pacing.json").read_text())
    assert pacing["applied"] is True and pacing["steps"] == len(steps), pacing
    replayed = json.loads((art / "replay" / "assertions.json").read_text())
    assert [(a["id"], a["passed"], a["actual"]) for a in replayed] == [
        ("A1", True, "0"), ("A2", True, "1")]
    assert ra.on_disk(art).keys() == {"replay"}
    assert ra.recorded_disagreements(b["assertions"], art) == []
    assert ready["browser"].sessions == 1
    # Its answer ties both assertions to the criterion they check.
    assert b["answer"]["checks"][0]["criterion"].startswith("AC2:")
    assert b["answer"]["checks"][0]["assertions"] == ["A1", "A2"]


# The gate fails only on human approval, the run waits for approval, and nothing was
# published.
def test_the_final_verdict_fails_only_on_your_approval_and_nothing_is_approved(
        ready, monkeypatch):
    from harness.github import record

    w, run_dir = ready["world"], ready["run_dir"]
    w.apply_env(monkeypatch)
    [gate] = _events(run_dir, "gate")
    assert gate["failures"] == ["human_approval"] and gate["passed"] is False
    assert all(f["passed"] for f in gate["findings"] if f["check"] != "human_approval")
    [t] = _events(run_dir, "ticket_outcome")
    assert t["status"] == "awaiting_approval", t
    [post] = _events(run_dir, "postrun_result")
    assert post["state"] == "passed", _events(run_dir, "postrun_failed")
    comp = [e for e in _events(run_dir, "completeness") if e["round"] == 3]
    assert comp and comp[-1]["complete"]
    assert not [e for e in _events(run_dir, "role_ended") if e.get("outcome") == "error"]
    # Nothing approved or published: no publication record, no draft PR.
    assert record.read_publication(ready["run_id"]) == []
    assert not [e for e in _events(run_dir) if "publish" in e["event"] or
                e["event"] in ("approved", "approval")]


# Review data, Graph, the run diff and the completeness view agree with the records, and
# truthful.unbacked finds nothing.
def test_records_review_graph_changes_and_the_approval_box_agree(ready, monkeypatch):
    from harness.record import reassess, truthful
    from harness.ui import reader, run_graph
    from tests.support.standin import FULL

    w, run_dir = ready["world"], ready["run_dir"]
    w.apply_env(monkeypatch)
    f = _final(ready)
    c = f["c"]
    # Nothing in the records reads differently under the current rules.
    assert reassess.of_run(run_dir) == {"checks": [], "gate": None, "outcome": None, "words": ""}
    # Review data.
    view = reader.live_view(run_dir, destination=FULL)
    assert view["outcome"]["status"] == "awaiting_approval"
    assert view["eligibility"]["state"] == "eligible", view["eligibility"]
    assert view["eligibility"]["facts"] == {
        "code": "passed", "integrity": "passed",
        "publishing": "Available: approve to open a draft PR in acme/widgets"}
    assert view["phase"]["action"] == "approve" and view["phase"]["label"] == "Ready for review"
    [x] = view["specialists"]
    assert (x["outcome"], x["count"]["head"], x["revision"]) == ("passed", "passed, 2 of 2 held",
                                                                c.commit)
    assert "reassessed" not in x and "reassessed" not in view
    [cand] = [k for k in view["candidates"] if k.get("gate")]
    assert [g["check"] for g in cand["gate"]["findings"] if not g["passed"]] == ["human_approval"]
    assert view["publication"] == {"state": "none"}
    # The Graph.
    graph = run_graph.build(run_dir, destination=FULL)
    nodes = {n["id"]: n for n in graph["nodes"]}
    assert (nodes["step:gate"]["state"], nodes["step:gate"]["result"]) == ("completed", "Passed")
    assert nodes["step:approve"]["state"] == "waiting"
    assert nodes["agent:browser-acceptance"]["state"] == "completed"
    assert nodes["agent:browser-acceptance"]["result"].startswith("Passed: All 2 assertions held")
    assert {nodes[k]["state"] for k in ("agent:security-reviewer", "agent:design-reviewer")} == {
        "completed"}
    assert not [n for n in graph["nodes"] if n.get("reassessed")]
    assert "failed" not in {n.get("state") for n in graph["nodes"]}
    assert (graph["run"]["status"], graph["run"]["label"]) == ("awaiting_approval",
                                                               "Ready for review")
    # The run diff (what the Files and Approve tabs show): the exact commit and tree the
    # checks examined.
    diff = w.state.run_diff(run_dir)
    assert "error" not in diff, diff
    assert (diff["tip"], diff["tree"], diff["branch"], diff["base_sha"]) == (
        c.commit, c.tree, c.branch, c.base_sha)
    assert diff["matches_run"] is True and "mismatch" not in diff, diff.get("mismatch")
    assert diff["integrity"]["state"] == "passed" and diff["status"] == "awaiting_approval"
    assert sorted(x["path"] for x in diff["files"]) == [
        "README.md", "counter.py", "requirements.txt", "serve.py"], diff["files"]
    # The acceptance tests are the task's protected files (no test engineer
    # ran), said so on Review; the research handed its plan on, and the
    # finished rounds read done.
    from harness.ui import completeness_view

    lines = [x for cr in completeness_view.of(run_dir)["criteria"] for x in cr["evidence"]
             if x.startswith("Test ")]
    assert lines and all("one of the task's protected files" in x for x in lines), lines
    stones = {m["id"]: m for m in view["milestones"]}
    assert [stones[f"round{n}"]["state"] for n in (1, 2, 3)] == ["done"] * 3, stones
    assert stones["research"]["detail"].endswith("handed on as the plan of Long-horizon project")
    # Every page agrees with the records.
    assert truthful.unbacked(run_dir, view=view, graph=graph, destination=FULL) == []


REVIEW = """
await until(() => document.querySelector('[data-part="run-summary"]')
  && document.querySelector('[data-part="specialist-check"]'), 60000);
// The specialist's row is in the Review tab's Automated checks section, folded until opened.
const sec = document.querySelector('[data-part="specialist-check"]').closest('details.rv-sec'); if (sec) sec.open = true;
await new Promise(r => setTimeout(r, 500));
return {head: document.querySelector('[data-part="run-summary"]').innerText,
        row: document.querySelector('[data-part="specialist-check"]').innerText,
        note: !!document.querySelector('[data-part="run-reassessed"]')};"""
CHANGES = """
document.getElementById('tab-approve').click();
await until(() => document.getElementById('approve') && document.querySelector('[data-part="approve-sentence"][data-source="server"]'), 60000);
await new Promise(r => setTimeout(r, 500));
const box = document.getElementById('approve').closest('.publish') || document.getElementById('integrity');
return {box: box ? box.textContent : '', approve: document.getElementById('approve').innerText,
        verdict: (document.querySelector('[data-part="approve-review"]') || {}).innerText || ''};"""
ACTIVITY = """
await until(() => document.querySelectorAll('[data-part="activity-step"]').length > 5, 60000);
const steps = [...document.querySelectorAll('[data-part="activity-step"]')];
steps[steps.length - 1].scrollIntoView({block: 'end'});
await new Promise(r => setTimeout(r, 500));
return steps.map(b => b.querySelector('.tl-what').innerText);"""
PAUSED_AT_LIMIT = ("The run paused at its request limit: approve the larger budget to give "
                   "it more model requests")
GRAPH = """
document.getElementById('tab-graph').click();
await until(() => [...document.querySelectorAll('.g-node')].some(n =>
  /^Final checks/.test(n.getAttribute('aria-label') || '')), 60000);
await new Promise(r => setTimeout(r, 500));
return [...document.querySelectorAll('.g-node')].map(n => n.getAttribute('aria-label') || '');"""


# In Chrome, Review shows the run ready for review (not re-assessed), the Approve tab's
# sentence names the reviewed candidate's tree and a draft pull request with nothing merged,
# and the Graph shows the final checks and your approval.
def test_real_chrome_shows_the_approve_control_on_the_exact_commit(ready, monkeypatch, tmp_path):
    from tests.support import signin
    from tests.support.browser import Page

    w = ready["world"]
    w.apply_env(monkeypatch)
    c = _final(ready)["c"]
    page = Page(tmp_path / "chrome", 1280, 900)
    try:
        signin.open_signed_in(page, w.ui, f"/#run/{ready['run_id']}/review")
        rv = page.js(REVIEW)
        _shot(page, "approval-path-review-standin.png")
        ch = page.js(CHANGES)
        _shot(page, "approval-path-changes-standin.png")
        gr = page.js(GRAPH)
        _shot(page, "approval-path-graph-standin.png")
        assert page.errors == []
    finally:
        page.close()
    assert "Ready for review" in rv["head"] and not rv["note"], rv
    assert "Re-assessed" not in rv["row"] and "2 of 2 held" in rv["row"], rv
    # The approve control, bound to the exact commit the checks examined.
    assert ch["approve"], ch
    assert f"the tree of the reviewed candidate {c.commit[:12]}" in ch["box"], ch
    assert "open a draft pull request" in ch["box"] and "Nothing is merged." in ch["box"], ch
    assert "Re-assessed" not in ch["box"] and "Unavailable" not in ch["box"], ch
    assert any(x.startswith("Final checks") for x in gr), gr
    assert any(x.startswith("Your approval") for x in gr), gr
    assert not [x for x in gr if "Re-assessed" in x or "failed" in x.lower()], gr


# Saves a screenshot when a screenshot folder is configured.
# Side effects: Creates SHOTS and writes the image file.
def _shot(page, name: str) -> None:
    if str(SHOTS) not in ("", "."):
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.shot(SHOTS / name)


# The counted requests equal the path's fixed per-role counts and stay under the limit,
# and a resume plan would take up every finished call and send nothing.
def test_the_run_stays_within_its_request_limit_and_a_resume_would_ask_nothing(
        ready, monkeypatch):
    from harness.record import work_plan
    from tests.support import approval_path as ap

    w, run_dir = ready["world"], ready["run_dir"]
    w.apply_env(monkeypatch)
    params = json.loads((run_dir / "workflow.json").read_text())["parameters"]
    assert params["request_limit"] == ap.REQUEST_LIMIT
    counted = ap.requests_counted(run_dir)
    assert counted == PATH_REQUESTS, counted
    assert sum(counted.values()) <= ap.REQUEST_LIMIT
    # What the providers' stand-ins answered for the run: exactly what Haskap
    # counted, Claude Code's own web-search request included, labelled as the
    # search's on the research call's record.
    assert ready["run_requests"] == sum(counted.values())
    [research] = [e for e in _events(run_dir, "plan_call") if e["role"] == "rnd_compare"]
    assert research["runtime"]["search_requests"] == ready["research"].searches == 1
    assert ready["run_requests"] <= ap.REQUEST_LIMIT
    assert not _events(run_dir, "request_limit_paused")
    # The work plan of resuming it: every finished call taken up, none sent.
    plan = work_plan.compute(run_dir, config_path=Path(w.state.config_path))
    finished = sorted(((e["role"], e["round"]) for e in _events(run_dir, "role_ended")
                       if e.get("outcome") == "ok"), key=str)
    assert sorted(((it["role"], it["round"]) for it in plan["items"]
                   if it["decision"] == work_plan.TAKE_UP), key=str) == finished, plan["items"]
    sends = [it for it in plan["items"] if it["decision"] in work_plan.SENDS
             and not it.get("may_ask_again")]
    assert sends == [], sends
    assert plan["estimate"]["requests_low"] == 0


# Each role's start record holds its terminal network: the builder's is registries, since its
# profile's Network in commands is off by default, and the reviewers may reach only the run's
# index and the public registries.
def test_each_role_s_terminal_network_is_on_the_record(ready):
    run_dir = ready["run_dir"]
    nets: dict[str, set] = {}
    hosts: dict[str, set] = {}
    for e in _events(run_dir, "role_started"):
        nets.setdefault(e["role"], set()).add(e.get("terminal_network", ""))
        hosts.setdefault(e["role"], set()).update(e.get("terminal_hosts") or [])
    assert nets == {"rnd_compare": {""}, "builder": {"registries"}, "documentation": {"none"},
                    "evaluator": {""}, "browser_acceptance": {""},
                    "security_reviewer": {"registries"}, "architecture_reviewer": {"registries"},
                    "dependency_check": {""}}, nets
    # The reviewers' registries: the run's own index (the stand-in) and the
    # public registries, nothing else.
    index = ready["index"].url.split("//", 1)[1].split("/", 1)[0]
    for r in ("security_reviewer", "architecture_reviewer"):
        assert index in hosts[r] and hosts[r] <= {index, "pypi.org:443",
                                                  "files.pythonhosted.org:443",
                                                  "registry.npmjs.org:443"}, hosts[r]


# ------------------------------------------------------------------ the resume


# The resume plan of the killed run takes up exactly its finished calls, and the page's
# preview shows the same plan by digest.
def test_the_resume_preview_takes_up_exactly_what_the_killed_run_finished(resumed):
    first_dir = resumed["first_run_dir"]
    # Killed after the hand-off and before Quality refinement asked anything.
    assert resumed["killed_at"] > resumed["planner_requests"]
    assert not _events(first_dir, "ticket_outcome")
    [h] = [e for e in _events(first_dir, "loop_handoff") if e["to_blueprint"] ==
           "quality-refinement"]
    assert h["outcome"] == "handed"
    from tests.support import approval_path as ap

    assert ap.requests_counted(first_dir) == UPSTREAM
    # The plan: each call the killed run finished, taken up; nothing asked
    # again; the rest of the workflow then runs (rest_open).
    plan = resumed["plan"]
    finished = sorted(((e["role"], e["round"]) for e in _events(first_dir, "role_ended")
                       if e.get("outcome") == "ok"), key=str)
    assert sorted(((it["role"], it["round"]) for it in plan["items"]), key=str) == finished, \
        plan["items"]
    assert {it["decision"] for it in plan["items"]} == {"take_up"}
    assert not [it for it in plan["items"] if it.get("may_ask_again")]
    assert plan["rest_open"] is True and plan["estimate"]["requests_low"] == 0
    # The page's preview shows the same plan, by its digest.
    page_plan = resumed["preview"]["plan"]
    assert page_plan["sha256"] == plan["sha256"]
    assert page_plan["to_make"] == [] and page_plan["reused"] == len(plan["items"])
    assert page_plan["rest_open"] is True


# The resumed run makes only the calls the killed run had not made, reuses the handed
# candidate, and ends waiting for approval.
def test_the_resume_makes_exactly_the_remaining_calls_and_waits_for_approval(resumed):
    from tests.support import approval_path as ap

    run_dir, first_dir = resumed["run_dir"], resumed["first_run_dir"]
    [t] = _events(run_dir, "ticket_outcome")
    assert t["status"] == "awaiting_approval", t
    [post] = _events(run_dir, "postrun_result")
    assert post["state"] == "passed", _events(run_dir, "postrun_failed")
    # The approved plan is the one shown, with the limit set on the page; the
    # scope guard held: nothing paused, nothing finished asked again.
    [approved] = _events(run_dir, "resume_plan_approved")
    assert approved["plan_sha256"] == resumed["plan"]["sha256"]
    assert approved["shown_sha256"] == resumed["plan"]["sha256"]
    assert approved["request_limit"] == ap.REQUEST_LIMIT and approved["limit_by"] == "you"
    assert not _events(run_dir, "request_limit_paused")
    # Exactly the calls the killed run had not made: together, the whole path once.
    counted = ap.requests_counted(run_dir)
    assert counted == {r: n - UPSTREAM.get(r, 0) for r, n in PATH_REQUESTS.items()
                       if n - UPSTREAM.get(r, 0)}, counted
    assert sum(counted.values()) <= ap.REQUEST_LIMIT
    assert resumed["resume_requests"] == sum(counted.values())
    started = Counter((e["role"], e["round"]) for e in _events(run_dir, "role_started"))
    assert started == Counter({("evaluator", None): 3, ("builder", 3): 1,
                               ("documentation", 3): 1, ("browser_acceptance", 3): 1,
                               ("security_reviewer", 3): 1, ("architecture_reviewer", 3): 1,
                               ("dependency_check", None): 1}), started
    assert resumed["builds"].states == ["increment", "increment", "revise"]
    took = _events(run_dir, "resume_take_up")
    assert "rnd_compare" in {t.get("agent_role") for t in took}, took
    assert {t["origin_run_id"] for t in took} == {resumed["first_run_id"]}, took
    [h] = _events(run_dir, "loop_handoff")
    [h1] = [e for e in _events(first_dir, "loop_handoff") if e["to_blueprint"] ==
            "quality-refinement"]
    assert (h["candidate_id"], h["commit"], h["sha256"], h["taken_up_from"]) == (
        h1["candidate_id"], h1["commit"], h1["sha256"], resumed["first_run_id"])
    [gate] = _events(run_dir, "gate")
    assert gate["failures"] == ["human_approval"]
    [d] = _events(run_dir, "dependency_check")
    assert d["outcome"] == "approved" and d["notes"] == [ap.NOTE]


# The resumed run is eligible for approval, its views agree with its records, and its
# network permissions are read at its own start.
def test_the_resumed_run_agrees_across_its_views(resumed, monkeypatch):
    from harness.record import reassess, truthful
    from harness.ui import reader, run_graph
    from tests.support.standin import FULL

    w, run_dir = resumed["world"], resumed["run_dir"]
    w.apply_env(monkeypatch)
    view = reader.live_view(run_dir, destination=FULL)
    graph = run_graph.build(run_dir, destination=FULL)
    assert reassess.of_run(run_dir)["outcome"] is None
    assert view["eligibility"]["state"] == "eligible" and view["phase"]["action"] == "approve"
    diff = w.state.run_diff(run_dir)
    assert "error" not in diff, diff
    [b] = _events(run_dir, "specialist_checked")
    assert b["revision"] == diff["tip"] and b["outcome"] == "passed"
    assert truthful.unbacked(run_dir, view=view, graph=graph, destination=FULL) == []
    # The resumed run's checks had the network of their kind, read at its own
    # start, whatever its origin recorded.
    from harness.runtime import untrusted

    [start] = _events(run_dir, "run_start")
    assert start["resumed_from"] and start["network"] == untrusted.permissions(), start


# Asserts that the paused call is recorded as paused in the trace log and that the
# post-run checks pass with nothing missing.
def _paused_call_accounted(run_dir, role: str) -> None:
    from harness.record.observability import TraceLog

    log = TraceLog(run_dir.parent, run_dir.name)
    assert log.verify_chain()[0], log.verify_chain()
    assert [s["outcome"] for s in log.read() if s.get("model") and s.get("role") == role][-1:] \
        == ["paused"]
    [res] = _events(run_dir, "postrun_result")
    assert (res["state"], res["failed"], res["missing"]) == ("passed", [], []), res


# A resume wider than its plan pauses before sending: the scope guard's rule is
# tests/execution/test_resume_plan.py's (test_a_call_outside_the_plan_pauses_before_sending_and_is_recorded,
# and the five-run lineage whose wider resume pauses unsent).


# ------------------------------------------------------------------ the limit


# Asserts that Activity, Review, the Graph and the milestones of a resumed run name only
# round 3 (built in that run), and that the paused call shows as paused.
def _rounds_read_alike(run_dir, monkeypatch, w) -> None:
    from harness.ui import execution, reader, run_graph
    from tests.support.standin import FULL

    w.apply_env(monkeypatch)
    builds = sorted(e["round"] for e in _events(run_dir, "build"))
    assert builds == [3], builds
    view = reader.live_view(run_dir, destination=FULL)
    stones = {m["id"] for m in view["milestones"]}
    assert "round3" in stones and "round4" not in stones, stones
    ex = execution.model(run_dir)
    assert [r["number"] for r in ex["rounds"]] == [3], ex["rounds"]
    assert {c["round"] for r in ex["rounds"] for c in r["candidates"]} == {3}
    graph = run_graph.build(run_dir, destination=FULL)
    said = json.dumps(graph)
    # (A loop box's own count of the rounds it used, "Rounds: 2 of up to 6", is not a round
    # number: left out here.)
    numbered = json.dumps({k: v for k, v in graph.items() if k != "loops"})
    assert {int(x) for x in re.findall(r'"round": (\d+)', numbered)} == {0, 3}
    assert "Round 3" in said and not re.search(r"[Rr]ound 4", said)
    # The revision's card: the paused call (paused, not failed), then this
    # run's build of that round.
    nodes = {n["id"]: n for n in graph["nodes"]}
    calls = nodes["state:quality-refinement:revise"]["calls_list"]
    assert calls[0].endswith("Builder · candidate-a · paused"), calls
    assert "This run · Builder · candidate-a · ok" in calls, calls
    # Gone on with here: this run's work, never "Done in" the paused run.
    assert "in_run" not in nodes["state:quality-refinement:revise"], nodes[
        "state:quality-refinement:revise"]


# With a limit of LIMITED requests the run pauses before the request past it, every view
# says so, and "Approve the larger budget" continues it to approval without asking
# finished calls again.
def test_a_request_limit_below_the_path_pauses_before_sending(tmp_path, monkeypatch):
    from tests.support import approval_path as ap

    _need_browser()
    out = ap.ready(tmp_path / "w", limit=ap.LIMITED)
    try:
        run_dir = out["run_dir"]
        [t] = _events(run_dir, "ticket_outcome")
        assert t["status"] == "paused_scope", t
        [p] = _events(run_dir, "request_limit_paused")
        assert (p["reason"], p["limit"]) == ("limit", ap.LIMITED) and p["used"] <= ap.LIMITED
        # The paused build ended paused, not failed, and the checkpoint names
        # its round.
        assert [e["outcome"] for e in _events(run_dir, "role_ended")
                if e["role"] == "builder" and e["round"] == p["round"]] == ["paused"]
        assert [e["round"] for e in _events(run_dir, "budget_checkpoint")] == [p["round"]]
        counted = ap.requests_counted(run_dir)
        assert sum(counted.values()) <= ap.LIMITED, counted
        _paused_call_accounted(run_dir, "builder")
        assert not _events(run_dir, "gate")
        # Paused, not read as a loop that ran out of bounds: no loop outcome
        # for the paused loop, its state kept, and the checkpoint the page's
        # "Approve the larger budget" continues from.
        assert [o["blueprint"] for o in _events(run_dir, "loop_outcome")] == ["long-horizon"]
        assert any(e["reason"] == "limit" for e in _events(run_dir, "state_checkpoint"))
        from harness.record import checkpoints
        from harness.ui import reader
        from tests.support.standin import FULL

        content = checkpoints.latest(run_dir)["content"]
        assert (content["kind"], content["reason"], content["call"]["role"]) == (
            "resume_scope", "limit", "builder"), content
        out["world"].apply_env(monkeypatch)
        view = reader.live_view(run_dir, destination=FULL)
        assert view["outcome"]["status"] == "paused_scope"
        # Activity: the paused call says the pause in words, never failed;
        # the Graph's revision step is paused there.
        [op] = [o for o in view["timeline"] if o.get("role") == "builder" and o.get("round") == 3]
        assert op.get("paused") and op["state"] != "failed", op
        assert op["error"].startswith("Paused before sending: this run used its request"), op
        # The pause said as one (harness.ui.pause_words): the ending
        # never "ended" in the words of the loop that handed on; the checkpoint
        # at the request limit, not a usage limit; the regression check of the
        # cut-short build not reached, never failed, with its record kept.
        [end] = [o for o in view["timeline"] if o.get("event") == "outcome"]
        assert "loop" not in end and end.get("paused"), end
        assert end["said"] == PAUSED_AT_LIMIT, end
        said = [o["words"] for o in view["timeline"] if o.get("loop_event") == "state_checkpoint"]
        assert said[-1].endswith("at the run's request limit."), said
        assert not [w for w in said if "usage limit" in w], said
        [eff] = [o for o in view["timeline"] if o.get("check") == "efficacy" and o["round"] == 3]
        assert (eff["state"], eff["outcome"], eff["recorded_outcome"]) == (
            "not_reached", "not_reached", "unverified"), eff
        assert [x["state"] for x in view["execution"]["executions"] if x["id"] == eff["id"]] \
            == ["not_reached"]
        from harness.record import pause_claims

        assert pause_claims.unbacked(run_dir, _events(run_dir), view) == []
        # ... as part of the run's truthfulness check.
        from harness.record import truthful

        # Paused, not finished: its work still to do is planned, nothing
        # running, and every claim backed.
        assert truthful.unbacked(run_dir, view=view, destination=FULL) == []
        monkeypatch.setattr(pause_claims, "unbacked", lambda *a: ["pause claim"])
        assert "pause claim" in truthful.unbacked(run_dir, view=view, destination=FULL)
        monkeypatch.undo()
        out["world"].apply_env(monkeypatch)
        # As Activity shows it, in Chrome.
        from tests.support import signin
        from tests.support.browser import Page

        page = Page(tmp_path / "chrome", 1280, 900)
        try:
            signin.open_signed_in(page, out["world"].ui, f"/#run/{out['run_id']}/activity")
            shown = page.js(ACTIVITY)
            _shot(page, "approval-path-limit-activity-standin.png")
            # The header and Review name the pause's own permission, more
            # requests, never the candidate's approval.
            head = page.js("return document.querySelector('[data-part=run-headline]').innerText")
            review = page.js("document.getElementById('tab-review').click(); await until(() =>"
                             " document.getElementById('panel-review').innerText.trim(), 20000);"
                             " return document.getElementById('panel-review').innerText")
            assert page.errors == []
        finally:
            page.close()
        assert head == "Paused at its request limit", head
        assert ("nothing to approve here yet. Approve the larger budget at the top of the page to "
                "give it more model requests.") in review, review
        assert "below" not in review and "resume" not in review.lower(), review
        assert any(x.endswith(PAUSED_AT_LIMIT) for x in shown), shown
        assert any("Regression check on " in x and x.endswith("not reached (the run paused)")
                   for x in shown), shown
        assert any(said[-1].rstrip(".") in x for x in shown), shown
        assert any("Not reached because the run paused: final checks" in x for x in shown), shown
        assert not [x for x in shown if "The run ended" in x or "usage limit" in x
                    or "Regression test not verified" in x], shown
        from harness.ui import run_graph

        rev = {n["id"]: n for n in run_graph.build(run_dir, destination=FULL)["nodes"]}[
            "state:quality-refinement:revise"]
        assert (rev["state"], rev["result"]) == (
            "paused", "Paused here: resuming goes on from this state"), rev
        from harness.ui import composition

        assert [(x["blueprint"], x["state"]) for x in composition.read(run_dir)["phases"]][-1] \
            == ("quality-refinement", "paused")
        assert view["resume_scope"]["reason"] == "limit", view["resume_scope"]
        assert view["resume_scope"]["limit"] == ap.LIMITED
        # "Approve the larger budget": the loop goes on from where it paused,
        # nothing finished is asked again, and the run reaches your approval.
        more = ap.approve_larger(out)
        [t2] = _events(more["run_dir"], "ticket_outcome")
        assert t2["status"] == "awaiting_approval", t2
        [approved] = _events(more["run_dir"], "resume_plan_approved")
        assert approved["approved_by"] == "you (Approve the larger budget)"
        assert approved["request_limit"] == 2 * ap.LIMITED
        again = ap.requests_counted(more["run_dir"])
        assert "rnd_compare" not in again and sum(again.values()) <= 2 * ap.LIMITED, again
        # One build, round 3: the paused round, which sent nothing and took no
        # number of its own (harness.record.rounds).
        rounds = [e["round"] for e in _events(more["run_dir"], "role_started")
                  if e["role"] == "builder"]
        assert rounds == [p["round"]] == [3], (rounds, p)
        assert content["call"]["round"] == 3
        # The paused outcome counts Quality refinement's iteration, which had
        # scored the adopted candidate before its build paused.
        assert t["rounds_used"] == 1, t
        _rounds_read_alike(more["run_dir"], monkeypatch, out["world"])
    finally:
        ap.close(out)
