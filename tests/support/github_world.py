# tests/support/github_world.py
# Purpose: The stand-in GitHub and the published-run world the GitHub, publish and UI tests share.
# Used by: tests/conftest.py (registers the world and ui fixtures), tests/support/standin.py,
#   tests/support/workcopy_world.py, tests/github/test_github_publish.py,
#   tests/github/test_git_stages.py, tests/github/test_git_stages_ui.py,
#   tests/github/test_github_ui.py, scripts/demo_walkthrough.py (authorize_draft_pr) and 67
#   other test modules.
# A bare repository stands in for GitHub's git side; FakeGitHub answers the REST calls from that
# repository's actual refs. `world` is a finished run whose candidate is awaiting approval, made
# the way a build makes one; `ui` serves the real UI over it, signed in.

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.config import load_config
from harness.github import publish as pub
from harness.github.client import GitHubClient
from harness.github.clones import ensure_clone
from harness.record import events
from harness.runtime.git_ops import commit_all, create_worktree
from harness.ui import server
from tests.support import audit_fixture as af
from tests.support import signin
from tests.support.probes import capture_diff

FULL = "acme/widgets"
TOKEN = "ghp_" + "T" * 36


# Runs git in `cwd` and returns its stripped stdout.
# Errors: subprocess.CalledProcessError when check is true and git fails.
def git(cwd, *args, check=True):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=check).stdout.strip()


# Sets a local commit identity in `repo` (a fresh machine has no ~/.gitconfig).
def _ident(repo):
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")


# --------------------------------------------------------------------------
# A stand-in GitHub
# --------------------------------------------------------------------------

# Answers GitHub's `compare/{base}...{head}` from a bare repository.
# Returns: (body, status): 404 when either ref is unknown; status identical, ahead (head
#   descends from base, by ahead_by commits), behind or diverged with the commit counts.
def compare_in(bare: Path, spec: str) -> tuple[dict, int]:
    from urllib.parse import unquote

    base, head = (unquote(x) for x in spec.split("..."))

    # The commit a ref names in the bare repository, or "".
    def rev(ref):
        return subprocess.run(["git", "-C", str(bare), "rev-parse", "--verify", "--quiet",
                               ref + "^{commit}"], capture_output=True, text=True,
                              check=False).stdout.strip()

    # Whether commit `a` is an ancestor of commit `b`.
    def anc(a, b):
        return subprocess.run(["git", "-C", str(bare), "merge-base", "--is-ancestor", a, b],
                              capture_output=True, check=False).returncode == 0

    a, b = rev(base), rev(head)
    if not a or not b:
        return {"message": "Not Found"}, 404
    if a == b:
        return {"status": "identical", "ahead_by": 0, "behind_by": 0}, 200
    count = lambda x, y: int(subprocess.run(
        ["git", "-C", str(bare), "rev-list", "--count", f"{x}..{y}"], capture_output=True,
        text=True, check=False).stdout.strip() or 0)
    if anc(a, b):
        return {"status": "ahead", "ahead_by": count(a, b), "behind_by": 0}, 200
    if anc(b, a):
        return {"status": "behind", "ahead_by": 0, "behind_by": count(b, a)}, 200
    return {"status": "diverged", "ahead_by": count(a, b), "behind_by": count(b, a)}, 200

# A GitHub REST transport whose answers are read from the bare repository's real state.
# State: login, can_push, drafts (whether draft pull requests are accepted), the accepted token
#   (None accepts any non-empty one), the pull requests made and every call (method, path).
#   For the staged Git operations also: default_branch; merge_methods (the repository's
#   allow_merge_commit, allow_squash_merge, allow_rebase_merge); protection (branch -> its
#   classic protection: required_checks, required_reviews, strict); rulesets (branch -> rule
#   dicts); upgrade (protection and rulesets answer 403 "Upgrade to GitHub Pro", as for a free
#   private repository); check_runs and statuses (commit -> list); reviews (number -> list);
#   review_threads (number -> GraphQL reviewThreads nodes; graphql_forbidden refuses them);
#   mergeable_unknown (how many pull request reads answer mergeable null first); admin_bypass
#   (merging a blocked pull request succeeds, as it does for an administrator on GitHub when
#   administrators are not included); faults (fail_next()); merges (each merge done);
#   graphql_forbidden and marked_ready (GraphQL markPullRequestReadyForReview). The account:
#   name and user_id (GET /user), public_email (its profile's public email, None for none) and
#   emails (GET /user/emails rows; None answers 404, as for a token without that permission).
#   GET .../commits/{sha} links the commit's author email to login, as GitHub does, when it is
#   the account's noreply address, its public email or one of its verified emails.
# Called as GitHubClient's transport: (method, url, headers, body) -> (status, headers, bytes).
class FakeGitHub:
    # Stores the repository and the account's settings; no pull requests or calls yet.
    def __init__(self, bare: Path, *, login="octo", can_push=True, drafts=True, token=TOKEN,
                 default_branch="main"):
        # token=None accepts any non-empty token (the demo: "connect with any token").
        self.bare, self.login, self.can_push, self.drafts = bare, login, can_push, drafts
        self.token = token
        self.default_branch = default_branch
        self.pulls: list[dict] = []
        self.calls: list[tuple[str, str]] = []
        self.merge_methods = {"merge": True, "squash": True, "rebase": True}
        self.protection: dict[str, dict] = {}
        self.rulesets: dict[str, list] = {}
        self.upgrade = False
        self.check_runs: dict[str, list] = {}
        self.statuses: dict[str, list] = {}
        self.reviews: dict[int, list] = {}
        # Review threads by pull request number, as GraphQL reviewThreads nodes: {"id",
        # "isResolved", "isOutdated", "path", "line", "originalLine", "comments": {"nodes":
        # [{"databaseId", "url", "body", "createdAt", "author": {"login"}}]}}.
        self.review_threads: dict[int, list] = {}
        self.mergeable_unknown = 0
        self.admin_bypass = False
        self.faults: list[dict] = []
        self.merges: list[dict] = []
        # GraphQL: markPullRequestReadyForReview answers FORBIDDEN when set; each pull request
        # marked ready is listed.
        self.graphql_forbidden = False
        self.marked_ready: list[int] = []
        self.name, self.user_id = "Octo", 4242
        self.public_email: str | None = None
        self.emails: list[dict] | None = None

    # Makes the next `times` calls whose method is method and whose path contains `contains`
    # answer status with body (and headers), or raise a network GitHubError when network is
    # true. apply=True performs the call first and then answers so: the request reached GitHub
    # and its answer was lost.
    def fail_next(self, method, contains, *, status=500, body=None, headers=None, times=1,
                  network=False, apply=False):
        self.faults.append({"method": method, "contains": contains, "status": status,
                            "body": body or {"message": "Server Error"}, "headers": headers or {},
                            "times": times, "network": network, "apply": apply})

    # Refuses every push that updates `branch` in the bare repository, the way a server-side
    # rule refuses it (receive.hideRefs: git answers "deny updating a hidden ref").
    def refuse_pushes_to(self, branch):
        subprocess.run(["git", "-C", str(self.bare), "config", "--add", "receive.hideRefs",
                        f"refs/heads/{branch}"], check=True)

    # The commit a ref names in the bare repository, or "".
    def _sha(self, ref: str) -> str:
        return subprocess.run(["git", "-C", str(self.bare), "rev-parse", "--verify", "--quiet",
                               ref], capture_output=True, text=True, check=False).stdout.strip()

    # Runs git in the bare repository as GitHub's side, with a fixed identity.
    # Returns: the CompletedProcess.
    def _git(self, *args, env=None):
        import os

        return subprocess.run(["git", "-C", str(self.bare), *args], capture_output=True,
                              text=True, check=False,
                              env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull,
                                   "GIT_AUTHOR_NAME": "GitHub", "GIT_AUTHOR_EMAIL": "noreply@github.com",
                                   "GIT_COMMITTER_NAME": "GitHub",
                                   "GIT_COMMITTER_EMAIL": "noreply@github.com", **(env or {})})

    # Whether the bare repository has no commits.
    def _empty(self) -> bool:
        return not self._sha("HEAD") and not self._git("for-each-ref", "refs/heads").stdout.strip()

    # The repository object as GitHub returns it to an account with push access.
    def _repo_json(self):
        return {"full_name": FULL, "default_branch": self.default_branch, "private": True,
                "permissions": {"push": self.can_push},
                "allow_merge_commit": self.merge_methods["merge"],
                "allow_squash_merge": self.merge_methods["squash"],
                "allow_rebase_merge": self.merge_methods["rebase"]}

    # The required checks and reviews on branch: classic protection and rulesets together.
    def _rules_of(self, branch):
        prot = self.protection.get(branch) or {}
        checks = set(prot.get("required_checks") or [])
        reviews = int(prot.get("required_reviews") or 0)
        for r in self.rulesets.get(branch, []):
            p = r.get("parameters") or {}
            if r.get("type") == "required_status_checks":
                checks |= {c["context"] for c in p.get("required_status_checks") or []}
            if r.get("type") == "pull_request":
                reviews = max(reviews, int(p.get("required_approving_review_count") or 0))
        return checks, reviews, bool(prot.get("strict"))

    # A pull request as GitHub returns it now: its head commit read from the branch, and for
    # an open one its mergeable and mergeable_state worked out from git and the rules.
    def _pr_now(self, pr, *, compute=False):
        # A pull request the stand-in opened follows its branch, as GitHub's do; one a test
        # planted keeps the head it was given.
        head = self._sha(f"refs/heads/{pr['head']['ref']}")
        if pr.get("_track") and head and pr["state"] == "open":
            pr["head"]["sha"] = head
        out = {k: v for k, v in pr.items() if not k.startswith("_")}
        if not compute or pr["state"] != "open":
            return out
        if self.mergeable_unknown > 0:
            self.mergeable_unknown -= 1
            return {**out, "mergeable": None, "mergeable_state": "unknown"}
        base = self._sha(f"refs/heads/{pr['base']['ref']}")
        clash = self._git("merge-tree", "--write-tree", base, pr["head"]["sha"]).returncode != 0
        if clash:
            return {**out, "mergeable": False, "mergeable_state": "dirty"}
        if pr["draft"]:
            return {**out, "mergeable": True, "mergeable_state": "draft"}
        checks, reviews, strict = self._rules_of(pr["base"]["ref"])
        results = {r["name"]: r for r in self.check_runs.get(pr["head"]["sha"], [])}
        results.update({s["context"]: {"status": "completed",
                                       "conclusion": {"success": "success"}.get(s["state"], s["state"])}
                        if s["state"] != "pending" else {"status": "queued"}
                        for s in self.statuses.get(pr["head"]["sha"], [])})
        ok = lambda r: r.get("status") == "completed" and r.get("conclusion") in ("success", "neutral", "skipped")
        latest = {}
        for r in self.reviews.get(pr["number"], []):
            latest[r["user"]["login"]] = r["state"]
        approvals = sum(1 for s in latest.values() if s == "APPROVED")
        changes = any(s == "CHANGES_REQUESTED" for s in latest.values())
        if any(not ok(results.get(c, {})) for c in checks) or approvals < reviews or (changes and reviews):
            return {**out, "mergeable": True, "mergeable_state": "blocked"}
        if strict and self._git("merge-base", "--is-ancestor", base, pr["head"]["sha"]).returncode:
            return {**out, "mergeable": True, "mergeable_state": "behind"}
        if any(not ok(r) for r in results.values()):
            return {**out, "mergeable": True, "mergeable_state": "unstable"}
        return {**out, "mergeable": True, "mergeable_state": "clean"}

    # Merges pull request pr with method in the bare repository with real git, as GitHub does:
    # a merge commit, one squashed commit, or the head's commits replayed onto the base.
    # Returns: the new base commit.
    def _merge(self, pr, method):
        base_ref = f"refs/heads/{pr['base']['ref']}"
        base, head = self._sha(base_ref), pr["head"]["sha"]
        tree = self._git("merge-tree", "--write-tree", base, head).stdout.split()[0]
        if method == "merge":
            new = self._git("commit-tree", tree, "-p", base, "-p", head, "-m",
                            f"Merge pull request #{pr['number']} from {FULL.split('/')[0]}/"
                            f"{pr['head']['ref']}").stdout.strip()
        elif method == "squash":
            new = self._git("commit-tree", tree, "-p", base, "-m",
                            f"{pr['title']} (#{pr['number']})").stdout.strip()
        else:
            new = base
            for c in self._git("rev-list", "--reverse", f"{base}..{head}").stdout.split():
                t = self._git("merge-tree", "--write-tree", f"--merge-base={c}^", new, c).stdout.split()[0]
                meta = self._git("log", "-1", "--format=%an%x00%ae%x00%ad%x00%B", "--date=raw", c).stdout
                an, ae, ad, msg = meta.split("\x00", 3)
                new = self._git("commit-tree", t, "-p", new, "-m", msg.rstrip("\n"),
                                env={"GIT_AUTHOR_NAME": an, "GIT_AUTHOR_EMAIL": ae,
                                     "GIT_AUTHOR_DATE": ad}).stdout.strip()
        assert self._git("update-ref", base_ref, new, base).returncode == 0
        return new

    # Returns: The emails GitHub links to this account: its noreply address, its public email
    #   and its verified emails.
    def _linked_emails(self) -> set[str]:
        out = {f"{self.user_id}+{self.login}@users.noreply.github.com"}
        out |= {self.public_email} if self.public_email else set()
        return out | {e["email"] for e in self.emails or [] if e.get("verified")}

    # Answers one REST request: the user, the repository list, commits, the repository, compare,
    # a branch ref, open pull requests by head, and pull request creation; for the staged Git
    # operations also branches, protection, rulesets, a pull request, its reviews, check runs,
    # statuses, merging, branch deletion and the GraphQL mutation that marks a draft ready.
    # Returns: (status, headers, JSON bytes); 409 for commits or a branch ref of a repository with no
    #   commits, as GitHub answers; 500 for any request it does not handle; 422 for a draft pull
    #   request when drafts is false, and for a second pull request on the same head and base.
    # Errors: AssertionError when the Authorization header is missing or not the expected token;
    #   GitHubError (network) for an injected network failure.
    # Side effects: records the call; a created pull request is added to `pulls`; a merge
    #   changes the bare repository's base branch.
    def __call__(self, method, url, headers, body):
        if self.token is None:
            assert headers["Authorization"].removeprefix("Bearer ").strip()
        else:
            assert headers["Authorization"] == f"Bearer {self.token}"
        path = url.split("api.test", 1)[1]
        self.calls.append((method, path))
        fault = next((f for f in self.faults if f["times"] > 0 and f["method"] == method
                      and f["contains"] in path), None)
        if fault is not None:
            fault["times"] -= 1
            if fault["apply"]:
                self._answer(method, path, body)
            if fault["network"]:
                from harness.github.client import GitHubError

                raise GitHubError("could not reach GitHub: connection reset", kind="network",
                                  recovery="check the network connection and try again")
            return fault["status"], fault["headers"], json.dumps(fault["body"]).encode()
        return self._answer(method, path, body)

    # The answer to one request (see __call__).
    def _answer(self, method, path, body):
        ok = lambda d, s=200, h=None: (s, h or {}, json.dumps(d).encode())
        empty_answer = {"message": "Git Repository is empty."}
        upgrade = ok({"message": "Upgrade to GitHub Pro or make this repository public to "
                                 "enable this feature."}, 403)
        if path == "/user":
            return ok({"login": self.login, "name": self.name, "id": self.user_id,
                       "email": self.public_email}, h={"x-oauth-scopes": "repo"})
        if path == "/user/emails":
            return ok({"message": "Not Found"}, 404) if self.emails is None else ok(self.emails)
        if path.startswith("/user/repos"):
            # The one repository, plus any a test adds, on the first page; the
            # second is empty.
            first = "page=1" in path or "page=" not in path
            return ok([{"full_name": FULL, "description": "the stand-in target",
                        "private": True, "default_branch": self.default_branch,
                        "permissions": {"push": self.can_push, "pull": True}},
                       *getattr(self, "extra_repos", [])] if first else [])
        m = re.match(rf"^/repos/{FULL}/commits/([^/]+)/(check-runs|status)", path)
        if m:
            sha = m.group(1)
            if m.group(2) == "check-runs":
                runs = self.check_runs.get(sha, [])
                return ok({"total_count": len(runs), "check_runs": runs})
            sts = self.statuses.get(sha, [])
            state = ("failure" if any(s["state"] in ("failure", "error") for s in sts) else
                     "pending" if any(s["state"] == "pending" for s in sts) or not sts else "success")
            return ok({"state": state, "statuses": sts, "sha": sha})
        m = re.match(rf"^/repos/{FULL}/commits/([0-9a-f]{{40}})$", path)
        if m:
            got = self._git("log", "-1", "--format=%ae", m.group(1))
            if got.returncode:
                return ok({"message": f"No commit found for SHA: {m.group(1)}"}, 422)
            return ok({"sha": m.group(1), "author": {"login": self.login}
                       if got.stdout.strip() in self._linked_emails() else None})
        if path.startswith(f"/repos/{FULL}/commits"):
            empty = subprocess.run(["git", "-C", str(self.bare), "rev-parse", "--verify",
                                    "--quiet", "HEAD"], capture_output=True,
                                   check=False).returncode != 0
            return ok(empty_answer, 409) if empty else ok([{}])
        if path == f"/repos/{FULL}":
            return ok(self._repo_json())
        if path.startswith(f"/repos/{FULL}/compare/"):
            return ok(*compare_in(self.bare, path.split("/compare/", 1)[1]))
        if path.startswith(f"/repos/{FULL}/branches?"):
            if self._empty():
                return ok([])
            # The page number, not per_page's count ("per_page=100&page=1").
            page = int(re.search(r"[?&]page=(\d+)", path).group(1)) if re.search(r"[?&]page=", path) else 1
            rows = [ln.split() for ln in self._git("for-each-ref", "--format=%(refname:strip=2) %(objectname)",
                                                   "refs/heads").stdout.splitlines()]
            out = [{"name": n, "commit": {"sha": s}, "protected": n in self.protection and not self.upgrade}
                   for n, s in rows]
            return ok(out[(page - 1) * 100:page * 100])
        m = re.match(rf"^/repos/{FULL}/branches/([^?]+?)(/protection)?$", path)
        if m:
            from urllib.parse import unquote

            name = unquote(m.group(1))
            sha = self._sha(f"refs/heads/{name}")
            prot = None if self.upgrade else self.protection.get(name)
            if m.group(2):
                if self.upgrade:
                    return upgrade
                if prot is None:
                    return ok({"message": "Branch not protected"}, 404)
                if prot.get("details") == "hidden":
                    return ok({"message": "Not Found"}, 404)
                return ok({"required_status_checks": {"strict": bool(prot.get("strict")),
                                                      "contexts": prot.get("required_checks") or []},
                           "required_pull_request_reviews": (
                               {"required_approving_review_count": prot["required_reviews"]}
                               if prot.get("required_reviews") else None),
                           "enforce_admins": {"enabled": False}})
            if not sha:
                return ok(empty_answer, 409) if self._empty() else ok({"message": "Branch not found"}, 404)
            return ok({"name": name, "commit": {"sha": sha}, "protected": prot is not None,
                       "protection": {"enabled": prot is not None,
                                      "required_status_checks": {
                                          "contexts": (prot or {}).get("required_checks") or []}}})
        m = re.match(rf"^/repos/{FULL}/rules/branches/(.+)$", path)
        if m:
            from urllib.parse import unquote

            if self.upgrade:
                return upgrade
            return ok(self.rulesets.get(unquote(m.group(1)), []))
        if path.startswith(f"/repos/{FULL}/git/ref/heads/"):
            name = path.split("/git/ref/heads/", 1)[1]
            sha = subprocess.run(["git", "-C", str(self.bare), "rev-parse", "--verify", "--quiet",
                                  f"refs/heads/{name}"], capture_output=True, text=True,
                                 check=False).stdout.strip()
            if sha:
                return ok({"object": {"sha": sha}})
            # As GitHub: a repository with no commits answers 409, not 404.
            empty = subprocess.run(["git", "-C", str(self.bare), "rev-parse", "--verify",
                                    "--quiet", "HEAD"], capture_output=True,
                                   check=False).returncode != 0
            return (ok(empty_answer, 409) if empty
                    else ok({"message": "Not Found"}, 404))
        if path.startswith(f"/repos/{FULL}/git/refs/heads/") and method == "DELETE":
            from urllib.parse import unquote

            name = unquote(path.split("/git/refs/heads/", 1)[1])
            gone = self._git("update-ref", "-d", f"refs/heads/{name}").returncode == 0
            return (204, {}, b"") if gone else ok({"message": "Reference does not exist"}, 422)
        if path.startswith(f"/repos/{FULL}/pulls?"):
            head = path.split("head=", 1)[1].replace("%3A", ":").replace("%2F", "/")
            owner, _, ref = head.partition(":")
            return ok([self._pr_now(p) for p in self.pulls if p["head"]["ref"] == ref
                       and p["head"]["repo"]["full_name"].split("/")[0] == owner
                       and p["state"] == "open"])
        m = re.match(rf"^/repos/{FULL}/pulls/(\d+)(/reviews|/merge)?", path)
        if m:
            pr = next((p for p in self.pulls if p["number"] == int(m.group(1))), None)
            if pr is None:
                return ok({"message": "Not Found"}, 404)
            if m.group(2) == "/reviews":
                return ok(self.reviews.get(pr["number"], []))
            if m.group(2) == "/merge" and method == "PUT":
                data = json.loads(body)
                now = self._pr_now(pr, compute=True)
                if pr["state"] != "open":
                    return ok({"message": "Pull Request is not mergeable"}, 405)
                if data.get("sha") and data["sha"] != now["head"]["sha"]:
                    return ok({"message": "Head branch was modified. Review and try the merge again."}, 409)
                if not self.merge_methods.get(data.get("merge_method", "merge")):
                    return ok({"message": f"{data.get('merge_method')} merges are not allowed on this "
                                          "repository."}, 405)
                if now["draft"]:
                    return ok({"message": "Pull Request is still a draft"}, 405)
                if now["mergeable"] is not True:
                    return ok({"message": "Pull Request is not mergeable"}, 405)
                if now["mergeable_state"] == "blocked" and not self.admin_bypass:
                    return ok({"message": "Required status checks or reviews are not satisfied"}, 405)
                new = self._merge(pr, data.get("merge_method", "merge"))
                pr.update(state="closed", merged=True, merge_commit_sha=new)
                self.merges.append({"number": pr["number"], "method": data.get("merge_method"),
                                    "sha": new, "head": now["head"]["sha"],
                                    "state_at_merge": now["mergeable_state"]})
                return ok({"sha": new, "merged": True, "message": "Pull Request successfully merged"})
            return ok(self._pr_now(pr, compute=True))
        if path == "/graphql" and method == "POST":
            # Two GraphQL calls: the review threads of a pull request (a query), and
            # markPullRequestReadyForReview (the one mutation Haskap sends).
            data = json.loads(body)
            if "reviewThreads" in data.get("query", ""):
                if self.graphql_forbidden:
                    return ok({"data": {"repository": None},
                               "errors": [{"type": "FORBIDDEN",
                                           "message": "Resource not accessible by integration"}]})
                n = int(data["variables"]["number"])
                if not any(p["number"] == n for p in self.pulls):
                    return ok({"data": {"repository": {"pullRequest": None}}})
                return ok({"data": {"repository": {"pullRequest": {"reviewThreads": {
                    "nodes": self.review_threads.get(n, [])}}}}})
            if "markPullRequestReadyForReview" not in data.get("query", ""):
                return ok({"errors": [{"message": "unhandled query"}]})
            if self.graphql_forbidden:
                return ok({"data": {"markPullRequestReadyForReview": None},
                           "errors": [{"type": "FORBIDDEN",
                                       "message": "Resource not accessible by integration"}]})
            pr = next((p for p in self.pulls if p.get("node_id") == data["variables"]["id"]), None)
            if pr is None:
                return ok({"data": {"markPullRequestReadyForReview": None},
                           "errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}]})
            pr["draft"] = False
            self.marked_ready.append(pr["number"])
            return ok({"data": {"markPullRequestReadyForReview": {
                "pullRequest": {"number": pr["number"], "isDraft": False}}}})
        if path == f"/repos/{FULL}/pulls" and method == "POST":
            data = json.loads(body)
            if data["draft"] and not self.drafts:
                return ok({"message": "Validation Failed", "errors": [
                    {"message": "Draft pull requests are not supported in this repository."}]}, 422)
            if any(p["state"] == "open" and p["head"]["ref"] == data["head"]
                   and p["base"]["ref"] == data["base"] for p in self.pulls):
                return ok({"message": "Validation Failed", "errors": [
                    {"message": f"A pull request already exists for {FULL.split('/')[0]}:"
                                f"{data['head']}."}]}, 422)
            pr = {"number": len(self.pulls) + 1, "html_url": f"https://github.test/{FULL}/pull/"
                  f"{len(self.pulls) + 1}", "draft": data["draft"], "state": "open",
                  "node_id": f"PR_node{len(self.pulls) + 1}",
                  "merged": False,
                  # GitHub's shape: head and base are objects naming the ref,
                  # the commit and the repository.
                  "head": {"ref": data["head"], "sha": self._sha(f"refs/heads/{data['head']}"),
                           "repo": {"full_name": FULL}},
                  "base": {"ref": data["base"], "repo": {"full_name": FULL}},
                  "title": data["title"],
                  "body": data["body"], "_track": True}
            self.pulls.append(pr)
            return ok(self._pr_now(pr), 201)
        return ok({"message": f"unhandled {method} {path}"}, 500)


# The scrub_verified record of a reviewer's snapshot of commit sha in repo (round 1, candidate-a,
# as audit_fixture.build names it): how a run's record names the commit and tree the gate judged.
def reviewed(repo, sha, *, role="security_reviewer", candidate_id="candidate-a"):
    return events.ScrubVerified(ticket_id="T-1", round=1, candidate_id=candidate_id, role=role,
                                files_scrubbed=1, tokens_checked=0, verified=True,
                                paths_in_scope=1, paths_out_of_scope=0, commit=sha,
                                tree=git(repo, "rev-parse", f"{sha}^{{tree}}"))


# Fixture (function scope): GitHub (bare), the harness's clone of it, a working copy with a
# candidate branch, and a finished run whose candidate is awaiting approval (its integrity
# validation recorded).
# Returns: a dict of those paths, the FakeGitHub, a GitHubClient on it, the candidate tip, the
#   base commit and the publish Locations.
@pytest.fixture
def world(tmp_path):
    return make_world(tmp_path)


# Builds the world fixture's GitHub, clone, working copy and finished run under tmp_path.
# Inputs: default_branch is the bare repository's (and FakeGitHub's) default branch; empty=True
#   leaves GitHub with no commits, so the run's base is Haskap's empty base commit
#   (harness.runtime.repo_copy.empty_base_commit, by the stand-in's account) and the
#   candidate adds src/app.py; base_by says who that base commit is by ("account", or
#   "local": repo_copy.LOCAL_AUTHOR, as a run started without an account makes it). run_id names
#   the run (a second world in one test needs its own: publication records are kept by run id).
#   root ({"name", "email", "message"}) makes GitHub's default branch hold one commit with no
#   files and no parent, made with plain git by that author at 2000-01-01 (a repository's
#   first commit made earlier, by another tool or an earlier version); the run's base is it.
# Returns: the world dict (see the world fixture).
def make_world(tmp_path, *, default_branch="main", empty=False, run_id="run-1",
               base_by="account", root=None):
    gh = tmp_path / "gh"
    bare = gh / f"{FULL}.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", default_branch, str(bare)], check=True)
    if root:
        when = "2000-01-01T00:00:00Z"
        made = subprocess.run(
            ["git", "-C", str(bare), "commit-tree", "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
             "-m", root["message"]], check=True, capture_output=True, text=True,
            env={**os.environ, "GIT_AUTHOR_NAME": root["name"], "GIT_AUTHOR_EMAIL": root["email"],
                 "GIT_COMMITTER_NAME": root["name"], "GIT_COMMITTER_EMAIL": root["email"],
                 "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}).stdout.strip()
        git(bare, "update-ref", f"refs/heads/{default_branch}", made)
    elif not empty:
        seed = tmp_path / "seed"
        subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True,
                       capture_output=True)
        _ident(seed)
        git(seed, "checkout", "-q", "-B", default_branch)
        (seed / "src").mkdir()
        (seed / "src" / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
        git(seed, "add", "-A"); git(seed, "commit", "-qm", "seed")
        git(seed, "push", "-q", "origin", default_branch)
    base_git = f"file://{gh}"

    clone = ensure_clone(FULL, default_branch, token=None, root=tmp_path / "clones",
                         git_base=base_git)

    # The working copy: a local clone of the clone, as repo_copy makes one.
    copy = tmp_path / "copies" / "widgets"
    subprocess.run(["git", "clone", "-q", str(clone), str(copy)], check=True, capture_output=True)
    _ident(copy)
    if empty:
        from harness.runtime.repo_copy import empty_base_commit

        # By the stand-in's account, as a run started with GitHub connected makes it; or by
        # LOCAL_AUTHOR ("local"), as a run started without an account makes it.
        base_sha = empty_base_commit(copy, identity={
            "name": "Octo", "email": "4242+octo@users.noreply.github.com"}
            if base_by == "account" else None)
    else:
        base_sha = git(clone, "rev-parse", "HEAD")
    wt = create_worktree(repo=copy, root=copy / ".haskap-worktrees",
                         branch="harness/run-1/abc1234567", base_ref=base_sha)
    _ident(wt.path)
    (wt.path / "src").mkdir(exist_ok=True)
    (wt.path / "src" / "app.py").write_text("def total(xs):\n    return sum(xs)\n")
    diff = capture_diff(worktree=wt)
    commit_all(worktree=wt, message="candidate")
    tip = git(copy, "rev-parse", wt.branch)

    run_dir = tmp_path / "runs" / run_id
    af.write(run_dir, af.run_start(objective="fix total"),
             events.WorkingCopy(path=str(copy), origin=str(clone), base_sha=base_sha, reused=False),
             events.Plan(tickets=[{"id": "T-1", "problem": "total() adds one",
                                   "definition_of_done": "total([1,2]) == 3"}], ticket_path=""),
             af.build(branch=wt.branch, diff_sha256=diff.sha256, files=list(diff.files)),
             af.verdict(branch=wt.branch, role="security_reviewer", reasoning="Correct.\nMore."),
             # The reviewer's snapshot, as a run records it: exported from the candidate's commit
             # and tree, which is how the record names the candidate the gate judged.
             reviewed(copy, tip),
             events.Gate(ticket_id="T-1", round=1, branch=wt.branch, passed=False,
                         failures=["human_approval"],
                         findings=[{"check": "tests", "passed": True, "detail": "suite passed"},
                                   {"check": "human_approval", "passed": False,
                                    "detail": "human approval required and not recorded"}]),
             af.outcome("awaiting_approval"), af.run_end())
    # Its post-run integrity validation passed, bound to this record.
    af.validated(run_dir)
    fake = FakeGitHub(bare, default_branch=default_branch)
    client = GitHubClient(TOKEN, api="https://api.test", transport=fake)
    return {"gh": gh, "bare": bare, "git_base": base_git, "clone": clone, "copy": copy,
            "wt": wt, "run_dir": run_dir, "fake": fake, "client": client, "tip": tip,
            "base_sha": base_sha, "tmp": tmp_path,
            "where": pub.Locations(copy_roots=(tmp_path / "copies",),
                                   agent_writable=(tmp_path / "runs", tmp_path / "copies"))}


# Records an open_pr authorization of the world's run as the Approve tab's default path sends one
# (stages.authorize): the candidate at tip (its tree read from the working copy) to destination,
# on the new branch haskap/<run-id> off the stand-in's default branch, as a draft with a fixed
# message and title, and the first base commit when the run's base is Haskap's empty base
# commit. accept_stale_head and accept_incomplete are those decisions; any other kw overrides an
# authorization field.
# Returns: the authorization.
# Errors: the stages' PublishRefused (nothing is recorded).
def _authorize(w, **kw):
    from harness.github import stages

    tip = kw.pop("tip", w["tip"])
    tree = git(w["copy"], "rev-parse", "--verify", "--quiet", f"{tip}^{{tree}}",
               check=False) if tip else ""
    body = {"operation": "open_pr", "confirm": True, "repo": kw.pop("destination", FULL),
            "base": w["fake"].default_branch, "head_branch": f"haskap/{w['run_dir'].name}",
            "branch_mode": "new", "candidate_commit": tip, "candidate_tree": tree,
            "commit_message": "fix: total() adds one", "pr_title": "total() adds one",
            "pr_body": "Summary", "draft": True,
            "accept_stale_base": kw.pop("accept_stale_head", ""),
            "accept_incomplete": kw.pop("accept_incomplete", ""),
            "first_base_commit": pub.is_empty_base(w["copy"], w["base_sha"]), **kw}
    return stages.authorize(w["run_dir"], body, where=w["where"], git_base=w["git_base"],
                            viewer=viewer_of(w["fake"]))


# Returns: The account the stand-in GitHub fake answers GET /user with, as
#   GitHubClient.viewer() reads it (no request is sent): the commit identity an approval
#   through the UI would use.
def viewer_of(fake):
    from harness.github.client import Viewer

    email = fake.public_email or ""
    rows = fake.emails
    verified = None if not email or rows is None else any(
        r.get("email") == email and r.get("verified") and r.get("visibility") != "private"
        for r in rows)
    return Viewer(login=fake.login, name=fake.name, scopes=("repo",), id=fake.user_id,
                  email=email, email_verified=verified)


# Carries out authorization a of the world's run (stages.execute) with client (the world's by
# default) and TOKEN, as the `harness publish --authorization` child does.
# Returns: publication_state() of the run's record afterwards.
# Errors: the stages' PublishRefused and GitHubError.
def _execute(w, a, client=None):
    from harness.github import stages
    from harness.github.record import publication_state, read_publication

    stages.execute(w["run_dir"], a["auth_id"], where=w["where"], token=TOKEN,
                   client=client or w["client"], git_base=w["git_base"])
    return publication_state(read_publication(w["run_dir"].name))


# Publishes the world's run the way the Approve tab's default path does, through the Git stages
# (the only publishing path): _authorize(w, **kw), then _execute() with client.
# Returns: _execute()'s answer.
# Errors: the stages' PublishRefused (one from authorizing records nothing) and GitHubError.
def _publish(w, **kw):
    client = kw.pop("client", None)
    return _execute(w, _authorize(w, **kw), client)


ROOT = Path(__file__).resolve().parents[2]


# A FakeGitHub that answers 401 "Bad credentials" to any token but TOKEN, as GitHub does.
class TokenCheckingGitHub(FakeGitHub):
    # Checks the token, answers the repository list itself, else defers to FakeGitHub.
    def __call__(self, method, url, headers, body):
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return 401, {}, b'{"message": "Bad credentials"}'
        path = url.split("api.test", 1)[1]
        if path.startswith("/user/repos"):
            return 200, {}, json.dumps([] if "page=2" in path else [
                {"full_name": FULL, "default_branch": "main", "private": True,
                 "permissions": {"push": True}, "description": "widgets"}]).encode()
        return super().__call__(method, url, headers, body)


# Fixture (function scope): the real UI server over the world's runs, with GitHub stood in by
# TokenCheckingGitHub and the world's clone chosen as the target, signed in.
# Returns: yields base, state, fake, world, config and session; shuts the server down after.
# Side effects: sets XDG_CONFIG_HOME under tmp_path and removes GITHUB_TOKEN for the test.
@pytest.fixture
def ui(world, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    runs = world["run_dir"].parent
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": runs, "archive_root": tmp_path / "archive",
                "copy_root": world["copy"].parent})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    state = srv.RequestHandlerClass.state
    fake = TokenCheckingGitHub(world["bare"])
    state.github_api = "https://api.test"
    state.github_transport = fake
    state.github_git = world["git_base"]
    state.clones_root = tmp_path / "ui-clones"
    # Chosen, as a person would before anything runs: nothing is targeted
    # until someone picks it.
    state.target_override = world["clone"]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    # Signed in, as every request to the UI must be (tests.support.signin).
    session = signin.owner_session(base)
    yield {"base": base, "state": state, "fake": fake, "world": world, "config": config,
           "session": session}
    srv.shutdown()
    srv.server_close()


# A process that has already exited, returned by the stubbed spawn in git_cmd.
class _Exited:
    pid = 1

    # Always 0 (exited).
    def poll(self):
        return 0


# Returns: the Approve tab's authorization body for operation op on run_id's candidate at tip
#   (its tree read from the world's working copy), to destination, as the default path names it:
#   the new branch haskap/<run_id> off main, a draft pull request, a fixed message and the
#   candidate's title; kw overrides any field.
def approve_body(ui, run_id, tip, destination=FULL, op="open_pr", **kw):
    tree = git(ui["world"]["copy"], "rev-parse", "--verify", "--quiet", f"{tip}^{{tree}}",
               check=False) if tip else ""
    body = {"operation": op, "confirm": True, "repo": destination, "base": "main",
            "head_branch": f"haskap/{run_id}", "branch_mode": "new", "candidate_commit": tip,
            "candidate_tree": tree, "commit_message": f"fix: total() adds one ({run_id})",
            "pr_title": "total() adds one", "pr_body": "Summary", "draft": True}
    body.update(kw)
    return body


# Approves and publishes run_id's candidate at tip the way the Approve tab's default path does
# (approve_body(): one open_pr authorization), then runs the `harness publish --authorization`
# child it starts through the real CLI in this process (git_cmd).
# Returns: the child's exit code; 3, with the refusal printed to stderr as the CLI prints one,
#   when the authorization was refused and nothing was started.
def publish_cmd(run_id, tip, ui, destination=FULL, **kw):
    import sys

    answer, code = git_cmd(ui, run_id, approve_body(ui, run_id, tip, destination, **kw))
    if code is None:
        print(f"not published: {answer.get('error')}", file=sys.stderr)
        if answer.get("recovery"):
            print(f"  next: {answer['recovery']}", file=sys.stderr)
        return 3
    return code


# Approves publishing run_id's candidate as a draft pull request on the new branch
# haskap/<run_id> through UIState.git_authorize, as the Approve tab's default path sends it: the
# candidate commit and tree from state.run_diff, a fixed message and title, and the first base
# commit when the repository is empty; kw overrides any field. The child it starts is
# whatever state.spawn starts.
# Returns: git_authorize's answer.
def authorize_draft_pr(state, run_id, destination=FULL, **kw):
    from harness.ui import reader

    d = state.run_diff(reader.find_run(state.roots, run_id)[1])
    body = {"operation": "open_pr", "confirm": True, "repo": destination, "base": "main",
            "head_branch": f"haskap/{run_id}", "branch_mode": "new",
            "candidate_commit": d.get("tip"), "candidate_tree": d.get("tree"),
            "commit_message": "fix: count a partial last page",
            "pr_title": "fix: count a partial last page", "pr_body": "Summary", "draft": True,
            "first_base_commit": bool((d.get("freshness") or {}).get("empty_remote"))}
    return state.git_authorize(run_id, {**body, **kw})[1]


# Runs a Git stage operation exactly as the Approve tab starts it: state.git_authorize (or
# git_resume for action "resume") with spawn captured, then the `harness publish --authorization`
# argv it built, parsed by the real CLI and run in this process against the UI's stand-in
# GitHub (ui["fake"] as the child's transport). One substitution only: the config is the UI's
# own, which a test cannot write into the config file the argv names.
# Returns: (the route's answer, cli.main's exit code or None when nothing was started).
def git_cmd(ui, run_id, body, action="authorize"):
    from harness import cli
    from harness.github import client as gh_client

    state, argv = ui["state"], []
    state.spawn = lambda a, **kw: argv.extend(a) or _Exited()
    try:
        _status, answer = (state.git_resume if action == "resume" else state.git_authorize)(
            run_id, body)
    finally:
        state.spawn = subprocess.Popen
    if not answer.get("started"):
        return answer, None
    assert argv[1:3] == ["-m", "harness.cli"] and "--authorization" in argv
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cli, "_config_for", lambda _args: ui["config"])
        mp.setattr(gh_client, "urllib_transport", ui["fake"])
        return answer, cli.main(argv[3:])


# GETs `path` from the UI with the signed-in session and returns the decoded JSON.
def get(ui, path):
    req = urllib.request.Request(ui["base"] + path, headers=signin.headers(ui["session"]))
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# POSTs JSON to `path` with the signed-in session.
# Returns: (status, decoded JSON body), for error statuses too.
def post(ui, path, body):
    req = urllib.request.Request(ui["base"] + path, data=json.dumps(body).encode(),
                                 method="POST", headers={"Content-Type": "application/json",
                                                         **signin.headers(ui["session"])})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())
