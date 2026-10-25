# tests/installation/test_node_toolchain.py
# Purpose: Checks the supported Node path for web-application checks: the declared
#   toolchain, the package registry proxy only the preparation step may reach, how
#   a failed step's log is classified, and the lockfile and toolchain each check
#   records.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The registry tests run a local upstream. The sandboxed tests use the real Node
# from `./setup.sh install node`, the real npm and esbuild, and Chrome; they skip
# where Node is not installed unless HASKAP_NODE_TESTS=required.

from __future__ import annotations

import json
import os
import shutil
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.runtime import toolchains
from harness.specialists import deps

# The pinned versions, as config/toolchains.yaml declares them (the pin is the
# expectation; a pin bump does not need these tests edited).
NODE = toolchains.declared()["node"]

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "node-counter"

# What npm 11 printed for a dependency the registry does not have (captured
# through RegistryProxy), and what pip and npm print for the other kinds.
NPM_404 = """npm error code E404
npm error 404 Not Found - GET http://127.0.0.1:4873/@haskap-fixture/count-format/-/count-format-1.0.0.tgz - Not found
npm error 404
npm error 404  The requested resource '@haskap-fixture/count-format@http://127.0.0.1:4873/@haskap-fixture/count-format/-/count-format-1.0.0.tgz' could not be found or you do not have permission to access it.
"""
PIP_MISSING = "ERROR: No matching distribution found for requests==2.32.3\n"
NPM_LOCK = ("npm error `npm ci` can only install packages when your package.json and "
            "package-lock.json or npm-shrinkwrap.json are in sync. Please update your lock file "
            "with `npm install` before continuing.\nnpm error Missing: left-pad@1.3.0 from lock file\n")
NPM_OFFLINE = "npm error code ENOTFOUND\nnpm error request to https://registry.npmjs.org/x failed, reason: getaddrinfo ENOTFOUND registry.npmjs.org\n"
ESBUILD = 'X [ERROR] Could not resolve "./format.js"\n\n    src/main.js:2:24:\n'


# Checks that deps.diagnose classifies npm and pip logs as an unavailable
# dependency, a lockfile mismatch, a network need or a plain failure, naming what
# is missing.
@pytest.mark.parametrize("log,kind,missing", [
    (NPM_404, "dependency_unavailable", ["@haskap-fixture/count-format"]),
    (PIP_MISSING, "dependency_unavailable", ["requests==2.32.3"]),
    (NPM_LOCK, "lockfile_mismatch", ["left-pad@1.3.0"]),
    (NPM_OFFLINE, "network_needed", []),
    (ESBUILD, "failed", []),
])
def test_a_failed_step_s_log_says_which_kind_of_failure_it_is(log, kind, missing):
    got = deps.diagnose(log)
    assert got["kind"] == kind and got["missing"] == missing


# Checks that deps.lockfile records the fixture's package-lock.json version, its
# sha256 and its package count.
def test_the_lockfile_is_recorded_with_its_digest():
    got = deps.lockfile(FIXTURE)
    assert got["file"] == "package-lock.json" and got["lockfile_version"] == 3
    assert len(got["sha256"]) == 64 and got["packages"] >= 2


# ------------------------------------------------------------------ the registry

# Local stand-in npm registry: serves left-pad's metadata and tarball, 404 for
# anything else, and records each request's path and headers in `seen`.
class _Upstream(BaseHTTPRequestHandler):
    seen: list = []   # noqa: RUF012 - shared with the test

    # Silences the request log.
    def log_message(self, *a):
        pass

    # Records the request and answers from the fixed left-pad responses.
    def do_GET(self):
        type(self).seen.append((self.path, dict(self.headers)))
        if self.path == "/left-pad":
            body, code = json.dumps({"name": "left-pad"}).encode(), 200
        elif self.path == "/left-pad/-/left-pad-1.3.0.tgz":
            body, code = b"TARBALL", 200
        else:
            body, code = b'{"error":"Not found"}', 404
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# Provides, per test, a factory of RegistryProxy instances in front of a local
# _Upstream server; stops every proxy and the server afterwards.
@pytest.fixture
def registry(tmp_path):
    _Upstream.seen = []
    up = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    made = []

    # Creates and remembers a RegistryProxy on a new Unix socket with a shared cache;
    # keyword arguments go to RegistryProxy.
    def make(**kw):
        r = deps.RegistryProxy(tmp_path / f"r{len(made)}" / "npm.sock", cache_dir=tmp_path / "cache",
                               upstream=f"http://127.0.0.1:{up.server_address[1]}",
                               log_path=tmp_path / "registry.jsonl", **kw)
        made.append(r)
        return r
    yield make
    for r in made:
        r.stop()
    up.shutdown()
    up.server_close()


# Sends one HTTP request over the proxy's Unix socket with optional extra header
# lines.
# Returns: (status code, body bytes).
def _ask(sock: Path, method: str, path: str, headers: str = "") -> tuple[int, bytes]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(str(sock))
    s.sendall(f"{method} {path} HTTP/1.1\r\nHost: x\r\n{headers}Content-Length: 0\r\n"
              "Connection: close\r\n\r\n".encode())
    data = b""
    while chunk := s.recv(65536):
        data += chunk
    s.close()
    head, _, body = data.partition(b"\r\n\r\n")
    return int(head.split()[1]), body


# Checks that a tarball is fetched upstream once and then served from the host
# cache, while package metadata goes upstream.
def test_packages_and_tarballs_are_fetched_once_and_then_served_from_the_host_cache(registry):
    r = registry()
    assert _ask(r.socket_path, "GET", "/left-pad/-/left-pad-1.3.0.tgz") == (200, b"TARBALL")
    assert _ask(r.socket_path, "GET", "/left-pad/-/left-pad-1.3.0.tgz") == (200, b"TARBALL")
    assert _ask(r.socket_path, "GET", "/left-pad")[0] == 200
    assert [p for p, _ in _Upstream.seen] == ["/left-pad/-/left-pad-1.3.0.tgz", "/left-pad"]
    assert [x["source"] for x in r.requests] == ["upstream", "cache", "upstream"]


# Proves the proxy's boundary: non-GET methods get 405, path escapes and npm
# account routes get 403, queries are not passed on, and Authorization and Cookie
# headers never reach the upstream.
def test_nothing_but_package_downloads_is_served_and_no_credential_is_passed_on(registry):
    r = registry()
    assert _ask(r.socket_path, "POST", "/-/npm/v1/security/advisories/bulk")[0] == 405
    assert _ask(r.socket_path, "PUT", "/left-pad")[0] == 405
    for bad in ("/../../etc/passwd", "/left-pad/../x", "//evil.example/x", "/-/whoami",
                "/left-pad/-/../../x.tgz"):
        assert _ask(r.socket_path, "GET", bad)[0] == 403, bad
    _ask(r.socket_path, "GET", "/left-pad?write=1")
    assert all("?" not in p for p, _ in _Upstream.seen), "no query is passed on"
    _ask(r.socket_path, "GET", "/left-pad", "Authorization: Bearer npm_SECRET\r\nCookie: a=b\r\n")
    (_, sent) = [x for x in _Upstream.seen if x[0] == "/left-pad"][-1]
    assert not {k.lower() for k in sent} & {"authorization", "cookie"}
    assert {x["source"] for x in r.requests if x["status"] in (403, 405)} == {"refused"}


# Checks that a 404 package is listed as missing in the proxy summary.
def test_a_package_the_registry_does_not_have_is_reported_missing(registry):
    r = registry()
    assert _ask(r.socket_path, "GET", "/@haskap-fixture%2fnope")[0] == 404
    assert r.summary()["missing"] == ["/@haskap-fixture%2fnope"]


# Checks that an offline proxy serves only cached tarballs and reaches no upstream.
def test_offline_the_host_cache_alone_answers(registry):
    registry().fetch("/left-pad/-/left-pad-1.3.0.tgz", tarball=True, corgi=False)
    off = registry(offline=True)
    assert _ask(off.socket_path, "GET", "/left-pad/-/left-pad-1.3.0.tgz") == (200, b"TARBALL")
    assert _ask(off.socket_path, "GET", "/left-pad")[0] == 404
    assert len(_Upstream.seen) == 1


# ------------------------------------------------------------------ the toolchain

# Checks that a Node folder counts as installed only with a marker holding the
# declared sha256.
def test_only_the_declared_and_checked_node_counts_as_installed(tmp_path, monkeypatch):
    from harness.runtime import toolchains

    monkeypatch.delenv("HASKAP_TOOLCHAINS", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert toolchains.node() is None and toolchains.path_entries() == []
    home = toolchains.node_home()
    (home / "bin").mkdir(parents=True)
    (home / "bin" / "node").write_text("")
    assert toolchains.node() is None, "no checked marker"
    (home / ".haskap-sha256").write_text("0" * 64)
    assert toolchains.node() is None, "a marker for other bytes"
    (home / ".haskap-sha256").write_text(toolchains.declared()["node"]["sha256"])
    assert toolchains.node()["version"] == toolchains.declared()["node"]["version"]


# Checks that a host uv that is not the pinned one is used by its own path, and its
# folder is not put ahead of PATH.
def test_a_uv_found_on_the_hosts_path_is_used_but_never_put_first_on_path(tmp_path, monkeypatch):
    from harness.runtime import toolchains

    monkeypatch.delenv("HASKAP_TOOLCHAINS", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    host_bin = tmp_path / "host-bin"
    host_bin.mkdir()
    (host_bin / "uv").write_text("#!/bin/sh\n")
    (host_bin / "uv").chmod(0o755)
    (host_bin / "python3").write_text("#!/bin/sh\n")
    (host_bin / "python3").chmod(0o755)
    monkeypatch.setenv("PATH", f"/usr/bin:/bin:{host_bin}")
    assert toolchains.pinned_uv() is None
    assert toolchains.uv() == host_bin / "uv"
    assert toolchains.path_entries() == []
    assert toolchains.on_path({"PATH": "/usr/bin"})["PATH"].split(":")[0] == "/usr/bin"


# ------------------------------------------------------------------ in the sandbox

# Returns: the node-counter copy's own launch (package.json's start script, `npm ci` and its
#   build script: harness.specialists.launch.resolve), with the shell lines `prepare` and
#   `build` instead of its steps when given.
def _launch(app: Path, *, prepare: str = "", build: str = "") -> dict:
    from harness.specialists import launch

    rec = launch.resolve(app, None)
    assert rec["status"] == "resolved", rec["problems"]
    [svc] = rec["services"]
    svc.update({k: ["bash", "-c", v] for k, v in (("prepare", prepare), ("build", build)) if v})
    return rec


# Fixture (per test) that skips, or fails under HASKAP_NODE_TESTS=required, when
# the pinned Node is not installed; also requires the browser.
@pytest.fixture
def node_ok():
    from harness.runtime import toolchains
    from tests.planning.test_specialists import _need_browser

    _need_browser()
    if toolchains.node() is None:
        if os.environ.get("HASKAP_NODE_TESTS") == "required":
            pytest.fail("Node is not installed: ./setup.sh install node")
        pytest.skip("Node is not installed (./setup.sh install node)")


# Copies the node-counter fixture to tmp_path/<name> and returns the copy.
def _copy(tmp_path: Path, name: str) -> Path:
    dest = tmp_path / name
    shutil.copytree(FIXTURE, dest)
    return dest


# Checks the fixture app in the sandbox: preparation records the pinned Node, npm,
# network and lockfile; the build runs esbuild and cannot reach the registry; the
# app serves and passes a click check; the registry log lists the esbuild
# downloads.
@pytest.mark.browser
def test_the_node_application_is_prepared_built_served_and_checked(tmp_path, node_ok):
    from harness.specialists import browser

    app = _copy(tmp_path, "app")
    (app / "src" / "counter.js").write_text("export function next(count) {\n  return count + 1;\n}\n")
    # What the preparation step can see: the environment and the user's npm
    # configuration, written where the check records it.
    cfg = _launch(app, prepare="env | sort > prep-env.txt; ls -a ~ > prep-home.txt; npm ci",
                  # The pinned node itself probes the registry cache's address (curl
                  # may not be installed, and a probe that cannot run would print the
                  # "not reachable" line without having tried).
                  build="npm run build && node -e \"fetch('http://127.0.0.1:4873/esbuild', "
                        "{signal: AbortSignal.timeout(3000)}).then(() => console.log('REACHED'), "
                        "e => console.log('registry: not reachable from the build: ' + "
                        "((e.cause && e.cause.code) || e.name)))\"")
    art = tmp_path / "art"
    s = browser.open_session(app, art, cfg, seconds=300)
    try:
        prep, build, start = s.phases
        assert prep["exit_code"] == 0 and prep["toolchain"]["node"] == NODE["version"]
        assert prep["toolchain"]["npm"] == NODE["npm"] and prep["network"] == "registry"
        assert prep["lockfile"] == deps.lockfile(FIXTURE)
        assert build["exit_code"] == 0 and start["ready"]
        s.request({"op": "goto", "path": "/"})
        s.request({"op": "click", "selector": "#inc"})
        got = s.request({"op": "assert_text", "selector": "#count", "text": "1"})
        assert got["assertion"]["passed"]
    finally:
        out = s.close()
    assert out["blocked"] == []
    built = (art / "build-web.log").read_text()
    assert "esbuild 0.28.2 wrote dist/app.js" in built
    assert "registry: not reachable from the build" in built and "REACHED" not in built
    reg = json.loads((art / "registry.json").read_text())
    assert reg["requests"] >= 2 and not reg["refused"]
    assert {r["path"] for r in map(json.loads, (art / "registry.jsonl").read_text().splitlines())} \
        >= {"/esbuild/-/esbuild-0.28.2.tgz", "/@esbuild/linux-x64/-/linux-x64-0.28.2.tgz"}


# Proves that the preparation step's environment holds no API key or npm token
# from the host.
@pytest.mark.browser
def test_the_preparation_step_sees_no_credential_and_no_home(tmp_path, node_ok, monkeypatch):
    from harness.specialists import browser

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-appear-000000")
    monkeypatch.setenv("NPM_TOKEN", "npm_should_not_appear")
    app = _copy(tmp_path, "app")
    cfg = _launch(app, prepare="env | sort > /tmp/env.txt; cp /tmp/env.txt prep-env.txt; "
                               "ls -a ~ > prep-home.txt; npm ci")
    art = tmp_path / "art"
    s = browser.open_session(app, art, cfg, seconds=300)
    s.close()
    # The copy is gone with the session; the log of what it saw is not.
    seen = (art / "prepare-web.log").read_text()
    assert "sk-ant-should-not-appear" not in seen and "npm_should_not_appear" not in seen


# Checks, through the engine's launch check, that a change adding a package the registry
# lacks fails the candidate's launch at preparation (blocking, told to its builder) with the
# missing package in the evidence, while the same launch on the base revision becomes ready.
@pytest.mark.browser
def test_a_dependency_the_registry_does_not_have_fails_the_candidate_s_launch(tmp_path, node_ok):
    from tests.execution.test_launch_contract import engine_check

    base = _copy(tmp_path, "base")
    app = _copy(tmp_path, "needs")
    add_unavailable_dependency(app)
    r, _h = engine_check(tmp_path, app, base=base)
    assert (r.outcome, r.classification, r.blocking) == ("failed", "launch", True), r.summary
    assert any("dependency preparation failed" in e for e in r.evidence)
    assert any("@haskap-fixture/count-format" in e for e in r.evidence)
    assert "on the base revision the same launch became ready" in r.evidence


# Checks, through the engine's launch check, that a build broken by the change fails the
# candidate's launch (blocking) with the esbuild error in the evidence, while the same launch
# on the base revision becomes ready.
@pytest.mark.browser
def test_a_build_the_change_breaks_is_the_change_s(tmp_path, node_ok):
    from tests.execution.test_launch_contract import engine_check

    base = _copy(tmp_path, "base")
    app = _copy(tmp_path, "broken")
    (app / "src" / "main.js").write_text('import { next } from "./counter.js";\n'
                                         'import { format } from "./format.js";\n')
    r, _h = engine_check(tmp_path, app, base=base)
    assert (r.outcome, r.classification, r.blocking) == ("failed", "launch", True), r.summary
    assert any('Could not resolve "./format.js"' in e for e in r.evidence), r.evidence
    assert "on the base revision the same launch became ready" in r.evidence


# Edits package.json and package-lock.json in `app` to depend on
# @haskap-fixture/count-format 1.0.0, which the registry does not have.
def add_unavailable_dependency(app: Path) -> None:
    pkg = json.loads((app / "package.json").read_text())
    pkg["dependencies"] = {"@haskap-fixture/count-format": "1.0.0"}
    (app / "package.json").write_text(json.dumps(pkg, indent=2) + "\n")
    lock = json.loads((app / "package-lock.json").read_text())
    lock["packages"][""]["dependencies"] = {"@haskap-fixture/count-format": "1.0.0"}
    lock["packages"]["node_modules/@haskap-fixture/count-format"] = {
        "version": "1.0.0",
        "resolved": "https://registry.npmjs.org/@haskap-fixture/count-format/-/count-format-1.0.0.tgz",
        "integrity": "sha512-" + "A" * 86 + "==", "license": "MIT"}
    (app / "package-lock.json").write_text(json.dumps(lock, indent=2) + "\n")
