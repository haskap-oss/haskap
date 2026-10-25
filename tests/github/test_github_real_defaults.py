# tests/github/test_github_real_defaults.py
# Purpose: Checks the real UI's GitHub configuration as it is when nothing stands in for
#   GitHub: clones from github.com over HTTPS with the token kept out of argv and URL,
#   refuses a base that is not a git URL, names each git failure by its cause, and reports
#   what the credential can do and how that is known.
# Used by: pytest (scripts/run_tests.py collects it).
# The other UI tests replace github_git with a file:// stand-in
#   (tests/support/github_world.py), so these tests use the defaults a real harness ui has
#   and capture what git would be asked to do instead of reaching the network.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.config import load_config
from harness.github import access, clones
from harness.github.client import GitHubError
from harness.github.remote import GITHUB_WEB, git_url
from harness.ui import server

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "ghp_" + "d" * 36          # a dummy


# Returns: a UIState on config/pipeline.yaml with runs and archive in tmp_path and the
#   default GitHub settings.
def _state(tmp_path):
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive"})
    return server.UIState(config, ROOT / "config/pipeline.yaml", tmp_path / "tickets")


# Checks that the real UI's git base is GitHub's web address.
def test_the_real_ui_clones_from_github_itself(tmp_path):
    assert _state(tmp_path).github_git == GITHUB_WEB


# Checks that a clone runs git with GitHub's HTTPS URL, keeps the token out of the
#   arguments, and passes it as an extra header scoped to https://github.com/ in the child's
#   environment.
def test_the_clone_the_real_ui_asks_for_is_githubs_https_url(tmp_path, monkeypatch):
    seen = {}

    # Stand-in for host_git.run: records the arguments and environment and creates the
    #   clone's .git directory.
    # Returns: a successful CompletedProcess.
    def fake_run(cwd, *args, extra_env=None, timeout=600, binary=False):
        seen.update(args=args, env=extra_env or {})
        (Path(args[-1]) / ".git").mkdir(parents=True)    # the clone "succeeded"
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(clones.host_git, "run", fake_run)
    state = _state(tmp_path)
    clones.ensure_clone("Octo/private-repo", "main", token=TOKEN, root=tmp_path / "c",
                        git_base=state.github_git)
    assert "https://github.com/Octo/private-repo.git" in seen["args"]
    assert not any(TOKEN in a for a in seen["args"])
    assert seen["env"]["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"


# Checks that the publish command the UI starts carries no --github-git override.
def test_publish_is_not_pointed_anywhere_but_github(tmp_path):
    state = _state(tmp_path)
    argv: list[str] = []

    # Process stand-in returned by the stubbed spawn: pid 1, always running.
    class _P:
        pid = 1

        # Returns: None (still running).
        def poll(self):
            return None

    state.spawn = lambda a, **kw: argv.extend(a) or _P()
    assert state._start_publisher("run-x", ["--authorization", "0" * 16])["started"]
    assert "--github-git" not in argv and argv[-2:] == ["--", "run-x"]


# Checks that git_url raises ValueError for a base that is not a git URL, and that
#   ensure_clone turns it into a config GitHubError that says the fault is not in the token.
@pytest.mark.parametrize("base", ["", "/", "github.com", "http://github.com"])
def test_a_base_that_is_not_a_git_url_is_refused_not_turned_into_a_path(base, tmp_path):
    with pytest.raises(ValueError, match="not a git base URL"):
        git_url("Octo/repo", base=base)
    with pytest.raises(GitHubError) as err:
        clones.ensure_clone("Octo/repo", "main", token=TOKEN, root=tmp_path, git_base=base)
    assert err.value.kind == "config" and "not in your token" in str(err.value)


# --- Git failures say what failed --------------------------------------------

# Returns: a failed git CompletedProcess (exit 128) with stderr.
def _proc(stderr: str) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], 128, "", stderr)


URL = "https://github.com/Octo/repo.git"


# Checks that clones.explain names not found, refused credentials, SAML SSO, refused access,
#   a missing branch and network failures by their cause, never with the generic advice.
@pytest.mark.parametrize("stderr,kind,says", [
    (("remote: Repository not found.\nfatal: repository "
      "'https://github.com/Octo/repo.git/' not found"), "not_found", "same answer for both"),
    ("fatal: could not read Username for 'https://github.com': terminal prompts disabled",
     "auth", "did not accept the credential"),
    (("remote: Invalid username or password.\nfatal: Authentication failed for "
      "'https://github.com/Octo/repo.git/'"), "auth", "did not accept"),
    (("remote: The 'Octo' organization has enabled or enforced SAML SSO.\n"
      "fatal: unable to access 'https://github.com/Octo/repo.git/': The requested URL "
      "returned error: 403"), "sso", "single sign-on"),
    (("fatal: unable to access 'https://github.com/Octo/repo.git/': The requested URL "
      "returned error: 403"), "permission", "refused git access"),
    (("warning: Could not find remote branch main to clone.\n"
      "fatal: Remote branch main not found in upstream origin"), "empty", "no `main` branch"),
    (("fatal: unable to access 'https://github.com/Octo/repo.git/': Could not resolve "
      "host: github.com"), "network", "could not reach GitHub"),
])
def test_each_git_failure_is_named_by_its_cause(stderr, kind, says):
    err = clones.explain("clone", "Octo/repo", "main", URL, _proc(stderr), TOKEN)
    assert err.kind == kind and says in str(err)
    assert "check that the token can read this repository, and the network" not in str(err)


# Checks that a clone from a local path such as "/Octo/repo.git" (an empty git base) is
#   explained as a configuration fault, not a token problem.
def test_the_real_failure_reads_as_a_harness_fault_not_a_token_problem():
    err = clones.explain("clone", "Octo/repo", "main", "/Octo/repo.git",
                         _proc("fatal: repository '/Octo/repo.git' does not exist"), TOKEN)
    assert err.kind == "config" and "not in your token" in str(err)


# Checks that the token, plain or in a Basic authorization value, is removed from the
#   explained error.
def test_a_token_in_gits_message_never_reaches_the_answer():
    import base64

    basic = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    err = clones.explain("clone", "Octo/repo", "main", URL,
                         _proc(f"fatal: Authorization: basic {basic} {TOKEN} rejected"), TOKEN)
    assert TOKEN not in str(err) and basic not in str(err)


# --- What the credential can do, and how that is known ------------------------

# Returns: the access report's status per capability.
def _statuses(rep):
    return {i["capability"]: i["status"] for i in rep["items"]}


# Checks that a classic token with repo scope verifies identity, visibility and read, infers
#   push and draft pull requests, and notes the delete_repo scope.
def test_a_classic_token_with_repo_scope_infers_push_and_pr_verifies_the_rest():
    rep = access.report(login="octo", scopes=("repo", "delete_repo"), full_name="Octo/p",
                        private=True, role_push=True, cloned=True)
    assert _statuses(rep) == {"identity": "verified", "visibility": "verified",
                              "read / clone": "verified", "push": "inferred",
                              "open a draft pull request": "inferred"}
    assert any("delete_repo" in n for n in rep["notes"])


# Checks that a fine-grained token (no scopes known) leaves push and pull requests unknown.
def test_a_fine_grained_token_leaves_push_and_pr_unknown():
    rep = access.report(login="octo", scopes=None, full_name="Octo/p", private=True,
                        role_push=True, cloned=True)
    assert _statuses(rep)["push"] == "unknown"
    assert _statuses(rep)["open a draft pull request"] == "unknown"


# Checks that public_repo scope infers push for a public repository and reports it missing
#   for a private one.
def test_public_repo_scope_covers_a_public_repository_only():
    pub = access.report(login="o", scopes=("public_repo",), full_name="Octo/p",
                        private=False, role_push=True, cloned=True)
    priv = access.report(login="o", scopes=("public_repo",), full_name="Octo/p",
                         private=True, role_push=True, cloned=True)
    assert _statuses(pub)["push"] == "inferred" and _statuses(priv)["push"] == "missing"


# Checks that repo scope without a push role on the repository reports push as missing.
def test_the_accounts_role_alone_does_not_make_push_possible():
    rep = access.report(login="o", scopes=("repo",), full_name="Octo/p", private=True,
                        role_push=False, cloned=True)
    assert _statuses(rep)["push"] == "missing"


# Checks that selecting a repository through the running UI against the stand-in returns the
#   access report the page shows.
def test_selecting_through_the_ui_returns_the_access_report(ui):
    from tests.support.github_world import FULL, post
    from tests.support.github_world import TOKEN as WORLD_TOKEN

    post(ui, "/api/github/connect", {"token": WORLD_TOKEN})
    status, body = post(ui, "/api/github/select", {"full_name": FULL})
    assert status == 200 and body["ok"] is True, body
    by = {i["capability"]: i for i in body["access"]["items"]}
    assert by["read / clone"]["status"] == "verified"
    assert by["identity"]["status"] == "verified" and by["push"]["status"] == "inferred"
