# tests/journeys/test_ui_journey.py
# Purpose: Runs the whole journey through the real UI in a browser: choose a GitHub
#   repository, describe the task, review task and team, start, watch, review the exact
#   change and publish it; plus stop and resume, delegation, a review block and the
#   repository picker.
# Used by: pytest (scripts/run_tests.py collects it); 26 other test modules import its
#   CAN, CHROME and WHY skip conditions; tests/journeys/test_workflows_page_journey.py imports
#   _connect_and_describe.
#
# The UI server is the real one with real children: `harness spec-turn`,
# `harness run` (sandboxed, confined, the target's real suite) and
# `harness publish` through its clean room. The only stand-ins are the model
# (scripted by role in every child the UI starts) and GitHub (a bare repository
# on disk with its REST answers read from it). Real providers and real GitHub
# are not exercised here.

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import FULL, TOKEN, git
from tests.support.ui_helpers import START

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# The `journey` fixture (the real UI on the stand-ins) is in tests/conftest.py.

# The first-run checklist's first step: Connect GitHub.
CONNECT_GITHUB = ("(await until(() => document.querySelector('[data-part=first-run-step][data-key=\"1\"] button'))).click();"
                  " await until(() => document.querySelector('input[type=password]')); return 1")


# Returns: The CSS selector of the repository picker's row for full.
def _repo_row(full: str) -> str:
    return f'[data-part=repo-row][data-key="{full}"]'


# A person connects GitHub, chooses the repository, talks with the spec agent, reviews
# the setup (one spending limit, no cost forecast), starts, waits for integrity to pass,
# reviews the exact change and publishes it; the records and the bare repository match.
def test_a_person_takes_a_task_from_a_repository_to_a_published_change(journey, tmp_path):
    from tests.support.browser import Page

    shots = tmp_path / "shots"
    shots.mkdir()
    page = Page(tmp_path / "chrome")
    try:
        # 1. Signed in, then the first-run checklist.
        signin.open_signed_in(page, journey)
        page.js("await until(() => document.querySelector('#thread [data-part=greeting]'));"
                " return 1")
        # 2. Connect GitHub and choose the repository (cloned from the stand-in).
        page.js(CONNECT_GITHUB)
        page.js(f"const i = document.querySelector('input[type=password]'); i.value = '{TOKEN}';"
                " document.querySelector('[role=dialog] [data-part=github-connect]').click();"
                f" await until(() => document.querySelector({_repo_row(FULL)!r}));"
                " return 1")
        page.js(f"document.querySelector({_repo_row(FULL)!r}).click();"
                " (await until(() => document.querySelector('[data-part=github-access] [data-part=access-continue]'), 60000)).click();"
                " return 1")
        assert page.js("return document.getElementById('target-name').textContent") == f"{FULL} · main"
        assert page.js("return document.getElementById('gh').textContent").startswith("GitHub @"), \
            "the account is under the repository in the switcher"
        # 3. Describe the task; answer Haskap's question. What the conversation
        # runs on, where it is billed and its allowance are shown before the
        # first message.
        billing = page.js("return (await until(() => document.getElementById('planner-line').textContent)).trim()")
        assert billing.startswith("Haskap runs on ") and "API spending limit for this conversation: $" in billing, billing
        page.js("const i = document.getElementById('input');"
                " i.value = 'Pagination drops the last partial page in total_pages.';"
                " document.getElementById('send').click();"
                " await until(() => document.body.textContent.includes('return 0 or 1?'), 90000); return 1")
        page.js("await until(() => (document.getElementById('send').dataset.mode === 'send' && !document.getElementById('send').disabled), 30000);"
                " const i = document.getElementById('input'); i.value = 'No pages; raise ValueError.';"
                " document.getElementById('send').click();"
                " await until(() => document.getElementById('plan-details'), 90000);"
                " return 1")
        page.screenshot(shots / "1-discuss.png")
        # 4. Review the task and team: the recommended setup, resolved from
        # the connected providers, one builder, one allowance; start.
        page.js("document.getElementById('plan-details').click();"
                " await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])'));"
                " await until(() => document.getElementById('wf-allowance'), 30000);"
                # The workflow is the proposed stack of components (page/stack.js).
                " await until(() => document.querySelector('#stack-editor .stack-row') && document.querySelector('[data-part=team-list]:not([aria-busy=true])') && !document.getElementById('agent-builder-b')); return 1")
        setup = page.js("return {rec: document.getElementById('recommendation').childElementCount,"
                        " usage: document.getElementById('routing').innerText, est: !!document.getElementById('estimate'),"
                        " mode: !!document.getElementById('wf-mode') || !!document.getElementById('mode'),"
                        " api: [...document.querySelectorAll('#routing-possible [data-route]')].map(li => li.innerText),"
                        " sub: !!document.getElementById('routing-sub'),"
                        " workflows: document.querySelectorAll('#stack-editor .stack-row').length,"
                        " policy: document.querySelectorAll('#routing input[type=radio], [name=usage]').length}")
        assert setup["rec"] > 0 and not setup["mode"], setup
        assert "Paid API routes" in setup["usage"] and "API spending limit" in setup["usage"], setup
        assert "I approve up to" not in setup["usage"], "the limit is the approval: no box to tick"
        assert "may spend" not in setup["usage"], setup
        # The one paid-route list, with the agents on Anthropic's API; no
        # per-agent chain paragraphs; billing is not a policy to choose, while
        # the workflow's components are drawn.
        assert not setup["sub"] and setup["api"] and any("Anthropic API" in x for x in setup["api"]), setup
        assert setup["workflows"] > 0 and setup["policy"] == 0, setup
        assert setup["est"] is False, "no cost forecast"
        page.screenshot(shots / "2-setup.png")
        page.js(START +
                " await until(() => location.hash.startsWith('#run/'), 30000); return 1")
        run_id = page.js("return location.hash.split('/')[1]")
        # 5. Watch it: working, then ready for review.
        seen = page.js("await until(() => document.querySelector('[data-part=run-summary]') && document.querySelector('[data-part=run-summary]').dataset.state, 30000);"
                       " return document.querySelector('[data-part=run-summary]').dataset.state")
        page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]'), 240000); return 1", timeout=300)
        # At review, the run is approvable only once its post-run integrity
        # validation has passed; until then the page says the code passed and
        # offers nothing to approve.
        early = page.js("const s = document.querySelector('[data-part=run-summary]');"
                        " return [s.dataset.integrity, s.querySelector('[data-part=run-headline]').textContent]")
        assert early[0] in ("pending", "passed"), early
        if early[0] == "pending":
            assert early[1] == "Code passed. Integrity validation pending.", early
        page.js("await until(() => document.querySelector('[data-part=run-summary]').dataset.integrity === 'passed', 60000); return 1")
        assert page.js("return document.querySelector('[data-part=run-summary] [data-part=run-headline]').textContent") == "Ready for review"
        page.screenshot(shots / "3-ready.png")
        # One run waits for the person's decision: a shortcut in Needs your attention to the same run,
        # which is listed under the conversation it came from as "Run 1". The conversation's own turns
        # are not runs.
        row = "[...document.querySelectorAll('#{} a[href]')].map(c => [c.getAttribute('href'), c.textContent])"
        waiting = page.js("await until(() => document.querySelector('#jobs [data-part=waiting] a.conv'));"
                          " return " + row.format("list"))
        jobs = page.js("return " + row.format("jobs"))
        assert page.js("return document.querySelector('#jobs [data-part=waiting] .hd').innerText.replace(/\\s+/g, ' ').trim()") \
            == "Needs your attention"
        assert [h for h, _ in jobs] == [f"#run/{run_id}"] and "Ready for review" in jobs[0][1], jobs
        # The conversation, once, with its task ready, and its run nested under it.
        assert [h for h, _ in waiting][1:] == [f"#run/{run_id}"] and waiting[0][0].startswith("#session/"), waiting
        # The conversation row says where its newest run stands (not "Task ready").
        assert "Ready for review" in waiting[0][1] and "Task ready" not in waiting[0][1], waiting
        assert waiting[1][1].startswith("Run 1Ready for review"), waiting
        status = page.js(f"return ((await api('/api/sessions')).sessions || []).find(s => '#session/' + s.session_id"
                         f" === {waiting[0][0]!r}).status")
        assert status == "ready", status
        # 6. Review the exact change, then publish it.
        # The Approve tab is the way to the result (there is no second button for it).
        review = page.js("const tab = document.querySelector('#tab-approve[role=tab]');"
                         " return {tab: !!tab, marked: !!(tab && tab.querySelector('[data-part=tab-attention]')),"
                         " actions: !!document.querySelector('[data-part=run-summary] [data-part=run-actions]'),"
                         " second: !!document.getElementById('review-result')"
                         "   || !!document.querySelector('[data-part=run-summary] [data-part=run-actions] button.primary')"
                         "   || [...document.querySelectorAll('button')].some(b => b.textContent === 'Review result')}")
        assert review["tab"] and review["marked"] and review["actions"] and not review["second"], review
        changes = page.js("document.getElementById('tab-files').click();"
                          " await until(() => document.getElementById('ack-read'), 30000);"
                          # Files are folded; read them the way a person does.
                          " document.getElementById('diff-expand-all').click();"
                          " await until(() => document.querySelector('#panel-files .dlines'), 10000);"
                          " const files = document.getElementById('panel-files').innerText;"
                          " document.getElementById('tab-approve').click();"
                          " return files + '\\n' + document.getElementById('panel-approve').innerText")
        # The reviews and checks: the Review tab's checklist.
        checks = page.js("const rows = p => [...document.querySelectorAll('#panel-review [data-part=' + p + ']')];"
                         " return {reviews: rows('review-check').map(r => r.dataset.key + ':' + r.dataset.state),"
                         " final: rows('final-checks').map(r => r.dataset.state)}")
        page.screenshot(shots / "4-changes.png")
        # The default action (a draft pull request) on the suggested branch, as the sentence says.
        branch = page.js("await until(() => document.querySelector('[data-part=approve-sentence][data-source=server]'), 60000);"
                         " return document.getElementById('apv-branch').value")
        sentence = page.js("return document.querySelector('[data-part=approve-sentence]').textContent")
        page.js("document.getElementById('ack-read').click();"
                " await until(() => !document.getElementById('approve').disabled, 30000);"
                " document.getElementById('approve').click();"
                " await until(() => document.querySelector('[data-part=run-summary][data-state=published]'), 120000); return 1", timeout=180)
        page.screenshot(shots / "5-published.png")
        assert not page.errors, page.errors
    finally:
        page.close()

    assert seen in ("starting", "running", "awaiting_approval"), seen
    flat = changes.replace("\t", "\n")
    assert f"Repository\n{FULL}" in flat and "Base branch\nmain" in flat, flat
    assert branch.startswith("haskap/") and f"new branch {branch} on {FULL}" in sentence, sentence
    assert "draft pull request" in sentence and "Nothing is merged." in sentence, sentence
    assert "-(-len(items) // per_page)" in changes and "blocked" not in changes
    assert sorted(checks["reviews"]) == ["architecture_reviewer:passed", "security_reviewer:passed"], checks
    assert "Candidate" in changes and checks["final"] == ["passed"], checks

    # What the run and the publication recorded.
    from harness.github.record import publication_state, read_publication
    from harness.workflow import definition as wf

    run_dir = next(p for p in (tmp_path / "runs").iterdir() if p.name == run_id)
    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    [start] = [e for e in audit if e["event"] == "run_start"]
    assert start["workflow_sha256"] == wf.sha256(wf.load_saved(run_dir))
    assert wf.load_saved(run_dir)["version"] == 4 and wf.load_saved(run_dir)["parameters"]["builders"] == 1
    [outcome] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "awaiting_approval"
    pub = publication_state(read_publication(run_id))
    assert pub["state"] == "published" and pub["repo"] == FULL
    tip = git(journey["bare"], "rev-parse", f"refs/heads/{branch}")
    assert tip and subprocess.run(["git", "-C", str(journey["bare"]), "show", f"{tip}:src/paginate.py"],
                                  capture_output=True, text=True, check=True).stdout.count("-(-len(items)") == 1
    print("journey screenshots:", shots, file=sys.stderr)



# Signs in, connects GitHub, chooses the repository and talks with the spec agent up to
# the setup page (steps 1 to 3 of the journey).
def _connect_and_describe(page, journey):
    signin.open_signed_in(page, journey)
    page.js(CONNECT_GITHUB)
    page.js(f"const i = document.querySelector('input[type=password]'); i.value = '{TOKEN}';"
            " document.querySelector('[role=dialog] [data-part=github-connect]').click();"
            f" (await until(() => document.querySelector({_repo_row(FULL)!r}))).click();"
            " (await until(() => document.querySelector('[data-part=github-access] [data-part=access-continue]'), 60000)).click();"
            " return 1")
    page.js("const i = document.getElementById('input');"
            " i.value = 'Pagination drops the last partial page in total_pages.';"
            " document.getElementById('send').click();"
            " await until(() => document.body.textContent.includes('return 0 or 1?'), 90000);"
            " await until(() => (document.getElementById('send').dataset.mode === 'send' && !document.getElementById('send').disabled), 30000);"
            " i.value = 'No pages; raise ValueError.'; document.getElementById('send').click();"
            " (await until(() => document.getElementById('plan-details'), 90000)).click();"
            " await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])')); return 1")


# A run stopped from the page while building says what is kept, and Resume reaches
# review with the stopped run's definition.
def test_a_run_stopped_from_the_page_resumes_to_review(journey, tmp_path):
    from harness.workflow import definition as wf
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome")
    try:
        _connect_and_describe(page, journey)
        journey["hold"].write_text("hold")
        page.js(START +
                " await until(() => location.hash.startsWith('#run/'), 30000); return 1")
        stopped = page.js("return location.hash.split('/')[1]")
        # Working, with a builder under way; then Stop.
        page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=running]'), 60000);"
                " await until(() => document.querySelector('[data-part=run-summary] [data-part=run-headline]').textContent.includes('Building'), 120000);"
                f" document.getElementById('stop-{stopped}').click();"
                " await until(() => document.querySelector('[data-part=run-summary][data-state=stopped]'), 90000); return 1", timeout=240)
        summary = page.js("return document.querySelector('[data-part=run-summary]').innerText")
        page.screenshot(tmp_path / "stopped.png")
        journey["hold"].unlink()
        page.js("document.querySelector('[data-part=run-summary] [data-part=resume-run]').click();"
                f" await until(() => location.hash.startsWith('#run/') && !location.hash.includes('{stopped}'), 30000);"
                " await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]'), 240000); return 1", timeout=300)
        resumed = page.js("return location.hash.split('/')[1]")
        assert not page.errors, page.errors
    finally:
        page.close()

    assert summary.startswith("Stopped") and "Finished steps are kept" in summary and "Resume" in summary
    assert "the step that was interrupted runs again and may cost again" in summary
    runs = tmp_path / "runs"
    first = [json.loads(x) for x in (runs / stopped / "audit.jsonl").read_text().splitlines()]
    second = [json.loads(x) for x in (runs / resumed / "audit.jsonl").read_text().splitlines()]
    assert any(e["event"] == "run_interrupted" for e in first)
    [start] = [e for e in second if e["event"] == "run_start"]
    assert start["resumed_from"] == stopped
    assert wf.load_saved(runs / resumed) == wf.load_saved(runs / stopped), "the same definition"
    assert [e["status"] for e in second if e["event"] == "ticket_outcome"] == ["awaiting_approval"]



# A Lead Builder with one helper set up in the tree delegates in a real run; the
# helper's records come in order and Activity shows it under the builder, collapsed
# until opened.
def test_a_builder_s_helper_shows_under_it_in_activity_and_its_test_is_merged(journey, tmp_path):
    from tests.support.browser import Page

    journey["delegate"].write_text("delegate")
    page = Page(tmp_path / "chrome")
    try:
        _connect_and_describe(page, journey)
        # The builder leads: made a Lead Builder in the tree, with one builder helper under it
        # (each on the model its own saved profile holds).
        page.js("document.getElementById('edit-builder-a').click();"
                " (await until(() => document.getElementById('lead-builder-a-lead-builder'))).click();"
                " await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])') && document.getElementById('add-child-go-builder-a'));"
                " document.getElementById('add-child-go-builder-a').click();"
                " await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])')"
                " && document.querySelector('li[data-agent=builder-a] ul.agent-children li')); return 1")
        # Who leads whom, as the tree draws it, and the run's delegation limits (offered once a lead exists).
        delegation = page.js("const lead = document.querySelector('li[data-agent=builder-a]');"
                             " return {text: lead.querySelector(':scope > [data-part=agent-card]').innerText,"
                             " lead: !!lead.querySelector(':scope > [data-part=agent-card] [data-part=lead-tag]'),"
                             " helpers: [...lead.querySelectorAll(':scope > ul.agent-children > li.agent-node')].map(li => li.dataset.agent),"
                             " limits: document.querySelectorAll('#delegation-limits input[type=number]').length}")
        page.js(START +
                " await until(() => location.hash.startsWith('#run/'), 30000); return 1")
        run_id = page.js("return location.hash.split('/')[1]")
        page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]'), 240000); return 1", timeout=300)
        page.js("document.getElementById('tab-activity').click(); return 1")
        group = page.js("const d = await until(() => document.querySelector('[data-part=helper-group]'), 30000);"
                        " const closed = d.innerText; d.open = true;"
                        " await until(() => document.querySelector('[data-part=helper]'));"
                        " return {closed, open: d.innerText}")
        page.screenshot(tmp_path / "delegated.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert delegation["limits"] > 0, delegation
    assert "Lead Builder" in delegation["text"] and delegation["lead"], delegation
    assert len(delegation["helpers"]) == 1, "who leads whom, each on its own model"
    assert group["closed"].startswith("1 helper: 1 done"), group
    assert "Add a regression test for an empty list" in group["open"] and "Done" in group["open"]
    assert "merged by the agent that asked" in group["open"] and "own working copy" in group["open"]
    audit = [json.loads(x) for x in (tmp_path / "runs" / run_id / "audit.jsonl").read_text().splitlines()]
    # The helper was asked for, admitted, routed on its own chain, finished and
    # merged, in that order; what else the delegation records is not pinned here.
    events = [e["event"] for e in audit if e["event"].startswith("delegation_")]
    order = ["delegation_requested", "delegation_admitted", "delegation_finished", "delegation_integrated"]
    assert [x for x in events if x in order] == order and "delegation_routed" in events, events
    assert any(e["event"] == "role_started" and e["role"] == "helper" for e in audit)


# When reviewers block, the run ends "Changes needed" with its recorded reason, the
# objection is on Review and in Activity, and nothing on the page (no Approve tab) can approve
# or publish it.
def test_when_reviewers_block_the_page_offers_no_approval(journey, tmp_path):
    from tests.support.browser import Page

    journey["block"].write_text("block")
    page = Page(tmp_path / "chrome")
    try:
        _connect_and_describe(page, journey)
        page.js(START +
                " await until(() => location.hash.startsWith('#run/'), 30000); return 1")
        run_id = page.js("return location.hash.split('/')[1]")
        summary = page.js("await until(() => !['starting', 'running', 'not_started', undefined].includes(document.querySelector('[data-part=run-summary]') && document.querySelector('[data-part=run-summary]').dataset.state)"
                          " && document.getElementById('panel-files'), 240000);"
                          " return document.querySelector('[data-part=run-summary]').innerText", timeout=300)
        page.screenshot(tmp_path / "blocked.png")
        texts = page.js("return ['files', 'review', 'activity'].map(k => document.getElementById('panel-' + k).textContent)")
        approve = page.js("return !!document.getElementById('approve') || !!document.getElementById('ack-read')"
                          " || !!document.getElementById('tab-approve')")
        assert not page.errors, page.errors
    finally:
        page.close()
    changes, review, activity = texts
    assert summary.startswith("Changes needed"), summary
    # The recorded stopping reason, short; the objection itself is in Review (its line names it).
    assert "Round limit reached." in summary and "was blocked by review." in summary, summary
    assert "empty list" in review, "the blocking objection is in Review"
    assert not approve, "a blocked change offered approval"
    # Nothing to approve: no Approve tab; Files has the files; Review has the verdict, the
    # reviewer's line and its card.
    assert "Files" in changes and "Blocked" in review
    assert "Architecture reviewer blocked" in review and "Architecture reviewer: blocked" in review
    assert "Publish" not in changes, "nothing to publish is offered"
    assert "Architecture reviewer blocked" in activity
    audit = [json.loads(x) for x in (tmp_path / "runs" / run_id / "audit.jsonl").read_text().splitlines()]
    assert all(not c["approved"] for c in audit if c["event"] == "consensus")
    assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] != ["awaiting_approval"]


# With a slow GitHub status call and a second click, choosing a repository shows one
# picker and one access sheet.
def test_choosing_a_repository_shows_its_access_once(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, journey)
        page.js(CONNECT_GITHUB)
        page.js(f"const i = document.querySelector('input[type=password]'); i.value = '{TOKEN}';"
                " document.querySelector('[role=dialog] [data-part=github-connect]').click();"
                f" await until(() => document.querySelector({_repo_row(FULL)!r}));"
                " document.querySelector('.modal').remove(); return 1")
        # GitHub's latency: the status call the picker waits on takes a second.
        out = page.js(f"""
            const real = window.fetch; let pending = 0;
            window.fetch = async (u, o) => {{ if (!String(u).endsWith('/api/github')) return real(u, o);
                pending++; try {{ await new Promise(r => setTimeout(r, 1000)); return await real(u, o); }}
                finally {{ pending--; }} }};
            document.getElementById('target').click();
            // The second click lands while the first is waiting on GitHub (the behaviour under test).
            await new Promise(r => setTimeout(r, 300));
            document.getElementById('target').click();
            // Every status call either click made has answered, the picker is
            // drawn with its repositories, and the number of sheets has stopped changing.
            await until(() => !pending && document.querySelector('.modal {_repo_row(FULL)}'), 30000);
            let last = -1, same = 0;
            await until(() => {{ const n = document.querySelectorAll('.modal').length;
                same = n === last ? same + 1 : 0; last = n; return same >= 2; }});
            const pickers = document.querySelectorAll('.modal').length;
            document.querySelector('{_repo_row(FULL)}').click();
            await until(() => document.querySelector('[data-part=github-access]'), 60000);
            // An absence window, deliberately fixed: no second access sheet follows.
            await new Promise(r => setTimeout(r, 1500));
            return [pickers, [...document.querySelectorAll('.modal')].map(m => [m.dataset.part || '',
                    m.querySelector('[role=dialog] h3').textContent.includes({json.dumps(FULL)})])];""")
        assert not page.errors, page.errors
    finally:
        page.close()
    pickers, sheets = out
    assert pickers == 1, pickers
    assert sheets == [["github-access", True]], "one access sheet, for the repository chosen"
