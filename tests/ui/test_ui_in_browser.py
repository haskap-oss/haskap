# tests/ui/test_ui_in_browser.py
# Purpose: Checks the page as a real browser renders it at each step of the journey,
#   from sign-in to publishing.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_workflow_ui.py (page).
#
# The server tests prove the API answers; they cannot see a script error that leaves the
# page blank, or a card that never draws its approve button.
# These tests load the page in headless Chrome against the server wired to the stand-in
# GitHub (the ui and world fixtures of tests/support/github_world.py), let its fetches
# settle, and read the resulting DOM: the text a person would see. Skipped where no
# Chrome is installed.

from __future__ import annotations

import html
import re

import pytest

from harness.github import auth
from tests.support.browser import (  # noqa: F401 - the browser and its gate
    BROWSER_REQUIRED,
    CHROME,
)
from tests.support.github_world import TOKEN, publish_cmd

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]


# Loads the app in headless Chrome with --dump-dom and returns the rendered DOM and the
# console errors.
# Inputs: ui with "base" and, for a signed-in browser, "session" (tests.support.signin);
# fragment and query are added to the address; tmp_path is the Chrome profile directory.
# Returns: (DOM text with <script> and <style> removed and entities unescaped, list of
# logged error lines).
def page(ui, fragment="", tmp_path=None, query=""):
    url = ui["base"] + "/" + (f"?{query}" if query else "") + (f"#{fragment}" if fragment else "")
    if ui.get("session"):
        from tests.support import signin

        signin.signed_in_profile(tmp_path, ui)
    from tests.support import testroot

    # In its own group, stopped whole when it ends or times out.
    proc = testroot.run_in_group(
        [CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
         f"--user-data-dir={tmp_path}", "--virtual-time-budget=6000",
         "--enable-logging=stderr", "--v=0", "--dump-dom", url], timeout=90)
    errors = [ln for ln in proc.stderr.splitlines()
              if "Uncaught" in ln or ("CONSOLE" in ln and "error" in ln.lower())]
    # What is rendered, not what the page's own script says: the dump carries
    # the <script> and <style> source too, and every phrase the page *could*
    # show is in there. Asserting on the raw dump would pass for UI that was
    # never drawn.
    body = re.sub(r"<(script|style)\b.*?</\1>", "", proc.stdout, flags=re.DOTALL | re.IGNORECASE)
    body = html.unescape(body)
    assert "<script" not in body
    return body, errors


# What offers approval and what says a decision waits, by the page's own
# hooks rather than their wording: the approve button (its label names the chosen
# action, "Approve and open draft PR" by default), the "I have reviewed
# this change" box, the run's state on its status region and the sidebar's
# "waiting for you" group. Each is asserted present where it belongs
# (test_a_run_waiting_for_approval_...), so its absence elsewhere is not vacuous.
APPROVE_BUTTON = 'id="approve"'
READ_BOX = 'id="ack-read"'
AWAITING = 'data-state="awaiting_approval"'
WELCOME = 'data-part="welcome"'
PATCH = 'data-part="download-patch"'
WAITING_GROUP = 'class="hd needs"'


# The DOM's text as a person reads it: tags removed and white space collapsed.
def _words(dom):
    return " ".join(re.sub(r"<[^>]+>", " ", dom).split())


# Without a session the page offers only the email and password sign-in, even with an
# old startup link's `?key=`; with a session it shows the app.
def test_only_a_signed_in_browser_sees_the_app(ui, tmp_path, monkeypatch):
    dom, errors = page({"base": ui["base"]}, tmp_path=tmp_path / "a",
                       query="key=" + "k" * 32)
    assert 'id="signin-email"' in dom and 'id="signin-password"' in dom and 'id="signin-continue"' in dom
    assert "Continue with Google" not in dom
    assert WELCOME not in dom and "fix total" not in dom
    dom, errors = page(ui, tmp_path=tmp_path / "b")
    assert not errors, errors
    assert "Sign in to Haskap" not in dom
    assert WELCOME in dom


# The first visit shows the welcome with its three steps, connecting GitHub first, and
# promises no draft PR.
def test_first_visit_shows_the_three_steps_with_connect_first(ui, tmp_path):
    dom, errors = page(ui, tmp_path=tmp_path)
    assert not errors, errors
    assert WELCOME in dom
    for text in ("Connect GitHub", "Choose a repository", "Describe the task below",
                 "Then review the proposed setup and start."):
        assert text in dom, text
    assert "draft pull request" not in dom.split("<script")[0], "no promise of a draft PR on the first visit"


# A run waiting for approval shows its collapsed file list, the final checks, the
# approve button and read box, the run's own repository and the suggested branch as
# destination in the sentence of what approving does, and the server's eligibility state.
def test_a_run_waiting_for_approval_shows_the_change_the_checks_and_the_button(ui, tmp_path):
    auth.save_token(TOKEN)
    dom, errors = page(ui, "run/run-1", tmp_path=tmp_path)
    assert not errors, errors
    assert "Ready for review" in dom
    # The header is the state in one line; what was checked is the Review tab's summary.
    assert "Review the change, then approve a draft PR." not in dom and 'data-part="review-summary"' in dom
    # Files are listed collapsed: path, kind of change and counts; the lines
    # render when a file is opened (tests/execution/test_run_story.py opens them).
    assert "src/app.py" in dom and "Modified" in dom, "the file list did not render"
    assert "return sum(xs) + 1" not in dom, "a collapsed file rendered its lines"
    assert 'data-part="final-checks"' in dom and "Tests pass" in dom
    assert "Approve and open draft PR" in dom
    assert APPROVE_BUTTON in dom and READ_BOX in dom and AWAITING in dom and WAITING_GROUP in dom
    words = _words(dom)
    # The destination is the run's own repository, not whatever the UI's
    # target happens to be now, with the suggested branch and the base said in
    # the authorization text (Technical details) of what approving does.
    assert 'data-source="server"' in dom, "the authorization text is the server's preview"
    assert "to the new branch haskap/total-one-1 on acme/widgets, based on main" in words, words
    assert "open a draft pull request from haskap/total-one-1 into main" in words
    assert "Nothing is merged." in words
    # The page shows the server's one eligibility rule.
    from tests.support.github_world import get

    assert f'data-eligibility="{get(ui, "/api/run/run-1/live")["eligibility"]["state"]}"' in dom


# After publishing, the run reads as published with a link to the draft pull request and
# offers no approval.
def test_once_published_the_run_reads_as_done_with_a_link_to_the_pr(ui, tmp_path, monkeypatch):
    from harness import cli
    from harness.github import client as gh_client

    auth.save_token(TOKEN)
    monkeypatch.setattr(gh_client, "urllib_transport", ui["fake"])
    monkeypatch.setattr(cli, "_config_for", lambda args: ui["config"])
    assert publish_cmd("run-1", ui["world"]["tip"], ui) == 0
    dom, errors = page(ui, "run/run-1", tmp_path=tmp_path)
    assert not errors, errors
    assert "Draft pull request #1 opened" in dom and "Open draft pull request #1" in dom
    assert "https://github.test/acme/widgets/pull/1" in dom
    assert APPROVE_BUTTON not in dom and READ_BOX not in dom, "a published run still offers approval"
    assert 'data-state="published"' in dom


# A publish refused for missing write access shows the failure, the reason and what to
# change, and offers no approve button that could only fail the same way (Try again carries out
# the same approval once the token can push).
def test_a_failed_publish_shows_the_error_and_what_to_do(ui, tmp_path, monkeypatch):
    from harness import cli
    from harness.github import client as gh_client

    auth.save_token(TOKEN)
    monkeypatch.setattr(gh_client, "urllib_transport", ui["fake"])
    monkeypatch.setattr(cli, "_config_for", lambda args: ui["config"])
    ui["fake"].can_push = False
    assert publish_cmd("run-1", ui["world"]["tip"], ui) == 3
    dom, errors = page(ui, "run/run-1", tmp_path=tmp_path)
    assert not errors, errors
    words = _words(dom)
    assert "Publishing failed" in words and "did not finish: @octo cannot push to acme/widgets" in words, words
    assert "use a token with write access to this repository" in words, words
    assert APPROVE_BUTTON not in dom and 'name="apv-action"' not in dom, "no approval that cannot work"


# After publishing, nothing on the page says the run is waiting; it says who approved
# and which draft pull request was opened.
def test_after_publishing_nothing_on_the_page_still_says_it_is_waiting(ui, tmp_path, monkeypatch):
    from harness import cli
    from harness.github import client as gh_client

    auth.save_token(TOKEN)
    monkeypatch.setattr(gh_client, "urllib_transport", ui["fake"])
    monkeypatch.setattr(cli, "_config_for", lambda args: ui["config"])
    assert publish_cmd("run-1", ui["world"]["tip"], ui) == 0
    dom, errors = page(ui, "run/run-1", tmp_path=tmp_path)
    assert not errors, errors
    # The header: the Git state in one line, never "Merged".
    assert "Approved: draft pull request #1 opened, not merged" in dom and "Merged" not in dom
    assert "Waiting for your approval" not in dom and "Waiting for you" not in dom
    assert WAITING_GROUP not in dom and AWAITING not in dom and APPROVE_BUTTON not in dom
    words = _words(dom)
    assert "Approved by @octo" in words and "Draft pull request #1 opened" in words, words
    assert "State Draft pull request #1 opened" in words and "#1 on GitHub · draft" in words, words
    assert "your approval (not given)" not in dom


# When main has moved since the checks ran, the page says how far ahead it is and offers
# publishing anyway as a separate, explained decision.
def test_a_moved_default_branch_asks_for_a_separate_decision(ui, tmp_path):
    from tests.security.test_boundaries import _move_main

    auth.save_token(TOKEN)
    head = _move_main(ui["world"])
    dom, errors = page(ui, "run/run-1", tmp_path=tmp_path)
    assert not errors, errors
    assert "main has moved since the checks ran" in dom
    assert f"main is now at {head[:12]}, 2 commits ahead" in dom
    assert "Publish anyway, knowing the checks do not cover the combined change" in dom


# When the repository does not allow draft pull requests, the failed publish links to
# the pushed branch, shows the recovery once, and offers neither a retry nor approval.
def test_a_repository_without_drafts_offers_the_branch_not_a_useless_retry(ui, tmp_path, monkeypatch):
    from harness import cli
    from harness.github import client as gh_client

    auth.save_token(TOKEN)
    ui["fake"].drafts = False
    monkeypatch.setattr(gh_client, "urllib_transport", ui["fake"])
    monkeypatch.setattr(cli, "_config_for", lambda args: ui["config"])
    assert publish_cmd("run-1", ui["world"]["tip"], ui) == 3
    dom, errors = page(ui, "run/run-1", tmp_path=tmp_path)
    assert not errors, errors
    assert "Publishing failed" in dom and "Open the pushed branch on GitHub" in dom
    assert "Try again" not in dom and APPROVE_BUTTON not in dom, "no publish retry, and no approval"
    assert dom.count("open the PR on GitHub yourself") == 1, "the recovery is shown once"


# A run with an old archive schema opens as a record that cannot be approved, published
# or resumed.
def test_a_historical_trial_is_a_record_with_nothing_to_approve(ui, tmp_path):
    import json as _json

    from tests.support import audit_fixture as af

    run = ui["world"]["run_dir"].parent / "run-trial"
    af.write(run, af.build(), af.outcome("ready_for_pr"))
    (run / "archive.json").write_text(_json.dumps({"schema_version": af.events.SCHEMA}))
    dom, errors = page(ui, "run/run-trial", tmp_path=tmp_path)
    assert not errors, errors
    assert 'data-phase="record"' in dom
    assert "cannot be approved, published or resumed" in dom
    assert APPROVE_BUTTON not in dom and READ_BOX not in dom and AWAITING not in dom


# ------------------------------------------------- saved-record cases
#
# Two saved runs' shapes: one whose code checks, reviews and integrity passed in a
# repository with no GitHub origin, and one whose code checks and reviews passed but
# whose post-run checks recorded failures and no bound result, so its integrity is
# indeterminate (no GitHub origin either). Neither may read as ready for review or waiting for
# approval: every view reads the server's one eligibility rule
# (harness.ui.reader.eligibility).

NO_DESTINATION = "Change ready. No publishing destination configured."
INCOMPLETE = "Integrity evidence incomplete. Publication unavailable."
# Post-run findings recorded with no bound result after them.
UNBOUND_FINDINGS = [
    {"invariant": "stage-ceiling-unused", "detail": "stage 'build' has a configured ceiling of $2.50 "
     "and 1 of its model calls got an answer, but nothing was charged to it."},
    {"invariant": "pathguard-not-enforced", "detail": "builder (builder-openai) ran and made tool "
     "calls, but pathguard recorded no invocation under its conversation."},
    {"invariant": "span-without-grant", "detail": "2 spans carry no grant id (stages: ['build', "
     "'compare']), so the calls they made cannot be attributed."},
]


# Removes the origin remote from the world's clone, so the run has no publishing
# destination.
def _without_github_origin(ui):
    from tests.support.github_world import git

    git(ui["world"]["clone"], "remote", "remove", "origin")


# Returns the second line of run-1's row in the list as rendered ("<when> · <word>"; a run with no
# conversation is listed by its task).
# Errors: fails the test unless exactly one such row is found in the list.
def _sidebar(dom):
    listed = dom.split('id="list"', 1)[-1]
    rows = re.findall(r'data-id="run-1"[^>]*>.*?<div class="m">([^<]*)</div>', listed, re.DOTALL)
    assert len(rows) == 1, rows
    return rows[0]


# Reads run-1's standing from every server answer the page uses (the live view, the run
# view and the runs list).
# Returns: (the live view, a dict of each answer's phase, eligibility and summary
# label).
def _labels(ui):
    from tests.support.github_world import get

    live = get(ui, "/api/run/run-1/live")
    view = get(ui, "/api/run/run-1")
    row = next(r for r in get(ui, "/api/runs")["runs"] if r["run_id"] == "run-1")
    return live, {"live phase": live["phase"].get("label"), "live eligibility": live["eligibility"]["label"],
                  "summary": live["summary"]["head"] + ".", "view phase": view["phase"].get("label"),
                  "view eligibility": view["eligibility"]["label"], "row phase": row["phase"].get("label"),
                  "row eligibility": row["eligibility"]["label"]}


# A validated run in a repository with no GitHub origin reads "No publishing destination
# configured" in every answer and on the page, and is approved all the same: the Approve tab
# offers Approve beside Request changes, says that nothing is published and keeps the change to
# download. Publishing is still refused (no destination, or a forged one), so no publisher
# starts and nothing is pushed. Pressing Approve, at desktop and phone width, records the
# approval of that candidate (approved_locally), and the run then reads "Approved. Nothing
# published." with Request changes still offered.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_saved_record_a_validated_run_without_a_github_origin_is_approved_with_nothing_published(
        ui, tmp_path, monkeypatch, size):
    from harness import cli
    from harness.github import client as gh_client
    from harness.github.record import read_publication
    from tests.support import signin
    from tests.support.browser import Page
    from tests.support.github_world import get, git
    from tests.support.shots import shots_folder

    auth.save_token(TOKEN)
    _without_github_origin(ui)
    live, labels = _labels(ui)
    assert set(labels.values()) == {NO_DESTINATION}, labels
    assert live["integrity"]["state"] == "passed" and live["eligibility"]["state"] == "no_destination"
    assert live["phase"]["action"] == "approve" and live["phase"]["phase"] == "awaiting"
    assert live["eligibility"]["facts"] == {
        "code": "passed", "integrity": "passed",
        "publishing": "Not available: this repository has no GitHub origin. Approving records "
                      "your approval; nothing is published"}

    # The approval endpoint's own enforcement: with no destination to name, or a forged
    # one, publishing is refused before recording or starting anything.
    from tests.support.github_world import approve_body

    for dest in ("", "acme/widgets"):
        _, r = ui["state"].git_authorize("run-1", approve_body(ui, "run-1", ui["world"]["tip"],
                                                               destination=dest))
        assert r["started"] is False and r["kind"] == "no_remote", r
    monkeypatch.setattr(gh_client, "urllib_transport", ui["fake"])
    monkeypatch.setattr(cli, "_config_for", lambda args: ui["config"])
    assert publish_cmd("run-1", ui["world"]["tip"], ui) == 3
    assert read_publication("run-1") == []

    shots = shots_folder("approve-local")
    w, h = {"desktop": (1280, 900), "phone": (390, 844)}[size]
    pg = Page(tmp_path / f"chrome-{size}", w, h)
    try:
        signin.open_signed_in(pg, ui, "/#run/run-1/approve")
        before = pg.js("""await until(() => document.getElementById('approve') && document.getElementById('request-changes'), 60000);
          return {approve: document.getElementById('approve').disabled, rc: document.getElementById('request-changes').disabled,
                  note: document.querySelector('[data-part=approve-local-note]').innerText,
                  patch: !!document.querySelector('[data-part=download-patch]'), read: !!document.getElementById('ack-read'),
                  stop: (document.querySelector('[data-part=approve-decision]') || {}).innerText || '',
                  wide: document.documentElement.scrollWidth, win: innerWidth}""")
        if shots.name:
            shots.mkdir(parents=True, exist_ok=True)
            pg.js("document.getElementById('approve').scrollIntoView({block: 'center'}); return 1")
            pg.screenshot(shots / f"offered-{size}.png", width=w)
        pg.js("""document.getElementById('ack-read').click();
          await until(() => !document.getElementById('approve').disabled, 30000);
          document.getElementById('approve').click();
          await until(() => document.querySelector('[data-part=approved-local]'), 60000); return 1""")
        after = pg.js("""const s = document.querySelector('[data-part=approved-local]');
          return {text: s.innerText, rc: !!s.querySelector('#request-changes'), approve: !!document.getElementById('approve'),
                  head: document.body.innerText.includes('Approved. Nothing published'),
                  wide: document.documentElement.scrollWidth, win: innerWidth}""")
        if shots.name:
            pg.js("document.querySelector('[data-part=approved-local]').scrollIntoView({block: 'center'}); return 1")
            pg.screenshot(shots / f"approved-{size}.png", width=w)
        assert not pg.errors, pg.errors
    finally:
        pg.close()
    # Offered: Approve (once reviewed) beside Request changes; nothing is published, said once.
    assert before["approve"] is True and before["rc"] is False and before["read"], before
    assert "Nothing is published" in before["note"] and "git apply" in before["note"], before
    assert before["patch"] and "Approval is not offered" not in before["stop"], before
    assert before["wide"] <= before["win"] + 1 and after["wide"] <= after["win"] + 1, (before, after)
    # Approved: recorded for the candidate the checks examined; nothing pushed; Request changes stays.
    [rec] = read_publication("run-1")
    assert (rec["event"], rec["candidate_commit"]) == ("approved_locally", ui["world"]["tip"]), rec
    assert "Nothing is published" in after["text"] and after["rc"] and not after["approve"], after
    assert after["head"], after
    live = get(ui, "/api/run/run-1/live")
    assert (live["phase"]["phase"], live["publication"]["approval"]["state"]) == (
        "finished", "approved_locally"), live["phase"]
    assert git(ui["world"]["bare"], "branch", "--list", "haskap/*") == "" and ui["fake"].pulls == []


# A run whose post-run checks recorded failures and no bound result reads "Integrity
# evidence incomplete" everywhere, offers no approval, says what it recorded at the time
# beside why approval is blocked, keeps its change available, and its records are not
# rewritten.
def test_saved_record_a_run_without_a_bound_result_reads_evidence_incomplete(ui, tmp_path):
    import json as _json

    from harness.record import events
    from tests.support import audit_fixture as af
    from tests.support.github_world import get

    run_dir = ui["world"]["run_dir"]
    log = run_dir / "audit.jsonl"
    log.write_text("".join(ln + "\n" for ln in log.read_text().splitlines()
                           if _json.loads(ln).get("event") != "postrun_result"))
    af.write(run_dir, events.PostrunFailed(violations=UNBOUND_FINDINGS))
    _without_github_origin(ui)
    live, labels = _labels(ui)
    assert set(labels.values()) == {INCOMPLETE}, labels
    assert live["integrity"]["state"] == "indeterminate"
    assert live["phase"]["action"] == "" and live["phase"]["phase"] == "blocked"
    assert live["eligibility"]["facts"]["publishing"] == "Unavailable: required integrity evidence is missing"

    dom, errors = page(ui, "run/run-1", tmp_path=tmp_path)
    assert not errors, errors
    assert dom.count(INCOMPLETE) >= 2, "header and summary"
    assert INCOMPLETE.split('.')[0] in _sidebar(dom)
    for said in ("Waiting for your approval", "Ready for your review", "Ready for review",
                 "Checks complete. Ready for review.", "approve a draft PR", "Approve and open draft PR"):
        assert said not in dom, said
    # What the run recorded at the time is said as that, beside why approval
    # is not offered now (harness/ui/standing.py); never that it
    # waits for you.
    low = dom.lower()
    assert "waiting for you" not in low.replace(
        "recorded at the time: passed, waiting for your approval", "")
    import re as _re

    [chip] = _re.findall(r'<span class="g-chip"[^>]*>', dom)
    assert "Approval blocked (integrity evidence is incomplete)" in chip, chip
    assert WAITING_GROUP not in dom and APPROVE_BUTTON not in dom and READ_BOX not in dom
    assert f'data-eligibility="{live["eligibility"]["state"]}"' in dom
    assert 'data-integrity="indeterminate"' in dom and "Unavailable: required integrity evidence is missing" in dom
    # The change stays available to inspect.
    assert "src/app.py" in dom and PATCH in dom
    assert get(ui, "/api/run/run-1/diff").get("patch")
    # Read, not rewritten.
    assert [_json.loads(ln)["event"] for ln in log.read_text().splitlines()][-1] == "postrun_failed"


# Before sign-in is set up, the page shows only the setup command, with no
# administration commands and no runs.
def test_before_sign_in_is_set_up_the_page_shows_only_the_setup(world, tmp_path):
    import threading

    from harness.config import load_config
    from harness.ui import server

    config = load_config(server.Path(__file__).resolve().parents[2] / "config/pipeline.yaml")
    srv = server.serve(config=config.model_copy(update={"runs_root": world["run_dir"].parent}),
                       config_path=server.Path(__file__).resolve().parents[2] / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        dom, _ = page({"base": f"http://127.0.0.1:{port}"}, tmp_path=tmp_path)
        assert "./setup.sh" in dom and "Continue with Google" not in dom
        assert "harness access" not in dom, "no administration commands on the page"
        assert "fix total" not in dom, "a run was listed without a session"
    finally:
        srv.shutdown()
        srv.server_close()
