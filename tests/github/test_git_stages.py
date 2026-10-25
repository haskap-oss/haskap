# tests/github/test_git_stages.py
# Purpose: Checks the user-controlled Git stages end to end with real git: prepare the final commit,
#   publish it to a branch, open a draft or ready pull request, mark a draft ready and merge it,
#   each only as authorized.
# Used by: pytest (scripts/run_tests.py collects it).
# A bare repository stands in for GitHub's git side and FakeGitHub (tests/support/github_world.py)
#   for its API, answering from the bare repository's real refs; merges are real git merges in it.
#   Each scenario checks exact identity: the published commit's tree is the reviewed candidate's
#   tree (git rev-parse <commit>^{tree}), its parent is the run's base, its message the approved
#   one, and the record keeps final commit -> candidate commit -> tree. Each also checks what an
#   unauthorized or mismatched request is prevented from doing: nothing pushed, no pull request
#   opened, no merge, no branch overwritten.

from __future__ import annotations

import subprocess

import pytest

from harness.github import branches, stages
from harness.github import publish as pub
from harness.github.client import GitHubClient, GitHubError
from harness.github.record import publication_state
from tests.support.github_world import FULL, TOKEN, git, make_world

BRANCH = "haskap/fix-total-1"
MESSAGE = "fix: total() no longer adds one\n\nRemoves the stray +1 from total()."
TITLE = "fix: total() no longer adds one"
BODY = "## Summary\n\nRemoves the stray +1.\n\n## Verification\n\nThe suite passed."
NOW = 1_760_000_000


# Returns: the candidate's tip commit and its tree as the world's working copy holds them.
def _candidate(w):
    d = pub.candidate_diff(pub.candidate_of(w["run_dir"], w["where"]))
    return d["tip"], d["tree"]


# Returns: an authorization request for operation op on the world's candidate, overridden by kw.
def _req(w, op, **kw):
    tip, tree = _candidate(w)
    req = {"operation": op, "confirm": True, "repo": FULL, "base": "main",
           "head_branch": BRANCH, "branch_mode": "new", "candidate_commit": tip,
           "candidate_tree": tree, "commit_message": MESSAGE, "pr_title": TITLE,
           "pr_body": BODY, "draft": True}
    req.update(kw)
    return req


# Records an authorization for op (stages.authorize) as the connected account octo.
# Returns: the authorization.
def _auth(w, op, now=NOW, **kw):
    return stages.authorize(w["run_dir"], _req(w, op, **kw), where=w["where"],
                            git_base=w["git_base"], viewer=w["client"].viewer(), now=now)


# Carries out authorization a (stages.execute) against the world's stand-in.
# Returns: the status afterwards.
def _run(w, a, client="world"):
    return stages.execute(w["run_dir"], a["auth_id"], where=w["where"], token=TOKEN,
                          client=w["client"] if client == "world" else client,
                          git_base=w["git_base"])


# Returns: the commit a ref names in the bare repository, or "".
def _remote(w, ref):
    return git(w["bare"], "rev-parse", "--verify", "--quiet", ref, check=False)


# Returns: the publication record's events for the world's run.
def _events(w):
    return [r["event"] for r in stages.read_publication(w["run_dir"].name)]


# Returns: the API calls that change something on GitHub (not GETs).
def _writes(w):
    return [c for c in w["fake"].calls if c[0] != "GET"]


# Returns: the bare repository's refs as "name sha" lines.
def _refs(w):
    return git(w["bare"], "for-each-ref", "--format=%(refname) %(objectname)")


# Checks the identity of a published commit sha: its tree is the candidate's, its only parent is
# the run's base, its message is the approved one, and the record maps it to the candidate.
def _identity(w, sha, message=MESSAGE, repo=None):
    repo = repo or w["bare"]
    tip, tree = _candidate(w)
    assert git(repo, "rev-parse", f"{sha}^{{tree}}") == tree
    assert git(repo, "rev-parse", f"{sha}^@") == w["base_sha"]
    raw = subprocess.run(["git", "-C", str(repo), "cat-file", "commit", sha], capture_output=True,
                         text=True, check=True).stdout
    assert raw.partition("\n\n")[2] == message.strip() + "\n"
    prepared = [r for r in stages.read_publication(w["run_dir"].name)
                if r["event"] == "commit_prepared" and r["final_commit"] == sha]
    assert prepared and prepared[-1]["candidate_commit"] == tip and prepared[-1]["tree"] == tree


# --------------------------------------------------------------------------
# Preparing the final commit
# --------------------------------------------------------------------------

# Scenario: new branch and local commit. Preparing makes the final commit from the reviewed tree
#   with the approved message, predicted before it existed, keeps it in Haskap's commit store as
#   the named local branch, and leaves the internal candidate commit and GitHub untouched (GitHub
#   is only asked who the connected account is).
def test_prepare_commit_makes_the_final_commit_locally_on_a_new_local_branch(world):
    w = world
    before = _refs(w)
    a = _auth(w, "prepare_commit")
    calls = list(w["fake"].calls)
    st = _run(w, a)
    final = a["final_commit"]
    store = stages.commit_store(w["run_dir"].name)
    _identity(w, final, repo=store)
    assert st["git_state"] == "commit_prepared_locally" and st["final_commit"]["sha"] == final
    assert st["final_commit"]["tree_equal"] is True
    assert git(store, "rev-parse", f"refs/heads/{BRANCH}") == final
    assert st["final_commit"]["local_branch"] == BRANCH
    # The internal candidate is not the final commit and is unchanged.
    assert final != w["tip"] and git(w["copy"], "rev-parse", w["wt"].branch) == w["tip"]
    assert _refs(w) == before and w["fake"].pulls == []
    assert w["fake"].calls[len(calls):] == [("GET", "/user")]
    assert publication_state(stages.read_publication(w["run_dir"].name))["state"] \
        == "prepared"


# Scenario: commit without push. A prepared commit is local only: nothing is sent to GitHub
#   (only who is connected is read), and the authorization names it exactly (predicted id ==
#   made id).
def test_a_prepared_commit_is_not_pushed_and_its_id_is_the_authorized_one(world):
    w = world
    a = _auth(w, "prepare_commit", head_branch="")
    assert a["final_commit"] == stages.predicted_commit(
        a["candidate_tree"], w["base_sha"], MESSAGE + "\n", a["identity"], NOW)
    assert a["identity"] == {"name": "Octo", "email": "4242+octo@users.noreply.github.com",
                             "login": "octo", "id": 4242, "source": "noreply"}
    _run(w, a)
    assert _remote(w, f"refs/heads/{BRANCH}") == "" and not _writes(w)
    assert "pushed" not in _events(w) and "approved" not in _events(w)
    assert "Nothing is pushed" in a["sentence"] and a["final_commit"][:12] in a["sentence"]


# --------------------------------------------------------------------------
# Publishing to a branch and opening pull requests
# --------------------------------------------------------------------------

# Scenario: commit and push to branch. The approved commit (not the internal candidate) is pushed
#   to the new feature branch; no pull request is opened; the remote tree is the reviewed tree.
def test_push_branch_publishes_the_approved_commit_and_opens_no_pull_request(world):
    w = world
    a = _auth(w, "push_branch")
    st = _run(w, a)
    final = a["final_commit"]
    assert _remote(w, f"refs/heads/{BRANCH}") == final != w["tip"]
    _identity(w, final)
    assert w["fake"].pulls == [] and st["git_state"] == "published_to_branch"
    assert st["branch"] == {"repo": FULL, "name": BRANCH, "sha": final, "on_default_branch": False}
    assert _remote(w, "refs/heads/main") == w["base_sha"], "the base branch is untouched"
    assert publication_state(stages.read_publication(w["run_dir"].name))["state"] == "pushed"


# Scenario: draft PR. One authorization prepares, pushes and opens a draft pull request whose head
#   is the approved commit and whose title and body are exactly the approved texts.
def test_open_pr_opens_one_draft_pull_request_with_the_approved_texts(world):
    w = world
    a = _auth(w, "open_pr")
    st = _run(w, a)
    [pr] = w["fake"].pulls
    assert pr["draft"] is True and pr["head"]["sha"] == a["final_commit"]
    assert pr["head"]["ref"] == BRANCH and pr["base"]["ref"] == "main"
    assert pr["title"] == TITLE and pr["body"] == BODY
    _identity(w, a["final_commit"])
    assert st["git_state"] == "draft_pr_opened" and st["pr"]["number"] == 1
    state = publication_state(stages.read_publication(w["run_dir"].name))
    assert state["state"] == "published" and state["git_state"] == "draft_pr_opened"
    assert _events(w).count("pr_opened") == 1


# Scenario: ready PR. draft false (an explicit choice) opens a ready-for-review pull request.
def test_a_ready_for_review_pull_request_is_opened_only_when_asked(world):
    w = world
    a = _auth(w, "open_pr", draft=False)
    assert "ready-for-review pull request" in a["sentence"]
    st = _run(w, a)
    [pr] = w["fake"].pulls
    assert pr["draft"] is False and st["git_state"] in ("pr_ready_for_review", "ready_to_merge",
                                                         "checks_pending")
    assert st["git_state"] == "pr_ready_for_review", "the record alone says ready for review"


# Scenario: edit commit message. The person's edited message is the commit's message; its id
#   differs from the drafted message's commit while the tree is the same, and both map to the
#   same candidate.
def test_an_edited_commit_message_is_published_exactly_with_the_same_tree(world):
    w = world
    drafted = _auth(w, "prepare_commit")
    _run(w, drafted)
    edited = "fix(total): drop the off-by-one\n\nThe person rewrote this."
    a = _auth(w, "push_branch", commit_message=edited, edited_by_user=True)
    assert a["final_commit"] != drafted["final_commit"] and a["edited_by_user"] is True
    _run(w, a)
    final = _remote(w, f"refs/heads/{BRANCH}")
    assert final == a["final_commit"]
    _identity(w, final, message=edited)
    assert git(w["bare"], "rev-parse", f"{final}^{{tree}}") == drafted["candidate_tree"]


# Scenario: edit PR body. The edited body is the pull request's body exactly; texts whose digest
#   is not the approved digest are refused before anything is recorded or sent.
def test_an_edited_pull_request_body_is_published_and_a_digest_mismatch_is_refused(world):
    w = world
    body = "## Summary\n\nEdited by the person.\n\n## Limitations\n\nNone known."
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "open_pr", pr_body=body,
              approved_text_sha256=stages.text_sha256(MESSAGE, TITLE, BODY))
    assert refused.value.kind == "approval_mismatch"
    assert "authorized" not in _events(w) and w["fake"].pulls == []
    a = _auth(w, "open_pr", pr_body=body, edited_by_user=True,
              approved_text_sha256=stages.text_sha256(MESSAGE, TITLE, body))
    _run(w, a)
    assert w["fake"].pulls[0]["body"] == body


# Scenario: drafting failure. Without a draft the plan still offers the operations and nothing is
#   invented: an empty message or title is refused, and the person's own text is published.
def test_without_a_draft_nothing_is_invented_and_typed_text_is_published(world):
    w = world

    # The drafter is unavailable.
    def broken(_cid):
        raise RuntimeError("no eligible model")

    p = stages.plan(w["run_dir"], where=w["where"], client=w["client"], git_base=w["git_base"],
                    drafts_of=broken)
    assert p["available"] and p["drafts"] is None and "no eligible model" in p["drafts_error"]
    assert {x["id"]: x["enabled"] for x in p["actions"]}["draft_pr"] is True
    for field, kind in (("commit_message", "input"), ("pr_title", "input")):
        with pytest.raises(pub.PublishRefused) as refused:
            _auth(w, "open_pr", **{field: "   "})
        assert refused.value.kind == kind
    assert "authorized" not in _events(w)
    a = _auth(w, "open_pr", commit_message="Typed by hand", pr_title="Typed title",
              pr_body="")
    _run(w, a)
    assert w["fake"].pulls[0]["title"] == "Typed title"
    _identity(w, a["final_commit"], message="Typed by hand")


# --------------------------------------------------------------------------
# Branch controls
# --------------------------------------------------------------------------

# Scenario: invalid branch. Names git or GitHub refuse, the internal namespace and the base itself
#   are refused before anything is recorded; the suggestion is valid and collision-free.
@pytest.mark.parametrize("name", ["has space", "a..b", "ends.lock", "-dash", "HEAD",
                                  "refs/heads/x", "a" * 40, "harness/run-1/x", "x" * 300,
                                  "main", "tilde~1", ""])
def test_invalid_feature_branch_names_are_refused(world, name):
    w = world
    before = _refs(w)
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "push_branch", head_branch=name)
    assert refused.value.kind == "branch_invalid", str(refused.value)
    assert "authorized" not in _events(w) and _refs(w) == before


# Checks the suggested name: haskap/<topic>-<6 characters of the run id>, valid, and moved
#   past taken names.
def test_the_suggested_branch_is_valid_and_collision_free():
    first = branches.suggest("Add slugify() utility & tests!", "run-42d0394cb263")
    assert first == "haskap/slugify-utility-42d039" and not branches.problem(first)
    assert branches.suggest("Add slugify() utility & tests!", "run-42d0394cb263",
                            {first, first + "-2"}) == first + "-3"


# Scenario: existing branch. A branch at the run's base is an eligible feature branch: pushing to
#   it is a fast-forward from the head the person saw; validate_branch says so first.
def test_an_existing_branch_at_the_base_is_fast_forwarded_to_the_approved_commit(world):
    w = world
    git(w["copy"], "push", "-q", str(w["bare"]), f"{w['base_sha']}:refs/heads/feature")
    v = stages.validate_branch(w["run_dir"], "feature", "existing", where=w["where"],
                               client=w["client"], git_base=w["git_base"])
    assert v["ok"] and v["eligible"] and v["remote_sha"] == w["base_sha"]
    assert not stages.validate_branch(w["run_dir"], "feature", "new", where=w["where"],
                                      client=w["client"], git_base=w["git_base"])["ok"]
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "push_branch", head_branch="feature", branch_mode="existing")
    assert refused.value.kind == "input", "the head the person saw must be named"
    a = _auth(w, "push_branch", head_branch="feature", branch_mode="existing",
              expected_remote_head=w["base_sha"])
    _run(w, a)
    assert _remote(w, "refs/heads/feature") == a["final_commit"]
    _identity(w, a["final_commit"])


# The default branch is never a feature branch: naming it as the head against another base is
# refused, so only a direct-commit authorization can publish to it.
def test_the_default_branch_is_not_an_eligible_feature_branch(world):
    w = world
    git(w["copy"], "push", "-q", str(w["bare"]), f"{w['base_sha']}:refs/heads/develop")
    a = _auth(w, "push_branch", base="develop", head_branch="main", branch_mode="existing",
              expected_remote_head=w["base_sha"])
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "branch_ineligible"
    assert _remote(w, "refs/heads/main") == w["base_sha"]
    v = stages.validate_branch(w["run_dir"], "main", "existing", where=w["where"],
                               client=w["client"], git_base=w["git_base"])
    assert not v["eligible"] and "default branch" in v["why_not"]


# Scenario: divergence. An existing branch that moved since it was reviewed, or holds commits the
#   approved commit does not contain, is never overwritten: the push is refused before it is
#   tried and the branch keeps its own commit.
def test_a_diverged_or_moved_existing_branch_is_never_overwritten(world, tmp_path):
    w = world
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(w["bare"]), str(other)], check=True)
    git(other, "-c", "user.email=o@o", "-c", "user.name=o", "commit", "-q", "--allow-empty",
        "-m", "someone else's work")
    git(other, "push", "-q", "origin", "HEAD:refs/heads/feature")
    theirs = _remote(w, "refs/heads/feature")
    v = stages.validate_branch(w["run_dir"], "feature", "existing", where=w["where"],
                               client=w["client"], git_base=w["git_base"])
    assert not v["eligible"] and "fresh review" in v["why_not"]
    a = _auth(w, "push_branch", head_branch="feature", branch_mode="existing",
              expected_remote_head=theirs)
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "branch_diverged"
    assert _remote(w, "refs/heads/feature") == theirs
    moved = _auth(w, "push_branch", head_branch="feature", branch_mode="existing",
                  expected_remote_head=w["base_sha"])
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, moved)
    assert refused.value.kind == "branch_diverged" and "moved since you reviewed" in str(refused.value)
    assert _remote(w, "refs/heads/feature") == theirs
    taken = _auth(w, "push_branch", head_branch="feature", branch_mode="new")
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, taken)
    assert refused.value.kind == "branch_taken" and _remote(w, "refs/heads/feature") == theirs


# Scenario: push rejected. GitHub's answer said the branch was absent, but by the time of the push
#   another commit is there: git itself rejects the non-fast-forward (no force), the branch keeps
#   its commit, and the failure is recorded with nothing claimed as pushed.
def test_a_rejected_push_overwrites_nothing_and_is_recorded(world, tmp_path):
    w = world
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(w["bare"]), str(other)], check=True)
    git(other, "-c", "user.email=o@o", "-c", "user.name=o", "commit", "-q", "--allow-empty",
        "-m", "raced in")
    git(other, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
    theirs = _remote(w, f"refs/heads/{BRANCH}")
    w["fake"].fail_next("GET", f"/git/ref/heads/{BRANCH}", status=404,
                        body={"message": "Not Found"})
    a = _auth(w, "push_branch")
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "branch_diverged", str(refused.value)
    assert _remote(w, f"refs/heads/{BRANCH}") == theirs
    st = stages.status(w["run_dir"].name)
    assert st["activity"] == "failed" and st["failure"]["kind"] == "branch_diverged"
    assert "pushed" not in _events(w)


# Scenario: protected default branch. A direct commit to a branch GitHub shows protected is
#   refused before any push, and the refusal offers the branch and pull request path; the plan
#   offers no direct commit and names the protection.
def test_a_protected_default_branch_refuses_a_direct_commit(world):
    w = world
    w["fake"].protection["main"] = {"required_checks": ["ci"], "required_reviews": 1}
    a = _auth(w, "direct_commit", head_branch="main", confirm_direct=True)
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "protected" and "pull request" in refused.value.recovery
    assert _remote(w, "refs/heads/main") == w["base_sha"] and not _writes(w)
    p = stages.plan(w["run_dir"], where=w["where"], client=w["client"], git_base=w["git_base"])
    direct = next(x for x in p["actions"] if x["id"] == "direct_commit")
    assert not direct["enabled"] and "protected" in direct["why_not"]
    assert p["protection"]["state"] == "protected" and p["protection"]["required_checks"] == ["ci"]


# A 403 "upgrade" answer leaves protection unknown (never assumed open): a direct commit then
#   needs an explicit acknowledgement, and a push the server refuses is reported as protected.
def test_unknown_protection_is_said_as_unknown_and_a_refused_push_is_respected(world):
    w = world
    w["fake"].upgrade = True
    prot = w["client"].protection(FULL, "main")
    assert prot["state"] == "unknown" and "403" in prot["reason"]
    a = _auth(w, "direct_commit", head_branch="main", confirm_direct=True)
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "protection_unknown"
    w["fake"].refuse_pushes_to("main")
    b = _auth(w, "direct_commit", head_branch="main", confirm_direct=True,
              acknowledge_unknown_protection=True)
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, b)
    assert refused.value.kind == "protected", str(refused.value)
    assert _remote(w, "refs/heads/main") == w["base_sha"]


# Scenario: direct default-branch authorization. Without its own confirmation it is refused; with
#   it, on an unprotected default branch at the run's base, main fast-forwards to the approved
#   commit and no pull request is opened.
def test_a_direct_commit_needs_its_own_confirmation_and_is_a_fast_forward(world):
    w = world
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "direct_commit", head_branch="main")
    assert refused.value.kind == "not_authorized"
    a = _auth(w, "direct_commit", head_branch="main", confirm_direct=True)
    assert "directly to main" in a["sentence"] and "never a force push" in a["sentence"]
    st = _run(w, a)
    assert _remote(w, "refs/heads/main") == a["final_commit"] and w["fake"].pulls == []
    _identity(w, a["final_commit"])
    assert st["branch"]["on_default_branch"] is True and st["git_state"] == "published_to_branch"


# A direct commit is refused when the default branch moved past the run's base (it would not be
# a fast-forward), whatever the authorization says.
def test_a_direct_commit_onto_a_moved_default_branch_is_refused(world, tmp_path):
    w = world
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(w["bare"]), str(other)], check=True)
    git(other, "-c", "user.email=o@o", "-c", "user.name=o", "commit", "-q", "--allow-empty",
        "-m", "moved")
    git(other, "push", "-q", "origin", "HEAD:main")
    moved = _remote(w, "refs/heads/main")
    a = _auth(w, "direct_commit", head_branch="main", confirm_direct=True,
              accept_stale_base=moved)
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "branch_diverged" and _remote(w, "refs/heads/main") == moved


# Never assume main: a repository whose default branch is trunk is published against trunk.
def test_the_real_default_branch_is_used_not_main(tmp_path):
    w = make_world(tmp_path, default_branch="trunk")
    p = stages.plan(w["run_dir"], where=w["where"], client=w["client"], git_base=w["git_base"])
    assert p["repo"]["default_branch"] == "trunk" and p["base"]["branch"] == "trunk"
    a = _auth(w, "open_pr", base="trunk")
    _run(w, a)
    assert w["fake"].pulls[0]["base"]["ref"] == "trunk"
    assert _remote(w, "refs/heads/main") == ""


# Scenario: empty repo init. An empty repository needs the first base commit approved with the
#   operation; then its default branch holds Haskap's empty base commit (no files) and the change
#   arrives on the feature branch as a draft pull request on top of it.
def test_an_empty_repository_gets_its_first_base_commit_only_when_authorized(tmp_path):
    from harness.runtime.repo_copy import EMPTY_TREE

    w = make_world(tmp_path, empty=True)
    p = stages.plan(w["run_dir"], where=w["where"], client=w["client"], git_base=w["git_base"])
    assert p["first_base_commit"]["needed"] and p["base"]["empty_remote"]
    # Without the first base commit approved, carrying it out pushes nothing.
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, _auth(w, "open_pr"))
    assert refused.value.kind == "first_base_needed" and _refs(w) == ""
    a = _auth(w, "open_pr", first_base_commit=True)
    assert "empty base commit" in a["sentence"]
    _run(w, a)
    assert _remote(w, "refs/heads/main") == w["base_sha"]
    assert git(w["bare"], "rev-parse", "main^{tree}") == EMPTY_TREE
    _identity(w, a["final_commit"])
    assert "base_created" in _events(w) and w["fake"].pulls[0]["base"]["ref"] == "main"


# Scenario: the repository's default branch already holds Haskap's empty base (an earlier
#   publication created it). Nothing says the repository has no commits, no first base commit
#   is asked for or created, and the change arrives on the feature branch on top of that base.
def test_a_default_branch_already_at_the_empty_base_needs_no_first_base_commit(tmp_path):
    w = make_world(tmp_path, empty=True)
    subprocess.run(["git", "-C", str(w["copy"]), "push", "-q", str(w["bare"]),
                    f"{w['base_sha']}:refs/heads/main"], check=True, capture_output=True)
    p = stages.plan(w["run_dir"], where=w["where"], client=w["client"], git_base=w["git_base"])
    assert p["first_base_commit"] == {"needed": False, "explanation": ""}
    assert not p["base"]["empty_remote"] and p["base"]["head_sha"] == w["base_sha"]
    a = _auth(w, "open_pr")
    assert "no commits" not in a["sentence"] and "empty base commit" not in a["sentence"]
    _run(w, a)
    assert _remote(w, "refs/heads/main") == w["base_sha"]
    _identity(w, a["final_commit"])
    assert "base_created" not in _events(w) and w["fake"].pulls[0]["base"]["ref"] == "main"


# --------------------------------------------------------------------------
# Recovery and idempotence
# --------------------------------------------------------------------------

# Scenario: PR creation failure after push. The branch is pushed, GitHub fails to open the pull
#   request, the failure is retryable and resuming the same authorization opens exactly one pull
#   request without pushing again.
def test_a_pull_request_that_failed_after_the_push_is_opened_on_resume(world):
    w = world
    w["fake"].fail_next("POST", f"/repos/{FULL}/pulls", status=502, body={"message": "Bad Gateway"})
    a = _auth(w, "open_pr")
    with pytest.raises(GitHubError) as failed:
        _run(w, a)
    assert failed.value.kind == "pr_create_failed"
    assert _remote(w, f"refs/heads/{BRANCH}") == a["final_commit"] and w["fake"].pulls == []
    st = stages.status(w["run_dir"].name)
    assert st["failure"]["retryable"] and st["failure"]["step"] == "open_pr"
    assert st["git_state"] == "published_to_branch"
    _run(w, a)
    assert len(w["fake"].pulls) == 1
    pushed = [r for r in stages.read_publication(w["run_dir"].name) if r["event"] == "pushed"]
    assert [p["reused"] for p in pushed] == [False, True], "the retry did not push again"


# Scenario: retry after network interruption. The pull request was created but its answer was
#   lost; resuming adopts it rather than opening a second one.
def test_a_network_interruption_is_resumed_without_a_duplicate(world):
    w = world
    w["fake"].fail_next("POST", f"/repos/{FULL}/pulls", network=True, apply=True)
    a = _auth(w, "open_pr")
    with pytest.raises(GitHubError) as failed:
        _run(w, a)
    assert failed.value.kind == "network" and len(w["fake"].pulls) == 1
    st = _run(w, a)
    assert len(w["fake"].pulls) == 1 and st["pr"]["number"] == 1
    opened = [r for r in stages.read_publication(w["run_dir"].name) if r["event"] == "pr_opened"]
    assert opened[-1]["adopted"] is True


# A git push that cannot reach the remote fails as network and the same authorization completes
# once it can.
def test_a_push_that_could_not_reach_github_is_retried(world):
    w = world
    # The API still answers; only the git remote cannot be reached.
    hidden = w["bare"].with_name("hidden.git")
    a = _auth(w, "push_branch")
    w["bare"].rename(hidden)
    w["fake"].bare = hidden
    try:
        with pytest.raises(pub.PublishRefused) as failed:
            _run(w, a)
    finally:
        hidden.rename(w["bare"])
        w["fake"].bare = w["bare"]
    assert failed.value.kind == "network", str(failed.value)
    _run(w, a)
    assert _remote(w, f"refs/heads/{BRANCH}") == a["final_commit"]


# Rate limiting: a short wait GitHub asks for is taken and reported; a long one is not waited out
# but reported with the time it ends, retryable, with nothing pushed.
def test_rate_limits_are_backed_off_and_reported(world):
    w = world
    slept = []
    w["client"].sleep = slept.append
    w["client"].clock = lambda: 1000.0
    w["fake"].fail_next("GET", f"/repos/{FULL}", status=403, times=1,
                        headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1002"},
                        body={"message": "API rate limit exceeded"})
    a = _auth(w, "push_branch")
    _run(w, a)
    assert slept == [2.0] and w["client"].waited == [2.0]
    w2 = make_world(w["tmp"] / "second", run_id="run-2")
    w2["client"].sleep = slept.append
    w2["fake"].fail_next("GET", "/pulls?", status=429, times=5, headers={"retry-after": "3600"},
                         body={"message": "secondary rate limit"})
    b = _auth(w2, "open_pr")
    with pytest.raises(GitHubError) as limited:
        _run(w2, b)
    assert limited.value.kind == "rate_limit" and "resets at" in str(limited.value)
    assert stages.status(w2["run_dir"].name)["failure"]["retryable"] is True
    assert w2["fake"].pulls == [] and len(slept) == 1


# Scenario: existing PR detection. An open pull request on the head at the approved commit is
#   adopted, never duplicated; one at another commit is refused and left alone.
def test_an_existing_pull_request_is_adopted_or_refused_never_duplicated(world):
    w = world
    a = _auth(w, "push_branch")
    _run(w, a)
    w["fake"].pulls.append({"number": 9, "html_url": f"https://github.test/{FULL}/pull/9",
                            "draft": True, "state": "open", "title": "opened elsewhere",
                            "body": "", "merged": False,
                            "head": {"ref": BRANCH, "sha": a["final_commit"],
                                     "repo": {"full_name": FULL}},
                            "base": {"ref": "main", "repo": {"full_name": FULL}}})
    b = _auth(w, "open_pr", final_commit=a["final_commit"])
    st = _run(w, b)
    assert len(w["fake"].pulls) == 1 and st["pr"]["number"] == 9
    w2 = make_world(w["tmp"] / "second", run_id="run-2")
    w2["fake"].pulls.append({"number": 4, "html_url": f"https://github.test/{FULL}/pull/4",
                             "draft": True, "state": "open", "title": "t", "body": "",
                             "merged": False,
                             "head": {"ref": BRANCH, "sha": "0" * 40, "repo": {"full_name": FULL}},
                             "base": {"ref": "main", "repo": {"full_name": FULL}}})
    c = _auth(w2, "open_pr")
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w2, c)
    assert refused.value.kind == "pr_mismatch" and len(w2["fake"].pulls) == 1


# Scenario: user declines. Declining is recorded and sends nothing; it authorizes nothing later.
def test_declining_sends_nothing_and_authorizes_nothing(world):
    w = world
    a = _auth(w, "open_pr")
    _run(w, a)
    calls = list(w["fake"].calls)
    assert stages.decline(w["run_dir"].name, "merge_pr", "not now") == {
        "declined": True, "operation": "merge_pr"}
    assert w["fake"].calls == calls and w["fake"].merges == []
    st = stages.status(w["run_dir"].name)
    assert st["declined"][0]["operation"] == "merge_pr" and st["git_state"] == "draft_pr_opened"
    assert publication_state(stages.read_publication(w["run_dir"].name))["state"] \
        == "published"


# Scenario: candidate changes after approval. A candidate branch moved after the authorization
#   was recorded is refused when it is carried out: nothing is prepared or pushed.
def test_a_candidate_changed_after_approval_is_refused(world):
    w = world
    a = _auth(w, "open_pr")
    (w["wt"].path / "src" / "app.py").write_text("def total(xs):\n    return 0\n")
    git(w["wt"].path, "commit", "-qam", "changed after approval")
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "candidate_changed", str(refused.value)
    assert "commit_prepared" not in _events(w) and _refs(w).count("refs/heads/") == 1
    assert w["fake"].pulls == [] and not _writes(w)


# An authorization edited in the record, or a push naming a commit that was never prepared, is
# refused: what is carried out is only what was approved.
def test_an_altered_or_unprepared_authorization_is_refused(world):
    w = world
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "push_branch", final_commit="a" * 40)
    assert refused.value.kind == "approval_mismatch"
    prepared = _auth(w, "prepare_commit")
    _run(w, prepared)
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "push_branch", final_commit=prepared["final_commit"], commit_message="other")
    assert refused.value.kind == "approval_mismatch"
    a = _auth(w, "push_branch", final_commit=prepared["final_commit"])
    import json

    from harness.github.record import append

    forged = {**stages.find_authorization(stages.read_publication(w["run_dir"].name),
                                          a["auth_id"]), "head_branch": "elsewhere"}
    append(w["run_dir"].name, json.dumps(forged) + "\n")
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "not_authorized" and _remote(w, "refs/heads/elsewhere") == ""


# The sentence names every decision made with the operation (criteria accepted as not verified,
# a moved base accepted, an unknown protection acknowledged); an approval whose echoed sentence or
# its digest is not the server's is refused with nothing recorded; and a recorded sentence that
# does not say what the fields authorize is refused even with its digest recomputed.
def test_the_sentence_names_every_decision_and_must_be_the_one_read(world, tmp_path):
    import hashlib
    import json

    from harness.github.record import append
    from tests.security.test_boundaries import _move_main
    from tests.support.completeness_world import make_incomplete

    w = world
    head = _move_main(w)
    make_incomplete(w["run_dir"])
    plain = stages.check_request(w["run_dir"], _req(w, "open_pr", accept_incomplete="AC4",
                                                    accept_stale_base=head),
                                 where=w["where"], git_base=w["git_base"], now=NOW,
                                 viewer=w["client"].viewer())
    words = plain["sentence"]
    assert "You accept AC4 as not independently verified." in words
    assert f"has moved to {head[:12]}" in words and "not tested together" in words
    direct = stages.check_request(w["run_dir"], _req(w, "direct_commit", head_branch="main",
                                                     confirm_direct=True,
                                                     acknowledge_unknown_protection=True,
                                                     accept_incomplete="AC4"),
                                  where=w["where"], git_base=w["git_base"], now=NOW,
                                  viewer=w["client"].viewer())
    assert "whether main is protected on GitHub is unknown" in direct["sentence"]
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "open_pr", accept_incomplete="AC4", accept_stale_base=head,
              sentence=words.split(" You accept")[0])
    assert refused.value.kind == "approval_mismatch" and "authorized" not in _events(w)
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "open_pr", accept_incomplete="AC4", accept_stale_base=head,
              sentence_sha256="0" * 64)
    assert refused.value.kind == "approval_mismatch" and "authorized" not in _events(w)
    a = _auth(w, "open_pr", accept_incomplete="AC4", accept_stale_base=head, sentence=words,
              sentence_sha256=hashlib.sha256(words.encode()).hexdigest())
    assert a["sentence"] == words and a["sentence_sha256"] == stages.sentence_sha256(words)
    recorded = stages.find_authorization(stages.read_publication(w["run_dir"].name),
                                         a["auth_id"])
    assert recorded["sentence"] == words
    # A forger who rewrites the sentence and recomputes the digest is still refused.
    forged = {k: v for k, v in recorded.items() if k not in ("ts", "event")}
    forged["sentence"] = words.split(" You accept")[0]
    forged["sentence_sha256"] = stages.sentence_sha256(forged["sentence"])
    forged.pop("auth_sha256")
    forged["auth_sha256"] = stages._digest(forged)
    append(w["run_dir"].name, json.dumps({"event": "authorized", **forged}) + "\n")
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "not_authorized" and w["fake"].pulls == []


# Scenario: restart during publication. The publisher dies after its push (no failure recorded);
#   with no lock held the status says interrupted at open_pr, and resuming the same authorization
#   completes with one pull request and no second push.
def test_a_restart_during_publication_resumes_from_the_journal(world, monkeypatch):
    w = world
    a = _auth(w, "open_pr")

    # The process is killed while opening the pull request.
    def killed(*_a, **_k):
        raise KeyboardInterrupt

    with monkeypatch.context() as mp:
        mp.setattr(GitHubClient, "create_pull", killed)
        with pytest.raises(KeyboardInterrupt):
            _run(w, a)
    st = stages.status(w["run_dir"].name)
    assert st["activity"] == "interrupted" and st["failure"]["step"] == "open_pr"
    state = publication_state(stages.read_publication(w["run_dir"].name))
    assert state["state"] == "failed" and state["kind"] == "interrupted" and state["retryable"]
    st = _run(w, a)
    assert len(w["fake"].pulls) == 1 and st["activity"] == "idle"
    assert _events(w).count("commit_prepared") == 1


# An authorization whose publisher has not yet taken the lock reads as starting, not as an
# interrupted failure (a page or script waiting for the outcome must not take it for one); with
# no step recorded long after, it is interrupted and resumable.
def test_a_just_recorded_authorization_reads_as_starting_not_failed():
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    fresh = [{"event": "authorized", "auth_id": "a1", "operation": "open_pr",
              "ts": now.isoformat()}]
    st = publication_state(fresh)
    assert st["state"] == "in_progress" and st["step"] == "starting", st
    old = [{**fresh[0], "ts": (now - timedelta(minutes=5)).isoformat()}]
    st = publication_state(old)
    assert st["state"] == "failed" and st["kind"] == "interrupted" and st["retryable"]


# Scenario: repeated publication requests. The same request records one authorization (same id,
#   same final commit); carrying it out again is a no-op that writes nothing to GitHub.
def test_repeated_requests_are_no_ops(world):
    w = world
    a = _auth(w, "open_pr", now=NOW)
    again = _auth(w, "open_pr", now=NOW + 999)
    assert again["auth_id"] == a["auth_id"] and again["final_commit"] == a["final_commit"]
    assert again.get("repeated") and _events(w).count("authorized") == 1
    _run(w, a)
    writes, events = len(_writes(w)), len(_events(w))
    st = _run(w, a)
    assert len(_writes(w)) == writes and len(_events(w)) == events
    assert len(w["fake"].pulls) == 1 and st["git_state"] == "draft_pr_opened"


# Auth and permission failures are clear refusals with nothing pushed.
def test_auth_and_permission_failures_are_clear_refusals(world):
    w = world
    a = _auth(w, "push_branch")
    bad = GitHubClient("ghp_" + "X" * 36, api="https://api.test",
                       transport=lambda *_: (401, {}, b'{"message": "Bad credentials"}'))
    with pytest.raises(GitHubError) as failed:
        _run(w, a, client=bad)
    assert failed.value.kind == "auth" and "token" in str(failed.value)
    w["fake"].can_push = False
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "permission"
    assert _remote(w, f"refs/heads/{BRANCH}") == ""


# --------------------------------------------------------------------------
# Merging
# --------------------------------------------------------------------------

# Opens a ready pull request for the world and marks its head's check passed.
# Returns: (the open_pr authorization, the pull request number).
def _ready_pr(w, checks=("success",)):
    a = _auth(w, "open_pr", draft=False)
    _run(w, a)
    w["fake"].check_runs[a["final_commit"]] = [
        {"name": f"ci-{i}", "status": "completed", "conclusion": c} for i, c in enumerate(checks)]
    return a, 1


# Returns: a merge_pr authorization for pull request n of open_pr authorization a.
def _merge_auth(w, a, n, **kw):
    return _auth(w, "merge_pr", pr_number=n, final_commit=a["final_commit"],
                 merge_method=kw.pop("merge_method", "merge"), **kw)


# Scenario: merge authorization. A merge is its own authorization, offered with only the methods
#   the repository allows; it merges the approved head with real git, keeps the branch, and the
#   base then holds the approved tree. Merged is said only once GitHub merged it.
def test_a_merge_is_a_separate_authorization_with_only_allowed_methods(world):
    w = world
    a, n = _ready_pr(w)
    st = stages.status(w["run_dir"].name, client=w["client"])
    assert st["git_state"] == "ready_to_merge" and st["merge"]["ready"]
    assert publication_state(stages.read_publication(w["run_dir"].name))["git_state"] \
        != "merged"
    w["fake"].merge_methods["squash"] = False
    p = stages.plan(w["run_dir"], where=w["where"], client=w["client"], git_base=w["git_base"])
    assert p["repo"]["merge_methods"] == {"merge": True, "squash": False, "rebase": True}
    squash = _merge_auth(w, a, n, merge_method="squash")
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, squash)
    assert refused.value.kind == "merge_method_not_allowed" and w["fake"].merges == []
    m = _merge_auth(w, a, n)
    assert "only while its head is" in m["sentence"] and "is kept" in m["sentence"]
    st = _run(w, m)
    [done] = w["fake"].merges
    assert done["head"] == a["final_commit"] and done["method"] == "merge"
    assert git(w["bare"], "rev-parse", "main^2") == a["final_commit"]
    assert git(w["bare"], "rev-parse", "main^{tree}") == a["candidate_tree"]
    assert _remote(w, f"refs/heads/{BRANCH}") == a["final_commit"], "the branch is kept"
    assert st["git_state"] == "merged" and stages.status(
        w["run_dir"].name, client=w["client"])["git_state"] == "merged"


# A squash or rebase merge lands the approved tree on the base; the branch is deleted only when
# the authorization asks for it.
@pytest.mark.parametrize("method", ["squash", "rebase"])
def test_squash_and_rebase_land_the_approved_tree_and_delete_only_when_asked(world, method):
    w = world
    a, n = _ready_pr(w)
    _run(w, _merge_auth(w, a, n, merge_method=method, delete_branch=True))
    assert git(w["bare"], "rev-parse", "main^{tree}") == a["candidate_tree"]
    assert git(w["bare"], "rev-parse", "main^") == w["base_sha"]
    assert _remote(w, f"refs/heads/{BRANCH}") == "" and "branch_deleted" in _events(w)


# Scenario: merge checks incomplete. A required check without a result, or a failing check, stops
#   the merge before GitHub is asked, even where GitHub would let an administrator bypass it.
def test_a_merge_with_incomplete_or_failing_checks_is_refused_without_bypass(world):
    w = world
    w["fake"].admin_bypass = True
    w["fake"].protection["main"] = {"required_checks": ["ci-0", "build"], "required_reviews": 0}
    a, n = _ready_pr(w)
    st = stages.status(w["run_dir"].name, client=w["client"])
    assert st["git_state"] == "checks_pending" and st["checks"]["missing_required"] == ["build"]
    m = _merge_auth(w, a, n)
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, m)
    assert refused.value.kind == "checks_incomplete", str(refused.value)
    assert w["fake"].merges == [] and not any("/merge" in c[1] for c in w["fake"].calls)
    w["fake"].check_runs[a["final_commit"]].append(
        {"name": "build", "status": "completed", "conclusion": "failure"})
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, m)
    assert refused.value.kind == "checks_incomplete" and w["fake"].merges == []


# Required reviews: a missing approval or a requested change stops the merge; changes requested is
# its own state.
def test_a_merge_without_the_required_review_is_refused(world):
    w = world
    w["fake"].admin_bypass = True
    w["fake"].protection["main"] = {"required_checks": [], "required_reviews": 1}
    a, n = _ready_pr(w)
    w["fake"].reviews[n] = [{"user": {"login": "rev"}, "state": "CHANGES_REQUESTED"}]
    assert stages.status(w["run_dir"].name, client=w["client"])["git_state"] == "changes_requested"
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, _merge_auth(w, a, n))
    assert refused.value.kind == "reviews_required" and w["fake"].merges == []


# Scenario: merge conflicts. A base that changed the same lines makes the pull request unmergeable:
#   the merge is refused with GitHub's reason and nothing is merged.
def test_a_conflicting_pull_request_is_not_merged(world, tmp_path):
    w = world
    a, n = _ready_pr(w)
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(w["bare"]), str(other)], check=True)
    (other / "src" / "app.py").write_text("def total(xs):\n    return sum(xs) + 2\n")
    git(other, "-c", "user.email=o@o", "-c", "user.name=o", "commit", "-qam", "conflict")
    git(other, "push", "-q", "origin", "HEAD:main")
    st = stages.status(w["run_dir"].name, client=w["client"])
    assert st["pr"]["mergeable"] is False and not st["merge"]["ready"]
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, _merge_auth(w, a, n))
    assert refused.value.kind == "not_mergeable" and "conflicts" in str(refused.value)
    assert w["fake"].merges == []


# The merge-head check: a pull request whose head moved after the merge was authorized is not
# merged, and an unknown mergeable state is a retryable refusal, never a merge.
def test_a_moved_head_or_unknown_mergeability_is_never_merged(world, tmp_path):
    w = world
    a, n = _ready_pr(w)
    m = _merge_auth(w, a, n)
    w["fake"].mergeable_unknown = 5
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, m)
    assert refused.value.kind == "mergeable_unknown" and w["fake"].merges == []
    assert stages.status(w["run_dir"].name)["failure"]["retryable"]
    w["fake"].mergeable_unknown = 0
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", "-b", BRANCH, str(w["bare"]), str(other)], check=True)
    git(other, "-c", "user.email=o@o", "-c", "user.name=o", "commit", "-q", "--allow-empty",
        "-m", "pushed after approval")
    git(other, "push", "-q", "origin", f"HEAD:{BRANCH}")
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, m)
    assert refused.value.kind == "head_moved" and w["fake"].merges == []
    st = stages.status(w["run_dir"].name, client=w["client"])
    assert next(p for p in st["merge"]["preconditions"] if p["name"] == "head")["ok"] is False


# Fail closed: when GitHub does not show the required checks or reviews (a 403 "upgrade" answer),
# the merge is refused naming what is unknown, read again when it is carried out, and goes ahead
# only when the person acknowledged exactly those unknowns.
def test_unknown_merge_preconditions_are_refused_unless_acknowledged(world):
    w = world
    a, n = _ready_pr(w)
    m = _merge_auth(w, a, n)
    w["fake"].upgrade = True  # after the authorization: read again when carried out
    st = stages.status(w["run_dir"].name, client=w["client"])
    assert st["git_state"] == "pr_ready_for_review" and not st["merge"]["ready"]
    assert sorted(st["merge"]["unknown"]) == ["required_checks", "required_reviews"]
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, m)
    assert refused.value.kind == "precondition_unknown", str(refused.value)
    assert "required checks" in str(refused.value) and "required reviews" in str(refused.value)
    assert w["fake"].merges == [] and not any("/merge" in c[1] for c in w["fake"].calls)
    partly = _merge_auth(w, a, n, acknowledge_unknown=["required_checks"])
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, partly)
    assert refused.value.kind == "precondition_unknown" and "required reviews" in str(refused.value)
    assert "required checks (" not in str(refused.value) and w["fake"].merges == []
    with pytest.raises(pub.PublishRefused) as refused:
        _merge_auth(w, a, n, acknowledge_unknown=["everything"])
    assert refused.value.kind == "input"
    both = _merge_auth(w, a, n, acknowledge_unknown=["required_reviews", "required_checks"])
    assert "GitHub does not show required checks, required reviews" in both["sentence"]
    _run(w, both)
    assert len(w["fake"].merges) == 1


# A draft pull request is not merged, and merge needs a pull request this run opened.
def test_a_draft_is_not_merged_and_a_merge_needs_a_recorded_pull_request(world):
    w = world
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "merge_pr", pr_number=1, final_commit="a" * 40, merge_method="merge")
    assert refused.value.kind == "not_authorized"
    a = _auth(w, "open_pr")
    _run(w, a)
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, _merge_auth(w, a, 1))
    assert refused.value.kind == "pr_draft" and w["fake"].merges == []


# Draft to ready: marking a draft pull request ready is its own authorization with its own
# sentence; it marks only the draft this run opened at the approved head, and is idempotent.
def test_marking_a_draft_ready_is_its_own_authorization(world):
    w = world
    a = _auth(w, "open_pr")
    _run(w, a)
    ready = _auth(w, "mark_ready", pr_number=1, final_commit=a["final_commit"])
    assert ready["sentence"] == "Mark draft PR #1 ready for review. Nothing is merged."
    st = _run(w, ready)
    assert w["fake"].marked_ready == [1] and w["fake"].pulls[0]["draft"] is False
    assert st["git_state"] == "pr_ready_for_review" and w["fake"].merges == []
    assert publication_state(stages.read_publication(w["run_dir"].name))["git_state"] \
        == "pr_ready_for_review"
    calls = len(w["fake"].calls)
    _run(w, ready)
    assert len(w["fake"].calls) == calls and w["fake"].marked_ready == [1], "a repeat is a no-op"
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "mark_ready", pr_number=1, final_commit=a["final_commit"], now=NOW + 5)
    assert refused.value.kind == "pr_not_draft"


# Marking ready is refused for a pull request that is not a draft, whose head is not the approved
# commit, or when GitHub refuses the token; nothing is changed.
def test_marking_ready_is_refused_unless_it_is_the_approved_draft(world, tmp_path):
    w = world
    a = _auth(w, "open_pr")
    _run(w, a)
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "mark_ready", pr_number=1, final_commit="a" * 40)
    assert refused.value.kind == "approval_mismatch"
    ready = _auth(w, "mark_ready", pr_number=1, final_commit=a["final_commit"])
    w["fake"].graphql_forbidden = True
    with pytest.raises(GitHubError) as failed:
        _run(w, ready)
    assert failed.value.kind == "permission" and w["fake"].pulls[0]["draft"] is True
    w["fake"].graphql_forbidden = False
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", "-b", BRANCH, str(w["bare"]), str(other)], check=True)
    git(other, "-c", "user.email=o@o", "-c", "user.name=o", "commit", "-q", "--allow-empty",
        "-m", "pushed after approval")
    git(other, "push", "-q", "origin", f"HEAD:{BRANCH}")
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, ready)
    assert refused.value.kind == "head_moved" and w["fake"].marked_ready == []
    w2 = make_world(tmp_path / "second", run_id="run-2")
    b = _auth(w2, "open_pr")
    _run(w2, b)
    marking = _auth(w2, "mark_ready", pr_number=1, final_commit=b["final_commit"])
    w2["fake"].pulls[0]["draft"] = False  # someone marked it ready on GitHub
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w2, marking)
    assert refused.value.kind == "pr_not_draft" and w2["fake"].marked_ready == []
    w3 = make_world(tmp_path / "third", run_id="run-3")
    c = _auth(w3, "open_pr", draft=False)
    _run(w3, c)
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w3, "mark_ready", pr_number=1, final_commit=c["final_commit"])
    assert refused.value.kind == "pr_not_draft"


# Records a targeted objective check that refuted criterion cid on the world's candidate after the
# run (harness.decide.criterion_checks), on a run whose AC4 was left uncovered.
def _refute(w, cid="AC4"):
    import json

    from harness.decide import criterion_checks as cc

    with (w["run_dir"] / cc.RECORD).open("a") as fh:
        fh.write(json.dumps({"criterion": cid, "branch": w["wt"].branch, "round": 1,
                             "candidate_id": "candidate-a", "commit": w["tip"],
                             "result": "failed",
                             "evidence": {"kind": "objective", "result": "failed",
                                          "detail": "no test asserts it"}}) + "\n")


# A failed criterion stops every entry point, whatever is accepted as incomplete: the plan offers
# nothing, the preview and the authorization refuse it, and so does the Approve tab's default
# open_pr request, with nothing recorded, pushed or opened.
def test_a_failed_criterion_is_refused_before_anything_is_recorded(world):
    from tests.support.completeness_world import make_incomplete
    from tests.support.github_world import _publish

    w = world
    make_incomplete(w["run_dir"])
    _refute(w)
    p = stages.plan(w["run_dir"], where=w["where"], client=w["client"], git_base=w["git_base"])
    assert p["failed_criteria"] == ["AC4"]
    assert not any(a["enabled"] for a in p["actions"]), p["actions"]
    for op in ("prepare_commit", "push_branch", "open_pr"):
        with pytest.raises(pub.PublishRefused) as refused:
            stages.check_request(w["run_dir"], _req(w, op, accept_incomplete="AC4"),
                                 where=w["where"], git_base=w["git_base"])
        assert refused.value.kind == "criterion_failed" and "AC4" in str(refused.value)
        with pytest.raises(pub.PublishRefused) as refused:
            _auth(w, op, accept_incomplete="AC4")
        assert refused.value.kind == "criterion_failed"
    assert "authorized" not in _events(w)
    with pytest.raises(pub.PublishRefused) as refused:
        _publish(w, accept_incomplete="AC4")
    assert refused.value.kind == "criterion_failed"
    assert _refs(w).count("refs/heads/") == 1 and w["fake"].pulls == [] and not _writes(w)


# A criterion refuted after an operation was authorized is refused when it is carried out: the
# push, marking ready and the merge each re-read the records (targeted checks included).
def test_a_criterion_refuted_after_approval_stops_each_operation(world, tmp_path):
    from tests.support.completeness_world import make_incomplete

    w = world
    make_incomplete(w["run_dir"])
    a = _auth(w, "push_branch", accept_incomplete="AC4")
    _refute(w)
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "criterion_failed" and _remote(w, f"refs/heads/{BRANCH}") == ""

    w2 = make_world(tmp_path / "second", run_id="run-2")
    make_incomplete(w2["run_dir"])
    opened = _auth(w2, "open_pr", accept_incomplete="AC4")
    _run(w2, opened)
    ready = _auth(w2, "mark_ready", pr_number=1, final_commit=opened["final_commit"])
    merge = _auth(w2, "merge_pr", pr_number=1, final_commit=opened["final_commit"],
                  merge_method="merge")
    _refute(w2)
    for later in (ready, merge):
        with pytest.raises(pub.PublishRefused) as refused:
            _run(w2, later)
        assert refused.value.kind == "criterion_failed"
    assert w2["fake"].pulls[0]["draft"] is True and w2["fake"].merges == []
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w2, "merge_pr", pr_number=1, final_commit=opened["final_commit"],
              merge_method="squash")
    assert refused.value.kind == "criterion_failed"


# Status reads the real state: a pull request closed on GitHub is closed_without_merge, never
# merged.
def test_a_closed_pull_request_is_closed_without_merge(world):
    w = world
    a = _auth(w, "open_pr")
    _run(w, a)
    w["fake"].pulls[0]["state"] = "closed"
    st = stages.status(w["run_dir"].name, client=w["client"])
    assert st["git_state"] == "closed_without_merge" and st["pr"]["merged"] is False
    assert publication_state(stages.read_publication(w["run_dir"].name))["git_state"] \
        == "closed_without_merge"
