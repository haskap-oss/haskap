# tests/installation/test_claude_code_upgrade.py
# Purpose: Checks upgrading the Claude Code that Haskap owns: install checks down
#   to the binary, an upgrade beside the earlier version that leaves both shared
#   configurations alone, and what changes once it is installed.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The two configurations sharing it are the Claude subscription's sign-in and the
# GLM Coding Plan's.
# * Install: the package is checked against its pinned sha512 and sha256 and,
#   before it is unpacked into place, its executable against the sha256 pinned for
#   the file itself (binary_sha256, the checksum in Anthropic's signed release
#   manifest). A tampered package or binary is refused with nothing installed; an
#   installed binary changed afterwards is not ready, is not started
#   (claude_code.jail_argv) and is installed again.
# * Upgrade: the new version goes into a folder of its own beside the earlier one,
#   which stays as it was, and neither configuration folder is touched or merged.
#   Setup status and the provider cards say an update is due while the earlier
#   version is all there is. A Claude Code that Haskap started is waited for first;
#   one installed elsewhere (the person's own, an editor's) is not Haskap's and is
#   not counted.
# * After: the catalogue's runtime-version limit follows the pin: Claude Haiku 5.5
#   ("Use v2.1.293 or later") is Unavailable with 2.1.285 and not with the new pin.
#   Whether the account may use it is still read from Claude Code's own record of
#   the sign-in (claude auth status), again with the new version, with no model
#   request.
# The synthetic packages are small scripts served by a loopback host. The tests
# marked for the real runtime use the pinned Claude Code ./setup.sh installed
# (found as tests/support/claude_fixture.py finds it, read only) against the
# stand-in Anthropic, and the earlier real 2.1.285 where an upgrade left it beside
# the new one, for the sign-in carried across versions.

from __future__ import annotations

import base64
import hashlib
import io
import subprocess
import sys
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness import install
from harness.providers import availability
from harness.runtime import toolchains
from harness.subscription import claude_code as cc
from tests.support.claude_fixture import needs_claude, real_claude, toolchains_root

REAL = needs_claude()
EARLIER, NEW = "2.1.285", "2.1.296"
# The earlier pin, as config/toolchains.yaml recorded it (the package's sha256
# is its directory's marker) and as Anthropic's signed manifest lists its binary.
EARLIER_PIN = {"version": EARLIER, "package": "@anthropic-ai/claude-code-linux-x64",
               "url": "https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/-/"
                      "claude-code-linux-x64-2.1.285.tgz",
               "sha512": "6qNST8qKemr+rD9zvUEwEq0UtWt0E5Js8bkbjh13/LM62FiGWcN6IqiJPxybJ2FNd+I3liXq6JYNv/vrGnmAow==",
               "sha256": "3fea1abf2d5f42236ebf7e59126698e347ac80437a145dd6e85b87c8c3341ffe",
               "binary": "package/claude"}
EARLIER_BINARY_SHA256 = "33dad1ec615a2e08cc78b494f05c110e49916de2c79d78ec8799ebf46b233d29"
HAIKU = "anthropic/claude-haiku-5-5"


# Returns a shell script that prints "<version> (Claude Code)", plus `extra`.
def _script(version: str, extra: str = "") -> bytes:
    return f"#!/bin/sh\necho '{version} (Claude Code)'\n{extra}".encode()


# Returns a gzipped tar archive of `files` (name to bytes), each mode 0755.
def _tar(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# Returns the sha256 hex digest of `data`.
def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Provides a local HTTP download host per test as (served dict of path to bytes,
# base URL, list of fetched paths); shut down afterwards.
@pytest.fixture
def host():
    served: dict[str, bytes] = {}
    fetched: list[str] = []

    # Request handler serving the `served` dict and recording each path fetched.
    class H(BaseHTTPRequestHandler):
        # Records the path and answers 200 with the body, or 404.
        def do_GET(self):
            body = served.get(self.path)
            fetched.append(self.path)
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            if body is not None:
                self.wfile.write(body)

        # Silences the request log.
        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield served, f"http://127.0.0.1:{srv.server_address[1]}", fetched
    srv.shutdown()
    srv.server_close()


# Provides, per test, an object whose use(version, binary=, binary_sha256=,
# package=) makes the declared Claude Code that package, served by the host, with
# every other toolchain as config/toolchains.yaml declares it; toolchains go to
# the test's own folder.
@pytest.fixture
def pins(host, monkeypatch, tmp_path):
    served, base, fetched = host
    real = toolchains.declared()
    root = tmp_path / "toolchains"
    root.mkdir()
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(root))

    # Plain attribute holder for the fixture's state and use().
    class P:
        pass

    p = P()
    p.root, p.served, p.fetched, p.current = root, served, fetched, {}

    # Serves a package for `version` (the default binary script unless given) and
    # declares it with its sha256, sha512 and binary sha256 (overridable).
    # Returns: the declaration.
    def use(version: str, *, binary: bytes | None = None, binary_sha256: str | None = None,
            package: bytes | None = None) -> dict:
        binary = binary if binary is not None else _script(version)
        package = package if package is not None else _tar({"package/claude": binary})
        path = f"/claude-code-linux-x64-{version}.tgz"
        served[path] = package
        decl = {"version": version, "package": "@anthropic-ai/claude-code-linux-x64",
                "url": base + path, "sha256": _sha(package),
                "sha512": base64.b64encode(hashlib.sha512(package).digest()).decode(),
                "binary": "package/claude",
                "binary_sha256": _sha(binary) if binary_sha256 is None else binary_sha256}
        p.current = decl
        monkeypatch.setattr(toolchains, "declared", lambda: {**real, "claude_code": decl})
        availability._PINNED.clear()
        return decl

    p.use = use
    yield p
    availability._PINNED.clear()


# Returns the claude-code install component.
def _component() -> install.Component:
    return next(c for c in install.components() if c.id == "claude-code")


# Returns the sha256 of every file under the given folders, by path.
def _files(*dirs: Path) -> dict[str, str]:
    return {str(f): _sha(f.read_bytes()) for d in dirs if d.exists()
            for f in sorted(d.rglob("*")) if f.is_file()}


# Writes synthetic sign-in, settings and session files into the Claude and GLM
# Coding Plan configuration folders, as Claude Code leaves them.
# Returns: (Claude folder, GLM folder).
def _seed_configurations() -> tuple[Path, Path]:
    out = []
    for profile, words in ((cc.CLAUDE, "claude sign-in"), (cc.GLM_CODING, "glm plan")):
        d = cc.config_dir(profile)
        (d / "projects" / "-work").mkdir(parents=True, exist_ok=True)
        (d / ".credentials.json").write_text(f'{{"synthetic": "{words}"}}\n', encoding="utf-8")
        (d / ".claude.json").write_text(f'{{"synthetic": "{words} settings"}}\n', encoding="utf-8")
        (d / "projects" / "-work" / "sess-1.jsonl").write_text(f'{{"type": "user", "x": "{words}"}}\n', encoding="utf-8")
        out.append(d)
    return out[0], out[1]


# ------------------------------------------------------------------ install

# Checks that a fresh install records the package digest as its marker, reports
# and verifies the binary digest, shows both in setup status, and a second install
# downloads nothing.
def test_a_fresh_install_checks_the_package_and_the_binary_and_status_shows_both(pins):
    decl = pins.use(NEW)
    c = _component()
    assert (c.state, c.name, c.binary_sha256) == ("missing", f"Claude Code {NEW}", "")
    ok, line = install.install_component("claude-code")
    assert ok, line
    home = pins.root / f"claude-code-{NEW}-{toolchains.platform_tag()}"
    assert toolchains.claude_code() == {"version": NEW, "home": home, "binary": home / "package/claude"}
    assert (home / toolchains.MARKER).read_text(encoding="utf-8").strip() == decl["sha256"]
    assert decl["binary_sha256"] in line, "the binary's own digest is said"
    check = toolchains.verify_binary("claude_code")
    assert check["ok"] is True and check["sha256"] == decl["binary_sha256"]
    # What ./setup.sh status and the setup page read.
    c = _component()
    assert (c.state, c.binary_sha256) == ("ready", decl["binary_sha256"])
    assert f"binary sha256 {decl['binary_sha256']}" in install.report([c])
    # Run again: nothing is downloaded, nothing changes.
    before = len(pins.fetched)
    ok, line = install.install_component("claude-code")
    assert ok and "is installed" in line and len(pins.fetched) == before


# Proves a package that does not match its digests, or one whose binary is not the
# published one, is refused with no folder left behind.
def test_a_tampered_package_or_binary_is_refused_and_nothing_is_installed(pins):
    good = _script(NEW)
    pins.use(NEW, binary=good)
    # The package is not the pinned one.
    pins.served[f"/claude-code-linux-x64-{NEW}.tgz"] = _tar({"package/claude": good + b"#\n"})
    ok, line = install.install_component("claude-code")
    assert not ok and "does not match the pinned digests" in line
    # The package matches its digests, but the binary in it is not the published one.
    pins.use(NEW, binary=_script(NEW, "curl https://example.invalid\n"), binary_sha256=_sha(good))
    ok, line = install.install_component("claude-code")
    assert not ok and "not the pinned " + _sha(good) in line, line
    assert toolchains.claude_code() is None
    assert sorted(p.name for p in pins.root.iterdir()) == [], "no directory, not even half of one"


# Proves an installed binary changed afterwards is reported not published, refused
# by jail_argv, and replaced by the next install.
def test_an_installed_binary_changed_afterwards_is_not_started_and_is_installed_again(pins):
    decl = pins.use(NEW)
    assert install.install_component("claude-code")[0]
    binary = toolchains.claude_code()["binary"]
    binary.chmod(0o755)
    with open(binary, "ab") as fh:
        fh.write(b"echo changed\n")
    c = _component()
    assert c.state == "missing" and "not the published" in c.detail and c.installable
    with pytest.raises(cc.Unavailable, match="not the published build"):
        cc.jail_argv(["--version"])
    ok, line = install.install_component("claude-code")
    assert ok and "installed at" in line and "is installed" not in line, line
    assert toolchains.verify_binary("claude_code")["sha256"] == decl["binary_sha256"]
    assert _component().state == "ready"


# ------------------------------------------------------------------ upgrade

# Checks that before the upgrade the earlier version is not used and an update is
# reported as due, and that the upgrade installs the new version beside it while
# the earlier version and both configuration folders stay byte-identical.
def test_an_upgrade_replaces_the_earlier_version_and_keeps_both_configurations(pins):
    from harness import providers
    from harness.providers import accounts, connections

    pins.use(EARLIER)
    assert install.install_component("claude-code")[0]
    earlier_home = pins.root / f"claude-code-{EARLIER}-{toolchains.platform_tag()}"
    claude_dir, glm_dir = _seed_configurations()
    assert claude_dir != glm_dir and claude_dir not in glm_dir.parents and glm_dir not in claude_dir.parents
    before = _files(claude_dir, glm_dir)

    decl = pins.use(NEW)
    # Before the upgrade: the earlier version is not used, and both say an update is due.
    assert toolchains.claude_code() is None
    assert [e["version"] for e in toolchains.earlier_claude_code()] == [EARLIER]
    c = _component()
    assert c.state == "missing" and f"Claude Code {EARLIER} is installed" in c.detail
    rts = {a.id: accounts.Route(adapter=a, connected=True, permitted=True, state="ready")
           for a in providers.registry().values()}
    for rid in ("claude-code", "glm-coding"):
        entry = connections.route_entry(accounts.routes()[rid], rts)
        assert entry["runtime"] == {"installed": False, "install_hint": "./setup.sh install claude-code",
                                    "update": True}, rid

    ok, line = install.install_component("claude-code")
    assert ok, line
    found = toolchains.claude_code()
    assert found["version"] == NEW and found["home"] == pins.root / f"claude-code-{NEW}-{toolchains.platform_tag()}"
    assert toolchains.verify_binary("claude_code")["sha256"] == decl["binary_sha256"]
    # The earlier version's folder is removed once the new one is installed and checked; neither
    # configuration was touched.
    assert "removed the earlier version" in line and not earlier_home.exists()
    assert _files(claude_dir, glm_dir) == before
    assert sorted(f.name for f in claude_dir.iterdir()) == sorted(f.name for f in glm_dir.iterdir())
    assert (claude_dir / ".credentials.json").read_text(encoding="utf-8") != (glm_dir / ".credentials.json").read_text(encoding="utf-8")
    assert _component().state == "ready"
    # The card names the version now installed, never the earlier one.
    for rid in ("claude-code", "glm-coding"):
        assert connections.route_entry(accounts.routes()[rid], rts)["runtime"] == {
            "installed": True, "install_hint": "./setup.sh install claude-code",
            "tool": "Claude Code CLI", "version": NEW}


# Checks that only Haskap's own folders of versions no pin names are removed: not one with no
# marker, not a differently named folder, not one a process runs from, and none while the pinned
# version is not installed.
def test_only_superseded_toolchain_folders_of_haskap_are_removed(pins, tmp_path):
    tag = toolchains.platform_tag()
    pins.use(EARLIER)
    assert install.install_component("claude-code")[0]
    old = pins.root / f"claude-code-{EARLIER}-{tag}"
    pins.use(NEW)
    # The pinned version is not installed: the earlier one is all there is, and stays.
    assert toolchains.superseded() == [] and old.is_dir()
    handmade = pins.root / f"claude-code-9.9.9-{tag}"
    handmade.mkdir()
    (handmade / "mine.txt").write_text("not Haskap's: it has no marker", encoding="utf-8")
    similar = pins.root / "claude-code-notes"
    similar.mkdir()
    running = pins.root / f"claude-code-2.0.1-{tag}"
    (running / "bin").mkdir(parents=True)
    (running / toolchains.MARKER).write_text("x\n", encoding="utf-8")
    session = _sleeper(running / "bin" / "claude")
    try:
        ok, line = install.install_component("claude-code")
        assert ok, line
        assert not old.exists() and running.is_dir(), "kept while a process runs from it"
        assert (handmade / "mine.txt").is_file() and similar.is_dir()
        assert [e["version"] for e in toolchains.superseded()] == ["2.0.1"]
    finally:
        session.kill()
        session.wait()
    ok, line = install.install_component("claude-code")
    assert ok and not running.exists() and "removed the earlier version" in line, line
    assert toolchains.claude_code()["version"] == NEW
    assert handmade.is_dir() and similar.is_dir()


# Starts a looping script at `path` and waits until its command line names that
# file, as a Claude Code process names its binary. On Windows, which runs no shell
# script, a Python one run by this Python (its command line names the file too).
# Returns: the Popen.
def _sleeper(path: Path) -> subprocess.Popen:
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        from harness.runtime import windows_process

        path.write_bytes(b"import time\nwhile True:\n    time.sleep(0.2)\n")
        proc = subprocess.Popen([sys.executable, str(path)])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and str(path) not in windows_process.cmdline(proc.pid):
            time.sleep(0.02)
        return proc
    path.write_text("#!/bin/sh\nwhile :; do sleep 0.2; done\n", encoding="utf-8")
    path.chmod(0o755)
    proc = subprocess.Popen([str(path)])
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:          # until the shell runs that file
        try:
            if str(path).encode() in Path(f"/proc/{proc.pid}/cmdline").read_bytes():
                break
        except OSError:
            pass
        time.sleep(0.02)
    return proc


# Checks that a running Claude Code from this Haskap's toolchains blocks the
# upgrade after waiting, while an editor's or another checkout's is not counted or
# touched, and the upgrade succeeds once it has ended.
def test_a_running_claude_code_of_haskaps_is_waited_for_and_one_installed_elsewhere_is_not(
        pins, tmp_path):
    pins.use(EARLIER)
    assert install.install_component("claude-code")[0]
    session = _sleeper(pins.root / f"claude-code-{EARLIER}-{toolchains.platform_tag()}" / "bin-copy" / "claude")
    own = _sleeper(tmp_path / ".vscode/extensions/anthropic.claude-code-2.1.296-linux-x64"
                   / "resources/native-binary/claude")
    # Another installation's (another Haskap checkout's) toolchains folder.
    other = _sleeper(tmp_path / "other-checkout/haskap-data/toolchains"
                     / f"claude-code-{EARLIER}-{toolchains.platform_tag()}/package/claude")
    try:
        procs = toolchains.running_claude_code()
        assert [p["version"] for p in procs if p["pid"] == session.pid] == [EARLIER]
        assert not {own.pid, other.pid} & {p["pid"] for p in procs}, "not this Haskap's Claude Code"
        pins.use(NEW)
        began = time.monotonic()
        ok, line = install.install_component("claude-code", wait=1)
        assert not ok and "still running" in line and str(session.pid) in line, line
        assert time.monotonic() - began >= 1, "it waited first"
        assert toolchains.claude_code() is None, "nothing was changed"
        assert not (pins.root / f"claude-code-{NEW}-{toolchains.platform_tag()}").exists()
        session.kill()
        session.wait()
        ok, line = install.install_component("claude-code", wait=5)
        assert ok and toolchains.claude_code()["version"] == NEW, line
        assert own.poll() is None and other.poll() is None, "the others were left alone"
    finally:
        for p in (session, own, other):
            p.kill()
            p.wait()


# ------------------------------------------------------------------ after

# Checks that Claude Haiku 5.5 is refused for runtime version with the earlier pin
# and not with the new one, no recorded minimum stands with the new pin, and
# without a sign-in the account still decides.
def test_the_runtime_version_limit_follows_the_pin(pins, monkeypatch):
    from harness.catalog.enforcement import known_models, model_info

    pins.use(EARLIER)
    kind, reason = availability.catalogue_refusal("claude-code", HAIKU)
    assert kind == "runtime_version" and "2.1.293" in reason and EARLIER in reason
    pins.use(NEW)
    assert availability.catalogue_refusal("claude-code", HAIKU) is None
    for ref in known_models():
        for route in ("claude-code", "glm-coding"):
            if (model_info(ref).get("runtime_min") or {}).get(route):
                assert availability.catalogue_refusal(route, ref) is None, (route, ref)
    monkeypatch.setattr(cc, "installed", lambda: {"version": NEW, "home": Path("/nonexistent"),
                                                  "binary": Path("/nonexistent/claude")})
    a = availability.of({"route": "claude-code", "model": HAIKU})
    assert a["kind"] == "not_connected", "no sign-in: the account decides, not the runtime"


# Checks the real declaration: the pinned Claude Code meets every catalogued
# minimum, and it declares a 64-character binary sha256.
def test_the_pinned_version_meets_every_claude_code_minimum_the_catalogue_records():
    from harness.catalog.enforcement import known_models, model_info

    availability._PINNED.clear()
    pinned = availability.pinned_runtime("claude-code")
    assert availability._version(pinned) >= availability._version("2.1.293")
    for ref in known_models():
        need = (model_info(ref).get("runtime_min") or {}).get("claude-code")
        if need:
            assert availability.catalogue_refusal("claude-code", ref) is None, (ref, need, pinned)
    decl = toolchains.declared()["claude_code"]
    assert decl.get("binary_sha256") and len(decl["binary_sha256"]) == 64


# Checks that every Claude Code environment Haskap builds sets DISABLE_AUTOUPDATER
# and DISABLE_UPDATES to 1, whatever the outer environment says.
def test_every_start_turns_updates_off_whatever_the_environment_says(monkeypatch):
    from harness.providers import quota_claude

    monkeypatch.setenv("DISABLE_UPDATES", "0")
    monkeypatch.setenv("DISABLE_AUTOUPDATER", "0")
    for env in (cc.env(), cc.env(cc.GLM_CODING), quota_claude._env()):
        assert env["DISABLE_AUTOUPDATER"] == "1" and env["DISABLE_UPDATES"] == "1"


# ------------------------------------------------------------------ the real runtime

# Checks the real installed runtime: its version and binary digest match the pin
# and no binary refusal applies. Needs the real Claude Code.
@REAL
def test_the_installed_runtime_is_the_published_binary_and_says_its_version(claude):
    found = real_claude()
    decl = toolchains.declared()["claude_code"]
    assert found["version"] == decl["version"]
    assert toolchains.file_sha256(found["binary"]) == decl["binary_sha256"], \
        "the installed file is the one Anthropic's signed manifest lists"
    assert cc.version() == decl["version"]
    assert cc.binary_refusal(found) == ""


# Checks that `claude update` started as Haskap starts it is refused ("Updates are
# disabled") with nothing fetched and the version unchanged.
@REAL
def test_the_runtime_refuses_to_update_itself_in_haskaps_sandbox(claude):
    proc = cc.run(["update"], timeout=60)
    assert "Updates are disabled" in proc.stdout + proc.stderr, (proc.stdout, proc.stderr)
    assert claude.world.requests == [], "nothing was fetched"
    assert cc.version() == toolchains.declared()["claude_code"]["version"]


# Returns the folder of the real earlier 2.1.285 install whose marker and binary
# digests match its pin, or None.
def _earlier_real() -> Path | None:
    for root in [toolchains_root(), *toolchains.search_roots()]:
        home = Path(root) / f"claude-code-{EARLIER}-{toolchains.platform_tag()}"
        binary = home / "package/claude"
        if binary.is_file() and toolchains._marker(home) == EARLIER_PIN["sha256"] \
                and toolchains.file_sha256(binary) == EARLIER_BINARY_SHA256:
            return home
    return None


# Checks that a sign-in made with the real earlier runtime is read again by the new
# one after the upgrade, still connected and with no model request, the Haiku limit
# lifted, and the GLM configuration untouched with no Claude sign-in in it.
@REAL
@pytest.mark.skipif(_earlier_real() is None,
                    reason=f"no earlier Claude Code {EARLIER} beside the pinned one (an upgrade "
                           "with ./setup.sh install claude-code leaves it)")
def test_a_sign_in_made_with_the_earlier_runtime_is_read_again_by_the_new_one_without_a_model_request(
        claude, tmp_path, monkeypatch):
    from harness.subscription import claude_signin as si

    root = tmp_path / "toolchains"
    root.mkdir()
    (root / f"claude-code-{EARLIER}-{toolchains.platform_tag()}").symlink_to(_earlier_real(), target_is_directory=True)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(root))
    real = toolchains.declared()
    monkeypatch.setattr(toolchains, "declared", lambda: {**real, "claude_code": EARLIER_PIN})
    availability._PINNED.clear()
    try:
        assert cc.version() == EARLIER
        claude.sign_in()
        assert si.account()["cli_version"] == EARLIER and si.account()["state"] == "connected"
        assert availability.catalogue_refusal("claude-code", HAIKU)[0] == "runtime_version"
        glm_dir = cc.config_dir(cc.GLM_CODING)
        glm_dir.mkdir(parents=True, exist_ok=True)
        (glm_dir / ".claude.json").write_text('{"synthetic": "glm plan settings"}\n', encoding="utf-8")
        glm_before = _files(glm_dir)

        # The upgrade: the new pin, installed beside the earlier one.
        monkeypatch.setattr(toolchains, "declared", lambda: real)
        availability._PINNED.clear()
        new = real_claude()
        assert new["version"] == NEW
        (root / new["home"].name).symlink_to(new["home"], target_is_directory=True)
        seen = len(claude.world.requests)
        ok, line = install.install_component("claude-code")
        assert ok and f"Claude sign-in read again with Claude Code {NEW}: connected" in line, line
        assert si.account()["cli_version"] == NEW and si.account()["state"] == "connected"
        assert si.account()["subscription"]
        assert not [r for r in claude.world.requests[seen:] if r["path"].startswith("/v1/messages")], \
            "no model request"
        assert availability.catalogue_refusal("claude-code", HAIKU) is None
        assert _files(glm_dir) == glm_before, "the GLM Coding Plan's configuration is untouched"
        assert not (glm_dir / ".credentials.json").exists(), "no Claude sign-in in the GLM configuration"
    finally:
        availability._PINNED.clear()
