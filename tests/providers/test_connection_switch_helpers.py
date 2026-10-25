# tests/providers/test_connection_switch_helpers.py
# Purpose: Checks that a nested helper's own chain follows the "Use this
#   connection" switch.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A helper runs on its own saved chain (harness.delegation): a connection the
# person turned off is passed over for the helper's next entry, never for an
# entry outside its chain, and the lead's own connection is untouched. Turned
# off while the helper works, its next request is not sent; the helper goes on
# with its next entry, told what it did, and every family that worked on it
# stays its author (what a reviewer's independence is judged on). Production
# path, stand-in providers (tests/support/delegation_world.py).

from __future__ import annotations

import json
import time

import pytest

from harness import delegation as dlg
from harness.agents import chain
from harness.providers import accounts
from tests.delegation.test_delegation_agents import ANTHROPIC, _chain
from tests.delegation.test_delegation_hierarchy import (
    _lead,
    _lead_builder_agents,
    needs_shell,
)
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

KIMI = ("kimi", "kimi/kimi-k3")      # Kimi Platform, an API route with a stand-in


# Provides a delegation Hierarchy with a scripted Plan and stand-in Connections;
# afterwards closes the connections and asserts the plan recorded no errors.
# Function scope.
@pytest.fixture
def world(tmp_path, config, monkeypatch):
    plan = Plan()
    conns = Connections(monkeypatch, plan, home=tmp_path)
    w = Hierarchy(tmp_path, config)
    w.plan, w.conns = plan, conns
    yield w
    conns.close()
    assert plan.errors == [], plan.errors


# Runs the lead builder (builder-a, on OpenAI) with delegation enabled (depth 1,
# two children) and returns world.run's result.
def _run(world, agents):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role

    return world.run(
        agents=agents, limits=dlg.Limits(enabled=True, max_depth=1, max_children=2),
        **_lead(world, Role.BUILDER, BuilderOut, "Change one file.", "openai/gpt-5.6-terra",
                stage="build", builder_id="builder-a", workspace=world.wt.path))


# With Kimi Platform turned off before the run, the helper runs on its next
# entry (Anthropic): nothing is sent to Kimi, the lead stays on OpenAI, the
# chain is unchanged, one chain transition records "not_permitted", and the
# integrated work's family is Anthropic.
@needs_shell
def test_a_helper_whose_connection_is_off_runs_on_its_own_next_entry(world):
    accounts.set_permitted("kimi", False)
    agents = _lead_builder_agents(_chain(KIMI, ANTHROPIC))
    frozen = [dict(e) for e in agents["builder-a.h0"]["chain"]]
    p = world.plan
    p.agent("Change one file",
            call("delegate", operation="assign", task="Write a.txt", scope=["a.txt"], wait=True),
            call("delegate", operation="integrate", id="d1"), BUILT)
    p.agent("ASSIGNMENT d1", call("terminal", command="echo a > a.txt"),
            finish(report="wrote a.txt", changed_files=["a.txt"]))
    out, _ = _run(world, agents)
    assert out is not None
    c = world.conns
    assert c.posts("kimi") == [], "nothing was sent through the connection that is off"
    assert {first_user(x["body"])[:13] for x in c.posts("anthropic")} == {"ASSIGNMENT d1"}
    assert len(c.posts("openai")) >= 1 and all(
        not first_user(x["body"]).startswith("ASSIGNMENT") for x in c.posts("openai")), \
        "the lead is on its own connection, and the helper never moved to it"
    node = world.tree.nodes["d1"]
    assert [e["route"] for e in node.entries] == ["anthropic"]
    assert node.chain == [{**e, **{k: v for k, v in x.items() if k not in e}}
                          for e, x in zip(frozen, node.chain, strict=True)], "chain as recorded"
    [hop] = events(world.run_dir, "chain_transition")
    assert (hop["agent_id"], hop["from_route"], hop["to_route"]) == ("builder-a.h0", "kimi",
                                                                      "anthropic")
    assert hop["cause"]["route_state"] == "not_permitted"
    rows = world.tree.integrated_by("builder-a", round=1)
    assert {r["family"] for r in rows} == {"anthropic"}


# Kimi Platform turned off while it answers the helper's first request: no
# further Kimi request is sent, the helper continues on Anthropic told of its
# earlier attempt, both families are recorded as authors, and the proxy record
# shows the in-flight request kept and later ones refused unsent with 403.
@needs_shell
def test_a_helper_turned_off_mid_work_stops_sending_and_both_families_are_its_authors(world):
    p = world.plan
    p.agent("Change one file",
            call("delegate", operation="assign", task="Write a.txt and b.txt",
                 scope=["a.txt", "b.txt"], wait=True),
            call("delegate", operation="integrate", id="d1"), BUILT)
    p.agent("ASSIGNMENT d1", call("terminal", command="echo a >> a.txt"),
            call("terminal", command="echo again >> a.txt"), on="kimi")
    p.agent("ASSIGNMENT d1", call("terminal", command="echo b > b.txt"),
            finish(report="wrote both", changed_files=["a.txt", "b.txt"]), on="anthropic")
    answer = world.conns.kimi.script
    acked: list[float] = []

    # Scripted Kimi answer that turns Kimi Platform off when it answers the
    # helper's assignment and notes the time.
    def kimi(body):
        # The person turns Kimi Platform off while it answers the helper's first request.
        step = answer(body)
        if first_user(body).startswith("ASSIGNMENT d1"):
            accounts.set_permitted("kimi", False)
            acked.append(time.monotonic())
        return step

    world.conns.kimi.script = kimi
    out, _ = _run(world, _lead_builder_agents(_chain(KIMI, ANTHROPIC)))
    assert out is not None
    assert len(world.conns.posts("kimi")) == 1, "no request after the switch went off"
    assert (world.wt.path / "a.txt").read_text().splitlines() == ["a"], "done once, not again"
    assert (world.wt.path / "b.txt").read_text().strip() == "b"
    node = world.tree.nodes["d1"]
    assert [e["route"] for e in node.entries] == ["kimi", "anthropic"]
    [hop] = events(world.run_dir, "chain_transition")
    assert hop["cause"]["code"] == chain.TURNED_OFF
    assert "earlier attempt" in first_user(world.conns.posts("anthropic")[0]["body"])
    rows = world.tree.integrated_by("builder-a", round=1)
    assert {r["family"] for r in rows} == {"moonshot", "anthropic"}, \
        "both families wrote it: a reviewer from either is not independent"
    # Its second scripted step on Kimi Platform was never asked for.
    assert len(world.plan.steps[("ASSIGNMENT d1", "kimi")]) == 1
    # On the run's record: the request on its way when the switch went off was
    # sent before it was acknowledged and answered after (in flight, kept);
    # the helper's next one was refused unsent.
    rows = [json.loads(x) for x in (world.run_dir / "proxy.jsonl").read_text().splitlines()]
    kimi_rows = [r for r in rows if r["provider"] == "kimi"]
    assert [r["sent_mono"] < acked[0] for r in kimi_rows if r["sent_mono"]] == [True]
    assert [r["in_flight_when_turned_off"] for r in kimi_rows if r["sent_mono"]] == [True]
    refused = [r for r in kimi_rows if r["status"] == 403]
    assert refused and all(r["sent_mono"] is None and "turned off" in r["reason"]
                           for r in refused)
