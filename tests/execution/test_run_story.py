# tests/execution/test_run_story.py
# Purpose: Checks what the run page is told about real walkthrough runs (candidates, rounds,
#   milestones, timeline, team catalogue, on-request tool output, records and diffs) and how
#   the page shows it in a real browser.
# Used by: pytest (scripts/run_tests.py collects it); tests/execution/test_run_endings.py
#   imports prepared and view; tests/planning/test_lead_profiles.py imports prepared.
# The walkthrough scenario (scripts/demo_walkthrough.py: scripted agents, a stand-in GitHub)
# is driven through the server calls the page makes, once for the module: the two-round
# run, a blocked one and a stopped one. The walkthrough's other runs are checked in
# tests/execution/test_run_endings.py.

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from harness.models import TOOL_LESS_ROLES
from harness.runtime import confine, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
# The runs are real: sandboxed children, confined, the target's own suite.
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
XDG = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")


# Generator behind module fixtures: starts a stand-in walkthrough UI in a fresh data
# directory with the journey and demo switches pinned to their current values, prepares
# the given `lanes` of scripts/demo_walkthrough.py, and stops runs and server afterwards.
# Yields: the UI dict plus "runs" (lane name to run id) and "env" (its XDG directories).
def prepared(tmp_path_factory, lanes):
    import sys

    from harness.github import client as gh_client
    from tests.support import standin

    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    data = tmp_path_factory.mktemp("walkthrough")
    switches = standin.switches_dir("story", data.name)
    with pytest.MonkeyPatch.context() as mp:
        import os
        for name in (*XDG, "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER",
                     "HASKAP_JOURNEY_BARE", "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_BLOCK",
                     "HASKAP_JOURNEY_SPEC_HOLD", "HASKAP_JOURNEY_SPEC_FAIL", "HASKAP_JOURNEY_AUTH_FAIL",
                     "HASKAP_JOURNEY_PUBLISH_FAIL", "HASKAP_DEMO_CAREFUL", "HASKAP_DEMO_LARGE", "HASKAP_DEMO_DELAY"):
            mp.setenv(name, os.environ.get(name, ""))
        mp.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
        ui = standin.start_ui(data, switches, scenario="walkthrough")
        ui["switches"] = switches
        env = {k: os.environ[k] for k in XDG}
        try:
            runs = demo_walkthrough.prepare(ui["state"], ui, lanes=lanes)
            yield {**ui, "runs": runs, "env": env}
        finally:
            standin.stop_runs(ui)
            ui["httpd"].shutdown()
            ui["httpd"].server_close()
            shutil.rmtree(switches, ignore_errors=True)


# Provides the walkthrough UI with its ready, blocked and stopped runs; module-scoped.
@pytest.fixture(scope="module")
def walkthrough(tmp_path_factory):
    yield from prepared(tmp_path_factory, ("ready", "blocked", "stopped"))


# Provides the walkthrough with this test's XDG variables pointed at its directories;
# function scope.
@pytest.fixture
def walk(walkthrough, monkeypatch):
    # The suite gives every test its own state directory; these runs'
    # publication records are in the walkthrough's.
    for k, v in walkthrough["env"].items():
        monkeypatch.setenv(k, v)
    return walkthrough


# Returns: reader.live_view of the walkthrough run for lane `name`.
def view(walk, name):
    from harness.ui import reader
    return reader.live_view(walk["state"].runs_root / walk["runs"][name])


# ------------------------------------------------------------------ the team

# The team catalogue matches the engine: no model in a profile, tool-less roles with at most
# web tools, one Builder profile with up to two instances, honest access text, the expected
# parts, and no overclaiming words.
def test_the_catalogue_offers_what_the_engine_runs(walk):
    state = walk["state"]
    t = state.team("trial")
    prof = {p["id"]: p for p in t["profiles"]}
    for p in prof.values():
        assert "model" not in p, "which model runs a role is the person's saved profile"
        if p["role"] in {r.value for r in TOOL_LESS_ROLES}:
            # No shell or files: at most the web tools its profile declares.
            assert set(p["tool_ids"]) <= {"finish", "web_search", "fetch_url"}, p["id"]
            assert p["tools"] == "None" or p["id"] == "research", p["id"]
    # One Builder profile, with one or two instances.
    assert [p["id"] for p in t["profiles"] if p["role"] == "builder"] == ["builder"]
    assert prof["builder"]["instances"]["max"] == 2
    assert prof["builder"]["authority"] != "None", "it edits files and runs commands"
    for rid in ("reviewer-security", "reviewer-architecture"):
        assert prof[rid]["part"] == "team"
    for rid in ("builder", "reviewer-security", "reviewer-architecture"):
        assert "Its shell reads only its own place" in prof[rid]["access"], prof[rid]["access"]
    assert prof["planner"]["part"] == "unused" and prof["spec"]["part"] == "before"
    assert {p["part"] for p in t["profiles"]} == {"team", "auto", "before", "unused", "other"}
    words = str(t).lower()
    for claim in ("best", "smarter", "higher quality", "recommended", "blind to each other",
                  "never confer", "twice", "cannot read files that hold secrets"):
        assert claim not in words, claim


# The catalogue's Builder instance count follows the `builders` parameter (2 or 1).
def test_a_second_builder_in_the_catalogue_follows_the_parameters(walk):
    state = walk["state"]
    params = state.setup("", 2)["parameters"]
    two = {p["id"]: p for p in state.team("trial", params)["profiles"]}
    one = {p["id"]: p for p in state.team("trial", {**params, "builders": 1})["profiles"]}
    assert two["builder"]["instances"]["count"] == 2 and one["builder"]["instances"]["count"] == 1


# ------------------------------------------------------- the two-round run

# In the two-round run, four distinct candidates and two rounds: round one revised with each
# candidate kept out for a stated reason, one round-two candidate selected with the final
# checks, and each candidate reviewed by both reviewers.
def test_the_selected_change_and_the_rounds_are_unambiguous(walk):
    lv = view(walk, "ready")
    cands = lv["candidates"]
    assert len(cands) == 4 and len({c["key"] for c in cands}) == 4
    assert [r["number"] for r in lv["rounds"]] == [1, 2]
    assert lv["rounds"][0]["action"] == "revise" and not lv["rounds"][0]["selected"]
    # Round one's candidates were each kept from selection, and each says
    # why: a failed required check is not "blocked" and not "not selected".
    r1 = [c for c in cands if c["round"] == 1]
    assert {c["state"] for c in r1} <= {"blocked", "failed_check"} and all(c["reasons"] for c in r1)
    assert any(r.startswith("review:") for c in r1 for r in c["reasons"])
    selected = [c for c in cands if c["state"] == "selected"]
    assert len(selected) == 1 and selected[0]["round"] == 2
    assert lv["focus"] == selected[0]["key"] == lv["rounds"][1]["selected"]
    # The final checks are the selected change's alone.
    assert selected[0]["gate"] is not None
    assert all(c["gate"] is None for c in cands if c is not selected[0])
    # Every review belongs to one change in one round.
    for c in cands:
        assert {r["role"] for r in c["reviews"]} == {"security_reviewer", "architecture_reviewer"}
    block = next(r for c in cands if c["round"] == 1 for r in c["reviews"] if r["verdict"] == "block")
    assert block["reasoning"] and block["findings"]


# The two-round run's milestones carry plain states, waiting at approval.
def test_milestones_use_plain_states(walk):
    ms = {m["id"]: m["state"] for m in view(walk, "ready")["milestones"]}
    assert ms == {"task": "passed", "research": "passed", "round1": "done", "round2": "done",
                  "checks": "passed", "approval": "waiting", "publish": "not_started"}


# Timeline entries are unique, tool-less roles count no tool use, each review per change and
# round is its own entry, and tool entries carry only a summary, never output.
def test_the_timeline_keeps_each_operation_and_counts_real_tool_use(walk):
    lv = view(walk, "ready")
    tl = lv["timeline"]
    ids = [t["id"] for t in tl]
    assert len(ids) == len(set(ids))
    agents = [t for t in tl if t["kind"] == "agent"]
    # Research and the coordinator have no tools: finishing is not tool use.
    for t in agents:
        if t["role"] in {r.value for r in TOOL_LESS_ROLES}:
            assert t["tool_uses"] == 0 and t["tools"] == [], t["id"]
    # Retries and rounds are not merged: one review per change, per round.
    reviews = [(t["role"], t["candidate_id"], t["round"]) for t in agents if "reviewer" in t["role"]]
    assert len(reviews) == len(set(reviews)) == 8
    assert sum(t["role"] == "synthesizer" for t in agents) == 2
    # The page is never sent tool output with the live view; only a summary.
    for t in agents:
        for tool in t["tools"]:
            assert set(tool) == {"tool", "summary", "ts", "span_id"}


# A terminal call's output is returned on request, capped at TOOL_OUTPUT_CHARS with the
# full length reported, an unknown span is an error, and redact hides an AWS access key.
def test_tool_output_is_shown_on_request_redacted_and_capped(walk, monkeypatch):
    from harness.ui import reader

    run_dir = walk["state"].runs_root / walk["runs"]["ready"]
    lv = reader.live_view(run_dir)
    span = next(tool["span_id"] for t in lv["timeline"] if t["kind"] == "agent"
                for tool in t["tools"] if tool["tool"] == "terminal")
    out = reader.tool_output(run_dir, span)
    assert out["tool"] == "terminal" and not out["truncated"]
    assert out["chars"] == len(out["output"])
    monkeypatch.setattr(reader, "TOOL_OUTPUT_CHARS", 5)
    cut = reader.tool_output(run_dir, span)
    assert cut["truncated"] and len(cut["output"]) == 5 and cut["chars"] > 5
    assert reader.tool_output(run_dir, "no-such-span") == {"error": "no such tool call in this run"}
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    assert key not in reader.redact(f"export AWS_ACCESS_KEY_ID={key}")


# The raw records of an operation are its own: an agent's spans (without tool output) for
# its candidate, a check's start and end events, and nothing or an error for unknown ids.
def test_raw_records_are_the_operations_own(walk):
    from harness.ui import reader

    run_dir = walk["state"].runs_root / walk["runs"]["ready"]
    tl = reader.live_view(run_dir)["timeline"]
    op = next(t for t in tl if t["kind"] == "agent" and t["role"] == "architecture_reviewer")
    rec = reader.records(run_dir, op["id"])
    assert rec["spans"] and all(s.get("candidate_id") == op["candidate_id"] for s in rec["spans"])
    assert all("tool_output" not in s for s in rec["spans"])
    chk = next(t for t in tl if t["kind"] == "check")
    events = [e["event"] for e in reader.records(run_dir, chk["id"])["audit"]]
    assert events == ["check_started", "check_ended"]
    assert reader.records(run_dir, "agent:nobody:::9:0")["spans"] == []
    assert "error" in reader.records(run_dir, "event:99999")


# A blocked candidate's branch diff can be read without changing any git ref, and the
# approval subject stays the publishable candidate.
def test_any_candidate_can_be_read_and_reading_changes_nothing(walk):
    state = walk["state"]
    run_dir = state.runs_root / walk["runs"]["ready"]
    lv = view(walk, "ready")
    other = next(c for c in lv["candidates"] if c["state"] == "blocked")
    repo = Path(state.config.repo_path)

    # Returns: the repository's `git for-each-ref` listing.
    def refs():
        return subprocess.run(["git", "-C", str(repo), "for-each-ref"], capture_output=True,
                              text=True, check=True).stdout

    before = refs()
    d = state.branch_diff(run_dir, other["branch"])
    assert d["read_only"] and "total_pages" in d["patch"]
    assert refs() == before
    # The approval subject is still the publishable candidate, not this one.
    assert state.run_diff(run_dir)["tip"] != d.get("tip")


# ------------------------------------------------------- the other endings

# In the stopped run only round one is interrupted; checks, approval and publish never
# started.
def test_a_stopped_run_did_not_interrupt_what_never_began(walk):
    ms = {m["id"]: m["state"] for m in view(walk, "stopped")["milestones"]}
    assert ms["round1"] == "interrupted"
    assert ms["checks"] == ms["approval"] == ms["publish"] == "not_started"


# The blocked run is escalated with nothing selected, every candidate blocked, the focus on
# the last one, and checks and approval not applicable.
def test_a_blocked_run_has_nothing_selected_and_says_why(walk):
    lv = view(walk, "blocked")
    assert lv["outcome"]["status"].startswith("escalated")
    # Nothing was selected; the page opens on the last change, which says it was blocked.
    assert not any(r["selected"] for r in lv["rounds"])
    assert lv["focus"] == lv["candidates"][-1]["key"]
    assert {c["state"] for c in lv["candidates"]} == {"blocked"}
    ms = {m["id"]: m["state"] for m in lv["milestones"]}
    assert ms["checks"] == ms["approval"] == "not_applicable"


# ------------------------------------------------------ in a real browser

# Opens a headless Chrome page signed in to the walkthrough UI and waits for the first view;
# skips without Chrome.
# Returns: the Page (the caller closes it).
def _browser(walk, tmp_path):
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    from tests.support import signin

    # Signed in, as every browser must be.
    page = Page(tmp_path / "chrome")
    signin.open_signed_in(page, walk)
    # Signed in and the first view drawn, before any navigation of ours.
    page.js("await until(() => document.querySelector('#side a[href^=\"#\"]')"
            " && view.kind === 'none' && document.getElementById('thread').childElementCount); return 1")
    return page


# Navigates the page to hash `frag` and waits up to 20 s for the selector `ready`.
def _go(page, frag, ready):
    page.js(f"location.hash = '{frag}'; await until(() => document.querySelector({ready!r}), 20000); return 1")


# Polled until what `sig()` reads is the same three times running (about a
# tenth of a second apart): the page has finished drawing and moving, read as
# a fact rather than assumed after a fixed delay.
STEADY = ("const steady = async (sig, ms = 10000) => { let last = null, same = 0;"
          " await until(async () => { await document.fonts.ready; const now = JSON.stringify(sig());"
          " same = now === last ? same + 1 : 0; last = now; return same >= 2; }, ms); };"
          " const layout = () => { const m = document.querySelector('main'), c = document.getElementById('chat');"
          " return [m.querySelectorAll('*').length, m.scrollWidth, m.scrollHeight, c.scrollTop,"
          " document.querySelectorAll('[aria-busy=true], .stale').length]; };")


# The Activity panel has no filters or Follow control, marks both rounds and problem rows,
# shows start and end times for agent work, and its inspector dialog takes focus and
# returns it to the entry on Escape.
@pytest.mark.browser
def test_activity_has_no_filters_marks_rounds_and_the_inspector_keeps_your_place(walk, tmp_path):
    page = _browser(walk, tmp_path)
    try:
        _go(page, "#run/" + walk["runs"]["ready"] + "/activity", "#panel-activity button[id^='op-']")
        out = page.js("""
            const controls = ['f-who', 'f-cand', 'f-round', 'f-problems', 'follow']
              .filter(id => document.getElementById(id));
            const rounds = [...document.querySelectorAll('#panel-activity li[id^="round-"]')].map(x => x.id);
            const rows = [...document.querySelectorAll('#panel-activity li[data-problem=true]')];
            const problems = rows.map(li => (li.querySelector('button [data-state]') || {dataset: {}}).dataset.state);
            // Work that took time: an agent's entry shows when it started and when it ended.
            const interval = [...document.querySelectorAll('#panel-activity button[data-kind=agent]')]
              .some(x => x.querySelectorAll('time').length === 2);
            const b = rows[0].querySelector('button[id^="op-"]');
            b.focus(); b.click();
            const dlg = await until(() => document.querySelector('.modal [role=dialog]'));
            // The dialog moves focus into itself once it is drawn.
            const inside = await until(() => dlg.contains(document.activeElement), 5000).then(() => true, () => false);
            document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
            await until(() => !document.querySelector('.modal'));
            return [controls, !!document.querySelector('#panel-activity select'), rounds, problems, interval,
                    inside, document.activeElement.id === b.id];""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    controls, filters, rounds, problems, interval, inside, back = out
    assert controls == [] and not filters, "no filters and no Follow control by default"
    assert rounds == ["round-1", "round-2"], rounds
    assert problems and all(t in ("err", "warn") for t in problems), problems
    assert interval, "work that took time shows when it started and ended"
    assert inside and back, "focus moves into the inspector and back to the entry"


# The Activity thread follows new entries when scrolled to the bottom and keeps the reading
# position when scrolled up.
@pytest.mark.browser
def test_activity_follows_at_the_bottom_and_holds_your_place_above_it(walk, tmp_path):
    page = _browser(walk, tmp_path)
    try:
        page.size(1000, 500)
        _go(page, "#run/" + walk["runs"]["ready"] + "/activity", "#panel-activity button[id^='op-']")
        out = page.js("""
            const chat = document.getElementById('chat'), th = document.getElementById('thread');
            const grow = () => { const d = document.createElement('div'); d.style.height = '600px'; th.append(d); };
            // At the bottom: new entries are followed.
            chat.scrollTop = chat.scrollHeight;
            let at = readingPosition(th); grow(); restorePosition(th, at);
            const followed = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 2;
            // Scrolled up: the place is kept while entries arrive.
            chat.scrollTop = 120;
            at = readingPosition(th); grow(); restorePosition(th, at);
            const held = chat.scrollTop;
            // Back at the bottom: following resumes.
            chat.scrollTop = chat.scrollHeight;
            at = readingPosition(th); grow(); restorePosition(th, at);
            return [followed, held, chat.scrollHeight - chat.scrollTop - chat.clientHeight < 2];""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    followed, held, resumed = out
    assert followed and held == 120 and resumed, out


# Returns: the id of the spec session with the given objective.
def _sid(walk, objective="Count a partial last page in total_pages"):
    from harness.decide import spec_session

    return next(s["session_id"] for s in spec_session.listing(walk["state"].tickets_root)
                if s["objective"] == objective)


# Turning on Implementation's "Write the tests first" option adds the test engineer (its
# test-design part joins the stack) and the start summary leads with the stack's steps, "Tests
# first" among them; the team settings dialog asks for neither a builder count nor how to
# start the application (the workflow decides the one and each candidate says the other).
@pytest.mark.browser
def test_team_settings_change_what_the_run_is_given(walk, tmp_path):
    page = _browser(walk, tmp_path)
    try:
        settled = "[data-part=team-list]:not([aria-busy=true])"
        _go(page, "#setup/" + _sid(walk), settled)
        out = page.js("""
            const first = await until(() => document.querySelector('#stack-editor input[data-option=tests_first]'));
            if (!first.checked) first.click();
            await until(() => document.getElementById('agent-test-engineer')
              && document.querySelector(SETTLED));
            document.getElementById('customise').click();
            const dlg = await until(() => document.querySelector('[role=dialog]'));
            const asked = [...dlg.querySelectorAll('[id^=tset-], [id^=app-], [aria-label=Builders]')]
              .map(e => e.id || e.getAttribute('aria-label'));
            const text = dlg.innerText;
            dlg.querySelector('[data-part=dialog-actions] button').click();
            const rows = [...document.querySelectorAll('#stack-editor .stack-row')];
            return [asked, /Start command|Application under test|Builders/.test(text),
                    document.querySelector('#stack-editor input[data-option=tests_first]').checked,
                    !!document.getElementById('app-change'),
                    document.querySelector('[data-part=start-summary]').textContent,
                    stackNamesOf(rows.map(r => r.dataset.component), null, true)];""".replace("SETTLED", repr(settled)))
        assert page.errors == [], page.errors
    finally:
        page.close()
    asked, said, chosen, set_it, summary, stack_names = out
    assert asked == [] and not said and chosen and not set_it, out
    # The summary names the stack's workflows with the option's step among them.
    assert stack_names.strip() == "Research → Build", out
    assert summary.startswith("Research → Tests first → Build"), out


# The Files tab starts with files folded and unbuilt (and no Reviews heading), expands and
# collapses all and keeps opened files across a redraw; the Review tab shows a blocked
# round-one candidate's full finding and every candidate's recorded state in words.
@pytest.mark.browser
def test_review_shows_each_review_once_and_collapses_files(walk, tmp_path):
    cands = view(walk, "ready")["candidates"]
    r1 = next(c for c in cands if c["round"] == 1)
    states = {"cand-" + c["key"].replace(":", "-", 1): c["state"] for c in cands}
    page = _browser(walk, tmp_path)
    try:
        _go(page, "#run/" + walk["runs"]["ready"] + "/files", "#panel-files [data-part=file-group]")
        out = page.js("""
            // Files: the files grouped and folded, each file's lines built when opened.
            const files = () => [...document.querySelectorAll('#panel-files details[data-path]')];
            // A small change opens on its file rows, each folded.
            const closed = files().length > 0 && files().every(d => !d.open) && !document.querySelector('#panel-files .dlines');
            const heads = [...document.querySelectorAll('#panel-files h2')].map(h => h.textContent);
            const all = document.getElementById('diff-expand-all');
            all.click();           // a small change: every group and every file
            await until(() => document.querySelector('#panel-files .dlines'));
            const summary = files()[0].querySelector('summary').textContent;
            const opened = files().filter(d => d.open).length;
            // A redraw keeps what you opened.
            lastLiveKey = ''; await renderRun(view.id);
            await until(() => document.querySelector('#panel-files details[data-path]'));
            const kept = files().filter(d => d.open).length;
            document.getElementById('diff-collapse-all').click();
            const shut = files().every(d => !d.open);
            // Review: round one's blocked candidate, opened in place: the finding card, in its
            // reviewer's Details, holds the reviewer's whole account.
            selectTab('review');
            document.querySelector('[data-part=earlier-rounds]').open = true;
            const r1 = document.getElementById(R1); r1.open = true;
            await until(() => r1.querySelector('[data-part=review-check][data-state=failed] [data-part=finding]'));
            const card = r1.querySelector('[data-part=review-check][data-state=failed] [data-part=finding]');
            const more = card.querySelector('details[data-key]');
            // Every candidate's recorded state, in words: the final one's title, the earlier rounds' lines.
            const title = document.querySelector('#panel-review .cand-title');
            const final = document.querySelector('#panel-review > [data-part=review-checklist]').dataset.candidate;
            const labels = Object.fromEntries([['cand-' + final.replace(':', '-'), [title.dataset.state, title.querySelector('.status').textContent]],
              ...[...document.querySelectorAll('#panel-review [data-part=earlier-round]')]
                .map(d => [d.id, [d.dataset.state, d.querySelector('summary .status').textContent]])]);
            return [closed, heads, summary, opened, kept, files().length, shut, card.textContent, !!more, labels];""".replace(
            "R1", repr("cand-" + r1["key"].replace(":", "-", 1))))
        assert page.errors == [], page.errors
    finally:
        page.close()
    closed, heads, summary, opened, kept, _n, shut, card, more, labels = out
    assert closed, "files start collapsed, and no lines are built for them"
    assert "Reviews" not in heads and heads.count("Files") == 1, heads
    assert "+" in summary and "−" in summary and any(k in summary for k in ("Modified", "Added")), summary
    assert opened == kept >= 1 and shut
    assert r1["state"] == "blocked"
    # The blocking reviewer's own account (the stand-in's words), whole.
    assert "ZeroDivisionError" in card and more, "the finding card carries the full reasoning"
    # Every candidate's button carries its recorded state, and says it in words
    # rather than as the record's code.
    assert {k: st for k, (st, _w) in labels.items()} == states, labels
    assert all(w and w != st for st, w in labels.values()), labels


# At a 390 px wide viewport no element of the run, files, approve or activity page of any of the
# three runs extends past the right edge, apart from diff and preformatted blocks.
@pytest.mark.browser
@pytest.mark.parametrize("where", ["run", "files", "approve", "activity"])
def test_at_390px_nothing_runs_off_the_side(walk, tmp_path, where):
    page = _browser(walk, tmp_path)
    try:
        page.size(390, 844)
        wide = {}
        for name in ("ready", "blocked", "stopped"):
            _go(page, f"#run/{walk['runs'][name]}/{where}", "[data-part=run-summary]")
            # This run's page drawn (not the last one's), and done drawing.
            page.js(STEADY + f"await until(() => view.kind === 'run' && view.id === {walk['runs'][name]!r}"
                    " && lastLiveKey && document.querySelector('[data-part=run-summary]'), 20000);"
                    " await steady(layout); return 1")
            wide[name] = page.js("""
                const over = [...document.querySelectorAll('main *')].filter(e => {
                  const r = e.getBoundingClientRect();
                  return r.width && r.right > innerWidth + 1 && !e.closest('.diff, .pre, pre');
                }).map(e => e.tagName + '.' + e.className);
                return over.slice(0, 5);""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert all(not v for v in wide.values()), wide


# On the setup page, Customise team (once focused) and Start run are fully visible and not
# covered; at the unzoomed sizes Customise team is so at load too.
# Browser zoom is a narrower CSS viewport: 1280x900 at 150% is 853x600, at
# 200% 640x450.
@pytest.mark.parametrize(("width", "height", "at_load"), [
    (1280, 900, True), (390, 844, True), (853, 600, False), (640, 450, False)])
@pytest.mark.browser
def test_customise_team_and_start_are_never_covered(walk, tmp_path, width, height, at_load):
    from harness.decide import spec_session

    sid = next(s["session_id"] for s in spec_session.listing(walk["state"].tickets_root)
               if s["objective"] == "Count a partial last page in total_pages")
    page = _browser(walk, tmp_path)
    try:
        page.size(width, height)
        _go(page, "#setup/" + sid, "ul.team-list:not(.stale)")
        out = page.js(STEADY + """
            await steady(layout);
            const clear = el => { const r = el.getBoundingClientRect(), c = document.getElementById('chat');
              const box = el.closest('#chat') ? c.getBoundingClientRect() : {top: 0, bottom: innerHeight};
              const inside = r.top >= box.top - 1 && r.bottom <= box.bottom + 1 && r.left >= 0 && r.right <= innerWidth + 1;
              const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
              return inside && (hit === el || el.contains(hit)); };
            const cust = document.getElementById('customise'), start = document.getElementById('start');
            const atLoad = clear(cust);
            cust.focus();
            // Focus scrolls it into view: read once it has stopped moving.
            await steady(() => { const r = cust.getBoundingClientRect(); return [layout(), r.top, r.left]; });
            const focused = document.activeElement === cust && clear(cust);
            return [atLoad, focused, clear(start)];""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    at_load_clear, focused_clear, start_clear = out
    assert focused_clear, "Customise team is covered once focused"
    assert start_clear, "Start run is covered"
    if at_load:
        assert at_load_clear, "Customise team is not fully visible without scrolling"
