"""Large package verification remains bounded and precedes any extraction."""
from __future__ import annotations

import base64
import hashlib
import io
import os
import tarfile
from pathlib import Path

import pytest

from harness.runtime import toolchain_install as installer
from harness.runtime import toolchains


@pytest.mark.parametrize("data", [b"", b"binary\x00\xff" * 400_000])
def test_streamed_package_digests_match_all_previous_algorithms(tmp_path, data):
    archive = tmp_path / "archive"
    archive.write_bytes(data)
    assert installer._package_digests(archive) == (
        base64.b64encode(hashlib.sha512(data).digest()).decode(),
        hashlib.sha256(data).hexdigest(), hashlib.sha1(data).hexdigest())


def test_package_hashing_uses_only_bounded_reads(monkeypatch, tmp_path):
    archive = tmp_path / "archive"
    archive.write_bytes(b"x" * (3 * 1024 * 1024 + 17))
    original = Path.open
    reads = []

    class Reader:
        def __enter__(self):
            self.source = original(archive, "rb")
            return self

        def __exit__(self, *args):
            self.source.close()

        def read(self, size=-1):
            assert 0 < size <= 1024 * 1024
            reads.append(size)
            return self.source.read(size)

    monkeypatch.setattr(Path, "open", lambda *args, **kwargs: Reader())
    installer._package_digests(archive)
    assert len(reads) == 5


def package():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        binary = b"#!/bin/sh\necho verified\n"
        entry = tarfile.TarInfo("package/bin/tool")
        entry.size = len(binary)
        archive.addfile(entry, io.BytesIO(binary))
    data = buffer.getvalue()
    return data, {
        "url": "https://example.invalid/tool.tgz", "binary": "package/bin/tool",
        "sha512": base64.b64encode(hashlib.sha512(data).digest()).decode(),
        "sha256": hashlib.sha256(data).hexdigest(), "shasum": hashlib.sha1(data).hexdigest(),
        "binary_sha256": hashlib.sha256(binary).hexdigest(), "command": "tool"}


@pytest.mark.parametrize("pin", ["sha512", "sha256", "shasum"])
def test_bad_digest_refuses_before_extraction_and_preserves_install(monkeypatch, tmp_path, pin):
    data, declaration = package()
    declaration[pin] = "wrong"
    dest = tmp_path / "installed"
    dest.mkdir()
    (dest / "sentinel").write_text("previous install", encoding="utf-8")
    monkeypatch.setattr(installer.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(data))
    monkeypatch.setattr(tarfile, "open", lambda *a, **k: pytest.fail("unverified extraction"))
    with pytest.raises(installer.InstallError, match="does not match the pinned digests"):
        installer._install_package(declaration, dest)
    assert (dest / "sentinel").read_text(encoding="utf-8") == "previous install"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["installed"]


def test_verified_package_keeps_binary_check_marker_and_command(monkeypatch, tmp_path):
    data, declaration = package()
    monkeypatch.setattr(installer.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(data))
    dest = tmp_path / "installed"
    assert installer._install_package(declaration, dest) == declaration["sha256"]
    assert (dest / toolchains.MARKER).read_text(encoding="utf-8").strip() == declaration["sha256"]
    assert (dest / "bin/tool").resolve() == dest / declaration["binary"]
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (dest / declaration["binary"]).stat().st_mode & 0o777 == 0o755


def test_bad_executable_digest_preserves_previous_install(monkeypatch, tmp_path):
    data, declaration = package()
    declaration["binary_sha256"] = "wrong"
    dest = tmp_path / "installed"
    dest.mkdir()
    (dest / "sentinel").write_text("previous install", encoding="utf-8")
    monkeypatch.setattr(installer.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(data))
    with pytest.raises(installer.InstallError, match="not the pinned wrong"):
        installer._install_package(declaration, dest)
    assert (dest / "sentinel").read_text(encoding="utf-8") == "previous install"