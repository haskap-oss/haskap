# tests/ui/test_agents_page_ui.py
# Purpose: Agents and workflows (page/myagents.js) on the real page, at desktop and phone widths:
#   the sidebar's one link (no "Back to" above the heading, the mockup's lead), tabs Agents (N) ·
#   Workflows (N), cards with their name, maker, what they do and their model line (no tools line);
#   View agent as the mockup's A1 (name with its @handle under it and Close in one row, what it
#   does, then the rows Runs, Model, Made by and Joins, Joins only for an agent that joins; the
#   entry it runs linked to its project with the GitHub mark; no instructions, chains or used-in
#   lists; Change beside Haskap's model, none for a guest, whose footer holds only Delete; the
#   maker linked to its GitHub page); a workflow's View
#   workflow (steps in
#   order, Haskap's checks, what it delivers) and View graph (a wide pop-up with its graph); the
#   split button (New agent ▾, New workflow ▾ on the Workflows tab) with Import an agent, Export
#   all agents, Apply recommended setup and Restore previous models under ▾ (Import a workflow and
#   Export all workflows on the Workflows tab: a file of the listed workflows is previewed, then
#   imported, and exported again); no Spread reviewers switch; no sideways scroll.
# Used by: pytest browser runs; no model or provider is contacted.

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from harness.entries import search_service
from harness.haskap_agents import catalog_view
from harness.runtime import confine
from harness.ui import agents_page, plan_graph
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import signin
from tests.support.browser import Page
from tests.ui.test_plan_graph import OWN

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


def _workflows(state, you="@you"):
    return [{"id": "c-1", "name": "Build and scan until clean", "by": you,
             "does": "Build the feature and scan it for leaked secrets.", "model": "",
             "steps": [{"name": "Superpowers", "does": "plans and builds it"},
                       {"name": "gitleaks", "does": "scans for secrets"}],
             "checks": list(agents_page.DEFAULT_CHECKS),
             "delivers": ["The change, after your approval"],
             "graph": plan_graph.of_workflow(OWN)}]


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_agents_and_workflows(world, tmp_path, monkeypatch, width, height):  # noqa: F811
    monkeypatch.setattr(agents_page, "workflows", _workflows)
    # No plan can search in this world, and nothing the Researcher runs is missing.
    monkeypatch.setattr(search_service, "plans", lambda rts=None: [
        {"name": n, "available": False} for n in ("ChatGPT", "Claude")])
    monkeypatch.setattr(catalog_view, "not_installed", lambda e: (
        "GPT Researcher is not installed here." if e.id == "gpt-researcher" else ""))
    shots = Path(os.environ.get("HASKAP_TEST_SHOTS") or tmp_path)
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        page.js("await until(() => document.getElementById('aw-tab-agents'), 30000); return 1")
        # The Researcher's card, and its View agent, say what its web search needs in the
        # Catalog's line, with the way to turn a connected key's search on; the other agents have none. An entry it
        # runs that is not installed is said under it.
        said = page.js("""const out = [...document.querySelectorAll('[data-part=agent-card]')].map(c =>
              [c.id, [...c.querySelectorAll('[data-part=catalog-feature-need]')].map(x => x.textContent)]);
            const card = document.querySelector('#agent-card-researcher [data-part=catalog-feature-need]');
            const mark = getComputedStyle(card, '::before').content, shown = getComputedStyle(card).display;
            document.querySelector('#agent-card-researcher [data-part=view-agent]').click();
            const m = await until(() => document.querySelector('.modal.aw-agent'), 5000);
            const row = m.querySelector('[data-part=agent-optional]');
            const got = {cards: Object.fromEntries(out), mark, shown, name: row.previousElementSibling.textContent,
              line: row.textContent, go: row.querySelector('[data-part=catalog-optional-go]').textContent,
              problem: [...m.querySelectorAll('[data-part=agent-run-problem]')].map(x => x.textContent)};
            row.querySelector('[data-part=catalog-optional-go]').click();
            await until(() => location.hash.startsWith('#settings') && !document.querySelector('.modal.aw-agent'), 5000);
            location.hash = '#agent-profiles';
            await until(() => document.getElementById('aw-tab-agents'), 30000);
            await until(() => document.querySelector('[data-part=agent-card]'), 30000);
            return got""")
        assert said["cards"]["agent-card-researcher"] == [
            ("Web search needs a ChatGPT or Claude plan, or paid web search turned on (your OpenAI "
            "API key: $10 per 1,000 searches, plus tokens).")], said
        assert all(not v for k, v in said["cards"].items() if k != "agent-card-researcher"), said
        assert "*" in said["mark"] and said["shown"] == "flex" and said["name"] == "Needs", said
        assert said["line"] == (
            "Web search needs a ChatGPT or Claude plan, or paid web search turned on (your OpenAI "
            "API key: $10 per 1,000 searches, plus tokens). Researcher can't answer without it. "
            "Turn it on in Settings"), said
        assert said["go"] == "Turn it on in Settings", said
        assert said["problem"] == ["GPT Researcher is not installed here."], said
        got = page.js("""const cards = [...document.querySelectorAll('[data-part=agent-card]')];
            return {nav: document.getElementById('nav-profiles').innerText.trim(),
              tabs: [...document.querySelectorAll('[role=tab][id^=aw-tab]')].map(t => t.innerText),
              main: document.getElementById('agents-new-main').innerText,
              spread: !!document.getElementById('spread-reviewers-row'),
              names: cards.map(c => c.querySelector('h3').innerText),
              by: cards.map(c => c.querySelector('.aw-by').innerText),
              buttons: [...new Set(cards.map(c => [...c.querySelectorAll('.aw-acts button')].map(b => b.innerText).join('|')))],
              tools: cards.some(c => /tools?:/i.test(c.innerText)),
              back: !!document.getElementById('profiles-back'),
              lead: document.querySelector('#profiles-page > .lead').innerText,
              split: document.getElementById('agents-new-main').getBoundingClientRect().height,
              overflow: document.documentElement.scrollWidth - innerWidth}""")
        assert got["nav"] == "Agents and workflows"
        assert got["tabs"][0].startswith("Agents (") and got["tabs"][1] == "Workflows (1)"
        assert got["main"] == "New agent" and not got["spread"] and not got["tools"]
        # The page is the sidebar's: no way back above its heading; its lead says how one is made.
        assert not got["back"] and got["lead"].startswith("Haskap’s own agents, the ones you made, and the workflows you saved."), got
        assert got["split"] <= 37, got["split"]
        assert got["names"][0] == "Haskap" and "Critic" in got["names"]
        assert all(b.startswith("By @") for b in got["by"]) and got["overflow"] <= 1
        # Every agent card has two buttons, as a catalog entry has View workflow and View graph.
        assert got["buttons"] == ["View agent|View details"], got["buttons"]
        page.shot(shots / f"agents-{width}.png")
        # View agent: the mockup's A1, centred; Joins for the Critic, who joins conversations.
        doc = page.js("""document.querySelector('#agent-card-critic [data-part=view-agent]').click();
            await until(() => document.querySelector('.modal.aw-doc [data-part=agent-doc]'), 10000);
            const m = document.querySelector('.modal.aw-doc'), sh = m.querySelector('.sheet').getBoundingClientRect();
            const runs = m.querySelector('[data-part=agent-runs]');
            return {rows: [...m.querySelectorAll('[data-part=agent-facts] dt')].map(d => d.innerText),
              left: sh.left, right: innerWidth - sh.right, w: sh.width,
              title: m.querySelector('.aw-pop-head h3').innerText,
              handle: (m.querySelector('[data-part=agent-handle]') || {}).innerText,
              close: m.querySelector('.aw-pop-head [data-part=pop-close]').innerText,
              does: (m.querySelector('[data-part=agent-does]') || {}).innerText,
              runs: runs.innerText, link: runs.querySelector('a').href, mark: !!runs.querySelector('svg.gh-mark'),
              model: m.querySelector('[data-part=agent-model]').innerText,
              by: m.querySelector('[data-part=agent-by]').innerText,
              byLink: (m.querySelector('[data-part=agent-by] a') || {}).href || '',
              change: !!m.querySelector('#agent-change-model'),
              joins: m.querySelector('[data-part=agent-joins]').innerText,
              acts: [...m.querySelectorAll('[data-part=agent-actions] button')].map(b => b.innerText),
              gone: ['agent-instructions', 'pop-by'].filter(p => m.querySelector('[data-part=' + p + ']')),
              text: m.innerText,
              foot: [...m.querySelectorAll('.foot2 button')].length,
              overflow: document.documentElement.scrollWidth - innerWidth}""")
        assert doc["rows"] == ["Runs", "Model", "Made by", "Joins"], doc
        assert doc["title"] == "Critic" and doc["handle"] == "@critic" and doc["close"] == "Close", doc
        assert doc["does"].startswith("Assumes the plan already failed"), doc
        assert doc["runs"].startswith("Premortem") and "its premortem skill · MIT" in doc["runs"], doc
        assert doc["link"].startswith("https://github.com/") and doc["mark"], doc
        # Only API keys are connected in this world, which a guest's default never runs on: said so.
        assert doc["model"] == agents_page.GUEST_API_ONLY == (
            "Not on your API keys by default; connect a plan or local model"), doc
        assert doc["by"] == "@haskap-oss" and doc["joins"] == "Type @critic in any conversation", doc
        assert doc["byLink"] == "https://github.com/haskap-oss", doc
        assert doc["acts"] == ["View details", "Delete"] and not doc["change"] and not doc["gone"] and doc["foot"] == 0, doc
        for gone in ("Its instructions", "Tools from the tool library", "What it may do",
                     "Where it fits in a workflow", "Model and backups", "Limits", "Used in"):
            assert gone not in doc["text"], gone
        assert abs(doc["left"] - doc["right"]) <= 2 and doc["w"] <= min(width, 561) and doc["overflow"] <= 1
        page.shot(shots / f"agent-doc-{width}.png")
        haskap = page.js("""document.querySelector('.modal.aw-doc [data-part=pop-close]').click();
            document.querySelector('#agent-card-haskap [data-part=view-agent]').click();
            await until(() => document.querySelector('.modal.aw-doc [data-part=agent-doc]'), 10000);
            const m = document.querySelector('.modal.aw-doc');
            const r = {joins: !!m.querySelector('[data-part=agent-joins]'), handle: !!m.querySelector('[data-part=agent-handle]'),
              rows: [...m.querySelectorAll('[data-part=agent-facts] dt')].map(d => d.innerText),
              runs: m.querySelector('[data-part=agent-runs]').innerText,
              acts: [...m.querySelectorAll('[data-part=agent-actions] button')].map(b => b.innerText),
              change: !!document.getElementById('agent-change-model'),
              model: m.querySelector('[data-part=agent-model]').innerText};
            document.querySelector('.modal.aw-doc [data-part=pop-close]').click(); return r""")
        assert haskap["rows"] == ["Runs", "Model", "Made by"], haskap
        assert haskap["runs"].startswith("Plans with every catalog entry"), haskap
        assert not haskap["joins"] and not haskap["handle"], haskap
        assert haskap["acts"] == ["View details"] and haskap["change"] and haskap["model"].endswith("Change"), haskap
        # The Workflows tab: the split button follows; View workflow and View graph.
        wf = page.js("""document.getElementById('aw-tab-workflows').click();
            const main = document.getElementById('agents-new-main').innerText;
            document.querySelector('#workflow-card-c-1 [data-part=view-workflow]').click();
            await until(() => document.querySelector('.modal.aw-doc [data-part=workflow-doc]'), 10000);
            const rows = [...document.querySelectorAll('.modal.aw-doc .aw-row > h4')].map(h => h.innerText);
            const by = document.querySelector('.modal.aw-doc [data-part=pop-by]').innerText;
            document.querySelector('.modal.aw-doc [data-part=pop-close]').click();
            document.querySelector('#workflow-card-c-1 [data-part=view-graph]').click();
            await until(() => document.querySelector('.modal.aw-graph [data-part=workflow-graph] svg'), 15000);
            const g = document.querySelector('.modal.aw-graph .sheet').getBoundingClientRect();
            return {main, rows, by, gw: g.width, overflow: document.documentElement.scrollWidth - innerWidth}""")
        assert wf["main"] == "New workflow"
        assert wf["rows"] == ["Its steps, in order", "Haskap’s checks", "What it delivers"], wf["rows"]
        assert wf["by"] == "By @you · 2 steps", wf["by"]
        assert wf["gw"] >= min(width - 60, 1100) and wf["overflow"] <= 1
        page.shot(shots / f"workflow-graph-{width}.png")
        # The ▾ on each tab, as the mockup has it: the Workflows tab's first, then the Agents tab's.
        menus = page.js("""document.querySelector('.modal.aw-graph [data-part=pop-close]').click();
            const items = async () => { document.getElementById('agents-new-more').click();
              await until(() => document.querySelector('[data-part=agents-menu]'), 5000);
              const got = [...document.querySelectorAll('[data-part=agents-menu] [role=menuitem]')].map(b => [b.innerText, b.disabled]);
              document.getElementById('agents-new-more').click(); return got; };
            const wf = await items();
            document.getElementById('aw-tab-agents').click();
            return {wf, agents: await items(), label: document.getElementById('agents-new-more').getAttribute('aria-label')}""")
        assert menus["wf"] == [["Import a workflow", False], ["Export all workflows", False]], menus
        assert [x[0] for x in menus["agents"]] == ["Import an agent", "Export all agents",
                                                   "Apply recommended setup", "Restore previous models"], menus
        assert menus["label"] == "More agent actions", menus
        assert not page.errors, page.errors
    finally:
        page.close()


# View agent for an agent of the person's (the mockup's A1, as its A4 draws one): Runs says its
# own instructions with its tools, Made by its maker and version, no Joins; Change beside its
# model; its footer has Edit with Haskap, Duplicate, Export and Delete. Critic, Haskap and it at 1440 and 390, light and dark,
# centred and inside the window; with HASKAP_TEST_SHOTS set, each is saved.
def test_view_agent_for_each_kind_in_light_and_dark(world, tmp_path, monkeypatch):  # noqa: F811
    from harness.catalog import custom
    from tests.planning.test_custom_agents import EXPERIMENTER

    monkeypatch.setattr(agents_page, "workflows", _workflows)
    mine = custom.create({**EXPERIMENTER, "name": "Experiment runner"})
    shots = Path(os.environ["HASKAP_TEST_SHOTS"]) / "view-agent" if os.environ.get("HASKAP_TEST_SHOTS") else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        page.js("await until(() => document.getElementById('aw-tab-agents'), 30000); return 1")
        own = page.js(f"""document.querySelector('#agent-card-{mine.id} [data-part=view-agent]').click();
            await until(() => document.querySelector('.modal.aw-doc [data-part=agent-doc]'), 10000);
            const m = document.querySelector('.modal.aw-doc');
            const r = {{rows: [...m.querySelectorAll('[data-part=agent-facts] dt')].map(d => d.innerText),
              runs: m.querySelector('[data-part=agent-runs]').innerText,
              by: m.querySelector('[data-part=agent-by]').innerText,
              handle: !!m.querySelector('[data-part=agent-handle]'),
              change: !!m.querySelector('#agent-change-model'),
              acts: [...m.querySelectorAll('[data-part=agent-actions] button')].map(b => b.innerText)}};
            m.querySelector('[data-part=pop-close]').click(); return r""")
        assert own["rows"] == ["Runs", "Model", "Made by"], own
        assert own["runs"].startswith("Its own instructions · with "), own
        assert own["by"].endswith(" · version 1") and not own["handle"], own
        assert own["acts"] == ["View details", "Edit with Haskap", "Duplicate", "Export", "Delete"] and own["change"], own
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            for width, height in ((1440, 900), (390, 844)):
                page.size(width, height)
                for card in ("critic", "haskap", mine.id):
                    box = page.js(f"""document.querySelector('#agent-card-{card} [data-part=view-agent]').click();
                        await until(() => document.querySelector('.modal.aw-doc [data-part=agent-doc]'), 10000);
                        await new Promise(r => setTimeout(r, 250));
                        const r = document.querySelector('.modal.aw-doc .sheet').getBoundingClientRect();
                        return {{left: r.left, right: innerWidth - r.right, top: r.top, bottom: innerHeight - r.bottom,
                          overflow: document.documentElement.scrollWidth - innerWidth}}""")
                    assert abs(box["left"] - box["right"]) <= 2 and box["left"] >= 8, (card, box)
                    assert box["top"] >= 8 and box["bottom"] >= 8 and box["overflow"] <= 1, (card, box)
                    if shots:
                        page.shot(shots / f"{'custom' if card == mine.id else card}-{width}-{scheme}.png")
                    page.js("document.querySelector('.modal.aw-doc [data-part=pop-close]').click(); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


# View agent's "How to use it" and View details, for an agent of the person's and a built-in
# guest, at 1280 and 390, light and dark: the @mention switch says On or Off in words and is saved
# with the agent; View details has the rows Does, Tools, Skills, Context, Limits, Can touch,
# Instructions and Used in (no Versions), its skills by pack with "+ N more" opening the rest as a
# list and "Show fewer" folding it; "Show its instructions" renders them as Markdown, and for the
# person's agent Edit and Save make a new version; a built-in guest's are read-only. With
# HASKAP_TEST_SHOTS set, each view is saved (view-details/).
def test_how_to_use_it_view_details_and_instructions(world, tmp_path, monkeypatch):  # noqa: F811
    from harness.catalog import custom
    from harness.haskap_agents import catalog_view

    monkeypatch.setattr(agents_page, "workflows", _workflows)
    # (The skill packs count as installed: nothing is installed in a test.)
    monkeypatch.setattr(catalog_view, "skill_problem", lambda *a, **k: "")
    skills = [{"entry": "superpowers", "skill": n} for n in (
        "brainstorming", "systematic-debugging", "writing-plans", "test-driven-development",
        "verification-before-completion", "executing-plans")] + [
        {"entry": "premortem", "skill": "premortem"}]
    mine = custom.create({"name": "Login Auditor", "description": "Audits the login code.",
                          "purpose": "Audits the login code for security problems.",
                          "instructions": "# Steps\n\n1. Read the **login** code.\n2. Report.",
                          "capabilities": ["read_files", "run_commands"], "skills": skills})
    shots = Path(os.environ["HASKAP_TEST_SHOTS"]) / "view-details" if os.environ.get("HASKAP_TEST_SHOTS") else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        page.js("await until(() => document.getElementById('aw-tab-agents'), 30000); return 1")
        how = page.js(f"""document.querySelector('#agent-card-{mine.id} [data-part=view-agent]').click();
            await until(() => document.querySelector('.modal.aw-doc [data-part=agent-how]'), 10000);
            const m = document.querySelector('.modal.aw-doc'), h = m.querySelector('[data-part=agent-how]');
            const sw = h.querySelector('#agent-mention');
            const r = {{text: h.innerText, checked: sw.getAttribute('aria-checked'), role: sw.getAttribute('role'),
              said: getComputedStyle(sw, '::after').content}};
            sw.click(); await until(() => sw.getAttribute('aria-checked') === 'false' && !sw.disabled, 5000);
            r.after = getComputedStyle(sw, '::after').content; return r""")
        assert how["role"] == "switch" and how["checked"] == "true" and how["said"] == '"On"', how
        assert how["after"] == '"Off"', how
        assert "Available to @mention in chats" in how["text"] and "@login-auditor" in how["text"], how
        assert "In a workflow: ask Haskap to use it for a step." in how["text"], how
        assert custom.get(mine.id).mention is False and custom.get(mine.id).version == 1
        det = page.js("""document.getElementById('agent-view-details').click();
            await until(() => document.querySelector('.modal.aw-details [data-part=agent-details-rows]'), 10000);
            const m = document.querySelector('.modal.aw-details');
            const more = m.querySelector('[data-part=details-more-skills]');
            const r = {title: m.querySelector('.aw-pop-head h3').innerText,
              rows: [...m.querySelectorAll('[data-part=agent-details-rows] > dt')].map(d => d.innerText),
              tools: [...m.querySelectorAll('[data-part=details-tools] .aw-chip')].map(c => c.innerText),
              packs: [...m.querySelectorAll('[data-part=details-pack] .aw-pack-h')].map(p => p.innerText.replace(/\\s+/g, ' ')),
              chips: m.querySelectorAll('[data-part=details-pack]')[0].querySelectorAll('.aw-chip').length,
              more: more.innerText, hidden: m.querySelector('[data-part=details-skill-list]').hidden,
              ctxParts: [...m.querySelectorAll('[data-part=details-context-part]')].map(f => [f.querySelector('summary').innerText.trim(), f.open]),
              context: (m.querySelectorAll('[data-part=details-context-part]').forEach(f => { f.open = true; }), m.querySelector('[data-part=details-context]').innerText),
              limits: m.querySelector('[data-part=details-limits]').innerText,
              text: m.innerText};
            more.click(); r.open = m.querySelector('[data-part=details-skill-list]').innerText;
            r.fewer = more.innerText; r.overflow = document.documentElement.scrollWidth - innerWidth; return r""")
        assert det["title"] == "Login Auditor · details", det
        assert det["rows"] == ["Does", "Tools", "Skills", "Context", "Limits", "Can touch",
                               "Instructions"], det
        assert "Used in" not in det["text"], det
        assert "Versions" not in det["text"] and "Version 1" not in det["text"], det
        assert det["tools"] == ["Read files", "Run commands"], det
        assert det["packs"] == ["Superpowers 6", "Premortem 1"], det
        assert det["chips"] == 4 and det["more"] == "+ 2 more" and det["hidden"], det
        assert det["fewer"] == "Show fewer" and "verification-before-completion" in det["open"], det
        assert "executing-plans" in det["open"] and "brainstorming" not in det["open"], det
        # Context is folded: each part shows its name, and opens for its words.
        assert len(det["ctxParts"]) >= 3 and all(c[0] for c in det["ctxParts"]), det
        assert not any(c[1] for c in det["ctxParts"]), det
        assert "It never sees the rest of the conversation." in det["context"], det
        assert det["limits"].startswith("Up to 40 model requests and 90 minutes"), det
        assert det["overflow"] <= 1, det
        # Show its instructions: Markdown, then Edit and Save as a new version.
        ins = page.js("""document.getElementById('agent-show-instructions').click();
            const m = await until(() => document.querySelector('.modal.aw-instructions [data-part=agent-instructions-text]'), 10000);
            const r = {h: (m.querySelector('h3,h4') || {}).innerText, b: (m.querySelector('strong') || {}).innerText,
              li: m.querySelectorAll('li').length, edit: !!document.getElementById('agent-instructions-edit')};
            document.getElementById('agent-instructions-edit').click();
            const ta = await until(() => document.getElementById('agent-instructions-box'), 5000);
            ta.value = '# Steps\\n\\nRead the **session** code.'; document.getElementById('agent-instructions-save').click();
            await until(() => document.querySelector('.modal.aw-instructions [data-part=agent-instructions-text] strong')
              && document.querySelector('.modal.aw-instructions [data-part=agent-instructions-text] strong').innerText === 'session', 10000);
            return r""")
        assert ins == {"h": "Steps", "b": "login", "li": 2, "edit": True}, ins
        now = custom.get(mine.id)
        assert now.version == 2 and now.instructions == "# Steps\n\nRead the **session** code.", now
        # A refused save says why and writes nothing.
        refused = page.js("""document.getElementById('agent-instructions-edit').click();
            const ta = await until(() => document.getElementById('agent-instructions-box'), 5000);
            ta.maxLength = 100000; ta.value = 'x'.repeat(8001); document.getElementById('agent-instructions-save').click();
            const why = await until(() => document.getElementById('agent-instructions-why').innerText, 10000);
            document.getElementById('agent-instructions-cancel').click(); return why""")
        assert "8000" in refused and custom.get(mine.id).version == 2, refused
        if shots:
            for scheme in ("light", "dark"):
                page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
                for width, height in ((1280, 900), (390, 844)):
                    page.size(width, height)
                    page.js("await new Promise(r => setTimeout(r, 250)); return 1")
                    page.shot(shots / f"instructions-{width}-{scheme}.png")
        # A built-in guest: always @mentionable; its instructions read-only.
        guest = page.js("""for (const c of [...document.querySelectorAll('.modal [data-part=pop-close]')].reverse()) c.click();
            document.querySelector('#agent-card-critic [data-part=view-details]').click();
            await until(() => document.querySelector('.modal.aw-details [data-part=agent-details-rows]'), 10000);
            document.getElementById('agent-show-instructions').click();
            const m = await until(() => document.querySelector('.modal.aw-instructions'), 10000);
            const r = {edit: !!document.getElementById('agent-instructions-edit'),
              ro: (m.querySelector('[data-part=agent-instructions-readonly]') || {}).innerText};
            for (const c of [...document.querySelectorAll('.modal [data-part=pop-close]')].reverse()) c.click();
            document.querySelector('#agent-card-critic [data-part=view-agent]').click();
            const h = await until(() => document.querySelector('.modal.aw-doc [data-part=agent-how]'), 10000);
            r.always = h.innerText; r.sw = !!h.querySelector('[role=switch]'); return r""")
        assert guest["edit"] is False and guest["ro"] == "A built-in agent’s instructions are read-only.", guest
        assert "Always" in guest["always"] and not guest["sw"], guest
        if shots:
            for scheme in ("light", "dark"):
                page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
                for width, height in ((1280, 900), (390, 844)):
                    page.size(width, height)
                    for card, what in ((mine.id, "view-agent"), (mine.id, "view-details"), ("critic", "view-details")):
                        page.js(f"""for (const c of [...document.querySelectorAll('.modal [data-part=pop-close]')].reverse()) c.click();
                            document.querySelector('#agent-card-{card} [data-part={what}]').click();
                            await until(() => document.querySelector('.modal.aw-doc [data-part=agent-how], .modal.aw-details [data-part=agent-details-rows]'), 10000);
                            await new Promise(r => setTimeout(r, 300)); return 1""")
                        box = page.js("""const r = document.querySelector('.modal:last-of-type .sheet').getBoundingClientRect();
                            return {left: r.left, right: innerWidth - r.right, overflow: document.documentElement.scrollWidth - innerWidth}""")
                        assert box["left"] >= 8 and box["right"] >= 8 and box["overflow"] <= 1, (card, what, box)
                        page.shot(shots / f"{'custom' if card == mine.id else card}-{what}-{width}-{scheme}.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# Import a workflow from the Workflows tab's ▾: the file's workflows are previewed with what a
# run sets left out, Import lists them on the tab, and Export all workflows offers them in one
# file without it.
def test_a_workflows_file_is_imported_from_the_workflows_tab_and_exported_again(world, tmp_path,  # noqa: F811
                                                                                monkeypatch):
    import copy

    from harness.haskap_agents import planner

    monkeypatch.setattr(planner, "listing", lambda *a, **k: [])
    doc = copy.deepcopy(OWN)
    doc["nodes"][0]["model"] = "anthropic/claude-opus-5"
    file = {"format": agents_page.WORKFLOWS_FORMAT, "version": 1, "workflows": [doc]}
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        page.js("await until(() => document.getElementById('aw-tab-workflows'), 30000); return 1")
        page.click("#aw-tab-workflows")
        page.click("#agents-new-more")
        menu = page.js("return [...document.querySelectorAll('[data-part=agents-menu] [role=menuitem]')].map(b => b.dataset.action)")
        page.press("Escape")
        # The file the person picked, as the file picker hands it to the page.
        page.js(f"awImportWorkflowsFile({json.dumps(file)}); return 1")
        preview = page.js("return (await until(() => document.getElementById('workflows-import-confirm')"
                          " && document.querySelector('.modal.aw-doc'), 15000)).innerText")
        assert agents_page.imported() == [], "a preview writes nothing"
        page.click("#workflows-import-confirm")
        listed = page.js("""await until(() => document.querySelector('#aw-workflows [data-part=workflow-card]'), 15000);
            return {tab: document.getElementById('aw-tab-workflows').getAttribute('aria-selected'),
                    names: [...document.querySelectorAll('#aw-workflows [data-part=workflow-card] h3')].map(h => h.innerText)}""")
        page.click("#agents-new-more")
        page.click("[data-part=agents-menu] [data-action=export-workflows]")
        exported = page.js("""const a = await until(() => document.getElementById('workflows-export-download'), 15000);
            // (The link's blob is not fetched here: the file is read from the same answer.)
            const f = (await post('/api/agents/export-workflows', {})).file;
            return {name: a.download, said: document.querySelector('.modal.aw-doc').innerText.includes('One workflow'),
                    n: f.workflows.length, model: 'model' in f.workflows[0].nodes[0]}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert menu == ["import-workflow", "export-workflows"], menu
    assert "Build and scan until clean" in preview and "Left out, as a run sets them" in preview, preview
    assert listed == {"tab": "true", "names": ["Build and scan until clean"]}, listed
    [rec] = agents_page.imported()
    assert "model" not in rec["workflow"]["nodes"][0], "a saved workflow holds no step's model"
    assert exported == {"name": "workflows.haskap-workflows.json", "said": True, "n": 1, "model": False}, exported
