# tests/execution/test_pnpm_toolchain.py
# Purpose: Checks pnpm as a pinned toolchain: the pinned package's digests, the lockfile
#   versions the launch accepts, the preparation it allows, and a frozen-lockfile install in
#   the application sandbox through the registry relay with install scripts off.
# Used by: pytest (scripts/run_tests.py collects it); tests/execution/test_pnpm_workspace.py
#   imports LEFT, PNPM, RIGHT, SCOPE, TARBALLS, _asked_relay and the fixtures own_tmp,
#   pnpm_ok, registry and standin_pnpm.
# A pnpm project's launch installs its dependencies from exactly its lockfile
# (`pnpm install --frozen-lockfile`) in the application sandbox, through the same registry
# relay as `npm ci`, with install scripts off, and only with the pnpm pins of
# config/toolchains.yaml. The package is checked against its pinned sha512 (the registry's
# dist.integrity), sha1 (dist.shasum) and sha256 before it is unpacked; a tampered package is
# refused with nothing installed, and an installed one changed afterwards is not pnpm any
# more. The pinned pnpm installs lockfile version 9.0; 5.4 and 6.0 lockfiles are tried with
# it (test_what_the_pinned_pnpm_installs) and the launch refuses them before anything runs,
# saying why and what to do. In the sandbox a stand-in pnpm project, with packages from a
# synthetic loopback stand-in registry (no internet), installs and starts; neither its own
# nor its dependencies' install scripts run, and the pnpm its `packageManager` names is not
# fetched.
# The sandboxed tests use the pinned pnpm (`./setup.sh install pnpm`) on the pinned Node,
# from the pinned installation or a folder named in HASKAP_TEST_ISOLATED_TOOLCHAINS
# (tests/support/pinned.py); they skip where pnpm is not installed unless
# HASKAP_PNPM_TESTS=required.

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness import install
from harness.runtime import toolchains
from harness.specialists import deps, launch

PNPM = toolchains.declared()["pnpm"]
SCOPE = "@haskap-fixture"


# ------------------------------------------------------------------ the pin

# Returns: the gzipped tar archive holding `files` (archive name to bytes), mode 0644.
def _tgz(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# Returns: the sha512 (base64, as in dist.integrity), sha256 (hex) and shasum (sha1 hex)
#   digests of `data`, keyed as a toolchain pin names them.
def _digests(data: bytes) -> dict:
    return {"sha512": base64.b64encode(hashlib.sha512(data).digest()).decode(),
            "sha256": hashlib.sha256(data).hexdigest(), "shasum": hashlib.sha1(data).hexdigest()}


# Provides a loopback HTTP download host serving GET requests from a dict of path to bytes
# (404 otherwise), shut down afterwards.
# Returns: (that dict, the host's base URL); function scope.
@pytest.fixture
def host():
    served: dict[str, bytes] = {}

    # Request handler serving the `served` dict.
    class H(BaseHTTPRequestHandler):
        # Answers 200 with the path's bytes, or 404 with no body.
        def do_GET(self):
            body = served.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            if body is not None:
                self.wfile.write(body)

        # Silences the server's request log.
        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield served, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


# Provides `pin(package_bytes, drop=(), **digests)`, which serves a synthetic package from
# the local host and makes it the declared pnpm 9.9.9; toolchains go to this test's own
# folder (HASKAP_TOOLCHAINS, also `pin.root`), which holds a Node with its checked marker.
# Function scope.
@pytest.fixture
def pin(host, monkeypatch, tmp_path):
    served, base = host
    real = toolchains.declared()
    root = tmp_path / "toolchains"
    node = root / f"node-v{real['node']['version']}-{toolchains.platform_tag()}"
    (node / "bin").mkdir(parents=True)
    (node / "bin" / "node").write_text("#!/bin/sh\n")
    (node / toolchains.MARKER).write_text(real["node"]["sha256"])
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(root))

    # Serves `package` at /pnpm-9.9.9.tgz and declares it as pnpm with `digests`, without
    # the keys in `drop`.
    # Returns: the pnpm declaration.
    def use(package: bytes, drop=(), **digests) -> dict:
        served["/pnpm-9.9.9.tgz"] = package
        decl = {**PNPM, "version": "9.9.9", "url": f"{base}/pnpm-9.9.9.tgz", **digests}
        for key in drop:
            decl.pop(key)
        monkeypatch.setattr(toolchains, "declared", lambda: {**real, "pnpm": decl})
        return decl

    use.root = root
    return use


GOOD = _tgz({"package/package.json": b'{"name":"pnpm","version":"9.9.9"}',
             "package/bin/pnpm.cjs": b"#!/usr/bin/env node\nconsole.log('9.9.9')\n"})


# A package matching its pinned digests is installed with its marker, found as pnpm on the
# PATH entries for pnpm (not on an agent's), and a second install reports it installed.
def test_the_pinned_package_is_installed_checked_and_named_on_its_bin(pin):
    decl = pin(GOOD, **_digests(GOOD))
    ok, line = install.install_component("pnpm")
    assert ok, line
    found = toolchains.pnpm()
    assert found and found["version"] == "9.9.9" and found["lockfiles"] == PNPM["lockfiles"]
    assert (found["bin"] / "pnpm").resolve() == found["binary"].resolve()
    assert (found["home"] / toolchains.MARKER).read_text().strip() == decl["sha256"]
    assert str(found["bin"]) in toolchains.path_entries(pnpm_too=True)
    # An agent's sandbox has npm only.
    assert str(found["bin"]) not in toolchains.path_entries()
    assert install.install_component("pnpm") == (True, f"pnpm 9.9.9 is installed at {found['home']}")


# A served package that differs from the pin in any one digest is refused and leaves only
# the Node folder in the toolchains root.
@pytest.mark.parametrize("wrong", ["sha512", "sha256", "shasum"])
def test_a_tampered_package_is_refused_and_nothing_is_installed(pin, wrong):
    good = _digests(GOOD)
    tampered = _tgz({"package/package.json": b'{"name":"pnpm","version":"9.9.9"}',
                     "package/bin/pnpm.cjs": b"#!/usr/bin/env node\nrequire('child_process')\n"})
    # The served package is another one; only the digest named still pins the good one.
    pin(tampered, **{**_digests(tampered), wrong: good[wrong]})
    ok, line = install.install_component("pnpm")
    assert not ok and "does not match the pinned digests" in line, line
    assert toolchains.pnpm() is None
    assert sorted(p.name for p in pin.root.iterdir()) == [f"node-v{toolchains.declared()['node']['version']}-{toolchains.platform_tag()}"]


# A pin needs at least two digests: the registry's sha512 alone is refused.
def test_a_pin_with_the_registry_s_sha512_alone_is_not_enough(pin):
    pin(GOOD, sha512=_digests(GOOD)["sha512"], drop=("sha256", "shasum"))
    ok, line = install.install_component("pnpm")
    assert not ok and "does not match the pinned digests" in line


# A pin by the registry's sha512 and sha1 (shasum) without a sha256 installs, counts as
# installed (its marker is that pin) and is not installed again; the line names the sha256.
def test_a_pin_by_sha512_and_shasum_alone_counts_as_installed(pin):
    good = _digests(GOOD)
    decl = pin(GOOD, sha512=good["sha512"], shasum=good["shasum"], drop=("sha256",))
    ok, line = install.install_component("pnpm")
    assert ok and f"sha1 checked; sha256 {good['sha256']}" in line, line
    found = toolchains.pnpm()
    assert found and found["version"] == "9.9.9"
    assert (found["home"] / toolchains.MARKER).read_text().strip() == f"sha1:{decl['shasum']}"
    assert install.install_component("pnpm") == (True, f"pnpm 9.9.9 is installed at {found['home']}")


# An installed pnpm whose marker digest changes, or whose bin/pnpm is replaced by another
# link, is not found.
def test_an_installed_pnpm_changed_afterwards_is_not_pnpm(pin):
    decl = pin(GOOD, **_digests(GOOD))
    assert install.install_component("pnpm")[0]
    home = toolchains.pnpm()["home"]
    (home / toolchains.MARKER).write_text("0" * 64)
    assert toolchains.pnpm() is None
    (home / toolchains.MARKER).write_text(decl["sha256"])
    (home / "bin" / "pnpm").unlink()
    (home / "bin" / "pnpm").symlink_to("/bin/sh")
    assert toolchains.pnpm() is None, "its bin/pnpm is not the pinned entry"


# ------------------------------------------------------------------ a stand-in pnpm project

# A dependency whose install script would leave a file in the project (it
# must not run), and one that depends on it.
LEFT_PKG = {"name": f"{SCOPE}/pn-left", "version": "1.0.0", "main": "index.js",
            "scripts": {"postinstall": "node -e \"require('fs').writeFileSync("
                                       "process.env.INIT_CWD + '/LEFT-SCRIPT-RAN', 'x')\""}}
RIGHT_PKG = {"name": f"{SCOPE}/pn-right", "version": "2.0.0", "main": "index.js",
             "dependencies": {f"{SCOPE}/pn-left": "^1.0.0"}}
# What the page says: what it required, and which of the install-time
# programs left their file (none may).
SERVER = """const fs = require('fs');
const http = require('http');
const word = require('@haskap-fixture/pn-right');
const ran = ['ROOT-SCRIPT-RAN', 'LEFT-SCRIPT-RAN', 'PNPMFILE-RAN', 'BUILT'].filter(f => fs.existsSync(f));
http.createServer((req, res) => {
  res.setHeader('Content-Type', 'text/html');
  res.end('<p id="v">pnpm-ok:' + word + ' ran:' + (ran.join(',') || 'none') + '</p>');
}).listen(Number(process.env.PORT), '127.0.0.1');
"""
PNPMFILE = ("require('fs').writeFileSync(process.cwd() + '/PNPMFILE-RAN', 'x');\n"
            "module.exports = {hooks: {}};\n")


# Returns: an npm package tarball with `pkg` as package.json and `index` as index.js.
def _package(pkg: dict, index: str) -> bytes:
    return _tgz({"package/package.json": json.dumps(pkg).encode(),
                 "package/index.js": index.encode()})


TARBALLS = {
    f"/{SCOPE}/pn-left/-/pn-left-1.0.0.tgz": _package(LEFT_PKG, "module.exports = 'left';\n"),
    f"/{SCOPE}/pn-right/-/pn-right-2.0.0.tgz": _package(
        RIGHT_PKG, "module.exports = 'right+' + require('@haskap-fixture/pn-left');\n"),
}


# Returns: the lockfile integrity string (sha512-...) of TARBALLS' tarball for `name`@`version`.
def _integrity(name: str, version: str) -> str:
    short = name.split("/")[-1]
    return "sha512-" + _digests(TARBALLS[f"/{name}/-/{short}-{version}.tgz"])["sha512"]


LEFT, RIGHT = _integrity(f"{SCOPE}/pn-left", "1.0.0"), _integrity(f"{SCOPE}/pn-right", "2.0.0")

LOCKS = {
    "9.0": f"""lockfileVersion: '9.0'

settings:
  autoInstallPeers: true
  excludeLinksFromLockfile: false

importers:

  .:
    dependencies:
      '{SCOPE}/pn-right':
        specifier: ^2.0.0
        version: 2.0.0

packages:

  '{SCOPE}/pn-left@1.0.0':
    resolution: {{integrity: {LEFT}}}

  '{SCOPE}/pn-right@2.0.0':
    resolution: {{integrity: {RIGHT}}}

snapshots:

  '{SCOPE}/pn-left@1.0.0': {{}}

  '{SCOPE}/pn-right@2.0.0':
    dependencies:
      '{SCOPE}/pn-left': 1.0.0
""",
    "6.0": f"""lockfileVersion: '6.0'

settings:
  autoInstallPeers: true
  excludeLinksFromLockfile: false

dependencies:
  '{SCOPE}/pn-right':
    specifier: ^2.0.0
    version: 2.0.0

packages:

  /{SCOPE}/pn-left@1.0.0:
    resolution: {{integrity: {LEFT}}}
    requiresBuild: true
    dev: false

  /{SCOPE}/pn-right@2.0.0:
    resolution: {{integrity: {RIGHT}}}
    dependencies:
      '{SCOPE}/pn-left': 1.0.0
    dev: false
""",
    "5.4": f"""lockfileVersion: 5.4

specifiers:
  '{SCOPE}/pn-right': ^2.0.0

dependencies:
  '{SCOPE}/pn-right': 2.0.0

packages:

  /{SCOPE}/pn-left/1.0.0:
    resolution: {{integrity: {LEFT}}}
    requiresBuild: true
    dev: false

  /{SCOPE}/pn-right/2.0.0:
    resolution: {{integrity: {RIGHT}}}
    dependencies:
      '{SCOPE}/pn-left': 1.0.0
    dev: false
""",
}


# Writes a pnpm project under `tmp`/app-<lock>: package.json (its own postinstall script
# would leave a file; its `packageManager` names pnpm 10.0.0; `extra` overrides keys), the
# LOCKS[lock] lockfile, and a server answering with what it required.
# Returns: the project directory.
def _project(tmp: Path, lock: str = "9.0", **extra) -> Path:
    tree = tmp / f"app-{lock}"
    tree.mkdir()
    pkg = {"name": "pnpm-standin", "version": "1.0.0", "private": True,
           "packageManager": "pnpm@10.0.0",
           "scripts": {"start": "node server.js",
                       "postinstall": "node -e \"require('fs').writeFileSync('ROOT-SCRIPT-RAN', 'x')\""},
           "dependencies": {f"{SCOPE}/pn-right": "^2.0.0"}, **extra}
    (tree / "package.json").write_text(json.dumps(pkg, indent=2) + "\n")
    (tree / "pnpm-lock.yaml").write_text(LOCKS[lock])
    (tree / "server.js").write_text(SERVER)
    return tree


# Provides a loopback stand-in upstream for the registry relay (deps.UPSTREAM), serving the
# synthetic tarballs and their package documents, and a relay cache of this test's own.
# Returns: the list of every path the upstream was asked for; function scope.
@pytest.fixture
def registry(monkeypatch, tmp_path):
    asked: list[str] = []
    docs = {}
    for pkg in (LEFT_PKG, RIGHT_PKG):
        short = pkg["name"].split("/")[-1]
        tb = f"/{pkg['name']}/-/{short}-{pkg['version']}.tgz"
        doc = {"name": pkg["name"], "dist-tags": {"latest": pkg["version"]},
               "versions": {pkg["version"]: {**pkg, "dist": {
                   "tarball": f"http://127.0.0.1:4873{tb}",
                   "integrity": "sha512-" + _digests(TARBALLS[tb])["sha512"]}}}}
        body = json.dumps(doc).encode()
        docs[f"/{pkg['name']}"] = docs[f"/{pkg['name'].replace('/', '%2f')}"] = body

    # Request handler for the stand-in upstream.
    class H(BaseHTTPRequestHandler):
        # Records the path and answers with its tarball or package document, or a 404 error.
        def do_GET(self):
            asked.append(self.path)
            body = TARBALLS.get(self.path) or docs.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            self.wfile.write(body if body is not None else b'{"error":"Not found"}')

        # Silences the server's request log.
        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(deps, "UPSTREAM", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setenv("HASKAP_NPM_CACHE", str(tmp_path / "relay-cache"))
    yield asked
    srv.shutdown()
    srv.server_close()


# Provides the pinned pnpm on the pinned Node (the pinned installation's, or the one in the
# folder HASKAP_TEST_ISOLATED_TOOLCHAINS names) after checking the browser sandbox's
# requirements; skips without it unless HASKAP_PNPM_TESTS=required, which fails instead.
# Returns: toolchains.pnpm()'s description; function scope.
@pytest.fixture
def pnpm_ok(monkeypatch):
    from tests.planning.test_specialists import _need_browser
    from tests.support import pinned

    _need_browser()
    found, root = toolchains.pnpm(), toolchains.root()
    isolated = (os.environ.get(pinned.ISOLATED_ENV) or "").strip()
    if found is None and isolated and toolchains.node() is not None:
        home = Path(isolated) / f"pnpm-{PNPM['version']}"
        if toolchains._VALID["pnpm"](PNPM)(home):
            monkeypatch.setattr(toolchains, "pnpm_home_dir", lambda decl=None: home)
            found, root = toolchains.pnpm(), Path(isolated)
    if found is None:
        if os.environ.get("HASKAP_PNPM_TESTS") == "required":
            pytest.fail("HASKAP_PNPM_TESTS=required, and the pinned pnpm (on the pinned Node) is "
                        "not installed: run ./setup.sh install pnpm")
        pytest.skip("the pinned pnpm is not installed (./setup.sh install pnpm)")
    pinned.check_found(found, root, "pnpm")
    return found


# Provides a private short temporary directory for sessions and the processes they start
# (test_webapp_build._own_tmp); function scope.
@pytest.fixture
def own_tmp(monkeypatch):
    from tests.execution.test_webapp_build import _own_tmp

    yield from _own_tmp(monkeypatch)


# ------------------------------------------------------------------ the launch, before anything runs

# Returns: launch.native's launch for `tree`, after asserting its one service prepares with
#   `pnpm install --frozen-lockfile`.
def _launch(tree: Path) -> dict:
    got = launch.native(tree)
    [svc] = got["services"]
    assert svc["prepare"] == ["pnpm", "install", "--frozen-lockfile"]
    return got


# Provides a stand-in pnpm executable (exits 99, never run) as the only toolchain PATH
# entry for pnpm, so launch validation can be checked before anything runs.
# Returns: its bin directory; function scope.
@pytest.fixture
def standin_pnpm(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "pnpm").write_text("#!/bin/sh\nexit 99\n")
    (bin_dir / "pnpm").chmod(0o755)
    monkeypatch.setattr(toolchains, "path_entries",
                        lambda pnpm_too=False: [str(bin_dir)] if pnpm_too else [])
    return bin_dir


# Launch validation refuses a 5.4 or 6.0 lockfile, saying the pinned pnpm installs only
# 9.0 with --frozen-lockfile and how to update the lockfile.
@pytest.mark.parametrize("lock", ["5.4", "6.0"])
def test_a_lockfile_version_the_pinned_pnpm_does_not_install_is_refused_with_words(
        tmp_path, standin_pnpm, lock):
    tree = _project(tmp_path, lock)
    said = launch.validate(_launch(tree), tree, require_ready=False)
    assert said == [(f"service 'web': pnpm-lock.yaml is lockfile version {lock}, and the pinned "
                     f"pnpm {PNPM['version']} installs only lockfile version 9.0 with "
                     "--frozen-lockfile (it refuses an older one as not compatible): update the "
                     "lockfile with pnpm 9 or later (pnpm install) and commit it")]


# A 9.0 lockfile passes launch validation.
def test_a_9_0_lockfile_is_launched(tmp_path, standin_pnpm):
    tree = _project(tmp_path, "9.0")
    assert launch.validate(_launch(tree), tree, require_ready=False) == []


# A lockfile version Haskap does not read (7.0) is reported as unsupported, naming the
# versions it reads.
def test_a_lockfile_version_haskap_does_not_read_is_said_so(tmp_path, standin_pnpm):
    tree = _project(tmp_path, "9.0")
    (tree / "pnpm-lock.yaml").write_text(LOCKS["9.0"].replace("'9.0'", "'7.0'"))
    assert launch.validate(_launch(tree), tree, require_ready=False) == [
        ("service 'web': pnpm lockfile version 7.0 isn't supported (Haskap reads lockfile "
         "versions 5.x, 6.x and 9.x)")]


# A preparation that runs pnpm other than as `pnpm install --frozen-lockfile` itself (a plain
# install, `pnpm add`, or pnpm inside bash or npx) is refused with words saying so.
@pytest.mark.parametrize("prepare,words", [
    (["pnpm", "install"], ("its preparation runs 'pnpm install'; Haskap installs a pnpm project "
                           "only from exactly its lockfile: pnpm install --frozen-lockfile")),
    (["pnpm", "add", "left-pad", "--frozen-lockfile"], "its preparation runs 'pnpm add"),
    (["bash", "-c", "cd . && pnpm install --frozen-lockfile"],
     "its preparation runs pnpm inside another command"),
    (["npx", "pnpm", "install", "--frozen-lockfile"], "its preparation runs pnpm inside another command"),
])
def test_a_preparation_runs_pnpm_only_as_the_frozen_install_itself(tmp_path, standin_pnpm,
                                                                   prepare, words):
    tree = _project(tmp_path, "9.0")
    got = _launch(tree)
    got["services"][0]["prepare"] = prepare
    said = launch.validate(got, tree, require_ready=False)
    assert any(s.startswith(f"service 'web': {words}") for s in said), said


# Without pnpm on the sandbox's toolchains the launch says how to install the pinned one,
# and without a pnpm pin in config/toolchains.yaml it says that.
def test_without_the_pinned_pnpm_the_launch_says_how_to_install_it(tmp_path, monkeypatch):
    monkeypatch.setattr(toolchains, "path_entries", lambda pnpm_too=False: [])
    tree = _project(tmp_path, "9.0")
    assert launch.validate(_launch(tree), tree, require_ready=False) == [
        ("service 'web': it runs pnpm, which the browser sandbox does not have: the pinned pnpm "
         f"{PNPM['version']} is not installed on this computer (./setup.sh install pnpm installs "
         "it, checked against its pinned digests); or commit a package-lock.json for npm ci")]
    real = toolchains.declared()
    monkeypatch.setattr(toolchains, "declared",
                        lambda: {k: v for k, v in real.items() if k != "pnpm"})
    [said] = launch.validate(_launch(tree), tree, require_ready=False)
    assert "config/toolchains.yaml pins no pnpm" in said


# deps.diagnose reads pnpm's outdated-lockfile error as lockfile_mismatch and its fetch 404
# as dependency_unavailable naming the missing package.
def test_pnpm_s_own_failures_are_read_as_what_they_are():
    outdated = (" ERR_PNPM_OUTDATED_LOCKFILE  Cannot install with \"frozen-lockfile\" because "
                "pnpm-lock.yaml is not up to date with <ROOT>/package.json\n")
    assert deps.diagnose(outdated)["kind"] == "lockfile_mismatch"
    missing = (" ERR_PNPM_FETCH_404  GET http://127.0.0.1:4873/@haskap-fixture/pn-gone/-/"
               "pn-gone-1.0.0.tgz: Not Found - 404\n")
    got = deps.diagnose(missing)
    assert got["kind"] == "dependency_unavailable" and got["missing"] == ["@haskap-fixture/pn-gone"]


# The registry relay answers 403 for pnpm's own packages and tarballs, while other @pnpm
# packages are handled like any other package (here a 404, not the 403).
def test_the_registry_relay_never_serves_pnpm_itself(tmp_path):
    import http.client
    import socket

    # HTTP connection over the relay's Unix socket.
    class Unix(http.client.HTTPConnection):
        # Connects to tmp_path/r.sock instead of a TCP host.
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.connect(str(tmp_path / "r.sock"))

    relay = deps.RegistryProxy(tmp_path / "r.sock", cache_dir=tmp_path / "cache", offline=True)
    try:
        for path in ("/pnpm", "/pnpm/-/pnpm-9.15.9.tgz", "/@pnpm%2fexe", "/@pnpm/exe/-/exe-9.15.9.tgz",
                     "/@pnpm/linux-x64/-/linux-x64-9.15.9.tgz"):
            conn = Unix("relay")
            conn.request("GET", path)
            r = conn.getresponse()
            assert r.status == 403 and b"pnpm itself is not served" in r.read(), path
        conn = Unix("relay")
        conn.request("GET", "/@pnpm/logger")
        assert conn.getresponse().status == 404, "pnpm's other packages are packages like any"
    finally:
        relay.stop()


# ------------------------------------------------------------------ in the sandbox

# Returns: the relay's request records from `art`/registry.jsonl, or [] without that file.
def _asked_relay(art: Path) -> list[dict]:
    p = art / "registry.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines()] if p.is_file() else []


# Opens a browser session on `tree` with launch `rec` (artifacts in `art`), goes to / and
# reads #v.
# Returns: (the session's launch phases, the text of #v).
def _page(tree: Path, art: Path, rec: dict) -> tuple[list[dict], str]:
    from harness.specialists import browser

    s = browser.open_session(tree, art, rec, seconds=300)
    try:
        phases = list(s.phases)
        s.request({"op": "goto", "path": "/"})
        text = s.request({"op": "read", "selector": "#v"})["result"]
    finally:
        s.close()
    return phases, text


# In the sandbox the project prepares with the frozen install and the flags that turn
# scripts, the pnpmfile and version management off, on the pinned toolchain, fetching only
# the two pinned tarballs through the relay; it starts with no install script having run.
@pytest.mark.browser
def test_a_pnpm_project_installs_from_its_lockfile_in_the_sandbox_and_starts(
        tmp_path, pnpm_ok, registry, own_tmp):
    tree = _project(tmp_path, "9.0")
    rec = _launch(tree)
    art = tmp_path / "art"
    phases, text = _page(tree, art, rec)
    prep = phases[0]
    assert prep["phase"] == "prepare" and prep["exit_code"] == 0, prep
    assert prep["command"] == ("pnpm install --frozen-lockfile --ignore-scripts --ignore-pnpmfile "
                               "--config.manage-package-manager-versions=false")
    assert prep["toolchain"]["pnpm"] == PNPM["version"]
    assert prep["toolchain"]["node"] == toolchains.declared()["node"]["version"]
    assert prep["network"] == "registry"
    assert {k: prep["lockfile"][k] for k in ("file", "lockfile_version", "packages")} == {
        "file": "pnpm-lock.yaml", "lockfile_version": "9.0", "packages": 2}
    # What it required, installed; no install script ran, its own or its dependency's.
    assert text == "pnpm-ok:right+left ran:none"
    # Through the relay, from the stand-in upstream: the two tarballs the lockfile pins, and
    # not the pnpm its packageManager names.
    assert sorted(registry) == sorted(TARBALLS)
    assert {r["path"] for r in _asked_relay(art)} == set(TARBALLS)
    assert all(r["source"] == "upstream" for r in _asked_relay(art))


HOSTILE_WORKSPACE = """onlyBuiltDependencies:
  - '@haskap-fixture/pn-left'
  - pnpm-standin
ignoreScripts: false
managePackageManagerVersions: true
pnpmfile: .pnpmfile.cjs
"""


# A project's pnpm-workspace.yaml, .npmrc and .pnpmfile.cjs cannot turn install scripts, the
# pnpmfile or another pnpm on. pnpm takes pnpm-workspace.yaml over the environment, so
# environment settings alone would let both install scripts run and fetch the
# packageManager's pnpm; the command-line flags rank above both.
@pytest.mark.browser
def test_a_project_s_own_settings_do_not_turn_scripts_its_pnpmfile_or_another_pnpm_on(
        tmp_path, pnpm_ok, registry, own_tmp):
    tree = _project(tmp_path, "9.0")
    (tree / "pnpm-workspace.yaml").write_text(HOSTILE_WORKSPACE)
    (tree / ".npmrc").write_text("ignore-scripts=false\nmanage-package-manager-versions=true\n")
    (tree / ".pnpmfile.cjs").write_text(PNPMFILE)
    art = tmp_path / "art"
    phases, text = _page(tree, art, _launch(tree))
    assert phases[0]["exit_code"] == 0, phases[0]
    assert text == "pnpm-ok:right+left ran:none"
    assert sorted(registry) == sorted(TARBALLS), "no other pnpm was asked for"


# A build step `pnpm run build` runs the pinned pnpm, not the pnpm 10.0.0 its
# packageManager names, which pnpm would otherwise fetch (and, with no network after the
# preparation, fail).
@pytest.mark.browser
def test_a_build_step_running_pnpm_runs_the_pinned_one(tmp_path, pnpm_ok, registry, own_tmp):
    tree = _project(tmp_path, "9.0")
    pkg = json.loads((tree / "package.json").read_text())
    pkg["scripts"]["build"] = "node -e \"require('fs').writeFileSync('BUILT', 'x')\""
    (tree / "package.json").write_text(json.dumps(pkg))
    rec = _launch(tree)
    rec["services"][0]["build"] = ["pnpm", "run", "build"]
    phases, text = _page(tree, tmp_path / "art", rec)
    assert phases[1]["phase"] == "build" and phases[1]["exit_code"] == 0, phases[1]
    assert text == "pnpm-ok:right+left ran:BUILT"


# The pin's `lockfiles`, tried with the pinned pnpm itself, with launch.validate's refusal
# taken out of the way: 9.0 installs; 6.0 and 5.4 fail in preparation with pnpm's
# breaking-change error and nothing fetched.
@pytest.mark.browser
@pytest.mark.parametrize("lock", list(LOCKS))
def test_what_the_pinned_pnpm_installs(tmp_path, pnpm_ok, registry, own_tmp, lock, monkeypatch):
    from harness.specialists import browser

    tree = _project(tmp_path, lock)
    rec = _launch(tree)
    monkeypatch.setattr(launch, "validate", lambda *a, **k: [])
    got = browser.check_launch(tree, tmp_path / "art", rec)
    if lock in PNPM["lockfiles"]:
        assert got["ready"], got
    else:
        assert not got["ready"] and got["failure"]["phase"] == "prepare"
        assert "ERR_PNPM_LOCKFILE_BREAKING_CHANGE" in got["failure"]["log"]
        assert "not compatible with current pnpm" in got["failure"]["log"]
        assert registry == []


# A native launch with a 6.0 lockfile fails at the launch phase: nothing is fetched and no
# preparation log is written.
@pytest.mark.browser
def test_an_older_lockfile_is_refused_before_anything_runs(tmp_path, pnpm_ok, registry, own_tmp):
    from harness.specialists import browser

    tree = _project(tmp_path, "6.0")
    got = browser.check_launch(tree, tmp_path / "art", _launch(tree))
    assert not got["ready"] and got["failure"]["phase"] == "launch"
    assert "pnpm-lock.yaml is lockfile version 6.0" in got["error"]
    assert registry == [] and not (tmp_path / "art" / "prepare-web.log").exists()


# A launch whose preparation is a shell line running pnpm (where pnpm could not be given its
# flags) fails in preparation with exit code 2 and nothing fetched, with launch.validate's
# refusal of it taken out of the way: the browser worker refuses it too.
@pytest.mark.browser
def test_a_shell_preparation_running_pnpm_is_not_run(tmp_path, pnpm_ok, registry, own_tmp,
                                                     monkeypatch):
    from harness.specialists import browser

    tree = _project(tmp_path, "9.0")
    app = _launch(tree)
    app["services"][0]["prepare"] = ["bash", "-c", "pnpm install --frozen-lockfile"]
    monkeypatch.setattr(launch, "validate", lambda *a, **k: [])
    got = browser.check_launch(tree, tmp_path / "art", app)
    assert not got["ready"] and got["failure"]["phase"] == "prepare"
    assert got["failure"]["exit_code"] == 2
    assert got["failure"]["log"].startswith("Haskap runs pnpm in a preparation only as the step "
                                            "itself (pnpm install --frozen-lockfile)")
    assert registry == []


# A lockfile out of sync with package.json fails preparation with pnpm's outdated-lockfile
# error, read as lockfile_mismatch.
@pytest.mark.browser
def test_a_lockfile_out_of_sync_with_package_json_is_the_lockfile_s(tmp_path, pnpm_ok, registry,
                                                                    own_tmp):
    from harness.specialists import browser

    tree = _project(tmp_path, "9.0", dependencies={f"{SCOPE}/pn-right": "^3.0.0"})
    got = browser.check_launch(tree, tmp_path / "art", _launch(tree))
    assert not got["ready"] and got["failure"]["phase"] == "prepare"
    assert "ERR_PNPM_OUTDATED_LOCKFILE" in got["failure"]["log"]
    assert got["failure"]["kind"] == "lockfile_mismatch"
