# tests/ui/test_git_state_views.py
# Purpose: Checks in Chrome that the run page says one Git state in one set of words: the run
#   header, the Activity entry, the Graph's status and the Approve tab's State agree for a
#   prepared commit, a pushed branch, a draft pull request, the same ready for review, then
#   merged; that the in-progress words after a reload are the operation actually running; and
#   that Mark ready for review and Merge show the server's own sentence, which is the one
#   recorded; and that Merge stays disabled, saying why, while GitHub does not show the
#   required checks and reviews.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over the published-run world (tests/support/github_world.py, signed
# in). Each operation is authorised through the UI's own route and its `harness publish
# --authorization` child is run in process against the stand-in GitHub (git_cmd), so every
# commit, push, pull request and merge is real git in the bare repository.

from __future__ import annotations

import json
import subprocess
import time

import pytest

from harness.github import auth
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import FULL, TOKEN, approve_body, get, git_cmd

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

RUN = "run-1"

# Reads, from the page, the header's headline, the Activity entries, the Graph's status and the
# Approve tab's State, waiting (up to 30 s each) for the words WANT to appear in each.
VIEWS = """const want = WANT, wait = async (f, ok) => { try { await until(() => ok(f()), 30000); } catch (e) {} return f(); };
  const text = s => [...document.querySelectorAll(s)].map(x => x.textContent.trim());
  location.hash = '#run/RUN/activity';
  const head = await wait(() => (document.querySelector('[data-part=run-headline]') || {}).textContent || '', t => t.includes(want.head));
  const activity = await wait(() => text('#panel-activity li.tl .tl-what'), t => t.includes(want.words));
  location.hash = '#run/RUN/graph';
  const graph = await wait(() => (document.querySelector('#panel-graph [data-part=graph-status] .g-chip') || {}).textContent || '', t => t.trim() === want.words);
  location.hash = '#run/RUN/approve';
  const approve = await wait(() => (document.querySelector('[data-part=pub-state] .v') || {}).textContent || '', t => t === want.words);
  const link = text('[data-part=run-summary] a.button.primary');
  return {head, activity, graph: graph.trim(), approve, link};"""


# Opens a signed-in Chrome page on the run's Activity tab.
# Returns: the Page.
def _open(ui, tmp_path, name="chrome"):
    from tests.support.browser import Page

    page = Page(tmp_path / name, 1280, 900)
    signin.open_signed_in(page, ui, f"/#run/{RUN}/activity")
    page.js("await until(() => document.querySelector('[data-part=run-headline]'), 60000); return 1")
    return page


# Authorises body through the UI's route and runs its child to the end.
# Returns: the route's answer.
def _do(ui, body):
    answer, code = git_cmd(ui, RUN, body)
    assert code == 0, answer
    return answer


# Returns: the page's four views of the run, waiting for words (and head in the headline).
def _views(page, words, head):
    js = VIEWS.replace("WANT", json.dumps({"words": words, "head": head})).replace("RUN", RUN)
    return page.js(js, timeout=200)


# Each Git state is said alike by the header, Activity, the Graph and the Approve tab: the
# header frames it ("Approved: ..."), the other three name it in the same words, and the header's
# link opens a draft only while the pull request is one.
def test_the_header_activity_graph_and_approve_agree_for_each_state(ui, tmp_path):
    auth.save_token(TOKEN)
    tip, fake = ui["world"]["tip"], ui["fake"]
    seen = {}
    page = _open(ui, tmp_path)
    try:
        prepared = _do(ui, approve_body(ui, RUN, tip, op="prepare_commit", head_branch=""))
        final = prepared["final_commit"]
        seen["prepared"] = _views(page, "Commit prepared locally", "Approved: commit prepared locally, not pushed")
        _do(ui, approve_body(ui, RUN, tip, op="push_branch", final_commit=final))
        seen["pushed"] = _views(page, f"Pushed to branch haskap/{RUN}",
                                f"Approved: pushed to branch haskap/{RUN}, no pull request")
        _do(ui, approve_body(ui, RUN, tip, branch_mode="existing", expected_remote_head=final,
                             final_commit=final))
        get(ui, f"/api/run/{RUN}/git/status")
        seen["draft"] = _views(page, "Draft pull request #1 opened",
                               "Approved: draft pull request #1 opened, not merged")
        fake.check_runs[final] = [{"name": "ci", "status": "completed", "conclusion": "failure"}]
        _do(ui, {"operation": "mark_ready", "confirm": True, "repo": FULL, "pr_number": 1,
                 "final_commit": final})
        get(ui, f"/api/run/{RUN}/git/status")
        seen["ready"] = _views(page, "Pull request #1 ready for review",
                               "Approved: pull request #1 ready for review, not merged")
        fake.check_runs[final] = [{"name": "ci", "status": "completed", "conclusion": "success"}]
        get(ui, f"/api/run/{RUN}/git/status")
        _do(ui, {"operation": "merge_pr", "confirm": True, "repo": FULL, "pr_number": 1,
                 "final_commit": final, "merge_method": "merge"})
        seen["merged"] = _views(page, "Pull request #1 merged", "Pull request #1 merged on GitHub")
        assert not page.errors, page.errors
    finally:
        page.close()
    words = {"prepared": "Commit prepared locally", "pushed": f"Pushed to branch haskap/{RUN}",
             "draft": "Draft pull request #1 opened", "ready": "Pull request #1 ready for review",
             "merged": "Pull request #1 merged"}
    for state, w in words.items():
        v = seen[state]
        assert w.lower() in v["head"].lower(), (state, v)
        assert w in v["activity"], (state, v)
        assert v["graph"] == w and v["approve"] == w, (state, v)
    assert "draft" not in v["head"].lower() and "Merged" not in seen["ready"]["head"], seen
    assert seen["draft"]["link"] == ["Open draft pull request #1"], seen["draft"]
    assert seen["ready"]["link"] == ["Open pull request #1"], seen["ready"]
    assert seen["merged"]["link"] == ["Open pull request #1"], seen["merged"]


# Stand-in for one spawned `harness publish --authorization` child: running until the test has
# run its argv in process.
class _Child:
    pid = 1

    # Not done yet.
    def __init__(self):
        self.done = False

    # None while running, 0 once done.
    def poll(self):
        return 0 if self.done else None


# While an operation runs, a page opened afresh (a reload: nothing chosen on it) says the
# operation the record names, in the header, on the Approve tab and in Activity: preparing the
# commit, not opening a draft pull request.
def test_the_in_progress_words_after_a_reload_are_the_operation_running(ui, tmp_path):
    from harness import cli
    from harness.github import client as gh_client

    auth.save_token(TOKEN)
    state, spawned = ui["state"], []
    state.spawn = lambda argv, **kw: spawned.append([list(argv), _Child()]) or spawned[-1][1]
    try:
        _, answer = state.git_authorize(RUN, approve_body(ui, RUN, ui["world"]["tip"], op="prepare_commit",
                                                          head_branch=""))
        assert answer["started"] is True, answer
        page = _open(ui, tmp_path, "after-reload")
        try:
            got = page.js("""location.hash = '#run/RUN/approve';
              const line = await until(() => document.querySelector('[data-part=in-flight]'), 30000);
              const head = document.querySelector('[data-part=run-headline]').textContent;
              location.hash = '#run/RUN/activity';
              await until(() => [...document.querySelectorAll('#panel-activity li.tl .tl-what')].length, 30000);
              return {line: (line.querySelector('[data-part=progress-words]') || line).textContent, op: line.dataset.operation, head,
                activity: [...document.querySelectorAll('#panel-activity li.tl .tl-what')].map(x => x.textContent)};""".replace("RUN", RUN))
            assert not page.errors, page.errors
        finally:
            page.close()
        [[argv, child]] = spawned
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(cli, "_config_for", lambda _args: ui["config"])
            mp.setattr(gh_client, "urllib_transport", ui["fake"])
            assert cli.main(argv[3:]) == 0
        child.done = True
    finally:
        state.spawn = subprocess.Popen
    assert got["op"] == "prepare_commit" and got["line"] == "Approval recorded. Validating candidate.", got
    # The header names the stage the record shows, never a later one.
    assert got["head"] == "Publishing: validating the candidate", got
    assert any(x.endswith("Preparing the approved commit") for x in got["activity"]), got
    assert not any("draft pull request" in x.lower() for x in [got["line"], got["head"], *got["activity"]]), got
    assert get(ui, f"/api/run/{RUN}/git/status?live=0")["git_state"] == "commit_prepared_locally"


# Mark ready for review and Merge show the server's preview sentence verbatim (not the page's
# own words), and the authorization recorded holds exactly that sentence.
def test_mark_ready_and_merge_show_and_echo_the_servers_sentence(ui, tmp_path):
    from harness import cli
    from harness.github import client as gh_client

    auth.save_token(TOKEN)
    tip, fake = ui["world"]["tip"], ui["fake"]
    opened = _do(ui, approve_body(ui, RUN, tip))
    final = opened["final_commit"]
    state, spawned = ui["state"], []
    state.spawn = lambda argv, **kw: spawned.append([list(argv), _Child()]) or spawned[-1][1]

    # Runs the newest spawned child in process, against the stand-in GitHub.
    def run_child():
        deadline = time.monotonic() + 30
        while not spawned or spawned[-1][1].done:
            assert time.monotonic() < deadline, "the page started nothing"
            time.sleep(0.05)
        argv, child = spawned[-1]
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(cli, "_config_for", lambda _args: ui["config"])
            mp.setattr(gh_client, "urllib_transport", fake)
            assert cli.main(argv[3:]) == 0
        child.done = True

    page = _open(ui, tmp_path)
    try:
        ready = page.js("""location.hash = '#run/RUN/approve';
          const s = await until(() => document.querySelector('[data-part=mark-ready-sentence][data-source=server]'), 60000);
          await until(() => !document.getElementById('mark-ready').disabled, 30000);
          const said = s.textContent; document.getElementById('mark-ready').click(); return said;""".replace("RUN", RUN))
        run_child()
        fake.check_runs[final] = [{"name": "ci", "status": "completed", "conclusion": "success"}]
        merge = page.js("""lastLiveKey = 'an earlier answer'; await renderRun(view.id);
          await until(() => document.getElementById('merge') && !document.getElementById('mark-ready'), 60000);
          document.getElementById('merge-method-squash').click(); document.getElementById('merge-delete-branch').click();
          document.getElementById('ack-merge').click();
          const s = await until(() => { const x = document.querySelector('[data-part=merge-sentence][data-source=server]');
            return x && x.textContent.includes('by squash') && x.textContent.includes('deleted') && x; }, 30000);
          await until(() => !document.getElementById('merge').disabled, 30000);
          const said = s.textContent; document.getElementById('merge').click(); return said;""")
        run_child()
        assert not page.errors, page.errors
    finally:
        state.spawn = subprocess.Popen
        page.close()
    recorded = {a["operation"]: a["sentence"] for a in get(ui, f"/api/run/{RUN}/git/status?live=0")["authorizations"]}
    assert ready == "Mark draft PR #1 ready for review. Nothing is merged." == recorded["mark_ready"], (ready, recorded)
    assert merge == recorded["merge_pr"], (merge, recorded)
    assert merge.startswith(f"Merge pull request #1 on {FULL} into main by squash (\"Squash and merge\" on GitHub), "
                            f"only while its head is {final[:12]}"), merge
    assert fake.pulls[0]["draft"] is False and [m["method"] for m in fake.merges] == ["squash"]


# When GitHub does not show the required checks and reviews (a 403 "upgrade" answer), the page
# offers no acknowledgement: Merge stays disabled, and one line says why.
def test_merge_stays_disabled_and_says_why_while_github_does_not_show_a_precondition(ui, tmp_path):
    auth.save_token(TOKEN)
    fake = ui["fake"]
    opened = _do(ui, approve_body(ui, RUN, ui["world"]["tip"], draft=False))
    fake.check_runs[opened["final_commit"]] = [{"name": "ci", "status": "completed", "conclusion": "success"}]
    fake.upgrade = True
    page = _open(ui, tmp_path)
    try:
        got = page.js("""location.hash = '#run/RUN/approve';
          const line = await until(() => document.querySelector('[data-part=merge-unknown]'), 60000);
          document.getElementById('ack-merge').click();
          await until(() => document.querySelector('[data-part=merge-sentence][data-source=server]'), 30000);
          return {line: line.textContent, disabled: document.getElementById('merge').disabled};""".replace("RUN", RUN))
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["line"] == ("GitHub does not show the required checks or the required reviews; "
                           "Haskap does not merge without them."), got
    assert got["disabled"] is True and fake.merges == [], got
