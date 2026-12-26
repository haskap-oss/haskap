# tests/ui/test_plan_versions_ui.py
# Purpose: Checks the versions of a proposed plan in the chat in a real Chrome (page/plan.js
#   hostPlanChat, page/new_planner.js draw): each version's card stays where it was proposed, the same
#   card, folded and opened from its header; when a new one comes live the one before collapses in
#   place and the new one eases in, brought into view near the bottom and leaving what is read alone
#   further up; what the person folded or opened survives the conversation's redraws, which replay
#   nothing; on a reload the earlier ones are collapsed; an earlier one is read only, with its own
#   graph while it is open; a started version keeps its place; reduced motion, phone width, light,
#   dark and a theme of the person's own.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's (tests/support/planner_standin.py); nothing reaches a
# provider and `harness host` is never started. HASKAP_TEST_SHOTS names a directory for screenshots
# (its "plan-versions" folder).

from __future__ import annotations

import json

import pytest

from tests.journeys.test_ui_journey import CHROME
from tests.planning.test_team_tree_ui import world  # noqa: F401 - the fixture
from tests.support import planner_standin, signin
from tests.support.browser import Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("plan-versions")
DOES = ["Build a playable prototype: grid movement, food, growth, score and restart",
        "Scan the code for secrets", "Review the finished change and say what is missing"]
ENTRIES = ["superpowers", "gitleaks", "superpowers"]
# (gitleaks has two entry points, scan and history: a step names which.)
POINTS = ["", "scan", ""]


# The plan's version n: n steps.
def task(n: int, title: str = "Snake game in pygame") -> dict:
    return {"title": title, "goal": f"Goal of version {n}: a playable game as a desktop window, in a new folder.",
            "done_when": [f"version {n} runs"], "kill_criteria": ["it needs a network"],
            "assumptions": [f"assumption of version {n}"],
            "plan": [{"entry": ENTRIES[k], "does": DOES[k],
                      **({"entry_point": POINTS[k]} if POINTS[k] else {})} for k in range(n)],
            "alternatives": [{"summary": f"Another way {n}", "tradeoff": "slower"}]}


# The stand-in installation: every entry installed, one connection, a project, runs only recorded.
# Returns: the world with "standin".
@pytest.fixture
def pw(world, monkeypatch, tmp_path):  # noqa: F811
    from harness.entries import install
    from harness.haskap_agents import hosting
    from harness.runtime import agent_profiles as ap
    from harness.runtime import child_reaper
    from harness.ui import host_runs, server
    from tests.support import team_world as tw

    monkeypatch.setattr(server.UIState, "github_status", lambda self: {
        "connected": True, "login": "octo", "source": "token", "can_disconnect": True})
    monkeypatch.setattr(server.UIState, "target_chosen", lambda self: True)
    tw.routes(monkeypatch, connected=("claude-code",))
    ap.save("spec", {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}, [])
    standin = planner_standin.install(monkeypatch)
    state = world["state"]
    state.host_runs_root = tmp_path / "host-runs"
    started: list[list[str]] = []

    class _Proc:
        pid = 999999

        def poll(self):
            return 0

    state.host_spawn = lambda argv, **kw: (started.append(list(argv)), _Proc())[1]
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    ref = planner_standin.CONNECTION
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": ref, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
         "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [ref])
    host_runs._REQUESTS.clear()
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "widgets"})
    return {**world, "standin": standin, "started": started}


# Starts a conversation whose first turn proposes version 1. Returns: its id.
def start(w, title: str = "Snake game in pygame", said: str = "Here is a plan for the game.") -> str:
    from harness.haskap_agents import planner

    w["standin"].queue.append([("call", "propose_task", task(1, title)), ("text", said)])
    v = planner.start("Build me a playable Snake game in pygame.", planner_standin.CONNECTION)
    assert v["task"]["version"] == 1, v
    return v["id"]


# The person asks for a change, once the turn before is over (its plan is on the page a moment earlier); the turn
# proposes version n (after the gate, when one is named).
def change(page, w, cid: str, n: int, gate: str = "", text: str = "Add a pause menu and save the high score.") -> None:
    w["standin"].queue.append([*([("wait", gate)] if gate else []), ("call", "propose_task", task(n)),
                               ("text", f"Done. Version {n} adds it.")])
    page.js(f"const r = await until(async () => {{ const r = await post('/api/agents/c/{cid}/say', {{text: {json.dumps(text)}}});"
            " return r.kind !== 'busy' && r; }, 30000);"
            " if (!r.accepted) throw new Error(JSON.stringify(r)); npRefresh(); return 1")


# Opens conversation cid and waits for version n's card, filled, with its graph.
def open_at(page, w, cid: str, n: int) -> None:
    signin.open_signed_in(page, w, f"/#planner/{cid}")
    ready(page, n)


def ready(page, n: int) -> None:
    page.js(f"""await until(() => document.querySelector('#plan-card[data-version="{n}"] #plan-start')
        && document.querySelector('#plan-card[data-version="{n}"] [data-part=plan-workflow-graph] svg'), 60000);
        await until(async () => !(await api('/api/agents/c/' + view.id)).speaking, 30000);
        await new Promise(r => setTimeout(r, 1400)); return 1""", timeout=120)


# What the page shows of the cards, in the chat's order.
CARDS = """const msgs = document.querySelector('[data-part=np-messages]');
  return [...document.querySelectorAll('[data-part=agent-conversation] .plan-card[data-flow=host]')].map(c => ({
    v: Number(c.dataset.version), id: c.id, open: c.querySelector('[data-part=plan-fold]').getAttribute('aria-expanded') === 'true',
    collapsed: c.dataset.collapsed === 'true', inChat: msgs.contains(c), h: c.offsetHeight,
    head: c.querySelector('.plan-hd').innerText.replace(/\\s+/g, ' ').trim(), name: c.querySelector('[data-part=plan-fold]').textContent.replace(/\\s+/g, ' ').trim(),
    before: (c.previousElementSibling || {}).innerText || '', start: !!c.querySelector('[data-part=plan-start]'),
    graphs: c.querySelectorAll('.g-host').length, text: c.innerText}))"""
GRAPHS = "return [...document.querySelectorAll('.g-host')].length"
# Every animation started on a card from now on, by version: [version, what it animates].
WATCH = """window.__anims = []; const was = Element.prototype.animate;
  Element.prototype.animate = function (k, o) { if (this.classList && this.classList.contains('plan-card'))
    window.__anims.push([Number(this.dataset.version), Object.keys(k[0]).sort().join('+')]); return was.call(this, k, o); }; return 1"""


def cards(page) -> list[dict]:
    return page.js(CARDS)


def shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


def media(page, scheme: str = "light", still: bool = False) -> None:
    page.call("Emulation.setEmulatedMedia", features=[
        {"name": "prefers-color-scheme", "value": scheme},
        {"name": "prefers-reduced-motion", "value": "reduce" if still else "no-preference"}])


# v1, then v2, then v3 live: each where it was proposed, the same card; the one before collapses in
# place as the new one eases in, once; folds survive redraws, which replay nothing; on a reload the
# earlier ones are collapsed.
def test_v1_v2_v3_each_stays_where_it_was_proposed(pw, tmp_path):
    cid = start(pw)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        media(page)
        open_at(page, pw, cid, 1)
        one = cards(page)
        page.js(WATCH)
        change(page, pw, cid, 2)
        page.js("await until(() => document.querySelector('#plan-card[data-version=\"2\"]'), 30000); return 1")
        ready(page, 2)
        two, anims = cards(page), page.js("return window.__anims")
        graphs = page.js(GRAPHS)
        # Opened again by hand: its own graph beside the newest's, read only.
        page.click("#plan-card-v1 [data-part=plan-fold]")
        page.js("await until(() => document.querySelector('#plan-card-v1 [data-part=plan-workflow-graph] svg'), 30000);"
                " await new Promise(r => setTimeout(r, 900)); return 1")
        opened, both = cards(page), page.js(GRAPHS)
        ro = page.js("""const c = document.getElementById('plan-card-v1');
            return {buttons: [...c.querySelectorAll('button')].map(b => b.innerText.trim() || b.getAttribute('aria-label') || ''), inputs: c.querySelectorAll('input').length,
                    inert: c.querySelectorAll('[inert]').length, opacity: getComputedStyle(c).opacity,
                    ids: [...document.querySelectorAll('[id]')].map(e => e.id).filter((x, i, all) => x && all.indexOf(x) !== i),
                    fit: (c.querySelector('.g-host') || {dataset: {}}).dataset.fit}""")
        # What a step must say before it runs is a quiet line on it for each; nothing to say, no line.
        said = page.js("""const say = p => hostPlanStepSaid(p).map(d => d && d.textContent).filter(Boolean).join(' ') || null;
            return [say({works_here: 'yes', memory: []}), say({works_here: 'It needs an API key'}), say({works_here: 'yes', memory: ['a', 'b'], refused_before: 'Its model declined it before.'})]""")
        # Redraws: a message, then another: neither the folds nor the graphs change, nothing is replayed.
        page.js("window.__anims.length = 0; window.__n1 = document.getElementById('plan-card-v1'); window.__n2 = document.getElementById('plan-card');"
                " window.__g1 = window.__n1.querySelector('.g-host'); document.querySelector('#plan-card-v1 [data-part=plan-fold]').focus(); return 1")
        for k in range(2):
            pw["standin"].queue.append([("text", f"Noted {k}.")])
            page.js(f"await post('/api/agents/c/{cid}/say', {{text: 'One more thing {k}'}}); npRefresh();"
                    f" await until(() => document.querySelector('[data-part=np-messages]').innerText.includes('Noted {k}.'), 30000);"
                    " await new Promise(r => setTimeout(r, 700)); return 1")
        kept = page.js("""return {same: window.__n1.isConnected && window.__n2.isConnected && window.__g1.isConnected,
            anims: window.__anims, focus: (document.activeElement.closest('.plan-card') || {}).id || ''}""")
        redrawn = cards(page)
        # Version 3: the newest collapses, the one the person opened stays open.
        change(page, pw, cid, 3)
        page.js("await until(() => document.querySelector('#plan-card[data-version=\"3\"]'), 30000); return 1")
        ready(page, 3)
        three, anims3 = cards(page), page.js("return window.__anims")
        page.click("#plan-card-v1 [data-part=plan-fold]")
        page.js("await until(() => document.getElementById('plan-card-v1').dataset.collapsed === 'true', 5000); return 1")
        left = page.js(GRAPHS)
        page.reload()
        ready(page, 3)
        page.js(WATCH)
        loaded, anims_load = cards(page), page.js("return window.__anims")
        away = page.js("location.hash = '#settings'; await until(() => view.kind === 'settings', 5000);"
                       " await new Promise(r => setTimeout(r, 300)); return [document.querySelectorAll('.plan-card').length, hostPlanGraphs.size, hostPlanNodes.size]")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert [(c["v"], c["open"], c["inChat"]) for c in one] == [(1, True, True)], one
    assert one[0]["head"] == "Proposed plan Version 1" and "Here is a plan" in one[0]["before"], one
    assert [(c["v"], c["open"], c["collapsed"], c["id"]) for c in two] == [
        (1, False, True, "plan-card-v1"), (2, True, False, "plan-card")], two
    assert two[0]["head"] == "Proposed plan Snake game in pygame · 1 step Version 1" and two[0]["h"] < 70, two
    assert "Here is a plan" in two[0]["before"] and "Version 2 adds it" in two[1]["before"], two
    assert not two[0]["start"] and two[1]["start"] and graphs == 1, (two, graphs)
    assert anims.count([1, "height"]) == 1 and anims.count([2, "opacity+transform"]) == 1, anims
    # The earlier card is the same card, with its own task and steps.
    assert opened[0]["open"] and both == 2 and opened[0]["graphs"] == 1, (opened, both)
    for words in ("Goal of version 1", "Graph", "Text", "Workflow", "claude-haiku-5-5",
                  "Alternative: Another way 1"):
        assert words in opened[0]["text"], (words, opened[0]["text"])
    assert ro["fit"], ro
    assert said == [None, "Does not work on this connection here: It needs an API key.",
                    "Its model declined it before. Given 2 remembered facts."], said
    # No folds that say the task or the workflow again in words.
    assert "The full task" not in opened[0]["text"] and "in words" not in opened[0]["text"], opened
    for b in ("Start run", "Save as workflow", "Use this instead", "Forget", "Remove"):
        assert b not in ro["buttons"], ro
    assert "Full screen" in " ".join(ro["buttons"]) and ro["inputs"] == 0 and ro["inert"] == 0 and ro["opacity"] == "1", ro
    assert [x for x in ro["ids"] if x.startswith("plan-")] == [], ro
    assert kept["same"] and kept["anims"] == [] and kept["focus"] == "plan-card-v1", kept
    assert [(c["v"], c["open"]) for c in redrawn] == [(1, True), (2, True)], redrawn
    assert [(c["v"], c["open"], c["start"]) for c in three] == [(1, True, False), (2, False, False), (3, True, True)], three
    assert [2, "height"] in anims3 and [1, "height"] not in anims3 and [3, "opacity+transform"] in anims3, anims3
    assert left == 1 and [(c["v"], c["collapsed"]) for c in loaded] == [(1, True), (2, True), (3, False)], (left, loaded)
    assert anims_load == [] and away == [0, 0, 0], (anims_load, away)


# The words of a long reply, so the conversation scrolls.
LONG = "\n\n".join(f"Paragraph {k}: what the game does and how it is built, in some detail." for k in range(14))
# From the moment card v1 begins to collapse, for ms: how far message `sel`'s top is from the chat's top, as each
# frame shows it (read right after it: within one, the page may not have put it back in its place yet), in
# window.__tops; how often the collapse was started, in window.__starts. In the middle of it the conversation
# is drawn again twice, whole: each read of it counts as news.
FOLLOW = """const was = Element.prototype.animate, read = api; let n = 0; window.__starts = 0;
  api = async (...x) => { const r = await read(...x); return /^\\/api\\/agents\\/c\\/[^/?]+$/.test(x[0]) ? {...r, redraw: ++n} : r; };
  const follow = () => { const chat = document.getElementById('chat'), out = [], t0 = performance.now(), shown = new MessageChannel();
    const step = () => shown.port2.postMessage(0);
    shown.port1.onmessage = () => { const e = %s; out.push(e ? Math.round(e.getBoundingClientRect().top - chat.getBoundingClientRect().top) : null);
      if (performance.now() - t0 < %d) requestAnimationFrame(step); else { api = read; window.__tops = out; } };
    requestAnimationFrame(step); setTimeout(() => npRefresh(), 60); setTimeout(() => npRefresh(), 200); };
  Element.prototype.animate = function (k, o) { if (this.id === 'plan-card-v1' && 'height' in k[0] && !window.__starts++) follow(); return was.call(this, k, o); }; return 1"""
MSG = "[...document.querySelectorAll('[data-part=np-messages] > .np-msg')].find(m => m.innerText.includes('%s'))"


# Further up, what the person reads stays where it is while the card above it collapses; near the
# bottom the new plan is brought into view, and a redraw in the middle of a collapse neither stops
# it nor starts it again. busy: the page draws nothing for that many ms right after the collapse began
# (a slow computer), so the collapse ends that much later: it is followed to its end.
@pytest.mark.parametrize("busy", [0, 400])
def test_the_scroll_follows_near_the_bottom_and_stays_further_up(pw, tmp_path, busy):
    cid = start(pw)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        media(page)
        open_at(page, pw, cid, 1)
        for k in range(2):
            pw["standin"].queue.append([("text", f"Part {k}.\n\n{LONG}")])
            page.js(f"await post('/api/agents/c/{cid}/say', {{text: 'Tell me more {k}'}}); npRefresh();"
                    f" await until(() => document.querySelector('[data-part=np-messages]').innerText.includes('Part {k}.'), 30000);"
                    f" await until(async () => !(await api('/api/agents/c/{cid}')).speaking, 30000); await new Promise(r => setTimeout(r, 600)); return 1")
        # Reading the first long reply, its card out of view above.
        page.js(f"const m = {MSG % 'Part 0.'}; const chat = document.getElementById('chat');"
                " chat.scrollTop += m.getBoundingClientRect().top - chat.getBoundingClientRect().top - 120; return 1")
        where = page.js(f"return Math.round({MSG % 'Part 0.'}.getBoundingClientRect().top - document.getElementById('chat').getBoundingClientRect().top)")
        change(page, pw, cid, 2, gate="two", text="Change it")
        page.js("await until(() => document.querySelector('#title') && (agentViews.get(view.id) || {}).speaking, 10000); await new Promise(r => setTimeout(r, 500)); return 1")
        # The card collapses slowly, so the frames between are seen; the conversation is drawn again in the middle.
        page.js(FOLLOW % (MSG % "Part 0.", 1300))
        if busy:
            page.js("const was = hostPlanFollow; hostPlanFollow = (...a) => { was(...a); hostPlanFollow = was;"
                    f" const t = performance.now(); while (performance.now() - t < {busy}) {{ /* busy */ }} }}; return 1")
        pw["standin"].gate("two").set()
        tops = page.js("return await until(() => window.__tops, 25000)", timeout=40)
        ready(page, 2)
        after = page.js(f"return Math.round({MSG % 'Part 0.'}.getBoundingClientRect().top - document.getElementById('chat').getBoundingClientRect().top)")
        starts = page.js("return window.__starts")
        up = cards(page)
        # At the bottom: the next one comes into view, its header and more.
        page.js("const c = document.getElementById('chat'); c.scrollTop = c.scrollHeight; return 1")
        change(page, pw, cid, 3, text="And again")
        page.js("await until(() => document.querySelector('#plan-card[data-version=\"3\"]'), 30000); return 1")
        ready(page, 3)
        down = page.js("""const c = document.getElementById('chat'), n = document.getElementById('plan-card').getBoundingClientRect(), r = c.getBoundingClientRect();
            return {top: Math.round(n.top - r.top), high: c.clientHeight, bottom: Math.round(n.bottom - r.top)}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    seen = [t for t in tops if t is not None]
    assert abs(where - 120) <= 2 and len(seen) > 5, (where, seen)
    assert max(seen) - min(seen) <= 3 and abs(after - where) <= 3, (where, seen, after)
    assert starts == 1 and [(c["v"], c["open"]) for c in up] == [(1, False), (2, True)], (starts, up)
    assert 0 <= down["top"] <= down["high"] * 0.35, down


# The newest can be collapsed too, with the keyboard, and stays so across redraws and when a newer
# one comes; opening one again draws its graph again, fitted; reduced motion moves nothing.
def test_folding_by_hand_is_kept_and_reduced_motion_moves_nothing(pw, tmp_path):
    cid = start(pw)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        media(page, still=True)
        open_at(page, pw, cid, 1)
        page.js(WATCH)
        page.js("document.querySelector('#plan-card [data-part=plan-fold]').focus(); return 1")
        page.press("Enter")
        shut = page.js("return [document.getElementById('plan-card').dataset.collapsed, document.querySelectorAll('.g-host').length, document.getElementById('plan-card').offsetHeight]")
        pw["standin"].queue.append([("text", "Noted.")])
        page.js(f"await post('/api/agents/c/{cid}/say', {{text: 'One more thing'}}); npRefresh();"
                " await until(() => document.querySelector('[data-part=np-messages]').innerText.includes('Noted.'), 30000);"
                f" await until(async () => !(await api('/api/agents/c/{cid}')).speaking, 30000); await new Promise(r => setTimeout(r, 700)); return 1")
        still_shut = cards(page)
        page.press("Enter")
        page.js("await until(() => document.querySelector('#plan-card .g-host svg'), 10000); await new Promise(r => setTimeout(r, 600)); return 1")
        again = page.js("""const g = document.querySelector('#plan-card .g-host'), c = g.querySelector('.g-canvas').getBoundingClientRect();
            return {open: document.querySelector('#plan-card [data-part=plan-fold]').getAttribute('aria-expanded'), fit: g.dataset.fit, w: c.width, h: c.height}""")
        page.press("Enter")
        change(page, pw, cid, 2)
        page.js("await until(() => document.querySelector('#plan-card[data-version=\"2\"] #plan-start'), 30000); await new Promise(r => setTimeout(r, 1500)); return 1")
        two, anims = cards(page), page.js("return window.__anims")
        # Opening version 1 (collapsed when it was replaced) reads it again, read only.
        page.click("#plan-card-v1 [data-part=plan-fold]")
        page.js("await until(() => document.querySelector('#plan-card-v1 .g-host svg'), 20000); return 1")
        opened = cards(page)
        # Opened again while it still collapses (its collapse held): read anew, read only, never the old Start.
        media(page)
        page.js("""const was = Element.prototype.animate; Element.prototype.animate = function (k, o) { const a = was.call(this, k, o);
            if (this.id === 'plan-card-v2' && 'height' in k[0] && !window.__once) { window.__once = true; a.pause(); } return a; }; return 1""")
        change(page, pw, cid, 3)
        page.js("await until(() => window.__once && document.querySelector('#plan-card[data-version=\"3\"] #plan-start'), 30000);"
                " document.querySelector('#plan-card-v2 [data-part=plan-fold]').click();"
                " await until(() => document.querySelector('#plan-card-v2 .g-host svg'), 20000); await new Promise(r => setTimeout(r, 800)); return 1")
        caught = page.js("const c = document.getElementById('plan-card-v2'); return [c.querySelectorAll('[inert]').length, !!c.querySelector('[data-part=plan-start]'), c.innerText.includes('Goal of version 2'), c.dataset.folding || '']")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert caught == [0, False, True, ""], caught
    assert shut[0] == "true" and shut[1] == 0 and shut[2] < 70, shut
    assert [(c["open"], c["collapsed"]) for c in still_shut] == [(False, True)], still_shut
    assert again["open"] == "true" and again["fit"] and again["w"] > 300 and again["h"] >= 150, again  # (150: a graph of one row)
    assert [(c["v"], c["open"]) for c in two] == [(1, False), (2, True)] and anims == [], (two, anims)
    assert opened[0]["open"] and not opened[0]["start"] and "Goal of version 1" in opened[0]["text"], opened


# A version a run was started from stays where it was started, above the run's divider, when a newer
# one comes: collapsed, its run listed on it; the newest is below and can be started.
def test_a_started_version_stays_above_its_run(pw, tmp_path):
    cid = start(pw)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        media(page)
        open_at(page, pw, cid, 1)
        page.click("#plan-start")
        page.js("await until(() => document.querySelector('#plan-card [data-part=plan-started]') && document.querySelector('[data-part=run-divider]'), 30000); return 1")
        ran = page.js("""const c = document.getElementById('plan-card'), d = document.querySelector('[data-part=run-divider]');
            return [!!(c.compareDocumentPosition(d) & Node.DOCUMENT_POSITION_FOLLOWING), c.nextElementSibling === d]""")
        change(page, pw, cid, 2)
        page.js("await until(() => document.querySelector('#plan-card[data-version=\"2\"] #plan-start'), 30000); await new Promise(r => setTimeout(r, 1500)); return 1")
        two = cards(page)
        order = page.js("""const d = document.querySelector('[data-part=run-divider]'), a = document.getElementById('plan-card-v1'), b = document.getElementById('plan-card');
            return [a.nextElementSibling === d, !!(d.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING)]""")
        page.click("#plan-card-v1 [data-part=plan-fold]")
        page.js("await until(() => document.querySelector('#plan-card-v1 [data-part=plan-started]'), 20000); return 1")
        mine = page.js("return [...document.querySelectorAll('#plan-card-v1 [data-part=plan-started]')].map(x => x.dataset.run).length")
        # The server refuses the replaced version whatever asks for it.
        refused = page.js(f"return (await post('/api/agents/c/{cid}/start', {{task_version: 1, workflow: 'haskap', request_id: 'old-' + Date.now()}})).error || ''")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert ran == [True, True] and order == [True, True], (ran, order)
    assert [(c["v"], c["open"], c["start"]) for c in two] == [(1, False, False), (2, True, True)], two
    assert mine == 1 and "The plan changed since you read it" in refused, (mine, refused)


# A conversation from before versions were kept: its one plan is last, as it was; the voice call's
# copy of the card is not folded and keeps a graph of its own; a picture of it has none.
def test_a_conversation_without_history_and_the_calls_copy(pw, tmp_path):
    from harness.haskap_agents import planner

    cid = start(pw)
    conv = planner._load(planner.Planner, cid)
    del conv.doc["plan_at"]
    conv.add("person", "And after the plan")
    conv.save()
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        media(page)
        open_at(page, pw, cid, 1)
        one = cards(page)
        last = page.js("const c = document.getElementById('plan-card'); return !document.querySelector('[data-part=np-messages]').contains(c) && c.compareDocumentPosition(document.querySelector('[data-part=np-messages]')) & Node.DOCUMENT_POSITION_PRECEDING")
        copy = page.js(f"""const v = await api('/api/agents/c/{cid}'), box = document.createElement('div'); document.getElementById('thread').append(box);
            const s = hostPlanCard(v, {{say: () => {{}}, scope: 'stage'}}); s.removeAttribute('id'); box.append(s); await s.filled;
            const pic = hostPlanCard(v, {{say: () => {{}}, scope: 'picture', picture: true}}); pic.removeAttribute('id'); box.append(pic); await pic.filled;
            await until(() => s.querySelector('.g-host svg'), 20000);
            const out = {{folds: box.querySelectorAll('[data-part=plan-fold]').length, stage: s.querySelectorAll('.g-host').length, pic: pic.querySelectorAll('.g-host').length,
              chat: document.querySelectorAll('#plan-card .g-host').length, heads: [...box.querySelectorAll('.plan-hd')].map(h => h.innerText.replace(/\\s+/g, ' '))}};
            box.remove(); return out""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert [(c["v"], c["open"], c["inChat"]) for c in one] == [(1, True, False)] and last, (one, last)
    assert copy == {"folds": 0, "stage": 1, "pic": 0, "chat": 1,
                    "heads": ["Proposed plan Version 1", "Proposed plan Version 1"]}, copy


# A theme of the person's own.
OWN = """HaskapAppearance.setPreferences({version: 2, theme: 'st-own12345', savedThemes: [{id: 'st-own12345', name: 'Plum',
  colors: {light: {background: '#F6EFF7', ink: '#2E1A35', accent: '#7A2E8E', panel: '#FFFFFF', dim: '#6B5474', border: '#DCC9E2'}, dark: {}}, style: {}, text: {}, material: {}, background: {effect: 'off'}}]});
  HaskapAppearance.choose('st-own12345'); await new Promise(r => setTimeout(r, 300)); return HaskapAppearance.current()"""


# At desktop and phone width, light, dark and in a theme of the person's own: a collapsed card is one
# line a finger can press, nothing is wider than the page, and a collapse half way looks like one.
@pytest.mark.parametrize("width,height", [(1280, 860), (390, 844)])
def test_the_versions_at_every_size_and_theme(pw, tmp_path, width, height):
    cid = start(pw, title="A playable Snake game in pygame with a pause menu and a saved high score")
    name = "desktop" if width > 500 else "phone"
    page = Page(tmp_path / "chrome", width=width, height=height)
    try:
        media(page)
        open_at(page, pw, cid, 1)
        shot(page, f"v1-{name}-light.png")
        # The second version, its collapse held half way for a picture.
        page.js("""const was = Element.prototype.animate; Element.prototype.animate = function (k, o) {
            const a = was.call(this, k, o); if (window.__hold && this.classList.contains('plan-card')) { a.pause(); a.currentTime = 150; (window.__held = window.__held || []).push(a); } return a; };
            window.__hold = true; return 1""")
        change(page, pw, cid, 2)
        page.js("await until(() => document.querySelector('#plan-card[data-version=\"2\"]') && document.getElementById('plan-card-v1'), 30000); return 1")
        page.js("await new Promise(r => setTimeout(r, 900)); document.getElementById('plan-card-v1').scrollIntoView({block: 'start'}); return 1")
        half = page.js("const c = document.getElementById('plan-card-v1'); return [c.offsetHeight, c.dataset.folding || '']")
        shot(page, f"mid-collapse-{name}-light.png")
        page.js("window.__hold = false; for (const a of window.__held) a.finish(); return 1")
        ready(page, 2)
        got = {}
        for scheme in ("light", "dark", "own"):
            media(page, "dark" if scheme == "dark" else "light")
            if scheme == "own":
                assert page.js(OWN) == "st-own12345"
            page.js("document.getElementById('plan-card-v1').scrollIntoView({block: 'center'}); await new Promise(r => setTimeout(r, 400)); return 1")
            got[scheme] = page.js("""const c = document.getElementById('plan-card-v1'), b = c.querySelector('[data-part=plan-fold]'), r = b.getBoundingClientRect();
                return {h: r.height, w: r.width, card: c.offsetHeight, lines: Math.round(c.querySelector('.plan-fold-line').getBoundingClientRect().height),
                        ver: c.querySelector('.plan-fold-v').getBoundingClientRect().right <= c.getBoundingClientRect().right, sw: document.documentElement.scrollWidth, iw: innerWidth,
                        left: r.left, color: getComputedStyle(b).color, ink: getComputedStyle(c).color, cut: getComputedStyle(c.querySelector('.plan-fold-line')).textOverflow}""")
            shot(page, f"v1-collapsed-{name}-{scheme}.png")
        page.click("#plan-card-v1 [data-part=plan-fold]")
        page.js("await until(() => document.querySelector('#plan-card-v1 .g-host svg'), 20000); await new Promise(r => setTimeout(r, 900));"
                " document.getElementById('plan-card-v1').scrollIntoView({block: 'start'}); return 1")
        for scheme in ("light", "dark"):
            media(page, scheme)
            page.js("HaskapAppearance.choose('pearl'); await new Promise(r => setTimeout(r, 400)); return 1")
            shot(page, f"v1-opened-{name}-{scheme}.png")
        wide = page.js("return [document.documentElement.scrollWidth, innerWidth, document.getElementById('plan-card-v1').getBoundingClientRect().width, document.getElementById('plan-card').getBoundingClientRect().width]")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert half[1] == "true" and half[0] > 80, half  # (a collapsed one is under 70)
    for scheme, g in got.items():
        assert g["h"] >= 44 and g["card"] <= 64 and g["lines"] <= 24 and g["ver"], (scheme, g)
        assert g["sw"] <= g["iw"] + 1 and g["color"] == g["ink"] and g["cut"] == "ellipsis", (scheme, g)
    assert wide[0] <= wide[1] + 1 and wide[2] == wide[3], wide


# A turn, from the message to the reply, while a card's header has the focus moves nothing: the chat stays
# scrolled where it was, at its bottom, further up and at the card itself, whose height stays the same (that Haskap still
# answers is said beside its Start run).
def test_a_redraw_with_the_focus_in_a_card_scrolls_nothing(pw, tmp_path):
    cid = start(pw)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    tops, says = [], []
    try:
        media(page)
        open_at(page, pw, cid, 1)
        pw["standin"].queue.append([("text", f"Long.\n\n{LONG}{LONG}")])
        page.js(f"await post('/api/agents/c/{cid}/say', {{text: 'Tell me'}}); npRefresh(); await until(() => document.querySelector('[data-part=np-messages]').innerText.includes('Long.'), 30000);"
                f" await until(async () => !(await api('/api/agents/c/{cid}')).speaking, 30000); await new Promise(r => setTimeout(r, 2500)); return 1")
        for _ in range(2):
            page.click("#plan-card [data-part=plan-fold]")
            page.js("await new Promise(r => setTimeout(r, 700)); return 1")
        for at in ("c.scrollHeight", "c.scrollHeight - c.clientHeight - 420", "300"):
            page.js(f"const c = document.getElementById('chat'); c.scrollTop = {at}; await new Promise(r => setTimeout(r, 300)); return 1")
            before = page.js("return document.getElementById('chat').scrollTop")
            gate = f"noted {at}"
            pw["standin"].queue.append([("wait", gate), ("text", "Noted.")])
            # (Every frame from the redraws on; the turn goes on until the card says so.)
            seen = page.js(f"""const c = document.getElementById('chat'), out = [], tall = []; let on = true; (async () => {{ const f = () => {{ out.push(c.scrollTop); tall.push(document.getElementById('plan-card').offsetHeight); if (on) requestAnimationFrame(f); }}; f(); }})();
                window.__still = {{out, tall, off: () => {{ on = false; }}}};
                window.__n = document.querySelectorAll('[data-part=np-messages] > .np-msg').length; await post('/api/agents/c/{cid}/say', {{text: 'One more'}}); npRefresh();
                await until(() => /still answering/.test(document.getElementById('plan-card').innerText), 30000);
                return [document.getElementById('plan-start').disabled, document.querySelector('#plan-card [data-part=plan-answering]') ? 'beside' : 'above']""", timeout=60)
            says.append(seen)
            pw["standin"].gate(gate).set()
            seen = page.js("""const {out, tall, off} = window.__still;
                await until(() => document.querySelectorAll('[data-part=np-messages] > .np-msg').length >= window.__n + 2, 30000);
                await until(() => !document.getElementById('plan-start').disabled && !/still answering/.test(document.getElementById('plan-card').innerText), 30000);
                await new Promise(r => setTimeout(r, 300)); off(); return [Math.min(...out), Math.max(...out), Math.min(...tall), Math.max(...tall)]""", timeout=60)
            focus = page.js("return (document.activeElement.closest('.plan-card') || {}).id || ''")
            tops.append((before, seen, focus))
        held = page.js("return [document.getElementById('chat').style.overflowAnchor, hostPlanNoAnchors]")
        assert not page.errors, page.errors
    finally:
        page.close()
    for before, (lowest, highest, low, tall), focus in tops:
        assert focus == "plan-card", tops
        assert abs(lowest - before) <= 1 and abs(highest - before) <= 1 and low == tall, tops
    assert says == [[True, "beside"]] * 3, says
    assert held == ["", 0], held


# The Workspace panel's Plan, from the first proposal on: the graph of its workflow as it is now (beside the
# card's own in the chat, kept as it stands while the chat goes on, gone with the panel), then the plan's
# versions newest first, with what
# each changed and the steps of the plan as it is now; Open in chat opens a version's card and brings it
# into view (at phone width the panel closes for it). A message sent from further up is brought into view.
@pytest.mark.parametrize("width", [1280, 390])
def test_the_panel_lists_the_plans_versions(pw, tmp_path, width):
    cid = start(pw)
    page = Page(tmp_path / "chrome", width=width, height=860)
    try:
        media(page, still=True)
        open_at(page, pw, cid, 1)
        page.click("[data-part=ws-open]")
        look = """const s = document.querySelector('[data-part=ws-plan]');
            return {tabs: [...document.querySelectorAll('[data-part=ws-tab]')].map(t => t.dataset.tab + (t.getAttribute('aria-selected') === 'true' ? '*' : '')),
                    rows: [...s.querySelectorAll('li[data-version]')].map(l => [l.dataset.version, [...l.querySelectorAll('[data-part=ws-plan-changes] li')].map(x => x.textContent)]),
                    wide: document.documentElement.scrollWidth > innerWidth + 1}"""
        drawn = """const f = await until(() => { const f = document.querySelector('[data-part=ws-plan-flow]'); return f && f.querySelectorAll('.g-node').length ? f : null; }, 20000), g = f.querySelector('[data-part=plan-workflow-graph]'), r = g.getBoundingClientRect(), b = document.querySelector('.cr-side-body').getBoundingClientRect();
            return {steps: JSON.parse(g.dataset.steps), first: f.parentNode.firstElementChild === f, fits: r.left >= b.left - 1 && r.right <= b.right + 1 && r.height > 200, kept: g.querySelector('svg').dataset.mine || '',
                    card: document.querySelectorAll('#plan-card [data-part=plan-workflow-graph] .g-node').length > 0}"""
        one = page.js("await until(() => document.querySelector('[data-part=ws-plan]'), 10000);" + look)
        graphs = [page.js(drawn)]
        page.js("document.querySelector('[data-part=ws-plan-flow] svg').dataset.mine = '1'; wsShow(); return 1")
        graphs.append(page.js(drawn))
        change(page, pw, cid, 2)
        page.js("await until(() => document.querySelector('[data-part=ws-plan] li[data-version=\"2\"]'), 30000);"
                " await until(async () => !(await api('/api/agents/c/' + view.id)).speaking, 30000);"
                " await new Promise(r => setTimeout(r, 600)); return 1", timeout=60)
        two = page.js(look)
        graphs.append(page.js("await until(() => { const g = document.querySelector('[data-part=ws-plan-flow] [data-part=plan-workflow-graph]'); return g && JSON.parse(g.dataset.steps).length === 2; }, 20000);" + drawn))
        shot(page, f"panel-{width}.png")
        page.click("[data-part=ws-tab][data-tab=activity]")
        gone = page.js("return [document.querySelectorAll('[data-part=ws-plan-flow]').length, wsFlow.gkey, document.querySelectorAll('#plan-card .g-node').length > 0]")
        page.click("[data-part=ws-tab][data-tab=workflow]")
        # (Clear of the round Help button in the corner.)
        page.js("document.querySelector(\"[data-part=ws-plan] li[data-version='1'] [data-part=ws-plan-open]\").scrollIntoView({block: 'center'}); return 1")
        page.click("[data-part=ws-plan] li[data-version='1'] [data-part=ws-plan-open]")
        shown = page.js("""await new Promise(r => setTimeout(r, 500));
            const c = document.getElementById('plan-card-v1'), b = c.getBoundingClientRect(), k = document.getElementById('chat').getBoundingClientRect();
            return {open: c.querySelector('[data-part=plan-fold]').getAttribute('aria-expanded'), inView: b.top >= k.top - 2 && b.top < k.bottom,
                    panel: !!document.querySelector('[data-part=ws-side]')}""")
        # A message sent while reading at the top.
        pw["standin"].queue.append([("text", "Noted.")])
        page.js("if (wsPanel) wsClose(); document.getElementById('chat').scrollTop = 0; return 1")
        page.click("#input")
        page.type("One more thing")
        # (Until the page knows the turn before is over, this button is Stop.)
        page.js("await until(() => document.getElementById('send').dataset.mode === 'send', 15000); return 1")
        page.click("#send")
        left = page.js("await until(() => document.querySelector('[data-part=np-messages]').innerText.includes('Noted.'), 30000);"
                       " await new Promise(r => setTimeout(r, 500)); const c = document.getElementById('chat');"
                       " return c.scrollHeight - c.scrollTop - c.clientHeight")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert one["tabs"] == ["workflow*", "activity", "changes", "deliverables"], one
    assert one["rows"] == [["1", []]] and not one["wide"], one
    assert [len(g["steps"]) for g in graphs] == [1, 1, 2] and all(g["first"] and g["fits"] and g["card"] for g in graphs), graphs
    assert [g["kept"] for g in graphs[:2]] == ["", "1"] and gone == [0, "", True], (graphs, gone)
    assert [r[0] for r in two["rows"]] == ["2", "1"], two
    assert two["rows"][0][1] == ["Add “gitleaks”"] and two["rows"][1][1] == ["As it was first proposed"], two
    assert not two["wide"], two
    assert shown == {"open": "true", "inView": True, "panel": width > 860}, shown
    assert left <= 2, left


# What the person sends from the box, and what comes of it, is followed into view: a short answer whole, a
# long one from its start, their message at the top of the view; once they scroll up, nothing moves.
def test_a_sent_message_and_its_answer_are_followed_into_view(pw, tmp_path):
    cid = start(pw)
    page = Page(tmp_path / "chrome", width=1280, height=860)

    def say(text: str, answer: str, gate: str = "") -> None:
        pw["standin"].queue.append([*([("wait", gate)] if gate else []), ("text", answer)])
        page.click("#input")
        page.type(text)
        # (Until the page knows the turn before is over, this button is Stop.)
        page.js("await until(() => document.getElementById('send').dataset.mode === 'send', 15000); return 1")
        page.click("#send")

    came = ("await until(() => document.querySelector('[data-part=np-messages]').innerText.includes(%r), 30000);"
            " await until(async () => !(await api('/api/agents/c/' + view.id)).speaking, 30000); await new Promise(r => setTimeout(r, 600));"
            " const c = document.getElementById('chat'), top = c.getBoundingClientRect().top, mine = [...document.querySelectorAll('[data-part=np-messages] > .np-msg[data-who=person]')].pop().getBoundingClientRect();"
            " return {left: Math.round(c.scrollHeight - c.scrollTop - c.clientHeight), mine: Math.round(mine.top - top), at: Math.round(c.scrollTop)}")
    try:
        media(page)
        open_at(page, pw, cid, 1)
        page.js("document.getElementById('chat').scrollTop = 0; return 1")
        say("A short one", "Short answer.")
        short = page.js(came % "Short answer.", timeout=60)
        say("A long one", f"Long answer.\n\n{LONG}{LONG}")
        long = page.js(came % "Long answer.", timeout=60)
        # Scrolled up while Haskap answers: what they read stays.
        say("Another", "Late answer.", gate="late")
        page.js("await until(() => [...document.querySelectorAll('.np-msg[data-who=person]')].some(m => /Another/.test(m.innerText)), 30000);"
                " document.getElementById('chat').scrollTop = 200; await new Promise(r => setTimeout(r, 200)); return 1")
        pw["standin"].gate("late").set()
        up = page.js(came % "Late answer.", timeout=60)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert short["left"] <= 2, short
    assert 0 <= long["mine"] <= 24 and long["left"] > 100, long
    assert up["at"] == 200, up


# A need of the job no catalog entry fits is said on the card, with the step that does it instead; an
# earlier version's card keeps saying what it said.
def test_a_need_nothing_fits_is_said_on_the_card(pw, tmp_path):
    from harness.haskap_agents import planner

    unmet = [{"need": "Tune the violin sample", "why": "no entry edits audio samples", "step": 1},
             {"need": "Print the box", "why": "no entry reaches a printer"}]
    pw["standin"].queue.append([("call", "propose_task", {**task(1), "no_entry_fits": unmet}),
                                ("text", "Here is a plan.")])
    cid = planner.start("Build me a playable Snake game in pygame.", planner_standin.CONNECTION)["id"]
    lines = ("return [...document.querySelectorAll('.plan-card[data-version=\"1\"] [data-part=plan-no-entry-fits]')]"
             ".map(p => p.textContent)")
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        open_at(page, pw, cid, 1)
        said = [("Nothing in the catalog fits “Tune the violin sample”: no entry edits audio samples"
                 "Step 1 does it instead."),
                "Nothing in the catalog fits “Print the box”: no entry reaches a printer"]
        assert page.js(lines) == said
        shot(page, "no-entry-fits.png")
        change(page, pw, cid, 2)
        page.js("await until(() => document.querySelector('#plan-card[data-version=\"2\"]'), 30000); return 1")
        ready(page, 2)
        assert page.js("return document.querySelectorAll('#plan-card [data-part=plan-no-entry-fits]').length") == 0
        page.click("#plan-card-v1 [data-part=plan-fold]")
        page.js("await until(() => document.querySelector('#plan-card-v1 [data-part=plan-no-entry-fits]'), 30000); return 1")
        assert page.js(lines) == said
    finally:
        page.close()
