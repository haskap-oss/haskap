# tests/execution/test_pnpm_toolchain.py
# Purpose: Checks pnpm as a pinned toolchain: the pinned package is installed only when it
#   matches its pinned sha512 (the registry's dist.integrity), sha1 (dist.shasum) and sha256,
#   a tampered package is refused with nothing installed, and an installed one changed
#   afterwards is not pnpm any more (config/toolchains.yaml, harness.install).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import hashlib
import io
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness import install
from harness.runtime import toolchains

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
