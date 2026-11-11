"""Writing-cache hashing preserves its format with bounded file reads."""
from __future__ import annotations

import hashlib
from pathlib import Path

from harness.writing.install import _tree_digest


def test_streamed_digest_matches_existing_format(tmp_path):
    (tmp_path / "nested").mkdir()
    for name, data in [("empty", b""), ("nested/cache", b"tex\x00\xff" * 500_000),
                       ("first", b"first")]:
        (tmp_path / name).write_bytes(data)
    expected = hashlib.sha256()
    for path in sorted(p for p in tmp_path.rglob("*") if p.is_file()):
        expected.update(str(path.relative_to(tmp_path)).encode())
        expected.update(path.read_bytes())
    assert _tree_digest(tmp_path) == expected.hexdigest()


def test_digest_never_reads_an_entire_cache_file(monkeypatch, tmp_path):
    (tmp_path / "cache").write_bytes(b"x" * (3 * 1024 * 1024 + 17))
    original = Path.open
    sizes = []

    class BoundedReader:
        def __init__(self, source):
            self.source = source

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.source.close()

        def read(self, size=-1):
            assert 0 < size <= 1024 * 1024
            sizes.append(size)
            return self.source.read(size)

    def checked_open(path, mode="r", *args, **kwargs):
        source = original(path, mode, *args, **kwargs)
        return BoundedReader(source) if mode == "rb" else source

    monkeypatch.setattr(Path, "open", checked_open)
    assert len(_tree_digest(tmp_path)) == 64
    assert len(sizes) == 5  # Four data reads, then EOF.


def test_empty_tree_digest(tmp_path):
    assert _tree_digest(tmp_path) == hashlib.sha256().hexdigest()