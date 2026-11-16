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

import json
import os
import subprocess
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import cad_world, earlier_planner, signin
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
def cad_ui(tmp_path, monkeypatch):
    ui = _start(tmp_path, monkeypatch, cad=True)
    yield ui
    _stop(ui)


@pytest.fixture
def plain_ui(tmp_path, monkeypatch):
    ui = _start(tmp_path, monkeypatch, cad=False)
    yield ui
    _stop(ui)


# Opens the UI signed in, connects the stand-in GitHub and chooses its repository.
# Returns: the Page.
def _open(ui, tmp_path):
    from tests.journeys.test_ui_journey import CONNECT_GITHUB, _repo_row
    from tests.support.browser import Page
    from tests.support.github_world import FULL, TOKEN

    page = Page(tmp_path / "chrome", width=1440, height=900)
    signin.open_signed_in(page, ui)
    page.js(CONNECT_GITHUB)
    page.js(f"const i = document.querySelector('input[type=password]'); i.value = '{TOKEN}';"
            " document.querySelector('[role=dialog] [data-part=github-connect]').click();"
            f" (await until(() => document.querySelector({_repo_row(FULL)!r}))).click();"
            " (await until(() => document.querySelector('[data-part=github-access] [data-part=access-continue]'), 60000)).click();"
            " return 1")
    return page


# Sends text to the earlier Task Planner, on purpose through its own routes (the conversation box
# now sends to the Task Planner of the catalog): a new conversation, or the next message in the
# open one once its turn has ended; then waits until `ready` (a JS expression) holds.
# A step's question on a run is answered in the conversation box, which still sends that answer
# to the run.
def _say(page, text: str, ready: str, timeout: int = 120) -> None:
    page.js("const s0 = view.kind === 'session' ? sessionData.get(view.id) : null;"
            " if (s0 && typeof stepQuestion === 'function' && stepQuestion(s0)) {"
            "   await until(() => { const s = document.getElementById('send');"
            "     return s && s.dataset.mode === 'send' && !s.disabled; }, 60000);"
            f"   const i = document.getElementById('input'); i.value = {json.dumps(text)};"
            "   i.dispatchEvent(new Event('input', {bubbles: true}));"
            "   document.getElementById('send').click(); }"
            " else if (view.kind === 'session') {"
            f" {earlier_planner.IDLE} {earlier_planner.say_js(text)} }}"
            f" else {{ {earlier_planner.start_js(text)} }}"
            f" await until(() => {ready}, {timeout * 1000}); return 1", timeout=timeout + 30)


# Asks the earlier Task Planner for changes to the open conversation's result waiting for
# approval, through its own revision route (page/plan.js sendRevision, as its conversation box
# once sent it); then waits until `ready` holds.
def _revise(page, text: str, ready: str, timeout: int = 120) -> None:
    page.js("const t = reviseTarget(sessionData.get(view.id));"
            f" const x = await sendRevision(t, {json.dumps(text)}, requestId());"
            " if (!x.ok) throw new Error(JSON.stringify(x));"
            f" await until(() => {ready}, {timeout * 1000}); return 1", timeout=timeout + 30)


# Presses Start on the Proposed plan card and waits for the run page.
# Returns: the run id.
def _start_run(page, requests: int = 0) -> str:
    # The stand-in routes are API routes: the run's spending limit is set, as a person does.
    page.js("await until(() => document.getElementById('plan-start'), 90000);"
            " await new Promise(r => setTimeout(r, 1500));"
            " const i = document.getElementById('wf-allowance');"
            " if (i) { i.value = '5'; i.dispatchEvent(new Event('input')); i.dispatchEvent(new Event('change')); }"
            " return 1", timeout=120)
    if requests:
        # A larger request limit for the task, as a person sets it ("change…"): enough for the
        # revision after it too.
        page.js("document.querySelector('#plan-request-limit [data-part=request-limit-change]').click();"
                " const n = await until(() => document.getElementById('plan-request-limit-n'));"
                f" n.value = '{requests}'; n.dispatchEvent(new Event('input')); return 1")
    said = page.js("try { await until(() => document.getElementById('plan-start') && !document.getElementById('plan-start').disabled, 90000); }"
                   " catch (e) { return 'Start waits: ' + ((document.getElementById('plan-card') || {}).innerText || ''); }"
                   " document.getElementById('plan-start').click();"
                   " try { await until(() => location.hash.startsWith('#run/'), 60000); }"
                   " catch (e) { return document.getElementById('plan-card').innerText; } return ''", timeout=200)
    assert said == "", said
    return page.js("return location.hash.split('/')[1]")


# Waits until run run_id's summary on its page is one of states. Returns the state.
def _ended(page, states=("awaiting_approval", "failed", "report_ready", "blocked"), wait=900) -> str:
    sel = ", ".join(f"[data-part=run-summary][data-state={s}]" for s in states)
    page.js(f"await until(() => document.querySelector({sel!r}), {wait * 1000}); return 1",
            timeout=wait + 60)
    return page.js("return document.querySelector('[data-part=run-summary]').dataset.state")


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


# Returns: The CAD check records of run_dir, by commit (harness.cad.check validation.json).
def _cad_records(run_dir: Path) -> dict[str, dict]:
    out = {}
    for f in sorted((run_dir / "cad").glob("*/validation.json")):
        rec = json.loads(f.read_text())
        out[rec["candidate"]["commit"]] = rec
    return out


# Returns: The audit records of run_dir.
def _audit(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# Returns: The loop state's step outputs of run_dir (artifacts.steps), latest version.
def _steps_state(run_dir: Path) -> dict:
    from harness.loop import state

    return (state.latest(run_dir) or {}).get("artifacts", {}).get("steps", {})


# Returns: A git repository under tmp (the runs' working copies) that holds commit.
def _repo_with(tmp: Path, commit: str) -> Path:
    for g in sorted(tmp.rglob("HEAD")):
        d = g.parent
        if (d / "objects").is_dir() and subprocess.run(
                ["git", "--git-dir", str(d), "cat-file", "-e", commit + "^{commit}"],
                capture_output=True, check=False).returncode == 0:
            return d
    raise AssertionError(f"no repository under {tmp} holds {commit}")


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

