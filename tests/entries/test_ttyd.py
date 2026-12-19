# tests/entries/test_ttyd.py
# Purpose: The pinned ttyd made ready for a jail (adapters/_shared/ttyd.py): on Linux a copy,
#   executable; on Windows the pinned file itself, unchanged, and each entry that runs it there
#   asks for its pipes' names (manifest sandbox.windows_pipes). (A session served in the jail:
#   tests/entries/test_mini_swe_agent_adapter.py, tests/entries/test_mutmut_browse.py.)
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import sys

from adapters._shared import ttyd
from harness.entries import registry


def test_the_pinned_file_runs_unchanged(tmp_path):
    pinned = tmp_path / "inst" / ttyd.name()
    pinned.parent.mkdir()
    pinned.write_bytes(b"a program")
    dest = tmp_path / "scratch" / "bin" / ttyd.name()
    got = ttyd.runnable(pinned, dest)
    assert got.read_bytes() == pinned.read_bytes() == b"a program"
    if sys.platform == "win32":
        assert got == pinned and not dest.exists()
    else:
        assert got == dest and os.access(got, os.X_OK) and not os.access(pinned, os.X_OK)


def test_every_entry_with_its_windows_build_asks_for_its_pipes():
    found = []
    for id_, e in registry.entries().items():
        extra = e.manifest.install.extra.get("windows-x64") or ()
        if any("ttyd" in x.url for x in extra):
            found.append(id_)
            assert e.manifest.sandbox.windows_pipes, id_
    assert {"mini-swe-agent", "mutmut", "vhs"} <= set(found)
