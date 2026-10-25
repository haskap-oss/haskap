# tests/github/test_publish_identity_cli.py
# Purpose: Checks, on the commit objects themselves, that every Git operation the Approve tab starts and `harness publish --authorization` carries out is by the connected, authorized GitHub account: one identity rule for the UI and the terminal, for prepared, pushed, retried and resumed commits and an empty repository's first commit, refusals before any commit for a changed, missing or unapproved account, and no git config read or written.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The UI is the real server over the published-run world (tests/support/github_world.py), signed
# in, with GitHub connected to the stand-in (the token saved where the terminal reads it). The
# publish child the UI starts is run in process through cli.main against the same stand-in, the
# account switched between the approval and the child where a test needs it. Every commit is read
# back with `git cat-file commit` from Haskap's commit store or from the bare repository standing
# in for GitHub. Nothing reaches the real GitHub.

from __future__ import annotations

import subprocess

import pytest

from harness.github import stages
from harness.github.record import read_publication
from harness.runtime import repo_copy
from tests.github.test_publish_authorization import (
    REFUSALS,
    RUN,
    _approve,
    _cli,
    _connect,
    _forged,
    _record,
)
from tests.github.test_publish_authorization import _append as _append_record
from tests.support.github_world import (
    _Exited,
    approve_body,
    git,
    git_cmd,
    make_world,
    viewer_of,
)

NOREPLY = "Octo <4242+octo@users.noreply.github.com>"
PUBLIC = "Octo <octo@example.com>"
OLD_ROOT = {"name": "Haskap AI", "email": "harness@localhost",
            "message": "Empty base\n\nMade by Haskap AI in its working copy: the repository had "
                       "no commits, and a change needs a commit to be diffed against."}


# Fixture (function scope, overrides the shared one for this module): the published-run world;
#   indirect parameters choose its repository: "empty-local" (GitHub has no commits and the
#   run's base was made without an account, by repo_copy.LOCAL_AUTHOR), "empty-account" (no
#   commits, the run's base by the stand-in's account) or "old-root" (GitHub's main holds a
#   first commit an earlier version made, OLD_ROOT).
@pytest.fixture
def world(request, tmp_path):
    kind = getattr(request, "param", "")
    if kind == "old-root":
        return make_world(tmp_path, root=OLD_ROOT)
    if kind:
        return make_world(tmp_path, empty=True, base_by=kind.removeprefix("empty-"))
    return make_world(tmp_path)


# Returns: commit sha in repo as `git cat-file commit` shows it: {"author", "committer" (each
#   "Name <email>", without the time), "message", "parents", "tree", "raw"}.
def _cat(repo, sha) -> dict:
    raw = git(repo, "cat-file", "commit", sha)
    head, _, message = raw.partition("\n\n")
    lines = head.splitlines()
    who = lambda kind: next(" ".join(x.split(" ")[1:-2]) for x in lines
                            if x.startswith(kind + " "))
    return {"author": who("author"), "committer": who("committer"), "message": message,
            "parents": [x.split()[1] for x in lines if x.startswith("parent ")],
            "tree": next(x.split()[1] for x in lines if x.startswith("tree ")), "raw": raw}


# Asserts that commit sha in repo is by author as both author and committer, with no trailer.
# Returns: the commit (_cat).
def _by(repo, sha, author) -> dict:
    c = _cat(repo, sha)
    assert c["author"] == author and c["committer"] == author, c["raw"]
    assert "co-authored-by" not in c["raw"].lower(), c["raw"]
    return c


# Returns: Haskap's commit store of the run.
def _store():
    return stages.commit_store(RUN)


# Returns: whether repo holds object sha.
def _has(repo, sha) -> bool:
    return subprocess.run(["git", "-C", str(repo), "cat-file", "-e", sha], capture_output=True,
                          check=False).returncode == 0


# Records body (approve_body over kw) through the Approve tab's route with the publish child
# captured, not started. Returns: (the route's answer, the child's argv or None).
def _approve_only(ui, **kw):
    state, argv = ui["state"], []
    state.spawn = lambda a, **_kw: argv.extend(a) or _Exited()
    try:
        _, answer = state.git_authorize(RUN, approve_body(ui, RUN, ui["world"]["tip"], **kw))
    finally:
        state.spawn = subprocess.Popen
    return answer, argv or None


# Runs the captured publish child argv through cli.main as git_cmd does. Returns: the exit code.
def _child(ui, argv) -> int:
    from harness import cli
    from harness.github import client as gh_client

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cli, "_config_for", lambda _args: ui["config"])
        mp.setattr(gh_client, "urllib_transport", ui["fake"])
        return cli.main(argv[3:])


# Returns: the run's publication records of event ev.
def _events(ev) -> list[dict]:
    return [r for r in read_publication(RUN) if r.get("event") == ev]


# Switches the stand-in's connected account to Mona.
def _switch_to_mona(ui) -> None:
    ui["fake"].login, ui["fake"].user_id, ui["fake"].name = "mona", 7, "Mona"


# UI Prepare commit: the Approve tab's route starts the publish child, which reads the connected
# account again and makes the commit in the commit store by it (noreply address), author and
# committer; nothing is pushed.
def test_ui_prepare_commit_is_by_the_account(ui):
    _connect(ui)
    answer, code = git_cmd(ui, RUN, approve_body(ui, RUN, ui["world"]["tip"], op="prepare_commit",
                                                 head_branch=""))
    assert code == 0, answer
    c = _by(_store(), answer["final_commit"], NOREPLY)
    assert c["parents"] == [ui["world"]["base_sha"]]
    assert git(ui["world"]["bare"], "for-each-ref", "refs/heads/haskap") == ""
    assert ("GET", "/user") in ui["fake"].calls


# UI Commit and push: the commit on GitHub's new branch is by the account, author and committer.
def test_ui_commit_and_push_is_by_the_account(ui):
    _connect(ui)
    answer, code = git_cmd(ui, RUN, approve_body(ui, RUN, ui["world"]["tip"], op="push_branch"))
    assert code == 0, answer
    head = git(ui["world"]["bare"], "rev-parse", f"refs/heads/haskap/{RUN}")
    assert head == answer["final_commit"]
    _by(ui["world"]["bare"], head, NOREPLY)


# The terminal: an authorization recorded for the run, carried out by `harness publish RUN
# --authorization ID` (the saved token, the same client the UI uses), makes the commit as the
# identity bound in the authorization, and with a public verified email that email.
@pytest.mark.parametrize("public", [False, True])
def test_the_terminal_publishes_as_the_authorized_identity(ui, public):
    _connect(ui)
    if public:
        ui["fake"].public_email = "octo@example.com"
        ui["fake"].emails = [{"email": "octo@example.com", "verified": True, "primary": True,
                              "visibility": "public"}]
    w = ui["world"]
    body = approve_body(ui, RUN, w["tip"], op="open_pr")
    viewer = ui["state"]._client().viewer()
    a = stages.authorize(w["run_dir"], body, where=w["where"], git_base=w["git_base"],
                         viewer=viewer)
    assert a["commit_author"] == (PUBLIC if public else NOREPLY)
    assert _cli(ui, "--authorization", a["auth_id"]) == 0
    [pr] = ui["fake"].pulls
    _by(w["bare"], pr["head"]["sha"], PUBLIC if public else NOREPLY)
    assert pr["head"]["sha"] == a["final_commit"]


# An empty repository through the terminal, the run's base made without an account: the
# repository's first commit is the empty base ("Initial commit", no files, no parent) by the
# authorized account, author and committer, and the change is on top of it by the same account;
# the run's own base never reaches GitHub.
@pytest.mark.parametrize("world", ["empty-local"], indirect=True)
def test_an_empty_repository_is_initialized_by_the_account_through_the_terminal(ui):
    _connect(ui)
    w = ui["world"]
    assert _cat(w["copy"], w["base_sha"])["author"] == "Local working copy <>"
    answer, code = git_cmd(ui, RUN, approve_body(ui, RUN, w["tip"], op="open_pr",
                                                 first_base_commit=True))
    assert code == 0, answer
    main = git(w["bare"], "rev-parse", "refs/heads/main")
    first = _by(w["bare"], main, NOREPLY)
    assert first["message"] == "Initial commit" and first["parents"] == []
    assert first["tree"] == repo_copy.EMPTY_TREE and main != w["base_sha"]
    head = git(w["bare"], "rev-parse", f"refs/heads/haskap/{RUN}")
    assert _by(w["bare"], head, NOREPLY)["parents"] == [main]
    assert not _has(w["bare"], w["base_sha"])


# No identity: an account GitHub shows with neither a public email nor an id is never approved
# (no_identity, nothing recorded or started); one that loses its identity between approval and
# execution is refused before any commit is made.
def test_a_missing_identity_makes_no_commit(ui):
    _connect(ui)
    ui["fake"].user_id = 0
    answer, argv = _approve_only(ui, op="prepare_commit", head_branch="")
    assert answer["started"] is False and answer["kind"] == "no_identity", answer
    assert argv is None and _events("authorized") == []
    ui["fake"].user_id = 4242
    answer, argv = _approve_only(ui, op="prepare_commit", head_branch="")
    assert answer["started"] is True, answer
    ui["fake"].user_id = 0
    assert _child(ui, argv) == 3
    assert _events("failed")[-1]["kind"] == "identity_changed"
    assert not _has(_store(), answer["final_commit"])


# Another account connected after the approval: the terminal refuses Prepare commit and Commit
# and push before anything is made or pushed (identity_changed); no commit by either account
# exists in the commit store or on GitHub.
@pytest.mark.parametrize("op", ["prepare_commit", "push_branch"])
def test_an_account_switched_after_approval_makes_no_commit(ui, op):
    _connect(ui)
    answer, argv = _approve_only(ui, op=op, **({"head_branch": ""} if op == "prepare_commit"
                                                else {}))
    assert answer["started"] is True, answer
    _switch_to_mona(ui)
    assert _child(ui, argv) == 3
    assert _events("failed")[-1]["kind"] == "identity_changed"
    assert not _has(_store(), answer["final_commit"]) and _events("commit_prepared") == []
    assert git(ui["world"]["bare"], "for-each-ref", "refs/heads/haskap") == ""


# An authorization whose recorded identity was replaced (its digests made again, as by someone
# who can write the record) is refused against the connected account: no commit by that identity
# is made.
def test_a_forged_identity_in_the_record_makes_no_commit(ui):
    _connect(ui)
    answer, _argv = _approve_only(ui, op="prepare_commit", head_branch="")
    rec = _record(answer)
    forged = _forged(rec, identity={**rec["identity"], "name": "Mallory",
                                    "email": "mallory@example.org"},
                     commit_author="Mallory <mallory@example.org>")
    _append_record(forged)
    assert _cli(ui, "--authorization", answer["auth_id"]) == 3
    assert _events("failed")[-1]["kind"] == "identity_changed"
    assert not _has(_store(), answer["final_commit"])


# Git config naming someone else (the working copy's, the commit store's and the person's global
# config in HOME) and an exported GIT_AUTHOR_* / GIT_COMMITTER_* never name the commit: it is by
# the account. No git config is written.
def test_git_config_and_environment_never_override_the_identity(ui, tmp_path, monkeypatch):
    _connect(ui)
    w = ui["world"]
    home = tmp_path / "home"
    home.mkdir()
    gitconfig = "[user]\n\tname = Global Gail\n\temail = gail@example.org\n"
    (home / ".gitconfig").write_text(gitconfig)
    monkeypatch.setenv("HOME", str(home))
    for k, v in (("GIT_AUTHOR_NAME", "Env Eve"), ("GIT_AUTHOR_EMAIL", "eve@example.org"),
                 ("GIT_COMMITTER_NAME", "Env Eve"), ("GIT_COMMITTER_EMAIL", "eve@example.org")):
        monkeypatch.setenv(k, v)
    git(w["copy"], "config", "user.name", "Copy Carl")
    git(w["copy"], "config", "user.email", "carl@example.org")
    git(_store(), "config", "user.name", "Store Sam")
    git(_store(), "config", "user.email", "sam@example.org")
    answer, code = git_cmd(ui, RUN, approve_body(ui, RUN, w["tip"], op="push_branch"))
    assert code == 0, answer
    _by(_store(), answer["final_commit"], NOREPLY)
    _by(w["bare"], git(w["bare"], "rev-parse", f"refs/heads/haskap/{RUN}"), NOREPLY)
    assert (home / ".gitconfig").read_text() == gitconfig
    assert git(_store(), "config", "--get", "user.name") == "Store Sam"
    assert git(w["copy"], "config", "--get", "user.name") == "Copy Carl"


# Retried and resumed: a publication that failed after its push (GitHub did not open the pull
# request) is carried out again by a new publish process (the terminal, as after a restart) and
# then through the resume route; one commit, made once, by the account, is pushed and the pull
# request opened on it.
def test_a_retried_and_resumed_publication_keeps_the_commit_and_its_author(ui):
    _connect(ui)
    w = ui["world"]
    ui["fake"].fail_next("POST", "/pulls", status=502, body={"message": "Bad gateway"}, times=2)
    answer, code = git_cmd(ui, RUN, approve_body(ui, RUN, w["tip"], op="open_pr"))
    assert code == 3 and ui["fake"].pulls == []
    raw = _by(_store(), answer["final_commit"], NOREPLY)["raw"]
    # Retried: the same authorization, carried out by a new publish process.
    assert _cli(ui, "--authorization", answer["auth_id"]) == 3 and ui["fake"].pulls == []
    head = git(w["bare"], "rev-parse", f"refs/heads/haskap/{RUN}")
    assert head == answer["final_commit"]
    # Resumed through the route.
    again, code = git_cmd(ui, RUN, {"auth_id": answer["auth_id"]}, action="resume")
    assert code == 0, again
    [pr] = ui["fake"].pulls
    assert pr["head"]["sha"] == head == answer["final_commit"]
    _by(w["bare"], head, NOREPLY)
    assert _cat(_store(), head)["raw"] == raw and len(_events("commit_prepared")) == 1
    assert git(w["bare"], "rev-list", "--count", f"{w['base_sha']}..{head}") == "1"


# An authorization no longer valid (expired, declined, superseded, edited in the record) is
# refused by the terminal before any commit is made: the commit it names does not exist.
@pytest.mark.parametrize("case", ["expired", "declined", "superseded", "changed_in_the_record"])
def test_an_invalid_authorization_makes_no_commit(ui, case, capsys):
    _connect(ui)
    a, _argv = _approve(ui)
    make, said = REFUSALS[case]
    auth_id = make(ui, a)
    assert _cli(ui, "--authorization", auth_id) == 3
    assert said in capsys.readouterr().err
    assert not _has(_store(), a["final_commit"])
    assert git(ui["world"]["bare"], "for-each-ref", "refs/heads/haskap") == ""


# Historical commits on GitHub are never changed: a first commit an earlier version made (its
# old message, by "Haskap AI") is an ordinary base; the change goes on top of it as a
# fast-forward by the account, and a second publication leaves the first one's commit as it was.
@pytest.mark.parametrize("world", ["old-root"], indirect=True)
def test_historical_published_commits_are_unchanged(ui):
    _connect(ui)
    w = ui["world"]
    root = _cat(w["bare"], w["base_sha"])["raw"]
    answer, code = git_cmd(ui, RUN, approve_body(ui, RUN, w["tip"], op="push_branch"))
    assert code == 0, answer
    first = git(w["bare"], "rev-parse", f"refs/heads/haskap/{RUN}")
    published = _by(w["bare"], first, NOREPLY)
    assert published["parents"] == [w["base_sha"]]
    again, code = git_cmd(ui, RUN, approve_body(ui, RUN, w["tip"], op="push_branch",
                                                head_branch="haskap/second",
                                                commit_message="fix: the second"))
    assert code == 0, again
    assert git(w["bare"], "rev-parse", "refs/heads/main") == w["base_sha"]
    assert _cat(w["bare"], w["base_sha"])["raw"] == root
    assert git(w["bare"], "rev-parse", f"refs/heads/haskap/{RUN}") == first
    assert _cat(w["bare"], first)["raw"] == published["raw"]
    assert _events("base_created") == []


# The shared resolver gives the UI and the terminal one identity: the Approve tab's preview names
# the author the terminal's commit holds.
def test_the_preview_names_the_author_the_terminal_commits(ui):
    from tests.support.github_world import post

    _connect(ui)
    w = ui["world"]
    body = approve_body(ui, RUN, w["tip"], op="push_branch")
    _s, pv = post(ui, f"/api/run/{RUN}/git/preview", body)
    assert pv["ok"] and pv["commit_author"] == NOREPLY, pv
    a = stages.authorize(w["run_dir"], {**body, "commit_author": pv["commit_author"]},
                         where=w["where"], git_base=w["git_base"], viewer=viewer_of(ui["fake"]))
    assert _cli(ui, "--authorization", a["auth_id"]) == 0
    _by(w["bare"], a["final_commit"], pv["commit_author"])
