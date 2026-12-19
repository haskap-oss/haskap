# tests/ui/test_run_questions_ui.py
# Purpose: Checks in a real Chrome that every question uses the question panel above the chat box
#   (page/new_planner.js npAskPanel, page/conversation_run.js): a question a run's entry asks
#   (harness.entries.ask_person) shows there tagged with who asks and the step it is for, never as
#   a card; two at once are pages of one panel ("1 of 2"), answered in any order (the keys 1–9 and
#   ← →, or a typed Other), each answer reaching the entry that asked; while one waits the chat
#   box's Send is off and the Workspace button is amber; a run started from an entry's page (no
#   conversation) shows its question in the same panel above its own chat box. Phone width too.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots.
#
# The runs are folders written as the host leaves them, driven by a stand-in process (a run is
# running only while the process its record names drives it); nothing reaches a provider.

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page
from tests.ui.test_entry_start import _waiting
from tests.ui.test_run_changes import _two_steps

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("run-questions")


def _shot(page, name: str, width: int = 1280) -> None:
    if SHOTS.name:
        page.screenshot(SHOTS / name, width)


# Makes run folder d running, driven by a stand-in process. Returns: the process.
def _running(d):
    (d / "host" / "status.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    driver = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "host",
                               d.name], start_new_session=True)
    (d / "host" / "live.json").write_text(json.dumps({"pid": driver.pid}), encoding="utf-8")
    return driver


PANEL = """const p = document.getElementById('np-survey');
  return p ? {tag: p.querySelector('[data-part=np-ask-tag]').innerText, who: p.querySelector('[data-part=np-ask-who]').innerText,
    count: p.querySelector('[data-part=np-survey-count]').innerText, q: p.querySelector('.np-survey-head b').innerText,
    reject: !!p.querySelector('[data-part=np-survey-reject]'), keys: p.querySelector('.np-survey-keys').innerText,
    above: p.parentElement.matches('#composer .inner, [data-part=run-ask-dock]'),
    send: (document.getElementById('send') || {}).disabled, place: (document.getElementById('input') || {}).placeholder,
    cards: document.querySelectorAll('[data-part=entry-run-question]').length,
    wait: (document.querySelector('[data-part=ws-open]') || {dataset: {}}).dataset.tone || '',
    strip: (document.querySelector('[data-part=ws-open]') || {}).innerText || '',
    note: [...document.querySelectorAll('[data-part=run-note][data-tone=live]')].map(n => n.innerText),
    wide: document.documentElement.scrollWidth, win: innerWidth} : null"""


# Two entries ask at once in a conversation's run: one panel, two pages, each tagged; answered in
# any order, each answer reaches its asker; then the panel goes and Send is back.
def test_two_questions_page_and_each_answer_reaches_its_asker(journey, tmp_path, monkeypatch):
    import time

    from harness.entries import ask_person
    from harness.haskap_agents import planner
    from tests.support import planner_standin

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    d = _two_steps(state.host_runs_root, "host-20261121-120000-aaaaaa")
    driver = _running(d)
    first = ask_person.ask(d, "Which folders should it scan?", [
        {"label": "Only src", "detail": "faster"}, "Everything"], entry_id="gitleaks",
        step="s2-gitleaks")
    second = ask_person.ask(d, "Which report format?", ["Markdown", "SARIF"],
                            entry_id="semgrep", step="s1-gitleaks")
    # (Asked in this order: the panel's pages are oldest first.)
    for q, at in ((first, "2026-11-21T12:00:00+00:00"), (second, "2026-11-21T12:00:01+00:00")):
        f = d / "questions" / "pending" / f"{q['id']}.json"
        f.write_text(json.dumps({**json.loads(f.read_text(encoding="utf-8")), "asked_at": at}), encoding="utf-8")
    standin = planner_standin.install(monkeypatch)
    standin.queue.append([("text", "Hello.")])
    page = _page(journey, tmp_path)
    try:
        cid = page.js("""const r = await post('/api/agents/planner', {request: 'Check for secrets',
                connection: '""" + planner_standin.CONNECTION + """'});
            await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id""",
                      timeout=60)
        planner.record_run(cid, {"run_id": d.name, "folder": str(d), "task_version": 1,
                                 "at": time.time()})
        page.js(f"location.hash = '#planner/{cid}';"
                " await until(() => document.getElementById('np-survey'), 30000);"
                " await new Promise(r => setTimeout(r, 500)); return 1", timeout=60)
        one = page.js(PANEL)
        _shot(page, "two-questions-desktop.png")
        # The second page first (→, then its first choice by key).
        page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true}));"
                " await new Promise(r => setTimeout(r, 150)); return 1")
        two = page.js(PANEL)
        page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: '2', bubbles: true}));"
                " await until(() => document.querySelector('[data-part=np-survey-count]').innerText === '1 of 1', 20000); return 1")
        left = page.js(PANEL)
        page.js("const f = document.querySelector('#np-survey [data-part=np-survey-other]'); f.value = 'only src and tests';"
                " f.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));"
                " await until(() => !document.getElementById('np-survey'), 20000); return 1")
        page.js("await until(() => /^Message Haskap/.test(document.getElementById('input').placeholder), 20000); return 1")
        after = page.js("return {send: document.getElementById('send').disabled, place: document.getElementById('input').placeholder}")
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        assert not page.errors, page.errors
    finally:
        page.close()
        driver.kill()
        driver.wait()
    assert one["tag"] == "gitleaks asks" and one["count"] == "1 of 2", one
    assert " ".join(one["who"].split()) == "gitleaks asks through Haskap · step 2 “tests”", one["who"]
    assert one["q"] == "Which folders should it scan?" and not one["reject"] and one["above"], one
    assert one["keys"].startswith("Next: semgrep asks: “Which report format?”") and "1–3 to choose" in one["keys"], one
    assert one["send"] is True and one["place"] == "Answer the questions above to go on", one
    assert one["cards"] == 0 and one["wait"] == "wait" and one["strip"].replace("\n", " ").strip() == "Workspace · Needs you", one
    assert one["note"] == ["● gitleaks and semgrep each have a question · the run waits for your answers"], one
    assert two["tag"] == "semgrep asks" and two["count"] == "2 of 2" and "step 1" in two["who"], two
    assert left["tag"] == "gitleaks asks", left
    got = ask_person.take(d, second["id"])
    assert got["choice"] == 1 and got["answer"] == "SARIF", got
    got = ask_person.take(d, first["id"])
    assert got["choice"] is None and got["answer"] == "only src and tests", got
    assert after["place"] == "Message Haskap, or type @ to bring an agent into this chat", after


# A run started from an entry's page (no conversation): its question is in the same panel, above
# its own chat box, tagged with its entry; a choice reaches the entry; it fits a phone.
def test_a_catalog_runs_question_uses_the_same_panel(journey, tmp_path):
    from harness.entries import ask_person

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    d = _waiting(state.host_runs_root, "host-20261121-120000-bbbbbb",
                 entry="academic-research-skills")
    driver = _running(d)
    q = ask_person.ask(d, "Which research question do you want to pursue?",
                       [{"label": "Question A", "detail": "narrower, one country"}, "Question B"],
                       entry_id="academic-research-skills", step="run")
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#entryrun/{d.name}';"
                " await until(() => document.getElementById('np-survey'), 20000); return 1")
        got = page.js(PANEL)
        _shot(page, "catalog-run-question-desktop.png")
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        _shot(page, "catalog-run-question-phone.png", 390)
        page.size(1280, 900)
        page.js("document.querySelector('#np-survey .np-survey-opt[data-n=\"1\"]').click();"
                " await until(() => !document.getElementById('np-survey'), 20000); return 1")
        assert location_is_run(page, d.name)
        assert not page.errors, page.errors
    finally:
        page.close()
        driver.kill()
        driver.wait()
    assert got["tag"].endswith(" asks") and got["above"] and got["cards"] == 0, got
    assert "step 1" in got["who"] and got["q"] == "Which research question do you want to pursue?"
    answer = ask_person.take(d, q["id"])
    assert answer["choice"] == 0 and answer["answer"] == "Question A", answer


def location_is_run(page, rid: str) -> bool:
    return page.js("return location.hash") == f"#entryrun/{rid}"
