# tests/installation/test_ttyd_toolchain.py
# Purpose: The pinned ttyd (the page an entry's own terminal is shown in): installed only when it
#   is the pinned file, reported by its marker, and fetched once by the first terminal run
#   (adapters/_shared/terminal.py ready), which says so.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import io
import sys

import pytest

from harness.runtime import toolchain_install, toolchains


# A declaration of "ttyd" whose pinned file is ``data``, served in place of the network.
def _serve(monkeypatch, tmp_path, data: bytes, pinned: bytes) -> list[str]:
    asked: list[str] = []
    decl = {"version": "1", "url": "https://example.test/1/ttyd",
            "sha256": hashlib.sha256(pinned).hexdigest()}
    monkeypatch.setattr(toolchains, "declared_one", lambda name: dict(decl))
    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "tc")

    # Stands in for the download.
    def urlopen(url, timeout=0):
        asked.append(url)
        return io.BytesIO(data)

    monkeypatch.setattr(toolchain_install.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(toolchain_install.mirror, "file_url", lambda sha256: "")
    return asked


def test_only_the_pinned_file_is_installed(monkeypatch, tmp_path):
    asked = _serve(monkeypatch, tmp_path, b"another file", b"the program")
    with pytest.raises(toolchain_install.InstallError, match="not the pinned"):
        toolchain_install.install_ttyd()
    assert asked and toolchains.ttyd() is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a terminal opens on Linux only")
def test_the_first_terminal_fetches_it_once_and_says_so(monkeypatch, tmp_path):
    from adapters._shared import terminal

    asked = _serve(monkeypatch, tmp_path, b"the program", b"the program")
    said: list[dict] = []
    terminal.ready(said.append)
    terminal.ready(said.append)
    assert len(asked) == 1 and [r["control"] for r in said] == ["terminal_page"]
    assert toolchains.ttyd().read_bytes() == b"the program"
