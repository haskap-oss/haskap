# tests/ui/test_try_again_once.py
# Purpose: Checks that Fix it and try again pressed several times starts one new round for the
#   run, and says so, instead of a round per press.
# Used by: pytest (scripts/run_tests.py collects it).
# relaunch is a stand-in that records the round it would start; nothing is launched.

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

from harness.ui import host_runs, run_finish

OLD = "host-20261123-111256-9f66f3"


def test_presses_start_one_round(tmp_path, monkeypatch):
    state = SimpleNamespace(host_runs_root=str(tmp_path))
    (tmp_path / OLD).mkdir()
    started = []

    def relaunch(state_, rid, **_kw):
        new = f"host-20261123-1115{len(started):02d}-aaaaaa"
        ui = tmp_path / host_runs.UI_DIR / new
        ui.mkdir(parents=True)
        (ui / "started.json").write_text(json.dumps({"again_of": rid, "at": time.time(),
                                                     "prepared": True}))
        started.append(new)
        return 202, {"run_id": new}

    monkeypatch.setattr(run_finish, "relaunch", relaunch)
    monkeypatch.setattr(host_runs, "view", lambda st, rid: (200, {"state": "starting"}))
    outs = []
    threads = [threading.Thread(target=lambda: outs.append(
        run_finish.act(state, OLD, {"action": "rerun"}))) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(started) == 1
    assert {o[1]["run_id"] for o in outs} == {started[0]}
    assert all(o[0] == 202 and o[1]["words"] for o in outs)
    assert sum(1 for o in outs if o[1].get("repeated")) == 2


def test_a_round_that_ended_can_be_tried_again(tmp_path, monkeypatch):
    state = SimpleNamespace(host_runs_root=str(tmp_path))
    ui = tmp_path / host_runs.UI_DIR / "host-20261123-111501-974926"
    ui.mkdir(parents=True)
    (ui / "started.json").write_text(json.dumps({"again_of": OLD, "at": time.time() - 600,
                                                 "prepared": True}))
    monkeypatch.setattr(host_runs, "view", lambda st, rid: (200, {"state": "ended"}))
    assert run_finish.live_again(state, OLD) == ""


def test_a_failure_carries_known_causes():
    from harness.ui import fix_hints

    f = {"reason": "Codex CLI cannot run this: Codex speaks OpenAI's Responses API, which this "
                   "connection's model does not.", "detail": ""}
    assert any("ChatGPT" in h for h in fix_hints.hints(f))
    osv = {"reason": "", "detail": "tls: failed to verify certificate: x509: OSStatus -26276"}
    assert any("certificate" in h for h in fix_hints.hints(osv))
    assert fix_hints.hints({"reason": "fine", "detail": ""}) == []


def test_no_test_command_is_named():
    from harness.ui import fix_hints

    f = {"reason": "", "detail": "required_check:tests: failed — the test command did not run "
         "the suite: no test command was given (the check's tests, or the run's --test-command)"}
    got = fix_hints.hints(f)
    assert len([h for h in got if "test command" in h]) == 1 and "npm test" in got[0]
