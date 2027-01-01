# tests/ui/test_entry_cache_ui.py
# Purpose: Checks in a real Chrome the model cache an installed entry keeps between runs, on its
#   page's Setup (page/entry_setup.js entryCacheGroup; DeepSpot-M's weights): what it holds and
#   its size in one line, and one button that says its state in words: "Clear <size>" while it
#   holds files (asking once more, then emptying it: the files are gone on disk and the button
#   says "Empty"), "In use by a run" while a launch holds it (disabled, nothing cleared); its
#   other Hugging Face downloads said after its checked weights and cleared with them. No
#   button on the page starts a run. The files are stand-ins written here; nothing is downloaded.
# Used by: pytest (scripts/run_tests.py collects it). A browser test: run this file alone.

from __future__ import annotations

import hashlib
import os

import pytest

from harness.entries import accounts, entry_cache, install_queue, registry, setup
from harness.runtime import confine, toolchains
from tests.entries.test_entry_cache import _in_git
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_entry_run_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

REV = "48be27af436a50e5c74175680ac2b7b2596a506b"
WEIGHTS = b"W" * 2_500_000
POP = ("await until(() => document.querySelector('[data-part=entry-workflow-sheet]"
       " [data-part=catalog-credit] dd'), 15000);")
CACHE = "document.querySelector('[data-part=entry-setup-cache]')"


# DeepSpot-M installed, its cache holding a stand-in of its weights as the Hub keeps them,
# recorded by Haskap. Returns: its cache folder.
def _installed(monkeypatch, tmp_path):
    from harness import paths

    real = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**real(e), "installed": True}
                        if e.id == "scientific-skills" else real(e))
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "scientific-skills")
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "toolchains")
    # (Only what Hugging Face lists for the pinned revision is kept.)
    monkeypatch.setattr(entry_cache, "listed", lambda e: {
        f"model:ratschlab/DeepSpotM@{REV}/model.safetensors": _in_git(WEIGHTS, True)})
    s = entry_cache.Session(registry.get("scientific-skills"))
    s.begin()
    repo = s.files / "models--ratschlab--DeepSpotM"
    sha = hashlib.sha256(WEIGHTS).hexdigest()
    (repo / "blobs").mkdir(parents=True)
    (repo / "snapshots" / REV).mkdir(parents=True)
    (repo / "blobs" / sha).write_bytes(WEIGHTS)
    os.symlink(f"../../blobs/{sha}", repo / "snapshots" / REV / "model.safetensors")
    s.finish()
    return s.files


def _open(page):
    page.js("location.hash = '#catalog/scientific-skills'; return 1")
    page.js(POP + f" await until(() => {CACHE}, 15000); return 1")


def test_its_setup_shows_the_cache_and_clear_empties_it(journey, tmp_path, monkeypatch):
    files = _installed(monkeypatch, tmp_path)
    page = _page(journey, tmp_path)
    try:
        _open(page)
        got = page.js(f"""const g = {CACHE};
            const b = g.querySelector('[data-part=entry-cache-clear]');
            return {{head: g.querySelector('h6').textContent,
                    sum: g.querySelector('[data-part=entry-cache-summary]').textContent,
                    button: b.textContent, state: b.dataset.state, disabled: b.disabled,
                    label: b.getAttribute('aria-label'),
                    start: [...document.querySelectorAll('[data-part=entry-setup] button')]
                      .filter(x => /^(Start|Run)/.test(x.textContent)).length}}""")
        assert got["head"] == "Kept between runs", got
        assert got["sum"] == ("DeepSpot-M's weights: 3 MB, each file checked against the sha256 "
                              "Haskap recorded before every run."), got
        assert (got["button"], got["state"], got["disabled"]) == ("Clear 3 MB", "full", False), got
        assert got["label"] == "Clear DeepSpot-M's weights (3 MB)" and got["start"] == 0, got
        # The first press asks once more; nothing is cleared yet.
        got = page.js(f"""const g = {CACHE};
            g.querySelector('[data-part=entry-cache-clear]').click();
            return {{button: g.querySelector('[data-part=entry-cache-clear]').textContent,
                    msg: g.querySelector('[data-part=entry-cache-msg]').textContent}}""")
        assert got == {"button": "Clear 3 MB?",
                       "msg": "Its next run downloads DeepSpot-M's weights again."}, got
        assert any(files.rglob("model.safetensors"))
        got = page.js(f"""{CACHE}.querySelector('[data-part=entry-cache-clear]').click();
            await until(() => {{ const b = {CACHE} && {CACHE}.querySelector('[data-part=entry-cache-clear]');
                                 return b && b.dataset.state === 'empty'; }}, 15000);
            const g = {CACHE}, b = g.querySelector('[data-part=entry-cache-clear]');
            return {{button: b.textContent, disabled: b.disabled,
                    sum: g.querySelector('[data-part=entry-cache-summary]').textContent}}""")
        assert got == {"button": "Empty", "disabled": True,
                       "sum": "DeepSpot-M's weights: none yet. Its next run downloads them once, "
                              "and Haskap keeps them here for later runs."}, got
        assert list(files.iterdir()) == []
        assert not page.errors, page.errors
    finally:
        page.close()


# Its other skills' Hugging Face downloads, kept too (keep_other_downloads): said after its
# checked weights in the same line, as kept as downloaded (never checked), and cleared with them.
def test_its_other_downloads_are_said_beside_its_checked_weights_and_cleared_with_them(
        journey, tmp_path, monkeypatch):
    files = _installed(monkeypatch, tmp_path)
    hub = files.parent / entry_cache.HUBS / "one"
    repo = hub / "models--stand--other"
    body = b"O" * (2 * 1024 * 1024)
    sha = hashlib.sha256(body).hexdigest()
    (repo / "blobs").mkdir(parents=True)
    (repo / "snapshots" / ("2" * 40)).mkdir(parents=True)
    (repo / "blobs" / sha).write_bytes(body)
    os.symlink(f"../../blobs/{sha}", repo / "snapshots" / ("2" * 40) / "weights.bin")
    page = _page(journey, tmp_path)
    try:
        _open(page)
        got = page.js(f"""const g = {CACHE};
            const b = g.querySelector('[data-part=entry-cache-clear]');
            return {{sum: g.querySelector('[data-part=entry-cache-summary]').textContent,
                    button: b.textContent}}""")
        assert got["sum"] == ("DeepSpot-M's weights: 3 MB, each file checked against the sha256 "
                              "Haskap recorded before every run. Its other Hugging Face "
                              "downloads: 2 MB, kept as downloaded."), got
        assert got["button"] == "Clear 5 MB", got
        page.js(f"""{CACHE}.querySelector('[data-part=entry-cache-clear]').click();
            {CACHE}.querySelector('[data-part=entry-cache-clear]').click();
            await until(() => {{ const b = {CACHE} && {CACHE}.querySelector('[data-part=entry-cache-clear]');
                                 return b && b.dataset.state === 'empty'; }}, 15000); return 1""")
        assert not hub.exists() and list(files.iterdir()) == []
        assert not page.errors, page.errors
    finally:
        page.close()


def test_while_a_run_holds_it_the_button_says_so_and_clears_nothing(journey, tmp_path,
                                                                    monkeypatch):
    files = _installed(monkeypatch, tmp_path)
    held = entry_cache.Session(registry.get("scientific-skills"))
    held.begin()
    page = _page(journey, tmp_path)
    try:
        _open(page)
        got = page.js(f"""const b = {CACHE}.querySelector('[data-part=entry-cache-clear]');
            return {{button: b.textContent, state: b.dataset.state, disabled: b.disabled}}""")
        assert got == {"button": "In use by a run", "state": "in-use", "disabled": True}, got
        assert any(files.rglob("model.safetensors"))
        assert not page.errors, page.errors
    finally:
        page.close()
        held.finish()
