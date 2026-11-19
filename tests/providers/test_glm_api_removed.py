# tests/providers/test_glm_api_removed.py
# Purpose: Checks that the paid GLM API is not a connection Haskap supports
#   (Adapter.unsupported) while the GLM Coding Plan is unchanged.
# Used by: pytest (scripts/run_tests.py collects it).
#
# What is held, each as a person or a run meets it:
# - it is offered nowhere: no card, no picker connection, no picker option;
# - a saved agent choice of a GLM API model stays saved, says that Haskap does
#   not offer a GLM API key connection and where GLM is (the GLM Coding Plan, or
#   OpenRouter if connected: checked below), is never eligible, and
#   nothing is substituted for it: the agent's own next backup is used, or the
#   agent is Unavailable with that reason (and a run's setup refuses it);
# - a new choice of it, or a new GLM API key, is refused; a GLM API key saved
#   before stays stored and unused, the GLM card offers to delete it, and
#   deleting it leaves the GLM Coding Plan key alone; the Coding Plan key does
#   not ask to be told apart from it;
# - nothing is sent on it: the egress proxy refuses a request on it unsent, and
#   a role on it through the production path fails with the route's refusal
#   and is charged nothing; research's web search does not use its key
#   (tests/research_vision/test_research_search.py), and neither GLM key
#   reaches a child process (tests/security/test_env_exposure.py);
# - old records that name it still read: its name, its models and prices.

from __future__ import annotations

import dataclasses
import json
import urllib.error
import urllib.request

import pytest

from harness import providers
from harness.providers import accounts, availability, connections
from harness.runtime import agent_profiles as ap
from harness.runtime import provider_keys
from harness.runtime import proxy as proxy_mod
from harness.runtime.proxy import Proxy
from tests.support import provider_standin, zai_standin

GLM = {"route": "glm", "model": "glm/glm-5.3"}
PLAN = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}
REASON = ("Haskap does not offer a GLM API key connection; choose GLM on the GLM Coding Plan, "
          "or through OpenRouter if you have it connected.")


# Provides a scratch XDG layout (config, state, data, cache) under tmp_path as
# the working directory; returns tmp_path. Function scope.
@pytest.fixture
def home(tmp_path, monkeypatch):
    for k in ("CONFIG", "STATE", "DATA", "CACHE"):
        monkeypatch.setenv(f"XDG_{k}_HOME", str(tmp_path / k.lower()))
    monkeypatch.setenv("HASKAP_LAYOUT", "xdg")
    monkeypatch.chdir(tmp_path)
    return tmp_path


# Provides use(supported), which swaps the adapter registry so the GLM API is
# supported (as in an earlier version, to save what a person saved then) or
# not; restored after the test. Function scope.
@pytest.fixture
def supported_before(monkeypatch):
    # Replaces providers._ADAPTERS with the GLM API marked supported or not.
    def use(supported: bool) -> None:
        adapters = tuple(dataclasses.replace(a, unsupported="" if supported else
                                             providers.GLM_API_UNSUPPORTED)
                         if a.id == "glm" else a for a in providers._ADAPTERS)
        monkeypatch.setattr(providers, "_ADAPTERS", adapters)
    return use


# Returns every connection as connected and usable, except the GLM API judged
# as this version judges it, so a choice is judged on the GLM API alone.
def _ready_routes() -> dict:
    from harness.workflow.agents import static_routes

    rts = static_routes()
    if providers.adapter("glm").unsupported:
        rts["glm"] = accounts.routes()["glm"]
    return rts


# The GLM card holds only the GLM Coding Plan, the GLM API is in no connection
# list or picker, a GLM API model is unavailable as "unsupported" with the
# reason, and the Coding Plan model is available.
def test_the_glm_api_is_offered_nowhere_and_the_coding_plan_stays(home):
    assert [r["id"] for c in providers.cards() if c["id"] == "glm" for r in c["routes"]] \
        == ["glm-coding"]
    assert "glm" not in {c["id"] for c in connections.connections()}
    assert "glm-coding" in {c["id"] for c in connections.connections()}
    rts = _ready_routes()
    for pid in ("builder", "lead-builder", "reviewer-security", "planner"):
        offered = {o["route"] for o in availability.options(pid, rts)}
        assert "glm" not in offered and "glm-coding" in offered
    a = availability.of(GLM, ("tool_calls",), rts=rts)
    assert (a["available"], a["kind"], a["reason"]) == (False, "unsupported", REASON)
    assert availability.of(PLAN, ("tool_calls",), rts=rts)["available"] is True


# What the reason says is so: with an OpenRouter key saved, OpenRouter's GLM-5.3 and
# GLM-5.3-Flash are Available (models.yaml openrouter/z-ai/...), each GLM's own model
# (family zai, not OpenRouter's).
def test_the_reasons_other_ways_to_glm_hold(home):
    provider_keys.save("openrouter", "sk-or-v1-fixture-glm-0000000001")
    for ref in ("openrouter/z-ai/glm-5.3", "openrouter/z-ai/glm-5.3-flash"):
        a = availability.of({"route": "openrouter", "model": ref}, ("tool_calls",))
        assert a["available"] is True, a
        assert providers.family_of(ref) == "zai", ref
    assert availability.of(PLAN, ("tool_calls",), rts=_ready_routes())["available"] is True


# A GLM API choice saved while it was supported stays saved, is unavailable
# with the reason, and the agent uses its own next backup or is Unavailable;
# saving the profile again keeps it, and a new choice of it is refused and
# writes nothing.
def test_a_saved_choice_stays_saved_says_why_and_nothing_takes_its_place(home, supported_before):
    supported_before(True)
    ap.save("builder", GLM, [{"route": "anthropic", "model": "anthropic/claude-sonnet-5"}],
            rts=_ready_routes())
    ap.save("reviewer-security", GLM, [], rts=_ready_routes())
    supported_before(False)
    rts = _ready_routes()

    view = ap.view("builder", rts)
    assert view["saved"]["primary"] == GLM, "the saved choice is kept as saved"
    assert (view["chain"][0]["available"], view["chain"][0]["kind"], view["chain"][0]["reason"]) \
        == (False, "unsupported", REASON)
    st = availability.agent_status("builder", ap.get("builder").chain(),
                                   availability.Context("run"), rts=rts)
    assert (st["index"], st["route"]) == (1, "anthropic"), "its own next backup, nothing else"

    only = availability.agent_status("reviewer-security", ap.get("reviewer-security").chain(),
                                     availability.Context("setup"), rts=rts)
    assert only["available"] is False and only["route"] is None
    assert only["reason"] == REASON.rstrip(".") + "." and only["entries"][0]["kind"] == "unsupported"

    # Saving the profile again keeps the saved entry; a new choice of it is refused.
    ap.save("builder", GLM, [{"route": "anthropic", "model": "anthropic/claude-sonnet-5"}], rts=rts)
    assert ap.get("builder").chain()[0] == GLM
    with pytest.raises(ap.SelectionRefused) as refused:
        ap.save("planner", GLM, [], rts=rts)
    assert REASON in json.dumps(refused.value.problems)
    assert ap.get("planner") is None, "nothing written"


# A new GLM API key is refused while an old one is kept unused; the Coding Plan
# card offers to delete the old key (masked), and deleting it leaves the Coding
# Plan key in place.
def test_a_new_glm_api_key_is_refused_and_an_old_one_is_kept_unused_until_deleted(
        home, supported_before):
    old, plan = "zai-old-api-key-" + "a" * 24, "zai-plan-key-" + "b" * 24
    supported_before(True)
    provider_keys.save("glm", old)
    supported_before(False)
    with pytest.raises(provider_keys.KeyError_):
        provider_keys.save("glm", "zai-new-api-key-" + "c" * 24)
    assert provider_keys.saved_key("ZAI_API_KEY") == old, "the old key is untouched"
    # The plan's key is saved without being told apart from the unused one.
    provider_keys.save("glm-coding", old)
    provider_keys.save("glm-coding", plan)

    rts = accounts.routes()
    assert rts["glm"].state == "unsupported" and not rts["glm"].usable
    card = connections.route_entry(rts["glm-coding"], rts)
    [left] = card["unused_keys"]
    assert left["route"] == "glm" and left["can_delete"] and left["masked"].endswith(old[-4:])
    assert old not in json.dumps(card)

    out = accounts.disconnect("glm")
    assert out["removed"]
    assert provider_keys.saved_key("ZAI_API_KEY") is None
    assert provider_keys.saved_key("ZAI_CODING_API_KEY") == plan, "the plan's key stays"
    rts = accounts.routes()
    assert "unused_keys" not in connections.route_entry(rts["glm-coding"], rts)


# Posts `body` to the proxy's /chat/completions with the run token and returns
# the HTTP status.
def _post(base: str, token: str, body: dict) -> int:
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(),
                                 method="POST")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


# Boundary: the egress proxy. A request on a GLM API grant is refused with 403,
# and neither the Z.ai stand-in nor any other provider receives anything.
def test_a_request_on_the_glm_api_is_refused_unsent_whatever_a_run_holds(monkeypatch, tmp_path):
    srv, other = zai_standin.start(), provider_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "glm", srv.base)
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", other.base + "/v1")
    log = tmp_path / "proxy.jsonl"
    p = Proxy({"ZAI_API_KEY": zai_standin.KEY}, log_path=log, run_id="run-g").start()
    try:
        token, _ = p.state.mint(role="builder", adapter="glm")
        status = _post(p.base_url, token, {"model": "glm-5.3",
                                           "messages": [{"role": "user", "content": "hi"}]})
    finally:
        p.stop()
        srv.shutdown()
        other.shutdown()
    assert status == 403
    assert srv.requests == [] and other.posts == [], "nothing reached any provider"
    rows = [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []
    assert all(r.get("status") in (0, 403, None) for r in rows)


# Through the production path (run_traced_role, the SDK, the egress proxy, the
# run's ledger), a role on the GLM API with its key saved and an allowance
# fails with the route's refusal: no request reaches Z.ai, the one refused
# request is not retried or charged, the ledger is untouched and the key is
# written to no file.
def test_a_role_on_the_glm_api_is_refused_unsent_and_costs_nothing(glm_api, tmp_path, config):
    from tests.support.glm_fixture import FINISH, RoleRun

    glm_api.replies = [{"finish": FINISH}]
    run = RoleRun(tmp_path, config, spec={"num_retries": 2})
    assert run.out is None and run.error is not None
    assert "does not offer a GLM API key connection" in str(run.error)
    assert glm_api.requests == [] and glm_api.posts == [], "nothing reached Z.ai"
    [row] = run.rows()      # one request, refused, not retried
    assert row["status"] == 403 and not row.get("calculated_usd"), row
    assert row["provider"] == "glm" and row["reason"].startswith(
        providers.GLM_API_UNSUPPORTED), row
    assert run.ledger.usd == 0.0 and dict(run.ledger.inflight) == {}
    for f in run.files():
        assert glm_api.key.encode() not in f.read_bytes(), f


# The GLM adapters' default settings stay within what Z.ai accepts: a
# temperature in 0..1 and an output limit no GLM model exceeds.
def test_a_glm_model_with_no_settings_of_its_own_gets_settings_z_ai_accepts():
    from harness.catalog import enforcement
    from harness.workflow.v4 import ADAPTER_DEFAULTS

    most = min(enforcement.model_info(m)["max_output"] for m in enforcement.known_models()
               if m.startswith("glm/"))
    for adapter in ("glm", "glm-coding"):
        d = ADAPTER_DEFAULTS[adapter]
        assert 0 <= d["temperature"] <= 1 and 0 < d["max_output_tokens"] <= most, adapter


# Old records naming the GLM API still read: its name, connection label, model
# info, pinned prices and entry label.
def test_old_records_that_name_the_glm_api_still_read():
    from harness.catalog.enforcement import model_info
    from harness.record import prices
    from harness.ui.troubleshooting import connection_of

    assert providers.adapter("glm").name == "GLM API"
    assert connection_of("glm") == "GLM API"
    assert model_info("glm/glm-5.3")["name"] == "GLM-5.3"
    assert prices.snapshot_for(["glm/glm-5.3"]), "its pinned prices still price old runs"
    assert availability.entry_label(GLM) == "GLM-5.3 · GLM API (API)"


# A saved GLM API backup is not counted as a paid route and asks for no
# allowance.
def test_a_saved_glm_api_backup_is_no_paid_route_and_asks_no_allowance():
    from harness.agents import chain

    params = {"agents": {"builder": {"profile": "builder", "chain": [
        {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}, GLM]}}}
    summary = chain.routing_summary({"parameters": params})
    assert summary["possible_api_routes"] == [] and summary["api_assigned"] == []
    assert summary["requires_allowance"] is False
    assert not any(b["route"] == "glm" for s in summary["subscription_with_backup"]
                   for b in s["backups"])
