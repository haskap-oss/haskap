# tests/entries/test_install_staging.py
# Purpose: Checks that an install clears the staging folders of installs of the same entry that
#   were killed, and never one still working or another entry's.
# Used by: pytest.

from __future__ import annotations

import os
from types import SimpleNamespace

from harness.entries import install
from harness.runtime import file_lock


def test_dead_staging_is_removed_live_and_others_kept(tmp_path, monkeypatch):
    entries = tmp_path / "entries"
    mine = entries / "mermaid"
    other = entries / "other"
    dead, live, theirs = mine / "tmpdead", mine / "tmplive", other / "tmpx"
    for d in (dead, live, theirs):
        d.mkdir(parents=True)
        (d / ".live").write_text("", encoding="utf-8")
    (dead / "big").write_text("x", encoding="utf-8")
    fd = os.open(live / ".live", os.O_RDWR | file_lock.BINARY)
    file_lock.flock(fd, file_lock.LOCK_EX)
    entry = SimpleNamespace(id="mermaid")
    monkeypatch.setattr(install, "install_dir", lambda e: mine / "pin")
    with install._staging(entry, mine) as tmp:
        assert not dead.exists() and live.exists() and theirs.exists()
        assert os.path.isdir(tmp)
    assert not os.path.exists(tmp)
    os.close(fd)
