# tests/ui/test_entry_run_chat.py
# Purpose: Checks what a run page's Chat and Workflow tabs ask of the UI server, signed in as the
#   owner (harness.ui.host_runs): GET .../graph draws the run's workflow with each step's state
#   and what it made; an @mention of an agent asks Haskap to put it in after a step (POST
#   .../propose), which the person approves or not (POST .../proposal); Approve puts it in the
#   run's workflow as a reviewer that may send the work back at most twice, never while the run
#   is running, and never after a step that has run already; Not now leaves the workflow as it was.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os

from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_entry_start import _waiting, ready  # noqa: F401 - the fixture


def _wf(d) -> dict:
    return json.loads((d / "host" / "workflow.json").read_text(encoding="utf-8"))


def test_the_live_graph_has_each_steps_state(ui, ready):  # noqa: F811
    state, _started = ready
    _waiting(state.host_runs_root, "host-g1")
    status, g = call(ui, "GET", "/api/entry-runs/host-g1/graph")
    assert status == 200, g
    by = {n["id"]: n for n in g["nodes"]}
    # gitleaks' own steps, from its live signals (none seen in this stand-in run: not reached).
    own = {o["id"]: o["state"] for o in by["wf:run"]["own"]}
    assert own["findings"] == "not_reached", own
    assert by["wf:approve"]["state"] == "waiting" and by["wf:check"]["state"] == "completed"
    assert by["wf:out"]["state"] == "planned"
    status, _ = call(ui, "GET", "/api/entry-runs/host-nope/graph")
    assert status == 404


def test_a_proposal_to_put_an_agent_in_and_its_answers(ui, ready):  # noqa: F811
    state, _started = ready
    d = _waiting(state.host_runs_root, "host-p1")
    before = _wf(d)
    status, out = call(ui, "POST", "/api/entry-runs/host-p1/propose", {"handle": "nobody"})
    assert status == 400 and "@nobody" in out["error"]
    status, out = call(ui, "POST", "/api/entry-runs/host-p1/propose",
                       {"handle": "critic", "text": "@critic look at the findings"})
    assert status == 201, out
    p = out["proposal"]
    assert p["status"] == "open" and p["name"] == "Critic" and p["after"] == before["nodes"][0]["id"]
    status, got = call(ui, "GET", "/api/entry-runs/host-p1/proposal")
    assert status == 200 and [x["id"] for x in got["proposals"]] == [p["id"]]
    # Not now: closed, and the workflow is as it was.
    status, out = call(ui, "POST", "/api/entry-runs/host-p1/proposal", {"id": p["id"], "decision": "not_now"})
    assert status == 200 and out["proposal"]["status"] == "not_now" and _wf(d) == before
    status, out = call(ui, "POST", "/api/entry-runs/host-p1/proposal", {"id": p["id"], "decision": "approve"})
    assert status == 400
    # Approve: the Critic goes in after the step, and may send its work back at most twice.
    _, out = call(ui, "POST", "/api/entry-runs/host-p1/propose", {"handle": "critic", "text": "again"})
    q = out["proposal"]
    status, out = call(ui, "POST", "/api/entry-runs/host-p1/proposal", {"id": q["id"], "decision": "maybe"})
    assert status == 400
    status, out = call(ui, "POST", "/api/entry-runs/host-p1/proposal", {"id": q["id"], "decision": "approve"})
    assert status == 200 and out["proposal"]["status"] == "approved", out
    wf = _wf(d)
    node = next(n for n in wf["nodes"] if n["id"] == out["proposal"]["node"])
    assert node["type"] == "agent" and node["label"] == "Critic" and "again" in node["task"]
    # (Its completion goes to the Critic; its failure still goes where it went.)
    onward = {e["to"] for e in wf["edges"] if e["from"] == q["after"] and "completed" in (e.get("when") or [])}
    assert onward == {node["id"]}, wf["edges"]
    assert {e["to"] for e in wf["edges"] if e["from"] == q["after"] and not e.get("when")} == {
        e["to"] for e in before["edges"] if e["from"] == q["after"] and not e.get("when")}
    assert len(wf["nodes"]) == len(before["nodes"]) + 1


def test_no_agent_goes_in_while_running_or_after_a_step_that_ran(ui, ready, monkeypatch):  # noqa: F811
    from harness.ui import host_runs

    state, _started = ready
    d = _waiting(state.host_runs_root, "host-p2")
    before = _wf(d)
    first = before["nodes"][0]["id"]
    st = json.loads((d / "host" / "status.json").read_text(encoding="utf-8"))
    (d / "host" / "status.json").write_text(json.dumps({**st, "trail": [first, "check"]}), encoding="utf-8")
    _, out = call(ui, "POST", "/api/entry-runs/host-p2/propose", {"handle": "critic"})
    status, out = call(ui, "POST", "/api/entry-runs/host-p2/proposal",
                       {"id": out["proposal"]["id"], "decision": "approve"})
    assert status == 200 and out["proposal"]["status"] == "refused", out
    assert "has run already" in out["proposal"]["why"] and _wf(d) == before
    # While it runs (its process alive, the host driving it): pause it first.
    (d / "host" / "live.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    monkeypatch.setattr(host_runs, "_drives", lambda pid, run_id: True)
    _, out = call(ui, "POST", "/api/entry-runs/host-p2/propose", {"handle": "critic"})
    status, out = call(ui, "POST", "/api/entry-runs/host-p2/proposal",
                       {"id": out["proposal"]["id"], "decision": "approve"})
    assert status == 409 and "pause it first" in out["error"] and _wf(d) == before


# A note from the Chat goes to one of the run's own steps: the one named, else the next still to
# run; never to one of Haskap's checks (its reviewers take no note from the person); and none
# when every step has run.
def test_a_note_goes_to_a_step_of_the_run_never_to_a_check(ui, ready):  # noqa: F811
    state, _started = ready
    d = _waiting(state.host_runs_root, "host-n1")
    first = _wf(d)["nodes"][0]["id"]
    for step in ("", "check-security-review", "check", first):
        status, out = call(ui, "POST", "/api/entry-runs/host-n1/steer", {"text": "Mind the tests.", "step": step})
        assert status == 202 and out["note"]["step"] == first, (step, out)
    st = json.loads((d / "host" / "status.json").read_text(encoding="utf-8"))
    (d / "host" / "status.json").write_text(json.dumps({**st, "trail": [first, "check"]}), encoding="utf-8")
    status, out = call(ui, "POST", "/api/entry-runs/host-n1/steer", {"text": "Mind the tests."})
    assert status == 409 and "no step is left" in out["error"]
