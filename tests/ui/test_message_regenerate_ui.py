# tests/ui/test_message_regenerate_ui.py
# Purpose: Checks in Chrome the Approve tab's Regenerate while a commit message is being drafted:
#   the button waits and says so, a press while another draft is being made follows that draft
#   (never "Not regenerated"), and the new text appears without a reload once it is ready.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over tests/support/github_world.py's world (signed in, GitHub stood in,
# run-1 awaiting approval). The drafting call is stood in: the run's model chain is made eligible
# (drafts.request_for) and each call (UIState.run_git_draft) waits until the test releases it, then
# answers the text the test names, used as the model's draft (drafts._answered). No model is asked
# anything. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
import threading

import pytest

from harness.github import auth, drafts
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.github_world import TOKEN, get, post
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("message-regenerate")
MODEL = "anthropic/claude-sonnet-5"

# The message section now, and every text its Regenerate status has said since the page was opened.
MESSAGE = """const q = s => document.querySelector(s);
  return {message: (q('#apv-commit-msg') || {}).value || '', disabled: !!(q('#apv-regenerate') || {}).disabled,
    status: (q('[data-part=regenerate-status]') || {}).textContent || '',
    drafting: (q('[data-part=message-source]') || {dataset: {}}).dataset.drafting === 'true',
    said: window.__said || []}"""

# Keeps every text the Regenerate status shows, across redraws of the section.
WATCH = """window.__said = []; const keep = () => { for (const e of document.querySelectorAll('[data-part=regenerate-status]'))
    if (e.textContent && window.__said[window.__said.length - 1] !== e.textContent) window.__said.push(e.textContent); };
  new MutationObserver(keep).observe(document.body, {subtree: true, childList: true, characterData: true}); keep(); return 1"""


# Stands in the drafting call: eligible, and each call waits for its turn to be released.
# Returns: {"release": a function that lets the next call answer text, "calls": the requests,
#   "answers": every (action, status, kind) the drafts routes answered}.
def _drafting(ui, monkeypatch):
    gates: list[threading.Event] = []
    texts: list[str] = []
    calls: list[dict] = []
    answers: list[tuple] = []
    lock = threading.Lock()

    # The request of an eligible model, with nothing refused.
    def request_for(run_dir, facts, **_kw):
        return {"run_id": facts["run_id"], "candidate_id": facts["candidate"]["id"],
                "facts_sha256": facts.get("sha256"), "tried": []}

    # One drafting call: waits for its release, then answers its text as the model's.
    def drafter(request):
        with lock:
            calls.append(request)
            n = len(calls) - 1
            while len(gates) <= n:
                gates.append(threading.Event())
                texts.append("")
        assert gates[n].wait(60), "the test did not release the drafting call"
        return {"ok": True, "out": {"commit_message": texts[n]}, "model": MODEL, "route": "anthropic",
                "requests": 1}

    # The model's text, taken as drafted.
    def answered(facts, answer):
        text = answer["out"]["commit_message"]
        return drafts._record(facts, {"commit_message": text, "pr_title": text.splitlines()[0], "pr_body": "Body"},
                              source=f"model:{answer['model']}", drafting={"requests": 1})

    # Lets the next waiting call answer text.
    def release(text):
        with lock:
            n = sum(g.is_set() for g in gates)
            while len(gates) <= n:
                gates.append(threading.Event())
                texts.append("")
            texts[n] = text
            gates[n].set()

    was = ui["state"].git_drafts

    # The drafts routes, with what each answered kept.
    def git_drafts(run_id, action, body=None):
        code, out = was(run_id, action, body)
        answers.append((action, code, out.get("status") or out.get("kind")))
        return code, out

    monkeypatch.setattr(drafts, "request_for", request_for)
    monkeypatch.setattr(drafts, "_answered", answered)
    ui["state"].run_git_draft = drafter
    ui["state"].git_drafts = git_drafts
    return {"release": release, "calls": calls, "answers": answers, "gates": gates}


# Saves a viewport screenshot named name when screenshots are wanted.
def _shot(page, name):
    if SHOTS.parts:
        page.js("await new Promise(r => setTimeout(r, 250)); return 1")
        page.shot(SHOTS / f"{name}.png")


# Waits until the commit message field says text. Returns: MESSAGE.
def _shows(page, text):
    page.js(f"await until(() => (document.getElementById('apv-commit-msg') || {{}}).value === {json.dumps(text)}, 30000); return 1")
    return page.js(MESSAGE)


# A draft in status "drafting": Regenerate is disabled with "Drafting a new message…" and the text
# arrives without a reload. Regenerate starts a new draft that is followed the same way. A press
# while another tab's draft is being made follows that draft (the server's "drafting" answer),
# never "Not regenerated"; its text appears too. One drafting call per draft.
def test_regenerate_waits_for_a_draft_being_made_and_shows_it(ui, tmp_path, monkeypatch):
    auth.save_token(TOKEN)
    d = _drafting(ui, monkeypatch)
    page = Page(tmp_path / "chrome", 1280, 900)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/approve")
        page.js("await until(() => document.getElementById('apv-regenerate'), 60000); return 1")
        page.js(WATCH)
        first = page.js(MESSAGE)
        _shot(page, "1-drafting")
        d["release"]("feat: the first drafted message")
        ready = _shows(page, "feat: the first drafted message")

        # Regenerate: a new draft is made and followed until it is ready.
        page.click("#apv-regenerate")
        page.js("await until(() => document.getElementById('apv-regenerate').disabled"
                " && /Drafting a new message/.test(document.querySelector('[data-part=regenerate-status]').textContent), 30000); return 1")
        during = page.js(MESSAGE)
        d["release"]("feat: the second drafted message")
        second = _shows(page, "feat: the second drafted message")

        # Another tab starts a draft; this page, which drew the last one ready, asks again.
        cid = get(ui, "/api/run/run-1/drafts")["candidate_id"]
        code, other = post(ui, "/api/run/run-1/drafts/regenerate", {"candidate": cid})
        assert code == 200 and other["status"] == "drafting", (code, other)
        page.js("document.getElementById('apv-regenerate').click(); return 1")
        page.js("await until(() => document.getElementById('apv-regenerate').disabled"
                " && /Drafting a new message/.test(document.querySelector('[data-part=regenerate-status]').textContent), 30000); return 1")
        followed = page.js(MESSAGE)
        _shot(page, "2-following-another-draft")
        d["release"]("feat: the third drafted message")
        third = _shows(page, "feat: the third drafted message")
        page.js("await until(() => !document.getElementById('apv-regenerate').disabled, 30000); return 1")
        after = page.js(MESSAGE)
        assert not page.errors, page.errors
    finally:
        for g in d["gates"]:
            g.set()
        page.close()
    assert first["disabled"] and first["status"] == "Drafting a new message…" and first["drafting"], first
    assert not ready["disabled"] and not ready["drafting"], ready
    assert during["disabled"] and not second["disabled"] and not second["drafting"], (during, second)
    assert followed["disabled"] and followed["drafting"], followed
    assert ("regenerate", 409, "drafting") in d["answers"], d["answers"]
    assert not after["disabled"] and third["message"] == "feat: the third drafted message", (third, after)
    assert not any(s.startswith("Not regenerated") for s in after["said"]), after["said"]
    assert len(d["calls"]) == 3, d["calls"]


# Text typed while the first draft is being made is kept when the draft arrives, and Regenerate is
# offered again then (it no longer says a draft is being made).
def test_text_typed_while_drafting_is_kept_and_regenerate_comes_back(ui, tmp_path, monkeypatch):
    auth.save_token(TOKEN)
    d = _drafting(ui, monkeypatch)
    page = Page(tmp_path / "chrome", 1280, 900)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/approve")
        page.js("await until(() => document.getElementById('apv-regenerate'), 60000); return 1")
        page.js(WATCH)
        page.js("""const f = document.getElementById('apv-commit-msg'); f.value = 'fix: my own words';
          f.dispatchEvent(new Event('input'));
          await until(() => document.querySelector('[data-part=message-source][data-source=edited]'), 30000); return 1""")
        typed = page.js(MESSAGE)
        d["release"]("feat: the drafted message")
        page.js("await until(() => !document.getElementById('apv-regenerate').disabled, 30000); return 1")
        after = page.js(MESSAGE)
        assert not page.errors, page.errors
    finally:
        for g in d["gates"]:
            g.set()
        page.close()
    assert typed["disabled"] and typed["message"] == "fix: my own words", typed
    assert after["message"] == "fix: my own words" and after["status"] != "Drafting a new message…", after
