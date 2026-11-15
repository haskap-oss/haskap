# tests/journeys/test_workflows_page_journey.py
# Purpose: Checks that a workflow option chosen after reading the Workflows page runs end to
#   end in a real Chrome on the stand-ins, on the current definition shape and without
#   "template" naming.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Uses the journey fixture of tests/conftest.py. From a task's setup the person
# opens Workflows, reads Build (its options), goes back, turns on its Write
# the tests first option in the Workflow box and starts the run. The run reaches review on that stack, and its saved definition has
# the current shape (version 4: the compiled team under workflow, no
# parameters.template). Neither the pages nor the API answers they read carry
# the old "template" naming. HASKAP_TEST_SHOTS names a directory for screenshots
# of each page at desktop (1440x900) and phone (390x844) sizes.

from __future__ import annotations

import json
import re
import time

import pytest

from harness.runtime import confine, sandbox
from tests.journeys.test_ui_journey import _connect_and_describe
from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.support.ui_helpers import START

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# What the page shows and names, without its stylesheet, scripts and inert <template>
# elements (the CSS property grid-template-* and the HTML element name are not names a
# person reads).
PAGE_TEXT = """const b = document.body.cloneNode(true);
  b.querySelectorAll('script, style, template').forEach(e => e.remove());
  return b.outerHTML + '\\n' + location.hash + '\\n' + document.title;"""
# The old workflow "template" naming must not leak. "template injection", the
# Attacker's "template or similar" and the ordinary phrase "LaTeX template" are not old naming.
OLD = re.compile(r"(?<!LaTeX\s)template(?!\s+(?:injection|or similar))", re.IGNORECASE)
SHOTS = shots_folder("workflows-page-journey")


# Takes screenshots of the page at desktop and phone sizes (with the phone's page menu
# open when nav), then returns to the desktop size; does nothing without a screenshot
# folder.
def _shots(page, name: str, nav: bool = False) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    for w, h, tag in ((1440, 900, "desktop"), (390, 844, "phone")):
        page.size(w, h)
        if nav and tag == "phone":
            page.js("document.getElementById('menu').click(); return 1")
        time.sleep(0.5)
        page.shot(SHOTS / f"{name}-{tag}-standin.png")
        if nav and tag == "phone":
            page.js("document.getElementById('closeNav').click(); return 1")
    page.size(1440, 900)


# Returns: Every key or text in value that says "template", with its path.
def _old_names(value, path: str = "") -> list[str]:
    out: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            if OLD.search(str(k)):
                out.append(f"{path}.{k} (key)")
            out += _old_names(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            out += _old_names(v, f"{path}[{i}]")
    elif isinstance(value, str):
        # Upstream names a catalog entry's text quotes (LEAN's sample algorithm, spec-kit's own
        # templates) are not Haskap's old name for a workflow.
        workflow_words = re.sub(r"LaTeX template|local template|unavailable template"
                                r"|BasicTemplateDailyAlgorithm|spec-kit's templates", "", value,
                                flags=re.IGNORECASE)
        if OLD.search(workflow_words):
            out.append(f"{path}: {value[:80]!r}")
    return out


# Turning on Write the tests first puts its part in the setup's stack (no row of its own),
# the run reaches review on version 4 with that stack and a test_design step, and no page, API
# answer or saved definition says "template".
def test_a_workflow_option_chosen_after_the_workflows_page_runs_end_to_end_on_the_current_shape(
        journey, tmp_path):
    from harness.workflow import definition as wf
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome")
    try:
        _connect_and_describe(page, journey)
        sid = page.js("return location.hash.split('/')[1]")
        page.js("await until(() => document.querySelector('#stack-editor .stack-row')"
                " && document.querySelector('[data-part=team-list]:not([aria-busy=true])'), 60000); return 1")
        setup_page = page.js(PAGE_TEXT)
        _shots(page, "setup")
        # The sidebar's page and the setup page's button are both Workflows.
        nav = page.js("const a = document.getElementById('nav-workflows');"
                      " return [a.textContent.trim(), a.getAttribute('href')]")
        page.click("#browse-workflows")
        page.js(f"await until(() => location.hash === '#workflows?task={sid}'"
                " && document.getElementById('workflow-cards'), 30000); return 1")
        listing = page.js("return {title: document.getElementById('title').textContent,"
                          " heading: document.getElementById('workflows-heading').textContent,"
                          " current: document.getElementById('nav-workflows').getAttribute('aria-current'),"
                          " cards: document.querySelectorAll('[data-part=workflow-card]').length}")
        list_page = page.js(PAGE_TEXT)
        _shots(page, "workflows-nav", nav=True)
        page.click("#view-implement")
        page.js(f"await until(() => location.hash === '#workflows/implement?task={sid}'"
                " && document.querySelector('[data-part=workflow-option-list]'), 30000); return 1")
        detail_page = page.js(PAGE_TEXT)
        _shots(page, "workflow-detail")
        page.click("#workflows-back")
        page.js(f"location.hash = '#setup/{sid}'; await until(() => document.querySelector("
                "'#stack-implement input[data-option=tests_first]'), 60000); return 1")
        page.click("#stack-implement input[data-option=tests_first]")
        rows = page.js("""await until(() => document.getElementById('agent-test-engineer')
              && document.querySelector('#stack-editor[data-state=applied]')
              && document.querySelector('[data-part=team-list]:not([aria-busy=true])'), 60000);
            return [...document.querySelectorAll('#stack-editor .stack-row')].map(r => r.dataset.component)""")
        _shots(page, "setup-after-add")
        # What the pages read, as the page reads it.
        answers = page.js(f"""return {{library: await api('/api/library'),
            setup: await api('/api/setup?session={sid}')}}""")
        page.js(START + " await until(() => location.hash.startsWith('#run/'), 30000); return 1")
        run_id = page.js("return location.hash.split('/')[1]")
        page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]'), 240000);"
                " return 1", timeout=300)
        run_page = page.js(PAGE_TEXT)
        answers["run"] = page.js(f"return await api('/api/run/{run_id}')")
        answers["graph"] = page.js(f"return await api('/api/run/{run_id}/graph')")
        assert not page.errors, page.errors
    finally:
        page.close()

    assert nav == ["Workflows", "#workflows"], nav
    assert listing == {"title": "Workflows", "heading": "Workflows", "current": "page",
                       "cards": len(answers["library"]["workflows"])
                       + len(answers["library"]["steps_workflows"])}, listing
    assert rows == ["prepare", "implement", "independent-review"], rows

    # The run executed that stack, on the current definition's shape.
    run_dir = tmp_path / "runs" / run_id
    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    [start] = [e for e in audit if e["event"] == "run_start"]
    saved = wf.load_saved(run_dir)
    assert start["workflow_sha256"] == wf.sha256(saved)
    assert saved["version"] == wf.CURRENT == 4
    assert saved["workflow"] == {"id": "stack", "version": 1, "kind": "build"}
    assert saved["stack"]["components"] == ["prepare", "test-design", "implement",
                                            "independent-review"]
    assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] == ["awaiting_approval"]
    assert "test_design" in {s["id"] for s in saved["steps"]}

    # No "template" naming: not in the saved definition, the API answers or the pages.
    assert _old_names(saved) == []
    for name, answer in answers.items():
        assert _old_names(answer) == [], (name, _old_names(answer)[:5])
    for name, html in (("setup", setup_page), ("workflows", list_page),
                       ("workflow", detail_page), ("run", run_page)):
        assert not OLD.search(html), (name, [html[max(0, m.start() - 60):m.end() + 60]
                                             for m in OLD.finditer(html)][:3])
