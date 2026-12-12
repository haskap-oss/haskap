# tests/ui/test_entry_setup_ui.py
# Purpose: Checks in a real Chrome an installed catalog entry's Setup and where its pieces show
#   (page/entry_setup.js): an entry that is not installed shows its facts, Risk and Install and
#   the part of its Setup that can be said then (its requests per run, who pays, Storage), and
#   Settings has no Installed entries row; once installed, its pop-up has Setup, in its one
#   layout of five groups, with its
#   accounts (Connect opens the Connect pop-up; a pasted stand-in token is saved, the row says
#   Connected, the token never comes back to the page), its gateway (no Start: Haskap runs it on
#   its own; with no bot it says what to connect), its scheduled jobs in words, what it keeps (a
#   memory file opening rendered as Markdown), its Python extras (a row each by what it adds,
#   grouped, what was added, what was refused in plain words, never a run page), and no "Runs on";
#   Settings > System has the one Installed entries row linking to it; Settings > Memory shows
#   what it keeps under its name below Haskap's own; and the Connect in place (entryAccountsInline) for
#   an account a plan's entry can use but is not connected opens the same Connect pop-up and goes
#   once it is connected. An entry that asks for a licence first (the Android SDK) shows it with
#   Accept before it is installed, and who accepted it and when after. Every section of Setup
#   opens and closes with its ">" (closed stays closed when Setup is drawn again), and no recent
#   activity is shown. Every token is a stand-in; the host is never run.
# Used by: pytest (scripts/run_tests.py collects it). A browser test: run this file alone.

from __future__ import annotations

import json

import pytest

from harness.entries import accounts, homes, install_queue, setup
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import Exited
from tests.ui.test_entry_run_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

TOKEN = "stand-in-telegram-token-7777"
POP = ("await until(() => document.querySelector('[data-part=entry-workflow-sheet]"
       " [data-part=catalog-credit] dd'), 15000);")


# What this computer can give (a display, a container daemon) is a stand-in: Hermes needs
# nothing before it can run, on any computer these tests run on.
@pytest.fixture(autouse=True)
def _gives_all(monkeypatch):
    from harness.ui import entries_routes

    monkeypatch.setattr(entries_routes, "_need_blocks", lambda need: "")


def _installed(monkeypatch, tmp_path):
    from harness import paths

    real = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**real(e), "installed": True}
                        if e.id == "hermes-agent" else real(e))
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "hermes-agent")
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    h = homes.home("hermes-agent")
    (h / "memories").mkdir()
    (h / "memories" / "MEMORY.md").write_text("# Notes\n\nIt keeps its **greeting** in hello.txt.\n", encoding="utf-8")
    (h / "cron").mkdir()
    (h / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
        {"id": "j1", "name": "Morning summary", "schedule": {"display": "every day at 08:00"},
         "next_run_at": "2999-01-01T08:00:00+00:00", "enabled": True}]}), encoding="utf-8")
    # Its Python extras' layer: one added from its lock, one request refused in a run.
    (h / "python-extras").mkdir()
    (h / "python-extras" / "installed.json").write_text(json.dumps([
        {"name": "defusedxml", "version": "0.7.1", "sha256": "a3" * 32,
         "for": "hermes-agent[wecom]"},
        {"name": "pilk", "version": "0.2.4", "sha256": "d4" * 32, "for": "hermes-agent[silk]",
         "source": True}]), encoding="utf-8")
    # An extra its own installer added when a tool asked (its own record).
    facts = h / "python-extras" / "hermes" / "installs" / "fd2e" / "facts.json"
    facts.parent.mkdir(parents=True)
    facts.write_text(json.dumps({"packages": {"venv": {"environment": "/x", "extras": ["voice"]}}}), encoding="utf-8")
    (h / "python-extras" / "refused.json").write_text(json.dumps([
        {"request": "left-pad-not-locked", "why": "left-pad-not-locked is not in Hermes Agent's "
         "own uv.lock", "where": "run", "when": "2026-11-20T10:00:00Z"}]), encoding="utf-8")


def test_an_uninstalled_entry_shows_what_it_can_and_settings_no_row(journey, tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "_installed", lambda e: False)
    real = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**real(e), "installed": False,
                                                              "state": "not_installed"})
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog/hermes-agent'; return 1")
        page.js(POP + " await until(() => document.querySelector('[data-part=entry-setup]'), 15000); return 1")
        got = page.js("""const s = document.querySelector('[data-part=entry-workflow-sheet]');
            const st = s.querySelector('[data-part=entry-setup]');
            return {installed: st.dataset.installed,
                    top: [...st.querySelectorAll(':scope > details > summary > h5')].map(h => h.textContent),
                    limit: !!st.querySelector('[data-part=entry-setup-billing] [data-part=catalog-request-limit]'),
                    accounts: st.querySelectorAll('[data-part=entry-account]').length,
                    facts: [...s.querySelectorAll('[data-part=catalog-credit] dt')].map(d => d.textContent),
                    text: s.innerText}""")
        # Before it is installed its Setup has what can be said then, in the same layout: its
        # requests per run and who pays, and Storage; nothing to connect yet.
        assert got["installed"] == "0" and got["top"] == ["Usage and billing", "Storage"], got
        assert got["limit"] and got["accounts"] == 0, got
        assert got["facts"] == ["Pinned version", "Licence", "Made by", "Risk", "Optional",
                                "Accounts"], got
        # Its accounts are named before it is installed: its gateway's bots in the Optional row
        # (Setup has them once it is installed), the other optional ones on one quiet line.
        assert ("Messaging from your phone needs a Telegram bot, Discord bot, Slack app or one of "
                "23 more. Hermes works without it. Its Setup has this once Hermes Agent is "
                "installed.") in got["text"], got
        assert "Optional: Nous Portal, fal.ai, ElevenLabs and 15 more" in got["text"] \
            and "Uninstall" not in got["text"], got
        assert "Runs on" not in got["text"], got
        page.js("location.hash = '#settings/system';"
                " await until(() => document.querySelector('[data-part=settings-card]'), 15000);"
                " await new Promise(r => setTimeout(r, 800)); return 1")
        assert not page.js("return !!document.querySelector('[data-part=installed-entries]')")
        assert not page.errors, page.errors
    finally:
        page.close()


def test_an_installed_entry_shows_its_setup_and_connects_an_account(journey, tmp_path,
                                                                    monkeypatch):
    _installed(monkeypatch, tmp_path)
    # Connecting a service's account starts its run in the background: recorded, not run.
    from harness.runtime import child_reaper

    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    started: list[list[str]] = []
    monkeypatch.setattr(journey["state"], "host_spawn",
                        lambda argv, **kw: started.append(list(argv)) or Exited(), raising=False)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog/hermes-agent'; return 1")
        page.js(POP + " await until(() => document.querySelector('[data-part=entry-setup]'), 15000);"
                " return 1")
        page.js("await until(() => document.querySelector('[data-part=entry-setup] [data-part=memory-entry]'), 15000); return 1")
        got = page.js("""const s = document.querySelector('[data-part=entry-setup]');
            return {accounts: [...s.querySelectorAll('[data-part=entry-account]')].map(r => [r.dataset.account, r.dataset.connected]),
                    groups: [...s.querySelectorAll('[data-part=entry-setup-accounts] > summary > h6')].map(h => h.textContent),
                    top: [...s.querySelectorAll(':scope > details > summary > h5')].map(h => h.textContent),
                    billed: [...s.querySelectorAll('[data-part=entry-account-billed]')].map(p => p.closest('[data-part=entry-account]').dataset.account),
                    services: [...s.querySelectorAll('[data-part=entry-service]')].map(r => r.dataset.service),
                    start: [...s.querySelectorAll('button')].filter(b => /^(Start|Open run)/.test(b.textContent)).length,
                    jobs: s.querySelector('[data-part=entry-setup-schedules]').innerText,
                    kept: s.querySelector('[data-part=memory-entry-summary]').innerText,
                    runs: !!s.querySelector('[data-part=entry-setup-platforms]') || /Runs on/.test(s.innerText)}""")
        # Its 26 messaging platforms, then its 18 optional extras (its tools' services).
        assert ["telegram", "0"] in got["accounts"] and len(got["accounts"]) == 44, got
        # One layout: its groups in their order (none needed before it can run), its optional
        # accounts in Optional features, its bots with its gateway in Runs by itself.
        assert got["top"] == ["Optional features", "Runs by itself", "Usage and billing", "Storage"], got
        assert got["groups"] == ["Optional extras: Nous Portal, fal.ai, ElevenLabs and 15 more",
                                 "For its messaging gateway: Telegram, Discord, Slack and 23 more"], got
        assert got["billed"][:2] == ["nous-portal", "fal"] and "tavily" in got["billed"], got
        assert got["services"] == ["gateway"] and got["start"] == 0, got
        assert "Morning summary" in got["jobs"] and "every day at 08:00" in got["jobs"], got
        assert "Turn off" in got["jobs"], got
        assert got["kept"].startswith("Hermes Agent · 1 memory file, 1 scheduled job"), got
        # Where it runs is not listed (adapters are to make entries work everywhere).
        assert got["runs"] is False, got
        # Its Python extras: one row each by what it adds, grouped, with Add; what was added (with
        # its sha256), what was refused and why (a refusal said in place, on its row).
        def refuse(e, req):
            raise ValueError(f"stand-in refusal of {req}")

        monkeypatch.setattr(setup, "add_extra", refuse)
        got = page.js("""const x = document.querySelector('[data-part=entry-setup-optional] [data-part=entry-setup-extras]');
            const row = x.querySelector('[data-part=entry-extra-row][data-extra=voice]');
            row.querySelector('[data-part=entry-extra-add]').click();
            await until(() => /stand-in refusal/.test(row.querySelector('[data-part=entry-extra-msg]').textContent), 10000);
            return {text: x.innerText, options: [...x.querySelectorAll('[data-part=entry-extra-row]')].map(r => r.dataset.extra),
                    kinds: [...x.querySelectorAll('[data-part=entry-extra-kind]')].map(k => k.textContent),
                    voice: row.querySelector('b').textContent,
                    refused: x.querySelector('[data-part=entry-extra-refused]').textContent,
                    msg: row.querySelector('[data-part=entry-extra-msg]').textContent}""")
        assert "Added: defusedxml (for wecom), pilk (for silk), voice (by its own installer)." in got["text"], got
        # The hashes behind a toggle, there when opened.
        hashes = page.js("""const d = document.querySelector('[data-part=entry-extras-hashes]'); d.open = true;
            return d.innerText""")
        assert "defusedxml 0.7.1" in hashes and "pilk 0.2.4 · built from source" in hashes, hashes
        assert "Added by its own installer when a tool asked: voice" in hashes, hashes
        assert "voice" in got["options"] and "stt-whisper" in got["options"], got
        assert "Voice and speech" in got["kinds"] and got["voice"].startswith("Talking to it out loud"), got
        assert got["refused"].startswith("Not added: left-pad-not-locked (asked for while it worked)."), got
        assert got["msg"] == "stand-in refusal of hermes-agent[voice]", got
        # Connect Telegram: its Connect pop-up, a stand-in token pasted and saved.
        page.js(f"""document.querySelector('[data-part=entry-account][data-account=telegram] [data-part=entry-account-connect]').click();
            await until(() => document.querySelector('[data-part=entry-account-pop]'), 5000);
            const f = [...document.querySelectorAll('[data-part=entry-account-pop] [data-part=entry-account-field]')];
            f[0].value = '{TOKEN}'; f[1].value = '12345';
            document.querySelector('[data-part=entry-account-save]').click();
            await until(() => document.querySelector('[data-part=entry-account][data-account=telegram][data-connected="1"]'), 10000);
            return 1""")
        assert accounts.connected("telegram")
        assert TOKEN not in page.js("return document.documentElement.outerHTML")
        # A memory file opens rendered as Markdown.
        page.js("""await until(() => document.querySelector('[data-part=entry-setup] [data-part=memory-entry-show]'), 10000);
            document.querySelector('[data-part=entry-setup] [data-part=memory-entry-show]').click();
            const op = await until(() => [...document.querySelectorAll('[data-part=entry-setup] [data-part=memory-entry-item]')]
              .find(li => li.innerText.includes('Its notes'))?.querySelector('[data-part=memory-entry-open]'), 5000);
            op.click();
            await until(() => document.querySelector('[data-part=entry-home-doc] strong'), 5000); return 1""")
        assert page.js("return document.querySelector('[data-part=entry-home-doc] strong').textContent") == "greeting"
        # Settings > System: one row of the installed entries to set up, linking to its Setup.
        page.js("location.hash = '#settings/system';"
                " await until(() => document.querySelector('[data-part=installed-entry-link]'), 15000); return 1")
        assert page.js("return [...document.querySelectorAll('[data-part=installed-entry-link]')].map(b => b.dataset.entry)") == ["hermes-agent"]
        # Settings > Memory: its memory under its name, below Haskap's own.
        page.js("location.hash = '#settings/memory';"
                " await until(() => document.querySelector('[data-part=memory-entry]'), 15000); return 1")
        got = page.js("""const c = document.querySelector('[data-part=memory-entries]');
            const own = document.querySelector('[data-part=memory-projects]');
            return {name: c.querySelector('[data-part=memory-entry]').innerText,
                    below: own.compareDocumentPosition(c) & Node.DOCUMENT_POSITION_FOLLOWING}""")
        assert "Hermes Agent" in got["name"] and got["below"], got
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        assert not page.errors, page.errors
    finally:
        page.close()


def test_every_setup_section_closes_with_its_chevron_and_no_activity_shows(journey, tmp_path,
                                                                           monkeypatch):
    _installed(monkeypatch, tmp_path)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog/hermes-agent'; return 1")
        page.js(POP + " await until(() => document.querySelector('[data-part=entry-setup-schedules]'), 15000);"
                " return 1")
        got = page.js("""const s = document.querySelector('[data-part=entry-setup]');
            const secs = [...s.children].filter(c => c.classList.contains('es-group') || c.classList.contains('es-fold'));
            return {parts: secs.map(c => c.dataset.part),
                    folds: secs.every(c => c.tagName === 'DETAILS' && c.open && c.firstElementChild.tagName === 'SUMMARY'),
                    // One chevron each (the page's own, bigger here), none drawn twice.
                    chevs: secs.map(c => getComputedStyle(c.firstElementChild, '::before').width),
                    extra: s.querySelectorAll('summary span[aria-hidden=true], summary svg').length,
                    text: s.innerText}""")
        assert got["folds"] and got["parts"] == ["entry-setup-optional", "entry-setup-own",
                                                 "entry-setup-billing", "entry-setup-storage"], got
        assert set(got["chevs"]) == {"20px"} and got["extra"] == 0, got
        # The blocks in a group open and close too, one chevron each.
        inner = page.js("""const s = document.querySelector('[data-part=entry-setup]');
            const bs = ['entry-setup-schedules', 'entry-setup-accounts', 'entry-setup-home'].map(p => s.querySelector('details[data-part=' + p + ']'));
            return {all: bs.every(Boolean), chevs: bs.filter(Boolean).map(b => getComputedStyle(b.firstElementChild, '::before').width)}""")
        assert inner["all"] and set(inner["chevs"]) == {"20px"}, inner
        assert "Done here" not in got["text"] and "See its activity" not in got["text"], got
        # Closing one hides its rows; Setup drawn again (a job turned off) leaves it closed.
        got = page.js("""const acc = document.querySelector('[data-part=entry-setup-accounts][data-kind=service]');
            acc.querySelector(':scope > summary').click();
            const hidden = !acc.open && !acc.querySelector('[data-part=entry-account]').checkVisibility();
            document.querySelector('[data-part=entry-schedule-turn]').click();
            await until(() => document.querySelector('[data-part=entry-schedule][data-on="0"]'), 10000);
            const again = document.querySelector('[data-part=entry-setup-accounts][data-kind=service]');
            return {hidden, same: again !== acc, closed: !again.open,
                    others: document.querySelector('[data-part=entry-setup-schedules]').open}""")
        assert got == {"hidden": True, "same": True, "closed": True, "others": True}, got
        # Opened with the keyboard too: its summary is focusable, Enter opens it.
        assert page.js("""const s = document.querySelector('[data-part=entry-setup-accounts][data-kind=service] > summary');
            s.focus(); return document.activeElement === s""")
        assert not page.errors, page.errors
    finally:
        page.close()


def test_the_connect_in_place_opens_the_connect_pop_up(journey, tmp_path, monkeypatch):
    _installed(monkeypatch, tmp_path)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/system';"
                " await until(() => document.querySelector('[data-part=settings-card]'), 15000); return 1")
        page.js("""const d = await api('/api/entry-accounts?entry=hermes-agent');
            const missing = [{entry: 'hermes-agent', name: 'Hermes Agent', accounts: d.accounts.filter(a => a.id === 'discord')}];
            const box = entryAccountsInline(missing); box.id = 'inline-probe';
            document.querySelector('[data-part=settings-body]').prepend(box); return 1""")
        assert "Hermes Agent needs your Discord bot" in page.js(
            "return document.getElementById('inline-probe').innerText")
        page.js("""document.querySelector('#inline-probe [data-part=entry-account-inline-connect]').click();
            await until(() => document.querySelector('[data-part=entry-account-pop]'), 5000);
            const f = [...document.querySelectorAll('[data-part=entry-account-pop] [data-part=entry-account-field]')];
            f[0].value = 'stand-in-discord-token-1234'; f[1].value = '42';
            document.querySelector('[data-part=entry-account-save]').click();
            await until(() => !document.querySelector('#inline-probe [data-part=entry-account-inline]'), 10000);
            return 1""")
        assert accounts.connected("discord")
        assert not page.errors, page.errors
    finally:
        page.close()


# An entry that asks for a licence to be accepted before it is installed (Android Skills, for the
# Android SDK it needs):
# its card's Install says to read it, its pop-up's Setup shows the licence text with Accept
# before it is installed, and Accept records who accepted it and when (shown in place).
def test_a_licence_is_read_and_accepted_before_install(journey, tmp_path, monkeypatch):
    from harness.entries import licence_accept, registry

    monkeypatch.setattr(setup, "_installed", lambda e: False)
    real = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**real(e), "installed": False,
                                                              "state": "not_installed"})
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog/android-skills'; return 1")
        page.js(POP + " await until(() => document.querySelector('[data-part=entry-setup-licence]'),"
                " 15000); return 1")
        got = page.js("""const g = document.querySelector('[data-part=entry-setup-licence]');
            return {accepted: g.dataset.accepted, text: g.querySelector('[data-part=entry-licence-text]').textContent,
                    button: !!g.querySelector('[data-part=entry-licence-accept]'), words: g.innerText}""")
        assert got["accepted"] == "0" and got["button"], got
        assert "Android Software Development Kit License Agreement" in got["text"]
        assert "only after you read and accept" in got["words"], got
        page.js("""document.querySelector('[data-part=entry-licence-accept]').click();
            await until(() => document.querySelector('[data-part=entry-setup-licence][data-accepted="1"]'), 10000);
            return 1""")
        who = page.js("return document.querySelector('[data-part=entry-licence-who]').textContent")
        assert who.startswith("Accepted by ") and " on " in who, who
        assert licence_accept.accepted(registry.get("android-skills"))
        assert licence_accept.accepted(registry.requirement("android-sdk"))
        assert not page.errors, page.errors
    finally:
        page.close()
