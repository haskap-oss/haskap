# tests/ui/test_workflow_schedules_ui.py
# Purpose: Checks in a real Chrome the saved workflows that run at set times
#   (page/workflow_schedules.js, harness.ui.workflow_schedules). On the Workflows tab: a workflow's ⋯
#   "Run at set times…", its pop-up (how often, what the workflow asks for, project, model, spending
#   limit, a missed time, that Haskap has to be running), a refusal said in it, and the line on the
#   card once saved; the list of its schedules with the next time and the last ones, Run now, Pause,
#   Change, Delete and Undo; what could not run; what the person confirms once for the schedule, on its
#   row, the form and the chat's card, and again when it changed; a schedule whose workflow was
#   deleted; the notice of a missed time and of one that could not run, which opens it; and the
#   sidebar's row. In a chat: the card Haskap proposes a schedule on, Schedule it and Not now, and the
#   one it set itself in Full auto. At desktop and phone width, light, dark and right to left.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots (its "schedules" folder). Runs are stand-ins; no model is called.

from __future__ import annotations

import time

import pytest

from harness.record import saved_workflows, schedule_times
from harness.record import workflow_schedules as store
from harness.runtime import notifications, ui_target
from harness.ui import workflow_schedules as ws
from tests.host.host_world import git_repo
from tests.journeys.test_ui_journey import CHROME
from tests.support import signin
from tests.support.shots import shots_folder
from tests.ui.test_group_chat_ui import CLAUDE, chat  # noqa: F401 - the fixture
from tests.ui.test_model_picker import _start, six  # noqa: F401 - the fixture
from tests.ui.test_proposed_plan_ui import world  # noqa: F401 - the fixture
from tests.ui.test_workflow_manage_ui import WIDE, _workflows
from tests.ui.test_workflow_schedules import (
    DONE,
    FAILED,
    MODEL,
    OTHER,
    _asking,
    prepare,
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("schedules")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
DAY = 86400


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 350)); return 1")
        page.shot(SHOTS / name)


# What is on the page now in light, dark and right to left; nothing scrolls sideways.
def _looks(page, name: str) -> None:
    for theme in ("light", "dark"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
        assert page.js(WIDE) <= 1, name
        _shot(page, f"{name}-{theme}.png")
    page.js("document.documentElement.setAttribute('data-theme', 'light'); document.documentElement.dir = 'rtl'; return 1")
    assert page.js(WIDE) <= 1, name
    _shot(page, f"{name}-rtl.png")
    page.js("document.documentElement.dir = 'ltr'; return 1")


# The test's window with a workflow it can run; its times are looked at only when the test says so.
@pytest.fixture
def timed(world, tmp_path, monkeypatch):  # noqa: F811
    w = prepare(world["state"], tmp_path, monkeypatch)
    w.project.rmdir()
    git_repo(w.project, {"tests/test_app.py": "def test_it():\n    pass\n", "uv.lock": "\n"})
    w.at_once = ws.tick
    monkeypatch.setattr(ws, "tick", lambda state: None)
    return w


# Opens the ⋯'s Run at set times… of the workflow's card.
def _menu(page, wid) -> None:
    page.click(f"#workflow-card-{wid} [data-part=workflow-card-more]")
    page.js("await until(() => document.querySelector('#conv-menu[data-ui-menu=open]'), 5000); return 1")
    assert page.js("return document.getElementById('workflow-menu-schedule').innerText") == "Run at set times…"
    page.click("#workflow-menu-schedule")


FORM = """const d = await until(() => document.querySelector('[data-part=schedule-form]'), 5000);
    await until(() => d.querySelector('#schedule-save'), 10000);
    const val = i => (d.querySelector('#schedule-' + i) || {}).value;
    const seen = i => { const e = d.querySelector('#schedule-' + i); return !!e && e.getClientRects().length > 0; };
    return {title: d.querySelector('h3').innerText, text: d.innerText, every: val('every'), time: val('time'),
        project: val('project'), model: val('model'), usd: val('usd'), input: val('input-0'),
        days: [...d.querySelectorAll('#schedule-days button')].map(b => b.innerText),
        on: [...d.querySelectorAll('#schedule-days button[aria-pressed=true]')].map(b => b.dataset.day).join(''),
        shown: ['days', 'n', 'day', 'date', 'time', 'cron'].filter(seen),
        spread: d.querySelector('#schedule-spread').checked, missed: d.querySelector('#schedule-catch-up').checked,
        models: [...d.querySelectorAll('#schedule-model option')].map(o => o.value),
        buttons: [...d.querySelectorAll('.foot2 button')].map(b => b.innerText)}"""
KEPT = "document.querySelector('[data-part=schedule-form] [data-part=plan-protected]')"
LIST = """const d = await until(() => document.querySelector('[data-part=schedules-dialog]'), 5000);
    await until(() => d.querySelector('[data-part=schedule]') || /no schedule/.test(d.innerText), 10000);
    return [...d.querySelectorAll('[data-part=schedule]')].map(x => ({title: x.querySelector('h4').innerText, text: x.innerText,
        next: x.querySelector('[data-part=schedule-next]').innerText, problem: (x.querySelector('[data-part=schedule-problem]') || {}).innerText || '',
        past: [...x.querySelectorAll('[data-part=schedule-past] li')].map(l => l.children[1].innerText),
        buttons: [...x.querySelectorAll('.wfs-acts button')].map(b => b.innerText)}))"""


@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_schedule_is_set_changed_and_deleted(world, timed, tmp_path, size):  # noqa: F811
    from tests.support.browser import Page

    wid = timed.rec["id"]
    page = Page(tmp_path / "chrome", *SIZES[size])
    line = f"document.querySelector('#workflow-card-{wid} [data-part=workflow-schedule-line]')"
    ui_target.keep_protected(str(timed.project), ["tests/**", "tets/**"])
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        _workflows(page)
        assert not page.js(f"return !!{line}")
        _menu(page, wid)
        got = page.js(FORM)
        assert got["title"] == "Run “Check my dependencies” at set times", got
        assert (got["every"], got["time"], got["shown"]) == ("day", "08:00", ["time"]), got
        assert got["project"] == str(timed.project) and got["model"] == OTHER, got
        assert got["models"] == [MODEL, OTHER] and got["usd"] == "5" and not got["spread"], got
        assert got["missed"] and got["buttons"] == ["Cancel", "Save"], got
        assert "Haskap has to be running at these times." in got["text"], got
        assert "America/New_York" in got["text"], got
        # Each choice of how often asks for what it needs, nothing else.
        for every, shown in (("month", ["day", "time"]), ("hours", ["n", "time"]), ("minutes", ["n", "time"]),
                             ("once", ["date", "time"]), ("cron", ["cron"]), ("week", ["days", "time"])):
            page.js(f"const e = document.getElementById('schedule-every'); e.value = '{every}'; e.onchange(); return 1")
            assert page.js(FORM)["shown"] == shown, every
        assert page.js(FORM)["on"] == "01234" and page.js(FORM)["days"][0] == "Mon"
        _looks(page, f"form-{size}")
        page.js("document.querySelector('[data-part=schedule-form] .body').scrollTop = 99999; return 1")
        _looks(page, f"form-end-{size}")
        # The files its runs may not change: the person's last ones for the project, and which matches none.
        page.js(f"await until(() => /^Matches no file/.test({KEPT}.querySelector('[data-part=plan-protected-said]').innerText), 15000);"
                f" {KEPT}.scrollIntoView({{block: 'center'}}); return 1")
        assert page.js(f"return {KEPT}.querySelector('textarea').value") == "tests/**\ntets/**"
        _looks(page, f"form-files-{size}")
        page.js(f"const b = {KEPT}.querySelector('textarea'); b.value = 'tests/**\\n*.lock'; b.dispatchEvent(new Event('input')); b.dispatchEvent(new Event('change')); return 1")
        # A refusal stays in the pop-up.
        page.click("#schedule-save")
        assert page.js("return await until(() => document.getElementById('schedule-form-why').innerText, 5000)") \
            == "Fill in Package."
        page.js(f"""document.getElementById('schedule-input-0').value = 'numpy'; document.getElementById('schedule-model').value = '{MODEL}';
            document.getElementById('schedule-usd').value = '2.5'; document.querySelector('#schedule-days [data-day="4"]').click(); return 1""")
        page.click("#schedule-save")
        (row,) = page.js(LIST)
        assert row["title"] == "Monday, Tuesday, Wednesday and Thursday at 08:00" and row["next"].startswith("Next: "), row
        assert "Package: numpy" in row["text"] and "widgets" in row["text"] and "$2.50" in row["text"], row
        assert row["buttons"] == ["Run now", "Pause", "Change", "Delete"], row
        assert "Files it may not change: \u2066tests/**\u2069, \u2066*.lock\u2069" in row["text"], row
        (kept,) = store.every()
        assert kept["rule"] == {"every": "week", "days": [0, 1, 2, 3], "at": "08:00"}, kept
        assert (kept["model"], kept["max_usd"], kept["catch_up"]) == (MODEL, 2.5, True), kept
        assert kept["protected"] == ["tests/**", "*.lock"], kept
        assert ui_target.protected(str(timed.project)) == ["tests/**", "tets/**"], "a schedule's list is its own"
        _looks(page, f"list-files-{size}")
        assert page.js(f"return (await until(() => {line}, 10000)).innerText").startswith(
            "Monday, Tuesday, Wednesday and Thursday at 08:00 · Next: ")
        # Paused, then changed to every six hours.
        page.click("[data-part=schedule-pause]")
        page.js("await until(() => /Paused/.test(document.querySelector('[data-part=schedule-next]').innerText), 5000); return 1")
        assert store.every()[0]["paused"] and page.js(LIST)[0]["buttons"][1] == "Go on"
        page.click("[data-part=schedule-pause]")
        page.js("await until(() => /Next/.test(document.querySelector('[data-part=schedule-next]').innerText), 5000); return 1")
        page.click("[data-part=schedule-change]")
        got = page.js(FORM)
        assert got["title"] == "Change when “Check my dependencies” runs" and got["every"] == "week", got
        assert got["on"] == "0123" and got["input"] == "numpy" and got["model"] == MODEL and got["usd"] == "2.5", got
        assert page.js(f"return {KEPT}.querySelector('textarea').value") == "tests/**\n*.lock"
        page.js("const e = document.getElementById('schedule-every'); e.value = 'hours'; e.onchange(); return 1")
        page.click("#schedule-save")
        assert page.js(LIST)[0]["title"] == "Every 6 hours, from 08:00" and len(store.every()) == 1
        # Run now starts it at once, and it cannot be started twice.
        page.click("[data-part=schedule-run]")
        page.js("await until(() => document.querySelector('[data-part=schedule-past]'), 10000); return 1")
        assert page.js(LIST)[0]["past"] == ["Running · Run now"] and len(timed.seen) == 1
        assert page.js("return document.querySelector('[data-part=schedule-run]').disabled")
        # Deleted, and brought back.
        page.click("[data-part=schedule-delete]")
        page.js("await until(() => document.getElementById('schedule-undo'), 5000); return 1")
        assert store.every() == [] and page.js(LIST) == []
        page.js("document.getElementById('schedule-undo').click(); await until(() => document.querySelector('[data-part=schedule]'), 10000); return 1")
        assert len(store.every()) == 1
        assert not page.errors, page.errors
    finally:
        page.close()


# What became of past times, what stops it, and what the person confirms; a schedule left by a deleted
# workflow; the notices, and the sidebar's row.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_its_last_times_and_what_it_says(world, timed, tmp_path, monkeypatch, size):  # noqa: F811
    from tests.support.browser import Page

    state = timed.state
    start = time.time() - 8 * DAY
    kept = {"inputs": {"Package": "numpy"}, "project": str(timed.project), "model": MODEL, "max_usd": 3,
            "now": start}
    row = store.save(timed.rec, {"every": "hours", "n": 24, "from": start}, **kept)
    notifications.observe(lambda seen: (seen, [], set()))
    ws.signals(state)
    timed.at_once(state, start + DAY)
    timed.end(**DONE)
    timed.at_once(state, start + 2 * DAY)
    timed.at_once(state, start + 3 * DAY)
    timed.end(**FAILED)
    timed.at_once(state, start + 7 * DAY + 3600)
    other = saved_workflows.save(timed.rec["workflow"], name="An old one", steps=timed.rec["steps"])
    store.save(other, schedule_times.parse("monthly 1 09:00"), project="", model=MODEL, max_usd=5)
    saved_workflows.trash(other["id"])
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        page.js("await api('/api/notifications?scan=1'); await notifPoll(); return 1")
        (missed,) = [i for i in notifications.view()["items"] if "missed time" in i["title"]]
        assert missed["title"] == "Runs now, after a missed time: Check my dependencies", missed
        assert "4 times were missed" in missed["words"], missed
        page.js("await until(() => document.querySelector('.notif-card'), 5000); return 1")
        _looks(page, f"missed-notice-{size}")
        if size == "phone":  # there one shows at a time, and the rest are in the list
            page.js("(await until(() => document.getElementById('notif-bell'))).click();"
                    " await until(() => document.querySelector('[data-part=notif-panel]')); return 1")
            assert missed["title"] in page.js("return document.querySelector('[data-part=notif-panel]').innerText")
            _looks(page, f"missed-list-{size}")
            page.js("document.querySelector('[data-part=notif-panel]').dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
                    " await until(() => !document.querySelector('[data-part=notif-panel]')); return 1")
        _workflows(page)
        page.js("await until(() => document.querySelector('[data-part=workflow-schedule-line]'), 10000); return 1")
        gone = page.js("return document.querySelector('[data-part=workflow-schedule-gone]').innerText")
        assert gone.startswith("“An old one” was deleted, so its schedule does not run: Day 1 of every month at 09:00."), gone
        _looks(page, f"card-{size}")
        page.click("[data-part=workflow-schedule-line]")
        (got,) = page.js(LIST)
        assert got["past"] == ["Running, after a missed time", "Skipped: the last run was still going",
                               "Did not finish", "Finished"], got
        assert got["problem"].startswith("Its last run did not finish"), got
        page.js("document.querySelectorAll('.notif-card').forEach(x => x.remove()); return 1")
        _looks(page, f"list-{size}")
        # It cannot run: its notice opens it, with what to fix.
        page.click("#schedules-close")
        timed.end(**DONE)
        timed.missing.add("gitleaks")
        timed.at_once(state, start + 8 * DAY)
        page.js("open('profiles'); await api('/api/notifications?scan=1'); await notifPoll(); return 1")
        (item,) = [i for i in notifications.view()["items"] if "could not run" in i["title"]]
        assert item["open"] == {"kind": "profiles", "id": "workflows", "schedule": row["id"]}, item
        page.js(f"notifOpenId('{item['id']}'); return 1")
        (got,) = page.js(LIST)
        assert "Gitleaks is not installed" in got["problem"] and got["past"][0].startswith("Could not run"), got
        assert page.js(WIDE) <= 1
        _shot(page, f"blocked-{size}.png")
        # Run now says it on the schedule too, and starts it once that is there.
        page.click("[data-part=schedule-run]")
        assert "not installed" in page.js("return await until(() => document.querySelector('[data-part=schedule-why]').innerText, 5000)")
        timed.missing.clear()
        page.click("[data-part=schedule-run]")
        page.js("await until(() => /Running/.test((document.querySelector('[data-part=schedule-past] li') || {}).innerText), 10000); return 1")
        page.click("#schedules-close")
        # The deleted workflow's schedule is deleted from its line.
        page.click("[data-part=workflow-schedule-gone] [data-part=schedule-delete]")
        page.js("await until(() => !document.querySelector('[data-part=workflow-schedule-gone]'), 10000); return 1")
        assert len(store.every()) == 1
        # Its latest run is under Background in the sidebar.
        timed.end(status="waiting", waiting_on="approve")
        page.js("await loadSidebar(); return 1")
        assert page.js("return backgroundItems().map(x => [x.label, x.needs])")[0] == [
            "Check my dependencies · at a set time", True]
        assert not page.errors, page.errors
    finally:
        page.close()


# In Arabic: right to left, in its words, its days and its dates; nothing scrolls sideways.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_in_arabic(world, timed, tmp_path, monkeypatch, size):  # noqa: F811
    from harness.runtime import language
    from harness.ui import words
    from tests.support.browser import Page

    ar = words.catalogue("ar")
    start = time.time() - 3 * DAY
    store.save(timed.rec, {"every": "week", "days": [0, 3], "at": "08:00"}, inputs={"Package": "numpy"},
               project=str(timed.project), model=MODEL, max_usd=3, protected=["tets/**", "*.lock"], now=start)
    timed.at_once(timed.state, start + 8 * DAY)
    timed.end(**FAILED)
    language.save("ar")
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        page.js("(await until(() => document.getElementById('aw-tab-workflows'), 15000)).click(); return 1")
        assert page.js("return document.documentElement.dir") == "rtl"
        page.js("(await until(() => document.querySelector('[data-part=workflow-schedule-line]'), 10000)).click(); return 1")
        (got,) = page.js(LIST)
        assert got["title"] == ar["{days} at {time}{#the days of the week and the time a workflow runs}"].format(
            days="الاثنين والخميس", time="08:00"), got
        assert got["next"].startswith(ar["Next: {when}"].split("{")[0]) and got["buttons"][0] == ar["Run now"], got
        assert page.js(WIDE) <= 1
        _shot(page, f"list-{size}-arabic.png")
        page.click("[data-part=schedule-change]")
        form = page.js(FORM)
        assert form["title"] == ar["Change when “{name}” runs"].format(name="Check my dependencies"), form
        assert form["on"] == "03" and ar["Run a missed time once when Haskap is back"] in form["text"], form
        assert page.js(WIDE) <= 1
        _shot(page, f"form-{size}-arabic.png")
        page.js(f"await until(() => {KEPT}.querySelector('[data-part=plan-protected-said]').innerText.includes('tets/**'), 15000);"
                f" {KEPT}.scrollIntoView({{block: 'center'}}); return 1")
        assert page.js(f"return {KEPT}.querySelector('legend').innerText") == ar["Files it may not change"]
        _shot(page, f"form-files-{size}-arabic.png")
        assert not page.errors, page.errors
    finally:
        page.close()


ONCE = "You confirm this once, for all runs of this schedule."


# A dual-use entry: a schedule made before it asked waits, in the entry's own words; one press confirms it
# for all its runs. The form shows the words it confirms, and newer ones when they changed meanwhile.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_what_the_person_confirms(world, timed, tmp_path, monkeypatch, size):  # noqa: F811
    from tests.support.browser import Page

    words = {"Gitleaks": "Only what is yours."}
    _asking(monkeypatch, words)
    start = time.time() - 2 * DAY
    row = store.save(timed.rec, {"every": "hours", "n": 24, "from": start}, inputs={"Package": "x"},
                     project=str(timed.project), model=MODEL, max_usd=3, now=start)
    timed.at_once(timed.state, start + DAY)
    page = Page(tmp_path / "chrome", *SIZES[size])
    seen = "return (document.querySelector('[data-part=schedule-confirms]') || {}).innerText || ''"
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        _workflows(page)
        page.js("(await until(() => document.querySelector('[data-part=workflow-schedule-line]'), 10000)).click(); return 1")
        (got,) = page.js(LIST)
        assert "It needs your confirmation before it runs." in got["problem"], got
        assert "Gitleaks: Only what is yours." in got["text"] and ONCE in got["text"], got
        assert got["past"] == ["Waited for your confirmation"], got
        assert page.js("return document.querySelector('[data-part=schedule-confirm]').innerText") == "Confirm it"
        _looks(page, f"confirm-{size}")
        page.click("[data-part=schedule-confirm]")
        page.js("await until(() => !document.querySelector('[data-part=schedule-problem]'), 10000); return 1")
        assert store.get(row["id"])["confirmed"]["words"] == words and not timed.seen, "confirmed, not run"
        # The entry says something else: asked again, and Run now confirms it too.
        words["Gitleaks"] = "Only what is yours, with leave."
        page.js("document.getElementById('schedules-close').click(); render(); return 1")
        page.js("(await until(() => /Confirm it again/.test((document.querySelector('[data-part=workflow-schedule-problem]') || {}).innerText)"
                " && document.querySelector('[data-part=workflow-schedule-line]'), 10000)).click(); return 1")
        assert page.js(LIST)[0]["problem"].startswith("Confirm it again before it runs: the schedule, its workflow or the text")
        page.click("[data-part=schedule-run]")
        page.js("await until(() => /and run it/.test(document.querySelector('[data-part=schedule-confirm]').innerText), 10000); return 1")
        assert not timed.seen
        page.click("[data-part=schedule-confirm]")
        page.js("await until(() => /Running/.test((document.querySelector('[data-part=schedule-past] li') || {}).innerText), 10000); return 1")
        assert len(timed.seen) == 1 and page.js(LIST)[0]["problem"] == ""
        # Changed on the form: its words are read there, newer ones before it is saved.
        page.click("[data-part=schedule-change]")
        page.js(FORM)
        assert "with leave" in page.js(seen) and ONCE in page.js(seen)
        page.js("document.querySelector('[data-part=schedule-confirms]').scrollIntoView({block: 'center'}); return 1")
        _looks(page, f"form-confirm-{size}")
        words["Gitleaks"] = "Newest words."
        page.click("#schedule-save")
        page.js("await until(() => /has changed. Read it/.test(document.getElementById('schedule-form-why').innerText), 10000); return 1")
        assert "Newest words." in page.js(seen) and store.get(row["id"])["confirmed"]["words"] != words
        page.click("#schedule-save")
        page.js("await until(() => !document.querySelector('[data-part=schedule-form]'), 10000); return 1")
        assert store.get(row["id"])["confirmed"]["words"] == words
        assert not page.errors, page.errors
    finally:
        page.close()


# In a chat, also in Full auto: Haskap leaves the card for the person, with the words Schedule it confirms.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_card_waits_for_what_only_the_person_confirms(chat, tmp_path, monkeypatch, size):  # noqa: F811
    from harness.runtime import approval_settings
    from tests.support.browser import Page

    monkeypatch.setattr(ws, "tick", lambda state: None)
    w = prepare(chat["world"]["state"], tmp_path, monkeypatch)
    words = {"Gitleaks": "Only what is yours."}
    _asking(monkeypatch, words)
    monkeypatch.setattr(approval_settings, "current", lambda: {"mode": "full_auto"})
    ask = {"asked": "check my dependencies every weekday morning", "workflow": w.rec["id"],
           "when": "weekdays 08:00", "inputs": {"Package": "numpy"}, "model": MODEL}
    ctl, page = chat["ctl"], Page(tmp_path / "chrome", *SIZES[size])
    try:
        ctl.queue.append([("call", "schedule_workflow", ask), ("text", "Confirm it on the card.")])
        _start(page, chat["world"])
        page.js("const r = await post('/api/agents/planner', {request: 'Please check my dependencies every weekday morning', connection: '"
                + CLAUDE + "'}); location.hash = '#planner/' + r.id;"
                " await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return 1")
        said = "const c = await until(() => document.querySelector('[data-part=np-schedule]'), 20000); c.scrollIntoView({block: 'center'}); return c.innerText"
        got = page.js(said)
        assert "Gitleaks: Only what is yours." in got and ONCE in got and "Schedule it" in got and store.every() == [], got
        _looks(page, f"chat-confirm-{size}")
        words["Gitleaks"] = "Newer words."
        page.click("[data-part=np-schedule-yes]")
        page.js("await until(() => /Newer words/.test(document.querySelector('[data-part=np-schedule]').innerText), 10000); return 1")
        assert "What it asks you to confirm has changed." in page.js(said) and store.every() == []
        page.click("[data-part=np-schedule-yes]")
        page.js("await until(() => document.querySelector('[data-part=np-schedule-open]'), 10000); return 1")
        assert store.every()[0]["confirmed"]["words"] == words and not page.errors, page.errors
    finally:
        page.close()


# The card a schedule is proposed on in a chat: confirmed, turned down, and set by Haskap in Full auto.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_card_in_the_chat(chat, tmp_path, monkeypatch, size):  # noqa: F811
    from harness.runtime import approval_settings
    from tests.support.browser import Page

    monkeypatch.setattr(ws, "tick", lambda state: None)
    w = prepare(chat["world"]["state"], tmp_path, monkeypatch)
    ask = {"asked": "check my dependencies every weekday morning", "workflow": w.rec["id"],
           "when": "weekdays 08:00", "inputs": {"Package": "numpy"}, "model": MODEL}
    ctl, page = chat["ctl"], Page(tmp_path / "chrome", *SIZES[size])
    card = """const all = () => document.querySelectorAll('[data-part=np-schedule]');
        await until(() => all().length > %d, 20000); const c = all()[%d]; c.scrollIntoView({block: 'center'});
        return {words: c.innerText.replace(/\\s+/g, ' ').trim(), buttons: [...c.querySelectorAll('button')].map(b => b.innerText)}"""
    try:
        ctl.queue.append([("call", "schedule_workflow", ask), ("text", "Confirm it on the card.")])
        _start(page, chat["world"])
        cid = page.js("const r = await post('/api/agents/planner', {request: 'Please check my dependencies every weekday morning', connection: '"
                      + CLAUDE + "'}); location.hash = '#planner/' + r.id;"
                      " await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id")
        got = page.js(card % (0, 0))
        assert got["words"].startswith("Run “Check my dependencies” by itself? Every weekday at 08:00 Package: numpy"), got
        assert got["buttons"] == ["Schedule it", "Not now"] and "Haskap has to be running" in got["words"], got
        _looks(page, f"chat-card-{size}")
        assert store.every() == []
        page.click("[data-part=np-schedule-yes]")
        page.js("await until(() => document.querySelector('[data-part=np-schedule-open]'), 10000); return 1")
        got = page.js(card % (0, 0))
        assert got["words"].startswith("“Check my dependencies” runs by itself") and got["buttons"] == ["See it in Workflows"], got
        assert len(store.every()) == 1
        _shot(page, f"chat-card-set-{size}.png")
        # Another, turned down; then one Haskap sets itself in Full auto.
        for n, mode in ((1, "ask"), (2, "full_auto")):
            monkeypatch.setattr(approval_settings, "current", lambda mode=mode: {"mode": mode})
            ctl.queue.append([("call", "schedule_workflow", {**ask, "when": f"daily 0{n}:00"}), ("text", "Done.")])
            page.js(f"await post('/api/agents/c/{cid}/say', {{text: 'and at another time'}});"
                    f" await until(async () => !(await api('/api/agents/c/{cid}')).speaking, 30000); render(); return 1")
            got = page.js(card % (n, n))
            if n == 1:
                page.click("[data-part=np-schedule-no]")
                page.js("await until(() => /You chose not now/.test(document.querySelectorAll('[data-part=np-schedule]')[1].innerText), 10000); return 1")
        assert got["words"].startswith("“Check my dependencies” runs by itself Every day at 02:00"), got
        assert len(store.every()) == 2
        page.js("document.querySelectorAll('[data-part=np-schedule-open]')[1].click(); return 1")
        assert len(page.js(LIST)) == 2
        assert not page.errors, page.errors
    finally:
        page.close()
