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
from pathlib import Path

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
    layer = homes.programs(h) / "python-extras"
    layer.mkdir(parents=True)
    (layer / "installed.json").write_text(json.dumps([
        {"name": "defusedxml", "version": "0.7.1", "sha256": "a3" * 32,
         "for": "hermes-agent[wecom]"},
        {"name": "pilk", "version": "0.2.4", "sha256": "d4" * 32, "for": "hermes-agent[silk]",
         "source": True}]), encoding="utf-8")
    # An extra its own installer added when a tool asked, in an earlier version's folder (its own record).
    facts = h / "python-extras" / "hermes" / "installs" / "fd2e" / "facts.json"
    facts.parent.mkdir(parents=True)
    facts.write_text(json.dumps({"packages": {"venv": {"environment": "/x", "extras": ["voice"]}}}), encoding="utf-8")
    (layer / "refused.json").write_text(json.dumps([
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
                    billing: st.querySelector('[data-part=entry-setup-billing]').textContent,
                    accounts: st.querySelectorAll('[data-part=entry-account]').length,
                    facts: [...s.querySelectorAll('[data-part=catalog-credit] dt')].map(d => d.textContent),
                    text: s.innerText}""")
        # Before it is installed its Setup has what can be said then, in the same layout: its
        # accounts, with Connect (an account is connected whenever, before it is installed too),
        # its requests per run and who pays, and Storage.
        assert got["installed"] == "0" and got["top"] == ["Optional features", "Usage and billing",
                                                          "Storage"], got
        assert got["limit"] and got["accounts"] > 0, got
        # Requests per run says what its choice does, in words (never an element's name).
        assert "A run of Hermes Agent" in got["billing"] and "[object" not in got["billing"], got
        assert got["facts"] == ["Pinned version", "Licence", "Made by", "Risk", "Optional",
                                "Accounts"], got
        # Its accounts are named before it is installed, and connectable then: its gateway feature
        # offers Connect in Setup now, not "once it is installed".
        assert ("Messaging from your phone needs a Telegram bot, Discord bot, Slack app or one of "
                "23 more. Hermes works without it.") in got["text"], got
        assert "once Hermes Agent is installed" not in got["text"] and "Connect one in Setup" \
            in got["text"], got
        assert "Uninstall" not in got["text"], got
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
        assert "Added: defusedxml (for wecom), pilk (for silk)." in got["text"], got
        assert "Installed before its next run: voice (every file checked against its lock)" in got["text"], got
        # The hashes behind a toggle, there when opened.
        hashes = page.js("""const d = document.querySelector('[data-part=entry-extras-hashes]'); d.open = true;
            return d.innerText""")
        assert "defusedxml 0.7.1" in hashes and "pilk 0.2.4 · built from source" in hashes, hashes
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
        # A job that waits for the person says why, and what it says now, as text; Turn on is there.
        got = page.js("""const g = entryJobsGroup({id: 'x', name: 'X'}, {jobs: [{id: 'j', name: 'J', on: false,
                waits: 'Changed: <b>so</b>', shows: {starts: 'sh -c <i>x</i>', says: 'a\\n  b', notes: ['MORE']}}, {id: 'k', name: 'K', on: true, unknown: '<b>PATH</b>'}]}, () => {});
            const [j, k] = g.querySelectorAll('[data-part=entry-schedule]');
            const at = p => j.querySelector('[data-part=entry-schedule-' + p + ']').textContent;
            return {says: at('waits').startsWith('Changed: <b>so</b>MORE'), starts: at('starts'), all: at('says'), tag: j.textContent.includes('Waits for you'),
                    turn: j.querySelector('[data-part=entry-schedule-turn]').textContent,
                    unknown: [...g.querySelectorAll('[data-part=entry-schedule-unknown]')].map(x => x.textContent),
                    other: k.textContent.includes('Waits for you') || !!k.querySelector('[data-part=entry-schedule-waits]')}""")
        assert got == {"says": True, "starts": "sh -c <i>x</i>", "all": "a\n  b", "tag": True, "turn": "Turn on",
                       "unknown": ["<b>PATH</b>"], "other": False}, got
        # Turned on, it is named as it was shown; one changed again meanwhile is shown anew, and named so next.
        got = page.js("""const sent = [], real = window.fetch;
            const now = {jobs: [{id: 'a b', name: 'J', on: false, waits: 'Again', seen: '2', shows: {says: 'NEW', notes: []}}]};
            window.fetch = async (u, o) => { if (!String(u).includes('/jobs/')) return real(u, o);
              sent.push([String(u).split('/jobs/')[1], JSON.parse(o.body).seen]);
              return new Response(JSON.stringify({error: 'Changed.', jobs: now}), {status: 404, headers: {'Content-Type': 'application/json'}}); };
            try {
              const g = entryJobsGroup({id: 'x', name: 'X'}, {jobs: [{id: 'a b', name: 'J', on: false, waits: 'Once', seen: '1', shows: {says: 'OLD'}}]}, () => {});
              document.body.append(g);
              const b = g.querySelector('[data-part=entry-schedule-turn]');
              b.click(); await until(() => g.textContent.includes('NEW'), 5000);
              const said = g.textContent.includes('Changed.') && !g.textContent.includes('OLD');
              b.click(); await until(() => sent.length === 2, 5000);
              g.remove(); return {sent, said};
            } finally { window.fetch = real; }""")
        assert got == {"sent": [["a%20b", "1"], ["a%20b", "2"]], "said": True}, got
        # Opened with the keyboard too: its summary is focusable, Enter opens it.
        assert page.js("""const s = document.querySelector('[data-part=entry-setup-accounts][data-kind=service] > summary');
            s.focus(); return document.activeElement === s""")
        assert not page.errors, page.errors
    finally:
        page.close()


def test_the_connect_in_place_opens_the_connect_pop_up(journey, tmp_path, monkeypatch):
    _installed(monkeypatch, tmp_path)
    # Connecting a service's account starts its run in the background: not run here.
    from harness.runtime import child_reaper

    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    monkeypatch.setattr(journey["state"], "host_spawn", lambda argv, **kw: Exited(), raising=False)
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


# A tool server a task named, whose sign-in then needs the person's own client there: its Connect pop-up
#   opens again, saying why, with the fields for it, and signs in with what they give.
def test_a_tool_servers_sign_in_asks_for_what_it_needs_more(journey, tmp_path, monkeypatch):
    from harness.entries import mcp_oauth, named_servers

    _installed(monkeypatch, tmp_path)
    url = "https://tools.example/mcp"
    named_servers.note("qwen-code", url, named_servers.SIGN_IN)
    key = named_servers.account_id("qwen-code", url)

    def start(account_id, back):
        if not accounts._read().get(account_id, {}).get(named_servers.CLIENT_ID):
            raise mcp_oauth.OAuthError("it registers no client", needs="client")
        return "https://tools.example/sign-in"

    monkeypatch.setattr(mcp_oauth, "start", start)
    page = _page(journey, tmp_path)
    try:
        got = page.js("""window.opened = []; window.nativeOpen = null; window.open = (u) => { window.opened.push(u); };
            const mine = (await api('/api/entry-accounts?entry=qwen-code')).accounts.find(a => a.id === 'THE-ID');
            entryAccountPop(mine, () => {});
            const pop = () => document.querySelector('[data-part=entry-account-pop]');
            const fields = () => [...pop().querySelectorAll('[data-part=entry-account-field]')].length;
            const before = fields();
            pop().querySelector('[data-part=entry-account-oauth]').click();
            await until(() => pop() && fields() > before, 8000);
            return {before, after: fields(), said: pop().innerText, open: window.opened.length}""".replace("THE-ID", key))
        assert got["after"] == got["before"] + 3 and got["open"] == 0, got
        assert "it registers no client" in got["said"] and "Client ID of your own OAuth app" in got["said"], got
        assert page.js("""const pop = document.querySelector('[data-part=entry-account-pop]');
            const f = [...pop.querySelectorAll('[data-part=entry-account-field]')].slice(-3);
            f[0].value = 'mine'; pop.querySelector('[data-part=entry-account-oauth]').click();
            await until(() => window.opened.length, 8000); return window.opened""") \
            == ["https://tools.example/sign-in"]
        assert accounts._read()[key][named_servers.CLIENT_ID] == "mine"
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
        # (The text to accept may be there a moment after the group is.)
        page.js(POP + " await until(() => document.querySelector('[data-part=entry-setup-licence]"
                " [data-part=entry-licence-text]'), 15000); return 1")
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


# gstack's Sign-ins from your browser (page/entry_setup.js entryBrowserSigninsRow): None chosen;
# Choose sites lists this computer's browser profiles by their own names and the chosen one's
# sites with their cookie counts (never a cookie), searchable; Save keeps the ticked ones and
# says Haskap read all their cookies; the row then says the browser, profile and sites, and Stop
# sharing forgets them. A stand-in Chrome profile and keyring.
def test_gstack_takes_the_sign_ins_of_the_sites_chosen(journey, tmp_path, monkeypatch):
    from adapters.gstack_adapter import browser_signins as bs
    from harness import paths
    from tests.entries.test_gstack_browser_signins import KEYRING, _profile

    real = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**real(e), "installed": True}
                        if e.id == "gstack" else real(e))
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "gstack")
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    home = tmp_path / "home"
    _profile(home)
    monkeypatch.setattr(bs, "_home", lambda h=None: Path(h or home))
    monkeypatch.setattr(bs, "keyring_password", lambda b: KEYRING)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog/gstack'; return 1")
        row = page.js("""await until(() => document.querySelector('[data-part=entry-setup-browser-signins]'), 20000);
            const r = document.querySelector('[data-part=entry-setup-browser-signins]');
            return {chosen: r.dataset.chosen, text: r.innerText}""")
        assert row["chosen"] == "0" and "None chosen" in row["text"], row
        assert "never your keyring’s password" in row["text"], row
        got = page.js("""document.querySelector('[data-part=entry-signins-choose]').click();
            await until(() => document.querySelectorAll('[data-part=entry-signins-sites] input').length === 3, 15000);
            const d = document.querySelector('[data-part=entry-signins-dialog]');
            return {profile: d.querySelector('[data-part=entry-signins-profile]').selectedOptions[0].textContent,
                    sites: [...d.querySelectorAll('.es-site')].map(s => [...s.querySelectorAll('span')].map(x => x.textContent).join(' ')),
                    save: document.querySelector('[data-part=entry-signins-save]').disabled}""")
        assert got == {"profile": "Chrome · Work", "save": True, "sites": [
            "github.com Cookies: 3", "bank.test Cookies: 1", "example.org Cookies: 1"]}, got
        got = page.js("""const f = document.querySelector('[data-part=entry-signins-search]');
            f.value = 'git'; f.dispatchEvent(new Event('input'));
            const shown = [...document.querySelectorAll('[data-part=entry-signins-sites] input')].map(b => b.dataset.site);
            document.querySelector('[data-part=entry-signins-sites] input[data-site="github.com"]').click();
            document.querySelector('[data-part=entry-signins-save]').click();
            await until(() => !document.querySelector('[data-part=entry-signins-dialog]'), 15000);
            await until(() => document.querySelector('[data-part=entry-setup-browser-signins][data-chosen="1"]'), 15000);
            return {shown, row: document.querySelector('[data-part=entry-setup-browser-signins]').innerText}""")
        assert got["shown"] == ["github.com"] and "Chrome · Work: github.com" in got["row"], got
        assert bs.chosen("gstack")["sites"] == ["github.com"]
        page.js("""document.querySelector('[data-part=entry-signins-forget]').click();
            await until(() => document.querySelector('[data-part=entry-setup-browser-signins][data-chosen="0"]'), 15000);
            return 1""")
        assert bs.chosen("gstack") is None
        assert not page.errors, page.errors
    finally:
        page.close()


# gstack's Version row (page/entry_setup.js entryVersionRow): the version Haskap ships; an
# upgrade that did not finish says why with Try again and Go back; Go back drops it.
def test_gstack_shows_its_version_and_goes_back(journey, tmp_path, monkeypatch):
    from harness import paths
    from harness.entries import local_pins

    real = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**real(e), "installed": True}
                        if e.id == "gstack" else real(e))
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "gstack")
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog/gstack'; return 1")
        row = page.js("""await until(() => document.querySelector('[data-part=entry-setup-version]'), 20000);
            const r = document.querySelector('[data-part=entry-setup-version]');
            return {state: r.dataset.state, text: r.innerText}""")
        assert row["state"] == "shipped" and "the version Haskap ships" in row["text"], row
        local_pins.write("gstack", {"entry": "gstack", "tag": "v1.111.1.0", "commit": "2" * 40,
                                    "from": {"tag": "v1.104.1.0", "commit": "3" * 40},
                                    "state": "failed", "error": "No network.", "patches": {}})
        page.js("location.hash = '#catalog'; return 1")
        page.js("location.hash = '#catalog/gstack'; return 1")
        row = page.js("""await until(() => document.querySelector('[data-part=entry-setup-version][data-state=failed]'), 20000);
            const r = document.querySelector('[data-part=entry-setup-version]');
            return {text: r.innerText, retry: !!r.querySelector('[data-part=entry-version-retry]')}""")
        assert "did not finish: No network." in row["text"] and row["retry"], row
        page.js("""document.querySelector('[data-part=entry-version-back]').click();
            await until(() => document.querySelector('[data-part=entry-setup-version][data-state=shipped]'), 15000);
            return 1""")
        assert local_pins.read("gstack") is None
        assert not page.errors, page.errors
    finally:
        page.close()
