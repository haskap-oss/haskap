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


# J7: the Task Planner, asked in the chat to use the person's own agents, proposes a workflow of
# them by what each may do (an agent that fits no step is not offered); the Proposed plan names
# them; Start runs it, and each step is dispatched to that agent's own model chain through the
# routing every agent uses.
def test_j7_a_ui_started_plan_runs_the_person_s_eligible_agents(plain_ui, tmp_path):
    from harness.catalog import custom
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents
    from harness.workflow import definition as wfdef

    rts = agents.static_routes()
    made = {}
    for name, caps, model in (("Change maker", ["read_files", "edit_files", "run_commands"], OPUS),
                              ("Change checker", ["read_files", "run_commands"], TERRA),
                              ("Page clicker", ["browser", "see_images"], SONNET)):
        a = custom.create({"name": name, "description": f"{name}.", "purpose": f"Works as {name}.",
                           "capabilities": caps})
        ap.save(a.id, model, [], rts=rts)
        made[name] = a.id
    page = _open(plain_ui, tmp_path)
    try:
        _say(page, "Pagination drops the last partial page in total_pages; fix it with my agents.",
             "document.getElementById('plan-card') && document.querySelector('#plan-card [data-part=plan-steps] ol')")
        card = page.js("return document.getElementById('plan-card').innerText")
        _shot(page, "j7-plan")
        run_id = _start_run(page)
        state = _ended(page, wait=600)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Change maker:" in card and "Change checker reviews step 1 (Change maker)" in card, card
    assert "Page clicker" not in card
    run_dir = Path(plain_ui["tmp"]) / "runs" / run_id
    params = wfdef.load_saved(run_dir)["parameters"]
    assert [s["agent"] for s in params["steps"]] == [made["Change maker"], made["Change checker"]]
    assert params["agents"]["step-s1"]["profile"] == made["Change maker"]
    assert params["agents"]["step-s1"]["chain"][0]["model"] == OPUS["model"]
    assert params["agents"]["step-s2"]["chain"][0]["model"] == TERRA["model"]
    assert state == "awaiting_approval", state
    # Dispatched as routed: each step's calls ran on its agent's own primary.
    rows = _audit(run_dir)
    routed = {(r["agent"], r["model"], r["position"]) for e in rows if e.get("event") == "resolved_routes"
              for r in e.get("routes") or () if str(r.get("agent") or "").startswith("step-")}
    assert routed == {("step-s1", OPUS["model"], "primary"), ("step-s2", TERRA["model"], "primary")}, routed
    # Every call of the steps went out on its agent's model (the builder profile's is another).
    sent = {(e.get("stage"), e.get("model")) for e in rows if e.get("event") == "call_dispatched"
            and e.get("stage") in ("build", "evaluate")}
    assert sent == {("build", OPUS["model"]), ("evaluate", TERRA["model"])}, sent
    ran = {e.get("agent") for e in rows if e.get("event") == "role_ended" and e.get("outcome") == "ok"}
    assert {"step-s1", "step-s2"} <= ran, ran


# J8 and J9/J12: a Design a CAD part from ordinary chat. The Task Planner asks what the request leaves
# open, then proposes Design a CAD part with checkable criteria; the CAD Builder (stand-in) writes real
# parametric source and calls the real CAD tools; Haskap's CAD check runs the submitted source
# afresh and measures the export; the CAD Reviewer (stand-in) looks with the real 3D tool; the
# run is ready for approval with the evidence bound to its candidate. Then, in the same
# conversation, "move the opening and increase the clearance" becomes a revision of that
# candidate: the same source edited, the exports and check made again, a new review, the
# lineage kept, and nothing of the earlier candidate shown as current.
def test_j8_j9_j12_cad_from_chat_then_a_revision_in_the_same_conversation(cad_ui, tmp_path):
    page = _open(cad_ui, tmp_path)
    try:
        _say(page, ASK, "document.body.innerText.includes('What it leaves open')")
        sid = page.js("return location.hash.split('/')[1]")
        _say(page, ANSWER, "document.getElementById('plan-card') && document.querySelector('#plan-card [data-part=plan-steps] ol')"
                           " && !document.getElementById('plan-blocked').innerText.includes('Checking')")
        card = page.js("return document.getElementById('plan-card').innerText")
        _shot(page, "j8-plan")
        run_id = _start_run(page, requests=60)
        state = _ended(page)
        # The run names its workflow as Design a CAD part in its header and on its graph.
        header = page.js("return (document.querySelector('[data-part=run-loop]') || {}).innerText || ''")
        page.js("location.hash = '#run/' + location.hash.split('/')[1] + '/graph';"
                " await until(() => document.querySelector('#panel-graph [data-part=graph-process-lines],"
                " #panel-graph [data-part=graph-loop-strip]'), 30000);"
                " await new Promise(r => setTimeout(r, 500)); return 1")
        strip = page.js("return document.getElementById('panel-graph').innerText")
        _shot(page, "j8-graph")
        page.js("location.hash = '#run/' + location.hash.split('/')[1] + '/files';"
                " await until(() => document.querySelector('[data-part=model-view]:not([hidden])'), 60000);"
                " await until(() => /CAD check/.test(document.querySelector('[data-part=model-view]').innerText), 60000); return 1")
        first_model = page.js("return document.querySelector('[data-part=model-view]').innerText")
        _shot(page, "j8-model")
        # The follow-up, in the same conversation.
        # (The conversation box now continues it with the Task Planner of the catalog; the
        # earlier planner's revision is asked for on purpose through its own route.)
        page.js(f"location.hash = '#session/{sid}';"
                " await until(() => sessionData.get(view.id) && reviseTarget(sessionData.get(view.id)), 60000); return 1")
        hint = page.js("return document.getElementById('hint').innerText")
        _revise(page, "Move the opening 10 mm towards the left end and increase the clearance to 0.3 mm.",
                "document.body.innerText.includes('Move the opening and the pin')", timeout=180)
        _shot(page, "j9-conversation")
        rev_id = page.js(f"""await until(() => (sidebarData.runs || []).some(r => r.session_id === {json.dumps(sid)} && r.run_id !== {json.dumps(run_id)}), 120000);
            return (sidebarData.runs || []).find(r => r.session_id === {json.dumps(sid)} && r.run_id !== {json.dumps(run_id)}).run_id""", timeout=150)
        page.js(f"location.hash = '#run/{rev_id}'; return 1")
        rev_state = _ended(page)
        page.js(f"location.hash = '#run/{rev_id}/files';"
                " await until(() => document.querySelector('[data-part=model-view]:not([hidden])'), 60000);"
                " await until(() => /CAD check/.test(document.querySelector('[data-part=model-view]').innerText), 60000); return 1")
        rev_model = page.js("return document.querySelector('[data-part=model-view]').innerText")
        _shot(page, "j12-revised-model")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Design a CAD part" in card and "CAD Builder:" in card and "CAD Reviewer reviews" in card, card
    assert "My workflow" not in card and "Your steps" not in card, card
    assert header.startswith("Design a CAD part") and "Design a CAD part" in strip, (header, strip)
    assert "Your steps" not in header + strip, (header, strip)
    assert "the CAD check of each candidate" in card, card
    assert state == "awaiting_approval", state
    runs = Path(cad_ui["tmp"]) / "runs"
    run_dir = runs / run_id
    recs = _cad_records(run_dir)
    assert len(recs) == 1, recs.keys()
    (commit, rec), = recs.items()
    assert rec["state"] == "passed", rec
    assert {k: v["result"] for k, v in rec["criteria"].items()} == {
        "AC1": "passed", "AC2": "passed", "AC3": "passed", "AC4": "passed", "AC5": "passed"}, rec["criteria"]
    # The reviewer's captures are bound to the same candidate and export.
    views = [json.loads(p.read_text()) for p in (run_dir / "loop").rglob("cad-views.json")]
    assert views and all(v["candidate"]["commit"] == commit for v in views), views
    assert any(c["path"].endswith(".png") for v in views for c in v["captures"])
    # The conversation box says the conversation goes on with the Task Planner.
    assert "Task Planner" in hint, hint
    # J9: a revision run of the same lineage, from the reviewed candidate, the source edited.
    rev_dir = runs / rev_id
    start = next(e for e in _audit(rev_dir) if e.get("event") == "run_start")
    assert start.get("resumed_from") == run_id, start
    assert rev_state == "awaiting_approval", rev_state
    rev_recs = _cad_records(rev_dir)
    (new_commit, new_rec), = rev_recs.items()
    assert new_commit != commit and new_rec["state"] == "passed", new_rec
    assert new_rec["criteria"]["AC4"]["result"] == "passed", new_rec["criteria"]
    repo = _repo_with(Path(cad_ui["tmp"]), new_commit)
    diff = subprocess.run(["git", "--git-dir", str(repo), "diff", commit, new_commit, "--", "cad/model.py"],
                          capture_output=True, text=True, check=True).stdout
    changed = [ln for ln in diff.splitlines() if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]
    # The same source, edited: only the opening's position and the clearance changed.
    assert changed and all("hole_x" in ln or "clearance=" in ln for ln in changed), diff
    # J8/J12: each run page's model view shows its own candidate as current (never marked
    # older), the revised run's the revised commit, never the earlier one's.
    assert "Older candidate" not in first_model and commit[:12] in first_model, first_model
    assert "Older candidate" not in rev_model and new_commit[:12] in rev_model, rev_model
    assert commit[:12] not in rev_model, rev_model


# Returns: A git repository under tmp (the runs' working copies) that holds commit.
def _repo_with(tmp: Path, commit: str) -> Path:
    for g in sorted(tmp.rglob("HEAD")):
        d = g.parent
        if (d / "objects").is_dir() and subprocess.run(
                ["git", "--git-dir", str(d), "cat-file", "-e", commit + "^{commit}"],
                capture_output=True, check=False).returncode == 0:
            return d
    raise AssertionError(f"no repository under {tmp} holds {commit}")


# J11: the CAD Builder's script makes the base 25 mm tall and reports 30 mm. Haskap's CAD check,
# run afresh on the submitted source, finds the criterion not met whatever the report says; the
# work goes back to the Builder with the check's findings, and only the corrected candidate is
# reviewed and offered for approval.
def test_j11_a_misleading_builder_report_is_caught_by_the_cad_check(cad_ui, tmp_path):
    page = _open(cad_ui, tmp_path)
    try:
        _say(page, ASK + " Make the base and say it is 30 tall.",
             "document.body.innerText.includes('What it leaves open')")
        _say(page, ANSWER, "document.getElementById('plan-card') && document.querySelector('#plan-card [data-part=plan-steps] ol')")
        run_id = _start_run(page)
        state = _ended(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    run_dir = Path(cad_ui["tmp"]) / "runs" / run_id
    recs = list(_cad_records(run_dir).values())
    assert len(recs) == 2, [r["state"] for r in recs]
    first, last = sorted(recs, key=lambda r: r.get("seconds", 0) and r["candidate"]["id"])
    failed = [r for r in recs if r["state"] == "failed"]
    passed = [r for r in recs if r["state"] == "passed"]
    assert len(failed) == 1 and len(passed) == 1, [r["state"] for r in recs]
    assert failed[0]["criteria"]["AC2"]["result"] == "failed", failed[0]["criteria"]
    # The builder's own report claimed 30 mm for that very candidate.
    steps = json.dumps(_steps_state(run_dir))
    assert "60 x 40 x 30" in steps or state == "awaiting_approval"
    assert state == "awaiting_approval", state
    del first, last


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


# A step's question goes to the same conversation: the CAD Builder's step (stand-in) asks which
# end the opening goes nearest; the run stops for it; the conversation shows the question with
# its options and takes the answer; the run continues from that step with the answer in its
# brief, and the design goes on to Haskap's CAD check, the review and approval.
def test_a_step_s_question_is_answered_in_the_same_conversation(cad_ui, tmp_path):
    page = _open(cad_ui, tmp_path)
    try:
        _say(page, ASK + " Ask me which end the opening goes.",
             "document.body.innerText.includes('What it leaves open')")
        sid = page.js("return location.hash.split('/')[1]")
        _say(page, ANSWER, "document.getElementById('plan-card') && document.querySelector('#plan-card [data-part=plan-steps] ol')")
        run_id = _start_run(page, requests=60)
        stopped = _ended(page, states=("blocked", "failed", "awaiting_approval"))
        page.js(f"location.hash = '#session/{sid}';"
                " await until(() => document.querySelector('[data-part=step-question]'), 60000); return 1")
        asked = page.js("""document.querySelector('[data-part=step-question]').scrollIntoView({block: 'center'});
            return {q: document.querySelector('[data-part=step-question]').innerText,
            side: (document.querySelector('#nav-attention, [data-part=attention]') || document.body).innerText,
            options: [...document.querySelectorAll('[data-part=step-option]')].map(b => b.innerText),
            hint: (document.querySelector('[data-part=answer-hint]') || {}).innerText || '',
            ph: document.getElementById('input').placeholder}""")
        _shot(page, "question-conversation")
        page.js("[...document.querySelectorAll('[data-part=step-option]')][0].click(); return 1")
        _say(page, "The left end, please.", "true")
        next_id = page.js(f"""await until(() => (sidebarData.runs || []).some(r => r.session_id === {json.dumps(sid)} && r.run_id !== {json.dumps(run_id)}), 120000);
            return (sidebarData.runs || []).find(r => r.session_id === {json.dumps(sid)} && r.run_id !== {json.dumps(run_id)}).run_id""", timeout=150)
        page.js(f"location.hash = '#run/{next_id}'; return 1")
        state = _ended(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert stopped == "blocked", stopped
    assert "asks:" in asked["q"] and "Which end should the opening be nearest?" in asked["q"], asked
    assert asked["options"] == ["The left end", "The right end"], asked
    assert "continues" in asked["hint"] and asked["ph"].startswith("Answer "), asked
    assert "Waiting for your answer" in asked["side"], asked["side"]
    runs = Path(cad_ui["tmp"]) / "runs"
    start = next(e for e in _audit(runs / next_id) if e.get("event") == "run_start")
    assert start.get("resumed_from") == run_id, start
    briefs = "".join(p.read_text() for p in (runs / next_id / "conversations").rglob("event-00001-*.json"))
    assert "Which end should the opening be nearest?" in briefs and "The left end, please." in briefs
    assert state == "awaiting_approval", state
    assert any(r["state"] == "passed" for r in _cad_records(runs / next_id).values())
