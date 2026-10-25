# tests/journeys/test_review_roles_journey.py
# Purpose: Custom agents in the review roles of a real run, and a visual review step that no
#   text-only model may answer: journeys through the UI in Chrome to the run's end.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real: the UI server and its pages in Chrome (Agent profiles, Model
# providers, the setup page and Start, the run page), the sandboxed `harness run` child, the
# egress proxy, routing (each agent's chain, the step's needs, the connection switches),
# eligibility and every record the run writes. Stand-ins: the providers on 127.0.0.1
# (tests/support/journey_world.py), whose answers are scripted; the GLM Coding Plan is the
# pinned Claude Code against its stand-in service; GitHub is tests/support/github_world.py.
# The Task Planner's proposal is stood in: the conversation carries the recommendation the
# planner writes for a workflow of the person's own (harness.agents.spec._custom_recommendation;
# the planner conversation itself is journey C in tests/journeys/test_custom_journeys.py).
# No model looks at a picture here: the visual review's answers are scripted text, so what is
# shown is the routing and the refusal, not a genuine visual inspection. HASKAP_TEST_SHOTS names
# a directory for screenshots (review-roles/vg*.png).

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.journeys.test_custom_journeys import make_agent, make_workflow
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.glm_coding_fixture import needs_claude
from tests.support.journeys import (
    CLAUDE_API,
    GLM_PLAN,
    GLM_PLAN_FLASH,
    KIMI,
    KIMI_CODE,
    OPENAI,
    OPENAI_SOL,
    OPUS_API,
)
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
SHOTS = shots_folder("review-roles")
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# The custom agents' own words: each must reach its own calls only.
REVIEWER_WORDS = "Name the exact line of every input you judge unsafe."
JUDGE_WORDS = "Prefer the candidate that refuses bad input, then the smaller change."
LOOKER_WORDS = "Look at the change as a person would see it on the screen."
# How long the stand-in holds the last review of one candidate.
HOLD_S = 8.0


# Takes a desktop and a phone screenshot named `name` when HASKAP_TEST_SHOTS is set, with the
# element `target` names (when given) scrolled to the top.
def _shot(page, name: str, target: str = "") -> None:
    if not SHOTS.name:
        return
    for w, h, tag in ((1280, 900, "desktop"), (390, 844, "phone")):
        page.size(w, h)
        page.js(f"const e = {json.dumps(target)} && document.querySelector({json.dumps(target)});"
                " if (e) e.scrollIntoView({block: 'start'});"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        page.shot(SHOTS / f"{name}-{tag}-standin.png")
    page.size(1280, 900)


# Returns: the epoch seconds of an audit record's ts.
def _at(e: dict) -> float:
    return datetime.fromisoformat(str(e["ts"])).timestamp()


# Returns: the model of choice sel as the stand-ins receive it (without its provider prefix).
def _bare(sel: dict) -> str:
    return sel["model"].split("/", 1)[1]


# Writes the task a conversation ends with and gives the conversation the recommendation the
# Task Planner writes for the person's workflow `wid` (a stand-in for the planner's turn).
# Returns: the session id.
def _task_for(w, wid: str) -> str:
    from harness.decide import spec_session
    from harness.workflow import custom_workflows as cw

    sid = w.task()
    rec = cw.get(wid)
    s = spec_session.load(w.state.tickets_root, sid)
    s.recommendation = {"stack": [getattr(x, "workflow", "") or "agent-steps" for x in rec.stages],
                        "custom_workflow": {"id": rec.id, "version": rec.version, "name": rec.name},
                        "notes": []}
    spec_session.save(s, Path(w.state.tickets_root))
    return sid


# Returns: the property names of the request's finish tool (Anthropic or OpenAI shape).
def _finish_props(s) -> set[str]:
    for t in (s.body or {}).get("tools") or []:
        if isinstance(t, dict) and t.get("name") == "finish":
            schema = t.get("input_schema") or t.get("parameters") or {}
            return set(schema.get("properties") or {})
    return set()


# Opens the run page of run_id and waits until the run has ended there.
# Returns: the run summary's state.
def _ended_on_page(page, run_id: str) -> str:
    return page.js(f"location.hash = '#run/{run_id}';"
                   " const s = await until(() => document.querySelector('[data-part=run-summary]:not([data-state=running])"
                   ":not([data-state=starting]):not([data-state=\"\"])'), 600000);"
                   " return s.dataset.state", timeout=630)


# Journey VG-1 + VG-11: a Careful reviewer (from the Security reviewer) and a Comparative
# evaluator (from the Coordinator) are made on Agent profiles and put in the reviewer and
# coordinator slots of Research and preparation -> Implementation (two builders) ->
# Independent review; the run is started
# from the setup page and reaches awaiting approval. Each custom agent ran in its slot with its
# own instructions only, the reviewer's verdict is recorded for each candidate, the evaluator's
# selection is the comparison's decision, and the comparison began only after every review had
# ended: the stand-in held the last review of one candidate, and the coordinator waited for it.
def test_custom_reviewer_and_evaluator_review_both_candidates_before_the_comparison(tmp_path):
    from tests.support.browser import Page
    from tests.support.journey_world import JourneyWorld, Scripted, SetupPage

    script = Scripted()
    arrivals: list[tuple[float, str]] = []
    held: dict = {}
    lock = threading.Lock()

    # Notes when each request arrived (answers nothing).
    def arrived(s):
        with lock:
            arrivals.append((time.time(), s.role.value if s.role else ""))

    # Holds the custom reviewer's answer on the careful candidate (its code refuses a
    # per_page below 1) for HOLD_S seconds, once; the answer is then the usual one.
    def hold(s):
        if s.role is None or s.role.value != "security_reviewer" or s.results == 0:
            return
        with lock:
            if held or "raise ValueError(per_page)" not in s.text:
                return
            held["from"] = time.time()
        time.sleep(HOLD_S)
        held["to"] = time.time()
        return

    script.custom += [arrived, hold]
    w = JourneyWorld(tmp_path / "w", script=script, kimi=True)
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        w.connect("openai", "anthropic", "kimi")
        w.save_profiles({"builder": (KIMI, []), "documentation": (KIMI, []),
                         "reviewer-security": (OPENAI, []), "reviewer-architecture": (CLAUDE_API, []),
                         "coordinator": (CLAUDE_API, []), "research": (OPENAI, [])})
        signin.open_signed_in(page, w.ui, "/#agent-profiles")
        reviewer = make_agent(page, "reviewer-security", "Careful reviewer",
                              "Reviews each candidate for unsafe input handling.", REVIEWER_WORDS, OPENAI_SOL)
        _shot(page, "vg1-custom-reviewer")
        judge = make_agent(page, "coordinator", "Comparative evaluator",
                           "Compares the reviewed candidates and chooses one.", JUDGE_WORDS, OPUS_API)
        # Two builders build the two approaches Research and preparation plans (the editor
        # refuses two builders without it).
        wid = make_workflow(w.state, "Two builds, compared", [
            ("prepare", {}, None), ("implement", {}, 2),
            ("independent-review", {"reviewer-security": reviewer, "coordinator": judge}, None)])
        _shot(page, "vg1-workflow")
        sid = _task_for(w, wid)
        run_id = SetupPage(page, w, sid).approve_and_start()
        state = _ended_on_page(page, run_id)
        _shot(page, "vg11-run", "[data-part=run-summary]")
        _shot(page, "vg11-activity", "#tab-activity")
        assert not page.errors, page.errors
        activity = page.js("await until(() => [...document.querySelectorAll('li.tl')]"
                           ".some(l => / selected /.test(l.innerText)), 30000); "
                           "return [...document.querySelectorAll('li.tl')].map(l => l.innerText)"
                           ".join('\\n')")
        run_dir = w.run_dir(run_id)
        w.wait_end(run_id)
        # The held answer's release, also when nothing waited for it.
        end = time.monotonic() + HOLD_S + 5
        while held.get("from") and not held.get("to") and time.monotonic() < end:
            time.sleep(0.2)
        log = list(w.script.log)
    finally:
        page.close()
        w.close()

    assert state == "awaiting_approval", (state, w.transcript()[-20:])
    # The Activity names the person's agents in their places, the coordinator's too.
    assert "Comparative evaluator selected" in activity, activity[-1500:]
    assert "The coordinator selected" not in activity, activity[-1500:]
    from harness.workflow import definition as wfdef

    params = wfdef.load_saved(run_dir)["parameters"]
    assert params["custom_workflow"]["id"] == wid and set(params["custom_agents"]) == {reviewer, judge}
    audit = w.records(run_dir)
    builds = [e for e in audit if e["event"] == "build"]
    cands = {e["candidate_id"] for e in builds}
    assert len(cands) == 2, builds

    # Ordering (VG-11): the comparison began only after every review had ended. The stand-in
    # held the custom reviewer's answer on one candidate; the coordinator's first request came
    # after it was let go, although the other candidate's reviews had ended long before; and in
    # the record every review ended, and every verdict is written, before the comparison.
    assert held.get("to"), "the stand-in held no review"
    first_compare = min(t for t, role in arrivals if role == "synthesizer")
    assert first_compare >= held["to"], (first_compare, held)
    verdicts = [e for e in audit if e["event"] == "verdict"]
    synthesis = [e for e in audit if e["event"] == "synthesis"]
    pos = {id(e): i for i, e in enumerate(audit)}
    ended = [e for e in audit if e["event"] == "role_ended" and e["stage"] == "review"]
    began = [e for e in audit if e["event"] == "role_started" and e["stage"] == "synthesize"]
    assert len(ended) == 4 and {e["candidate_id"] for e in ended} == cands, ended
    assert len(began) == 1, began
    assert max(pos[id(e)] for e in ended) < pos[id(began[0])]
    assert synthesis and max(pos[id(e)] for e in verdicts) < min(pos[id(e)] for e in synthesis)
    last = max(ended, key=_at)
    assert _at(last) >= held["to"] - 0.5, (last, held)
    quick = [e for e in ended if e["candidate_id"] != last["candidate_id"]]
    assert max(_at(e) for e in quick) < held["from"] + 1.0, (quick, held)
    assert _at(began[0]) >= _at(last)
    assert first_compare - max(_at(e) for e in quick) >= HOLD_S - 2.0

    # Each custom agent ran in its slot, on its own model, with its own instructions only.
    sec = [r for r in log if r["role"] == "security_reviewer"]
    syn = [r for r in log if r["role"] == "synthesizer"]
    assert sec and syn
    assert {r["model"] for r in sec} == {_bare(OPENAI_SOL)} and {r["model"] for r in syn} == {_bare(OPUS_API)}
    assert all(REVIEWER_WORDS in r["system"] + r["text"] for r in sec)
    assert all(JUDGE_WORDS in r["system"] + r["text"] for r in syn)
    others = [r for r in log if r["role"] not in ("security_reviewer", "synthesizer")]
    assert others and not [r for r in others if REVIEWER_WORDS in r["text"] or JUDGE_WORDS in r["text"]]
    assert not [r for r in sec if JUDGE_WORDS in r["text"]] and not [r for r in syn if REVIEWER_WORDS in r["text"]]

    # The custom reviewer's verdict, under its slot, for each candidate; the evaluator's
    # selection is the comparison's decision.
    mine = [e for e in verdicts if e["role"] == "security_reviewer"]
    assert {e["candidate_id"] for e in mine} == cands and {e["model"] for e in mine} == {OPENAI_SOL["model"]}
    assert {e["candidate_id"] for e in verdicts if e["role"] == "architecture_reviewer"} == cands
    dispatched = [e for e in audit if e["event"] == "call_dispatched"]
    assert {(e["role"], e["model"]) for e in dispatched if e["role"] in ("security_reviewer", "synthesizer")} \
        == {("security_reviewer", OPENAI_SOL["model"]), ("synthesizer", OPUS_API["model"])}
    selected = [e for e in audit if e["event"] == "candidate_selected"]
    assert [e["action"] for e in synthesis] == ["select"], synthesis
    assert [e["basis"] for e in selected] == ["coordinator"], selected
    assert selected[0]["branch"] in synthesis[0]["branches"]


# Journey VG-9 / J13, run once for the tests below: a Screen checker (from the Security reviewer,
# its saved list one GLM Coding Plan model) gets See images on Agent profiles, so a review step
# it takes needs a model that reads images; its editor says the GLM model cannot read images and
# is skipped, and that none of its models reads images. The workflow check and the setup page
# refuse Start with that sentence. From "Open its profile" the person adds an Anthropic backup
# (another GLM model is not offered there: it cannot read images); the GLM model stays primary,
# the editor says it is skipped when the agent runs, and the workflow check has no problem. The
# run starts; while its work step builds, the person turns the Anthropic API off in Model
# providers; the review step then pauses the run with what to do, and no model is asked to do
# the review. With the page's own fix (turn it back on) and Resume, the review runs on the
# Anthropic model; a new run started from the setup page reaches awaiting approval. The GLM
# Coding Plan, connected and ready throughout and first in the agent's list, is never asked to
# review (its only requests are the commit message drafts for the approval).
# Returns: what the pages showed and the stand-ins and records saw (see the tests).
@pytest.fixture(scope="module")
def visual(tmp_path_factory):
    from tests.support.browser import Page
    from tests.support.journey_world import (
        FIX_BASIC,
        JourneyWorld,
        Scripted,
        SetupPage,
        say,
    )

    root = tmp_path_factory.mktemp("visual-review")
    script = Scripted()
    gate, entered = threading.Event(), threading.Event()
    hold = {"on": False}

    # The stand-in steps of the workflow of agent steps: the work step fixes the bug (held at
    # its answer while `hold` is on) and reports; the review step looks, then accepts.
    def steps(s):
        props = _finish_props(s)
        if "change_requests" in props:
            if s.results == 0 and "terminal" in s.tools:
                return say("terminal", command="cat src/paginate.py")
            return say("finish", message="done", verdict="accept", findings=[], change_requests=[])
        if {"report", "artifacts", "done"} <= props:
            if s.results == 0:
                if hold["on"]:
                    entered.set()
                    gate.wait(240)
                return say("terminal", command=FIX_BASIC)
            return say("finish", message="done", report="total_pages now rounds up, with a test.",
                       artifacts=[], done=True)
        return None

    script.custom.append(steps)
    w = JourneyWorld(root / "w", plans=True, script=script, kimi=True)
    page = Page(root / "chrome", width=1280, height=900)
    out: dict = {}
    try:
        w.connect("glm-coding", "openai", "anthropic", "kimi")
        w.save_profiles({"builder": (OPENAI, []), "documentation": (OPENAI, []),
                         "reviewer-security": (KIMI, []), "reviewer-architecture": (KIMI_CODE, []),
                         "coordinator": (KIMI, [])})
        signin.open_signed_in(page, w.ui, "/#agent-profiles")
        looker = make_agent(page, "reviewer-security", "Screen checker",
                            "Checks what the change looks like.", LOOKER_WORDS, GLM_PLAN)
        page.click(f"#agent-{looker}-cap-see_images")
        page.click(f"#aprof-save-{looker}")
        page.js(f"await until(() => document.getElementById('aprof-status-{looker}').textContent === 'Saved.', 30000); return 1")
        out["notes_alone"] = _chain_notes(page, looker)
        # The GLM model's own line in its list, after the save, without the page drawn again.
        out["glm_state"] = page.js(f"return (document.getElementById('pick-{looker}-0-state') || {{dataset: {{}}}}).dataset.state || ''")
        _shot(page, "vg9-agent-text-only", f"#agent-models-h-{looker}")
        # The workflow: the Builder makes the change, the Screen checker reviews it. Saved as
        # Designer's Approve saves a proposal: Haskap's check lets it be saved (the problem
        # only stops a run, said with the proposal as what to do before it can run).
        from harness.workflow import custom_workflows as cw

        rec = {"name": "Build and look", "stages": [
            {"type": "agent", "id": "s1", "agent": "builder",
             "assignment": "Fix the task's bug and add a test for it."},
            {"type": "agent", "id": "s2", "agent": looker, "do": "review", "of": "s1",
             "assignment": "Look at the change and accept it only when it is right."}]}
        out["editor"] = [x["message"] for x in _validate(w, rec, for_run=False)
                         if x["blocks"] == "run"]
        wid = cw.create(rec, config=w.state._workflow_config(), config_path=w.state.config_path).id
        out["validate"] = _validate(w, cw.get(wid).body())
        # The setup page does not start it, and says what to do.
        sid = _task_for(w, wid)
        SetupPage(page, w, sid)
        out["start"] = page.js("""await until(() => document.getElementById('start-blocked').innerText.includes('reads images'), 30000);
            return {disabled: document.getElementById('start').disabled, why: document.getElementById('start-blocked').innerText}""")
        _shot(page, "vg9-start-refused", "#start-blocked")
        # Open its profile: an Anthropic backup after the GLM model, which stays; another GLM
        # model is not offered for it (it cannot read images).
        page.js("""[...document.querySelectorAll('#start-blocked a, #start-blocked button')].find(x => x.textContent === 'Open its profile').click();
            return 1""")
        page.js(f"await until(() => location.hash === '#agent-profiles/{looker}' && document.getElementById('pick-{looker}-add'), 30000); return 1")
        page.click(f"#pick-{looker}-add")
        _open_list(page, looker, 1)
        flash = f"#pick-{looker}-1-list [role=option][data-key=\"{GLM_PLAN_FLASH['route']}::{GLM_PLAN_FLASH['model']}\"]"
        out["offer"] = page.js(f"""const o = await until(() => document.querySelector({json.dumps(flash)}), 30000);
            return o.getAttribute('aria-disabled')""")
        _choose(page, looker, 1, CLAUDE_API)
        page.click(f"#aprof-save-{looker}")
        page.js(f"await until(() => document.getElementById('aprof-status-{looker}').textContent === 'Saved.', 30000); return 1")
        out["notes_fixed"] = _chain_notes(page, looker)
        _shot(page, "vg9-agent-with-image-route", f"#agent-models-h-{looker}")
        out["validate_fixed"] = _validate(w, cw.get(wid).body())
        # Started; while the work step builds the person turns the Anthropic API off.
        setup = SetupPage(page, w, sid)
        hold["on"] = True
        run1 = setup.approve_and_start()
        assert entered.wait(300), w.transcript()[-20:]
        _use(page, "anthropic", False)
        gate.set()
        hold["on"] = False
        out["state1"] = _ended_on_page(page, run1)
        out["page1"] = page.js("return document.querySelector('[data-part=run-summary]').innerText")
        out["resume1"] = page.js("const b = document.getElementById('cont-retry'); return b ? b.disabled : null")
        # The pause as the panel's lead and the Activity say it.
        out["lead1"] = page.js("return (document.querySelector('#continuation .headline-sm') || {}).innerText || ''")
        out["panel1"] = page.js("return (document.getElementById('continuation') || {}).innerText || ''")
        out["activity1"] = page.js("return [...document.querySelectorAll('li.tl')].map(l => l.innerText).join('\\n')")
        _shot(page, "vg9-blocked-run", "[data-part=run-summary]")
        w.wait_end(run1)
        out["seen1"] = list(w.script.log)
        out["audit1"] = w.records(w.run_dir(run1))
        # The page's own fix (it opens Model providers), then Resume.
        page.click("#cont-fix-anthropic")
        page.js("await until(() => location.hash.startsWith('#settings/providers') && document.getElementById('use-anthropic'), 30000); return 1")
        _use(page, "anthropic", True)
        page.js(f"location.hash = '#run/{run1}';"
                " await until(() => document.getElementById('cont-retry') && !document.getElementById('cont-retry').disabled, 60000); return 1")
        before = set(w.state.started)
        page.click("#cont-retry")
        run2 = _new_run(w, before)
        out["state2"] = _ended_on_page(page, run2)
        out["page2"] = page.js("return document.querySelector('[data-part=run-summary]').innerText")
        _shot(page, "vg9-resumed-run", "[data-part=run-summary]")
        w.wait_end(run2)
        out["seen2"] = list(w.script.log)[len(out["seen1"]):]
        out["audit2"] = w.records(w.run_dir(run2))
        # A new run of the same task, from the setup page.
        run3 = SetupPage(page, w, sid).approve_and_start()
        out["state3"] = _ended_on_page(page, run3)
        w.wait_end(run3)
        out["audit3"] = w.records(w.run_dir(run3))
        out["errors"] = list(page.errors)
        out["log"] = list(w.script.log)
    finally:
        gate.set()
        page.close()
        w.close()
    yield out


# Waits until the UI has started a run that is not in `before` (a resume starts a new one).
# Returns: its id.
def _new_run(w, before: set) -> str:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        new = [r for r in w.state.started if r not in before]
        if new:
            return new[0]
        time.sleep(0.2)
    raise AssertionError("no run was started")


# Returns: the requests among rows made for the visual review step.
def _reviews(rows) -> list[dict]:
    return [r for r in rows if LOOKER_WORDS in r["system"] + r["text"]]


# VG-9 / J13 (see the fixture): before Start the check and the setup page refuse a visual
# review whose agent has no model that reads images, and the editor says why; with an Anthropic
# backup after the GLM model the check has no problem and the editor says the GLM model is
# skipped. During the run the review step with no model that reads images left asks no model
# and does not reach approval, and the page says what to do and where; once the connection is
# back the review runs on the Anthropic model, and the GLM Coding Plan is never asked to review.
@needs_claude()
@pytest.mark.toolchain
def test_a_visual_review_step_is_never_answered_by_a_text_only_model(visual):
    out = visual
    assert out["errors"] == [], out["errors"]
    said = "None of Screen checker's models reads images, so it cannot run. Add one in Agents."
    skipped = "GLM-5.3 (Coding Plan) cannot read images; it is skipped when Screen checker runs."
    assert out["notes_alone"] == [skipped, said] and out["glm_state"] == "unavailable", out
    assert len(out["editor"]) == 1 and said in out["editor"][0], out["editor"]
    assert [(p["step"], p["blocks"]) for p in out["validate"]] == [("s2", "run")], out["validate"]
    assert said in out["validate"][0]["message"] and "images go to an Anthropic" in out["validate"][0]["message"]
    assert out["start"]["disabled"] is True and said in out["start"]["why"], out["start"]
    assert "Open its profile" in out["start"]["why"], out["start"]
    # The GLM model kept first, an Anthropic backup added: the GLM model is said to be skipped,
    # and nothing is refused.
    assert out["offer"] == "true" and out["notes_fixed"] == [skipped], out
    assert out["validate_fixed"] == [], out["validate_fixed"]
    # During the run: the image route went away; the review step asked no model, the run did
    # not reach approval, and the page says what to do and where.
    assert out["state1"] != "awaiting_approval" and out["resume1"] is True, out["state1"]
    assert "Screen checker" in out["page1"] and "Turn Anthropic API back on" in out["page1"], out["page1"]
    assert "turned off in Model providers" in out["page1"], out["page1"]
    # The cause is a connection turned off, said as that (never "its credentials"), and the
    # Activity names the step that paused, not the engine role it runs as.
    assert "Paused: Anthropic API is turned off in Model providers" in out["page1"], out["page1"]
    assert "Anthropic API is turned off in Model providers" in out["lead1"], out["lead1"]
    assert "credentials" not in out["page1"] + out["lead1"], (out["page1"], out["lead1"])
    assert "Screen checker paused: Anthropic API is turned off in Model providers" in out["activity1"], \
        out["activity1"]
    assert "Evaluator" not in out["activity1"], out["activity1"]
    # The GLM model's reason is said in sentences, with no doubled stops.
    assert "GLM Coding Plan: Unavailable, Screen checker needs image input" in out["panel1"], out["panel1"]
    assert "offer it.." not in out["panel1"] and "offer it.;" not in out["panel1"], out["panel1"]
    assert _reviews(out["seen1"]) == [], [(r["route"], r["model"]) for r in _reviews(out["seen1"])]
    exhausted = [e for e in out["audit1"] if e["event"] == "chain_exhausted"]
    assert [(e["agent_id"], e["action"]) for e in exhausted] == [("step-s2", "paused")], exhausted
    # Both models passed over without a request: the GLM model (it cannot read images), then
    # the Anthropic model (its connection turned off).
    assert [(x["route"], x["outcome"]) for x in exhausted[0]["entries"]] \
        == [("glm-coding", "skipped"), ("anthropic", "skipped")], exhausted[0]["entries"]
    assert [e["status"] for e in out["audit1"] if e["event"] == "ticket_outcome"] == ["paused_limit"]
    # Resumed: the review ran on the Anthropic model and accepted the change.
    looked = _reviews(out["seen2"])
    assert looked, (out["state2"], out["page2"][:800], [(r["route"], r["role"]) for r in out["seen2"]])
    assert {(r["route"], r["model"]) for r in looked} == {(CLAUDE_API["route"], _bare(CLAUDE_API))}, \
        {(r["route"], r["model"]) for r in looked}
    steps2 = [e for e in out["audit2"] if e["event"] == "call_dispatched" and e.get("agent_id") == "step-s2"]
    assert {(e["route"], e["model"]) for e in steps2} == {(CLAUDE_API["route"], CLAUDE_API["model"])}, \
        [(e["event"], e.get("agent_id"), e.get("role"), e.get("status")) for e in out["audit2"]
         if e["event"] in ("call_dispatched", "resume_take_up", "run_resumed", "ticket_outcome")]
    assert [(e["from_state"], e["guard"]) for e in out["audit2"] if e["event"] == "loop_decision"][:1] \
        == [("s2", "review_accepted")]
    # A new run reaches approval, its review on the Anthropic model too; the GLM model, first in
    # the Screen checker's list, was never asked to review: no step of any run was dispatched to
    # it. The only requests the GLM Coding Plan had are the commit message drafts for the
    # approval (text, from the run's subscription models: harness.github.drafts).
    assert out["state3"] == "awaiting_approval", out["state3"]
    steps3 = [e for e in out["audit3"] if e["event"] == "call_dispatched" and e.get("agent_id") == "step-s2"]
    assert {(e["route"], e["model"]) for e in steps3} == {(CLAUDE_API["route"], CLAUDE_API["model"])}, steps3
    assert {r["route"] for r in _reviews(out["log"])} == {CLAUDE_API["route"]}
    assert not [e for a in ("audit1", "audit2", "audit3") for e in out[a]
                if e["event"] == "call_dispatched" and e.get("route") == "glm-coding"]
    glm = [r for r in out["log"] if r["route"] == "glm-coding"]
    assert all(r["who"].startswith("Write the commit message and pull request text") for r in glm), \
        [r["who"] for r in glm]


# The resumed run of the fixture (paused at the review step, its work step's build taken up
# from the run it continues) reaches awaiting approval like a run that was never paused.
@needs_claude()
@pytest.mark.toolchain
def test_a_run_resumed_at_its_review_step_reaches_approval(visual):
    gates = [e for e in visual["audit2"] if e["event"] == "gate"]
    assert [e["failures"] for e in gates] == [["human_approval"]], gates
    assert visual["state2"] == "awaiting_approval", visual["page2"]
    assert [e["status"] for e in visual["audit2"] if e["event"] == "ticket_outcome"] == ["awaiting_approval"]


# In agent cid's model list on Agent profiles: opens slot i's list (when it is not open).
def _open_list(page, cid: str, i: int) -> None:
    prefix = f"pick-{cid}-{i}"
    if not page.js(f"return !!document.getElementById('{prefix}-list')"):
        page.click(f"#{prefix}")


# Returns: what agent cid's editor says, under its Models heading, its saved models cannot do.
def _chain_notes(page, cid: str) -> list[str]:
    return page.js(f"return [...document.querySelectorAll('#agent-{cid}-chain-notes [data-part=custom-agent-chain-note]')]"
                   ".map(x => x.textContent)")


# In agent cid's model list on Agent profiles: opens slot i's list and chooses `sel` there.
def _choose(page, cid: str, i: int, sel: dict) -> None:
    prefix = f"pick-{cid}-{i}"
    _open_list(page, cid, i)
    option = f"#{prefix}-list [role=option][data-key=\"{sel['route']}::{sel['model']}\"]"
    page.js(f"const o = await until(() => document.querySelector({json.dumps(option)}), 30000); o.click(); return 1")


# In Model providers: sets the Use this connection switch of `route` to `on` and waits until
# the page shows it.
def _use(page, route: str, on: bool) -> None:
    page.js(f"location.hash = '#settings/providers'; await until(() => document.getElementById('use-{route}'), 30000); return 1")
    if page.js(f"return document.getElementById('use-{route}').getAttribute('aria-checked')") != str(on).lower():
        page.click(f"#use-{route}")
    page.js(f"await until(() => document.getElementById('use-{route}') && document.getElementById('use-{route}')"
            f".getAttribute('aria-checked') === '{str(on).lower()}' && !document.getElementById('use-{route}').disabled, 30000); return 1")


# Asks Haskap's workflow check about record rec (for a run unless for_run is False), as the
# setup page and Designer's check ask it, with this world's configuration.
# Returns: the problems [{message, blocks, step}].
def _validate(w, rec: dict, *, for_run: bool = True) -> list:
    from harness.workflow import custom_workflows as cw

    got = cw.validate(rec, config=w.state._workflow_config(), config_path=w.state.config_path,
                      for_run=for_run)
    return [{"message": p["message"], "blocks": p["blocks"], "step": p.get("step")}
            for p in got["problems"]]
