# tests/journeys/test_evaluator_routes.py
# Purpose: Checks that the Evaluator receives a model and answers on every route, and
#   that it is held to reviewer independence.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Evaluator (Role.EVALUATOR, catalogue profile "evaluator") is the role the
# loop workflows add. It runs here through the production path every loop call
# takes (sdk_stages.run_traced_role under the run's per-agent chain) on each
# connection a person can choose for it: the OpenAI, Anthropic and Kimi Platform
# APIs through the egress proxy, and the ChatGPT plan (pinned Codex), the Claude
# subscription and the GLM Coding Plan (pinned Claude Code), and Kimi Code (the
# pinned Kimi Code CLI), each against its stand-in. On each, only that
# connection's stand-in is asked, the call is recorded on that route and model
# with the Evaluator's role, its answer is the scores it returned, and on the
# APIs it is offered only reading tools and finish. An Evaluator entry of a
# family that produced the work is passed over at the call
# (chain.CANDIDATE_FAMILIES, as for a reviewer), and a team whose Evaluator has
# no model outside the producers' families is refused before Start. Stand-in
# accounts and scripted answers only.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.loop.schemas import EvaluationOut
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

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

SCORES = {"message": "scored", "criteria": [{"id": "clarity", "score": 7.5,
                        "evidence": [{"ref": "README.md:3", "quote": "Run notes add"}],
                        "failing_examples": []}],
          "generic_flags": [],
          "completion": {"claims_done": [], "evidence": ["README.md:3"], "uncertainties": [],
                         "unresolved": []}}
ASK = ("Score README.md against the rubric criterion 'clarity' (0 to 10), with the file "
       "and line each score rests on.")
ROUTES = [pytest.param(r, marks=_runtime_marks(), id=r)
          for r in ("openai", "anthropic", "kimi", *PLANS)]


# Creates a directory with a one-line README.md for the Evaluator to score.
# Returns: Its path.
def _artifact(tmp_path: Path) -> Path:
    d = tmp_path / "artifact"
    d.mkdir()
    (d / "README.md").write_text("# notes\n\nRun notes add <text> to keep a note.\n")
    return d


# Builds a ChainWorld with one "evaluator" agent on the given chain entries, the
# allowance approved and Kimi billing read from the sign-in state.
# Returns: The ChainWorld.
def _world(tmp_path, config, monkeypatch, *entries):
    from harness.subscription import kimi_signin
    from tests.support.chain_world import agent, definition, entry

    w = cw.ChainWorld(tmp_path / "run", config, definition(
        {"evaluator": agent("evaluator", *(entry(r, m) for r, m in entries))},
        allowance=True), monkeypatch)
    w.billing.kimi_via = kimi_signin.via()
    return w


# With the Evaluator alone in its chain on each route, only that stand-in is asked, the
# call is recorded on that route and model, the scores parse as EvaluationOut, and on
# the APIs it is offered only reading tools and finish.
@pytest.mark.parametrize("route", ROUTES)
def test_the_evaluator_receives_a_model_and_answers_on_each_route(
        tmp_path, config, monkeypatch, everything, route):  # noqa: F811
    monkeypatch.setattr(cw, "FINISH_RESEARCH", SCORES)
    w = _world(tmp_path, config, monkeypatch, (route, MODEL_OF[route]))
    before = everything.received()
    out, _ = w.call("evaluator", role=Role.EVALUATOR, schema=EvaluationOut, message=ASK,
                    stage="evaluate", workspace=_artifact(tmp_path))
    assert isinstance(out, EvaluationOut)
    assert [(c.id, c.score) for c in out.criteria] == [("clarity", 7.5)]
    after = everything.received()
    asked = {r for r in after if after[r] != before[r]}
    assert asked == {route}, (before, after)
    assert w.route_calls() == [(route, MODEL_OF[route])]
    started = [e for e in w.events("role_started")]
    assert started and {e.get("role") for e in started} == {"evaluator"}
    if route in ("openai", "anthropic"):
        bodies = [p["body"] for p in everything.apis.posts(route)]
        names = {t["name"] for b in bodies for t in tools_of(b)}
        # Reading tools and its answer only: it changes nothing and asks no helper.
        assert "finish" in names and names <= {"file_editor", "inspect_archive", "finish",
                                               "run_records", "code_search", "git_history"}, names
        assert not names & {"terminal", "delegate", "task_tracker", "think"}, names


# With CANDIDATE_FAMILIES set to Anthropic, the Evaluator's Anthropic entry is never
# asked, its OpenAI entry answers with the Evaluator's instructions and reading tools,
# and the transition record names independence.
def test_an_evaluator_entry_of_a_producers_family_is_passed_over_for_its_own_next_entry(
        tmp_path, config, monkeypatch, apis):  # noqa: F811
    from harness.agents import chain as chain_mod
    from harness.runtime import provider_keys
    from tests.support import provider_standin

    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    provider_keys.save("openai", provider_standin.GOOD["openai"])
    apis.default = {p: {"tool": "finish", "args": SCORES} for p in ("anthropic", "openai")}
    w = _world(tmp_path, config, monkeypatch, ("anthropic", MODEL_OF["anthropic"]),
               ("openai", MODEL_OF["openai"]))
    tok = chain_mod.CANDIDATE_FAMILIES.set(frozenset({"anthropic"}))
    try:
        out, _ = w.call("evaluator", role=Role.EVALUATOR, schema=EvaluationOut, message=ASK,
                        stage="evaluate", workspace=_artifact(tmp_path))
    finally:
        chain_mod.CANDIDATE_FAMILIES.reset(tok)
    assert out.criteria[0].score == 7.5
    assert apis.posts("anthropic") == [], "the producers' family was never asked"
    bodies = [p["body"] for p in apis.posts("openai")]
    assert bodies
    # Its profile's instructions reach the model, and it holds reading tools only.
    assert "EVALUATOR" in json.dumps(bodies[0]) and "You judge work someone else produced" \
        in json.dumps(bodies[0])
    names = {t["name"] for b in bodies for t in tools_of(b)}
    assert "finish" in names and not names & {"terminal", "delegate", "task_tracker", "think"}, \
        names
    assert w.route_calls() == [("openai", MODEL_OF["openai"])]
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"], hop["outcome"]) == ("anthropic", "openai",
                                                                    "switched")
    assert "independence" in repr(hop), hop


# In Refine against a rubric an Evaluator whose only model shares the builder's OpenAI family
# fails the independence check naming the builder; one from another family passes.
def test_a_team_whose_evaluator_shares_every_producers_family_cannot_start(monkeypatch):
    from harness.workflow import v4
    from tests.support import team_world as tw
    from tests.support.team_world import (
        ANTHROPIC_API,
        CLAUDE,
        GPT,
        GPT2,
        OPENAI_API,
        sel,
    )

    rts = tw.routes(monkeypatch)
    ids = ["quality-refinement", "independent-review"]
    tw.save_team(rts, evaluator=[sel(OPENAI_API, GPT2)])
    cfg = tw.config()
    found = v4.check_parameters(v4.build_parameters(cfg, ids), cfg, tw.CONFIG)
    bad = [p for p in found if p.path == "parameters.agents.evaluator.chain"]
    assert bad and bad[0].code == "reviewer_independence", [(p.path, p.message) for p in found]
    assert "Builder (OpenAI)" in bad[0].message and "who produce the work it judges" in bad[0].message
    tw.save_team(rts, evaluator=[sel(ANTHROPIC_API, CLAUDE)], builder=[sel(OPENAI_API, GPT)])
    found = v4.check_parameters(v4.build_parameters(cfg, ids), cfg, tw.CONFIG)
    assert not [p for p in found if p.path.startswith("parameters.agents.evaluator")], \
        [(p.path, p.message) for p in found]


# The Evaluator's API path is built with RefuseCondensation, so its evidence is never
# condensed.
def test_the_evaluators_context_is_never_summarised_away():
    from harness.agents import roles
    from harness.config import ModelSpec
    from harness.review.masking import RefuseCondensation

    spec = ModelSpec(model="openai/gpt-5.6-sol", api_key_env="OPENAI_API_KEY")
    assert isinstance(roles._condenser_for(Role.EVALUATOR, spec), RefuseCondensation)
