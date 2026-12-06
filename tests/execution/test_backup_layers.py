# tests/execution/test_backup_layers.py
# Purpose: Checks that every position of an agent's backup chain (up to six) is used in real
#   fallback resolution, judged by the one per-entry check, and never sent when it refuses.
# Used by: pytest (scripts/run_tests.py collects it); tests/planning/test_profile_positions.py
#   imports models_for and table.
# The oracle (`expected`) is written from the fallback rules, not from the implementation:
# - a position is used, in order, only when its connection is connected and turned on, not
#   at a recorded limit, may run the role unattended (every connection here may:
#   docs/models/providers-policy.md), and, for a paid API at any position (the primary
#   included), the run approved an allowance;
# - an exhausted allowance or a failed sign-in skips every later position on that
#   connection without a request, as does a rate limit or outage on a subscription; on a
#   paid API those skip only the model, and a failure of one model (not served, not in the
#   plan) leaves the connection's other models eligible;
# - an outcome that is the task's own ends the call where it is;
# - when nothing is left the run pauses if a limit or a connection the person can put right
#   is among the reasons, and fails otherwise.
# Calls go through the production chain loop (sdk_stages._chained_call, chain.evaluate,
# availability.entry_check, the dispatch decision). The stand-in transport is what the loop
# hands an eligible position to, and it records every position it was given. The connections
# are the accounts.Route rows a run would read, built per case.

from __future__ import annotations

import asyncio
import random
from pathlib import Path

import pytest

from harness import providers
from harness.agents import chain as chain_mod
from harness.agents import sdk_stages
from harness.config import ModelSpec
from harness.models import Role
from harness.providers import accounts, availability, route_policy
from harness.subscription import classify, plan_role
from harness.subscription import policy as plan_policy

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
ROUTES = ("claude-code", "chatgpt", "glm-coding", "kimi-code", "anthropic", "openai", "kimi")
STATES = ("ready", "ready", "ready", "off", "disconnected", "limited")
# What a position the transport was given answers: the classify kind of its
# failure, "ok", or "task" (the role's own failure, never a reason to move).
OUTCOMES = {"ok": None, "exhausted": classify.EXHAUSTED, "rate": classify.LIMITED,
            "outage": classify.OUTAGE, "auth": classify.AUTH, "unsupported": classify.UNSUPPORTED,
            "task": None}


# The role could not finish its work: the task's failure, not the connection's, so the
# chain does not move on.
class TaskFailed(RuntimeError):
    pass


# The connections as a run reads them, each in the state given (ready when not named) and
# with the modes its route policy refuses.
# Returns: route id to accounts.Route, for every registered connection.
def table(states: dict[str, str]) -> dict:
    out = {}
    for rid, a in providers.registry().items():
        st = states.get(rid, "ready")
        if a.unsupported:
            r = accounts.Route(a, True, True, "unsupported", a.unsupported)
        elif st == "off":
            r = accounts._off(a)
        elif st == "disconnected":
            r = accounts._gone(a)
        elif st == "limited":
            r = accounts.Route(a, True, True, "limited", "At its usage limit.",
                               limit={"limited": True, "reset_at": None})
        else:
            r = accounts.Route(a, True, True, "ready")
        modes = {m: why for m in (route_policy.INTERACTIVE, route_policy.UNATTENDED)
                 if (why := route_policy.reason(rid, m))}
        out[rid] = accounts.Route(**{**r.__dict__, "refused_modes": modes or None})
    return out


# The models that can do `profile`'s work on `route`, available or restricted with every
# connection ready, in the order the registry lists them.
def models_for(route: str, profile: str) -> list[str]:
    needs = chain_mod.AgentChain("x", profile, "x", ()).needs
    ready = table({})
    return [m for m in availability.route_models(route)
            if availability.of({"route": route, "model": m}, needs, rts=ready)["kind"]
            in ("available", "restricted")]


# Up to two models per connection in ROUTES that can do `profile`'s work there.
def pool(profile: str) -> list[tuple[str, str]]:
    return [(rid, m) for rid in ROUTES for m in models_for(rid, profile)[:2]]


# The fallback rules applied by hand: the oracle for a chain of (route, model) entries.
# Inputs: connection `states`, the approved `allowance` (0 for none), and the outcome name each
#   position answers with when sent.
# Returns: (positions sent, in order; "ok", "task", "paused" or "failed").
def expected(entries, states, allowance, outcomes):
    sent, blocked_routes, blocked = [], set(), set()
    limit = connection = False
    for i, (route, model) in enumerate(entries):
        st = states.get(route, "ready")
        api = providers.adapter(route).route == providers.API
        if st == "limited":
            limit = True
            continue
        if st in ("off", "disconnected"):
            connection = True
            continue
        if api and not allowance > 0:
            # A run's paid API entry, primary or backup, only with the allowance the
            # person approved (the run's budget is no approval).
            continue
        if route in blocked_routes or (route, model) in blocked:
            continue
        sent.append((route, model))
        o = outcomes[(route, model)]
        if o == "ok":
            return sent, "ok"
        if o == "task":
            return sent, "task"
        if o in ("exhausted", "rate", "outage"):
            limit = True
        if o == "auth":
            connection = True
        shared = o in ("auth", "exhausted") or (o in ("rate", "outage") and not api)
        if shared:
            blocked_routes.add(route)
        else:
            blocked.add((route, model))
    return sent, "paused" if limit or connection else "failed"


# Runs one call of `agent` on its chain through the production loop, with the stand-in
# transport and the given connections.
# Inputs: `billing` replaces the run billing built from `entries` and `allowance`;
#   `families` sets chain.CANDIDATE_FAMILIES (the families that wrote the work).
# Returns: (positions sent, "ok" / "task" / "paused" / "failed", the RunBilling used).
def run_chain(monkeypatch, agent: str, profile: str, entries, rts, allowance, outcomes,
              *, billing=None, families=None):
    sent: list[tuple[str, str]] = []

    # Stand-in transport: records the position, reports the chain start, and answers with the
    # position's outcome (a result, TaskFailed, or a PlanRefused of the outcome's kind).
    async def transport(**kw):
        entry, on_start = kw["_entry"], kw["_chain_start"]
        sent.append((entry.route, entry.model))
        on_start(None)
        o = outcomes[(entry.route, entry.model)]
        if o == "ok":
            return {"ok": True}, None
        if o == "task":
            raise TaskFailed("the role could not finish")
        raise plan_role.PlanRefused(classify.Failure(OUTCOMES[o], o, None, f"standin_{o}", None))

    monkeypatch.setattr(sdk_stages, "_run_traced_role_call", transport)
    monkeypatch.setattr("harness.providers.chain.routes_now", lambda: rts)
    monkeypatch.setattr("harness.providers.chain.remember_api_outcome", lambda *a, **k: False)
    monkeypatch.setattr("harness.providers.chain.note_refusal", lambda *a, **k: False)
    if billing is None:
        params = {"agents": {agent: {"profile": profile, "parent": None, "edited": False,
                                     "chain": [{"route": r, "model": m} for r, m in entries]}},
                  "run_usd": 5.0, "allowance_approved": allowance}
        billing = plan_policy.RunBilling.from_definition({"parameters": params}, None)
    c = billing.chains[agent]
    role = Role(c.role)

    # Makes the chained call with the run billing, current agent and candidate families set
    # in their context variables, and resets them after.
    async def go():
        tok = plan_policy.BILLING.set(billing)
        ag = chain_mod.CURRENT_AGENT.set(agent)
        fam = chain_mod.CANDIDATE_FAMILIES.set(families) if families is not None else None
        try:
            return await sdk_stages._chained_call(
                stage="compare", tracer=None, ledger=None, audit=None, role=role,
                spec=ModelSpec(model=c.entries[0].model, api_key_env="X"), message="Do it.",
                config_path=CONFIG)
        finally:
            plan_policy.BILLING.reset(tok)
            chain_mod.CURRENT_AGENT.reset(ag)
            if fam is not None:
                chain_mod.CANDIDATE_FAMILIES.reset(fam)

    try:
        asyncio.run(go())
        end = "ok"
    except TaskFailed:
        end = "task"
    except plan_role.PlanPaused:
        end = "paused"
    except chain_mod.ChainExhaustedError:
        end = "failed"
    return sent, end, billing


# Random chains of 1 to 6 positions over every connection, each in a random state, with and
# without an allowance and a random outcome per position, are sent and ended as the oracle
# says, and agent_status names the run's first sent position. Non-vacuity: each of the six
# positions is sent somewhere, a sixth position takes a call, and shared-allowance and
# model-only failures both occur.
def test_every_position_of_a_chain_of_one_to_six_is_resolved_by_the_owners_rules(
        monkeypatch):
    rng = random.Random(26)
    entries_pool = pool("research")
    assert {r for r, _ in entries_pool} == set(ROUTES), entries_pool
    seen = {"sent_at": set(), "sixth_ok": 0, "shared_skip": 0, "same_route_next": 0, "cases": 0}
    for n in [1, 2, 3, 4, 5, 6] * 70:
        entries = rng.sample(entries_pool, n)
        routes = {r for r, _ in entries}
        states = {r: rng.choice(STATES) for r in routes}
        allowance = rng.choice((0.0, 5.0))
        outcomes = {e: rng.choice(("ok", "exhausted", "rate", "outage", "auth", "unsupported",
                                   "unsupported", "task", "exhausted")) for e in entries}
        rts = table(states)
        want_sent, want_end = expected(entries, states, allowance, outcomes)
        got_sent, got_end, _ = run_chain(monkeypatch, "research", "research", entries, rts,
                                         allowance, outcomes)
        case = (entries, states, allowance, outcomes)
        assert got_sent == want_sent, case
        assert got_end == want_end, case
        # Before the run, the same check: the first position the pages say is
        # used is the first one the run sends.
        st = availability.agent_status("research", [{"route": r, "model": m} for r, m in entries],
                                       availability.Context("run", allowance), rts=rts)
        first = entries.index(want_sent[0]) if want_sent else None
        assert st["index"] == first, (case, st["index"])
        seen["cases"] += 1
        seen["sent_at"] |= {entries.index(e) for e in got_sent}
        seen["sixth_ok"] += got_end == "ok" and entries.index(got_sent[-1]) == 5
        for i, e in enumerate(got_sent[:-1]):
            later = [x for x in entries[entries.index(e) + 1:] if x[0] == e[0]]
            if later and outcomes[e] in ("exhausted", "auth") and later[0] not in got_sent:
                seen["shared_skip"] += 1
            if later and outcomes[e] == "unsupported" and later[0] in got_sent:
                seen["same_route_next"] += 1
    # And the sixth position, alone eligible, takes the call.
    six = [next(e for e in entries_pool if e[0] == r)
           for r in ("claude-code", "chatgpt", "glm-coding", "anthropic", "openai", "kimi")]
    states = {r: s for (r, _), s in zip(six, ("off", "disconnected", "limited", "off",
                                              "disconnected", "ready"), strict=True)}
    outcomes = {e: "ok" for e in six}
    got_sent, got_end, _ = run_chain(monkeypatch, "research", "research", six, table(states),
                                     5.0, outcomes)
    assert (got_sent, got_end) == expected(six, states, 5.0, outcomes) == ([six[5]], "ok")
    seen["sixth_ok"] += 1
    assert seen["sent_at"] == {0, 1, 2, 3, 4, 5}, seen
    assert seen["sixth_ok"] and seen["shared_skip"] and seen["same_route_next"], seen


# Three models on the GLM Coding Plan and one on the Claude subscription: after a
# connection-wide stop on the plan's first position, the other two are skipped without a
# request and the Claude position takes the call; after a model-only failure (unsupported)
# the plan's next model is asked.
@pytest.mark.parametrize("cause", ["exhausted", "rate", "outage", "auth"])
def test_one_subscriptions_positions_share_its_allowance_and_a_model_failure_does_not(
        monkeypatch, cause):
    glm = models_for("glm-coding", "research")[:1]
    claude = models_for("claude-code", "research")
    entries = [("glm-coding", glm[0]), ("glm-coding", glm[0] + "-standin-b"),
               ("glm-coding", glm[0] + "-standin-c"), ("claude-code", claude[0])]
    rts = table({})

    # Two stand-in GLM ids, registered for this test as served on the same connection with
    # the same family (the registry lists only the GLM models Z.ai documents).
    from harness.catalog import capabilities

    real = capabilities.models()
    extra = {**real, **{f"{glm[0]}-standin-{x}": {**real[glm[0]], "name": f"GLM {x}"}
                        for x in ("b", "c")}}
    monkeypatch.setattr(capabilities, "models", lambda: extra)
    from harness.catalog import enforcement

    known = set(enforcement.known_models()) | set(extra)
    monkeypatch.setattr(enforcement, "known_models", lambda: known)
    monkeypatch.setattr(enforcement, "model_info",
                        lambda ref, _real=enforcement.model_info: extra.get(ref) or _real(ref))
    outcomes = {e: "ok" for e in entries}
    outcomes[entries[0]] = cause
    sent, end, billing = run_chain(monkeypatch, "research", "research", entries, rts, 0.0,
                                   outcomes)
    assert sent == [entries[0], entries[3]] and end == "ok", sent
    assert "glm-coding" in billing.blocks, billing.blocks
    outcomes[entries[0]] = "unsupported"
    sent, end, _ = run_chain(monkeypatch, "research", "research", entries, rts, 0.0, outcomes)
    assert sent == [entries[0], entries[1]] and end == "ok", sent


# Run definition parameters for builder-a, security-reviewer and evaluator with the given
# (route, model) chains, a 5 USD run limit and the allowance approved.
def _team(builder, security, evaluator):
    # One agent's definition on its profile with `chain`.
    def a(profile, chain):
        return {"profile": profile, "parent": None, "edited": False,
                "chain": [{"route": r, "model": m} for r, m in chain]}
    return {"agents": {"builder-a": a("builder", builder),
                       "security-reviewer": a("reviewer-security", security),
                       "evaluator": a("evaluator", evaluator)},
            "run_usd": 5.0, "allowance_approved": True}


# The Builder's primary (an OpenAI API model at its recorded limit) falls back to each
# backup (GLM Coding Plan, ChatGPT, Kimi API) against reviewer and Evaluator chains that do
# and do not keep a model outside the backup's family. A backup that would leave the
# Security reviewer or the Evaluator with nobody independent is never sent and the
# Builder's chain pauses; otherwise the move is recorded with each reviewer's choice judged
# again, and that reviewer's own call runs on exactly that choice. A GLM model run through
# Claude Code on the GLM Coding Plan is GLM's family (zai), not Anthropic's.
def test_after_a_builder_falls_back_each_reviewer_and_the_evaluator_is_chosen_again(
        monkeypatch, tmp_path):
    import json

    claude = models_for("claude-code", "reviewer-security")[0]
    gpt = models_for("chatgpt", "reviewer-security")[0]
    glm = models_for("glm-coding", "reviewer-security")[0]
    k3 = models_for("kimi", "builder")[0]
    api_gpt = models_for("openai", "builder")[0]
    fam = {"claude-code": "anthropic", "chatgpt": "openai", "glm-coding": "zai", "kimi": "moonshot",
           "openai": "openai"}
    reviewers = {"zai-then-anthropic": [("glm-coding", glm), ("claude-code", claude)],
                 "zai-only": [("glm-coding", glm)],
                 "openai-then-zai": [("chatgpt", gpt), ("glm-coding", glm)]}
    # The Builder's primary is an API model at a limit its key recorded.
    rts = table({"openai": "limited"})
    cases = 0
    for backup in (("glm-coding", glm), ("chatgpt", gpt), ("kimi", k3)):
        for sec_name, sec in reviewers.items():
            for ev_name, ev in reviewers.items():
                params = _team([("openai", api_gpt), backup], sec, ev)
                run = tmp_path / f"r{cases}"
                run.mkdir()
                billing = plan_policy.RunBilling.from_definition({"parameters": params}, run)
                written = fam[backup[0]]
                keeps = {name: next((i for i, (r, _m) in enumerate(ch) if fam[r] != written), None)
                         for name, ch in (("security-reviewer", sec), ("evaluator", ev))}
                outcomes = {e: "ok" for e in [*sec, *ev, ("openai", api_gpt), backup]}
                sent, end, _ = run_chain(monkeypatch, "builder-a", "builder",
                                         [("openai", api_gpt), backup], rts, 5.0,
                                         outcomes, billing=billing)
                if None in keeps.values():
                    # Nobody independent would be left: never sent, and the
                    # Builder's chain stops with the limit that moved it.
                    assert sent == [] and end == "paused", (backup, sec_name, ev_name)
                else:
                    assert sent == [backup] and end == "ok", (backup, sec_name, ev_name)
                    rows = [json.loads(x) for x in (run / "billing.jsonl").read_text().splitlines()]
                    moved = [r for r in rows if r.get("kind") == "chain_transition"][-1]
                    assert {r["agent"]: r["index"] for r in moved["reviewers"]} == keeps, moved
                    for slot, chain in (("security-reviewer", sec), ("evaluator", ev)):
                        got, end2, _ = run_chain(
                            monkeypatch, slot, billing.chains[slot].profile, chain, rts, 5.0,
                            outcomes, billing=billing, families=frozenset({written}))
                        assert got == [chain[keeps[slot]]] and end2 == "ok", (slot, got)
                cases += 1
    assert cases == 27
