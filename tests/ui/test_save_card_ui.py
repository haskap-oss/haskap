# tests/ui/test_save_card_ui.py
# Purpose: Checks the one card that saves something in a chat, in a real Chrome (page/custom_entries.js
#   ceSaveCard, harness.haskap_agents.saving): it says what it will be saved as and why, for an agent, a
#   workflow, a custom entry and an agent with a program; what it is and its name can be changed there;
#   one it cannot be says why; Save keeps it where its kind is always kept; and what the person types
#   stays when the chat is drawn again. Phone width, light and dark, Arabic.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's; nothing reaches a provider and `harness host` is never
# started. HASKAP_TEST_SHOTS names a directory for screenshots (its "save-card" folder).

from __future__ import annotations

import pytest

from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_custom_entries_ui import (  # noqa: F401 - the fixtures
    CHROME,
    SIDE,
    _media,
    card,
    chat,
    cw,
    press,
    pw,
    said,
    world,
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("save-card")
CARD = "[data-part=ce-card]"
AGENT = {"name": "Code reviewer", "agent": {
    "purpose": "Reviews a change the way this team does.", "capabilities": ["read_files"],
    "instructions": "Read the tests first.\nSay what is wrong before what is good.\nNever ask for a new "
                    "dependency when a few lines do."}}
FLOW = {"name": "Docs check", "workflow": {
    "description": "Checks the docs before a release.", "steps": [
        {"entry": "lychee", "entry_point": "check", "does": "Check that every link works"},
        {"entry": "vale", "entry_point": "lint", "does": "Check the wording"}]}}
PROGRAM = {"from": "folder", "at": "/home/me/tools/lint-notes", "name": "Lint notes",
           "about": "Checks release notes."}
# What Haskap gives for each of the four, and what the card says of it.
FOUR = {
    "agent": ({"as": "agent", **AGENT}, "Save “Code reviewer” as an agent?", "nothing in it runs without a model"),
    "workflow": ({"as": "workflow", **FLOW}, "Save “Docs check” as a workflow?", "steps in a fixed order"),
    "entry": ({"as": "entry", **PROGRAM}, "Save “Lint notes” as a custom entry?", "a program that runs without a model"),
    "mix": ({**PROGRAM, "as": "agent", **AGENT}, "Save “Code reviewer” as an agent?", "has the program as its tool"),
}


# Starts a chat in which the person asks to save something and Haskap offers ``a``. Returns: its id.
def offers(w, a: dict) -> str:
    return chat(w, ("call", "propose_save", {"asked": "save this", **a}),
                asks="Good. Please save this so that I can use it again.",
                said="I can save that. The card below says as what; you can change it there.")


# Saves the page as ``name`` in the color schemes ``schemes``, the card in view.
def shot(page, name: str, schemes=("light",)) -> None:
    if not SHOTS.name:
        return
    page.js(f"document.querySelector('{CARD}').scrollIntoView({{block: 'end'}}); return 1")
    for scheme in schemes:
        _media(page, scheme)
        page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 400)); return 1")
        page.shot(SHOTS / f"{name}{'-dark' if scheme == 'dark' else ''}.png")
    _media(page, "light")


# Writes ``name`` in place of the name on the card, by the keyboard.
def rename(page, name: str) -> None:
    page.click("[data-part=ce-name]")
    page.js("document.activeElement.select(); return 1")
    page.type(name)


# Chooses ``kind`` in Save as, as the person does.
def choose(page, kind: str) -> None:
    page.js(f"""const s = document.querySelector('[data-part=ce-as]'); s.focus(); s.value = '{kind}';
        s.dispatchEvent(new Event('change', {{bubbles: true}})); return 1""")


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
@pytest.mark.parametrize("which", list(FOUR))
def test_the_card_says_what_it_is_saved_as(cw, tmp_path, which, width, height):  # noqa: F811
    a, title, why = FOUR[which]
    cid = offers(cw, a)
    page = Page(tmp_path / "chrome", width=width, height=height)
    try:
        card(page, cw, cid, "save")
        got = said(page, CARD)
        assert got["text"].startswith(title) and why in got["text"], got
        assert page.js("return [document.querySelector('[data-part=ce-as]').value,"
                       " document.querySelector('[data-part=ce-name]').value]") == [a["as"], a["name"]]
        assert ("Other agent or model" in got["acts"]) == (which == "entry"), got
        assert ("Plans and other agents can use the program too" in got["text"]) == (which == "mix"), got
        # Nothing cut off or beside the page, and the card's own controls fit in it.
        assert not page.js(SIDE)
        assert not page.js(f"""const c = document.querySelector('{CARD}').getBoundingClientRect();
            return [...document.querySelectorAll('{CARD} :is(button,select,input,p)')].filter(x => x.offsetParent)
              .some(x => {{ const r = x.getBoundingClientRect(); return r.left < c.left - 1 || r.right > c.right + 1; }})""")
        page.js(f"for (const d of document.querySelectorAll('{CARD} details')) d.open = true; return 1")
        shot(page, f"{which}-{width}", ("light", "dark"))
        assert not page.errors, page.errors
    finally:
        page.close()


# What it is can be changed on the card, its name stays, and one it cannot be says why and has no Save.
def test_what_it_is_can_be_changed(cw, tmp_path):  # noqa: F811
    from harness.catalog import custom

    cid = offers(cw, FOUR["mix"][0])
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        card(page, cw, cid, "save")
        rename(page, "Release notes")
        choose(page, "entry")
        got = said(page, CARD)
        assert got["text"].startswith("Save “Release notes” as a custom entry?") and "a program that runs without a model" in got["text"], got
        assert page.js("return document.querySelector('[data-part=ce-name]').value") == "Release notes"
        shot(page, "changed-to-entry")
        choose(page, "workflow")
        got = said(page, CARD)
        assert "It cannot be a workflow: there are no steps here to repeat." in got["text"], got
        assert page.js("return document.querySelector('[data-part=ce-save]').disabled") is True
        assert got["acts"] == ["Save", "Not now"], got
        shot(page, "refused-workflow", ("light", "dark"))
        # Not now: gone, and it does not come back.
        press(page, "[data-part=ce-not-now]", f"!document.querySelector('{CARD}')")
        page.js("npRefresh(); await new Promise(r => setTimeout(r, 1200)); return 1")
        assert not page.js(f"return document.querySelectorAll('{CARD}').length")
        assert custom.listing()["agents"] == {} and not page.errors, page.errors
    finally:
        page.close()


# Save keeps an agent with the person's agents and steps with their workflows; the card says so and
#   opens it.
@pytest.mark.parametrize("which", ["agent", "workflow"])
def test_save_keeps_it_and_opens_it(cw, tmp_path, which):  # noqa: F811
    from harness.catalog import custom
    from harness.record import saved_workflows

    cid = offers(cw, FOUR[which][0])
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        card(page, cw, cid, "save")
        rename(page, "Mine now")
        # The chat drawn again leaves the person where they were typing.
        page.js("npRefresh(); await new Promise(r => setTimeout(r, 1200)); return 1")
        assert page.js("const a = document.activeElement; return [a.dataset.part || '', a.value]") == ["ce-name", "Mine now"]
        press(page, "[data-part=ce-save]", "document.querySelector('[data-part=ce-card][data-kind=saved]')")
        text = said(page, CARD)["text"]
        assert f"“Mine now” is saved as your {which}." in text, text
        names = [a.name for a in custom.listing()["agents"].values()] if which == "agent" else [
            w["name"] for w in saved_workflows.every()]
        assert names == ["Mine now"]
        shot(page, f"saved-{which}")
        press(page, "[data-part=ce-saved-open]", "/Mine now/.test(document.querySelector('main').innerText)"
              f" && !document.querySelector('{CARD}')")
        assert not page.errors, page.errors
    finally:
        page.close()


# A reason Save gives stays on the card with what was typed.
def test_a_taken_name_is_said_on_the_card(cw, tmp_path):  # noqa: F811
    from harness.catalog import custom

    custom.create({**AGENT["agent"], "name": "Taken"})
    cid = offers(cw, FOUR["agent"][0])
    page = Page(tmp_path / "chrome", width=390, height=844)
    try:
        card(page, cw, cid, "save")
        rename(page, "Taken")
        press(page, "[data-part=ce-save]", f"[...document.querySelectorAll('{CARD} .problem')].some(p => !p.hidden)")
        assert page.js("return document.querySelector('[data-part=ce-name]').value") == "Taken"
        assert len(custom.listing()["agents"]) == 1 and not page.errors, page.errors
    finally:
        page.close()


def test_the_card_in_arabic(cw, tmp_path, monkeypatch):  # noqa: F811
    from harness.runtime import language

    monkeypatch.setattr(language, "current", lambda: "ar")
    cid = offers(cw, FOUR["mix"][0])
    page = Page(tmp_path / "chrome", width=390, height=844)
    try:
        card(page, cw, cid, "save")
        got = said(page, CARD)
        for english in ("Save", "Not now", "An agent", "instructions", "program", "Plans"):
            assert english not in got["text"], (english, got)
        assert page.js("return document.documentElement.dir") == "rtl" and not page.js(SIDE)
        shot(page, "mix-ar-390")
        choose(page, "workflow")
        shot(page, "refused-ar-390")
        assert not page.errors, page.errors
    finally:
        page.close()
