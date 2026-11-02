# tests/ui/test_workflow_categories_ui.py
# Purpose: Real-Chrome journey for arranging custom workflows into persistent personal categories.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.workflow import custom_workflows as cw
from tests.support import signin
from tests.support.browser import CHROME

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]


def _seed(journey, name):
    return cw.create({"name": name, "stages": [{"workflow": "prepare"}, {"workflow": "implement"},
                                               {"workflow": "independent-review"}]},
                     config=journey["state"]._workflow_config(),
                     config_path=journey["state"].config_path).id


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_custom_workflow_categories_survive_reload_at_desktop_and_phone(journey, tmp_path, width, height):
    from tests.support.browser import Page

    alpha, beta = _seed(journey, "Alpha work"), _seed(journey, "Beta work")
    page = Page(tmp_path / "chrome", width=width, height=height)
    try:
        signin.open_signed_in(page, journey, "/#workflows")
        page.click("#wf-tab-mine")
        page.click("#workflow-category-create")
        page.click("#mywf-category-name")
        page.type("Release work")
        page.click("#mywf-category-save")
        category = page.js("await until(() => document.querySelector('.wf-category[data-category^=cwc-]'), 30000);"
                           " return document.querySelector('.wf-category[data-category^=cwc-]').dataset.category")

        page.click(f"#mywf-category-more-{category}")
        page.click("#mywf-category-rename")
        page.js("const e = document.getElementById('mywf-category-name');"
                " e.value = 'Production work'; e.dispatchEvent(new Event('input', {bubbles: true})); return 1")
        page.click("#mywf-category-save")
        page.js(f"await until(() => document.querySelector('[data-category={category}] .wf-category-head').innerText.includes('Production work'), 30000); return 1")

        for wid in (alpha, beta):
            page.click(f"#mywf-more-{wid}")
            page.click("#mywf-menu-move")
            page.js(f"const e = await until(() => document.getElementById('mywf-move-category'), 30000);"
                    f" e.value = {category!r}; return 1")
            page.click("#mywf-move-save")
            page.js(f"await until(() => document.querySelector('[data-category={category}] #mywf-{wid}'), 30000); return 1")
        page.click(f"#mywf-down-{alpha}")
        ordered = page.js(f"await until(() => document.querySelector('[data-category={category}] [data-part=my-workflow-card]').id === 'mywf-{beta}', 30000);"
                          f" return [...document.querySelectorAll('[data-category={category}] [data-part=my-workflow-card]')]"
                          ".map(c => c.id)")
        assert ordered == [f"mywf-{beta}", f"mywf-{alpha}"], ordered

        page.click(f"#mywf-category-toggle-{category}")
        page.js(f"await until(() => document.querySelector('[data-category-body={category}]').hidden, 30000); return 1")
        collapsed = page.js(f"return (await api('/api/custom/workflows')).categories.find(c => c.id === {category!r}).collapsed")
        assert collapsed is True, collapsed

        page.js("window.__beforeReload = true; location.reload(); return 1")
        page.js("await until(() => !window.__beforeReload && document.getElementById('wf-tab-mine'), 30000); return 1")
        page.click("#wf-tab-mine")
        still = page.js(f"const body = await until(() => document.querySelector('[data-category-body={category}]'), 30000);"
                        f" return {{collapsed: body.hidden,"
                        f"expanded: document.getElementById('mywf-category-toggle-{category}').getAttribute('aria-expanded')}}")
        assert still == {"collapsed": True, "expanded": "false"}, still
        page.click(f"#mywf-category-toggle-{category}")

        page.click(f"#mywf-category-more-{category}")
        page.click("#mywf-category-delete")
        page.click("#mywf-category-delete-confirm")
        loose = page.js("""await until(() => document.querySelector('[data-category=uncategorized]'), 30000);
            return {cards: [...document.querySelectorAll('[data-category=uncategorized] [data-part=my-workflow-card]')].map(c => c.id),
                    named: !!document.querySelector('.wf-category[data-category^=cwc-]'),
                    overflow: document.documentElement.scrollWidth > innerWidth}""")
        assert loose["cards"] == [f"mywf-{beta}", f"mywf-{alpha}"], loose
        assert not loose["named"] and not loose["overflow"], loose
        assert not page.errors, page.errors
    finally:
        page.close()
