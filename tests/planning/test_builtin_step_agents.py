# tests/planning/test_builtin_step_agents.py
# Purpose: Checks Haskap's built-in agents and workflows after the Investigator and the Data analyst were removed (nothing of them left, a saved workflow or team that names one refused with one sentence), and the tools the built-in team profiles get: developer tools, and the Builder's document, data and chart tools with or without the document readers.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The tools are read from the agents roles.build_agent builds; no model or provider is called.
# Connections are simulated (tests/support/team_world.py); the document readers' state is
# set by replacing harness.documents.runtime.preflight.

from __future__ import annotations

import re
from pathlib import Path

import pytest

from harness.agents import roles, spec
from harness.catalog import custom, protocols
from harness.config import ModelSpec
from harness.models import Role
from harness.runtime import agent_profiles as ap
from harness.workflow import builtin_workflows as bw
from harness.workflow import custom_workflows as cw
from tests.support import team_world as tw

ROOT = Path(__file__).resolve().parents[2]
GONE_AGENTS = {"fact-investigator": "Investigator", "data-analyst": "Data analyst"}
GONE_WORKFLOWS = {"investigate": "Investigation", "data-analysis": "Data analysis"}
SENTENCE = ("This workflow uses an agent Haskap no longer has: Investigator. Recreate it with "
            "Designer.")


# The person's connections and saved team.
@pytest.fixture
def team(monkeypatch):
    rts = tw.routes(monkeypatch)
    tw.save_team(rts)
    return rts


# Nothing of the removed agents and workflows is shipped, offered to Haskap, listed
# or ranked; their names are left in the source only in custom.REMOVED (the refusal), and the
# Research & Science category lists its two research workflows only.
def test_the_investigator_and_data_analyst_are_gone(team):
    from harness.runtime import context_strategy, profile_defaults, role_setup
    from harness.ui import team as team_view

    assert set(custom.BUILTIN_IDS) == {"cad-builder", "cad-reviewer", "attacker"}
    assert not set(GONE_AGENTS) & (set(custom.builtin_agents()) | set(ap.BY_ID)
                                   | set(ap.ORDER) | set(profile_defaults.ROLE_ORDER)
                                   | set(role_setup.TIERS) | set(context_strategy.KIND))
    assert not set(GONE_WORKFLOWS) & set(bw.listing())
    handed = spec.custom_set()
    assert not set(GONE_AGENTS) & set(handed["agents"])
    assert not set(GONE_WORKFLOWS) & set(handed["composed"])
    tok = spec._TURN_SET.set(handed)
    try:
        text = spec.workflows_section()
    finally:
        spec._TURN_SET.reset(tok)
    assert not re.search(r"Investigat|Data analys|fact-investigator|data-analyst", text)
    lib = team_view.library()
    research = next(c for c in lib["categories"] if c["id"] == "research")
    assert research["ids"] == ["evidence-research", "computational-research"]
    # The ids and names, in shipped source, docs, scripts and the page: only the refusal.
    # ("Investigation report" is the report of a run that changes nothing, and the Investigator
    # of Research by computation is that workflow's role: other things.)
    pattern = re.compile(r"fact-investigator|data-analyst|data-analysis|\bData analys[ti]"
                         r"|\bInvestigation\b(?! report)|catalog/workflows/investigate")
    found = []
    for top in ("harness", "scripts", "docs", "README.md", "config"):
        base = ROOT / top
        for f in ([base] if base.is_file() else base.rglob("*")):
            # (The catalog's translations repeat the catalog entries' own words, as their
            # manifests do: a data-analysis skill pack is not the removed agent.)
            if f.suffix not in (".py", ".md", ".yaml", ".json", ".html", ".js") \
                    or "__pycache__" in f.parts or "catalog" in f.relative_to(ROOT).parts[2:4]:
                continue
            for n, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
                if pattern.search(line):
                    found.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()}")
    assert [x for x in found if not x.startswith("harness/catalog/custom.py:")] == [], found
    assert all("REMOVED = " in x for x in found), found


# A workflow of the person's (or of Haskap's steps) that names the removed
# Investigator is refused with one sentence that says what to do; so is a saved team whose
# agents name it, when it is checked again before use.
def test_a_saved_workflow_or_team_naming_a_removed_agent_fails_safely(team):
    from harness.workflow import v4

    ap.save("builder", tw.sel(tw.OPENAI_API, tw.GPT2), [], rts=team)
    ap.save("evaluator", tw.sel(tw.ANTHROPIC_API, tw.CLAUDE), [], rts=team)
    body = {"name": "Facts first", "description": "",
            "stages": [{"type": "agent", "id": "s1", "agent": "fact-investigator", "do": "work",
                        "assignment": "Find the facts."},
                       {"type": "agent", "id": "s2", "agent": "evaluator", "do": "review",
                        "of": "s1", "revisions": 1}],
            "settings": {}}
    got = cw.validate(body, config=tw.config(), config_path=tw.CONFIG)
    assert not got["ok"] and [p["message"] for p in got["problems"]
                              if p.get("field") == "stages[0].agent"] == [SENTENCE], got
    good = {**body, "stages": [{**body["stages"][0], "agent": "builder"}, body["stages"][1]]}
    assert cw.validate(good, config=tw.config(), config_path=tw.CONFIG)["ok"]
    params = cw.to_parameters(good, tw.config())
    slot = next(k for k, a in params["agents"].items() if a["profile"] == "builder")
    saved = {**params, "agents": {**params["agents"],
                                  slot: {**params["agents"][slot], "profile": "fact-investigator"}}}
    problems = v4.check_parameters(saved, tw.config(), tw.CONFIG)
    assert SENTENCE in [p.message for p in problems], problems
    assert custom.removed_sentence("builder") == ""


# Returns: The registry names of the tools roles.build_agent gives role's call (no chain
#   active: the role's own built-in profile).
def _tools(role: Role, tmp_path, **kw) -> set[str]:
    return {t.name for t in _agent(role, tmp_path, **kw).tools}


# Returns: The agent roles.build_agent builds for role's call, on a placeholder model.
def _agent(role: Role, tmp_path, **kw):
    from pydantic import BaseModel

    from harness.subscription.plan_role import _placeholder_llm

    class Out(BaseModel):
        answer: str

    work, scratch = tmp_path / "work", tmp_path / "scratch"
    work.mkdir(exist_ok=True)
    scratch.mkdir(exist_ok=True)
    return roles.build_agent(role=role, spec=ModelSpec(model="openai/gpt-5.6-terra",
                                                       api_key_env="OPENAI_API_KEY"),
                             response_schema=Out, usage_id=role.value, llm=_placeholder_llm(),
                             confined=([work], scratch), dev={"command": "pytest -q"}, **kw)


DEV_READ = {"HaskapCodeSearchTool", "HaskapGitHistoryTool"}
RUNNER = "HaskapTestRunTool"
DOCS = {"HaskapDocumentReadTool", "HaskapDataQueryTool", "HaskapChartTool"}


# The built-in team profiles get the developer tools where they help, from their own tool
# lists: the Builder (and a Lead Builder) all three; the Test engineer the test runner (it runs
# the tests it writes anyway); the reviewers, the Evaluator, Documentation and Haskap
# search and history only; the Coordinator (no files at all), Research and a helper none.
def test_built_in_profiles_get_the_developer_tools_where_intended(tmp_path):
    want = {Role.BUILDER: DEV_READ | {RUNNER}, Role.SECURITY_REVIEWER: DEV_READ,
            Role.ARCHITECTURE_REVIEWER: DEV_READ, Role.EVALUATOR: DEV_READ,
            Role.DOCUMENTATION: DEV_READ, Role.SPEC: DEV_READ, Role.SYNTHESIZER: set(),
            Role.TEST_ENGINEER: {RUNNER}, Role.RND_COMPARE: set()}
    for role, dev in want.items():
        got = _tools(role, tmp_path) & (DEV_READ | {RUNNER})
        assert got == dev, (role, got)
    assert _tools(Role.BUILDER, tmp_path, delegation="lead-1") >= DEV_READ | {RUNNER}
    assert not _tools(Role.HELPER, tmp_path, permissions="builder") & (DEV_READ | {RUNNER})
    # The profiles list them, so a page and a copy made from one show and keep them.
    assert {"run_tests", "code_search", "git_history"} <= protocols.capabilities_of("builder")
    assert "run_tests" in protocols.capabilities_of("test-engineer")
    assert "run_tests" not in protocols.capabilities_of("reviewer-security")
    assert {"code_search", "git_history"} <= protocols.capabilities_of("documentation")


# The Builder (and a Lead Builder) gets the document reader, data queries and charts when the
# document readers are ready. Without them it still builds: the reader is left out, and its
# instructions say so in one line; queries and charts, which need no readers, stay. The Task
# Planner gets the reader and queries (for attached files), never charts; no other built-in
# profile gets any of them.
def test_the_builder_gets_the_document_data_and_chart_tools(tmp_path, monkeypatch):
    from harness.documents import runtime

    monkeypatch.setattr(runtime, "preflight", lambda probe=False: {"state": "ready"})
    assert _tools(Role.BUILDER, tmp_path) >= DOCS
    assert _tools(Role.BUILDER, tmp_path, delegation="lead-1") >= DOCS
    ready = _agent(Role.BUILDER, tmp_path).agent_context.system_message_suffix
    assert roles.NO_DOCUMENT_READER not in ready
    for role in (Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER, Role.EVALUATOR,
                 Role.DOCUMENTATION, Role.TEST_ENGINEER, Role.RND_COMPARE):
        assert not _tools(role, tmp_path) & DOCS, role
    assert _tools(Role.SPEC, tmp_path) & DOCS == {"HaskapDocumentReadTool", "HaskapDataQueryTool"}
    assert not _tools(Role.HELPER, tmp_path, permissions="builder") & DOCS

    monkeypatch.setattr(runtime, "preflight", lambda probe=False: {"state": "not_installed"})
    agent = _agent(Role.BUILDER, tmp_path)
    names = {t.name for t in agent.tools}
    assert names & DOCS == {"HaskapDataQueryTool", "HaskapChartTool"}
    assert {"terminal", "HaskapFileEditorTool", RUNNER} <= names, "the Builder still builds"
    assert agent.agent_context.system_message_suffix.endswith(roles.NO_DOCUMENT_READER)
    assert {"read_documents", "query_data", "make_charts"} <= protocols.capabilities_of("builder")
