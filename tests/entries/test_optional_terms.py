# tests/entries/test_optional_terms.py
# Purpose: Checks the optional downloads an entry's Setup offers (harness.entries.optional_terms,
#   harness.entries.setup, harness.ui.entry_setup_routes): every first-use set that waits for the
#   person's yes (its own terms, or its size) is listed with what it adds, its size, its terms
#   and its answer (godogen's godogen_assets with its having no licence, Qwen-Image under the
#   Qwen Research License, its large weights; Paper2All's marker models under their CC BY-NC-SA
#   terms), the small ones not; Turn on and Turn off through the route its page uses, only for
#   the text the Setup showed; the answer kept with who gave it, where and when.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os

import pytest

from harness.entries import install, optional_terms, registry, setup


class _Handler:
    state = None

    def __init__(self):
        self.out = None

    def _json(self, status, doc):
        self.out = (status, doc)


@pytest.fixture
def installed(tmp_path, monkeypatch):
    from harness import paths

    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(setup, "_installed", lambda entry: True)
    monkeypatch.setattr(install, "optional_ready", lambda entry, name: None)


def test_godogens_setup_offers_its_downloads_that_wait_for_a_yes(installed):
    s = setup.setup_of(registry.load_one("godogen"))
    shown = {o["set"]: o for o in s["optional"]}
    assert set(shown) == {"godogen-assets", "qwen-image", "qwen-tts-design", "qwen-tts-base",
                          "make-it-animatable", "trellis2", "dinov3", "llama-3-8b-instruct",
                          "kimodo-soma-rp", "stable-audio-3-small-sfx"}
    ga = shown["godogen-assets"]
    assert ga["terms"].startswith("no licence") and ga["answer"] == "" and not ga["here"]
    assert shown["qwen-image"]["gpu"] == "nvidia" and "Qwen Research" in shown["qwen-image"]["terms"]
    assert shown["make-it-animatable"]["bytes"] > 2_000_000_000
    p2a = {o["set"]: o for o in setup.setup_of(registry.load_one("paper2all"))["optional"]}
    assert p2a["marker"]["terms"] and "paper2video" in p2a


def test_turn_on_and_off_through_its_route_for_the_text_shown(installed):
    from harness.ui import entry_setup_routes as r

    h = _Handler()
    assert r.get(h, "/api/entries/godogen/setup", {}) and h.out[0] == 200
    ga = next(o for o in h.out[1]["setup"]["optional"] if o["set"] == "godogen-assets")
    assert r.post(h, "/api/entries/godogen/optional/godogen-assets", {"on": True,
                                                                      "sha256": "0" * 64})
    assert h.out[0] == 400 and "reopen its Setup" in h.out[1]["error"]
    assert r.post(h, "/api/entries/godogen/optional/blender", {"on": True, "sha256": "0" * 64})
    assert h.out[0] == 400
    assert r.post(h, "/api/entries/godogen/optional/godogen-assets", {"on": True,
                                                                      "sha256": ga["sha256"]})
    assert h.out[0] == 200
    got = next(o for o in h.out[1]["optional"] if o["set"] == "godogen-assets")
    assert got["answer"] == "on" and got["where"] == "setup" and got["by"] and got["at"]
    e = registry.load_one("godogen")
    assert optional_terms.answer(e, "godogen-assets") == "on"
    assert r.post(h, "/api/entries/godogen/optional/godogen-assets", {"on": False,
                                                                      "sha256": ga["sha256"]})
    assert optional_terms.answer(e, "godogen-assets") == "off"
    path = optional_terms.record_path("godogen", "godogen-assets")
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert path.stat().st_mode & 0o777 == 0o600
