# tests/ui/test_run_tabs.py
# Purpose: Checks the run page's Files, Approve and Review tabs in Chrome, including a
#   150-file change.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Approve ("what exact action am I authorising?"): the Candidate (areas, totals, identity,
# the review in one line linking to Review, the acceptance count), the Destination, the
# message and the one approve control; no file list and nothing of Review repeated. Shown
# only for a run with something to approve or something published.
# Files: the files grouped by area (source by folder, tests, documentation,
# configuration, generated), every group one folded line; a filter; a file's diff built
# only when it is opened (a file the preview did not reach is read when opened); "Expand
# all" opens the groups' lists, not every diff, in a large change; nothing about
# approval. A 150-file change fits one screen until something is opened.
# Review ("can I trust it?"): for the final candidate only, one verdict line, then one
# line per criterion, reviewer and check, each with its Details folded; earlier rounds
# folded at the bottom; Completeness there and not above the tabs as well.
# The routes #run/<id>/files, /approve, /review (and the old /changes), the tablist and
# the Activity to Review link.
# The run is SIMULATED (records written here through the real writer; a real git working
# copy with two candidate branches). No provider is contacted.

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path

import pytest

from harness.record import check_provenance as cp
from tests.support import audit_fixture as af
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

ROOT = Path(__file__).resolve().parents[2]
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
FULL = "acme/widgets"
# ``HASKAP_TEST_SHOTS`` names a directory for screenshots of the 150-file view.
SHOTS = shots_folder("run-tabs")
# The final (round 2) build's own account: of that round's work only.
ROUND2_SAID = "Round two only renamed a helper; I did not touch the README."

# 150 files: source in nine top-level folders (two levels deep, so the
# groups fall back to one level, then to the five largest and "other
# folders"), tests, documentation, configuration and generated/lock files.
SOURCE = {"app": 31, "lib": 24, "api": 16, "web": 10, "core": 8, "cli": 4, "util": 3, "plugins": 3}
FILES = ([f"{top}/sub{i % 2}/mod_{top}_{i}.py" for top, n in SOURCE.items() for i in range(n)]
         + [f"tests/test_feature_{i}.py" for i in range(25)]
         + [f"docs/guide_{i}.md" for i in range(9)] + ["README.md"]
         + [f"config/settings_{i}.yaml" for i in range(7)] + ["pyproject.toml"]
         + ["package-lock.json", "poetry.lock", "dist/app.min.js", "dist/app.min.css",
            "web/generated/schema_pb2.py", "yarn.lock", "go.sum"])
assert len(FILES) == 149        # and src/app.py, changed too


# Runs git with args in cwd and fails on a non-zero exit.
# Returns: its stripped stdout.
def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


# A UI server over a finished run awaiting approval: round 1's candidate blocked by a
# reviewer (its witness reproduced), round 2's selected and changing 150 files, with a
# real bare repository, clone and working copy, and the GitHub stand-in connected.
# Returns: yields the base URL, a signed-in session, the server module and the run
# folder; shuts the server down afterwards.
@pytest.fixture
def tabs_ui(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.github.clones import ensure_clone
    from harness.record import events
    from harness.runtime.git_ops import commit_all, create_worktree
    from harness.ui import server
    from tests.support.completeness_world import make_incomplete
    from tests.support.github_world import TokenCheckingGitHub
    from tests.support.probes import capture_diff

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    gh = tmp_path / "gh"
    bare = gh / f"{FULL}.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True, capture_output=True)
    for repo in (seed,):
        _git(repo, "config", "user.email", "t@example.com"); _git(repo, "config", "user.name", "t")
    (seed / "src").mkdir()
    (seed / "src" / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    _git(seed, "add", "-A"); _git(seed, "commit", "-qm", "seed"); _git(seed, "push", "-q", "origin", "main")
    clone = ensure_clone(FULL, "main", token=None, root=tmp_path / "clones", git_base=f"file://{gh}")
    base_sha = _git(clone, "rev-parse", "HEAD")
    copy = tmp_path / "copies" / "widgets"
    subprocess.run(["git", "clone", "-q", str(clone), str(copy)], check=True, capture_output=True)
    _git(copy, "config", "user.email", "t@example.com"); _git(copy, "config", "user.name", "t")

    # Makes a candidate worktree on branch from the base commit, writes its change with
    # write and commits it.
    # Returns: the worktree and its captured diff.
    def candidate(branch, write):
        wt = create_worktree(repo=copy, root=copy / ".haskap-worktrees", branch=branch, base_ref=base_sha)
        _git(wt.path, "config", "user.email", "t@example.com"); _git(wt.path, "config", "user.name", "t")
        write(wt.path)
        diff = capture_diff(worktree=wt)
        commit_all(worktree=wt, message="candidate")
        return wt, diff

    # Round 1's change: total() subtracts one.
    def first(p):
        (p / "src" / "app.py").write_text("def total(xs):\n    return sum(xs) - 1\n")

    # Round 2's change: the 149 FILES plus a fixed src/app.py.
    def second(p):
        for i, f in enumerate(FILES):
            (p / f).parent.mkdir(parents=True, exist_ok=True)
            (p / f).write_text("".join(f"line {k} of {f}\n" for k in range(3 + i % 5)))
        (p / "src" / "app.py").write_text("def total(xs):\n    return sum(xs)\n")

    wt1, d1 = candidate("harness/run-1/aaaaaaaaaa", first)
    wt2, d2 = candidate("harness/run-1/bbbbbbbbbb", second)
    run_dir = tmp_path / "runs" / "run-1"
    # Returns one round's records as a run writes them: the build and its tests, each
    # review (a block with its reproduced witness), the consensus, the candidate
    # statuses and the coordinator's decision when given.
    def steps(n, wt, d, verdicts, decide=None):
        who = {"ticket_id": "T-1", "builder_id": "builder-x", "round": n}
        rv = {"stage": "review", "ticket_id": "T-1", "builder_id": "", "candidate_id": "candidate-a", "round": n}
        out = [af.round_start(n), af.role_started(**who), af.role_ended(**who),
               af.build(round=n, branch=wt.branch, diff_sha256=d.sha256, files=list(d.files), builder_id="builder-x",
                        lines_changed=len(d.files) * 4),
               events.CheckStarted(check="tests", ticket_id="T-1", round=n, candidate_id="candidate-a"),
               events.CheckEnded(check="tests", outcome="passed", duration_ms=900, ticket_id="T-1", round=n,
                                 candidate_id="candidate-a", detail="10 passed in 0.9s",
                                 # Round 2's run has its provenance record; round 1's is as an
                                 # older run wrote it, without one.
                                 provenance=cp.build(
                                     check="tests", state="passed", started_at="2026-10-19T10:00:00+00:00",
                                     ended_at="2026-10-19T10:00:01+00:00", command="python -m pytest -q",
                                     cwd=".", candidate={"id": "candidate-a", "commit": "f" * 40},
                                     exit_code=0, counts={"passed": 10, "failed": 0}, counts_from="pytest_summary",
                                     evidence_path="check_logs.jsonl#rr-000000000000") if n == 2 else {})]
        for role, kw in verdicts:
            out += [af.role_started(role=role, **rv), af.role_ended(role=role, **rv),
                    af.verdict(round=n, branch=wt.branch, diff_sha256=d.sha256, presented_sha256=d.sha256, role=role, **kw)]
            if kw.get("verdict") == "block":
                out.append(af.rerun(round=n, role=role, outcome="reproduced"))
        blocking = [r for r, kw in verdicts if kw.get("verdict") == "block"]
        out.append(events.Consensus(ticket_id="T-1", round=n, branch=wt.branch, candidate_id="candidate-a",
                                    policy="every-cast-block-blocks/1", approved=not blocking, blocking=blocking,
                                    incomplete_passes=[], inconsistent_passes=[], blocks=[], expected=2, missing=[]))
        out.append(events.CandidateStatuses(ticket_id="T-1", round=n, statuses=[
            {"candidate_id": "candidate-a", "branch": wt.branch, "state": "blocked" if blocking else "eligible",
             "reasons": ["review: a reviewer blocked it"] if blocking else []}]))
        if decide:
            sy = {"stage": "synthesize", "role": "synthesizer", "ticket_id": "T-1", "builder_id": "", "round": n}
            out += [af.role_started(**sy), af.role_ended(**sy), decide]
        return out

    af.write(run_dir, af.run_start(objective="Add tags to notes"),
             events.WorkingCopy(path=str(copy), origin=str(clone), base_sha=base_sha, reused=False),
             events.Plan(tickets=[{"id": "T-1", "problem": "Add tags to notes",
                                   "definition_of_done": "tags work"}], ticket_path=""),
             *steps(1, wt1, d1, [("security_reviewer", {"reasoning": "Fine."}),
                                 ("architecture_reviewer", {"verdict": "block", "reasoning": "It subtracts one.\n\nMore of the reasoning.",
                                                            "findings": ["total() subtracts one instead of summing"]})],
                    decide=events.Synthesis(ticket_id="T-1", round=1, action="revise", branches=[wt1.branch],
                                            rationale="The architecture reviewer's block stands: total() must sum.")),
             *steps(2, wt2, d2, [("security_reviewer", {"reasoning": "No security defect found in the diff. The rest is detail."}),
                                 ("architecture_reviewer", {"reasoning": "No structural defect found."})]),
             # The reviewers' snapshot names the commit and tree the gate judged (the candidate's identity).
             events.ScrubVerified(ticket_id="T-1", round=2, candidate_id="candidate-a", role="security_reviewer",
                                  files_scrubbed=1, tokens_checked=0, verified=True, paths_in_scope=1,
                                  paths_out_of_scope=0, commit=_git(copy, "rev-parse", wt2.branch),
                                  tree=_git(copy, "rev-parse", wt2.branch + "^{tree}")),
             events.Gate(ticket_id="T-1", round=2, branch=wt2.branch, passed=False, failures=["human_approval"],
                         findings=[{"check": "required_check:tests", "passed": True, "detail": "suite passed"},
                                   {"check": "denylist_paths", "passed": True, "detail": "no denylisted paths touched"},
                                   {"check": "human_approval", "passed": False,
                                    "detail": "human approval required and not recorded"}]),
             af.outcome("awaiting_approval", rounds_used=2), af.run_end())
    # Each round's builder answer (one round's account each), before the run's integrity
    # validation binds its evidence.
    (run_dir / "spans.jsonl").write_text("".join(json.dumps(af.span_row(
        run_id="run-1", span_id=f"{n:016x}", role="builder", builder_id="builder-x", round=n, model="anthropic/claude-x",
        response=json.dumps({"implemented": True, "what_changed": text, "test_added": ""}))) + "\n" for n, text in (
            (1, "Round one rewrote total()."), (2, ROUND2_SAID))))
    make_incomplete(run_dir)
    # Connected to the GitHub stand-in, so the approval can be offered.
    from harness.github import auth
    from tests.support.github_world import TOKEN
    auth.save_token(TOKEN)
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": run_dir.parent, "archive_root": tmp_path / "archive", "copy_root": copy.parent})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    state = srv.RequestHandlerClass.state
    state.github_api = "https://api.test"
    state.github_transport = TokenCheckingGitHub(bare)
    state.github_git = f"file://{gh}"
    state.clones_root = tmp_path / "ui-clones"
    state.target_override = clone
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield {"base": base, "session": signin.owner_session(base), "server": server, "run_dir": run_dir}
    srv.shutdown()
    srv.server_close()


# Opens a signed-in Chrome page of size size at path.
# Returns: the Page.
def _page(tabs_ui, tmp_path, size, path):
    from tests.support.browser import Page

    page = Page(tmp_path / f"chrome-{size}", *SIZES[size])
    signin.open_signed_in(page, tabs_ui, path)
    return page


OPEN_TABS = """await until(() => document.querySelector('#panel-files [data-part=file-group]')
  && document.querySelector('[data-part=approve-sentence][data-source=server]'), 30000); await document.fonts.ready; return 1"""
# Every approval control, publishing fact and summary part, by selector.
APPROVAL_PARTS = ("#approve, .publish, [data-part=publish-slot], [data-part=approve-surface], [data-part=approve-candidate],"
                  " [data-part=approve-review], [data-part=cand-line], input[type=checkbox], [data-part=integrity]")
# Every part of the file list, by selector.
FILE_PARTS = "[data-part=file-browser], [data-part=file-group], details.dfile2, .dlines, [data-part=earlier-candidates]"


# At desktop and phone sizes, the Files tab of a 150-file change shows its totals and
# groups folded by area with source by folder, no file row or diff built, the list within
# one screen, and nothing about approval or publishing.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_150_file_change_is_one_screen_folded_on_the_files_tab_without_approval(tabs_ui, tmp_path, size):
    page = _page(tabs_ui, tmp_path, size, "/#run/run-1/files")
    try:
        page.js(OPEN_TABS)
        got = page.js("""
          const p = document.getElementById('panel-files');
          const groups = [...p.querySelectorAll('[data-part=file-group]')];
          const tabs = document.querySelector('[role=tablist]'); tabs.scrollIntoView({block: 'start'});
          await new Promise(r => setTimeout(r, 100));
          const files = p.querySelector('[data-part=change-files]').getBoundingClientRect();
          return {
            selected: document.getElementById('tab-files').getAttribute('aria-selected'),
            totals: p.querySelector('[data-part=change-totals]').innerText,
            groups: groups.map(g => [g.dataset.kind, g.querySelector('.fg-label').innerText, g.dataset.files, g.open]),
            rows: p.querySelectorAll('details.dfile2').length, lines: p.querySelectorAll('.dlines').length,
            filesTop: files.top, filesBottom: files.bottom, tabsTop: tabs.getBoundingClientRect().top, height: innerHeight,
            approval: [...p.querySelectorAll('""" + APPROVAL_PARTS + """')].map(e => e.id || e.dataset.part || e.className),
            heading: (h => h && [h.textContent, h.className, h.getBoundingClientRect().width <= 1])(p.querySelector('[data-part=change-files] > h2')),
            words: /Approve|Publish|I have read/.test(p.innerText),
            overflow: document.documentElement.scrollWidth > innerWidth + 1};""")
        if SHOTS.parts:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"files-150-files-{size}-standin.png")
            page.screenshot(SHOTS / f"files-150-files-{size}-full-standin.png", width=SIZES[size][0])
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["selected"] == "true"
    assert got["totals"].startswith("150 files"), got["totals"]
    kinds = [g[0] for g in got["groups"]]
    # Source by folder first (the five largest folders, then the other four as one), then the rest.
    assert kinds == ["source"] * 6 + ["tests", "docs", "config", "generated"], got["groups"]
    labels = [g[1] for g in got["groups"]]
    assert labels[:5] == ["Source · api/", "Source · app/", "Source · core/", "Source · lib/", "Source · web/"], labels
    assert labels[5] == "Source · other folders (4)", labels
    files = {g[1]: int(g[2]) for g in got["groups"]}
    assert files["Tests"] == 25 and files["Generated and lock files"] == 7 and files["Configuration"] == 8
    assert files["Documentation"] == 10 and files["Source · web/"] == 10 and sum(files.values()) == 150, files
    # Folded: no group open, no file row built, no diff line drawn.
    assert not any(g[3] for g in got["groups"]) and got["rows"] == 0 and got["lines"] == 0, got
    # The folded list of 150 files fits one screen, from its heading to its last group line.
    assert got["filesBottom"] - got["filesTop"] <= got["height"] * (0.6 if size == "desktop" else 1), got
    # The tab names the list: its heading is for screen readers only, not shown.
    assert got["heading"] == ["Files", "sr-only", True], got["heading"]
    # Nothing about approval or publishing on Files.
    assert got["approval"] == [] and not got["words"] and not got["overflow"], got


# At desktop and phone sizes, the Approve tab holds its sections (Candidate, Destination and
# action, message, Verification, Final approval): the candidate's areas, totals, identity and
# review line, then the one approve control, and no file list; the criterion not verified is
# listed under Verification with its own acknowledgement and nothing of Review's per-criterion list; its "Read
# the files" opens Files; the tab carries the attention dot.
@pytest.mark.parametrize("size", list(SIZES))
def test_the_approve_tab_holds_the_candidate_destination_message_and_approval_and_no_files(tabs_ui, tmp_path, size):
    page = _page(tabs_ui, tmp_path, size, "/#run/run-1/approve")
    try:
        page.js(OPEN_TABS)
        got = page.js("""
          const p = document.getElementById('panel-approve');
          const after = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
          const approve = document.querySelectorAll('#approve'), dec = p.querySelector('[data-part=approve-decision]');
          const rows = [...p.querySelectorAll('[data-part=approve-destination] > .apv-row')];
          const out = {
            selected: document.getElementById('tab-approve').getAttribute('aria-selected'),
            dot: !!document.querySelector('#tab-approve [data-part=tab-attention]'),
            otherDots: document.querySelectorAll('[role=tab]:not(#tab-approve) [data-part=tab-attention]').length,
            sections: [...p.querySelectorAll('section.apv > h2')].map(h => h.textContent),
            areas: p.querySelector('[data-part=change-areas]').innerText,
            totals: p.querySelector('[data-part=change-totals]').innerText,
            candidate: !!p.querySelector('[data-part=approve-candidate] [data-part=cand-line]'),
            review: !!p.querySelector('[data-part=approve-candidate] [data-part=to-review]'),
            tests: (p.querySelector('[data-part=approve-candidate] [data-part=approve-tests]') || {}).innerText,
            acceptance: p.querySelector('[data-part=approve-acceptance]').hidden ? '' : p.querySelector('[data-part=approve-acceptance]').innerText,
            criteriaList: p.querySelectorAll('[data-part=change-criteria], [data-part=change-summary], [data-part=builder-notes]').length,
            needs: [...p.querySelectorAll('[data-part=approve-exceptions] li[data-criterion]')].map(li => [li.dataset.criterion, li.dataset.class]),
            exceptions: (p.querySelector('[data-part=approve-exceptions] h2') || {}).textContent || '',
            ack: !!document.getElementById('ack-incomplete'), disabled: approve[0].disabled,
            approves: approve.length, inApprove: approve.length === 1 && dec.contains(approve[0]),
            reviewAboveApprove: after(p.querySelector('[data-part=approve-candidate]'), approve[0]),
            files: [...p.querySelectorAll('""" + FILE_PARTS + """')].length,
            // Where each Destination value starts, by label.
            columns: Object.fromEntries(rows.map(r => [r.querySelector('.k').textContent, Math.round(r.querySelector('.v').getBoundingClientRect().left)])),
            stacked: rows.every(r => r.querySelector('.v').getBoundingClientRect().top > r.querySelector('.k').getBoundingClientRect().bottom - 1),
            overflow: document.documentElement.scrollWidth > innerWidth + 1};
          p.querySelector('[data-part=to-files]').click();
          out.toFiles = [location.hash, document.getElementById('panel-files').hidden, document.getElementById('panel-approve').hidden];
          return out;""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["selected"] == "true" and got["dot"] and got["otherDots"] == 0, got
    assert got["sections"] == ["Candidate", "Destination and action", "Commit message and pull request",
                               "1 criterion needs verification", "Final approval"], got["sections"]
    assert "Tests: 25 files (25 new)" in got["areas"], got["areas"]
    assert got["totals"].startswith("150 files") and "Read the files" in got["totals"], got["totals"]
    assert got["candidate"] and got["review"], got
    # The tests in one line, from the recorded command and counts.
    assert got["tests"].startswith("Tests passed: python -m pytest -q · 10 passed, 0 failed."), got["tests"]
    # The acceptance status is said once: by the Verification section while a criterion needs it,
    # not also as a line in Candidate; Review's per-criterion list is not repeated here.
    assert got["acceptance"] == "" and got["exceptions"] == "1 criterion needs verification", got
    assert got["criteriaList"] == 0, got
    # The one criterion not verified is named in the approval, with its own acknowledgement.
    assert got["needs"] == [["AC4", "unverified"]] and got["ack"] and got["disabled"], got
    assert got["approves"] == 1 and got["inApprove"] and got["reviewAboveApprove"], got
    assert got["files"] == 0 and not got["overflow"], got
    cols = got["columns"]
    assert {"Repository", "Base branch", "Action", "Feature branch"} <= set(cols), cols
    if size == "desktop":
        # One value column for every Destination row.
        assert len(set(cols.values())) == 1, cols
    else:
        # A phone stacks each label above its value.
        assert got["stacked"], got
    assert got["toFiles"] == ["#run/run-1/files", False, True], got


# An old Changes address of a run with something to approve opens its Approve tab and
# replaces the address; Files stays reachable.
def test_an_old_changes_address_opens_the_approve_tab(tabs_ui, tmp_path):
    page = _page(tabs_ui, tmp_path, "desktop", "/#run/run-1/changes")
    try:
        page.js(OPEN_TABS)
        got = page.js("""return {hash: location.hash,
            selected: document.querySelector('[role=tab][aria-selected=true]').id,
            shown: [...document.querySelectorAll('[role=tabpanel]')].filter(p => !p.hidden).map(p => p.id),
            tabs: [...document.querySelectorAll('[role=tab]')].map(t => t.id)};""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["hash"] == "#run/run-1/approve" and got["selected"] == "tab-approve", got
    assert got["shown"] == ["panel-approve"], got
    assert got["tabs"] == ["tab-activity", "tab-board", "tab-files", "tab-review", "tab-approve", "tab-graph"], got


# A finished run with a candidate and nothing to approve (its final checks sent it back)
# has no Approve tab: it opens on Files, and its old Changes and Approve addresses open
# Files.
def test_a_run_with_nothing_to_approve_has_no_approve_tab(tabs_ui, tmp_path):
    from harness.record import events

    run1 = tabs_ui["run_dir"]
    run2 = run1.parent / "run-2"
    copy = tmp_path / "copies" / "widgets"
    base_sha = _git(copy, "rev-parse", "HEAD")
    af.write(run2, af.run_start(objective="Fix totals"),
             events.WorkingCopy(path=str(copy), origin=str(copy), base_sha=base_sha, reused=False),
             af.round_start(1), af.build(round=1, branch="harness/run-1/aaaaaaaaaa", files=["src/app.py"]),
             af.outcome("escalated_round_cap"), af.run_end())
    page = _page(tabs_ui, tmp_path, "desktop", "/#run/run-2")
    try:
        seen = {}
        for tail in ("", "/changes", "/approve", "/files"):
            page.js(f"location.hash = '#run/run-2{tail}'; await new Promise(r => setTimeout(r, 50)); location.reload(); return 1")
            seen[tail] = page.js("""await until(() => document.querySelector('[role=tab][aria-selected=true]')
                && document.querySelector('#panel-files [data-part=change-files]'), 30000);
              await new Promise(r => setTimeout(r, 300));
              return {hash: location.hash, selected: document.querySelector('[role=tab][aria-selected=true]').id,
                tabs: [...document.querySelectorAll('[role=tab]')].map(t => t.id),
                approve: [!!document.getElementById('panel-approve'), document.querySelectorAll('#approve, .publish').length],
                files: document.getElementById('panel-files').innerText};""")
        assert not page.errors, page.errors
    finally:
        page.close()
    for tail, got in seen.items():
        assert got["hash"] == "#run/run-2/files" and got["selected"] == "tab-files", (tail, got)
        assert got["tabs"] == ["tab-activity", "tab-board", "tab-files", "tab-review", "tab-graph"], (tail, got)
        assert got["approve"] == [False, 0] and "Files" in got["files"], (tail, got)  # the screen-reader heading


# Expand all opens group lists only, an open group shows ten files and "Show N more", a
# file's diff is built when opened, a group's own Expand all opens its files, and the
# path filter matches across groups and hides groups without matches.
def test_files_open_on_demand_filter_and_expand(tabs_ui, tmp_path):
    page = _page(tabs_ui, tmp_path, "desktop", "/#run/run-1/files")
    try:
        page.js(OPEN_TABS)
        got = page.js("""
          const p = document.getElementById('panel-files'), out = {};
          const group = k => p.querySelector('[data-part=file-group][data-kind=' + k + ']');
          const wait = () => new Promise(r => setTimeout(r, 120));
          // Expand all in a large change: every group's list, no diff.
          document.getElementById('diff-expand-all').click(); await wait();
          out.expanded = [p.querySelectorAll('[data-part=file-group][open]').length, p.querySelectorAll('details.dfile2[open]').length,
                          p.querySelectorAll('.dlines').length];
          // An open group shows its first ten files and "Show N more".
          const t = group('tests');
          out.first = [t.querySelectorAll('details.dfile2').length, (t.querySelector('[data-part=group-more]') || {}).textContent];
          document.getElementById('diff-collapse-all').click(); await wait();
          out.collapsed = [p.querySelectorAll('[data-part=file-group][open]').length, p.querySelectorAll('details.dfile2[open]').length];
          t.open = true; await wait();
          t.querySelector('[data-part=group-more]').click(); await wait();
          out.all = t.querySelectorAll('details.dfile2').length;
          // A file's lines are built only when it is opened, as the inline diff with line numbers.
          const f = t.querySelector('details.dfile2');
          out.before = !!f.querySelector('.dlines');
          f.open = true; await wait();
          out.after = [!!f.querySelector('.dlines'), f.querySelectorAll('.dl.dadd').length > 0, f.querySelectorAll('.ln').length > 0];
          out.others = t.querySelectorAll('.dlines').length;
          // Per group: expand all of its files.
          t.querySelector('[data-part=group-expand-all]').click(); await wait();
          out.groupAll = [t.querySelectorAll('details.dfile2[open]').length, t.querySelectorAll('.dlines').length,
                          p.querySelectorAll('[data-part=file-group]:not([data-kind=tests]) .dlines').length];
          t.querySelector('[data-part=group-collapse-all]').click(); await wait();
          out.groupNone = t.querySelectorAll('details.dfile2[open]').length;
          // The filter: by path, across groups; a group with no match is hidden.
          const q = document.getElementById('file-filter');
          q.value = 'mod_cli_'; q.dispatchEvent(new Event('input')); await wait();
          out.filter = [...p.querySelectorAll('[data-part=file-group]')].filter(g => !g.hidden).map(g =>
            [g.querySelector('.fg-label').innerText, g.querySelector('.fg-count').innerText, g.open,
             [...g.querySelectorAll('details.dfile2')].filter(d => d.offsetParent).map(d => d.dataset.path)]);
          out.found = p.querySelector('[data-part=file-filter-result]').innerText;
          q.value = 'no-such-file'; q.dispatchEvent(new Event('input')); await wait();
          out.none = [p.querySelector('[data-part=file-filter-result]').innerText,
                      [...p.querySelectorAll('[data-part=file-group]')].filter(g => !g.hidden).length];
          q.value = ''; q.dispatchEvent(new Event('input')); await wait();
          out.cleared = [...p.querySelectorAll('[data-part=file-group]')].filter(g => !g.hidden).length;
          return out;""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["expanded"] == [10, 0, 0], got
    assert got["first"] == [10, "Show 15 more"], got
    assert got["collapsed"] == [0, 0], got
    assert got["all"] == 25 and got["before"] is False and got["after"] == [True, True, True], got
    assert got["others"] == 1, got
    assert got["groupAll"] == [25, 25, 0] and got["groupNone"] == 0, got
    [(label, count, opened, paths)] = got["filter"]
    assert label == "Source · other folders (4)" and count == "4 of 11 files match" and opened, got["filter"]
    assert sorted(paths) == sorted(f for f in FILES if "mod_cli_" in f), paths
    assert got["found"] == "4 files match “mod_cli_”", got["found"]
    assert got["none"] == ["No file matches “no-such-file”", 0] and got["cleared"] == 10, got


# A file beyond the diff preview (DIFF_CAP lowered) is marked "Not in the preview" and
# read when opened, the totals warn the preview is incomplete, and the earlier
# candidate's Expand all opens its one file.
def test_a_small_change_expands_every_file_and_a_file_past_the_preview_is_read_when_opened(tabs_ui, tmp_path, monkeypatch):
    # The preview holds only the first files of the patch; the rest are read when opened.
    monkeypatch.setattr(tabs_ui["server"], "DIFF_CAP", 2500)
    page = _page(tabs_ui, tmp_path, "desktop", "/#run/run-1/files")
    try:
        page.js(OPEN_TABS)
        got = page.js("""
          const p = document.getElementById('panel-files');
          const g = p.querySelector('[data-part=file-group][data-kind=generated]'); g.open = true;
          await new Promise(r => setTimeout(r, 100));
          const f = [...g.querySelectorAll('details.dfile2')].find(d => d.dataset.path === 'yarn.lock');
          const kind = f.querySelector('.dkind').textContent;
          f.open = true;
          await until(() => f.querySelector('.dlines'), 20000);
          // Round 1's candidate: one file, its own diff; Expand all there opens the file itself.
          const ec = p.querySelector('[data-part=earlier-candidate]'); ec.open = true;
          await until(() => ec.querySelector('[data-part=file-group]'), 20000);
          ec.querySelector('[id$=diff-expand-all]').click();
          await until(() => ec.querySelector('.dlines'), 20000);
          return {kind, text: f.querySelector('.dlines').innerText, warn: p.querySelector('[data-part=change-totals-slot]').innerText,
                  ec: [ec.querySelector('summary').innerText, ec.querySelectorAll('details.dfile2[open]').length,
                       ec.querySelector('.dlines').innerText], approves: document.querySelectorAll('#panel-approve #approve').length,
                  files: [...p.querySelectorAll('#approve, .publish')].length};""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["kind"] == "Not in the preview" and "yarn.lock" in got["text"], got
    assert "incomplete" in got["warn"], got["warn"]
    assert got["ec"][0].startswith("Round 1") and "Blocked by review" in got["ec"][0] and got["ec"][1] == 1, got
    assert "return sum(xs) - 1" in got["ec"][2] and got["approves"] == 1 and got["files"] == 0, got


REVIEW = """await until(() => document.querySelector('#panel-review [data-part=review-checklist]'), 30000);
  const p = document.getElementById('panel-review');
  // The five sections start folded; opened here to measure their rows.
  const folded = [...p.querySelectorAll(':scope > [data-part=review-checklist] > details.rv-sec')].every(d => !d.open);
  for (const d of p.querySelectorAll(':scope > [data-part=review-checklist] > details.rv-sec')) d.open = true;
  const items = [...p.querySelectorAll(':scope > [data-part=review-checklist] .ck-item')];
  const lh = el => parseFloat(getComputedStyle(el).lineHeight) || 20;
  return {
    verdict: [p.querySelector('[data-part=review-verdict]').dataset.verdict, p.querySelector('[data-part=review-verdict]').innerText],
    outstanding: (p.querySelector('[data-row=outstanding] dd') || {}).innerText || '',
    candidate: p.querySelector(':scope > [data-part=review-checklist]').dataset.candidate,
    items: items.map(i => [i.dataset.part, i.dataset.key || '', i.dataset.state, i.querySelector('.ck-head').innerText]),
    heads: items.map(i => i.querySelector('.ck-head').getBoundingClientRect().height / lh(i.querySelector('.ck-head'))),
    folded, detailsOpen: p.querySelectorAll(':scope > [data-part=review-checklist] details.ck-more[open]').length,
    bodiesShown: [...p.querySelectorAll('.ck-body')].filter(b => !b.hidden).length,
    earlier: [p.querySelector('[data-part=earlier-rounds]').open, p.querySelectorAll('[data-part=earlier-round]').length,
              p.querySelectorAll('[data-part=earlier-round] [data-part=review-checklist]').length],
    completeness: [document.querySelectorAll('[data-part=completeness]').length,
                   !!p.querySelector('[data-part=completeness]'),
                   !!document.querySelector('[data-part=run-summary] [data-part=completeness]')],
    selected: document.getElementById('tab-review').getAttribute('aria-selected')};"""


# Review shows the final candidate's verdict (ready only as incomplete), one line per
# criterion, review and check with Details folded, earlier rounds folded and drawn only
# when opened, and Completeness once; round 1's block shows its reproduced witness.
@pytest.mark.parametrize("size", list(SIZES))
def test_review_is_a_checklist_of_the_final_candidate(tabs_ui, tmp_path, size):
    page = _page(tabs_ui, tmp_path, size, "/#run/run-1/review")
    try:
        got = page.js(REVIEW)
        earlier = page.js("""const d = document.querySelector('[data-part=earlier-rounds]'); d.open = true;
          const r = d.querySelector('[data-part=earlier-round]'); r.open = true;
          await until(() => r.querySelector('[data-part=review-checklist]'), 5000);
          const tc = r.querySelector('[data-part=tests-check] [data-part=test-command]');
          const b = r.querySelector('[data-part=review-check][data-key=architecture_reviewer]');
          b.querySelector('details.ck-more').open = true; await new Promise(r => setTimeout(r, 50));
          return [r.querySelector('[data-part=review-checklist]').dataset.candidate, b.dataset.state, b.dataset.witness,
                  b.querySelector('.ck-head').innerText, b.querySelector('.ck-line').innerText,
                  !!b.querySelector('.ck-body [data-part=finding]'), b.querySelector('.ck-body').hidden,
                  tc ? tc.innerText : null];""")
        got["classes"] = page.js("const lv = await api('/api/run/run-1/live');"
                                 " return lv.evidence.criteria.map(c => [c.id, c.class_label])")
        tests = page.js("""const p = document.getElementById('panel-review');
          const t = p.querySelector(':scope > [data-part=review-checklist] [data-part=tests-check]');
          t.querySelector('details.ck-more').open = true; await new Promise(r => setTimeout(r, 50));
          return [t.querySelector('.ck-head').innerText, t.querySelector('[data-part=test-command]').innerText,
                  [...t.querySelectorAll('[data-part=test-provenance] dt')].map(x => x.innerText),
                  [...t.querySelectorAll('[data-part=test-provenance] dd')].map(x => x.innerText)];""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["selected"] == "true"
    # Ready, yet one criterion is not shown met: Review says the review's state and what is
    # outstanding (approval and its acknowledgement are the Approve tab's).
    assert got["verdict"][0] == "ready" and got["verdict"][1].startswith("Review complete: "), got["verdict"]
    assert "AC4 needs verification (unverified)" in got["outstanding"], got
    assert got["candidate"] == "r2:candidate-a", got
    parts = [(i[0], i[1], i[2]) for i in got["items"]]
    # Not covered is unverified (no evidence), never failed.
    assert parts[:4] == [("criterion", "AC1", "passed"), ("criterion", "AC2", "passed"),
                         ("criterion", "AC3", "passed"), ("criterion", "AC4", "warning")], parts
    heads = {i[1]: i[3] for i in got["items"]}
    # The word is the acceptance class the Approve tab counts (verified), not the kind of evidence:
    # each criterion's Review word is its evidence row's class (the server's acceptance_class).
    assert heads["AC4"].startswith("AC4: unverified") and heads["AC1"].startswith("AC1: verified"), heads
    for cid, label in got["classes"]:
        assert heads[cid].startswith(f"{cid}: {label.lower()}"), (cid, label, heads[cid])
    reviews = [(i[1], i[2]) for i in got["items"] if i[0] == "review-check"]
    assert reviews == [("security_reviewer", "passed"), ("architecture_reviewer", "passed")], reviews
    assert any(i[0] == "final-checks" and i[2] == "passed" for i in got["items"]), got["items"]
    # One line per item other than a criterion (two at most on a phone); a criterion's text is
    # never cut, so it wraps.
    assert any(i[0] == "tests-check" for i in got["items"]), got
    others = [h for i, h in zip(got["items"], got["heads"]) if i[0] != "criterion"]
    assert max(others) <= (1.5 if size == "desktop" else 2.5), got["heads"]
    # Details folded; earlier rounds folded and not drawn until opened.
    assert got["folded"] and got["detailsOpen"] == 0 and got["bodiesShown"] == 0, got
    assert got["earlier"] == [False, 1, 0], got
    # Completeness once, in Review, not in the run header.
    assert got["completeness"] == [1, True, False], got
    # Round 1's own checklist: the block, its witness reproduced, its finding in Details.
    assert earlier[:3] == ["r1:candidate-a", "failed", "reproduced"], earlier
    assert earlier[3].startswith("Architecture reviewer: blocked") or earlier[3].endswith("blocked"), earlier
    assert "witness reproduced" in earlier[4] and earlier[5] and earlier[6] is False, earlier
    # The tests' row says the recorded command and counts; its Details the exit status, the
    # candidate and the log; round 1's record has none, so it says so.
    assert tests[0] == "Tests passed" and tests[1] == "python -m pytest -q · 10 passed, 0 failed.", tests
    facts = dict(zip(tests[2], tests[3]))
    assert facts["Exit status"] == "0" and facts["Evidence"] == "check_logs.jsonl#rr-000000000000", facts
    assert facts["Candidate"].startswith("candidate-a · commit ffffffffffff"), facts
    assert earlier[7] == "Test command not recorded.", earlier


# The tablist names and controls the five panels, the verdict link opens Review, arrow
# keys move between tabs, an Activity review entry opens its Review item expanded, and
# each route survives a reload (the old Changes route opening Approve).
def test_routes_tablist_and_links_between_tabs(tabs_ui, tmp_path):
    page = _page(tabs_ui, tmp_path, "desktop", "/#run/run-1/approve")
    try:
        page.js(OPEN_TABS)
        got = page.js("""
          const tabs = [...document.querySelectorAll('[role=tablist] [role=tab]')];
          const out = {tabs: tabs.map(t => [t.id, t.textContent, t.getAttribute('aria-controls'), t.getAttribute('aria-selected')]),
                       panels: [...document.querySelectorAll('[role=tabpanel]')].map(p => [p.id, p.hidden])};
          // The verdict line's link opens Review; the route follows.
          document.querySelector('[data-part=to-review]').click();
          out.toReview = [location.hash, document.getElementById('panel-review').hidden, document.activeElement.id];
          // Arrow keys move along the tablist.
          document.getElementById('tab-review').dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowLeft', bubbles: true}));
          out.left = [location.hash, document.activeElement.id];
          // Activity -> Review: a reviewer's entry opens its checklist item, its Details open.
          selectTab('activity');
          // Round 2's design review (the last one in the timeline).
          const op = [...document.querySelectorAll('[data-part=activity-step]')].reverse().find(b => /Architecture reviewer|architecture/i.test(b.innerText));
          op.click();
          await until(() => document.querySelector('[data-part=show-in-review]'), 5000);
          const link = document.querySelector('[data-part=show-in-review]'); out.ref = link.dataset.ref; link.click();
          await new Promise(r => setTimeout(r, 300));
          const item = document.querySelector('#panel-review [data-ref="' + out.ref + '"]');
          out.revealed = [location.hash, !!item, item && item.querySelector('details.ck-more').open,
                          item && !item.querySelector('.ck-body').hidden];
          return out;""")
        routes = {}
        for tail, want in (("review", "review"), ("files", "files"), ("approve", "approve"),
                           ("changes", "approve"), ("graph", "graph"), ("activity", "activity")):
            page.js(f"location.hash = '#run/run-1/{tail}'; await new Promise(r => setTimeout(r, 50)); location.reload(); return 1")
            routes[tail] = page.js("""await until(() => document.querySelector('[role=tab][aria-selected=true]'), 30000);
              return document.querySelector('[role=tab][aria-selected=true]').id""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert [t[1] for t in got["tabs"]] == ["Activity", "Board", "Files", "Review", "Approve", "Graph"], got["tabs"]
    assert [t[2] for t in got["tabs"]] == ["panel-activity", "panel-board", "panel-files", "panel-review",
                                          "panel-approve", "panel-graph"]
    assert got["panels"] == [["panel-activity", True], ["panel-board", True], ["panel-files", True],
                             ["panel-review", True], ["panel-approve", False], ["panel-graph", True]]
    assert got["toReview"] == ["#run/run-1/review", False, "tab-review"], got
    assert got["left"] == ["#run/run-1/files", "tab-files"], got
    assert got["ref"] == "review:2:architecture_reviewer", got
    assert got["revealed"] == ["#run/run-1/review", True, True, True], got
    assert routes == {k: "tab-" + v for k, v in (("review", "review"), ("files", "files"), ("approve", "approve"),
                                                 ("changes", "approve"), ("graph", "graph"), ("activity", "activity"))}, routes


# The fixture's live view has the shape the page tests rely on: round 1 blocked, round 2
# selected and focused, AC4 incomplete.
def test_the_live_view_of_the_fixture_is_what_the_page_reads(tabs_ui):
    from tests.support.github_world import get

    lv = get(tabs_ui, "/api/run/run-1/live")
    assert [(c["key"], c["state"]) for c in lv["candidates"]] == [("r1:candidate-a", "blocked"), ("r2:candidate-a", "selected")]
    assert lv["focus"] == "r2:candidate-a" and json.dumps(lv["completeness"]["incomplete"]) == '["AC4"]'



# A candidate built by an earlier run of the lineage takes its builder's account from
# that build run's own record, labelled with where it was built; outside the lineage or
# without an answer nothing is said.
def test_a_taken_up_candidates_account_is_its_build_runs_own(tmp_path):
    from harness.ui import reader, taken_up_said
    from tests.github.test_taken_up_candidate_publish import lineage_world

    w = lineage_world(tmp_path)
    run0 = w["run_dir"].parent / "run-0"

    # Returns a span row of run-0's builder answer for round rnd saying text.
    def said(rnd, text):
        return af.span_row(run_id="run-0", span_id=f"{rnd:016x}", role="builder", builder_id="builder-x",
                           candidate_id="candidate-a", round=rnd, model="anthropic/claude-x",
                           response=json.dumps({"implemented": True, "what_changed": text, "test_added": ""}))
    (run0 / "spans.jsonl").write_text("".join(json.dumps(r) + "\n" for r in (
        said(6, "Round six's account."), said(7, "total() now sums the numbers."))))
    [c] = reader.live_view(w["run_dir"])["candidates"]
    assert c["built_in"] == "run-0", c
    assert c["builder_said"]["what_changed"] == "total() now sums the numbers.", c["builder_said"]
    assert c["builder_said"]["built_in"] == "run-0" and c["builder_said"]["round"] == 7
    # Not in the lineage, or no answer of that build: nothing is said.
    assert taken_up_said.builder_said(w["run_dir"], "run-9", "builder-x", "candidate-a", 7) is None
    assert taken_up_said.builder_said(w["run_dir"], "run-0", "builder-y", "candidate-a", 7) is None
    # A round with no answer of its own: the build's latest.
    assert taken_up_said.builder_said(w["run_dir"], "run-0", "builder-x", "candidate-a", 9)["round"] == 7


# One job per tab: the Approve tab's Candidate section of a multi-round candidate says what
# would be approved (areas, totals, identity, the review in one line; the criterion not verified
# is Verification's, not repeated here) and does not repeat Review's per-criterion list or a
# round's builder notes (Review and Activity have them).
def test_the_candidate_section_says_what_would_be_approved_and_repeats_no_review(tabs_ui, tmp_path):
    page = _page(tabs_ui, tmp_path, "desktop", "/#run/run-1/approve")
    try:
        page.js(OPEN_TABS)
        got = page.js("""
          const s = document.querySelector('#panel-approve [data-part=approve-candidate]');
          return {text: document.getElementById('panel-approve').innerText, areas: !!s.querySelector('[data-part=change-areas]'),
                  parts: [...s.querySelectorAll('[data-part]')].map(e => e.dataset.part),
                  acceptance: s.querySelector('[data-part=approve-acceptance]').innerText,
                  exceptions: !!document.querySelector('#panel-approve [data-part=approve-exceptions]')};""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["areas"] and got["acceptance"] == "" and got["exceptions"], got
    assert {"cand-line", "change-areas", "change-totals", "approve-review", "approve-acceptance"} <= set(got["parts"]), got["parts"]
    for gone in ("change-criteria", "builder-notes", "change-documentation"):
        assert gone not in got["parts"], (gone, got["parts"])
    assert ROUND2_SAID not in got["text"] and "Shown to meet" not in got["text"], got["text"]
