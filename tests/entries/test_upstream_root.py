# tests/entries/test_upstream_root.py
# Purpose: An entry whose pinned source is not fetched in a folder that may not be written (the
#   Mac app's signed bundle) is fetched under $HASKAP_UPSTREAM_ROOT instead, with its record.

from __future__ import annotations

import shutil
from pathlib import Path

from harness.entries import registry, upstream


def _checkout_with_record_only(tmp_path: Path, entry_id: str) -> tuple[Path, Path]:
    real = registry.root()
    base = tmp_path / "bundle"
    (base / "adapters").mkdir(parents=True)
    shutil.copytree(real / "adapters" / f"{entry_id.replace('-', '_')}_adapter",
                    base / "adapters" / f"{entry_id.replace('-', '_')}_adapter")
    (base / "adapters" / "index.yaml").write_text(f"entries: [{entry_id}]\n", encoding="utf-8")
    m = registry.load_one(entry_id, real).manifest
    src = base / m.source.path
    src.mkdir(parents=True)
    shutil.copyfile(real / m.source.path / upstream.RECORD, src / upstream.RECORD)
    return base, src


def test_without_the_variable_the_source_stays_in_the_checkout(tmp_path, monkeypatch):
    monkeypatch.delenv(registry.UPSTREAM_ROOT_ENV, raising=False)
    base, src = _checkout_with_record_only(tmp_path, "gitleaks")
    assert registry.load_one("gitleaks", base).source_dir == src


def test_with_the_variable_a_missing_source_goes_to_the_data_folder(tmp_path, monkeypatch):
    base, src = _checkout_with_record_only(tmp_path, "gitleaks")
    data = tmp_path / "data" / "upstream"
    monkeypatch.setenv(registry.UPSTREAM_ROOT_ENV, str(data))
    e = registry.load_one("gitleaks", base)
    assert e.source_dir == data / "catalog_upstream" / "gitleaks"
    assert (e.source_dir / upstream.RECORD).read_bytes() == (src / upstream.RECORD).read_bytes()
    # The bundle is unchanged: its folder holds the record alone.
    assert [p.name for p in src.iterdir()] == [upstream.RECORD]
    # A fetched file there is kept on the next load (the same pin).
    (e.source_dir / "LICENSE").write_text("x", encoding="utf-8")
    assert (registry.load_one("gitleaks", base).source_dir / "LICENSE").is_file()


def test_a_changed_pin_replaces_the_old_fetched_copy(tmp_path, monkeypatch):
    base, src = _checkout_with_record_only(tmp_path, "gitleaks")
    data = tmp_path / "data" / "upstream"
    monkeypatch.setenv(registry.UPSTREAM_ROOT_ENV, str(data))
    alt = registry.load_one("gitleaks", base).source_dir
    (alt / "old.txt").write_text("x", encoding="utf-8")
    (alt / upstream.RECORD).write_text("{}", encoding="utf-8")
    alt2 = registry.load_one("gitleaks", base).source_dir
    assert not (alt2 / "old.txt").exists()
    assert (alt2 / upstream.RECORD).read_bytes() == (src / upstream.RECORD).read_bytes()


def test_a_run_restores_a_missing_pinned_source_before_the_step(tmp_path, monkeypatch):
    from harness.entries import run as entry_run

    base, _ = _checkout_with_record_only(tmp_path, "gitleaks")
    monkeypatch.setenv(registry.UPSTREAM_ROOT_ENV, str(tmp_path / "data" / "upstream"))
    e = registry.load_one("gitleaks", base)
    fetched = []
    monkeypatch.setattr(upstream, "restore_from",
                        lambda root: (fetched.append(Path(root)), ("restored", "upstream"))[1])
    entry_run._restore_missing_source(e)
    assert fetched == [e.source_dir]
    # A source already there is left alone.
    (e.source_dir / "config").mkdir()
    (e.source_dir / "config" / "gitleaks.toml").write_text("x", encoding="utf-8")
    entry_run._restore_missing_source(e)
    assert fetched == [e.source_dir]


def test_a_missing_source_that_cannot_be_fetched_is_refused_with_what_to_do(
        tmp_path, monkeypatch):
    import pytest

    from harness.entries import run as entry_run

    base, _ = _checkout_with_record_only(tmp_path, "gitleaks")
    monkeypatch.setenv(registry.UPSTREAM_ROOT_ENV, str(tmp_path / "data" / "upstream"))
    e = registry.load_one("gitleaks", base)

    def offline(root):
        raise ValueError("no network")

    monkeypatch.setattr(upstream, "restore_from", offline)
    with pytest.raises(entry_run.EntryRefused, match="entries install gitleaks"):
        entry_run._restore_missing_source(e)


def test_a_lockfile_kept_beside_the_record_is_not_a_fetched_source(tmp_path):
    from harness.entries import upstream

    (tmp_path / upstream.RECORD).write_text("{}", encoding="utf-8")
    (tmp_path / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    assert upstream.missing_source(tmp_path)
    (tmp_path / "codex-rs").mkdir()
    assert not upstream.missing_source(tmp_path)
