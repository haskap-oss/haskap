# tests/support/rust_world.py
# Purpose: What the tests of Rust kept beside a project share: a project with a change, as
#   Haskap's checks freeze and export it (Change), checked by the real harness.host.checks
#   .run_suites with the pinned Rust in the real sandbox; and a stand-in for crates.io on this
#   computer (Registry), so no test reaches the real one.
# Used by: tests/host/test_rust_beside.py, tests/host/test_rust_tests.py, tests/ui/test_before_merge.py.

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tarfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.host import checks
from harness.runtime import git_ops, host_git, rust_tests
from tests.host.host_world import git_repo
from tests.host.test_host_jail import _bwrap_works

PYTEST = "python -m pytest -q -p no:cacheprovider"
MANIFEST = '[package]\nname = "slug"\nversion = "0.1.0"\nedition = "2021"\n\n[workspace]\n'
# A Python project, its Rust copy, and the tests of each.
PY = 'def slug(t):\n    return t.lower()\n'
PY_TEST = 'from slug import slug\n\n\ndef test_slug():\n    assert slug("AB") == "ab"\n'
RS = "pub fn slug(t: &str) -> String {\n    t.to_lowercase()\n}\n"
RS_TEST = '#[test]\nfn lowers() {\n    assert_eq!(slug::slug("AB"), "ab");\n}\n'
PROJECT = {"slug.py": PY, "tests/test_slug.py": PY_TEST}
RUST = {"rust/Cargo.toml": MANIFEST, "rust/src/lib.rs": RS, "rust/tests/slug.rs": RS_TEST}


# Returns: A mark that skips a test where the pinned Rust or the sandbox is not there, saying which.
def needs_rust():
    why = "" if rust_tests.toolchain() else (
        "no pinned Rust is installed here (install Rust Anything into HASKAP_TOOLCHAINS)")
    if not why and not _bwrap_works():
        why = "the sandbox the tests run in cannot start here"
    return pytest.mark.skipif(bool(why), reason=why)


# A project holding ``base`` ({path: text}) and a change to it ({path: text, None to delete}),
#   frozen and exported as harness.host.checks.make_candidate does.
class Change:

    def __init__(self, tmp_path: Path, base: dict[str, str], change: dict[str, str | None]) -> None:
        repo = git_repo(tmp_path / "repo", base)
        at = host_git.out(repo, "rev-parse", "HEAD").strip()
        for rel, text in change.items():
            if text is None:
                (repo / rel).unlink()
                continue
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text, encoding="utf-8")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(repo)]
        subprocess.run([*git, "add", "-A", "-f"], check=True)
        subprocess.run([*git, "commit", "-qm", "change"], check=True)
        commit = host_git.out(repo, "rev-parse", "HEAD").strip()
        self.files = tuple(change)
        self.folder = tmp_path / "candidate"
        self.tree = git_ops.export_tree(repo, commit, self.folder / "files")
        self.cand = {"frozen": str(repo), "files": str(self.tree), "folder": str(self.folder),
                     "base": at, "commit": commit}

    # Runs both suites and the revert-and-rerun check, as a check of a run does.
    # Returns: ({suite's name: its SuiteResults}, the EfficacyResult).
    def check(self, command: str = PYTEST):
        ran, eff, _by_part = checks.run_suites(self.cand, self.files, command, "")
        return dict(ran), eff


# A crates.io of its own on this computer's loopback, holding ``crates`` ({name: its src/lib.rs},
#   each version 0.1.0). ``spoil`` names a crate whose file is not the one its index names.
# Yields: its address; the crates of a change come from it while this is open.
@contextmanager
def registry(monkeypatch, crates: dict[str, str], *, spoil: str = "") -> Iterator[str]:
    files, index = {}, {}
    for name, source in crates.items():
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for rel, text in (("Cargo.toml", f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n'),
                              ("src/lib.rs", source)):
                info = tarfile.TarInfo(f"{name}-0.1.0/{rel}")
                info.size = len(text.encode())
                tar.addfile(info, io.BytesIO(text.encode()))
        files[f"/dl/{name}/0.1.0/download"] = buf.getvalue()
        sha = hashlib.sha256(b"another file" if name == spoil else buf.getvalue()).hexdigest()
        index[f"/{name[:2]}/{name[2:4]}/{name}"] = json.dumps({
            "name": name, "vers": "0.1.0", "deps": [], "cksum": sha, "features": {}, "yanked": False}).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = {**files, **index, "/config.json": json.dumps({"dl": f"{url}/dl"}).encode()}.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *_a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # (A configured index on this computer is one the sandbox's registries may reach.)
    monkeypatch.setenv("UV_DEFAULT_INDEX", f"{url}/simple")
    monkeypatch.setattr(rust_tests, "INDEX_ARGS", (
        "--config", 'source.crates-io.replace-with="here"',
        "--config", f'source.here.registry="sparse+{url}/"'))
    try:
        yield url
    finally:
        server.shutdown()
        server.server_close()
