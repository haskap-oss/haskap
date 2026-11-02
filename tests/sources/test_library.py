# tests/sources/test_library.py
# Purpose: Acceptance coverage for approved dataset/template downloads, integrity, revocation and offline reuse.
# Used by: pytest focused source-library runs; all HTTP endpoints are loopback stand-ins.

from __future__ import annotations

import hashlib
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from harness import paths, sources
from harness.sources import library as library_mod


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append(self.path)
        body = self.server.bodies.get(self.path)
        if body is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format, *_args):
        pass


@pytest.fixture
def standin():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.bodies = {}
    server.seen = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_LAYOUT", "xdg")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    return tmp_path


def _register(standin, kind: str, body: bytes, digest: str | None = None) -> dict:
    suffix = "tar.gz" if kind == "dataset" else "tex"
    path = f"/{kind}/payload.{suffix}"
    standin.bodies[path] = body
    return sources.register({
        "id": f"local-{kind}",
        "name": f"Local {kind}",
        "kind": kind,
        "url": f"http://127.0.0.1:{standin.server_port}{path}",
        "sha256": digest or hashlib.sha256(body).hexdigest(),
        "licence": "Test licence",
        "terms_url": "https://example.test/terms",
        "max_bytes": 4096,
        "hosts": ["127.0.0.1"],
    })


@pytest.mark.parametrize(("kind", "body"), [
    ("dataset", b"dataset-archive\x00\xff"),
    ("template", b"\\documentclass{article}\n\\begin{document}\n\\end{document}\n"),
])
def test_approval_verified_cache_and_offline_use(library, standin, kind, body):
    registered = _register(standin, kind, body)
    source_id = registered["id"]

    with pytest.raises(sources.ApprovalRequiredError, match="not approved"):
        sources.fetch(source_id)
    assert standin.seen == []
    assert sources.cached_path(source_id) is None

    sources.approve(source_id)
    cached = sources.fetch(source_id)
    assert cached.read_bytes() == body
    assert cached.parent == paths.data_dir() / "library" / "sources" / source_id
    assert sources.cached_path(source_id) == cached
    assert standin.seen == [f"/{kind}/payload." + ("tar.gz" if kind == "dataset" else "tex")]

    standin.shutdown()
    standin.server_close()
    assert sources.fetch(source_id) == cached
    assert cached.read_bytes() == body
    assert len(standin.seen) == 1

    row = next(row for row in sources.view() if row["id"] == source_id)
    assert row["status"] == "approved"
    assert row["cached"]["sha256"] == hashlib.sha256(body).hexdigest()
    assert row["cached"]["licence"] == "Test licence"
    assert row["cached"]["size"] == len(body)


@pytest.mark.parametrize("kind", ["dataset", "template"])
def test_wrong_checksum_never_commits(library, standin, kind):
    body = (kind + " bytes").encode()
    source_id = _register(standin, kind, body, digest="0" * 64)["id"]
    sources.approve(source_id)

    with pytest.raises(sources.ChecksumError, match="sha256 mismatch"):
        sources.fetch(source_id)
    assert sources.cached_path(source_id) is None
    assert not (paths.data_dir() / "library" / "sources" / source_id / "payload").exists()
    assert list((paths.data_dir() / "library" / "sources" / source_id).iterdir()) == []


@pytest.mark.parametrize("kind", ["dataset", "template"])
def test_revoke_and_remove_have_distinct_explicit_effects(library, standin, kind):
    source_id = _register(standin, kind, kind.encode())["id"]
    sources.approve(source_id)
    cached = sources.fetch(source_id)

    assert sources.remove_cached(source_id) is True
    assert not cached.exists()
    assert any(row["id"] == source_id and row["approved"] for row in sources.view())
    assert sources.fetch(source_id).exists()

    sources.revoke(source_id)
    assert sources.cached_path(source_id) == cached
    assert cached.read_bytes() == kind.encode()
    with pytest.raises(sources.ApprovalRequiredError):
        sources.fetch(source_id)
    assert len(standin.seen) == 2

    sources.approve(source_id)
    assert sources.cached_path(source_id) == cached
    assert sources.fetch(source_id) == cached
    assert len(standin.seen) == 2


def test_externally_verified_file_needs_checksum_not_legacy_approval(library, standin):
    body = b"publisher-verified bytes"
    source_id = _register(standin, "dataset", body)["id"]
    external = library / "verified-download.tar.gz"
    external.write_bytes(body)
    cached = sources.cache_verified(source_id, external)
    assert cached.read_bytes() == body and sources.cached_path(source_id) == cached
    assert standin.seen == []
    external.write_bytes(b"changed after verification")
    with pytest.raises(sources.ChecksumError, match="sha256 mismatch"):
        sources.cache_verified(source_id, external)
    assert sources.cached_path(source_id).read_bytes() == body


def test_read_only_declarations_and_cache_reads_create_no_lock(library, standin, monkeypatch):
    body = b"cache-read-only"
    source_id = _register(standin, "dataset", body)["id"]
    sources.approve(source_id)
    cached = sources.fetch(source_id)

    def refuse_open(*_args, **_kwargs):
        raise AssertionError("a read-only source lookup tried to open a lock file")

    monkeypatch.setattr(library_mod.os, "open", refuse_open)
    assert sources.declarations()
    assert sources.cached_path(source_id) == cached


def test_registry_entries_are_pinned_or_marked_unverified(library):
    rows = sources.declarations()
    assert rows
    for row in rows:
        assert row["sha256"] == "unverified" or re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
        assert row["licence"] and row["terms_url"] and row["kind"]


def test_large_downloads_get_time_for_a_slow_connection():
    small = {"max_bytes": 1000}
    large = {"max_bytes": 900_000_000}
    assert library_mod._total_seconds(small) == library_mod.TOTAL_SECONDS
    assert library_mod._total_seconds(large) >= large["max_bytes"] / library_mod.MIN_BYTES_PER_SECOND


def test_runs_see_verified_cached_sources_read_only_regardless_of_legacy_status(
        library, standin, monkeypatch):
    from harness.loop import engine
    from harness.runtime import sandbox

    source_id = _register(standin, "dataset", b"verified-bytes")["id"]
    assert library_mod.mounts() == []
    sources.approve(source_id)
    assert library_mod.mounts() == []
    cached = sources.fetch(source_id)
    rows = library_mod.mounts()
    assert [(r["id"], r["path"]) for r in rows] == [(source_id, str(cached))]

    repo = library / "repo"
    repo.mkdir()
    config = SimpleNamespace(
        repo_path=str(repo), runs_root=paths.resolve("runs"),
        worktree_root=paths.resolve("worktrees"), resolved_archive_root=paths.resolve("archive"),
        resolved_copy_root=paths.resolve("copies"),
        resolved_snapshot_root=paths.resolve("copies") / ".snapshots",
        resolved_project_root=paths.resolve("projects"))
    binds = sandbox.binds_for(config, harness_root=sandbox.HARNESS_ROOT, tickets_root=library / "t")
    assert cached.parent in binds.read_only and cached.parent not in binds.writable

    monkeypatch.setenv(library_mod.MOUNTS_ENV, library_mod.handoff())
    assert library_mod.handed() == rows
    said = engine._sources_words()
    assert source_id in said and str(cached) in said

    sources.revoke(source_id)
    assert library_mod.mounts() == rows
    monkeypatch.setenv(library_mod.MOUNTS_ENV, library_mod.handoff())
    assert engine._sources_words() == said
