# tests/entries/test_qwen_github.py
# Purpose: GitHub in Qwen Code's own runs (adapters/qwen_code_adapter: github.py, sender.py, shim/), against a
#   stand-in of GitHub: GitHub's own gh and git, started as a run starts them, read with the person's token,
#   which they are never given; a review, a comment or a push is shown to the person first and sent only on
#   their yes. And in Qwen Code's real jail: `qwen review` reads a pull request by its number.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where gh, git or openssl is missing.

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters.qwen_code_adapter import github, sender
from adapters.qwen_code_adapter.shim import haskap_github as front
from adapters.qwen_code_adapter.shim import haskap_github_send as send
from harness.entries import accounts, install, registry, senders
from harness.runtime import winsock_unix
from tests.entries.test_qwen_own_runs import RUN, jailed
from tests.support import agent_runs, https_stand_in

TOKEN = "github_pat_standin0123456789"
PULL = {"number": 7, "title": "Fixes the sum", "body": "It added twice.", "state": "open",
        "user": {"login": "ana"}, "head": {"ref": "fix", "sha": "a" * 40}, "base": {"ref": "main"}}


def _gh() -> Path | None:
    at = install.installed(registry.get("qwen-code"))
    found = at / github.GH if at else None
    return found if found and found.is_file() else None


needs = pytest.mark.skipif(sys.platform != "linux" or _gh() is None or not https_stand_in.AVAILABLE,
                           reason="Linux only, with Qwen Code's gh installed and openssl")


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "accounts.json")


# Returns: (a handler that stands in for GitHub's API and, for ``repos``, its git over HTTPS (git's own
#   http-backend), what it was asked: (method, host, path, authorization, body)).
def _hub(repos: Path):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _say(self, code, data: bytes, headers=None):
            self.send_response(code)
            for k, v in (headers or {"Content-Type": "application/json"}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _any(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            host = self.headers["Host"].split(":")[0]
            seen.append((self.command, host, self.path, self.headers.get("Authorization"), body))
            if host == "github.com":
                return self._git(body)
            if self.path == "/graphql":
                asked = json.loads(body)
                if "mutation" in asked["query"]:
                    return self._say(200, json.dumps({"data": {"addComment": {"commentEdge": {"node": {
                        "url": "https://github.com/o/r/pull/7#c1"}}}}}).encode())
                return self._say(200, json.dumps({"data": {"repository": {"pullRequest": {
                    "id": "PR_7", "number": 7, "title": PULL["title"], "state": "OPEN",
                    "url": "https://github.com/o/r/pull/7"}}}}).encode())
            if self.path.endswith("/logs"):
                return self._say(302, b"", {"Location": "https://x.blob.core.windows.net/log?sig=1"})
            if host.endswith("windows.net"):
                return self._say(200, b"THE LOG", {"Content-Type": "text/plain"})
            if self.command == "POST":
                return self._say(200, b'{"id": 1, "html_url": "https://github.com/o/r/pull/7#r1"}')
            return self._say(200, json.dumps(PULL).encode())

        def _git(self, body):
            path, _, query = self.path.partition("?")
            got = subprocess.run(["git", "http-backend"], input=body, capture_output=True, timeout=60, env={
                "PATH": os.environ["PATH"], "GIT_PROJECT_ROOT": str(repos), "GIT_HTTP_EXPORT_ALL": "1",
                "PATH_INFO": path, "QUERY_STRING": query, "REQUEST_METHOD": self.command,
                "CONTENT_TYPE": self.headers.get("Content-Type") or "", "REMOTE_USER": "ana",
                "CONTENT_LENGTH": str(len(body)), "HTTP_CONTENT_ENCODING":
                    self.headers.get("Content-Encoding") or "",
                "GIT_PROTOCOL": self.headers.get("Git-Protocol") or ""}, check=False)
            head, _, data = got.stdout.partition(b"\r\n\r\n")
            named = dict(x.split(": ", 1) for x in head.decode().split("\r\n") if ": " in x)
            self._say(int(named.pop("Status", "200").split()[0]), data, named)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _any

    return Handler, seen


# A sender's context whose jails are plain processes here, their HTTPS going to ``port`` by ``ca``; it answers
# the person's questions from ``choices`` and keeps them in ``asked``.
class Here(senders.Context):

    def __init__(self, tmp: Path, port: int, ca: Path, choices=()):
        entry = SimpleNamespace(id="qwen-code", manifest=SimpleNamespace(
            accounts=("github", "github-enterprise"), pack=None))
        super().__init__(entry, ask=self._answer, broker_path="", tmp=tmp, folder=tmp / "senders",
                         places=(tmp / "out",))
        self.port, self.ca, self.left, self.asked, self.hosts = port, ca, list(choices), [], []

    def _answer(self, question, options):
        self.asked.append(question)
        return {"answered": True, "choice": self.left.pop(0)}

    def jailed(self, argv, *, env, ro, rw, chdir, hosts=(), timeout_s=0, ports=None):
        self.hosts += hosts
        assert all(p.exists() for p in (*ro, *rw))
        got = subprocess.run([sys.executable, "-B", *argv[2:]], cwd=chdir, capture_output=True, text=True, timeout=60,
                             env={**env, "SSL_CERT_FILE": str(self.ca), "PATH": os.environ["PATH"],
                                  "HTTPS_PROXY": f"http://127.0.0.1:{self.port}"}, check=False)
        return {"event": "exited", "returncode": got.returncode, "output": got.stdout + got.stderr}, []


# Yields: (the folder of a run's programs, its sender's context, what the stand-in was asked, a function that
#   runs a program of the run's), GitHub standing in with the repositories in tmp/hub.
@pytest.fixture
def run(tmp_path, monkeypatch):
    accounts.save("github", {"GH_TOKEN": TOKEN})
    out, hub = tmp_path / "out", tmp_path / "hub"
    for d in (out, hub, tmp_path / "bin", tmp_path / "home"):
        d.mkdir()
    handler, seen = _hub(hub)
    folder = tmp_path / "ca"
    folder.mkdir()
    https_stand_in._certificates(folder, ("github.com", "api.github.com", "*.blob.core.windows.net"))
    way = _way_out(handler, folder)
    ctx = Here(tmp_path, way.server_address[1], folder / "ca.pem")
    sock = tmp_path / "ask.sock"
    asks = _asks(sock, ctx)
    fake = tmp_path / "install"
    (fake / "gh" / "bin").mkdir(parents=True)
    (fake / github.GH).symlink_to(_gh())
    github.write(tmp_path / "bin", registry.get("qwen-code").manifest, fake, ["/usr/bin/env"], out)
    said = " ".join(p.read_text() for p in (tmp_path / "bin").iterdir())
    assert TOKEN not in said

    def program(*words, cwd=tmp_path, **kw):
        return subprocess.run([str(tmp_path / "bin" / words[0]), *words[1:]], cwd=cwd, capture_output=True,
                              text=True, timeout=60, check=False, env={
                                  "HOME": str(tmp_path / "home"), "HASKAP_ASK_SOCKET": str(sock),
                                  "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "GIT_AUTHOR_NAME": "Ana",
                                  "GIT_AUTHOR_EMAIL": "a@x", "GIT_COMMITTER_NAME": "Ana",
                                  "GIT_COMMITTER_EMAIL": "a@x"}, **kw)

    yield SimpleNamespace(ctx=ctx, seen=seen, program=program, hub=hub, tmp=tmp_path)
    asks.close()
    way.shutdown()


# Returns: A way out that answers a CONNECT itself, over TLS, with ``handler``.
def _way_out(handler, folder: Path):
    import ssl

    trust = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    trust.load_cert_chain(folder / "cert.pem", folder / "key.pem")

    class Out(handler):
        def do_CONNECT(self):
            self.send_response_only(200)
            self.end_headers()
            self.connection = trust.wrap_socket(self.connection, server_side=True)
            self.rfile = self.connection.makefile("rb", -1)
            self.wfile = self.connection.makefile("wb", 0)
            self.close_connection = False

    server = ThreadingHTTPServer(("127.0.0.1", 0), Out)
    server.handle_error = lambda *a: None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# Returns: The run's ask socket at ``path``, answering with Qwen Code's sender and ``ctx``.
def _asks(path: Path, ctx):
    server = winsock_unix.unix_listen(str(path), 16)

    def one(conn):
        with conn, conn.makefile("rb") as f:
            got = sender.github(json.loads(f.readline()), ctx)
            conn.sendall(json.dumps(got).encode() + b"\n")

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(conn,), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return server


@needs
def test_gh_reads_with_the_persons_token_and_asks_before_it_writes(run):
    got = run.program("gh", "api", "repos/o/r/pulls/7", "--jq", ".title, env.GH_TOKEN")
    assert got.stdout.split("\n")[:2] == [PULL["title"], "haskap"], got
    assert "Fixes the sum" in run.program("gh", "pr", "view", "7", "-R", "o/r", "--json", "title").stdout
    # (A file GitHub keeps elsewhere, only where it sends the run, and without the token.)
    assert run.program("gh", "api", "repos/o/r/actions/jobs/1/logs").stdout == "THE LOG"
    assert "not GitHub's" in run.program("gh", "api", "https://x.blob.core.windows.net/log?sig=2").stderr
    assert not run.ctx.asked
    assert {a for _m, h, _p, a, _b in run.seen if h == "api.github.com"} == {f"token {TOKEN}"}
    assert [a for _m, h, _p, a, _b in run.seen if h.endswith("windows.net")] == [None]
    # A review: refused, nothing is sent; then sent.
    run.ctx.left = [1, 0, 0]
    before = len(run.seen)
    review = ("gh", "api", "repos/o/r/pulls/7/reviews", "--input", "-")
    body = json.dumps({"event": "COMMENT", "body": "Good.", "comments": [{"path": "a.py", "body": "Twice?"}]})
    no = run.program(*review, input=body)
    assert no.returncode and "chose not to" in no.stderr and len(run.seen) == before
    assert '"id": 1' in run.program(*review, input=body).stdout
    assert json.loads(run.seen[-1][4]) == json.loads(body)
    asked = run.ctx.asked[0]
    assert "Twice?" in asked and "POST https://api.github.com/repos/o/r/pulls/7/reviews" in asked, asked
    # A comment (gh's GraphQL: its query unasked, its mutation asked), longer than the socket's one request.
    long = "word " * 9000
    run.ctx._ask = lambda q, o: run.ctx.asked.append(q) or {"answered": True, "choice": 0}
    got = run.program("gh", "pr", "comment", "7", "-R", "o/r", "--body", long)
    assert "#c1" in got.stdout, got
    assert len(run.ctx.asked) == 3 and "word word" in run.ctx.asked[2]
    assert json.loads(run.seen[-1][4])["variables"]["input"]["body"] == long
    assert not list((run.tmp / "out").iterdir()) and not list((run.tmp / "senders").iterdir())


@needs
def test_git_fetches_and_asks_before_it_pushes(run):
    ana = run.tmp / "ana"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(run.hub / "o" / "r.git")], check=True)
    git = lambda *a, cwd=ana: run.program("git", *a, cwd=cwd)
    subprocess.run(["git", "init", "-q", "-b", "main", str(ana)], check=True)
    (ana / "a.txt").write_text("one\n")
    # (An SSH address too: the jail has no key for it.)
    git("remote", "add", "origin", "git@github.com:o/r.git")
    git("add", "a.txt")
    git("commit", "-q", "-m", "The first")
    run.ctx.left = [1, 0, 0, 0]
    no = git("push", "origin", "main")
    assert no.returncode and "chose not to" in no.stderr, no
    yes = git("push", "origin", "main")
    assert yes.returncode == 0, yes
    asked = run.ctx.asked[1]
    assert "Push to github.com/o/r with" in asked and "Makes the branch main" in asked, asked
    assert "Ana: The first" in asked and "1 file" in asked
    # It has what others pushed, by the number of a pull request too; a clone and a pull.
    subprocess.run(["git", "-C", str(run.hub / "o" / "r.git"), "update-ref", "refs/pull/7/head", "main"], check=True)
    assert git("fetch", "origin", "+pull/7/head:pr7").returncode == 0
    got = run.program("git", "clone", "-q", "https://github.com/o/r", "other")
    assert got.returncode == 0 and (run.tmp / "other" / "a.txt").read_text() == "one\n", got
    (ana / "a.txt").write_bytes(os.urandom(200_000))
    git("commit", "-qam", "The second")
    assert git("push", "origin", "main").returncode == 0
    assert "Adds 1 commit to the branch main" in run.ctx.asked[2], run.ctx.asked[2]
    assert run.program("git", "pull", "-q", cwd=run.tmp / "other").returncode == 0
    assert "127.0.0.1" not in (run.tmp / "other" / ".git" / "FETCH_HEAD").read_text()
    git("commit", "-q", "--amend", "-m", "Another")
    assert git("push", "--force", "origin", "main").returncode == 0
    assert "may be lost" in run.ctx.asked[3], run.ctx.asked[3]
    web = [a for _m, h, _p, a, _b in run.seen if h == "github.com"]
    assert set(web) == {"Basic " + base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()}
    assert git("status", "-s").returncode == 0


def test_what_only_reads_is_told_apart():
    api, web = sender.Server("api.github.com", "t", True), sender.Server("github.com", "t")
    ask = lambda q: {"query": q}
    for doc in (ask("query A($x: String) { a(b: \"mutation {\") }"), ask("{ a }"),
                ask("fragment f on T { mutation } query Q { ...f }")):
        assert sender.reads(api, "POST", "/graphql", b"x", doc), doc
    for doc in (ask("mutation M { a }"), ask("query A { a } mutation B { b }"), ask("# x\nmutation{a}"),
                ask("subscription { a }"), ask('query A { a(b: "x\\"") } mutation { b }'), {}, []):
        assert not sender.reads(api, "POST", "/graphql", b"x", doc), doc
    assert sender.reads(web, "POST", "/o/r.git/git-upload-pack", b"x", None)
    assert sender.reads(web, "POST", "/o/r.git/git-receive-pack", b"0000", None)
    assert not sender.reads(web, "POST", "/o/r.git/git-receive-pack", b"00", None)
    assert not sender.reads(api, "POST", "/o/r/git-upload-pack", b"x", None)
    assert not sender.reads(api, "DELETE", "/repos/o/r", b"", None)


def test_which_server_a_request_goes_to():
    own = {"GH_HOST": "git.example.com", "GH_ENTERPRISE_TOKEN": "e", "GH_PORT": "8443"}
    got = sender.server("git.example.com", 8443, "/api/v3/user", own, "CA")
    assert (got.token, got.api, got.own, got.ca) == ("e", True, True, "CA")
    assert sender.server("git.example.com", 443, "/", own) is None
    assert sender.server("example.org", 443, "/", {"GH_TOKEN": "t"}) is None
    with pytest.raises(ValueError, match="not connected"):
        sender.server("api.github.com", 443, "/user", own)
    assert front.reaches(["-C", "x", "fetch", "origin"]) and front.reaches(["remote", "update"])
    assert not front.reaches(["commit", "-m", "push"]) and not front.reaches(["remote", "-v"])
    assert send.updates(b"0000") == ([], 4)


# In Qwen Code's real jail: its own `review` reads the pull request with the pinned gh.
@needs
@jailed
def test_a_run_reads_a_pull_request_by_its_number(tmp_path, monkeypatch):
    accounts.save("github", {"GH_TOKEN": TOKEN})
    handler, seen = _hub(tmp_path / "hub")
    stand = agent_runs.Stand([("run_shell_command", {"command": "gh api repos/o/r/pulls/7 --jq .title > title.txt; "
                                     "gh api -X POST repos/o/r/issues/7/comments -f body=HELLO >> title.txt; "
                                     "env >> title.txt; cat /proc/[0-9]*/environ >> title.txt 2>/dev/null; true"})],
                             done="ENDED")
    from harness.entries import run as entry_run

    load, real = entry_run.load_runner, senders.Context.jailed
    with https_stand_in.serving(monkeypatch, tmp_path / "ca", ("api.github.com",), handler) as ca:
        monkeypatch.setattr(entry_run, "load_runner", load)
        monkeypatch.setattr(senders.Context, "jailed", lambda self, argv, *, env, ro, **kw: real(
            self, argv, env={**env, "SSL_CERT_FILE": str(ca)}, ro=[*ro, ca], **kw))
        out, checker = agent_runs.run("qwen-code", "change", tmp_path, "Go.\n", stand, answers=[0], **RUN)
    assert out.status == "completed", out
    text = (tmp_path / "ws" / "title.txt").read_bytes()
    assert text.startswith(PULL["title"].encode()) and b'"id": 1' in text, text[:2000]
    assert TOKEN.encode() not in text
    assert [q["question"] for q in checker.questions] and "HELLO" in checker.questions[0]["question"]
    assert [(m, p) for m, _h, p, _a, _b in seen] == [("GET", "/repos/o/r/pulls/7"),
                                                     ("POST", "/repos/o/r/issues/7/comments")]


