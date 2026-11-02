# tests/planning/test_workflow_definition.py
# Purpose: Checks strict validation of a coding/pipeline workflow definition and its compilation
#   into the executor's settings.
# Used by: pytest (scripts/run_tests.py collects it); its CONFIG path is also imported by
#   tests/execution/test_launch_contract.py.
# A definition (version 4: a stack of workflow blueprints and its agents' chains) is validated by
# harness.workflow.definition, the authoritative validator (the browser's feedback is not). The
# shared validation cases in tests/fixtures/workflow_cases.json are edits of a blueprint stack's
# default definition.

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from harness.config import load_config
from harness.workflow import agents, v4
from harness.workflow import definition as wf

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
CASES = json.loads((ROOT / "tests/fixtures/workflow_cases.json").read_text())["cases"]


# Provides the trial mode's pipeline settings from config/pipeline.yaml (module-scoped).
@pytest.fixture(scope="module")
def trial():
    return load_config(CONFIG, mode="trial")


# Applies a case's edit operations ("set", "del", "append" at a key path) to a deep copy of doc.
# Returns: The edited copy.
def _apply(doc, ops):
    doc = copy.deepcopy(doc)
    for op, path, *value in ops:
        parent = doc
        for key in path[:-1]:
            parent = parent[key]
        if op == "set":
            parent[path[-1]] = value[0]
        elif op == "del":
            del parent[path[-1]]
        elif op == "append":
            parent[path[-1]].append(value[0])
    return doc


# Returns: v with every dict's keys in reverse order (recursively), to show key order is ignored.
def _reordered(v):
    if isinstance(v, dict):
        return {k: _reordered(v[k]) for k in reversed(list(v))}
    if isinstance(v, list):
        return [_reordered(x) for x in v]
    return v


# Each shared case: a valid definition validates to itself; an invalid one is refused with a
# problem at the case's expected path.
@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_shared_cases(trial, case):
    doc = case["whole"] if "whole" in case else _apply(
        wf.default_definition(trial, CONFIG, case.get("stack")), case["ops"])
    if case.get("reorder"):
        doc = _reordered(doc)
    if case.get("ok"):
        resolved = wf.validate(doc, trial, CONFIG)
        assert resolved == json.loads(json.dumps(doc)), "the saved definition is the submitted one"
        return
    with pytest.raises(wf.WorkflowError) as err:
        wf.validate(doc, trial, CONFIG)
    paths = [p.path for p in err.value.problems]
    assert case["error"] in paths, (case["error"], [str(p) for p in err.value.problems])


# Malformed definitions (wrong types, earlier versions, broken stacks) raise WorkflowError.
@pytest.mark.parametrize("junk", [None, [], "definition", 3, True, {"parameters": []},
                                  {"id": "coding/pipeline", "version": 1, "mode": "trial",
                                   "parameters": {"models": {"research": None}}},
                                  {"id": "coding/pipeline", "version": 2, "mode": "trial",
                                   "parameters": {"template": "focused-change"}},
                                  {"id": "coding/pipeline", "version": 4, "mode": "trial",
                                   "parameters": {"stack": "prepare",
                                                  "agents": {"research": None}}},
                                  {"id": "coding/pipeline", "version": 4, "mode": "trial",
                                   "parameters": {"stack": [None, {}],
                                                  "agents": {}}}])
def test_malformed_input_is_an_answer_never_a_crash(trial, junk):
    with pytest.raises(wf.WorkflowError):
        wf.validate(junk, trial, CONFIG)


# The default stack's definition compiles to the trial mode's settings except the decided
# changes: work may spend the run allowance less its 10% reserve (held back to reach a
# checkpoint), each reviewer pool's fallbacks become its chain's backups in the same order, and
# the stack has one builder, the first one configured (two builders of different families would
# leave no reviewer outside both in a two-family pool).
def test_the_default_definition_compiles_to_the_mode_unchanged(trial):
    compiled = wf.compile_config(wf.validate(wf.default_definition(trial, CONFIG), trial, CONFIG),
                                 trial, CONFIG)
    assert compiled.budget.run_usd == round(trial.budget.run_usd * 0.9, 2)
    pools = ("security_reviewers", "architecture_reviewers")
    for pool in pools:
        assert [s.model for s in getattr(compiled, pool)] == [
            m for s in getattr(trial, pool) for m in (s.model, *s.fallbacks)]
    assert compiled.builders == trial.builders[:1]
    assert compiled.model_copy(update={
        "budget": trial.budget, "builders": trial.builders,
        "review_communication": trial.review_communication,
        "effective_agent_settings": trial.effective_agent_settings,
        **{p: getattr(trial, p) for p in pools}}) == trial


# A chosen builder model, max_rounds and the run allowance reach the compiled settings; stage
# budgets stay the mode's, plus the Documentation role's own share.
def test_the_parameters_reach_the_executors_settings(trial):
    case = next(c for c in CASES if c["name"].startswith("valid: one"))
    p = _apply(wf.default_definition(trial, CONFIG, case["stack"]), case["ops"])["parameters"]
    p["agents"]["builder-a"]["chain"] = [{"route": "openai", "model": "openai/gpt-5.6-terra"}]
    p["max_rounds"] = 1
    doc = v4.canonical(agents.derive(p), trial, CONFIG)
    compiled = wf.compile_config(wf.validate(doc, trial, CONFIG), trial, CONFIG)
    assert [b.llm.model for b in compiled.builders] == ["openai/gpt-5.6-terra"]
    assert compiled.builders[0] == next(b for b in trial.builders if b.llm.model == "openai/gpt-5.6-terra"), \
        "a choice brings the committed settings it was validated with"
    assert compiled.max_rounds == 1 and compiled.budget.run_usd == 2.7, "$3 less its reserve"
    assert {k: v for k, v in compiled.budget.stage_usd.items() if k in trial.budget.stage_usd} \
        == trial.budget.stage_usd, "stage budgets stay the mode's"
    assert set(compiled.budget.stage_usd) - set(trial.budget.stage_usd) == {"document"}, \
        "beside them, the Documentation role's own share"
    assert [s.model for s in compiled.security_reviewers] == [
        m for s in trial.security_reviewers for m in (s.model, *s.fallbacks)]


# With on_threshold "stop" no reserve is held back: the whole allowance is for work.
def test_a_stop_at_the_threshold_keeps_the_whole_allowance_for_work(trial):
    p = {**wf.default_definition(trial, CONFIG)["parameters"], "on_threshold": "stop"}
    d = v4.resolve_parameters(p, trial, CONFIG)
    assert d["budget"]["reserve_usd"] == 0 and d["budget"]["working_usd"] == p["run_usd"]
    assert wf.compile_config(d, trial, CONFIG).budget.run_usd == p["run_usd"]


# Two builders on the same model compile with distinct ids.
def test_two_builders_on_one_model_keep_distinct_ids(trial):
    p = wf.default_definition(trial, CONFIG)["parameters"]
    p["builders"] = 2
    p["agents"]["builder-b"] = json.loads(json.dumps(p["agents"]["builder-a"]))
    doc = v4.resolve_parameters(agents.derive(p), trial, CONFIG)
    compiled = wf.compile_config(wf.validate(doc, trial, CONFIG), trial, CONFIG)
    ids = [b.id for b in compiled.builders]
    assert len(set(ids)) == 2


# A builder whose family every reviewer shares is refused at compile time.
def test_a_builder_no_reviewer_family_could_review_blind_is_refused(trial):
    one_family = trial.model_copy(update={
        "security_reviewers": tuple(m for m in trial.security_reviewers if "anthropic" in m.model)})
    doc = wf.default_definition(one_family, CONFIG)
    with pytest.raises(wf.WorkflowError, match="shares a model family with Builder"):
        wf.compile_config(wf.validate(doc, one_family, CONFIG), one_family, CONFIG)


# A definition is saved once by its digest: saving it again returns the same digest, a different
# one raises FileExistsError, and load_saved returns it (None for a run without one).
def test_the_saved_definition_is_written_once(tmp_path, trial):
    d = wf.default_definition(trial, CONFIG)
    sha = wf.save(tmp_path, d)
    assert sha == wf.sha256(d)
    assert wf.save(tmp_path, d) == sha, "the same definition again is the same record"
    other = copy.deepcopy(d)
    other["parameters"]["max_rounds"] = 1
    with pytest.raises(FileExistsError):
        wf.save(tmp_path, other)
    assert wf.load_saved(tmp_path) == d
    assert wf.load_saved(tmp_path / "missing") is None


# A definition resolved before a change to max_iterations_per_agent or max_diff_lines is refused,
# naming settings.sha256, because it would run with settings it does not record.
@pytest.mark.parametrize(("old", "new"), [
    ("max_iterations_per_agent: 40", "max_iterations_per_agent: 50"),
    ("max_diff_lines: 800", "max_diff_lines: 810"),
])
def test_a_definition_is_bound_to_the_settings_it_was_resolved_with(tmp_path, old, new):
    import shutil

    shutil.copytree(ROOT / "config", tmp_path / "config")
    path = tmp_path / "config" / "pipeline.yaml"
    d = wf.default_definition(load_config(path, mode="trial"), path)
    path.write_text(path.read_text().replace(old, new))
    with pytest.raises(wf.WorkflowError) as err:
        wf.validate(d, load_config(path, mode="trial"), path)
    assert [p.path for p in err.value.problems] == ["settings.sha256"]


# The settings digest ignores relocated paths (repo_path, worktree_root) and changes with any
# other setting.
def test_the_settings_digest_leaves_out_only_the_relocated_paths(trial):
    moved = trial.model_copy(update={"repo_path": Path("/elsewhere"),
                                     "worktree_root": Path("/elsewhere/wt")})
    p = wf.default_definition(trial, CONFIG)["parameters"]
    assert v4.settings_sha256(p, moved, CONFIG) == v4.settings_sha256(p, trial, CONFIG)
    changed = trial.model_copy(update={"max_iterations_per_agent": trial.max_iterations_per_agent + 1})
    assert v4.settings_sha256(p, changed, CONFIG) != v4.settings_sha256(p, trial, CONFIG)


# A model with no known price cannot be put in a team: $0 is not a price.
def test_a_model_without_a_known_price_is_refused_before_start(trial, monkeypatch):
    from harness.record import prices

    real = prices.price_of
    monkeypatch.setattr(prices, "price_of", lambda m: None if m == "openai/gpt-5.6-terra" else real(m))
    p = wf.default_definition(trial, CONFIG)["parameters"]
    p["agents"]["research"]["chain"] = [{"route": "openai", "model": "openai/gpt-5.6-terra"}]
    with pytest.raises(wf.WorkflowError) as err:
        v4.resolve_parameters(p, trial, CONFIG)
    assert any(x.path == "parameters.agents.research.chain" and "no price is known" in x.message
               for x in err.value.problems), err.value.problems


# A role a composed/custom-steps workflow's own parameters never name (its steps use other
# profiles) still runs on whatever model compile_config gave that role from the base
# configuration (harness.cli's "research" rnd_compare role for a Test security workflow
# with no "read" step, reproducing run-62795fd6b1e5 and run-f253018562ee: two differently
# shaped definitions, neither naming "research", that both tried to dispatch rnd_compare on
# config/agents.yaml's model and both failed admission with "no price is known" because
# wf4.routable() -- reading only the definition's own parameters -- never saw it).
# v4.priced_models() must cover that model too, by joining in the compiled configuration's
# own role models; v4.routable() alone (the old, incomplete behaviour) must not.
def test_priced_models_covers_a_role_the_definitions_own_parameters_leave_unset(trial):
    from harness.models import Role

    marker = "test-probe/unique-marker-model"
    compiled = trial.model_copy(update={"roles": {
        **trial.roles,
        Role.RND_COMPARE: trial.roles[Role.RND_COMPARE].model_copy(
            update={"model": marker, "fallbacks": ()}),
    }})
    p = wf.default_definition(trial, CONFIG)["parameters"]
    del p["models"]["research"]
    del p["agents"]["research"]
    # The gap: routable() reads only the definition's own parameters, so a role the
    # parameters never name is invisible to it, however the compiled config dispatches it.
    assert marker not in v4.routable(p, CONFIG)
    # The fix: priced_models() also covers the compiled configuration's own roles.
    assert marker in v4.priced_models(p, compiled, CONFIG)


# A definition's own self-recorded settings.prices_sha256 (what canonical() saves to
# workflow.json at a fresh Start, prices_sha256="") must be the digest of what the run's real
# admission pin (harness.cli._run_prepared_in, priced_models() on the COMPILED configuration)
# actually prices at round 0. Before the fix, canonical() priced the round-0 digest against
# the un-compiled input config -- whose builders and both reviewer pools still hold config's
# own bare CLI defaults (every catalog model in a fallback chain), not this definition's
# one-model-each choices, since compile_config() has not run yet. A single-model-chain team
# (one connection per agent, as a disconnect/reconnect test uses) exposes the gap that a
# full-fallback-chain team hides; a run built from it recorded a wider digest than its own
# pin, and every resume of it then refused to start: "settings.prices_sha256: the prices in
# config/prices.yaml have changed", even though nothing about the price table changed
# (reproduces tests/execution/test_resume_reconnect_run.py and
# test_resume_settled_agents_run.py).
def test_a_definitions_own_prices_digest_matches_what_admission_actually_pins(trial):
    from harness.record import prices as prices_mod

    claude = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
    openai = {"route": "openai", "model": "openai/gpt-5.6-terra"}
    p = v4.build_parameters(trial, builders=1)
    for slot, a in p["agents"].items():
        a["chain"] = [claude if slot in ("design-reviewer", "security-reviewer") else openai]
    p["allowance_approved"] = True
    assert not v4.check_parameters(p, trial, CONFIG)
    built = v4.canonical(p, trial, CONFIG)
    # What harness.cli._run_prepared_in actually pins at Start: priced_models() on the
    # configuration compiled for this definition (never the bare input config).
    compiled = v4.compile_config(built, trial, CONFIG)
    pinned = prices_mod.digest(v4.priced_models(p, compiled, CONFIG))
    assert built["settings"]["prices_sha256"] == pinned


# A call's cost is its tokens at the price table's prices, whatever the SDK reported; tokens on an
# unpriced model raise RuntimeError, and no tokens cost nothing.
def test_a_call_that_used_tokens_is_never_charged_nothing(monkeypatch):
    from harness.agents import sdk_stages
    from harness.agents.sdk_stages import calculated_cost

    monkeypatch.setattr(sdk_stages, "usage_of", lambda c: (0.0, 1_000_000, 0))
    assert calculated_cost(None, None, "anthropic/claude-sonnet-5")[0] == pytest.approx(2.0)
    monkeypatch.setattr(sdk_stages, "usage_of", lambda c: (0.42, 10, 10))
    assert calculated_cost(None, None, "anthropic/claude-sonnet-5")[0] == pytest.approx(
        (10 * 2.0 + 10 * 10.0) / 1e6), "a reported cost is not what is charged"
    monkeypatch.setattr(sdk_stages, "usage_of", lambda c: (0.0, 0, 0))
    assert calculated_cost(None, None, "acme/unknown")[0] == 0.0, "no tokens, nothing to charge"
    monkeypatch.setattr(sdk_stages, "usage_of", lambda c: (0.0, 5, 5))
    with pytest.raises(RuntimeError, match="no price is known"):
        calculated_cost(None, None, "acme/unknown")
