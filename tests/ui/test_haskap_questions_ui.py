# tests/ui/test_haskap_questions_ui.py
# Purpose: Checks a conversation with Haskap in a real Chrome (harness/ui/page/new_planner.js,
#   page/plan.js): Haskap's questions before a plan come in a panel above the chat box, one at a
#   time with "‹ n of N ›" and ×, numbered answers and a typed Other on every question, the keys
#   1..N+1 and ← →, no skipping; Send and voice are off while it is open; the answers are posted
#   as the person's message; the plan then shows how it runs from them and the modifiers for this
#   run as chips. × leaves the system line "User rejected the survey" and Haskap asks what was
#   wrong. A guest comes in by @mention, said as a system line, and stays after its verdict;
#   its reply is under its name, with no "Guest" tag or verdict badge; there is no Guests panel
#   and no memory switch on the page. As the mockup draws them: your messages on the right, the
#   others on the left with a round mark (Haskap's logo, or the guest's first letter); system
#   lines as quiet notes; the question in the display face under a tag saying who asks, a line between
#   its numbered answers.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots.
#
# Haskap's client is the fake host sessions of tests/haskap_agents in place of the session
# broker; nothing reaches a provider and nothing runs.

from __future__ import annotations

import pytest

from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui.test_proposed_plan_ui import world  # noqa: F401 - the fixture

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("haskap-questions")
REF = "claude-code/claude-opus-5-5"
SURVEY = {"questions": [
    {"question": "Which model should it run on?", "sets": "model", "options": [
        {"label": "Claude Opus 5.5 on your Claude plan", "value": REF,
         "detail": "Recommended: the strongest you have"},
        {"label": "GPT-6 Luna on your ChatGPT plan", "value": "chatgpt/gpt-6-luna"}]},
    {"question": "Use what Haskap remembers about this project?", "sets": "memory",
     "options": [{"label": "Yes", "value": "on"}, {"label": "No", "value": "off"}]},
    {"question": "A spending limit for the run?", "sets": "max_usd",
     "options": [{"label": "$5", "value": "5"}, {"label": "$20", "value": "20"}]}]}


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.screenshot(SHOTS / name)


# Sets up the stand-ins (Haskap's sessions follow ``scripts``; one connection; the project).
def _stand_in(world, tmp_path, monkeypatch, *scripts):  # noqa: F811
    from harness.entries import install
    from harness.haskap_agents import hosting, planner
    from harness.subscription import broker
    from harness.ui import host_runs
    from tests.haskap_agents.test_haskap_agents import opener

    op, made = opener(*scripts)
    monkeypatch.setattr(broker, "session", op)
    # SURVEY asks a spending limit, asked only with a pay-per-use key connected.
    monkeypatch.setattr(planner, "_key_billed", lambda: True)
    world["state"].host_runs_root = tmp_path / "host-runs"
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": REF, "route": "claude-code", "route_name": "Claude", "model": "claude-opus-5-5",
         "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [REF])
    from tests.support.standin import FULL, TOKEN

    world["state"].github_connect(TOKEN)
    assert world["state"].github_select(FULL).get("ok"), "the stand-in repository"
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "widgets"})
    return made


# Sends the first message from the conversation box and waits for the questions' panel.
START = """const i = await until(() => document.getElementById('input'), 30000);
  await until(() => document.getElementById('planner-catalog'), 30000);
  i.value = 'Fix my login bug'; i.dispatchEvent(new Event('input', {bubbles: true}));
  await until(() => !document.getElementById('send').disabled, 30000);
  document.getElementById('send').click();
  await until(() => document.getElementById('np-survey'), 60000);
  await new Promise(r => setTimeout(r, 300)); return 1"""
PANEL = """const p = document.getElementById('np-survey'), inner = document.querySelector('#composer .inner');
  const v = document.querySelector('[data-part=composer-voice] button');
  return {first: inner.firstElementChild === p, text: p.innerText, tag: p.querySelector('[data-part=np-ask-tag]').innerText,
          count: p.querySelector('[data-part=np-survey-count]').innerText,
          nums: [...p.querySelectorAll('.np-survey-num')].map(x => x.innerText),
          other: !!p.querySelector('[data-part=np-survey-other]'),
          reject: !!p.querySelector('[data-part=np-survey-reject]'),
          send: document.getElementById('send').disabled, voice: v ? v.disabled : null,
          place: document.getElementById('input').placeholder,
          guests: !!document.querySelector('[data-part=np-guests]'),
          memory: !!document.querySelector('[data-part=planner-memory], [data-part=memory-conversation]'),
          serif: getComputedStyle(p.querySelector('.np-survey-head b')).fontFamily,
          lines: [...p.querySelectorAll('.np-survey-opt, .np-survey-other')].every(o => getComputedStyle(o).borderTopStyle === 'solid'),
          otherBox: getComputedStyle(p.querySelector('[data-part=np-survey-other]')).borderTopStyle,
          wide: document.documentElement.scrollWidth, win: innerWidth}"""


def test_questions_come_in_a_panel_and_the_answers_set_up_the_plan(world, tmp_path,  # noqa: F811
                                                                    monkeypatch):
    from tests.haskap_agents.test_haskap_agents import TASK
    from tests.support.browser import Page

    made = _stand_in(world, tmp_path, monkeypatch,
                     [[("call", "ask_questions", SURVEY), ("text", "A few questions first.")],
                      [("call", "propose_task", TASK), ("text", "Here is the plan.")]])
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/")
        page.js(START, timeout=120)
        first = page.js(PANEL)
        _shot(page, "questions-panel-desktop.png")
        # 1 picks the first answer and moves on; ← goes back to it, still chosen.
        page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: '1', bubbles: true}));"
                " await new Promise(r => setTimeout(r, 100));"
                " document.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowLeft', bubbles: true}));"
                " await new Promise(r => setTimeout(r, 100)); return 1")
        back = page.js("""const p = document.getElementById('np-survey');
            return [p.querySelector('[data-part=np-survey-count]').innerText,
                    p.querySelector('.np-survey-opt[aria-pressed=true]').innerText]""")
        page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true}));"
                " await new Promise(r => setTimeout(r, 100));"
                " document.querySelector('#np-survey .np-survey-opt[data-n=\"1\"]').click();"
                " await new Promise(r => setTimeout(r, 100));"
                " const f = document.querySelector('#np-survey [data-part=np-survey-other]');"
                " f.value = 'about 12 dollars';"
                " f.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));"
                " await until(() => !document.getElementById('np-survey')"
                "   && document.querySelector('#plan-card [data-part=plan-setup]'), 60000);"
                " await new Promise(r => setTimeout(r, 800)); return 1", timeout=120)
        after = page.js("""const c = document.getElementById('plan-card');
            return {said: [...document.querySelectorAll('.np-msg[data-who=person]')].map(m => m.innerText),
                    setup: c.querySelector('[data-part=plan-setup]').innerText,
                    chips: [...c.querySelectorAll('[data-part=plan-modifiers] .plan-tag')].map(x => x.innerText),
                    send: document.getElementById('send').disabled,
                    place: document.getElementById('input').placeholder}""")
        _shot(page, "plan-after-answers-desktop.png")
        page.size(390, 844)
        phone = page.js("return [document.documentElement.scrollWidth, innerWidth]")
        _shot(page, "plan-after-answers-phone.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert first["first"] and first["reject"] and first["other"], first
    # (Who asks: every question in this panel says, Haskap's too.)
    assert first["tag"] == "Haskap asks", first["tag"]
    assert first["count"] == "1 of 3" and first["nums"] == ["1", "2", "3"], first
    assert "Which model should it run on?" in first["text"]
    assert "Recommended: the strongest you have" in first["text"]
    assert "1–3 to choose" in first["text"] and "Skip" not in first["text"]
    assert first["send"] is True and first["voice"] in (True, None)
    assert first["place"] == "Answer the questions above to go on"
    assert not first["guests"] and not first["memory"]
    assert first["wide"] <= first["win"] + 1
    # As the mockup draws it: the question in the display face, a line between the answers, and
    # Other a row of its own (no box round its text field).
    assert first["serif"].startswith('"Instrument Serif"') and first["lines"], first
    assert first["otherBox"] == "none", first
    assert back == ["1 of 3", "1\nClaude Opus 5.5 on your Claude plan\nRecommended: the strongest you have"], back
    assert any("Claude Opus 5.5 on your Claude plan · Yes · about 12 dollars" in t
               for t in after["said"]), after["said"]
    # (On a plan alone it can spend no money: the answered limit is kept, but no dollar figure
    # is said; harness.ui.host_runs.may_spend.)
    assert after["setup"] == ("claude-opus-5-5 on Claude plan · This PC · works on a copy of your "
                              "project · from your answers"), after["setup"]
    # (Spreading the models is the plan card's own switch, not a question.)
    assert after["chips"] == ["Project memory"]
    assert after["send"] is False and after["place"] == "Message Haskap, or type @ to bring an agent into this chat"
    assert "The person answered your questions" in made[0].texts[1]
    assert phone[0] <= phone[1] + 1, phone


def test_rejected_questions_and_a_guest_by_mention_are_system_lines(world, tmp_path, acting_on,  # noqa: F811
                                                                     monkeypatch):
    from tests.haskap_agents.test_haskap_agents import TASK
    from tests.support.browser import Page

    verdict = {"verdict": "concerns", "summary": "No rollback.", "points": ["add one"]}
    _stand_in(world, tmp_path, monkeypatch,
              [[("call", "ask_questions", SURVEY), ("text", "A few questions first.")],
               [("text", "Sorry: was it the questions, or the plan itself?")],
               [("call", "propose_task", TASK), ("text", "Here is the plan.")],
               [("text", "Fair: I will add a rollback step.")]],
              [[("call", "give_verdict", verdict), ("text", "It has no way back.")]])
    page = Page(tmp_path / "chrome-two", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/")
        page.js(START, timeout=120)
        page.js("document.querySelector('#np-survey [data-part=np-survey-reject]').click();"
                " await until(() => !document.getElementById('np-survey')"
                "   && [...document.querySelectorAll('.np-msg[data-who=planner]')].some(m => /was it the questions/.test(m.innerText)), 60000);"
                " return 1", timeout=120)
        rejected = page.js("return [...document.querySelectorAll('[data-part=np-notice]')].map(n => n.innerText)")
        _shot(page, "rejected-desktop.png")

        def say(text: str, until: str) -> None:
            page.js(f"""const i = document.getElementById('input');
                await until(() => !document.getElementById('send').disabled, 30000);
                i.value = {text!r}; i.dispatchEvent(new Event('input', {{bubbles: true}}));
                document.getElementById('send').click();
                await until(() => {until}, 60000); await new Promise(r => setTimeout(r, 500)); return 1""",
                    timeout=120)

        say("Just plan it.", "document.querySelector('#plan-card [data-part=plan-start]')")
        say("@Critic what could go wrong?", "[...document.querySelectorAll('.np-msg[data-who=planner]')].some(m => /rollback step/.test(m.innerText))")
        seen = page.js("""return {notices: [...document.querySelectorAll('[data-part=np-notice]')].map(n => n.innerText),
            guest: [...document.querySelectorAll('.np-msg[data-who=guest]')].map(m => m.innerText),
            cards: document.querySelectorAll('.np-msg[data-who=card]').length,
            panel: !!document.querySelector('[data-part=np-guests]'),
            // Who said what, at a glance: you on the right, the others on the left with their mark.
            sides: [...document.querySelectorAll('.np-msgs > .np-msg')].map(m => {
              const box = m.parentElement.getBoundingClientRect(), r = m.getBoundingClientRect();
              return [m.dataset.who, r.right >= box.right - 1 && r.left > box.left + 30 ? 'right' : r.left >= box.left + 39 ? 'left' : 'full',
                      m.dataset.mark || '', getComputedStyle(m, '::before').content]; }),
            quiet: document.querySelector('[data-part=np-notice]').classList.contains('np-quiet'),
            pill: getComputedStyle(document.querySelector('[data-part=np-notice] span')).borderTopLeftRadius,
            text: document.getElementById('thread').innerText}""")
        _shot(page, "guest-desktop.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert rejected == ["User rejected the survey"], rejected
    # The Critic stays in the chat after it speaks (it leaves when the person lets it go).
    # Its Spread pill is on (the default since df902b87) and only Claude is connected: its one
    # quiet line names the model it shares.
    assert seen["notices"][0] == "User rejected the survey", seen["notices"]
    assert seen["notices"][1].startswith("Critic joined · Claude") and len(seen["notices"]) == 2, seen["notices"]
    assert [" ".join(g.split()) for g in seen["guest"]] == ["Critic It has no way back."], seen["guest"]
    assert seen["cards"] == 0 and not seen["panel"]
    for who, side, mark, drawn in seen["sides"]:
        if who == "person":
            assert side == "right" and not mark, seen["sides"]
        else:
            # Haskap's mark is its logo (an empty mark drawn as a picture), a guest's its letter.
            assert side == "left" and mark == ("" if who == "planner" else "C"), seen["sides"]
            assert drawn == f'"{mark}"', seen["sides"]
    # (A system line is a quiet note, never a pill: the chat's standard, new_planner.js npMessage.)
    assert seen["quiet"] and seen["pill"] == "0px", (seen["quiet"], seen["pill"])
    assert "Guest" not in seen["text"] and "verdict" not in seen["text"].lower()
