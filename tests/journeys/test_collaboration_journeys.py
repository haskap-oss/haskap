# tests/journeys/test_collaboration_journeys.py
# Purpose: Runs Collaborate and Compete end to end through the real sandbox on provider stand-ins.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import shutil

import pytest

from harness.runtime import confine, sandbox
from harness.workflow import definition as wf

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


def test_collaborate_and_compete_run_end_to_end_on_stand_ins(tmp_path, monkeypatch):
    from pathlib import Path

    from harness.github import auth
    from harness.github import client as gh_client
    from harness.ui import reader
    from tests.support import standin

    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "scripts"))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
                 "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    import demo_walkthrough

    switches = standin.switches_dir("collaboration", tmp_path.name)
    ui = standin.start_ui(tmp_path, switches, scenario="walkthrough")
    try:
        auth.save_token(standin.TOKEN)
        assert ui["state"].github_select(standin.FULL)["ok"]
        state = ui["state"]
        runs = {}
        for name, stack, builders in (
                ("collaborate", ["implement-collaborate", "independent-review"], 1),
                ("compete", ["prepare", "implement-compete", "independent-review"], 2)):
            conv = demo_walkthrough._conversation(state, "Count a partial last page", f"req-{name}")
            on = demo_walkthrough._switched(ui, conv, *(("delegate",) if name == "collaborate" else ()))
            try:
                runs[name] = demo_walkthrough._run(state, conv, f"req-{name}", builders=builders,
                                                   stack=stack)
            finally:
                for path in on:
                    path.unlink()

        for name, run_id in runs.items():
            run_dir = state.runs_root / run_id
            saved = wf.load_saved(run_dir)
            assert saved["stack"]["components"][0 if name == "collaborate" else 1] == f"implement-{name}"
            assert reader.integrity_of(run_dir)["state"] == "passed"
            audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]
            assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] == ["awaiting_approval"]
            if name == "collaborate":
                assert any(e["event"] == "blueprint_condition" and e["met"]
                           for e in audit), "the lead integrated a helper"
            else:
                assert len([e for e in audit if e["event"] == "build"]) >= 2
    finally:
        standin.stop_runs(ui)
        ui["httpd"].shutdown()
        ui["httpd"].server_close()
        shutil.rmtree(switches, ignore_errors=True)
