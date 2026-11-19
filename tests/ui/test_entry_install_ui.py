# tests/ui/test_entry_install_ui.py
# Purpose: Checks installing catalog entries after setup in a real Chrome (harness/ui/page/
#   catalog.js, page/plan.js, page/new_planner.js): a card for an entry not installed says "Not
#   installed · about 2.1 GB" with Install beside View workflow and View graph; Install runs in the
#   background with a thin bar and "Installing Godogen… 40%" on the card, then the card says
#   "Installed"; an install that fails says why in plain words with Try again, which installs it;
#   no room on this computer is said with the numbers. In a conversation, Haskap's questions panel
#   asks "Godogen isn't installed yet (about 2.1 GB). Install it?" ("Install it", "Plan with
#   what's installed", a typed Other, ×); "Install it" starts the install, the plan card's step
#   shows "Installing Godogen… 40%" and Start run waits until it is installed. Nothing scrolls
#   sideways on a phone.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots.
#
# Installing is the stand-in of tests/support/install_standin.py (the real queue and routes,
# nothing downloaded); Haskap's client is the fake host sessions of tests/haskap_agents.

from __future__ import annotations

import pytest

from tests.support import signin
from tests.support.browser import CHROME
from tests.support.install_standin import InstallStandIn
from tests.support.shots import shots_folder
from tests.ui.test_haskap_questions_ui import START, _stand_in
from tests.ui.test_proposed_plan_ui import world  # noqa: F401 - the fixture

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("entry-install")
CARD = "document.querySelector('[data-part=catalog-card][data-entry={id}]')"
# The card of entry {id} as drawn: its meta line, its buttons in order, its install box's text, the
# bar's width share and whether it scrolls sideways.
SEEN = """const c = """ + CARD + """;
  const box = c.querySelector('[data-part=catalog-install]'), bar = c.querySelector('[data-part=entry-install-bar]');
  return {meta: c.querySelector('[data-part=catalog-installed]').innerText,
          buttons: [...c.querySelectorAll('.cat-card-acts button')].filter(b => !b.hidden).map(b => b.innerText),
          box: box ? box.innerText : '', bar: bar ? bar.getAttribute('aria-valuenow') : null,
          fill: bar ? bar.firstElementChild.getBoundingClientRect().width / bar.getBoundingClientRect().width : 0,
          height: bar ? bar.getBoundingClientRect().height : 0,
          retry: !!c.querySelector('[data-part=entry-install-retry]'),
          wide: document.documentElement.scrollWidth, win: innerWidth}"""


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.screenshot(SHOTS / name)


# Opens the Catalog on the Games and 3D shelf. Returns: the page.
def _catalog(world, tmp_path, w=1280, h=900):  # noqa: F811
    from tests.support.browser import Page

    page = Page(tmp_path / f"chrome-{w}", width=w, height=h)
    signin.open_signed_in(page, world, "/#catalog")
    page.js("await until(() => document.querySelector('[data-part=catalog-tabs] [data-tab=games]'), 60000);"
            " document.querySelector('[data-part=catalog-tabs] [data-tab=games]').click();"
            " await until(() => " + CARD.replace("{id}", "godogen") + ", 30000); return 1", timeout=90)
    return page


def test_a_card_installs_its_entry_with_its_progress(world, tmp_path, monkeypatch):  # noqa: F811
    _stand_in(world, tmp_path, monkeypatch)
    s = InstallStandIn(monkeypatch, tmp_path, ["godogen", "godot-ai"])
    page = _catalog(world, tmp_path)
    try:
        before = page.js(SEEN.replace("{id}", "godogen"))
        installed = page.js("return " + CARD.replace("{id}", "blender-mcp")
                            + ".querySelector('[data-part=catalog-installed]').innerText")
        page.js(CARD.replace("{id}", "godogen") + ".scrollIntoView({block: 'center'}); return 1")
        _shot(page, "card-not-installed-desktop.png")
        page.js(CARD.replace("{id}", "godogen") + ".querySelector('[data-part=catalog-install-button]').click();"
                " await until(() => /40%/.test(" + CARD.replace("{id}", "godogen") + ".innerText), 30000);"
                " await new Promise(r => setTimeout(r, 500)); return 1", timeout=60)
        going = page.js(SEEN.replace("{id}", "godogen"))
        _shot(page, "card-installing-desktop.png")
        page.size(390, 844)
        page.js(CARD.replace("{id}", "godogen") + ".scrollIntoView({block: 'center'}); return 1")
        phone = page.js(SEEN.replace("{id}", "godogen"))
        _shot(page, "card-installing-phone.png")
        page.size(1280, 900)
        s.release("godogen")
        page.js("await until(() => " + CARD.replace("{id}", "godogen") + ".dataset.installed === 'true', 30000); return 1",
                timeout=60)
        done = page.js(SEEN.replace("{id}", "godogen"))
        # A failure is said in plain words, with Try again, which installs it.
        s.fail("godot-ai", "refused: https://example.org/godot.zip could not be downloaded: timed out")
        page.js(CARD.replace("{id}", "godot-ai") + ".querySelector('[data-part=catalog-install-button]').click();"
                " await until(() => " + CARD.replace("{id}", "godot-ai") + ".querySelector('[data-part=entry-install-retry]'), 30000);"
                " " + CARD.replace("{id}", "godot-ai") + ".scrollIntoView({block: 'center'}); return 1", timeout=60)
        failed = page.js(SEEN.replace("{id}", "godot-ai"))
        _shot(page, "card-failed-desktop.png")
        page.js(CARD.replace("{id}", "godot-ai") + ".querySelector('[data-part=entry-install-retry]').click();"
                " await until(() => " + CARD.replace("{id}", "godot-ai") + ".dataset.installed === 'true', 30000); return 1",
                timeout=60)
        assert not page.errors, page.errors
    finally:
        s.release_all()
        page.close()
    assert before["meta"] == "Not installed · about 2.1 GB", before
    assert before["buttons"] == ["View workflow", "View graph", "Install"], before
    assert before["box"] == "" and installed == "Installed"
    assert "Installing Godogen… 40% · Installing its Python packages" in going["box"], going
    assert going["bar"] == "40" and 0.35 < going["fill"] < 0.45 and going["height"] <= 6, going
    assert going["buttons"] == ["View workflow", "View graph"], going
    assert phone["wide"] <= phone["win"] + 1, phone
    assert done["meta"] == "Installed" and done["buttons"] == ["View workflow", "View graph"], done
    assert failed["retry"] and failed["box"].startswith(
        "Godot AI could not be installed: https://example.org/godot.zip could not be downloaded: "
        "timed out."), failed
    assert s.started == ["godogen", "godot-ai", "godot-ai"]


def test_no_room_is_said_on_the_card_with_the_numbers(world, tmp_path, monkeypatch):  # noqa: F811
    _stand_in(world, tmp_path, monkeypatch)
    InstallStandIn(monkeypatch, tmp_path, ["godogen"], free=1_200_000_000)
    page = _catalog(world, tmp_path)
    try:
        page.js(CARD.replace("{id}", "godogen") + ".querySelector('[data-part=catalog-install-button]').click();"
                " await until(() => " + CARD.replace("{id}", "godogen") + ".querySelector('[data-part=entry-install-error]'), 30000); return 1",
                timeout=60)
        seen = page.js(SEEN.replace("{id}", "godogen"))
        assert not page.errors, page.errors
    finally:
        page.close()
    assert seen["box"].startswith("Not enough free disk space to install Godogen (about 2.1 GB): "
                                  "it needs 3.70 GB free"), seen
    assert "this computer has 1.20 GB free" in seen["box"] and seen["retry"], seen


GAME = {"title": "Make a platformer", "goal": "A playable platformer in the browser",
        "done_when": ["it plays in the browser"], "kill_criteria": ["it does not run"],
        "assumptions": ["Godot 4"],
        "plan": [{"entry": "godogen", "entry_point": "make-game", "does": "make the game"}],
        "alternatives": []}
ASK = {"questions": [{"question": "x", "sets": "install", "entry": "godogen"}]}
# The plan card as drawn: the step's install box, Start, and why it waits.
PLAN = """const c = document.getElementById('plan-card'), st = c.querySelector('[data-part=plan-step-install]');
  return {step: st ? st.innerText : '', start: document.getElementById('plan-start').disabled,
          blocked: document.getElementById('plan-blocked').hidden ? '' : document.getElementById('plan-blocked').innerText,
          wide: document.documentElement.scrollWidth, win: innerWidth}"""


def test_haskap_asks_to_install_and_start_waits_for_it(world, tmp_path, monkeypatch):  # noqa: F811
    from tests.support.browser import Page

    made = _stand_in(world, tmp_path, monkeypatch,
                     [[("call", "propose_task", GAME), ("call", "ask_questions", ASK),
                       ("text", "Godogen does this best; it is not installed yet.")],
                      [("call", "propose_task", GAME), ("text", "Here is the plan.")]])
    s = InstallStandIn(monkeypatch, tmp_path, ["godogen"])
    page = Page(tmp_path / "chrome-ask", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/")
        page.js(START.replace("Fix my login bug", "Make me a platformer"), timeout=120)
        panel = page.js("""const p = document.getElementById('np-survey');
            return {text: p.innerText, opts: [...p.querySelectorAll('.np-survey-opt')].map(o => o.innerText),
                    other: !!p.querySelector('[data-part=np-survey-other]'),
                    reject: !!p.querySelector('[data-part=np-survey-reject]')}""")
        _shot(page, "question-desktop.png")
        page.js("document.querySelector('#np-survey .np-survey-opt[data-n=\"1\"]').click();"
                " await until(() => document.querySelector('#plan-card [data-part=plan-step-install]')"
                "   && /40%/.test(document.querySelector('#plan-card [data-part=plan-step-install]').innerText), 60000);"
                " document.getElementById('plan-card').scrollIntoView({block: 'start'});"
                " await new Promise(r => setTimeout(r, 500)); return 1", timeout=120)
        waiting = page.js(PLAN)
        _shot(page, "plan-installing-desktop.png")
        page.size(390, 844)
        phone = page.js(PLAN)
        _shot(page, "plan-installing-phone.png")
        page.size(1280, 900)
        s.release("godogen")
        page.js("await until(() => document.querySelector('#plan-card [data-part=plan-steps]')"
                "   && !document.querySelector('#plan-card [data-part=plan-step-install]'), 30000);"
                " await new Promise(r => setTimeout(r, 500)); return 1", timeout=60)
        after = page.js(PLAN)
        assert not page.errors, page.errors
    finally:
        s.release_all()
        page.close()
    assert "Godogen isn't installed yet (about 2.1 GB). Install it?" in panel["text"], panel
    assert [o.split("\n")[1] for o in panel["opts"]] == ["Install it", "Plan with what's installed"]
    assert panel["other"] and panel["reject"] and "Skip" not in panel["text"]
    assert s.started == ["godogen"]
    assert "Installing Godogen… 40%" in waiting["step"] and waiting["start"] is True, waiting
    assert "Installing Godogen… 40%. Start run waits for it." in waiting["blocked"], waiting
    assert phone["wide"] <= phone["win"] + 1, phone
    assert "Godogen" not in after["blocked"], after
    assert after["start"] is bool(after["blocked"]), after
    assert "Haskap is installing godogen now" in made[0].texts[1]
