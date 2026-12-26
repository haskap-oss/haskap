# tests/ui/test_entry_install_ui.py
# Purpose: Checks installing catalog entries after setup in a real Chrome (harness/ui/page/
#   catalog.js, page/plan.js, page/new_planner.js): a card for an entry not installed says "Not
#   installed · about 2.1 GB" with Install beside View workflow and View graph; Install runs in the
#   background with a thin bar and "Installing Godogen… 40%" on the card, then the card says
#   "Installed · about 2.1 GB"; an install that fails says why in plain words with Try again, which installs it;
#   no room on this computer is said with the numbers. In a conversation, Haskap's questions panel
#   asks "Godogen isn't installed yet (about 2.1 GB). Install it?" ("Install it", "Plan with
#   what's installed", a typed Other, ×); "Install it" starts the install, Haskap's working box
#   says "Waiting for Godogen to install 40%", and the plan comes once it is installed. Uninstall, quiet on
#   an installed card and in View workflow's footer, asks inline first ("Uninstall Godogen? It
#   frees about 2.1 GB. You can install it again any time."), is refused while a run uses it
#   (naming the run), and leaves the card Not installed with Install again, which installs it.
#   A card not installed is greyed by theme tokens (light, dark and Appearance themes), its
#   Install at full strength, its View workflow and View graph still working. Nothing scrolls
#   sideways on a phone.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots.
#
# Installing is the stand-in of tests/support/install_standin.py (the real queue and routes,
# nothing downloaded; what Uninstall removes is the stand-in's folder in the test's own folder,
# never this computer's installations); Haskap's client is the fake host sessions of
# tests/haskap_agents.

from __future__ import annotations

import re

import pytest

from tests.entries.test_entry_uninstall import _running_host_run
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
    assert before["box"] == "" and installed == "Installed · size not known"
    assert "Installing Godogen… 40% · Installing its Python packages" in going["box"], going
    assert going["bar"] == "40" and 0.35 < going["fill"] < 0.45 and going["height"] <= 6, going
    assert going["buttons"] == ["View workflow", "View graph"], going
    assert phone["wide"] <= phone["win"] + 1, phone
    assert done["meta"] == "Installed · about 2.1 GB" and done["buttons"] == ["View workflow", "View graph"], done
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


def test_haskap_asks_to_install_and_waits_for_it_before_it_plans(world, tmp_path, monkeypatch):  # noqa: F811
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
                " await until(() => [...document.querySelectorAll('.np-line')].some(l =>"
                "   /Waiting for Godogen to install 40%/.test(l.innerText)), 60000); return 1", timeout=120)
        waiting = page.js("return {line: [...document.querySelectorAll('.np-line')].map(l => l.innerText)"
                          "  .find(t => /Waiting for Godogen to install/.test(t)) || '',"
                          "  plan: !!document.querySelector('#plan-card [data-part=plan-workflow]')}")
        _shot(page, "waiting-for-install-desktop.png")
        page.size(390, 844)
        phone = page.js("return {wide: document.documentElement.scrollWidth, win: innerWidth}")
        page.size(1280, 900)
        s.release("godogen")
        page.js("await until(() => document.querySelector('#plan-card [data-part=plan-workflow]'), 30000);"
                " document.getElementById('plan-card').scrollIntoView({block: 'start'});"
                # (Start waits for the turn to end, a moment after the plan is on the page.)
                " await until(() => document.getElementById('plan-start').disabled === !document.getElementById('plan-blocked').hidden, 30000);"
                " await new Promise(r => setTimeout(r, 500)); return 1", timeout=90)
        after = page.js(PLAN)
        assert not page.errors, page.errors
    finally:
        s.release_all()
        page.close()
    assert "Godogen isn't installed yet (about 2.1 GB). Install it?" in panel["text"], panel
    assert [o.split("\n")[1] for o in panel["opts"]] == ["Install it", "Plan with what's installed"]
    assert panel["other"] and panel["reject"] and "Skip" not in panel["text"]
    assert s.started == ["godogen"]
    # Haskap waits for the install, saying so in its working box, and plans only once it is in.
    assert waiting["line"].startswith("Waiting for Godogen to install 40%") and not waiting["plan"], \
        waiting
    assert phone["wide"] <= phone["win"] + 1, phone
    assert "Godogen" not in after["blocked"] and not after["step"], after
    assert after["start"] is bool(after["blocked"]), after
    assert "godogen is installed now: propose the plan with it." in made[0].texts[1]


# Godogen's measured size (config/entry-sizes.json), for the stand-in: what uninstalling it frees.
GODOGEN_SIZE = {"godogen": {"bytes": 2_141_454_336, "install": 2_141_179_904, "basis": "measured"}}
# Every card on the shown shelf, as drawn: whether installed, greyed (.cat-card-off), its ground,
# edge, title and words' colours, its opacity and its Install button's colours; and the theme's
# --bg, --raised, --ink, --dim and --faint.
CARDS = """const tok = n => { const p = document.createElement('span'); p.style.color = 'var(' + n + ')';
    document.body.append(p); const c = getComputedStyle(p).color; p.remove(); return c; };
  const shelf = document.querySelector('[data-part=catalog-shelf]:not([hidden])');
  return {tokens: {bg: tok('--bg'), raised: tok('--raised'), ink: tok('--ink'), dim: tok('--dim'), faint: tok('--faint')},
    cards: [...shelf.querySelectorAll('[data-part=catalog-card]')].map(c => {
      const cs = getComputedStyle(c), b = c.querySelector('[data-part=catalog-install-button]');
      return {id: c.dataset.entry, installed: c.dataset.installed === 'true', off: c.classList.contains('cat-card-off'),
        bg: cs.backgroundColor, opacity: cs.opacity, title: getComputedStyle(c.querySelector('h4')).color,
        text: getComputedStyle(c.querySelector('p')).color,
        meta: getComputedStyle(c.querySelector('.cat-meta')).color,
        button: b ? {color: getComputedStyle(b).color, bg: getComputedStyle(b).backgroundColor, opacity: getComputedStyle(b).opacity} : null,
        uninstall: !!c.querySelector('[data-part=catalog-uninstall]')};
    })}"""
# Appearance themes the mixed shelf is drawn in (page/appearance_studio.js's presets: background,
# ink, accent, panel, dim, border), one light and one dark.
THEMES = {"ocean": ["#EAF2F7", "#203541", "#315C73", "#F2F8FC", "#516772", "#C7D8E2"],
          "midnight": ["#11151B", "#EDF1F7", "#ACC4E5", "#1C2430", "#B2C0D2", "#394A60"]}


# Checks the shelf drawn (CARDS): only a card not installed is greyed: its ground the page's
# (--bg, below a card's --raised), its title and words dim, never opacity; its Install in the
# theme's ink on a raised ground, at full opacity. An installed one keeps the card's look.
def _greyed_only_when_not_installed(got: dict, where: str) -> None:
    t = got["tokens"]
    off = [c for c in got["cards"] if not c["installed"]]
    on = [c for c in got["cards"] if c["installed"]]
    assert off and on, (where, got)
    for c in got["cards"]:
        assert c["off"] is (not c["installed"]), (where, c)
        assert c["opacity"] == "1", (where, c)
    for c in off:
        assert c["bg"] == t["bg"] and c["title"] == t["dim"] and c["text"] == t["faint"], (where, c, t)
        assert c["meta"] == t["faint"] and not c["uninstall"], (where, c, t)
        if c["button"]:
            assert c["button"]["color"] == t["ink"] and c["button"]["bg"] == t["raised"], (where, c, t)
            assert c["button"]["opacity"] == "1", (where, c)
    for c in on:
        assert c["bg"] == t["raised"] and c["title"] == t["ink"] and c["button"] is None, (where, c, t)
    assert off[0]["bg"] != on[0]["bg"] and off[0]["title"] != on[0]["title"], (where, off[0], on[0])


# Applies Appearance theme ``name`` (as choosing its tile does, saved on this browser) and draws
# the Catalog's Games and 3D shelf again; None puts back the original look.
def _theme(page, name) -> None:
    import json

    if name:
        keys = ["background", "ink", "accent", "panel", "dim", "border"]
        colors = dict(zip(keys, THEMES[name]))
        prefs = {"version": 1, "palette": "universal", "theme": name,
                 "colors": {"light": colors, "dark": colors}}
        page.js("localStorage.setItem('haskap.appearance.v1', " + json.dumps(json.dumps(prefs)) + "); return 1")
    else:
        page.js("localStorage.removeItem('haskap.appearance.v1'); return 1")
    page.reload()
    page.js("await until(() => document.querySelector('[data-part=catalog-tabs] [data-tab=games]'), 60000);"
            " document.querySelector('[data-part=catalog-tabs] [data-tab=games]').click();"
            " await until(() => " + CARD.replace("{id}", "godogen") + ", 30000);"
            " await new Promise(r => setTimeout(r, 400)); return 1", timeout=90)


# A shelf of installed and not installed cards: only those not installed are greyed, by theme
# tokens, in light, dark and two Appearance themes (Ocean, light; Midnight, dark); their Install is
# at full strength, and View workflow and View graph still open on a greyed card.
def test_cards_not_installed_are_greyed_by_the_theme(world, tmp_path, monkeypatch):  # noqa: F811
    _stand_in(world, tmp_path, monkeypatch)
    s = InstallStandIn(monkeypatch, tmp_path, ["godot-ai"], placed=["godogen"])
    page = _catalog(world, tmp_path, 1440, 900)
    seen = {}
    try:
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            seen[scheme] = page.js(CARDS)
            if SHOTS.name:
                page.js(CARD.replace("{id}", "godogen") + ".scrollIntoView({block: 'center'}); return 1")
                page.shot(SHOTS / f"shelf-mixed-{scheme}.png")
        for name, scheme in (("ocean", "light"), ("midnight", "dark")):
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            _theme(page, name)
            seen[name] = page.js(CARDS)
            if SHOTS.name:
                page.js(CARD.replace("{id}", "godogen") + ".scrollIntoView({block: 'center'}); return 1")
                page.shot(SHOTS / f"shelf-mixed-{name}.png")
        _theme(page, None)
        # A greyed card's View workflow and View graph still open.
        opened = page.js(CARD.replace("{id}", "godot-ai") + ".querySelector('[data-view=workflow]').click();"
                         " await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=\"godot-ai\"] [data-part=catalog-credit] dd'), 15000);"
                         " const foot = document.querySelector('[data-part=entry-workflow-foot]').innerText;"
                         " document.querySelector('[data-part=catalog-pop-close]').click();"
                         " await until(() => !document.querySelector('.modal.cat-pop') && " + CARD.replace("{id}", "godot-ai") + ", 15000);"
                         " const g = " + CARD.replace("{id}", "godot-ai") + ".querySelector('[data-view=graph]');"
                         " if (!g.disabled) { g.click(); await until(() => document.querySelector('[data-part=entry-graph-sheet][data-entry=\"godot-ai\"]'), 15000); }"
                         " return {foot, graph: !g.disabled}", timeout=60)
        page.size(390, 844)
        page.js(CARD.replace("{id}", "godot-ai") + ".scrollIntoView({block: 'center'}); return 1")
        wide = page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        assert not page.errors, page.errors
    finally:
        s.release_all()
        page.close()
    for where, got in seen.items():
        _greyed_only_when_not_installed(got, where)
    assert opened["foot"] == "", opened
    assert not wide


# Uninstall on an installed card asks inline first (Cancel and Escape keep it); refused while a
# run uses it, naming the run, from View workflow's footer; once uninstalled the card says Not
# installed with its size and Install again, greyed; Install again installs it, live on the card.
def test_uninstall_asks_first_then_the_card_offers_install_again(world, tmp_path, monkeypatch):  # noqa: F811
    _stand_in(world, tmp_path, monkeypatch)
    s = InstallStandIn(monkeypatch, tmp_path, placed=["godogen"], sizes_of=GODOGEN_SIZE)
    folder = s.root / "godogen"
    page = _catalog(world, tmp_path, 1440, 900)
    card = CARD.replace("{id}", "godogen")
    run = None
    try:
        before = page.js("const c = " + card + "; const u = c.querySelector('[data-part=catalog-uninstall]');"
                         " return {meta: c.querySelector('.cat-meta').innerText, un: u ? u.innerText : '',"
                         " link: u ? u.classList.contains('link') : false, off: c.classList.contains('cat-card-off'),"
                         " buttons: [...c.querySelectorAll('.cat-card-acts button')].map(b => b.innerText)}")
        # Asked inline; Cancel keeps it.
        page.js(card + ".querySelector('[data-part=catalog-uninstall]').click();"
                " await until(() => " + card + ".querySelector('[data-part=entry-uninstall-ask]'), 15000);"
                " await new Promise(r => setTimeout(r, 100)); return 1")
        asked = page.js("const c = " + card + ";"
                        " return {q: c.querySelector('[data-part=entry-uninstall-question]').innerText,"
                        " buttons: [...c.querySelectorAll('[data-part=entry-uninstall-ask] button')].map(b => b.innerText),"
                        " focus: document.activeElement.dataset.part}")
        page.js(card + ".scrollIntoView({block: 'center'}); return 1")
        if SHOTS.name:
            page.shot(SHOTS / "uninstall-ask-card-1440.png")
        page.press("Escape")
        kept = page.js("return {ask: !!" + card + ".querySelector('[data-part=entry-uninstall-ask]'),"
                       " focus: document.activeElement.dataset.part}")
        # From View workflow's footer, while a run uses it: refused, naming the run.
        run = _running_host_run(world["state"], "hr-platformer", "Make a platformer")
        page.js(card + ".querySelector('[data-view=workflow]').click();"
                " await until(() => document.querySelector('[data-part=entry-workflow-uninstall]'), 15000); return 1")
        foot = page.js("const f = document.querySelector('[data-part=entry-workflow-foot]');"
                       " const b = f.querySelector('button'); return {text: f.innerText, cls: b.className}")
        page.js("document.querySelector('[data-part=entry-workflow-uninstall]').click();"
                " await until(() => document.querySelector('[data-part=entry-workflow-foot] [data-part=entry-uninstall-confirm]'), 15000);"
                " document.querySelector('[data-part=entry-uninstall-confirm]').click();"
                " await until(() => document.querySelector('[data-part=entry-workflow-foot] .problem'), 15000); return 1")
        refused = page.js("return document.querySelector('[data-part=entry-workflow-foot] .problem').innerText")
        if SHOTS.name:
            page.shot(SHOTS / "uninstall-refused-workflow-1440.png")
        page.size(390, 844)
        if SHOTS.name:
            page.shot(SHOTS / "uninstall-refused-workflow-390.png")
        phone_wide = page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1440, 900)
        on_disk = (folder / "pin" / "part").is_file()
        # The run ends; Uninstall again removes it, and the card behind says so at once.
        run.kill()
        run.wait()
        run = None
        page.js("document.querySelector('[data-part=entry-uninstall-confirm]').click();"
                " await until(() => document.querySelector('[data-part=entry-workflow-uninstalled]'), 15000); return 1")
        said = page.js("return document.querySelector('[data-part=entry-workflow-foot]').innerText")
        page.js("document.querySelector('[data-part=catalog-pop-close]').click();"
                " await until(() => !document.querySelector('.modal.cat-pop'), 15000);"
                " await new Promise(r => setTimeout(r, 200)); return 1")
        after = page.js(SEEN.replace("{id}", "godogen"))
        greyed = page.js("return " + card + ".classList.contains('cat-card-off')")
        gone = not folder.exists()
        page.js(card + ".scrollIntoView({block: 'center'}); return 1")
        if SHOTS.name:
            page.shot(SHOTS / "uninstalled-card-1440.png")
        # Install again installs it, and the card shows it live.
        page.js(card + ".querySelector('[data-part=catalog-install-button]').click();"
                " await until(() => " + card + ".querySelector('[data-part=entry-install-bar]'), 30000); return 1", timeout=60)
        s.release("godogen")
        page.js("await until(() => " + card + ".dataset.installed === 'true', 30000); return 1", timeout=60)
        again = page.js("const c = " + card + "; return {meta: c.querySelector('[data-part=catalog-installed]').innerText,"
                        " un: !!c.querySelector('[data-part=catalog-uninstall]'), off: c.classList.contains('cat-card-off')}")
        assert not page.errors, page.errors
    finally:
        if run is not None:
            run.kill()
            run.wait()
        s.release_all()
        page.close()
    assert before["un"] == "Uninstall" and before["link"] and not before["off"], before
    assert re.search(r"Installed · about 2\.1 GB\s+Uninstall$", before["meta"]), before
    assert before["buttons"] == ["View workflow", "View graph"], before
    assert asked["q"] == "Uninstall Godogen? It frees about 2.1 GB. You can install it again any time.", asked
    assert asked["buttons"] == ["Uninstall", "Cancel"] and asked["focus"] == "entry-uninstall-cancel", asked
    assert not kept["ask"] and kept["focus"] == "catalog-uninstall", kept
    assert foot["text"] == "Uninstall" and "ghost" in foot["cls"].split(), foot
    assert refused == ("Godogen can't be uninstalled while the run \u201cMake a platformer\u201d uses it. "
                       "Uninstall it once that run ends."), refused
    assert on_disk and not phone_wide
    assert said == "Godogen is uninstalled. Install it again from its card any time.", said
    assert gone and greyed
    assert after["meta"] == "Not installed · about 2.1 GB", after
    assert after["buttons"] == ["View workflow", "View graph", "Install again"], after
    assert again == {"meta": "Installed · about 2.1 GB", "un": True, "off": False}, again
    assert s.started == ["godogen"]
