# tests/journeys/test_documentation_routes.py
# Purpose: Checks the Documentation role on every route, its independence from reviewers
#   and the Evaluator, its profile in the recommended setup and in new plans, and the
#   one authoring policy every writing role is given.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/journeys/test_terminal_network_record.py imports its _copy, _world and given.
#
# The role runs through the production path every call takes
# (sdk_stages.run_traced_role under the run's per-agent chain) on each
# connection a person can choose for it: the OpenAI, Anthropic and Kimi Platform
# APIs through the egress proxy, the ChatGPT plan (pinned Codex), the Claude
# subscription and the GLM Coding Plan (pinned Claude Code), and Kimi Code (the
# pinned Kimi Code CLI), each against its stand-in. On each, only that
# connection's stand-in is asked, the call is recorded on that route and model,
# and the answer is the role's schema. On the APIs the request carries the
# role's instructions, the authoring policy and the tools of a role that acts (a
# terminal and a file editor; the Markdown path guard is checked in
# tests/execution/test_documentation_role.py), never delegate. Stand-in
# accounts and scripted answers only.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.agents import prompts
from harness.agents.schemas import DocumentationOut
from harness.models import Role
from tests.delegation.test_delegation_routes import tools_of
from tests.journeys.test_prelive_routes import (  # noqa: F401 - fixtures used by name
    MODEL_OF,
    PAID,
    PLANS,
    _runtime_marks,
    apis,
    coding,
    everything,
    kimi_api,
)
from tests.support import chain_world as cw
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

ANSWER = {"message": "documented", "files": [{"path": "README.md", "change": "updated",
                                              "reason": "the new --tag option"}],
          "statements": [{"file": "README.md", "statement": "notes add takes --tag",
                          "source": "notes.py:12"}],
          "checks": [{"check": "command", "target": "python notes.py add x --tag y",
                      "result": "passed", "note": "printed added"}],
          "unchanged_because": "", "uncertainties": [], "outside_docs": []}
ASK = ("Update README.md for the new --tag option of `notes add` (notes.py:12). Only Markdown "
       "files you change are kept.")
ROUTES = [pytest.param(r, marks=_runtime_marks(), id=r)
          for r in ("openai", "anthropic", "kimi", *PLANS)]


# Creates a small notes project (README.md and notes.py) for the role's workspace.
# Returns: Its directory.
def _copy(tmp_path: Path) -> Path:
    d = tmp_path / "copy"
    d.mkdir()
    (d / "README.md").write_text("# notes\n\nRun `python notes.py add <text>`.\n")
    (d / "notes.py").write_text("import sys\n\n\ndef add(text, tag=None):\n    print('added')\n")
    return d


# Builds a ChainWorld whose definition has one agent with the given profile and chain
# entries, with the allowance approved and Kimi billing read from the sign-in state.
# Returns: The ChainWorld.
def _world(tmp_path, config, monkeypatch, agent_id, profile, *entries):
    from harness.subscription import kimi_signin
    from tests.support.chain_world import agent, definition, entry

    w = cw.ChainWorld(tmp_path / "run", config, definition(
        {agent_id: agent(profile, *(entry(r, m) for r, m in entries))}, allowance=True),
        monkeypatch)
    w.billing.kimi_via = kimi_signin.via()
    return w


# Function-scoped fixture: records the network argument of every terminal environment
# built during the call.
# Returns: The list of network values.
@pytest.fixture
def given(monkeypatch):
    from harness.agents import confined_tools

    seen: list[str] = []
    real = confined_tools.terminal_env

    # Records the network and builds the real terminal environment.
    def spy(writable, scratch, network="open"):
        seen.append(network)
        return real(writable, scratch, network)

    monkeypatch.setattr(confined_tools, "terminal_env", spy)
    return seen


# On each route only that route's stand-in is asked, the answer parses as
# DocumentationOut, the terminal has no network, and on the APIs the request offers
# terminal and file_editor without delegate and carries the authoring policy.
@pytest.mark.parametrize("route", ROUTES)
def test_the_documentation_role_receives_a_model_and_answers_on_each_route(
        tmp_path, config, monkeypatch, everything, given, route):  # noqa: F811
    monkeypatch.setattr(cw, "FINISH_RESEARCH", ANSWER)
    w = _world(tmp_path, config, monkeypatch, "documentation", "documentation",
               (route, MODEL_OF[route]))
    before = everything.received()
    out, _ = w.call("documentation", role=Role.DOCUMENTATION, schema=DocumentationOut,
                    message=ASK, stage="document", workspace=_copy(tmp_path))
    assert isinstance(out, DocumentationOut)
    assert [f.path for f in out.files] == ["README.md"] and out.checks[0].result == "passed"
    after = everything.received()
    assert {r for r in after if after[r] != before[r]} == {route}, (before, after)
    assert w.route_calls() == [(route, MODEL_OF[route])]
    started = w.events("role_started")
    assert [(e["role"], e["terminal_network"], e["terminal_hosts"]) for e in started] == [
        ("documentation", "none", [])]
    assert given and set(given) == {"none"}, given
    if route in ("openai", "anthropic"):
        bodies = [p["body"] for p in everything.apis.posts(route)]
        names = {t["name"] for b in bodies for t in tools_of(b)}
        assert "finish" in names and {"terminal", "file_editor"} <= names, names
        assert "delegate" not in names, names
        sent = json.dumps(bodies[0])
        assert "DOCUMENTATION" in sent and "Derive every statement" in sent
        assert "AUTHORING POLICY" in sent and "STE100 baseline" in sent


# ------------------------------------------------------------------ the authoring policy

# On the API path the builder, the test engineer and a helper each receive
# prompts.AUTHORING_POLICY word for word in the request.
@pytest.mark.parametrize("role,schema,answer", [
    (Role.BUILDER, "BuilderOut", {"message": "done", "implemented": True, "no_change_needed": False,
                                  "what_changed": "x", "test_added": "t"}),
    (Role.TEST_ENGINEER, "AcceptanceTestsOut", {"message": "done", "tests": [], "untestable": []}),
    (Role.HELPER, "HelperOut", {"message": "done", "report": "done"}),
])
def test_the_authoring_policy_reaches_every_role_that_writes_code(
        tmp_path, config, monkeypatch, apis, role, schema, answer):  # noqa: F811
    from harness.agents import schemas as S
    from harness.runtime import provider_keys
    from tests.support import provider_standin

    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    apis.default = {"anthropic": {"tool": "finish", "args": answer}}
    profile = {Role.BUILDER: "builder", Role.TEST_ENGINEER: "test-engineer",
               Role.HELPER: "builder-helper"}[role]
    w = _world(tmp_path, config, monkeypatch, profile, profile,
               ("anthropic", MODEL_OF["anthropic"]))
    w.call(profile, role=role, schema=getattr(S, schema), message="Do the part.",
           stage={Role.BUILDER: "build", Role.TEST_ENGINEER: "test_design"}.get(role, "build"),
           workspace=_copy(tmp_path))
    sent = json.dumps([p["body"] for p in apis.posts("anthropic")])
    assert json.dumps(prompts.AUTHORING_POLICY)[1:-1] in sent


# Every writing role's system prompt holds the authoring policy exactly once (the lead
# builder's too), no judge's does, and the policy holds each required rule.
def test_one_policy_text_for_every_writer_and_none_for_judges():
    from harness import catalog

    lead = catalog.catalog().variants["lead-builder"].instructions
    for role in (Role.BUILDER, Role.TEST_ENGINEER, Role.HELPER, Role.DOCUMENTATION):
        assert prompts.system_prompt(role).count(prompts.AUTHORING_POLICY) == 1, role
    assert prompts.AUTHORING_POLICY in prompts.system_prompt(Role.BUILDER, addition=lead)
    for role in (Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER, Role.EVALUATOR,
                 Role.SYNTHESIZER, Role.SPEC):
        assert "AUTHORING POLICY" not in prompts.system_prompt(role), role
    # The rules the authoring policy must state, all in the one text.
    for words in ("user's instructions in the task come first", "license headers",
                  "# <repository-relative path of the file>", "Used by:",
                  "if run2.py imports run.py, run.py's header says", '"unknown"',
                  "never invent one", "valid comment syntax", "existing docstring",
                  "No unrelated mass rewrites", "ASD-STE100", "glossary",
                  "commands, identifiers, quotations and code blocks",
                  "never say it is verified STE100 compliant"):
        assert words in prompts.AUTHORING_POLICY, words


# ------------------------------------------------------------------ independence

# A candidate with a Documentation contributor counts its family among the authors, so
# select_reviewer_models avoids that family and raises BlindnessError when only it is
# left.
def test_the_documentation_roles_family_counts_among_the_candidates_authors():
    from harness.config import ModelSpec
    from harness.models import BuildResult, Diff, SuiteResults
    from harness.review import blind

    b = BuildResult(builder_id="b", approach_id="a", branch="x", model="openai/gpt-5.6-terra",
                    family="openai", diff=Diff(patch="", files=(), lines_changed=0),
                    test_results=SuiteResults(passed=True, command="pytest", summary=""),
                    worktree_path="/tmp/x",
                    contributors=(("documentation", "anthropic/claude-sonnet-5", "anthropic",
                                   "claude-code"),))
    assert b.authoring_families == {"openai", "anthropic"}
    pool = [ModelSpec(model="anthropic/claude-opus-5", api_key_env="A"),
            ModelSpec(model="kimi/kimi-k3", api_key_env="K")]

    # Reviewer configuration with both pool models.
    class Cfg:
        security_reviewers = pool
        architecture_reviewers = pool

    chosen = blind.select_reviewer_models(build=b, config=Cfg())
    assert {s.model for s in chosen.values()} == {"kimi/kimi-k3"}
    with pytest.raises(blind.BlindnessError):
        # Reviewer configuration with only the Documentation family's model.
        class Only:
            security_reviewers = pool[:1]
            architecture_reviewers = pool[:1]
        blind.select_reviewer_models(build=b, config=Only())


# The loop engine's producer families include the Documentation contributor's family, so
# the Evaluator may not share it.
def test_a_loop_evaluator_is_held_outside_the_documentation_roles_family():
    from types import SimpleNamespace

    from harness.loop.calls import BuildOutcome
    from harness.loop.engine import Engine
    from harness.models import BuildResult, Diff, SuiteResults

    b = BuildResult(builder_id="b", approach_id="a", branch="x", model="openai/gpt-5.6-terra",
                    family="openai", diff=Diff(patch="", files=(), lines_changed=0),
                    test_results=SuiteResults(passed=True, command="pytest", summary=""),
                    worktree_path="/tmp/x",
                    contributors=(("documentation", "anthropic/claude-sonnet-5", "anthropic",
                                   "claude-code"),))
    e = Engine.__new__(Engine)
    e.doc = {"candidates": [{"model": "openai/gpt-5.6-terra"}], "attempts": []}
    e.phase = SimpleNamespace(roles={})
    e.builds = {"c1": BuildOutcome(candidate_id="c1", commit="abc", build=b)}
    assert set(e._producer_families()) == {"openai", "anthropic"}


# A Documentation role on the reviewers' family makes both reviewers fail the
# independence check and their status, naming Documentation; on the builders' family the
# team passes.
def test_a_team_whose_reviewers_share_the_documentation_roles_family_cannot_start(monkeypatch):
    from harness.workflow import v4
    from tests.support import team_world as tw
    from tests.support.team_world import ANTHROPIC_API, CLAUDE, GPT2, OPENAI_API, sel

    rts = tw.routes(monkeypatch)
    ids = ["implement", "independent-review"]
    tw.save_team(rts, documentation=[sel(ANTHROPIC_API, CLAUDE)])
    cfg = tw.config()
    found = v4.check_parameters(v4.build_parameters(cfg, ids), cfg, tw.CONFIG)
    bad = [p for p in found if p.code == "reviewer_independence"]
    assert {p.path for p in bad} == {"parameters.agents.security-reviewer.chain",
                                     "parameters.agents.design-reviewer.chain"}, \
        [(p.path, p.message) for p in found]
    assert all("Documentation (Anthropic)" in p.message for p in bad), [p.message for p in bad]
    # The status each page shows says the same, naming the Documentation role.
    from harness.workflow import agents as wa

    st = wa.statuses(v4.build_parameters(cfg, ids), rts)
    for rid in ("security-reviewer", "design-reviewer"):
        assert not st[rid]["available"], st[rid]
        assert "Documentation" in json.dumps(st[rid]), st[rid]
    tw.save_team(rts, documentation=[sel(OPENAI_API, GPT2)])
    found = v4.check_parameters(v4.build_parameters(cfg, ids), cfg, tw.CONFIG)
    assert not [p for p in found if p.code == "reviewer_independence"], \
        [(p.path, p.message) for p in found]
    st = wa.statuses(v4.build_parameters(cfg, ids), rts)
    assert st["security-reviewer"]["available"] and st["design-reviewer"]["available"]


# ------------------------------------------------------------------ the recommended setup

# Returns: An available subscription recommend.Option with tool-call and vision
#   capabilities.
def _opt(route, model, family):
    from harness.runtime.recommend import Option

    return Option(route=route, model=model, family=family, billing="subscription",
                  caps=frozenset({"tool_calls", "vision"}), available=True)


# With two subscriptions the recommended setup gives Documentation a model of the
# writers' families, never the reviewers'.
def test_the_recommended_setup_includes_documentation_on_the_builders_side():
    from harness.runtime import profile_defaults as pd
    from harness.runtime.agent_profiles import PROFILES

    opts = [_opt("claude-code", "anthropic/claude-sonnet-5-5", "anthropic"),
            _opt("claude-code", "anthropic/claude-opus-5-5", "anthropic"),
            _opt("chatgpt", "openai/gpt-6.1-sol", "openai"),
            _opt("chatgpt", "openai/gpt-6-luna", "openai")]
    seats = pd.profile_seats({})
    out = pd.propose(seats, {p.id: opts for p in PROFILES})
    by = {a["profile"]: a for a in out["agents"]}
    doc = by["documentation"]
    assert doc["proposed"], doc
    writers, reviewers = out["families"]["writers"], out["families"]["reviewers"]
    fam = {"anthropic/": "anthropic", "openai/": "openai"}
    got = {next(f for k, f in fam.items() if e["model"].startswith(k)) for e in doc["proposed"]}
    assert got <= set(writers) and not got & set(reviewers), (doc, writers, reviewers)
    assert by["builder"]["proposed"][0]["model"].split("/")[0] in writers


# ------------------------------------------------------------------ the plan

# Implementation, Delegated implementation and Long-horizon project compile with a
# conditional Documentation slot run after each build and before its checks, and a new
# setup without the role is refused.
def test_a_new_plan_has_the_documentation_step_between_the_build_and_its_tests(monkeypatch):
    from harness.workflow import blueprints, v4
    from harness.workflow import definition as wf
    from tests.support import team_world as tw

    tw.routes(monkeypatch)
    tw.save_team(tw.routes(monkeypatch))
    cfg = tw.config()

    # Returns: The validated canonical definition for the workflow ids.
    def defn(ids):
        return wf.validate(v4.canonical(v4.build_parameters(cfg, ids), cfg, tw.CONFIG),
                           cfg, tw.CONFIG)

    for ids in (["implement", "independent-review"], ["implement-delegated", "independent-review"]):
        if ids[0] == "implement-delegated":
            from tests.support.team_world import GPT, OPENAI_API, sel
            tw.save_team(tw.routes(monkeypatch), lead_builder=[sel(OPENAI_API, GPT)],
                         builder_helper=[sel(OPENAI_API, GPT)])
        d = defn(ids)
        steps = {s["id"]: s for s in d["steps"]}
        assert steps["document"]["after"] == ["build"] and steps["document"]["within"] == "rounds"
        assert steps["checks"]["after"] == ["document"]
        slot = next(s for s in d["slots"] if s["id"] == "documentation")
        # Made by this build's compiler (revision 10 added the role; later ones keep it).
        assert slot["part"] == "conditional" and \
            d["stack"]["plan"]["compiler"] == blueprints.COMPILER >= 10
    # A new setup cannot leave the role out: a team without it is one an
    # earlier build approved, never a new plan.
    p = v4.build_parameters(cfg, ["implement", "independent-review"])
    p["agents"].pop("documentation")
    (p.get("models") or {}).pop("documentation", None)   # as a team saved before the role
    found = v4.check_parameters(p, cfg, tw.CONFIG)
    assert [x.path for x in found if "documentation" in x.path] == \
        ["parameters.agents.documentation"], [(x.path, x.message) for x in found]
    lh = defn(["long-horizon", "independent-review"])
    [phase] = [p for p in lh["stack"]["plan"]["phases"] if p["blueprint"] == "long-horizon"]
    assert {r["key"]: r["slots"] for r in phase["roles"]}["documentation"] == ["documentation"]
