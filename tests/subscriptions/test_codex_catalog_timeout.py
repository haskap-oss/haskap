# tests/subscriptions/test_codex_catalog_timeout.py
# Purpose: Checks that a Codex runtime that does not list its models in time, or lists them
#   in another shape (not JSON, not an object, models not a list of objects), reads as
#   unavailable: model_catalog raises RuntimeUnavailable saying so, known_models answers {},
#   and no catalog file is written. A saved catalog file of another shape also gives {}.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Codex binary is a stand-in script (one that hangs, or one that prints a given
# listing); no Codex runs.

from __future__ import annotations

import pytest

from harness.subscription import codex_runtime


# Returns: A Codex stand-in in ``tmp_path`` that runs Python ``code`` (with ``args``): a shell
#   script, or on Windows, which runs no shell script, a .cmd file.
def _standin(tmp_path, code: str, *args: str):
    import shlex
    import subprocess
    import sys

    if sys.platform == "win32":
        codex = tmp_path / "codex.cmd"
        line = subprocess.list2cmdline([sys.executable, "-c", code, *args])
        codex.write_text(f"@{line}\r\n", encoding="utf-8")
        return codex
    codex = tmp_path / "codex"
    argv = " ".join(shlex.quote(a) for a in (sys.executable, "-c", code, *args))
    codex.write_text(f"#!/bin/sh\nexec {argv}\n", encoding="utf-8")
    codex.chmod(0o755)
    return codex


# A Codex stand-in that never answers `debug models`, and a short limit.
@pytest.fixture
def hung(tmp_path, monkeypatch):
    codex = _standin(tmp_path, "import time; time.sleep(5)")
    monkeypatch.setattr(codex_runtime, "binary", lambda: codex)
    monkeypatch.setattr(codex_runtime, "version", lambda: "0.0.0-standin")
    monkeypatch.setattr(codex_runtime, "CATALOG_SECONDS", 0.5)
    return tmp_path / "home"


# Checks the error model_catalog raises for a listing that does not come in time.
def test_a_listing_that_does_not_come_in_time_is_runtime_unavailable(hung):
    with pytest.raises(codex_runtime.RuntimeUnavailable, match="did not list its models within 0.5 seconds"):
        codex_runtime.model_catalog(hung)
    assert list(hung.iterdir()) == []


# Checks that known_models answers {} then, as it does for any catalog it cannot read.
def test_known_models_is_empty_when_the_listing_does_not_come_in_time(hung):
    assert codex_runtime.known_models(hung) == {}


# Checks that Codex lists its models in its own folder: the one Haskap was started in may be a project, whose settings
# Codex reads.
def test_the_listing_is_made_in_codexs_own_folder(tmp_path, monkeypatch):
    codex = _standin(tmp_path, "import json, os; print(json.dumps({'models': [], 'at': os.getcwd()}))")
    monkeypatch.setattr(codex_runtime, "binary", lambda: codex)
    monkeypatch.setattr(codex_runtime, "version", lambda: "0.0.0-standin")
    (tmp_path / "project").mkdir()
    monkeypatch.chdir(tmp_path / "project")
    assert str(tmp_path / "home") in codex_runtime.model_catalog(tmp_path / "home").read_text(encoding="utf-8")


# A Codex stand-in whose `debug models` prints listing.
def _printing(tmp_path, monkeypatch, listing: str):
    (tmp_path / "listing.txt").write_text(listing, encoding="utf-8")
    codex = _standin(tmp_path, "import sys; sys.stdout.write(open(sys.argv[1]).read())",
                     str(tmp_path / "listing.txt"))
    monkeypatch.setattr(codex_runtime, "binary", lambda: codex)
    monkeypatch.setattr(codex_runtime, "version", lambda: "0.0.0-standin")
    return tmp_path / "home"


# Checks each listing of another shape: unavailable, {} and nothing written.
@pytest.mark.parametrize("listing", ["[1, 2]", '"models"', "7", "null", "not json",
                                     '{"models": [1]}', '{"models": "gpt"}'])
def test_a_listing_of_another_shape_is_runtime_unavailable(tmp_path, monkeypatch, listing):
    home = _printing(tmp_path, monkeypatch, listing)
    with pytest.raises(codex_runtime.RuntimeUnavailable, match="in a shape Haskap does not know"):
        codex_runtime.model_catalog(home)
    assert list(home.iterdir()) == []
    assert codex_runtime.known_models(home) == {}


# Checks that a listing of the known shape is read, and that a saved catalog file of another
# shape gives {}.
def test_a_listing_of_the_known_shape_is_read_and_a_saved_file_of_another_is_not(tmp_path, monkeypatch):
    home = _printing(tmp_path, monkeypatch, '{"models": [{"slug": "gpt-standin"}]}')
    assert list(codex_runtime.known_models(home)) == ["gpt-standin"]
    codex_runtime.model_catalog(home).write_text("[1, 2]", encoding="utf-8")
    assert codex_runtime.known_models(home) == {}
