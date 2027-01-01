# tests/host/test_result_checks.py
# Purpose: Checks Haskap's general checks of results in host runs (harness.host.graph with
#   harness.checks), offline with the stand-in entries of tests/host/host_world.py: a report
#   reviewed by a model of another family on the run's budget, its quotations checked
#   against the documents it worked from (each missing one listed with its claimed source);
#   a reviewer that blocks, or gives no usable verdict, fails the check; with no model of
#   another family connected the result is not reviewed, said plainly, and the approval
#   asks even when the mode would approve on passing checks; an output kind the loop engine
#   had special checks for is now checked like any other (no refusal); a catalog entry run
#   as a check of a result or of the working copy, its SARIF findings deciding by the
#   workflow's threshold and shown on the run's records; re-measuring a measured result with
#   the person's evaluator from the repository; the workflow format's checks of these. The
#   result's reviewer is told the person's own notes to the step (never Haskap's), and still
#   decides.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json

import pytest

from harness.host import workflow as hw
from harness.record import events
from tests.host.host_world import REVIEWER, World, act


def _wf(nodes, edges, start=None, **kw) -> dict:
    return {"format": hw.FORMAT, "name": "test", "start": start or nodes[0]["id"],
            "nodes": nodes, "edges": edges, **kw}


RESEARCH = {"id": "research", "type": "entry", "entry": "researcher", "entry_point": "report",
            "task": "What does the paper say about recall?", "workspace": "shared"}
CHECK = {"id": "check", "type": "check", "of": ["research"],
         "kill_criteria": ["it invents a quotation"]}
EDGES = [{"from": "research", "to": "check"}, {"from": "check", "to": "end", "when": ["passed"]},
         {"from": "check", "to": "stuck"}]
STUCK = {"id": "stuck", "type": "end", "outcome": "external_blocker"}
REPORT = ("# Recall\n\nThe paper says \"recall rose on every benchmark we tried\" "
          "(paper.md).\n")


def _report(text: str = REPORT):
    return lambda _n: act(outputs={"report": ("report", "report.md", text)})


def _checks(w: World) -> list:
    return [e for e in w.events() if isinstance(e, events.HostResultCheck)]


def test_a_report_is_reviewed_by_another_family_and_its_quotes_checked(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    (w.workspace / "paper.md").write_text("We found that recall rose on every benchmark we "
                                          "tried.", encoding="utf-8")
    w.script = {"researcher": _report()}
    status = w.host(_wf([RESEARCH, CHECK, STUCK], EDGES), reviewers=(REVIEWER,)).start()
    assert status["outcome"] == "completed", status
    # One request, to the named reviewer of another family, shown the task, the kill
    # criteria and the report, admitted on the run's budget and settled.
    assert len(w.result_asks) == 1 and w.result_asks[0]["model"] == REVIEWER
    user = w.result_asks[0]["user"]
    assert "What does the paper say about recall?" in user and "invents a quotation" in user
    assert "recall rose on every benchmark" in user
    # ... and the document the report worked from, to check it against.
    assert "### document paper.md" in user and "We found that recall rose" in user
    assert "The person's notes" not in user          # a step given no note
    assert w.result_asks[0]["call_id"].startswith("review-check-") and not w.ledger.holds
    res = w.host(_wf([RESEARCH, CHECK, STUCK], EDGES)).results()["check"]
    assert res["review"]["status"] == "passed" and res["not_reviewed"] == ""
    assert res["quotes"][0]["passed"] and res["quotes"][0]["found"][0]["source"] == "paper.md"
    got = {(e.check, e.status) for e in _checks(w)}
    assert got == {("review", "passed"), ("quotes", "passed")}


@pytest.mark.parametrize("answer", ["pass", "block"])
def test_the_result_reviewer_is_told_the_persons_notes_and_still_decides(tmp_path, monkeypatch,
                                                                         answer):
    from harness.entries import steering

    w = World(tmp_path, monkeypatch)
    (w.workspace / "paper.md").write_text("We found that recall rose on every benchmark we "
                                          "tried.", encoding="utf-8")

    def research(_n):
        steering.post(w.run_dir, "Only cover the 2024 paper", by="person", step="research")
        steering.post(w.run_dir, "Keep it short", by="haskap", step="research")
        box = steering.Mailbox(w.run_dir, step="research", entry_id="researcher")
        box.delivered(box.take(), via="proxy", request_id="r1")
        return act(outputs={"report": ("report", "report.md", REPORT)})

    w.script = {"researcher": research}
    if answer == "block":
        w.result_answer = lambda user: json.dumps(
            {"verdict": "block", "reasoning": "it misses a benchmark", "checked": ["recall"],
             "findings": ["a benchmark is missing"],
             "evidence": [{"output": "output 1", "quote": "# Recall", "observed": "short"}]})
    w.host(_wf([RESEARCH, CHECK, STUCK], EDGES), reviewers=(REVIEWER,)).start()
    user = w.result_asks[0]["user"]
    assert "## The person's notes while it was made" in user
    assert "The person's own note to step research, sent " in user
    assert "Only cover the 2024 paper" in user and "Keep it short" not in user
    res = w.host(_wf([RESEARCH, CHECK, STUCK], EDGES)).results()["check"]
    assert res["review"]["status"] == ("passed" if answer == "pass" else "blocked")
    assert res["outcome"] == ("passed" if answer == "pass" else "failed")
    assert len(res["review"]["person_notes_shown"]) == 1


def test_a_quote_not_in_its_source_fails_naming_it(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    (w.workspace / "paper.md").write_text("Recall fell on most benchmarks.", encoding="utf-8")
    w.script = {"researcher": _report()}
    status = w.host(_wf([RESEARCH, CHECK, STUCK], EDGES), reviewers=(REVIEWER,)).start()
    assert status["outcome"] == "external_blocker"
    q = next(e for e in _checks(w) if e.check == "quotes")
    assert q.status == "failed" and q.items == [
        {"quote": "recall rose on every benchmark we tried", "source": "paper.md",
         "why": "not found in it"}]
    from harness.ui import host_runs

    shown = host_runs.result_checks_of(w.run_dir)
    quotes_row = next(c for c in shown if c["check"] == "quotes")
    assert quotes_row["status_words"] == "Did not pass" and quotes_row["label"] == "Quotations"
    assert quotes_row["items"] == [('"recall rose on every benchmark we tried" (cited: '
                                    'paper.md): not found in it')]
    assert not any("Quotations" in e["text"] for e in host_runs.events_of(w.run_dir))


def test_a_reviewer_that_blocks_or_gives_no_verdict_fails_the_check(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    (w.workspace / "paper.md").write_text("recall rose on every benchmark we tried", encoding="utf-8")
    w.script = {"researcher": _report()}
    w.result_answer = lambda user: json.dumps(
        {"verdict": "block", "reasoning": "it does not answer", "checked": ["the question"],
         "findings": ["it never says how much"],
         "evidence": [{"output": "output 1", "quote": "The paper says",
                       "observed": "no figure"}]})
    status = w.host(_wf([RESEARCH, CHECK, STUCK], EDGES), reviewers=(REVIEWER,)).start()
    assert status["outcome"] == "external_blocker"
    assert "it never says how much" in w.host(_wf([RESEARCH, CHECK, STUCK], EDGES)).results()[
        "check"]["detail"]

    w2 = World(tmp_path / "b", monkeypatch)
    w2.script = {"researcher": _report("# R\nNo quotes here.\n")}
    w2.result_answer = lambda user: None
    status = w2.host(_wf([RESEARCH, CHECK, STUCK], EDGES), reviewers=(REVIEWER,)).start()
    assert status["outcome"] == "external_blocker"
    rv = next(e for e in _checks(w2) if e.check == "review")
    assert rv.status == "failed" and "never passed" in rv.detail


def test_with_no_other_family_connected_the_result_is_not_reviewed_and_the_approval_says_so(
        tmp_path, monkeypatch):
    from harness.runtime import approval_settings

    monkeypatch.setattr(approval_settings, "mode_at", lambda _t: "auto_checks")
    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": _report("# R\nNo quotes here.\n")}
    nodes = [RESEARCH, CHECK, {"id": "approve", "type": "person", "of": ["research"]}, STUCK]
    edges = [{"from": "research", "to": "check"},
             {"from": "check", "to": "approve", "when": ["passed"]},
             {"from": "check", "to": "stuck"}, {"from": "approve", "to": "end"}]
    status = w.host(_wf(nodes, edges)).start()
    # The run's own model is the author's family: nobody else could review it.
    assert w.result_asks == []
    assert status["status"] == "waiting", status
    assert "No model of another family" in status["not_reviewed"]
    assert "not reviewed by a model of another family" in status["approval_mode"]["why"]
    rv = next(e for e in _checks(w) if e.check == "review")
    assert rv.status == "not_reviewed"


def test_kinds_the_loop_engine_had_special_checks_for_are_checked_like_any_other(
        tmp_path, monkeypatch):
    from tests.host import host_world

    monkeypatch.setitem(host_world.CATALOG, "drawer", host_world._entry(
        "drawer", "own-client", host_world._point("draw", ("svg", "image", True, "d.svg"))))
    w = World(tmp_path, monkeypatch)
    w.script = {"drawer": lambda _n: act(outputs={"svg": ("image", "d.svg",
                                                          "<svg><text>A</text></svg>")})}
    nodes = [{"id": "draw", "type": "entry", "entry": "drawer", "entry_point": "draw"},
             {"id": "check", "type": "check", "of": ["draw"]}, STUCK]
    edges = [{"from": "draw", "to": "check"}, {"from": "check", "to": "end", "when": ["passed"]},
             {"from": "check", "to": "stuck"}]
    status = w.host(_wf(nodes, edges), reviewers=(REVIEWER,)).start()
    assert status["outcome"] == "completed", status
    # An SVG is given to the reviewer as its text.
    assert "<svg><text>A</text></svg>" in w.result_asks[0]["user"]


def _scan_log(levels: list[str]) -> str:
    return json.dumps({"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "s"}},
                                                    "results": [
        {"ruleId": f"r{k}", "level": lv, "message": {"text": f"found {k}"}}
        for k, lv in enumerate(levels)]}]})


@pytest.mark.parametrize("fail_at,levels,outcome", [
    ("warning", ["note"], "completed"), ("warning", ["warning"], "external_blocker"),
    ("error", ["warning", "note"], "completed"), ("note", ["note"], "external_blocker")])
def test_an_entry_run_as_a_check_decides_by_its_findings(tmp_path, monkeypatch, fail_at,
                                                        levels, outcome):
    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": _report("# R\nNo quotes.\n"),
                "scanner": lambda _n: act(outputs={"findings": (
                    "scan-findings", "findings.sarif.json", _scan_log(levels))})}
    scan = {"id": "scan", "type": "entry", "entry": "scanner", "entry_point": "scan",
            "check": {"of": ["research"], "fail_at": fail_at}}
    nodes = [RESEARCH, scan, STUCK]
    edges = [{"from": "research", "to": "scan"},
             {"from": "scan", "to": "end", "when": ["passed"]}, {"from": "scan", "to": "stuck"}]
    status = w.host(_wf(nodes, edges)).start()
    assert status["outcome"] == outcome, status
    # It scanned a copy of the research's report, in a folder of its own.
    call = next(c for c in w.calls if c["entry"] == "scanner")
    assert (call["workspace"] / "research" / "report.md").is_file()
    assert call["workspace"] != w.workspace
    ev = next(e for e in _checks(w) if e.check == "findings")
    assert ev.status == ("passed" if outcome == "completed" else "failed")
    if ev.status == "failed":
        assert ev.items and ev.items[0]["rule"] == "r0"


# What the entry tells the person of its run is said with what the check found, in the person's language.
def test_a_check_says_what_its_entry_tells_the_person(tmp_path, monkeypatch):
    from harness.runtime import language, private_json
    from harness.ui import host_runs, words

    told = words.saying("Haskap cannot tell whether code of your project is part of this eval ({what}). Such code could "
                        "change this result.", what="extensions")
    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": _report("# R\nNo quotes.\n"), "scanner": lambda _n: act(told=(told,), outputs={
        "findings": ("scan-findings", "findings.sarif.json", _scan_log([]))})}
    scan = {"id": "scan", "type": "entry", "entry": "scanner", "entry_point": "scan",
            "check": {"of": ["research"], "fail_at": "warning"}}
    w.host(_wf([RESEARCH, scan, STUCK], [
        {"from": "research", "to": "scan"}, {"from": "scan", "to": "end", "when": ["passed"]},
        {"from": "scan", "to": "stuck"}])).start()
    ev = next(e for e in _checks(w) if e.check == "findings")
    assert ev.status == "passed"
    assert ev.detail == f"scanner found 0 findings; none at warning or above. {words.saying_text(told, english=True)}"
    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(language, "_browser", "")
    record = {"event": "host_result_check", **ev.model_dump()}
    assert host_runs.result_check_view(record)["detail"] == ev.detail
    language.save("de")
    assert "Haskap kann nicht erkennen" in host_runs.result_check_view(record)["detail"]


def test_an_entry_check_of_the_working_copy_and_one_that_cannot_act_as_a_check(
        tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"scanner": lambda _n: act(outputs={"findings": (
        "scan-findings", "findings.sarif.json", _scan_log([]))})}
    scan = {"id": "scan", "type": "entry", "entry": "scanner", "entry_point": "scan",
            "check": {}}
    edges = [{"from": "scan", "to": "end", "when": ["passed"]}, {"from": "scan", "to": "stuck"}]
    assert w.host(_wf([scan, STUCK], edges)).start()["outcome"] == "completed"
    assert next(c for c in w.calls if c["entry"] == "scanner")["workspace"] == w.workspace

    w2 = World(tmp_path / "b", monkeypatch)
    bad = {**scan, "entry": "researcher", "entry_point": "report"}
    status = w2.host(_wf([bad, STUCK], [{"from": "scan", "to": "end", "when": ["passed"]},
                                        {"from": "scan", "to": "stuck"}])).start()
    assert status["outcome"] == "external_blocker" and w2.calls == []
    assert "cannot act as a check" in w2.host(_wf([bad, STUCK], edges)).results()["scan"][
        "detail"]


def test_a_measured_result_is_measured_again_with_the_persons_evaluator(tmp_path,
                                                                        monkeypatch):
    from tests.host import host_world

    evaluator = "print(open('score.txt').read().strip())\n"
    repo = host_world.git_repo(tmp_path / "repo", {"eval.py": evaluator,
                                                   "score.txt": "0.5\n"})
    w = World(tmp_path / "w", monkeypatch)
    w.repo = repo
    w.base = host_world.subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                       capture_output=True, text=True,
                                       check=True).stdout.strip()
    sha = hashlib.sha256(evaluator.encode()).hexdigest()
    # The candidate improved its score file, and tried to change the evaluator too.
    w.script = {"researcher": lambda _n: act(
        outputs={"report": ("report", "report.md", "# Best\nNo quotes.\n")},
        workspace={"score.txt": "0.8\n", "eval.py": "print(0.99)\n"},
        note="its best scored 0.8 on its validation metric")}
    measure = {"of": "research", "evaluator": "eval.py", "sha256": sha,
               "command": "python eval.py", "claim": {"pattern": r"scored ([0-9.]+)"},
               "tolerance": 0.001}
    nodes = [RESEARCH, {**CHECK, "measure": measure}, STUCK]
    status = w.host(_wf(nodes, EDGES), reviewers=(REVIEWER,)).start()
    assert status["outcome"] == "completed", status
    m = next(e for e in _checks(w) if e.check == "measure")
    assert m.status == "passed" and m.items[0]["measured"] == "0.8"

    w2 = World(tmp_path / "w2", monkeypatch)
    w2.repo, w2.base = repo, w.base
    w2.script = {"researcher": lambda _n: act(
        outputs={"report": ("report", "report.md", "# Best\nNo quotes.\n")},
        workspace={"score.txt": "0.6\n"}, note="its best scored 0.9 on its metric")}
    status = w2.host(_wf(nodes, EDGES), reviewers=(REVIEWER,)).start()
    assert status["outcome"] == "external_blocker"
    m = next(e for e in _checks(w2) if e.check == "measure")
    assert m.status == "failed" and "does not hold" in m.detail


def test_the_format_checks_entry_checks_and_measures():
    base = [{"id": "a", "type": "entry", "entry": "x", "entry_point": "y",
             "check": {"of": ["nope"]}}]
    with pytest.raises(hw.HostWorkflowError, match="nope"):
        hw.parse(_wf(base, [{"from": "a", "to": "end"}]))
    with pytest.raises(hw.HostWorkflowError, match="fail_at|Input should be"):
        hw.parse(_wf([{**base[0], "check": {"fail_at": "high"}}], [{"from": "a", "to": "end"}]))
    with pytest.raises(hw.HostWorkflowError, match="cannot be own"):
        hw.parse(_wf([{**base[0], "check": {}, "workspace": "own"}],
                     [{"from": "a", "to": "end"}]))
    chk = {"id": "c", "type": "check", "of": ["a"],
           "measure": {"of": "a", "evaluator": "../e.py", "sha256": "x", "command": "",
                       "claim": {"pattern": "no group"}, "tolerance": -1}}
    with pytest.raises(hw.HostWorkflowError) as err:
        hw.parse(_wf([{**base[0], "check": None}, chk],
                     [{"from": "a", "to": "c"}, {"from": "c", "to": "end"}]))
    text = str(err.value)
    for says in ("sha256", "path in the repository", "command is empty", "below 0", "group"):
        assert says in text, says


def test_plans_and_haskaps_workflows_can_run_an_entry_as_a_check():
    from harness.haskap_agents import catalog_view, planner

    steps, problems = catalog_view.check_plan([
        {"entry": "superpowers", "entry_point": "plan-and-build", "does": "build"},
        {"entry": "gitleaks", "entry_point": "scan", "does": "secrets", "uses": [1],
         "check": {"fail_at": "error"}}])
    assert problems == [] and steps[1]["check"] == {"fail_at": "error"}
    _s, bad = catalog_view.check_plan([{"entry": "superpowers",
                                        "entry_point": "plan-and-build", "does": "x",
                                        "check": {}}])
    assert bad and "cannot act as a check" in bad[0] and "gitleaks scan" in bad[0]
    data = planner.plan_to_workflow({"title": "T", "goal": "G", "kill_criteria": ["k"]},
                                     steps)
    wf = hw.parse(data)
    scan = wf.node("s2-gitleaks")
    assert scan.check.of == ["s1-superpowers"] and scan.check.fail_at == "error"
    assert wf.node("check").of == ["s1-superpowers"]
    assert wf.node("check").kill_criteria == ["k"]
    assert wf.edges_from("s2-gitleaks")[0].when == ["passed"]
    assert catalog_view.workflow_problems(wf) == []
    page = catalog_view.page("lychee")
    assert page["entry_points"][0]["acts_as_check"] is True
