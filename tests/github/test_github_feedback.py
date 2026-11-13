# tests/github/test_github_feedback.py
# Purpose: Checks the feedback GitHub holds on an open pull request (failed checks, failed
#   statuses, unresolved review threads, conflicts) as the Approve tab reads it, and a change
#   request made from it: the words are written from GitHub as it reads now, each chosen item
#   must still be there, the request is recorded with its source and starts one revision, and
#   nothing is sent to GitHub.
# Used by: pytest (scripts/run_tests.py collects it).
# A bare repository stands in for GitHub's git side and FakeGitHub (tests/support/github_world.py)
#   for its API: check runs, statuses and review threads are planted on it. The stages are
#   called directly on the world, and the UI's route through the real server (ui), with the
#   revision engine stood in.

from __future__ import annotations

import pytest

from harness.github import feedback, stages
from harness.github.client import GitHubError
from harness.github.record import read_publication
from tests.support.github_world import TOKEN, _authorize, _execute, get, git, post

RUN = "run-1"
THREAD = {"id": "PRRT_1", "isResolved": False, "isOutdated": False, "path": "src/app.py",
          "line": 2, "originalLine": 2,
          "comments": {"nodes": [
              {"databaseId": 11, "url": "https://github.test/acme/widgets/pull/1#r11",
               "body": "total([]) should be 0, not raise.", "createdAt": "2026-10-20T10:00:00Z",
               "author": {"login": "reviewer"}},
              {"databaseId": 12, "url": "https://github.test/acme/widgets/pull/1#r12",
               "body": "Agreed, and add a test.", "createdAt": "2026-10-20T10:05:00Z",
               "author": {"login": "lead"}}]}}
RESOLVED = {**THREAD, "id": "PRRT_2", "isResolved": True, "path": "README.md", "line": 1}


# Opens the world's draft pull request through the stages and plants a failed check with
#   output, a failed status, an unresolved and a resolved review thread on it.
# Returns: (the open_pr authorization, the pull request number).
def _published_with_feedback(w):
    a = _authorize(w)
    _execute(w, a)
    sha = a["final_commit"]
    w["fake"].check_runs[sha] = [
        {"name": "ci / tests", "status": "completed", "conclusion": "failure",
         "details_url": "https://ci.test/run/7", "app": {"name": "GitHub Actions"},
         "output": {"title": "1 test failed", "summary": "FAILED tests/test_app.py::test_empty",
                    "text": "assert total([]) == 0\nE   TypeError: unsupported operand"}},
        {"name": "lint", "status": "completed", "conclusion": "success"},
        {"name": "docs", "status": "in_progress", "conclusion": None}]
    w["fake"].statuses[sha] = [
        {"context": "coverage/project", "state": "failure", "target_url": "https://cov.test/1",
         "description": "Coverage dropped 2%"},
        {"context": "license/cla", "state": "success"}]
    w["fake"].review_threads[1] = [THREAD, RESOLVED]
    return a, 1


# Returns: the ids of the feedback items in the status answer st.
def _ids(st):
    return [i["id"] for i in st["feedback"]["items"]]


# The status lists exactly the feedback that needs action: the failed check with its output,
#   the failed status, the unresolved thread with both comments; a passing or running check, a
#   passing status and a resolved thread are left out; and it is None before a pull request
#   exists and once it is merged.
def test_the_status_lists_failed_checks_and_unresolved_threads(world):
    w = world
    assert stages.status(RUN, client=w["client"])["feedback"] is None
    _published_with_feedback(w)
    st = stages.status(RUN, client=w["client"])
    fb = st["feedback"]
    assert fb["pr_number"] == 1 and fb["threads_known"] is True and fb["error"] is None
    assert _ids(st) == ["check:ci / tests", "status:coverage/project", "thread:PRRT_1"]
    check, status, thread = fb["items"]
    assert check["conclusion"] == "failure" and check["url"] == "https://ci.test/run/7"
    assert check["title"] == "1 test failed" and "TypeError" in check["text"]
    assert check["app"] == "GitHub Actions"
    assert status["summary"] == "Coverage dropped 2%" and status["url"] == "https://cov.test/1"
    assert thread["path"] == "src/app.py" and thread["line"] == 2 and thread["author"] == "reviewer"
    assert [c["author"] for c in thread["comments"]] == ["reviewer", "lead"]
    assert fb["counts"] == {"checks": 2, "threads": 1, "conflicts": False}
    # Every item is read, nothing written: no POST, PUT, PATCH or DELETE but the ones that
    # opened the pull request.
    writes = [(m, p) for m, p in w["fake"].calls if m != "GET" and "graphql" not in p]
    assert writes == [("POST", "/repos/acme/widgets/pulls")]


# Conflicts with the base are shown as an item that cannot be chosen (a revision keeps the
#   base commit), and a merged pull request has no feedback at all.
def test_conflicts_are_shown_but_not_offered(world):
    w = world
    _published_with_feedback(w)
    # The base moves on the same file: GitHub then reports the pull request dirty.
    seed = w["tmp"] / "mover"
    git(w["bare"].parent, "clone", "-q", str(w["bare"]), str(seed))
    git(seed, "config", "user.email", "t@t")
    git(seed, "config", "user.name", "t")
    (seed / "src" / "app.py").write_text("def total(xs):\n    return sum(xs) + 2\n")
    git(seed, "commit", "-qam", "base moves")
    git(seed, "push", "-q", "origin", "main")
    st = stages.status(RUN, client=w["client"])
    conflict = next(i for i in st["feedback"]["items"] if i["kind"] == "conflicts")
    assert conflict == {"id": "conflicts", "kind": "conflicts", "base": "main",
                        "head": f"haskap/{RUN}", "selectable": False}
    chosen, missing = feedback.select(st["feedback"], ["conflicts", "check:ci / tests"])
    assert [i["id"] for i in chosen] == ["check:ci / tests"] and missing == ["conflicts"]


# When GitHub refuses the review threads, the checks are still listed and the answer says
#   why; a request that chose a thread is then refused as feedback_changed with that reason.
def test_unreadable_threads_keep_the_checks_and_refuse_a_thread(world):
    w = world
    _published_with_feedback(w)
    w["fake"].graphql_forbidden = True
    st = stages.status(RUN, client=w["client"])
    fb = st["feedback"]
    assert fb["threads_known"] is False and fb["error"]["kind"] == "permission"
    assert _ids(st) == ["check:ci / tests", "status:coverage/project"]
    with pytest.raises(GitHubError) as refused:
        stages.request_changes_from_github(
            w["run_dir"], {**_ident(w), "items": ["thread:PRRT_1"], "request_id": "gh-1"},
            client=w["client"], where=w["where"])
    assert refused.value.kind == "feedback_changed"
    assert "review comments could not be read" in str(refused.value)
    assert not any(r.get("event") == "changes_requested" for r in read_publication(RUN))


# Returns: the candidate's identity as the Approve tab names it for a decision.
def _ident(w):
    from harness.github import publish as pub

    c = pub.candidate_of(w["run_dir"], w["where"])
    d = pub.candidate_diff(c)
    return {"candidate_id": c.candidate_id, "candidate_commit": d["tip"],
            "candidate_tree": d["tree"]}


# A change request from the chosen items: the words are written from GitHub, quote the check
#   output and both comments with their links, start with the instruction, and carry the
#   person's own words; the record has the words and the source; a repeated request id answers
#   the first record again; another id with other items is refused once changes are requested.
def test_a_change_request_from_github_quotes_what_github_shows(world):
    w = world
    _published_with_feedback(w)
    req = {**_ident(w), "items": ["check:ci / tests", "thread:PRRT_1"],
           "note": "Keep the function name.", "request_id": "gh-1"}
    out = stages.request_changes_from_github(w["run_dir"], req, client=w["client"],
                                             where=w["where"])
    assert out["ok"] and not out["repeated"]
    text = out["feedback"]
    assert text.startswith("Address this feedback from GitHub on pull request #1 (commit ")
    assert 'Failed check "ci / tests" (failure): 1 test failed' in text
    assert "FAILED tests/test_app.py::test_empty" in text and "TypeError" in text
    assert "Details: https://ci.test/run/7" in text
    assert "Unresolved review comment on src/app.py, line 2 by @reviewer:" in text
    assert "total([]) should be 0, not raise." in text
    assert "Reply by @lead: Agreed, and add a test." in text
    assert "Link: https://github.test/acme/widgets/pull/1#r11" in text
    assert text.endswith("My own words:\nKeep the function name.")
    assert "coverage/project" not in text
    rec = out["record"]
    assert rec["event"] == "changes_requested" and rec["feedback"] == text
    assert rec["source"]["kind"] == "github" and rec["source"]["pr_number"] == 1
    assert [i["id"] for i in rec["source"]["items"]] == ["check:ci / tests", "thread:PRRT_1"]
    assert rec["source"]["items"][1] == {"id": "thread:PRRT_1", "kind": "thread",
                                         "path": "src/app.py", "line": 2,
                                         "url": "https://github.test/acme/widgets/pull/1#r11",
                                         "author": "reviewer"}
    assert "text" not in rec["source"]["items"][0] and out["approval"]["state"] == "changes_requested"
    # The words pass Haskap's own rule check: they name what to change.
    from harness.record.revision import classify_feedback

    assert classify_feedback(text)["kind"] == "actionable"
    # Repeated: the same answer, nothing new, GitHub not read again for it.
    before = len(w["fake"].calls)
    again = stages.request_changes_from_github(w["run_dir"], req, client=w["client"],
                                               where=w["where"])
    assert again["repeated"] and again["record"] == rec and again["feedback"] == text
    assert len(w["fake"].calls) == before
    with pytest.raises(GitHubError) as refused:
        stages.request_changes_from_github(w["run_dir"], {**req, "request_id": "gh-2",
                                                          "items": ["check:ci / tests"]},
                                           client=w["client"], where=w["where"])
    assert refused.value.kind == "already_requested"
    assert sum(1 for r in read_publication(RUN) if r.get("event") == "changes_requested") == 1


# An item GitHub no longer shows (the check passed again), an unknown id, no items, too many
#   items and a note too long are each refused before anything is recorded.
def test_items_github_no_longer_shows_are_refused(world):
    w = world
    a, _ = _published_with_feedback(w)
    w["fake"].check_runs[a["final_commit"]][0]["conclusion"] = "success"
    base = {**_ident(w), "request_id": "gh-1"}
    for body, kind, said in (
            ({"items": ["check:ci / tests", "thread:PRRT_1"]}, "feedback_changed", "ci / tests"),
            ({"items": ["check:nothing-here"]}, "feedback_changed", "nothing-here"),
            ({"items": []}, "input", "choose at least one"),
            ({"items": [f"x{i}" for i in range(feedback.MAX_CHOSEN + 1)]}, "input", "more than"),
            ({"items": ["thread:PRRT_1"], "note": "n" * (feedback.NOTE_CAP + 1)}, "input",
             "own words")):
        with pytest.raises(GitHubError) as refused:
            stages.request_changes_from_github(w["run_dir"], {**base, **body},
                                               client=w["client"], where=w["where"])
        assert refused.value.kind == kind and said in str(refused.value), body
    assert not any(r.get("event") == "changes_requested" for r in read_publication(RUN))


# Without a pull request there is no feedback to read from: refused, nothing recorded and
#   GitHub not asked.
def test_without_a_pull_request_nothing_is_read(world):
    w = world
    with pytest.raises(GitHubError) as refused:
        stages.request_changes_from_github(
            w["run_dir"], {**_ident(w), "items": ["check:x"], "request_id": "gh-9"},
            client=w["client"], where=w["where"])
    assert refused.value.kind == "no_pull_request" and w["fake"].calls == []
    assert read_publication(RUN) == []


# The words are bounded: long check output and many comments are cut to the request cap with
#   a marker saying how much stays on GitHub, the instruction stays whole, and a note is cut
#   to its own cap.
def test_the_words_are_bounded():
    items = [{"id": f"check:c{i}", "kind": "check", "name": f"c{i}", "conclusion": "failure",
              "title": "", "summary": "", "text": "x" * 5000, "url": f"https://ci.test/{i}"}
             for i in range(6)]
    text = feedback.words(3, "a" * 40, items, note="n" * 3000, cap=stages.MAX_FEEDBACK)
    assert len(text) <= stages.MAX_FEEDBACK
    assert text.startswith("Address this feedback from GitHub on pull request #3 (commit aaaaaaaaaaaa)")
    assert text.count('Failed check "c') == 6 and "more characters on GitHub]" in text
    assert "My own words:\n" in text and ("n" * 1000) in text and ("n" * 2500) not in text
    one = feedback.words(3, "a" * 40, items[:1], cap=stages.MAX_FEEDBACK)
    assert "x" * 2000 in one and "Details: https://ci.test/0" in one
    assert feedback.clip("short", 10) == "short" and feedback.clip("", 5) == ""
    cut = feedback.clip("y" * 100, 60)
    assert len(cut) <= 60 and cut.endswith("more characters on GitHub]")


# Through the real UI: the status answer carries the feedback, the route records the change
#   request from the chosen items and starts one revision (the engine stood in), the record
#   reads back with its source, a repeated post starts nothing again, and without GitHub
#   connected the route refuses as disconnected and records nothing.
def test_the_route_records_the_request_and_starts_one_revision(ui, monkeypatch):
    started = []
    monkeypatch.setattr(ui["state"], "start_revision",
                        lambda run_id, record, body=None: started.append((run_id, record)) or {
                            "started": True, "phase": "planning",
                            "revision": record.get("revision"), "session_id": "conv-standin"})
    w = ui["world"]
    ident = _ident(w)
    body = {**ident, "items": ["check:ci / tests"], "request_id": "gh-ui-1"}
    _, no = post(ui, f"/api/run/{RUN}/git/feedback", body)
    assert no["ok"] is False and no["kind"] in ("disconnected", "auth") and started == []
    post(ui, "/api/github/connect", {"token": TOKEN})
    _published_with_feedback(w)
    # The UI's own stand-in answers the UI's requests: plant the same feedback on it.
    ui["fake"].check_runs.update(w["fake"].check_runs)
    ui["fake"].statuses.update(w["fake"].statuses)
    ui["fake"].review_threads.update(w["fake"].review_threads)
    ui["fake"].pulls = w["fake"].pulls
    st = get(ui, f"/api/run/{RUN}/git/status")
    assert st["live"] and _ids(st) == ["check:ci / tests", "status:coverage/project",
                                       "thread:PRRT_1"]
    _, got = post(ui, f"/api/run/{RUN}/git/feedback", {**body, "seen_seq": st["approval"]["seq"]})
    assert got["ok"] and not got["repeated"] and got["revision_start"]["started"], got
    assert got["approval"]["state"] == "changes_requested"
    assert 'Failed check "ci / tests"' in got["feedback"] and "PRRT_1" not in got["feedback"]
    [(run_id, rec)] = started
    assert run_id == RUN and rec["source"]["items"] == [
        {"id": "check:ci / tests", "kind": "check", "name": "ci / tests",
         "conclusion": "failure", "url": "https://ci.test/run/7"}]
    _, again = post(ui, f"/api/run/{RUN}/git/feedback", body)
    assert again["ok"] and again["repeated"] and again["revision_start"] == {
        "started": False, "repeated": True} and len(started) == 1
    # A stale page is refused in the server's words, and nothing more is recorded.
    _, stale = post(ui, f"/api/run/{RUN}/git/feedback",
                    {**body, "request_id": "gh-ui-2", "seen_seq": 0})
    assert stale["ok"] is False and stale["kind"] in ("stale_view", "already_requested")
    assert sum(1 for r in read_publication(RUN) if r.get("event") == "changes_requested") == 1


# The plain Request changes route records the person's words as their own: a source a page
#   sends (claiming GitHub wrote them) is dropped, never recorded.
def test_a_page_cannot_claim_a_github_source_for_its_own_words(ui):
    w = ui["world"]
    _, got = post(ui, f"/api/run/{RUN}/git/request-changes",
                  {**_ident(w), "feedback": "Rename total to sum_all in src/app.py.",
                   "request_id": "rc-src-1",
                   "source": {"kind": "github", "pr_number": 1, "head_sha": "a" * 40,
                              "items": [{"id": "check:x", "kind": "check"}]}})
    assert got["ok"] and "source" not in got["record"]
    [rec] = [r for r in read_publication(RUN) if r.get("event") == "changes_requested"]
    assert "source" not in rec and rec["feedback"].startswith("Rename total")
