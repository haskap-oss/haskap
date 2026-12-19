# tests/installation/test_setup_interrupt.py
# Purpose: Checks that `harness setup run` (the step ./setup.sh hands over to) stops
#   cleanly when it is interrupted: SIGTERM or Ctrl+C during an installation says how
#   to continue, exits 130, leaves no temporary download folder and restores the
#   SIGTERM handler.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import argparse
import signal
import sys
import tempfile
from pathlib import Path

import pytest

from harness import install, setup_cli


# A component that is not installed yet, so cmd_run installs it.
def _missing(cid: str) -> install.Component:
    return install.Component(cid, cid, False, "a test component", "missing", installable=True)


# The parsed arguments of `harness setup run --no-start --no-browser`.
def _args() -> argparse.Namespace:
    return argparse.Namespace(required_only=False, no_start=True, port=None, no_browser=True,
                              restart=False)


# Checks that SIGTERM (what `kill` sends by default) and Ctrl+C during an
# installation each make cmd_run say how to continue, return 130, remove the
# download's temporary folder and put the previous SIGTERM handler back.
@pytest.mark.parametrize("how", ["sigterm", "ctrl_c"])
def test_an_interrupted_installation_says_how_to_continue_and_leaves_no_download(
        tmp_path, monkeypatch, capsys, how):
    temps: list[Path] = []

    # Stands in for a download: a temporary folder like toolchain_install's, then the
    # interruption arrives while it is open.
    def install_component(cid, *, wait=0):
        with tempfile.TemporaryDirectory(dir=tmp_path) as tmp:
            temps.append(Path(tmp))
            (Path(tmp) / "partial").write_bytes(b"x" * 1024)
            if how == "sigterm":
                signal.raise_signal(signal.SIGTERM)   # (os.kill would end the process on Windows)
            else:
                raise KeyboardInterrupt
            return True, "installed"

    monkeypatch.setattr(install, "components", lambda: [_missing("node")])
    monkeypatch.setattr(install, "missing_required", lambda found: [])
    monkeypatch.setattr(install, "install_component", install_component)
    # No catalog entry is installed by this test (the interruption comes first).
    monkeypatch.setattr(setup_cli, "install_entries", lambda names: 0)
    before = signal.getsignal(signal.SIGTERM)

    try:
        status = setup_cli.cmd_run(_args())
    except KeyboardInterrupt:
        pytest.fail("the interruption escaped cmd_run: no message, no status 130")
    assert status == 130
    out = capsys.readouterr().out
    # (On Windows it names .\setup.ps1, as setup_cli._say does there.)
    want = "Interrupted. Run ./setup.sh again: it continues where it stopped."
    assert (want.replace("./setup.sh", ".\\setup.ps1") if sys.platform == "win32" else want) in out
    assert temps and not any(t.exists() for t in temps), temps
    assert signal.getsignal(signal.SIGTERM) is before
