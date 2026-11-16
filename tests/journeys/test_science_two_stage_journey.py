# tests/journeys/test_science_two_stage_journey.py
# Purpose: The complete two-stage scientific journey through the real UI in Chrome: a custom
#   workflow of Research from sources then Research by computation is built in
#   the workflow editor, used in a new task, planned and started from the page; the sourced
#   report is handed to the study's design, Haskap measures, replicates and judges, and one
#   report holds both stages.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real: the UI server and the page in headless Chrome (each step a person takes is a click
# or typing there), the Task Planner's turn as the sandboxed `harness spec-turn` child (its
# ticket check, the ticket file it writes, the plan for the chosen workflow), the sandboxed
# `harness run` child with the loop engine, its calls through the SDK and the egress proxy,
# the confined builder terminal, Haskap's quotation checks, the preregistration freeze, the
# measurements (real processes in fresh confined copies), the analysis run, the replication
# with fresh seeds, the falsification rule, the reports and every record read here.
# Stand-in: only the providers' answers (tests/support/journey_world.py Scripted): the Task
# Planner's ticket, the research-site fixture's questions, findings, support verdicts and
# report (loop_journeys.research_script) and the quicksort-pivot fixture's design, code,
# critique and interpretation (loop_journeys.science_script). No real provider, GitHub or
# paid API is used. HASKAP_TEST_SHOTS names a directory for screenshots
# (science-two-stage/j6-*-standin.png).

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import earlier_planner, signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
SHOTS = shots_folder("science-two-stage")
STAGES = ["evidence-research", "computational-research"]
NAME = "Sourced then measured"
# What the person asks in the new conversation.
ASKED = ("Our Lumen reader sorts each file's records, which arrive nearly sorted. From docs/, "
         "say what a Lumen reader must know (encoding, maximum record length, compression), "
         "then measure whether median-of-three pivoting makes quicksort compare less than "
         "first-element pivoting on nearly sorted lists.")
# The Task Planner's ticket for it (stand-in answer; Haskap checks it and writes the file).
TICKET = {
    "id": "T-LQ",
    "problem": ("Answer what a Lumen reader must know from docs/, then measure the pivot rule "
                "for its record sort. From the Lumen specification, field notes and FAQ in "
                "docs/: which text encoding Lumen files use, the maximum record length, and "
                "whether a file can be compressed and how a reader can tell; say where sources "
                "disagree. Then: does median-of-three pivoting reduce the comparisons quicksort "
                "makes on nearly sorted lists, against first-element pivoting? Measure it with "
                "a bounded local experiment (CPU only, standard library), preregistered before "
                "it runs, replicated with fresh seeds."),
    "expected_files": [],
    # The files the study writes. A ticket for a workflow of the person's own is checked as a
    # change whatever its stages (test_a_report_only_workflow_of_the_persons_own_needs_no_files),
    # so one with no files is refused; the planner lists them, as that refusal asks.
    "new_files": ["experiment.py", "analysis.py", "ANALYSIS.md"],
    "protected_files": ["docs/"],
    "definition_of_done": ("1. Each Lumen question answered from a quoted source in docs/, or "
                           "reported unresolved. 2. A preregistered pivot hypothesis with a "
                           "falsification rule, measured over 20 seeds and replicated. 3. One "
                           "report with both."),
    "acceptance_criteria": [
        "every Lumen answer cites the exact words of a source in docs/",
        "the report states whether the pivot hypothesis is supported, citing the measurement ids"],
}
PRIOR = "PRIOR WORK FROM RESEARCH FROM SOURCES"


# Applies the marks of a test that reads the journey: Chrome, slow, `harness run` in its
# sandbox (Landlock ABI 6).
def _journey(fn):
    for m in reversed([pytest.mark.browser, pytest.mark.slow,
                       pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
                       pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
                       pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]):
        fn = m(fn)
    return fn


# The Task Planner's answer (stand-in): the ticket above, ready, in its first turn, with the
# workflow the person chose (named in the request) alone in setup.stack, as it is told to.
# Returns: a Step for a Task Planner request, else None.
def _planner(s):
    from tests.support.journey_world import say

    if s.role is None or s.role.value != "spec":
        return None
    chosen = re.search(r"WORKFLOW CHOSEN\. The person chose their own workflow (cw-[0-9a-f]+)", s.text)
    return say("finish", message="done", ready=True, notes="",
               reply="The task is ready: the Lumen questions from docs/, then the pivot study.",
               ticket=TICKET, setup={"stack": [chosen.group(1)] if chosen else []})


# The world: the research-site pages and a README in the repository; the Task Planner, the
# Lumen research and the quicksort study scripted (the study's design also names the prior
# work's claim ids its request lists as its background, as a design that relies on them does).
# Returns: the JourneyWorld; the caller closes it.
def _world(root: Path):
    from tests.support import loop_journeys as lj

    science = lj.science_script()
    designed = science.answers["PreregistrationOut"]

    # The design, with the handed claims it relies on named as its background.
    def with_background(s):
        cited = re.findall(r"^- (Q\d+-\d+): ", s.text, re.MULTILINE)
        return {**designed(s), "background_claim_ids": cited}

    science.answers["PreregistrationOut"] = with_background
    script = lj.Scripted()
    script.custom += [_planner, science, lj.research_script()]
    w = lj.JourneyWorld(root, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        # Saved on the Kimi Platform: the Evaluator, which judges the Lead Researcher's and the
        # investigator's work and so must be of another family than both (OpenAI, Anthropic),
        # and the Task Planner (that stand-in streams a conversation's turns, as the page reads
        # them).
        w.save_profiles({"evaluator": (lj.KIMI, []), "spec": (lj.KIMI, [])})
        lj.seed(w, lj.research_files() | {"README.md": "Lumen readers and a pivot study\n"})
        return w
    except BaseException:
        w.close()
        raise


# Takes a desktop and a phone screenshot named `name` when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    for w, h, tag in ((1440, 900, "desktop"), (390, 844, "phone")):
        page.size(w, h)
        page.js("await new Promise(r => setTimeout(r, 400)); return 1")
        page.shot(SHOTS / f"{name}-{tag}-standin.png")
    page.size(1440, 900)


# Opens the run page's tab `tab` and returns its panel's rendered text.
def _tab(page, run_id: str, tab: str) -> str:
    return page.js(f"location.hash = '#run/{run_id}/{tab}';"
                   f" const p = await until(() => {{ const x = document.getElementById('panel-{tab}');"
                   " return x && !x.hidden && x.innerText.trim() && x; }, 60000);"
                   " await new Promise(r => setTimeout(r, 1200)); return p.innerText", timeout=90)


# The journey, once for the module, all through the page: "Sourced then measured" built in
# the workflow editor (two stages, no problem left, saved); "Use in a new task" on its card;
# the question typed and sent; the Proposed plan's Plan details; the spending limit; Start;
# then, once the run ended, the run page's header and its Review, Activity and Files tabs as
# rendered.
# Returns: {"world" (closed), "wid", "sid", "run_id", "run_dir", "chip", "card", "summary",
#   "review", "activity", "files", "errors", "stages" (the saved workflow's)}.
@pytest.fixture(scope="module")
def j6(tmp_path_factory):
    from harness.workflow import custom_workflows as cw
    from tests.journeys.test_custom_journeys import make_workflow
    from tests.support.browser import Page
    from tests.support.ui_helpers import SET_LIMIT

    root = tmp_path_factory.mktemp("science-two-stage")
    world = _world(root / "w")
    page = Page(root / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, world.ui, "/#workflows")
        wid = make_workflow(world.state, NAME, [(s, {}, None) for s in STAGES])
        _shot(page, "j6-workflow")
        page.js("location.hash = '#workflows'; await until(() => document.getElementById('wf-tab-mine'), 30000);"
                " if (document.getElementById('wf-tab-mine').getAttribute('aria-selected') !== 'true')"
                " document.getElementById('wf-tab-mine').click(); return 1")
        page.click(f"#mywf-use-{wid}")
        chip = page.js("""await until(() => location.hash === '' && document.getElementById('new-task-workflow'), 30000);
            return document.getElementById('new-task-workflow').textContent""")
        page.click("#input")
        page.type(ASKED)
        # The earlier Task Planner plans it, reached on purpose through its own route.
        earlier_planner.start(page)
        page.js("await until(() => document.getElementById('plan-details'), 180000); return 1", timeout=240)
        card = page.js("return document.getElementById('plan-details').closest('.plan-card').innerText")
        _shot(page, "j6-plan")
        sid = page.js("return view.id")
        page.click("#plan-details")
        page.js("await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])'), 60000); return 1")
        page.js(SET_LIMIT + " await until(() => !document.getElementById('start').disabled, 60000); return 1",
                timeout=90)
        _shot(page, "j6-setup")
        page.click("#start")
        run_id = page.js("await until(() => /^#run\\//.test(location.hash), 60000); return location.hash.split('/')[1]",
                         timeout=90)
        run_dir = world.wait_end(run_id, timeout=900)
        review = _tab(page, run_id, "review")
        summary = page.js("return document.querySelector('[data-part=run-summary]').innerText")
        _shot(page, "j6-run-review")
        activity = _tab(page, run_id, "activity")
        _shot(page, "j6-run-activity")
        files = _tab(page, run_id, "files")
        preview = _tab(page, run_id, "preview")
        page.js("await until(() => document.getElementById('panel-preview').innerText.includes('What text encoding do Lumen files use?'), 30000); return 1")
        errors = list(page.errors)
        stages = [s.workflow for s in cw.get(wid).stages]
    finally:
        page.close()
        world.close()
    return {"world": world, "wid": wid, "sid": sid, "run_id": run_id, "run_dir": run_dir,
            "chip": chip, "card": card, "summary": summary, "review": review,
            "activity": activity, "files": files, "preview": preview, "errors": errors, "stages": stages}


# The run's state document at `version`.
def _state(run_dir: Path, version: int) -> dict:
    return json.loads((run_dir / "state" / f"v{version:06d}.json").read_text())


# The run's last state document.
def _last_state(run_dir: Path) -> dict:
    return json.loads(max((run_dir / "state").glob("v*.json")).read_text())


# The verified claims the research's report lists (loop/phases/0-evidence-research/report.json),
# by id.
def _report_claims(run_dir: Path) -> dict:
    er = json.loads((run_dir / "loop/phases/0-evidence-research/report.json").read_text())
    return {c["id"]: c for q in er["questions"] for c in q["claims"]}


# A ticket for a workflow of the person's own whose stages change nothing (Evidence-based
# research, Research by computation) is a report and needs no files, as the same
# stages proposed by their built-in ids are.
def test_a_report_only_workflow_of_the_persons_own_needs_no_files(journey):
    from harness.agents import spec
    from harness.agents.schemas import SetupOut
    from harness.workflow import custom_workflows as cw

    state = journey["state"]
    rec = cw.create({"name": NAME, "description": "Sources, then a measured study.",
                     "stages": [{"workflow": s, "purpose": "", "agents": {}} for s in STAGES],
                     "settings": {"web_research": "default", "project_context": "default",
                                  "approval": "required"}},
                    config=state.config, config_path=state.config_path)
    assert spec.is_change(SetupOut(stack=list(STAGES))) is False
    assert spec.is_change(SetupOut(stack=[rec.id])) is False
