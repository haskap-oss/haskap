# tests/ui/test_profile_defaults_ui.py
# Purpose: Checks Apply recommended setup and Restore previous models on Agents and
#   workflows, in Chrome.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_defaults_preview.py and tests/ui/test_recommendations_ui.py (_page, _shot,
#   _menu).
#
# These are the only two setup actions there, in the ▾ menu beside New agent (page/myagents.js
# awSplit). Apply recommended setup first shows the
# whole setup in a preview, one compact line per agent that opens its card: what it uses now, what is recommended, its
# reasoning setting and what Apply does to it. Empty profiles are filled; a profile you
# chose yourself is kept unless you tick it; nothing is saved before the preview's
# Apply, and the server refuses an apply that names no preview. The saved profiles are
# backed up first, and one short line says what changed. Restore previous profiles lists
# the backups in a dialog and puts the chosen one back exactly. After a subscription is
# connected, one line says which empty profiles were filled.
# The connections are SIMULATED: accounts.routes answers from a fixed state (Claude
# subscription, ChatGPT plan, Kimi Code on Plus with HighSpeed refused, GLM Coding
# Plan). Nothing is sent to any provider. HASKAP_TEST_SHOTS names a directory for
# screenshots at desktop size.

from __future__ import annotations

import json
import time

import pytest

from harness.providers import accounts, route_policy
from harness.runtime import agent_profiles as ap
from harness.runtime import profile_defaults as pd
from tests.support import signin
from tests.support import team_world as tw
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("profile-defaults-ui")
SIZES = {"desktop": (1440, 900), "tablet": (768, 1024), "phone": (390, 844)}
SUBS = ("claude-code", "chatgpt", "kimi-code", "glm-coding")
REFUSED = {"kimi-for-coding-highspeed": {"problem": "plan", "limited": True, "persistent": True,
                                         "reason": "Not included in your Kimi Code plan (Plus)."}}
MINE = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}


# Installs the simulated connections, with Kimi Code ready, its HighSpeed model refused
# by the plan and its refused modes taken from route_policy.
# Returns: the route states from team_world.routes.
def _routes(monkeypatch, connected=(*SUBS, "kimi")):
    # As accounts.routes answers: Kimi Code refuses only the modes
    # route_policy gives a reason for; the Kimi Platform key is a paid API.
    r = tw.route("kimi-code")
    modes = {m: why for m in (route_policy.INTERACTIVE, route_policy.UNATTENDED)
             if (why := route_policy.reason("kimi-code", m))}
    over = {"kimi-code": accounts.Route(adapter=r.adapter, connected=True, permitted=True,
                                        state="ready", model_limits=REFUSED,
                                        refused_modes=modes or None)}
    return tw.routes(monkeypatch, connected=connected, **over)


# Opens every agent's full card in the preview (each is a compact line until opened).
OPEN_ALL = ("for (const b of document.querySelectorAll('#defaults-preview [data-part=defaults-row-toggle]"
            "[aria-expanded=false]')) b.click(); return 1")


# Returns the saved agent profiles from the profiles file, or {} when it does not exist.
def _stored() -> dict:
    p = ap._path()
    return json.loads(p.read_text())["profiles"] if p.exists() else {}


# The journey world with every profile cleared, the simulated connections installed and
# the builder saved as the person's own choice (MINE).
# Returns: the journey dict plus the monkeypatch and the routes.
@pytest.fixture
def world(journey, monkeypatch):
    for d in ap.PROFILES:
        ap.clear(d.id)
    rts = _routes(monkeypatch)
    ap.save("builder", MINE, [], rts=rts)
    return {**journey, "monkeypatch": monkeypatch, "rts": rts}


# Opens a signed-in Chrome page of size size at path (Agents and workflows by default).
# Returns: the Page.
def _page(ui, tmp_path, size, path="/#agent-profiles"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    signin.open_signed_in(page, ui, path)
    return page


# Presses `action` (apply, restore, import or export-all) in the ▾ menu beside New agent on Agents
# and workflows, as a person does: the ▾ with a click, then the item.
def _menu(page, action):
    page.click("#agents-new-more")
    page.click(f"[data-part=agents-menu] [data-action={action}]")


# Takes a screenshot named name, scrolled to selector when given, when HASKAP_TEST_SHOTS
# is set; does nothing otherwise.
def _shot(page, name, selector=None):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    if selector:
        page.js(f"const e = document.querySelector({json.dumps(selector)}), c = document.getElementById('chat');"
                " if (e && c) c.scrollTop += e.getBoundingClientRect().top - c.getBoundingClientRect().top - 8;"
                " await new Promise(r => setTimeout(r, 400)); return 1")
    time.sleep(0.3)
    page.shot(SHOTS / name)


# Apply without a preview is refused; the preview fills empty profiles, keeps the
# person's own choice unless ticked, lets a change be left out, orders paid API
# positions after subscriptions and backs up first; Restore puts a chosen backup back
# exactly after a confirm.
@pytest.mark.parametrize("size", ["desktop"])
def test_apply_previews_keeps_your_own_choice_and_restore_puts_it_back(world, tmp_path, size):
    before = _stored()
    page = _page(world, tmp_path, size)
    try:
        page.js("await until(() => document.querySelector('#defaults-apply:not([disabled])')"
                " && document.querySelector('#aw-agents [data-part=agent-card]'), 30000); return 1")
        page.click("#agents-new-more")
        seen = page.js("""return {actions: [...document.querySelectorAll('[data-part=agents-menu] [role=menuitem]:not(:disabled)')].map(b => b.dataset.action),
            text: document.getElementById('profiles-page').innerText}""")
        page.press("Escape")
        # (Which actions the page offers is test_recommend_ui's; here only Apply's own flow.)
        assert "apply" in seen["actions"], seen
        assert "Web search is left out" not in seen["text"]
        # An apply that names no preview is refused, and changes nothing.
        refused = page.js("return await post('/api/profile-defaults/apply', {})"
                          ".catch(e => ({ok: false, error: String(e)}))")
        assert refused["ok"] is False and "Preview" in refused["error"], refused
        assert _stored() == before and pd.backups() == []
        # The preview: nothing is saved yet.
        _menu(page, "apply")
        page.js("await until(() => document.querySelector('#defaults-preview[open] [data-part=defaults-row]'),"
                " 30000); return 1")
        page.js(OPEN_ALL)
        rows = page.js("""return [...document.querySelectorAll('#defaults-preview [data-part=defaults-row]')]
            .map(r => ({profile: r.dataset.profile, action: r.dataset.action, text: r.innerText,
                        box: !!r.querySelector('[data-part=defaults-replace]')}))""")
        by = {r["profile"]: r for r in rows}
        assert set(by) == {p.id for p in ap.PROFILES}
        assert by["builder"]["action"] == "keep" and by["builder"]["box"]
        assert "Claude Opus 5.5" in by["builder"]["text"]                 # what it uses now
        assert all(r["action"] == "fill" for p, r in by.items() if p != "builder")
        assert "Reasoning" in by["lead-builder"]["text"] and "high" in by["lead-builder"]["text"]
        assert by["documentation"]["action"] == "fill"
        # Six positions in order, each said as how it is billed: a second model
        # on a subscription already listed says it shares that limit.
        doc = by["documentation"]["text"]
        assert "Claude Sonnet 5.5 · Claude subscription" in doc and "Backup 1" in doc, doc
        lines = page.js("return [...document.querySelectorAll('#defaults-preview [data-profile=documentation]"
                        " [data-part=defaults-positions] li')].map(li => [li.dataset.billing,"
                        " (li.querySelector('[data-part=defaults-position-note]') || {}).textContent || ''])")
        assert 1 <= len(lines) <= ap.MAX_BACKUPS, lines
        # A paid API's condition is said once, under Connections, never on each backup.
        for billing, note in lines:
            assert note == "" or note.endswith("usage limit"), note
            assert billing != "api" or note == "", (billing, note)
        assert _stored() == before and pd.backups() == []
        page.js("const r = document.querySelector('#defaults-preview [data-profile=documentation]');"
                " r.scrollIntoView({block: 'center'}); await new Promise(f => setTimeout(f, 300)); return 1")
        _shot(page, f"profiles-recommended-preview-documentation-{size}-standin.png")
        page.js("document.querySelector('#defaults-preview [data-part=defaults-row]')"
                ".scrollIntoView({block: 'start'}); await new Promise(f => setTimeout(f, 300)); return 1")
        _shot(page, f"profiles-recommended-preview-{size}-standin.png")
        page.js("const r = document.querySelector('#defaults-preview [data-profile=builder]');"
                " r.scrollIntoView({block: 'center'}); await new Promise(f => setTimeout(f, 300)); return 1")
        _shot(page, f"profiles-recommended-preview-kept-{size}-standin.png")
        label = page.js("return document.getElementById('defaults-preview-apply').textContent")
        assert label == f"Apply {len(ap.PROFILES) - 1} changes", label
        # A change can be left out: unticked, the preview is worked out again
        # without it and Apply leaves that profile as it is.
        page.click("#defaults-preview [data-profile=coordinator] [data-part=defaults-take]")
        page.js("await until(() => document.querySelector('#defaults-preview [data-profile=coordinator]')"
                "?.dataset.action === 'skip', 30000); return 1")
        label = page.js("return document.getElementById('defaults-preview-apply').textContent")
        assert label == f"Apply {len(ap.PROFILES) - 2} changes", label
        page.click("#defaults-preview-apply")
        page.js("await until(() => { const n = document.getElementById('defaults-notice');"
                " return n && !n.hidden && n.textContent.startsWith('Applied'); }, 30000); return 1")
        notice = page.js("return document.getElementById('defaults-notice').textContent")
        assert "1 of your own choices kept" in notice, notice
        after = _stored()
        assert set(after) == {p.id for p in ap.PROFILES} - {"coordinator"}
        assert after["builder"]["primary"] == MINE
        # Paid API positions only after every subscription one; Kimi Code in
        # run roles too, like any other subscription.
        with_kimi = set()
        for pid, v in after.items():
            kinds = [e["route"] in SUBS for e in [v["primary"], *v["backups"]]]
            assert kinds == sorted(kinds, reverse=True), (pid, v)
            if any(e["route"] == "kimi-code" for e in [v["primary"], *v["backups"]]):
                with_kimi.add(pid)
        assert with_kimi - {"spec"}, sorted(with_kimi)
        backups = pd.backups()
        assert len(backups) == 1
        kept = json.loads((ap._path().parent / pd.BACKUP_DIR / backups[0]["name"]).read_text())
        assert kept["profiles"] == before
        _shot(page, f"profiles-after-apply-{size}-standin.png", "#profiles-heading")
        # The saved chain in its editor says the same of each backup: one on a
        # subscription already listed shares that limit, nothing else does.
        page.js("location.hash = '#agent-profiles/documentation'; await until(() =>"
                " document.querySelectorAll('#agent-profile-documentation [data-part=chain-slot]').length > 1,"
                " 30000); return 1")
        shares = page.js("return [...document.querySelectorAll('#agent-profile-documentation [data-part=chain-slot]')]"
                         ".slice(1).map(s => (s.querySelector('[data-part=slot-shares]') || {}).textContent || '')")
        assert [x.rstrip(".") for x in shares] == [
            x if x.endswith("usage limit") else "" for _b, x in lines], (shares, lines)
        page.js("location.hash = '#agent-profiles'; await until(() =>"
                " document.querySelector('#defaults-apply:not([disabled])'), 30000); return 1")
        # Ticked, your own choice is replaced too.
        _menu(page, "apply")
        page.js("await until(() => document.querySelector('#defaults-preview[open] [data-part=defaults-replace]'),"
                " 30000); return 1")
        # (The one left out before is offered again; left out again here.)
        page.click("#defaults-preview [data-profile=coordinator] [data-part=defaults-take]")
        page.js("await until(() => document.querySelector('#defaults-preview [data-profile=coordinator]')"
                "?.dataset.action === 'skip', 30000); return 1")
        assert page.js("return document.getElementById('defaults-preview-apply').disabled")
        page.click("#defaults-preview [data-part=defaults-replace]")
        page.click("#defaults-preview-apply")
        page.js("await until(() => { const n = document.getElementById('defaults-notice');"
                " return n && !n.hidden && n.textContent.startsWith('Applied to 1 agent'); }, 30000); return 1")
        replaced = _stored()
        assert replaced["builder"]["primary"] != MINE
        assert {k: v for k, v in replaced.items() if k != "builder"} == \
            {k: v for k, v in after.items() if k != "builder"}
        # Restore previous profiles: the dialog lists the backups; Restore after a confirm.
        # (Enabled once the page has read the backups.)
        page.js("await until(() => !document.getElementById('defaults-restore-open').disabled, 15000);"
                " return 1")
        _menu(page, "restore")
        page.js("await until(() => document.querySelector('#defaults-restore[open] [data-part=defaults-restore-pick]'),"
                " 30000); return 1")
        page.js("document.querySelectorAll('#defaults-restore [data-part=defaults-restore-pick]')[1].click(); return 1")
        page.js("await until(() => document.querySelector('[data-part=defaults-restore-confirm]'), 10000); return 1")
        assert _stored() == replaced, "nothing restored before the confirming click"
        page.click("[data-part=defaults-restore-confirm]")
        page.js("await until(() => { const n = document.getElementById('defaults-notice');"
                " return n && !n.hidden && n.textContent.startsWith('Restored'); }, 30000); return 1")
        assert _stored() == before
        assert len(pd.backups()) == 3
    finally:
        page.quit()


PREVIEW = """
  const d = await api('/api/profile-defaults'), dlg = document.getElementById('defaults-preview');
  const lead = dlg.querySelector('.def-lead'), how = dlg.querySelector('[data-part=defaults-how]');
  const pill = e => { const b = e.querySelector(':scope > [data-part=billing-kind]'); return b ? {text: b.textContent,
    radius: parseFloat(getComputedStyle(b).borderRadius), size: parseFloat(getComputedStyle(b).fontSize)} : null; };
  const rows = [...dlg.querySelectorAll('[data-part=defaults-row]')].map(r => {
    const src = r.querySelector('[data-part=defaults-sources]'), why = r.querySelector('.def-why');
    const first = r.querySelector('.def-first');
    const out = {profile: r.dataset.profile, why: why ? why.innerText : '', text: r.innerText,
      folded: src ? !src.open : null,
      positions: [first ? {billing: '', pill: pill(first.parentElement)} : null,
                  ...[...r.querySelectorAll('[data-part=defaults-positions] li')].map(li => ({billing: li.dataset.billing, pill: pill(li)}))]};
    if (src) { src.open = true; out.sources = src.innerText; src.open = false; }
    return out; });
  return {lead: lead.innerText, how: how ? {open: how.open, text: how.textContent} : null,
          kind: KIND_WORD, agents: (d.proposal || {}).agents || [], sources: d.sources || {}, rows,
          wide: dlg.scrollWidth - dlg.clientWidth};
"""


# At desktop and phone sizes, the preview's lead is at most two short sentences with
# details folded, each agent's reason is in plain words with its cited figures and
# sources only under a folded Sources, and every position's billing is in the one pill
# style, backups no larger.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_preview_says_why_in_plain_words_with_its_sources_folded(world, tmp_path, size):
    page = _page(world, tmp_path, size)
    try:
        page.js("await until(() => document.querySelector('#defaults-apply:not([disabled])'), 30000); return 1")
        _menu(page, "apply")
        page.js("await until(() => document.querySelector('#defaults-preview[open] [data-part=defaults-row]'),"
                " 30000); return 1")
        _shot(page, f"profiles-recommended-review-{size}-standin.png")
        page.js(OPEN_ALL)
        seen = page.js(PREVIEW)
        page.js("const r = document.querySelector('#defaults-preview [data-profile=spec]');"
                " r.querySelector('[data-part=defaults-sources]').open = true;"
                " r.querySelector('[data-part=defaults-sources]').scrollIntoView({block: 'center'});"
                " await new Promise(f => setTimeout(f, 300)); return 1")
        _shot(page, f"profiles-recommended-sources-{size}-standin.png")
        assert page.errors == [], page.errors
    finally:
        page.quit()
    # 1. The lead: at most two sentences, short; the rest folded beneath it.
    lead = seen["lead"].strip()
    assert lead.count(". ") + 1 <= 2 and len(lead.split()) <= 40, lead
    assert seen["how"] and not seen["how"]["open"] and len(seen["how"]["text"].split()) > len(lead.split())
    assert seen["wide"] <= 0, seen["wide"]
    # 2. Each reason: the server's plain words shown, its cited figures and
    # every source it names only under its Sources, folded.
    by = {r["profile"]: r for r in seen["rows"]}
    checked = 0
    for a in seen["agents"]:
        ev, row = a.get("evidence") or {}, by.get(a["profile"])
        if not row or not ev.get("primary_cited"):
            continue
        checked += 1
        assert ev["primary"] in row["why"], (a["profile"], ev["primary"], row["why"])
        assert row["folded"] is True, a["profile"]
        for k in ("primary_cited", "backup1_cited"):
            if ev.get(k):
                assert ev[k] not in row["text"], (a["profile"], k, row["text"])
                assert ev[k] in row["sources"], (a["profile"], k)
        for k in ev["sources"]:
            assert seen["sources"][k] and seen["sources"][k] in row["sources"], (a["profile"], k)
    assert checked >= len(seen["agents"]) // 2, checked
    # 3. Every position's billing in a pill, the same words as everywhere
    # (KIND_WORD); the backups' no larger than the primary's.
    for r in seen["rows"]:
        if not r["positions"][0]:
            continue
        a = next(x for x in seen["agents"] if x["profile"] == r["profile"])
        first, *rest = r["positions"]
        assert first["pill"] and first["pill"]["text"] == seen["kind"]["api" if a["billing"][0] == "api"
                                                                       else "subscription"], r
        for p in rest:
            assert p["pill"], (r["profile"], p)
            assert p["pill"]["text"] == seen["kind"]["api" if p["billing"] == "api" else "subscription"], p
            assert p["pill"]["radius"] == first["pill"]["radius"] and p["pill"]["size"] <= first["pill"]["size"], p


# What the preview shows of each agent's line and card (LINES): its compact line's parts and
# height, whether its full card is shown, and its ticks.
LINES = """
  const dlg = document.getElementById('defaults-preview'), shown = e => !!(e && (e.offsetWidth || e.offsetHeight));
  const rows = [...dlg.querySelectorAll('[data-part=defaults-row]')].map(r => {
    const t = r.querySelector('[data-part=defaults-row-toggle]'), tick = r.querySelector('.def-sum input');
    return {profile: r.dataset.profile, action: r.dataset.action,
      primary: r.querySelector('[data-part=defaults-primary]').innerText,
      backups: r.querySelector('[data-part=defaults-backups]').innerText,
      mark: r.querySelector('[data-part=defaults-mark]').innerText,
      expanded: t.getAttribute('aria-expanded'), card: shown(r.querySelector('[data-part=defaults-full]')),
      line: r.querySelector('.def-sum').offsetHeight, tick: tick ? {shown: shown(tick), checked: tick.checked} : null}; });
  return {rows, wide: dlg.scrollWidth - dlg.clientWidth,
          paid: (dlg.innerText.match(/spending is approved/g) || []).length};
"""


# J7 (page part). The recommended setup is one compact line per agent: its name, the primary it
# has after Apply, how many backups and what Apply does, with its tick on the line. A line opens
# that agent's full card (keyboard too); a tick works the preview out again and keeps the open
# card open and the ticks shown. Nothing is wider than the dialog, and the paid API condition is
# said at most once.
@pytest.mark.parametrize("size", ["desktop", "tablet", "phone"])
def test_the_preview_is_a_compact_line_per_agent_that_opens_its_card(world, tmp_path, size):
    page = _page(world, tmp_path, size)
    try:
        page.js("await until(() => document.querySelector('#defaults-apply:not([disabled])'), 30000); return 1")
        _menu(page, "apply")
        page.js("await until(() => document.querySelector('#defaults-preview[open] [data-part=defaults-row]'),"
                " 30000); return 1")
        proposal = page.js("return (await api('/api/profile-defaults')).proposal.agents")
        first = page.js(LINES)
        _shot(page, f"preview-compact-{size}-standin.png")
        # The documentation agent's card, opened from the keyboard.
        page.js("const t = document.querySelector('#defaults-preview [data-profile=documentation]"
                " [data-part=defaults-row-toggle]'); t.scrollIntoView({block: 'center'}); t.focus(); return 1")
        page.press("Enter")
        opened = page.js(LINES)
        card = page.js("return document.querySelector('#defaults-preview [data-profile=documentation]"
                       " [data-part=defaults-full]').innerText")
        _shot(page, f"preview-compact-open-{size}-standin.png")
        # The coordinator's change left out: worked out again, the card stays open.
        page.click("#defaults-preview [data-profile=coordinator] [data-part=defaults-take]")
        page.js("await until(() => document.querySelector('#defaults-preview [data-profile=coordinator]')"
                "?.dataset.action === 'skip', 30000); return 1")
        ticked = page.js(LINES)
        assert page.errors == [], page.errors
    finally:
        page.quit()
    by = {r["profile"]: r for r in first["rows"]}
    want = {a["profile"]: a for a in proposal if a["action"] != "none"}
    assert set(by) == set(want) and len(by) == len(ap.PROFILES), sorted(by)
    # Every line folded, one short line each (two on a phone), its card hidden.
    tall = {"desktop": 50, "tablet": 70, "phone": 110}[size]
    bad = [(r["profile"], r["expanded"], r["card"], r["line"]) for r in first["rows"]
           if r["expanded"] != "false" or r["card"] or r["line"] > tall]
    assert not bad, bad
    doc, mine = by["documentation"], by["builder"]
    pos = want["documentation"]["positions"]
    assert doc["primary"].startswith(pos[0]["label"]) and doc["mark"] == "Will fill", doc
    assert doc["backups"] == f"+{len(pos) - 1} backups", doc
    assert doc["tick"] == {"shown": True, "checked": True}, doc
    assert mine["mark"] == "Your choice, kept" and mine["primary"].startswith("Claude Opus 5.5"), mine
    assert mine["tick"] == {"shown": True, "checked": False}, mine
    assert first["wide"] <= 0 and first["paid"] <= 1, first
    # Opened: that card only, with what the line folds away.
    op = {r["profile"]: r for r in opened["rows"]}
    assert [p for p, r in op.items() if r["card"]] == ["documentation"], op
    assert op["documentation"]["expanded"] == "true", op["documentation"]
    assert "Recommended" in card and "Backup 1" in card and "Reasoning" in card, card
    assert opened["wide"] <= 0, opened["wide"]
    # After the tick: still open, and the left-out change shown on its line.
    tk = {r["profile"]: r for r in ticked["rows"]}
    assert tk["documentation"]["card"] and tk["documentation"]["expanded"] == "true", tk["documentation"]
    assert tk["coordinator"]["mark"] == "Left as it is", tk["coordinator"]
    assert tk["coordinator"]["tick"] == {"shown": True, "checked": False}, tk["coordinator"]


# The paid API line says what is true for this setup: the recommendation puts a paid API only
# last, and an agent kept as the person chose it with a paid API first is named.
def test_the_paid_api_line_names_a_kept_agent_with_a_paid_api_first(world, tmp_path):
    ap.save("coordinator", {"route": "kimi", "model": "kimi/kimi-k3"}, [], rts=world["rts"])
    page = _page(world, tmp_path, "desktop")
    try:
        page.js("await until(() => document.querySelector('#defaults-apply:not([disabled])'), 30000); return 1")
        _menu(page, "apply")
        line = page.js("return (await until(() => document.querySelector('#defaults-preview [data-part=defaults-paid]'), 30000)).innerText")
        assert page.errors == [], page.errors
    finally:
        page.quit()
    assert line == ("The recommendation puts a paid API only last. Kept as they are, Coordinator uses a paid API"
                    " first. A run uses a paid API only when its spending is approved."), line


# After a new connection fills empty profiles, the page says once how many were filled
# and the person's own builder choice is kept. The line can be dismissed, and once shown it
# is not said again after a reload.
def test_after_a_new_connection_the_filled_profiles_are_said_once(world, tmp_path):
    for d in ap.PROFILES:
        if d.id != "builder":
            ap.clear(d.id)
    event = pd.fill_new_connections(world["rts"])
    assert event and "builder" not in event["filled"]
    page = _page(world, tmp_path, "desktop")
    try:
        page.js("await until(() => { const n = document.getElementById('defaults-notice');"
                " return n && !n.hidden; }, 30000); return 1")
        text = page.js("return document.getElementById('defaults-notice').textContent")
        assert f"filled {len(event['filled'])} empty agent profiles" in text
        assert ap.get("builder").primary == MINE
        _shot(page, "profiles-filled-notice-desktop-standin.png", "#profiles-heading")
        page.click("[data-part=defaults-notice-dismiss]")
        assert page.js("return document.getElementById('defaults-notice').hidden") is True
        # Shown once: the server was told, and a reload of the page does not say it again.
        for _ in range(100):
            if pd.notice() == "":
                break
            time.sleep(0.1)
        assert pd.notice() == "", "the line was not marked shown"
        page.js("location.reload(); return 1")
        page.js("await until(() => document.querySelector('#defaults-apply:not([disabled])'), 30000);"
                " await new Promise(r => setTimeout(r, 1500)); return 1")
        assert page.js("const n = document.getElementById('defaults-notice'); return !n || n.hidden") is True
        assert page.errors == [], page.errors
    finally:
        page.quit()
