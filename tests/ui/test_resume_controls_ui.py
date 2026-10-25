# tests/ui/test_resume_controls_ui.py
# Purpose: Checks that a paused run's resume controls and Needs your attention say what is true:
#   a resume that would not start is refused and its controls are disabled with the reason, a
#   refusal answer is shown beside them, Retry now says it continues in a new run, a refused
#   continuation leaves the paused run actionable, Needs your attention lists only decisions
#   (capped, with Show all), a revision that found nothing to change is not a failure, and a
#   candidate that built nothing is said as that.
# Used by: pytest (scripts/run_tests.py collects it).
# SIMULATED records (tests/support/fix_world.py, the harness's own writers) on a real UI server and
# headless Chrome; the resume's child is a sleeping stand-in, resume-preview's words are set per
# test (resume_words.summary), and a copy held by another run is the server's answer for it
# (working_copy.blocks_resume). No run, model or provider. HASKAP_TEST_SHOTS names a directory
# for screenshots (stand-in).

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from harness.record import checkpoints
from tests.support import fix_world as fw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

ORIGIN, REFUSED = "run-ctl-origin", "run-ctl-refused"
SHOTS = shots_folder("resume-controls")
browser = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
# What resume-preview says of a run that would not start (harness.record.resume_preview).
WOULD_NOT = {"refusals": ["the saved workflow would not run on this version: mode balanced vs trial"]}
STARTS: dict = {"refusals": []}


# Creates a git repository with one commit at path.
# Returns: path.
def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@t"),
                 ("config", "user.name", "t")):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    (path / "pages.py").write_text("PAGES = 1\n")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "seed"], check=True)
    return path


# A UI server on a free port over the runs `make(root, tmp)` writes (default: ORIGIN paused at a
# plan limit), its copies under tmp/copies, a spawn that starts a sleeping stand-in, and
# resume_words.summary answering said["per_run"][run id], else said["report"].
# Returns: yields {"base", "root", "state", "said", "session", "tmp"}; kills the stand-ins and
#   shuts the server down afterwards.
@pytest.fixture
def served(tmp_path, monkeypatch, request):
    from harness.config import load_config
    from harness.ui import resume_words, server

    data = tmp_path / "ui"
    root = data / "runs"
    make = getattr(request, "param", None) or (
        lambda root, tmp: fw.plan_limit_run(root, ORIGIN, _repo(tmp / "app")))
    make(root, tmp_path)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(
        update={"runs_root": root, "copy_root": tmp_path / "copies"})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    state = srv.RequestHandlerClass.state

    # Starts a stand-in child that sleeps 30 seconds in the resume's place.
    def spawn(argv, **kw):
        return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], **kw)

    state.spawn = spawn
    said = {"report": STARTS, "per_run": {}}
    monkeypatch.setattr(resume_words, "summary", lambda run_dir, config_path: resume_words.words(
        said["per_run"].get(Path(run_dir).name, said["report"])))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "root": root, "state": state, "said": said, "tmp": tmp_path,
               "session": signin.owner_session(base)}
    finally:
        for p in state.started.values():
            p.process.kill()
        srv.shutdown()
        srv.server_close()


# POSTs body to path with the served session. Returns: the decoded JSON reply.
def _post(served, path, body):
    from tests.support import github_world as gw

    return gw.post({"base": served["base"], "session": served["session"]}, path, body)[1]


# GETs path with the served session. Returns: the decoded JSON reply.
def _get(served, path):
    req = urllib.request.Request(served["base"] + path, headers={"X-Haskap-Session": served["session"]})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# Opens the page at path in a new headless Chrome signed in to served.
# Returns: the Page.
def _page(served, path, width=1280, height=900):
    page = Page(served["tmp"] / f"chrome-{time.monotonic_ns()}", width=width, height=height)
    signin.open_signed_in(page, served["base"], path, session=served["session"])
    return page


# Saves a desktop and a phone screenshot of the page as name-*.png when HASKAP_TEST_SHOTS is set;
#   on the phone, side opens the sidebar first.
def _shots(page, name, selector, side=False):
    if not SHOTS.name:
        return
    for w, h, tag in ((1440, 900, "1440"), (390, 844, "390")):
        page.size(w, h)
        if side and tag == "390":
            page.js("document.getElementById('menu').click(); await new Promise(r => setTimeout(r, 400)); return 1")
        page.js(f"const e = document.querySelector({selector!r}); if (e) e.scrollIntoView({{block: 'center'}});"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        page.shot(SHOTS / f"{name}-{tag}-STAND-IN.png")
    page.size(1280, 900)


# The paused run's resume control (Retry now, or the plain pause's Retry) and its hint, once drawn.
CONTROL = """await until(() => document.querySelector('#cont-retry, #cont-resume'), 20000);
  const b = document.querySelector('#cont-retry, #cont-resume');
  const why = document.getElementById(b.getAttribute('aria-describedby') || '');
  return {id: b.id, disabled: b.disabled, why: why ? why.innerText : '',
          lead: document.querySelector('#continuation .headline-sm').innerText}"""


# A resume that would not start (resume-preview's computation, which the run's start checks
# make): the page disables its control, described by the reason, with no "resume when" beside
# it, and nothing is decided.
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_a_resume_that_would_not_start_is_disabled_with_why(served, _):
    served["said"]["report"] = WOULD_NOT
    cp = checkpoints.latest(served["root"] / ORIGIN)
    page = _page(served, f"/#run/{ORIGIN}")
    try:
        c = page.js(CONTROL)
        _shots(page, "would-not-start", "#continuation")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert c["disabled"] is True, c
    assert "would not start" in c["why"] and "mode balanced vs trial" in c["why"], c
    assert "Resume when" not in c["lead"] and "resets at" not in c["lead"], c
    assert checkpoints.state_of(served["root"] / ORIGIN, cp["checkpoint_id"]) is None


# Retry says it continues the work in a new run (what the engine does: a resume is a new run of
# the conversation); a refusal the server answers with ({ok: false, error, recovery}: here a copy
# another run works in) is shown beside the controls after the page redraws, and nothing opens.
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_retry_says_a_new_run_and_a_refusal_is_shown_beside_it(served, monkeypatch, _):
    from harness.ui import working_copy

    page = _page(served, f"/#run/{ORIGIN}")
    try:
        c = page.js(CONTROL)
        assert c["disabled"] is False and "continues the work in a new run" in c["why"].lower(), c
        assert "same run" not in c["why"], c
        monkeypatch.setattr(working_copy, "blocks_resume", lambda config, run_dir: {
            "ok": False, "started": False, "kind": "working_copy_busy",
            "error": "This run's working copy is in use: run run-ctl-holder is working in it. "
                     "Nothing was started.",
            "recovery": "Continue this run once that run has finished."})
        page.js(f"document.getElementById({c['id']!r}).click(); return 1")
        shown = page.js("""await until(() => document.querySelector('[data-part=continuation-refused]'), 20000);
            await new Promise(r => setTimeout(r, 2500));
            const e = document.querySelector('[data-part=continuation-refused]');
            return {text: e ? e.innerText : '', hash: location.hash,
                    inPanel: !!(e && e.closest('#continuation'))}""")
        _shots(page, "continuation-refused", "[data-part=continuation-refused]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert shown["inPanel"] and shown["hash"].startswith(f"#run/{ORIGIN}"), shown
    assert "is working in it" in shown["text"] and "Continue this run once that run has finished." in shown["text"]
    assert "pid" not in shown["text"] and "--" not in shown["text"]


# After a continuation that refused to start, the paused run keeps its own state: the server
# says it continues nowhere, its page offers its controls and never says its work continues in
# the refused run, and the refused run says it did not start.
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_a_refused_continuation_leaves_the_paused_run_actionable(served, _):
    first = _post(served, f"/api/run/{ORIGIN}/continuation", {"action": "retry", "key": "k-ref-1"})
    assert first["ok"], first
    fw.refused_resume(served["root"], served["root"] / ORIGIN, REFUSED, first["decision"]["approval_id"])
    runs = {r["run_id"]: r for r in _get(served, "/api/runs")["runs"]}
    assert runs[ORIGIN]["continued_in_run_id"] == "" and runs[REFUSED]["resumed_from"] == ORIGIN
    page = _page(served, f"/#run/{ORIGIN}")
    try:
        got = page.js("""await until(() => document.querySelector('[data-part=refused-resume]'), 20000);
            await until(() => document.querySelector('#list a.conv[data-id=run-ctl-origin]'), 20000);
            return {main: document.querySelector('main').innerText,
                    side: document.querySelector('#list a.conv[data-id=run-ctl-origin]').innerText,
                    refused: (document.querySelector('#list a.conv[data-id=run-ctl-refused]') || {}).innerText || ''}""")
        _shots(page, "refused-continuation", "[data-part=refused-resume]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "continues in" not in got["main"] and "Continued in" not in got["side"], got
    assert "Decide again" in got["main"] and "Open the continued run" not in got["main"], got["main"][:1500]
    assert "Did not start" in got["refused"], got


# Writes the runs of the Needs your attention test: an agent that used all its requests, a
# plan-limit pause set to resume by itself at a reset an hour away, one no resume of which would
# start (said per run), and five plain plan-limit pauses that wait for you.
def _needs_world(root: Path, tmp: Path) -> None:
    app = _repo(tmp / "app")
    fw.paused_run(root, "run-need-bound", "escalated_request_bound")
    fw.plan_limit_run(root, "run-need-wait", app, on_limit="resume_automatically",
                      reset_at=time.time() + 3600)
    fw.plan_limit_run(root, "run-need-old", app)
    for n in range(1, 6):
        fw.plan_limit_run(root, f"run-need-{n}", app)


# Needs your attention lists the decisions only: the agent's request limit (approve more) is
# listed; a wait for a limit's reset says "Waiting until" its time and is not; a run no resume
# of which would start is not. Five rows show, then Show all lists the rest and Show fewer
# folds them again.
@pytest.mark.parametrize("served", [_needs_world], indirect=True)
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_needs_your_attention_lists_decisions_only_and_is_capped(served, _):
    served["said"]["per_run"]["run-need-old"] = WOULD_NOT
    runs = {r["run_id"]: r for r in _get(served, "/api/runs")["runs"]}
    assert runs["run-need-wait"]["waits_until"] > time.time()
    assert runs["run-need-old"]["resume_unrecoverable"] is True
    assert runs["run-need-1"]["resume_unrecoverable"] is False
    page = _page(served, "/#")
    try:
        ids = """[...document.querySelectorAll('[data-part=waiting] a.conv')].map(a => a.dataset.id)"""
        got = page.js(f"""await until(() => document.querySelector('[data-part=waiting]'), 20000);
            await new Promise(r => setTimeout(r, 500));
            const box = document.querySelector('[data-part=waiting]');
            return {{ids: {ids}, more: (box.querySelector('[data-part=needs-more]') || {{}}).innerText || '',
                    height: box.getBoundingClientRect().height,
                    wait: document.querySelector('#list a.conv[data-id=run-need-wait]').innerText}}""")
        page.js("document.querySelector('[data-part=needs-more]').click(); return 1")
        all_ = page.js(f"""await new Promise(r => setTimeout(r, 300));
            const b = document.querySelector('[data-part=needs-more]');
            return {{ids: {ids}, more: b.innerText, expanded: b.getAttribute('aria-expanded'),
                    focused: document.activeElement === b}}""")
        page.js("document.querySelector('[data-part=needs-more]').click(); return 1")
        folded = page.js(f"await new Promise(r => setTimeout(r, 300)); return {ids}")
        _shots(page, "needs-capped", "[data-part=waiting]", side=True)
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert len(got["ids"]) == 5 and got["more"] == "Show all 6", got
    assert got["height"] < 600, got
    assert "Waiting until" in got["wait"], got
    assert sorted(all_["ids"]) == sorted(["run-need-bound", *[f"run-need-{n}" for n in range(1, 6)]]), all_
    assert all_["more"] == "Show fewer" and all_["expanded"] == "true" and all_["focused"], all_
    assert len(folded) == 5


# A revision run that found nothing to change is said as that, never "did not finish", and is no
# decision of yours; one paused at its request limit is a stopped revision on the original's row,
# and the revision's own row asks for the decision. The server says the same of the revision run.
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_a_revision_that_found_nothing_to_change_is_not_a_failure(served, _):
    from harness.record.audit import AuditLog
    from tests.support import audit_fixture as af

    log = AuditLog(served["root"], "run-rev-child")
    log.record(af.run_start(objective="revise"))
    log.record(af.outcome("no_change_needed"))
    log.record(af.run_end())
    assert served["state"]._revision_run_state("run-rev-child") == ("no_change", "")
    page = _page(served, "/#")
    try:
        got = page.js("""await until(() => sidebarData.runs.length, 20000);
            const parent = status => ({run_id: 'run-rev-parent', status: 'awaiting_approval', phase: {phase: 'finished'},
              publication: {state: 'none', approval: {state: 'changes_requested', seq: 1,
                revision: {phase: 'started', run_id: 'run-rev-kid', number: 2}}}});
            const kid = (status, phase) => ({run_id: 'run-rev-kid', status, phase, publication: {state: 'none'}});
            const out = {};
            sidebarData.runs.push(kid('no_change_needed', {phase: 'finished'}));
            const a = runItem(parent()); out.none = [a.needs, a.meta];
            sidebarData.runs.pop();
            const k = kid('escalated_request_bound', {phase: 'blocked', action: 'resume', paused: true});
            sidebarData.runs.push(k);
            const b = runItem(parent()); out.bound = [b.needs, b.meta]; out.kid = runItem(k).needs;
            sidebarData.runs.pop();
            return out""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert got["none"][0] is False and got["none"][1].startswith("Revision found nothing to change"), got
    assert got["bound"][0] is False and got["bound"][1].startswith("Revision stopped"), got
    assert got["kid"] is True, got


# Writes a run whose builder stopped before it changed a file: its candidate is the base, kept
# as the run keeps it, and its branch was then deleted by a later run's reuse of the copy (a
# branch the target already contains).
def _empty_world(root: Path, tmp: Path) -> None:
    from datetime import UTC, datetime

    from harness.record import events
    from harness.runtime import git_ops, repo_copy, workcopy_state
    from tests.support import audit_fixture as af
    from tests.support import exec_world as xw
    from tests.support import graph_world as gw

    app = _repo(tmp / "app")
    copy = repo_copy.prepare(origin=app, copy_root=tmp / "copies", run_id="run-ctl-empty")
    branch = "harness/run-ctl-empty-r1/0123456789"
    c = gw.Clock(datetime(2026, 10, 12, 9, 0, 0, tzinfo=UTC))
    log, run_dir = gw._start(root, "run-ctl-empty", xw.team(helpers={}), c)
    log.record(events.WorkingCopy(path=str(copy.path), origin=str(app), base_sha=copy.base_sha,
                                  reused=False, ts=c(0.2)))
    workcopy_state.record_copy(run_dir, path=copy.path, origin=app, base_sha=copy.base_sha,
                               empty_base=False)
    subprocess.run(["git", "-C", str(copy.path), "branch", branch, copy.base_sha], check=True)
    frozen = git_ops.freeze(repo=copy.path, branch=branch, expect=copy.base_sha,
                            dest=tmp / "frozen")
    workcopy_state.save_candidate(run_dir, frozen=frozen, sha=copy.base_sha, run_base=copy.base_sha,
                                  branch=branch, copy_path=copy.path, candidate_id="candidate-a",
                                  builder_id=gw.BUILDER_ID, round_no=1, snapshot="checkpoint",
                                  aside_dir=None)
    log.record(af.round_start(1).model_copy(update={"ts": c(2)}))
    log.record(af.build(branch=branch, builder_id=gw.BUILDER_ID, files=[], lines_changed=0,
                        base_ref=copy.base_sha).model_copy(update={"ts": c(3)}))
    log.record(af.outcome("paused_scope").model_copy(update={"ts": c(4)}))
    log.record(af.run_end().model_copy(update={"ts": c(5)}))
    repo_copy.release(copy.path)
    later = repo_copy.prepare(origin=app, copy_root=tmp / "copies", run_id="run-ctl-later")
    repo_copy.release(later.path)


# The Files tab of a run whose builder changed nothing says "Nothing built yet", not that its
# branch was pruned, and the run page offers no working-copy recovery for it.
@pytest.mark.parametrize("served", [_empty_world], indirect=True)
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_a_candidate_that_built_nothing_is_said_as_that(served, _):
    branch = "harness/run-ctl-empty-r1/0123456789"
    d = _get(served, f"/api/run/run-ctl-empty/diff?branch={branch}")
    assert d.get("kind") == "nothing_built" and d["error"].startswith("Nothing built yet"), d
    lv = _get(served, "/api/run/run-ctl-empty/live")
    assert not lv.get("working_copy_recovery"), lv.get("working_copy_recovery")
    page = _page(served, "/#run/run-ctl-empty/files")
    try:
        said = page.js("""await until(() => document.querySelector('[data-part=nothing-built]'), 20000);
            return {files: document.querySelector('[data-part=nothing-built]').innerText,
                    main: document.querySelector('main').innerText}""")
        _shots(page, "nothing-built", "[data-part=nothing-built]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "Nothing built yet" in said["files"], said
    assert "pruned" not in said["main"] and "Working copy not found" not in said["main"], said["main"][:1500]


# Writes a run of a workflow made agent by agent whose review step "Screen checker" (model slot
# step-s2, run as the engine's evaluator) paused because the one connection of its list, the
# Anthropic API, was turned off in Model providers: the chain's record says "not_permitted",
# the pause is recorded as one for a connection that needs the person (credentials_refused).
def _turned_off_world(root: Path, tmp: Path) -> None:
    from datetime import UTC, datetime

    from harness.record import events
    from harness.workflow import composed
    from harness.workflow import definition as wf
    from tests.support import audit_fixture as af
    from tests.support import graph_world as gw

    c = gw.Clock(datetime(2026, 10, 12, 9, 0, 0, tzinfo=UTC))
    model = "anthropic/claude-sonnet-5"
    steps = [{"id": "s1", "agent": "builder", "label": "Fixer", "mode": "write",
              "assignment": "Fix total_pages.", "outputs": [{"kind": "candidate"}]},
             {"id": "s2", "agent": "security-reviewer", "label": "Screen checker", "mode": "review",
              "of": "s1", "revisions": 1, "inputs": [{"kind": "candidate", "from": "s1"}],
              "outputs": [{"kind": "review-findings"}]}]
    definition = {"id": wf.DEFINITION_ID, "version": wf.CURRENT, "mode": "trial", "parameters": {
        "stack": [composed.COMPONENT], "steps": steps,
        "agents": {"step-s2": {"profile": "security-reviewer",
                               "chain": [{"route": "anthropic", "model": model}]}}}}
    assert composed.problems(definition["parameters"]) == []
    log, _run_dir = gw._start(root, "run-ctl-off", definition, c)
    entry = {"index": 0, "route": "anthropic", "model": model, "outcome": "skipped",
             "reason": "turned off", "problem": "not_permitted"}
    log.record(events.ChainExhausted(agent_id="step-s2", profile="security-reviewer",
                                     role="evaluator", entries=[entry], action="paused",
                                     reason="credentials", ts=c(10)))
    log.record(events.BillingTransition(billed_from="plan", billed_to="paused",
                                        reason="credentials_refused", role="evaluator",
                                        model=model, policy="chains", ts=c(11)))
    log.record(events.BudgetExceeded(ticket_id="T-1", round=1, stage="build",
                                     detail="no connection in Screen checker's chain", ts=c(12)))
    log.record(af.outcome("paused_limit").model_copy(update={"ts": c(13)}))
    log.record(af.run_end().model_copy(update={"ts": c(14)}))


# A pause because the step's only connection was turned off says that, everywhere: the run's
# billing line ("Paused: Anthropic API is turned off in Model providers"), the Activity row by
# the step's name ("Screen checker paused: ..."), and the recovery panel's lead and What stopped
# (drawn by the page's own recoveryPanel from a recovery of that shape), never "credentials".
@pytest.mark.parametrize("served", [_turned_off_world], indirect=True)
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_a_connection_turned_off_is_said_as_that_by_the_steps_name(served, _):
    from harness.ui import reader, story

    run_dir = served["root"] / "run-ctl-off"
    said = "Anthropic API is turned off in Model providers"
    assert reader.billing_view(run_dir)["now"] == "Paused: " + said
    rows = story.timeline(reader.read_audit(run_dir), {}, {}, {}, run_dir=run_dir)
    [bill] = [r for r in rows if r.get("event") == "billing"]
    assert bill["agent_name"] == "Screen checker" and bill["turned_off"] == ["Anthropic API"], bill
    page = _page(served, "/#run/run-ctl-off/activity")
    try:
        got = page.js("""await until(() => document.querySelectorAll('li.tl').length > 2, 20000);
            const rec = {reason: 'credentials', agent_name: 'Screen checker', figures: {}, has_paid: false,
              actions: {retry: {enabled: false, reason: 'No connection can be used now.'}, try_again: null,
                        wait: {shown: false}, approve: {shown: false}},
              routes: [{index: 0, route: 'anthropic', connection: 'Anthropic API', state: 'not_permitted',
                        what: 'turned off in Model providers', usable: false, paid: true,
                        fix: {route: 'anthropic', label: 'Turn Anthropic API back on'}}]};
            const sec = recoveryPanel({run_id: 'run-ctl-off'}, {next: 'your_choice', recovery: rec, saved: {}}, '');
            return {activity: [...document.querySelectorAll('li.tl')].map(l => l.innerText).join('\\n'),
                    summary: document.querySelector('[data-part=run-summary]').innerText,
                    lead: sec.querySelector('.headline-sm').innerText, panel: sec.innerText}""")
        _shots(page, "turned-off", "[data-part=run-summary]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "Screen checker paused: " + said in got["activity"], got["activity"]
    assert "Evaluator" not in got["activity"] and "credentials" not in got["activity"], got["activity"]
    assert "Paused: " + said in got["summary"], got["summary"]
    assert said in got["lead"] and "back on below" in got["lead"], got["lead"]
    assert "Screen checker: " + said in got["panel"] and "credentials" not in got["panel"], got["panel"]


# A run you stopped has one mark and one meaning in the sidebar row and the run header:
# "stopped", never a failure's red cross beside a neutral header mark; a paused run (whose
# operation state may read stopped too) stays paused in both.
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_a_stopped_run_is_marked_stopped_in_the_sidebar_and_the_header(served, _):
    page = _page(served, "/#")
    try:
        got = page.js("""await until(() => sidebarData.runs.length, 20000);
            const r = {run_id: 'run-stop', status: 'interrupted', state: 'stopped', publication: {state: 'none'},
                       phase: {phase: 'blocked', action: 'resume', next: 'Finished steps are kept.'}};
            const it = runItem(r);
            // A paused run whose operation state is also "stopped" stays paused.
            const p = {run_id: 'run-pause', status: 'paused_limit', state: 'stopped', publication: {state: 'none'},
                       phase: {phase: 'awaiting', action: 'continue_limit', paused: true, label: 'Paused, work saved'}};
            const pi = runItem(p);
            return {dot: it.dot, st: it.st, meta: it.meta,
                    head: HaskapStatus.run({state: 'stopped', outcome: {status: 'interrupted'}}, '', r.phase, {}),
                    paused: [pi.dot, pi.st, HaskapStatus.run({state: 'stopped', outcome: {status: 'paused_limit'}}, '', p.phase, {})]}""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert (got["dot"], got["st"], got["head"]) == ("", "stopped", "stopped"), got
    assert got["meta"].startswith("Stopped"), got
    assert got["paused"] == ["warn", "paused", "paused"], got
