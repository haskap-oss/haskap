# tests/ui/test_memory_page_ui.py
# Purpose: Checks Settings > Memory as the owner approved it (mockups/memory_mock.js, its
#   one-table version) in a real Chrome: one switch, "Remember between runs", saying On or Off,
#   off dimming the cards below (still editable) and giving nothing; the notes for every project
#   as readable rows; project rows with no switch of their own; a project's pop-up (Edit and Add
#   a note in a pop-up, Ctrl+Enter saving; Still true; Delete asked in place; Leave out and
#   Remember it again; Open as files, each rendered as Markdown with ← All files); the table
#   pop-up of what is kept and what agents you invite get (a ready-made choice Applied, ticking
#   one by one Custom, ticking back to a ready-made choice Applied again; a kind not kept can't
#   be given); the forget pop-ups (what goes, what stays, Keep it focused first, nothing to
#   forget: the button disabled); and an installed entry's files, each rendered. Screenshots
#   in light and dark, at a desk's and a phone's width.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness import memory
from harness.memory import settings as ms
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page
from tests.ui.test_memory_ui import _hermes_home, _setup

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# Screenshots go to $HASKAP_TEST_SHOTS/memory-page when that is set (tests/support/shots.py).
SHOTS = shots_folder("memory-page")


# Takes a screenshot named name into SHOTS, when screenshots are wanted.
def _shot(page, name: str) -> None:
    if SHOTS.parts:
        page.shot(SHOTS / name)


# Waits for the project pop-up's sections (after a change it is drawn again).
POP = ("await until(() => document.querySelectorAll('[data-part=memory-project-pop] "
       "[data-part=memory-section]').length === 3, 15000);")


def test_the_memory_page_as_approved(journey, tmp_path, monkeypatch):
    h = _hermes_home(monkeypatch, tmp_path)
    path, t, s, d = _setup(journey, tmp_path, monkeypatch)
    memory.add_note("*", "keep replies short")
    other = tmp_path / "other"
    other.mkdir()
    oth = str(other.resolve())
    memory.add_note(oth, "other project note")
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/memory';"
                f" await until(() => document.querySelector('[data-part=memory-project][data-project=\"{path}\"]'), 20000);"
                " await until(() => document.querySelector('[data-part=memory-entries]'), 15000); return 1")
        got = page.js(f"""const sw = document.getElementById('memory-on');
            const rem = p => document.querySelector('[data-part=memory-project][data-project="' + p + '"] [data-part=memory-project-remembered]').innerText;
            return {{lead: document.querySelector('[data-part=settings-lead]').innerText,
                    switches: [...document.querySelectorAll('[data-part=settings] [role=switch]')].map(x => x.id),
                    checked: sw.getAttribute('aria-checked'), word: getComputedStyle(sw, '::after').content,
                    rowText: sw.closest('.set-row').innerText,
                    segs: document.querySelectorAll('[data-part=memory-projects] .set-seg, [data-part=memory-projects] [role=switch], [data-part=memory-projects] input[type=checkbox]').length,
                    every: document.querySelector('[data-part=memory-every]').innerText,
                    given: document.querySelector('[data-part=memory-every-given]').innerText,
                    proj: rem({json.dumps(path)}), other: rem({json.dumps(oth)}),
                    foot: document.querySelector('[data-part=memory-projects] .mm-foot').innerText,
                    kinds: document.querySelector('[data-part=memory-kinds-summary]').innerText,
                    offHidden: document.querySelector('[data-part=memory-off-note]').hidden,
                    all: document.querySelector('[data-part=settings]').innerText}}""")
        assert got["lead"] == ("What Haskap remembers between runs, project by project. Only Haskap "
                               "reads it, and it stays on this computer."), got
        # One switch, saying On in words (once), and no switch on any project row.
        assert got["switches"] == ["memory-on"] and got["checked"] == "true" and got["word"] == '"On"', got
        assert got["rowText"].count("On") == 0 and got["segs"] == 0, got
        assert "Everywhere" not in got["all"] and "gate" not in got["all"].lower(), got
        assert "keep replies short" in got["every"] and "Edit" in got["every"], got
        assert got["given"].startswith("Given to every project that isn’t left out (") and "other" in got["given"], got
        assert got["proj"] == "2 facts · 1 decision" and got["other"] == "1 note", got
        assert got["foot"] == "Open a project to see what’s remembered, or to leave it out.", got
        assert got["kinds"] == ("Haskap keeps everything it can.\nAgents you invite get: project facts only."), got
        assert got["offHidden"], got
        for theme in ("light", "dark"):
            page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); await new Promise(r => setTimeout(r, 200)); return 1")
            for w, hh in ((1280, 900), (390, 844)):
                page.size(w, hh)
                wide = page.js("return [document.documentElement.scrollWidth > innerWidth + 1 ? 'page' : '',"
                               " ...[...document.querySelectorAll('[data-part=settings] *')].filter(n =>"
                               " n.scrollWidth > n.clientWidth + 1 && getComputedStyle(n).overflowX !== 'visible'"
                               " && !n.matches('select,input,textarea,pre,code') && !n.closest('[data-part=settings-nav]'))"
                               ".map(n => n.tagName + '.' + n.className + ' ' + n.scrollWidth + '>' + n.clientWidth)].filter(Boolean)")
                assert not wide, (theme, w, wide)
                page.js("document.querySelector('[data-part=memory-settings]').scrollIntoView(); return 1")
                _shot(page, f"memory-top-{theme}-{w}.png")
                page.js("document.querySelector('[data-part=memory-kinds]').scrollIntoView({block: 'center'}); return 1")
                _shot(page, f"memory-bottom-{theme}-{w}.png")
        page.js("document.documentElement.removeAttribute('data-theme'); return 1")
        page.size(1280, 900)

        # Off: nothing anywhere, the cards dimmed and still editable; then on again.
        page.js("""const sw = document.getElementById('memory-on'); sw.click();
            await until(() => sw.getAttribute('aria-checked') === 'false' && !sw.disabled, 15000); return 1""")
        assert ms.current()["on"] is False and memory.current(path) == [] and memory.current(oth) == []
        got = page.js("""return {word: getComputedStyle(document.getElementById('memory-on'), '::after').content,
            note: !document.querySelector('[data-part=memory-off-note]').hidden,
            dim: ['memory-every', 'memory-projects', 'memory-kinds'].map(p => document.querySelector('[data-part=' + p + ']').classList.contains('mm-dim')),
            given: document.querySelector('[data-part=memory-every-given]').innerText}""")
        assert got == {"word": '"Off"', "note": True, "dim": [True, True, True],
                       "given": "Not given while memory is off."}, got
        _shot(page, "memory-off.png")
        page.js("""document.querySelector('[data-part=memory-every] [data-part=memory-add-note]').click();
            const ta = await until(() => document.querySelector('[data-part=memory-text-pop] #memory-text'));
            ta.value = 'Never push straight to main'; document.querySelector('[data-part=memory-text-save]').click();
            await until(() => !document.querySelector('[data-part=memory-text-pop]')
              && document.querySelector('[data-part=memory-every]').innerText.includes('Never push straight to main'), 15000); return 1""")
        assert "Never push straight to main" in [f.text for f in memory.store().facts("*")]
        page.js("""const sw = document.getElementById('memory-on'); sw.click();
            await until(() => sw.getAttribute('aria-checked') === 'true' && !sw.disabled, 15000); return 1""")
        assert ms.current()["on"] is True and "keep replies short" in [f.text for f in memory.current(oth)]

        # The project's pop-up: facts, decisions and notes as readable items.
        page.js(f"""document.querySelector('[data-part=memory-project][data-project="{path}"]').click(); {POP} return 1""")
        got = page.js("""const p = document.querySelector('[data-part=memory-project-pop]');
            const sec = g => p.querySelector('[data-part=memory-section][data-group=' + g + ']');
            return {sub: p.querySelector('.mm-pop-sub').innerText,
                    facts: [...sec('fact').querySelectorAll('[data-part=memory-item]')].map(li => li.innerText),
                    decisions: sec('decision').querySelectorAll('[data-part=memory-item]').length,
                    notes: sec('note').innerText, leave: !!p.querySelector('[data-part=memory-leave-out]'),
                    foot: [...p.querySelectorAll('[data-part=dialog-actions] button')].map(b => b.innerText)}""")
        assert got["sub"].startswith(path.replace(str(__import__("pathlib").Path.home()), "~")), got
        assert any("Out of date" in x and "Makefile" in x and "Still true" in x for x in got["facts"]), got
        assert any("pytest -q" in x and "Test command that passed" in x and "code version cccccccccc" in x for x in got["facts"]), got
        assert got["decisions"] == 1 and "Nothing yet." in got["notes"] and got["leave"], got
        assert got["foot"] == ["Forget this project", "Open as files", "Done"], got
        # Edit opens a pop-up saying where it came from; Ctrl+Enter saves.
        sub = page.js(f"""document.querySelector('[data-part=memory-project-pop] [data-fact="{t.id}"] [data-part=memory-edit]').click();
            const ta = await until(() => document.querySelector('[data-part=memory-text-pop] #memory-text'));
            const sub = document.querySelector('[data-part=memory-text-pop] .mm-pop-sub').innerText;
            ta.value = 'The tests pass with: `pytest -q -x`';
            ta.dispatchEvent(new KeyboardEvent('keydown', {{key: 'Enter', ctrlKey: true, bubbles: true}}));
            await until(() => !document.querySelector('[data-part=memory-text-pop]'), 15000); {POP}
            await until(() => document.querySelector('[data-part=memory-project-pop] [data-fact="{t.id}"] code'), 15000);
            return sub""")
        assert sub.startswith(("Test command that passed · Verified by Haskap in run host-20261114-1", "Test command that passed · verified by Haskap in run host-20261114-1")), sub
        assert memory.store().get(t.id).text == "The tests pass with: `pytest -q -x`" and memory.store().get(t.id).edited
        assert page.js(f"return document.querySelector('[data-part=memory-project-pop] [data-fact=\"{t.id}\"] code').innerText") == "pytest -q -x"
        # Still true, then Delete (asked in place).
        page.js(f"""document.querySelector('[data-part=memory-project-pop] [data-fact="{s.id}"] [data-part=memory-confirm]').click();
            await until(() => !document.querySelector('[data-part=memory-project-pop] [data-fact="{s.id}"] .mm-tag.stale'), 15000);
            document.querySelector('[data-part=memory-project-pop] [data-fact="{d.id}"] [data-part=memory-delete]').click();
            const yes = await until(() => document.querySelector('[data-part=memory-project-pop] [data-fact="{d.id}"] [data-part=memory-delete-yes]'));
            if (document.activeElement !== yes) throw new Error('Delete not focused');
            yes.click();
            await until(() => !document.querySelector('[data-part=memory-project-pop] [data-fact="{d.id}"]'), 15000); return 1""")
        assert memory.store().get(s.id).stale is None and memory.store().get(d.id) is None
        # Add a note: a pop-up for this project only.
        sub = page.js("""document.querySelector('[data-part=memory-project-pop] [data-part=memory-section][data-group=note] [data-part=memory-add-note]').click();
            const ta = await until(() => document.querySelector('[data-part=memory-text-pop] #memory-text'));
            const sub = document.querySelector('[data-part=memory-text-pop] .mm-pop-sub').innerText;
            ta.value = 'We deploy with `make ship`.'; document.querySelector('[data-part=memory-text-save]').click();
            await until(() => document.querySelector('[data-part=memory-project-pop] [data-group=note] [data-part=memory-item] code'), 15000);
            return sub""")
        assert sub == "For project only.", sub
        assert [f.text for f in memory.store().facts(path) if f.kind == "remembered"] == ["We deploy with `make ship`."]
        # Leave this project out, then remember it again.
        page.js("""document.querySelector('[data-part=memory-project-pop] [data-part=memory-leave-out]').click();
            await until(() => document.querySelector('[data-part=memory-project-pop] [data-part=memory-left-out]'), 15000); return 1""")
        assert ms.left_out(path) and memory.current(path) == []
        got = page.js(f"""await until(() => document.querySelector('[data-part=memory-project][data-project="{path}"]')?.innerText.includes('Left out'), 15000);
            return {{notice: document.querySelector('[data-part=memory-left-out]').innerText,
                    leave: !!document.querySelector('[data-part=memory-project-pop] [data-part=memory-leave-out]'),
                    row: document.querySelector('[data-part=memory-project][data-project="{path}"] [data-part=memory-project-remembered]').innerText}}""")
        assert got["notice"].startswith("Left out. Haskap doesn’t use or add to this project’s memory.") and not got["leave"], got
        assert got["row"] == "Left out\nnothing kept or given" or got["row"] == "Left outnothing kept or given", got
        assert "other" in page.js("return document.querySelector('[data-part=memory-every-given]').innerText")
        _shot(page, "memory-project-left-out.png")
        page.js("""document.querySelector('[data-part=memory-remember-again]').click();
            await until(() => document.querySelector('[data-part=memory-project-pop] [data-part=memory-leave-out]'), 15000); return 1""")
        assert not ms.left_out(path) and memory.current(path)
        _shot(page, "memory-project.png")
        # Open as files: facts.md, decisions.md and notes.md, each rendered, with ← All files.
        got = page.js("""document.querySelector('[data-part=memory-open-files]').click();
            await until(() => document.querySelectorAll('[data-part=memory-files-pop] [data-part=memory-file]').length === 3, 15000);
            const names = [...document.querySelectorAll('[data-part=memory-files-pop] [data-part=memory-file]')].map(b => b.dataset.file);
            document.querySelector('[data-part=memory-files-pop] [data-file="facts.md"]').click();
            const doc = await until(() => document.querySelector('[data-part=memory-file-pop] [data-part=memory-doc] h3'), 15000);
            const pop = doc.closest('[data-part=memory-file-pop]');
            const out = {names, title: pop.querySelector('h3').innerText,
                         heads: [...pop.querySelectorAll('.mem-doc h3, .mem-doc h4')].map(x => x.innerText),
                         items: [...pop.querySelectorAll('.mem-doc li')].map(li => li.innerText)};
            pop.querySelector('[data-part=memory-file-back]').click();
            await until(() => document.querySelector('[data-part=memory-files-pop]') && !document.querySelector('[data-part=memory-file-pop]'));
            document.querySelector('[data-part=memory-files-pop] [data-file="decisions.md"]').click();
            await until(() => document.querySelector('[data-part=memory-file-pop] .mem-doc'));
            out.decisions = document.querySelector('[data-part=memory-file-pop] .mem-doc').innerText;
            return out""")
        assert got["names"] == ["facts.md", "decisions.md", "notes.md"], got
        assert got["title"] == "facts.md" and got["heads"][:1] == ["Checked facts"], got
        assert any("pytest -q -x" in i for i in got["items"]), got
        assert "Nothing yet." in got["decisions"], got
        page.press("Escape")
        page.js("await until(() => !document.querySelector('[data-part=memory-file-pop]')); return 1")

        # What's remembered and shared: the table pop-up.
        state = """return {now: document.querySelector('[data-part=memory-share-now]').innerText,
            applied: [...document.querySelectorAll('[data-part=memory-share-choice]')].filter(li => li.classList.contains('on')).map(li => li.dataset.choice),
            buttons: [...document.querySelectorAll('[data-part=memory-share-choice] button')].map(b => b.innerText),
            custom: !!document.querySelector('[data-part=memory-kinds-pop] .mm-share-d'),
            ticks: Object.fromEntries([...document.querySelectorAll('[data-part=memory-kinds-pop] input')].map(c => [c.dataset.mode + ':' + c.dataset.kind, (c.checked ? 'on' : 'off') + (c.disabled ? ' disabled' : '')]))}"""
        # Clicks what ``sel`` names in the pop-up and waits for it to be saved and drawn again.
        def change(sel: str) -> None:
            page.js(f"""document.querySelector('[data-part=memory-kinds-pop] {sel}').click();
                await new Promise(r => setTimeout(r, 30));
                await until(() => !document.querySelector('[data-part=memory-kinds-pop]').dataset.busy, 15000); return 1""")

        share = "input[data-mode=share][data-kind={}]".format
        keep = "input[data-mode=keep][data-kind={}]".format
        choice = "[data-part=memory-share-choice][data-choice={}] button".format
        page.js("document.getElementById('memory-kinds-edit').click();"
                " await until(() => document.querySelector('[data-part=memory-kinds-pop] [data-part=memory-share-now]'), 15000); return 1")
        got = page.js(state)
        assert got["now"] == "Agents you invite get: Project facts only" and got["applied"] == ["facts"], got
        assert got["buttons"] == ["✓ Applied", "Apply"] and not got["custom"], got
        assert got["ticks"]["share:test_command"] == "on" and got["ticks"]["share:decision"] == "off", got
        _shot(page, "memory-table.png")
        # Applied does nothing when clicked.
        before = json.dumps(ms.current()["share"], sort_keys=True)
        change(choice("facts"))
        assert json.dumps(ms.current()["share"], sort_keys=True) == before
        assert page.js(state)["applied"] == ["facts"]
        change(choice("all"))
        got = page.js(state)
        assert got["now"].endswith("Facts, plus your decisions and notes") and got["buttons"] == ["Apply", "✓ Applied"], got
        assert ms.share_choice() == "all" and ms.shares_on() == tuple(memory.KINDS)
        # Ticked one by one: Custom; ticked back to match: Applied again.
        change(share("remembered"))
        got = page.js(state)
        assert got["now"].endswith("Custom") and got["applied"] == [] and got["custom"], got
        assert ms.share_choice() == "custom" and "remembered" not in ms.shares_on()
        assert "Apply a ready-made choice to go back to one." in page.js("return document.querySelector('[data-part=memory-kinds-pop] .mm-share-d').innerText")
        _shot(page, "memory-table-custom.png")
        change(share("remembered"))
        got = page.js(state)
        assert got["applied"] == ["all"] and got["buttons"] == ["Apply", "✓ Applied"] and ms.share_choice() == "all", got
        # A kind Haskap doesn't keep can't be given: keep off takes share off and disables it.
        change(keep("decision"))
        got = page.js(state)
        assert got["ticks"]["share:decision"] == "off disabled" and got["ticks"]["keep:decision"] == "off", got
        assert ms.current()["kinds"]["decision"] is False and "decision" not in ms.shares_on()
        # (Every kind kept is still given: that is "everything Haskap keeps".)
        assert got["applied"] == ["all"], got
        change(keep("decision"))
        got = page.js(state)
        assert got["ticks"]["share:decision"] == "off" and got["now"].endswith("Custom"), got
        change(choice("facts"))
        assert page.js(state)["now"].endswith("Project facts only")
        assert ms.share_choice() == "facts" and ms.shares_on() == memory.FACT_KINDS
        page.js("[...document.querySelectorAll('[data-part=memory-kinds-pop] [data-part=dialog-actions] button')].find(b => b.innerText === 'Done').click();"
                " await until(() => !document.querySelector('[data-part=memory-kinds-pop]')); return 1")
        assert page.js("return document.querySelector('[data-part=memory-kinds-summary]').innerText").endswith(
            "Agents you invite get: project facts only.")

        # Forget this project: a pop-up of what goes and what stays, Keep it focused first.
        page.js(f"""document.querySelector('[data-part=memory-project][data-project="{path}"]').click(); {POP} return 1""")
        got = page.js("""document.querySelector('[data-part=memory-project-pop] #memory-forget-project').click();
            const go = await until(() => document.querySelector('[data-part=memory-forget-pop] [data-part=memory-forget-go]'));
            await new Promise(r => setTimeout(r, 50));
            const pop = go.closest('[data-part=memory-forget-pop]');
            return {title: pop.querySelector('h3').innerText, list: [...pop.querySelectorAll('[data-part=memory-forget-list] li')].map(li => li.innerText),
                    text: pop.innerText, focus: document.activeElement.innerText, go: go.innerText, disabled: go.disabled}""")
        assert got["title"] == "Forget project?" and got["list"] == ["2 facts · 1 note"], got
        assert "Notes for every project and other projects stay." in got["text"] and "can’t be undone" in got["text"], got
        assert got["focus"] == "Keep it" and got["go"] == "Forget project" and not got["disabled"], got
        _shot(page, "memory-forget-project.png")
        page.js("""document.querySelector('[data-part=memory-forget-pop] [data-part=memory-forget-go]').click();
            await until(() => !document.querySelector('[data-part=memory-forget-pop]')
              && document.getElementById('memory-forget-project')?.disabled, 15000); return 1""")
        assert memory.store().facts(path) == []
        page.press("Escape")
        page.js("await until(() => !document.querySelector('[data-part=memory-project-pop]')); return 1")

        # An installed entry's memory: Open lists its files by kind, each rendered.
        got = page.js("""const row = document.querySelector('[data-part=memory-entries] [data-part=memory-entry]');
            const sum = row.querySelector('[data-part=memory-entry-summary]').innerText;
            row.querySelector('[data-part=memory-entry-open-files]').click();
            await until(() => document.querySelector('[data-part=memory-files-pop] [data-part=memory-file]'), 15000);
            const pop = document.querySelector('[data-part=memory-files-pop]');
            const heads = [...pop.querySelectorAll('.mm-h')].map(h => h.innerText);
            const search = !!pop.querySelector('.mm-files-search');
            [...pop.querySelectorAll('[data-part=memory-file]')].find(b => b.dataset.file === 'Its notes').click();
            const strong = await until(() => document.querySelector('[data-part=memory-file-pop] [data-part=memory-doc] strong'), 15000);
            const out = {name: row.innerText, sum, heads, search, strong: strong.innerText,
                         title: document.querySelector('[data-part=memory-file-pop] h3').innerText};
            document.querySelector('[data-part=memory-file-back]').click();
            await until(() => document.querySelector('[data-part=memory-files-pop]'));
            return out""")
        assert got["name"].startswith("Hermes Agent") and got["sum"].startswith("47 skills, 2 memory files"), got
        assert got["heads"][:2] == ["SKILLS · 47", "MEMORY · 2"] or got["heads"][:2] == ["Skills · 47", "Memory · 2"], got
        assert got["search"] and got["strong"] == "greeting" and got["title"] == "Its notes", got
        page.press("Escape")
        # Forget what it keeps: the pop-up lists what goes.
        got = page.js("""document.querySelector('[data-part=memory-entry-forget]').click();
            const go = await until(() => document.querySelector('[data-part=memory-forget-pop] [data-part=memory-forget-go]'));
            const pop = go.closest('[data-part=memory-forget-pop]');
            return {title: pop.querySelector('h3').innerText, list: [...pop.querySelectorAll('[data-part=memory-forget-list] li')].map(li => li.innerText),
                    text: pop.innerText}""")
        assert got["title"] == "Forget what Hermes Agent keeps?" and got["list"][:2] == ["47 skills", "2 memory files"], got
        assert "Haskap’s own memory on this page stays." in got["text"], got
        page.js("""document.querySelector('[data-part=memory-forget-pop] [data-part=memory-forget-go]').click();
            await until(() => !document.querySelector('[data-part=memory-forget-pop]')
              && document.querySelector('[data-part=memory-entries]').innerText.includes('keeps nothing now'), 15000); return 1""")
        assert not h.exists() or not any(h.iterdir())

        # Forget everything: what goes, then nothing left to forget.
        got = page.js("""document.getElementById('memory-forget-all').click();
            const go = await until(() => document.querySelector('[data-part=memory-forget-pop] [data-part=memory-forget-go]'), 15000);
            return [...document.querySelectorAll('[data-part=memory-forget-list] li')].map(li => li.innerText)""")
        assert got[0] == "2 notes for every project" and "other: 1 note" in got, got
        _shot(page, "memory-forget-everything.png")
        page.js("""document.querySelector('[data-part=memory-forget-pop] [data-part=memory-forget-go]').click();
            await until(() => !document.querySelector('[data-part=memory-forget-pop]')
              && document.querySelector('[data-part=memory-every]').innerText.includes('No notes yet'), 15000); return 1""")
        assert memory.store().overview() == []
        got = page.js("""document.getElementById('memory-forget-all').click();
            const go = await until(() => document.querySelector('[data-part=memory-forget-pop] [data-part=memory-forget-go]'), 15000);
            return {lead: go.closest('[data-part=memory-forget-pop]').querySelector('.mm-item-t').innerText, disabled: go.disabled}""")
        assert got == {"lead": "Haskap remembers nothing now.", "disabled": True}, got
        page.press("Escape")
        assert not page.errors, page.errors
    finally:
        page.close()


# A stored secret that waits for the person's yes (DuckDB's, from before this version) is used again or
# forgotten where it is read, in Settings > Memory and in the entry's Setup.
def test_a_waiting_secret_is_used_or_forgotten(journey, tmp_path, monkeypatch):
    from adapters.duckdb_adapter import page_home
    from harness.entries import setup
    from tests.entries.test_duckdb_page_home import _left, _secret

    _setup(journey, tmp_path, monkeypatch)
    installed = setup._installed
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "duckdb" or installed(e))
    kept = page_home.kept("duckdb")
    _left(kept, {f".duckdb/stored_secrets/{n}.duckdb_secret": _secret(n) for n in ("mine", "odd", "third")})
    page_home.settle(kept, True)
    page = _page(journey, tmp_path)
    row = "document.querySelector('[data-part=memory-entry][data-entry=duckdb]')"
    names = ("[...document.querySelectorAll('[data-part=memory-files-pop] [data-part=memory-file]')]"
             ".map(b => b.innerText.replace(/\\s+/g, ' '))")
    try:
        page.js(f"location.hash = '#settings/memory'; await until(() => {row}, 20000);"
                f" {row}.querySelector('[data-part=memory-entry-open-files]').click(); return 1")

        # Opens secret ``name``, clicks its button ``part`` (twice when it asks), and gives the list after.
        def act(name: str, part: str, times: int) -> list[str]:
            page.js(f"""await until(() => document.querySelector('[data-part=memory-files-pop]'), 15000);
                document.querySelector('[data-part=memory-files-pop] [data-file="Stored secret {name}"]').click();
                await until(() => document.querySelector('[data-part=memory-file-pop] [data-part=memory-doc] h1, [data-part=memory-file-pop] [data-part=memory-doc] h3'), 15000);
                return 1""")
            _shot(page, f"memory-secret-{part}.png")
            return page.js(f"""const b = document.querySelector('[data-part=memory-file-pop] [data-part={part}]');
                for (let i = 0; i < {times}; i++) b.click();
                await until(() => !document.querySelector('[data-part=memory-file-pop]') && document.querySelector('[data-part=memory-files-pop]'), 15000);
                return {names}""")

        got = act("mine", "memory-file-use", 1)
        assert any(x.startswith("Stored secret mine stored in its page · http · scope: https://a.example/") for x in got), got
        got = act("odd", "memory-file-forget", 2)
        assert not any("odd" in x for x in got) and any("third not used until you say yes" in x for x in got), got
        assert set(page_home._stored(kept.page, page_home.SECRETS)) == {"mine.duckdb_secret"}
        page.press("Escape")
        # In its Setup's list the button is beside Open and Forget.
        got = page.js("""const k = (await api('/api/entry-memory?entry=duckdb')).entries[0];
            const box = entryKeptBlock(k, {changed: () => { window.usedIt = true; }}); document.body.append(box);
            box.querySelector('[data-part=memory-entry-show]').click();
            const words = [...box.querySelectorAll('[data-part=memory-entry-item]')].map(li => [...li.querySelectorAll('button')].map(b => b.innerText));
            box.querySelector('[data-part=memory-entry-item-use]').click();
            await until(() => window.usedIt, 15000); box.remove(); return words""")
        assert sorted(map(len, got)) == [2, 2, 3] and any("Use it in later runs" in x for x in got), got
        assert "third.duckdb_secret" in page_home._stored(kept.page, page_home.SECRETS)
        # The question names the folder that is emptied, when the person moved its home.
        kept.home.rename(tmp_path / "stick")
        kept.home.symlink_to(tmp_path / "stick")
        said = f"It is kept in {tmp_path / 'stick'}, where you moved it: everything in that folder is deleted."
        got = page.js(f"""const k = (await api('/api/entry-memory?entry=duckdb')).entries[0];
            const box = entryKeptBlock(k, {{}}); document.body.append(box); box.querySelector('[data-part=memory-entry-forget]').click();
            const inSetup = box.querySelector('[data-part=memory-entry-msg]').innerText; box.remove();
            location.hash = '#settings'; await until(() => !{row}, 15000); location.hash = '#settings/memory'; await until(() => {row}, 20000);
            {row}.querySelector('[data-part=memory-entry-forget]').click();
            const go = await until(() => document.querySelector('[data-part=memory-forget-pop] [data-part=memory-forget-go]'));
            return [inSetup, go.closest('[data-part=memory-forget-pop]').innerText]""")
        assert all(said in x for x in got), got
        _shot(page, "memory-forget-moved.png")
        assert not page.errors, page.errors
    finally:
        page.close()
