# tests/ui/test_paid_search_ui.py
# Purpose: Checks Paid web search in Settings, Models, in a real Chrome on the stand-ins: off with no
#   key, one key and several; turning it on asks first, saying it bills the key, in two clicks;
#   the one "Search with" menu lists each connected key with its price and choosing one saves it;
#   what a save says moves no control; a plan that searches is said instead; the @ list's line
#   under the Researcher (cannot search now, would bill a key, none with a plan) and its link's
#   address; and what a run's searches were billed, in its record.
# Used by: pytest (scripts/run_tests.py collects it).
#
# HASKAP_TEST_SHOTS=<folder> keeps a screenshot of each at 1280 and 390, light and dark
# (paid-search/).

from __future__ import annotations

import json

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import search_vendors as sv
from tests.support.shots import shots_folder
from tests.ui.test_settings_ui import _page

SHOTS = shots_folder("paid-search")

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


def _shots(page, name: str, prepare: str = "") -> None:
    if not SHOTS.name:
        return
    for width, height in ((1280, 900), (390, 844)):
        for scheme in ("light", "dark"):
            page.size(width, height)
            page.call("Emulation.setEmulatedMedia",
                      features=[{"name": "prefers-color-scheme", "value": scheme}])
            page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 350));"
                    + prepare + "await new Promise(r => setTimeout(r, 150)); return 1")
            page.shot(SHOTS / f"{name}-{width}-{scheme}.png")
    page.size(1280, 900)
    page.call("Emulation.setEmulatedMedia",
              features=[{"name": "prefers-color-scheme", "value": "light"}])


ROW = "const r = document.getElementById('paid-search'); r.scrollIntoView({block: 'center'});"
READ = """const r = await until(() => document.getElementById('paid-search'), 20000);
  const sw = r.querySelector('#paid-search-on'), sel = r.querySelector('#paid-search-key');
  const shown = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  return {text: r.innerText, on: sw.getAttribute('aria-checked'), sw: shown(sw), menu: shown(sel),
    options: [...sel.options].map(o => [o.value, o.textContent, o.disabled]), value: sel.value,
    wide: document.documentElement.scrollWidth,
    at: shown(sw) ? Math.round(sw.getBoundingClientRect().top - document.getElementById('key-cap').getBoundingClientRect().top) : 0}"""


def _open(page):
    page.js("""location.hash = '#settings/system'; await until(() => document.querySelector('#system-removal'), 20000);
      location.hash = '#settings/models'; await until(() => document.getElementById('paid-search'), 20000);
      await new Promise(r => setTimeout(r, 150)); return 1""")
    return page.js(READ)


def test_off_on_and_one_key_several_keys_or_a_plan(journey, tmp_path):
    from harness.entries import search_service
    from harness.runtime import provider_keys, search_settings

    page = _page(journey, tmp_path)
    try:
        # No key that can search: nothing to turn on, and what to connect.
        page.size(1280, 900)
        for c in sv.KEYS:
            provider_keys.delete(c)
        got = _open(page)
        assert got["on"] == "false" and not got["sw"] and not got["menu"], got
        assert "Connect a plan that can search, or an Anthropic, GLM, Kimi, OpenAI or OpenRouter key" \
            in got["text"]
        _shots(page, "off-no-key", ROW)

        # One key, off: the switch, and what it would do; nothing is billed yet.
        provider_keys.save("openai", sv.KEYS["openai"])
        got = _open(page)
        assert got["sw"] and got["on"] == "false" and not got["menu"]
        assert "It bills your key. No spending cap is set; each run’s own spending limit still applies." \
            in got["text"]
        _shots(page, "off-one-key", ROW)
        # A cap set in its row above is what the row says, and takes nothing's place.
        page.js("""const r = document.getElementById('paid-search'); window.__h = r.offsetHeight;
          const i = document.getElementById('key-cap-usd'); i.value = '20'; i.dispatchEvent(new Event('change', {bubbles: true}));
          await until(() => /counts toward your spending cap/.test(r.innerText), 8000); return 1""")
        assert page.js("return document.getElementById('paid-search').offsetHeight === window.__h")
        page.js("""const i = document.getElementById('key-cap-usd'); i.value = ''; i.dispatchEvent(new Event('change', {bubbles: true}));
          await until(() => /No spending cap is set/.test(document.getElementById('paid-search').innerText), 8000); return 1""")

        # Two clicks: the switch, then the confirm, which says what it bills.
        page.click("#paid-search-on")
        said = page.js("""const s = await until(() => document.querySelector('[data-part=paid-search-confirm]'), 10000);
          return {text: s.innerText, focus: document.activeElement.dataset.part}""")
        assert "bill your OpenAI API key: $10 per 1,000 searches, plus tokens, as of 24 Nov 2026" \
            in said["text"]
        assert "No spending cap is set; each run’s own spending limit still applies." in said["text"]
        assert "each holds about $0.02 until its real cost is known; a search on its way can end " \
            "slightly over" in said["text"], said["text"]
        assert "spending limit" in said["text"] and "Scheduled and Full auto" in said["text"]
        assert said["focus"] == "paid-search-yes"
        assert not search_settings.saved().paid_on
        _shots(page, "confirm")
        # Cancelled, nothing changed.
        page.click("[data-part=paid-search-cancel]")
        assert page.js(READ)["on"] == "false" and not search_settings.saved().paid_on
        page.js("document.getElementById('paid-search-on').click(); await until(() => document.querySelector('[data-part=paid-search-yes]'), 8000); return 1")
        page.click("[data-part=paid-search-yes]")
        page.js("await until(() => document.getElementById('paid-search-on').getAttribute('aria-checked') === 'true', 8000); return 1")
        assert search_settings.saved().paid_on
        got = page.js(READ)
        assert got["menu"] and [o[1] for o in got["options"]] == [
            "OpenAI API · $10 per 1,000 searches, plus tokens"], got
        page.js("await new Promise(r => setTimeout(r, 6500)); return 1")
        _shots(page, "on-one-key", ROW)

        # Several keys: Automatic first, each with its price; a key that cannot is not offered.
        for c in ("anthropic", "kimi", "openrouter"):
            provider_keys.save(c, sv.KEYS[c])
        provider_keys.save("gemini", "AIzaStandinKeyNeverReal000000000000000")
        got = _open(page)
        assert [o[1] for o in got["options"]] == [
            "Automatic (lowest known price first)",
            "Kimi API · $2 per 1,000 searches",
            "OpenRouter API · $7 per 1,000 searches, plus tokens",
            "OpenAI API · $10 per 1,000 searches, plus tokens",
            "Anthropic API · $10 per 1,000 searches, plus tokens"], got
        assert "Now: Kimi API, $2 per 1,000 searches, as of 24 Nov 2026." in got["text"]
        # A connected key that cannot be used is one short line; why opens in place and closes.
        assert "Gemini API can’t be used for this." in got["text"] and "Google's terms" not in got["text"]
        _shots(page, "on-several-keys", ROW)
        place = """const b = e => { const x = document.querySelector(e).getBoundingClientRect(); return [x.x, x.y, x.width, x.height].map(Math.round); };
          return {sw: b('#paid-search-on'), sel: b('#paid-search-key'), cap: b('#key-cap-usd')}"""
        page.js(ROW + "document.querySelector('button[data-part=paid-search-why]').focus(); return 1")
        before = page.js(place)
        page.press("Enter")
        why = page.js("""const b = document.querySelector('button[data-part=paid-search-why]'), r = document.getElementById(b.getAttribute('aria-controls'));
          return {open: b.getAttribute('aria-expanded'), shown: !r.hidden, text: r.innerText, href: r.querySelector('a').href, tag: b.tagName}""")
        assert why["open"] == "true" and why["shown"] and "Google's terms allow" in why["text"]
        assert "read 24 Nov 2026." in why["text"]
        assert why["href"].startswith("https://aistudio.google.com/docs/terms")
        assert page.js(place) == before
        _shots(page, "on-several-keys-why-open", ROW)
        page.size(390, 844)
        hit = page.js("const x = document.querySelector('button[data-part=paid-search-why]').getBoundingClientRect(); return [x.width, x.height]")
        assert min(hit) >= 44, hit
        page.size(1280, 900)
        page.js("document.querySelector('button[data-part=paid-search-why]').click(); return 1")
        assert page.js("return document.getElementById('paid-search-why').hidden")
        # Several such keys are named on the one line, each with its reason.
        provider_keys.save("qwen", "sk-standin-qwen-search-key-000000000")
        got = _open(page)
        assert "Gemini API and Qwen API can’t be used for this." in got["text"]
        page.js("document.querySelector('button[data-part=paid-search-why]').click(); return 1")
        assert page.js("return document.querySelectorAll('#paid-search-why p').length") == 2
        provider_keys.delete("qwen")
        _open(page)

        # Choosing one saves it; what it says moves no control.
        page.js(ROW + "return 1")
        before = page.js("""const b = e => { const x = document.querySelector(e).getBoundingClientRect(); return [x.x, x.y, x.width, x.height].map(Math.round); };
          return {sw: b('#paid-search-on'), sel: b('#paid-search-key'), cap: b('#key-cap-usd'), row: b('#paid-search')}""")
        page.js("""const s = document.getElementById('paid-search-key'); s.value = 'anthropic'; s.dispatchEvent(new Event('change'));
          await until(() => /Saved/.test(document.querySelector('[data-part=paid-search-status]').textContent), 8000); return 1""")
        after = page.js("""const b = e => { const x = document.querySelector(e).getBoundingClientRect(); return [x.x, x.y, x.width, x.height].map(Math.round); };
          return {sw: b('#paid-search-on'), sel: b('#paid-search-key'), cap: b('#key-cap-usd'), row: b('#paid-search')}""")
        assert before == after
        assert search_settings.saved().paid_connection == "anthropic"
        _shots(page, "on-saved", ROW)

        # With a plan that can search: said instead, and the keys stay for when it cannot.
        with pytest.MonkeyPatch.context() as m:
            m.setattr(search_service, "plans", lambda rts=None: [
                {"name": "ChatGPT", "available": False}, {"name": "Claude", "available": True},
                {"name": "Kimi Code", "available": False}, {"name": "GLM Coding", "available": False}])
            got = _open(page)
            assert "Included with your Claude plan." in got["text"]
            _shots(page, "on-with-plan", ROW)

        # Off is one click, with nothing to confirm.
        _open(page)
        page.click("#paid-search-on")
        page.js("await until(() => document.getElementById('paid-search-on').getAttribute('aria-checked') === 'false', 8000); return 1")
        assert not search_settings.saved().paid_on
        _shots(page, "off-several-keys", ROW)

        # On, its key then removed: nothing is billed, and it says so.
        search_settings.save_paid(on=True, confirm=True, connection="")
        for c in (*sv.KEYS, "gemini"):
            provider_keys.delete(c)
        got = _open(page)
        assert got["on"] == "true" and got["sw"] and "nothing is billed" in got["text"], got
        _shots(page, "on-no-key", ROW)
        page.size(390, 844)
        assert page.js(READ)["wide"] <= 390
        # Its address scrolls to it.
        page.js("location.hash = '#settings/models/paid-search'; await until(() => document.activeElement && document.activeElement.id === 'paid-search-on', 10000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


MENTION = """
  const box = document.querySelector('#main textarea, .composer textarea, textarea');
  box.focus(); box.value = ''; box.dispatchEvent(new Event('input', {bubbles: true}));
  await until(() => !document.querySelector('.cmp-mention-opt'), 5000);
  box.value = '@res'; box.selectionStart = box.selectionEnd = box.value.length;
  box.dispatchEvent(new Event('input', {bubbles: true}));
  await until(() => document.querySelector('.cmp-mention-opt'), 10000);"""


def test_the_mention_list_says_what_the_researchers_search_needs_or_bills(journey, tmp_path):
    from harness.entries import search_service
    from harness.runtime import provider_keys, search_settings

    page = _page(journey, tmp_path)

    def line():
        page.js("location.hash = ''; dispatchEvent(new Event('haskap-search-changed')); await until(() => document.querySelector('textarea'), 10000); await new Promise(r => setTimeout(r, 300)); return 1")
        return page.js(MENTION + """
          return [...document.querySelectorAll('.cmp-mention-opt')].map(o => [o.querySelector('.cmp-mention-name').textContent,
            (o.querySelector('[data-part=composer-mention-need]') || {textContent: ''}).textContent])""")

    try:
        for c in sv.KEYS:
            provider_keys.delete(c)
        (got,) = line()
        assert got[0] == "Researcher" and got[1].startswith("* Web search needs a ChatGPT, Claude")
        _shots(page, "mention-none", MENTION)
        provider_keys.save("openai", sv.KEYS["openai"])
        (got,) = line()
        assert "paid web search turned on (your OpenAI API key: $10 per 1,000" in got[1]
        _shots(page, "mention-off", MENTION)
        search_settings.save_paid(on=True, confirm=True)
        (got,) = line()
        assert got[1] == ("* Web search bills your OpenAI API key: $10 per 1,000 searches, plus "
                          "tokens")
        _shots(page, "mention-bills", MENTION)
        # Every other agent's row is as it was.
        page.js("""const box = document.querySelector('textarea'); box.value = '@'; box.selectionStart = box.selectionEnd = 1;
          box.dispatchEvent(new Event('input', {bubbles: true})); await until(() => document.querySelectorAll('.cmp-mention-opt').length > 2, 10000); return 1""")
        assert page.js("return document.querySelectorAll('[data-part=composer-mention-need]').length") == 1
        with pytest.MonkeyPatch.context() as m:
            m.setattr(search_service, "plans", lambda rts=None: [
                {"name": "Claude", "available": True}])
            (got,) = line()
            assert got == ["Researcher", ""]
        # The card's line and its link to the setting.
        got = page.js("""const a = (await api('/api/agents/library')).agents.find(x => x.id === 'researcher');
          const n = catalogOptional(a); document.body.append(n); return {text: n.innerText, go: n.querySelector('button').textContent}""")
        assert "Web search bills your OpenAI API key" in got["text"] and got["go"] == "Change it in Settings"
        assert page.js("document.querySelector('[data-part=catalog-optional-go]').click(); return location.hash") \
            == "#settings/models/paid-search"
        assert not page.errors, page.errors
    finally:
        page.close()


def test_a_runs_record_says_what_its_searches_were_billed(journey, tmp_path):
    page = _page(journey, tmp_path)
    from harness.entries import search_service
    from harness.ui import host_runs

    key = {"billing": "key", "connection": "openai", "key": "OpenAI API", "backend": "x"}
    rows = [{**key, "ts": "2026-11-24T10:00:00+00:00", "query": "haskap hardiness",
             "status": "searched", "searches": 1, "cost_usd": 0.0112389,
             "results": [{"title": "Haskap - Wikipedia", "url": sv.A}]},
            {**key, "ts": "2026-11-24T10:00:09+00:00", "query": "haskap soil", "status": "failed",
             "why": "OpenAI API's search failed (HTTP 500)", "searches": 0, "cost_usd": 0.0238444,
             "cost_estimated": True},
            {**key, "ts": "2026-11-24T10:00:12+00:00", "query": "x", "status": "refused",
             "why": "the spending cap would be passed", "searches": 0, "cost_usd": 0.0}]
    folder = tmp_path / "run"
    folder.mkdir()
    (folder / search_service.LOG).write_text("".join(json.dumps(r) + "\n" for r in rows))
    total = host_runs.paid_search_of(folder)
    assert total["usd"] == pytest.approx(sum(
        r["cost_usd"] for r in host_runs.searches_of(folder) if r["cost_usd"]))
    run = {"events": [{"at": "2026-11-24T10:00:00+00:00", "event": "x", "text": "Started"}],
           "steps": [], "searches": host_runs.searches_of(folder), "paid_search": total}
    try:
        page.js(f"""const b = document.createElement('div'); b.id = 'rec'; b.style.padding = '24px';
          (document.querySelector('#main') || document.body).prepend(b); b.style.background = 'var(--raised)';
          b.style.position = 'fixed'; b.style.inset = '0'; b.style.zIndex = 9999; b.style.overflow = 'auto';
          __DRAW__(b, {json.dumps(run)}); return 1""".replace("__DRAW__", _draw()))
        page.js("document.querySelectorAll('#rec details').forEach(d => { d.open = true; }); return 1")
        text = page.js("return document.getElementById('rec').innerText")
        assert ("1 web search and 1 failed attempt on your OpenAI API key: about $0.035 ($0.0112 "
                "confirmed, the rest estimated)") in text.replace("\n", " "), text
        assert "$0.0112 on your OpenAI API key" in text and "about $0.0238 on your OpenAI API key (estimated)" in text
        assert "at most" not in text
        assert "not billed" in text
        link = page.js("return document.querySelector('#rec a').href")
        assert link == sv.A                      # each result a link to its source
        _shots(page, "run-record")
        assert not page.errors, page.errors
    finally:
        page.close()


# Returns: The page's function that draws a run's record.
def _draw() -> str:
    return "entryRunEvents"
