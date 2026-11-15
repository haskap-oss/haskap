# tests/host/test_publish_routes.py
# Purpose: Checks the host run page's publishing routes (harness.ui.host_runs: GET and POST
#   /api/entry-runs/<id>/publish) over a host run whose change was approved, against the local
#   GitHub stand-in: the run's page says where publishing stands, each step is done only when
#   it is asked for and confirmed, a refusal says why and what to do with nothing sent, and
#   the pull request's merge preconditions are read from GitHub for the page.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.github import auth
from harness.ui import host_runs
from tests.host.test_host_jail import _bwrap_works
from tests.host.test_publish import _world
from tests.support.github_world import TOKEN

pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="the sandbox the tests run in cannot start here")


def test_the_run_page_publishes_step_by_step(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    monkeypatch.setattr(auth, "load_token", lambda: (TOKEN, "file"))
    state = SimpleNamespace(host_runs_root=w.root, github_git=g["git_base"],
                            _client=lambda: g["client"])
    code, v = host_runs.view(state, w.run_id)
    assert code == 200 and v["publish"]["github"] and v["publish"]["can"]["open_pr"], v
    p = v["publish"]
    # Not confirmed: nothing is done.
    code, out = host_runs.publish_step(state, w.run_id, {"action": "push", "commit": p["commit"]})
    assert code == 400 and "confirm" in out["error"] and not g["fake"].calls
    body = {"action": "open_pr", "confirm": True, "commit": p["commit"], "draft": False,
            "title": p["draft"]["title"], "body": p["draft"]["body"], "request_id": "page-1"}
    code, out = host_runs.publish_step(state, w.run_id, body)
    assert code == 200 and out["ok"] and out["words"] == "The pull request is open.", out
    assert out["publish"]["pr"]["number"] == 1 and out["publish"]["can"]["merge"]
    code, live = host_runs.publish_status(state, w.run_id, "merge")
    assert code == 200 and live["live"]["pr"]["number"] == 1
    assert {r["name"] for r in live["live"]["preconditions"]} >= {"open", "head", "ready",
                                                                 "conflicts", "method"}
    code, out = host_runs.publish_step(state, w.run_id, {**body, "action": "merge",
                                                         "method": "rebase",
                                                         "request_id": "page-2"})
    assert code == 200 and out["words"] == "Merged.", out
    code, v = host_runs.view(state, w.run_id)
    assert v["publish"]["merged"]["method"] == "rebase"
    # A run that is not one: nothing.
    assert host_runs.publish_step(state, "no-such-run", body)[0] == 404


def test_a_refused_step_says_why_and_sends_nothing(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    monkeypatch.setattr(auth, "load_token", lambda: (TOKEN, "file"))
    state = SimpleNamespace(host_runs_root=w.root, github_git=g["git_base"],
                            _client=lambda: g["client"])
    p = host_runs.view(state, w.run_id)[1]["publish"]
    code, out = host_runs.publish_step(state, w.run_id, {"action": "merge", "confirm": True,
                                                         "commit": p["commit"],
                                                         "method": "squash"})
    assert code == 409 and out["kind"] == "no_pr" and out["recovery"]
    monkeypatch.setattr(auth, "load_token", lambda: (None, "none"))
    code, out = host_runs.publish_step(state, w.run_id, {"action": "push", "confirm": True,
                                                         "commit": p["commit"]})
    assert code == 409 and "not connected" in out["error"]
    assert not any(m == "POST" for m, _ in g["fake"].calls)
