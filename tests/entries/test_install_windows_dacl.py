# tests/entries/test_install_windows_dacl.py
# Purpose: Checks that a toolchain moved into place on Windows from its staging folder (whose list
#   passes nothing on: tempfile.mkdtemp's, protected since Python 3.12.4) takes its access list
#   from the toolchains folder (harness.runtime.toolchain_install._inherit), so a jail's grant on
#   that folder reaches it; and that a download given to its place in an installation's folder
#   (harness.entries.install._give, a hard link from the data store) takes that folder's list.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' access lists")
# The entry a jail's grant leaves, as SDDL names it (AC: ALL APPLICATION PACKAGES).
GRANTED = ";;;AC)"


def _sddl(path: Path) -> str:
    from harness.runtime import windows_sandbox

    return windows_sandbox.dacl_sddl(str(path))


# Returns: ``path``'s access entries alone (its list's flags, such as AI, left out).
def _entries(path: Path) -> str:
    sddl = _sddl(path)
    return sddl[sddl.index("("):] if "(" in sddl else ""


# Gives ``folder`` what a jail's grant gives (every AppContainer may read what is inside),
#   as an entry everything inside inherits.
def _granted(folder: Path) -> None:
    from harness.runtime import windows_sandbox

    windows_sandbox.grant(str(folder), windows_sandbox.ALL_APP_PACKAGES, "read")


# A toolchain moved into place from its staging folder (toolchain_install's) inherits its folder's list.
@windows
def test_a_toolchain_moved_into_place_inherits_the_toolchains_access_list(tmp_path):
    from harness.runtime import toolchain_install

    tools = tmp_path / "toolchains"
    tools.mkdir()
    _granted(tools)
    (tools / "other").mkdir()
    (tools / "other" / "f").write_bytes(b"o")
    with tempfile.TemporaryDirectory(dir=tools) as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        (home / "pwsh.exe").write_bytes(b"p")
        dest = tools / "pwsh-x"
        home.rename(dest)
        toolchain_install._inherit(dest)
    assert not _sddl(dest).startswith("D:P")
    assert _entries(dest / "pwsh.exe") == _entries(tools / "other" / "f")
    assert GRANTED in _entries(dest / "pwsh.exe")


# A download moved from the data store's incoming folder to its place in an installation's
# staging folder (install._give: a hard link) takes that folder's list, not the store's, so a
# build's jail granted the folder reads it (Kimi CLI's source archives).
@windows
def test_a_download_given_to_its_place_inherits_its_folders_access_list(tmp_path):
    from harness.entries import install

    store = tmp_path / "incoming"
    store.mkdir()
    cache = store / "a.part"
    cache.write_bytes(b"sdist")
    sources = tmp_path / "sources"
    sources.mkdir()
    _granted(sources)
    (sources / "other").write_bytes(b"o")
    assert GRANTED not in _entries(cache)
    install._give(cache, sources / "a.tar.gz")
    assert not cache.exists()
    assert (sources / "a.tar.gz").read_bytes() == b"sdist"
    assert _entries(sources / "a.tar.gz") == _entries(sources / "other")
    assert GRANTED in _entries(sources / "a.tar.gz")
