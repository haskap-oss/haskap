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

from tests.support.browser import (  # noqa: F401 - the browser and its gate
    BROWSER_REQUIRED,
    CHROME,
)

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
