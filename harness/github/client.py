# harness/github/client.py
# Purpose: The GitHub REST calls Haskap makes.
# Used by: dev.tools.trial.seed_disposable_repo, harness.github.clones, harness.github.feedback,
#   harness.github.publishing, harness.host.cli, and 4 other modules; tests.
#
# Standard library HTTP over an injectable transport, so every call can be
# exercised without the network. Every failure is a GitHubError carrying a
# sentence a person can act on (recovery), and never the token.

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from harness.github.auth import StaleToken, redact, require_current

API = "https://api.github.com"
# (method, url, headers, body) -> (status, headers, body)
Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict[str, str], bytes]]


# A failed GitHub step: a message (never the token), the HTTP status (0 when
# no answer came), what a person can do (recovery) and a kind (api, auth,
# network, permission, not_found, rate_limit, disconnected, empty_repository,
# draft_unsupported, not_mergeable, head_moved, merge_method_not_allowed;
# callers add their own, such as PublishRefused's).
class GitHubError(RuntimeError):
    # Stores the message, status, recovery and kind.
    def __init__(self, message: str, *, status: int = 0, recovery: str = "",
                 kind: str = "api") -> None:
        super().__init__(message)
        self.status = status
        self.recovery = recovery
        self.kind = kind

    # Returns: The error as a JSON-able dict.
    def to_json(self) -> dict[str, Any]:
        return {"error": str(self), "status": self.status,
                "recovery": self.recovery, "kind": self.kind}


# The default transport: urllib through harness.runtime.egress_guard, waiting
# at most timeout seconds.
# Returns: (status, lower-cased headers, body); an HTTP error status is
#   returned, not raised.
# Errors: Raises GitHubError (kind "network") when no answer comes or a
#   local-only process may not send the request.
def urllib_transport(method: str, url: str, headers: dict[str, str],
                     body: bytes | None, *, timeout: float = 30) -> tuple[int, dict[str, str], bytes]:
    from harness.runtime import egress_guard

    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with egress_guard.urlopen(req, timeout=timeout) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in (exc.headers or {}).items()}, exc.read()
    except egress_guard.LocalOnlyRefused:
        raise GitHubError("this instance only reaches local stand-ins; the request was not sent",
                          kind="network", recovery="none: this is a demo or test instance") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GitHubError(f"could not reach GitHub: {getattr(exc, 'reason', exc)}",
                          kind="network",
                          recovery="check the network connection and try again") from None


# Who a token authenticates as; scopes is None for a fine-grained token (no
# X-OAuth-Scopes header).
@dataclass
class Viewer:
    login: str
    name: str
    scopes: tuple[str, ...] | None  # None: a fine-grained token, which reports none
    # GitHub's numeric account id (0 when not reported): the approved commit's
    # author email is <id>+<login>@users.noreply.github.com unless the account
    # shows a public email.
    id: int = 0
    # The public email of the account's profile ("" when it shows none: GitHub
    # reports only the address the person made public).
    email: str = ""
    # Whether GitHub lists that email as verified and not kept private (GET
    # /user/emails): None when it did not say (a token without that permission).
    email_verified: bool | None = None


# A repository as the UI lists it; can_push is the account's role, not the
# token's permission.
@dataclass
class Repo:
    full_name: str
    default_branch: str
    private: bool
    can_push: bool
    description: str = ""
    pushed_at: str = ""
    raw: dict = field(default_factory=dict, repr=False)

    # Returns: The repository as a JSON-able dict (without raw).
    def to_json(self) -> dict:
        return {"full_name": self.full_name, "default_branch": self.default_branch,
                "private": self.private, "can_push": self.can_push,
                "description": self.description, "pushed_at": self.pushed_at}


# Returns: Which merge methods the repository allows, from its own settings
#   (allow_merge_commit, allow_squash_merge, allow_rebase_merge): True or
#   False, or None when GitHub did not say (it shows them only to accounts that
#   can push).
def merge_methods(repo: Repo) -> dict[str, bool | None]:
    raw = repo.raw or {}
    return {method: (bool(raw[key]) if isinstance(raw.get(key), bool) else None)
            for method, key in (("merge", "allow_merge_commit"),
                                ("squash", "allow_squash_merge"),
                                ("rebase", "allow_rebase_merge"))}


# Returns: A Repo from the API's repository object (can_push from the
#   account's permissions).
def _repo(d: dict) -> Repo:
    perms = d.get("permissions") or {}
    return Repo(full_name=d.get("full_name", ""), default_branch=d.get("default_branch", "main"),
                private=bool(d.get("private")), can_push=bool(perms.get("push")),
                description=d.get("description") or "", pushed_at=d.get("pushed_at") or "",
                raw=d)


# A rate-limited request is sent again at most RATE_RETRIES times, and only when
# GitHub says it may be in MAX_RATE_WAIT seconds or less.
RATE_RETRIES = 2
MAX_RATE_WAIT = 60.0


# Returns: The seconds GitHub asks a client to wait before sending again: its
#   retry-after header, else the time until x-ratelimit-reset (an epoch time)
#   when x-ratelimit-remaining is 0; None when it says neither.
def rate_wait(headers: dict[str, str], *, now: float) -> float | None:
    try:
        if headers.get("retry-after"):
            return max(0.0, float(headers["retry-after"]))
        if headers.get("x-ratelimit-remaining") == "0" and headers.get("x-ratelimit-reset"):
            return max(0.0, float(headers["x-ratelimit-reset"]) - now)
    except ValueError:
        return None
    return None


# Returns: The GitHubError (kind "disconnected") for a token that is no longer
#   the connected one.
def disconnected_error(why: str) -> GitHubError:
    return GitHubError(f"not sent: {why}", kind="disconnected",
                       recovery="connect GitHub again in Haskap (Choose a repository → "
                                "Connect GitHub), then try again")


# The REST calls, authenticated with one token sent as a Bearer header. A live
# client checks before every request that its token is still the connected
# one.
class GitHubClient:
    # Inputs: transport defaults to urllib_transport; live marks a token read
    #   from the connection (checked with auth.require_current() before each
    #   request).
    # Errors: Raises GitHubError (kind "auth") for an empty token.
    def __init__(self, token: str, *, api: str = API, transport: Transport | None = None,
                 live: bool = False) -> None:
        if not token:
            raise GitHubError("not connected to GitHub", kind="auth",
                              recovery="connect a GitHub token first")
        self._token = token
        self.api = api.rstrip("/")
        self._transport = transport or urllib_transport
        # Live: the token is the connection's, read earlier; every request
        # first checks it still is (``auth.require_current``), so a
        # disconnection stops the next request, not the next client.
        self.live = live
        # How a rate-limit wait is taken and timed; replaceable in tests.
        # waited lists every wait taken, in seconds.
        self.sleep: Callable[[float], None] = time.sleep
        self.clock: Callable[[], float] = time.time
        self.waited: list[float] = []

    # Errors: Raises GitHubError (kind "disconnected") when this live client's
    #   token is no longer the connected one. Does nothing for a client that is not
    #   live (a token being checked before it is stored).
    def check_connection(self) -> None:
        if not self.live:
            return
        try:
            require_current(self._token)
        except StaleToken as exc:
            raise disconnected_error(str(exc)) from None

    # ---- plumbing --------------------------------------------------------
    # Sends one API request; a rate-limited one is sent again after GitHub's
    #   wait when that is at most MAX_RATE_WAIT seconds (RATE_RETRIES times).
    # Returns: (status, lower-cased headers, parsed JSON or None).
    # Errors: Raises the matching GitHubError for a status outside ok (_error()),
    #   the disconnected error (check_connection()), and the transport's
    #   GitHubError.
    # Side effects: Network request to the API; sleeps through self.sleep for a
    #   short rate-limit wait, recorded in self.waited.
    def _call(self, method: str, path: str, body: dict | None = None,
              ok: tuple[int, ...] = (200,)) -> tuple[int, dict[str, str], Any]:
        self.check_connection()
        headers = {"Authorization": f"Bearer {self._token}",
                   "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "haskap-ai"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        for attempt in range(RATE_RETRIES + 1):
            status, rh, raw = self._transport(method, self.api + path, headers, data)
            try:
                payload = json.loads(raw.decode() or "null") if raw else None
            except ValueError:
                payload = None
            if status in ok:
                return status, rh, payload
            err = self._error(status, rh, payload)
            # A rate-limited request was not processed, so sending it again
            # is safe; only short waits are taken here, a longer one is
            # reported with the time it ends.
            wait = rate_wait(rh, now=self.clock()) if err.kind == "rate_limit" else None
            if wait is None or wait > MAX_RATE_WAIT or attempt == RATE_RETRIES:
                raise err
            self.waited.append(wait)
            self.sleep(wait)
            self.check_connection()
        raise err  # pragma: no cover - the loop returns or raises

    # Returns: The GitHubError for a refused request: 401 auth, 429 or a 403 with
    #   no remaining rate limit or naming a rate limit rate_limit (with the time it
    #   resets when GitHub says), other 403 permission, 404 not_found, 409 "Git
    #   Repository is empty" empty_repository, else api; GitHub's message with the
    #   token redacted.
    def _error(self, status: int, headers: dict[str, str], payload: Any) -> GitHubError:
        msg = redact((payload or {}).get("message", "") if isinstance(payload, dict) else "",
                     self._token)
        details = ""
        if isinstance(payload, dict) and payload.get("errors"):
            details = "; ".join(redact(str(e.get("message") or e.get("code") or e), self._token)
                                for e in payload["errors"] if isinstance(e, dict))
        text = msg + (f" ({details})" if details else "")
        if status == 401:
            return GitHubError("GitHub rejected the token", status=status, kind="auth",
                               recovery="the token is invalid, expired or revoked; "
                                        "connect a new one")
        if status == 429 or (status == 403 and (
                headers.get("x-ratelimit-remaining") == "0" or "rate limit" in msg.lower())):
            wait = rate_wait(headers, now=self.clock())
            when = (time.strftime("%H:%M:%S UTC", time.gmtime(self.clock() + wait))
                    if wait is not None else "")
            return GitHubError("GitHub rate limit reached" + (f"; it resets at {when}" if when
                                                               else ""),
                               status=status, kind="rate_limit",
                               recovery=(f"nothing more was sent; try again after {when}"
                                         if when else "wait a few minutes and try again"))
        if status == 403:
            return GitHubError(f"GitHub refused the request: {text}", status=status,
                               kind="permission",
                               recovery="the token lacks permission for this repository; "
                                        "grant it Contents and Pull requests write access")
        if status == 404:
            return GitHubError(f"not found on GitHub: {text or 'no such resource'}",
                               status=status, kind="not_found",
                               recovery="check the repository name, and that the token "
                                        "can see this repository")
        if status == 409 and "repository is empty" in msg.lower():
            # GitHub answers git and branch lookups on a repository with no
            # commits with 409, not 404.
            return GitHubError(f"{text}", status=status, kind="empty_repository",
                               recovery="the repository has no commits yet")
        return GitHubError(f"GitHub returned {status}: {text or 'no message'}",
                           status=status, recovery="try again; if it persists, check "
                                                   "https://www.githubstatus.com")

    # ---- calls -----------------------------------------------------------
    # Returns: Who the token authenticates as (GET /user), with its classic scopes
    #   from X-OAuth-Scopes (None when GitHub sends no such header).
    #   The public email, when the profile shows one, is checked against GET
    #   /user/emails (email_verified); that list is read only then.
    # Side effects: a live client's answer is remembered (harness.github.person).
    def viewer(self) -> Viewer:
        _, headers, d = self._call("GET", "/user")
        scopes = headers.get("x-oauth-scopes")
        email = d.get("email") if isinstance(d.get("email"), str) else ""
        out = Viewer(login=d.get("login", ""), name=d.get("name") or "",
                     scopes=(tuple(s.strip() for s in scopes.split(",") if s.strip())
                             if scopes is not None else None),
                     id=int(d.get("id") or 0) if str(d.get("id") or "").isdigit() else 0,
                     email=email.strip(),
                     email_verified=self._email_verified(email.strip()) if email.strip()
                     else None)
        if self.live:
            from harness.github import person

            person.remember(out, self._token)
        return out

    # Returns: True when GET /user/emails lists email as verified and not private,
    #   False when it lists it otherwise or not at all, None when GitHub did not
    #   answer the list (a token without the email permission, an error).
    def _email_verified(self, email: str) -> bool | None:
        try:
            _, _, items = self._call("GET", "/user/emails")
        except GitHubError:
            return None
        if not isinstance(items, list):
            return None
        row = next((x for x in items if isinstance(x, dict)
                    and str(x.get("email") or "").lower() == email.lower()), None)
        if row is None:
            return False
        return row.get("verified") is True and row.get("visibility") != "private"

    # Returns: The account's repositories (owner, collaborator, organisation
    #   member), most recently pushed first, at most limit (100 per page).
    def repos(self, *, limit: int = 200) -> list[Repo]:
        out: list[Repo] = []
        page = 1
        while len(out) < limit:
            _, _, items = self._call(
                "GET", f"/user/repos?per_page=100&page={page}&sort=pushed"
                       "&affiliation=owner,collaborator,organization_member")
            if not items:
                break
            out += [_repo(d) for d in items]
            if len(items) < 100:
                break
            page += 1
        return out[:limit]

    # Returns: The Repo for full_name (GET /repos/{full_name}).
    def repo(self, full_name: str) -> Repo:
        _, _, d = self._call("GET", f"/repos/{full_name}")
        return _repo(d)

    # Returns: How commit sha relates to branch on GitHub: "contained" (the branch
    #   head or an ancestor of it), "not_contained", or "missing" (GitHub answers
    #   404 or 422 to the comparison).
    # Errors: Other GitHubErrors propagate.
    def base_is_on(self, full_name: str, branch: str, sha: str) -> str:
        try:
            _, _, d = self._call(
                "GET", f"/repos/{full_name}/compare/{quote(branch, safe='')}...{sha}")
        except GitHubError as exc:
            if exc.status in (404, 422):
                return "missing"
            raise
        return "contained" if d.get("status") in ("identical", "behind") else "not_contained"

    # Returns: GitHub's comparison of base to head: status (identical, ahead,
    #   behind or diverged), ahead_by and behind_by.
    def compare(self, full_name: str, base: str, head: str) -> dict:
        _, _, d = self._call("GET", f"/repos/{full_name}/compare/{quote(base, safe='')}..."
                                    f"{quote(head, safe='')}")
        return {"status": (d or {}).get("status", ""), "ahead_by": (d or {}).get("ahead_by", 0),
                "behind_by": (d or {}).get("behind_by", 0)}

    # Returns: True when the repository has no commits (GitHub answers 409 to a
    #   commit listing).
    def is_empty(self, full_name: str) -> bool:
        try:
            self._call("GET", f"/repos/{full_name}/commits?per_page=1")
        except GitHubError as exc:
            if exc.status == 409:
                return True
            raise
        return False

    # Returns: The commit branch points at on GitHub, or None when there is no such
    #   branch (404).
    def branch_sha(self, full_name: str, branch: str) -> str | None:
        try:
            _, _, d = self._call("GET", f"/repos/{full_name}/git/ref/heads/{quote(branch, safe='/')}")
        except GitHubError as exc:
            # No such branch, or no branch at all: a repository with no commits.
            if exc.status == 404 or exc.kind == "empty_repository":
                return None
            raise
        return ((d or {}).get("object") or {}).get("sha")

    # Returns: The first open pull request whose head is head_branch in the
    #   repository owner's namespace, or None.
    def open_pull_for(self, full_name: str, head_branch: str) -> dict | None:
        owner = full_name.split("/")[0]
        _, _, items = self._call(
            "GET", f"/repos/{full_name}/pulls?state=open&head={quote(owner + ':' + head_branch)}")
        return items[0] if items else None

    # Returns: The open pull requests of full_name, newest first (one page of 100).
    def open_pulls(self, full_name: str) -> list[dict]:
        _, _, items = self._call("GET", f"/repos/{full_name}/pulls?state=open&per_page=100")
        return items or []

    # Opens a draft pull request (POST /repos/{full_name}/pulls with draft true).
    # Returns: GitHub's pull request object (status 201).
    # Errors: Raises GitHubError; a 422 whose message names drafts becomes kind
    #   "draft_unsupported".
    def create_draft_pull(self, full_name: str, *, head: str, base: str,
                          title: str, body: str) -> dict:
        try:
            _, _, d = self._call("POST", f"/repos/{full_name}/pulls",
                                 {"title": title, "head": head, "base": base,
                                  "body": body, "draft": True}, ok=(201,))
        except GitHubError as exc:
            if exc.status == 422 and "draft" in str(exc).lower():
                raise GitHubError(
                    "this repository does not allow draft pull requests",
                    status=422, kind="draft_unsupported",
                    recovery="the repository or its organisation refused a draft pull "
                             "request (GitHub.com allows drafts in every repository since "
                             "May 2025, so this is a policy or an older server); the "
                             "branch is pushed, so open the PR on GitHub yourself") from None
            raise
        return d

    # Opens a pull request, a draft when draft is true
    #   (POST /repos/{full_name}/pulls).
    # Returns: GitHub's pull request object (status 201).
    # Errors: Raises GitHubError; for a draft, a 422 whose message names drafts
    #   becomes kind "draft_unsupported" (create_draft_pull()).
    def create_pull(self, full_name: str, *, head: str, base: str, title: str, body: str,
                    draft: bool) -> dict:
        if draft:
            return self.create_draft_pull(full_name, head=head, base=base, title=title,
                                          body=body)
        _, _, d = self._call("POST", f"/repos/{full_name}/pulls",
                             {"title": title, "head": head, "base": base, "body": body,
                              "draft": False}, ok=(201,))
        return d

    # Returns: Pull request number of full_name (GET /repos/{full_name}/pulls/{n}),
    #   with merged, mergeable and mergeable_state as GitHub reports them now.
    def pull(self, full_name: str, number: int) -> dict:
        _, _, d = self._call("GET", f"/repos/{full_name}/pulls/{int(number)}")
        return d or {}

    # Returns: The reviews of pull request number, oldest first (one page of 100).
    def reviews(self, full_name: str, number: int) -> list[dict]:
        _, _, items = self._call("GET", f"/repos/{full_name}/pulls/{int(number)}/reviews"
                                        "?per_page=100")
        return list(items or [])

    # Returns: The check runs on commit sha (GET .../commits/{sha}/check-runs).
    def check_runs(self, full_name: str, sha: str) -> list[dict]:
        _, _, d = self._call("GET", f"/repos/{full_name}/commits/{quote(sha, safe='')}"
                                    "/check-runs?per_page=100")
        return list((d or {}).get("check_runs") or [])

    # Returns: The commit statuses on sha, the latest per context
    #   (GET .../commits/{sha}/status: its statuses list).
    def statuses(self, full_name: str, sha: str) -> list[dict]:
        _, _, d = self._call("GET", f"/repos/{full_name}/commits/{quote(sha, safe='')}/status")
        return list((d or {}).get("statuses") or [])

    # Returns: The repository's branches as [{"name", "sha", "protected"}], at
    #   most limit (100 per page).
    def branches(self, full_name: str, *, limit: int = 300) -> list[dict]:
        out: list[dict] = []
        page = 1
        while len(out) < limit:
            try:
                _, _, items = self._call("GET", f"/repos/{full_name}/branches?per_page=100"
                                                f"&page={page}")
            except GitHubError as exc:
                if exc.kind == "empty_repository":
                    return []
                raise
            if not items:
                break
            out += [{"name": str(b.get("name") or ""),
                     "sha": str((b.get("commit") or {}).get("sha") or ""),
                     "protected": bool(b.get("protected"))} for b in items]
            if len(items) < 100:
                break
            page += 1
        return out[:limit]

    # Reads what GitHub shows of the rules on branch: classic branch protection
    # (GET .../branches/{branch}, then .../protection for its details) and
    # repository rulesets (GET .../rules/branches/{branch}). A refusal (403,
    # such as GitHub's "Upgrade to GitHub Pro" answer, or 404 for details
    # shown only to administrators) leaves that part unknown; it is never read
    # as "no rule".
    # Returns: {"branch", "state": "protected" | "unprotected" | "unknown",
    #   "required_checks": names or None (unknown, also whenever the rulesets could
    #   not be read), "required_reviews": a count or None (likewise), "rules": ruleset
    #   rule types or None (unknown),
    #   "reason": a sentence saying what is known and how}.
    # Errors: Raises GitHubError for failures other than 403, 404 and an empty
    #   repository.
    def protection(self, full_name: str, branch: str) -> dict:
        b = quote(branch, safe="")
        out: dict[str, Any] = {"branch": branch, "state": "unknown", "required_checks": None,
                               "required_reviews": None, "rules": None, "reason": ""}
        unknown: list[str] = []
        classic: bool | None = None
        try:
            _, _, info = self._call("GET", f"/repos/{full_name}/branches/{b}")
            classic = bool((info or {}).get("protected"))
            rsc = ((info or {}).get("protection") or {}).get("required_status_checks") or {}
            names = list(rsc.get("contexts") or []) or [
                str(c.get("context")) for c in rsc.get("checks") or [] if c.get("context")]
            if classic:
                out["required_checks"] = names
        except GitHubError as exc:
            if exc.status in (403, 404) or exc.kind == "empty_repository":
                unknown.append(f"branch {branch}: GitHub answered {exc.status or 409} "
                               f"({_short(exc)})")
            else:
                raise
        if classic:
            try:
                _, _, prot = self._call("GET", f"/repos/{full_name}/branches/{b}/protection")
                prot = prot or {}
                reviews = prot.get("required_pull_request_reviews")
                out["required_reviews"] = (int(reviews.get("required_approving_review_count")
                                               or 0) if isinstance(reviews, dict) else 0)
                rsc = prot.get("required_status_checks") or {}
                out["required_checks"] = list(rsc.get("contexts") or []) or [
                    str(c.get("context")) for c in rsc.get("checks") or [] if c.get("context")]
            except GitHubError as exc:
                if exc.status not in (403, 404):
                    raise
                unknown.append(f"its protection details: GitHub answered {exc.status} "
                               f"({_short(exc)})")
        elif classic is False:
            out["required_checks"], out["required_reviews"] = [], 0
        try:
            _, _, rules = self._call("GET", f"/repos/{full_name}/rules/branches/{b}")
            rules = [r for r in (rules or []) if isinstance(r, dict)]
            out["rules"] = sorted({str(r.get("type")) for r in rules})
            for r in rules:
                params = r.get("parameters") or {}
                if r.get("type") == "pull_request":
                    n = int(params.get("required_approving_review_count") or 0)
                    out["required_reviews"] = max(n, out["required_reviews"] or 0)
                if r.get("type") == "required_status_checks":
                    extra = [str(c.get("context")) for c in
                             params.get("required_status_checks") or [] if c.get("context")]
                    out["required_checks"] = sorted({*(out["required_checks"] or []), *extra})
        except GitHubError as exc:
            if exc.status not in (403, 404) and exc.kind != "empty_repository":
                raise
            unknown.append(f"rulesets: GitHub answered {exc.status or 409} ({_short(exc)})")
            # A ruleset can require checks and reviews too: unread, they are unknown.
            out["required_checks"] = out["required_reviews"] = None
        if classic or out["rules"]:
            out["state"] = "protected"
        elif classic is False and out["rules"] == []:
            out["state"] = "unprotected"
        known = {"protected": f"{branch} is protected on GitHub",
                 "unprotected": f"GitHub shows no protection or ruleset on {branch}",
                 "unknown": f"whether {branch} is protected is unknown"}[out["state"]]
        out["reason"] = known + (("; not shown: " + "; ".join(unknown)) if unknown else "")
        return out

    # Merges pull request number with method (merge, squash or rebase), only
    # while its head is sha (GitHub's own check: PUT .../pulls/{n}/merge with
    # sha). Never asks for an administrator bypass and never deletes a branch.
    #   title and message, when given, are the merge commit's or the squashed
    #   commit's (a rebase keeps each commit's own: GitHub ignores them).
    # Returns: GitHub's answer ({"merged", "sha", "message"}).
    # Errors: Raises GitHubError: 405 kind "not_mergeable" (GitHub refused: a
    #   rule, a check or a conflict), 409 kind "head_moved", 422 kind
    #   "merge_method_not_allowed" when the message names the method; others as
    #   _error().
    def merge_pull(self, full_name: str, number: int, *, method: str, sha: str,
                   title: str = "", message: str = "") -> dict:
        body = {"merge_method": method, "sha": sha}
        if method != "rebase" and title:
            body.update(commit_title=title, commit_message=message)
        try:
            _, _, d = self._call("PUT", f"/repos/{full_name}/pulls/{int(number)}/merge", body)
        except GitHubError as exc:
            if exc.status == 405:
                raise GitHubError(f"GitHub refused to merge: {_short(exc)}", status=405,
                                  kind="not_mergeable",
                                  recovery="read the pull request's checks, reviews and "
                                           "conflicts on GitHub; nothing was merged") from None
            if exc.status == 409:
                raise GitHubError("the pull request's head changed: GitHub merges only the "
                                  "commit you approved", status=409, kind="head_moved",
                                  recovery="review the new head before merging") from None
            if exc.status == 422 and "merge" in str(exc).lower() and "allow" in str(exc).lower():
                raise GitHubError(f"GitHub refused the merge method: {_short(exc)}",
                                  status=422, kind="merge_method_not_allowed",
                                  recovery="choose a method the repository allows") from None
            raise
        return d or {}

    # Marks a draft pull request ready for review through GitHub's GraphQL API
    # (markPullRequestReadyForReview; REST has no such call), by the pull
    # request's node_id. Sent like every other request (_call: the token
    # checked, rate limits waited out or reported).
    # Returns: {"number", "draft"} as GitHub answers after the change.
    # Errors: Raises GitHubError: kind "permission" for a FORBIDDEN answer,
    #   "not_found" for NOT_FOUND, "api" for any other GraphQL error.
    def mark_ready(self, node_id: str) -> dict:
        query = ("mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id})"
                 " { pullRequest { number isDraft } } }")
        _, _, d = self._call("POST", "/graphql", {"query": query, "variables": {"id": node_id}})
        errors = [e for e in (d or {}).get("errors") or [] if isinstance(e, dict)]
        if errors:
            kind = {"FORBIDDEN": "permission", "NOT_FOUND": "not_found"}.get(
                str(errors[0].get("type") or ""), "api")
            msg = redact(str(errors[0].get("message") or "GraphQL error"), self._token)
            raise GitHubError(f"GitHub refused to mark the pull request ready: {msg}",
                              kind=kind, recovery=(
                                  "the token lacks Pull requests write access to this "
                                  "repository" if kind == "permission" else
                                  "read the pull request on GitHub"))
        pr = (((d or {}).get("data") or {}).get("markPullRequestReadyForReview") or {}).get(
            "pullRequest") or {}
        return {"number": pr.get("number"), "draft": bool(pr.get("isDraft"))}

    # Returns: The review threads of pull request number, as GitHub's GraphQL API lists them
    #   (the first MAX_THREADS, each with its first MAX_COMMENTS comments; whether a thread is
    #   resolved exists only there): [{"id", "isResolved", "isOutdated", "path", "line",
    #   "originalLine", "comments": [{"databaseId", "url", "body", "createdAt",
    #   "author": {"login"}}]}].
    # Errors: GitHubError: "permission" (FORBIDDEN), "not_found" (no such pull request),
    #   else "api"; GitHub's message with the token redacted.
    def review_threads(self, full_name: str, number: int) -> list[dict]:
        owner, _, name = full_name.partition("/")
        query = ("query($owner: String!, $name: String!, $number: Int!) { repository(owner: "
                 "$owner, name: $name) { pullRequest(number: $number) { reviewThreads(first: "
                 "100) { nodes { id isResolved isOutdated path line originalLine comments(first: "
                 "50) { nodes { databaseId url body createdAt author { login } } } } } } } }")
        _, _, d = self._call("POST", "/graphql", {
            "query": query, "variables": {"owner": owner, "name": name, "number": int(number)}})
        errors = [e for e in (d or {}).get("errors") or [] if isinstance(e, dict)]
        if errors:
            kind = {"FORBIDDEN": "permission", "NOT_FOUND": "not_found"}.get(
                str(errors[0].get("type") or ""), "api")
            msg = redact(str(errors[0].get("message") or "GraphQL error"), self._token)
            raise GitHubError(f"GitHub did not list the review comments: {msg}", kind=kind,
                              recovery=("the token lacks Pull requests read access to this "
                                        "repository" if kind == "permission" else
                                        "read the pull request on GitHub"))
        pr = (((d or {}).get("data") or {}).get("repository") or {}).get("pullRequest")
        if not isinstance(pr, dict):
            raise GitHubError(f"GitHub shows no pull request #{int(number)} in {full_name}",
                              kind="not_found", recovery="read the pull request on GitHub")
        out = []
        for t in ((pr.get("reviewThreads") or {}).get("nodes") or []):
            if not isinstance(t, dict):
                continue
            comments = [c for c in ((t.get("comments") or {}).get("nodes") or [])
                        if isinstance(c, dict)]
            out.append({**{k: t.get(k) for k in ("id", "isResolved", "isOutdated", "path",
                                                   "line", "originalLine")},
                        "comments": comments})
        return out

    # Deletes branch on GitHub (DELETE .../git/refs/heads/{branch}); asked only
    # when the person asked for it after a merge.
    def delete_branch(self, full_name: str, branch: str) -> None:
        self._call("DELETE", f"/repos/{full_name}/git/refs/heads/{quote(branch, safe='/')}",
                   ok=(204,))


# Returns: The part of a GitHubError's message after GitHub's status, cut short.
def _short(exc: GitHubError) -> str:
    return str(exc).split(": ", 1)[-1][:160]
