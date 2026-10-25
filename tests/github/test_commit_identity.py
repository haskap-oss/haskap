# tests/github/test_commit_identity.py
# Purpose: Checks the commit identity and the published text of every Git operation on real git metadata: the connected GitHub account as author and committer (public email or noreply address), refusals without an account or with another one, GitHub's confirmation of the author, no co-author trailer, pull request text without Haskap branding, and the person's edits published as they are.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The published-run world (tests/support/github_world.py): a bare repository stands in for GitHub's
# git side and FakeGitHub for its API, including GET /user, GET /user/emails and the commit's
# author link (GET .../commits/{sha}). Every commit is read back with `git cat-file commit` from
# the commit store or the bare repository. The browser test opens the real Approve tab;
# HASKAP_TEST_SHOTS names a directory for its screenshots (desktop 1440x900, phone 390x844).

from __future__ import annotations

import json

import pytest

from harness.github import drafts, stages
from harness.github import identity as git_identity
from harness.github import publish as pub
from harness.github.client import GitHubError, Viewer
from harness.github.record import read_publication
from tests.support.github_world import (
    FULL,
    TOKEN,
    _authorize,
    _execute,
    approve_body,
    get,
    git,
    git_cmd,
    make_world,
    post,
    viewer_of,
)

NOREPLY = "Octo <4242+octo@users.noreply.github.com>"
PUBLIC = "Octo <octo@example.com>"
BRANCH = "haskap/run-1"


# Returns: the commit sha in repo as `git cat-file commit` shows it: {"author", "committer"
#   (each "Name <email>", without the time), "message" (without its final newline),
#   "parents", "raw"}.
def _cat(repo, sha) -> dict:
    raw = git(repo, "cat-file", "commit", sha)
    head, _, message = raw.partition("\n\n")
    lines = head.splitlines()
    who = lambda kind: next(" ".join(x.split(" ")[1:-2]) for x in lines
                            if x.startswith(kind + " "))
    return {"author": who("author"), "committer": who("committer"), "message": message,
            "parents": [x.split()[1] for x in lines if x.startswith("parent ")], "raw": raw}


# Asserts that commit sha in repo is by `author` as both author and committer and carries no
# co-author trailer. Returns: the commit (_cat).
def _by(repo, sha, author) -> dict:
    c = _cat(repo, sha)
    assert c["author"] == author and c["committer"] == author, c["raw"]
    assert "co-authored-by" not in c["raw"].lower(), c["raw"]
    return c


# Returns: an authorization body for op on the world's candidate, overridden by kw.
def _body(w, op, **kw) -> dict:
    tree = git(w["copy"], "rev-parse", f"{w['tip']}^{{tree}}")
    body = {"operation": op, "confirm": True, "repo": FULL, "base": "main",
            "head_branch": BRANCH, "branch_mode": "new", "candidate_commit": w["tip"],
            "candidate_tree": tree, "commit_message": "fix: total() adds one",
            "pr_title": "Fix total()", "pr_body": "## Summary\n\nFixes total().", "draft": True}
    body.update(kw)
    return body


# Records op as an authorization of the world's run with viewer (the stand-in's account by
# default). Returns: the authorization.
def _auth(w, op, viewer="fake", **kw) -> dict:
    return stages.authorize(w["run_dir"], _body(w, op, **kw), where=w["where"],
                            git_base=w["git_base"],
                            viewer=viewer_of(w["fake"]) if viewer == "fake" else viewer)


# Returns: the run's publication records of event ev.
def _events(w, ev) -> list[dict]:
    return [r for r in read_publication(w["run_dir"].name) if r.get("event") == ev]


# Prepare commit: the commit in Haskap's commit store is by the connected account, as author and
#   committer, with its GitHub noreply address (no public email); no git config is written, no
#   trailer added; the Approve tab's status names the author from the commit itself and claims no
#   confirmation (nothing was pushed).
def test_prepare_commit_is_by_the_connected_account_with_its_noreply_address(world):
    w = world
    a = _auth(w, "prepare_commit", head_branch="")
    assert a["commit_author"] == NOREPLY and a["identity"]["source"] == "noreply"
    assert git_identity.words(a["identity"]) == NOREPLY + " (GitHub noreply address)"
    stages.execute(w["run_dir"], a["auth_id"], where=w["where"], token=None, client=w["client"],
                   git_base=w["git_base"])
    store = stages.commit_store(w["run_dir"].name)
    c = _by(store, a["final_commit"], NOREPLY)
    assert c["message"] == "fix: total() adds one" and c["parents"] == [w["base_sha"]]
    assert git(store, "config", "--get-regexp", "^user\\.", check=False) == ""
    assert git(w["copy"], "config", "--get", "user.email") == "t@t", "the working copy's own"
    fc = stages.status(w["run_dir"].name)["final_commit"]
    assert fc["author"] == fc["committer"] == NOREPLY
    assert fc["email_source"] == "noreply" and fc["confirmed_as"] == ""
    assert _events(w, "commit_prepared")[0]["author"] == NOREPLY


# Commit and push with an account whose profile shows a public email that GitHub lists as
#   verified and public (read through the real client: GET /user, then GET /user/emails): the
#   pushed commit in the bare repository is by that email, and GitHub's link of the commit to
#   the account is recorded, so the status says confirmed.
def test_commit_and_push_uses_the_public_email_and_github_confirms_it(world):
    w = world
    w["fake"].public_email = "octo@example.com"
    w["fake"].emails = [{"email": "octo@example.com", "verified": True, "primary": True,
                         "visibility": "public"}]
    viewer = w["client"].viewer()
    assert viewer.email == "octo@example.com" and viewer.email_verified is True
    a = _auth(w, "push_branch", viewer=viewer)
    assert a["identity"]["source"] == "public" and a["commit_author"] == PUBLIC
    _execute(w, a)
    head = git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}")
    assert head == a["final_commit"]
    _by(w["bare"], head, PUBLIC)
    [ok] = _events(w, "author_confirmed")
    assert ok["login"] == "octo" and ok["final_commit"] == head
    fc = stages.status(w["run_dir"].name)["final_commit"]
    assert fc["author"] == PUBLIC and fc["email_source"] == "public" and fc["confirmed_as"] == "octo"


# A public email GitHub lists as private or unverified, or does not list, is not used: the
# commit is by the noreply address. A public email whose list GitHub does not show (a token
# without that permission) is used: GitHub shows only a verified email as public.
@pytest.mark.parametrize("rows,source", [
    ([{"email": "octo@example.com", "verified": True, "primary": True, "visibility": "private"}],
     "noreply"),
    ([{"email": "octo@example.com", "verified": False, "primary": False, "visibility": None}],
     "noreply"),
    ([{"email": "other@example.com", "verified": True, "primary": True, "visibility": "public"}],
     "noreply"),
    (None, "public"),
])
def test_the_email_follows_the_account_privacy(world, rows, source):
    w = world
    w["fake"].public_email, w["fake"].emails = "octo@example.com", rows
    who = git_identity.resolve(w["client"].viewer())
    assert who["source"] == source
    assert git_identity.author_of(who) == (PUBLIC if source == "public" else NOREPLY)


# Draft pull request, then Mark ready: the pull request's head commit is by the account, its
# description is the approved text exactly (no footer added), and marking ready makes no commit.
# A ready-for-review pull request in a second world: the same author.
def test_draft_and_ready_pull_requests_carry_the_accounts_commit(world, tmp_path):
    w = world
    a = _auth(w, "open_pr")
    _execute(w, a)
    [pr] = w["fake"].pulls
    assert pr["draft"] and pr["body"] == "## Summary\n\nFixes total()." and pr["title"] == "Fix total()"
    head = git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}")
    assert pr["head"]["sha"] == head == a["final_commit"]
    _by(w["bare"], head, NOREPLY)
    ready = stages.authorize(w["run_dir"], {"operation": "mark_ready", "confirm": True,
                                            "repo": FULL, "pr_number": pr["number"],
                                            "final_commit": head},
                             where=w["where"], git_base=w["git_base"])
    _execute(w, ready)
    assert w["fake"].marked_ready == [pr["number"]]
    assert git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}") == head

    w2 = make_world(tmp_path / "second", run_id="run-2")
    a2 = stages.authorize(w2["run_dir"], _body(w2, "open_pr", head_branch="haskap/run-2",
                                               draft=False),
                          where=w2["where"], git_base=w2["git_base"], viewer=viewer_of(w2["fake"]))
    _execute(w2, a2)
    [pr2] = w2["fake"].pulls
    assert pr2["draft"] is False
    _by(w2["bare"], pr2["head"]["sha"], NOREPLY)


# A direct commit to the default branch: the commit on main is by the account.
def test_a_direct_commit_is_by_the_account(world):
    w = world
    a = _auth(w, "direct_commit", head_branch="main", confirm_direct=True,
              acknowledge_unknown_protection=True)
    _execute(w, a)
    head = git(w["bare"], "rev-parse", "refs/heads/main")
    assert head == a["final_commit"]
    _by(w["bare"], head, NOREPLY)


# A revised candidate (push_revision): the revised commit, on top of the published head, is by
# the account too, with no trailer.
def test_a_revised_candidate_is_pushed_as_the_account(world):
    from tests.github.test_approval_state_machine import _named, _revision_run

    w = world
    first = _authorize(w)
    _execute(w, first)
    published = git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}")
    stages.request_changes(w["run_dir"], _named(w, feedback="Document total().",
                                                request_id="rc-id"), where=w["where"])
    r2, tip2 = _revision_run(w)
    stages.note_revision(w["run_dir"].name, revision_run_id="run-2")
    body = {"operation": "push_revision", "confirm": True, "repo": FULL, "base": "main",
            "head_branch": BRANCH, "expected_remote_head": published, "candidate_commit": tip2,
            "candidate_tree": git(w["copy"], "rev-parse", f"{tip2}^{{tree}}"),
            "commit_message": "docs: say what total() returns", "pr_title": "", "pr_body": ""}
    a = stages.authorize(r2, body, where=w["where"], git_base=w["git_base"],
                         viewer=viewer_of(w["fake"]))
    assert a["commit_author"] == NOREPLY
    stages.execute(r2, a["auth_id"], where=w["where"], token=TOKEN, client=w["client"],
                   git_base=w["git_base"])
    head = git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}")
    assert head == a["final_commit"]
    c = _by(w["bare"], head, NOREPLY)
    assert c["parents"] == [published]
    assert any(r.get("event") == "author_confirmed" for r in read_publication("run-2"))


# A publication that stopped after its push (GitHub did not open the pull request) is carried out
# again: the same commit, by the same author, is reused (not made or pushed again) and the pull
# request opened on it.
def test_a_restarted_publication_reuses_the_commit_and_its_author(world):
    w = world
    a = _auth(w, "open_pr")
    w["fake"].fail_next("POST", "/pulls", status=502, body={"message": "Bad gateway"})
    with pytest.raises(GitHubError):
        _execute(w, a)
    head = git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}")
    assert head == a["final_commit"] and w["fake"].pulls == []
    _execute(w, a)
    [pr] = w["fake"].pulls
    assert pr["head"]["sha"] == head == git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}")
    _by(w["bare"], head, NOREPLY)
    assert len(_events(w, "commit_prepared")) == 1
    assert git(w["bare"], "rev-list", "--count", f"{w['base_sha']}..{head}") == "1"


# No account, or an account with neither a public email nor an id: nothing that makes a commit is
# authorized (kind no_identity, with the fix: connect GitHub), and nothing is recorded. Through
# the UI without GitHub connected, the preview answers the same refusal.
def test_no_identity_is_refused_with_the_fix(world, ui):
    w = world
    for viewer in (None, Viewer(login="ghost", name="", scopes=None, id=0)):
        with pytest.raises(pub.PublishRefused) as refused:
            _auth(w, "prepare_commit", viewer=viewer, head_branch="")
        assert refused.value.kind == "no_identity"
        assert "connect GitHub" in refused.value.recovery
    assert read_publication(w["run_dir"].name) == []

    _s, pv = post(ui, "/api/run/run-1/git/preview",
                  approve_body(ui, "run-1", ui["world"]["tip"], op="prepare_commit"))
    assert pv["ok"] is False and pv["problems"][0]["kind"] == "no_identity", pv
    assert "no GitHub account is connected" in pv["problems"][0]["error"]


# Another account between approval and execution: the publication is refused as changed before
# anything is pushed (and the next step is a new approval); an approval naming an author that
# is not the connected account's is refused; a commit prepared as one account is not pushed as
# another, and preparing again makes a new commit by the connected account.
def test_another_account_at_execution_is_refused_as_changed(world):
    w = world
    a = _auth(w, "push_branch")
    w["fake"].login, w["fake"].user_id, w["fake"].name = "mona", 7, "Mona"
    with pytest.raises(pub.PublishRefused) as refused:
        _execute(w, a)
    assert refused.value.kind == "identity_changed"
    assert git(w["bare"], "branch", "--list", "haskap/*") == ""
    assert _events(w, "failed")[-1]["kind"] == "identity_changed"
    from harness.github.record import NEXT_STEP

    assert NEXT_STEP["identity_changed"] == "approve_again"
    with pytest.raises(pub.PublishRefused) as named:
        _auth(w, "push_branch", head_branch="haskap/other", commit_author=NOREPLY)
    assert named.value.kind == "identity_changed"


# A commit prepared as one account, pushed after another is connected: refused, never pushed
# under the other name; Prepare commit again makes a new commit by the connected account.
def test_a_prepared_commit_is_not_pushed_as_another_account(world):
    w = world
    a = _auth(w, "prepare_commit", head_branch="")
    stages.execute(w["run_dir"], a["auth_id"], where=w["where"], token=None, client=w["client"],
                   git_base=w["git_base"])
    w["fake"].login, w["fake"].user_id, w["fake"].name = "mona", 7, "Mona"
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(w, "open_pr", final_commit=a["final_commit"])
    assert refused.value.kind == "identity_changed" and "Prepare commit" in refused.value.recovery
    again = _auth(w, "prepare_commit", head_branch="", final_commit=a["final_commit"])
    assert again["final_commit"] != a["final_commit"] and not again["bound_final"]
    stages.execute(w["run_dir"], again["auth_id"], where=w["where"], token=None, client=w["client"],
                   git_base=w["git_base"])
    _by(stages.commit_store(w["run_dir"].name), again["final_commit"],
        "Mona <7+mona@users.noreply.github.com>")


# Returns: the facts the world's candidate is drafted from (drafts.facts_of).
def _facts(w) -> dict:
    c = pub.gated_candidate(w["run_dir"], w["where"])
    return drafts.facts_of(c, pub.candidate_diff(c))


# The words a pull request description must not hold when the change is not about Haskap.
BRANDING = ("haskap", "run-1", "sandbox", "gate rules", "generated", "co-authored",
            "a model's judgement", "candidate `")


# The records' own text: Summary, Changes and Verification in neutral words (the tests passed,
# with no command recorded here), no Limitations when there are none, and nothing after them:
# no run, candidate, tree or digest footer, no Haskap, no review descriptions.
def test_the_standard_text_has_no_branding(world):
    f = _facts(world)
    checks = drafts._passed_checks([
        {"check": "required_check:tests", "passed": True,
         "detail": "tests: passed \u2014 the candidate's suite ran and passed"},
        {"check": "denylist_paths", "passed": True, "detail": "ok"},
        {"check": "max_diff_lines", "passed": True, "detail": "ok"}])
    f = {**f, "checks": checks, "tests_passed": True}
    d = drafts.fallback(f)
    body = d["pr_body"]
    assert [x for x in body.splitlines() if x.startswith("## ")] == [
        "## Summary", "## Changes", "## Verification"]
    assert "- " + drafts.NO_COMMAND in body
    assert body.rstrip().splitlines()[-1].startswith("- "), body
    for word in BRANDING:
        assert word not in body.lower() and word not in d["commit_message"].lower(), word


# A model's answer that credits a tool, links to Haskap, thanks it, describes the agents or adds a
# co-author trailer has those lines removed (listed as branding); its other words are kept.
def test_a_model_draft_loses_its_branding(world):
    f = _facts(world)
    g = drafts.ground({
        "commit_subject": "fix: stop total() adding one",
        "commit_body": "total() returned one too many.\nCo-authored-by: Claude <noreply@anthropic.com>",
        "pr_title": "Fix total()",
        "overview": "total() returned one too many. Generated with Haskap. "
                    "Thanks to the AI agents for the help.",
        "changes": ["`src/app.py`: total() returns the plain sum",
                    "Drafted by an AI coding agent, see https://haskap.example/run"],
    }, f)
    d = g["draft"]
    assert d is not None, g
    assert d["commit_message"] == "fix: stop total() adding one\n\ntotal() returned one too many"
    body = d["pr_body"]
    assert "total() returned one too many." in body and "`src/app.py`: total() returns" in body
    for word in BRANDING + ("thanks", "https://", "ai coding agent"):
        assert word not in body.lower() and word not in d["commit_message"].lower(), word
    gone = [s for s in g["stripped"] if s["why"] == "branding"]
    assert any("Co-authored-by" in s["text"] for s in gone)
    assert any("Generated with Haskap" in s["text"] for s in gone)


# A change about Haskap keeps its truthful mentions of Haskap; a credit line is still removed.
def test_a_change_about_haskap_keeps_its_truthful_mentions(world):
    f = _facts(world)
    f = {**f, "ticket": {**f["ticket"], "title": "Add a Projects section to the Haskap sidebar"}}
    assert drafts.about_haskap(f)
    d = drafts.ground({
        "commit_subject": "feat: add a projects section to the sidebar",
        "commit_body": "", "pr_title": "Projects in the Haskap sidebar",
        "overview": "Adds a Projects section to the Haskap sidebar. Generated by Haskap.",
        "changes": ["`src/app.py`: Haskap groups conversations by project"]}, f)["draft"]
    assert d["pr_title"] == "Projects in the Haskap sidebar"
    assert "Adds a Projects section to the Haskap sidebar." in d["pr_body"]
    assert "Haskap groups conversations by project" in d["pr_body"]
    assert "Generated by Haskap" not in d["pr_body"]


# The person's edits win: a saved edit survives reading again and a regeneration without force;
# it is what the approval binds and what GitHub receives, also after a failed first attempt is
# carried out again. An unedited draft made from other facts (with a footer) is made again
# from the records without it.
def test_the_persons_edits_are_what_is_published(world):
    w = world
    f = _facts(w)
    d = drafts.get(w["run_dir"], f)
    cid = d["candidate_id"]
    # An unedited draft made from other facts, with a footer, is made again without it.
    path = drafts.record_dir("run-1") / drafts.DRAFTS
    doc = json.loads(path.read_text())
    doc["drafts"][cid]["facts_sha256"] = "0" * 64
    doc["drafts"][cid]["pr_body"] += "\nHaskap run `run-1`, candidate `abc`."
    path.write_text(json.dumps(doc))
    assert "Haskap run" not in drafts.get(w["run_dir"], f)["pr_body"]

    mine = {"commit_message": "fix: keep total() exact",
            "pr_title": "Keep total() exact", "pr_body": "## Summary\n\nMy own words."}
    saved = drafts.save("run-1", cid, **mine)
    again = drafts.get(w["run_dir"], f)
    assert {k: again[k] for k in mine} == mine and not again.get("stale")
    with pytest.raises(drafts.DraftLocked):
        drafts.regenerate(w["run_dir"], f)
    a = _auth(w, "open_pr", **mine, approved_text_sha256=saved["text_sha256"],
              edited_by_user=True)
    with pytest.raises(pub.PublishRefused):
        _auth(w, "open_pr", **{**mine, "pr_body": "other"},
              approved_text_sha256=saved["text_sha256"])
    w["fake"].fail_next("POST", "/pulls", status=502, body={"message": "Bad gateway"})
    with pytest.raises(GitHubError):
        _execute(w, a)
    _execute(w, a)
    [pr] = w["fake"].pulls
    assert pr["title"] == mine["pr_title"] and pr["body"] == mine["pr_body"]
    c = _by(w["bare"], pr["head"]["sha"], NOREPLY)
    assert c["message"] == mine["commit_message"]
    assert {k: drafts.peek("run-1", cid)[k] for k in mine} == mine


# The Approve tab names the commit author before approval (Technical details), with where the email
# is from, on a desktop and a phone; after Commit and push, the published facts show the author the commit
# holds and that GitHub confirmed it.
@pytest.mark.browser
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_approve_tab_shows_the_commit_author(ui, tmp_path, size):
    from tests.support.browser import CHROME
    from tests.ui.test_request_changes_ui import _open, _shot

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    page = _open(ui, tmp_path, size)
    try:
        # In Final approval's Technical details, opened.
        line = page.js("""await until(() => document.querySelector('[data-part=approve-decision] [data-part=approve-identity]'), 30000);
          document.querySelector('[data-part=approve-decision] [data-part=technical-details]').open = true;
          return document.querySelector('[data-part=approve-identity]').textContent""")
        assert line == NOREPLY + " (GitHub noreply address)", line
        _shot(page, "commit-author", size, "[data-part=approve-identity]")
    finally:
        page.quit()
    plan = get(ui, "/api/run/run-1/git")
    body = approve_body(ui, "run-1", ui["world"]["tip"], op="push_branch",
                        head_branch=plan["suggested_branch"])
    answer, code = git_cmd(ui, "run-1", body)
    assert code == 0, answer
    page = _open(ui, tmp_path / "after", size, ready="""await until(() =>
        document.querySelector('[data-part=pub-author]'), 30000); return 1""")
    try:
        said = page.js("return document.querySelector('[data-part=pub-author] .v').innerText")
        assert said.startswith(NOREPLY + " (GitHub noreply address)"), said
        assert "confirmed by GitHub as @octo" in said, said
        _shot(page, "published-author", size, "[data-part=pub-author]")
    finally:
        page.quit()


# --------------------------------------------------------------------------
# The empty base commit of a repository with no commits
# --------------------------------------------------------------------------

OCTO = {"name": "Octo", "email": "4242+octo@users.noreply.github.com"}


# Returns: a new git repository with no commits at path (no git user configured unless user).
def _unborn(path, user=None):
    path.mkdir(parents=True)
    git(path.parent, "init", "-q", str(path))
    for k, v in (user or {}).items():
        git(path, "config", f"user.{k}", v)
    return path


# A new empty base: the empty tree, no parent, the neutral message "Initial commit" and the
# connected account (as the UI names it to the run) as author and committer; the same commit in
# every copy, and the one empty_base_sha() names; recognised as the empty base; no git config
# written; the original left empty.
def test_a_new_empty_base_is_by_the_account_with_a_neutral_message(tmp_path):
    from harness import cli
    from harness.runtime import repo_copy

    origin = _unborn(tmp_path / "origin")
    who = cli._empty_base_identity(origin, {}, NOREPLY)
    assert who == OCTO
    first = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-1",
                              base_identity=who)
    assert first.empty_base and first.base_identity == OCTO
    c = _by(first.path, first.base_sha, NOREPLY)
    assert c["message"] == "Initial commit" and c["parents"] == []
    assert "haskap" not in c["raw"].lower()
    assert git(first.path, "rev-parse", f"{first.base_sha}^{{tree}}") == repo_copy.EMPTY_TREE
    assert pub.is_empty_base(first.path, first.base_sha)
    assert repo_copy.empty_base_sha(OCTO) == first.base_sha
    for repo in (origin, first.path):
        assert git(repo, "config", "--get-regexp", "^user\\.", check=False) == ""
    assert git(origin, "rev-parse", "--verify", "--quiet", "HEAD", check=False) == ""
    repo_copy.release(first.path)
    again = repo_copy.prepare(origin=origin, copy_root=tmp_path / "other", run_id="run-2",
                              base_identity=who)
    assert again.base_sha == first.base_sha


# Without an account the run still starts: its base is by repo_copy.LOCAL_AUTHOR, never by the
# git user the repository's own config or the person's global config (HOME) names, and nothing
# is written to either.
def test_git_config_never_names_the_empty_base_author(tmp_path, monkeypatch):
    from harness import cli
    from harness.runtime import repo_copy

    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[user]\n\tname = Global Gail\n\temail = gail@example.org\n")
    monkeypatch.setenv("HOME", str(home))
    mine = _unborn(tmp_path / "mine", {"name": "Ada Local", "email": "ada@example.org"})
    assert cli._empty_base_identity(mine, {}, "") is None
    copy = repo_copy.prepare(origin=mine, copy_root=tmp_path / "c1", run_id="run-1",
                             base_identity=None)
    c = _by(copy.path, copy.base_sha, "Local working copy <>")
    assert c["message"] == "Initial commit" and pub.is_empty_base(copy.path, copy.base_sha)
    assert copy.base_identity is None
    assert repo_copy.empty_base_sha(repo_copy.LOCAL_AUTHOR) == copy.base_sha
    assert git(mine, "config", "--get", "user.name") == "Ada Local"
    assert (home / ".gitconfig").read_text().count("Global Gail") == 1
    assert not hasattr(repo_copy, "local_identity")


# A resumed run makes its recorded empty base again in a new copy, by the author it recorded,
# or by LOCAL_AUTHOR when it recorded none.
@pytest.mark.parametrize("who", [OCTO, None])
def test_a_resume_makes_the_same_empty_base_again(tmp_path, who):
    from harness.runtime import newer_base, repo_copy, workcopy_state

    origin = _unborn(tmp_path / "origin")
    first = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-1",
                              base_identity=who)
    run_dir = tmp_path / "runs" / "run-1"
    run_dir.mkdir(parents=True)
    workcopy_state.record_copy(run_dir, path=first.path, origin=origin, base_sha=first.base_sha,
                               empty_base=True, base_identity=first.base_identity)
    repo_copy.release(first.path)
    kept = newer_base.base_to_keep(run_dir)
    assert kept == {"base": first.base_sha, "empty_base": True,
                    **({"base_identity": OCTO} if who else {})}
    again = repo_copy.prepare(origin=origin, copy_root=tmp_path / "fresh", run_id="run-2", **kept)
    assert again.base_sha == first.base_sha and again.base_identity == who


# A run that started without the account (its base by LOCAL_AUTHOR) publishing into the empty
# repository: the repository's first commit is the empty base made anew by the connected
# account (author and committer, "Initial commit", no files, no parent), the change on top of
# it by the same account; the run's own base never reaches GitHub.
def test_a_run_started_without_the_account_publishes_the_first_commit_by_the_account(tmp_path):
    from harness.runtime import repo_copy

    w = make_world(tmp_path, empty=True, base_by="local")
    assert _cat(w["copy"], w["base_sha"])["author"] == "Local working copy <>"
    a = _auth(w, "open_pr", first_base_commit=True)
    assert a["final_parent"] == repo_copy.empty_base_sha(OCTO) != w["base_sha"]
    assert a["final_parent"][:12] in a["sentence"]
    _execute(w, a)
    main = git(w["bare"], "rev-parse", "refs/heads/main")
    assert main == a["final_parent"]
    c = _by(w["bare"], main, NOREPLY)
    assert c["message"] == "Initial commit" and c["parents"] == []
    assert git(w["bare"], "rev-parse", "main^{tree}") == repo_copy.EMPTY_TREE
    head = git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}")
    assert head == a["final_commit"] and _by(w["bare"], head, NOREPLY)["parents"] == [main]
    assert _status(w["bare"], "cat-file", "-e", w["base_sha"]) != 0, "the run's base is not on GitHub"
    assert [r["sha"] for r in _events(w, "base_created")] == [main]


# Returns: the exit status of git args in repo.
def _status(repo, *args) -> int:
    import subprocess

    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          check=False).returncode


# The first commit is always by the account that publishes: a base by the stand-in's account,
# approved as another account, publishes that account's own first commit; an approval followed
# by a switch of account is refused before anything is made or pushed.
def test_the_first_commit_is_by_the_publishing_account(tmp_path):
    from harness.runtime import repo_copy

    w = make_world(tmp_path, empty=True)
    mona = Viewer(login="mona", name="Mona", scopes=("repo",), id=7)
    a = stages.authorize(w["run_dir"], _body(w, "open_pr", first_base_commit=True),
                         where=w["where"], git_base=w["git_base"], viewer=mona)
    mona_first = repo_copy.empty_base_sha({"name": "Mona",
                                           "email": "7+mona@users.noreply.github.com"})
    assert a["final_parent"] == mona_first and a["commit_author"] == "Mona <7+mona@users.noreply.github.com>"
    with pytest.raises(pub.PublishRefused) as refused:
        _execute(w, a)
    assert refused.value.kind == "identity_changed"
    assert git(w["bare"], "for-each-ref", "refs/heads") == ""
    assert stages.stored_commit(w["run_dir"].name, a["final_commit"]) == {}
    mine = _auth(w, "open_pr", first_base_commit=True)
    assert mine["final_parent"] == w["base_sha"]
    _execute(w, mine)
    main = git(w["bare"], "rev-parse", "refs/heads/main")
    assert main == w["base_sha"] and _by(w["bare"], main, NOREPLY)["message"] == "Initial commit"
    head = git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}")
    assert _by(w["bare"], head, NOREPLY)["parents"] == [main]


# A repository whose default branch already holds a first commit an earlier version made (its
# old "Empty base" message, by "Haskap AI"), as a person's repository may: it is an ordinary
# base, not an empty one. The change is pushed on top of it as a fast-forward, by the account;
# the historical commit is byte for byte unchanged and is not pushed again.
def test_a_historical_first_commit_on_github_is_an_ordinary_base(tmp_path):
    old = {"name": "Haskap AI", "email": "harness@localhost",
           "message": "Empty base\n\nMade by Haskap AI in its working copy: the repository had "
                      "no commits, and a change needs a commit to be diffed against."}
    w = make_world(tmp_path, root=old)
    raw = _cat(w["bare"], w["base_sha"])["raw"]
    assert not pub.is_empty_base(w["copy"], w["base_sha"])
    p = stages.plan(w["run_dir"], where=w["where"], client=w["client"], git_base=w["git_base"])
    assert p["base"]["fresh"] is True and p["first_base_commit"]["needed"] is False, p["base"]
    a = _auth(w, "open_pr")
    assert a["final_parent"] == w["base_sha"] and not a["empty_base"]
    _execute(w, a)
    assert git(w["bare"], "rev-parse", "refs/heads/main") == w["base_sha"]
    assert _cat(w["bare"], w["base_sha"])["raw"] == raw
    head = git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}")
    assert _by(w["bare"], head, NOREPLY)["parents"] == [w["base_sha"]]
    assert _events(w, "base_created") == [] and len(w["fake"].pulls) == 1
