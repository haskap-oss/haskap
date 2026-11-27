# tests/ui/test_entry_size_ui.py
# Purpose: Checks in a real Chrome an installed entry's size on its page's Setup
#   (page/entry_setup.js entrySizeLine): its own size in one line, and for an entry with GPU
#   environments (AIDE's cu128 PyTorch layer, install.environments gpu: nvidia) its NVIDIA GPU
#   layer's size beside it (harness.entries.sizes estimate gpu_words), saying whether this
#   computer gets that layer (gpu_here); an entry without one shows its own size alone. The
#   sizes are stand-ins; nothing is installed or downloaded.
# Used by: pytest (scripts/run_tests.py collects it). A browser test: run this file alone.

from __future__ import annotations

import pytest

from harness.entries import accounts, install_queue, setup
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_entry_run_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

POP = ("await until(() => document.querySelector('[data-part=entry-workflow-sheet]"
       " [data-part=catalog-credit] dd'), 15000);")
SIZE = "document.querySelector('[data-part=entry-setup-size]')"


# Entry ``entry_id`` installed, its size ``size`` (an estimate's fields).
def _installed(monkeypatch, tmp_path, entry_id, size):
    from harness import paths

    real = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**real(e), "installed": True,
                                                              "size": size}
                        if e.id == entry_id else real(e))
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == entry_id)
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")


def _size(page, entry_id):
    page.js(f"location.hash = '#catalog/{entry_id}'; return 1")
    page.js(POP + f" await until(() => {SIZE}, 15000); return 1")
    return page.js(f"""const p = {SIZE}, g = p.querySelector('[data-part=entry-setup-gpu-size]');
        return {{line: p.textContent,
                own: p.querySelector('[data-part=entry-setup-own-size]').textContent,
                gpu: g ? g.textContent : null, here: g ? g.dataset.here : null,
                inSetup: !!p.closest('[data-part=entry-setup]')}}""")


@pytest.mark.parametrize("here", [False, True])
def test_its_gpu_layer_size_is_beside_its_own(journey, tmp_path, monkeypatch, here):
    _installed(monkeypatch, tmp_path, "aide", {
        "bytes": 2_100_000_000, "words": "about 2.1 GB", "known": True, "basis": "measured",
        "frees": "about 2.1 GB", "gpu_bytes": 6_600_000_000, "gpu_words": "about 6.6 GB",
        "gpu_here": here})
    page = _page(journey, tmp_path)
    try:
        got = _size(page, "aide")
        assert got["inSetup"] and got["own"] == "Its size: about 2.1 GB", got
        if here:
            assert got["gpu"] == (" · its NVIDIA GPU layer: about 6.6 GB more, installed here "
                                  "for this computer’s NVIDIA GPU"), got
            assert got["here"] == "yes", got
        else:
            assert got["gpu"] == (" · its NVIDIA GPU layer: about 6.6 GB, not installed here: "
                                  "it is only for a computer with an NVIDIA GPU"), got
            assert got["here"] == "no", got
        assert not page.errors, page.errors
    finally:
        page.close()


def test_an_entry_without_a_gpu_layer_shows_its_own_size_alone(journey, tmp_path, monkeypatch):
    _installed(monkeypatch, tmp_path, "aide", {
        "bytes": 2_100_000_000, "words": "about 2.1 GB", "known": True, "basis": "measured",
        "frees": "about 2.1 GB"})
    page = _page(journey, tmp_path)
    try:
        got = _size(page, "aide")
        assert got["line"] == "Its size: about 2.1 GB" and got["gpu"] is None, got
        assert not page.errors, page.errors
    finally:
        page.close()
