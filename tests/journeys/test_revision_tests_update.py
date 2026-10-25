# tests/journeys/test_revision_tests_update.py
# Purpose: Checks that a revision whose plan names an acceptance test to update has the test
#   engineer update exactly that test (and add tests for the criteria assessed again) before the
#   builder, keeping every other acceptance test as the run revised had it.
# Used by: pytest (scripts/run_tests.py collects it).
# The world is tests/support/standin.py's (the real UI server and the sandboxed runs it starts,
# the models scripted by role and by the person's feedback). One task runs with test design,
# then its candidate receives Request changes naming the empty-list acceptance test.

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
XDG = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")
EMPTY = "tests/test_acceptance.py::test_an_empty_list_has_no_pages"
PARTIAL = "tests/test_acceptance.py::test_a_partial_last_page_counts"
FEEDBACK = ("Refuse a per_page below 1 with ValueError, and update the acceptance test for an "
            "empty list.")


# Returns: the audit rows of run_dir.
def _rows(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# Returns: the rows of run_dir whose event is name.
def _of(run_dir: Path, name: str) -> list[dict]:
    return [e for e in _rows(run_dir) if e.get("event") == name]


# Waits until pred() is true, or fails after timeout seconds naming what.
def _wait(pred, what: str, timeout: float = 900.0):
    end = time.monotonic() + timeout
    while True:
        got = pred()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.5)


# Module fixture: the stand-in UI, one task run with test design to a candidate awaiting
# approval, and its revision after FEEDBACK. Yields the UI dict with "pdir", "cdir" and "view".
@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from harness.github import auth
    from harness.github import client as gh_client
    from harness.record import taken_up_candidate
    from tests.support import standin
    from tests.support.github_world import post

    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    data = tmp_path_factory.mktemp("revision-tests")
    switches = standin.switches_dir("revision-tests", data.name)
    with pytest.MonkeyPatch.context() as mp:
        import os

        for name in (*XDG, "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER",
                     "HASKAP_JOURNEY_BARE", "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_BLOCK",
                     "HASKAP_JOURNEY_REVISION_HOLD", "HASKAP_JOURNEY_REVISION_PLAN_HOLD"):
            mp.setenv(name, os.environ.get(name, ""))
        mp.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
        ui = standin.start_ui(data, switches)
        try:
            state = ui["state"]
            auth.save_token(standin.TOKEN)
            assert state.github_select(standin.FULL)["ok"]
            conv = demo_walkthrough._conversation(state, "Count a partial last page in "
                                                         "total_pages", "revt")
            parent = demo_walkthrough._run(state, conv, "revt", builders=1,
                                           stack=demo_walkthrough.TESTS_FIRST)
            state.started[parent].process.wait(timeout=300)
            pdir = state.runs_root / parent
            c = taken_up_candidate.judged(_rows(pdir))
            _, out = post(ui, f"/api/run/{parent}/git/request-changes", {
                "candidate_id": c["candidate_id"], "candidate_commit": c["commit"],
                "candidate_tree": c["tree"], "feedback": FEEDBACK, "request_id": "t-1"})
            assert out["ok"] and out["revision_start"]["started"], out
            view = _wait(lambda: (v := state.revision_view(parent)) and v.get("phase") in (
                "ready", "failed", "stopped") and v, "the revision")
            cdir = state.runs_root / view["child_run_id"]
            state.started[view["child_run_id"]].process.wait(timeout=300)
            yield {**ui, "pdir": pdir, "cdir": cdir, "view": view}
        finally:
            standin.stop_runs(ui)
            ui["httpd"].shutdown()
            ui["httpd"].server_close()
            shutil.rmtree(switches, ignore_errors=True)


# The test engineer updates exactly the named acceptance test, before the builder, adds a test
#   file for the criterion assessed again, and keeps the other test byte for byte; the revised
#   candidate is measured with the updated tests and passes them.
def test_the_named_acceptance_test_is_updated_and_the_others_kept(world):
    pdir, cdir, view = world["pdir"], world["cdir"], world["view"]
    assert view["phase"] == "ready", view
    assert view["plan"]["tests_to_update"] == [EMPTY]
    [upd] = _of(cdir, "revision_tests_updated")
    assert upd["rejected"] == "", upd
    assert (upd["updated"], upd["kept"]) == ([EMPTY], [PARTIAL])
    assert upd["added"] == ["tests/test_acceptance_per_page.py"]
    [old] = _of(pdir, "acceptance_tests")
    [new] = _of(cdir, "acceptance_tests")
    assert new["revised"] is True and new["commit"] == upd["commit"] != old["commit"]
    assert sorted(new["files"]) == ["tests/test_acceptance.py",
                                    "tests/test_acceptance_per_page.py"]
    copy = Path(_of(cdir, "working_copy")[0]["path"])

    # Returns: the source of test function name in file at commit.
    def source(commit, name):
        text = subprocess.run(["git", "-C", str(copy), "show", f"{commit}:tests/test_acceptance.py"],
                              capture_output=True, text=True, check=True).stdout
        return text.split(f"def {name}")[1].split("\n\n\n")[0]

    assert source(old["commit"], "test_a_partial_last_page_counts") == \
        source(new["commit"], "test_a_partial_last_page_counts")
    assert "total_pages([], 5)" in source(new["commit"], "test_an_empty_list_has_no_pages")
    rows = _rows(cdir)
    order = [e["event"] for e in rows]
    assert order.index("revision_tests_updated") < order.index("build")
    spans = [json.loads(x) for x in (cdir / "spans.jsonl").read_text().splitlines() if x.strip()]
    te = [sp for sp in spans if sp.get("role") == "test_engineer" and not sp.get("tool_name")]
    assert len(te) == 1 and "Update only these tests:" in (te[0].get("prompt") or "")
    [run] = [e for e in rows if e["event"] == "acceptance_tests_run"]
    assert run["results"] and set(run["results"].values()) == {"passed"}, run["results"]
