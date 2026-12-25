# tests/ui/test_agents_working_ui.py
# Purpose: Checks how agents that work are drawn in the chat, in a real Chrome (page/new_planner.js
#   npWorkLine, npDraftBubble, npTimeline): Haskap and any other agent alike, one line each (mark, name, arcs,
#   what it does now, timer) that opens to its steps, its latest few under it while it works alone, and
#   once done one line on its message ("Worked for 34 s · 9 actions"). Several at once: a line each in
#   the order they began, never in another, from NP_WORK_FOLD on one line for all with those that wait
#   or failed in view, the helpers of one opened only with it, replies written at once each at one height,
#   and what the person reads and holds (its place, the focus, a press) kept while the others go on.
# Used by: pytest browser runs. The turns are recorded as the product records them (harness.haskap_agents.
#   activity, drafts) with no model behind them; nothing is contacted. HASKAP_TEST_SHOTS names a
#   directory for screenshots (its "agents-working" folder).

from __future__ import annotations

import pytest

from harness.haskap_agents import activity, drafts, groupchat
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_group_chat_ui import BOTH, _conv, _media, _open, chat  # noqa: F401
from tests.ui.test_model_picker import pytestmark, six  # noqa: F401

SHOTS = shots_folder("agents-working")
NAMES = {"haskap": "Haskap", "critic": "Critic", "red-team": "Red team", "reviewer": "Reviewer",
         "assumptions": "Assumption auditor", "novelty": "Novelty analyst"}
# What each does in these tests: (tool, arguments, what came back), the last one still running.
STEPS = [("read_page", {"url": "https://docs.python.org/3/library/io.html"}, "The page"),
         ("web_search", {"query": "stream a large CSV export"}, "6 results"),
         ("workspace_read", {"path": "src/export.py"}, "src/export.py: 120 lines"),
         ("workspace_search", {"text": "open("}, "4 matching lines"),
         ("workspace_read", {"path": "src/store.py"}, "src/store.py: 80 lines")]

LINES = """return [...document.querySelectorAll('[data-part=np-agent-working]')].map(l => {
  const b = l.querySelector('[data-part=np-work-line]'), said = b.querySelector('.np-line');
  return {who: l.dataset.agent, state: l.dataset.state, tag: b.tagName, open: b.getAttribute('aria-expanded'), kinds: [...b.children].map(k => (k.getAttribute('class') || k.tagName).split(' ')[0]),
    said: said.innerText.replace(/\\s+/g, ' ').trim(), timer: b.querySelector('[data-part=np-tl-timer]').innerText, x: Math.round(b.getBoundingClientRect().left), h: b.offsetHeight,
    name: Math.round(b.querySelector('b').getBoundingClientRect().left), recent: [...l.querySelectorAll('[data-part=np-work-recent] > li')].map(s => s.innerText.replace(/\\s+/g, ' ').trim()),
    rail: l.querySelectorAll('[data-part=np-rail] > li').length, helpers: l.querySelectorAll('[data-part=np-helper]').length}; })"""


# One agent at work in conversation cid: a turn as the product records it, with `done` steps finished and
# (unless running is False) one running.
class Work:
    def __init__(self, cid: str, who: str, done: int = 0, running: bool = True):
        self.cid, self.who = cid, who
        self.turn = activity.begin_turn(cid, None, who, NAMES[who])
        self.rec = activity.Recorder(cid, None, who, NAMES[who])
        self.now = None
        for k in range(done):
            self.step(k, end=True)
        if running:
            self.step(done)

    # Starts its k-th step (and ends it when end).
    def step(self, k: int, end: bool = False) -> None:
        self.finish()
        tool, args, came = STEPS[k % len(STEPS)]
        self.now = self.rec.start(tool, args)
        self.came = came
        if end:
            self.finish()

    def finish(self) -> None:
        if self.now is not None:
            self.rec.finish(self.now, self.came, False)
            self.now = None

    # Its turn is over, with the message it wrote.
    def end(self, text: str) -> None:
        self.finish()
        conv = _conv(self.cid)
        own = {} if self.who == "haskap" else {"guest": self.who, "name": NAMES[self.who]}
        conv.add("planner" if self.who == "haskap" else "guest", text, turn=self.turn["id"], **own)
        conv.save()
        activity.end_turn(self.cid, None, self.turn, "done")


# Ends every turn and draft a test left running, so the next starts with none.
@pytest.fixture(autouse=True)
def _nothing_left_running():
    yield
    with activity._MU:
        activity._TURNS.clear()
        activity._WAITING.clear()
    with drafts._MU:
        drafts._DRAFTS.clear()


# The page reads the conversation again and waits until js holds.
def _see(page, js: str) -> None:
    page.js("npRefresh(); await until(() => " + js + ", 15000); await new Promise(r => setTimeout(r, 250)); return 1", timeout=40)


# A picture of the chat's end, the plan's card put away.
def shot(page, name: str, scheme: str = "light") -> None:
    if not SHOTS.name:
        return
    _media(page, scheme)
    page.js("""const s = document.createElement('style'); s.id = 'no-plan'; s.textContent = '.plan-card{display:none!important}'; document.head.append(s);
        document.getElementById('chat').scrollTop = 1e6; await document.fonts.ready; await new Promise(r => setTimeout(r, 300)); return 1""")
    page.shot(SHOTS / f"{name}.png")
    page.js("document.getElementById('no-plan').remove(); return 1")
    _media(page, "light")


# Haskap, then the Critic, each working alone with the same five steps: the very same line in the same
# place, its latest three finished steps under it, pressed all of them, and the same one line on its
# message once done.
def test_haskap_and_any_other_agent_work_the_same(chat, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        cid = _open(page, chat)
        groupchat.invite(cid, "critic", available=BOTH)
        seen, opened, done = {}, {}, {}
        for who in ("haskap", "critic"):
            work = Work(cid, who, done=5)
            _see(page, f"document.querySelector('[data-part=np-agent-working][data-agent={who}] [data-part=np-work-recent]')")
            seen[who] = page.js(LINES)
            shot(page, f"one-working-{who}")
            if who == "critic":
                shot(page, "one-working-critic-dark", "dark")
            page.js("document.querySelector('[data-part=np-work-line]').click(); return 1")
            # (A redraw keeps it open, and the focus on it.)
            page.js("document.querySelector('[data-part=np-work-line]').focus(); return 1")
            work.step(1)
            _see(page, "/Searching the web/.test(document.querySelector('[data-part=np-work-line]').innerText)")
            opened[who] = [*page.js(LINES), page.js("return document.activeElement.dataset.part || ''")]
            shot(page, f"one-working-{who}-opened")
            page.js("document.querySelector('[data-part=np-work-line]').click(); return 1")
            work.end("It opens the file for every row. **Stream it** instead.")
            _see(page, "!document.querySelector('[data-part=np-agent-working]')")
            done[who] = page.js("""const h = [...document.querySelectorAll('[data-part=np-tl-head]')].pop(), m = h.closest('.np-msg');
                return {head: h.innerText.replace(/\\s+/g, ' ').replace(/for [^·]*/, 'for ').trim(), at: Math.round(h.getBoundingClientRect().left - m.querySelector('.md').getBoundingClientRect().left), open: h.getAttribute('aria-expanded'),
                  first: m.children[1] === h.parentNode, msg: Math.round(m.getBoundingClientRect().left)}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    (h,), (c,) = seen["haskap"], seen["critic"]
    same = ("state", "tag", "open", "kinds", "said", "x", "h", "name", "recent", "rail")
    assert {k: h[k] for k in same} == {k: c[k] for k in same}, (h, c)
    assert (h["who"], c["who"]) == ("haskap", "critic") and h["tag"] == "BUTTON" and h["open"] == "false", h
    assert h["said"].startswith("Reading") and len(h["recent"]) == 3, h
    assert [r.split()[0] for r in h["recent"]] == ["Read", "Searched", "Read"], h
    # Its name stands where the message's words will.
    assert abs(h["name"] - done["haskap"]["msg"]) <= 1, (h, done)
    for who in ("haskap", "critic"):
        assert opened[who][0]["open"] == "true" and opened[who][0]["rail"] == 5 and opened[who][1] == "np-work-line", opened[who]
        assert done[who]["head"] == "Worked for · 7 actions" and done[who]["open"] == "false" and done[who]["first"], done
    assert {**done["haskap"]} == {**done["critic"]}, done


# What the block at the end of the chat shows: {all: the one line for every agent ('' without), open, marks,
# who (each agent with a line, in order), h (its height), helpers, side (whether the page scrolls sideways)}.
BLOCK = """const u = document.querySelector('[data-part=np-work]'), a = u && u.querySelector('[data-part=np-work-all-line]');
return {all: a ? a.querySelector('.np-line').innerText.replace(/\\s+/g, ' ').trim() : '', open: a ? a.getAttribute('aria-expanded') : '', marks: a ? a.querySelectorAll('.np-work-marks > *').length : 0,
  who: u ? [...u.querySelectorAll('[data-part=np-agent-working]')].map(l => l.dataset.agent) : [], h: u ? u.offsetHeight : 0,
  recent: u ? u.querySelectorAll('[data-part=np-work-recent]').length : 0, helpers: u ? u.querySelectorAll('[data-part=np-helper]').length : 0,
  last: !!u && u.parentNode.lastElementChild === u, side: document.documentElement.scrollWidth > innerWidth + 1}"""
SIX = ("haskap", "critic", "red-team", "assumptions", "reviewer", "novelty")
HELPERS = [{"id": "h1", "name": "Database engineer", "question": "Does the cursor stay open for the whole export?", "state": "running",
            "t0": 0, "t1": None, "steps": [{"tool": "web_search", "kind": "search", "target": "sqlite cursor memory", "state": "running", "t0": 0}]},
           {"id": "h2", "name": "Support lead", "question": "What do people export most?", "state": "done", "t0": 0, "t1": 0,
            "steps": [{"tool": "read_page", "kind": "page", "target": "docs.python.org", "state": "done", "t0": 0, "t1": 0}],
            "finding": "Mostly the orders of one month.", "evidence": [], "limits": "", "sources": []}]


# A conversation with everyone of who in it but Haskap, and a few messages. Returns its id.
def _crowd(page, chat, who) -> str:  # noqa: F811
    cid = _open(page, chat)
    for g in who:
        if g != "haskap":
            groupchat.invite(cid, g, available=BOTH)
    conv = _conv(cid)
    conv.add("person", "@all what could go wrong with streaming the export?")
    conv.save()
    return cid


# Three at once: a line each in the order they began, without the steps under them; a step, a reply that
# ends or an agent that joins changes neither that order nor what the person reads; one opened
# shows its steps and helpers. Then the same chat once all are done.
def test_several_agents_work_as_a_line_each(chat, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        cid = _crowd(page, chat, ("critic", "reviewer", "assumptions"))
        works = {w: Work(cid, w, done=k) for k, w in ((3, "critic"), (1, "haskap"), (2, "reviewer"))}
        _see(page, "document.querySelectorAll('[data-part=np-agent-working]').length === 3")
        three = page.js(BLOCK)
        shot(page, "three-working")
        shot(page, "three-working-dark", "dark")
        # The Critic asks two helpers: its line says so; opened, a line each.
        ask = works["critic"]
        ask.finish()
        ask.now, ask.came = ask.rec.start("ask_helpers", {"helpers": HELPERS}), "Done"
        for h in HELPERS:
            h["t0"], h["t1"] = ask.now["t0"], ask.now["t0"] + 14 if h["state"] == "done" else None
        activity.show(helpers=HELPERS)
        _see(page, "/Asking 2 helpers/.test(document.querySelector('[data-part=np-work]').innerText)")
        closed = page.js(BLOCK)
        shot(page, "critic-with-helpers-closed")
        page.js("document.querySelector('[data-agent=critic] [data-part=np-work-line]').click(); return 1")
        opened = page.js(BLOCK)
        shot(page, "critic-with-helpers-opened")
        page.js("document.querySelector('[data-part=np-helper] button').click(); return 1")
        shot(page, "critic-with-one-helper-opened")
        page.js("document.querySelector('[data-part=np-helper] button').click(); document.querySelector('[data-agent=critic] [data-part=np-work-line]').click(); return 1")
        # The person reads something above; the others finish, answer and go on.
        conv = _conv(cid)
        for k in range(6):
            conv.add("person", f"Point {k}. " + "It has to keep the order of the rows and the header. " * 12)
        conv.save()
        _see(page, "/Point 5/.test(document.querySelector('[data-part=np-messages]').innerText)")
        look = """const m = [...document.querySelectorAll('[data-part=np-messages] > .np-msg')].find(x => /Point 2/.test(x.innerText)); return Math.round(m.getBoundingClientRect().top)"""
        before = page.js("[...document.querySelectorAll('[data-part=np-messages] > .np-msg')].find(x => /Point 2/.test(x.innerText)).scrollIntoView({block: 'start'}); await new Promise(r => setTimeout(r, 300)); " + look)
        works["reviewer"].end("One test reads the whole file. " * 20)
        works["reviewer"] = Work(cid, "assumptions")
        works["haskap"].step(1)
        _see(page, "document.querySelector('[data-part=np-agent-working][data-agent=assumptions]')")
        after, later = page.js(look), page.js(BLOCK)
        for w, text in (("haskap", "I will stream it row by row."), ("critic", "A slow disk still stalls it."), ("reviewer", "Nobody said how large it is.")):
            works[w].end(text)
        _see(page, "!document.querySelector('[data-part=np-work]')")
        end = page.js(look)
        shot(page, "all-done")
        assert not page.errors, page.errors
    finally:
        page.close()
    order = ["critic", "haskap", "reviewer"]
    assert (three["who"], three["all"], three["recent"], three["last"]) == (order, "", 0, True), three
    assert (closed["who"], closed["h"], closed["helpers"]) == (order, three["h"], 0), closed
    assert opened["who"] == order and opened["helpers"] == 2, opened
    assert later["who"] == ["critic", "haskap", "assumptions"], later
    assert before == after == end, (before, after, end)


# Six at once: one line for all with their marks; one that failed or waits for the person keeps its own; a
# press opens the rest, in order, and it stays open, with the focus, as they go on. Light, dark, phone, mirrored.
def test_many_agents_work_as_one_line(chat, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        cid = _crowd(page, chat, SIX)
        works = [Work(cid, w, done=k % 3) for k, w in enumerate(SIX)]
        _see(page, "document.querySelector('[data-part=np-work-all]')")
        calm = page.js(BLOCK)
        shot(page, "six-working-closed")
        shot(page, "six-working-closed-dark", "dark")
        works[2].finish()
        works[2].rec.finish(works[2].rec.start("read_page", {"url": "https://example.com/slow"}), "The page did not answer in time.", True)
        works[4].finish()
        works[4].now, works[4].came = works[4].rec.start("workspace_delete", {"path": "notes/old.md"}), "Deleted"
        activity.wait_for_yes("delete notes/old.md", cid)
        works[4].finish()
        _see(page, "document.querySelectorAll('[data-part=np-agent-working]').length === 2")
        needs = page.js(BLOCK)
        shot(page, "six-working-two-need-a-look")
        page.js("const b = document.querySelector('[data-part=np-work-all-line]'); b.focus(); b.click(); return 1")
        opened = page.js(BLOCK)
        shot(page, "six-working-opened")
        works[1].step(1)
        page.js("document.querySelector('[data-part=np-work-all-line]').focus(); return 1")
        _see(page, "/Searching the web/.test(document.querySelector('[data-agent=critic] [data-part=np-work-line]').innerText)")
        kept = [page.js(BLOCK), page.js("return document.activeElement.dataset.part || ''")]
        # A press is not lost to a redraw: nothing is drawn while the pointer is down.
        page.js("""const b = document.querySelector('[data-part=np-work-all-line]'); b.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}));
            b.dataset.mine = '1'; return 1""")
        works[1].step(2)
        held = page.js("""npRefresh(); await new Promise(r => setTimeout(r, 900)); const mine = document.querySelector('[data-part=np-work-all-line]').dataset.mine;
            dispatchEvent(new PointerEvent('pointerup')); await until(() => !document.querySelector('[data-part=np-work-all-line]').dataset.mine, 8000); return mine""")
        page.js("document.documentElement.dir = 'rtl'; return 1")
        rtl = page.js(BLOCK)
        shot(page, "six-working-opened-rtl")
        page.js("document.documentElement.dir = 'ltr'; return 1")
        page.size(390, 844)
        shot(page, "six-working-opened-390")
        phone = page.js(BLOCK)
        page.js("document.querySelector('[data-part=np-work-all-line]').click(); return 1")
        shot(page, "six-working-closed-390")
        assert not page.errors, page.errors
        for w in works:
            w.end("Done.")
    finally:
        page.close()
    assert calm["all"] == "6 agents working" and calm["who"] == [] and calm["marks"] and calm["open"] == "false", calm
    assert needs["who"] == ["red-team", "reviewer"] and needs["all"] == "6 agents working", needs
    assert opened["who"] == list(SIX) and opened["open"] == "true" and opened["recent"] == 0, opened
    assert kept[0]["who"] == list(SIX) and kept[0]["h"] == opened["h"] and kept[1] == "np-work-all-line", kept
    assert held == "1", held
    assert not any(x["side"] for x in (calm, rtl, phone)), (rtl, phone)


# Two write at once: each at one height with its latest lines, so nothing below moves as they grow, and the finished
# message in full takes its draft's place.
def test_replies_written_at_once_keep_their_height(chat, tmp_path):  # noqa: F811
    look = """return [...document.querySelectorAll('[data-part=np-draft]')].map(d => { const m = d.querySelector('.md'); return {who: d.dataset.agent, h: m.offsetHeight, top: Math.round(d.getBoundingClientRect().top),
      steady: m.classList.contains('np-draft-steady'), over: m.hasAttribute('data-over'), end: Math.abs(m.scrollHeight - m.clientHeight - m.scrollTop) < 2, last: m.innerText.trim().split(/\\s+/).pop()}; })"""
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        cid = _crowd(page, chat, SIX[:3])
        works = {w: Work(cid, w, done=2, running=False) for w in SIX[:2]}
        works["red-team"] = Work(cid, "red-team")
        pens = {w: drafts.Writer(cid, w) for w in SIX[:2]}
        said = {w: " ".join(f"The {n}th row is read, written and dropped, so the memory stays small." for n in range(40)) for w in pens}
        pens["haskap"]("It reads one row at a time.")
        _see(page, "document.querySelector('[data-part=np-draft]')")
        alone = page.js(look)
        for n in (200, 1200):
            for w, pen in pens.items():
                pen(said[w][:n].rsplit(" ", 1)[0])
            _see(page, "document.querySelectorAll('[data-part=np-draft] .np-draft-steady').length === 2")
            page.js("await until(() => [...document.querySelectorAll('[data-part=np-draft] .md')].every(m => m.innerText.length > " + str(n - 40) + "), 15000); return 1", timeout=20)
            if n == 200:
                first = page.js("await new Promise(r => setTimeout(r, 300)); " + look)
        two = page.js("await new Promise(r => setTimeout(r, 300)); " + look)
        shot(page, "two-writing")
        shot(page, "two-writing-dark", "dark")
        place = page.js("return [...document.querySelector('[data-part=np-messages]').children].indexOf(document.querySelector('[data-part=np-draft][data-agent=haskap]'))")
        pens["haskap"].close()
        works["haskap"].end(said["haskap"])
        _see(page, "document.querySelectorAll('[data-part=np-draft]').length === 1")
        done = page.js("const m = [...document.querySelectorAll('[data-part=np-messages] > .np-msg[data-who=planner]')].pop(); return {at: [...m.parentNode.children].indexOf(m), full: /39th row/.test(m.innerText)}")
        assert not page.errors, page.errors
        pens["critic"].close()
        for w in ("critic", "red-team"):
            works[w].end("Done.")
    finally:
        page.close()
    assert len(alone) == 1 and not alone[0]["steady"], alone
    assert [d["who"] for d in two] == ["haskap", "critic"] and all(d["steady"] and d["over"] and d["end"] for d in two), two
    assert [d["h"] for d in first] == [d["h"] for d in two] and max(d["h"] for d in two) < 160, (first, two)
    assert two[1]["top"] - two[0]["top"] == first[1]["top"] - first[0]["top"], (first, two)
    assert done == {"at": place, "full": True}, (done, place)
