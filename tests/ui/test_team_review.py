# tests/ui/test_team_review.py
# Purpose: Checks the task-and-team review page with a connection missing.
# Used by: pytest (scripts/run_tests.py collects it).
#
# In a real Chrome at desktop width, on the stand-ins (nothing is sent to a provider).
# The team leans on OpenAI in seven places and the OpenAI key is not there.
# The missing connection is said once, as Start's reason: the step that fixes it (add the
# key in Settings, Model providers) with every agent that needs it, those that cannot start
# without it named, and a link to Model providers; no agent card and no team problem says it
# again.
# A reviewer-independence conflict names the agent that brings the shared family and its
# family, and the reviewer's entry it concerns ("Builder helper (Z.ai GLM) shares a
# model family with Security reviewer's backup 1").
# No internal identifier (a route id, a family id, a parameter path) is in the page's
# ordinary text.
# The grouping itself is also checked directly
# (harness/workflow/connection_problems.py). HASKAP_TEST_SHOTS names a directory for
# screenshots.

from __future__ import annotations

import re

import pytest

from harness.runtime import provider_keys as pk
from tests.planning.test_team_tree_ui import (  # noqa: F401 - the world fixture
    CAN,
    CHROME,
    SIZES,
    WHY,
    _api,
    _connect,
    _sel,
    _task,
    world,
)
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")]

SHOTS = shots_folder("team-review")
KIMI_KEY = "sk-kimi-standin-platform-key-000000000002"

# OpenAI in seven places: three agents with nothing else (they cannot start),
# a helper with nothing else, two agents that have a backup, one backup.
PROFILES = {
    "research": (_sel("openai", "openai/gpt-5.6-terra"), [_sel("anthropic", "anthropic/claude-sonnet-5")]),
    "test-engineer": (_sel("glm-coding", "glm-coding/glm-5.3-flash"), []),
    "builder": (_sel("anthropic", "anthropic/claude-opus-5"), [_sel("openai", "openai/gpt-5.6-sol")]),
    "lead-builder": (_sel("anthropic", "anthropic/claude-opus-5"), [_sel("openai", "openai/gpt-5.6-sol")]),
    "builder-helper": (_sel("glm-coding", "glm-coding/glm-5.3-flash"), []),
    "research-helper": (_sel("openai", "openai/gpt-5.6-terra"), []),
    "reviewer-security": (_sel("openai", "openai/gpt-5.6-terra"), [_sel("glm-coding", "glm-coding/glm-5.3")]),
    "reviewer-architecture": (_sel("anthropic", "anthropic/claude-opus-5"), [_sel("kimi", "kimi/kimi-k3")]),
    "coordinator": (_sel("openai", "openai/gpt-5.6-terra"), []),
    "dependency-check": (_sel("openai", "openai/gpt-5.6-terra"), []),
    "escalation": (_sel("openai", "openai/gpt-5.6-terra"), []),
    # The Documentation role, as the builder (its work is in the candidate).
    "documentation": (_sel("anthropic", "anthropic/claude-opus-5"), []),
}
LEADS = {"stack": ["prepare", "test-design", "implement", "independent-review"],
         "builders": 1, "delegation": True,
         "variants": {"builder": "lead-builder"},
         "hierarchy": {"leads": [{"role": "builder", "lead": "lead-builder",
                                  "children": ["builder-helper", "research-helper"],
                                  "why": "The parts are separate."}],
                       "limits": {"max_depth": 1, "max_children": 4, "concurrency": 3}},
         "specialists": [], "verification": [], "needs": [], "rounds": 3, "continuation": "wait",
         "explanation": "Tests first, then one lead builder with helpers.", "notes": []}
# Internal words that must not reach ordinary text.
INTERNAL = re.compile(r"\b(?:parameters\.|agents\.[a-z-]+\.chain|not_connected|not_permitted|"
                      r"zai|anthropic/|openai/|glm-coding/|reviewer-security|unchanged_but_changed|"
                      r"protected_files)\b")


# Connects Anthropic, OpenAI and the GLM Coding Plan and saves a Kimi key, saves every
# profile in PROFILES, then removes the OpenAI key; the saved choices stay and every
# page judges them without it.
# Returns: the id of a ready task session recommending the LEADS team.
def _ready(w):
    _connect(w, "anthropic", "openai", "glm-coding")
    pk.save("kimi", KIMI_KEY)
    for pid, (primary, backups) in PROFILES.items():
        status, out = _api(w, "PUT", f"/api/agent-profiles/{pid}", {"primary": primary, "backups": backups})
        assert status == 200, (pid, out)
    pk.delete("openai")
    return _task(w, LEADS)


# Waits until the agent tree has drawn its reviewers and builders and is no longer busy.
def _settled(page):
    page.js("await until(() => document.querySelector('ul.agent-tree') && !document.querySelector('ul.agent-tree[aria-busy=true]')"
            " && document.querySelector('li[data-agent=security-reviewer], li[data-agent=builder-a]')); return 1", timeout=90)
    page.js("await new Promise(r => setTimeout(r, 600)); await until(() => !document.querySelector('ul.agent-tree[aria-busy=true]')); return 1")


# Scrolls the element with id `target` into view and saves a viewport screenshot, when
# HASKAP_TEST_SHOTS is set.
def _shot(page, name, target):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.getElementById('{target}')?.scrollIntoView({{block: 'start'}});"
            " await new Promise(r => setTimeout(r, 400)); await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));"
            " return 1")
    page.shot(SHOTS / name)


# Builds one agent's policy row; each entry is (route, model, available, refusal kind).
def _row(aid, name, *entries):
    return {"id": aid, "name": name, "chain": [
        {"route": r, "model": m, "available": ok, "kind": "" if ok else kind}
        for r, m, ok, kind in entries]}


# connection_problems.group gives one group per route with who needs it and who cannot
# start (every entry a connection problem), the fixing step and its Settings anchor; a
# refusal for independence is no connection problem.
def test_connection_problems_are_grouped_per_connection_with_who_cannot_start():
    from harness.workflow import connection_problems as cp

    off = ("openai", "openai/gpt-5.6-terra", False, "not_connected")
    rows = [_row("research", "Research", off, ("anthropic", "anthropic/claude-sonnet-5", True, "")),
            _row("coordinator", "Coordinator", off),
            _row("escalation", "Escalation summary", off),
            # An entry refused for another reason is not a connection problem.
            _row("security", "Security reviewer", off,
                 ("glm-coding", "glm-coding/glm-5.3", False, "independence")),
            _row("design", "Architecture reviewer", ("chatgpt", "chatgpt/gpt-6.1-sol", False, "not_permitted"),
                 ("kimi", "kimi/kimi-k3", True, ""))]
    groups = cp.group(rows)
    assert [g["route"] for g in groups] == ["openai", "chatgpt"]
    o, c = groups
    assert o["needed_by"] == ["Research", "Coordinator", "Escalation summary", "Security reviewer"]
    # Only agents whose every entry is a connection problem cannot start "until this is done".
    assert o["cannot_start"] == ["Coordinator", "Escalation summary"]
    assert "Add your" in o["message"] and "Settings, Model providers" in o["message"]
    assert c["needed_by"] == ["Architecture reviewer"] and c["cannot_start"] == []
    assert c["message"].startswith("Turn ") and "back on" in c["message"]
    assert o["anchor"] == "#settings/models/openai"

