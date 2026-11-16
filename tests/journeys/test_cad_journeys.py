# tests/journeys/test_cad_journeys.py
# Purpose: The CAD and Task Planner journeys through the real UI in Chrome: a plan of the person's own agents dispatched through the actual routing (J7), a Design a CAD part from ordinary chat through the CAD Builder, Haskap's fresh CAD check and the CAD Reviewer to approval (J8), a revision asked in the same conversation (J9), a misleading builder report caught by the CAD check (J11) and no evidence of an earlier candidate shown as current (J12).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real: the UI server, the conversation, the Proposed plan, Start, the sandboxed `harness run`
# and `harness resume --revision` children, the loop engine, the CAD kernel (build123d) behind the
# CAD tools, Haskap's CAD check and the reviewer's 3D tool (headless Chrome and three-cad-viewer),
# the run page's Model view. Stand-ins (labelled): every model reply is scripted
# (tests/support/cad_standin.py on the stand-ins of tests/support/standin.py): the CAD Builder's
# script writes real parametric source and calls the real CAD tools; the CAD Reviewer's script
# calls the real 3D tool, which is not visual reasoning. GitHub is the local stand-in; nothing is
# published. The CAD tools are the ones ./setup.sh installed into an isolated
# toolchains folder (tests/support/cad_world.py; HASKAP_CAD_TESTS=required makes their absence a
# failure). HASKAP_TEST_SHOTS names a directory for screenshots (cad-journeys/*-standin.png).

from __future__ import annotations

import os

import pytest

from harness.runtime import confine, sandbox
from tests.support import cad_world, signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
SHOTS = shots_folder("cad-journeys")
SONNET = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
TERRA = {"route": "openai", "model": "openai/gpt-5.6-terra"}
# The person's own builder runs on a model no built-in agent of the stand-in setup uses.
OPUS = {"route": "anthropic", "model": "anthropic/claude-opus-5"}
pytestmark = [pytest.mark.browser, pytest.mark.slow,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
ASK = ("Design an enclosure for a small sensor: a box with a lid, and a pin that goes through an "
       "opening in the lid.")
ANSWER = ("The base is 60 x 40 x 30 mm, the lid 3 mm thick with a 6 mm opening, and 0.2 mm radial "
          "clearance around the pin.")


# Starts the real UI on the stand-ins with the CAD scenario (the journey fixture of
# tests/conftest.py, with scenario "cad"), the CAD tools found when cad is True; saves the CAD
# agents' models (the Builder on Anthropic, the Reviewer on OpenAI: other families).
# Returns: start_ui's dict plus "tmp".
def _start(tmp_path, monkeypatch, *, cad: bool) -> dict:
    from harness.github import client as gh_client
    from harness.runtime import agent_profiles as ap
    from tests.support import standin

    if cad:
        root = cad_world.runtime_root()
        if root is None:
            if cad_world.REQUIRED:
                pytest.fail(f"HASKAP_CAD_TESTS={cad_world.REQUIRED}: the CAD tools are not installed")
            pytest.skip("the CAD tools are not installed (./setup.sh)")
        monkeypatch.setenv("HASKAP_TOOLCHAINS", str(root))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
                 "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
                 "HASKAP_PROVIDER_ENDPOINTS", "HASKAP_SCRIPTED_TOKENS"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    switches = standin.switches_dir("cad", tmp_path.name)
    ui = {**standin.start_ui(tmp_path, switches, scenario="cad"), "tmp": tmp_path}
    from harness.workflow import agents

    rts = agents.static_routes()
    ap.save("cad-builder", SONNET, [], rts=rts)
    ap.save("cad-reviewer", TERRA, [], rts=rts)
    return ui


# Stops what _start started (as the journey fixture's teardown does).
def _stop(ui: dict) -> None:
    import shutil

    from tests.support import standin

    ui["httpd"].shutdown()
    ui["httpd"].server_close()
    standin.stop_runs(ui)
    standin.stop_signin(ui)
    for child in list(ui["state"].started.values()):
        try:
            child.process.wait(timeout=60)
        except Exception:  # noqa: BLE001 - kill what will not end
            child.process.kill()
            child.process.wait(timeout=10)
    shutil.rmtree(ui["switches"], ignore_errors=True)


@pytest.fixture
def plain_ui(tmp_path, monkeypatch):
    ui = _start(tmp_path, monkeypatch, cad=False)
    yield ui
    _stop(ui)


# Takes a desktop (1440) and a phone (390) screenshot named name when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    for w, h, tag in ((1440, 900, "desktop"), (390, 844, "phone")):
        page.size(w, h)
        page.js("await new Promise(r => setTimeout(r, 400)); return 1")
        page.shot(SHOTS / f"{name}-{tag}-standin.png")
    page.size(1440, 900)


# The CAD Builder and CAD Reviewer are listed with the built-in agents (Building and Review), not
# in My agents; Duplicate copies one into My agents with the same tools, and the built-in stays.
def test_the_cad_agents_are_built_in_and_duplicable_into_my_agents(plain_ui, tmp_path):
    from harness.catalog import custom
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, plain_ui, "/#agent-profiles")
        page.js("await until(() => document.getElementById('agents-tab-builtin'), 60000);"
                " document.getElementById('agents-tab-builtin').click(); return 1")
        where = page.js("""await until(() => [...document.querySelectorAll('#agent-profiles .ar-name')].some(x => x.innerText === 'CAD Builder'), 30000);
            const at = name => { const r = [...document.querySelectorAll('#agent-profiles .ar-name')].find(x => x.innerText === name);
              const g = r && r.closest('[data-part=profile-group]'); return g ? (g.querySelector('h2, h3') || {}).innerText : ''; };
            return {builder: at('CAD Builder'), reviewer: at('CAD Reviewer'),
                    mine: [...document.querySelectorAll('#my-agents .ar-name')].map(x => x.innerText)}""")
        page.js("[...document.querySelectorAll('#agent-profiles .ar-name')].find(x => x.innerText === 'CAD Builder')"
                ".scrollIntoView({block: 'center'}); return 1")
        _shot(page, "agents-builtin-cad")
        page.js("location.hash = '#agent-profiles/cad-reviewer';"
                " (await until(() => document.getElementById('aprof-duplicate-cad-reviewer'), 30000)).click();"
                " await until(() => /^#agent-profiles\\/ca-[0-9a-f]+$/.test(location.hash), 30000); return 1")
        copy = page.js("return location.hash.split('/')[1]")
        lead = page.js("return (await until(() => [...document.querySelectorAll('#thread *')].find("
                       "x => x.children.length === 0 && /made from/.test(x.innerText)), 30000)).innerText")
        _shot(page, "agents-cad-reviewer-copy")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert (where["builder"].lower(), where["reviewer"].lower()) == ("building", "review"), where
    assert "CAD Builder" not in where["mine"]
    a = custom.get(copy)
    assert a is not None and a.name == "CAD Reviewer copy"
    assert set(a.capabilities) == {"read_files", "see_images", "cad_view"}, a.capabilities
    assert custom.builtin_agent("cad-reviewer").name == "CAD Reviewer"
    assert "made from CAD Reviewer" in lead, lead

