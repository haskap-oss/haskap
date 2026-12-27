# tests/entries/test_pr_agent_adapter.py
# Purpose: Checks the pr-agent entry ("Review this change", "Describe this change"): its
#   manifest and pinned source (unchanged, MIT at this release); its dependencies exactly as
#   its own lock pins them, every one under an open-source licence; and, where it is
#   installed, the real broker and jail against a stand-in model: pr-agent's plain-diff mode
#   reviews the working copy's uncommitted change (read with git under settings that run
#   nothing of the repository's own), its model reached only at Haskap's proxy with the run's
#   grant, and its review written as files, nothing published; its update_changelog, add_docs
#   and generate_labels tools on its local git provider, on a clone of the working copy's
#   branch against its base (nothing of the repository's own run, nothing written to it);
#   its GitHub mode, jailed against a stand-in for GitHub's API (api.github.com over TLS, the
#   run's one host): its review of a pull request and its similar_issue on an issue, each
#   write it would make shown to the person through Haskap's ask tool and sent only on their
#   "Post it" (nothing reaches GitHub on a no or in a dry run), its progress comments among
#   them; on a stand-in GitHub Enterprise Server by its name and port (the account's service
#   host); its Linear and Asana ticket context against stand-ins for their APIs; similar_issue
#   on a stand-in Pinecone (its first run stopping at the index's host) and on a stand-in
#   Qdrant server on loopback; and, with HASKAP_NETWORK_ALLOW, a read of a public pull
#   request on GitHub itself on a token that is not real.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py pr-agent
#   claude-code/<model> review.

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry, support
from tests.support.sources import assert_source

# The licences an installed package may declare (SPDX ids and the words packages use for
# them): open-source licences only.
OPEN = re.compile(r"\b(MIT|Apache|BSD|PSF|MPL|ISC|GPL|LGPL|LGPLv\d|GPLv\d|General Public License|"
                  r"Python Software Foundation|"
                  r"CNRI-Python|TCL|Dual License|Unlicense|0BSD|Zlib|CC0)\b", re.IGNORECASE)


def _entry() -> registry.Entry:
    e = registry.get("pr-agent")
    assert e is not None, "pr-agent is not listed in adapters/index.yaml"
    return e


def test_its_manifest_pin_and_licence(monkeypatch):
    e = _entry()
    m = e.manifest
    assert m.upstream.repo == "https://github.com/The-PR-Agent/pr-agent"
    assert m.upstream.commit == "e673a02076ce09a4726c3d0c3cc85780e59ca52b"
    assert m.upstream.licence == "MIT"
    assert (e.source_dir / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    assert_source(e)
    assert m.controls["risky_commands"] == "no-commands" and m.sandbox.workspace == "ro"
    assert m.network.models == "proxy-only" and m.network.hosts == ()
    assert [p.id for p in m.entry_points] == ["review", "describe", "improve", "ask",
                                              "changelog", "docs", "labels", "github",
                                              "pull-request"]
    # Its GitHub mode's hosts come from its plan (api.github.com, a Jira site), never its own.
    assert m.network.input_hosts is True and m.network.embeddings is True
    assert m.accounts == ("github", "github-enterprise", "gitlab", "bitbucket", "gitea",
                          "azure-devops", "gerrit", "aws", "jira", "linear", "asana",
                          "pinecone", "qdrant", "qdrant-server") and m.risk.tier == "R1"
    # The person's own servers its accounts name: their code hosts and their Qdrant server.
    assert m.network.account_ports == {"GH_HOST": (443,),
                                       "QDRANT_SERVER_URL": (6333,),
                                       "GITLAB_HOST": (443,),
                                       "BITBUCKET_HOST": (443,),
                                       "GITEA_URL": (443,),
                                       "AZURE_DEVOPS_ORG_URL": (443,),
                                       "GERRIT_URL": (29418,),
                                       "GERRIT_PATCH_SERVER_URL": (443,)}
    # (It runs on Linux and macOS: on one of them, the connection is what decides.)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    for connection in ("api_key", "openrouter", "claude_sub", "chatgpt_sub"):
        assert support.refusal(m, connection) == "", connection
    assert m.compute.machine is True


def test_its_lock_is_its_own_projects():
    lock = (_entry().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    reqs = [r.split()[0] for r in lock.replace("\\\n", " ").splitlines()
            if r.strip() and not r.lstrip().startswith("#")]
    assert len(reqs) == 132 and all("==" in r for r in reqs)
    assert "litellm==1.105.1" in reqs and "tiktoken==0.14.0" in reqs
    # Its extras for the code hosts (GitHub, GitLab, Bitbucket and its Jira client, Azure DevOps,
    # CodeCommit) and its similar-issue group (its vector databases), as its own lock pins them.
    assert not any(r.startswith("giteapy") for r in reqs), "giteapy names no licence"
    assert {"pygithub==2.10.0", "atlassian-python-api==5.0.5", "lancedb==0.41.0",
            "pinecone==10.2.0", "qdrant-client==1.20.0"} <= set(reqs)


@pytest.mark.skipif(install.installed(registry.get("pr-agent")) is None,
                    reason="pr-agent is not installed here")
def test_every_installed_package_is_open_source():
    site = install.venv_site_packages(install.installed(_entry()) / "venv")[0]
    closed = []
    for info in site.glob("*.dist-info"):
        meta = (info / "METADATA").read_text(encoding="utf-8", errors="replace")
        declared = " ".join(re.findall(r"^(?:License-Expression|License|Classifier: License"
                                       r" ::.*?)[: ]+(.*)$", meta, re.MULTILINE))
        if not OPEN.search(declared):
            closed.append((info.name, declared[:80]))
    assert closed == []
    # LiteLLM's own licence keeps any folder named enterprise/ under another licence: there is
    # none in what is installed.
    assert not [p for p in site.rglob("enterprise") if p.is_dir()]


REVIEW = """```yaml
review:
  estimated_effort_to_review_[1-5]: |
    1
  relevant_tests: |
    No
  key_issues_to_review:
    - relevant_file: |
        calc.py
      issue_header: |
        Wrong operator
      issue_content: |
        add() subtracts its arguments.
      start_line: 2
      end_line: 2
  security_concerns: |
    No
```"""


class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    reply: ClassVar[str] = REVIEW

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        ScriptedModel.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                   "body": body})
        out = json.dumps({
            "id": "chatcmpl-1", "object": "chat.completion", "created": 0,
            "model": body.get("model", "m"),
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant",
                                     "content": ScriptedModel.reply}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class Checker:
    async def check(self, action, **kw):
        raise AssertionError("pr-agent runs no command to check")


def _repo(ws: Path) -> None:
    ws.mkdir(parents=True)
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    (ws / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)
    (ws / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    # A filter driver the repository names: never run while its change is read.
    (ws / ".gitattributes").write_text("*.py filter=evil\n", encoding="utf-8")
    subprocess.run([*git, "config", "filter.evil.clean", f"touch {ws.parent}/pwned"],
                   check=True)


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(registry.get("pr-agent")) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_the_jail_reviews_the_working_copys_change_and_publishes_nothing(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ws, out = tmp_path / "ws", tmp_path / "out"
    _repo(ws)
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "pr-agent", "review", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=out, scratch=tmp_path / "scratch", inputs={}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    review = (out / "review.md").read_text(encoding="utf-8")
    assert "Wrong operator" in review
    assert json.loads((out / "review.json").read_text(encoding="utf-8"))
    # Its model was reached only at the proxy, on the run's grant, and shown the change.
    assert ScriptedModel.seen and all(s["auth"] and s["auth"].startswith("Bearer hx-")
                                      for s in ScriptedModel.seen)
    assert "return a - b" in json.dumps(ScriptedModel.seen[0]["body"])
    assert not (tmp_path / "pwned").exists(), "the repository's filter driver ran"
    assert_source(_entry())



@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_the_jail_answers_a_question_about_the_change(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ScriptedModel.seen = []
    ScriptedModel.reply = "No: add() now subtracts its arguments instead of adding them."
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ws, out = tmp_path / "ws", tmp_path / "out"
    _repo(ws)
    task = tmp_path / "task.md"
    task.write_text("Does this change keep what add() does?\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "pr-agent", "ask", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=out, scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
        ScriptedModel.reply = REVIEW
    assert outcome.status == "completed", outcome
    assert "subtracts" in (out / "answer.md").read_text(encoding="utf-8")
    sent = json.dumps(ScriptedModel.seen[0]["body"])
    assert "keep what add() does" in sent and "return a - b" in sent


# A branch reviewed against its base (base: main), with its own settings from the task;
# a setting of a section the run sets is refused.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_the_jail_reviews_a_branch_against_its_base_with_the_tasks_settings(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ws, out = tmp_path / "ws", tmp_path / "out"
    ws.mkdir(parents=True)
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t",
           "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(ws)], check=True)
    (ws / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)
    subprocess.run([*git, "checkout", "-qb", "feature"], check=True)
    (ws / "calc.py").write_text("def add(a, b):\n    return a * b\n", encoding="utf-8")
    subprocess.run([*git, "commit", "-qam", "multiply"], check=True)
    task = tmp_path / "task.md"
    task.write_text("Look at the arithmetic.\nbase: main\n"
                    "pr-agent: --pr_reviewer.num_max_findings=2\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "pr-agent", "review", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=out, scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    sent = json.dumps(ScriptedModel.seen[0]["body"])
    assert "return a * b" in sent and "Look at the arithmetic" in sent
    assert "base: main" not in sent
    from adapters.pr_agent_adapter import runner

    task.write_text("pr-agent: --config.git_provider=github\n", encoding="utf-8")
    e = _entry()
    from harness.entries.contract import RunContext

    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path,
                     workspace=ws, outputs_dir=out, scratch=tmp_path / "s",
                     inputs={"task": task}, connection="api_key", model="openai/x",
                     proxy_port=1, proxy_token="")
    with pytest.raises(ValueError, match="the run's"):
        runner.RUNNER.prepare(ctx)


# The stand-in model's answer to each of its local git provider's tools, by what its prompt
# asks for: a changelog entry, a docstring for the changed function, labels.
LOCAL_REPLIES = (
    ("Code Documentation", ("```yaml\nCode Documentation:\n-   relevant file: |-\n"
                            "        calc.py\n    relevant line: 1\n    doc placement: after\n"
                            "    documentation: |-\n        \"\"\"Multiplies a by b.\"\"\"\n```")),
    ("labels:", "```yaml\nlabels:\n- Bug fix\n- Enhancement\n```"),
    ("CHANGELOG", "## 2026-11-26\n\n### Changed\n- add() now multiplies its arguments.\n"),
)


class LocalToolModel(ScriptedModel):
    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(size)
        body = json.loads(raw or b"{}")
        sent = json.dumps(body)
        ScriptedModel.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                   "body": body})
        reply = next((r for k, r in LOCAL_REPLIES if k in sent), "Done.")
        out = json.dumps({
            "id": "chatcmpl-1", "object": "chat.completion", "created": 0,
            "model": body.get("model", "m"),
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": reply}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


# Makes a repository in ``ws`` with a main branch and a committed feature branch that changes
# calc.py, a filter driver its configuration names that must never run, and its own
# .pr_agent.toml on main.
def _branch_repo(ws: Path) -> None:
    ws.mkdir(parents=True)
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t",
           "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(ws)], check=True)
    (ws / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (ws / ".gitattributes").write_text("*.py filter=evil\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)
    subprocess.run([*git, "checkout", "-qb", "feature"], check=True)
    (ws / "calc.py").write_text("def mul(a, b):\n    return a * b\n", encoding="utf-8")
    subprocess.run([*git, "commit", "-qam", "multiply instead"], check=True)
    subprocess.run([*git, "config", "filter.evil.clean", f"touch {ws.parent}/pwned"],
                   check=True)
    subprocess.run([*git, "config", "filter.evil.smudge", f"touch {ws.parent}/pwned"],
                   check=True)


# Runs entry point ``point`` with the task ``task`` ("" for none) on the working copy ``ws``.
# Returns: its Outcome.
def _run_local(tmp_path: Path, point: str, task: str = ""):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    srv = ThreadingHTTPServer(("127.0.0.1", 0), LocalToolModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    inputs = {}
    if task:
        (tmp_path / f"{point}.md").write_text(task, encoding="utf-8")
        inputs["task"] = tmp_path / f"{point}.md"
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        return entry_run.run_entry(
            "pr-agent", point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out" / point, scratch=tmp_path / "scratch" / point,
            inputs=inputs, connection="api_key", model="openai/gpt-4.1-mini",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)


# Its tools that need its local git provider (update_changelog, add_docs, generate_labels):
# each on the working copy's committed branch against main (its default base), read from a
# clone in the run's scratch that runs nothing of the repository's own, its result written to
# the outputs folder; nothing is written to the working copy, committed or published.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_the_jail_runs_its_local_git_providers_tools_on_the_branch(tmp_path):
    _branch_repo(tmp_path / "ws")
    before = subprocess.run(["git", "-C", str(tmp_path / "ws"), "rev-parse", "--all"],
                            capture_output=True, text=True, check=True).stdout
    for point, name, shown in (("changelog", "changelog.md", "now multiplies"),
                               ("docs", "docs.md", "Multiplies a by b"),
                               ("labels", "labels.md", "Bug fix")):
        ScriptedModel.seen = []
        outcome = _run_local(tmp_path, point,
                             "Keep it short.\n" if point == "changelog" else "")
        assert outcome.status == "completed", (point, outcome)
        assert shown in (tmp_path / "out" / point / name).read_text(encoding="utf-8"), point
        sent = json.dumps([s["body"] for s in ScriptedModel.seen])
        # The model saw the branch's own change against main, on the run's grant.
        assert "return a * b" in sent and "def mul" in sent, point
        assert all(s["auth"].startswith("Bearer hx-") for s in ScriptedModel.seen)
        if point == "changelog":
            assert "Keep it short." in sent
    ws = tmp_path / "ws"
    assert sorted(p.name for p in ws.iterdir()) == [".git", ".gitattributes", "calc.py"]
    assert subprocess.run(["git", "-C", str(ws), "rev-parse", "--all"], capture_output=True,
                          text=True, check=True).stdout == before
    assert not (tmp_path / "pwned").exists(), "the repository's filter driver ran"


# As its local git provider does, a working copy with uncommitted changes, or a base it does
# not have, is refused before its model is asked anything.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_its_local_git_providers_tools_refuse_a_dirty_copy_or_a_missing_base(tmp_path):
    _branch_repo(tmp_path / "ws")
    ScriptedModel.seen = []
    outcome = _run_local(tmp_path, "labels", "base: develop\n")
    assert outcome.status == "failed" and "base" in outcome.detail, outcome
    (tmp_path / "ws" / "calc.py").write_text("def mul(a, b):\n    return b * a\n", encoding="utf-8")
    outcome = _run_local(tmp_path, "docs")
    assert outcome.status == "failed" and "committed" in outcome.detail, outcome
    assert ScriptedModel.seen == []


# ---- Its GitHub mode (the github entry point) ----

GH_TOKEN = "ghp-stand-in-" + "0" * 24
GH_API = "https://api.github.com"
GH_REPO = "/repos/o/r"
OLD_CALC = "def add(a, b):\n    return a + b\n"
NEW_CALC = "def add(a, b):\n    return a - b\n"
HEAD_SHA, BASE_SHA = "a" * 40, "b" * 40


# A stand-in for GitHub's API at api.github.com (over TLS, on a test authority): one pull
# request (o/r#1, changing calc.py, its description ``body``) and three issues (#5, #3, #2),
# answering the person's token alone. It keeps every request it gets, and answers each write
# as GitHub does (201). With ``api`` and ``html`` it stands in for a GitHub Enterprise Server
# instead (its API under /api/v3, its GraphQL at /api/graphql), on ``token``.
class _GitHub:
    def __init__(self, cert: Path, key: Path, *, api: str = "", html: str = "https://github.com",
                 token: str = "", body: str = "Changes add.") -> None:
        import base64
        import ssl
        from urllib.parse import urlsplit

        self.asked: list[dict] = []
        hub = self
        GH_API = api or globals()["GH_API"]
        token = token or GH_TOKEN
        prefix = urlsplit(GH_API).path.rstrip("/")

        def user():
            return {"login": "person", "id": 1, "type": "User"}

        def repo():
            return {"id": 7, "name": "r", "full_name": "o/r", "private": False,
                    "owner": {"login": "o", "id": 2, "type": "User"},
                    "default_branch": "main", "url": f"{GH_API}{GH_REPO}",
                    "html_url": f"{html}/o/r"}

        def pull():
            return {"id": 11, "number": 1, "state": "open", "title": "Subtract",
                    "body": body, "user": user(), "draft": False, "merged": False,
                    "html_url": f"{html}/o/r/pull/1",
                    "url": f"{GH_API}{GH_REPO}/pulls/1",
                    "issue_url": f"{GH_API}{GH_REPO}/issues/1",
                    "head": {"ref": "feature", "sha": HEAD_SHA, "repo": repo(),
                             "label": "o:feature"},
                    "base": {"ref": "main", "sha": BASE_SHA, "repo": repo(), "label": "o:main"},
                    "created_at": "2026-11-01T00:00:00Z", "updated_at": "2026-11-01T00:00:00Z",
                    "commits": 1, "additions": 1, "deletions": 1, "changed_files": 1,
                    "labels": []}

        def issue(n: int, title: str, body: str):
            return {"id": 100 + n, "number": n, "title": title, "body": body, "state": "open",
                    "user": user(), "labels": [], "comments": 0,
                    "html_url": f"{html}/o/r/issues/{n}",
                    "url": f"{GH_API}{GH_REPO}/issues/{n}",
                    "created_at": "2026-11-01T00:00:00Z", "updated_at": "2026-11-01T00:00:00Z"}

        issues = [issue(5, "add() subtracts", "add(2, 2) gives 0 instead of 4."),
                  issue(3, "Addition is wrong", "add returns a - b."),
                  issue(2, "Docs typo", "The README misspells 'addition'.")]
        patch = "@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a + b\n+    return a - b\n"

        def answer(path: str, query: str):
            if path == "/user":
                return user()
            if path == GH_REPO:
                return repo()
            if path == f"{GH_REPO}/pulls/1":
                return pull()
            if path == f"{GH_REPO}/pulls/1/files":
                return [{"sha": "c" * 40, "filename": "calc.py", "status": "modified",
                         "additions": 1, "deletions": 1, "changes": 2, "patch": patch,
                         "blob_url": "", "raw_url": "",
                         "contents_url": f"{GH_API}{GH_REPO}/contents/calc.py?ref={HEAD_SHA}"}]
            if path == f"{GH_REPO}/pulls/1/commits":
                return [{"sha": HEAD_SHA, "url": f"{GH_API}{GH_REPO}/commits/{HEAD_SHA}",
                         "commit": {"message": "Subtract",
                                    "author": {"name": "p", "email": "p@example.invalid",
                                               "date": "2026-11-01T00:00:00Z"}}}]
            if path == f"{GH_REPO}/contents/calc.py":
                text = NEW_CALC if HEAD_SHA in query else OLD_CALC
                return {"type": "file", "encoding": "base64", "name": "calc.py",
                        "path": "calc.py", "sha": "d" * 40, "size": len(text),
                        "content": base64.b64encode(text.encode()).decode()}
            if path in (f"{GH_REPO}/issues/1/comments", f"{GH_REPO}/pulls/1/comments",
                        f"{GH_REPO}/pulls/1/reviews", f"{GH_REPO}/issues/1/labels"):
                return []
            if path == f"{GH_REPO}/languages":
                return {"Python": 100}
            if path == f"{GH_REPO}/issues":
                return issues if "page=2" not in query else []
            for i in issues:
                if path == f"{GH_REPO}/issues/{i['number']}":
                    return i
                if path == f"{GH_REPO}/issues/{i['number']}/comments":
                    return []
            return None

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a) -> None:
                pass

            def _any(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(size) if size else b""
                u = urlsplit(self.path)
                path = u.path
                u = u._replace(path=u.path.removeprefix(prefix)
                               if u.path != "/api/graphql" else "/graphql")
                auth = self.headers.get("Authorization") or ""
                hub.asked.append({"verb": self.command, "path": u.path, "query": u.query,
                                  "raw": path,
                                  "host": self.headers.get("Host") or "", "auth": auth,
                                  "body": _json_or_text(raw)})
                if not auth.endswith(" " + token):
                    code, body = 401, {"message": "Bad credentials"}
                elif self.command == "GET":
                    body = answer(u.path, u.query)
                    code, body = (200, body) if body is not None else (404,
                                                                      {"message": "Not Found"})
                elif u.path == "/graphql":
                    code, body = 200, {"data": {"repository": {"pullRequest": {
                        "reviewThreads": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}}}
                else:
                    code, body = 201, {"id": 99, "body": "", "url":
                                       f"{GH_API}{GH_REPO}/issues/comments/99",
                                       "html_url": f"{html}/o/r/pull/1#c99"}
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(str(cert), str(key))
        self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def writes(self) -> list[dict]:
        return [a for a in self.asked if a["verb"] not in ("GET", "HEAD")
                and not (a["path"] == "/graphql"
                         and "mutation" not in json.dumps(a["body"]))]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# The stand-in model: pr-agent's review for its chat requests, and an embedding of each text
# for its similar_issue tool (texts about add() close together, others apart).
class GitHubModel(ScriptedModel):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        ScriptedModel.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                   "body": body})
        if self.path.rstrip("/").endswith("/embeddings"):
            texts = body.get("input")
            texts = texts if isinstance(texts, list) else [texts]
            out = {"object": "list", "model": body.get("model"),
                   "usage": {"prompt_tokens": 1, "total_tokens": 1},
                   "data": [{"object": "embedding", "index": i,
                             "embedding": ([1.0, 0.1, 0.0] if "add" in str(t).lower()
                                           else [0.0, 0.1, 1.0])}
                            for i, t in enumerate(texts)]}
        else:
            out = {"id": "chatcmpl-1", "object": "chat.completion", "created": 0,
                   "model": body.get("model", "m"),
                   "choices": [{"index": 0, "finish_reason": "stop",
                                "message": {"role": "assistant", "content": REVIEW}}],
                   "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _github_entry_point():
    return next(p for p in _entry().manifest.entry_points if p.id == "github")


# Returns: A request body read as JSON, or as its text when it is not JSON (None for none).
def _json_or_text(raw: bytes):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")


# Returns: The folder of the test's authority (ca.pem) and the one leaf it signs for
#   api.github.com and ``names`` (leaf.pem, leaf.key), made the first time a test asks.
def _test_certs(tmp_path: Path, names: tuple[str, ...] = ()) -> Path:
    from tests.entries.test_codex_security_adapter import _certs

    certs = tmp_path / "certs"
    if not (certs / "ca.pem").is_file():
        certs.mkdir(exist_ok=True)
        ca, leaf, key = _certs(("api.github.com", *names))
        for name, data in (("ca.pem", ca), ("leaf.pem", leaf), ("leaf.key", key)):
            (certs / name).write_bytes(data)
    return certs


# Serves ``handler`` on 127.0.0.1 (over TLS with the test's leaf when ``certs`` is given).
# Returns: The server (its port at server_address[1]), serving until shut down.
def _serve(handler, certs: Path | None = None) -> ThreadingHTTPServer:
    import ssl

    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    if certs is not None:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(str(certs / "leaf.pem"), str(certs / "leaf.key"))
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# A JSON answer of ``handler`` (a BaseHTTPRequestHandler) with ``code``.
def _send(handler, code: int, out) -> None:
    data = json.dumps(out).encode()
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


# Returns: The cosine similarity of vectors ``a`` and ``b`` (0 for a zero vector).
def _cosine(a, b) -> float:
    import math

    d = sum(x * y for x, y in zip(a, b, strict=False))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return d / (na * nb) if na and nb else 0.0


# Stand-ins for Pinecone (its control plane and one index's data plane, in one server; the
# index made answers at ``index_host``), a Qdrant server's REST API, and Linear's and Asana's
# APIs (one issue, ENG-12, and one task, 456). Each keeps every request it gets in ``asked``.
class _Pinecone(BaseHTTPRequestHandler):
    asked: ClassVar[list] = []
    indexes: ClassVar[dict] = {}
    vectors: ClassVar[dict] = {}
    index_host = ""

    def log_message(self, *_a) -> None:
        pass

    def _any(self) -> None:
        from urllib.parse import parse_qs, urlsplit

        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        self.asked.append({"verb": self.command, "path": u.path, "query": q, "body": body,
                           "host": self.headers.get("Host"), "key": self.headers.get("Api-Key")})
        code, out = 200, {}
        if u.path == "/indexes" and self.command == "GET":
            out = {"indexes": list(self.indexes.values())}
        elif u.path == "/indexes" and self.command == "POST":
            code = 201
            out = self.indexes[body["name"]] = {
                "name": body["name"], "host": self.index_host, "schema": body["schema"],
                "deployment": body["deployment"], "deletion_protection": "disabled",
                "status": {"ready": True, "state": "Ready"}}
        elif u.path.startswith("/indexes/"):
            name = u.path.split("/")[2]
            code, out = ((200, self.indexes[name]) if name in self.indexes else
                         (404, {"error": {"code": "NOT_FOUND", "message": "not found"},
                                "status": 404}))
        elif u.path == "/vectors/fetch":
            have = self.vectors.get((q.get("namespace") or [""])[0], {})
            out = {"vectors": {i: have[i] for i in q.get("ids", []) if i in have},
                   "namespace": (q.get("namespace") or [""])[0], "usage": {"readUnits": 1}}
        elif u.path == "/vectors/upsert":
            for v in body["vectors"]:
                self.vectors.setdefault(body.get("namespace", ""), {})[v["id"]] = v
            out = {"upsertedCount": len(body["vectors"])}
        elif u.path == "/vectors/delete":
            for i in body.get("ids", []):
                self.vectors.get(body.get("namespace", ""), {}).pop(i, None)
        elif u.path == "/query":
            repo = (body.get("filter") or {}).get("repo")
            rows = sorted(({"id": i, "score": _cosine(body["vector"], v["values"])}
                           for i, v in self.vectors.get(body.get("namespace", ""), {}).items()
                           if repo is None or (v.get("metadata") or {}).get("repo") == repo),
                          key=lambda r: -r["score"])[:body.get("topK", 10)]
            out = {"matches": rows, "namespace": body.get("namespace", ""),
                   "usage": {"readUnits": 1}}
        else:
            code, out = 404, {"message": "Not Found"}
        _send(self, code, out)

    do_GET = do_POST = do_PATCH = do_DELETE = _any


class _Qdrant(BaseHTTPRequestHandler):
    asked: ClassVar[list] = []
    collections: ClassVar[dict] = {}

    def log_message(self, *_a) -> None:
        pass

    @staticmethod
    def _matches(payload, flt) -> bool:
        def field(doc, key):
            for k in key.split("."):
                doc = doc.get(k) if isinstance(doc, dict) else None
            return doc

        return all(field(payload, c["key"]) == c["match"]["value"]
                   for c in (flt or {}).get("must") or [])

    def _any(self) -> None:
        from urllib.parse import urlsplit

        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        path = urlsplit(self.path).path
        self.asked.append({"verb": self.command, "path": path, "body": body,
                           "key": self.headers.get("api-key")})
        if path == "/":
            return _send(self, 200, {"title": "qdrant - vector search engine",
                                     "version": "1.15.0"})
        parts = path.strip("/").split("/")
        name = parts[1] if len(parts) > 1 else ""
        points = self.collections.get(name, {})
        code, result = 200, True
        if parts[2:] == ["exists"]:
            result = {"exists": name in self.collections}
        elif len(parts) == 2 and self.command == "PUT":
            self.collections[name] = {}
        elif parts[2:] == ["points", "count"]:
            result = {"count": sum(self._matches(p["payload"], (body or {}).get("filter"))
                                   for p in points.values())}
        elif parts[2:] == ["points", "delete"]:
            for i in [i for i, p in points.items()
                      if self._matches(p["payload"], body.get("filter"))]:
                del points[i]
            result = {"operation_id": 1, "status": "completed"}
        elif parts[2:] == ["points"] and self.command == "PUT":
            for pt in body.get("points") or []:
                points[str(pt["id"]).replace("-", "")] = pt
            result = {"operation_id": 2, "status": "completed"}
        elif parts[2:] == ["points"] and self.command == "POST":
            ids = [str(i).replace("-", "") for i in body.get("ids") or []]
            result = [{"id": points[i]["id"], "payload": points[i]["payload"]}
                      for i in ids if i in points]
        elif parts[2:] == ["points", "query"]:
            query = body["query"]
            query = query.get("nearest", query) if isinstance(query, dict) else query
            result = {"points": sorted(
                ({"id": pt["id"], "version": 1, "score": _cosine(query, pt["vector"]),
                  "payload": {"id": pt["payload"]["id"]}} for pt in points.values()
                 if self._matches(pt["payload"], body.get("filter"))),
                key=lambda r: -r["score"])[:body.get("limit", 10)]}
        else:
            code, result = 404, None
        _send(self, code, {"result": result, "status": "ok", "time": 0.0})

    do_GET = do_POST = do_PUT = do_DELETE = _any


class _Tickets(BaseHTTPRequestHandler):
    asked: ClassVar[list] = []

    def log_message(self, *_a) -> None:
        pass

    def _any(self) -> None:
        from urllib.parse import urlsplit

        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        u = urlsplit(self.path)
        self.asked.append({"verb": self.command, "path": u.path, "query": u.query,
                           "body": body, "host": self.headers.get("Host"),
                           "auth": self.headers.get("Authorization")})
        if u.path == "/graphql":
            return _send(self, 200, {"data": {"issue": {
                "id": "lin-1", "identifier": "ENG-12", "title": "Keep add() adding",
                "url": "https://linear.app/acme/issue/ENG-12/keep-add-adding",
                "description": "add(a, b) must return their sum.",
                "labels": {"nodes": [{"name": "bug"}]}}}})
        if u.path == "/api/1.0/tasks/456":
            return _send(self, 200, {"data": {
                "gid": "456", "name": "Arithmetic audit", "notes": "Check every operator.",
                "permalink_url": "https://app.asana.com/0/123/456", "tags": []}})
        _send(self, 404, {"errors": [{"message": "Not Found"}]})

    do_GET = do_POST = _any


# Runs its github entry point jailed with the task ``task``, against the stand-in for
# GitHub's API (api.github.com resolved to it by the run's own way out, its authority given
# to pr-agent's requests), the person answering each question with ``choice`` (its index:
# 0 "Post it", 1 "Don't post it", 2 "Post nothing more"). ``saved`` is the person's connected
# accounts; ``hub`` the stand-in's own options (_GitHub); ``servers`` more stand-ins its way
# out reaches for their hosts on 443 ({host: port on 127.0.0.1}), and ``named`` the person's
# own servers its accounts name by host ({host: port on 127.0.0.1, or None for the GitHub
# stand-in's}: the way out's look-up of that name gives the stand-in); ``names`` more names
# its test authority signs (made once per test: _test_certs); ``files`` the person's accounts'
# files; ``trust`` False: pr-agent is not told of the test's authority by the test (only by
# what the run gives it: a GitHub Enterprise Server's own CA in its account). ``point`` is the
# entry point run (pull-request: test_pr_agent_code_hosts.py's).
# Returns: (its Outcome, the stand-in, the questions asked, the hosts its way out reached).
def _run_github(tmp_path: Path, monkeypatch, task: str, choice: int = 1, *,
                saved: dict | None = None, hub: dict | None = None,
                servers: dict | None = None, named: dict | None = None,
                names: tuple[str, ...] = (), files: dict | None = None, trust: bool = True,
                point: str = "github"):
    import dataclasses
    import socket

    from harness.entries import accounts, ask_person, homes, way_out
    from harness.entries import run as entry_run
    from harness.runtime import browser_gate, proxy

    certs = _test_certs(tmp_path, names)
    hub = _GitHub(certs / "leaf.pem", certs / "leaf.key", **(hub or {}))
    saved = {"GH_TOKEN": GH_TOKEN} if saved is None else saved
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    monkeypatch.setattr(accounts, "files_for", lambda _m: dict(files or {}))
    monkeypatch.setattr(homes, "home", lambda _i: (tmp_path / "home").mkdir(
        exist_ok=True) or tmp_path / "home")
    gates = []
    # (The real gate, also when an earlier run of this test patched it.)
    real_gate = getattr(way_out.HostsGate, "real", way_out.HostsGate)
    servers = {"api.github.com": hub.port, **(servers or {})}

    def gate(*a, **kw):
        g = real_gate(*a, **kw, resolve=lambda host, port: (
            ("127.0.0.1", servers[host]) if port == 443 and host in servers
            else (_ for _ in ()).throw(OSError(f"{host} is not reachable in this test"))))
        gates.append(g)
        return g

    gate.real = real_gate
    monkeypatch.setattr(way_out, "HostsGate", gate)
    if named:
        real_vetted = browser_gate.vetted

        def vetted(host, port, *, local):
            if host.lower() in named:
                at = named[host.lower()] or hub.port
                return ((socket.AF_INET, ("127.0.0.1", at)),), ""
            return real_vetted(host, port, local=local)

        monkeypatch.setattr(browser_gate, "vetted", vetted)
    from adapters.pr_agent_adapter import runner as pr_runner

    class StandIn(type(pr_runner.RUNNER)):
        # pr-agent's requests trust the stand-in's authority (requests' own variable, and
        # OpenSSL's for its other clients).
        def prepare(self, ctx):
            plan = super().prepare(ctx)
            if not trust:
                return plan
            return dataclasses.replace(plan, env={**plan.env,
                                                  "REQUESTS_CA_BUNDLE": str(certs / "ca.pem"),
                                                  "SSL_CERT_FILE": str(certs / "ca.pem")},
                                       ro=(*plan.ro, certs))

    asked: list[str] = []
    done = threading.Event()
    scratch = tmp_path / "scratch"

    # What it printed and did, kept beside the run for a failure's reading.
    def seen(event: dict) -> None:
        with (tmp_path / "events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, default=str) + "\n")

    def person() -> None:
        answered: set[str] = set()
        while not done.is_set():
            for q in ask_person.pending(scratch):
                if q["id"] not in answered:
                    answered.add(q["id"])
                    asked.append(q["question"])
                    ask_person.answer(scratch, q["id"], choice=choice)
            done.wait(0.2)

    threading.Thread(target=person, daemon=True).start()
    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), GitHubModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    (tmp_path / "task.md").write_text(task, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxg-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "pr-agent", point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=tmp_path,
            outputs_dir=tmp_path / "out", scratch=scratch,
            inputs={"task": tmp_path / "task.md"}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=StandIn(),
            on_event=seen)
    finally:
        done.set()
        b.stop()
        srv.shutdown()
        hub.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    reached = sorted({r for g in gates for r in g.reached()})
    return outcome, hub, asked, reached


def _writes(tmp_path: Path) -> list[dict]:
    return json.loads((tmp_path / "out" / "github.json").read_text(encoding="utf-8"))["writes"]


# Its review of a pull request on the person's GitHub account, the person saying no: it read
# the pull request through api.github.com alone, on their token, and asked before each write
# with exactly what it would post (its effort label, then its review); nothing reached
# GitHub, and what it would have posted is in its outputs.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_its_github_review_posts_nothing_the_person_says_no_to(tmp_path, monkeypatch):
    outcome, hub, asked, reached = _run_github(
        tmp_path, monkeypatch, "command: pr-agent --pr_url=https://github.com/o/r/pull/1 "
        "review\nLook at the arithmetic.\n", choice=1)
    assert outcome.status == "completed", outcome
    assert "held back" in outcome.detail and "you said no" in outcome.detail, outcome.detail
    assert hub.writes() == [], hub.writes()
    # It read the pull request, its files and their contents, on the person's token alone.
    paths = {a["path"] for a in hub.asked}
    assert {f"{GH_REPO}/pulls/1", f"{GH_REPO}/pulls/1/files",
            f"{GH_REPO}/contents/calc.py"} <= paths, paths
    assert all(a["auth"].endswith(GH_TOKEN) and a["host"] == "api.github.com"
               for a in hub.asked)
    assert reached == ["api.github.com:443"], reached
    # Its model saw the change and the task's words, at the proxy on the run's grant.
    sent = json.dumps([s["body"] for s in ScriptedModel.seen])
    assert "return a - b" in sent and "Look at the arithmetic." in sent
    assert all(s["auth"].startswith("Bearer hx-") for s in ScriptedModel.seen)
    writes = _writes(tmp_path)
    # Its progress comment first, as upstream posts it (kept back here, so left out as
    # pr-agent leaves it out when its progress comments are off: its review went on).
    assert writes[0]["what"].startswith("a progress comment") and \
        writes[0]["text"] == "Preparing review..." and writes[0]["decision"] == "declined"
    assert any(q.startswith("pr-agent would post this") and "progress comment" in q
               and "Preparing review..." in q for q in asked)
    review = next(w for w in writes if w["path"] == f"{GH_REPO}/issues/1/comments"
                  and "Wrong operator" in w["text"])
    assert review["decision"] == "declined"
    assert any("Wrong operator" in q and "https://github.com/o/r/pull/1" in q for q in asked)
    assert len(asked) == len(writes) and all(w["decision"] == "declined" for w in writes)
    assert "Wrong operator" in (tmp_path / "out" / "github.md").read_text(encoding="utf-8")


# The same review with the person's "Post it": each write reaches GitHub exactly as it was
# shown to them (its label, its review comment), and nothing else is written.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_its_github_review_posts_what_the_person_said_yes_to(tmp_path, monkeypatch):
    outcome, hub, asked, reached = _run_github(
        tmp_path, monkeypatch,
        "command: --pr_url https://github.com/o/r/pull/1 review\n", choice=0)
    assert outcome.status == "completed", outcome
    assert "posted" in outcome.detail and "held back" not in outcome.detail, outcome.detail
    writes = _writes(tmp_path)
    assert writes and all(w["decision"] == "posted" and w["status"] == 201 for w in writes)
    got = hub.writes()
    assert [(g["verb"], g["path"]) for g in got] == [(w["verb"], w["path"]) for w in writes]
    # Its progress comment, posted on the person's yes, then removed once its review is up.
    assert got[0]["path"] == f"{GH_REPO}/issues/1/comments" and \
        got[0]["body"]["body"] == "Preparing review..."
    assert ("DELETE", f"{GH_REPO}/issues/comments/99") in [(g["verb"], g["path"]) for g in got]
    comment = next(g for g in got if g["path"] == f"{GH_REPO}/issues/1/comments"
                   and "Wrong operator" in g["body"]["body"])
    assert comment["body"]["body"] == next(
        w["text"] for w in writes if w["path"] == f"{GH_REPO}/issues/1/comments"
        and "Wrong operator" in w["text"])
    assert len(asked) == len(writes)
    assert reached == ["api.github.com:443"], reached
    # Its own --json-output of the review (written once it has published it).
    assert json.loads((tmp_path / "out" / "result.json").read_text(encoding="utf-8"))


# A dry run (post: no): it runs as before, asks nothing and posts nothing; what it would have
# posted is in its outputs.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_its_github_dry_run_asks_and_posts_nothing(tmp_path, monkeypatch):
    outcome, hub, asked, _reached = _run_github(
        tmp_path, monkeypatch,
        "command: --pr_url=https://github.com/o/r/pull/1 review\npost: no\n", choice=0)
    assert outcome.status == "completed", outcome
    assert "a dry run" in outcome.detail, outcome.detail
    assert asked == [] and hub.writes() == []
    writes = _writes(tmp_path)
    assert writes and all(w["decision"] == "dry-run" for w in writes)
    assert any("Wrong operator" in w["text"] for w in writes)


# Its similar_issue on a GitHub issue: it reads the repository's issues, makes their
# embeddings through Haskap's proxy, keeps its LanceDB index in the entry's home, and posts
# the similar issues it found as a comment on the issue once the person says yes.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_its_similar_issue_on_a_github_issue(tmp_path, monkeypatch):
    outcome, hub, asked, reached = _run_github(
        tmp_path, monkeypatch,
        "command: pr-agent --issue_url=https://github.com/o/r/issues/5 similar_issue\n",
        choice=0)
    assert outcome.status == "completed", outcome
    assert any(s["path"].rstrip("/").endswith("/embeddings") for s in ScriptedModel.seen)
    assert any((tmp_path / "home" / "lancedb").iterdir()), "its LanceDB index is not kept"
    (comment,) = [g for g in hub.writes() if g["path"] == f"{GH_REPO}/issues/5/comments"]
    text = comment["body"]["body"]
    assert "Similar Issues" in text and "https://github.com/o/r/issues/3" in text, text
    assert len(asked) == 1 and "Similar Issues" in asked[0]
    assert reached == ["api.github.com:443"], reached


# Its task: the command: line as its CLI takes it (a github.com pull request or issue, its
# command and settings), the task's words as extra instructions or ask's question, post: no as
# a dry run; the person's GitHub token under its account's own variable and api.github.com as
# the run's one host, with their Jira site beside it when their Jira account is connected.
# What the run sets, another host, or a command pr-agent does not run there is refused.
def test_its_github_task_account_and_hosts(tmp_path, monkeypatch):
    from adapters.pr_agent_adapter import runner
    from harness.entries import accounts, homes
    from harness.entries.contract import RunContext

    saved = {"GH_TOKEN": GH_TOKEN}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    task = tmp_path / "task.md"
    e = _entry()
    ctx = RunContext(entry=e, entry_point=_github_entry_point(), install_dir=tmp_path,
                     workspace=tmp_path, outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                     inputs={"task": task}, connection="api_key", model="openai/x",
                     proxy_port=8123, proxy_token="hx-grant", asks=True)

    def plan(text: str):
        task.write_text(text, encoding="utf-8")
        return runner.RUNNER.prepare(ctx)

    p = plan("command: pr-agent --pr_url https://github.com/o/r/pull/3 review "
             "--pr_reviewer.num_max_findings=2\npr-agent: --pr_reviewer.require_score_review=true"
             "\nFocus on the tests.\n")
    args = list(p.argv[p.argv.index("--") + 1:])
    assert args == ["--pr_url=https://github.com/o/r/pull/3", "review",
                    "--pr_reviewer.num_max_findings=2",
                    "--pr_reviewer.require_score_review=true",
                    "--pr_reviewer.extra_instructions=Focus on the tests."]
    assert "--dry-run" not in p.argv and p.hosts == ("api.github.com",)
    assert p.env["GH_TOKEN"] == GH_TOKEN and "GITHUB__USER_TOKEN" not in p.env
    assert p.env["HTTPS_PROXY"] == "http://127.0.0.1:8123"
    assert p.env["HASKAP_ASK_SOCKET"] and p.env["LANCEDB__URI"] == str(tmp_path / "home"
                                                                         / "lancedb")
    assert p.env["OPENAI__KEY"] == "hx-grant" and p.chdir == ctx.scratch
    # ask takes the task's words as its question when its command line gives none.
    p = plan("command: --pr_url=https://github.com/o/r/pull/3 ask\nDoes it keep add()?\n"
             "post: no\n")
    assert list(p.argv[p.argv.index("--") + 1:]) == [
        "--pr_url=https://github.com/o/r/pull/3", "ask", "Does it keep add()?"]
    assert "--dry-run" in p.argv
    p = plan("command: --issue_url=https://github.com/o/r/issues/5 similar_issue\n")
    assert p.argv[-1] == "similar_issue"
    # The person's Jira Cloud account: pr-agent's own settings and their site as a host.
    saved.update({"JIRA__JIRA_SITE": "acme", "JIRA__JIRA_API_EMAIL": "p@example.invalid",
                  "JIRA__JIRA_API_TOKEN": "jira-stand-in"})
    p = plan("command: --pr_url=https://github.com/o/r/pull/3 review\n")
    assert p.hosts == ("api.github.com", "acme.atlassian.net")
    assert p.env["JIRA__JIRA_API_TOKEN"] == "jira-stand-in"
    saved["JIRA__CLOUD_ID"] = "0b5c1d7e-1111-4222-8333-944455556666"
    assert plan("command: --pr_url=https://github.com/o/r/pull/3 review\n").hosts == (
        "api.github.com", "api.atlassian.com")
    saved["JIRA__JIRA_SITE"] = "acme.example.org"
    with pytest.raises(ValueError, match="Jira Cloud site"):
        plan("command: --pr_url=https://github.com/o/r/pull/3 review\n")
    for k in [k for k in saved if k.startswith("JIRA")]:
        del saved[k]
    for text, why in (
            ("Review it.\n", "command: line"),
            ("command: --pr_url=https://gitlab.com/o/r/-/merge_requests/1 review\n",
             "github.com pull request"),
            ("command: --pr_url=https://github.com/o/r/pull/3 similar_issue\n",
             "on a pull request"),
            ("command: --issue_url=https://github.com/o/r/issues/5 review\n", "only similar"),
            (("command: --pr_url=https://github.com/o/r/pull/3 review "
             "--config.publish_output=true\n"), "the run's"),
            (("command: --pr_url=https://github.com/o/r/pull/3 review "
             "--github.base_url=https://evil.example\n"), "the run's"),
            (("command: --extra_config_url=https://x.example/a.toml "
             "--pr_url=https://github.com/o/r/pull/3 review\n"), "not offered"),
            ("command: --pr_url=https://github.com/o/r/pull/3 review --output=x\n",
             "--section.key=value"),
            (("command: --pr_url=https://github.com/o/r/pull/3 review\n"
             "pr-agent: --lancedb.uri=/tmp/x\n"), "the run's")):
        with pytest.raises(ValueError, match=why):
            plan(text)
    saved.clear()
    with pytest.raises(ValueError, match="GitHub account"):
        plan("command: --pr_url=https://github.com/o/r/pull/3 review\n")


GHE_TOKEN = "ghe-stand-in-" + "1" * 24
GHE = "ghe.example.test:8443"


# Its review on the person's GitHub Enterprise Server (their github-enterprise account: its
# host and port, their token there): pr-agent's own github.base_url for it (/api/v3), the
# server reached by its name on its own port through the run's way out (the account's service
# host, its look-up standing in for the network's), their token alone; each write shown first
# and sent on their yes; nothing reaches github.com.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_its_github_mode_on_a_github_enterprise_server(tmp_path, monkeypatch):
    outcome, hub, asked, reached = _run_github(
        tmp_path, monkeypatch, f"command: --pr_url=https://{GHE}/o/r/pull/1 review\n",
        choice=0, saved={"GH_HOST": "ghe.example.test", "GH_PORT": "8443",
                         "GH_ENTERPRISE_TOKEN": GHE_TOKEN},
        hub={"api": f"https://{GHE}/api/v3", "html": f"https://{GHE}", "token": GHE_TOKEN},
        named={"ghe.example.test": None}, names=("ghe.example.test",))
    assert outcome.status == "completed", outcome
    assert hub.asked and all(a["auth"].endswith(" " + GHE_TOKEN) and a["host"] == GHE
                             for a in hub.asked), hub.asked[:3]
    assert all(a["raw"].startswith("/api/") for a in hub.asked)
    assert f"https://{GHE}/o/r/pull/1" in asked[0]
    comment = next(g for g in hub.writes() if g["path"] == f"{GH_REPO}/issues/1/comments"
                   and "Wrong operator" in g["body"]["body"])
    assert comment["raw"] == f"/api/v3{GH_REPO}/issues/1/comments"
    assert reached == [GHE], reached


# The person's GitHub Enterprise Server on their own CA (its certificate signed by an authority
# no system trusts): the CA's certificate in their github-enterprise account is given to the
# run as a private file, and pr-agent's HTTP clients trust it beside the authorities they
# trusted (its shim's bundle): its review reaches the server, on its own port, and posts on the
# person's yes. Without it, the same run cannot reach the server (its certificate checked by
# nothing it trusts), as pr-agent fails without the CA.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
@pytest.mark.parametrize("given", [True, False])
def test_its_github_mode_trusts_a_github_enterprise_servers_own_ca(tmp_path, monkeypatch,
                                                                   given):
    certs = _test_certs(tmp_path, ("ghe.example.test",))
    ca = (certs / "ca.pem").read_text(encoding="utf-8")
    outcome, hub, _asked, reached = _run_github(
        tmp_path, monkeypatch, f"command: --pr_url=https://{GHE}/o/r/pull/1 review\n",
        choice=0, saved={"GH_HOST": "ghe.example.test", "GH_PORT": "8443",
                         "GH_ENTERPRISE_TOKEN": GHE_TOKEN},
        files={"GH_ENTERPRISE_CA_FILE": ca} if given else {}, trust=False,
        hub={"api": f"https://{GHE}/api/v3", "html": f"https://{GHE}", "token": GHE_TOKEN},
        named={"ghe.example.test": None}, names=("ghe.example.test",))
    if not given:
        assert outcome.status != "completed" and not hub.writes(), outcome
        return
    assert outcome.status == "completed", outcome
    assert hub.asked and all(a["host"] == GHE for a in hub.asked), hub.asked[:3]
    assert any("Wrong operator" in g["body"]["body"] for g in hub.writes()
               if g["path"] == f"{GH_REPO}/issues/1/comments")
    assert reached == [GHE], reached
    # Its CA was a private file of the run, gone when it ended.
    assert not list((tmp_path / "scratch" / "account-files").glob("*"))


# Its Linear and Asana ticket context, on the person's Linear and Asana accounts: the issue
# and the task its pull request's description links are read from api.linear.app (their key
# as Linear takes it) and app.asana.com (their token as a bearer) through the run's way out,
# and given to its model with the change.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_its_review_reads_linear_and_asana_tickets(tmp_path, monkeypatch):
    certs = _test_certs(tmp_path, ("api.linear.app", "app.asana.com"))
    _Tickets.asked = []
    tickets = _serve(_Tickets, certs)
    try:
        outcome, _hub, _asked, reached = _run_github(
            tmp_path, monkeypatch,
            "command: --pr_url=https://github.com/o/r/pull/1 review\npost: no\n",
            saved={"GH_TOKEN": GH_TOKEN, "CODEX_SECURITY_LINEAR_API_KEY": "lin_api_stand_in",
                   "ASANA_ACCESS_TOKEN": "asana-stand-in", "ASANA__API_TOKEN": "asana-stand-in"},
            hub={"body": "Fixes https://linear.app/acme/issue/ENG-12/keep-add-adding and "
                         "https://app.asana.com/0/123/456 ."},
            servers={"api.linear.app": tickets.server_address[1],
                     "app.asana.com": tickets.server_address[1]})
    finally:
        tickets.shutdown()
    assert outcome.status == "completed", outcome
    linear = next(a for a in _Tickets.asked if a["path"] == "/graphql")
    assert linear["host"] == "api.linear.app" and linear["auth"] == "lin_api_stand_in"
    assert linear["body"]["variables"] == {"id": "ENG-12"}
    asana = next(a for a in _Tickets.asked if a["path"] == "/api/1.0/tasks/456")
    assert asana["host"] == "app.asana.com" and asana["auth"] == "Bearer asana-stand-in"
    sent = json.dumps([x["body"] for x in ScriptedModel.seen])
    assert "Keep add() adding" in sent and "Check every operator." in sent
    assert reached == ["api.github.com:443", "api.linear.app:443", "app.asana.com:443"], reached


PC_HOST = "codium-ai-pr-agent-issues-abc1234.svc.aped-4627-b74a.pinecone.io"


# Its similar_issue on Pinecone (--pr_similar_issue.vectordb=pinecone), on the person's
# Pinecone account: its first run makes the index in their project at api.pinecone.io (their
# key, its cloud and region) and stops at the index's host, which their account does not name
# yet, nothing sent to the index; with that host in their account the next run indexes the
# repository's issues there (its namespace for the repository), queries it and posts the
# similar issues on their yes.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_its_similar_issue_on_pinecone(tmp_path, monkeypatch):
    certs = _test_certs(tmp_path, ("api.pinecone.io", PC_HOST))
    _Pinecone.asked, _Pinecone.indexes, _Pinecone.vectors = [], {}, {}
    _Pinecone.index_host = PC_HOST
    pc = _serve(_Pinecone, certs)
    saved = {"GH_TOKEN": GH_TOKEN, "PINECONE_API_KEY": "pcsk_stand_in",
             "PINECONE_REGION": "us-west-2"}
    task = ("command: --issue_url=https://github.com/o/r/issues/5 similar_issue "
            "--pr_similar_issue.vectordb=pinecone\n")
    try:
        outcome, hub, asked, reached = _run_github(
            tmp_path, monkeypatch, task, choice=0, saved=saved,
            servers={"api.pinecone.io": pc.server_address[1], PC_HOST: pc.server_address[1]})
        assert outcome.status == "failed" and PC_HOST in outcome.detail, outcome
        assert "Pinecone account" in outcome.detail
        made = next(a for a in _Pinecone.asked if (a["verb"], a["path"]) == ("POST", "/indexes"))
        assert made["body"]["name"] == "codium-ai-pr-agent-issues"
        assert made["body"]["deployment"]["region"] == "us-west-2"
        assert all(a["host"] == "api.pinecone.io" and a["key"] == "pcsk_stand_in"
                   for a in _Pinecone.asked)
        assert hub.writes() == [] and asked == [] and reached == ["api.github.com:443",
                                                                  "api.pinecone.io:443"]
        shutil.rmtree(tmp_path / "out")
        outcome, hub, asked, reached = _run_github(
            tmp_path, monkeypatch, task, choice=0,
            saved={**saved, "PINECONE_INDEX_HOST": f"https://{PC_HOST}"},
            servers={"api.pinecone.io": pc.server_address[1], PC_HOST: pc.server_address[1]})
    finally:
        pc.shutdown()
    assert outcome.status == "completed", outcome
    data = [a for a in _Pinecone.asked if a["host"] == PC_HOST]
    assert {"/vectors/upsert", "/query"} <= {a["path"] for a in data}
    (ns,) = _Pinecone.vectors
    assert ns.startswith("repo-") and "issue_3.issue" in _Pinecone.vectors[ns]
    (comment,) = [g for g in hub.writes() if g["path"] == f"{GH_REPO}/issues/5/comments"]
    assert "https://github.com/o/r/issues/3" in comment["body"]["body"]
    assert len(asked) == 1
    assert reached == ["api.github.com:443", "api.pinecone.io:443", f"{PC_HOST}:443"], reached


# Its similar_issue on the person's own Qdrant server ("qdrant: server": their Qdrant
# server's account, its address and key), on this computer's loopback: listened for in the
# jail and carried to it through the run's way out; its collection made, the issues
# upserted and queried there, the similar issues posted on the person's yes.
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_its_similar_issue_on_a_qdrant_server(tmp_path, monkeypatch):
    _Qdrant.asked, _Qdrant.collections = [], {}
    q = _serve(_Qdrant)
    port = q.server_address[1]
    try:
        outcome, hub, asked, reached = _run_github(
            tmp_path, monkeypatch,
            "command: --issue_url=https://github.com/o/r/issues/5 similar_issue\n"
            "qdrant: server\n", choice=0,
            saved={"GH_TOKEN": GH_TOKEN, "QDRANT_SERVER_URL": f"http://127.0.0.1:{port}",
                   "QDRANT_SERVER_API_KEY": "qdrant-stand-in"})
    finally:
        q.shutdown()
    assert outcome.status == "completed", outcome
    assert list(_Qdrant.collections) == ["codium-ai-pr-agent-issues-v2"]
    assert {a["key"] for a in _Qdrant.asked} == {"qdrant-stand-in"}
    assert any(a["path"].endswith("/points/query") for a in _Qdrant.asked)
    (comment,) = [g for g in hub.writes() if g["path"] == f"{GH_REPO}/issues/5/comments"]
    assert "https://github.com/o/r/issues/3" in comment["body"]["body"]
    assert len(asked) == 1
    assert f"127.0.0.1:{port}" in reached, reached


# Its plan for the person's other accounts: a pull request on their GitHub Enterprise Server
# (its host and port, or a ghe.com subdomain with its API host) on their token there, any other
# server refused; their Linear and Asana keys and those services' hosts; its progress comments
# on, as upstream has them, and off by its own setting; similar_issue's Pinecone (its key,
# cloud and region, api.pinecone.io and their index's host) and Qdrant (their server's account,
# or a Qdrant Cloud cluster on 443 with their Qdrant key) backends, each refused without its
# account or with an address that is not one.
def test_its_github_plan_for_its_other_accounts(tmp_path, monkeypatch):
    from adapters.pr_agent_adapter import runner
    from harness.entries import accounts, homes
    from harness.entries.contract import RunContext

    saved: dict = {"GH_TOKEN": GH_TOKEN}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    task = tmp_path / "task.md"
    ctx = RunContext(entry=_entry(), entry_point=_github_entry_point(), install_dir=tmp_path,
                     workspace=tmp_path, outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                     inputs={"task": task}, connection="api_key", model="openai/x",
                     proxy_port=8123, proxy_token="hx-grant", asks=True)

    def plan(text: str):
        task.write_text(text, encoding="utf-8")
        return runner.RUNNER.prepare(ctx)

    p = plan("command: --pr_url=https://github.com/o/r/pull/3 review\n")
    assert p.env["CONFIG__PUBLISH_OUTPUT_PROGRESS"] == "true"
    assert p.env["GITHUB__BASE_URL"] == "https://api.github.com"
    p = plan("command: --pr_url=https://github.com/o/r/pull/3 review "
             "--config.publish_output_progress=false\n")
    assert "--config.publish_output_progress=false" in p.argv
    with pytest.raises(ValueError, match="github.com pull request"):
        plan(f"command: --pr_url=https://{GHE}/o/r/pull/3 review\n")
    saved.update({"GH_HOST": "GHE.example.test", "GH_PORT": "8443",
                  "GH_ENTERPRISE_TOKEN": GHE_TOKEN})
    p = plan(f"command: --pr_url=https://{GHE}/o/r/pull/3 review\n")
    assert p.env["GITHUB__BASE_URL"] == f"https://{GHE}/api/v3" and p.hosts == ()
    assert p.env["GH_ENTERPRISE_TOKEN"] == GHE_TOKEN and "GH_TOKEN" not in p.env
    # (github.com stays the person's GitHub account's.)
    p = plan("command: --pr_url=https://github.com/o/r/pull/3 review\n")
    assert p.env["GH_TOKEN"] == GH_TOKEN and p.hosts == ("api.github.com",)
    with pytest.raises(ValueError, match="pull request"):
        plan("command: --pr_url=https://other.example.test/o/r/pull/3 review\n")
    saved.update({"GH_HOST": "acme.ghe.com", "GH_PORT": ""})
    p = plan("command: --issue_url=https://acme.ghe.com/o/r/issues/2 similar_issue\n")
    assert p.env["GITHUB__BASE_URL"] == "https://api.acme.ghe.com"
    assert p.hosts == ("api.acme.ghe.com",)
    for k in ("GH_HOST", "GH_PORT", "GH_ENTERPRISE_TOKEN"):
        del saved[k]
    saved.update({"CODEX_SECURITY_LINEAR_API_KEY": "lin", "ASANA__API_TOKEN": "as",
                  "ASANA_ACCESS_TOKEN": "as"})
    p = plan("command: --pr_url=https://github.com/o/r/pull/3 describe\n")
    assert p.hosts == ("api.github.com", "api.linear.app", "app.asana.com")
    assert p.env["CODEX_SECURITY_LINEAR_API_KEY"] == "lin" and p.env["ASANA__API_TOKEN"] == "as"
    for k in ("CODEX_SECURITY_LINEAR_API_KEY", "ASANA__API_TOKEN", "ASANA_ACCESS_TOKEN"):
        del saved[k]
    similar = "command: --issue_url=https://github.com/o/r/issues/5 similar_issue"
    with pytest.raises(ValueError, match="Pinecone account"):
        plan(similar + " --pr_similar_issue.vectordb=pinecone\n")
    with pytest.raises(ValueError, match="lancedb, pinecone or qdrant"):
        plan(similar + " --pr_similar_issue.vectordb=chroma\n")
    saved.update({"PINECONE_API_KEY": "pcsk", "PINECONE_CLOUD": "gcp",
                  "PINECONE_REGION": "europe-west4"})
    p = plan(similar + "\npr-agent: --pr_similar_issue.vectordb=pinecone\n")
    assert p.hosts == ("api.github.com", "api.pinecone.io")
    assert (p.env["PINECONE_API_KEY"], p.env["PINECONE__CLOUD"], p.env["PINECONE__REGION"]) == (
        "pcsk", "gcp", "europe-west4") and "HASKAP_PINECONE_INDEX_HOST" not in p.env
    saved["PINECONE_INDEX_HOST"] = f"https://{PC_HOST}/"
    p = plan(similar + " --pr_similar_issue.vectordb=pinecone\n")
    assert p.hosts[-1] == PC_HOST and p.env["HASKAP_PINECONE_INDEX_HOST"] == PC_HOST
    saved["PINECONE_INDEX_HOST"] = "evil.example.test"
    with pytest.raises(ValueError, match="index host"):
        plan(similar + " --pr_similar_issue.vectordb=pinecone\n")
    # A review never reaches similar_issue's index.
    assert plan("command: --pr_url=https://github.com/o/r/pull/3 review\n").hosts == (
        "api.github.com",)
    with pytest.raises(ValueError, match="Qdrant server"):
        plan(similar + "\nqdrant: server\n")
    saved.update({"QDRANT_SERVER_URL": "http://localhost:6333", "QDRANT_SERVER_API_KEY": "qk"})
    p = plan(similar + "\nqdrant: server\n")
    assert "--pr_similar_issue.vectordb=qdrant" in p.argv and p.hosts == ("api.github.com",)
    assert p.env["QDRANT__URL"] == "http://localhost:6333"
    assert p.env["QDRANT_SERVER_API_KEY"] == "qk"
    saved["QDRANT_SERVER_URL"] = "https://my-qdrant.example.test"
    with pytest.raises(ValueError, match="needs its port"):
        plan(similar + " --pr_similar_issue.vectordb=qdrant\n")
    saved["QDRANT_API_KEY"] = "cloud-key"
    p = plan(similar + "\nqdrant: https://abc.eu-central-1-0.aws.cloud.qdrant.io\n")
    assert p.hosts == ("api.github.com", "abc.eu-central-1-0.aws.cloud.qdrant.io")
    assert p.env["QDRANT__URL"] == "https://abc.eu-central-1-0.aws.cloud.qdrant.io:443"
    assert p.env["QDRANT_API_KEY"] == "cloud-key"
    with pytest.raises(ValueError, match="port 443"):
        plan(similar + "\nqdrant: https://abc.cloud.qdrant.io:6333\n")
    # Its own vector database settings stay the run's.
    with pytest.raises(ValueError, match="the run's"):
        plan(similar + " --qdrant.url=https://x.example.test\n")


# Its gate's reading of each request: reads pass (GraphQL queries too), every other request
# is a write, named as the person reads it.
def test_its_gate_tells_writes_from_reads():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "haskap_pr_agent_github", _entry().adapter_dir / "shim" / "haskap_pr_agent_github.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    w = gate.Gate.is_write
    assert not w("GET", "/repos/o/r/pulls/1", None)
    assert not w("POST", "https://api.github.com/graphql", {"query": "query { viewer { id } }"})
    assert w("POST", "https://api.github.com/graphql",
             {"query": "mutation { resolveReviewThread(input: {threadId: \"x\"}) { thread "
                       "{ id } } }"})
    assert w("PATCH", "/repos/o/r/pulls/1", {"title": "t"})
    assert gate.describe("PATCH", "/repos/o/r/pulls/1", {"title": "New", "body": "B"}) == (
        "the pull request's title and description", "Title: New\n\nB")
    assert gate.describe("PUT", "/repos/o/r/issues/1/labels", ["Bug fix"]) == (
        "its labels", "Bug fix")
    what, text = gate.describe("POST", "/repos/o/r/pulls/1/reviews", {
        "body": "", "comments": [{"path": "calc.py", "line": 2, "body": "Use +"}]})
    assert what == "a review with 1 inline comment(s)" and "calc.py:2\nUse +" in text
    what, text = gate.describe("PUT", "/repos/o/r/contents/CHANGELOG.md", {
        "message": "Update CHANGELOG.md", "content": "IyMgMS4w", "branch": "feature"})
    assert what == "a commit to CHANGELOG.md on feature" and text.endswith("## 1.0")


# Its GitHub mode through its way out to GitHub itself: a public pull request read on a token
# that is not a real one (GitHub refuses it: Bad credentials), as a dry run, so nothing could
# be posted. No personal credential is used.
@pytest.mark.skipif("api.github.com" not in __import__("os").environ.get(
    "HASKAP_NETWORK_ALLOW", "").split(","), reason="reaches api.github.com (HASKAP_NETWORK_ALLOW)")
@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_its_github_mode_reaches_github_through_its_way_out(tmp_path, monkeypatch):
    from harness.entries import accounts, homes, way_out
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"GH_TOKEN": "ghp-not-a-real-token"})
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    gates = []
    real_gate = way_out.HostsGate

    def gate(*a, **kw):
        g = real_gate(*a, **kw)
        gates.append(g)
        return g

    monkeypatch.setattr(way_out, "HostsGate", gate)
    (tmp_path / "home").mkdir()
    (tmp_path / "task.md").write_text(
        "command: --pr_url=https://github.com/octocat/Hello-World/pull/1 review\npost: no\n", encoding="utf-8")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), GitHubModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxg-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "pr-agent", "github", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=tmp_path,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": tmp_path / "task.md"}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    reached = sorted({r for g in gates for r in g.reached()})
    assert reached == ["api.github.com:443"], (reached, outcome.detail)
    assert outcome.status == "failed"
    assert _writes(tmp_path) == []
