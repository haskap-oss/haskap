# tests/ui/test_approve_git_ui.py
# Purpose: Checks the Approve tab as a Git control surface in Chrome: the action chosen, the
#   authorization text (in Technical details) that says what is authorised, the branch checked
#   as typed, the message edited, the direct commit to the default branch confirmed, an existing
#   branch taken only as a fast-forward, the published state as GitHub reports it, Mark ready for review, and Merge
#   as its own decision. Request changes is in tests/ui/test_request_changes_ui.py, the
#   acknowledgements and stage indicator in tests/ui/test_action_progress_ui.py.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_approve_recovery_ui.py, tests/ui/test_request_changes_ui.py and
#   tests/ui/test_approve_summary_ui.py (page helpers).
#
# The real UI server runs over the published-run world (tests/support/github_world.py, signed
# in). The page is driven as a person drives it: radios, text fields, ticks and the
# one button. The `harness publish --authorization` child the button starts is captured and run
# in process against the UI's stand-in GitHub, so every commit, push, pull request and merge is
# real git in the bare repository. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
import subprocess
import time

import pytest

from harness.github import auth
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import FULL, TOKEN, get, git
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("approve-git")
# The feature branch the server suggests for the world's run (harness.github.branches.suggest).
SUGGESTED = "haskap/total-one-1"
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
RUN = "run-1"

# The Approve tab is drawn from the server's plan, its draft and its previewed sentence.
# Ready: the server's sentence, the message, and the suggested branch name checked by the server too.
READY = """await until(() => document.querySelector('[data-part=approve-sentence][data-source=server]')
  && document.getElementById('apv-commit-msg') && document.getElementById('apv-branch-msg').dataset.checked === 'true', 60000);
  return 1"""


# Stand-in for one spawned `harness publish --authorization` child: running until the test has
# run its argv in process (the page reads a child that exited without a record as a failure).
class _Child:
    pid = 1

    # Not done yet.
    def __init__(self):
        self.done = False

    # None while running, 0 once done.
    def poll(self):
        return 0 if self.done else None


# Replaces the server's spawn: each spawn's argv is kept with a _Child for it.
# Returns: the list of [argv, child] it fills.
def _capture(ui):
    spawned: list[list] = []

    # Keeps the argv and returns the child standing in for it.
    def spawn(argv, **_kw):
        child = _Child()
        spawned.append([list(argv), child])
        return child

    ui["state"].spawn = spawn
    return spawned


# Waits for the next spawned child the page started and runs its argv in process, as the child
#   would, against the UI's stand-in GitHub.
# Returns: the cli exit code and the argv.
# Errors: AssertionError when nothing is spawned within 30 s or it is not an authorization.
def _run_next(ui, spawned, start=0):
    from harness import cli
    from harness.github import client as gh_client

    deadline = time.monotonic() + 30
    while len(spawned) <= start:
        assert time.monotonic() < deadline, "the page started nothing"
        time.sleep(0.05)
    argv, child = spawned[start]
    assert argv[1:3] == ["-m", "harness.cli"] and "--authorization" in argv, argv
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cli, "_config_for", lambda _args: ui["config"])
        mp.setattr(gh_client, "urllib_transport", ui["fake"])
        code = cli.main(argv[3:])
    child.done = True
    return code, argv


# Opens a signed-in Chrome page at size on the run's Approve tab, drawn and ready.
# Returns: the Page.
def _open(ui, tmp_path, size="desktop"):
    from tests.support.browser import Page

    auth.save_token(TOKEN)
    page = Page(tmp_path / f"chrome-{size}", *SIZES[size])
    signin.open_signed_in(page, ui, f"/#run/{RUN}/approve")
    page.js(READY)
    return page


# Chooses action id on the page and waits for the server's sentence for it.
def _choose(page, action):
    page.js(f"""document.getElementById('apv-action-{action}').click();
      await until(() => {{ const s = document.querySelector('[data-part=approve-sentence]');
        return s.dataset.action === '{action}' && s.dataset.source === 'server'; }}, 30000); return 1""")


# Ticks "I have reviewed this change", waits for the button to enable and presses it.
def _approve(page):
    page.js("""const r = document.getElementById('ack-read'); if (!r.checked) r.click();
      await until(() => !document.getElementById('approve').disabled, 30000);
      document.getElementById('approve').click(); return 1""")


# Saves a screenshot of the whole page as name (desktop or phone width), when screenshots are wanted.
def _shot(page, name, size="desktop"):
    if SHOTS.parts:
        page.screenshot(SHOTS / f"{name}-{size}.png", width=SIZES[size][0])


# Scrolls the part named by selector into view (for a screenshot of one section).
def _show(page, selector):
    page.js(f"document.querySelector('{selector}').scrollIntoView({{block: 'start'}}); return 1")


# The Approve tab's state for a test: its sentence, button, branch message, sections and errors.
STATE = """const q = s => document.querySelector(s);
  return {sentence: (q('[data-part=approve-sentence]') || {}).textContent || '',
    source: (q('[data-part=approve-sentence]') || {dataset: {}}).dataset.source || '',
    button: q('#approve') ? [q('#approve').textContent, q('#approve').disabled] : null,
    branchMsg: q('#apv-branch-msg') ? [q('#apv-branch-msg').textContent, q('#apv-branch-msg').dataset.ok] : null,
    sections: [...document.querySelectorAll('#panel-approve section.apv > h2')].map(h => h.textContent),
    actions: [...document.querySelectorAll('input[name=apv-action]')].map(r => r.value),
    prFields: q('[data-part=message-pr]') ? !q('[data-part=message-pr]').hidden : null,
    source2: (q('[data-part=message-source]') || {dataset: {}}).dataset.source || '',
    base: (q('[data-part=dest-base] .v') || {dataset: {}}).dataset.branch || '',
    overflow: document.documentElement.scrollWidth > innerWidth + 1};"""


# Waits for the published section to show the state GitHub reports, and returns its facts.
PUBLISHED = """await until(() => document.querySelector('[data-part=published] [data-part=pub-state]'), 60000);
  const q = s => document.querySelector(s);
  return {state: q('[data-part=pub-state] .v').dataset.state, head: q('[data-part=published] h2').innerText,
    pr: q('[data-part=pub-pr] .v') ? [q('[data-part=pub-pr] .v').dataset.number, q('[data-part=pub-pr] a') ? q('[data-part=pub-pr] a').href : ''] : null,
    text: q('[data-part=published]').innerText, merge: !!q('[data-part=merge]'), approve: !!q('#approve')};"""


# The default action is a draft pull request against the repository's real default branch: the
# tab has the four sections, offers the four allowed branch actions, says the exact sentence
# (the server's preview) and after approval shows the pull request GitHub opened, by its real
# number (#2: the repository already has one), with Merge as its own section.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_draft_pull_request_is_the_default_and_the_published_state_has_its_real_number(ui, tmp_path, size):
    fake = ui["fake"]
    # Someone else's open pull request: this run's is #2, not #1.
    fake.pulls.append({"number": 1, "html_url": f"https://github.test/{FULL}/pull/1", "draft": False,
                       "state": "open", "merged": False, "title": "other", "body": "",
                       "head": {"ref": "someone/else", "sha": ui["world"]["base_sha"], "repo": {"full_name": FULL}},
                       "base": {"ref": "main", "repo": {"full_name": FULL}}})
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    try:
        ready = page.js(STATE)
        _shot(page, "1-ready", size)
        _show(page, "[data-part=approve-decision]")
        _shot(page, "2-sentence-draft-pr", size)
        _approve(page)
        code, _ = _run_next(ui, spawned)
        published = page.js(PUBLISHED)
        _shot(page, "3-published-draft-pr", size)
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert ready["sections"] == ["Candidate", "Destination and action", "Commit message and pull request", "Final approval"], ready
    assert ready["actions"][:4] == ["prepare_commit", "push_branch", "draft_pr", "ready_pr"], ready
    assert ready["base"] == "main" and ready["prFields"] is True and not ready["overflow"], ready
    assert ready["button"] == ["Approve and open draft PR", True], ready
    assert "draft pull request" in ready["sentence"] and "Nothing is merged." in ready["sentence"], ready
    assert SUGGESTED in ready["sentence"] and "into main" in ready["sentence"], ready
    assert code == 0
    [_, pr] = fake.pulls
    assert pr["number"] == 2 and pr["draft"] is True and pr["base"]["ref"] == "main"
    assert git(ui["world"]["bare"], "rev-parse", SUGGESTED) == pr["head"]["sha"]
    assert published["state"] == "draft_pr_opened" and published["head"] == "Draft pull request #2 opened", published
    assert published["pr"] == ["2", f"https://github.test/{FULL}/pull/2"], published
    assert pr["head"]["sha"][:12] in published["text"] and "into main" in published["text"], published
    assert published["merge"] and not published["approve"], published
    # What was authorised is the authorization text the page showed, word for word.
    [auth_rec] = get(ui, f"/api/run/{RUN}/git/status?live=0")["authorizations"]
    assert auth_rec["sentence"] == ready["sentence"], (auth_rec["sentence"], ready["sentence"])


# A ready-for-review pull request is a separate, explicit choice: its sentence says so and GitHub
# gets a pull request that is not a draft.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_ready_for_review_pull_request_is_opened_only_when_chosen(ui, tmp_path, size):
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    try:
        _choose(page, "ready_pr")
        got = page.js(STATE)
        _show(page, "[data-part=approve-decision]")
        _shot(page, "2-sentence-ready-pr", size)
        _approve(page)
        code, _ = _run_next(ui, spawned)
        published = page.js(PUBLISHED)
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert got["button"][0] == "Approve and open PR for review" and "draft" not in got["sentence"].lower(), got
    assert code == 0
    [pr] = ui["fake"].pulls
    assert pr["draft"] is False
    assert published["state"] in ("pr_ready_for_review", "ready_to_merge", "checks_pending"), published
    assert published["head"].startswith("Pull request #1 "), published


# Prepare commit makes the approved commit locally and pushes nothing: GitHub's repository is
# unchanged, no pull request is opened, the PR fields are not shown, and the tab then says the
# commit was prepared and still offers the next step.
@pytest.mark.parametrize("size", list(SIZES))
def test_prepare_commit_pushes_nothing(ui, tmp_path, size):
    bare = ui["world"]["bare"]
    refs = git(bare, "for-each-ref", "--format=%(refname) %(objectname)")
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    try:
        _choose(page, "prepare_commit")
        got = page.js(STATE)
        _show(page, "[data-part=approve-decision]")
        _shot(page, "2-sentence-prepare-commit", size)
        _approve(page)
        code, _ = _run_next(ui, spawned)
        done = page.js("""await until(() => document.querySelector('[data-part=pub-state] .v[data-state=commit_prepared_locally]'), 60000);
          await until(() => document.getElementById('approve'), 30000);
          // A poll's redraw can land between the waits and the reads: wait for every part read.
          await until(() => document.querySelector('[data-part=published] h2')
            && document.querySelector('[data-part=pub-commit] .k'), 30000);
          return {head: document.querySelector('[data-part=published] h2').innerText, again: !!document.getElementById('approve'),
            commit: document.querySelector('[data-part=pub-commit] .k').textContent};""")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert got["prFields"] is False and got["sections"][2] == "Commit message", got
    assert "Nothing is pushed" in got["sentence"] or "not pushed" in got["sentence"].lower(), got
    assert got["button"][0] == "Prepare commit", got
    assert code == 0
    assert git(bare, "for-each-ref", "--format=%(refname) %(objectname)") == refs, "nothing was pushed"
    assert ui["fake"].pulls == []
    # A commit only prepared locally is never called published.
    assert done == {"head": "Commit prepared locally", "again": True, "commit": "Prepared commit"}, done


# Commit and push to branch pushes the approved commit, with the approved message and the
# candidate's files, to the new branch, and opens no pull request.
@pytest.mark.parametrize("size", list(SIZES))
def test_push_to_a_branch_opens_no_pull_request(ui, tmp_path, size):
    w = ui["world"]
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    try:
        _choose(page, "push_branch")
        got = page.js(STATE)
        _show(page, "[data-part=approve-decision]")
        _shot(page, "2-sentence-push-branch", size)
        message = page.js("return document.getElementById('apv-commit-msg').value")
        _approve(page)
        code, _ = _run_next(ui, spawned)
        published = page.js(PUBLISHED)
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert got["button"][0] == "Approve and push branch" and got["prFields"] is False, got
    assert code == 0 and ui["fake"].pulls == []
    head = git(w["bare"], "rev-parse", SUGGESTED)
    assert git(w["bare"], "rev-parse", head + "^{tree}") == git(w["copy"], "rev-parse", w["tip"] + "^{tree}")
    assert git(w["bare"], "log", "-1", "--format=%B", head).strip() == message.strip()
    assert published["state"] == "published_to_branch" and not published["merge"], published


# What the person typed is what is published: an edited commit message, pull request title and
# description are kept across a redraw, said as "Edited by you", and are exactly the pushed
# commit's message and the pull request's title and body.
@pytest.mark.parametrize("size", list(SIZES))
def test_the_published_message_title_and_body_are_the_edited_text(ui, tmp_path, size):
    w = ui["world"]
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    msg = "fix: stop total() adding one\n\nEdited by the person: total([1, 2]) is 3."
    title, body = "fix: total() returns the plain sum", "## Summary\nEdited description.\n\n## Verification\nAs recorded."
    try:
        page.js(f"""const set = (id, v) => {{ const f = document.getElementById(id); f.value = v; f.dispatchEvent(new Event('input')); }};
          set('apv-commit-msg', {msg!r}); set('apv-pr-title', {title!r}); set('apv-pr-body', {body!r});
          await until(() => document.querySelector('[data-part=message-source][data-source=edited]')); return 1""")
        # A redraw (a changed poll answer) keeps the edits.
        page.js("lastLiveKey = 'an earlier answer'; await renderRun(view.id);" + READY.replace("return 1", "")
                + " await until(() => document.getElementById('apv-commit-msg').value.includes('Edited by the person')); return 1")
        kept = page.js("""return [document.getElementById('apv-commit-msg').value, document.getElementById('apv-pr-title').value,
          document.getElementById('apv-pr-body').value, document.querySelector('[data-part=message-source]').dataset.source]""")
        _show(page, "[data-part=approve-message]")
        _shot(page, "4-editing-drafts", size)
        _approve(page)
        code, _ = _run_next(ui, spawned)
        page.js(PUBLISHED)
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert kept == [msg, title, body, "edited"], kept
    assert code == 0
    [pr] = ui["fake"].pulls
    assert (pr["title"], pr["body"]) == (title, body)
    head = git(w["bare"], "rev-parse", SUGGESTED)
    assert git(w["bare"], "log", "-1", "--format=%B", head).strip() == msg


# A long pull request title is shown whole in its field at every width (it wraps; nothing is cut
# off to the side or below), and it stays one line of exactly the text typed: Enter adds no line,
# and the server's sentence quotes it as typed.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_long_pull_request_title_wraps_and_stays_the_text_typed(ui, tmp_path, size):
    title = ("Count a partial last page in total_pages so that a list whose length is not a "
             "multiple of the page size reports every page, reviewed by hand")
    page = _open(ui, tmp_path, size)
    try:
        page.click("#apv-pr-title")
        page.js("document.getElementById('apv-pr-title').select(); return 1")
        page.type(title)
        page.press("Enter")
        got = page.js(f"""await until(() => (document.querySelector('[data-part=approve-sentence][data-source=server]') || {{}})
            .textContent.includes({json.dumps(title)}), 30000);
          const f = document.getElementById('apv-pr-title'), r = f.getBoundingClientRect(), line = parseFloat(getComputedStyle(f).lineHeight);
          return {{value: f.value, cutX: f.scrollWidth > f.clientWidth + 1, cutY: f.scrollHeight > f.clientHeight + 1,
            lines: Math.round(r.height / line), inside: r.right <= innerWidth + 1}}""")
        _show(page, "[data-part=approve-message]")
        _shot(page, "4b-long-title", size)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["value"] == title and not got["cutX"] and not got["cutY"] and got["inside"], got
    if size == "phone":
        assert got["lines"] >= 2, got


# A tab that read the message before a newer edit (made in another tab) cannot approve the older
# text: the approval is refused with "This text was changed after you read it.", nothing starts,
# the drafts record keeps the newer edit, and the tab shows the newer text to read again.
def test_a_stale_tab_cannot_approve_the_text_it_read_before_a_newer_edit(ui, tmp_path):
    from harness.github import drafts

    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        cid = page.js("return document.querySelector('[data-part=approve-summary]') && (await api('/api/run/run-1/git')).candidate.candidate_id")
        was = drafts.peek(RUN, cid)
        newer = drafts.save(RUN, cid, commit_message=was["commit_message"], pr_title="Keep total() exact",
                            pr_body=was["pr_body"])
        _approve(page)
        got = page.js("""await until(() => document.querySelector('#panel-approve [data-part=error-box][data-kind=text_changed]'), 30000);
          await until(() => document.getElementById('apv-pr-title').value === 'Keep total() exact', 30000);
          const e = document.querySelector('#panel-approve [data-part=error-box][data-kind=text_changed]');
          return {said: e.innerText, button: document.getElementById('approve').textContent}""")
        _shot(page, "4c-text-changed-refused")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert "This text was changed after you read it." in got["said"] and "Read it again." in got["said"], got
    assert spawned == [] and drafts.peek(RUN, cid) == newer, spawned
    assert ui["fake"].pulls == []


# An invalid branch name is said inline as it is typed and keeps the button disabled; the base
# branch and a branch the repository already has (a diverged one among them) are refused as a
# new branch; a valid name enables the button again.
@pytest.mark.parametrize("size", list(SIZES))
def test_branch_names_are_checked_inline_and_a_diverged_branch_is_not_offered(ui, tmp_path, size):
    w = ui["world"]
    # haskap/old on GitHub: a commit that is not on the candidate's line (diverged).
    seed = w["tmp"] / "other"
    subprocess.run(["git", "clone", "-q", str(w["bare"]), str(seed)], check=True, capture_output=True)
    git(seed, "config", "user.email", "t@t"); git(seed, "config", "user.name", "t")
    git(seed, "checkout", "-q", "-b", "haskap/old")
    (seed / "src" / "app.py").write_text("def total(xs):\n    return 0\n")
    git(seed, "commit", "-qam", "unrelated"); git(seed, "push", "-q", "origin", "haskap/old")
    page = _open(ui, tmp_path, size)
    out = {}
    try:
        page.js("document.querySelector('[data-part=dest-branch]').scrollIntoView(); return 1")
        for name in ("bad name..", "main", "haskap/old", "haskap/fix-total-by-hand"):
            out[name] = page.js(f"""const b = document.getElementById('apv-branch'); b.value = {name!r}; b.dispatchEvent(new Event('input'));
              const r = document.getElementById('ack-read'); if (!r.checked) r.click();
              await until(() => document.getElementById('apv-branch-msg').textContent !== '' || {name!r} === 'haskap/fix-total-by-hand', 15000);
              await new Promise(z => setTimeout(z, 700));
              {STATE}""")
            if name == "bad name..":
                _shot(page, "5-invalid-branch", size)
        offered = page.js("return [...document.querySelectorAll('#apv-existing option')].map(o => o.value)")
        assert not page.errors, page.errors
    finally:
        page.close()
    bad = out["bad name.."]
    assert bad["branchMsg"][1] == "false" and "cannot contain" in bad["branchMsg"][0] and bad["button"][1], bad
    assert out["main"]["branchMsg"][1] == "false" and "base branch" in out["main"]["branchMsg"][0] and out["main"]["button"][1], out["main"]
    old = out["haskap/old"]
    # Refused as a new name: by the page from the repository's branch list, or by the server.
    assert old["branchMsg"][1] == "false" and old["button"][1], old
    assert ("already has a branch haskap/old" in old["branchMsg"][0] or "haskap/old already exists" in old["branchMsg"][0]), old
    good = out["haskap/fix-total-by-hand"]
    assert good["branchMsg"][1] == "true" and good["button"][1] is False, good
    assert "haskap/fix-total-by-hand" in good["sentence"], good
    assert "haskap/old" not in offered, offered


# A protected default branch: the base says "protected", and committing directly to it is not
# offered (said under Advanced, with GitHub's reason); the branch actions stay available.
def test_a_protected_default_branch_is_not_offered_for_a_direct_commit(ui, tmp_path):
    ui["fake"].protection["main"] = {"required_checks": ["ci"], "required_reviews": 1}
    page = _open(ui, tmp_path)
    try:
        got = page.js(STATE)
        adv = page.js("""const a = document.querySelector('[data-part=dest-advanced]'); if (a) a.open = true;
          return {base: document.querySelector('[data-part=dest-base]').innerText, direct: !!document.getElementById('apv-action-direct_commit'),
            refused: (document.querySelector('[data-part=direct-refused]') || {}).innerText || ''};""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "protected" in adv["base"], adv
    assert not adv["direct"] and "not offered" in adv["refused"], adv
    assert "draft_pr" in got["actions"] and "direct_commit" not in got["actions"], got


# A direct commit to an unprotected default branch is an advanced choice with its own
# confirmation (repository, branch, commit, files, checks, consequences): the button stays
# disabled until it is ticked, then the approved commit lands on main and no pull request opens.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_direct_commit_to_the_default_branch_needs_its_own_confirmation(ui, tmp_path, size):
    w = ui["world"]
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    try:
        page.js("document.querySelector('[data-part=dest-advanced]').open = true; return 1")
        _choose(page, "direct_commit")
        before = page.js("""const r = document.getElementById('ack-read'); if (!r.checked) r.click();
          await new Promise(z => setTimeout(z, 500));
          return {disabled: document.getElementById('approve').disabled, confirm: document.querySelector('[data-part=direct-confirm]').innerText,
            sentence: document.querySelector('[data-part=approve-sentence]').textContent, label: document.getElementById('approve').textContent};""")
        _show(page, "[data-part=approve-decision]")
        _shot(page, "6-direct-main-confirmation", size)
        page.js("document.getElementById('ack-direct').click(); await until(() => !document.getElementById('approve').disabled, 30000);"
                " document.getElementById('approve').click(); return 1")
        code, _ = _run_next(ui, spawned)
        page.js("await until(() => document.querySelector('[data-part=pub-state]'), 60000); return 1")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert before["disabled"] and before["label"] == "Approve and commit to main", before
    # The stronger confirmation says what the summary above it does not: protection, checks and
    # consequences, with its own tick.
    for k in ("Protection", "Checks", "Consequences", "I authorise committing this candidate directly to main"):
        assert k in before["confirm"], (k, before["confirm"])
    assert "main" in before["sentence"], before
    assert code == 0 and ui["fake"].pulls == []
    main = git(w["bare"], "rev-parse", "main")
    assert git(w["bare"], "rev-parse", main + "^") == w["base_sha"]
    assert git(w["bare"], "rev-parse", main + "^{tree}") == git(w["copy"], "rev-parse", w["tip"] + "^{tree}")


# Merge appears only once a pull request is open, as its own section: for a draft pull request
# whose required check has not reported, each unmet precondition is listed and Merge stays
# disabled even with its confirmation ticked; nothing is merged.
@pytest.mark.parametrize("size", list(SIZES))
def test_merge_lists_its_unmet_preconditions_and_stays_disabled(ui, tmp_path, size):
    ui["fake"].protection["main"] = {"required_checks": ["ci"], "required_reviews": 0}
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    try:
        before = page.js("return !!document.querySelector('[data-part=merge]')")
        _approve(page)
        code, _ = _run_next(ui, spawned)
        page.js(PUBLISHED)
        got = page.js("""await until(() => document.getElementById('merge'), 30000);
          document.getElementById('ack-merge').click();
          const pre = [...document.querySelectorAll('[data-part=merge-preconditions] li')].map(li => [li.dataset.name, li.dataset.ok, li.textContent]);
          return {pre, disabled: document.getElementById('merge').disabled, methods: [...document.querySelectorAll('input[name=apv-merge-method]')].map(r => r.value),
            del: document.getElementById('merge-delete-branch').checked};""")
        _show(page, "[data-part=merge]")
        _shot(page, "7-merge-preconditions", size)
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert before is False and code == 0
    unmet = {p[0] for p in got["pre"] if p[1] != "true"}
    assert "ready" in unmet and "checks" in unmet, got["pre"]
    assert got["disabled"] is True and got["del"] is False, got
    assert got["methods"] == ["merge", "squash", "rebase"], got
    assert ui["fake"].merges == [] and len(spawned) == 1


# An authorised merge, in isolation: a ready pull request with its check passed is merged only
# after its own confirmation, with the method chosen (only the repository's allowed ones are
# offered), the branch kept because its deletion was not ticked, and the page then says Merged
# because GitHub merged it.
def test_an_authorised_merge_uses_the_chosen_method_and_keeps_the_branch(ui, tmp_path):
    fake, bare = ui["fake"], ui["world"]["bare"]
    fake.merge_methods = {"merge": False, "squash": True, "rebase": True}
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        _choose(page, "ready_pr")
        _approve(page)
        code, _ = _run_next(ui, spawned)
        page.js(PUBLISHED)
        [pr] = fake.pulls
        fake.check_runs[pr["head"]["sha"]] = [{"name": "ci", "status": "completed", "conclusion": "success"}]
        page.js("lastLiveKey = 'an earlier answer'; await renderRun(view.id); await until(() => document.getElementById('merge'), 30000); return 1")
        got = page.js("""const go = document.getElementById('merge'); const methods = [...document.querySelectorAll('input[name=apv-merge-method]')].map(r => r.value);
          const before = go.disabled; document.getElementById('merge-method-rebase').click();
          document.getElementById('ack-merge').click(); await until(() => !document.getElementById('merge').disabled, 15000);
          const s = document.querySelector('[data-part=merge-sentence]'), sentence = s.innerText, source = s.dataset.source;
          document.getElementById('merge').click(); return {methods, before, sentence, source};""")
        mcode, _ = _run_next(ui, spawned, start=1)
        merged = page.js("""lastLiveKey = 'an earlier answer'; await renderRun(view.id);
          await until(() => document.querySelector('[data-part=pub-state] .v[data-state=merged]'), 60000);
          return {merge: !!document.querySelector('[data-part=merge]'), head: document.querySelector('[data-part=published] h2').innerText};""")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert code == 0 and mcode == 0
    assert got["methods"] == ["squash", "rebase"] and got["before"] is True, got
    # The server's sentence (its preview), naming the method as GitHub does, and the one recorded.
    assert got["source"] == "server" and "by rebase (\"Rebase and merge\" on GitHub)" in got["sentence"], got
    assert "is kept" in got["sentence"], got
    assert [a["sentence"] for a in get(ui, f"/api/run/{RUN}/git/status?live=0")["authorizations"]
            if a["operation"] == "merge_pr"] == [got["sentence"]], got
    [m] = fake.merges
    assert m["method"] == "rebase" and m["head"] == pr["head"]["sha"]
    assert git(bare, "rev-parse", "--verify", "--quiet", "refs/heads/" + pr["head"]["ref"], check=False), "the branch is kept"
    assert merged == {"merge": False, "head": "Pull request #1 merged"}, merged
    assert get(ui, f"/api/run/{RUN}/git/status?live=0")["git_state"] == "merged"


# A draft pull request is marked ready for review only by its own click, whose sentence (the
# server's) says nothing is merged: GitHub's pull request is then ready, nothing is merged, and Merge's
# "ready" precondition is met.
def test_a_draft_pull_request_is_marked_ready_by_its_own_decision(ui, tmp_path):
    fake = ui["fake"]
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        _approve(page)
        code, _ = _run_next(ui, spawned)
        page.js(PUBLISHED)
        # The button is enabled once the server's sentence is shown (its preview).
        said = page.js("await until(() => document.getElementById('mark-ready') && !document.getElementById('mark-ready').disabled, 30000);"
                       " return document.querySelector('[data-part=mark-ready-sentence][data-source=server]').innerText")
        page.js("document.getElementById('mark-ready').click(); return 1")
        rcode, _ = _run_next(ui, spawned, start=1)
        after = page.js("""lastLiveKey = 'an earlier answer'; await renderRun(view.id);
          await until(() => document.getElementById('merge') && !document.getElementById('mark-ready'), 60000);
          return [...document.querySelectorAll('[data-part=merge-preconditions] li')].map(li => [li.dataset.name, li.dataset.ok]);""")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert code == 0 and rcode == 0
    assert said == "Mark draft PR #1 ready for review. Nothing is merged.", said
    [pr] = fake.pulls
    assert pr["draft"] is False and fake.merges == []
    assert ["ready", "true"] in after, after


# Makes branch name on GitHub (the bare repository): at the run's base, or, with diverged, at one
# commit on top of main that changes src/app.py otherwise (history the approved commit does not
# hold).
def _remote_branch(w, name, diverged=False):
    if not diverged:
        git(w["bare"], "branch", name, w["base_sha"])
        return git(w["bare"], "rev-parse", name)
    seed = w["tmp"] / ("seed-" + name.replace("/", "-"))
    subprocess.run(["git", "clone", "-q", str(w["bare"]), str(seed)], check=True, capture_output=True)
    git(seed, "config", "user.email", "t@t"); git(seed, "config", "user.name", "t")
    git(seed, "checkout", "-q", "-b", name)
    (seed / "src" / "app.py").write_text("def total(xs):\n    return 0\n")
    git(seed, "commit", "-qam", "other work"); git(seed, "push", "-q", "origin", name)
    return git(w["bare"], "rev-parse", name)


# An eligible existing branch (at the run's base) is offered and publishing to it is a
# fast-forward: the branch then holds the approved commit, whose parent is the branch's old
# head, and the pull request comes from it. A diverged branch is not offered, and is refused as
# a new name.
@pytest.mark.parametrize("size", list(SIZES))
def test_an_eligible_existing_branch_takes_a_fast_forward_and_a_diverged_one_is_not_offered(ui, tmp_path, size):
    w = ui["world"]
    old = _remote_branch(w, "feature/total-fix")
    _remote_branch(w, "haskap/other", diverged=True)
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    try:
        got = page.js("""document.getElementById('apv-mode-existing').click();
          await until(() => { const s = document.querySelector('[data-part=approve-sentence]');
            return s.dataset.source === 'server' && s.textContent.includes('feature/total-fix'); }, 30000);
          return {offered: [...document.querySelectorAll('#apv-existing option')].map(o => o.value),
            refused: (document.querySelector('[data-part=dest-branches-refused]') || {}).innerText || '',
            name: document.querySelector('[data-part=dest-branch-name]').hidden,
            sentence: document.querySelector('[data-part=approve-sentence]').textContent};""")
        _show(page, "[data-part=approve-destination]")
        _shot(page, "10-existing-branch", size)
        _approve(page)
        code, _ = _run_next(ui, spawned)
        page.js(PUBLISHED)
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert got["offered"] == ["feature/total-fix"] and got["name"] is True, got
    assert "haskap/other" in got["refused"], got
    assert "feature/total-fix" in got["sentence"], got
    assert code == 0
    head = git(w["bare"], "rev-parse", "feature/total-fix")
    assert head != old and git(w["bare"], "rev-parse", head + "^") == old, "a fast-forward of the branch"
    [pr] = ui["fake"].pulls
    assert pr["head"]["ref"] == "feature/total-fix" and pr["head"]["sha"] == head


# An existing branch that moves after the person chose it (someone else's commit lands on it)
# is refused when they approve: never overwritten, the page says why, nothing is pushed and no
# pull request is opened.
def test_an_existing_branch_that_diverged_after_it_was_chosen_is_refused(ui, tmp_path):
    w = ui["world"]
    old = _remote_branch(w, "feature/total-fix")
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        page.js("""document.getElementById('apv-mode-existing').click();
          await until(() => document.querySelector('[data-part=approve-sentence][data-source=server]')
            && document.querySelector('[data-part=approve-sentence]').textContent.includes('feature/total-fix'), 30000); return 1""")
        # Someone else's commit lands on it now, from history the approved commit does not hold.
        seed = w["tmp"] / "late"
        subprocess.run(["git", "clone", "-q", "-b", "feature/total-fix", str(w["bare"]), str(seed)], check=True, capture_output=True)
        git(seed, "config", "user.email", "t@t"); git(seed, "config", "user.name", "t")
        (seed / "NOTES.md").write_text("someone else's work\n")
        git(seed, "add", "-A"); git(seed, "commit", "-qm", "later work"); git(seed, "push", "-q", "origin", "feature/total-fix")
        moved = git(w["bare"], "rev-parse", "feature/total-fix")
        page.js("""const r = document.getElementById('ack-read'); if (!r.checked) r.click();
          await until(() => !document.getElementById('approve').disabled, 30000);
          document.getElementById('approve').click(); return 1""")
        # Refused before or when it pushes: by the route, or by the child, which checks the head.
        code = None
        if page.js("await new Promise(r => setTimeout(r, 1500)); return !document.querySelector('[data-part=approve-result] .problem')"):
            code, _ = _run_next(ui, spawned)
        said = page.js("""lastLiveKey = 'an earlier answer'; await renderRun(view.id);
          await until(() => document.querySelector('[data-part=approve-result] .problem')
          || document.querySelector('[data-part=publish-failed]'), 30000);
          const e = document.querySelector('[data-part=approve-result] .problem') || document.querySelector('[data-part=publish-failed]');
          return [e.dataset.kind || '', e.innerText];""")
        _shot(page, "11-existing-branch-diverged-refused")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert old != moved and code != 0, code
    assert ui["fake"].pulls == [], said
    assert "feature/total-fix" in said[1] and ("moved" in said[1] or "diverged" in said[1]), said
    assert git(w["bare"], "rev-parse", "feature/total-fix") == moved, "nothing was pushed"
