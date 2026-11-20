# tests/ui/test_condensed_settings_ui.py
# Purpose: Checks every former Settings card and the storage/checker controls in real Chrome.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_settings_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_merged_pages_keep_former_cards_and_save_new_controls(journey, tmp_path, width, height):
    page = _page(journey, tmp_path)
    try:
        page.size(width, height)
        models = page.js("""location.hash = '#settings/models';
          await until(() => document.querySelector('#provider-cards [data-part=provider-route]')
            && document.getElementById('web-search-settings') && document.getElementById('risk-checker-enabled'), 15000);
          return {hash: location.hash,
            groups: [...document.querySelectorAll('[data-part=settings-fold]')].map(x => [x.dataset.group, x.open]),
            providers: !!document.querySelector('[data-part=provider-card]'),
            requests: !!document.querySelector('[data-part=request-ceiling]'),
            tokens: !!document.querySelector('[data-part=token-limits]'),
            searchVisible: !!document.getElementById('ws-fallback').offsetParent}""")
        assert models["hash"] == "#settings/models" and models["providers"]
        assert models["groups"] == [["providers", True], ["search", True], ["voice", True], ["usage", True],
                                    ["checker", True],
                                    ["run-help", True]]
        assert models["searchVisible"] and models["requests"] and models["tokens"]
        checker = page.js("""const box = document.getElementById('risk-checker-enabled'); box.click();
          await until(() => document.getElementById('risk-checker-status').textContent.includes('are off'));
          const off = await api('/api/risk-checker'); box.click();
          await until(() => document.getElementById('risk-checker-status').textContent.includes('are on'));
          return {off: off.enabled, on: (await api('/api/risk-checker')).enabled}""")
        assert checker == {"off": False, "on": True}

        running = page.js("""location.hash = '#settings/running';
          await until(() => document.getElementById('machine-this-pc') && document.getElementById('machine-add'), 15000);
          return {groups: [...document.querySelectorAll('[data-part=settings-fold]')].map(x => [x.dataset.group, x.open]),
            requests: !!document.querySelector('[data-part=request-ceiling]'),
            tokens: !!document.querySelector('[data-part=token-limits]'),
            local: !!document.getElementById('machine-this-pc')}""")
        # Machines is one list (this PC first), not folded groups.
        assert running["groups"] == []
        assert not running["requests"] and not running["tokens"] and running["local"]

        storage = page.js("""location.hash = '#settings/system';
          await until(() => document.getElementById('storage-settings') && document.getElementById('system-checks')
            && document.getElementById('system-removal'), 15000);
          const groups = [...document.querySelectorAll('[data-part=settings-fold]')].map(x => [x.dataset.group, x.open]);
          const input = document.getElementById('storage-limit-gb'); input.value = '2';
          document.getElementById('storage-save').click();
          await until(() => document.getElementById('storage-status').textContent === 'Storage limit saved.');
          const saved = await api('/api/library/storage'); input.value = '';
          document.getElementById('storage-save').click();
          await until(() => document.getElementById('storage-status').textContent === 'Storage limit saved.');
          return {groups, limit: saved.limit_gb, used: Number.isFinite(saved.used), other: Number.isFinite(saved.other_haskap_data),
            summary: document.getElementById('storage-summary').textContent}""")
        # System: Appearance first, then storage and this installation.
        assert storage["groups"] == [["appearance", True], ["storage", True]], storage
        assert storage["limit"] == 2 and storage["used"] and storage["other"]
        assert "no limit" in storage["summary"]

        page.js("location.hash = '#settings/access'; await until(() => document.getElementById('access-devices')); return 1")
        assert page.js("return !!document.getElementById('access-signin')")
        # Appearance (in System; its old address opens System): its conversation settings (the old
        # runs list's History choice went with it).
        page.js("location.hash = '#settings/appearance'; await until(() => location.hash === '#settings/system'"
                " && document.querySelector('#settings-group-appearance [data-part=conversation-settings]')); return 1")
        overflow = page.js("return {width: document.documentElement.scrollWidth, viewport: innerWidth}")
        assert overflow["width"] <= overflow["viewport"]
        assert not page.errors, page.errors
    finally:
        page.close()
