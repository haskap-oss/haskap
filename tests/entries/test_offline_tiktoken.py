# tests/entries/test_offline_tiktoken.py
# Purpose: adapters/_shared/offline.tiktoken_env finds LiteLLM's bundled tokenizer folder in an
#   installation's environment where each platform puts its site-packages
#   (install.venv_site_packages): lib/python3.*/site-packages, on Windows Lib\site-packages.

import sys
from pathlib import Path

import pytest

from adapters._shared import offline

TOKENIZERS = Path("litellm") / "litellm_core_utils" / "tokenizers"


@pytest.mark.parametrize("platform, site", [("linux", "venv/lib/python3.12/site-packages"),
                                            ("darwin", "venv/lib/python3.11/site-packages"),
                                            ("win32", "venv/Lib/site-packages")])
def test_it_names_the_bundled_tokenizers_where_the_platform_keeps_them(
        tmp_path, monkeypatch, platform, site):
    folder = tmp_path / site / TOKENIZERS
    folder.mkdir(parents=True)
    monkeypatch.setattr(sys, "platform", platform)
    assert offline.tiktoken_env(tmp_path) == {"TIKTOKEN_CACHE_DIR": str(folder)}


def test_an_installation_without_litellm_names_nothing(tmp_path, monkeypatch):
    (tmp_path / "venv" / "Lib" / "site-packages").mkdir(parents=True)
    (tmp_path / "venv" / "lib" / "python3.12" / "site-packages").mkdir(parents=True)
    for platform in ("linux", "win32"):
        monkeypatch.setattr(sys, "platform", platform)
        assert offline.tiktoken_env(tmp_path) == {}
