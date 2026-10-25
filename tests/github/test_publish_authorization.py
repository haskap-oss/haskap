# tests/github/test_publish_authorization.py
# Purpose: Checks that no publication entry point publishes without a valid authorization that
#   names the complete operation: `harness publish` (with and without --authorization) and the
#   UI's /git/authorize and /git/resume routes.
# Used by: pytest (scripts/run_tests.py collects it).
# The UI is the real server over the published-run world (tests/support/github_world.py),
#   signed in, with GitHub connected to the stand-in; `harness publish` is run in process
#   through cli.main against the same stand-in. Every refusal is checked to happen before any
#   remote git operation or API change: the bare repository standing in for GitHub keeps its
#   refs, and the stand-in sees no request that changes anything (no POST, PATCH, PUT or
#   DELETE). Authorizations are recorded through the route the Approve tab uses, its child not
#   started, so the terminal carries out the server's own record.

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from harness import cli
from harness.github import client as gh_client
from harness.github import stages
from harness.github.record import (
    PUBLICATION,
    publication_state,
    read_publication,
    record_dir,
)
from tests.support.github_world import (
    FULL,
    TOKEN,
    _Exited,
    approve_body,
    git,
    git_cmd,
    post,
)

RUN = "run-1"


# Connects GitHub to the stand-in through the UI (the token saved where the CLI reads it).
def _connect(ui) -> None:
    _, r = post(ui, "/api/github/connect", {"token": TOKEN})
    assert r["connected"] is True, r


# Returns: (the bare repository's refs, the stand-in's calls that change something): what a
#   push or an API mutation would change.
def _remote(ui):
    refs = git(ui["world"]["bare"], "for-each-ref", "--format=%(refname) %(objectname)")
    return refs, [c for c in ui["fake"].calls if c[0] != "GET"]


# Records an authorization of the default open_pr body (approve_body, overridden by kw) through
#   UIState.git_authorize with the spawn captured, so its child does not start.
# Returns: (the route's answer, the argv it would have started or None).
def _approve(ui, **kw):
    state, argv = ui["state"], []
    state.spawn = lambda a, **_kw: argv.extend(a) or _Exited()
    try:
        _, answer = state.git_authorize(RUN, approve_body(ui, RUN, ui["world"]["tip"], **kw))
    finally:
        state.spawn = subprocess.Popen
    return answer, argv or None


# Runs `harness publish <args> -- run-1` through cli.main against the UI's config and stand-in.
# Returns: the exit code.
def _cli(ui, *args) -> int:
    state = ui["state"]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cli, "_config_for", lambda _args: ui["config"])
        mp.setattr(gh_client, "urllib_transport", ui["fake"])
        return cli.main(["publish", *args, "--github-api", state.github_api,
                         "--github-git", state.github_git, "--", RUN])


# Rewrites the run's publication record with change(record) applied to each record.
def _rewrite(change) -> None:
    path = record_dir(RUN) / PUBLICATION
    rows = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    path.write_text("".join(json.dumps(change(r)) + "\n" for r in rows))


# Returns: authorization a with changes applied and its sentence (unless changes give one) and
#   digests made again as stages makes them: a record forged by someone who can write the
#   record and knows the code, which only the checks against the run, the candidate and GitHub
#   can refuse.
def _forged(a: dict, **changes) -> dict:
    out = {k: v for k, v in {**a, **changes}.items() if k not in ("ts", "event")}
    out["sentence"] = changes.get("sentence") or stages.describe(out)
    out["sentence_sha256"] = stages.sentence_sha256(out["sentence"])
    out["auth_sha256"] = stages._digest({k: v for k, v in out.items() if k != "auth_sha256"})
    return {"event": "authorized", **out}


# Appends record to the run's publication record as written by Haskap (stamped now).
def _append(record: dict) -> None:
    from harness.github.publish import _append as append

    append(RUN, record)


# --------------------------------------------------------------------------
# The terminal
# --------------------------------------------------------------------------

# Checks that `harness publish` without --authorization, and with the removed one-step options,
# exits 2, says how to approve, lists the run's approval that can be carried out, records
# nothing and sends nothing to GitHub.
def test_publish_without_an_authorization_changes_nothing_and_says_how(ui, capsys):
    _connect(ui)
    a, _ = _approve(ui)
    before, records = _remote(ui), read_publication(RUN)
    calls = len(ui["fake"].calls)
    assert _cli(ui) == 2
    err = capsys.readouterr().err
    assert "Approve tab" in err and f"harness publish {RUN} --authorization ID" in err
    assert a["auth_id"] in err and "open_pr" in err
    tip = ui["world"]["tip"]
    assert _cli(ui, "--tip", tip, "--destination", FULL, "--accept-stale-base", tip) == 2
    err = capsys.readouterr().err
    assert "--tip, --destination, --accept-stale-base are no longer accepted" in err
    assert _cli(ui, "--authorization", a["auth_id"], "--tip", tip) == 2
    assert _remote(ui) == before and read_publication(RUN) == records
    assert ui["fake"].calls[calls:] == [], "a request reached GitHub"


# Returns: the whole recorded authorization the route's answer a names.
def _record(a: dict) -> dict:
    return stages.find_authorization(read_publication(RUN), a["auth_id"])


# Makes the authorization a (the route's answer) two days old and never started.
def _expire(ui, a) -> str:
    old = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    _rewrite(lambda r: {**r, "ts": old} if r.get("auth_id") == a["auth_id"] else r)
    return a["auth_id"]


# Declines open_pr through the route, after a was approved.
def _decline(ui, a) -> str:
    post(ui, f"/api/run/{RUN}/git/decline", {"operation": "open_pr"})
    return a["auth_id"]


# Approves another open_pr (another branch) after a.
def _supersede(ui, a) -> str:
    _approve(ui, head_branch="haskap/another")
    return a["auth_id"]


# Returns: a function that appends a forged copy of a's record (_forged(), digests made again)
#   with changes, and returns a's id.
def _forge(**changes):
    # Appends the forged record; returns a's id.
    def make(ui, a):
        _append(_forged(_record(a), **changes))
        return a["auth_id"]
    return make


# Returns: a function that appends a copy of a's record with changes and its digests left as
#   they were (an edit after the authorization was made), and returns a's id.
def _edit(**changes):
    # Appends the edited record; returns a's id.
    def make(ui, a):
        _append({**_record(a), **changes})
        return a["auth_id"]
    return make


# Each way an authorization the terminal is given can be wrong: name -> (make(ui, a) -> the id
#   to carry out, the refusal's words). Each is refused before any remote git operation or API
#   change.
REFUSALS = {
    "missing": (lambda ui, a: "0" * 16, "no authorization 0000000000000000"),
    "expired": (_expire, "never started"),
    "declined": (_decline, "you declined this operation"),
    "superseded": (_supersede, "a later approval"),
    "changed_in_the_record": (_edit(head_branch="main"), "changed after it was made"),
    "wrong_operation": (_edit(operation="merge_pr"), "changed after it was made"),
    "sentence_not_the_fields": (
        _forge(sentence="Open a ready-for-review pull request."),
        "sentence does not say what it authorizes"),
    "wrong_repo": (_forge(repo="acme/other"), "the run now points at acme/widgets"),
    "wrong_candidate": (_forge(candidate_commit="c" * 40),
                        "the candidate changed after you approved it"),
    "wrong_tree": (_forge(candidate_tree="d" * 40), "the candidate changed after you approved it"),
    "wrong_candidate_id": (_forge(candidate_id="candidate-z"), "not the one you approved"),
    "wrong_base": (_forge(run_base_sha="b" * 40), "not the one you approved"),
    "wrong_branch": (_forge(head_branch="main"), "is the default branch, not a feature branch"),
}


# Checks that `harness publish RUN --authorization ID` refuses each wrong authorization with
#   exit 3 and its reason, before any push or API change, and opens no pull request.
@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_the_terminal_refuses_an_authorization_that_does_not_bind_the_operation(ui, capsys,
                                                                                  case):
    _connect(ui)
    a, _ = _approve(ui)
    make, words = REFUSALS[case]
    auth_id = make(ui, a)
    before = _remote(ui)
    capsys.readouterr()
    assert _cli(ui, "--authorization", auth_id) == 3
    err = capsys.readouterr().err
    assert words in err, err
    assert _remote(ui) == before and ui["fake"].pulls == []
    assert not any(r["event"] in ("pushed", "pr_opened", "merged") for r in read_publication(RUN))


# Checks that an authorization carried out once is used up: carrying it out again, from the
#   terminal or the resume route, sends nothing more, and there is still one commit, one push
#   and one pull request.
def test_a_done_authorization_is_a_no_op_and_never_a_second_push_or_pr(ui, capsys):
    _connect(ui)
    a, _ = _approve(ui)
    assert _cli(ui, "--authorization", a["auth_id"]) == 0, capsys.readouterr().err
    before = _remote(ui)
    assert _cli(ui, "--authorization", a["auth_id"]) == 0
    answer, code = git_cmd(ui, RUN, {"auth_id": a["auth_id"]}, action="resume")
    assert code is None and answer["already_done"] is True
    again, argv = _approve(ui)
    assert again["auth_id"] == a["auth_id"] and again["already_done"] and argv is None
    assert _remote(ui) == before and len(ui["fake"].pulls) == 1
    recs = read_publication(RUN)
    assert [r["event"] for r in recs].count("pushed") == 1
    assert [r["event"] for r in recs].count("authorized") == 1


# Checks that an existing branch that moved after the person saw it is refused as
#   branch_diverged when the authorization is carried out: it is not pushed over.
def test_a_branch_that_moved_after_approval_is_never_pushed_over(ui, capsys):
    _connect(ui)
    w = ui["world"]
    seed = w["tmp"] / "seed"
    git(seed, "checkout", "-qb", "feature-x")
    git(seed, "push", "-q", "origin", "feature-x")
    a, _ = _approve(ui, head_branch="feature-x", branch_mode="existing",
                    expected_remote_head=w["base_sha"])
    (seed / "theirs.txt").write_text("theirs\n")
    git(seed, "add", "-A"); git(seed, "commit", "-qm", "theirs")
    git(seed, "push", "-q", "origin", "feature-x")
    before = _remote(ui)
    assert _cli(ui, "--authorization", a["auth_id"]) == 3
    assert "moved since you reviewed it" in capsys.readouterr().err
    assert _remote(ui) == before and ui["fake"].pulls == []
    assert publication_state(read_publication(RUN))["kind"] == "branch_diverged"


# Checks that a push GitHub refuses is reported and changes nothing, that the same
#   authorization is not sent again, and that approving the same decision again does not make
#   a second approval: it is refused as already refused, with nothing recorded or started.
def test_a_refused_push_is_never_sent_again_and_never_approved_again_silently(ui, capsys):
    _connect(ui)
    ui["fake"].refuse_pushes_to(f"haskap/{RUN}")
    a, _ = _approve(ui)
    assert _cli(ui, "--authorization", a["auth_id"]) == 3
    assert "refused the push" in capsys.readouterr().err
    before = _remote(ui)
    assert git(ui["world"]["bare"], "branch", "--list", "haskap/*") == ""
    assert _cli(ui, "--authorization", a["auth_id"]) == 3
    assert "refused before" in capsys.readouterr().err
    again, argv = _approve(ui)
    assert again["started"] is False and again["kind"] == "already_refused" and argv is None
    answer, code = git_cmd(ui, RUN, {"auth_id": a["auth_id"]}, action="resume")
    assert code is None and answer["kind"] == "already_refused"
    assert _remote(ui) == before and ui["fake"].pulls == []
    assert [r["event"] for r in read_publication(RUN)].count("authorized") == 1


# Checks interruption and retry after a restart: a pull request GitHub opened whose answer was
#   lost leaves the authorization failed and retryable; carried out again by a new process and
#   then by the resume route, it adopts that pull request: one push, one pull request.
def test_an_interrupted_publication_resumes_without_a_second_push_or_pr(ui, capsys):
    _connect(ui)
    ui["fake"].fail_next("POST", "/pulls", network=True, apply=True)
    a, _ = _approve(ui)
    assert _cli(ui, "--authorization", a["auth_id"]) == 3
    st = publication_state(read_publication(RUN))
    assert st["state"] == "failed" and st["retryable"] and st["next_step"] == "resume"
    assert len(ui["fake"].pulls) == 1
    pushed = git(ui["world"]["bare"], "rev-parse", f"refs/heads/haskap/{RUN}")
    # A restart: the publisher's process is gone; the record says where it stopped.
    capsys.readouterr()
    _answer, code = git_cmd(ui, RUN, {"auth_id": a["auth_id"]}, action="resume")
    assert code == 0, capsys.readouterr().err
    assert len(ui["fake"].pulls) == 1 and ui["fake"].pulls[0]["head"]["sha"] == pushed
    assert git(ui["world"]["bare"], "rev-parse", f"refs/heads/haskap/{RUN}") == pushed
    assert len([c for c in ui["fake"].calls if c[0] == "POST" and c[1].endswith("/pulls")]) == 1
    assert publication_state(read_publication(RUN))["state"] == "published"


# Checks that a publisher stopped part-way (a step started, no lock held, as after a crash or a
#   restart) reads as interrupted and resumes through the route to one pull request.
def test_a_publisher_killed_mid_step_reads_interrupted_and_resumes_once(ui, capsys):
    _connect(ui)
    a, _ = _approve(ui)
    _append({"event": "step", "auth_id": a["auth_id"], "step": "check_repository",
             "phase": "start"})
    st = publication_state(read_publication(RUN))
    assert st["kind"] == "interrupted" and st["next_step"] == "resume"
    _answer, code = git_cmd(ui, RUN, {"auth_id": a["auth_id"]}, action="resume")
    assert code == 0, capsys.readouterr().err
    assert len(ui["fake"].pulls) == 1
    assert git(ui["world"]["bare"], "rev-parse", f"refs/heads/haskap/{RUN}^{{tree}}") == git(
        ui["world"]["copy"], "rev-parse", f"{ui['world']['tip']}^{{tree}}")


# Checks that an open_pr authorization never commits to the default branch, marks the pull
#   request ready or merges it: the direct commit, mark ready and merge each need their own.
def test_publishing_a_branch_never_commits_directly_marks_ready_or_merges(ui, capsys):
    _connect(ui)
    main = git(ui["world"]["bare"], "rev-parse", "refs/heads/main")
    a, _ = _approve(ui)
    assert _cli(ui, "--authorization", a["auth_id"]) == 0, capsys.readouterr().err
    assert git(ui["world"]["bare"], "rev-parse", "refs/heads/main") == main
    assert ui["fake"].merges == [] and ui["fake"].marked_ready == []
    assert ui["fake"].pulls[0]["draft"] is True
    direct, argv = _approve(ui, operation="direct_commit", head_branch="")
    assert direct["started"] is False and direct["kind"] == "not_authorized" and argv is None


# --------------------------------------------------------------------------
# The UI routes
# --------------------------------------------------------------------------

# Each request the Approve tab's authorize route refuses: (kw over approve_body, kind).
ROUTE_REFUSALS = {
    "unconfirmed": ({"confirm": False}, "not_authorized"),
    "unknown_operation": ({"operation": "force_push"}, "input"),
    "wrong_repo": ({"destination": "acme/other"}, "destination"),
    "wrong_candidate": ({"tip": "0" * 40}, "candidate_changed"),
    "wrong_tree": ({"candidate_tree": "d" * 40}, "candidate_changed"),
    "wrong_branch": ({"head_branch": "main"}, "branch_invalid"),
    "invalid_branch": ({"head_branch": "refs/heads/x"}, "branch_invalid"),
    "wrong_sentence": ({"sentence": "Open a draft pull request."}, "approval_mismatch"),
    "wrong_texts": ({"approved_text_sha256": "e" * 64}, "approval_mismatch"),
    "unprepared_commit": ({"final_commit": "f" * 40}, "approval_mismatch"),
}


# Checks that POST /api/run/<id>/git/authorize refuses each request that does not name the
#   operation as the run and candidate are, records nothing, starts no publisher and sends
#   nothing to GitHub.
@pytest.mark.parametrize("case", sorted(ROUTE_REFUSALS))
def test_the_authorize_route_refuses_before_anything_is_recorded_or_sent(ui, case):
    _connect(ui)
    kw, kind = ROUTE_REFUSALS[case]
    kw = dict(kw)
    tip = kw.pop("tip", ui["world"]["tip"])
    dest = kw.pop("destination", FULL)
    started = []
    ui["state"].spawn = lambda a, **_kw: started.append(a) or _Exited()
    try:
        before = _remote(ui)
        status, r = post(ui, f"/api/run/{RUN}/git/authorize",
                         approve_body(ui, RUN, tip, dest, **kw))
    finally:
        ui["state"].spawn = subprocess.Popen
    assert status == 200 and r["started"] is False and r["kind"] == kind, r
    assert started == [] and read_publication(RUN) == [] and _remote(ui) == before


# Checks that an approval from a tab that read the drafts record before the person's newer edit is
#   refused, also when it is consistent in itself (the older text, its own digest and the sentence
#   the server previewed for it): nothing is recorded or started and the drafts record keeps the
#   newer edit, unapproved. The newer text is then approved as usual.
def test_an_approval_of_older_text_never_replaces_a_newer_edit(ui):
    from harness.github import drafts
    from harness.github import publish as pub

    _connect(ui)
    w, state = ui["world"], ui["state"]
    c = pub.gated_candidate(w["run_dir"], w["where"])
    old = drafts.get(w["run_dir"], drafts.facts_of(c, pub.candidate_diff(c)))
    texts = ("commit_message", "pr_title", "pr_body")
    read = {k: old[k] for k in texts}
    newer = drafts.save(RUN, c.candidate_id, **{**read, "pr_title": "Keep total() exact"})
    stale = approve_body(ui, RUN, w["tip"], **read, approved_text_sha256=old["text_sha256"])
    _s, seen = state.git_preview(RUN, stale)
    assert seen["ok"], seen
    answer, argv = _approve(ui, **read, approved_text_sha256=old["text_sha256"],
                            sentence=seen["sentence"], sentence_sha256=seen["sentence_sha256"],
                            commit_time=seen["commit_time"], commit_author=seen["commit_author"])
    assert answer["started"] is False and answer["kind"] == "text_changed", answer
    assert answer["error"] == "This text was changed after you read it.", answer
    assert answer["recovery"] == "Read it again.", answer
    assert argv is None and read_publication(RUN) == []
    assert drafts.peek(RUN, c.candidate_id) == newer
    mine = {k: newer[k] for k in texts}
    answer, argv = _approve(ui, **mine, approved_text_sha256=newer["text_sha256"])
    assert answer["started"] is True and argv, answer
    kept = drafts.peek(RUN, c.candidate_id)
    assert {k: kept[k] for k in texts} == mine
    assert kept["approved_text_sha256"] == newer["text_sha256"]


# Checks that POST /api/run/<id>/git/resume refuses an unknown, expired, declined or superseded
#   authorization with its kind, starting nothing and sending nothing to GitHub.
@pytest.mark.parametrize("case,kind", [("missing", "not_authorized"), ("expired", "expired"),
                                       ("declined", "declined"), ("superseded", "superseded")])
def test_the_resume_route_refuses_an_authorization_that_is_no_longer_valid(ui, case, kind):
    _connect(ui)
    a, _ = _approve(ui)
    auth_id = REFUSALS[case][0](ui, a)
    started = []
    ui["state"].spawn = lambda argv, **_kw: started.append(argv) or _Exited()
    try:
        before = _remote(ui)
        _, r = post(ui, f"/api/run/{RUN}/git/resume", {"auth_id": auth_id})
    finally:
        ui["state"].spawn = subprocess.Popen
    assert r["started"] is False and r["kind"] == kind, r
    assert started == [] and _remote(ui) == before and ui["fake"].pulls == []


# Checks that the same decision approved again after it was declined is a new authorization
#   (another id), which publishes, while the declined one stays refused.
def test_approving_again_after_declining_is_a_new_authorization(ui, capsys):
    _connect(ui)
    a, _ = _approve(ui)
    post(ui, f"/api/run/{RUN}/git/decline", {"operation": "open_pr"})
    b, argv = _approve(ui)
    assert b["started"] and b["auth_id"] != a["auth_id"] and argv
    assert _cli(ui, "--authorization", a["auth_id"]) == 3
    assert _cli(ui, "--authorization", b["auth_id"]) == 0, capsys.readouterr().err
    assert len(ui["fake"].pulls) == 1


# Checks that pushes are plain pushes by commit id: no force flag and no "+" refspec reach git,
#   for a new branch and for a fast-forward of an existing one.
def test_publishing_never_force_pushes(ui, monkeypatch, capsys):
    from harness.runtime import host_git

    _connect(ui)
    w, real, pushes = ui["world"], host_git.run, []

    # host_git.run that records each push's arguments.
    def spy(repo, *args, **kw):
        if "push" in args:
            pushes.append(args)
        return real(repo, *args, **kw)

    monkeypatch.setattr(host_git, "run", spy)
    seed = w["tmp"] / "seed"
    git(seed, "checkout", "-qb", "feature-y")
    git(seed, "push", "-q", "origin", "feature-y")
    for kw in ({}, {"head_branch": "feature-y", "branch_mode": "existing",
                    "expected_remote_head": w["base_sha"], "operation": "push_branch"}):
        a, _ = _approve(ui, **kw)
        assert _cli(ui, "--authorization", a["auth_id"]) == 0, capsys.readouterr().err
    assert len(pushes) == 2
    for args in pushes:
        assert not any(x in ("-f", "--mirror") or x.startswith(("+", "--force"))
                       for x in args), args


# Checks that an approval that never started and expired reads as expired, with a new approval
#   as its way forward (never resume), on the run page's publication and phase too.
def test_an_expired_approval_reads_as_approve_again_not_interrupted(ui):
    from tests.support.github_world import get

    _connect(ui)
    a, _ = _approve(ui)
    _expire(ui, a)
    st = publication_state(read_publication(RUN))
    assert (st["state"], st["kind"], st["next_step"], st["retryable"]) == (
        "failed", "expired", "approve_again", False)
    assert st["error"] == "This approval expired (not started within 24 hours). Approve again."
    lv = get(ui, f"/api/run/{RUN}/live")
    assert lv["publication"]["kind"] == "expired" and lv["phase"]["action"] == "approve_again"
