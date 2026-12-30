# tests/entries/test_osv_scanner_registries.py
# Purpose: Checks OSV-Scanner's scan with the person's private registries (adapters/
#   osv_scanner_adapter/registries.py), jailed, against stand-ins: a pom.xml's packages from their
#   Maven repository, a private Go module from their own code host (cloned by git) and one from
#   their module proxy, each on their login, which never enters the sandbox: the jail holds a
#   placeholder, put right on the way out and only in requests that read (harness.entries
#   .intercept, LaunchPlan.keys_outside). And the words of its lines and accounts it cannot use.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where OSV-Scanner is
#   not installed or bubblewrap cannot start a sandbox.

from __future__ import annotations

import base64
import dataclasses
import hashlib
import io
import json
import os
import shutil
import subprocess
import zipfile
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from adapters.osv_scanner_adapter import runner as osv
from harness.entries import accounts, intercept, packs
from harness.entries import run as entry_run
from tests.entries.test_sbom_config_doc_entries import _ctx, _entry, _ready
from tests.entries.test_trivy_cluster_and_plugins import _run

KEY = "stand-in-registry-key-" + "7" * 20
needs_jail = pytest.mark.skipif(not _ready("osv-scanner"),
                                reason="osv-scanner or bubblewrap is missing")
POM = """<project><modelVersion>4.0.0</modelVersion>
  <groupId>com.acme</groupId><artifactId>shop</artifactId><version>1</version>
  <dependencies><dependency><groupId>com.acme</groupId><artifactId>till</artifactId>
  <version>2.0</version></dependency></dependencies></project>
"""
# The private package's own pom.xml, which pulls the vulnerable one in.
TILL = """<project><modelVersion>4.0.0</modelVersion>
  <groupId>com.acme</groupId><artifactId>till</artifactId><version>2.0</version>
  <dependencies><dependency><groupId>com.acme</groupId><artifactId>drawer</artifactId>
  <version>1.1</version></dependency></dependencies></project>
"""
DRAWER = """<project><modelVersion>4.0.0</modelVersion>
  <groupId>com.acme</groupId><artifactId>drawer</artifactId><version>1.1</version></project>
"""
LIB = {"go.mod": "module {m}\n\ngo 1.21\n",
       "till.go": "package till\n\n// Open opens it.\nfunc Open() string { return \"open\" }\n"}
MAIN = 'package main\n\nimport "{m}"\n\nfunc main() { println(till.Open()) }\n'


# Returns: The h1: hash go.sum has of ``files`` {name: bytes} (golang.org/x/mod/sumdb/dirhash).
def _h1(files: dict[str, bytes]) -> str:
    lines = "".join(f"{hashlib.sha256(files[n]).hexdigest()}  {n}\n" for n in sorted(files))
    return "h1:" + base64.b64encode(hashlib.sha256(lines.encode()).digest()).decode()


# Returns: (the module's files, its go.sum lines, its zip) of module ``m`` at v1.0.0.
def _module(m: str) -> tuple[dict[str, bytes], str, bytes]:
    files = {n: t.replace("{m}", m).encode() for n, t in LIB.items()}
    named = {f"{m}@v1.0.0/{n}": b for n, b in files.items()}
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as z:
        for n, b in named.items():
            z.writestr(n, b)
    return files, (f"{m} v1.0.0 {_h1(named)}\n"
                   f"{m} v1.0.0/go.mod {_h1({'go.mod': files['go.mod']})}\n"), blob.getvalue()


# A stand-in for the internet the scan reaches: api.osv.dev (package ``bad`` has one
# vulnerability), and ``answer(host, path, query)`` for the person's own servers, asked only with
# the login ``KEY`` (``fixed`` a version of ``bad`` without it). What it was asked is in ``seen``: (host, method, path, the login it had).
def _site(bad: str, vuln: dict, answer, git_root: Path | None = None, fixed: str = ""):
    seen: list[tuple[str, str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_a) -> None:
            pass

        def _say(self, code: int, body: bytes = b"", headers=()) -> None:
            self.send_response(code)
            for k, v in (*headers, ("Content-Length", str(len(body)))):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _any(self) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(size) if size else b""
            host, url = (self.headers.get("Host") or "").split(":")[0], urlsplit(self.path)
            auth = self.headers.get("Authorization") or ""
            login = (base64.b64decode(auth[6:]).decode() if auth.startswith("Basic ") else auth)
            seen.append((host, self.command, self.path, login))
            if host == "api.osv.dev":
                if url.path.endswith("/querybatch"):
                    asked = json.loads(body)["queries"]
                    out = {"results": [{"vulns": [{"id": vuln["id"], "modified": vuln["modified"]}]}
                                       if (q.get("package") or {}).get("name") == bad
                                       and not (fixed and q.get("version") == fixed) else {}
                                       for q in asked]}
                else:
                    out = vuln
                return self._say(200, json.dumps(out).encode(),
                                 (("Content-Type", "application/json"),))
            if login not in (KEY, f"Bearer {KEY}") and not login.endswith(":" + KEY):
                return self._say(401, b"", (("WWW-Authenticate", 'Basic realm="acme"'),))
            if git_root is not None:
                return self._git(url, body, git_root)
            got = answer(url.path)
            return self._say(404 if got is None else 200, got or b"")

        # git's own smart HTTP server (git http-backend).
        def _git(self, url, body: bytes, root: Path) -> None:
            env = {"PATH": os.environ["PATH"], "GIT_PROJECT_ROOT": str(root),
                   "GIT_HTTP_EXPORT_ALL": "1", "PATH_INFO": url.path, "QUERY_STRING": url.query,
                   "REQUEST_METHOD": self.command, "REMOTE_USER": "me",
                   "CONTENT_TYPE": self.headers.get("Content-Type") or "",
                   "CONTENT_LENGTH": str(len(body)),
                   "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding") or "",
                   "GIT_PROTOCOL": self.headers.get("Git-Protocol") or ""}
            got = subprocess.run(["git", "http-backend"], env=env, input=body, check=True,
                                 capture_output=True, timeout=30).stdout
            head, _, out = got.partition(b"\r\n\r\n")
            rows = [ln.split(": ", 1) for ln in head.decode().split("\r\n")]
            code = next((int(v.split()[0]) for k, v in rows if k == "Status"), 200)
            self._say(code, out, [(k, v) for k, v in rows if k != "Status"])

        do_GET = do_POST = do_HEAD = _any

    return Handler, seen


# Returns: The vulnerability of ``package`` (all its versions), as osv.dev gives one.
def _vuln(ecosystem: str, package: str, **more) -> dict:
    return {"schema_version": "1.7.0", "id": "OSV-2099-1", "modified": "2099-01-01T00:00:00Z",
            "published": "2099-01-01T00:00:00Z", "summary": "stand-in",
            "affected": [{"package": {"ecosystem": ecosystem, "name": package}, **more,
                          "ranges": [{"type": "ECOSYSTEM" if ecosystem == "Maven" else "SEMVER",
                                      "events": [{"introduced": "0"}]}]}]}


# Runs its scan (or its entry point ``point``) of the working copy ``files`` with ``saved`` accounts against ``site`` under
# ``hosts``, what its jail holds of them written down as it starts.
# Returns: (its outcome, its findings, what the jail held, the requests).
def _scan(tmp_path, monkeypatch, files: dict[str, str], saved: dict, hosts, site, task="\n",
          point="scan"):
    from tests.support.https_stand_in import serving

    for name, text in files.items():
        (tmp_path / "project" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "project" / name).write_text(text, encoding="utf-8")
    handler, seen = site
    with serving(monkeypatch, tmp_path / "tls", ("api.osv.dev", *hosts), handler) as ca:
        monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE", str(ca))
        load = entry_run.load_runner

        # The scan's own plan, its command started by one that writes down what the jail holds.
        def looking(entry):
            runner = load(entry)

            class Looking:
                def __getattr__(self, name):
                    return getattr(runner, name)

                def prepare(self, ctx):
                    plan = runner.prepare(ctx)
                    held = ctx.outputs_dir / "held.txt"
                    return dataclasses.replace(plan, argv=(
                        "/bin/sh", "-c", ('env > "$0"; "$@"; s=$?; cat "$HOME/.netrc" '
                        '"$HOME/.m2/settings.xml" "$HOME/.npmrc" >> "$0" 2>/dev/null; exit $s'),
                        str(held),
                        *(str(a) for a in plan.argv)))

            return Looking()

        monkeypatch.setattr(entry_run, "load_runner", looking)
        outcome, out, _asked = _run(tmp_path, monkeypatch, point, task, saved=saved,
                                    entry="osv-scanner")
    held = (out / "held.txt").read_text(encoding="utf-8")
    findings = (out / osv.scanner.FINDINGS)
    # The key is in nothing of the run's.
    for p in (tmp_path / "run").rglob("*"):
        if p.is_file() and not p.is_symlink():
            assert KEY.encode() not in p.read_bytes(), p
    return outcome, findings.read_text("utf-8") if findings.is_file() else "", held, seen


@needs_jail
def test_a_pom_is_resolved_by_the_persons_maven_repository_on_their_login(tmp_path, monkeypatch):
    base = "/repository/maven-public/com/acme"
    served = {f"{base}/till/2.0/till-2.0.pom": TILL, f"{base}/drawer/1.1/drawer-1.1.pom": DRAWER,
              **{f"{base}/{n}/maven-metadata.xml":
                 f"<metadata><groupId>com.acme</groupId><artifactId>{n}</artifactId><versioning>"
                 f"<versions><version>{v}</version></versions></versioning></metadata>"
                 for n, v in (("till", "2.0"), ("drawer", "1.1"))}}
    site = _site("com.acme:drawer", _vuln("Maven", "com.acme:drawer"),
                 lambda path: served[path].encode() if path in served else None)
    outcome, found, held, seen = _scan(
        tmp_path, monkeypatch, {"pom.xml": POM},
        {"MAVEN_REGISTRY_URL": "https://nexus.example.com/repository/maven-public",
         "MAVEN_REGISTRY_USERNAME": "me", "MAVEN_REGISTRY_PASSWORD": KEY},
        ("nexus.example.com",), site)
    assert outcome.status == "completed", (outcome, seen)
    # The package the private one pulls in was found and looked up.
    assert "com.acme:drawer" in found or "drawer" in found, (found[:3000], seen)
    assert ("nexus.example.com", "GET", f"{base}/till/2.0/till-2.0.pom", f"me:{KEY}") in seen
    assert "MAVEN_REGISTRY_PASSWORD=" in held and "${env.MAVEN_REGISTRY_PASSWORD}" in held
    # Nothing but osv.dev and the person's own repository was asked.
    assert {h for h, *_ in seen} == {"nexus.example.com", "api.osv.dev"}


@needs_jail
def test_its_go_call_analysis_clones_a_private_module_on_the_persons_login(tmp_path, monkeypatch):
    m = "git.example.com/acme/till.git"
    files, sums, _zip = _module(m)
    work = tmp_path / "till"
    work.mkdir()
    for n, b in files.items():
        (work / n).write_bytes(b)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "till"], ["tag", "v1.0.0"]):
        subprocess.run([*git, *args], cwd=work, check=True, capture_output=True, timeout=30)
    (tmp_path / "repos" / "acme").mkdir(parents=True)
    subprocess.run(["git", "clone", "-q", "--bare", str(work),
                    str(tmp_path / "repos" / "acme" / "till.git")], check=True, timeout=30)
    shutil.rmtree(work)
    site = _site(m, _vuln("Go", m, ecosystem_specific={
        "imports": [{"path": m, "symbols": ["Open"]}]}), None, tmp_path / "repos")
    outcome, found, held, seen = _scan(
        tmp_path, monkeypatch,
        {"go.mod": f"module git.example.com/acme/shop\n\ngo 1.21\n\nrequire {m} v1.0.0\n",
         "go.sum": sums, "main.go": MAIN.replace("{m}", m)},
        {"GITLAB_HOST": "git.example.com", "GITLAB_TOKEN": KEY}, ("git.example.com",), site)
    assert outcome.status == "completed", (outcome, seen)
    assert "OSV-2099-1" in found, (found[:3000], seen)
    asked = [(method, path) for h, method, path, login in seen
             if h == "git.example.com" and login == f"oauth2:{KEY}"]
    # (Go names the repository without its .git.)
    assert ("POST", "/acme/till/git-upload-pack") in asked, seen
    assert "machine git.example.com login oauth2 password " in held
    assert {h for h, *_ in seen} == {"git.example.com", "api.osv.dev"}, seen


@needs_jail
def test_its_go_call_analysis_uses_the_persons_module_proxy(tmp_path, monkeypatch):
    m = "corp.example.com/till"
    files, sums, blob = _module(m)
    served = {f"/{m}/@v/v1.0.0.info": b'{"Version":"v1.0.0","Time":"2024-01-01T00:00:00Z"}',
              f"/{m}/@v/v1.0.0.mod": files["go.mod"], f"/{m}/@v/v1.0.0.zip": blob}
    site = _site(m, _vuln("Go", m, ecosystem_specific={
        "imports": [{"path": m, "symbols": ["Open"]}]}), served.get)
    outcome, found, _held, seen = _scan(
        tmp_path, monkeypatch,
        {"go.mod": f"module corp.example.com/shop\n\ngo 1.21\n\nrequire {m} v1.0.0\n",
         "go.sum": sums, "main.go": MAIN.replace("{m}", m)},
        {"GO_PROXY_URL": "https://athens.example.com", "GO_PROXY_PASSWORD": KEY},
        ("athens.example.com",), site)
    assert outcome.status == "completed" and "OSV-2099-1" in found, (outcome, found[:2000], seen)
    assert ("athens.example.com", "GET", f"/{m}/@v/v1.0.0.zip", f"go:{KEY}") in seen, seen


# ---- Its plan ----

# Returns: Its scan's plan for ``task`` on ``files`` with ``saved`` accounts.
def _plan(tmp_path, monkeypatch, task: str, saved: dict, files: dict[str, str], point="scan"):
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    ctx = _ctx("osv-scanner", tmp_path, point=point, task=task)
    for name, text in files.items():
        (Path(ctx.workspace) / name).write_text(text, encoding="utf-8")
    return osv.RUNNER.prepare(ctx)


def test_what_each_account_and_line_gives_its_scan(tmp_path, monkeypatch):
    # Nothing connected and nothing named: the scan as it is, no key to hold.
    plan = _plan(tmp_path / "a", monkeypatch, "", {}, {"pom.xml": POM})
    assert plan.keys_outside == "" and plan.hosts == () and "native" not in plan.argv
    # A repository its own pom.xml names keeps Maven Central for the rest, and has the login
    # under the name that pom.xml gives it.
    named = POM.replace("</project>", "<repositories><repository><id>acme</id><url>"
                        "https://nexus.example.com/repo</url></repository></repositories></project>")
    saved = {"MAVEN_REGISTRY_URL": "https://nexus.example.com/repo",
             "MAVEN_REGISTRY_USERNAME": "me", "MAVEN_REGISTRY_PASSWORD": KEY}
    plan = _plan(tmp_path / "b", monkeypatch, "", saved, {"pom.xml": named})
    assert "--data-source" in plan.argv and "--maven-registry" not in plan.argv
    settings = (Path(plan.env["HOME"]) / ".m2" / "settings.xml").read_text("utf-8")
    assert "<id>acme</id>" in settings and KEY not in settings
    assert plan.keys_outside == "read" and KEY not in " ".join(map(str, plan.argv))
    # GitHub's private modules are the project's own owner's, or those a line names.
    go = {"go.mod": "module github.com/acme/shop\n"}
    plan = _plan(tmp_path / "c", monkeypatch, "", {"GH_TOKEN": KEY}, go)
    assert plan.env["GOPRIVATE"] == "github.com/acme" and plan.hosts == ("github.com",)
    plan = _plan(tmp_path / "d", monkeypatch, "hosts: git.example.org\ngo-private: "
                 "git.example.org/*, github.com/acme/till\n", {}, go)
    assert plan.env["GOPRIVATE"] == "git.example.org/*,github.com/acme/till"
    assert plan.hosts == ("git.example.org", "github.com")
    rules = {k: v for k, v in plan.env.items() if k.startswith("GIT_CONFIG_")}
    assert "ssh://git@git.example.org/" in rules.values()


def test_a_line_or_address_it_cannot_use_is_refused_in_plain_words(tmp_path, monkeypatch):
    for n, (task, saved, why) in enumerate((
            ("hosts: https://x.example.com/a\n", {}, "takes host names"),
            ("go-private: $(id)\n", {}, "takes module paths"),
            ("", {"MAVEN_REGISTRY_URL": "nexus"}, "is not one"),
            ("", {"GO_PROXY_URL": "http://athens.example.com", "GO_PROXY_PASSWORD": KEY},
             "https:// address only"))):
        with pytest.raises(ValueError, match=why):
            _plan(tmp_path / str(n), monkeypatch, task, saved, {"pom.xml": POM})


# Its accounts are its own scan's: its agent mode's host is given none of them.
def test_its_agent_mode_is_given_none_of_its_accounts():
    e = _entry("osv-scanner")
    assert "maven-registry" in e.manifest.accounts
    assert packs.for_host(e).manifest.accounts == ()
    assert packs.for_host(e).manifest.pack == e.manifest.pack


# A login kept outside goes only into requests that read.
def test_a_key_kept_outside_is_put_only_in_requests_that_read():
    for method, target, reads in (
            ("GET", "/maven/a.pom", True), ("HEAD", "/a", True), ("PUT", "/maven/a.pom", False),
            ("GET", "/a.git/info/refs?service=git-upload-pack", True),
            ("GET", "/a.git/info/refs?service=git-receive-pack", False),
            ("GET", "/a.git/info/refs?service=git%2Dreceive-pack", False),
            ("POST", "/a.git/git-upload-pack", True), ("POST", "/a.git/git-receive-pack", False),
            ("POST", "/api/v4/projects?x=/git-upload-pack", False), ("DELETE", "/a", False)):
        assert intercept._reads(method, target) is reads, (method, target)


# A registry on the person's own network at an http:// address, asked through the gate by a
# client that sends its whole URL to a proxy and by one that connects.
def test_a_key_is_put_in_for_a_server_at_an_http_address(tmp_path, monkeypatch):
    import socket
    import tempfile

    from harness.entries import way_out

    srv = socket.create_server(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    got: list[bytes] = []

    def serve() -> None:
        for _ in range(2):
            c, _a = srv.accept()
            got.append(c.recv(65536))
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            c.close()

    import threading

    threading.Thread(target=serve, daemon=True).start()
    saved = {"MAVEN_REGISTRY_URL": f"http://localhost:{port}/m", "MAVEN_REGISTRY_USERNAME": "me",
             "MAVEN_REGISTRY_PASSWORD": KEY}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    monkeypatch.setattr(accounts, "files_for", lambda _m: {})
    keys = intercept.plan(_entry("osv-scanner").manifest, here=True, every=True)
    (swap,) = keys.swaps
    # (A name of this computer is its address, which is how the jail reaches it.)
    assert swap.service.plain == (("127.0.0.1", port),)
    short = Path(tempfile.mkdtemp(prefix="hxt-", dir="/tmp"))
    up = way_out.HostsGate((), parent=short, services={"127.0.0.1": (port,)},
                           resolve=lambda _h, _p: ("127.0.0.1", port))
    gate = intercept.KeyGate(up.path, keys.swaps, parent=short, reading=True)
    basic = base64.b64encode(f"me:{swap.placeholder}".encode()).decode()
    try:
        for first, then in (
                (b"", (f"GET http://127.0.0.1:{port}/m/a.pom HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                      f"Authorization: Basic {basic}\r\n\r\n")),
                (f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode(),
                 (f"GET /m/a.pom HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Basic {basic}\r\n"
                 "Connection: close\r\n\r\n"))):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(20)
            s.connect(str(gate.path))
            if first:
                s.sendall(first)
                assert s.recv(4096).startswith(b"HTTP/1.1 200")
            s.sendall(then.encode())
            answer = b""
            while not answer.endswith(b"ok") and (chunk := s.recv(4096)):
                answer += chunk
            s.close()
            assert answer.startswith(b"HTTP/1.1 200") and answer.endswith(b"ok"), answer
    finally:
        gate.close()
        up.close()
        srv.close()
        shutil.rmtree(short, ignore_errors=True)
    real = base64.b64encode(f"me:{KEY}".encode())
    assert all(b"GET /m/a.pom" in g and real in g for g in got) and len(got) == 2, got
    assert [r["accounts"] for r in gate.records] == [["maven-registry"]] * 2
