# tests/providers/test_disconnect_in_run.py
# Purpose: Checks disconnecting a connection a run is using, on the production
#   call path (an agent's saved chain, the run's egress proxy, the real agent
#   SDK client with its own retries) with the API stand-ins.
# Used by: pytest (scripts/run_tests.py collects it).
#
# - An agent's call on the Anthropic API whose connection is disconnected while
#   its request is answered: its next request is not sent, the call goes on with
#   the next entry of its saved chain (told what was done), the command it ran
#   stays done once, and the request on its way is recorded as in flight.
# - Every connection of a chain disconnected: the call pauses with its work
#   saved; connecting again resumes nothing and spends nothing, and the saved
#   chain is unchanged.
# - A nested helper on Kimi Platform disconnected mid-work: its next request is
#   not sent, and it goes on with its own next entry.

from __future__ import annotations

import json
import time

import pytest

from harness import delegation as dlg
from harness.agents import chain
from harness.providers import accounts, api_limits
from harness.runtime import provider_keys as pk
from harness.subscription import plan_role
from tests.delegation.test_delegation_agents import ANTHROPIC, _chain
from tests.delegation.test_delegation_hierarchy import (
    _lead,
    _lead_builder_agents,
    needs_shell,
)
from tests.providers import test_connection_switch as _switch
from tests.providers.test_connection_switch import GPT, KIMI, SONNET, _worktree, world
from tests.support.chain_world import agent, entry
from tests.support.delegation_world import (
    BUILT,
    Connections,
    Hierarchy,
    Plan,
    call,
    events,
    finish,
    first_user,
)

apis, keys, kimi_api = _switch.apis, _switch.keys, _switch.kimi_api
kimi_posts = _switch.kimi_posts
KIMI_ENTRY = ("kimi", "kimi/kimi-k3")      # a helper's Kimi Platform entry


# Returns the run's proxy.jsonl records as dicts.
def _rows(run_dir) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "proxy.jsonl").read_text().splitlines()]


# The Anthropic API disconnected while it answers: no further Anthropic request
# is sent, the call finishes on OpenAI told of its earlier attempt, the command
# ran once, the in-flight request is kept and later ones are refused unsent with
# 403, no refusal is recorded against the key, and the saved chain is unchanged.
def test_disconnected_while_a_call_runs_no_new_request_goes_through_it_and_done_work_stays_once(
        tmp_path, config, monkeypatch, apis, keys):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role

    wt = _worktree(tmp_path)
    w = world(tmp_path, config, monkeypatch, {"builder-a": agent(
        "builder", entry("anthropic", SONNET), entry("openai", GPT))})
    frozen = json.dumps(w.definition, sort_keys=True)
    acked: list[float] = []

    # Scripted stand-in answer: on the Anthropic request it disconnects Anthropic
    # and asks for one terminal command; otherwise it finishes.
    def script(provider, body, n):
        if provider == "anthropic":
            # The person disconnects the Anthropic API while this request is answered.
            out = accounts.disconnect("anthropic")
            assert out["applied"]["unconfirmed"] == []
            acked.append(time.monotonic())
            return {"tool": "terminal", "args": {"command": "echo once >> effects.txt"}}
        return {"tool": "finish", "args": {"message": "done", "implemented": True,
                                           "what_changed": "finished it"}}

    apis.srv.script = script
    out, _ = w.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
                    message="Add notes.", workspace=wt.path)

    assert out is not None and out.implemented
    assert len(apis.posts("anthropic")) == 1, "no request after the Disconnect"
    assert (wt.path / "effects.txt").read_text().splitlines() == ["once"], "done once, kept"
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"]) == ("anthropic", "openai")
    assert hop["cause"]["code"] == chain.DISCONNECTED
    text = json.dumps(apis.posts("openai")[0]["body"])
    assert "earlier attempt" in text and "Add notes." in text
    rows = [r for r in _rows(w.run_dir) if r["provider"] == "anthropic"]
    sent = [r for r in rows if r.get("sent_mono")]
    assert [r["sent_mono"] < acked[0] for r in sent] == [True]
    assert [r["in_flight_when_disconnected"] for r in sent] == [True], "on its way: kept"
    refused = [r for r in rows if r["status"] == 403]
    assert refused and all(r["sent_mono"] is None and "disconnected" in r["reason"]
                           for r in refused)
    # Disconnecting is not a refusal by Anthropic: nothing is kept against a key.
    assert api_limits.record("anthropic") is None
    assert json.dumps(w.definition, sort_keys=True) == frozen
    assert not accounts.routes()["claude-code"].disconnected


# With both entries of the chain disconnected, the call raises PlanPaused for
# credentials with both entries not connected and nothing sent; saving the keys
# again resumes nothing and spends nothing, and the next call is answered.
def test_every_connection_disconnected_pauses_with_work_saved_and_reconnecting_starts_nothing(
        tmp_path, config, monkeypatch, kimi_api, apis, keys):
    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("anthropic", SONNET), entry("kimi", KIMI))})
    frozen = json.dumps(w.definition, sort_keys=True)
    for r in ("anthropic", "kimi"):
        accounts.disconnect(r)
    with pytest.raises(plan_role.PlanPaused) as paused:
        w.call("research")
    stop = paused.value
    assert stop.reason == "credentials" and stop.chain["connection"] is True
    assert [e["problem"] for e in stop.chain["entries"]] == ["not_connected", "not_connected"]
    assert apis.posts() == [] and kimi_posts(kimi_api) == []
    spent, billing = w.ledger.usd, w.billing_rows()
    # Connected again (keys saved): nothing resumes, nothing is spent.
    pk.save("anthropic", _switch.KEYS["anthropic"])
    pk.save("kimi", _switch.KEYS["kimi"])
    time.sleep(1.0)
    assert apis.posts() == [] and kimi_posts(kimi_api) == []
    assert w.ledger.usd == spent and w.billing_rows() == billing
    assert json.dumps(w.definition, sort_keys=True) == frozen
    out, _ = w.call("research")
    assert out is not None and len(apis.posts("anthropic")) == 1


# ------------------------------------------------------------------ a nested helper

# Provides a delegation Hierarchy with a scripted Plan and stand-in Connections;
# afterwards closes them and asserts the plan recorded no errors. Function
# scope.
@pytest.fixture
def hierarchy(tmp_path, config, monkeypatch):
    plan = Plan()
    conns = Connections(monkeypatch, plan, home=tmp_path)
    w = Hierarchy(tmp_path, config)
    w.plan, w.conns = plan, conns
    yield w
    conns.close()
    assert plan.errors == [], plan.errors


# A helper on Kimi Platform disconnected during its first answer: no further
# Kimi request is sent, the helper finishes on Anthropic, its first command ran
# once, and the proxy record keeps the in-flight request and refuses later ones
# unsent with 403.
@needs_shell
def test_a_helper_disconnected_mid_work_stops_sending_and_goes_on_with_its_next_entry(hierarchy):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role

    w = hierarchy
    p = w.plan
    p.agent("Change one file",
            call("delegate", operation="assign", task="Write a.txt and b.txt",
                 scope=["a.txt", "b.txt"], wait=True),
            call("delegate", operation="integrate", id="d1"), BUILT)
    p.agent("ASSIGNMENT d1", call("terminal", command="echo a >> a.txt"),
            call("terminal", command="echo again >> a.txt"), on="kimi")
    p.agent("ASSIGNMENT d1", call("terminal", command="echo b > b.txt"),
            finish(report="wrote both", changed_files=["a.txt", "b.txt"]), on="anthropic")
    answer = w.conns.kimi.script
    acked: list[float] = []

    # Scripted Kimi answer that disconnects Kimi Platform when it answers the
    # helper's assignment and notes the time.
    def kimi(body):
        step = answer(body)
        if first_user(body).startswith("ASSIGNMENT d1"):
            accounts.disconnect("kimi")
            acked.append(time.monotonic())
        return step

    w.conns.kimi.script = kimi
    out, _ = w.run(agents=_lead_builder_agents(_chain(KIMI_ENTRY, ANTHROPIC)),
                   limits=dlg.Limits(enabled=True, max_depth=1, max_children=2),
                   **_lead(w, Role.BUILDER, BuilderOut, "Change one file.", "openai/gpt-5.6-terra",
                           stage="build", builder_id="builder-a", workspace=w.wt.path))
    assert out is not None
    assert len(w.conns.posts("kimi")) == 1, "no request after the Disconnect"
    assert (w.wt.path / "a.txt").read_text().splitlines() == ["a"], "done once, not again"
    assert (w.wt.path / "b.txt").read_text().strip() == "b"
    node = w.tree.nodes["d1"]
    assert [e["route"] for e in node.entries] == ["kimi", "anthropic"]
    [hop] = events(w.run_dir, "chain_transition")
    assert hop["cause"]["code"] == chain.DISCONNECTED
    rows = [r for r in _rows(w.run_dir) if r["provider"] == "kimi"]
    assert [r["in_flight_when_disconnected"] for r in rows if r["sent_mono"]] == [True]
    refused = [r for r in rows if r["status"] == 403]
    assert refused and all(r["sent_mono"] is None and "disconnected" in r["reason"]
                           for r in refused)
    assert len(w.plan.steps[("ASSIGNMENT d1", "kimi")]) == 1
