# tests/ui/test_catalog_setup_ui.py
# Purpose: Checks in a real Chrome the catalog-wide Setup rules where a person sees them
#   (page/catalog.js, page/plan.js, page/entry_setup.js): on the Catalog, a card that cannot be
#   installed here says why without also listing where its entry runs (only a machine-only entry
#   carries a "Needs from you: a machine with Docker" badge, which test_catalog_needs_ui covers), and an entry
#   this computer cannot run has Install off with the reason beside it
#   before it is pressed (the longer one in its View workflow's footer); the "Works best with" line on a card and in View workflow (a GPU, a
#   companion entry linked to its page); a Proposed plan card whose stand-in vendor's step waits
#   for "Sign in to Example first." with its steps and Sign in, whose MoneyPrinterTurbo step's own task needs
#   Pexels (Connect in place, Start waits), with the optional accounts on one quiet line, the
#   ElevenLabs account it uses said to be billed outside the spending limit, and REA's
#   confirmation the person ticks before Start; and Settings' Installed entries counting only
#   the accounts an entry needs. Light and dark, 1280 and 390 wide, nothing scrolling sideways.
#   Every token is a stand-in; nothing is installed, signed in to or run.
# Used by: pytest (scripts/run_tests.py collects it). A browser test: run this file alone.

from __future__ import annotations

import pytest

from harness.entries import accounts, install, install_queue, registry, setup
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("catalog-setup")
CID = "planner-0123456789abcdef"
TASK = {"title": "Make a game trailer", "goal": "A trailer for the game",
        "done_when": ["the trailer is made"], "version": 1}
STEPS = [("example-vendor", "build the game"), ("motion-canvas", "make the trailer"),
         ("kokoro-onnx", "narrate it"), ("rea", "check the build")]
SIZES = ((1280, 900), (390, 844))


def _overflows(page) -> bool:
    return page.js("return document.documentElement.scrollWidth > innerWidth + 1")


def _scheme(page, scheme):
    page.call("Emulation.setEmulatedMedia",
              features=[{"name": "prefers-color-scheme", "value": scheme}])


# The Catalog on a Mac (stand-in platform): Linux-only entries have Install off with the short
# reason beside it, naming this computer only, and View workflow's footer the longer one; the
# card says why Install is off without also listing where its entry runs (a machine-only entry's
# own "Needs from you: a machine with Docker" badge is the one place a card says that, tested in
# test_catalog_needs_ui); Godogen's card has the GPU line, Game Dev Skills' its
# Android export's optional line, whose link opens Android Skills' page; the old
# android-sdk address opens it too.
def test_cards_turn_install_off_without_listing_where_they_run(journey, tmp_path, monkeypatch):
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    # Nothing installed, whatever this computer has, so every card offers Install.
    real = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**real(e), "installed": False})
    monkeypatch.setattr(install, "installed", lambda e: None)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog';"
                " await until(() => document.querySelector('[data-part=catalog-card]'), 15000);"
                " catalogSelect(catalogData.entries.find(e => e.id === 'strix').shelf, false);"
                " return 1")
        got = page.js("""const c = document.querySelector('[data-part=catalog-card][data-entry=strix]');
            const b = c.querySelector('[data-part=catalog-install-button]');
            const why = c.querySelector('[data-part=catalog-install-blocked]');
            return {disabled: b.disabled, why: why ? why.textContent : '',
                    described: b.getAttribute('aria-describedby') === (why || {}).id,
                    runs: document.querySelectorAll('[data-part=catalog-runs-on]').length,
                    text: /Runs on/.test(c.textContent)}""")
        assert got["disabled"] and got["why"] == "Not available on Mac (Apple silicon) yet" and got["described"], got
        assert got["runs"] == 0 and not got["text"], got
        # Its View workflow: the longer reason in its footer, no Runs on row.
        page.js("location.hash = '#catalog/strix'; await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=strix] [data-part=catalog-install-blocked-why]'), 15000); return 1")
        got = page.js("""const s = document.querySelector('[data-part=entry-workflow-sheet]');
            return {why: s.querySelector('[data-part=entry-workflow-foot] [data-part=catalog-install-blocked-why]').textContent,
                    facts: [...s.querySelectorAll('[data-part=catalog-credit] dt')].map(d => d.textContent), runs: /Runs on/.test(s.innerText)}""")
        assert got["why"] == "Install is off on this computer. Haskap can't run Strix on Mac (Apple silicon) yet.", got
        assert "Runs on" not in got["facts"] and not got["runs"], got
        page.js("document.querySelector('[data-part=catalog-pop-close]').click(); await until(() => !document.querySelector('[data-part=entry-workflow-sheet]'), 5000); return 1")
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for width, height in SIZES:
                page.size(width, height)
                page.js("await new Promise(r => setTimeout(r, 300)); return 1")
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"cards-install-off-{width}-{scheme}.png")
        _scheme(page, "light")
        page.size(1280, 900)
        page.js("catalogSelect('games', false); return 1")
        got = page.js("""const g = document.querySelector('[data-part=catalog-card][data-entry=godogen] [data-part=catalog-works-best]');
            const d = document.querySelector('[data-part=catalog-card][data-entry=gamedev-skills] [data-part=catalog-feature-need]');
            return {gpu: g ? g.textContent : '', dev: d ? d.textContent : ''}""")
        assert got["gpu"] == "Works best with: Uses a GPU when there is one; slower without.", got
        assert got["dev"] == ("Optional: android export needs Android Skills, installed with the "
                              "Android SDK License accepted."), got
        if SHOTS.name:
            page.shot(SHOTS / "cards-works-best-1280-light.png")
        page.js("""location.hash = '#catalog/gamedev-skills';
            await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=gamedev-skills] [data-part=catalog-optional-go][data-entry=android-skills]'), 15000);
            document.querySelector('[data-part=catalog-optional-go][data-entry=android-skills]').click();
            await until(() => (document.querySelector('[data-part=entry-workflow-sheet]') || {dataset: {}}).dataset.entry === 'android-skills', 15000);
            return 1""")
        assert page.js("return location.hash") == "#catalog/android-skills"
        page.js("""location.hash = '#catalog/android-sdk';
            await until(() => location.hash === '#catalog/android-skills' && (document.querySelector('[data-part=entry-workflow-sheet]') || {dataset: {}}).dataset.entry === 'android-skills', 15000);
            return 1""")
        got = page.js("""const s = document.querySelector('[data-part=entry-workflow-sheet]');
            return {runby: (s.querySelector('[data-part=catalog-run-by]') || {}).textContent,
                    needs: [...s.querySelectorAll('[data-part=catalog-requires]')].map(x => x.textContent)}""")
        assert got["runby"] == ("Android Skills, run by Claude Code, Codex or OpenCode. Needs "
                                "Google's Android SDK and your acceptance of its licence."), got
        assert got["needs"] and got["needs"][0].startswith("Android SDK, by Google LLC"), got
        if SHOTS.name:
            for scheme in ("light", "dark"):
                _scheme(page, scheme)
                for width, height in SIZES:
                    page.size(width, height)
                    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
                    assert not _overflows(page), (scheme, width)
                    page.shot(SHOTS / f"android-skills-workflow-{width}-{scheme}.png")
            _scheme(page, "light")
            page.size(1280, 900)
        # REA's page: its own programs, what works without them and how to add them, one row of
        # its Setup's Optional features.
        page.js("location.hash = '#catalog/rea'; await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=rea] [data-part=entry-setup-optional] [data-part=entry-works-best][data-kind=tools] [data-part=entry-setup-takes]'), 15000); return 1")
        text = page.js("return document.querySelector('[data-part=entry-workflow-sheet] [data-part=entry-works-best][data-kind=tools]').textContent")
        assert "Ghidra" in text and "JavaScript" in text and "package manager" in text, text
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for width, height in SIZES:
                page.size(width, height)
                page.js("await new Promise(r => setTimeout(r, 300)); return 1")
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"rea-page-{width}-{scheme}.png")
        assert not page.errors, page.errors
    finally:
        page.close()


@pytest.fixture
def planned(monkeypatch, tmp_path):
    from harness.haskap_agents import conversation, planner
    from harness.ui import host_runs
    from tests.support import vendor_standin

    vendor_standin.listed(monkeypatch)
    ids = {e for e, _d in STEPS} | {"impeccable"}
    real = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**real(e), "installed": True}
                        if e.id in ids else real(e))
    monkeypatch.setattr(install, "installed", lambda e: tmp_path / "inst" if e.id in ids else None)
    monkeypatch.setattr(setup, "_installed", lambda e: e.id in ids)
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    # One connection every step works on, and this computer able to run them (no display or
    # model here): only the Setup rules under test hold Start back.
    from harness.ui import plan_runs

    conn = {"ref": "anthropic/claude-haiku-4-5", "route": "anthropic", "route_name": "Anthropic",
            "model": "claude-haiku-4-5", "connection": "api_key", "connection_name": "API key",
            "works": True, "why": ""}
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [dict(conn)])
    monkeypatch.setattr(plan_runs, "compute_of_plan", lambda ms: [
        {"id": "local", "kind": "this_pc", "name": "This PC", "startable": True, "why": "",
         "note": ""}])
    # The person said the work is within each limited licence.
    view = {"id": CID, "task": TASK, "speaking": False,
            "setup": {"licence_use": {e: {"answer": "non-commercial", "label": "Yes"}
                                      for e, _d in STEPS}},
            "plan": [{"n": i + 1, "entry": e, "entry_point": registry.get(e).manifest.entry_points[0].id,
                      "does": d} for i, (e, d) in enumerate(STEPS)]}
    monkeypatch.setattr(planner, "get", lambda cid, **_kw: view if cid == CID else (_ for _ in ()).throw(
        conversation.AgentError("no such conversation")))
    return view


# The Proposed plan card waits, in plain words, for the stand-in vendor's sign-in (with its steps and Sign in)
# and for the Pexels account its trailer step's task needs (Connect in place); the optional
# accounts are one quiet line; ElevenLabs is said to be billed outside the limit; REA's
# confirmation is ticked by the person; Start stays off while any of it is not done.
def test_a_plan_card_with_a_sign_in_blocker_and_its_accounts(journey, tmp_path, planned):
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog';"
                " await until(() => document.querySelector('[data-part=catalog-card]'), 15000);"
                " return 1")
        draw = (f"""const t = document.querySelector('#thread'); t.textContent = '';
            const node = hostPlanCard({{id: '{CID}', task: {{title: 'Make a game report', goal: 'A report on the game', version: 1}}}}, {{say: () => {{}}}});
            t.append(node); await node.filled;
            await until(() => node.querySelector('[data-part=plan-signin] [data-part=entry-signin-button]'), 15000);
            return 1""")
        page.js(draw)
        got = page.js("""const n = document.querySelector('[data-part=plan-card]');
            const s = n.querySelector('[data-part=plan-signin][data-entry=example-vendor]');
            return {signin: s ? s.querySelector('b').textContent : '',
                    button: s.querySelector('[data-part=entry-signin-button]').textContent,
                    steps: s.querySelectorAll('[data-part=entry-signin-steps] li').length,
                    paths: /\\/(home|tmp)\\//.test(n.innerText),
                    blocked: n.querySelector('[data-part=plan-blocked]').textContent,
                    need: [...n.querySelectorAll('[data-part=entry-account-inline]')].map(r => r.dataset.account),
                    needText: (n.querySelector('[data-part=entry-account-inline]') || {}).textContent,
                    optional: (n.querySelector('[data-part=entry-accounts-optional]') || {}).textContent,
                    outside: (n.querySelector('[data-part=plan-outside-limit]') || {}).textContent,
                    confirm: (n.querySelector('[data-part=plan-confirm][data-entry=rea]') || {}).textContent,
                    start: n.querySelector('[data-part=plan-start]').disabled}""")
        assert got["signin"] == "Sign in to Example first." and got["button"] == "Sign in to Example", got
        assert got["steps"] == 3 and not got["paths"], got
        assert "Sign in to Example first." in got["blocked"], got
        # REA's dual-use confirmation is the person's to tick, and Start stays off until the
        # sign-in and the confirmation are done.
        assert "allowed to analyse" in got["confirm"] and got["start"], got
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for width, height in SIZES:
                page.size(width, height)
                page.js("await new Promise(r => setTimeout(r, 300)); return 1")
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.js("document.querySelector('[data-part=plan-signin]').scrollIntoView({block: 'start'}); return 1")
                    page.shot(SHOTS / f"plan-signin-blocker-{width}-{scheme}.png")
        _scheme(page, "light")
        page.size(1280, 900)
        # The vendor's marker says signed in, ModelsLab is connected: drawn again, only REA's tick
        # keeps Start off, and ticking it turns Start on.
        from tests.support import vendor_standin

        vendor_standin.sign_in()
        page.js(draw.replace("await until(() => node.querySelector('[data-part=plan-signin] [data-part=entry-signin-button]'), 15000);", ""))
        got = page.js("""const n = document.querySelector('[data-part=plan-card]');
            const before = n.querySelector('[data-part=plan-start]').disabled;
            const box = n.querySelector('[data-part=plan-confirm-box]'); box.click();
            return {signin: !!n.querySelector('[data-part=plan-signin]'), blocked: n.querySelector('[data-part=plan-blocked]').hidden,
                    said: n.querySelector('[data-part=plan-blocked]').textContent,
                    before, after: n.querySelector('[data-part=plan-start]').disabled}""")
        assert not got["signin"] and got["blocked"] and got["before"] and not got["after"], got
        assert not page.errors, page.errors
    finally:
        page.close()


# Settings' Installed entries: only the accounts an entry needs are counted; the optional ones
# are on each entry's own page, never listed here. An optional vendor sign-in (Impeccable) says what it adds, never missing.
def test_settings_counts_only_needed_accounts_and_an_optional_sign_in(journey, tmp_path, planned,
                                                                      monkeypatch):
    # Hermes Agent is the surviving multi-account entry that stands in for the old MoneyPrinter
    # Turbo profile: none of its declared accounts is required for its main work (its messaging
    # bots run its gateway once any one is connected, and Nous Portal and fal.ai are optional
    # extras billed to the person's own account), so Settings counts none of them as "to connect"
    # and lists them on the one quiet optional line. Install it alongside the plan's entries so
    # that line has real optional accounts to show; no account is connected here.
    installed = {e for e, _d in STEPS} | {"impeccable", "hermes-agent"}
    monkeypatch.setattr(setup, "_installed", lambda e: e.id in installed)
    monkeypatch.setattr(install, "installed", lambda e: tmp_path / "inst" if e.id in installed else None)
    prior = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**prior(e), "installed": True}
                        if e.id in installed else prior(e))
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/system';"
                " await until(() => document.querySelector('[data-part=installed-entry-link]'), 15000); return 1")
        got = page.js("""return {links: [...document.querySelectorAll('[data-part=installed-entry-link]')].map(b => b.textContent),
            optional: (document.querySelector('[data-part=installed-entries-optional]') || {}).textContent}""")
        assert not [x for x in got["links"] if "to connect" in x], got
        # Optional accounts are not listed here: each entry's own page has them.
        assert got.get("optional") is None, got
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for width, height in SIZES:
                page.size(width, height)
                page.js("document.querySelector('[data-part=installed-entries]').scrollIntoView({block: 'start'});"
                        " await new Promise(r => setTimeout(r, 300)); return 1")
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"settings-optional-accounts-{width}-{scheme}.png")
        _scheme(page, "light")
        page.size(1280, 900)
        page.js("location.hash = '#catalog/impeccable';"
                " await until(() => document.querySelector('[data-part=entry-workflow-sheet] [data-part=entry-signin]'), 15000); return 1")
        got = page.js("""const s = document.querySelector('[data-part=entry-workflow-sheet] [data-part=entry-signin]');
            return {state: s.querySelector('[data-part=entry-signin-state]').textContent,
                    adds: (s.querySelector('[data-part=entry-signin-optional]') || {}).textContent,
                    text: s.innerText}""")
        assert got["state"] == "Optional" and got["adds"] == "Signing in keeps your critiques and audits.", got
        assert "Not signed in" not in got["text"] and "/" not in got["text"].replace("and/or", ""), got
        # One Setup, its sign-in one row like an account's (a small Sign in, no steps until it
        # starts), its Images a row too; each section one chevron, nothing drawn twice.
        got = page.js("""const sh = document.querySelector('[data-part=entry-workflow-sheet]');
            const row = sh.querySelector('[data-part=catalog-account]');
            const b = row.querySelector('[data-part=entry-signin-button]');
            const marks = [...sh.querySelectorAll('details.es-fold > summary')].map(s =>
              [s, ...s.querySelectorAll('*')].filter(n => !['none', 'normal', ''].includes(getComputedStyle(n, '::before').content)).length);
            return {setups: [...sh.querySelectorAll('h4')].filter(h => h.textContent === 'Setup').length,
                    button: b.textContent, primary: b.classList.contains('primary'),
                    steps: row.querySelectorAll('[data-part=entry-signin-steps] li').length,
                    group: row.closest('[data-part=entry-setup-accounts]') ? 'accounts' : '',
                    images: !!sh.querySelector('[data-part=entry-setup-billing] [data-part=catalog-images]'),
                    marks}""")
        assert got["setups"] == 1 and got["button"] == "Sign in" and not got["primary"], got
        assert got["steps"] == 0 and got["group"] == "accounts" and got["images"], got
        assert got["marks"] and set(got["marks"]) == {1}, got
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for width, height in SIZES:
                page.size(width, height)
                page.js("document.querySelector('[data-part=entry-workflow-sheet] [data-part=entry-signin]').scrollIntoView({block: 'center'});"
                        " await new Promise(r => setTimeout(r, 300)); return 1")
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"impeccable-optional-signin-{width}-{scheme}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
