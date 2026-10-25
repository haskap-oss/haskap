# tests/ui/test_approve_recovery_ui.py
# Purpose: Checks in Chrome what the Approve tab offers after a Git operation fails or is
#   declined: one Try again that resumes the recorded approval after a retryable failure (no second
#   push or pull request), the true reason and a new approval after GitHub refuses a push (never the
#   refused one again), a branch that moved read again and a new branch published, a pull
#   request from the branch the run already pushed, a declined merge, the approval sentence
#   naming the whole edited message, an expired approval offered again (never a Try again), and
#   the approval's id shown with its terminal command.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over the published-run world (tests/support/github_world.py, signed in),
# GitHub stood in by FakeGitHub over a disposable bare repository. GitHub's refusals are made the
# way GitHub makes them: a pre-receive hook in the bare repository that answers GH006 or a policy
# message, or a hidden ref (receive.hideRefs). Each `harness publish --authorization` child the
# page starts is captured and run in process (tests/ui/test_approve_git_ui.py's helpers).
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import subprocess
import time

import pytest

from harness.github import stages
from tests.support.browser import CHROME
from tests.support.github_world import get, git
from tests.support.shots import shots_folder
from tests.ui.test_approve_git_ui import (
    PUBLISHED,
    READY,
    RUN,
    SIZES,
    _approve,
    _capture,
    _choose,
    _open,
    _remote_branch,
    _run_next,
)

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("approve-recovery")
BRANCH = "haskap/total-one-1"

# The Approve tab after a failure: the failure block, its controls and what else is drawn.
FAILED = """await until(() => document.querySelector('[data-part=publish-failed]') && (!document.querySelector('[data-part=published]')
    || document.querySelector('[data-part=published] [data-part=pub-state]')), 60000);
  const q = s => document.querySelector(s), f = q('[data-part=publish-failed]');
  return {kind: f.dataset.kind, next: f.dataset.next, text: f.innerText,
    tryAgain: q('#git-try-again') ? [q('#git-try-again').textContent, q('#git-try-again').disabled] : null,
    refresh: !!q('#git-refresh-branches'), approve: !!q('#approve'), branch: q('#apv-branch') ? q('#apv-branch').value : null,
    candidate: !!q('[data-part=approve-candidate]'), published: q('[data-part=published] h2') ? q('[data-part=published] h2').innerText : '',
    tryAgains: [...document.querySelectorAll('#panel-approve button')].filter(b => b.textContent === 'Try again').length,
    overflow: document.documentElement.scrollWidth > innerWidth + 1};"""


# The sidebar read again now: the pinned boxes' text, the list's text, and whether the run is in
# Needs your attention.
SIDEBAR = """await loadSidebar(); return {jobs: document.getElementById('jobs').innerText,
  list: document.getElementById('list').innerText,
  waiting: !!document.querySelector('#jobs [data-part=waiting] a.conv[data-id="' + view.id + '"]')}"""


# Saves a screenshot of the whole page as name, when screenshots are wanted.
def _shot(page, name, size="desktop"):
    if SHOTS.parts:
        page.screenshot(SHOTS / f"{name}-{size}.png", width=SIZES[size][0])


# Draws the run again from the server, as a poll does.
def _redraw(page):
    page.js("lastLiveKey = 'an earlier answer'; await renderRun(view.id); return 1")


# Reloads the page and waits until the new page has drawn selector.
def _reload(page, selector):
    page.js("window.__before_reload = 1; return 1")
    page.call("Page.reload")
    deadline = time.monotonic() + 60
    while True:
        try:
            if page.js(f"return !window.__before_reload && !!document.querySelector({selector!r})"):
                return
        except AssertionError:
            pass  # the old page was replaced while it ran
        assert time.monotonic() < deadline, f"{selector} not drawn after the reload"
        time.sleep(0.3)


# Makes the bare repository (GitHub's git side) refuse every push to branch with a pre-receive hook
# that prints message, as GitHub's branch rules and organisation hooks do.
def _hook_refuses(bare, branch, message):
    hook = bare / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nwhile read old new ref; do\n"
                    f"  if [ \"$ref\" = \"refs/heads/{branch}\" ]; then echo \"{message}\" >&2; exit 1; fi\n"
                    "done\nexit 0\n")
    hook.chmod(0o755)


# Returns: the publication record's events of kind event.
def _events(event):
    return [r for r in stages.read_publication(RUN) if r.get("event") == event]


# GitHub did not open the pull request after the push (a 502, or a network interruption whose
# answer was lost): the Approve tab says what exists (the pushed branch) and offers exactly one Try
# again, also after a reload; it resumes the recorded authorization, which opens one pull request
# and pushes nothing again. Trying again is not a decision: the run is not in Needs your attention.
@pytest.mark.parametrize("fault, size", [("502", "desktop"), ("502", "phone"), ("network", "desktop")])
def test_a_pull_request_github_did_not_open_is_tried_again_once(ui, tmp_path, fault, size):
    fake = ui["fake"]
    if fault == "502":
        fake.fail_next("POST", "/pulls", status=502, body={"message": "Bad Gateway"})
    else:
        fake.fail_next("POST", "/pulls", network=True, apply=True)
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    try:
        internal = page.js("return (document.querySelector('[data-part=candidate-internal]') || {}).innerText || ''")
        _approve(page)
        code, argv = _run_next(ui, spawned)
        _redraw(page)
        failed = page.js(FAILED)
        side_failed = page.js(SIDEBAR)
        _shot(page, f"d1-{fault}-try-again", size)
        _reload(page, "[data-part=publish-failed] #git-try-again")
        reloaded = page.js(FAILED)
        page.js("document.getElementById('git-try-again').click(); return 1")
        flight = page.js("""await until(() => document.querySelector('[data-part=in-flight]'), 30000);
          return {tryAgain: !!document.getElementById('git-try-again'), approve: !!document.getElementById('approve')}""")
        rcode, rargv = _run_next(ui, spawned, start=1)
        _redraw(page)
        published = page.js(PUBLISHED)
        _shot(page, f"d1-{fault}-after-try-again", size)
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert "Haskap’s own checkpoint" in internal and "Nothing reaches GitHub until you approve" in internal, internal
    assert code != 0
    for f in (failed, reloaded):
        assert f["kind"] == ("pr_create_failed" if fault == "502" else "network") and f["next"] == "resume", f
        assert f["tryAgain"] == ["Try again", False] and f["tryAgains"] == 1, f
        assert f["approve"] is False and f["candidate"] and not f["overflow"], f
    assert failed["published"] == f"Pushed to branch {BRANCH}", failed
    assert not side_failed["waiting"] and "Needs your attention" not in side_failed["jobs"], side_failed
    assert "Publishing failed" in side_failed["list"], side_failed
    assert flight == {"tryAgain": False, "approve": False}, flight
    # The same recorded authorization, carried out again: one pull request, one push.
    auth_id = argv[argv.index("--authorization") + 1]
    assert rargv[rargv.index("--authorization") + 1] == auth_id and rcode == 0
    assert len(fake.pulls) == 1 and published["state"] == "draft_pr_opened", published
    assert [p.get("reused") for p in _events("pushed")] == [False, True]
    assert len(_events("authorized")) == 1


# GitHub refuses the push (a GH006 branch rule, an organisation hook, a hidden ref): the
# Approve tab says GitHub's own reason (not git's closing "Done") and what was kept, offers no Try
# again but the approval controls with another branch suggested, also after a reload; approving the
# refused branch again as it was is refused before anything is sent; a new branch publishes. A new
# approval is the person's decision: the run is in Needs your attention until it publishes.
@pytest.mark.parametrize("how, size", [("gh006", "desktop"), ("gh006", "phone"), ("hook", "desktop"), ("hidden", "desktop")])
def test_a_refused_push_says_why_and_offers_a_new_approval(ui, tmp_path, how, size):
    fake, bare = ui["fake"], ui["world"]["bare"]
    if how == "gh006":
        _hook_refuses(bare, BRANCH, f"error: GH006: Protected branch update failed for refs/heads/{BRANCH}.")
        kind, reason = "protected", f"GH006: Protected branch update failed for refs/heads/{BRANCH}."
    elif how == "hook":
        _hook_refuses(bare, BRANCH, "Pushes to this branch are blocked by the repository policy WIP-7")
        kind, reason = "push_rejected", "(pre-receive hook declined): Pushes to this branch are blocked by the repository policy WIP-7"
    else:
        fake.refuse_pushes_to(BRANCH)
        kind, reason = "protected", "[remote rejected] (deny updating a hidden ref)"
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    try:
        _approve(page)
        code, _ = _run_next(ui, spawned)
        _redraw(page)
        failed = page.js(FAILED)
        side_failed = page.js(SIDEBAR)
        page.js(READY)
        _shot(page, f"d2-{how}-refused", size)
        _reload(page, "#approve")
        page.js(READY)
        reloaded = page.js(FAILED)
        # The refused branch again, as it was: the server's preview refuses it; nothing can be sent.
        again = page.js(f"""const b = document.getElementById('apv-branch'); b.value = {BRANCH!r}; b.dispatchEvent(new Event('input'));
          const r = document.getElementById('ack-read'); if (!r.checked) r.click();
          await until(() => document.querySelector('[data-part=approve-problems] [data-kind=already_refused]'), 30000);
          return {{text: document.querySelector('[data-part=approve-problems]').innerText, disabled: document.getElementById('approve').disabled}}""")
        _shot(page, f"d2-{how}-same-approval-refused", size)
        bound = page.js(f"""const b = document.getElementById('apv-branch'); b.value = {failed['branch']!r}; b.dispatchEvent(new Event('input'));
          await until(() => {{ const s = document.querySelector('[data-part=approve-sentence]');
            return s.dataset.source === 'server' && s.textContent.includes({failed['branch']!r}); }}, 30000);
          return document.querySelector('[data-part=approve-sentence]').textContent""")
        _approve(page)
        ncode, _ = _run_next(ui, spawned, start=1)
        _redraw(page)
        published = page.js(PUBLISHED)
        side_published = page.js(SIDEBAR)
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert code != 0
    assert side_failed["waiting"] and "Needs your attention" in side_failed["jobs"], side_failed
    assert not side_published["waiting"], side_published
    for f in (failed, reloaded):
        assert f["kind"] == kind and f["next"] == "approve_again", f
        assert reason in f["text"] and ": Done" not in f["text"], f["text"]
        # A refused feature branch: the way forward is another branch or action, not "a feature branch".
        assert "another branch" in f["text"] and "publish to a feature branch" not in f["text"], f["text"]
        assert "never sent again" in f["text"] and "evidence are kept" in f["text"], f["text"]
        assert f["tryAgain"] is None and f["approve"] and f["candidate"] and not f["overflow"], f
        assert f["branch"] and f["branch"] != BRANCH, f
        assert f["published"] == "Commit prepared locally", f
    assert again["disabled"] is True and "refused before" in again["text"], again
    # The commit prepared before the refusal is pushed as it is, not created again.
    assert bound.startswith("Push the prepared commit ") and "Create commit" not in bound, bound
    assert ncode == 0 and published["state"] == "draft_pr_opened", published
    [pr] = fake.pulls
    assert pr["head"]["ref"] == failed["branch"]
    assert not git(bare, "rev-parse", "--verify", "--quiet", f"refs/heads/{BRANCH}", check=False)
    # The refused authorization was carried out once only.
    assert len([r for r in _events("failed") if r.get("kind") == kind]) == 1


# For a branch that moved: an existing branch someone pushed to after it was chosen is refused
# (never overwritten); the Approve tab says so, offers reading the branches again (the moved branch
# is then not offered, with why) and a new approval to a new branch, which publishes.
def test_a_branch_that_moved_is_read_again_and_a_new_branch_publishes(ui, tmp_path):
    w = ui["world"]
    _remote_branch(w, "feature/total-fix")
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        page.js("""document.getElementById('apv-mode-existing').click();
          await until(() => document.querySelector('[data-part=approve-sentence][data-source=server]')
            && document.querySelector('[data-part=approve-sentence]').textContent.includes('feature/total-fix'), 30000); return 1""")
        seed = w["tmp"] / "late"
        subprocess.run(["git", "clone", "-q", "-b", "feature/total-fix", str(w["bare"]), str(seed)], check=True, capture_output=True)
        git(seed, "config", "user.email", "t@t"); git(seed, "config", "user.name", "t")
        (seed / "NOTES.md").write_text("someone else's work\n")
        git(seed, "add", "-A"); git(seed, "commit", "-qm", "later work"); git(seed, "push", "-q", "origin", "feature/total-fix")
        moved = git(w["bare"], "rev-parse", "feature/total-fix")
        _approve(page)
        code, _ = _run_next(ui, spawned)
        _redraw(page)
        failed = page.js(FAILED)
        why = page.js("return [...document.querySelectorAll('[data-part=run-summary] .why')].map(e => e.innerText).join(' | ')")
        _shot(page, "d2-diverged-refused")
        page.js("document.getElementById('git-refresh-branches').click();"
                " await until(() => (document.querySelector('[data-part=dest-branches-refused]') || {innerText: ''}).innerText.includes('feature/total-fix'), 30000);"
                + " " + READY)
        refreshed = page.js("""return {existing: !!document.getElementById('apv-mode-existing'), branch: document.getElementById('apv-branch').value,
          refused: document.querySelector('[data-part=dest-branches-refused]').innerText}""")
        _shot(page, "d2-diverged-branches-read-again")
        _approve(page)
        ncode, _ = _run_next(ui, spawned, start=1)
        _redraw(page)
        published = page.js(PUBLISHED)
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert code != 0
    assert failed["kind"] == "branch_diverged" and failed["next"] == "approve_again", failed
    assert "moved since you reviewed it" in failed["text"] and "new branch name" in failed["text"], failed["text"]
    # A branch name keeps its case where the header starts the sentence.
    assert "The branch feature/total-fix moved since you reviewed it" in why and "Feature/" not in why, why
    assert failed["refresh"] and failed["approve"] and failed["tryAgain"] is None, failed
    assert refreshed["existing"] is False and refreshed["branch"] == BRANCH, refreshed
    assert ncode == 0 and published["state"] == "draft_pr_opened", published
    [pr] = ui["fake"].pulls
    assert pr["head"]["ref"] == BRANCH
    assert git(w["bare"], "rev-parse", "feature/total-fix") == moved, "never overwritten"


# After "Commit and push to branch", "Open draft pull request" opens it from the branch the run
# pushed: that branch is the one chosen, with no "already exists" message, the sentence says it is
# already pushed and nothing is pushed, and the pull request comes from it with no second push.
def test_a_pull_request_after_a_push_is_opened_from_the_pushed_branch(ui, tmp_path):
    w = ui["world"]
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        _choose(page, "push_branch")
        _approve(page)
        code, _ = _run_next(ui, spawned)
        _redraw(page)
        page.js(PUBLISHED)
        pushed = git(w["bare"], "rev-parse", BRANCH)
        side_pushed = page.js(SIDEBAR)
        page.js("await until(() => document.getElementById('apv-action-draft_pr'), 30000); return 1")
        _choose(page, "draft_pr")
        got = page.js("""const q = s => document.querySelector(s);
          return {existing: !!q('#apv-mode-existing') && q('#apv-mode-existing').checked, chosen: (q('#apv-existing') || {}).value || '',
            message: q('#apv-branch-msg').textContent, sentence: q('[data-part=approve-sentence]').textContent}""")
        page.js("document.querySelector('[data-part=approve-decision]').scrollIntoView({block: 'start'}); return 1")
        _shot(page, "d3-pull-request-from-the-pushed-branch")
        _approve(page)
        pcode, _ = _run_next(ui, spawned, start=1)
        _redraw(page)
        published = page.js(PUBLISHED)
        side_pr = page.js(SIDEBAR)
        _shot(page, "d3-sidebar-after-pull-request")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert code == 0 and pcode == 0
    # The sidebar says the run's Git state and waits for nothing once the person acted.
    for side, words in ((side_pushed, f"Pushed to branch {BRANCH}"), (side_pr, "Draft pull request #1 opened")):
        assert not side["waiting"] and "Needs your attention" not in side["jobs"] and "Ready for review" not in side["list"], side
        assert words in side["list"], (words, side)
    assert got["existing"] is True and got["chosen"] == BRANCH and "already has" not in got["message"], got
    assert f"Open a draft pull request from {BRANCH} (already pushed)" in got["sentence"], got
    assert "Nothing is pushed" in got["sentence"] and "push it to" not in got["sentence"], got
    assert "Its head is the prepared commit " in got["sentence"], got
    [pr] = ui["fake"].pulls
    assert pr["head"]["ref"] == BRANCH and pr["head"]["sha"] == pushed and pr["draft"] is True
    assert git(w["bare"], "rev-parse", BRANCH) == pushed
    assert [p.get("reused") for p in _events("pushed")] == [False, True]
    assert published["state"] == "draft_pr_opened", published


# Merge has its own Decline: it records the decline and sends nothing, the section then
# says "Merge declined" with only Reconsider (also after a reload), and Reconsider shows the
# controls again. The unmet preconditions say a cause once: a pending required check, not also
# GitHub's "blocked" for the same rule.
def test_a_declined_merge_is_said_and_can_be_reconsidered(ui, tmp_path):
    ui["fake"].protection["main"] = {"required_checks": ["ci"], "required_reviews": 0}
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        _choose(page, "ready_pr")
        _approve(page)
        code, _ = _run_next(ui, spawned)
        _redraw(page)
        page.js(PUBLISHED)
        before = page.js("""await until(() => document.getElementById('merge-decline'), 30000);
          return [...document.querySelectorAll('[data-part=merge-preconditions] li')].map(li => [li.dataset.name, li.dataset.ok, li.textContent])""")
        page.js("document.getElementById('merge-decline').click();"
                " await until(() => document.querySelector('[data-part=merge-declined]'), 30000); return 1")
        declined = page.js("""return {text: document.querySelector('[data-part=merge]').innerText, merge: !!document.getElementById('merge'),
          reconsider: !!document.getElementById('merge-reconsider')}""")
        _shot(page, "d4-merge-declined")
        _reload(page, "[data-part=merge-declined]")
        after = page.js("return {merge: !!document.getElementById('merge'), reconsider: !!document.getElementById('merge-reconsider')}")
        page.js("document.getElementById('merge-reconsider').click(); await until(() => document.getElementById('merge'), 15000); return 1")
        again = page.js("return {declined: !!document.querySelector('[data-part=merge-declined]'), decline: !!document.getElementById('merge-decline')}")
        _shot(page, "d4-merge-reconsidered")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert code == 0
    names = {p[0]: p for p in before}
    assert names["checks"][1] == "false" and "rules" not in names, before
    assert not any("blocked by a branch rule" in p[2] for p in before), before
    assert "Merge declined" in declined["text"] and declined["merge"] is False and declined["reconsider"], declined
    assert after == {"merge": False, "reconsider": True}, after
    assert again == {"declined": False, "decline": True}, again
    assert ui["fake"].merges == [] and len(spawned) == 1
    assert [d["operation"] for d in get(ui, f"/api/run/{RUN}/git/status?live=0")["declined"]] == ["merge_pr"]


# A commit message with a body the person edited: the approval sentence says the whole message
# shown above is what is approved (its number of lines and its subject), the recorded authorization
# holds that sentence, and the published commit carries the whole edited message.
def test_the_sentence_names_the_whole_edited_message(ui, tmp_path):
    w = ui["world"]
    msg = "fix: stop total() adding one\n\nEdited by the person: total([1, 2]) is 3.\nNo other change."
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        said = page.js(f"""const f = document.getElementById('apv-commit-msg'); f.value = {msg!r}; f.dispatchEvent(new Event('input'));
          await until(() => {{ const s = document.querySelector('[data-part=approve-sentence]');
            return s.dataset.source === 'server' && s.textContent.includes('shown above'); }}, 30000);
          return document.querySelector('[data-part=approve-sentence]').textContent""")
        page.js("document.querySelector('[data-part=approve-decision]').scrollIntoView({block: 'start'}); return 1")
        _shot(page, "d9-sentence-whole-message")
        _approve(page)
        code, _ = _run_next(ui, spawned)
        page.js(PUBLISHED)
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert 'with the full commit message shown above (4 lines, beginning "fix: stop total() adding one")' in said, said
    assert code == 0
    [a] = get(ui, f"/api/run/{RUN}/git/status?live=0")["authorizations"]
    assert a["sentence"] == said
    assert git(w["bare"], "log", "-1", "--format=%B", BRANCH).strip() == msg


# Makes the recorded authorization auth_id two days old, as one approved and never started.
def _age(auth_id):
    import json
    from datetime import UTC, datetime, timedelta

    from harness.github.record import PUBLICATION, record_dir

    path = record_dir(RUN) / PUBLICATION
    old = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    rows = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    path.write_text("".join(json.dumps({**r, "ts": old} if r.get("auth_id") == auth_id
                                       and r.get("event") == "authorized" else r) + "\n"
                            for r in rows))


# An approval that never started (its publisher did not run) and is older than a day: the
# Approve tab says it expired and offers the approval again, never a Try again (which would be
# refused); approving again is a new authorization, which publishes.
def test_an_expired_approval_offers_a_new_approval_not_a_try_again(ui, tmp_path):
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        _approve(page)
        deadline = time.monotonic() + 30
        while not spawned:
            assert time.monotonic() < deadline, "the page started nothing"
            time.sleep(0.05)
        argv, child = spawned[0]
        first = argv[argv.index("--authorization") + 1]
        _age(first)
        child.done = True
        _reload(page, "[data-part=publish-failed]")
        failed = page.js(FAILED)
        auth_text = page.js("return (document.querySelector('[data-part=publish-failed] [data-part=auth-id]') || {}).textContent || ''")
        _shot(page, "d10-expired")
        page.js(READY)
        _approve(page)
        code, again = _run_next(ui, spawned, start=1)
        _redraw(page)
        published = page.js(PUBLISHED)
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert failed["kind"] == "expired" and failed["next"] == "approve_again", failed
    assert "This approval expired (not started within 24 hours). Approve again." in failed["text"]
    assert "did not finish" not in failed["text"], failed
    assert failed["tryAgain"] is None and failed["tryAgains"] == 0 and failed["approve"], failed
    assert first in auth_text
    second = again[again.index("--authorization") + 1]
    assert code == 0 and second != first and published["state"] == "draft_pr_opened", published
    assert len(ui["fake"].pulls) == 1 and len(_events("authorized")) == 2


# The recorded authorization's id is shown in small text with the terminal command that
# carries it out: while it runs, when it failed, and once it is published; it is the id the page
# started the publisher with.
def test_the_approval_id_is_shown_with_its_terminal_command(ui, tmp_path):
    ui["fake"].fail_next("POST", "/pulls", status=502, body={"message": "Bad Gateway"})
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    ids = ("return [...document.querySelectorAll('#panel-approve [data-part=auth-id]')]"
           ".map(d => [d.dataset.authId, d.textContent])")
    try:
        _approve(page)
        flying = page.js("await until(() => document.querySelector('[data-part=in-flight]'), 30000); "
                         + ids)
        code, argv = _run_next(ui, spawned)
        _redraw(page)
        page.js(FAILED)
        failed = page.js(ids)
        page.js("document.getElementById('git-try-again').click(); return 1")
        _run_next(ui, spawned, start=1)
        _redraw(page)
        page.js(PUBLISHED)
        published = page.js(ids)
        _shot(page, "d11-approval-id")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    auth_id = argv[argv.index("--authorization") + 1]
    command = f"harness publish {RUN} --authorization {auth_id}"
    assert code != 0
    for shown in (flying, failed, published):
        assert shown and all(a == auth_id and command in t for a, t in shown), shown
