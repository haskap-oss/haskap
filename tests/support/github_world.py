# tests/support/github_world.py
# Purpose: The stand-in GitHub and the world (GitHub and Haskap's clone of it) the GitHub and UI
#   tests share.
# Used by: tests/conftest.py (registers the world and ui fixtures), tests/support/standin.py,
#   tests/github/test_github_publish.py,
#   tests/github/test_git_stages.py, tests/github/test_git_stages_ui.py,
#   tests/github/test_github_ui.py and 67
#   other test modules.
# A bare repository stands in for GitHub's git side; FakeGitHub answers the REST calls from that
# repository's actual refs. `world` is that GitHub with Haskap's clone of it; `ui` serves the real
# UI with it, signed in.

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
from harness.github.client import GitHubClient
from harness.github.clones import ensure_clone
from harness.ui import server
from tests.support import signin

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
    def _merge(self, pr, method, title="", message=""):
        base_ref = f"refs/heads/{pr['base']['ref']}"
        base, head = self._sha(base_ref), pr["head"]["sha"]
        tree = self._git("merge-tree", "--write-tree", base, head).stdout.split()[0]
        # (GitHub's own title and message unless commit_title and commit_message were sent.)
        given = (title + (f"\n\n{message}" if message else "")) if title else ""
        if method == "merge":
            new = self._git("commit-tree", tree, "-p", base, "-p", head, "-m",
                            given or f"Merge pull request #{pr['number']} from "
                            f"{FULL.split('/')[0]}/{pr['head']['ref']}").stdout.strip()
        elif method == "squash":
            new = self._git("commit-tree", tree, "-p", base, "-m",
                            given or f"{pr['title']} (#{pr['number']})").stdout.strip()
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
        if path.startswith(f"/repos/{FULL}/pulls?") and "head=" not in path:
            return ok([self._pr_now(p) for p in reversed(self.pulls) if p["state"] == "open"])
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
                new = self._merge(pr, data.get("merge_method", "merge"),
                                  str(data.get("commit_title") or ""),
                                  str(data.get("commit_message") or ""))
                pr.update(state="closed", merged=True, merge_commit_sha=new)
                self.merges.append({"number": pr["number"], "method": data.get("merge_method"),
                                    "title": data.get("commit_title"),
                                    "message": data.get("commit_message"),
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


# Fixture (function scope): GitHub (bare) and the harness's clone of it.
# Returns: a dict of those paths, the FakeGitHub, a GitHubClient on it and the base commit.
@pytest.fixture
def world(tmp_path):
    return make_world(tmp_path)


# Builds the world fixture's GitHub and clone under tmp_path (run_id and base_by are not read).
# Inputs: default_branch is the bare repository's (and FakeGitHub's) default branch; empty=True
#   leaves GitHub with no commits, and the candidate adds src/app.py; base_by is not read.
#   run_id names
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
        (seed / "src" / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n", encoding="utf-8")
        git(seed, "add", "-A"); git(seed, "commit", "-qm", "seed")
        git(seed, "push", "-q", "origin", default_branch)
    base_git = f"file://{gh}"

    clone = ensure_clone(FULL, default_branch, token=None, root=tmp_path / "clones",
                         git_base=base_git)

    if empty or root:
        base_sha = git(clone, "rev-parse", "--verify", "--quiet", "HEAD", check=False)
    else:
        base_sha = git(clone, "rev-parse", "HEAD")
    fake = FakeGitHub(bare, default_branch=default_branch)
    client = GitHubClient(TOKEN, api="https://api.test", transport=fake)
    return {"gh": gh, "bare": bare, "git_base": base_git, "clone": clone, "fake": fake,
            "client": client, "base_sha": base_sha, "tmp": tmp_path}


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
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": runs, "archive_root": tmp_path / "archive",
                "copy_root": tmp_path / "copies"})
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
