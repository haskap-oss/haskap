# tests/providers/test_capability_registry.py
# Purpose: Checks the provider capability registry (harness/catalog/models.yaml,
#   read through harness.catalog.capabilities) and every consumer reading it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# One record of what each connection and each model on it can do. Invariants,
# over every connection and every model:
# - every model any part of Haskap can select (a saved-profile proposal's
#   tables, the pipeline configuration, the price table, the search helpers'
#   defaults) has a complete record on each connection that serves it, every
#   figure a number or an explicit unknown, with its standing and its sources;
# - billing follows the connection and its endpoint, never the credential's
#   shape; the model family is the models', never the runtime's;
# - each runtime's compaction settings Haskap passes are recorded, each marked
#   documented or not, and the route's threshold control says which;
# - the pinned runtimes' own catalogues agree with the registry (offline);
# - Kimi Code is eligible for the conversation and for a run's roles, as every
#   other connection is.
# Nothing here reaches a provider.

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from harness import providers
from harness.catalog import capabilities as cap
from harness.review.families import model_family

ROOT = Path(__file__).resolve().parents[2]


# Billing follows the connection and its endpoint: subscription or per-token
# matches the adapter, the dispatch gate's class and who runs the request;
# key-shaped subscription credentials (GLM Coding Plan, Kimi Code) are
# subscriptions sent to the coding endpoints; the API-limit and
# subscription-limit route lists follow the billing.
def test_billing_follows_the_connection_and_its_endpoint_never_the_credentials_shape():
    from harness.runtime import dispatch_gate

    adapters = providers.registry()
    for rid, a in adapters.items():
        billing = cap.billing_of(rid)
        assert a.route == (providers.SUBSCRIPTION if billing == cap.SUBSCRIPTION
                           else providers.API), rid
        assert dispatch_gate.billing_class(rid) == ("subscription" if billing == cap.SUBSCRIPTION
                                                    else "api"), rid
        # Every per-token request is Haskap's own, through its egress proxy
        # (where the spending limit holds it); a subscription's is its runtime's.
        assert (cap.route(rid).runtime == "haskap") == (billing == cap.PAY_AS_YOU_GO), rid
    # API-key-shaped subscription credentials: the GLM Coding Plan and a Kimi
    # Code membership key are keys, sent to the providers' coding endpoints,
    # and are subscriptions; the same companies' per-token APIs are not.
    for sub, paid in (("glm-coding", "glm"), ("kimi-code", "kimi"), ("chatgpt", "openai"),
                      ("claude-code", "anthropic")):
        assert cap.billing_of(sub) == cap.SUBSCRIPTION and cap.billing_of(paid) == cap.PAY_AS_YOU_GO
    assert adapters["glm-coding"].env and adapters["kimi-code"].env
    for r in adapters["glm-coding"].regions:
        assert r.base_url.endswith("/api/anthropic"), r      # Z.ai's coding endpoint
    for r in adapters["kimi-code"].regions:
        assert r.base_url.endswith("/coding/v1"), r          # Kimi Code's, not the Platform's
    assert not any(r.base_url.endswith("/coding/v1") for r in adapters["kimi"].regions)
    from harness.providers import accounts, api_limits

    assert set(api_limits.ROUTES) == {r for r in adapters if cap.billing_of(r) == cap.PAY_AS_YOU_GO}
    assert set(accounts.SUBSCRIPTION_LIMIT_ROUTES) == {
        r for r in adapters if cap.billing_of(r) == cap.SUBSCRIPTION}


# Every model's family is the model's own, never the runtime's: GLM through
# Claude Code is "zai", and Kimi Code and Kimi Platform are "moonshot".
def test_the_family_is_the_models_never_the_runtimes():
    for rid in cap.route_ids():
        for ref in cap.models_on(rid):
            if cap.family_of(rid):
                assert model_family(ref) == cap.family_of(rid), (rid, ref)
            else:
                # Through a router a model keeps the family of the provider that makes it.
                assert model_family(ref) == model_family(ref.split("/", 1)[1]) != "", (rid, ref)
    # GLM through Claude Code is GLM; Kimi Code's aliases are Moonshot's.
    assert cap.family_of("glm-coding") == "zai" and cap.route("glm-coding").runtime == "claude-code"
    assert cap.family_of("kimi-code") == cap.family_of("kimi") == "moonshot"


# ------------------------------------------------------------------ the pinned runtimes' catalogues

from tests.support.claude_standin import needs_claude_code
from tests.support.kimi_fixture import needs_real_cli
from tests.support.plan_standin import needs_codex

pin = pytest.mark.toolchain


# The pinned Codex runtime's bundled catalogue lists every model the registry
# serves on the ChatGPT plan with the same window, image input and effort
# levels, and none of the API-only OpenAI models.
@pin
@needs_codex()
def test_the_pinned_codex_catalogue_agrees_with_the_registry(tmp_path):
    from harness.subscription import codex_runtime

    known = codex_runtime.known_models(tmp_path / "codex-home")
    assert known, "the pinned Codex listed no models"
    served = cap.models_on("chatgpt")
    assert served
    for ref in served:
        c = cap.capability("chatgpt", ref)
        k = known.get(ref.split("/", 1)[1])
        assert k is not None, f"{ref} is not in the pinned Codex's catalogue"
        assert k["context_window"] == c.context, ref
        assert ("image" in k["input_modalities"]) == ("vision" in c.caps), ref
        assert cap.route("chatgpt").effort_levels <= set(k["reasoning"]), ref
    # An API-only OpenAI model is not one the plan's runtime knows.
    for ref in cap.models_on("openai"):
        if ref not in served:
            assert ref.split("/", 1)[1] not in known, ref


# Kimi Code models Kimi released after the pinned CLI 2.1.1 (K3.1 Pro, 2026-10-23): not in its
# bundled table; the CLI takes them from Kimi's model list for the account, as it does every
# model's window (tests/subscriptions/test_kimi_runtime.py runs a turn on K3.1 Pro with it).
# Their output limit is unknown, never a figure of the bundled table's.
AFTER_THE_PIN = frozenset({"kimi-code/k3.1-pro", "kimi-code/k3.1-pro-highspeed"})


# The pinned Kimi Code CLI's bundled kimi-code-plan table holds every model the
# registry serves on Kimi Code (but those released after it) with the same maximum
# context (and output, where provisional).
@pin
@needs_real_cli()
def test_the_pinned_kimi_code_cli_catalogue_agrees_with_the_registry():
    from harness.runtime import toolchains

    found = toolchains.kimi_code()
    text = next(Path(found["home"]).rglob("kimi-code/dist/main.mjs")).read_text(errors="replace", encoding="utf-8")
    m = re.search(r'\\"kimi-code-plan-global\\":(\{)', text)
    assert m, "the pinned Kimi Code CLI no longer bundles its kimi-code-plan table"
    i, depth = m.start(1), 0
    for j in range(i, len(text)):
        depth += {"{": 1, "}": -1}.get(text[j], 0)
        if depth == 0:
            break
    bundled = json.loads(text[i:j + 1].replace('\\"', '"'))["models"]
    for ref in cap.models_on("kimi-code"):
        c = cap.capability("kimi-code", ref)
        b = bundled.get(ref.split("/", 1)[1])
        if ref in AFTER_THE_PIN:
            assert b is None and c.standing("max_output") != cap.PROVISIONAL, ref
            continue
        assert b is not None, f"{ref} is not bundled in the pinned Kimi Code CLI"
        assert b["limit"]["context"] == c.context_max, ref
        if c.standing("max_output") == cap.PROVISIONAL:
            assert b["limit"]["output"] == c.max_output, ref


# The pinned Claude Code binary names every Claude model and every compaction
# and output setting the registry records for Claude Code and the GLM Coding
# Plan.
@pin
@needs_claude_code()
def test_the_pinned_claude_code_knows_every_model_and_setting_the_registry_records():
    from harness.runtime import toolchains

    blob = Path(toolchains.claude_code()["binary"]).read_bytes()
    for rid in ("claude-code",):
        for ref in cap.models_on(rid):
            assert ref.split("/", 1)[1].encode() in blob, ref
    for rid in ("claude-code", "glm-coding"):
        for c in cap.route(rid).compaction.controls:
            assert c.setting.encode() in blob, c.setting
        assert cap.route(rid).output.setting.encode() in blob


# ------------------------------------------------------------------ Kimi Code: every mode


# Boundary: the policy lift. In the suite's own process the Kimi membership-key
# rule holds until HASKAP_POLICY_LIFT is set; a child process ignores the lift
# unless it is a guarded suite or isolated local-only process (no test root,
# a wrong root, a root marker naming elsewhere, LOCAL_ONLY=0 or an unguarded
# LOCAL_ONLY=1 all keep the rule).
def test_the_policy_lift_is_honoured_only_in_the_suites_own_processes(tmp_path, monkeypatch):
    from harness import paths
    from harness.providers import route_policy

    # This process is the suite's: the restriction (Kimi Code's membership key
    # in Haskap's own client) is in force, as shipped, until the lift is set.
    monkeypatch.delenv("HASKAP_POLICY_LIFT", raising=False)
    assert paths.test_process()
    assert "membership key" in route_policy.reason("kimi-code", route_policy.CLIENT)
    monkeypatch.setenv("HASKAP_POLICY_LIFT", "kimi-code:client")
    assert route_policy.reason("kimi-code", route_policy.CLIENT) == ""
    probe = ("from harness.providers import route_policy as r; "
             "print(repr(r.reason('kimi-code', r.CLIENT)))")
    fake = tmp_path / "haskap-tests-fake"
    fake.mkdir()
    (fake / ".haskap-test-owner").write_text(json.dumps({"uuid": "x", "root": "/elsewhere"}), encoding="utf-8")
    base = {k: v for k, v in os.environ.items() if k != "HASKAP_TEST_ROOT"}
    for extra in ({},                                                  # an installed Haskap
                  {"HASKAP_TEST_ROOT": str(tmp_path)},                 # not a run root
                  {"HASKAP_TEST_ROOT": str(fake)},                     # a marker naming elsewhere
                  {"HASKAP_TEST_ROOT": os.environ["HASKAP_TEST_ROOT"],
                   "HASKAP_LOCAL_ONLY": "0"},                          # not local-only
                  {"HASKAP_LOCAL_ONLY": "1"}):                         # says local-only, unguarded
        env = {**base, "HASKAP_POLICY_LIFT": "kimi-code:client", **extra}
        out = subprocess.run([sys.executable, "-c", probe], env=env, cwd=ROOT, text=True,
                             capture_output=True, timeout=60, check=True).stdout.strip()
        assert "membership key" in out, extra
    # An isolated local-only process with its socket guard installed (the demo,
    # runtime.isolation): it can reach nothing but loopback, so the lift holds.
    guarded = ("from harness.runtime import egress_guard; egress_guard.install_socket_guard(); "
               + probe)
    for local, held in (("1", True), ("0", False)):
        env = {**base, "HASKAP_POLICY_LIFT": "kimi-code:client", "HASKAP_LOCAL_ONLY": local}
        out = subprocess.run([sys.executable, "-c", guarded], env=env, cwd=ROOT, text=True,
                             capture_output=True, timeout=60, check=True).stdout.strip()
        assert (out == "''") is held, (local, out)


# The dispatch gate sends Kimi Code for a run and for the conversation.
def test_the_dispatch_gate_sends_kimi_code_for_a_run_and_for_the_conversation():
    from harness.runtime import dispatch_gate as g

    assert g.decide("kimi-code", auth=g.Authorization(where="run"), state="on").ok
    assert g.decide("kimi-code", auth=g.Authorization(where="planner"), state="on").ok


# Each built-in agent profile's model needs equal its catalogue profile's (its base's
# for a leadership variant); a custom agent's, and one of Haskap's capability agents (the CAD
# Reviewer), follow its capabilities: vision exactly when it sees images.
def test_a_roles_model_needs_are_the_same_wherever_they_are_declared():
    from harness.catalog import catalog
    from harness.runtime.agent_profiles import PROFILES

    lib = catalog()
    for p in PROFILES:
        if p.custom or p.capabilities:
            # Its needs follow its own capabilities.
            assert ("vision" in p.needs) == ("see_images" in p.capabilities), p.id
            assert "tool_calls" in p.needs, p.id
            continue
        base = lib.profiles.get(p.id) or lib.profiles.get(p.variant_of)
        if base is not None:
            assert set(p.needs) == set(base.model.needs), p.id
