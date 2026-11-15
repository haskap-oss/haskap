# tests/ui/test_change_task_ui.py
# Purpose: Checks correcting a proposed task through the real page with "Change task".
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Task Planner runs on the pinned Claude Code against a stand-in Anthropic, with the
# real UI server and sandboxed turns. Each step's page is also drawn at 390x844 and must
# fit it (tests/support/phone_layout.py).
# The conversation shows the task check sending back the contradictory first proposal
# (source archives listed as changes while promised unchanged) and the corrected task
# that passed.
# The review page shows the archives as protected inputs, not as changes.
# "Change task" returns to the same conversation with its messages; its composer now continues
# the conversation with the Task Planner (harness.haskap_agents), so the correction is sent to
# the earlier planner on purpose, through its own change route as its composer once sent it;
# a setting changed on the review page is still set when the revised task comes back.
# The revised task is version 2, linked to version 1; the planner was sent its earlier
# task and then the correction; the change request, resent, is not a second change;
# version 1 cannot start a run (task_superseded) and a spending approval given on
# version 1 does not start version 2 (approval_stale).
# HASKAP_TEST_SHOTS names a directory for screenshots of each step.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.decide import spec_session, ticket_doc
from harness.decide.requirement_changes import ticket_sha256
from harness.runtime import confine, sandbox
from tests.support import correction_world as cw
from tests.support import phone_layout, signin
from tests.support.browser import CHROME
from tests.support.claude_standin import needs_claude_code
from tests.support.planner_world import (
    api,
    audit_of,
    human_part,
    open_conversation,
    plan_ui_factory,
    send,
    settle,
)
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser, pytest.mark.toolchain, pytest.mark.slow, needs_claude_code(),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("change-task-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}


# Provides plan_ui_for(route), which starts the real UI server on that planner route;
# stops every server it started afterwards.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Saves a screenshot of the page under SHOTS when HASKAP_TEST_SHOTS is set; otherwise
# does nothing.
def shot(page, name):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    time.sleep(0.5)
    page.shot(SHOTS / name)


# Waits in the page until the JavaScript condition `cond` is true; the page's until()
# fails after timeout_ms.
def wait(page, cond: str, timeout_ms: int = 60000):
    return page.js(f"await until(() => {cond}, {timeout_ms}); return 1", timeout=timeout_ms / 1000 + 30)


# "Change task" reopens the same conversation, and the revised task comes back as
# version 2 with the archives protected, the setting kept and version 1 superseded.
# In Chrome at 1280x900, each step also checked at phone size; screenshots when
# HASKAP_TEST_SHOTS is set.
@pytest.mark.parametrize("size", ["desktop"])
def test_change_task_returns_to_the_conversation_and_shows_the_revised_protected_task(
        plan_ui_for, tmp_path, size):
    from tests.support.browser import Page

    ui, plan = plan_ui_for("claude-code")
    cw.add_inputs(ui["repo"])
    plan.world.reply = cw.journey_answer
    sid = open_conversation(ui, cw.OPENING)
    asked = settle(ui, sid)
    assert asked["turns"][-1]["text"] == cw.QUESTION
    ready = send(ui, sid, cw.ANSWER)
    assert ready["status"] == "ready", ready.get("turn")
    # The contradictory proposal was refused by the task check, with a reason
    # naming the fix; the corrected one passed, in the same turn.
    feedback = [t for t in ready["turns"] if t["who"] == "system"
                and t["text"].startswith(spec_session.VALIDATION_FEEDBACK)]
    assert len(feedback) == 1 and "unchanged_but_changed" in feedback[0]["text"]
    assert "protected_files" in feedback[0]["text"]
    v1_path = ready["ticket_path"]
    v1, _ = ticket_doc.parse(Path(v1_path).read_text())
    assert v1.protected_files == cw.ZIPS and v1.expected_files == ()
    assert v1.acceptance_criteria == tuple(cw.CRITERIA)
    _, tv = api(ui, "GET", "/api/ticket?path=" + v1_path)
    assert tv["fields"]["protected_files"] == list(cw.ZIPS) and tv["fields"]["revises"] == {}
    assert tv["fields"]["acceptance_criteria"] == [{"id": f"AC{i}", "text": c}
                                                   for i, c in enumerate(cw.CRITERIA, 1)]
    assert tv["fields"]["criteria_source"] == "listed"
    # Change task with nothing said is refused; an unknown conversation is not found.
    assert api(ui, "POST", f"/api/session/{sid}/change-task", {"text": "", "request_id": "c0"})[0] == 400
    assert api(ui, "POST", "/api/session/spec-000000000000/change-task",
               {"text": "x", "request_id": "c9"})[0] == 404
    before = spec_session.load(ui["state"].tickets_root, sid)

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    try:
        signin.open_signed_in(page, ui, "/#session/" + sid)
        # 1. The conversation: the task check sent the first proposal back.
        wait(page, "document.querySelector('[data-part=turn-activity]') && document.getElementById('plan-details')")
        checked = page.js("""const d = [...document.querySelectorAll('[data-part=turn-activity]')].pop(); d.open = true;
            for (const c of d.querySelectorAll('details.act-check')) c.open = true;
            d.scrollIntoView({block: 'start'});
            return {summary: d.querySelector('summary').innerText, text: d.innerText,
                    codes: [...d.querySelectorAll('[data-check]')].map(li => li.dataset.check),
                    change: !!document.getElementById('plan-adjust'),
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        assert "task check asked for 1 revision" in checked["summary"], checked
        # (The check's problem in plain words; its own report behind Details.)
        assert "unchanged_but_changed" in checked["codes"] and "unchanged_but_changed" not in checked["text"]
        assert "stays unchanged, yet also changes it" in checked["text"], checked
        assert checked["change"] and checked["wide"] <= checked["win"] + 1
        shot(page, f"planner12-1-contradiction-refused-{size}.png")
        phone_layout.at_phone(page, "the task check's answer", ("#plan-details",), restore=(w, h))

        # 2. Plan details: the archives are protected inputs, not changes.
        page.click("#plan-details")
        wait(page, "document.querySelector('[data-part=task-protected]') && document.getElementById('on-exhaustion')")
        task = page.js("""const p = document.querySelector('[data-part=task-protected]');
            const m = document.querySelector('[data-part=task-modifies]');
            p.scrollIntoView({block: 'center'});
            return {protected: p.innerText, changes: m ? m.innerText : '',
                    version: !!document.querySelector('[data-part=task-version]'),
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        assert all(z in task["protected"] for z in cw.ZIPS) and "read only" in task["protected"]
        assert not any(z in task["changes"] for z in cw.ZIPS) and not task["version"]
        assert task["wide"] <= task["win"] + 1
        # The acceptance criteria the planner listed, each with its id, in
        # order, as recorded with the task (not split from its prose).
        crit = page.js("""const d = document.getElementById('task-criteria-more');
            const folded = !d.open; d.querySelector('summary').click();
            const w = document.querySelector('[data-part=task-criteria]');
            w.scrollIntoView({block: 'center'});
            return {source: w.dataset.source, folded, summary: d.querySelector('summary').innerText,
                    wide: document.documentElement.scrollWidth, win: innerWidth,
                    items: [...w.querySelectorAll('li[data-ac]')].map(li => [li.dataset.ac, li.innerText])}""")
        assert crit["source"] == "listed" and crit["folded"] and crit["summary"] == "3 acceptance criteria"
        assert [i[0] for i in crit["items"]] == ["AC1", "AC2", "AC3"]
        assert [i[1] for i in crit["items"]] == [f"AC{n} {c}" for n, c in enumerate(cw.CRITERIA, 1)]
        assert crit["wide"] <= crit["win"] + 1
        shot(page, f"planner12-2-protected-inputs-{size}.png")
        shot(page, f"task-criteria-{size}.png")
        phone_layout.at_phone(page, "the proposed task", ("#setup-change-task", "#start"), restore=(w, h))
        # A setting chosen here, before the task changes.
        page.js("""const s = document.getElementById('on-exhaustion'); s.value = 'save_and_resume';
            s.dispatchEvent(new Event('change', {bubbles: true})); return 1""")
        wait(page, "document.getElementById('team-status') === null || !document.querySelector('[data-part=team-status][data-state=checking]')")
        time.sleep(1.0)

        # 3. Change task: back in the same conversation, its messages there and
        # a composer open for the correction.
        page.click("#setup-change-task")
        wait(page, "!document.getElementById('box').hidden"
                   f" && document.getElementById('thread').innerText.includes({json.dumps(cw.OPENING[:40])})")
        back = page.js("""return {hash: location.hash, placeholder: document.getElementById('input').placeholder,
            note: !!document.getElementById('change-task-note'), hint: document.getElementById('hint').innerText,
            mine: document.getElementById('thread').innerText,
            send: document.getElementById('send').disabled}""")
        assert back["hash"] == "#session/" + sid and back["placeholder"] == "Continue with the Task Planner…"
        assert not back["note"] and "Task Planner" in back["hint"] and cw.OPENING[:40] in back["mine"]
        shot(page, f"planner12-3-change-task-conversation-{size}.png")
        phone_layout.at_phone(page, "the conversation's composer", ("#send",), restore=(w, h))
        # The correction, sent on purpose to the earlier planner's change route with the plan as
        # the page has it (as its composer sent a change).
        page.js(f"""const plan = planNow.has({json.dumps(sid)}) ? {{plan: planNow.get({json.dumps(sid)})()}} : {{}};
            const r = await post('/api/session/' + {json.dumps(sid)} + '/change-task',
              {{text: {json.dumps(cw.CORRECTION)}, request_id: requestId(), ...plan}});
            if (!r.session_id) throw new Error(JSON.stringify(r)); drawSession(r, true); return 1""")
        # Sent as a change: the conversation says so before the planner answers.
        wait(page, "document.querySelector('[data-part=change-marker]')")
        revised = settle(ui, sid)
        assert revised["status"] == "ready" and revised["task_version"] == 2, revised.get("turn")

        # 4. The revised task: version 2, linked to version 1, the setting kept.
        wait(page, "document.getElementById('plan-details') && document.querySelector('[data-part=change-marker]')"
                   f" && (sessionData.get({json.dumps(sid)}) || {{}}).status === 'ready'"
                   f" && (sessionData.get({json.dumps(sid)}) || {{}}).task_version === 2")
        # The conversation repaints on its poll; a click that lands on the
        # button a repaint is replacing is lost, so it is clicked again until
        # the review page has opened (a navigation, never a second action).
        page.js("""const opened = () => document.querySelector('[data-part=task-version]')
                && document.getElementById('on-exhaustion');
            for (let i = 0; i < 6 && !opened(); i++) {
              const b = document.getElementById('plan-details'); if (b) b.click();
              try { await until(opened, 10000); } catch (e) {}
            }
            return 1""", timeout=120)
        wait(page, "document.querySelector('[data-part=task-version]') && document.getElementById('on-exhaustion')")
        v2 = page.js("""const v = document.querySelector('[data-part=task-version]');
            const t = document.getElementById('task-files'); if (t) t.open = true;
            v.scrollIntoView({block: 'center'});
            return {version: v.innerText, files: t ? t.innerText : '',
                    protected: document.querySelector('[data-part=task-protected]').innerText,
                    exhaustion: document.getElementById('on-exhaustion').value,
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        assert "Version 2" in v2["version"] and "Read version 1" in v2["version"]
        assert all(z in v2["protected"] for z in cw.ZIPS)
        assert v2["exhaustion"] == "save_and_resume", "the setting made before the change is kept"
        assert v2["wide"] <= v2["win"] + 1
        # The revision's added criterion is AC4, in the full task too.
        page.js("""[...document.querySelectorAll('button')].find(b => b.textContent === 'Read the full task').click();
            return 1""")
        wait(page, "document.querySelector('[role=dialog] [data-part=task-criteria]')")
        full = page.js("""return [...document.querySelectorAll('[role=dialog] [data-part=task-criteria] li[data-ac]')]
            .map(li => li.dataset.ac)""")
        assert full == ["AC1", "AC2", "AC3", "AC4"], full
        shot(page, f"planner12-4-revised-task-{size}.png")
        phone_layout.at_phone(page, "the full revised task", ())
        assert page.errors == [], page.errors
    finally:
        page.close()

    # Kept: every earlier message, the repository, test command and the
    # planner; version 1 recorded under the change's request.
    after = spec_session.load(ui["state"].tickets_root, sid)
    assert [t.text for t in after.turns[:len(before.turns)]] == [t.text for t in before.turns]
    assert (after.repo_path, after.test_command, after.planner) == (
        before.repo_path, before.test_command, before.planner)
    [v] = after.ticket_versions
    assert v["version"] == 1 and v["path"] == v1_path and v["request_id"]
    assert v["sha256"] == ticket_sha256(Path(v1_path).read_bytes())
    # Resent, the same request is not a second change.
    status, again = api(ui, "POST", f"/api/session/{sid}/change-task",
                        {"text": cw.CORRECTION, "request_id": v["request_id"]})
    assert again.get("duplicate") is True, (status, again)
    # What the planner was sent: its earlier task as written, then the correction.
    text = human_part([m["body"] for m in plan.world.messages][-1])
    assert text.index("CHANGE REQUESTED") < text.index(cw.CORRECTION)
    assert "## Protected files" in text and "sample_harder_40_step.zip" in text
    # Version 2: the correction applied, linked to version 1, which still
    # belongs to this conversation.
    raw2 = Path(revised["ticket_path"]).read_text()
    v2, _ = ticket_doc.parse(raw2)
    assert "defectgen/manifest.py" in v2.new_files and v2.protected_files == cw.ZIPS
    assert ticket_doc.revision_of(raw2) == {"name": v1_path.rsplit("/", 1)[-1], "sha256": v["sha256"]}
    assert spec_session.find_for_ticket(ui["state"].tickets_root, v1_path).stem == sid
    # Version 1 cannot start a run, and an approval given on it does
    # not start version 2.
    st = ui["state"]
    old = st.start_run(ticket_path=v1_path.rsplit("/", 1)[-1], workflow={"parameters": {}})
    assert old.get("kind") == "task_superseded", old
    stale = st.start_run(ticket_path=revised["ticket_path"].rsplit("/", 1)[-1],
                         workflow={"parameters": {"run_usd": 3.0, "allowance_approved": True}},
                         approved_ticket_sha256=v["sha256"])
    assert stale.get("kind") == "approval_stale", stale
    assert not any(e["event"] == "run_start" for r in revised["run_ids"] for e in audit_of(ui, r))
