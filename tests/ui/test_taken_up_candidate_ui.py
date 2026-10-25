# tests/ui/test_taken_up_candidate_ui.py
# Purpose: Checks the Review and Approve tabs of a run that judged a candidate an earlier run
#   of its lineage built.
# Used by: pytest (scripts/run_tests.py collects it).
#
# In a real Chrome over the real UI server and the GitHub stand-in, signed in.
# The records are those of tests.github.test_taken_up_candidate_publish.lineage_world in
# its current shape (the gate names the branch and candidate_taken_up is recorded):
# run-0 built the candidate, run-1 judged it.
# The page shows the candidate, where it was built, its branch, its files and diff, and
# the normal approve control, never "This run produced no candidate"; approving starts
# the real `harness publish --authorization`, run here in process against the stand-in,
# which pushes the resolved commit's files with the approved message.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin).

from __future__ import annotations

import subprocess
import threading

import pytest

from harness.record import events
from tests.github.test_taken_up_candidate_publish import lineage_world
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import ROOT, TOKEN, TokenCheckingGitHub, get, git
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("taken-up-candidate-ui")

READ = """
  await until(() => document.getElementById('approve') && document.querySelector('.diffbar')
    && document.querySelector('[data-part=approve-sentence][data-source=server]'), 30000);
  // Approve says which candidate it is; Review holds its checks.
  return {title: document.querySelector('#panel-review .cand-title').textContent,
          taken: (document.querySelector('#panel-approve [data-part=cand-taken-up]') || {}).textContent || '',
          specialists: (document.getElementById('specialists') || {}).textContent || '',
          bar: document.querySelector('.diffbar').innerText,
          approve: [document.getElementById('approve').textContent, document.getElementById('approve').disabled],
          publish: document.querySelector('[data-part=approve-decision]').textContent,
          page: document.body.innerText};
"""


# Stand-in for the spawned publish process: poll() returns None until `done` is set,
# then 0.
class _Publisher:
    pid = 1
    done = False

    # Returns 0 once done is set, else None (still running).
    def poll(self):
        return 0 if self.done else None


# A UI server on a scratch port over the lineage world, wired to the token-checking
# GitHub stand-in and the world's clone, with a signed-in session.
# Yields: base, state, fake (the GitHub stand-in), world, config and session; shuts the
# server down afterwards.
@pytest.fixture
def served(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.ui import server

    # Its passing browser check, recorded in run-1 under the build's own id
    # ("candidate-a", not the loop candidate's id), on the candidate's commit.
    w = lineage_world(tmp_path, extra=(lambda commit: events.SpecialistChecked(
        ticket_id="T-1", round=7, stage="acceptance", role="browser_acceptance",
        profile="browser-acceptance@1", revision=commit, outcome="passed", authority="blocking",
        blocking=False, summary="All 3 assertions held.", candidate_id="candidate-a",
        assertions=[{"id": f"A{i}", "kind": "assert_text", "passed": True, "selector": "#total",
                     "expected": "3", "actual": "3"} for i in (1, 2, 3)],
        label="Browser acceptance"),))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": w["run_dir"].parent, "archive_root": tmp_path / "archive",
                "copy_root": w["copy"].parent})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    state = srv.RequestHandlerClass.state
    fake = TokenCheckingGitHub(w["bare"])
    state.github_api = "https://api.test"
    state.github_transport = fake
    state.github_git = w["git_base"]
    state.clones_root = tmp_path / "ui-clones"
    state.target_override = w["clone"]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "state": state, "fake": fake, "world": w, "config": config,
               "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# Saves a viewport screenshot once fonts are ready, when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if SHOTS.parts:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 200)); return 1")
        page.shot(SHOTS / name)


# Review and Approve show the taken-up round 7 candidate (built in run-0, verified in this
# run) with its branch, commit, diff, browser check and approve control; approving runs
# harness publish --authorization, which pushes that commit's files and opens the pull request.
def test_the_review_tab_presents_the_taken_up_candidate_and_approval_pushes_its_commit(
        served, tmp_path):
    from harness import cli
    from harness.github import auth
    from harness.github import client as gh_client
    from tests.support.browser import Page

    w = served["world"]
    auth.save_token(TOKEN)
    state, argv, child = served["state"], [], _Publisher()
    state.spawn = lambda a, **kw: argv.extend(a) or child
    page = Page(tmp_path / "chrome", 1280, 1100)
    try:
        signin.open_signed_in(page, served["base"], "/#run/run-1", session=served["session"])
        page.js("await until(() => document.getElementById('tab-approve'), 30000);"
                " document.getElementById('tab-approve').click(); return 1")
        got = page.js(READ)
        _shot(page, "review-taken-up-candidate-standin.png")
        page.js("document.getElementById('ack-read').click();"
                " document.querySelector('[data-part=approve-decision]').scrollIntoView();"
                " await until(() => !document.getElementById('approve').disabled, 30000); return 1")
        _shot(page, "review-approve-control-standin.png")
        page.js("document.getElementById('approve').click();"
                " await until(() => document.getElementById('approve') === null"
                " || document.getElementById('approve').textContent === 'Approval recorded'"
                " || document.querySelector('[data-part=approve-result] .problem'), 30000); return 1")
        assert "--authorization" in argv, "approving starts harness publish --authorization"
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(cli, "_config_for", lambda _args: served["config"])
            mp.setattr(gh_client, "urllib_transport", served["fake"])
            assert cli.main(argv[3:]) == 0
        child.done = True
        status = get(served, "/api/run/run-1/git/status?live=0")
        assert not page.errors, page.errors
    finally:
        state.spawn = subprocess.Popen
        page.close()

    assert "Round 7" in got["title"] and got["title"].endswith("Selected"), got["title"]
    # The earlier run by its name (one the list does not show: "an earlier run"), never its id.
    assert got["taken"].endswith(f"round 7 · built in an earlier run, verified in this run · commit "
                                 f"{w['commit'][:12]}"), got["taken"]
    assert got["bar"].startswith("1 file"), got["bar"]
    # Its checks, recorded under its build's id rather than the loop candidate's,
    # are shown with it.
    assert "Browser acceptance" in got["specialists"] and "All 3 assertions held" in got["specialists"]
    assert "This run produced no candidate" not in got["page"]
    assert got["approve"][0].startswith("Approve") and got["approve"][1] is True, got["approve"]
    # The approval named the resolved commit, and what was pushed is that commit's files
    # with the approved message, on the branch the sentence named.
    final = status["final_commit"]
    assert final["candidate_commit"] == w["commit"] and final["tree_equal"] is True, final
    head = git(w["bare"], "rev-parse", "refs/heads/" + status["branch"]["name"])
    assert head == final["sha"] == status["pr"]["head_sha"], status
    assert git(w["bare"], "rev-parse", head + "^{tree}") == w["tree"] == final["tree"]
    assert w["commit"][:12] in got["publish"] and status["branch"]["name"] in got["publish"], got["publish"]
