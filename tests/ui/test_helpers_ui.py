# tests/ui/test_helpers_ui.py
# Purpose: The helpers an agent of the chat asked, on the real page (harness.haskap_agents.helpers,
#   page/new_planner.js npHelpers): while they work, a line each under the agent's working line, with
#   what each does now and its timer; once done, in the agent's one line on its message, which opens to
#   them, each with what it found, opening to its question, its evidence, what stays uncertain and the
#   pages it used. At 1280 and 390 wide,
#   light and dark, and mirrored for Arabic, with no sideways scroll (HASKAP_TEST_SHOTS, helpers).
# Used by: pytest browser runs; no model or provider is contacted (the planner stand-in:
#   tests/support/planner_standin.py).

from __future__ import annotations

import pytest

from harness.haskap_agents import groupchat, research
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_group_chat_ui import BOTH, SIZES, _media, _open, chat, six  # noqa: F401
from tests.ui.test_model_picker import pytestmark  # noqa: F401

SHOTS = shots_folder("helpers")
HELPERS = {"helpers": [
    {"perspective": "Accessibility specialist", "question": "Is the login button's contrast enough?"},
    {"perspective": "First-time user", "question": "Is the login button easy to find?"}]}
URL = "https://www.w3.org/TR/WCAG22/"

LINES = """return {rows: [...document.querySelectorAll('%s [data-part=np-helper]')].map(h => ({
    state: h.dataset.state, words: h.querySelector('.np-helper-line').innerText.replace(/\\s+/g, ' ').trim(),
    timer: !!h.querySelector('[data-part=np-tl-timer]')})),
  said: (document.querySelector('[data-part=np-agent-working] .np-line') || {}).innerText || '',
  side: document.documentElement.scrollWidth > innerWidth + 1}"""


def _shots(page, name, width):
    for scheme in ("light", "dark"):
        _media(page, scheme)
        if SHOTS.name:
            page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 350)); return 1")
            page.shot(SHOTS / f"{name}-{width}-{scheme}.png")
    _media(page, "light")


# Returns: A helper's turn: a search, then (once ``gate`` is set) its report.
def _helper(finding):
    return [("call", "web_search", {"query": "button contrast"}), ("wait", "report"),
            ("call", "report", {"finding": finding, "evidence": ["WCAG 2.2 asks for 4.5 to 1"],
                                "limits": "Not measured on a phone.",
                                "sources": [{"title": "WCAG 2.2", "url": URL}]}), ("text", "")]


@pytest.mark.parametrize("width,height", SIZES)
def test_helpers_show_while_they_work_and_stay_in_the_agents_steps(chat, tmp_path, monkeypatch,  # noqa: F811
                                                                   width, height):
    def search(conv, query, connection, *, backend=None, limit=6, by="haskap"):
        hits = [{"title": "WCAG 2.2", "url": URL, "snippet": "4.5:1", "date": "", "site": "w3.org"}]
        research.record(conv, {"kind": "search", "query": query, "agent": by,
                                 "status": "searched", "results": hits})
        return hits

    monkeypatch.setattr(research, "web_search", search)
    page, ctl = Page(tmp_path / f"chrome-{width}", width=width, height=height), chat["ctl"]
    try:
        cid = _open(page, chat)
        groupchat.invite(cid, "critic", available=BOTH)
        ctl.queue += [[("call", "ask_helpers", HELPERS),
                       ("call", "give_verdict", {"verdict": "concerns", "summary": "Too pale."}),
                       ("text", "The button is too pale, by the accessibility specialist's finding.")],
                      _helper("It is 3.1 to 1, below the 4.5 to 1 it needs."),
                      _helper("It is 3.1 to 1, below the 4.5 to 1 it needs."),
                      [("text", "I will propose a darker button.")]]
        page.js("const r = await post('/api/agents/c/" + cid + "/say', {text: '@critic is the button fine?'});"
                " if (!r.accepted) throw new Error(JSON.stringify(r)); if (typeof npRefresh === 'function') npRefresh();"
                " await until(() => document.querySelectorAll('[data-part=np-agent-working] [data-part=np-helper][data-state=running]').length === 2, 30000);"
                " await until(() => /Thinking/.test(document.querySelector('[data-part=np-agent-working] [data-part=np-helper]').innerText), 20000); return 1", timeout=60)
        live = page.js(LINES % "[data-part=np-agent-working]")
        assert live["said"].startswith("Asking 2 helpers") and not live["side"], live
        assert [r["words"].split(" Thinking")[0] for r in live["rows"]] == [
            "Accessibility specialist", "First-time user"], live
        assert all(r["timer"] for r in live["rows"]), live
        # (The plan is put away for the picture: the chat keeps its place while it is read again.)
        page.js("const s = document.createElement('style'); s.id = 'no-plan'; s.textContent = '.plan-card{display:none!important}'; document.head.append(s); return 1")
        _shots(page, "live", width)
        page.js("document.getElementById('no-plan').remove(); return 1")
        ctl.gate("report").set()
        # Done: on the Critic's message, in its one line; opened, the helpers are a line each.
        folded = page.js("await until(async () => !(await api('/api/agents/c/" + cid + "')).speaking, 30000);"
                         " if (typeof npRefresh === 'function') npRefresh();"
                         " const l = await until(() => document.querySelector('.np-msg[data-who=guest] [data-part=np-tl-head]'), 20000);"
                         " l.scrollIntoView({block: 'center'}); const said = l.innerText.replace(/\\s+/g, ' ').replace(/for .*? ·/, 'for a while ·').trim(), open = l.getAttribute('aria-expanded');"
                         " l.click(); await until(() => document.querySelectorAll('.np-msg[data-who=guest] [data-part=np-helper]').length === 2, 10000);"
                         " return [said, open]", timeout=60)
        assert folded == ["Worked for a while · 2 actions · 2 helpers", "false"], folded
        done = page.js(LINES % ".np-msg[data-who=guest]")
        assert [r["state"] for r in done["rows"]] == ["done", "done"] and not done["side"], done
        assert "1 action" in done["rows"][0]["words"] and "3.1 to 1" in done["rows"][0]["words"], done
        # Opened: its question, what it found and rests on, what stays uncertain, its page.
        body = page.js("document.querySelector('.np-msg[data-who=guest] [data-part=np-helper] .np-helper-line').click();"
                       " const b = await until(() => document.querySelector('[data-part=np-helper-body]'), 5000);"
                       " b.scrollIntoView({block: 'center'}); const a = b.querySelector('[data-part=np-helper-sources] a');"
                       " return {text: b.innerText, href: a.href, rel: a.rel, side: document.documentElement.scrollWidth > innerWidth + 1}")
        for words in ("contrast enough?", "3.1 to 1", "WCAG 2.2 asks for 4.5 to 1",
                      "Not certain: Not measured on a phone.", "Searched the web for “button contrast”"):
            assert words in body["text"], (words, body)
        assert body["href"] == URL and "noopener" in body["rel"] and not body["side"], body
        _shots(page, "done", width)
        # Mirrored, as Arabic and Hebrew are.
        page.js("document.documentElement.dir = 'rtl'; return 1")
        assert not page.js(LINES % ".np-msg[data-who=guest]")["side"]
        _shots(page, "done-rtl", width)
        assert not page.errors, page.errors
    finally:
        page.close()
