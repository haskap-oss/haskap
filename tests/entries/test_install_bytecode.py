# tests/entries/test_install_bytecode.py
# Purpose: On Windows an entry's environment is compiled as it is installed (uv pip install
#   --compile-bytecode, harness.entries.install.compile_bytecode): its installation is read-only
#   in Windows' jail, so Python could never write a module's .pyc there and would compile every
#   module again at each launch. Linux and macOS install as before.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys

import pytest

from harness.entries import install
from tests.entries.test_install import _can_install, entry_with_index  # noqa: F401


@pytest.mark.parametrize("platform, expected", [("win32", ["--compile-bytecode"]),
                                                ("linux", []), ("darwin", [])])
def test_only_windows_compiles_an_environment_as_it_installs(monkeypatch, platform, expected):
    monkeypatch.setattr(sys, "platform", platform)
    assert install.compile_bytecode() == expected


@pytest.mark.skipif(sys.platform != "win32", reason="an installation is compiled on Windows only")
def test_a_windows_installation_holds_its_modules_compiled(entry_with_index):  # noqa: F811
    if not _can_install():
        pytest.skip("needs uv and Haskap's own Python 3.12")
    entry, url, _, _ = entry_with_index
    install.install(entry, index_url=url)
    dest = install.installed(entry)
    assert dest is not None
    site = install.venv_site_packages(dest / "venv")[0]
    assert list(site.glob("echodep*/__pycache__/*.pyc")) or list(
        site.glob("__pycache__/echodep*.pyc")), sorted(p.name for p in site.iterdir())
