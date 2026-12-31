# tests/ui/test_condensed_settings_ui.py
# Purpose: Checks in real Chrome that every Settings card kept a place in the new layout and that
#   its controls save: the spending cap for pay-per-use keys on Models, the Safety
#   checks on Machines, the storage limit and the installation checks on System, the signed-in
#   browsers on Access & devices; the usage limits and "Before and after a run" are gone.
#   What takes long to count (Haskap's other data) is waited for by its own line alone, on System
#   and in the Library.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import threading

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_settings_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_every_card_has_its_place_and_its_controls_save(journey, tmp_path, width, height):
    page = _page(journey, tmp_path)
    try:
        page.size(width, height)
        models = page.js("""location.hash = '#settings/models';
          await until(() => document.querySelector('#provider-connect [data-part=connect-row]')
            && document.getElementById('key-cap-usd'), 15000);
          return {hash: location.hash,
            gone: !!document.querySelector('[data-part=request-ceiling], [data-part=token-limits], [data-part=run-help-settings], #voice-settings, #risk-checker-enabled, #web-search-settings')}""")
        assert models["hash"] == "#settings/models" and not models["gone"], models
        cap = page.js("""const i = document.getElementById('key-cap-usd'); i.value = '20'; i.dispatchEvent(new Event('change'));
          await until(() => ((document.querySelector('.saved-line .saved-words') || {}).textContent || '').startsWith('Saved'));
          const on = await api('/api/key-spend-cap'); i.value = ''; i.dispatchEvent(new Event('change'));
          await until(() => ((document.querySelector('.saved-line .saved-words') || {}).textContent || '').startsWith('No cap'));
          return {on: on.usd_per_day, off: (await api('/api/key-spend-cap')).usd_per_day}""")
        assert cap == {"on": 20, "off": None}

        checker = page.js("""location.hash = '#settings/machines';
          const sw = await until(() => document.getElementById('risk-checker-enabled'), 15000); sw.click();
          await until(() => document.getElementById('risk-checker-status').textContent.includes('are off'));
          const off = await api('/api/risk-checker'); document.getElementById('risk-checker-enabled').click();
          await until(() => document.getElementById('risk-checker-status').textContent.includes('are on'));
          return {off: off.enabled, on: (await api('/api/risk-checker')).enabled,
            usage: !!document.querySelector('[data-part=request-ceiling], [data-part=token-limits]')}""")
        assert checker == {"off": False, "on": True, "usage": False}

        storage = page.js("""location.hash = '#settings/system';
          await until(() => document.getElementById('storage-settings') && document.getElementById('system-checks')
            && document.getElementById('system-removal'), 15000);
          const input = document.getElementById('storage-limit-gb'); input.value = '2'; input.dispatchEvent(new Event('change'));
          await until(() => ((document.querySelector('.saved-line .saved-words') || {}).textContent || '') === 'Storage limit saved.');
          const saved = await api('/api/library/storage'); input.value = ''; input.dispatchEvent(new Event('change'));
          await until(() => document.getElementById('storage-summary').textContent.includes('no limit'));
          return {limit: saved.limit_gb, used: Number.isFinite(saved.used), other: Number.isFinite(saved.other_haskap_data),
            summary: document.getElementById('storage-summary').textContent,
            conv: !!document.querySelector('[data-part=conversation-settings]'), trash: !!document.getElementById('open-trash')}""")
        assert storage["limit"] == 2 and storage["used"] and storage["other"]
        assert "no limit" in storage["summary"] and storage["conv"] and storage["trash"]

        page.js("location.hash = '#settings/access'; await until(() => document.getElementById('access-devices')); return 1")
        assert page.js("return !!document.getElementById('access-signin')")
        # Appearance's old address opens Voice & look, with the theme tiles and Create a theme.
        page.js("location.hash = '#settings/appearance'; await until(() => location.hash === '#settings/look'"
                " && document.querySelector('#settings-group-appearance .appearance-studio #as-create-theme')); return 1")
        overflow = page.js("return {width: document.documentElement.scrollWidth, viewport: innerWidth}")
        assert overflow["width"] <= overflow["viewport"]
        assert not page.errors, page.errors
    finally:
        page.close()


# Counting what Haskap keeps takes seconds where many runs are kept: the pages are there meanwhile, its line
# shows the loader, a search in the Library does not count again, and the figure comes when it is counted.
def test_the_pages_do_not_wait_for_the_count_of_all_haskap_keeps(journey, tmp_path, monkeypatch):
    from harness.record import library

    go, counts = threading.Event(), []

    def counted(folder):
        counts.append(folder)
        assert go.wait(60)
        return 7 * 1024 * 1024

    monkeypatch.setattr(library, "bytes_below", counted)
    page = _page(journey, tmp_path)
    try:
        got = page.js("""location.hash = '#library';
          const o = await until(() => document.querySelector('[data-part=library-other]'), 15000);
          const first = [o.innerText, !!o.querySelector('.ui-arcs, svg, .ui-in'), !!document.querySelector('.lib-empty, [data-part=library-items]')];
          const s = document.querySelector('.lib-tools input[type=search]'); s.value = 'nothing'; s.onchange();
          await until(() => document.querySelector('.lib-empty h3') && document.querySelector('.lib-empty h3').textContent === 'No matching files', 15000);
          return first""")
        assert got[0].strip().startswith("Other Haskap data") and got[1] and got[2], got
        assert len(counts) == 1
        got = page.js("""location.hash = '#settings/system';
          await until(() => document.getElementById('same-name-switch') && document.getElementById('system-removal'), 15000);
          const o = document.getElementById('storage-other');
          return [document.getElementById('storage-summary').textContent, o.innerText, !!o.querySelector('.ui-in')]""")
        assert "no limit" in got[0] and got[1].strip().startswith("Haskap’s other data") and got[2], got
        assert len(counts) == 1
        go.set()
        assert page.js("""await until(() => !document.querySelector('#storage-other .ui-in'), 15000);
          return document.getElementById('storage-other').textContent""") == "Haskap’s other data 7.0 MB"
        # (Counted a moment ago: shown again at once.)
        assert page.js("""location.hash = '#library';
          const o = await until(() => document.querySelector('[data-part=library-other]'), 15000);
          return o.textContent""") == "Other Haskap data 7.0 MB"
        assert len(counts) == 1 and not page.errors, page.errors
    finally:
        go.set()
        page.close()
