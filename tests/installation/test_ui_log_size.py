# tests/installation/test_ui_log_size.py
# Purpose: Checks that a UI log (ui-<port>.log) past LOG_KEEP_BYTES is moved aside before a new start
#   appends to it, and a smaller one (or none) is left alone.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness import install


def test_a_large_ui_log_is_kept_aside_and_a_small_one_is_left(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "LOG_KEEP_BYTES", 10)
    big = tmp_path / "ui-8080.log"
    big.write_bytes(b"x" * 11)
    install.keep_log_size(big)
    assert not big.exists()
    assert (tmp_path / "ui-8080.log.1").read_bytes() == b"x" * 11

    small = tmp_path / "ui-8081.log"
    small.write_bytes(b"y" * 10)
    install.keep_log_size(small)
    assert small.read_bytes() == b"y" * 10
    assert not (tmp_path / "ui-8081.log.1").exists()


def test_a_missing_ui_log_is_no_error(tmp_path):
    install.keep_log_size(tmp_path / "ui-9.log")
    assert not (tmp_path / "ui-9.log").exists()
