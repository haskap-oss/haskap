# tests/ui/test_builtin_agents_ui.py
# Purpose: Checks in Chrome a built-in agent's Network in commands on Agent profiles (saved with the profile's Save, Documentation without one), the Research & Science cards on Workflows, and the repository reader's line in a conversation.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server on the stand-ins (the journey fixture of tests/conftest.py) with its own
# isolated configuration; what the page saves is read back from harness.runtime.search_settings.
# No model request is sent. HASKAP_TEST_SHOTS names a directory for screenshots
# (builtin-agents/*-standin.png) at 1440x900 and 390x844.

from __future__ import annotations

import pytest

from tests.support import phone_layout, signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("builtin-agents")
SIZES = ((1440, 900, "desktop"), (390, 844, "phone"))
QUESTION = "Where is the request timeout set, and when did it change?"


# Checks the page at each of SIZES (nothing past the screen's edge, the required controls
# reachable; tests/support/phone_layout.py), scrolled to focus, with a screenshot of each when
# HASKAP_TEST_SHOTS is set. Ends at 1440x900.
def _fits(page, name: str, required: tuple[str, ...], focus: str) -> None:
    for w, h, tag in SIZES:
        page.size(w, h)
        phone_layout.settle(page)
        page.js(f"const e = document.querySelector({focus!r}); if (e) e.scrollIntoView({{block: 'center'}});"
                " await new Promise(r => setTimeout(r, 200)); return 1")
        phone_layout.settle(page)
        if SHOTS.name:
            page.shot(SHOTS / f"{name}-{tag}-standin.png")
        got = phone_layout.problems(page, required)
        assert not phone_layout.failures(got), (name, tag, phone_layout.failures(got))
    page.size(1440, 900)
    phone_layout.settle(page)


# Built-ins use the shared Downloads control, not the retired Network switch. A saved choice
# survives reload; Documentation's declared default is Offline and the Evaluator's is Open.
def test_built_in_agents_use_shared_downloads_with_their_profile(journey, tmp_path):
    from harness.runtime import search_settings
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, "/#agent-profiles/builder")
        first = page.js("""const form = await until(() => document.getElementById('aprof-settings-form-builder'), 30000);
            return {fields: [...form.querySelectorAll('.as-field')].map(x => x.dataset.setting),
                    network: !!document.getElementById('aprof-net-builder'),
                    save: document.getElementById('aprof-save-builder').disabled}""")
        page.js("document.getElementById('aprof-settings-form-builder-downloads-registries').click(); return 1")
        unsaved = page.js("""return {state: document.getElementById('aprof-status-builder').textContent,
            save: document.getElementById('aprof-save-builder').disabled}""")
        _fits(page, "builder-downloads-registries-unsaved",
              ("#aprof-settings-form-builder-downloads-registries", "#aprof-save-builder"),
              "#aprof-settings-form-builder")
        page.click("#aprof-save-builder")
        page.js("await until(() => document.getElementById('aprof-status-builder').textContent === 'Saved.', 30000); return 1")
        saved = search_settings.current().trait_of("builder", "downloads")
        page.js("location.reload(); return 1")
        again = page.js("""await until(() => document.getElementById('aprof-settings-form-builder'), 30000);
            return document.getElementById('aprof-settings-form-builder-downloads-registries').checked""")
        page.js("location.hash = '#agent-profiles/documentation'; return 1")
        doc = page.js("""await until(() => document.getElementById('aprof-settings-form-documentation'), 30000);
            return document.querySelector('#agent-profile-documentation [data-setting=downloads]').dataset.value""")
        page.js("location.hash = '#agent-profiles/evaluator'; return 1")
        evaluator = page.js("""await until(() => document.getElementById('aprof-settings-form-evaluator'), 30000);
            return document.querySelector('#agent-profile-evaluator [data-setting=downloads]').dataset.value""")
    finally:
        page.close()
    assert first == {"fields": ["downloads", "communication", "interrupts"],
                     "network": False, "save": True}, first
    assert unsaved["state"] == "Unsaved changes." and not unsaved["save"], unsaved
    assert saved == "registries" and again is True
    assert doc == "offline" and evaluator == "open"

