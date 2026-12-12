# tests/support/install_standin.py
# Purpose: A stand-in for installing catalog entries, so the Catalog's Install, Haskap's install
#   question and `./setup.sh install entry:<id>` can be tested without downloading anything: the
#   entries named ``missing`` are not installed, and installing one goes through the real queue
#   (harness.entries.install_queue) and the real checks (its room, its progress, its errors), with
#   harness.entries.install.install replaced by a stand-in that says its phases, makes part of its
#   installation in a temporary folder of a test root (so its percent is measured as a real one's
#   is), waits until the test lets it finish (or fail), and then counts it installed, its
#   installation a small folder there (toolchains/entries/<id>/pin/ of the test root), which the
#   real Uninstall (harness.entries.install.uninstall) removes. Entries named ``placed`` start
#   installed that way; nothing of this computer's own installations is ever touched. An
#   installed entry that needs a virtual display counts as having brought its Xvfb, as a real
#   install does.
# Used by: tests/entries/test_install_queue.py, tests/entries/test_entry_uninstall.py,
#   tests/haskap_agents/test_install_questions.py, tests/ui/test_entry_install_ui.py.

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
    # much of its installation a stand-in install makes before it waits (0.4: "40%"); ``placed``:
    # the entries installed as a folder of the test root (place), which Uninstall can remove.
    def __init__(self, monkeypatch, tmp_path: Path, missing=(), *, free: int = 500 << 30,
                 share: float = 0.4, sizes_of: dict | None = None, placed=()):
        from harness.entries import install, install_queue, sizes

        self.missing = set(missing)
        self.free = free
        self.share = share
        self.started: list[str] = []
        self.gates: dict[str, threading.Event] = {}
        self.failures: dict[str, str] = {}
        # As the real installations are kept: <toolchains>/entries/<id>/<pin>/.
        self.root = Path(tmp_path) / "standin-toolchains" / "entries"
        self.root.mkdir(parents=True, exist_ok=True)
        self.placed: set[str] = set()
        real_installed = install.installed
        self._real_installed = real_installed
        monkeypatch.setattr(install, "installed", self._installed)
        monkeypatch.setattr(install, "install", self._install)
        monkeypatch.setattr(install, "install_dir", lambda e: self.root / e.id / "pin")
        rows = {i: {"bytes": 2_100_000_000, "install": INSTALL_BYTES, "basis": "measured"}
                for i in self.missing | set(placed)}
        rows.update(sizes_of or {})
        data = Path(tmp_path) / "entry-sizes.json"
        data.write_text(json.dumps({"format": 1, "measured": "2026-11-18", "entries": rows,
                                    "total_bytes": 58_300_000_000}), encoding="utf-8")
        monkeypatch.setattr(sizes, "DATA", data)
        monkeypatch.setattr(sizes, "_cache", {"mtime": None, "data": {}})
        monkeypatch.setattr(sizes, "free_space", lambda: self.free)
        monkeypatch.setattr(install_queue, "POLL", 0.1)
        # The real install also installs what the entry needs of this computer, such as the
        # pinned Xvfb for an entry that needs a virtual display (harness.entries.needs): once a
        # stand-in install has installed such an entry, this computer counts as having it.
        from harness.runtime import display

        real_display = display.problem
        self.displays: set[str] = set()
        monkeypatch.setattr(display, "problem", lambda: "" if self.displays & self.placed else real_display())
        install_queue.reset()
        for i in placed:
            self.place(i)

    # Installs ``entry_id`` as a folder of the test root at once (toolchains/entries/<id>/pin/,
    # with one file of INSTALL_BYTES), as if it had been installed.
    def place(self, entry_id: str) -> Path:
        from harness.entries import registry

        entry = registry.get(entry_id)
        if entry is not None and "display" in entry.manifest.sandbox.needs:
            self.displays.add(entry_id)
        pin = self.root / entry_id / "pin"
        pin.mkdir(parents=True, exist_ok=True)
        (pin / "part").write_bytes(b"x" * INSTALL_BYTES)
        self.placed.add(entry_id)
        self.missing.discard(entry_id)
        return pin

    # The installed check: None for a missing entry or a placed one whose folder is gone (it was
    # uninstalled), else its folder (as if installed).
    def _installed(self, entry):
        if entry.id in self.missing:
            return None
        if entry.id in self.placed:
            pin = self.root / entry.id / "pin"
            return pin if pin.is_dir() else None
        return self.root / entry.id / "installed"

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
        self.place(entry.id)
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
