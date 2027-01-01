# tests/ui/test_activity_timeline_ui.py
# Purpose: Checks what Haskap did, shown in its message as a Timeline, in a real Chrome at 1280
#   and 390, light and dark (page/new_planner.js npTimeline, page/workspace_panel.js): while the
#   turn works, one line of what it does now with its timer and its latest three steps; pressed, each
#   step in present-tense words while it runs and past tense once done, like steps in a row as one
#   ("Read 3 files") with their names in view, a running command's live tail and an edit's diff, and
#   the Workspace button saying "working"; when the turn ends one line on its message ("Worked for 9 s ·
#   10 actions · 1 refused · 1 failed", its mark never the check once a step failed) with the failure and
#   the refusal open under it and the changed
#   files as chips that open the Workspace panel's Changes tab; the panel's Activity, Files (by
#   folder, marked New or Changed), Changes, and Activity's Commands (the refusal included).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's (tests/support/planner_standin.py), calling Haskap's
# real tools; nothing reaches a provider. HASKAP_TEST_SHOTS names a directory for screenshots (its
# "timeline" folder).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401 - the fixture
from tests.support import planner_standin, signin
from tests.support.browser import Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("timeline")
SIZES = ((1280, 860), (390, 844))


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


def _media(page, scheme: str) -> None:
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme",
                                                       "value": scheme}])


# The stand-in installation with Haskap's model chosen; the risky-command check refuses any
# "pip install" (so a refusal is certain here). Returns: the world with "standin".
@pytest.fixture
def tw(world, monkeypatch):  # noqa: F811
    from harness.runtime import agent_profiles as ap
    from harness.runtime import download_scope
    from harness.ui import server
    from tests.support import team_world

    monkeypatch.setattr(server.UIState, "github_status", lambda self: {
        "connected": True, "login": "octo", "source": "token", "can_disconnect": True})
    monkeypatch.setattr(server.UIState, "target_chosen", lambda self: True)
    team_world.routes(monkeypatch, connected=("claude-code",))
    ap.save("spec", {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}, [])
    real = download_scope.check_command

    def check(command, *a, **k):
        if "pip install" in command:
            return SimpleNamespace(allowed=False, reason="it installs packages from the internet, "
                                   "and commands in the workspace have no network")
        return real(command, *a, **k)

    monkeypatch.setattr(download_scope, "check_command", check)
    return {**world, "standin": planner_standin.install(monkeypatch)}


TURN = [
    ("call", "workspace_write", {"path": "notes/findings.md", "about": "what I found",
                                 "text": "# Findings\nTide drops frames on the laptop.\n"}),
    ("call", "workspace_write", {"path": "frames/laptop.csv", "text": "frame,ms\n1,33.3\n"}),
    ("call", "workspace_write", {"path": "frames/desktop.csv", "text": "frame,ms\n1,16.7\n"}),
    ("call", "workspace_read", {"path": "frames/laptop.csv"}),
    ("call", "workspace_read", {"path": "frames/desktop.csv"}),
    ("call", "workspace_read", {"path": "notes/findings.md"}),
    ("call", "workspace_edit", {"path": "notes/findings.md",
                                "find": "Tide drops frames on the laptop.",
                                "replace": "Energy Saver caps the laptop at 30 fps."}),
    ("call", "workspace_run", {"command": "for i in 1 2 3 4 5 6 7 8 9 10 11 12; do "
                                          "echo frame $i 33.3 ms; sleep 0.5; done"}),
    ("call", "workspace_run", {"command": "echo 'No module named matplotlib' >&2; exit 1"}),
    ("call", "workspace_run", {"command": "pip install matplotlib"}),
    ("wait", "end"),
    ("text", ("Chrome’s Energy Saver caps the laptop at 30 fps; the numbers are in "
             "notes/findings.md.")),
]

LIVE = """const tl = document.querySelector('[data-part=np-agent-working][data-agent=haskap]');
  if (!tl) return null;
  const run = tl.querySelector('[data-part=np-step][data-state=running]');
  return {head: tl.querySelector('[data-part=np-work-line]').innerText.replace(/\\s+/g, ' ').trim(),
          timer: (tl.querySelector('[data-part=np-work-line] [data-part=np-tl-timer]') || {}).innerText,
          recent: [...tl.querySelectorAll('[data-part=np-work-recent] > li')].map(s => s.querySelector('.np-step-line').innerText.replace(/\\s+/g, ' ').trim()),
          group: [...tl.querySelectorAll('[data-part=np-step-group]')].map(g => g.innerText.replace(/\\s+/g, ' ').trim()),
          run: run ? run.querySelector('.np-step-line').innerText.replace(/\\s+/g, ' ').trim() : '',
          tail: run && run.querySelector('[data-part=np-term-body]') ? run.querySelector('[data-part=np-term-body]').innerText : '',
          exit: run && run.querySelector('[data-part=np-exit]') ? run.querySelector('[data-part=np-exit]').innerText : '',
          diff: [...tl.querySelectorAll('[data-part=np-tl-diff] .er-diff-lines > div')].map(r => r.dataset.kind + ':' + r.querySelector('.t').innerText),
          steps: [...tl.querySelectorAll('[data-part=np-rail] > [data-part=np-step]')].map(s => s.dataset.state + ':' + s.querySelector('.np-step-line').innerText.replace(/\\s+/g, ' ').trim()),
          button: document.querySelector('[data-part=ws-open]').innerText.replace(/\\s+/g, ' ').trim(),
          working: !!document.querySelector('[data-part=ws-open] [data-part=ws-working]'),
          oldLine: !!document.querySelector('[data-part=np-working]'),
          notes: document.querySelectorAll('[data-part=ws-note]').length,
          chev: [...tl.querySelectorAll('.np-step-line[aria-expanded] > .ui-chev')].length,
          marks: [...tl.querySelectorAll('[data-part=np-step]:not([data-state=running]) > .np-mk .st-ic')].map(i => i.dataset.st),
          sw: document.documentElement.scrollWidth, iw: innerWidth}"""
DONE = """const tl = document.querySelector('[data-part=np-timeline][data-state=done]');
  if (!tl) return null;
  const msg = tl.closest('.np-msg');
  return {head: tl.querySelector('[data-part=np-tl-head]').innerText.replace(/\\s+/g, ' ').trim(),
          expanded: tl.querySelector('[data-part=np-tl-head]').getAttribute('aria-expanded'),
          mark: tl.querySelector('[data-part=np-tl-head] > .st-ic').dataset.st,
          chev: !!tl.querySelector('[data-part=np-tl-head] > .ui-chev'),
          attn: [...tl.querySelectorAll('[data-part=np-tl-attention] > [data-part=np-step]')].map(s => s.dataset.state + ':' + s.innerText.replace(/\\s+/g, ' ').trim()),
          chips: [...tl.querySelectorAll('[data-part=np-tl-file]')].map(c => c.dataset.tone + ':' + c.innerText),
          rail: !!tl.querySelector('[data-part=np-rail]'),
          who: msg.dataset.who, reply: msg.innerText.includes('Energy Saver caps the laptop at 30 fps; the numbers'),
          button: document.querySelector('[data-part=ws-open]').innerText.replace(/\\s+/g, ' ').trim(),
          sw: document.documentElement.scrollWidth, iw: innerWidth}"""
PANEL = """const s = document.querySelector('[data-part=ws-side]');
  if (!s) return null;
  return {tabs: [...s.querySelectorAll('[data-part=ws-tab]')].map(t => t.innerText + (t.getAttribute('aria-selected') === 'true' ? '*' : '')),
          box: s.getBoundingClientRect().toJSON(), iw: innerWidth, sw: document.documentElement.scrollWidth}"""


# Haskap works: one line of what it does now with its timer and its latest few steps; pressed, every
# step (present-tense words, the reads grouped with their names, the edit's diff, the command's tail);
# then one line on its message when the turn ends, keeping the failure, the refusal and the changed
# files in view; the Workspace panel's four tabs; at both widths, light
# and dark.
def test_the_timeline_is_live_then_folds_and_the_workspace_panel_has_its_tabs(tw, tmp_path):
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        signin.open_signed_in(page, tw, "/")
        page.js("await until(() => document.getElementById('attach'), 30000); return 1")
        tw["standin"].queue.append(TURN)
        cid = page.js(f"""const r = await post('/api/agents/planner', {{request: 'Why does Tide stutter on my laptop?',
              connection: '{planner_standin.CONNECTION}', request_id: 'rq-' + Date.now()}});
            if (!r.id) throw new Error(JSON.stringify(r)); return r.id""", timeout=60)
        page.js(f"location.hash = '#planner/{cid}'; return 1")
        # While the command runs: one line of what it does now, and its latest three steps under it.
        live = page.js("await until(() => /Running for i in/.test((document.querySelector('[data-part=np-agent-working]') || {}).innerText || ''), 60000);" + LIVE, timeout=90)
        assert live["head"].startswith("Haskap Running for i in 1 2 3"), live
        assert [" ".join(s.split()[:2]) for s in live["recent"]] == ["Wrote frames/desktop.csv", "Read 3", "Edited notes/findings.md"], live
        assert not live["tail"] and not live["diff"], live
        _shot(page, "live-line-1280-light.png")
        # Pressed: every step, the command's tail live.
        live = page.js("document.querySelector('[data-part=np-work-line]').click();"
                       " await until(() => { const t = document.querySelector('[data-part=np-agent-working] [data-part=np-step][data-state=running] [data-part=np-term-body]');"
                       " return t && /frame 3 /.test(t.innerText); }, 60000);" + LIVE, timeout=90)
        assert live["head"].startswith("Haskap Running for i in 1 2 3") and not live["recent"], live
        assert live["timer"] and ":" in live["timer"], live
        assert live["run"].startswith("Running for i in 1 2 3"), live
        assert "frame 1 33.3 ms" in live["tail"] and live["exit"] == "running", live
        assert live["group"] == ["Read 3 files laptop.csv, desktop.csv, findings.md"], live
        # The edit's diff, without a click.
        assert "del:Tide drops frames on the laptop." in live["diff"], live
        assert "add:Energy Saver caps the laptop at 30 fps." in live["diff"], live
        # Past tense once done; the marks are page/status.js's.
        assert live["steps"][0].startswith("done:Wrote notes/findings.md"), live
        assert any(s.startswith("done:Edited notes/findings.md +1 −1") for s in live["steps"]), live
        assert set(live["marks"]) == {"completed"} and live["chev"] >= 2, live
        assert live["working"] and live["button"].startswith("Workspace working"), live
        assert not live["oldLine"] and live["notes"] == 0, live
        for scheme in ("light", "dark"):
            _media(page, scheme)
            for w, h in SIZES:
                page.size(w, h)
                got = page.js(LIVE)
                assert got and got["sw"] <= got["iw"] + 1, (w, scheme, got)
                _shot(page, f"live-{w}-{scheme}.png")
        _media(page, "light")
        page.size(1280, 860)
        # The failure and the refusal, still while it works.
        page.js("await until(() => document.querySelectorAll('[data-part=np-agent-working] [data-part=np-step][data-state=refused]').length === 1, 60000); return 1",
                timeout=90)
        live = page.js(LIVE)
        assert any(s.startswith("failed:Failed: echo") for s in live["steps"]), live
        assert any(s.startswith("refused:Refused: pip install matplotlib") for s in live["steps"]), live
        assert "blocked" in live["marks"] and "failed" in live["marks"], live
        assert "1 refused" in live["head"] and "1 failed" in live["head"], live
        page.js("document.querySelector('[data-part=np-work-line]').click(); return 1")
        tw["standin"].gate("end").set()
        # The turn ends: one line, the failure and refusal open under it, the changed files as chips.
        # (The turn's timeline is done a moment before Haskap is: its record is kept in between.)
        done = page.js("await until(() => document.querySelector('[data-part=np-timeline][data-state=done]'), 30000);"
                       "await until(() => !document.querySelector('[data-part=ws-working]'), 5000);" + DONE)
        assert done["head"].startswith("Worked for "), done
        assert done["head"].endswith("· 10 actions · 1 refused · 1 failed"), done
        # A step failed though the turn went on to its end: a warning, not the check.
        assert done["mark"] == "warning", done
        assert done["expanded"] == "false" and done["chev"] and not done["rail"], done
        assert [a.split(":")[0] for a in done["attn"]] == ["failed", "refused"], done
        assert "It ended with exit code 1." in done["attn"][0], done
        assert "The command was not run: it installs packages" in done["attn"][1], done
        assert "No module named matplotlib" in done["attn"][0], done
        assert done["chips"] == ["new:notes/findings.md · new", "new:frames/laptop.csv · new",
                                 "new:frames/desktop.csv · new",
                                 "changed:notes/findings.md · +1 −1"], done
        # Two files whose names are secrets are called the same here, and each has its chip; one written twice has one.
        names = page.js("""const f = (id, path) => ({id, kind: 'write', tool: 'workspace_write', state: 'done', target: path, t0: 1, t1: 2,
                files: [{path, change: 'new'}]}), hid = 'x/[redacted github_token].md';
            const tl = npTimeline('c', {id: 't', state: 'done', who: 'haskap', t0: 1, t1: 3,
                actions: [f('a1', hid), f('a2', hid), f('a3', 'b.md'), f('a4', 'b.md')]}, {});
            return [...tl.querySelectorAll('[data-part=np-tl-file]')].map(c => c.textContent)""")
        assert names == ["x/[redacted github_token].md · new"] * 2 + ["b.md · new"], names
        assert done["who"] == "planner" and done["reply"], done
        assert done["button"] == "Workspace 3 files", done
        for scheme in ("light", "dark"):
            _media(page, scheme)
            for w, h in SIZES:
                page.size(w, h)
                got = page.js(DONE)
                assert got["sw"] <= got["iw"] + 1, (w, scheme, got)
                _shot(page, f"folded-{w}-{scheme}.png")
        _media(page, "light")
        page.size(1280, 860)
        # Unfolded: every step, in past-tense words.
        steps = page.js("""document.querySelector('[data-part=np-timeline] [data-part=np-tl-head]').click();
            const r = await until(() => document.querySelector('[data-part=np-timeline] [data-part=np-rail]:not([data-part=np-tl-attention])'), 5000);
            return [...r.children].map(s => s.querySelector('.np-step-line').innerText.replace(/\\s+/g, ' ').trim())""")
        assert steps[0].startswith("Wrote notes/findings.md") and steps[3].startswith("Read 3 files"), steps
        assert steps[5].startswith("Ran for i in 1 2 3") and "exit 0" in steps[5], steps
        _shot(page, "unfolded-1280-light.png")
        # A chip opens the Workspace panel on Changes, that change marked.
        page.js("""document.querySelector('[data-part=np-timeline] [data-part=np-tl-head]').click();
            await until(() => document.querySelector('[data-part=np-tl-file][data-tone=changed]'), 5000);
            document.querySelector('[data-part=np-tl-file][data-tone=changed]').click();
            await until(() => document.querySelector('[data-part=ws-change][data-picked=true]'), 10000); return 1""")
        p = page.js(PANEL)
        assert p["tabs"] == ["Activity", "Changes*", "Haskap’s notes"], p
        picked = page.js("""const c = document.querySelector('[data-part=ws-change][data-picked=true]');
            return [c.querySelector('.ws-change-when').innerText, c.querySelector('.er-diff-path').innerText,
                    document.querySelectorAll('[data-part=ws-change]').length]""")
        assert picked[0].startswith("Edited by Haskap at ") and picked[1] == "notes/findings.md", picked
        assert picked[2] == 4, picked
        # Activity: what was asked, then what Haskap did in one line, which opens to every call, reads included.
        act = page.js("""document.querySelector('[data-part=ws-tab][data-tab=activity]').click();
            const s = document.querySelector('[data-part=ws-activity]'), few = s.querySelectorAll('[data-part=np-step]').length;
            const lines = [...s.querySelectorAll('[data-part=activity-line]')].map(l => [l.dataset.kind, l.innerText.replace(/\\s+/g, ' ').trim()]);
            s.querySelector('[data-kind=turn] [data-part=activity-open]').click();
            return {few, lines, chips: [...s.querySelectorAll('[data-part=activity-filters] [data-filter]')].map(c => c.innerText),
                    steps: [...s.querySelectorAll('[data-part=np-step]')].map(x => x.dataset.kind + ':' + x.dataset.state)}""")
        assert [x[0] for x in act["lines"]] == ["you", "turn"] and act["few"] == 0, act
        assert act["lines"][1][1].startswith("Haskap") and "2 problems" in act["lines"][1][1], act
        assert act["chips"] == ["Everything", "Commands 3", "Problems 2"], act
        assert [s.split(":")[0] for s in act["steps"]] == ["write", "write", "write", "read", "read", "read",
                                                           "edit", "run", "run", "run"], act
        # Haskap's notes: by folder, newest first, marked New.
        files = page.js("""document.querySelector('[data-part=ws-tab][data-tab=deliverables]').click();
            await until(() => document.querySelectorAll('[data-part=ws-file]').length === 3, 10000);
            return {folders: [...document.querySelectorAll('[data-part=ws-folder]')].map(f => f.innerText),
                    rows: [...document.querySelectorAll('[data-part=ws-file]')].map(r => r.dataset.path + ':' + ((r.querySelector('[data-part=ws-mark]') || {}).innerText || ''))}""")
        assert sorted(files["folders"]) == ["frames/", "notes/"], files
        assert sorted(files["rows"]) == ["frames/desktop.csv:New", "frames/laptop.csv:New",
                                         "notes/findings.md:New"], files
        # Commands: every command with its output, oldest first, the refusal included.
        term = page.js("""document.querySelector('[data-part=ws-tab][data-tab=activity]').click(); document.querySelector('[data-part=activity-filters] [data-filter=commands]').click();
            const s = document.querySelector('[data-part=activity-commands]');
            return {refused: [...s.querySelectorAll('[data-part=ws-refused]')].map(r => r.innerText.replace(/\\s+/g, ' ').trim()),
                    exits: [...s.querySelectorAll('[data-part=np-exit]')].map(e => e.innerText),
                    tail: s.querySelector('[data-part=np-term-body]') ? s.querySelectorAll('[data-part=np-term-body]')[0].innerText : ''}""")
        assert len(term["refused"]) == 1 and term["refused"][0].startswith("$ pip install matplotlib Refused"), term
        assert term["exits"] == ["exit 0", "exit 1"], term
        assert "frame 12 33.3 ms" in term["tail"], term
        for scheme in ("light", "dark"):
            _media(page, scheme)
            for w, h in SIZES:
                page.size(w, h)
                for tab in ("activity", "changes", "deliverables"):
                    page.js(f"document.querySelector('[data-part=ws-tab][data-tab={tab}]').click(); await new Promise(r => setTimeout(r, 250)); return 1")
                    got = page.js(PANEL)
                    assert got["box"]["left"] >= 0 and got["box"]["right"] <= got["iw"] + 1, (w, tab, got)
                    assert got["sw"] <= got["iw"] + 1, (w, tab, got)
                    _shot(page, f"panel-{tab}-{w}-{scheme}.png")
        assert page.errors == [], page.errors
    finally:
        page.quit()


GUEST = """const m = await until(() => document.querySelector('.np-msg[data-who=guest]'), 20000);
  return {who: m.querySelector('.np-who').innerText, head: m.querySelector('[data-part=np-tl-head]').innerText.replace(/\\s+/g, ' ').trim(),
          sw: document.documentElement.scrollWidth, iw: innerWidth}"""


# A guest's turn is said on its message as Haskap's is, in one line; the Workspace panel's Activity tab
# lists its calls under its name; light and dark, both widths.
def test_a_guests_turn_is_said_on_its_message_and_in_the_activity_tab(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import groupchat, planner, research
    from tests.haskap_agents.test_haskap_agents import CLAUDE, opener

    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(research, "web_search", lambda conv, q, model, **kw: [
        {"title": "Haskap", "url": "https://example.org/h", "snippet": "", "date": "",
         "site": "example.org"}])
    op, _made = opener([[("call", "workspace_write", {"path": "notes/berries.md",
                                                      "text": "haskap\n"}),
                         ("text", "Hello! What would you like to do?")]],
                       [[("call", "web_search", {"query": "haskap hardiness"}),
                         ("call", "give_verdict", {"verdict": "agree", "summary": "Hardy."}),
                         ("text", "It is hardy to about -46 C.")]])
    v = planner.start("I want to grow haskap berries", CLAUDE, opener=op)
    groupchat.post(v["id"], "@critic how cold-hardy is haskap?", opener=op)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        signin.open_signed_in(page, journey, f"/#planner/{v['id']}")
        g = page.js(GUEST)
        assert g["who"].startswith("Critic") and g["head"].startswith("Worked for ") and g["head"].endswith("· 2 actions"), g
        act = page.js("""document.querySelector('[data-part=ws-open]').click();
            (await until(() => document.querySelector('[data-part=ws-tab][data-tab=activity]'), 10000)).click();
            const s = await until(() => document.querySelector('[data-part=ws-activity]'), 5000);
            for (let b; (b = s.querySelector('[data-part=activity-open][aria-expanded=false]'));) b.click();
            return {turns: [...s.querySelectorAll('[data-part=activity-line][data-kind=turn] .pa-name')].map(t => t.innerText),
                    kinds: [...s.querySelectorAll('[data-part=np-step]')].map(x => x.dataset.kind)}""")
        assert act["turns"] == ["Haskap", "Critic"], act
        assert act["kinds"] == ["write", "web_search", "give_verdict"], act
        for scheme in ("light", "dark"):
            _media(page, scheme)
            for w, h in SIZES:
                page.size(w, h)
                got = page.js(GUEST)
                assert got["sw"] <= got["iw"] + 1, (w, scheme, got)
                _shot(page, f"guest-{w}-{scheme}.png")
        assert page.errors == [], page.errors
    finally:
        page.quit()


# A folded turn's mark is its own state's (page/status.js): the check only when nothing failed, a
# warning when a step failed and the turn went on to its end, a failed turn failed, a stopped one
# stopped (failed steps or not); the words beside it stay the same.
def test_a_turn_with_a_failure_never_shows_the_check(tw, tmp_path):
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        signin.open_signed_in(page, tw, "/")
        got = page.js("""await until(() => typeof npTimeline === 'function' && window.HaskapStatus, 30000);
            const act = (id, kind, state) => ({id, kind, tool: kind, state, t0: 100, t1: 101, target: 'x', why: state === 'failed' ? 'It did not work.' : ''});
            const of = (state, ...states) => { const t = npTimeline('c', {id: 't' + Math.random(), state, name: 'Haskap', t0: 100, t1: 109,
                actions: states.map((s, i) => act('a' + i, i ? 'propose_task' : 'run', s))}), h = t.querySelector('[data-part=np-tl-head]'), i = h.querySelector('.st-ic');
              document.getElementById('thread').append(t); const color = getComputedStyle(i).backgroundColor; const out = [i.dataset.st, i.getAttribute('aria-label'), h.innerText.replace(/\\s+/g, ' ').trim(), color]; t.remove(); return out; };
            const probe = v => { const e = document.createElement('i'); e.style.background = 'var(' + v + ')'; document.body.append(e); const c = getComputedStyle(e).backgroundColor; e.remove(); return c; };
            return {ok: of('done', 'done', 'done'), step: of('done', 'failed', 'done'), two: of('done', 'failed', 'failed'), turn: of('failed', 'done', 'failed'), stopped: of('stopped', 'failed', 'done'),
                    warning: probe('--st-warning'), failed: probe('--st-failed'), completed: probe('--st-completed')}""", timeout=60)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["ok"][:2] == ["completed", "Done"] and got["ok"][3] == got["completed"], got
    assert got["step"] == ["warning", "Done, but 1 step failed",
                           "Worked for 9 s · 2 actions · 1 failed", got["warning"]], got
    assert got["two"][:2] == ["warning", "Done, but 2 steps failed"], got
    assert got["turn"][0] == "failed" and got["turn"][3] == got["failed"], got
    assert got["stopped"][0] == "stopped", got


# The line counts the calls: three are three, one call whose command does three things is one (its step
# says all of it). "Ran N commands", in the Workspace panel's words for a turn, leaves out one refused.
def test_the_command_count_is_the_calls_that_ran(tw, tmp_path):
    page = Page(tmp_path / "chrome", width=1280, height=860)
    heads, steps, ran = [], [], []
    try:
        signin.open_signed_in(page, tw, "/")
        page.js("await until(() => document.getElementById('attach'), 30000); return 1")
        for calls in (["echo one", "echo two", "echo three"],
                      ["echo one && echo two && echo three"],
                      ["echo one", "pip install matplotlib", "exit 1"]):
            tw["standin"].queue.append([*(("call", "workspace_run", {"command": c}) for c in calls),
                                        ("text", "I ran three commands.")])
            cid = page.js(f"""const r = await post('/api/agents/planner', {{request: 'Run them',
                  connection: '{planner_standin.CONNECTION}', request_id: 'rq-' + Date.now()}});
                await until(async () => {{ const v = await api('/api/agents/c/' + r.id); return !v.speaking && (v.messages || []).length > 1; }}, 60000);
                return r.id""", timeout=90)
            page.js(f"location.hash = '#planner/{cid}'; await until(() => view.id === '{cid}' && document.querySelector('[data-part=np-timeline][data-state=done]'), 30000); return 1")
            heads.append(page.js("return document.querySelector('[data-part=np-tl-head]').innerText.replace(/\\s+/g, ' ').trim()"))
            ran.append(page.js(f"return npTlSummary((await api('/api/agents/c/{cid}')).activity.turns.pop().actions)"))
            steps.append(page.js("document.querySelector('[data-part=np-tl-head]').click(); const r = await until(() => document.querySelector('[data-part=np-rail]:not([data-part=np-tl-attention])'), 5000);"
                                 " return [...r.children].map(s => s.querySelector('.np-step-line').innerText.replace(/\\s+/g, ' ').trim())"))
        assert not page.errors, page.errors
    finally:
        page.close()
    assert heads[0].endswith("· 3 actions") and len(steps[0]) == 3, (heads, steps)
    assert heads[1].endswith("· 1 action") and len(steps[1]) == 1, (heads, steps)
    assert "echo one && echo two && echo three" in steps[1][0], steps
    assert heads[2].endswith("· 3 actions · 1 refused · 1 failed") and len(steps[2]) == 3, (heads, steps)
    assert ran == ["Ran 3 commands", "Ran 1 command", "Ran 2 commands"], ran
