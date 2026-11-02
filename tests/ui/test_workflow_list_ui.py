# tests/ui/test_workflow_list_ui.py
# Purpose: Checks the workflow Library through the real page: concise and generated from
#   the blueprint definitions.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Library lists the workflow blueprints, each with its outcome and how it differs,
# and a delegated blueprint's lead is structure the setup keeps, never a model it fills
# in.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import time
from pathlib import Path

import pytest

from harness.decide import spec_session
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("workflow-list-ui")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
DELEGATED = ["prepare", "test-design", "implement-delegated", "independent-review"]
TICKET = ("# T-1: Fix the total.\n\n<!-- haskap-ticket v2 -->\n"
          "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n## Problem\n\nWrong total.\n\n"
          "## Expected files\n\n- src/total.py\n- tests/test_total.py\n\n"
          "## Definition of done\n\n1. The total is right. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# Opens a signed-in Chrome page of the given size at `path` on the `ui` server and
# returns it.
def _page(ui, tmp_path, size, path):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    signin.open_signed_in(page, ui, path)
    return page


# Saves a screenshot named `name` when HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    time.sleep(0.4)
    page.shot(SHOTS / name)


# The Library's cards are exactly the workflows a person chooses (harness.workflow.blueprints,
# never a part of one) and Haskap's workflows made agent by agent (Design a CAD part) in section order,
# and Build's page shows its own definition, its options and steps with the Haskap
# gates (the independent reviews among them) named apart.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_library_lists_the_components_each_saying_what_it_brings(journey, tmp_path, size):
    from harness.workflow import blueprints

    page = _page(journey, tmp_path, size, "/#workflows")
    try:
        cards = page.js("""await until(() => document.getElementById('workflow-cards'), 30000);
            return [...document.querySelectorAll('[data-part=workflow-card]')].map(c => ({id: c.id, text: c.innerText}))""")
        # Every workflow of the page's categories, each once (their order on the flat list is
        # test_workflow_sections_ui's).
        bps = blueprints.blueprints()
        said = {t["id"]: t for c in blueprints.library_categories()
                for t in c["workflows"] + c["steps_workflows"]}
        assert sorted(c["id"] for c in cards) == sorted(f"wcard-{x}" for x in said)
        from harness.workflow import builtin_workflows

        assert set(said) == set(blueprints.selectable()) | set(builtin_workflows.listing())
        assert "cad-design" in said and not {"investigate", "data-analysis"} & set(said)
        text = {c["id"][len("wcard-"):]: c["text"] for c in cards}
        # A card's words come from the catalogue's presentation file; the
        # definition's full purpose is its workflow page's.
        for x in said:
            assert said[x]["summary"] in text[x] and said[x]["best_for"] in text[x]
        _shot(page, f"workflows-list-{size}.png")
        page.js("document.getElementById('view-implement').click(); return 1")
        steps = page.js("""await until(() => document.querySelector('#workflow-implement ol.flow'), 30000);
            return document.querySelector('#workflow-implement').innerText""")
        assert bps["implement"].purpose in steps
        # Its options, with the agents each brings.
        assert "How builders work" in steps and "As a team" in steps
        assert "Write tests first" in steps
        assert "Builder helper" in steps and "Only with How builders work: As a team." in steps
        for said in ("Uses", "Produces", "Candidate", "Complete when", "Revision",
                     "Haskap around it", "Independent reviews", "Final checks"):
            assert said in steps, said
        # Another workflow's step is not this one's: no review, no research step in its flow.
        flow = page.js("return document.querySelector('#workflow-implement ol.flow').innerText")
        assert "reviewer" not in flow.lower() and "Research" not in flow, flow
        _shot(page, f"workflows-detail-{size}.png")
    finally:
        page.quit()


# The delegated blueprint's lead is structure, never a model: without a saved Lead
# Builder profile the setup reports it missing and blocking; once saved the setup starts
# with it leading.
# Asking the plain blueprint for a lead turns its stack into the delegated one.
def test_delegated_implementation_starts_with_a_lead_builder_only_when_its_profile_is_saved(journey):
    from harness.runtime import agent_profiles as ap

    tickets = Path(journey["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="add it",
                             status="ready")
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    ap.clear("lead-builder")
    st = journey["state"]
    alone = st.setup(s.session_id, stack=DELEGATED)
    assert alone["ok"] and alone["parameters"]["variants"] == {"builder": "lead-builder"}
    lead_missing = [m for m in alone["team"]["missing"] if m["profile"] == "lead-builder"]
    assert lead_missing and all(m["blocks_start"] and m["anchor"] == "#agent-profiles/lead-builder"
                                for m in lead_missing)
    builder = ap.get("builder")
    assert builder is not None
    ap.save("lead-builder", builder.primary, builder.backups)
    led = st.setup(s.session_id, stack=DELEGATED)
    assert led["stack"] == DELEGATED and led["parameters"]["variants"] == {"builder": "lead-builder"}
    assert led["parameters"]["delegation"]["enabled"] is True
    assert not [m for m in led["team"]["missing"] if m["profile"] == "lead-builder"]
    # The plain blueprint has no lead; asking for one makes it the delegated
    # blueprint, so the stack and who leads never disagree.
    plain = DELEGATED[:2] + ["implement"] + DELEGATED[3:]
    assert st.setup(s.session_id, stack=plain)["parameters"]["variants"] == {}
    asked = st.setup(s.session_id, stack=plain, variants={"builder": "lead-builder"})
    assert asked["stack"] == DELEGATED and asked["parameters"]["variants"] == {"builder": "lead-builder"}
