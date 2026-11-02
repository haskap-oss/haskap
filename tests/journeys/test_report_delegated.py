# tests/journeys/test_report_delegated.py
# Purpose: Checks that a report-only Delegated research and preparation runs as itself:
#   the planner's recommendation is kept, Start requires the Lead Researcher's
#   delegation, and the run delegates and ends with the report.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/planning/test_report_substitution.py imports it.
#
# The planner turn uses a stand-in answer (spec._ask replaced) for a report
# whose first criterion asks for delegated work; it is accepted at once and
# recommends [prepare-delegated] with no note of a conversion. Start (the setup
# page's own calls on the real UI server, the team from the recommendation)
# passes, and the definition requires the Lead Researcher's delegation. The run
# (the real sandboxed `harness run`, stand-in agents from the walkthrough
# scenario of tests/support/standin.py) has the Lead Researcher assign two
# questions to its helper, records the requirement met, and ends with the
# report and no build. Stand-in agents only.

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "pipeline.yaml"
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
XDG = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")

# A synthetic report task: two questions, a lead that splits them between
# helpers, nothing changed.
REPORT = {
    "id": "T-RD",
    "problem": "Report only; change nothing. Using only this repository, prepare a short "
               "brief: (1) how total_pages in src/paginate.py computes the page count, and "
               "(2) what an empty list and per_page below 1 must give. A lead researcher "
               "splits the two questions between research helpers and combines their answers.",
    "expected_files": [], "new_files": [], "protected_files": [],
    "definition_of_done": "1. One brief answers both questions, citing the lines it relies on. "
                          "2. The questions were split between research helpers.",
    "acceptance_criteria": [
        ("A lead researcher splits the two questions between research helpers and combines "
         "their answers into one brief"),
        "The brief answers both questions, citing the file and line each answer relies on"],
    "criteria_evidence": [{"id": "AC1", "verify_by": "records:delegation"},
                          {"id": "AC2", "verify_by": "review_only"}]}


# Returns: A SpecOut that is ready, with the REPORT ticket and a setup of stack with
#   delegation.
def report_answer(stack):
    from harness.agents.schemas import SpecOut

    return SpecOut.model_validate({
        "ready": True, "reply": "The brief is ready to prepare.", "ticket": REPORT,
        "setup": {"stack": stack, "delegation": True,
                  "verification": ["the delegation records", "reading the brief"]}})


# Runs one Task Planner turn through spec.advance with spec._ask answering answer and no
# planner chain.
# Returns: The session after the turn.
def planner_turn(monkeypatch, tickets: Path, repo: Path, answer):
    from harness.agents import spec as spec_mod
    from harness.config import load_config
    from harness.decide import spec_session

    cfg = load_config(CONFIG).model_copy(update={"repo_path": repo})
    session = spec_session.Session(session_id=spec_session.new_session_id(),
                                   objective=REPORT["problem"], repo_path=str(repo))
    spec_session.append(session, "human", REPORT["problem"])

    # Returns: (answer, None), as spec._ask does.
    async def ask(*a, session, **k):
        return answer, None

    monkeypatch.setattr(spec_mod, "_ask", ask)
    monkeypatch.setattr(spec_mod, "planner_chain", lambda s: [])
    return asyncio.run(spec_mod.advance(session=session, config=cfg, config_path=CONFIG,
                                        tickets_root=tickets))


# Creates a git repository with src/paginate.py in one commit.
# Returns: Its path.
def small_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "paginate.py").write_text(
        "def total_pages(items, per_page):\n    return len(items) // per_page\n")
    for cmd in (["init", "-q"], ["add", "-A"],
                ["-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True, capture_output=True)
    return repo


# Module-scoped fixture: the stand-in UI, the planner's turn for the report, Start as
# the page makes it (helper on Anthropic), and the run to its end when the check passes.
# Returns: The session, setup, check result, run (or None), UI state and XDG
#   environment.
# Side effects: Stops runs and the server and removes the switch directory afterwards.
@pytest.fixture(scope="module")
def journey(tmp_path_factory):
    import os
    import sys

    from harness.github import auth
    from harness.github import client as gh_client
    from harness.ui import reader
    from tests.support import standin

    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    data = tmp_path_factory.mktemp("report-delegated")
    switches = standin.switches_dir("report-delegated", data.name)
    with pytest.MonkeyPatch.context() as mp:
        for name in (*XDG, "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER"):
            mp.setenv(name, os.environ.get(name, ""))
        mp.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
        ui = standin.start_ui(data, switches, scenario="walkthrough")
        state = ui["state"]
        env = {k: os.environ[k] for k in XDG}
        try:
            auth.save_token(standin.TOKEN)
            assert state.github_select(standin.FULL)["ok"]
            # The planner's turn, written where the page reads conversations.
            s = planner_turn(mp, Path(state.tickets_root), small_repo(data),
                             report_answer(["prepare-delegated"]))
            # Start, as the page makes it: the team from the recommendation.
            setup = state.setup(s.session_id, 1)
            assert setup["ok"], setup
            params = setup["parameters"]
            # The helper on another model than its lead (GPT research).
            demo_walkthrough.chain(params, "research--research-helper",
                                   ("anthropic", "anthropic/claude-opus-5"))
            params = demo_walkthrough._limit_if_paid(state, params)
            checked = state.workflow_check(parameters=params, version=4)
            run = None
            if checked.get("ok"):
                run = state.start_run(ticket_path=Path(s.ticket_path).name,
                                      mode=checked["definition"]["mode"],
                                      workflow=checked["definition"],
                                      request_id="req-report-delegated-run")
                run_dir = state.runs_root / run["run_id"]
                demo_walkthrough._wait(lambda: (run_dir / "audit.jsonl").exists(), "the record")
                demo_walkthrough._wait(lambda: not reader.live_view(run_dir)["running"],
                                       "the run's end")
                state.started[run["run_id"]].process.wait(timeout=300)
            yield {"session": s, "setup": setup, "checked": checked, "run": run,
                   "state": state, "env": env}
        finally:
            standin.stop_runs(ui)
            ui["httpd"].shutdown()
            ui["httpd"].server_close()
            shutil.rmtree(switches, ignore_errors=True)


# Function-scoped fixture: the module's journey with this test's XDG directories pointed
# at it.
@pytest.fixture
def j(journey, monkeypatch):
    for k, v in journey["env"].items():
        monkeypatch.setenv(k, v)
    return journey


# Returns: The audit rows of run_dir whose event is name.
def _events(run_dir: Path, name: str) -> list[dict]:
    return [e for e in (json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()
                        if x.strip()) if e.get("event") == name]


# The planner's turn is ready without problems and recommends [prepare-delegated] with
# no conversion note.
def test_the_planner_turn_is_accepted_and_recommends_the_delegated_report_as_itself(j):
    s = j["session"]
    assert s.status == "ready" and s.ticket_path, [t.text for t in s.turns[-2:]]
    assert not s.problems, s.problems
    rec = s.recommendation
    assert rec["stack"] == ["prepare-delegated"], rec
    assert not any("Research from sources" in n for n in rec["notes"]), rec["notes"]


# Start passes with [prepare-delegated] as an investigate workflow that requires
# rnd_compare's delegation.
def test_start_passes_on_the_report_with_its_required_delegation(j):
    assert j["setup"]["stack"] == ["prepare-delegated"]
    checked = j["checked"]
    assert checked["ok"], [(p["path"], p["message"]) for p in checked.get("problems", [])]
    d = checked["definition"]
    assert d["workflow"]["kind"] == "investigate"
    assert d["stack"]["components"] == ["prepare-delegated"]
    assert set(d["stack"]["plan"]["delegation_required"]) == {"rnd_compare"}


# The run saved [prepare-delegated], met the Lead Researcher's delegation condition with
# two helpers on Anthropic, built nothing, and ended with report.md.
def test_the_run_executes_the_report_with_the_lead_s_delegation(j):
    run_dir = j["state"].runs_root / j["run"]["run_id"]
    saved = json.loads((run_dir / "workflow.json").read_text())
    assert saved["stack"]["components"] == ["prepare-delegated"]
    [cond] = _events(run_dir, "blueprint_condition")
    assert cond["role"] == "rnd_compare" and cond["met"], cond
    assert len(cond["helpers"]) == 2, cond
    assert all(h["model"] == "anthropic/claude-opus-5" for h in cond["helpers"]), cond
    # A report: no build, and the run ended with it.
    assert _events(run_dir, "build") == []
    [outcome] = _events(run_dir, "ticket_outcome")
    assert outcome["status"] == "awaiting_review", outcome
    assert (run_dir / "report.md").exists()
