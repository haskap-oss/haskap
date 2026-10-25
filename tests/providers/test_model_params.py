# tests/providers/test_model_params.py
# Purpose: Checks the temperatures, timeouts, retries and output caps that
#   config/pipeline.yaml sets.
# Used by: pytest (scripts/run_tests.py collects it).
#
# That every configured model accepts them (a silently dropped temperature is
# invisible at run time and then misattributed to prompt quality) is checked in
# tests/providers/test_provider_routing.py.

from __future__ import annotations

from harness.config import load_config

CONFIG = "config/pipeline.yaml"


# Reviewers run colder than builders, among models that honour temperature:
# gpt-5.x rejects any temperature but 1.0 once reasoning is on, so the OpenAI
# slots (api_key_env OPENAI_API_KEY) are left out of the comparison.
def test_reviewers_are_colder_than_builders():
    config = load_config(CONFIG)
    reviewers = [
        m.temperature
        for m in (*config.security_reviewers, *config.architecture_reviewers)
        if m.api_key_env != "OPENAI_API_KEY"
    ]
    builders = [
        b.llm.temperature
        for b in config.builders
        if b.llm.api_key_env != "OPENAI_API_KEY"
    ]
    assert reviewers and builders, "nothing left to compare"
    assert max(reviewers) < min(builders)


# Every OpenAI slot is at temperature 1.0. Any other value is a hard 400 from
# the API that preflight cannot catch: litellm reports `temperature` as
# supported for gpt-5.x, so `unsupported_params` returns nothing.
def test_openai_temperatures_are_pinned_to_one():
    config = load_config(CONFIG)
    openai = [s for s in config.all_specs() if s.api_key_env == "OPENAI_API_KEY"]
    assert openai, "expected OpenAI models in the configuration"
    for spec in openai:
        assert spec.temperature == 1.0, (
            f"{spec.model} is set to {spec.temperature}; gpt-5.x accepts only 1.0 "
            "while reasoning is enabled"
        )


# Every reviewer's timeout is shorter than every builder's: a reviewer reasons
# over a diff; a builder edits and runs a suite.
def test_reviewers_have_shorter_timeouts_than_builders():
    config = load_config(CONFIG)
    reviewers = (*config.security_reviewers, *config.architecture_reviewers)
    assert max(m.timeout for m in reviewers) < min(b.llm.timeout for b in config.builders)


# Reviewers' num_retries is at least the builders'. It is a transport setting
# (stop_after_attempt over the SDK's LLM_RETRY_EXCEPTIONS: rate limits, 500s,
# 503s), not a limit on judgment, so a smaller number only shortens the window
# against provider outages.
def test_reviewers_are_no_less_retry_tolerant_than_builders():
    config = load_config(CONFIG)
    reviewers = (*config.security_reviewers, *config.architecture_reviewers)
    assert min(m.num_retries for m in reviewers) >= max(
        b.llm.num_retries for b in config.builders
    )


# Every model spec has a positive max_output_tokens.
def test_every_role_caps_its_output_tokens():
    config = load_config(CONFIG)
    for spec in config.all_specs():
        assert spec.max_output_tokens > 0, f"{spec.model} has no output cap"


# The R&D compare role has the highest temperature of all roles: its job is
# generating distinct alternatives.
def test_rnd_compare_is_the_hottest_role():
    config = load_config(CONFIG)
    from harness.models import Role

    compare = config.roles[Role.RND_COMPARE].temperature
    others = [
        s.temperature
        for r, s in config.roles.items()
        if r is not Role.RND_COMPARE
    ]
    assert compare > max(others)
