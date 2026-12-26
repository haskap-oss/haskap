# tests/entries/test_grant_revoked.py
# Purpose: Checks the record of an entry run's proxy grants being revoked: the proxy says
#   what each grant carried when it is revoked (ProxyState.revoke_grant); a real jailed entry
#   run emits one adapter_grant_revoked event per grant, before adapter_finished, with its
#   requests and why it ended (finished, stopped, or expired when its keep-alive lapsed);
#   the safety check's own grants are recorded the same way; the run step records them as
#   strict events; the run page says them in words; and a run recorded before the event
#   existed still reads (a host run records its own marker, harness.host.cli.HOST_FEATURES).
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where
#   bubblewrap cannot start a sandbox here.

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from harness.entries import run as entry_run
from harness.entries import step as entry_step
from harness.record import events
from harness.runtime import proxy
from harness.runtime import risk_checker as rc
from harness.runtime import risk_model as rm
from tests.entries.test_run_entry import (  # noqa: F401 - fixture
    _bwrap_works,
    _run,
    world,
)

needs_bwrap = pytest.mark.skipif(not _bwrap_works(),
                                 reason="bubblewrap cannot start a sandbox here")


def _row(state, grant_id, *, route="/v1/messages", status=200, reason=""):
    g = next(g for g in state._grants.values() if g.grant_id == grant_id)
    state.record(proxy.CallRecord(grant_id=grant_id, role=g.role, builder_id=None,
                                  provider="anthropic", route=route, status=status,
                                  reason=reason))


# ------------------------------------------------------------------ the proxy

def test_revoking_a_grant_says_what_it_carried():
    s = proxy.ProxyState({}, generations={})
    _tok, gid = s.mint(role="entry:echo", entry_id="echo", adapter="anthropic", ttl=60)
    _row(s, gid)
    _row(s, gid, status=429, reason="rate limited")
    # Neither a request refused because the grant had ended nor a plan turn's accounting
    # row is a request it carried.
    _row(s, gid, status=403, reason="grant expired")
    _row(s, gid, route=proxy.REHOST_TURN_END)
    got = s.revoke_grant(gid)
    assert got == {"grant_id": gid, "role": "entry:echo", "entry_id": "echo", "requests": 2,
                   "expired": False}
    # Once only, and never for a grant it did not mint.
    assert s.revoke_grant(gid) is None and s.revoke_grant("grant-none") is None
    _tok, late = s.mint(role="entry:echo", entry_id="echo", adapter="anthropic", ttl=-1)
    assert s.revoke_grant(late)["expired"] is True


# ------------------------------------------------------------------ a real entry run

def _revoked(evs):
    return [e for e in evs if e["event"] == "adapter_grant_revoked"]


# The world's entry run with its model requests through a real Proxy (the world's stand-in
# model as the provider's upstream, the connection check allowing it), so the grant's
# requests are on the proxy's record. Returns: (the outcome, its events, the proxy's state).
def _proxied(w, monkeypatch, **kw):
    from harness.runtime import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="api"))
    monkeypatch.setitem(proxy.UPSTREAM, "openai", f"http://127.0.0.1:{w['port']}")
    evs: list[dict] = []
    with proxy.Proxy({"OPENAI_API_KEY": "sk-test"}, generations={}) as p:
        outcome = _run(w, proxy_state=p.state, proxy_port=int(p.base_url.rsplit(":", 1)[1]),
                       on_event=evs.append, **kw)
    return outcome, evs, p.state


@needs_bwrap
def test_a_finished_entrys_grant_is_recorded_revoked_before_it_finishes(
        world, monkeypatch):  # noqa: F811
    outcome, evs, state = _proxied(world, monkeypatch)
    assert outcome.status == "completed", outcome
    [rev] = _revoked(evs)
    started = evs[0]
    assert rev == {"event": "adapter_grant_revoked", "entry_id": "echo-agent",
                   "grant_id": started["grant_id"], "grant_role": "entry:echo-agent",
                   "use": "model", "requests": 1, "reason": "finished"}
    assert [c.grant_id for c in state.calls] == [started["grant_id"]]
    kinds = [e["event"] for e in evs]
    assert kinds.index("adapter_grant_revoked") < kinds.index("adapter_finished")
    assert kinds[-1] == "adapter_finished"


@needs_bwrap
def test_a_stopped_entrys_grant_ends_stopped(world, monkeypatch):  # noqa: F811
    controls = entry_run.Controls()
    threading.Timer(1.5, controls.stop.set).start()
    outcome, evs, _state = _proxied(world, monkeypatch, model="gpt-x sleep=60",
                                    controls=controls)
    assert outcome.status == "stopped"
    [rev] = _revoked(evs)
    assert rev["reason"] == "stopped" and rev["requests"] <= 1


@needs_bwrap
def test_a_grant_whose_keep_alive_lapsed_ends_expired(world, monkeypatch):  # noqa: F811
    # Its grant expires at once: the entry's request is refused, and is not counted.
    monkeypatch.setattr(entry_run, "proxy_grant_ttl", lambda: 0.0)
    outcome, evs, state = _proxied(world, monkeypatch)
    assert outcome.status == "failed"
    [rev] = _revoked(evs)
    assert rev["reason"] == "expired" and rev["requests"] == 0
    assert [c.reason for c in state.calls] == ["grant expired"]


# ------------------------------------------------------------------ the safety check's grants

PASS = '{"verdict": "pass", "reasoning": "It writes a notes file in the workspace."}'


def _heredoc() -> str:
    import secrets

    return ("cat > NOTES.md <<'EOF'\nSee https://docs-"
            f"{secrets.token_hex(4)}.example/json.html\nEOF")


@pytest.mark.parametrize("status,reason", [(200, "finished"), (500, "failed")])
def test_each_safety_check_grant_is_recorded_revoked(tmp_path, status, reason):
    state = proxy.ProxyState({}, generations={})

    def post(url, token, body, timeout):
        g = state.grant_for(token)
        state.record(proxy.CallRecord(
            grant_id=g.grant_id, role=g.role, builder_id=None, provider="anthropic",
            route="/v1/messages", status=status, answered_model="claude-haiku-5-5"))
        return status, {"content": [{"type": "text", "text": PASS}]}

    seen: list[dict] = []
    caller = rm.RunConnectionCaller(state=state, base_url="http://127.0.0.1:1",
                                    route="anthropic", model="anthropic/claude-haiku-5-5",
                                    agent="codex", post=post, on_revoked=seen.append)
    decision = asyncio.run(rc.RiskChecker(tmp_path, model_caller=caller).check(
        {"command": _heredoc()}))
    assert decision.allowed is (status == 200)
    [g] = state._grants.values()
    assert g.revoked
    assert seen == [{"event": "adapter_grant_revoked", "entry_id": "codex",
                     "grant_id": g.grant_id, "grant_role": rm.RUN_ROLE,
                     "use": "safety_check", "requests": 1, "reason": reason}]


# ------------------------------------------------------------------ the run's records

def test_the_run_step_records_each_revocation_as_a_strict_event(tmp_path, monkeypatch):
    from harness.entries import broker
    from harness.record.budget import Ledger

    def run_entry(entry_id, entry_point_id, *, on_event, **kw):
        on_event({"event": "adapter_grant_revoked", "entry_id": entry_id,
                  "grant_id": "grant-abc", "grant_role": f"entry:{entry_id}",
                  "use": "model", "requests": 3, "reason": "finished"})
        return entry_run.Outcome(status="completed")

    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    monkeypatch.setattr(entry_step, "_risk_checker", lambda run_dir, *_: object())
    monkeypatch.setenv(broker.SOCKET_ENV, "/tmp/x.sock")
    fake = SimpleNamespace(state=SimpleNamespace(ledger=Ledger(run_usd_ceiling=5.0)),
                           base_url="http://127.0.0.1:4321")
    got: list = []
    token = proxy._PROXY.set(fake)
    try:
        rec = entry_step.run_in(run_dir=tmp_path, folder=tmp_path / "f", entry="echo",
                                entry_point="run", workspace=tmp_path, task_text="t",
                                route="anthropic", model="anthropic/claude-haiku-5-5",
                                config=None, ticket_id="T", state="build",
                                record=got.append)
    finally:
        proxy._PROXY.reset(token)
    assert rec["status"] == "completed", rec
    [e] = got
    assert isinstance(e, events.AdapterGrantRevoked)
    assert (e.grant_id, e.use, e.requests, e.reason) == ("grant-abc", "model", 3, "finished")
    # It reads back strictly, and a reason it does not have is refused.
    back = events.parse(e.to_record("T"))
    assert back == e
    with pytest.raises(events.UnreadableEvent):
        events.parse({**e.to_record("T"), "reason": "gone"})


def _head() -> dict:
    from harness.host.cli import HOST_FEATURES

    return events.RunStart(objective="o", ticket_path="", config="", resumed_from="",
                           workflow_sha256="x",
                           features=list(HOST_FEATURES)).to_record("host-1")


def _adapter(cls, **kw) -> dict:
    return cls(ticket_id="host-1", state="run", entry_id="echo", **kw).to_record("host-1")


def test_a_run_recorded_before_the_event_existed_still_reads(tmp_path):
    from harness.ui import host_runs

    older = [_head(),
             _adapter(events.AdapterStarted, entry_point="run", commit="c", connection="api_key",
                      model="m", grant_id="grant-1"),
             _adapter(events.AdapterFinished, entry_point="run", status="completed",
                      grant_id="grant-1")]
    # A host run records its own marker, not the loop engine's in-run behaviours.
    assert older[0]["features"] == ["host/1"] and older[0]["schema_version"] == events.SCHEMA
    assert len(events.parse_all(older)) == 3
    (tmp_path / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in older), encoding="utf-8")
    assert [e["event"] for e in host_runs.events_of(tmp_path)] == [
        "run_start", "adapter_started", "adapter_finished"]
    # A newer one has it, and its page says it in words.
    newer = [*older[:2], _adapter(events.AdapterGrantRevoked, grant_id="grant-1",
                                  grant_role="entry:echo", use="model", requests=4,
                                  reason="finished"), older[2]]
    assert len(events.parse_all(newer)) == 4
    (tmp_path / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in newer), encoding="utf-8")
    said = [e["text"] for e in host_runs.events_of(tmp_path)
            if e["event"] == "adapter_grant_revoked"]
    assert said == [("Haskap withdrew its model access for echo (grant-1) after 4 requests, "
                     "because it finished.")]
    assert host_runs.grant_words({"use": "safety_check", "entry_id": "codex",
                                  "grant_id": "grant-2", "requests": 1,
                                  "reason": "finished"}) == (
        "Haskap withdrew a safety check's model access for codex (grant-2) after 1 request, "
        "because it was answered.")
