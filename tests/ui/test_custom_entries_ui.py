# tests/ui/test_custom_entries_ui.py
# Purpose: Checks custom entries on the page in a real Chrome (page/custom_entries.js): New entry (its
#   menu, the empty section, the chat it opens, the card before Start, Start itself), the Catalog's
#   own section (who made each, its folder, share, change, remove and Trash; one that waits says why),
#   the one card of a chat (save something as an
#   agent, a workflow or an entry, or Not now; what it can access before Add; one a teammate sent;
#   one that failed), a changed one with what changed, a plan's step that says it is custom, and that
#   a maker's text is only ever text. Phone width, light and dark, Arabic.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's; nothing reaches a provider and `harness host` is never
# started. The person's folder is a test's own. HASKAP_TEST_SHOTS names a directory for screenshots
# (its "custom-entries" folder).

from __future__ import annotations

import json
import threading

import pytest

from tests.support import planner_standin, signin
from tests.support.browser import Page
from tests.support.custom_entries_world import change, put, usable, write
from tests.support.shots import shots_folder
from tests.ui.test_model_picker import _media
from tests.ui.test_plan_versions_ui import CHROME, pw, world  # noqa: F401 - the fixtures

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("custom-entries")
SIDE = "return document.documentElement.scrollWidth > innerWidth + 1"


# The page's world with a home folder, custom entries' records and file manager of the test's own.
# Returns: pw's world, with "opened" (the folders the file manager was asked to open).
@pytest.fixture
def cw(pw, monkeypatch, tmp_path):  # noqa: F811
    from harness.custom_entries import folder, making

    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HASKAP_ROOTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    opened: list[str] = []
    monkeypatch.setattr(folder, "open_in_file_manager",
                        lambda slug="": (opened.append(slug), folder.root())[1])
    monkeypatch.setattr(making, "models_for", lambda agent: [
        {"ref": planner_standin.CONNECTION, "model": "claude-haiku-5-5", "route_name": "Claude"}])
    return {**pw, "opened": opened}


# Opens the Catalog's own section and waits until it is drawn.
def section(page, w, lang: str = "") -> None:
    signin.open_signed_in(page, w, "/#catalog")
    page.js("""await until(() => document.querySelector('#cat-tab-custom'), 30000);
        catalogSelect('custom', true);
        await until(() => document.querySelector('#cat-shelf-custom [data-part=ce-top]'), 20000); return 1""", timeout=60)


# Draws the Catalog's own section again.
def section_again(page) -> None:
    page.js("""await ceFill(document.querySelector('#cat-shelf-custom'), document.querySelector('#cat-tab-custom span'));
        return 1""")


# Starts a conversation in which Haskap says ``said`` after ``calls``. Returns: its id.
def chat(w, *calls, said: str = "Done.", asks: str = "Can I keep this as a tool?") -> str:
    from harness.haskap_agents import planner

    w["standin"].queue.append([*calls, ("text", said)])
    return planner.start(asks, planner_standin.CONNECTION)["id"]


# Opens conversation ``cid`` and waits for its card of ``kind``.
def card(page, w, cid: str, kind: str) -> None:
    signin.open_signed_in(page, w, f"/#planner/{cid}")
    page.js(f"await until(() => document.querySelector('[data-part=ce-card][data-kind={kind}]'), 30000);"
            " await new Promise(r => setTimeout(r, 900)); return 1", timeout=60)


# Saves the page in light and dark as ``name``, ``part`` brought into view.
def shots(page, name: str, part: str) -> None:
    if not SHOTS.name:
        return
    page.js(f"document.querySelector('{part}').scrollIntoView({{block: 'center'}}); return 1")
    for scheme in ("light", "dark"):
        _media(page, scheme)
        page.js("await new Promise(r => setTimeout(r, 350)); return 1")
        page.shot(SHOTS / f"{name}-{scheme}.png")
    _media(page, "light")


# Presses ``part`` and waits until ``then`` (JavaScript) holds.
def press(page, part: str, then: str) -> None:
    page.click(part)
    page.js(f"await until(() => {then}, 20000); return 1")


# What a card (or an entry's card in the section) says and offers.
def said(page, part: str) -> dict:
    return page.js(f"""const c = document.querySelector('{part}');
      return {{text: c.innerText, state: (c.querySelector('[data-part=ce-state]') || {{}}).innerText || '',
        acts: [...c.querySelectorAll('button,a')].filter(b => b.offsetParent).map(b => b.innerText)}}""")


# Says that entry ``slug`` was made by a run of conversation ``cid``, which ended as ``state``.
def made(monkeypatch, slug: str, cid: str, offer: str, state: str = "passed", problems=()) -> None:
    from harness.custom_entries import making, store

    store.making(slug, "host-20260101-000000-abcdef", "Word count", cid, offer)
    monkeypatch.setattr(making, "standing", lambda st, s: {
        "run_id": "host-20260101-000000-abcdef", "state": state, "problems": list(problems)}
        if s == slug else None)


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_the_catalog_has_a_section_of_the_persons_own_entries(cw, tmp_path, width, height):
    from harness.custom_entries import folder, sharing, store

    usable()
    store.came_from("word-count", "made", run="host-20260101-000000-abcdef")
    put("letter-count")
    change(folder.root() / "letter-count", "adapter/manifest.yaml", "name: Word count", "name: Letter count")
    put("line-count")
    change(folder.root() / "line-count", "adapter/manifest.yaml", "name: Word count", "name: Line counter")
    usable("line-count", "file", "Bob")
    change(folder.root() / "line-count", "adapter/manifest.yaml", "name: Line counter", "name: Line count")
    sharing.Received().take(sharing.packed("word-count")[0], "crew", "Mira", "u-1", "crew-1")
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        section(page, cw)
        rows = page.js("""return [...document.querySelectorAll('[data-part=ce-entry]')].map(c => [c.querySelector('h4').innerText, c.dataset.state,
            (c.querySelector('[data-part=ce-state]') || {}).innerText || '', c.querySelector('.ce-by').innerText])""")
        by = {(r[0], r[1]): r for r in rows}
        assert by["Word count", "received"][2:] == ["Not approved yet", "Custom entry, made by Mira"], rows
        assert by["Letter count", "new"][2] == "Not approved yet", rows
        assert by["Line count", "changed"][2] == "Changed since you approved it", rows
        assert by["Word count", "ready"][3].startswith("Custom entry, made by you"), rows
        assert not page.js(SIDE)
        ready = said(page, "[data-part=ce-entry][data-state=ready]")
        assert {"Open folder", "Share", "Update", "Remove"} <= set(ready["acts"]), ready
        shots(page, f"catalog-{width}", "[data-part=ce-top]")
        page.click("[data-part=ce-entry][data-state=ready] [data-part=ce-open]")
        page.js("await new Promise(r => setTimeout(r, 400)); return 1")
        assert cw["opened"] == ["word-count"]

        # What changed is shown before it is approved again.
        press(page, "[data-part=ce-entry][data-state=changed] [data-part=ce-look]", "document.querySelector('[data-part=ce-diff]')")
        text = page.js("return document.querySelector('[data-part=ce-look-dialog]').innerText")
        assert "+name: Line count" in text and "-name: Line counter" in text and "Approve this version" in text, text
        shots(page, f"changed-{width}", "[data-part=ce-diff]")
        page.click("[data-part=ce-look-cancel]")

        # Remove asks first; the folder goes to Trash, and comes back from there.
        page.js("await until(() => !document.querySelector('.modal')); return 1")
        press(page, "[data-part=ce-entry][data-state=ready] [data-part=ce-remove]", "document.querySelector('[data-part=ce-remove-dialog]')")
        assert store.view("word-count").state == "ready"
        press(page, "[data-part=ce-remove-yes]", "!document.querySelector('[data-part=ce-entry][data-state=ready]')")
        assert not (folder.root() / "word-count").exists()
        page.js("await until(() => /\\(1\\)/.test(document.querySelector('#nav-trash').textContent)); openTrash();"
                " await until(() => document.querySelector('[data-part=trash-custom-entry]')); return 1")
        press(page, "[data-part=trash-ce-restore]", "!document.querySelector('[data-part=trash-custom-entry]')")
        assert store.view("word-count").state == "new"
        assert not page.errors, page.errors
    finally:
        page.close()


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_a_chat_offers_once_to_save_a_program(cw, tmp_path, monkeypatch, width, height):
    from harness.custom_entries import making, store

    asked = []
    monkeypatch.setattr(making, "start", lambda state, body: (asked.append(body), (202, {"run_id": "host-x", "slug": "x"}))[1])
    cid = chat(cw, ("call", "propose_save", {
        "as": "entry", "asked": "keep this as a tool", "from": "folder", "name": "Word count",
        "at": str(tmp_path / "home" / "tools" / "count"), "about": "Counts the words of a text."}))
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        card(page, cw, cid, "save")
        got = said(page, "[data-part=ce-card]")
        assert got["text"].startswith("Save “Word count” as a custom entry?"), got
        assert "It is a program that runs without a model" in got["text"] and "/tools/count" in got["text"], got
        assert got["acts"] == ["Save", "Other agent or model", "Not now"], got
        assert page.js("return document.querySelectorAll('[data-part=ce-card]').length") == 1 and not page.js(SIDE)
        # Last in the chat: after its messages, its plan and the run's notes and dividers.
        assert page.js("""const c = document.querySelector('[data-part=ce-card]');
            return [...document.querySelectorAll('[data-part=np-messages], #plan-card, .cr-note, .cr-divider')].every(x =>
              !x.contains(c) && !!(x.compareDocumentPosition(c) & Node.DOCUMENT_POSITION_FOLLOWING))""")
        shots(page, f"offer-{width}", "[data-part=ce-card]")
        press(page, "[data-part=ce-card] [data-part=ce-make]", "document.querySelector('[data-part=ce-model]') && document.querySelector('[data-part=ce-model]').value")
        # (On the person's plan nothing is spent, so no limit is asked for; on a paid connection it is.)
        assert page.js("return document.querySelector('[data-part=ce-usd]').parentNode.hidden") is True
        shots(page, f"make-{width}", "[data-part=ce-make-dialog] .ce-form")
        press(page, "[data-part=ce-make-start]", "!document.querySelector('[data-part=ce-make-dialog]')")
        assert asked[0]["from"]["kind"] == "folder" and asked[0]["conversation"] == cid, asked
        assert asked[0]["model"] == planner_standin.CONNECTION and asked[0]["name"] == "Word count", asked
        press(page, "[data-part=ce-not-now]", "!document.querySelector('[data-part=ce-card]')")
        assert store.declined(asked[0]["offer"])
        page.js("npRefresh(); await new Promise(r => setTimeout(r, 1200)); return 1")
        assert not page.js("return document.querySelectorAll('[data-part=ce-card]').length")
        assert not page.errors, page.errors
    finally:
        page.close()


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_what_it_can_access_is_shown_before_it_is_added(cw, tmp_path, monkeypatch, width, height):
    from harness.custom_entries import registry, store

    cid = chat(cw, ("call", "propose_save", {"as": "entry", "asked": "keep this", "from": "repo",
                                             "at": "github.com/octo/words", "name": "Word count", "about": "Counts words."}))
    from harness.haskap_agents import planner

    offer = planner.get(cid)["save"]["id"]
    put()
    store.came_from("word-count", "made", run="host-20260101-000000-abcdef")
    store.checked("word-count", store.view("word-count").digest, [])
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        made(monkeypatch, "word-count", cid, offer, "failed", ["Its test_word_count.py failed: 1 failed."])
        card(page, cw, cid, "failed")
        got = said(page, "[data-part=ce-card]")
        assert "did not become a custom entry" in got["text"] and "1 failed" in got["text"], got
        assert got["acts"] == ["Try again", "Not now", "Open the run"], got
        made(monkeypatch, "word-count", cid, offer)
        page.js("location.reload(); return 1")
        card(page, cw, cid, "ready")
        got = said(page, "[data-part=ce-card]")
        assert "“Word count” is ready to add" in got["text"] and "It passed Haskap’s checks." in got["text"], got
        for words in ("Your project", "Internet and network", "Accounts and keys", "Risk", "Low", "in the sandbox"):
            assert words in got["text"], (words, got)
        assert got["acts"][:2] == ["Add", "Open folder"] and not page.js(SIDE), got
        assert registry.get("custom-word-count") is None
        shots(page, f"approval-{width}", "[data-part=ce-card]")
        press(page, "[data-part=ce-approve]", "document.querySelector('[data-part=ce-card][data-kind=added]')")
        assert registry.why_not(registry.get("custom-word-count")) is None
        assert said(page, "[data-part=ce-card]")["acts"] == ["See it in the Catalog"]
        press(page, "[data-part=ce-in-catalog]", "document.querySelector('[data-part=ce-entry][data-state=ready]')")
        assert page.js("return document.querySelector('#cat-tab-custom').getAttribute('aria-selected')") == "true"
        assert not page.errors, page.errors
    finally:
        page.close()


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_one_a_teammate_sent_waits_for_the_person(cw, tmp_path, monkeypatch, width, height):
    from harness.custom_entries import folder, making, registry, sharing, store
    from harness.haskap_agents import planner

    usable()
    change(folder.root() / "word-count", "adapter/manifest.yaml", "name: Word count",
           "name: \"<img src=x onerror=window.hit=1>\"")
    v = store.approve("word-count", store.view("word-count").digest)
    store.checked("word-count", v.digest, [])
    data, _name = sharing.packed("word-count")
    store.remove("word-count")
    store.purge("word-count")
    cid = chat(cw)
    real = planner.get
    monkeypatch.setattr(planner, "get", lambda c, *a, **k: {**real(c, *a, **k), **(
        {"crew": {"id": "crew-1", "name": "Site", "members": [], "messages": []}} if c == cid else {})})
    rid = sharing.Received().take(data, "crew", "Mira", "u-1", "crew-1")
    ran = []
    monkeypatch.setattr(making, "check", lambda *a, **k: (ran.append(a[1]), (202, {"run_id": "host-x"}))[1])
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        card(page, cw, cid, "received")
        got = said(page, "[data-part=ce-card]")
        assert got["text"].startswith("Mira sent a custom entry: “<img src=x"), got
        assert "Custom entry, made by Mira" in got["text"] and "Nothing of it has run" in got["text"], got
        assert "Accounts and keys" in got["text"] and got["acts"] == ["Add and check it", "Not now"], got
        assert not page.js("return !!window.hit || !!document.querySelector('[data-part=ce-card] img')")
        assert not page.js(SIDE) and not folder.slugs() and not ran and not registry.entries()
        shots(page, f"received-{width}", "[data-part=ce-card]")
        press(page, "[data-part=ce-approve]", "!document.querySelector('[data-part=ce-card][data-kind=received]')")
        assert ran and sharing.Received().rows() == [] and rid
        assert registry.entries(usable=True) == {}                  # (Not before its checks passed.)
        assert not page.errors, page.errors
    finally:
        page.close()


def test_share_names_what_is_sent_and_a_plan_names_a_custom_step(cw, tmp_path):
    from harness.custom_entries import store

    usable()
    store.came_from("word-count", "made", run="host-20260101-000000-abcdef")
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        section(page, cw)
        press(page, "[data-part=ce-share]", "document.querySelector('[data-part=ce-files]')")
        files = page.js("return document.querySelector('[data-part=ce-files]').textContent")
        assert "adapter/manifest.yaml" in files and "tool/word_count.py" in files, files
        saved = page.js("""let got = null; const real = URL.createObjectURL; URL.createObjectURL = b => { got = b; return real(b); };
            document.querySelector('[data-part=ce-file]').click(); await until(() => got, 10000);
            return [got.size, new TextDecoder().decode((await got.arrayBuffer()).slice(0, 2))]""")
        assert saved[0] > 500 and saved[1] == "PK", saved
        cw["standin"].queue.append([("call", "propose_task", {
            "title": "Count the words", "goal": "Say how long the text is.", "done_when": ["a number"],
            "kill_criteria": ["no text"], "assumptions": ["plain text"],
            "plan": [{"entry": "custom-word-count", "entry_point": "count", "does": "Count its words"}],
            "alternatives": [{"summary": "By hand", "tradeoff": "slower"}]}), ("text", "Here is a plan.")])
        from harness.haskap_agents import planner
        v = planner.start("How many words has my text?", planner_standin.CONNECTION)
        assert (v.get("task") or {}).get("version") == 1, json.dumps(v)[:2000]
        signin.open_signed_in(page, cw, f"/#planner/{v['id']}")
        page.js("wfChoose('text'); await until(() => document.querySelector('[data-part=plan-step-custom]'), 30000); return 1", timeout=60)
        line = page.js("return document.querySelector('[data-part=plan-step-custom]').innerText")
        assert line.startswith("Custom entry, made by you · version ") and "unmodified" not in line, line
        assert not page.errors, page.errors
    finally:
        page.close()


CRM = {"name": "My contacts", "summary": "Finds a contact in the team's CRM.", "outcome": "Find a contact",
       "sandbox": {"workspace": "rw"}, "network": {"hosts": ["api.crm.example"], "local_ports": [5432]},
       "accounts": ["github", {"id": "my-crm", "name": "My CRM", "what": "Reads its contacts.",
                               "fields": [{"env": "CRM_TOKEN", "label": "API token"}], "hosts": ["api.crm.example"]}],
       "account_use": {"my-crm": {"required": True, "why": "to read contacts"},
                       "github": {"required": False, "why": "to look up issues"}}}


# One that needs an account of its own: what it can access says so, its Setup connects it, and one the
#   person made goes on working while they change it.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_an_entry_with_an_account_is_set_up_and_edited(cw, tmp_path, monkeypatch, width, height):
    from harness.custom_entries import making, store
    from harness.entries import accounts

    monkeypatch.setattr(making, "keep_current", lambda state: [])
    where = write("my-contacts", CRM, '["/bin/true"]')
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        section(page, cw)
        press(page, "[data-part=ce-look]", "document.querySelector('[data-part=ce-look-dialog] [data-part=ce-access]')")
        text = page.js("return document.querySelector('[data-part=ce-look-dialog]').innerText")
        for words in ("Only api.crm.example", "Programs on this computer, on ports 5432", "My CRM (needed): to read contacts",
                      "It is given CRM_TOKEN, sent only to api.crm.example.", "GitHub (optional): to look up issues", "High"):
            assert words in text, (words, text)
        shots(page, f"access-{width}", "[data-part=ce-access]")
        page.click("[data-part=ce-look-cancel]")
        usable("my-contacts", "made")
        page.js("await until(() => !document.querySelector('.modal')); return 1")
        section_again(page)
        got = said(page, "[data-part=ce-entry][data-state=ready]")
        assert "Connect My CRM in its Setup first." in got["text"] and "Setup" in got["acts"], got
        press(page, "[data-part=ce-setup]", "/My CRM/.test((document.querySelector('.modal') || {}).innerText || '')")
        assert not page.js(SIDE)
        shots(page, f"setup-{width}", ".modal")
        page.js("document.querySelector('.modal').remove(); return 1")
        accounts.save("custom-my-contacts.my-crm", {"CRM_TOKEN": "stand-in"})
        change(where, "adapter/manifest.yaml", "Finds a contact in the team", "Finds any contact in the team")
        assert store.view("my-contacts").state == "edited"
        section_again(page)
        got = said(page, "[data-part=ce-entry][data-state=edited]")
        assert got["state"] == "You changed it: Haskap checks it next", got
        assert "The version from before works meanwhile." in got["text"] and "in its Setup first" not in got["text"], got
        shots(page, f"edited-{width}", "[data-part=ce-entry][data-state=edited]")
        assert not page.errors, page.errors
    finally:
        page.close()


# In Arabic the section and what an entry can access read from right to left, with nothing cut off.
def test_the_section_in_arabic(cw, tmp_path, monkeypatch):
    from harness.runtime import language

    monkeypatch.setattr(language, "current", lambda: "ar")
    write("my-contacts", CRM, '["/bin/true"]')
    page = Page(tmp_path / "chrome", width=390, height=844)
    try:
        section(page, cw)
        press(page, "[data-part=ce-look]", "document.querySelector('[data-part=ce-look-dialog] [data-part=ce-access]')")
        text = page.js("return document.querySelector('[data-part=ce-access]').innerText")
        assert "api.crm.example" in text and "Accounts and keys" not in text and "Only " not in text, text
        assert page.js("return document.documentElement.dir") == "rtl" and not page.js(SIDE)
        shots(page, "access-ar-390", "[data-part=ce-access]")
        assert not page.errors, page.errors
    finally:
        page.close()


# ------------------------------------------------------------------ New entry

ASKED = "Check every export for missing columns, each time a new one arrives"
MADE = {"as": "entry", "asked": "Check every export for missing columns", "name": "Column check", "from": "idea",
        "about": "Reads a folder of exports (CSV or Excel) and compares each with the columns you expect. It writes one "
                 "list: the file, what is missing and what is new. A file it cannot read is listed too."}


# Runs are only recorded, once "go" is set; those of custom entries go on. Returns: {"runs", "go"}.
@pytest.fixture
def runs(cw, monkeypatch):
    from harness.custom_entries import making, store
    from harness.ui import host_runs

    out = {"runs": [], "go": threading.Event()}
    out["go"].set()

    def launch(state, rid, record, **kw):
        out["go"].wait(20)
        out["runs"].append(record)
        return 202, {"run_id": rid}

    monkeypatch.setattr(host_runs, "launch", launch)
    monkeypatch.setattr(making, "standing", lambda st, s: {"run_id": store.run_of(s)["run_id"], "state": "running", "problems": []}
                        if store.run_of(s) else None)
    return out


# How Haskap's first message in the chat looks: its own, its words' and its list's type and place.
BUBBLE = """const m = [...document.querySelectorAll('#thread .np-msgs > .np-msg[data-who=planner]')][0];
    const look = e => { const s = getComputedStyle(e); return ['fontSize', 'lineHeight', 'fontWeight', 'color', 'backgroundColor', 'padding', 'margin',
      'borderRadius', 'borderColor', 'maxWidth'].map(k => s[k]).join(' | '); };
    const r = m.getBoundingClientRect(), t = document.querySelector('#thread').getBoundingClientRect(), md = m.querySelector('.md');
    return {bubble: look(m), who: look(m.querySelector('.np-who')), words: [...md.querySelectorAll('p,ul,li,em')].map(look),
      size: [Math.round(r.left - t.left), Math.round(r.width), Math.round(r.height)], top: Math.round(r.top)}"""


# Asks the page which part has the focus (its data-part or data-action).
def focus(page) -> str:
    return page.js("const a = document.activeElement; return a.dataset.part || a.dataset.action || a.id || a.tagName")


# The empty section says what New entry does; its menu has what is needed now and then, and the whole of
# it works from the keyboard. With an entry there, its files are offered as well.
@pytest.mark.parametrize("width,height", [(1707, 1000), (390, 844)])
def test_the_empty_section_and_the_menu_of_new_entry(cw, tmp_path, width, height):
    from harness.custom_entries import folder

    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        section(page, cw)
        assert said(page, "[data-part=ce-none]")["text"].split("\n")[0] == "No entries of your own yet"
        assert ("Choose New entry and tell Haskap what it should do. It builds it, tests it and shows you what it can access "
                "before anything uses it.") in said(page, "[data-part=ce-none]")["text"]
        assert said(page, "[data-part=ce-top]")["acts"] == ["New entry", ""]
        assert page.js("return document.querySelector('[data-part=ce-more]').getAttribute('aria-label')") == "More entry actions"
        assert not page.js("return document.querySelector('[data-part=ce-make],[data-part=ce-import],[data-part=ce-open-all]')")
        assert not page.js(SIDE)
        shots(page, f"empty-{width}", "[data-part=ce-top]")
        menu = "return [...document.querySelectorAll('[data-part=ce-menu]:not([data-closing]) [role=menuitem]')].map(b => b.innerText)"
        press(page, "[data-part=ce-more]", "document.querySelector('[data-part=ce-menu]')")
        assert page.js(menu) == ["Add one someone sent you"]
        page.click("[data-part=ce-none] p")                                  # (A press outside closes it.)
        page.js("await until(() => !document.querySelector('[data-part=ce-menu]'), 5000); return 1")

        usable()
        put("letter-count")
        change(folder.root() / "letter-count", "adapter/manifest.yaml", "name: Word count", "name: Letter count")
        section_again(page)
        page.js("document.querySelector('[data-part=ce-more]').focus(); return 1")
        page.press("Enter")
        page.js("await until(() => document.querySelector('[data-part=ce-menu]'), 5000); return 1")
        assert page.js(menu) == ["Add one someone sent you", "Show their files"] and focus(page) == "import"
        assert page.js("return document.querySelector('[data-part=ce-more]').getAttribute('aria-expanded')") == "true"
        assert not page.js(SIDE)
        assert page.js("""const r = document.querySelector('[data-part=ce-menu]').getBoundingClientRect();
            return r.left >= 0 && r.right <= innerWidth""")
        shots(page, f"menu-{width}", "[data-part=ce-top]")
        for key, at in (("ArrowDown", "files"), ("ArrowDown", "import"), ("ArrowUp", "files"), ("Home", "import"), ("End", "files")):
            page.press(key)
            assert focus(page) == at, key
        page.press("Escape")
        assert focus(page) == "ce-more"
        page.js("await until(() => !document.querySelector('[data-part=ce-menu]'), 5000); return 1")
        page.js("await new Promise(r => setTimeout(r, 600)); return 1")
        page.press("Enter")
        page.js("await until(() => document.querySelector('[data-part=ce-menu]'), 5000); return 1")
        page.press("End")
        page.press("Enter")
        page.js("await new Promise(r => setTimeout(r, 500)); return 1")
        assert cw["opened"] == [""]
        assert not page.errors, page.errors
    finally:
        page.close()


# From New entry to the run: Haskap speaks first and nothing is made or sent; after the person's idea, one
# card says what will be made, by whom; Start waits with Haskap's animation and starts one run.
@pytest.mark.parametrize("width,height", [(1707, 1000), (390, 844)])
def test_new_entry_opens_a_chat_that_makes_one(cw, runs, tmp_path, width, height):
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    says = "Nothing in the Catalog does this yet, so an agent can write it. Press Start when the card is right."
    try:
        section(page, cw)
        page.js("""window.__posts = []; const real = window.fetch;
            window.fetch = (u, o) => { if (o && o.method === 'POST') window.__posts.push(String(u)); return real(u, o); }; return 1""")
        press(page, "[data-part=ce-new]", "document.querySelector('[data-part=np-opening] [data-part=np-opening-text]')")
        text = page.js("return document.querySelector('[data-part=np-opening-text]').innerText")
        for words in ("Which job should your entry do for you, the same way each time?", "a folder on this computer with a program in it", "a GitHub link", "just an idea",
                      "Use my script in ~/tools/rename", "I’ll show you what it can access before anything uses it."):
            assert words in text, (words, text)
        assert page.js("return [document.getElementById('input').placeholder, document.activeElement.id]") == [
            "An idea, a folder or a GitHub link…", "input"]
        assert "you start it" in page.js("return document.querySelector('[data-part=new-entry-hint]').innerText")
        assert not [p for p in page.js("return window.__posts") if "planner" in p or "custom" in p] and not page.js(SIDE)
        shots(page, f"opening-{width}", "[data-part=np-opening]")
        first = page.js(BUBBLE)

        cw["standin"].queue.append([("call", "propose_save", MADE), ("text", says)])
        page.js(f"""const i = document.getElementById('input'); i.value = {ASKED!r};
            i.dispatchEvent(new Event('input', {{bubbles: true}})); await until(() => !document.getElementById('send').disabled, 15000); return 1""")
        page.click("#send")
        page.js("await until(() => document.querySelector('[data-part=ce-card][data-kind=make]'), 30000);"
                " await new Promise(r => setTimeout(r, 900)); return 1", timeout=60)
        # Haskap's first message is the same bubble before and after the reply.
        then = page.js(BUBBLE)
        assert {**then, "top": 0} == {**first, "top": 0}, (first, then)
        got = said(page, "[data-part=ce-card]")
        assert got["text"].startswith("Make “Column check” a custom entry?") and MADE["about"] in got["text"], got
        for words in ("Made from", "Your idea: the agent writes the program", "Made by", "claude-haiku-5-5"):
            assert words in got["text"], (words, got)
        assert "Spending limit" not in got["text"] and got["acts"] == ["Start", "Other agent or model", "Not now"], got
        assert not runs["runs"] and not cw["started"] and not page.js(SIDE)
        shots(page, f"card-{width}", "[data-part=ce-card]")

        runs["go"].clear()
        page.js("const n = document.querySelector('[data-part=ce-card] [data-part=ce-name]'); n.value = 'Exports';"
                " n.dispatchEvent(new Event('input', {bubbles: true})); return 1")
        assert said(page, "[data-part=ce-card]")["text"].startswith("Make “Exports” a custom entry?")
        page.js("const b = document.querySelector('[data-part=ce-start]'); b.click(); b.click(); return 1")
        page.js("await until(() => { const w = document.querySelector('[data-part=ce-card] .ui-working'); return w && /Starting/.test(w.innerText); }, 5000); return 1")
        assert page.js("return document.querySelector('[data-part=ce-start]').disabled")
        runs["go"].set()
        page.js("await until(() => document.querySelector('[data-part=ce-card][data-kind=making]'), 20000); return 1")
        assert [r["custom_entry"]["name"] for r in runs["runs"]] == ["Exports"]
        shots(page, f"making-{width}", "[data-part=ce-card]")
        assert not page.errors, page.errors
    finally:
        page.close()


# A folder that is not a program's is refused on Start, in words, and the card stays; a repository's card
# says which. The home folder and what its card shows are the test's own.
def test_what_the_card_was_made_from_is_said_and_checked(cw, runs, tmp_path, monkeypatch):
    cid = chat(cw, ("call", "propose_save", {**MADE, "asked": "Can I keep this", "from": "folder", "at": str(tmp_path / "home")}))
    repo = chat(cw, ("call", "propose_save", {**MADE, "asked": "Can I keep this", "from": "repo", "at": "https://github.com/octo/a-very-long-name-of-a-repository"}))
    from harness.haskap_agents import conversation, planner
    for c in (cid, repo):
        conv = conversation.load(planner.Planner, c)
        conv.doc["intent"] = "entry"
        conv.save()
    page = Page(tmp_path / "chrome", width=390, height=844)
    try:
        card(page, cw, cid, "make")
        assert f"Folder {tmp_path / 'home'}" in " ".join(said(page, "[data-part=ce-card]")["text"].split())
        press(page, "[data-part=ce-start]", "document.querySelector('[data-part=ce-card] .problem').innerText.trim()")
        got = said(page, "[data-part=ce-card]")
        assert got["acts"][0] == "Start" and not runs["runs"], got
        assert not page.js("return document.querySelector('[data-part=ce-start]').disabled || !!document.querySelector('[data-part=ce-card] .ui-working')")
        shots(page, "refused-390", "[data-part=ce-card]")
        from harness.ui import host_runs
        monkeypatch.setattr(host_runs, "may_spend", lambda models: True)    # (A model that costs money.)
        card(page, cw, repo, "make")
        assert "Spending limit $" in " ".join(said(page, "[data-part=ce-card]")["text"].split())
        assert "GitHub repository github.com/octo/a-very-long-name-of-a-repository" in " ".join(said(page, "[data-part=ce-card]")["text"].split())
        assert not page.js(SIDE) and not page.errors, page.errors
    finally:
        page.close()


# In Arabic all of it reads from right to left, with no English left and nothing cut off; a path stays
# left to right.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_new_entry_in_arabic(cw, runs, tmp_path, monkeypatch, width, height):
    from harness.runtime import language

    monkeypatch.setattr(language, "current", lambda: "ar")
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        section(page, cw)
        text = page.js("return document.querySelector('#cat-shelf-custom').innerText")
        assert "entr" not in text.lower() and not page.js(SIDE), text
        press(page, "[data-part=ce-more]", "document.querySelector('[data-part=ce-menu]')")
        assert page.js("""const r = document.querySelector('[data-part=ce-menu]').getBoundingClientRect();
            return r.left >= 0 && r.right <= innerWidth && document.documentElement.dir === 'rtl'""")
        shots(page, f"menu-ar-{width}", "[data-part=ce-top]")
        page.press("Escape")
        press(page, "[data-part=ce-new]", "document.querySelector('[data-part=np-opening-text]')")
        text = page.js("return document.querySelector('[data-part=np-opening-text]').innerText")
        assert "GitHub" in text and "Which job" not in text and "idea" not in text, text
        shots(page, f"opening-ar-{width}", "[data-part=np-opening]")
        cid = chat(cw, ("call", "propose_save", {**MADE, "asked": "Can I keep this", "from": "folder", "at": str(tmp_path / "home" / "tools")}))
        from harness.haskap_agents import conversation, planner
        conv = conversation.load(planner.Planner, cid)
        conv.doc["intent"] = "entry"
        conv.save()
        card(page, cw, cid, "make")
        assert page.js("return getComputedStyle(document.querySelector('[data-part=ce-card] .ce-place')).direction") == "ltr"
        assert not page.js(SIDE) and "Made from" not in said(page, "[data-part=ce-card]")["text"]
        shots(page, f"card-ar-{width}", "[data-part=ce-card]")
        assert not page.errors, page.errors
    finally:
        page.close()


# Turning the Experiments off in Settings, System hides custom entries and touches nothing: the Catalog
# has no Custom tab and no New entry (its address shows the Catalog's own shelves), a saved workflow with
# one says at that step what is missing and where to turn them on, and all is there again once they are on.
@pytest.mark.experiments_off
@pytest.mark.parametrize("width,height", [(1707, 1000), (390, 844)])
def test_the_experiments_switch_hides_them_and_brings_them_back(cw, tmp_path, monkeypatch, width, height):
    from harness import experiments
    from harness.haskap_agents import catalog_view, workflow_recipes
    from harness.record import saved_workflows

    monkeypatch.setattr(experiments, "download_bytes", lambda: 0)
    experiments._mark(True)
    usable()
    steps = catalog_view.check_plan([{"entry": "custom-word-count", "entry_point": "count", "does": "Counts the words"}])[0]
    saved_workflows.save(workflow_recipes.workflow_of_steps("Word report", "Counts the words of each draft.", steps),
                         name="Word report", description="Counts the words of each draft.", steps=steps)
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)

    # Presses Settings' button ``action`` of the Experiments, and waits for the page that follows.
    def switch(action: str, now: str) -> None:
        signin.open_signed_in(page, cw, "/#settings/system")
        page.js(f"await until(() => document.querySelector('[data-part=experiments-{action}]'), 30000); return 1", timeout=60)
        for key in ("crews", "calls", "custom-entries"):
            assert page.js(f"return !!document.querySelector('[data-part=experiment-{key}]')"), key
        page.js("""const f = document.querySelector('[data-part=experiment-custom-entries]');
            (f.querySelector('summary') || f.querySelector('button')).click(); await new Promise(r => setTimeout(r, 500)); return 1""")
        assert "for jobs you repeat" in page.js("return document.querySelector('#settings-experiments').innerText")
        assert not page.js(SIDE)
        shots(page, f"experiments-{now}-{width}", "#settings-experiments")
        page.click(f"[data-part=experiments-{action}]")
        page.js("await new Promise(r => setTimeout(r, 1800)); return 1")

    # Opens the Catalog. Returns: its tabs, and whether New entry is there.
    def catalog() -> dict:
        signin.open_signed_in(page, cw, "/#catalog/custom")
        return page.js("""await until(() => document.querySelector('[data-part=catalog-tabs] [role=tab]'), 30000);
            await new Promise(r => setTimeout(r, 700));
            return {tabs: [...document.querySelectorAll('[data-part=catalog-tabs] [role=tab]')].map(b => b.dataset.tab),
              make: !!document.querySelector('[data-part=ce-new]')}""", timeout=60)

    # Returns: what View workflow says at the step that is missing ("" when none is).
    def missing() -> str:
        signin.open_signed_in(page, cw, "/#agent-profiles")
        return page.js("""await until(() => document.querySelector('#aw-tab-workflows'), 30000);
            document.getElementById('aw-tab-workflows').click();
            await until(() => document.querySelector('[data-part=view-workflow]'), 20000);
            document.querySelector('[data-part=view-workflow]').click();
            await until(() => document.querySelector('[data-part=workflow-doc]'), 10000); await new Promise(r => setTimeout(r, 500));
            return (document.querySelector('[data-part=workflow-step-agent-missing]') || {}).innerText || ''""", timeout=60)

    try:
        on = catalog()
        assert on["make"] and "custom" in on["tabs"] and missing() == "", on
        switch("off", "on")
        off = catalog()
        assert off["tabs"] and "custom" not in off["tabs"] and not off["make"], off
        shots(page, f"catalog-off-{width}", "[data-part=catalog-tabs]")
        why = missing()
        assert "“Word count”" in why and "Settings, System, Experiments" in why, why
        assert not page.js(SIDE)
        shots(page, f"workflow-off-{width}", "[data-part=workflow-step-agent-missing]")
        switch("on", "off")
        assert catalog() == on and missing() == ""
        assert not page.errors, page.errors
    finally:
        page.close()
