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


# The Builder's card shows Network in commands Off under its Web search; choosing On makes the
# card unsaved, Save stores it (and a reload shows it On), Cancel would have undone it.
# Documentation's card says its commands never have a network and offers no choice; a profile
# that runs no commands (the Evaluator) shows nothing.
def test_a_built_in_agents_network_in_commands_is_saved_with_its_profile(journey, tmp_path):
    from harness.runtime import search_settings
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, "/#agent-profiles/builder")
        first = page.js("""const b = await until(() => document.getElementById('aprof-net-builder'), 30000);
            return {mode: b.dataset.mode, said: document.getElementById('aprof-net-said-builder').textContent,
                    after: !!(document.getElementById('aprof-ws-builder').compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING),
                    save: document.getElementById('aprof-save-builder').disabled}""")
        page.click("#aprof-net-mode-builder-on + label")
        unsaved = page.js("""return {state: document.getElementById('aprof-status-builder').textContent,
            save: document.getElementById('aprof-save-builder').disabled,
            said: document.getElementById('aprof-net-said-builder').textContent}""")
        _fits(page, "builder-network-on-unsaved", ("#aprof-net-mode-builder", "#aprof-save-builder"),
              "#aprof-net-builder")
        page.click("#aprof-save-builder")
        page.js("await until(() => document.getElementById('aprof-status-builder').textContent === 'Saved.', 30000); return 1")
        saved = search_settings.current().network
        page.js("location.reload(); return 1")
        again = page.js("""const b = await until(() => document.getElementById('aprof-net-builder'), 30000);
            return b.dataset.mode""")
        page.js("location.hash = '#agent-profiles/documentation'; return 1")
        doc = page.js("""const b = await until(() => document.getElementById('aprof-net-documentation'), 30000);
            return {text: b.innerText, radios: b.querySelectorAll('input').length}""")
        _fits(page, "documentation-no-network", ("#aprof-save-documentation",), "#aprof-net-documentation")
        page.js("location.hash = '#agent-profiles/evaluator'; return 1")
        evaluator = page.js("""await until(() => document.getElementById('aprof-save-evaluator'), 30000);
            return !!document.getElementById('aprof-net-evaluator')""")
    finally:
        page.close()
    assert first == {"mode": "off", "said": "Its commands reach the package registries only.",
                     "after": True, "save": True}, first
    assert unsaved["state"] == "Unsaved changes." and not unsaved["save"], unsaved
    assert unsaved["said"].startswith("Its commands may reach the network beyond"), unsaved
    assert saved == {"builder": True} and again == "on"
    assert "never have a network" in doc["text"] and doc["radios"] == 0, doc
    assert evaluator is False


# Workflows lists only the two research workflows in Research & Science (the Investigation and
# Data analysis workflows were removed), and a conversation whose Task Planner turn sent a
# repository reader says so under the reply, in plain words with the result, at desktop and phone
# sizes. The turn's records are written here in the format harness.delegation keeps them.
def test_research_lists_two_workflows_and_a_reader_shows_in_the_conversation(journey, tmp_path):
    from harness.decide import spec_session
    from harness.delegation import durable
    from tests.support.browser import Page

    state = journey["state"]
    s = spec_session.Session(session_id=spec_session.new_session_id(),
                             objective="Make the request timeout configurable")
    spec_session.append(s, "human", s.objective)
    spec_session.append(s, "spec", "Which default should the timeout keep?")
    s.run_ids.append("run-spec-reader")
    spec_session.save(s, state.tickets_root)
    run = state.runs_root / "run-spec-reader"
    node = {"id": "d1", "status": "done", "agent": "repository-reader",
            "profile": "repository-reader", "task": QUESTION, "model": "kimi/kimi-k3",
            "route": "kimi", "parent": "spec", "parent_role": "spec"}
    durable.write_json(durable.tree_path(run), {"format": durable.FORMAT, "nodes": [node]})
    durable.write_json(durable.node_path(run, "d1"), {
        **node, "result": {"report": "Set in app.py.", "findings": ["app.py:2 sets TIMEOUT"]}})
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, "/#workflows")
        got = page.js("""await until(() => document.getElementById('wcard-evidence-research'), 30000);
            const text = document.body.innerText;
            return {inv: text.includes('Investigation'), data: text.includes('Data analysis'),
                    research: !!document.getElementById('wcard-computational-research')}""")
        page.js(f"location.hash = '#session/{s.session_id}'; return 1")
        line = page.js("""const r = await until(() => document.querySelector('[data-part=turn-reader]'), 30000);
            return r.innerText""")
        _fits(page, "conversation-repository-reader", (), "[data-part=turn-reader]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert got == {"inv": False, "data": False, "research": True}, got
    assert line == f"Task Planner asked a repository reader: {QUESTION} It answered with 1 finding.", line
