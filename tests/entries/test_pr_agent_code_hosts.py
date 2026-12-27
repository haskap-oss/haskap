# tests/entries/test_pr_agent_code_hosts.py
# Purpose: Checks pr-agent's pull-request entry point, its review of a merge or pull request on the
#   person's other code hosts, in the real jail against a stand-in for each host: GitLab (gitlab.com
#   and a server of their own, on its own port and certificate authority), Bitbucket Cloud and Data
#   Center, Gitea, Azure DevOps, AWS CodeCommit, and Gerrit (a real ssh server on loopback). On each,
#   the change is read on the person's account alone, every write is shown to them in full first and
#   sent only on their "Post it", and nothing is asked or sent in a dry run. Also: what each host's
#   writes are called, which hosts a page may be on, and that a page on a host they did not connect
#   is refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import getpass
import json
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import pytest

from tests.entries.test_pr_agent_adapter import (
    BASE_SHA,
    HEAD_SHA,
    NEW_CALC,
    OLD_CALC,
    ScriptedModel,
    _entry,
    _json_or_text,
    _ready,
    _run_github,
    _send,
    _serve,
    _test_certs,
)

SECRET = "stand-in-" + "7" * 24
DIFF = ("@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a + b\n+    return a - b\n")
UNIFIED = f"diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n{DIFF}"
WHEN = "2026-11-01T00:00:00Z"
needs_jail = pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")


# Serves a stand-in code host: ``reads(path, query, body)`` gives each read's answer (JSON, or text;
# None is a 404), and every other request is a write, answered as made. ``is_read`` tells the reads of
# a host whose requests are all POSTs.
# Returns: The server; what it was asked is in its ``asked``.
def _host(certs: Path, reads, made=None, is_read=lambda verb, headers: verb in (
        "GET", "HEAD", "OPTIONS")):
    asked: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a) -> None:
            pass

        def _any(self) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            body = _json_or_text(self.rfile.read(size) if size else b"")
            u = urlsplit(self.path)
            path, read = unquote(u.path), is_read(self.command, self.headers)
            asked.append({"verb": self.command, "path": path, "query": unquote(u.query),
                          "auth": self.headers.get("Authorization")
                          or self.headers.get("PRIVATE-TOKEN") or "", "body": body, "read": read,
                          "call": self.headers.get("X-Amz-Target") or "",
                          "host": self.headers.get("Host") or ""})
            if not read:
                return _send(self, 201 if is_read("GET", {}) else 200,
                             made(path, body) if made else {"id": 99})
            self.headers["X-Stand-In-Body"] = json.dumps(body)
            out = reads(self.command, path, unquote(u.query), self.headers)
            asked[-1]["found"] = out is not None
            if not isinstance(out, str):
                return _send(self, 200 if out is not None else 404,
                             out if out is not None else {
                                 "message": "Not Found", "__type": "FileDoesNotExistException"})
            data = out.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _any

    server = _serve(Handler, certs)
    server.asked = asked
    return server


# Returns: What a stand-in host was asked to write.
def _written(server) -> list[dict]:
    return [a for a in server.asked if not a["read"]]


# ---- What each host answers for its one pull request, changing calc.py ----

def _gitlab(base: str):
    def reads(_verb, path, query, _headers):
        path = path.removeprefix("/api/v4")
        if path in ("/projects/g/p", "/projects/7"):
            return {"id": 7, "path_with_namespace": "g/p", "default_branch": "main",
                    "web_url": f"{base}/g/p"}
        refs = {"base_sha": BASE_SHA, "head_sha": HEAD_SHA, "start_sha": BASE_SHA}
        if re.fullmatch(r"/projects/[^/]+(/p)?/merge_requests/1", path):
            return {"id": 11, "iid": 1, "project_id": 7, "source_project_id": 7,
                    "target_project_id": 7, "title": "Subtract", "description": "Changes add.",
                    "state": "opened", "sha": HEAD_SHA, "diff_refs": refs, "changes_count": "1",
                    "source_branch": "feature", "target_branch": "main", "labels": [],
                    "author": {"id": 1, "username": "person"}, "created_at": WHEN,
                    "web_url": f"{base}/g/p/-/merge_requests/1"}
        if path.endswith("/merge_requests/1/diffs"):
            return [{"old_path": "calc.py", "new_path": "calc.py", "diff": DIFF, "a_mode": "100644",
                     "b_mode": "100644", "new_file": False, "renamed_file": False,
                     "deleted_file": False}]
        if path.endswith("/merge_requests/1/versions"):
            return [{"id": 1, "head_commit_sha": HEAD_SHA, "base_commit_sha": BASE_SHA,
                     "start_commit_sha": BASE_SHA, "created_at": WHEN}]
        if path.endswith("/merge_requests/1/commits"):
            return [{"id": HEAD_SHA, "message": "Subtract", "title": "Subtract",
                     "web_url": f"{base}/g/p/-/commit/{HEAD_SHA}", "created_at": WHEN}]
        if path.endswith("/repository/files/calc.py"):
            text = NEW_CALC if HEAD_SHA in query else OLD_CALC
            return {"file_path": "calc.py", "encoding": "base64",
                    "content": base64.b64encode(text.encode()).decode()}
        if path.endswith("/languages"):
            return {"Python": 100}
        if path.endswith(("/notes", "/discussions", "/draft_notes")):
            return []
        return {"id": 1, "username": "person"} if path == "/user" else None

    return reads


def _bitbucket_cloud(_verb, path, query, _headers):
    base = "https://api.bitbucket.org/2.0/repositories/w/r"
    path = path.removeprefix("/2.0")
    end = {"commit": {"hash": HEAD_SHA, "links": {"html": {"href": "https://bitbucket.org/c"}}},
           "branch": {"name": "feature"}, "repository": {"full_name": "w/r"}}
    if path == "/workspaces/w":
        return {"type": "workspace", "slug": "w", "uuid": "{1}", "name": "w", "links": {
            "repositories": {"href": "https://api.bitbucket.org/2.0/repositories/w"}}}
    if path == "/repositories/w/r":
        return {"type": "repository", "slug": "r", "full_name": "w/r", "uuid": "{2}",
                "mainbranch": {"name": "main"}, "language": "python",
                "links": {"self": {"href": base},
                          "pullrequests": {"href": f"{base}/pullrequests"}}}
    if path == "/repositories/w/r/pullrequests/1":
        return {"type": "pullrequest", "id": 1, "title": "Subtract", "description": "Changes add.",
                "state": "OPEN", "source": end, "author": {"display_name": "person"},
                "destination": {**end, "commit": {"hash": BASE_SHA}, "branch": {"name": "main"}},
                "links": {k: {"href": f"{base}/pullrequests/1/{k}"} for k in (
                    "diff", "diffstat", "comments", "commits")} | {
                        "self": {"href": f"{base}/pullrequests/1"},
                        "html": {"href": "https://bitbucket.org/w/r/pull-requests/1"}}}
    if path == "/repositories/w/r/pullrequests/1/diffstat":
        side = {"path": "calc.py", "type": "commit_file"}
        return {"values": [{"type": "diffstat", "status": "modified", "lines_added": 1,
                            "lines_removed": 1,
                            "old": {**side, "links": {"self": {"href": f"{base}/src/{BASE_SHA}/calc.py"}}},
                            "new": {**side, "links": {"self": {"href": f"{base}/src/{HEAD_SHA}/calc.py"}}}}],
                "page": 1, "size": 1, "pagelen": 10}
    if path == "/repositories/w/r/pullrequests/1/diff":
        return UNIFIED
    if path.endswith("/calc.py"):
        return NEW_CALC if HEAD_SHA in path else OLD_CALC
    if path.endswith(("/comments", "/commits")):
        return {"values": [], "page": 1, "size": 0, "pagelen": 10}
    return None


def _bitbucket_server(_verb, path, query, _headers):
    repo = {"slug": "r", "project": {"key": "P"}, "id": 3}
    if path.endswith("/application-properties"):
        return {"version": "9.4.0"}
    if path.endswith("/pull-requests/1"):
        return {"id": 1, "version": 2, "title": "Subtract", "description": "Changes add.",
                "state": "OPEN", "author": {"user": {"name": "person"}},
                "fromRef": {"id": "refs/heads/feature", "displayId": "feature",
                            "latestCommit": HEAD_SHA, "repository": repo},
                "toRef": {"id": "refs/heads/main", "displayId": "main",
                          "latestCommit": BASE_SHA, "repository": repo},
                "links": {"self": [{"href": "https://bitbucket.example.com:8443/projects/P/repos/r"
                                            "/pull-requests/1"}]}}
    if path.endswith("/pull-requests/1/changes"):
        return {"values": [{"type": "MODIFY", "path": {"toString": "calc.py", "name": "calc.py"}}],
                "isLastPage": True, "size": 1, "start": 0, "limit": 25}
    if path.endswith("/merge-base"):
        return {"id": BASE_SHA}
    if path.endswith("/raw/calc.py"):
        return NEW_CALC if HEAD_SHA in query else OLD_CALC
    if path.endswith(("/activities", "/commits")):
        return {"values": [], "isLastPage": True, "size": 0, "start": 0, "limit": 25}
    if path.endswith(("/default-branch", "/branches/default")):
        return {"id": "refs/heads/main", "displayId": "main"}
    return None


def _gitea(_verb, path, query, _headers):
    path = path.removeprefix("/api/v1")
    # (A list's pages end with an empty one, as Gitea's do.)
    if re.search(r"(^|&)page=([2-9]|\d\d)", query):
        return []
    repo = {"id": 3, "name": "r", "full_name": "o/r", "default_branch": "main"}
    if path == "/repos/o/r":
        return repo
    if path == "/repos/o/r/pulls/1":
        return {"id": 11, "number": 1, "title": "Subtract", "body": "Changes add.", "state": "open",
                "user": {"login": "person"}, "labels": [], "merge_base": BASE_SHA,
                "html_url": "https://git.example.com:3000/o/r/pulls/1",
                "head": {"ref": "feature", "sha": HEAD_SHA, "repo": repo, "label": "feature"},
                "base": {"ref": "main", "sha": BASE_SHA, "repo": repo, "label": "main"}}
    if path == "/repos/o/r/pulls/1.diff":
        return UNIFIED
    if path == "/repos/o/r/pulls/1/files":
        return [{"filename": "calc.py", "status": "changed", "additions": 1, "deletions": 1,
                 "changes": 2}]
    if path == "/repos/o/r/pulls/1/commits":
        return [{"sha": HEAD_SHA, "html_url": "https://git.example.com:3000/o/r/commit/a",
                 "commit": {"message": "Subtract"}, "created": WHEN}]
    if path == "/repos/o/r/raw/calc.py":
        return NEW_CALC if HEAD_SHA in query else OLD_CALC
    if path == "/repos/o/r/languages":
        return {"Python": 100}
    return [] if path.endswith(("/comments", "/labels", "/reviews")) else None


# The resources of Azure DevOps' git service that pr-agent uses: their ids, as its client asks for
# them, and their routes.
AZURE = {"01a46dea-7d46-4d40-bc84-319e7c260d99": "pullRequests/{pullRequestId}",
         "9946fd70-0d40-406e-b686-b4744cbbcc37":
             "repositories/{repositoryId}/pullRequests/{pullRequestId}",
         "fb93c0db-47ed-4a31-8c20-47552878fb44": "repositories/{repositoryId}/items/{*path}",
         "52823034-34a8-4576-922c-8d8b77e9e4c4":
             "repositories/{repositoryId}/pullRequests/{pullRequestId}/commits",
         "5bf884f5-3e07-42e9-afb8-1b872267bf16":
             "repositories/{repositoryId}/commits/{commitId}/changes",
         "4216bdcf-b6b1-4d59-8b82-c34cc183fc8b":
             "repositories/{repositoryId}/pullRequests/{pullRequestId}/iterations/{iterationId}/changes",
         "d43911ee-6958-46b0-a42b-8445b8a0d004":
             "repositories/{repositoryId}/pullRequests/{pullRequestId}/iterations/{iterationId}",
         "f22387e3-984e-4c52-9c6d-fbb8f14c812d":
             "repositories/{repositoryId}/pullRequests/{pullRequestId}/labels/{labelIdOrName}",
         "965a3ec7-5ed8-455a-bdcb-835a5ea7fe7b":
             "repositories/{repositoryId}/pullRequests/{pullRequestId}/threads/{threadId}/comments"
             "/{commentId}",
         "ab6e2e5d-a0b7-4153-b64a-a4efe0d49449":
             "repositories/{repositoryId}/pullRequests/{pullRequestId}/threads/{threadId}",
         "0a637fcc-5370-4ce8-b0e8-98091f5f9482":
             "repositories/{repositoryId}/pullRequests/{pullRequestId}/workitems",
         "225f7195-f9c7-4d14-ab28-a83f7ff77e1f": "repositories/{repositoryId}"}


def _azure(verb, path, query, _headers):
    path = path.removeprefix("/org")
    many = lambda rows: {"count": len(rows), "value": rows}
    if verb == "OPTIONS":
        area = {"minVersion": "1.0", "maxVersion": "7.2", "releasedVersion": "7.1"}
        return many([{"id": "e81700f7-3be2-46de-8624-2eb35882fcaa", "area": "Location",
                      "resourceName": "ResourceAreas", "routeTemplate": "_apis/{resource}/{areaId}",
                      "resourceVersion": 1, **area},
                     *({"id": k, "area": "git", "resourceName": "x", "resourceVersion": 2,
                        "routeTemplate": "{project}/_apis/git/" + v, **area}
                       for k, v in AZURE.items())])
    if path.lower() == "/_apis/resourceareas":
        return many([{"id": i, "name": n, "locationUrl": "https://dev.azure.com/org"} for i, n in (
            ("4e080c62-fa21-4fbc-8fef-2a10a2b38049", "git"),
            ("5264459e-e5e0-4bd8-b118-0985e68a4ec5", "wit"))])
    path = path.removeprefix("/proj/_apis/git/")
    head, base = {"commitId": HEAD_SHA}, {"commitId": BASE_SHA}
    if path.endswith("ullRequests/1"):
        return {"pullRequestId": 1, "title": "Subtract", "description": "Changes add.",
                "status": "active", "sourceRefName": "refs/heads/feature",
                "targetRefName": "refs/heads/main", "lastMergeCommit": head,
                "lastMergeSourceCommit": head, "lastMergeTargetCommit": base,
                "createdBy": {"displayName": "person", "id": "1"},
                "repository": {"id": "r", "name": "repo", "url": "https://dev.azure.com/org",
                               "project": {"id": "p", "name": "proj"}}}
    if path.endswith("/iterations"):
        return many([{"id": 1, "sourceRefCommit": head, "commonRefCommit": base,
                      "targetRefCommit": base}])
    change = {"changeType": "edit", "item": {"path": "/calc.py", "gitObjectType": "blob"}}
    if path.endswith("/iterations/1/changes"):
        return {"changeEntries": [{"changeId": 1, "changeTrackingId": 1, **change}]}
    if path.endswith(f"/commits/{HEAD_SHA}/changes"):
        return {"changeCounts": {"Edit": 1}, "changes": [change]}
    if path.endswith("/commits"):
        return many([{**head, "comment": "Subtract", "url": "https://dev.azure.com/org/c"}])
    if path.endswith("/items") and "recursionlevel=full" in query.lower():
        return many([{"objectId": "e" * 40, "path": "/", "gitObjectType": "tree"},
                     {"objectId": "d" * 40, "path": "/calc.py", "gitObjectType": "blob"}])
    if "/items" in path:
        if "calc.py" not in query and "calc.py" not in path:
            return None
        return {"objectId": "d" * 40, "path": "/calc.py", "gitObjectType": "blob",
                "content": NEW_CALC if HEAD_SHA in query else OLD_CALC}
    if path.endswith("/repositories/repo"):
        return {"id": "r", "name": "repo", "defaultBranch": "refs/heads/main"}
    return many([]) if path.endswith(("/threads", "/labels", "/workitems")) else None


def _codecommit(_verb, _path, _query, headers):
    call = headers["X-Amz-Target"].split(".")[-1]
    if call == "GetPullRequest":
        return {"pullRequest": {"pullRequestId": "1", "title": "Subtract",
                                "description": "Changes add.", "pullRequestStatus": "OPEN",
                                "authorArn": "arn:aws:iam::1:user/person",
                                "pullRequestTargets": [{
                                    "repositoryName": "r", "sourceCommit": HEAD_SHA,
                                    "sourceReference": "refs/heads/feature",
                                    "destinationCommit": BASE_SHA, "mergeBase": BASE_SHA,
                                    "destinationReference": "refs/heads/main"}]}}
    if call == "GetDifferences":
        return {"differences": [{"changeType": "M",
                                 "beforeBlob": {"blobId": "b1", "path": "calc.py", "mode": "100644"},
                                 "afterBlob": {"blobId": "b2", "path": "calc.py",
                                               "mode": "100644"}}]}
    if call == "GetFile" and "calc.py" not in headers["X-Stand-In-Body"]:
        return None
    if call == "GetFile":
        return {"commitId": HEAD_SHA, "blobId": "b", "filePath": "calc.py", "fileMode": "NORMAL",
                "fileSize": 9, "fileContent": base64.b64encode(
                    (OLD_CALC if BASE_SHA in headers["X-Stand-In-Body"] else NEW_CALC).encode()
                ).decode()}
    return {} if call.startswith(("Get", "List", "Describe")) else None


# Returns: What a Bitbucket Data Center or cloud write is answered with.
def _made(_path, body):
    return {"id": 99, "version": 1, **(body if isinstance(body, dict) else {}),
            "links": {"html": {"href": "https://bitbucket.org/c/99"}}}


def _azure_made(path, body):
    said = {"id": 99, "status": "active", "comments": [{"id": 1, "content": "x"}]}
    return {**said, **(body if isinstance(body, dict) else {})}


# Each host: its page, the person's accounts, the name it is reached by (and its port), whether that
# name is their own server's, its reads, and how its token is carried.
HOSTS = {
    "gitlab": SimpleNamespace(
        url="https://gitlab.com/g/p/-/merge_requests/1", at="gitlab.com", port=443, own=False,
        saved={"GITLAB_TOKEN": SECRET}, reads=_gitlab("https://gitlab.com"), made=None,
        signed=f"Bearer {SECRET}", comment=r"/api/v4/projects/(7|g/p)/merge_requests/1/(notes|discussions)(/\d+)?"),
    "gitlab-own": SimpleNamespace(
        url="https://git.example.com:8443/g/p/-/merge_requests/1", at="git.example.com", port=8443,
        own=True, saved={"GITLAB_TOKEN": SECRET, "GITLAB_HOST": "git.example.com",
                         "GITLAB_PORT": "8443"},
        reads=_gitlab("https://git.example.com:8443"), made=None, signed=f"Bearer {SECRET}",
        comment=r"/api/v4/projects/(7|g/p)/merge_requests/1/(notes|discussions)(/\d+)?"),
    "bitbucket": SimpleNamespace(
        url="https://bitbucket.org/w/r/pull-requests/1", at="api.bitbucket.org", port=443, own=False,
        saved={"BITBUCKET_TOKEN": SECRET, "BITBUCKET_USERNAME": "person@example.invalid"},
        reads=_bitbucket_cloud, made=_made,
        signed="Basic " + base64.b64encode(f"person@example.invalid:{SECRET}".encode()).decode(),
        comment=r"/2.0/repositories/w/r/pullrequests/1/comments(/\d+)?"),
    "bitbucket-server": SimpleNamespace(
        url="https://bitbucket.example.com:8443/projects/P/repos/r/pull-requests/1",
        at="bitbucket.example.com", port=8443, own=True,
        saved={"BITBUCKET_TOKEN": SECRET, "BITBUCKET_HOST": "bitbucket.example.com",
               "BITBUCKET_PORT": "8443"}, reads=_bitbucket_server, made=_made,
        signed=f"Bearer {SECRET}",
        comment=r"/rest/api/(1.0|latest)/projects/P/repos/r/pull-requests/1/comments(/\d+)?"),
    "gitea": SimpleNamespace(
        url="https://git.example.com:3000/o/r/pulls/1", at="git.example.com", port=3000, own=True,
        saved={"GITEA_URL": "https://git.example.com:3000", "GITEA_TOKEN": SECRET}, reads=_gitea,
        made=None, signed=f"token {SECRET}", comment=r"/api/v1/repos/o/r/issues/(1/comments|comments/\d+)"),
    "azure": SimpleNamespace(
        url="https://dev.azure.com/org/proj/_git/repo/pullrequest/1", at="dev.azure.com", port=443,
        own=True, saved={"AZURE_DEVOPS_ORG_URL": "https://dev.azure.com/org",
                         "AZURE_DEVOPS_PAT": SECRET}, reads=_azure, made=_azure_made,
        signed="Basic " + base64.b64encode(f":{SECRET}".encode()).decode(),
        comment=r"/org/proj/_apis/git/repositories/repo/pullRequests/1/threads.*"),
}


# Reviews the pull request of ``name`` jailed, on its stand-in, the person answering each question
# with ``choice`` (_run_github). ``more`` are more lines of the task.
# Returns: (its Outcome, the stand-in, the questions, the hosts reached, what posts.json holds).
def _review(tmp_path, monkeypatch, name: str, choice: int, more: str = "", *, files=None,
            trust: bool = True):
    h = HOSTS[name]
    certs = _test_certs(tmp_path, tuple(x.at for x in HOSTS.values()))
    server = _host(certs, h.reads, h.made)
    port = server.server_address[1]
    try:
        outcome, _hub, asked, reached = _run_github(
            tmp_path, monkeypatch, f"command: --pr_url={h.url} review\n{more}", choice,
            saved=h.saved, point="pull-request", files=files, trust=trust,
            servers=None if h.own else {h.at: port}, named={h.at: port} if h.own else None)
    finally:
        server.shutdown()
        server.server_close()
    posts = tmp_path / "out" / "posts.json"
    return outcome, server, asked, reached, (
        json.loads(posts.read_text(encoding="utf-8"))["writes"] if posts.is_file() else [])


# The review on each host, the person saying yes: the change read on their account there, each write
# reaching the host as it was shown to them, its review among them.
@needs_jail
@pytest.mark.parametrize("name", list(HOSTS))
def test_its_review_is_posted_on_each_host_on_the_persons_yes(tmp_path, monkeypatch, name):
    h = HOSTS[name]
    outcome, server, asked, reached, writes = _review(tmp_path, monkeypatch, name, 0)
    missed = [(a["verb"], a["path"], a["query"]) for a in server.asked if a.get("found") is False]
    assert outcome.status == "completed", (outcome.detail[-3000:], missed)
    assert reached == [f"{h.at}:{h.port}"], reached
    assert {a["auth"] for a in server.asked if a["auth"]} == {h.signed}
    # Its model saw the change, never the person's token.
    sent = json.dumps([s["body"] for s in ScriptedModel.seen])
    assert "return a - b" in sent, missed
    assert SECRET not in sent
    assert writes and all(w["decision"] == "posted" for w in writes), (writes, missed)
    got = _written(server)
    assert [g["verb"] for g in got] == [w["verb"] for w in writes]
    review = [g for g in got if re.fullmatch(h.comment, g["path"])
              and "Wrong operator" in json.dumps(g["body"])]
    assert review, ([(g["verb"], g["path"]) for g in got], missed)
    # Each was shown to them first, whole, and the review's own words among them.
    assert len(asked) == len(writes)
    assert any("Wrong operator" in q and h.url in q for q in asked), asked


# The same with their no: nothing reaches the host, and what it would have posted is in its outputs.
@needs_jail
@pytest.mark.parametrize("name", list(HOSTS))
def test_nothing_reaches_a_host_the_person_says_no_to(tmp_path, monkeypatch, name):
    outcome, server, asked, _reached, writes = _review(tmp_path, monkeypatch, name, 1)
    assert outcome.status == "completed", outcome
    assert "held back" in outcome.detail and "you said no" in outcome.detail, outcome.detail
    assert _written(server) == []
    assert writes and all(w["decision"] == "declined" for w in writes)
    assert len(asked) == len(writes)
    assert "Wrong operator" in (tmp_path / "out" / "posts.md").read_text(encoding="utf-8")


# A dry run ("post: no") asks nothing and sends nothing; its review is written.
@needs_jail
def test_a_dry_run_on_a_code_host_asks_and_posts_nothing(tmp_path, monkeypatch):
    outcome, server, asked, _reached, writes = _review(tmp_path, monkeypatch, "gitlab", 0,
                                                       "post: no\n")
    assert outcome.status == "completed", outcome
    assert asked == [] and _written(server) == []
    assert writes and {w["decision"] for w in writes} == {"dry-run"}


# Their own GitLab server with a certificate from their own authority, given in their account: trusted
# by the run for that, and refused without it.
@needs_jail
@pytest.mark.parametrize("given", (True, False))
def test_a_servers_own_certificate_authority_is_the_accounts(tmp_path, monkeypatch, given):
    certs = _test_certs(tmp_path, tuple(x.at for x in HOSTS.values()))
    files = {"GITLAB_CA_FILE": (certs / "ca.pem").read_text(encoding="utf-8")} if given else {}
    outcome, server, _asked, _reached, writes = _review(
        tmp_path, monkeypatch, "gitlab-own", 0, files=files, trust=False)
    assert (outcome.status == "completed" and bool(writes)) is given, outcome
    assert bool(server.asked) is given


# A CodeCommit pull request on the person's AWS keys, which sign each request and are never sent.
@needs_jail
@pytest.mark.parametrize("choice", (0, 1))
def test_its_review_on_codecommit(tmp_path, monkeypatch, choice):
    at = "codecommit.us-east-1.amazonaws.com"
    certs = _test_certs(tmp_path, (at,))

    # Its reads, told from its writes by the operation its header names.
    def is_read(verb, headers):
        return bool(re.search(r"\.(Get|List|Describe)\w+$", headers.get("X-Amz-Target", "") or ""))

    server = _host(certs, _codecommit, lambda _p, _b: {"comment": {"commentId": "c"}}, is_read)
    try:
        outcome, _hub, asked, reached = _run_github(
            tmp_path, monkeypatch, "command: --pr_url=https://us-east-1.console.aws.amazon.com/"
            "codesuite/codecommit/repositories/r/pull-requests/1 review\n", choice,
            saved={"AWS_ACCESS_KEY_ID": "AKIASTANDIN", "AWS_SECRET_ACCESS_KEY": SECRET},
            point="pull-request", servers={at: server.server_address[1]})
    finally:
        server.shutdown()
        server.server_close()
    assert outcome.status == "completed", outcome
    assert reached == [f"{at}:443"], reached
    assert all("AKIASTANDIN" in a["auth"] and SECRET not in json.dumps(a) for a in server.asked)
    writes = json.loads((tmp_path / "out" / "posts.json").read_text(encoding="utf-8"))["writes"]
    got = [a["call"].split(".")[-1] for a in _written(server)]
    assert any("Wrong operator" in q for q in asked) and len(asked) == len(writes), (
        asked, writes, got, [a["call"] for a in server.asked], outcome.detail[-3000:])
    assert ("PostCommentForPullRequest" in got) is (choice == 0) and (not got) is (choice == 1), got


# What the stand-in Gerrit does with a command over ssh: its git reads one repository; `gerrit query`
# gives the change with no comments; `gerrit review` is kept in ``log`` (each command is).
GERRIT = """
import json, os, shlex, subprocess, sys
said = os.environ.get("SSH_ORIGINAL_COMMAND", "")
with open({log!r}, "a") as fh:
    fh.write(json.dumps(said) + "\\n")
words = shlex.split(said)
if words[0] == "git-upload-pack":
    assert words[1] == "/demo"
    sys.exit(subprocess.call(["git", "upload-pack", {repo!r}]))
if words[:2] == ["gerrit", "query"]:
    print(json.dumps({{"currentPatchSet": {{"comments": []}}}}))
"""


# A Gerrit change, on a real ssh server on loopback standing in for the person's: fetched with their
# key through the run's way out, its review message sent over ssh on their yes alone, and the
# server's host key kept from the first run on, so that another server there is refused.
@needs_jail
@pytest.mark.skipif(sys.platform != "linux" or not Path("/usr/sbin/sshd").exists(),
                    reason="needs OpenSSH's server")
def test_its_review_of_a_gerrit_change(tmp_path, monkeypatch):
    repo, log = tmp_path / "demo.git", tmp_path / "gerrit.log"
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for text, message in ((OLD_CALC, "Add"), (NEW_CALC, "Subtract")):
        (repo / "calc.py").write_text(text, encoding="utf-8")
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", message], check=True)
    subprocess.run([*git, "update-ref", "refs/changes/01/1/1", "HEAD"], check=True)
    subprocess.run([*git, "reset", "-q", "--hard", "HEAD~1"], check=True)
    for name in ("host", "other", "mine"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f",
                        str(tmp_path / name)], check=True)
    script = tmp_path / "gerrit.py"
    script.write_text(GERRIT.format(log=str(log), repo=str(repo)), encoding="utf-8")

    # Serves it with the host key ``key`` on a free port of loopback.
    def sshd(key: str):
        import socket

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        conf = tmp_path / f"sshd-{key}"
        conf.write_text(
            f"ListenAddress 127.0.0.1:{port}\nHostKey {tmp_path / key}\nPidFile none\n"
            f"AuthorizedKeysFile {tmp_path / 'mine.pub'}\nStrictModes no\nUsePAM no\n"
            f"PasswordAuthentication no\nForceCommand {sys.executable} -I {script}\n",
            encoding="utf-8")
        proc = subprocess.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", str(conf)],
                                stderr=subprocess.PIPE, text=True)
        for line in proc.stderr:
            if "listening on" in line:
                break
        threading.Thread(target=proc.stderr.read, daemon=True).start()
        return proc, port

    saved = {"GERRIT_URL": "ssh://gerrit.example.com:29418", "GERRIT_USER": getpass.getuser()}
    files = {"GERRIT_SSH_KEY_FILE": (tmp_path / "mine").read_text(encoding="utf-8")}

    # One review of the change, on the server with host key ``key``.
    def review(choice: int, key: str = "host", page: str = "demo:refs/changes/01/1/1"):
        shutil.rmtree(tmp_path / "out", ignore_errors=True)
        shutil.rmtree(tmp_path / "scratch", ignore_errors=True)
        log.write_text("", encoding="utf-8")
        proc, port = sshd(key)
        try:
            outcome, _hub, asked, reached = _run_github(
                tmp_path, monkeypatch, f"command: --pr_url={page} review\n", choice,
                saved=saved, files=files, point="pull-request",
                named={"gerrit.example.com": port})
        finally:
            proc.terminate()
            proc.wait(10)
        said = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        return outcome, asked, reached, said

    outcome, asked, reached, said = review(1)
    assert outcome.status == "completed", outcome
    assert reached == ["gerrit.example.com:29418"], reached
    assert "return a - b" in json.dumps([s["body"] for s in ScriptedModel.seen])
    assert asked and any("Wrong operator" in q for q in asked)
    assert said and not [s for s in said if s.startswith("gerrit review")], said
    assert list((tmp_path / "home" / "gerrit").glob("known_hosts"))
    # (By its page's address too, and posted on their yes.)
    outcome, asked, _reached, said = review(
        0, page="https://gerrit.example.com/c/demo/+/1/1")
    assert outcome.status == "completed", outcome
    posted = [s for s in said if s.startswith("gerrit review")]
    assert len(posted) == len(asked) and any("Wrong operator" in p for p in posted), said
    assert posted[-1].endswith("1,1"), posted
    # Another server at that address has another host key: refused before anything is sent.
    outcome, _asked, _reached, said = review(0, key="other")
    assert outcome.status != "completed" and said == [], (outcome, said)


# What each write is called when the person is asked, and the text they read.
def test_what_a_write_on_a_code_host_is_called():
    import importlib.util

    at = _entry().adapter_dir / "shim" / "haskap_pr_agent_hosts.py"
    spec = importlib.util.spec_from_file_location("haskap_pr_agent_hosts", at)
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    said = shim.describe
    assert said("POST", "/api/v4/projects/7/merge_requests/1/notes", {"body": "Hi"}) == (
        "a comment", "Hi")
    assert said("PUT", "/api/v4/projects/7/merge_requests/1/notes/9", {"body": "Hi"})[0] == (
        "a change to its earlier comment")
    assert said("DELETE", "/api/v1/repos/o/r/issues/comments/9", None)[0] == (
        "removing its earlier comment")
    assert said("PUT", "/api/v4/projects/7/merge_requests/1", {"title": "T", "description": "D"}) == (
        "the pull request's title and description", "Title: T\n\nD")
    what, text = said("POST", "/api/v4/projects/7/merge_requests/1/discussions", {
        "body": "Fix", "position": {"new_path": "a.py", "new_line": 3}})
    assert (what, text) == ("an inline comment", "a.py:3\n\nFix")
    what, text = said("PUT", "/api/v4/projects/7/repository/files/CHANGELOG.md", {
        "branch": "feature", "content": "New", "commit_message": "Update"})
    assert what == "a commit to CHANGELOG.md on feature" and "New" in text and "Update" in text
    assert said("PUT", "/api/v1/repos/o/r/issues/1/labels", {"labels": ["bug"]}) == (
        "its labels", "Labels: bug")
    # An address none of them names is shown as it is, with all it sends.
    assert said("POST", "/x/y", {"a": 1}) == ("POST /x/y", '{\n "a": 1\n}')


# Which pages the entry point takes, on which of the person's hosts, and how each is signed in.
def test_the_hosts_a_page_may_be_on():
    from adapters.pr_agent_adapter.runner import code_host

    for h in HOSTS.values():
        _provider, _url, hosts, env = code_host(h.url, dict(h.saved))
        assert (h.at in hosts) is not h.own, (h.url, hosts)
        assert any(SECRET in v or "Basic" in v or len(v) > 40 for v in env.values()), env
    # A page on another server than the one connected, or that only starts like it.
    for url, saved in (
            ("https://evil.example/g/p/-/merge_requests/1", HOSTS["gitlab"].saved),
            ("https://git.example.com/g/p/-/merge_requests/1", HOSTS["gitlab-own"].saved),
            ("https://gitlab.com.evil.example/g/p/-/merge_requests/1", HOSTS["gitlab"].saved),
            ("https://gitlab.com@evil.example/g/p/-/merge_requests/1", HOSTS["gitlab"].saved),
            ("https://evil.example/w/r/pull-requests/1", HOSTS["bitbucket"].saved),
            ("https://git.example.com:3000.evil.example/o/r/pulls/1", HOSTS["gitea"].saved),
            ("https://git.example.com/o/r/pulls/1", HOSTS["gitea"].saved),
            ("https://dev.azure.com/organisation/proj/_git/repo/pullrequest/1",
             HOSTS["azure"].saved),
            ("https://gerrit.evil.example/c/demo/+/1/1", {
                "GERRIT_URL": "ssh://gerrit.example.com:29418", "GERRIT_USER": "me"}),
            ("https://github.com/o/r/pull/1", {}), ("not a page", {})):
        with pytest.raises(ValueError):
            code_host(url, dict(saved))
    # With no account there, it says which to connect.
    for h, whose in (("gitlab", "GitLab"), ("bitbucket", "Bitbucket"), ("gitea", "Gitea"),
                     ("azure", "Azure DevOps")):
        with pytest.raises(ValueError, match=whose):
            code_host(HOSTS[h].url, {})
