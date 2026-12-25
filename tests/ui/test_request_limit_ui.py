# tests/ui/test_request_limit_ui.py
# Purpose: Checks in a real Chrome how many model requests a run may make where a person sets it
#   (page/request_limit.js): Settings, Models for every entry, and one entry's View workflow in
#   the Catalog, which may follow Settings. A number is saved as it is given and one out of range
#   is refused in words; No limit asks first (saying scheduled and Full auto runs have nobody
#   watching), is put back when the person cancels or presses Escape, and is saved when they
#   confirm. And how many steps may work on one plan at once (page/plan_steps.js), a number saved
#   as it is given. What is saved is shown again after a reload. Light and dark, 1280 and 390 wide,
#   nothing scrolling sideways and no script error.
# Used by: pytest (scripts/run_tests.py collects it). A browser test: run this file alone.

from __future__ import annotations

import json

import pytest

from harness.runtime import confine, private_json, request_limit
from harness.subscription import account_slots
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("request-limit")
# The Saved line's words (notifySaved), and a script that takes away one still shown, so the next
# wait reads the next save's.
SAVED = "((document.querySelector('.saved-line .saved-words') || {}).textContent || '')"
FRESH = "document.querySelectorAll('.saved-line').forEach(x => x.remove());"


@pytest.fixture(autouse=True)
def _fresh():
    yield
    f = private_json.config_dir() / "run-requests.json"
    if f.is_file():
        doc = json.loads(f.read_text(encoding="utf-8"))
        doc.pop(request_limit.KEY, None)
        doc.pop(account_slots.KEY, None)
        f.write_text(json.dumps(doc), encoding="utf-8")


def _open_settings(page):
    page.js("location.hash = '#settings/look'; await new Promise(r => setTimeout(r, 200));"
            " location.hash = '#settings/models';"
            " await until(() => document.querySelector('#request-limit-all'), 20000); return 1")


def _open_entry(page, eid):
    page.js(f"""location.hash = '#settings/look'; await new Promise(r => setTimeout(r, 300));
        location.hash = '#catalog/{eid}';
        await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry={eid}] [data-part=request-limit]'), 20000); return 1""")


def _choose(page, field, value):
    page.js(f"""const s = document.querySelector('#{field}'); s.value = {value!r};
        s.dispatchEvent(new Event('change')); await new Promise(r => setTimeout(r, 300)); return 1""")


def _number(page, field, n):
    page.js(f"""const i = document.querySelector('#{field}-number'); i.value = '{n}';
        i.dispatchEvent(new Event('change'));
        await until(() => !/Saving/.test(document.querySelector('#{field}-status').textContent), 8000); return 1""")


def _shows(page, field):
    return page.js(f"""const s = document.querySelector('#{field}'), n = document.querySelector('#{field}-number');
        return {{value: s.value, number: n.value, hidden: n.hidden, status: document.querySelector('#{field}-status').textContent,
                 asks: !!document.querySelector('[data-part=request-limit-confirm]'),
                 options: [...s.options].map(o => o.textContent)}}""")


def _fits(page, tag):
    for width, height in ((1280, 1000), (390, 844)):
        for scheme in ("light", "dark"):
            page.size(width, height)
            page.call("Emulation.setEmulatedMedia",
                      features=[{"name": "prefers-color-scheme", "value": scheme}])
            page.js("const b = document.querySelector('[data-part=request-limit-confirm]') || document.querySelector('[data-part=request-limit]');"
                    " b.scrollIntoView({block: 'center'}); await new Promise(r => setTimeout(r, 300)); return 1")
            wide = page.js("""const boxes = [...document.querySelectorAll('[data-part=request-limit]')].map(b => {
                const r = b.getBoundingClientRect(); return r.left < -1 || r.right > innerWidth + 1 || b.scrollWidth > b.clientWidth + 1; });
                return {page: document.documentElement.scrollWidth > innerWidth + 1, boxes: boxes.some(x => x)}""")
            assert not wide["page"] and not wide["boxes"], (tag, width, wide)
            if SHOTS.name:
                page.shot(SHOTS / f"{tag}-{width}-{scheme}.png")
    page.size(1280, 1000)


def test_every_entrys_limit_in_settings(journey, tmp_path):
    page = _page(journey, tmp_path)
    f = "request-limit-all"
    try:
        page.size(1280, 1000)
        _open_settings(page)
        got = _shows(page, f)
        assert got["value"] == "recommended" and got["hidden"], got
        assert got["options"] == ["Recommended", "A number", "No limit"], got
        # In Usage and spending, right after the spending cap, and no longer in Machines.
        card = page.js("""const c = document.querySelector('#models-limits');
            return {title: c.querySelector('h3').textContent, rows: [...c.querySelectorAll(':scope > [data-part]')].map(r => r.id),
                    text: document.querySelector('#request-limit').innerText}""")
        assert card["title"] == "Usage and spending" and card["rows"][:2] == ["key-cap", "request-limit"], card
        # The line under it says what the chosen choice does, and changes with it.
        assert "Runs stop at each project’s own recommended number of model requests" in card["text"]
        _fits(page, "settings")
        _choose(page, f, "number")
        assert not _shows(page, f)["hidden"]
        assert "Runs stop after this many model requests, unless a project has its own limit" in page.js(
            "return document.querySelector('#request-limit').innerText")
        _number(page, f, 0)
        assert "1 to 1,000,000." in _shows(page, f)["status"]
        _number(page, f, 120)
        # Saved is said in the Saved line above the message box; beside the menu, nothing.
        page.js(f"await until(() => /Saved/.test({SAVED}), 8000); return 1")
        assert _shows(page, f)["status"] == ""
        assert page.js(f"return {SAVED}") == "Saved: Model requests per run."
        assert request_limit.current().all == 120
        _fits(page, "settings-number")
        # No limit asks first; Escape and Cancel put the number back.
        for away in ("document.querySelector('[data-part=request-limit-cancel]').click()",
                     "document.querySelector('[data-part=request-limit-confirm] [data-part=pop-close]').click()",
                     "document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))"):
            _choose(page, f, "none")
            said = page.js("return document.querySelector('[data-part=request-limit-confirm]').textContent")
            assert "Scheduled runs and Full auto runs go on with nobody watching" in said
            assert "time limit still applies" in said
            page.js(away + "; await new Promise(r => setTimeout(r, 300)); return 1")
            got = _shows(page, f)
            assert (got["value"], got["number"], got["asks"]) == ("number", "120", False), (away, got)
            assert request_limit.current().all == 120
        _choose(page, f, "none")
        _fits(page, "confirm")
        page.js(f"{FRESH} document.querySelector('[data-part=request-limit-yes]').click();"
                f" await until(() => /Saved/.test({SAVED}), 8000); return 1")
        assert request_limit.current().all == "none"
        _open_settings(page)
        got = _shows(page, f)
        assert got["value"] == "none" and got["hidden"], got
        page.js(f"{FRESH} return 1")
        _choose(page, f, "recommended")
        page.js(f"await until(() => /Saved/.test({SAVED}), 8000); return 1")
        assert request_limit.current().all == "recommended"
        assert not page.errors, page.errors
    finally:
        page.close()


def test_one_entrys_limit_in_its_view_workflow(journey, tmp_path):
    request_limit.save(90)
    page = _page(journey, tmp_path)
    f = "request-limit-goose"
    try:
        page.size(1280, 1000)
        _open_entry(page, "goose")
        got = _shows(page, f)
        assert got["value"] == "follow" and got["options"] == [
            "Default (90)", "Recommended (60)", "A number", "No limit"], got
        _fits(page, "entry")
        _choose(page, f, "number")
        _number(page, f, 300)
        assert request_limit.current().entries == {"goose": 300}
        _open_entry(page, "goose")
        got = _shows(page, f)
        assert (got["value"], got["number"]) == ("number", "300"), got
        _fits(page, "entry-number")
        _choose(page, f, "none")
        assert "A run of goose may then ask" in page.js(
            "return document.querySelector('[data-part=request-limit-confirm]').textContent")
        page.js(f"{FRESH} document.querySelector('[data-part=request-limit-yes]').click();"
                f" await until(() => /Saved/.test({SAVED}), 8000); return 1")
        assert request_limit.current().entries == {"goose": "none"}
        page.js(f"{FRESH} return 1")
        _choose(page, f, "follow")
        page.js(f"await until(() => /Saved/.test({SAVED}), 8000); return 1")
        assert request_limit.current().entries == {}
        # What Recommended is, in words when it is more than a number; none for one that calls no model.
        _open_entry(page, "ralph-orchestrator")
        said = page.js(
            "return document.querySelector('[data-part=catalog-request-limit]').textContent")
        assert "plan" not in said
        assert "Recommended: 40 for each of its agents' turns." in said
        _fits(page, "entry-note")
        page.js("""location.hash = '#settings/look'; await new Promise(r => setTimeout(r, 300)); location.hash = '#catalog/mermaid-cli';
            await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=mermaid-cli]'), 15000); return 1""")
        assert page.js("return !document.querySelector('[data-part=request-limit]')")
        assert not page.errors, page.errors
    finally:
        page.close()


# What the menu says when it follows Settings, whole at a phone's width for each choice there (its
# longest words included), and a message beside it moves nothing.
@pytest.mark.parametrize("every,words", [("recommended", "Default (Recommended)"),
                                         ("none", "Default (No limit)"),
                                         (1_000_000, "Default (1,000,000)")])
def test_the_default_is_whole_on_a_phone(journey, tmp_path, every, words):
    request_limit.save(every, confirmed=True)
    page = _page(journey, tmp_path)
    f = "request-limit-goose"
    try:
        page.size(390, 844)
        _open_entry(page, "goose")
        assert _shows(page, f)["options"][0] == words
        got = page.js(f"""const s = document.querySelector('#{f}'), c = s.cloneNode(true);
            c.style.maxWidth = 'none'; c.style.position = 'absolute'; c.style.visibility = 'hidden'; s.parentNode.append(c); c.value = 'follow';
            const want = c.offsetWidth; c.remove();
            const st = document.querySelector('#{f}-status'), box = s.closest('[data-part=catalog-request-limit]').getBoundingClientRect();
            const before = [s.getBoundingClientRect().left, s.getBoundingClientRect().top, box.height];
            st.textContent = '1 to 1,000,000.';
            const after = [s.getBoundingClientRect().left, s.getBoundingClientRect().top, s.closest('[data-part=catalog-request-limit]').getBoundingClientRect().height];
            const line = Math.abs((st.getBoundingClientRect().top + st.getBoundingClientRect().bottom) / 2 - (s.getBoundingClientRect().top + s.getBoundingClientRect().bottom) / 2);
            return {{want, has: s.offsetWidth, before, after, line}}""")
        assert got["has"] >= got["want"], got
        assert got["before"] == got["after"] and got["line"] <= 2, got
        assert not page.errors, page.errors
    finally:
        page.close()


def test_the_steps_at_once_on_each_plan_in_settings(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.size(1280, 1000)
        _open_settings(page)
        field = "document.querySelector('#plan-steps-number')"
        assert page.js(f"return {field}.value") == "4"
        assert "Your conversations never wait." in page.js(
            "return document.querySelector('#plan-steps').innerText")
        page.js(f"{field}.value = '40'; {field}.dispatchEvent(new Event('change')); return 1")
        assert page.js("return document.querySelector('#plan-steps-status').textContent") == "1 to 16."
        assert account_slots.cap() == 4
        page.js(f"{FRESH} {field}.value = '6'; {field}.dispatchEvent(new Event('change'));"
                f" await until(() => /Saved/.test({SAVED}), 8000); return 1")
        assert account_slots.cap() == 6
        for width in (1280, 390):
            page.size(width, 900)
            page.js("document.querySelector('#plan-steps').scrollIntoView({block: 'center'});"
                    " await new Promise(r => setTimeout(r, 300)); return 1")
            assert page.js("""const r = document.querySelector('#plan-steps').getBoundingClientRect();
                return r.left >= -1 && r.right <= innerWidth + 1
                  && document.documentElement.scrollWidth <= innerWidth + 1""")
            if SHOTS.name:
                page.shot(SHOTS / f"plan-steps-{width}.png")
        page.size(1280, 1000)
        _open_settings(page)
        assert page.js(f"return {field}.value") == "6"
        assert not page.errors, page.errors
    finally:
        page.close()
