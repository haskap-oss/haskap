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
import yaml

from harness import providers
from harness.catalog import capabilities as cap
from harness.review.families import model_family

ROOT = Path(__file__).resolve().parents[2]
KINDS = {"hard", "best_effort", "monitored"}


# Returns every model reference something in Haskap can select (the catalogue,
# the search helpers, the profile default tables, config/prices.yaml and
# config/agents.yaml), each with where it comes from.
def _refs_selectable() -> dict[str, str]:
    from harness.catalog.enforcement import known_models
    from harness.research import routes as search_routes
    from harness.runtime import profile_defaults as pd

    out = {m: "the catalogue" for m in known_models()}
    for m in search_routes.HELPER_MODELS.values():
        out[m] = "research.routes.HELPER_MODELS"
    for name in dir(pd):
        table = getattr(pd, name)
        if isinstance(table, dict):
            for k in table:
                if isinstance(k, str) and "/" in k and providers.adapter(k.split("/")[0]):
                    out[k] = f"profile_defaults.{name}"
    prices = yaml.safe_load((ROOT / "config/prices.yaml").read_text())
    for k in (prices.get("models") or prices):
        if isinstance(k, str) and "/" in k:
            out[k] = "config/prices.yaml"
    agents = (ROOT / "config/agents.yaml").read_text()
    for m in re.findall(r'"((?:anthropic|openai|kimi|kimi-code|glm|glm-coding)/[^"]+)"', agents):
        out[m] = "config/agents.yaml"
    return out


# Every declared connection has one complete record, and every selectable
# model has a complete record on each connection serving it: each figure a
# positive integer or an explicit unknown with its standing, a context window,
# its reasoning kind and known sources; a ChatGPT plan's window is its own.
def test_every_selectable_model_has_a_complete_record_on_each_connection_that_serves_it():
    srcs = cap.sources()
    adapters = providers.registry()
    assert set(cap.route_ids()) == set(adapters), "one record per declared connection"
    for rid in cap.route_ids():
        r = cap.route(rid)
        # A router serves several families: its models carry theirs, it has none of its own.
        # So does a local model's server, whose models are the person's (named in Settings,
        # none recorded here): each one's family is read from its name.
        families = {model_family(ref) for ref in cap.models_on(rid)}
        assert r.billing in cap.BILLINGS and r.runtime, rid
        # GitHub Copilot is a plan of several families whose models only its own client
        # lists (harness.providers.client_models): none recorded here, each its name's family.
        assert r.family or len(families) > 1 or rid in ("local", "copilot"), rid
        assert set(r.modes) == set(cap.MODES), rid
        assert all(v == cap.ELIGIBLE or v.endswith(".") for v in r.modes.values()), rid
        assert r.compaction.threshold in cap.THRESHOLDS and r.compaction.native, rid
        assert r.output.kind in KINDS, rid
        assert r.request_bound.kind in {"hard", "best_effort"}, rid
        # A best-effort bound says how far a turn can go past it; a hard one cannot.
        assert (r.request_bound.overshoot > 0) == (r.request_bound.kind == "best_effort"), rid
        assert r.sources and set(r.sources) <= set(srcs), rid
    for ref, where in _refs_selectable().items():
        on = list((cap.models().get(ref) or {}).get("served_on") or {})
        assert on, f"{ref} ({where}) has no record in the capability registry"
        for rid in on:
            c = cap.capability(rid, ref)
            assert c is not None, (rid, ref)
            # The connection serves the model's own ids.
            assert adapters[rid].serves == ref.split("/")[0], (rid, ref)
            for f in cap.FIGURES:
                v = getattr(c, f)
                assert v is None or (isinstance(v, int) and v > 0), (rid, ref, f)
                assert c.standing(f) in cap.STANDINGS, (rid, ref, f)
                assert (v is None) == (c.standing(f) == cap.UNKNOWN), (rid, ref, f)
            assert c.context is not None, f"{ref} on {rid}: a window must be recorded"
            assert c.context_max is None or c.context_max >= c.context, (rid, ref)
            assert c.reasoning in ("in_output", "reasons", "none", cap.UNKNOWN), (rid, ref)
            assert c.sources and set(c.sources) <= set(srcs), (rid, ref, c.sources)
    # A model is never served where nothing records it, and a connection's
    # window is its own: a ChatGPT plan's is not the API's.
    assert cap.capability("chatgpt", "claude-opus-5-5") is None
    assert cap.capability("chatgpt", "openai/gpt-6-astra").context \
        < cap.capability("openai", "openai/gpt-6-astra").context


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


# Every setting any context strategy gives any runtime, for every model on
# every connection, is one the registry records as documented by that
# connection's provider, as the runtime is really given it; each route's
# threshold control matches its recorded standing; and the runtimes get the
# windows the registry records.
def test_haskap_gives_each_runtime_only_settings_its_provider_documents(tmp_path):
    import tomllib

    from harness.runtime import context_strategy as cs
    from harness.subscription import claude_runtime, codex_runtime, kimi_server

    # Returns the setting names the registry records as documented for the route
    # (compaction controls and the output setting).
    def documented(rid: str) -> set[str]:
        r = cap.route(rid)
        names = {c.setting.split("] ")[-1] for c in r.compaction.controls if c.documented}
        return names | ({r.output.setting} if r.output.documented else set())

    given_any = False
    for rid in cap.route_ids():
        for ref in cap.models_on(rid):
            for b in cs.BEHAVIOURS:
                s = cs.concrete(rid, ref, b)
                assert set(s.settings) <= documented(rid), (rid, ref, b, s.settings)
                runtime = cap.route(rid).runtime
                if runtime == "claude-code":
                    model = ref.split("/", 1)[1]
                    env = claude_runtime.glm_env(model, s) if rid == "glm-coding" else s.settings
                    passed = {k for k in env
                              if any(w in k for w in ("COMPACT", "CONTEXT", "BLOCKING"))}
                elif runtime == "codex":
                    args = codex_runtime.config_args(base_url="http://127.0.0.1:9",
                                                     catalog=tmp_path / "c.json", mcp=None,
                                                     compaction=s.settings)
                    passed = {a.split("=", 1)[0] for a in args if "compact" in a}
                elif runtime == "kimi-code-cli":
                    cfg = tomllib.loads(kimi_server._config_text("", compaction=s.settings))
                    passed = set(cfg.get("loop_control") or {})
                else:
                    passed = set()
                assert passed <= documented(rid) - {""}, (rid, ref, b, passed)
                given_any = given_any or bool(passed)
    assert given_any
    for rid in cap.route_ids():
        comp = cap.route(rid).compaction
        choosers = [c for c in comp.controls if c.effective and c.params.get("sets_threshold", True)]
        if comp.threshold == "documented":
            assert any(c.documented for c in choosers), rid
        elif comp.threshold == "undocumented":
            assert choosers and not any(c.documented for c in choosers), rid
        else:
            assert not choosers, rid
    # The one Claude Code setting that would choose a point is flagged, and
    # unused: Claude Code's documented choices are its own compaction near the
    # window, or the documented 200K hold.
    blocking = cap.control("claude-code", "CLAUDE_CODE_BLOCKING_LIMIT_OVERRIDE")
    assert blocking.documented is False and blocking.effective is True
    assert cap.route("claude-code").compaction.threshold == "undocumented"
    hold = cap.control("claude-code", "CLAUDE_CODE_DISABLE_1M_CONTEXT")
    assert hold.documented and hold.params["window"] == 200_000
    # The runtimes are given what the registry records for their models.
    assert claude_runtime.glm_model_name("glm-5.3") == "glm-5.3" + cap.capability(
        "glm-coding", "glm-5.3").large_window
    assert claude_runtime.glm_env("glm-5.3")["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == str(
        cap.capability("glm-coding", "glm-5.3").context)


# Each consumer (context observation, the documented output limit, masking
# windows, request enforcement, the Kimi Code output cap, effort levels) reads
# the window and limits of the connection it runs on from the registry.
def test_each_consumer_reads_the_window_and_limits_of_the_connection_it_runs_on():
    from harness import config
    from harness.context import observe
    from harness.review import masking
    from harness.runtime import role_setup
    from harness.subscription import claude_runtime, request_enforcement

    for rid in cap.route_ids():
        for ref in cap.models_on(rid):
            provider = {v: k for k, v in providers.sessions().items()}.get(rid, "api")
            if provider != "api" or rid == providers.split(ref)[0]:
                assert observe.catalogue_window(ref, "" if provider == "api" else provider) \
                    == cap.window(rid, ref, ""), (rid, ref)
    for ref, info in cap.models().items():
        assert config._documented_output_limit(ref) == cap.max_output(ref), ref
        if info.get("reasoning") in cap.REASONS:
            assert masking.window_for(ref) == 20, ref
    for provider, e in request_enforcement.TABLE.items():
        b = cap.route(cap.route_of(provider) if provider != "api" else "openai").request_bound
        assert (e.kind, e.overshoot) == (b.kind, b.overshoot), provider
    from harness.runtime import context_strategy as cs

    for ref in cap.models_on("kimi-code"):
        # The CLI's documented output cap, at the model's own recorded maximum.
        got = cs.concrete("kimi-code", ref, cs.STANDARD).settings
        assert got.get(cap.route("kimi-code").output.setting) == (
            str(cap.capability("kimi-code", ref).max_output)
            if cap.capability("kimi-code", ref).max_output else None), ref
    for rid, (_, levels) in role_setup.ROUTE_EFFORT.items():
        assert levels and levels <= cap.route(rid).effort_levels, rid
    assert claude_runtime.EFFORTS == cap.route("claude-code").effort_levels
    assert set(role_setup.ROUTE_EFFORT) | set(role_setup.NO_EFFORT) == set(cap.subscription_routes())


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
    text = next(Path(found["home"]).rglob("kimi-code/dist/main.mjs")).read_text(errors="replace")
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

# Kimi Code's record allows the conversation and a run's roles, as every other
# connection does: no route has an unattended or interactive policy refusal,
# and no profile sees Kimi Code as restricted.
def test_kimi_code_is_eligible_for_the_conversation_and_for_a_runs_roles(monkeypatch):
    from harness.agents import chain
    from harness.providers import accounts, availability, route_policy
    from harness.runtime.agent_profiles import PROFILES

    assert cap.route("kimi-code").modes[cap.UNATTENDED] == cap.ELIGIBLE
    for rid in cap.route_ids():
        assert not route_policy.reason(rid, route_policy.UNATTENDED), rid
        assert not route_policy.reason(rid, route_policy.INTERACTIVE), rid
    monkeypatch.setattr(accounts, "_kimi_code_route",
                        lambda a, allowed, cwd: accounts.Route(a, True, True, "ready"))
    rts = chain._from_snapshot(chain.snapshot(["kimi-code"]))
    assert not rts["kimi-code"].refused_modes
    sel = {"route": "kimi-code", "model": "kimi-code/kimi-for-coding"}
    for p in PROFILES:
        assert availability.of(sel, p.needs, profile=p.id, rts=rts)["kind"] != "restricted", p.id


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
    (fake / ".haskap-test-owner").write_text(json.dumps({"uuid": "x", "root": "/elsewhere"}))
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
