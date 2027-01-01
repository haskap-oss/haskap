# tests/ui/test_workflow_files.py
# Purpose: Checks Export all workflows and Import a workflow (harness.ui.agents_page): one file of
#   the workflows the Workflows tab lists, in the plan workflow's own haskap-host/1 format; an
#   import checked strictly by Haskap's own workflow check before anything is written; and that
#   neither a saved nor an exported workflow ever holds what a run sets (a step's model,
#   machine or tests, its reviewers' models) or a project's notes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The stores are the test's own (tests/conftest.py gives each test its config dir); the plans'
# conversations are replaced by none, so only the workflows named here are listed.

from __future__ import annotations

import copy
import json

import pytest

from harness.haskap_agents import planner
from harness.record import saved_workflows as sw
from harness.ui import agents_page as ap
from tests.ui.test_plan_graph import OWN

# OWN with what a run sets on its steps: models, a machine, tests, reviewers' models, notes.
WITH_RUN = copy.deepcopy(OWN)
WITH_RUN["nodes"][0].update(model="anthropic/claude-opus-5", machine="local", notes="Our notes.")
WITH_RUN["nodes"][2]["model"] = "openai/gpt-5.6-sol"
WITH_RUN["nodes"][3].update(reviewers=["openai/gpt-5.6-sol"], tests="pytest -q",
                            fail_to_pass=["test_x"])


@pytest.fixture(autouse=True)
def no_plans(monkeypatch):
    monkeypatch.setattr(planner, "listing", lambda *a, **k: [])


# Returns: the import answer for a file holding ``workflows`` (and ``extra`` keys).
def _import(workflows, confirm=False, **extra):
    return ap.import_workflows({"file": {"format": ap.WORKFLOWS_FORMAT, "version": 1,
                                         "workflows": workflows, **extra}, "confirm": confirm})


def _run_only_keys(doc):
    return [(n["id"], k) for n in doc["nodes"] for k in sw.RUN_ONLY if k in n]


# The preview writes nothing and says what a run sets is left out; Import keeps the workflow
# without it, and the Workflows tab lists it with its steps, checks and graph.
def test_an_import_is_previewed_then_kept_without_what_a_run_sets():
    status, pre = _import([WITH_RUN])
    assert status == 200 and pre["preview"]["names"] == ["Build and scan until clean"], pre
    left = pre["preview"]["lines"][0]
    assert left.startswith("Left out, as a run sets them:") and "its model" in left and \
        "its project notes" in left and "the tests that must pass" in left, left
    assert ap.imported() == [], "a preview writes nothing"
    status, done = _import([WITH_RUN], confirm=True)
    assert status == 200 and [c["name"] for c in done["workflows"]] == ["Build and scan until clean"]
    [rec] = ap.imported()
    assert rec["id"].startswith("wi-") and _run_only_keys(rec["workflow"]) == []
    assert planner.checked(rec["workflow"])[2] == [], "what is kept is a workflow Haskap runs"
    [card] = ap.workflows(state=None)
    assert card["id"] == rec["id"] and card["by"] == "@you" and card["graph"]
    assert [s["name"] for s in card["steps"]] == ["superpowers", "gitleaks", "codex"], card
    assert card["checks"] == ["check"], card


# Export all workflows is one file of every listed workflow, without what a run sets (and says
# so); imported again, it gives the same workflows.
def test_export_all_workflows_leaves_out_what_a_run_sets_and_imports_again(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(ap, "_listed", lambda: [{"workflow": copy.deepcopy(WITH_RUN)}])
        out = ap.export_workflows(None)
    f = out["file"]
    assert "inputs" not in f
    assert (f["format"], f["version"], len(f["workflows"])) == (ap.WORKFLOWS_FORMAT, 1, 1)
    assert out["name"].endswith(".haskap-workflows.json")
    assert _run_only_keys(f["workflows"][0]) == [], f
    assert any("its machine" in x for x in out["left_out"]), out["left_out"]
    status, _ = ap.import_workflows({"file": f, "confirm": True})
    assert status == 200 and len(ap.imported()) == 1
    # A key in a step's words is not in the file, which says so.
    keyed = copy.deepcopy(OWN)
    next(n for n in keyed["nodes"] if n.get("task"))["task"] = "Sign in with ghp_" + "aB3d" * 9
    with monkeypatch.context() as patch:
        patch.setattr(ap, "_listed", lambda: [{"workflow": keyed}])
        told = ap.export_workflows(None)
    assert "aB3d" not in json.dumps(told) and told["left_out"] == [f"{keyed['name']}, what looked like a secret"]
    again = ap.export_workflows(None)["file"]["workflows"]
    assert [w["name"] for w in again] == ["Build and scan until clean"]
    assert again[0] == sw.strip_run_only(planner.checked(f["workflows"][0])[0])[0]


# Download workflow gives the plan's own workflow, as it would run, without a key in a step's words, and says so.
def test_download_workflow_has_no_secret_in_it():
    keyed = copy.deepcopy(WITH_RUN)
    step = next(n for n in keyed["nodes"] if n.get("task"))
    assert ap.download_workflow(keyed) == (200, {"file": WITH_RUN, "left_out": []})
    step["task"] = "Sign in with ghp_" + "aB3d" * 9 + " and go on"
    status, got = ap.download_workflow(keyed)
    assert status == 200 and got["left_out"] == ["what looked like a secret"] and "aB3d" not in json.dumps(got)
    task = next(n for n in got["file"]["nodes"] if n["id"] == step["id"])["task"]
    assert task.startswith("Sign in with [redacted") and task.endswith(" and go on")
    assert ap.download_workflow([])[0] == ap.download_workflow(None)[0] == 400


# Another window may change the list during export. Keep each workflow with the inputs
# it had when it was read, even if two workflows have the same name.
@pytest.mark.parametrize("change", ["reorder", "remove"])
def test_export_keeps_inputs_with_the_workflows_it_read(monkeypatch, change):
    from unittest.mock import Mock

    asks = [{"name": "Topic", "hint": "What to study", "default": "Orchards"}]
    rows = [{"workflow": {**OWN, "description": "First"}, "inputs": asks},
            {"workflow": {**OWN, "description": "Second"}, "inputs": []}]
    listing = Mock(side_effect=[rows, rows[::-1] if change == "reorder" else rows[1:]])
    monkeypatch.setattr(sw, "every", listing)
    exported = ap.export_workflows(None)["file"]
    assert [doc["description"] for doc in exported["workflows"]] == ["First", "Second"]
    assert exported["inputs"] == [asks, []]
    assert listing.call_count == 1


# A file that is not exactly a workflows file, a run's modifiers in it, or a workflow Haskap's
# check refuses: refused with the reason, and nothing written.
@pytest.mark.parametrize("why,body", [
    ("format", {"file": {"format": "haskap-agent", "version": 1, "workflows": [OWN]}}),
    ("version", {"file": {"format": ap.WORKFLOWS_FORMAT, "version": 2, "workflows": [OWN]}}),
    ("none", {"file": {"format": ap.WORKFLOWS_FORMAT, "version": 1, "workflows": []}}),
    ("modifiers", {"file": {"format": ap.WORKFLOWS_FORMAT, "version": 1, "workflows": [OWN],
                            "modifiers": [{"kind": "spread_reviewers"}]}}),
    ("in the workflow", {"file": {"format": ap.WORKFLOWS_FORMAT, "version": 1,
                                  "workflows": [{**OWN, "spread_reviewers": True}]}}),
    ("graph", {"file": {"format": ap.WORKFLOWS_FORMAT, "version": 1,
                        "workflows": [{**OWN, "start": "nowhere"}]}}),
    ("entry", {"file": {"format": ap.WORKFLOWS_FORMAT, "version": 1, "workflows": [
        {**OWN, "nodes": [{**OWN["nodes"][0], "entry": "no-such-entry"}, *OWN["nodes"][1:]]}]}}),
])
def test_a_file_that_is_not_exactly_a_workflows_file_is_refused_and_nothing_is_written(why, body):
    status, out = ap.import_workflows({**body, "confirm": True})
    assert status in (413, 422) and out["ok"] is False and out["problems"], (why, out)
    assert ap.imported() == [], why
    if why == "modifiers":
        assert out["problems"] == ["A workflows file cannot hold 'modifiers'."]
    if why == "in the workflow":
        assert "spread_reviewers" in out["problems"][0], out
