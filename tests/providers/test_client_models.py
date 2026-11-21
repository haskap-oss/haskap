# tests/providers/test_client_models.py
# Purpose: Checks that the models a connection offers come from its own client
#   (harness.providers.client_models): Claude Code's initialize answer and Codex's app-server
#   model/list, read through stand-ins of the official clients (nothing reaches a provider);
#   a model the client lists is available, models.yaml or not; when the client cannot be asked
#   the last list it gave is shown "as of" its time, and never one Haskap made up; Effort is
#   offered only for the models the client takes one for; a listed model gets its facts and,
#   where it is billed per token, its price from the pinned models.dev snapshot.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess

import pytest

from harness import providers
from harness.catalog import capabilities
from harness.providers import accounts, availability, client_models, models_dev
from harness.record import prices
from harness.subscription import claude_code, codex_runtime

# What a stand-in Claude Code answers initialize with: Claude Code's own rows, one a model
# models.yaml never heard of (Claude Zephyr 9), one without effort levels.
CLAUDE_MODELS = [
    {"value": "default", "resolvedModel": "claude-opus-5-5", "displayName": "Default (recommended)",
     "description": "Opus 5.5 · Best for everyday, complex tasks", "supportsEffort": True,
     "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]},
    {"value": "zephyr", "resolvedModel": "claude-zephyr-9", "displayName": "Zephyr",
     "description": "Zephyr 9 · A model Haskap has no notes on", "supportsEffort": True,
     "supportedEffortLevels": ["low", "high"]},
    {"value": "haiku", "resolvedModel": "claude-haiku-5-5", "displayName": "Haiku",
     "description": "Haiku 5.5 · Fastest for quick answers"},
]
# What a stand-in Codex answers model/list with (one page, a hidden model among them).
CODEX_MODELS = [
    {"id": "gpt-5.6-terra", "model": "gpt-5.6-terra", "displayName": "GPT-5.6-Terra",
     "description": "Balanced model.", "isDefault": False,
     "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "high"}],
     "defaultReasoningEffort": "low"},
    {"id": "gpt-7-nova", "model": "gpt-7-nova", "displayName": "GPT-7 Nova",
     "description": "A model models.yaml never heard of.", "isDefault": True,
     "supportedReasoningEfforts": [{"reasoningEffort": "medium"}], "defaultReasoningEffort": "medium"},
    {"id": "gpt-hidden", "model": "gpt-hidden", "displayName": "Hidden", "hidden": True},
]
# The models.dev snapshot the tests read: Claude Zephyr 9 and GPT-7 Nova with what they take in.
SNAPSHOT = {"fetched": "2026-11-18", "providers": {
    "anthropic": {"models": {"claude-zephyr-9": {
        "name": "Claude Zephyr 9", "release_date": "2026-11-01", "tool_call": True,
        "input": ["text", "image"], "limit": {"context": 1000000, "output": 128000},
        "cost": {"input": 4, "output": 20, "cache_read": 0.1}}}},
    "openai": {"models": {"gpt-7-nova": {
        "name": "GPT-7 Nova", "tool_call": True, "input": ["text", "image"],
        "limit": {"context": 400000, "output": 128000}, "cost": {"input": 2, "output": 8}}}}}}


# A connected route of adapter rid (state "ready" unless given).
def _route(rid, state="ready", connected=True):
    return accounts.Route(providers.adapter(rid), connected, True, state, "" if connected else "Sign in.")


@pytest.fixture
def clients(monkeypatch):
    calls = {"claude": [], "codex": 0}

    # The stand-in Claude Code: stream-json lines as the real one writes them for an initialize.
    def run(args, *, timeout=60, input=None):
        calls["claude"].append((list(args), json.loads(input)))
        req = json.loads(input)
        out = [{"type": "system", "subtype": "hook_started"},
               {"type": "control_response", "response": {
                   "subtype": "success", "request_id": req["request_id"],
                   "response": {"models": CLAUDE_MODELS, "commands": [],
                                "account": {"subscriptionType": "Claude Max", "email": "x@example.com"}}}}]
        return subprocess.CompletedProcess(args, 0, "\n".join(json.dumps(x) for x in out) + "\n", "")

    def list_models(home, *, base_url, timeout=60):
        calls["codex"] += 1
        return [dict(m) for m in CODEX_MODELS]

    monkeypatch.setattr(claude_code, "run", run)
    monkeypatch.setattr(codex_runtime, "list_models", list_models)
    monkeypatch.setattr(models_dev, "snapshot", lambda: SNAPSHOT)
    rts = {"claude-code": _route("claude-code"), "chatgpt": _route("chatgpt")}
    monkeypatch.setattr(accounts, "routes", lambda *a, **k: rts)
    return {"calls": calls, "rts": rts}


# Claude Code is asked with initialize only (stream-json in and out, nothing after it: no user
# message, no model turn), and its rows are the list: the default first, standing for the model it
# resolves to; nothing of the account is kept but its subscription type.
def test_the_claude_list_is_claude_codes_initialize_answer(clients):
    got = client_models.listing("claude-code")
    (args, req), = clients["calls"]["claude"]
    assert req == {"type": "control_request", "request_id": "haskap-models",
                   "request": {"subtype": "initialize"}}
    assert args[:1] == ["-p"] and "stream-json" in args
    assert got["fresh"] and got["client"] == "Claude Code" and got["subscription"] == "Claude Max"
    assert [m["id"] for m in got["models"]] == ["default", "zephyr", "haiku"]
    assert got["models"][0] == {**got["models"][0], "model": "anthropic/claude-opus-5-5",
                                "name": "Default (recommended)", "default": True}
    assert "x@example.com" not in json.dumps(client_models._read())
    # Read once: a second look within the expiry asks nothing.
    client_models.listing("claude-code")
    assert len(clients["calls"]["claude"]) == 1


# A model the client lists is available on that connection, models.yaml or not: Claude Zephyr 9
# (never heard of) becomes a catalogue model served there, with the snapshot's facts.
def test_a_model_the_client_lists_is_available_though_models_yaml_never_heard_of_it(clients):
    assert "anthropic/claude-zephyr-9" not in capabilities.raw()["models"]
    before = availability.of({"route": "claude-code", "model": "anthropic/claude-zephyr-9"},
                             ("tool_calls", "vision"), profile="spec", rts=clients["rts"])
    assert not before["available"] and before["kind"] == "unknown_model"
    got = client_models.listing("claude-code")
    zephyr = next(m for m in got["models"] if m["id"] == "zephyr")
    assert zephyr["known"] is False and zephyr["context"] == 1000000 and zephyr["released"] == "2026-11-01"
    assert client_models.listed("claude-code", "anthropic/claude-zephyr-9")
    cap = capabilities.capability("claude-code", "anthropic/claude-zephyr-9")
    assert cap is not None and cap.name == "Zephyr" and {"tool_calls", "vision"} <= cap.caps
    a = availability.of({"route": "claude-code", "model": "anthropic/claude-zephyr-9"},
                        ("tool_calls", "vision"), profile="spec", rts=clients["rts"])
    assert a["available"], a


# The ChatGPT plan's list is Codex's model/list: its default first, hidden ones left out, its
# reasoning efforts kept; GPT-7 Nova, which models.yaml lacks, is available on the plan.
def test_the_chatgpt_list_is_codexs_model_list(clients):
    got = client_models.listing("chatgpt")
    assert clients["calls"]["codex"] == 1 and got["client"] == "Codex"
    assert [m["model"] for m in got["models"]] == ["openai/gpt-7-nova", "openai/gpt-5.6-terra"]
    nova = got["models"][0]
    assert nova["default"] and nova["efforts"] == ["medium"] and nova["default_effort"] == "medium"
    a = availability.of({"route": "chatgpt", "model": "openai/gpt-7-nova"}, ("tool_calls",),
                        profile="spec", rts=clients["rts"])
    assert a["available"], a


# Effort is offered only for a model the client takes one for: Haiku (no effort levels from
# Claude Code) has none; a connection whose rows have none says so.
def test_effort_is_offered_only_where_the_client_takes_one(clients):
    got = client_models.listing("claude-code")
    by = {m["id"]: m for m in got["models"]}
    assert by["haiku"]["efforts"] == [] and by["zephyr"]["efforts"] == ["low", "high"]
    assert got["effort"] is True
    CLAUDE_ONLY_HAIKU = [CLAUDE_MODELS[2]]
    clients["calls"]["claude"].clear()

    def run(args, *, timeout=60, input=None):
        req = json.loads(input)
        out = {"type": "control_response", "response": {"subtype": "success", "request_id": req["request_id"],
                                                         "response": {"models": CLAUDE_ONLY_HAIKU}}}
        return subprocess.CompletedProcess(args, 0, json.dumps(out) + "\n", "")

    claude_code_run = claude_code.run
    try:
        claude_code.run = run
        again = client_models.listing("claude-code", refresh=True)
    finally:
        claude_code.run = claude_code_run
    assert again["effort"] is False and [m["id"] for m in again["models"]] == ["haiku"]


# When the client cannot be asked (signed out, or it fails), the last list it gave is shown with
# its time and the reason; a connection never listed shows no models at all, never an invented
# list.
def test_the_last_list_as_of_its_time_when_the_client_cannot_be_asked(clients, monkeypatch):
    first = client_models.listing("claude-code")
    at = first["at"]
    monkeypatch.setattr(client_models, "TTL_S", 0)
    clients["rts"]["claude-code"] = _route("claude-code", "not_connected", connected=False)
    off = client_models.listing("claude-code")
    assert not off["fresh"] and off["at"] == at and off["error"] == "Sign in."
    assert [m["id"] for m in off["models"]] == ["default", "zephyr", "haiku"]

    clients["rts"]["claude-code"] = _route("claude-code")

    def broken(*a, **k):
        raise claude_code.Unavailable("Claude Code did not list its models in time")

    monkeypatch.setattr(claude_code, "run", broken)
    failed = client_models.listing("claude-code")
    assert not failed["fresh"] and failed["at"] == at and "in time" in failed["error"]
    assert len(failed["models"]) == 3
    # Never listed: nothing.
    never = client_models.last("kimi-code")
    assert never["models"] == [] and never["at"] is None


# Claude Code's answer to another request, or an error answer, is not a list.
def test_only_claude_codes_answer_to_this_request_is_read(monkeypatch):
    def run(args, *, timeout=60, input=None):
        out = [{"type": "control_response", "response": {"subtype": "success", "request_id": "other",
                                                         "response": {"models": CLAUDE_MODELS}}},
               {"type": "control_response", "response": {"subtype": "error", "request_id": "haskap-models",
                                                         "error": "not signed in"}}]
        return subprocess.CompletedProcess(args, 0, "\n".join(json.dumps(x) for x in out), "")

    monkeypatch.setattr(claude_code, "run", run)
    with pytest.raises(claude_code.Unavailable, match="not signed in"):
        claude_code.supported_models()


# A model the snapshot prices but prices.yaml and litellm do not: priced from the snapshot,
# labelled as such (the spending limit is enforced with it).
def test_a_listed_model_is_priced_from_the_snapshot(monkeypatch):
    monkeypatch.setattr(models_dev, "snapshot", lambda: SNAPSHOT)
    monkeypatch.setattr(prices, "_from_bundled", lambda m: None)
    p = prices.price_of("openai/gpt-7-nova")
    assert p is not None and p.rates.input == 2 and p.rates.output == 8
    assert "models.dev snapshot 2026-11-18" in p.source


# Choosing in the picker (harness.ui.model_picker.choose): a model the client lists becomes
# Haskap's model (its saved backups kept); one it does not list, or an effort the client does not
# take for it, is refused with nothing saved; Fable on a Claude Pro plan stays refused, because
# Claude Code bills it to usage credits without asking in non-interactive mode (Max includes it).
def test_choosing_sets_haskaps_model_and_keeps_its_controls(clients, monkeypatch):
    from harness.runtime import agent_profiles as ap
    from harness.subscription import claude_runtime
    from harness.ui import model_picker

    monkeypatch.setattr(claude_runtime, "_claude_tier", lambda: "pro")

    monkeypatch.setattr(models_dev, "snapshot", lambda: SNAPSHOT)
    fable = {"value": "claude-fable-5-1[1m]", "resolvedModel": "claude-fable-5-1", "displayName": "Fable",
             "description": "Fable 5.1 · Most capable for your hardest and longest-running tasks"}
    CLAUDE_MODELS.append(fable)
    try:
        client_models.listing("claude-code", refresh=True)
    finally:
        CLAUDE_MODELS.remove(fable)
    ok, got = model_picker.choose({"route": "claude-code", "model": "anthropic/claude-zephyr-9",
                                   "effort": "high"})
    assert ok == 200 and got["current"]["effort"] == "high", got
    assert ap.get("spec").primary == {"route": "claude-code", "model": "anthropic/claude-zephyr-9"}
    status, got = model_picker.choose({"route": "claude-code", "model": "anthropic/claude-opus-4-1"})
    assert status == 400 and "does not list this model" in got["error"]
    status, got = model_picker.choose({"route": "claude-code", "model": "anthropic/claude-haiku-5-5",
                                       "effort": "max"})
    assert status == 400 and "effort" in got["error"]
    status, got = model_picker.choose({"route": "claude-code", "model": "anthropic/claude-fable-5-1"})
    assert status == 400 and "usage credits" in got["error"], got
    assert ap.get("spec").primary["model"] == "anthropic/claude-zephyr-9"
    view = model_picker.models("claude-code")
    sec = next(p for p in view["plans"] if p["route"] == "claude-code")
    by = {r["id"]: r for r in sec["listing"]["models"]}
    assert by["zephyr"]["available"] is True
    fab = by["claude-fable-5-1[1m]"]
    # A blocked model carries a short tag for its row; the full reason is kept for its title.
    assert fab["available"] is False and fab["tag"] == "Needs usage credits" and "usage credits" in fab["reason"]


# The plan is what the client reports, on Haskap's ladders or not: Claude Code's "max", a tier
# never heard of, and a Codex plan type Haskap does not list are each kept exactly as reported,
# signed in, with every model the client lists available; never "unknown plan" or refused. The
# picker names it provider plus tier, title-cased, never the raw lowercase word.
@pytest.mark.parametrize("route,tier,name", [
    ("claude-code", "max", "Claude Max"), ("claude-code", "max_50x_ultra", "Claude Max 50x Ultra"),
    ("chatgpt", "enterprise_galaxy", "ChatGPT Enterprise Galaxy")])
def test_a_reported_tier_is_shown_as_reported_and_refuses_nothing(clients, monkeypatch, route, tier, name):
    from harness.providers import plan_names
    from harness.ui import model_picker

    monkeypatch.setattr(accounts, "_recorded_level", lambda rid, key_mode=None: tier if rid == route else "")
    monkeypatch.setattr(plan_names, "facts", lambda rid: {"tier": tier} if rid == route else {})
    t = accounts.plan_tier(route)
    assert t["name"] == tier and t["source"] == "provider", t
    assert accounts.plan_limits(route) == {}
    view = model_picker.models(route)
    sec = next(p for p in view["plans"] if p["route"] == route)
    assert sec["name"] == name and tier not in sec["name"], sec["name"]
    rows = sec["listing"]["models"]
    assert rows and all(r["available"] for r in rows if "fable" not in r["model"]), rows


# Each model once: Claude Code's "Default (recommended)" row is folded into the row of the model
# it resolves to, which carries the Default mark; the client's "Opus" row is named "Opus 5.5" with
# the rest of its line as the description (never "Opus Opus 5.5").
def test_the_default_is_marked_on_its_own_row_not_listed_twice():
    from harness.ui import model_picker

    rows = model_picker.rows_of([
        {"id": "default", "model": "anthropic/claude-opus-5-5", "name": "Default (recommended)",
         "description": "Opus 5.5 · Best for everyday, complex tasks", "default": True},
        {"id": "opus", "model": "anthropic/claude-opus-5-5", "name": "Opus",
         "description": "Opus 5.5 · Best for everyday, complex tasks", "default": False},
        {"id": "sonnet", "model": "anthropic/claude-sonnet-5-5", "name": "Sonnet",
         "description": "Sonnet 5.5 · Efficient for routine tasks", "default": False}])
    assert [(r["id"], r["name"], r["description"], r["default"]) for r in rows] == [
        ("opus", "Opus 5.5", "Best for everyday, complex tasks", True),
        ("sonnet", "Sonnet 5.5", "Efficient for routine tasks", False)]
    # A default that resolves to a model no other row lists stays, named for that model.
    alone = model_picker.rows_of([{"id": "default", "model": "anthropic/claude-x-1",
                                   "name": "Default (recommended)", "description": "X 1 · New", "default": True}])
    assert [(r["name"], r["default"]) for r in alone] == [("X 1", True)]


# Every connected connection is its own section in one answer, plans first, each named for its
# plan and saying it can be used; no Recent list (the model in use is ticked in its section).
def test_every_connection_is_a_section_and_there_is_no_recent_list(clients, monkeypatch):
    from harness.providers import plan_names
    from harness.ui import model_picker

    monkeypatch.setattr(plan_names, "facts", lambda rid: {"claude-code": {"tier": "max", "plan_tier": "max_20x"},
                                                          "chatgpt": {"tier": "pro"}}.get(rid, {}))
    view = model_picker.models()
    assert [(p["route"], p["name"], p["short"], p["kind"]) for p in view["plans"]] == [
        ("claude-code", "Claude Ultra", "Ultra", "plan"), ("chatgpt", "ChatGPT Pro (200)", "Pro", "plan")]
    assert all(p["status"]["usable"] and not p["big"] for p in view["plans"]), view["plans"]
    assert view["several"] is True and "recent" not in view and view["pins"] == []
    for route, model in (("claude-code", "anthropic/claude-haiku-5-5"), ("chatgpt", "openai/gpt-5.6-terra")):
        status, got = model_picker.choose({"route": route, "model": model})
        assert status == 200, got
    view = model_picker.models()
    assert "recent" not in view
    assert view["current"]["plan"] == "ChatGPT Pro (200)" and view["current"]["plan_short"] == "Pro"
    # No section lists a model twice; each row says who makes it.
    for p in view["plans"]:
        ms = [r["model"] for r in p["listing"]["models"]]
        assert len(ms) == len(set(ms)), ms
    assert {r["maker"] for p in view["plans"] for r in p["listing"]["models"]} == {"Anthropic", "OpenAI"}


# The owner's case: the Claude plan at its usage limit, the model in use on ChatGPT. The Claude
# plan keeps its section (it used to be left out: only connections usable now were listed), its
# header saying it is at its limit with the reset time, its last list shown with every row
# dimmed for the reason. A plan whose list was never read shows Haskap's pinned list.
def test_a_plan_at_its_limit_keeps_its_section_with_the_reason(clients, monkeypatch):
    import time

    from harness.ui import model_picker

    client_models.listing("claude-code")
    client_models.listing("chatgpt")
    status, got = model_picker.choose({"route": "chatgpt", "model": "openai/gpt-5.6-terra"})
    assert status == 200, got
    reset = time.time() + 3 * 3600
    st = accounts.limit_state({"at": time.time(), "reset_at": reset})
    clients["rts"]["claude-code"] = accounts.Route(
        providers.adapter("claude-code"), True, True, "limited",
        accounts.limit_reason(providers.adapter("claude-code"), st), limit=st)
    view = model_picker.models()
    claude = next(p for p in view["plans"] if p["route"] == "claude-code")
    assert [p["route"] for p in view["plans"]] == ["claude-code", "chatgpt"]
    assert claude["status"]["usable"] is False and claude["status"]["words"] == "at its limit", claude["status"]
    assert claude["status"]["reset_at"] == pytest.approx(reset) and "usage limit" in claude["status"]["reason"]
    rows = claude["listing"]["models"]
    assert [r["id"] for r in rows] == ["default", "zephyr", "haiku"]
    assert not any(r["available"] for r in rows) and {r["tag"] for r in rows} == {"At its limit"}, rows
    # Signed out, and never listed: the catalogue's own Claude models, dimmed, "signed out".
    client_models._store("claude-code", {})
    clients["rts"]["claude-code"] = accounts.Route(providers.adapter("claude-code"), True, True, "expired",
                                                   "Sign in to Claude again.")
    view = model_picker.models()
    claude = next(p for p in view["plans"] if p["route"] == "claude-code")
    assert claude["status"]["words"] == "signed out" and claude["listing"].get("pinned_list"), claude
    assert "anthropic/claude-opus-5-5" in [r["model"] for r in claude["listing"]["models"]]
    assert not any(r["available"] for r in claude["listing"]["models"])
    # Turned off: still listed, saying so.
    clients["rts"]["claude-code"] = accounts.Route(providers.adapter("claude-code"), True, False, "not_permitted",
                                                   "Turned off.", switch=False)
    claude = next(p for p in model_picker.models()["plans"] if p["route"] == "claude-code")
    assert claude["status"]["words"] == "turned off", claude["status"]


# A big list (OpenRouter's whole published list): each row's maker from its id, the section
# marked big, and Suggested names at most six models it lists, the catalogue's own first.
def test_a_big_list_has_makers_and_suggested(clients):
    from harness.ui import model_picker

    rows = client_models.pinned_list("openrouter")["models"]
    assert len(rows) > 300 and all(r["model"].startswith("openrouter/") for r in rows)
    made = {model_picker.maker("openrouter", r) for r in rows}
    assert {"Anthropic", "OpenAI", "Google", "Qwen", "Mistral", "DeepSeek"} <= made, made
    clients["rts"]["openrouter"] = _route("openrouter")
    client_models.note("openrouter", rows)
    view = model_picker.models()
    sec = next(p for p in view["plans"] if p["route"] == "openrouter")
    assert sec["kind"] == "api" and sec["big"] and 1 <= len(sec["suggested"]) <= model_picker.SUGGESTED, sec["suggested"]
    listed = {r["model"] for r in sec["listing"]["models"]}
    assert set(sec["suggested"]) <= listed
    assert [p["route"] for p in view["plans"]] == ["claude-code", "chatgpt", "openrouter"]


# A star is kept with Haskap's state, newest first, and taken off again.
def test_stars_are_kept_newest_first(clients):
    from harness.ui import model_picker

    assert model_picker.pin("chatgpt", "openai/gpt-7-nova", True) == [{"route": "chatgpt", "model": "openai/gpt-7-nova"}]
    model_picker.pin("claude-code", "anthropic/claude-haiku-5-5", True)
    assert [p["model"] for p in model_picker.models()["pins"]] == ["anthropic/claude-haiku-5-5", "openai/gpt-7-nova"]
    assert model_picker.pin("chatgpt", "openai/gpt-7-nova", False) == [
        {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}]
