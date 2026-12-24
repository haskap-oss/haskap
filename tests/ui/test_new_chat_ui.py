# tests/ui/test_new_chat_ui.py
# Purpose: Checks on the real page Haskap's suggestion of a chat of its own for another goal
#   (page/new_planner.js npNewChat, POST /api/agents/c/<id>/new-chat): the card with its reason and
#   what the new chat starts with; Start the new chat opens it, with the line that links back and
#   what Haskap carried over, and the first chat then links to it; Keep it in this chat says so to
#   Haskap, which goes on here. At desktop and phone width, light, dark and right to left.
# Used by: pytest browser runs. HASKAP_TEST_SHOTS names a directory for screenshots ("new-chat").

from __future__ import annotations

import pytest

from tests.planning.test_team_tree_ui import world  # noqa: F401 - the fixture
from tests.support.browser import Page
from tests.ui import test_group_chat_ui as group
from tests.ui.test_group_chat_ui import CLAUDE, SIZES, chat, pytestmark  # noqa: F401 - fixtures
from tests.ui.test_model_picker import _start, six  # noqa: F401 - the fixture

ASK = {"title": "A recipe app", "why": "It shares nothing with the export.",
       "request": "Build me a recipe app", "brief": "The person likes **plain** pages."}
CARD = """
const c = await until(() => document.querySelector('[data-part=np-new-chat]'), 20000);
c.scrollIntoView({block: 'center'});
return {words: c.innerText.replace(/\\s+/g, ' ').trim(), buttons: [...c.querySelectorAll('button')].map(b => b.innerText),
  side: document.documentElement.scrollWidth > innerWidth + 1}"""


# A conversation in which Haskap suggested the chat, on the page. Returns: its id.
def _suggested(page, world_, ctl) -> str:
    ctl.queue.append([("call", "suggest_new_chat", ASK), ("text", "I suggested a chat for it.")])
    _start(page, world_)
    return page.js("const r = await post('/api/agents/planner', {request: 'Stream the export, and a recipe app', connection: '"
                   + CLAUDE + "'}); location.hash = '#planner/' + r.id;"
                   " await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id")


@pytest.mark.parametrize("width,height", SIZES)
def test_the_person_starts_the_suggested_chat(chat, tmp_path, monkeypatch, width, height):  # noqa: F811
    monkeypatch.setattr(group, "SHOTS", group.shots_folder("new-chat"))
    page, ctl = Page(tmp_path / "chrome", width=width, height=height), chat["ctl"]
    try:
        cid = _suggested(page, chat["world"], ctl)
        got = page.js(CARD)
        assert got["words"].startswith("Haskap suggests a new chat: A recipe app It shares nothing with the export."), got
        assert got["buttons"] == ["Start the new chat", "Keep it in this chat"] and not got["side"], got
        page.js("document.querySelector('[data-part=np-new-chat] details').open = true; return 1")
        assert "Build me a recipe app" in page.js(CARD)["words"]
        group._shots(page, "card", width)
        page.js("document.documentElement.dir = 'rtl'; return 1")
        assert not page.js(CARD)["side"]
        group._shots(page, "card-rtl", width)
        page.js("document.documentElement.dir = 'ltr'; return 1")
        ctl.queue.append([("text", "A recipe app, then.")])
        page.click("[data-part=np-new-chat-start]")
        new = page.js(f"await until(() => /^#planner\\//.test(location.hash) && !location.hash.includes('{cid}'), 20000);"
                      " return location.hash.split('/')[1]")
        said = page.js("""const f = await until(() => document.querySelector('[data-part=np-from-chat]'), 20000);
            await until(() => /A recipe app, then/.test(document.querySelector('[data-part=np-messages]').innerText), 20000);
            f.querySelector('details').open = true;
            return {text: f.innerText, href: f.querySelector('a').getAttribute('href'), bold: !!f.querySelector('strong, b'),
                    side: document.documentElement.scrollWidth > innerWidth + 1}""")
        assert said["text"].startswith("Started from Stream the export") and "plain pages" in said["text"], said
        assert said["href"] == f"#planner/{cid}" and said["bold"] and not said["side"], said
        group._shots(page, "started", width)
        page.click("[data-part=np-from-chat] a")
        link = page.js("const a = await until(() => document.querySelector('[data-part=np-new-chat-open]'), 20000);"
                       " return [a.innerText, a.getAttribute('href')]")
        assert link == ["Open the new chat", f"#planner/{new}"]
        assert not page.errors, page.errors
    finally:
        page.close()


def test_kept_in_this_chat_haskap_goes_on_with_it_here(chat, tmp_path):  # noqa: F811
    page, ctl = Page(tmp_path / "chrome", width=1280, height=900), chat["ctl"]
    try:
        cid = _suggested(page, chat["world"], ctl)
        page.js(CARD)
        ctl.queue.append([("text", "Then I plan both here.")])
        page.click("[data-part=np-new-chat-keep]")
        text = page.js("""await until(() => /Then I plan both here/.test(document.querySelector('[data-part=np-messages]').innerText), 20000);
            return document.querySelector('[data-part=np-messages]').innerText""")
        assert "Keep “A recipe app” in this chat." in text and "You kept it in this chat." in text, text
        assert not page.js("return document.querySelector('[data-part=np-new-chat-start]')")
        assert page.js(f"return (await post('/api/agents/c/{cid}/new-chat', {{suggestion: 'n1', start: true}})).error")
        assert not page.errors, page.errors
    finally:
        page.close()
