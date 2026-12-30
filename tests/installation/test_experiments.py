# tests/installation/test_experiments.py
# Purpose: Checks Haskap's Experiments (harness.experiments): off on a fresh install; turning them
#   on is at once and downloads nothing (what voice calls need is asked for at the first call:
#   tests/voice/test_voice_first_call.py), in Settings, with setup's --experiments and in the
#   desktop app's first start; Turn off hides them again; the page is told (meta) and the routes of
#   Crews, voice calls and custom entries refuse while they are off; and the install sizes' file
#   says what the first call downloads, in no size's own figures.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness import experiments, setup_sizes
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture

pytestmark = pytest.mark.experiments_off


# The voices and the stage's tools not on this computer, and every way of downloading them failing
# the test.
@pytest.fixture
def no_downloads(monkeypatch):
    from harness.runtime import toolchain_install
    from harness.voice import choices, install, speech, stage

    def never(*_a, **_k):
        raise AssertionError("turning the Experiments on downloads nothing")

    monkeypatch.setattr(speech, "find", lambda: None)
    monkeypatch.setattr(stage, "find", lambda: None)
    for mod, name in ((speech, "install"), (speech, "start_install"), (stage, "install"),
                      (stage, "start_install"), (choices, "start_download"), (install, "fetch")):
        monkeypatch.setattr(mod, name, never)
    monkeypatch.setitem(toolchain_install.INSTALLERS, "voice", never)


def test_off_until_turned_on_at_once_with_no_download(no_downloads):
    from harness import install

    assert not experiments.on()
    assert experiments.call_bytes() > 200_000_000
    assert experiments.turn_on().startswith("Experiments are on")
    assert experiments.on()
    experiments.turn_off()
    assert not experiments.on()
    # (As ./setup.sh --experiments does.)
    ok, line = install.install_component("experiments")
    assert ok and line.startswith("Experiments are on") and experiments.on()


def test_the_page_is_told_and_all_three_refuse_while_off(ui, no_downloads):  # noqa: F811
    st, meta = call(ui, "GET", "/api/meta")
    assert st == 200 and meta["experiments"] is False
    for path in ("/api/crews", "/api/voice/call?c=planner-0123456789abcdef", "/api/custom-entries"):
        st, out = call(ui, "GET", path)
        assert st == 409 and out["kind"] == "experiments" and "Settings, System" in out["error"]
    for path in ("/api/crews/turn-off", "/api/custom-entries/open"):
        st, out = call(ui, "POST", path, {})
        assert st == 409 and out["kind"] == "experiments", path
    st, out = call(ui, "GET", "/api/experiments")
    assert st == 200 and out["on"] is False and "job" not in out
    st, out = call(ui, "POST", "/api/experiments", {"action": "install"})
    assert st == 400 and not experiments.on()
    st, out = call(ui, "POST", "/api/experiments", {"action": "on"})
    assert st == 200 and out["on"] is True
    assert call(ui, "GET", "/api/meta")[1]["experiments"] is True
    assert call(ui, "GET", "/api/crews")[0] == call(ui, "GET", "/api/custom-entries")[0] == 200
    st, out = call(ui, "POST", "/api/experiments", {"action": "off"})
    assert st == 200 and out["on"] is False
    assert call(ui, "GET", "/api/crews")[0] == call(ui, "GET", "/api/custom-entries")[0] == 409


# Haskap drives every run live (harness.haskap_agents.driving), whether they are on or off.
def test_driving_a_run_is_no_experiment():
    from harness.haskap_agents import driving, helper

    assert not experiments.on() and "driven live" in driving.guide()
    assert not helper._experiment_section({"path": "docs/guides/workflows.md",
                                           "anchor": "haskap-drives-the-run"})
    assert "driv" not in experiments.NAME + experiments.FEATURE


def test_setup_offers_them_beside_any_size():
    from harness import install
    from harness.runtime import toolchain_install

    assert "experiments" in install.INSTALLABLE and "experiments" in toolchain_install.INSTALLERS
    assert "experiments" not in [c.id for c in install.components()], "never by a plain run"
    assert "experiments" not in [p["id"] for p in setup_sizes.parts("light")]
    import json

    data = json.loads(setup_sizes.DATA.read_text(encoding="utf-8"))
    assert data["experiments"]["id"] == "experiments" and data["experiments"]["call_bytes"] > 0
    assert "bytes" not in data["experiments"], "they add nothing to a size"


# Off, the page shows none of the three: no Crews in Settings (its address opens System's Experiments,
# which offers Turn on and names all three), no voice call button in voice mode, and no Custom tab or
# New entry in the Catalog, whose address shows the Catalog's own first shelf.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
def test_off_the_page_hides_all_three(journey, tmp_path):
    from tests.ui.test_settings_ui import _page

    page = _page(journey, tmp_path)
    try:
        got = page.js("""location.hash = '#settings/crews';
          await until(() => document.querySelector('#settings-experiments [data-part^=experiments-]'), 20000);
          return {hash: location.hash, nav: [...document.querySelectorAll('[data-part=settings-nav] a')].map(a => a.innerText.trim()),
            button: document.querySelector('#settings-experiments [data-part^=experiments-]').dataset.part,
            card: document.querySelector('#settings-experiments').innerText,
            call: typeof experimentsOn === 'function' && experimentsOn()}""")
        shelf = page.js("""location.hash = '#catalog/custom';
          await until(() => document.querySelector('[data-part=catalog-tabs] [role=tab]'), 20000);
          return {tabs: [...document.querySelectorAll('[data-part=catalog-tabs] [role=tab]')].map(b => b.dataset.tab),
            make: !!document.querySelector('[data-part=ce-new]')}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Crews" not in got["nav"] and got["hash"].startswith("#settings/system"), got
    assert got["button"] == "experiments-on" and got["call"] is False, got
    assert all(name in got["card"] for name in ("Crews", "Voice calls", "Custom entries")), got["card"]
    assert not shelf["make"] and shelf["tabs"] and "custom" not in shelf["tabs"], shelf
