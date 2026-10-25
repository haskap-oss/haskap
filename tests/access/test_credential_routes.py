# tests/access/test_credential_routes.py
# Purpose: Checks that the API keys a run needs follow where its calls are billed.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A run needs keys only for the API entries of its agents' chains (each agent's
# chain is where its calls run, harness.agents.chain); a role on a ChatGPT plan
# needs no OpenAI key. A call outside a run still needs every configured key. Keys
# of backups beside a primary, and an agent that can start on its plan without a
# key, are checked in tests/planning/test_chain_policy.py.

from __future__ import annotations

from pathlib import Path

import pytest

from harness.agents import roles
from harness.config import load_config
from harness.subscription import policy
from harness.workflow import definition as wf
from harness.workflow import v4


# Autouse fixture (per test): declares the pinned Codex runtime present, because
# these tests are about routing and billing; installation is checked in
# tests/subscriptions/test_subscription_codex.py.
@pytest.fixture(autouse=True)
def codex_installed(monkeypatch, tmp_path):
    from harness.runtime import toolchains

    monkeypatch.setattr(toolchains, "codex", lambda: {"version": "test", "home": tmp_path,
                                                      "binary": tmp_path / "codex"})

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


CLAUDES = ["anthropic/claude-sonnet-5", "anthropic/claude-sonnet-4-6", "anthropic/claude-opus-5"]


# Builds the coding trial team from the committed config in "trial" mode: builders,
# Documentation and research on the ChatGPT plan when `builder` is an OpenAI model,
# other non-reviewer roles on Anthropic's API, and reviewers on three Claude models
# unless `configured_reviewers` keeps the configured ones.
# Returns: (compiled PipelineConfig, RunBilling from the definition).
def trial(*, builder="openai/gpt-5.6-terra", configured_reviewers=False):
    cfg = load_config(CONFIG, mode="trial")
    params = wf.default_definition(cfg, CONFIG)["parameters"]
    on_plan = builder.startswith("openai/")
    for aid, a in params["agents"].items():
        if aid in ("builder-a", "builder-b", "documentation", "research"):
            # The authors (builders and Documentation) on the builder's model.
            route = "chatgpt" if on_plan else builder.split("/")[0]
            a["chain"] = [{"route": route, "model": builder if aid != "research"
                           else "openai/gpt-5.6-terra"}]
        elif "reviewer" not in aid:
            a["chain"] = [{"route": "anthropic", "model": "anthropic/claude-sonnet-5"}]
        elif not configured_reviewers:
            a["chain"] = [{"route": "anthropic", "model": m} for m in CLAUDES]
    params.update({"run_usd": 3.0, "max_rounds": 2, "allowance_approved": True})
    defn = v4.resolve_parameters(params, cfg, CONFIG)
    return wf.compile_config(defn, cfg, CONFIG), policy.RunBilling.from_definition(defn, None)


# Patches credentials.secret_for so that only the given key names have a value.
def _held(monkeypatch, *names):
    from harness.runtime import credentials

    monkeypatch.setattr(credentials, "secret_for", lambda n: "sk-test" if n in names else None)


# Checks that plan-billed roles need no OpenAI key: only ANTHROPIC_API_KEY is
# required, and holding it alone makes the run ready.
def test_the_trial_team_needs_only_the_anthropic_key(monkeypatch):
    config, billing = trial()
    assert billing.backend_for("builder", "openai/gpt-5.6-terra") == "plan"
    assert billing.backend_for("rnd_compare", "openai/gpt-5.6-terra") == "plan"
    assert billing.backend_for("synthesizer", "anthropic/claude-sonnet-5") == "api"
    assert roles.required_key_names(config, billing) == ["ANTHROPIC_API_KEY"]
    # No OpenAI key anywhere: the run may start.
    _held(monkeypatch, "ANTHROPIC_API_KEY")
    assert roles.env_is_ready(config, billing) == []


# Proves that the readiness check still refuses a run missing a key its API
# entries need, with no key or with an unrelated OpenAI key.
def test_a_missing_anthropic_key_is_still_refused(monkeypatch):
    config, billing = trial()
    _held(monkeypatch)
    assert roles.env_is_ready(config, billing) == ["ANTHROPIC_API_KEY"]
    _held(monkeypatch, "OPENAI_API_KEY")
    assert roles.env_is_ready(config, billing) == ["ANTHROPIC_API_KEY"]


# Checks that without a run's billing (or with an empty RunBilling) every
# configured, non-broker key is required.
def test_a_call_outside_a_run_needs_every_configured_key():
    config, _ = trial()
    every = sorted({s.api_key_env for s in config.all_specs() if not roles.broker_held(s.api_key_env)})
    assert roles.required_key_names(config) == every, "preflight and the spec check are unchanged"
    assert roles.required_key_names(config, policy.RunBilling()) == every


# Checks that configured OpenAI reviewers, in the builder's family, are not among
# the key uses; the security reviewer uses only the Claude models.
def test_reviewers_in_the_builder_s_family_are_never_chosen_so_need_no_key():
    config, _ = trial(configured_reviewers=True)
    assert any(s.model.startswith("openai/") for s in config.security_reviewers)
    uses = roles.key_uses(config)
    assert not [u for u in uses if "reviewer" in u[0] and u[1].startswith("openai/")]
    assert {u[1] for u in uses if u[0] == "security_reviewer"} == set(CLAUDES)
