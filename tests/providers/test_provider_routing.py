# tests/providers/test_provider_routing.py
# Purpose: Checks the example configuration's builders and reviewers against the
#   family-separation rule, and the parameters and keys it routes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Two independent labs, one builder each. Provider and training family coincide
# here, so the rule is exact rather than a judgement about lineage: no reviewer
# shares its builder's family. The two reviewers of a candidate come from the
# one remaining lab and so share each other's family; that is the rule as
# implemented in select_reviewer_models. It prevents a family reviewing its own
# work; it does not provide two independent opinions (the negative-control
# samefam arm measured correlated verdicts, 32/32 agreement against 50/59, with
# identical detection on every shape).

from __future__ import annotations

import pytest

from harness.agents.roles import credential_env_names, env_is_ready, unsupported_params
from harness.config import ModelSpec, load_config
from harness.models import BuildResult, Diff, Role, SuiteResults
from harness.review.blind import BlindnessError, select_reviewer_models
from harness.review.families import FamilySeparationError, model_family
from harness.review.masking import window_for

CONFIG = "config/example-scratch.yaml"


# Provides config/example-scratch.yaml loaded once per module.
@pytest.fixture(scope="module")
def config():
    return load_config(CONFIG)


# Returns an empty BuildResult for the builder, carrying its model and family.
def _probe(builder) -> BuildResult:
    return BuildResult(
        builder_id=builder.id, approach_id="p", branch="br",
        model=builder.llm.model, family=model_family(builder.llm.model),
        diff=Diff(patch="", files=(), lines_changed=0),
        test_results=SuiteResults(passed=True, command="", summary=""),
        worktree_path="",
    )


# The configuration has one builder per lab (Anthropic and OpenAI), no lab
# twice: a third builder would only be a second sample from a lab already
# present.
def test_one_builder_per_lab_and_no_lab_twice(config):
    families = [model_family(b.llm.model) for b in config.builders]
    assert sorted(families) == ["anthropic", "openai"]
    assert len(families) == len(set(families)), "a lab builds twice"


# For every builder, the chosen reviewers come from every family except the
# builder's.
def test_no_reviewer_ever_shares_its_builders_lab(config):
    all_families = {model_family(b.llm.model) for b in config.builders}
    for builder in config.builders:
        builder_family = model_family(builder.llm.model)
        chosen = select_reviewer_models(build=_probe(builder), config=config)
        families = {model_family(s.model) for s in chosen.values()}

        assert builder_family not in families, (
            f"a reviewer shares {builder_family!r} with the builder"
        )
        assert families == all_families - {builder_family}


# Both reviewers of a candidate share one family. On a two-lab pool this is
# unavoidable; if a third lab is added this test fails, the signal to require
# reviewers from two different families again.
def test_both_reviewers_share_a_lab_and_that_is_the_rule(config):
    for builder in config.builders:
        chosen = select_reviewer_models(build=_probe(builder), config=config)
        families = {model_family(s.model) for s in chosen.values()}
        assert len(families) == 1, (
            "two labs are available for review; the stronger rule is now "
            "affordable again")


# A reviewer pool offering only the builder's own lab is refused with
# BlindnessError or FamilySeparationError.
def test_a_pool_offering_only_the_builders_own_lab_is_refused(config):
    anthropic_builder = next(
        b for b in config.builders if model_family(b.llm.model) == "anthropic"
    )
    bad = config.model_copy(
        update={
            "security_reviewers": (
                ModelSpec(model="anthropic/claude-sonnet-5",
                          api_key_env="ANTHROPIC_API_KEY"),
            )
        }
    )
    with pytest.raises((BlindnessError, FamilySeparationError)):
        select_reviewer_models(build=_probe(anthropic_builder), config=bad)


# Both reviewer pools cover every builder family, derived from the builders, so
# whichever family built a candidate both pools offer a reviewer from another.
def test_both_reviewer_pools_carry_every_builder_family(config):
    builders = {model_family(b.llm.model) for b in config.builders}
    for pool in (config.security_reviewers, config.architecture_reviewers):
        assert {model_family(m.model) for m in pool} >= builders


# No configured model would silently drop a parameter Haskap sends
# (unsupported_params is empty for every spec).
def test_every_configured_model_accepts_the_parameters_we_send(config):
    offenders = {
        spec.model: dropped
        for spec in config.all_specs()
        if (dropped := unsupported_params(spec))
    }
    assert not offenders, f"these models would silently drop parameters: {offenders}"


# Every builder's model gets the reasoning masking window (20).
def test_every_builder_is_recognised_as_a_reasoning_model(config):
    for builder in config.builders:
        assert window_for(builder.llm.model) == 20, (
            f"{builder.llm.model} did not get the reasoning window"
        )


# With the provider keys removed from the environment, the required keys are
# exactly the configuration's routed credentials: the Anthropic and OpenAI keys.
def test_required_keys_are_exactly_the_configured_lab_keys(config):
    import os

    saved = {k: os.environ.pop(k, None) for k in
             ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "DEEPINFRA_API_KEY")}
    try:
        # Derived from the config: every routed credential, and nothing else.
        assert set(env_is_ready(config)) == set(credential_env_names(config))
        # Only the Anthropic and OpenAI keys are required.
        assert set(credential_env_names(config)) == {
            "ANTHROPIC_API_KEY", "OPENAI_API_KEY"}
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v


# No spec routes to DeepInfra or uses its key, and none sets a custom base_url.
def test_no_deepinfra_remains_in_the_configuration(config):
    for spec in config.all_specs():
        assert "deepinfra" not in spec.model.lower()
        assert spec.api_key_env != "DEEPINFRA_API_KEY"
        assert spec.base_url is None, "frontier providers need no custom base_url"


# The tuned temperatures stay where temperature is honoured (planner 0.2,
# synthesizer and escalation 0.3, builders 0.25, reviewers 0.1). OpenAI slots
# are left out (gpt-5.x takes only 1.0 with reasoning on); Anthropic's values
# are kept as configured although the SDK drops temperature for reasoning
# models.
def test_temperature_table_is_unchanged_where_temperature_is_honoured(config):
    assert config.roles[Role.PLANNER].temperature == 0.2
    assert config.roles[Role.SYNTHESIZER].temperature == 0.3
    assert config.roles[Role.ESCALATION].temperature == 0.3
    for b in config.builders:
        if b.llm.api_key_env != "OPENAI_API_KEY":
            assert b.llm.temperature == 0.25
    for m in (*config.security_reviewers, *config.architecture_reviewers):
        if m.api_key_env != "OPENAI_API_KEY":
            assert m.temperature == 0.1
