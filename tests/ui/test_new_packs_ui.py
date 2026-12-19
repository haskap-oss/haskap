# tests/ui/test_new_packs_ui.py
# Purpose: Checks in a real Chrome, at 1280 and 390 wide, light and dark, the packs added on
#   2026-11-24 (Matt Pocock Skills, Agent Skills by Addy Osmani, Claude Code Game Studios): their
#   Catalog cards, View workflow (made by, licence, what is off said) and View graph of every entry
#   point, and a plan's card that uses each; and what entries no longer in the catalog left here
#   (made-up folders), named and removed only when asked. Nothing scrolls sideways.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import re

import pytest

from harness.entries import install, install_queue, leftovers, registry, vendor_signins
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("new-packs")
SIZES = ((1280, 900), (390, 844))
PACKS = {"matt-pocock-skills": "software", "agent-skills": "software",
         "claude-code-game-studios": "games"}


# Every scheme and width: nothing scrolls sideways; a picture of each when pictures are kept.
def _sweep(page, name: str, scroll: str = "") -> None:
    for scheme in ("light", "dark"):
        page.call("Emulation.setEmulatedMedia",
                  features=[{"name": "prefers-color-scheme", "value": scheme}])
        for w, h in SIZES:
            page.size(w, h)
            page.js("await new Promise(r => setTimeout(r, 350));"
                    + (f"const x = document.querySelector({scroll!r}); if (x) x.scrollIntoView({{block: 'center'}});"
                       if scroll else "") + " await new Promise(r => setTimeout(r, 150)); return 1")
            wide = page.js("return document.documentElement.scrollWidth - innerWidth")
            assert wide <= 1, (name, scheme, w, wide)
            if SHOTS.name:
                page.shot(SHOTS / f"{name}-{w}-{scheme}.png")
    page.call("Emulation.setEmulatedMedia",
              features=[{"name": "prefers-color-scheme", "value": "light"}])
    page.size(1280, 900)


def _errors(page) -> list:
    return [e for e in page.errors if not re.search(r"ResizeObserver", e)]


@pytest.mark.parametrize("pack_id", sorted(PACKS))
def test_its_card_workflow_and_graphs(journey, tmp_path, pack_id):
    m = registry.get(pack_id).manifest
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog';"
                " await until(() => document.querySelector('[data-part=catalog-card]'), 15000);"
                f" catalogSelect({PACKS[pack_id]!r}, false); return 1")
        card = f"[data-part=catalog-card][data-entry={pack_id}]"
        text = page.js(f"return document.querySelector('{card}').innerText")
        assert m.name in text and "MIT" in text, text
        assert " ".join(m.summary.split())[:50] in " ".join(text.split()), text
        _sweep(page, f"{pack_id}-card", card)
        page.js(f"location.hash = '#catalog/{pack_id}'; await until(() => document.querySelector("
                f"'[data-part=entry-workflow-sheet][data-entry={pack_id}]'), 15000);"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        said = page.js("return document.querySelector('[data-part=entry-workflow-sheet]').innerText")
        assert m.upstream.authors in said and m.upstream.tag in said, said
        for n in m.notices:
            assert " ".join(n.split())[:60] in " ".join(said.split()), (n, said)
        _sweep(page, f"{pack_id}-workflow")
        for p in m.entry_points:
            page.js(f"location.hash = '#catalog'; await new Promise(r => setTimeout(r, 200));"
                    f" location.hash = '#catalog/{pack_id}/graph';"
                    " await until(() => document.querySelector('[data-part=entry-graph-sheet] .g-host svg [data-node]'), 20000);"
                    f" const s = document.querySelector('[data-part=entry-graph-sheet] select');"
                    f" if (s) {{ s.value = {p.id!r}; s.dispatchEvent(new Event('change', {{bubbles: true}})); }}"
                    " await new Promise(r => setTimeout(r, 900)); return 1")
            nodes = page.js("return document.querySelectorAll('[data-part=entry-graph-sheet] [data-node]').length")
            assert nodes >= 5, (p.id, nodes)
            _sweep(page, f"{pack_id}-graph-{p.id}")
        assert not _errors(page), page.errors
    finally:
        page.close()


@pytest.mark.parametrize("pack_id", sorted(PACKS))
def test_a_plans_card_that_uses_it(journey, tmp_path, monkeypatch, pack_id):
    from harness.haskap_agents import planner
    from harness.ui import host_runs
    from tests.haskap_agents.test_haskap_agents import CLAUDE as REF
    from tests.haskap_agents.test_haskap_agents import TASK, opener
    from tests.support import signin
    from tests.support.browser import Page

    m = registry.get(pack_id).manifest
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": REF, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
         "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
    project = tmp_path / "work"
    project.mkdir()
    plan = {**TASK, "plan": [{"entry": pack_id, "entry_point": p.id, "does": p.summary[:90]}
                             for p in m.entry_points[:2]], "alternatives": []}
    op, made = opener([[("call", "propose_task", plan), ("text", "Here is a plan.")]])
    conv = planner.create("Help me", REF, project={"path": str(project), "name": "work"})
    v = planner.first_turn(conv, op)
    assert not made[0].results[0]["isError"], made[0].results
    page = Page(tmp_path / "chrome-plan", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, f"/#planner/{v['id']}")
        page.js("await until(() => document.querySelector('#plan-card #plan-start'), 60000);"
                " await new Promise(r => setTimeout(r, 900)); return 1", timeout=90)
        text = page.js("return document.getElementById('plan-card').innerText")
        assert m.name in text, text
        _sweep(page, f"{pack_id}-plan", "#plan-card")
        assert not _errors(page), page.errors
    finally:
        page.close()


def test_what_a_removed_entry_left_is_named_and_removed_when_asked(journey, tmp_path, monkeypatch):
    installs, accounts = tmp_path / "entries", tmp_path / "entry-accounts"
    monkeypatch.setattr(leftovers, "_root", lambda: installs)
    monkeypatch.setattr(vendor_signins, "root", lambda: accounts)
    monkeypatch.setattr(install_queue, "state_of", lambda e: {
        "installed": False, "state": "not_installed", "size": {"words": "about 1 GB"},
        "job": None})
    (installs / "burp-suite" / "pin").mkdir(parents=True)
    (installs / "burp-suite" / "pin" / "f").write_bytes(b"x" * 3_000_000)
    # Unity's kept sign-in (SteamCMD, once this example, is a catalog entry again since 2026-11-26).
    (accounts / "unity").mkdir(parents=True)
    (accounts / "unity" / "token").write_text("made-up", encoding="utf-8")
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog';"
                " await until(() => document.querySelector('[data-part=catalog-left]'), 15000); return 1")
        rows = page.js("return [...document.querySelectorAll('[data-part=catalog-left]')].map(r => r.innerText)")
        assert len(rows) == 2 and "Burp Suite" in rows[0] and "No longer available" in rows[0], rows
        assert "about 3 MB" in rows[0] and "its saved sign-in" in rows[1], rows
        _sweep(page, "left-behind", "[data-part=catalog-left-behind]")
        page.click("[data-entry=burp-suite] [data-part=catalog-left-remove]")
        got = page.js("""return {focus: document.activeElement.dataset.part,
            asked: document.querySelector('[data-entry=burp-suite] .cat-left-acts').innerText}""")
        assert got["focus"] == "catalog-left-cancel" and "Remove its installation?" in got["asked"], got
        _sweep(page, "left-behind-asked", "[data-part=catalog-left-behind]")
        page.click("[data-entry=burp-suite] [data-part=catalog-left-cancel]")
        assert (installs / "burp-suite").is_dir()
        page.click("[data-entry=burp-suite] [data-part=catalog-left-remove]")
        page.click("[data-entry=burp-suite] [data-part=catalog-left-confirm]")
        page.js("await until(() => !document.querySelector('[data-part=catalog-left][data-entry=burp-suite]'), 8000); return 1")
        assert not (installs / "burp-suite").exists() and (accounts / "unity/token").is_file()
        page.click("[data-entry=unity] [data-part=catalog-left-remove]")
        page.click("[data-entry=unity] [data-part=catalog-left-confirm]")
        page.js("await until(() => !document.querySelector('[data-part=catalog-left-behind]'), 8000); return 1")
        assert not (accounts / "unity").exists()
        # An address of a removed entry leads to the Catalog, with no error.
        page.js("location.hash = '#catalog/burp-suite'; await until(() => location.hash === '#catalog', 8000); return 1")
        assert not _errors(page), json.dumps(page.errors)
    finally:
        page.close()
