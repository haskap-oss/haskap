# tests/installation/test_toolchain_discovery.py
# Purpose: Checks that the pinned runtimes ./setup.sh installs are found by the
#   server and by a sandboxed run, wherever the data root is, and after the
#   checkout moves.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The installers run for real (harness.install.install_component) against a local
# stand-in download host serving small packages built here, with this test's own
# pins: each download is checked against them, unpacked under install_root() with
# its marker, and then must be found by the same lookups the Model providers
# cards, `harness setup status` and the sandbox use. One that does not match its
# pin is never found.

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness import install, paths
from harness.runtime import sandbox, toolchains

NODE_SCRIPT = "#!/bin/sh\necho v0.0.0-standin\n"
TAG = toolchains.platform_tag()


# Returns a gzipped tar archive holding `files` (name to text), each mode 0755.
def _tar(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# Provides a local HTTP download host per test as (served dict of path to bytes,
# base URL); shut down afterwards.
@pytest.fixture
def host():
    served: dict[str, bytes] = {}

    # Request handler serving the `served` dict: 200 with the body, or 404.
    class H(BaseHTTPRequestHandler):
        # Answers a GET from the `served` dict.
        def do_GET(self):
            body = served.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            if body is not None:
                self.wfile.write(body)

        # Silences the request log.
        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield served, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


# Provides toolchain pins for Node, Codex, Claude Code (served by `host`, with
# their sha256 and sha512 digests) and Kimi Code, patched into
# toolchains.declared(), per test.
# Returns: the pins dict.
@pytest.fixture
def pins(host, monkeypatch):
    served, base = host
    node = _tar({f"node-v0.0.0-{TAG}/bin/node": NODE_SCRIPT})
    codex = _tar({"package/vendor/x86_64-unknown-linux-musl/bin/codex": "#!/bin/sh\necho codex\n"})
    claude = _tar({"package/claude": "#!/bin/sh\necho claude\n"})
    served.update({"/node.tar.gz": node, "/codex.tgz": codex, "/claude.tgz": claude})

    # Returns the sha256 hex and sha512 base64 digests of `data`.
    def digests(data):
        return {"sha256": hashlib.sha256(data).hexdigest(),
                "sha512": base64.b64encode(hashlib.sha512(data).digest()).decode()}

    decl = {
        "node": {"version": "0.0.0", "url": f"{base}/node.tar.gz", **digests(node)},
        "codex": {"version": "0.0.1", "url": f"{base}/codex.tgz",
                  "binary": "package/vendor/x86_64-unknown-linux-musl/bin/codex", **digests(codex)},
        "claude_code": {"version": "0.0.2", "url": f"{base}/claude.tgz", "binary": "package/claude",
                        **digests(claude)},
        "kimi_code": {"version": "0.0.3", "entry": "node_modules/k/cli.js", "lockfile_sha256": "ab" * 32},
    }
    monkeypatch.setattr(toolchains, "declared", lambda: decl)
    return decl


# Sets a non-XDG layout with HASKAP_HOME under tmp_path/checkout and clears the
# toolchain and data-home overrides; `extra` sets more variables.
def _layout(monkeypatch, tmp_path: Path, **extra) -> None:
    for name in ("HASKAP_TOOLCHAINS", "HEXERA_TOOLCHAINS", "HASKAP_DATA_HOME", "HEXERA_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_LAYOUT", "custom-not-xdg")
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "checkout" / "haskap-data"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    for k, v in extra.items():
        monkeypatch.setenv(k, str(v))


# Writes a Kimi Code install folder for the pinned version with its entry script
# and marker under `root`.
def _kimi(root: Path, decl: dict) -> None:
    d = root / f"kimi-code-{decl['kimi_code']['version']}"
    (d / "node_modules" / "k").mkdir(parents=True)
    (d / "node_modules" / "k" / "cli.js").write_text("// cli\n")
    (d / toolchains.MARKER).write_text(decl["kimi_code"]["lockfile_sha256"] + "\n")


# Checks that installed Node, Codex and Claude Code (and the planted Kimi Code)
# are found under install_root(), that setup status and the provider cards report
# them ready, and that a second install downloads nothing.
def test_what_setup_installs_is_found_where_the_server_and_the_provider_cards_look(pins, monkeypatch, tmp_path):
    _layout(monkeypatch, tmp_path)
    root = toolchains.install_root()
    assert root == paths.haskap_home() / "toolchains"
    assert {c.id: c.state for c in install.components()}["codex"] == "missing"
    for cid in ("node", "codex", "claude-code"):
        ok, line = install.install_component(cid)
        assert ok, line
    _kimi(root, pins)
    # Installed where the data root says, each with the digest it was checked against.
    assert toolchains.node()["home"] == root / f"node-v0.0.0-{TAG}"
    assert toolchains.codex()["binary"].is_file() and toolchains.codex()["home"].parent == root
    assert toolchains.claude_code()["home"].parent == root
    assert toolchains.kimi_code()["node"] == root / f"node-v0.0.0-{TAG}" / "bin" / "node"
    # What the setup status and the provider cards read.
    states = {c.id: c.state for c in install.components()}
    assert all(states[c] == "ready" for c in ("node", "codex", "kimi-code", "claude-code")), states
    from harness.providers import connections
    from harness.subscription import claude_code, kimi_server

    monkeypatch.setattr(kimi_server, "_standin", lambda: None)
    assert claude_code.installed() is not None and kimi_server.installed() is not None
    assert all(connections._installed(r) for r in ("chatgpt", "claude-code", "glm-coding", "kimi-code"))
    # A second install finds it done and downloads nothing.
    ok, line = install.install_component("codex")
    assert ok and "is installed" in line


# Checks that inside the sandbox the data root shows only toolchains (bound back
# read-only) and the pinned Node is the `node` on PATH.
@pytest.mark.skipif(not sandbox.available()[0], reason="no sandbox here")
def test_a_sandboxed_run_finds_node_inside_the_hidden_data_root(pins, monkeypatch, tmp_path):
    from tests.support import testroot

    checkout = Path(__file__).resolve().parents[2] / ".pytest_cache" / f"haskap-test-tc-{os.getpid()}-{tmp_path.name}"
    checkout.mkdir(parents=True)
    # Removed with the test run's root (its marker names the run), after
    # everything that still uses it during teardown.
    testroot.own_external(checkout)
    _layout(monkeypatch, tmp_path, HASKAP_HOME=checkout / "haskap-data")
    assert install.install_component("node")[0]
    b = sandbox.Binds()
    sandbox.add_interpreter(b)
    sandbox.hide_haskap_places(b)
    toolchains.bind(b)
    out = tmp_path / "out"
    out.mkdir()
    b.add_rw(out)
    probe = ("import json, os, subprocess, sys; r = {'node': subprocess.run(['node'], capture_output=True,"
             " text=True).stdout, 'listing': sorted(os.listdir(sys.argv[1]))};"
             " open(sys.argv[2], 'w').write(json.dumps(r))")
    code = sandbox.run_supervised([sys.executable, "-I", "-c", probe, str(paths.data_dir()),
                                   str(out / "r.txt")], b, cwd=out)
    assert code == 0
    r = json.loads((out / "r.txt").read_text())
    assert r["node"].strip() == "v0.0.0-standin"
    assert r["listing"] == ["toolchains"]          # nothing else of the data root


# Checks that after the checkout folder moves and HASKAP_HOME follows it, Codex is
# found in the moved data root.
def test_runtimes_are_found_where_the_checkout_is_after_it_moves(pins, monkeypatch, tmp_path):
    _layout(monkeypatch, tmp_path)
    for cid in ("node", "codex", "claude-code"):
        assert install.install_component(cid)[0]
    assert toolchains.codex()["home"].parent == toolchains.install_root()
    assert all(c.state == "ready" for c in install.components()
               if c.id in ("node", "codex", "claude-code"))
    moved = tmp_path / "moved"
    shutil.move(str(tmp_path / "checkout"), str(moved))
    monkeypatch.setenv("HASKAP_HOME", str(moved / "haskap-data"))
    assert toolchains.codex()["home"] == moved / "haskap-data" / "toolchains" / f"codex-0.0.1-{TAG}"


# Checks that a runtime whose marker digest differs from its pin is not found, and
# that a HASKAP_TOOLCHAINS folder is the only search root (no fallback past it).
def test_a_runtime_that_does_not_match_its_pin_is_not_found(pins, monkeypatch, tmp_path):
    _layout(monkeypatch, tmp_path)
    assert install.install_component("codex")[0]
    home = toolchains.codex()["home"]
    (home / toolchains.MARKER).write_text("0" * 64 + "\n")
    assert toolchains.codex() is None
    assert {c.id: c.state for c in install.components()}["codex"] == "missing"
    # Nor one a $HASKAP_TOOLCHAINS elsewhere does not hold: no fallback past it.
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "empty"))
    assert toolchains.search_roots() == [tmp_path / "empty"]
    assert toolchains.node() is None


# Checks that setup.sh's install digest line includes the checkout path, so a
# moved or copied checkout installs its editable packages again.
def test_the_install_digest_names_the_checkout(tmp_path):
    text = (Path(__file__).resolve().parents[2] / "setup.sh").read_text()
    line = next(x for x in text.splitlines() if x.startswith("want="))
    assert '"$ROOT"' in line
