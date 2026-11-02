# tests/ui/test_library_ui.py
# Purpose: Checks Library grid, list, search, sort, multi-delete and storage display in real Chrome.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_workflow_pages import _page


@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
def test_library_grid_list_search_sort_delete_and_storage(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.js("""
          window.libraryCalls = [];
          window.libraryPayload = {items: [
            {id: 'a', sha256: 'a', name: 'a.png', kind: 'figure', size: 20, date: '2026-11-01T00:00:00+00:00',
             uses: [{kind: 'run', run_id: 'run-1', title: 'Run 1', artifact: 'art-a', version: 1,
                     path: '#run/run-1/files/art-a'}], active_run: [], deleted: false},
            {id: 'b', sha256: 'b', name: 'b.txt', kind: 'report', size: 10, date: '2026-10-01T00:00:00+00:00',
             uses: [{kind: 'conversation', conversation_id: 'c-1', title: 'Conversation 1',
                     path: '#conversation/c-1'}], active_run: [], deleted: false},
          ], storage: {used: 30, limit_gb: 1e-6, other_haskap_data: 50,
                       note: 'Haskap checks at write and hand-off boundaries.'}};
          window.confirm = () => true;
          const realFetch = window.fetch;
          window.fetch = async (url, opts) => {
            const text = typeof url === 'string' ? url : url.url;
            if (text.includes('/api/library/delete')) {
              libraryCalls.push({url: text, body: opts && opts.body});
              return new Response(JSON.stringify({ok: true, freed: 30}), {status: 200});
            }
            const visible = libraryState.search ? [] : libraryPayload.items;
            return new Response(JSON.stringify({...libraryPayload, items: visible}), {status: 200,
              headers: {'Content-Type': 'application/json'}});
          };
          await renderLibrary(); return 1;
        """)
        initial = page.js("""return {grid: !!document.querySelector('.lib-grid'),
          storage: document.querySelector('[data-part=library-storage]').innerText,
          cards: [...document.querySelectorAll('[data-part=library-items] article')].map(x => x.dataset.item)}""")
        assert initial["grid"] and initial["cards"] == ["a", "b"]
        assert "30 B" in initial["storage"] and "of 1.0 KB" in initial["storage"]
        page.js("document.querySelector('[data-view=list]').click(); await until(() => document.querySelector('.lib-list')); return 1")
        assert page.js("return !!document.querySelector('.lib-list')")
        page.js("document.querySelector('[data-sort=biggest]').click(); await until(() => document.querySelector('.lib-list')); return 1")
        biggest = page.js("return [...document.querySelectorAll('[data-part=library-items] tbody tr')].map(x => x.dataset.item)")
        assert biggest == ["a", "b"]
        page.js("""const search = document.querySelector('.lib-tools input'); search.value = 'nothing';
          search.dispatchEvent(new Event('change', {bubbles: true})); return 1""")
        assert "No matching files" in page.js("await until(() => document.querySelector('.lib-empty')); return document.querySelector('.lib-empty').innerText")
        page.js("""const search = document.querySelector('.lib-tools input'); search.value = '';
          search.dispatchEvent(new Event('change', {bubbles: true})); await until(() => document.querySelector('.lib-list')); return 1""")
        page.js("""for (const box of document.querySelectorAll('.lib-check')) box.click();
          document.querySelector('.lib-selection button').click(); return 1""")
        deleted = page.js("return libraryCalls")
        assert len(deleted) == 1 and '"ids":["a","b"]' in deleted[0]["body"]
        page.size(390, 844)
        overflow = page.js("return {width: document.documentElement.scrollWidth, viewport: innerWidth}")
        assert overflow["width"] <= overflow["viewport"]
        assert not page.errors, page.errors
    finally:
        page.close()
