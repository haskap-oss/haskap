# tests/ui/test_approve_summary_ui.py
# Purpose: Checks in Chrome the Approve tab's structure: the compact "You're about to publish"
#   summary of each action (local, branch, draft and ready pull request, a direct commit with its
#   stronger confirmation), Technical details folded but reachable by keyboard and bound to what
#   is recorded, the verification exceptions of complete, reviewer-supported, unverified and
#   failed criteria in the same words as the Review tab, edited texts kept, a long branch name
#   that never overflows, the progress view after approval with the GitHub link, and the layout
#   at desktop, tablet and phone widths.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over the published-run world (tests/support/github_world.py, signed
# in, on a free port). Criteria records are SIMULATED (tests/support/completeness_world.py
# make_incomplete). Each `harness publish --authorization` child the page starts is captured and
# run in process against the stand-in GitHub (tests/ui/test_approve_git_ui.py's helpers).
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import subprocess

import pytest

from harness.github import auth
from harness.github.record import read_publication
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.completeness_world import CRITERIA, make_incomplete
from tests.support.github_world import FULL, TOKEN, get
from tests.support.shots import shots_folder
from tests.ui.test_approve_git_ui import READY, RUN, _capture, _choose, _run_next

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("approve-summary")
SIZES = {"desktop": (1280, 900), "tablet": (768, 1024), "phone": (375, 812)}

# The summary, the button and the acknowledgements of Final approval, once the server's summary
# for the chosen action is drawn.
SUMMARY = """const s = document.querySelector('[data-part=approve-summary]'), rows = {};
  for (const dt of s.querySelectorAll('dl > dt')) rows[dt.textContent] = dt.nextElementSibling.textContent;
  const dec = document.querySelector('[data-part=approve-decision]');
  return {source: s.dataset.source, action: s.dataset.action, head: s.querySelector('h3').textContent, rows,
    consequence: (s.querySelector('[data-part=sum-consequence]') || {}).textContent || '',
    notes: [...s.querySelectorAll('[data-part=sum-note]')].map(x => x.textContent),
    button: [document.getElementById('approve').textContent, document.getElementById('approve').disabled],
    primaries: dec.querySelectorAll('button.primary').length,
    acks: [...dec.querySelectorAll('input[type=checkbox]')].map(c => [c.id, c.parentElement.textContent]),
    direct: !document.querySelector('[data-part=direct-confirm]').hidden,
    directText: document.querySelector('[data-part=direct-confirm]').textContent,
    techOpen: document.querySelector('[data-part=technical-details]').open,
    sections: [...document.querySelectorAll('#panel-approve section.apv > h2')].map(h => h.textContent)};"""

# Technical details' rows (opened first), and the authorization text's source.
TECH = """const d = document.querySelector('[data-part=approve-decision] [data-part=technical-details]'); d.open = true; const rows = {};
  for (const dt of d.querySelectorAll('dl > dt')) rows[dt.textContent] = dt.nextElementSibling.textContent;
  const say = d.querySelector('[data-part=approve-sentence]');
  return {rows, source: say.dataset.source, text: say.textContent};"""

# What overflows the viewport sideways on the Approve tab (nothing should), and every form control
# without a label a screen reader reads.
LAYOUT = """const W = document.documentElement.clientWidth;
  const over = [...document.querySelectorAll('#panel-approve *')].filter(e => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.right > W + 1; }).map(e => e.tagName + '[' + (e.dataset.part || e.id || e.className) + ']').slice(0, 6);
  const unlabelled = [...document.querySelectorAll('#panel-approve input, #panel-approve textarea, #panel-approve select')]
    .filter(i => i.type !== 'hidden' && !i.getAttribute('aria-label') && !i.getAttribute('aria-labelledby')
      && !(i.labels && [...i.labels].some(l => l.textContent.trim()))).map(i => i.id || i.name);
  return {doc: document.documentElement.scrollWidth > innerWidth + 1, over, unlabelled};"""


# Opens a signed-in Chrome page at size on the run's Approve tab, drawn and ready.
# Returns: the Page.
def _open(ui, tmp_path, size="desktop", ready=READY):
    from tests.support.browser import Page

    auth.save_token(TOKEN)
    page = Page(tmp_path / f"chrome-{size}", *SIZES[size])
    signin.open_signed_in(page, ui, f"/#run/{RUN}/approve")
    page.js(ready)
    return page


# Waits for the server's summary of action, then returns SUMMARY.
def _summary(page, action):
    page.js(f"""await until(() => {{ const s = document.querySelector('[data-part=approve-summary]');
      return s && s.dataset.source === 'server' && s.dataset.action === '{action}'; }}, 30000); return 1""")
    return page.js(SUMMARY)


# Saves screenshots of the whole page as name-<size> at the desktop, tablet and phone widths when
# screenshots are wanted, then sets the page back to size.
def _shot(page, name, size):
    if SHOTS.parts:
        for each, (width, _h) in SIZES.items():
            page.screenshot(SHOTS / f"{name}-{each}.png", width=width)
        page.size(*SIZES[size])


# The criteria of the world's run with ids given the status (and evidence) of kind:
# "reviewer" (two reviewers' accounts), "unverified" (no evidence) or "failed" (a failing test).
def _criteria(kind, ids):
    rows = []
    for c in CRITERIA:
        c = {**c, "status": "covered", "basis": "test", "evidence": c["evidence"] or [
            {"kind": "test", "test": "tests/test_app.py::test_readme", "origin": "candidate", "result": "passed"}]}
        if c["id"] in ids:
            c = {**c, **{"reviewer": {"status": "review_only", "basis": "review", "evidence": [
                {"kind": "review", "role": "security_reviewer", "result": "claimed"},
                {"kind": "review", "role": "architecture_reviewer", "result": "claimed"}]},
                "unverified": {"status": "uncovered", "basis": "", "evidence": []},
                "failed": {"status": "failing", "basis": "test", "evidence": [
                    {"kind": "test", "test": "tests/test_app.py::test_readme", "origin": "candidate",
                     "result": "failed", "detail": "AssertionError: total() is not documented"}]}}[kind]}
        rows.append(c)
    return rows


# Each branch action's summary says exactly that operation, in a few rows and one sentence, and
# its button names it; the PR fields go with a pull request only, Merge is never included, and the
# long authorization sentence is not on the page until Technical details is opened.
ACTIONS = {
    "prepare_commit": ("Prepare commit", "Creates a local commit. Nothing is pushed to GitHub.", "Prepare commit",
                       "You’re about to prepare a commit", "Base"),
    "push_branch": ("Commit and push", "Publishes the approved commit to the selected branch. No pull request is created.",
                    "Approve and push branch", "You’re about to publish", "Base"),
    "draft_pr": ("Open draft pull request", "Pushes the approved commit and opens a draft pull request. Nothing is merged.",
                 "Approve and open draft PR", "You’re about to publish", "Into"),
    "ready_pr": ("Open pull request for review",
                 "Pushes the approved commit and opens a pull request ready for review. Nothing is merged.",
                 "Approve and open PR for review", "You’re about to publish", "Into"),
}


@pytest.mark.parametrize("action", list(ACTIONS))
def test_each_action_has_its_own_compact_summary_and_button(ui, tmp_path, action):
    label, consequence, button, head, base_row = ACTIONS[action]
    page = _open(ui, tmp_path)
    try:
        if action != "draft_pr":
            _choose(page, action)
        got = _summary(page, action)
        visible = page.js("return document.querySelector('[data-part=approve-decision]').innerText")
        page.js("document.querySelector('[data-part=approve-decision]').scrollIntoView({block: 'start'}); return 1")
        _shot(page, f"1-summary-{action}", "desktop")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["head"] == head and got["rows"]["Action"] == label, got
    assert got["rows"]["Repository"] == FULL and got["rows"][base_row] == "main", got
    assert got["rows"]["From"].startswith("haskap/") and got["rows"]["From"].endswith("(new branch)"), got
    assert got["rows"]["Changes"] == "1 file" and got["rows"]["Merge"] == "Not included", got
    assert got["consequence"] == consequence, got
    assert got["button"] == [button, True] and got["primaries"] == 1, got
    # Only "I have reviewed this change." while every criterion is verified (no criteria here).
    assert [a[0] for a in got["acks"]] == ["ack-read"] and got["acks"][0][1] == "I have reviewed this change.", got
    assert not got["techOpen"] and not got["direct"], got
    # The long sentence is not part of the visible page: no "Create commit … (tree …)" paragraph.
    assert "(tree " not in visible and "Create commit" not in visible and "Confirm" not in visible, visible


# A direct commit to the default branch keeps its stronger confirmation: the summary says the
# commit goes straight into main, the confirmation adds protection, checks and consequences
# with its own tick, and the button stays disabled until that tick too.
def test_a_direct_commit_keeps_its_stronger_confirmation(ui, tmp_path):
    page = _open(ui, tmp_path)
    try:
        page.js("document.querySelector('[data-part=dest-advanced]').open = true; return 1")
        _choose(page, "direct_commit")
        page.js("document.getElementById('ack-read').click(); await new Promise(r => setTimeout(r, 300)); return 1")
        got = _summary(page, "direct_commit")
        page.js("document.querySelector('[data-part=approve-decision]').scrollIntoView({block: 'start'}); return 1")
        _shot(page, "2-summary-direct-commit", "desktop")
        page.js("document.getElementById('ack-direct').click(); await until(() => !document.getElementById('approve').disabled, 30000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["rows"]["Action"] == "Commit directly to main" and got["rows"]["Into"] == "main" and "From" not in got["rows"], got
    assert got["consequence"] == "Publishes the approved commit directly to main.", got
    assert got["button"] == ["Approve and commit to main", True] and got["direct"], got
    for k in ("Protection", "Checks", "Consequences", "I authorise committing this candidate directly to main in " + FULL):
        assert k in got["directText"], (k, got["directText"])
    assert ["ack-direct", "ack-read"] == sorted(a[0] for a in got["acks"]), got


# Technical details are folded, open with the keyboard, and hold the exact values approval binds:
# the candidate commit and reviewed tree, the final commit, the author, and the authorization text
# with its hash. After approval the recorded authorization has exactly that text and final
# commit, and the published section keeps its own Technical details with the approval's id.
def test_technical_details_open_by_keyboard_and_are_what_is_recorded(ui, tmp_path):
    w = ui["world"]
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        _summary(page, "draft_pr")
        keyboard = page.js("""const s = document.querySelector('[data-part=approve-decision] [data-part=technical-details] > summary');
          s.focus(); return [document.activeElement === s, s.parentElement.open]""")
        page.press("Enter")
        opened = page.js("return document.querySelector('[data-part=approve-decision] [data-part=technical-details]').open")
        tech = page.js(TECH)
        page.js("document.querySelector('[data-part=approve-decision] [data-part=technical-details]').scrollIntoView({block: 'start'}); return 1")
        _shot(page, "3-technical-details", "desktop")
        page.js("""document.getElementById('ack-read').click(); await until(() => !document.getElementById('approve').disabled, 30000);
          document.getElementById('approve').click(); return 1""")
        code, _ = _run_next(ui, spawned)
        published = page.js("""await until(() => document.querySelector('[data-part=published] [data-part=pub-state]')
            && document.querySelector('[data-part=published] [data-part=published-sentence][data-source=server]'), 60000);
          const d = document.querySelector('[data-part=published] [data-part=technical-details]');
          return {open: d.open, text: d.querySelector('[data-part=published-sentence]').textContent,
            id: (d.querySelector('[data-part=auth-id]') || {}).textContent || ''}""")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert keyboard == [True, False] and opened is True, (keyboard, opened)
    rows = tech["rows"]
    assert rows["Candidate commit"] == w["tip"] and len(rows["Reviewed tree"]) == 40, rows
    assert rows["Repository"] == FULL and rows["Base branch"] == "main" and rows["Head branch"].startswith("haskap/"), rows
    assert len(rows["Final commit"]) == 40 and len(rows["Authorization text SHA-256"]) == 64 and rows["Author"], rows
    assert tech["source"] == "server" and tech["text"] == rows["Authorization text"], tech
    assert code == 0
    [rec] = get(ui, f"/api/run/{RUN}/git/status?live=0")["authorizations"]
    assert rec["sentence"] == tech["text"] and rec["final_commit"] == rows["Final commit"], (rec, rows)
    assert published["open"] is False and published["text"] == tech["text"], published
    assert rec["auth_id"] in published["id"] and "harness publish" in published["id"], published


# The verification exceptions, by class: all verified (one acceptance line, no section C, one
# tick), reviewer-supported only (the count, the ids once, each criterion's evidence and reviewers
# in Show criteria, the counted acknowledgement), unverified (singular words) and failed (no
# approval, never an incomplete-evidence warning). Review shows each criterion in the same
# words, and nothing says "no review" of a reviewer-supported criterion.
EXC = """const q = s => document.querySelector(s), sec = q('[data-part=approve-exceptions]');
  if (sec) sec.querySelector('[data-part=exceptions-criteria]').open = true;
  return {acceptance: (q('[data-part=approve-acceptance]') || {}).hidden === false ? q('[data-part=approve-acceptance]').textContent : '',
    head: sec ? sec.querySelector('h2').textContent : '', line: sec ? sec.querySelector('[data-part=exceptions-line]').textContent : '',
    rows: sec ? [...sec.querySelectorAll('li[data-criterion]')].map(li => ({id: li.dataset.criterion, cls: li.dataset.class,
      label: li.querySelector('.cs').textContent, available: li.querySelector('[data-part=exc-available]').textContent,
      missing: li.querySelector('[data-part=exc-missing]').textContent, reviewers: li.querySelector('[data-part=exc-reviewers]').textContent})) : [],
    acks: [...document.querySelectorAll('[data-part=approve-decision] input[type=checkbox]')].map(c => [c.id, c.parentElement.textContent]),
    reviewLine: (q('[data-part=approve-review]') || {}).textContent || '', reviewTone: (q('[data-part=approve-review]') || {dataset: {}}).dataset.tone,
    failed: (q('[data-part=criterion-failed]') || {}).textContent || '', approve: !!q('#approve'),
    verdict: (q('[data-part=approve-review] .vword') || {}).textContent || '',
    text: q('#panel-approve').textContent};"""


@pytest.mark.parametrize("kind", ["complete", "reviewer", "unverified", "failed"])
def test_verification_exceptions_say_each_class_once_and_as_review_does(ui, tmp_path, kind):
    ids = {"complete": [], "reviewer": ["AC2", "AC3", "AC4"], "unverified": ["AC4"], "failed": ["AC4"]}[kind]
    make_incomplete(ui["world"]["run_dir"], _criteria(kind, ids))
    ready = ("await until(() => document.querySelector('[data-part=criterion-failed]'), 60000); return 1" if kind == "failed"
             else READY)
    page = _open(ui, tmp_path, ready=ready)
    try:
        if kind != "failed":
            _summary(page, "draft_pr")
        got = page.js(EXC)
        page.js("(document.querySelector('[data-part=approve-exceptions]') || document.querySelector('[data-part=approve-candidate]'))"
                ".scrollIntoView({block: 'start'}); return 1")
        _shot(page, f"4-exceptions-{kind}", "desktop")
        tech = page.js(TECH) if kind != "failed" else {}
        page.js("selectTab('review'); await until(() => document.querySelector('#panel-review [data-part=criterion]'), 30000); return 1")
        review = page.js("""return {rows: Object.fromEntries([...document.querySelectorAll('#panel-review [data-part=criterion]')]
            .map(li => [li.dataset.criterion, li.querySelector('.ck-word').textContent])),
          outstanding: (document.querySelector('#panel-review [data-row=outstanding] dd') || {}).textContent || '',
          summary: (document.querySelector('#panel-review [data-row=criteria] dd') || {}).textContent || '',
          text: document.getElementById('panel-review').textContent}""")
        page.js("document.querySelector('#panel-review [data-row=criteria]').scrollIntoView({block: 'start'}); return 1")
        _shot(page, f"10-review-summary-{kind}", "desktop")
        assert not page.errors, page.errors
    finally:
        page.close()
    # Review's one acceptance line is the server's (evidence_view acceptance.summary), in the
    # Approve tab's words.
    assert review["summary"] == {"complete": "4 of 4 verified", "reviewer": "1 of 4 verified; 3 criteria need verification",
                                 "unverified": "3 of 4 verified; 1 criterion needs verification",
                                 "failed": "3 of 4 verified; 1 failed"}[kind], review
    words = got["text"] + " " + review["text"]
    assert "no review" not in words.lower() and "not covered by any passing test, check or review" not in words, words
    if kind == "complete":
        assert got["acceptance"] == "All 4 acceptance criteria verified." and not got["head"], got
        assert [a[0] for a in got["acks"]] == ["ack-read"], got
        assert "need verification" not in got["text"] and "not independently verified" not in got["text"], got
        assert "as not independently verified" not in tech["text"], tech
        return
    if kind == "failed":
        assert got["failed"].startswith("AC4 failed its check"), got
        assert not got["approve"] and got["acks"] == [] and not got["head"], got
        assert got["acceptance"].startswith("Acceptance: 1 failed") and got["verdict"] == "Not approvable", got
        assert "incomplete" not in got["text"].lower(), got
        assert "need verification" not in got["text"] and "not independently verified" not in got["text"], got
        assert review["rows"]["AC4"].lower() == "failed", review
        return
    n = len(ids)
    assert got["acceptance"] == "", got
    # Candidate keeps the review's result with a neutral mark; the exception is said in C only.
    assert "incomplete" not in got["reviewLine"].lower() and got["reviewLine"].startswith("Review complete"), got
    assert got["reviewTone"] == "", got
    assert got["head"] == ("1 criterion needs verification" if n == 1 else f"{n} criteria need verification"), got
    assert got["line"] == ", ".join(ids) + (" is" if n == 1 else " are") + " not independently verified.", got
    # Said once: the heading, the line and the acknowledgement, nowhere else on the tab.
    assert got["text"].count("not independently verified") == 2, got["text"]
    assert [r["id"] for r in got["rows"]] == ids, got
    label = "Reviewer-supported only" if kind == "reviewer" else "Unverified"
    for r in got["rows"]:
        assert r["label"] == f"({label})" and r["missing"], r
        # Review says the same class for the same criterion.
        assert review["rows"][r["id"]].lower() == label.lower(), (r, review["rows"])
        assert f"{r['id']} needs verification ({label.lower()})" in review["outstanding"], review
    if kind == "reviewer":
        assert all(r["reviewers"].startswith("security reviewer, architecture reviewer") for r in got["rows"]), got
        # A reviewer's account is said once, as reviewer support, never as other evidence.
        assert all(r["available"] == "Only reviewer accounts" for r in got["rows"]), got
    ack = ("I understand that 1 criterion has not been independently verified." if n == 1
           else f"I understand that {n} criteria have not been independently verified.")
    assert [a[0] for a in got["acks"]] == ["ack-read", "ack-incomplete"] and got["acks"][1][1] == ack, got
    assert tech["text"].endswith(f"You accept {', '.join(ids)} as not independently verified."), tech


# Reviewer-supported criteria are approved only with both ticks; the server records exactly the
# criteria acknowledged with the approval, and the published facts say so.
def test_acknowledged_criteria_are_recorded_with_the_approval(ui, tmp_path):
    make_incomplete(ui["world"]["run_dir"], _criteria("reviewer", ["AC2", "AC3"]))
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        _summary(page, "draft_pr")
        steps = page.js("""const go = () => document.getElementById('approve'), out = [go().disabled];
          document.getElementById('ack-read').click(); await new Promise(r => setTimeout(r, 400)); out.push(go().disabled);
          document.getElementById('ack-incomplete').click(); await until(() => !go().disabled, 30000); out.push(go().disabled);
          go().click(); return out""")
        code, _ = _run_next(ui, spawned)
        approved = page.js("""await until(() => document.querySelector('[data-part=pub-approved]'), 60000);
          return document.querySelector('[data-part=pub-approved]').textContent""")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert steps == [True, True, False] and code == 0, steps
    [rec] = [r for r in read_publication(RUN) if r["event"] == "approved"]
    assert rec["incomplete_accepted"] == ["AC2", "AC3"], rec
    assert "AC2, AC3" in approved, approved


# What the person typed is kept when the action changes and the tab is drawn again: the summary
# follows the action, the texts stay "Edited by you".
def test_edited_texts_are_kept_across_action_changes_and_redraws(ui, tmp_path):
    msg, title = "fix: total() returns the plain sum\n\nTyped by the person.", "Typed title"
    page = _open(ui, tmp_path)
    try:
        page.js(f"""const set = (id, v) => {{ const f = document.getElementById(id); f.value = v; f.dispatchEvent(new Event('input')); }};
          set('apv-commit-msg', {msg!r}); set('apv-pr-title', {title!r});
          await until(() => document.querySelector('[data-part=message-source][data-source=edited]')); return 1""")
        _choose(page, "prepare_commit")
        _choose(page, "ready_pr")
        page.js("lastLiveKey = 'an earlier answer'; await renderRun(view.id);" + READY.replace("return 1", "")
                + " await until(() => document.getElementById('apv-commit-msg').value.includes('Typed by the person')); return 1")
        got = _summary(page, "ready_pr")
        kept = page.js("""return [document.getElementById('apv-commit-msg').value, document.getElementById('apv-pr-title').value,
          document.querySelector('[data-part=message-source]').dataset.source]""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert kept == [msg, title, "edited"], kept
    assert got["rows"]["Action"] == "Open pull request for review", got


# A long branch name is said whole (never cut) and breaks inside its box: the Approve tab never
# scrolls sideways at a phone's width, Technical details' hashes included.
def test_a_long_branch_name_is_shown_whole_and_never_overflows(ui, tmp_path):
    name = "haskap/" + "-".join(["a-long-feature-branch-name-about-text-statistics"] * 3)
    page = _open(ui, tmp_path, "phone")
    try:
        page.js(f"""const b = document.getElementById('apv-branch'); b.value = {name!r}; b.dispatchEvent(new Event('input'));
          await until(() => {{ const s = document.querySelector('[data-part=approve-summary]');
            return s.dataset.source === 'server' && s.textContent.includes({name!r}); }}, 30000); return 1""")
        page.js("document.querySelector('[data-part=approve-decision] [data-part=technical-details]').open = true; return 1")
        got = page.js(SUMMARY)
        layout = page.js(LAYOUT)
        page.js("document.querySelector('[data-part=approve-summary]').scrollIntoView({block: 'start'}); return 1")
        _shot(page, "5-long-branch", "phone")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["rows"]["From"] == name + " (new branch)", got
    assert not layout["doc"] and layout["over"] == [], layout


# After approval: the stages from the publishing records, their headline naming the active stage
# ("Approval recorded. Validating candidate."), said once (the run header keeps a short status),
# without the summary, and the approval's id folded under Technical details; with reduced
# motion the working mark does not turn. Once GitHub opened it, the published state names the
# pull request and links to it.
def test_progress_follows_the_records_and_ends_with_the_github_link(ui, tmp_path):
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
        _summary(page, "draft_pr")
        page.js("""document.getElementById('ack-read').click(); await until(() => !document.getElementById('approve').disabled, 30000);
          document.getElementById('approve').click(); return 1""")
        flying = page.js("""await until(() => document.querySelector('[data-part=in-flight] [data-part=progress-words]')
            && document.querySelector('[data-part=in-flight] li[data-state=active]')
            && document.querySelector('[data-part=in-flight] [data-part=auth-id]'), 30000);
          const mk = document.querySelector('[data-part=in-flight] .apv-prog-head .apv-mk');
          const id = document.querySelector('[data-part=in-flight] [data-part=auth-id]');
          return {words: document.querySelector('[data-part=in-flight] [data-part=progress-words]').textContent,
            active: document.querySelector('[data-part=in-flight] li[data-state=active]').firstElementChild.nextElementSibling.textContent,
            header: document.querySelector('[data-part=run-summary]').textContent,
            folded: !!id.closest('details[data-part=technical-details]:not([open])'),
            summary: !!document.querySelector('[data-part=approve-summary]'), head: document.querySelector('[data-part=approve-decision] h2').textContent,
            mark: mk.dataset.state, turning: getComputedStyle(mk).animationName};""")
        _shot(page, "6-progress", "desktop")
        # Said while it runs, before the publisher is carried out.
        assert flying["words"] == "Approval recorded. Validating candidate." and not flying["summary"], flying
        assert flying["active"] == "Validating candidate" and flying["folded"], flying
        assert "Approval recorded" not in flying["header"] and "Publishing: validating the candidate" in flying["header"], flying
        assert flying["head"] == "Publishing" and flying["mark"] == "active" and flying["turning"] == "none", flying
        code, _ = _run_next(ui, spawned)
        done = page.js("""await until(() => document.querySelector('[data-part=published] [data-part=pub-pr] a'), 60000);
          const a = document.querySelector('[data-part=pub-pr] a');
          return {head: document.querySelector('[data-part=published] h2').textContent, href: a.href, link: a.textContent,
            summary: !!document.querySelector('[data-part=approve-summary]')}""")
        _shot(page, "7-published", "desktop")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert code == 0
    [pr] = ui["fake"].pulls
    assert done["head"] == f"Draft pull request #{pr['number']} opened" and not done["summary"], done
    assert done["href"] == f"https://github.test/{FULL}/pull/{pr['number']}" and done["link"].startswith(f"#{pr['number']}"), done


# Desktop, tablet and phone: the sections in order (Candidate, Destination and action, Commit
# message, Verification, Final approval), every control labelled, one primary action, and nothing
# wider than the screen with Show criteria and Technical details open.
@pytest.mark.parametrize("size", list(SIZES))
def test_the_approve_tab_fits_desktop_tablet_and_phone(ui, tmp_path, size):
    make_incomplete(ui["world"]["run_dir"], _criteria("reviewer", ["AC2", "AC3", "AC4"]))
    page = _open(ui, tmp_path, size)
    try:
        got = _summary(page, "draft_pr")
        _shot(page, "8-layout-closed", size)
        page.js("""document.querySelector('[data-part=exceptions-criteria]').open = true;
          document.querySelector('[data-part=approve-decision] [data-part=technical-details]').open = true; return 1""")
        layout = page.js(LAYOUT)
        _shot(page, "9-layout-open", size)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["sections"] == ["Candidate", "Destination and action", "Commit message and pull request",
                               "3 criteria need verification", "Final approval"], got
    assert got["primaries"] == 1, got
    assert not layout["doc"] and layout["over"] == [] and layout["unlabelled"] == [], layout
