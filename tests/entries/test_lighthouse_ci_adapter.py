# tests/entries/test_lighthouse_ci_adapter.py
# Purpose: Lighthouse CI's reach beyond a static site: the person's own app as its target
#   (network.target: app, a "target" input checked as its first page), their LHCI server at
#   its address's own port (network.account_ports), and its GitHub status checks (a task's
#   github-status: line; the person's GitHub account or their Lighthouse CI GitHub App token,
#   given to `lhci upload` only after they say yes to what it would post). Its plans offline,
#   its shim's question and record against a stand-in ask socket, and one whole jailed run: a
#   stand-in app on a loopback port, a real `lhci server` on another, and a stand-in GitHub
#   API, the question answered as the person would.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where Lighthouse
#   CI is not installed or there is no sandbox.

from __future__ import annotations

import http.server
import importlib.util
import json
import socket
import subprocess
import threading
from pathlib import Path
from typing import ClassVar

import pytest

from adapters.lighthouse_ci_adapter import runner
from harness.entries import accounts, install, registry
from harness.entries.contract import RunContext

GOOD = ("<!doctype html><html lang='en'><head><title>About</title>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'></head>"
        "<body><main><h1>About us</h1><p>We sell berries.</p></main></body></html>")
SHIM = Path(runner.__file__).parent / "shim" / "haskap_lhci.py"


def _entry():
    try:
        return registry.entries().get("lighthouse-ci")
    except ValueError:
        return None


def _shim():
    spec = importlib.util.spec_from_file_location("haskap_lhci_shim", SHIM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _repo(ws: Path, remote: str = "https://github.com/octo-org/berries.git") -> str:
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t",
           "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(ws)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "site"], check=True)
    subprocess.run([*git, "remote", "add", "origin", remote], check=True)
    return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True,
                          text=True).stdout.strip()


def _plan(tmp_path: Path, task: str = "", target: str | None = None, *, point: int = 0,
          as_check: bool = False, ws: Path | None = None):
    e = _entry()
    if e is None:
        pytest.skip("lighthouse-ci is not listed")
    inst = tmp_path / "inst"
    for rel in (runner.NODE, runner.BROWSER, runner.LHCI):
        (inst / rel).parent.mkdir(parents=True, exist_ok=True)
        (inst / rel).write_text("", encoding="utf-8")
    if ws is None:
        ws = tmp_path / "site"
        ws.mkdir(exist_ok=True)
        (ws / "index.html").write_text(GOOD, encoding="utf-8")
    (tmp_path / "task.md").write_text(task, encoding="utf-8")
    inputs = {"task": tmp_path / "task.md"}
    if target is not None:
        (tmp_path / "target.txt").write_text(target, encoding="utf-8")
        inputs["target"] = tmp_path / "target.txt"
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[point], install_dir=inst,
                     workspace=ws, outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                     inputs=inputs, connection="api_key", model="", proxy_port=0,
                     proxy_token="", as_check=as_check)
    return runner.RUNNER.prepare(ctx)


def _after(argv, flag: str) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == flag]


# ------------------------------------------------------------------ its manifest

def test_its_manifest_reaches_the_persons_app_and_server_and_asks_before_posting():
    e = _entry()
    if e is None:
        pytest.skip("lighthouse-ci is not listed")
    m = e.manifest
    assert m.network.target == "app" and m.network.web == "public"
    assert m.network.account_ports == {"LHCI_SERVER_BASE_URL": (9001,), "GH_HOST": (443,)}
    assert set(m.accounts) == {"lhci-server", "github", "lhci-github-app", "github-enterprise"}
    assert set(m.account_use) == set(m.accounts)
    for point in m.entry_points:
        assert "target" in {i.name for i in point.inputs}, point.id
    app = accounts.ACCOUNTS["lhci-github-app"]
    assert [f.env for f in app.fields] == ["LHCI_GITHUB_APP_TOKEN"] and app.fields[0].secret


# The person's LHCI server is reached at its URL's own port, wherever it is.
@pytest.mark.parametrize("url,want", [
    ("https://lhci.example.org", {"lhci.example.org": (443,)}),
    ("http://lhci.example.org:8080/", {"lhci.example.org": (8080,)}),
    ("http://localhost:9123", {"127.0.0.1": (9123,)}),
    ("http://192.168.1.20:9001", {"192.168.1.20": (9001,)})])
def test_its_server_is_reached_on_its_own_port(monkeypatch, url, want):
    from harness.entries import run as entry_run

    e = _entry()
    if e is None:
        pytest.skip("lighthouse-ci is not listed")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"LHCI_SERVER_BASE_URL": url,
                                                         "LHCI_TOKEN": "t"})
    assert entry_run.account_services(e.manifest) == want
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    assert entry_run.account_services(e.manifest) == {}


# Its GitHub Enterprise Server is reached by the host its account names, on 443 or its
# GH_PORT; and a server (or LHCI server) by a name on the person's private network is reached
# at the private address it has there (way_out.service_addresses), never at a loopback one.
def test_its_github_enterprise_server_and_a_private_name_are_reached(monkeypatch):
    from harness.entries import run as entry_run
    from harness.entries import way_out

    e = _entry()
    if e is None:
        pytest.skip("lighthouse-ci is not listed")
    ghe = {"GH_HOST": "ghe.corp.internal", "GH_ENTERPRISE_TOKEN": "t"}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(ghe))
    assert entry_run.account_services(e.manifest) == {"ghe.corp.internal": (443,)}
    monkeypatch.setattr(accounts, "env_for", lambda _m: {**ghe, "GH_PORT": "8443"})
    assert entry_run.account_services(e.manifest) == {"ghe.corp.internal": (443, 8443)}
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "LHCI_SERVER_BASE_URL": "http://lhci.corp.internal:9001", "LHCI_TOKEN": "t"})
    assert entry_run.account_services(e.manifest) == {"lhci.corp.internal": (9001,)}
    addresses = {"lhci.corp.internal": "10.20.30.40", "ghe.corp.internal": "192.168.7.9",
                 "evil.corp.internal": "127.0.0.1"}

    def getaddrinfo(host, port, *a, **k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addresses[host], port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    for name, ip in list(addresses.items())[:2]:
        found, why = way_out.service_addresses(name, local=False)
        assert not why and [a[1][0] for a in found] == [ip], (name, why)
    found, why = way_out.service_addresses("evil.corp.internal", local=False)
    assert found == () and why


# ------------------------------------------------------------------ its plans

def test_the_persons_app_is_its_first_page_on_both_entry_points(tmp_path, monkeypatch):
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    target = "http://127.0.0.1:3000/shop"
    argv = list(_plan(tmp_path, "url: http://127.0.0.1:3000/about\n", target).argv)
    assert _after(argv, "--url") == [target, "http://127.0.0.1:3000/about"]
    # Without a site folder of HTML it still has pages to check.
    ws = tmp_path / "empty"
    ws.mkdir()
    assert _after(list(_plan(tmp_path, "", target, ws=ws).argv), "--url") == [target]
    served = list(_plan(tmp_path, "", target, point=1).argv)
    assert _after(served, "--url") == [target] and "--check" in served
    for bad in ("not a url", "ftp://127.0.0.1/", "http://", "http://a b/"):
        with pytest.raises(ValueError, match="your app's address"):
            _plan(tmp_path, "", bad)


def test_its_github_status_checks_need_an_upload_a_repository_and_an_account(
        tmp_path, monkeypatch):
    ws = tmp_path / "site"
    ws.mkdir()
    (ws / "index.html").write_text(GOOD, encoding="utf-8")
    server = {"LHCI_SERVER_BASE_URL": "https://lhci.example.org", "LHCI_TOKEN": "build"}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(server))
    with pytest.raises(ValueError, match="git repository"):
        _plan(tmp_path, "lhci-upload: --target=lhci\ngithub-status: account\n", ws=ws)
    _repo(ws)
    for task, why in (("github-status: account\n", "lhci-upload"),
                      ("lhci-upload: --target=filesystem\ngithub-status: account\n",
                       "lhci-upload"),
                      ("lhci-upload: --target filesystem\ngithub-status: account\n",
                       "lhci-upload"),
                      ("lhci-upload: --target=lhci\ngithub-status: maybe\n", "whose token"),
                      ("lhci-upload: --target=lhci\ngithub-status: account\n",
                       "GitHub account"),
                      ("lhci-upload: --target=lhci\ngithub-status: app\n", "GitHub App")):
        with pytest.raises(ValueError, match=why):
            _plan(tmp_path, task, ws=ws)
    # Upstream's own options for where its token goes are never the task's.
    with pytest.raises(ValueError):
        _plan(tmp_path, "lhci-upload: --target=lhci --githubApiHost=https://evil.example\n",
              ws=ws)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {**server, "GH_TOKEN": "gh-secret",
                                                         "LHCI_GITHUB_APP_TOKEN": "app-secret"})
    got = _plan(tmp_path, "lhci-upload: --target=lhci\ngithub-status: account\n", ws=ws)
    argv = list(got.argv)
    assert _after(argv, "--github-status") == ["account"]
    assert _after(argv, "--github-api") == [runner.GITHUB_API]
    assert got.env["HASKAP_LHCI_GITHUB_TOKEN"] == "gh-secret"
    assert "HASKAP_LHCI_GITHUB_APP_TOKEN" not in got.env and "LHCI_GITHUB_TOKEN" not in got.env
    assert not any("secret" in a for a in argv)
    got = _plan(tmp_path, "lhci-upload: --target=temporary-public-storage\n"
                "github-status: app\n", ws=ws)
    assert got.env["HASKAP_LHCI_GITHUB_APP_TOKEN"] == "app-secret"
    assert "HASKAP_LHCI_GITHUB_TOKEN" not in got.env
    assert _after(list(got.argv), "--github-app-url") == [runner.GITHUB_APP_URL]
    # On the person's GitHub Enterprise Server: its token, kept for the shim as the
    # account's is, and its server's API (https://<host>/api/v3, or with its port).
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        **server, "GH_HOST": "GHE.corp.internal", "GH_ENTERPRISE_TOKEN": "ghe-secret"})
    got = _plan(tmp_path, "lhci-upload: --target=lhci\ngithub-status: enterprise\n", ws=ws)
    argv = list(got.argv)
    assert _after(argv, "--github-status") == ["enterprise"]
    assert _after(argv, "--github-api") == ["https://ghe.corp.internal/api/v3"]
    assert _after(argv, "--github-host") == ["ghe.corp.internal"]
    assert got.env["HASKAP_LHCI_GITHUB_TOKEN"] == "ghe-secret"
    assert not any("secret" in a for a in argv)
    for saved, api in (({"GH_HOST": "https://ghe.corp.internal:8443/"},
                        "https://ghe.corp.internal:8443/api/v3"),
                       ({"GH_HOST": "ghe.corp.internal", "GH_PORT": "8443"},
                        "https://ghe.corp.internal:8443/api/v3"),
                       ({"GH_HOST": "ghe.corp.internal", "GH_PORT": "443"},
                        "https://ghe.corp.internal/api/v3"),
                       ({"GH_HOST": "octo.ghe.com"}, "https://api.octo.ghe.com")):
        assert runner.github_enterprise_api({**saved, "GH_ENTERPRISE_TOKEN": "t"})[1] == api
    for bad in ("github.com", "not a host", "ghe.corp.internal:99999"):
        with pytest.raises(ValueError, match="server's name"):
            runner.github_enterprise_api({"GH_HOST": bad, "GH_ENTERPRISE_TOKEN": "t"})
    monkeypatch.setattr(accounts, "env_for", lambda _m: {**server, "GH_TOKEN": "gh-secret"})
    with pytest.raises(ValueError, match="GitHub Enterprise Server account"):
        _plan(tmp_path, "lhci-upload: --target=lhci\ngithub-status: enterprise\n", ws=ws)
    # Without the line, or acting as a check, no GitHub token is in the run.
    for env in (_plan(tmp_path, "lhci-upload: --target=lhci\n", ws=ws).env,
                _plan(tmp_path, "lhci-upload: --target=lhci\ngithub-status: account\n",
                      ws=ws, as_check=True).env):
        assert not any("GITHUB" in k for k in env)


# ------------------------------------------------------------------ its shim

def _collected(work: Path, results: list[dict]) -> None:
    d = work / ".lighthouseci"
    d.mkdir(parents=True)
    (d / "assertion-results.json").write_text(json.dumps(results), encoding="utf-8")


class _Asked:
    def __init__(self, choice):
        self.choice, self.questions = choice, []

    def __call__(self, question, choices):
        self.questions.append((question, choices))
        if self.choice is None:
            return {"answered": False, "why": "no answer"}
        return {"answered": True, "choice": self.choice, "answer": choices[self.choice]}


@pytest.mark.parametrize("by,choice,decision", [
    ("account", 0, "posted"), ("app", 0, "posted"), ("account", 1, "declined"),
    ("account", None, "unanswered")])
def test_the_person_is_shown_each_status_and_only_a_yes_gives_its_token(
        tmp_path, monkeypatch, by, choice, decision):
    shim = _shim()
    ws = tmp_path / "site"
    ws.mkdir()
    (ws / "index.html").write_text(GOOD, encoding="utf-8")
    commit = _repo(ws)
    work, out = tmp_path / "work", tmp_path / "out"
    _collected(work, [
        {"url": "http://127.0.0.1:3000/", "level": "error", "passed": False},
        {"url": "http://127.0.0.1:3000/", "level": "warn", "passed": False},
        {"url": "http://127.0.0.1:3000/about", "level": "warn", "passed": False}])
    monkeypatch.setenv("HASKAP_LHCI_GITHUB_TOKEN", "gh-secret")
    monkeypatch.setenv("HASKAP_LHCI_GITHUB_APP_TOKEN", "app-secret")
    asked = _Asked(choice)
    monkeypatch.setattr(shim, "ask_person", asked)
    args = shim.argparse.Namespace(github_status=by, repo=ws, work=work, out=out,
                                   github_api="https://api.github.com",
                                   github_app_url=runner.GITHUB_APP_URL)
    given = shim.confirm_github(args)
    [(question, choices)] = asked.questions
    assert "octo-org/berries" in question and commit[:12] in question
    assert "lhci/url/: failure (Failed 1 assertion(s))" in question
    assert "lhci/url/about: success (Passed with 1 warning(s))" in question
    assert choices == ["Post them", "Don't post"]
    if decision != "posted":
        assert given == {}
    elif by == "account":
        assert given == {"LHCI_GITHUB_TOKEN": "gh-secret",
                         "--githubApiHost": "https://api.github.com"}
    else:
        assert given == {"LHCI_GITHUB_APP_TOKEN": "app-secret",
                         "--githubAppUrl": runner.GITHUB_APP_URL}
    record = json.loads((out / "upload" / "github-status.json").read_text(encoding="utf-8"))
    assert record["decision"] == decision and record["repository"] == "octo-org/berries"
    assert record["commit"] == commit and len(record["statuses"]) == 2
    assert "secret" not in json.dumps(record)
    # Its outcome says what became of them.
    assert runner.github_said(out)


# On their GitHub Enterprise Server: the repository is read from a remote on its host as
# upload.js reads one (getGitHubRepoSlug(apiHost): the API address's host and port, a remote
# ending in .git), the question names the server, and only a yes gives the token, with its
# server's API.
@pytest.mark.parametrize("remote,slug", [
    ("https://ghe.corp.internal/octo-org/berries.git", "octo-org/berries"),
    ("git@ghe.corp.internal:octo-org/berries.git", "octo-org/berries"),
    ("ssh://git@ghe.corp.internal/team/site.git", "team/site"),
    ("https://ghe.corp.internal/octo-org/berries", ""),
    ("https://gitlab.example.org/octo-org/berries.git", "")])
def test_its_github_enterprise_status_checks_are_asked_on_the_servers_repository(
        tmp_path, monkeypatch, remote, slug):
    shim = _shim()
    ws = tmp_path / "site"
    ws.mkdir()
    (ws / "index.html").write_text(GOOD, encoding="utf-8")
    commit = _repo(ws, remote=remote)
    work, out = tmp_path / "work", tmp_path / "out"
    _collected(work, [{"url": "http://127.0.0.1:3000/", "level": "error", "passed": False}])
    monkeypatch.setenv("HASKAP_LHCI_GITHUB_TOKEN", "ghe-secret")
    asked = _Asked(0)
    monkeypatch.setattr(shim, "ask_person", asked)
    api = "https://ghe.corp.internal/api/v3"
    args = shim.argparse.Namespace(github_status="enterprise", repo=ws, work=work, out=out,
                                   github_api=api, github_host="ghe.corp.internal",
                                   github_app_url=runner.GITHUB_APP_URL)
    given = shim.confirm_github(args)
    record = json.loads((out / "upload" / "github-status.json").read_text(encoding="utf-8"))
    if not slug:
        assert given == {} and asked.questions == []
        assert record["decision"] == "no GitHub repository"
        return
    [(question, _choices)] = asked.questions
    assert f"{slug}, commit {commit[:12]}" in question
    assert "GitHub Enterprise Server account (ghe.corp.internal)" in question
    assert given == {"LHCI_GITHUB_TOKEN": "ghe-secret", "--githubApiHost": api}
    assert record["repository"] == slug and record["by"] == "enterprise"


def test_no_question_without_a_github_origin_and_no_secret_reaches_its_browser(
        tmp_path, monkeypatch):
    shim = _shim()
    ws = tmp_path / "site"
    ws.mkdir()
    (ws / "index.html").write_text(GOOD, encoding="utf-8")
    _repo(ws, remote="https://gitlab.example.org/me/site.git")
    _collected(tmp_path / "work", [{"url": "http://a/", "level": "error", "passed": False}])
    monkeypatch.setenv("HASKAP_LHCI_GITHUB_TOKEN", "gh-secret")
    asked = _Asked(0)
    monkeypatch.setattr(shim, "ask_person", asked)
    args = shim.argparse.Namespace(github_status="account", repo=ws, work=tmp_path / "work",
                                   out=tmp_path / "out", github_api="https://api.github.com",
                                   github_app_url="")
    assert shim.confirm_github(args) == {} and asked.questions == []
    assert json.loads((tmp_path / "out" / "upload" / "github-status.json").read_text(encoding="utf-8"))[
        "decision"] == "no GitHub repository"
    monkeypatch.setenv("LHCI_TOKEN", "build")
    assert not set(shim.quiet_env()) & set(shim.SECRETS)
    assert shim.build_context(None, False).get("LHCI_TOKEN") == "build"
    assert "HASKAP_LHCI_GITHUB_TOKEN" not in shim.build_context(None, False)


# ------------------------------------------------------------------ jailed

def _ready() -> bool:
    from tests.entries.test_web_way_out import _netjail_ready

    e = _entry()
    return e is not None and install.installed(e) is not None and _netjail_ready()


class _App(http.server.BaseHTTPRequestHandler):
    paths: ClassVar[list[str]] = []

    def do_GET(self):
        _App.paths.append(self.path)
        body = GOOD.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_a):
        pass


class _GitHub(http.server.BaseHTTPRequestHandler):
    posted: ClassVar[list[dict]] = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        _GitHub.posted.append({"path": self.path, "auth": self.headers.get("Authorization"),
                               "body": json.loads(body or b"{}")})
        self.send_response(201)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *_a):
        pass


def _serve(handler) -> http.server.ThreadingHTTPServer:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# A public-looking name and documentation address the gate's address check is pointed at
# the stand-in GitHub API for (the suite's gate admits only loopback otherwise).
GH_ADDR, GH_NAME = "203.0.113.21", "api.github-stand-in.org"


# A real `lhci server` (the installation's own) on a loopback port that is not 80, 443 or
# its default 9001, its SQLite database in the test's folder, and a project made on it as
# `lhci wizard` makes one. Yields: (its address, its project).
@pytest.fixture
def lhci_server(tmp_path):
    import time
    import urllib.request

    inst = install.installed(_entry())
    port = _free_port()
    log = (tmp_path / "lhci-server.log").open("wb")
    proc = subprocess.Popen(
        [str(inst / runner.NODE), str(inst / runner.LHCI), "server", f"--port={port}",
         "--storage.storageMethod=sql", "--storage.sqlDialect=sqlite",
         f"--storage.sqlDatabasePath={tmp_path / 'lhci.db'}"],
        stdout=log, stderr=subprocess.STDOUT, cwd=tmp_path, stdin=subprocess.DEVNULL,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    try:
        for _ in range(300):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.2)
        else:
            raise AssertionError((tmp_path / "lhci-server.log").read_text(encoding="utf-8"))
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/projects", method="POST",
            data=json.dumps({"name": "berries", "externalUrl": "", "baseBranch": "main",
                             "slug": ""}).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            project = json.loads(r.read())
        yield f"http://127.0.0.1:{port}", project
    finally:
        proc.terminate()
        proc.wait(20)
        log.close()


# Answers each question the run in ``run_dir`` asks with choice ``choice`` (as the person
# would on its page), until ``stop`` is set. Returns: the questions it answered.
def _answering(run_dir: Path, choice: int, stop: threading.Event) -> list[dict]:
    import time

    from harness.entries import ask_person

    answered: list[dict] = []

    def loop():
        while not stop.is_set():
            for q in ask_person.pending(run_dir):
                if all(a["id"] != q["id"] for a in answered):
                    ask_person.answer(run_dir, q["id"], choice=choice)
                    answered.append(q)
            time.sleep(0.2)

    threading.Thread(target=loop, daemon=True).start()
    return answered


# Its whole run, jailed: the person's app on a loopback port checked as its target, the build
# uploaded to their own `lhci server` on another port (its account's address, reached by
# network.account_ports and forwarded into the jail), and each page's status check posted to
# a stand-in GitHub API on their GitHub token, after the question is answered yes; answered
# no, nothing reaches GitHub and the rest of its upload is done.
@pytest.mark.skipif(not _ready(), reason="Lighthouse CI is not installed, or no sandbox")
@pytest.mark.parametrize("choice", [0, 1])
def test_it_checks_the_persons_app_uploads_to_their_server_and_posts_on_their_yes(
        tmp_path, monkeypatch, lhci_server, choice):
    import shutil
    import tempfile
    import urllib.request

    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import browser_gate, proxy

    url, project = lhci_server
    app, gh = _serve(_App), _serve(_GitHub)
    _App.paths, _GitHub.posted = [], []
    real = browser_gate.vetted

    def vetted(host, port, *, local):
        if host == GH_NAME:
            return ((socket.AF_INET, (GH_ADDR, port)),), ""
        if host == GH_ADDR:
            return ((socket.AF_INET, ("127.0.0.1", gh.server_address[1])),), ""
        return real(host, port, local=local)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    # (Its runner as imported here, so the stand-in GitHub API is the one its plan names.)
    monkeypatch.setattr(runner, "GITHUB_API", f"http://{GH_NAME}")
    load = entry_run.load_runner
    monkeypatch.setattr(entry_run, "load_runner",
                        lambda e: runner.RUNNER if e.id == "lighthouse-ci" else load(e))
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "LHCI_SERVER_BASE_URL": url, "LHCI_TOKEN": project["token"], "GH_TOKEN": "gh-secret"})
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("The berries app.\n", encoding="utf-8")
    commit = _repo(ws)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    task = tmp_path / "task.md"
    task.write_text("lhci-collect: --settings.onlyCategories=accessibility\n"
                    "lhci-upload: --target=lhci\ngithub-status: account\n", encoding="utf-8")
    target = tmp_path / "target.txt"
    target.write_text(f"http://127.0.0.1:{app.server_address[1]}/shop\n", encoding="utf-8")

    class Checker:
        def __init__(self) -> None:
            self.run_dir = run_dir

        async def check(self, action, **kw):
            raise AssertionError("Lighthouse CI runs no command to check")

    stop = threading.Event()
    answered = _answering(run_dir, choice, stop)
    ptmp = Path(tempfile.mkdtemp(prefix="hxl-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "lighthouse-ci", "check", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task, "target": target},
            connection="api_key", model="", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        stop.set()
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
        app.shutdown()
        gh.shutdown()
    out = tmp_path / "out"
    log = (out / "upload" / "upload.log").read_text(encoding="utf-8") if (out / "upload" / "upload.log") \
        .is_file() else ""
    assert outcome.status == "completed", (outcome, log)
    # The person's app was the page it checked.
    pages = json.loads((out / "lighthouse.json").read_text(encoding="utf-8"))["pages"]
    assert [p["page"] for p in pages] == ["shop"], pages
    assert "/shop" in _App.paths
    # Its build is on their server, on its own port.
    with urllib.request.urlopen(f"{url}/v1/projects/{project['id']}/builds", timeout=30) as r:
        builds = json.loads(r.read())
    assert [b["hash"] for b in builds] == [commit], builds
    # The person was asked, with what it would post, and its status went to GitHub on yes.
    [q] = answered
    assert "octo-org/berries" in q["question"] and "lhci/url/shop" in q["question"]
    if choice == 1:
        assert _GitHub.posted == [] and "No GitHub token set, skipping" in log
        assert "chose not to post" in outcome.detail
        return
    [posted] = _GitHub.posted
    assert posted["path"] == f"/repos/octo-org/berries/statuses/{commit}"
    assert posted["auth"] == "token gh-secret"
    assert posted["body"]["context"] == "lhci/url/shop"
    assert posted["body"]["target_url"].startswith(url)
    assert "GitHub accepted" in log
    assert "went to octo-org/berries" in outcome.detail
    # Its connections to the app (as its target) and the stand-in GitHub API (the public
    # web) are in the run's record.
    from harness.entries import way_out

    rows = [r for r in way_out.rows(run_dir) if r["allowed"]]
    assert {"target": f"127.0.0.1:{app.server_address[1]}", "app_target": True} \
        .items() <= next(r for r in rows if r.get("app_target")).items(), rows
    assert any(r.get("web") and GH_NAME in r["target"] for r in rows), rows


# The same on the person's GitHub Enterprise Server, jailed: its host (by a name of their
# network, the gate answering for it as for a service host their account names, network
# .account_ports GH_HOST, on its GH_PORT) is the only GitHub reached, its status posted to the
# server's own API (<api>/repos/<slug>/statuses/<commit>, the slug from the server's remote as
# upload.js reads it) on their server's token, after the question is answered yes.
@pytest.mark.skipif(not _ready(), reason="Lighthouse CI is not installed, or no sandbox")
def test_it_posts_on_the_persons_github_enterprise_server_on_their_yes(tmp_path, monkeypatch,
                                                                       lhci_server):
    import shutil
    import tempfile

    from harness.entries import broker, way_out
    from harness.entries import run as entry_run
    from harness.runtime import browser_gate, proxy

    url, project = lhci_server
    gh = _serve(_GitHub)
    _GitHub.posted = []
    port = gh.server_address[1]
    name, addr = "ghe.corp-stand-in.org", "203.0.113.31"
    real_vetted, real_connect = browser_gate.vetted, socket.create_connection

    def vetted(host, p, *, local):
        if host == name:
            return ((socket.AF_INET, (addr, p)),), ""
        return real_vetted(host, p, local=local)

    def connect(address, *a, **k):
        # (The address the gate gave for the server's name is the stand-in's.)
        if address[0] == addr:
            address = ("127.0.0.1", address[1])
        return real_connect(address, *a, **k)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    monkeypatch.setattr(socket, "create_connection", connect)
    # (Its API on the stand-in's plain HTTP, as its plan names it.)
    monkeypatch.setattr(runner, "github_enterprise_api",
                        lambda saved: (name, f"http://{name}:{port}/api/v3"))
    load = entry_run.load_runner
    monkeypatch.setattr(entry_run, "load_runner",
                        lambda e: runner.RUNNER if e.id == "lighthouse-ci" else load(e))
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "LHCI_SERVER_BASE_URL": url, "LHCI_TOKEN": project["token"], "GH_HOST": name,
        "GH_PORT": str(port), "GH_ENTERPRISE_TOKEN": "ghe-secret"})
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "index.html").write_text(GOOD, encoding="utf-8")
    commit = _repo(ws, remote=f"https://{name}:{port}/octo-org/berries.git")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    task = tmp_path / "task.md"
    task.write_text("lhci-collect: --settings.onlyCategories=accessibility\n"
                    "lhci-upload: --target=lhci\ngithub-status: enterprise\n", encoding="utf-8")

    class Checker:
        def __init__(self) -> None:
            self.run_dir = run_dir

        async def check(self, action, **kw):
            raise AssertionError("Lighthouse CI runs no command to check")

    stop = threading.Event()
    answered = _answering(run_dir, 0, stop)
    ptmp = Path(tempfile.mkdtemp(prefix="hxl-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "lighthouse-ci", "check", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        stop.set()
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
        gh.shutdown()
    out = tmp_path / "out"
    log = (out / "upload" / "upload.log").read_text(encoding="utf-8") if (out / "upload" / "upload.log") \
        .is_file() else ""
    assert outcome.status == "completed", (outcome, log)
    [q] = answered
    assert "octo-org/berries" in q["question"] and f"Server account ({name})" in q["question"]
    [posted] = _GitHub.posted
    assert posted["path"] == f"/api/v3/repos/octo-org/berries/statuses/{commit}"
    assert posted["auth"] == "token ghe-secret"
    assert "GitHub accepted" in log and "went to octo-org/berries" in outcome.detail
    # Nothing of it went to github.com, or anywhere on the public web.
    assert not any(r.get("web") for r in way_out.rows(run_dir)), way_out.rows(run_dir)
