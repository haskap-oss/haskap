# tests/github/test_git_activity_steps.py
# Purpose: Checks that Activity lists each Git step a run's publication record holds, each at
#   the time it recorded: the prepared commit, a refused push, the push tried again to another
#   branch, a pull request GitHub failed to open and opened when resumed, marked ready, a
#   declined merge, the state GitHub reported and the merge; that a step whose record has no
#   time shows none (never a made-up one); and that the run page draws them so in Chrome.
# Used by: pytest (scripts/run_tests.py collects it).
# Real git throughout: a bare repository stands in for GitHub's git side and FakeGitHub
#   (tests/support/github_world.py) for its API.

from __future__ import annotations

from datetime import datetime

import pytest

from harness.github import publish as pub
from harness.github import stages
from harness.github.client import GitHubClient, GitHubError
from harness.github.record import append, publication_state
from tests.support.browser import CHROME
from tests.support.github_world import FULL, TOKEN

TAKEN = "haskap/fix-total-1"
OTHER = "haskap/fix-total-2"
MESSAGE = "fix: total() no longer adds one\n\nRemoves the stray +1 from total()."
NOW = 1_760_000_000


# Returns: an authorization request for operation op on the world's candidate, overridden by kw.
def _req(w, op, **kw):
    d = pub.candidate_diff(pub.candidate_of(w["run_dir"], w["where"]))
    req = {"operation": op, "confirm": True, "repo": FULL, "base": "main",
           "head_branch": TAKEN, "branch_mode": "new", "candidate_commit": d["tip"],
           "candidate_tree": d["tree"], "commit_message": MESSAGE, "pr_title": "fix: total()",
           "pr_body": "Removes the stray +1.", "draft": True}
    req.update(kw)
    return req


# Records an authorization for op (stages.authorize) as client's account.
def _auth(w, client, op, now=NOW, **kw):
    return stages.authorize(w["run_dir"], _req(w, op, **kw), where=w["where"],
                            git_base=w["git_base"], viewer=client.viewer(), now=now)


# Carries out authorization a against client's stand-in; a refusal or GitHub failure is
# recorded by the stage and returned as its kind.
def _run(w, client, a):
    try:
        stages.execute(w["run_dir"], a["auth_id"], where=w["where"], token=TOKEN, client=client,
                       git_base=w["git_base"])
    except (pub.PublishRefused, GitHubError) as exc:
        return exc.kind
    return "done"


# Takes the world's run through every kind of Git step against fake (the FakeGitHub client
# answers through): prepared, a refused push, a push to another branch, a pull request GitHub
# fails to open (502) and opens on resume, marked ready, a declined merge, checks passing as
# GitHub reports them, and the merge.
def _journey(w, fake):
    client = GitHubClient(TOKEN, api="https://api.test", transport=fake)
    prepared = _auth(w, client, "prepare_commit", head_branch="")
    assert _run(w, client, prepared) == "done"
    final = prepared["final_commit"]
    fake.refuse_pushes_to(TAKEN)
    assert _run(w, client, _auth(w, client, "push_branch", final_commit=final, now=NOW + 1)) \
        in ("protected", "push_rejected")
    assert _run(w, client, _auth(w, client, "push_branch", head_branch=OTHER, final_commit=final,
                                 now=NOW + 2)) == "done"
    fake.fail_next("POST", f"/repos/{FULL}/pulls", status=502, body={"message": "Bad Gateway"})
    opened = _auth(w, client, "open_pr", branch_mode="existing", head_branch=OTHER,
                   expected_remote_head=final, final_commit=final, now=NOW + 3)
    assert _run(w, client, opened) == "pr_create_failed"
    assert _run(w, client, opened) == "done"
    assert _run(w, client, _auth(w, client, "mark_ready", head_branch=OTHER, pr_number=1,
                                 final_commit=final, now=NOW + 4)) == "done"
    stages.decline(w["run_dir"].name, "merge_pr", "not yet")
    fake.check_runs[final] = [{"name": "ci", "status": "completed", "conclusion": "success"}]
    assert stages.status(w["run_dir"].name, client=client)["git_state"] == "ready_to_merge"
    assert _run(w, client, _auth(w, client, "merge_pr", head_branch=OTHER, pr_number=1,
                                 final_commit=final, merge_method="merge", now=NOW + 5)) == "done"


# The run's Activity entries of its Git work (harness.ui.story.timeline).
def _activity(w):
    from harness.ui import story

    rec = publication_state(stages.read_publication(w["run_dir"].name))
    return [x for x in story.timeline([], {}, {}, rec, None, w["run_dir"])
            if x["kind"] == "publication"]


STEPS = [("prepared", "done", "Commit prepared locally"),
         ("refused", "failed", "Pushing the commit was refused: "),
         ("retried", "done", "Tried again: pushing the commit"),
         ("pushed", "done", f"Pushed to branch {OTHER}"),
         ("failed", "failed", "Opening the pull request failed: "),
         ("retried", "done", "Tried again: opening the pull request"),
         ("pr_opened", "done", "Draft pull request #1 opened"),
         ("marked_ready", "done", "Pull request #1 ready for review"),
         ("declined", "done", "Declined: merging the pull request"),
         ("observed", "done", "Pull request #1 ready to merge"),
         ("merged", "done", "Pull request #1 merged")]


# Every Git step is its own Activity entry, in the order it happened, in the record's words,
# each at the time its own record carries (never the year-9999 placeholder); the refusal and
# the failure say what was recorded and keep their recovery.
def test_activity_lists_each_git_step_at_its_recorded_time(world):
    w = world
    _journey(w, w["fake"])
    entries = _activity(w)
    got = [(e["step"], e["state"], e["words"]) for e in entries]
    assert [g[:2] for g in got] == [s[:2] for s in STEPS], "\n".join(map(str, got))
    for (step, _, words), (_, _, want) in zip(got, STEPS, strict=True):
        assert words.startswith(want) if want.endswith(": ") else words == want, (step, words)
    refused, failed = entries[1], entries[4]
    assert len(refused["words"]) > len(STEPS[1][2]) and refused["recovery"], refused
    assert "502" in failed["words"] or "Bad Gateway" in failed["words"], failed
    records = stages.read_publication(w["run_dir"].name)
    stamps = {r["ts"] for r in records}
    starts = [e["start"] for e in entries]
    assert all(s in stamps for s in starts), starts
    assert starts == sorted(starts) and all(datetime.fromisoformat(s).year < 9999
                                            for s in starts), starts
    assert len({e["id"] for e in entries}) == len(entries)
    assert all("sort_at" not in e for e in entries)


# A step whose record carries no time shows no time and keeps its place between the steps
# around it; a publication with no readable record is one entry with no time.
def test_a_step_without_a_recorded_time_shows_none(world):
    import json

    from harness.ui import story

    w = world
    run_id = w["run_dir"].name
    t0, t1 = "2026-01-02T03:04:05.000001+00:00", "2026-01-02T03:04:09.000001+00:00"
    for r in ({"ts": t0, "event": "authorized", "auth_id": "a1", "operation": "push_branch"},
              {"ts": t0, "event": "pushed", "auth_id": "a1", "repo": FULL, "branch": TAKEN,
               "tip": "f" * 40},
              {"event": "authorized", "auth_id": "a2", "operation": "open_pr"},
              {"event": "pr_opened", "auth_id": "a2", "repo": FULL, "branch": TAKEN,
               "number": 7, "draft": True, "url": f"https://github.com/{FULL}/pull/7"},
              {"ts": t1, "event": "authorized", "auth_id": "a3", "operation": "mark_ready"},
              {"ts": t1, "event": "pr_marked_ready", "auth_id": "a3", "repo": FULL,
               "number": 7, "git_state": "pr_ready_for_review"}):
        append(run_id, json.dumps(r) + "\n")
    rec = publication_state(stages.read_publication(run_id))
    out = story.timeline([], {}, {}, rec, None, w["run_dir"])
    assert [(e["step"], e["start"], e["words"]) for e in out] == [
        ("pushed", t0, f"Pushed to branch {TAKEN}"),
        ("pr_opened", "", "Draft pull request #7 opened"),
        ("marked_ready", t1, "Pull request #7 ready for review")]
    alone = story.timeline([], {}, {}, {"state": "published", "words": "W",
                                        "git_state": "draft_pr_opened"}, None, None)
    assert [(e["kind"], e["start"], e["words"]) for e in alone] == [("publication", "", "W")]
    assert "9999" not in json.dumps([out, alone])


# In Chrome, the run's Activity tab draws each Git step as its own row, in order, each with
# the time its record carries (as the page's local clock) and the record's words.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_real_chrome_activity_shows_each_git_step_with_its_time(ui, tmp_path):
    from harness.github import auth
    from tests.support import signin
    from tests.support.browser import Page
    from tests.support.shots import shots_folder

    w = ui["world"]
    _journey(w, ui["fake"])
    auth.save_token(TOKEN)
    records = stages.read_publication(w["run_dir"].name)
    page = Page(tmp_path / "chrome", 1280, 900)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/activity")
        rows = page.js("""await until(() => document.querySelectorAll('[data-part=timeline] li [data-kind=publication]').length >= 11, 60000);
          return [...document.querySelectorAll('[data-part=timeline] li [data-kind=publication]')].map(b => {
            const t = b.querySelector('time'); return {what: b.querySelector('.tl-what').textContent,
              iso: t ? t.dateTime : '', clock: t ? t.textContent : ''}; });""")
        shots = shots_folder("git-activity")
        if shots.parts:
            page.screenshot(shots / "activity-git-steps-desktop.png", width=1280)
    finally:
        page.close()
    assert len(rows) == len(STEPS), rows
    for row, (_, _, want) in zip(rows, STEPS, strict=True):
        assert want.rstrip(": ") in row["what"], (want, row)
        local = datetime.fromisoformat(row["iso"]).astimezone()
        assert row["clock"] == local.strftime("%H:%M:%S"), row
    assert {r["iso"] for r in rows} <= {r["ts"] for r in records}, rows
