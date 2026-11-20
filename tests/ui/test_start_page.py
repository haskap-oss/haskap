# tests/ui/test_start_page.py
# Purpose: Checks the start page's three steps in a browser, from first visit to first
#   message.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI on the stand-ins (the journey world: stand-in GitHub, scripted Task
# Planner). The heading, the three steps and the composer stay until the first message
# is saved; choosing or changing the repository repaints the steps where they are.
# Once a repository is chosen the GitHub account's Change is not on the card at all, and
# changing the repository never brings it back, never disconnects GitHub and keeps the
# draft and its files.
# A cancelled or failed selection keeps the previous state, a failed send keeps
# everything for another try, and a reload or coming back shows the same. A local
# checkout without GitHub chooses the repository, but the page stays locked until GitHub is
# connected too: nothing can be typed or sent before both steps are done. The first message goes to Haskap (harness.haskap_agents;
# its client is the stand-in of tests/support/planner_standin.py), on the project chosen.
# Needs Chrome, a sandbox and Landlock ABI 6. HASKAP_TEST_SHOTS=<dir> keeps screenshots
# (stand-in GitHub, fake token and account).

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import planner_standin, signin
from tests.support.github_world import FULL, TOKEN
from tests.support.shots import shots_folder
from tests.ui.test_greetings import catalogue

SHOTS = shots_folder("start-page")
SIZES = {"desktop": (1280, 860), "phone": (390, 844)}
OTHER, BROKEN = "acme/gadgets", "acme/vanished"
# Step 2's one action: Choose, then Change repository.
REPO = '[data-part=first-run-step][data-key="2"] button'

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# What the start page shows, read from the page. ``same`` says the welcome and
# its steps are the very nodes marked by MARK: repainted, never replaced.
STATE = """
  const w = document.querySelector('#thread [data-part=welcome]');
  const steps = w ? [...w.querySelectorAll('[data-part=first-run-step]')] : [];
  const probe = document.createElement('span'); probe.style.background = 'var(--st-completed)'; document.body.append(probe);
  const ok = getComputedStyle(probe).backgroundColor; probe.remove();
  return {welcome: !!w, heading: w ? w.querySelector('h2').textContent : '',
    steps: steps.map(li => ({key: li.dataset.key, state: li.dataset.state,
      title: (li.querySelector('.step-title') || li.querySelector('.what > div')).textContent,
      check: li.querySelector('.n').textContent === '✓' && getComputedStyle(li.querySelector('.n')).backgroundColor === ok,
      detail: (li.querySelector('.what .dim') || {textContent: ''}).textContent,
      shown: li.getBoundingClientRect().height > 0 && getComputedStyle(li).visibility !== 'hidden',
      buttons: [...li.querySelectorAll('button')].map(b => b.textContent),
      focusable: li.querySelectorAll('button, a[href], input, [tabindex]').length,
      current: li.getAttribute('aria-current')})),
    compact: !!document.querySelector('#home-project, .project-line, #home-change-project'),
    composer: !document.getElementById('composer').hidden,
    draft: document.getElementById('input').value,
    files: [...document.querySelectorAll('#files [data-part=attachment] .fname')].map(x => x.textContent),
    send: !document.getElementById('send').disabled,
    same: !!w && window.__welcome === w && steps.every((li, i) => window.__steps[i] === li),
    unsent: (document.querySelector('[data-part=send-state]') || {dataset: {}}).dataset.state || '',
    hash: location.hash};
"""
MARK = ("window.__welcome = document.querySelector('#thread [data-part=welcome]');"
        " window.__steps = [...window.__welcome.querySelectorAll('[data-part=first-run-step]')]; return 1")
# Every change to the page while a repository is switched: whether step 1
# had any button at that moment, and whether the welcome left the page.
WATCH = """
  window.__seen = {step1Buttons: 0, welcomeGone: 0, mutations: 0};
  window.__watch = new MutationObserver(() => {
    window.__seen.mutations++;
    const w = document.querySelector('#thread [data-part=welcome]');
    if (w !== window.__welcome) window.__seen.welcomeGone++;
    const s1 = document.querySelector('#thread [data-part=first-run-step][data-key="1"]');
    if (s1 && s1.querySelector('button')) window.__seen.step1Buttons++;
    if (document.getElementById('start-github')) window.__seen.step1Buttons++;
  });
  window.__watch.observe(document.body, {subtree: true, childList: true, attributes: true, characterData: true});
  return 1"""
# Where the focus is, and whether step 3 is in view above the composer
# (the page has not jumped away from it) with the window itself unscrolled.
FOCUS = """
  await new Promise(r => setTimeout(r, 250));
  const a = document.activeElement, s3 = document.querySelector('[data-part=first-run-step][data-key="3"]');
  const r = s3.getBoundingClientRect(), chat = document.getElementById('chat').getBoundingClientRect(),
        comp = document.getElementById('composer').getBoundingClientRect();
  return {input: a === document.getElementById('input'),
    opener: (a.closest && a.closest('[data-part=first-run-step]') || {dataset: {}}).dataset.key === '2' && a.tagName === 'BUTTON',
    step3: r.height > 0 && r.top >= chat.top - 1 && r.bottom <= Math.min(chat.bottom, comp.top) + 1,
    window: scrollX + scrollY};"""
TYPE = ("const i = document.getElementById('input'); i.value = {text};"
        " i.dispatchEvent(new Event('input')); return 1")
ATTACH = ("await addFiles([new File(['Pages: 7 items, 3 per page, expect 3 pages.'], 'notes.txt', {type: 'text/plain'})]);"
          " await until(() => { const r = document.querySelector('#files [data-part=attachment]');"
          " return r && !['uploading', 'processing'].includes(r.dataset.state); }, 60000); return 1")


# Stand-in GitHub transport that wraps the journey's own and lists two more
# repositories: OTHER, which clones (a second bare repository), and BROKEN, which GitHub
# answers 404 for.
# State: inner, the wrapped transport, which answers every other request.
class TwoMoreRepos:
    # Keeps the wrapped transport.
    def __init__(self, inner):
        self.inner = inner

    # Answers one GitHub request: the first page of the user's repositories with the two
    # added, the two repositories' own lookups, and anything else through the wrapped
    # transport.
    # Returns: (status, headers, body bytes), as a GitHub transport does.
    def __call__(self, method, url, headers, body):
        path = url.split("api.test", 1)[1]
        if path.startswith("/user/repos") and ("page=1" in path or "page=" not in path):
            status, h, raw = self.inner(method, url, headers, body)
            more = [{"full_name": n, "description": "", "private": True, "default_branch": "main",
                     "permissions": {"push": True, "pull": True}} for n in (OTHER, BROKEN)]
            return status, h, json.dumps(json.loads(raw) + more).encode()
        if path == f"/repos/{OTHER}":
            return 200, {}, json.dumps({"full_name": OTHER, "default_branch": "main",
                                        "private": True, "permissions": {"push": True}}).encode()
        if path == f"/repos/{BROKEN}":
            return 404, {}, b'{"message": "Not Found"}'
        return self.inner(method, url, headers, body)


# Makes a second bare repository for OTHER beside the journey's and installs
# TwoMoreRepos as the server's GitHub transport.
def _world(journey):
    from harness.github import client as gh_client

    bare = Path(journey["bare"])
    other = bare.parent / (OTHER.split("/")[1] + ".git")
    subprocess.run(["git", "clone", "-q", "--bare", str(bare), str(other)], check=True,
                   capture_output=True)
    journey["state"].github_transport = TwoMoreRepos(gh_client.urllib_transport)


# Takes a screenshot named `name` once fonts are loaded, only when HASKAP_TEST_SHOTS is
# set.
def _shot(page, name):
    if SHOTS.parts:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 200)); return 1")
        page.shot(SHOTS / name)


# Returns the JSON answer of a signed-in GET of `path` on the journey's UI.
def _get(journey, path):
    import urllib.request

    req = urllib.request.Request(journey["base"] + path, headers=signin.headers(journey["session"]))
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# Chooses `full_name` in the open repository sheet.
# With ok, continues through the access sheet and waits until no sheet is open;
# otherwise waits for the sheet's error box.
def _pick(page, full_name, *, ok=True):
    page.click(f'[data-part=repo-row][data-key="{full_name}"]', timeout=30)
    if ok:
        page.click("[data-part=access-continue]", timeout=60)
        page.js("await until(() => !document.querySelector('.modal')); return 1")
    else:
        page.js("await until(() => document.querySelector('.modal.github [data-part=error-box]'), 30000); return 1")


# Closes the open GitHub sheet with its Close button and waits until no sheet is open.
def _close_sheet(page):
    page.js("[...document.querySelectorAll('.modal.github button')].find(b => b.textContent === 'Close').click();"
            " await until(() => !document.querySelector('.modal')); return 1")


# Returns the ids of the saved conversations with Haskap, or [] when none have been saved.
def _sessions(journey):
    from harness.haskap_agents import planner

    return sorted(r["id"] for r in planner.listing())


# The three steps are repainted in place through connecting GitHub, cancelled, failed
# and successful repository choices and switches, a failed send, leaving and reloading,
# keeping the draft, the file and focus; the first message then opens the conversation
# on the chosen repository.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_three_steps_stay_until_the_first_message(journey, tmp_path, size, monkeypatch):
    from harness.haskap_agents import conversation
    from harness.haskap_agents import planner as new_planner
    from tests.support.browser import Page

    standin = planner_standin.install(monkeypatch)
    _world(journey)
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        signin.open_signed_in(page, journey)
        page.js("await until(() => document.querySelectorAll('[data-part=first-run-step]').length === 3"
                " && ghLoaded && metaLoaded); return 1")
        fresh = page.js(STATE)
        page.js(MARK)

        # Step 1: connect GitHub. The sheet then offers the repositories;
        # closed without choosing one.
        page.click('[data-part=first-run-step][data-key="1"] button')
        page.js(f"const i = await until(() => document.querySelector('input[type=password]')); i.value = '{TOKEN}';"
                " document.querySelector('[data-part=github-connect]').click();"
                " await until(() => document.querySelector('[data-part=repo-row]'), 30000); return 1")
        _close_sheet(page)
        page.js("await until(() => gh.connected && !document.querySelector('.modal')); await new Promise(r => setTimeout(r, 300)); return 1")
        connected = page.js(STATE)
        _shot(page, f"{size}-1-github-connected-before-repository.png")

        # A draft and a file, before any repository.
        page.js(TYPE.format(text=json.dumps("Pagination drops the last partial page.")))
        page.js(ATTACH)

        # A cancelled choice changes nothing.
        page.click(REPO)
        page.js("await until(() => document.querySelector('[data-part=repo-row]'), 30000); return 1")
        _close_sheet(page)
        cancelled_first = page.js(STATE)
        focus = {"cancelled": page.js(FOCUS)}

        # A failed choice (GitHub no longer finds it) changes nothing either.
        page.click(REPO)
        _pick(page, BROKEN, ok=False)
        failed_note = page.js("return document.querySelector('.modal.github [data-part=error-box]').innerText")
        _close_sheet(page)
        failed_first = page.js(STATE)
        focus["failed"] = page.js(FOCUS)
        meta_after_failed = _get(journey, "/api/meta")

        # Choose the repository.
        page.click(REPO)
        _pick(page, FULL)
        page.js("await until(() => meta.repo_chosen && document.getElementById('target-name').textContent.startsWith('acme/'));"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        chosen = page.js(STATE)
        focus["chosen"] = page.js(FOCUS)
        _shot(page, f"{size}-2-repository-chosen.png")
        # Checked here too, as a compact page would end the test below.
        assert chosen["same"] and not chosen["compact"], "the steps were replaced"

        # Change the repository, watching every change to the page meanwhile.
        page.js(WATCH)
        page.click(REPO)
        page.js("await until(() => document.querySelector('[data-part=repo-row]'), 30000); return 1")
        sheet = page.js("const m = document.querySelector('.modal.github');"
                        " return {mode: m.dataset.mode, title: m.querySelector('h2, h3, .title, [id$=title]')?.textContent || m.innerText.split('\\n')[0],"
                        " disconnect: !!m.querySelector('[data-part=github-disconnect]'),"
                        " buttons: [...m.querySelectorAll('button')].map(b => b.textContent)}")
        during = page.js(STATE)
        _shot(page, f"{size}-3-changing-repository.png")
        _pick(page, OTHER)
        page.js(f"await until(() => document.querySelector('[data-part=first-run-step][data-key=\"2\"] .dim').textContent.startsWith('{OTHER}'), 30000); return 1")
        switched = page.js(STATE)
        focus["switched"] = page.js(FOCUS)
        _shot(page, f"{size}-4-repository-changed.png")

        # A failed and a cancelled switch keep acme/gadgets.
        page.click(REPO)
        _pick(page, BROKEN, ok=False)
        _close_sheet(page)
        focus["failed switch"] = page.js(FOCUS)
        page.click(REPO)
        page.js("await until(() => document.querySelector('[data-part=repo-row]'), 30000); return 1")
        _close_sheet(page)
        focus["cancelled switch"] = page.js(FOCUS)
        page.js("await until(() => metaLoaded); await new Promise(r => setTimeout(r, 300)); return 1")
        kept = page.js(STATE)
        assert kept["steps"][1]["detail"] == f"{OTHER} · main", "a failed switch kept the repository"
        seen = page.js("window.__watch.disconnect(); return window.__seen")
        github_after_switch = _get(journey, "/api/github")
        meta_after_switch = _get(journey, "/api/meta")

        # A send that fails keeps the steps, the draft and its file.
        real_create = new_planner.create

        def refused(*a, **kw):
            raise conversation.AgentError("The conversation could not be saved.")

        new_planner.create = refused
        try:
            page.click("#send")
            page.js("await until(() => !sending, 30000); await new Promise(r => setTimeout(r, 100)); return 1")
        finally:
            new_planner.create = real_create
        not_sent = page.js(STATE)
        sessions_after_failure = _sessions(journey)
        _shot(page, f"{size}-5-send-failed-kept.png")

        # Elsewhere and back to the unsent conversation.
        page.js("open('settings', 'providers'); await until(() => location.hash.startsWith('#settings'));"
                " document.getElementById('newchat').click();"
                " await until(() => document.querySelectorAll('[data-part=first-run-step]').length === 3); return 1")
        returned = page.js(STATE)

        # A reload.
        page.goto(journey["base"] + "/")
        page.js("await until(() => document.querySelectorAll('[data-part=first-run-step]').length === 3"
                " && ghLoaded && metaLoaded);"
                " await until(() => document.querySelector('#files [data-part=attachment]')"
                "   && !['uploading', 'processing'].includes(document.querySelector('#files [data-part=attachment]').dataset.state), 30000); return 1")
        page.js(MARK)
        reloaded = page.js(STATE)
        _shot(page, f"{size}-6-after-reload.png")

        # The first message, sent: the conversation takes the page. Its turn
        # is held, so it is still running when the test ends: closing the UI
        # must end it (tests.support.ui_leaks, checked after every test).
        standin.holding.set()
        page.click("#send")
        page.js("await until(() => location.hash.startsWith('#planner/planner-'), 30000);"
                " await until(() => document.querySelector('[data-part=np-messages] .np-msg[data-who=person]'), 30000); return 1")
        sent = page.js("return {welcome: !!document.querySelector('[data-part=welcome]'),"
                       " steps: document.querySelectorAll('[data-part=first-run-step]').length,"
                       " mine: [...document.querySelectorAll('[data-part=np-messages] .np-msg[data-who=person]')]"
                       "   .map(x => x.querySelector('.np-who').nextSibling.textContent.trim()),"
                       " files: [...document.querySelectorAll('[data-part=np-messages] [data-part=np-files]')].map(b => b.textContent),"
                       " repo: document.getElementById('target-name').textContent,"
                       " draft: document.getElementById('input').value, sid: location.hash.split('/')[1]}")
        _shot(page, f"{size}-7-first-message-sent.png")
        assert not page.errors, page.errors
    finally:
        standin.holding.clear()
        page.close()

    # First visit: three steps, step 1 to take now; nothing to send to yet.
    assert fresh["welcome"] and fresh["heading"] in [g for v in catalogue().values() for g in v], fresh
    assert [s["state"] for s in fresh["steps"]] == ["current", "later", "later"], fresh
    assert fresh["steps"][0]["buttons"] == ["Connect"] and fresh["composer"] and not fresh["send"]

    # Before a repository: the account with its green check and its Change;
    # step 2 offers the choice; step 3 is visible below; nothing replaced.
    s1, s2, s3 = connected["steps"]
    assert connected["same"], "connecting GitHub repainted the steps where they were"
    assert s1["state"] == "done" and s1["check"] and s1["detail"] == "as @octo" and s1["buttons"] == ["Change"]
    assert s2["state"] == "current" and s2["buttons"] == ["Choose"] and s2["current"] == "step"
    assert s3["shown"] and s3["state"] == "later" and not connected["compact"]

    # Cancelled and failed choices: the steps unchanged, draft and file kept.
    for st in (cancelled_first, failed_first):
        assert st["same"] and [s["state"] for s in st["steps"]] == ["done", "current", "later"], st
        assert st["steps"][0]["buttons"] == ["Change"] and st["steps"][1]["buttons"] == ["Choose"]
        assert st["draft"] == "Pagination drops the last partial page." and st["files"] == ["notes.txt"]
    assert "Not Found" in failed_note or "not found" in failed_note.lower(), failed_note
    assert meta_after_failed["repo_chosen"] is False

    # After choosing: the same page; step 1 keeps the account and its check,
    # with no action at all; step 2 is checked with repository and branch and
    # a Change repository; step 3 is the step now, the composer ready.
    s1, s2, s3 = chosen["steps"]
    assert chosen["same"] and not chosen["compact"], "the steps were replaced"
    assert s1["state"] == "done" and s1["check"] and s1["detail"] == "as @octo"
    assert s1["buttons"] == [] and s1["focusable"] == 0, s1
    assert s2["state"] == "done" and s2["check"] and s2["detail"] == f"{FULL} · main"
    assert s2["buttons"] == ["Change repository"]
    assert s3["state"] == "current" and s3["current"] == "step" and s3["shown"]
    assert chosen["send"] and chosen["composer"]
    assert chosen["draft"] == "Pagination drops the last partial page." and chosen["files"] == ["notes.txt"]

    # Changing it: a repository sheet with no account controls; the account's
    # Change never appeared on the page, the steps never left it, GitHub is
    # still connected, and only the repository changed.
    assert sheet["mode"] == "repository" and not sheet["disconnect"], sheet
    assert during["same"] and during["steps"][0]["buttons"] == []
    assert seen["mutations"] > 0, "the observer saw the switch"
    assert seen["step1Buttons"] == 0 and seen["welcomeGone"] == 0, seen
    for st in (switched, kept):
        s1, s2, _ = st["steps"]
        assert st["same"] and s1["buttons"] == [] and s1["check"] and s1["detail"] == "as @octo"
        assert s2["detail"] == f"{OTHER} · main" and s2["buttons"] == ["Change repository"]
        assert st["draft"] == "Pagination drops the last partial page." and st["files"] == ["notes.txt"]
    assert github_after_switch["connected"] is True and github_after_switch["login"] == "octo"
    assert meta_after_switch["repo_github"] == OTHER

    # A failed send: nothing saved, and the steps, the draft and the file
    # stay for another try; coming back and reloading show the same.
    assert sessions_after_failure == [] and not_sent["unsent"] == "unsent"
    for st in (not_sent, returned, reloaded):
        s1, s2, s3 = st["steps"]
        assert st["welcome"] and not st["compact"], st
        assert s1["buttons"] == [] and s1["check"] and s2["detail"] == f"{OTHER} · main"
        assert s3["state"] == "current" and st["send"]
        assert st["draft"] == "Pagination drops the last partial page." and st["files"] == ["notes.txt"]
    assert not_sent["same"] and returned["unsent"] == "unsent"

    # Focus: a choice made puts it in the composer with step 3 in view, and
    # the page does not jump; a cancelled or refused one returns it to step
    # 2's button, which opened the sheet.
    for when in ("chosen", "switched"):
        assert focus[when]["input"] and focus[when]["step3"] and focus[when]["window"] == 0, (when, focus[when])
    for when in ("cancelled", "failed", "failed switch", "cancelled switch"):
        assert focus[when]["opener"] and not focus[when]["input"], (when, focus[when])

    # Sent: the conversation, its repository kept as its context. The conversation has no line
    # naming its project (the mockup removed it): the sidebar's repository switcher says it.
    assert not sent["welcome"] and sent["steps"] == 0
    assert sent["mine"] == ["Pagination drops the last partial page."] and sent["draft"] == ""
    assert sent["files"] == ["Attached: notes.txt"], sent
    conv = new_planner.get(sent["sid"])
    assert Path(conv["project"]["path"]).resolve() == Path(meta_after_switch["repo_path"]).resolve()
    assert sent["repo"].startswith(OTHER), sent
    assert "notes.txt" in standin.texts[0], "the file went with the first message"


# Choosing a local checkout completes step 2 without GitHub, but the start page stays locked
# until GitHub is connected too (the owner's rule): the box is read-only, the round button
# disabled, the box says to connect GitHub first, and nothing is sent.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_local_checkout_still_needs_github(journey, tmp_path, size, monkeypatch):
    from harness.haskap_agents import planner as new_planner
    from tests.support.browser import Page

    planner_standin.install(monkeypatch)
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "-q", str(journey["bare"]), str(checkout)], check=True,
                   capture_output=True)
    subprocess.run(["git", "-C", str(checkout), "remote", "remove", "origin"], check=True)
    before = len(new_planner.listing())
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        signin.open_signed_in(page, journey)
        page.js("await until(() => document.querySelectorAll('[data-part=first-run-step]').length === 3"
                " && ghLoaded && metaLoaded); return 1")
        page.js(MARK)
        first = page.js(STATE)
        locked = page.js("const i = document.getElementById('input'); return [i.readOnly, i.placeholder]")
        # Step 2 without GitHub: the local checkout.
        page.click(REPO)
        page.js("[...(await until(() => document.querySelector('.modal.github'))).querySelectorAll('button')]"
                ".find(b => b.textContent === 'Use a local checkout instead').click(); return 1")
        page.js(f"const m = await until(() => document.querySelector('input[aria-label=Path]'));"
                f" m.value = {json.dumps(str(checkout))};"
                " [...document.querySelectorAll('.modal button')].find(b => b.textContent === 'Use this directory').click();"
                " (await until(() => [...document.querySelectorAll('.modal button')].find(b => b.textContent === 'Understood'), 60000)).click();"
                " await until(() => !document.querySelector('.modal')); return 1")
        local = page.js(STATE)
        still = page.js("const i = document.getElementById('input'); return [i.readOnly, i.placeholder]")
        _shot(page, f"{size}-8-local-checkout-without-github.png")
        page.js("document.getElementById('send').click(); await new Promise(r => setTimeout(r, 300));"
                " return 1")
        assert not page.js("return location.hash.startsWith('#planner/')")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert locked == [True, "Connect GitHub and choose a repository first"], locked
    assert not first["send"]
    s1, s2, s3 = local["steps"]
    assert local["same"] and not local["compact"]
    # The repository is chosen; GitHub is the step to take now, and the box waits for it.
    assert s2["state"] == "done" and s2["check"] and s2["detail"].startswith("checkout")
    assert s1["state"] == "current" and "Connect" in s1["buttons"]
    assert s1["detail"] == "needed to start, and to publish a pull request"
    assert s3["state"] == "later" and not local["send"] and local["draft"] == ""
    assert still == [True, "Connect GitHub first"], still
    assert _get(journey, "/api/github")["connected"] is False
    assert len(new_planner.listing()) == before, "nothing was sent"
