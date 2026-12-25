# tests/ui/test_subcycle_ui.py
# Purpose: Checks in a real Chrome what a person sees when a step's model does not do the step
#   (harness.host.subcycle): one plain line in the chat and on the step that says which model did not,
#   why, and which one does it; the question once no other model is left, in the question panel every
#   question uses, each thing said on its own line, with its choices; "Do it another way" taking the
#   person's note and the step going on with it; the notifications holding that question; a chat's quiet
#   line when an agent's model declines to answer (harness.haskap_agents.declined); and the project's
#   memory listing the models that did not do a step, with Delete. Light and dark, at desktop and phone
#   width, and in Arabic.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for screenshots.
#
# The runs are real host runs around stand-in entries (tests/ui/test_go_back_server.Page), each in a
# thread of this process, as they wait for an answer; no model is called.

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from harness.cli import main
from harness.entries import ask_person
from harness.haskap_agents import hosting, spread
from harness.host import workflow as hw
from harness.runtime import confine
from harness.ui import host_runs
from tests.host import host_world
from tests.host.host_world import act
from tests.host.test_host_jail import _bwrap_works
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page
from tests.ui.test_go_back_server import Page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(not _bwrap_works(), reason="no sandbox for the host run"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("refusals")
GPT, KIMI = "chatgpt/gpt-6.1-sol", "kimi-code/kimi-k3"
OPUS = "claude-code/claude-opus-5"
DONE = {"notes": ("document", "notes.md", "Done: the work, with its findings written up in full.")}
MOVED = "Claude Haiku 5.5 would not use Strix for this step, so GPT-6.1 Sol took it over."

PANEL = """const p = document.getElementById('np-survey'), b = p.querySelector('.np-survey-head b'), r = p.getBoundingClientRect();
  return {tag: p.querySelector('[data-part=np-ask-tag]').innerText, who: p.querySelector('[data-part=np-ask-who]').innerText, q: b.innerText, more: p.querySelector('[data-part=np-survey-more]').innerText,
    all: p.innerText, over: p.scrollWidth - p.clientWidth, inside: r.left >= 0 && r.right <= innerWidth + 1,
    wide: document.documentElement.scrollWidth - innerWidth}"""

MODELS = """return Object.fromEntries([...document.querySelectorAll('[data-part=run-step]')].map(s => [s.dataset.node,
    s.querySelector('[data-part=run-step-model]').innerText]))"""


# A process that is one of this one's threads, running ``argv``'s host command.
class _Thread:

    def __init__(self, argv) -> None:
        self.pid, self.returncode = 4242, None
        self.t = threading.Thread(target=self._go, args=(argv[argv.index("harness.cli") + 1:],), daemon=True)
        self.t.start()

    def _go(self, args) -> None:
        self.returncode = main(args)

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.t.join(timeout)
        return self.returncode


# A window whose runs go on in threads, with two stand-in entries that run on every connection.
class Moving(Page):

    def __init__(self, tmp_path, monkeypatch, state) -> None:
        super().__init__(tmp_path, monkeypatch, state=state)
        conns = {k: "proxy" for k in ("api_key", "claude_sub", "chatgpt_sub", "kimi_sub")}
        for eid in ("strix", "docling"):
            m = SimpleNamespace(
                id=eid, name=eid.title(), kind="own-client", summary="works", usage=(), graph=None, pack=None, agents=(),
                install=None, upstream=SimpleNamespace(repo="https://github.com/x/y", licence="MIT", tag="v1",
                                                       commit="0" * 40),
                entry_points=[host_world._point("solve", ("notes", "document", False, "notes.md"))],
                models=SimpleNamespace(protocol="openai-chat", connections=dict(conns)))
            monkeypatch.setitem(host_world.CATALOG, eid, SimpleNamespace(id=eid, manifest=m))
        monkeypatch.setattr(host_runs, "_drives", lambda pid, rid: True)
        monkeypatch.setattr(hosting, "connected_refs", lambda *a, **k: [GPT, KIMI])
        monkeypatch.setattr(hosting, "limit_now", lambda ref: None)
        monkeypatch.setattr(spread, "roster", lambda *a, **k: [])

    def spawn(self, argv, *, stdout=None, **_kw) -> _Thread:
        self.argv.append(list(argv))
        return _Thread(argv)


# Returns: A plan: Strix looks for security problems, then Docling reads the documents.
def _plan() -> dict:
    return {"format": hw.FORMAT, "name": "Check the project", "start": "scan", "nodes": [
        {"id": "scan", "type": "entry", "entry": "strix", "entry_point": "solve", "workspace": "shared",
         "task": "Look for security problems in the sign-in code.", "label": "Look for security problems"},
        {"id": "docs", "type": "entry", "entry": "docling", "entry_point": "solve", "workspace": "shared",
         "task": "Read the scanned contracts and write them up.", "label": "Read the contracts"}],
        "edges": [{"from": "scan", "to": "docs"}, {"from": "docs", "to": "end"}]}


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => setTimeout(r, 350)); return 1")
        page.shot(SHOTS / f"{name}.png")


# Light and dark, desktop and phone: nothing scrolls sideways; a screenshot of each.
def _looks(page, name: str, bring: str = "") -> None:
    for theme in ("light", "dark"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
        for width, height, size in ((1280, 900, "desktop"), (390, 844, "phone")):
            page.size(width, height)
            page.js("await new Promise(r => setTimeout(r, 250)); " + bring + "; return 1")
            assert page.js("return document.documentElement.scrollWidth - innerWidth") <= 1, (name, theme, size)
            _shot(page, f"{name}-{theme}-{size}")
    page.size(1280, 900)
    page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")


# A conversation with Haskap. Returns: its id.
def _chat(page, request: str) -> str:
    from tests.support import planner_standin

    return page.js(f"""const r = await post('/api/agents/planner', {{request: '{request}', connection: '{planner_standin.CONNECTION}'}});
        await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id""", timeout=60)


# A step that goes to another model says so once in the chat and on the step; one no model does asks
# there, and goes on with the person's note; the project's memory then lists the models.
def test_a_step_moves_and_the_next_one_asks(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import planner
    from harness.ui import notifications_routes
    from tests.support import planner_standin

    planner_standin.install(monkeypatch, reply="The plan is ready: Strix, then Docling.")
    page = _page(journey, tmp_path)
    w = Moving(tmp_path / "w", monkeypatch, journey["state"])
    seen: list[str] = []

    # Haiku will not use Strix; no model reads the contracts until it is told how.
    def strix(_n):
        if "haiku" in w.calls[-1]["model"]:
            return act(cannot={"reason": "project", "why": "Strix is not a tool I will run.", "done": "", "left": ""})
        return act(outputs=DONE)

    def docling(_n):
        seen.append(w.calls[-1]["task"])
        if len(seen) > 3:
            return act(outputs=DONE)
        return act(cannot={"reason": "work", "why": "The scans hold no text I can read.", "done": "", "left": "all of it"})
    w.script = {"strix": strix, "docling": docling}
    try:
        cid = _chat(page, "Check my project")
        w.begin(wf=_plan(), cid=cid)
        folder = w.runs / "host-one"
        planner.record_run(cid, {"run_id": "host-one", "folder": str(folder), "task_version": 1, "at": time.time()})
        page.js(f"location.hash = '#planner/{cid}/workflow';"
                " await until(() => document.getElementById('np-survey'), 60000);"
                " await until(() => document.querySelector('[data-part=run-step-moved]'), 20000);"
                " await new Promise(r => setTimeout(r, 500)); return 1", timeout=90)

        # The chat's line and the step's.
        notes = page.js("return [...document.querySelectorAll('[data-part=run-note]')].map(n => n.innerText)")
        assert sum("Strix: " + MOVED in n for n in notes) == 1, notes
        # A turn that did not do the step is not said to have finished it.
        assert sum("finished" in n for n in notes) == 1 and sum("Docling: " in n for n in notes) == 3, notes
        steps = page.js("""return Object.fromEntries([...document.querySelectorAll('[data-part=run-step]')].map(s =>
            [s.dataset.node, [s.dataset.state, (s.querySelector('[data-part=run-step-moved]') || {}).innerText || '']]))""")
        assert steps["scan"] == ["completed", MOVED] and steps["docs"][0] == "waiting" and steps["docs"][1], steps

        # Each step's row names the model it is on now, not the one it started with, and so do the graph's
        # details of the step.
        models = page.js(MODELS)
        assert models == {"scan": "Strix · gpt-6.1-sol", "docs": "Docling · kimi-k3"}, models
        code, g = host_runs.run_graph(journey["state"], "host-one")
        on = {d["node"]: d["model"]["ref"] for d in (n.get("details") for n in g["nodes"]) if d}
        assert code == 200 and on["scan"] == GPT and on["docs"] == KIMI, on

        # The card that asks: who, each thing said on its own line, and what the person can do.
        got = page.js(PANEL)
        lines = got["more"].split("\n")
        assert got["tag"] == "Haskap asks" and got["who"].replace("\n", " ") == "Haskap asks step 2 “Read the contracts”", got
        assert got["q"].startswith("Step “Read the contracts” is not done."), got
        assert len(lines) == 4 and all(any(m in x for x in lines) for m in ("Claude Haiku 5.5", "GPT-6.1 Sol", "Kimi K3")), got
        assert "Do it another way" in got["all"] and "Stop the run" in got["all"] and got["over"] <= 1, got
        # Nobody there: the notifications hold the same question.
        assert notifications_routes._runs(journey["state"])["host-one"]["question"].startswith(got["q"])
        _looks(page, "asks")
        page.size(390, 844)
        page.js("document.querySelector('[data-part=run-show-asked], [data-part=run-status] button.primary, [data-part=run-status] button').click();"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        for theme in ("light", "dark"):
            page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
            got = page.js(PANEL)
            assert got["inside"] and got["over"] <= 1 and got["wide"] <= 1, got
            _shot(page, f"asks-chat-{theme}-phone")
        page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")
        page.size(1280, 900)
        page.js(f"location.hash = '#planner/{cid}/workflow'; if (!document.querySelector('[data-part=run-step-moved]')) document.querySelector('[data-part=ws-open]').click();"
                " await until(() => document.querySelector('[data-part=run-step-moved]'), 20000); return 1")
        page.js("document.querySelector('[data-part=run-step-moved]').scrollIntoView({block: 'center'}); return 1")
        for theme in ("light", "dark"):
            page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
            _shot(page, "step-moved" + ("-dark" if theme == "dark" else ""))
        page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")

        # In Arabic nothing runs over either.
        page.js("document.documentElement.setAttribute('dir', 'rtl'); return 1")
        page.size(390, 844)
        assert page.js(PANEL)["wide"] <= 1
        page.js("document.documentElement.removeAttribute('dir'); return 1")
        page.size(1280, 900)

        # The run's status in one line (a call's card has it) names the same one.
        line = page.js("""const v = await api('/api/entry-runs/host-one'), line = document.createElement('div');
            erStatus(line, v, {steps: {}, all: []}, document.createElement('span'), () => {}); return line.innerText || line.textContent;""")
        assert "Docling on kimi-k3" in line, line

        # Another way: the note goes to the step with the task, and it is done.
        page.js("""const c = [...document.querySelectorAll('#np-survey button')].find(b => b.innerText.includes('Do it another way'));
            const q = document.querySelector('.np-survey-head b').innerText; c.click();
            await until(() => { const b = document.querySelector('.np-survey-head b'); return b && b.innerText !== q; }, 20000); return 1""", timeout=40)
        assert page.js("return document.querySelector('#np-survey [data-part=np-survey-other]').placeholder") == "Your answer"
        _shot(page, "asks-how")
        page.js("""const f = document.querySelector('#np-survey [data-part=np-survey-other]'); f.value = 'Use the text files beside them.';
            f.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
            await until(() => !document.getElementById('np-survey'), 30000);
            await until(() => document.querySelector('[data-part=run-step][data-node=docs]').dataset.state === 'completed', 40000); return 1""", timeout=80)
        assert len(set(seen[:3])) == 1 and "Use the text files beside them." in seen[3] and seen[3].startswith(seen[0]), seen
        assert not ask_person.pending(folder)
        # Done the person's way, it is on its own model again; the moved one stays on the one that did it.
        assert page.js(MODELS) == {"scan": "Strix · gpt-6.1-sol", "docs": "Docling · claude-haiku-5-5"}
        _looks(page, "chat-line", "(document.querySelector('[data-part=run-note]') || document.body).scrollIntoView({block: 'center'})")
        page.size(390, 844)
        page.js("const x = document.querySelector('[data-part=ws-close]') || [...document.querySelectorAll('[data-part=ws-side] button')].find(b => /close/i.test(b.getAttribute('aria-label') || ''));"
                " x.click(); await new Promise(r => setTimeout(r, 500));"
                " document.querySelector('[data-part=run-note]').scrollIntoView({block: 'start'}); return 1")
        for theme in ("light", "dark"):
            page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
            assert page.js("return document.documentElement.scrollWidth - innerWidth") <= 1
            _shot(page, f"chat-line-chat-{theme}-phone")
        assert not page.errors, page.errors
    finally:
        page.close()


# Settings, Memory, a project: the models that did not do a step there, each deleted by itself.
def test_the_projects_memory_lists_and_deletes_them(journey, tmp_path, monkeypatch):
    from harness.host import refusals
    from tests.ui.test_memory_ui import _setup

    path, *_ = _setup(journey, tmp_path, monkeypatch)
    monkeypatch.setattr(refusals, "_known_path", lambda: tmp_path / "refusals.jsonl")
    for entry, kind in (("strix", "safety"), ("docling", "project")):
        refusals.remember({"entry": entry, "from_model": host_world.MODEL, "kind": kind}, path)
    page = _page(journey, tmp_path)
    try:
        page.js(f"""location.hash = '#settings/memory'; const row = () => document.querySelector('[data-part=memory-project][data-project="{path}"]');
            await until(row, 20000); (row().querySelector('button') || row()).click();
            await until(() => document.querySelectorAll('[data-part=memory-refused-item]').length === 2, 15000); return 1""", timeout=50)
        assert "would not use Docling" in page.js("return document.querySelector('[data-part=memory-refused]').innerText")
        _looks(page, "memory", "document.querySelector('[data-part=memory-refused]').scrollIntoView({block: 'center'})")
        page.js("""document.querySelector('[data-part=memory-refused-delete]').click();
            await until(() => document.querySelectorAll('[data-part=memory-refused-item]').length === 1, 15000); return 1""")
        assert len(refusals.of_project(path)) == 1 and not page.errors, page.errors
    finally:
        page.close()


# Haskap's model declines: another family's answers, the chat says so in one quiet line, and the
# conversation stays on the model the person has it on.
def test_a_chat_says_that_another_model_answered(journey, tmp_path, monkeypatch):
    from tests.support import planner_standin

    standin = planner_standin.install(monkeypatch)
    monkeypatch.setattr(hosting, "connected_refs", lambda *a, **k: [planner_standin.CONNECTION, GPT])
    monkeypatch.setattr(hosting, "limit_now", lambda ref: None)
    standin.queue += [[("text", "I can't help with that.")],
                      [("text", "Your sign-in form takes any password after five tries. I can plan a fix with a test.")]]
    page = _page(journey, tmp_path)
    try:
        cid = _chat(page, "Is my sign-in form safe?")
        page.js(f"location.hash = '#planner/{cid}'; await until(() => document.body.innerText.includes('takes any password'), 30000); return 1", timeout=50)
        said = page.js("return document.querySelector('main, body').innerText")
        assert said.count("Claude Haiku 5.5 declined this under its safety rules, so GPT-6.1 Sol answered.") == 1, said
        assert "I can't help with that." not in said and standin.texts[0] == standin.texts[1]
        _looks(page, "chat-declined")
        assert page.js(f"return (await api('/api/agents/c/{cid}')).connection") == planner_standin.CONNECTION
        assert not page.errors, page.errors
    finally:
        page.close()
