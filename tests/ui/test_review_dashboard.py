# tests/ui/test_review_dashboard.py
# Purpose: Checks in Chrome the Review tab's decision dashboard (summary, five sections, Run check,
#   documentation results, scope classes) and the run header's one-line state.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each run is SIMULATED: its records are written here through the real writers, over a real git
# working copy with the candidate's commit, and GitHub is stood in (tests/support/github_world).
# No provider is contacted. Three runs:
# - demo: a slugify utility, 5 of 6 acceptance criteria verified, AC4 supported only by a reviewer,
#   README.md changed by the Documentation role (supporting documentation, not in the task's lists);
# - all_pass: every criterion verified, the documentation's links verified and its examples run;
# - failed: AC3's acceptance test fails, and the builder changed a file outside the task.
# Where a test names it, the server's evidence account (lv.evidence, the shape harness.ui.evidence_view
# sends) is given to the page as that view gives it, and the targeted check route stands in for the
# real one with the same answer shape.
# HASKAP_TEST_SHOTS names a directory for screenshots (desktop 1440x900, phone 390x844).

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

import pytest

from harness.record import events
from tests.support import audit_fixture as af
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

ROOT = Path(__file__).resolve().parents[2]
FULL = "acme/widgets"
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
SHOTS = shots_folder("review-dashboard")

STRUTIL = ('import re\n\n\ndef slugify(text):\n    words = re.findall(r"[a-z0-9]+", text.lower())\n'
           '    return "-".join(words)\n')
TESTS = ('from src.strutil import slugify\n\n\ndef test_basic():\n    assert slugify("Hello World") == "hello-world"\n\n\n'
         'def test_examples():\n    assert slugify("  A -- b ") == "a-b"\n    assert slugify("") == ""\n')
README = "# widgets\n\n## slugify\n\n`slugify(text)` turns text into a URL slug:\n\n```python\nslugify('Hello World')\n```\n"


# Returns one acceptance criterion as the completeness record holds it.
def _crit(cid, text, status="covered", basis="test", evidence=None):
    return {"id": cid, "text": text, "status": status, "basis": basis, "notes": [],
            "evidence": evidence if evidence is not None else [
                {"kind": "test", "test": f"tests/test_strutil.py::test_{cid.lower()}", "origin": "candidate",
                 "result": "passed"},
                {"kind": "objective", "result": "passed",
                 "detail": f"tests/test_strutil.py::test_{cid.lower()} asserts the criterion's example and passed"}]}


CRITERIA = {
    "demo": [_crit("AC1", "slugify() lowercases text and joins words with hyphens"),
             _crit("AC2", "slugify() drops punctuation"),
             _crit("AC3", "slugify() collapses repeated separators"),
             _crit("AC4", "tests in tests/test_strutil.py cover the examples in the task", basis="review",
                   evidence=[{"kind": "review", "role": "architecture_reviewer"}]),
             _crit("AC5", "slugify('') returns an empty string"),
             _crit("AC6", "no new dependency is added", basis="execution",
                   evidence=[{"kind": "execution", "name": "The dependency record", "result": "passed",
                              "detail": "no dependency manifest changed"}])],
}
CRITERIA["all_pass"] = [*CRITERIA["demo"][:3], _crit("AC4", CRITERIA["demo"][3]["text"]), *CRITERIA["demo"][4:]]
CRITERIA["failed"] = [*CRITERIA["demo"][:2],
                      _crit("AC3", "slugify() collapses repeated separators", status="failing", evidence=[
                          {"kind": "test", "test": "tests/acceptance/test_ac3.py::test_repeated", "origin": "acceptance",
                           "result": "failed"}]),
                      _crit("AC4", CRITERIA["demo"][3]["text"]), *CRITERIA["demo"][4:]]

# What each run's candidate changes, and the files its task lists (Creates).
FILES = {"demo": {"src/strutil.py": STRUTIL, "tests/test_strutil.py": TESTS, "README.md": README},
         "all_pass": {"src/strutil.py": STRUTIL, "tests/test_strutil.py": TESTS, "README.md": README},
         "failed": {"src/strutil.py": STRUTIL, "tests/test_strutil.py": TESTS, "src/extra_helpers.py": "X = 1\n"}}
CREATES = {"demo": ["src/strutil.py", "tests/test_strutil.py"],
           "all_pass": ["src/strutil.py", "tests/test_strutil.py", "README.md"],
           "failed": ["src/strutil.py", "tests/test_strutil.py"]}
# The Documentation role's update of each run (None: it changed nothing).
DOCS = {"demo": {"files": ["README.md"], "links": {"checked": 1, "broken": []}, "references": {"checked": 1, "missing": []},
                 "examples": {"found": 0, "executed": 0, "code_blocks": 1, "code_blocks_parsed": 1, "not_executed_by_class": {},
                              "items": [{"file": "README.md", "line": 7, "kind": "code", "text": "slugify('Hello World')",
                                         "class": "safe", "verified": "syntax_checked", "checks": [{"ok": True}],
                                         "result": "not_executed"}]}},
        "all_pass": {"files": ["README.md"], "links": {"checked": 2, "broken": []}, "references": {"checked": 1, "missing": []},
                     "examples": {"found": 2, "executed": 2, "passed": 2, "failed": 0, "code_blocks": 0, "not_executed_by_class": {},
                                  "items": [{"file": "README.md", "line": n, "kind": "shell", "text": "python -m widgets --help",
                                             "class": "safe", "result": "passed", "exit_code": 0} for n in (9, 12)]}},
        "failed": None}


# Runs git with args in cwd and fails on a non-zero exit. Returns its stripped stdout.
def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


# A row's acceptance class and its label for evidence state (harness.decide.completeness).
def _classed(state):
    from harness.decide import completeness as cp

    k = cp.acceptance_class(state)
    return {"class": k, "class_label": cp.ACCEPTANCE_LABELS[k]}


# The evidence account's acceptance block for rows and the criteria still to acknowledge, as the
# server builds it (harness.ui.evidence_view.acceptance).
def _acceptance(rows, needs):
    from harness.ui import evidence_view

    return evidence_view.acceptance(rows, needs)


# The evidence account (lv.evidence) the server's evidence view gives for the demo run, with AC4's
# targeted check available when `check` is set.
def demo_evidence(candidate_id="candidate-a", check=True):
    rows = []
    for c in CRITERIA["demo"]:
        state = {"review": "reviewer_only", "execution": "supported_by_execution"}.get(c["basis"], "verified_by_check")
        rows.append({"id": c["id"], "text": c["text"], "state": state, "status": c["status"],
                     "state_label": state, "reason": {
                         "reviewer_only": "The architecture reviewer says the examples are covered; no test result names AC4 yet.",
                         "supported_by_execution": "The run's dependency record shows no manifest changed.",
                     }.get(state, f"tests/test_strutil.py::test_{c['id'].lower()} passed on this candidate."),
                     "evidence": [{"kind": "review" if state == "reviewer_only" else "test",
                                   "source": "architecture reviewer" if state == "reviewer_only" else f"tests/test_strutil.py::test_{c['id'].lower()}",
                                   "detail": "its account, not a test" if state == "reviewer_only" else "passed in the candidate's test run",
                                   "result": "claimed" if state == "reviewer_only" else "passed"}],
                     "check_available": bool(check and state == "reviewer_only"),
                     "check": {"label": "tests/test_strutil.py has a test that asserts the task's examples",
                               "checks": ["test discovery", "assertions of the examples"]} if state == "reviewer_only" else None,
                     "targeted": None, **_classed(state)})
    return {"candidate": {"candidate_id": candidate_id, "branch": "", "round": 1, "commit": ""},
            "criteria": rows, "needs_acknowledgment": ["AC4"], "acceptance": _acceptance(rows, ["AC4"]),
            "documentation": {"ran": True, "outcome": "updated", "files": ["README.md"], "claims": [], "results": [
                {"state": "updated", "count": 1, "detail": "README.md updated", "items": []},
                {"state": "links_verified", "count": 2, "detail": "Haskap checked 1 relative link and 1 file reference; none is broken", "items": []},
                {"state": "examples_parsed_not_executed", "count": 1, "detail": "1 Python example parsed, not executed", "items": []}]},
            "scope": {"files": [{"path": "README.md", "class": "supporting_docs_authorized", "blocking": False,
                                 "reason": "changed by the Documentation role, which may change Markdown only"}],
                      "in_task_scope": ["src/strutil.py", "tests/test_strutil.py"],
                      "supporting_docs_authorized": ["README.md"], "out_of_scope_unsanctioned": [], "blocking": []}}


# A UI server over runs written on demand (`add(kind)`), with the GitHub stand-in connected and a
# stand-in for the targeted check route (POST /api/run/<id>/criterion-check) answering from
# `checks[run_id]`. `evidence[run_id]` is given to the page as lv.evidence.
# Yields: {base, session, add, evidence, checks, posted}; shuts the server down afterwards.
@pytest.fixture
def site(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.github import auth
    from harness.github.clones import ensure_clone
    from harness.runtime.git_ops import commit_all, create_worktree
    from harness.ui import evidence_view, server
    from tests.support.completeness_world import make_incomplete
    from tests.support.github_world import TOKEN, TokenCheckingGitHub, reviewed
    from tests.support.probes import capture_diff

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    gh = tmp_path / "gh"
    bare = gh / f"{FULL}.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True, capture_output=True)
    for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
        _git(seed, "config", k, v)
    (seed / "src").mkdir()
    (seed / "src" / "__init__.py").write_text("")
    _git(seed, "add", "-A"); _git(seed, "commit", "-qm", "seed"); _git(seed, "push", "-q", "origin", "main")
    clone = ensure_clone(FULL, "main", token=None, root=tmp_path / "clones", git_base=f"file://{gh}")
    base_sha = _git(clone, "rev-parse", "HEAD")
    copy = tmp_path / "copies" / "widgets"
    subprocess.run(["git", "clone", "-q", str(clone), str(copy)], check=True, capture_output=True)
    for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
        _git(copy, "config", k, v)
    runs = tmp_path / "runs"
    runs.mkdir()
    evidence: dict = {}
    checks: dict = {}
    posted: list = []

    # Writes run `kind` (a key of CRITERIA) as run-<kind>: its candidate's commit and the records
    # a run writes, then its completeness record and integrity validation. Returns the run id.
    def add(kind):
        run_id = f"run-{kind.replace('_', '-')}"
        wt = create_worktree(repo=copy, root=copy / ".haskap-worktrees", branch=f"harness/{run_id}/a1b2c3d4e5",
                             base_ref=base_sha)
        for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
            _git(wt.path, "config", k, v)
        for path, text in FILES[kind].items():
            (wt.path / path).parent.mkdir(parents=True, exist_ok=True)
            (wt.path / path).write_text(text)
        diff = capture_diff(worktree=wt)
        commit_all(worktree=wt, message="candidate")
        tip = _git(copy, "rev-parse", wt.branch)
        failed = kind == "failed"
        who = {"ticket_id": "T-1", "builder_id": "builder-x", "round": 1}
        rv = {"stage": "review", "ticket_id": "T-1", "builder_id": "", "candidate_id": "candidate-a", "round": 1}
        recs = [af.run_start(objective="Add a slugify utility"),
                events.WorkingCopy(path=str(copy), origin=str(clone), base_sha=base_sha, reused=False),
                events.Plan(tickets=[{"id": "T-1", "problem": "Add a slugify utility with regression tests",
                                      "definition_of_done": "slugify works", "new_files": CREATES[kind],
                                      "acceptance_criteria": [c["text"] for c in CRITERIA[kind]]}], ticket_path=""),
                af.round_start(1), af.role_started(**who), af.role_ended(**who),
                af.build(branch=wt.branch, diff_sha256=diff.sha256, files=list(diff.files), builder_id="builder-x",
                         lines_changed=24, efficacy_outcome="new_code"),
                events.CheckStarted(check="tests", ticket_id="T-1", round=1, candidate_id="candidate-a"),
                events.CheckEnded(check="tests", outcome="passed", duration_ms=900, ticket_id="T-1", round=1,
                                  candidate_id="candidate-a")]
        for role, said in (("security_reviewer", "No security defect: the function handles text only."),
                           ("architecture_reviewer", "The design is small and the tests cover the examples.")):
            recs += [af.role_started(role=role, **rv), af.role_ended(role=role, **rv),
                     af.verdict(branch=wt.branch, diff_sha256=diff.sha256, presented_sha256=diff.sha256, role=role,
                                reasoning=said)]
        # The reviewers' snapshot names the commit and tree the gate judged (the candidate's identity).
        recs.append(reviewed(copy, tip))
        recs += [events.Consensus(ticket_id="T-1", round=1, branch=wt.branch, candidate_id="candidate-a",
                                  policy="every-cast-block-blocks/1", approved=True, blocking=[], incomplete_passes=[],
                                  inconsistent_passes=[], blocks=[], expected=2, missing=[]),
                 events.CandidateStatuses(ticket_id="T-1", round=1, statuses=[
                     {"candidate_id": "candidate-a", "branch": wt.branch, "state": "failed_check" if failed else "eligible",
                      "reasons": ["required_check:acceptance_criteria failed"] if failed else []}])]
        sy = {"stage": "synthesize", "role": "synthesizer", "ticket_id": "T-1", "builder_id": "", "round": 1}
        recs += [af.role_started(**sy), af.role_ended(**sy),
                 events.Synthesis(ticket_id="T-1", round=1, action="select", branches=[wt.branch],
                                  rationale="The one candidate passed both reviews.")]
        if DOCS[kind]:
            recs.append(events.DocumentationUpdate(ticket_id="T-1", round=1, candidate_id="candidate-a",
                                                   builder_id="builder-x", outcome="updated", model="anthropic/claude-x",
                                                   **DOCS[kind]))
        if failed:
            recs.append(events.AcceptanceTestsRun(
                ticket_id="T-1", round=1, candidate_id="candidate-a", revision="r",
                results={"tests/acceptance/test_ac3.py::test_repeated": "failed"},
                failures={"tests/acceptance/test_ac3.py::test_repeated": {
                    "kind": "assertion", "cause": "assert 'a--b' == 'a-b'", "excerpt": ""}}))
        extra = sorted(set(diff.files) - set(CREATES[kind]))
        findings = [{"check": "required_check:tests", "passed": True, "detail": "tests: passed"},
                    {"check": "denylist_paths", "passed": True, "detail": "no denylisted paths touched"},
                    *([{"check": "ticket_scope", "passed": True,
                        "detail": f"{len(extra)} changed file(s) the task does not list: " + ", ".join(extra)}] if extra else []),
                    *([{"check": "required_check:acceptance_criteria", "passed": False,
                        "detail": "acceptance_criteria: failed — failed: AC3: tests/acceptance/test_ac3.py::test_repeated failed"}] if failed else []),
                    {"check": "human_approval", "passed": False, "detail": "human approval required and not recorded"}]
        recs += [events.Gate(ticket_id="T-1", round=1, branch=wt.branch, passed=False,
                             failures=["required_check:acceptance_criteria", "human_approval"] if failed else ["human_approval"],
                             findings=findings),
                 af.outcome("escalated_gate" if failed else "awaiting_approval"), af.run_end()]
        af.write(runs / run_id, *recs)
        make_incomplete(runs / run_id, CRITERIA[kind])
        return run_id

    real_of = evidence_view.of

    # The evidence account a test gave for the run, else the server's own (harness.ui.evidence_view).
    def of(run_dir, **kw):
        return evidence[Path(run_dir).name] if Path(run_dir).name in evidence else real_of(run_dir, **kw)

    monkeypatch.setattr(evidence_view, "of", of)
    auth.save_token(TOKEN)
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": runs, "archive_root": tmp_path / "archive", "copy_root": copy.parent})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml", tickets_root=tmp_path / "tickets", port=0)
    handler = srv.RequestHandlerClass
    real_post = handler.do_POST

    # The targeted check route's stand-in: answers from checks[run_id] (and updates the evidence
    # account the page reads next), recording each request in `posted`.
    def do_post(self):
        path = self.path.split("?", 1)[0]
        if not (path.startswith("/api/run/") and path.endswith("/criterion-check")):
            return real_post(self)
        run_id = path[len("/api/run/"):-len("/criterion-check")]
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        posted.append((run_id, body, self.headers.get("X-Haskap-Session")))
        answer = checks.get(run_id) or {"ok": False, "error": "No targeted check is available for this criterion",
                                         "kind": "no_check", "recovery": ""}
        if answer.get("ok"):
            ev = evidence[run_id]
            ev["criteria"] = [answer["criterion"] if x["id"] == answer["criterion"]["id"] else x for x in ev["criteria"]]
            ev["needs_acknowledgment"] = answer["needs_acknowledgment"]
            ev["acceptance"] = _acceptance(ev["criteria"], answer["needs_acknowledgment"])
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    monkeypatch.setattr(handler, "do_POST", do_post)
    state = handler.state
    state.github_api = "https://api.test"
    state.github_transport = TokenCheckingGitHub(bare)
    state.github_git = f"file://{gh}"
    state.clones_root = tmp_path / "ui-clones"
    state.target_override = clone
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield {"base": base, "session": signin.owner_session(base), "add": add, "evidence": evidence,
           "checks": checks, "posted": posted, "runs": runs}
    srv.shutdown()
    srv.server_close()


# Opens a signed-in Chrome page of `size` at the Review tab of run_id, once its summary is drawn.
# Returns: the Page; the caller closes it.
def _review(site, tmp_path, size, run_id):
    from tests.support.browser import Page

    page = Page(tmp_path / f"chrome-{run_id}-{size}", *SIZES[size])
    signin.open_signed_in(page, site, f"/#run/{run_id}/review")
    page.js("await until(() => document.querySelector('#panel-review [data-part=review-summary]')"
            " && document.querySelector('[data-part=run-headline]'), 30000); await document.fonts.ready; return 1")
    return page


# Saves the viewport (or, with full, the whole Review tab) as `name` when HASKAP_TEST_SHOTS is set.
def _shot(page, name, size, full=False):
    if not SHOTS.name:
        return
    time.sleep(0.2)
    if full:
        page.screenshot(SHOTS / name, width=SIZES[size][0])
        page.size(*SIZES[size])
    else:
        page.shot(SHOTS / name)


# What the Review tab and the header show: the headline, the summary's rows (label, value, tone),
# Outstanding, each section (key, tone, its facts and items), and approval controls anywhere in the
# Review panel.
READ = """
  const p = document.getElementById('panel-review'), dash = p.querySelector('[data-part=review-summary]');
  const rows = [...dash.querySelectorAll('.rv-row')].map(r => [r.dataset.row, r.querySelector('dt').innerText.trim(),
    r.querySelector('dd').innerText.trim(), r.dataset.tone]);
  const secs = [...p.querySelectorAll(':scope > [data-part=review-checklist] > details')].map(d => ({key: d.dataset.sec, open: d.open,
    tone: d.dataset.tone, title: d.querySelector('summary h3').textContent,
    facts: Object.fromEntries([...d.querySelectorAll('.rv-facts > dt')].map(dt => [dt.textContent, dt.nextElementSibling.textContent])),
    items: [...d.querySelectorAll('.ck-item')].map(i => ({part: i.dataset.part, key: i.dataset.key || '', state: i.dataset.state,
      evidence: i.dataset.evidence || '', doc: i.dataset.doc || '', head: i.querySelector('.ck-head').textContent,
      line: (i.querySelector('.ck-line') || {}).textContent || '', check: !!i.querySelector('[data-part=run-check]')})),
    scope: Object.fromEntries([...d.querySelectorAll('[data-scope]')].map(g => [g.dataset.scope,
      [...g.querySelectorAll('li code')].map(c => c.textContent)]))}));
  return {headline: document.querySelector('[data-part=run-headline]').textContent.trim(),
    headWhy: [...document.querySelectorAll('[data-part=run-summary] > p.why')].map(x => x.textContent),
    verdict: dash.querySelector('[data-part=review-verdict] .vword').textContent, review: dash.querySelector('[data-part=review-verdict]').dataset.review,
    rows, secs, marks: [...dash.querySelectorAll('.rv-row')].filter(r => r.dataset.row !== 'criteria' && r.dataset.row !== 'outstanding')
      .map(r => r.dataset.tone).concat([...dash.querySelectorAll('[data-part=outstanding]')].map(b => b.dataset.tone)),
    approval: p.querySelectorAll('button#approve, input[type=checkbox], .publish, [data-part=approve-exceptions]').length,
    overflow: document.documentElement.scrollWidth > innerWidth + 1};
"""


# For each criterion row of the open criteria section: whether its text is cut (drawn wider than its
# box, or ending in an ellipsis), and whether Run check or Details sits below the row's first line.
CUT = """
  const out = [];
  for (const li of document.querySelectorAll('#panel-review details[data-sec=criteria][open] [data-part=criterion]')) {
    const h = li.querySelector('.ck-head'), crit = li.querySelector('.ck-crit'), acts = li.querySelector('.ck-acts');
    const style = getComputedStyle(h), first = h.getBoundingClientRect().top;
    const bad = h.scrollWidth > h.clientWidth + 1 || style.textOverflow === 'ellipsis' && style.whiteSpace === 'nowrap'
      || (acts && acts.getBoundingClientRect().top > first + 12) || !crit || !crit.getClientRects().length;
    out.push(bad ? li.dataset.criterion : '');
  }
  return out;
"""


# Each warning the Review summary states (its Outstanding items and every row value that is not a
# pass), with how often its words appear in the header, Review and Files (Activity is the run's
# history, where an event is said as it happened).
# Returns: a list of [text, count].
WARN_ONCE = """
  const text = ['[data-part=run-summary]', '#panel-review', '#panel-files']
    .map(s => (document.querySelector(s) || {}).textContent || '').join('\\n');
  const warn = [...document.querySelectorAll('#panel-review [data-part=review-summary] [data-part=outstanding]')].map(b => b.textContent)
    .concat([...document.querySelectorAll('#panel-review .rv-row:not([data-tone=ok])')].filter(r => r.dataset.row !== 'outstanding')
      .map(r => r.querySelector('dd').textContent));
  const count = s => text.split(s).length - 1;
  return warn.map(w => [w, count(w)]);
"""


# The headline's count agrees with the summary's marks: each failure or blocking item (an error mark
# on a row other than the criteria count, or an Outstanding entry) is one problem, each warning one
# to check.
def _counts_agree(got):
    import re

    m = re.match(r"Review complete(?:: (?:(\d+) problems? found)?(?:, )?(?:(\d+) to check)?)?$", got["verdict"])
    assert m, got["verdict"]
    assert (int(m[1] or 0), int(m[2] or 0)) == (got["marks"].count("err"), got["marks"].count("warn")), got


# The demo run: the summary says Review complete with one item outstanding, the checks and reviews
# passed, 5 of 6 criteria verified and AC4 needing evidence; AC4's row is "reviewer-supported only"
# (not failed) with its reason and a Run check; the documentation shows updated, links verified and
# parsed-not-executed, never "0 of 0"; README.md is supporting documentation, apart from the task's
# files; the header is one line; nothing in Review approves; each warning appears once.
@pytest.mark.parametrize("size", list(SIZES))
def test_demo_summary_states_and_sections(site, tmp_path, size):
    run = site["add"]("demo")
    site["evidence"][run] = demo_evidence()
    page = _review(site, tmp_path, size, run)
    try:
        got = page.js(READ)
        once = page.js(WARN_ONCE)
        _shot(page, f"demo-1-summary-{size}.png", size)
        page.js("document.querySelector('[data-row=criteria] .rv-go').click(); await new Promise(r => setTimeout(r, 150)); return 1")
        cut = page.js(CUT)
        opened = page.js("return [...document.querySelectorAll('#panel-review [data-part=review-checklist] > details[open]')].map(d => d.dataset.sec)")
        _shot(page, f"demo-2-criteria-{size}.png", size)
        page.js("for (const d of document.querySelectorAll('#panel-review [data-part=review-checklist] > details')) d.open = true; return 1")
        _shot(page, f"demo-3-all-sections-{size}.png", size, full=True)
        assert not page.errors, page.errors
    finally:
        page.close()
    rows = {r[0]: r[1:] for r in got["rows"]}
    assert got["verdict"] == "Review complete: 1 to check" and got["review"] == "complete", got
    _counts_agree(got)
    assert rows["tests"] == ["Tests", "Passed", "ok"], rows
    assert rows["review-security_reviewer"] == ["Security review", "Passed", "ok"], rows
    assert rows["review-architecture_reviewer"] == ["Design review", "Passed", "ok"], rows
    assert rows["criteria"][1] == "5 of 6 verified; 1 criterion needs verification" and rows["criteria"][2] == "warn", rows
    assert rows["integrity"] == ["Integrity", "Passed", "ok"], rows
    assert rows["outstanding"][1] == "AC4 needs verification (reviewer-supported only)", rows
    assert rows["docs"][1] == "Updated · Links verified · Examples parsed, not executed", rows
    assert rows["scope"][1] == "Within the task, with 1 supporting documentation file", rows
    secs = {s["key"]: s for s in got["secs"]}
    assert list(secs) == ["criteria", "reviews", "checks", "docs", "integrity"], list(secs)
    assert not any(s["open"] for s in got["secs"]) and opened == ["criteria"], opened
    for s in got["secs"]:
        assert s["facts"].get("Source") and s["facts"].get("Action needed"), s
    crit = {i["key"]: i for i in secs["criteria"]["items"]}
    assert [crit[k]["evidence"] for k in sorted(crit)] == ["verified_by_check"] * 3 + ["reviewer_only", "verified_by_check",
                                                                                      "supported_by_execution"], crit
    assert crit["AC4"]["state"] == "warning" and "reviewer-supported only" in crit["AC4"]["head"], crit["AC4"]
    assert "no test result names AC4" in crit["AC4"]["line"], crit["AC4"]
    assert crit["AC4"]["check"] and not any(i["check"] for k, i in crit.items() if k != "AC4"), crit
    # Nothing is cut: each criterion's whole text is drawn, wrapped, with Run check and Details on its first line.
    assert all(not c for c in cut), cut
    assert "The dependency record shows it" in crit["AC6"]["line"] and " show it" not in crit["AC6"]["line"], crit["AC6"]
    assert "A reviewer’s account" in secs["criteria"]["facts"]["Limitations"], secs["criteria"]["facts"]
    docs = [(i["doc"], i["line"]) for i in secs["docs"]["items"]]
    assert [d for d, _ in docs] == ["updated", "links_verified", "examples_parsed_not_executed"], docs
    assert all("0 of 0" not in line for _, line in docs), docs
    assert secs["integrity"]["scope"] == {"supporting_docs": ["README.md"], "in_task": ["src/strutil.py", "tests/test_strutil.py"]}, secs
    # The header: the state in one line, no paragraph repeating the Review summary.
    assert got["headline"].endswith("Ready for your review: 1 criterion needs verification") and got["headWhy"] == [], got
    assert got["approval"] == 0 and not got["overflow"], got
    assert once and all(n == 1 for _, n in once), once


# Every check passed: Review complete with nothing outstanding, 6 of 6 verified, the documentation's
# examples executed, the scope within the task; the header says it is ready in one line. No
# evidence account is given here: the server's own evidence view (harness.ui.evidence_view)
# gives it.
@pytest.mark.parametrize("size", list(SIZES))
def test_all_pass_run(site, tmp_path, size):
    run = site["add"]("all_pass")
    page = _review(site, tmp_path, size, run)
    try:
        got = page.js(READ)
        _shot(page, f"all-pass-1-summary-{size}.png", size)
        page.js("for (const d of document.querySelectorAll('#panel-review [data-part=review-checklist] > details')) d.open = true; return 1")
        _shot(page, f"all-pass-2-all-sections-{size}.png", size, full=True)
        assert not page.errors, page.errors
    finally:
        page.close()
    rows = {r[0]: r[1:] for r in got["rows"]}
    assert got["verdict"] == "Review complete", got
    _counts_agree(got)
    assert rows["criteria"][1:] == ["6 of 6 verified", "ok"], rows
    assert rows["outstanding"][1] == "None" and rows["docs"][1] == "Updated · Links verified · Examples executed", rows
    assert rows["scope"][1] == "Within the task", rows
    assert all(r[2] == "ok" for k, r in rows.items() if k != "outstanding"), rows
    docs = {s["key"]: s for s in got["secs"]}["docs"]["items"]
    assert [i["doc"] for i in docs] == ["updated", "links_verified", "examples_executed"], docs
    assert docs[2]["line"].startswith("2 examples: Run by Haskap"), docs
    assert got["headline"].endswith("Ready for review") and got["headWhy"] == [], got


# A failed criterion and a file outside the task: the summary says problems were found and names
# AC3 as failed (not as missing evidence), the criterion's row says Failed with its failing test,
# the out-of-scope file is listed apart from the task's files, and each warning appears once.
@pytest.mark.parametrize("size", list(SIZES))
def test_failed_criterion_and_out_of_scope_file(site, tmp_path, size):
    run = site["add"]("failed")
    page = _review(site, tmp_path, size, run)
    try:
        got = page.js(READ)
        once = page.js(WARN_ONCE)
        _shot(page, f"failed-1-summary-{size}.png", size)
        page.js("for (const d of document.querySelectorAll('#panel-review [data-part=review-checklist] > details')) d.open = true; return 1")
        _shot(page, f"failed-2-all-sections-{size}.png", size, full=True)
        assert not page.errors, page.errors
    finally:
        page.close()
    rows = {r[0]: r[1:] for r in got["rows"]}
    # One problem (AC3 failed, in Outstanding) and one to check (the file outside the task, the Scope
    # row's warning): the count says both, as the marks do.
    assert got["verdict"] == "Review complete: 1 problem found, 1 to check", got
    _counts_agree(got)
    assert rows["criteria"][2] == "err" and rows["outstanding"][1] == "AC3 failed", rows
    # The other checks passed: the failed acceptance check is the criteria's, said there once.
    assert rows["checks"][1:] == ["Passed", "ok"], rows
    assert got["headline"].endswith("Not ready: 1 required acceptance check did not pass") and got["headWhy"] == [], got
    assert rows["scope"][1:] == ["1 file outside the task", "warn"], rows
    crit = {i["key"]: i for i in {s["key"]: s for s in got["secs"]}["criteria"]["items"]}
    assert crit["AC3"]["evidence"] == "failed" and crit["AC3"]["state"] == "failed", crit["AC3"]
    assert "tests/acceptance/test_ac3.py::test_repeated failed" in crit["AC3"]["line"], crit["AC3"]
    assert "assert 'a--b' == 'a-b'" in crit["AC3"]["line"], crit["AC3"]
    scope = {s["key"]: s for s in got["secs"]}["integrity"]["scope"]
    assert scope == {"out_of_scope": ["src/extra_helpers.py"], "in_task": ["src/strutil.py", "tests/test_strutil.py"]}, scope
    assert got["approval"] == 0 and not got["overflow"], got
    assert once and all(n == 1 for _, n in once), once


# A protected path the change touched is a blocking scope violation: the summary's Scope row says it
# blocks approval and the section lists the path under "Protected paths changed".
def test_protected_path_violation_blocks(site, tmp_path):
    run = site["add"]("demo")
    site["evidence"][run] = {**demo_evidence(), "scope": {
        "files": [], "in_task_scope": ["src/strutil.py", "tests/test_strutil.py"], "supporting_docs_authorized": ["README.md"],
        "out_of_scope_unsanctioned": [], "blocking": [{"path": "tests/test_strutil.py", "reason": "a protected input of the task"}]}}
    page = _review(site, tmp_path, "desktop", run)
    try:
        got = page.js(READ)
        assert not page.errors, page.errors
    finally:
        page.close()
    rows = {r[0]: r[1:] for r in got["rows"]}
    assert rows["scope"][1:] == ["Protected path changed: blocks approval", "err"], rows
    sec = {s["key"]: s for s in got["secs"]}["integrity"]
    assert sec["scope"]["protected"] == ["tests/test_strutil.py"] and "tests/test_strutil.py" not in sec["scope"]["in_task"], sec
    assert sec["facts"]["Action needed"].startswith("Blocks approval"), sec["facts"]
    assert got["verdict"].startswith("Review complete: 1 problem found"), got
    _counts_agree(got)


# Run check: AC4's check is posted with the session and the criterion, and the page then shows
# AC4 verified by an objective check and 6 of 6 verified, with the section kept open; a refusal
# is said beside the button, which stays offered.
def test_run_check_updates_the_state(site, tmp_path):
    run = site["add"]("demo")
    site["evidence"][run] = demo_evidence()
    page = _review(site, tmp_path, "desktop", run)
    try:
        page.js("document.querySelector('[data-row=criteria] .rv-go').click(); return 1")
        # Refused first: said beside the button, which is offered again.
        page.click("#panel-review [data-criterion=AC4] [data-part=run-check]")
        refused = page.js("const n = await until(() => document.querySelector('[data-criterion=AC4] [data-part=run-check-note]'), 10000);"
                          " return [n.textContent, document.querySelector('[data-criterion=AC4] [data-part=run-check]').disabled]")
        ac4 = next(c for c in demo_evidence()["criteria"] if c["id"] == "AC4")
        site["checks"][run] = {"ok": True, "needs_acknowledgment": [], "record": {}, "criterion": {
            **ac4, **_classed("verified_by_check"), "state": "verified_by_check", "reason": "tests/test_strutil.py::test_examples asserts the task's examples and passed.",
            "check_available": False, "targeted": {"ts": "2026-10-18T10:00:00+00:00", "state": "done", "result": "passed", "detail": ""}}}
        page.click("#panel-review [data-criterion=AC4] [data-part=run-check]")
        after = page.js("await until(() => document.querySelector('[data-criterion=AC4][data-evidence=verified_by_check]'), 15000);"
                        " return [document.querySelector('[data-row=criteria] dd').innerText,"
                        " document.querySelector('[data-row=outstanding] dd').innerText,"
                        " document.querySelector('[data-criterion=AC4] .ck-line').textContent,"
                        " document.querySelector('#panel-review details[data-sec=criteria]').open,"
                        " !!document.querySelector('[data-criterion=AC4] [data-part=run-check]')]")
        _shot(page, "demo-4-after-run-check-desktop.png", "desktop")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert refused[0].startswith("No targeted check is available") and refused[1] is False, refused
    assert [(r, b.get("criterion"), bool(s)) for r, b, s in site["posted"]] == [(run, "AC4", True)] * 2, site["posted"]
    assert after[0] == "6 of 6 verified" and after[1] == "None", after
    assert "asserts the task's examples" in after[2] and after[3] is True and after[4] is False, after


# The demo run as the server's own evidence view classifies it (source "server": no account given
# here), and as the page reads it from the run's records when a server sends no evidence account
# ("record"): README.md, which the Documentation role changed and the task does not list, is
# supporting documentation, listed apart from the task's files and not as out of scope; the
# documentation results show without "0 of 0".
@pytest.mark.parametrize("source", ["server", "record"])
def test_demo_scope_and_documentation_from_the_servers_evidence(site, tmp_path, source):
    run = site["add"]("demo")
    if source == "record":
        site["evidence"][run] = None
    page = _review(site, tmp_path, "desktop", run)
    try:
        got = page.js(READ)
        assert not page.errors, page.errors
    finally:
        page.close()
    rows = {r[0]: r[1:] for r in got["rows"]}
    secs = {s["key"]: s for s in got["secs"]}
    assert secs["integrity"]["scope"].get("supporting_docs") == ["README.md"], secs["integrity"]
    assert "README.md" not in secs["integrity"]["scope"].get("in_task", []), secs["integrity"]
    assert "out_of_scope" not in secs["integrity"]["scope"], secs["integrity"]
    assert rows["scope"][1:] == ["Within the task, with 1 supporting documentation file", "ok"], rows
    docs = [i["doc"] for i in secs["docs"]["items"]]
    assert docs[:2] == ["updated", "links_verified"] and "examples_parsed_not_executed" in docs, docs
    assert all("0 of 0" not in i["line"] for i in secs["docs"]["items"]), secs["docs"]
