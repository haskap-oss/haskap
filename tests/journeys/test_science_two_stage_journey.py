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
import subprocess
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


# The workflow made in the editor is saved with its two stages, "Use in a new task" opens a
# conversation with it, the Task Planner's plan names it, Haskap wrote the ticket from that
# turn, and the run Start began is that workflow as saved: its stack in order, ended with the
# report ready, its integrity validation passed.
@_journey
def test_the_workflow_built_in_the_editor_is_planned_and_started_from_the_page(j6):
    from harness.decide import spec_session
    from harness.workflow import definition as wfdef

    world, run_dir = j6["world"], j6["run_dir"]
    assert not j6["errors"], j6["errors"]
    assert j6["stages"] == STAGES, j6["stages"]
    assert j6["chip"].startswith(f"Workflow: {NAME}"), j6["chip"]
    assert f"My workflow: {NAME}" in j6["card"], j6["card"]
    session = spec_session.load(world.state.tickets_root, j6["sid"])
    ticket = Path(session.ticket_path).read_text()
    assert ticket.startswith("# T-LQ: ") and "- docs/" in ticket, ticket
    assert session.recommendation["custom_workflow"]["id"] == j6["wid"], session.recommendation
    saved = wfdef.load_saved(run_dir)
    assert saved["parameters"]["custom_workflow"]["id"] == j6["wid"]
    assert saved["stack"]["components"] == STAGES
    audit = world.records(run_dir)
    [start] = [e for e in audit if e["event"] == "run_start"]
    assert start["ticket_path"] == session.ticket_path
    assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] == ["awaiting_review"], audit[-3:]
    [post] = [e for e in audit if e["event"] == "postrun_result"]
    assert post["state"] == "passed", [e for e in audit if e["event"] == "postrun_failed"]


# The research answers from quoted sources: the quotation that is not in its page is dropped,
# the contradicted question is reported unresolved, and the loop ends handed_on. Its verified,
# supporting claims are handed on with its report's path, and the study's design requests (the
# investigator's, never a research role's) carried them as PRIOR WORK, each claim by its id
# with its source; the frozen design names them as its background.
@_journey
def test_the_sourced_report_s_verified_claims_reach_the_study_s_design(j6):
    world, run_dir = j6["world"], j6["run_dir"]
    audit = world.records(run_dir)
    assert [(e["blueprint"], e["kind"], e["status"]) for e in audit if e["event"] == "loop_outcome"] == [
        ("evidence-research", "completed", "handed_on"),
        ("computational-research", "completed", "awaiting_review")]
    research_end = next(e for e in audit if e["event"] == "loop_outcome")
    claims = _state(run_dir, research_end["state_version"])["facts"]["claims"]
    supporting = {c for c, v in claims.items() if v["verified"] and v.get("support") == "supports"}
    assert claims["Q3-2"]["verified"] is False, claims["Q3-2"]          # its quote is not in its page
    assert [e["requirement_ids"] for e in audit if e["event"] == "ledger_finding"
            and e["detector"] == "unsupported_claim"] == [["Q3"]]
    status = {e["requirement_id"]: e["status"] for e in audit if e["event"] == "ledger_verified"}
    assert (status["Q1"], status["Q2"], status["Q3"]) == ("verified", "unresolved_reported", "verified")
    [h] = [e for e in audit if e["event"] == "loop_handoff"]
    assert (h["from_blueprint"], h["to_blueprint"], h["outcome"]) == (
        "evidence-research", "computational-research", "handed")
    handed = _report_claims(run_dir)
    assert set(handed) == supporting and h["carried"]["claims"] == len(supporting) > 0, (handed, h)
    assert h["carried"]["report"]["path"] == "loop/phases/0-evidence-research/report.json"
    prior = [r for r in world.seen() if PRIOR in r["text"]]
    assert prior and {r["role"] for r in prior} == {"builder"}, [(r["role"], r["who"]) for r in prior]
    for cid, c in handed.items():
        assert any(f"- {cid}: {c['claim']} [source {c['source_id']}]" in r["text"] for r in prior), cid
    pre = json.loads((run_dir / "loop/artifacts/preregistration.json").read_text())
    assert sorted(pre["background_claim_ids"]) == sorted(handed), pre["background_claim_ids"]


# Haskap froze the design after the Evaluator accepted it and before it measured; it measured
# both pivots over the 20 frozen seeds in fresh confined copies of the design's commit, ran the
# analysis, ran every command again with fresh seeds (+1000), and each run is recorded with its
# command, output directory, environment and the frozen inputs' manifest, under the run's
# recorded confinement. The Evaluator's interpretation cites only runs that executed; Haskap
# applied the falsification rule itself (a reduction of 0.2 or more: H1 supported) and agreed.
@_journey
def test_haskap_measures_replicates_and_judges_the_frozen_design_in_the_sandbox(j6):
    world, run_dir = j6["world"], j6["run_dir"]
    audit = world.records(run_dir)
    [start] = [e for e in audit if e["event"] == "run_start"]
    assert start["confinement"].startswith("Landlock") and "seccomp" in start["confinement"], start
    assert start["network"]["tests"] == "registries", start["network"]
    ms = [(i, e) for i, e in enumerate(audit) if e["event"] == "measurement"]
    accepted = next(i for i, e in enumerate(audit) if e["event"] == "loop_decision"
                    and (e["from_state"], e["to_state"], e["guard"]) == ("critique", "freeze",
                                                                         "critique_accepted"))
    frozen = next(i for i, e in enumerate(audit) if e["event"] == "ledger_verified"
                  and e["requirement_id"] == "P-preregistered")
    froze = next(i for i, e in enumerate(audit) if e["event"] == "loop_decision"
                 and (e["from_state"], e["to_state"]) == ("freeze", "experiment"))
    assert accepted < frozen < froze < ms[0][0], (accepted, frozen, froze, ms[0][0])
    state = _last_state(run_dir)
    facts = state["facts"]
    assert facts["prereg_sha256"] and facts["frozen_protocol"]["seeds"] == list(range(20))
    by = {(e["purpose"], e["command_id"]): e for _, e in ms}
    assert set(by) == {("candidate", "first"), ("candidate", "median3"), ("analysis", "analysis"),
                       ("replication", "first"), ("replication", "median3"),
                       ("analysis", "analysis:replication")}, sorted(by)
    outs = set()
    for _, m in ms:
        keep = run_dir / m["raw_ref"]
        argv = json.loads((keep / "argv.json").read_text())
        out = next(x.split("=", 1)[1] for x in argv["env"] if x.startswith("HASKAP_OUT="))
        assert Path(out).parent.name.startswith("haskap-measure-"), out    # a fresh copy each
        outs.add(out)
        assert m["exit_code"] == 0 and m["protected_sha256"] == state["protected"]["manifest_sha256"], m
        assert (keep / "stdout.txt").is_file() and (keep / "env.json").is_file()
        # An analysis run too (an exported tree of the commit with the results laid over it):
        # its env.json names the commit its record names.
        assert m["commit"] and json.loads((keep / "env.json").read_text())["commit"] == m["commit"], m
        if m["purpose"] != "analysis":
            seeds = argv["argv"][argv["argv"].index("--seeds") + 1]
            assert seeds == ("0-19" if m["purpose"] == "candidate" else "1000-1019"), (m["measurement_id"], seeds)
            assert m["metrics"]["runs"] == 20, m
    assert len(outs) == len(ms)
    assert {"experiment.py", "docs/lumen-spec.html"} <= set(state["protected"]["files"])
    assert by[("replication", "first")]["commit"] == by[("analysis", "analysis")]["commit"]
    # The interpretation cites runs that executed; the rule is Haskap's and it agreed.
    ran = {e["measurement_id"] for _, e in ms if e["exit_code"] == 0}
    [h1] = facts["interpretation"]["hypotheses"]
    assert h1["id"] == "H1" and h1["measurement_ids"] and set(h1["measurement_ids"]) <= ran, h1
    assert facts["interpretation_by"].startswith("evaluator:") and "kimi/" in facts["interpretation_by"]
    pre = json.loads((run_dir / "loop/artifacts/preregistration.json").read_text())
    rule = pre["hypotheses"][0]["falsified_if"]
    assert rule == {"metric": "reduction", "op": "<", "value": 0.2}, rule
    for key in (("analysis", "analysis"), ("analysis", "analysis:replication")):
        assert by[key]["metrics"]["reduction"] >= rule["value"], by[key]
    assert facts["hypothesis_verdicts"] == {"H1": "supported"}
    assert [(e["from_state"], e["to_state"], e["guard"]) for e in audit if e["event"] == "loop_decision"
            and e["from_state"] == "rule_check"] == [("rule_check", "claims_check", "verified")]


# One report holds both stages in order: the research's answers with their quotations and
# sources (the contradicted question unresolved) and the study's record with the measured
# verdict and every measurement id; each phase has its own report, the study's naming the
# hand-off it came from. The study's documentation is what the investigator wrote and Haskap
# ran: ANALYSIS.md in the analysis commit Haskap measured, and the study record's commands,
# seeds, runs and limitations. No Documentation call ran on research code.
@_journey
def test_one_report_holds_the_sourced_claims_and_the_measured_verdict(j6):
    world, run_dir = j6["world"], j6["run_dir"]
    audit = world.records(run_dir)
    text = (run_dir / "loop/report.md").read_text()
    er_md = (run_dir / "loop/phases/0-evidence-research/report.md").read_text()
    cr_md = (run_dir / "loop/phases/1-computational-research/report.md").read_text()
    assert text.index("<!-- 0-evidence-research -->") < text.index("<!-- 1-computational-research -->")
    assert er_md.strip() in text and cr_md.strip() in text
    for c in _report_claims(run_dir).values():
        assert f"[{c['source_id']}] \"{c['quote']}\"" in er_md, c
    assert "## Q2: What is the maximum length of a Lumen record?\nStatus: Unresolved: reported as open" in er_md
    # Outcome and statuses in words, never the engine's names.
    assert "\nOutcome: Completed. Every required item is verified" in er_md, er_md[:400]
    assert "Status: Verified" in er_md and "unresolved_reported" not in text and "Status: verified" not in text
    assert "Handed the sourced report" in cr_md and "Falsified if reduction < 0.2. Verdict: supported." in cr_md
    ids = [e["measurement_id"] for e in audit if e["event"] == "measurement"]
    for mid in ids:
        assert f"| {mid} |" in cr_md, mid
    er = json.loads((run_dir / "loop/phases/0-evidence-research/report.json").read_text())
    cr = json.loads((run_dir / "loop/phases/1-computational-research/report.json").read_text())
    assert er["blueprint"] == "evidence-research" and len(er["questions"]) == 3
    assert cr["blueprint"] == "computational-research" and cr["handoff"]["from"]["blueprint"] == "evidence-research"
    assert cr["hypotheses"] == {"H1": "supported"} and cr["kind"] == "completed"
    study = cr["study"]
    assert study["runs"] == {"executed": len(ids), "failed": 0, "recorded": len(ids)}, study["runs"]
    assert "background" in study["stages"] and study["limitations"] and study["seeds"] == list(range(20))
    assert [c["id"] for c in study["commands"]] == ["first", "median3"]
    assert {m["measurement_id"] for m in cr["measurements"]} == set(ids)
    # ANALYSIS.md: the investigator's note in the analysis commit, the one Haskap's analysis ran on.
    [analysed] = [e for e in audit if e["event"] == "measurement" and e["command_id"] == "analysis"]
    builds = [e for e in audit if e["event"] == "build"]
    assert "ANALYSIS.md" in builds[-1]["files"] and "ANALYSIS.md" not in builds[0]["files"]
    [copy] = [e["path"] for e in audit if e["event"] == "working_copy"]
    note = subprocess.run(["git", "-C", copy, "show", f"{analysed['commit']}:ANALYSIS.md"],
                          capture_output=True, text=True, check=True).stdout
    assert note.startswith("Preregistered analysis: analysis.py"), note
    assert not world.seen(role="documentation")


# The run page as rendered: its header says the report is ready for the plan of both stages,
# Review says the investigation is done, and Activity tells both stages in order with the
# hand-off between them, the freeze, the measurements, the replication and the rule.
@_journey
def test_the_run_page_tells_both_stages(j6):
    assert "Waiting for your review" in j6["summary"], j6["summary"]
    assert "Research from sources › Research by computation" in j6["summary"], j6["summary"]
    assert "Review the artifacts in Preview, then approve them or send them back." in j6["review"], j6["review"]
    handed = len(_report_claims(j6["run_dir"]))
    said = ["Loop started: Research from sources",
            "Q2 reported unresolved, with the sources tried",
            (f"Handed the sourced report ({handed} verified claims) from Research from sources "
             "to Research by computation"),
            "Loop started: Research by computation",
            "Critique → Design frozen", "measurements: candidate", "measurements: replication",
            "Rule applied", "Completed: Every required item is verified"]
    at = [j6["activity"].find(x) for x in said]
    assert -1 not in at and at == sorted(at), dict(zip(said, at, strict=True))


# The report the run wrote is on its page: Preview shows the research's answers and
# the measured verdict.
@_journey
def test_the_run_page_shows_the_report_of_both_stages(j6):
    shown = j6["preview"]
    assert "What text encoding do Lumen files use?" in shown
    assert "Verdict: supported" in shown


# A completed study's final candidate (the analysis commit Haskap measured and replicated) is
# not called interrupted on Review.
@_journey
def test_the_completed_study_s_candidate_is_not_called_interrupted(j6):
    line = next(x for x in j6["review"].splitlines() if x.startswith("Final candidate:"))
    assert "Interrupted" not in line, line


# The run page and the records say each thing once and in a person's words: the research
# helpers' calls are their own (never the Lead Researcher's, never left interrupted once they
# ended), the investigator's commit is named so, the header's numbers carry no exponent, a
# follow-up round's repeat of a claim is one claim (its repeat kept as provenance) and is
# handed on once, and the study record names the prior-work claims its design rests on.
@_journey
def test_the_run_page_and_records_say_each_finding_once_in_plain_words(j6):
    run_dir = j6["run_dir"]
    assert "was interrupted" not in j6["activity"], j6["activity"][:3000]
    assert "Research helper finished" in j6["activity"], j6["activity"][:3000]
    assert "Final candidate: Builder\u2019s change" in j6["review"], j6["review"][:600]
    assert not re.search(r"\de[+-]\d", j6["summary"]), j6["summary"]
    handed = _report_claims(run_dir)
    said = [(c["claim"], c["source_id"]) for c in handed.values()]
    assert len(said) == len(set(said)), said
    audit = j6["world"].records(run_dir)
    research_end = next(e for e in audit if e["event"] == "loop_outcome")
    claims = _state(run_dir, research_end["state_version"])["facts"]["claims"]
    assert any(c.get("found_again") for c in claims.values()), claims
    pre = json.loads((run_dir / "loop/artifacts/preregistration.json").read_text())
    cr = json.loads((run_dir / "loop/phases/1-computational-research/report.json").read_text())
    background = cr["study"]["background"]
    assert [b["id"] for b in background] == pre["background_claim_ids"], background
    assert all(b["claim"] == handed[b["id"]]["claim"] for b in background), background
    cr_md = (run_dir / "loop/phases/1-computational-research/report.md").read_text()
    for b in background:
        assert f"- {b['id']}: {b['claim']} [source {b['source_id']}]" in cr_md, b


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
