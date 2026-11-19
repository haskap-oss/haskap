# tests/support/install_standin.py
# Purpose: A stand-in for installing catalog entries, so the Catalog's Install, Haskap's install
#   question and `./setup.sh install entry:<id>` can be tested without downloading anything: the
#   entries named ``missing`` are not installed, and installing one goes through the real queue
#   (harness.entries.install_queue) and the real checks (its room, its progress, its errors), with
#   harness.entries.install.install replaced by a stand-in that says its phases, makes part of its
#   installation in a temporary folder of a test root (so its percent is measured as a real one's
#   is), waits until the test lets it finish (or fail), and then counts it installed.
# Used by: tests/entries/test_install_queue.py, tests/haskap_agents/test_install_questions.py,
#   tests/ui/test_entry_install_ui.py.

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from pathlib import Path

# Each stand-in entry's measured size: its installation (what its percent is measured against).
INSTALL_BYTES = 1_000_000


class InstallStandIn:
    # Replaces the installer, the installed check, the size estimates and this computer's free
    # space (``free`` bytes) for the test; ``missing``: the entries not installed; ``share``: how
    # much of its installation a stand-in install makes before it waits (0.4: "40%").
    def __init__(self, monkeypatch, tmp_path: Path, missing=(), *, free: int = 500 << 30,
                 share: float = 0.4, sizes_of: dict | None = None):
        from harness.entries import install, install_queue, sizes

        self.missing = set(missing)
        self.free = free
        self.share = share
        self.started: list[str] = []
        self.gates: dict[str, threading.Event] = {}
        self.failures: dict[str, str] = {}
        self.root = Path(tmp_path) / "standin-entries"
        self.root.mkdir(parents=True, exist_ok=True)
        real_installed = install.installed
        self._real_installed = real_installed
        monkeypatch.setattr(install, "installed", self._installed)
        monkeypatch.setattr(install, "install", self._install)
        monkeypatch.setattr(install, "install_dir", lambda e: self.root / e.id / "pin")
        rows = {i: {"bytes": 2_100_000_000, "install": INSTALL_BYTES, "basis": "measured"}
                for i in self.missing}
        rows.update(sizes_of or {})
        data = Path(tmp_path) / "entry-sizes.json"
        data.write_text(json.dumps({"format": 1, "measured": "2026-11-18", "entries": rows,
                                    "total_bytes": 58_300_000_000}))
        monkeypatch.setattr(sizes, "DATA", data)
        monkeypatch.setattr(sizes, "_cache", {"mtime": None, "data": {}})
        monkeypatch.setattr(sizes, "free_space", lambda: self.free)
        monkeypatch.setattr(install_queue, "POLL", 0.1)
        install_queue.reset()

    # The installed check: None for a missing entry, else its folder (as if installed).
    def _installed(self, entry):
        return None if entry.id in self.missing else self.root / entry.id / "installed"

    # The stand-in installer: says its phases, makes ``share`` of its installation, waits for its
    # gate (release, fail), then counts it installed or raises InstallError.
    def _install(self, entry, **_kw) -> str:
        from harness.entries import install
        from harness.runtime.toolchain_install import InstallError

        self.started.append(entry.id)
        gate = self.gates.setdefault(entry.id, threading.Event())
        folder = self.root / entry.id
        folder.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix="tmp", dir=folder))
        try:
            (tmp / "env").mkdir()
            install._say("Installing its Python packages")
            (tmp / "env" / "part").write_bytes(b"x" * int(INSTALL_BYTES * self.share))
            gate.wait(60)
            if entry.id in self.failures:
                raise InstallError(self.failures.pop(entry.id))
            install._say("Checking it")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.missing.discard(entry.id)
        return f"{entry.manifest.name} installed (stand-in)"

    # Lets the stand-in install of ``entry_id`` finish.
    def release(self, entry_id: str) -> None:
        self.gates.setdefault(entry_id, threading.Event()).set()

    # Makes the stand-in install of ``entry_id`` fail with ``message`` once it is let go.
    def fail(self, entry_id: str, message: str) -> None:
        self.failures[entry_id] = message
        self.release(entry_id)

    # Lets every stand-in install finish (at a test's end).
    def release_all(self) -> None:
        for i in list(self.missing) + list(self.gates):
            self.release(i)
