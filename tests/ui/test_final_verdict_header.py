# tests/ui/test_final_verdict_header.py
# Purpose: Checks the Graph tab's final verdict and the run header's repository name.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_historical_approval.py (_with_earlier_pass).
#
# The final verdict is the final candidate's: its acceptance criteria and the final
# checks that failed are named, so an unresolved failure is never hidden behind "final
# checks failed"; earlier passes through the verdict (earlier revisions, or the same
# candidate judged again by a later run) are listed apart, folded, each with its run and
# round. The graph's verdict card says the outcome only (each check has its own card;
# the whole verdict is the line above the graph). A record that cannot be acted on says
# so in the graph as in the header. The run header names the repository as it is: its
# GitHub repository, else its folder; a repository with no remote says it is local only,
# never "local repository" for a folder with a name, and never an invented origin.

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

import pytest

from harness.ui import composition, run_graph
from tests.ui.test_loop_handoff_ui import composed_run

QR = "quality-refinement"


# Creates the run folder d and writes rows as its audit.jsonl.
def _write(d: Path, rows: list[dict]) -> None:
    d.mkdir(parents=True)
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


# Returns the records of one pass through Refine against a rubric's verdict state in round
# rnd: the decision into it, browser acceptance, a security review, completeness and a
# gate that failed on fails plus human approval.
def _judge(rnd: int, *, browser: str, review: str, covered: int, blocking=(), fails=(),
           cid: str = "candidate-a-b1") -> list[dict]:
    return [{"event": "loop_decision", "blueprint": QR, "iteration": rnd, "from_state": "confirm",
             "to_state": "final"},
            {"event": "specialist_checked", "role": "browser_acceptance", "outcome": browser,
             "round": rnd, "candidate_id": "candidate-a"},
            {"event": "verdict", "role": "security_reviewer", "verdict": review, "round": rnd,
             "candidate_id": cid},
            {"event": "completeness", "round": rnd, "candidate_id": cid, "covered": covered, "total": 3,
             "blocking": list(blocking), "incomplete": list(blocking), "complete": covered == 3},
            {"event": "gate", "round": rnd, "passed": False, "failures": [*fails, "human_approval"]}]


HAND = {"event": "loop_handoff", "outcome": "handed", "from_blueprint": "long-horizon",
        "to_blueprint": QR, "from_phase": 0, "to_phase": 1}
BACK = {"event": "loop_decision", "blueprint": QR, "iteration": 2, "from_state": "final",
        "to_state": "revise"}


# The final candidate's verdict lists only its own reviews, checks and criteria; earlier
# passes from this and the resumed run are listed apart in order with their run, round,
# candidate and own words.
def test_the_final_verdict_names_criteria_and_failures_and_keeps_earlier_passes_apart(tmp_path):
    runs = tmp_path / "runs"
    # run-a: a pass whose review blocked.
    _write(runs / "run-a", [{"event": "run_start", "run_id": "run-a"}, HAND,
                            *_judge(1, browser="incomplete", review="block", covered=3,
                                    fails=["required_check:browser_acceptance"])])
    # run-b resumes it: one failing pass, a revision, then the final candidate passes.
    _write(runs / "run-b", [
        {"event": "run_start", "run_id": "run-b", "resumed_from": "run-a"}, HAND,
        # An event this version does not have (an earlier version's set-aside record):
        # nothing is read from it, so run-a's review stays counted as it was recorded.
        {"event": "review_set_aside", "origin_run_id": "run-a", "round": 1, "candidate_id": "candidate-a-b1",
         "role": "security_reviewer", "reason": "examined the wrong tree"},
        *_judge(2, browser="failed", review="block", covered=2, blocking=["AC3"],
                fails=["required_check:browser_acceptance", "required_check:acceptance_criteria",
                       "reviewer_consensus"]),
        BACK,
        *_judge(3, browser="passed", review="pass", covered=3, cid="candidate-a-b3")])
    got = composition.read(runs / "run-b", workflow={})
    [qr] = [p for p in got["phases"] if p["blueprint"] == QR]
    # The final candidate's verdict only (the last gate failed on approval alone).
    assert qr["verdict"] == ["1 review passed", "Browser acceptance: passed",
                             "3 of 3 acceptance criteria covered", "final checks passed"], qr["verdict"]
    assert qr["verdict_headline"] == "final checks passed · 3 of 3 acceptance criteria covered"
    # Earlier passes, apart, in order, each with its run, round, candidate and own words.
    past = qr["earlier_verdicts"]
    assert [(e["run"], e["round"], e["candidate_id"]) for e in past] == [
        ("run-a", 1, "candidate-a-b1"), ("run-b", 2, "candidate-a-b1")], past
    assert past[0]["words"][0] == "1 review (0 passed)", past[0]
    assert past[1]["words"] == ["1 review (0 passed)", "Browser acceptance: failed",
                                "2 of 3 acceptance criteria covered (AC3 failing)",
                                ("final checks failed (browser acceptance, acceptance criteria, "
                                 "a reviewer blocked)")], past[1]


# When an earlier pass passed and the final one did not, the final failure and the
# criterion not shown met are the primary verdict and its headline.
def test_an_unresolved_failure_of_the_final_candidate_is_its_verdict(tmp_path):
    runs = tmp_path / "runs"
    _write(runs / "run-c", [{"event": "run_start", "run_id": "run-c"}, HAND,
                            *_judge(1, browser="passed", review="pass", covered=3),
                            BACK,
                            *_judge(2, browser="passed", review="pass", covered=2,
                                    fails=["required_check:acceptance_criteria"],
                                    cid="candidate-a-b2")])
    [qr] = [p for p in composition.read(runs / "run-c", workflow={})["phases"] if p["blueprint"] == QR]
    assert qr["verdict"][-2:] == ["2 of 3 acceptance criteria covered",
                                  "final checks failed (acceptance criteria)"], qr["verdict"]
    assert qr["verdict_headline"].startswith("final checks failed (acceptance criteria)")
    assert [e["words"][-1] for e in qr["earlier_verdicts"]] == ["final checks passed"]


# composition._criteria_words names failing criteria apart from criteria not shown met.
def test_the_not_shown_met_criteria_are_named_apart_from_failing_ones():
    v = {**composition._pass(), "criteria": {"covered": 1, "total": 3, "blocking": ["AC2"],
                                              "incomplete": ["AC2", "AC3"]}}
    assert composition._criteria_words(v) == ("1 of 3 acceptance criteria covered "
                                              "(AC2 failing; AC3 not shown met)")


# Rewrites composed_run's run with one earlier failing pass through the final verdict
# (in place of its first decide to revise), its final pass's completeness record and,
# when wc is given, the working copy it was made in.
# Returns: run.
def _with_earlier_pass(run: Path, *, wc: Path | None = None, origin: Path | None = None) -> Path:
    rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    out = []
    for r in rows:
        if r.get("event") == "loop_decision" and r.get("blueprint") == QR \
                and (r.get("from_state"), r.get("to_state")) == ("decide", "revise"):
            base = {"ts": r["ts"], "run_id": run.name, "ticket_id": "T-1"}
            out += [{**base, **x} for x in [
                {"event": "loop_decision", "blueprint": QR, "iteration": 1, "from_state": "decide",
                 "to_state": "confirm", "guard": "else", "reason": "decide -> confirm", "state_version": 7},
                {"event": "loop_decision", "blueprint": QR, "iteration": 1, "from_state": "confirm",
                 "to_state": "final", "guard": "else", "reason": "confirm -> final", "state_version": 7},
                {"event": "specialist_checked", "round": 2, "stage": "acceptance", "role": "browser_acceptance",
                 "profile": "browser-acceptance@1", "revision": "c" * 40, "outcome": "failed",
                 "authority": "blocking", "blocking": True, "summary": "1 of 2 held", "candidate_id": "candidate-a"},
                {"event": "completeness", "round": 2, "branch": "b2", "candidate_id": "candidate-a-b2",
                 "criteria_source": "listed", "criteria": [], "covered": 1, "total": 2, "incomplete": ["AC2"],
                 "blocking": ["AC2"], "complete": False, "tests_ran": True},
                {"event": "gate", "round": 2, "branch": "b2", "passed": False, "findings": [],
                 "failures": ["required_check:browser_acceptance", "required_check:acceptance_criteria",
                              "human_approval"]},
                {"event": "loop_decision", "blueprint": QR, "iteration": 1, "from_state": "final",
                 "to_state": "revise", "guard": "else", "reason": "final -> revise: repairable",
                 "state_version": 7}]]
            continue
        if r.get("event") == "gate" and r.get("round") == 3:
            out.append({"ts": r["ts"], "run_id": run.name, "ticket_id": "T-1", "round": 3,
                        "event": "completeness", "branch": "b3", "candidate_id": "candidate-a-b3",
                        "criteria_source": "listed", "criteria": [], "covered": 2, "total": 2,
                        "incomplete": [], "blocking": [], "complete": True, "tests_ran": True})
        out.append(r)
        if r.get("event") == "run_start" and wc is not None:
            out.append({"ts": r["ts"], "run_id": run.name, "event": "working_copy", "path": str(wc),
                        "origin": str(origin), "base_sha": "a" * 40, "reused": False})
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in out))
    return run


# The graph's verdict group summarises the outcome only, and a run whose working copy is
# gone is labelled a historical record as in the header.
def test_the_verdict_card_says_the_outcome_and_a_record_only_run_says_so(tmp_path):
    run = _with_earlier_pass(composed_run(tmp_path / "runs"))
    g = run_graph.build(run)
    [v] = [x for x in g["groups"] if x["id"] == "group:verdict"]
    assert v["summary"] == "final checks passed · 2 of 2 acceptance criteria covered", v
    assert g["run"]["label"] != "Historical record"
    # Its working copy gone: the graph's chip agrees with the run header.
    gone = _with_earlier_pass(composed_run(tmp_path / "runs2"), wc=tmp_path / "gone",
                              origin=tmp_path / "gone-origin")
    r = run_graph.build(gone)["run"]
    assert (r["label"], r["phase"]) == ("Historical record", "record"), r


# Runs git with args in repo and fails on a non-zero exit.
def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


# Creates a git repository at path on branch main, with an origin remote when given.
# Returns: path.
def _repo(path: Path, remote: str = "") -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    if remote:
        _git(path, "remote", "add", "origin", remote)
    return path


HEADER = """
  await until(() => document.querySelector('#hdrright [data-part=run-repo]') && document.querySelector('[data-part=run-loop]'), 20000);
  const c = document.querySelector('#hdrright [data-part=run-repo]');
  return {text: c.textContent, title: c.title, local: c.dataset.local, all: document.getElementById('hdrright').innerText,
          loop: document.querySelector('[data-part=run-loop]').textContent};
"""
VERDICT = """
  await until(() => document.querySelector('#panel-graph [data-part=graph-loop-final]'), 20000);
  await new Promise(r => setTimeout(r, 400));
  const d = document.querySelector('#panel-graph [data-part=graph-earlier-verdicts]');
  const folded = d && !d.open;
  if (d) d.open = true;
  return {final: document.querySelector('#panel-graph [data-part=graph-loop-final]').textContent,
          folded, summary: d ? d.querySelector('summary').textContent : '',
          past: d ? [...d.querySelectorAll('li')].map(li => [li.textContent, li.querySelector('a').getAttribute('href')]) : [],
          wide: document.documentElement.scrollWidth - document.documentElement.clientWidth};
"""


# In Chrome, the run header names a local-only folder, a GitHub repository and another
# host's repository correctly, an ended chain is never "now", and the final verdict line
# is the final pass's with earlier verdicts folded apart and linked to Review.
@pytest.mark.browser
@pytest.mark.parametrize("size", ["desktop"])
def test_the_page_names_the_repository_and_keeps_earlier_verdicts_apart(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    root = tmp_path / "pr" / "runs"
    local = _repo(tmp_path / "practice" / "notes-webapp")
    hub = _repo(tmp_path / "work" / "notes-clone", "https://github.com/acme/notes.git")
    other = _repo(tmp_path / "work" / "gitlab-notes", "https://gitlab.example/acme/notes.git")
    runs = {}
    for name, origin in (("local", local), ("hub", hub), ("other", other)):
        wc = tmp_path / "copies" / name
        wc.mkdir(parents=True)
        runs[name] = _with_earlier_pass(composed_run(root, f"run-hdr-{name}"), wc=wc, origin=origin)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "pr" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 960), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    got = {}
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        for name, run in runs.items():
            page.js(f"location.hash = '#run/{run.name}/graph'; return 1")
            got[name] = page.js(HEADER)
        page.js(f"location.hash = '#run/{runs['local'].name}/graph'; return 1")
        got["verdict"] = page.js(VERDICT)
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    loc, hb, ot = got["local"], got["hub"], got["other"]
    # The folder and branch it really has; no remote: local only, said in words.
    assert loc["text"] == "notes-webapp · main · local only", loc
    assert loc["local"] == "true" and "no remote" in loc["title"], loc
    assert "local repository" not in loc["all"], loc
    # A GitHub origin is named; another host's origin is not called GitHub, nor absent.
    assert (hb["text"], hb["local"]) == ("acme/notes · main", "false"), hb
    assert ot["text"] == "gitlab-notes · main" and "not a GitHub repository" in ot["title"], ot
    # An ended chain is named once, never "now".
    assert " now " not in loc["loop"] and loc["loop"].startswith("Build in milestones › Refine against a rubric")
    v = got["verdict"]
    assert v["final"].startswith("Final verdict: 2 reviews passed, Browser acceptance: passed, "
                                 "2 of 2 acceptance criteria covered"), v
    assert "failed" not in v["final"], v
    assert v["folded"] and v["summary"] == "Earlier verdicts (1)", v
    [(line, href)] = v["past"]
    assert line.startswith("Run hdr-lo · round 2 · candidate-a-b2: Browser acceptance: failed, "
                           "1 of 2 acceptance criteria covered (AC2 failing)"), line
    assert line.endswith("final checks failed (browser acceptance, acceptance criteria)"), line
    assert href == f"#run/{runs['local'].name}/review"
    assert v["wide"] <= 0, v
