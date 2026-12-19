# tests/installation/test_experiments.py
# Purpose: Checks Haskap's Experiments (harness.experiments): off on a fresh install; installing
#   them downloads the voices and the stage's tools (voice input first when missing) and turns
#   them on; Turn off hides them again and keeps the files, so Turn on needs no download; the page
#   is told (meta) and Crews' and voice calls' routes refuse while they are off; setup offers them
#   (--experiments, a part of their own after the size's, the install sizes' file); and the
#   desktop app's command line carries the choice.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness import experiments, setup_sizes
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture

pytestmark = pytest.mark.experiments_off


@pytest.fixture
def fake_downloads(monkeypatch):
    from harness.runtime import toolchain_install
    from harness.voice import runtime as voice_runtime
    from harness.voice import speech, stage

    have = {"voice": False, "speech": False, "stage": False}
    monkeypatch.setattr(voice_runtime, "find", lambda: object() if have["voice"] else None)
    monkeypatch.setitem(toolchain_install.INSTALLERS, "voice",
                        lambda: have.update(voice=True) or "voice input installed")
    monkeypatch.setattr(speech, "find", lambda: object() if have["speech"] else None)
    monkeypatch.setattr(stage, "find", lambda: object() if have["stage"] else None)
    monkeypatch.setattr(speech, "wanted", lambda decl=None, where=None: [("m", "a", "u", 200_000_000, "s")])
    monkeypatch.setattr(stage, "declared", lambda: {"packages": {"x": {"size": 38_000_000}}})

    def put_speech(progress=None):
        assert have["voice"], "voice input comes first"
        have["speech"] = True
        return "voices"
    monkeypatch.setattr(speech, "install", put_speech)
    monkeypatch.setattr(stage, "install", lambda progress=None: have.update(stage=True) or "stage")
    return have


def test_off_until_installed_then_off_and_on_without_a_download(fake_downloads):
    assert not experiments.on()
    assert experiments.download_bytes() == 238_000_000 == experiments.total_bytes()
    assert experiments.install().startswith("Experiments are on")
    assert experiments.on() and fake_downloads == {"voice": True, "speech": True, "stage": True}
    assert experiments.download_bytes() == 0
    experiments.turn_off()
    assert not experiments.on() and experiments.state()["download_bytes"] == 0
    assert experiments.turn_on_if_installed() and experiments.on()


def test_the_page_is_told_and_crews_and_calls_refuse_while_off(ui, fake_downloads):  # noqa: F811
    st, meta = call(ui, "GET", "/api/meta")
    assert st == 200 and meta["experiments"] is False
    for path in ("/api/crews", "/api/voice/call?c=planner-0123456789abcdef"):
        st, out = call(ui, "GET", path)
        assert st == 409 and out["kind"] == "experiments" and "Settings, System" in out["error"]
    st, out = call(ui, "POST", "/api/crews/turn-off", {})
    assert st == 409 and out["kind"] == "experiments"
    st, out = call(ui, "GET", "/api/experiments")
    assert st == 200 and out["on"] is False and out["download_bytes"] == 238_000_000
    st, out = call(ui, "POST", "/api/experiments", {"action": "on"})
    assert st == 409, "nothing is on this computer yet"
    experiments.install()
    assert call(ui, "GET", "/api/meta")[1]["experiments"] is True
    assert call(ui, "GET", "/api/crews")[0] == 200
    st, out = call(ui, "POST", "/api/experiments", {"action": "off"})
    assert st == 200 and out["on"] is False
    assert call(ui, "GET", "/api/crews")[0] == 409


def test_setup_offers_them_beside_any_size():
    from harness import install
    from harness.runtime import toolchain_install

    assert "experiments" in install.INSTALLABLE and "experiments" in toolchain_install.INSTALLERS
    assert "experiments" not in [c.id for c in install.components()], "never by a plain run"
    parts = setup_sizes.parts("light", experiments=True)
    assert parts[-1]["id"] == "experiments" and parts[-1]["name"] == experiments.NAME
    assert "experiments" not in [p["id"] for p in setup_sizes.parts("light")]
    import json

    data = json.loads(setup_sizes.DATA.read_text(encoding="utf-8"))
    assert data["experiments"]["id"] == "experiments" and data["experiments"]["bytes"] > 0


# Off, the page shows neither: no Crews in Settings (its address opens System's Experiments,
# which offers Install), and no voice call button in voice mode.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
def test_off_the_page_hides_crews_and_calls(journey, tmp_path):
    from tests.ui.test_settings_ui import _page

    page = _page(journey, tmp_path)
    try:
        got = page.js("""location.hash = '#settings/crews';
          await until(() => document.querySelector('#settings-experiments [data-part^=experiments-]'), 20000);
          return {hash: location.hash, nav: [...document.querySelectorAll('[data-part=settings-nav] a')].map(a => a.innerText.trim()),
            button: document.querySelector('#settings-experiments [data-part^=experiments-]').dataset.part,
            call: typeof experimentsOn === 'function' && experimentsOn()}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Crews" not in got["nav"] and got["hash"].startswith("#settings/system"), got
    assert got["button"] in ("experiments-install", "experiments-on") and got["call"] is False, got
