# tests/ui/test_resume_truth.py
# Purpose: Checks what the run page says about a resume, and about a resume that refused
#   to start.
# Used by: pytest (scripts/run_tests.py collects it).
#
# (a) Before a resume the page says what it will do by the computation harness
# resume-preview makes: which calls are taken up, which are asked again (a different
# call to this version), and "A resume would not start: <reason>", never "answered from
# this run's records" where the preview says otherwise; the reasons it would not start
# come first.
# (b) A resumed run that refused to start is shown as a refusal with the reason it
# recorded and what remains saved, never as a Haskap fault.
# (c) A subscription-only run's header says so, with no dollar limit, also when it
# refused before recording its routes (its definition is its origin's).
# (d) An approval used by a resume that refused is said, and the next valid action
# (decide again once the cause is fixed) is offered.
# SIMULATED records (tests/support/fix_world.py) in the shape of a live second resume;
# no run, model or provider. HASKAP_TEST_SHOTS names a directory for screenshots
# (stand-in).

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.record import checkpoints
from tests.support import fix_world as fw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

ORIGIN, REFUSED = "run-fix-origin", "run-fix-refused"
SHOTS = shots_folder("resume-truth")
browser = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

# A preview as resume-preview reports one (harness.record.resume_preview.preview).
REPORT = {"refusals": [("the saved workflow would not run on this version: stack.plan.merged: has 2 "
                        "entries; this definition has 3")],
          "call_identities": [
              {"role": "rnd_compare", "round": None, "conversation_id": "c1", "state": "different call"},
              {"role": "test_engineer", "round": None, "conversation_id": "c2", "state": "same call"}],
          "calls": [{"role": "rnd_compare", "conversation_id": "c3", "action": "ask_again"}],
          "research_identity": {"state": "different call"},
          "evidence": [{"check": "acceptance_tests", "kept": False, "why": "another revision"}],
          "continues": "research is asked again"}


# resume_words.words turns a preview report into its lines: the refusal first, then the
# calls taken up, asked again and the checks computed again; without refusals the resume
# starts.
def test_the_words_are_the_previews():
    from harness.ui import resume_words

    w = resume_words.words(REPORT)
    assert w["starts"] is False and w["refusals"] == REPORT["refusals"]
    assert w["lines"][0].startswith("A resume would not start: the saved workflow would not run")
    said = " ".join(w["lines"])
    assert "1 finished call is the same call to this version and is taken up" in said
    assert "1 finished call is a different call to this version" in said and "research" in said
    assert "1 call the run ended without an answer is asked again: research" in said
    assert "1 recorded check is computed again" in said and "(s)" not in said
    two = " ".join(resume_words.words({**REPORT, "call_identities": [
        {**c, "state": "same call"} for c in REPORT["call_identities"]]})["lines"])
    assert "2 finished calls are the same calls to this version and are taken up" in two
    assert (w["taken_up"], w["asked_again"]) == (1, 2)
    fine = resume_words.words({**REPORT, "refusals": []})
    assert fine["starts"] is True and not fine["lines"][0].startswith("A resume would not start")


# Creates an empty git repository at path.
# Returns: path.
def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


# resume_words.summary is exactly resume_preview.preview's report put into words.
def test_the_summary_is_resume_previews_own_computation(tmp_path):
    from harness.record import resume_preview
    from harness.ui import resume_words

    origin = fw.plan_limit_run(tmp_path / "runs", ORIGIN, _repo(tmp_path / "app"))
    cfg = Path(__file__).resolve().parents[2] / "config/pipeline.yaml"
    rep = resume_preview.preview(origin, config_path=cfg)
    got = resume_words.summary(origin, cfg)
    assert got["starts"] == rep["starts"] and got["refusals"] == rep["refusals"]
    assert got == resume_words.words(rep)


# A UI server on a free port over a subscription-only run paused at a plan limit, with a
# spawn that records argv and starts a sleeping stand-in, and resume_words.summary
# reading the report each test sets in said.
# Returns: yields the base URL, runs root, origin run, UI state, spawned argv list, said
# dict and a signed-in owner session; kills started stand-ins and shuts the server down
# afterwards.
@pytest.fixture
def served(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.ui import resume_words, server

    data = tmp_path / "ui"
    root = data / "runs"
    origin = fw.plan_limit_run(root, ORIGIN, _repo(tmp_path / "app"), subscriptions_only=True)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    state = srv.RequestHandlerClass.state
    spawned: list = []

    # Records the resume's argv and starts a stand-in child that sleeps 30 seconds.
    def spawn(argv, **kw):
        spawned.append(list(argv))
        return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], **kw)

    state.spawn = spawn
    # What resume-preview says of the origin, set by each test (the computation
    # itself is the previous test's; here, what the page and server do with it).
    said = {"report": {**REPORT, "refusals": []}}
    monkeypatch.setattr(resume_words, "summary",
                        lambda run_dir, config_path: resume_words.words(said["report"]))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "root": root, "origin": origin, "state": state, "spawned": spawned,
               "said": said, "session": signin.owner_session(base)}
    finally:
        for p in state.started.values():
            p.process.kill()
        srv.shutdown()
        srv.server_close()


# POSTs body to path with the served session.
# Returns: the decoded JSON reply (without the status).
def _post(served, path, body):
    from tests.support import github_world as gw

    return gw.post({"base": served["base"], "session": served["session"]}, path, body)[1]


# GETs path with the served session.
# Returns: the decoded JSON reply.
def _get(served, path):
    import urllib.request

    req = urllib.request.Request(served["base"] + path, headers={"X-Haskap-Session": served["session"]})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# The live view carries the resume preview: it would not start, with its refusals and
# the different-call lines.
def test_the_live_view_carries_what_a_resume_would_do(served):
    served["said"]["report"] = REPORT
    lv = _get(served, f"/api/run/{ORIGIN}/live")
    assert lv["resume_preview"]["starts"] is False
    assert lv["resume_preview"]["refusals"] == REPORT["refusals"]
    assert any("a different call to this version" in t for t in lv["resume_preview"]["lines"])


# A resume that refused is shown as a refusal (no fault, nothing worked, subscriptions
# only), the origin says its approval was used by it, deciding again releases it once,
# and the used approval never applies again.
def test_a_refused_resume_is_a_refusal_and_its_used_approval_can_be_decided_again(served):
    origin = served["origin"]
    first = _post(served, f"/api/run/{ORIGIN}/continuation", {"action": "retry", "key": "k-approve-3"})
    assert first["ok"], first
    fw.refused_resume(served["root"], origin, REFUSED, first["decision"]["approval_id"])
    # (b) The refused run: its recorded reason, no fault, nothing ran.
    lv = _get(served, f"/api/run/{REFUSED}/live")
    assert lv["fault"] is None and lv["refused"]["detail"].startswith("the workflow definition cannot run")
    assert lv["refused"]["resumed_from"] == ORIGIN and lv["refused"]["worked"] is False
    # (c) Its definition is its origin's: subscriptions only, no paid API.
    assert lv["billing"] and lv["billing"].get("paid_api") is False, lv["billing"]
    runs = _get(served, "/api/runs")["runs"]
    assert next(r for r in runs if r["run_id"] == REFUSED)["phase"]["label"] == "Did not start (refused)"
    # (d) The origin says its approval was used by a resume that refused.
    o = _get(served, f"/api/run/{ORIGIN}/live")["continuation"]
    assert o["next"] == "refused" and o["refused_resume"]["run_id"] == REFUSED
    assert "stack.plan.merged" in o["refused_resume"]["detail"]
    again = _post(served, f"/api/run/{ORIGIN}/continuation", {"action": "decide_again", "key": "k-again-4"})
    assert again["ok"] and again["decision"]["state"] == "released", again
    o = _get(served, f"/api/run/{ORIGIN}/live")["continuation"]
    assert o["next"] == "your_choice" and o["decision"] is None
    twice = _post(served, f"/api/run/{ORIGIN}/continuation", {"action": "decide_again", "key": "k-again-5"})
    assert twice["ok"] is False
    # The used approval never applies again.
    with pytest.raises(checkpoints.AuthorisationError):
        checkpoints.apply(origin, approval_id=first["decision"]["approval_id"], new_run_id="run-z")


# In Chrome, the origin says a resume would not start and why, the refused run says "Did
# not start" with its reason and no fault or dollar limit, and the used approval offers
# Decide again.
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_the_pages_say_it(served, tmp_path, _):
    served["said"]["report"] = REPORT
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=900)
    try:
        signin.open_signed_in(page, served["base"], f"/#run/{ORIGIN}", session=served["session"])
        page.js("await until(() => document.querySelector('[data-part=resume-would-not-start]'), 20000); return 1")
        before = page.js("""const s = document.getElementById('continuation');
            return {text: s.innerText, retry: [...s.querySelectorAll('#cont-retry, #cont-resume')].map(b => b.disabled)}""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / "resume-would-not-start-STAND-IN.png")
        # The approval used by a resume that refused, then the refused run itself.
        served["said"]["report"] = {**REPORT, "refusals": []}
        first = _post(served, f"/api/run/{ORIGIN}/continuation", {"action": "retry", "key": "k-approve-6"})
        fw.refused_resume(served["root"], served["origin"], REFUSED, first["decision"]["approval_id"])
        page.js(f"location.hash = '#run/{REFUSED}'; await until(() => document.querySelector('[data-part=run-headline]'), 20000);"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        refused = page.js("""return {head: document.querySelector('[data-part=run-headline]').innerText,
            summary: document.querySelector('[data-part=run-summary]').innerText,
            activity: [...document.querySelectorAll('li.tl')].map(l => l.innerText).join('\\n')}""")
        if SHOTS.name:
            page.shot(SHOTS / "resume-refused-run-STAND-IN.png")
        page.js(f"location.hash = '#run/{ORIGIN}'; await until(() => document.getElementById('resume-decide-again'), 20000); return 1")
        used = page.js("return document.querySelector('[data-part=refused-resume]').innerText")
        if SHOTS.name:
            page.js("document.querySelector('[data-part=refused-resume]').scrollIntoView({block: 'center'}); return 1")
            page.shot(SHOTS / "resume-approval-used-STAND-IN.png")
        page.js("document.getElementById('resume-decide-again').click();"
                " await until(() => !document.querySelector('[data-part=refused-resume]') && document.getElementById('cont-resume'), 20000); return 1")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "A resume would not start: the saved workflow would not run" in before["text"]
    assert "answered from this run's records" not in before["text"]
    assert "a different call to this version" in before["text"]
    assert refused["head"].startswith("Did not start"), refused
    assert "stack.plan.merged" in refused["summary"] and "unchanged and keeps its saved work" in refused["summary"]
    assert "fault" not in refused["summary"].lower(), refused
    assert "The run refused to start: the workflow definition cannot run" in refused["activity"]
    assert "harness failed" not in refused["activity"].lower(), refused["activity"]
    assert "Subscriptions only" in refused["summary"] and " limit" not in refused["summary"].split("Subscriptions only")[0]
    assert "refused to start" in used and "Decide again" in used
