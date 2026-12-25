# tests/ui/test_view_agent_ui.py
# Purpose: An agent's @ name and its tidied View agent on the real page (page/myagents.js awAtName,
#   awSkillsRow, awHowToUse; harness.haskap_agents.handles): the @ name stands once, under the
#   name, for every agent but Haskap; Change edits it in place (Enter saves, Escape leaves it), a
#   name another agent has, a reserved one and two words are refused in plain words under the field,
#   and the new one is in the @ list and in the message at once; one empty goes back to the name's
#   own. A saved agent's skills are one line, "7 skills", which opens the list; open from the start
#   when a pack is gone. No Model or Joins row, and Remove, not ×, is how one leaves. The page gives
#   a new agent the same default @ name as the server, in any language. At 1280 and 390, light and
#   dark, and in Arabic. Screenshots (HASKAP_TEST_SHOTS, view-agent-names).
# Used by: pytest browser runs; no model or provider is contacted.

from __future__ import annotations

import json

import pytest

from harness.catalog import custom
from harness.haskap_agents import catalog_view, handles
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_model_picker import _media, pytestmark, six  # noqa: F401

SHOTS = shots_folder("view-agent-names")
SKILLS = [{"entry": "superpowers", "skill": n} for n in (
    "brainstorming", "systematic-debugging", "writing-plans", "test-driven-development",
    "verification-before-completion", "executing-plans")] + [{"entry": "premortem", "skill": "premortem"}]

DOC = """await until(() => document.querySelector('.modal.aw-doc [data-part=agent-doc]'), 10000);
await new Promise(r => setTimeout(r, 200));
const m = document.querySelector('.modal.aw-doc'), sh = m.querySelector('.sheet').getBoundingClientRect(), q = s => m.querySelector(s), t = x => x ? x.innerText.trim() : '';
const list = q('[data-part=agent-skills-list]'), open = q('#agent-skills-open');
return {at: t(q('[data-part=agent-handle]')), rows: [...m.querySelectorAll('[data-part=agent-facts] dt')].map(x => x.innerText),
  change: q('#agent-change-handle') ? q('#agent-change-handle').getAttribute('aria-label') : '', text: q('.sheet').innerText,
  skills: t(open), open: open && open.getAttribute('aria-expanded'), listed: list && !list.hidden ? [...list.children].map(x => x.innerText) : [],
  how: t(q('[data-part=agent-how]')), why: t(q('#agent-handle-why')), value: q('#agent-handle-input') ? q('#agent-handle-input').value : null,
  invalid: q('#agent-handle-input') ? q('#agent-handle-input').getAttribute('aria-invalid') : null, focus: document.activeElement.id,
  inside: [...m.querySelectorAll('.aw-pop-head *, .aw-facts *, .aw-how *')].every(x => { const r = x.getBoundingClientRect(); return !r.width || (r.left >= sh.left - 1 && r.right <= sh.right + 1); }),
  side: document.documentElement.scrollWidth > innerWidth + 1}"""


def _shots(page, name):
    for scheme in ("light", "dark"):
        _media(page, scheme)
        if SHOTS.name:
            page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 250)); return 1")
            page.shot(SHOTS / f"{name}-{scheme}.png")
    _media(page, "light")


def _open(page, w, aid):
    signin.open_signed_in(page, w, "/#agent-profiles")
    page.js(f"await until(() => document.querySelector('#agent-card-{aid} [data-part=view-agent]'), 30000); return 1")
    page.click(f"#agent-card-{aid} [data-part=view-agent]")
    return page.js(DOC)


# Types ``text`` in the @ name's field, in place of what is there, and presses Enter.
def _name(page, text):
    page.js("const i = document.getElementById('agent-handle-input'); i.focus(); i.select(); return 1")
    page.type(text)
    page.press("Enter")


@pytest.fixture
def auditor(monkeypatch):
    # (The skill packs count as installed: nothing is installed in a test.)
    monkeypatch.setattr(catalog_view, "skill_problem", lambda *a, **k: "")

    def make(**fields):
        return custom.create({"name": "Security Auditor", "description": "Audits the login code",
                              "purpose": "Audits the login code for security problems.",
                              "instructions": "Read the login code.", "capabilities": ["read_files"],
                              "skills": SKILLS, **fields})
    return make


# A saved agent: its @ name under its name, 7 skills in one line, no Model or Joins; Change with a
# name that is taken, reserved or two words says why; @bob is taken at once by the @ list.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_a_saved_agents_at_name_is_changed_in_place(six, auditor, tmp_path, width, height):  # noqa: F811
    mine = auditor()
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        got = _open(page, six, mine.id)
        assert got["at"] == "@security-auditor" and got["text"].count("@security-auditor") == 1, got
        assert got["rows"] == ["Runs", "Skills", "Made by"] and got["skills"] == "7 skills", got
        assert got["open"] == "false" and got["listed"] == [] and got["inside"] and not got["side"], got
        assert got["how"].endswith("Off keeps it to workflows.\n\nIn a workflow: ask Haskap to use it for a step."), got
        assert "Remove, under In this chat, lets it go." in got["how"] and "×" not in got["how"], got
        _shots(page, f"saved-agent-{width}")
        page.click("#agent-skills-open")
        got = page.js(DOC)
        assert got["open"] == "true" and len(got["listed"]) == 7 and got["listed"][0].startswith("brainstorming"), got
        _shots(page, f"saved-agent-skills-open-{width}")
        page.click("#agent-skills-open")
        assert page.js(DOC)["listed"] == []

        page.click("#agent-change-handle")
        got = page.js(DOC)
        assert got["value"] == "security-auditor" and got["focus"] == "agent-handle-input" and not got["why"], got
        for bad, why in (("critic", "Critic is already called @critic. Choose another."),
                         ("my bob", "An @ name is one word of letters, digits, dashes and underscores."),
                         ("haskap", "@haskap is not an agent’s: @all asks everyone, @haskap is Haskap and @you is you. Choose another.")):
            _name(page, bad)
            page.js("await until(() => document.getElementById('agent-handle-why').innerText, 10000); return 1")
            got = page.js(DOC)
            assert got["why"] == why and got["invalid"] == "true" and got["inside"] and not got["side"], got
            if bad == "critic":
                _shots(page, f"change-at-name-refused-{width}")
        # Escape leaves it as it was, and only the field closes.
        page.press("Escape")
        got = page.js(DOC)
        assert got["at"] == "@security-auditor" and got["focus"] == "agent-change-handle", got
        page.click("#agent-change-handle")
        _name(page, "Bob")
        page.js("await until(() => document.querySelector('[data-part=custom-note]'), 10000); return 1")
        got = page.js(DOC)
        assert got["at"] == "@bob" and got["focus"] == "agent-change-handle", got
        assert page.js("return document.querySelector('[data-part=custom-note] .saved-words').textContent") == \
            "Security Auditor is @bob now."
        assert handles.of(mine.id) == "bob" and custom.get(mine.id).version == 1
        assert {"Security Auditor": "bob"} == page.js(
            "const l = await window.HaskapComposer && (await api('/api/agents/joiners?saved=1')).agents;"
            " return Object.fromEntries(l.filter(a => a.name === 'Security Auditor').map(a => [a.name, a.handle]))")
        _shots(page, f"changed-at-name-{width}")
        # Emptied: its name's own again.
        page.click("#agent-change-handle")
        page.js("const i = document.getElementById('agent-handle-input'); i.value = ''; return 1")
        page.click("#agent-handle-save")
        page.js("await until(() => /@security-auditor/.test((document.querySelector('[data-part=agent-handle]') || {}).innerText || ''), 10000); return 1")
        assert not handles.is_set(mine.id)
        assert not page.errors, page.errors
    finally:
        page.close()


# A built-in guest's @ name can be changed too; Haskap has none.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_a_built_in_guest_and_haskap(six, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        got = _open(page, six, "critic")
        assert got["at"] == "@critic" and got["change"] == "Change Critic’s @ name" and got["rows"] == ["Runs", "Made by"], got
        assert got["how"].split("\n")[-1] == ("Type its @ name in any conversation to bring it in. Remove, "
                                              "under In this chat, lets it go."), got
        assert not got["side"] and got["inside"], got
        _shots(page, f"critic-{width}")
        page.click("#agent-change-handle")
        _shots(page, f"critic-change-at-name-{width}")
        _name(page, "doubter")
        page.js("await until(() => /@doubter/.test((document.querySelector('[data-part=agent-handle]') || {}).innerText || ''), 10000); return 1")
        assert handles.of("critic") == "doubter"
        got = _open(page, six, "haskap")
        assert got["at"] == "" and got["change"] == "" and got["rows"] == ["Runs", "Made by"], got
        assert not page.errors, page.errors
    finally:
        page.close()


# A pack that is gone: the list is open and says so. In Arabic the pop-up is mirrored, the @ name
# keeps its own order.
def test_a_missing_pack_opens_the_list_and_arabic(six, auditor, tmp_path, monkeypatch):  # noqa: F811
    from harness.runtime import language

    mine = auditor()
    monkeypatch.setattr(catalog_view, "skill_problem", lambda *a, **k: "Its pack is not in the catalog any more.")
    monkeypatch.setattr(language, "current", lambda: "ar")
    page = Page(tmp_path / "chrome", width=390, height=844)
    try:
        got = _open(page, six, mine.id)
        assert got["open"] == "true" and len(got["listed"]) == 7 and got["inside"] and not got["side"], got
        page.click("#agent-change-handle")
        assert page.js("""const r = s => document.querySelector(s).getBoundingClientRect();
            return r('.aw-at-field').right >= r('#agent-handle-save').right - 1 && r('#agent-handle-save').left > r('#agent-handle-cancel').left && getComputedStyle(document.querySelector('.aw-at-field')).direction""") == "ltr"
        _shots(page, "saved-agent-ar-390")
        assert not page.errors, page.errors
    finally:
        page.close()


# The @ name the page shows for a name nobody saved yet (awHandle) is the server's (handles.default).
def test_the_page_and_the_server_make_the_same_at_name(six, tmp_path):  # noqa: F811
    names = ["Critic", "Security Reviewer", "Relecteur sécurité", "コードレビュー", "코드 검토", "मेरा सहायक", "مراجع الأمان",
             "Ünïcode  --  Bot!", "All", "@you", "Haskap", "!!!", "a_b", "x" * 80, "Cafe\u0301 bot", "№ 5", "3D artist (v2)"]
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, six, "/")
        got = page.js("return " + json.dumps(names) + ".map(awHandle)")
        assert got == [handles.default(n) for n in names]
        assert not page.errors, page.errors
    finally:
        page.close()
